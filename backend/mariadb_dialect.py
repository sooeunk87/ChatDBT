"""Compile the supported InnoDB subset from stable design IDs."""
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from backend.import_checks import render_check
from backend.design import NativeColumn
from backend.schema_names import lookup_identified
from backend.import_types import INTEGER_BITS


def identifier(name):
    if not (re.fullmatch(r"[A-Za-z_가-힣][A-Za-z_0-9가-힣]{0,62}", name)):
        raise ValueError(f"Unsupported MariaDB identifier: {name}")
    return "`" + name + "`"


def string_literal(value):
    if "\x00" in value:
        raise ValueError("SQL 출력 문자열에 NUL을 사용할 수 없습니다.")
    return "'" + value.replace("\\", "\\\\").replace("'", "''") + "'"


def source_type(source):
    kind = source.type
    if kind in ("VARCHAR", "CHAR", "BINARY", "VARBINARY"):
        kind += f"({source.length})"
    elif kind == "DECIMAL":
        kind += f"({source.precision},{source.scale})"
    elif kind in ("DATETIME", "TIMESTAMP", "TIME") and source.precision:
        kind += f"({source.precision})"
    elif kind in ("ENUM", "SET"):
        kind += "(" + ", ".join(map(string_literal, source.choices)) + ")"
    return kind + (" UNSIGNED" if source.unsigned else "")


def column_type(column):
    if column.source:
        return source_type(column.source)
    native = column.native or NativeColumn()
    kind = column.type
    if kind not in {"INT", "BIGINT", "DECIMAL", "VARCHAR", "TEXT", "DATE", "DATETIME", "BOOLEAN"}:
        raise ValueError(f"{column.name}: unsupported MariaDB type")
    if native.length is not None and kind != "VARCHAR":
        raise ValueError(f"{column.name}: length requires VARCHAR")
    if (native.precision is not None or native.scale is not None) and kind != "DECIMAL":
        raise ValueError(f"{column.name}: precision and scale require DECIMAL")
    if kind == "VARCHAR":
        if native.length is None or not 1 <= native.length <= 16383:
            raise ValueError(f"{column.name}: VARCHAR length must be 1–16383")
        kind += f"({native.length})"
    if kind == "DECIMAL":
        precision, scale = native.precision, native.scale
        if precision is None or scale is None or not 1 <= precision <= 65 or not 0 <= scale <= min(precision, 30):
            raise ValueError(f"{column.name}: invalid DECIMAL precision or scale")
        kind += f"({precision},{scale})"
    if native.unsigned:
        if column.type not in {"INT", "BIGINT", "DECIMAL"}:
            raise ValueError(f"{column.name}: UNSIGNED requires a numeric type")
        kind += " UNSIGNED"
    return kind


def value_for(column, value):
    if value is None:
        return None
    kind = column.type
    native = column.native or NativeColumn()
    if kind in {"BIGINT", "DECIMAL"} and type(value) is int and abs(value) > 2**53 - 1:
        raise ValueError(f"{column.name}: 큰 정수는 문자열로 입력해 주세요.")
    try:
        if kind in {"INT", "BIGINT"}:
            if type(value) not in (str, int) or not re.fullmatch(r"-?[0-9]{1,20}", str(value)):
                raise ValueError
            number = int(value)
            bits = 32 if kind == "INT" else 64
            lower = 0 if native.unsigned else -(2 ** (bits - 1))
            upper = 2 ** (bits if native.unsigned else bits - 1)
            if not lower <= number < upper:
                raise ValueError
            return number
        if kind == "DECIMAL":
            if type(value) not in (str, int) or not re.fullmatch(r"-?[0-9]{1,65}(?:\.[0-9]{1,30})?", str(value)):
                raise ValueError
            number = Decimal(value)
            whole, _, fraction = str(value).lstrip("-").partition(".")
            if (native.unsigned and number < 0 or len(whole.lstrip("0")) > native.precision - native.scale
                    or len(fraction) > native.scale):
                raise ValueError
            return number
        if kind == "BOOLEAN":
            if type(value) not in (int, bool) or value not in (0, 1):
                raise ValueError
            return int(value)
        if type(value) is not str or "\x00" in value or len(value.encode("utf-8")) > 65535:
            raise ValueError
        if kind == "VARCHAR" and len(value) > native.length:
            raise ValueError
        if kind == "DATE":
            return date.fromisoformat(value).isoformat()
        if kind == "DATETIME":
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is not None or parsed.microsecond:
                raise ValueError
            return parsed.isoformat(sep=" ")
        return value
    except (ValueError, InvalidOperation) as exc:
        raise ValueError(f"{column.name}: invalid {kind} value") from exc


