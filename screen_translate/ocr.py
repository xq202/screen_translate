"""OCR engine using libtesseract (via ctypes) with tesseract CLI fallback and block grouping."""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps

from .runtime import clean_subprocess_env


class OcrError(RuntimeError):
    """Raised when OCR initialization or recognition fails."""


@dataclass
class OcrBlock:
    """A recognized paragraph/text block with bounding box in crop image pixels."""

    id: int
    text: str
    x: int
    y: int
    w: int
    h: int
    avg_line_height: int
    confidence: float


_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")

DEFAULT_TESSDATA_DIRS = (
    "/usr/share/tesseract/tessdata",
    "/usr/share/tessdata",
    "/usr/local/share/tessdata",
    r"C:\Program Files\Tesseract-OCR\tessdata",
    r"C:\Program Files (x86)\Tesseract-OCR\tessdata",
)


def _win_tesseract_dirs() -> list[Path]:
    """Return common Windows Tesseract-OCR installation directories."""
    dirs = [
        Path(r"C:\Program Files\Tesseract-OCR"),
        Path(r"C:\Program Files (x86)\Tesseract-OCR"),
    ]
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        dirs.append(Path(local_app_data) / "Programs" / "Tesseract-OCR")
    return dirs


def _bundle_roots() -> list[Path]:
    roots: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        roots.append(Path(meipass))
    if getattr(sys, "frozen", False):
        roots.append(Path(sys.executable).resolve().parent)
    roots.append(Path(__file__).resolve().parent.parent)
    return roots


def find_tessdata_dir(preferred: str = "") -> str:
    """Locate a valid Tesseract tessdata directory (bundled or system)."""
    candidates: list[str] = []
    if preferred:
        candidates.append(preferred)
    if os.environ.get("TESSDATA_PREFIX"):
        candidates.append(os.environ["TESSDATA_PREFIX"])
    for root in _bundle_roots():
        candidates.append(str(root / "tessdata"))
        candidates.append(str(root / "tesseract" / "tessdata"))
    if sys.platform == "win32":
        for d in _win_tesseract_dirs():
            candidates.append(str(d / "tessdata"))
    candidates.extend(DEFAULT_TESSDATA_DIRS)

    for path in candidates:
        p = Path(path)
        if p.is_dir() and any(p.glob("*.traineddata")):
            return str(p)
    return ""


def list_available_languages(tessdata_dir: str = "") -> list[str]:
    """List installed Tesseract language codes (excluding osd)."""
    resolved = find_tessdata_dir(tessdata_dir)
    if not resolved:
        return []
    langs = [
        p.stem
        for p in sorted(Path(resolved).glob("*.traineddata"))
        if p.stem != "osd"
    ]
    return langs


def _is_cjk_char(ch: str) -> bool:
    return bool(_CJK_RE.match(ch))


def join_line_words(words: list[str]) -> str:
    """Join OCR words in a line without inserting spaces between CJK characters."""
    if not words:
        return ""
    out = words[0]
    for nxt in words[1:]:
        if not nxt:
            continue
        if out and _is_cjk_char(out[-1]) and _is_cjk_char(nxt[0]):
            out += nxt
        else:
            out += " " + nxt
    return out.strip()


def _join_paragraph_lines(lines: list[str]) -> str:
    if not lines:
        return ""
    out = lines[0]
    for nxt in lines[1:]:
        if not nxt:
            continue
        if out and _is_cjk_char(out[-1]) and _is_cjk_char(nxt[0]):
            out += nxt
        else:
            out += " " + nxt
    return out.strip()


@dataclass
class _TsvLine:
    block_num: int
    par_num: int
    line_num: int
    x: int
    y: int
    w: int
    h: int
    text: str
    conf: float


