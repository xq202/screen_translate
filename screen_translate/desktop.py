"""Desktop integration: launcher icons, autostart, and global shortcut registration."""

from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from .runtime import clean_subprocess_env

WIN_SHORTCUT_NAME = "Screen Translate.lnk"


def is_frozen() -> bool:
    """Return True when running from a PyInstaller standalone bundle."""
    return bool(getattr(sys, "frozen", False))

TRIGGER_DESKTOP_ID = "screen-translate-trigger.desktop"
APP_DESKTOP_ID = "screen-translate.desktop"
TRIGGER_FRIENDLY_NAME = "Screen Translate (Chụp & Dịch)"
KDE_ACTION_ID = [
    TRIGGER_DESKTOP_ID,
    "_launch",
    TRIGGER_FRIENDLY_NAME,
    TRIGGER_FRIENDLY_NAME,
]

APP_ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64">
  <defs>
    <linearGradient id="bg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#4F46E5"/>
      <stop offset="100%" stop-color="#6366F1"/>
    </linearGradient>
  </defs>
  <rect x="4" y="4" width="56" height="56" rx="14" ry="14" fill="url(#bg)"/>
  <text x="32" y="40" text-anchor="middle" fill="#FFFFFF"
        font-family="Noto Sans, DejaVu Sans, Sans-Serif" font-size="24" font-weight="700">文A</text>
