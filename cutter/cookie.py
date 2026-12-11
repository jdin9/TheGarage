"""Cookie cutter builder: turns a PNG design into a cookie cutter STL.

The cutter is built from smooth outlines, the same way OpenSCAD builds it:

* At each height, the blade and grip are described as smooth 2D outlines (from smooth
  distance fields, traced at sub-pixel accuracy).
* Each outline is joined to the matching outline one layer up, so the walls are smooth
  bands of triangles with no voxel steps.
* The blade follows the outline, and holes get their own cut wall too. The inner wall stays
  at `wall` from the cut line. The outer wall bevels in toward the bottom, so the cutting
  edge sits on the inside (as in the OpenSCAD reference).
* The grip only sticks out past the outside outline. It never covers a hole, so anything
  stuck in a hole can be poked out.
* Each hole gets one straight stabilizer: a bar that runs from the outer wall, across the
  hole, and out the other side. It sits in the top `stab_h` of the blade and grip. Only
  lines that stay inside the design, with their full width, are accepted.
* `extra_stabilizers` (0 to 2) adds bars across the widest part of designs without holes.
"""

import os

import numpy as np
from scipy import ndimage
from skimage import measure

from plate import press
from roller import svg_to_roller as core

PlateError = press.PlateError

BRIDGE_ANGLE_STEP = 2.0        # degrees between candidate stabilizer directions
MIN_BRIDGE_SEPARATION = 60.0   # degrees between the two stabilizers of one design
MIN_STAB_SEPARATION = 60.0     # degrees between extra stabilizers across a design
RESOLUTIONS = {"quick": 0.2, "standard": 0.1}   # pixel size of the 2D shape, in mm
LAYER_MM = 0.25                # height of each stacked layer
POINT_MM = 0.4                 # spacing of points along each outline
SDF_SMOOTH_MM = 0.12           # smoothing of the distance fields
BEVEL_CURVE = 1.0              # 1 = straight bevel, like the OpenSCAD reference
MAX_LAYERS = 1000


def _check_options(target_w, wall, edge, blade_h, bevel_h, grip_h, grip_out,
                   stab_w, stab_h, resolution):
    if target_w <= 0:
        raise PlateError("The cutter width must be above 0 mm.")
    if not (0 < edge <= wall):
        raise PlateError("The edge must be above 0 and no thicker than the wall.")
    if blade_h <= 0 or grip_h <= 0:
        raise PlateError("The blade and grip heights must be above 0 mm.")
    if not (0 <= bevel_h <= blade_h):
        raise PlateError("The slanted part must be between 0 and the blade height.")
    if grip_out < 0:
        raise PlateError("The grip can't stick out by a negative amount.")
    if stab_w <= 0 or not (0 < stab_h <= blade_h):
        raise PlateError("The stabilizer width must be above 0, and its height must fit in the blade.")
    if not 0.1 <= resolution <= 0.5:
        raise PlateError("Resolution must be between 0.1 and 0.5 mm.")


def _signed_distance(mask, res):
    """Signed distance in mm: positive inside the mask, negative outside."""
    inside = ndimage.distance_transform_edt(mask)
    outside = ndimage.distance_transform_edt(~mask)
    return (inside - outside) * res


def _blade_thickness(z, edge, wall, bevel_h):
    """Thickness of the blade wall at height z: `edge` at the sharp bottom, rising to
    `wall` over bevel_h."""
    if bevel_h <= 0 or z >= bevel_h:
        return wall
    t = max(0.0, z / bevel_h)
    return edge + (wall - edge) * t ** BEVEL_CURVE


def _layer_field(d_fill, d_sil, z, *, edge, wall, bevel_h, blade_h, grip_out, in_grip):
    """Signed field for one layer: negative inside the solid, positive outside.

    Blade: the wall is between (wall - t) and wall inside the cut lines. Grip: the same
    wall band, plus a lip that only sticks out past the outside outline."""
    if not in_grip:
        t = _blade_thickness(z, edge, wall, bevel_h)
        return np.maximum((wall - t) - d_fill, d_fill - wall)
    band = np.maximum(-d_fill, d_fill - wall)
    lip = np.maximum(d_sil, -d_sil - grip_out)
    return np.minimum(band, lip)


