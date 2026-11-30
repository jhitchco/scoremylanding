"""SML-14: landing permalinks are served the page; files and APIs are not caught."""

import unittest

try:
    from server import app as srv
except ImportError:
    srv = None


@unittest.skipIf(srv is None, "fastapi not installed")
class Permalinks(unittest.TestCase):
    def test_paths_that_serve_the_page(self):
        for p in ("/N31SF", "/n31sf/", "/N31SF/2026-11-28/KCHA-20", "/N31SF/2026-11-28/KCHA-02L-2",
                  "/N31SF/2026-11-28/KCHA-20-ga", "/sf50-1a2b3c4d", "/sf50-1a2b3c4d/2026-11-28/1"):
            self.assertTrue(srv.PERMALINK.match(p), p)

    def test_files_and_apis_are_left_alone(self):
        for p in ("/", "/style.css", "/app.js", "/index.html", "/data/index.json", "/api/health",
                  "/api/alerts/confirm", "/N31SF/../data", "/N31SF/2026-11-28/KCHA 20", "/favicon.ico"):
            self.assertFalse(srv.PERMALINK.match(p), p)


if __name__ == "__main__":
    unittest.main()