def _is_noise_block(text: str, avg_conf: float, sw: int, sh: int, num_lines: int) -> bool:
    """Filter out low-confidence icon/divider OCR gibberish."""
    stripped = text.strip()
    if not stripped:
        return True
    alnum_count = sum(1 for ch in stripped if ch.isalnum() or _is_cjk_char(ch))
    if alnum_count == 0:
        return True
    non_space = sum(1 for ch in stripped if not ch.isspace())
    if avg_conf < 45.0 and non_space <= 4:
        return True
    if avg_conf < 55.0 and non_space > 0 and (alnum_count / non_space) < 0.65:
        return True
    if num_lines == 1 and sh > sw * 2.5 and avg_conf < 70.0:
        return True
    return False


def parse_tsv_to_blocks(
    tsv_text: str,
    scale: float = 1.0,
    image_size: tuple[int, int] | None = None,
    min_confidence: float = 30.0,
    pad: int = 0,
) -> list[OcrBlock]:
    """Parse Tesseract TSV output into grouped, scaled OcrBlock items."""
    line_words: dict[tuple[int, int, int], list[tuple[int, int, int, int, float, str]]] = {}

    for raw_line in tsv_text.splitlines():
        parts = raw_line.split("\t")
        if len(parts) < 12 or parts[0] == "level":
            continue
        try:
            level = int(parts[0])
            block_num = int(parts[2])
            par_num = int(parts[3])
            line_num = int(parts[4])
            left = int(parts[6])
            top = int(parts[7])
            width = int(parts[8])
            height = int(parts[9])
            conf = float(parts[10].replace(",", "."))
        except ValueError:
            continue

        if level != 5:
            continue
        word_text = parts[11].strip()
        if not word_text:
            continue
        # Drop low-confidence icon/border/punctuation noise
        if conf < min_confidence:
            continue
        has_alnum = any(ch.isalnum() or _is_cjk_char(ch) for ch in word_text)
        if not has_alnum and conf < 75.0:
            continue
        if len(word_text) <= 2 and height > max(1, width) * 3.0 and height > 36 * max(1.0, scale):
            continue

        key = (block_num, par_num, line_num)
        line_words.setdefault(key, []).append((left, top, width, height, conf, word_text))

    lines: list[_TsvLine] = []
    for (block_num, par_num, line_num), items in sorted(line_words.items()):
        x0 = min(i[0] for i in items)
        y0 = min(i[1] for i in items)
        x1 = max(i[0] + i[2] for i in items)
        y1 = max(i[1] + i[3] for i in items)
        avg_conf = sum(i[4] for i in items) / len(items)
        joined = join_line_words([i[5] for i in items])
        if not joined:
            continue
        lines.append(
            _TsvLine(
                block_num=block_num,
                par_num=par_num,
                line_num=line_num,
                x=x0,
                y=y0,
                w=max(1, x1 - x0),
                h=max(1, y1 - y0),
                text=joined,
                conf=avg_conf,
            )
        )

    if not lines:
        return []

    # Group lines into paragraph blocks; split distinct menu items or distant lines.
    grouped: list[list[_TsvLine]] = []
    for line in lines:
        if not grouped:
            grouped.append([line])
            continue
        cur_group = grouped[-1]
        prev = cur_group[-1]
        same_par = (line.block_num, line.par_num) == (prev.block_num, prev.par_num)
        prev_bottom = prev.y + prev.h
        v_gap = line.y - prev_bottom
        avg_h = sum(l.h for l in cur_group) / len(cur_group)
        height_ratio = max(line.h, prev.h) / max(1, min(line.h, prev.h))
        horiz_overlap = min(line.x + line.w, prev.x + prev.w) - max(line.x, prev.x)
        aligned = horiz_overlap > 0 or abs(line.x - prev.x) <= max(30.0, 2.0 * avg_h)

        if same_par and aligned and v_gap <= max(6.0, 0.9 * avg_h) and height_ratio <= 1.8:
            cur_group.append(line)
        else:
            grouped.append([line])

    inv_scale = 1.0 / scale if scale > 0 else 1.0
    max_w = image_size[0] if image_size else None
    max_h = image_size[1] if image_size else None

    blocks: list[OcrBlock] = []
    for group in grouped:
        x0 = min(l.x for l in group) - pad
        y0 = min(l.y for l in group) - pad
        x1 = max(l.x + l.w for l in group) - pad
        y1 = max(l.y + l.h for l in group) - pad
        avg_h = sum(l.h for l in group) / len(group)
        avg_conf = sum(l.conf for l in group) / len(group)

        sx = int(round(x0 * inv_scale))
        sy = int(round(y0 * inv_scale))
        sw = max(1, int(round((x1 - x0) * inv_scale)))
        sh = max(1, int(round((y1 - y0) * inv_scale)))
        s_line_h = max(8, min(sh, int(round(avg_h * inv_scale))))

        if max_w is not None:
            sx = max(0, min(sx, max_w - 1))
            sw = min(sw, max_w - sx)
        if max_h is not None:
            sy = max(0, min(sy, max_h - 1))
            sh = min(sh, max_h - sy)

        text = _join_paragraph_lines([l.text for l in group])
        if _is_noise_block(text, avg_conf, sw, sh, len(group)):
            continue

        blocks.append(
            OcrBlock(
                id=len(blocks),
                text=text,
                x=sx,
                y=sy,
                w=sw,
                h=sh,
                avg_line_height=s_line_h,
                confidence=round(avg_conf, 1),
            )
        )
    return blocks


