"""Project SQLite lifecycle, bounded queries and transactional data edits."""
import hashlib
import json
import os
import re
import sqlite3
import tempfile
import time
from contextlib import closing, contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field

from backend.design import Design, Scalar, Shape
from backend.sqlite_dialect import compile_sql, identifier, validate_design
from backend.import_types import comparison_sql, convert_value, is_exact_text
from backend.migration import migration_plan

MAX_ROWS = 100
MAX_BYTES = 512_000
MAX_SQL = 16_000
MAX_BATCH = 100
INTERNAL = {"_chatdbt_state", "_chatdbt_receipts"}
FUNCTIONS = set("""abs avg char count coalesce date datetime glob group_concat ifnull iif instr
    julianday length like lower ltrim max min nullif printf replace round rtrim strftime
    substr substring sum time total trim typeof unixepoch upper concat concat_ws row_number
    rank dense_rank lag lead first_value last_value ntile json_extract json_array_length
    json_type json_valid""".split())
READ_ONLY_FUNCTIONS = {"date", "datetime", "julianday", "strftime", "time", "unixepoch"}


def publish_sqlite(source, destination):
    """Publish on one volume without replacing an existing database."""
    if os.name == "nt":
        os.rename(source, destination)
    else:
        os.link(source, destination)


class DataError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class RowValue(Shape):
    column: str
    value: Scalar | None


class RowChange(Shape):
    action: Literal["insert", "update", "delete"]
    table: str
    key: list[RowValue] = Field(max_length=128)
    values: list[RowValue] = Field(max_length=128)


class Predicate(Shape):
    column: str
    op: Literal["=", "!=", "<", "<=", ">", ">=", "IS NULL", "IS NOT NULL"]
    value: Scalar | None


class MatchingChange(Shape):
    action: Literal["update", "delete"]
    table: str
    where: list[Predicate] = Field(min_length=1, max_length=12)
    values: list[RowValue] = Field(max_length=128)


class InsertGroup(Shape):
    table: str
    columns: list[str] = Field(max_length=128)
    rows: list[list[Scalar | None]] = Field(min_length=1, max_length=MAX_BATCH)


class RowBatch(Shape):
    synthetic: bool
    changes: list[RowChange] = Field(max_length=MAX_BATCH)
    matching: MatchingChange | None
    inserts: list[InsertGroup] = Field(default_factory=list, max_length=MAX_BATCH)


class Query(Shape):
    sql: str = Field(min_length=1, max_length=MAX_SQL)


def values_map(items):
    result = {item.column: item.value for item in items}
    if len(result) != len(items):
        raise DataError("중복 컬럼이 있습니다.")
    for value in result.values():
        if type(value) is int and not -(2**63) <= value < 2**63:
            raise DataError("정수가 SQLite의 저장 범위를 벗어났습니다.")
        if isinstance(value, str) and len(value.encode()) > 65_536:
            raise DataError("입력 값이 너무 큽니다.")
    return result


def safe_value(value):
    if isinstance(value, (Decimal, date)):
        return str(value)
    if isinstance(value, bytes):
        return {"blob_bytes": len(value)}
    if type(value) is int and not -(2**53 - 1) <= value <= 2**53 - 1:
        return {"integer64": str(value)}
    if isinstance(value, float) and not (-float("inf") < value < float("inf")):
        return str(value)
    return value


def rows_result(cursor, limit=MAX_ROWS, max_bytes=MAX_BYTES, *, encode=safe_value):
    columns = [column[0] for column in cursor.description]
    rows, size, truncated = [], 0, False
    for raw in cursor:
        row = [encode(value) for value in raw]
        size += len(json.dumps(row, ensure_ascii=False).encode())
        if size > max_bytes or len(rows) == limit:
            truncated = True
            break
        rows.append(row)
    return dict(columns=columns, rows=rows, truncated=truncated)


def sqlite_error(exc):
    name = getattr(exc, "sqlite_errorname", "")
    if name == "SQLITE_INTERRUPT":
        return DataError("쿼리 실행 시간 제한을 초과했습니다.")
    if name.startswith("SQLITE_BUSY") or name.startswith("SQLITE_LOCKED"):
        return DataError("다른 작업이 진행 중입니다. 잠시 후 다시 시도해 주세요.", 409)
    if name.startswith("SQLITE_CONSTRAINT"):
        return DataError("SQLite 제약조건 위반: " + str(exc))
    if name == "SQLITE_AUTH" or "not authorized" in str(exc):
        return DataError("허용되지 않은 SQL 작업입니다.")
    if name == "SQLITE_TOOBIG":
        return DataError("SQL 입력 또는 결과 크기 제한을 초과했습니다.")
    return DataError("SQLite 오류: " + str(exc)[:400])


