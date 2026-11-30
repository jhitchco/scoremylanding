"""Owner-change dates: where one pilot's landings stop counting and the next one's start.

    python -m debrief.owners --data data set N31SF 2026-05-01
    python -m debrief.owners --data data clear N31SF
    python -m debrief.owners --data data list

ADS-B owner fields lag real sales by months, so an owner can set the date directly.
Landings before the date count as an earlier owner: left out of the leaderboard, the
trend and the fleet comparison unless "Include earlier owners" is ticked.
The dates live with the private state (data/meta/owner_since.json.gz, in the Bucket);
the old encrypted owner_since.bin in the repo is read only by the one-time migration.
On Railway: railway run --service collector, after pulling state/ from the Bucket.
"""

import argparse
import copy
import datetime as dt
import os
import sys

from . import anon

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LEGACY = os.path.join(ROOT, "owner_since.bin")  # pre-SML-8, encrypted, in the repo


def _base(data_dir):
    return os.path.join(data_dir, "meta", "owner_since")


def load(key, data_dir="data"):
    try:
        return anon.read_obj(key, _base(data_dir)) or {}
    except Exception:  # unreadable; never fail a publish over owner dates
        print("owner dates: could not read them; ignoring")
        return {}


def save(data, data_dir="data"):
    anon.write_obj(_base(data_dir), data)


def _day(t):
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%d")


def apply(rec, overrides):
    """A copy of an aircraft record with og (owner index) set from the owner's date, if
    there is one: 0 before it, 1 from it on. Records without a date come back unchanged."""
    since = overrides.get((rec.get("tail") or "").upper())
    if not since:
        return rec
    rec = copy.copy(rec)
    for k in ("landings", "go_arounds"):
        rec[k] = {i: dict(e, og=0 if _day(e["t"]) < since else 1) for i, e in rec.get(k, {}).items()}
    rec["owners"] = [f"Before {since}", f"From {since}"]
    return rec


def main(argv=None):
    ap = argparse.ArgumentParser(prog="debrief.owners")
    ap.add_argument("--data", default="data")
    ap.add_argument("cmd", choices=["set", "clear", "list"])
    ap.add_argument("tail", nargs="?")
    ap.add_argument("date", nargs="?", help="YYYY-MM-DD, first day of the new owner")
    a = ap.parse_args(argv)
    data = load(None, a.data)
    if a.cmd == "list":
        for t, d in sorted(data.items()):
            print(t, d)
        return 0
    tail = (a.tail or "").upper()
    if not tail:
        ap.error("tail required")
    if a.cmd == "set":
        dt.date.fromisoformat(a.date)
        data[tail] = a.date
    else:
        data.pop(tail, None)
    save(data, a.data)
    print(f"{len(data)} owner date(s) saved")
    return 0


if __name__ == "__main__":
    sys.exit(main())
