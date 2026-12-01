"""Approach debrief server.

    uvicorn server.app:app --port 8000          (or: docker compose up -d)

- GET /                     the web page
- GET /api/debrief/{tail}   score any tail on demand (cached DEBRIEF_CACHE_HOURS)
- GET /data/...             precomputed results for the tracked tails and the fleet benchmark
- GET /api/health           status, including the last refresh
- POST /api/alerts          sign up for landing alerts (double opt-in, debrief/alerts.py)
- GET /api/alerts/confirm   confirm a signup; GET or POST /api/alerts/unsubscribe removes one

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
import re
import shutil
import html
import threading
import time
from collections import defaultdict, deque
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel
from fastapi.staticfiles import StaticFiles

from debrief import aircraft, alerts, bucket, mail, nnumber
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
SITE_URL = (os.environ.get("SML_SITE_URL") or "https://scoremylanding.up.railway.app/").rstrip("/") + "/"
# Signup limits, per client address and per email address, over the last hour / day.
IP_LIMIT, EMAIL_LIMIT = 5, 3

log = logging.getLogger("debrief")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
app = FastAPI(title="Approach debrief")
_locks: dict[str, threading.Lock] = {}
_guard = threading.Lock()
_status = {"last_refresh": None, "last_fleet": None, "refreshing": False, "last_sync": None, "published": None}


_hits: dict[str, deque] = defaultdict(deque)
_store = {}


def _limited(key, limit, window, now=None):
    """True once key has been seen limit times in the last window seconds (and records this one)."""
    now = time.time() if now is None else now
    q = _hits[key]
    while q and now - q[0] > window:
        q.popleft()
    if len(q) >= limit:
        return True
    q.append(now)
    return False


def _bucket():
    if "s3" not in _store:
        _store["s3"] = bucket.client()
    return _store["s3"]


def _aircraft(ac):
    """The published index entry for a tail or id, if it may have alerts (has a public tail)."""
    if not _catalog:
        write_catalog(OUT_DIR)
    e = _catalog.get((ac or "").strip().upper())
    return e if e and e.get("tail") and not e.get("restricted") else None


class Signup(BaseModel):
    ac: str
    email: str


def _page(title, body, status=200):
    t = html.escape(title)
    return HTMLResponse(f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
                        f'content="width=device-width,initial-scale=1"><title>{t}</title><link rel="stylesheet" '
                        f'href="/style.css"></head><body><div class="wrap"><header><h1><a href="/">Score my landing</a></h1>'
                        f'</header><section class="sec first"><h2>{t}</h2><p>{body}</p></section></div></body></html>',
                        status_code=status)


@app.post("/api/alerts")
def alerts_signup(req: Signup, request: Request):
    """Store a pending signup and email the confirmation link. The answer is the same
    whether or not the address was already signed up, so it reveals nothing."""
    cfg = mail.config()
    if not (cfg["live"] and bucket.configured()):
        raise HTTPException(503, "Alerts aren't available right now")
    email = alerts.clean_email(req.email)
    if not email:
        raise HTTPException(400, "That doesn't look like an email address")
    ac = _aircraft(req.ac)
    if not ac:
        raise HTTPException(404, "Alerts aren't available for this aircraft")
    ip = request.client.host if request.client else "?"
    if _limited("ip:" + ip, IP_LIMIT, 3600) or _limited("em:" + email, EMAIL_LIMIT, 86400):
        raise HTTPException(429, "Too many signups; try again later")
    s3, name = _bucket()
    token = alerts.signup(s3, name, ac["tail"], ac["pid"], email)
    if token:
        link = f"{SITE_URL}api/alerts/confirm?t={token}"
        try:
            mail.send(alerts.confirm_email(ac["tail"], link, SITE_URL), [email], cfg)
        except Exception as e:
            log.warning("alerts: confirmation email failed (%s)", type(e).__name__)
            raise HTTPException(502, "Couldn't send the confirmation email; try again later")
    return {"ok": True, "tail": ac["tail"]}


@app.get("/api/alerts/confirm")
def alerts_confirm(t: str = ""):
    if not bucket.configured():
        raise HTTPException(503, "Alerts aren't available right now")
    s3, name = _bucket()
    sub = alerts.confirm(s3, name, t)
    if not sub:
        return _page("Link expired", 'This confirmation link is no longer valid. Sign up again on <a href="/">the site</a>.', 404)
    if sub.get("new"):
        _tell_owner("signup", sub, s3, name)
    tail = html.escape(sub["tail"])
    return _page(f"Alerts on for {sub['tail']}",
                 f"You'll get an email after each scored landing of {tail}, usually the morning after the flight. "
                 f'Every email has an unsubscribe link. <a href="/?ac={tail}">Open {tail}</a>.')


@app.api_route("/api/alerts/unsubscribe", methods=["GET", "POST"])
def alerts_unsubscribe(t: str = ""):
    if not bucket.configured():
        raise HTTPException(503, "Alerts aren't available right now")
    s3, name = _bucket()
    sub = alerts.unsubscribe(s3, name, t)
    if not sub:
        return _page("Already unsubscribed", 'There is no alert for this link. <a href="/">Back to the site</a>.')
    if sub.get("confirmed"):
        _tell_owner("unsubscribe", sub, s3, name)
    return _page("Unsubscribed", f'No more landing alerts for {html.escape(sub["tail"])} will go to this address. '
                                 f'<a href="/">Back to the site</a>.')


def _tell_owner(event, sub, s3, name):
    """Email SML_OWNER_EMAIL that someone confirmed or stopped alerts. Best effort: the
    subscriber's page never fails because of it, and the log never names the address."""
    owner = (os.environ.get("SML_OWNER_EMAIL") or "").strip()
    cfg = mail.config()
    if not (owner and cfg["live"]):
        return
    try:
        total = len(alerts.subscriptions(s3, name))
        mail.send(alerts.owner_notice(event, sub, total, SITE_URL), [owner], cfg)
    except Exception as e:
        log.warning("alerts: owner notice failed (%s)", type(e).__name__)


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


