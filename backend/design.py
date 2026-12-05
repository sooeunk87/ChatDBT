"""Project design model and deterministic SQLite compiler."""
import math
import re
import sqlite3
from contextlib import closing
from functools import reduce
from operator import or_
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, create_model


class Shape(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


Scalar = str | int | float | bool
DataType = Literal["INTEGER", "TEXT", "REAL", "BLOB", "NUMERIC"]


class ColumnSpec(Shape):
    name: str
    description: str = Field(default="", max_length=1000)
    type: DataType
    not_null: bool = False
    unique: bool = False
    default: Scalar | None = None


class Column(ColumnSpec):
    id: str
    explicit_default_null: bool = False


class ColumnPatch(Shape):
    name: str | None = None
    description: str | None = Field(default=None, max_length=1000)
    type: DataType | None = None
    not_null: bool | None = None
    unique: bool | None = None
    default: Scalar | None = None


class Check(Shape):
    column: str
    op: Literal["IN", "=", "!=", "<", "<=", ">", ">="]
    values: list[Scalar] = Field(min_length=1, max_length=80)


class ForeignSpec(Shape):
    columns: list[str] = Field(min_length=1)
    target_table: str
    target_columns: list[str] = Field(min_length=1)
    on_delete: Literal["NO ACTION", "RESTRICT", "SET NULL", "SET DEFAULT", "CASCADE"] = "NO ACTION"
    on_update: Literal["NO ACTION", "RESTRICT", "SET NULL", "SET DEFAULT", "CASCADE"] = "NO ACTION"


class ForeignKey(ForeignSpec):
    id: str


class Index(Shape):
    name: str
    columns: list[str]
    unique: bool = False


class Table(Shape):
    id: str
    name: str
    description: str = Field(default="", max_length=1000)
    columns: list[Column] = Field(default_factory=list, max_length=128)
    primary_key: list[str] = Field(default_factory=list)
    unique_keys: list[list[str]] = Field(default_factory=list, max_length=32)
    checks: list[Check] = Field(default_factory=list, max_length=64)
    foreign_keys: list[ForeignKey] = Field(default_factory=list, max_length=64)
    indexes: list[Index] = Field(default_factory=list, max_length=64)
    imported: bool = False
    autoincrement: bool = False


class Design(Shape):
    tables: list[Table] = Field(default_factory=list, max_length=80)


def identifier(name):
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", name) or name.lower().startswith("sqlite_"):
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


def lookup(items, label):
    result = {row.id: row for row in items}
    names = set()
    for row in items:
        identifier(row.name)
        if row.name.lower() in names:
            raise ValueError(f"{label}: 중복 이름 {row.name}")
        names.add(row.name.lower())
    if len(result) != len(items):
        raise ValueError(f"{label}: 중복 객체 ID")
    return result


def compile_sql(design):
    tables = lookup(design.tables, "테이블")
    if any(table.name.lower().startswith("_chatdbt_") for table in tables.values()):
        raise ValueError("_chatdbt_ 접두사는 서버용으로 예약되어 있습니다.")
    columns = {tid: lookup(table.columns, table.name) for tid,table in tables.items()}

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
            part = f"{identifier(col.name)} {col.type}"
            if col.not_null or (not table.imported and col.id in table.primary_key):
                part += " NOT NULL"
            if table.autoincrement and col.id in table.primary_key:
                part += " PRIMARY KEY AUTOINCREMENT"
            if col.default is not None:
                part += " DEFAULT " + literal(col, col.default)
            elif col.explicit_default_null:
                part += " DEFAULT NULL"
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
        for check in table.checks:
            col_name = names(tid, [check.column])
            values = [literal(columns[tid][check.column], value) for value in check.values]
            if check.op != "IN" and len(values) != 1:
                raise ValueError(f"{table.name}: CHECK 비교에는 값 하나만 넣어야 합니다.")
            right = "(" + ", ".join(values) + ")" if check.op == "IN" else values[0]
            definitions.append(f"CHECK ({col_name} {check.op} {right})")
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


class InitialTable(Shape):
    name: str
    description: str = Field(default="", max_length=1000)
    columns: list[ColumnSpec] = Field(min_length=1, max_length=128)
    primary_key: list[str] = Field(min_length=1)
    unique_keys: list[list[str]] = Field(default_factory=list, max_length=32)
    checks: list[Check] = Field(default_factory=list, max_length=64)
    foreign_keys: list[ForeignSpec] = Field(default_factory=list, max_length=64)


class InitialDesign(Shape):
    tables: list[InitialTable] = Field(min_length=1, max_length=80)


def find(items, ref, label):
    found = next((item for item in items if item.id == ref or getattr(item, "name", "").lower() == ref.lower()), None)
    if found is None:
        raise ValueError(f"{label}: 존재하지 않는 참조 {ref}")
    return found


def column_ids(table, names):
    return [find(table.columns, name, table.name).id for name in names]


def resolve_fk(design, table, spec, key_id):
    parent = find(design.tables, spec.target_table, "외래키 대상 테이블")
    return ForeignKey(id=key_id, columns=column_ids(table, spec.columns), target_table=parent.id,
                      target_columns=column_ids(parent, spec.target_columns),
                      on_delete=spec.on_delete, on_update=spec.on_update)


def initial_design(draft, initial):
    if draft.tables:
        raise ValueError("초기 설계는 빈 프로젝트에만 적용할 수 있습니다.")
    candidate = Design(tables=[
        Table(id=str(uuid4()), name=spec.name, description=spec.description,
              columns=[Column(id=str(uuid4()), **column.model_dump()) for column in spec.columns])
        for spec in initial.tables
    ])
    for table, spec in zip(candidate.tables, initial.tables):
        table.primary_key = column_ids(table, spec.primary_key)
        table.unique_keys = [column_ids(table, names) for names in spec.unique_keys]
        table.checks = [check.model_copy(update={"column": column_ids(table, [check.column])[0]}) for check in spec.checks]
        table.foreign_keys = [resolve_fk(candidate, table, fk, str(uuid4())) for fk in spec.foreign_keys]
    validate_design(candidate)
    return candidate, [f"{table.name} 테이블 추가" for table in candidate.tables], []


# Each action has its own allowed fields. Pydantic and the API share this contract.
OP_FIELDS = {
    "add_table": dict(name=str, description=str | None),
    "rename_table": dict(name=str | None, description=str | None),
    "drop_table": {},
    "add_column": dict(column=ColumnSpec),
    "edit_column": dict(target=str, column=ColumnPatch, clear_default=bool | None),
    "drop_column": dict(target=str),
    "set_keys": dict(primary_key=list[str] | None, unique_keys=list[list[str]] | None),
    "set_checks": dict(checks=list[Check]),
    "put_fk": dict(target=str | None, foreign_key=ForeignSpec),
    "drop_fk": dict(target=str),
}


def operation_model(op, fields):
    attributes = {"op": (Literal[op], ...)}
    if op != "add_table":
        attributes["table"] = (str, ...)
    attributes.update({name: (kind, None if type(None) in getattr(kind, "__args__", ()) else ...)
                       for name, kind in fields.items()})
    return create_model(op, __base__=Shape, **attributes)


Operations = reduce(or_, (operation_model(op, fields) for op, fields in OP_FIELDS.items()))


class Batch(Shape):
    operations: list[Operations] = Field(min_length=1, max_length=80)


def apply_batch(design, batch):
    candidate = design.model_copy(deep=True)
    changes, destructive = [], []
    labels = {"rename_table": "이름·설명 수정", "drop_table": "테이블 삭제",
              "add_column": "컬럼 추가", "edit_column": "컬럼 수정", "drop_column": "컬럼 삭제",
              "set_keys": "키 설정", "set_checks": "CHECK 설정", "put_fk": "외래키 설정", "drop_fk": "외래키 삭제"}

    for edit in batch.operations:
        op = edit.op
        if op == "add_table":
            if any(t.name.lower() == edit.name.lower() for t in candidate.tables):
                raise ValueError(f"중복 테이블 이름: {edit.name}")
            candidate.tables.append(Table(id=str(uuid4()), name=edit.name, description=edit.description or ""))
            changes.append(f"{edit.name} 테이블 추가")
            continue
        table = find(candidate.tables, edit.table, "테이블")
        if op == "rename_table":
            if edit.name is None and edit.description is None:
                raise ValueError("새 이름 또는 설명이 필요합니다.")
            if edit.name is not None:
                if any(t is not table and t.name.lower() == edit.name.lower() for t in candidate.tables):
                    raise ValueError(f"중복 테이블 이름: {edit.name}")
                table.name = edit.name
            if edit.description is not None:
                table.description = edit.description
        elif op == "drop_table":
            candidate.tables.remove(table)
            destructive.append(f"{table.name} 테이블 삭제")
        elif op == "add_column":
            if any(c.name.lower() == edit.column.name.lower() for c in table.columns):
                raise ValueError(f"{table.name}: 중복 컬럼 이름 {edit.column.name}")
            table.columns.append(Column(id=str(uuid4()), **edit.column.model_dump()))
        elif op == "edit_column":
            original = find(table.columns, edit.target, table.name)
            updates = edit.column.model_dump(exclude_none=True)
            if edit.clear_default:
                if "default" in updates:
                    raise ValueError("DEFAULT 설정과 삭제를 동시에 요청할 수 없습니다.")
                updates["default"] = None
                updates["explicit_default_null"] = False
            elif "default" in updates:
                updates["explicit_default_null"] = False
            if not updates:
                raise ValueError("수정할 컬럼 속성이 필요합니다.")
            if any(c is not original and c.name.lower() == updates.get("name", original.name).lower() for c in table.columns):
                raise ValueError(f"{table.name}: 중복 컬럼 이름 {updates['name']}")
            if edit.column.type and original.type != edit.column.type:
                destructive.append(f"{table.name}.{original.name} 자료형 변경")
            table.columns[table.columns.index(original)] = Column(**{**original.model_dump(), **updates})
        elif op == "drop_column":
            column = find(table.columns, edit.target, table.name)
            table.columns.remove(column)
            destructive.append(f"{table.name}.{column.name} 컬럼 삭제")
        elif op == "set_keys":
            if edit.primary_key is None and edit.unique_keys is None:
                raise ValueError("설정할 키가 필요합니다.")
            if edit.primary_key is not None:
                table.primary_key = column_ids(table, edit.primary_key)
            if edit.unique_keys is not None:
                table.unique_keys = [column_ids(table, names) for names in edit.unique_keys]
        elif op == "set_checks":
            table.checks = [check.model_copy(update={"column": column_ids(table, [check.column])[0]}) for check in edit.checks]
        elif op == "put_fk":
            old = find(table.foreign_keys, edit.target, "외래키") if edit.target is not None else None
            fk = resolve_fk(candidate, table, edit.foreign_key, old.id if old else str(uuid4()))
            if old:
                table.foreign_keys[table.foreign_keys.index(old)] = fk
            else:
                table.foreign_keys.append(fk)
        elif op == "drop_fk":
            table.foreign_keys.remove(find(table.foreign_keys, edit.target, "외래키"))
        changes.append(f"{table.name}: {labels[op]}")
    candidate = Design.model_validate(candidate.model_dump())
    validate_design(candidate)
    return candidate, changes, destructive
