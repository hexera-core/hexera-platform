# Responsibility: WRAP-3 - pull the wrap's skin back onto the file's wetted faces where the file is sound, and undo any
# move that folds, collapses or crosses the skin.
# Owns: which skin points move (reach, nearer-to-an-inner-face, facing), the put-backs and their record.
# Boundaries: moves points only - the skin's triangles are never changed, so a closed skin stays closed; millimetres.
# Collaborates with: cad/alpha_wrap/measure.py (the wetted faces), engines/bodyfit/bodyfit_mesh.wall_crossings (the
# crossing test), cad/alpha_wrap/stage.py.
"""WRAP-3: THE PROJECTION BACK.

The alpha wrap lies `offset` outside the file everywhere and rounds what is smaller than alpha. Where the file is sound
the skin can sit ON it: every skin point within REACH_OFFSETS x offset of a wetted face moves to the nearest point of
it - unless a face the flow never wets (an inner shell, a seam inside the body) is nearer (it would pull the skin in),
or the face does not face the skin's way (|cos| under FACING_COS: a sharp edge's other side). Then every skin triangle
that flipped (turned more than FLIP_DEG) or collapsed (under COLLAPSE_SHARE of its area) gets its moved corners put
back, until none; then points that landed on one spot; then every triangle that crosses another (the crossing test the
CAD-fitted wall uses), its corners put back, widening to the ring after PUTBACK_RING_AFTER rounds.
"""
from __future__ import annotations

import numpy as np

RULE = "WRAP-3"
REACH_OFFSETS = 3.0
FACING_COS = 0.5
FLIP_DEG = 75.0
COLLAPSE_SHARE = 0.05
CROSS_ROUNDS = 12
PUTBACK_RING_AFTER = 6


def _vertex_normals(V: np.ndarray, F: np.ndarray) -> np.ndarray:
    n = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    vn = np.zeros_like(V)
    for k in range(3):
        np.add.at(vn, F[:, k], n)
    return vn / np.maximum(np.linalg.norm(vn, axis=1), 1e-300)[:, None]


def project_back(V: np.ndarray, F: np.ndarray, T_in: np.ndarray, wet: np.ndarray, offset: float, *,
                 reach_offsets: float = REACH_OFFSETS) -> tuple[np.ndarray, dict]:
    """(new points, record): the skin (V, F) pulled onto the file's wetted triangles T_in[wet] (mm), from up to
    reach_offsets offsets away (WRAP-7's inside wrap reaches farther: its rounded corners)."""
    from scipy.spatial import cKDTree

    from meshpipeline.cad.inside_space import _closest_on_triangles
    from meshpipeline.cad.surface_wrap import SurfaceDistance
    from meshpipeline.engines.bodyfit.bodyfit_mesh import wall_crossings

    V = np.asarray(V, np.float64)
    F = np.asarray(F, np.int64)
    T_in = np.asarray(T_in, np.float64).reshape(-1, 3, 3)
    reach = float(reach_offsets) * float(offset)
    rec: dict = {"rule": RULE, "skin_points": int(len(V)), "reach_mm": reach}
    Tw = T_in[wet]
    if not len(Tw):
        rec["moved"] = 0
        return V.copy(), rec
    spacing = max(reach, float(np.ptp(Tw.reshape(-1, 3), axis=0).max()) / 300.0)
    sdE = SurfaceDistance(Tw, spacing)
    dE, iE = sdE.query(V)
    Q = _closest_on_triangles(V, Tw[iE])
    nE = np.cross(Tw[iE, 1] - Tw[iE, 0], Tw[iE, 2] - Tw[iE, 0])
    nE /= np.maximum(np.linalg.norm(nE, axis=1), 1e-300)[:, None]
    ok = dE <= reach
    rec["within_reach"] = int(ok.sum())
    Ti = T_in[~wet]
    if len(Ti):
        dI, _ = SurfaceDistance(Ti, spacing).query(V[ok])
        inner = np.zeros(len(V), bool)
        inner[np.flatnonzero(ok)] = dI < dE[ok] - 1e-9
        rec["kept_inner_nearer"] = int(inner.sum())
        ok &= ~inner
    vn = _vertex_normals(V, F)
    facing = np.abs(np.einsum("ij,ij->i", vn, nE)) >= FACING_COS
    rec["kept_not_facing"] = int((ok & ~facing).sum())
    ok &= facing
    V2 = V.copy()
    V2[ok] = Q[ok]
    moved = ok.copy()
    n0 = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    a0 = np.linalg.norm(n0, axis=1)
    rounds = 0
    for _ in range(30):
        rounds += 1
        n1 = np.cross(V2[F[:, 1]] - V2[F[:, 0]], V2[F[:, 2]] - V2[F[:, 0]])
        a1 = np.linalg.norm(n1, axis=1)
        cosv = np.einsum("ij,ij->i", n0, n1) / np.maximum(a0 * a1, 1e-300)
        bad = (cosv < np.cos(np.radians(FLIP_DEG))) | (a1 < COLLAPSE_SHARE * a0)
        back = np.unique(F[bad].ravel())
        back = back[moved[back]]
        if not len(back):
            break
        V2[back] = V[back]
        moved[back] = False
    rec["fold_rounds"] = rounds
    tol = 1e-6 * float(np.ptp(V, axis=0).max())
    for _ in range(5):
        pr = cKDTree(V2).query_pairs(tol, output_type="ndarray")
        back = np.unique(pr.ravel()) if len(pr) else np.zeros(0, np.int64)
        back = back[moved[back]]
        if not len(back):
            break
        V2[back] = V[back]
        moved[back] = False
    crossing_rounds: list[int] = []
    for k in range(CROSS_ROUNDS):
        c = wall_crossings(V2, F)
        crossing_rounds.append(int(len(c)))
        if not len(c):
            break
        back = np.unique(F[c].ravel())
        if k >= PUTBACK_RING_AFTER:
            back = np.unique(F[np.isin(F, back).any(axis=1)].ravel())
        back = back[moved[back]]
        if not len(back):
            break
        V2[back] = V[back]
        moved[back] = False
    rec["crossing_rounds"] = crossing_rounds
    rec["moved"] = int(moved.sum())
    rec["moved_share"] = round(float(moved.mean()) if len(moved) else 0.0, 4)
    if moved.any():
        rec["move_p50_p95_max_mm"] = [round(float(np.percentile(dE[moved], q)), 5) for q in (50, 95, 100)]
    return V2, rec


__all__ = ["REACH_OFFSETS", "RULE", "project_back"]
