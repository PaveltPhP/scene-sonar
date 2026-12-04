# -*- coding: utf-8 -*-
"""Font-aware text labels for the generated PNGs.

Pillow's built-in bitmap font is ASCII-only, so non-Latin text turns into boxes.
This helper picks a system TTF that has Latin + Cyrillic glyphs and silently
falls back to the default font when none is found.
"""
import os

from PIL import ImageFont

_CANDIDATES = [
    r"C:\Windows\Fonts\segoeui.ttf",
    r"C:\Windows\Fonts\arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    "/Library/Fonts/Arial.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
]

_cache = {}


def _font(size):
    key = int(size)
    if key in _cache:
        return _cache[key]
    font = None
    for path in _CANDIDATES:
        if os.path.exists(path):
            try:
                font = ImageFont.truetype(path, key)
                break
            except Exception:
                pass
    _cache[key] = font
    return font


def label(draw, xy, text, size=15, fill=(235, 238, 245)):
    font = _font(size)
    if font is None:
        draw.text(xy, text, fill=fill)
    else:
        draw.text(xy, text, font=font, fill=fill)
