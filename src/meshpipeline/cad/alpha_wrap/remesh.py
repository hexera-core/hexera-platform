# Responsibility: WRAP-4 - remesh the projected skin into the wall: sizes measured on the skin itself (thickness, gaps,
# curvature, sharp edges), a Hausdorff bound per part, a triangle budget, and a refusal when the wall would be too big.
# Owns: the size field and its record (what set each size), the local Hausdorff groups, the budget, the 4 M refusal,
# the mmgs call and the smoothing that removes crossings mmgs left.
# Boundaries: mmgs_O3 (Mmg, LGPL, the mesh image's own build) runs as a separate program; millimetres; the gate after it
# is cad/alpha_wrap/gate.py's.
# Collaborates with: cad/thin_features.py (the thickness probe), engines/bodyfit/bodyfit_mesh.wall_crossings,
# cad/alpha_wrap/stage.py.
"""WRAP-4: THE SIZED REMESH.

Per skin triangle the size is the smallest of: hmax (the plan's wall cell); the local thickness or fluid gap over
CELLS_ACROSS (two cells across a thin part); a sharp edge (over 30 degrees, PLAN-cfd-10's edge test and size:
hmax / 4, or half the thickness beside it when thinner, never under hmax / 16) - its points kept out of the budget's
panel coarsening; a curve CURV_N cells per turn.
A thickness or gap under the THIN FLOOR (2 x the wrap offset) is the wrap's own artefact - a pinch where overlapping
copies poke through - and is ignored. Sizes grade by HGRAD and are clamped to [hmin, hmax]. When the field asks more than
TRI_BUDGET triangles the big panels coarsen first, then thin parts toward one cell across. The Hausdorff bound is the
wall cell / 20 everywhere, tighter only on the faces whose thickness needs it (HAUSD_THICK_SHARE x thickness), in
halving steps by reference - one thin fin no longer sets the bound for every panel. Over TRI_HARD_CAP triangles,
before mmgs or after it, the wall is refused in plain words. mmgs keeps ridges over RIDGE_DEG; crossings it leaves are
smoothed away locally (the topology is never changed).
"""
from __future__ import annotations

import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np

RULE = "WRAP-4"
CELLS_ACROSS = 2.0
CURV_N = 24.0
#: PLAN-cfd-10 (engines/bodyfit/edge_sizing.SHARP_DEG): the hex core's CAD walls use the same edge test
SHARP_DEG = 30.0
#: WRAP-4's own edge test before PLAN-cfd-10: past this turn a skin edge took hmax / 4; under it, its curvature size
CRISP_DEG = 40.0
HGRAD = 1.3
RIDGE_DEG = 40.0
HAUSD_WALL_SHARE = 1.0 / 20.0
HAUSD_THICK_SHARE = 0.2
#: local Hausdorff groups: reference k (2..HAUSD_GROUPS+1) carries the wall bound / 2**(k-1)
HAUSD_GROUPS = 6
TRI_BUDGET = 800_000
TRI_HARD_CAP = 4_000_000
#: the wall the layers are grown on aims at no more than this many triangles: past it mmgs runs once more, every size
#: scaled by sqrt(n / target) (a 2.2 M wall made each layer round take half an hour); a typed size or a finer detail
#: preference lifts it
WALL_TARGET = 1_200_000


#: the second budget pass's wall against the target, measured (the Camaro: 1,579,258 for 1,200,000)
SECOND_PASS_FACTOR = 1.3
#: WALL-tmp21: the coarser second pass is run only with at least this much of the re-mesh's time left (else the first
#: pass's wall is kept, as when the second pass fails)
SECOND_PASS_MIN_S = 20.0
#: WALL-tmp2 (engines/bodyfit/wrapped_run.RULE_FIT): the second pass aims under the largest wall the caller's time can
#: layer and fill - never a step-aside on size alone; a wall more than this many times coarser than mmgs's first pass
#: (the plan's own coarsening limit, engines/bodyfit/plan.MAX_COARSEN) is said as much coarser than planned
RULE_FIT = "WALL-tmp2"
FIT_MAX_SCALE = 4.0
#: WALL-tmp6: a re-meshing pass that fails never loses the wall - the first pass's wall, else the wall without the
#: recovered edges, else the projected wrap skin itself (cad/alpha_wrap/stage._clean_wall)
RULE_RAW = "WALL-tmp6"
#: WALL-tmp7: when the time is what limits the wall, mmgs's first pass is aimed at the fitted target
RULE_AIM = "WALL-tmp7"
#: WALL-tmp18: A WRAPPED WALL IS MADE AT THE SIZE AIMED AT. A wrap's skin is faceted at its own size (the alpha): mmgs
#: reads the facets' turns as shape and held the plain wall's bound (HAUSD_WALL_SHARE of the wall cell) by refining
#: panels the size field had aimed at the wall cell (lab vehicle, 4 Dec, the plan's sizes: panels aimed at 9.3 mm made
#: at 5.6 mm, 703,138 triangles; with the time's coarser target, aimed 19.2 mm and made 7.4). On a wrapped skin the
#: panel group's bound is WRAP_PANEL_HAUSD_SHARE of the wall cell (4 x): panels made at 7.0 mm (0.8 of the aim, mmgs's
#: own share under its largest edge), 672,264 triangles; the thin groups keep their bounds, and curves and edges are
#: held by the size field (a curve's cells are sized from its radius, 2 sin(pi / CURV_N) R, sagging 0.009 R)
RULE_PANEL = "WALL-tmp18"
WRAP_PANEL_HAUSD_SHARE = 0.2
#: WALL-tmp34, THE WALL GETS THE TRIANGLES ITS SIZE FIELD ASKS FOR; ONLY COUNTS CAP IT. With a count cap (`cap`, from
#: engines/bodyfit/bodyfit_mesh.wall_count_cap: the plan's cells against the cells built without asking, and the plan
#: machine's memory) the field is not held to TRI_BUDGET or WALL_TARGET (both arbitrary counts) and nothing reads a
#: clock to size it. When the field asks more than the cap allows, the refinement is coarsened first - every size under
#: the main cell scaled by sqrt(asked / allowed), the main cell kept - and the main cell only when that is not enough;
#: recorded as record["count_cap"] and said (words.count_cap_words). The lab vehicle's field asked 700,589 triangles
#: and the 18-minute time fit made 238,756 (edges 1.8-4.6 times coarser than asked across the lab walls).
RULE_COUNT = "WALL-tmp34"
#: the field's own budget on the count path: no budget (the count cap is applied after it, the WALL-tmp34 way)
FIELD_UNCAPPED = 10 ** 12


