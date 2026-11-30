"""One-time SML-8 migration: decrypt the Bucket state and drop SML_SECRET.

    railway run --service collector python tools/migrate_plain_state.py

Pulls state/ from the Bucket, opens every sealed .bin (per-aircraft state and
notify.bin) with SML_SECRET, rewrites them as plain .json.gz, copies the repo's
encrypted owner_since.bin to meta/owner_since.json.gz, saves the secret as the id key
(meta/key) so every aircraft keeps its id and links, and pushes it all back.

The Bucket is private; nothing here is published. The old .bin objects are left in the
Bucket (the collector reads .json.gz first), unless --delete-sealed is given.
Needs the Bucket variables and SML_SECRET. Prints counts only.
"""

import argparse
import glob
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from debrief import anon, bucket, owners  # noqa: E402
from debrief.railway import STATE_DIRS, STATE_PREFIX  # noqa: E402


def convert(data, env=None, legacy_owners=owners.LEGACY):
    """Decrypt everything sealed under data/ in place. Returns (files converted, sealed keys)."""
    env = os.environ if env is None else env
    if not (env.get("SML_SECRET") or "").strip():
        raise SystemExit("SML_SECRET is not set")
    key_file = anon.key_path(data)
    if os.path.exists(key_file):
        os.remove(key_file)  # the secret is the source of truth for this one run
    key = anon.secret(data, env)
    sealed = [os.path.relpath(p, data).replace(os.sep, "/") for p in glob.glob(os.path.join(data, "state", "*.bin"))]
    for rel in sealed:
        base = os.path.join(data, rel[:-4])
        anon.write_obj(base, anon.read_obj(key, base))
    n = len(sealed)
    if os.path.exists(legacy_owners):
        with open(legacy_owners) as f:
            owners.save(anon.unseal(key, f.read()), data)
        n += 1
    return n, sealed


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--delete-sealed", action="store_true", help="also delete the old .bin objects from the Bucket")
    a = ap.parse_args()
    if not bucket.configured():
        sys.exit("Bucket variables are not set (BUCKET, ENDPOINT, ACCESS_KEY_ID, SECRET_ACCESS_KEY)")
    s3, name = bucket.client()
    data = tempfile.mkdtemp(prefix="sml-migrate-")
    try:
        pulled = bucket.pull(s3, name, STATE_PREFIX, data)
        if not pulled:
            sys.exit("no state in the Bucket: run tools/import_data_branch.py first")
        n, sealed = convert(data)
        print(f"decrypted {n} files")
        for d in STATE_DIRS:
            up, _ = bucket.push(s3, name, os.path.join(data, d), STATE_PREFIX + d + "/")
            print(f"state: pushed {up} files to {STATE_PREFIX}{d}/")
        if a.delete_sealed and sealed:
            keys = [STATE_PREFIX + rel for rel in sealed]
            for i in range(0, len(keys), 1000):
                s3.delete_objects(Bucket=name, Delete={"Objects": [{"Key": k} for k in keys[i:i + 1000]]})
            print(f"deleted {len(keys)} sealed objects")
    finally:
        shutil.rmtree(data, ignore_errors=True)


if __name__ == "__main__":
    main()
