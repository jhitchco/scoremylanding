import json
import os
import tempfile
import unittest
from unittest import mock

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


@unittest.skipIf(srv is None, "fastapi not installed")
class Types(unittest.TestCase):
    """SML-7: one folder and marker per type, a catalog across types."""

    def setUp(self):
        self.s3 = FakeS3()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = os.path.join(tmp.name, "out")
        os.makedirs(self.out)
        p = mock.patch.object(srv, "_catalog", {})
        p.start()
        self.addCleanup(p.stop)

    def publish(self, t, aircraft, at):
        self.s3.objects[f"public/{t}/index.json"] = json.dumps({"meta": {"landings": 9}, "aircraft": aircraft}).encode()
        self.s3.objects[f"public/{t}/publish.json"] = json.dumps({"at": at}).encode()

    def test_syncs_each_type_and_finds_tails_across_them(self):
        self.publish("SF50", [{"pid": "sf50-aaaaaaaa", "tail": "N31SF", "n": 3}], 1)
        self.publish("SR22", [{"pid": "sr22-bbbbbbbb", "tail": "N22XY", "n": 0},
                              {"pid": "sr22-cccccccc", "restricted": True, "n": 2}], 1)
        last = srv.sync_types(self.s3, "b", self.out, "public/", {})
        self.assertEqual(sorted(last), ["SF50", "SR22"])
        types = json.load(open(os.path.join(self.out, "types.json")))["types"]
        self.assertEqual([(t["type"], t["aircraft"]) for t in types], [("SF50", 1), ("SR22", 1)])
        self.assertEqual(srv.find("n22xy"), {"pid": "sr22-bbbbbbbb", "tail": "N22XY", "type": "SR22"})
        self.assertEqual(srv.find("sr22-cccccccc")["type"], "SR22")
        with self.assertRaises(HTTPException):
            srv.find("N99ZZ")

    def test_only_a_changed_type_is_downloaded_again(self):
        self.publish("SF50", [{"pid": "sf50-aaaaaaaa", "tail": "N31SF", "n": 3}], 1)
        last = srv.sync_types(self.s3, "b", self.out, "public/", {})
        self.s3.objects["public/SF50/index.json"] = b"changed without a new marker"
        self.publish("SR20", [{"pid": "sr20-dddddddd", "tail": "N20AB", "n": 1}], 2)
        last = srv.sync_types(self.s3, "b", self.out, "public/", last)
        self.assertIn("N31SF", open(os.path.join(self.out, "SF50", "index.json")).read())
        self.assertEqual(srv.find("N20AB")["type"], "SR20")


if __name__ == "__main__":
    unittest.main()
