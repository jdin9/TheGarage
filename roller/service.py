"""Turn a design file and a set of options into a roller STL.

This mirrors the pipeline in the command-line script (svg_to_roller.py), but takes its
settings as plain arguments so the web app can call it.
"""

import math
import os

from . import svg_to_roller as core

SIZES = core.SIZES
PAGE_LEN = SIZES["large"]          # the design page is always the large roller's length
QUALITY = {                        # name -> (around, samples per mm)
    "draft": (360, 2.0),
    "standard": (720, 3.0),
    "fine": (1080, 4.0),
}


class ValidationError(ValueError):
    """Raised for option values the roller cannot be built with."""


def build_stl(design_path, out_path, *, size="large", fit="stretch", part="bottom",
              mode="raised", diameter=40.0, length=None, edge=2.0, core_wall=3.0,
              relief=1.0, margin=0.0, quality="standard", mirror=False):
    """Write the roller STL to out_path and return a dict describing it."""
    if size not in SIZES:
        raise ValidationError("Size must be test, small or large.")
    if fit not in ("stretch", "crop"):
        raise ValidationError("Fit must be stretch or crop.")
    if part not in ("bottom", "middle", "top"):
        raise ValidationError("Part must be bottom, middle or top.")
    if mode not in ("raised", "cut"):
        raise ValidationError("Mode must be raised or cut.")
    if quality not in QUALITY:
        raise ValidationError("Quality must be draft, standard or fine.")

    around, per_mm = QUALITY[quality]
    R = diameter / 2
    Rc = R - relief
    Ri = Rc - core_wall
    L = length if length is not None else SIZES[size]
    circ = 2 * math.pi * Rc

    if relief <= 0:
        raise ValidationError("Relief must be greater than 0.")
    if edge < 0:
        raise ValidationError("Edge must be 0 or more.")
    if core_wall <= 0 or Ri < 0.5:
        raise ValidationError("Core wall must be above 0 and leave at least 0.5 mm of bore.")
    if L <= 2 * edge:
        raise ValidationError("Length must be larger than twice the edge rounding.")

    z_samples = max(2, int(round(L * per_mm)))

    # Stretch squeezes the whole design onto the roller. Crop keeps the design at full
    # scale and shows one window of it.
    if fit == "crop":
        page_len = PAGE_LEN
        t0 = {"top": 0.0, "middle": (page_len - L) / 2, "bottom": page_len - L}[part]
    else:
        page_len = L
        t0 = 0.0

    ext = os.path.splitext(design_path)[1].lower()
    if ext == ".png":
        cov = core.coverage_from_png(design_path, circ, page_len, L, t0, around, z_samples,
                                     margin, mirror)
        shapes = None
    else:
        subs = core.polygons_from_svg(design_path)
        shapes = len(subs)
        cov = core.rasterize_design(subs, circ, page_len, L, t0, around, z_samples,
                                    margin, mirror)

    tris = core.build_triangles(cov, R, Rc, Ri, L, edge, relief, around, z_samples, mode)
    core.write_binary_stl(out_path, tris, name=os.path.basename(out_path))

    return {
        "triangles": int(len(tris)),
        "length_mm": L,
        "diameter_mm": diameter,
        "mode": mode,
        "fit": fit,
        "part": part if fit == "crop" else None,
        "subpaths": shapes,
    }


def output_name(design_name, *, size, mode, fit, part):
    """Filename that includes every option, so different versions never overwrite."""
    base = os.path.splitext(os.path.basename(design_name))[0]
    crop = f"_crop-{part}" if fit == "crop" else ""
    return f"{base}_{size}_{mode}{crop}_roller.stl"
