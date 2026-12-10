"""Cookie cutter builder: turns a design into a cookie cutter STL.

This is a Python version of the OpenSCAD cookie cutter files. Everything is worked out on
a 2D grid at `resolution` mm per pixel, then the solid is turned into a closed mesh with
marching cubes.

* The blade is a wall that follows the design's outline. It is thin at the sharp bottom
  edge (`edge`) and slants up to the full `wall` thickness over `bevel_h`. Above that it
  stays at `wall` until the top of the blade (`blade_h`).
* The grip sits on top of the blade and sticks out `grip_out` past the outline.
* Holes in the design are cut-outs too: the wall also follows their edges.
* Each hole becomes a loose piece of dough, so each one gets stabilizers. A stabilizer is
  a bar, `stab_w` wide, that runs straight through solid material from the hole's wall to
  the outer wall. Only directions that really reach the outer wall are accepted, so they
  always connect. Stabilizers sit in the top `stab_h` of the blade and the grip.
* Designs with no holes can still get stabilizers (`extra_stabilizers`, 0 to 2). Each one
  is a bar across the widest part of the cutter, for flimsy shapes.
"""

import os

import numpy as np
from scipy import ndimage
from skimage import measure

from plate import press
from roller import svg_to_roller as core

PlateError = press.PlateError

BRIDGE_ANGLE_STEP = 2.0   # degrees between candidate stabilizer directions
MIN_BRIDGE_SEPARATION = 60.0   # degrees between the two stabilizers of one hole
MIN_STAB_SEPARATION = 60.0     # degrees between extra stabilizers across a design
RIM_SAMPLE_MM = 1.0       # spacing of candidate stabilizer starts along each hole edge
MAX_VOXEL_LAYERS = 1200   # guard against a huge grid

RESOLUTIONS = {"quick": 0.4, "standard": 0.3}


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
        raise PlateError("The stabilizer width must be above 0, and the stabilizer height must fit in the blade.")
    if not 0.1 <= resolution <= 0.5:
        raise PlateError("Resolution must be between 0.1 and 0.5 mm.")


def _rim_starts(island, res):
    """Pixels on the edge of an island (a hole piece), spaced about RIM_SAMPLE_MM apart."""
    edge = island & ~ndimage.binary_erosion(island)
    rows, cols = np.nonzero(edge)
    if rows.size == 0:
        return np.zeros((0, 2))
    # Spread the candidate starts evenly around the rim, about RIM_SAMPLE_MM apart.
    wanted = max(8, int(np.ceil(rows.size * res / RIM_SAMPLE_MM)))
    idx = np.unique(np.linspace(0, rows.size - 1, min(wanted, rows.size)).astype(int))
    return np.column_stack([rows[idx], cols[idx]]).astype(float)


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


