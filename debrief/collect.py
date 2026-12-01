"""Fleet collector: score every landing by every aircraft of a type, day by day.

    python -m debrief.collect --type SF50 --data data --max-days 8

Each run processes the newest unprocessed days first (yesterday, then backfill toward
--since), up to --max-days. State lives in <data>/ (the repo's `data` branch):

  state/<pid>.bin      encrypted, gzip'd full record per aircraft (canonical)
  state/index.bin      encrypted {pid: tail}
  meta/days.json       days processed, with counts
  meta/geoid.json      HAE minus field elevation per airport, learned from full-coverage landings
  public/              derived each run: anonymized per-aircraft files + index (see publish())
"""

import argparse
import copy
import datetime as dt
import glob
import json
import os
import shutil
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from collections import defaultdict

from . import aircraft, anon, owners
from .adsblol import ingest_day
from .analyze import analyze
from .fleet import fleet_types
from .pipeline import airport_db
from .sources import flatten

FT_PER_NM = 6076.1
# Bump when analysis changes what is stored per event; older days are re-queued behind new ones.
# 2: go-arounds measured like approaches (gates, decision height), practice-session counts.
ANALYSIS_VERSION = 4
# 3: arrivals that vanish on short final are scored from the gates they show.
# 4: threshold crossing only from consecutive points lined up with the runway (SML-15).
GA_VERSION = 2  # first version that measures go-arounds


# --------------------------------------------------------------------------- state io

def _read_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def _write_json(path, obj, indent=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, separators=(",", ":") if indent is None else None, indent=indent)
    os.replace(tmp, path)


def load_state(key, data_dir, pid):
    return anon.read_obj(key, os.path.join(data_dir, "state", pid))


def save_state(key, data_dir, pid, rec):
    anon.write_obj(os.path.join(data_dir, "state", pid), rec)


def state_pids(data_dir, type_code):
    """Every aircraft id with state, whether already plain or still sealed."""
    found = set()
    for ext in (".json.gz", ".bin"):
        for path in glob.glob(os.path.join(data_dir, "state", f"{type_code.lower()}-*{ext}")):
            found.add(os.path.basename(path)[:-len(ext)])
    return sorted(found)


# --------------------------------------------------------------------------- collection

def _priority_list(path, env=None):
    """Days to put first: the SML_PRIORITY_DAYS variable (days separated by commas, spaces
    or newlines; # starts a comment), else the file at path if there is one. The variable
    keeps the list out of the public repo; the file is for local runs."""
    env = os.environ if env is None else env
    text = env.get("SML_PRIORITY_DAYS")
    if text is None:
        try:
            with open(path) as f:
                text = f.read()
        except FileNotFoundError:
            return set()
    days = set()
    for line in text.splitlines():
        days.update(t for t in line.split("#")[0].replace(",", " ").split() if t)
    return days


def _priority_days(path, done, env=None):
    """Priority days not yet processed under this ANALYSIS_VERSION, oldest first."""
    days = _priority_list(path, env)
    out = []
    for d in sorted(x for x in days if x):
        try:
            day = dt.date.fromisoformat(d)
        except ValueError:
            continue
        stale = d in done and (done[d] or {}).get("v", 1) < ANALYSIS_VERSION
        if (d not in done or stale) and day < dt.datetime.now(dt.timezone.utc).date():
            out.append(day)
    return out


def _days_to_do(done, since, max_days, priority=()):
    """Priority days first (all of them), then the newest unprocessed days, then days
    processed under an older ANALYSIS_VERSION (newest first) to fill the budget."""
    today = dt.datetime.now(dt.timezone.utc).date()
    out = list(priority)
    max_days = max_days + len(out)
    d = today - dt.timedelta(days=1)
    while d >= since and len(out) < max_days:
        if str(d) not in done and d not in out:
            out.append(d)
        d -= dt.timedelta(days=1)
    stale = sorted((k for k, v in done.items() if (v or {}).get("v", 1) < ANALYSIS_VERSION), reverse=True)
    for k in stale:
        if len(out) >= max_days:
            break
        day = dt.date.fromisoformat(k)
        if day not in out:
            out.append(day)
    return out


