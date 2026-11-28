import asyncio
import hashlib
import json
import sqlite3
from datetime import datetime

import httpx

from arms.__main__ import main
from arms.api import app
from arms.booking import BookingAPI
from arms.config import VERSION, setting
from arms.demo import seed
from arms.operation import Runtime, get_approval
from arms.sources import Epg, JST
from arms.store import connect, latest, publish


def test_demo_has_six_views_without_network(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("the fictional demo tried a real API")

    monkeypatch.setenv("ARMS_DATA", str(tmp_path))
    monkeypatch.setenv("ARMS_DEMO", "1")
    monkeypatch.setattr("arms.webdata.connections", forbidden)
    seed(tmp_path)

    async def check():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://demo.test") as client:
            for view in ("dashboard", "library", "recordings", "review", "system", "trial"):
                payload = (await client.get(f"/ui/api/{view}")).json()
                assert payload["demo"] is True
            assert "月灯り郵便航路" in (await client.get("/ui/api/library")).text
            assert (await client.get("/ui/api/trial")).json()["episodes"][0]["attempt"]["reserve_id"] == 701
            assert "架空" in (await client.get("/")).text
            for name in ("favicon", "logo-light", "logo-dark"):
                assert (await client.get(f"/ui/assets/{name}.svg")).status_code == 200
            assert (await client.get("/openapi.json")).json()["info"]["version"] == VERSION

    asyncio.run(check())


def test_migrate_copies_history_but_does_not_adopt_booking_authorization(tmp_path, monkeypatch):
    original = tmp_path / "legacy.sqlite"
    with connect(original) as db:
        publish(db, {"generated_at": datetime.now(JST).isoformat(), "mode": "trial"}, [], [], [])
        with db:
            db.execute("INSERT INTO arm_control VALUES (1, ?)", ('{"digest":"fixture"}',))
            db.execute("INSERT INTO arm_attempts VALUES (?, ?, ?)", ("sample", "trial", "{}"))
    original_digest = hashlib.sha256(original.read_bytes()).digest()
    target = tmp_path / "new"
    monkeypatch.setenv("ARMS_DATA", str(target))
    monkeypatch.setattr("sys.argv", ["arms", "migrate-legacy", str(original)])
    assert main() == 0
    assert Runtime(target).stopped
    assert latest(target / "arm.sqlite")["mode"] == "trial"
    with connect(target / "arm.sqlite", readonly=True) as db:
        assert get_approval(db) is None
        assert db.execute("SELECT count(*) FROM arm_attempts").fetchone()[0] == 1
    assert main() == 1
    with sqlite3.connect(original) as db:
        assert get_approval(db) == {"digest": "fixture"}
    assert hashlib.sha256(original.read_bytes()).digest() == original_digest


def test_no_encoder_or_nas_is_a_valid_dry_run_configuration(monkeypatch, tmp_path):
    monkeypatch.setenv("ARMS_ENCODE_PROFILE", "")
    monkeypatch.setenv("ARMS_NAS", "")
    monkeypatch.setenv("ARMS_RECORDING_ROOT", "example")
    monkeypatch.setenv("ARM_RECORDING_ROOT", "old")
    assert setting("RECORDING_ROOT") == "example"
    assert Runtime(tmp_path).storage()["reason"] == "storage_not_configured"

    def post(request):
        assert request.method == "POST"
        payload = json.loads(request.content)
        assert payload["saveOption"]["parentDirectoryName"] == "example"
        assert "encodeOption" not in payload
        return httpx.Response(201, json={"reserveId": 123})

    with httpx.Client(transport=httpx.MockTransport(post)) as client:
        assert BookingAPI(Epg(client, "http://example.test")).create({"program_id": 9, "directory": "ARMs/test"}) == 123
