# Rule ids: AIVOL-6.
# Owns: refine_box / refine_near_patch - a true local refinement of a finished OpenFOAM mesh: pick the cells (a box,
# or within a distance of a patch), keep off the layer cells and every cell that is not a plain hexahedron with a
# buffer ring, keep the 2:1 rule at the set's edge, split the set 2x2x2 in place (OpenFOAM refineHexMesh), then
# prove it: every untouched cell identical, checkMesh no worse.
"""Local refinement of a finished flow mesh (the AI loop's first CFD hand).

The contract is the shell region tools': `refine(case, region, out_case, run)` returns a `LocalResult` (ok, mesh,
touched, frozen_ok, checks before / after, a plain note) and never raises. A result with more failed checkMesh
checks than the mesh had, or with an untouched cell changed, is refused (ok False, the mesh left as it was).

What it can and cannot do, in plain words:
- it splits plain hexahedra (8 corners, 6 four-sided faces) into 8; an octree core's cells are that;
- it never touches the wall-layer cells, the tetrahedra / prisms / polyhedra of a body-fitted near-wall zone, or
  the octree's own transition cells (a hexahedron with a split face is a polyhedron), nor a ring of cells round them;
- at the set's edge it keeps 2:1: a picked cell whose neighbour outside is larger takes that neighbour in (when it
  can be split) or is dropped, so the result never steps more than 2:1;
- it cannot coarsen.
"""
from __future__ import annotations

import logging
import re
import shutil
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from meshpipeline.engines.volume_ai_mesh import VolumeMesh, from_polymesh

logger = logging.getLogger(__name__)

RULE = "AIVOL-6"
#: a cell this flat (its measured aspect ratio) is a boundary-layer cell: never split, and kept a ring away from
LAYER_ASPECT = 5.0
#: rings of cells kept between the set and any cell that cannot be split
BUFFER_RINGS = 1
#: a neighbour outside the set larger than this many times a set cell would step more than 2:1 after the split
STEP_OVER = 1.5
#: the cell set's name in constant/polyMesh/sets
SET_NAME = "aiRefine"
#: an untouched cell counts as identical when its centre and volume agree to this share of its size
SAME_TOL = 1e-6
#: OpenFOAM refineMesh's dictionary for the cell cutter: cut every cell of the set in the three global directions,
#: by geometry (not a hex's own topology)
REFINE_MESH_DICT = """FoamFile
{{
    version 2.0;
    format ascii;
    class dictionary;
    object refineMeshDict;
}}
set {name};
coordinateSystem global;
globalCoeffs
{{
    tan1 (1 0 0);
    tan2 (0 1 0);
}}
directions (tan1 tan2 normal);
useHexTopology false;
geometricCut true;
writeMesh false;
"""


@dataclass
class LocalResult:
    ok: bool
    mesh: str = ""
    touched: int = 0
    frozen_ok: bool = False
    checks_before: dict = field(default_factory=dict)
    checks_after: dict = field(default_factory=dict)
    note: str = ""
    picked: int = 0
    cells_before: int = 0
    cells_after: int = 0
    inside_before: int = 0
    inside_after: int = 0
    outside_before: int = 0
    outside_after: int = 0
    outside_changed: int = 0
    dropped: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------------------------- cells
def cell_shapes(v: VolumeMesh) -> tuple[np.ndarray, np.ndarray]:
    """(plain hexahedron per cell: 6 four-sided faces on 8 points; each cell's point count)."""
    own, nei = v.m["owner"], v.m["neighbour"]
    size = v.m["size"]
    nf = np.bincount(own, minlength=v.n_cells) + np.bincount(nei, minlength=v.n_cells)
    quad = (size == 4).astype(np.int64)
    nq = np.bincount(own, weights=quad, minlength=v.n_cells) + np.bincount(nei, weights=quad[: len(nei)],
                                                                          minlength=v.n_cells)
    # points per cell: the distinct vertices of its faces
    st, V = v.m["start"], v.m["verts"]
    fid = np.repeat(np.arange(len(size)), size)
    cell_o = own[fid]
    pairs = [np.c_[cell_o, V]]
    inner = fid < len(nei)
    pairs.append(np.c_[nei[fid[inner]], V[inner]])
    cp = np.unique(np.vstack(pairs), axis=0)
    npts = np.bincount(cp[:, 0], minlength=v.n_cells)
    del st
    return (nf == 6) & (nq == 6) & (npts == 8), npts


