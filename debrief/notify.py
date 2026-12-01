"""Post-flight email: after each collect run, send subscribers their new landings and go-arounds.

    SML_SUBSCRIBERS="N31SF=me@example.com" SMTP_USER=... SMTP_PASS=... \
        python -m debrief.notify --data data --cache .cache

Subscribers come from two places: people who signed up on the site and confirmed
(debrief/alerts.py, in the Bucket; each email has its own unsubscribe link), and the
SML_SUBSCRIBERS variable, entries separated by ";" or newlines, each TAIL[:VREF]=EMAIL[,EMAIL].
    N31SF=jeremy@example.com            scored at the type's default Vref
    N31SF:84=jeremy@example.com         scored at Vref 84
SMTP settings: see debrief/mail.py. NOTIFY_TZ (default America/New_York).

Only flights from the last few days are sent, so reprocessing old days never mails anyone.
What has been sent is tracked in state/notify.json.gz (with the private state in the Bucket).
Without SMTP settings it renders the emails to --out for a look and sends nothing.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time

from . import aircraft, alerts, anon, bucket, mail, owners
from .collect import load_state
from .fleet import fleet_types

RECENT_S = 4 * 86400          # never mail anything older than this
FIRST_LOOKBACK_S = 36 * 3600  # a new subscriber gets the last day and a half
SITE = os.environ.get("SML_SITE_URL") or "https://scoremylanding.up.railway.app/"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def parse_subscribers(text):
    """'N31SF:84=a@x.com,b@y.com; N2=c@z.com' -> [{'tail','vref','to'}]"""
    out = []
    for part in (text or "").replace("\n", ";").split(";"):
        if "=" not in part:
            continue
        who, to = part.split("=", 1)
        tail, _, vref = who.strip().upper().partition(":")
        emails = [e.strip() for e in to.split(",") if "@" in e]
        if tail and emails:
            out.append({"tail": tail, "vref": int(vref) if vref.isdigit() else None, "to": emails})
    return out


def pending(rec, last_t, now):
    """Landings and go-arounds newer than what was last sent, and recent enough to matter."""
    floor = max(last_t, now - RECENT_S)
    ev = [L for L in rec["landings"].values() if L["t"] > floor]
    ev += [G for G in rec.get("go_arounds", {}).values() if G["t"] > floor and "gates" in G
           and G.get("ga", {}).get("kind") != "touch"]
    return sorted(ev, key=lambda e: e["t"])


def render(payload):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(payload, f)
        path = f.name
    try:
        out = subprocess.run(["node", os.path.join(ROOT, "tools", "notify_render.js"), path],
                             check=True, capture_output=True, text=True).stdout
    finally:
        os.remove(path)
    return json.loads(out)


def site_subscribers(env=None):
    """Confirmed signups from the site, as subscriber entries with their own sent-state key
    and unsubscribe link. Empty when there is no Bucket (a local run)."""
    if not bucket.configured(env):
        return []
    s3, name = bucket.client(env)
    return [{"tail": a["tail"].upper(), "vref": None, "to": [a["email"]], "key": "sub:" + a["token"],
             "unsub": f"{SITE.rstrip('/')}/api/alerts/unsubscribe?t={a['token']}"}
            for a in alerts.subscriptions(s3, name)]


def main(argv=None):
    ap = argparse.ArgumentParser(prog="debrief.notify")
    ap.add_argument("--type", default="SF50")
    ap.add_argument("--data", default="data")
    ap.add_argument("--cache", default=".cache")
    ap.add_argument("--out", default="notify_out", help="where rendered emails go when SMTP isn't set")
    ap.add_argument("--now", type=float, help="pretend time (testing)")
    a = ap.parse_args(argv)

    subs = parse_subscribers(os.environ.get("SML_SUBSCRIBERS"))
    try:
        subs += site_subscribers()
    except Exception as e:  # the variable's subscribers still get theirs
        print(f"post-flight email: could not read site signups ({type(e).__name__})")
    if not subs:
        print("post-flight email: no subscribers")
        return 0
    cfg = mail.config()
    live = cfg["live"]
    key = anon.secret(a.data)
    now = a.now or time.time()
    tz = os.environ.get("NOTIFY_TZ") or "America/New_York"
    types = aircraft.types_arg(a.type)
    by_tail = {t.upper(): (h, typ) for h, (t, typ) in fleet_types(a.cache, types).items()}
    sent_base = os.path.join(a.data, "state", "notify")
    sent = anon.read_obj(key, sent_base) or {}
    n_mail = other = 0
    for sub in subs:
        tail = sub["tail"]
        hit = by_tail.get(tail) or by_tail.get("N" + tail.lstrip("N"))
        if not hit:  # another collector's type, or not in the registry
            other += 1
            continue
        hex_, typ = hit
        ac = aircraft.info(typ)
        fleet = os.path.join(a.data, "public", typ, "fleet.json")
        if not os.path.exists(fleet):
            fleet = os.path.join(a.data, "public", "fleet.json")
        pid = anon.pseudonym(key, hex_, typ)
        rec = load_state(key, a.data, pid)
        if not rec:
            continue
        rec = owners.apply(rec, owners.load(key, a.data))
        skey = sub.get("key") or tail
        last = sent.get(skey, {}).get("last_t") or now - FIRST_LOOKBACK_S
        ev = pending(rec, last, now)
        if not ev:
            continue
        cur = len(rec.get("owners", [])) - 1
        recent = [L for L in rec["landings"].values() if L.get("og") == cur and now - L["t"] < 365 * 86400]
        msg = render({"tail": rec.get("tail") or tail, "pid": pid, "vref": sub["vref"] or ac.get("default", 81), "tz": tz,
                      "site": SITE, "events": ev, "recent": recent, "fleet": fleet, "unsub": sub.get("unsub")})
        if live:
            try:
                mail.send(msg, sub["to"], cfg, unsubscribe=sub.get("unsub"))
            except Exception as e:  # one bad address shouldn't stop the others
                print(f"post-flight email: send failed ({type(e).__name__})")
                continue
            print(f"post-flight email: sent {len(ev)} event(s)")
        else:
            os.makedirs(a.out, exist_ok=True)
            with open(os.path.join(a.out, f"{pid}.html"), "w") as f:
                f.write(msg["html"])
            print(f"post-flight email: SMTP not set; rendered {len(ev)} event(s) to {a.out}")
            continue
        sent[skey] = {"last_t": max(e["t"] for e in ev), "at": int(now)}
        n_mail += 1
    if live:
        anon.write_obj(sent_base, sent)
    return 0


if __name__ == "__main__":
    sys.exit(main())
