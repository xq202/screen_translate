"""Native Windows global hotkey support using RegisterHotKey and Qt native event filter."""

from __future__ import annotations

import ctypes
import sys
from typing import Callable

from PyQt6.QtCore import QAbstractNativeEventFilter, QCoreApplication

from .desktop import normalize_shortcut

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312

_WIN_MODS = {
    "Alt": MOD_ALT,
    "Ctrl": MOD_CONTROL,
    "Shift": MOD_SHIFT,
    "Meta": MOD_WIN,
}

_WIN_VKEYS: dict[str, int] = {
    "Space": 0x20,
    "Return": 0x0D,
    "Tab": 0x09,
    "Esc": 0x1B,
    "Backspace": 0x08,
    "Delete": 0x2E,
    "Insert": 0x2D,
    "Home": 0x24,
    "End": 0x23,
    "PgUp": 0x21,
    "PgDown": 0x22,
    "Up": 0x26,
    "Down": 0x28,
    "Left": 0x25,
    "Right": 0x27,
    "Print": 0x2C,
    "Pause": 0x13,
    "ScrollLock": 0x91,
    **{f"F{i}": 0x6F + i for i in range(1, 25)},
}


def qt_shortcut_to_win32(shortcut: str) -> tuple[int, int] | None:
    """Convert Qt PortableText shortcut string into Win32 (modifiers, virtual_key)."""
    normalized = normalize_shortcut(shortcut)
    if not normalized:
        return None

    parts = [p.strip() for p in normalized.split("+") if p.strip()]
    mods = 0
    key_tok = ""
    for part in parts:
        if part in _WIN_MODS:
            mods |= _WIN_MODS[part]
        else:
            key_tok = part

    if not key_tok:
        return None

    if key_tok in _WIN_VKEYS:
        vk = _WIN_VKEYS[key_tok]
    elif len(key_tok) == 1 and key_tok.isalnum():
        vk = ord(key_tok.upper())
    else:
        return None

    return mods | MOD_NOREPEAT, vk


class _WinHotkeyEventFilter(QAbstractNativeEventFilter):
    def __init__(self, hotkey_id: int, callback: Callable[[], None]) -> None:
        super().__init__()
        self._hotkey_id = hotkey_id
        self._callback = callback

    def nativeEventFilter(self, event_type, message):
        if sys.platform != "win32":
            return False, 0
        try:
            if event_type in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                from ctypes import wintypes

                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY and msg.wParam == self._hotkey_id:
                    self._callback()
                    return True, 0
        except Exception:
            pass
        return False, 0


class WindowsHotkeyManager:
    """Registers and unregisters a single global hotkey on Windows."""

    HOTKEY_ID = 0x5354  # 'ST'

    def __init__(self, callback: Callable[[], None]) -> None:
        self._callback = callback
        self._registered = False
        self._filter = _WinHotkeyEventFilter(self.HOTKEY_ID, callback)
        self._filter_installed = False

    def register(self, shortcut: str) -> tuple[bool, str]:
        self.unregister()
        if sys.platform != "win32":
            return False, "WindowsHotkeyManager chỉ chạy trên Windows."

        normalized = normalize_shortcut(shortcut)
        if not normalized:
            return True, "Đã tắt phím tắt toàn cục."

        parsed = qt_shortcut_to_win32(normalized)
        if parsed is None:
            return False, f"Không hỗ trợ tổ hợp phím '{normalized}' trên Windows."

        mods, vk = parsed
        app = QCoreApplication.instance()
        if app is not None and not self._filter_installed:
            app.installNativeEventFilter(self._filter)
            self._filter_installed = True

        user32 = ctypes.windll.user32
        ok = bool(user32.RegisterHotKey(None, self.HOTKEY_ID, mods, vk))
        if not ok:
            return (
                False,
                f"Không thể đăng ký phím tắt '{normalized}' (có thể đang trùng với ứng dụng khác trên Windows).",
            )
        self._registered = True
        return True, f"Đã đăng ký phím tắt Windows: {normalized}."

    def unregister(self) -> None:
        if sys.platform == "win32" and self._registered:
            try:
                ctypes.windll.user32.UnregisterHotKey(None, self.HOTKEY_ID)
            except Exception:
                pass
            self._registered = False
