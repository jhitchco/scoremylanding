"""One collector run on Railway (the `collector` cron service, SML-4).

    python -m debrief.railway

Replaces .github/workflows/collect.yml. In order:
  1. Pull the private state (data/state, data/meta) from the Bucket's state/ prefix.
  2. Collect the newest unprocessed days (debrief.collect).
  3. Summarize the fleet (tools/summarize.js), then the privacy gate (tools/privacy_check.py).
  4. Post-flight emails, only if the gate passed and SML_NOTIFY=1 (never fails the run).
  5. Push the state back. As on Actions, state is saved even when the gate fails, so hours
     of collection are never thrown away.
  6. Only if the gate passed: mirror each type's data/public/<TYPE> to
     SML_PUBLISH_PREFIX<TYPE>/, publish.json last, the marker the web service waits for.

SML-7: SML_TYPE may list several types (SR20,SR22,...). One run reads each ADS-B day
once for all of them. A second collector service keeps its own state under its own
SML_STATE_PREFIX, so the two never touch each other's files.

Variables: the Bucket's BUCKET/ENDPOINT/REGION/ACCESS_KEY_ID/SECRET_ACCESS_KEY, SML_SECRET (only until data/meta/key exists),
SML_PUBLISH_PREFIX (default staging/; Railway sets public/), SML_PRIORITY_DAYS, SML_NOTIFY, SML_MAX_DAYS,
SML_MAX_MINUTES, SML_SINCE, SML_TYPE, SML_CACHE, SML_DATA, and the SMTP_* / SML_SUBSCRIBERS
settings debrief.notify reads. Logs name prefixes and counts only, never a tail or address.
"""

import json
import os
import shutil
import subprocess
import sys
import time

from . import bucket

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_PREFIX = "state/"  # the default; SML_STATE_PREFIX overrides it
STATE_DIRS = ("state", "meta")  # under the data folder; public/ is rebuilt every run
MARKER = "publish.json"


def _settings(env):
    return {
        "type": env.get("SML_TYPE", "SF50"),
        "since": env.get("SML_SINCE", "2025-10-13"),
        "max_days": env.get("SML_MAX_DAYS", "10"),
        # Railway skips a cron run while the last one is still going; finish inside 3 h.
        "max_minutes": env.get("SML_MAX_MINUTES", "165"),
        "data": env.get("SML_DATA", "/tmp/sml-data"),
        "cache": env.get("SML_CACHE", "/data/cache"),
        "publish": env.get("SML_PUBLISH_PREFIX", "staging/"),
        "notify": env.get("SML_NOTIFY") == "1",
        "allow_empty": env.get("SML_ALLOW_EMPTY_STATE") == "1",
        "state": env.get("SML_STATE_PREFIX", STATE_PREFIX),
        "prune": env.get("SML_PRUNE_RAW") == "1",
    }


def _run(cmd):
    print("$", " ".join(os.path.relpath(c, ROOT) if os.path.isabs(c) and c.startswith(ROOT) else c for c in cmd), flush=True)
    return subprocess.run(cmd, cwd=ROOT).returncode


def run_once(env, s3, bucket_name, runner=_run):
    """One full run. Returns the exit code: 0 when published, 1 otherwise."""
    cfg = _settings(env)
    data, cache = cfg["data"], cfg["cache"]
    shutil.rmtree(data, ignore_errors=True)
    os.makedirs(data)
    os.makedirs(cache, exist_ok=True)

    state = cfg["state"]
    types = [t.strip().upper() for t in cfg["type"].split(",") if t.strip()]
    pulled = bucket.pull(s3, bucket_name, state, data)
    print(f"state: pulled {pulled} files from {state}")
    if not pulled and not cfg["allow_empty"]:
        # Starting from nothing would re-collect every day and publish a near-empty site.
        print("no state in the Bucket: run tools/import_data_branch.py first (or set SML_ALLOW_EMPTY_STATE=1)")
        return 1

    py, public = sys.executable, os.path.join(data, "public")
    rc = runner([py, "-m", "debrief.collect", "--type", ",".join(types), "--data", data, "--cache", cache,
                 "--since", cfg["since"], "--max-days", cfg["max_days"], "--max-minutes", cfg["max_minutes"],
                 "--by-type"] + (["--prune-raw"] if cfg["prune"] else []))
    if rc != 0:
        print(f"collect failed ({rc}): state not saved, nothing published")
        return 1

    passed = []
    for t in types:
        pub = os.path.join(public, t)
        ok = runner(["node", os.path.join(ROOT, "tools", "summarize.js"), pub]) == 0
        ok = ok and runner([py, os.path.join(ROOT, "tools", "privacy_check.py"), pub,
                            "--type", t, "--cache", cache]) == 0
        if ok:
            passed.append(t)
        else:
            print(f"{t}: summary or privacy gate failed; not published")

    if passed and cfg["notify"]:
        if runner([py, "-m", "debrief.notify", "--type", ",".join(passed), "--data", data, "--cache", cache,
                   "--out", "/tmp/notify_out"]) != 0:
            print("post-flight email step failed; continuing")

    for d in STATE_DIRS:
        src = os.path.join(data, d)
        if os.path.isdir(src):
            n, _ = bucket.push(s3, bucket_name, src, state + d + "/")
            print(f"state: pushed {n} files to {state}{d}/")

    for t in passed:
        pub = os.path.join(public, t)
        with open(os.path.join(pub, MARKER), "w") as f:
            json.dump({"at": int(time.time())}, f)
        n, gone = bucket.push(s3, bucket_name, pub, cfg["publish"] + t + "/", delete=True, last=MARKER)
        print(f"published {n} files to {cfg['publish']}{t}/ ({gone} removed)")
    if len(passed) < len(types):
        print("state saved; some types not published")
        return 1
    return 0


def main():
    if not bucket.configured():
        sys.exit("Bucket variables are not set (BUCKET, ENDPOINT, ACCESS_KEY_ID, SECRET_ACCESS_KEY)")
    s3, name = bucket.client()
    sys.exit(run_once(os.environ, s3, name))


if __name__ == "__main__":
    main()