def _find_libtesseract_candidates() -> list[str]:
    candidates: list[str] = []
    patterns = (
        ("libtesseract*.dll", "tesseract*.dll")
        if sys.platform == "win32"
        else ("libtesseract.so*",)
    )
    for root in _bundle_roots():
        for subdir in (root, root / "tesseract", root / "lib"):
            if not subdir.is_dir():
                continue
            for pat in patterns:
                for match in sorted(subdir.glob(pat)):
                    if match.is_file():
                        candidates.append(str(match))
    if sys.platform == "win32":
        for p in _win_tesseract_dirs():
            if p.is_dir():
                for pat in patterns:
                    for match in sorted(p.glob(pat)):
                        if match.is_file():
                            candidates.append(str(match))
    found = ctypes.util.find_library("tesseract")
    if found:
        candidates.append(found)
    if sys.platform != "win32":
        candidates.extend(["libtesseract.so.5.5", "libtesseract.so.5", "libtesseract.so"])
    return list(dict.fromkeys(candidates))


_WIN_OCR_DLL_HANDLES: list[object] = []
_WIN_OCR_DLL_DIRS_ADDED: set[Path] = set()


class _LibTesseract:
    """Lazy ctypes binding to libtesseract shared library (Linux .so or Windows .dll)."""

    def __init__(self) -> None:
        self._lib = None
        last_err: Exception | None = None
        for lib_name in _find_libtesseract_candidates():
            try:
                if sys.platform == "win32" and hasattr(os, "add_dll_directory"):
                    lib_dir = Path(lib_name).parent
                    if lib_dir.is_dir():
                        resolved_dir = lib_dir.resolve()
                        if resolved_dir not in _WIN_OCR_DLL_DIRS_ADDED:
                            handle = os.add_dll_directory(str(lib_dir))
                            _WIN_OCR_DLL_HANDLES.append(handle)
                            _WIN_OCR_DLL_DIRS_ADDED.add(resolved_dir)
                self._lib = ctypes.CDLL(lib_name)
                break
            except OSError as exc:
                last_err = exc
        if self._lib is None:
            raise OcrError(f"Unable to load libtesseract: {last_err}")

        lib = self._lib
        lib.TessBaseAPICreate.restype = ctypes.c_void_p
        lib.TessBaseAPIDelete.argtypes = [ctypes.c_void_p]
        lib.TessBaseAPIInit3.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
        lib.TessBaseAPIInit3.restype = ctypes.c_int
        lib.TessBaseAPISetPageSegMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.TessBaseAPISetImage.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
        ]
        lib.TessBaseAPISetSourceResolution.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.TessBaseAPIRecognize.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        lib.TessBaseAPIRecognize.restype = ctypes.c_int
        lib.TessBaseAPIGetTsvText.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.TessBaseAPIGetTsvText.restype = ctypes.c_void_p
        lib.TessDeleteText.argtypes = [ctypes.c_void_p]

    def run_tsv(self, image: Image.Image, tessdata_dir: str, lang: str, psm: int = 3) -> str:
        rgb = image.convert("RGB")
        api = self._lib.TessBaseAPICreate()
        if not api:
            raise OcrError("TessBaseAPICreate returned NULL")
        try:
            rc = self._lib.TessBaseAPIInit3(
                api,
                tessdata_dir.encode("utf-8"),
                lang.encode("utf-8"),
            )
            if rc != 0:
                raise OcrError(
                    f"Tesseract failed to initialize language '{lang}' from '{tessdata_dir}'."
                )
            self._lib.TessBaseAPISetPageSegMode(api, psm)
            raw = rgb.tobytes()
            self._lib.TessBaseAPISetImage(
                api,
                raw,
                rgb.width,
                rgb.height,
                3,
                rgb.width * 3,
            )
            self._lib.TessBaseAPISetSourceResolution(api, 150)
            if self._lib.TessBaseAPIRecognize(api, None) != 0:
                raise OcrError("TessBaseAPIRecognize failed")
            ptr = self._lib.TessBaseAPIGetTsvText(api, 0)
            if not ptr:
                return ""
            try:
                return ctypes.cast(ptr, ctypes.c_char_p).value.decode("utf-8", errors="replace")
            finally:
                self._lib.TessDeleteText(ptr)
        finally:
            self._lib.TessBaseAPIDelete(api)


