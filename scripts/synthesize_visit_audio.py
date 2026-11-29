"""Generate 20 Russian teaching conversations, or verify the existing WAV set.

Generation: macOS Milena voice, edge-tts, FFmpeg, network access.
Validation (--check) needs only Python's standard library.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import subprocess
import wave
from collections import Counter
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "examples" / "audio" / "visits-20"
CACHE = ROOT / ".local" / "tts-cache"
RATE = 16000
VOICES = {"manager": "ru-RU-SvetlanaNeural", "visitor": "Milena (Russian (Russia))"}
COUNTS = {
    "application_created": 8,
    "contract_termination": 4,
    "other": 4,
    "application_declined": 4,
}
CATEGORIES = {
    "application_created": "green",
    "contract_termination": "red",
    "other": "gray",
    "application_declined": "red",
}


def load_dialogues() -> list[dict]:
    cases = json.loads((OUTPUT / "dialogues.json").read_text(encoding="utf-8"))
    if Counter(case["group"] for case in cases) != COUNTS:
        raise ValueError(
            "Expected exactly 8 applications, 4 terminations, 4 other, 4 refusals"
        )
    if len({case["id"] for case in cases}) != 20:
        raise ValueError("Dialogue IDs must be unique")
    if len({json.dumps(case["turns"], ensure_ascii=False) for case in cases}) != 20:
        raise ValueError("Dialogues must be different")
    for case in cases:
        if not 10 <= len(case["turns"]) <= 20:
            raise ValueError("Each visit needs a complete conversation")
        for role, text in case["turns"]:
            if role not in VOICES or not isinstance(text, str) or not text.strip():
                raise ValueError("Invalid speaker or empty speech")
        if (
            case["turns"][0][0] != "manager"
            or "до свидания" not in case["turns"][-1][1].casefold()
        ):
            raise ValueError("Greeting and ending are required")
    return cases


async def synthesize() -> None:
    import edge_tts

    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise RuntimeError("FFmpeg is required")
    if shutil.which("say") is None:
        raise RuntimeError("macOS say with the Russian Milena voice is required")
    cases = load_dialogues()
    CACHE.mkdir(parents=True, exist_ok=True)
    semaphore = asyncio.Semaphore(1)

    async def speech(role: str, text: str, speed: str) -> bytes:
        key = sha256(
            json.dumps([VOICES[role], speed, text], ensure_ascii=False).encode()
        ).hexdigest()
        source = CACHE / f"{key}{'.aiff' if role == 'visitor' else '.mp3'}"
        pcm = CACHE / f"{key}.pcm"
        async with semaphore:
            if not pcm.exists():
                if role == "visitor" and not source.exists():
                    temporary = source.with_suffix(".part.aiff")
                    await asyncio.to_thread(
                        subprocess.run,
                        [
                            "say",
                            "-v",
                            VOICES[role],
                            "-r",
                            str(round(175 * (1 + int(speed.removesuffix("%")) / 100))),
                            "-o",
                            str(temporary),
                            text,
                        ],
                        check=True,
                        capture_output=True,
                    )
                    temporary.replace(source)
                elif not source.exists():
                    temporary = source.with_suffix(".part")
                    for attempt in range(3):
                        try:
                            await edge_tts.Communicate(
                                text,
                                VOICES[role],
                                rate=speed,
                                connect_timeout=20,
                                receive_timeout=60,
                            ).save(str(temporary))
                            temporary.replace(source)
                            break
                        except Exception:
                            if attempt == 2:
                                raise
                            await asyncio.sleep(2**attempt)
                temporary_pcm = pcm.with_suffix(".part")
                await asyncio.to_thread(
                    subprocess.run,
                    [
                        ffmpeg,
                        "-nostdin",
                        "-v",
                        "error",
                        "-y",
                        "-i",
                        str(source),
                        "-ar",
                        str(RATE),
                        "-ac",
                        "1",
                        "-f",
                        "s16le",
                        "-acodec",
                        "pcm_s16le",
                        str(temporary_pcm),
                    ],
                    check=True,
                    capture_output=True,
                )
                temporary_pcm.replace(pcm)
            result = pcm.read_bytes()
            if len(result) < RATE // 2 or len(result) % 2:
                raise ValueError("Speech segment is empty or truncated")
            return result

    entries = []
    for index, case in enumerate(cases):
        name = f"{case['id']}_{case['group']}"
        # Every case gets a different rhythm, with one consistent manager voice.
        client_speed = ["-6%", "+0%", "+5%", "-3%", "+3%"][index % 5]
        audio = await asyncio.gather(
            *(
                speech(role, text, "+0%" if role == "manager" else client_speed)
                for role, text in case["turns"]
            )
        )
        temporary = OUTPUT / f"{name}.wav.part"
        replies = []
        with wave.open(str(temporary), "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(RATE)
            output.writeframes(b"\0" * RATE * 2)
            for number, ((role, text), frames) in enumerate(
                zip(case["turns"], audio), 1
            ):
                start = output.tell() * 1000 // RATE
                output.writeframes(frames)
                end = output.tell() * 1000 // RATE
                replies.append(
                    {
                        "id": f"R{number:03d}",
                        "role": role,
                        "text": text,
                        "voice": VOICES[role],
                        "start_ms": start,
                        "end_ms": end,
                    }
                )
                output.writeframes(b"\0" * int(RATE * 0.45) * 2)
            # The audio capture pipeline waits for three seconds after a farewell.
            output.writeframes(b"\0" * RATE * 2 * 4)
        target = OUTPUT / f"{name}.wav"
        temporary.replace(target)
        (OUTPUT / f"{name}.txt").write_text(
            "\n".join(
                f"{reply['id']} | {'МЕНЕДЖЕР' if reply['role'] == 'manager' else 'ПОСЕТИТЕЛЬ'} | @{reply['start_ms']}-{reply['end_ms']} | {reply['text']}"
                for reply in replies
            )
            + "\n",
            encoding="utf-8",
        )
        with wave.open(str(target), "rb") as stream:
            duration = stream.getnframes() / RATE
        entries.append(
            {
                "id": case["id"],
                "title": case["title"],
                "wav": target.name,
                "transcript": f"{name}.txt",
                "expectedOutcome": case["group"],
                "expectedCategory": CATEGORIES[case["group"]],
                "clientType": case["clientType"],
                "sourceCoverage": "complete",
                "sourceOccurredAt": (
                    datetime(2026, 11, 29, 9, tzinfo=timezone.utc)
                    + timedelta(minutes=index * 3)
                ).isoformat(),
                "durationSeconds": round(duration, 3),
                "sha256": sha256(target.read_bytes()).hexdigest(),
                "replies": replies,
            }
        )
        print(f"{target.name}: {duration:.1f} s", flush=True)
    (OUTPUT / "manifest.json").write_text(
        json.dumps(
            {
                "synthetic": True,
                "format": {
                    "codec": "PCM signed 16-bit little endian",
                    "sampleRate": RATE,
                    "channels": 1,
                },
                "voices": VOICES,
                "counts": COUNTS,
                "files": entries,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    check_audio()


def check_audio() -> None:
    cases = load_dialogues()
    manifest = json.loads((OUTPUT / "manifest.json").read_text(encoding="utf-8"))
    if Counter(entry["expectedOutcome"] for entry in manifest["files"]) != COUNTS:
        raise ValueError("Wrong manifest counts")
    if len(list(OUTPUT.glob("*.wav"))) != 20 or len(manifest["files"]) != 20:
        raise ValueError("Expected exactly 20 WAV files")
    for case, entry in zip(cases, manifest["files"]):
        path = OUTPUT / entry["wav"]
        with wave.open(str(path), "rb") as source:
            if (
                source.getnchannels(),
                source.getsampwidth(),
                source.getframerate(),
                source.getcomptype(),
            ) != (1, 2, RATE, "NONE"):
                raise ValueError(f"Wrong WAV format: {path}")
            duration = source.getnframes() / RATE
            frames = source.readframes(source.getnframes())
        if (
            duration < 20
            or not any(frames)
            or len(frames) != round(duration * RATE) * 2
        ):
            raise ValueError(f"Empty or truncated dialogue: {path}")
        if abs(duration - entry["durationSeconds"]) > 0.001:
            raise ValueError(f"Wrong duration: {path}")
        if sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
            raise ValueError(f"Checksum mismatch: {path}")
        if case["turns"] != [
            [reply["role"], reply["text"]] for reply in entry["replies"]
        ]:
            raise ValueError(f"Transcript mismatch: {path}")
        last = 0
        for reply in entry["replies"]:
            if not last <= reply["start_ms"] < reply["end_ms"] <= duration * 1000:
                raise ValueError(f"Invalid reply timings: {path}")
            last = reply["end_ms"]
    print(
        "PASS: 20 distinct WAV conversations; distribution 8/4/4/4; PCM16 mono 16000 Hz",
        flush=True,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify generated files without network/TTS dependencies",
    )
    if parser.parse_args().check:
        check_audio()
    else:
        asyncio.run(synthesize())


if __name__ == "__main__":
    main()
