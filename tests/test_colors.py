"""Tests for screenshot palette sampling."""

import unittest
from PIL import Image

from screen_translate.colors import sample_box_palette


class TestColors(unittest.TestCase):
    def test_light_background_picks_dark_text(self) -> None:
        img = Image.new("RGB", (200, 100), (245, 245, 245))
        palette = sample_box_palette(img, (20, 20, 100, 30))
        self.assertEqual(palette.bg_rgb, (245, 245, 245))
        self.assertLess(palette.fg_rgb[0], 50)

    def test_dark_background_picks_light_text(self) -> None:
        img = Image.new("RGB", (200, 100), (20, 24, 32))
        palette = sample_box_palette(img, (20, 20, 100, 30))
        self.assertEqual(palette.bg_rgb, (20, 24, 32))
        self.assertGreater(palette.fg_rgb[0], 200)
