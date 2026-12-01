# Responsibility: Measure how evenly a delivered flow mesh's cell size changes from one cell to the next, on the wall and through the volume, so a mesh of abrupt size jumps can never read as good (docs/RULES.md VER-26).
# Owns: the size-smoothness record (quality "size_smoothness") and its figures: the wall's size fronts across flat wall, and the volume's faces whose two cells differ by more than one octree level.
# Boundaries: pure numpy over an OpenFOAM polyMesh (engines/cfd_cell_measures reads it, held to its memory guard); it writes nothing and decides nothing - engines/verdict_limits holds the figure to its limit.
# Collaborates with: engines/cfd_cell_measures (read, volumes_and_centres, fits), engines/manifest (puts the record in the quality dict), engines/verdict_limits (the VER-2 row).
"""HOW EVEN THE CELL SIZE IS.

A flow mesh may change its cell size - a cut-cube mesher halves its cells one level at a time - but each change
should be where the part asks for it (an edge, a curve, a narrow gap) and graded (one level, then several cells
before the next). Nothing in angle or skewness sees a mesh whose wall is a patchwork of fine and coarse slabs with
stair-stepped borders that follow no feature: its cells are all good cubes. The row's figure sees it:

* PATCHWORK ON THE WALL (the VER-26 row): on the wall, each edge shared by two wall faces whose sizes (the square
  root of each face's area) differ by at least FRONT_RATIO is a size front, and one where the wall is flat there
  (the two faces' normals within FLAT_DEG) is a front across flat wall. A front within EXPLAIN_CELLS of its larger
  cell of a feature of the part - an edge where the wall turns by FEATURE_DEG or more, or the wall's rim where it
  meets an opening - is a band refined round that feature, as a graded mesh has. One farther from every feature
  follows nothing. The figure is the share of the wall's area within BAND_CELLS of their own size of such a front:
  a box of fine cells cut into a smooth pipe gives long fronts of it; a hex core wall, none.
* VOLUME JUMPS (the lab's, asked for with `volume`): the share of interior faces whose two cells differ in size (cube root of the
  volume ratio) by more than JUMP_RATIO, past one octree level (2). It is no row: a layer stack's last cell beside
  its core cell reads as a jump on a sound mesh (a 12-layer cfMesh reducer: 4.8% of its faces).
"""
from __future__ import annotations

import logging
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

RULE = "VER-26"
QUALITY_KEY = "size_smoothness"
#: two wall faces this many times apart in size make a front (one octree level is 2; a cut face scatters a level's
#: sizes by about a third either way)
FRONT_RATIO = 1.6
#: a front where the two faces' normals are within this many degrees of each other runs across flat wall
FLAT_DEG = 10.0
#: a wall face turned this much or more from a front's own wall, near it, is a feature the front may follow (an
#: edge, a fillet, a tight curve, the far side of a thin part)
FEATURE_DEG = 30.0
#: a front within this many of its larger cells of a feature follows that feature (a graded band round an edge)
EXPLAIN_CELLS = 8.0
#: the wall faces within this many of their own size of a front that follows no feature are its patchwork
BAND_CELLS = 3.0
#: an interior face whose two cells differ in size by more than this is a jump past one octree level
JUMP_RATIO = 2.5
#: VER-26's production limit: the most of the wall's area that may be patchwork. Calibrated on 55 board meshes (lab,
#: 1 Dec): every hex core, snappyHexMesh and cfMesh mesh read 0 to 1.4% (a hex core tet rocket 1.4%, a snappy thin
#: blade 0.09%); a cfMesh bend with three refinement boxes cut across it - the dev-areen elbow's look - read 13.4%
WALL_FRONT_LIMIT = 0.05


def _wall_rows(case: Path, skip=()) -> list[tuple[int, int]]:
    """(first face, count) of each wall patch of the case's polyMesh, the patches named in `skip` aside (a ground
    plane: a floor the mesher grades away from the body, never the part's own wall)."""
    from meshpipeline.engines.snappy.polymesh_surface import read_boundary_patches
    try:
        rows = read_boundary_patches(Path(case) / "constant" / "polyMesh")
    except OSError:
        return []
    out = {str(n) for n in skip or ()}
    return [(int(r["start_face"]), int(r["n_faces"])) for r in rows
            if r["type"] == "wall" and r["n_faces"] > 0 and r["name"] not in out]


