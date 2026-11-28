"""Regression checks for the local trust boundary and model response guardrails."""

import json
import unittest
from http.client import HTTPConnection
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from test_integration import ScriptedTransport, consultation_review, routing

from skynet_llm import analyze_txt
from skynet_llm.guardrails import MAX_REPLIES, MAX_TRANSCRIPT_BYTES
from skynet_llm.transport import (
    MAX_MODEL_ANSWER,
    CodexTransport,
    ModelSecurityError,
    decode_output,
)
from skynet_llm.viewer import ViewerServer


def json_lines(*items):
    return "\n".join(map(json.dumps, items))


class AgentGuardrailTests(unittest.TestCase):
    def analyze(self, text, model):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "visit.txt"
            path.write_text(text, encoding="utf-8", newline="")
            return analyze_txt(path, transport=model)

    def test_input_limits_stop_before_inference(self):
        cases = (
            ("Клиент: " + "x" * MAX_TRANSCRIPT_BYTES, "КиБ"),
            ("Клиент: Вопрос\n" * (MAX_REPLIES + 1), "реплик"),
            ("Клиент: Вопрос\x00", "управляющие символы"),
        )
        for text, message in cases:
            with self.subTest(message=message):
                model = ScriptedTransport()
                with self.assertRaisesRegex(ValueError, message):
                    self.analyze(text, model)
                self.assertEqual(model.calls, [])

    def test_tool_event_is_rejected_before_turn_completion(self):
        event = {"type": "item.started", "item": {"type": "command_execution"}}
        with self.assertRaises(ModelSecurityError):
            decode_output(json_lines(event), elapsed=1, returncode=1)

    @patch("skynet_llm.transport.shutil.which", return_value="codex")
    @patch("skynet_llm.transport.subprocess.run")
    def test_codex_runs_with_restricted_capabilities(self, run, _which):
        run.return_value = CompletedProcess(
            "codex",
            0,
            json_lines(
                {
                    "type": "item.completed",
                    "item": {"type": "agent_message", "text": "{}"},
                },
                {"type": "turn.completed"},
            ),
        )
        transcript = "Фраза посетителя для теста доставки данных"
        CodexTransport().complete("Проверь исход", {"transcript": transcript})
        (command,) = run.call_args.args
        self.assertEqual(command[command.index("-s") + 1], "read-only")
        self.assertEqual(command[command.index("-a") + 1], "never")
        for flag in (
            'web_search="disabled"',
            "mcp_servers={}",
            "--ignore-user-config",
            "--ephemeral",
        ):
            self.assertIn(flag, command)
        for feature in ("shell_tool", "unified_exec", "plugins", "multi_agent"):
            self.assertEqual(command[command.index(feature) - 1], "--disable")
        self.assertNotIn(transcript, " ".join(command))
        self.assertIn(transcript, run.call_args.kwargs["input"])

    def test_oversized_answer_is_rejected_and_warnings_are_redacted(self):
        completed = {
            "type": "turn.completed",
            "usage": {"input_tokens": 42, "diagnostic": "PRIVATE_TEST_MARKER"},
        }
        warning = {
            "type": "item.completed",
            "item": {"type": "error", "message": "PRIVATE_TEST_MARKER"},
        }
        answer = {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": "{}"},
        }
        result = decode_output(json_lines(warning, answer, completed), elapsed=1)
        self.assertEqual(result.telemetry["cli_warning_count"], 1)
        self.assertEqual(result.telemetry["usage"], {"input_tokens": 42})
        self.assertNotIn("PRIVATE_TEST_MARKER", json.dumps(result.telemetry))
        answer["item"]["text"] = "x" * (MAX_MODEL_ANSWER + 1)
        with self.assertRaises(ModelSecurityError):
            decode_output(json_lines(answer, completed), elapsed=1)

    def test_blocked_route_stops_inference(self):
        model = ScriptedTransport(ModelSecurityError("Unexpected model action"))
        result = self.analyze("Клиент: Можно узнать условия?", model)
        self.assertEqual(result["result"]["status"], "needs_review")
        self.assertTrue(result["audit"]["route"]["security_blocked"])
        self.assertEqual(len(model.calls), 1)
        self.assertIsNone(result["result"]["routing"])

    def test_blocked_dispute_stops_remaining_checks(self):
        decision = routing("not_submitted", ["R002"], outcome="considering")
        review = consultation_review()
        review["routing_conflict"] = {
            "text": "Спорное обещание",
            "evidence_ids": ["R001"],
        }
        review["offers"] = [
            {
                "tariff_as_spoken": "Месячный",
                "speed_as_spoken": None,
                "period_as_spoken": None,
                "is_alternative": False,
                "amounts": [],
                "evidence_ids": ["R001"],
            }
        ]
        model = ScriptedTransport(
            decision, review, ModelSecurityError("Unexpected model action")
        )
        result = self.analyze("Менеджер: Уточню условия.\nКлиент: Пока подумаю.", model)
        self.assertEqual(len(model.calls), 3)
        self.assertTrue(result["audit"]["routing_dispute"]["security_blocked"])
        self.assertEqual(result["result"]["status"], "needs_review")
        self.assertIsNone(result["result"]["review"])
        self.assertEqual(result["result"]["routing"], decision)

    def test_repair_does_not_echo_rejected_model_values(self):
        valid = routing("unclear", [], reason="ambiguous")
        invalid = {**valid, "PRIVATE_TEST_MARKER": "rejected"}
        model = ScriptedTransport(invalid, valid)
        result = self.analyze("Клиент: Можно узнать условия?", model)
        repair = model.calls[1][1]["repair"]
        self.assertEqual(list(repair), ["errors"])
        self.assertIn("extra_forbidden", repair["errors"])
        self.assertNotIn("PRIVATE_TEST_MARKER", json.dumps(repair))
        self.assertNotIn("PRIVATE_TEST_MARKER", json.dumps(result["audit"]))