def _neighbours(v: VolumeMesh):
    from scipy.sparse import coo_matrix
    own, nei = v.m["owner"], v.m["neighbour"]
    a = own[: len(nei)]
    n = v.n_cells
    return coo_matrix((np.ones(2 * len(nei)), (np.r_[a, nei], np.r_[nei, a])), shape=(n, n)).tocsr()


def _grow(adj, mask: np.ndarray, rings: int) -> np.ndarray:
    out = mask.copy()
    for _ in range(rings):
        out = out | (adj @ out.astype(float) > 0)
    return out


def region_cells(v: VolumeMesh, region: dict) -> np.ndarray:
    """The cells whose centre lies in the region (mm): {"box": [[x0,y0,z0],[x1,y1,z1]]} or {"patch": name,
    "distance_mm": d} (cells within d of that patch's faces)."""
    _vol, cc = v.cell_geometry
    if "box" in region:
        lo, hi = (np.asarray(x, float) for x in region["box"])
        return np.flatnonzero(np.all((cc >= lo) & (cc <= hi), axis=1))
    if "patch" in region:
        from scipy.spatial import cKDTree
        p = next((p for p in v.patches if p["name"] == region["patch"]), None)
        if p is None:
            return np.zeros(0, np.int64)
        C = v.face_geometry[0][p["start"]: p["start"] + p["n"]]
        d = cKDTree(C).query(cc)[0]
        return np.flatnonzero(d <= float(region.get("distance_mm", 0.0)))
    return np.zeros(0, np.int64)


#: the region's splittable cells must be at least this share plain hexahedra for the hex splitter; below it (a
#: tetrahedral or polyhedral core) the cell cutter splits any cell that is not a layer cell
HEX_SHARE = 0.5


def pick_cells(v: VolumeMesh, region: dict, *, aspect: np.ndarray | None = None,
               mode: str = "auto") -> tuple[np.ndarray, dict]:
    """The cells to split and how: mode "hex" (plain hexahedra only, OpenFOAM refineHexMesh: each into 8) or "cut"
    (any cell that is not a layer cell, OpenFOAM refineMesh's cell cutter: cut through its edges' middles in three
    directions); "auto" takes "hex" when the region is mostly plain hexahedra. Layer cells and every cell the mode
    cannot split are left with BUFFER_RINGS round them, then the 2:1 rule at the set's edge. Returns (cells, why:
    the counts and the mode)."""
    hexa, _np = cell_shapes(v)
    vol, _cc = v.cell_geometry
    h = np.cbrt(vol)
    if aspect is None:
        from meshpipeline.engines.cfd_cell_measures import measure_read
        fig = measure_read(v.m) or {}
        aspect = fig.get("aspect_ratio")
    layer = np.zeros(v.n_cells, bool) if aspect is None else np.asarray(aspect) >= LAYER_ASPECT
    want = np.zeros(v.n_cells, bool)
    want[region_cells(v, region)] = True
    if mode == "auto":
        cand = want & ~layer
        mode = "hex" if cand.any() and (hexa & cand).sum() >= HEX_SHARE * cand.sum() else "cut"
    splittable = hexa & ~layer if mode == "hex" else ~layer
    adj = _neighbours(v)
    blocked = _grow(adj, ~splittable, BUFFER_RINGS)
    why = {"mode": mode, "in_region": int(want.sum()), "not_a_plain_hex": int((want & ~hexa).sum()),
           "layer_cells": int((want & layer).sum()), "buffer_ring": int((want & blocked & splittable).sum())}
    S = want & ~blocked
    own, nei = v.m["owner"], v.m["neighbour"]
    a = own[: len(nei)]
    added = dropped = 0
    for _ in range(50):
        # faces with one side in the set: the outside cell larger than STEP_OVER x the inside one
        edge = S[a] != S[nei]
        ins = np.where(S[a], a, nei)[edge]
        out = np.where(S[a], nei, a)[edge]
        big = h[out] > STEP_OVER * h[ins]
        if not big.any():
            break
        take = np.unique(out[big][~blocked[out[big]]])
        drop = np.unique(ins[big][blocked[out[big]]])
        if len(take):
            S[take] = True
            added += len(take)
        if len(drop):
            S[drop] = False
            dropped += len(drop)
        if not len(take) and not len(drop):
            break
    why.update({"added_for_2to1": added, "dropped_for_2to1": dropped})
    return np.flatnonzero(S), why


