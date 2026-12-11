# Responsibility: THE edge_band TOOL ON A CFD MESH (AIVOL-10): smaller cells along a wall edge of a built flow mesh,
# in bands by distance from that edge - never a ball round a point. The edge is read from the mesh's own walls (where
# two boundary faces, one of them a wall, meet at more than EDGE_ANGLE); the part of it in the asked box is banded,
# or the whole of it followed until it turns a corner. The band at the edge is halved `levels` times, each band
# further out once less.
# Boundaries: pure Python on the mesh as read; the cells are made smaller by cfd_local_refine.local_refine (split in
# place or re-filled, every cell outside kept exactly, wall-layer cells never touched, undone unless checkMesh stays
# within limits). New wall points stay on the wall's flat faces: it does not sharpen a rounded edge. Never raises:
# unchanged + a plain reason.
# Collaborates with: engines/cfd_local_refine.py (local_refine, LocalResult, region_cells' "edge" region),
# engines/volume_ai_mesh.py (VolumeMesh, from_polymesh), engines/volume_ai_decide.py (the CFD menu's edge_band).
from __future__ import annotations

import logging
from pathlib import Path

import numpy as np

from meshpipeline.engines import cfd_local_refine as LR
from meshpipeline.engines.volume_ai_mesh import VolumeMesh, from_polymesh

logger = logging.getLogger(__name__)

RULE = "AIVOL-10"
#: two boundary faces whose normals differ by more than this (degrees) meet at an edge
EDGE_ANGLE = 30.0
#: an edge is followed on through a point where it turns by less than this (degrees); a sharper turn is a corner
TURN = 45.0
#: with no reach asked, each band is this many local cells wide (the wall's layer cells and the ring next to them
#: are never split, so a narrower band on a layered wall has nothing left to split)
BAND_CELLS = 3.0
#: bands at most (each one more halves the cells at the edge again: 8 times the cells)
MAX_LEVELS = 2
#: a run of edge in the box shorter than this share of the longest one there is left out (a stray step of the wall)
RUN_SHARE = 0.5
#: an edge is followed beyond the box for at most this many pieces
MAX_FOLLOW = 200_000


def wall_edges(v: VolumeMesh, angle: float = EDGE_ANGLE) -> tuple[np.ndarray, np.ndarray]:
    """The mesh's wall edges: (point pairs (E, 2), the two boundary faces at each (E, 2)). A wall edge is a mesh edge
    shared by two boundary faces, at least one a wall face, whose normals differ by more than `angle` degrees."""
    V, first, size = v.m["verts"], v.m["start"], v.m["size"]
    n_in = v.n_internal
    nf = len(size)
    if nf <= n_in:
        return np.zeros((0, 2), np.int64), np.zeros((0, 2), np.int64)
    wall = np.zeros(nf, bool)
    wall[v.wall_faces] = True
    s = size[n_in:].astype(np.int64)
    fid = np.repeat(np.arange(n_in, nf), s)
    idx = np.arange(int(first[n_in]), int(first[n_in]) + int(s.sum()))
    nxt = idx + 1
    nxt[np.cumsum(s) - 1] = first[n_in:]
    a, b = V[idx].astype(np.int64), V[nxt].astype(np.int64)
    lo, hi = np.minimum(a, b), np.maximum(a, b)
    key = lo * (int(V.max()) + 1) + hi
    order = np.argsort(key, kind="stable")
    key, fid, lo, hi = key[order], fid[order], lo[order], hi[order]
    pair = np.flatnonzero(key[1:] == key[:-1])
    f1, f2 = fid[pair], fid[pair + 1]
    A = v.face_geometry[1]
    n1 = A[f1] / np.maximum(np.linalg.norm(A[f1], axis=1), 1e-300)[:, None]
    n2 = A[f2] / np.maximum(np.linalg.norm(A[f2], axis=1), 1e-300)[:, None]
    sharp = (np.einsum("ij,ij->i", n1, n2) < np.cos(np.radians(angle))) & (wall[f1] | wall[f2])
    k = pair[sharp]
    return np.c_[lo[k], hi[k]], np.c_[f1[sharp], f2[sharp]]


