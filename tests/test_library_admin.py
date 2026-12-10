import asyncio
import json
from datetime import datetime, timedelta

import httpx

from arms.admin_api import Access
from arms.admin_engine import Engine
from arms.api import app
from arms.sources import JST
from arms.store import connect


def test_bulk_recording_policy_is_atomic_audited_and_shared_with_discord(tmp_path, monkeypatch):
    engine = Engine(tmp_path)
    engine.initialize()
    origin = "https://manager.test"
    password = "fictional-browser-password"
    monkeypatch.setattr(app.state, "management", (engine, Access(origin, password)), raising=False)
    secret = tmp_path / "secret"
    secret.write_text("fictional-service-secret-for-test-only")
    for name, value in {"API_SECRET_FILE": str(secret), "GUILD": "11", "CHANNEL": "22",
                        "USERS": "33"}.items():
        monkeypatch.setenv("ARMS_DISCORD_" + name, value)
    now = datetime.now(JST)
    start = now + timedelta(days=1)
    with connect(engine.path) as db, db:
        db.executemany("INSERT INTO catalog_works(id,title,policy,scope) VALUES (?,?,?,?)",
                       [("harbor", "星降る港", "favorite", "first"), ("ocean", "海底郵便", None, None)])
        for work in ("harbor", "ocean"):
            data = {"title": work, "start": start.isoformat(), "release_month": now.replace(day=1).isoformat(),
                    "first_detected": now.isoformat(), "source": "epg", "reception": "eligible", "confidence": "high", "season": "1"}
            db.execute("INSERT INTO premieres VALUES (?,?,?)", (work, work, json.dumps(data)))

        reserve = {"token": "fixture-booking", "state": "reserved", "reserve_id": 21,
                   "program_id": 201, "mode": "auto"}
        db.execute("INSERT INTO arm_attempts VALUES (?, 'auto', ?)", (reserve["token"], json.dumps(reserve)))

    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=origin) as client:
            payload = {"operation": "preferences", "revision": 0, "works": ["harbor", "ocean"], "preference": "exclude"}
            headers = {"Origin": origin}
            assert (await client.post("/admin/command", json=payload, headers=headers)).status_code == 401
            login = await client.post("/admin/login", json={"password": password}, headers=headers)
            assert login.is_success
            assert (await client.post("/admin/command", json=payload, headers=headers)).status_code == 403
            headers["X-ARMs-CSRF"] = login.json()["csrf"]
            bad = payload | {"works": ["harbor", "missing"]}
            assert (await client.post("/admin/command", json=bad, headers=headers)).status_code == 422
            before = (await client.get("/admin/state")).json()
            assert before["revision"] == 0
            assert before["catalog"]["works"]["harbor"]["policy"] == "favorite"
            assert (await client.post("/admin/command", json=payload, headers=headers)).json() == {"revision": 1}
            assert (await client.post("/admin/command", json=payload, headers=headers)).status_code == 409
            state = (await client.get("/admin/state")).json()
            assert state["catalog"]["works"]["harbor"]["scope"] == "first"
            audit = next(row for row in state["audit"] if row["action"] == "preferences")
            assert audit["detail"]["works"] == ["harbor", "ocean"]
            discord = await client.post("/internal/discord/query", headers={"Authorization": "Bearer " + secret.read_text()},
                                        json={"guild": "11", "channel": "22", "user": "33", "command": "season"})
            assert discord.is_success
            assert {row["work"]: row["state"] for row in discord.json()["rows"]} == {"harbor": "excluded", "ocean": "excluded"}
            assert [booking["reserve_id"] for booking in state["bookings"]] == [21]
    asyncio.run(check())


def test_recording_history_projects_only_identifiable_episodes_and_omits_paths(tmp_path):
    engine = Engine(tmp_path)
    engine.initialize()
    identified = {"normalized_title": "星降る港", "title": "星降る港", "episode": "1", "season": "2", "confidence": "high", "season": "1"}
    with connect(engine.path) as db, db:
        db.execute("INSERT INTO catalog_works(id,title) VALUES (?,?)", ("epg:星降る港", "星降る港"))
        for number, identity in [(1, identified), (2, identified | {"episode": "2", "bundled": True})]:
            data = {"name": "星降る港", "status": "recorded", "identity": identity, "file_paths": ["/private/data.ts"]}
            db.execute("INSERT INTO recording_history VALUES (?,0,?)", (number, json.dumps(data)))
    projected = engine.snapshot()["library_history"]
    assert projected[0]["episode"] == "1"
    assert projected[1]["episode"] is None
    assert all(row["work"] == "epg:星降る港" and "file_paths" not in row for row in projected)


def test_catalog_recovers_owned_recordings_missing_from_current_epg(tmp_path):
    from arms.admin_engine import Command

    engine = Engine(tmp_path)
    engine.initialize()
    booked = {"title": "星の港", "normalized_title": "星の港", "episode": "3", "season": "1", "confidence": "high"}
    attempt = {"token": "known", "program_id": 100, "recorded_id": 20, "state": "completed", "identity": booked}
    with connect(engine.path) as db, db:
        db.execute("INSERT INTO arm_attempts VALUES (?, 'auto', ?)", (attempt["token"], json.dumps(attempt)))
        for rid, program in [(20, 100), (21, 101)]:
            history = {"id": rid, "programId": program, "name": "番組表の放送枠名", "status": "recorded",
                       "identity": {"normalized_title": "放送枠名", "confidence": "low"}}
            db.execute("INSERT INTO recording_history VALUES (?,0,?)", (rid, json.dumps(history)))
    history, = engine.snapshot()["library_history"]
    assert (history["work"], history["episode"], history["editable"]) == ("epg:星の港", "3", True)
    engine.mutate(Command(revision=0, operation="preference", work=history["work"], preference="favorite"))
    assert engine.snapshot()["catalog"]["works"][history["work"]]["title"] == "星の港"
    assert engine.snapshot()["catalog"]["works"][history["work"]]["policy"] == "favorite"