</svg>
"""

_MODIFIER_ALIASES = {
    "meta": "Meta",
    "super": "Meta",
    "win": "Meta",
    "ctrl": "Ctrl",
    "control": "Ctrl",
    "alt": "Alt",
    "shift": "Shift",
}
_MODIFIER_ORDER = ("Meta", "Ctrl", "Alt", "Shift")
_STANDALONE_KEYS = {
    *{f"F{i}" for i in range(1, 13)},
    "Print",
    "Pause",
    "ScrollLock",
    "Insert",
}
_SPECIAL_KEY_NAMES = {
    "space": "Space",
    "return": "Return",
    "enter": "Return",
    "tab": "Tab",
    "esc": "Esc",
    "escape": "Esc",
    "backspace": "Backspace",
    "delete": "Delete",
    "del": "Delete",
    "print": "Print",
    "pause": "Pause",
    "scrolllock": "ScrollLock",
    "insert": "Insert",
    "ins": "Insert",
    "home": "Home",
    "end": "End",
    "pgup": "PgUp",
    "pageup": "PgUp",
    "pgdown": "PgDown",
    "pagedown": "PgDown",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    **{f"f{i}": f"F{i}" for i in range(1, 25)},
}
_GNOME_MODIFIERS = {
    "Meta": "<Super>",
    "Ctrl": "<Control>",
    "Alt": "<Alt>",
    "Shift": "<Shift>",
}
_GNOME_CUSTOM_BASE = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings"
_GNOME_CUSTOM_PATH = f"{_GNOME_CUSTOM_BASE}/screen-translate/"


def _resolve_desktop_dir() -> Path:
    if sys.platform == "win32":
        return Path.home() / "Desktop"
    exe = shutil.which("xdg-user-dir")
    if exe:
        try:
            proc = subprocess.run(
                [exe, "DESKTOP"],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
                env=clean_subprocess_env(),
            )
            out = proc.stdout.strip()
            if proc.returncode == 0 and out:
                return Path(out)
        except (OSError, subprocess.SubprocessError):
            pass
    return Path.home() / "Desktop"


@dataclass
class DesktopPaths:
    """Resolved filesystem paths for CLI wrapper, icon, and launcher files."""

    project_dir: Path
    bin_dir: Path
    apps_dir: Path
    icons_dir: Path
    autostart_dir: Path
    desktop_dir: Path

    @classmethod
    def default(cls) -> "DesktopPaths":
        if sys.platform == "win32":
            appdata = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
            start_programs = appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs"
            return cls(
                project_dir=Path(sys.executable).resolve().parent if is_frozen() else Path(__file__).resolve().parent.parent,
                bin_dir=Path(sys.executable).resolve().parent,
                apps_dir=start_programs,
                icons_dir=appdata / "screen-translate",
                autostart_dir=start_programs / "Startup",
                desktop_dir=_resolve_desktop_dir(),
            )
        data_home = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
        config_home = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
        return cls(
            project_dir=Path(sys.executable).resolve().parent if is_frozen() else Path(__file__).resolve().parent.parent,
            bin_dir=Path.home() / ".local/bin",
            apps_dir=data_home / "applications",
            icons_dir=data_home / "icons/hicolor/scalable/apps",
            autostart_dir=config_home / "autostart",
            desktop_dir=_resolve_desktop_dir(),
        )


@dataclass(frozen=True)
class LauncherStatus:
    """Current presence status of launcher files and icons."""

    menu_exists: bool
    desktop_exists: bool
    autostart_exists: bool
    icon_exists: bool
    menu_path: Path
    desktop_path: Path
    autostart_path: Path
    icon_path: Path


def detect_desktop_env() -> str:
    """Detect current desktop environment ('windows', 'kde', 'gnome', or 'other')."""
    if sys.platform == "win32":
        return "windows"
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
    if "kde" in desktop or "plasma" in desktop:
        return "kde"
    if "gnome" in desktop:
        return "gnome"
    return "other"


def _split_shortcut_tokens(shortcut: str) -> list[str]:
    stripped = shortcut.strip()
    if not stripped:
        return []
    if stripped.endswith("++"):
        prefix = stripped[:-2]
        tokens = [t.strip() for t in prefix.split("+") if t.strip()]
        tokens.append("+")
        return tokens
    if stripped == "+":
        return ["+"]
    return [t.strip() for t in stripped.split("+") if t.strip()]


def normalize_shortcut(shortcut: str) -> str:
    """Normalize shortcut string into canonical Qt PortableText order."""
    tokens = _split_shortcut_tokens(shortcut)
    if not tokens:
        return ""

    mods: set[str] = set()
    keys: list[str] = []
    for tok in tokens:
        lower = tok.lower()
        if lower in _MODIFIER_ALIASES:
            mods.add(_MODIFIER_ALIASES[lower])
        elif lower in _SPECIAL_KEY_NAMES:
            keys.append(_SPECIAL_KEY_NAMES[lower])
        elif len(tok) == 1 and tok.isalpha():
            keys.append(tok.upper())
        else:
            keys.append(tok)

    ordered_mods = [m for m in _MODIFIER_ORDER if m in mods]
    return "+".join([*ordered_mods, *keys])


def validate_shortcut(shortcut: str) -> tuple[bool, str]:
    """Validate and normalize shortcut; returns (is_valid, normalized_or_error)."""
    normalized = normalize_shortcut(shortcut)
    if not normalized:
        return True, ""

    tokens = _split_shortcut_tokens(normalized)
    mods = [t for t in tokens if t in _MODIFIER_ORDER]
    keys = [t for t in tokens if t not in _MODIFIER_ORDER]

    if not keys:
        return False, "Phím tắt cần có ít nhất 1 phím chính (ví dụ: Meta+Shift+T)."
    if len(keys) > 1:
        return False, "Chỉ hỗ trợ 1 tổ hợp phím duy nhất."

    key = keys[0]
    if not mods and key not in _STANDALONE_KEYS:
        return (
            False,
            "Phím tắt nên kèm phím bổ trợ (Meta/Ctrl/Alt/Shift) hoặc dùng phím F1–F12.",
        )

    if shortcut_to_qt_keycode(normalized) is None:
        return False, f"Phím tắt không hợp lệ: {normalized}"

    return True, normalized


def shortcut_to_qt_keycode(shortcut: str) -> int | None:
    """Convert a shortcut string to Qt's combined integer keycode for KGlobalAccel."""
    normalized = normalize_shortcut(shortcut)
    if not normalized:
        return None
    from PyQt6.QtGui import QKeySequence

    ks = QKeySequence(normalized)
    if ks.count() < 1:
        return None
    code = int(ks[0].toCombined())
    return code if code > 0 else None


def qt_keycode_to_shortcut(keycode: int) -> str:
    """Convert Qt combined integer keycode back to PortableText shortcut string."""
    if keycode <= 0:
        return ""
    from PyQt6.QtGui import QKeySequence

    return QKeySequence(int(keycode)).toString(QKeySequence.SequenceFormat.PortableText)


