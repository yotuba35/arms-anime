import asyncio
from pathlib import Path

import httpx
import pytest

from arms.admin_api import Access, password_matches
from arms.admin_engine import Engine
from arms.api import app

ORIGIN = "https://manager.test"
OLD = "fictional-old-password"
NEW = "fictional-new-password"


def check_flow(root, monkeypatch):
    root = Path(root)
    engine = Engine(root)
    engine.initialize()
    password_file = root / "test-admin-password"
    password_file.write_text(OLD)
    access = Access(ORIGIN, OLD, password_file)
    monkeypatch.setattr(app.state, "management", (engine, access), raising=False)

    async def check():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as first, httpx.AsyncClient(transport=transport, base_url=ORIGIN) as other:
            async def login(client, password):
                return await client.post("/admin/login", json={"password": password}, headers={"Origin": ORIGIN})
            one, two = await login(first, OLD), await login(other, OLD)
            headers = {"Origin": ORIGIN, "X-ARMs-CSRF": one.json()["csrf"]}
            payload = {"current_password": OLD, "new_password": NEW}
            listing = (await first.get("/admin/sessions")).json()
            assert len(listing["sessions"]) == 2
            assert listing["password_change_available"]
            assert "csrf" not in str(listing)
            assert (await first.post("/admin/password", json=payload)).status_code == 403
            assert (await first.post("/admin/password", json=payload, headers=headers | {"Origin": "https://other.test"})).status_code == 403
            assert (await first.post("/admin/password", json=payload, headers=headers | {"X-ARMs-CSRF": "bad"})).status_code == 403
            invalid = await first.post("/admin/password", json=payload | {"new_password": "short-secret"}, headers=headers)
            assert invalid.status_code == 422 and "short-secret" not in invalid.text
            assert (await first.post("/admin/password", json=payload | {"current_password": "wrong"}, headers=headers)).status_code == 400
            assert (await first.post("/admin/password", json=payload, headers=headers)).status_code == 429
            assert (await login(other, OLD)).status_code == 429
            access.next_attempt = 0
            # Failed persistence must preserve both the credential and existing sessions.
            with monkeypatch.context() as patch:
                def fail(*args):
                    raise OSError("private details")
                patch.setattr("arms.admin_api.os.replace", fail)
                failed = await first.post("/admin/password", json=payload, headers=headers)
                assert failed.status_code == 503 and "private details" not in failed.text
            assert password_file.read_text() == OLD and len(access.sessions) == 2
            assert not list(root.glob(".arms-password-*"))
            assert (await first.post("/admin/password", json=payload, headers=headers)).status_code == 200
            stored = password_file.read_text().strip()
            assert stored.startswith("arms-scrypt-v1$") and NEW not in stored
            assert password_file.stat().st_mode & 0o777 == 0o600
            assert (await other.get("/admin/sessions")).status_code == 401
            assert len((await first.get("/admin/sessions")).json()["sessions"]) == 1
            assert (await login(other, OLD)).status_code == 401
            access.next_attempt = 0
            assert (await login(other, NEW)).status_code == 200
            # Revoke another session, then the current session.
            rows = (await first.get("/admin/sessions")).json()["sessions"]
            target = next(row for row in rows if not row["current"])
            assert (await first.post("/admin/sessions/revoke", json={"id": target["id"]}, headers={"Origin": ORIGIN})).status_code == 403
            assert (await first.post("/admin/sessions/revoke", json={"id": target["id"]}, headers=headers)).status_code == 200
            assert (await other.get("/admin/sessions")).status_code == 401
            current = next(row for row in rows if row["current"])
            assert (await first.post("/admin/sessions/revoke", json={"id": current["id"]}, headers=headers)).status_code == 200
            assert (await first.get("/admin/sessions")).status_code == 401
            # Reconstruct Access exactly as a restart reads the credential file.
            restarted = Access(ORIGIN, stored, password_file)
            app.state.management = (engine, restarted)
            assert (await login(other, OLD)).status_code == 401
            restarted.next_attempt = 0
            assert (await login(other, NEW)).status_code == 200
    asyncio.run(check())


def test_password_and_sessions(tmp_path, monkeypatch):
    check_flow(tmp_path, monkeypatch)


def test_environment_password_is_read_only_and_expiry(tmp_path, monkeypatch):
    engine = Engine(tmp_path)
    engine.initialize()
    access = Access(ORIGIN, OLD)
    monkeypatch.setattr(app.state, "management", (engine, access), raising=False)
    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as client:
            signed = await client.post("/admin/login", json={"password": OLD}, headers={"Origin": ORIGIN})
            headers = {"Origin": ORIGIN, "X-ARMs-CSRF": signed.json()["csrf"]}
            assert not (await client.get("/admin/sessions")).json()["password_change_available"]
            assert (await client.post("/admin/password", json={"current_password": OLD, "new_password": NEW}, headers=headers)).status_code == 409
            key = next(iter(access.sessions))
            row = access.sessions[key]
            access.sessions[key] = (0, *row[1:])
            assert (await client.get("/admin/sessions")).status_code == 401
    asyncio.run(check())


def test_salted_hashes():
    from arms.admin_api import password_hash
    first, second = password_hash(NEW), password_hash(NEW)
    assert first != second
    assert password_matches(NEW, first) and not password_matches(OLD, first)
