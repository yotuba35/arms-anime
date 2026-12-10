"""GET-only clients for the production sources."""
import json
import sqlite3
import time
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

import httpx
from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

JST = ZoneInfo("Asia/Tokyo")
MAX_END = 253402300799999
SYOB = "https://cal.syoboi.jp/db.php"


def jst(ms):
    return datetime.fromtimestamp(ms / 1000, JST)


class SourceError(RuntimeError):
    def __init__(self, message, *, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after


def retry_delay(value):
    if not value:
        return None
    try:
        return max(0, int(value)) if value.isdigit() else max(0, parsedate_to_datetime(value).timestamp() - time.time())
    except (ValueError, TypeError, OverflowError):
        return None


def get(client, url, **params):
    try:
        response = client.get(url, params=params, follow_redirects=False)
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise SourceError(f"HTTP {exc.response.status_code}",
                          retry_after=retry_delay(exc.response.headers.get("Retry-After"))) from None
    except httpx.RequestError as exc:
        raise SourceError(type(exc).__name__) from None
    return response


class Epg:
    def __init__(self, client, url, retries=0):
        self.client = client
        self.url = url.rstrip("/") + "/api/"
        self.retries = retries

    def read(self, path, **params):
        for attempt in range(self.retries + 1):
            try:
                return get(self.client, self.url + path, **params).json()
            except ValueError:
                raise SourceError(f"{path}: invalid JSON") from None
            except SourceError as exc:
                message = str(exc)
                retryable = (message.endswith(("Error", "Timeout"))
                             or message in {"HTTP 500", "HTTP 502", "HTTP 503", "HTTP 504"})
                if not retryable or attempt == self.retries:
                    raise SourceError(f"{path}: {exc}") from None
                time.sleep(2 ** attempt)

    def pages(self, path, key, **params):
        rows = {}
        offset = 0
        while True:
            page = self.read(path, limit=100, offset=offset, isHalfWidth="false", **params)
            batch = page[key]
            for row in batch:
                if row["id"] in rows:
                    raise SourceError(f"{path}: inventory changed during pagination")
                rows[row["id"]] = row
            offset += len(batch)
            if offset >= page["total"]:
                return list(rows.values())
            if not batch:
                raise SourceError(f"{path}: incomplete pagination")

    def schedules(self):
        return self.read(
            "schedules", startAt=0, endAt=MAX_END, GR="true", BS="true", CS="true",
            SKY="false", isHalfWidth="false",
        )


class Calendar:
    """Reuse validated responses and keep degraded windows visible in the report."""

    def __init__(self, client, db: sqlite3.Connection):
        self.client = client
        self.db = db
        self.sources = {"network": 0, "cache": 0, "stale": 0, "errors": []}
        self.suspended = False

    def lookup(self, command, node, ttl, **params):
        key = json.dumps([command, params], sort_keys=True)
        now = time.time()
        entry = self.db.execute("SELECT fetched, items FROM calendar_cache WHERE key=?", (key,)).fetchone()
        if entry and now - entry[0] < ttl:
            self.sources["cache"] += 1
            return json.loads(entry[1])
        cooldown = self.db.execute("SELECT attempted FROM calendar_access WHERE id=2").fetchone()
        if self.suspended or cooldown and cooldown[0] > now:
            return self.fallback(entry, now, ttl)
        # Keep the interval across processes and failed requests as well.
        last = self.db.execute("SELECT attempted FROM calendar_access WHERE id=1").fetchone()
        if last:
            time.sleep(max(0, 1.2 - (now - last[0])))
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO calendar_access VALUES (1, ?)", (time.time(),))
        try:
            xml = get(self.client, SYOB, Command=command, **params)
            root = ElementTree.fromstring(xml.content)
            code = root.findtext("Result/Code")
            if root.tag != f"{command}Response" or code not in (None, "200", "404"):
                raise SourceError("unexpected XML response")
            if code != "404" and root.find(f".//{node}s") is None:
                raise SourceError("missing XML item list")
            items = [{child.tag: child.text or "" for child in item} for item in root.iter(node)]
        except (SourceError, ElementTree.ParseError, DefusedXmlException) as exc:
            with self.db:
                self.db.execute("INSERT OR REPLACE INTO calendar_access VALUES (1,?)", (time.time(),))
            self.sources["errors"].append({"command": command, "message": str(exc), "request": params.get("Range")})
            if str(exc) in ("HTTP 429", "HTTP 403"):
                wait = getattr(exc, "retry_after", None)
                with self.db:
                    self.db.execute("INSERT OR REPLACE INTO calendar_access VALUES (2,?)",
                                    (time.time() + max(60, wait or 0),))
            if str(exc) in ("HTTP 429", "HTTP 403") or len(self.sources["errors"]) >= 3:
                self.suspended = True
            return self.fallback(entry, now, ttl)
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO calendar_access VALUES (1,?)", (time.time(),))
            self.db.execute("INSERT OR REPLACE INTO calendar_cache VALUES (?, ?, ?)",
                            (key, time.time(), json.dumps(items, ensure_ascii=False)))
        self.sources["network"] += 1
        return items

    def fallback(self, entry, now, ttl):
        if entry and now - entry[0] < max(ttl * 2, 48 * 3600):
            self.sources["stale"] += 1
            return json.loads(entry[1])
        return []

    def broadcasts(self, start, end):
        rows = self.lookup(
            "ProgLookup", "ProgItem", 21600, JOIN="SubTitles",
            Range=f"{start:%Y%m%d_%H%M%S}-{end:%Y%m%d_%H%M%S}",
            Fields="PID,TID,ChID,StTime,EdTime,Count,SubTitle,STSubTitle,Deleted",
        )
        if len(rows) < 5000:
            return rows
        if end - start <= timedelta(hours=1):
            self.sources["errors"].append({"command": "ProgLookup", "message": "5000 item limit",
                                           "request": start.isoformat()})
            return []
        middle = start + (end - start) / 2
        return self.broadcasts(start, middle) + self.broadcasts(middle, end)

    def collect(self, start_ms, end_ms):
        channels = self.lookup("ChLookup", "ChItem", 86400, Fields="ChID,ChName,ChiEPGName")
        start = jst(start_ms).replace(hour=0, minute=0, second=0, microsecond=0)
        end = jst(end_ms).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        broadcasts = {}
        while start < end:
            stop = min(start + timedelta(days=2), end)
            for row in self.broadcasts(start, stop):
                if row.get("Deleted") == "0" and row.get("TID", "").isdigit():
                    broadcasts[row["PID"]] = row
            start = stop
        ids = sorted({row["TID"] for row in broadcasts.values()} - {"0"}, key=int)
        titles = {}
        for index in range(0, len(ids), 100):
            for row in self.lookup("TitleLookup", "TitleItem", 86400,
                                   TID=",".join(ids[index:index + 100]), Fields="TID,Title,ShortTitle,Cat,FirstYear,FirstMonth"):
                titles[row["TID"]] = row
        return channels, list(broadcasts.values()), titles
