"""Color sampling utilities for rendering readable translation overlays."""

from __future__ import annotations

from dataclasses import dataclass
from statistics import median
from PIL import Image


@dataclass(frozen=True)
class BoxPalette:
    """Colors derived from a text box's surrounding screenshot region."""

    bg_rgb: tuple[int, int, int]
    fg_rgb: tuple[int, int, int]
    border_rgb: tuple[int, int, int]


def relative_luminance(rgb: tuple[int, int, int]) -> float:
    """Compute WCAG-like perceived luminance in [0, 255]."""
    r, g, b = rgb
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def sample_box_palette(
    image: Image.Image,
    bbox: tuple[int, int, int, int],
) -> BoxPalette:
    """Sample perimeter pixels of bbox to pick matching background and high-contrast text color."""
    x, y, w, h = bbox
    iw, ih = image.size
    if iw <= 0 or ih <= 0 or w <= 0 or h <= 0:
        return BoxPalette((24, 24, 30), (248, 250, 252), (99, 102, 241))

    x0 = max(0, x - 2)
    y0 = max(0, y - 2)
    x1 = min(iw - 1, x + w + 1)
    y1 = min(ih - 1, y + h + 1)

    samples: list[tuple[int, int, int]] = []
    step_x = max(1, (x1 - x0) // 16)
    step_y = max(1, (y1 - y0) // 12)

    for px in range(x0, x1 + 1, step_x):
        samples.append(image.getpixel((px, y0))[:3])
        samples.append(image.getpixel((px, y1))[:3])
    for py in range(y0, y1 + 1, step_y):
        samples.append(image.getpixel((x0, py))[:3])
        samples.append(image.getpixel((x1, py))[:3])

    if not samples:
        return BoxPalette((24, 24, 30), (248, 250, 252), (99, 102, 241))

    bg = (
        int(median(p[0] for p in samples)),
        int(median(p[1] for p in samples)),
        int(median(p[2] for p in samples)),
    )
    lum = relative_luminance(bg)
    if lum >= 140.0:
        fg = (15, 23, 42)
        border = (max(0, bg[0] - 42), max(0, bg[1] - 42), max(0, bg[2] - 42))
    else:
        fg = (248, 250, 252)
        border = (min(255, bg[0] + 55), min(255, bg[1] + 55), min(255, bg[2] + 55))

    return BoxPalette(bg_rgb=bg, fg_rgb=fg, border_rgb=border)
