"""Screen capture backends for Fedora (KDE Wayland, wlroots, GNOME, X11)."""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Sequence

from PIL import Image

from .runtime import clean_subprocess_env


class CaptureError(RuntimeError):
    """Raised when no screen capture backend succeeds."""


def detect_backends(preferred: str = "auto") -> list[str]:
    """Return ordered list of capture backends to try."""
    if preferred and preferred != "auto":
        return [preferred]

    if sys.platform == "win32":
        return ["win32", "qt"]

    session_type = os.environ.get("XDG_SESSION_TYPE", "").lower()
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").upper()

    candidates: list[str] = []
    if session_type == "wayland":
        if "KDE" in desktop and shutil.which("spectacle"):
            candidates.append("spectacle")
        if shutil.which("grim"):
            candidates.append("grim")
        if shutil.which("spectacle") and "spectacle" not in candidates:
            candidates.append("spectacle")
        if shutil.which("gnome-screenshot"):
            candidates.append("gnome-screenshot")
        if not candidates:
            candidates.append("qt")
    else:
        candidates.append("qt")
        if shutil.which("spectacle"):
            candidates.append("spectacle")
        if shutil.which("gnome-screenshot"):
            candidates.append("gnome-screenshot")

    return candidates


def _run_capture_cmd(cmd: Sequence[str], output_path: Path, timeout: float = 10.0) -> Image.Image:
    proc = subprocess.run(
        list(cmd),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        env=clean_subprocess_env(),
    )
    if proc.returncode != 0 or not output_path.exists() or output_path.stat().st_size == 0:
        err = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        raise CaptureError(f"{cmd[0]} failed: {err}")
    with Image.open(output_path) as img:
        return img.convert("RGB")


def _capture_qt() -> Image.Image:
    from PyQt6.QtCore import QBuffer, QIODevice
    from PyQt6.QtGui import QGuiApplication

    screens = QGuiApplication.screens()
    if not screens:
        raise CaptureError("No Qt screens available")

    if len(screens) == 1:
        pix = screens[0].grabWindow(0)
        if pix.isNull():
            raise CaptureError("QScreen.grabWindow returned null pixmap")
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        pix.save(buf, "PNG")
        from io import BytesIO

        with Image.open(BytesIO(bytes(buf.data()))) as img:
            return img.convert("RGB")

    # Multi-screen X11 stitching
    min_x = min(s.geometry().x() for s in screens)
    min_y = min(s.geometry().y() for s in screens)
    max_r = max(s.geometry().x() + s.geometry().width() for s in screens)
    max_b = max(s.geometry().y() + s.geometry().height() for s in screens)
    canvas = Image.new("RGB", (max_r - min_x, max_b - min_y))
    from io import BytesIO

    for screen in screens:
        g = screen.geometry()
        pix = screen.grabWindow(0)
        if pix.isNull():
            continue
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        pix.save(buf, "PNG")
        with Image.open(BytesIO(bytes(buf.data()))) as simg:
            simg_rgb = simg.convert("RGB").resize((g.width(), g.height()), Image.Resampling.LANCZOS)
            canvas.paste(simg_rgb, (g.x() - min_x, g.y() - min_y))
    return canvas


def _capture_win32() -> Image.Image:
    from PIL import ImageGrab

    img = ImageGrab.grab(all_screens=True)
    return img.convert("RGB")


def get_win32_virtual_screen_rect() -> tuple[int, int, int, int] | None:
    """Return Win32 physical virtual desktop (x, y, w, h), or None on non-Windows."""
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.windll.user32
        vx = int(user32.GetSystemMetrics(76))  # SM_XVIRTUALSCREEN
        vy = int(user32.GetSystemMetrics(77))  # SM_YVIRTUALSCREEN
        vw = int(user32.GetSystemMetrics(78))  # SM_CXVIRTUALSCREEN
        vh = int(user32.GetSystemMetrics(79))  # SM_CYVIRTUALSCREEN
        if vw > 0 and vh > 0:
            return (vx, vy, vw, vh)
    except Exception:
        pass
    return None


