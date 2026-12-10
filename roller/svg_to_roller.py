#!/usr/bin/env python3
"""
svg_to_roller.py - wrap an SVG or PNG design once around a texture roller and save an STL.

The roller is a hollow tube with a plain outer surface and fully rounded ends. The
design runs the full length of the roller, over the rounded ends, and is either raised
from the surface (--mode raised) or carved into it (--mode cut). The wall thickness is
the same along the whole roller. The output STL is a single closed mesh, ready for
your slicer.

Usage examples:
  python3 svg_to_roller.py design.svg
  python3 svg_to_roller.py design.png
  python3 svg_to_roller.py design.svg --mode cut
  python3 svg_to_roller.py design.svg --relief 1.0 --edge 2
  python3 svg_to_roller.py design.svg --length 120 --diameter 40 --core-wall 3 -o my_roller.stl

Requirements (one-time install):
  python3 -m pip install numpy pillow svgelements

Notes:
  * Filled shapes work best. Convert strokes to outlines first
    (Inkscape: Path > Stroke to Path; Illustrator: Object > Expand).
  * Holes (like the inside of an O) are handled with even-odd fill.
  * The design is stretched to the full roller. Use a page that matches
    circumference x length (119.4 x 150 mm for the default roller) for no distortion.
  * If the design appears mirrored on the clay, rerun with --mirror.
"""

import argparse
import math
import os
import struct
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFilter
from svgelements import SVG, Close, Move, Path, Shape

ARC_STEPS = 12          # points per rounded end
SIZES = {               # roller length in mm for each --size
    "test": 25.4,       # 1 inch
    "small": 50.8,      # 2 inches
    "large": 150.0,
}
SUPERSAMPLE = 4         # anti-aliasing factor for the design raster
RESAMPLE_BOX = getattr(Image, "Resampling", Image).BOX
RESAMPLE_LANCZOS = getattr(Image, "Resampling", Image).LANCZOS


def _path_to_subpaths(shape_path):
    """Walk a Path's segments and return one (N, 2) point array per subpath.
    Curves are sampled into straight pieces; Move starts a new subpath."""
    out = []
    cur = []
    for seg in shape_path:
        if isinstance(seg, Move):
            if len(cur) >= 3:
                out.append(np.array(cur, dtype=float))
            cur = []
            if seg.end is not None:
                cur.append((seg.end.x, seg.end.y))
            continue
        if isinstance(seg, Close) or seg.end is None:
            continue  # the polygon fill closes the shape itself
        try:
            seg_len = seg.length()
        except Exception:
            seg_len = 10.0
        n = int(min(200, max(2, seg_len * 4)))
        for t in np.linspace(0, 1, n)[1:]:
            p = seg.point(t)
            cur.append((p.x, p.y))
    if len(cur) >= 3:
        out.append(np.array(cur, dtype=float))
    return out


def polygons_from_svg(path):
    """Return a list of (N, 2) point arrays, one per closed subpath, in SVG units."""
    svg = SVG.parse(path)
    subs = []
    for el in svg.elements():
        if not isinstance(el, Shape):
            continue
        try:
            shape_path = Path(el)
        except Exception as exc:  # pragma: no cover
            print(f"Warning: skipped an element that could not be read: {exc}")
            continue
        subs.extend(_path_to_subpaths(shape_path))
    if not subs:
        raise ValueError("No filled shapes were found in the SVG.")
    return subs


def _layout(circ, length, margin):
    """Return the usable design area in mm. The design is stretched to fill it."""
    usable_w = circ                                   # fills seam to seam
    usable_h = length - 2 * margin
    if usable_w <= 0 or usable_h <= 0:
        raise ValueError("Margin is too large for the roller size.")
    return usable_w, usable_h


