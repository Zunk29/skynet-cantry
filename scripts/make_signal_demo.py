"""Write explicit synthetic Signal import materials; never generates real speech."""

from __future__ import annotations

import json
from argparse import ArgumentParser
from pathlib import Path

from skynet_llm.contracts import Transcript
from skynet_llm.signal.demo_audio import DEMO_EXAMPLE_ID, make_demo_wav
from skynet_llm.signal.import_sources import transcript_to_txt
from skynet_llm.viewer import load_examples


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(".local/signal-demo"))
    args = parser.parse_args()
    output: Path = args.output
    output.mkdir(parents=True, exist_ok=True)
    examples = {example["id"]: example["payload"] for example in load_examples()}
    transcript = Transcript.model_validate(
        examples[DEMO_EXAMPLE_ID]["result"]["transcript"]
    )
    (output / "demo.wav").write_bytes(make_demo_wav())
    (output / "demo.txt").write_text(transcript_to_txt(transcript), encoding="utf-8")
    visits = []
    for key, example_id, occurred in (
        ("first", DEMO_EXAMPLE_ID, "2026-11-29T09:30:00Z"),
        ("second", "confirmed", "2026-11-29T09:40:00Z"),
    ):
        payload = examples[example_id]
        visits.append(
            {
                "segmentKey": key,
                "occurredAt": occurred,
                "replies": payload["result"]["transcript"]["replies"],
                "sourceCoverage": payload["source_coverage"],
                "clientType": "new",
            }
        )
    (output / "two-visits.json").write_text(
        json.dumps(
            {"sourceId": "signal-teaching-two-visits-v1", "visits": visits},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"Учебный синтетический сигнал (не речь) и тексты: {output}")
    print("Для demo.wav/demo.txt передайте sourceOccurredAt=2026-11-29T09:30:00Z")


if __name__ == "__main__":
    main()
