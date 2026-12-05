# Responsibility: For flow round a body (LAD-cfd-tmp63), a room inside the body that reaches the outside air only through
# openings narrower than OPENING_CELLS wall cells is not meshed: its cells are taken out of the built mesh, the cut faces
# join the wall, and the result says so with the openings' size.
# Owns: the voxel reading of the air round the wall (rooms behind narrow necks, never a thin slot without a room), the
# cells taken out (and any island of cells left cut off), and the record and words.
# Boundaries: runs on the delivered external mesh only; the cut is subsetMesh's; the wall surface is not changed. The
# wrap gate's WALL-tmp12 (pieces wholly inside another, cad/alpha_wrap/gate) is the wall-side rule for sealed pieces.
# Collaborates with: engines/bodyfit/runner.py (one call after the pick, then the cells are checked again).
from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import numpy as np

RULE = "LAD-cfd-tmp63"
#: the switch (on)
ENABLED = True
#: openings narrower than this many wall cells do not carry the flow into a room behind them (a few cells across an
#: opening do not resolve flow through it). Probed on the CAD at the run's wall cell (lab, 5 Dec): a hollow blade with
#: holes in its tip 8 rooms (4 cm3) at 2 cells, 11 (30 cm3) at 3; a hollow truck body 0 at 2, 1 (4 cm3) at 3; three
#: solid controls (a heat sink's fins, a manifold, a body model) none at 2 or 3
OPENING_CELLS = 3.0
#: the voxel edge, a share of the wall cell
VOXEL_SHARE = 0.5
#: never more voxels than this: the voxel is made coarser (the openings' bound is said with the voxel used)
VOXELS_MAX = 60_000_000
#: a room counts when its core (past the necks' closing) holds at least this many voxels
ROOM_MIN_VOXELS = 8


def _surface_voxels(tris: np.ndarray, lo: np.ndarray, h: float, shape: tuple) -> np.ndarray:
    """Voxels the wall triangles (n, 3, 3) pass through, sampled at h / 2 on every triangle."""
    S = np.zeros(shape, bool)
    a, b, c = tris[:, 0], tris[:, 1], tris[:, 2]
    L = np.max(np.stack([np.linalg.norm(b - a, axis=1), np.linalg.norm(c - b, axis=1), np.linalg.norm(a - c, axis=1)]),
               axis=0)
    n = np.maximum(1, np.ceil(L / (0.5 * h))).astype(np.int64)
    for k in np.unique(n):
        sel = n == k
        u, v = np.meshgrid(np.arange(k + 1), np.arange(k + 1), indexing="ij")
        keep = (u + v) <= k
        u, v = u[keep] / k, v[keep] / k
        p = (a[sel, None, :] * (1 - u - v)[None, :, None] + b[sel, None, :] * u[None, :, None]
             + c[sel, None, :] * v[None, :, None]).reshape(-1, 3)
        ijk = np.clip(np.floor((p - lo) / h).astype(np.int64), 0, np.array(shape) - 1)
        S[ijk[:, 0], ijk[:, 1], ijk[:, 2]] = True
    return S


def sealed_width_mm(wrap_rec: dict | None) -> float | None:
    """The width under which an opening does not let the flow in, on a wrapped wall: the wrap's sealed gap (its stage
    record's "sealed_gap_mm", 2 x the wrap size; the smallest-gap step's when it held finer); None when not wrapped.
    The same reading as the wall stage's cad/alpha_wrap/enclosed.sealed_width_mm (to be joined there at merge), so the
    wall and the fill agree on what the flow reaches."""
    if not isinstance(wrap_rec, dict):
        return None
    g = wrap_rec.get("gap")
    gap: dict = g if isinstance(g, dict) else {}
    for v in (gap.get("sealed_gap_mm"), wrap_rec.get("sealed_gap_mm")):
        if v is not None and float(v) > 0:
            return float(v)
    return None


