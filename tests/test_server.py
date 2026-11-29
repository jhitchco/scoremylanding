import os
import tempfile
import unittest

try:
    from fastapi import HTTPException
    from server import app as srv
except ImportError:  # the server's requirements are not installed (pipeline-only setup)
    srv = None

from tests.test_bucket import FakeS3


@unittest.skipIf(srv is None, "fastapi not installed")
class PublicMode(unittest.TestCase):
    def setUp(self):
        self.prev = srv.LOOKUP
        srv.LOOKUP = False
        self.addCleanup(setattr, srv, "LOOKUP", self.prev)

    def test_lookup_is_off(self):
        with self.assertRaises(HTTPException) as cm:
            srv.debrief("N31SF")
        self.assertEqual(cm.exception.status_code, 404)

    def test_health_names_no_tails(self):
        body = srv.health()
        self.assertNotIn("tracked", body)
        self.assertNotIn("N31SF", repr(body))


@unittest.skipIf(srv is None, "fastapi not installed")
class Sync(unittest.TestCase):
    def setUp(self):
        self.s3 = FakeS3()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = os.path.join(self.tmp.name, "out")

    def read(self, rel):
        with open(os.path.join(self.out, rel)) as f:
            return f.read()

    def test_nothing_published_leaves_folder_alone(self):
        self.assertIsNone(srv.sync_public(self.s3, "b", self.out, "public/", None))
        self.assertFalse(os.path.exists(self.out))

    def test_swaps_in_new_publish_and_drops_stale_files(self):
        self.s3.objects.update({"public/fleet.json": b"v1", "public/ac/old.json": b"x", "public/publish.json": b'{"at": 1}'})
        m1 = srv.sync_public(self.s3, "b", self.out, "public/", None)
        self.assertEqual(self.read("fleet.json"), "v1")

        self.s3.objects = {"public/fleet.json": b"v2", "public/publish.json": b'{"at": 2}'}
        m2 = srv.sync_public(self.s3, "b", self.out, "public/", m1)
        self.assertEqual(m2, '{"at": 2}')
        self.assertEqual(self.read("fleet.json"), "v2")
        self.assertFalse(os.path.exists(os.path.join(self.out, "ac", "old.json")))
        self.assertEqual(sorted(os.listdir(self.tmp.name)), ["out"])  # no .new / .old left behind

    def test_same_marker_skips_download(self):
        self.s3.objects.update({"public/fleet.json": b"v1", "public/publish.json": b'{"at": 1}'})
        m1 = srv.sync_public(self.s3, "b", self.out, "public/", None)
        self.s3.objects["public/fleet.json"] = b"changed without a new marker"
        self.assertEqual(srv.sync_public(self.s3, "b", self.out, "public/", m1), m1)
        self.assertEqual(self.read("fleet.json"), "v1")


if __name__ == "__main__":
    unittest.main()
