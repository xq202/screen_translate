"""Tests for OCR TSV parsing, CJK joining, and libtesseract integration."""

import unittest
from PIL import Image, ImageDraw

from screen_translate.ocr import (
    join_line_words,
    list_available_languages,
    parse_tsv_to_blocks,
    recognize_blocks,
)


class TestOcr(unittest.TestCase):
    def test_join_line_words_handles_latin_and_cjk(self) -> None:
        self.assertEqual(join_line_words(["Hello", "world"]), "Hello world")
        self.assertEqual(join_line_words(["日本", "語", "テスト"]), "日本語テスト")
        self.assertEqual(join_line_words(["Use", "日本語", "now"]), "Use 日本語 now")

    def test_parse_tsv_to_blocks_groups_paragraphs_and_scales(self) -> None:
        tsv = "\n".join(
            [
                "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext",
                "5\t1\t1\t1\t1\t1\t20\t20\t40\t16\t92.0\tHello",
                "5\t1\t1\t1\t1\t2\t68\t20\t44\t16\t90.0\tworld",
                "5\t1\t1\t1\t2\t1\t20\t40\t50\t16\t88.0\tfrom",
                "5\t1\t1\t1\t2\t2\t76\t40\t60\t16\t91.0\tFedora",
                "5\t1\t2\t1\t1\t1\t20\t140\t80\t18\t95.0\tFooter",
            ]
        )
        blocks = parse_tsv_to_blocks(tsv, scale=2.0, image_size=(200, 120))
        self.assertEqual(len(blocks), 2)
        self.assertEqual(blocks[0].text, "Hello world from Fedora")
        self.assertEqual((blocks[0].x, blocks[0].y, blocks[0].w, blocks[0].h), (10, 10, 58, 18))
        self.assertEqual(blocks[1].text, "Footer")
        self.assertEqual((blocks[1].x, blocks[1].y, blocks[1].w, blocks[1].h), (10, 70, 40, 9))

    def test_parse_tsv_to_blocks_subtracts_padding(self) -> None:
        tsv = "\n".join(
            [
                "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext",
                "5\t1\t1\t1\t1\t1\t44\t44\t60\t20\t95.0\tPadded",
            ]
        )
        blocks = parse_tsv_to_blocks(tsv, scale=2.0, image_size=(100, 100), pad=24)
        self.assertEqual(len(blocks), 1)
        self.assertEqual((blocks[0].x, blocks[0].y, blocks[0].w, blocks[0].h), (10, 10, 30, 10))

    def test_parse_tsv_to_blocks_handles_locale_comma_confidence(self) -> None:
        tsv = "\n".join(
            [
                "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext",
                "5\t1\t1\t1\t1\t1\t32\t39\t75\t31\t96,627609\tClick",
                "5\t1\t1\t1\t1\t2\t119\t39\t73\t31\t96,944336\there",
            ]
        )
        blocks = parse_tsv_to_blocks(tsv, scale=3.0, image_size=(180, 30), pad=24)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].text, "Click here")

    def test_parse_tsv_filters_icon_noise_and_splits_menu_rows(self) -> None:
        tsv = "\n".join(
            [
                "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext",
                # Low-confidence icon noise
                "5\t1\t1\t1\t1\t1\t10\t20\t20\t20\t18.0\t°o°",
                # Two distinct sidebar menu items with vertical gap > 0.9 * line_h
                "5\t1\t2\t1\t1\t1\t50\t20\t80\t16\t94.0\tIssues",
                "5\t1\t2\t1\t2\t1\t50\t54\t120\t16\t93.0\tMerge",
                "5\t1\t2\t1\t2\t2\t175\t54\t90\t16\t92.0\trequests",
            ]
        )
        blocks = parse_tsv_to_blocks(tsv, scale=1.0, image_size=(300, 120))
        self.assertEqual([b.text for b in blocks], ["Issues", "Merge requests"])

    def test_recognize_blocks_end_to_end_if_tessdata_present(self) -> None:
        langs = list_available_languages()
        if "eng" not in langs:
            self.skipTest("eng.traineddata not installed")

        img = Image.new("RGB", (600, 160), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        draw.text((30, 30), "Screen Translate Fedora", fill=(0, 0, 0))
        draw.text((30, 90), "Local Ollama Translation", fill=(0, 0, 0))

        blocks = recognize_blocks(img, languages="eng", upscale_factor=3.0)
        self.assertGreaterEqual(len(blocks), 1)
        combined = " ".join(b.text for b in blocks)
        self.assertTrue("Fedora" in combined or "Ollama" in combined, f"OCR output was: {combined!r}")