def rooms(tris_mm: np.ndarray, wall_mm: float, floor: tuple | None = None, opening_mm: float | None = None) -> dict:
    """The voxel reading: {"h", "lo", "enclosed" (bool grid), "rooms", "opening_mm", "volume_mm3"}. `floor`: (axis, mm,
    up) of a body on the ground - the floor is a wall too, and nothing under it is air. `opening_mm`: the width under
    which an opening lets no flow in (a wrapped wall's sealed width); else OPENING_CELLS wall cells."""
    from scipy import ndimage
    lo0, hi0 = tris_mm.reshape(-1, 3).min(0), tris_mm.reshape(-1, 3).max(0)
    r_mm = 0.5 * (float(opening_mm) if opening_mm else OPENING_CELLS * wall_mm)
    # at least four voxels across the closing radius (the wall's own voxels eat about one a side), never coarser than
    # half the wall cell
    h = min(VOXEL_SHARE * wall_mm, 0.25 * r_mm)
    while True:
        pad = r_mm + 3 * h
        lo, hi = lo0 - pad, hi0 + pad
        shape = tuple(int(x) for x in np.ceil((hi - lo) / h) + 1)
        if int(np.prod(shape)) <= VOXELS_MAX:
            break
        h *= 1.26
    S = _surface_voxels(tris_mm, lo, h, shape)
    if floor is not None:
        ax, at, up = int(floor[0]), float(floor[1]), int(floor[2])
        k = int(np.clip(np.floor((at - lo[ax]) / h), 0, shape[ax] - 1))
        sl: list = [slice(None)] * 3
        sl[ax] = slice(0, k + 1) if up > 0 else slice(k, None)
        S[tuple(sl)] = True
    r = max(1, int(round(r_mm / h)))
    ball = ndimage.generate_binary_structure(3, 1)
    D = ndimage.binary_dilation(S, ball, iterations=r)
    lab0, _n0 = ndimage.label(~S)
    border = np.unique(np.concatenate([lab0[0].ravel(), lab0[-1].ravel(), lab0[:, 0].ravel(), lab0[:, -1].ravel(),
                                       lab0[:, :, 0].ravel(), lab0[:, :, -1].ravel()]))
    A0 = np.isin(lab0, border[border > 0])
    lab1, n1 = ndimage.label(~D)
    b1 = np.unique(np.concatenate([lab1[0].ravel(), lab1[-1].ravel(), lab1[:, 0].ravel(), lab1[:, -1].ravel(),
                                   lab1[:, :, 0].ravel(), lab1[:, :, -1].ravel()]))
    outside1 = np.isin(lab1, b1[b1 > 0])
    # a room: a core of air the necks' closing left apart from the outside, inside the air the outside reaches
    sizes = np.bincount(lab1.ravel(), minlength=n1 + 1)
    in_air = np.bincount(lab1[A0].ravel(), minlength=n1 + 1) > 0
    outer = set(b1.tolist())
    room_ids = [i for i in range(1, n1 + 1) if i not in outer and in_air[i] and sizes[i] >= ROOM_MIN_VOXELS]
    out = {"h": h, "lo": lo, "rooms": len(room_ids), "opening_mm": round(2 * r * h, 3), "enclosed": None,
           "volume_mm3": 0.0}
    if not room_ids:
        return out
    R = np.isin(lab1, room_ids)
    grow_room = ndimage.binary_dilation(R, ball, iterations=r + 1)
    grow_out = ndimage.binary_dilation(outside1, ball, iterations=r + 1)
    E = A0 & grow_room & ~grow_out
    out.update(enclosed=E, volume_mm3=round(float(E.sum()) * h ** 3, 1))
    return out


