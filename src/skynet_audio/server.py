"""Loopback-only WAV API for Russian GigaAM with speaker embeddings."""

import argparse
import gc
import hmac
import json
import logging
import os
import shutil
import tempfile
import threading
import wave
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from math import isclose
from pathlib import Path

from dotenv import load_dotenv

from .phrases import tokens
from .stt import Segment, Transcription

STT_MODEL = "v3_e2e_rnnt"
STT_VAD_MODEL = "vad"
DIAR_MODEL = "pyannote/speaker-diarization-community-1"
MAX_WAV_BYTES = 64 * 1024 * 1024
logger = logging.getLogger(__name__)


def wav_duration(path):
    with wave.open(str(path), "rb") as audio:
        if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (
            1,
            2,
            16000,
        ):
            raise ValueError("Нужен WAV PCM16 mono 16000 Hz")
        duration = audio.getnframes() / 16000
        if not 0 < duration <= 1800:
            raise ValueError("Продолжительность WAV должна быть от 0 до 1800 секунд")
        if len(audio.readframes(audio.getnframes())) != audio.getnframes() * 2:
            raise ValueError("WAV обрезан")
    return duration


def speaker_segments(aligned, duration):
    """Split on word speakers; preserve whole uncertain segments for review."""
    output, warnings = [], set()
    for segment in aligned.get("segments", []):
        if not segment.get("text", "").strip():
            continue
        words = segment.get("words", [])
        reliable = words and all(
            "start" in w
            and "end" in w
            and w.get("speaker")
            and w["end"] > w["start"]
            and w["start"] < duration
            and w["end"] > 0
            for w in words
        )
        if tokens(" ".join(w.get("word", "") for w in words)) != tokens(
            segment["text"]
        ):
            reliable = False
        if not reliable:
            warnings.add("unaligned_or_unassigned_words")
            output.append(
                Segment(
                    start=max(0, segment["start"]),
                    end=min(duration, segment["end"]),
                    speaker=None,
                    text=segment["text"].strip(),
                )
            )
            continue
        current = None
        for word in words:
            start, end = max(0, word["start"]), min(duration, word["end"])
            if (
                current
                and current["speaker"] == word["speaker"]
                and start - current["end"] < 1.5
            ):
                current["end"] = max(current["end"], end)
                current["text"] += " " + word["word"].strip()
            else:
                if current:
                    output.append(Segment(**current))
                current = {
                    "start": start,
                    "end": end,
                    "speaker": word["speaker"],
                    "text": word["word"].strip(),
                }
        if current:
            output.append(Segment(**current))
    return output, sorted(warnings)


def word_speaker(start, end, intervals):
    overlaps = defaultdict(float)
    for turn_start, turn_end, speaker in intervals:
        if turn_start >= end:
            break
        overlap = min(end, turn_end) - max(start, turn_start)
        if overlap > 0:
            overlaps[speaker] += overlap
    ranked = sorted(overlaps, key=overlaps.__getitem__, reverse=True)
    if not ranked or (
        len(ranked) > 1
        and isclose(overlaps[ranked[0]], overlaps[ranked[1]], abs_tol=1e-6)
    ):
        return None
    return ranked[0]


class GigaAMEngine:
    def __init__(
        self,
        *,
        device="auto",
        model=STT_MODEL,
        vad_model=STT_VAD_MODEL,
        diar_model=DIAR_MODEL,
        batch_size=4,
    ):
        os.environ.setdefault("PYANNOTE_METRICS_ENABLED", "0")
        import gigaam
        import torch
        from gigaam.vad_utils import get_vad_model
        from huggingface_hub import snapshot_download
        from pyannote.audio import Pipeline

        self.device = (
            ("cuda" if torch.cuda.is_available() else "cpu")
            if device == "auto"
            else device
        )
        self.model_name = model
        self.vad_model = vad_model
        self.batch_size = batch_size if self.device == "cuda" else 1
        torch_device = torch.device(self.device)
        self.asr = gigaam.load_model(model, device=torch_device)
        if not isinstance(self.asr, gigaam.GigaAMASR):
            raise ValueError("Требуется модель GigaAM с одним выходом ASR")
        # Warm the VAD cache before exposing the health endpoint.
        get_vad_model(next(self.asr.parameters()).device, model_path=self.vad_model)

        token = os.getenv("HF_TOKEN")
        snapshot = snapshot_download(
            diar_model,
            token=token,
            revision=os.getenv("SKYNET_DIARIZATION_REVISION", "").strip() or "main",
            local_files_only=os.getenv("HF_HUB_OFFLINE", "0") == "1",
        )
        self.diarizer = Pipeline.from_pretrained(snapshot, token=token)
        if self.diarizer is None:
            raise RuntimeError("Не удалось загрузить модель диаризации")
        self.diarizer.to(torch_device)
        self.embedding_model = f"{diar_model}@{Path(snapshot).name};pyannote-audio={version('pyannote-audio')}"

    def transcribe(self, path):
        import torch
        from gigaam import load_audio

        duration = wav_duration(path)
        segments, embeddings, warnings = [], {}, []
        try:
            result = self.asr.transcribe_longform(
                str(path),
                word_timestamps=True,
                fr_batch_size=self.batch_size,
                vad_batch_size=self.batch_size,
                vad_model_path=self.vad_model,
            )
            if any(segment.text.strip() for segment in result.segments):
                diarized = self.diarizer(
                    {
                        "waveform": load_audio(str(path)).unsqueeze(0),
                        "sample_rate": 16000,
                    },
                    min_speakers=1,
                    max_speakers=4,
                )
                annotation = diarized.speaker_diarization
                intervals = sorted(
                    (turn.start, turn.end, speaker)
                    for turn, _, speaker in annotation.itertracks(yield_label=True)
                )
                timed = [
                    {
                        "text": segment.text,
                        "start": segment.start,
                        "end": segment.end,
                        "words": [
                            {
                                "word": word.text,
                                "start": word.start,
                                "end": word.end,
                                "speaker": word_speaker(
                                    word.start, word.end, intervals
                                ),
                            }
                            for word in segment.words or ()
                        ],
                    }
                    for segment in result.segments
                ]
                segments, warnings = speaker_segments({"segments": timed}, duration)

                latest_end, overlap = 0.0, 0.0
                for start, end, _ in intervals:
                    overlap += max(0, min(latest_end, end) - start)
                    latest_end = max(latest_end, end)
                if overlap > 1.0:
                    warnings.append("overlapping_speech")

                if diarized.speaker_embeddings is not None:
                    embeddings = {
                        speaker: vector.tolist()
                        for speaker, vector in zip(
                            annotation.labels(),
                            diarized.speaker_embeddings,
                            strict=True,
                        )
                    }
                if not embeddings:
                    warnings.append("missing_embeddings")

            return Transcription(
                language="ru",
                duration=duration,
                model=self.model_name,
                embedding_model=self.embedding_model,
                segments=segments,
                embeddings=embeddings,
                warnings=warnings,
            )
        finally:
            gc.collect()
            if self.device == "cuda":
                torch.cuda.empty_cache()