def get_win32_monitor_rects() -> dict[str, tuple[int, int, int, int]]:
    """Enumerate Win32 physical monitor rects keyed by device name (left, top, right, bottom)."""
    if sys.platform != "win32":
        return {}

    class RECT(ctypes.Structure):
        _fields_ = [
            ("left", ctypes.c_long),
            ("top", ctypes.c_long),
            ("right", ctypes.c_long),
            ("bottom", ctypes.c_long),
        ]

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", ctypes.c_uint32),
            ("rcMonitor", RECT),
            ("rcWork", RECT),
            ("dwFlags", ctypes.c_uint32),
            ("szDevice", ctypes.c_wchar * 32),
        ]

    monitors: dict[str, tuple[int, int, int, int]] = {}
    try:
        user32 = ctypes.windll.user32
        MONITORENUMPROC = ctypes.WINFUNCTYPE(
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(RECT),
            ctypes.c_void_p,
        )
        user32.EnumDisplayMonitors.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            MONITORENUMPROC,
            ctypes.c_void_p,
        ]
        user32.EnumDisplayMonitors.restype = ctypes.c_int
        user32.GetMonitorInfoW.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(MONITORINFOEXW),
        ]
        user32.GetMonitorInfoW.restype = ctypes.c_int

        def _enum_cb(hmonitor, _hdc, _lprc, _lparam) -> int:
            mi = MONITORINFOEXW()
            mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
            if user32.GetMonitorInfoW(hmonitor, ctypes.byref(mi)):
                r = mi.rcMonitor
                name = str(mi.szDevice).strip() or f"MONITOR_{len(monitors)}"
                monitors[name] = (int(r.left), int(r.top), int(r.right), int(r.bottom))
            return 1

        cb = MONITORENUMPROC(_enum_cb)
        user32.EnumDisplayMonitors(None, None, cb, None)
    except Exception:
        return {}
    return monitors


def match_win32_monitor_rect(
    screen_name: str,
    logical_geom: tuple[int, int, int, int],
    monitor_rects: dict[str, tuple[int, int, int, int]],
    used_names: set[str] | None = None,
) -> tuple[str | None, tuple[int, int, int, int] | None]:
    """Match a QScreen to an unused Win32 physical monitor rect."""
    if not monitor_rects:
        return None, None
    used = used_names if used_names is not None else set()
    available = {k: v for k, v in monitor_rects.items() if k not in used}
    if not available:
        return None, None

    if screen_name in available:
        used.add(screen_name)
        return screen_name, available[screen_name]

    def _norm(name: str) -> str:
        cleaned = name.strip()
        while cleaned.startswith(("\\", ".")):
            cleaned = cleaned[1:]
        return cleaned.casefold()

    target_norm = _norm(screen_name)
    if target_norm:
        for key, rect in available.items():
            if _norm(key) == target_norm:
                used.add(key)
                return key, rect

    gx, gy, _gw, _gh = logical_geom
    best_key, best_rect = min(
        available.items(),
        key=lambda item: abs(item[1][0] - gx) + abs(item[1][1] - gy),
    )
    used.add(best_key)
    return best_key, best_rect


def capture_fullscreen(preferred_backend: str = "auto") -> Image.Image:
    """Capture the full desktop across all monitors and return an RGB PIL Image."""
    errors: list[str] = []
    for backend in detect_backends(preferred_backend):
        try:
            if backend == "win32":
                return _capture_win32()
            if backend == "qt":
                return _capture_qt()

            with tempfile.NamedTemporaryFile(prefix="screen_translate_", suffix=".png", delete=False) as tf:
                tmp_path = Path(tf.name)
            try:
                if backend == "spectacle":
                    return _run_capture_cmd(
                        ["spectacle", "-f", "-b", "-n", "-o", str(tmp_path)],
                        tmp_path,
                    )
                if backend == "grim":
                    return _run_capture_cmd(["grim", str(tmp_path)], tmp_path)
                if backend == "gnome-screenshot":
                    return _run_capture_cmd(["gnome-screenshot", "-f", str(tmp_path)], tmp_path)
                raise CaptureError(f"Unknown backend: {backend}")
            finally:
                tmp_path.unlink(missing_ok=True)
        except Exception as exc:
            errors.append(f"{backend}: {exc}")

    raise CaptureError("All screen capture backends failed:\n" + "\n".join(errors))


def slice_screen_image(
    full_image: Image.Image,
    screen_rect: tuple[int, int, int, int],
    virtual_rect: tuple[int, int, int, int],
) -> Image.Image:
    """Extract the portion of full_image corresponding to a single QScreen."""
    sx, sy, sw, sh = screen_rect
    vx, vy, vw, vh = virtual_rect
    if vw <= 0 or vh <= 0 or (sx == vx and sy == vy and sw == vw and sh == vh):
        return full_image

    iw, ih = full_image.size
    left = max(0, int(round((sx - vx) / vw * iw)))
    top = max(0, int(round((sy - vy) / vh * ih)))
    right = min(iw, int(round((sx + sw - vx) / vw * iw)))
    bottom = min(ih, int(round((sy + sh - vy) / vh * ih)))
    if right <= left or bottom <= top:
        return full_image
    return full_image.crop((left, top, right, bottom))