def _owner_index(rec, owner):
    owners = rec.setdefault("owners", [])
    if owner not in owners:
        owners.append(owner)
    return owners.index(owner)


WORKERS = int(os.environ.get("SML_WORKERS") or 8)  # aircraft analyzed at once


def collect_day(key, day, reg, type_code, data_dir, cache_dir, geoid, log=print):
    raw_dir = os.path.join(cache_dir, "lol")
    tag, found = ingest_day(day, list(reg), raw_dir, log=log)
    if not tag:
        return None
    db = airport_db(cache_dir)
    t0 = dt.datetime.combine(day, dt.time(), dt.timezone.utc).timestamp()
    window = (t0, t0 + 86400)
    stats = {"tag": tag, "aircraft": found, "landings": 0, "go_arounds": 0, "lowcov": 0, "at": int(time.time()), "v": ANALYSIS_VERSION}

    def work(path):
        """Read and analyze one aircraft's day. Runs on several threads: it waits on
        weather requests, and it touches nothing shared but the read-only airport table."""
        hex_ = os.path.basename(os.path.dirname(path))
        days = []
        prev = os.path.join(raw_dir, hex_, f"{day - dt.timedelta(days=1)}.json")
        if os.path.exists(prev):  # approaches that started before 00:00Z
            days.append(_read_json(prev, None))
        days.append(_read_json(path, None))
        pts, meta = flatten([d for d in days if d])
        pts = [p for p in pts if p["t"] >= t0 - 3600]
        if not pts:
            return None
        landings, gas, gaps, _ = analyze(pts, db, cache_dir, log=lambda *a: None, geoid_table=geoid, window=window)
        return hex_, days[-1].get("dbFlags", 0), meta, landings, gas, gaps

    paths = [p for p in sorted(glob.glob(os.path.join(raw_dir, "*", f"{day}.json")))
             if os.path.basename(os.path.dirname(p)) in reg]
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        results = list(ex.map(work, paths))
    for res in results:
        if res is None:
            continue
        hex_, db_flags, meta, landings, gas, gaps = res
        tail, t_code = reg[hex_] if isinstance(reg[hex_], tuple) else (reg[hex_], type_code)
        pid = anon.pseudonym(key, hex_, t_code)
        rec = load_state(key, data_dir, pid)
        if rec is None and not (landings or gas or gaps):
            continue
        rec = rec or {"pid": pid, "hex": hex_, "type": t_code, "landings": {}, "go_arounds": {}, "unscored": {}}
        # reprocessing a day replaces what an older analysis stored for it
        for k in ("landings", "go_arounds", "unscored"):
            rec[k] = {i: e for i, e in rec.get(k, {}).items() if not window[0] <= e["t"] < window[1]}
        rec["tail"] = tail
        rec["db_flags"] = db_flags
        rec["desc"] = meta.get("desc")
        rec["year"] = meta.get("year")
        for L in landings:
            L["og"] = _owner_index(rec, L.pop("owner", None) or meta.get("ownOp"))
            lid = anon.landing_id(key, hex_, L["t"])
            L["id"] = lid
            rec["landings"][lid] = L
            stats["landings"] += 1
            stats["lowcov"] += bool(L["lowcov"])
            if L.get("hae_off") is not None:
                geoid.setdefault("_obs", {}).setdefault(L["apt"], []).append(L["hae_off"])
        for g in gas:
            g["og"] = _owner_index(rec, g.pop("owner", None) or meta.get("ownOp"))
            gid = anon.landing_id(key, hex_, g["t"])
            g["id"] = gid
            rec["go_arounds"][gid] = g
            stats["go_arounds"] += g["ga"]["kind"] == "go-around"
        for g in gaps:
            rec["unscored"][anon.landing_id(key, hex_, g["t"])] = g
        save_state(key, data_dir, pid, rec)
    # keep only the last two days of raw traces in the cache
    keep = {str(day), str(day - dt.timedelta(days=1)), str(day + dt.timedelta(days=1))}
    for f in glob.glob(os.path.join(raw_dir, "*", "*.json")) + glob.glob(os.path.join(raw_dir, "_done", "*")):
        if os.path.basename(f)[:10] not in keep:
            os.remove(f)
    return stats


