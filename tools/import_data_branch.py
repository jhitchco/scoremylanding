"""One-time import of the GitHub `data` branch into the Railway Bucket (SML-4).

    git clone --depth 1 --branch data https://github.com/jhitchco/scoremylanding data-branch
    python tools/import_data_branch.py data-branch [--publish public/] [--force]

Copies data-branch/state and data-branch/meta to the Bucket's state/ prefix, where the
collector cron pulls them from. --publish also copies the already-gated data-branch/public
to that prefix (with publish.json last) so the Railway site has data before the first run.
Refuses to overwrite existing state unless --force. Needs the Bucket's variables in the
environment (BUCKET, ENDPOINT, REGION, ACCESS_KEY_ID, SECRET_ACCESS_KEY); never needs SML_SECRET.
"""

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from debrief import bucket  # noqa: E402
from debrief.railway import MARKER, STATE_DIRS, STATE_PREFIX  # noqa: E402


def run(s3, name, src, publish=None, force=False):
    missing = [d for d in STATE_DIRS if not os.path.isdir(os.path.join(src, d))]
    if missing:
        raise SystemExit(f"{src} is missing {', '.join(missing)}: is it a clone of the data branch?")
    if bucket.list_keys(s3, name, STATE_PREFIX) and not force:
        raise SystemExit(f"the Bucket already has files under {STATE_PREFIX}; pass --force to overwrite")
    for d in STATE_DIRS:
        n, _ = bucket.push(s3, name, os.path.join(src, d), STATE_PREFIX + d + "/")
        print(f"state: pushed {n} files to {STATE_PREFIX}{d}/")
    if publish:
        public = os.path.join(src, "public")
        with open(os.path.join(public, MARKER), "w") as f:
            json.dump({"at": int(time.time())}, f)
        n, gone = bucket.push(s3, name, public, publish, delete=True, last=MARKER)
        print(f"published {n} files to {publish} ({gone} removed)")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src", help="a clone of the data branch")
    ap.add_argument("--publish", help="also copy public/ to this prefix, e.g. public/")
    ap.add_argument("--force", action="store_true", help="overwrite existing state in the Bucket")
    a = ap.parse_args()
    if not bucket.configured():
        sys.exit("Bucket variables are not set (BUCKET, ENDPOINT, ACCESS_KEY_ID, SECRET_ACCESS_KEY)")
    s3, name = bucket.client()
    run(s3, name, a.src, a.publish, a.force)


if __name__ == "__main__":
    main()
