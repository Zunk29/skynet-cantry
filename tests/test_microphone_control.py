import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from skynet_audio.storage import read_json, write_json
from skynet_llm.signal import microphone
from skynet_llm.signal.errors import AppError


class MicrophoneTests(unittest.TestCase):
    def test_command_requires_live_bridge_and_stop_targets_owner(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict("os.environ", {"AUDIO_DATA_DIR": directory}),
        ):
            session = SimpleNamespace(id="1")
            manager = SimpleNamespace(external_id="manager-001")
            with self.assertRaises(AppError):
                microphone.start(session, manager)
            write_json(
                Path(directory) / "microphone-status.json",
                {"state": "idle", "heartbeat": time.time()},
            )
            microphone.start(session, manager)
            command = Path(directory) / "microphone-request.json"
            self.assertEqual(read_json(command)["session_id"], "1")
            write_json(
                Path(directory) / "microphone-status.json",
                {"state": "waiting", "session_id": "1", "heartbeat": time.time()},
            )
            microphone.stop("2")
            self.assertEqual(read_json(command)["session_id"], "1")
            microphone.stop("1")
            self.assertIsNone(read_json(command)["session_id"])