def make_handler(engine, token=None):
    busy = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(30)

        def log_message(self, format, *args):
            return  # Never log request paths, credentials or transcript content.

        def reply(self, code, payload):
            encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(encoded)

        def authorized(self):
            return not token or hmac.compare_digest(
                self.headers.get("Authorization", ""), f"Bearer {token}"
            )

        def do_GET(self):
            if not self.authorized():
                self.reply(401, {"error": "unauthorized"})
            elif self.path == "/health":
                self.reply(
                    200,
                    {
                        "status": "ready",
                        "model": engine.model_name,
                        "device": engine.device,
                    },
                )
            else:
                self.reply(404, {"error": "not_found"})

        def do_POST(self):
            self.close_connection = True
            if not self.authorized():
                self.reply(401, {"error": "unauthorized"})
                return
            if self.path != "/transcribe":
                self.reply(404, {"error": "not_found"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0
            if not 44 < length <= MAX_WAV_BYTES:
                self.reply(413, {"error": "invalid_body_length"})
                return
            if self.headers.get_content_type() != "audio/wav" or self.headers.get(
                "Transfer-Encoding"
            ):
                self.reply(415, {"error": "send_wav_with_content_length"})
                return
            if not busy.acquire(blocking=False):
                self.reply(503, {"error": "busy"})
                return
            try:
                with tempfile.TemporaryDirectory(prefix="skynet-stt-") as temporary:
                    path = Path(temporary) / "audio.wav"
                    with path.open("wb") as target:
                        remaining = length
                        while remaining:
                            block = self.rfile.read(min(65536, remaining))
                            if not block:
                                raise ValueError("Оборванное тело запроса")
                            target.write(block)
                            remaining -= len(block)
                    wav_duration(path)
                    result = engine.transcribe(path)
                self.reply(200, result.model_dump(mode="json"))
            except (ValueError, wave.Error, EOFError):
                self.reply(400, {"error": "invalid_audio"})
            except Exception as exc:  # noqa: BLE001 - model errors must not expose input
                logger.error("STT failed (%s)", type(exc).__name__)
                self.reply(500, {"error": "inference_failed"})
            finally:
                busy.release()

    return Handler


def main(argv=None):
    load_dotenv(
        Path.cwd() / ".env", encoding="utf-8-sig", override=False, interpolate=False
    )
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=9000)
    parser.add_argument("--host", choices=("127.0.0.1", "0.0.0.0"), default="127.0.0.1")
    parser.add_argument("--device", choices=["auto", "cpu", "cuda"], default="auto")
    parser.add_argument(
        "--model",
        default=os.getenv("SKYNET_STT_MODEL", "").strip() or STT_MODEL,
        help=f"Модель GigaAM (по умолчанию SKYNET_STT_MODEL или {STT_MODEL})",
    )
    parser.add_argument("--batch-size", type=int, default=4)
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535 or not 1 <= args.batch_size <= 32:
        parser.error("Порт: 1–65535, batch-size: 1–32")
    if not args.model.strip():
        parser.error("Укажите название или путь к модели в --model")
    logging.basicConfig(level=logging.INFO)
    if shutil.which("ffmpeg") is None:
        print("FFmpeg не найден в PATH. Проверьте запуск по инструкции docs/docker.md.")
        return 2
    try:
        engine = GigaAMEngine(
            device=args.device,
            model=args.model.strip(),
            vad_model=os.getenv("SKYNET_STT_VAD_MODEL", "").strip() or STT_VAD_MODEL,
            diar_model=os.getenv("SKYNET_DIARIZATION_MODEL", "").strip() or DIAR_MODEL,
            batch_size=args.batch_size,
        )
        with ThreadingHTTPServer(
            (args.host, args.port),
            make_handler(engine, os.getenv("SKYNET_STT_TOKEN")),
        ) as server:
            server.daemon_threads = True
            print(
                f"STT готов: http://127.0.0.1:{args.port}, {engine.device}, {args.model}",
                flush=True,
            )
            server.serve_forever()
    except KeyboardInterrupt:
        return 0
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        print(
            f"STT не запущен ({type(exc).__name__}). Проверьте stt-extra, HF_TOKEN, модели GigaAM и CUDA."
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
