"""ChatDBT workspace metadata and project-scoped chat."""
import json
import logging
import os
import re
import sqlite3
import time
from contextlib import asynccontextmanager, closing, contextmanager
from pathlib import Path
from threading import BoundedSemaphore, Lock
from tempfile import TemporaryDirectory
from typing import Annotated, Literal
from uuid import UUID, uuid4

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Query as QueryParam, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from backend.agent import AgentResult, openai_agent
from backend.data import MAX_BATCH, DataError, ProjectData, Query, RowBatch, RowChange, publish_sqlite
from backend.design import Batch, Design, Shape, apply_batch, compare_design, compile_sql, validate_design
from backend.importer import analyze
from backend.tabular_api import read_upload, register_tabular_routes
from backend.sql_export import export_sql, sqlite_projection
from backend.production import AILimit, Production, metered_openai
from backend.migration import migration_plan
from backend.review import diagnosis, rules, serialize, structured
from openai import OpenAI
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from starlette.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
LEASE_SECONDS = 540

class ProjectInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class ImportToken(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: UUID


class ImportInput(ProjectInput, ImportToken):
    pass


class ChatInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=12000)]
    resolve_request_id: UUID | None = None


class DecisionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approve: bool


class RowRequest(RowChange):
    request_id: UUID = Field(strict=False)
    revision: int = Field(ge=0)


class SQLProposal(Query):
    request_id: UUID = Field(strict=False)


class DirectDesign(Batch):
    request_id: UUID = Field(strict=False)
    version: int = Field(ge=0)


def design_scalars(draft, convert):
    """Transform scalar values at the browser boundary without changing the stored schema."""
    if not isinstance(draft, dict) or not isinstance(draft.get("tables"), list):
        return draft

    def translate(row, field, transform):
        return {**row, field: transform(row[field])} if isinstance(row, dict) and field in row else row

    def columns(rows):
        return [translate(row, "default", convert) for row in rows] if isinstance(rows, list) else rows

    def checks(rows):
        return [
            translate(row, "values", lambda values: [convert(value) for value in values] if isinstance(values, list) else values)
            for row in rows
        ] if isinstance(rows, list) else rows

    return {**draft, "tables": [translate(translate(table, "columns", columns), "checks", checks) for table in draft["tables"]]}


def encode_design(version, design, exact=False):
    draft = design.model_dump()
    if exact:
        draft = design_scalars(draft, lambda value: {"integer64": str(value)}
                               if type(value) is int and abs(value) > 2**53 - 1 else value)
    return dict(version=version, **draft, sql=compile_sql(design) if design.tables else "")


class DirectSnapshot(Shape):
    request_id: UUID = Field(strict=False)
    version: int = Field(ge=0)
    draft: Design

    @field_validator("draft", mode="before")
    @classmethod
    def decode_exact_integers(cls, draft):
        def decode(value):
            if isinstance(value, dict) and set(value) == {"integer64"}:
                raw = value["integer64"]
                if not isinstance(raw, str) or not re.fullmatch(r"-?[0-9]{1,19}", raw) or not -(2**63) <= int(raw) < 2**63:
                    raise ValueError("SQLite 정수 범위를 벗어났습니다.")
                return int(raw)
            return value
        return design_scalars(draft, decode)


