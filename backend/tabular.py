"""Spreadsheet inference, mapping and SQLite validation shared across both formats."""
import math
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import Field

from backend.design import Column, Design, ForeignKey, Shape, Table, identifier, validate_design
from backend.import_types import convert_value
from backend.importer import ImportPlan
from backend.tabular_readers import MAX_COLUMNS, MAX_ROWS, location, read_file

ColumnType = Literal["TEXT", "INTEGER", "REAL", "NUMERIC", "BOOLEAN", "DATE", "TIME", "DATETIME"]
INTEGER = re.compile(r"(?:0|-?[1-9][0-9]{0,18})")
DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[Ee][+-]?\d{1,3})?")
KINDS = {"BOOLEAN": "INTEGER", "DATE": "TEXT", "TIME": "TEXT", "DATETIME": "TEXT"}


class TableSettings(Shape):
    sheet: int = Field(ge=0)
    name: str = Field(min_length=1, max_length=63)
    columns: list[str] = Field(min_length=1, max_length=MAX_COLUMNS)
    types: list[ColumnType] = Field(min_length=1, max_length=MAX_COLUMNS)
    primary_key: list[int] = Field(default_factory=list, max_length=MAX_COLUMNS)


class Relation(Shape):
    sheet: int = Field(ge=0)
    column: int = Field(ge=0)
    parent_sheet: int = Field(ge=0)
    parent_column: int = Field(ge=0)


class Settings(Shape):
    tables: list[TableSettings] = Field(default_factory=list, max_length=12)
    relations: list[Relation] = Field(default_factory=list, max_length=80)
    sheet: int | None = Field(default=None, ge=0)
    mapping: list[str | None] = Field(default_factory=list, max_length=MAX_COLUMNS)


@dataclass
class Problems:
    count: int = 0
    items: list = field(default_factory=list)
    invalid_rows: set = field(default_factory=set)

    def add(self, sheet, row, column, message):
        self.count += 1
        self.invalid_rows.add((sheet, row))
        if len(self.items) < 100:
            self.items.append(dict(sheet=sheet, **location(row, column, message)))


@dataclass
class TableInput:
    sheet: str
    table: Table
    columns: list
    rows: list


def safe_name(value, fallback, used):
    name = re.sub(r"[^A-Za-z0-9_가-힣]+", "_", value.strip()).strip("_") if value else ""
    if not name:
        name = fallback
    if name[0].isdigit() or name.lower().startswith("sqlite_"):
        name = "data_" + name
    name = name[:60]
    candidate = name
    for number in range(2, MAX_COLUMNS + 20):
        if candidate.casefold() not in used:
            used.add(candidate.casefold())
            return candidate
        candidate = name[:58] + "_" + str(number)
    raise ValueError("중복 컬럼 이름을 만들 수 없습니다.")