def write_cell_set(case: Path, cells: np.ndarray, name: str = SET_NAME) -> Path:
    d = Path(case) / "constant" / "polyMesh" / "sets"
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    head = ('FoamFile\n{\n    version 2.0;\n    format ascii;\n    class cellSet;\n    location '
            '"constant/polyMesh/sets";\n    object ' + name + ';\n}\n\n')
    p.write_text(head + f"{len(cells)}\n(\n" + "\n".join(str(int(c)) for c in cells) + "\n)\n")
    return p


# ---------------------------------------------------------------------------------------------- checks
_FAILED = re.compile(r"Failed\s+(\d+)\s+mesh checks")


def parse_check(text: str) -> dict:
    """checkMesh's verdict and worst figures from its log."""
    out: dict = {"failed": 0 if "Mesh OK" in text else None}
    m = _FAILED.search(text)
    if m:
        out["failed"] = int(m.group(1))
    for key, pat in (("non_ortho_max", r"Mesh non-orthogonality Max:\s*([-\d.eE+]+)"),
                     ("skewness_max", r"Max skewness =\s*([-\d.eE+]+)"),
                     ("cells", r"cells:\s+(\d+)")):
        mm = re.search(pat, text)
        if mm:
            out[key] = float(mm.group(1)) if key != "cells" else int(mm.group(1))
    out["lines"] = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("***")][:8]
    return out


def frozen_check(before: VolumeMesh, after: VolumeMesh, touched: np.ndarray) -> tuple[int, int, int]:
    """Every cell of `before` not in `touched` must be in `after` unchanged (the same centre and volume; a face of it
    split by its refined neighbour adds points on the face, not a change of shape). Returns (outside cells before,
    their matches after, changed)."""
    from scipy.spatial import cKDTree
    vb, cb = before.cell_geometry
    va, ca = after.cell_geometry
    keep = np.ones(before.n_cells, bool)
    keep[touched] = False
    idx = np.flatnonzero(keep)
    hb = np.cbrt(vb[idx])
    d, j = cKDTree(ca).query(cb[idx])
    same = (d <= SAME_TOL * hb + 1e-12) & (np.abs(va[j] - vb[idx]) <= SAME_TOL * vb[idx] + 1e-15)
    return len(idx), int(same.sum()), int((~same).sum())


# ---------------------------------------------------------------------------------------------- the tool
def refine(case, region: dict, out_case, run, *, unit_mm: float = 1000.0, label: str = "") -> LocalResult:
    """Split the cells of `region` (mm) of the mesh in `case` into a copy at `out_case`. `run(cmd, case) -> (code,
    text)` runs an OpenFOAM command in a case (the caller's OpenFOAM environment). Never raises."""
    try:
        return _refine(Path(case), region, Path(out_case), run, unit_mm=unit_mm, label=label)
    except Exception as exc:  # noqa: BLE001 - a local tool never ends a run
        logger.warning("local refine failed", exc_info=True)
        return LocalResult(ok=False, note=f"the local refinement stopped: {exc}")


