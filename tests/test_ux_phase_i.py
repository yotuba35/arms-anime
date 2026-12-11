"""Optional login and ID/password administrator accounts (UX Phase I). Fictional credentials only."""
import asyncio
import json
import sqlite3
import stat
from contextlib import contextmanager
from unittest.mock import patch

import httpx

from arms.admin_api import AUTH_FILE, Access, password_matches
from arms.admin_engine import Engine
from arms.api import app

ORIGIN = "https://manager.test"
SHARED = "fictional-shared-password"
KEN = "fictional-ken-password-1"
KEN2 = "fictional-ken-password-2"
HANA = "fictional-hana-password"


def bind(monkeypatch, engine, access):
    # monkeypatch undoes only the first binding of a test; later rebinding is a plain assignment.
    if hasattr(app.state, "management"):
        app.state.management = (engine, access)
    else:
        monkeypatch.setattr(app.state, "management", (engine, access), raising=False)


@contextmanager
def environment(tmp_path, monkeypatch, access=None):
    engine = Engine(tmp_path)
    engine.initialize()
    access = access or Access(ORIGIN, SHARED, auth_path=tmp_path / AUTH_FILE)
    bind(monkeypatch, engine, access)
    yield engine, access


def run(check):
    async def main():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as client:
            await check(client, lambda: httpx.AsyncClient(transport=transport, base_url=ORIGIN))
    asyncio.run(main())


async def sign_in(client, password=SHARED, login=None):
    body = {"password": password} | ({"login": login} if login else {})
    reply = await client.post("/admin/login", json=body, headers={"Origin": ORIGIN})
    return reply, ({"Origin": ORIGIN, "X-ARMs-CSRF": reply.json()["csrf"]} if reply.status_code == 200 else None)


def clear_throttle(access):
    access.failures = 0
    access.next_attempt = 0


def audit_rows(engine):
    with sqlite3.connect(engine.path) as db:
        return db.execute("SELECT action, detail FROM admin_audit ORDER BY rowid").fetchall()


def test_default_stays_shared_password_login(tmp_path, monkeypatch):
    with environment(tmp_path, monkeypatch) as (_, access):
        async def check(client, _):
            assert access.mode == "password" and access.login_enabled
            info = (await client.get("/admin/session")).json()
            assert info == {"authenticated": False, "login_enabled": True, "mode": "password"}
            assert (await client.get("/admin/state")).status_code == 401
            assert (await sign_in(client, "wrong-password-value"))[0].status_code == 401
            clear_throttle(access)
            reply, headers = await sign_in(client)
            assert reply.status_code == 200 and "__Host-arms-admin=" in reply.headers["set-cookie"]
            listing = (await client.get("/admin/sessions", headers=headers)).json()
            assert listing["login_enabled"] and listing["mode"] == "password" and listing["users"] == []
            assert listing["sessions"][0]["user"] is None
            assert not (tmp_path / AUTH_FILE).exists()  # nothing is written until an account or switch changes
        run(check)


def test_login_switch_off_keeps_host_origin_and_csrf_checks(tmp_path, monkeypatch):
    with environment(tmp_path, monkeypatch) as (engine, access):
        async def check(client, _):
            _, headers = await sign_in(client)
            off = {"enabled": False, "current_password": SHARED}
            assert (await client.post("/admin/login-enabled", json=off, headers={"Origin": ORIGIN})).status_code == 403
            assert (await client.post("/admin/login-enabled", json={"enabled": False}, headers=headers)).status_code == 400
            assert (await client.post("/admin/login-enabled", json=off | {"current_password": "wrong-password-value"},
                                      headers=headers)).status_code == 400
            assert access.login_enabled
            clear_throttle(access)
            switched = await client.post("/admin/login-enabled", json=off, headers=headers)
            assert switched.status_code == 200 and switched.json() == {"ok": True, "login_enabled": False, "mode": "open"}
            assert not access.sessions

            # The management API works without signing in...
            info = (await client.get("/admin/session")).json()
            assert info["authenticated"] and info["login_enabled"] is False and info["mode"] == "open"
            assert (await client.get("/admin/state")).status_code == 200
            assert (await client.get("/admin/sessions")).json()["sessions"] == []
            # ...but every request is still bound to the configured Host, and every write to Origin and CSRF.
            assert (await client.get("/admin/state", headers={"Host": "other.test"})).status_code == 403
            assert (await client.get("/admin/session", headers={"Host": "other.test"})).status_code == 403
            stop = {"operation": "stop", "revision": 0}
            assert (await client.post("/admin/command", json=stop, headers={"Origin": ORIGIN})).status_code == 403
            open_headers = {"Origin": ORIGIN, "X-ARMs-CSRF": info["csrf"]}
            assert (await client.post("/admin/command", json=stop, headers={"Origin": ORIGIN, "X-ARMs-CSRF": "bad"})).status_code == 403
            assert (await client.post("/admin/command", json=stop, headers=open_headers | {"Origin": "https://other.test"})).status_code == 403
            assert (await client.post("/admin/command", json=stop, headers=open_headers | {"Host": "other.test"})).status_code == 403
            assert (await client.post("/admin/command", json=stop, headers=open_headers)).status_code == 200
            assert (await client.get("/admin/state")).json()["stopped"] is True
            # The session-bound CSRF token of an earlier login is not the open token.
            assert (await client.post("/admin/command", json=stop | {"operation": "stop"}, headers=headers)).status_code == 403
            # Login and password change make no sense while off, and no cookie is issued.
            attempt = await sign_in(client, "anything-at-all-here")
            assert attempt[0].status_code == 200 and "set-cookie" not in attempt[0].headers
            assert (await client.post("/admin/password", headers=open_headers,
                                      json={"current_password": SHARED, "new_password": "another-fictional-pass"})).status_code == 409
            assert [row[0] for row in audit_rows(engine) if row[0].startswith("login_")] == ["login_off"]
        run(check)


