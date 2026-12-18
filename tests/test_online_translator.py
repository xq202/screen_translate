"""Tests for online translation (Google Translate & OpenAI-compatible API) and Settings UI."""

import json
import os
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from screen_translate.config import AppConfig
from screen_translate.desktop import LauncherStatus
from screen_translate.ocr import OcrBlock
from screen_translate.online_translator import (
    OnlineTranslationError,
    language_to_google_code,
    translate_blocks_google,
    translate_blocks_online,
    translate_blocks_openai_compat,
)
from screen_translate.settings_dialog import SettingsDialog
from screen_translate.translator import translate_blocks_for_config


class TestOnlineTranslator(unittest.TestCase):
    def test_language_to_google_code(self) -> None:
        self.assertEqual(language_to_google_code("Auto", is_source=True), "auto")
        self.assertEqual(language_to_google_code("Auto", is_source=False), "vi")
        self.assertEqual(language_to_google_code("Vietnamese", is_source=False), "vi")
        self.assertEqual(language_to_google_code("Chinese (Simplified)", is_source=True), "zh-CN")
        self.assertEqual(language_to_google_code("Chinese (Traditional)", is_source=True), "zh-TW")
        self.assertEqual(language_to_google_code("Japanese", is_source=True), "ja")
        self.assertEqual(language_to_google_code("Korean", is_source=True), "ko")
        self.assertEqual(language_to_google_code("Russian", is_source=True), "ru")
        self.assertEqual(language_to_google_code("ja", is_source=True), "ja")

    def test_translate_blocks_google_single_and_multi(self) -> None:
        blocks = [
            OcrBlock(id=0, text="Merge requests", x=0, y=0, w=80, h=20, avg_line_height=16, confidence=95.0),
            OcrBlock(id=1, text="Settings", x=0, y=30, w=60, h=20, avg_line_height=16, confidence=95.0),
        ]

        def fake_post(url, params=None, data=None, headers=None, timeout=None):
            resp = MagicMock()
            resp.status_code = 200
            q = (data or {}).get("q", "")
            mapping = {
                "Merge requests": "Yêu cầu hợp nhất",
                "Settings": "Cài đặt",
            }
            resp.json.return_value = [[[mapping[q], q, None, None]], None, "en"]
            return resp

        mock_session = MagicMock()
        mock_session.post.side_effect = fake_post
        mock_session.__enter__.return_value = mock_session
        mock_session.__exit__.return_value = False

        with patch("screen_translate.online_translator.requests.Session", return_value=mock_session):
            single = translate_blocks_google([blocks[0]], source_language="Auto", target_language="Vietnamese")
            multi = translate_blocks_google(blocks, source_language="English", target_language="Vietnamese")

        self.assertEqual(single, {0: "Yêu cầu hợp nhất"})
        self.assertEqual(multi, {0: "Yêu cầu hợp nhất", 1: "Cài đặt"})

    def test_translate_blocks_google_errors(self) -> None:
        blk = OcrBlock(id=0, text="Hello", x=0, y=0, w=40, h=18, avg_line_height=16, confidence=95.0)

        resp_429 = MagicMock()
        resp_429.status_code = 429
        resp_429.text = "Too Many Requests"
        sess_429 = MagicMock()
        sess_429.post.return_value = resp_429
        sess_429.__enter__.return_value = sess_429
        sess_429.__exit__.return_value = False

        with patch("screen_translate.online_translator.requests.Session", return_value=sess_429):
            with self.assertRaises(OnlineTranslationError) as ctx:
                translate_blocks_google([blk])
            self.assertIn("429", str(ctx.exception))

        sess_net = MagicMock()
        sess_net.post.side_effect = requests.ConnectionError("offline")
        sess_net.__enter__.return_value = sess_net
        sess_net.__exit__.return_value = False

        with patch("screen_translate.online_translator.requests.Session", return_value=sess_net):
            with self.assertRaises(OnlineTranslationError):
                translate_blocks_google([blk])

    def test_translate_blocks_openai_compat_batch_fallback_and_validation(self) -> None:
        blocks = [
            OcrBlock(id=0, text="Hello", x=0, y=0, w=40, h=18, avg_line_height=16, confidence=95.0),
            OcrBlock(id=1, text="Save", x=0, y=24, w=40, h=18, avg_line_height=16, confidence=95.0),
        ]

        with self.assertRaises(OnlineTranslationError):
            translate_blocks_openai_compat(blocks, "Vietnamese", "https://api.openai.com/v1", "", "gpt-4o-mini")

        resp_batch = MagicMock()
        resp_batch.status_code = 200
        resp_batch.json.return_value = {
            "choices": [{"message": {"content": json.dumps({"0": "Xin chào"})}}]
        }
        resp_single = MagicMock()
        resp_single.status_code = 200
        resp_single.json.return_value = {"choices": [{"message": {"content": "Lưu"}}]}

        with patch(
            "screen_translate.online_translator.requests.post",
            side_effect=[resp_batch, resp_single],
        ) as mock_post:
            res = translate_blocks_openai_compat(
                blocks,
                target_language="Vietnamese",
                api_url="https://api.openai.com/v1/",
                api_key="sk-test",
                model="gpt-4o-mini",
                source_language="English",
            )

        self.assertEqual(res, {0: "Xin chào", 1: "Lưu"})
        self.assertEqual(mock_post.call_args_list[0].args[0], "https://api.openai.com/v1/chat/completions")

    def test_translate_blocks_for_config_dispatches_online(self) -> None:
        blk = OcrBlock(id=0, text="Open", x=0, y=0, w=40, h=18, avg_line_height=16, confidence=95.0)
        cfg_google = AppConfig(
            translation_engine="online",
            online_provider="google",
            source_language="Auto",
            target_language="Vietnamese",
            timeout_seconds=25,
        )
        with patch("screen_translate.translator.translate_blocks_online", return_value={0: "Mở"}) as mock_on:
            out = translate_blocks_for_config([blk], cfg_google)
        self.assertEqual(out, {0: "Mở"})
        mock_on.assert_called_once()
        self.assertEqual(mock_on.call_args.kwargs["provider"], "google")

        with patch("screen_translate.online_translator.translate_blocks_openai_compat", return_value={0: "Mở API"}) as mock_api:
            out2 = translate_blocks_online(
                [blk],
                provider="openai_compat",
                api_url="https://example.com/v1",
                api_key="sk-123",
                model="gpt-4o-mini",
            )
        self.assertEqual(out2, {0: "Mở API"})
        mock_api.assert_called_once()

    def test_settings_dialog_toggles_online_local_and_ollama_fields(self) -> None:
        _qt_app = QApplication.instance() or QApplication([])
        cfg = AppConfig(
            translation_engine="online",
            online_provider="google",
            online_api_url="https://api.openai.com/v1",
            online_api_key="",
            online_model="gpt-4o-mini",
        )
        fake_launcher = LauncherStatus(
            False,
            False,
            False,
            False,
            Path("/tmp/menu"),
            Path("/tmp/desktop"),
            Path("/tmp/autostart"),
            Path("/tmp/icon"),
        )
        with (
            patch("screen_translate.settings_dialog.list_available_languages", return_value=["eng", "vie"]),
            patch("screen_translate.settings_dialog.is_local_engine_available", return_value=(True, "/tmp/model")),
            patch("screen_translate.settings_dialog.read_kde_live_shortcut", return_value=None),
            patch("screen_translate.settings_dialog.get_launcher_status", return_value=fake_launcher),
        ):
            dlg = SettingsDialog(cfg)
            try:
                # 1. Online + Google
                self.assertEqual(dlg._engine_combo.currentData(), "online")
                self.assertFalse(dlg._online_group.isHidden())
                self.assertTrue(dlg._online_api_fields.isHidden())
                self.assertTrue(dlg._ollama_group.isHidden())
                self.assertTrue(dlg._timeout_spin.isEnabled())

                # 2. Online + OpenAI-compatible API
                api_idx = dlg._online_provider_combo.findData("openai_compat")
                dlg._online_provider_combo.setCurrentIndex(api_idx)
                self.assertFalse(dlg._online_api_fields.isHidden())
                self.assertTrue(dlg._custom_prompt.isEnabled())

                # 3. Local offline
                loc_idx = dlg._engine_combo.findData("local")
                dlg._engine_combo.setCurrentIndex(loc_idx)
                self.assertTrue(dlg._online_group.isHidden())
                self.assertTrue(dlg._ollama_group.isHidden())
                self.assertFalse(dlg._timeout_spin.isEnabled())

                # 4. Ollama
                ol_idx = dlg._engine_combo.findData("ollama")
                dlg._engine_combo.setCurrentIndex(ol_idx)
                self.assertTrue(dlg._online_group.isHidden())
                self.assertFalse(dlg._ollama_group.isHidden())
                self.assertTrue(dlg._ollama_url.isEnabled())
            finally:
                dlg.close()
