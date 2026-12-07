"""Schema-only SQL export. Conversions operate on a copy of the design."""
from backend import mariadb_dialect, sqlite_dialect
from backend.design import Design, SourceColumn
from backend.import_types import convert_value


def sqlite_projection(design):
    """Keep earlier native-design drafts readable after removing native execution."""
    if not any(col.native or col.type not in {"INTEGER", "TEXT", "REAL", "BLOB", "NUMERIC"}
               for table in design.tables for col in table.columns):
        return design
    draft = design.model_copy(deep=True)
    for table in draft.tables:
        for col in table.columns:
            if col.native is None and col.type in {"INTEGER", "TEXT", "REAL", "BLOB", "NUMERIC"}:
                continue
            native = col.native
            kind = col.type
            table.autoincrement |= bool(native and native.auto_increment)
            column_type = "INTEGER" if kind in {"INT", "BIGINT", "BOOLEAN"} else "TEXT"
            if kind == "BIGINT" and native and native.unsigned and not native.auto_increment:
                column_type = "TEXT"
            col.source = SourceColumn(type=kind, length=native.length if native else None,
                                      precision=native.precision if native else None, scale=native.scale if native else None,
                                      unsigned=bool(native and native.unsigned),
                                      default_expression="CURRENT_TIMESTAMP" if native and native.current_timestamp else None)
            col.native = None
            col.type = column_type
            col.default = convert_value(col, col.default)
    return draft


def export_sql(design: Design, dialect):
    if not design.tables:
        return dict(sql="", warnings=[])
    if dialect == "sqlite":
        return dict(sql=sqlite_dialect.compile_sql(sqlite_projection(design)), warnings=[])
    draft = design.model_copy(deep=True)
    warnings = set()
    for table in draft.tables:
        indexed = {column for key in [table.primary_key, *table.unique_keys, *(index.columns for index in table.indexes),
                                      *(fk.columns for fk in table.foreign_keys)] for column in key}
        for col in table.columns:
            if col.source:
                if col.source.collation or col.source.charset or table.source_collation or table.source_charset:
                    warnings.add("원본 문자셋·COLLATE는 설계에 보존됩니다. 출력은 이식 가능한 utf8mb4_bin으로 통일합니다.")
                if dialect == "mysql" and col.source.type == "DECIMAL" and col.source.scale > 30:
                    raise ValueError(f"{table.name}.{col.name}: MySQL DECIMAL은 스케일 30까지만 지원합니다.")
                continue
            if col.type == "INTEGER":
                col.source = SourceColumn(type="BIGINT")
            elif col.type == "REAL":
                col.source = SourceColumn(type="DOUBLE")
            elif col.type == "NUMERIC":
                col.source = SourceColumn(type="DECIMAL", precision=65, scale=30)
                warnings.add("SQLite NUMERIC의 동적 타입이 DECIMAL(65,30)으로 제한됩니다.")
            elif col.type == "TEXT" and (col.id in indexed or col.unique):
                col.source = SourceColumn(type="VARCHAR", length=191)
                warnings.add("키·인덱스의 SQLite TEXT를 VARCHAR(191)로 출력합니다. 저장할 수 있는 길이가 달라집니다.")
            else:
                col.source = SourceColumn(type=col.type)
        if table.imported and table.autoincrement:
            warnings.add("DDL에는 데이터 행과 현재 자동 증가 시퀀스가 포함되지 않습니다.")
    return dict(sql=mariadb_dialect.compile_sql(draft, dialect=dialect), warnings=sorted(warnings))
