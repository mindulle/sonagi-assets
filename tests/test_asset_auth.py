"""Regression tests for Asset Hub API and browser authentication."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

import pytest

pytest.importorskip("fastapi", reason="Asset Hub runtime dependencies are not installed in the minimal CI test job")
pytest.importorskip("httpx", reason="FastAPI TestClient requires httpx")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_tmp = tempfile.TemporaryDirectory()
os.environ["ASSETS_API_KEY"] = "test-secret-key"
os.environ["DB_PATH"] = str(Path(_tmp.name) / "asset_hub.db")
os.environ["GALLERY_LIBRARY_PATH"] = str(Path(_tmp.name) / "library")

from fastapi.testclient import TestClient  # noqa: E402

import asset_hub_app  # noqa: E402


class AssetAuthTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(asset_hub_app.app, base_url="https://testserver", follow_redirects=False)

    def test_api_and_sensitive_endpoints_require_auth(self) -> None:
        requests = (
            ("GET", "/api/items"),
            ("DELETE", "/api/items/not-found"),
            ("GET", "/api/prefs"),
            ("GET", "/api/image/missing/thumbnail"),
            ("GET", "/mcp/sse"),
            ("POST", "/mcp/messages"),
        )
        for method, path in requests:
            with self.subTest(method=method, path=path):
                response = self.client.request(method, path)
                self.assertEqual(response.status_code, 401)

    def test_api_key_header_and_restricted_query_token(self) -> None:
        self.assertEqual(self.client.get("/api/items", headers={"X-Api-Key": "test-secret-key"}).status_code, 200)
        self.assertEqual(self.client.get("/api/image/missing/thumbnail?token=test-secret-key").status_code, 404)
        self.assertEqual(self.client.get("/api/items?token=test-secret-key").status_code, 401)
        self.assertEqual(self.client.post("/mcp/messages?token=test-secret-key").status_code, 401)

    def test_login_session_and_logout(self) -> None:
        self.assertEqual(self.client.get("/").status_code, 303)
        response = self.client.post("/login", data={"api_key": "test-secret-key"}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        cookie = response.headers["set-cookie"]
        self.assertIn("httponly", cookie.lower())
        self.assertIn("secure", cookie.lower())
        self.assertEqual(self.client.get("/api/items").status_code, 200)
        self.assertEqual(self.client.post("/logout", follow_redirects=False).status_code, 303)
        self.assertEqual(self.client.get("/api/items").status_code, 401)

    def test_login_rejects_invalid_key_and_cors_is_allowlisted(self) -> None:
        self.assertEqual(self.client.post("/login", data={"api_key": "wrong"}).status_code, 401)
        allowed = self.client.options(
            "/api/items",
            headers={
                "Origin": "https://draw.sonagi.space",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Private-Network": "true",
            },
        )
        self.assertEqual(allowed.headers.get("access-control-allow-origin"), "https://draw.sonagi.space")
        self.assertEqual(allowed.headers.get("access-control-allow-private-network"), "true")
        denied = self.client.options(
            "/api/items",
            headers={"Origin": "https://attacker.example", "Access-Control-Request-Method": "GET"},
        )
        self.assertNotIn("access-control-allow-origin", denied.headers)


if __name__ == "__main__":
    unittest.main()
