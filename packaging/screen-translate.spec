# -*- mode: python ; coding: utf-8 -*-
"""Cross-platform PyInstaller spec for Screen Translate (Linux & Windows)."""

import glob
import os
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_dynamic_libs

ROOT = Path(SPECPATH).resolve().parent
IS_WIN = sys.platform == "win32"

datas = []
binaries = []


def _collect_tessdata():
    candidates = []
    if os.environ.get("TESSDATA_DIR"):
        candidates.append(Path(os.environ["TESSDATA_DIR"]))
    candidates.append(ROOT / "tessdata")
    if os.environ.get("TESSERACT_DIR"):
        candidates.append(Path(os.environ["TESSERACT_DIR"]) / "tessdata")
    candidates.extend(
        [
            Path("/usr/share/tesseract/tessdata"),
            Path("/usr/share/tesseract-ocr/5/tessdata"),
            Path("/usr/share/tesseract-ocr/4.00/tessdata"),
            Path("/usr/share/tessdata"),
            Path(r"C:\Program Files\Tesseract-OCR\tessdata"),
        ]
    )
    for d in candidates:
        if d.is_dir():
            files = sorted(d.glob("*.traineddata"))
            if files:
                for f in files:
                    if f.stem != "osd":
                        datas.append((str(f), "tessdata"))
                return


def _collect_tesseract_binaries():
    if IS_WIN:
        candidates = []
        if os.environ.get("TESSERACT_DIR"):
            candidates.append(Path(os.environ["TESSERACT_DIR"]))
        candidates.append(ROOT / "tesseract-win")
        candidates.extend(
            [
                Path(r"C:\Program Files\Tesseract-OCR"),
                Path(r"C:\Program Files (x86)\Tesseract-OCR"),
            ]
        )
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app_data:
            candidates.append(Path(local_app_data) / "Programs" / "Tesseract-OCR")

        for tdir in candidates:
            if not tdir.is_dir():
                continue
            exe = tdir / "tesseract.exe"
            dlls = sorted(tdir.glob("*.dll"))
            if exe.is_file() or dlls:
                if exe.is_file():
                    binaries.append((str(exe), "tesseract"))
                for dll in dlls:
                    binaries.append((str(dll), "tesseract"))
                return
    else:
        for lib_dir in ("/usr/lib64", "/usr/lib/x86_64-linux-gnu", "/usr/lib"):
            for pat in ("libtesseract.so*", "libleptonica.so*"):
                for path in sorted(glob.glob(os.path.join(lib_dir, pat))):
                    if os.path.isfile(path) and not os.path.islink(path):
                        binaries.append((path, "."))
                # Also include SONAME symlink target if needed
                for path in sorted(glob.glob(os.path.join(lib_dir, pat))):
                    if os.path.islink(path):
                        binaries.append((path, "."))


def _collect_local_model():
    model_dir = Path(
        os.environ.get("LOCAL_MODEL_DIR", "")
        or (ROOT / "models" / "nllb-200-distilled-600M-ct2-int8")
    )
    if model_dir.is_dir():
        for f in sorted(model_dir.iterdir()):
            if f.is_file() and not f.name.endswith(".part"):
                datas.append((str(f), "models/nllb-200-distilled-600M-ct2-int8"))


def _collect_sentencepiece_binaries():
    try:
        binaries.extend(collect_dynamic_libs("sentencepiece"))
    except Exception:
        pass

    if IS_WIN:
        try:
            import sentencepiece

            sp_libs = Path(sentencepiece.__file__).resolve().parent.parent / "sentencepiece.libs"
            if sp_libs.is_dir():
                for dll in sorted(sp_libs.glob("*.dll")):
                    binaries.append((str(dll), "sentencepiece"))
                    binaries.append((str(dll), "sentencepiece.libs"))
                for extra in sorted(sp_libs.glob(".load-order*")):
                    if extra.is_file():
                        datas.append((str(extra), "sentencepiece.libs"))
        except Exception:
            pass


_collect_tessdata()
_collect_tesseract_binaries()
_collect_local_model()
_collect_sentencepiece_binaries()

try:
    binaries += collect_dynamic_libs("ctranslate2")
except Exception:
    pass

icon_file = ROOT / "packaging" / "screen-translate.ico"
icon_arg = str(icon_file) if (IS_WIN and icon_file.is_file()) else None

a = Analysis(
    [str(ROOT / "packaging" / "entrypoint.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=[
        "PyQt6.QtNetwork",
        "ctranslate2",
        "sentencepiece",
        "numpy",
    ] + ([] if IS_WIN else ["PyQt6.QtDBus"]),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "scipy"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe_name = "ScreenTranslate" if IS_WIN else "screen-translate"

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=exe_name,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False if IS_WIN else False,
    icon=icon_arg,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="ScreenTranslate",
)
