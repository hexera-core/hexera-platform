# Responsibility: Measure the wrap against the file it wraps: which of the file's faces the flow wets, how far the wall
# lies from the file and the wetted file from the wall, how much sharp edges are rounded, where the wall bridged.
# Owns: the wetted-face reading (a cube flood from outside) and the distance numbers every wrap sentence quotes.
# Boundaries: numpy / scipy over triangles in millimetres; exact point-to-triangle distances (cad/surface_wrap's
# SurfaceDistance). It measures; it moves nothing.
# Collaborates with: cad/alpha_wrap/project.py (the wetted faces it projects onto), cad/alpha_wrap/stage.py (the
# numbers), cad/alpha_wrap/words.py (the sentences).
"""THE WRAP'S MEASURES (WRAP-6 quotes them).

WETTED FACES: the file is drawn into a grid of cubes; the free cubes joined to the grid's border are the air round the
body. A face is wetted when a point just off either side of it lies in that air - the inside of overlapping shells,
faces that cross inside the body and cracks narrower than a cube are not. Only wetted faces count against the wall:
the flow never sees the rest.

THE DISTANCES, both ways and in millimetres: the wall from the file (its points and face centres, the 95th percentile by
area and the worst), the wetted file from the wall (points spread evenly over the wetted faces: the 95th percentile and
the worst - a gap the wall sealed or a detail it smoothed over shows here), the file's sharp edges (faces meeting at
over 40 degrees) from the wall (how much they are rounded), and the spots where the wetted file lies farther than a
threshold from the wall.
"""
from __future__ import annotations

import numpy as np

#: at most this many cubes in the wetted-face grid; the cube grows to keep within it
WET_GRID_CUBES = 24_000_000
#: input points spread over the wetted faces for the input-to-wall reading
GAP_SAMPLES = 250_000
#: a sharp edge: two wetted faces meeting at more than this (degrees between their normals)
SHARP_DEG = 40.0
#: spots: wetted file farther than this many wrap offsets from the wall
SPOT_OFFSETS = 10.0
MAX_SPOTS = 12


def _grid(lo: np.ndarray, hi: np.ndarray, h: float) -> tuple[np.ndarray, float, tuple[int, int, int]]:
    span = np.maximum(hi - lo, 1e-9)
    h = max(float(h), float((np.prod(span) / WET_GRID_CUBES) ** (1.0 / 3.0)))
    origin = lo - 2.5 * h
    shape = tuple(int(x) for x in np.ceil((span + 5.0 * h) / h).astype(np.int64) + 1)
    return origin, h, shape  # type: ignore[return-value]


def wetted_faces(T: np.ndarray, cube: float) -> tuple[np.ndarray, dict]:
    """(bool per triangle of T (n, 3, 3) - the flow wets it, record). `cube`: the wanted cube size (mm)."""
    from scipy import ndimage

    from meshpipeline.cad.surface_wrap import _samples
    T = np.asarray(T, np.float64).reshape(-1, 3, 3)
    pts = T.reshape(-1, 3)
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    origin, h, shape = _grid(lo, hi, cube)
    solid = np.zeros(shape, dtype=bool)
    sp, _own = _samples(T, 0.5 * h)
    ijk = np.clip(np.rint((sp - origin) / h).astype(np.int64), 0, np.asarray(shape) - 1)
    solid[ijk[:, 0], ijk[:, 1], ijk[:, 2]] = True
    lab, _n = ndimage.label(~solid)
    border = np.unique(np.concatenate([lab[0].ravel(), lab[-1].ravel(), lab[:, 0].ravel(), lab[:, -1].ravel(),
                                       lab[:, :, 0].ravel(), lab[:, :, -1].ravel()]))
    border = border[border > 0]
    air = np.isin(lab, border)
    del lab
    c = T.mean(axis=1)
    n = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    nl = np.linalg.norm(n, axis=1)
    ok = nl > 0
    n[ok] /= nl[ok][:, None]
    wet = np.zeros(len(T), bool)
    for s in (1.0, -1.0):
        q = np.clip(np.rint((c + s * 1.5 * h * n - origin) / h).astype(np.int64), 0, np.asarray(shape) - 1)
        wet |= air[q[:, 0], q[:, 1], q[:, 2]]
    wet &= ok
    a = 0.5 * nl
    rec = {"cube_mm": round(h, 6), "grid": list(shape), "wetted_faces": int(wet.sum()), "faces": int(len(T)),
           "wetted_area_share": round(float(a[wet].sum() / max(a.sum(), 1e-300)), 4)}
    return wet, rec