def qt_shortcut_to_gnome(shortcut: str) -> str:
    """Convert Qt shortcut string (e.g. Meta+Shift+T) to GNOME binding (<Super><Shift>t)."""
    normalized = normalize_shortcut(shortcut)
    if not normalized:
        return ""
    tokens = _split_shortcut_tokens(normalized)
    mods: list[str] = []
    key = ""
    for tok in tokens:
        if tok in _GNOME_MODIFIERS:
            mods.append(_GNOME_MODIFIERS[tok])
        elif len(tok) == 1 and tok.isalpha():
            key = tok.lower()
        elif tok.lower() == "space":
            key = "space"
        else:
            key = tok
    return "".join(mods) + key


def parse_gvariant_output(raw: str) -> object | None:
    """Parse GLib gdbus output after stripping GVariant type prefixes like @ai."""
    text = raw.strip()
    if not text:
        return None
    cleaned = re.sub(r"@[a-zA-Z0-9()_{}]+\s+", "", text)
    try:
        return ast.literal_eval(cleaned)
    except (SyntaxError, ValueError):
        return None


def ensure_cli_wrapper(paths: DesktopPaths | None = None) -> Path:
    """Return frozen executable directly, or create ~/.local/bin/screen-translate wrapper."""
    if is_frozen():
        return Path(sys.executable).resolve()
    p = paths or DesktopPaths.default()
    if sys.platform == "win32":
        return Path(sys.executable).resolve()
    p.bin_dir.mkdir(parents=True, exist_ok=True)
    wrapper = p.bin_dir / "screen-translate"
    wrapper.write_text(
        "#!/usr/bin/env bash\n"
        f'export PYTHONPATH="{p.project_dir}${{PYTHONPATH:+:${{PYTHONPATH}}}}"\n'
        'exec /usr/bin/python3 -m screen_translate "$@"\n',
        encoding="utf-8",
    )
    os.chmod(wrapper, 0o755)
    return wrapper


def ensure_app_icon(paths: DesktopPaths | None = None) -> Path:
    """Write the custom SVG application icon into hicolor icon theme."""
    p = paths or DesktopPaths.default()
    p.icons_dir.mkdir(parents=True, exist_ok=True)
    icon_file = p.icons_dir / "screen-translate.svg"
    icon_file.write_text(APP_ICON_SVG, encoding="utf-8")

    cache_tool = shutil.which("gtk-update-icon-cache")
    if cache_tool:
        hicolor_dir = p.icons_dir.parent.parent
        try:
            subprocess.run(
                [cache_tool, "-f", "-t", str(hicolor_dir)],
                capture_output=True,
                timeout=3.0,
                check=False,
                env=clean_subprocess_env(),
            )
        except (OSError, subprocess.SubprocessError):
            pass
    return icon_file


def render_app_desktop_entry(exec_cmd: str, icon_path: str, autostart: bool = False) -> str:
    """Render .desktop contents for launcher or autostart daemon."""
    if autostart:
        return (
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=Screen Translate Daemon\n"
            f"Exec={exec_cmd} --daemon\n"
            f"Icon={icon_path}\n"
            "Terminal=false\n"
            "X-GNOME-Autostart-enabled=true\n"
        )
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Screen Translate\n"
        "GenericName=Screen OCR Translator\n"
        "Comment=Chụp vùng màn hình, OCR và dịch qua Ollama\n"
        f"Exec={exec_cmd}\n"
        f"Icon={icon_path}\n"
        "Terminal=false\n"
        "Categories=Utility;Translation;\n"
        "StartupNotify=false\n"
        "Actions=Capture;Settings;Quit;\n"
        "\n"
        "[Desktop Action Capture]\n"
        "Name=Chụp & Dịch ngay\n"
        f"Exec={exec_cmd} --trigger\n"
        "\n"
        "[Desktop Action Settings]\n"
        "Name=Cài đặt\n"
        f"Exec={exec_cmd} --settings\n"
        "\n"
        "[Desktop Action Quit]\n"
        "Name=Thoát daemon\n"
        f"Exec={exec_cmd} --quit\n"
    )


