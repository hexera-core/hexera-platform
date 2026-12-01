# Responsibility: The small triangle-surface facts and file steps the wrap's stages share: weld, edges, pieces,
# enclosed volume, triangle quality, binary STL in and out.
# Boundaries: pure numpy / scipy; no stage decides anything here.
# Collaborates with: every module of cad/alpha_wrap.
from __future__ import annotations

from pathlib import Path

import numpy as np


def weld(tris: np.ndarray, *, tol: float = 0.0) -> tuple[np.ndarray, np.ndarray]:
    """(V, F) from triangles (n, 3, 3): equal corners shared (within `tol` when > 0, on a grid of that size), triangles
    that lost a corner dropped."""
    P = np.asarray(tris, dtype=np.float64).reshape(-1, 3)
    if not len(P):
        return np.zeros((0, 3)), np.zeros((0, 3), np.int64)
    key = np.rint(P / tol).astype(np.int64) if tol > 0 else P
    _u, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
    V = P[first]
    F = inv.reshape(-1, 3).astype(np.int64)
    keep = (F[:, 0] != F[:, 1]) & (F[:, 1] != F[:, 2]) & (F[:, 0] != F[:, 2])
    return V, F[keep]


def edges(F: np.ndarray) -> np.ndarray:
    """(3m, 2) directed edges of every triangle, in winding order."""
    F = np.asarray(F, np.int64)
    return np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])


def edge_use(F: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(unique undirected edges (k, 2), how many triangles use each)."""
    u, cnt = np.unique(np.sort(edges(F), axis=1), axis=0, return_counts=True)
    return u, cnt


def open_and_shared(F: np.ndarray) -> tuple[int, int]:
    """(edges used by one triangle, edges used by more than two)."""
    if not len(F):
        return 0, 0
    _u, cnt = edge_use(F)
    return int((cnt == 1).sum()), int((cnt > 2).sum())


def pieces(F: np.ndarray, nv: int) -> np.ndarray:
    """Per triangle, the label of the edge-connected piece it belongs to."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    F = np.asarray(F, np.int64)
    if not len(F):
        return np.zeros(0, np.int64)
    m = len(F)
    # faces joined through shared edges (a non-manifold edge joins its faces in a chain: still one piece)
    E = np.sort(edges(F), axis=1)
    fid = np.repeat(np.arange(m)[None, :], 3, axis=0).ravel()
    o = np.lexsort((E[:, 1], E[:, 0]))
    Es, fs = E[o], fid[o]
    same = np.all(Es[1:] == Es[:-1], axis=1)
    a, b = fs[:-1][same], fs[1:][same]
    adj = coo_matrix((np.ones(len(a)), (a, b)), shape=(m, m))
    _n, lab = connected_components(adj, directed=False)
    return lab.astype(np.int64)


def volumes(V: np.ndarray, F: np.ndarray, lab: np.ndarray | None = None) -> np.ndarray:
    """Signed enclosed volume of each piece (positive = outward normals), indexed by piece label."""
    F = np.asarray(F, np.int64)
    lab = pieces(F, len(V)) if lab is None else lab
    v6 = np.einsum("ij,ij->i", V[F[:, 0]], np.cross(V[F[:, 1]], V[F[:, 2]]))
    out = np.zeros(int(lab.max()) + 1 if len(lab) else 0)
    np.add.at(out, lab, v6 / 6.0)
    return out


def areas(V: np.ndarray, F: np.ndarray) -> np.ndarray:
    return 0.5 * np.linalg.norm(np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]]), axis=1)


def quality(V: np.ndarray, F: np.ndarray) -> np.ndarray:
    """Per triangle q = 2 r_in / R_circ (1 equilateral, 0 degenerate)."""
    a, b, c = (np.linalg.norm(V[F[:, (k + 1) % 3]] - V[F[:, k]], axis=1) for k in range(3))
    s = 0.5 * (a + b + c)
    ar2 = np.maximum(s * (s - a) * (s - b) * (s - c), 0.0)
    return 8.0 * ar2 / np.maximum(s * a * b * c, 1e-300)


def keep_main_outward(V: np.ndarray, F: np.ndarray, *, share: float = 1e-6) -> tuple[np.ndarray, np.ndarray, dict]:
    """Only the pieces holding real volume, each turned outward: a wrap may leave tiny inward bubbles (a mesher then
    sees several regions bounded by one surface). Pieces with |volume| under `share` of the largest are dropped."""
    lab = pieces(F, len(V))
    vol = volumes(V, F, lab)
    rec: dict = {"pieces": int(len(vol))}
    if not len(vol):
        return V, F, rec
    vmax = float(np.abs(vol).max())
    keep_lab = np.flatnonzero(np.abs(vol) > share * vmax)
    # a piece with NEGATIVE volume that is large is an inward-facing skin: turned
    F = F.copy()
    for k in keep_lab:
        if vol[k] < 0:
            sel = lab == k
            F[sel] = F[sel][:, [0, 2, 1]]
    drop = np.setdiff1d(np.arange(len(vol)), keep_lab)
    rec["pieces_dropped"] = int(len(drop))
    if len(drop):
        rec["dropped_volumes"] = [float(vol[k]) for k in drop[:8]]
    F = F[np.isin(lab, keep_lab)]
    used = np.unique(F)
    remap = -np.ones(len(V), np.int64)
    remap[used] = np.arange(len(used))
    return V[used], remap[F], rec


def read_stl(path: Path | str) -> np.ndarray:
    """Triangles (n, 3, 3) of a binary or ASCII STL, in the file's own units."""
    from meshpipeline.cad.stl_io import read_stl_triangles
    return np.asarray(read_stl_triangles(Path(path)), dtype=np.float64).reshape(-1, 3, 3)


def write_stl(path: Path | str, V: np.ndarray, F: np.ndarray) -> None:
    """A binary STL of (V, F) - float32, as every STL is."""
    F = np.asarray(F, np.int64)
    T = np.asarray(V, np.float64)[F]
    n = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    ln = np.linalg.norm(n, axis=1)
    n = np.where(ln[:, None] > 0, n / np.maximum(ln, 1e-300)[:, None], 0.0)
    rec = np.zeros(len(F), dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]))
    rec["n"] = n
    rec["v"] = T
    with open(path, "wb") as fh:
        fh.write(b"hexera wrap".ljust(80, b" "))
        fh.write(np.uint32(len(F)).tobytes())
        fh.write(rec.tobytes())


def read_wall(path: Path | str) -> tuple[np.ndarray, np.ndarray]:
    """(V, F) of a binary STL welded exactly (as engines/bodyfit/bodyfit_mesh._read_wall welds it)."""
    raw = Path(path).read_bytes()
    n = int(np.frombuffer(raw[80:84], dtype="<u4")[0])
    rec = np.frombuffer(raw[84:84 + 50 * n], dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]))
    tri = rec["v"].astype(float)
    V, inv = np.unique(tri.reshape(-1, 3), axis=0, return_inverse=True)
    return V, inv.reshape(-1, 3).astype(np.int64)


def float32_round(V: np.ndarray) -> np.ndarray:
    """The points as a binary STL stores them (float32): a wall is judged as the mesher will read it."""
    return np.asarray(V, np.float32).astype(np.float64)


__all__ = ["areas", "edge_use", "edges", "float32_round", "keep_main_outward", "open_and_shared", "pieces", "quality",
           "read_stl", "read_wall", "volumes", "weld", "write_stl"]
