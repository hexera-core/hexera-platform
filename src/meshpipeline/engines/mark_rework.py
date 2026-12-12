# Responsibility: THE ASKS AT A MARK THAT ARE MET ON THE BUILT MESH ITSELF, ON EVERY OPENFOAM ROUTE (docs/RULES.md VER-mark8..VER-mark11): better cell shapes there (a named measure, or "clumped, spread them out"), a look there (fix what is past a limit, else say what was measured), more layers or a thinner first layer on the marked walls - each done on the cells at the mark only, every other point of the mesh left exactly where it was, kept only when the whole mesh still passes its check and the measure there is better; else the mesh as built is kept and that is said with the numbers.
# Boundaries: moves the free points at a mark itself (smooth: each move kept only when it betters the named measure there) and runs OpenFOAM's refineWallLayer (splits the wall's first cells) in a scratch copy, and adopts the result only after measuring it (engines/cfd_cell_measures, checkMesh). It reads mark_asks.json (written before meshing by engines/cfd_requirements) and writes mark_results.json; it never changes an engine's plan and never fails a run.
# Collaborates with: engines/cfd_requirements.read_for_attempt (write_asks), the OpenFOAM-family finalize steps and snappy/native._measure (rework, before the mesh is checked), application/final_result (mark_results in the result).
"""THE ASKS MET ON THE BUILT MESH, AT THE MARK (VER-mark8..VER-mark11).

VER-mark8  "Fix the skewness / non-orthogonality / aspect ratio / Jacobian here", "these cells are clumped, spread them
        out": the points of the cells at the mark are moved (smooth: a move kept only when it betters the measure), the
        boundary points held too (the walls stay on the CAD and every patch stays as it was). Kept only when the
        whole mesh passes the same checks it passed and the measure at the mark is better; reported before and after.
VER-mark9  A look at the mark ("this looks bad", a bare mark): the cells there measured; a measure past its limit is
        fixed as VER-mark8; within every limit, nothing is changed and the numbers are said.
VER-mark10  "More layers / N layers / a thinner first layer here": the first cells on the marked walls are split
        (refineWallLayer, at the plan's own growth), only there. Kept only when the mesh passes its checks; the first
        layer there measured before and after.
VER-mark11  One bad spot never ends a run: an operation that does not pass is undone (the mesh as built is kept), and
        the result says where and why, in plain words.
"""
from __future__ import annotations

import json
import logging
import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

RULE_QUALITY = "VER-mark8"
RULE_LOOK = "VER-mark9"
RULE_LAYERS = "VER-mark10"
RULE_KEEP = "VER-mark11"

FILE = "mark_asks.json"
RESULTS = "mark_results.json"
#: checkMesh's own limits (the defaults it fails a mesh on): a look fixes a measure past them
LIMITS = {"non_orthogonality": ("max", 70.0), "skewness": ("max", 4.0), "aspect_ratio": ("max", 1000.0),
          "determinant": ("min", 0.001)}
#: the measure a word names, on a cell mesh (mark_asks.METRICS -> cfd_cell_measures' figures)
METRIC_OF = {"skewness": "skewness", "non_orthogonality": "non_orthogonality", "aspect_ratio": "aspect_ratio",
             "jacobian": "determinant", "warpage": "skewness", "": "skewness"}
#: the measures reported for a quality ask (each: worst and 95th percentile at the mark)
REPORTED = ("non_orthogonality", "skewness", "aspect_ratio", "determinant")
#: a mark with no picked face: the cells within its ring; with picked faces: the cells within this many of their
#: own sizes of the picked triangles, inside RING_REACH x the ring
BAND_CELLS = 3.0
RING_REACH = 1.5
#: the smoothing at a mark (smooth): the worst share of the cells there worked on in each sweep, the steps tried towards
#: a point's target (whole, half, quarter way), and the sweeps - it stops early at the first sweep that improves nothing
WORST_SHARE = 0.10
STEPS = (1.0, 0.5, 0.25)
SWEEPS = 40
#: checkMesh did not run (no OpenFOAM, no log): nothing is moved on a mesh that cannot be checked
NO_CHECK = 99
#: a split of the first cell at the plan's growth g puts 1 / (1 + g) of it at the wall
DEFAULT_GROWTH = 1.2
#: at most this many splits for one ask (a count far over the stack is met as far as this)
MAX_SPLITS = 6


# #
# the asks, written before the mesh is made
# #

def write_asks(ws, notes, picked: Mapping | None = None, req: Mapping | None = None) -> list[dict]:
    """The marks of this run's notes (contracts/user_notes.mark_of) with their asks, faces and - when the picked faces
    were resolved (engines/cfd_picked) - the picked surface's file, kept in the workspace for the step after the
    mesher. Returns them ([] and no file when no note carries a mark)."""
    from meshpipeline.contracts.user_notes import mark_of

    ws = Path(ws)
    out: list[dict] = []
    files: dict[int, str] = {}
    ids: dict[int, str] = {}
    for e in (req or {}).get("local") or ():
        if e.get("mark"):
            ids[int(e["mark"])] = str(e.get("id"))
        r = (picked or {}).get(str(e.get("id"))) if isinstance(picked, Mapping) else None
        if e.get("mark") and isinstance(r, Mapping) and r.get("file"):
            files[int(e["mark"])] = str(r["file"])
    for n in notes or ():
        m = mark_of(n)
        if not m:
            continue
        k = int(m.get("ordinal") or 0)
        out.append({**m, "faces": [str(f.get("id")) for f in n.get("faces") or ()],
                    "labels": [str(f.get("label") or "") for f in n.get("faces") or ()],
                    **({"picked": files[k]} if k in files else {}), **({"local_id": ids[k]} if k in ids else {}),
                    # VER-mark23: the job the mark was made on, so a mark that sets no size (better quality here)
                    # still has its "elsewhere" measured against that job's mesh
                    **({"change_of": str(n["change_of"])} if n.get("change_of") else {}),
                    "words": str(n.get("text") or "")})
    (ws / RESULTS).unlink(missing_ok=True)
    if out:
        (ws / FILE).write_text(json.dumps(out, indent=1))
    else:
        (ws / FILE).unlink(missing_ok=True)
    return out


