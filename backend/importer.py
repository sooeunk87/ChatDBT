"""Deterministic, bounded import of a representable subset of SQL."""
import math
import re
import sqlite3
import tempfile
import time
from collections import Counter
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from backend.design import (Check, Column, Design, ForeignKey, Index, Table,
                            column_ids, find, identifier, validate_design)

MAX_BYTES = 8 * 1024 * 1024
MAX_ROWS = 50_000
MAX_CELLS = 300_000
TOKEN = re.compile(
    r"""\s+ | --[^\n]* | /\*[\s\S]*?\*/ |
    '(?:''|\\[\s\S]|[^'\\])*' | "(?:""|[^"])*" |
    \x60(?:\x60\x60|[^\x60])*\x60 | \[[^\]]+\] |
    0[xX][a-fA-F0-9]+ | -?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)? |
    @{0,2}[A-Za-z_][A-Za-z_0-9$.]* | <= | >= | <> | != | [(),;=<>]""",
    re.X,
)
SQLITE_STRING = re.compile(r"'(?:''|[^'])*'")
HEADER = b"SQLite format 3\x00"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def tokens(sql, mysql, deadline):
    offset = 0
    while offset < len(sql):
        require(time.monotonic() < deadline, "SQL 분석 시간 제한을 초과했습니다.")
        match = SQLITE_STRING.match(sql, offset) if not mysql and sql[offset] == "'" else TOKEN.match(sql, offset)
        require(match is not None, "지원하지 않는 SQL 토큰 또는 잘린 문자열이 있습니다.")
        item = match[0]
        offset = match.end()
        if item.startswith(("/*!", "/*M!")):
            directive = re.sub(r"^/\*(?:M)?!\d*\s*", "", item)[:-2].strip()
            if mysql and re.fullmatch(r"\\-\s+enable the sandbox mode", directive, re.I):
                continue
            require(mysql and (session(directive) or re.fullmatch(
                r"ALTER\s+TABLE\s+(?:\x60[A-Za-z_0-9]+\x60|[A-Za-z_0-9]+)\s+(?:DISABLE|ENABLE)\s+KEYS",
                directive, re.I)), "지원하지 않는 버전별 실행 주석입니다.")
        elif not item.isspace() and not item.startswith(("--", "/*")):
            yield item


def session(sql):
    if re.search(r"NO_BACKSLASH_ESCAPES|ANSI_QUOTES", sql, re.I):
        return False
    return bool(re.fullmatch(
        r"SET\s+(?:NAMES\s+(?:utf8mb4|utf8|utf8mb3)|"
        r"(?:@OLD_[A-Z_]+|@SAVED_CS_CLIENT|@@?(?:SESSION\.)?[A-Z_]+|"
        r"CHARACTER_SET_CLIENT|CHARACTER_SET_RESULTS|COLLATION_CONNECTION|TIME_ZONE|"
        r"UNIQUE_CHECKS|FOREIGN_KEY_CHECKS|SQL_MODE|SQL_NOTES|NOTE_VERBOSITY|AUTOCOMMIT|SQL_QUOTE_SHOW_CREATE)"
        r"\s*=\s*(?:@@?(?:SESSION\.)?[A-Z_]+|-?\d+|'[A-Z0-9_,:+-]*'|utf8mb4|utf8|utf8mb3)"
        r"(?:\s*,\s*(?:@OLD_[A-Z_]+|(?:@@)?[A-Z_]+)\s*=\s*(?:@@?[A-Z_]+|-?\d+|'[A-Z0-9_,:+-]*'))*)",
        sql.strip(), re.I))


