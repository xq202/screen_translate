"""Tests for configuration load/save."""

import tempfile
import unittest
from pathlib import Path

from screen_translate.config import AppConfig


class TestConfig(unittest.TestCase):
    def test_config_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg = AppConfig(
                ollama_url="http://127.0.0.1:11434",
                ollama_model="qwen2.5:7b",
                translation_engine="online",
                online_provider="openai_compat",
                online_api_url="https://api.example.com/v1",
                online_api_key="sk-secret",
                online_model="gpt-4o-mini",
                target_language="Vietnamese",
                ocr_languages="eng+jpn",
                overlay_opacity=0.85,
                shortcut="Ctrl+Alt+S",
            )
            cfg.save(cfg_path)

            loaded = AppConfig.load(cfg_path)
            self.assertEqual(loaded.ollama_url, "http://127.0.0.1:11434")
            self.assertEqual(loaded.ollama_model, "qwen2.5:7b")
            self.assertEqual(loaded.translation_engine, "online")
            self.assertEqual(loaded.online_provider, "openai_compat")
            self.assertEqual(loaded.online_api_url, "https://api.example.com/v1")
            self.assertEqual(loaded.online_api_key, "sk-secret")
            self.assertEqual(loaded.online_model, "gpt-4o-mini")
            self.assertEqual(loaded.target_language, "Vietnamese")
            self.assertEqual(loaded.ocr_languages, "eng+jpn")
            self.assertEqual(loaded.overlay_opacity, 0.85)
            self.assertEqual(loaded.shortcut, "Ctrl+Alt+S")

    def test_config_default_shortcut_and_engine(self) -> None:
        cfg = AppConfig()
        self.assertEqual(cfg.translation_engine, "local")
        self.assertTrue(cfg.shortcut in ("Meta+Shift+T", "Alt+Shift+T"))

    def test_config_handles_corrupt_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "broken.json"
            cfg_path.write_text("{not valid json", encoding="utf-8")
            loaded = AppConfig.load(cfg_path)
            self.assertEqual(loaded, AppConfig())
