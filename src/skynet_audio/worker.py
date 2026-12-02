"""Recoverable file queue; one worker owns a data directory at a time."""

import logging
import time
import wave
from pathlib import Path

from skynet_llm import analyze_txt
from skynet_llm.agent import parse_consultation

from .phrases import phrase_in
from .storage import process_lock, read_json, utc_now, write_json
from .stt import Transcription, identify, transcribe

logger = logging.getLogger(__name__)


def export_transcript(result, identities):
    roles = {"manager": "МЕНЕДЖЕР", "visitor": "ПОСЕТИТЕЛЬ", "unknown": "НЕИЗВЕСТНО"}
    lines = []
    for index, segment in enumerate(result.segments, 1):
        role = identities.get(segment.speaker, {}).get("role", "unknown")
        start = round(segment.start * 1000)
        end = max(start + 1, round(segment.end * 1000))
        text = " ".join(segment.text.split())
        lines.append(f"R{index:03d} | {roles[role]} | @{start}-{end} | {text}")
    if not lines:
        raise ValueError("STT не обнаружил речь")
    output = "\n".join(lines) + "\n"
    parse_consultation(output)
    return output


def quality_flags(capture, result, identities, config):
    flags = set(capture.get("quality_flags", [])) | set(result.warnings)
    if capture.get("end_reason") != "farewell":
        flags.add("unconfirmed_ending")
    if not capture.get("start_trigger", {}).get("phrase"):
        flags.add("manual_start")
    # A phrase detector only proposes boundaries; the full ASR checks them again.
    opening = " ".join(s.text for s in result.segments if s.start <= 15)
    ending = " ".join(s.text for s in result.segments if s.end >= result.duration - 20)
    if not phrase_in(opening, config.start_phrases):
        flags.add("unconfirmed_greeting")
    if not phrase_in(ending, config.end_phrases):
        flags.add("unconfirmed_farewell")
    labels = {s.speaker for s in result.segments}
    if len(labels) != 2 or None in labels:
        flags.add("speaker_count_or_assignment")
    roles = [v["role"] for v in identities.values()]
    if roles.count("manager") != 1 or roles.count("visitor") != 1:
        flags.add("uncertain_roles")
    return sorted(flags)


def process_visit(folder, config, *, stt_call=transcribe, analyze=analyze_txt):
    folder = Path(folder)
    capture = read_json(folder / "capture.json")
    from .database import persist_visit, visit_binding

    binding = visit_binding(config, capture)
    if binding and "payload" in binding:
        write_json(folder / "analysis.json", binding["payload"])
        write_json(
            folder / "job.json",
            {
                "status": "needs_review"
                if binding["payload"]["result"]["status"] == "needs_review"
                else "done",
                "updated_at": utc_now(),
            },
        )
        return
    transcript_path = folder / "transcript.json"
    if transcript_path.is_file():
        result = Transcription.model_validate(read_json(transcript_path)["stt"])
    else:
        result = stt_call(folder / "audio.wav", config)
        with wave.open(str(folder / "audio.wav"), "rb") as audio:
            duration = audio.getnframes() / audio.getframerate()
        if abs(result.duration - duration) > 0.1:
            raise ValueError("Продолжительность ответа STT не соответствует WAV")
        write_json(transcript_path, {"stt": result.model_dump(mode="json")})
    if not result.segments:
        write_json(
            folder / "job.json", {"status": "needs_review", "flags": ["no_speech"]}
        )
        return
    identities = identify(config.data_dir, result, config)
    flags = quality_flags(capture, result, identities, config)
    text = export_transcript(result, identities)
    # Recreated from the validated JSON on retry, so a crash cannot leave a partial TXT in use.
    (folder / "transcript.txt").write_text(text, encoding="utf-8")
    write_json(
        transcript_path,
        {
            "stt": result.model_dump(mode="json"),
            "identities": identities,
            "quality_flags": flags,
        },
    )
    if set(flags) - {"speaker_count_or_assignment", "uncertain_roles"}:
        if binding is not None:
            from skynet_llm.signal.import_sources import ParsedSegment
            from skynet_llm.signal.real_adapters import quarantined_analysis

            segment = ParsedSegment(
                source_id=capture["visit_id"],
                segment_key="single",
                source_message_id=binding["source_message_id"],
                occurred_at=binding["occurred_at"],
                transcript=text,
                normalized_transcript=parse_consultation(text),
            )
            projection = quarantined_analysis(
                segment,
                visit_id=capture["visit_id"],
                shift_id=str(binding["work_session_id"]),
                reason=", ".join(flags),
            )
            payload = projection.full_report.model_dump(mode="json")
            persist_visit(binding, payload, text)
            write_json(folder / "analysis.json", payload)
        write_json(folder / "job.json", {"status": "needs_review", "flags": flags})
        return
    analysis_path = folder / "analysis.json"
    if analysis_path.is_file():
        payload = read_json(analysis_path)
    else:
        payload = analyze(
            folder / "transcript.txt",
            visit_id=capture["visit_id"],
            shift_id=str(binding["work_session_id"])
            if binding
            else capture.get("shift_id"),
            source_coverage="unknown",
        )
        if flags:
            payload.setdefault("audit", {})["audio_quality_flags"] = flags
        write_json(analysis_path, payload)
    persist_visit(binding, payload, text)
    # Existing LLM transport may return a reviewable envelope instead of raising.
    status = (
        "needs_review"
        if payload.get("result", {}).get("status") == "needs_review"
        else "done"
    )
    write_json(
        folder / "job.json", {"status": status, "flags": flags, "updated_at": utc_now()}
    )


def run_once(config, *, stt_call=transcribe, analyze=analyze_txt):
    processed = 0
    for folder in sorted((Path(config.data_dir) / "visits").glob("*")):
        capture_path, job_path = folder / "capture.json", folder / "job.json"
        if (
            not capture_path.is_file()
            or read_json(capture_path).get("status") != "ready"
        ):
            continue
        job = read_json(job_path) if job_path.exists() else {}
        if job.get("status") in {"done", "needs_review", "failed", "reviewed"}:
            continue
        if job.get("next_attempt_at", 0) > time.time():
            continue
        attempts = job.get("attempts", 0) + 1
        write_json(job_path, {"status": "processing", "attempts": attempts})
        try:
            process_visit(folder, config, stt_call=stt_call, analyze=analyze)
        except Exception as exc:  # noqa: BLE001 - persist retry for any failed job
            logger.error("Ошибка обработки %s (%s)", folder.name, type(exc).__name__)
            # Exception strings may include a provider response or credentials.
            write_json(
                job_path,
                {
                    "status": "failed" if attempts >= config.max_attempts else "retry",
                    "attempts": attempts,
                    "error_type": type(exc).__name__,
                    "next_attempt_at": time.time() + config.retry_seconds,
                    "updated_at": utc_now(),
                },
            )
        processed += 1
    return processed


def run_worker(config, stop, *, once=False):
    with process_lock(Path(config.data_dir) / "worker.lock"):
        while not stop.is_set():
            run_once(config)
            if once:
                break
            stop.wait(2)
