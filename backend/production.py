"""Shared-password access and single-instance request budgets."""
from collections import deque
from contextlib import contextmanager
import hashlib
import hmac
import json
import os
import re
import secrets
from threading import Lock
import time
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

COOKIE = "__Host-chatdbt_session"
ITERATIONS = 600_000
AI_PATH = re.compile(r"/api/projects/[^/]+/(?:chat|diagnosis|diagnosis/[^/]+/preview)|/api/tabular/[^/]+/suggest")


def password_hash(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS)
    return f"pbkdf2_sha256${ITERATIONS}${salt.hex()}${digest.hex()}"


def setting(name, default, minimum, maximum):
    try:
        number = int(os.getenv(name, str(default)))
    except ValueError:
        number = 0
    if not minimum <= number <= maximum:
        raise RuntimeError(f"Invalid {name} (expected {minimum}–{maximum})")
    return number


def problem(status, detail, retry=None):
    headers = {"Cache-Control": "no-store"}
    if retry:
        headers["Retry-After"] = str(retry)
    return JSONResponse({"detail": detail}, status, headers=headers)


class Production:
    def __init__(self, mode):
        self.mode = mode
        self.lock = Lock()
        self.sessions = {}
        self.login_attempts = deque()
        self.ai_requests = deque()
        self.ai_calls = deque()
        self.active = set()

    def configure(self):
        if self.mode not in ("development", "production"):
            raise RuntimeError("CHATDBT_MODE must be development or production")
        self.concurrency = setting("CHATDBT_AI_CONCURRENCY", 2, 1, 16)
        self.ai_window = setting("CHATDBT_AI_WINDOW_SECONDS", 600, 1, 86400)
        self.request_limit = setting("CHATDBT_AI_REQUEST_LIMIT", 20, 1, 5000)
        self.call_limit = setting("CHATDBT_AI_CALL_LIMIT", 100, 1, 20000)
        if self.mode == "development":
            if os.getenv("RENDER") == "true" or os.getenv("RENDER_EXTERNAL_URL"):
                raise RuntimeError("Render requires CHATDBT_MODE=production")
            return
        self.ttl = setting("CHATDBT_SESSION_SECONDS", 28800, 1, 86400)
        self.login_limit = setting("CHATDBT_LOGIN_ATTEMPTS", 10, 1, 100)
        self.login_window = setting("CHATDBT_LOGIN_WINDOW_SECONDS", 300, 1, 3600)
        self.password = os.getenv("CHATDBT_PASSWORD_HASH", "")
        key = os.getenv("CHATDBT_SESSION_KEY", "")
        self.origin = (os.getenv("CHATDBT_PUBLIC_ORIGIN") or os.getenv("RENDER_EXTERNAL_URL") or "").rstrip("/")
        expected_hash = rf"pbkdf2_sha256\${ITERATIONS}\$[0-9a-f]{{32}}\$[0-9a-f]{{64}}"
        if not re.fullmatch(expected_hash, self.password):
            raise RuntimeError("Valid CHATDBT_PASSWORD_HASH is required in production")
        if not re.fullmatch(r"[0-9a-fA-F]{64}", key):
            raise RuntimeError("CHATDBT_SESSION_KEY must contain 32 random bytes in hex")
        parsed = urlsplit(self.origin)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.path or parsed.query or parsed.fragment):
            raise RuntimeError("A valid HTTPS CHATDBT_PUBLIC_ORIGIN or RENDER_EXTERNAL_URL is required")
        self.secret = bytes.fromhex(key)

    @staticmethod
    def purge(queue, now, window):
        while queue and queue[0] <= now - window:
            queue.popleft()

    def signed(self, token):
        return token + "." + hmac.new(self.secret, token.encode(), hashlib.sha256).hexdigest()

    def session(self, request):
        cookie = request.cookies.get(COOKIE, "")
        token = cookie.partition(".")[0]
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}\.[0-9a-f]{64}", cookie) or not hmac.compare_digest(self.signed(token), cookie):
            return None
        with self.lock:
            expiry = self.sessions.get(token, 0)
            if time.monotonic() < expiry:
                return token
            self.sessions.pop(token, None)
        return None

    def check_password(self, password):
        now = time.monotonic()
        with self.lock:
            self.purge(self.login_attempts, now, self.login_window)
            if len(self.login_attempts) >= self.login_limit:
                return problem(429, "로그인 시도가 너무 많습니다. 잠시 후 다시 시도해 주세요.", self.login_window)
            self.login_attempts.append(now)
        salt = bytes.fromhex(self.password.split("$")[2])
        if not hmac.compare_digest(password_hash(password, salt), self.password):
            return problem(401, "접속 비밀번호가 올바르지 않습니다.")
        token = secrets.token_urlsafe(32)
        with self.lock:
            if now in self.login_attempts:
                self.login_attempts.remove(now)
            self.sessions = {value: expiry for value, expiry in self.sessions.items() if expiry > now}
            if len(self.sessions) >= 1024:
                self.sessions.pop(next(iter(self.sessions)))
            self.sessions[token] = now + self.ttl
        response = JSONResponse({"ok": True})
        response.set_cookie(COOKIE, self.signed(token), max_age=self.ttl, secure=True, httponly=True,
                            samesite="strict", path="/")
        return response

    def count_call(self):
        now = time.monotonic()
        with self.lock:
            self.purge(self.ai_calls, now, self.ai_window)
            if len(self.ai_calls) >= self.call_limit:
                raise AILimit()
            self.ai_calls.append(now)

    def admit(self, path):
        now = time.monotonic()
        with self.lock:
            self.purge(self.ai_requests, now, self.ai_window)
            self.purge(self.ai_calls, now, self.ai_window)
            if path in self.active:
                return problem(409, "같은 AI 작업을 처리 중입니다. 완료 후 다시 시도해 주세요.")
            if (len(self.active) >= self.concurrency or len(self.ai_requests) >= self.request_limit
                    or len(self.ai_calls) >= self.call_limit):
                return problem(429, "AI 사용 한도에 도달했습니다. 잠시 후 다시 시도해 주세요.", self.ai_window)
            self.active.add(path)
            self.ai_requests.append(now)
        return None

    def install(self, app, static_path):
        @app.post("/api/auth/login")
        async def login(request: Request):
            if self.mode != "production":
                return problem(404, "운영 인증이 비활성화되어 있습니다.")
            body = bytearray()
            async for chunk in request.stream():
                if len(body) + len(chunk) > 4096:
                    return problem(413, "로그인 요청이 너무 큽니다.")
                body.extend(chunk)
            try:
                payload = json.loads(body)
                password = payload.get("password") if isinstance(payload, dict) else None
                if not isinstance(password, str) or not 1 <= len(password) <= 256:
                    raise ValueError()
                password.encode("utf-8")
            except (ValueError, UnicodeError):
                return problem(422, "접속 비밀번호를 입력해 주세요.")
            return await run_in_threadpool(self.check_password, password)

        @app.post("/api/auth/logout")
        async def logout(request: Request):
            if self.mode != "production":
                return problem(404, "운영 인증이 비활성화되어 있습니다.")
            token = self.session(request)
            with self.lock:
                self.sessions.pop(token, None)
            response = JSONResponse({"ok": True})
            response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
            return response

        @app.get("/login", include_in_schema=False)
        async def login_page():
            if self.mode != "production":
                return RedirectResponse("/")
            page = static_path / "index.html"
            if not page.is_file():
                return problem(503, "로그인 화면을 불러올 수 없습니다.")
            return FileResponse(page)

        @app.middleware("http")
        async def protect(request, call_next):
            path = request.url.path
            method = request.method
            health = path == "/healthz" and method in ("GET", "HEAD")
            public = health or path == "/login" and method == "GET" or (
                method in ("GET", "HEAD") and re.fullmatch(r"/assets/[A-Za-z0-9_.-]+\.(?:js|css)", path)
            )
            if self.mode == "production" and not public:
                login_route = path == "/api/auth/login" and method == "POST"
                if not login_route and not self.session(request):
                    if path.startswith("/api/") or method not in ("GET", "HEAD"):
                        return problem(401, "먼저 로그인해 주세요.")
                    return RedirectResponse("/login", status_code=303, headers={"Cache-Control": "no-store"})
                if method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("origin") != self.origin:
                    return problem(403, "요청 출처를 확인할 수 없습니다.")
            metered = method == "POST" and bool(AI_PATH.fullmatch(path)) and (
                not path.endswith("/suggest") or request.query_params.get("use_ai", "").lower() in ("1", "true", "yes", "on", "t", "y")
            )
            if metered and (denied := self.admit(path)):
                return denied
            try:
                response = await call_next(request)
                if self.mode == "production" and not health and not path.startswith("/assets/"):
                    response.headers["Cache-Control"] = "no-store"
                return response
            finally:
                if metered:
                    with self.lock:
                        self.active.discard(path)


class AILimit(HTTPException):
    def __init__(self):
        super().__init__(429, "AI 호출 한도에 도달했습니다. 잠시 후 다시 시도해 주세요.")


class MeteredResponses:
    def __init__(self, responses, budget):
        self.responses = responses
        self.budget = budget

    def create(self, **kwargs):
        self.budget.count_call()
        return self.responses.create(**kwargs)


@contextmanager
def metered_openai(client, budget):
    from types import SimpleNamespace
    with client as connected:
        yield SimpleNamespace(responses=MeteredResponses(connected.responses, budget))
