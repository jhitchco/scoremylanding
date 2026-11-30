"""SML-8: tails on the public site, plain state, the id key in the data folder."""

import importlib.util
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from debrief import anon, collect

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")


def load_tool(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(TOOLS, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def rec(pid, hex_, tail, flags=0):
    return {"pid": pid, "hex": hex_, "type": "SF50", "tail": tail, "db_flags": flags,
            "landings": {}, "go_arounds": {}, "unscored": {}}


class Key(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = tmp.name

    def test_the_key_file_is_the_key(self):
        os.makedirs(os.path.join(self.data, "meta"))
        with open(anon.key_path(self.data), "w") as f:
            f.write(" old \n")
        self.assertEqual(anon.secret(self.data, {}), b"old")
        self.assertEqual(anon.secret(self.data, {"SML_SECRET": "other", "SML_NEW_KEY": "1"}), b"old")

    def test_no_key_stops_and_the_old_secret_is_ignored(self):
        with self.assertRaises(SystemExit):
            anon.secret(self.data, {})
        with self.assertRaises(SystemExit):
            anon.secret(self.data, {"SML_SECRET": "old"})

    def test_new_local_key_on_request(self):
        k = anon.secret(self.data, {"SML_NEW_KEY": "1"})
        self.assertGreater(len(k), 20)
        self.assertEqual(anon.secret(self.data, {}), k)


class Shown(unittest.TestCase):
    def test_ladd_and_pia_hidden_unless_listed(self):
        self.assertTrue(anon.shown("N1", 0, {}))
        self.assertFalse(anon.shown("N2", anon.LADD, {}))
        self.assertFalse(anon.shown("N3", anon.PIA, {}))
        self.assertTrue(anon.shown("n2", anon.LADD, {"SML_SHOW_TAILS": "N9, N2"}))
        self.assertFalse(anon.shown(None, 0, {}))


class Store(unittest.TestCase):
    def test_plain_roundtrip_and_old_sealed_file_is_read_then_replaced(self):
        with tempfile.TemporaryDirectory() as d:
            base = os.path.join(d, "state", "sf50-1")
            os.makedirs(os.path.dirname(base))
            with open(base + ".bin", "w") as f:
                f.write(anon.seal(b"k", {"a": 1}))
            self.assertEqual(anon.read_obj(b"k", base), {"a": 1})
            anon.write_obj(base, {"a": 2})
            self.assertFalse(os.path.exists(base + ".bin"))
            self.assertEqual(anon.read_obj(None, base), {"a": 2})
            self.assertIsNone(anon.read_obj(None, os.path.join(d, "nothing")))


@unittest.skipUnless(os.path.isdir(TOOLS), "tools/ not in this image")
class Publish(unittest.TestCase):
    """publish() puts tails in index.json and ac/<pid>.json, and the gate accepts exactly those."""

    REG = {"a00001": "N100AB", "a00002": "N200CD", "a00003": "N31SF"}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = tmp.name
        for r in (rec("sf50-11111111", "a00001", "N100AB"), rec("sf50-22222222", "a00002", "N200CD", anon.LADD),
                  rec("sf50-33333333", "a00003", "N31SF", anon.LADD)):
            collect.save_state(b"k", self.data, r["pid"], r)

    def publish(self, env):
        with mock.patch.dict(os.environ, env, clear=False), redirect_stdout(io.StringIO()):
            collect.publish(b"k", self.data, "SF50", {})
        pub = os.path.join(self.data, "public")
        return pub, {e["pid"]: e.get("tail") for e in json.load(open(os.path.join(pub, "index.json")))["aircraft"]}

    def gate(self, pub, env):
        tool = load_tool("privacy_check")
        with mock.patch.object(tool, "fleet_registry", return_value=self.REG), \
                mock.patch.dict(os.environ, env, clear=False), \
                mock.patch("sys.argv", ["privacy_check", pub]), redirect_stdout(io.StringIO()) as out:
            return tool.main(), out.getvalue()

    def test_tails_for_all_but_ladd_and_no_owner_files(self):
        pub, tails = self.publish({"SML_SHOW_TAILS": ""})
        self.assertEqual(tails, {"sf50-11111111": "N100AB", "sf50-22222222": None, "sf50-33333333": None})
        self.assertEqual(json.load(open(os.path.join(pub, "ac", "sf50-11111111.json")))["tail"], "N100AB")
        self.assertEqual(sorted(f for f in os.listdir(pub) if not f.endswith(".json")), ["ac"])
        self.assertFalse(any(f.endswith(".bin") for f in os.listdir(os.path.join(pub, "ac"))))
        self.assertEqual(self.gate(pub, {"SML_SHOW_TAILS": ""})[0], 0)

    def test_show_tails_exception_keeps_airports_withheld(self):
        pub, tails = self.publish({"SML_SHOW_TAILS": "N31SF"})
        self.assertEqual(tails["sf50-33333333"], "N31SF")
        doc = json.load(open(os.path.join(pub, "ac", "sf50-33333333.json")))
        self.assertTrue(doc["restricted"])
        self.assertEqual(self.gate(pub, {"SML_SHOW_TAILS": "N31SF"})[0], 0)
        # the same files without the variable fail: a LADD tail is published
        rc, out = self.gate(pub, {"SML_SHOW_TAILS": ""})
        self.assertEqual(rc, 1)
        self.assertIn("LADD/PIA", out)

    def test_gate_fails_on_a_tail_outside_its_own_file(self):
        pub, _ = self.publish({"SML_SHOW_TAILS": ""})
        path = os.path.join(pub, "ac", "sf50-11111111.json")
        doc = json.load(open(path))
        doc["desc"] = "seen with N200CD"
        json.dump(doc, open(path, "w"))
        rc, out = self.gate(pub, {"SML_SHOW_TAILS": ""})
        self.assertEqual(rc, 1)
        self.assertIn("tail N200CD", out)


if __name__ == "__main__":
    unittest.main()