def _find_stabilizers(fill, sil, res, stab_w):
    """Find stabilizers for each island (hole piece). Returns a list of (p, q) pixel pairs,
    where p sits on the island's edge and q is on the outer edge of the design."""
    outside = ~sil
    holes_region = sil & ~fill
    labels, count = ndimage.label(holes_region)
    if count == 0:
        return []
    near_outside = ndimage.binary_dilation(outside)

    dirs_deg = np.arange(0.0, 360.0, BRIDGE_ANGLE_STEP)
    dirs = np.column_stack([np.cos(np.radians(dirs_deg)), np.sin(np.radians(dirs_deg))])
    # Largest distance worth checking: the whole grid diagonal.
    max_len = 1.5 * fill.shape[0]
    step = 0.5                                  # pixels per sample along a ray
    ts = np.arange(0.0, max_len, step)
    half_w = stab_w / (2 * res)

    fill_f = fill.astype(np.float32)
    sil_f = sil.astype(np.float32)
    outside_f = outside.astype(np.float32)

    def sample(arr, rr, cc):
        return ndimage.map_coordinates(arr, [rr, cc], order=0, cval=0.0) > 0.5

    result = []
    for k in range(1, count + 1):
        island = labels == k
        # Islands touching the outside are not holes in the design, so skip them.
        if (island & near_outside).any():
            continue
        starts = _rim_starts(island, res)
        if starts.shape[0] == 0:
            continue

        candidates = []   # (length, direction angle, start, end)
        for s in starts:
            # Rays from this edge pixel, for every direction at once: (ndir, nt).
            rr = s[0] + np.outer(dirs[:, 1], ts)
            cc = s[1] + np.outer(dirs[:, 0], ts)
            in_fill = sample(fill_f, rr, cc)
            in_outside = sample(outside_f, rr, cc)

            # The ray must enter the fill almost at once (it starts on the hole's edge),
            # stay in the fill, and then leave the design through its outer edge.
            enter = np.argmax(in_fill, axis=1)
            has_enter = in_fill.any(axis=1) & (enter <= int(round(2 / step)))
            after = np.arange(ts.size)[None, :] >= enter[:, None]
            leave_mask = after & ~in_fill
            has_leave = leave_mask.any(axis=1)
            leave = np.where(has_leave, np.argmax(leave_mask, axis=1), ts.size - 1)
            # The first pixel out of the fill must be outside the design, not another hole.
            leave_is_outside = in_outside[np.arange(dirs.shape[0]), leave]
            ok = has_enter & has_leave & leave_is_outside
            if not ok.any():
                continue

            # Check the whole width of the bar: the offset lines must stay in the fill too.
            for i in np.nonzero(ok)[0]:
                # Check the bar's full width where it crosses the solid part. The ends sit
                # on the hole's edge and the outer edge, so skip the part right at each end.
                skip = int(np.ceil(2 * half_w / step))
                a_idx = enter[i] + skip
                b_idx = leave[i] - skip
                if b_idx <= a_idx:
                    continue
                seg = np.arange(a_idx, b_idx + 1)
                perp = np.array([-dirs[i, 1], dirs[i, 0]])
                good = True
                for side in (-half_w, half_w):
                    pr = s[0] + dirs[i, 1] * ts[seg] + perp[1] * side
                    pc = s[1] + dirs[i, 0] * ts[seg] + perp[0] * side
                    if not sample(fill_f, pr, pc).all():
                        good = False
                        break
                if not good:
                    continue
                length = ts[leave[i]] - ts[enter[i]]
                end = np.array([s[0] + dirs[i, 1] * ts[leave[i]], s[1] + dirs[i, 0] * ts[leave[i]]])
                candidates.append((length, dirs_deg[i], s, end))

        if not candidates:
            continue

        # Shortest stabilizers first, then take two that are well apart in angle.
        candidates.sort(key=lambda c: c[0])
        chosen = []
        for length, ang, s, end in candidates:
            if all(min(abs(ang - a) % 360.0, 360.0 - abs(ang - a) % 360.0) >= MIN_BRIDGE_SEPARATION
                   for a, _, _ in chosen):
                chosen.append((ang, s, end))
            if len(chosen) == 2:
                break
        for ang, s, end in chosen:
            result.append((s, end))
    return result


def _bar_mask(shape, p, q, half_w):
    """Pixels within half_w of the straight line from p to q."""
    rr, cc = np.mgrid[0:shape[0], 0:shape[1]]
    pr, pc = p
    qr, qc = q
    dr, dc = qr - pr, qc - pc
    L2 = dr * dr + dc * dc
    if L2 == 0:
        return np.zeros(shape, dtype=bool)
    t = np.clip(((rr - pr) * dr + (cc - pc) * dc) / L2, 0.0, 1.0)
    d2 = (rr - (pr + t * dr)) ** 2 + (cc - (pc + t * dc)) ** 2
    return d2 <= half_w * half_w