class Statement:
    def __init__(self, values, mysql):
        self.values = values
        self.mysql = mysql
        self.pos = 0

    def peek(self):
        return self.values[self.pos].upper() if self.pos < len(self.values) else ""

    def take(self):
        require(self.pos < len(self.values), "SQL 문장이 불완전합니다.")
        self.pos += 1
        return self.values[self.pos - 1]

    def accept(self, *words):
        if [item.upper() for item in self.values[self.pos:self.pos + len(words)]] == list(words):
            self.pos += len(words)
            return True
        return False

    def expect(self, *words):
        require(self.accept(*words), "예상한 SQL 구문: " + " ".join(words))

    def name(self):
        word = self.take()
        if word[0] in (chr(96), '"', '['):
            word = word[1:-1]
        require(bool(re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,62}", word)), "지원하지 않는 식별자 형식입니다.")
        return word

    def scalar(self):
        word = self.take()
        if word.upper() == "NULL":
            return None
        if word.upper() in ("TRUE", "FALSE"):
            return int(word.upper() == "TRUE")
        if word.upper() == "X" and self.peek().startswith("'"):
            payload = self.take()[1:-1]
            require(bool(re.fullmatch(r"(?:[a-fA-F0-9]{2})*", payload)), "잘못된 BLOB 리터럴입니다.")
            return bytes.fromhex(payload)
        if self.mysql and re.fullmatch(r"0x(?:[a-fA-F0-9]{2})+", word, re.I):
            return bytes.fromhex(word[2:])
        if word.startswith("'"):
            escapes = {"0": "\0", "b": "\b", "n": "\n", "r": "\r", "t": "\t", "Z": "\x1a",
                       "'": "'", '"': '"', "\\": "\\"}
            def unescape(match):
                require(match[0] == "''" or match[0][1] in escapes, "지원하지 않는 문자열 이스케이프입니다.")
                return "'" if match[0] == "''" else escapes[match[0][1]]
            pattern = r"''|\\[\s\S]" if self.mysql else r"''"
            return re.sub(pattern, unescape, word[1:-1])
        if re.fullmatch(r"-?\d+", word) and len(word) <= 20:
            value = int(word)
            require(-(2**63) <= value < 2**63, "SQLite 정수 범위를 벗어났습니다.")
            return value
        if re.fullmatch(r"-?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?", word, re.I) and len(word) <= 80:
            value = float(word)
            require(math.isfinite(value), "유한 실수 범위를 벗어났습니다.")
            return value
        raise ValueError("리터럴만 지원합니다. 함수, 수식 또는 동적 기본값은 가져올 수 없습니다.")

    def group(self, reader):
        self.expect("(")
        result = [reader()]
        while self.accept(","):
            result.append(reader())
        self.expect(")")
        return result

    def done(self):
        return not self.peek()


def schema_signature(db, table):
    quoted = identifier(table)
    columns = [row[:4] + (row[5],) for row in db.execute(f"PRAGMA table_info({quoted})")]
    relations = {}
    for key, seq, parent, local, remote, update, delete, match in db.execute(f"PRAGMA foreign_key_list({quoted})"):
        if remote is None:
            parent_columns = [row for row in db.execute(f"PRAGMA table_info({identifier(parent)})") if row[5]]
            remote = sorted(parent_columns, key=lambda row: row[5])[seq][1]
        relations.setdefault(key, []).append((seq, parent.lower(), local.lower(), remote.lower(), update, delete, match))
    named = {}
    implicit = set()
    for _, index, unique, origin, partial in db.execute(f"PRAGMA index_list({quoted})"):
        info = tuple(db.execute("SELECT seqno,cid,name,desc,coll FROM pragma_index_xinfo(?) WHERE key=1", (index,)))
        if origin == "c":
            named[index.lower()] = (unique, partial, info)
        elif origin == "u" or origin == "pk":
            implicit.add(info)
    return columns, sorted(map(tuple, relations.values())), named, implicit


class ImportPlan:
    def __init__(self, name, size, dialect):
        self.report = dict(filename=name, size=size, engine=dialect, tables=[], columns=None,
                           foreign_keys=None, findings=[], compatible=False)
        self.mysql = dialect in ("MySQL", "MariaDB")
        self.design = Design()
        self.rows = {}
        self.refs = {}
        self.sequence = {}
        self.explicit_indexes = []
        self.cells = 0
        self.source_schema = {}

    def finding(self, level, location, original, target, reason, impact):
        self.report["findings"].append(dict(level=level, location=location, original=original,
                                            target=target, reason=reason, impact=impact))

    def conversion(self, location, original, target, impact):
        self.finding("변환", location, original, target, "SQLite에서 지원하는 표현으로 변환", impact)

    def key(self, s, table, kind):
        names = column_ids(table, s.group(s.name))
        if kind == "PRIMARY":
            require(not table.primary_key, "기본키가 두 번 정의됐습니다.")
            table.primary_key = names
        else:
            table.unique_keys.append(names)

    def fk(self, s, table, local):
        s.expect("REFERENCES")
        target = s.name()
        remote = s.group(s.name) if s.peek() == "(" else None
        actions = {"DELETE": "NO ACTION", "UPDATE": "NO ACTION"}
        seen = set()
        while s.accept("ON"):
            kind = s.take().upper()
            require(kind in actions and kind not in seen, "외래키 정책이 올바르지 않습니다.")
            seen.add(kind)
            policy = s.take().upper()
            if policy in ("SET", "NO"):
                policy += " " + s.take().upper()
            actions[kind] = policy
        self.refs[table.id].append((local, target, remote, actions))

    def check(self, s, table):
        s.expect("(")
        name = s.name()
        col = find(table.columns, name, table.name)
        op = s.take().upper()
        values = s.group(s.scalar) if op == "IN" else [s.scalar()]
        s.expect(")")
        table.checks.append(Check(column=col.id, op="!=" if op == "<>" else op, values=values))

    def column(self, s, table, name):
        type_name = s.take().upper()
        label = table.name + "." + name
        if self.mysql and type_name in ("VARCHAR", "CHAR"):
            s.expect("(")
            length = s.scalar()
            s.expect(")")
            require(type(length) is int and length > 0, "문자열 길이가 올바르지 않습니다.")
            self.conversion(label, f"{type_name}({length})", "TEXT", "길이와 CHAR 공백 처리 규칙은 SQLite에서 강제되지 않습니다.")
            target = "TEXT"
        elif self.mysql and type_name == "ENUM":
            options = s.group(s.scalar)
            require(all(type(value) is str for value in options), "ENUM에는 문자열만 허용됩니다.")
            target = "TEXT"
            self.conversion(label, "ENUM", "TEXT + CHECK", "허용 문자열은 유지됩니다. ENUM 순번 정렬 및 숫자 입력은 지원하지 않습니다.")
        elif self.mysql and type_name in ("DATE", "DATETIME", "TIME"):
            target = "TEXT"
            self.conversion(label, type_name, "TEXT", "값은 그대로 저장하며 날짜 유효성은 강제되지 않습니다.")
        elif self.mysql and type_name in ("INT", "BIGINT", "SMALLINT", "TINYINT", "MEDIUMINT"):
            target = "INTEGER"
            if s.accept("("):
                require(type(s.scalar()) is int, "정수 표시 폭이 올바르지 않습니다.")
                s.expect(")")
            self.conversion(label, type_name, target, "값은 보존하며 MySQL 정수 유형별 범위는 강제되지 않습니다.")
        elif type_name in ("INTEGER", "TEXT", "REAL", "BLOB", "NUMERIC"):
            require(not self.mysql or type_name not in ("REAL", "NUMERIC"), "정밀도 손실 가능성이 있는 자료형입니다.")
            target = type_name
        elif self.mysql and type_name in ("DOUBLE", "FLOAT"):
            target = "REAL"
            self.conversion(label, type_name, target, "IEEE 754 실수로 저장합니다. FLOAT 고유 정밀도는 강제되지 않습니다.")
        else:
            raise ValueError(f"{label}: 정확히 표현할 수 없는 자료형 {type_name}입니다.")
        col = Column(id=str(uuid4()), name=name, type=target)
        table.columns.append(col)
        if type_name == "ENUM":
            table.checks.append(Check(column=col.id, op="IN", values=options))
        seen = set()
        while s.peek() not in (",", ")", ""):
            feature = s.take().upper()
            require(feature not in seen, f"{label}: 제약조건이 중복됐습니다.")
            seen.add(feature)
            if feature == "NOT":
                s.expect("NULL")
                col.not_null = True
            elif feature == "NULL" and self.mysql:
                pass
            elif feature == "PRIMARY":
                s.expect("KEY")
                require(not table.primary_key, "기본키가 두 번 정의됐습니다.")
                table.primary_key = [col.id]
                if s.accept("AUTOINCREMENT"):
                    table.autoincrement = True
            elif feature == "UNIQUE":
                if self.mysql:
                    s.accept("KEY")
                col.unique = True
            elif feature == "DEFAULT":
                grouped = s.accept("(")
                col.default = s.scalar()
                col.explicit_default_null = col.default is None
                if grouped:
                    s.expect(")")
            elif feature == "CHECK":
                self.check(s, table)
            elif feature == "REFERENCES":
                s.pos -= 1
                self.fk(s, table, [col.name])
            elif self.mysql and feature == "AUTO_INCREMENT":
                require(not table.autoincrement, "AUTO_INCREMENT 중복입니다.")
                table.autoincrement = True
                self.sequence.setdefault(table.name.lower(), (col.id, 0))
            elif self.mysql and feature == "COMMENT":
                col.description = s.scalar()
                require(type(col.description) is str, "COMMENT에는 문자열이 필요합니다.")
            else:
                raise ValueError(f"{label}: 지원하지 않는 컬럼 절 {feature}입니다.")

    def table(self, s):
        s.accept("IF", "NOT", "EXISTS")
        name = s.name()
        require(name.lower() not in self.rows, "테이블 이름이 중복됐습니다.")
        require(len(self.design.tables) < 80, "가져올 수 있는 테이블 수를 초과했습니다.")
        table = Table(id=str(uuid4()), name=name, imported=True)
        self.design.tables.append(table)
        self.rows[name.lower()] = []
        self.refs[table.id] = []
        s.expect("(")
        # Defer table-level constraints until all columns have been parsed.
        constraints = []
        start = s.pos
        depth = 0
        while True:
            end = s.pos
            word = s.take()
            if word in (",", ")") and not depth:
                item = Statement(s.values[start:end], self.mysql)
                if item.peek() in ("CONSTRAINT", "PRIMARY", "UNIQUE", "FOREIGN", "CHECK", "KEY", "INDEX"):
                    constraints.append(item)
                else:
                    self.column(item, table, item.name())
                    require(item.done(), "지원하지 않는 컬럼 구문입니다.")
                start = s.pos
                if word == ")":
                    break
            elif word == "(":
                depth += 1
            elif word == ")":
                depth -= 1
        for item in constraints:
            if item.accept("CONSTRAINT"):
                item.name()
            if item.accept("PRIMARY", "KEY"):
                self.key(item, table, "PRIMARY")
            elif item.accept("UNIQUE"):
                if self.mysql and (item.accept("KEY") or item.accept("INDEX")):
                    index = item.name()
                    self.explicit_indexes.append((table.name, index, item.group(item.name), True))
                else:
                    self.key(item, table, "UNIQUE")
            elif self.mysql and (item.accept("KEY") or item.accept("INDEX")):
                index = item.name()
                self.explicit_indexes.append((table.name, index, item.group(item.name), False))
            elif item.accept("FOREIGN", "KEY"):
                self.fk(item, table, item.group(item.name))
            elif item.accept("CHECK"):
                self.check(item, table)
            require(item.done(), "지원하지 않는 테이블 제약조건입니다.")
        while self.mysql and not s.done():
            option = s.take().upper()
            if option == "DEFAULT":
                option = s.take().upper()
            if option == "CHARACTER":
                s.expect("SET")
                option = "CHARSET"
            s.accept("=")
            if option == "AUTO_INCREMENT":
                value = s.scalar()
                require(type(value) is int and value >= 1 and name.lower() in self.sequence, "AUTO_INCREMENT 옵션이 올바르지 않습니다.")
                self.sequence[name.lower()] = (self.sequence[name.lower()][0], value - 1)
            elif option == "COMMENT":
                table.description = s.scalar()
                require(type(table.description) is str, "COMMENT에는 문자열이 필요합니다.")
            elif option == "ENGINE":
                engine = s.name()
                require(engine.upper() in ("INNODB", "MYISAM", "ARIA"), "지원하지 않는 테이블 엔진입니다.")
                self.conversion(name, engine, "SQLite", "스토리지 엔진은 변경되며 선언된 외래키를 검사합니다.")
            elif option in ("CHARSET", "COLLATE"):
                value = s.name()
                require(value.lower() in ("utf8", "utf8mb3", "utf8mb4", "binary", "utf8_bin", "utf8mb4_bin"),
                        "원본 문자셋 또는 정렬·대소문자 비교 규칙을 정확히 보존할 수 없습니다.")
                self.conversion(name, f"{option}={value}", "SQLite BINARY / UTF-8 업로드",
                                "문자열은 유지됩니다. 원본 비교의 후행 공백 및 정렬 규칙은 다를 수 있습니다.")
            else:
                raise ValueError(f"{name}: 지원하지 않는 테이블 옵션 {option}입니다.")
        require(s.done(), f"{name}: 생성 컬럼·STRICT·WITHOUT ROWID 등 미지원 테이블 정의입니다.")

    def insert(self, s):
        s.expect("INTO")
        table = find(self.design.tables, s.name(), "INSERT 대상")
        target = [col.name.lower() for col in table.columns]
        columns = [name.lower() for name in s.group(s.name)] if s.peek() == "(" else target
        require(len(columns) == len(target) and set(columns) == set(target),
                "INSERT는 모든 컬럼의 값을 제공해야 합니다.")
        order = [columns.index(name) for name in target]
        s.expect("VALUES")
        rows = self.rows[table.name.lower()]
        while True:
            row = s.group(s.scalar)
            require(len(row) == len(columns), "INSERT 값과 컬럼 개수가 다릅니다.")
            rows.append(tuple(row[index] for index in order))
            self.cells += len(row)
            require(self.cells <= MAX_CELLS, "전체 셀 수 제한을 초과했습니다.")
            require(len(rows) <= MAX_ROWS, "행 수 제한을 초과했습니다.")
            if not s.accept(","):
                break

    def statement(self, words):
        s = Statement(words, self.mysql)
        if s.accept("CREATE", "TABLE"):
            self.table(s)
        elif s.accept("CREATE"):
            unique = s.accept("UNIQUE")
            s.expect("INDEX")
            index = s.name()
            s.expect("ON")
            table = s.name()
            self.explicit_indexes.append((table, index, s.group(s.name), unique))
        elif not self.mysql and len(words) > 2 and words[0].upper() == "DELETE":
            s.expect("DELETE", "FROM")
            require(s.name().lower() == "sqlite_sequence", "DELETE는 SQLite 시퀀스 복원에만 허용됩니다.")
            self.sequence.clear()
        elif not self.mysql and len(words) > 3 and [word.upper() for word in words[:2]] == ["INSERT", "INTO"] and (
                words[2].strip('"[]' + chr(96)).lower() == "sqlite_sequence"):
            s.expect("INSERT", "INTO")
            s.name()
            s.expect("VALUES")
            name, seq = s.group(s.scalar)
            require(type(name) is str, "시퀀스 대상 테이블 이름이 올바르지 않습니다.")
            table = find(self.design.tables, name, "AUTOINCREMENT 테이블")
            require(table.autoincrement and type(seq) is int and seq >= 0 and table.name.lower() not in self.sequence,
                    "AUTOINCREMENT 시퀀스를 안전하게 복원할 수 없습니다.")
            self.sequence[table.name.lower()] = (table.primary_key[0], seq)
        elif s.accept("INSERT"):
            self.insert(s)
        elif s.accept("DROP", "TABLE", "IF", "EXISTS"):
            s.name()
        elif s.accept("BEGIN") or s.accept("COMMIT"):
            s.accept("TRANSACTION")
        elif self.mysql and (s.accept("START", "TRANSACTION") or s.accept("UNLOCK", "TABLES")):
            pass
        elif self.mysql and s.accept("LOCK", "TABLES"):
            while True:
                s.name()
                require(s.accept("WRITE") or s.accept("READ"), "지원하지 않는 잠금 옵션입니다.")
                if not s.accept(","):
                    break
        elif self.mysql and s.peek() == "SET" and session(" ".join(words).replace(" ,", ",")):
            s.pos = len(words)
        elif s.accept("PRAGMA", "FOREIGN_KEYS", "="):
            require(s.take().upper() in ("ON", "OFF", "0", "1"), "지원하지 않는 외래키 PRAGMA입니다.")
        else:
            raise ValueError(f"지원하지 않는 객체 또는 명령: {' '.join(words[:2]).upper() if words[0].upper() in ('CREATE', 'ALTER') else words[0].upper()}")
        require(s.done(), "지원하지 않는 SQL 문장 절입니다.")

    def finalize(self):
        require(self.design.tables, "가져올 사용자 테이블이 없습니다.")
        for table in self.design.tables:
            key = table.name.lower()
            if self.mysql:
                for col in table.columns:
                    if col.id in table.primary_key:
                        col.not_null = True
                if table.autoincrement:
                    require(table.primary_key == [self.sequence[key][0]], "AUTO_INCREMENT 컬럼이 단일 기본키여야 합니다.")
                    self.conversion(table.name, "AUTO_INCREMENT", "AUTOINCREMENT", "단일 정수 키와 다음 번호를 보존합니다.")
            for local, target, remote, actions in self.refs[table.id]:
                parent = find(self.design.tables, target, "외래키 대상")
                table.foreign_keys.append(ForeignKey(
                    id=str(uuid4()), columns=column_ids(table, local), target_table=parent.id,
                    target_columns=column_ids(parent, remote) if remote else parent.primary_key,
                    on_delete=actions["DELETE"], on_update=actions["UPDATE"]))
        used = {table.name.lower() for table in self.design.tables}
        for name, index, columns, unique in self.explicit_indexes:
            table = find(self.design.tables, name, "인덱스 테이블")
            if self.mysql and index.lower() in used:
                renamed = "import_idx_" + str(len(used))
                while renamed.lower() in used:
                    renamed += "_"
                self.conversion(name, index, renamed, "SQLite의 인덱스 이름은 DB 전체에서 고유해야 합니다.")
                index = renamed
            used.add(index.lower())
            table.indexes.append(Index(name=index, columns=column_ids(table, columns), unique=unique))
        self.design = Design.model_validate(self.design.model_dump())
        require(sum(map(len, self.rows.values())) <= MAX_ROWS, "전체 행 수 제한을 초과했습니다.")
        self.report["tables"] = [dict(name=t.name, columns=len(t.columns), rows=len(self.rows[t.name.lower()]),
                                      foreign_keys=len(t.foreign_keys), indexes=len(t.indexes))
                                 for t in self.design.tables]
        self.report["columns"] = sum(len(t.columns) for t in self.design.tables)
        self.report["foreign_keys"] = sum(len(t.foreign_keys) for t in self.design.tables)
        with tempfile.TemporaryDirectory(prefix="chatdbt-check-") as tmp, closing(
                sqlite3.connect(Path(tmp) / "validated.sqlite")) as db:
            db.executescript(validate_design(self.design))
            for table, expected in self.source_schema.items():
                require(schema_signature(db, table) == expected,
                        f"{table}: 원본과 대상의 컬럼, 키, 인덱스 또는 외래키 정의가 다릅니다.")
            self.restore(db)
        for table in self.design.tables:
            self.finding("지원", table.name, "테이블과 데이터", "SQLite 테이블과 데이터",
                         "스키마 검증과 전체 행 값 비교 통과", "NULL 및 중복 행을 포함해 저장값을 비교했습니다.")
        self.report["compatible"] = True

    def restore(self, db):
        deadline = time.monotonic() + 8
        db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA max_page_count=8192")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1_000_000)
        db.execute("PRAGMA defer_foreign_keys=ON")
        for table in self.design.tables:
            name = identifier(table.name)
            rows = self.rows[table.name.lower()]
            values = ", ".join("?" for _ in table.columns)
            db.executemany(f"INSERT INTO {name} VALUES ({values})", rows)
            def typed(row):
                return tuple((type(value).__name__, value.hex() if type(value) is float else value) for value in row)
            require(Counter(map(typed, rows)) == Counter(map(typed, db.execute(f"SELECT * FROM {name}"))),
                    f"{table.name}: SQLite 변환 후 데이터 타입 또는 값이 원본과 다릅니다.")
            if table.name.lower() in self.sequence:
                _, seq = self.sequence[table.name.lower()]
                if not db.execute("SELECT 1 FROM sqlite_sequence WHERE name=?", (table.name,)).fetchone():
                    db.execute("INSERT INTO sqlite_sequence(name,seq) VALUES(?,?)", (table.name, seq))
                else:
                    db.execute("UPDATE sqlite_sequence SET seq=max(seq,?) WHERE name=?", (seq, table.name))
        require(db.execute("PRAGMA foreign_key_check").fetchone() is None, "외래키 무결성 검사에 실패했습니다.")
        require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "SQLite 무결성 검사에 실패했습니다.")
        db.commit()


