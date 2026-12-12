"""Interlocking letter and number stamps: a Python port of the OpenSCAD reference
(pottery_stamps_multifont.scad).

Each block has a stamp face at the bottom (the letter, raised R mm on a rounded dome), a square
tab on its right and top sides, and a matching pocket on its left and bottom sides. The top face
has the letter engraved, and both side walls have a shallow "4" logo. Blocks are built as smooth
distance fields and extracted with marching cubes, like the cookie cutter and stamp, so the
surfaces are smooth and every block is a closed body.

Print plate: each block is turned so its top face lies on the build plate and the letter faces
up. Assembled: the blocks are laid in a row, the way they are used.
"""
import math

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage
from skimage import measure

from roller import svg_to_roller as core
from stamps.fonts import FontError

SDF_SMOOTH_MM = 0.12        # smoothing of the letter and logo edges
DZ = 0.25                   # z step of the grid (the walls are plain, so a coarse z is enough)
QUALITY_MM = {"quick": 0.2, "standard": 0.1}   # x and y grid step (mm), for letters up to 10 mm
DETAIL_FROM_MM = 10.0       # bigger letters get a proportionally bigger step (same detail per letter)


def grid_step(quality, size):
    """The x and y grid step. Above 10 mm it grows with the letter, so a 30 mm alphabet keeps the
    detail of a 10 mm one instead of making a multi-gigabyte file. Flat faces, the tab and its
    clearance stay exact at any step (marching cubes on an exact distance field)."""
    return QUALITY_MM[quality] * max(1.0, size / DETAIL_FROM_MM)


class _StlWriter:
    """Writes a binary STL a piece at a time, so only one block is held in memory."""

    def __init__(self, path, name):
        self.f = open(path, "wb")
        self.f.write(name.encode("ascii", "replace")[:80].ljust(80, b" "))
        self.f.write(b"\0\0\0\0")  # triangle count, filled in at the end
        self.count = 0

    def add(self, tris):
        tris = np.asarray(tris, dtype=np.float32)
        n = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
        length = np.linalg.norm(n, axis=1, keepdims=True)
        length[length == 0] = 1.0
        data = np.zeros(len(tris), dtype=[("n", "<f4", (3,)), ("v", "<f4", (3, 3)), ("a", "<u2")])
        data["n"] = n / length
        data["v"] = tris
        self.f.write(data.tobytes())
        self.count += len(tris)

    def close(self):
        self.f.seek(80)
        self.f.write(np.uint32(self.count).tobytes())
        self.f.close()
R = 4.0                     # letter relief beyond the dome apex (mm)
OVL = 0.5                   # how far a tab overlaps into its block (mm)
ENGRAVE = 0.4               # depth of the top label (mm)
LOGO_DEPTH = 0.5            # depth of the side logo (mm)
LOGO_CHAR = "4"
MAX_BLOCKS = 80
CHARSETS = {
    "Uppercase": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "Lowercase": "abcdefghijklmnopqrstuvwxyz",
    "Numbers": "0123456789",
    "Letters and numbers": "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
    "Symbols": ".,?!/–:;$",
}


class StampError(ValueError):
    """Raised when the stamp options or text can't make blocks."""


class Dims:
    """The block dimensions, from the letter size (the same formulas as the reference file)."""

    def __init__(self, font, size, letter_gap, gap, end_gap, chamfer, tab_slope):
        cap = size
        f = cap / 19.0
        s = cap / 12.0
        self.cap, self.s = cap, s
        self.mid = font.mid
        self.cs = max(1.0, s)
        self.TW = 5.0 * f
        self.TL = 5.7 * f
        self.DOME = 5.0 * s
        self.Z_TOP = max(20.0, 34.0 * f)
        top_solid = max(2.0, 4.0 * f)
        self.MARGIN = max(0.8, 1.0 * s) + letter_gap / 2.0
        self.PD = self.TL + end_gap
        self.MIN_W = max(self.PD + OVL + 2.0, 0.5 * cap)
        self.TOP_CAP = 0.7 * cap
        self.D = font.span * cap + 2.0 * max(0.5, 0.6 * s)
        self.Z_P0 = R + self.DOME + 0.5 * self.cs
        self.Z_P1 = self.Z_TOP - top_solid
        self.Z_T0 = self.Z_P0 + end_gap
        self.Z_T1 = self.Z_P1 - end_gap
        self.gap = gap
        self.end_gap = end_gap
        self.chamfer = chamfer
        self.slope = math.radians(tab_slope)