def payload(ws) -> list[str]:
    """VER-mark26: what the mesh runner must be sent for the marks' step beside the mesher - the asks (FILE) and each
    mark's picked surface (constant/triSurface/<picked>.stl) - as workspace-relative paths that exist; [] with no
    mark. A remote route that declares its payload adds these: left out, the step beside the mesher found no ask and
    the worker that finalizes, which has no OpenFOAM, said the thinner first layer asked at a spot "did not run"
    while the wall stage had built it there (c07, dev-areen 10 Dec: 2.46 -> 1.60 mm at the spot, row "not done")."""
    ws = Path(ws)
    if not (ws / FILE).is_file():
        return []
    out = [FILE]
    for mk in read_asks(ws):
        name = str(mk.get("picked") or "")
        rel = f"constant/triSurface/{name}.stl"
        if name and "/" not in name and "\\" not in name and ".." not in name and (ws / rel).is_file() \
                and rel not in out:
            out.append(rel)
    return out


def read_asks(ws) -> list[dict]:
    try:
        got = json.loads((Path(ws) / FILE).read_text())
        return [g for g in got if isinstance(g, dict)] if isinstance(got, list) else []
    except (OSError, ValueError):
        return []


def add_results(ws, rows: list[dict]) -> None:
    """VER-mark12: the solid and shell routes' rows for the marks (mesh_requirements.mark_rows) kept beside the flow
    route's, each mark's row replacing an earlier one of the same mark and kind. Never raises."""
    if not ws or not rows:
        return
    try:
        new = {(x.get("ordinal"), x.get("kind")) for x in rows}
        keep = [r for r in read_results(ws) if (r.get("ordinal"), r.get("kind")) not in new]
        (Path(ws) / RESULTS).write_text(json.dumps([*keep, *rows], indent=1, default=float))
    except (OSError, TypeError, ValueError):
        logger.warning("mark rows not kept", exc_info=True)


def read_results(ws) -> list[dict]:
    try:
        got = json.loads((Path(ws) / RESULTS).read_text())
        return got if isinstance(got, list) else []
    except (OSError, ValueError):
        return []


# #
# the cells at a mark
# #

def _poly(case: Path) -> Path:
    return Path(case) / "constant" / "polyMesh"


def _boundary(case: Path) -> list[dict]:
    from meshpipeline.engines.cfd_picked import _boundary as cp_boundary
    try:
        b = cp_boundary(Path(case))
    except Exception:  # noqa: BLE001
        return []
    # cfd_picked._boundary gives (startFace, nFaces, type): read the other way round, every wall measure here ran over
    # the internal faces from nFaces on (c07's real elbow: "first layer 17.9 mm" on a 2.47 mm stack, 10 Dec)
    return [{"name": n, "start": int(v[0]), "n": int(v[1]), "type": str(v[2])} for n, v in b.items()]


def region(case: Path, mark: Mapping, m: dict, cc: np.ndarray, size: np.ndarray) -> np.ndarray:
    """The cells at the mark (a boolean over cells): with a picked surface, the cells within BAND_CELLS of their own
    size of its triangles (inside RING_REACH x the ring when the ring is known); else the cells whose centres lie in
    the mark's ring (its centre and radius, metres, the delivered mesh's frame)."""
    from meshpipeline.engines import cfd_picked as CP
    c = np.asarray(mark.get("center_m") or [0, 0, 0], float)
    r = float(mark.get("radius_m") or 0.0)
    near = np.ones(len(cc), bool) if r <= 0 else (np.linalg.norm(cc - c, axis=1) <= RING_REACH * r)
    t = CP.triangles(case, str(mark["picked"])) if mark.get("picked") else None
    if t is not None and len(t):
        from scipy.spatial import cKDTree
        h = float(np.median(size[near])) if near.any() else float(np.median(size))
        pts = CP._samples(t, max(h / 3.0, 1e-9))
        d = cKDTree(pts).query(cc, k=1, distance_upper_bound=BAND_CELLS * max(float(size.max()), h))[0]
        return (d <= BAND_CELLS * size) & (near if r > 0 else True)
    if r <= 0:
        return np.zeros(len(cc), bool)
    return np.linalg.norm(cc - c, axis=1) <= r


def _stats(fig: dict, sel: np.ndarray) -> dict:
    out = {"cells": int(sel.sum())}
    for k in REPORTED:
        v = np.asarray(fig.get(k))[sel] if fig.get(k) is not None else np.zeros(0)
        v = v[np.isfinite(v)]
        if not len(v):
            continue
        low = LIMITS[k][0] == "min"
        out[k] = {"worst": float(v.min() if low else v.max()),
                  "p95": float(np.percentile(v, 5 if low else 95)), "median": float(np.median(v))}
    return out


def _past(st: Mapping) -> list[str]:
    out = []
    for k, (way, lim) in LIMITS.items():
        w = (st.get(k) or {}).get("worst")
        if w is not None and ((way == "max" and w > lim) or (way == "min" and w < lim)):
            out.append(k)
    return out


def _better(before: Mapping, after: Mapping, metric: str) -> bool:
    b, a = (before.get(metric) or {}), (after.get(metric) or {})
    if not b or not a:
        return False
    low = LIMITS[metric][0] == "min"
    eps = 1e-6 * max(abs(b["worst"]), 1.0)
    if low:
        return a["worst"] > b["worst"] + eps or (a["worst"] >= b["worst"] - eps and a["p95"] > b["p95"] + eps)
    return a["worst"] < b["worst"] - eps or (a["worst"] <= b["worst"] + eps and a["p95"] < b["p95"] - eps)


# #
# OpenFOAM in a scratch copy
# #

def _bashrc(bashrc: str | None) -> str:
    if bashrc:
        return bashrc
    import meshpipeline.settings.runtime as rtcfg
    return str(rtcfg.OPENFOAM_BASHRC)


def _run(case: Path, cmd: str, bashrc: str, log: str) -> int:
    import subprocess

    from meshpipeline.sandbox.safe_exec import scrubbed_subprocess_env
    p = subprocess.run(["bash", "-lc", f"source {bashrc} >/dev/null 2>&1 && {cmd} > {log} 2>&1"], cwd=str(case),
                       env=scrubbed_subprocess_env(), check=False)
    return int(p.returncode)


def _scratch(case: Path) -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="markfix_", dir=str(case)))
    shutil.copytree(_poly(case), _poly(tmp))
    shutil.copytree(Path(case) / "system", tmp / "system")
    return tmp


def _cellset(case: Path, name: str, cells: np.ndarray) -> None:
    d = _poly(case) / "sets"
    d.mkdir(parents=True, exist_ok=True)
    ids = np.flatnonzero(cells)
    body = "\n".join(str(int(i)) for i in ids)
    (d / name).write_text("FoamFile\n{\n    version 2.0;\n    format ascii;\n    class cellSet;\n    location "
                          f'"constant/polyMesh/sets";\n    object {name};\n}}\n\n{len(ids)}\n(\n{body}\n)\n')


