"""Adapters to the existing WhisperX service and validated LLM analyzer."""

import os
import subprocess
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from skynet_audio.config import AudioConfig
from skynet_audio.stt import identify, transcribe
from skynet_audio.worker import export_transcript
from skynet_llm.agent import DEFAULT_CONFIG, load_checklist, parse_consultation
from skynet_llm.presentation import project_checklist, visit_facts
from skynet_llm.prompts import PROMPT_VERSION

from .analysis import LocalAnalysisAdapter, validate_analysis_projection
from .dto import SourceCoverage
from .import_sources import ImportSourceError, TranscriptionResult


def quarantined_analysis(segment, *, visit_id, shift_id, reason):
    card = {
        "schema_version": "skynet.visit-result.v5",
        "visit_id": visit_id,
        "shift_id": shift_id,
        "transcript_id": sha256(segment.transcript.encode()).hexdigest(),
        "model_id": "stt-quality-gate",
        "prompt_version": PROMPT_VERSION,
        "checklist_config": load_checklist(DEFAULT_CONFIG).model_dump(mode="json"),
        "transcript": segment.normalized_transcript.model_dump(mode="json"),
        "routing": None,
        "review": None,
        "checklist_review": None,
        "status": "needs_review",
        "coverage_verification": "not_verified",
        "tariff_verification": "not_verified",
    }
    display, flags = project_checklist(card, segment.source_coverage.value)
    return validate_analysis_projection(
        {
            "schema_version": "skynet.txt-analysis.v2",
            "category": segment.category,
            "checklist_completed_count": None,
            "result": card,
            "source_coverage": segment.source_coverage.value,
            "visit_facts": visit_facts(card),
            "checklist_for_display": display,
            "coaching_flags": flags,
            "audit": {"quality_gate": reason},
        },
        segment,
        visit_id=visit_id,
        shift_id=shift_id,
    )


class ProductionAnalysisAdapter(LocalAnalysisAdapter):
    """Analyze available speech even when speaker roles remain uncertain."""


class WhisperTranscriber:
    def transcribe(self, data, *, media_format):
        with TemporaryDirectory(prefix="signal-audio-") as directory:
            source = Path(directory) / ("source." + media_format)
            target = Path(directory) / "audio.wav"
            source.write_bytes(data)
            try:
                subprocess.run(
                    [
                        "ffmpeg",
                        "-nostdin",
                        "-v",
                        "error",
                        "-y",
                        "-i",
                        str(source),
                        "-t",
                        "1801",
                        "-ac",
                        "1",
                        "-ar",
                        "16000",
                        "-c:a",
                        "pcm_s16le",
                        str(target),
                    ],
                    check=True,
                    capture_output=True,
                    timeout=120,
                )
            except (subprocess.SubprocessError, OSError):
                raise ImportSourceError(
                    422, "invalid_audio", "Не удалось прочитать аудио"
                ) from None
            config = AudioConfig(
                data_dir=os.getenv("AUDIO_DATA_DIR", ".local/audio"),
                stt_url=os.getenv("STT_URL", "http://127.0.0.1:9000"),
            )
            result = transcribe(target, config)
            if not result.segments:
                raise ImportSourceError(422, "no_speech", "В записи не обнаружена речь")
            identities = identify(Path(config.data_dir), result, config)
            # Preserve uncertain text, but do not grade a guessed employee role.
            if result.warnings or len(identities) != 2:
                identities = {label: {"role": "unknown"} for label in identities}
            return TranscriptionResult(
                transcript=parse_consultation(export_transcript(result, identities)),
                source_coverage=SourceCoverage.UNKNOWN,
                model_id=result.model,
            )
