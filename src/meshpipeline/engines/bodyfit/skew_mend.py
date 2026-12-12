# Responsibility: LAD-cfd-tmp83 - mend the few faces checkMesh calls highly skewed on a built CAD-fitted mesh where they
# are: the inner points of the cells round each such face moved a little (the wall, the floor and the far field never
# move), so the mesh passes checkMesh's skewness check instead of being delivered with the check missed.
# Owns: which points may move round a skewed face, the local search that moves them, the guards a move must pass (every
# cell round it the right way out, no face there more out of square than the worst there was, no cell squashed), the
# record of what changed (faces, where, how far, whether wall-layer cells moved) and its plain sentence.
# Boundaries: rewrites constant/polyMesh/points only (faces, cells and patches never change); the faces to mend are
# checkMesh's own skewFaces set (written by the runner's check); decides nothing about routes. Pure numpy: the same
# mesh in gives the same mesh out.
# Collaborates with: engines/bodyfit/runner.py (after a route's checkMesh, and after the enclosed rooms' cut),
# engines/cfd_cell_measures.py (the polyMesh reader), engines/bodyfit/bad_cells.py (the set reader),
# engines/bodyfit/hexcore_block.py (the points writer).
"""LAD-cfd-tmp83, A HIGHLY SKEWED FACE IS MENDED WHERE IT IS.

checkMesh calls a face highly skewed past SKEW_LIMIT (OpenFOAM's own line): the line between the two cell centres
(on a boundary face, the normal through the face centre) misses the face centre by more than SKEW_LIMIT times the
face's own reach in that direction. On the hex core's meshes such faces are the side faces of the wall-layer prisms
where the layers turn round a sharp edge of the body: the face is one layer thin and the line between the two prism
centres cuts the corner, past the thin face (clean-CAD bench, 6 Dec: 5 of 9 external runs delivered with 2 to 4 such
faces among millions). Each such face is mended where it is:

* the points that may move are the corners of the face's own cells that lie on no boundary face (the wall, the floor
  and the far field never move, so the shape stays the CAD's);
* a deterministic pattern search moves one point at a time along the axes (steps from STEP_START of the spot's
  smallest cell size, halved when no move helps) and keeps a move only when the skewness above SKEW_AIM round the spot
  goes down and every guard holds: each cell touching a moved point keeps all its face pyramids the right way out and
  at least MIN_VOLUME_SHARE of its volume, no face there rises past its own skewness or past SKEW_AIM (a mend never
  makes a new skewed face), and no face there becomes more out of square than the worst one there was;
* a spot still past the limit is left exactly as built and tried again with the points of the next ring of cells
  (up to RINGS rings); the least skewed faces go first, and STALL_SPOTS spots in a row that could not be squared end
  the pass (the rest are more skewed still: a long edge whose thin layers turn too far is the layer builder's to
  fix, not a small move's);
* only the points file is written, and only when a face was squared; the record says where, how far the points moved
  and whether wall-layer cells were among those changed (their heights there moved a little; the wall did not).
"""
from __future__ import annotations

import logging
import shutil
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

