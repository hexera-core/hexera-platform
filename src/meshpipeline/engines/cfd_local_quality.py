# Responsibility: THE better_quality_here TOOL ON A CFD MESH (AIVOL-8): better cell shapes in a region of a built flow
# mesh by moving points only - the free interior points of the flagged cells and the ring of cells round them, wall
# and wall-layer points held, nothing added or removed. Each point move is kept only when the worst of the cells it
# changes gets better and no cell passes a limit it was within; the whole change is kept only under the keep rule
# (cfd_local_refine.keep_verdict); else the mesh is left as it was and that is said.
# Boundaries: pure Python on the mesh as read (cfd_cell_measures.read), our own measures (the same formulas as
# checkMesh). checkMesh itself runs before and after when the caller gives a runner (OpenFOAM present); without one
# the keep rule reads our own measures. Never raises: unchanged + a plain reason.
# Collaborates with: engines/cfd_local_refine.py (LocalResult, keep_verdict, region_cells, layer_cells, tet_cells,
# parse_check, _copy_case, CHECK), engines/cfd_cell_measures.py (_measure, volumes_and_centres, _faces),
# engines/mark_rework.py (held_points, LIMITS, _point_cells, _newly_past, _write_points), engines/volume_ai_decide.py
# (the CFD menu's better_quality_here).
from __future__ import annotations

import logging
import shutil
from pathlib import Path

import numpy as np

from meshpipeline.engines import cfd_cell_measures as CM
from meshpipeline.engines import cfd_local_refine as LR
from meshpipeline.engines import mark_rework as MRW
from meshpipeline.engines.volume_ai_mesh import VolumeMesh, from_polymesh

logger = logging.getLogger(__name__)

RULE = "AIVOL-8"
#: a cell is flagged for its non-orthogonality (degrees) / skewness at or past these (the finder's poor-cell clusters
#: start at 65 degrees); with none past, the region's worst cells (FLAG_WORST of them) are the flagged ones
FLAG = {"non_orthogonality": 65.0, "skewness": 2.0}
FLAG_WORST = 5
#: while one measure is bettered the other may not rise past this where it was under it (a better angle bought with
#: a skewed cell is no better cell)
SOFT = {"non_orthogonality": 65.0, "skewness": 2.0}
#: sweeps over the free points; each stops early when no point moved
SWEEPS = 12
#: the trial moves of a point: along each axis by these shares of its cells' size, and towards the centre of its
#: cells' centres by these shares of the way
AXIS_STEPS = (0.2, 0.08, 0.03, 0.01)
CENTRE_STEPS = (1.0, 0.5, 0.25)
#: a point's score is its cells' worst plus this share of their mean: the worst never rises, and a move that betters
#: the cells round the worst without moving the worst itself still counts
MEAN_WEIGHT = 0.05
#: the most cells the tool works on (the flagged cells, their ring and the ring round that)
MAX_WORK_CELLS = 20000
#: measures named by a mark or the model (mark_rework.METRIC_OF's words), the combined measure when none is named
METRICS = ("non_orthogonality", "skewness")


def _metric(name: str | None) -> str:
    n = str(name or "").strip().lower().replace(" ", "_").replace("-", "_")
    if n in ("non_orthogonality", "nonorthogonality", "non_ortho", "orthogonality"):
        return "non_orthogonality"
    if n in ("skewness", "skew", "warpage"):
        return "skewness"
    return ""


def badness(fig: dict, metric: str) -> np.ndarray:
    """Per cell: how bad by `metric` (higher worse); "" is the worse of the two shares of their limits."""
    if metric:
        return np.asarray(fig[metric], float)
    return np.maximum(np.asarray(fig["non_orthogonality"], float) / MRW.LIMITS["non_orthogonality"][1],
                      np.asarray(fig["skewness"], float) / MRW.LIMITS["skewness"][1])


