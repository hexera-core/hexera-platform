# Responsibility: THE ASKS AT A MARK THAT ARE MET ON THE BUILT MESH ITSELF, ON EVERY OPENFOAM ROUTE (docs/RULES.md VER-mark8..VER-mark11): better cell shapes there (a named measure, or "clumped, spread them out"), a look there (fix what is past a limit, else say what was measured), more layers or a thinner first layer on the marked walls - each done on the cells at the mark only, every other point of the mesh left exactly where it was, kept only when the whole mesh still passes its check and the measure there is better; else the mesh as built is kept and that is said with the numbers.
# Boundaries: runs OpenFOAM's own tools on the case (improveMeshQuality moves points; refineWallLayer splits the wall's first cells) in a scratch copy, and adopts the result only after measuring it (engines/cfd_cell_measures, checkMesh). It reads mark_asks.json (written before meshing by engines/cfd_requirements) and writes mark_results.json; it never changes an engine's plan and never fails a run.
# Collaborates with: engines/cfd_requirements.read_for_attempt (write_asks), the OpenFOAM-family finalize steps and snappy/native._measure (rework, before the mesh is checked), application/final_result (mark_results in the result).
"""THE ASKS MET ON THE BUILT MESH, AT THE MARK (VER-mark8..VER-mark11).

VER-mark8  "Fix the skewness / non-orthogonality / aspect ratio / Jacobian here", "these cells are clumped, spread them
        out": the points of the cells at the mark are moved (improveMeshQuality, every cell outside the mark held), the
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
#: improveMeshQuality's passes
ITERS, LOOPS = 50, 10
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
                    "words": str(n.get("text") or "")})
    (ws / RESULTS).unlink(missing_ok=True)
    if out:
        (ws / FILE).write_text(json.dumps(out, indent=1))
    else:
        (ws / FILE).unlink(missing_ok=True)
    return out


def read_asks(ws) -> list[dict]:
    try:
        got = json.loads((Path(ws) / FILE).read_text())
        return [g for g in got if isinstance(g, dict)] if isinstance(got, list) else []
    except (OSError, ValueError):
        return []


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
    return [{"name": n, "n": int(v[0]), "start": int(v[1]), "type": str(v[2])} for n, v in b.items()]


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
        return False, 99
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


def _improve(case: Path, sel: np.ndarray, m: dict, fig: dict, metric: str, bashrc: str) -> dict:
    """VER-mark8: improveMeshQuality with every cell outside the mark held and no boundary point moved; kept only when
    the topology is untouched, every point outside the mark is where it was, the checks pass as before and the
    named measure at the mark is better."""
    from meshpipeline.engines import cfd_cell_measures as CM
    ok0, failed0 = _checks(case, bashrc)
    tmp = _scratch(case)
    try:
        # the smoothing runs on a small mesh of the cells at the mark and one ring round them (the ring held), never
        # on the whole mesh: a mark on a large external mesh is minutes, not hours
        ring = _ring(m, sel)
        sub = tmp / "sub"
        pmap, sub_held = _submesh(m, sel | ring, ring[sel | ring], sub)
        shutil.copytree(Path(case) / "system", sub / "system")
        _cellset(sub, "markfixHeld", sub_held)
        rc = _run(sub, f"improveMeshQuality -constrainedCellsSet markfixHeld -nIterations {ITERS} -nLoops {LOOPS} "
                       "-nSurfaceIterations 0", bashrc, "log.improveMeshQuality")
        ms = CM.read(sub)
        if rc != 0 or ms is None or len(ms["points"]) != len(pmap):
            return {"kept": False, "why": "the cells there could not be improved without changing the mesh around them"}
        held = held_points(m, sel)
        pts = np.array(m["points"], dtype=float)
        pts[pmap] = ms["points"]
        # a point the tool moved that it was told to hold (a wall point, a point of a cell outside the mark) goes back
        # exactly where it was; only the moves inside the mark are judged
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
        if failed1 > failed0 or (ok0 and not ok1):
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
        if failed1 > failed0 or (ok0 and not ok1):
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
    if r.get("kind") == "layers" and b.get("first_layer_m") and a.get("first_layer_m"):
        return (f"first layer at the mark {b['first_layer_m'] * 1e3:.3g} -> {a['first_layer_m'] * 1e3:.3g} mm, "
                f"{r.get('splits', 0)} more layer{'s' if r.get('splits', 0) != 1 else ''} there")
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
    try:
        rec = json.loads((ws / "bodyfit_surface.json").read_text())
    except (OSError, ValueError):
        return {}
    return next((dict(r) for r in rec.get("marks") or () if str(r.get("id")) == str(local_id)), {})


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
    if not Path(rc).exists():
        row.update(status="not_done", said="the step that changes the cells at a mark did not run where this mesh "
                                           "was made; the mesh there was kept as it was")
        row["measured"] = _measured(row)
        return row
    try:
        if a["kind"] in ("quality", "look"):
            got = _improve(case, sel, m, fig, row["metric"], rc)
            row.update(rule=RULE_QUALITY if a["kind"] == "quality" else RULE_LOOK, **got)
        else:
            got = _layers(case, sel, m, cc, a, plan, rc)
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


__all__ = ["FILE", "LIMITS", "RESULTS", "RULE_KEEP", "RULE_LAYERS", "RULE_LOOK", "RULE_QUALITY", "read_asks",
           "read_results", "region", "rework", "write_asks"]