def literal(column, value):
    if column.source:
        kind = column.source.type
        if kind in INTEGER_BITS or kind in ("DECIMAL", "REAL", "FLOAT", "DOUBLE"):
            if type(value) not in (str, int, float, bool) or not re.fullmatch(
                r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", str(int(value) if type(value) is bool else value)
            ):
                raise ValueError(f"{column.name}: 잘못된 숫자 리터럴입니다.")
            return str(int(value) if type(value) is bool else value)
        if type(value) is str:
            return string_literal(value)
        raise ValueError(f"{column.name}: 지원하지 않는 원본 기본값입니다.")
    value = value_for(column, value)
    if value is None:
        return "NULL"
    if isinstance(value, str):
        return "CONVERT(X'" + value.encode("utf-8").hex() + "' USING utf8mb4)"
    return str(value)


def compile_statements(design, *, dialect="mariadb"):
    tables = lookup_identified(design.tables, "Tables", identifier)
    columns = {tid: lookup_identified(table.columns, table.name, identifier) for tid, table in tables.items()}
    primary = {tid: tuple(t.primary_key) for tid, t in tables.items()}
    unique = {tid: set(map(tuple, t.unique_keys)) | {(c.id,) for c in t.columns if c.unique}
              | {tuple(i.columns) for i in t.indexes if i.unique} | {primary[tid]} for tid, t in tables.items()}
    creates, foreign = [], []

    def names(table_id, ids, *, indexed=False):
        mapping = columns[table_id]
        if not ids or len(ids) != len(set(ids)) or not set(ids) <= mapping.keys():
            raise ValueError("Invalid constraint column references")
        if indexed and (len(ids) > 32 or any(column_type(mapping[c]).split("(")[0] in
                        {"TEXT", "BLOB", "TINYTEXT", "MEDIUMTEXT", "LONGTEXT", "TINYBLOB", "MEDIUMBLOB", "LONGBLOB"}
                        for c in ids) or sum(
                            (mapping[c].source or mapping[c].native).length * 4 if
                            column_type(mapping[c]).startswith(("VARCHAR(", "CHAR(")) else 32 for c in ids
                        ) > 3072):
            raise ValueError("Index columns exceed the supported InnoDB key range")
        return ", ".join(identifier(mapping[c].name) for c in ids)

    for tid, table in tables.items():
        name = identifier(table.name)
        if table.name.lower().startswith("_chatdbt_"):
            raise ValueError(f"{table.name}: reserved or SQLite-only table options")
        definitions = []
        for col in table.columns:
            native = col.native or NativeColumn()
            clause = f"{identifier(col.name)} {column_type(col)}"
            if col.not_null or col.id in primary[tid]:
                clause += " NOT NULL"
            automatic = native.auto_increment or (table.autoincrement and primary[tid] == (col.id,))
            if automatic:
                if primary[tid] != (col.id,) or (col.source.type if col.source else col.type) not in INTEGER_BITS:
                    raise ValueError("AUTO_INCREMENT requires a single integer primary key")
                if col.default is not None or col.explicit_default_null or native.current_timestamp:
                    raise ValueError("AUTO_INCREMENT cannot have a default")
                clause += " AUTO_INCREMENT"
            if col.source and col.source.generated_if_null:
                condition, result = (names(tid, [ref]) for ref in col.source.generated_if_null)
                clause += f" GENERATED ALWAYS AS (CASE WHEN {condition} IS NULL THEN {result} END) STORED"
            elif col.source and col.source.default_expression:
                expression = col.source.default_expression
                if col.source.default_expression_precision is not None:
                    expression += f"({col.source.default_expression_precision})"
                if dialect == "mysql" and (col.source.default_expression != "CURRENT_TIMESTAMP" or col.source.type not in ("DATETIME", "TIMESTAMP")):
                    expression = "(" + expression + ")"
                clause += " DEFAULT " + expression
            elif native.current_timestamp:
                if col.type != "DATETIME" or col.default is not None or col.explicit_default_null:
                    raise ValueError("CURRENT_TIMESTAMP requires DATETIME without another default")
                clause += " DEFAULT CURRENT_TIMESTAMP"
            elif col.default is not None:
                default = literal(col, col.default)
                if (col.source and (col.source.type == "JSON" or col.source.type.endswith(("TEXT", "BLOB"))) and dialect == "mysql"
                        or not col.source and col.type in {"VARCHAR", "TEXT", "DATE", "DATETIME"}):
                    default = f"({default})"
                clause += " DEFAULT " + default
            elif col.explicit_default_null:
                if col.not_null or col.id in primary[tid]:
                    raise ValueError("DEFAULT NULL requires a nullable column")
                clause += " DEFAULT NULL"
            if col.source and col.source.on_update_current_timestamp:
                clause += " ON UPDATE CURRENT_TIMESTAMP"
                if col.source.on_update_precision is not None:
                    clause += f"({col.source.on_update_precision})"
            definitions.append(clause)
        if table.primary_key:
            definitions.append(f"PRIMARY KEY ({names(tid, table.primary_key, indexed=True)})")
        unique_keys = set(map(tuple, table.unique_keys)) | {(col.id,) for col in table.columns if col.unique}
        for key in sorted(unique_keys - {primary[tid]}):
            definitions.append(f"UNIQUE ({names(tid, key, indexed=True)})")
        index_names = {"primary"}
        for index in table.indexes:
            if index.name.lower() in index_names:
                raise ValueError("Duplicate index name")
            index_names.add(index.name.lower())
            definitions.append(f"{'UNIQUE ' if index.unique else ''}KEY {identifier(index.name)} "
                               f"({names(tid, index.columns, indexed=True)})")
        for expression in table.imported_checks:
            definitions.append(f"CHECK ({render_check(expression, columns[tid], identifier, sqlite=False)})")
        for check in table.checks:
            column_name = names(tid, [check.column])
            values = [literal(columns[tid][check.column], value) for value in check.values]
            if check.op != "IN" and len(values) != 1:
                raise ValueError("CHECK comparison requires one value")
            rhs = "(" + ", ".join(values) + ")" if check.op == "IN" else values[0]
            definitions.append(f"CHECK ({column_name} {check.op} {rhs})")
        seen = set()
        for fk in table.foreign_keys:
            target = fk.target_table
            signature = (tuple(fk.columns), target, tuple(fk.target_columns))
            if signature in seen or target not in tables or len(fk.columns) != len(fk.target_columns):
                raise ValueError("Invalid or duplicate foreign key")
            seen.add(signature)
            local = names(tid, fk.columns, indexed=True)
            remote = names(target, fk.target_columns, indexed=True)
            if tuple(fk.target_columns) not in unique[target]:
                raise ValueError("Foreign key must reference a primary or unique key")
            actions = {fk.on_delete, fk.on_update}
            if "SET DEFAULT" in actions:
                raise ValueError("MariaDB InnoDB does not support SET DEFAULT")
            for left, right in zip(fk.columns, fk.target_columns):
                col = columns[tid][left]
                if column_type(col) != column_type(columns[target][right]):
                    raise ValueError("Foreign key column types must match")
                if "SET NULL" in actions and (col.not_null or left in primary[tid]):
                    raise ValueError("SET NULL requires nullable foreign key columns")
            foreign.append(f"ALTER TABLE {name} ADD FOREIGN KEY ({local}) "
                           f"REFERENCES {identifier(tables[target].name)} ({remote}) "
                           f"ON DELETE {fk.on_delete} ON UPDATE {fk.on_update}")
        creates.append(f"CREATE TABLE {name} (\n    " + ",\n    ".join(definitions)
                       + "\n) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin")
    return creates + foreign


def compile_sql(design, *, dialect="mariadb"):
    return "".join(statement + ";\n\n" for statement in compile_statements(design, dialect=dialect)).rstrip() + "\n"


validate_design = compile_sql
