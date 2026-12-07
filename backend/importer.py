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

from backend.design import (Check, Column, Design, ForeignKey, Index, SourceColumn, Table,
                            column_ids, find, identifier, validate_design)

from backend.import_checks import OPS, render_check
from backend.import_types import INTEGER_BITS, convert_value, is_exact_text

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


def tokens(sql, mysql, deadline, *, view_notice=None):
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
            if mysql and view_notice and re.match(
                r"(?is)^(?:(?:CREATE\s+(?:OR\s+REPLACE\s+)?)?(?:DROP\s+)?VIEW\b|"
                r"CREATE\s+ALGORITHM\s*=\s*(?:UNDEFINED|MERGE|TEMPTABLE)\s*$|"
                r"(?:DEFINER\s*=.+\s+)?SQL\s+SECURITY\s+(?:DEFINER|INVOKER)\s*$)", directive
            ):
                view_notice(directive)
                continue
            if mysql and re.fullmatch(
                r"IF\s+NOT\s+EXISTS|DEFAULT\s+CHARACTER\s+SET\s+[A-Za-z0-9_]+"
                r"(?:\s+COLLATE\s+[A-Za-z0-9_]+)?", directive, re.I
            ):
                yield from tokens(directive, mysql, deadline)
                continue
            require(mysql and (session(directive) or re.fullmatch(
                r"ALTER\s+TABLE\s+(?:\x60[A-Za-z_0-9]+\x60|[A-Za-z_0-9]+)\s+(?:DISABLE|ENABLE)\s+KEYS",
                directive, re.I)),
                    f"{sql.count(chr(10), 0, match.start()) + 1}행: 지원하지 않는 버전별 실행 주석입니다.")
        elif not item.isspace() and not item.startswith(("--", "/*")):
            yield item


SESSION_KEYS = {
    "CHARACTER_SET_CLIENT", "CHARACTER_SET_RESULTS", "COLLATION_CONNECTION", "TIME_ZONE",
    "UNIQUE_CHECKS", "FOREIGN_KEY_CHECKS", "SQL_MODE", "SQL_NOTES", "NOTE_VERBOSITY",
    "AUTOCOMMIT", "SQL_QUOTE_SHOW_CREATE",
}
SESSION_MODES = {
    "NO_AUTO_VALUE_ON_ZERO", "STRICT_TRANS_TABLES", "STRICT_ALL_TABLES", "NO_ZERO_DATE",
    "NO_ZERO_IN_DATE", "ERROR_FOR_DIVISION_BY_ZERO", "NO_ENGINE_SUBSTITUTION", "ONLY_FULL_GROUP_BY",
}
SESSION_ALIAS = r"@(?:OLD|SAVED)_[A-Z_]+"
SESSION_REF = r"@@(?:SESSION\.)?([A-Z_]+)"