def block_width(dims, g):
    bb = g["bb"]
    return max(dims.MIN_W, g["k"] * (bb[1] - bb[0]) * dims.cap + 2 * dims.MARGIN)


def _raster(paths, ox, oy, hx, hy, na, nb):
    """Mask of polygons given in mm on a grid: pixel (i, j) is at (ox + i*hx, oy + j*hy).
    Paths are filled even-odd, so holes are paths inside other paths."""
    mask = np.zeros((na, nb), dtype=bool)
    for pts in paths:
        im = Image.new("1", (na, nb), 0)
        col = (pts[:, 0] - ox) / hx
        row = (pts[:, 1] - oy) / hy
        ImageDraw.Draw(im).polygon(list(zip(col.tolist(), row.tolist())), fill=1)
        mask ^= np.asarray(im, dtype=bool).T
    return mask


def _sdf(mask, hx, hy):
    """Smooth signed distance in mm, negative inside (the solid convention)."""
    if not mask.any():
        raise StampError("A letter came out empty. Try a different font.")
    outside = ndimage.distance_transform_edt(~mask, sampling=(hx, hy))
    inside = ndimage.distance_transform_edt(mask, sampling=(hx, hy))
    d = outside - inside
    sig = (SDF_SMOOTH_MM / hx, SDF_SMOOTH_MM / hy)
    return ndimage.gaussian_filter(d, sigma=sig).astype(np.float32)


def _convex(poly, u, v):
    """Signed distance to a convex polygon (positive outside), points in order."""
    P = np.asarray(poly, dtype=float)
    area = 0.5 * np.sum(P[:, 0] * np.roll(P[:, 1], -1) - np.roll(P[:, 0], -1) * P[:, 1])
    if area < 0:
        P = P[::-1]
    out = None
    for i in range(len(P)):
        a = P[i]
        b = P[(i + 1) % len(P)]
        d = b - a
        length = math.hypot(d[0], d[1])
        if length < 1e-9:
            continue
        nx, ny = d[1] / length, -d[0] / length          # outward for a counter-clockwise polygon
        val = nx * (u - a[0]) + ny * (v - a[1])
        out = val if out is None else np.maximum(out, val)
    return out


def _stamp_paths(g, dims):
    """The letter on the shared baseline, in mm (the reference's stamp2d)."""
    k = g["k"]
    bb = g["bb"]
    out = []
    for path in g["paths"]:
        p = np.array(path, dtype=float)
        x = dims.cap * k * (p[:, 0] - (bb[0] + bb[1]) / 2)
        y = dims.cap * (k * p[:, 1] - dims.mid)
        out.append(np.stack([x, y], axis=1))
    return out


def _centred_paths(g, scale_mm):
    """A glyph centred on its own outline, scaled to scale_mm tall (the reference's centred2d)."""
    bb = g["bb"]
    h = bb[3] - bb[2]
    mcx = (bb[0] + bb[1]) / 2
    mcy = (bb[2] + bb[3]) / 2
    out = []
    for path in g["paths"]:
        p = np.array(path, dtype=float)
        gx = scale_mm * (p[:, 0] - mcx) / h
        gy = scale_mm * (p[:, 1] - mcy) / h
        out.append(np.stack([gx, gy], axis=1))
    return out