_LIB_INSTANCE: _LibTesseract | None = None


def _get_lib_tesseract() -> _LibTesseract | None:
    global _LIB_INSTANCE
    if _LIB_INSTANCE is not None:
        return _LIB_INSTANCE
    try:
        _LIB_INSTANCE = _LibTesseract()
        return _LIB_INSTANCE
    except OcrError:
        return None


def _find_tesseract_cli() -> str | None:
    exe_name = "tesseract.exe" if sys.platform == "win32" else "tesseract"
    for root in _bundle_roots():
        for candidate in (root / "tesseract" / exe_name, root / exe_name):
            if candidate.is_file():
                return str(candidate)
    which_exe = shutil.which("tesseract")
    if which_exe:
        return which_exe
    if sys.platform == "win32":
        for prog_dir in _win_tesseract_dirs():
            candidate = prog_dir / "tesseract.exe"
            if candidate.is_file():
                return str(candidate)
    return None


def _run_cli_tsv(image: Image.Image, tessdata_dir: str, lang: str, psm: int = 3) -> str:
    exe = _find_tesseract_cli()
    if not exe:
        raise OcrError("Neither libtesseract nor tesseract CLI is available.")
    with tempfile.NamedTemporaryFile(prefix="st_ocr_", suffix=".png", delete=False) as tf:
        tmp_path = Path(tf.name)
    try:
        image.save(tmp_path, "PNG")
        cmd = [exe, str(tmp_path), "stdout", "-l", lang, "--psm", str(psm), "tsv"]
        if tessdata_dir:
            cmd.extend(["--tessdata-dir", tessdata_dir])
        kwargs: dict[str, object] = {}
        if sys.platform == "win32" and hasattr(subprocess, "CREATE_NO_WINDOW"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        is_bundled_exe = any(Path(exe).resolve().is_relative_to(r.resolve()) for r in _bundle_roots() if r.exists())
        if not is_bundled_exe:
            kwargs["env"] = clean_subprocess_env()
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
            **kwargs,
        )
        if proc.returncode != 0:
            raise OcrError(proc.stderr.strip() or "tesseract CLI failed")
        return proc.stdout
    finally:
        tmp_path.unlink(missing_ok=True)