class StepAside(RuntimeError):
    """The wall the second pass would make cannot be layered and filled in the attempt's time: said in `words`."""

    def __init__(self, words: str, record: dict) -> None:
        super().__init__(words)
        self.words = words
        self.record = record


class ClockStop(RuntimeError):
    """A step stopped by its time limit (a backstop), not by the file - only where a caller still passes one (the
    external wrap stage); the hex core's own remesh is watched instead (RemeshStopped)."""


class RemeshStopped(RuntimeError):
    """INT-tmp48: the surface remesh stopped by its progress watch (stalled or crawling) - its plain sentence is the
    message, the watch's facts in `facts`."""

    def __init__(self, words: str, facts: dict | None = None) -> None:
        super().__init__(words)
        self.words = words
        self.facts = facts
#: triangles per unit of (size**2) of area: an equilateral triangle of side s has area 0.433 s**2
TRI_AREA = 0.433
#: INT-tmp48: mmgs is a step of the wrap (progress_watch "wrap": its single steps were measured inside the wrap stage)
REMESH_KIND = "wrap"
REMESH_PLAIN = "remeshing of the wall"
SMOOTH_ROUNDS = 20
MMGS = ("mmgs_O3", "/opt/mmg/bin/mmgs_O3")


class WallTooBig(RuntimeError):
    """The wall would need more triangles than the limit; `words` say why."""

    def __init__(self, words: str, record: dict) -> None:
        super().__init__(words)
        self.words = words
        self.record = record


def mmgs_binary() -> str:
    for name in MMGS:
        p = shutil.which(name) or (name if Path(name).is_file() else "")
        if p:
            return p
    return ""