RULE = "LAD-cfd-tmp83"
#: checkMesh's own line (primitiveMesh::skewThreshold_): a face past it is "highly skew"
SKEW_LIMIT = 4.0
#: what a mended spot is brought under when it can be (the layer builder's own aim, prism_layers.CELL_SKEW_MAX)
SKEW_AIM = 3.0
#: a moved cell keeps at least this share of its volume (a mend never squashes a cell to square a face)
MIN_VOLUME_SHARE = 0.5
#: rings of cells round the skewed face whose inner points may move (1: the face's own two cells)
RINGS = 2
#: the first step, as a share of the spot's smallest cell size; halved until under STEP_END of the first step
STEP_START = 0.25
STEP_END = 1.0 / 256.0
#: this many spots in a row that no small move could square end the pass: the faces still to come are more skewed
#: (least skewed go first), so they are left as built rather than searched for hours (a long edge of thin layers
#: turning 40 degrees: 12,746 faces up to 6.25, none squarable, 2.4 s each)
STALL_SPOTS = 30
#: and after SHARE_AFTER spots searched, fewer than SHARE_MIN of them squared ends it too (an edge where a move squares a
#: face now and then: 00019952_000 squared 493 of its 12,746 in an hour)
SHARE_AFTER = 100
SHARE_MIN = 0.5
#: the mend runs only on a mesh whose skewed faces are few and only just past the line: up to GATE_FACES faces, the
#: worst no more than GATE_WORST (lab, 6 Dec: faces up to 1.13 x the line were all squared - 439 / 4,220 / 305 in
#: 71 / 430 / 56 s; at 1.24 x and 1.56 x, 37 of 427 and 426 of 12,746 in 10 and 25-40 min)
GATE_FACES = 1000
GATE_WORST = 4.6
#: the most moves one spot's search keeps (a spot that needs more is past a small mend: left as built)
MAX_MOVES = 48
#: candidate moves are measured together, up to this many face corners a batch (keeps the arrays to a few MB)
CHUNK_VERTS = 400_000
#: the most mended spots the record lists by place
PLACES_MAX = 20
#: [True]: mend; [False] restores the old behaviour (the skewed faces stay and the check is missed)
ENABLED = [True]
#: the points as built, kept beside the case (outside constant/) until the mended mesh passed its check
BACKUP = "skew_mend_points.orig"

_DIRS = np.array([[1.0, 0, 0], [-1.0, 0, 0], [0, 1.0, 0], [0, -1.0, 0], [0, 0, 1.0], [0, 0, -1.0]])
_NONE = -(10 ** 12)


# #
# the cells round a spot, measured as checkMesh measures them (primitiveMeshTools)
# #

def _bsum(idx: np.ndarray, vals: np.ndarray, n: int) -> np.ndarray:
    """`vals` (B, k) or (B, k, 3) added up by `idx` (k,) into (B, n) or (B, n, 3), batch by batch, in order (one
    bincount over batch-offset ids: the same sums as one bincount a batch)."""
    B = vals.shape[0]
    flat = (np.arange(B)[:, None] * n + idx[None, :]).ravel()
    if vals.ndim == 2:
        return np.bincount(flat, vals.ravel(), B * n).reshape(B, n)
    return np.stack([np.bincount(flat, vals[..., j].ravel(), B * n) for j in range(3)], axis=1).reshape(B, n, 3)


