"""Test the terminal key setter using dummy secrets in an isolated directory."""

import shutil
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from dotenv import dotenv_values

POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")
SCRIPT = Path(__file__).resolve().parents[1] / "scripts/set_llm_key.ps1"


@unittest.skipUnless(POWERSHELL, "PowerShell is required")
class KeyScriptTests(unittest.TestCase):
    def test_hidden_input_roundtrip_preserves_settings_and_rejects_invalid_key(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = root / "scripts"
            scripts.mkdir()
            shutil.copyfile(SCRIPT, scripts / SCRIPT.name)
            (root / ".env.example").write_text(
                "LLM_BASE_URL=https://example.test/v1\nLLM_MODEL=test-model\nLLM_API_KEY=\n",
                encoding="utf-8",
            )

            def run(key):
                (root / "dummy-key.txt").write_text(key, encoding="ascii")
                runner = root / "runner.ps1"
                runner.write_text(
                    "$ErrorActionPreference='Stop'\n"
                    "function Read-Host { param($Prompt, [switch]$AsSecureString)\n"
                    "ConvertTo-SecureString ([IO.File]::ReadAllText((Join-Path $PSScriptRoot 'dummy-key.txt'))) -AsPlainText -Force }\n"
                    "& (Join-Path $PSScriptRoot 'scripts/set_llm_key.ps1')\n",
                    encoding="ascii",
                )
                return subprocess.run(
                    [
                        POWERSHELL,
                        "-NoProfile",
                        "-NonInteractive",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(runner),
                    ],
                    capture_output=True,
                    check=False,
                    text=True,
                    timeout=20,
                )

            for key in ("dummy-first-key", 'dummy-$value#quote"slash\\end'):
                result = run(key)
                self.assertEqual(result.returncode, 0, result.stderr)
                values = dotenv_values(root / ".env", interpolate=False)
                self.assertEqual(values["LLM_API_KEY"], key)
                self.assertEqual(values["LLM_MODEL"], "test-model")
                self.assertEqual(values["LLM_BASE_URL"], "https://example.test/v1")
                self.assertNotIn(key, result.stdout + result.stderr)
            before = (root / ".env").read_bytes()
            result = run("invalid key")
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual((root / ".env").read_bytes(), before)
            self.assertFalse(list(root.glob(".env.*.tmp")))


if __name__ == "__main__":
    unittest.main()
