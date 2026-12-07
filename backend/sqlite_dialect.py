"""SQLite DDL generation and validation."""
import math
import re
import sqlite3
from contextlib import closing

from backend.import_checks import render_check
from backend.schema_names import lookup_identified
from backend.import_types import comparison_sql, convert_value, domain_sql, is_exact_text


def identifier(name):
    if not (re.fullmatch(r"[A-Za-z_가-힣][A-Za-z_0-9가-힣]{0,62}", name)) or name.lower().startswith("sqlite_"):
        raise ValueError(f"지원하지 않는 SQLite 식별자: {name}")
    return '"' + name + '"'


def literal(column, value):
    if column.type == "TEXT" and type(value) is str and "\x00" not in value and len(value) <= 4000:
        return "'" + value.replace("'", "''") + "'"
    if column.type != "TEXT" and type(value) is bool and column.type in ("INTEGER", "NUMERIC"):
        return str(int(value))
    if type(value) is int and -(2**63) <= value < 2**63 and column.type in ("INTEGER", "REAL", "NUMERIC"):
        return str(value)
    if type(value) is float and math.isfinite(value) and column.type in ("REAL", "NUMERIC"):
        return repr(value)
    raise ValueError(f"{column.name}: 자료형과 맞지 않는 CHECK 또는 DEFAULT 값입니다.")