class Grid:
    """The shared 3D grid for every block. Offsets keep the flat faces off the grid lines."""

    def __init__(self, dims, w_max, h):
        self.h = h
        self.dz = DZ
        self.x0 = -w_max / 2 - dims.PD - 1.0 + 0.31 * h
        self.x1 = w_max / 2 + dims.TL + 1.0
        self.y0 = -dims.D / 2 - 1.0 + 0.31 * h
        self.y1 = dims.D / 2 + dims.TL + 1.0
        self.z0 = -1.0 + 0.5 * DZ
        self.z1 = dims.Z_TOP + 1.0
        self.nx = int(math.ceil((self.x1 - self.x0) / h)) + 1
        self.ny = int(math.ceil((self.y1 - self.y0) / h)) + 1
        self.nz = int(math.ceil((self.z1 - self.z0) / DZ)) + 1
        self.X = (self.x0 + h * np.arange(self.nx, dtype=np.float32)).reshape(-1, 1, 1)
        self.Y = (self.y0 + h * np.arange(self.ny, dtype=np.float32)).reshape(1, -1, 1)
        self.Z = (self.z0 + DZ * np.arange(self.nz, dtype=np.float32)).reshape(1, 1, -1)


def _block_field(dims, g, grid, font, opts):
    """The signed distance field of one block (negative inside), on the grid."""
    X, Y, Z = grid.X, grid.Y, grid.Z
    h = grid.h
    W = block_width(dims, g)
    D = dims.D
    DOME, Z_TOP = dims.DOME, dims.Z_TOP

    # Dome: a pillow that narrows from the full block (at its top) to the apex (at R).
    a = min(W, D) / 2.0
    steps = opts["dome_steps"]
    th = np.radians(90.0 * np.arange(steps + 1) / steps)
    zi = R + DOME - DOME * np.sin(th)
    ins = a * (1.0 - np.cos(th))
    wi = np.maximum(0.02, W - 2 * ins)
    di = np.maximum(0.02, D - 2 * ins)
    order = np.argsort(zi)
    zflat = Z.reshape(-1)
    wz = np.interp(zflat, zi[order], wi[order]).astype(np.float32).reshape(1, 1, -1)
    dz_ = np.interp(zflat, zi[order], di[order]).astype(np.float32).reshape(1, 1, -1)
    dome = np.maximum(np.maximum(np.abs(X) - wz / 2, np.abs(Y) - dz_ / 2),
                      np.maximum(R - Z, Z - (R + DOME)))

    # Letter: raised from the stamp face (z = 0) into the dome, clipped to the block outline.
    paths = _stamp_paths(g, dims)
    mask = _raster(paths, grid.x0, grid.y0, h, h, grid.nx, grid.ny)
    letter2d = _sdf(mask, h, h)[:, :, None]
    letter = np.maximum(letter2d,
                        np.maximum(np.maximum(-Z, Z - (R + DOME)),
                                   np.maximum(np.abs(X) - W / 2, np.abs(Y) - D / 2)))

    # Solid top block, from the dome up to the top face.
    cube = np.maximum(np.maximum(np.abs(X) - W / 2, np.abs(Y) - D / 2),
                      np.maximum((R + DOME - 0.01) - Z, Z - Z_TOP))
    F = np.minimum(np.minimum(dome, letter), cube)
    del dome, letter, letter2d, cube

    # Tabs (right and top): union.
    c = dims.chamfer
    tab_poly = [(-OVL, -dims.TW / 2), (dims.TL - c, -dims.TW / 2), (dims.TL, -dims.TW / 2 + c),
                (dims.TL, dims.TW / 2 - c), (dims.TL - c, dims.TW / 2), (-OVL, dims.TW / 2)]
    slope_poly = [(-OVL - 1, dims.Z_T0 - 1), (dims.TL + 1, dims.Z_T0 - 1),
                  (dims.TL + 1, max(dims.Z_T0, dims.Z_T1 - (dims.TL + 1) * math.tan(dims.slope))),
                  (0, dims.Z_T1), (-OVL - 1, dims.Z_T1)]
    for u, v in ((X - W / 2, Y), (Y - D / 2, X)):                    # right tab, top tab
        tab = np.maximum(np.maximum(_convex(tab_poly, u, v), _convex(slope_poly, u, Z)),
                         np.maximum(dims.Z_T0 - Z, Z - dims.Z_T1))
        F = np.minimum(F, tab)

    # Pockets (left and bottom): difference.
    hw = dims.TW / 2 + dims.gap
    PD = dims.PD
    pocket_poly = [(-1, -hw - c), (0, -hw - c), (c, -hw), (PD, -hw),
                   (PD, hw), (c, hw), (0, hw + c), (-1, hw + c)]
    zrange = np.maximum(dims.Z_P0 - Z, Z - dims.Z_P1)
    for u, v in ((X + W / 2, Y), (Y + D / 2, X)):                    # left pocket, bottom pocket
        pocket = np.maximum(_convex(pocket_poly, u, v), zrange)
        F = np.maximum(F, -pocket)
    del zrange

    # Top label: engraved into the top face.
    if opts["top_label"]:
        bb = g["bb"]
        lbw = (bb[1] - bb[0]) / (bb[3] - bb[2])
        lm = 0.8 * dims.cs
        lsz = min(dims.TOP_CAP, (W - 2 * lm) / lbw, D - 2 * lm)
        lab_paths = _centred_paths(g, lsz)
        lab = _raster(lab_paths, grid.x0, grid.y0, h, h, grid.nx, grid.ny)
        lab_sdf = _sdf(lab, h, h)[:, :, None]
        carve = np.minimum(-lab_sdf, Z - (Z_TOP - ENGRAVE))
        F = np.maximum(F, carve)
        del lab, lab_sdf, carve

    # Side logos: a "4" in each side wall, reading upright from outside.
    if opts["side_logo"] and font.glyph(LOGO_CHAR) is not None:
        e4 = font.glyph(LOGO_CHAR)
        bb4 = e4["bb"]
        r4 = (bb4[1] - bb4[0]) / (bb4[3] - bb4[2])
        free = D / 2 - dims.TW / 2 - dims.gap - c - 0.6 * dims.cs
        lh = min(max(3.0, 5.0 * dims.s), 0.9 * free / r4, (dims.Z_P1 - dims.Z_P0) * 0.8)
        loff = (D / 2 + dims.TW / 2 + dims.gap + c) / 2
        lzc = R + DOME + 1.5 * dims.cs + lh / 2
        for side in (1, -1):
            # Logo on the wall plane (Y, Z). The right wall reads from outside as the glyph does;
            # the left wall is mirrored in Y, so it also reads from outside.
            paths = _centred_paths(e4, lh)
            paths = [np.stack([side * (loff + p[:, 0]), lzc + p[:, 1]], axis=1) for p in paths]
            m = _raster(paths, grid.y0, grid.z0, h, DZ, grid.ny, grid.nz)
            logo_sdf = _sdf(m, h, DZ)[None, :, :]
            if side > 0:
                carve = np.minimum(-logo_sdf, X - (W / 2 - LOGO_DEPTH))
            else:
                carve = np.minimum(-logo_sdf, (-W / 2 + LOGO_DEPTH) - X)
            F = np.maximum(F, carve)
            del m, logo_sdf, carve
    return F