def _refresh_geoid(geoid):
    obs = geoid.pop("_obs", {})
    hist = geoid.setdefault("_hist", {})
    for apt, vals in obs.items():
        hist[apt] = (hist.get(apt, []) + vals)[-25:]
    for apt, vals in hist.items():
        if len(vals) >= 2:
            geoid[apt] = statistics.median(vals)
    all_vals = [geoid[a] for a in hist if a in geoid]
    geoid["_default"] = statistics.median(all_vals) if all_vals else -100
    return geoid


# --------------------------------------------------------------------------- publishing

def _light(sun):
    if sun is None:
        return None
    return "night" if sun < -6 else "dusk" if sun < 0 else "day"


def _runway_fixes(records, min_n=5):
    """Fleet-wide lateral correction for runway thresholds that the database has a few hundred feet off."""
    by = defaultdict(list)
    for rec in records:
        for L in rec["landings"].values():
            if L.get("thr") and L["thr"].get("c") is not None:
                by[(L["apt"], L["rwy"])].append(L["thr"]["c"])
    fixes = {}
    for k, v in by.items():
        if len(v) >= min_n:
            m = statistics.median(v)
            spread = statistics.median([abs(x - m) for x in v])
            if abs(m) > 100 and spread < 60:
                fixes[k] = m
    return fixes


def _apply_fix(L, B):
    L = copy.deepcopy(L)
    L["dbfix"] = round(B)
    for gate in list(L["gates"].values()) + [L.get("thr")]:
        if gate and gate.get("c") is not None:
            gate["c"] = round(gate["c"] - B)
    for p in L["prof"]:
        p[3] = round(p[3] - B)
    return L


DROP_ALWAYS = ("t", "metar", "owner", "apt_name", "sun", "hae_off", "id")
DROP_RESTRICTED = ("apt", "rwy", "fe", "airline", "apt_type", "dbfix")
PROFILE_DAYS = 400  # older landings keep their scores but drop the drawn profile, to bound site size


def public_landing(L, restricted):
    d = {k: v for k, v in L.items() if k not in DROP_ALWAYS}
    d["id"] = L["id"]
    d["d"] = dt.datetime.fromtimestamp(L["t"], dt.timezone.utc).strftime("%Y-%m-%d")
    d["light"] = _light(L.get("sun"))
    if L["t"] < time.time() - PROFILE_DAYS * 86400:
        d["prof"] = []
    if restricted:
        for k in DROP_RESTRICTED:
            d[k] = None
        d["rlen"] = round((L.get("rlen") or 0) / 500) * 500
    return d


AFTER_S = 3600


def link_after(rec):
    """For each go-around, what came next for this airplane within an hour: landed back at
    the same airport, went around again, or landed somewhere else (diverted)."""
    events = [("L", lid, L) for lid, L in rec["landings"].items()] + [("G", gid, G) for gid, G in rec["go_arounds"].items()]
    events.sort(key=lambda e: e[2]["t"])
    out = {}
    for k, (typ, gid, G) in enumerate(events):
        if typ != "G":
            continue
        nxt = next((e for e in events[k + 1:] if 0 < e[2]["t"] - G["t"] <= AFTER_S), None)
        if not nxt:
            out[gid] = {"kind": "unseen"}
            continue
        same = nxt[2].get("apt") == G.get("apt")
        kind = ("landed" if same else "diverted") if nxt[0] == "L" else ("again" if same else "diverted")
        out[gid] = {"kind": kind, "id": nxt[1], "min": round((nxt[2]["t"] - G["t"]) / 60)}
    return out


def _day(t):
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%d")


def public_go_around(gid, G, restricted):
    """Measured go-arounds publish like landings. Ones stored before ANALYSIS_VERSION 2
    carry only time, runway and low point until their day is reprocessed."""
    if "gates" in G:
        return public_landing(dict(G, id=gid), restricted)
    d = {"id": gid, "d": dt.datetime.fromtimestamp(G["t"], dt.timezone.utc).strftime("%Y-%m-%d"),
         "legacy": True, "after": G.get("after"), "ga": {"low_ft": G.get("low_ft"), "low_x": None, "kind": "go-around"}}
    if not restricted:
        d.update({"apt": G.get("apt"), "rwy": G.get("rwy")})
    return d


