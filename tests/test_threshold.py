import unittest

from debrief.analyze import _threshold


def row(t, x, c, hat, trkdev, ias=100):
    return {"t": t, "x": x, "c": c, "hat": hat, "trkdev": trkdev, "ias": ias, "gs": ias, "vs": -700, "r": abs(x)}


class Threshold(unittest.TestCase):
    def test_straight_in_crossing(self):
        rows = [row(-40, 1.0, 20, 330, 2), row(-20, 0.3, 10, 110, 1), row(-10, 0.05, 5, 55, 1), row(-6, -0.05, 0, 30, 0)]
        thr = _threshold(rows)
        self.assertAlmostEqual(thr["hat"], 42.5)
        self.assertEqual(thr["x"], 0.0)

    def test_no_crossing_invented_across_a_gap(self):
        # N243WT at KEZF 24, Nov 29: over the field past the threshold, then the base turn,
        # last seen on short final. Within 1,500 ft of the centerline the old code joined a
        # point past the runway to one on base and found a "crossing" at 657 ft.
        rows = [row(-120, -0.5, -200, 1000, 10, 150), row(-110, -0.9, -3000, 1000, 100, 150),
                row(-60, 2.0, -6000, 900, 170, 120), row(-30, 0.97, -1400, 565, 81),
                row(-20, 0.89, -739, 500, 49), row(-5, 0.64, -96, 315, 26)]
        self.assertIsNone(_threshold(rows))

    def test_crossing_away_from_the_runway_heading_ignored(self):
        rows = [row(-10, 0.1, 400, 600, 170), row(-5, -0.1, 400, 600, 170)]
        self.assertIsNone(_threshold(rows))

    def test_far_apart_points_ignored(self):
        rows = [row(-90, 0.4, 0, 200, 0), row(-10, -0.4, 0, 0, 0)]
        self.assertIsNone(_threshold(rows))


if __name__ == "__main__":
    unittest.main()