def converted(value, kind):
    if value is None or kind == "TEXT":
        return value
    if kind == "BOOLEAN" and value.lower() in ("true", "false", "0", "1"):
        return int(value.lower() in ("true", "1"))
    if kind in ("DATE", "TIME", "DATETIME"):
        from datetime import date, datetime, time

        parser = {"DATE": date.fromisoformat, "TIME": time.fromisoformat, "DATETIME": datetime.fromisoformat}[kind]
        patterns = {"DATE": r"\d{4}-\d{2}-\d{2}", "TIME": r"\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?",
                    "DATETIME": r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?"}
        if not re.fullmatch(patterns[kind], value):
            raise ValueError("ISO 날짜·시간 형식이 필요합니다.")
        parser(value)
        return value
    if len(value) <= 128 and INTEGER.fullmatch(value):
        number = int(value)
        if -(2**63) <= number < 2**63:
            if kind == "REAL":
                result = float(number)
                if int(result) == number:
                    return result
            elif kind in ("INTEGER", "NUMERIC"):
                return number
    if kind in ("REAL", "NUMERIC") and len(value) <= 128 and DECIMAL.fullmatch(value):
        try:
            number = Decimal(value)
            result = float(number)
            if math.isfinite(result) and Decimal.from_float(result) == number:
                if kind == "NUMERIC" and number == number.to_integral_value() and -(2**63) <= number < 2**63:
                    return int(number)
                return result
        except (InvalidOperation, OverflowError):
            pass
    raise ValueError(f"원본 값을 잃지 않고 {kind}로 변환할 수 없습니다. TEXT를 선택하거나 매핑을 수정하세요.")


def infer(values):
    values = [value for value in values if value is not None]
    if not values:
        return "TEXT", None
    for kind in ("INTEGER", "REAL", "BOOLEAN", "DATE", "TIME", "DATETIME"):
        if kind == "INTEGER" and any(not INTEGER.fullmatch(value) or abs(int(value)) >= 2**53 for value in values):
            continue
        if kind == "BOOLEAN" and any(value.lower() not in ("true", "false") for value in values):
            continue
        if kind == "DATETIME" and any("T" not in value and " " not in value for value in values):
            continue
        if kind == "REAL" and any(not DECIMAL.fullmatch(value) or
                                  (abs(int(value)) >= 2**53 if INTEGER.fullmatch(value) else str(float(value)) != value)
                                  for value in values):
            continue
        try:
            for value in values:
                converted(value, kind)
            return kind, "논리값을 SQLite의 0/1로 저장합니다." if kind == "BOOLEAN" else None
        except (ValueError, OverflowError):
            pass
    numeric_text = any(re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", value) for value in values)
    return "TEXT", "앞자리 0, 큰 정수, 소수 자릿수 또는 혼합 값을 그대로 보존합니다." if numeric_text else None


def sqlite_message(exc, table):
    message = str(exc)
    if ": " in message:
        label, detail = message.split(": ", 1)
        if label in ("UNIQUE constraint failed", "NOT NULL constraint failed"):
            names = ", ".join(part.rsplit(".", 1)[-1] for part in detail.split(", "))
            return names, "기본키 또는 UNIQUE 값이 중복됩니다." if label.startswith("UNIQUE") else "필수값이 비어 있습니다."
        if label == "CHECK constraint failed":
            columns = [col.name for col in table.columns if re.search(r"(?<!\w)" + re.escape(col.name) + r"(?!\w)", detail)]
            if not columns and len({check.column for check in table.checks}) == 1:
                columns = [col.name for col in table.columns if col.id == table.checks[0].column]
            return ", ".join(columns) or None, "CHECK 제약조건을 충족하지 않습니다."
    if "FOREIGN KEY" in message:
        columns = {col.id: col.name for col in table.columns}
        return ", ".join(dict.fromkeys(columns[c] for fk in table.foreign_keys for c in fk.columns)) or None, "참조할 외래키 값이 없습니다."
    if "UNIQUE" in message:
        return ", ".join(c.name for c in table.columns if c.id in table.primary_key), "기본키가 중복됩니다."
    return None, "SQLite 제약조건을 충족하지 않습니다."


def insert_rows(db, inputs, problems):
    preview = {}
    for item in inputs:
        name = identifier(item.table.name)
        names = ", ".join(identifier(col.name) for col in item.columns)
        markers = ", ".join("?" for _ in item.columns)
        sql = f"INSERT OR ABORT INTO {name} ({names}) VALUES ({markers})" if markers else f"INSERT OR ABORT INTO {name} DEFAULT VALUES"
        for row, values in item.rows:
            try:
                cursor = db.execute(sql, values)
                if cursor.rowcount == 1:
                    preview[item.table.name, cursor.lastrowid] = (item, row)
                else:
                    problems.add(item.sheet, row, None, "이 행이 SQLite에 등록되지 않았습니다.")
            except sqlite3.IntegrityError as exc:
                column, message = sqlite_message(exc, item.table)
                problems.add(item.sheet, row, column, message)
    return preview


class TabularFile:
    def __init__(self, filename, payload, header, encoding, delimiter, empty):
        self.filename = filename
        self.size = len(payload)
        self.format = Path(filename).suffix.lower()[1:]
        self.sheets, self.encoding, self.delimiter = read_file(filename, payload, encoding, delimiter, empty)
        self.header = header
        if sum(len(self.rows(index)) for index in range(len(self.sheets))) > MAX_ROWS:
            raise ValueError(f"데이터 행은 파일당 최대 {MAX_ROWS:,}개까지 가져올 수 있습니다.")
        self.profiles = []
        used = set()
        for position, sheet in enumerate(self.sheets):
            width = len(sheet.rows[0][1]) if sheet.rows else 0
            original = sheet.rows[0][1] if header and width else (None,) * width
            headers = []
            seen = set()
            data = self.rows(position)
            for index, label in enumerate(original):
                name = safe_name(label, f"column_{index + 1}", seen)
                kind, warning = infer(row[index] for _, row in data if index < len(row))
                headers.append(dict(original=label, name=name, type=kind, warning=warning))
            table_name = safe_name(Path(filename).stem if self.format == "csv" else sheet.name, "data", used)
            self.profiles.append(dict(sheet=position, name=sheet.name, hidden=sheet.hidden, table=table_name,
                                      columns=headers, row_count=len(data), warnings=sheet.warnings,
                                      preview=[dict(row=row, values=[v[:240] if v is not None else None for v in vals])
                                               for row, vals in data[:10]],
                                      errors=sheet.errors[:30], error_count=len(sheet.errors)))

    def rows(self, index):
        return self.sheets[index].rows[1:] if self.header else self.sheets[index].rows

    def inspect(self, table=None):
        result = dict(filename=self.filename, format=self.format, encoding=self.encoding, delimiter=self.delimiter,
                      sheets=self.profiles)
        if table:
            writable = [col.name for col in table.columns if not (col.source and col.source.generated_if_null)]
            result["target"] = dict(name=table.name, columns=writable)
            targets = {name.casefold(): name for name in writable}
            for profile in self.profiles:
                mapped = set()
                mapping = []
                for col in profile["columns"]:
                    name = targets.get((col["original"] or "").strip().casefold()) or targets.get(col["name"].casefold())
                    mapping.append(name if name not in mapped else None)
                    if name:
                        mapped.add(name)
                profile["mapping"] = mapping
        return result

    def sheet(self, index, problems):
        if index >= len(self.sheets) or not self.profiles[index]["columns"]:
            raise ValueError("데이터가 있는 시트를 선택하세요.")
        sheet = self.sheets[index]
        for error in sheet.errors:
            column = error["column"]
            if isinstance(column, int):
                columns = self.profiles[index]["columns"]
                column = columns[column - 1]["name"] if column <= len(columns) else str(column)
            problems.add(sheet.name, error["row"], column, error["message"])
        return sheet

    def prepare_rows(self, index, table, pairs, problems):
        sheet = self.sheet(index, problems)
        rows = []
        width = len(self.profiles[index]["columns"])
        for number, values in self.rows(index):
            if len(values) != width or (sheet.name, number) in problems.invalid_rows:
                continue
            result = []
            for source, col, kind in pairs:
                try:
                    value = values[source]
                    if value is None and col.not_null and col.type != "INTEGER":
                        raise ValueError("필수값이 비어 있습니다.")
                    if col.source:
                        if col.type == "BLOB" and value is not None:
                            raise ValueError("바이너리 컬럼은 일괄 등록에서 제외하세요.")
                        item = convert_value(col, value)
                    else:
                        item = converted(value, kind)
                    if value is not None and col.type == "BLOB":
                        raise ValueError("바이너리 컬럼은 일괄 등록에서 제외하세요.")
                    result.append(item)
                except ValueError as exc:
                    detail = str(exc) if col.source or "TEXT" in str(exc) or value is None else f"{kind} 값 형식이 올바르지 않습니다."
                    problems.add(sheet.name, number, col.name, detail)
            if (sheet.name, number) not in problems.invalid_rows:
                rows.append((number, tuple(result)))
        return TableInput(sheet.name, table, [col for _, col, _ in pairs], rows)

    def new_project(self, settings, problems):
        if not settings.tables:
            raise ValueError("최소 한 시트를 선택하세요.")
        tables = {}
        inputs = []
        used = set()
        for spec in settings.tables:
            identifier(spec.name)
            if spec.sheet in tables or spec.name.casefold() in used:
                raise ValueError("시트 또는 테이블 이름이 중복됩니다.")
            self.sheet(spec.sheet, Problems())
            width = len(self.profiles[spec.sheet]["columns"])
            if len(spec.columns) != width or len(spec.types) != width or len(set(spec.primary_key)) != len(spec.primary_key) or (
                    any(i < 0 or i >= width for i in spec.primary_key)):
                raise ValueError("컬럼, 자료형 또는 기본키 설정이 올바르지 않습니다.")
            columns = [Column(id=str(uuid4()), name=name, type=KINDS.get(kind, kind),
                              description=(self.profiles[spec.sheet]["columns"][i]["original"] or "")[:1000],
                              not_null=i in spec.primary_key)
                       for i, (name, kind) in enumerate(zip(spec.columns, spec.types))]
            table = Table(id=str(uuid4()), name=spec.name, columns=columns, imported=True,
                          primary_key=[columns[i].id for i in spec.primary_key])
            used.add(spec.name.casefold())
            tables[spec.sheet] = table
            for row_number, values in self.rows(spec.sheet):
                for i in spec.primary_key:
                    if i < len(values) and values[i] is None:
                        problems.add(self.sheets[spec.sheet].name, row_number, columns[i].name, "기본키 값이 비어 있습니다.")
            inputs.append(self.prepare_rows(spec.sheet, table, [(i, col, kind) for i, (col, kind) in
                                                               enumerate(zip(columns, spec.types))], problems))
        for link in settings.relations:
            try:
                child, parent = tables[link.sheet], tables[link.parent_sheet]
                local, remote = child.columns[link.column], parent.columns[link.parent_column]
            except (KeyError, IndexError) as exc:
                raise ValueError("선택한 시트의 외래키 컬럼을 확인하세요.") from exc
            if parent.primary_key != [remote.id] or local.type != remote.type:
                raise ValueError("외래키 대상은 같은 자료형의 단일 기본키여야 합니다.")
            child.foreign_keys.append(ForeignKey(id=str(uuid4()), columns=[local.id], target_table=parent.id,
                                                 target_columns=[remote.id]))
        design = Design(tables=list(tables.values()))
        ddl = validate_design(design)
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript(ddl)
            db.execute("BEGIN")
            db.execute("PRAGMA defer_foreign_keys=ON")
            registered = insert_rows(db, inputs, problems)
            for name, rowid, parent, index in db.execute("PRAGMA foreign_key_check"):
                item, row = registered[name, rowid]
                columns = ", ".join(fk[3] for fk in db.execute(f"PRAGMA foreign_key_list({identifier(name)})")
                                    if fk[0] == index)
                problems.add(item.sheet, row, columns, f"{parent} 테이블에 외래키 대상이 없습니다.")
        plan = ImportPlan(self.filename, self.size, self.format.upper())
        plan.design = design
        plan.rows = {item.table.name.lower(): [values for _, values in item.rows] for item in inputs}
        plan.report.update(compatible=not problems.count, tables=[dict(name=item.table.name, rows=len(item.rows),
            columns=len(item.columns), foreign_keys=len(item.table.foreign_keys), indexes=0) for item in inputs],
            columns=sum(len(item.columns) for item in inputs), foreign_keys=sum(len(t.foreign_keys) for t in design.tables))
        for index in tables:
            for warning in self.sheets[index].warnings:
                plan.finding("주의", self.sheets[index].name, None, None, warning, "가져오기 시 표시된 값을 사용합니다.")
        return plan, inputs

    def append(self, settings, table, problems):
        if settings.sheet is None:
            raise ValueError("한 시트를 선택하세요.")
        self.sheet(settings.sheet, Problems())
        profile = self.profiles[settings.sheet]
        source = {col.name: col for col in table.columns if not (col.source and col.source.generated_if_null)}
        targets = [name for name in settings.mapping if name]
        if len(settings.mapping) != len(profile["columns"]) or not targets or len(set(targets)) != len(targets) or (
                not set(targets) <= source.keys()):
            raise ValueError("중복 없이 최소 한 컬럼을 연결하세요.")
        pairs = [(i, source[name], source[name].type) for i, name in enumerate(settings.mapping) if name]
        return self.prepare_rows(settings.sheet, table, pairs, problems)

    def candidates(self, selected):
        unique = []
        columns = []
        for index in selected:
            if not 0 <= index < len(self.sheets):
                raise ValueError("선택한 시트를 찾을 수 없습니다.")
            rows = self.rows(index)
            for i, profile in enumerate(self.profiles[index]["columns"]):
                values = [row[i] for _, row in rows if i < len(row) and row[i] is not None]
                counts = set(values)
                column = (index, i, profile["name"], profile["type"], counts)
                columns.append(column)
                if values and len(values) == len(counts) == len(rows):
                    unique.append(column)
        keys = [dict(sheet=s, column=c) for s, c, *_ in unique[:40]]
        relations = []
        for s, c, label, kind, values in columns:
            for parent, key, parent_label, parent_type, parent_values in unique:
                if (s != parent and kind == parent_type and values and len(values) <= len(parent_values)
                        and (label.casefold() == parent_label.casefold() or
                             label.casefold() == self.profiles[parent]["table"].casefold().rstrip("s") + "_" + parent_label.casefold())
                        and values <= parent_values):
                    relations.append(dict(sheet=s, column=c, parent_sheet=parent, parent_column=key))
                    if len(relations) == 40:
                        return dict(keys=keys, relations=relations)
        return dict(keys=keys, relations=relations)