class ViewerGuardrailTests(unittest.TestCase):
    def setUp(self):
        self.server = ViewerServer(0)
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, path, *, model_data=None, headers=None):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            method = "GET" if model_data is None else "POST"
            body = None if model_data is None else json.dumps(model_data).encode()
            request_headers = (
                {} if body is None else {"Content-Type": "application/json"}
            )
            connection.request(
                method, path, body=body, headers={**request_headers, **(headers or {})}
            )
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def test_viewer_serves_assets_under_strict_csp(self):
        status, headers, body = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn(b'src="/citations.js"', body)
        self.assertNotIn("unsafe-inline", headers["Content-Security-Policy"])
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["Cross-Origin-Resource-Policy"], "same-origin")
        self.assertEqual(
            self.request("/citations.js")[1]["Content-Type"],
            "text/javascript; charset=utf-8",
        )
        self.assertEqual(
            self.request("/citations.css")[1]["Content-Type"], "text/css; charset=utf-8"
        )

    @patch("skynet_llm.viewer.analyze_txt")
    def test_viewer_checks_address_origin_request_and_concurrency(self, analyze):
        data = {"text": "Клиент: Добрый день.", "source_coverage": "excerpt"}
        self.assertEqual(
            self.request("/api/health", headers={"Host": "example.test"})[0], 403
        )
        self.assertEqual(
            self.request(
                "/api/analyze",
                model_data=data,
                headers={"Origin": "http://example.test"},
            )[0],
            403,
        )
        invalid = dict(data, PRIVATE_TEST_MARKER=True)
        status, _, body = self.request("/api/analyze", model_data=invalid)
        self.assertEqual(status, 400)
        self.assertNotIn(b"PRIVATE_TEST_MARKER", body)
        too_long = dict(data, text="x" * (MAX_TRANSCRIPT_BYTES + 1))
        self.assertEqual(self.request("/api/analyze", model_data=too_long)[0], 413)
        with self.server.analyses, self.server.analyses:
            self.assertEqual(self.request("/api/analyze", model_data=data)[0], 429)
        analyze.assert_not_called()
        analyze.return_value = {"ok": True}
        status, _, body = self.request("/api/analyze", model_data=data)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"ok": True})
        self.assertEqual(analyze.call_args.kwargs["source_coverage"], "excerpt")


if __name__ == "__main__":
    unittest.main()