def test_login_switch_back_on_and_persistence(tmp_path, monkeypatch):
    with environment(tmp_path, monkeypatch) as (engine, access):
        async def check(client, _):
            _, headers = await sign_in(client)
            assert (await client.post("/admin/login-enabled", json={"enabled": False, "current_password": SHARED},
                                      headers=headers)).status_code == 200
            open_headers = {"Origin": ORIGIN, "X-ARMs-CSRF": (await client.get("/admin/session")).json()["csrf"]}
            # A restart keeps the choice.
            restarted = Access(ORIGIN, SHARED, auth_path=tmp_path / AUTH_FILE)
            assert restarted.mode == "open"
            assert stat.S_IMODE((tmp_path / AUTH_FILE).stat().st_mode) == 0o600
            # Turning it back on needs no password and ends in the login screen, not in a signed-in session.
            back = await client.post("/admin/login-enabled", json={"enabled": True}, headers=open_headers)
            assert back.status_code == 200 and back.json()["mode"] == "password"
            assert (await client.get("/admin/state")).status_code == 401
            assert (await client.post("/admin/command", json={"operation": "stop", "revision": 0}, headers=open_headers)).status_code == 401
            assert (await sign_in(client, "wrong-password-value"))[0].status_code == 401
            clear_throttle(access)
            assert (await sign_in(client))[0].status_code == 200
            assert Access(ORIGIN, SHARED, auth_path=tmp_path / AUTH_FILE).mode == "password"
            assert [row[0] for row in audit_rows(engine) if row[0].startswith("login_o")] == ["login_off", "login_on"]
        run(check)


def test_damaged_auth_file_fails_closed_and_is_left_alone(tmp_path, monkeypatch):
    path = tmp_path / AUTH_FILE
    for broken in ("{not json", json.dumps({"version": 1, "login_enabled": "no", "users": []}),
                   json.dumps({"version": 1, "login_enabled": False, "users": [{"login": "x", "password": "plain-text", "created_at": 1}]})):
        path.write_text(broken)
        with environment(tmp_path, monkeypatch, Access(ORIGIN, SHARED, auth_path=path)) as (_, access):
            assert access.login_enabled and access.mode == "password" and access.store.damaged

            async def check(client, _):
                assert (await client.get("/admin/state")).status_code == 401
                _, headers = await sign_in(client)
                assert (await client.get("/admin/sessions", headers=headers)).json()["auth_file_damaged"] is True
                for target, body in (("users", {"login": "ken", "password": KEN, "current_password": SHARED}),
                                     ("login-enabled", {"enabled": False, "current_password": SHARED})):
                    assert (await client.post("/admin/" + target, json=body, headers=headers)).status_code == 503
            run(check)
            assert path.read_text() == broken


