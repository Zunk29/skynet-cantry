"""The production SPA must preserve deep links and never hide API failures."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import FastAPI
from fastapi.testclient import TestClient

from skynet_llm.signal.spa import mount_frontend


class SignalSPATests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / "index.html").write_text("<h1>Signal</h1>", encoding="utf-8")
        (self.root / "assets").mkdir()
        (self.root / "assets" / "app.js").write_text("void 0;", encoding="utf-8")
        self.app = FastAPI()

        @self.app.get("/api/v2/health")
        def health():
            return {"status": "ok"}

        mount_frontend(self.app, self.root)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    def test_deep_link_returns_frontend(self):
        response = self.client.get("/supervisor/locations/23?dialogue=188")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.text, "<h1>Signal</h1>")

    def test_registered_api_is_not_shadowed(self):
        response = self.client.get("/api/v2/health")
        self.assertEqual(response.json(), {"status": "ok"})

    def test_missing_api_and_assets_do_not_return_html(self):
        for path in ["/api", "/api/v2/not-found", "/assets/missing.js"]:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 404)
                self.assertNotIn("<h1>Signal</h1>", response.text)

    def test_assets_keep_their_content_type(self):
        response = self.client.get("/assets/app.js")
        self.assertEqual(response.status_code, 200)
        self.assertIn("javascript", response.headers["content-type"])

    def test_custom_404_does_not_break_deep_links_or_api_errors(self):
        (self.root / "404.html").write_text("<h1>Static error</h1>", encoding="utf-8")
        response = self.client.get("/manager")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.text, "<h1>Signal</h1>")
        for path in ["/api", "/api/v2/not-found"]:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 404)
                self.assertIn("application/json", response.headers["content-type"])
                self.assertNotIn("Static error", response.text)

    def test_missing_build_is_explicit(self):
        with self.assertRaisesRegex(ValueError, "Сборка интерфейса"):
            mount_frontend(FastAPI(), self.root / "missing")

    def test_outside_file_is_not_served(self):
        (self.root / "secret.txt").write_text("not-an-asset", encoding="utf-8")
        response = self.client.get("/assets/%2e%2e/%2e%2e/secret.txt")
        self.assertEqual(response.status_code, 404)
        self.assertNotIn("not-an-asset", response.text)