def _checks(case: Path, bashrc: str) -> tuple[bool, int]:
    import re
    _run(case, "checkMesh -constant", bashrc, "log.markcheck")
    try:
        out = (case / "log.markcheck").read_text(errors="replace")
    except OSError:
        return False, NO_CHECK
    if "Checking geometry" not in out:
        return False, NO_CHECK
    m = re.search(r"Failed\s+(\d+)\s+mesh\s+checks", out)
    return "Mesh OK" in out, int(m.group(1)) if m else 0


def _same_topology(a: dict, b: dict) -> bool:
    return (len(a["owner"]) == len(b["owner"]) and len(a["neighbour"]) == len(b["neighbour"])
            and len(a["points"]) == len(b["points"]) and np.array_equal(a["owner"], b["owner"])
            and np.array_equal(a["neighbour"], b["neighbour"]) and np.array_equal(a["verts"], b["verts"]))


def _adopt(case: Path, tmp: Path, files: tuple[str, ...]) -> None:
    for f in files:
        src = _poly(tmp) / f
        if src.exists():
            shutil.copy2(src, _poly(case) / f)
        else:
            (_poly(case) / f).unlink(missing_ok=True)
    for stale in ("mesh_quality.json",):
        (Path(case) / stale).unlink(missing_ok=True)


# #
# the operations
# #

def held_points(m: dict, sel: np.ndarray) -> np.ndarray:
    """Per point: held where it is. A point is free only when every face it is on lies between two cells at the mark
    (never a wall, never a face of a cell outside the mark)."""
    own, nei = m["owner"], m["neighbour"]
    free_face = np.zeros(len(own), bool)
    free_face[: len(nei)] = sel[own[: len(nei)]] & sel[nei]
    fid = np.repeat(np.arange(len(own)), np.asarray(m["size"], np.int64))
    held = np.zeros(len(m["points"]), bool)
    held[np.asarray(m["verts"], np.int64)[~free_face[fid]]] = True
    return held


def _ring(m: dict, sel: np.ndarray) -> np.ndarray:
    """Per cell: outside `sel` and sharing a point with a cell in it."""
    n = int(m["n_cells"])
    size = np.asarray(m["size"], np.int64)
    fid = np.repeat(np.arange(len(size)), size)
    verts = np.asarray(m["verts"], np.int64)
    own, nei = np.asarray(m["owner"], np.int64), np.asarray(m["neighbour"], np.int64)
    on = np.zeros(len(m["points"]), bool)
    f_sel = sel[own].copy()
    f_sel[: len(nei)] |= sel[nei]
    on[verts[f_sel[fid]]] = True
    f_touch = np.zeros(len(size), bool)
    np.logical_or.at(f_touch, fid, on[verts])
    out = np.zeros(n, bool)
    out[own[f_touch]] = True
    out[nei[f_touch[: len(nei)]]] = True
    return out & ~sel


def _submesh(m: dict, keep: np.ndarray, held_sub: np.ndarray, case: Path) -> tuple[np.ndarray, np.ndarray]:
    """The cells `keep` as a polyMesh of their own in `case` (every face that leaves them one patch, `markfixRim`):
    (the sub-mesh's points as indices of the whole mesh's, the sub-mesh's held cells). Internal faces in upper-triangular
    order, a face turned where its owner changes, as OpenFOAM reads it."""
    size = np.asarray(m["size"], np.int64)
    start = np.asarray(m["start"], np.int64)
    verts = np.asarray(m["verts"], np.int64)
    own, nei = np.asarray(m["owner"], np.int64), np.asarray(m["neighbour"], np.int64)
    new_cell = np.full(len(keep), -1, np.int64)
    new_cell[keep] = np.arange(int(keep.sum()))
    nb = np.full(len(own), -1, np.int64)
    nb[: len(nei)] = nei
    a = new_cell[own]
    b = np.where(nb >= 0, new_cell[np.maximum(nb, 0)], -1)
    internal = np.flatnonzero((a >= 0) & (b >= 0))
    rim = np.flatnonzero((a >= 0) ^ (b >= 0))
    lo, hi = np.minimum(a[internal], b[internal]), np.maximum(a[internal], b[internal])
    flip_i = a[internal] > b[internal]
    order = np.lexsort((hi, lo))
    internal, lo, hi, flip_i = internal[order], lo[order], hi[order], flip_i[order]
    inside = np.where(a[rim] >= 0, a[rim], b[rim])
    flip_r = a[rim] < 0
    faces = np.concatenate([internal, rim])
    flips = np.concatenate([flip_i, flip_r])
    used = np.unique(np.concatenate([verts[start[f]: start[f] + size[f]] for f in faces])) if len(faces) else \
        np.zeros(0, np.int64)
    new_pt = np.full(len(m["points"]), -1, np.int64)
    new_pt[used] = np.arange(len(used))
    pm = _poly(case)
    pm.mkdir(parents=True, exist_ok=True)
    head = "FoamFile\n{{\n    version 2.0;\n    format ascii;\n    class {c};\n    object {o};\n}}\n\n"
    lines = []
    for f, fl in zip(faces, flips, strict=True):
        v = new_pt[verts[start[f]: start[f] + size[f]]]
        if fl:
            v = np.concatenate([v[:1], v[1:][::-1]])
        lines.append(f"{len(v)}({' '.join(map(str, v))})")
    (pm / "faces").write_text(head.format(c="faceList", o="faces") + f"{len(faces)}\n(\n" + "\n".join(lines) + "\n)\n")
    owner = np.concatenate([lo, inside])
    (pm / "owner").write_text(head.format(c="labelList", o="owner") + f"{len(owner)}\n(\n"
                              + "\n".join(map(str, owner)) + "\n)\n")
    (pm / "neighbour").write_text(head.format(c="labelList", o="neighbour") + f"{len(hi)}\n(\n"
                                  + "\n".join(map(str, hi)) + "\n)\n")
    (pm / "boundary").write_text(head.format(c="polyBoundaryMesh", o="boundary")
                                 + f"1\n(\n    markfixRim\n    {{\n        type wall;\n        nFaces {len(rim)};\n"
                                 f"        startFace {len(internal)};\n    }}\n)\n")
    _write_points(case, np.asarray(m["points"], float)[used])
    return used, np.asarray(held_sub, bool)