def create_app(db_path=None, respond=None, static_path=None, *, agent=openai_agent, mode=None):
    production = Production(mode or ("development" if db_path is not None else os.getenv("CHATDBT_MODE", "production")))
    db_path = Path(db_path) if db_path else Path(os.getenv("CHATDBT_DATA_DIR", ROOT / "storage")) / "workspace.sqlite3"
    static_path = Path(static_path) if static_path else ROOT / "frontend" / "dist"
    data = ProjectData(db_path.resolve().parent / "project-databases")
    pending_imports = {}
    import_lock = Lock()
    import_slots = BoundedSemaphore(2)

    @contextmanager
    def transaction():
        with closing(sqlite3.connect(db_path, timeout=10)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            with conn:
                yield conn

    @asynccontextmanager
    async def lifespan(_):
        production.configure()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with transaction() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS projects (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS turns (
                    id INTEGER PRIMARY KEY,
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    request_id TEXT NOT NULL,
                    message TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('pending','failed','completed')),
                    started_at REAL NOT NULL,
                    reply TEXT,
                    UNIQUE(project_id, request_id)
                );
                CREATE INDEX IF NOT EXISTS project_turn_order ON turns(project_id, id);
                CREATE UNIQUE INDEX IF NOT EXISTS project_pending_turn
                    ON turns(project_id) WHERE status='pending';
                CREATE TABLE IF NOT EXISTS designs (
                    project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
                    version INTEGER NOT NULL,
                    design TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS proposals (
                    project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
                    request_id TEXT NOT NULL,
                    base_version INTEGER NOT NULL,
                    design TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS data_proposals (
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    request_id TEXT NOT NULL, revision INTEGER NOT NULL,
                    kind TEXT NOT NULL, payload TEXT NOT NULL, preview TEXT NOT NULL,
                    decision TEXT, outcome TEXT,
                    PRIMARY KEY(project_id, request_id)
                );
                CREATE TABLE IF NOT EXISTS direct_design_edits (
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    request_id TEXT NOT NULL, base_version INTEGER NOT NULL,
                    request TEXT NOT NULL, design TEXT, outcome TEXT NOT NULL,
                    PRIMARY KEY(project_id, request_id)
                );
                CREATE TABLE IF NOT EXISTS design_diagnoses (
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    target TEXT NOT NULL, report TEXT NOT NULL,
                    PRIMARY KEY(project_id, target)
                );
                CREATE TABLE IF NOT EXISTS project_imports (
                    project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
                    token TEXT NOT NULL UNIQUE, report TEXT NOT NULL,
                    imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
            """)
            if "work_json" not in {row["name"] for row in conn.execute("PRAGMA table_info(turns)")}:
                conn.execute("ALTER TABLE turns ADD COLUMN work_json TEXT")
        yield

    docs = {} if production.mode == "development" else dict(docs_url=None, redoc_url=None, openapi_url=None)
    app = FastAPI(title="ChatDBT v2", version="0.1.0", lifespan=lifespan, **docs)
    production.install(app, static_path)

    @app.api_route("/healthz", methods=["GET", "HEAD"], include_in_schema=False)
    def healthcheck():
        return {"status": "ok"}

    @app.exception_handler(DataError)
    async def data_error(_, exc):
        return JSONResponse(status_code=exc.status, content={"detail": str(exc)})

    def project(conn, project_id):
        row = conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "프로젝트를 찾을 수 없습니다.")
        return {key: row[key] for key in ("id", "name", "created_at")}

    def expire_pending(conn, project_id, now):
        conn.execute("""UPDATE turns SET status='failed' WHERE project_id=?
            AND status='pending' AND started_at<=?""", (project_id, now - LEASE_SECONDS))

    def load_design(conn, project_id):
        row = conn.execute("SELECT version,design FROM designs WHERE project_id=?", (project_id,)).fetchone()
        return (row["version"], sqlite_projection(Design.model_validate_json(row["design"]))) if row else (0, Design())

    def store_design(conn, project_id, version, design):
        design = sqlite_projection(design)
        validate_design(design)
        current, _ = load_design(conn, project_id)
        if current != version:
            raise HTTPException(409, "설계가 변경되어 이전 작업을 적용할 수 없습니다.")
        conn.execute("""INSERT INTO designs VALUES(?,?,?) ON CONFLICT(project_id)
            DO UPDATE SET version=excluded.version,design=excluded.design""",
            (project_id, version + 1, design.model_dump_json()))

    def turn_data(row):
        data = {key: row[key] for key in ("request_id", "message", "status", "reply")}
        data["work"] = json.loads(row["work_json"]) if row["work_json"] else None
        return data

    def remember_import(plan):
        token = str(uuid4())
        now = time.monotonic()
        with import_lock:
            for key, (expires, _) in list(pending_imports.items()):
                if expires <= now:
                    del pending_imports[key]
            if len(pending_imports) >= 2:
                pending_imports.pop(next(iter(pending_imports)))
            pending_imports[token] = (now + 600, plan)
        return token

    def forget_import(token):
        with import_lock:
            pending_imports.pop(token, None)

    def prepare_import(filename, payload):
        plan = analyze(filename, payload)
        token = remember_import(plan) if plan.report["compatible"] else None
        return {"token": token, **plan.report}

    @app.post("/api/imports/analyze")
    async def analyze_import(request: Request, x_import_filename: Annotated[str, Header(min_length=1, max_length=2160)]):
        if not import_slots.acquire(blocking=False):
            raise HTTPException(429, "다른 파일을 분석 중입니다. 잠시 후 다시 시도해 주세요.")
        try:
            return await run_in_threadpool(prepare_import, *await read_upload(request, x_import_filename))
        finally:
            import_slots.release()

    @app.post("/api/imports/confirm", status_code=201)
    def confirm_import(payload: ImportInput):
        return restore_import(str(payload.token), name=payload.name)

    @app.post("/api/projects/{project_id}/imports/confirm", status_code=201)
    def confirm_project_import(project_id: str, payload: ImportToken):
        return restore_import(str(payload.token), target_id=project_id)

    def empty_import_version(conn, project_id):
        project(conn, project_id)
        version, design = load_design(conn, project_id)
        if design.tables or data.has_database(project_id):
            raise HTTPException(409, "설계된 테이블이나 구축된 DB가 없는 프로젝트에만 가져올 수 있습니다.")
        return version

    def restore_import(token, *, name=None, target_id=None):
        with import_lock:
            with transaction() as conn:
                existing = conn.execute("SELECT project_id FROM project_imports WHERE token=?", (token,)).fetchone()
                if existing:
                    if target_id is not None and existing["project_id"] != target_id:
                        raise HTTPException(409, "이미 다른 프로젝트에서 사용한 가져오기입니다.")
                    return project(conn, existing["project_id"])
                version = empty_import_version(conn, target_id) if target_id is not None else 0
            entry = pending_imports.get(token)
            if not entry or entry[0] <= time.monotonic():
                pending_imports.pop(token, None)
                raise HTTPException(409, "분석 결과가 만료됐습니다. 파일을 다시 분석해 주세요.")
            plan = entry[1]
            project_id = target_id if target_id is not None else str(uuid4())
            path = data.path(project_id)
            linked = False
            try:
                data.root.mkdir(parents=True, exist_ok=True)
                with TemporaryDirectory(dir=data.root, prefix=".import-", ignore_cleanup_errors=True) as staging:
                    staged = ProjectData(Path(staging))
                    staged.build(project_id, version + 1, plan.design)
                    with staged.connect(project_id, write=True) as db:
                        plan.restore(db)
                    with transaction() as conn:
                        conn.execute("BEGIN IMMEDIATE")
                        if target_id is None:
                            conn.execute("INSERT INTO projects(id,name) VALUES(?,?)", (project_id, name))
                        elif empty_import_version(conn, project_id) != version:
                            raise HTTPException(409, "가져오는 동안 설계가 변경됐습니다. 다시 시도해 주세요.")
                        store_design(conn, project_id, version, plan.design)
                        conn.execute("INSERT INTO project_imports(project_id,token,report) VALUES(?,?,?)",
                                     (project_id, token, json.dumps(plan.report, ensure_ascii=False)))
                        result = project(conn, project_id)
                        publish_sqlite(staged.path(project_id), path)
                        linked = True
                        staged.path(project_id).unlink(missing_ok=True)
                del pending_imports[token]
                return result
            except (ValueError, sqlite3.Error, OSError, DataError) as exc:
                if linked:
                    path.unlink(missing_ok=True)
                raise HTTPException(409, "가져오기 검증 또는 저장에 실패했습니다.") from exc

    @app.get("/api/projects/{project_id}/import")
    def import_origin(project_id: str):
        with transaction() as conn:
            project(conn, project_id)
            row = conn.execute("SELECT report,imported_at FROM project_imports WHERE project_id=?", (project_id,)).fetchone()
            return {"imported_at": row["imported_at"], **json.loads(row["report"])} if row else None

    @app.get("/api/projects/{project_id}/database")
    def database_status(project_id: str):
        with transaction() as conn:
            project(conn, project_id)
            return data.status(project_id, load_design(conn, project_id)[0])

    @app.post("/api/projects/{project_id}/database/build")
    def build_database(project_id: str):
        with transaction() as conn:
            conn.execute("BEGIN IMMEDIATE")
            project(conn, project_id)
            version, design = load_design(conn, project_id)
            return data.build(project_id, version, design)

    @app.post("/api/projects/{project_id}/database/apply")
    def apply_database_design(project_id: str):
        with transaction() as conn:
            conn.execute("BEGIN IMMEDIATE")
            project(conn, project_id)
            return data.apply_design(project_id, *load_design(conn, project_id))

    @app.get("/api/projects/{project_id}/database/schema")
    def database_schema(project_id: str):
        with transaction() as conn:
            project(conn, project_id)
            return data.describe(project_id)

    @app.get("/api/projects/{project_id}/database/rows/{table}")
    def database_rows(project_id: str, table: str, offset: Annotated[int, QueryParam(ge=0, le=10_000_000)] = 0,
                      limit: Annotated[int, QueryParam(ge=1, le=100)] = 25):
        with transaction() as conn:
            project(conn, project_id)
            return data.page(project_id, table, offset, limit)

    @app.post("/api/projects/{project_id}/database/rows")
    def change_row(project_id: str, payload: RowRequest):
        with transaction() as conn:
            conn.execute("BEGIN IMMEDIATE")
            project(conn, project_id)
            change = RowChange.model_validate(payload.model_dump(exclude={"request_id", "revision"}))
            return data.mutate(project_id, "manual:" + str(payload.request_id), payload.revision, change)

    @app.post("/api/projects/{project_id}/database/query")
    def query_database(project_id: str, payload: Query):
        with transaction() as conn:
            project(conn, project_id)
            return data.query(project_id, payload.sql)

    def save_data_proposal(conn, project_id, rid, revision, payload, preview):
        kind = "sql" if isinstance(payload, Query) else "batch" if isinstance(payload, RowBatch) else "row"
        conn.execute("""INSERT INTO data_proposals(project_id,request_id,revision,kind,payload,preview)
            VALUES(?,?,?,?,?,?)""", (project_id, rid, revision, kind, payload.model_dump_json(), json.dumps(preview)))
        return dict(request_id=rid, kind=kind, payload=payload.model_dump(), preview=preview)

    @app.post("/api/projects/{project_id}/database/sql-proposals")
    def propose_sql(project_id: str, request: SQLProposal):
        with transaction() as conn:
            conn.execute("BEGIN IMMEDIATE")
            project(conn, project_id)
            rid = str(request.request_id)
            payload = Query(sql=request.sql)
            row = conn.execute("SELECT * FROM data_proposals WHERE project_id=? AND request_id=?",
                               (project_id, rid)).fetchone()
            if row:
                if row["kind"] != "sql" or row["payload"] != payload.model_dump_json() or row["decision"]:
                    raise HTTPException(409, "이미 사용된 요청 ID입니다.")
                return dict(request_id=rid, kind="sql", payload=payload.model_dump(), preview=json.loads(row["preview"]))
            revision, preview = data.preview(project_id, payload)
            return save_data_proposal(conn, project_id, rid, revision, payload, preview)

    @app.post("/api/projects/{project_id}/database/proposals/{request_id}")
    def decide_data(project_id: str, request_id: UUID, payload: DecisionInput):
        rid = str(request_id)
        with transaction() as conn:
            conn.execute("BEGIN IMMEDIATE")
            project(conn, project_id)
            row = conn.execute("SELECT * FROM data_proposals WHERE project_id=? AND request_id=?",
                               (project_id, rid)).fetchone()
            if not row:
                raise HTTPException(404, "데이터 변경 제안을 찾을 수 없습니다.")
            decision = "applied" if payload.approve else "cancelled"
            if row["decision"]:
                if row["decision"] != decision:
                    raise HTTPException(409, "이미 처리된 제안입니다.")
                return json.loads(row["outcome"])
            result = dict(status=decision)
            if payload.approve:
                model = {"sql": Query, "row": RowChange, "batch": RowBatch}[row["kind"]]
                result.update(data.mutate(project_id, "proposal:" + rid, row["revision"],
                                          model.model_validate_json(row["payload"]), json.loads(row["preview"])))
            elif data.has_receipt(project_id, "proposal:" + rid):
                raise HTTPException(409, "DB에 이미 적용된 제안입니다. 적용 버튼으로 처리 결과를 다시 확인해 주세요.")
            conn.execute("UPDATE data_proposals SET decision=?,outcome=? WHERE project_id=? AND request_id=?",
                         (decision, json.dumps(result), project_id, rid))
            turn = conn.execute("SELECT id,work_json FROM turns WHERE project_id=? AND request_id=?",
                                (project_id, rid)).fetchone()
            if turn and row["kind"] in ("row", "batch"):
                work = json.loads(turn["work_json"])
                work.update(status=decision, data_outcome=result)
                conn.execute("UPDATE turns SET work_json=? WHERE id=?", (json.dumps(work), turn["id"]))
            return result

    @app.get("/api/projects/{project_id}/database/download")
    def download_database(project_id: str):
        with transaction() as conn:
            project(conn, project_id)
            name = data.download(project_id)
        return FileResponse(name, filename=f"chatdbt-{project_id}.db", media_type="application/vnd.sqlite3",
                            background=BackgroundTask(Path(name).unlink, missing_ok=True))

    @app.get("/api/projects/{project_id}/design")
    def project_design(project_id: str, exact: bool = False):
        with transaction() as conn:
            project(conn, project_id)
            version, design = load_design(conn, project_id)
            return encode_design(version, design, exact)

    @app.get("/api/projects/{project_id}/design/sql")
    def design_sql(project_id: str, dialect: Literal["sqlite", "mariadb", "mysql"] = "sqlite"):
        with transaction() as conn:
            project(conn, project_id)
            version, design = load_design(conn, project_id)
        try:
            return dict(version=version, dialect=dialect, **export_sql(design, dialect))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/projects/{project_id}/design/edits")
    def edit_design(project_id: str, payload: DirectDesign | DirectSnapshot):
        rid = str(payload.request_id)
        with transaction() as conn:
            conn.execute("BEGIN IMMEDIATE")
            project(conn, project_id)
            existing = conn.execute("SELECT request,outcome FROM direct_design_edits WHERE project_id=? AND request_id=?",
                                    (project_id, rid)).fetchone()
            if existing:
                if existing["request"] != payload.model_dump_json():
                    raise HTTPException(409, "이미 사용된 설계 요청 ID입니다.")
                return json.loads(existing["outcome"])
            version, design = load_design(conn, project_id)
            if payload.version != version:
                raise HTTPException(409, "다른 작업이 설계를 변경했습니다. 새로고침 후 다시 시도해 주세요.")
            if conn.execute("SELECT 1 FROM proposals WHERE project_id=?", (project_id,)).fetchone():
                raise HTTPException(409, "채팅의 기존 설계 제안을 먼저 처리해 주세요.")
            expire_pending(conn, project_id, time.time())
            if conn.execute("SELECT 1 FROM turns WHERE project_id=? AND status='pending'", (project_id,)).fetchone():
                raise HTTPException(409, "진행 중인 AI 요청이 완료된 뒤 설계를 저장해 주세요.")
            counts = None
            try:
                if isinstance(payload, DirectSnapshot):
                    candidate = payload.draft
                    counts, risks = compare_design(design, candidate, data.has_database(project_id))
                    changes = []
                else:
                    candidate, changes, risks = apply_batch(design, payload)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            outcome = dict(request_id=rid, status="confirmation" if risks else "applied",
                           changes=changes, risks=risks)
            if not risks and candidate != design:
                store_design(conn, project_id, version, candidate)
            if counts is not None:
                outcome["counts"] = counts
                if not risks:
                    current_version, current_design = load_design(conn, project_id)
                    outcome["design"] = encode_design(current_version, current_design, exact=True)
            conn.execute("INSERT INTO direct_design_edits VALUES(?,?,?,?,?,?)",
                         (project_id, rid, version, payload.model_dump_json(),
                          candidate.model_dump_json() if risks else None, json.dumps(outcome)))
            return outcome

    def snapshot(conn, project_id, target):
        project(conn, project_id)
        version, design = load_design(conn, project_id)
        if target == "built":
            metadata, design = data.built_snapshot(project_id)
            version = metadata["built_version"]
        return version, design

    def ai_client():
        key = os.getenv("OPENAI_API_KEY")
        if not key:
            raise HTTPException(503, "서버에 OpenAI API 키를 설정해 주세요.")
        return metered_openai(OpenAI(api_key=key, timeout=60, max_retries=0), production)

    def latest_diagnosis(conn, project_id, target):
        row = conn.execute("SELECT report FROM design_diagnoses WHERE project_id=? AND target=?",
                           (project_id, target)).fetchone()
        return json.loads(row[0]) if row else None

    @app.get("/api/projects/{project_id}/diagnosis")
    def get_diagnosis(project_id: str, target: Literal["draft", "built"] = "draft"):
        with transaction() as conn:
            version, _ = snapshot(conn, project_id, target)
            return dict(version=version, report=latest_diagnosis(conn, project_id, target))

    @app.post("/api/projects/{project_id}/diagnosis")
    def run_diagnosis(project_id: str, target: Literal["draft", "built"] = "draft"):
        with transaction() as conn:
            version, design = snapshot(conn, project_id, target)
            turns = conn.execute("""SELECT message,work_json FROM turns WHERE project_id=? AND status='completed'
                ORDER BY id DESC LIMIT 25""", (project_id,)).fetchall()
        if not design.tables:
            raise HTTPException(409, "진단할 테이블이 없습니다.")
        requirements = []
        if target == "draft":
            for row in reversed(turns):
                work = json.loads(row["work_json"] or "{}")
                if work.get("analysis") and (work.get("status") in ("applied", "failed", "confirmation") or
                                             work.get("analysis", {}).get("closed") == "resolved"):
                    requirements.append(row["message"])
        with transaction() as conn:
            project(conn, project_id)
        deterministic = rules(design)
        items = serialize(deterministic, "rule")
        failure = None
        try:
            with ai_client() as client:
                findings = diagnosis(client, os.getenv("OPENAI_MODEL", "gpt-4.1-mini"), design, requirements, deterministic)
            items.extend(serialize(findings, "ai"))
        except AILimit:
            raise
        except Exception as exc:
            failure = "AI 진단을 완료하지 못했습니다. 규칙 기반 결과만 표시합니다."
            logging.getLogger(__name__).warning("Diagnosis failed type=%s", type(exc).__name__)
        report = dict(version=version, target=target, checked_at=int(time.time()), items=items, failure=failure)
        with transaction() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current, _ = snapshot(conn, project_id, target)
            if current != version:
                raise HTTPException(409, "진단 중 설계 버전이 변경되었습니다. 다시 실행해 주세요.")
            conn.execute("""INSERT INTO design_diagnoses VALUES(?,?,?) ON CONFLICT(project_id,target)
                DO UPDATE SET report=excluded.report""", (project_id, target, json.dumps(report, ensure_ascii=False)))
        return dict(version=version, report=report)

    @app.post("/api/projects/{project_id}/diagnosis/{finding_id}/preview")
    def diagnosis_preview(project_id: str, finding_id: UUID):
        with transaction() as conn:
            version, design = snapshot(conn, project_id, "draft")
            report = latest_diagnosis(conn, project_id, "draft")
        if not report or report["version"] != version:
            raise HTTPException(409, "최신 초안을 다시 진단해 주세요.")
        finding = next((item for item in report["items"] if item["id"] == str(finding_id)), None)
        if not finding or not finding["fixable"] or finding["severity"] == "note":
            raise HTTPException(404, "적용 가능한 개선 항목이 없습니다.")
        with transaction() as conn:
            project(conn, project_id)
        try:
            with ai_client() as client:
                batch = structured(client, os.getenv("OPENAI_MODEL", "gpt-4.1-mini"), Batch,
                    "선택한 항목만 개선하는 최소 설계 변경을 작성하세요. 무관한 구조는 보존하세요.",
                    dict(design=design.model_dump(), finding=finding))
            candidate, changes, risks = apply_batch(design, batch)
            if candidate == design:
                raise ValueError("개선안에 실제 구조 변경이 없습니다.")
        except HTTPException:
            raise
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except Exception as exc:
            raise HTTPException(502, "개선안을 생성하지 못했습니다.") from exc
        rid = str(uuid4())
        outcome = dict(request_id=rid, status="confirmation", changes=changes, risks=risks, migration=None,
                       previous_sql=compile_sql(design), proposed_sql=compile_sql(candidate))
        with transaction() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current, _ = snapshot(conn, project_id, "draft")
            if current != version:
                raise HTTPException(409, "개선안을 만드는 동안 설계가 변경되었습니다.")
            project(conn, project_id)
            if data.has_database(project_id):
                _, built = data.built_snapshot(project_id)
                try:
                    migration_plan(built, candidate)
                    outcome["migration"] = "초안 저장 후 별도로 실제 DB 반영을 요청할 수 있습니다."
                except ValueError as exc:
                    outcome["migration"] = "실제 DB에 바로 적용할 수 없습니다. " + str(exc)
            conn.execute("INSERT INTO direct_design_edits VALUES(?,?,?,?,?,?)",
                         (project_id, rid, version, batch.model_dump_json(), candidate.model_dump_json(), json.dumps(outcome)))
        return outcome

    @app.post("/api/projects/{project_id}/design/analysis/{request_id}/cancel")
    def cancel_analysis(project_id: str, request_id: UUID):
        with transaction() as conn:
            conn.execute("BEGIN IMMEDIATE")
            project(conn, project_id)
            row = conn.execute("SELECT id,work_json FROM turns WHERE project_id=? AND request_id=?",
                               (project_id, str(request_id))).fetchone()
            work = json.loads(row["work_json"] or "{}") if row else {}
            if work.get("status") != "analysis":
                raise HTTPException(404, "분석을 찾을 수 없습니다.")
            work["analysis"].setdefault("closed", "cancelled")
            conn.execute("UPDATE turns SET work_json=? WHERE id=?", (json.dumps(work), row["id"]))
        return work

    @app.post("/api/projects/{project_id}/design/edits/{request_id}")
    def confirm_direct_design(project_id: str, request_id: UUID, payload: DecisionInput):
        rid = str(request_id)
        with transaction() as conn:
            conn.execute("BEGIN IMMEDIATE")
            project(conn, project_id)
            row = conn.execute("SELECT * FROM direct_design_edits WHERE project_id=? AND request_id=?",
                               (project_id, rid)).fetchone()
            if not row:
                raise HTTPException(404, "설계 제안을 찾을 수 없습니다.")
            outcome = json.loads(row["outcome"])
            decision = "applied" if payload.approve else "cancelled"
            if outcome["status"] != "confirmation":
                if outcome["status"] != decision:
                    raise HTTPException(409, "이미 처리된 설계 변경입니다.")
                return outcome
            if payload.approve:
                if "counts" in outcome:
                    expire_pending(conn, project_id, time.time())
                    if conn.execute("SELECT 1 FROM turns WHERE project_id=? AND status='pending'", (project_id,)).fetchone() or conn.execute(
                        "SELECT 1 FROM proposals WHERE project_id=?", (project_id,)
                    ).fetchone():
                        raise HTTPException(409, "채팅의 기존 설계 요청을 먼저 처리해 주세요.")
                candidate = Design.model_validate_json(row["design"])
                store_design(conn, project_id, row["base_version"], candidate)
                if "counts" in outcome:
                    outcome["design"] = encode_design(row["base_version"] + 1, candidate, exact=True)
            outcome["status"] = decision
            conn.execute("UPDATE direct_design_edits SET design=NULL,outcome=? WHERE project_id=? AND request_id=?",
                         (json.dumps(outcome), project_id, rid))
            return outcome

    @app.post("/api/projects/{project_id}/design/proposals/{request_id}")
    def decide(project_id: str, request_id: UUID, payload: DecisionInput):
        rid = str(request_id)
        with transaction() as conn:
            conn.execute("BEGIN IMMEDIATE")
            project(conn, project_id)
            row = conn.execute("SELECT * FROM turns WHERE project_id=? AND request_id=?", (project_id, rid)).fetchone()
            proposed = conn.execute("SELECT * FROM proposals WHERE project_id=? AND request_id=?", (project_id, rid)).fetchone()
            if not row:
                raise HTTPException(404, "변경 제안을 찾을 수 없습니다.")
            work = turn_data(row)["work"]
            if not proposed:
                expected = "applied" if payload.approve else "cancelled"
                if work and work["status"] == expected:
                    return turn_data(row)
                raise HTTPException(409, "이미 처리되었거나 더 이상 유효하지 않은 제안입니다.")
            if payload.approve:
                store_design(conn, project_id, proposed["base_version"], Design.model_validate_json(proposed["design"]))
            work["status"] = "applied" if payload.approve else "cancelled"
            conn.execute("UPDATE turns SET work_json=? WHERE id=?", (json.dumps(work, ensure_ascii=False), row["id"]))
            conn.execute("DELETE FROM proposals WHERE project_id=? AND request_id=?", (project_id, rid))
            return {**turn_data(row), "work": work}

    @app.get("/api/health")
    def health():
        return {"status": "ok", "auth_required": production.mode == "production", "ai_configured": bool(os.getenv("OPENAI_API_KEY")),
                "model": os.getenv("OPENAI_MODEL", "gpt-4.1-mini")}

    @app.get("/api/projects")
    def projects():
        with transaction() as conn:
            return [dict(row) for row in conn.execute("SELECT id,name,created_at FROM projects ORDER BY created_at DESC,rowid DESC")]

    @app.post("/api/projects", status_code=201)
    def create_project(payload: ProjectInput):
        project_id = str(uuid4())
        with transaction() as conn:
            conn.execute("INSERT INTO projects(id,name) VALUES(?,?)", (project_id, payload.name))
            return project(conn, project_id)

    @app.get("/api/projects/{project_id}")
    def get_project(project_id: str):
        with transaction() as conn:
            return project(conn, project_id)

    @app.patch("/api/projects/{project_id}")
    def rename(project_id: str, payload: ProjectInput):
        with transaction() as conn:
            conn.execute("UPDATE projects SET name=? WHERE id=?", (payload.name, project_id))
            return project(conn, project_id)

    @app.delete("/api/projects/{project_id}", status_code=204)
    def delete(project_id: str):
        with transaction() as conn:
            if not conn.execute("DELETE FROM projects WHERE id=?", (project_id,)).rowcount:
                raise HTTPException(404, "프로젝트를 찾을 수 없습니다.")
        return Response(status_code=204)

    @app.get("/api/projects/{project_id}/chat")
    def chat_history(project_id: str):
        with transaction() as conn:
            project(conn, project_id)
            expire_pending(conn, project_id, time.time())
            return [turn_data(row) for row in conn.execute("""SELECT request_id,message,status,reply,work_json
                FROM turns WHERE project_id=? ORDER BY id""", (project_id,))]

    @app.post("/api/projects/{project_id}/chat")
    def chat(project_id: str, payload: ChatInput):
        rid, now = str(payload.request_id), time.time()
        dummy = re.fullmatch(r"더미 데이터 생성 · 테이블: ([A-Za-z_가-힣][A-Za-z_0-9가-힣]{0,62}) · ([0-9]{1,3})행(?:\n조건: ([\s\S]+))?", payload.message)
        if dummy and not 1 <= int(dummy[2]) <= MAX_BATCH:
            raise HTTPException(422, f"더미 데이터는 1~{MAX_BATCH}행까지 요청할 수 있습니다.")
        with transaction() as conn:
            conn.execute("BEGIN IMMEDIATE")
            project(conn, project_id)
            expire_pending(conn, project_id, now)
            row = conn.execute("SELECT * FROM turns WHERE project_id=? AND request_id=?",
                               (project_id, rid)).fetchone()
            if row and row["message"] != payload.message:
                raise HTTPException(409, "같은 요청 ID로 다른 메시지를 보낼 수 없습니다.")
            if row and row["status"] == "completed":
                return turn_data(row)
            if conn.execute("SELECT 1 FROM proposals WHERE project_id=?", (project_id,)).fetchone():
                raise HTTPException(409, "기존 설계 변경 제안을 먼저 적용하거나 취소해 주세요.")
            version, design = load_design(conn, project_id)
            if dummy:
                if not data.has_database(project_id):
                    raise HTTPException(409, "더미 데이터를 생성하려면 실제 DB를 먼저 구축해 주세요.")
                _, built = data.built_snapshot(project_id)
                if not any(table.name == dummy[1] for table in built.tables):
                    raise HTTPException(422, "실제 DB에 대상 테이블이 없습니다.")
            if conn.execute("SELECT 1 FROM turns WHERE project_id=? AND status='pending'", (project_id,)).fetchone():
                raise HTTPException(409, "이 프로젝트의 답변을 생성 중입니다.")
            if row:
                newer = conn.execute("SELECT 1 FROM turns WHERE project_id=? AND id>?", (project_id, row["id"])).fetchone()
                if newer:
                    raise HTTPException(409, "뒤에 새 메시지가 있습니다. 최신 대화에서 이어가 주세요.")
                turn_id = row["id"]
                conn.execute("UPDATE turns SET status='pending',started_at=? WHERE id=?", (now, turn_id))
            else:
                turn_id = conn.execute("""INSERT INTO turns(project_id,request_id,message,status,started_at)
                    VALUES(?,?,?,'pending',?)""", (project_id, rid, payload.message, now)).lastrowid
            previous = conn.execute("""SELECT id,request_id,message,reply,work_json FROM turns WHERE project_id=? AND status='completed'
                AND id<? ORDER BY id DESC LIMIT 25""", (project_id, turn_id)).fetchall()
            explicit_analysis = None
            if payload.resolve_request_id:
                explicit_analysis = conn.execute("""SELECT id,request_id,message,reply,work_json FROM turns
                    WHERE project_id=? AND request_id=? AND status='completed' AND id<?""",
                    (project_id, str(payload.resolve_request_id), turn_id)).fetchone()
                work = json.loads(explicit_analysis["work_json"] or "{}") if explicit_analysis else {}
                if work.get("status") != "analysis" or work["analysis"].get("closed"):
                    raise HTTPException(409, "이 요구사항 분석은 종료됐거나 찾을 수 없습니다.")
        history, size = [], len(payload.message)
        pending_analysis = explicit_analysis
        for item in previous:
            reply = item["reply"]
            work = json.loads(item["work_json"]) if item["work_json"] else {}
            if work.get("status") == "failed":
                continue
            if work.get("status") == "analysis":
                analysis = work["analysis"]
                if analysis.get("closed") == "cancelled":
                    continue
                if not analysis.get("closed") and (pending_analysis is None or item["request_id"] == str(payload.resolve_request_id)):
                    pending_analysis = item
                reply += "\n[요구사항 분석 기록] " + json.dumps(analysis, ensure_ascii=False)
            if work.get("data_proposal"):
                fact = {"applied": "사용자 확인 후 적용 완료", "cancelled": "사용자가 취소함",
                        "confirmation": "사용자 확인 대기 중"}[work["status"]]
                reply += f"\n[서버 기록: 이 요청의 데이터 변경 제안은 {fact}.]"
            size += len(item["message"]) + len(reply)
            if size > 30000:
                break
            history[0:0] = [{"role": "user", "content": item["message"]},
                            {"role": "assistant", "content": reply}]
        history.append({"role": "user", "content": payload.message})
        if explicit_analysis:
            original = explicit_analysis["message"]
            facts = json.loads(explicit_analysis["work_json"])["analysis"]
            history = [{"role": "user", "content": original},
                       {"role": "assistant", "content": "요구사항 분석: " + json.dumps(facts, ensure_ascii=False)},
                       {"role": "user", "content": payload.message}]

        def database_tool(name, arguments):
            if name == "diagnose_design":
                try:
                    report = run_diagnosis(project_id, "draft")["report"]
                except HTTPException as exc:
                    raise ValueError(str(exc.detail)) from exc
                return dict(status="ok", version=report["version"], failure=report["failure"],
                            findings=[dict(title=item["title"], severity=item["severity"]) for item in report["items"]])
            with transaction() as conn:
                if name == "build_database":
                    conn.execute("BEGIN IMMEDIATE")
                project(conn, project_id)
                current, current_design = load_design(conn, project_id)
                if name == "get_database_status":
                    return data.status(project_id, current)
                if name == "get_database_schema":
                    return data.describe(project_id)
                if name == "build_database":
                    lease = conn.execute("SELECT 1 FROM turns WHERE id=? AND status='pending' AND started_at=?",
                                         (turn_id, now)).fetchone()
                    if not lease or current != version:
                        raise DataError("설계 또는 요청 상태가 바뀌었습니다. 다시 요청해 주세요.", 409)
                    return data.build(project_id, current, current_design)
                if name == "query_database":
                    return data.query(project_id, arguments.sql, for_ai=True)
                if dummy and (not isinstance(arguments, RowBatch) or not arguments.synthetic or arguments.matching
                              or arguments.changes or any(group.table != dummy[1] for group in arguments.inserts)
                              or sum(len(group.rows) for group in arguments.inserts) != int(dummy[2])):
                    raise DataError(f"{dummy[1]} 테이블에만 더미 데이터 {dummy[2]}행을 일괄 추가해야 합니다.")
                revision, preview = data.preview(project_id, arguments)
                return dict(status="staged", revision=revision, preview=preview)

        tool_trace = []
        pending_quotes = []
        if pending_analysis:
            pending_quotes = [quote for conflict in json.loads(pending_analysis["work_json"])["analysis"]["conflicts"]
                              for quote in conflict["quotes"]]
        try:
            if respond is not None:
                result = AgentResult(respond(history))
            else:
                result = (agent(history, design, database_tool, tool_trace, pending_quotes,
                                (dummy[1], int(dummy[2])) if dummy else None, client_factory=ai_client)
                          if agent is openai_agent else agent(history, design))
        except Exception as error:
            logging.getLogger(__name__).warning("Chat failed request=%s type=%s", rid, type(error).__name__)
            with transaction() as conn:
                conn.execute("""UPDATE turns SET status='failed' WHERE id=? AND project_id=?
                    AND request_id=? AND started_at=? AND status='pending'""", (turn_id, project_id, rid, now))
            if isinstance(error, HTTPException):
                raise
            raise HTTPException(502, "AI 답변을 받지 못했습니다. 저장된 메시지로 다시 시도해 주세요.") from error
        finally:
            if tool_trace:
                logging.getLogger("uvicorn.error").info("Chat tool trace request=%s steps=%s", rid, " > ".join(tool_trace))
        with transaction() as conn:
            conn.execute("BEGIN IMMEDIATE")
            lease = conn.execute("""SELECT id FROM turns WHERE id=? AND project_id=? AND request_id=?
                AND started_at=? AND status='pending'""", (turn_id, project_id, rid, now)).fetchone()
            if not lease:
                raise HTTPException(409, "요청이 만료되었거나 프로젝트가 삭제되었습니다.")
            work = None
            reply = result.reply
            if result.analysis and result.analysis["state"] in ("ambiguity", "conflict"):
                result.design = None
                result.data_proposal = None
                work = dict(status="analysis", analysis=result.analysis)
            if result.design is not None:
                try:
                    if explicit_analysis:
                        latest = conn.execute("SELECT work_json FROM turns WHERE id=?", (explicit_analysis["id"],)).fetchone()
                        if not latest or json.loads(latest["work_json"])["analysis"].get("closed"):
                            raise ValueError("사용자 확인 전에 원래 분석 요청이 종료되었습니다.")
                    current, _ = load_design(conn, project_id)
                    if current != version:
                        raise ValueError("설계 버전이 달라 변경을 적용할 수 없습니다.")
                    validate_design(result.design)
                    if result.destructive:
                        conn.execute("INSERT INTO proposals VALUES(?,?,?,?)",
                                     (project_id, rid, version, result.design.model_dump_json()))
                        work = dict(status="confirmation", changes=result.changes, risks=result.destructive)
                        reply = "검증한 설계 변경입니다. 적용 여부를 확인해 주세요."
                    else:
                        store_design(conn, project_id, version, result.design)
                        work = dict(status="applied", changes=result.changes)
                        reply = "검증한 설계 변경을 저장했습니다. 실제 SQLite 데이터베이스의 구조 반영은 데이터 탭에서 진행할 수 있습니다."
                except ValueError as error:
                    work = dict(status="failed", errors=[str(error)])
                    reply = "변경을 적용하지 않았습니다. 아래 검증 결과를 확인해 주세요."
            elif result.errors:
                work = dict(status="failed", errors=result.errors)
                if result.analysis:
                    reply = "설계 변경을 저장하지 않았습니다. 아래의 검사 결과를 확인해 주세요."
            if dummy and not result.data_proposal and work is None:
                work = dict(status="failed", errors=["검증을 통과한 생성 제안이 없습니다. 데이터는 변경되지 않았습니다."])
            if result.data_proposal:
                revision, change, preview = result.data_proposal
                proposed = save_data_proposal(conn, project_id, rid, revision, change, preview)
                work = dict(status="confirmation", data_proposal=proposed)
                reply = "실제 DB의 데이터 변경 제안입니다. 대상과 내용을 확인해 주세요."
            if result.data_events:
                work = work or dict(status="applied")
                work["data_events"] = result.data_events
            if work and result.analysis:
                work["analysis"] = result.analysis
            if (work and work["status"] in ("applied", "confirmation") and result.design is not None and pending_analysis
                    and (payload.resolve_request_id or result.analysis and result.analysis.get("continuation"))):
                old = json.loads(pending_analysis["work_json"])
                old["analysis"]["closed"] = "resolved"
                conn.execute("UPDATE turns SET work_json=? WHERE id=?", (json.dumps(old), pending_analysis["id"]))
            conn.execute("UPDATE turns SET status='completed',reply=?,work_json=? WHERE id=?",
                         (reply, json.dumps(work, ensure_ascii=False) if work else None, turn_id))
        return dict(request_id=rid, message=payload.message, status="completed", reply=reply, work=work)

    register_tabular_routes(app, data, transaction, project, import_slots, remember_import, forget_import, ai_client)

    @app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    def unknown_api():
        raise HTTPException(404, "API 경로를 찾을 수 없습니다.")

    if static_path.is_dir():
        app.mount("/", StaticFiles(directory=static_path, html=True), name="workspace")
    return app


app = create_app()
