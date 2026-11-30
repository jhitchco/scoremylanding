"""Keyed ids and the LADD/PIA flags.

Every aircraft has a keyed id such as sf50-7c3a9e12: an HMAC of the ICAO address, not a
plain hash, because there are only a few hundred tails per type and an unkeyed hash could
be reversed by hashing them all. The site shows the tail for most aircraft (SML-8), but
LADD/PIA aircraft are still published only under this id.

The key lives with the private state in the Bucket (data/meta/key). The first run after
SML-8 takes it from SML_SECRET, the old GitHub Actions secret, so ids and links stay the
same; after that SML_SECRET is never needed. seal/unseal remain only to read the old
encrypted state once (tools/migrate_plain_state.py).
"""

import base64
import gzip
import hashlib
import hmac
import json
import os

LADD = 8
PIA = 4


def key_path(data_dir):
    return os.path.join(data_dir, "meta", "key")


def secret(data_dir="data", env=None):
    """The id key: data/meta/key, else SML_SECRET (saved to data/meta/key for next time)."""
    env = os.environ if env is None else env
    path = key_path(data_dir)
    if os.path.exists(path):
        with open(path) as f:
            return f.read().strip().encode()
    s = (env.get("SML_SECRET") or "").strip()
    if env.get("SML_NEW_KEY") == "1" and not s:  # a fresh local setup with no history
        s = base64.urlsafe_b64encode(os.urandom(24)).decode()
    if not s:
        raise SystemExit(f"no id key at {path}: run tools/migrate_plain_state.py (or set SML_SECRET once)")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(s)
    return s.encode()


def shown(tail, db_flags, env=None):
    """Publish this tail? Every aircraft except LADD/PIA, plus any tail listed in the
    SML_SHOW_TAILS variable (an owner who wants their own LADD aircraft shown)."""
    env = os.environ if env is None else env
    extra = {t.strip().upper() for t in (env.get("SML_SHOW_TAILS") or "").replace(";", ",").split(",") if t.strip()}
    return bool(tail) and (not restricted(db_flags) or tail.upper() in extra)


def _mac(key, msg):
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def pseudonym(key, hex_, type_code="ac"):
    return f"{(type_code or 'ac').lower()}-{_mac(key, 'pid:' + hex_.lower()).hex()[:8]}"


def landing_id(key, hex_, t):
    return _mac(key, f"lid:{hex_.lower()}:{int(t)}").hex()[:10]


def enc_key(key):
    return _mac(key, "enc")


def seal(key, obj):
    """gzip'd JSON under AES-256-GCM. Output: base64(12-byte nonce + ciphertext + tag).
    The site opens it with WebCrypto plus DecompressionStream('gzip')."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    raw = gzip.compress(json.dumps(obj, separators=(",", ":")).encode(), mtime=0)
    nonce = os.urandom(12)
    return base64.b64encode(nonce + AESGCM(enc_key(key)).encrypt(nonce, raw, None)).decode()


def unseal(key, blob):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    raw = base64.b64decode(blob)
    return json.loads(gzip.decompress(AESGCM(enc_key(key)).decrypt(raw[:12], raw[12:], None)))


def restricted(db_flags):
    """LADD or PIA aircraft: their owners asked not to be tracked publicly."""
    return bool((db_flags or 0) & (LADD | PIA))


def read_obj(key, base):
    """base + ".json.gz" (plain gzip JSON, SML-8 on), else the old AES-GCM base + ".bin"."""
    if os.path.exists(base + ".json.gz"):
        with gzip.open(base + ".json.gz", "rt") as f:
            return json.load(f)
    if os.path.exists(base + ".bin"):
        with open(base + ".bin") as f:
            return unseal(key, f.read())
    return None


def write_obj(base, obj):
    """Plain gzip JSON. The state only ever lives in the private Bucket, never in git."""
    os.makedirs(os.path.dirname(base), exist_ok=True)
    tmp = base + ".json.gz.tmp"
    with open(tmp, "wb") as f:
        f.write(gzip.compress(json.dumps(obj, separators=(",", ":")).encode(), mtime=0))
    os.replace(tmp, base + ".json.gz")
    if os.path.exists(base + ".bin"):
        os.remove(base + ".bin")