def _resample(points, n):
    """Resample a closed outline to n points spaced evenly by arc length."""
    closed = np.vstack([points, points[:1]])
    seg = np.linalg.norm(np.diff(closed, axis=0), axis=1)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    total = cum[-1]
    t = np.linspace(0.0, total, n, endpoint=False)
    x = np.interp(t, cum, closed[:, 0])
    y = np.interp(t, cum, closed[:, 1])
    return np.column_stack([x, y])


def _perimeter(points):
    closed = np.vstack([points, points[:1]])
    return float(np.linalg.norm(np.diff(closed, axis=0), axis=1).sum())


def _area_centroid(points):
    x, y = points[:, 0], points[:, 1]
    x1, y1 = np.roll(x, -1), np.roll(y, -1)
    cross = x * y1 - x1 * y
    area = 0.5 * cross.sum()
    cx = ((x + x1) * cross).sum() / (6 * area) if abs(area) > 1e-12 else x.mean()
    cy = ((y + y1) * cross).sum() / (6 * area) if abs(area) > 1e-12 else y.mean()
    return abs(area), np.array([cx, cy])


def _align_loop(reference, outline):
    """Roll `outline` (any count) so its start and direction match `reference`."""
    best = None
    for candidate in (outline, outline[::-1]):
        j = int(np.argmin(np.linalg.norm(candidate - reference[0], axis=1)))
        rolled = np.roll(candidate, -j, axis=0)
        cost = float(np.linalg.norm(rolled[:min(len(rolled), len(reference))]
                                    - reference[:min(len(rolled), len(reference))], axis=1).sum())
        if best is None or cost < best[0]:
            best = (cost, rolled)
    return best[1]


def _align(reference, outline):
    """Resample `outline` to the same count as `reference`, and pick the start point and
    direction that best match it, so consecutive layers join without twisting."""
    n = len(reference)
    best = None
    for candidate in (outline, outline[::-1]):
        j = int(np.argmin(np.linalg.norm(candidate - reference[0], axis=1)))
        rolled = np.roll(candidate, -j, axis=0)
        cost = float(np.linalg.norm(rolled - reference, axis=1).sum())
        if best is None or cost < best[0]:
            best = (cost, rolled)
    return best[1]


def _stitch(p_pts, p_z, q_pts, q_z, outward):
    """Triangles joining two outlines with the same count of points.

    `outward(points3d)` returns the wanted outward direction at each triangle centre. The
    whole stitch is flipped if its triangles face the wrong way."""
    n = len(p_pts)
    P = np.column_stack([p_pts, np.full(n, p_z)])
    Q = np.column_stack([q_pts, np.full(n, q_z)])
    P1 = np.roll(P, -1, axis=0)
    Q1 = np.roll(Q, -1, axis=0)
    t1 = np.stack([P, P1, Q1], axis=1)
    t2 = np.stack([P, Q1, Q], axis=1)
    tris = np.concatenate([t1, t2], axis=0)
    normal = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    area = np.linalg.norm(normal, axis=1)
    keep = area > 1e-9
    tris, normal = tris[keep], normal[keep] / area[keep, None]
    if len(tris) == 0:
        return tris
    centre = tris.mean(axis=1)
    want = outward(centre)
    if np.sum(np.einsum("ij,ij->i", normal, want)) < 0:
        tris = tris[:, ::-1, :]
    return tris


def _zip_loops(a, za, b, zb, outward):
    """Triangles joining two closed outlines that may have different point counts. Both
    walk around in the same direction, and each step advances whichever outline is behind
    by arc length, so the join stays even."""
    na, nb = len(a), len(b)
    A = np.column_stack([a, np.full(na, za)])
    B = np.column_stack([b, np.full(nb, zb)])
    ta = np.arange(na + 1) / na
    tb = np.arange(nb + 1) / nb
    tris = []
    i = j = 0
    while i < na or j < nb:
        advance_a = j >= nb or (i < na and ta[i + 1] <= tb[j + 1])
        if advance_a:
            tris.append((A[i % na], A[(i + 1) % na], B[j % nb]))
            i += 1
        else:
            tris.append((A[i % na], B[(j + 1) % nb], B[j % nb]))
            j += 1
    arr = np.array(tris, dtype=float)
    keep = np.linalg.norm(np.cross(arr[:, 1] - arr[:, 0], arr[:, 2] - arr[:, 0]), axis=1) > 1e-9
    arr = arr[keep]
    if len(arr) == 0:
        return arr
    normal = np.cross(arr[:, 1] - arr[:, 0], arr[:, 2] - arr[:, 0])
    want = outward(arr.mean(axis=1))
    if np.sum(np.einsum("ij,ij->i", normal, want)) < 0:
        arr = arr[:, ::-1, :]
    return arr