def build_cutter_stl(design_path, out_path, *, target_w=80.0, wall=1.2, edge=0.4,
                     blade_h=20.0, bevel_h=6.0, grip_h=5.0, grip_out=3.0,
                     stab_w=3.0, stab_h=2.0, extra_stabilizers=0, quality="standard", mirror=False):
    """Write the cookie cutter STL to out_path and return a dict describing it."""
    if os.path.splitext(design_path)[1].lower() != ".png":
        raise PlateError("The cookie cutter takes PNG designs for now.")
    res = RESOLUTIONS.get(quality)
    if res is None:
        raise PlateError("Quality must be quick or standard.")
    _check_options(target_w, wall, edge, blade_h, bevel_h, grip_h, grip_out,
                   stab_w, stab_h, res)

    # Grid: the design plus room for the grip's outward lip, with a little margin.
    half_mm = target_w / 2 + grip_out + 2.0
    n = int(np.ceil(2 * half_mm / res)) + 4
    sil, fill = press._design_masks(design_path, half_mm, target_w, res, n)

    # Distances in mm. Inside the design: from its edge inward. Outside: from its edge outward.
    din = ndimage.distance_transform_edt(fill) * res
    dout = ndimage.distance_transform_edt(~fill) * res

    total_h = blade_h + grip_h
    nz = int(np.ceil(total_h / res)) + 2
    if nz > MAX_VOXEL_LAYERS:
        raise PlateError("The cutter is too tall for this resolution.")

    # The blade band at each height: its thickness slants from `edge` to `wall` over bevel_h.
    def blade_thickness(z):
        if bevel_h <= 0:
            return wall
        if z < bevel_h:
            return edge + (wall - edge) * (z / bevel_h)
        return wall

    # Bridges: each one is a 2D bar, present only in the top part of the blade and grip.
    stab_pairs = _find_stabilizers(fill, sil, res, stab_w)
    stab_pairs += _find_chord_stabilizers(fill, res, stab_w, int(extra_stabilizers))
    stab2d = np.zeros((n, n), dtype=bool)
    half_w_px = stab_w / (2 * res) / 2 + 0.5
    for p, q in stab_pairs:
        stab2d |= _bar_mask((n, n), p, q, half_w_px)
    stab2d &= fill
    stab_z0 = blade_h - stab_h

    volume = np.zeros((n + 2, n + 2, nz + 2), dtype=np.float32)
    for k in range(nz):
        z = (k + 0.5) * res
        if z > total_h:
            break
        layer = np.zeros((n, n), dtype=bool)
        if z <= blade_h:
            layer |= fill & (din <= blade_thickness(z))
        else:
            layer |= (fill & (din <= wall)) | (~fill & (dout <= grip_out))
        if z >= stab_z0:
            layer |= stab2d
        volume[1:-1, 1:-1, k + 1] = layer

    if not volume.any():
        raise PlateError("The cutter came out empty.")

    verts, faces, _, _ = measure.marching_cubes(volume, level=0.5, spacing=(res, res, res))
    # verts are (row, col, z). Image rows run top to bottom, so y runs down the rows.
    tris = verts[faces]
    x = tris[..., 1] - (n / 2) * res
    y = -(tris[..., 0] - (n / 2) * res)
    z = tris[..., 2]
    tris = np.stack([x, y, z], axis=-1).astype(np.float32)

    if mirror:
        tris[..., 0] *= -1
        tris = tris[:, ::-1, :]

    # Make sure every triangle faces outward (positive signed volume).
    signed = np.einsum("ij,ij->i", tris[:, 0], np.cross(tris[:, 1], tris[:, 2])).sum()
    if signed < 0:
        tris = tris[:, ::-1, :]

    core.write_binary_stl(out_path, tris, name=os.path.basename(out_path))
    return {
        "triangles": int(len(tris)),
        "target_w": float(target_w),
        "height": float(total_h),
        "resolution_mm": float(res),
        "holes": int(ndimage.label(sil & ~fill)[1]),
        "stabilizers": len(stab_pairs),
    }


def output_name(design_name, *, target_w):
    base = os.path.splitext(os.path.basename(design_name))[0] or "design"
    return f"{base}_cutter_{int(round(target_w))}mm.stl"