class Patch:
    """The cells whose shape may change (`cells`: they touch a movable point) and every face of theirs, measured from
    a local points array. A face's other cell outside `cells` keeps its centre (read from `cc`)."""

    def __init__(self, m: dict, cells: np.ndarray, faces: np.ndarray, cc: np.ndarray):
        own, nei = m["owner"], m["neighbour"]
        ni = len(nei)
        self.cells = np.asarray(cells, np.int64)
        self.faces = np.asarray(faces, np.int64)
        f = self.faces
        size = m["size"][f].astype(np.int64)
        start = m["start"][f].astype(np.int64)
        first = np.cumsum(size) - size
        loc = np.arange(int(size.sum())) - np.repeat(first, size)
        gverts = m["verts"][np.repeat(start, size) + loc].astype(np.int64)
        #: the global ids of the local points, and each face vertex's local point
        self.points, inv = np.unique(gverts, return_inverse=True)
        self.fv = inv.reshape(-1)
        self.row = np.repeat(np.arange(len(f)), size)
        self.fsize = size
        self.nxt = np.where(loc + 1 < np.repeat(size, size), np.arange(len(gverts)) + 1, np.repeat(first, size))
        self.internal = f < ni
        o = own[f].astype(np.int64)
        n = (np.where(self.internal, nei[np.minimum(f, ni - 1)], -1).astype(np.int64) if ni
             else np.full(len(f), -1, np.int64))
        # each side: a local cell (>= 0), a fixed cell (-1 - k into fixed_cc), or none (_NONE: a boundary face)
        last = len(self.cells) - 1
        pos = np.searchsorted(self.cells, o)
        o_in = (pos <= last) & (self.cells[np.minimum(pos, last)] == o)
        posn = np.searchsorted(self.cells, n)
        n_in = (n >= 0) & (posn <= last) & (self.cells[np.minimum(posn, last)] == n)
        out_cells = np.unique(np.concatenate([o[~o_in], n[(n >= 0) & ~n_in]]))
        self.fixed_cc = cc[out_cells] if len(out_cells) else np.zeros((0, 3))
        self.o = np.where(o_in, pos, -1 - np.searchsorted(out_cells, o))
        self.n = np.where(n < 0, _NONE, np.where(n_in, posn, -1 - np.searchsorted(out_cells, n)))
        self.co = self.o >= 0
        self.cn = self.n >= 0
        self.first = first
        k = len(self.cells)
        self.cnt = np.bincount(self.o[self.co], minlength=k) + np.bincount(self.n[self.cn], minlength=k)

    def _centres(self, s: np.ndarray, cc: np.ndarray) -> np.ndarray:
        """Each face side's cell centre over a batch: cc (B, k, 3) -> (B, len(s), 3)."""
        out = np.zeros((cc.shape[0], len(s), 3))
        loc = s >= 0
        out[:, loc] = cc[:, s[loc]]
        fx = (s < 0) & (s > _NONE)
        out[:, fx] = self.fixed_cc[-1 - s[fx]][None]
        return out

    def measure(self, X: np.ndarray) -> dict:
        """From local points X: every face's skewness and non-orthogonality, every local cell's volume and centre,
        and whether every face pyramid of every local cell points the right way (checkMesh's face pyramids)."""
        r = self.measure_batch(X[None])
        return {"ok": bool(r["ok"][0]), "skew": r["skew"][0], "non_ortho": r["non_ortho"][0], "vol": r["vol"][0],
                "cc": r["cc"][0], "orth": r["orth"][0]}

    def measure_batch(self, X: np.ndarray) -> dict:
        """`measure` over a batch of local points arrays X (B, n, 3): each value with a leading batch axis."""
        P = X[:, self.fv]
        fs = self.first
        est = np.add.reduceat(P, fs, axis=1) / self.fsize[None, :, None]
        b = X[:, self.fv[self.nxt]]
        c = est[:, self.row]
        tn = np.cross(b - P, c - P)
        tm = np.linalg.norm(tn, axis=2)
        Sf = 0.5 * np.add.reduceat(tn, fs, axis=1)
        sa = np.add.reduceat(tm, fs, axis=1)
        sac = np.add.reduceat(tm[..., None] * (P + b + c), fs, axis=1)
        Cf = np.where(sa[..., None] > 0, sac / (3.0 * np.maximum(sa, 1e-300)[..., None]), est)
        k = len(self.cells)
        co_, cn_ = self.co, self.cn
        oo, nn = self.o[co_], self.n[cn_]
        ce = (_bsum(oo, Cf[:, co_], k) + _bsum(nn, Cf[:, cn_], k)) / np.maximum(self.cnt, 1)[None, :, None]
        pv_o = np.einsum("bij,bij->bi", Sf[:, co_], Cf[:, co_] - ce[:, oo]) / 3.0
        pv_n = np.einsum("bij,bij->bi", Sf[:, cn_], ce[:, nn] - Cf[:, cn_]) / 3.0
        vol = _bsum(oo, pv_o, k) + _bsum(nn, pv_n, k)
        cc = (_bsum(oo, pv_o[..., None] * (0.75 * Cf[:, co_] + 0.25 * ce[:, oo]), k)
              + _bsum(nn, pv_n[..., None] * (0.75 * Cf[:, cn_] + 0.25 * ce[:, nn]), k))
        ok = np.all(vol > 0, axis=1) & np.all(pv_o > 0, axis=1) & np.all(pv_n > 0, axis=1)
        cc = np.where(vol[..., None] != 0, cc / np.where(vol == 0, 1.0, vol)[..., None], ce)
        co, cn = self._centres(self.o, cc), self._centres(self.n, cc)
        # checkMesh's face pyramids, apex at the cell centre: owner side positive, neighbour side negative
        with np.errstate(invalid="ignore"):
            ok &= np.all(np.einsum("bij,bij->bi", Sf[:, co_], Cf[:, co_] - co[:, co_]) > 0, axis=1)
            ok &= np.all(np.einsum("bij,bij->bi", Sf[:, cn_], Cf[:, cn_] - cn[:, cn_]) < 0, axis=1)
        magS = np.linalg.norm(Sf, axis=2)
        Cpf = Cf - co
        nb = Sf / np.maximum(magS, 1e-300)[..., None]
        d = np.where(self.internal[None, :, None], cn - co, nb * np.einsum("bij,bij->bi", nb, Cpf)[..., None])
        with np.errstate(divide="ignore", invalid="ignore"):
            sv = Cpf - (np.einsum("bij,bij->bi", Sf, Cpf) / (np.einsum("bij,bij->bi", Sf, d) + 1e-300))[..., None] * d
            msv = np.linalg.norm(sv, axis=2)
            svHat = sv / (msv + 1e-300)[..., None]
            reach = np.abs(np.einsum("bij,bij->bi", svHat[:, self.row], P - Cf[:, self.row]))
            fd = np.maximum(0.2 * np.linalg.norm(d, axis=2), np.maximum.reduceat(reach, fs, axis=1)) + 1e-300
            skew = msv / fd
            cos = np.einsum("bij,bij->bi", Sf, d) / (magS * np.linalg.norm(d, axis=2))
            # orthogonal quality (checkMesh's cell figure, by face): the face normal against the line to each centre
            co_cos = np.einsum("bij,bij->bi", Sf, Cpf) / (magS * np.linalg.norm(Cpf, axis=2))
            Cnf = Cf - cn
            cn_cos = -np.einsum("bij,bij->bi", Sf, Cnf) / (magS * np.linalg.norm(Cnf, axis=2))
        non_ortho = np.where(self.internal[None], np.degrees(np.arccos(np.clip(np.nan_to_num(cos, nan=1.0), -1.0, 1.0))),
                             0.0)
        orth = np.where(self.internal[None], np.minimum(np.minimum(cos, co_cos), cn_cos), co_cos)
        ok &= np.all(magS > 0, axis=1)
        return {"ok": ok, "skew": np.nan_to_num(skew, nan=np.inf), "non_ortho": non_ortho, "vol": vol, "cc": cc,
                "orth": np.nan_to_num(orth, nan=-1.0)}