_catalog = {}  # TAIL or pid -> index entry plus its type, across every published type


def sync_types(s3, bucket_name, out_dir, prefix, last):
    """SML-7: each type publishes to <prefix><TYPE>/ with its own marker. Sync the types
    whose marker changed into out_dir/<TYPE>, then rebuild the catalog. Returns the
    markers seen ({type: marker})."""
    seen, changed = dict(last), False
    for t in aircraft.SCORED:
        m = sync_public(s3, bucket_name, Path(out_dir) / t, f"{prefix}{t}/", last.get(t))
        if m is not None and m != last.get(t):
            seen[t], changed = m, True
    if changed or not _catalog:
        write_catalog(out_dir)
    return seen


def write_catalog(out_dir):
    """types.json (the site's type switcher) and the in-memory tail lookup."""
    out_dir, types, cat = Path(out_dir), [], {}
    for t in aircraft.SCORED:
        try:
            idx = json.loads((out_dir / t / "index.json").read_text())
        except (OSError, ValueError):
            continue
        ac = idx.get("aircraft", [])
        types.append({"type": t, "desc": aircraft.info(t).get("desc") or t, "prefix": t.lower(),
                      "aircraft": sum(1 for e in ac if e.get("n")), "landings": idx.get("meta", {}).get("landings", 0)})
        for e in ac:
            e = dict(e, type=t)
            cat[e["pid"].upper()] = e
            if e.get("tail"):
                cat[e["tail"].upper()] = e
    tmp = out_dir / "types.json.tmp"
    tmp.write_text(json.dumps({"types": types}, separators=(",", ":")))
    os.replace(tmp, out_dir / "types.json")
    _catalog.clear()
    _catalog.update(cat)
    return types


@app.get("/api/find")
def find(q: str = ""):
    """Which type and id a tail (or id) is published under, across every type."""
    if not _catalog:
        write_catalog(OUT_DIR)
    e = _catalog.get(q.strip().upper())
    if not e:
        raise HTTPException(404, "Not found")
    return {"pid": e["pid"], "tail": e.get("tail"), "type": e["type"]}


def _sync_loop():
    s3, name = bucket.client()
    last = {}
    while True:
        try:
            last = sync_types(s3, name, OUT_DIR, PUBLIC_PREFIX, last)
            _status["last_sync"] = int(time.time())
            ats = []
            for m in last.values():
                try:
                    ats.append(json.loads(m).get("at"))
                except (ValueError, TypeError):
                    pass
            if ats:
                _status["published"] = max(a for a in ats if a)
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


# Landing permalinks (SML-14): /N31SF, /N31SF/2026-11-28/KCHA-20, /sf50-1a2b3c4d/2026-11-28/1
# all serve the page itself; site/app.js reads the path.
PERMALINK = re.compile(r"^/(N[0-9A-Z]{1,5}|[a-z0-9]+-[0-9a-f]{8})(/\d{4}-\d{2}-\d{2}(/[A-Z0-9-]{1,24}(/[A-Z0-9-]{1,8})?)?)?/?$",
                       re.IGNORECASE)


@app.middleware("http")
async def _permalinks(request: Request, call_next):
    if request.method in ("GET", "HEAD") and PERMALINK.match(request.url.path):
        request.scope["path"] = "/"
    return await call_next(request)


# Precomputed results first, then the page itself, so /api and /data win over the static site.
OUT_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/data", StaticFiles(directory=OUT_DIR), name="data")
app.mount("/", StaticFiles(directory=ROOT / "site", html=True), name="site")