def _public_event(e, restricted):
    out = {"d": dt.datetime.fromtimestamp(e["t"], dt.timezone.utc).strftime("%Y-%m-%d"), "why": e.get("why")}
    if not restricted:
        out.update({"apt": e.get("apt"), "name": e.get("name"), "rwy": e.get("rwy")})
    return out


def publish(key, data_dir, type_code, days_meta, pub=None):
    """Regenerate one type's public files (data/public, or pub) from the state."""
    pub = pub or os.path.join(data_dir, "public")
    if os.path.isdir(pub):
        shutil.rmtree(pub)
    records = []
    for pid in state_pids(data_dir, type_code):
        records.append(load_state(key, data_dir, pid))
    overrides = owners.load(key, data_dir)
    records = [owners.apply(r, overrides) for r in records]
    fixes = _runway_fixes(records)
    current = {k for k, v in days_meta.items() if (v or {}).get("v", 1) >= GA_VERSION}
    index = []
    ac = aircraft.info(type_code)
    for rec in records:
        restricted = anon.restricted(rec.get("db_flags"))
        tail = rec.get("tail") if anon.shown(rec.get("tail"), rec.get("db_flags")) else None
        Ls = sorted(rec["landings"].values(), key=lambda L: L["t"])
        out = []
        for L in Ls:
            B = fixes.get((L["apt"], L["rwy"]))
            out.append(public_landing(_apply_fix(L, B) if B else L, restricted))
        cur = len(rec.get("owners", [])) - 1
        doc = {
            "pid": rec["pid"], "tail": tail, "type": rec["type"], "desc": rec.get("desc"),
            "restricted": restricted, "current_owner": cur,
            "landings": out,
            "go_arounds": [],  # filled below, after the runway fix
            "unscored": [_public_event(e, restricted) for e in sorted(rec["unscored"].values(), key=lambda e: e["t"])],
        }
        for G in rec["go_arounds"].values():
            B = fixes.get((G.get("apt"), G.get("rwy")))
            if B and "gates" in G:
                G.update(_apply_fix(G, B))
        # an unmeasured go-around on a day that has since been reprocessed wasn't detected again: drop it
        gas = {gid: G for gid, G in rec["go_arounds"].items() if "gates" in G or _day(G["t"]) not in current}
        after = link_after({"landings": rec["landings"], "go_arounds": gas})
        gas = {gid: dict(G, after=after.get(gid)) for gid, G in gas.items()}
        doc["go_arounds"] = [public_go_around(gid, G, restricted) for gid, G in sorted(gas.items(), key=lambda kv: kv[1]["t"])]
        _write_json(os.path.join(pub, "ac", f"{rec['pid']}.json"), doc)
        last = out[-1]["d"] if out else None
        index.append({"pid": rec["pid"], "tail": tail, "n": len(out), "last": last, "restricted": restricted})
    done = sorted(k for k, v in days_meta.items() if not (v or {}).get("missing") and not (v or {}).get("failed"))
    meta = {
        "type": type_code, "desc": ac.get("desc"), "vref": ac,
        "generated": int(time.time()),
        "days": len(done), "first_day": done[0] if done else None, "last_day": done[-1] if done else None,
        "aircraft_seen": len(records), "landings": sum(e["n"] for e in index),
        "analysis_version": ANALYSIS_VERSION,
        # days whose go-arounds are measured; go-around rates only use landings from these days
        "current_days": sorted(current),
        "restricted": sum(e["restricted"] for e in index),
        "source": "adsb.lol open data (ODbL)",
    }
    _write_json(os.path.join(pub, "index.json"), {"meta": meta, "aircraft": sorted(index, key=lambda e: e["pid"])})
    return meta


