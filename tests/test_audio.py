"""Audio boundaries, durable jobs and the STT wire contract without ML downloads."""

import json
import struct
import tempfile
import threading
import types
import unittest
import wave
from contextlib import chdir
from pathlib import Path
from unittest.mock import Mock, patch

import httpx

from skynet_audio.capture import FRAME_BYTES, Recorder, phrase_in
from skynet_audio.cli import main
from skynet_audio.config import AudioConfig, load_config
from skynet_audio.server import (
    GigaAMEngine,
    make_handler,
    speaker_segments,
    wav_duration,
)
from skynet_audio.server import main as stt_main
from skynet_audio.storage import process_lock, read_json, recover_recordings, write_json
from skynet_audio.stt import Transcription, enroll, identify, transcribe
from skynet_audio.worker import export_transcript, process_visit, run_once


def result(*, duration=30.0, second=True, model="test-voice-v1"):
    segments = [
        {
            "start": 0.1,
            "end": 12.0,
            "speaker": "SPEAKER_00",
            "text": "Добрый день. Чем могу помочь?",
        }
    ]
    embeddings = {"SPEAKER_00": [1.0, 0.0, 0.0]}
    if second:
        segments.append(
            {
                "start": 15.0,
                "end": 29.0,
                "speaker": "SPEAKER_01",
                "text": "Спасибо, до свидания.",
            }
        )
        embeddings["SPEAKER_01"] = [0.0, 1.0, 0.0]
    return Transcription(
        language="ru",
        duration=duration,
        model="fake-asr",
        embedding_model=model,
        segments=segments,
        embeddings=embeddings,
    )


def wav_file(path, seconds=1):
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        audio.writeframes(b"\0\0" * (16000 * seconds))


