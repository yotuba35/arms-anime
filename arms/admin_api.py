"""Authenticated same-origin management API for the explicitly enabled engine."""
import hashlib
import os
import secrets
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import Field

from .admin_engine import Command, Conflict, Engine, Input, audit
from .config import setting
from .policy import load
from .program_content import details as program_details
from .service import data_dir
from .sources import SourceError
from .store import connect

router = APIRouter(prefix="/admin", include_in_schema=False)
SESSION_SECONDS = 8 * 3600


class Login(Input):
    password: str = Field(min_length=1, max_length=512)


class PasswordChange(Input):
    current_password: str = Field(min_length=1, max_length=512)
    new_password: str = Field(min_length=16, max_length=512)


class SessionRevoke(Input):
    id: str = Field(min_length=1, max_length=100)


def password_hash(password):
    salt = secrets.token_hex(16)
    value = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
    return f"arms-scrypt-v1${salt}${value}"


def password_matches(password, stored):
    if isinstance(stored, bytes):
        return secrets.compare_digest(Access.digest(password), stored)
    if stored.startswith("arms-scrypt-v1$"):
        try:
            _, salt, expected = stored.split("$")
            value = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
            return secrets.compare_digest(value, expected)
        except ValueError:
            return False
    return secrets.compare_digest(Access.digest(password), Access.digest(stored))


