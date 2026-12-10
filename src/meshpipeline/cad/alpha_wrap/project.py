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
#: WALL-tmp24, SEAMS NARROWER THAN A WALL CELL ARE BRIDGED: a laid point whose outward side meets the laid skin's own
#: facing side within the bridge width (the skin laid down both walls of a seam, a slit between two parts, a groove)
#: stays on the wrapped surface, which spans the seam's mouth - a gap that narrow holds no cell of the mesh, only flat
#: ones (owner shape B, 5 Dec: about 2,300 fill cells past 70 degrees, worst 89.8, all inside seams 0.2-0.3 mm wide at
#: their mouths). Measured from the laid skin alone: from each laid point, half the width out along its normal, the
#: nearest skin face faces back at it. A few rounds: a point put back changes its neighbours' normals
BRIDGE_RULE = "WALL-tmp24"
BRIDGE_ROUNDS = 3
BRIDGE_FACING_COS = -0.5
#: ...and a seam whose walls close to zero like a wedge: its root, where the walls meet and none faces another, is
#: bridged with them - a laid point joined by an edge to the seam's bridged walls (up to BRIDGE_ROOT_RINGS rings) whose
#: skin, half the width out along its normal, is nearer than BRIDGE_WEDGE_SHARE of that step (the space in front of it
#: narrower than the width). Joined to the walls only: by a wide groove's square inside corner the same nearness is the
#: part's own corner and stays laid
BRIDGE_WEDGE_SHARE = 0.5
BRIDGE_ROOT_RINGS = 8


def _vertex_normals(V: np.ndarray, F: np.ndarray) -> np.ndarray:
    n = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    vn = np.zeros_like(V)
    for k in range(3):
        np.add.at(vn, F[:, k], n)
    return vn / np.maximum(np.linalg.norm(vn, axis=1), 1e-300)[:, None]


def narrow_gap_points(V2: np.ndarray, F: np.ndarray, gap_mm: float, among: np.ndarray | None = None) -> np.ndarray:
    """WALL-tmp24: the points of the closed skin (V2, F) whose outward side meets the skin's own facing side within
    `gap_mm` - the skin's two walls of a gap narrower than that - and the root between such walls, where they close
    in like a wedge (BRIDGE_WEDGE_SHARE); a boolean per point; only `among` are looked at."""
    from meshpipeline.cad.surface_wrap import SurfaceDistance
    V2 = np.asarray(V2, np.float64)
    F = np.asarray(F, np.int64)
    out = np.zeros(len(V2), bool)
    idx = np.arange(len(V2)) if among is None else np.flatnonzero(among)
    if not len(idx) or not len(F) or gap_mm <= 0:
        return out
    vn = _vertex_normals(V2, F)
    T = V2[F]
    nt = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    nt /= np.maximum(np.linalg.norm(nt, axis=1), 1e-300)[:, None]
    h = 0.5 * float(gap_mm)
    q = V2[idx] + h * vn[idx]
    # (sampled finer than the gap: a long triangle across from a point is found by its samples)
    d, it = SurfaceDistance(T, max(h, 1e-9)).query(q)
    out[idx] = np.einsum("ij,ij->i", vn[idx], nt[it]) < BRIDGE_FACING_COS
    close = np.zeros(len(V2), bool)
    close[idx] = (d < BRIDGE_WEDGE_SHARE * h) & ~out[idx]
    if out.any() and close.any():
        # the wedge's root: the close-in points joined by an edge to the bridged walls, ring by ring
        E = np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
        E = E[close[E[:, 0]] | close[E[:, 1]]]
        for _ in range(BRIDGE_ROOT_RINGS):
            grow = np.zeros(len(V2), bool)
            grow[E[out[E[:, 0]], 1]] = True
            grow[E[out[E[:, 1]], 0]] = True
            grow &= close & ~out
            if not grow.any():
                break
            out |= grow
    return out


def project_back(V: np.ndarray, F: np.ndarray, T_in: np.ndarray, wet: np.ndarray, offset: float, *,
                 reach_offsets: float = REACH_OFFSETS, bridge_mm: float | None = None,
                 overlaps: bool = False) -> tuple[np.ndarray, dict]:
    """(new points, record): the skin (V, F) pulled onto the file's wetted triangles T_in[wet] (mm), from up to
    reach_offsets offsets away (WRAP-7's inside wrap reaches farther: its rounded corners). `bridge_mm` (WALL-tmp24):
    seams narrower than it stay bridged by the wrapped surface. `overlaps` (PUT-1): the put-back is undone round
    triangles laid over another in its plane too (mend.crossings, the wall gate's own test), not only round true
    crossings - two sheets put back on one CAD face lie flat on each other, and the gate cannot part them again."""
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
    if bridge_mm:
        # WALL-tmp24: points laid down the walls of a seam narrower than bridge_mm put back on the wrapped surface
        bridged = np.zeros(len(V), bool)
        for _ in range(BRIDGE_ROUNDS):
            nar = narrow_gap_points(V2, F, float(bridge_mm), among=moved)
            if not nar.any():
                break
            V2[nar] = V[nar]
            moved[nar] = False
            bridged |= nar
        rec["bridged"] = _bridged_record(F, bridged, float(bridge_mm))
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
    if overlaps:
        from meshpipeline.cad.alpha_wrap.mend import crossings as _gate_crossings
    for k in range(CROSS_ROUNDS):
        c = _gate_crossings(V2, F) if overlaps else wall_crossings(V2, F)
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


def _bridged_record(F: np.ndarray, bridged: np.ndarray, gap_mm: float) -> dict:
    """WALL-tmp24's record: the width, the points kept on the wrapped surface and the places (groups of them)."""
    n = int(bridged.sum())
    places = 0
    if n:
        import scipy.sparse as sp
        from scipy.sparse.csgraph import connected_components
        E = np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
        E = E[bridged[E[:, 0]] & bridged[E[:, 1]]]
        g = sp.coo_matrix((np.ones(len(E)), (E[:, 0], E[:, 1])), shape=(len(bridged), len(bridged)))
        _k, lab = connected_components(g, directed=False)
        places = int(len(np.unique(lab[bridged])))
    return {"rule": BRIDGE_RULE, "gap_mm": round(gap_mm, 4), "points": n, "places": places}


def bridged_words(rec: dict | None) -> str:
    """WALL-tmp24's sentence ('' when nothing was bridged)."""
    if not isinstance(rec, dict) or not int(rec.get("points") or 0):
        return ""
    k = int(rec.get("places") or 0)
    return (f"Seams narrower than {float(rec['gap_mm']):.2g} mm were bridged over at {k:,} place"
            f"{'s' if k != 1 else ''}: the wall spans their mouths, as no mesh cell fits inside them.")


__all__ = ["BRIDGE_RULE", "REACH_OFFSETS", "RULE", "bridged_words", "narrow_gap_points", "project_back"]
