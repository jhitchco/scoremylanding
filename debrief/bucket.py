"""Railway Bucket (S3-compatible) storage for state and published files.

Credentials come from the variables Railway exposes for a bucket: BUCKET, ENDPOINT,
REGION, ACCESS_KEY_ID, SECRET_ACCESS_KEY. Without them, `configured()` is False and
callers keep working from local folders (as on a laptop or in tests).

Keys are always "<prefix><relative path with forward slashes>"; prefixes end in "/".
Logs name prefixes and counts only, never object contents.
"""

import os
import time

ENV = ("BUCKET", "ENDPOINT", "ACCESS_KEY_ID", "SECRET_ACCESS_KEY")


def configured(env=None):
    env = os.environ if env is None else env
    return all(env.get(k) for k in ENV)


def client(env=None):
    """boto3 S3 client for the Railway Bucket, and the bucket name."""
    import boto3  # only needed where a bucket is configured

    env = os.environ if env is None else env
    s3 = boto3.client(
        "s3",
        endpoint_url=env["ENDPOINT"],
        region_name=env.get("REGION") or "auto",
        aws_access_key_id=env["ACCESS_KEY_ID"],
        aws_secret_access_key=env["SECRET_ACCESS_KEY"],
    )
    return s3, env["BUCKET"]


def _norm(prefix):
    prefix = (prefix or "").lstrip("/")
    return prefix if not prefix or prefix.endswith("/") else prefix + "/"


def list_keys(s3, bucket, prefix):
    """Every key under prefix (paged)."""
    prefix = _norm(prefix)
    keys, token = [], None
    while True:
        kw = {"Bucket": bucket, "Prefix": prefix}
        if token:
            kw["ContinuationToken"] = token
        page = s3.list_objects_v2(**kw)
        keys += [o["Key"] for o in page.get("Contents", [])]
        if not page.get("IsTruncated"):
            return keys
        token = page["NextContinuationToken"]


def _retry(fn, *args, tries=5, wait=1.0, sleep=time.sleep):
    """Call fn, retrying a few times: the Railway Bucket now and then cancels a single
    GetObject ("RequestCanceled", about 1 in 100), which used to fail the whole run."""
    for i in range(tries):
        try:
            return fn(*args)
        except Exception:
            if i == tries - 1:
                raise
            sleep(wait * (i + 1))


def _local_files(src):
    out = {}
    for root, _dirs, files in os.walk(src):
        for name in files:
            full = os.path.join(root, name)
            out[os.path.relpath(full, src).replace(os.sep, "/")] = full
    return out


def pull(s3, bucket, prefix, dest, workers=16):
    """Download everything under prefix into dest, several files at a time (one by one,
    700 files took minutes, and the web service shows a blank site until its first pull
    finishes). Returns the number of files; any file that still fails raises."""
    from concurrent.futures import ThreadPoolExecutor

    prefix = _norm(prefix)
    jobs = []
    for key in list_keys(s3, bucket, prefix):
        rel = key[len(prefix):]
        if not rel or rel.endswith("/"):
            continue
        path = os.path.join(dest, *rel.split("/"))
        os.makedirs(os.path.dirname(path) or dest, exist_ok=True)
        jobs.append((key, path))
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        for f in [ex.submit(_retry, s3.download_file, bucket, k, p) for k, p in jobs]:
            f.result()
    return len(jobs)


def push(s3, bucket, src, prefix, delete=False, last=None, workers=16):
    """Upload every file in src under prefix. Returns (uploaded, deleted).

    delete=True also removes keys under prefix that no longer exist locally (a mirror).
    It refuses to mirror an empty folder, so a failed pull can never wipe the bucket.
    last: a relative path uploaded after everything else (a marker such as publish.json),
    so a reader that waits for the marker never sees a half-written prefix.
    """
    prefix = _norm(prefix)
    files = _local_files(src)
    if delete and not files:
        raise ValueError(f"refusing to mirror an empty folder onto {prefix!r}")
    from concurrent.futures import ThreadPoolExecutor
    order = sorted(k for k in files if k != last)
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        for f in [ex.submit(_retry, s3.upload_file, files[rel], bucket, prefix + rel) for rel in order]:
            f.result()
    if last in files:  # the marker only after everything else is up
        _retry(s3.upload_file, files[last], bucket, prefix + last)
        order.append(last)
    deleted = 0
    if delete:
        stale = [k for k in list_keys(s3, bucket, prefix) if k[len(prefix):] not in files]
        for i in range(0, len(stale), 1000):
            s3.delete_objects(Bucket=bucket, Delete={"Objects": [{"Key": k} for k in stale[i:i + 1000]]})
        deleted = len(stale)
    return len(order), deleted


def read_text(s3, bucket, key):
    """Contents of one small object, or None if it does not exist."""
    try:
        obj = s3.get_object(Bucket=bucket, Key=key)
    except Exception as e:  # botocore ClientError NoSuchKey / 404
        code = getattr(e, "response", {}).get("Error", {}).get("Code")
        if code in ("NoSuchKey", "404", "NotFound"):
            return None
        raise
    return obj["Body"].read().decode()