def test_first_account_replaces_shared_password(tmp_path, monkeypatch):
    with environment(tmp_path, monkeypatch) as (engine, access):
        async def check(client, new_client):
            _, headers = await sign_in(client)
            async with new_client() as other:
                _, other_headers = await sign_in(other)
                add = {"login": "Ken.Admin", "password": KEN, "current_password": SHARED}
                assert (await client.post("/admin/users", json=add, headers={"Origin": ORIGIN})).status_code == 403
                assert (await client.post("/admin/users", json=add | {"current_password": None}, headers=headers)).status_code == 400
                assert (await client.post("/admin/users", json=add | {"current_password": "wrong-password-value"}, headers=headers)).status_code == 400
                clear_throttle(access)
                assert access.mode == "password"
                for bad in ({"login": "ab"}, {"login": "has space"}, {"login": "ken/../x"}, {"login": "-ken"},
                            {"password": "short-secret"}):
                    assert (await client.post("/admin/users", json=add | bad, headers=headers)).status_code == 422
                assert (await client.post("/admin/users", json=add, headers=headers)).status_code == 200
                assert access.mode == "users"
                # The registering session continues as that account; other sessions ended.
                listing = (await client.get("/admin/sessions", headers=headers)).json()
                assert listing["mode"] == "users" and listing["current_user"] == "Ken.Admin"
                assert [row["user"] for row in listing["sessions"]] == ["Ken.Admin"]
                assert (await other.get("/admin/state")).status_code == 401
            # The shared password no longer signs anyone in, with or without an ID.
            async with new_client() as fresh:
                assert (await fresh.get("/admin/session")).json()["mode"] == "users"
                assert (await sign_in(fresh, SHARED))[0].status_code == 401
                clear_throttle(access)
                assert (await sign_in(fresh, SHARED, "Ken.Admin"))[0].status_code == 401
                clear_throttle(access)
                assert (await sign_in(fresh, KEN, "nobody"))[0].status_code == 401
                clear_throttle(access)
                assert (await sign_in(fresh, KEN))[0].status_code == 401
                clear_throttle(access)
                reply, _ = await sign_in(fresh, KEN, "ken.admin")  # IDs are not case sensitive
                assert reply.status_code == 200
            # Unknown ID and wrong password look the same.
            async with new_client() as fresh:
                unknown, known = await sign_in(fresh, KEN, "nobody"), None
                clear_throttle(access)
                known = await sign_in(fresh, "wrong-password-value", "Ken.Admin")
                assert unknown[0].status_code == known[0].status_code == 401
                assert unknown[0].json() == known[0].json()
            assert [row[0] for row in audit_rows(engine)].count("user_add") == 1
        run(check)


def test_accounts_are_hashed_persisted_and_never_exposed(tmp_path, monkeypatch):
    with environment(tmp_path, monkeypatch) as (engine, access):
        async def check(client, _):
            _, headers = await sign_in(client)
            await client.post("/admin/users", json={"login": "ken", "password": KEN, "current_password": SHARED}, headers=headers)
            assert (await client.post("/admin/users", json={"login": "hana", "password": HANA, "current_password": KEN}, headers=headers)).status_code == 200
            assert (await client.post("/admin/users", json={"login": "HANA", "password": HANA, "current_password": KEN}, headers=headers)).status_code == 409
            clear_throttle(access)
            body = (await client.get("/admin/sessions", headers=headers)).text
            for secret in (KEN, HANA, SHARED, "arms-scrypt", "password\""):
                assert secret not in body
            stored = (tmp_path / AUTH_FILE).read_text()
            for secret in (KEN, HANA, SHARED):
                assert secret not in stored
            saved = json.loads(stored)
            assert all(user["password"].startswith("arms-scrypt-v1$") for user in saved["users"])
            assert saved["users"][0]["password"] != saved["users"][1]["password"]
            assert stat.S_IMODE((tmp_path / AUTH_FILE).stat().st_mode) == 0o600
            assert not list(tmp_path.glob(".arms-auth-*"))
            assert password_matches(KEN, saved["users"][0]["password"]) and not password_matches(HANA, saved["users"][0]["password"])
            # Neither passwords nor hashes reach the operation log.
            logged = json.dumps(audit_rows(engine))
            for secret in (KEN, HANA, SHARED, "arms-scrypt"):
                assert secret not in logged
            # A restart reads the same accounts.
            restarted = Access(ORIGIN, SHARED, auth_path=tmp_path / AUTH_FILE)
            assert restarted.mode == "users" and [user["login"] for user in restarted.users] == ["ken", "hana"]
            bind(monkeypatch, engine, restarted)
            assert (await sign_in(client, KEN, "ken"))[0].status_code == 200
        run(check)