def wall_faces(m: dict, rows: list[tuple[int, int]]) -> dict | None:
    """The wall faces of a mesh read by cfd_cell_measures.read: their ids, area vectors, centres and sizes (sqrt of
    area); the edges two of them share ({"a", "b"} face positions, "length", "mid"); and the midpoints of the wall's
    rim ("rim": edges one wall face has, where the wall meets an opening or another patch)."""
    from meshpipeline.engines import cfd_cell_measures as CM
    if not rows:
        return None
    ids = np.concatenate([np.arange(s, s + n, dtype=np.int64) for s, n in rows])
    P, V, first, size = m["points"], m["verts"], m["start"], m["size"]
    S = np.empty((len(ids), 3))
    C = np.empty((len(ids), 3))
    at = 0
    for s, n in rows:
        for f0 in range(s, s + n, CM.FACE_BLOCK):
            f1 = min(s + n, f0 + CM.FACE_BLOCK)
            Cf, Sf, _p, _f = CM._face_block(P, V, first, size, f0, f1)
            S[at + f0 - s: at + f1 - s] = Sf
            C[at + f0 - s: at + f1 - s] = Cf
        at += n
    area = np.linalg.norm(S, axis=1)
    # every wall face's edges, as (low vertex, high vertex) keys; an edge two wall faces share pairs them
    n_v = size[ids].astype(np.int64)
    starts = first[ids].astype(np.int64)
    pos = np.repeat(starts - np.cumsum(n_v) + n_v, n_v) + np.arange(int(n_v.sum()))
    v0 = V[pos].astype(np.int64)
    nxt = np.arange(len(pos)) + 1
    ends = np.cumsum(n_v) - 1
    nxt[ends] = ends - n_v + 1
    v1 = v0[nxt]
    face = np.repeat(np.arange(len(ids)), n_v)
    lo, hi = np.minimum(v0, v1), np.maximum(v0, v1)
    key = lo * (int(len(P)) + 1) + hi
    order = np.argsort(key, kind="stable")
    k = key[order]
    lo_s, hi_s = lo[order], hi[order]
    starts_k = np.flatnonzero(np.r_[True, k[1:] != k[:-1]])
    count = np.diff(np.r_[starts_k, len(k)])
    # an edge three or more wall faces share (a baffle's) is left out: only clean pairs; an edge of one is the rim
    pair = starts_k[count == 2]
    rim = starts_k[count == 1]
    a, b = face[order[pair]], face[order[pair + 1]]
    pa, pb = P[lo_s[pair]], P[hi_s[pair]]
    return {"ids": ids, "S": S, "centre": C, "area": area, "size": np.sqrt(area), "a": a, "b": b,
            "length": np.linalg.norm(pb - pa, axis=1), "mid": 0.5 * (pa + pb),
            "rim": 0.5 * (P[lo_s[rim]] + P[hi_s[rim]])}


def wall_fronts(w: dict, *, ratio: float = FRONT_RATIO, flat_deg: float = FLAT_DEG,
                feature_deg: float = FEATURE_DEG, explain_cells: float = EXPLAIN_CELLS,
                band_cells: float = BAND_CELLS) -> dict:
    """The wall's size fronts: "edge" the edges where two wall faces at least `ratio` apart in size meet on flat
    wall (normals within `flat_deg`); "lone" those of them with no feature of the part within `explain_cells` of the
    front's larger cell - no wall face there turned `feature_deg` or more from the front's own wall (an edge, a
    fillet, a tight curve, a thin part's other side) and no rim of the wall (where it meets an opening); "band" the
    wall faces within `band_cells` of their own size of a lone front (the patchwork the eye sees)."""
    from scipy.spatial import cKDTree
    a, b, s, S, area = w["a"], w["b"], w["size"], w["S"], w["area"]
    big = np.maximum(s[a], s[b])
    small = np.maximum(np.minimum(s[a], s[b]), 1e-300)
    N = S / np.maximum(area, 1e-300)[:, None]
    cos = np.einsum("ij,ij->i", N[a], N[b])
    flat = cos >= np.cos(np.radians(flat_deg))
    front = (big / small >= ratio) & flat
    lone = front.copy()
    at = np.flatnonzero(front)
    if len(at):
        reach = explain_cells * big[at]
        mid = w["mid"][at]
        if len(w["rim"]):
            d, _i = cKDTree(w["rim"]).query(mid, k=1)
            lone[at[d <= reach]] = False
        left = np.flatnonzero(lone[at])
        if len(left):
            # the front's own wall: the mean normal of its two faces; any face within reach turned past feature_deg
            # from it is a feature the front can follow
            nf = N[a[at[left]]] + N[b[at[left]]]
            nf /= np.maximum(np.linalg.norm(nf, axis=1), 1e-300)[:, None]
            near = cKDTree(w["centre"]).query_ball_point(mid[left], r=reach[left], return_sorted=False)
            bar = np.cos(np.radians(feature_deg))
            turned = np.fromiter((bool(len(ids)) and float((N[np.asarray(ids)] @ nf[i]).min()) < bar
                                  for i, ids in enumerate(near)), dtype=bool, count=len(left))
            lone[at[left[turned]]] = False
    band = np.zeros(len(s), dtype=bool)
    if lone.any():
        d, _i = cKDTree(w["mid"][lone]).query(w["centre"], k=1)
        band = d <= band_cells * s
    return {"edge": front, "lone": lone, "band": band}