# ---------------------------------------------------------------------------------------------- the cells
def point_ring(m: dict, mask: np.ndarray) -> np.ndarray:
    """Per cell: outside `mask` and sharing a point with a cell in it."""
    return MRW._ring(m, mask)


def flagged_cells(fig: dict, cells: np.ndarray, metric: str) -> np.ndarray:
    """The region's cells past FLAG by the measure (both measures when none is named); else its FLAG_WORST worst."""
    cells = np.asarray(cells, np.int64)
    if not len(cells):
        return cells
    keys = [metric] if metric else list(METRICS)
    past = np.zeros(len(cells), bool)
    for k in keys:
        past |= np.asarray(fig[k], float)[cells] >= FLAG[k]
    if past.any():
        return cells[past]
    bad = badness(fig, metric)[cells]
    return cells[np.argsort(-bad, kind="stable")[:FLAG_WORST]]


def held_points(v: VolumeMesh, sel: np.ndarray, layer: np.ndarray) -> np.ndarray:
    """Per point: held where it is - every point on a face that is not between two cells of `sel` (a wall, the edge of
    the work), and every point of a wall-layer cell."""
    held = MRW.held_points(v.m, sel)
    # the wall layers are held: freed in the lab (10 Dec, the pipe's inlet corner) their points bettered the worst angle
    # 75.7 -> 53 degrees but the first cell at the wall came out 2.5-5.5 times as tall - the layer lost
    if layer.any():
        own, nei = v.m["owner"], v.m["neighbour"]
        lf = layer[own].copy()
        lf[: len(nei)] |= layer[nei]
        size = np.asarray(v.m["size"], np.int64)
        fid = np.repeat(np.arange(len(size)), size)
        held[np.asarray(v.m["verts"], np.int64)[lf[fid]]] = True
    return held


def submesh(m: dict, keep: np.ndarray) -> tuple[dict, np.ndarray]:
    """The cells `keep` as a mesh of their own, in memory (read()'s layout): every face that leaves them a boundary
    face turned to point out of its cell. Returns (the mesh, its points as indices of the whole mesh's)."""
    own, nei = np.asarray(m["owner"], np.int64), np.asarray(m["neighbour"], np.int64)
    ni = len(nei)
    newc = np.full(len(keep), -1, np.int64)
    newc[keep] = np.arange(int(keep.sum()))
    a = newc[own]
    b = np.full(len(own), -1, np.int64)
    b[:ni] = newc[nei]
    internal = np.flatnonzero((a >= 0) & (b >= 0))
    rim = np.flatnonzero((a >= 0) ^ (b >= 0))
    faces = np.r_[internal, rim]
    flip = np.r_[np.zeros(len(internal), bool), a[rim] < 0]
    size = np.asarray(m["size"], np.int64)[faces]
    start = np.asarray(m["start"], np.int64)[faces]
    first = np.r_[0, np.cumsum(size)[:-1]]
    k = np.arange(int(size.sum())) - np.repeat(first, size)
    n_rep = np.repeat(size, size)
    k = np.where(np.repeat(flip, size), (n_rep - k) % n_rep, k)
    V = np.asarray(m["verts"], np.int64)[np.repeat(start, size) + k]
    used = np.unique(V)
    sm = {"points": np.asarray(m["points"], float)[used], "verts": np.searchsorted(used, V), "start": first,
          "size": size, "owner": np.r_[a[internal], np.where(a[rim] >= 0, a[rim], b[rim])],
          "neighbour": b[internal], "n_cells": int(keep.sum())}
    return sm, used