def _fan(pts, z, down):
    """Flat cap for a convex-ish outline: a fan from its centre, facing down or up."""
    _, c = _area_centroid(pts)
    n = len(pts)
    C = np.array([c[0], c[1], z])
    P = np.column_stack([pts, np.full(n, z)])
    P1 = np.roll(P, -1, axis=0)
    tris = np.stack([np.repeat(C[None, :], n, axis=0), P, P1], axis=1)
    normal = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    want = np.array([0.0, 0.0, -1.0 if down else 1.0])
    if np.sum(normal @ want) < 0:
        tris = tris[:, ::-1, :]
    return tris


def _find_chord_stabilizers(fill, res, stab_w, count):
    """Bars across the widest part of the design, for shapes without holes.

    A bar starts from the point deepest inside the design and runs both ways until it
    leaves the design. Both ends must be on the design's edge, and the whole width of the
    bar must stay inside. The longest such bars are picked, and each one is at least
    MIN_STAB_SEPARATION from the others.
    """
    if count <= 0:
        return []
    din_px = ndimage.distance_transform_edt(fill)
    centre = np.unravel_index(int(np.argmax(din_px)), fill.shape)
    centre = np.array(centre, dtype=float)
    dirs_deg = np.arange(0.0, 180.0, BRIDGE_ANGLE_STEP)
    dirs = np.column_stack([np.cos(np.radians(dirs_deg)), np.sin(np.radians(dirs_deg))])
    max_len = 1.5 * fill.shape[0]
    ts = np.arange(0.0, max_len, 0.5)
    fill_f = fill.astype(np.float32)
    half_w = stab_w / (2 * res)

    def inside(rr, cc):
        return ndimage.map_coordinates(fill_f, [rr, cc], order=0, cval=0.0) > 0.5

    candidates = []
    for i, (dc, dr) in enumerate(zip(dirs[:, 0], dirs[:, 1])):
        # Two half-lines from the centre, in opposite directions (dr, dc are row/col steps).
        fwd_r = centre[0] + dirs[i, 1] * ts
        fwd_c = centre[1] + dirs[i, 0] * ts
        bwd_r = centre[0] - dirs[i, 1] * ts
        bwd_c = centre[1] - dirs[i, 0] * ts
        fin = inside(fwd_r, fwd_c)
        bin_ = inside(bwd_r, bwd_c)
        if not (fin[0] and bin_[0]):
            continue
        if fin.all() or bin_.all():
            continue
        tf = np.argmax(~fin)
        tb = np.argmax(~bin_)
        ok = True
        perp = np.array([-dirs[i, 1], dirs[i, 0]])
        for side in (-half_w, half_w):
            for sign in (1.0, -1.0):
                rr = centre[0] + sign * dirs[i, 1] * ts[:max(tf, tb) + 1] + perp[1] * side
                cc = centre[1] + sign * dirs[i, 0] * ts[:max(tf, tb) + 1] + perp[0] * side
                lim = tf if sign > 0 else tb
                if not inside(rr[:lim], cc[:lim]).all():
                    ok = False
                    break
            if not ok:
                break
        if not ok:
            continue
        length = ts[tf] + ts[tb]
        p = np.array([centre[0] - dirs[i, 1] * ts[tb], centre[1] - dirs[i, 0] * ts[tb]])
        q = np.array([centre[0] + dirs[i, 1] * ts[tf], centre[1] + dirs[i, 0] * ts[tf]])
        candidates.append((length, dirs_deg[i], p, q))

    candidates.sort(key=lambda c: -c[0])
    chosen = []
    for length, ang, p, q in candidates:
        if all(min(abs(ang - a) % 180.0, 180.0 - abs(ang - a) % 180.0) >= MIN_STAB_SEPARATION
               for a, _, _ in chosen):
            chosen.append((ang, p, q))
        if len(chosen) == count:
            break
    return [(p, q) for _, p, q in chosen]