# --------------------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(prog="debrief.collect")
    ap.add_argument("--type", default="SF50", help="one type or several, comma separated (SR20,SR22)")
    ap.add_argument("--data", default="data")
    ap.add_argument("--cache", default=".cache")
    ap.add_argument("--since", default="2025-10-13", help="earliest day to backfill to")
    ap.add_argument("--max-days", type=int, default=6, help="days to process this run")
    ap.add_argument("--max-minutes", type=float, default=150, help="stop starting new days after this")
    ap.add_argument("--day", action="append", help="process this day (repeatable), ignoring the queue")
    ap.add_argument("--priority", default="priority_days.txt", help="file of days to process before the queue")
    ap.add_argument("--publish-only", action="store_true")
    ap.add_argument("--by-type", action="store_true", help="publish each type to public/<TYPE>/ (SML-7)")
    ap.add_argument("--prune-raw", action="store_true", help="delete raw tracks of days already scored")
    a = ap.parse_args(argv)
    types = aircraft.types_arg(a.type)

    key = anon.secret(a.data)
    t_start = time.time()
    days_meta = _read_json(os.path.join(a.data, "meta", "days.json"), {})
    geoid = _read_json(os.path.join(a.data, "meta", "geoid.json"), {})
    if not a.publish_only:
        reg = fleet_types(a.cache, types)
        for t in types:
            print(f"{t}: {sum(1 for _, x in reg.values() if x == t)} US registrations")
        prio = _priority_days(a.priority, days_meta)
        if prio:
            print(f"priority days first: {len(prio)}")
        todo = [dt.date.fromisoformat(d) for d in a.day] if a.day else _days_to_do(days_meta, dt.date.fromisoformat(a.since), a.max_days, prio)
        print("days to process:", ", ".join(map(str, todo)) or "none")
        for day in todo:
            if (time.time() - t_start) / 60 > a.max_minutes:
                print("time budget reached")
                break
            try:
                stats = collect_day(key, day, reg, types[0], a.data, a.cache, geoid)
            except Exception as e:  # a bad release: record it and move on, so it isn't retried every run
                print(f"{day}: failed ({type(e).__name__}); marked and skipped")
                days_meta[str(day)] = {"failed": type(e).__name__, "at": int(time.time()), "v": ANALYSIS_VERSION}
                _write_json(os.path.join(a.data, "meta", "days.json"), days_meta, indent=0)
                continue
            if stats is None:
                print(f"{day}: not published yet")
                if day < dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=5):
                    days_meta[str(day)] = {"missing": True, "at": int(time.time()), "v": ANALYSIS_VERSION}
                    _write_json(os.path.join(a.data, "meta", "days.json"), days_meta, indent=0)
                continue
            days_meta[str(day)] = stats
            _refresh_geoid(geoid)
            _write_json(os.path.join(a.data, "meta", "days.json"), days_meta, indent=0)
            _write_json(os.path.join(a.data, "meta", "geoid.json"), geoid)
            print(f"{day}: {stats['landings']} landings from {stats['aircraft']} aircraft")
    if a.prune_raw:
        print(f"raw tracks: pruned {prune_raw(os.path.join(a.cache, 'lol'), days_meta)} day(s)")
    for t in types:
        pub = os.path.join(a.data, "public", t) if a.by_type else None
        meta = publish(key, a.data, t, days_meta, pub)
        print(f"{t}: published {meta['landings']} landings from {meta['aircraft_seen']} aircraft over {meta['days']} days")


def prune_raw(raw_dir, days_meta):
    """Delete a day's raw tracks (and its 'streamed' marker, so it would be fetched again)
    once that day and the next are scored: nothing reads them after that. Keeps the cache
    volume small for big fleets. Returns the number of days pruned."""
    done_dir = os.path.join(raw_dir, "_done")
    if not os.path.isdir(done_dir):
        return 0
    n = 0
    for name in os.listdir(done_dir):
        try:
            day = dt.date.fromisoformat(name)
        except ValueError:
            continue
        if name not in days_meta or str(day + dt.timedelta(days=1)) not in days_meta:
            continue
        for path in glob.glob(os.path.join(raw_dir, "*", f"{name}.json")):
            os.remove(path)
        os.remove(os.path.join(done_dir, name))
        n += 1
    return n


if __name__ == "__main__":
    main()
