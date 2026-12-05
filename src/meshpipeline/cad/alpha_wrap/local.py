# Responsibility: WALL-tmp16 - a re-meshed wall that still crosses itself after the mend (WALL-tmp5) is re-made round
# each crossing only: there its points go back onto the plain laid skin (no traced edge) and the re-mesher re-makes those
# triangles; every other triangle is held exactly as it was.
# Owns: the rings round the crossings, the held triangles, the local re-mesh call, the record and the words.
# Boundaries: mmgs (the image's own build, as WRAP-4) runs on the whole wall with every triangle outside the rings
# required; millimetres; a ring that still crosses is widened, LOCAL_RINGS rounds; nothing here ends a run (the caller's
# last rungs stay as they were).
# Collaborates with: cad/alpha_wrap/stage.py (_clean_wall, after the mend), cad/alpha_wrap/remesh.py (the mmgs files),
# cad/alpha_wrap/mend.py (the crossing test and the facing-aware hold).
"""WALL-tmp16: A CROSSING RE-MADE WHERE IT IS, THE TRACED EDGES KEPT EVERYWHERE ELSE.

The traced sharp edges (LAD-cfd-tmp18) make the re-mesher fold the wall at a few narrow places - a collar's 2-4 mm step
under 1.3 mm triangles, an inside corner (lab vehicle, 4 Dec: 150-163 crossing triangles at about 20 places, the mend
moving points only left 82-121). Until now the whole wall was then made again without any traced edge. Here only the
triangles within a few rings of each crossing are re-made: their free points are put on the plain laid skin (the wrap
laid onto the file without traced edges, which the gate passes), and the re-mesher re-makes that patch with no edge
kept inside it while every triangle outside is required (left exactly as it was). Still crossing: the rings widen
(LOCAL_RINGS). Said as "sharp edges kept except at N small spots"."""
from __future__ import annotations

import time
from pathlib import Path

import numpy as np

RULE = "WALL-tmp16"
#: the rings of neighbours re-made round the crossings left: each round builds on the last one that left fewer
#: crossings; a round that brings no gain is tried again one width wider (lab vehicle: 150 -> 39 at 3 rings from the
#: first wall, but 51 and 56 at 6 and 12 rings from it again)
LOCAL_RINGS = (3, 4, 6, 9, 12)
LOCAL_ROUNDS = 8
#: the re-mesher's own time for one round, at least (it reads and writes the whole wall)
LOCAL_MIN_SECONDS = 60.0


def _write(path: Path, V: np.ndarray, F: np.ndarray, ref: np.ndarray, required: np.ndarray) -> None:
    with open(path, "w") as fh:
        fh.write(f"MeshVersionFormatted 2\nDimension 3\nVertices\n{len(V)}\n")
        np.savetxt(fh, np.hstack([V, np.zeros((len(V), 1))]), fmt="%.12g %.12g %.12g %d")
        fh.write(f"Triangles\n{len(F)}\n")
        np.savetxt(fh, np.hstack([F + 1, ref[:, None]]), fmt="%d")
        req = np.flatnonzero(required) + 1
        fh.write(f"RequiredTriangles\n{len(req)}\n")
        np.savetxt(fh, req[:, None], fmt="%d")
        fh.write("End\n")


def _sizes(V: np.ndarray, F: np.ndarray, hmin: float, hmax: float) -> np.ndarray:
    """Each point's mean edge length (the wall's own size there), clamped to [hmin, hmax]."""
    E = np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    L = np.linalg.norm(V[E[:, 0]] - V[E[:, 1]], axis=1)
    s = np.zeros(len(V))
    n = np.zeros(len(V))
    for k in (0, 1):
        np.add.at(s, E[:, k], L)
        np.add.at(n, E[:, k], 1)
    return np.clip(s / np.maximum(n, 1), hmin, hmax)


