# Responsibility: LAD-cfd-tmp95 (placeholder id) - bring the few worst faces of a hex core's tetrahedral band under the
# non-orthogonality limit the user asked (say 65 degrees) by moving only the band's own inner points, touching nothing
# else.
# Owns: which points may move (those that belong solely to tetrahedra and lie on no boundary patch), the local search
# that moves them, the guards a move must pass (every cell the right way out and not squashed, no face round it more
# out of square than max(it was, the limit), no face more skewed than max(it was, 4)), the sweeps and their stall, the
# record (faces over before/after, worst before/after, points moved, and for every face left over: where, which two
# cells, why), and writing the points back in the file's own format.
# Boundaries: rewrites constant/polyMesh/points only (faces, cells and patches never change), through a temp file
# replaced in one step; never raises - a mend that cannot run or fails leaves the mesh exactly as it was and says why.
# Pure numpy: the same mesh in gives the same mesh out. Decides nothing about routes (the caller wires it in).
# Collaborates with: engines/cfd_cell_measures.py (the polyMesh reader, cell kinds, volumes and centres),
# engines/bodyfit/skew_mend.py (Patch: the local checkMesh measure over a batch of point moves).
"""LAD-cfd-tmp95, THE WORST BAND FACES SQUARED WHERE THEY ARE.

Lab (OpenFOAM v2412, hex core with cubes, five built meshes: two wings, a car body, a missile, a formula wing): the
mesh's worst non-orthogonality is 67.6-69.9 degrees and in every case it sits between two band tetrahedra (the band
between the prism layer top and the cube join). By kind: cubes <= 26.3, prisms <= 63.3, join polyhedra <= 41.1, band
tetrahedra 67.6-69.9. Only 20-65 cells per mesh are past 65 degrees, in pairs sharing one internal face. A user who asks
for "non-orthogonality under 65" is served by a small local mend there, not a rebuild:

* the points that may move are the band's inner points: every cell round them a tetrahedron, and on no boundary patch.
  A point on the layer top (it touches a prism), on the join (a polyhedron, a cube or a pyramid) or on a patch is
  pinned, so the layers, the cubes and the walls keep exactly their shape;
* round each face past the limit, the free corners of its two cells (then of the next ring of cells) are moved by a
  deterministic pattern search: one point a step along an axis, the best step of all kept, halved when none helps. A
  move is kept only when the non-orthogonality past the aim (AIM_MARGIN under the limit) round the spot goes down and
  every guard holds: every cell touching a moved point keeps its face pyramids the right way out and at least
  MIN_VOLUME_SHARE of its old volume, no face there rises past max(its old non-orthogonality, the limit) or past
  max(its old skewness, SKEW_CEIL);
* sweeps over the faces still past the limit repeat while a sweep lowers them (no clock): they end when no face is past
  the limit or when a sweep moved nothing (a stall);
* the whole mesh is measured again before anything is written: if a face anywhere is worse than the mend allows, or a
  cell is under its volume share, nothing is written. The points file is written to a temp file in the same folder
  (ascii or binary as it was, the FoamFile header and every unmoved point byte for byte as they were), read back and
  checked, then put in place in one step;
* each face left past the limit is listed with its centre (mm), its two cells' kinds and why: no free point (its
  cells' corners all pinned - so many on the layer top, so many on the join, so many on a patch) or the free points
  could not lower it without breaking a guard (which guard stopped the best moves) or no move lowers it.
"""
from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

RULE = "LAD-cfd-tmp95"
#: no face round a moved point becomes more skewed than max(it was, this): checkMesh's own "highly skew" line
SKEW_CEIL = 4.0
#: a cell touching a moved point keeps at least this share of its old volume
MIN_VOLUME_SHARE = 0.5
#: the search aims this many degrees under the limit, so a face just squared is not back past it by rounding
AIM_MARGIN = 0.5
#: rings of cells round a bad face whose free points may move (1: the face's own two cells, 2: and the cells round them)
RINGS = 2
#: the first step, as a share of the spot's smallest cell size; halved until under STEP_END of the first step
STEP_START = 0.25
STEP_END = 1.0 / 256.0
#: the most moves one spot's search keeps per ring
MAX_MOVES = 96
#: the most sweeps over the faces still past the limit (a safety net; a sweep that moves nothing ends them sooner)
MAX_SWEEPS = 12
#: candidate moves are measured together, up to this many face corners a batch
CHUNK_VERTS = 400_000
#: the most faces left past the limit the record lists one by one
LEFT_MAX = 80

KIND_NAMES = ("hexahedron", "prism", "tetrahedron", "pyramid", "polyhedron")
#: why a point is pinned, as bits
PIN_PATCH, PIN_PRISM, PIN_JOIN = 1, 2, 4
_EPS_DEG = 1e-7
_EPS_SKEW = 1e-9
_DIRS = np.array([[1.0, 0, 0], [-1.0, 0, 0], [0, 1.0, 0], [0, -1.0, 0], [0, 0, 1.0], [0, 0, -1.0]])
_LIST_ASCII = re.compile(rb"\n\s*(\d+)\s*\n\s*\(")
_LIST_BINARY = re.compile(rb"\n\s*(\d+)\s*\n?\s*\(")
_GUARDS = ("inverted", "volume", "non_ortho", "skewness")