def render_trigger_desktop_entry(exec_cmd: str, icon_path: str, shortcut: str) -> str:
    """Render hidden trigger .desktop entry used by KDE KGlobalAccel."""
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        f"Name={TRIGGER_FRIENDLY_NAME}",
        "Comment=Kích hoạt chụp vùng màn hình để dịch",
        f"Exec={exec_cmd} --trigger",
        f"Icon={icon_path}",
        "Terminal=false",
        "NoDisplay=true",
    ]
    if shortcut:
        lines.append(f"X-KDE-Shortcuts={shortcut}")
    return "\n".join(lines) + "\n"


def _create_windows_lnk(lnk_path: Path, target: str, arguments: str = "") -> None:
    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    esc = lambda s: s.replace("'", "''")
    ps = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$sc = $ws.CreateShortcut('{esc(str(lnk_path))}'); "
        f"$sc.TargetPath = '{esc(target)}'; "
        f"$sc.Arguments = '{esc(arguments)}'; "
        f"$sc.WorkingDirectory = '{esc(str(Path(target).parent))}'; "
        "$sc.Save()"
    )
    kwargs: dict[str, object] = {}
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps],
        capture_output=True,
        timeout=8.0,
        check=True,
        **kwargs,
    )


def get_launcher_status(paths: DesktopPaths | None = None) -> LauncherStatus:
    """Inspect whether menu, desktop, autostart, and icon files exist."""
    p = paths or DesktopPaths.default()
    if sys.platform == "win32":
        menu_path = p.apps_dir / WIN_SHORTCUT_NAME
        desktop_path = p.desktop_dir / WIN_SHORTCUT_NAME
        autostart_path = p.autostart_dir / WIN_SHORTCUT_NAME
        icon_path = Path(sys.executable).resolve()
        return LauncherStatus(
            menu_exists=menu_path.exists(),
            desktop_exists=desktop_path.exists(),
            autostart_exists=autostart_path.exists(),
            icon_exists=icon_path.exists(),
            menu_path=menu_path,
            desktop_path=desktop_path,
            autostart_path=autostart_path,
            icon_path=icon_path,
        )
    menu_path = p.apps_dir / APP_DESKTOP_ID
    desktop_path = p.desktop_dir / APP_DESKTOP_ID
    autostart_path = p.autostart_dir / APP_DESKTOP_ID
    icon_path = p.icons_dir / "screen-translate.svg"
    return LauncherStatus(
        menu_exists=menu_path.exists(),
        desktop_exists=desktop_path.exists(),
        autostart_exists=autostart_path.exists(),
        icon_exists=icon_path.exists(),
        menu_path=menu_path,
        desktop_path=desktop_path,
        autostart_path=autostart_path,
        icon_path=icon_path,
    )


def _refresh_desktop_caches(apps_dir: Path) -> None:
    env = clean_subprocess_env()
    db_tool = shutil.which("update-desktop-database")
    if db_tool:
        try:
            subprocess.run([db_tool, str(apps_dir)], capture_output=True, timeout=3.0, check=False, env=env)
        except (OSError, subprocess.SubprocessError):
            pass
    sycoca = shutil.which("kbuildsycoca6")
    if sycoca:
        try:
            subprocess.run([sycoca], capture_output=True, timeout=5.0, check=False, env=env)
        except (OSError, subprocess.SubprocessError):
            pass


