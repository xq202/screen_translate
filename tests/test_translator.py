"""Tests for Ollama translation client."""

import json
import unittest
from unittest.mock import MagicMock, patch

from screen_translate.ocr import OcrBlock
from screen_translate.translator import (
    extract_json_object,
    resolve_model,
    strip_think_tags,
    translate_blocks,
)


class TestTranslator(unittest.TestCase):
    def test_strip_think_tags_and_extract_json(self) -> None:
        raw = '<think>reasoning here</think>\n```json\n{"0": "Xin chào", "1": "Tạm biệt"}\n```'
        self.assertTrue(strip_think_tags(raw).startswith("```json"))
        parsed = extract_json_object(raw)
        self.assertEqual(parsed, {"0": "Xin chào", "1": "Tạm biệt"})

    def test_translate_blocks_multi_json_and_fallback(self) -> None:
        blocks = [
            OcrBlock(id=0, text="Hello", x=0, y=0, w=50, h=20, avg_line_height=16, confidence=95.0),
            OcrBlock(id=1, text="Settings", x=0, y=30, w=60, h=20, avg_line_height=16, confidence=95.0),
        ]

        mock_resp_batch = MagicMock()
        mock_resp_batch.raise_for_status.return_value = None
        mock_resp_batch.json.return_value = {
            "message": {"content": json.dumps({"0": "Xin chào"})}
        }

        mock_resp_single = MagicMock()
        mock_resp_single.raise_for_status.return_value = None
        mock_resp_single.json.return_value = {
            "message": {"content": "Cài đặt"}
        }

        with patch("screen_translate.translator.requests.post", side_effect=[mock_resp_batch, mock_resp_single]) as mock_post:
            result = translate_blocks(
                blocks,
                target_language="Vietnamese",
                base_url="http://localhost:11434",
                model="deepseek-v4.1-flash:latest",
                source_language="English",
            )

        self.assertEqual(result, {0: "Xin chào", 1: "Cài đặt"})
        sent_sys_prompt = mock_post.call_args_list[0].kwargs["json"]["messages"][0]["content"]
        self.assertIn("from English into Vietnamese", sent_sys_prompt)

    def test_translate_single_retries_if_output_equals_source(self) -> None:
        block = OcrBlock(
            id=0,
            text="Click here to continue to the next step.",
            x=0,
            y=0,
            w=100,
            h=20,
            avg_line_height=16,
            confidence=95.0,
        )

        resp_echo = MagicMock()
        resp_echo.raise_for_status.return_value = None
        resp_echo.json.return_value = {
            "message": {"content": "Click here to continue to the next step."}
        }

        resp_vi = MagicMock()
        resp_vi.raise_for_status.return_value = None
        resp_vi.json.return_value = {
            "message": {"content": "Nhấn vào đây để tiếp tục bước tiếp theo."}
        }

        with patch("screen_translate.translator.requests.post", side_effect=[resp_echo, resp_vi]) as mock_post:
            result = translate_blocks(
                [block],
                target_language="Vietnamese",
                base_url="http://localhost:11434",
                model="gemma3:1b",
                source_language="English",
            )

        self.assertEqual(mock_post.call_count, 2)
        self.assertEqual(result, {0: "Nhấn vào đây để tiếp tục bước tiếp theo."})

    def test_resolve_model_prefers_dedicated_mt_models(self) -> None:
        with patch(
            "screen_translate.translator.list_models",
            return_value=["gemma3:1b", "demonbyron/HY-MT1.5-1.8B:latest"],
        ):
            self.assertEqual(resolve_model(), "demonbyron/HY-MT1.5-1.8B:latest")

    def test_dedicated_mt_models_use_native_prompts_without_json_mode(self) -> None:
        blocks = [
            OcrBlock(id=0, text="Hello", x=0, y=0, w=50, h=20, avg_line_height=16, confidence=95.0),
            OcrBlock(id=1, text="Settings", x=0, y=30, w=60, h=20, avg_line_height=16, confidence=95.0),
        ]

        resp1 = MagicMock()
        resp1.raise_for_status.return_value = None
        resp1.json.return_value = {"response": "Xin chào"}

        resp2 = MagicMock()
        resp2.raise_for_status.return_value = None
        resp2.json.return_value = {"response": "Cài đặt<｜hy_place▁holder▁no▁2｜>"}

        with patch("screen_translate.translator.requests.post", side_effect=[resp1, resp2]) as mock_post:
            res = translate_blocks(
                blocks,
                target_language="Vietnamese",
                model="hf.co/mradermacher/HY-MT1.5-1.8B-i1-GGUF:IQ3_M",
                source_language="English",
            )

        self.assertEqual(res, {0: "Xin chào", 1: "Cài đặt"})
        self.assertTrue(mock_post.call_args_list[0].args[0].endswith("/api/generate"))
        payload0 = mock_post.call_args_list[0].kwargs["json"]
        self.assertTrue(payload0["raw"])
        self.assertFalse(payload0["stream"])
        self.assertNotIn("format", payload0)
        self.assertIn("<｜hy_begin▁of▁sentence｜><｜hy_User｜>", payload0["prompt"])
        self.assertIn("Translate the following segment into Vietnamese", payload0["prompt"])
        self.assertTrue(payload0["prompt"].endswith("<｜hy_Assistant｜>"))
        self.assertIn("<｜hy_place▁holder▁no▁2｜>", payload0["options"]["stop"])

        resp_tg = MagicMock()
        resp_tg.raise_for_status.return_value = None
        resp_tg.json.return_value = {"message": {"content": "Xin chào"}}

        with patch("screen_translate.translator.requests.post", return_value=resp_tg) as mock_post_tg:
            translate_blocks(
                [blocks[0]],
                target_language="Vietnamese",
                model="translategemma:4b",
                source_language="English",
            )
        self.assertTrue(mock_post_tg.call_args_list[0].args[0].endswith("/api/chat"))
        payload_tg = mock_post_tg.call_args_list[0].kwargs["json"]
        self.assertIn("English (en) to Vietnamese (vi)", payload_tg["messages"][0]["content"])

        zh_block = OcrBlock(id=0, text="点击这里继续", x=0, y=0, w=80, h=20, avg_line_height=16, confidence=95.0)
        resp_zh = MagicMock()
        resp_zh.raise_for_status.return_value = None
        resp_zh.json.return_value = {"response": "Nhấn vào đây để tiếp tục"}
        with patch("screen_translate.translator.requests.post", return_value=resp_zh) as mock_post_zh:
            zh_res = translate_blocks(
                [zh_block],
                target_language="Vietnamese",
                model="hf.co/mradermacher/HY-MT1.5-1.8B-i1-GGUF:IQ3_M",
                source_language="Chinese (Simplified)",
            )
        self.assertEqual(zh_res, {0: "Nhấn vào đây để tiếp tục"})
        payload_zh = mock_post_zh.call_args_list[0].kwargs["json"]
        self.assertIn("将以下文本翻译为越南语", payload_zh["prompt"])
        self.assertNotIn("将以下文本翻译为Vietnamese", payload_zh["prompt"])
