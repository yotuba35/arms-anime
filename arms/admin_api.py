"""Authenticated same-origin management API for the explicitly enabled engine."""
import hashlib
import json
import logging
import os
import secrets
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import Field

from .admin_auth import MAX_USERS, AuthStore
from .admin_engine import Command, Conflict, Engine, Input, audit
from .config import setting
from .policy import load
from .program_content import details as program_details
from .recorded_library import OutcomeUnknown
from .service import data_dir
from .sources import SourceError
from .store import connect

router = APIRouter(prefix="/admin", include_in_schema=False)
LOGGER = logging.getLogger(__name__)
SESSION_SECONDS = 8 * 3600
LOGIN_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,31}$"
AUTH_FILE = "admin-auth.json"


class Login(Input):
    login: str | None = Field(default=None, max_length=64)
    password: str = Field(min_length=1, max_length=512)


class PasswordChange(Input):
    current_password: str = Field(min_length=1, max_length=512)
    new_password: str = Field(min_length=16, max_length=512)


class Confirmed(Input):
    # The acting administrator's own password, re-entered for a sensitive change. Not needed while login is off.
    current_password: str | None = Field(default=None, max_length=512)


class UserAdd(Confirmed):
    login: str = Field(pattern=LOGIN_PATTERN)
    password: str = Field(min_length=16, max_length=512)


class UserRef(Confirmed):
    login: str = Field(pattern=LOGIN_PATTERN)


class UserPassword(UserRef):
    new_password: str = Field(min_length=16, max_length=512)


class LoginSwitch(Confirmed):
    enabled: bool