def create_launchers(
    create_menu: bool = True,
    create_desktop: bool = True,
    enable_autostart: bool | None = None,
    paths: DesktopPaths | None = None,
) -> list[Path]:
    """Create/update application icon, menu, desktop, and autostart entries."""
    p = paths or DesktopPaths.default()
    if sys.platform == "win32":
        exe = str(ensure_cli_wrapper(p))
        args_default = "" if is_frozen() else "-m screen_translate"
        args_daemon = "--daemon" if is_frozen() else "-m screen_translate --daemon"
        created_win: list[Path] = []
        if create_menu:
            menu_lnk = p.apps_dir / WIN_SHORTCUT_NAME
            _create_windows_lnk(menu_lnk, exe, args_default)
            created_win.append(menu_lnk)
        if create_desktop:
            desk_lnk = p.desktop_dir / WIN_SHORTCUT_NAME
            _create_windows_lnk(desk_lnk, exe, args_default)
            created_win.append(desk_lnk)
        if enable_autostart is True:
            auto_lnk = p.autostart_dir / WIN_SHORTCUT_NAME
            _create_windows_lnk(auto_lnk, exe, args_daemon)
            created_win.append(auto_lnk)
        elif enable_autostart is False:
            (p.autostart_dir / WIN_SHORTCUT_NAME).unlink(missing_ok=True)
        return created_win

    wrapper = ensure_cli_wrapper(p)
    icon_file = ensure_app_icon(p)
    created: list[Path] = [wrapper, icon_file]

    if create_menu:
        p.apps_dir.mkdir(parents=True, exist_ok=True)
        menu_file = p.apps_dir / APP_DESKTOP_ID
        menu_file.write_text(
            render_app_desktop_entry(str(wrapper), str(icon_file), autostart=False),
            encoding="utf-8",
        )
        os.chmod(menu_file, 0o644)
        created.append(menu_file)
        _refresh_desktop_caches(p.apps_dir)

    if create_desktop:
        p.desktop_dir.mkdir(parents=True, exist_ok=True)
        desktop_file = p.desktop_dir / APP_DESKTOP_ID
        desktop_file.write_text(
            render_app_desktop_entry(str(wrapper), str(icon_file), autostart=False),
            encoding="utf-8",
        )
        # Executable bit marks desktop shortcuts as trusted in KDE Plasma.
        os.chmod(desktop_file, 0o755)
        created.append(desktop_file)

    if enable_autostart is True:
        p.autostart_dir.mkdir(parents=True, exist_ok=True)
        auto_file = p.autostart_dir / APP_DESKTOP_ID
        auto_file.write_text(
            render_app_desktop_entry(str(wrapper), str(icon_file), autostart=True),
            encoding="utf-8",
        )
        os.chmod(auto_file, 0o644)
        created.append(auto_file)
    elif enable_autostart is False:
        (p.autostart_dir / APP_DESKTOP_ID).unlink(missing_ok=True)

    return created


def remove_desktop_launcher(paths: DesktopPaths | None = None) -> bool:
    """Remove the Desktop shortcut if present. Returns True if a file was deleted."""
    p = paths or DesktopPaths.default()
    desktop_file = p.desktop_dir / (WIN_SHORTCUT_NAME if sys.platform == "win32" else APP_DESKTOP_ID)
    if desktop_file.exists():
        desktop_file.unlink()
        return True
    return False


