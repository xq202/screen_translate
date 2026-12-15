"""Download popular Tesseract fast traineddata packs for offline OCR bundling."""

from __future__ import annotations

import shutil
import sys
import urllib.request
from pathlib import Path

BASE_URL = "https://github.com/tesseract-ocr/tessdata_fast/raw/main"
POPULAR_OCR_LANGS = (
    "eng",
    "vie",
    "chi_sim",
    "chi_tra",
    "jpn",
    "kor",
    "fra",
    "deu",
    "spa",
    "rus",
)
CHUNK_SIZE = 256 * 1024


def fetch_tessdata(target_dir: Path | None = None) -> Path:
    root = Path(__file__).resolve().parent.parent
    dest = target_dir or (root / "tessdata")
    dest.mkdir(parents=True, exist_ok=True)

    for lang in POPULAR_OCR_LANGS:
        fname = f"{lang}.traineddata"
        out_path = dest / fname
        if out_path.is_file() and out_path.stat().st_size > 0:
            print(f"Skipping existing {fname} ({out_path.stat().st_size} bytes)")
            continue

        url = f"{BASE_URL}/{fname}"
        tmp_path = dest / f"{fname}.part"
        print(f"Downloading {url} -> {out_path}")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "screen-translate-build/1.0"})
            with urllib.request.urlopen(req, timeout=120) as resp, tmp_path.open("wb") as fh:
                downloaded = 0
                while True:
                    chunk = resp.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    fh.write(chunk)
                    downloaded += len(chunk)
                print(f"  Downloaded {downloaded} bytes")
            shutil.move(str(tmp_path), str(out_path))
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    return dest


if __name__ == "__main__":
    arg_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    result = fetch_tessdata(arg_dir)
    print(f"Tessdata ready at: {result}")