class ProjectData:
    def __init__(self, root: Path):
        self.root = root

    def path(self, project_id):
        try:
            canonical = str(UUID(project_id))
        except ValueError as exc:
            raise DataError("프로젝트 경로가 유효하지 않습니다.", 404) from exc
        path = self.root / (canonical + ".db")
        if canonical != project_id or self.root.is_symlink() or path.is_symlink() or path.resolve() != self.root.resolve() / path.name:
            raise DataError("프로젝트 경로가 유효하지 않습니다.", 404)
        return path

    @contextmanager
    def connect(self, project_id, *, write=False):
        path = self.path(project_id)
        if not path.is_file():
            raise DataError("먼저 실제 DB를 구축해 주세요.", 409)
        mode = "rw" if write else "ro"
        try:
            with closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=2)) as db:
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("PRAGMA trusted_schema=OFF")
                if write:
                    db.execute("PRAGMA max_page_count=32768")
                else:
                    db.execute("PRAGMA query_only=ON")
                db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1_000_000)
                db.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, MAX_SQL * 4)
                end = time.monotonic() + 2
                db.set_progress_handler(lambda: int(time.monotonic() >= end), 1000)
                with db:
                    db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                    yield db
        except sqlite3.Error as exc:
            raise sqlite_error(exc) from exc

    def state(self, db):
        version, built, revision, snapshot = db.execute(
            "SELECT version,built_at,revision,design FROM _chatdbt_state").fetchone()
        return dict(built_version=version, built_at=built, revision=revision), Design.model_validate_json(snapshot)

    def built_snapshot(self, project_id):
        with self.connect(project_id) as db:
            return self.state(db)

    def has_database(self, project_id):
        return self.path(project_id).is_file()

    def status(self, project_id, version):
        if not self.path(project_id).is_file():
            return dict(status="unbuilt", design_version=version, built_version=None, built_at=None, revision=None)
        with self.connect(project_id) as db:
            metadata, _ = self.state(db)
        return dict(status="built" if version == metadata["built_version"] else "outdated",
                    design_version=version, **metadata)

    def build(self, project_id, version, design):
        path = self.path(project_id)
        if path.exists():
            raise DataError("이미 구축된 DB가 있습니다.", 409)
        if not design.tables:
            raise DataError("테이블이 있는 검증된 설계가 필요합니다.", 409)
        sql = validate_design(design)
        self.root.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=self.root, suffix=".tmp")
        os.close(fd)
        tmp = Path(tmp_name)
        try:
            with closing(sqlite3.connect(tmp)) as db, db:
                db.executescript(sql + """
                    CREATE TABLE _chatdbt_state(version INTEGER, built_at TEXT, revision INTEGER, design TEXT);
                    CREATE TABLE _chatdbt_receipts(id TEXT PRIMARY KEY, fingerprint TEXT, outcome TEXT);
                """)
                db.execute("INSERT INTO _chatdbt_state VALUES(?,?,0,?)",
                           (version, datetime.now(timezone.utc).isoformat(), design.model_dump_json()))
            try:
                publish_sqlite(tmp, path)
            except FileExistsError as exc:
                raise DataError("이미 구축된 DB가 있습니다.", 409) from exc
        except (OSError, sqlite3.Error) as exc:
            raise DataError("SQLite 파일을 구축할 수 없습니다.", 409) from exc
        finally:
            tmp.unlink(missing_ok=True)
        return self.status(project_id, version)

    def apply_design(self, project_id, version, design):
        validate_design(design)
        with self.connect(project_id, write=True) as db:
            metadata, old = self.state(db)
            if metadata["built_version"] == version:
                return dict(status="built", design_version=version, **metadata)
            try:
                statements = migration_plan(old, design)
            except ValueError as exc:
                raise DataError(str(exc), 409) from exc
            db.execute("PRAGMA legacy_alter_table=OFF")
            for statement in statements:
                db.execute(statement)
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise DataError("외래키 검증에 실패했습니다.")
            db.execute("UPDATE _chatdbt_state SET version=?,revision=revision+1,design=?",
                       (version, design.model_dump_json()))
        return self.status(project_id, version)

    def tables(self, db):
        _, design = self.state(db)
        result = []
        for table in design.tables:
            name = identifier(table.name)
            info = db.execute(f"PRAGMA table_xinfo({name})").fetchall()
            sources = {col.name: col.source.model_dump() for col in table.columns if col.source}
            result.append(dict(name=table.name, columns=[
                dict(name=row[1], type=row[2], nullable=not row[3], default=row[4], pk=row[5],
                     **({"source": sources[row[1]]} if row[1] in sources else {}),
                     **({"read_only": True} if row[6] in (2, 3) else {})) for row in info],
                primary_key=[row[1] for row in sorted(info, key=lambda row: row[5]) if row[5]]))
        return result

    def describe(self, project_id):
        with self.connect(project_id) as db:
            _, design = self.state(db)
            return dict(tables=self.tables(db), ddl=compile_sql(design))

    def table(self, db, name):
        table = next((entry for entry in self.tables(db) if entry["name"] == name), None)
        if not table:
            raise DataError("실제 DB에 해당 테이블이 없습니다.", 404)
        return table

    def page(self, project_id, name, offset, limit):
        with self.connect(project_id) as db:
            table = self.table(db, name)
            order = ", ".join(map(identifier, table["primary_key"])) or "rowid"
            quoted = identifier(name)
            total = db.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0]
            result = rows_result(db.execute(f"SELECT * FROM {quoted} ORDER BY {order} LIMIT ? OFFSET ?", (limit, offset)), limit)
            if result["truncated"] and not result["rows"]:
                raise DataError("한 행이 화면 조회 크기 제한을 초과했습니다.")
            return dict(**result, total=total, revision=self.state(db)[0]["revision"], table=table)

    def row_statement(self, db, change):
        table = self.table(db, change.table)
        columns = {col["name"]: col["type"] for col in table["columns"]}
        values, key = values_map(change.values), values_map(change.key)
        if not values.keys() <= columns.keys():
            raise DataError("실제 DB에 없는 컬럼이 포함되어 있습니다.")
        if any(col.get("read_only") and col["name"] in values for col in table["columns"]):
            raise DataError("생성 컬럼은 직접 수정할 수 없습니다.")
        _, design = self.state(db)
        specs = {col.name: col for table_spec in design.tables if table_spec.name == change.table for col in table_spec.columns}
        try:
            for inputs in (values, key):
                for name, value in inputs.items():
                    if name in specs:
                        inputs[name] = convert_value(specs[name], value)
        except ValueError as exc:
            raise DataError(str(exc)) from exc
        for column, value in values.items():
            datatype = columns[column]
            if value is None:
                continue
            allowed_types = {
                "INTEGER": (int, bool), "TEXT": (str,), "REAL": (float, int),
                "NUMERIC": (float, int, bool), "BLOB": (),
            }
            if type(value) not in allowed_types[datatype]:
                raise DataError(f"{column}: {datatype} 자료형에 맞는 값을 입력해 주세요.")
        name = identifier(change.table)
        if change.action == "insert":
            if key:
                raise DataError("행 추가에는 대상 키를 지정하지 않습니다.")
            if not values:
                return f"INSERT INTO {name} DEFAULT VALUES", ()
            fields = ", ".join(map(identifier, values))
            placeholders = ", ".join("?" for _ in values)
            return f"INSERT INTO {name} ({fields}) VALUES ({placeholders})", tuple(values.values())
        if not key or key.keys() != set(table["primary_key"]) or any(value is None for value in key.values()):
            raise DataError("행을 식별하려면 모든 기본키 값이 필요합니다.")
        where = " AND ".join(f"{identifier(col)}=?" for col in key)
        if change.action == "delete":
            if values:
                raise DataError("행 삭제에는 새 값을 지정하지 않습니다.")
            return f"DELETE FROM {name} WHERE {where}", tuple(key.values())
        if not values:
            raise DataError("수정할 값을 입력해 주세요.")
        assignment = ", ".join(f"{identifier(col)}=?" for col in values)
        return f"UPDATE {name} SET {assignment} WHERE {where}", (*values.values(), *key.values())

    def sql(self, db, sql, *, write=False, for_ai=False):
        allowed_tables = {table["name"].lower() for table in self.tables(db)}
        mutation = False
        denied = False

        def authorizer(action, name, field, schema, context):
            nonlocal mutation, denied
            allowed = action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE)
            if action == sqlite3.SQLITE_READ:
                # SQLite's count(*) table read has an empty column and may omit the schema.
                allowed = (schema == "main" or (schema is None and field == "")) and name.lower() in allowed_tables
            if action == sqlite3.SQLITE_FUNCTION:
                function = (field or "").lower()
                allowed = function in FUNCTIONS and (not write or function not in READ_ONLY_FUNCTIONS)
            if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
                allowed = write and schema == "main" and name.lower() in allowed_tables
                mutation |= allowed
            denied |= not allowed
            return sqlite3.SQLITE_OK if allowed else sqlite3.SQLITE_DENY

        start = time.monotonic()
        # Prevent EXPLAIN from being accepted as a write; the authorizer controls all actual opcodes.
        content = re.sub(r"\A(?:\s+|--[^\n]*(?:\n|$)|/\*.*?\*/)*", "", sql, flags=re.S)
        if write and not re.match(r"(INSERT|UPDATE|DELETE)\b", content, re.I):
            raise DataError("변경 SQL은 INSERT, UPDATE, DELETE만 지원합니다.")
        if not write and not re.match(r"(SELECT|WITH)\b", content, re.I):
            raise DataError("조회 SQL은 SELECT 또는 WITH 조회만 지원합니다.")
        before = db.total_changes
        db.set_authorizer(authorizer)
        try:
            cursor = db.execute(sql)
            if write:
                if not mutation or cursor.description:
                    raise DataError("조회 결과를 반환하는 변경 SQL은 지원하지 않습니다.")
                count = db.total_changes - before
                if count > 1000:
                    raise DataError("한 변경 SQL에서 최대 1,000행을 변경할 수 있습니다.")
                result = dict(changed=count)
            else:
                result = rows_result(cursor, 30, 16_000) if for_ai else rows_result(cursor)
            return dict(**result, elapsed_ms=round((time.monotonic() - start) * 1000, 2), sql=sql)
        except sqlite3.Error as exc:
            if denied:
                raise DataError("허용되지 않은 SQL 작업, 테이블 또는 함수입니다.") from exc
            raise
        finally:
            db.set_authorizer(None)

    def query(self, project_id, sql, *, for_ai=False):
        with self.connect(project_id) as db:
            return self.sql(db, sql, for_ai=for_ai)

    def preview(self, project_id, payload):
        with self.connect(project_id, write=True) as db:
            revision = self.state(db)[0]["revision"]
            db.execute("SAVEPOINT preview")
            try:
                result = self.change(db, payload)
            finally:
                db.execute("ROLLBACK TO preview")
                db.execute("RELEASE preview")
            return revision, result

    def change(self, db, payload):
        if isinstance(payload, Query):
            return self.sql(db, payload.sql, write=True)
        if isinstance(payload, RowBatch):
            return self.change_batch(db, payload)
        statement, params = self.row_statement(db, payload)
        before = db.total_changes
        cursor = db.execute(statement, params)
        if cursor.rowcount != 1:
            raise DataError("변경할 행을 찾을 수 없습니다.", 409)
        return dict(changed=db.total_changes - before)

    def change_batch(self, db, payload):
        if sum(map(bool, (payload.changes, payload.matching, payload.inserts))) != 1:
            raise DataError("행 목록, 조건 작업, 그룹 등록 중 하나만 지정하세요.")
        if len(payload.model_dump_json().encode()) > MAX_BYTES // 2:
            raise DataError("일괄 요청의 데이터 크기 제한을 초과했습니다.")
        if payload.synthetic and (payload.matching or any(row.action != "insert" for row in payload.changes)):
            raise DataError("가상 데이터는 새 행 추가만 허용합니다.")
        changes = payload.changes
        targets = []
        if payload.inserts:
            if sum(len(group.rows) for group in payload.inserts) > MAX_BATCH:
                raise DataError(f"한 번에 최대 {MAX_BATCH}행을 처리할 수 있습니다.")
            changes = []
            for group in payload.inserts:
                for row in group.rows:
                    if len(row) != len(group.columns):
                        raise DataError(f"{group.table}: 컬럼 목록과 행의 값 개수가 다릅니다.")
                    changes.append(RowChange(action="insert", table=group.table, key=[], values=[
                        RowValue(column=column, value=value) for column, value in zip(group.columns, row)
                    ]))
        if payload.matching:
            matching = payload.matching
            table = self.table(db, matching.table)
            primary_key = table["primary_key"]
            if not primary_key:
                raise DataError("행을 식별하려면 기본키가 필요합니다.")
            conditions, params = [], []
            _, built = self.state(db)
            columns = {col.name: col for spec in built.tables if spec.name == matching.table for col in spec.columns}
            for item in matching.where:
                if item.column not in columns:
                    raise DataError("조건에 실제 DB에 없는 컬럼이 포함되어 있습니다.")
                expression = f"{identifier(item.column)} {item.op}"
                if item.op in ("IS NULL", "IS NOT NULL"):
                    if item.value is not None:
                        raise DataError(f"{item.op}에는 값이 필요하지 않습니다.")
                elif item.value is None:
                    raise DataError("NULL 여부는 IS NULL 또는 IS NOT NULL로 지정하세요.")
                else:
                    col = columns[item.column]
                    try:
                        if is_exact_text(col):
                            expression = comparison_sql(col, identifier(item.column), item.op, [item.value])
                        else:
                            expression += " ?"
                            bound = values_map([RowValue(column=item.column, value=item.value)])[item.column]
                            params.append(convert_value(col, bound))
                    except ValueError as exc:
                        raise DataError(str(exc)) from exc
                conditions.append(expression)
            keys = ", ".join(map(identifier, primary_key))
            where = " AND ".join(conditions)
            rows = db.execute(f"SELECT {keys} FROM {identifier(matching.table)} WHERE {where} "
                              f"ORDER BY {keys} LIMIT ?", (*params, MAX_BATCH + 1)).fetchall()
            if len(rows) > MAX_BATCH:
                raise DataError(f"한 번에 최대 {MAX_BATCH}행을 처리할 수 있습니다.")
            if not rows:
                raise DataError("조건에 해당하는 행이 없습니다.")
            try:
                targets = [[RowValue(column=col, value=str(value) if columns[col].source
                                     and type(value) is int and abs(value) >= 2**53 else value)
                            for col, value in zip(primary_key, row)] for row in rows]
            except ValueError as exc:
                raise DataError("지원하지 않는 기본키 값을 포함한 행은 일괄 변경할 수 없습니다.") from exc
            changes = [RowChange(action=matching.action, table=matching.table, key=key, values=matching.values)
                       for key in targets]
        total = 0
        for row in changes:
            total += self.change(db, row)["changed"]
            if total > MAX_BATCH:
                raise DataError(f"연쇄 변경을 포함한 변경 행이 {MAX_BATCH}개를 초과합니다.")
        targets_json = [[pair.model_dump() for pair in row] for row in targets]
        if len(json.dumps(targets_json, ensure_ascii=False).encode()) > MAX_BYTES // 2:
            raise DataError("일괄 변경 대상의 크기 제한을 초과했습니다.")
        return dict(changed=total, matched=len(changes), targets=targets_json)

    def mutate(self, project_id, request_id, expected, payload, preview=None):
        request = json.dumps([expected, payload.model_dump()], ensure_ascii=False, sort_keys=True)
        fingerprint = hashlib.sha256(request.encode()).hexdigest()
        with self.connect(project_id, write=True) as db:
            receipt = db.execute("SELECT fingerprint,outcome FROM _chatdbt_receipts WHERE id=?", (request_id,)).fetchone()
            if receipt:
                if receipt[0] != fingerprint:
                    raise DataError("이미 사용된 요청 ID입니다.", 409)
                return json.loads(receipt[1])
            if self.state(db)[0]["revision"] != expected:
                raise DataError("DB가 변경되었습니다. 최신 데이터에서 다시 시도해 주세요.", 409)
            changed = self.change(db, payload)
            if isinstance(payload, RowBatch) and changed != preview:
                raise DataError("미리보기와 변경 대상 또는 행 수가 다릅니다. 다시 제안해 주세요.", 409)
            result = dict(**changed, revision=expected + 1)
            db.execute("UPDATE _chatdbt_state SET revision=revision+1")
            db.execute("INSERT INTO _chatdbt_receipts VALUES(?,?,?)", (request_id, fingerprint, json.dumps(result)))
            return result

    def has_receipt(self, project_id, request_id):
        with self.connect(project_id) as db:
            return db.execute("SELECT 1 FROM _chatdbt_receipts WHERE id=?", (request_id,)).fetchone() is not None

    def download(self, project_id):
        fd, name = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            with self.connect(project_id) as source, closing(sqlite3.connect(name)) as destination:
                source.backup(destination, pages=128, progress=self.backup_progress())
                for table in sorted(INTERNAL):
                    destination.execute(f"DROP TABLE {identifier(table)}")
                destination.commit()
                destination.execute("VACUUM")
            return name
        except BaseException:
            Path(name).unlink(missing_ok=True)
            raise

    @staticmethod
    def backup_progress():
        deadline = time.monotonic() + 5

        def progress(*_):
            if time.monotonic() > deadline:
                raise DataError("백업 시간 제한을 초과했습니다.")
        return progress