def _write_points(case: Path, pts: np.ndarray) -> None:
    """The polyMesh points as an ascii vectorField, at full precision."""
    import io
    buf = io.StringIO()
    np.savetxt(buf, pts, fmt="(%.17g %.17g %.17g)")
    (_poly(case) / "points").write_text(
        "FoamFile\n{\n    version 2.0;\n    format ascii;\n    class vectorField;\n    location \"constant/polyMesh\";"
        f"\n    object points;\n}}\n\n{len(pts)}\n(\n{buf.getvalue()})\n")


def _point_cells(m: dict) -> tuple[np.ndarray, np.ndarray]:
    """Every (point, cell) pair of the mesh once, sorted by point: (cells, each point's first row)."""
    size = np.asarray(m["size"], np.int64)
    verts = np.asarray(m["verts"], np.int64)
    own, nei = np.asarray(m["owner"], np.int64), np.asarray(m["neighbour"], np.int64)
    fid = np.repeat(np.arange(len(size)), size)
    inner = fid < len(nei)
    p = np.concatenate([verts, verts[inner]])
    c = np.concatenate([own[fid], nei[fid[inner]]])
    pc = np.unique(p * (int(m["n_cells"]) + 1) + c)
    pts, cells = pc // (int(m["n_cells"]) + 1), pc % (int(m["n_cells"]) + 1)
    first = np.searchsorted(pts, np.arange(len(m["points"]) + 1))
    return cells, first


def _badness(fig: Mapping, metric: str) -> np.ndarray:
    v = np.asarray(fig[metric], float)
    return -v if LIMITS[metric][0] == "min" else v


def _newly_past(fig0: Mapping, fig1: Mapping) -> np.ndarray:
    """Per cell: a measure past checkMesh's limit after that was within it before, or a volume turned non-positive."""
    out = np.asarray(fig1["min_volume"], float) <= 0
    for k, (way, lim) in LIMITS.items():
        a, b = np.asarray(fig0[k], float), np.asarray(fig1[k], float)
        out |= (b > lim) & ~(a > lim) if way == "max" else (b < lim) & ~(a < lim)
    return out


def smooth(sm: dict, at: np.ndarray, free: np.ndarray, metric: str) -> np.ndarray | None:
    """VER-mark8: the points of the mesh `sm` (a small mesh of the mark and its ring) moved to better the measure
    `metric` of the cells `at`, or None when no move betters it. Only `free` points move (each one's cells all at the
    mark). Each sweep takes the worst WORST_SHARE of the cells at the mark; their free points, a set whose cells do not
    overlap at a time, are each tried towards the centre of their cells' centres (STEPS of the way) and a move is kept
    only when the worst of that point's cells by `metric` is better and none of its cells passes a limit it was within
    or turns inside out - so the worst at the mark never rises. Deterministic: the same mesh gives the same points."""
    from meshpipeline.engines import cfd_cell_measures as CM
    cells_of, first = _point_cells(sm)
    P = np.array(sm["points"], dtype=float)
    P0 = P.copy()
    trial_m = dict(sm)

    def figs(points):
        trial_m["points"] = points
        return CM._measure(trial_m)

    fig = figs(P)
    cand_all = np.flatnonzero(free)
    if not len(cand_all) or not at.any():
        return None
    # the cells a point's move changes: its own, and their neighbours across a face (a face's non-orthogonality is
    # both its cells' figure)
    own, nei = np.asarray(sm["owner"], np.int64), np.asarray(sm["neighbour"], np.int64)
    a2 = np.concatenate([own[: len(nei)], nei])
    b2_ = np.concatenate([nei, own[: len(nei)]])
    o = np.argsort(a2, kind="stable")
    a2, b2_ = a2[o], b2_[o]
    nb_first = np.searchsorted(a2, np.arange(int(sm["n_cells"]) + 1))
    aff = {}
    for p in cand_all:
        cs = cells_of[first[p]: first[p + 1]]
        aff[int(p)] = np.unique(np.concatenate([cs, *[b2_[nb_first[c]: nb_first[c + 1]] for c in cs]]))
    # judged on the cells at the mark only: a ring cell's points never move, so its figure changes only through a
    # face it shares with a cell at the mark, which that cell's figure carries too
    aff_at = {p: c[at[c]] for p, c in aff.items()}
    for _sweep in range(SWEEPS):
        bad = _badness(fig, metric)
        thr = np.quantile(bad[at], 1.0 - WORST_SHARE)
        hot = at & (bad >= thr)
        local = np.array([bad[aff_at[int(p)]].max() for p in cand_all])
        touches = np.array([hot[cells_of[first[p]: first[p + 1]]].any() for p in cand_all])
        order = cand_all[touches][np.argsort(-local[touches], kind="stable")]
        if not len(order):
            break
        kept_any = False
        todo = list(order)
        while todo:
            # a batch of points changing no cell in common: each cell's change is one point's doing
            taken = np.zeros(int(sm["n_cells"]), bool)
            batch, rest = [], []
            for p in todo:
                cs = aff[int(p)]
                if taken[cs].any():
                    rest.append(p)
                else:
                    taken[cs] = True
                    batch.append(p)
            todo = rest
            batch = np.asarray(batch, np.int64)
            _v, cc = CM.volumes_and_centres({**sm, "points": P})
            target = np.array([cc[cells_of[first[p]: first[p + 1]]].mean(axis=0) for p in batch])
            before = np.array([bad[aff_at[int(p)]].max() for p in batch])
            left = np.ones(len(batch), bool)
            for step in STEPS:
                if not left.any():
                    break
                T = P.copy()
                T[batch[left]] = P[batch[left]] + step * (target[left] - P[batch[left]])
                f2 = figs(T)
                b2, past = _badness(f2, metric), _newly_past(fig, f2)
                for i in np.flatnonzero(left):
                    cs = aff[int(batch[i])]
                    ca = aff_at[int(batch[i])]
                    if b2[ca].max() < before[i] - 1e-9 * max(abs(before[i]), 1.0) and not past[cs].any():
                        P[batch[i]] = T[batch[i]]
                        left[i] = False
                        kept_any = True
            fig = figs(P)
            bad = _badness(fig, metric)
        if not kept_any:
            break
    return None if np.array_equal(P, P0) else P