# #
# the mesh as a whole: every internal face's non-orthogonality, which points may move
# #

def face_non_ortho(m: dict, X: np.ndarray, cc: np.ndarray) -> np.ndarray:
    """checkMesh's non-orthogonality (degrees) of every internal face with points X and cell centres cc, a block of
    faces at a time."""
    from meshpipeline.engines import cfd_cell_measures as CM
    own, nei = m["owner"], m["neighbour"]
    ni = len(nei)
    out = np.zeros(ni)
    for f0, f1 in CM._blocks(ni):
        _cf, Sf, _p, _f = CM._face_block(X, m["verts"], m["start"], m["size"], f0, f1)
        d = cc[nei[f0:f1]] - cc[own[f0:f1]]
        with np.errstate(divide="ignore", invalid="ignore"):
            cos = np.einsum("ij,ij->i", Sf, d) / (np.linalg.norm(Sf, axis=1) * np.linalg.norm(d, axis=1))
        out[f0:f1] = np.degrees(np.arccos(np.clip(np.nan_to_num(cos, nan=1.0), -1.0, 1.0)))
    return out


def pin_bits(m: dict, kind: np.ndarray) -> np.ndarray:
    """Each point's pin bits: PIN_PATCH on a boundary face, PIN_PRISM on a prism (the layer top), PIN_JOIN on a
    polyhedron, a cube or a pyramid (the join). 0: every cell round it a tetrahedron, off every patch - free."""
    own, nei, size = m["owner"], m["neighbour"], m["size"].astype(np.int64)
    ni, nf = len(nei), len(size)
    k_o = kind[own]
    k_n = np.full(nf, 2, np.int64)
    k_n[:ni] = kind[nei]
    bits = np.zeros(len(m["points"]), np.uint8)
    face_masks = (
        (PIN_PATCH, np.arange(nf) >= ni),
        (PIN_PRISM, (k_o == 1) | (k_n == 1)),
        (PIN_JOIN, np.isin(k_o, (0, 3, 4)) | np.isin(k_n, (0, 3, 4))),
    )
    for bit, fm in face_masks:
        if fm.any():
            bits[m["verts"][np.repeat(fm, size)].astype(np.int64)] |= bit
    return bits


def _cells_touching(m: dict, pts: np.ndarray) -> np.ndarray:
    """Every cell with a corner among `pts` (one pass over the whole mesh)."""
    on = np.zeros(len(m["points"]), bool)
    on[pts] = True
    hit = np.logical_or.reduceat(on[m["verts"]], m["start"].astype(np.int64))
    ni = len(m["neighbour"])
    return np.unique(np.concatenate([m["owner"][hit], m["neighbour"][hit[:ni]]]).astype(np.int64))


def _faces_of_cells_global(m: dict, cells: np.ndarray) -> np.ndarray:
    on = np.zeros(int(m["n_cells"]), bool)
    on[cells] = True
    ni = len(m["neighbour"])
    hit = on[m["owner"]]
    hit[:ni] |= on[m["neighbour"]]
    return np.flatnonzero(hit)


def sub_mesh(m: dict, faces: np.ndarray, X: np.ndarray | None = None) -> dict:
    """The mesh cut down to the given faces (ascending, internal ones first as in m), same cell and point numbers:
    what is measured on it is right for every cell whose faces are all among them (LAD-cfd-tmp96: a local rework
    measures its area, not the whole mesh)."""
    faces = np.asarray(faces, np.int64)
    size = m["size"][faces].astype(np.int64)
    start = m["start"][faces].astype(np.int64)
    loc = np.arange(int(size.sum())) - np.repeat(np.cumsum(size) - size, size)
    ni = len(m["neighbour"])
    return {**m, "points": m["points"] if X is None else X, "owner": m["owner"][faces],
            "neighbour": m["neighbour"][faces[faces < ni]], "start": np.cumsum(size) - size, "size": size,
            "verts": m["verts"][np.repeat(start, size) + loc]}


def grow_cells(m: dict, cells: np.ndarray, rings: int) -> np.ndarray:
    """The cells within `rings` rings (by shared points) of the given ones, them included."""
    cells = np.unique(np.asarray(cells, np.int64))
    for _ in range(int(rings)):
        cells = _cells_touching(m, _points_of_faces(m, _faces_of_cells_global(m, cells)))
    return cells