def rasterize_design(subs, circ, length, win_len, t0, around, z_samples, margin, mirror):
    """Lay the design out on a page of `length` mm (its top at 0), then keep the window
    that starts `t0` mm down the page and is `win_len` mm tall. Returns a
    (around, z_samples) array of coverage values from 0 (no relief) to 1 (full relief)."""
    all_pts = np.vstack(subs)
    xmin, ymin = all_pts.min(axis=0)
    xmax, ymax = all_pts.max(axis=0)
    w = max(xmax - xmin, 1e-9)
    h = max(ymax - ymin, 1e-9)

    usable_w, usable_h = _layout(circ, length, margin)
    sx = usable_w / w                                 # mm per SVG unit, around the roller
    sy = usable_h / h                                 # mm per SVG unit, along the roller

    px_per_mm = around * SUPERSAMPLE / circ
    W = around * SUPERSAMPLE
    H = max(1, int(round(win_len * px_per_mm)))

    acc = np.zeros((H, W), dtype=bool)
    for pts in subs:
        xs = (pts[:, 0] - xmin) * sx * px_per_mm
        ys = (margin + (pts[:, 1] - ymin) * sy - t0) * px_per_mm
        if mirror:
            xs = W - xs
        im = Image.new("L", (W, H), 0)
        ImageDraw.Draw(im).polygon(list(zip(xs.tolist(), ys.tolist())), fill=255)
        acc ^= np.asarray(im) > 0                     # even-odd so holes work

    img = Image.fromarray((acc * 255).astype(np.uint8), "L")
    return _coverage_from_canvas(img, around, z_samples)


def _coverage_from_canvas(img, around, z_samples):
    """Downsample a 0-255 canvas (row 0 = top of design) to (around, z_samples) coverage."""
    arr = np.asarray(img, dtype=np.uint8)
    H, W = arr.shape

    # The roller is a loop, so the blur must wrap around the seam. Blurring a
    # three-times tiled copy and keeping the middle copy removes the visible line
    # where the design meets itself.
    tiled = Image.fromarray(np.hstack([arr, arr, arr]), "L")
    # A medium-strong blur turns each stair-step into a soft slope.
    # Two passes give a smoother falloff than one large blur.
    tiled = tiled.filter(ImageFilter.GaussianBlur(1.8 * SUPERSAMPLE))
    tiled = tiled.filter(ImageFilter.GaussianBlur(0.6 * SUPERSAMPLE))
    smooth = tiled.crop((W, 0, 2 * W, H))

    small = smooth.resize((around, z_samples), RESAMPLE_BOX)
    cov = np.asarray(small, dtype=float) / 255.0      # shape (z_samples, around)
    # Row 0 of the image is the top of the design, so flip to put z=0 first.
    cov = cov[::-1, :].T                              # shape (around, z_samples)
    # Keep the blurred values as they are (no sharpening ramp), so walls rise
    # gradually instead of forming steep zigzag steps.
    cov = np.clip(cov, 0.0, 1.0)
    return cov


def coverage_from_png(path, circ, length, win_len, t0, around, z_samples, margin, mirror):
    """Use a PNG as the design. Dark pixels become raised relief, light pixels stay flat.
    Transparent areas count as light. Returns the same (around, z_samples) array as
    rasterize_design()."""
    src = Image.open(path)
    if src.mode in ("RGBA", "LA") or (src.mode == "P" and "transparency" in src.info):
        src = src.convert("RGBA")
        white = Image.new("RGBA", src.size, (255, 255, 255, 255))
        src = Image.alpha_composite(white, src)
    src = src.convert("L")
    src = Image.eval(src, lambda v: 255 - v)          # invert: dark -> raised (255)

    usable_w, usable_h = _layout(circ, length, margin)

    px_per_mm = around * SUPERSAMPLE / circ
    W = around * SUPERSAMPLE
    H = max(1, int(round(win_len * px_per_mm)))

    # Fit the image to the usable page area, in canvas pixels.
    new_w = W
    new_h = max(1, int(round(usable_h * px_per_mm)))
    resized = src.resize((new_w, new_h), RESAMPLE_LANCZOS)
    if mirror:
        resized = resized.transpose(Image.FLIP_LEFT_RIGHT)

    canvas = Image.new("L", (W, H), 0)
    canvas.paste(resized, (0, int(round((margin - t0) * px_per_mm))))
    return _coverage_from_canvas(canvas, around, z_samples)


def _arc(cz, cr, rad, a0, a1):
    """Points on a circle arc in (z, radius) space, from angle a0 to a1 (radians)."""
    angles = np.linspace(a0, a1, ARC_STEPS)
    return [(cz + rad * math.cos(a), cr + rad * math.sin(a)) for a in angles]