class RecordedDelete(Input):
    token: str = Field(min_length=1, max_length=64)
    recorded_id: int = Field(gt=0)
    confirm: Literal[True]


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
    def __init__(self, origin, password, password_file=None, auth_path=None):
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
        self.store = AuthStore(auth_path)
        # While the login is off there is no cookie to bind a CSRF token to, so one random per-process token
        # stands in. Cross-site pages cannot read it, and Host and Origin are still checked on every request.
        self.open_csrf = secrets.token_urlsafe(32)
        self.decoy = password_hash(secrets.token_urlsafe(24))
        self.lock = threading.Lock()
        self.sessions = {}
        self.failures = 0
        self.next_attempt = 0

    @staticmethod
    def digest(value):
        return hashlib.sha256(value.encode()).digest()

    @property
    def login_enabled(self):
        return self.store.data["login_enabled"]

    @property
    def users(self):
        return self.store.data["users"]

    @property
    def mode(self):
        """open: login off · users: ID and password · password: the original shared password."""
        return "open" if not self.login_enabled else "users" if self.users else "password"

    def _user(self, login):
        wanted = (login or "").casefold()
        return next((user for user in self.users if user["login"].casefold() == wanted), None)

    def _fail(self, now):
        self.failures += 1
        self.next_attempt = now + min(60, 2 ** min(6, self.failures))

    def _valid(self, key):
        """The live session for `key`; the lock is held. Sessions must match the current account mode."""
        row = self.sessions.get(key)
        if not row or row[0] <= time.monotonic():
            raise HTTPException(401, "ログインしてください")
        if (row[4] is None) == bool(self.users) or (row[4] and not self._user(row[4])):
            raise HTTPException(401, "ログインしてください")
        return row

    def _actor(self, request):
        """(key, row) of the signed-in administrator, or (None, None) while the login is off."""
        if not self.login_enabled:
            return None, None
        key = self.digest(request.cookies.get(self.cookie, ""))
        return key, self._valid(key)

    def _confirm(self, row, current, now):
        """Re-check the acting administrator's password before a sensitive change."""
        if row is None:
            return
        if now < self.next_attempt:
            raise HTTPException(429, "しばらく待って再試行してください")
        if not current:
            raise HTTPException(400, "現在のパスワードを入力してください")
        stored = self._user(row[4])["password"] if row[4] else self.password
        if not password_matches(current, stored):
            self._fail(now)
            raise HTTPException(400, "現在のパスワードを確認してください")

    def _writable(self):
        if self.store.damaged:
            raise HTTPException(503, "認証設定ファイルを読み込めません。内容を確認して再起動してください")

    def _save(self, **changes):
        data = json.loads(json.dumps(self.store.data))
        data.update(changes)
        try:
            self.store.save(data)
        except OSError:
            raise HTTPException(503, "認証設定ファイルを更新できません。保存先の権限を確認してください") from None

    def authenticate(self, password, login=None):
        now = time.monotonic()
        with self.lock:
            if not self.login_enabled:
                raise HTTPException(409, "ログインは無効です")
            if now < self.next_attempt:
                raise HTTPException(429, "しばらく待って再試行してください")
            if self.users:
                user = self._user(login)
                # Unknown IDs still pay the full hashing cost, so timing does not reveal which IDs exist.
                matched = password_matches(password, user["password"] if user else self.decoy) and user is not None
                message = "IDまたはパスワードを確認してください"
            else:
                user, matched, message = None, password_matches(password, self.password), "パスワードを確認してください"
            if not matched:
                self._fail(now)
                raise HTTPException(401, message)
            self.failures = 0
            self.sessions = {key: row for key, row in self.sessions.items() if row[0] > now}
            if len(self.sessions) >= 64:
                self.sessions.pop(next(iter(self.sessions)))
            token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            self.sessions[self.digest(token)] = (now + SESSION_SECONDS, csrf, secrets.token_urlsafe(18), time.time(),
                                                 user["login"] if user else None)
            return token, csrf

    def session(self, request):
        with self.lock:
            _, row = self._actor(request)
            return self.open_csrf if row is None else row[1]

    def revoke(self, request):
        with self.lock:
            self.sessions.pop(self.digest(request.cookies.get(self.cookie, "")), None)

    def change_password(self, request, current, new):
        """The signed-in administrator changes their own password (shared password or own account)."""
        with self.lock:
            key, row = self._actor(request)
            now = time.monotonic()
            if row is None:
                raise HTTPException(409, "ログインが無効のため、パスワードは変更できません")
            if row[4]:
                return self._set_password(key, row, row[4], new, current, now)
            if now < self.next_attempt:
                raise HTTPException(429, "しばらく待って再試行してください")
            if not password_matches(current, self.password):
                self._fail(now)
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

    def _set_password(self, key, row, login, new, current, now):
        self._writable()
        self._confirm(row, current, now)
        user = self._user(login)
        if not user:
            raise HTTPException(404, "ユーザーが見つかりません")
        if password_matches(new, user["password"]):
            raise HTTPException(400, "異なる新パスワードを指定してください")
        encoded = password_hash(new)
        self._save(users=[user | {"password": encoded} if item is user else item for item in self.users])
        self.failures = 0
        self.next_attempt = 0
        # The account's other sessions end; the acting administrator stays signed in.
        self.sessions = {k: r for k, r in self.sessions.items() if r[4] != user["login"] or k == key}

    def set_user_password(self, request, login, new, current):
        with self.lock:
            key, row = self._actor(request)
            self._set_password(key, row, login, new, current, time.monotonic())

    def add_user(self, request, login, password, current):
        with self.lock:
            key, row = self._actor(request)
            self._writable()
            self._confirm(row, current, time.monotonic())
            if self._user(login):
                raise HTTPException(409, "そのIDはすでに使われています")
            if len(self.users) >= MAX_USERS:
                raise HTTPException(409, f"登録できるユーザーは{MAX_USERS}人までです")
            first = not self.users
            entry = {"login": login, "password": password_hash(password), "created_at": time.time()}
            self._save(users=[*self.users, entry])
            self.failures = 0
            self.next_attempt = 0
            if first and row is not None:
                # The first account ends the shared-password era: it stops working, and only the session that
                # registered the account (now that account's) stays signed in.
                self.sessions = {key: row[:4] + (login,)}

    def delete_user(self, request, login, current):
        with self.lock:
            key, row = self._actor(request)
            self._writable()
            self._confirm(row, current, time.monotonic())
            user = self._user(login)
            if not user:
                raise HTTPException(404, "ユーザーが見つかりません")
            if row is not None and row[4] == user["login"]:
                raise HTTPException(409, "ログイン中のユーザー自身は削除できません")
            self._save(users=[item for item in self.users if item is not user])
            self.failures = 0
            self.next_attempt = 0
            self.sessions = {k: r for k, r in self.sessions.items() if r[4] != user["login"]}

    def set_login_enabled(self, request, enabled, current):
        with self.lock:
            _, row = self._actor(request)
            self._writable()
            if enabled == self.login_enabled:
                return
            if not enabled:
                self._confirm(row, current, time.monotonic())
            self._save(login_enabled=enabled)
            self.failures = 0
            self.next_attempt = 0
            self.sessions = {}

    def account_info(self, request):
        with self.lock:
            _, row = self._actor(request)
            actor = row[4] if row else None
            return {"login_enabled": self.login_enabled, "mode": self.mode, "current_user": actor,
                    "users": [{"login": user["login"], "created_at": user["created_at"], "current": user["login"] == actor}
                              for user in self.users],
                    "max_users": MAX_USERS, "auth_file_damaged": self.store.damaged}

    def session_list(self, request):
        with self.lock:
            now = time.monotonic()
            self.sessions = {key: row for key, row in self.sessions.items() if row[0] > now}
            current = self.digest(request.cookies.get(self.cookie, ""))
            return [{"id": row[2], "current": key == current, "user": row[4],
                     "created_at": row[3], "expires_at": time.time() + row[0] - now}
                    for key, row in self.sessions.items()]

    def revoke_id(self, ident):
        with self.lock:
            self.sessions = {key: row for key, row in self.sessions.items() if row[2] != ident}


