"""Run the real audio smoke checks with caller-supplied WAV files."""

import argparse
import os
import shutil
import tempfile
import threading
from pathlib import Path
from uuid import uuid4

import httpx
from dotenv import load_dotenv

from skynet_audio.capture import tokens
from skynet_audio.config import load_config
from skynet_audio.server import STT_MODEL, STT_VAD_MODEL, wav_duration
from skynet_audio.storage import read_json, write_json
from skynet_audio.stt import enroll, transcribe
from skynet_audio.worker import run_worker


def check(condition, message):
    if not condition:
        raise SystemExit(message)


def check_asr(args):
    import gigaam

    duration = wav_duration(args.wav)
    model = gigaam.load_model(args.model, device=args.device)
    check(isinstance(model, gigaam.GigaAMASR), "Нужна одновыходная модель GigaAM ASR")
    result = model.transcribe_longform(
        str(args.wav),
        word_timestamps=True,
        fr_batch_size=1,
        vad_batch_size=1,
        vad_model_path=args.vad_model,
    )
    text = " ".join(s.text for s in result.segments).strip()
    words = [word for segment in result.segments for word in segment.words or ()]
    print(text)
    for word in words:
        print(f"{word.start:.3f}–{word.end:.3f}  {word.text}")
    check(tokens(text) == tokens(args.expected), "Текст не совпал с эталоном")
    check(
        words and tokens(" ".join(w.text for w in words)) == tokens(text),
        "Отсутствуют временные метки для части текста",
    )
    previous_start = 0.0
    for word in words:
        check(
            previous_start <= word.start < word.end <= duration + 0.001,
            f"Некорректный интервал слова: {word.text}",
        )
        previous_start = word.start
    print(f"ASR OK: {args.model}, {duration:.3f} с, {len(words)} слов")


def check_pipeline(args):
    os.environ["DATABASE_URL"] = ""
    config = load_config(args.config)
    duration = wav_duration(args.wav)
    wav_duration(args.enrollment)
    with tempfile.TemporaryDirectory(prefix="skynet-stt-smoke-") as temporary:
        root = Path(temporary)
        config = config.model_copy(update={"data_dir": str(root)})
        enrollment = transcribe(args.enrollment, config)
        token = os.getenv("SKYNET_STT_TOKEN")
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        with httpx.Client(trust_env=False, timeout=10) as client:
            response = client.get(
                config.stt_url.rstrip("/") + "/health", headers=headers
            )
            response.raise_for_status()
        health = response.json()
        check(health.get("status") == "ready", f"STT не готов: {health}")
        if args.device:
            check(health.get("device") == args.device, f"Неверное устройство: {health}")
        print(f"GET /health: {health}")

        visit_id, person_id = uuid4().hex, "smoke-manager"
        enroll(root, enrollment, person_id, "Учебный голос", "manager")
        folder = root / "visits" / visit_id
        folder.mkdir(parents=True)
        shutil.copyfile(args.wav, folder / "audio.wav")
        write_json(
            folder / "capture.json",
            {"visit_id": visit_id, "status": "ready", "end_reason": "manual"},
        )
        run_worker(config, threading.Event(), once=True)
        job = read_json(folder / "job.json")
        check(
            job.get("status") == "needs_review"
            and "unconfirmed_ending" in job["flags"],
            f"Worker не обработал WAV до ручной проверки: {job}",
        )
        transcript_path = folder / "transcript.txt"
        check(transcript_path.is_file(), f"Worker не сохранил реплики: {job}")
        print(transcript_path.read_text(encoding="utf-8"), end="")
        trace = read_json(folder / "transcript.json")
        stt, identities = trace["stt"], trace["identities"]
        check(
            stt["embedding_model"] == enrollment.embedding_model,
            "Модель голосового профиля отличается от модели диалога",
        )
        labels = {segment["speaker"] for segment in stt["segments"]}
        check(
            len(labels) == 2 and None not in labels, f"Ожидались два голоса: {labels}"
        )
        for role, positions in (
            ("manager", args.manager_at),
            ("visitor", args.visitor_at),
        ):
            expected_id = person_id if role == "manager" else None
            for position in positions:
                check(0 <= position < duration, f"Точка {position:g} с вне WAV")
                speakers = {
                    segment["speaker"]
                    for segment in stt["segments"]
                    if segment["start"] <= position < segment["end"]
                }
                check(
                    len(speakers) == 1
                    and all(
                        identities[s]["role"] == role
                        and identities[s]["person_id"] == expected_id
                        for s in speakers
                    ),
                    f"{position:g} с: ожидалась роль {role}, получены метки {speakers}",
                )
        print(f"Worker OK: два голоса, профиль совпал, модель {stt['embedding_model']}")


def main():
    load_dotenv(
        Path.cwd() / ".env", encoding="utf-8-sig", override=False, interpolate=False
    )
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    asr = commands.add_parser("asr", help="Проверить GigaAM без диаризации")
    asr.add_argument("wav", type=Path)
    asr.add_argument("--expected", required=True)
    asr.add_argument(
        "--model", default=os.getenv("SKYNET_STT_MODEL", "").strip() or STT_MODEL
    )
    asr.add_argument(
        "--vad-model",
        default=os.getenv("SKYNET_STT_VAD_MODEL", "").strip() or STT_VAD_MODEL,
    )
    asr.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    pipeline = commands.add_parser(
        "pipeline", help="Проверить STT HTTP и локальный worker"
    )
    pipeline.add_argument("wav", type=Path)
    pipeline.add_argument("--enrollment", type=Path, required=True)
    pipeline.add_argument("--manager-at", type=float, nargs="+", required=True)
    pipeline.add_argument("--visitor-at", type=float, nargs="+", required=True)
    pipeline.add_argument("--config", type=Path, default=Path("audio-config.json"))
    pipeline.add_argument("--device", choices=("cpu", "cuda"))
    args = parser.parse_args()
    if args.command == "asr":
        check_asr(args)
    else:
        check_pipeline(args)


if __name__ == "__main__":
    main()
