"""Project design model and editing operations."""
from functools import reduce
from operator import or_
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, create_model


from backend import sqlite_dialect
from backend.sqlite_dialect import identifier, literal


class Shape(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


Scalar = str | int | float | bool
DataType = Literal["INTEGER", "TEXT", "REAL", "BLOB", "NUMERIC", "INT", "BIGINT", "DECIMAL", "VARCHAR", "DATE", "DATETIME", "BOOLEAN"]


class NativeColumn(Shape):
    length: int | None = None
    precision: int | None = None
    scale: int | None = None
    unsigned: bool = False
    auto_increment: bool = False
    current_timestamp: bool = False


class ColumnSpec(Shape):
    name: str
    description: str = Field(default="", max_length=1000)
    type: DataType
    not_null: bool = False
    unique: bool = False
    default: Scalar | None = None
    native: NativeColumn | None = Field(default=None, exclude_if=lambda value: value is None)


class SourceColumn(Shape):
    type: str
    length: int | None = None
    precision: int | None = None
    scale: int | None = None
    unsigned: bool = False
    choices: list[str] = Field(default_factory=list, max_length=80)
    charset: str | None = None
    collation: str | None = None
    default_expression: Literal["CURRENT_TIMESTAMP", "CURRENT_DATE", "CURRENT_TIME"] | None = None
    on_update_current_timestamp: bool = False
    default_expression_precision: int | None = Field(default=None, ge=0, le=6, exclude_if=lambda value: value is None)
    generated_if_null: list[str] | None = Field(default=None, exclude_if=lambda value: value is None)
    on_update_precision: int | None = Field(default=None, ge=0, le=6, exclude_if=lambda value: value is None)


class Column(ColumnSpec):
    id: str
    source: SourceColumn | None = Field(default=None, exclude_if=lambda value: value is None)
    explicit_default_null: bool = False


class ColumnPatch(Shape):
    name: str | None = None
    description: str | None = Field(default=None, max_length=1000)
    type: DataType | None = None
    not_null: bool | None = None
    unique: bool | None = None
    default: Scalar | None = None
    native: NativeColumn | None = Field(default=None, exclude_if=lambda value: value is None)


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


class IndexSpec(Shape):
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
    source_charset: str | None = Field(default=None, exclude_if=lambda value: value is None)
    source_collation: str | None = Field(default=None, exclude_if=lambda value: value is None)
    imported_checks: list[list] = Field(default_factory=list, max_length=64, exclude_if=lambda value: not value)
    imported: bool = False
    autoincrement: bool = False


class Design(Shape):
    tables: list[Table] = Field(default_factory=list, max_length=80)


def compile_sql(design):
    return sqlite_dialect.compile_sql(design)


def validate_design(design):
    return sqlite_dialect.validate_design(design)


class InitialTable(Shape):
    name: str
    description: str = Field(default="", max_length=1000)
    columns: list[ColumnSpec] = Field(min_length=1, max_length=128)
    primary_key: list[str] = Field(min_length=1)
    unique_keys: list[list[str]] = Field(default_factory=list, max_length=32)
    checks: list[Check] = Field(default_factory=list, max_length=64)
    foreign_keys: list[ForeignSpec] = Field(default_factory=list, max_length=64)

    indexes: list[IndexSpec] = Field(default_factory=list, max_length=64)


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
        table.indexes = [Index(name=i.name, columns=column_ids(table, i.columns), unique=i.unique) for i in spec.indexes]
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
    "set_indexes": dict(indexes=list[IndexSpec]),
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
              "set_keys": "키 설정", "set_indexes": "인덱스 설정", "set_checks": "CHECK 설정", "put_fk": "외래키 설정", "drop_fk": "외래키 삭제"}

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
            if original.source and ("type" in updates and updates["type"] != original.type or "native" in updates):
                raise ValueError("가져온 컬럼의 원본 값과 제약을 보존하려면 자료형을 유지해야 합니다.")
            if edit.clear_default or "default" in updates:
                if original.source and original.source.default_expression:
                    updates["source"] = original.source.model_copy(update={"default_expression": None}).model_dump()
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
        elif op == "set_indexes":
            table.indexes = [Index(name=i.name, columns=column_ids(table, i.columns), unique=i.unique) for i in edit.indexes]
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

