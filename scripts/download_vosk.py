"""Download the pinned Russian trigger model without installing Python packages."""

import hashlib
import shutil
import tempfile
import urllib.request
import zipfile
from pathlib import Path

MODEL = "vosk-model-small-ru-0.22"
SHA256 = "961d5ff98a17f4aa6de69864d0aa71fa5bac682301d2b5d17a3f24c5c99a46d4"


def main():
    root = Path(__file__).resolve().parent.parent / ".local" / "models"
    target = root / MODEL
    if target.is_dir():
        print(f"Модель уже существует: {target}")
        return
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as temporary:
        temporary = Path(temporary)
        archive = temporary / "model.zip"
        print("Загрузка модели Vosk (~45 MB)...", flush=True)
        with (
            urllib.request.urlopen(
                f"https://alphacephei.com/vosk/models/{MODEL}.zip", timeout=60
            ) as response,
            archive.open("wb") as output,
        ):
            shutil.copyfileobj(response, output)
        with archive.open("rb") as downloaded:
            if hashlib.file_digest(downloaded, "sha256").hexdigest() != SHA256:
                raise ValueError("SHA256 модели отличается; архив не распакован")
        with zipfile.ZipFile(archive) as bundle:
            for info in bundle.infolist():
                parts = Path(info.filename).parts
                if (
                    not parts
                    or parts[0] != MODEL
                    or ".." in parts
                    or Path(info.filename).is_absolute()
                ):
                    raise ValueError("Небезопасный путь в архиве модели")
            bundle.extractall(temporary)
        shutil.move(str(temporary / MODEL), target)
    print(f"Готово: {target}")


if __name__ == "__main__":
    main()
