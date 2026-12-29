"""Regression tests for the local API's CSRF/CORS hardening.

The dashboard is same-origin, so the API should never advertise wildcard CORS and
should require a per-session token header on every state-changing request.
"""

import json
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from bridge.db import init_db, seed_default_instruments
from bridge.server import BridgeAPIHandler
import http.server


class CsrfProtectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = TemporaryDirectory()
        cls.db = Path(cls.tmp.name) / "test.db"
        init_db(cls.db)
        seed_default_instruments(cls.db)
        BridgeAPIHandler.db_path = cls.db

        cls.httpd = http.server.HTTPServer(("127.0.0.1", 0), BridgeAPIHandler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=5)
        cls.tmp.cleanup()

    def request(self, method, path, body=None, token=None, origin=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data, method=method
        )
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if token is not None:
            req.add_header("X-CSRF-Token", token)
        if origin is not None:
            req.add_header("Origin", origin)
        try:
            # Test client only: hardcoded 127.0.0.1 test server, no user-controlled URL.
            # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as exc:
            body = exc.read()
            exc.close()
            return exc.code, exc.headers, body

    def test_csrf_token_is_same_origin_only(self):
        status, headers, body = self.request("GET", "/api/csrf-token")
        self.assertEqual(status, 200)
        token = json.loads(body)["token"]
        self.assertEqual(len(token), 64)
        self.assertIsNone(headers.get("Access-Control-Allow-Origin"))

    def test_post_without_token_is_rejected(self):
        status, headers, body = self.request(
            "POST", "/api/instruments", {"name": "No Token Instrument"}
        )
        self.assertEqual(status, 403)
        self.assertIn("CSRF", json.loads(body)["error"])
        self.assertIsNone(headers.get("Access-Control-Allow-Origin"))

    def test_post_with_wrong_token_is_rejected(self):
        status, _, body = self.request(
            "POST",
            "/api/instruments",
            {"name": "Wrong Token Instrument"},
            token="0" * 64,
        )
        self.assertEqual(status, 403)
        self.assertIn("CSRF", json.loads(body)["error"])

    def test_post_with_valid_token_succeeds(self):
        status, headers, body = self.request(
            "GET",
            "/api/csrf-token",
        )
        token = json.loads(body)["token"]
        status, headers, body = self.request(
            "POST",
            "/api/instruments",
            {
                "name": "Test Instrument",
                "category": "Test",
                "location": "Lab",
                "hourly_rate": 100.0,
                "min_booking_minutes": 30,
                "requires_training": False,
                "min_training_level": "Basic",
                "status": "Available",
            },
            token=token,
        )
        self.assertEqual(status, 201)
        self.assertEqual(json.loads(body)["name"], "Test Instrument")
        self.assertIsNone(headers.get("Access-Control-Allow-Origin"))

    def test_reads_do_not_require_token(self):
        status, headers, body = self.request("GET", "/api/stats")
        self.assertEqual(status, 200)
        self.assertIn("total_companies", json.loads(body))
        self.assertIsNone(headers.get("Access-Control-Allow-Origin"))

    def test_preflight_from_foreign_origin_is_not_approved(self):
        status, headers, _ = self.request(
            "OPTIONS", "/api/instruments", origin="https://evil.example"
        )
        self.assertEqual(status, 200)
        self.assertIsNone(headers.get("Access-Control-Allow-Origin"))
        self.assertNotEqual(headers.get("Access-Control-Allow-Origin"), "*")


if __name__ == "__main__":
    unittest.main()