def _island_chord(sil, labels, k, res, stab_w):
    """A straight stabilizer through one hole: it runs from the outer wall, across the
    dough, through the hole, and out the other side to the outer wall. Returns (p, q) or
    None. Only chords that stay inside the design, with their full width, are accepted."""
    island = labels == k
    dist_in = ndimage.distance_transform_edt(island)
    centre = np.array(np.unravel_index(int(np.argmax(dist_in)), island.shape), dtype=float)
    others = (labels > 0) & ~island
    sil_f = sil.astype(np.float32)
    others_f = others.astype(np.float32)
    max_len = 1.5 * sil.shape[0]
    ts = np.arange(0.0, max_len, 0.5)
    half_w = stab_w / (2 * res)
    best = None

    def samp(arr, rr, cc):
        return ndimage.map_coordinates(arr, [rr, cc], order=0, cval=0.0) > 0.5

    for ang in np.arange(0.0, 180.0, BRIDGE_ANGLE_STEP):
        dr, dc = np.sin(np.radians(ang)), np.cos(np.radians(ang))
        fwd = (centre[0] + dr * ts, centre[1] + dc * ts)
        bwd = (centre[0] - dr * ts, centre[1] - dc * ts)
        fin = samp(sil_f, *fwd)
        bin_ = samp(sil_f, *bwd)
        if not (fin[0] and bin_[0]) or fin.all() or bin_.all():
            continue
        tf = int(np.argmax(~fin))
        tb = int(np.argmax(~bin_))
        # Full width must stay inside the design, and the bar must not cross another hole.
        ok = True
        # The ends sit on the outline, where the sides of the bar can clip the curve, so
        # the width is checked between the two ends only.
        skip = int(np.ceil(2 * half_w / 0.5))
        ib = max(tb - skip, 0)
        iff = max(tf - skip, 0)
        for side in (-half_w, half_w):
            # Offset the line sideways: perpendicular to (dr, dc) is (-dc, dr).
            off_r, off_c = -dc * side, dr * side
            r1 = np.concatenate([centre[0] - dr * ts[:ib + 1] + off_r, centre[0] + dr * ts[:iff + 1] + off_r])
            c1 = np.concatenate([centre[1] - dc * ts[:ib + 1] + off_c, centre[1] + dc * ts[:iff + 1] + off_c])
            if not samp(sil_f, r1, c1).all():
                ok = False
                break
        if not ok:
            continue
        rr = np.concatenate([centre[0] - dr * ts[:tb + 1], centre[0] + dr * ts[:tf + 1]])
        cc = np.concatenate([centre[1] - dc * ts[:tb + 1], centre[1] + dc * ts[:tf + 1]])
        if samp(others_f, rr, cc).any():
            continue
        length = ts[tf] + ts[tb]
        if best is None or length > best[0]:
            p = np.array([centre[0] - dr * ts[tb], centre[1] - dc * ts[tb]])
            q = np.array([centre[0] + dr * ts[tf], centre[1] + dc * ts[tf]])
            best = (length, p, q)
    return None if best is None else (best[1], best[2])


def _contours_of(field, res, n):
    """Traced outlines of a 2D field, in mm, centred on the grid."""
    out = []
    for c in measure.find_contours(field, 0.0):
        if len(c) < 8:
            continue
        x = (c[:, 1] - n / 2) * res
        y = -(c[:, 0] - n / 2) * res
        out.append(np.column_stack([x, y]))
    return out


def _outward_from(field, res, n):
    """Returns a function giving the outward horizontal direction of a field at 3D points."""
    gr, gc = np.gradient(field)

    def outward(points3d):
        col = points3d[:, 0] / res + n / 2
        row = -points3d[:, 1] / res + n / 2
        dc = ndimage.map_coordinates(gc, [row, col], order=1, mode="nearest")
        dr = ndimage.map_coordinates(gr, [row, col], order=1, mode="nearest")
        out = np.zeros_like(points3d)
        out[:, 0] = dc
        out[:, 1] = -dr
        return out

    return outward


def _vertical(sign):
    def want(points3d):
        v = np.zeros_like(points3d)
        v[:, 2] = sign
        return v

    return want


def _pair_contours(chains, contours):
    """Match each active outline to the outline it continues into in the next layer.

    Layers are close together, so each chain pairs with the contour its points are nearest
    to (mean distance both ways), closest pairs first. Every chain and contour is used
    exactly once."""
    cost = []
    for i, ch in enumerate(chains):
        a = ch["pts"]
        for j, c in enumerate(contours):
            b = _resample(c, 120)
            d_ab = np.linalg.norm(a[:, None, :] - b[None, :, :], axis=2)
            cost.append((float(np.mean([d_ab.min(axis=1).mean(), d_ab.min(axis=0).mean()])), i, j))
    if len(chains) != len(contours):
        raise PlateError("The cutter's outline count changed between layers. Try a different "
                         "edge, wall or stabilizer setting.")
    cost.sort()
    used_i, used_j, pairs = set(), set(), []
    for _, i, j in cost:
        if i in used_i or j in used_j:
            continue
        used_i.add(i)
        used_j.add(j)
        pairs.append((i, j))
    return pairs