def test_password_changes_and_account_removal_end_sessions(tmp_path, monkeypatch):
    with environment(tmp_path, monkeypatch) as (engine, access):
        async def check(client, new_client):
            _, ken = await sign_in(client)
            await client.post("/admin/users", json={"login": "ken", "password": KEN, "current_password": SHARED}, headers=ken)
            await client.post("/admin/users", json={"login": "hana", "password": HANA, "current_password": KEN}, headers=ken)
            async with new_client() as hana_client, new_client() as ken_phone:
                _, hana = await sign_in(hana_client, HANA, "hana")
                _, phone = await sign_in(ken_phone, KEN, "ken")
                # Own password: current password required, new one differs, other sessions of the account end.
                change = {"current_password": KEN, "new_password": KEN2}
                assert (await client.post("/admin/password", json=change, headers={"Origin": ORIGIN})).status_code == 403
                assert (await client.post("/admin/password", json=change | {"current_password": "wrong-password-value"}, headers=ken)).status_code == 400
                assert (await client.post("/admin/password", json=change, headers=ken)).status_code == 429
                clear_throttle(access)
                assert (await client.post("/admin/password", json=change | {"new_password": KEN}, headers=ken)).status_code == 400
                assert (await client.post("/admin/password", json=change | {"new_password": "short-secret"}, headers=ken)).status_code == 422
                assert (await client.post("/admin/password", json=change, headers=ken)).status_code == 200
                assert (await client.get("/admin/state")).status_code == 200
                assert (await ken_phone.get("/admin/state")).status_code == 401
                assert (await hana_client.get("/admin/state")).status_code == 200
                async with new_client() as fresh:
                    assert (await sign_in(fresh, KEN, "ken"))[0].status_code == 401
                    clear_throttle(access)
                    assert (await sign_in(fresh, KEN2, "ken"))[0].status_code == 200
                # Another account's password: the acting administrator confirms with their own password.
                reset = {"login": "hana", "new_password": "fictional-hana-reset-pw", "current_password": HANA}
                assert (await client.post("/admin/users/password", json=reset, headers=ken)).status_code == 400
                clear_throttle(access)
                assert (await client.post("/admin/users/password", json=reset | {"current_password": KEN2}, headers=ken)).status_code == 200
                assert (await hana_client.get("/admin/state")).status_code == 401
                assert (await client.post("/admin/users/password", json=reset | {"login": "nobody", "current_password": KEN2}, headers=ken)).status_code == 404
                # Removal: not yourself, and the removed account's sessions end.
                _, hana = await sign_in(hana_client, "fictional-hana-reset-pw", "hana")
                assert (await client.post("/admin/users/delete", json={"login": "ken", "current_password": KEN2}, headers=ken)).status_code == 409
                assert (await client.post("/admin/users/delete", json={"login": "hana", "current_password": "wrong-password-value"}, headers=ken)).status_code == 400
                clear_throttle(access)
                assert (await client.post("/admin/users/delete", json={"login": "hana", "current_password": KEN2}, headers=ken)).status_code == 200
                assert (await hana_client.get("/admin/state")).status_code == 401
                assert (await sign_in(hana_client, "fictional-hana-reset-pw", "hana"))[0].status_code == 401
                assert [user["login"] for user in access.users] == ["ken"]
                clear_throttle(access)
                assert (await client.post("/admin/users/delete", json={"login": "hana", "current_password": KEN2}, headers=ken)).status_code == 404
            actions = [row[0] for row in audit_rows(engine)]
            assert actions.count("user_password") == 2 and actions.count("user_delete") == 1
        run(check)


def test_account_write_failure_keeps_previous_state(tmp_path, monkeypatch):
    with environment(tmp_path, monkeypatch) as (_, access):
        async def check(client, _):
            _, headers = await sign_in(client)
            add = {"login": "ken", "password": KEN, "current_password": SHARED}
            with patch("arms.admin_auth.os.replace", side_effect=OSError("read-only")):
                failed = await client.post("/admin/users", json=add, headers=headers)
            assert failed.status_code == 503 and KEN not in failed.text and SHARED not in failed.text
            assert access.mode == "password" and not (tmp_path / AUTH_FILE).exists()
            assert not list(tmp_path.glob(".arms-auth-*"))
            assert (await client.get("/admin/state")).status_code == 200  # still signed in with the shared password
            assert (await client.post("/admin/users", json=add, headers=headers)).status_code == 200
            with patch("arms.admin_auth.os.replace", side_effect=OSError("read-only")):
                assert (await client.post("/admin/login-enabled", json={"enabled": False, "current_password": KEN}, headers=headers)).status_code == 503
            assert access.login_enabled
        run(check)