def session(sql):
    if len(sql) > 4096:
        return False
    sql = sql.strip().upper()
    if re.fullmatch(r"SET\s+NAMES\s+UTF8(?:MB[34])?", sql):
        return True
    if not sql.startswith("SET "):
        return False
    assignments = re.split(r",(?=(?:[^']*'[^']*')*[^']*$)", sql[4:])
    for assignment in assignments:
        match = re.fullmatch(r"\s*([@.A-Z_]+)\s*=\s*([@.A-Z_0-9]+|'[A-Z0-9_,:+-]*')\s*", assignment)
        if not match:
            return False
        key, value = match.groups()
        ref = re.fullmatch(SESSION_REF, value)
        if re.fullmatch(SESSION_ALIAS, key):
            if not ref or ref[1] not in SESSION_KEYS:
                return False
            continue
        key = re.sub(r"^@@(?:SESSION\.)?", "", key)
        if key not in SESSION_KEYS:
            return False
        if re.fullmatch(SESSION_ALIAS, value):
            continue
        if key in ("CHARACTER_SET_CLIENT", "CHARACTER_SET_RESULTS"):
            if not re.fullmatch(r"UTF8(?:MB[34])?", value):
                return False
        elif key == "COLLATION_CONNECTION":
            if not re.fullmatch(r"UTF8(?:MB[34])?_[A-Z0-9_]+", value):
                return False
        elif key == "TIME_ZONE":
            if value != "'+00:00'":
                return False
        elif key == "SQL_MODE":
            if not value.startswith("'") or (set(value[1:-1].split(",")) - {""}) - SESSION_MODES:
                return False
        elif not re.fullmatch(r"0|1|2", value):
            return False
    return True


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
        require(bool(re.fullmatch(r"[A-Za-z_가-힣][A-Za-z_0-9가-힣]{0,62}", word)), "지원하지 않는 식별자 형식입니다.")
        return word

    def scalar(self, *, exact=False):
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
        if exact and len(word) <= 140 and re.fullmatch(r"-?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?", word, re.I):
            return word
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
        self.namespace = None
        self.namespace_charset = None
        self.namespace_collation = None

    def finding(self, level, location, original, target, reason, impact):
        self.report["findings"].append(dict(level=level, location=location, original=original,
                                            target=target, reason=reason, impact=impact))

    def conversion(self, location, original, target, impact):
        self.finding("변환", location, original, target, "SQLite에서 지원하는 표현으로 변환", impact)

    def omitted_view(self, definition):
        match = re.match(r"(?is)^(?:CREATE\s+(?:OR\s+REPLACE\s+)?)?VIEW\s+`?([a-z_][a-z0-9_]*)", definition)
        name = match[1] if match else "덤프 VIEW 구문"
        require(name.lower() not in self.rows, f"{name}: 테이블과 VIEW가 이름을 공유해 안전하게 분리할 수 없습니다.")
        self.finding("미지원", name, "VIEW", "실행하지 않음", "SQLite에서 실행하지 않았습니다.",
                     "뷰의 구조 및 조회 결과는 가져오지 않습니다.")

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
        start = s.pos
        try:
            self.simple_check(s, table)
        except ValueError:
            if not self.mysql:
                raise
            s.pos = start
            try:
                s.expect("(")
                expression = self.check_expression(s, table)
                s.expect(")")
                render_check(expression, {col.id: col for col in table.columns}, identifier)
            except (ValueError, RecursionError) as exc:
                raise ValueError(f"{table.name}: 복합 CHECK를 안전하게 변환할 수 없습니다. {exc}") from exc
            table.imported_checks.append(expression)
            self.conversion(table.name, "복합 CHECK", "SQLite CHECK",
                            "비교 규칙은 SQLite 저장형과 COLLATE에 따릅니다.")

    def check_expression(self, s, table, depth=0):
        require(depth < 24, "CHECK 괄호 깊이 제한을 초과했습니다.")

        def operand():
            if s.accept("CAST", "("):
                col = column_ids(table, [s.name()])[0]
                s.expect("AS", "DATE", ")")
                return ["date", ["column", col]]
            if s.accept("JSON_VALID", "("):
                col = column_ids(table, [s.name()])[0]
                s.expect(")")
                return ["json_valid", ["column", col]]
            word = s.peek()
            if word == "NULL" or word == "TRUE" or word == "FALSE" or re.match(r"['0-9.-]", word):
                return ["literal", s.scalar(exact=exact)]
            return ["column", column_ids(table, [s.name()])[0]]

        def predicate():
            nonlocal exact
            if s.accept("("):
                value = self.check_expression(s, table, depth+1)
                s.expect(")")
                return value
            exact = False
            left = operand()
            exact = left[0] == "column" and is_exact_text(find(table.columns, left[1], table.name))
            if s.accept("BETWEEN"):
                low = operand()
                s.expect("AND")
                return ["BETWEEN", left, low, operand()]
            if s.peek() in ("IN", "NOT"):
                negated = s.accept("NOT")
                s.expect("IN")
                return ["NOT IN" if negated else "IN", left, *s.group(operand)]
            if s.accept("IS"):
                op = "IS NOT" if s.accept("NOT") else "IS"
                s.expect("NULL")
                return [op, left, ["literal", None]]
            if s.peek() in OPS | {"REGEXP"}:
                return [s.take().upper(), left, operand()]
            require(left[0] == "json_valid", "CHECK 비교 연산자가 필요합니다.")
            return left

        def conjunction():
            node = predicate()
            while s.accept("AND"):
                node = ["AND", node, predicate()]
            return node

        exact = False
        node = conjunction()
        while s.accept("OR"):
            node = ["OR", node, conjunction()]
        return node

    def simple_check(self, s, table):
        s.expect("(")
        if self.mysql and s.accept("JSON_VALID", "("):
            col = find(table.columns, s.name(), table.name)
            s.expect(")", ")")
            require(col.type == "TEXT", "JSON_VALID 검사에는 텍스트 컬럼이 필요합니다.")
            if col.source.type != "JSON":
                self.conversion(table.name + "." + col.name, col.source.type + " CHECK JSON_VALID",
                                "TEXT + JSON 유효성 검사", "JSON 문자열과 유효성 제약을 보존합니다.")
                col.source.type = "JSON"
            return
        name = s.name()
        col = find(table.columns, name, table.name)
        op = s.take().upper()
        def value():
            return convert_value(col, s.scalar(exact=self.mysql and is_exact_text(col)))

        values = s.group(value) if op == "IN" else [value()]
        s.expect(")")
        table.checks.append(Check(column=col.id, op="!=" if op == "<>" else op, values=values))

    def column(self, s, table, name):
        type_name = s.take().upper()
        label = table.name + "." + name
        source = SourceColumn(type=type_name) if self.mysql else None
        if not self.mysql:
            require(type_name in ("INTEGER", "TEXT", "REAL", "BLOB", "NUMERIC"),
                    f"{label}: 지원하지 않는 SQLite 자료형 {type_name}입니다.")
            target = type_name
        elif type_name in ("VARCHAR", "CHAR"):
            lengths = s.group(s.scalar)
            require(len(lengths) == 1 and type(lengths[0]) is int and 1 <= lengths[0] <= 65535,
                    f"{label}: 문자열 길이가 올바르지 않습니다.")
            source.length = lengths[0]
            target = "TEXT"
            self.conversion(label, f"{type_name}({source.length})", "TEXT + CHECK",
                            "문자 길이를 검사합니다. CHAR 패딩 및 비교 규칙은 SQLite와 다릅니다.")
        elif type_name in ("ENUM", "SET"):
            source.choices = s.group(s.scalar)
            require(len(source.choices) <= (64 if type_name == "SET" else 80) and
                    all(type(value) is str and "\x00" not in value and len(value) <= 400 for value in source.choices)
                    and len(set(source.choices)) == len(source.choices),
                    f"{label}: 지원하지 않는 {type_name} 목록입니다.")
            require(type_name != "SET" or all(value and "," not in value for value in source.choices),
                    f"{label}: 빈 항목이나 쉼표를 포함한 SET은 안전하게 복원할 수 없습니다.")
            target = "TEXT"
            self.conversion(label, type_name, "TEXT + CHECK", "정의된 값을 검사합니다. 숫자 입력과 선언 순서 정렬은 지원하지 않습니다.")
        elif type_name in ("DECIMAL", "DEC", "FIXED", "NUMERIC"):
            numbers = s.group(s.scalar) if s.peek() == "(" else [10, 0]
            require(1 <= len(numbers) <= 2 and all(type(n) is int for n in numbers),
                    f"{label}: DECIMAL 정밀도가 올바르지 않습니다.")
            precision, scale = numbers if len(numbers) == 2 else (numbers[0], 0)
            require(1 <= precision <= 65 and 0 <= scale <= min(precision, 38), f"{label}: DECIMAL 범위를 벗어났습니다.")
            source.type, source.precision, source.scale = "DECIMAL", precision, scale
            target = "TEXT"
            self.conversion(label, f"DECIMAL({precision},{scale})", "정확한 고정소수점 TEXT + CHECK",
                            "모든 자릿수를 보존합니다. SQLite 숫자 집계·CAST·일반 정렬은 원본 의미와 다를 수 있습니다.")
        elif type_name in ("DATE", "DATETIME", "TIMESTAMP", "TIME"):
            target = "TEXT"
            if s.peek() == "(":
                precision = s.group(s.scalar)
                require(len(precision) == 1 and type(precision[0]) is int and 0 <= precision[0] <= 6,
                        f"{label}: 소수초 정밀도가 올바르지 않습니다.")
                source.precision = precision[0]
            self.conversion(label, type_name, "TEXT", "덤프의 값을 유지합니다. 날짜 검증과 세션 시간대 변환은 적용하지 않습니다.")
        elif type_name in INTEGER_BITS or type_name == "BOOL":
            if type_name == "BOOL":
                source.type = "BOOLEAN"
            target = "INTEGER"
            if s.peek() == "(":
                widths = s.group(s.scalar)
                require(len(widths) == 1 and type(widths[0]) is int, f"{label}: 정수 표시 폭이 올바르지 않습니다.")
        elif type_name in ("DOUBLE", "FLOAT", "REAL"):
            target = "REAL"
            s.accept("PRECISION")
            self.conversion(label, type_name, target, "덤프의 근삿값을 IEEE 754 실수로 저장합니다. 원본 FLOAT 정밀도와 다를 수 있습니다.")
        elif type_name in ("TEXT", "TINYTEXT", "MEDIUMTEXT", "LONGTEXT", "JSON"):
            target = "TEXT"
        elif type_name in ("BINARY", "VARBINARY"):
            lengths = s.group(s.scalar)
            require(len(lengths) == 1 and type(lengths[0]) is int and 1 <= lengths[0] <= 65535,
                    f"{label}: 바이너리 길이가 올바르지 않습니다.")
            source.length = lengths[0]
            target = "BLOB"
        elif type_name in ("BLOB", "TINYBLOB", "MEDIUMBLOB", "LONGBLOB"):
            target = "BLOB"
        else:
            raise ValueError(f"{label}: 안전하게 표현할 수 없는 자료형 {type_name}입니다.")
        if source and s.accept("UNSIGNED"):
            require(source.type in INTEGER_BITS or source.type == "DECIMAL", f"{label}: 지원하지 않는 UNSIGNED 자료형입니다.")
            source.unsigned = True
            if source.type == "BIGINT":
                target = "TEXT"
            self.conversion(label, "UNSIGNED", target + " + CHECK", "부호와 범위를 보존합니다. 넓은 정수는 문자열로 조회됩니다.")
        col = Column(id=str(uuid4()), name=name, type=target, source=source)
        table.columns.append(col)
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
                aliases = {"NOW": "CURRENT_TIMESTAMP", "LOCALTIME": "CURRENT_TIMESTAMP",
                           "LOCALTIMESTAMP": "CURRENT_TIMESTAMP", "CURDATE": "CURRENT_DATE", "CURTIME": "CURRENT_TIME"}
                if source and s.peek() in ("CURRENT_TIMESTAMP", "CURRENT_DATE", "CURRENT_TIME", *aliases):
                    dynamic = s.take().upper()
                    if s.accept("("):
                        if not s.accept(")"):
                            precision = s.scalar()
                            require(type(precision) is int and 0 <= precision <= 6 and
                                    (precision == 0 or source.type != "DATE"), f"{label}: 동적 기본값 정밀도가 올바르지 않습니다.")
                            source.default_expression_precision = precision
                            s.expect(")")
                    dynamic = aliases.get(dynamic, dynamic)
                    allowed = {"DATE": "CURRENT_DATE", "TIME": "CURRENT_TIME",
                               "DATETIME": "CURRENT_TIMESTAMP", "TIMESTAMP": "CURRENT_TIMESTAMP"}
                    require(allowed.get(source.type) == dynamic,
                            f"{label}: 자료형에 일치하는 날짜·시간 기본값만 보존할 수 있습니다.")
                    col.source.default_expression = dynamic
                    self.conversion(label, dynamic, dynamic, "새 행은 SQLite UTC 기준으로 생성됩니다. "
                                    "소수초 시계는 밀리초까지이며 초과 자리는 0으로 채웁니다. 기존 저장값은 유지됩니다.")
                else:
                    col.default = convert_value(col, s.scalar(exact=self.mysql and is_exact_text(col)))
                    col.explicit_default_null = col.default is None
                    require(not isinstance(col.default, bytes), f"{label}: 바이너리 기본값은 지원하지 않습니다.")
                if grouped:
                    s.expect(")")
            elif source and feature == "GENERATED":
                s.expect("ALWAYS", "AS", "(", "CASE", "WHEN")
                condition = s.name()
                s.expect("IS", "NULL", "THEN")
                result = s.name()
                if s.accept("ELSE"):
                    s.expect("NULL")
                s.expect("END", ")", "STORED")
                source.generated_if_null = [condition, result]
                self.conversion(label, "GENERATED CASE ... IS NULL", "SQLite STORED",
                                "계산 규칙을 유지하며 값은 직접 수정할 수 없습니다.")
            elif source and feature == "ON":
                s.expect("UPDATE", "CURRENT_TIMESTAMP")
                if s.accept("("):
                    if not s.accept(")"):
                        precision = s.scalar()
                        require(type(precision) is int and 0 <= precision <= 6, f"{label}: ON UPDATE 정밀도가 올바르지 않습니다.")
                        source.on_update_precision = precision
                        s.expect(")")
                require(source.type in ("DATETIME", "TIMESTAMP"), f"{label}: 시간 컬럼만 ON UPDATE를 지원합니다.")
                source.on_update_current_timestamp = True
                self.conversion(label, "ON UPDATE CURRENT_TIMESTAMP", "원본 설정 보존",
                                "SQLite 행 수정 시 이 값은 자동 갱신되지 않습니다. 외부 DBMS용 DDL에는 다시 출력합니다.")
            elif source and feature in ("CHARACTER", "COLLATE"):
                if feature == "CHARACTER":
                    s.expect("SET")
                self.collation(label, source, "CHARSET" if feature == "CHARACTER" else "COLLATE", s.name())
            elif feature == "CHECK":
                self.check(s, table)
            elif feature == "REFERENCES":
                s.pos -= 1
                self.fk(s, table, [col.name])
            elif self.mysql and feature == "AUTO_INCREMENT":
                require(not table.autoincrement, "AUTO_INCREMENT 중복입니다.")
                require(col.source.type in INTEGER_BITS, f"{label}: AUTO_INCREMENT에는 정수 컬럼이 필요합니다.")
                if col.type == "TEXT":
                    col.type = "INTEGER"
                    self.conversion(label, "BIGINT UNSIGNED AUTO_INCREMENT", "SQLite INTEGER AUTOINCREMENT",
                                    "기존 값과 다음 번호는 보존합니다. 향후 생성 범위는 SQLite 64비트 부호 있는 정수로 제한됩니다.")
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
        for col in table.columns:
            if col.source and col.source.generated_if_null:
                col.source.generated_if_null = [find(table.columns, ref, table.name).id
                                                for ref in col.source.generated_if_null]
        for item in constraints:
            if item.accept("CONSTRAINT"):
                label = item.take()
                require(bool(re.fullmatch(r"`(?:``|[^`]){1,128}`|[A-Za-z_][A-Za-z_0-9]{0,63}", label)),
                        f"{table.name}: 지원하지 않는 제약조건 이름입니다.")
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
                require(type(value) is int and 1 <= value < 2**63 and name.lower() in self.sequence, "AUTO_INCREMENT 옵션이 올바르지 않습니다.")
                self.sequence[name.lower()] = (self.sequence[name.lower()][0], value - 1)
            elif option in ("ROW_FORMAT", "KEY_BLOCK_SIZE", "STATS_PERSISTENT", "STATS_AUTO_RECALC"):
                value = s.take()
                self.conversion(name, f"{option}={value}", "SQLite 기본 저장 방식",
                                "원본 저장소의 물리 옵션은 SQLite에서 적용하지 않습니다.")
            elif option == "COMMENT":
                table.description = s.scalar()
                require(type(table.description) is str, "COMMENT에는 문자열이 필요합니다.")
            elif option == "ENGINE":
                engine = s.name()
                require(engine.upper() in ("INNODB", "MYISAM", "ARIA"), "지원하지 않는 테이블 엔진입니다.")
                self.conversion(name, engine, "SQLite", "스토리지 엔진은 변경되며 선언된 외래키를 검사합니다.")
            elif option in ("CHARSET", "COLLATE"):
                value = s.name()
                self.collation(name, table, option, value)
            else:
                raise ValueError(f"{name}: 지원하지 않는 테이블 옵션 {option}입니다.")
        require(s.done(), f"{name}: 생성 컬럼·STRICT·WITHOUT ROWID 등 미지원 테이블 정의입니다.")
        if self.namespace_charset and not table.source_charset:
            self.collation(name, table, "CHARSET", self.namespace_charset)
        if self.namespace_collation and not table.source_collation and table.source_charset == self.namespace_charset:
            self.collation(name, table, "COLLATE", self.namespace_collation)

    def collation(self, location, obj, option, value):
        value = value.lower()
        charsets = ("utf8", "utf8mb3", "utf8mb4", "latin1", "ascii", "binary")
        require(value in charsets if option == "CHARSET" else
                any(value.startswith(charset + "_") for charset in charsets) or value == "binary",
                f"{location}: 지원하지 않는 문자셋 또는 COLLATE {value}입니다.")
        field = "charset" if option == "CHARSET" else "collation"
        if isinstance(obj, Table):
            field = "source_" + field
        setattr(obj, field, value)
        self.conversion(location, f"{option}={value}", "SQLite BINARY / UTF-8 업로드",
                        "원본 식별자는 보존합니다. 대소문자·악센트·후행 공백 비교, UNIQUE/FK 동작과 정렬은 달라질 수 있습니다.")

    def insert(self, s):
        s.expect("INTO")
        table = find(self.design.tables, s.name(), "INSERT 대상")
        target = [col.name.lower() for col in table.columns]
        generated = {col.name.lower(): col for col in table.columns if col.source and col.source.generated_if_null}
        explicit = s.peek() == "("
        columns = [name.lower() for name in s.group(s.name)] if explicit else target
        if generated and not explicit and s.peek() == "VALUES":
            # MariaDB dump versions may include computed values or omit generated columns.
            end = s.values.index(")", s.pos + 2) if ")" in s.values[s.pos + 2:] else s.pos + 2
            width = 1 + s.values[s.pos + 2:end].count(",")
            if width == len(target) - len(generated):
                columns = [name for name in target if name not in generated]
        require(len(set(columns)) == len(columns) and set(columns) <= set(target),
                "INSERT 컬럼이 중복되었거나 원본 테이블에 없습니다.")
        by_name = {col.name.lower(): col for col in table.columns}
        missing = [col for col in table.columns if col.name.lower() not in columns]
        require(not missing or self.mysql and all(
            col.name.lower() in generated or not (col.source and col.source.default_expression) and
            not (table.autoincrement and col.id in table.primary_key) and
            (col.default is not None or not col.not_null and col.id not in table.primary_key)
            for col in missing
        ), f"{table.name}: 생략된 값의 원본 기본값 또는 자동 증가 값을 확정할 수 없습니다.")
        s.expect("VALUES")
        rows = self.rows[table.name.lower()]
        while True:
            s.expect("(")
            row = {}
            for i, name in enumerate(columns):
                if i:
                    s.expect(",")
                col = by_name[name]
                if name in generated and s.accept("DEFAULT"):
                    continue
                value = s.scalar(exact=self.mysql and is_exact_text(col))
                row[name] = convert_value(col, value)
            s.expect(")")
            known = {col.id: row.get(col.name.lower(), col.default) for col in table.columns}
            for name, col in generated.items():
                condition, result = col.source.generated_if_null
                calculated = known[result] if known[condition] is None else None
                require(name not in row or row[name] == calculated,
                        f"{table.name}.{col.name}: 저장된 생성 컬럼이 계산 결과와 다릅니다.")
                known[col.id] = convert_value(col, calculated)
            rows.append(tuple(known[col.id] for col in table.columns))
            self.cells += len(row)
            require(self.cells <= MAX_CELLS, "전체 셀 수 제한을 초과했습니다.")
            require(len(rows) <= MAX_ROWS, "행 수 제한을 초과했습니다.")
            if not s.accept(","):
                break

    def select_namespace(self, name):
        require((self.namespace is None and not self.rows) or (self.namespace is not None and self.namespace.casefold() == name.casefold()),
                "여러 데이터베이스를 전환하는 덤프는 하나의 SQLite 프로젝트로 안전하게 변환할 수 없습니다.")
        self.namespace = name

    def statement(self, words):
        s = Statement(words, self.mysql)
        if self.mysql and s.accept("CREATE", "DATABASE"):
            require(not self.rows, "테이블 정의 이후의 CREATE DATABASE는 지원하지 않습니다.")
            s.accept("IF", "NOT", "EXISTS")
            self.select_namespace(s.name())
            if s.accept("DEFAULT", "CHARACTER", "SET"):
                charset = s.name().lower()
                require(charset in ("utf8", "utf8mb3", "utf8mb4"), "지원하지 않는 데이터베이스 기본 문자셋입니다.")
                self.namespace_charset = charset
            if s.accept("COLLATE"):
                collation = s.name().lower()
                require(collation.startswith(("utf8_", "utf8mb3_", "utf8mb4_")), "지원하지 않는 데이터베이스 기본 COLLATE입니다.")
                self.namespace_collation = collation
        elif self.mysql and s.accept("USE"):
            self.select_namespace(s.name())
        elif s.accept("CREATE", "TABLE"):
            self.table(s)
        elif self.mysql and s.accept("DROP", "VIEW", "IF", "EXISTS"):
            s.name()
        elif self.mysql and s.accept("CREATE", "VIEW"):
            name = s.name()
            require("AS" in [word.upper() for word in s.values[s.pos:]],
                    f"{name}: VIEW 정의를 식별할 수 없습니다.")
            self.omitted_view(" ".join(words))
            s.pos = len(s.values)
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
            writable = [(i, column) for i, column in enumerate(table.columns)
                        if not (column.source and column.source.generated_if_null)]
            values = ", ".join("?" for _ in writable)
            fields = ", ".join(identifier(col.name) for _, col in writable)
            try:
                db.executemany(f"INSERT INTO {name} ({fields}) VALUES ({values})",
                               (tuple(row[i] for i, _ in writable) for row in rows))
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"{table.name}: 값 범위·CHECK·고유성·NOT NULL 제약을 SQLite에서 보존할 수 없습니다.") from exc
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
        failure = db.execute("PRAGMA foreign_key_check").fetchone()
        require(failure is None, f"{failure[0] if failure else ''}: SQLite 외래키 검사에 실패했습니다. "
                "원본 행 누락 또는 문자 비교 규칙 차이를 확인하세요.")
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
            elif re.search(r"(?im)\bENGINE\s*=|\bAUTO_INCREMENT\b|\bUNSIGNED\b|\bENUM\s*\(", source):
                dialect = "MySQL"
            elif re.search(r"(?im)^\s*(?:CREATE\s+TABLE|BEGIN\b|PRAGMA\b)", source):
                dialect = "SQLite SQL"
            require(dialect != "확인 불가", "지원하는 SQL 덤프 형식을 확인할 수 없습니다.")
            plan.report["engine"] = dialect
            plan.mysql = dialect in ("MySQL", "MariaDB")
            words = []
            for word in tokens(source, plan.mysql, deadline, view_notice=plan.omitted_view):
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