def _gdbus_call(method: str, *args: str, timeout: float = 3.0) -> str | None:
    gdbus = shutil.which("gdbus")
    if not gdbus:
        return None
    cmd = [
        gdbus,
        "call",
        "--session",
        "--dest",
        "org.kde.kglobalaccel",
        "--object-path",
        "/kglobalaccel",
        "--method",
        f"org.kde.KGlobalAccel.{method}",
        *args,
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=clean_subprocess_env(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def _format_gvariant_str_list(items: Sequence[str]) -> str:
    escaped = ["'" + item.replace("\\", "\\\\").replace("'", "\\'") + "'" for item in items]
    return "[" + ", ".join(escaped) + "]"


def read_kde_live_shortcut() -> str | None:
    """Read the active shortcut currently registered in KDE KGlobalAccel, if available."""
    if detect_desktop_env() != "kde":
        return None
    raw = _gdbus_call("shortcut", _format_gvariant_str_list(KDE_ACTION_ID))
    if not raw:
        return None
    parsed = parse_gvariant_output(raw)
    if not isinstance(parsed, tuple) or not parsed:
        return None
    keys = parsed[0]
    if not isinstance(keys, list):
        return None
    if not keys:
        return ""
    first = keys[0]
    if isinstance(first, int) and first > 0:
        return qt_keycode_to_shortcut(first)
    return ""


def find_shortcut_conflicts(shortcut: str) -> list[str]:
    """Return human-readable list of existing KDE global shortcuts using the given key."""
    normalized = normalize_shortcut(shortcut)
    if not normalized or detect_desktop_env() != "kde":
        return []
    keycode = shortcut_to_qt_keycode(normalized)
    if keycode is None:
        return []

    raw = _gdbus_call("getGlobalShortcutsByKey", str(keycode))
    if not raw:
        return []
    parsed = parse_gvariant_output(raw)
    if not isinstance(parsed, tuple) or not parsed or not isinstance(parsed[0], list):
        return []

    conflicts: list[str] = []
    for entry in parsed[0]:
        if not isinstance(entry, tuple) or len(entry) < 4:
            continue
        action_unique, action_friendly, comp_unique, comp_friendly = entry[:4]
        if comp_unique == TRIGGER_DESKTOP_ID:
            continue
        comp_label = str(comp_friendly or comp_unique)
        act_label = str(action_friendly or action_unique)
        conflicts.append(f"{comp_label}: {act_label}")
    return conflicts


def _apply_gnome_shortcut(shortcut: str, exec_cmd: str) -> tuple[bool, str]:
    gsettings = shutil.which("gsettings")
    if not gsettings:
        return False, "Không tìm thấy `gsettings` để cấu hình phím tắt GNOME."

    schema = "org.gnome.settings-daemon.plugins.media-keys"
    item_schema = f"{schema}.custom-keybinding:{_GNOME_CUSTOM_PATH}"

    env = clean_subprocess_env()
    try:
        proc = subprocess.run(
            [gsettings, "get", schema, "custom-keybindings"],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
            env=env,
        )
        current_list: list[str] = []
        if proc.returncode == 0:
            parsed = parse_gvariant_output(proc.stdout)
            if isinstance(parsed, list):
                current_list = [str(x) for x in parsed]

        if shortcut:
            if _GNOME_CUSTOM_PATH not in current_list:
                current_list.append(_GNOME_CUSTOM_PATH)
            gnome_binding = qt_shortcut_to_gnome(shortcut)
            subprocess.run(
                [gsettings, "set", schema, "custom-keybindings", repr(current_list)],
                capture_output=True,
                timeout=3.0,
                check=True,
                env=env,
            )
            subprocess.run(
                [gsettings, "set", item_schema, "name", "Screen Translate"],
                capture_output=True,
                timeout=3.0,
                check=True,
                env=env,
            )
            subprocess.run(
                [gsettings, "set", item_schema, "command", f"{exec_cmd} --trigger"],
                capture_output=True,
                timeout=3.0,
                check=True,
                env=env,
            )
            subprocess.run(
                [gsettings, "set", item_schema, "binding", gnome_binding],
                capture_output=True,
                timeout=3.0,
                check=True,
                env=env,
            )
            return True, f"Đã áp dụng phím tắt GNOME: {shortcut} ({gnome_binding})."

        if _GNOME_CUSTOM_PATH in current_list:
            subprocess.run(
                [gsettings, "set", item_schema, "binding", ""],
                capture_output=True,
                timeout=3.0,
                check=False,
                env=env,
            )
        return True, "Đã tắt phím tắt GNOME."
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"Lỗi khi cấu hình phím tắt GNOME: {exc}"


def apply_global_shortcut(
    shortcut: str,
    paths: DesktopPaths | None = None,
) -> tuple[bool, str]:
    """Validate, persist, and register global shortcut on KDE Plasma 6, GNOME, or Windows."""
    valid, result = validate_shortcut(shortcut)
    if not valid:
        return False, result
    normalized = result

    if sys.platform == "win32":
        if normalized:
            return True, f"Đã lưu phím tắt Windows: {normalized}."
        return True, "Đã tắt phím tắt toàn cục trên Windows."

    p = paths or DesktopPaths.default()
    wrapper = ensure_cli_wrapper(p)
    icon_file = ensure_app_icon(p)

    p.apps_dir.mkdir(parents=True, exist_ok=True)
    trigger_file = p.apps_dir / TRIGGER_DESKTOP_ID
    trigger_file.write_text(
        render_trigger_desktop_entry(str(wrapper), str(icon_file), normalized),
        encoding="utf-8",
    )
    os.chmod(trigger_file, 0o644)

    env = detect_desktop_env()
    kwrite = shutil.which("kwriteconfig6")
    if env == "kde" or (env == "other" and kwrite):
        clean_env = clean_subprocess_env()
        sycoca = shutil.which("kbuildsycoca6")
        if sycoca:
            try:
                subprocess.run([sycoca], capture_output=True, timeout=5.0, check=False, env=clean_env)
            except (OSError, subprocess.SubprocessError):
                pass

        if kwrite:
            try:
                subprocess.run(
                    [
                        kwrite,
                        "--file",
                        "kglobalshortcutsrc",
                        "--group",
                        "services",
                        "--group",
                        TRIGGER_DESKTOP_ID,
                        "--key",
                        "_launch",
                        normalized if normalized else "none",
                    ],
                    capture_output=True,
                    timeout=3.0,
                    check=False,
                    env=clean_env,
                )
            except (OSError, subprocess.SubprocessError):
                pass

        action_arg = _format_gvariant_str_list(KDE_ACTION_ID)
        keycode = shortcut_to_qt_keycode(normalized) if normalized else None
        keys_arg = f"[{keycode}]" if keycode is not None else "@ai []"
        _gdbus_call("doRegister", action_arg)
        _gdbus_call("setForeignShortcut", action_arg, keys_arg)
        dbus_ok = _gdbus_call("setShortcut", action_arg, keys_arg, "4") is not None

        if normalized:
            suffix = " (hiệu lực ngay trên KDE)." if dbus_ok else " (đã ghi file cấu hình KDE)."
            return True, f"Đã áp dụng phím tắt: {normalized}{suffix}"
        return True, "Đã xóa phím tắt toàn cục trên KDE."

    if env == "gnome":
        return _apply_gnome_shortcut(normalized, str(wrapper))

    if normalized:
        return (
            True,
            f"Đã lưu trigger .desktop. Hãy gán phím tắt '{normalized}' tới '{wrapper} --trigger' trong cài đặt hệ thống.",
        )
    return True, "Đã xóa phím tắt toàn cục."


def open_system_shortcuts_settings() -> tuple[bool, str]:
    """Open native KDE/GNOME keyboard shortcuts settings module."""
    env = clean_subprocess_env()
    kcmshell = shutil.which("kcmshell6")
    if kcmshell and (detect_desktop_env() == "kde" or not shutil.which("gnome-control-center")):
        try:
            subprocess.Popen([kcmshell, "kcm_keys"], env=env)
            return True, "Đã mở Cài đặt phím tắt KDE."
        except OSError as exc:
            return False, f"Không thể mở kcmshell6: {exc}"

    gnome_cc = shutil.which("gnome-control-center")
    if gnome_cc:
        try:
            subprocess.Popen([gnome_cc, "keyboard"], env=env)
            return True, "Đã mở Cài đặt phím tắt GNOME."
        except OSError as exc:
            return False, f"Không thể mở gnome-control-center: {exc}"

    return False, "Không tìm thấy trình cấu hình phím tắt hệ thống (kcmshell6 / gnome-control-center)."


class KdeShortcutBlocker:
    """Temporarily blocks KDE global shortcuts while recording a key sequence."""

    def __init__(self) -> None:
        self._blocked = False
        self._iface: object | None = None

    def _get_interface(self):
        if self._iface is not None:
            return self._iface
        if detect_desktop_env() != "kde":
            return None
        try:
            from PyQt6.QtDBus import QDBusConnection, QDBusInterface

            bus = QDBusConnection.sessionBus()
            if not bus.isConnected():
                return None
            iface = QDBusInterface(
                "org.kde.kglobalaccel",
                "/kglobalaccel",
                "org.kde.KGlobalAccel",
                bus,
            )
            if not iface.isValid():
                return None
            self._iface = iface
            return iface
        except Exception:
            return None

    def block(self) -> None:
        if self._blocked:
            return
        iface = self._get_interface()
        if iface is None:
            return
        try:
            iface.call("blockGlobalShortcuts", True)
            self._blocked = True
        except Exception:
            pass

    def unblock(self) -> None:
        if not self._blocked:
            return
        iface = self._get_interface()
        self._blocked = False
        if iface is None:
            return
        try:
            iface.call("blockGlobalShortcuts", False)
        except Exception:
            pass
