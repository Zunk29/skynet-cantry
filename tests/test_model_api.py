"""Exercise model configuration and the HTTP contract through public entry points."""

import json
import os
import unittest
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch
from urllib.request import Request, urlopen

from test_integration import VISIT, checklist_review, consultation_review, routing

from skynet_llm.cli import main
from skynet_llm.transport import CodexTransport, configured_transport
from skynet_llm.viewer import Handler


class ModelApiTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.root = Path(directory)
        self.enterContext(
            patch("skynet_llm.transport.Path.cwd", return_value=self.root)
        )
        self.enterContext(patch.dict(os.environ, {"NO_PROXY": "127.0.0.1"}, clear=True))
        self.answers = deque()
        self.calls = []
        self.txt = self.root / "visit.txt"
        self.txt.write_text(VISIT, encoding="utf-8")

    def start_server(self, handler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def test_codex_model_reads_dotenv_and_process_environment(self):
        (self.root / ".env").write_text(
            "SKYNET_CODEX_MODEL=custom-codex\n", encoding="utf-8"
        )
        transport = configured_transport()
        self.assertIsInstance(transport, CodexTransport)
        self.assertEqual(transport.model_id, "custom-codex")
        with patch.dict(os.environ, {"SKYNET_CODEX_MODEL": "process-model"}):
            self.assertEqual(configured_transport().model_id, "process-model")

    def configure_provider(self):
        calls, answers = self.calls, self.answers

        class Provider(BaseHTTPRequestHandler):
            def do_POST(self):
                size = int(self.headers["Content-Length"])
                calls.append(
                    (
                        self.path,
                        self.headers["Authorization"],
                        json.loads(self.rfile.read(size)),
                    )
                )
                status, payload = answers.popleft()
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        self.base_url = self.start_server(Provider) + "/api/v1/"

    def set_key(self, key):
        (self.root / ".env").write_text(
            f"LLM_BASE_URL={self.base_url}\nLLM_MODEL=demo-model\nLLM_API_KEY={key}\n",
            encoding="utf-8-sig",
        )

    def respond(self, model_output):
        self.answers.append(
            (
                200,
                {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(model_output, ensure_ascii=False)
                            }
                        }
                    ]
                },
            )
        )

    def run_cli(self):
        output = self.root / "result.json"
        self.assertEqual(
            main(
                [
                    str(self.txt),
                    "--source-coverage",
                    "complete",
                    "--output",
                    str(output),
                ]
            ),
            0,
        )
        return json.loads(output.read_text(encoding="utf-8"))

    def test_cli_and_viewer_share_model_config_and_reread_key(self):
        self.configure_provider()
        self.set_key("first-test-key")
        self.respond(routing("submitted", ["R003"], application_reference="DEMO-1"))
        self.respond(checklist_review())
        card = self.run_cli()["result"]
        self.assertEqual(card["status"], "reviewed")
        self.assertEqual(card["model_id"], "demo-model")

        self.set_key("rotated-test-key")
        self.respond(routing("not_submitted", ["R002"], outcome="considering"))
        self.respond(consultation_review())
        viewer_url = self.start_server(Handler)
        request = Request(
            f"{viewer_url}/api/analyze",
            data=json.dumps({"text": VISIT, "source_coverage": "complete"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urlopen(request, timeout=10) as response:
            self.assertEqual(json.load(response)["result"]["status"], "reviewed")

        self.assertEqual(
            [authorization for _, authorization, _ in self.calls],
            [
                "Bearer first-test-key",
                "Bearer first-test-key",
                "Bearer rotated-test-key",
                "Bearer rotated-test-key",
            ],
        )
        for path, _, body in self.calls:
            self.assertEqual(path, "/api/v1/chat/completions")
            self.assertEqual(body["model"], "demo-model")
            self.assertEqual(
                len(
                    json.loads(body["messages"][1]["content"])["transcript"]["replies"]
                ),
                3,
            )

    def test_http_401_stops_without_leaking_provider_error(self):
        self.configure_provider()
        self.set_key("test-key")
        self.answers.append((401, {"error": "secret echoed by provider: test-key"}))
        result = self.run_cli()
        self.assertEqual(result["result"]["status"], "needs_review")
        self.assertEqual(len(self.calls), 1)
        self.assertIn("HTTP 401", result["audit"]["route"]["errors"][0])
        self.assertNotIn("test-key", json.dumps(result))

    def test_empty_settings_preserve_default_but_partial_settings_fail(self):
        self.assertIsInstance(configured_transport(), CodexTransport)
        (self.root / ".env").write_text("LLM_MODEL=demo-model\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "LLM_BASE_URL, LLM_API_KEY"):
            configured_transport()