def _copy_case(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    (dst / "constant").mkdir(parents=True)
    shutil.copytree(src / "constant" / "polyMesh", dst / "constant" / "polyMesh")
    sets = dst / "constant" / "polyMesh" / "sets"
    if sets.exists():
        shutil.rmtree(sets)
    for f in ("cellLevel", "pointLevel", "level0Edge", "refinementHistory", "cellZones", "faceZones",
              "pointZones"):
        p = dst / "constant" / "polyMesh" / f
        if p.exists() and f in ("cellLevel", "pointLevel", "level0Edge", "refinementHistory"):
            p.unlink()                       # levels a merged mesh no longer matches: hexRef8 reads all at 0
    shutil.copytree(src / "system", dst / "system") if (src / "system").exists() else None
    if not (dst / "system" / "controlDict").exists():
        (dst / "system").mkdir(exist_ok=True)
        (dst / "system" / "controlDict").write_text(
            'FoamFile\n{\n    version 2.0;\n    format ascii;\n    class dictionary;\n    object controlDict;\n}\n'
            "application none;\nstartFrom latestTime;\nstartTime 0;\nstopAt endTime;\nendTime 1;\ndeltaT 1;\n"
            "writeControl timeStep;\nwriteInterval 1;\nwriteFormat binary;\nwritePrecision 12;\n")


def _refine(case: Path, region: dict, out: Path, run, *, unit_mm: float, label: str) -> LocalResult:
    before = from_polymesh(case, unit_mm=unit_mm)
    if before is None:
        return LocalResult(ok=False, note="the mesh could not be read")
    before.kind = "cfd"
    cells, why = pick_cells(before, region)
    inside0 = region_cells(before, region)
    res = LocalResult(ok=False, picked=len(cells), cells_before=before.n_cells, inside_before=len(inside0),
                      outside_before=before.n_cells - len(inside0), dropped=why)
    if not len(cells):
        res.note = (f"nothing to split here: of {why['in_region']} cells in the region, {why['not_a_plain_hex']} are "
                    f"not plain hexahedra, {why['layer_cells']} are layer cells and {why['buffer_ring']} lie in the "
                    "ring kept round them.")
        return res
    _copy_case(case, out)
    code, text = run("checkMesh -constant", out)
    res.checks_before = parse_check(text)
    write_cell_set(out, cells)
    hexmode = why.get("mode") == "hex"
    if hexmode:
        cmd = f"refineHexMesh {SET_NAME} -overwrite"
    else:
        (out / "system" / "refineMeshDict").write_text(REFINE_MESH_DICT.format(name=SET_NAME))
        cmd = "refineMesh -dict system/refineMeshDict -overwrite"
    code, text = run(cmd, out)
    if code != 0:
        res.note = (f"OpenFOAM's {cmd.split()[0]} refused the set: "
                    + " ".join(text.strip().splitlines()[-3:])[:300])
        return res
    code, text = run("checkMesh -constant", out)
    res.checks_after = parse_check(text)
    after = from_polymesh(out, unit_mm=unit_mm)
    if after is None:
        res.note = "the refined mesh could not be read back"
        return res
    after.kind = "cfd"
    n_out, n_same, n_changed = frozen_check(before, after, cells)
    res.cells_after = after.n_cells
    inside1 = region_cells(after, region)
    res.inside_after = len(inside1)
    res.outside_after = after.n_cells - len(inside1)
    res.touched = len(cells)
    res.outside_changed = n_changed
    res.frozen_ok = n_changed == 0
    fb, fa = res.checks_before.get("failed"), res.checks_after.get("failed")
    worse = fb is not None and fa is not None and fa > fb
    count_ok = after.n_cells == before.n_cells + 7 * len(cells) if hexmode else after.n_cells > before.n_cells
    res.ok = res.frozen_ok and not worse and count_ok
    res.mesh = str(out)
    how = "split into 8 each" if hexmode else "cut through their edges' middles in three directions"
    res.note = (f"{len(cells)} cells {how} ({before.n_cells} -> {after.n_cells} cells); "
                f"{n_same} of the {n_out} cells left alone are unchanged"
                + (f", {n_changed} changed" if n_changed else "")
                + f"; checkMesh failed checks {fb} -> {fa}."
                + (" Refused: more failed checks than before." if worse else "")
                + ("" if count_ok else f" Refused: the cell count came out {after.n_cells}."))
    if why.get("added_for_2to1") or why.get("dropped_for_2to1"):
        res.note += (f" To keep 2:1 at the edge {why['added_for_2to1']} cells were added and "
                     f"{why['dropped_for_2to1']} dropped.")
    return res


__all__ = ["LocalResult", "RULE", "cell_shapes", "frozen_check", "parse_check", "pick_cells", "refine",
           "region_cells", "write_cell_set"]