def _pair_caps(points_list, limit_mm):
    """Pair the two outlines that bound each band of a cap (outer and inner edge of the
    blade or lip). Two outlines pair by their mean distance to each other, closest first;
    a pair farther apart than `limit_mm` is never used, so an outer outline never pairs
    with a hole. Returns (index, index) pairs."""
    res = []
    for i in range(len(points_list)):
        a = _resample(points_list[i], 120)
        for j in range(i + 1, len(points_list)):
            b = _resample(points_list[j], 120)
            d_ab = np.linalg.norm(a[:, None, :] - b[None, :, :], axis=2)
            mean_d = float(np.mean([d_ab.min(axis=1).mean(), d_ab.min(axis=0).mean()]))
            if mean_d <= limit_mm:
                res.append((mean_d, i, j))
    res.sort()
    used, pairs = set(), []
    for _, i, j in res:
        if i in used or j in used:
            continue
        used.update([i, j])
        pairs.append((i, j))
    if len(used) != len(points_list):
        raise PlateError("Could not pair the cutter's outlines at the top or bottom. "
                         "Try a different edge, wall or grip setting.")
    return pairs


def _pixel_heightmap_triangles(H, res):
    """Closed mesh for a height map (integers in press.UNIT steps, rows = y, cols = x).
    One quad per pixel, so every edge is shared exactly and the mesh has no gaps."""
    tris = []
    rr, cc = np.nonzero(H > 0)
    z = H[rr, cc].astype(float) * press.UNIT
    x0, x1 = cc * res, (cc + 1) * res
    y0, y1 = rr * res, (rr + 1) * res
    up = np.tile([0.0, 0.0, 1.0], (len(rr), 1))
    tris.append(press._quads_to_tris(np.stack([x0, y0, z], 1), np.stack([x1, y0, z], 1),
                                     np.stack([x1, y1, z], 1), np.stack([x0, y1, z], 1), up))
    zero = np.zeros(len(rr))
    tris.append(press._quads_to_tris(np.stack([x0, y0, zero], 1), np.stack([x1, y0, zero], 1),
                                     np.stack([x1, y1, zero], 1), np.stack([x0, y1, zero], 1),
                                     -up))
    P = np.pad(H, 1)
    C = P[1:-1, 1:-1]
    for B, (dx, dy) in [(P[1:-1, 2:], (1, 0)), (P[1:-1, :-2], (-1, 0)),
                        (P[2:, 1:-1], (0, 1)), (P[:-2, 1:-1], (0, -1))]:
        r, c = np.nonzero(C > B)
        if r.size == 0:
            continue
        za = C[r, c].astype(float) * press.UNIT
        zb = B[r, c].astype(float) * press.UNIT
        ya, yb = r * res, (r + 1) * res
        xa, xb = c * res, (c + 1) * res
        hint = np.tile([float(dx), float(dy), 0.0], (r.size, 1))
        if dx != 0:
            x = np.where(dx > 0, xb, xa)
            quad = [np.stack([x, ya, zb], 1), np.stack([x, yb, zb], 1),
                    np.stack([x, yb, za], 1), np.stack([x, ya, za], 1)]
        else:
            y = np.where(dy > 0, yb, ya)
            quad = [np.stack([xa, y, zb], 1), np.stack([xb, y, zb], 1),
                    np.stack([xb, y, za], 1), np.stack([xa, y, za], 1)]
        tris.append(press._quads_to_tris(*quad, hint))
    return np.concatenate(tris)


def _fill_pinches(mask):
    """Fill cells so no two cells meet only at a corner. A corner pinch would give an edge
    shared by four faces, which is not a valid closed surface."""
    mask = mask.copy()
    for _ in range(10):
        a, b = mask[:-1, :-1], mask[:-1, 1:]
        c, d = mask[1:, :-1], mask[1:, 1:]
        pinch1 = a & d & ~b & ~c          # diagonal down-right
        pinch2 = b & c & ~a & ~d          # diagonal down-left
        if not (pinch1.any() or pinch2.any()):
            break
        mask[:-1, :-1] |= pinch2
        mask[:-1, 1:] |= pinch1
        mask[1:, :-1] |= pinch1
        mask[1:, 1:] |= pinch2
    return mask


