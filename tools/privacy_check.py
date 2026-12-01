"""Fail the deploy if anything identifying reaches the public site.

    python tools/privacy_check.py data/public --type SF50 --cache .cache

Checks every public JSON file for: any ICAO address from the FAA registry, owner-style
fields, exact timestamps, raw METARs, and airport fields on LADD/PIA aircraft.

Tails (SML-8): a tail may appear only as the "tail" of its own aircraft, in index.json
and that aircraft's ac/<pid>.json. A LADD/PIA tail may appear only if it is listed in
SML_SHOW_TAILS. Any other tail anywhere fails the gate.
"""

import argparse
import glob
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from debrief.fleet import fleet_registry  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("public")
    ap.add_argument("--type", default="SF50")
    ap.add_argument("--cache", default=".cache")
    a = ap.parse_args()
    reg = fleet_registry(a.cache, a.type)
    reg_hex, reg_tails = set(reg), set(reg.values())
    problems = []
    files = glob.glob(os.path.join(a.public, "**", "*.json"), recursive=True)
    show = {t.strip().upper() for t in (os.environ.get("SML_SHOW_TAILS") or "").replace(";", ",").split(",") if t.strip()}
    shown = {}  # pid -> tail the index publishes
    index_path = os.path.join(a.public, "index.json")
    if os.path.exists(index_path):
        for e in json.load(open(index_path)).get("aircraft", []):
            if e.get("tail"):
                if e.get("restricted") and e["tail"].upper() not in show:
                    problems.append(f"{index_path}: tail of a LADD/PIA aircraft ({e['pid']})")
                shown[e["pid"]] = e["tail"]
    for f in files:
        text = open(f).read()
        allowed = set()
        if os.path.abspath(f) == os.path.abspath(index_path):
            allowed = set(shown.values())
        elif os.path.basename(os.path.dirname(f)) == "ac":
            pid = os.path.basename(f)[:-5]
            d = json.loads(text)
            if d.get("tail") and d["tail"] != shown.get(pid):
                problems.append(f"{f}: tail not published in index.json")
            if shown.get(pid):
                allowed = {shown[pid]}
        low = text.lower()
        # whole hex tokens only: pseudonyms and landing ids are hex too, and a 6-char
        # address turns up inside them by chance once there are enough of them
        hexes = set(re.findall(r"(?<![0-9a-f])[0-9a-f]{6}(?![0-9a-f])", low))
        for h in sorted(hexes & reg_hex):
            problems.append(f"{f}: ICAO address {h}")
        # every N-number-shaped token, checked against the registry by set (fast for big fleets)
        words = set(re.findall(r"(?<![A-Za-z0-9])N[0-9][0-9A-Z]{0,4}(?![A-Za-z0-9])", text))
        for tail in sorted((words & reg_tails) - allowed):
            problems.append(f"{f}: tail {tail}")
        for pat, what in ((r'"t":\s*1[0-9]{9}', "exact timestamp"), (r'"metar"\s*:\s*"', "raw METAR"),
                          (r'"(owner|ownOp|owners|hex)"\s*:', "identity field")):
            if re.search(pat, text):
                problems.append(f"{f}: {what}")
        if os.path.basename(os.path.dirname(f)) == "ac":
            d = json.loads(text)
            if d.get("restricted"):
                for L in d["landings"] + d.get("go_arounds", []) + d.get("unscored", []):
                    if L.get("apt") or L.get("rwy") or L.get("fe") or L.get("name"):
                        problems.append(f"{f}: airport on a LADD/PIA aircraft")
                        break
    if problems:
        print("\n".join(problems[:50]))
        print(f"privacy check FAILED: {len(problems)} problems")
        return 1
    print(f"privacy check passed: {len(files)} files, {len(reg)} registry entries")
    return 0


if __name__ == "__main__":
    sys.exit(main())
