"""Fonts for the letter and number stamps.

Two kinds of font, both giving the same glyph shape the stamp builder uses:
  * preloaded fonts, from fonts.json (converted from the OpenSCAD reference file);
  * uploaded fonts (.ttf or .otf), rendered here and traced into outlines.

A glyph is {"k": scale, "bb": [x0, x1, y0, y1], "paths": [[[x, y], ...], ...]}, in units of the
capital letter height (baseline at y = 0). Holes are separate paths (filled even-odd).
"""
import functools
import json
import os

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from skimage import measure

HERE = os.path.dirname(os.path.abspath(__file__))
PRESET_FILE = os.path.join(HERE, "fonts.json")
UPLOAD_MAX_BYTES = 10 * 1024 * 1024
RENDER_PX = 400              # size used to render an uploaded font before tracing
TRACE_TOL_PX = 0.3           # outline simplification tolerance, in rendered pixels
ASCENDERS = "bdfhklt"
DESCENDERS = "gjpqy"


class FontError(ValueError):
    """Raised when a font can't be used."""


class Font:
    """A font with its vertical range (mid, span, in capital-height units) and glyph lookup."""

    def __init__(self, name, mid, span, lookup):
        self.name = name
        self.mid = float(mid)
        self.span = float(span)
        self._lookup = lookup

    def glyph(self, ch):
        return self._lookup(ch)


@functools.lru_cache(maxsize=1)
def _preset_data():
    with open(PRESET_FILE, encoding="utf-8") as fh:
        return json.load(fh)


def preset_names():
    return [f["name"] for f in _preset_data()]


def load_preset(name):
    for entry in _preset_data():
        if entry["name"] == name:
            index = {g["ch"]: {"k": g["k"], "bb": g["bb"], "paths": g["paths"]}
                     for g in entry["glyphs"]}
            return Font(name, entry["mid"], entry["span"], index.get)
    raise FontError("That font isn't one of the preloaded fonts.")


def _render_glyph(pil_font, ch, cap_px):
    if ch.isspace():
        return None
    x0, y0, x1, y1 = pil_font.getbbox(ch, anchor="ls")
    if x1 <= x0 or y1 <= y0:
        return None
    pad = 4
    w = int(x1 - x0) + 2 * pad
    h = int(y1 - y0) + 2 * pad
    im = Image.new("L", (w, h), 0)
    ImageDraw.Draw(im).text((pad - x0, pad - y0), ch, font=pil_font, fill=255, anchor="ls")
    mask = np.asarray(im) > 127
    if not mask.any():
        return None
    # Trace the outlines. The mask is padded so every contour closes.
    contours = measure.find_contours(np.pad(mask, 1).astype(float), 0.5)
    origin_col = pad - x0
    origin_row = pad - y0
    paths = []
    for c in contours:
        x = (c[:, 1] - 1 - origin_col) / cap_px
        y = -(c[:, 0] - 1 - origin_row) / cap_px
        pts = measure.approximate_polygon(np.stack([x, y], axis=1), tolerance=TRACE_TOL_PX / cap_px)
        if len(pts) >= 3:
            paths.append([[round(float(a), 4), round(float(b), 4)] for a, b in pts])
    if not paths:
        return None
    allp = np.array([p for path in paths for p in path])
    bb = [float(allp[:, 0].min()), float(allp[:, 0].max()),
          float(allp[:, 1].min()), float(allp[:, 1].max())]
    return {"k": 1.0, "bb": bb, "paths": paths}


def _vertical_range(glyph):
    tops = [glyph(c)["bb"][3] for c in ASCENDERS if glyph(c)]
    bottoms = [glyph(c)["bb"][2] for c in DESCENDERS if glyph(c)]
    if not tops or not bottoms:
        return 0.5, 1.0
    top, bottom = max(tops), min(bottoms)
    return (top + bottom) / 2, top - bottom


def load_uploaded(path, name):
    """Load a .ttf or .otf file the user uploaded."""
    try:
        pil_font = ImageFont.truetype(path, RENDER_PX)
    except Exception as exc:  # PIL/FreeType raise several error types for bad files
        raise FontError("That file isn't a font I can read. Use a .ttf or .otf file.") from exc
    cap_box = pil_font.getbbox("H", anchor="ls")
    cap_px = -cap_box[1]
    if cap_px <= 0:
        raise FontError("I couldn't find capital letters in that font.")
    cache = {}

    def glyph(ch):
        if ch not in cache:
            cache[ch] = _render_glyph(pil_font, ch, cap_px)
        return cache[ch]

    mid, span = _vertical_range(glyph)
    return Font(name, mid, span, glyph)