def compare_design(saved, candidate, built):
    """Validate a manual snapshot and classify changes by persistent object ID."""
    validate_design(candidate)
    counts = dict(added=0, modified=0, deleted=0)
    risks = []
    old_tables = {table.id: table for table in saved.tables}
    new_tables = {table.id: table for table in candidate.tables}
    for tid, old in old_tables.items():
        table = new_tables.get(tid)
        if table is None:
            counts["deleted"] += 1
            risks.append(f"테이블 삭제 — {old.name}")
            continue
        if old.imported_checks != table.imported_checks:
            raise ValueError(f"{table.name}: 가져온 복합 CHECK는 수정할 수 없습니다.")
        if (old.imported, old.autoincrement, old.source_charset, old.source_collation) != (
            table.imported, table.autoincrement, table.source_charset, table.source_collation
        ):
            raise ValueError(f"{table.name}: 가져온 테이블의 원본 옵션을 변경할 수 없습니다.")
        if (old.name, old.description) != (table.name, table.description):
            counts["modified"] += 1
        columns = {column.id: column for column in table.columns}
        old_columns = {column.id: column for column in old.columns}
        for cid, previous in old_columns.items():
            column = columns.get(cid)
            name = f"{table.name}.{column.name if column else previous.name}"
            if column is None:
                counts["deleted"] += 1
                risks.append(f"컬럼 삭제 — {name}")
                continue
            if previous.source:
                if column.source != previous.source or column.type != previous.type:
                    raise ValueError(f"{name}: 가져온 컬럼의 원본 속성과 자료형을 유지해야 합니다.")
            elif column.source:
                raise ValueError(f"{name}: 원본 컬럼 속성을 설정할 수 없습니다.")
            if column != previous:
                counts["modified"] += 1
                if column.type != previous.type:
                    risks.append(f"자료형 변경 — {name} · {previous.type} → {column.type}")
                if built and ((column.not_null and not previous.not_null) or (column.unique and not previous.unique)):
                    risks.append(f"컬럼 제약 강화 — {name}")
        for cid in columns.keys() - old_columns.keys():
            column = columns[cid]
            if column.source or column.explicit_default_null:
                raise ValueError(f"{table.name}.{column.name}: 원본 속성을 설정할 수 없습니다.")
            counts["added"] += 1
            if built and (column.not_null and column.default is None or column.unique):
                risks.append(f"필수값 또는 고유 제약 추가 — {table.name}.{column.name}")
        for attr, label in (
            ("primary_key", "기본키"), ("unique_keys", "UNIQUE"), ("checks", "CHECK"),
            ("indexes", "인덱스"), ("foreign_keys", "외래키"),
        ):
            before, after = getattr(old, attr), getattr(table, attr)
            if before != after:
                counts["modified"] += 1
                if attr in ("primary_key", "foreign_keys") or built and (
                    attr in ("unique_keys", "checks") and any(item not in before for item in after)
                    or attr == "indexes" and any(item.unique and item not in before for item in after)
                ):
                    risks.append(f"{label} 변경 — {table.name}")
    for tid in new_tables.keys() - old_tables.keys():
        table = new_tables[tid]
        if table.imported_checks or table.imported or table.autoincrement or table.source_charset or table.source_collation or any(
            col.source or col.explicit_default_null for col in table.columns
        ):
            raise ValueError(f"{table.name}: 새 테이블에 가져온 원본 속성을 설정할 수 없습니다.")
        counts["added"] += 1
    return counts, risks