# ---------------------------------------------------------------------------------------------- the optimiser
def optimise(sm: dict, free: np.ndarray, metric: str, *, sweeps: int = SWEEPS) -> tuple[np.ndarray | None, int]:
    """The points of `sm` moved to better its cells by `metric`: a pattern search per free point (along each axis and
    towards the centre of its cells' centres, at shrinking steps), points whose changed cells do not overlap moved
    together. A point's move is kept only when its score (the worst of the cells it changes, plus MEAN_WEIGHT of
    their mean) falls, the worst of them does not rise, no cell passes a limit it was within or turns inside out, and
    the other measure does not rise past SOFT where it was under it. Deterministic. (None, 0) when nothing moved, else
    (points, points moved)."""
    P = np.array(sm["points"], float)
    P0 = P.copy()
    trial = dict(sm)

    def figs(points):
        trial["points"] = points
        return CM._measure(trial)

    cand = np.flatnonzero(free)
    if not len(cand):
        return None, 0
    cells_of, first = MRW._point_cells(sm)
    own, nei = np.asarray(sm["owner"], np.int64), np.asarray(sm["neighbour"], np.int64)
    a2 = np.r_[own[: len(nei)], nei]
    b2 = np.r_[nei, own[: len(nei)]]
    o = np.argsort(a2, kind="stable")
    a2, b2 = a2[o], b2[o]
    nb_first = np.searchsorted(a2, np.arange(int(sm["n_cells"]) + 1))
    aff = {}
    mine = {}
    for p in cand.tolist():
        cs = cells_of[first[p]: first[p + 1]]
        mine[p] = cs
        aff[p] = np.unique(np.concatenate([cs, *[b2[nb_first[c]: nb_first[c + 1]] for c in cs]]))
    other = [k for k in METRICS if k != metric] if metric else []
    fig = figs(P)
    size = np.cbrt(np.abs(np.asarray(fig["min_volume"], float)))
    h = {p: float(size[mine[p]].mean()) for p in cand.tolist()}
    axes = np.vstack([np.eye(3), -np.eye(3)])

    def score(bad, cs):
        x = bad[cs]
        return float(x.max() + MEAN_WEIGHT * x.mean()), float(x.max())

    for _sweep in range(sweeps):
        bad = badness(fig, metric)
        local = {p: float(bad[aff[p]].max()) for p in cand.tolist()}
        order = sorted(cand.tolist(), key=lambda p: (-local[p], p))
        moved_any = False
        todo = order
        while todo:
            taken = np.zeros(int(sm["n_cells"]), bool)
            batch, rest = [], []
            for p in todo:
                if taken[aff[p]].any():
                    rest.append(p)
                else:
                    taken[aff[p]] = True
                    batch.append(p)
            todo = rest
            bat = np.asarray(batch, np.int64)
            _v, cc = CM.volumes_and_centres({**sm, "points": P})
            toward = np.array([cc[mine[p]].mean(axis=0) - P[p] for p in batch])
            base = {p: score(bad, aff[p]) for p in batch}
            best = {p: (base[p][0], None) for p in batch}
            moves = [toward * s for s in CENTRE_STEPS]
            hb = np.array([h[p] for p in batch])[:, None]
            moves += [np.repeat(ax[None, :], len(batch), axis=0) * hb * s for s in AXIS_STEPS for ax in axes]
            for mv in moves:
                T = P.copy()
                T[bat] = P[bat] + mv
                f2 = figs(T)
                b2_ = badness(f2, metric)
                past = MRW._newly_past(fig, f2)
                for p in batch:
                    cs = aff[p]
                    if past[cs].any():
                        continue
                    s_, worst = score(b2_, cs)
                    if s_ >= best[p][0] - 1e-9 or worst > base[p][1] + 1e-9:
                        continue
                    if any((np.asarray(f2[k], float)[cs] > np.maximum(np.asarray(fig[k], float)[cs], SOFT[k])).any()
                           for k in other):
                        continue
                    best[p] = (s_, T[p].copy())
            for p in batch:
                if best[p][1] is not None:
                    P[p] = best[p][1]
                    moved_any = True
            fig = figs(P)
            bad = badness(fig, metric)
        if not moved_any:
            break
    moved = np.flatnonzero(np.any(P != P0, axis=1))
    return (None, 0) if not len(moved) else (P, int(len(moved)))