def measure_cells(m: dict, X: np.ndarray, cells: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(volumes, centres) as cfd_cell_measures.volumes_and_centres gives them, right on `cells` (0 elsewhere)."""
    from meshpipeline.engines import cfd_cell_measures as CM
    return CM.volumes_and_centres(sub_mesh(m, _faces_of_cells_global(m, cells), X))


def non_ortho_faces(m: dict, X: np.ndarray, cc: np.ndarray, faces: np.ndarray) -> np.ndarray:
    """face_non_ortho of the given internal faces only (in their order: ascending)."""
    faces = np.asarray(faces, np.int64)
    if not len(faces):
        return np.zeros(0)
    return face_non_ortho(sub_mesh(m, faces, X), X, cc)


def _points_of_faces(m: dict, faces: np.ndarray) -> np.ndarray:
    faces = np.asarray(faces, np.int64)
    size = m["size"][faces].astype(np.int64)
    start = m["start"][faces].astype(np.int64)
    loc = np.arange(int(size.sum())) - np.repeat(np.cumsum(size) - size, size)
    return np.unique(m["verts"][np.repeat(start, size) + loc].astype(np.int64))


class Region:
    """The cells within `rings` rings of the bad faces, with their faces and local lookups (point -> faces, cell ->
    faces) built once, so a spot's search never walks the whole mesh."""

    def __init__(self, m: dict, bad: np.ndarray, rings: int):
        self.m = m
        ni = len(m["neighbour"])
        cells = np.unique(np.concatenate([m["owner"][bad], m["neighbour"][bad]]).astype(np.int64))
        for _ in range(rings):
            cells = _cells_touching(m, _points_of_faces(m, _faces_of_cells_global(m, cells)))
        self.cells = cells
        f = _faces_of_cells_global(m, cells)
        size = m["size"][f].astype(np.int64)
        start = m["start"][f].astype(np.int64)
        loc = np.arange(int(size.sum())) - np.repeat(np.cumsum(size) - size, size)
        pv = m["verts"][np.repeat(start, size) + loc].astype(np.int64)
        self.pkeys, self.p_faces, self.p_ptr = self._csr(pv, np.repeat(f, size))
        inner = f < ni
        ck = np.concatenate([m["owner"][f].astype(np.int64), m["neighbour"][f[inner]].astype(np.int64)])
        self.ckeys, self.c_faces, self.c_ptr = self._csr(ck, np.concatenate([f, f[inner]]))

    @staticmethod
    def _csr(keys: np.ndarray, vals: np.ndarray):
        order = np.lexsort((vals, keys))
        k, v = keys[order], vals[order]
        uk, first = np.unique(k, return_index=True)
        return uk, v, np.append(first, len(k)).astype(np.int64)

    @staticmethod
    def _get(ukeys, vals, ptr, ids) -> np.ndarray:
        ids = np.asarray(ids, np.int64)
        if not len(ukeys) or not len(ids):
            return np.zeros(0, np.int64)
        pos = np.searchsorted(ukeys, ids)
        pos = pos[(pos < len(ukeys)) & (ukeys[np.minimum(pos, len(ukeys) - 1)] == ids)]
        a, b = ptr[pos], ptr[pos + 1]
        n = b - a
        loc = np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
        return np.unique(vals[np.repeat(a, n) + loc])

    def faces_of_points(self, pts) -> np.ndarray:
        return self._get(self.pkeys, self.p_faces, self.p_ptr, pts)

    def faces_of_cells(self, cells) -> np.ndarray:
        return self._get(self.ckeys, self.c_faces, self.c_ptr, cells)

    def cells_of_faces(self, faces) -> np.ndarray:
        m, ni = self.m, len(self.m["neighbour"])
        faces = np.asarray(faces, np.int64)
        return np.unique(np.concatenate([m["owner"][faces], m["neighbour"][faces[faces < ni]]]).astype(np.int64))

    def cells_of_points(self, pts) -> np.ndarray:
        return self.cells_of_faces(self.faces_of_points(pts))

    def points_of_cells(self, cells) -> np.ndarray:
        return _points_of_faces(self.m, self.faces_of_cells(cells))

    def ring_cells(self, face: int, ring: int) -> np.ndarray:
        """The face's two cells (ring 1) and the cells sharing a corner with them (each further ring)."""
        cells = self.cells_of_faces(np.array([face], np.int64))
        for _ in range(ring - 1):
            cells = self.cells_of_points(self.points_of_cells(cells))
        return cells


# #
# the search round one face
# #

def _score(no: np.ndarray, aim: float) -> float:
    over = np.maximum(no - aim, 0.0)
    return float(np.sum(over * over))


def search(patch, X: np.ndarray, movable: np.ndarray, *, limit: float, vol_floor: np.ndarray | None = None,
           no_cap: np.ndarray | None = None, skew_cap: np.ndarray | None = None,
           only: np.ndarray | None = None) -> tuple[np.ndarray, dict, int, dict]:
    """The pattern search on the local points `movable` of `patch` (skew_mend.Patch) from local points X: (points,
    their measure, moves kept, how often each guard stopped a better move at the last step tried). A move is kept only
    when it lowers the non-orthogonality past the aim and every guard holds (module docstring). `vol_floor` (over the
    patch's cells) and `no_cap` (over its faces) are taken from the mesh as built when given, so several searches over
    one spot never add up past a guard; else from X. `only` (local face indices): score those faces alone."""
    start = patch.measure(X)
    blocked = dict.fromkeys(_GUARDS, 0)
    if not start["ok"] or not len(movable):
        return X, start, 0, blocked
    aim = limit - AIM_MARGIN
    vol_floor = MIN_VOLUME_SHARE * start["vol"] if vol_floor is None else vol_floor
    no_cap = (np.maximum(start["non_ortho"], limit) if no_cap is None else no_cap) + _EPS_DEG
    skew_cap = (np.maximum(start["skew"], SKEW_CEIL) if skew_cap is None else skew_cap) + _EPS_SKEW
    sc = slice(None) if only is None else only
    h0 = STEP_START * float(np.cbrt(np.min(np.abs(start["vol"]))))
    best = start
    b_sum = _score(best["non_ortho"][sc], aim)
    h, kept = h0, 0
    mv = np.asarray(movable, np.int64)
    pid = np.repeat(mv, len(_DIRS))
    dirs = np.tile(_DIRS, (len(mv), 1))
    chunk = max(1, int(CHUNK_VERTS // max(len(patch.fv), 1)))
    while h >= h0 * STEP_END and b_sum > 0.0 and kept < MAX_MOVES:
        t_best, i_best = b_sum * (1.0 - 1e-9), -1
        last = dict.fromkeys(_GUARDS, 0)
        for c0 in range(0, len(pid), chunk):
            sel = np.arange(c0, min(c0 + chunk, len(pid)))
            Y = np.repeat(X[None], len(sel), axis=0)
            Y[np.arange(len(sel)), pid[sel]] += h * dirs[sel]
            r = patch.measure_batch(Y)
            g = {"inverted": r["ok"], "volume": np.all(r["vol"] >= vol_floor, axis=1),
                 "non_ortho": np.all(r["non_ortho"] <= no_cap, axis=1),
                 "skewness": np.all(r["skew"] <= skew_cap, axis=1)}
            over = np.maximum(r["non_ortho"][:, sc] - aim, 0.0)
            t_raw = np.sum(over * over, axis=1)
            better = t_raw < t_best
            for name in _GUARDS:
                last[name] += int(np.sum(better & ~g[name]))
            valid = g["inverted"] & g["volume"] & g["non_ortho"] & g["skewness"]
            t_sum = np.where(valid, t_raw, np.inf)
            j = int(np.argmin(t_sum))
            if t_sum[j] < t_best:
                # the best move of all (the first on a tie): the same mesh in gives the same mesh out
                t_best, i_best = float(t_sum[j]), int(sel[j])
        if i_best < 0:
            blocked = last
            h *= 0.5
            continue
        Y = X.copy()
        Y[pid[i_best]] += h * dirs[i_best]
        r = patch.measure(Y)
        if not r["ok"]:
            h *= 0.5
            continue
        X, best = Y, r
        b_sum = _score(best["non_ortho"][sc], aim)
        kept += 1
    return X, best, kept, blocked


# #
# the mend on a mesh already read
# #

def _pinned_words(bits: np.ndarray) -> str:
    """'2 on the layer top, 1 on the join' for the pin bits of some points (a point on both: the layer top)."""
    prism = (bits & PIN_PRISM) > 0
    join = ((bits & PIN_JOIN) > 0) & ~prism
    patch = ((bits & PIN_PATCH) > 0) & ~prism & ~join
    parts = [(int(prism.sum()), "on the layer top"), (int(join.sum()), "on the join"),
             (int(patch.sum()), "on a boundary patch")]
    return ", ".join(f"{n} {w}" for n, w in parts if n)


def _blocked_words(b: dict | None) -> str:
    if not b or not any(b.values()):
        return "no small move of a free point lowers it further (a local best)"
    names = {"inverted": "a cell turned inside out", "volume": f"a cell under {MIN_VOLUME_SHARE:.0%} of its volume",
             "non_ortho": "a neighbouring face past max(its own value, the limit)",
             "skewness": f"a face past max(its own skewness, {SKEW_CEIL:g})"}
    top = sorted(((v, k) for k, v in b.items() if v), reverse=True)
    return "the moves that would lower it were stopped by " + ", ".join(f"{names[k]} (x{v})" for v, k in top)


def reach_unguarded(m: dict, reg: Region, f: int, X: np.ndarray, cc: np.ndarray, free: np.ndarray,
                    limit: float) -> float | None:
    """The lowest non-orthogonality face f reaches when the free corners of its own two cells move with every guard
    off but 'every cell the right way out' (a diagnosis, never applied); None when its cells have no free corner. Over
    the limit: the face is out of reach of its free points whatever the guards (for two tetrahedra the line between
    their centres is the line between their far corners over 4, so pinned far corners fix it)."""
    from meshpipeline.engines.bodyfit.skew_mend import Patch
    pts = reg.points_of_cells(reg.ring_cells(f, 1))
    mov = pts[free[pts]]
    if not len(mov):
        return None
    pcells = reg.cells_of_points(mov)
    patch = Patch(m, pcells, reg.faces_of_cells(pcells), cc)
    at = int(np.searchsorted(patch.faces, f))
    # only the face itself scored: a patch whose other faces are all far under the aim
    cap = np.full(len(patch.faces), np.inf)
    _L, after, _k, _b = search(patch, X[patch.points].copy(), np.searchsorted(patch.points, mov), limit=limit,
                               vol_floor=np.full(len(patch.cells), 1e-300), no_cap=cap, skew_cap=cap,
                               only=np.array([at]))
    return float(after["non_ortho"][at])


def tet_pair_floor(m: dict, f: int, X: np.ndarray, bits: np.ndarray, kind: np.ndarray) -> float | None:
    """For a face between two tetrahedra whose far corners are both pinned and with exactly two of its three corners
    pinned: the squarest it can ever be by moving its free corner, degrees (None for any other face). A tetrahedron's
    centre is the mean of its corners, so the line between the two centres is (far corner 2 - far corner 1) / 4 and
    stays put; the face always holds its pinned edge, so its normal is square to that edge, and the face can be no
    squarer than 90 degrees less the angle between the edge and the centre line."""
    o, n = int(m["owner"][f]), int(m["neighbour"][f])
    if kind[o] != 2 or kind[n] != 2 or int(m["size"][f]) != 3:
        return None
    fp = m["verts"][int(m["start"][f]):int(m["start"][f]) + 3].astype(np.int64)
    far = [np.setdiff1d(_points_of_faces(m, _faces_of_cells_global(m, np.array([c]))), fp) for c in (o, n)]
    if any(len(a) != 1 for a in far) or bits[far[0][0]] == 0 or bits[far[1][0]] == 0:
        return None
    pinned = fp[bits[fp] != 0]
    if len(pinned) != 2:
        return None
    d = X[far[1][0]] - X[far[0][0]]
    e = X[pinned[1]] - X[pinned[0]]
    cos = abs(float(np.dot(d, e))) / max(float(np.linalg.norm(d) * np.linalg.norm(e)), 1e-300)
    return 90.0 - float(np.degrees(np.arccos(min(cos, 1.0))))


def _why_left(m: dict, reg: Region, f: int, X: np.ndarray, cc: np.ndarray, bits: np.ndarray, limit: float,
              blocked: dict | None, kind: np.ndarray) -> tuple[str, int, int, float | None]:
    """(why face f is still past the limit, free corners of its two cells, pinned corners, the lowest it reaches with
    the guards off)."""
    corners = reg.points_of_cells(reg.ring_cells(f, 1))
    free = bits == 0
    free_own = free[corners]
    n_free = int(free_own.sum())
    pinned = _pinned_words(bits[corners][~free_own]) or "none"
    if not n_free:
        ring_pts = reg.points_of_cells(reg.ring_cells(f, RINGS))
        head = f"no free point: all {len(corners)} corners of its two cells are pinned ({pinned})"
        if not np.any(free[ring_pts]):
            return head + f", and so is every corner of the cells round them ({len(ring_pts)} points)", 0, len(corners), None
        return (head + "; moving the free points of the cells round them changes neither of its cells, so it cannot "
                "lower it"), 0, len(corners), None
    best = reach_unguarded(m, reg, f, X, cc, free, limit)
    head = f"{n_free} of the {len(corners)} corners of its two cells are free (pinned: {pinned})"
    floor = tet_pair_floor(m, f, X, bits, kind)
    if floor is not None and floor > limit:
        return (head + f"; the free corner is on the face itself, and the face's pinned edge runs at {90 - floor:.2f} "
                "degrees to the line between the two cell centres (fixed by the two pinned far corners), so no move "
                f"of it can bring the face under {floor:.2f} degrees (guards off: {best:.2f})"), n_free, \
            len(corners) - n_free, best
    if best is not None and best > limit:
        return (head + f"; even with every guard off the free corners bring it only to {best:.2f} degrees: the pinned "
                "corners fix it past the limit"), n_free, len(corners) - n_free, best
    return (head + (f"; with the guards off they could bring it to {best:.2f} degrees, but " if best is not None
                    else "; ") + _blocked_words(blocked)), n_free, len(corners) - n_free, best


def mend_points(m: dict, limit: float, *, kind: np.ndarray | None = None,
                faces: np.ndarray | None = None, local: bool = False) -> tuple[np.ndarray, dict]:
    """The mesh's points with its internal faces past `limit` degrees squared where they can be by moving free band
    points, and the record. `m` as cfd_cell_measures.read gives it. `faces` (bool per internal face): only these are
    worked on (a local rework's area; every face still guards the moves). Raises on a mesh it cannot measure or when
    the whole-mesh check after the mend fails (mend_non_ortho turns that into the record's "why", nothing written).
    `local` (with `faces`): measured on a band of cells round those faces, wider than any search reaches, not on the
    whole mesh - the same answer (a cell away from every moved point does not change), in a fraction of the time."""
    from meshpipeline.engines import cfd_cell_measures as CM
    from meshpipeline.engines.bodyfit.skew_mend import Patch
    X = np.array(m["points"], float, copy=True)
    kind = CM.kind_of_cells(m) if kind is None else kind
    ni = len(m["neighbour"])
    band = None
    if local and faces is not None:
        fsel = np.flatnonzero(np.asarray(faces, bool)[:ni])
        band = np.zeros(int(m["n_cells"]), bool)
        if len(fsel):
            band[grow_cells(m, np.concatenate([m["owner"][fsel], m["neighbour"][fsel]]), RINGS + 3)] = True
        vol0, cc0 = measure_cells(m, X, np.flatnonzero(band))
        fin = np.flatnonzero(band[m["owner"][:ni]] & band[m["neighbour"]])
        no = np.zeros(ni)
        no[fin] = non_ortho_faces(m, X, cc0, fin)
    else:
        vol0, cc0 = CM.volumes_and_centres(m)
        no = face_non_ortho(m, X, cc0)
    cc = cc0.copy()
    bad = np.flatnonzero((no > limit) if faces is None else (no > limit) & np.asarray(faces, bool)[:len(no)])
    rec: dict = {"faces_over_before": int(len(bad)), "max_before": round(float(no.max()) if len(no) else 0.0, 4),
                 "changed": False, "points_moved": 0}
    if not len(bad):
        rec.update(faces_over_after=0, max_after=rec["max_before"], sweeps=0, stalled=False, left=[])
        return X, rec
    bits = pin_bits(m, kind)
    free = bits == 0
    reg = Region(m, bad, RINGS)
    face_no = {int(f): float(no[f]) for f in bad}
    blocked_of: dict[int, dict] = {}
    sweeps, stalled = 0, False
    todo = sorted(face_no, key=lambda f: (-face_no[f], f))
    while todo and sweeps < MAX_SWEEPS:
        sweeps += 1
        moves_this = 0
        for f in todo:
            for ring in range(1, RINGS + 1):
                pts = reg.points_of_cells(reg.ring_cells(f, ring))
                mov = pts[free[pts]]
                if not len(mov):
                    continue
                pcells = reg.cells_of_points(mov)
                patch = Patch(m, pcells, reg.faces_of_cells(pcells), cc)
                L = X[patch.points]
                at = int(np.searchsorted(patch.faces, f))
                now = patch.measure(L)
                if float(now["non_ortho"][at]) <= limit - AIM_MARGIN:
                    break
                pf = patch.faces
                cap = np.full(len(pf), float(limit))
                inner = pf < len(no)
                cap[inner] = np.maximum(no[pf[inner]], limit)
                L2, after, kept, blocked = search(patch, L.copy(), np.searchsorted(patch.points, mov), limit=limit,
                                                  vol_floor=MIN_VOLUME_SHARE * vol0[patch.cells], no_cap=cap)
                blocked_of[f] = blocked
                if kept and after["ok"]:
                    X[patch.points] = L2
                    cc[patch.cells] = after["cc"]
                    moves_this += kept
                    now = after
                if float(now["non_ortho"][at]) <= limit:
                    break
        # the faces still past the limit, measured on the mesh as it now is
        left = []
        for f in todo:
            c = reg.cells_of_faces(np.array([f]))
            patch = Patch(m, c, reg.faces_of_cells(c), cc)
            face_no[f] = float(patch.measure(X[patch.points])["non_ortho"][int(np.searchsorted(patch.faces, f))])
            if face_no[f] > limit:
                left.append(f)
        todo = sorted(left, key=lambda f: (-face_no[f], f))
        if todo and not moves_this:
            stalled = True
            break
    # the whole mesh measured again with the moved points: the guards checked everywhere before anything is written
    moved = np.any(X != m["points"], axis=1)
    if band is not None:
        vol_new, cc_new, no_new = vol0.copy(), cc0.copy(), no.copy()
        if moved.any():
            ct = _cells_touching(m, np.flatnonzero(moved))
            v_t, c_t = measure_cells(m, X, ct)
            vol_new[ct], cc_new[ct] = v_t[ct], c_t[ct]
            ft = _faces_of_cells_global(m, ct)
            ft = ft[ft < ni]
            no_new[ft] = non_ortho_faces(m, X, cc_new, ft)
    else:
        vol_new, cc_new = CM.volumes_and_centres({**m, "points": X})
        no_new = face_non_ortho(m, X, cc_new)
    over_after = np.flatnonzero(no_new > limit)
    rec.update(changed=bool(moved.any()), points_moved=int(moved.sum()), sweeps=sweeps, stalled=stalled,
               faces_over_after=int(len(over_after)), max_after=round(float(no_new.max()), 4))
    if moved.any():
        cells_t = _cells_touching(m, np.flatnonzero(moved))
        faces_t = _faces_of_cells_global(m, cells_t)
        worse = np.flatnonzero(no_new > np.maximum(no, limit) + 1e-6)
        share = vol_new[cells_t] / vol0[cells_t]
        p0 = Patch(m, cells_t, faces_t, cc0).measure(m["points"][Patch(m, cells_t, faces_t, cc0).points])
        pt = Patch(m, cells_t, faces_t, cc_new)
        p1 = pt.measure(X[pt.points])
        sk_cap = np.maximum(p0["skew"], SKEW_CEIL) + 1e-6
        if len(worse) or not p1["ok"] or np.any(share < MIN_VOLUME_SHARE - 1e-9) or np.any(p1["skew"] > sk_cap):
            raise ValueError(f"the whole-mesh check after the mend failed ({len(worse)} faces past max(their own "
                             "non-orthogonality, the limit), or a cell turned, squashed or too skewed): nothing "
                             "written")
        rec.update(moved_max_mm=round(float(np.linalg.norm(X - m["points"], axis=1).max()) * 1000.0, 5),
                   cells_changed=int(len(cells_t)),
                   cells_changed_kinds={KIND_NAMES[k]: int(v) for k, v in
                                        enumerate(np.bincount(kind[cells_t], minlength=5)) if v},
                   faces_changed=int(len(faces_t)),
                   skew_max_changed_before=round(float(p0["skew"].max()), 4),
                   skew_max_changed_after=round(float(p1["skew"].max()), 4),
                   volume_share_min=round(float(share.min()), 4))
    rec["left"] = []
    for f in over_after[:LEFT_MAX]:
        f = int(f)
        o, n = int(m["owner"][f]), int(m["neighbour"][f])
        why, n_free, n_pin, best = _why_left(m, reg, f, X, cc_new, bits, limit, blocked_of.get(f), kind)
        fp = m["verts"][int(m["start"][f]):int(m["start"][f]) + int(m["size"][f])]
        rec["left"].append({"face": f, "centre_mm": [round(float(v) * 1000.0, 3) for v in X[fp].mean(0)],
                            "kinds": [KIND_NAMES[int(kind[o])], KIND_NAMES[int(kind[n])]],
                            "non_ortho_before": round(float(no[f]), 3), "non_ortho_after": round(float(no_new[f]), 3),
                            "corners_free": n_free, "corners_pinned": n_pin,
                            "unguarded_best": None if best is None else round(best, 3), "why": why})
    return X, rec


# #
# the points file, written back in its own format
# #

def _is_binary_points(raw: bytes) -> bool:
    head = raw[:4096]
    if re.search(rb"format\s+binary\s*;", head) is None:
        return False
    if re.search(rb"scalar\s*=\s*32", head):
        raise ValueError("binary points with 32-bit scalars are not written by this mend")
    return True


def _list_span(raw: bytes, binary: bool) -> tuple[int, int, int]:
    """(count, where the list's items start, where its closing ')' is) of the points list after the FoamFile header."""
    fo = raw.find(b"FoamFile")
    end = raw.find(b"}", fo) + 1 if 0 <= fo < 4096 else 0
    mt = (_LIST_BINARY if binary else _LIST_ASCII).search(raw, end)
    if mt is None:
        raise ValueError("the points file has no list")
    n, s = int(mt.group(1)), mt.end()
    if binary:
        close = s + n * 24
        if raw[close:close + 1] != b")":
            raise ValueError("the binary points list is not 3 x 8-byte scalars a point")
        return n, s, close
    return n, s, raw.rfind(b")")


def points_bytes(raw: bytes, X: np.ndarray, moved: np.ndarray) -> bytes:
    """The points file `raw` with the points `moved` (bool) set to X: the FoamFile header, the count, every unmoved
    point and the trailer byte for byte as they were; ascii stays ascii (shortest exact numbers), binary stays binary."""
    binary = _is_binary_points(raw)
    n, s, close = _list_span(raw, binary)
    if n != len(X):
        raise ValueError(f"the points file lists {n} points, the mesh has {len(X)}")
    if binary:
        return raw[:s] + np.ascontiguousarray(X, dtype="<f8").tobytes() + raw[close:]
    lines = raw[s:close].split(b"\n")
    keep = [i for i, ln in enumerate(lines) if ln.strip()]
    if len(keep) != n:
        # not one point a line: the whole list written again (exact numbers)
        text = "\n".join(f"({x!r} {y!r} {z!r})" for x, y, z in X.tolist())
        return raw[:s] + b"\n" + text.encode() + b"\n" + raw[close:]
    for i in np.flatnonzero(moved):
        x, y, z = (float(v) for v in X[i])
        lines[keep[i]] = f"({x!r} {y!r} {z!r})".encode()
    return raw[:s] + b"\n".join(lines) + raw[close:]


def read_points_bytes(raw: bytes) -> np.ndarray:
    """The points of a points file's bytes (to check what is about to be put in place)."""
    binary = _is_binary_points(raw)
    n, s, close = _list_span(raw, binary)
    if binary:
        return np.frombuffer(raw[s:close], dtype="<f8").reshape(n, 3).astype(float)
    a = np.fromstring(raw[s:close].translate(bytes.maketrans(b"()", b"  ")), dtype=float, sep=" ")
    if len(a) != 3 * n:
        raise ValueError(f"the points file lists {n} points but holds {len(a) // 3}")
    return a.reshape(n, 3)


def write_points(pm: Path, X: np.ndarray, moved: np.ndarray) -> str:
    """constant/polyMesh/points rewritten with X through a temp file in the same folder, read back and checked, then
    put in place in one step (os.replace). Returns the format ('ascii' / 'binary'). Raises, the file untouched, on any
    failure."""
    p = Path(pm) / "points"
    raw = p.read_bytes()
    out = points_bytes(raw, X, moved)
    tmp = p.with_name(".points.band_mend.tmp")
    try:
        tmp.write_bytes(out)
        back = read_points_bytes(tmp.read_bytes())
        if back.shape != X.shape or not np.array_equal(back, X):
            raise ValueError("the points read back from the temp file are not the mended points")
        os.replace(tmp, p)
    finally:
        tmp.unlink(missing_ok=True)
    return "binary" if _is_binary_points(raw) else "ascii"


# #
# on a case
# #

def mend_non_ortho(case_dir, limit_deg: float, rec: dict | None = None) -> dict:
    """LAD-cfd-tmp95 on the case's constant/polyMesh: the internal faces past `limit_deg` degrees of
    non-orthogonality squared where they can be by moving only free band points (every cell round them a tetrahedron,
    on no patch); the points file rewritten only when a point moved. Never raises: any failure leaves the mesh as it
    was and says why. Returns the record, also written into `rec` when one is given:

    rule, limit_deg, changed, faces_over_before, faces_over_after, max_before, max_after (degrees), points_moved,
    moved_max_mm, sweeps, stalled, faces_touched, skew_max_touched_before / _after, volume_share_min, format, seconds,
    left (each face still past the limit: face, centre_mm, kinds, non_ortho_before / _after, corners_free /
    _pinned, why), why (only when the mend could not run, or ran and wrote nothing)."""
    from meshpipeline.engines import cfd_cell_measures as CM
    t0 = time.monotonic()
    out = rec if rec is not None else {}
    out.update(rule=RULE, limit_deg=float(limit_deg), changed=False, points_moved=0)
    pm = Path(case_dir) / "constant" / "polyMesh"
    try:
        if not (pm / "points").exists():
            out["why"] = ("the points file is compressed (points.gz): not mended" if (pm / "points.gz").exists()
                          else "the case has no constant/polyMesh/points")
            return out
        m = CM.read(case_dir)
        if m is None:
            out["why"] = "the mesh could not be read"
            return out
        X, r = mend_points(m, float(limit_deg))
        out.update(r)
        if r.get("changed"):
            out["format"] = write_points(pm, X, np.any(X != m["points"], axis=1))
        elif r.get("faces_over_before"):
            out["why"] = "no free band point could be moved within the guards: nothing written"
    except Exception as exc:  # noqa: BLE001 - local fix, never fatal: the mesh stays exactly as it was
        logger.warning("band mend: not applied", exc_info=True)
        out.update(changed=False, points_moved=0, why=f"{type(exc).__name__}: {str(exc)[:300]}")
        out.pop("format", None)
        if "faces_over_before" in out:
            out.update(faces_over_after=out["faces_over_before"], max_after=out.get("max_before"))
    finally:
        out["seconds"] = round(time.monotonic() - t0, 2)
    return out


def words(rec: dict | None) -> str:
    """The mend's plain sentence (empty when nothing changed)."""
    if not rec or not rec.get("changed"):
        return ""
    lim = float(rec.get("limit_deg") or 0)
    b, a = int(rec.get("faces_over_before") or 0), int(rec.get("faces_over_after") or 0)
    s = (f"{b - a} of the {b} cell faces past {lim:g} degrees of non-orthogonality in the band of tetrahedra were "
         f"squared by moving {int(rec.get('points_moved') or 0)} band points a little (worst "
         f"{float(rec.get('max_before') or 0):.1f} -> {float(rec.get('max_after') or 0):.1f} degrees); the layers, "
         "the cubes and the walls did not move.")
    if a:
        s += f" {a} stay past it: the band points there are pinned or every move breaks a guard."
    return s


__all__ = ["RULE", "mend_non_ortho", "mend_points", "words"]
