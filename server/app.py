"""Approach debrief server.

    uvicorn server.app:app --port 8000          (or: docker compose up -d)

- GET /                     the web page
- GET /api/debrief/{tail}   score any tail on demand (cached DEBRIEF_CACHE_HOURS)
- GET /data/...             precomputed results for the tracked tails and the fleet benchmark
- GET /api/health           status, including the last refresh

A background thread rescores the tails in DEBRIEF_TAILS (or tails.txt) every
DEBRIEF_REFRESH_HOURS, and rebuilds the fleet benchmark every DEBRIEF_FLEET_DAYS.

Public site mode (Railway `web` service): SML_LOOKUP=0 turns off the tail lookup,
the refresh thread and the tracked-tail list in /api/health, so nothing identifying
or billable is reachable. When a Railway Bucket is configured (debrief/bucket.py),
a sync thread copies the published files from SML_PUBLIC_PREFIX into DEBRIEF_OUT
every SML_SYNC_MINUTES, and only when the publish.json marker changes.
"""

import json
import logging
import os
import shutil
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from debrief import bucket, nnumber
from debrief import fleet as fleet_mod
from debrief.__main__ import main as score_tails
from debrief.pipeline import run

ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = os.environ.get("DEBRIEF_CACHE", str(ROOT / ".cache"))
OUT_DIR = Path(os.environ.get("DEBRIEF_OUT", str(ROOT / "site" / "data")))
RESULTS = Path(CACHE_DIR) / "results"
DAYS = int(os.environ.get("DEBRIEF_DAYS", "365"))
CACHE_HOURS = float(os.environ.get("DEBRIEF_CACHE_HOURS", "6"))
SOURCE = os.environ.get("DEBRIEF_SOURCE", "adsbx")
REFRESH_HOURS = float(os.environ.get("DEBRIEF_REFRESH_HOURS", "24"))
FLEET_TYPES = [t for t in os.environ.get("DEBRIEF_FLEET", "SF50").replace(",", " ").split() if t]
FLEET_SAMPLE = int(os.environ.get("DEBRIEF_FLEET_SAMPLE", "40"))
FLEET_DAYS = float(os.environ.get("DEBRIEF_FLEET_DAYS", "7"))
LOOKUP = os.environ.get("SML_LOOKUP", "1") != "0"
PUBLIC_PREFIX = os.environ.get("SML_PUBLIC_PREFIX", "public/")
SYNC_MINUTES = float(os.environ.get("SML_SYNC_MINUTES", "10"))
MARKER = "publish.json"

log = logging.getLogger("debrief")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
app = FastAPI(title="Approach debrief")
_locks: dict[str, threading.Lock] = {}
_guard = threading.Lock()
_status = {"last_refresh": None, "last_fleet": None, "refreshing": False, "last_sync": None, "published": None}


def tracked_tails():
    env = os.environ.get("DEBRIEF_TAILS")
    if env:
        return [t for t in env.replace(",", " ").split() if t]
    path = Path(os.environ.get("DEBRIEF_TAILS_FILE", str(ROOT / "tails.txt")))
    if not path.exists():
        return []
    return [l.split("#")[0].strip() for l in path.read_text().splitlines() if l.split("#")[0].strip()]


def _lock(key):
    with _guard:
        return _locks.setdefault(key, threading.Lock())


@app.get("/api/debrief/{tail}")
def debrief(tail: str, refresh: bool = False):
    if not LOOKUP:
        raise HTTPException(404, "Not found")
    try:
        hex_ = nnumber.resolve(tail)
    except ValueError:
        raise HTTPException(400, f"{tail} is not a US N-number or ICAO hex code")
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"{hex_}.json"
    with _lock(hex_):  # one computation per aircraft at a time
        if not refresh and path.exists() and time.time() - path.stat().st_mtime < CACHE_HOURS * 3600:
            return JSONResponse(json.loads(path.read_text()))
        res = run(tail, days=DAYS, cache_dir=CACHE_DIR, source=SOURCE, log=lambda *a: None)
        path.write_text(json.dumps(res, separators=(",", ":")))
        return JSONResponse(res)


@app.get("/api/health")
def health():
    if not LOOKUP:  # public mode: never list tails
        return {"ok": True, "last_sync": _status["last_sync"], "published": _status["published"]}
    return {"ok": True, "tracked": tracked_tails(), **_status}


def _refresh_loop():
    time.sleep(5)
    while True:
        tails = tracked_tails()
        _status["refreshing"] = True
        try:
            if tails:
                log.info("refreshing %s", ", ".join(tails))
                score_tails(tails + ["--days", str(DAYS), "--out", str(OUT_DIR), "--cache", CACHE_DIR, "--source", SOURCE])
                _status["last_refresh"] = int(time.time())
            for t in FLEET_TYPES:
                f = OUT_DIR / "fleet" / f"{t.upper()}.json"
                if not f.exists() or time.time() - f.stat().st_mtime > FLEET_DAYS * 86400:
                    log.info("building %s fleet benchmark", t)
                    fleet_mod.main([t, "--sample", str(FLEET_SAMPLE), "--days", "45", "--cache", CACHE_DIR,
                                    "--out", str(OUT_DIR / "fleet"), "--exclude", *tails])
                    _status["last_fleet"] = int(time.time())
        except Exception:
            log.exception("refresh failed")
        finally:
            _status["refreshing"] = False
        time.sleep(REFRESH_HOURS * 3600)


def _rename(src, dst, tries=10):
    """Path.rename, retried briefly: on Windows a folder just written can be held open for a
    moment (indexer, antivirus) and the rename fails with access denied."""
    for i in range(tries):
        try:
            return src.rename(dst)
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.1)


def sync_public(s3, bucket_name, out_dir, prefix, last_marker):
    """Replace out_dir with the published prefix when its marker changed. Returns the marker seen.

    Downloads into a sibling folder first and swaps it in, so a reader never sees a mix of
    two publishes. With no marker (nothing published yet) out_dir is left alone.
    """
    marker = bucket.read_text(s3, bucket_name, prefix + MARKER)
    if marker is None or marker == last_marker:
        return marker if marker is not None else last_marker
    out_dir = Path(out_dir)
    new, old = out_dir.with_name(out_dir.name + ".new"), out_dir.with_name(out_dir.name + ".old")
    shutil.rmtree(new, ignore_errors=True)
    shutil.rmtree(old, ignore_errors=True)
    n = bucket.pull(s3, bucket_name, prefix, str(new))
    if out_dir.exists():
        _rename(out_dir, old)
    _rename(new, out_dir)
    shutil.rmtree(old, ignore_errors=True)
    log.info("synced %d published files from %s", n, prefix)
    return marker


def _sync_loop():
    s3, name = bucket.client()
    last = None
    while True:
        try:
            last = sync_public(s3, name, OUT_DIR, PUBLIC_PREFIX, last)
            _status["last_sync"] = int(time.time())
            if last:
                try:
                    _status["published"] = json.loads(last).get("at")
                except ValueError:
                    pass
        except Exception:
            log.exception("sync failed")
        time.sleep(SYNC_MINUTES * 60)


@app.on_event("startup")
def _start():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if LOOKUP and REFRESH_HOURS > 0:
        threading.Thread(target=_refresh_loop, daemon=True, name="refresh").start()
    if bucket.configured():
        threading.Thread(target=_sync_loop, daemon=True, name="sync").start()


# Precomputed results first, then the page itself, so /api and /data win over the static site.
OUT_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/data", StaticFiles(directory=OUT_DIR), name="data")
app.mount("/", StaticFiles(directory=ROOT / "site", html=True), name="site")
