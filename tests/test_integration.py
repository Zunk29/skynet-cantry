"""Deterministic tests of the public TXT entry point and its bundled assets."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from pydantic import ValidationError

from skynet_llm import analyze_txt
from skynet_llm.agent import load_checklist, parse_consultation
from skynet_llm.presentation import TxtAnalysis
from skynet_llm.shift import summarize
from skynet_llm.transport import Completion, ModelTransportError, decode_output
from skynet_llm.viewer import load_examples

VISIT = (
    "Менеджер: Могу предложить месячный тариф.\n"
    "Клиент: Видел годовой тариф, но пока подумаю.\n"
    "Менеджер: Заявка зарегистрирована, номер DEMO-1.\n"
)


class ScriptedTransport:
    model_id = "scripted"

    def __init__(self, *answers):
        self.answers = iter(answers)
        self.calls = []

    def complete(self, instructions, data):
        self.calls.append((instructions, data))
        answer = next(self.answers)
        if isinstance(answer, Exception):
            raise answer
        return Completion(json.dumps(answer, ensure_ascii=False), {})


def routing(status, ids, **fields):
    return {
        "decision": {"status": status, "evidence_ids": ids, **fields},
        "off_topic_segments": [],
    }


def consultation_review():
    return {
        "checklist_completed_count": 0,
        "client_feedback": None,
        "client_problems": [],
        "conversation_quality": "usable",
        "decision_reason": {
            "relation": "not_explicit",
            "claim": None,
            "visitor_ids": [],
            "decision_quote": None,
        },
        "routing_conflict": None,
        "needs": [],
        "questions": [],
        "offers": [],
        "barriers": [],
        "provider_positions": [],
        "checklist": [
            {
                "id": criterion.id,
                "status": "missed",
                "finding": "Требуется проверить",
                "evidence_ids": ["R002"],
            }
            for criterion in load_checklist().criteria
        ],
        "commitments": [],
        "recommendation": None,
    }


def checklist_review():
    items = [
        {
            "id": c.id,
            "status": "met",
            "finding": "Подтверждено",
            "evidence_ids": ["R001"],
        }
        for c in load_checklist().criteria
    ]
    return {"checklist": items, "checklist_completed_count": len(items)}


class IntegrationTests(unittest.TestCase):
    def analyze(self, transport, text=VISIT, coverage="complete", category=None):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "visit.txt"
            path.write_text(text, encoding="utf-8-sig")
            return analyze_txt(
                path, source_coverage=coverage, transport=transport, category=category
            )

    def test_malformed_input_makes_no_model_calls(self):
        model = ScriptedTransport()
        with self.assertRaisesRegex(ValueError, "Строка 3"):
            self.analyze(model, "Клиент: Вопрос\n\nБез роли")
        self.assertEqual(model.calls, [])

    def test_parser_preserves_pipes_and_timestamps(self):
        transcript = parse_consultation(
            "\ufeffR001 | МЕНЕДЖЕР | @1500-3250 | Тариф A | Б"
        )
        reply = transcript.replies[0]
        self.assertEqual(
            (reply.text, reply.start_ms, reply.end_ms), ("Тариф A | Б", 1500, 3250)
        )
        with self.assertRaises(ValidationError):
            parse_consultation("R001 | МЕНЕДЖЕР | Начало\nR001 | ПОСЕТИТЕЛЬ | Ответ")

    def test_submitted_reference_requires_matching_citation_and_retries(self):
        invalid = routing("submitted", ["R003"], application_reference="MADE-UP")
        correct = routing("submitted", ["R003"], application_reference="DEMO-1")
        model = ScriptedTransport(invalid, correct, checklist_review())
        result = self.analyze(model)
        self.assertEqual(result["result"]["status"], "reviewed")
        self.assertIsNone(result["result"]["review"])
        self.assertEqual(len(model.calls), 3)
        self.assertIn("Application reference", model.calls[1][1]["repair"]["errors"])
        self.assertEqual(result["visit_facts"]["application_reference"], "DEMO-1")

    def test_technical_route_requires_manager_evidence(self):
        model = ScriptedTransport(
            routing("not_submitted", ["R002"], outcome="unavailable_reported"),
            routing("unclear", ["R002"], reason="ambiguous"),
        )
        result = self.analyze(model, coverage="excerpt")
        self.assertEqual(result["result"]["status"], "needs_review")
        self.assertIn("technical outcome", model.calls[1][1]["repair"]["errors"])
        self.assertIn("Полнота консультации не подтверждена", model.calls[0][0])

    def test_transport_failure_returns_audited_card(self):
        failure = ModelTransportError("provider unavailable")
        model = ScriptedTransport(failure, failure)
        result = self.analyze(model)
        self.assertIsNone(result["result"]["routing"])
        self.assertEqual(result["result"]["status"], "needs_review")
        self.assertEqual(len(result["audit"]["route"]["attempts"]), 2)
        TxtAnalysis.from_payload(result)

    def test_checklist_ids_and_projection_are_validated(self):
        decision = routing("not_submitted", ["R002"], outcome="considering")
        invalid = consultation_review()
        invalid["checklist"].pop()
        model = ScriptedTransport(decision, invalid, consultation_review())
        result = self.analyze(model, coverage="unknown")
        rows = result["checklist_for_display"]
        self.assertEqual(len(rows), 10)
        self.assertTrue(all(row["status"] == "unverifiable" for row in rows))
        self.assertEqual(len(result["coaching_flags"]), 10)
        self.assertEqual(model.calls[0][1].keys(), {"transcript", "source_coverage"})
        self.assertEqual(model.calls[2][1]["validated_outcome"], decision)
        self.assertIn("Checklist IDs", model.calls[2][1]["repair"]["errors"])
        result["visit_facts"]["application_state"] = "submitted_reported"
        with self.assertRaisesRegex(ValueError, "Visit facts"):
            TxtAnalysis.from_payload(result)

    def test_provider_state_uses_only_positions_for_the_visit_address(self):
        text = (
            "Клиент: Подключение нужно по адресу Лесная, 42. Пока сравниваю условия.\n"
            "Менеджер: По дому 42 можно подключиться.\n"
            "Менеджер: Проверю условия зимней паузы и пришлю расчёт.\n"
            "Менеджер: Поправка, теперь в доме 42 свободного порта нет.\n"
            "Менеджер: По соседнему дому 40 подключение доступно.\n"
        )
        decision = routing("not_submitted", ["R001"], outcome="considering")
        positions = [
            {
                "scope": scope,
                "status": status,
                "reason_as_spoken": None,
                "duration_as_spoken": None,
                "alternative_as_spoken": None,
                "evidence_ids": [ref],
            }
            for scope, status, ref in (
                ("visit_address", "available_reported", "R002"),
                ("commercial_terms", "check_needed", "R003"),
                ("visit_address", "unavailable_reported", "R004"),
                ("other_address", "available_reported", "R005"),
            )
        ]
        for reported, state, ref, end in (
            (positions[:2], "available_reported", "R002", 3),
            (positions, "unavailable_reported", "R004", 5),
        ):
            with self.subTest(state=state):
                review = {**consultation_review(), "provider_positions": reported}
                result = self.analyze(
                    ScriptedTransport(decision, review),
                    "\n".join(text.splitlines()[:end]),
                )
                self.assertEqual(result["visit_facts"]["provider_state"], state)
                self.assertEqual(result["visit_facts"]["provider_evidence_ids"], [ref])
                self.assertTrue(
                    all(
                        "scope" not in item
                        for item in result["result"]["review"]["provider_positions"]
                    )
                )
                self.assertEqual(
                    result["audit"]["provider_positions_excluded"],
                    [item for item in reported if item["scope"] != "visit_address"],
                )
                TxtAnalysis.from_payload(result)

    def test_route_disagreement_with_review_is_kept_in_audit(self):
        decision = routing("not_submitted", ["R002"], outcome="considering")
        decision["off_topic_segments"] = [
            {
                "category": "small_talk",
                "summary": "Спорная метка",
                "reply_ids": ["R001"],
            }
        ]
        review = consultation_review()
        review["needs"] = [
            {
                "topic": "seasonality",
                "text": "Месячный период",
                "evidence_ids": ["R001"],
            }
        ]
        result = self.analyze(ScriptedTransport(decision, review))
        self.assertEqual(result["audit"]["off_topic_ids_requiring_review"], ["R001"])

    def test_dispute_can_clear_conflict_but_cannot_change_route(self):
        text = (
            "Менеджер: Свободных портов сейчас нет.\n"
            "Клиент: Если появится порт, вернусь.\n"
        )
        decision = routing("not_submitted", ["R001"], outcome="unavailable_reported")
        review = consultation_review()
        review["routing_conflict"] = {
            "text": "Клиент ещё заинтересован",
            "evidence_ids": ["R002"],
        }
        verdict = {
            "relation": "compatible",
            "dimension": "availability",
            "evidence_ids": ["R001", "R002"],
            "explanation": "Готовность вернуться не меняет технический исход",
        }
        result = self.analyze(ScriptedTransport(decision, review, verdict), text)
        self.assertEqual(result["result"]["status"], "reviewed")
        self.assertEqual(result["result"]["routing"], decision)
        self.assertIsNone(result["result"]["review"]["routing_conflict"])
        self.assertEqual(
            result["audit"]["routing_dispute"]["previous_conflict"],
            review["routing_conflict"],
        )
        verdict["relation"] = "unclear"
        result = self.analyze(ScriptedTransport(decision, review, verdict), text)
        self.assertEqual(result["result"]["status"], "needs_review")
        self.assertEqual(result["result"]["routing"], decision)

    def test_considering_dispute_gets_one_evidence_based_recheck(self):
        text = (
            "Менеджер: Отправить вам расчёт?\n"
            "Клиент: Да, отправьте. О подключении пока подумаю.\n"
            "Менеджер: Хорошо, пришлю завтра.\n"
        )
        decision = routing("not_submitted", ["R001", "R002"], outcome="considering")
        review = consultation_review()
        conflict = {
            "text": "Обещание прислать расчёт трактуется как согласие",
            "evidence_ids": ["R003"],
        }
        verdict = {
            "relation": "compatible",
            "dimension": "visitor_intent",
            "evidence_ids": ["R002", "R003"],
            "explanation": "Отправка расчёта совместима с паузой",
        }
        for label, reply, expected in (
            ("compatible", verdict, "reviewed"),
            ("contradiction", {**verdict, "relation": "contradicts"}, "needs_review"),
            ("uncertain", {**verdict, "relation": "unclear"}, "needs_review"),
            (
                "wrong dimension",
                {**verdict, "dimension": "availability"},
                "needs_review",
            ),
            (
                "no visitor evidence",
                {**verdict, "evidence_ids": ["R001", "R003"]},
                "needs_review",
            ),
            (
                "unknown reply",
                {**verdict, "evidence_ids": ["R002", "R999"]},
                "needs_review",
            ),
            (
                "transport failure",
                ModelTransportError("provider unavailable"),
                "needs_review",
            ),
        ):
            with self.subTest(label=label):
                model = ScriptedTransport(
                    decision, {**review, "routing_conflict": conflict}, reply
                )
                result = self.analyze(model, text)
                self.assertEqual(len(model.calls), 3)
                self.assertEqual(len(model.calls[2][1]["replies"]), 3)
                self.assertEqual(result["result"]["routing"], decision)
                self.assertEqual(result["result"]["status"], expected)
                self.assertEqual(
                    result["audit"]["routing_dispute"]["previous_conflict"], conflict
                )
                self.assertEqual(
                    result["result"]["review"]["routing_conflict"],
                    None if expected == "reviewed" else conflict,
                )

        model = ScriptedTransport(decision, review)
        result = self.analyze(model, text)
        self.assertEqual(len(model.calls), 2)
        self.assertNotIn("routing_dispute", result["audit"])

    def test_verified_offer_uses_manager_citation_and_drops_mention(self):
        review = consultation_review()
        review["offers"] = [
            {
                "tariff_as_spoken": tariff,
                "speed_as_spoken": None,
                "period_as_spoken": None,
                "is_alternative": True,
                "amounts": [],
                "evidence_ids": ["R002"],
            }
            for tariff in ("месячный", "годовой")
        ]
        verification = {
            "verdicts": [
                {
                    "index": 0,
                    "status": "offered",
                    "manager_evidence_id": "R001",
                    "quote": "Могу предложить месячный тариф",
                },
                {
                    "index": 1,
                    "status": "not_offered",
                    "manager_evidence_id": None,
                    "quote": None,
                },
            ]
        }
        decision = routing("not_submitted", ["R002"], outcome="considering")
        text = "\n".join(VISIT.splitlines()[:2])
        result = self.analyze(ScriptedTransport(decision, review, verification), text)
        offers = result["result"]["review"]["offers"]
        self.assertEqual([offer["tariff_as_spoken"] for offer in offers], ["месячный"])
        self.assertEqual(offers[0]["evidence_ids"], ["R001", "R002"])
        self.assertEqual(len(result["audit"]["offer_origin"]["excluded"]), 1)
        verification["verdicts"][0]["quote"] = "Выдуманная цитата"
        result = self.analyze(ScriptedTransport(decision, review, verification), text)
        self.assertEqual(result["result"]["review"]["offers"], [])
        self.assertEqual(result["audit"]["offer_origin"]["status"], "unverified")

    def test_shift_summary_reads_v4_status(self):
        submitted = self.analyze(
            ScriptedTransport(
                routing("submitted", ["R003"], application_reference=None),
                checklist_review(),
            )
        )["result"]
        unclear = self.analyze(
            ScriptedTransport(routing("unclear", [], reason="missing_ending"))
        )["result"]
        summary = summarize({"visit-1": submitted, "visit-2": unclear})
        self.assertEqual(summary["needs_review"], 1)
        self.assertEqual(summary["pending_crm_verification"], 0)

    def test_packaged_viewer_examples_follow_contract(self):
        examples = load_examples()
        self.assertEqual(len(examples), 8)
        for example in examples:
            with self.subTest(example["id"]):
                TxtAnalysis.from_payload(example["payload"])

    def test_historical_inputs_are_parseable(self):
        fixture = Path(__file__).parent / "fixtures" / "two-turn-100.zip"
        with ZipFile(fixture) as archive:
            manifest = json.loads(archive.read("expected.json"))
            self.assertEqual(len(manifest), 100)
            for case_id in manifest:
                text = archive.read(case_id + ".txt").decode("utf-8-sig")
                self.assertEqual(len(parse_consultation(text).replies), 2)

    def test_codex_decoder_accepts_completed_jsonl(self):
        records = [
            {"type": "item.completed", "item": {"type": "agent_message", "text": "{}"}},
            {"type": "turn.completed", "usage": {"input_tokens": 92}},
        ]
        output = "\n".join(map(json.dumps, records))
        self.assertEqual(decode_output(output, elapsed=1.2).text, "{}")
        with self.assertRaises(ModelTransportError):
            decode_output(output.splitlines()[0], elapsed=1.2)


if __name__ == "__main__":
    unittest.main()
