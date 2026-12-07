import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from backend.main import create_app
from backend.production import COOKIE, password_hash


ORIGIN = "https://chatdbt.test"
PASSWORD = "synthetic integration test password"


class ProductionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hash = password_hash(PASSWORD)

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        settings = {
            "CHATDBT_PASSWORD_HASH": self.hash,
            "CHATDBT_SESSION_KEY": secrets.token_hex(32),
            "CHATDBT_PUBLIC_ORIGIN": ORIGIN,
        }
        env = patch.dict(os.environ, settings)
        env.start()
        self.addCleanup(env.stop)
        self.static = self.root / "dist"
        self.static.mkdir()
        (self.static / "index.html").write_text("<!doctype html><title>ChatDBT</title>", encoding="utf-8")
        self.storage = self.root / "storage" / "workspace.sqlite3"

    def client(self, **options):
        return TestClient(create_app(self.storage, static_path=self.static, mode="production", **options),
                          base_url=ORIGIN, follow_redirects=False, headers={"Origin": ORIGIN})

    def login(self, client):
        return client.post("/api/auth/login", json={"password": PASSWORD})

    def test_full_auth_boundary_and_restart_persistence(self):
        with self.client(respond=lambda _: "synthetic") as c:
            self.assertEqual(c.get("/healthz").json(), {"status": "ok"})
            self.assertEqual(c.get("/").headers["location"], "/login")
            self.assertEqual(c.get("/login").status_code, 200)
            for path in ("/api/projects", "/api/health", "/api/projects/anything/database/download"):
                self.assertEqual(c.get(path).status_code, 401)
            self.assertEqual(c.post("/api/projects/anything/chat", json={}).status_code, 401)
            self.assertEqual(c.post("/api/auth/login", json={"password": "incorrect"}).status_code, 401)
            response = self.login(c)
            self.assertEqual(response.status_code, 200)
            cookie = response.headers["set-cookie"].lower()
            for attr in ("secure", "httponly", "samesite=strict", "max-age=", "path=/"):
                self.assertIn(attr, cookie)
            self.assertEqual(c.get("/").status_code, 200)
            for path in ("/docs", "/redoc", "/openapi.json"):
                self.assertEqual(c.get(path).status_code, 404)
            self.assertEqual(c.post("/api/projects", json={"name": "csrf"},
                                    headers={"Origin": "https://elsewhere.test"}).status_code, 403)
            report = c.post("/api/imports/analyze", headers={"X-Import-Filename": "fixture.sql"},
                            content=b"CREATE TABLE sample (id INTEGER PRIMARY KEY); INSERT INTO sample VALUES(1);").json()
            p = "/api/projects/" + c.post("/api/imports/confirm",
                                         json={"token": report["token"], "name": "fixture"}).json()["id"]
            self.assertEqual(c.post(p + "/chat", json={"request_id": str(uuid4()), "message": "test"}).status_code, 200)
            self.assertEqual(c.get(p + "/database/download").status_code, 200)
            token = c.cookies.get(COOKIE)
            self.assertEqual(c.post("/api/auth/logout").status_code, 200)
            self.assertEqual(c.get(p + "/database/download", headers={"Cookie": f"{COOKIE}={token}"}).status_code, 401)
        with self.client() as c:
            self.login(c)
            self.assertEqual(len(c.get(p + "/chat").json()), 1)
            self.assertEqual(c.get(p + "/design").json()["version"], 1)
            self.assertEqual(c.post(p + "/database/query", json={"sql": "SELECT id FROM sample"}).json()["rows"], [[1]])

    def test_expired_session_and_login_throttle(self):
        with patch.dict(os.environ, {"CHATDBT_SESSION_SECONDS": "1", "CHATDBT_LOGIN_ATTEMPTS": "2"}):
            with self.client() as c:
                self.assertEqual(self.login(c).status_code, 200)
                token = c.cookies.get(COOKIE)
                time.sleep(1.03)
                self.assertEqual(c.get("/api/projects", headers={"Cookie": f"{COOKIE}={token}"}).status_code, 401)
                for expected in (401, 401, 429):
                    response = c.post("/api/auth/login", json={"password": "wrong"})
                    self.assertEqual(response.status_code, expected)
                self.assertIn("retry-after", response.headers)

    def test_missing_settings_fail_before_initializing_storage(self):
        with patch.dict(os.environ, {"CHATDBT_PASSWORD_HASH": ""}):
            with self.assertRaisesRegex(RuntimeError, "CHATDBT_PASSWORD_HASH"):
                with self.client():
                    pass
        self.assertFalse(self.storage.exists())

    def test_ai_request_limit_shared_by_chat_diagnosis_and_recommendations(self):
        with patch.dict(os.environ, {"CHATDBT_AI_REQUEST_LIMIT": "1"}), self.client(respond=lambda _: "synthetic") as c:
            self.login(c)
            p = "/api/projects/" + c.post("/api/projects", json={"name": "quota"}).json()["id"]
            self.assertEqual(c.post(p + "/chat", json={"request_id": str(uuid4()), "message": "test"}).status_code, 200)
            for route in (p + "/diagnosis", p + f"/diagnosis/{uuid4()}/preview",
                          f"/api/tabular/{uuid4()}/suggest?use_ai=true"):
                self.assertEqual(c.post(route, json={}).status_code, 429)
            self.assertNotEqual(c.post(f"/api/tabular/{uuid4()}/suggest", json={}).status_code, 429)

    def test_concurrency_and_ongoing_duplicate(self):
        entered, release = Event(), Event()

        def respond(_):
            entered.set()
            release.wait(5)
            return "synthetic"

        with patch.dict(os.environ, {"CHATDBT_AI_CONCURRENCY": "1"}), self.client(respond=respond) as c:
            self.login(c)
            p = "/api/projects/" + c.post("/api/projects", json={"name": "parallel"}).json()["id"]
            request = {"request_id": str(uuid4()), "message": "test"}
            worker = Thread(target=lambda: c.post(p + "/chat", json=request))
            worker.start()
            try:
                self.assertTrue(entered.wait(3))
                self.assertEqual(c.post(p + "/chat", json=request).status_code, 409)
                self.assertEqual(c.post(p + "/diagnosis").status_code, 429)
            finally:
                release.set()
                worker.join(7)

    def test_one_ai_request_cannot_exceed_provider_call_budget(self):
        events = []

        class Provider:
            def __init__(self, **_):
                self.responses = SimpleNamespace(create=self.create)

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def create(self, **_):
                events.append("provider call")
                return SimpleNamespace(output_text='{"scope":"design","actions":[],"question":null}')

        with patch.dict(os.environ, {"CHATDBT_AI_CALL_LIMIT": "1", "OPENAI_API_KEY": "synthetic"}), \
                patch("backend.main.OpenAI", Provider), self.client() as c:
            self.login(c)
            p = "/api/projects/" + c.post("/api/projects", json={"name": "multi-call"}).json()["id"]
            self.assertEqual(c.post(p + "/chat", json={"request_id": str(uuid4()), "message": "test"}).status_code, 429)
            self.assertEqual(events, ["provider call"])
            self.assertEqual(c.get(p + "/chat").json()[0]["status"], "failed")