STAMP_MM = 0.2   # the stamp's grid size (mm); the surface is interpolated between grid points


BACK_LOGO_MM = 14.0       # font size of the "4" on the back of the stamp
BACK_LOGO_DEPTH = 0.2     # how deep the logo is cut into the back (mm), shallow


def _back_logo_mask(sil, n, res):
    """The \"4\" and \"POTTERY\" logo, centred on the stamp's balance point, mirrored so it reads
    correctly when the back of the stamp is seen from below."""
    ys, xs = np.nonzero(sil)
    centre = (xs.mean(), ys.mean())
    size = BACK_LOGO_MM / res
    mask = press._text_mask(n, "4", centre, size) | press._text_mask(n, "POTTERY", centre, size * 0.2)
    return mask[:, ::-1]


def _stamp_triangles(sil, holes, res, n, *, floor_h, stamp_h, back_mask=None):
    """The stamp, as a smooth solid: a base plate over the design outline, with the design's
    inner shapes (its holes) raised on top. Built from smooth distance fields and extracted with
    marching cubes, so the outline and the top edges are smooth like the cutter's, and the
    surface is closed with no triangulation of the faces. Returns triangles in mm with the base
    bottom at z = 0 and the base top at z = floor_h."""
    # The stamp uses the same grid as the cutter's quality (res), so its edges are as smooth.
    spacing = res
    sig = SDF_SMOOTH_MM / res
    d_sil = ndimage.gaussian_filter(_signed_distance(sil, res), sigma=sig).astype(np.float32)
    d_hole = ndimage.gaussian_filter(_signed_distance(holes, res), sigma=sig).astype(np.float32)
    # Work on the stamp's own grid, with a margin so the surface closes inside it.
    ys, xs = np.nonzero(sil)
    m = int(np.ceil(1.0 / res))
    r0, r1 = max(ys.min() - m, 0), min(ys.max() + m + 1, n)
    c0, c1 = max(xs.min() - m, 0), min(xs.max() + m + 1, n)
    A = -d_sil[r0:r1, c0:c1]
    Ah = -d_hole[r0:r1, c0:c1]
    del d_sil, d_hole
    # Fields are in mm, negative inside the solid.
    # The z grid is offset by half a step, so the flat faces (z = 0, floor_h, top) never sit exactly
    # on a grid level. Marching cubes then places them exactly and the raised edges stay smooth.
    top = floor_h + stamp_h
    k_max = int(np.ceil(top / spacing)) + 1
    zs = ((np.arange(-1, k_max) + 0.5) * spacing).astype(np.float32)
    Z = zs[None, None, :]
    F = np.maximum(np.maximum(A[:, :, None], -Z), Z - floor_h)
    raised_f = np.maximum(np.maximum(Ah[:, :, None], floor_h - Z), Z - top)
    np.minimum(F, raised_f, out=F)
    del raised_f
    if back_mask is not None:
        # Cut the logo into the back (z = 0 side): empty where inside the logo and above z = 0,
        # up to BACK_LOGO_DEPTH.
        logo_sdf = -ndimage.gaussian_filter(_signed_distance(back_mask, res), sigma=sig)
        carve = np.minimum(-logo_sdf[r0:r1, c0:c1, None], BACK_LOGO_DEPTH - Z)
        np.maximum(F, carve.astype(np.float32), out=F)
    if not (F < 0).any():
        raise PlateError("The stamp came out empty. Check the design has a solid shape.")
    verts, faces, _, _ = measure.marching_cubes(F, level=-1e-4,
                                                spacing=(spacing, spacing, spacing))
    rows, cols = verts[:, 0], verts[:, 1]
    z = verts[:, 2] - spacing / 2   # grid index 0 is at z = zs[0] = -spacing / 2
    x = (c0 * res + cols) - n * res / 2
    y = n * res / 2 - (r0 * res + rows)
    pts = np.stack([x, y, z], axis=1)
    tris = pts[faces]
    # Make the normals point outward (negative inside the solid means positive volume).
    vol = np.einsum("ij,ij->i", tris[:, 0], np.cross(tris[:, 1], tris[:, 2])).sum()
    if vol < 0:
        tris = tris[:, ::-1, :]
    return tris


