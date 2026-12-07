"""Plan SQLite ALTER statements from stable design IDs."""
import sqlite3
from uuid import uuid4

from backend.sqlite_dialect import compile_sql, identifier, literal


def create_statements(design):
    statements = {}
    buffer = ""
    for line in compile_sql(design).splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            parts = buffer.strip().split(maxsplit=3)
            if parts[:2] == ["CREATE", "TABLE"]:
                statements[parts[2]] = buffer
            buffer = ""
    return statements


def rename_statements(changes, sql, occupied):
    staged = []
    for old, new in changes:
        if old == new:
            continue
        temporary = "_move_" + uuid4().hex
        while temporary.lower() in occupied:
            temporary = "_move_" + uuid4().hex
        occupied.add(temporary)
        staged.append((temporary, new))
        yield sql.format(identifier(old), identifier(temporary))
    for temporary, new in staged:
        yield sql.format(identifier(temporary), identifier(new))


def migration_plan(old, new):
    current = {table.id: table for table in old.tables}
    target = {table.id: table for table in new.tables}
    for tid, table in current.items():
        if tid not in target:
            raise ValueError(f"{table.name}: 기존 테이블 삭제 또는 재생성은 적용할 수 없습니다.")
    statements = list(rename_statements(
        [(table.name, target[tid].name) for tid, table in current.items()],
        "ALTER TABLE {} RENAME TO {}", {table.name.lower() for table in [*old.tables, *new.tables]},
    ))
    for tid, table in current.items():
        updated = target[tid]
        if table.model_dump(exclude={"name", "description", "columns"}) != updated.model_dump(
            exclude={"name", "description", "columns"}
        ):
            raise ValueError(f"{table.name}: 기존 키, 외래키 또는 CHECK 변경은 적용할 수 없습니다.")
        columns = {col.id: col for col in updated.columns}
        for col in table.columns:
            if col.id not in columns:
                raise ValueError(f"{table.name}.{col.name}: 기존 컬럼 삭제 또는 재생성은 적용할 수 없습니다.")
            if col.model_dump(exclude={"name", "description"}) != columns[col.id].model_dump(exclude={"name", "description"}):
                raise ValueError(f"{table.name}.{col.name}: 자료형 또는 기존 제약조건 변경은 적용할 수 없습니다.")
        if [col.id for col in table.columns] != [col.id for col in updated.columns[:len(table.columns)]]:
            raise ValueError(f"{table.name}: 기존 컬럼 순서는 변경할 수 없습니다.")
        quoted_table = identifier(updated.name)
        statements.extend(rename_statements(
            [(col.name, columns[col.id].name) for col in table.columns],
            f"ALTER TABLE {quoted_table} RENAME COLUMN {{}} TO {{}}",
            {col.name.lower() for col in [*table.columns, *updated.columns]},
        ))
        for col in updated.columns[len(table.columns):]:
            if col.unique:
                raise ValueError(f"{updated.name}.{col.name}: SQLite에서 UNIQUE 컬럼을 직접 추가할 수 없습니다.")
            definition = f"{identifier(col.name)} {col.type}"
            if col.not_null:
                if col.default is None:
                    raise ValueError(f"{updated.name}.{col.name}: NOT NULL 컬럼 추가에는 기본값이 필요합니다.")
                definition += " NOT NULL"
            if col.default is not None:
                definition += " DEFAULT " + literal(col, col.default)
            statements.append(f"ALTER TABLE {quoted_table} ADD COLUMN {definition}")
    if target.keys() - current.keys():
        ddl = create_statements(new)
        statements.extend(ddl[identifier(table.name)] for tid, table in target.items() if tid not in current)
    return statements
