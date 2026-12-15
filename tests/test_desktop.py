"""Tests for desktop launcher creation and global shortcut integration."""

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from screen_translate.desktop import (
    APP_DESKTOP_ID,
    TRIGGER_DESKTOP_ID,
    DesktopPaths,
    apply_global_shortcut,
    create_launchers,
    find_shortcut_conflicts,
    get_launcher_status,
    normalize_shortcut,
    parse_gvariant_output,
    qt_shortcut_to_gnome,
    remove_desktop_launcher,
    validate_shortcut,
)


def _temp_paths(root: Path) -> DesktopPaths:
    return DesktopPaths(
        project_dir=root / "proj",
        bin_dir=root / "bin",
        apps_dir=root / "applications",
        icons_dir=root / "icons/hicolor/scalable/apps",
        autostart_dir=root / "autostart",
        desktop_dir=root / "Desktop",
    )


class TestDesktop(unittest.TestCase):
    def test_normalize_and_validate_shortcut(self) -> None:
        self.assertEqual(normalize_shortcut("super+shift+t"), "Meta+Shift+T")
        self.assertEqual(normalize_shortcut("alt+control+s"), "Ctrl+Alt+S")
        self.assertEqual(normalize_shortcut(""), "")

        ok, val = validate_shortcut("super+shift+t")
        self.assertTrue(ok)
        self.assertEqual(val, "Meta+Shift+T")

        ok_empty, val_empty = validate_shortcut("")
        self.assertTrue(ok_empty)
        self.assertEqual(val_empty, "")

        ok_fn, val_fn = validate_shortcut("f9")
        self.assertTrue(ok_fn)
        self.assertEqual(val_fn, "F9")

        ok_bad, err_bad = validate_shortcut("t")
        self.assertFalse(ok_bad)
        self.assertIn("bổ trợ", err_bad)

        ok_mod_only, _ = validate_shortcut("Ctrl+Shift")
        self.assertFalse(ok_mod_only)

    def test_qt_shortcut_to_gnome(self) -> None:
        self.assertEqual(qt_shortcut_to_gnome("Meta+Shift+T"), "<Super><Shift>t")
        self.assertEqual(qt_shortcut_to_gnome("Ctrl+Alt+S"), "<Control><Alt>s")
        self.assertEqual(qt_shortcut_to_gnome("F9"), "F9")
        self.assertEqual(qt_shortcut_to_gnome(""), "")

    def test_parse_gvariant_output(self) -> None:
        self.assertEqual(parse_gvariant_output("([301989972],)"), ([301989972],))
        self.assertEqual(parse_gvariant_output("(@ai [],)"), ([],))
        self.assertEqual(parse_gvariant_output("(@a(ssssssaiai) [],)"), ([],))
        conflict_str = (
            "([('Edit Tiles', 'Bật/tắt trình biên tập lát', 'kwin', 'KWin', "
            "'default', 'Default Context', [268435540], [268435540])],)"
        )
        parsed = parse_gvariant_output(conflict_str)
        self.assertIsInstance(parsed, tuple)
        self.assertEqual(parsed[0][0][2], "kwin")

    def test_create_launchers_and_remove_desktop_icon(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = _temp_paths(Path(tmp))
            paths.project_dir.mkdir(parents=True, exist_ok=True)

            with patch("screen_translate.desktop.shutil.which", return_value=None):
                created = create_launchers(
                    create_menu=True,
                    create_desktop=True,
                    enable_autostart=True,
                    paths=paths,
                )

            wrapper = paths.bin_dir / "screen-translate"
            icon_file = paths.icons_dir / "screen-translate.svg"
            menu_file = paths.apps_dir / APP_DESKTOP_ID
            desktop_file = paths.desktop_dir / APP_DESKTOP_ID
            auto_file = paths.autostart_dir / APP_DESKTOP_ID

            for target in (wrapper, icon_file, menu_file, desktop_file, auto_file):
                self.assertIn(target, created)
                self.assertTrue(target.exists())

            self.assertTrue(os.stat(wrapper).st_mode & stat.S_IXUSR)
            self.assertTrue(os.stat(desktop_file).st_mode & stat.S_IXUSR)
            self.assertIn("<svg", icon_file.read_text(encoding="utf-8"))
            self.assertIn("Actions=Capture;Settings;Quit;", menu_file.read_text(encoding="utf-8"))
            self.assertIn("X-GNOME-Autostart-enabled=true", auto_file.read_text(encoding="utf-8"))

            status = get_launcher_status(paths)
            self.assertTrue(status.menu_exists)
            self.assertTrue(status.desktop_exists)
            self.assertTrue(status.autostart_exists)
            self.assertTrue(status.icon_exists)

            self.assertTrue(remove_desktop_launcher(paths))
            self.assertFalse(remove_desktop_launcher(paths))
            self.assertFalse(get_launcher_status(paths).desktop_exists)

            with patch("screen_translate.desktop.shutil.which", return_value=None):
                create_launchers(
                    create_menu=False,
                    create_desktop=False,
                    enable_autostart=False,
                    paths=paths,
                )
            self.assertFalse(get_launcher_status(paths).autostart_exists)

    def test_find_shortcut_conflicts_filters_own_component(self) -> None:
        sample = (
            "(["
            "('_launch', 'Screen Translate (Chụp & Dịch)', 'screen-translate-trigger.desktop', "
            "'Screen Translate (Chụp & Dịch)', 'default', 'Default Context', [301989972], [301989972]),"
            "('Edit Tiles', 'Bật/tắt trình biên tập lát', 'kwin', 'KWin', "
            "'default', 'Default Context', [301989972], [301989972])"
            "],)"
        )
        with (
            patch("screen_translate.desktop.detect_desktop_env", return_value="kde"),
            patch("screen_translate.desktop._gdbus_call", return_value=sample),
        ):
            conflicts = find_shortcut_conflicts("Meta+Shift+T")

        self.assertEqual(conflicts, ["KWin: Bật/tắt trình biên tập lát"])

    def test_apply_global_shortcut_kde_and_gnome(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = _temp_paths(Path(tmp))
            paths.project_dir.mkdir(parents=True, exist_ok=True)

            def fake_which(name: str):
                mapping = {
                    "kwriteconfig6": "/usr/bin/kwriteconfig6",
                    "kbuildsycoca6": "/usr/bin/kbuildsycoca6",
                    "gdbus": "/usr/bin/gdbus",
                }
                return mapping.get(name)

            calls: list[list[str]] = []

            def fake_run(cmd, **_kwargs):
                calls.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 0, stdout="([301989972],)\n", stderr="")

            with (
                patch("screen_translate.desktop.detect_desktop_env", return_value="kde"),
                patch("screen_translate.desktop.shutil.which", side_effect=fake_which),
                patch("screen_translate.desktop.subprocess.run", side_effect=fake_run),
            ):
                ok, msg = apply_global_shortcut("Ctrl+Alt+S", paths=paths)

            self.assertTrue(ok)
            self.assertIn("Ctrl+Alt+S", msg)
            trigger_file = paths.apps_dir / TRIGGER_DESKTOP_ID
            self.assertTrue(trigger_file.exists())
            self.assertIn("X-KDE-Shortcuts=Ctrl+Alt+S", trigger_file.read_text(encoding="utf-8"))

            joined_cmds = [" ".join(c) for c in calls]
            self.assertTrue(any("kwriteconfig6" in c and "Ctrl+Alt+S" in c for c in joined_cmds))
            self.assertTrue(any("KGlobalAccel.doRegister" in c for c in joined_cmds))
            self.assertTrue(any("KGlobalAccel.setForeignShortcut" in c for c in joined_cmds))
            self.assertTrue(any("KGlobalAccel.setShortcut" in c and " 4" in c for c in joined_cmds))

            # GNOME test
            gnome_calls: list[list[str]] = []

            def fake_gnome_run(cmd, **_kwargs):
                gnome_calls.append(list(cmd))
                if cmd[:3] == ["/usr/bin/gsettings", "get", "org.gnome.settings-daemon.plugins.media-keys"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout="@as []\n", stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with (
                patch("screen_translate.desktop.detect_desktop_env", return_value="gnome"),
                patch(
                    "screen_translate.desktop.shutil.which",
                    side_effect=lambda n: "/usr/bin/gsettings" if n == "gsettings" else None,
                ),
                patch("screen_translate.desktop.subprocess.run", side_effect=fake_gnome_run),
            ):
                ok_g, msg_g = apply_global_shortcut("Meta+Shift+T", paths=paths)

            self.assertTrue(ok_g)
            self.assertIn("<Super><Shift>t", msg_g)
            self.assertTrue(
                any("binding" in c and "<Super><Shift>t" in c for c in gnome_calls)
            )