def remake_round_crossings(W: np.ndarray, WF: np.ndarray, plain: tuple[np.ndarray, np.ndarray], workdir: Path, *,
                           hmin: float, hmax: float, hausd: float, timeout: float,
                           ref: np.ndarray | None = None, keep: np.ndarray | None = None, exe: str | None = None,
                           seconds: float | None = None
                           ) -> tuple[np.ndarray, np.ndarray, np.ndarray | None, dict]:
    """WALL-tmp16: (points, triangles, each triangle's reference or None, record) - the wall with the triangles round
    its crossings re-made from the plain laid skin `plain` (points, triangles), every other triangle held. `ref`: a
    reference per triangle carried through (a grounded wall's cap); `keep`: points never moved (their triangles held).
    record["crossing_after"] is 0 when every crossing went. `seconds`: no round started past it (`timeout` bounds each
    re-mesh)."""
    from scipy.spatial import cKDTree

    from meshpipeline.cad.alpha_wrap import mend as MD
    from meshpipeline.cad.alpha_wrap.remesh import HGRAD, ClockStop, Stuck, _read_medit_refs, mmgs_binary, run_mmgs
    t0 = time.monotonic()
    W = np.asarray(W, np.float64)
    WF = np.asarray(WF, np.int64)
    R = np.ones(len(WF), np.int64) if ref is None else np.asarray(ref, np.int64).copy()
    c = MD.crossings(W, WF)
    rec: dict = {"rule": RULE, "crossing_before": int(len(c)), "rounds": []}
    if not len(c):
        rec["crossing_after"] = 0
        return W, WF, None if ref is None else R, rec
    rec["places"] = MD._places(W, WF, c)
    T = np.asarray(plain[0], np.float64)[np.asarray(plain[1], np.int64)]
    tree = cKDTree(T.mean(axis=1))
    exe = exe or mmgs_binary()
    work = Path(workdir)
    work.mkdir(parents=True, exist_ok=True)
    a0 = 0.5 * np.linalg.norm(np.cross(W[WF[:, 1]] - W[WF[:, 0]], W[WF[:, 2]] - W[WF[:, 0]]), axis=1).sum()
    region_area = 0.0
    keep_xyz = None if keep is None or not len(keep) else W[np.asarray(keep, np.int64)].copy()
    wide = 0
    for _round in range(LOCAL_ROUNDS):
        if seconds is not None and time.monotonic() - t0 > float(seconds):
            # WALL-tmp21: no round started past the stage's share for it
            rec["stopped_for_time"] = True
            break
        rings = LOCAL_RINGS[min(wide, len(LOCAL_RINGS) - 1)]
        seeds = np.unique(WF[c].ravel())
        fixed = np.zeros(len(W), bool)
        if keep_xyz is not None:
            # (the kept points found again by place: every round renumbers the wall)
            d, j = cKDTree(W).query(keep_xyz)
            fixed[j[d <= 1e-9 * max(float(np.ptp(W, axis=0).max()), 1.0)]] = True
        pts = seeds
        for _ in range(rings):
            pts = MD._ring(WF, pts)
        inside = np.zeros(len(W), bool)
        inside[pts] = True
        # a triangle is re-made when all its points are in the rings and none is kept
        free_t = inside[WF].all(axis=1) & ~fixed[WF].any(axis=1)
        held_pt = np.zeros(len(W), bool)
        held_pt[WF[~free_t].ravel()] = True
        move = np.flatnonzero(inside & ~held_pt)
        Wl = W.copy()
        if len(move):
            nW = MD._normals(W, WF)
            Wl[move] = MD._held_points(W[move], nW[move], T, tree)
        src, dst = work / "local_in.mesh", work / "local_out.mesh"
        _write(src, Wl, WF, R, ~free_t)
        sv = _sizes(W, WF, hmin, hmax)
        with open(work / "local_in.sol", "w") as fh:
            fh.write(f"MeshVersionFormatted 2\n\nDimension 3\n\nSolAtVertices\n{len(W)}\n1 1\n\n")
            np.savetxt(fh, sv, fmt="%.9g")
            fh.write("\nEnd\n")
        for name in ("local_in.mmgs", "DEFAULT.mmgs"):
            (work / name).unlink(missing_ok=True)
        cmd = [exe, "-in", src.name, "-sol", "local_in.sol", "-out", dst.name, "-hmax", f"{hmax:.9g}",
               "-hmin", f"{hmin:.9g}", "-hausd", f"{hausd:.9g}", "-nr", "-hgrad", f"{HGRAD:g}", "-v", "1"]
        step: dict = {"rings": rings, "triangles_remade": int(free_t.sum()), "points_laid": int(len(move))}
        try:
            # WATCH-1: under the progress watch no clock stops it; only a stuck re-mesh fails (this round alone)
            rc = run_mmgs(cmd, work, "local_mmgs.log", timeout=max(LOCAL_MIN_SECONDS, float(timeout)),
                          then="so that spot was tried again wider")
            ok = rc == 0 and dst.is_file()
        except Stuck as exc:
            ok = False
            step.update(why=str(exc), watch=exc.watch)
        except ClockStop:
            ok = False
            step["why"] = "the local re-mesh did not finish in its time"
        except OSError:
            # (no re-mesher on this machine: never a stop, the wall goes on down the ladder)
            rec["rounds"].append({**step, "why": "the local re-mesher could not be run"})
            break
        if not ok:
            step.setdefault("why", "the local re-mesh failed")
            rec["rounds"].append(step)
            wide += 1
            if wide >= len(LOCAL_RINGS):
                break
            continue
        W2, WF2, R2 = _read_medit_refs(dst)
        for p in (src, dst, work / "local_in.sol", work / "local_out.sol"):
            p.unlink(missing_ok=True)
        c2 = MD.crossings(W2, WF2)
        step["crossing"] = int(len(c2))
        rec["rounds"].append(step)
        if len(c2) < len(c):
            # kept: the next round re-makes round what is left, from this wall
            region_area += float(0.5 * np.linalg.norm(np.cross(Wl[WF[free_t, 1]] - Wl[WF[free_t, 0]],
                                                               Wl[WF[free_t, 2]] - Wl[WF[free_t, 0]]), axis=1).sum())
            W, WF, R, c = W2, WF2, R2, c2
            if not len(c):
                break
        else:
            # no gain: tried again one width wider, from the same wall
            wide += 1
            if wide >= len(LOCAL_RINGS):
                break
    rec.update(crossing_after=int(len(c)), seconds=round(time.monotonic() - t0, 1),
               remade_area_share=round(min(1.0, region_area / max(float(a0), 1e-300)), 6), triangles=int(len(WF)))
    return W, WF, None if ref is None else R, rec


def words(rec: dict, *, edges: bool) -> str:
    """WALL-tmp16 in plain words, said with the delivered mesh (`edges`: the wall carries traced sharp edges)."""
    if not isinstance(rec, dict) or rec.get("crossing_after") or not rec.get("rounds"):
        return ""
    n = int(rec.get("places") or 1)
    spots = f"{n} small spot{'s' if n != 1 else ''}"
    share = 100.0 * float(rec.get("remade_area_share") or 0.0)
    if edges:
        return (f"Your part's sharp edges are kept on the wall except at {spots} ({share:.2g}% of the wall), where "
                "the wall would have crossed itself; there it was re-made smooth, as the wrap laid it.")
    return (f"At {spots} ({share:.2g}% of the wall) the wall would have crossed itself; there it was re-made from the "
            "wrapped surface.")


__all__ = ["LOCAL_RINGS", "RULE", "remake_round_crossings", "words"]