def measure_read(m: dict, rows: list[tuple[int, int]], *, volume: bool = False) -> dict | None:
    """The record for a mesh already read (cfd_cell_measures.read) and its wall patches' (start, count) rows; with
    `volume`, the volume jumps too (the lab's figure: it costs the cell volumes, and decides nothing)."""
    out: dict = {"rule": RULE}
    if volume:
        from meshpipeline.engines import cfd_cell_measures as CM
        vol, _cc = CM.volumes_and_centres(m)
        own, nei = m["owner"], m["neighbour"]
        ni = len(nei)
        v = np.abs(vol)
        vo, vn = v[own[:ni]], v[nei]
        with np.errstate(divide="ignore", invalid="ignore"):
            r = np.cbrt(np.maximum(vo, vn) / np.maximum(np.minimum(vo, vn), 1e-300))
        r = r[np.isfinite(r)]
        out.update({"interior_faces": int(ni), "jump_ratio": JUMP_RATIO,
                    "volume_jump_share": float(f"{float((r > JUMP_RATIO).mean()) if len(r) else 0.0:.4g}"),
                    "volume_ratio_p999": float(f"{float(np.quantile(r, 0.999)) if len(r) else 1.0:.4g}")})
    w = wall_faces(m, rows)
    if w is not None and len(w["area"]):
        f = wall_fronts(w)
        A = float(w["area"].sum())
        out.update({"wall_faces": int(len(w["area"])), "front_ratio": FRONT_RATIO, "flat_deg": FLAT_DEG,
                    "feature_deg": FEATURE_DEG, "explain_cells": EXPLAIN_CELLS, "band_cells": BAND_CELLS,
                    "wall_front_edges": int(f["edge"].sum()), "wall_lone_edges": int(f["lone"].sum()),
                    "wall_lone_length_m": float(f"{float(w['length'][f['lone']].sum()):.4g}"),
                    "wall_area_m2": float(f"{A:.4g}"),
                    "wall_patch_share": float(f"{float(w['area'][f['band']].sum()) / max(A, 1e-300):.4g}")})
    return out


def measure(case, *, skip=(), volume: bool = False) -> dict | None:
    """The size-smoothness record of a case's single polyMesh, or None when it has none or it is past what
    cfd_cell_measures may read here (its RUN-17 guard). `skip`: wall patches left out of the wall figure (a ground
    plane); `volume` as in measure_read."""
    from meshpipeline.engines import cfd_cell_measures as CM
    case = Path(case)
    if not (case / "constant" / "polyMesh" / "owner").exists():
        return None
    c = CM.counts(case)
    if c is not None and not c.get("estimated") and c["cells"] > CM.MAX_CELLS:
        return None
    ok, why = CM.fits(case)
    if not ok:
        logger.warning("size smoothness: %s", why)
        return None
    rows = _wall_rows(case, skip)
    try:
        m = CM.read(case)
        if m is None or m["n_cells"] > CM.MAX_CELLS:
            return None
        return measure_read(m, rows, volume=volume)
    except Exception:  # noqa: BLE001 - unmeasured, never a failed run
        logger.warning("size smoothness: not measured", exc_info=True)
        return None


def front_share(quality) -> float | None:
    """The patchwork share of the wall a quality record carries (VER-26), or None when the mesh was not measured."""
    from collections.abc import Mapping
    rec = quality.get(QUALITY_KEY) if isinstance(quality, Mapping) else None
    v = rec.get("wall_patch_share") if isinstance(rec, Mapping) else None
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def words(share: float, limit: float) -> str:
    """VER-26's row in plain words, when the wall misses the limit."""
    return (f"On {100.0 * share:.0f}% of the wall the cell size jumps from one cell to the next where the wall is "
            f"flat - patches of small cells meet patches of much larger ones with no edge or curve of the part "
            f"there to call for it (we aim for at most {100.0 * limit:.0f}%)")


__all__ = ["FLAT_DEG", "FRONT_RATIO", "JUMP_RATIO", "QUALITY_KEY", "RULE", "WALL_FRONT_LIMIT", "front_share", "measure",
           "measure_read", "wall_faces", "wall_fronts", "words"]
