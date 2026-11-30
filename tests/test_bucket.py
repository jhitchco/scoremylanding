import io
import os
import tempfile
import unittest
import unittest.mock

from debrief import bucket


class Missing(Exception):
    response = {"Error": {"Code": "NoSuchKey"}}


class FakeS3:
    """Just the calls debrief.bucket makes, backed by a dict. Pages after 2 keys."""

    def __init__(self):
        self.objects = {}
        self.uploads = []
        self.flaky = {}  # key: number of downloads to cancel first

    def list_objects_v2(self, Bucket, Prefix, ContinuationToken=None):
        keys = sorted(k for k in self.objects if k.startswith(Prefix))
        start = int(ContinuationToken or 0)
        page = keys[start:start + 2]
        out = {"Contents": [{"Key": k} for k in page], "IsTruncated": start + 2 < len(keys)}
        if out["IsTruncated"]:
            out["NextContinuationToken"] = str(start + 2)
        return out

    def upload_file(self, path, Bucket, Key):
        with open(path, "rb") as f:
            self.objects[Key] = f.read()
        self.uploads.append(Key)

    def download_file(self, Bucket, Key, path):
        if self.flaky.get(Key):
            self.flaky[Key] -= 1
            raise RuntimeError("RequestCanceled")
        with open(path, "wb") as f:
            f.write(self.objects[Key])

    def delete_objects(self, Bucket, Delete):
        for o in Delete["Objects"]:
            self.objects.pop(o["Key"], None)

    def put_object(self, Bucket, Key, Body, ContentType=None):
        self.objects[Key] = Body if isinstance(Body, bytes) else Body.encode()

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise Missing()
        return {"Body": io.BytesIO(self.objects[Key])}


def write(root, rel, text):
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


class Retry(unittest.TestCase):
    def test_a_cancelled_download_is_retried(self):
        s3 = FakeS3()
        s3.objects["state/a.json"] = b"1"
        s3.flaky["state/a.json"] = 2
        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.object(bucket.time, "sleep"):
            self.assertEqual(bucket.pull(s3, "b", "state/", d), 1)

    def test_gives_up_after_the_last_try(self):
        calls = []

        def fail():
            calls.append(1)
            raise RuntimeError("RequestCanceled")

        with self.assertRaises(RuntimeError):
            bucket._retry(fail, sleep=lambda s: None)
        self.assertEqual(len(calls), 5)


class Bucket(unittest.TestCase):
    def setUp(self):
        self.s3 = FakeS3()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.src = os.path.join(self.tmp.name, "src")
        for rel in ("fleet.json", "ac/a.json", "ac/b.json", "publish.json"):
            write(self.src, rel, rel)

    def test_configured_needs_all_credentials(self):
        env = {"BUCKET": "b", "ENDPOINT": "https://e", "ACCESS_KEY_ID": "k", "SECRET_ACCESS_KEY": "s"}
        self.assertTrue(bucket.configured(env))
        self.assertFalse(bucket.configured({**env, "SECRET_ACCESS_KEY": ""}))
        self.assertFalse(bucket.configured({}))

    def test_push_then_pull_roundtrip_across_pages(self):
        self.assertEqual(bucket.push(self.s3, "b", self.src, "public"), (4, 0))
        self.assertIn("public/ac/a.json", self.s3.objects)
        dest = os.path.join(self.tmp.name, "dest")
        self.assertEqual(bucket.pull(self.s3, "b", "public/", dest), 4)
        with open(os.path.join(dest, "ac", "b.json")) as f:
            self.assertEqual(f.read(), "ac/b.json")

    def test_marker_is_uploaded_last(self):
        bucket.push(self.s3, "b", self.src, "public/", last="publish.json")
        self.assertEqual(self.s3.uploads[-1], "public/publish.json")

    def test_mirror_deletes_stale_keys_only_under_prefix(self):
        self.s3.objects["public/ac/gone.json"] = b"x"
        self.s3.objects["state/keep.bin"] = b"x"
        self.assertEqual(bucket.push(self.s3, "b", self.src, "public/", delete=True), (4, 1))
        self.assertNotIn("public/ac/gone.json", self.s3.objects)
        self.assertIn("state/keep.bin", self.s3.objects)

    def test_mirror_refuses_empty_folder(self):
        self.s3.objects["public/fleet.json"] = b"x"
        empty = os.path.join(self.tmp.name, "empty")
        os.makedirs(empty)
        with self.assertRaises(ValueError):
            bucket.push(self.s3, "b", empty, "public/", delete=True)
        self.assertIn("public/fleet.json", self.s3.objects)

    def test_read_text_missing_is_none(self):
        self.assertIsNone(bucket.read_text(self.s3, "b", "public/publish.json"))
        self.s3.objects["public/publish.json"] = b'{"at": 1}'
        self.assertEqual(bucket.read_text(self.s3, "b", "public/publish.json"), '{"at": 1}')


if __name__ == "__main__":
    unittest.main()
