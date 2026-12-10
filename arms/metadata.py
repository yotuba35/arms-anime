"""An optional Wikidata import for a specific, operator-confirmed audiovisual edition."""
import json
import re
from datetime import datetime, timedelta
from pathlib import Path

import httpx

from .identity import key
from .service import data_dir, scan_lock
from .sources import JST, SourceError, get
from .store import connect

ENDPOINT = "https://www.wikidata.org/w/api.php"
CLAIMS = {"genre": "P136", "age": "P2360", "series": "P179", "franchise": "P8345"}


def statements(item, prop, datatype=None):
    values = []
    for claim in item.get("claims", {}).get(prop, []):
        if claim.get("rank") == "deprecated":
            continue
        dv = claim.get("mainsnak", {}).get("datavalue", {})
        if datatype is None or dv.get("type") == datatype:
            if "value" in dv:
                values.append(dv["value"])
    return values


def wikidata(client, qid, title, year):
    if not re.fullmatch(r"Q[1-9][0-9]{0,11}", qid):
        raise SourceError("Wikidata item ID is invalid")
    body = get(client, ENDPOINT, action="wbgetentities", ids=qid, languages="ja|en", languagefallback="1",
               props="labels|aliases|descriptions|claims|info", format="json").json()
    item = body.get("entities", {}).get(qid, {})
    if not item or "missing" in item:
        raise SourceError("Wikidata item is unavailable")
    labels = [value["value"] for value in item.get("labels", {}).values()]
    aliases = [value["value"] for values in item.get("aliases", {}).values() for value in values]
    names = labels + aliases + [value["text"] for value in statements(item, "P1476", "monolingualtext")]
    years = {int(value["time"][1:5]) for prop in ("P580", "P577") for value in statements(item, prop, "time")
             if value.get("precision", 0) >= 9 and re.match(r"^\+[0-9]{4}-", value.get("time", ""))}
    if key(title) not in {key(value) for value in names} or year not in years:
        raise SourceError("Wikidata title and premiere year do not match the selected edition")
    raw = {kind: sorted({value["id"] for value in statements(item, prop, "wikibase-entityid")
                         if value.get("entity-type") == "item" and "id" in value})
           for kind, prop in CLAIMS.items()}
    # Claims for this item are kept as evidence. A provider label is not an operator-approved age classification.
    return {"id": qid, "title": labels[0] if labels else title, "aliases": aliases,
            "year": year, "summary": (item.get("descriptions", {}).get("ja") or
                                     item.get("descriptions", {}).get("en") or {}).get("value"),
            "source_url": f"https://www.wikidata.org/wiki/{qid}", "revision": item.get("lastrevid"),
            "confidence": "medium", "provider_claims": raw, "facts": []}


def import_metadata(work, qid, year, refresh=False):
    root = data_dir()
    db_path = root / "arm.sqlite"
    with connect(db_path, readonly=True) as db:
        item = db.execute("SELECT title FROM catalog_works WHERE id=?", (work,)).fetchone()
        if not item:
            raise SourceError("Unknown catalog work")
        observed = db.execute("SELECT payload,updated FROM catalog_observations WHERE work_id=? AND source='wikidata'",
                              (work,)).fetchone()
    now = datetime.now(JST)
    if observed and not refresh and now - datetime.fromisoformat(observed[1]) < timedelta(days=7):
        saved = json.loads(observed[0])
        if saved["id"] == qid and saved["year"] == year:
            return saved | {"cached": True}
    with httpx.Client(timeout=10, trust_env=False,
                      headers={"User-Agent": "ARMs/0.3.0 (https://github.com/yotuba35/arms-anime)"}) as client:
        record = wikidata(client, qid, item[0], year)
    with scan_lock(root), connect(Path(db_path)) as db, db:
        current = db.execute("SELECT title FROM catalog_works WHERE id=?", (work,)).fetchone()
        if current != item:
            raise SourceError("Catalog work changed during metadata lookup")
        db.execute("INSERT INTO catalog_observations VALUES (?,'wikidata',?,?) ON CONFLICT(work_id,source) "
                   "DO UPDATE SET payload=excluded.payload,updated=excluded.updated",
                   (work, json.dumps(record, ensure_ascii=False), now.isoformat()))
    return record
