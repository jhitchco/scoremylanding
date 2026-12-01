import datetime as dt
import os
import tempfile
import unittest
from unittest import mock

from debrief import weather

HEAD = "station,valid,drct,sknt,gust,tmpf,vsby,skyc1,skyl1,skyc2,skyl2,skyc3,skyl3,metar\n"


def row(valid, drct):
    return f"ASH,{valid},{drct},10,M,50,10,BKN,1200,M,M,M,M,KASH {drct}10KT\n"


def ts(s):
    return dt.datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=dt.timezone.utc).timestamp()


class StationDay(unittest.TestCase):
    def setUp(self):
        weather._DAYS.clear()
        self.cache = tempfile.mkdtemp()
        self.days = {
            "2026-11-28": HEAD + row("2026-11-28 23:35", 270),
            "2026-11-29": HEAD + row("2026-11-29 00:35", 280) + row("2026-11-29 12:55", 300) + row("2026-11-29 13:55", 310),
        }
        self.calls = []

        def fake(url, path, keep=True):
            q = dict(p.split("=", 1) for p in url.split("?", 1)[1].split("&"))
            d = f"{int(q['year1']):04d}-{int(q['month1']):02d}-{int(q['day1']):02d}"
            self.calls.append(d)
            return self.days.get(d, HEAD)

        p = mock.patch.object(weather, "_get", side_effect=fake)
        p.start()
        self.addCleanup(p.stop)

    def test_one_request_per_station_day(self):
        a = weather.metar(self.cache, "KASH", ts("2026-11-29 13:00"))
        b = weather.metar(self.cache, "KASH", ts("2026-11-29 14:00"))
        self.assertEqual((a["dir"], b["dir"]), (300, 310))
        self.assertEqual(self.calls, ["2026-11-29"])

    def test_report_just_after_counts(self):
        self.assertEqual(weather.metar(self.cache, "KASH", ts("2026-11-29 13:51"))["dir"], 310)

    def test_previous_day_after_midnight(self):
        m = weather.metar(self.cache, "KASH", ts("2026-11-29 00:20"))
        self.assertEqual(m["dir"], 270)
        self.assertEqual(self.calls, ["2026-11-29", "2026-11-28"])

    def test_too_old_is_none(self):
        self.assertIsNone(weather.metar(self.cache, "KASH", ts("2026-11-29 10:00")))


class Get(unittest.TestCase):
    def test_recent_day_not_kept(self):
        cache = tempfile.mkdtemp()
        path = os.path.join(cache, "x", "a.csv")
        resp = mock.MagicMock()
        resp.__enter__.return_value.read.return_value = b"text"
        with mock.patch("urllib.request.urlopen", return_value=resp):
            self.assertEqual(weather._get("http://x", path, keep=False), "text")
            self.assertFalse(os.path.exists(path))
            self.assertEqual(weather._get("http://x", path), "text")
            self.assertTrue(os.path.exists(path))
            self.assertEqual(os.listdir(os.path.dirname(path)), ["a.csv"])


if __name__ == "__main__":
    unittest.main()