@asynccontextmanager
async def engine_lifespan(app):
    password_file = setting("ADMIN_PASSWORD_FILE")
    password = Path(password_file).read_text(encoding="utf-8").rstrip("\r\n") if password_file else setting("ADMIN_PASSWORD", "")
    access = Access(setting("ADMIN_ORIGIN", "http://127.0.0.1:8212"), password, password_file, data_dir() / AUTH_FILE)
    if access.store.damaged:
        LOGGER.error("%s is unreadable: the shared password stays in force and account changes are refused", AUTH_FILE)
    if not access.login_enabled:
        LOGGER.warning("administrator login is switched off: anyone who can reach %s can use the management API", access.origin)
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


def record(engine, action, **detail):
    with connect(engine.path) as db, db:
        audit(db, action, detail)


@router.get("/session")
def session(request: Request):
    _, access, _ = context(request, authenticated=False)
    state = {"login_enabled": access.login_enabled, "mode": access.mode}
    try:
        return response({"authenticated": True, "csrf": access.session(request), **state})
    except HTTPException:
        return response({"authenticated": False, **state})


@router.post("/login")
def login(request: Request, payload: Login):
    engine, access, _ = context(request, authenticated=False)
    if not access.login_enabled:
        return response({"authenticated": True, "csrf": access.open_csrf, "login_enabled": False, "mode": "open"})
    token, csrf = access.authenticate(payload.password, payload.login)
    record(engine, "login", **({"user": payload.login} if access.users else {}))
    result = response({"authenticated": True, "csrf": csrf, "login_enabled": True, "mode": access.mode})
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
    info = access.account_info(request)
    # Sessions and the password only exist while the login is on.
    available = (info["mode"] == "users" and not info["auth_file_damaged"]) or (info["mode"] == "password" and bool(access.password_file))
    return response({"sessions": access.session_list(request), "password_change_available": available, **info})


@router.post("/sessions/revoke")
def revoke_session(request: Request, payload: SessionRevoke):
    _, access, _ = context(request)
    access.revoke_id(payload.id)
    return response({"ok": True})


@router.post("/password")
def change_password(request: Request, payload: PasswordChange):
    engine, access, _ = context(request)
    user = access.account_info(request)["current_user"]
    access.change_password(request, payload.current_password, payload.new_password)
    if user:
        record(engine, "user_password", user=user)
    return response({"ok": True})


@router.post("/users")
def add_user(request: Request, payload: UserAdd):
    engine, access, _ = context(request)
    access.add_user(request, payload.login, payload.password, payload.current_password)
    record(engine, "user_add", user=payload.login)
    return response({"ok": True, "mode": access.mode})


@router.post("/users/delete")
def delete_user(request: Request, payload: UserRef):
    engine, access, _ = context(request)
    access.delete_user(request, payload.login, payload.current_password)
    record(engine, "user_delete", user=payload.login)
    return response({"ok": True})


@router.post("/users/password")
def reset_user_password(request: Request, payload: UserPassword):
    engine, access, _ = context(request)
    access.set_user_password(request, payload.login, payload.new_password, payload.current_password)
    record(engine, "user_password", user=payload.login)
    return response({"ok": True})


@router.post("/login-enabled")
def switch_login(request: Request, payload: LoginSwitch):
    engine, access, _ = context(request)
    changed = payload.enabled != access.login_enabled
    access.set_login_enabled(request, payload.enabled, payload.current_password)
    if changed:
        record(engine, "login_on" if payload.enabled else "login_off")
    result = response({"ok": True, "login_enabled": access.login_enabled, "mode": access.mode})
    if changed:
        # Every session ended with the switch; the browser's cookie is stale either way.
        result.delete_cookie(access.cookie, secure=access.secure, httponly=True, samesite="strict", path="/")
    return result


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


@router.get("/recorded")
def recorded(request: Request):
    engine, _, _ = context(request)
    return response(engine.recordings())


@router.post("/recorded/delete")
def delete_recorded_item(request: Request, payload: RecordedDelete):
    engine, _, _ = context(request)

    def failed(status, message, outcome):
        # `outcome` is the only thing the screen may use to say "not deleted": "unchanged" means nothing was removed.
        return JSONResponse({"detail": message, "outcome": outcome}, status_code=status, headers={"Cache-Control": "no-store"})

    try:
        engine.delete_recording(payload.token, payload.recorded_id)
    except Conflict as exc:
        return failed(409, str(exc), "unchanged")
    except OutcomeUnknown as exc:
        return failed(502, str(exc), "unknown")
    except SourceError as exc:
        return failed(422, str(exc), "unchanged")
    return response({"ok": True, **engine.recordings()})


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