def _layout(dims, widths, view, plate_width, spacing):
    """Centre of each block: (x, row) for the plate, or (x, 0) for the assembled row."""
    pitch = dims.D + dims.TL + spacing
    spots = []
    if view == "Assembled":
        x = 0.0
        for w in widths:
            spots.append((x + w / 2, 0.0))
            x += w
        return spots, pitch
    x, row = 0.0, 0
    for w in widths:
        if x > 0 and x + w + dims.TL > plate_width:
            x, row = 0.0, row + 1
        spots.append((x + w / 2, -row * pitch))
        x += w + dims.TL + spacing
    return spots, pitch


def build_stamps_stl(out_path, *, font, letter_set="Custom", custom_text="", letter_gap=0.0,
                     size=7.0, gap=0.08, end_gap=0.25, chamfer=0.0, tab_slope=0,
                     view="Print plate", plate_width=240.0, spacing=4.0,
                     top_label=True, side_logo=True, dome_steps=24, quality="standard"):
    """Write the letter stamp blocks to out_path and return a dict describing them."""
    if quality not in QUALITY_MM:
        raise StampError("Quality must be quick or standard.")
    if not 3.0 <= size <= 30.0:
        raise StampError("Letter height must be between 3 and 30 mm.")
    if not 8 <= dome_steps <= 48:
        raise StampError("Dome steps must be between 8 and 48.")
    if view not in ("Print plate", "Assembled"):
        raise StampError("View must be Print plate or Assembled.")
    if tab_slope not in (0, 30, 45, 60):
        raise StampError("Tab slope must be flat, 30, 45 or 60 degrees.")
    if not 0 <= gap <= 0.3 or not 0 <= end_gap <= 0.6 or not 0 <= chamfer <= 0.6:
        raise StampError("Fit values are out of range.")

    text = CHARSETS.get(letter_set, custom_text)
    glyphs, skipped = [], []
    for ch in text:
        g = font.glyph(ch)
        if g is not None:
            glyphs.append(g)
        elif ch != " ":
            skipped.append(ch)
    if not glyphs:
        raise StampError("None of those characters are in this font.")
    if len(glyphs) > MAX_BLOCKS:
        raise StampError(f"Up to {MAX_BLOCKS} blocks at a time. Make fewer letters.")

    dims = Dims(font, size, letter_gap, gap, end_gap, chamfer, tab_slope)
    widths = [block_width(dims, g) for g in glyphs]
    grid = Grid(dims, max(widths), grid_step(quality, size))
    spots, pitch = _layout(dims, widths, view, plate_width, spacing)
    opts = {"dome_steps": dome_steps, "top_label": top_label, "side_logo": side_logo}

    out = _StlWriter(out_path, "stamps")
    for g, (cx, cy) in zip(glyphs, spots):
        F = _block_field(dims, g, grid, font, opts)
        if not (F < 0).any():
            raise StampError("A block came out empty. Try a different font.")
        verts, faces, _, _ = measure.marching_cubes(
            F, level=-1e-4, spacing=(grid.h, grid.h, grid.dz))
        del F
        pts = verts + np.array([grid.x0, grid.y0, grid.z0])
        tris = pts[faces].astype(np.float64)
        vol = np.einsum("ij,ij->i", tris[:, 0], np.cross(tris[:, 1], tris[:, 2])).sum()
        if vol < 0:
            tris = tris[:, ::-1, :]
        if view == "Print plate":
            # Turn the block 180 degrees about x: top face on the plate, letter up.
            # A turn is a proper rotation, so the triangle winding stays as it is.
            tris = np.stack([tris[..., 0] + cx, -tris[..., 1] + cy,
                             dims.Z_TOP - tris[..., 2]], axis=-1)
        else:
            tris = np.stack([tris[..., 0] + cx, tris[..., 1], tris[..., 2]], axis=-1)
        out.add(tris)
        del tris, pts, verts, faces
    out.close()
    return {
        "blocks": len(glyphs),
        "skipped": skipped,
        "triangles": int(out.count),
        "font": font.name,
        "size_mm": float(size),
        "block_depth_mm": float(dims.D),
        "block_height_mm": float(dims.Z_TOP),
        "resolution_mm": float(grid.h),
        "view": view,
    }


def output_name(font_name, *, text, blocks, size, view, quality, tab_slope):
    """The download filename: the options are all in it, so versions never overwrite each other."""
    import re
    slug = re.sub(r"[^A-Za-z0-9]+", "-", font_name).strip("-") or "font"
    letters = re.sub(r"[^A-Za-z0-9]", "", text)[:12] or "set"
    view_part = "assembled" if view == "Assembled" else "plate"
    return (f"alphabet_stamps_{slug}_{letters}_{blocks}blocks_{size:g}mm_{view_part}_"
            f"{quality}_slope{tab_slope}.stl")
