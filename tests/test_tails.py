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

    def test_secret_is_saved_then_the_file_wins(self):
        self.assertEqual(anon.secret(self.data, {"SML_SECRET": " old \n"}), b"old")
        self.assertEqual(anon.secret(self.data, {}), b"old")
        self.assertEqual(anon.secret(self.data, {"SML_SECRET": "other"}), b"old")

    def test_no_key_anywhere_stops(self):
        with self.assertRaises(SystemExit):
            anon.secret(self.data, {})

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


@unittest.skipUnless(os.path.isdir(TOOLS), "tools/ not in this image")
class Migrate(unittest.TestCase):
    def test_converts_sealed_state_notify_and_owner_dates(self):
        tool = load_tool("migrate_plain_state")
        with tempfile.TemporaryDirectory() as d:
            data = os.path.join(d, "data")
            os.makedirs(os.path.join(data, "state"))
            r = rec("sf50-11111111", "a00001", "N100AB")
            for name, obj in (("sf50-11111111", r), ("notify", {"N100AB": {"last_t": 1}})):
                with open(os.path.join(data, "state", name + ".bin"), "w") as f:
                    f.write(anon.seal(b"s3cret", obj))
            legacy = os.path.join(d, "owner_since.bin")
            with open(legacy, "w") as f:
                f.write(anon.seal(b"s3cret", {"N100AB": "2026-05-01"}))
            n, sealed = tool.convert(data, {"SML_SECRET": "s3cret"}, legacy)
            self.assertEqual(n, 3)
            self.assertEqual(sorted(sealed), ["state/notify.bin", "state/sf50-11111111.bin"])
            self.assertEqual(collect.load_state(None, data, "sf50-11111111"), r)
            self.assertEqual(anon.read_obj(None, os.path.join(data, "meta", "owner_since")), {"N100AB": "2026-05-01"})
            self.assertEqual(anon.secret(data, {}), b"s3cret")
            self.assertEqual(os.listdir(os.path.join(data, "state")).count("notify.json.gz"), 1)

    def test_needs_the_secret(self):
        tool = load_tool("migrate_plain_state")
        with tempfile.TemporaryDirectory() as d, self.assertRaises(SystemExit):
            tool.convert(d, {})


if __name__ == "__main__":
    unittest.main()