# #
# the mesh round a face
# #

def _csr(keys: np.ndarray, vals: np.ndarray, n: int) -> tuple[np.ndarray, np.ndarray]:
    order = np.argsort(keys, kind="stable")
    ptr = np.zeros(n + 1, np.int64)
    np.cumsum(np.bincount(keys, minlength=n), out=ptr[1:])
    return vals[order], ptr


def face_cells(m: dict) -> tuple[np.ndarray, np.ndarray]:
    """(the faces of each cell, CSR start)."""
    own, nei = m["owner"].astype(np.int64), m["neighbour"].astype(np.int64)
    fid = np.concatenate([np.arange(len(own)), np.arange(len(nei))])
    return _csr(np.concatenate([own, nei]), fid, int(m["n_cells"]))


def point_faces(m: dict) -> tuple[np.ndarray, np.ndarray]:
    """(the faces round each point, CSR start)."""
    size = m["size"].astype(np.int64)
    return _csr(m["verts"].astype(np.int64), np.repeat(np.arange(len(size)), size), len(m["points"]))


def _gather(idx: np.ndarray, data: np.ndarray, ptr: np.ndarray) -> np.ndarray:
    idx = np.asarray(idx, np.int64)
    if not len(idx):
        return np.zeros(0, np.int64)
    a = ptr[idx]
    n = ptr[idx + 1] - a
    loc = np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
    return data[np.repeat(a, n) + loc]