#: a wetted face counts against the wall when it lies within this many wrap sizes of the wrap: farther, it sits behind
#: an opening the wrap sealed (a grille slot, a wheel-arch gap) and the mesh's air never reaches it
SEALED_ALPHAS = 2.0


def behind_sealed(T: np.ndarray, wet: np.ndarray, V: np.ndarray, F: np.ndarray, alpha: float) -> tuple[np.ndarray, dict]:
    """(the wetted faces the wrap's air reaches, record): wetted faces whose centre lies farther than SEALED_ALPHAS x
    alpha from the wrap are behind an opening the wrap sealed - left out of the wall's distances and said as a share."""
    from meshpipeline.cad.surface_wrap import SurfaceDistance
    T = np.asarray(T, np.float64).reshape(-1, 3, 3)
    keep = wet.copy()
    rec: dict = {"sealed_reach_mm": round(SEALED_ALPHAS * float(alpha), 6)}
    if not wet.any():
        rec["behind_sealed_share"] = 0.0
        return keep, rec
    spacing = max(float(alpha), float(np.ptp(V, axis=0).max()) / 300.0)
    d, _t = SurfaceDistance(V[F], spacing).query(T[wet].mean(axis=1))
    far = d > SEALED_ALPHAS * float(alpha)
    idx = np.flatnonzero(wet)
    keep[idx[far]] = False
    a = 0.5 * np.linalg.norm(np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]), axis=1)
    rec["behind_sealed_share"] = round(float(a[idx[far]].sum() / max(float(a[wet].sum()), 1e-300)), 5)
    rec["behind_sealed_faces"] = int(far.sum())
    return keep, rec


def _wq(x: np.ndarray, w: np.ndarray, q: float) -> float:
    if not len(x):
        return 0.0
    o = np.argsort(x)
    c = np.cumsum(w[o]) / max(float(w.sum()), 1e-300)
    return float(x[o][min(int(np.searchsorted(c, q)), len(x) - 1)])


def sample_points(T: np.ndarray, n: int, *, seed: int = 3) -> np.ndarray:
    """`n` points spread evenly by area over the triangles (seeded: the same points every run)."""
    T = np.asarray(T, np.float64).reshape(-1, 3, 3)
    a = 0.5 * np.linalg.norm(np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]), axis=1)
    if not len(T) or a.sum() <= 0:
        return np.zeros((0, 3))
    rng = np.random.default_rng(seed)
    pick = rng.choice(len(T), size=int(n), replace=True, p=a / a.sum())
    r1, r2 = rng.random(int(n)), rng.random(int(n))
    f = r1 + r2 > 1.0
    r1[f], r2[f] = 1.0 - r1[f], 1.0 - r2[f]
    A, B, C = T[pick, 0], T[pick, 1], T[pick, 2]
    return A + r1[:, None] * (B - A) + r2[:, None] * (C - A)


def sharp_edge_points(T: np.ndarray, *, per_edge: int = 5) -> np.ndarray:
    """Points along the edges where two triangles of T meet at over SHARP_DEG degrees (welded corners)."""
    from meshpipeline.cad.alpha_wrap.mesh_ops import weld
    V, F = weld(T)
    if not len(F):
        return np.zeros((0, 3))
    E = np.sort(np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1)
    fid = np.tile(np.arange(len(F)), 3)
    o = np.lexsort((E[:, 1], E[:, 0]))
    Es, fs = E[o], fid[o]
    same = np.flatnonzero(np.all(Es[1:] == Es[:-1], axis=1))
    if not len(same):
        return np.zeros((0, 3))
    n = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    n /= np.maximum(np.linalg.norm(n, axis=1), 1e-300)[:, None]
    fa, fb = fs[same], fs[same + 1]
    # |cos|: the file's faces are not reliably oriented, so a fold reads as sharp either way
    cos = np.abs(np.einsum("ij,ij->i", n[fa], n[fb]))
    sharp = cos < np.cos(np.radians(SHARP_DEG))
    e = Es[same][sharp]
    if not len(e):
        return np.zeros((0, 3))
    t = np.linspace(0.0, 1.0, per_edge)[:, None, None]
    return (V[e[:, 0]][None] * (1 - t) + V[e[:, 1]][None] * t).reshape(-1, 3)


