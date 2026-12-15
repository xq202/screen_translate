"""Download and extract official Windows 64-bit Tesseract binaries (tesseract.exe + DLLs)."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

SETUP_URL = (
    "https://github.com/tesseract-ocr/tesseract/releases/download/5.5.3/"
    "tesseract-ocr-w64-setup-5.5.3.20260724.exe"
)
CHUNK_SIZE = 512 * 1024


def _find_7z() -> str | None:
    for name in ("7z", "7zz", "7za"):
        found = shutil.which(name)
        if found:
            return found
    if sys.platform == "win32":
        for candidate in (
            r"C:\Program Files\7-Zip\7z.exe",
            r"C:\Program Files (x86)\7-Zip\7z.exe",
        ):
            if Path(candidate).is_file():
                return candidate
    return None


def fetch_win_tesseract(target_dir: Path | None = None) -> Path:
    root = Path(__file__).resolve().parent.parent
    dest = target_dir or (root / "tesseract-win")
    exe_path = dest / "tesseract.exe"
    if exe_path.is_file() and any(dest.glob("*.dll")):
        print(f"Skipping existing Windows Tesseract binaries at: {dest}")
        return dest

    seven_zip = _find_7z()
    if not seven_zip:
        raise RuntimeError(
            "7z executable not found. Install p7zip / 7-Zip to extract Windows Tesseract."
        )

    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="tesseract_win_") as tmp:
        tmp_path = Path(tmp)
        installer_path = tmp_path / "tesseract-setup.exe"
        extract_dir = tmp_path / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)

        print(f"Downloading {SETUP_URL} -> {installer_path}")
        req = urllib.request.Request(SETUP_URL, headers={"User-Agent": "screen-translate-build/1.0"})
        with urllib.request.urlopen(req, timeout=300) as resp, installer_path.open("wb") as fh:
            downloaded = 0
            while True:
                chunk = resp.read(CHUNK_SIZE)
                if not chunk:
                    break
                fh.write(chunk)
                downloaded += len(chunk)
            print(f"  Downloaded {downloaded} bytes")

        cmd = [
            seven_zip,
            "x",
            "-y",
            f"-o{extract_dir}",
            str(installer_path),
            "tesseract.exe",
            "*.dll",
            "-r",
            "-x!$PLUGINSDIR*",
            "-x!tessdata*",
            "-x!doc*",
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise RuntimeError(
                f"7z failed ({proc.returncode}): {proc.stderr or proc.stdout}"
            )

        found_exes = list(extract_dir.rglob("tesseract.exe"))
        if not found_exes:
            raise RuntimeError("tesseract.exe was not found inside extracted installer")
        src_root = found_exes[0].parent

        copied = 0
        for item in sorted(src_root.iterdir()):
            if item.is_file() and (item.name.lower() == "tesseract.exe" or item.suffix.lower() == ".dll"):
                shutil.copy2(item, dest / item.name)
                copied += 1

    if not exe_path.is_file() or not any(dest.glob("libtesseract*.dll")) and not any(dest.glob("*.dll")):
        raise RuntimeError(f"Extraction incomplete inside {dest}")

    print(f"Extracted {copied} Windows Tesseract binary files to: {dest}")
    return dest


if __name__ == "__main__":
    arg_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    result = fetch_win_tesseract(arg_dir)
    print(f"Windows Tesseract ready at: {result}")
