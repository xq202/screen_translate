"""Tests for embedded local translator and engine dispatch."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from screen_translate.config import AppConfig
from screen_translate.local_translator import (
    DEFAULT_MODEL_SUBDIR,
    MARIAN_MODEL_SUBDIR,
    NLLB_MODEL_SUBDIR,
    LocalTranslationError,
    _detect_prefix_tokens,
    detect_model_architecture,
    detect_source_flores,
    find_local_model_dir,
    language_to_flores,
    translate_blocks_local,
)
from screen_translate.ocr import OcrBlock
from screen_translate.translator import translate_blocks_for_config


class TestLocalTranslator(unittest.TestCase):
    def _populate_dummy_nllb_dir(self, target: Path) -> None:
        target.mkdir(parents=True, exist_ok=True)
        for fname in ("model.bin", "sentencepiece.bpe.model", "config.json"):
            (target / fname).write_bytes(b"ok")

    def _populate_dummy_marian_dir(self, target: Path) -> None:
        target.mkdir(parents=True, exist_ok=True)
        for fname in ("model.bin", "source.spm", "target.spm", "config.json"):
            (target / fname).write_bytes(b"ok")

    def test_find_local_model_dir_env_meipass_and_priority(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_dir = Path(tmp) / "custom_model"
            self._populate_dummy_nllb_dir(env_dir)

            with patch.dict(os.environ, {"SCREEN_TRANSLATE_MODEL_DIR": str(env_dir)}):
                self.assertEqual(find_local_model_dir(), env_dir)

            bundle_root = Path(tmp) / "bundle"
            marian_dir = bundle_root / "models" / MARIAN_MODEL_SUBDIR
            nllb_dir = bundle_root / "models" / NLLB_MODEL_SUBDIR
            self._populate_dummy_marian_dir(marian_dir)
            self._populate_dummy_nllb_dir(nllb_dir)

            with (
                patch.dict(os.environ, {"SCREEN_TRANSLATE_MODEL_DIR": ""}),
                patch.object(sys, "_MEIPASS", str(bundle_root), create=True),
                patch("screen_translate.local_translator._search_roots", return_value=[bundle_root]),
            ):
                # NLLB takes priority over Marian when both are present
                self.assertEqual(find_local_model_dir(), nllb_dir)

    def test_detect_model_architecture(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            nllb = Path(tmp) / "nllb"
            marian = Path(tmp) / "marian"
            self._populate_dummy_nllb_dir(nllb)
            self._populate_dummy_marian_dir(marian)
            self.assertEqual(detect_model_architecture(nllb), "nllb")
            self.assertEqual(detect_model_architecture(marian), "marian")

    def test_find_local_model_dir_returns_none_for_incomplete_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            incomplete = Path(tmp) / "incomplete"
            incomplete.mkdir(parents=True)
            (incomplete / "model.bin").write_bytes(b"ok")
            with patch("screen_translate.local_translator._search_roots", return_value=[]):
                self.assertIsNone(find_local_model_dir(str(incomplete)))

    def test_language_to_flores_and_detect_source_flores(self) -> None:
        self.assertEqual(language_to_flores("Vietnamese"), "vie_Latn")
        self.assertEqual(language_to_flores("Chinese (Simplified)"), "zho_Hans")
        self.assertEqual(language_to_flores("Chinese (Traditional)"), "zho_Hant")
        self.assertEqual(language_to_flores("Japanese"), "jpn_Jpan")
        self.assertEqual(language_to_flores("Korean"), "kor_Hang")
        self.assertEqual(language_to_flores("rus_Cyrl"), "rus_Cyrl")

        self.assertEqual(detect_source_flores("Hello world"), "eng_Latn")
        self.assertEqual(detect_source_flores("Xin chào Việt Nam"), "vie_Latn")
        self.assertEqual(detect_source_flores("合并请求"), "zho_Hans")
        self.assertEqual(detect_source_flores("合併請求", ocr_languages="chi_tra+eng"), "zho_Hant")
        self.assertEqual(detect_source_flores("設定を保存"), "jpn_Jpan")
        self.assertEqual(detect_source_flores("설정을 저장"), "kor_Hang")
        self.assertEqual(detect_source_flores("Сохранить изменения"), "rus_Cyrl")
        self.assertEqual(detect_source_flores("Sauvegarder", ocr_languages="fra+eng"), "fra_Latn")

    def test_translate_blocks_local_batches_and_maps_ids(self) -> None:
        blocks = [
            OcrBlock(id=10, text="Hello world", x=0, y=0, w=50, h=20, avg_line_height=14, confidence=95.0),
            OcrBlock(id=25, text="Save changes", x=0, y=30, w=60, h=20, avg_line_height=14, confidence=95.0),
        ]
        mock_translator = MagicMock()
        mock_translator.translate_texts.return_value = ["Xin chào thế giới", "Lưu thay đổi"]

        with tempfile.TemporaryDirectory() as tmp:
            model_dir = Path(tmp) / DEFAULT_MODEL_SUBDIR
            self._populate_dummy_nllb_dir(model_dir)
            with patch(
                "screen_translate.local_translator._get_translator",
                return_value=mock_translator,
            ):
                result = translate_blocks_local(
                    blocks,
                    model_dir=str(model_dir),
                    source_language="Auto",
                    target_language="Vietnamese",
                    ocr_languages="eng",
                )

        mock_translator.translate_texts.assert_called_once_with(
            ["Hello world", "Save changes"],
            source_language="Auto",
            target_language="Vietnamese",
            ocr_languages="eng",
        )
        self.assertEqual(result, {10: "Xin chào thế giới", 25: "Lưu thay đổi"})

    def test_translate_blocks_local_raises_when_missing(self) -> None:
        blk = OcrBlock(id=0, text="Hello", x=0, y=0, w=40, h=18, avg_line_height=14, confidence=95.0)
        with patch("screen_translate.local_translator.find_local_model_dir", return_value=None):
            with self.assertRaises(LocalTranslationError):
                translate_blocks_local([blk])

    def test_translate_blocks_for_config_dispatches_by_engine(self) -> None:
        blk = OcrBlock(id=0, text="Hello", x=0, y=0, w=40, h=18, avg_line_height=14, confidence=95.0)

        cfg_local = AppConfig(
            translation_engine="local",
            local_model_dir="/tmp/m",
            source_language="Auto",
            target_language="Vietnamese",
            ocr_languages="eng",
        )
        with patch(
            "screen_translate.translator.translate_blocks_local",
            return_value={0: "Xin chào"},
        ) as mock_local:
            res_local = translate_blocks_for_config([blk], cfg_local)
        self.assertEqual(res_local, {0: "Xin chào"})
        mock_local.assert_called_once_with(
            [blk],
            model_dir="/tmp/m",
            source_language="Auto",
            target_language="Vietnamese",
            ocr_languages="eng",
        )

        cfg_ollama = AppConfig(
            translation_engine="ollama",
            ollama_url="http://localhost:11434",
            ollama_model="gemma3:1b",
            target_language="Vietnamese",
        )
        with patch(
            "screen_translate.translator.translate_blocks",
            return_value={0: "Chào"},
        ) as mock_ollama:
            res_ollama = translate_blocks_for_config([blk], cfg_ollama)
        self.assertEqual(res_ollama, {0: "Chào"})
        mock_ollama.assert_called_once()

    def test_detect_prefix_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mdir = Path(tmp)
            self.assertEqual(_detect_prefix_tokens(mdir), [])

            (mdir / "shared_vocabulary.json").write_text(
                json.dumps(["</s>", "<unk>", ".", ">>vie<<"]), encoding="utf-8"
            )
            self.assertEqual(_detect_prefix_tokens(mdir), [">>vie<<"])

            (mdir / "tokenizer_config.json").write_text(
                json.dumps({"target_lang": "vie"}), encoding="utf-8"
            )
            self.assertEqual(_detect_prefix_tokens(mdir), [">>vie<<"])

            (mdir / "shared_vocabulary.json").write_text(
                json.dumps(["</s>", "<unk>", "."]), encoding="utf-8"
            )
            self.assertEqual(_detect_prefix_tokens(mdir), [])