def _improve(case: Path, sel: np.ndarray, m: dict, fig: dict, metric: str, bashrc: str) -> dict:
    """VER-mark8: improveMeshQuality with every cell outside the mark held and no boundary point moved; kept only when
    the topology is untouched, every point outside the mark is where it was, the checks pass as before and the
    named measure at the mark is better."""
    from meshpipeline.engines import cfd_cell_measures as CM
    ok0, failed0 = _checks(case, bashrc)
    if failed0 >= NO_CHECK:
        return {"kept": False, "why": "the mesh's own check could not be run, so nothing there was moved"}
    tmp = _scratch(case)
    try:
        # the smoothing runs on a small mesh of the cells at the mark and one ring round them, never on the whole
        # mesh: a mark on a large external mesh is minutes, not hours. Only a point whose every cell is at the mark
        # moves, so the ring's cells (and every cell beyond) keep their shape exactly.
        ring = _ring(m, sel)
        keep = sel | ring
        pmap, _held_cells = _submesh(m, keep, ring[keep], tmp / "sub")
        ms = CM.read(tmp / "sub")
        held = held_points(m, sel)
        if ms is None or len(ms["points"]) != len(pmap):
            return {"kept": False, "why": "the cells there could not be improved without changing the mesh around them"}
        moved_sub = smooth(ms, sel[keep], ~held[pmap], metric)
        if moved_sub is None:
            return {"kept": False, "why": "the cells there are already as good as moving their points can make them"}
        pts = np.array(m["points"], dtype=float)
        pts[pmap] = moved_sub
        pts[held] = np.asarray(m["points"], dtype=float)[held]
        _write_points(tmp, pts)
        m2 = CM.read(tmp)
        if m2 is None or not _same_topology(m, m2):
            return {"kept": False, "why": "the cells there could not be improved without changing the mesh around them"}
        moved = np.linalg.norm(m2["points"] - m["points"], axis=1) > 0
        if (moved & held).any():
            return {"kept": False, "why": "the change would have moved points outside the spot you marked"}
        if not moved.any():
            return {"kept": False, "why": "the cells there are already as good as this mesh allows them to be"}
        fig2 = CM.measure_read(m2)
        before, after = _stats(fig, sel), _stats(fig2, sel) if fig2 else {}
        ok1, failed1 = _checks(tmp, bashrc)
        if failed1 >= NO_CHECK or failed1 > failed0 or (ok0 and not ok1):
            return {"kept": False, "why": "the improved cells failed a check the mesh passed", "before": before}
        if not _better(before, after, metric):
            return {"kept": False, "why": "moving the points there did not make that measure better", "before": before,
                    "tried": after}
        _adopt(case, tmp, ("points",))
        return {"kept": True, "before": before, "after": after, "points_moved": int(moved.sum())}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _first_layer(case: Path, m: dict, cc: np.ndarray, sel: np.ndarray, walls: list[dict]) -> float | None:
    """The first cell's height on the wall faces at the mark: twice the distance from the owner cell's centre to the
    face along its normal (median, metres)."""
    from meshpipeline.engines import cfd_cell_measures as CM
    Cf, Sf = CM._faces(m)
    hs = []
    for w in walls:
        f = np.arange(w["start"], w["start"] + w["n"])
        f = f[sel[m["owner"][f]]]
        if not len(f):
            continue
        n = Sf[f] / np.maximum(np.linalg.norm(Sf[f], axis=1), 1e-300)[:, None]
        hs.append(2.0 * np.abs(np.einsum("ij,ij->i", Cf[f] - cc[m["owner"][f]], n)))
    return float(np.median(np.concatenate(hs))) if hs and sum(len(x) for x in hs) else None


def _first_layer_at(m: dict, cc: np.ndarray, walls: list[dict], centre, radius: float,
                    under: float) -> tuple[float | None, float | None]:
    """(the first cell's height on the layered wall faces inside the mark's ring, on those beyond twice its radius) -
    medians, metres; a face is layered when its first cell is under `under`."""
    from meshpipeline.engines import cfd_cell_measures as CM
    if centre is None or radius <= 0:
        return None, None
    Cf, Sf = CM._faces(m)
    c = np.asarray(centre, float)
    at, rest = [], []
    for w in walls:
        f = np.arange(w["start"], w["start"] + w["n"])
        n = Sf[f] / np.maximum(np.linalg.norm(Sf[f], axis=1), 1e-300)[:, None]
        h = 2.0 * np.abs(np.einsum("ij,ij->i", Cf[f] - cc[m["owner"][f]], n))
        d = np.linalg.norm(Cf[f] - c, axis=1)
        lay = h < under
        at.append(h[lay & (d <= radius)])
        rest.append(h[lay & (d > 2.0 * radius)])
    a, r = np.concatenate(at) if at else np.zeros(0), np.concatenate(rest) if rest else np.zeros(0)
    return (float(np.median(a)) if len(a) else None), (float(np.median(r)) if len(r) else None)