def compile_sql(design):
    tables = lookup_identified(design.tables, "테이블", identifier)
    if any(table.name.lower().startswith("_chatdbt_") for table in tables.values()):
        raise ValueError("_chatdbt_ 접두사는 서버용으로 예약되어 있습니다.")
    columns = {tid: lookup_identified(table.columns, table.name, identifier) for tid,table in tables.items()}

    def names(tid, ids):
        if not ids or len(ids) != len(set(ids)) or any(cid not in columns[tid] for cid in ids):
            raise ValueError(f"{tables[tid].name}: 제약조건의 컬럼 참조가 잘못되었습니다.")
        return ", ".join(identifier(columns[tid][cid].name) for cid in ids)

    keys = {tid: {tuple(row) for row in [t.primary_key, *t.unique_keys] if row}
            | {(c.id,) for c in t.columns if c.unique} for tid,t in tables.items()}
    index_lines = []
    index_names = {table.name.lower() for table in design.tables}
    lines = ["PRAGMA foreign_keys = ON;"]
    for table in design.tables:
        if not table.columns or (not table.primary_key and not table.imported):
            raise ValueError(f"{table.name}: 컬럼과 기본키가 필요합니다.")
        tid = table.id
        definitions = []
        if table.autoincrement:
            names(tid, table.primary_key)
            if len(table.primary_key) != 1 or columns[tid][table.primary_key[0]].type != "INTEGER":
                raise ValueError("AUTOINCREMENT에는 단일 INTEGER 기본키가 필요합니다.")
        for col in table.columns:
            if col.native is not None or col.type not in {"INTEGER", "TEXT", "REAL", "BLOB", "NUMERIC"}:
                raise ValueError("SQLite에서 지원하지 않는 컬럼 자료형 또는 옵션입니다.")
            part = f"{identifier(col.name)} {col.type}"
            if col.not_null or (not table.imported and col.id in table.primary_key):
                part += " NOT NULL"
            if table.autoincrement and col.id in table.primary_key:
                part += " PRIMARY KEY AUTOINCREMENT"
            source = col.source
            if source and source.generated_if_null:
                refs = source.generated_if_null
                if (len(refs) != 2 or any(ref not in columns[tid] or
                        (columns[tid][ref].source and columns[tid][ref].source.generated_if_null) for ref in refs)
                        or columns[tid][refs[1]].type != col.type or col.id in table.primary_key
                        or col.default is not None or col.explicit_default_null or source.default_expression):
                    raise ValueError(f"{table.name}.{col.name}: 지원하지 않는 생성 컬럼 참조 또는 제약입니다.")
                condition, result = (identifier(columns[tid][ref].name) for ref in refs)
                part += f" GENERATED ALWAYS AS (CASE WHEN {condition} IS NULL THEN {result} END) STORED"
            elif source and source.default_expression:
                precision = source.default_expression_precision
                if precision and source.default_expression in ("CURRENT_TIMESTAMP", "CURRENT_TIME"):
                    fmt = "%Y-%m-%d %H:%M:%f" if source.default_expression == "CURRENT_TIMESTAMP" else "%H:%M:%f"
                    base_length = 20 if source.default_expression == "CURRENT_TIMESTAMP" else 9
                    part += f" DEFAULT (substr(strftime('{fmt}', 'now') || '000', 1, {base_length + precision}))"
                else:
                    part += " DEFAULT " + source.default_expression
            elif col.default is not None:
                part += " DEFAULT " + literal(col, convert_value(col, col.default))
            elif col.explicit_default_null:
                part += " DEFAULT NULL"
            if source and (domain := domain_sql(col, identifier(col.name))):
                part += f" CHECK ({identifier(col.name)} IS NULL OR ({domain}))"
            definitions.append(part)
        if table.primary_key and not table.autoincrement:
            definitions.append(f"PRIMARY KEY ({names(tid, table.primary_key)})")
        for index in table.indexes:
            if index.name.lower() in index_names or index.name.lower().startswith("_chatdbt_"):
                raise ValueError(f"중복 또는 예약 인덱스 이름: {index.name}")
            index_names.add(index.name.lower())
            index_lines.append(f"CREATE {'UNIQUE ' if index.unique else ''}INDEX {identifier(index.name)} "
                               f"ON {identifier(table.name)} ({names(tid, index.columns)});")
        if any(not key for key in table.unique_keys):
            raise ValueError(f"{table.name}: 빈 UNIQUE 제약조건입니다.")
        for key in sorted(keys[tid] - {tuple(table.primary_key)}):
            definitions.append(f"UNIQUE ({names(tid, key)})")
        for expression in table.imported_checks:
            definitions.append(f"CHECK ({render_check(expression, columns[tid], identifier, sqlite=True)})")
        for check in table.checks:
            col_name = names(tid, [check.column])
            column = columns[tid][check.column]
            if check.op != "IN" and len(check.values) != 1:
                raise ValueError(f"{table.name}: CHECK 비교에는 값 하나만 넣어야 합니다.")
            if is_exact_text(column):
                definition = comparison_sql(column, col_name, check.op, check.values)
            else:
                values = [literal(column, value) for value in check.values]
                right = "(" + ", ".join(values) + ")" if check.op == "IN" else values[0]
                definition = f"{col_name} {check.op} {right}"
            definitions.append(f"CHECK ({definition})")
        seen_fk = set()
        for fk in table.foreign_keys:
            local = names(tid, fk.columns)
            signature = (tuple(fk.columns), fk.target_table, tuple(fk.target_columns))
            if signature in seen_fk:
                raise ValueError(f"{table.name}: 중복 외래키입니다.")
            seen_fk.add(signature)
            target = tables.get(fk.target_table)
            if not target or len(fk.columns) != len(fk.target_columns) or tuple(fk.target_columns) not in (
                    keys[target.id] | {tuple(index.columns) for index in target.indexes if index.unique}):
                raise ValueError(f"{table.name}: 외래키 대상은 존재하는 PK 또는 UNIQUE 키여야 합니다.")
            remote = names(target.id, fk.target_columns)
            for left, right in zip(fk.columns, fk.target_columns):
                col = columns[tid][left]
                if not table.imported and col.type != columns[target.id][right].type:
                    raise ValueError(f"{table.name}.{col.name}: 외래키 자료형이 참조 컬럼과 다릅니다.")
                if "SET NULL" in (fk.on_delete, fk.on_update) and (col.not_null or (not table.imported and left in table.primary_key)):
                    raise ValueError(f"{table.name}.{col.name}: SET NULL에는 NULL 허용 컬럼이 필요합니다.")
            definitions.append(f"FOREIGN KEY ({local}) REFERENCES {identifier(target.name)} ({remote}) "
                               f"ON DELETE {fk.on_delete} ON UPDATE {fk.on_update}")
        lines.append(f"CREATE TABLE {identifier(table.name)} (\n    " + ",\n    ".join(definitions) + "\n);")
    return "\n\n".join(lines + index_lines) + "\n"


def validate_design(design):
    sql = compile_sql(design)
    with closing(sqlite3.connect(":memory:")) as conn:
        try:
            conn.executescript(sql)
            for table in design.tables:
                conn.execute(f"EXPLAIN INSERT INTO {identifier(table.name)} DEFAULT VALUES").fetchall()
            if conn.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("SQLite 외래키 검사에 실패했습니다.")
        except sqlite3.Error as exc:
            raise ValueError(f"SQLite 검증 실패: {exc}") from exc
    return sql