def _runs(pairs: np.ndarray, n_points: int) -> np.ndarray:
    """Each piece's run: pieces joined end to end through shared points are one run."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    g = coo_matrix((np.ones(len(pairs)), (pairs[:, 0], pairs[:, 1])), shape=(n_points, n_points))
    return connected_components(g, directed=False)[1][pairs[:, 0]]


def follow(P: np.ndarray, pairs: np.ndarray, seed: np.ndarray, turn: float = TURN) -> np.ndarray:
    """The pieces of the seed's edge: from the seed pieces on through every shared point where the next piece turns
    by less than `turn` degrees (a ring comes back to itself; a corner stops it). Returns a mask over `pairs`."""
    took = np.zeros(len(pairs), bool)
    took[seed] = True
    at: dict[int, list[int]] = {}
    for i, (p, q) in enumerate(pairs.tolist()):
        at.setdefault(p, []).append(i)
        at.setdefault(q, []).append(i)
    cos_turn = np.cos(np.radians(turn))
    D = P[pairs[:, 1]] - P[pairs[:, 0]]
    D = D / np.maximum(np.linalg.norm(D, axis=1), 1e-300)[:, None]
    front = list(np.flatnonzero(took))
    n = len(front)
    while front and n < MAX_FOLLOW:
        i = front.pop()
        for end in (0, 1):
            p = int(pairs[i, end])
            out = D[i] if end == 1 else -D[i]                      # the way piece i leaves through p
            for j in at[p]:
                if took[j]:
                    continue
                on = D[j] if int(pairs[j, 0]) == p else -D[j]      # the way piece j goes on from p
                if float(out @ on) >= cos_turn:
                    took[j] = True
                    front.append(j)
                    n += 1
    return took


def edge_in(v: VolumeMesh, box, *, whole: bool = False) -> dict | None:
    """The wall edge that runs through `box` (mm): its pieces in the box - the longest run there and any at least
    RUN_SHARE as long - or, with `whole`, those runs followed beyond the box until they turn a corner. Returns
    {"segments": (n, 2, 3) mm, "length_mm", "h_mm": the cell size beside it, "whole": bool} or None (no edge there)."""
    pairs, faces = wall_edges(v)
    if not len(pairs):
        return None
    P = v.points
    lo, hi = (np.asarray(x, float) for x in box)
    mid = 0.5 * (P[pairs[:, 0]] + P[pairs[:, 1]])
    inside = np.flatnonzero(np.all((mid >= lo) & (mid <= hi), axis=1))
    if not len(inside):
        return None
    L = np.linalg.norm(P[pairs[:, 1]] - P[pairs[:, 0]], axis=1)
    run = _runs(pairs[inside], len(P))
    ids, inv = np.unique(run, return_inverse=True)
    length = np.bincount(inv, L[inside], minlength=len(ids))
    keep = inside[length[inv] >= RUN_SHARE * length.max()]
    if whole:
        keep = np.flatnonzero(follow(P, pairs, keep))
    own = v.m["owner"][faces[keep].ravel()]
    return {"segments": P[pairs[keep]], "length_mm": float(L[keep].sum()),
            "h_mm": float(np.median(v.cell_edge[own])), "whole": bool(whole), "pieces": int(len(keep))}


def plan_edge_band(v: VolumeMesh, region: dict, *, levels: int = 1, reach_mm: float | None = None,
                   whole_edge: bool = False) -> dict | None:
    """The bands for the wall edge through the region's box: {"edge": edge_in's, "bands": [{"reach_mm", "halved"}]
    from the edge outwards, "law": the same in words}. None when no wall edge runs through the box."""
    if "box" not in region:
        return None
    edge = edge_in(v, region["box"], whole=whole_edge)
    if edge is None:
        return None
    n = int(min(max(int(levels or 1), 1), MAX_LEVELS))
    reach = float(reach_mm) if reach_mm else BAND_CELLS * n * edge["h_mm"]
    bands = [{"reach_mm": reach * (k + 1) / n, "halved": n - k} for k in range(n)]
    law = ", ".join(f"cells within {b['reach_mm']:.3g} mm halved {b['halved']} time{'s' if b['halved'] > 1 else ''}"
                    for b in bands)
    return {"edge": edge, "bands": bands, "law": law}


def edge_band(case, region: dict, out_case, run, *, levels: int = 1, reach_mm: float | None = None,
              whole_edge: bool = False, unit_mm: float = 1000.0) -> LR.LocalResult:
    """The edge_band tool: the cells along the wall edge through `region` ({"box": mm}) of the mesh in `case` made
    smaller in bands by distance from that edge, into a copy at `out_case`. `run(cmd, case) -> (code, text)` runs an
    OpenFOAM command. A band that fails the keep rule is left out and the bands made before it stand. Never raises."""
    try:
        return _edge_band(Path(case), region, Path(out_case), run, levels=levels, reach_mm=reach_mm,
                          whole_edge=whole_edge, unit_mm=unit_mm)
    except Exception as exc:  # noqa: BLE001 - a local tool never ends a run
        logger.warning("edge_band failed", exc_info=True)
        return LR.LocalResult(ok=False, note=f"the edge band stopped: {exc}")


def _edge_band(case: Path, region: dict, out: Path, run, *, levels: int, reach_mm: float | None, whole_edge: bool,
               unit_mm: float) -> LR.LocalResult:
    v = from_polymesh(case, unit_mm=unit_mm)
    if v is None:
        return LR.LocalResult(ok=False, note="the mesh could not be read")
    v.kind = "cfd"
    plan = plan_edge_band(v, region, levels=levels, reach_mm=reach_mm, whole_edge=whole_edge)
    n_before = v.n_cells
    del v
    if plan is None:
        return LR.LocalResult(ok=False, cells_before=n_before, cells_after=n_before,
                              note="no wall edge runs through this section (no two wall faces there meet at more "
                                   f"than {EDGE_ANGLE:g} degrees): nothing changed. refine_box makes a region's "
                                   "cells smaller without an edge.")
    edge = plan["edge"]
    segs = np.asarray(edge["segments"]).tolist()
    where = (f"the wall edge through the section, followed to its ends ({edge['length_mm']:.4g} mm of edge)"
             if edge["whole"] else f"the {edge['length_mm']:.4g} mm of wall edge in the section")
    made: list[LR.LocalResult] = []
    cur, stopped = case, ""
    # the widest band first: each pass halves every cell within its reach, so the band at the edge is halved by all
    for k, band in enumerate(reversed(plan["bands"])):
        dst = out if k == 0 else Path(f"{out}_l{k + 1}")
        r = LR.local_refine(cur, {"edge": segs, "distance_mm": band["reach_mm"]}, dst, run, levels=1,
                            unit_mm=unit_mm)
        if not r.ok:
            stopped = r.note
            if not made:
                r.note = f"Bands along {where}: none made - {r.note}"
                return r
            break
        made.append(r)
        cur = Path(r.mesh)
    res = made[-1]
    first = made[0]
    got = plan["bands"][len(plan["bands"]) - len(made):]
    law = ", ".join(f"within {b['reach_mm']:.3g} mm halved {len(made) - i} time{'s' if len(made) - i > 1 else ''}"
                    for i, b in enumerate(got))
    res.checks_before = first.checks_before
    res.cells_before = first.cells_before
    res.inside_before = first.inside_before
    res.outside_before = first.outside_before
    res.touched = sum(r.touched for r in made)
    res.picked = sum(r.picked for r in made)
    res.outside_changed = sum(r.outside_changed for r in made)
    res.frozen_ok = all(r.frozen_ok for r in made)
    fb, fa = res.checks_before.get("failed"), res.checks_after.get("failed")
    res.note = (f"Bands along {where}: cells {law} ({res.cells_before} -> {res.cells_after} cells); the wall's "
                f"layer cells left as they are; checkMesh failed checks {fb} -> {fa}."
                + (f" The band at the edge was asked {len(plan['bands'])} times halved and is {len(made)}: the next "
                   f"pass was not kept ({stopped[:300]})" if stopped else ""))
    return res


__all__ = ["BAND_CELLS", "EDGE_ANGLE", "MAX_LEVELS", "RULE", "TURN", "edge_band", "edge_in", "follow",
           "plan_edge_band", "wall_edges"]