def _layers(case: Path, sel: np.ndarray, m: dict, cc: np.ndarray, ask: Mapping, plan: Mapping, bashrc: str) -> dict:
    """VER-mark10: the first cells on the marked walls split (refineWallLayer -useSet), at the plan's growth; kept only
    when the mesh passes its checks as before."""
    from meshpipeline.engines import cfd_cell_measures as CM
    walls = [b for b in _boundary(case) if b["type"] == "wall"]
    if not walls:
        return {"kept": False, "why": "there is no wall there to grow layers on"}
    g = float(plan.get("growth") or DEFAULT_GROWTH)
    have = int(plan.get("layers") or 0)
    if ask.get("layers"):
        k = int(ask["layers"]) - have if have else int(ask["layers"]) - 1
    elif ask.get("layers_more"):
        k = int(ask["layers_more"])
    else:
        k = 0
    frac = 1.0 / (1.0 + g)
    built = _layer_built(case, ask, plan)
    if built is not None and (ask.get("first_mm") or ask.get("first_factor")):
        # VER-mark10 built: the wall stage rebuilt the layers there with the thinner first layer - measured here on
        # the delivered mesh against the plan's own first layer there (no split on top of it)
        # measured the same way at the mark and on the rest of the wall (its layered faces), so the bias of the
        # measure on a curved wall is the same on both
        under = LAYERED_BAND * float(built["plan_first_mm"]) * 1e-3
        at, rest = _first_layer_at(m, cc, walls, ask.get("center_m"), float(ask.get("radius_m") or 0.0), under)
        before = {"first_layer_m": rest, "where": "the rest of the wall", **({"layers": have} if have else {})}
        after = {"first_layer_m": at, "cells": int(sel.sum()), **({"layers": have} if have else {})}
        if at and rest and at < rest / THINNER_MIN:
            out = {"kept": True, "before": before, "after": after, "rebuilt": True}
            want = float(ask["first_mm"]) * 1e-3 if ask.get("first_mm") else None
            if want and at > FIRST_MM_REACH * want:
                # VER-mark26: a first layer in mm is done only when it was reached there; else partly, with both numbers
                out["short"] = f"{want * 1e3:.3g} mm was asked; {at * 1e3:.3g} mm is as thin as the layers there were built"
            return out
        return {"kept": False, "before": before, "tried": after,
                "why": "the layers were rebuilt there with a thinner first layer, but the delivered mesh's first "
                       "layer there is not thinner than on the rest of the wall"}
    if ask.get("first_mm") or ask.get("first_factor"):
        h0 = _first_layer(case, m, cc, sel, walls)
        want = float(ask["first_mm"]) * 1e-3 if ask.get("first_mm") else (h0 or 0) * float(ask["first_factor"])
        if h0 and want and want < h0:
            k = max(k, 1)
            frac = min(0.9, max(0.1, want / h0)) if k == 1 else frac
        elif h0 and want >= h0:
            return {"kept": False, "why": f"the first layer there is already {h0 * 1e3:.3g} mm; a thicker first layer "
                                          "is not made on the built mesh", "before": {"first_layer_m": h0}}
    if k <= 0:
        return {"kept": False, "why": "the wall there already has that many layers or more; layers are not removed "
                                      "from the built mesh", "before": {"layers": have}}
    k_done = min(k, MAX_SPLITS)
    before = {"first_layer_m": _first_layer(case, m, cc, sel, walls), "layers": have or None, "cells": int(sel.sum())}
    ok0, failed0 = _checks(case, bashrc)
    tmp = _scratch(case)
    try:
        names = " ".join(w["name"] for w in walls)
        cur_sel, cur_m, cc_cur = sel, m, cc
        for _i in range(k_done):
            _cellset(tmp, "markfixLayer", cur_sel)
            rc = _run(tmp, f"refineWallLayer -overwrite '({names})' {frac:.6g} -useSet markfixLayer", bashrc,
                      "log.refineWallLayer")
            m2 = CM.read(tmp)
            if rc != 0 or m2 is None:
                return {"kept": False, "why": "the wall's first cells there could not be split", "before": before}
            # the cells added are the split halves of the cells at the mark: the new region is the old one plus them
            _v, cc2 = CM.volumes_and_centres(m2)
            grown = np.zeros(m2["n_cells"], bool)
            grown[: len(cur_sel)] = cur_sel
            grown[len(cur_sel):] = True
            cur_sel, cur_m, cc_cur = grown, m2, cc2
        ok1, failed1 = _checks(tmp, bashrc)
        if failed1 >= NO_CHECK or failed1 > failed0 or (ok0 and not ok1):
            return {"kept": False, "why": "the extra layers there failed a check the mesh passed", "before": before}
        # the walls as the split mesh numbers its faces (the split moves every patch's first face)
        walls2 = [b for b in _boundary(tmp) if b["type"] == "wall"]
        after = {"first_layer_m": _first_layer(tmp, cur_m, cc_cur, cur_sel, walls2),
                 "layers": (have + k_done) if have else None, "cells": int(cur_sel.sum())}
        if (ask.get("first_mm") or ask.get("first_factor")) and not (
                before.get("first_layer_m") and after.get("first_layer_m")
                and after["first_layer_m"] < before["first_layer_m"]):
            # VER-mark10: never said to be done when the numbers do not show it
            return {"kept": False, "why": "splitting the wall's first cells there did not make the first layer "
                                          "thinner", "before": before, "tried": after}
        _adopt(case, tmp, ("points", "faces", "owner", "neighbour", "boundary", "cellZones", "faceZones",
                           "pointZones"))
        out = {"kept": True, "before": before, "after": after, "splits": k_done}
        if k_done < k:
            out["short"] = f"{k_done} of the {k} layers asked were added there"
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# #
# the step
# #

#: VER-mark10: a first layer is thinner when it is under the one it had by at least this factor
THINNER_MIN = 1.15
#: VER-mark26: a first layer asked in mm is reached when the one built at the mark is within this factor of it
FIRST_MM_REACH = 1.25
#: ...measured on the layered faces (at the mark and on the rest of the wall, alike): those whose first cell is under
#: this many of the plan's first layer (a hex core's wall also holds cut cubes with no layer, 16 mm on a 2.5 mm stack)
LAYERED_BAND = 2.0


def _layer_built(case: Path, ask: Mapping, plan: Mapping) -> dict | None:
    """The wall stage's record of this mark's layers rebuilt with a thinner first layer (bodyfit_mesh.LAYER_MARKS_FILE,
    in the workspace - `plan["ws"]` - or the case), when it built some there; None otherwise."""
    for d in (plan.get("ws"), case, Path(case).parent):
        if not d:
            continue
        try:
            rows = json.loads((Path(d) / LAYER_MARKS_FILE).read_text())
        except (OSError, ValueError):
            continue
        for r in rows if isinstance(rows, list) else ():
            if (str(r.get("ordinal")) == str(ask.get("ordinal")) and r.get("nodes") and r.get("plan_first_mm")
                    and r.get("built_first_mm") and float(r["built_first_mm"]) < float(r["plan_first_mm"])):
                return r
    return None


#: the wall stage's record of the marks' first layers (engines/bodyfit/bodyfit_mesh.LAYER_MARKS_FILE)
LAYER_MARKS_FILE = "bodyfit_layer_marks.json"


def _plan_layers(ws: Path) -> dict:
    for name in ("bodyfit_spec.json",):
        try:
            d = json.loads((ws / name).read_text())
            return {"layers": int(d.get("layers") or 0), "growth": float(d.get("layer_growth") or d.get("growth")
                                                                         or DEFAULT_GROWTH)}
        except (OSError, ValueError, TypeError):
            continue
    return {}


def _words_of(r: Mapping) -> str:
    b, a = r.get("before") or {}, r.get("after") or {}
    metric = r.get("metric") or ""
    if r.get("kind") in ("quality", "look") and metric and b.get(metric) and a.get(metric):
        name = metric.replace("_", " ")
        return (f"{name} at the mark: worst {b[metric]['worst']:.3g} -> {a[metric]['worst']:.3g}, "
                f"95% of cells {b[metric]['p95']:.3g} -> {a[metric]['p95']:.3g}, over {b.get('cells', 0):,} cells")
    if r.get("kind") == "layers" and r.get("rebuilt") and b.get("first_layer_m") and a.get("first_layer_m"):
        n = int(a.get("layers") or b.get("layers") or 0)
        return (f"first layer at the mark {b['first_layer_m'] * 1e3:.3g} -> {a['first_layer_m'] * 1e3:.3g} mm; "
                f"{f'{n} layers' if n else 'the same number of layers'} kept; graded back to the rest of the wall, "
                f"which keeps its {b['first_layer_m'] * 1e3:.3g} mm")
    if r.get("kind") == "layers" and b.get("first_layer_m") and a.get("first_layer_m"):
        k = int(r.get("splits") or 0)
        more = (f"layers there {b['layers']} -> {a['layers']}" if b.get("layers") and a.get("layers") else
                f"{k} more layer{'s' if k != 1 else ''} there")
        return f"first layer at the mark {b['first_layer_m'] * 1e3:.3g} -> {a['first_layer_m'] * 1e3:.3g} mm; {more}"
    return ""


