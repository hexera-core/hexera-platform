# Responsibility: WALL-join2 - the last local mend of a wrapped wall that still crosses itself after every rung of the
#                 wall stage: the triangles round each crossing cut out and each hole closed again on its own rim.
# Owns: when a crossing is local (LOCAL_MAX_SHARE, LOCAL_MAX_AREA_SHARE), the rings tried, the patch, its words.
# Boundaries: never moves a triangle outside the cut patches; the wall gate's checks (gate.checks) decide whether the
#             mended wall is sound. A crossing past the local bounds is left to the stage's refusal, as before.
"""WALL-join2, A WALL THAT STILL CROSSES ITSELF AT A FEW SPOTS IS CUT OPEN AND CLOSED AGAIN THERE.

After every rung of the wall stage (mend, local re-make, graft, raw skin, wrapped skin) a wall that is closed and faces
one way but still crosses itself was refused - the hex core stepped aside for a few spots. Now, when the crossing is
local, the triangles round each crossing (ring 1, then 2, 3, 4 rings of neighbours) are cut out and each hole is
closed by a fan from its rim's centre; the first ring whose wall passes the gate (or holds only flat folds or
needles, which the fill's fold mend takes: WALL-join1) is kept, placed and told.

LOCAL (the threshold, chosen from the cases on record and stated): at most LOCAL_MAX_SHARE (0.5%) of the wall's
triangles cross, and the sound triangles cut out round them cover at most LOCAL_MAX_AREA_SHARE (1%) of its area. The cases on record:
13 crossing triangles left on a lab wall (local: a handful of spots on a wall of 10^5 - 10^6 triangles, well under
0.5%) against 1,807 on a laid skin (spread over the whole part). Past either bound a flat fan patch would change the
part's shape at more than a few spots: that wall is left to the refusal (said as widespread), never patched.
RECLOSE = [False] restores the old refusal."""
from __future__ import annotations

import numpy as np

RULE = "WALL-join2"
RECLOSE = [True]
LOCAL_MAX_SHARE = 0.005
LOCAL_MAX_AREA_SHARE = 0.01
RINGS = (1, 2, 3, 4)
PLACES = 20


def _grow(F: np.ndarray, pts: np.ndarray, rings: int) -> np.ndarray:
    from meshpipeline.cad.alpha_wrap.mend import _ring
    for _ in range(int(rings)):
        pts = _ring(F, pts)
    return pts


def _fan(V: np.ndarray, Fk: np.ndarray) -> tuple[np.ndarray, np.ndarray, list[list[float]]] | None:
    """Each boundary loop of `Fk` closed by a fan from its centre: (V, F, centres mm); None for a rim that is not a
    simple loop."""
    from meshpipeline.cad.alpha_wrap.graft import _loops
    loops = _loops(Fk)
    if loops is None or not loops:
        return None
    extra: list[np.ndarray] = []
    tris: list[np.ndarray] = []
    centres: list[list[float]] = []
    n = len(V)
    for lp in sorted(loops, key=lambda x: int(x.min())):
        c = n + len(extra)
        extra.append(V[lp].mean(axis=0))
        centres.append([round(float(v), 2) for v in extra[-1]])
        nxt = np.roll(lp, -1)
        tris.append(np.stack([nxt, lp, np.full(len(lp), c)], axis=1))
    V2 = np.vstack([V, np.asarray(extra)])
    F2 = np.vstack([Fk, *tris])
    used = np.unique(F2)
    remap = np.full(len(V2), -1, np.int64)
    remap[used] = np.arange(len(used))
    return V2[used], remap[F2], centres


def reclose(V: np.ndarray, F: np.ndarray, *, several: bool = True) -> tuple[np.ndarray, np.ndarray, dict, bool]:
    """RULE on a wall (V mm, F) that still crosses itself: (V, F, record, mended). Unmended walls come back as given."""
    from meshpipeline.cad.alpha_wrap import gate as G
    from meshpipeline.cad.alpha_wrap.mend import crossings
    from meshpipeline.cad.alpha_wrap.mesh_ops import areas, float32_round
    V = np.asarray(V, np.float64)
    F = np.asarray(F, np.int64)
    c = crossings(V, F)
    rec: dict = {"rule": RULE, "triangles": int(len(F)), "crossing_triangles": int(len(c)),
                 "max_share": LOCAL_MAX_SHARE, "max_area_share": LOCAL_MAX_AREA_SHARE, "tries": []}
    if not len(c):
        return V, F, rec, False
    if len(c) > LOCAL_MAX_SHARE * len(F):
        rec["widespread"] = True
        return V, F, rec, False
    a = areas(V, F)
    c = np.asarray(c, np.int64)
    total = float(a.sum()) - float(a[c].sum())
    seeds = np.unique(F[c].ravel())
    for rings in RINGS:
        pts = _grow(F, seeds, rings - 1)
        cut = np.isin(F, pts).any(axis=1)
        sound = cut.copy()
        sound[c] = False
        # the sound wall given up (the crossing triangles are wrong wherever they are)
        share = float(a[sound].sum()) / max(total, 1e-300)
        tr: dict = {"rings": rings, "cut_triangles": int(cut.sum()), "area_share": round(share, 6)}
        rec["tries"].append(tr)
        if share > LOCAL_MAX_AREA_SHARE:
            rec["widespread"] = True
            break
        got = _fan(V, F[~cut])
        if got is None:
            tr["why"] = "rim not one loop"
            continue
        V2, F2, centres = got
        V2 = float32_round(V2)
        ck = G.checks(V2, F2, several=several)
        tr.update(passes=bool(ck["passes"]), folds_only=bool(G.only_folds(ck)),
                  crossing_after=int(ck.get("crossing_triangles") or 0))
        if ck["passes"] or G.only_folds(ck):
            rec.update(mended=True, rings=rings, patches=len(centres), places=centres[:PLACES],
                       cut_triangles=int(cut.sum()), area_share=round(share, 6), checks=ck, words=words(len(centres),
                                                                                                    centres))
            return V2, F2, rec, True
    return V, F, rec, False


def words(n: int, places: list) -> str:
    """The plain sentence for a wall closed again at `n` spots (places in mm)."""
    near = "; ".join(f"({p[0]:g}, {p[1]:g}, {p[2]:g}) mm" for p in places[:3])
    more = f" and {n - 3} more" if n > 3 else ""
    return (f"The wrapped wall crossed itself at {n} spot{'' if n == 1 else 's'} (near {near}{more}); the triangles "
            "there were cut out and the hole closed again, the rest of the wall unchanged.")
