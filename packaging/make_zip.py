"""Create portable Zip64 archives without external PowerShell size/path quirks."""

from __future__ import annotations

import os
import shutil
import sys
import zipfile
from pathlib import Path


def zip_directory(src_dir: Path, out_zip: Path) -> Path:
    """Compress *src_dir* recursively into *out_zip* using Zip64 support."""
    resolved_src = src_dir.resolve()
    if not resolved_src.is_dir():
        raise FileNotFoundError(f"Source directory does not exist: {src_dir}")

    resolved_out = out_zip.resolve()
    resolved_out.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = resolved_out.with_name(f"{resolved_out.name}.part")
    tmp_zip.unlink(missing_ok=True)

    base_parent = resolved_src.parent
    try:
        with zipfile.ZipFile(
            tmp_zip,
            mode="w",
            compression=zipfile.ZIP_DEFLATED,
            compresslevel=6,
            allowZip64=True,
        ) as zf:
            for dirpath, _dirnames, filenames in os.walk(resolved_src):
                cur_dir = Path(dirpath)
                rel_dir = cur_dir.relative_to(base_parent).as_posix()
                if not filenames and not os.listdir(cur_dir):
                    zf.writestr(f"{rel_dir}/", b"")
                for fname in sorted(filenames):
                    file_path = cur_dir / fname
                    arcname = f"{rel_dir}/{fname}"
                    zf.write(file_path, arcname=arcname)
        shutil.move(str(tmp_zip), str(resolved_out))
    except Exception:
        tmp_zip.unlink(missing_ok=True)
        raise

    return resolved_out


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print("Usage: python packaging/make_zip.py <src_dir> <out_zip>", file=sys.stderr)
        raise SystemExit(2)
    result = zip_directory(Path(sys.argv[1]), Path(sys.argv[2]))
    print(f"Created zip archive: {result} ({result.stat().st_size} bytes)")