def _face_points(m: dict, faces: np.ndarray) -> np.ndarray:
    size = m["size"][faces].astype(np.int64)
    start = m["start"][faces].astype(np.int64)
    loc = np.arange(int(size.sum())) - np.repeat(np.cumsum(size) - size, size)
    return np.unique(m["verts"][np.repeat(start, size) + loc].astype(np.int64))


def _cells_of_faces(m: dict, faces: np.ndarray) -> np.ndarray:
    ni = len(m["neighbour"])
    inner = faces[faces < ni]
    return np.unique(np.concatenate([m["owner"][faces], m["neighbour"][inner]]).astype(np.int64))


def boundary_points(m: dict) -> np.ndarray:
    """Every point on a boundary face (wall, floor, far field, any patch): these never move."""
    ni, nf = len(m["neighbour"]), len(m["size"])
    on = np.zeros(len(m["points"]), bool)
    if ni < nf:
        on[m["verts"][int(m["start"][ni]):].astype(np.int64)] = True
    return on


class _Topo:
    def __init__(self, m: dict):
        self.m = m
        self.cf = face_cells(m)
        self.pf = point_faces(m)
        self.on_b = boundary_points(m)

    def cells_of_points(self, pts: np.ndarray) -> np.ndarray:
        return _cells_of_faces(self.m, np.unique(_gather(pts, *self.pf)))

    def points_of_cells(self, cells: np.ndarray) -> np.ndarray:
        return _face_points(self.m, np.unique(_gather(cells, *self.cf)))

    def faces_of_cells(self, cells: np.ndarray) -> np.ndarray:
        return np.unique(_gather(cells, *self.cf))

    def movable(self, face: int, rings: int) -> np.ndarray:
        """The inner points of the face's own cells and of the next rings - 1 rings of cells round them."""
        cells = _cells_of_faces(self.m, np.array([face], np.int64))
        for _ in range(rings - 1):
            cells = self.cells_of_points(self.points_of_cells(cells))
        pts = self.points_of_cells(cells)
        return pts[~self.on_b[pts]]


# #
# the search
# #

def _score(skew: np.ndarray, aim: float) -> tuple[float, float]:
    over = np.maximum(skew - aim, 0.0)
    return float(skew.max()), float(np.sum(over * over))


