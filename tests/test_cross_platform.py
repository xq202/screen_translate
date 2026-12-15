"""Tests for Windows support and PyInstaller frozen-bundle path resolution."""

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PyQt6.QtWidgets import QApplication, QMenu

from screen_translate.app import ScreenTranslateApp
from screen_translate.capture import detect_backends
from screen_translate.config import AppConfig
from screen_translate.desktop import DesktopPaths, ensure_cli_wrapper
from screen_translate.local_translator import _prepare_windows_dll_dirs
from screen_translate.ocr import _run_cli_tsv, _win_tesseract_dirs, find_tessdata_dir


def _load_make_zip():
    spec = importlib.util.spec_from_file_location(
        "screen_translate_make_zip",
        Path(__file__).resolve().parent.parent / "packaging" / "make_zip.py",
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
from screen_translate.runtime import clean_subprocess_env
from screen_translate.win_hotkey import (
    MOD_ALT,
    MOD_CONTROL,
    MOD_NOREPEAT,
    MOD_SHIFT,
    MOD_WIN,
    qt_shortcut_to_win32,
)


class TestCrossPlatform(unittest.TestCase):
    def test_qt_shortcut_to_win32_conversion(self) -> None:
        self.assertEqual(
            qt_shortcut_to_win32("Alt+Shift+T"),
            (MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, ord("T")),
        )
        self.assertEqual(
            qt_shortcut_to_win32("Ctrl+Alt+S"),
            (MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, ord("S")),
        )
        self.assertEqual(
            qt_shortcut_to_win32("Meta+F9"),
            (MOD_WIN | MOD_NOREPEAT, 0x78),
        )
        self.assertIsNone(qt_shortcut_to_win32(""))

    def test_detect_backends_prefers_win32_on_windows(self) -> None:
        with patch.object(sys, "platform", "win32"):
            self.assertEqual(detect_backends("auto"), ["win32", "qt"])

    def test_find_tessdata_dir_discovers_meipass_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp)
            td = bundle / "tessdata"
            td.mkdir(parents=True)
            (td / "eng.traineddata").write_bytes(b"fake")

            with patch.object(sys, "_MEIPASS", str(bundle), create=True):
                found = find_tessdata_dir()
            self.assertEqual(found, str(td))

    def test_ensure_cli_wrapper_returns_executable_when_frozen(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_exe = Path(tmp) / "screen-translate"
            fake_exe.write_bytes(b"")
            paths = DesktopPaths(
                project_dir=Path(tmp),
                bin_dir=Path(tmp) / "bin",
                apps_dir=Path(tmp) / "apps",
                icons_dir=Path(tmp) / "icons",
                autostart_dir=Path(tmp) / "autostart",
                desktop_dir=Path(tmp) / "Desktop",
            )
            with (
                patch.object(sys, "frozen", True, create=True),
                patch.object(sys, "executable", str(fake_exe)),
            ):
                resolved = ensure_cli_wrapper(paths)
            self.assertEqual(resolved, fake_exe.resolve())
            self.assertFalse((paths.bin_dir / "screen-translate").exists())

    def test_clean_subprocess_env_strips_pyinstaller_qt_vars(self) -> None:
        base = {
            "PATH": "/usr/bin",
            "LD_LIBRARY_PATH": "/app/_internal",
            "LD_LIBRARY_PATH_ORIG": "/opt/custom/lib",
            "QT_PLUGIN_PATH": "/app/_internal/PyQt6/Qt6/plugins",
            "QML2_IMPORT_PATH": "/app/_internal/PyQt6/Qt6/qml",
        }
        with (
            patch.object(sys, "frozen", True, create=True),
            patch.object(sys, "_MEIPASS", "/app/_internal", create=True),
        ):
            cleaned = clean_subprocess_env(base)
        self.assertEqual(cleaned["LD_LIBRARY_PATH"], "/opt/custom/lib")
        self.assertNotIn("LD_LIBRARY_PATH_ORIG", cleaned)
        self.assertNotIn("QT_PLUGIN_PATH", cleaned)
        self.assertNotIn("QML2_IMPORT_PATH", cleaned)

        base_no_orig = {
            "PATH": "/usr/bin",
            "LD_LIBRARY_PATH": "/app/_internal",
            "QT_PLUGIN_PATH": "/app/_internal/PyQt6/Qt6/plugins",
        }
        with (
            patch.object(sys, "frozen", True, create=True),
            patch.object(sys, "_MEIPASS", "/app/_internal", create=True),
        ):
            cleaned2 = clean_subprocess_env(base_no_orig)
        self.assertNotIn("LD_LIBRARY_PATH", cleaned2)
        self.assertNotIn("QT_PLUGIN_PATH", cleaned2)

    def test_detect_backends_wayland_skips_qt_when_spectacle_available(self) -> None:
        with (
            patch.object(sys, "platform", "linux"),
            patch.dict(os.environ, {"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "KDE"}),
            patch("screen_translate.capture.shutil.which", side_effect=lambda c: "/usr/bin/spectacle" if c == "spectacle" else None),
        ):
            self.assertEqual(detect_backends("auto"), ["spectacle"])

    def test_win_tesseract_dirs_includes_localappdata(self) -> None:
        fake_local = os.path.join("tmp", "localappdata")
        with patch.dict(os.environ, {"LOCALAPPDATA": fake_local}):
            dirs = _win_tesseract_dirs()
        self.assertIn(Path(fake_local) / "Programs" / "Tesseract-OCR", dirs)

    def test_run_cli_tsv_uses_utf8_encoding(self) -> None:
        img = Image.new("RGB", (32, 16), (255, 255, 255))
        fake_proc = SimpleNamespace(returncode=0, stdout="tsv-ok", stderr="")
        with (
            patch("screen_translate.ocr._find_tesseract_cli", return_value="tesseract"),
            patch("screen_translate.ocr.subprocess.run", return_value=fake_proc) as mock_run,
        ):
            out = _run_cli_tsv(img, tessdata_dir="", lang="vie")
        self.assertEqual(out, "tsv-ok")
        self.assertEqual(mock_run.call_args.kwargs.get("encoding"), "utf-8")
        self.assertEqual(mock_run.call_args.kwargs.get("errors"), "replace")

    def test_zip_directory_creates_archive_with_root_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src = tmp_path / "ScreenTranslate"
            (src / "_internal").mkdir(parents=True)
            (src / "ScreenTranslate.exe").write_bytes(b"exe")
            (src / "_internal" / "data.bin").write_bytes(b"data")
            out_zip = tmp_path / "out" / "bundle.zip"
            zip_directory = _load_make_zip().zip_directory

            result = zip_directory(src, out_zip)
            self.assertEqual(result, out_zip.resolve())
            self.assertTrue(out_zip.is_file())
            with zipfile.ZipFile(out_zip, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("ScreenTranslate/ScreenTranslate.exe", names)
                self.assertIn("ScreenTranslate/_internal/data.bin", names)

    def test_prepare_windows_dll_dirs_registers_and_keeps_handles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp)
            expected_subdirs = [
                bundle / "sentencepiece",
                bundle / "sentencepiece.libs",
                bundle / "numpy.libs",
                bundle / "ctranslate2",
                bundle / "PyQt6" / "Qt6" / "bin",
            ]
            for d in expected_subdirs:
                d.mkdir(parents=True)

            handles_list: list[object] = []
            dirs_added: set[Path] = set()
            added_calls: list[str] = []

            def fake_add_dll_dir(path: str):
                added_calls.append(path)
                return f"handle:{path}"

            with (
                patch.object(sys, "platform", "win32"),
                patch.object(sys, "_MEIPASS", str(bundle), create=True),
                patch.object(os, "add_dll_directory", side_effect=fake_add_dll_dir, create=True),
                patch("screen_translate.local_translator._WIN_DLL_HANDLES", handles_list),
                patch("screen_translate.local_translator._WIN_DLL_DIRS_ADDED", dirs_added),
            ):
                _prepare_windows_dll_dirs()
                first_count = len(added_calls)
                _prepare_windows_dll_dirs()
                second_count = len(added_calls)

            for d in expected_subdirs:
                self.assertIn(str(d), added_calls)
                self.assertIn(f"handle:{d}", handles_list)
            self.assertEqual(first_count, second_count)

    def test_tray_dynamic_menu_skips_sync_ollama_and_caches_ocr_langs(self) -> None:
        qt_app = QApplication.instance() or QApplication([])
        cfg = AppConfig(ollama_url="http://localhost:11434", ollama_model="qwen2.5:7b")

        with patch("screen_translate.app.AppConfig.load", return_value=cfg):
            controller = ScreenTranslateApp(qt_app, once=True)

        controller._engine_menu = QMenu()
        controller._lang_menu = QMenu()
        controller._ocr_menu = QMenu()
        controller._model_menu = QMenu()

        with (
            patch("screen_translate.app.AppConfig.load", return_value=cfg),
            patch("screen_translate.app.list_models") as mock_list_models,
            patch("screen_translate.app.list_available_languages", return_value=["eng", "vie"]) as mock_langs,
        ):
            controller._rebuild_dynamic_menus()
            controller._rebuild_dynamic_menus()

        mock_list_models.assert_not_called()
        self.assertEqual(mock_langs.call_count, 1)
        placeholder_actions = controller._model_menu.actions()
        self.assertEqual(len(placeholder_actions), 1)
        self.assertFalse(placeholder_actions[0].isEnabled())
        self.assertIn("Ollama", placeholder_actions[0].text())

        controller._on_ollama_models_loaded("http://localhost:11434", ["qwen2.5:7b", "llama3.2"])
        model_actions = controller._model_menu.actions()
        self.assertEqual([a.text() for a in model_actions], ["qwen2.5:7b", "llama3.2"])
        self.assertTrue(model_actions[0].isChecked())
        self.assertFalse(model_actions[1].isChecked())