def build_triangles(cov, R, Rc, Ri, L, edge, relief, around, z_samples, mode):
    """Build the closed roller surface as one revolved profile.

    The outer surface runs the full length with rounded ends and no lip or border.
    In 'raised' mode the base sits at Rc and the design rises to R. In 'cut' mode the
    base sits at R and the design is carved in to Rc. The inner bore is rounded at
    both ends too, and the wall keeps the same thickness along the whole roller.
    Returns an (F, 3, 3) array of triangle vertices."""
    Rb = Rc if mode == "raised" else R                # base radius of the outer surface
    sign = 1.0 if mode == "raised" else -1.0          # raised: add relief, cut: subtract it
    wall = Rb - Ri
    rad = min(edge, 0.45 * wall)                      # end rounding, limited by the wall
    ro = rad                                          # outer rounding
    ri = rad                                          # inner rounding
    z_last = z_samples - 1

    # Profile loop in (z, radius) order, going round once:
    #   inner end (bottom) -> bore -> inner end (top) -> top face -> top rounded
    #   outer end -> outer surface back to the bottom -> bottom rounded outer end
    #   -> bottom face (closes back to the start).
    prof = []                                         # (z, r, relief index or -1)
    for z, r in _arc(ri, Ri + ri, ri, math.pi, 1.5 * math.pi):
        prof.append((z, r, -1))
    for z, r in _arc(L - ri, Ri + ri, ri, 1.5 * math.pi, 2 * math.pi):
        prof.append((z, r, -1))
    # Outer end and surface, traversed from the top down to the bottom.
    def outer_index(z):
        return int(np.clip(round(z / L * z_last), 0, z_last))
    for z, r in _arc(L - ro, Rb - ro, ro, 0.0, 0.5 * math.pi):
        prof.append((z, r, outer_index(z)))
    # One profile point per texture sample, at exactly the z where that sample sits,
    # so every row of the relief maps to one ring of the mesh (no repeated or skipped rows).
    grid = np.linspace(0, L, z_samples)
    for i in range(z_last, -1, -1):
        if ro < grid[i] < L - ro:
            prof.append((grid[i], Rb, i))
    for z, r in _arc(ro, Rb - ro, ro, 0.5 * math.pi, math.pi):
        prof.append((z, r, outer_index(z)))

    z = np.array([p[0] for p in prof])
    rb = np.array([p[1] for p in prof])
    zi = np.array([p[2] for p in prof])
    M = len(prof)

    has = zi >= 0
    zi_c = np.where(has, zi, 0)
    relief_pts = cov[:, zi_c] * has[None, :]          # (around, M)
    r = rb[None, :] + sign * relief * relief_pts

    theta = 2 * np.pi * np.arange(around) / around
    X = r * np.cos(theta)[:, None]
    Y = r * np.sin(theta)[:, None]
    Z = np.broadcast_to(z[None, :], (around, M))
    V = np.stack([X, Y, Z], axis=-1).reshape(around * M, 3)

    k = np.arange(around)[:, None]
    p = np.arange(M)[None, :]
    k1 = (k + 1) % around
    p1 = (p + 1) % M
    A = np.broadcast_to(k * M + p, (around, M)).ravel()
    B = np.broadcast_to(k * M + p1, (around, M)).ravel()
    C = np.broadcast_to(k1 * M + p1, (around, M)).ravel()
    D = np.broadcast_to(k1 * M + p, (around, M)).ravel()

    idx = np.concatenate([np.stack([A, B, C], 1), np.stack([A, C, D], 1)])
    tris = V[idx]

    # Make sure normals point outward (positive signed volume).
    vol = np.sum(np.einsum("ij,ij->i", tris[:, 0], np.cross(tris[:, 1], tris[:, 2]))) / 6.0
    if vol < 0:
        tris = tris[:, [0, 2, 1]]
    return tris


def write_binary_stl(path, tris, name="svg_roller"):
    normals = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    lengths = np.linalg.norm(normals, axis=1, keepdims=True)
    lengths[lengths == 0] = 1.0
    normals = normals / lengths

    header = name.encode("ascii", "replace")[:80].ljust(80, b" ")
    data = np.zeros(len(tris), dtype=[("n", "<f4", (3,)), ("v", "<f4", (3, 3)), ("a", "<u2")])
    data["n"] = normals
    data["v"] = tris
    with open(path, "wb") as f:
        f.write(header)
        f.write(struct.pack("<I", len(tris)))
        f.write(data.tobytes())


