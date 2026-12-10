"""Local read-only access to the latest completed ARMs scan."""
import sqlite3
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .admin_api import router as admin_router
from .admin_engine import config_view
from .sources import JST
from .discord_api import router as discord_router
from .config import OVERRIDES, VERSION, setting
from .service import data_dir
from .store import connect, latest, latest_channels
from .policy import load

from .webdata import VIEWS, report_context

WEB = Path(__file__).with_name("web")
UI_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
    "X-Content-Type-Options": "nosniff",
}
app = FastAPI(title="ARMs — Anime Recording & Media System", version=VERSION)
app.mount("/ui/assets", StaticFiles(directory=WEB), name="arm-ui-assets")


@app.get("/health")
def health():
    return {"status": "ok", "mode": "dry_run"}


@app.get("/health/recorder", include_in_schema=False)
def recorder_health(request: Request):
    management = getattr(request.app.state, "management", None)
    if not management:
        raise HTTPException(404)
    engine, _ = management
    try:
        with connect(engine.path, readonly=True) as db:
            _, policy = load(db)
            report = db.execute("SELECT created FROM dry_runs ORDER BY id DESC LIMIT 1").fetchone()
        interval = int(config_view(policy)["SCAN_INTERVAL"])
        age = (datetime.now(JST) - datetime.fromisoformat(report[0])).total_seconds() if report else None
        fresh = age is not None and 0 <= age <= interval * 2 + 120
    except (OSError, sqlite3.Error, ValueError, TypeError):
        fresh = False
    return JSONResponse({"status": "ok" if fresh else "stale"}, status_code=200 if fresh else 503,
                        headers={"Cache-Control": "no-store"})


@app.get("/dry-run")
def dry_run(details: bool = False):
    try:
        report = latest(data_dir() / "arm.sqlite", details)
    except sqlite3.OperationalError:
        raise HTTPException(status_code=503, detail="ARMs snapshot unavailable") from None
    if report is None:
        raise HTTPException(status_code=404, detail="No completed ARMs scan")
    return report


@app.get("/channels")
def channels():
    try:
        return latest_channels(data_dir() / "arm.sqlite")
    except sqlite3.OperationalError:
        raise HTTPException(status_code=503, detail="ARMs channel snapshot unavailable") from None


@app.get("/", include_in_schema=False)
def home(request: Request):
    if getattr(request.app.state, "management", None):
        return management_page(request)
    return overview()


@app.get("/overview", include_in_schema=False)
def overview():
    return FileResponse(WEB / "index.html", headers=UI_HEADERS)


@app.get("/ui/api/{view}", include_in_schema=False)
def ui_data(view: str, request: Request):
    if view not in VIEWS:
        raise HTTPException(404, "画面が見つかりません")
    try:
        management = getattr(request.app.state, "management", None)
        if management:
            with connect(data_dir() / "arm.sqlite", readonly=True) as db:
                _, policy = load(db)
            overrides = OVERRIDES.set(policy["settings"])
            try:
                payload = report_context(data_dir(), view)
                if payload and view in {"dashboard", "system"}:
                    payload["mode"] = setting("MODE", "dry-run").replace("-", "_")
                    if view == "system":
                        payload["settings"]["auto"] = (payload["mode"] == "auto"
                                                       and setting("ENABLE_AUTO") == "1" and not payload["stopped"])
            finally:
                OVERRIDES.reset(overrides)
        else:
            payload = report_context(data_dir(), view)
    except sqlite3.OperationalError:
        raise HTTPException(503, "ARMs のデータを読み取れません") from None
    if payload is None:
        raise HTTPException(404, "同期結果がありません")
    return JSONResponse(payload | {"demo": setting("DEMO") == "1"}, headers=UI_HEADERS)


@app.get("/ui/trial-report", include_in_schema=False)
def trial_report():
    path = data_dir() / "PHASE-2-TRIAL.md"
    if not path.is_file():
        raise HTTPException(404, "試験の最終レポートは準備中です")
    return FileResponse(path, media_type="text/plain; charset=utf-8", headers=UI_HEADERS)


@app.get("/manage", include_in_schema=False)
def management_page(request: Request):
    if not getattr(request.app.state, "management", None):
        raise HTTPException(404)
    return FileResponse(WEB / "manage.html", headers=UI_HEADERS)


app.include_router(admin_router)
app.include_router(discord_router)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    details = [{"loc": problem["loc"], "type": problem["type"]} for problem in exc.errors()]
    return JSONResponse({"detail": details}, status_code=422, headers={"Cache-Control": "no-store"})
