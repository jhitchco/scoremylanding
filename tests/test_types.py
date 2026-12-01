"""SML-7: more aircraft types: FAA matching, type lists, raw-track pruning."""

import os
import tempfile
import unittest

from debrief import aircraft, collect
from debrief.fleet import _matches


class Match(unittest.TestCase):
    def test_types_match_the_registry_rows_they_should(self):
        yes = [("SF50", "CIRRUS DESIGN CORP", "SF50"), ("SR20", "CIRRUS DESIGN CORP", "SR20"),
               ("SR22", "CIRRUS DESIGN CORP", "SR22"), ("SR22T", "CIRRUS DESIGN CORP", "SR22T"),
               ("PC12", "PILATUS AIRCRAFT LTD", "PC-12/47E"), ("PC12", "PILATUS", "PC-12"),
               ("TBM", "SOCATA", "TBM 700"), ("TBM", "DAHER AIRCRAFT SAS", "TBM 700"),
               ("TBM", "EADS SOCATA", "TBM700N"), ("TBM", "SOCATA", "TBM-700 C2")]
        for t, mfr, model in yes:
            self.assertTrue(_matches(t, mfr, model), (t, mfr, model))

    def test_and_not_the_ones_they_should_not(self):
        no = [("SR22", "CIRRUS DESIGN CORP", "SR22T"), ("SR20", "SIX CHUTER", "SR2"),
              ("SR22", "MURPHY AIRCRAFT MFG LTD", "SR2500"), ("TBM", "GRUMMAN", "TBM-3E"),
              ("TBM", "TROY BUILT MODELS", "TBM UAV-3"), ("PC12", "PILATUS", "PC-24")]
        for t, mfr, model in no:
            self.assertFalse(_matches(t, mfr, model), (t, mfr, model))

    def test_other_models_match_exactly(self):
        self.assertTrue(_matches("C172", "CESSNA", "C172"))
        self.assertFalse(_matches("C172", "CESSNA", "172S"))

    def test_types_arg_and_info(self):
        self.assertEqual(aircraft.types_arg(" sr20, SR22 ,,pc12"), ["SR20", "SR22", "PC12"])
        for t in aircraft.SCORED:
            self.assertTrue(aircraft.info(t)["known"], t)
            self.assertTrue(aircraft.info(t)["desc"], t)


class Prune(unittest.TestCase):
    def test_a_day_goes_once_it_and_the_next_are_scored(self):
        with tempfile.TemporaryDirectory() as raw:
            for day in ("2026-09-01", "2026-09-02", "2026-09-03"):
                for hex_ in ("a1", "b2"):
                    os.makedirs(os.path.join(raw, hex_), exist_ok=True)
                    open(os.path.join(raw, hex_, day + ".json"), "w").close()
                os.makedirs(os.path.join(raw, "_done"), exist_ok=True)
                open(os.path.join(raw, "_done", day), "w").close()
            done = {"2026-09-01": {}, "2026-09-02": {}, "2026-09-03": {}}
            self.assertEqual(collect.prune_raw(raw, done), 2)
            self.assertEqual(sorted(os.listdir(os.path.join(raw, "a1"))), ["2026-09-03.json"])
            self.assertEqual(os.listdir(os.path.join(raw, "_done")), ["2026-09-03"])
            self.assertEqual(collect.prune_raw(os.path.join(raw, "nothing"), done), 0)


if __name__ == "__main__":
    unittest.main()
