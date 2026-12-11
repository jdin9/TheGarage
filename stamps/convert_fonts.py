"""Convert the font data in the OpenSCAD stamp file (FONTS = [...]) to fonts.json.

Usage: python3 stamps/convert_fonts.py path/to/pottery_stamps_multifont.scad
"""
import ast
import json
import os
import re
import sys


def convert(scad_path, out_path):
    text = open(scad_path, encoding="utf-8").read()
    start = text.index("FONTS = [")
    end = text.index("\n];", start) + len("\n];")
    body = text[start + len("FONTS = "):end - 1]           # the list (its closing ] is kept)
    body = re.sub(r"//[^\n]*", "", body)                    # drop any comments inside the data
    fonts = ast.literal_eval(body)
    out = []
    for name, mid, span, glyphs in fonts:
        out.append({"name": name, "mid": mid, "span": span,
                    "glyphs": [{"ch": ch, "k": k, "bb": bb, "paths": paths}
                               for ch, k, bb, paths in glyphs]})
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, separators=(",", ":"))
    return [(f["name"], len(f["glyphs"])) for f in out]


if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    print(convert(sys.argv[1], os.path.join(here, "fonts.json")))