def test_accounts_work_with_login_switched_off(tmp_path, monkeypatch):
    with environment(tmp_path, monkeypatch) as (engine, access):
        async def check(client, new_client):
            _, headers = await sign_in(client)
            await client.post("/admin/users", json={"login": "ken", "password": KEN, "current_password": SHARED}, headers=headers)
            off = await client.post("/admin/login-enabled", json={"enabled": False, "current_password": KEN}, headers=headers)
            assert off.status_code == 200 and access.mode == "open" and len(access.users) == 1
            info = (await client.get("/admin/session")).json()
            open_headers = {"Origin": ORIGIN, "X-ARMs-CSRF": info["csrf"]}
            listing = (await client.get("/admin/sessions")).json()
            assert listing["mode"] == "open" and listing["current_user"] is None and listing["users"][0]["login"] == "ken"
            assert not listing["password_change_available"] and listing["sessions"] == []
            # With nobody to confirm, account management needs no password, but CSRF and Origin still apply.
            add = {"login": "hana", "password": HANA}
            assert (await client.post("/admin/users", json=add, headers={"Origin": ORIGIN})).status_code == 403
            assert (await client.post("/admin/users", json=add, headers=open_headers | {"Origin": "https://other.test"})).status_code == 403
            assert (await client.post("/admin/users", json=add, headers=open_headers)).status_code == 200
            assert (await client.post("/admin/users/password", json={"login": "hana", "new_password": "fictional-hana-new-pass"}, headers=open_headers)).status_code == 200
            assert (await client.post("/admin/users/delete", json={"login": "hana"}, headers=open_headers)).status_code == 200
            # Turning the login on again asks for an account's ID and password.
            assert (await client.post("/admin/login-enabled", json={"enabled": True}, headers=open_headers)).json()["mode"] == "users"
            assert (await client.get("/admin/state")).status_code == 401
            assert (await sign_in(client, SHARED))[0].status_code == 401
            clear_throttle(access)
            assert (await sign_in(client, KEN, "ken"))[0].status_code == 200
            # Removing every account while open returns to the shared password: nobody is locked out.
            _, ken = await sign_in(client, KEN, "ken")
            await client.post("/admin/login-enabled", json={"enabled": False, "current_password": KEN}, headers=ken)
            open_headers = {"Origin": ORIGIN, "X-ARMs-CSRF": (await client.get("/admin/session")).json()["csrf"]}
            assert (await client.post("/admin/users/delete", json={"login": "ken"}, headers=open_headers)).status_code == 200
            await client.post("/admin/login-enabled", json={"enabled": True}, headers=open_headers)
            assert access.mode == "password" and (await sign_in(client, SHARED))[0].status_code == 200
        run(check)


def test_first_account_in_open_mode_then_login_on(tmp_path, monkeypatch):
    with environment(tmp_path, monkeypatch) as (_, access):
        async def check(client, _):
            _, headers = await sign_in(client)
            await client.post("/admin/login-enabled", json={"enabled": False, "current_password": SHARED}, headers=headers)
            open_headers = {"Origin": ORIGIN, "X-ARMs-CSRF": (await client.get("/admin/session")).json()["csrf"]}
            assert (await client.post("/admin/users", json={"login": "ken", "password": KEN}, headers=open_headers)).status_code == 200
            assert access.mode == "open"
            await client.post("/admin/login-enabled", json={"enabled": True}, headers=open_headers)
            assert access.mode == "users" and (await sign_in(client, SHARED))[0].status_code == 401
        run(check)


def test_user_limit(tmp_path, monkeypatch):
    with environment(tmp_path, monkeypatch) as (_, access):
        async def check(client, _):
            _, headers = await sign_in(client)
            await client.post("/admin/login-enabled", json={"enabled": False, "current_password": SHARED}, headers=headers)
            open_headers = {"Origin": ORIGIN, "X-ARMs-CSRF": (await client.get("/admin/session")).json()["csrf"]}
            from arms.admin_auth import MAX_USERS
            with patch("arms.admin_api.password_hash", return_value="arms-scrypt-v1$00$00"):
                for index in range(MAX_USERS):
                    assert (await client.post("/admin/users", json={"login": f"user{index:02}", "password": HANA}, headers=open_headers)).status_code == 200
                assert (await client.post("/admin/users", json={"login": "one-more", "password": HANA}, headers=open_headers)).status_code == 409
        run(check)


def test_lifespan_keeps_accounts_in_the_data_directory(tmp_path, monkeypatch):
    from arms.admin_api import engine_lifespan
    monkeypatch.setenv("ARMS_DATA", str(tmp_path))
    monkeypatch.setenv("ARMS_ADMIN_PASSWORD", SHARED)
    monkeypatch.setenv("ARMS_ADMIN_ORIGIN", ORIGIN)
    monkeypatch.setattr(Engine, "tick", lambda self: None)  # no periodic scan

    async def check():
        async with engine_lifespan(app):
            _, access = app.state.management
            assert access.store.path == tmp_path / AUTH_FILE and access.mode == "password"
    asyncio.run(check())
    assert app.state.management is None