def sqlite_file(plan, payload, deadline):
    with tempfile.TemporaryDirectory(prefix="chatdbt-import-") as tmp:
        path = Path(tmp) / "source.sqlite"
        path.write_bytes(payload)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            db.enable_load_extension(False)
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_BYTES)
            db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            entries = db.execute("SELECT type,name,sql FROM sqlite_schema WHERE sql IS NOT NULL ORDER BY type DESC").fetchall()
            unsupported = [kind for kind, name, sql in entries if not name.startswith("sqlite_") and
                           (kind not in ("table", "index") or re.match(r"CREATE\s+VIRTUAL", sql, re.I))]
            require(not unsupported, "지원하지 않는 SQLite 객체: " + ", ".join(sorted(set(unsupported))))
            for _, name, sql in entries:
                if not name.startswith("sqlite_"):
                    plan.statement(list(tokens(sql, False, deadline)))
            require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "원본 SQLite 무결성 검사가 실패했습니다.")
            require(db.execute("PRAGMA foreign_key_check").fetchone() is None, "원본 SQLite 외래키 검사가 실패했습니다.")
            count = 0
            value_bytes = 0
            for kind, name, sql in entries:
                if name.startswith("sqlite_"):
                    continue
                if kind != "table":
                    continue
                table = find(plan.design.tables, name, "원본 테이블")
                plan.source_schema[name] = schema_signature(db, name)
                rows = plan.rows[table.name.lower()]
                for row in db.execute(f"SELECT * FROM {identifier(name)}"):
                    count += 1
                    plan.cells += len(row)
                    value_bytes += sum(len(v) if isinstance(v, (str, bytes)) else 8 for v in row)
                    require(count <= MAX_ROWS and time.monotonic() < deadline, "원본 행 수 또는 분석 시간 제한을 초과했습니다.")
                    require(plan.cells <= MAX_CELLS and value_bytes <= MAX_BYTES,
                            "원본 셀 수 또는 데이터 크기 제한을 초과했습니다.")
                    rows.append(row)
            if any(name == "sqlite_sequence" for _, name, _ in entries):
                for name, seq in db.execute("SELECT name,seq FROM sqlite_sequence"):
                    table = find(plan.design.tables, name, "AUTOINCREMENT 테이블")
                    require(table.autoincrement and type(seq) is int and seq >= 0 and name.lower() not in plan.sequence,
                            "원본 AUTOINCREMENT 시퀀스를 안전하게 복원할 수 없습니다.")
                    plan.sequence[name.lower()] = (table.primary_key[0], seq)


