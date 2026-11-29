"""Microphone and WAV drivers; optional native packages load only when used."""

import json
import os
import queue
import threading
import time
import wave
from pathlib import Path

from .capture import FRAME_BYTES, FRAME_SAMPLES, SAMPLE_RATE, Recorder
from .storage import process_lock, recover_recordings


class Detector:
    def __init__(self, config):
        import vosk
        import webrtcvad

        if not Path(config.vosk_model).is_dir():
            raise ValueError(
                f"Не найдена распакованная модель Vosk: {config.vosk_model}"
            )
        vosk.SetLogLevel(-1)
        # Vosk's Windows loader fails on absolute paths through a Cyrillic checkout.
        try:
            model_path = os.path.relpath(config.vosk_model)
        except ValueError:
            # shortcut: cross-drive paths stay absolute; revisit for Unicode drives.
            model_path = config.vosk_model
        self.recognizer = vosk.KaldiRecognizer(vosk.Model(model_path), SAMPLE_RATE)
        self.vad = webrtcvad.Vad(config.vad_mode)

    def feed(self, pcm):
        final = bool(self.recognizer.AcceptWaveform(pcm))
        result = json.loads(
            self.recognizer.Result() if final else self.recognizer.PartialResult()
        )
        return {
            "speech": self.vad.is_speech(pcm, SAMPLE_RATE),
            "text": result.get("text" if final else "partial", ""),
            "final": final,
        }

    def reset(self):
        self.recognizer.Reset()


def replay(path, config):
    detector = Detector(config)
    recorder = Recorder(config)
    with process_lock(Path(config.data_dir) / "capture.lock"):
        recover_recordings(Path(config.data_dir))
        try:
            with wave.open(str(path), "rb") as audio:
                if (
                    audio.getnchannels(),
                    audio.getsampwidth(),
                    audio.getframerate(),
                ) != (1, 2, SAMPLE_RATE):
                    raise ValueError("Для replay нужен WAV PCM16 mono 16000 Hz")
                while pcm := audio.readframes(FRAME_SAMPLES):
                    if len(pcm) < FRAME_BYTES:
                        pcm += b"\0" * (FRAME_BYTES - len(pcm))
                    previous = len(recorder.completed)
                    recorder.feed(pcm, **detector.feed(pcm))
                    if len(recorder.completed) != previous:
                        detector.reset()
        finally:
            recorder.finish("input_ended")
    return len(recorder.completed)


def _keyboard(commands):
    while True:
        try:
            command = input().strip().lower()
        except (EOFError, OSError):
            return
        if command in {"s", "e", "q"}:
            commands.put(command)
        if command == "q":
            return


def listen(config, stop, *, on_state=None, console=True):
    import sounddevice as sd

    sd.check_input_settings(
        device=config.device, channels=1, dtype="int16", samplerate=SAMPLE_RATE
    )
    detector = Detector(config)
    recorder = Recorder(config)
    frames = queue.Queue(maxsize=250)
    commands = queue.Queue()
    gap = threading.Event()

    def callback(indata, count, clock, status):
        if status or count != FRAME_SAMPLES:
            gap.set()
        try:
            frames.put_nowait(bytes(indata))
        except queue.Full:
            gap.set()

    with process_lock(Path(config.data_dir) / "capture.lock"):
        recovered = recover_recordings(Path(config.data_dir))
        if recovered:
            print(f"Восстановлено записей после обрыва: {recovered}")
        if console:
            threading.Thread(target=_keyboard, args=(commands,), daemon=True).start()
        print(
            "Ожидание приветствия. s + Enter: начать; e: закончить; q: выход.",
            flush=True,
        )
        try:
            with sd.RawInputStream(
                samplerate=SAMPLE_RATE,
                blocksize=FRAME_SAMPLES,
                device=config.device,
                channels=1,
                dtype="int16",
                callback=callback,
            ) as stream:
                if on_state:
                    on_state("waiting")
                last_frame_at = time.monotonic()
                while not stop.is_set():
                    if gap.is_set():
                        recorder.flag_gap()
                        raise RuntimeError(
                            "Потеря аудио: запись остановлена. Проверьте нагрузку/устройство."
                        )
                    try:
                        command = commands.get_nowait()
                    except queue.Empty:
                        command = None
                    if command == "q":
                        break
                    if command == "s":
                        recorder.start()
                        detector.reset()
                    elif command == "e":
                        recorder.finish("manual")
                        detector.reset()
                    try:
                        pcm = frames.get(timeout=1)
                    except queue.Empty:
                        if not stream.active or time.monotonic() - last_frame_at > 3:
                            recorder.flag_gap("device_disconnected")
                            raise RuntimeError(
                                "Микрофон перестал отдавать звук; запись сохранена"
                            )
                        continue
                    last_frame_at = time.monotonic()
                    previous = len(recorder.completed)
                    recorder.feed(pcm, **detector.feed(pcm))
                    if on_state:
                        on_state(recorder.state)
                    if len(recorder.completed) != previous:
                        detector.reset()
        finally:
            recorder.finish("interrupted")


def record_sample(path, *, seconds=25, device=None):
    import sounddevice as sd

    if not 10 <= seconds <= 120:
        raise ValueError("Длительность образца: 10–120 секунд")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    sd.check_input_settings(
        device=device, channels=1, dtype="int16", samplerate=SAMPLE_RATE
    )
    print(
        "Говорите обычным голосом. В записи должен быть только один человек.",
        flush=True,
    )
    with path.open("xb") as target, wave.open(target, "wb") as audio:
        audio.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        with sd.RawInputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="int16",
            device=device,
        ) as stream:
            for _ in range(seconds * SAMPLE_RATE // FRAME_SAMPLES):
                pcm, overflowed = stream.read(FRAME_SAMPLES)
                if overflowed:
                    raise RuntimeError(
                        "Потеря звука в образце; удалите файл и запишите заново"
                    )
                audio.writeframesraw(bytes(pcm))
