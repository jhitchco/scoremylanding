import importlib.util
import json
import os
import tempfile
import unittest

from debrief import collect, railway
from tests.test_bucket import FakeS3, write

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IMPORT_TOOL = os.path.join(ROOT, "tools", "import_data_branch.py")


class PriorityDays(unittest.TestCase):
    def test_variable_wins_and_takes_commas_spaces_comments(self):
        env = {"SML_PRIORITY_DAYS": "2026-05-01, 2026-05-03\n2026-05-07 # a note\n# only a comment"}
        self.assertEqual(collect._priority_list("/no/such/file", env), {"2026-05-01", "2026-05-03", "2026-05-07"})

    def test_empty_variable_means_none_even_with_a_file(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write("2026-05-01\n")
        self.addCleanup(os.unlink, f.name)
        self.assertEqual(collect._priority_list(f.name, {"SML_PRIORITY_DAYS": ""}), set())
        self.assertEqual(collect._priority_list(f.name, {}), {"2026-05-01"})

    def test_missing_file_and_no_variable(self):
        self.assertEqual(collect._priority_list("/no/such/file", {}), set())

    def test_unprocessed_past_days_oldest_first(self):
        env = {"SML_PRIORITY_DAYS": "2026-05-07 2026-05-01 not-a-day 2999-01-01"}
        done = {"2026-05-01": {"v": collect.ANALYSIS_VERSION}}
        self.assertEqual([str(d) for d in collect._priority_days("", done, env)], ["2026-05-07"])


class Run(unittest.TestCase):
    """debrief.railway.run_once with a fake Bucket and a fake runner standing in for the steps."""

    def setUp(self):
        self.s3 = FakeS3()
        self.s3.objects["state/meta/days.json"] = b"{}"
        self.s3.objects["state/state/old.bin"] = b"old"
        self.s3.objects["staging/SF50/ac/stale.json"] = b"x"
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env = {"SML_DATA": os.path.join(tmp.name, "data"), "SML_CACHE": os.path.join(tmp.name, "cache")}
        self.calls = []

    def runner(self, fail=()):
        def run(cmd):
            step = next(s for s in ("collect", "summarize", "privacy_check", "notify") if any(s in c for c in cmd))
            self.calls.append(step)
            if step == "collect":
                data = cmd[cmd.index("--data") + 1]
                write(data, "state/new.bin", "new")
                for t in cmd[cmd.index("--type") + 1].split(","):
                    write(data, f"public/{t}/fleet.json", "{}")
            if step == "privacy_check" and cmd[cmd.index("--type") + 1] in fail:
                return 1
            return 1 if step in fail else 0
        return run

    def test_gate_passes_publishes_with_marker_last(self):
        self.assertEqual(railway.run_once(self.env, self.s3, "b", self.runner()), 0)
        self.assertEqual(self.calls, ["collect", "summarize", "privacy_check"])  # SML_NOTIFY unset
        self.assertEqual(self.s3.objects["state/state/new.bin"], b"new")
        self.assertEqual(self.s3.uploads[-1], "staging/SF50/publish.json")
        self.assertIn("at", json.loads(self.s3.objects["staging/SF50/publish.json"]))
        self.assertNotIn("staging/SF50/ac/stale.json", self.s3.objects)
        self.assertFalse(any(k.startswith("public/") for k in self.s3.objects))

    def test_gate_fails_state_saved_nothing_published(self):
        self.assertEqual(railway.run_once({**self.env, "SML_NOTIFY": "1"}, self.s3, "b", self.runner({"privacy_check"})), 1)
        self.assertNotIn("notify", self.calls)
        self.assertEqual(self.s3.objects["state/state/new.bin"], b"new")
        self.assertNotIn("staging/SF50/publish.json", self.s3.objects)
        self.assertIn("staging/SF50/ac/stale.json", self.s3.objects)

    def test_notify_runs_before_state_push_and_its_failure_still_publishes(self):
        env = {**self.env, "SML_NOTIFY": "1", "SML_PUBLISH_PREFIX": "public/"}
        self.assertEqual(railway.run_once(env, self.s3, "b", self.runner({"notify"})), 0)
        self.assertEqual(self.calls[-1], "notify")
        self.assertEqual(self.s3.uploads[-1], "public/SF50/publish.json")

    def test_several_types_own_state_prefix_and_one_failing_gate(self):
        self.s3.objects["more/meta/days.json"] = b"{}"
        env = {**self.env, "SML_TYPE": "SR20,SR22", "SML_STATE_PREFIX": "more/", "SML_PRUNE_RAW": "1"}
        self.assertEqual(railway.run_once(env, self.s3, "b", self.runner({"SR22"})), 1)
        self.assertEqual(self.s3.objects["more/state/new.bin"], b"new")
        self.assertNotIn("state/state/new.bin", self.s3.objects)  # the SF50 collector's state untouched
        self.assertIn("staging/SR20/publish.json", self.s3.objects)
        self.assertNotIn("staging/SR22/publish.json", self.s3.objects)
        self.assertIn("staging/SF50/ac/stale.json", self.s3.objects)  # another type's files left alone

    def test_collect_failure_saves_nothing(self):
        self.assertEqual(railway.run_once(self.env, self.s3, "b", self.runner({"collect"})), 1)
        self.assertNotIn("state/state/new.bin", self.s3.objects)
        self.assertEqual(self.calls, ["collect"])

    def test_empty_bucket_refuses_to_start(self):
        self.s3.objects.clear()
        self.assertEqual(railway.run_once(self.env, self.s3, "b", self.runner()), 1)
        self.assertEqual(self.calls, [])


@unittest.skipUnless(os.path.exists(IMPORT_TOOL), "tools/ not in this image")
class Import(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("import_data_branch", IMPORT_TOOL)
        self.tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.tool)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.src = tmp.name
        for rel in ("state/a.bin", "meta/days.json", "public/fleet.json"):
            write(self.src, rel, rel)
        self.s3 = FakeS3()

    def test_copies_state_and_optionally_publishes(self):
        self.tool.run(self.s3, "b", self.src)
        self.assertIn("state/state/a.bin", self.s3.objects)
        self.assertIn("state/meta/days.json", self.s3.objects)
        self.assertFalse(any(k.startswith("public/") for k in self.s3.objects))
        self.tool.run(self.s3, "b", self.src, publish="public/", force=True)
        self.assertEqual(self.s3.uploads[-1], "public/publish.json")

    def test_refuses_to_overwrite_state_without_force(self):
        self.s3.objects["state/meta/days.json"] = b"{}"
        with self.assertRaises(SystemExit):
            self.tool.run(self.s3, "b", self.src)
        self.assertEqual(self.s3.objects["state/meta/days.json"], b"{}")


if __name__ == "__main__":
    unittest.main()