def analyze(name, payload):
    dialect = "확인 불가"
    plan = ImportPlan(name, len(payload), dialect)
    deadline = time.monotonic() + 8
    try:
        require(payload and len(payload) <= MAX_BYTES, "비어 있거나 8 MiB를 초과한 파일입니다.")
        if payload.startswith(HEADER):
            require(Path(name).suffix.lower() in (".db", ".sqlite", ".sqlite3"), "SQLite 파일 확장자를 확인해 주세요.")
            plan.report["engine"] = "SQLite"
            require(len(payload) >= 100 and payload[18:20] == b"\x01\x01",
                    "WAL 모드 파일은 단독으로 최신 상태를 확인할 수 없습니다. SQLite 백업을 만든 후 다시 시도해 주세요.")
            sqlite_file(plan, payload, deadline)
        else:
            require(Path(name).suffix.lower() == ".sql" and b"\0" not in payload, "압축·바이너리 또는 지원하지 않는 파일 형식입니다.")
            source = payload.decode("utf-8-sig")
            markers = r"(?im)^\s*--[^\n]*(?:mariadb|mysql)|/\*(?:M)?!\d+"
            if re.search(markers, source):
                dialect = "MariaDB" if re.search(r"(?im)^\s*--[^\n]*mariadb|/\*M!", source) else "MySQL"
            elif re.search(r"(?im)^\s*(?:CREATE\s+TABLE|BEGIN\b|PRAGMA\b)", source):
                dialect = "SQLite SQL"
            require(dialect != "확인 불가", "지원하는 SQL 덤프 형식을 확인할 수 없습니다.")
            plan.report["engine"] = dialect
            plan.mysql = dialect in ("MySQL", "MariaDB")
            words = []
            for word in tokens(source, plan.mysql, deadline):
                if word == ";":
                    if words:
                        plan.statement(words)
                        words = []
                else:
                    words.append(word)
                    require(len(words) <= MAX_CELLS * 3, "SQL 문장의 토큰 수 제한을 초과했습니다.")
            if words:
                plan.statement(words)
            if plan.mysql:
                plan.conversion("덤프 세션", "세션 설정·잠금·복원 명령", "실행하지 않음",
                                "구조와 데이터만 새 SQLite 파일에 등록하고 제약조건은 항상 검사합니다.")
        plan.finalize()
    except (ValueError, sqlite3.Error, OverflowError) as exc:
        # Pydantic and SQLite exceptions can include the uploaded data.
        if type(exc) is ValueError and not isinstance(exc, UnicodeError):
            reason = str(exc)
        elif isinstance(exc, UnicodeError):
            reason = "SQL 덤프는 UTF-8 텍스트여야 합니다."
        else:
            reason = "스키마 또는 데이터가 SQLite 검증을 통과하지 못했습니다."
        plan.finding("차단", "파일", None, None, reason[:240], "프로젝트와 DB 파일을 생성하지 않습니다.")
    return plan
