"""Offline review probes. No API requests and no repository source changes."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
REPO = ROOT / "skynet-cantry"
sys.path.insert(0, str(REPO / "tests"))

from test_integration import IntegrationTests, ScriptedTransport, consultation_review, routing
from skynet_llm.agent import parse_consultation
from skynet_llm.contracts import NotSubmitted
from skynet_llm.viewer import load_examples


def run():
    results = {}
    try:
        parse_consultation("How much is the connection?\nI will check the address.")
    except ValueError as exc:
        results["unlabelled_input"] = {"accepted": False, "error": str(exc)}
    else:
        raise AssertionError("Expected unlabelled input rejection")

    harness = IntegrationTests()
    transport = ScriptedTransport(routing("submitted", ["R003"], application_reference="DEMO-1"))
    green = harness.analyze(transport)
    assert green["result"]["review"] is None and len(transport.calls) == 1
    results["submitted_visit"] = {
        "model_calls": len(transport.calls), "review": None,
        "status": green["result"]["status"],
        "checklist_rows": len(green["checklist_for_display"]),
    }

    try:
        NotSubmitted.model_validate({"status": "not_submitted", "outcome": "contract_terminated", "evidence_ids": ["R001"]})
    except ValueError:
        results["termination_outcome_supported"] = False
    else:
        raise AssertionError("Unexpected termination support")

    text = "Manager: placeholder"
    # Reuse the repository's Cyrillic labelled fixture without modifying it.
    from test_integration import VISIT
    text = "\n".join(VISIT.splitlines()[:2])
    decision = routing("not_submitted", ["R002"], outcome="considering")
    review = consultation_review()
    review["questions"] = [{"topic": "Wrong speakers", "question_ids": ["R001"], "answer_ids": ["R002"], "status": "answered"}]
    result = harness.analyze(ScriptedTransport(decision, review), text)
    assert result["result"]["status"] == "reviewed"
    results["wrong_question_roles_accepted"] = result["result"]["review"]["questions"][0]

    review = consultation_review()
    review["routing_conflict"] = {"text": "Disputed route", "evidence_ids": ["R001"]}
    verdict = {"relation": "contradicts", "dimension": "visitor_intent", "evidence_ids": ["R001", "R002"], "explanation": "Conflict remains"}
    result = harness.analyze(ScriptedTransport(decision, review, verdict), text)
    assert result["result"]["status"] == "needs_review"
    # Equivalent to the viewer's Object.values(audit).some(status && errors).
    viewer_failed = any(item.get("status") == "needs_review" and item.get("errors")
                        for item in result["audit"].values() if isinstance(item, dict))
    assert not viewer_failed
    results["review_warning_hidden"] = {
        "status": result["result"]["status"],
        "requires_review": result["visit_facts"]["requires_review"],
        "viewer_error_condition": viewer_failed,
        "dispute_audit_status": result["audit"]["routing_dispute"]["status"],
    }

    examples = load_examples()
    unverified = [item for example in examples for item in example["payload"]["checklist_for_display"]
                  if item.get("coaching_state") == "unverified" and item["status"] == "missed"]
    assert unverified
    results["saved_examples_unverified_missed_rows"] = len(unverified)
    return results


if __name__ == "__main__":
    results = run()
    target = Path(__file__).with_name("reproduction_results.json")
    target.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(results, ensure_ascii=True, indent=2))