class AudioTests(unittest.TestCase):
    def setUp(self):
        environment = patch.dict("os.environ")
        environment.start()
        self.addCleanup(environment.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = AudioConfig(
            data_dir=str(self.root),
            pre_roll_seconds=0.1,
            closing_silence_seconds=0.1,
            farewell_tail_seconds=0.1,
            silence_timeout_seconds=0.5,
            max_duration_seconds=2.0,
        )
        self.recorder = Recorder(self.config, on_event=lambda message: None)
        self.addCleanup(lambda: self.recorder.finish("test_cleanup"))

    def feed(self, *, text="", final=False, speech=False, value=0):
        pcm = struct.pack("<h", value) * (FRAME_BYTES // 2)
        self.recorder.feed(pcm, text=text, final=final, speech=speech)

    def start(self):
        self.feed(text="Добрый день", speech=True)

    def visit(self):
        self.start()
        folder = self.recorder.finish("farewell")
        wav_file(folder / "audio.wav", seconds=30)
        return folder

    def register_manager(self):
        enroll(self.root, result(second=False), "manager-1", "Менеджер", "manager")

    def test_phrase_matches_words_and_normalizes(self):
        self.assertEqual(phrase_in("ДОБРЫЙ, ДЕНЬ!", ["добрый день"]), "добрый день")
        self.assertIsNone(phrase_in("предобрый день", ["добрый день"]))
        self.assertIsNone(phrase_in("день добрый", ["добрый день"]))

    def test_preroll_contains_trigger_frame_once(self):
        for value in range(1, 7):
            self.feed(value=value)
        self.feed(text="добрый день", speech=True, value=7)
        self.feed(value=8)
        folder = self.recorder.finish("manual")
        with wave.open(str(folder / "audio.wav"), "rb") as audio:
            values = struct.unpack(
                "<" + "h" * audio.getnframes(), audio.readframes(audio.getnframes())
            )
        self.assertEqual(
            [values[i] for i in range(0, len(values), 320)], [3, 4, 5, 6, 7, 8]
        )

    def test_repeated_greetings_do_not_split(self):
        self.start()
        for _ in range(10):
            self.feed(text="добрый день", speech=True)
        self.assertEqual(self.recorder.state, "recording")
        self.assertEqual(len(list((self.root / "visits").iterdir())), 1)

    def test_partial_farewell_cannot_close(self):
        self.start()
        self.feed(text="до свидания", final=False, speech=True)
        for _ in range(8):
            self.feed()
        self.assertEqual(self.recorder.state, "recording")

    def test_five_second_tail_ignores_speech_and_silence(self):
        self.recorder.config = self.config.model_copy(
            update={"farewell_tail_seconds": 5.0, "max_duration_seconds": 30.0}
        )
        self.start()
        self.feed(text="до свидания", final=True, speech=True)
        for _ in range(249):
            self.feed(text="продолжение", final=True, speech=True)
        self.assertEqual(self.recorder.state, "closing")
        self.feed(speech=True)
        self.assertEqual(self.recorder.state, "waiting")

    def test_final_farewell_keeps_fixed_tail(self):
        self.start()
        self.feed(text="до свидания", final=True, speech=True)
        for _ in range(8):
            self.feed()
        self.assertEqual(self.recorder.state, "waiting")
        capture = read_json(self.recorder.completed[0] / "capture.json")
        self.assertEqual(capture["end_reason"], "farewell")

    def test_continuation_does_not_cancel_farewell(self):
        self.start()
        self.feed(text="до свидания", final=True, speech=True)
        self.feed(text="подождите еще вопрос", final=True, speech=True)
        for _ in range(8):
            self.feed()
        self.assertEqual(self.recorder.state, "waiting")

    def test_farewell_followed_by_question_still_closes(self):
        self.start()
        self.feed(text="до свидания подождите еще вопрос", final=True, speech=True)
        for _ in range(8):
            self.feed()
        self.assertEqual(self.recorder.state, "waiting")

    def test_second_farewell_kept_in_same_file(self):
        self.start()
        self.feed(text="до свидания", final=True, speech=True)
        self.feed(text="до свидания", final=True, speech=True)
        for _ in range(8):
            self.feed()
        self.assertEqual(len(self.recorder.completed), 1)

    def test_silence_timeout_is_reviewable(self):
        self.start()
        for _ in range(30):
            self.feed()
        capture = read_json(self.recorder.completed[0] / "capture.json")
        self.assertIn("silence_timeout", capture["quality_flags"])

    def test_duration_limit_with_continuous_speech(self):
        self.start()
        for _ in range(110):
            self.feed(speech=True)
        capture = read_json(self.recorder.completed[0] / "capture.json")
        self.assertEqual(capture["end_reason"], "max_duration")

    def test_gap_persisted_before_close(self):
        self.start()
        self.recorder.flag_gap()
        self.assertIn(
            "audio_gap",
            read_json(self.recorder.folder / "capture.json")["quality_flags"],
        )

    def test_disconnected_microphone_closes_active_recording(self):
        from skynet_audio.runtime import listen

        class Stream:
            active = False

            def __init__(self, **kwargs):
                self.callback = kwargs["callback"]

            def __enter__(self):
                self.callback(b"\0" * FRAME_BYTES, 320, None, False)
                return self

            def __exit__(self, *args):
                return False

        fake_sd = types.SimpleNamespace(
            check_input_settings=lambda **kwargs: None, RawInputStream=Stream
        )
        detector = Mock()
        detector.feed.return_value = {
            "speech": True,
            "text": "добрый день",
            "final": False,
        }
        with (
            patch.dict("sys.modules", {"sounddevice": fake_sd}),
            patch("skynet_audio.runtime.Detector", return_value=detector),
            patch("skynet_audio.runtime._keyboard"),
            self.assertRaises(RuntimeError),
        ):
            listen(self.config, threading.Event())
        folder = next((self.root / "visits").iterdir())
        self.assertTrue((folder / "audio.wav").is_file())
        self.assertIn(
            "device_disconnected", read_json(folder / "capture.json")["quality_flags"]
        )

    def test_recording_recovery_repairs_header(self):
        self.start()
        self.feed(value=100)
        folder = self.recorder.folder
        # Simulate process death without allowing Wave_write to fix its header.
        self.recorder.handle.flush()
        self.recorder.writer._file = None
        self.recorder.handle.close()
        self.recorder.writer = self.recorder.handle = None
        self.recorder.state = "waiting"
        self.assertEqual(recover_recordings(self.root), 1)
        with wave.open(str(folder / "audio.wav"), "rb") as audio:
            self.assertEqual(audio.getnframes(), 640)
        self.assertEqual(
            read_json(folder / "capture.json")["end_reason"], "interrupted"
        )
        self.assertEqual(recover_recordings(self.root), 0)

    def test_recovery_after_rename_before_metadata(self):
        folder = self.visit()
        capture = read_json(folder / "capture.json")
        capture["status"] = "recording"
        write_json(folder / "capture.json", capture)
        recover_recordings(self.root)
        self.assertEqual(read_json(folder / "capture.json")["status"], "ready")

    def test_lock_prevents_second_worker(self):
        with (
            process_lock(self.root / "worker.lock"),
            self.assertRaises(RuntimeError),
            process_lock(self.root / "worker.lock"),
        ):
            self.fail("Second worker acquired lock")

    def test_config_resolves_relative_paths(self):
        path = self.root / "config.json"
        path.write_text('{"data_dir": "data"}')
        self.assertEqual(
            load_config(path).data_dir, str((self.root / "data").resolve())
        )

    def test_config_rejects_invalid_timers(self):
        with self.assertRaises(ValueError):
            AudioConfig(closing_silence_seconds=90.0)

    def test_vosk_model_uses_env_with_json_fallback(self):
        path = self.root / "capture" / "audio.json"
        path.parent.mkdir()
        path.write_text('{"vosk_model":"bundled"}', encoding="utf-8")
        config_dir = path.parent.resolve()
        with chdir(self.root), patch.dict("os.environ", clear=True):
            self.assertEqual(load_config(path).vosk_model, str(config_dir / "bundled"))
            (self.root / ".env").write_text(
                "SKYNET_VOSK_MODEL=models/custom\n", encoding="utf-8-sig"
            )
            self.assertEqual(
                load_config(path).vosk_model, str(config_dir / "models/custom")
            )
            with patch.dict("os.environ", {"SKYNET_VOSK_MODEL": "process-model"}):
                self.assertEqual(
                    load_config(path).vosk_model, str(config_dir / "process-model")
                )

    def test_stt_model_selection_from_dotenv_with_cli_override(self):
        (self.root / ".env").write_text(
            "SKYNET_STT_MODEL=custom-asr\n"
            "SKYNET_STT_VAD_MODEL=custom-vad\n"
            "SKYNET_DIARIZATION_MODEL=custom-diarizer\n",
            encoding="utf-8-sig",
        )
        with (
            chdir(self.root),
            patch.dict(
                "os.environ", {"SKYNET_STT_VAD_MODEL": "from-process"}, clear=True
            ),
            patch("skynet_audio.server.shutil.which", return_value="ffmpeg"),
            patch("skynet_audio.server.GigaAMEngine") as engine,
            patch("skynet_audio.server.ThreadingHTTPServer"),
        ):
            for arguments, model in (
                ([], "custom-asr"),
                (["--model", "/models/gigaam.ckpt"], "/models/gigaam.ckpt"),
            ):
                with self.subTest(arguments=arguments):
                    self.assertEqual(stt_main(arguments), 0)
                    engine.assert_called_with(
                        device="auto",
                        model=model,
                        vad_model="from-process",
                        diar_model="custom-diarizer",
                        batch_size=4,
                    )

    def test_enrollment_matches_manager_and_other_is_visitor(self):
        self.register_manager()
        identities = identify(self.root, result(), self.config)
        self.assertEqual(identities["SPEAKER_00"]["person_id"], "manager-1")
        self.assertEqual(identities["SPEAKER_01"]["role"], "visitor")

    def test_embedding_model_change_does_not_match_old_profiles(self):
        self.register_manager()
        identities = identify(self.root, result(model="another-model"), self.config)
        self.assertTrue(all(i["role"] == "unknown" for i in identities.values()))

    def test_duplicate_enrollment_requires_replace(self):
        self.register_manager()
        with self.assertRaises(ValueError):
            self.register_manager()

    def test_multi_voice_enrollment_rejected(self):
        with self.assertRaises(ValueError):
            enroll(self.root, result(), "x", "X", "manager")

    def test_ambiguous_profiles_not_assigned(self):
        self.register_manager()
        enroll(self.root, result(second=False), "manager-2", "Другой", "manager")
        self.assertEqual(
            identify(self.root, result(), self.config)["SPEAKER_00"]["role"], "unknown"
        )

    def test_two_local_voices_cannot_share_one_identity(self):
        self.register_manager()
        transcription = result()
        transcription.embeddings["SPEAKER_01"] = [1.0, 0.0, 0.0]
        identities = identify(self.root, transcription, self.config)
        self.assertTrue(all(i["person_id"] is None for i in identities.values()))

    def test_worker_calls_existing_analysis_with_unknown_coverage(self):
        self.register_manager()
        folder = self.visit()
        analyze = Mock(return_value={"result": {"status": "reviewed"}})
        process_visit(
            folder, self.config, stt_call=lambda *_: result(), analyze=analyze
        )
        self.assertEqual(read_json(folder / "job.json")["status"], "done")
        self.assertEqual(analyze.call_args.kwargs["source_coverage"], "unknown")
        self.assertIn(
            "МЕНЕДЖЕР", (folder / "transcript.txt").read_text(encoding="utf-8")
        )

    def test_unknown_roles_call_llm_and_keep_warning(self):
        folder = self.visit()
        analyze = Mock(return_value={"result": {"status": "needs_review"}})
        process_visit(
            folder, self.config, stt_call=lambda *_: result(), analyze=analyze
        )
        analyze.assert_called_once()
        self.assertTrue((folder / "transcript.txt").exists())
        self.assertIn("uncertain_roles", read_json(folder / "job.json")["flags"])

    def test_interrupted_visit_blocks_llm(self):
        self.register_manager()
        self.start()
        folder = self.recorder.finish("interrupted")
        wav_file(folder / "audio.wav", seconds=30)
        analyze = Mock()
        process_visit(
            folder, self.config, stt_call=lambda *_: result(), analyze=analyze
        )
        analyze.assert_not_called()

    def test_failed_llm_retries_without_repeating_stt(self):
        self.register_manager()
        folder = self.visit()
        stt = Mock(return_value=result())
        analyze = Mock(side_effect=RuntimeError("provider down"))
        run_once(self.config, stt_call=stt, analyze=analyze)
        job = read_json(folder / "job.json")
        self.assertEqual(job["status"], "retry")
        job["next_attempt_at"] = 0
        write_json(folder / "job.json", job)
        analyze.side_effect = None
        analyze.return_value = {"result": {"status": "reviewed"}}
        run_once(self.config, stt_call=stt, analyze=analyze)
        self.assertEqual(stt.call_count, 1)

    def test_transport_error_stays_in_analysis_audit(self):
        self.register_manager()
        folder = self.visit()
        process_visit(
            folder,
            self.config,
            stt_call=lambda *_: result(),
            analyze=lambda *a, **k: {"result": {"status": "needs_review"}},
        )
        self.assertEqual(read_json(folder / "job.json")["status"], "needs_review")

    def test_retry_budget_stops_requests(self):
        folder = self.visit()
        config = self.config.model_copy(update={"max_attempts": 1})
        stt = Mock(side_effect=OSError("offline"))
        run_once(config, stt_call=stt)
        run_once(config, stt_call=stt)
        self.assertEqual(stt.call_count, 1)
        self.assertEqual(read_json(folder / "job.json")["status"], "failed")

    def test_manual_review_is_terminal_for_worker(self):
        folder = self.visit()
        write_json(folder / "job.json", {"status": "reviewed"})
        stt = Mock()
        run_once(self.config, stt_call=stt)
        stt.assert_not_called()

    def test_explicit_retry_archives_previous_analysis(self):
        folder = self.visit()
        write_json(folder / "analysis.json", {"result": {"status": "needs_review"}})
        path = self.root / "config.json"
        path.write_text(json.dumps({"data_dir": str(self.root)}))
        self.assertEqual(main(["--config", str(path), "retry", folder.name]), 0)
        self.assertFalse((folder / "analysis.json").exists())
        self.assertEqual(len(list(folder.glob("analysis.previous-*.json"))), 1)

    def test_incorrect_stt_duration_not_cached(self):
        folder = self.visit()
        transcription = result().model_copy(update={"duration": 60.0})
        with self.assertRaises(ValueError):
            process_visit(folder, self.config, stt_call=lambda *_: transcription)
        self.assertFalse((folder / "transcript.json").exists())

    def test_stt_rejects_nonfinite_embedding_and_bad_time(self):
        payload = result().model_dump()
        payload["embeddings"]["SPEAKER_00"] = [float("nan"), 1]
        with self.assertRaises(ValueError):
            Transcription.model_validate(payload)
        payload = result().model_dump()
        payload["segments"][0]["end"] = 100
        with self.assertRaises(ValueError):
            Transcription.model_validate(payload)

    def test_export_preserves_words_and_existing_parser_contract(self):
        output = export_transcript(result(), {"SPEAKER_00": {"role": "manager"}})
        self.assertIn("R001 | МЕНЕДЖЕР | @100-12000 | Добрый день.", output)
        self.assertIn("R002 | НЕИЗВЕСТНО", output)

    def test_word_speaker_change_splits_segment(self):
        aligned = {
            "segments": [
                {
                    "start": 0.0,
                    "end": 3.0,
                    "text": "Добрый день Спасибо",
                    "words": [
                        {"start": 0.0, "end": 1.0, "word": "Добрый", "speaker": "A"},
                        {"start": 1.0, "end": 2.0, "word": "день", "speaker": "A"},
                        {"start": 2.0, "end": 3.0, "word": "Спасибо", "speaker": "B"},
                    ],
                }
            ]
        }
        segments, warnings = speaker_segments(aligned, 3)
        self.assertEqual([s.speaker for s in segments], ["A", "B"])
        self.assertEqual(segments[0].text, "Добрый день")
        self.assertEqual(warnings, [])

    def test_gigaam_timestamps_and_pyannote_labels_form_the_stt_response(self):
        path = self.root / "speech.wav"
        wav_file(path, seconds=4)
        engine = GigaAMEngine.__new__(GigaAMEngine)
        engine.device = "cpu"
        engine.batch_size = 1
        engine.model_name = "v3_e2e_rnnt"
        engine.vad_model = "vad"
        engine.embedding_model = "community-1@revision"
        engine.asr = Mock()
        engine.diarizer = Mock()
        span = types.SimpleNamespace
        engine.asr.transcribe_longform.return_value = span(
            segments=[
                span(
                    text="Добрый день. Спасибо!",
                    start=0.0,
                    end=3.0,
                    words=[
                        span(text="Добрый", start=0.0, end=1.0),
                        span(text="день.", start=1.0, end=2.0),
                        span(text="Спасибо!", start=2.0, end=3.0),
                    ],
                ),
                span(
                    text="До свидания.",
                    start=3.0,
                    end=4.0,
                    words=[span(text="До свидания.", start=3.0, end=4.0)],
                ),
            ]
        )
        annotation = Mock()
        annotation.itertracks.return_value = [
            (span(start=0.0, end=2.0), None, "A"),
            (span(start=2.0, end=3.0), None, "B"),
        ]
        annotation.labels.return_value = ["B", "A"]
        engine.diarizer.return_value = span(
            speaker_diarization=annotation,
            speaker_embeddings=[
                Mock(**{"tolist.return_value": [0.0, 1.0]}),
                Mock(**{"tolist.return_value": [1.0, 0.0]}),
            ],
        )
        load_audio = Mock()
        with patch.dict(
            "sys.modules", {"torch": Mock(), "gigaam": span(load_audio=load_audio)}
        ):
            output = engine.transcribe(path)
        engine.asr.transcribe_longform.assert_called_once_with(
            str(path),
            word_timestamps=True,
            fr_batch_size=1,
            vad_batch_size=1,
            vad_model_path="vad",
        )
        engine.diarizer.assert_called_once_with(
            {
                "waveform": load_audio.return_value.unsqueeze.return_value,
                "sample_rate": 16000,
            },
            min_speakers=1,
            max_speakers=4,
        )
        self.assertEqual(output.schema_version, "skynet.stt.v1")
        self.assertEqual(output.model, "v3_e2e_rnnt")
        self.assertEqual(
            [(s.start, s.end, s.speaker, s.text) for s in output.segments],
            [
                (0.0, 2.0, "A", "Добрый день."),
                (2.0, 3.0, "B", "Спасибо!"),
                (3.0, 4.0, None, "До свидания."),
            ],
        )
        self.assertEqual(output.embeddings, {"B": [0.0, 1.0], "A": [1.0, 0.0]})
        self.assertEqual(output.warnings, ["unaligned_or_unassigned_words"])

    def test_unaligned_words_preserve_original_text(self):
        segments, warnings = speaker_segments(
            {
                "segments": [
                    {
                        "start": 0,
                        "end": 1,
                        "text": "500 рублей",
                        "words": [{"word": "500"}],
                    }
                ]
            },
            1,
        )
        self.assertEqual(segments[0].text, "500 рублей")
        self.assertIsNone(segments[0].speaker)
        self.assertTrue(warnings)

    def test_alignment_cannot_silently_drop_numbers(self):
        segments, warnings = speaker_segments(
            {
                "segments": [
                    {
                        "start": 0,
                        "end": 1,
                        "text": "500 рублей",
                        "words": [
                            {"word": "рублей", "start": 0, "end": 1, "speaker": "A"},
                        ],
                    }
                ]
            },
            1,
        )
        self.assertEqual(segments[0].text, "500 рублей")
        self.assertTrue(warnings)

    def test_api_accepts_actual_httpx_wav_upload(self):
        from http.server import ThreadingHTTPServer

        engine = Mock(model_name="fake", device="cpu")
        engine.transcribe.return_value = result()
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(engine, "test-token")
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        path = self.root / "sample.wav"
        wav_file(path)
        config = self.config.model_copy(
            update={"stt_url": f"http://127.0.0.1:{server.server_port}"}
        )
        from unittest.mock import patch

        with patch.dict("os.environ", {"SKYNET_STT_TOKEN": "test-token"}):
            self.assertEqual(transcribe(path, config).language, "ru")
        with httpx.Client(trust_env=False) as client:
            self.assertEqual(client.get(config.stt_url + "/health").status_code, 401)
            response = client.post(
                config.stt_url + "/transcribe",
                headers={"Authorization": "Bearer test-token"},
                content=b"bad",
            )
            self.assertEqual(response.status_code, 413)

    def test_wav_validation_detects_truncation(self):
        path = self.root / "test.wav"
        wav_file(path)
        self.assertEqual(wav_duration(path), 1)
        path.write_bytes(path.read_bytes()[:-10])
        with self.assertRaises(ValueError):
            wav_duration(path)

    def test_visit_id_prevents_path_traversal(self):
        path = self.root / "config.json"
        path.write_text(json.dumps({"data_dir": str(self.root)}))
        self.assertEqual(main(["--config", str(path), "retry", "../secret"]), 2)

    def test_stt_checks_ffmpeg_before_downloading_models(self):
        from skynet_audio.server import main as server_main

        with patch("skynet_audio.server.shutil.which", return_value=None):
            self.assertEqual(server_main([]), 2)

    def test_detector_uses_relative_model_path_for_cyrillic_checkout(self):
        import os

        from skynet_audio.runtime import Detector

        with tempfile.TemporaryDirectory(dir=Path.cwd()) as model_path:
            config = self.config.model_copy(update={"vosk_model": model_path})
            vosk = Mock()
            with patch.dict("sys.modules", {"vosk": vosk, "webrtcvad": Mock()}):
                Detector(config)
            vosk.Model.assert_called_once_with(os.path.relpath(model_path))


if __name__ == "__main__":
    unittest.main()