# ---------------------------------------------------------------------------------------------- the checks
def face_non_ortho(m: dict) -> np.ndarray:
    """Each internal face's non-orthogonality (degrees), as checkMesh measures it."""
    _vol, cc = CM.volumes_and_centres(m)
    _Cf, Sf = CM._faces(m)
    own, nei = m["owner"], m["neighbour"]
    ni = len(nei)
    d = cc[nei] - cc[own[:ni]]
    S = Sf[:ni]
    with np.errstate(divide="ignore", invalid="ignore"):
        cos = np.einsum("ij,ij->i", S, d) / (np.linalg.norm(S, axis=1) * np.linalg.norm(d, axis=1))
    return np.degrees(np.arccos(np.clip(np.nan_to_num(cos, nan=1.0), -1.0, 1.0)))


def own_check(m: dict) -> dict:
    """checkMesh's verdict and worst figures from our own measures (parse_check's keys): a failed check per limit
    passed (cfd_cell_measures' figures against mark_rework.LIMITS) and for a cell turned inside out."""
    fig = CM._measure(m)
    failed = int((np.asarray(fig["min_volume"]) <= 0).any())
    for k, (way, lim) in MRW.LIMITS.items():
        a = np.asarray(fig[k], float)
        failed += int((a > lim).any() if way == "max" else (a < lim).any())
    fno = face_non_ortho(m)
    return {"failed": failed, "severe_non_ortho_faces": int((fno > LR.SEVERE_NON_ORTHO).sum()),
            "non_ortho_max": round(float(fno.max()) if len(fno) else 0.0, 4),
            "skewness_max": round(float(np.max(fig["skewness"])), 4), "by": "our own measure"}


# ---------------------------------------------------------------------------------------------- the tool
def better_quality_here(case, region: dict, out_case, run=None, *, metric: str | None = "",
                        unit_mm: float = 1000.0) -> LR.LocalResult:
    """The better_quality_here tool: the cells of `region` (mm: {"box": ...} or {"patch", "distance_mm"}) of the mesh
    in `case` bettered by moving points, into a copy at `out_case`. `run(cmd, case) -> (code, text)` runs checkMesh
    (None: our own measures judge). ok only when the change is kept; the copy is removed when it is not. Never
    raises."""
    out = Path(out_case)
    try:
        res = _better(Path(case), region, out, run, metric=_metric(metric), unit_mm=unit_mm)
    except Exception as exc:  # noqa: BLE001 - a local tool never ends a run
        logger.warning("better_quality_here failed", exc_info=True)
        res = LR.LocalResult(ok=False, note=f"the cells there could not be bettered ({type(exc).__name__})")
    if not res.ok:
        shutil.rmtree(out, ignore_errors=True)
        res.mesh = ""
    return res