def _border_median_luma(gray: Image.Image) -> float:
    w, h = gray.size
    if w <= 0 or h <= 0:
        return 255.0
    samples: list[int] = []
    step_x = max(1, w // 20)
    step_y = max(1, h // 20)
    for px in range(0, w, step_x):
        samples.append(gray.getpixel((px, 0)))
        samples.append(gray.getpixel((px, h - 1)))
    for py in range(0, h, step_y):
        samples.append(gray.getpixel((0, py)))
        samples.append(gray.getpixel((w - 1, py)))
    samples.sort()
    return float(samples[len(samples) // 2]) if samples else 255.0


def _prepare_image_for_ocr(
    image: Image.Image,
    upscale_factor: float,
    force_invert: bool | None = None,
    pad: int = 24,
) -> tuple[Image.Image, float, int]:
    """Upscale, normalize contrast/polarity, and pad cropped screenshots for crisp OCR."""
    w, h = image.size
    if w <= 0 or h <= 0:
        return image, 1.0, 0

    scale = max(1.0, float(upscale_factor))
    # Small UI regions and 9-10pt fonts benefit significantly from >= 3x upscaling.
    if min(w, h) < 80 or max(w, h) < 420:
        scale = max(scale, 3.0)
    max_dim = max(w, h)
    if max_dim * scale > 3600:
        scale = max(1.0, 3600.0 / max_dim)

    gray = ImageOps.grayscale(image.convert("RGB"))
    bg_luma = _border_median_luma(gray)
    should_invert = (bg_luma < 140.0) if force_invert is None else force_invert
    if should_invert:
        gray = ImageOps.invert(gray)
    gray = ImageOps.autocontrast(gray)

    if scale > 1.05:
        new_w = max(1, int(round(w * scale)))
        new_h = max(1, int(round(h * scale)))
        gray = gray.resize((new_w, new_h), Image.Resampling.LANCZOS)
        actual_scale = new_w / w
    else:
        actual_scale = 1.0

    fill_val = int(_border_median_luma(gray))
    if fill_val < 180:
        fill_val = 255
    padded = ImageOps.expand(gray, border=pad, fill=fill_val).convert("RGB")
    return padded, actual_scale, pad


def recognize_blocks(
    image: Image.Image,
    languages: str = "eng",
    tessdata_dir: str = "",
    upscale_factor: float = 2.0,
) -> list[OcrBlock]:
    """Run OCR on a cropped PIL Image and return grouped text blocks."""
    resolved_dir = find_tessdata_dir(tessdata_dir)
    if not resolved_dir:
        raise OcrError(
            "No Tesseract tessdata directory found. Install e.g. `tesseract-langpack-eng`."
        )

    available = set(list_available_languages(resolved_dir))
    requested = [l.strip() for l in languages.split("+") if l.strip()]
    valid_langs = [l for l in requested if l in available]
    if not valid_langs:
        if "eng" in available:
            valid_langs = ["eng"]
        elif available:
            valid_langs = [sorted(available)[0]]
        else:
            raise OcrError(f"No traineddata files found in {resolved_dir}")
    lang_str = "+".join(valid_langs)

    lib = _get_lib_tesseract()

    def _run(img_in: Image.Image, psm: int) -> str:
        if lib is not None:
            return lib.run_tsv(img_in, resolved_dir, lang_str, psm=psm)
        return _run_cli_tsv(img_in, resolved_dir, lang_str, psm=psm)

    prepared, actual_scale, pad = _prepare_image_for_ocr(image, upscale_factor)
    for psm in (3, 6, 11):
        tsv = _run(prepared, psm=psm)
        blocks = parse_tsv_to_blocks(tsv, scale=actual_scale, image_size=image.size, pad=pad)
        if blocks:
            return blocks

    # Fallback: retry with opposite polarity in case border pixels misled background detection.
    gray = ImageOps.grayscale(image.convert("RGB"))
    auto_inverted = _border_median_luma(gray) < 140.0
    prepared_alt, actual_scale_alt, pad_alt = _prepare_image_for_ocr(
        image, upscale_factor, force_invert=not auto_inverted
    )
    for psm in (6, 11):
        tsv = _run(prepared_alt, psm=psm)
        blocks = parse_tsv_to_blocks(
            tsv, scale=actual_scale_alt, image_size=image.size, pad=pad_alt
        )
        if blocks:
            return blocks

    return []
