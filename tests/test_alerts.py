"""SML-11: landing alerts people sign up for on the site."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from debrief import alerts, notify
from tests.test_bucket import FakeS3

try:
    from fastapi import HTTPException
    from server import app as srv
except ImportError:
    srv = None


class Store(unittest.TestCase):
    def setUp(self):
        self.s3 = FakeS3()

    def test_email_check(self):
        self.assertEqual(alerts.clean_email("  Pilot@Example.COM "), "pilot@example.com")
        for bad in ("", "no-at", "a@b", "a b@c.com", "a@c.com\nBcc: x@y.com", "x" * 250 + "@c.com"):
            self.assertIsNone(alerts.clean_email(bad), bad)

    def test_signup_confirm_unsubscribe(self):
        t = alerts.signup(self.s3, "b", "N623EB", "sf50-1", "a@x.com", now=1000)
        self.assertEqual(alerts.subscriptions(self.s3, "b"), [])  # nothing until confirmed
        sub = alerts.confirm(self.s3, "b", t, now=2000)
        self.assertEqual((sub["tail"], sub["email"]), ("N623EB", "a@x.com"))
        self.assertEqual(alerts.confirm(self.s3, "b", t, now=3000)["tail"], "N623EB")  # twice is fine
        self.assertEqual([s["token"] for s in alerts.subscriptions(self.s3, "b")], [t])
        self.assertIsNone(alerts.signup(self.s3, "b", "N623EB", "sf50-1", "a@x.com"))  # already on
        self.assertEqual(alerts.unsubscribe(self.s3, "b", t)["tail"], "N623EB")
        self.assertEqual(alerts.subscriptions(self.s3, "b"), [])
        self.assertIsNone(alerts.unsubscribe(self.s3, "b", t))

    def test_expired_and_bad_tokens(self):
        t = alerts.signup(self.s3, "b", "N1", "sf50-1", "a@x.com", now=0)
        self.assertIsNone(alerts.confirm(self.s3, "b", t, now=alerts.PENDING_S + 1))
        self.assertEqual(alerts.subscriptions(self.s3, "b"), [])
        for bad in ("", "../state/meta/key", "short"):
            self.assertIsNone(alerts.confirm(self.s3, "b", bad))
            self.assertIsNone(alerts.unsubscribe(self.s3, "b", bad))

    def test_notify_reads_confirmed_signups_with_their_own_link(self):
        t = alerts.signup(self.s3, "b", "N623EB", "sf50-1", "a@x.com")
        alerts.confirm(self.s3, "b", t)
        with mock.patch.object(notify.bucket, "configured", return_value=True), \
                mock.patch.object(notify.bucket, "client", return_value=(self.s3, "b")):
            subs = notify.site_subscribers()
        self.assertEqual(len(subs), 1)
        self.assertEqual((subs[0]["tail"], subs[0]["to"], subs[0]["key"]), ("N623EB", ["a@x.com"], "sub:" + t))
        self.assertTrue(subs[0]["unsub"].endswith("/api/alerts/unsubscribe?t=" + t))


@unittest.skipIf(srv is None, "fastapi not installed")
class Server(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name)
        (out / "SF50").mkdir()
        (out / "SF50" / "index.json").write_text(json.dumps({"aircraft": [
            {"pid": "sf50-1", "tail": "N623EB", "restricted": False},
            {"pid": "sf50-2", "restricted": True}]}))
        self.s3 = FakeS3()
        self.sent = []
        patches = [mock.patch.object(srv, "OUT_DIR", out), mock.patch.object(srv, "_store", {"s3": (self.s3, "b")}),
                   mock.patch.object(srv, "_catalog", {}),
                   mock.patch.object(srv, "_hits", srv.defaultdict(srv.deque)),
                   mock.patch.object(srv.bucket, "configured", return_value=True),
                   mock.patch.object(srv.mail, "config", return_value={"live": True}),
                   mock.patch.object(srv.mail, "send", side_effect=lambda parts, to, cfg: self.sent.append((parts, to)))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def post(self, ac, email, ip="1.2.3.4"):
        return srv.alerts_signup(srv.Signup(ac=ac, email=email), SimpleNamespace(client=SimpleNamespace(host=ip)))

    def status(self, ac, email, ip="1.2.3.4"):
        with self.assertRaises(HTTPException) as cm:
            self.post(ac, email, ip)
        return cm.exception.status_code

    def test_signup_sends_one_confirmation_then_confirm_page(self):
        self.assertEqual(self.post("n623eb", "A@x.com")["tail"], "N623EB")
        (parts, to), = self.sent
        self.assertEqual(to, ["a@x.com"])
        token = parts["text"].split("?t=")[1].split()[0]
        page = srv.alerts_confirm(token)
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Alerts on for N623EB", page.body)
        self.post("N623EB", "a@x.com", ip="5.6.7.8")  # already subscribed: same answer, no email
        self.assertEqual(len(self.sent), 1)
        self.assertIn(b"Unsubscribed", srv.alerts_unsubscribe(token).body)

    def test_refuses_bad_input_restricted_and_unknown_aircraft(self):
        self.assertEqual(self.status("N623EB", "not an email"), 400)
        self.assertEqual(self.status("sf50-2", "a@x.com"), 404)
        self.assertEqual(self.status("N999ZZ", "a@x.com"), 404)
        self.assertEqual(self.sent, [])

    def test_rate_limits(self):
        for i in range(srv.IP_LIMIT):
            self.post("N623EB", f"p{i}@x.com")
        self.assertEqual(self.status("N623EB", "late@x.com"), 429)
        for i in range(srv.EMAIL_LIMIT):
            self.post("N623EB", "same@x.com", ip=f"10.0.0.{i}")
        self.assertEqual(self.status("N623EB", "same@x.com", ip="10.0.0.99"), 429)

    def test_owner_hears_about_confirm_and_unsubscribe_once(self):
        with mock.patch.dict(os.environ, {"SML_OWNER_EMAIL": "owner@x.com"}):
            self.post("N623EB", "a@x.com")
            token = self.sent[0][0]["text"].split("?t=")[1].split()[0]
            srv.alerts_confirm(token)
            srv.alerts_confirm(token)  # a second click sends nothing new
            srv.alerts_unsubscribe(token)
            srv.alerts_unsubscribe(token)
        owner = [(p["subject"], p["text"]) for p, to in self.sent if to == ["owner@x.com"]]
        self.assertEqual(len(owner), 2)
        self.assertIn("a@x.com signed up for N623EB", owner[0][0])
        self.assertIn("signups now: 1", owner[0][1])
        self.assertIn("unsubscribed from N623EB", owner[1][0])
        self.assertIn("signups now: 0", owner[1][1])

    def test_no_owner_email_without_the_variable_or_for_a_pending_signup(self):
        with mock.patch.dict(os.environ, {"SML_OWNER_EMAIL": ""}):
            self.post("N623EB", "a@x.com")
            srv.alerts_confirm(self.sent[0][0]["text"].split("?t=")[1].split()[0])
        with mock.patch.dict(os.environ, {"SML_OWNER_EMAIL": "owner@x.com"}):
            self.post("N623EB", "b@x.com")
            srv.alerts_unsubscribe(self.sent[-1][0]["text"].split("?t=")[1].split()[0])  # never confirmed
        self.assertFalse(any(to == ["owner@x.com"] for _, to in self.sent))

    def test_unknown_links(self):
        self.assertEqual(srv.alerts_confirm("nope").status_code, 404)
        self.assertIn(b"Already unsubscribed", srv.alerts_unsubscribe("nope").body)


if __name__ == "__main__":
    unittest.main()
