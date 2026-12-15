"""Runtime helpers for frozen PyInstaller bundles."""

from __future__ import annotations

import os
import sys
from typing import Mapping


def clean_subprocess_env(base_env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return a copy of the environment safe for spawning external system binaries.

    PyInstaller sets LD_LIBRARY_PATH (preserving the prior value in LD_LIBRARY_PATH_ORIG)
    and pyi_rth_pyqt6.py sets QT_PLUGIN_PATH / QML2_IMPORT_PATH to the bundled Qt6 inside
    _MEIPASS. Passing those variables to external KDE/system Qt tools (like spectacle,
    kwriteconfig6, kbuildsycoca6, kcmshell6) causes Qt ABI mismatches and crashes.
    """
    env = dict(os.environ if base_env is None else base_env)
    meipass = getattr(sys, "_MEIPASS", "") or ""
    frozen = bool(getattr(sys, "frozen", False))

    def _points_to_bundle(val: str) -> bool:
        if not val:
            return False
        if meipass and meipass in val:
            return True
        return "_internal" in val

    should_clean = frozen or _points_to_bundle(env.get("LD_LIBRARY_PATH", "")) or _points_to_bundle(
        env.get("QT_PLUGIN_PATH", "")
    )
    if not should_clean:
        return env

    if "LD_LIBRARY_PATH_ORIG" in env:
        orig = env.pop("LD_LIBRARY_PATH_ORIG")
        if orig:
            env["LD_LIBRARY_PATH"] = orig
        else:
            env.pop("LD_LIBRARY_PATH", None)
    elif frozen or _points_to_bundle(env.get("LD_LIBRARY_PATH", "")):
        env.pop("LD_LIBRARY_PATH", None)

    if "DYLD_LIBRARY_PATH_ORIG" in env:
        orig_dyld = env.pop("DYLD_LIBRARY_PATH_ORIG")
        if orig_dyld:
            env["DYLD_LIBRARY_PATH"] = orig_dyld
        else:
            env.pop("DYLD_LIBRARY_PATH", None)
    elif frozen or _points_to_bundle(env.get("DYLD_LIBRARY_PATH", "")):
        env.pop("DYLD_LIBRARY_PATH", None)

    for key in ("QT_PLUGIN_PATH", "QML2_IMPORT_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH", "QT_CONF"):
        val = env.get(key, "")
        if frozen or _points_to_bundle(val):
            env.pop(key, None)

    return env
