"""Local read-only access to the latest completed ARMs scan."""
import sqlite3
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import VERSION, setting
from .service import data_dir
from .store import latest, latest_channels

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
def home():
    return FileResponse(WEB / "index.html", headers=UI_HEADERS)


@app.get("/ui/api/{view}", include_in_schema=False)
def ui_data(view: str):
    if view not in VIEWS:
        raise HTTPException(404, "画面が見つかりません")
    try:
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
