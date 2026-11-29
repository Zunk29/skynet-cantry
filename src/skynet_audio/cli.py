"""Commands for local recording, voice enrollment and recoverable analysis."""

import argparse
import logging
import re
import threading
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv

from skynet_llm import analyze_txt

from .config import load_config
from .storage import process_lock, read_json, write_json
from .stt import Transcription, enroll, transcribe
from .worker import export_transcript, run_worker

logger = logging.getLogger(__name__)


def visit_folder(config, identifier):
    if not re.fullmatch(r"[a-f0-9]{32}", identifier):
        raise ValueError("Нужен ID визита из 32 hex-символов")
    folder = Path(config.data_dir) / "visits" / identifier
    if not (folder / "capture.json").is_file():
        raise ValueError("Визит не найден")
    return folder


def manual_review(config, args):
    folder = visit_folder(config, args.visit_id)
    capture = read_json(folder / "capture.json")
    result = Transcription.model_validate(read_json(folder / "transcript.json")["stt"])
    identities = {}
    for mapping in args.role:
        label, separator, role = mapping.partition("=")
        if not separator or role not in {"manager", "visitor"} or label in identities:
            raise ValueError(
                "Роль задаётся как SPEAKER_00=manager или SPEAKER_01=visitor"
            )
        identities[label] = {"role": role, "person_id": None}
    labels = {s.speaker for s in result.segments}
    if None in labels or set(identities) != labels:
        raise ValueError(
            "Нужно назначить роли всем голосам; неразмеченные сегменты исправьте в STT JSON"
        )
    if sum(v["role"] == "manager" for v in identities.values()) != 1:
        raise ValueError("Нужно указать ровно одного менеджера")
    if args.source_coverage == "complete" and (
        capture.get("quality_flags") or capture.get("end_reason") != "farewell"
    ):
        raise ValueError(
            "Запись с обрывом/аварийным завершением нельзя отметить complete"
        )
    (folder / "transcript.reviewed.txt").write_text(
        export_transcript(result, identities), encoding="utf-8"
    )
    write_json(
        folder / "review.json",
        {
            "identities": identities,
            "source_coverage": args.source_coverage,
            "note": args.note,
            "boundary_review": "manual",
        },
    )
    payload = analyze_txt(
        folder / "transcript.reviewed.txt",
        source_coverage=args.source_coverage,
        visit_id=capture["visit_id"],
        shift_id=capture.get("shift_id"),
    )
    write_json(folder / "analysis.reviewed.json", payload)
    write_json(
        folder / "job.json",
        {"status": "reviewed", "analysis_file": "analysis.reviewed.json"},
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("audio-config.json"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("devices", help="Список микрофонов")
    live = commands.add_parser("listen", help="Запись по фразам + фоновый worker")
    live.add_argument("--capture-only", action="store_true")
    process = commands.add_parser("process", help="Обработка локальной очереди")
    process.add_argument("--once", action="store_true")
    playback = commands.add_parser("replay", help="Разделить готовый WAV через Vosk")
    playback.add_argument("wav", type=Path)
    sample = commands.add_parser("record-sample", help="Записать голосовой образец")
    sample.add_argument("wav", type=Path)
    sample.add_argument("--seconds", type=int, default=25)
    register = commands.add_parser("enroll", help="Зарегистрировать голос через STT")
    register.add_argument("wav", type=Path)
    register.add_argument("--person-id", required=True)
    register.add_argument("--name", required=True)
    register.add_argument("--role", choices=["manager", "visitor"], default="manager")
    register.add_argument("--replace", action="store_true")
    commands.add_parser("status", help="Показать состояния визитов")
    retry = commands.add_parser(
        "retry", help="Повторить обработку с сохранённого этапа"
    )
    retry.add_argument("visit_id")
    review = commands.add_parser(
        "review", help="После прослушивания назначить роли и запустить LLM"
    )
    review.add_argument("visit_id")
    review.add_argument("--role", action="append", required=True)
    review.add_argument(
        "--source-coverage",
        choices=["unknown", "excerpt", "complete"],
        default="unknown",
    )
    review.add_argument("--note", required=True)
    args = parser.parse_args(argv)
    load_dotenv(override=False, interpolate=False)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    stop = threading.Event()
    worker = None
    try:
        if args.command == "devices":
            import sounddevice as sd

            print(sd.query_devices())
            return 0
        config = load_config(args.config)
        root = Path(config.data_dir)
        if args.command == "listen":
            from .runtime import listen

            if not args.capture_only:

                def work():
                    try:
                        run_worker(config, stop)
                    except Exception as exc:  # noqa: BLE001 - stop capture if worker dies
                        logger.error("Worker остановлен (%s)", type(exc).__name__)
                        stop.set()

                worker = threading.Thread(target=work, daemon=True)
                worker.start()
            listen(config, stop)
        elif args.command == "process":
            run_worker(config, stop, once=args.once)
        elif args.command == "replay":
            from .runtime import replay

            print(f"Выделено записей: {replay(args.wav, config)}")
        elif args.command == "record-sample":
            from .runtime import record_sample

            record_sample(args.wav, seconds=args.seconds, device=config.device)
        elif args.command == "enroll":
            result = transcribe(args.wav, config)
            enroll(
                root, result, args.person_id, args.name, args.role, replace=args.replace
            )
            print(f"Голос зарегистрирован: {args.person_id}")
        elif args.command == "status":
            for folder in sorted((root / "visits").glob("*")):
                if (folder / "capture.json").is_file():
                    capture = read_json(folder / "capture.json")
                    job = (
                        read_json(folder / "job.json")
                        if (folder / "job.json").is_file()
                        else {}
                    )
                    print(
                        folder.name,
                        capture["status"],
                        job.get("status", "pending"),
                        job.get("error_type", ""),
                    )
        elif args.command in {"retry", "review"}:
            with process_lock(root / "worker.lock"):
                folder = visit_folder(config, args.visit_id)
                if args.command == "retry":
                    analysis = folder / "analysis.json"
                    if analysis.exists():
                        analysis.rename(
                            folder / f"analysis.previous-{uuid4().hex}.json"
                        )
                    write_json(folder / "job.json", {"status": "retry", "attempts": 0})
                else:
                    manual_review(config, args)
    except KeyboardInterrupt:
        return 0
    except Exception as exc:  # noqa: BLE001 - CLI boundary for optional native drivers
        # Audio CLI errors are local; remote exceptions never expose response bodies.
        if isinstance(exc, (ValueError, FileNotFoundError, RuntimeError)):
            print(f"Ошибка: {exc}")
        else:
            print(
                f"Ошибка ({type(exc).__name__}). Проверьте окружение и инструкцию docs/audio.md."
            )
        return 2
    finally:
        stop.set()
        if worker:
            worker.join(timeout=3)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