def _better(case: Path, region: dict, out: Path, run, *, metric: str, unit_mm: float) -> LR.LocalResult:
    v = from_polymesh(case, unit_mm=unit_mm)
    if v is None:
        return LR.LocalResult(ok=False, note="the mesh could not be read")
    fig = CM._measure(v.m)
    inside = LR.region_cells(v, region)
    res = LR.LocalResult(ok=False, cells_before=v.n_cells, inside_before=len(inside),
                         outside_before=v.n_cells - len(inside))
    if not len(inside):
        res.note = "no cell of the mesh lies in that region"
        return res
    flagged = flagged_cells(fig, inside, metric)
    fmask = np.zeros(v.n_cells, bool)
    fmask[flagged] = True
    sel = fmask | point_ring(v.m, fmask)
    work = sel | point_ring(v.m, sel)
    res.picked = int(len(flagged))
    if int(work.sum()) > MAX_WORK_CELLS:
        res.note = f"the region holds too many poor cells to better at once ({int(fmask.sum())}); mark a smaller spot"
        return res
    layer = LR.layer_cells(v, fig.get("aspect_ratio")) & ~LR.tet_cells(v)
    res.layers_in_region = int(layer[inside].sum())
    held = held_points(v, sel, layer)
    sm, pmap = submesh(v.m, work)
    free_sub = ~held[pmap]
    bad0 = badness(fig, metric)
    worst0 = float(bad0[sel].max())
    moved_pts, n_moved = optimise(sm, free_sub, metric)
    if moved_pts is None:
        res.note = ("no point there could move without making a cell worse"
                    if free_sub.any() else "every point there is on a wall or a wall layer, so none can move")
        res.figures = {"worst_before": round(worst0, 4), "free_points": int(free_sub.sum())}
        return res
    P = np.array(v.m["points"], float)
    P[pmap[free_sub]] = moved_pts[free_sub]
    m2 = {**v.m, "points": P}
    fig2 = CM._measure(m2)
    bad1 = badness(fig2, metric)
    worst1 = float(bad1[sel].max())
    # nothing beyond the ring of the flagged cells may change: volumes and centres cell by cell
    vb, cb = CM.volumes_and_centres(v.m)
    va, ca = CM.volumes_and_centres(m2)
    h = np.cbrt(np.abs(vb)) + 1e-300
    changed = (np.abs(va - vb) > LR.EXACT_TOL * np.abs(vb)) | (np.linalg.norm(ca - cb, axis=1) > LR.EXACT_TOL * h)
    beyond = int((changed & ~sel).sum())
    res.touched = int(changed.sum())
    res.outside_changed = beyond
    res.frozen_ok = beyond == 0
    res.smoothed = n_moved
    res.cells_after = v.n_cells
    LR._copy_case(case, out)
    if run is not None:
        code, text = run(LR.CHECK, out)
        res.checks_before = LR.parse_check(text, code)
    else:
        res.checks_before = own_check(v.m)
    (out / "constant" / "polyMesh" / "points.gz").unlink(missing_ok=True)
    MRW._write_points(out, P / float(unit_mm))
    if run is not None:
        code, text = run(LR.CHECK, out)
        res.checks_after = LR.parse_check(text, code)
        if (out / "constant" / "polyMesh" / "sets").exists():
            shutil.rmtree(out / "constant" / "polyMesh" / "sets")
    else:
        res.checks_after = own_check(m2)
    keep, why = LR.keep_verdict(res.checks_before, res.checks_after, changed_beyond=beyond,
                                measure_before=worst0, measure_after=worst1, higher_is_better=False)
    name = metric.replace("_", "-") if metric else "worst share of its limit"
    res.figures = {"metric": metric or "combined", "worst_before": round(worst0, 4), "worst_after": round(worst1, 4),
                   "flagged": int(len(flagged)), "cells_bettered_zone": int(sel.sum()),
                   "free_points": int(free_sub.sum()), "points_moved": n_moved,
                   "before": LR.cell_figures(v, {"zone": np.flatnonzero(sel)}),
                   "after": LR.cell_figures(VolumeMesh(kind="cfd", m=m2, patches=v.patches, source=str(out)),
                                            {"zone": np.flatnonzero(sel)})}
    res.ok = bool(keep and res.frozen_ok)
    res.mesh = str(out)
    res.note = (f"{n_moved} points moved in {int(sel.sum())} cells round {len(flagged)} poor ones; worst {name} there "
                f"{worst0:.3g} -> {worst1:.3g}; {beyond} cells changed beyond them"
                + ("" if res.ok else "; not kept: " + "; ".join(why or ["cells beyond them changed"])))
    return res


__all__ = ["FLAG", "RULE", "SOFT", "badness", "better_quality_here", "face_non_ortho", "flagged_cells",
           "held_points", "optimise", "own_check", "point_ring", "submesh"]