def main():
    ap = argparse.ArgumentParser(description="Wrap an SVG or PNG onto a texture roller and save an STL.")
    ap.add_argument("design", help="path to the design: an SVG (filled shapes) or a PNG")
    ap.add_argument("-o", "--out", help="output STL path (default: <design name>_roller.stl)")
    ap.add_argument("--diameter", type=float, default=40.0, help="outer diameter in mm (default 40)")
    ap.add_argument("--size", choices=list(SIZES), default="large",
                    help="test = 1 inch long, small = 2 inches long, large = 150 mm (default large)")
    ap.add_argument("--fit", choices=["stretch", "crop"], default="stretch",
                    help="stretch: squeeze the whole design onto the roller (default); "
                         "crop: keep the design at full scale and show one part of it")
    ap.add_argument("--part", choices=["bottom", "middle", "top"], default="bottom",
                    help="which part of the design to show when cropping (default bottom)")
    ap.add_argument("--length", type=float, default=None,
                    help="overall length in mm, overrides --size")
    ap.add_argument("--edge", type=float, default=2.0,
                    help="rounding on each end, mm (default 2; limited to fit the wall)")
    ap.add_argument("--core-wall", type=float, default=3.0, help="wall thickness of the hollow core, mm (default 3)")
    ap.add_argument("--relief", type=float, default=1.0, help="how far the design rises or cuts, mm (default 1.0)")
    ap.add_argument("--mode", choices=["raised", "cut"], default="raised",
                    help="raised: design sticks out of a flat roller; cut: design is carved into it (default raised)")
    ap.add_argument("--margin", type=float, default=0.0,
                    help="gap between design and the ends of the roller, mm (default 0 = fill)")
    ap.add_argument("--around", type=int, default=720, help="resolution around the roller (default 720)")
    ap.add_argument("--per-mm", type=float, default=3.0, help="resolution along the roller, samples per mm (default 3)")
    ap.add_argument("--mirror", action="store_true", help="flip the design left to right")
    args = ap.parse_args()

    R = args.diameter / 2
    Rc = R - args.relief
    Ri = Rc - args.core_wall
    L = args.length if args.length is not None else SIZES[args.size]
    edge = args.edge
    circ = 2 * math.pi * Rc

    if args.relief <= 0:
        sys.exit("--relief must be greater than 0.")
    if edge < 0:
        sys.exit("--edge must be 0 or more.")
    if args.core_wall <= 0 or Ri < 0.5:
        sys.exit("--core-wall must be > 0 and leave at least 0.5 mm of bore.")
    if L <= 2 * edge:
        sys.exit("--length must be larger than twice --edge.")

    z_samples = max(2, int(round(L * args.per_mm)))
    print(f"Roller: {args.diameter} mm dia, {L} mm long, relief {args.relief} mm ({args.mode}), "
          f"core wall {args.core_wall} mm")
    # Stretch: the whole design is squeezed onto the roller.
    # Crop: the design stays at full scale (the large page) and only a window of it shows.
    if args.fit == "crop":
        page_len = SIZES["large"]
        t0 = {"top": 0.0, "middle": (page_len - L) / 2, "bottom": page_len - L}[args.part]
    else:
        page_len = L
        t0 = 0.0
    print(f"Design area: {circ:.1f} mm around x {L:.1f} mm long "
          f"({args.fit}{', ' + args.part if args.fit == 'crop' else ''})")

    if os.path.splitext(args.design)[1].lower() == ".png":
        print("Using PNG design: dark areas = raised, light areas = flat")
        cov = coverage_from_png(args.design, circ, page_len, L, t0, args.around, z_samples,
                                args.margin, args.mirror)
    else:
        subs = polygons_from_svg(args.design)
        print(f"Found {len(subs)} filled subpaths in the SVG")
        cov = rasterize_design(subs, circ, page_len, L, t0, args.around, z_samples,
                               args.margin, args.mirror)

    tris = build_triangles(cov, R, Rc, Ri, L, edge, args.relief,
                           args.around, z_samples, args.mode)

    if args.out:
        out = args.out
    else:
        # Include every option in the name so different versions never overwrite each other.
        fit = f"_crop-{args.part}" if args.fit == "crop" else ""
        out = f"{os.path.splitext(args.design)[0]}_{args.size}_{args.mode}{fit}_roller.stl"
    write_binary_stl(out, tris, name=os.path.basename(out))
    size_mb = os.path.getsize(out) / 1e6
    print(f"Wrote {out}: {len(tris)} triangles, {size_mb:.1f} MB")


if __name__ == "__main__":
    main()
