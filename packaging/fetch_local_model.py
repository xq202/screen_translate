"""Download the quantized multilingual NLLB-200 CTranslate2 model for standalone packaging."""

from __future__ import annotations

import shutil
import sys
import urllib.request
from pathlib import Path

REPO_ID = "JustFrederik/nllb-200-distilled-600M-ct2-int8"
BASE_URL = f"https://huggingface.co/{REPO_ID}/resolve/main"
MODEL_FILES = (
    "config.json",
    "model.bin",
    "sentencepiece.bpe.model",
    "shared_vocabulary.txt",
)
CHUNK_SIZE = 512 * 1024


def fetch_model(target_dir: Path | None = None) -> Path:
    root = Path(__file__).resolve().parent.parent
    dest = target_dir or (root / "models" / "nllb-200-distilled-600M-ct2-int8")
    dest.mkdir(parents=True, exist_ok=True)

    for name in MODEL_FILES:
        out_path = dest / name
        if out_path.is_file() and out_path.stat().st_size > 0:
            print(f"Skipping existing {name} ({out_path.stat().st_size} bytes)")
            continue

        url = f"{BASE_URL}/{name}"
        tmp_path = dest / f"{name}.part"
        print(f"Downloading {url} -> {out_path}")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "screen-translate-build/1.0"})
            with urllib.request.urlopen(req, timeout=300) as resp, tmp_path.open("wb") as fh:
                total = resp.headers.get("Content-Length")
                downloaded = 0
                while True:
                    chunk = resp.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    fh.write(chunk)
                    downloaded += len(chunk)
                if total:
                    print(f"  Downloaded {downloaded}/{total} bytes")
                else:
                    print(f"  Downloaded {downloaded} bytes")
            shutil.move(str(tmp_path), str(out_path))
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    return dest


if __name__ == "__main__":
    arg_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    result = fetch_model(arg_dir)
    print(f"Local model ready at: {result}")
