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
from scipy import ndimage, sparse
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
SDF_SMOOTH_PX = 1.5        # smoothing of the distance fields, in pixels
TAUBIN_ITERATIONS = 20   # smoothing passes on the cutter surface
BEVEL_CURVE = 1.0          # straight bevel, like the OpenSCAD reference (1 = linear)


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


def _project_to_surface(verts, volume, res, pad, steps=6):
    """Move each mesh vertex onto the exact zero level of the smooth distance field.

    Marching cubes puts vertices on grid edges, which is where the stepping comes from. The
    field itself is smooth, so sliding each vertex along its gradient onto the zero level
    gives a smooth surface. Triangles and the mesh's topology don't change.
    """
    grid = [np.arange(volume.shape[k]) for k in range(3)]
    grads = np.gradient(volume, res, edge_order=2)
    # verts are in mm measured from the padded grid's corner minus pad, so convert back.
    idx = (verts + pad * res) / res
    x = verts.astype(float).copy()

    def sample(arr, pts_idx):
        return ndimage.map_coordinates(arr, pts_idx.T, order=3, mode="nearest")

    for _ in range(steps):
        f = sample(volume, idx)
        g = np.stack([sample(gr, idx) for gr in grads], axis=1)
        g2 = np.einsum("ij,ij->i", g, g) + 1e-12
        move = (f / g2)[:, None] * g
        x = x - move * res
        idx = (x + pad * res) / res
    return x


def _taubin_smooth(verts, faces, iterations, lam=0.5, mu=-0.53):
    """Smooth the mesh so the voxel steps flatten out. Taubin smoothing shrinks it very
    little, so the cutter keeps its size and its cut edges."""
    n = len(verts)
    rows = np.concatenate([faces[:, 0], faces[:, 1], faces[:, 2], faces[:, 1], faces[:, 2], faces[:, 0]])
    cols = np.concatenate([faces[:, 1], faces[:, 2], faces[:, 0], faces[:, 0], faces[:, 1], faces[:, 2]])
    adj = sparse.csr_matrix((np.ones(len(rows)), (rows, cols)), shape=(n, n))
    adj.data[:] = 1.0
    deg = np.asarray(adj.sum(axis=1)).ravel()
    deg[deg == 0] = 1.0
    x = verts.astype(float)
    for _ in range(iterations):
        for step in (lam, mu):
            lap = (adj @ x) / deg[:, None] - x
            x = x + step * lap
    return x


def _signed_distance(mask, res):
    """Signed distance in mm: positive inside the mask, negative outside."""
    inside = ndimage.distance_transform_edt(mask)
    outside = ndimage.distance_transform_edt(~mask)
    return (inside - outside) * res


def _blade_thickness(z, edge, wall, bevel_h):
    """Thickness of the blade wall at height z. It starts at `edge` at the sharp bottom and
    rises along a curve to `wall`, so the bevel runs smoothly into the cutting edge."""
    if bevel_h <= 0 or z >= bevel_h:
        return wall
    t = max(0.0, z / bevel_h)
    return edge + (wall - edge) * t ** BEVEL_CURVE


def _bar_sdf(shape, p, q, half_w):
    """Signed distance (mm-ish, in pixels) to the bar from p to q. Negative inside."""
    rr, cc = np.mgrid[0:shape[0], 0:shape[1]].astype(float)
    pr, pc = p
    qr, qc = q
    dr, dc = qr - pr, qc - pc
    L2 = dr * dr + dc * dc
    t = np.clip(((rr - pr) * dr + (cc - pc) * dc) / max(L2, 1e-9), 0.0, 1.0)
    d = np.sqrt((rr - (pr + t * dr)) ** 2 + (cc - (pc + t * dc)) ** 2)
    return d - half_w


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

    # Smooth signed distances, in mm. d_fill is positive inside the design's cut lines
    # (outline and hole edges). d_sil is positive inside the whole outline, holes included.
    d_fill = ndimage.gaussian_filter(_signed_distance(fill, res), sigma=SDF_SMOOTH_PX)
    d_sil = ndimage.gaussian_filter(_signed_distance(sil, res), sigma=SDF_SMOOTH_PX)

    total_h = blade_h + grip_h
    nz = int(np.ceil(total_h / res)) + 2
    if nz > MAX_VOXEL_LAYERS:
        raise PlateError("The cutter is too tall for this resolution.")

    # Stabilizers: one straight bar per hole (through it, out both sides), plus any extras.
    labels, count = ndimage.label(sil & ~fill)
    near_outside = ndimage.binary_dilation(~sil)
    stab_pairs = []
    for k in range(1, count + 1):
        island = labels == k
        if (island & near_outside).any():
            continue          # a notch open to the outside is not a hole
        pq = _island_chord(sil, labels, k, res, stab_w)
        if pq is not None:
            stab_pairs.append(pq)
    stab_pairs += _find_chord_stabilizers(fill, res, stab_w, int(extra_stabilizers))

    # Each stabilizer is a bar in the top stab_h of the blade and grip. Its distance field
    # is smooth, so the marching cubes surface comes out smooth too.
    stab_z0 = blade_h - stab_h
    stab_sdf = np.full((n, n), np.inf, dtype=np.float32)
    for p, q in stab_pairs:
        stab_sdf = np.minimum(stab_sdf, _bar_sdf((n, n), p, q, stab_w / (2 * res)) * res)

    pad = 2
    volume = np.full((n + 2 * pad, n + 2 * pad, nz + 2 * pad), 1.0, dtype=np.float32)
    for k in range(nz):
        z = k * res
        if z > total_h:
            break
        # Blade band: the inner wall stays at `wall` from the cut line. The outer wall
        # bevels in toward the bottom, so the sharp cutting edge is on the inside.
        t = _blade_thickness(min(z, blade_h), edge, wall, bevel_h)
        band = np.maximum((wall - t) - d_fill, d_fill - wall)
        if z <= blade_h:
            layer = band
        else:
            # Grip: the same wall band, plus a lip that only sticks out past the outline.
            lip = np.maximum(d_sil, -d_sil - grip_out)
            layer = np.minimum(np.maximum(-d_fill, d_fill - wall), lip)
        if stab_pairs and z >= stab_z0:
            # Only inside the top stab_h: below stab_z0 the bar is cut off by the height term.
            layer = np.minimum(layer, np.maximum(stab_sdf, stab_z0 - z))
        volume[pad:-pad, pad:-pad, k + pad] = layer

    if not (volume < 0).any():
        raise PlateError("The cutter came out empty.")

    # Nudge the level off exact zeros, so marching cubes never meets a corner exactly on the
    # surface (that makes degenerate triangles and open edges).
    volume += 1e-4
    verts, faces, _, _ = measure.marching_cubes(volume, level=0.0, spacing=(res, res, res))
    verts = verts - pad * res
    verts = _project_to_surface(verts, volume, res, pad)
    verts = _taubin_smooth(verts, faces, TAUBIN_ITERATIONS)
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
        "holes": int(count),
        "stabilizers": len(stab_pairs),
    }


def output_name(design_name, *, target_w):
    base = os.path.splitext(os.path.basename(design_name))[0] or "design"
    return f"{base}_cutter_{int(round(target_w))}mm.stl"
