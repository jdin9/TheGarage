"""Plate press builder: turns a design into a press plate STL.

This is a Python version of the OpenSCAD PlatePress file. The plate is built as a
height map on a fine grid, then converted to a closed mesh:

* The design's outline is the pad. Its holes are extruded upward as a stamp.
* A border ring surrounds the pad, separated by a small clearance gap.
* The logo ("4" and "POTTERY") and the website label are cut into the top.
"""

import math
import os

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy import ndimage

from roller import svg_to_roller as core

# Outer footprint and border width in mm for each plate size.
SIZES = {"XL": (300.0, 30.0), "L": (240.0, 25.0), "M": (200.0, 20.0), "S": (160.0, 15.0)}
REFERENCE_OUTER = SIZES["S"][0]          # the logo is always sized to the S plate
BOLD_FONTS = ("LiberationSans-Bold.ttf", "Arial Bold.ttf", "DejaVuSans-Bold.ttf", "Arial.ttf")
UNIT = 0.001                             # heights are stored as whole thousandths of a mm
RESAMPLE_BILINEAR = getattr(Image, "Resampling", Image).BILINEAR


class PlateError(ValueError):
    """Raised when the design or options can't make a plate."""


# ---- helpers -----------------------------------------------------------------

def _font(px):
    size = max(1, int(round(px)))
    for name in BOLD_FONTS:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _dilate(mask, r):
    """Grow a mask outward by r pixels, with rounded corners."""
    if r <= 0:
        return mask.copy()
    return ndimage.distance_transform_edt(~mask) <= r


def _erode(mask, r):
    """Shrink a mask inward by r pixels."""
    if r <= 0:
        return mask.copy()
    return ndimage.distance_transform_edt(mask) > r


def _round_convex_corners(mask, r):
    """Round the outer corners of a mask with radius r (an opening)."""
    return _dilate(_erode(mask, r), r)


def _text_mask(n, text, center_px, size_px):
    im = Image.new("L", (n, n), 0)
    ImageDraw.Draw(im).text(center_px, text, font=_font(size_px), fill=255, anchor="mm")
    return np.asarray(im) > 127


