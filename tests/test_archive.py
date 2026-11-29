import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from skynet_audio.storage import read_json, write_json
from skynet_llm.signal.archive import unpack_visits
from skynet_llm.signal.import_sources import ImportSourceError


class ArchiveTests(unittest.TestCase):
    def test_single_speaker_is_sent_to_analyzer(self):
        from types import SimpleNamespace

        from skynet_llm.signal.analysis import LocalAnalysisAdapter
        from skynet_llm.signal.real_adapters import ProductionAnalysisAdapter

        adapter = ProductionAnalysisAdapter(SimpleNamespace(model_id="test"))
        with patch.object(
            LocalAnalysisAdapter, "analyze", return_value="called"
        ) as analyze:
            result = adapter.analyze(
                SimpleNamespace(replies=[SimpleNamespace(role="unknown")]),
                visit_id="one",
                shift_id="1",
            )
            self.assertEqual(result, "called")
            analyze.assert_called_once()

    def test_only_text_is_imported_without_reference_answers(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(
                "one.txt", "МЕНЕДЖЕР: Добрый день.\nКЛИЕНТ: Нужен интернет."
            )
            archive.writestr("manifest.json", '{"expectedOutcome":"submitted"}')
        result = json.loads(unpack_visits(buffer.getvalue(), "2026-11-29T10:00:00Z"))
        self.assertEqual(len(result["visits"]), 1)
        self.assertNotIn("outcome", result["visits"][0])
        self.assertEqual(result["visits"][0]["replies"][0]["role"], "manager")

    def test_invalid_archive_rejected(self):
        with self.assertRaises(ImportSourceError):
            unpack_visits(b"bad", None)

    def test_windows_temporary_share_violation_is_retried(self):
        import os

        replace = os.replace
        calls = 0

        def transient(source, target):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise PermissionError("shared reader")
            replace(source, target)

        with (
            tempfile.TemporaryDirectory() as directory,
            patch("skynet_audio.storage.os.replace", side_effect=transient),
        ):
            path = Path(directory) / "status.json"
            write_json(path, {"state": "waiting"})
            self.assertEqual(read_json(path)["state"], "waiting")
            self.assertEqual(calls, 2)
