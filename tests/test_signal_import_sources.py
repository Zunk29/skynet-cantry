"""Untrusted upload boundaries and deterministic synthetic audio, offline."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import unittest
import wave
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal

from skynet_llm.agent import parse_consultation
from skynet_llm.contracts import Transcript
from skynet_llm.signal.demo_audio import make_demo_wav
from skynet_llm.signal.dto import ClientType, SourceCoverage
from skynet_llm.signal.import_sources import (
    ImportSourceError,
    ParsedInput,
    TranscriptionResult,
    canonical_transcript,
    parse_upload,
    source_message_id,
    transcript_to_txt,
)
from skynet_llm.viewer import load_examples

TIME = "2026-11-29T09:30:00Z"
TXT = "R001 | МЕНЕДЖЕР | Здравствуйте.\nR002 | ПОСЕТИТЕЛЬ | Мне нужен интернет.\n"


def upload_json(document: dict[str, Any], **kwargs: Any) -> ParsedInput:
    return parse_upload(
        "input.json",
        json.dumps(document, ensure_ascii=False).encode(),
        **kwargs,
    )


def visit(**kwargs: Any) -> dict[str, Any]:
    return {"segmentKey": "one", "occurredAt": TIME, "transcript": TXT, **kwargs}


def ordinary_wav() -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(8000)
        audio.writeframes(b"\0" * 1600)
    return output.getvalue()


class SignalImportSourceTests(unittest.TestCase):
    def test_txt_bom_roles_pipes_timing_and_unknown_client(self) -> None:
        text = (
            "\ufeffR001 | МЕНЕДЖЕР | @0-100 | Текст | с разделителем\n"
            "R002 | НЕИЗВЕСТНО | Ответ\n"
        )
        parsed = parse_upload("anything.bin", text.encode(), TIME)
        self.assertEqual(parsed.media_format, "txt")
        self.assertFalse(parsed.errors)
        segment = parsed.segments[0]
        self.assertEqual(segment.replies[0].text, "Текст | с разделителем")
        self.assertEqual(segment.replies[0].start_ms, 0)
        self.assertEqual(segment.replies[1].role, "unknown")
        self.assertEqual(segment.source_coverage, SourceCoverage.UNKNOWN)
        self.assertEqual(segment.client_type, ClientType.UNKNOWN)
        self.assertEqual(segment.transcript, text.removeprefix("\ufeff"))
        self.assertEqual(segment.occurred_at, datetime(2026, 11, 29, 9, 30, tzinfo=UTC))

    def test_txt_hash_identity_and_filename_independence(self) -> None:
        first = parse_upload("first.txt", TXT.encode(), TIME)
        second = parse_upload("renamed.txt", TXT.encode(), TIME)
        self.assertEqual(first.source_id, sha256(TXT.encode()).hexdigest())
        self.assertEqual(first.segments, second.segments)
        self.assertNotEqual(
            source_message_id("a:b", "c"), source_message_id("a", "b:c")
        )

    def test_surrogate_segment_key_preserves_good_multi_segments(self) -> None:
        # Exact review repro: escaped JSON is valid UTF-8, decoded key is not.
        for bad_key in ("bad\ud800", "\udfff", "\ud800\ud800"):
            for bad_first in (False, True):
                visits = [visit(segmentKey="good"), visit(segmentKey=bad_key)]
                if bad_first:
                    visits.reverse()
                with self.subTest(bad_key=repr(bad_key), bad_first=bad_first):
                    data = json.dumps({"sourceId": "source", "visits": visits}).encode()
                    parsed = parse_upload("input.json", data)
                    self.assertEqual(parsed.detected_segments, 2)
                    self.assertEqual([s.segment_key for s in parsed.segments], ["good"])
                    self.assertEqual(
                        parsed.segments[0].source_message_id,
                        source_message_id("source", "good"),
                    )
                    self.assertEqual(len(parsed.errors), 1)
                    self.assertEqual(parsed.errors[0].code, "boundary_required")
                    self.assertIsNone(parsed.errors[0].segment_key)
                    json.dumps(
                        parsed.errors[0].model_dump(mode="json"), ensure_ascii=False
                    ).encode("utf-8")

    def test_surrogate_source_id_is_safe_typed_container_error(self) -> None:
        for bad_id in ("\ud800", "source\udfff", "\ud800\ud800"):
            for raw_visits in ({"visits": [visit()]}, visit()):
                with self.subTest(bad_id=repr(bad_id), multi="visits" in raw_visits):
                    data = json.dumps({"sourceId": bad_id, **raw_visits}).encode()
                    with self.assertRaises(ImportSourceError) as caught:
                        parse_upload("input.json", data)
                    self.assertEqual(caught.exception.status, 422)
                    self.assertEqual(caught.exception.code, "invalid_json")
                    caught.exception.message.encode("utf-8")
                    self.assertNotIn("surrogate", caught.exception.message.lower())

    def test_surrogate_speech_is_segment_error_not_a_later_hash_failure(self) -> None:
        for bad_speech in (
            {"transcript": "R001 | ПОСЕТИТЕЛЬ | Вопрос\ud800.\n"},
            {"replies": [{"id": "R001", "role": "visitor", "text": "Вопрос\udfff."}]},
        ):
            data = json.dumps(
                {
                    "sourceId": "source",
                    "visits": [
                        visit(segmentKey="good"),
                        {"segmentKey": "bad", "occurredAt": TIME, **bad_speech},
                    ],
                }
            ).encode()
            with self.subTest(form=next(iter(bad_speech))):
                parsed = parse_upload("input.json", data)
                self.assertEqual([s.segment_key for s in parsed.segments], ["good"])
                self.assertEqual(len(parsed.errors), 1)
                self.assertEqual(parsed.errors[0].code, "invalid_replies")
                self.assertEqual(parsed.errors[0].segment_key, "bad")

    def test_public_identity_helper_rejects_non_utf8_and_accepts_real_unicode(
        self,
    ) -> None:
        for source_id, segment_key in (("\ud800", "good"), ("source", "bad\udfff")):
            with self.subTest(source=repr(source_id), segment=repr(segment_key)):
                with self.assertRaises(ImportSourceError) as caught:
                    source_message_id(source_id, segment_key)
                self.assertEqual(caught.exception.status, 422)
                caught.exception.message.encode("utf-8")
        document = {"sourceId": "источник😀", "visits": [visit(segmentKey="визит🌍")]}
        parsed = parse_upload("input.json", json.dumps(document).encode())
        self.assertFalse(parsed.errors)
        self.assertEqual(
            parsed.segments[0].source_message_id,
            source_message_id("источник😀", "визит🌍"),
        )

    def test_every_fixture_defaults_to_its_own_coverage(self) -> None:
        for example in load_examples():
            payload = example["payload"]
            text = transcript_to_txt(
                Transcript.model_validate(payload["result"]["transcript"])
            )
            with self.subTest(example=example["id"]):
                parsed = parse_upload("fixture.txt", text.encode(), TIME)
                self.assertEqual(
                    parsed.segments[0].source_coverage, payload["source_coverage"]
                )

    def test_actual_json_detected_without_suffix_and_strict_replies(self) -> None:
        replies = [
            {
                "id": "R701",
                "role": "manager",
                "text": " Полная реплика ",
                "start_ms": 1,
                "end_ms": 4,
            },
            {"id": "R999", "role": "visitor", "text": "Да."},
        ]
        data = json.dumps(
            {"sourceId": "source", "replies": replies, "occurredAt": TIME}
        )
        result = parse_upload("text.txt", data.encode())
        self.assertEqual(result.media_format, "json")
        self.assertEqual([r.id for r in result.segments[0].replies], ["R701", "R999"])
        self.assertEqual(result.segments[0].replies[0].text, "Полная реплика")
        self.assertEqual(result.segments[0].replies[0].start_ms, 1)
        self.assertEqual(
            canonical_transcript(result.segments[0].normalized_transcript),
            canonical_transcript(parse_consultation(result.segments[0].transcript)),
        )

    def test_json_multi_partial_stable_ids_and_explicit_metadata(self) -> None:
        document: dict[str, Any] = {
            "sourceId": "source-v1",
            "visits": [
                visit(clientType="existing", category="gray", outcome="other"),
                visit(segmentKey="bad", occurredAt=None),
                visit(segmentKey="two", occurredAt="2026-11-29T12:40:00+03:00"),
            ],
        }
        first = upload_json(document, source_occurred_at=TIME)
        self.assertEqual(first.detected_segments, 3)
        self.assertEqual([s.segment_key for s in first.segments], ["one", "two"])
        self.assertEqual(first.errors[0].segment_key, "bad")
        self.assertEqual(first.errors[0].code, "occurred_at_required")
        self.assertEqual(first.segments[1].occurred_at.hour, 9)
        self.assertEqual(first.segments[1].occurred_at.minute, 40)
        self.assertEqual(first.segments[0].client_type, ClientType.EXISTING)
        document["visits"].reverse()
        repeated = upload_json(document)
        self.assertEqual(
            {s.segment_key: s.source_message_id for s in first.segments},
            {s.segment_key: s.source_message_id for s in repeated.segments},
        )

    def test_single_fallback_time_but_never_multi_reuse(self) -> None:
        single = upload_json(
            {"sourceId": "source", "transcript": TXT}, source_occurred_at=TIME
        )
        self.assertEqual(len(single.segments), 1)
        multi = upload_json(
            {
                "sourceId": "source",
                "visits": [
                    {"segmentKey": "one", "transcript": TXT},
                    {"segmentKey": "two", "transcript": TXT},
                ],
            },
            source_occurred_at=TIME,
        )
        self.assertFalse(multi.segments)
        self.assertEqual(len(multi.errors), 2)
        for value in (None, "", "2026-11-29T09:30:00", 1795944600):
            with self.subTest(value=value):
                result = upload_json(
                    {"sourceId": "s", **visit(occurredAt=value)},
                    source_occurred_at=TIME,
                )
                # null is absence and may use explicit single-visit fallback.
                if value is None:
                    self.assertEqual(len(result.segments), 1)
                else:
                    self.assertFalse(result.segments)

    def test_boundaries_required_duplicate_keys_and_txt_multiple_visits(self) -> None:
        for visits in (
            [visit(), visit()],
            [{"occurredAt": TIME, "transcript": TXT}, visit()],
            [visit(segmentKey=" "), visit(segmentKey="valid")],
        ):
            with self.subTest(visits=visits):
                result = upload_json({"sourceId": "source", "visits": visits})
                self.assertTrue(result.errors)
                self.assertEqual(result.errors[0].code, "boundary_required")
        txt = parse_upload(
            "multi.txt", (TXT + "\n--- next visit ---\n" + TXT).encode(), TIME
        )
        self.assertFalse(txt.segments)
        self.assertTrue(txt.errors)
        self.assertEqual(txt.errors[0].code, "boundary_required")
        missing_key = upload_json(
            {
                "sourceId": "source",
                "visits": [{"occurredAt": TIME, "transcript": TXT}, visit()],
            }
        )
        self.assertIsNone(missing_key.errors[0].segment_key)

    def test_classification_matrix_no_numeric_or_unknown_enums(self) -> None:
        pairs = [
            ("green", "application_created"),
            ("gray", "other"),
            ("red", "application_declined"),
            ("red", "contract_termination"),
            (None, "undetermined"),
        ]
        for category, outcome in pairs:
            parsed = upload_json(
                {"sourceId": "s", **visit(category=category, outcome=outcome)}
            )
            self.assertEqual(len(parsed.segments), 1)
        for change in (
            {"category": "green", "outcome": "other"},
            {"category": None, "outcome": "other"},
            {"category": 1},
            {"outcome": 1},
            {"clientType": 1},
            {"sourceCoverage": 1},
            {"clientType": "inferred_new"},
            {"outcome": "thinking"},
            {"category": "yellow"},
            {"sourceCoverage": "partial"},
            {"external_application_id": "fake"},
            {"externalApplicationId": "fake"},
            {"externalClientId": "fake"},
        ):
            with self.subTest(change=change):
                parsed = upload_json({"sourceId": "s", **visit(**change)})
                self.assertFalse(parsed.segments)
                self.assertEqual(len(parsed.errors), 1)

    def test_replies_no_fabricated_ids_roles_or_timing(self) -> None:
        for reply in (
            {"role": "visitor", "text": "Да"},
            {"id": 1, "role": "visitor", "text": "Да"},
            {"id": "R001", "role": "client", "text": "Да"},
            {"id": "R001", "role": "visitor", "text": "Да", "start_ms": 1},
            {"id": "R001", "role": "visitor", "text": "Да", "start_ms": 3, "end_ms": 1},
            {
                "id": "R001",
                "role": "visitor",
                "text": "Да",
                "start_ms": "1",
                "end_ms": 2,
            },
            {"id": "R001", "role": "visitor", "text": "Первая\nВторая"},
        ):
            with self.subTest(reply=reply):
                parsed = upload_json(
                    {"sourceId": "s", "occurredAt": TIME, "replies": [reply]}
                )
                self.assertFalse(parsed.segments)
        parsed = upload_json(
            {
                "sourceId": "s",
                "occurredAt": TIME,
                "replies": [{"id": "R001", "role": "visitor", "text": "Да"}] * 2,
            }
        )
        self.assertFalse(parsed.segments)
        both = upload_json(
            {
                "sourceId": "s",
                **visit(replies=[{"id": "R001", "role": "visitor", "text": "Да"}]),
            }
        )
        self.assertFalse(both.segments)

    def test_content_errors_and_limits_are_safe_typed(self) -> None:
        for filename, data, status in (
            ("empty.txt", b"", 422),
            ("broken.txt", b"\xff\xfe", 422),
            ("file.bin", b"\xff\xfe", 415),
            ("binary.txt", b"\x00abc", 415),
            ("fake.wav", TXT.encode(), 415),
            ("fake.mp3", b"ID3fake", 415),
            ("broken.json", b"{", 422),
            ("array.json", b"[]", 422),
            ("missing-source.json", b'{"visits":[]}', 422),
            ("bad-source.json", b'{"sourceId":42}', 422),
        ):
            with self.subTest(filename=filename):
                with self.assertRaises(ImportSourceError) as caught:
                    parse_upload(filename, data, TIME)
                self.assertEqual(caught.exception.status, status)
                self.assertNotIn("ID3fake", caught.exception.message)
        with self.assertRaises(ImportSourceError) as caught:
            parse_upload("large.txt", TXT.encode(), TIME, max_bytes=1)
        self.assertEqual(caught.exception.status, 413)
        with self.assertRaises(ImportSourceError) as caught:
            upload_json(
                {"sourceId": "s", "visits": [visit(), visit(segmentKey="b")]},
                max_segments=1,
            )
        self.assertEqual(caught.exception.status, 413)

    def test_demo_audio_exact_sha_and_actual_header_without_suffix(self) -> None:
        first = make_demo_wav()
        self.assertEqual(first, make_demo_wav())
        result = parse_upload("no-suffix", first, TIME)
        self.assertEqual(result.media_format, "wav")
        self.assertEqual(len(result.segments[0].replies), 100)
        self.assertIsNotNone(result.transcription)
        assert result.transcription is not None
        self.assertTrue(result.transcription.synthetic)
        self.assertEqual(
            result.transcription.model_id, "signal-synthetic-audio-lookup-v1"
        )
        changed = bytearray(first)
        changed[-1] ^= 1
        with self.assertRaises(ImportSourceError) as caught:
            parse_upload("demo.wav", bytes(changed), TIME)
        self.assertEqual(caught.exception.code, "transcription_provider_unavailable")

    def test_wav_truncated_or_incorrect_length_rejected(self) -> None:
        for data in (make_demo_wav()[:-2], make_demo_wav() + b"extra"):
            with self.assertRaises(ImportSourceError) as caught:
                parse_upload("test.wav", data, TIME)
            self.assertEqual(caught.exception.status, 422)
            self.assertEqual(caught.exception.code, "invalid_audio")
        with self.assertRaises(ImportSourceError) as caught:
            parse_upload("real.wav", ordinary_wav(), TIME)
        self.assertEqual(caught.exception.status, 422)
        self.assertEqual(caught.exception.code, "transcription_provider_unavailable")

    def test_mp3_actual_frame_magic_not_just_id3(self) -> None:
        # MPEG1 layer III frame header; no real decoder is implied by this check.
        frame = b"\xff\xfb\x90\x00" + bytes(413)
        for data in (frame, b"ID3\x04\x00\x00\x00\x00\x00\x00" + frame):
            with self.assertRaises(ImportSourceError) as caught:
                parse_upload("audio.bin", data, TIME)
            self.assertEqual(
                caught.exception.code, "transcription_provider_unavailable"
            )
        with self.assertRaises(ImportSourceError) as caught:
            parse_upload("fake.mp3", b"ID3\x04\x00\x00\x00\x00\x00\x00", TIME)
        self.assertEqual(caught.exception.status, 415)

    def test_explicit_transcriber_and_safe_provider_failure(self) -> None:
        class Provider:
            def transcribe(
                self, data: bytes, *, media_format: Literal["wav", "mp3"]
            ) -> TranscriptionResult:
                return TranscriptionResult(
                    parse_consultation(TXT), model_id="test-provider"
                )

        parsed = parse_upload("real.wav", ordinary_wav(), TIME, Provider())
        self.assertEqual(parsed.segments[0].source_coverage, SourceCoverage.UNKNOWN)

        class Broken:
            def transcribe(
                self, data: bytes, *, media_format: Literal["wav", "mp3"]
            ) -> TranscriptionResult:
                raise RuntimeError("secret token and transcript")

        with self.assertRaises(ImportSourceError) as caught:
            parse_upload("real.wav", ordinary_wav(), TIME, Broken())
        self.assertEqual(caught.exception.code, "transcription_failed")
        self.assertNotIn("secret", str(caught.exception))

    def test_demo_script_repeatable_files_and_explicit_times(self) -> None:
        script = Path(__file__).resolve().parents[1] / "scripts" / "make_signal_demo.py"
        with TemporaryDirectory() as directory:
            subprocess.run(
                [sys.executable, str(script), "--output", directory],
                check=True,
                capture_output=True,
            )
            output = Path(directory)
            first = (output / "two-visits.json").read_bytes()
            parsed = parse_upload("two-visits.json", first)
            self.assertEqual(len(parsed.segments), 2)
            self.assertEqual([s.occurred_at.minute for s in parsed.segments], [30, 40])
            subprocess.run(
                [sys.executable, str(script), "--output", directory],
                check=True,
                capture_output=True,
            )
            self.assertEqual(first, (output / "two-visits.json").read_bytes())
            txt = parse_upload("demo.txt", (output / "demo.txt").read_bytes(), TIME)
            audio = parse_upload("demo.wav", (output / "demo.wav").read_bytes(), TIME)
            self.assertEqual(txt.segments[0].replies, audio.segments[0].replies)


if __name__ == "__main__":
    unittest.main()