class Access:
    def __init__(self, origin, password, password_file=None):
        parsed = urlsplit(origin)
        local_http = parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if (not parsed.hostname or parsed.username or parsed.path or parsed.query or parsed.fragment
                or (parsed.scheme != "https" and not local_http)):
            raise ValueError("ARMS_ADMIN_ORIGIN must be an HTTPS origin or local HTTP origin")
        if len(password) < 16:
            raise ValueError("ARMS_ADMIN_PASSWORD must contain at least 16 characters")
        self.origin = origin
        self.host = parsed.netloc
        self.secure = not local_http
        self.cookie = "__Host-arms-admin" if self.secure else "arms-admin-local"
        self.password = password if password.startswith("arms-scrypt-v1$") else self.digest(password)
        self.password_file = Path(password_file) if password_file else None
        self.lock = threading.Lock()
        self.sessions = {}
        self.failures = 0
        self.next_attempt = 0

    @staticmethod
    def digest(value):
        return hashlib.sha256(value.encode()).digest()

    def authenticate(self, password):
        now = time.monotonic()
        with self.lock:
            if now < self.next_attempt:
                raise HTTPException(429, "しばらく待って再試行してください")
            if not password_matches(password, self.password):
                self.failures += 1
                self.next_attempt = now + min(60, 2 ** min(6, self.failures))
                raise HTTPException(401, "パスワードを確認してください")
            self.failures = 0
            self.sessions = {key: row for key, row in self.sessions.items() if row[0] > now}
            if len(self.sessions) >= 64:
                self.sessions.pop(next(iter(self.sessions)))
            token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            self.sessions[self.digest(token)] = (now + SESSION_SECONDS, csrf, secrets.token_urlsafe(18), time.time())
            return token, csrf

    def session(self, request):
        with self.lock:
            row = self.sessions.get(self.digest(request.cookies.get(self.cookie, "")))
            if not row or row[0] <= time.monotonic():
                raise HTTPException(401, "ログインしてください")
            return row[1]

    def revoke(self, request):
        with self.lock:
            self.sessions.pop(self.digest(request.cookies.get(self.cookie, "")), None)

    def change_password(self, request, current, new):
        with self.lock:
            key = self.digest(request.cookies.get(self.cookie, ""))
            row = self.sessions.get(key)
            now = time.monotonic()
            if not row or row[0] <= now:
                raise HTTPException(401, "ログインしてください")
            if now < self.next_attempt:
                raise HTTPException(429, "しばらく待って再試行してください")
            if not password_matches(current, self.password):
                self.failures += 1
                self.next_attempt = now + min(60, 2 ** min(6, self.failures))
                raise HTTPException(400, "現在のパスワードを確認してください")
            if not self.password_file:
                raise HTTPException(409, "ADMIN_PASSWORD_FILEでの起動が必要です")
            if current == new:
                raise HTTPException(400, "異なる新パスワードを指定してください")
            encoded = password_hash(new)
            temporary = None
            try:
                fd, temporary = tempfile.mkstemp(prefix=".arms-password-", dir=self.password_file.parent)
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    stream.write(encoded + "\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self.password_file)
            except OSError:
                raise HTTPException(503, "パスワードファイルを更新できません。保存先の権限を確認してください") from None
            finally:
                if temporary and os.path.exists(temporary):
                    os.unlink(temporary)
            self.password = encoded
            self.failures = 0
            self.next_attempt = 0
            self.sessions = {key: row}

    def session_list(self, request):
        with self.lock:
            now = time.monotonic()
            self.sessions = {key: row for key, row in self.sessions.items() if row[0] > now}
            current = self.digest(request.cookies.get(self.cookie, ""))
            return [{"id": row[2], "current": key == current,
                     "created_at": row[3], "expires_at": time.time() + row[0] - now}
                    for key, row in self.sessions.items()]

    def revoke_id(self, ident):
        with self.lock:
            self.sessions = {key: row for key, row in self.sessions.items() if row[2] != ident}


@asynccontextmanager
async def engine_lifespan(app):
    password_file = setting("ADMIN_PASSWORD_FILE")
    password = Path(password_file).read_text(encoding="utf-8").rstrip("\r\n") if password_file else setting("ADMIN_PASSWORD", "")
    access = Access(setting("ADMIN_ORIGIN", "http://127.0.0.1:8212"), password, password_file)
    engine = Engine(data_dir())
    engine.initialize()
    app.state.management = (engine, access)
    timer = threading.Thread(target=engine.tick, daemon=True)
    timer.start()
    try:
        yield
    finally:
        engine.shutdown.set()
        timer.join(timeout=3)
        app.state.management = None


def context(request, *, authenticated=True):
    current = getattr(request.app.state, "management", None)
    if not current:
        raise HTTPException(404)
    engine, access = current
    if request.headers.get("host") != access.host:
        raise HTTPException(403, "管理画面のホストが一致しません")
    if request.method == "POST" and request.headers.get("origin") != access.origin:
        raise HTTPException(403, "管理画面と異なるオリジンです")
    csrf = access.session(request) if authenticated else None
    if authenticated and request.method == "POST":
        supplied = request.headers.get("x-arms-csrf", "")
        if not supplied.isascii() or not secrets.compare_digest(supplied, csrf):
            raise HTTPException(403, "画面を再読み込みしてください")
    return engine, access, csrf


def response(payload, status=200):
    return JSONResponse(payload, status_code=status, headers={"Cache-Control": "no-store"})


@router.get("/session")
def session(request: Request):
    _, access, _ = context(request, authenticated=False)
    try:
        return response({"authenticated": True, "csrf": access.session(request)})
    except HTTPException:
        return response({"authenticated": False})


@router.post("/login")
def login(request: Request, payload: Login):
    engine, access, _ = context(request, authenticated=False)
    token, csrf = access.authenticate(payload.password)
    with connect(engine.path) as db, db:
        audit(db, "login", {})
    result = response({"authenticated": True, "csrf": csrf})
    result.set_cookie(access.cookie, token, max_age=SESSION_SECONDS, secure=access.secure,
                      httponly=True, samesite="strict", path="/")
    return result


@router.post("/logout")
def logout(request: Request):
    _, access, _ = context(request)
    access.revoke(request)
    result = response({"authenticated": False})
    result.delete_cookie(access.cookie, secure=access.secure, httponly=True, samesite="strict", path="/")
    return result


@router.get("/sessions")
def sessions(request: Request):
    _, access, _ = context(request)
    return response({"sessions": access.session_list(request), "password_change_available": bool(access.password_file)})


@router.post("/sessions/revoke")
def revoke_session(request: Request, payload: SessionRevoke):
    _, access, _ = context(request)
    access.revoke_id(payload.id)
    return response({"ok": True})


@router.post("/password")
def change_password(request: Request, payload: PasswordChange):
    _, access, _ = context(request)
    access.change_password(request, payload.current_password, payload.new_password)
    return response({"ok": True})


@router.get("/state")
def state(request: Request):
    engine, _, _ = context(request)
    return response(engine.snapshot())


@router.get("/work-content")
def work_content(request: Request, work: str = Query(min_length=1, max_length=300),
                 offset: int = Query(default=0, ge=0, le=100_000)):
    engine, _, _ = context(request)
    with connect(engine.path, readonly=True) as db:
        db.execute("BEGIN")
        _, policy = load(db)
        aliases = policy["aliases"]
        target = aliases.get(work, work)
        works = [target, *(key for key, canonical in aliases.items() if canonical == target)]
        return response(program_details(db, works, offset))


@router.post("/command")
def command(request: Request, cmd: Command):
    engine, _, _ = context(request)
    try:
        if cmd.operation in {"dry-run", "sync", "approve", "cancel"}:
            return response(engine.queue(cmd.operation, cmd), status=202)
        return response({"revision": engine.mutate(cmd)})
    except Conflict as exc:
        raise HTTPException(409, str(exc)) from None
    except SourceError as exc:
        raise HTTPException(409 if "already running" in str(exc) else 422, str(exc)) from None
