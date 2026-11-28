import asyncio
from datetime import datetime

import httpx

from arms.api import app
from arms.sources import JST
from arms.store import connect, publish
from arms.webdata import epg_link, library, url_base


def test_seasons_status_and_unknown_total():
    def row(season, episode, decision):
        return {"work_id": "syoboi:6", "classification": "anime", "decision": decision,
                "identity": {"title": "宇宙旅", "tid": "6", "season": season, "episode": episode,
                             "episodes": [episode], "variant": "standard", "year": "2026"}}

    result = library([row("1", "1", "recorded"), row("2", "1", "candidate"),
                      row("2", "2", "reserved")], [], [], 2026)[0]
    assert result["total"] is None
    assert (result["collected"], result["scheduled"], result["missing"], result["observed"]) == (1, 1, 1, 3)
    assert [season["season"] for season in result["seasons"]] == ["1", "2"]


def test_epg_links_omit_credentials():
    assert url_base("http://user:password@localhost:8888/?x=y") == "http://localhost:8888"
    assert url_base("javascript:alert(1)") == ""
    assert epg_link("http://localhost:8888", 42).endswith("/api/schedules/detail/42?isHalfWidth=false")
    assert epg_link("http://localhost:8888", recorded_id=2).endswith("/#/recorded/detail/2")


def test_all_web_routes_are_read_only(tmp_path, monkeypatch):
    monkeypatch.setenv("ARMS_DATA", str(tmp_path))
    monkeypatch.setattr("arms.webdata.connections", lambda *args: {})
    database = tmp_path / "arm.sqlite"
    snapshot = {"phase": "2", "mode": "trial", "generated_at": datetime.now(JST).isoformat(),
                "works": 1, "unresolved": 0, "duplicate_avoidance": 0}
    with connect(database) as db:
        publish(db, snapshot, [], [], [])
    original = database.read_bytes()

    async def example():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(base_url="http://test", transport=transport) as client:
            home = await client.get("/")
            assert home.status_code == 200 and 'lang="ja"' in home.text
            assert "frame-ancestors 'none'" in home.headers["content-security-policy"]
            assert (await client.get("/ui/assets/app.js")).status_code == 200
            assert (await client.get("/health")).json()["mode"] == "dry_run"
            for view in ("dashboard", "library", "recordings", "review", "trial", "system"):
                assert (await client.get("/ui/api/" + view)).status_code == 200
                assert (await client.post("/ui/api/" + view)).status_code == 405
                assert (await client.delete("/ui/api/" + view)).status_code == 405
            assert (await client.get("/ui/api/missing")).status_code == 404
            assert (await client.get("/ui/trial-report")).status_code == 404
            (tmp_path / "PHASE-2-TRIAL.md").write_text("# Trial 結果")
            assert (await client.get("/ui/trial-report")).text == "# Trial 結果"

    asyncio.run(example())
    assert database.read_bytes() == original