def _adjacency(V: np.ndarray, F: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(face pairs sharing an edge (k, 2), their angle in radians, the distance between their centres)."""
    E = np.sort(np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1)
    fid = np.tile(np.arange(len(F)), 3)
    o = np.lexsort((E[:, 1], E[:, 0]))
    Es, fs = E[o], fid[o]
    same = np.flatnonzero(np.all(Es[1:] == Es[:-1], axis=1))
    adj = np.stack([fs[same], fs[same + 1]], axis=1)
    n = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    n /= np.maximum(np.linalg.norm(n, axis=1), 1e-300)[:, None]
    ang = np.arccos(np.clip(np.einsum("ij,ij->i", n[adj[:, 0]], n[adj[:, 1]]), -1.0, 1.0))
    C = V[F].mean(axis=1)
    dc = np.linalg.norm(C[adj[:, 0]] - C[adj[:, 1]], axis=1)
    return adj, ang, dc


#: LAD-cfd-tmp12 (placeholder id): THE WRAP WALL IS SIZED TO THE PLAN, FINE ONLY WHERE THE SHAPE NEEDS IT. The skin a wrap
#: makes is faceted at its own scale (the alpha, ~1-2 mm): the turn between two neighbouring facets is mostly that
#: faceting, and read as curvature it asked fine cells over flat panels (lab, 4 Dec: a 1.7 m vehicle's wrap wall, 32%
#: of its area sized "curvature", 752,898 triangles with the plan's cell 9.74 mm; its wall-function layer was built at
#: a median 0.24 of the plan and its tetrahedra outnumbered its cubes). The curvature is read on face normals averaged
#: over the facets within CURV_SMOOTH_SHARE of the wall cell (area-weighted rings, at most CURV_SMOOTH_RINGS, never
#: across a sharp edge): a true curve of radius R keeps its turn (the rings are far smaller than R where R asks cells
#: under the wall cell), the facets' noise averages out
RULE_CURV = "LAD-cfd-tmp12"
CURV_SMOOTH_SHARE = 0.5
CURV_SMOOTH_RINGS = 8


def smoothed_turn(V: np.ndarray, F: np.ndarray, adj: np.ndarray, ang: np.ndarray, A: np.ndarray, *,
                  scale: float) -> tuple[np.ndarray, np.ndarray | None, int]:
    """LAD-cfd-tmp12: (the turn in radians across each adjacent pair `adj` on face normals averaged over the rings of
    facets within `scale` mm - area-weighted, never across a pair over SHARP_DEG (`ang`, the raw turn) -, the distance
    between the two averaged centres (the same weights: on a true curve the averaged normal is the normal at the
    averaged centre, so turn / distance stays the curvature), the rings used). A sharp pair keeps its raw turn; no
    rings: (ang, None, 0)."""
    if not len(adj):
        return ang, None, 0
    E = np.sort(np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1)
    edge = float(np.median(np.linalg.norm(V[E[:, 1]] - V[E[:, 0]], axis=1))) or 1.0
    rings = int(min(CURV_SMOOTH_RINGS, max(0, np.ceil(float(scale) / edge))))
    if rings == 0:
        return ang, None, 0
    n = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    n /= np.maximum(np.linalg.norm(n, axis=1), 1e-300)[:, None]
    smooth = ang <= np.radians(SHARP_DEG)
    a, b = adj[smooth, 0], adj[smooth, 1]
    w = np.asarray(A, float) / max(float(np.mean(A)), 1e-300)
    m = np.column_stack([n * w[:, None], V[F].mean(axis=1) * w[:, None], w])
    for _ in range(rings):
        s = m.copy()
        np.add.at(s, a, m[b])
        np.add.at(s, b, m[a])
        m = s / max(float(s[:, 6].mean()), 1e-300)        # kept near 1 (the rings would grow it ~4 times each)
    ns = m[:, :3] / np.maximum(np.linalg.norm(m[:, :3], axis=1), 1e-300)[:, None]
    cs = m[:, 3:6] / np.maximum(m[:, 6], 1e-300)[:, None]
    out = np.arccos(np.clip(np.einsum("ij,ij->i", ns[adj[:, 0]], ns[adj[:, 1]]), -1.0, 1.0))
    dist = np.linalg.norm(cs[adj[:, 0]] - cs[adj[:, 1]], axis=1)
    return np.where(smooth, out, ang), dist, rings


def grade_sizes(V: np.ndarray, F: np.ndarray, sv: np.ndarray) -> np.ndarray:
    """The sizes per point graded along the edges: no point's size more than (HGRAD - 1) x the edge over its
    neighbour's (sizes only come down)."""
    sv = np.asarray(sv, float).copy()
    Eu = np.unique(np.sort(np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1), axis=0)
    el = np.linalg.norm(V[Eu[:, 1]] - V[Eu[:, 0]], axis=1)
    g = HGRAD - 1.0
    for _ in range(60):
        s0 = sv.copy()
        np.minimum.at(sv, Eu[:, 0], sv[Eu[:, 1]] + g * el)
        np.minimum.at(sv, Eu[:, 1], sv[Eu[:, 0]] + g * el)
        if np.allclose(s0, sv):
            break
    return sv


def size_field(V: np.ndarray, F: np.ndarray, *, hmax: float, hmin: float, thin_floor: float,
               budget: int = TRI_BUDGET, why_out: list | None = None,
               edge_scale: float = 1.0) -> tuple[np.ndarray, np.ndarray, dict]:
    """(size per vertex, thin limit per face (thickness or gap, inf where none), record) - mm. `why_out`, a list, gets
    what set each face's size (panel, thin, sharp_edge, curvature, hmin_floor) appended. `edge_scale` (ENG-tmp2, the
    user's "finer at the edges"): the sharp-edge and curvature sizes and the edge floor made that factor of
    PLAN-cfd-10's."""
    from meshpipeline.cad.alpha_wrap.mesh_ops import areas
    from meshpipeline.cad.thin_features import measure_from_triangles
    V = np.asarray(V, np.float64)
    F = np.asarray(F, np.int64)
    diag = float(np.linalg.norm(np.ptp(V, axis=0)))
    fld = measure_from_triangles(V[F], wet_sides=np.ones(len(F), np.int8))
    th = np.asarray(fld.thickness_m, float)
    gp = np.asarray(fld.fluid_gap_m, float) if fld.fluid_gap_m is not None else np.full(len(F), np.inf)
    th = np.where(th < 1e-6 * diag, np.inf, th)
    gp = np.where(gp < 1e-6 * diag, np.inf, gp)
    A = areas(V, F)
    rec: dict = {"rule": RULE, "hmax_mm": hmax, "hmin_mm": hmin, "thin_floor_mm": thin_floor}
    below = (th < thin_floor) | (gp < thin_floor)
    rec["thin_floor_area_share"] = round(float(A[below].sum() / max(A.sum(), 1e-300)), 5)
    th = np.where(th < thin_floor, np.inf, th)
    gp = np.where(gp < thin_floor, np.inf, gp)
    lim = np.minimum(th, gp)
    sf = np.minimum(lim / CELLS_ACROSS, hmax)
    adj, ang, dc = _adjacency(V, F)
    # LAD-cfd-tmp12: the curvature read on normals smoothed over the skin's own facets (never across a sharp edge)
    ang_c, dc_c, rings = smoothed_turn(V, F, adj, ang, A, scale=CURV_SMOOTH_SHARE * hmax)
    rec["curvature_rings"] = rings
    if dc_c is not None:
        dc_c = np.where(ang > np.radians(SHARP_DEG), dc, dc_c)
    rad = np.where(ang_c > 1e-6, (dc if dc_c is None else dc_c) / np.maximum(ang_c, 1e-9), np.inf)
    # PLAN-cfd-10: a sharp edge's cell from the wall cell and the thickness beside it (the thinner face's)
    from meshpipeline.engines.bodyfit.edge_sizing import EDGE_DIV, EDGE_FLOOR_DIV
    sharp = ang > np.radians(SHARP_DEG)
    t_ad = np.minimum(lim[adj[:, 0]], lim[adj[:, 1]])
    k = float(edge_scale) if 0.0 < float(edge_scale) < 1.0 else 1.0
    s_edge = np.clip(np.minimum(k * hmax / EDGE_DIV, 0.5 * t_ad), max(hmin, k * hmax / EDGE_FLOOR_DIV), hmax)
    # between 30 and 40 degrees a skin edge kept its curvature size before (finer than the edge size there): the edge
    # size only caps it (a1 replaced it, and the lab aircraft and kp505 walls lost 10-15% of their fine triangles)
    s_curv = k * 2.0 * np.sin(np.pi / CURV_N) * rad
    if k < 1.0:
        rec["edge_scale"] = k
    s_ad = np.where(ang > np.radians(CRISP_DEG), s_edge, np.where(sharp, np.minimum(s_edge, s_curv), s_curv))
    sf_thin = sf.copy()
    np.minimum.at(sf, adj[:, 0], s_ad)
    np.minimum.at(sf, adj[:, 1], s_ad)
    s_feat = np.full(len(F), np.inf)
    sa = np.where(ang > np.radians(SHARP_DEG), s_ad, np.inf)
    np.minimum.at(s_feat, adj[:, 0], sa)
    np.minimum.at(s_feat, adj[:, 1], sa)
    why = np.where(sf >= hmax, "panel", np.where(sf_thin <= sf * 1.0001, "thin",
                                                 np.where(s_feat <= sf * 1.0001, "sharp_edge", "curvature")))
    why = np.where(sf < hmin, "hmin_floor", why)
    sf = np.maximum(sf, hmin)
    if why_out is not None:
        why_out.append(why)
    rec["area_by_reason"] = {w: round(float(A[why == w].sum() / max(A.sum(), 1e-300)), 4)
                             for w in ("panel", "thin", "sharp_edge", "curvature", "hmin_floor")}
    sv = np.full(len(V), hmax)
    for k in range(3):
        np.minimum.at(sv, F[:, k], sf)
    sv = np.clip(grade_sizes(V, F, sv), hmin, hmax)
    vA = np.zeros(len(V))
    np.add.at(vA, F.ravel(), np.repeat(A / 3.0, 3))

    def est(s_: np.ndarray) -> float:
        return float((vA / (TRI_AREA * s_ ** 2)).sum())
    rec["estimate_before_budget"] = int(est(sv))
    vthin = np.full(len(V), np.inf)
    np.minimum.at(vthin, F.ravel(), np.repeat(lim / CELLS_ACROSS, 3))
    relaxed = 1.0
    # PLAN-cfd-10: a sharp edge's points are not panel - the budget's first step never coarsens the edges away
    vedge = np.zeros(len(V), bool)
    vedge[np.unique(np.vstack([F[adj[sharp, 0]], F[adj[sharp, 1]]]).ravel())] = True
    rec["sharp_edges"] = int(sharp.sum())
    panel = (vthin >= hmax) & ~vedge
    for _ in range(40):
        if est(sv) <= budget:
            break
        grown = np.where(panel, np.minimum(sv * 1.25, hmax), sv)
        if np.any(grown > sv * 1.0001):
            sv = grown
            continue
        if relaxed >= CELLS_ACROSS:
            break
        relaxed = min(relaxed * 1.25, CELLS_ACROSS)
        sv = np.where(vthin < hmax, np.minimum(np.maximum(sv, vthin * relaxed), np.maximum(vthin * CELLS_ACROSS, hmin)), sv)
    # PLAN-cfd-10 amended (rulebook 146): the edges are paid for from the same budget - coarsened last, after the
    # panels and the thin parts, by the same steps (up to the wall cell): the lab 7-blade propeller's field read 1.11 M
    # against 0.8 M with its edges kept, mmgs made 1.25 M (past WALL_TARGET) and the run stepped aside to snappy
    edge_steps = 0
    for _ in range(40):
        if est(sv) <= budget:
            break
        grown = np.where(vedge & (vthin >= hmax), np.minimum(sv * 1.25, hmax), sv)
        if not np.any(grown > sv * 1.0001):
            break
        sv = grown
        edge_steps += 1
    rec["edge_steps"] = edge_steps
    rec["estimate_after_budget"] = int(est(sv))
    rec["thin_relaxed"] = round(relaxed, 3)
    fin = np.isfinite(lim)
    rec["thin_p1_mm"] = round(float(np.percentile(lim[fin], 1)), 6) if fin.any() else None
    rec["thin_area_share"] = round(float(A[lim / CELLS_ACROSS < hmax].sum() / max(A.sum(), 1e-300)), 4)
    rec["size_p1_p50_p99_mm"] = [round(float(np.percentile(sv, q)), 5) for q in (1, 50, 99)]
    return sv, lim, rec


def hausdorff_groups(lim: np.ndarray, hmax: float, hmin: float) -> tuple[np.ndarray, list[float]]:
    """(reference per face, bound per reference): reference 1 carries the wall bound hmax / 20; a face whose
    thickness asks a tighter one (HAUSD_THICK_SHARE x it) goes to the first halving step that meets it."""
    base = HAUSD_WALL_SHARE * float(hmax)
    bounds = [base / 2 ** k for k in range(HAUSD_GROUPS + 1)]
    bounds = [max(b, hmin / 4.0) for b in bounds]
    need = np.where(np.isfinite(lim), HAUSD_THICK_SHARE * lim, np.inf)
    ref = np.ones(len(lim), np.int64)
    for k in range(1, len(bounds)):
        ref = np.where(need < bounds[k - 1], k + 1, ref)
    return ref, bounds


def _write_medit(path: Path, V: np.ndarray, F: np.ndarray, ref: np.ndarray) -> None:
    with open(path, "w") as fh:
        fh.write(f"MeshVersionFormatted 2\nDimension 3\nVertices\n{len(V)}\n")
        np.savetxt(fh, np.hstack([V, np.zeros((len(V), 1))]), fmt="%.12g %.12g %.12g %d")
        fh.write(f"Triangles\n{len(F)}\n")
        np.savetxt(fh, np.hstack([F + 1, ref[:, None]]), fmt="%d")
        fh.write("End\n")


def _read_medit(path: Path) -> tuple[np.ndarray, np.ndarray]:
    V, F, _ref = _read_medit_refs(path)
    return V, F


def _read_medit_refs(path: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    tok = path.read_text().split()
    i = tok.index("Vertices")
    nv = int(tok[i + 1])
    V = np.array(tok[i + 2:i + 2 + 4 * nv], float).reshape(nv, 4)[:, :3]
    i = tok.index("Triangles")
    nt = int(tok[i + 1])
    T = np.array(tok[i + 2:i + 2 + 4 * nt], np.int64).reshape(nt, 4)
    return V, T[:, :3] - 1, T[:, 3]


#: a patch (WRAP-7: each opening's lid) rides through mmgs in the hundreds of the triangle's reference, its Hausdorff
#: group in the units: mmgs keeps every edge between two references, so a patch's rim stays where it was
PATCH_REF = 100


def smooth_crossings(V: np.ndarray, F: np.ndarray) -> tuple[np.ndarray, dict]:
    """Crossing triangles (and a ring growing with the rounds) smoothed locally until none cross; topology kept.
    Stops when four rounds bring no gain."""
    from meshpipeline.engines.bodyfit.bodyfit_mesh import wall_crossings
    V = np.asarray(V, np.float64).copy()
    V0 = V.copy()
    E = np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    rounds: list[int] = []
    for k in range(SMOOTH_ROUNDS):
        c = wall_crossings(V, F)
        rounds.append(int(len(c)))
        if not len(c):
            break
        if len(rounds) >= 4 and rounds[-1] >= rounds[-4]:
            break
        sel = np.unique(F[c].ravel())
        for _ in range(1 + k // 4):
            sel = np.unique(F[np.isin(F, sel).any(axis=1)].ravel())
        for _ in range(3):
            s = np.zeros_like(V)
            cnt = np.zeros(len(V))
            np.add.at(s, E[:, 0], V[E[:, 1]])
            np.add.at(cnt, E[:, 0], 1)
            np.add.at(s, E[:, 1], V[E[:, 0]])
            np.add.at(cnt, E[:, 1], 1)
            V[sel] = 0.5 * V[sel] + 0.5 * s[sel] / np.maximum(cnt[sel], 1)[:, None]
    d = np.linalg.norm(V - V0, axis=1)
    return V, {"rounds": rounds, "moved_points": int((d > 0).sum()), "move_max_mm": round(float(d.max()) if len(d) else 0.0, 6),
               "crossing_left": rounds[-1] if rounds else 0}


def too_big_words(n: int, rec: dict, *, after: bool, cap: int = TRI_HARD_CAP) -> str:
    thin = rec.get("thin_p1_mm")
    share = 100.0 * float(rec.get("thin_area_share") or 0.0)
    what = "came out at" if after else "would need about"
    return (f"the wrapped wall {what} {n / 1e6:.1f} million triangles, more than the {cap / 1e6:.0f} million "
            f"this mesher takes, because {share:.0f}% of the wrapped surface is thin"
            + (f" (its thinnest parts are about {thin:.3g} mm across)" if thin else "")
            + ". A coarser wall size, or a CAD file of the closed solid, would let it through")


class Stuck(RuntimeError):
    """WATCH-1: the re-mesher made no progress for its window (or crawled): this pass alone failed; `watch` is the
    progress watch's record (its plain sentence in watch["words"])."""

    def __init__(self, watch: dict) -> None:
        super().__init__(str(watch.get("words") or "the re-meshing of the wall made no progress"))
        self.watch = watch


def run_mmgs(cmd: list[str], workdir: Path, log_name: str, *, timeout: float | None = None,
             then: str = "") -> int:
    """One re-mesher run in `workdir`, its output in `log_name`: its exit code. WATCH-1 (the owner, 5 Dec): under the
    progress watch no clock stops it - it runs with its passes printed (watched.REMESH_VERBOSITY: output only) until it
    ends, or Stuck when the watch finds it stalled or crawling; otherwise (legacy) ClockStop at `timeout` (none
    when it is left out: INT-tmp48's callers)."""
    from meshpipeline.cad.alpha_wrap import watched as WA
    workdir = Path(workdir)
    if WA.on():
        argv = list(cmd)
        if "-v" in argv and argv.index("-v") + 1 < len(argv):
            argv[argv.index("-v") + 1] = WA.REMESH_VERBOSITY
        log = workdir / log_name
        log.unlink(missing_ok=True)
        got = WA.run_child(argv, "remesh", log_path=log, cwd=workdir)
        if got.stopped:
            raise Stuck(got.record.facts(then=then or "so the wall was made the next planned way") or {})
        return int(got.returncode if got.returncode is not None else -1)
    try:
        r = subprocess.run(cmd, cwd=str(workdir), capture_output=True, text=True,
                           timeout=None if timeout is None else max(60.0, float(timeout)), check=False)
    except subprocess.TimeoutExpired as exc:
        raise ClockStop(f"the surface remesh did not finish within {float(timeout or 0) / 60:.0f} minutes") from exc
    (workdir / log_name).write_text(r.stdout + r.stderr)
    return int(r.returncode)


def _mmgs(exe: str, workdir: Path, V, F, ref, sv, bounds, *, hmin: float, hmax: float,
          timeout: float | None = None, ridge: float = RIDGE_DEG) -> tuple[np.ndarray, np.ndarray]:
    """One mmgs run on (V, F) with the size field `sv` (per point) and the Hausdorff bound per reference."""
    W, G, _ref = _mmgs_refs(exe, workdir, V, F, ref, sv, bounds, hmin=hmin, hmax=hmax, timeout=timeout, ridge=ridge)
    return W, G


def _mmgs_refs(exe: str, workdir: Path, V, F, ref, sv, bounds, *, hmin: float, hmax: float,
               timeout: float | None = None, ridge: float = RIDGE_DEG) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """One mmgs run on (V, F) with the size field `sv` (per point) and the Hausdorff bound per reference (a reference
    carries its patch in the hundreds, PATCH_REF, its Hausdorff group in the units). Returns (points, triangles, each
    output triangle's reference). WATCH-1 / INT-tmp48: mmgs runs under the progress watch (run_mmgs: its passes
    printed are its tokens) and is stopped only on a stall or a crawl (Stuck); only on the legacy path (the watch off)
    does a caller's `timeout` stop it (ClockStop)."""
    src, dst = workdir / "wall_in.mesh", workdir / "wall_out.mesh"
    _write_medit(src, V, F, ref)
    with open(workdir / "wall_in.sol", "w") as fh:
        fh.write(f"MeshVersionFormatted 2\n\nDimension 3\n\nSolAtVertices\n{len(V)}\n1 1\n\n")
        np.savetxt(fh, sv, fmt="%.9g")
        fh.write("\nEnd\n")
    groups = sorted(set(ref.tolist()))
    params = f"Parameters\n{len(groups)}\n\n" + "".join(
        f"{k} Triangles {hmin:.9g} {hmax:.9g} {bounds[k % PATCH_REF - 1]:.9g}\n" for k in groups)
    for name in ("wall_in.mmgs", "DEFAULT.mmgs"):
        (workdir / name).write_text(params)
    cmd = [exe, "-in", src.name, "-sol", "wall_in.sol", "-out", dst.name, "-hmax", f"{hmax:.9g}", "-hmin", f"{hmin:.9g}",
           "-hausd", f"{bounds[0]:.9g}", "-ar", f"{ridge:g}", "-hgrad", f"{HGRAD:g}", "-v", "1"]
    rc = run_mmgs(cmd, workdir, "mmgs.log", timeout=timeout)
    if rc != 0 or not dst.is_file():
        raise RuntimeError(f"the surface remesh failed (mmgs exit {rc})")
    W, G, gref = _read_medit_refs(dst)
    for p in (src, dst, workdir / "wall_in.sol", workdir / "wall_out.sol"):
        p.unlink(missing_ok=True)
    return W, G, gref


def _wq(x: np.ndarray, w: np.ndarray, q: float = 0.5) -> float:
    o = np.argsort(x)
    c = np.cumsum(w[o]) / max(float(w.sum()), 1e-300)
    return float(x[o][min(int(np.searchsorted(c, q)), len(o) - 1)])


def size_record(V: np.ndarray, F: np.ndarray, sv: np.ndarray, why: np.ndarray | None, W: np.ndarray, G: np.ndarray, *,
                plan_cell: float, scale: float) -> dict:
    """WALL-tmp18: the size aimed at against the size made - each made triangle's mean edge against the size asked at
    the nearest skin point (`sv`, as handed to mmgs), area-weighted medians overall and by what set the size (`why`,
    per skin face); the plan's wall cell and the scale the time put on it beside them."""
    from scipy.spatial import cKDTree
    if not len(G) or not len(F):
        return {"rule": RULE_PANEL, "plan_wall_cell_mm": round(float(plan_cell), 4)}
    P = W[G]
    e = (np.linalg.norm(P[:, 1] - P[:, 0], axis=1) + np.linalg.norm(P[:, 2] - P[:, 1], axis=1)
         + np.linalg.norm(P[:, 0] - P[:, 2], axis=1)) / 3.0
    a = 0.5 * np.linalg.norm(np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]), axis=1)
    C = P.mean(axis=1)
    aim = np.asarray(sv, float)[cKDTree(V).query(C)[1]]
    out: dict = {"rule": RULE_PANEL, "plan_wall_cell_mm": round(float(plan_cell), 4), "scale": round(float(scale), 4),
                 "made_edge_p50_mm": round(float(np.median(e)), 4), "made_edge_area_p50_mm": round(_wq(e, a), 4),
                 "aimed_area_p50_mm": round(_wq(aim, a), 4), "made_over_aimed_area_p50": round(_wq(e / aim, a), 3)}
    if why is not None and len(why) == len(F):
        wf = np.asarray(why)[cKDTree(V[F].mean(axis=1)).query(C)[1]]
        by = {}
        for k in ("panel", "curvature", "sharp_edge", "thin", "hmin_floor"):
            m = wf == k
            if m.any():
                by[k] = {"area_share": round(float(a[m].sum() / max(a.sum(), 1e-300)), 4),
                         "triangle_share": round(float(m.mean()), 4), "aimed_p50_mm": round(_wq(aim[m], a[m]), 4),
                         "made_p50_mm": round(_wq(e[m], a[m]), 4)}
        out["by_reason"] = by
    return out


def estimator(V: np.ndarray, F: np.ndarray) -> Callable[[np.ndarray], float]:
    """The triangles a size per point (mm) makes on the skin (V, F): the same estimate as size_field's."""
    from meshpipeline.cad.alpha_wrap.mesh_ops import areas
    vA = np.zeros(len(V))
    np.add.at(vA, np.asarray(F, np.int64).ravel(), np.repeat(areas(np.asarray(V, float), np.asarray(F, np.int64)) / 3.0, 3))

    def est(s_: np.ndarray) -> float:
        return float((vA / (TRI_AREA * np.asarray(s_, float) ** 2)).sum())
    return est


def hard_cap(allowed: int | None) -> int:
    """WALL-tmp34: the wall size past which the re-mesh refuses - TRI_HARD_CAP, raised with a count cap so it never
    refuses a wall the cap allows (mmgs's measured overshoot, SECOND_PASS_FACTOR, priced in)."""
    return max(TRI_HARD_CAP, int(np.ceil(SECOND_PASS_FACTOR * float(allowed or 0))))


def count_coarsen(sv: np.ndarray, hm: float, est: Callable[[np.ndarray], float],
                  aim: float) -> tuple[np.ndarray, float, float, float]:
    """WALL-tmp34: (sizes, main cell, refinement scale, main cell scale) so the estimate is no more than `aim`. The
    refinement first, the main cell `hm` kept: every size under hm scaled by s and held at hm (sv2 = min(sv s, hm)),
    s from sqrt(asked / aim) up - that root alone is never enough while any size sits at hm (those do not shrink), so
    s grows (bisection) to the least that fits. Only when even a wall all at hm is over `aim`: the refinement by
    sqrt(asked / aim), then every size and hm by the root of what is left. A function of sizes only (repeatable)."""
    sv = np.asarray(sv, float)
    hm = float(hm)
    asked = est(sv)
    if aim <= 0 or asked <= aim:
        return sv, hm, 1.0, 1.0
    s0 = float(np.sqrt(asked / aim))

    def at(s: float) -> np.ndarray:
        return np.where(sv < hm, np.minimum(sv * s, hm), sv)
    if est(np.full_like(sv, hm)) <= aim:
        lo, hi = s0, max(s0, hm / max(float(sv.min()), 1e-300))
        if est(at(lo)) > aim:
            for _ in range(48):
                mid = float(np.sqrt(lo * hi))
                lo, hi = (lo, mid) if est(at(mid)) <= aim else (mid, hi)
            lo = hi
        return at(lo), hm, lo, 1.0
    sv1 = at(s0)
    g = float(np.sqrt(est(sv1) / aim))
    return sv1 * g, hm * g, s0, g


def remesh(V: np.ndarray, F: np.ndarray, workdir: Path, *, hmax: float, hmin: float, thin_floor: float,
           timeout: float | None = None, budget: int = TRI_BUDGET, exe: str | None = None,
           early: Callable[[int, int], str] | None = None,
           target: int | None = None, patch: np.ndarray | None = None,
           sizes: np.ndarray | None = None, ridge_deg: float | None = None,
           fit: int | None = None, panel_hausd_share: float | None = None,
           cap: dict | None = None, edge_scale: float = 1.0) -> tuple[np.ndarray, np.ndarray, dict]:
    """THE SIZED REMESH: (V, F, record) of the wall, outward, crossings smoothed. Raises WallTooBig (with words) over
    TRI_HARD_CAP triangles before or after mmgs, RuntimeError when mmgs fails. Over `target` triangles (the stage passes
    WALL_TARGET; None when the user asked for the detail) the wall is remeshed once more, coarser
    (record["budget_limited"]). `patch` (a small integer per face, 0 the wall): kept through the remesh (PATCH_REF)
    and handed back as record["patch_labels"], one per output face. `sizes` (mm, one per point): the size wanted at
    each point instead of the measured field (a plan's own sizes, WRAP-7's wall on the hex core's internal routes),
    clamped to [hmin, hmax]. `ridge_deg`: the angle past which mmgs keeps an edge as an edge (RIDGE_DEG when None; a
    clean file's own surface keeps PLAN-cfd-10's 30 degrees, LAD-cfd-tmp15). `fit` (WALL-tmp2): the largest wall the
    caller's time can layer and fill - with a `target`, the second pass aims under fit / SECOND_PASS_FACTOR when that is
    smaller (record["budget_limited"]["time_fit"], "far_coarser" past FIT_MAX_SCALE times the first pass's size); only
    `early`'s own words raise StepAside. `panel_hausd_share` (WALL-tmp18, a wrapped skin): the panel group's
    Hausdorff bound as that share of hmax, when looser than HAUSD_WALL_SHARE; record["size_aim"] says the size aimed
    at against the size made, by what set it. `cap` (WALL-tmp34, the count path: pass no `target` and no `fit`): the
    most wall triangles the plan's counts allow (cap["allowed"]); the field is coarsened to it only when it asks more,
    refinement first (count_coarsen), and record["count_cap"] says so; nothing on this path reads the clock to size."""
    from meshpipeline.cad.alpha_wrap.mesh_ops import keep_main_outward, open_and_shared, quality
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    why_l: list = []
    sv, lim, rec = size_field(V, F, hmax=hmax, hmin=hmin, thin_floor=thin_floor, budget=budget, why_out=why_l,
                              edge_scale=edge_scale)
    if sizes is not None:
        sv = np.clip(np.asarray(sizes, float), hmin, hmax)
        rec["sizes_given"] = True
    planned = target
    if target and fit is not None:
        # WALL-tmp2: the target is never past the largest wall the time can layer and fill (its overshoot priced in)
        target = max(1, min(int(target), int(float(fit) / SECOND_PASS_FACTOR)))
    ref, bounds = hausdorff_groups(lim, hmax, hmin)
    if panel_hausd_share and float(panel_hausd_share) * float(hmax) > bounds[0]:
        # WALL-tmp18: the panel group only (reference 1); the thin groups keep their own bounds
        rec["panel_hausdorff"] = {"rule": RULE_PANEL, "share": float(panel_hausd_share), "was_mm": round(bounds[0], 6)}
        bounds = [float(panel_hausd_share) * float(hmax), *bounds[1:]]
    hm = float(hmax)
    f0 = 1.0
    est = int(rec.get("estimate_after_budget") or 0)
    hard = TRI_HARD_CAP
    allowed = int((cap or {}).get("allowed") or 0) or None
    count_est = None
    if allowed is not None:
        # WALL-tmp34: the field as asked (measured or given), against the counts' cap - no time target on this path
        count_est = estimator(V, F)
        asked = count_est(sv)
        hard = hard_cap(allowed)
        sv, hm, s_ref, g_main = count_coarsen(sv, hm, count_est, float(allowed))
        if g_main > 1.0:
            bounds = [bounds[0] * g_main, *bounds[1:]]
        f0 = g_main
        per = float(cap.get("cells_per_triangle") or 0.0)
        cubes = float(cap.get("cubes") or 0.0)
        rec["count_cap"] = {"rule": RULE_COUNT, "by": cap.get("by"), "asked": int(round(asked)), "allowed": allowed,
                            "scale": round(s_ref, 4), "main_cell_scale": round(g_main, 4),
                            "bound": bool(asked > allowed), "ceiling": cap.get("ceiling"),
                            "cells_per_triangle": per, "cubes": cubes,
                            "asked_cells": int(round(asked * per + cubes)) if per else None, "hard_cap": hard}
        est = int(round(count_est(sv)))
    elif target and planned and int(target) < int(planned) and est > int(target):
        # WALL-tmp7: the time is what limits the wall - the first pass is aimed at the fitted target (every size and the
        # wall's own Hausdorff bound scaled by sqrt(estimate / target)), not made at full size and then thrown away
        f0 = float(np.sqrt(est / float(target)))
        sv = np.clip(sv * f0, hmin, hm * f0)
        bounds = [bounds[0] * f0, *bounds[1:]]
        hm *= f0
        rec["first_pass_aimed"] = {"rule": RULE_AIM, "estimate": est, "target": int(target), "scale": round(f0, 4)}
    pre = est if count_est is not None else est / (f0 * f0)
    if pre > hard:
        raise WallTooBig(too_big_words(est, rec, after=False, cap=hard), rec)
    rec["hausdorff_mm"] = [round(b, 6) for b in bounds]
    rec["hausdorff_faces_by_group"] = {str(k): int(v) for k, v in zip(*np.unique(ref, return_counts=True), strict=True)}
    exe = exe or mmgs_binary()
    if not exe:
        raise RuntimeError("the surface remesher (mmgs) is not installed on this machine")
    pin = np.zeros(len(F), np.int64) if patch is None else np.asarray(patch, np.int64)
    ref = ref + PATCH_REF * pin

    ridge = RIDGE_DEG if ridge_deg is None else float(ridge_deg)
    rec["ridge_deg"] = ridge
    # the ridge angle is handed on only when it is not mmgs's usual one here (the wrap's)
    kw = {} if ridge == RIDGE_DEG else {"ridge": ridge}

    def run(sv_, bounds_, hmax_, timeout_=timeout):
        # with patches, the output triangles' references come back too (record["patch_labels"])
        if patch is None:
            return (*_mmgs(exe, workdir, V, F, ref, sv_, bounds_, hmin=hmin, hmax=hmax_, timeout=timeout_, **kw), None)
        return _mmgs_refs(exe, workdir, V, F, ref, sv_, bounds_, hmin=hmin, hmax=hmax_, timeout=timeout_, **kw)
    W, G, gref = run(sv, bounds, hm)
    sv_used, scale_used = sv, f0
    rec["mmgs_seconds"] = round(time.monotonic() - t0, 1)
    if "first_pass_aimed" in rec:
        rec["first_pass_aimed"].update(triangles=int(len(G)), far_coarser=bool(f0 > FIT_MAX_SCALE),
                                       wall_cell_p50_mm=round(float(np.median(np.linalg.norm(
                                           W[G[:, 1]] - W[G[:, 0]], axis=1))), 4) if len(G) else 0.0)
    if count_est is not None and len(G) > int(allowed):
        # WALL-tmp34: mmgs made more than the counts allow - once more, aimed under the cap by this wall's own overshoot
        # (made / estimated), refinement first as above; no time check, no step-aside (only counts cap the wall)
        first_n = int(len(G))
        over = first_n / max(count_est(sv), 1.0)
        sv2, hm2, s2, g2 = count_coarsen(sv, hm, count_est, float(allowed) / over)
        from meshpipeline.cad.alpha_wrap import watched as WA
        # the pass is always run: its own backstop is the re-mesh's stated time, never the time left (no clock read)
        pass_s = float("inf") if WA.on() else float(timeout)
        cc2: dict = {"first_triangles": first_n, "scale": round(s2, 4), "main_cell_scale": round(g2, 4)}
        try:
            W, G, gref = run(sv2, [bounds[0] * g2, *bounds[1:]], hm2, pass_s)
            sv_used, scale_used = sv2, f0 * g2
        except RuntimeError as exc:
            # WALL-tmp6: the first pass's sound wall is kept (more triangles than the cap), recorded and said
            cc2["failed"] = str(exc)
            if isinstance(exc, Stuck):
                cc2["watch"] = exc.watch
        cc2["triangles"] = int(len(G))
        rec["count_cap"]["second_pass"] = cc2
        rec["mmgs_seconds"] = round(time.monotonic() - t0, 1)
    if target and len(G) > int(target):
        # WRAP-4: THE WALL BUDGET IS A REAL TARGET - mmgs overshoots its estimate (the Camaro: 800 k asked, 2.2 M made,
        # and every layer round on that wall took half an hour): once more with every size (and the wall's own
        # Hausdorff bound) scaled by sqrt(n / target); the thin parts' tighter bounds and the thin floor are kept
        f = float(np.sqrt(len(G) / float(target)))
        first_n = int(len(G))
        # LAD-cfd-30 AFTER THE FIRST PASS: the second pass's wall is predicted (SECOND_PASS_FACTOR x the target); when
        # the attempt cannot layer and fill it in its time, it steps aside here - no second pass, no gate
        n_pred = int(SECOND_PASS_FACTOR * float(target))
        said = early(n_pred, first_n) if early is not None else ""
        if said:
            raise StepAside(said, {**rec, "first_triangles": first_n, "predicted_wall": n_pred})
        scaled = [bounds[0] * f, *bounds[1:]]
        # WALL-tmp21: the second pass has what is left of the re-mesh's time, not as much again (lab b001_002, 5 Dec:
        # two passes of 258 s against a 270 s share)
        from meshpipeline.cad.alpha_wrap import watched as WA
        # WATCH-1: under the progress watch the coarser pass always runs (no time left is read)
        # (INT-tmp48: no `timeout` given - no clock on the legacy path either)
        left_s = (float("inf") if WA.on() or timeout is None
                  else float(timeout) - (time.monotonic() - t0))
        try:
            if left_s < SECOND_PASS_MIN_S:
                raise ClockStop("the coarser pass did not finish within the re-mesh's time (too little of it was left)")
            sv2 = np.clip(sv * f, hmin, hm * f)
            W, G, gref = run(sv2, scaled, hm * f, None if left_s == float("inf") and timeout is None else left_s)
            sv_used, scale_used = sv2, f0 * f
        except RuntimeError as exc:
            # WALL-tmp6: the coarser second pass failed or ran out of its time - the first pass's sound wall is kept
            # (more triangles than aimed at), recorded and said; the wall is never lost for it
            rec["second_pass_failed"] = {"rule": RULE_RAW, "why": str(exc), "first_triangles": first_n,
                                         "target": int(target)}
            if isinstance(exc, Stuck):
                rec["second_pass_failed"]["watch"] = exc.watch        # WATCH-1: said with the wall
        rec["budget_limited"] = {"target": int(target), "first_triangles": first_n, "triangles": int(len(G)),
                                 "scale": round(f0 * (1.0 if "second_pass_failed" in rec else f), 4),
                                 # the wall's own median edge, as built (the size field reads hmax on panels; mmgs
                                 # refines past it for curves - the Camaro's field read 104 mm, its cells ~40 mm)
                                 "wall_cell_p50_mm": round(float(np.median(np.linalg.norm(
                                     W[G[:, 1]] - W[G[:, 0]], axis=1))), 4)}
        if "second_pass_failed" in rec:
            rec["budget_limited"]["second_pass_failed"] = True
        if planned and int(target) < int(planned):
            # WALL-tmp2: aimed under the wall target by the time, said with the delivered mesh (words.delivered_words)
            rec["budget_limited"]["time_fit"] = {"rule": RULE_FIT, "fit_triangles": int(fit or 0),
                                                 "target_planned": int(planned),
                                                 "far_coarser": bool(f0 * f > FIT_MAX_SCALE)}
        rec["mmgs_seconds"] = round(time.monotonic() - t0, 1)
    if len(G) > hard:
        raise WallTooBig(too_big_words(len(G), rec, after=True, cap=hard), {**rec, "triangles": int(len(G))})
    centres = W[G].mean(axis=1) if patch is not None else None
    W, G, kept = keep_main_outward(W, G)
    rec["pieces"] = kept
    if centres is not None:
        # the kept faces are mmgs' own triangles, re-indexed (some turned): matched to them by their centres
        from scipy.spatial import cKDTree
        _d, j = cKDTree(centres).query(W[G].mean(axis=1))
        rec["patch_labels"] = (gref // PATCH_REF)[j].astype(np.int64)
    W, sm = smooth_crossings(W, G)
    rec["smoothing"] = sm
    try:
        rec["size_aim"] = size_record(V, F, sv_used, why_l[0] if why_l else None, W, G, plan_cell=float(hmax),
                                      scale=scale_used)
    except (ValueError, IndexError, MemoryError) as exc:      # a record only: never costs the wall
        rec["size_aim"] = {"rule": RULE_PANEL, "failed": type(exc).__name__}
    q = quality(W, G)
    op, sh = open_and_shared(G)
    rec.update(triangles=int(len(G)), open_edges=op, shared_edges=sh, q_min=round(float(q.min()), 6),
               q_under_0p1=int((q < 0.1).sum()), seconds=round(time.monotonic() - t0, 1))
    if "count_cap" in rec:
        rec["count_cap"]["triangles"] = int(len(G))
        if rec["count_cap"]["bound"]:
            # WALL-tmp34: said with the delivered mesh (words.delivered_words)
            from meshpipeline.cad.alpha_wrap.words import count_cap_words
            rec["count_cap"]["words"] = count_cap_words(rec["count_cap"])
    return W, G, rec


__all__ = ["FIELD_UNCAPPED", "PATCH_REF", "RULE", "RULE_COUNT", "TRI_BUDGET", "TRI_HARD_CAP", "WALL_TARGET",
           "WallTooBig", "count_coarsen", "estimator", "grade_sizes", "hard_cap",
           "hausdorff_groups", "mmgs_binary", "remesh",
           "size_field", "smooth_crossings", "too_big_words"]