def _design_masks(path, half_mm, target_mm, res, n):
    """Return (silhouette, fill) for the design, in image coordinates (row 0 at the top).

    silhouette: the outline with holes filled in.
    fill: the design's own filled areas, so silhouette minus fill is the set of holes.
    """
    ext = os.path.splitext(path)[1].lower()

    if ext == ".png":
        img = Image.open(path)
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            img = img.convert("RGBA")
            white = Image.new("RGBA", img.size, (255, 255, 255, 255))
            img = Image.alpha_composite(white, img)
        dark = np.asarray(img.convert("L")) < 128
        ys, xs = np.nonzero(dark)
        if xs.size == 0:
            raise PlateError("The design has no dark areas.")
        crop = dark[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
        h_px, w_px = crop.shape
        scale = min(target_mm / w_px, target_mm / h_px)     # mm per image pixel
        new_w = max(1, int(round(w_px * scale / res)))
        new_h = max(1, int(round(h_px * scale / res)))
        small = Image.fromarray((crop * 255).astype(np.uint8), "L")
        small = small.resize((new_w, new_h), RESAMPLE_BILINEAR)
        small = np.asarray(small) > 127
        fill = np.zeros((n, n), dtype=bool)
        x0 = (n - new_w) // 2
        y0 = (n - new_h) // 2
        fill[y0:y0 + new_h, x0:x0 + new_w] = small
        return ndimage.binary_fill_holes(fill), fill

    subs = core.polygons_from_svg(path)
    all_pts = np.vstack(subs)
    xmin, ymin = all_pts.min(axis=0)
    xmax, ymax = all_pts.max(axis=0)
    w = max(xmax - xmin, 1e-9)
    h = max(ymax - ymin, 1e-9)
    scale = min(target_mm / w, target_mm / h)              # mm per SVG unit
    cx = (xmin + xmax) / 2
    cy = (ymin + ymax) / 2

    union = np.zeros((n, n), dtype=bool)
    evenodd = np.zeros((n, n), dtype=bool)
    for pts in subs:
        px = (half_mm + (pts[:, 0] - cx) * scale) / res
        py = (half_mm + (pts[:, 1] - cy) * scale) / res
        im = Image.new("L", (n, n), 0)
        ImageDraw.Draw(im).polygon(list(zip(px.tolist(), py.tolist())), fill=255)
        m = np.asarray(im) > 0
        union |= m
        evenodd ^= m                                       # even-odd so holes work
    return union, evenodd


# ---- mesh from a height map ----------------------------------------------------

def _runs(row):
    d = np.diff(np.concatenate(([0], row.astype(np.int8), [0])))
    starts = np.nonzero(d == 1)[0]
    ends = np.nonzero(d == -1)[0]
    return list(zip(starts.tolist(), ends.tolist()))


def _greedy_rects(mask):
    """Split a boolean mask into rectangles (r0, r1, c0, c1), merging rows where possible."""
    rows = mask.shape[0]
    rects = []
    active = {}                                            # (c0, c1) -> first row
    for r in range(rows):
        new_active = {}
        for run in _runs(mask[r]):
            new_active[run] = active.pop(run, r)
        for (c0, c1), r0 in active.items():
            rects.append((r0, r, c0, c1))
        active = new_active
    for (c0, c1), r0 in active.items():
        rects.append((r0, rows, c0, c1))
    return rects


def _quads_to_tris(p0, p1, p2, p3, hint):
    """Two triangles per quad, wound so the normal points along hint (M, 3)."""
    n = np.cross(p1 - p0, p2 - p0)
    flip = np.einsum("ij,ij->i", n, hint) < 0
    q1 = np.stack([p0, p1, p2], axis=1)
    q2 = np.stack([p0, p2, p3], axis=1)
    f = flip[:, None, None]
    q1 = np.where(f, q1[:, [0, 2, 1]], q1)
    q2 = np.where(f, q2[:, [0, 2, 1]], q2)
    return np.concatenate([q1, q2])


def _rects_to_tris(rects, z_units, res, facing_up):
    """rects: (K, 4) array of r0, r1, c0, c1. z_units: (K,) heights in UNIT steps."""
    if len(rects) == 0:
        return np.empty((0, 3, 3))
    r0, r1, c0, c1 = (rects[:, i].astype(float) for i in range(4))
    z = z_units.astype(float) * UNIT
    x0, x1 = c0 * res, c1 * res
    y0, y1 = r0 * res, r1 * res
    p0 = np.stack([x0, y0, z], axis=1)
    p1 = np.stack([x1, y0, z], axis=1)
    p2 = np.stack([x1, y1, z], axis=1)
    p3 = np.stack([x0, y1, z], axis=1)
    hint = np.tile([0.0, 0.0, 1.0 if facing_up else -1.0], (len(rects), 1))
    return _quads_to_tris(p0, p1, p2, p3, hint)


def _remove_pinches(Hq):
    """Level out the corners where the surface is not a simple step: a checkerboard (two
    diagonal cells high, the other two low) or three different heights meeting at one corner.
    Those corners would give an edge shared by more than two faces, so the mesh would not be a
    valid closed surface. Each affected 2x2 block is raised to its highest level, which moves
    the surface by at most one pixel."""
    H = np.asarray(Hq).copy()
    for _ in range(50):
        a, b = H[:-1, :-1], H[:-1, 1:]
        c, d = H[1:, :-1], H[1:, 1:]
        checker = (a == d) & (b == c) & (a != b)
        stacked = np.stack([a, b, c, d])
        many = (stacked.max(axis=0) > stacked.min(axis=0)) & (
            np.sum(np.sort(stacked, axis=0)[1:] != np.sort(stacked, axis=0)[:-1], axis=0) >= 2)
        bad = checker | many
        if not bad.any():
            break
        top = stacked.max(axis=0)
        for dr, dc in ((0, 0), (0, 1), (1, 0), (1, 1)):
            view = H[dr:dr + bad.shape[0], dc:dc + bad.shape[1]]
            view[bad] = top[bad]
    return H


def heightmap_to_triangles(Hq, res):
    """Convert a height map (integers in UNIT steps, rows = y, cols = x) into a closed mesh.

    Faces are merged into rectangles to keep the file small. Where a rectangle's edge meets
    a corner of a neighbouring face, the edge is split at that corner, and each rectangle is
    fan-triangulated from its own corners. That way every edge is shared by exactly two
    triangles, so the mesh has no gaps (T-junctions) for the slicer to repair.

    Returns an (F, 3, 3) array of triangle corners in mm."""
    Hq = _remove_pinches(np.asarray(Hq))
    quads = []   # each: ((x, y, z) x 4 in integer grid units, facing_sign_vector (3,))

    # Top faces: one set of rectangles per height level.
    for level in np.unique(Hq):
        if level <= 0:
            continue
        for r0, r1, c0, c1 in _greedy_rects(Hq == level):
            quads.append((((c0, r0, level), (c1, r0, level), (c1, r1, level), (c0, r1, level)),
                          (0, 0, 1)))

    # Bottom face: everything that is above the zero plane.
    for r0, r1, c0, c1 in _greedy_rects(Hq > 0):
        quads.append((((c0, r0, 0), (c1, r0, 0), (c1, r1, 0), (c0, r1, 0)), (0, 0, -1)))

    # Side walls: wherever a cell is higher than its neighbour.
    P = np.pad(Hq, 1, constant_values=0)
    C = P[1:-1, 1:-1]
    neighbours = [
        (P[1:-1, 2:], (1, 0)),     # +x
        (P[1:-1, :-2], (-1, 0)),   # -x
        (P[2:, 1:-1], (0, 1)),     # +y
        (P[:-2, 1:-1], (0, -1)),   # -y
    ]
    for B, (dx, dy) in neighbours:
        rr, cc = np.nonzero(C > B)
        za = C[rr, cc]
        zb = B[rr, cc]
        for r, c, a, b in zip(rr.tolist(), cc.tolist(), za.tolist(), zb.tolist()):
            if dx != 0:
                x = c + 1 if dx > 0 else c
                q = ((x, r, b), (x, r + 1, b), (x, r + 1, a), (x, r, a))
            else:
                y = r + 1 if dy > 0 else r
                q = ((c, y, b), (c + 1, y, b), (c + 1, y, a), (c, y, a))
            quads.append((q, (dx, dy, 0)))

    if not quads:
        return np.empty((0, 3, 3))

    # Every corner, and for each straight line (the edges all lie on lines), the sorted
    # positions of the corners that sit on it.
    lines = {}
    for q, _ in quads:
        for x, y, z in q:
            for key, pos in ((("x", y, z), x), (("y", x, z), y), (("z", x, y), z)):
                lines.setdefault(key, set()).add(pos)
    lines = {k: sorted(v) for k, v in lines.items()}

    def edge_points(p, q):
        """Corners strictly between p and q on their shared line, in order from p to q."""
        if p[1] == q[1] and p[2] == q[2]:
            key, a, b = ("x", p[1], p[2]), p[0], q[0]
        elif p[0] == q[0] and p[2] == q[2]:
            key, a, b = ("y", p[0], p[2]), p[1], q[1]
        else:
            key, a, b = ("z", p[0], p[1]), p[2], q[2]
        positions = lines[key]
        lo, hi = min(a, b), max(a, b)
        between = [v for v in positions if lo < v < hi]
        if a > b:
            between.reverse()
        out = []
        for v in between:
            if key[0] == "x":
                out.append((v, key[1], key[2]))
            elif key[0] == "y":
                out.append((key[1], v, key[2]))
            else:
                out.append((key[1], key[2], v))
        return out

    tris = []
    for q, hint in quads:
        boundary = []
        for i in range(4):
            p, nxt = q[i], q[(i + 1) % 4]
            boundary.append(p)
            boundary.extend(edge_points(p, nxt))
        pts = np.array(boundary, dtype=float) * np.array([res, res, UNIT])
        hint = np.array(hint, dtype=float)
        if len(pts) < 3:
            continue
        # Fan from the centre of the face. The centre is strictly inside the rectangle, so no
        # triangle is degenerate, and each boundary edge belongs to exactly one triangle.
        centre = np.mean(np.array(q, dtype=float) * np.array([res, res, UNIT]), axis=0)
        m = len(pts)
        T = np.empty((m, 3, 3))
        T[:, 0] = centre
        T[:, 1] = pts
        T[:, 2] = np.roll(pts, -1, axis=0)
        n = np.cross(T[0, 1] - T[0, 0], T[0, 2] - T[0, 0])
        if np.dot(n, hint) < 0:
            T = T[:, [0, 2, 1]]
        tris.append(T)

    return np.concatenate(tris) if tris else np.empty((0, 3, 3))


# ---- logo and website placement ----------------------------------------------

MIN_STAMP_AREA_MM2 = 1.0   # holes smaller than this are ignored when deciding there is a design
GAP_MM = 0.5               # space kept around the logo block
SCALES = (1.0, 0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.25, 0.2)   # sizes tried, largest first
MAX_BORDER_LABEL_MM = 20.0  # website text never gets taller than 2 cm
BORDER_TEXT_FRACTION = 0.8  # website text starts at this fraction of the border width


def _text_size(text, px):
    left, top, right, bottom = _font(px).getbbox(text, anchor="mm")
    return right - left, bottom - top


def _find_fit(free, bh, bw, score):
    """Top-left (row, col) of a bh x bw window that is entirely free, preferring the
    window whose centre is farthest from the shape (score). None if nothing fits."""
    n = free.shape[0]
    if bh > n or bw > n:
        return None
    S = np.zeros((n + 1, n + 1), dtype=np.int64)
    S[1:, 1:] = np.cumsum(np.cumsum(free, axis=0, dtype=np.int64), axis=1)
    sums = S[bh:, bw:] - S[:n + 1 - bh, bw:] - S[bh:, :n + 1 - bw] + S[:n + 1 - bh, :n + 1 - bw]
    ok = sums == bh * bw
    if not ok.any():
        return None
    ys, xs = np.nonzero(ok)
    values = score[ys + bh // 2, xs + bw // 2]
    k = int(np.argmax(values))
    return int(ys[k]), int(xs[k])


ANCHOR_STEP_DEG = 3        # how finely the website's position around the plate is searched


def _midline(sil, outer_mask):
    """Radius of the middle of the border ring, measured from the shape's centre along
    rays at each angle. Returns (cx, cy, thetas, r_mid) with thetas from -pi to pi."""
    ys, xs = np.nonzero(sil)
    cx, cy = xs.mean(), ys.mean()
    n = sil.shape[0]
    thetas = np.linspace(-np.pi, np.pi, 1440, endpoint=False)
    rs = np.arange(0, n * 1.5, 0.5)
    X = cx + np.outer(np.cos(thetas), rs)
    Y = cy + np.outer(np.sin(thetas), rs)
    sil_s = ndimage.map_coordinates(sil.astype(np.float32), [Y, X], order=0, cval=0)
    out_s = ndimage.map_coordinates(outer_mask.astype(np.float32), [Y, X], order=0, cval=0)
    idx = np.arange(rs.size)[None, :]
    last_in = np.where(sil_s > 0.5, idx, -1).max(axis=1)
    last_out = np.where(out_s > 0.5, idx, -1).max(axis=1)
    r_in = rs[np.clip(last_in, 0, None)]
    r_out = rs[np.clip(last_out, 0, None)]
    return cx, cy, thetas, (r_in + r_out) / 2


def _arc_length(thetas, r_mid):
    """Distance along the midline, starting at thetas[0]. Returns (L, total_length)."""
    x = r_mid * np.cos(thetas)
    y = r_mid * np.sin(thetas)
    seg = np.hypot(np.diff(np.r_[x, x[0]]), np.diff(np.r_[y, y[0]]))
    L = np.r_[0.0, np.cumsum(seg)[:-1]]
    return L, float(seg.sum())


def _to_xy(s, dv, sgn, L0, Ltot, L, thetas, r_mid, cx, cy):
    """Map label coordinates to the image. s runs along the ring from the anchor, dv runs
    across it (positive is toward the text's top)."""
    Lt = np.mod(L0 - sgn * s, Ltot)
    L_ext = np.concatenate([L, L + Ltot])
    th_ext = np.concatenate([thetas, thetas + 2 * np.pi])
    th = np.interp(Lt, L_ext, th_ext)
    rm = np.interp(th, thetas, r_mid, period=2 * np.pi)
    rho = rm - sgn * dv
    return cx + rho * np.cos(th), cy + rho * np.sin(th)


def _inner_edge(sil):
    """Distance from the shape's centre to its outline along rays at each angle.
    Returns (cx, cy, thetas, r_in) with thetas from -pi to pi."""
    ys, xs = np.nonzero(sil)
    cx, cy = xs.mean(), ys.mean()
    n = sil.shape[0]
    thetas = np.linspace(-np.pi, np.pi, 1440, endpoint=False)
    rs = np.arange(0, n * 1.5, 0.5)
    X = cx + np.outer(np.cos(thetas), rs)
    Y = cy + np.outer(np.sin(thetas), rs)
    sil_s = ndimage.map_coordinates(sil.astype(np.float32), [Y, X], order=0, cval=0)
    idx = np.arange(rs.size)[None, :]
    last_in = np.where(sil_s > 0.5, idx, -1).max(axis=1)
    return cx, cy, thetas, rs[np.clip(last_in, 0, None)]


def _aligned_label_in_border(free, sil, outer_mask, res, text, start_px, clearance):
    """Place the website in the border ring, parallel to the inner outline.

    At each spot on the inner outline, the text's baseline is rotated to match the
    outline's direction there. The letters themselves stay straight (rigid rotation,
    no warping). The text starts at full size and shrinks until a spot fits fully
    inside the ring. Among the spots that fit, the one with the most clearance from
    the shape is used.
    """
    n = sil.shape[0]
    cx, cy, thetas, r_in = _inner_edge(sil)
    dist_shape = ndimage.distance_transform_edt(~sil)
    gap_px = (clearance + GAP_MM) / res
    dth = np.radians(0.5)

    def edge_point(theta):
        r = float(np.interp(theta, thetas, r_in, period=2 * np.pi))
        return np.array([cx + r * np.cos(theta), cy + r * np.sin(theta)])

    for scale in SCALES:
        font = _font(start_px * scale)
        left, top, right, bottom = font.getbbox(text)
        margin = max(1, int(round(GAP_MM / res)))
        W = int(right - left) + 2 * margin
        H = int(bottom - top) + 2 * margin
        im = Image.new("L", (W, H), 0)
        ImageDraw.Draw(im).text((margin - left, margin - top), text, font=font, fill=255)
        rows, cols = np.nonzero(np.asarray(im) > 127)
        # Ink coordinates: u along the text (reading direction), v up from the baseline.
        u_ink = cols + 0.5 - W / 2
        v_ink = H - (rows + 0.5)
        # Sample points covering the box, for the fit test.
        su, sv = np.meshgrid(np.linspace(-W / 2, W / 2, W), np.linspace(0, H, H))
        su, sv = su.ravel(), sv.ravel()

        best = None
        for theta in np.arange(-np.pi, np.pi, np.radians(ANCHOR_STEP_DEG)):
            tangent = edge_point(theta + dth) - edge_point(theta - dth)
            tangent = tangent / (np.linalg.norm(tangent) + 1e-12)
            normal = np.array([tangent[1], -tangent[0]])
            if normal @ np.array([np.cos(theta), np.sin(theta)]) < 0:
                normal = -normal               # outward, away from the shape
            across = np.array([-normal[1], normal[0]])   # reading direction
            if normal[1] > 0.3:
                continue                       # text would be upside down
            base = edge_point(theta) + gap_px * normal

            px = base[0] + su * across[0] + sv * normal[0]
            py = base[1] + su * across[1] + sv * normal[1]
            xi, yi = np.rint(px).astype(int), np.rint(py).astype(int)
            if xi.min() < 0 or yi.min() < 0 or xi.max() >= n or yi.max() >= n:
                continue
            if not free[yi, xi].all():
                continue
            score = float(dist_shape[yi, xi].min())
            if best is None or score > best[0]:
                best = (score, base, across, normal)

        if best is not None:
            _, base, across, normal = best
            xs_ = base[0] + u_ink * across[0] + v_ink * normal[0]
            ys_ = base[1] + u_ink * across[1] + v_ink * normal[1]
            xi = np.clip(np.rint(xs_).astype(int), 0, n - 1)
            yi = np.clip(np.rint(ys_).astype(int), 0, n - 1)
            mask = np.zeros((n, n), dtype=bool)
            mask[yi, xi] = True
            mask = ndimage.binary_closing(mask, iterations=1)
            return mask & free

    raise PlateError("There isn't room in the border for the website. "
                     "Try a bigger plate size, a wider border, or a shorter website name.")


# ---- the plate ---------------------------------------------------------------

def build_plate_stl(design_path, out_path, *, plate_size="S", border_width=None, clearance=0.25,
                    floor_thickness=3.0, corner_radius=5.0, stamp_height=1.0,
                    logo_on=True, logo_scale=0.2, logo_number_depth=0.4,
                    logo_word_depth=0.6, logo_x=0.0, logo_y=0.0, logo_preview=False,
                    text_on=True, text_string="4pottery.ca", text_depth=0.5,
                    label_y_ratio=-0.65, label_size_ratio=0.1, label_x=0.0,
                    resolution=0.1, mirror=False, stamp_invert=False):
    """Write the plate STL to out_path and return a dict describing it."""
    if plate_size not in SIZES:
        raise PlateError("Plate size must be XL, L, M or S.")
    if clearance < 0 or floor_thickness <= 0 or corner_radius < 0 or stamp_height < 0:
        raise PlateError("Clearance and corner radius can't be negative, and the floor must be above 0.")
    if not 0.05 <= resolution <= 0.5:
        raise PlateError("Resolution must be between 0.05 and 0.5 mm.")
    if logo_scale <= 0:
        raise PlateError("Logo size must be above 0.")

    outer, default_border = SIZES[plate_size]
    border = default_border if border_width is None else float(border_width)
    if border <= 0:
        raise PlateError("Border width must be above 0.")
    n = int(round(outer / resolution))
    res = outer / n                                        # exact mm per pixel
    half = outer / 2
    target = outer - 2 * (clearance + border)
    if target <= 0:
        raise PlateError("The border is too wide for this plate size.")

    sil, fill = _design_masks(design_path, half, target, res, n)
    if not sil.any():
        raise PlateError("Could not find a shape in the design.")
    holes = sil & ~fill

    # Outer edge of the border, with rounded corners, and the inner edge of the ring.
    outer_mask = _round_convex_corners(_dilate(sil, (clearance + border) / res),
                                       corner_radius / res)
    border_mask = outer_mask & ~_dilate(sil, clearance / res)

    H = np.zeros((n, n), dtype=np.float32)
    H[sil | border_mask] = floor_thickness
    # Normal: the holes are raised. Inverse: the solid parts of the design are raised and the
    # holes stay at the floor height.
    raised = fill if stamp_invert else holes
    H[raised] = floor_thickness + stamp_height

    # Logo and label. Positions are in image pixels; image rows run top to bottom.
    # With a design (stamp holes), the logo and website go in the border. Without one,
    # they go in the centre of the base.
    show_label = text_on and bool(text_string)
    # A flat plate (no raised stamp) puts the logo back on the base, as with no design.
    has_design = float(holes.sum()) * res * res >= MIN_STAMP_AREA_MM2 and stamp_height > 0
    logo_depth = np.zeros((n, n), dtype=np.float32)
    label_depth = np.zeros((n, n), dtype=np.float32)
    placement = "center"
    border_label = None

    if logo_on or show_label:
        if has_design:
            # A design (stamp holes) means no logo. The website goes in the border.
            free = outer_mask & ~_dilate(sil, clearance / res)     # the border ring
            start_mm = min(MAX_BORDER_LABEL_MM, border * BORDER_TEXT_FRACTION)
            border_label = (_aligned_label_in_border(free, sil, outer_mask, res,
                                                  text_string, start_mm / res, clearance)
                            if show_label else None)
            label_px, centre_label = None, None
            num_px = None
            centre_num = None
            placement = "border"
        else:
            ys, xs = np.nonzero(sil)
            cx_px, cy_px = xs.mean(), ys.mean()            # balance point of the shape
            num_px = logo_scale * REFERENCE_OUTER / res
            label_px = num_px * label_size_ratio
            centre_num = (cx_px + logo_x / res, cy_px - logo_y / res)
            label_y_mm = logo_scale * REFERENCE_OUTER * label_y_ratio
            centre_label = (centre_num[0] + label_x / res,
                            centre_num[1] - label_y_mm / res)  # negative ratio = below

        if logo_on and not has_design:
            num = _text_mask(n, "4", centre_num, num_px)
            word = _text_mask(n, "POTTERY", centre_num, num_px * 0.2)
            logo_depth[num] = logo_number_depth
            logo_depth = np.maximum(logo_depth, np.where(word, logo_word_depth, 0.0))
        if show_label:
            label = (border_label if placement == "border"
                     else _text_mask(n, text_string, centre_label, label_px))
            label_depth[label] = text_depth

    if logo_on and logo_preview:
        H = H + logo_depth                                 # show the logo raised, to check it
        cut = label_depth
    else:
        cut = np.maximum(logo_depth, label_depth)

    H = np.where((cut > 0) & (H > 0), H - cut, H).astype(np.float32)

    # Image rows run top to bottom; the mesh needs y to run up.
    H_up = H[::-1]
    if mirror:
        H_up = H_up[:, ::-1]
    Hq = np.rint(H_up / UNIT).astype(np.int32)

    tris = heightmap_to_triangles(Hq, res)
    if len(tris) == 0:
        raise PlateError("The plate came out empty.")
    core.write_binary_stl(out_path, tris, name=os.path.basename(out_path))

    return {
        "triangles": int(len(tris)),
        "plate_size": plate_size,
        "outer_mm": outer,
        "resolution_mm": round(res, 4),
        "stamp_area_mm2": round(float(holes.sum()) * res * res, 1),
        "logo": bool(logo_on and not has_design),
        "label": bool(text_on and text_string),
        "label_cut": bool(label_depth.any()),
        "placement": placement,
        "border_mm": border,
    }


def output_name(design_name, *, plate_size, stamp_invert=False, flat=False):
    base = os.path.splitext(os.path.basename(design_name))[0]
    extra = "_flat" if flat else ("_inverse" if stamp_invert else "")
    return f"{base}_plate_{plate_size}{extra}.stl"