def build_cutter_stl(design_path, out_path, *, target_w=80.0, wall=1.2, edge=0.4,
                     blade_h=20.0, bevel_h=6.0, grip_h=5.0, grip_out=3.0,
                     stab_w=3.0, stab_h=2.0, extra_stabilizers=0, quality="standard", mirror=False,
                     stamp=False, stamp_floor=3.0, stamp_height=2.0, clearance=0.25,
                     stamp_invert=False):
    """Write the cookie cutter STL to out_path and return a dict describing it.

    With stamp=True the design becomes a stamp (its outline is the base, its inner shapes are
    raised on it), and the cutter goes around the outline with a little room (`clearance`). The
    cutter then has no holes. The stamp sits inside the cutter, base flush with the blade top.
    Both are written to one file as separate bodies (not joined)."""
    if os.path.splitext(design_path)[1].lower() != ".png":
        raise PlateError("The cookie cutter takes PNG designs for now.")
    res = RESOLUTIONS.get(quality)
    if res is None:
        raise PlateError("Quality must be quick or standard.")
    _check_options(target_w, wall, edge, blade_h, bevel_h, grip_h, grip_out,
                   stab_w, stab_h, res)

    total_h = blade_h + grip_h
    n_layers = int(np.ceil(blade_h / LAYER_MM)) + int(np.ceil(grip_h / LAYER_MM)) + 2
    if n_layers > MAX_LAYERS:
        raise PlateError("The cutter is too tall for this detail level.")

    half_mm = target_w / 2 + grip_out + 2.0
    n = int(np.ceil(2 * half_mm / res)) + 4
    sil, fill = press._design_masks(design_path, half_mm, target_w, res, n)
    if stamp:
        if extra_stabilizers:
            raise PlateError("Extra stabilizers can't be used with the stamp. Leave them at 0.")
        if not sil.any():
            raise PlateError("Could not find a shape in the design.")
        stamp_sil = sil.copy()
        stamp_holes = sil & ~fill
        # The cutter's cut line sits outside the outline by the room for the stamp, plus a wall.
        room = (wall + clearance + STAMP_MM) / res
        sil = ndimage.distance_transform_edt(~sil) <= room
        fill = sil.copy()

    smooth_px = SDF_SMOOTH_MM / res
    d_fill = ndimage.gaussian_filter(_signed_distance(fill, res), sigma=smooth_px)
    d_sil = ndimage.gaussian_filter(_signed_distance(sil, res), sigma=smooth_px)

    # Stabilizers: one straight line per hole, plus any extras for designs without holes.
    labels, holes = ndimage.label(sil & ~fill)
    near_outside = ndimage.binary_dilation(~sil)
    stab_lines = []
    for k in range(1, holes + 1):
        if ((labels == k) & near_outside).any():
            continue
        pq = _island_chord(sil, labels, k, res, stab_w)
        if pq is not None:
            stab_lines.append(pq)
    stab_lines += _find_chord_stabilizers(fill, res, stab_w, int(extra_stabilizers))

    # Build the layers: blade from 0 to blade_h, then grip from blade_h to total_h. The
    # blade top and grip bottom are both at blade_h, which forms the lip's underside.
    blade_z = np.linspace(0.0, blade_h, int(np.ceil(blade_h / LAYER_MM)) + 1)
    grip_z = np.linspace(blade_h, total_h, int(np.ceil(grip_h / LAYER_MM)) + 1)
    layers = [(z, False) for z in blade_z] + [(z, True) for z in grip_z]

    tris = []
    chains = []
    bottom_chains = None
    prev_z = None
    prev_field = None
    for idx, (z, in_grip) in enumerate(layers):
        field = _layer_field(d_fill, d_sil, z, edge=edge, wall=wall, bevel_h=bevel_h,
                             blade_h=blade_h, grip_out=grip_out, in_grip=in_grip)
        contours = _contours_of(field, res, n)
        if not contours:
            raise PlateError("The cutter outline came out empty at height %.2f mm." % z)
        outward = _outward_from(field, res, n)
        if not chains:
            chains = []
            for c in contours:
                N = max(16, int(round(_perimeter(c) / POINT_MM)))
                pts = _resample(c, N)
                chains.append({"pts": pts, "z": z, "start": pts.copy()})
            bottom_chains = [ch["start"] for ch in chains]
            prev_z, prev_field = z, field
            continue

        pairs = _pair_contours(chains, contours)
        next_chains = []
        for i, j in pairs:
            ch = chains[i]
            N = len(ch["pts"])
            new_pts = _align(ch["pts"], _resample(contours[j], N))
            tris.append(_stitch(ch["pts"], ch["z"], new_pts, z, outward))
            next_chains.append({"pts": new_pts, "z": z, "start": ch["start"]})
        chains = next_chains
        prev_z, prev_field = z, field

    # Bottom cap joins each outer outline to its inner outline; the top cap does the same.
    cap_limit = max(grip_out, wall, edge) + 2.0
    bottom_pairs = _pair_caps(bottom_chains, cap_limit)
    for i, j in bottom_pairs:
        a, b = bottom_chains[i], bottom_chains[j]
        b = _align_loop(a, b)
        tris.append(_zip_loops(a, 0.0, b, 0.0, _vertical(-1.0)))

    top_pairs = _pair_caps([ch["pts"] for ch in chains], cap_limit)
    for i, j in top_pairs:
        a, b = chains[i]["pts"], chains[j]["pts"]
        b = _align_loop(a, b)
        tris.append(_zip_loops(a, total_h, b, total_h, _vertical(1.0)))

    # Stabilizers: each line is a bar from the outer wall, across the hole, to the other side.
    stab_z0 = blade_h - stab_h
    for p, q in stab_lines:
        bar_sdf = _bar_sdf_mm(sil.shape, p, q, stab_w / (2 * res), res)
        region = np.maximum(bar_sdf, -d_sil)
        outs = _outward_from(region, res, n)
        loops = _contours_of(region, res, n)
        for loop in loops:
            N = max(16, int(round(_perimeter(loop) / POINT_MM)))
            pts = _resample(loop, N)
            tris.append(_stitch(pts, stab_z0, pts, total_h, outs))
            tris.append(_fan(pts, stab_z0, down=True))
            tris.append(_fan(pts, total_h, down=False))

    # Print orientation: the cutter's top (grip) lies on the build plate, so the blade edge
    # points up. This mirrors z, so the triangle winding is reversed to keep normals outward.
    tris = [np.stack([t[..., 0], t[..., 1], total_h - t[..., 2]], axis=-1)[:, ::-1, :]
            for t in tris if len(t)]

    stamp_count = 0
    if stamp:
        # Normal: the holes are raised. Inverse: the solid parts of the design are raised and
        # the holes stay at the base height.
        raised = (stamp_sil & ~stamp_holes) if stamp_invert else stamp_holes
        if not raised.any():
            raise PlateError("Nothing to raise on the stamp. Try the normal stamp instead.")
        # The stamp keeps its own frame: base bottom at z = 0, raised shapes up. In print
        # orientation its base sits flush with the cutter's top, on the build plate.
        stamp_tris = _stamp_triangles(stamp_sil, raised, res, n,
                                      floor_h=stamp_floor, stamp_h=stamp_height,
                                      back_mask=_back_logo_mask(stamp_sil, n, res))
        tris.append(stamp_tris)
        stamp_count = int(len(stamp_tris))

    tris = [t for t in tris if len(t)]
    if not tris:
        raise PlateError("The cutter came out empty.")
    T = np.concatenate(tris, axis=0).astype(np.float32)

    if mirror:
        T[..., 0] *= -1
        T = T[:, ::-1, :]

    core.write_binary_stl(out_path, T, name=os.path.basename(out_path))
    return {
        "triangles": int(len(T)),
        "target_w": float(target_w),
        "height": float(total_h),
        "resolution_mm": float(res),
        "holes": int(holes),
        "stabilizers": len(stab_lines),
        "stamp_triangles": stamp_count,
    }


def _bar_sdf_mm(shape, p, q, half_w_px, res):
    """Signed distance in mm to the bar from p to q (negative inside)."""
    rr, cc = np.mgrid[0:shape[0], 0:shape[1]].astype(float)
    pr, pc = p
    qr, qc = q
    dr, dc = qr - pr, qc - pc
    L2 = dr * dr + dc * dc
    t = np.clip(((rr - pr) * dr + (cc - pc) * dc) / max(L2, 1e-9), 0.0, 1.0)
    d = np.sqrt((rr - (pr + t * dr)) ** 2 + (cc - (pc + t * dc)) ** 2)
    return (d - half_w_px) * res


def output_name(design_name, *, target_w, stamp=False, stamp_invert=False):
    base = os.path.splitext(os.path.basename(design_name))[0] or "design"
    extra = ""
    if stamp:
        extra = "_stamp_inverse" if stamp_invert else "_stamp"
    return f"{base}_cutter_{int(round(target_w))}mm{extra}.stl"