def _measured(r: Mapping) -> list[dict]:
    b, a = r.get("before") or {}, r.get("after") or {}
    out = []
    for k in REPORTED:
        if isinstance(b.get(k), Mapping):
            out.append({"what": f"worst {k.replace('_', ' ')}", "before": b[k]["worst"],
                        "after": (a.get(k) or {}).get("worst"), "unit": ""})
    if b.get("first_layer_m"):
        out.append({"what": "first layer", "before": b["first_layer_m"] * 1e3,
                    "after": (a.get("first_layer_m") or 0) * 1e3 or None, "unit": "mm"})
    return out


def _wall_edges(case: Path, m: dict, sel: np.ndarray) -> float | None:
    """The median edge of the wall faces of the cells at the mark (metres) - the wall cell there, as the wall stage
    measures its triangles."""
    P, V, first, size, own = m["points"], m["verts"], m["start"], m["size"], m["owner"]
    lens = []
    for w in (b for b in _boundary(case) if b["type"] == "wall"):
        f = np.arange(w["start"], w["start"] + w["n"])
        f = f[sel[own[f]]]
        for k in f[:200_000]:
            v = V[first[k]: first[k] + size[k]]
            p = P[v]
            lens.append(np.linalg.norm(p - np.roll(p, -1, axis=0), axis=1))
    return float(np.median(np.concatenate(lens))) if lens else None


def _stage_before(ws: Path, local_id: str) -> dict:
    """The wall stage's own record of a picked place (engines/bodyfit/mark_sizing.built): the cells it had on the first
    wall mesh, the target and the cells built - {} on an engine that keeps none."""
    # the external wall stage keeps it in bodyfit_surface.json ("marks"), the internal one in bodyfit_isurface.json
    # ("marks_found": the internal rows read no "before" at all and said "not reached" on a spot made 0.63x, 10 Dec)
    for name in STAGE_RECORDS:
        try:
            rec = json.loads((ws / name).read_text())
        except (OSError, ValueError):
            continue
        for key in ("marks", "marks_found"):
            got = next((dict(r) for r in rec.get(key) or () if str(r.get("id")) == str(local_id)), None)
            if got:
                return got
    return {}


#: the wall stages' records of the picked places (external, internal)
STAGE_RECORDS = ("bodyfit_surface.json", "bodyfit_isurface.json")


def _sized(ws: Path, case: Path, mk: Mapping, a: Mapping, m: dict, sel: np.ndarray) -> dict:
    """A size asked at a mark (finer, coarser, a size) is made by the engine; here it is measured on the delivered
    mesh: the wall cell at the mark, against the cells it had (the wall stage's first mesh) and the target."""
    after = _wall_edges(case, m, sel)
    st = _stage_before(ws, str(mk.get("local_id") or ""))
    before = float(st["before_mm"]) * 1e-3 if st.get("before_mm") else None
    target = (float(a["size_mm"]) * 1e-3 if a.get("kind") == "size" and a.get("size_mm") else
              (float(st["target_mm"]) * 1e-3 if st.get("target_mm") else None))
    row: dict[str, Any] = {"before": {"wall_cell_m": before}, "after": {"wall_cell_m": after}, "target_m": target}
    if after is None:
        row.update(status="not_done", said="no wall of the mesh lies at the spot you marked, so no size was set there")
        return row
    kind = a.get("kind")
    if kind == "size" and target:
        ok = after <= 1.15 * target and after >= target / 1.6
    elif kind == "coarser":
        ok = before is not None and after > 1.15 * before
    else:
        ok = before is not None and after < before / 1.15
    reach = f"{after * 1e3:.3g} mm" + (f" (it was {before * 1e3:.3g} mm)" if before else "")
    if ok:
        row.update(status="done", said=f"wall cells at the mark now {reach}" +
                   (f", {target * 1e3:.3g} mm asked" if kind == "size" and target else ""))
    elif before is not None and ((kind == "coarser" and after > before) or (kind != "coarser" and after < before)):
        row.update(status="partly", said=f"wall cells at the mark now {reach}; not all the way to what was asked "
                                         "(the part's curvature and the cells around it hold them there)")
    else:
        row.update(status="not_done", said=f"wall cells at the mark are {reach}; the size asked was not reached there")
    return row


def rework(ws, *, bashrc: str | None = None, case=None) -> list[dict]:
    """VER-mark8..VER-mark11 on the built mesh: each mark's quality, look and layer asks met on its cells, in mark order; the
    record of each kept in mark_results.json (once: a second call reads it). [] when there is nothing to do here.
    Never raises."""
    ws = Path(ws)
    if (ws / RESULTS).exists():
        return read_results(ws)
    marks = read_asks(ws)
    jobs = []
    for mk in marks:
        from meshpipeline.application.mark_asks import asks_of
        for a in asks_of(mk.get("ask")):
            if a.get("kind") in ("quality", "look", "layers", "finer", "coarser", "size"):
                jobs.append((mk, a))
    if not jobs:
        return []
    case = Path(case) if case else ws
    results: list[dict] = []
    try:
        rc = _bashrc(bashrc)
        plan = _plan_layers(ws)
        for mk, a in jobs:
            # VER-mark11: one mark's step that fails leaves the mesh as it was there and the other marks still run
            try:
                row = _one(ws, case, mk, a, rc, plan)
            except Exception as exc:  # noqa: BLE001
                logger.warning("mark rework stopped at mark %s", mk.get("ordinal"), exc_info=True)
                row = {"ordinal": mk.get("ordinal"), "kind": a.get("kind"), "status": "not_done",
                       "why": "the change at this mark could not be made", "error": type(exc).__name__}
            if not row.get("said"):
                row["said"] = (row.get("why") or "the change at this mark was not made") + \
                    "; the mesh there was kept as it was"
            results.append(row)
    finally:
        try:
            (ws / RESULTS).write_text(json.dumps(results, indent=1, default=float))
        except OSError:
            pass
    return results