def distances(T_in: np.ndarray, wet: np.ndarray, V: np.ndarray, F: np.ndarray, *, offset: float,
              samples: int = GAP_SAMPLES) -> dict:
    """THE NUMBERS (mm): the wall (V, F) against the file's triangles T_in, its wetted faces `wet`."""
    from scipy import ndimage

    from meshpipeline.cad.alpha_wrap.mesh_ops import areas
    from meshpipeline.cad.surface_wrap import SurfaceDistance
    T_in = np.asarray(T_in, np.float64).reshape(-1, 3, 3)
    diag = float(np.linalg.norm(T_in.reshape(-1, 3).max(axis=0) - T_in.reshape(-1, 3).min(axis=0)))
    spacing = diag / 300.0
    out: dict = {}
    # the wall from the file
    sd_in = SurfaceDistance(T_in, spacing)
    cen = V[F].mean(axis=1)
    dc, _t = sd_in.query(cen)
    dv, _t = sd_in.query(V)
    aw = areas(V, F)
    out["wall_to_file_p95_mm"] = round(_wq(dc, aw, 0.95), 5)
    out["wall_to_file_max_mm"] = round(float(max(dc.max(), dv.max())), 5)
    # the wetted file from the wall
    sd_wall = SurfaceDistance(V[F], spacing)
    Tw = T_in[wet]
    if len(Tw):
        P = sample_points(Tw, samples)
        dP, _t = sd_wall.query(P)
        out["file_to_wall_p95_mm"] = round(float(np.percentile(dP, 95)), 5)
        out["file_to_wall_p50_mm"] = round(float(np.percentile(dP, 50)), 5)
        out["file_to_wall_max_mm"] = round(float(dP.max()), 5)
        lim = SPOT_OFFSETS * float(offset)
        out["spot_threshold_mm"] = round(lim, 5)
        far = dP > lim
        out["file_area_share_past_spot"] = round(float(far.mean()), 5)
        spots: list[dict] = []
        if far.any():
            Q, dq = P[far], dP[far]
            g = max(3.0 * lim, diag / 200.0)
            ijk = np.floor((Q - Q.min(axis=0)) / g).astype(np.int64)
            vol = np.zeros(tuple(ijk.max(axis=0) + 1), bool)
            vol[tuple(ijk.T)] = True
            lab, nl = ndimage.label(vol, structure=np.ones((3, 3, 3)))
            pl = lab[tuple(ijk.T)]
            for k in range(1, nl + 1):
                s = pl == k
                spots.append({"centre_mm": [round(float(x), 2) for x in Q[s].mean(axis=0)],
                              "size_mm": round(float(np.linalg.norm(np.ptp(Q[s], axis=0))), 2),
                              "max_mm": round(float(dq[s].max()), 3), "share": round(float(s.sum() / len(P)), 6)})
            spots.sort(key=lambda s: -s["max_mm"] * s["share"])
        out["spots"] = spots[:MAX_SPOTS]
        out["spot_count"] = len(spots)
        E = sharp_edge_points(Tw)
        if len(E):
            dE, tE = sd_wall.query(E)
            out["sharp_edges_p95_mm"] = round(float(np.percentile(dE, 95)), 5)
            out["sharp_edges_max_mm"] = round(float(dE.max()), 5)
            out["sharp_edges"] = sharp_edge_sides(E, dE, tE, V, F)
    return out


def sharp_edge_sides(E: np.ndarray, dE: np.ndarray, tE: np.ndarray, V: np.ndarray, F: np.ndarray) -> dict:
    """WALL-tmp16's yardstick: the file's sharp-edge points split by the side of the wall they lie on - outside it (an
    outer edge the wall rounds off) or inside it (an inside corner the wall bridges) - each side's distance p50 / p90
    (mm), against the wall's median edge (its cell). The side is read on the nearest wall face (the wall is closed and
    outward)."""
    from meshpipeline.cad.inside_space import _closest_on_triangles
    tE = np.asarray(tE, np.int64)
    n = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    n /= np.maximum(np.linalg.norm(n, axis=1), 1e-300)[:, None]
    Q = _closest_on_triangles(E, V[F[tE]])
    side = np.einsum("ij,ij->i", E - Q, n[tE])
    edge = float(np.median(np.linalg.norm(V[F[:, 1]] - V[F[:, 0]], axis=1))) if len(F) else 0.0
    rec: dict = {"wall_edge_p50_mm": round(edge, 5)}
    for name, m in (("outer", side >= 0), ("inside_corner", side < 0)):
        rec[f"{name}_points"] = int(m.sum())
        if m.any():
            rec[f"{name}_p50_mm"] = round(float(np.percentile(dE[m], 50)), 5)
            rec[f"{name}_p90_mm"] = round(float(np.percentile(dE[m], 90)), 5)
    return rec


__all__ = ["GAP_SAMPLES", "SHARP_DEG", "distances", "sample_points", "sharp_edge_points", "wetted_faces"]