def search(patch: Patch, X: np.ndarray, movable: np.ndarray, *, aim: float = SKEW_AIM) -> tuple[np.ndarray, dict, int]:
    """The pattern search on the local points `movable` of `patch` from local points X: (points, their measure, moves
    kept). Every point's six axis steps are measured together and the best is taken; a move is kept only when it lowers the skewness above `aim`, with no face risen past its own skewness or
    past `aim`, every cell the right way out, none under MIN_VOLUME_SHARE of its volume, and no face past the worst
    non-orthogonality there was."""
    best = patch.measure(X)
    if not best["ok"] or not len(movable):
        return X, best, 0
    vol_floor = MIN_VOLUME_SHARE * best["vol"]
    no_cap = float(best["non_ortho"].max())
    # nor below the worst orthogonal quality there was (the mend never lowers the mesh's worst cell)
    oq_floor = float(best["orth"].min()) - 1e-12
    # no face rises past where it was, or past the aim if it was under it: a mend never makes a new skewed face
    skew_cap = np.maximum(best["skew"], aim) + 1e-9
    h0 = STEP_START * float(np.cbrt(np.min(best["vol"])))
    b_max, b_sum = _score(best["skew"], aim)
    h, kept = h0, 0
    mv = np.asarray(movable, np.int64)
    pid = np.repeat(mv, len(_DIRS))
    dirs = np.tile(_DIRS, (len(mv), 1))
    # candidates measured together, in chunks that keep the arrays small
    chunk = max(1, int(CHUNK_VERTS // max(len(patch.fv), 1)))
    while h >= h0 * STEP_END and b_max > aim and kept < MAX_MOVES:
        t_best, i_best = b_sum * (1.0 - 1e-9), -1
        for c0 in range(0, len(pid), chunk):
            sel = np.arange(c0, min(c0 + chunk, len(pid)))
            Y = np.repeat(X[None], len(sel), axis=0)
            Y[np.arange(len(sel)), pid[sel]] += h * dirs[sel]
            r = patch.measure_batch(Y)
            valid = (r["ok"] & (r["non_ortho"].max(axis=1) <= no_cap) & np.all(r["vol"] >= vol_floor, axis=1)
                     & np.all(r["skew"] <= skew_cap, axis=1) & (r["orth"].min(axis=1) >= oq_floor))
            over = np.maximum(r["skew"] - aim, 0.0)
            t_sum = np.where(valid, np.sum(over * over, axis=1), np.inf)
            j = int(np.argmin(t_sum))
            if t_sum[j] < t_best:
                # the best move of all (the first on a tie): the same mesh in gives the same mesh out
                t_best, i_best = float(t_sum[j]), int(sel[j])
        if i_best < 0:
            h *= 0.5
            continue
        Y = X.copy()
        Y[pid[i_best]] += h * dirs[i_best]
        r = patch.measure(Y)
        if not r["ok"]:
            h *= 0.5
            continue
        X, best = Y, r
        b_max, b_sum = _score(best["skew"], aim)
        kept += 1
    return X, best, kept


def spots(topo: _Topo, faces: list[int], rings: int):
    """Each skewed face, in the order given, with the points that may move round it (`rings` rings of cells). One
    face a spot: a long sharp edge with many such faces stays many small searches (never one search over the whole
    edge), and a face its neighbour's moves already mended is passed over."""
    for f in faces:
        yield [int(f)], topo.movable(int(f), rings)


def face_skew(m: dict, X: np.ndarray, cc: np.ndarray, topo: _Topo, faces: np.ndarray) -> np.ndarray:
    """checkMesh's skewness of `faces` with points X (one vectorised measure over their cells)."""
    faces = np.asarray(faces, np.int64)
    cells = _cells_of_faces(m, faces)
    patch = Patch({**m, "points": X}, cells, topo.faces_of_cells(cells), cc)
    return patch.measure(X[patch.points])["skew"][np.searchsorted(patch.faces, faces)]


def _order(m: dict, X: np.ndarray, cc: np.ndarray, topo: _Topo, faces: list[int]) -> list[int]:
    """The faces least skewed first (ties by number): the ones a small move can square come before the hopeless ones,
    so a run of failures (STALL_SPOTS) means the rest are past a local mend."""
    if not faces:
        return []
    f = np.asarray(faces, np.int64)
    s = face_skew(m, X, cc, topo, f)
    return [int(v) for v in f[np.lexsort((f, s))]]


def _cells_touching(patch: Patch, moved_local: np.ndarray) -> np.ndarray:
    """The global cells of `patch` with a moved local point."""
    hit = moved_local[patch.fv]
    f_hit = np.zeros(len(patch.faces), bool)
    np.logical_or.at(f_hit, patch.row, hit)
    loc = np.unique(np.concatenate([patch.o[f_hit & patch.co], patch.n[f_hit & patch.cn]]))
    return patch.cells[loc]


def mend_points(m: dict, bad, *, layer_cells: np.ndarray | None = None, limit: float = SKEW_LIMIT,
                aim: float = SKEW_AIM) -> tuple[np.ndarray, dict]:
    """The mesh's points with the skewed faces `bad` mended where they can be (brought to `limit` or under, aiming at
    `aim`), and the record. `m` as cfd_cell_measures.read gives it; `layer_cells` (bool over cells, optional) marks
    the wall layers' prisms."""
    from meshpipeline.engines import cfd_cell_measures as CM
    X = np.array(m["points"], float, copy=True)
    bad = np.unique(np.asarray(bad, np.int64))
    rec: dict = {"rule": RULE, "faces_asked": int(len(bad)), "changed": False}
    if not len(bad):
        return X, rec
    _vol, cc = CM.volumes_and_centres(m)
    topo = _Topo(m)
    todo = [int(f) for f in bad]
    mended: list[int] = []
    places: list[list[float]] = []
    moved_max, layers_moved, moves = 0.0, False, 0
    worst_after = 0.0
    stalled = False
    for ring in range(1, RINGS + 1):
        if not todo:
            break
        left: list[int] = []
        misses = 0
        tried = squared = 0
        order = _order(m, X, cc, topo, todo)
        for k, (faces, mov) in enumerate(spots(topo, order, ring)):
            if misses >= STALL_SPOTS or (tried >= SHARE_AFTER and squared < SHARE_MIN * tried):
                # a run of spots no small move could square: the rest (more skewed still) are left as built
                left += order[k:]
                stalled = True
                break
            if not len(mov):
                left += faces
                misses += 1
                continue
            cells = topo.cells_of_points(mov)
            patch = Patch({**m, "points": X}, cells, topo.faces_of_cells(cells), cc)
            L = X[patch.points]
            at = np.searchsorted(patch.faces, np.array(faces, np.int64))
            now = patch.measure(L)
            if now["ok"] and float(now["skew"][at].max()) <= limit:
                # mended already by a neighbouring spot's moves
                mended += faces
                misses = 0
                continue
            L2, after, kept = search(patch, L.copy(), np.searchsorted(patch.points, mov), aim=aim)
            tried += 1
            if not (after["ok"] and float(after["skew"][at].max()) <= limit):
                # not squared: the spot is left exactly as built (no silent half-mend)
                left += faces
                misses += 1
                continue
            misses = 0
            squared += 1
            if kept:
                X[patch.points] = L2
                cc[patch.cells] = after["cc"]
                mv = np.linalg.norm(L2 - L, axis=1)
                moves += kept
                moved_max = max(moved_max, float(mv.max()))
                if layer_cells is not None:
                    layers_moved = layers_moved or bool(np.any(layer_cells[_cells_touching(patch, mv > 0)]))
            for f, a in zip(faces, at):
                if after["ok"] and float(after["skew"][a]) <= limit:
                    mended.append(f)
                    worst_after = max(worst_after, float(after["skew"][a]))
                    if len(places) < PLACES_MAX:
                        places.append([round(float(v) * 1000.0, 2)
                                       for v in X[_face_points(m, np.array([f]))].mean(0)])
                else:
                    left.append(f)
        todo = sorted(left)
    rec.update(changed=bool(moves), faces_mended=len(mended), faces_left=len(todo), moves=moves,
               moved_max_mm=round(moved_max * 1000.0, 4), layers_moved=layers_moved, places_mm=places,
               worst_mended=round(worst_after, 3), stalled=stalled)
    return X, rec


# #
# on a case
# #

def gate(faces: int, worst) -> str:
    """Why the mend is not run on a mesh with `faces` skewed faces, the worst `worst` (checkMesh's): "" to run it."""
    if faces > GATE_FACES:
        return f"{faces} skewed faces, more than {GATE_FACES}"
    try:
        w = float(worst)
    except (TypeError, ValueError):
        return ""
    return f"the worst skewness {w:.3g} is past {GATE_WORST}" if w > GATE_WORST else ""


def skew_set(ws: Path) -> np.ndarray:
    """checkMesh's own skewFaces set beside the mesh (empty when it wrote none)."""
    from meshpipeline.engines.bodyfit import bad_cells as BC
    p = Path(ws) / "constant" / "polyMesh" / "sets" / "skewFaces"
    if not (p.exists() or p.with_name("skewFaces.gz").exists()):
        return np.zeros(0, np.int64)
    try:
        ids, _cls = BC._labels(p)
    except (OSError, ValueError):
        return np.zeros(0, np.int64)
    return np.unique(ids)


def mend(ws: Path, faces=None, *, limit: float = SKEW_LIMIT, aim: float = SKEW_AIM) -> dict:
    """LAD-cfd-tmp83 on the case's polyMesh: the faces checkMesh set as highly skewed (or `faces`) mended where they
    are; the points file rewritten only when a point moved. Never raises: a mend that cannot run leaves the mesh as
    it was and says why. {} when there was nothing to mend."""
    from meshpipeline.engines import cfd_cell_measures as CM
    from meshpipeline.engines.bodyfit.hexcore_block import write_points
    if not ENABLED[0]:
        return {}
    bad = skew_set(ws) if faces is None else np.unique(np.asarray(faces, np.int64))
    if not len(bad):
        return {}
    try:
        m = CM.read(ws)
        if m is None:
            return {"rule": RULE, "changed": False, "faces_asked": int(len(bad)), "why": "the mesh could not be read"}
        X, rec = mend_points(m, bad, layer_cells=CM.kind_of_cells(m) == 1, limit=limit, aim=aim)
        if rec.get("changed"):
            pm = Path(ws) / "constant" / "polyMesh"
            src = pm / "points" if (pm / "points").exists() else pm / "points.gz"
            shutil.copyfile(src, Path(ws) / (BACKUP + (".gz" if src.suffix == ".gz" else "")))
            write_points(pm, X)
        return rec
    except (MemoryError, ValueError, IndexError, OSError) as exc:
        logger.warning("skew mend: not run", exc_info=True)
        return {"rule": RULE, "changed": False, "faces_asked": int(len(bad)),
                "why": f"{type(exc).__name__}: {str(exc)[:160]}"}


def restore(ws: Path) -> bool:
    """The points as built put back (after a mend the check did not pass); False when there was no copy."""
    pm = Path(ws) / "constant" / "polyMesh"
    for ext in ("", ".gz"):
        b = Path(ws) / (BACKUP + ext)
        if b.exists():
            for e in ("", ".gz"):
                (pm / f"points{e}").unlink(missing_ok=True)
            shutil.move(str(b), str(pm / f"points{ext}"))
            return True
    return False


def drop_backup(ws: Path) -> None:
    for ext in ("", ".gz"):
        (Path(ws) / (BACKUP + ext)).unlink(missing_ok=True)


def words(rec: dict | None) -> str:
    """The mend's plain sentence (empty when nothing was mended)."""
    if not rec or not rec.get("changed") or not rec.get("faces_mended"):
        return ""
    n = int(rec["faces_mended"])
    one = n == 1
    near = rec.get("places_mm") or []
    where = f" (near {', '.join(f'{v:g}' for v in near[0])} mm)" if near else ""
    layers = (f" Wall-layer cells there changed height by up to {float(rec.get('moved_max_mm') or 0):.2g} mm; "
              "the wall itself did not move." if rec.get("layers_moved") else " The wall itself did not move.")
    left = int(rec.get("faces_left") or 0)
    rest = (f" {left} more could not be squared without making the cells round {'it' if left == 1 else 'them'} "
            "worse." if left else "")
    return (f"{n} cell face{'' if one else 's'} that the solver's mesh check called too skewed "
            f"{'was' if one else 'were'} squared up where {'it was' if one else 'they were'}{where}, by moving the "
            f"corners of the cells round {'it' if one else 'them'} a little.{layers}{rest}")