#: VER-mark8..11: the rows whose step changed the cells of the built mesh (a layer split, points moved); a layer the wall
#: stage rebuilt before the fill ("rebuilt") was measured here, not changed here
def changed_mesh(rows: list[dict]) -> bool:
    return any(isinstance(r, Mapping) and r.get("kept") and not r.get("rebuilt") for r in rows or ())


def rework_beside_mesher(ws, *, bashrc: str) -> bool:
    """VER-mark8..11 WHERE THE MESHER RAN: the marks' asks met on the built mesh in the mesh runner, which carries
    OpenFOAM - the worker that finalizes carries none, so a step left to it never runs (a hex core's "make the first
    layer thinner here" came back unchanged after a full rebuild, 10 Dec). Every OpenFOAM route's runner calls this
    before its last check; the finalize's call then reads the rows kept here. True when the mesh changed (its check
    and figures must be taken again). Never raises."""
    try:
        return changed_mesh(rework(ws, bashrc=bashrc))
    except Exception:  # noqa: BLE001 - a mark step never loses a mesh
        logger.warning("mark rework beside the mesher failed", exc_info=True)
        return False


def _not_run(case: Path, m: dict, cc: np.ndarray, sel: np.ndarray, a: Mapping,
             plan: Mapping) -> tuple[str, dict | None]:
    """VER-mark26: what is said when the step that changes the cells at a mark cannot run here (no OpenFOAM where the
    mesh is finished) - for a layer ask, the first layer as it stands at the mark, measured, so the row still carries
    numbers; (words, the "before" figures or None)."""
    plain = "the step that changes the cells at a mark could not run where this mesh was finished"
    if a.get("kind") != "layers":
        return plain + "; the mesh there was kept as it was", None
    try:
        walls = [b for b in _boundary(case) if b["type"] == "wall"]
        h0 = _first_layer(case, m, cc, sel, walls) if walls else None
    except Exception:  # noqa: BLE001 - the words without the figure
        h0 = None
    n = int(plan.get("layers") or 0)
    if not h0:
        return plain + "; the layers there were kept as they were", None
    kept = f"{n} layers" if n else "the layers"
    return (plain + f"; the first layer there is still {h0 * 1e3:.3g} mm and {kept} were kept as they were",
            {"first_layer_m": h0, **({"layers": n} if n else {})})


def _one(ws: Path, case: Path, mk: dict, a: dict, rc: str, plan: dict) -> dict:
    """One mark's ask on the built mesh: the row mark_results.json keeps for it."""
    from meshpipeline.engines import cfd_cell_measures as CM

    row: dict[str, Any] = {"ordinal": mk.get("ordinal"), "kind": a["kind"]}
    m = CM.read(case)
    if m is None:
        return {**row, "status": "not_done", "why": "the mesh is too large to change at the mark here"}
    fig = CM.measure_read(m) if a["kind"] in ("quality", "look") else {}
    if fig is None:
        return {**row, "status": "not_done", "why": "the mesh is too large to measure at the mark here"}
    vol, cc = CM.volumes_and_centres(m)
    sel = region(case, mk, m, cc, np.cbrt(np.abs(vol)))
    row["cells"] = int(sel.sum())
    if not sel.any():
        return {**row, "status": "not_done", "why": "no cell of the mesh lies at the spot you marked"}
    if a["kind"] in ("finer", "coarser", "size"):
        got = _sized(ws, case, mk, a, m, sel)
        row.update(got)
        b, af = got["before"]["wall_cell_m"], got["after"]["wall_cell_m"]
        row["measured"] = [{"what": "wall cell at the mark", "before": b * 1e3 if b else None,
                            "after": af * 1e3 if af else None, "unit": "mm"}]
        return row
    st = _stats(fig, sel) if a["kind"] in ("quality", "look") else {}
    if a["kind"] in ("quality", "look"):
        metric = METRIC_OF.get(str(a.get("metric") or ""), "skewness")
        past = _past(st)
        if a["kind"] == "look" and not past:
            row.update(status="done", metric="", before=st, after=st,
                       said=("the cells there are within every limit: worst non-orthogonality "
                             f"{st.get('non_orthogonality', {}).get('worst', 0):.3g}, worst skewness "
                             f"{st.get('skewness', {}).get('worst', 0):.3g}; nothing was changed"))
            row["measured"] = _measured(row)
            return row
        if a["kind"] == "look":
            metric = past[0]
        row.update(metric=metric, before=st, after=st)
    lay = {**a, "ordinal": mk.get("ordinal"), "center_m": mk.get("center_m"), "radius_m": mk.get("radius_m")}
    # VER-mark26: layers the wall stage already built thinner at the mark are measured on the delivered mesh, which
    # needs no OpenFOAM - so a worker without it still says what was built there, with its numbers
    built_here = (a["kind"] == "layers" and bool(a.get("first_mm") or a.get("first_factor"))
                  and _layer_built(case, lay, {**plan, "ws": str(ws)}) is not None)
    if not Path(rc).exists() and not built_here:
        said, before = _not_run(case, m, cc, sel, a, plan)
        row.update(status="not_done", said=said, **({"before": before} if before else {}))
        row["measured"] = _measured(row)
        return row
    try:
        if a["kind"] in ("quality", "look"):
            got = _improve(case, sel, m, fig, row["metric"], rc)
            row.update(rule=RULE_QUALITY if a["kind"] == "quality" else RULE_LOOK, **got)
        else:
            got = _layers(case, sel, m, cc, lay, {**plan, "ws": str(ws)}, rc)
            row.update(rule=RULE_LAYERS, **got)
    except Exception as exc:  # noqa: BLE001 - VER-mark11: the cells there stay as built; what was measured is said
        logger.warning("mark rework step failed at mark %s", mk.get("ordinal"), exc_info=True)
        row.update(kept=False, why="the change at this mark could not be made", error=type(exc).__name__)
    if row.get("kept"):
        row["status"] = "partly" if row.get("short") else "done"
        row["said"] = _words_of(row) + (f" ({row['short']})" if row.get("short") else "")
    else:
        row["status"] = "not_done"
        row["said"] = (row.get("why") or "") + "; the mesh there was kept as it was"
    row["measured"] = _measured(row)
    return row


__all__ = ["FILE", "LIMITS", "RESULTS", "RULE_KEEP", "RULE_LAYERS", "RULE_LOOK", "RULE_QUALITY", "changed_mesh",
           "read_asks", "read_results", "region", "rework", "rework_beside_mesher", "write_asks"]