def leave_out(ws: Path, spec: dict, *, foam: Callable, bashrc: str, deadline: float,
              wrap_rec: dict | None = None) -> dict:
    """LAD-cfd-tmp63 on the built external mesh in constant/polyMesh: the cells of rooms behind narrow openings taken
    out (and islands cut off by it), the cut faces made wall. Returns the record ({"changed": False, ...} when nothing
    was taken out)."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    from meshpipeline.engines import cfd_cell_measures as CM
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    from meshpipeline.engines.bodyfit import hexcore_block as HB
    t0 = time.monotonic()
    rec: dict = {"rule": RULE, "changed": False, "opening_cells": OPENING_CELLS}
    V, T = BM._read_wall(ws)
    wall_mm = float(spec["wall_m"]) * BM.MM
    sealed = sealed_width_mm(wrap_rec) if spec.get("wrapped") else None
    got = rooms(V[T], wall_mm, BM.floor_mm(spec) if spec.get("ground") else None, sealed)
    rec.update(rooms=got["rooms"], opening_mm=got["opening_mm"], voxel_mm=round(got["h"], 4),
               width_from="the wrap's sealed width" if sealed else f"{OPENING_CELLS:g} wall cells")
    if got["enclosed"] is None:
        rec["seconds"] = round(time.monotonic() - t0, 1)
        return rec
    m = CM.read(ws)
    if m is None:
        rec["why"] = "the mesh could not be read"
        return rec
    centre, _edge = HB.cell_boxes(m)
    c = centre * BM.MM
    E = got["enclosed"]
    ijk = np.floor((c - got["lo"]) / got["h"]).astype(np.int64)
    ok = ((ijk >= 0) & (ijk < np.array(E.shape))).all(axis=1)
    out = np.zeros(len(c), bool)
    out[ok] = E[ijk[ok, 0], ijk[ok, 1], ijk[ok, 2]]
    if not out.any():
        rec["seconds"] = round(time.monotonic() - t0, 1)
        return rec
    # the kept cells' islands: only the part joined to the far field stays (a layer of cells along a room's wall would
    # otherwise stand alone)
    own, nei, nc = m["owner"], m["neighbour"], int(m["n_cells"])
    a_, b_ = own[:len(nei)], nei
    both = ~out[a_] & ~out[b_]
    g = coo_matrix((np.ones(int(both.sum())), (a_[both], b_[both])), shape=(nc, nc))
    ncomp, lab = connected_components(g, directed=False)
    pm = ws / "constant" / "polyMesh"
    far = [p for p in HB.read_boundary(pm) if p["name"] != spec["wall_name"] and p["nFaces"]]
    far_cells = np.unique(np.concatenate([own[p["startFace"]:p["startFace"] + p["nFaces"]] for p in far])) if far else []
    keep_lab = np.unique(lab[np.asarray(far_cells, np.int64)][~out[np.asarray(far_cells, np.int64)]]) if len(far_cells) else []
    keep = ~out & np.isin(lab, keep_lab)
    rec.update(cells_out=int((~keep).sum()), cells_in_rooms=int(out.sum()), islands_out=int((~keep & ~out).sum()),
               volume_mm3=got["volume_mm3"])
    HB.write_cell_set(pm, "enclosed_keep", np.flatnonzero(keep))
    rc = foam(ws, f"subsetMesh enclosed_keep -patch {spec['wall_name']} -overwrite", "log.subsetMesh.enclosed",
              bashrc=bashrc, timeout=deadline - time.monotonic())
    import shutil
    shutil.rmtree(pm / "sets", ignore_errors=True)
    if rc != 0:
        rec["why"] = f"the cut stopped (exit {rc})"
        return rec
    rec["changed"] = True
    rec["words"] = words(rec)
    rec["seconds"] = round(time.monotonic() - t0, 1)
    return rec


def words(rec: dict) -> str:
    """LAD-cfd-tmp63 in plain words (beside the wall stage's enclosed_words, in its shape)."""
    n = int((rec or {}).get("rooms") or 0)
    if not n:
        return ""
    return (f"{n} space{'s' if n != 1 else ''} inside the body, reached only through openings narrower than "
            f"{float(rec['opening_mm']):.3g} mm, {'were' if n != 1 else 'was'} left out of the mesh; the flow cannot "
            f"get in.")


__all__ = ["OPENING_CELLS", "RULE", "leave_out", "rooms", "sealed_width_mm", "words"]
