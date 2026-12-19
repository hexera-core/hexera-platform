# Responsibility: Mesh the closed fluid solid of an internal flow with gmsh where the mesh is built (the mesh image): the surface on the solid's own CAD faces sized per face from the plan, then route iA (gmsh prism layers on the wall, the caps rebuilt on the layer top's rim, tetrahedra in the core) or route iB (plain tetrahedra, for snappyHexMesh to add the layers).
# Owns: the internal gmsh stages and their record (bodyfit_<stage>.json); which face is wall and which is which opening.
# Boundaries: one stage per process (a gmsh crash costs only its stage); it reads the plan (bodyfit_spec.json), the size file and the fluid record and decides nothing they did not. Millimetres inside gmsh, metres in every file it writes.
# Collaborates with: engines/bodyfit/internal_run.py (runs it, converts and checks), engines/bodyfit/fluid_solid.py (the solid and its caps), engines/bodyfit/internal_plan.py (the sizes), engines/bodyfit/bodyfit_mesh.py (the outward test of a closed surface).
"""usage: python -m meshpipeline.engines.bodyfit.internal_mesh <workspace> <isurface|iP|iP1|iA|iB|iBprobe|icore> [threads] [hexcore]

isurface  import the fluid solid, name its faces (each opening's cap by the fluid record, the rest wall), size each
          CAD face from the plan's passage field (CFDREQ-61), mesh it -> bodyfit_isurface.msh (mm, named groups)
iA        the wall (triangles turned into the fluid) + prism layers (gmsh extrusion, heights cut where layer tops
          would meet) + caps rebuilt on the layer top's rim + tetrahedra -> bodyfit_iA.msh (metres)
iB        the whole surface + tetrahedra, no layers -> bodyfit_iB.msh (metres)
iP, iP1   route P's own prism layers (none on an opening's rim) + tetrahedra (HXT; iP1 Delaunay), stitched
          -> constant/polyMesh (metres); with "hexcore" after the threads (INT-tmp22) the tetrahedra fill only the
          band between the layer top and the hex core's join (hexcore_join.npz), which is its own patch
icore     INT-tmp22: the closed fluid wall (wall + caps) -> bodyfit_surface.stl (mm), for the hex core inside
LAD-cfd-25: each route's tetrahedra are tried with HXT, then gmsh's Delaunay, then the frontal method.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import numpy as np

from meshpipeline.engines.bodyfit import internal_plan as _IP

MM = 1000.0
FAILED = 4
SURFACE_MSH = "bodyfit_isurface.msh"
#: LAD-cfd-25: the 3D algorithms tried in turn (HXT, Delaunay, frontal)
ALGORITHMS_3D = (10, 1, 4)
#: curved faces: triangles round a full circle (the lab's)
CURVATURE_POINTS = 16


def curvature_points(spec: dict) -> int:
    """The wall's cells round a full turn of a curved face: the engineer's (spec curvature_points, 0 = off), else
    CURVATURE_POINTS."""
    v = spec.get("curvature_points")
    try:
        return CURVATURE_POINTS if v is None else max(int(v), 0)
    except (TypeError, ValueError):
        return CURVATURE_POINTS
#: route iA's collision cut (as the external route's, engines/bodyfit/bodyfit_mesh._layer_scale): converging normals
#: 0.4 of where the tops would meet, a facing wall 0.25 of the gap, never under MIN_SCALE of the stack
CONVERGE_SHARE = 0.4
GAP_SHARE = 0.25
MIN_SCALE = 0.05
#: LAD-cfd-25, route iA AT AN OPENING'S RIM: a rim node whose layer direction leans out through the opening carries the
#: layer top past the opening's plane, and the cap rebuilt on the top's rim bulges out of the part by as much: 131564's
#: inlet meets its wall tangentially, the whole 1.56 mm stack stood out and 3.8% of the fluid lay outside the part's
#: box (the board's CB-F3, a hard miss). Cutting the stack there instead (to 2% of its height) left the rim's layer
#: faces in the cap's plane and every 3D filler failed ("a segment and a facet intersect"). So route iA does not build
#: a cap that would stand out: when the fluid the bulge adds (its height x the opening's area) passes CAP_BULGE_SHARE of
#: the fluid's volume, iA steps aside in seconds with the reason, and route iB (snappyHexMesh's layers) runs. The share
#: is the CFD board's own limit on fluid outside the part (CB-F3, 0.5%): at 0.2% route iA stepped aside on 140625 for
#: a 1.37 mm outlet bulge the board passes, and route iB's mesh there had inverted cells.
CAP_BULGE_SHARE = 0.005
THREADS = [0]
#: the wall as meshed held to the plan: at most this many re-meshes, each its smallest size at most MAX_COARSEN times
WALL_REFITS = 3
MAX_COARSEN = 4.0
#: INT-tmp40: a staged wall remeshed by mmgs (surface_from_wrap) is put back on the staged triangles it was remeshed
#: from, every point within this many of the plan's largest wall cells (WRAP-3's projection: a point is left where a
#: move would fold, collapse or cross the wall, or onto a face that does not face its way)
PUT_BACK_RULE = "INT-tmp40"
PUT_BACK_REACH_CELLS = 1.0


#: INT-tmp49: A FACE IS AN OPENING'S ONLY WHEN IT LIES ON THAT OPENING'S RECORDED FACE - never larger than it (by
#: more than CAP_AREA_SLACK) and, where the record holds the face's rim box (fluid_solid's face_boxes), its own rim
#: inside that box (within CAP_BOX_REACH of the box's size). A centre that merely coincides is not enough: a cyclone's
#: flat lid round its outlet mouth, in the mouth's plane and on its axis, was named the outlet (24.6 times it).
RULE_ON_CAP = "INT-tmp49"
CAP_AREA_SLACK = 0.05
CAP_BOX_REACH = 0.05


def box_within(box, rec_box, tol: float) -> bool:
    """INT-tmp49: a face's rim box ([x0, y0, z0, x1, y1, z1]) inside a recorded one, within CAP_BOX_REACH of the
    recorded box's size (at least `tol`)."""
    b = np.asarray(box, float).reshape(-1)
    r = np.asarray(rec_box, float).reshape(-1)
    if b.size != 6 or r.size != 6:
        return True                                     # nothing to hold it to
    reach = max(float(tol), CAP_BOX_REACH * float(np.linalg.norm(r[3:] - r[:3])))
    return bool(np.all(b[:3] >= r[:3] - reach) and np.all(b[3:] <= r[3:] + reach))


def cap_of_face(c, area_mm2, caps: list[dict], tol: float, box_mm=None) -> str | None:
    """Which opening a CAD face of the fluid is (None: the wall): the cap whose recorded face centre (fluid_solid's
    face_centroids, metres) lies within `tol` (mm) of the face's centre `c` (mm). INT-tmp34: faces whose centres
    coincide (a ring and the disc it rims, two openings on one end) are told apart by area - of the caps within reach,
    the one whose recorded face area (face_areas, m2) is nearest the face's own (`area_mm2()`, read only then), by
    ratio; then the nearest centre, as before. INT-tmp49: a recorded face is the face's only when the face is no larger
    than it (CAP_AREA_SLACK) and, given `box_mm()` (the face's rim box, mm, read only then) and a recorded rim box
    (face_boxes, metres), its rim lies inside that box - a wall face whose centre merely coincides stays wall."""
    import math
    best = None
    a_s: float | None = None
    b_s: list | None = None
    for cp in caps:
        areas = cp.get("face_areas") or []
        boxes = cp.get("face_boxes") or []
        for j, fc in enumerate(cp.get("face_centroids") or []):
            d = float(np.linalg.norm(np.asarray(c, float) - MM * np.asarray(fc, float)))
            if d >= tol:
                continue
            miss = 0.0
            if j < len(areas) and float(areas[j] or 0.0) > 0.0:
                if a_s is None:
                    a_s = float(area_mm2())
                ra = MM * MM * float(areas[j])
                if a_s > (1.0 + CAP_AREA_SLACK) * ra:
                    continue                            # INT-tmp49: larger than the cap's face, so not it
                miss = abs(math.log(max(a_s, 1e-300) / ra))
            if box_mm is not None and j < len(boxes) and len(boxes[j] or []) == 6:
                if b_s is None:
                    b_s = list(box_mm() or [])
                if not box_within(b_s, MM * np.asarray(boxes[j], float), tol):
                    continue                            # INT-tmp49: its rim reaches off the cap's face
            if best is None or (miss, d) < best[0]:
                best = ((miss, d), str(cp["name"]))
    return None if best is None else best[1]


def face_rim_box(gmsh, s: int) -> list[float]:
    """INT-tmp49: the box of the points along every curve of gmsh surface `s` (fluid_solid.RIM_SAMPLES on each, the
    model's units) - as fluid_solid records a cap face's; [] when it cannot be read."""
    from meshpipeline.engines.bodyfit.fluid_solid import RIM_SAMPLES
    try:
        pts = []
        for _d, cv in gmsh.model.getBoundary([(2, s)], combined=False, oriented=False):
            lo, hi = gmsh.model.getParametrizationBounds(1, abs(cv))
            ts = np.linspace(float(lo[0]), float(hi[0]), RIM_SAMPLES)
            Q = np.asarray(gmsh.model.getValue(1, abs(cv), ts.tolist()), float).reshape(-1, 3)
            if len(Q) and float(np.ptp(Q, axis=0).max()) > 0.0:     # a degenerate curve (a pole) is no rim
                pts.append(Q)
        if not pts:
            return []
        P = np.vstack(pts)
        return [*P.min(axis=0).tolist(), *P.max(axis=0).tolist()]
    except Exception:  # noqa: BLE001 - no box: the centre and the area decide, as before
        return []


def wall_cells(spec: dict, triangles: int) -> int:
    """The cells a wall of `triangles` triangles makes on this plan: each carries its layers and about one
    tetrahedron, plus the volume's tetrahedra at the plan's typical size (internal_plan's estimate)."""
    from meshpipeline.engines.bodyfit import internal_plan as IP
    h = max(float(spec.get("wall_m") or 0.0), 1e-12)
    tets = int(spec.get("volume_cells") or 0) or int(IP.TETS_PER_H3 * float(spec.get("volume_m3") or 0.0) / h ** 3)
    return int(tets + (int(spec.get("layers") or 0) + 1) * int(triangles))


#: CFDREQ-61, THE WALL AS MESHED IS READ BY THE RESOLUTION GATE'S OWN RULER before the volume is filled: passage width
#: over the mean wall edge at every wall node (engines/passage, the reading beside the delivered mesh). The plan aims
#: internal_plan.CELLS_ACROSS across on the fluid solid's radius, but gmsh's edges come out longer than asked near narrow spots and the two
#: radii differ there: 12 of the 107 board parts read 8.0-11.6 at the 5th percentile (184523: 2.96-3.65 mm asked,
#: about 4.3 mm made against an 18.5 mm radius). Where the wall reads under GATE_FLOOR, the plan's size there is scaled
#: by reading / CELLS_ACROSS and the wall meshed again, GATE_PASSES times at most - never past the cell limit. The
#: floor is the plan's own (internal_plan.CELLS_ACROSS_MIN: its margin over the gate's 12).
GATE_FLOOR = _IP.CELLS_ACROSS_MIN
GATE_PASSES = 1
#: the plan's size file as planned, kept beside the gate pass's rewrite so the run can go back to it (internal_run)
SIZE_PLAN_FILE = "bodyfit_size_plan.txt"
#: CFDREQ-61: the halvings that fit the gate pass's added points under the cell limit (2^16 = 65,536 points told apart)
GATE_FIT_STEPS = 16
#: CFDREQ-61: the wall triangles the prediction reads (a fixed, evenly spaced sample: repeatable)
GATE_FIT_SAMPLE = 50_000
#: LAD-cfd-25, THE CORE'S QUALITY PASS (on by default since measured): gmsh's tetrahedron optimisers run on route iP's
#: fill after it is made ("" gmsh's own, "Netgen"); the filler surface - the layer top, the caps, the bare wall - is
#: the fill's boundary and stays fixed, only the fill's inside nodes move, so the stitch to the prisms holds. On the
#: board the worst faces of the parts that missed only the 65-degree advisory were all tet-tet faces in the core
#: (145914, 161520, 177211). The plan's "core_optimisers" overrides it. The optimised fill is kept only when its
#: worst face (fill_worst_angle) is better than the fill as made: on the board Netgen alone made some worse (161520
#: 64.1 -> 67.7 degrees) while it took others under the bar (145914 66.1 -> 56.9).
#: Measured on the 10 board parts that missed only the 65-degree advisory, same tree off and on: pass 5 -> 7
#: (145914 67.2 -> 52.8 degrees, 177211 65.3 -> 62.8), none worse; kept on 5, refused on 5; 0.5-14 s, 72 s on a 1.7 M
#: cell part.
CORE_OPTIMISERS: tuple[str, ...] = ("", "Netgen")


def fill_worst_angle(xyz: np.ndarray, tets: np.ndarray) -> float:
    """The worst non-orthogonality (degrees) over the faces two tetrahedra share: the angle between the line joining
    the two tets' centres and the face's normal. xyz: (n, 3) node positions, tets: (m, 4) node indices into xyz."""
    tets = np.asarray(tets, dtype=np.int64)
    if not len(tets):
        return 0.0
    cen = xyz[tets].mean(axis=1)
    fv = np.concatenate([tets[:, [1, 2, 3]], tets[:, [0, 2, 3]], tets[:, [0, 1, 3]], tets[:, [0, 1, 2]]])
    owner = np.tile(np.arange(len(tets)), 4)
    key = np.sort(fv, axis=1)
    order = np.lexsort(key.T[::-1])
    key, fv, owner = key[order], fv[order], owner[order]
    same = (key[1:] == key[:-1]).all(axis=1)
    i = np.nonzero(same)[0]
    if not len(i):
        return 0.0
    a, b, f = owner[i], owner[i + 1], fv[i]
    n = np.cross(xyz[f[:, 1]] - xyz[f[:, 0]], xyz[f[:, 2]] - xyz[f[:, 0]])
    d = cen[b] - cen[a]
    c = np.abs(np.einsum("ij,ij->i", n, d)) / (np.linalg.norm(n, axis=1) * np.linalg.norm(d, axis=1) + 1e-300)
    return float(np.degrees(np.arccos(np.clip(c, 0.0, 1.0))).max())


def _fill_now(gmsh) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The fill as gmsh holds it: node tags, node positions, tets as node tags."""
    tags, xyz, _pp = gmsh.model.mesh.getNodes()
    tets = np.zeros((0, 4), dtype=np.int64)
    for k_, conn in zip(*gmsh.model.mesh.getElements(3)[::2], strict=True):
        if int(k_) == 4:
            tets = conn.astype(np.int64).reshape(-1, 4)
    return tags.astype(np.int64), xyz.reshape(-1, 3), tets


def _worst_of(tags: np.ndarray, xyz: np.ndarray, tets: np.ndarray) -> float:
    pos = np.full(int(tags.max()) + 1 if len(tags) else 1, -1, dtype=np.int64)
    pos[tags] = np.arange(len(tags))
    return fill_worst_angle(xyz, pos[tets])


def gate_reading(X: np.ndarray, Tw: np.ndarray) -> np.ndarray:
    """CFDREQ-61: cells across at each node of a wall wound OUT of the fluid (X metres or mm, Tw its triangles) as the
    resolution gate reads it beside a mesh: the chord radius (radius_field.local_radius on the wall as wound; above
    passage.MAX_MEASURE_POINTS on its coarse copy) over the mean edge at the node, x 2. NaN where nothing was read."""
    from meshpipeline.engines import passage as PA
    from meshpipeline.engines.radius_field import local_radius
    used = np.unique(Tw)
    remap = -np.ones(len(X), dtype=np.int64)
    remap[used] = np.arange(len(used))
    P, T = np.asarray(X, float)[used], remap[np.asarray(Tw, np.int64)]
    diag = float(np.linalg.norm(np.ptp(P, axis=0)))
    if len(P) > PA.MAX_MEASURE_POINTS:
        import pyvista as pv
        from scipy.spatial import cKDTree
        surf = pv.PolyData(P, np.hstack([np.full((len(T), 1), 3), T]).ravel())
        cp, cf = PA.coarse_copy(surf, PA.MAX_MEASURE_POINTS)
        cf = PA.wind_like(cp, cf, P, T)
        r = local_radius(cp, cf, None, diag * 1e-5, diag / 2.0, oriented=True)[cKDTree(cp).query(P)[1]]
    else:
        r = local_radius(P, T, None, diag * 1e-5, diag / 2.0, oriented=True)
    across = 2.0 * np.asarray(r, float) / np.maximum(PA.mean_edge(P, PA.triangle_edges(T)), 1e-300)
    out = np.full(len(X), np.nan)
    out[used] = across
    return out


#: CFDREQ-61: an added size point never asks under this share of the law's size where it stands: 147264's wall under
#: added sizes down to a quarter of the law ("Impossible to mesh periodic surface 1") meshed in one run of three - a
#: gentler step keeps gmsh's wall the same run to run
GATE_ADDED_MIN_FACTOR = 0.5
#: CFDREQ-61: the 2D algorithms the gate pass's re-mesh tries in turn (gmsh's Frontal-Delaunay, Delaunay, MeshAdapt):
#: 147264's finer wall stopped in the first with "Impossible to mesh periodic surface 1" on every run
GATE_2D_ALGORITHMS = (6, 5, 1)


def _gate_generate(gmsh, rec: dict, key: str = "gate") -> None:
    """A mesh of the wall (the first, a refit, the gate pass's), each of GATE_2D_ALGORITHMS in a fixed order until one
    meshes it - always the first that does - (raises the last error when none does); the algorithm that did is recorded
    when it is not the first, with each one's error before it (`key`_2d_algorithm, `key`_2d_errors). 145189's planned
    wall stopped with "Impossible to mesh periodic surface 8" and the run handed the part to the next engine."""
    err: Exception | None = None
    errors: list[str] = []
    for alg in GATE_2D_ALGORITHMS:
        gmsh.option.setNumber("Mesh.Algorithm", alg)
        gmsh.model.mesh.clear()
        try:
            _generate(gmsh, 2)
        except Exception as exc:  # noqa: BLE001 - the next algorithm is tried
            err = exc
            errors.append(f"{alg}: {type(exc).__name__}: {exc}"[:160])
            if "periodic surface" in str(exc):
                # gmsh's periodic-surface stop is not the algorithm's: no other one meshed such a face on the board
                # (145189: all three, 588 s) - the error stands at once
                break
            continue
        if alg != GATE_2D_ALGORITHMS[0]:
            rec[f"{key}_2d_algorithm"] = alg
            rec[f"{key}_2d_errors"] = errors
        return
    gmsh.option.setNumber("Mesh.Algorithm", GATE_2D_ALGORITHMS[0])
    raise err if err is not None else RuntimeError("no 2D algorithm meshed the wall")


def wall_triangles_predicted(ntri: int, areas: np.ndarray, h_now: np.ndarray, h_new: np.ndarray) -> int:
    """CFDREQ-61: the wall's triangle count under new sizes, from its count as meshed: triangles go as area / size^2,
    so the count scales by sum(area / h_new^2) / sum(area / h_now^2) over the same (sampled) wall triangles."""
    a = np.asarray(areas, float)
    base = float(np.sum(a / np.maximum(np.asarray(h_now, float), 1e-12) ** 2)) or 1.0
    return int(ntri * float(np.sum(a / np.maximum(np.asarray(h_new, float), 1e-12) ** 2)) / base)


def _spread(v) -> list[float]:
    """(min, median, max) of a set of sizes, rounded, for the record; [] when there are none."""
    v = np.asarray(v, float)
    return [round(float(v.min()), 4), round(float(np.median(v)), 4), round(float(v.max()), 4)] if len(v) else []


def gate_scaled_sizes(size_pts: np.ndarray, sizes: np.ndarray, nodes: np.ndarray, across: np.ndarray,
                      aim: float, floor: float = GATE_FLOOR) -> tuple[np.ndarray, int]:
    """CFDREQ-61: the plan's sizes with every size point nearest a wall node reading under `floor` cells across scaled
    by (reading / aim) - the smallest such factor where several nodes share one point. (sizes, points scaled)."""
    from scipy.spatial import cKDTree
    a = np.asarray(across, float)
    low = np.isfinite(a) & (a < float(floor))
    out = np.asarray(sizes, float).copy()
    if not low.any() or not len(size_pts):
        return out, 0
    j = cKDTree(np.asarray(size_pts, float)).query(np.asarray(nodes, float)[low])[1]
    f = np.ones(len(out))
    np.minimum.at(f, j, np.clip(a[low] / float(aim), 0.25, 1.0))
    out *= f
    return out, int((f < 1.0).sum())


def gate_added_points(law, nodes: np.ndarray, across: np.ndarray, aim: float,
                      floor: float = GATE_FLOOR) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """CFDREQ-61: size points of their own at the wall nodes reading under `floor` cells across - where the plan has no
    size point near (a stretch of the fluid's wall its field did not sample: 184527, 168427 and 178394 read 8.0 across
    where the law had grown to 0.88 mm from points too far off for their scaling to reach). Each asks the size that
    puts `aim` cells across the passage the node reads (the law's size there x reading / aim, never under
    GATE_ADDED_MIN_FACTOR of
    it), held across that passage (its half-width, reading x size / 2), one per cell of that size.
    (points, sizes, holds), in the units of `nodes`."""
    a = np.asarray(across, float)
    low = np.isfinite(a) & (a < float(floor))
    if not low.any():
        z = np.zeros(0)
        return np.zeros((0, 3)), z, z
    X = np.asarray(nodes, float)[low]
    h = np.asarray(law.many(X), float)
    want = h * np.clip(a[low] / float(aim), GATE_ADDED_MIN_FACTOR, 1.0)
    hold = 0.5 * a[low] * h
    key = np.floor(X / np.maximum(want, 1e-12)[:, None]).astype(np.int64)
    _k, first = np.unique(key, axis=0, return_index=True)
    first = np.sort(first)
    return X[first], want[first], hold[first]


def clearances_set_aside(spec: dict, nodes: np.ndarray, across: np.ndarray, law) -> np.ndarray:
    """INT-tmp44: the gate's readings with the wall nodes in a clearance the plan did not refine (closed over, or kept
    at the wall cell and said) set aside (+inf): the gate pass does not chase what the plan decided against. A node
    is in one when the gap it reads (its cells across times the law's size there) is under the plan's clearance bound
    (`spec["clearances"]["under_mm"]`, millimetres, as `nodes` are). The readings as given when the plan has none."""
    a = np.asarray(across, float)
    cl = spec.get("clearances") or {}
    if not cl or cl.get("refined") or not float(cl.get("under_mm") or 0.0) or not len(a):
        return a
    width = a * np.asarray(law.many(np.asarray(nodes, float)), float)
    return np.where(np.isfinite(a) & (width < float(cl["under_mm"])), np.inf, a)


def gate_may_lower_floor(spec: dict) -> bool:
    """CFDREQ-61: whether the gate pass may bring the plan's smallest cell down - not a smallest cell the user typed,
    not the floor a wall-function stack sets (CFDREQ-18: its first layer must fit under the wall cell)."""
    return not spec.get("min_typed") and str(spec.get("layer_treatment") or "") != "functions"


def wall_allowed(spec: dict) -> int:
    """CFDREQ-61: the cells the wall as meshed may take the mesh to before it is meshed again coarser - the cell LIMIT
    (between the budget and the limit the plan keeps 12 across the narrowest passages, and so does the wall: 123852's
    wall refit to its budget doubled the narrowest passages' cells); a plan without one, its estimate or budget."""
    lim = int(spec.get("cell_limit") or 0)
    return lim if lim > 0 else max(int(spec.get("estimated_cells") or 0), int(spec.get("budget") or 0))


def size_law(ws: Path, spec: dict, lo: list[float] | None = None):
    """CFDREQ-61's growth law (internal_plan.SizeLaw) on the plan's size file, in millimetres, as gmsh's size callback:
    the smaller of gmsh's own size (curvature) and the law, never under lo[0] (the wall refit's floor)."""
    from meshpipeline.engines.bodyfit import internal_plan as IP
    P, H = IP.read_sizes(ws / spec["size_file"])
    law = IP.SizeLaw(P * MM, H * MM, float(spec["max_m"]) * MM, float(spec.get("size_growth") or IP.SIZE_GROWTH),
                     hold=IP.read_hold(ws / spec["size_file"]) * MM)
    floor = lo if lo is not None else [0.0]

    def cb(_dim, _tag, x, y, z, lc):
        return max(min(float(lc), law(x, y, z)), floor[0])
    # VER-mark7: the faces picked on the model keep their asked sizes whenever the wall is sized again
    from meshpipeline.engines.bodyfit import mark_sizing as MKS
    return MKS.over(cb)


def _threads() -> int:
    if THREADS[0] > 0:
        return THREADS[0]
    return max(1, len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else (os.cpu_count() or 4))


def _start(gmsh, *, volume: bool = False) -> None:
    """As the external engine runs (bodyfit_mesh._start, _mesh_wall): every pass from the fixed seed (_generate), the
    wall's curves and surfaces on one thread, and the volume stages on one too: every internal fill is sized by the
    plan's growth law as a Python callback (size_law), and gmsh's threads only queue on Python's lock for it - two to
    six times slower on 2 to 4 threads at every size measured (determinism.fill_threads, python_sizes). MESH_GMSH_THREADS
    still names a count. The wall's stage keeps to GMSH_THREADS (one): with gmsh's loops on
    every core, 147264's gate re-mesh raised "Impossible to mesh periodic surface 1" in one run and meshed in the next,
    the wall before it the same to the node."""
    from meshpipeline.engines import determinism as det
    n = det.fill_threads(python_sizes=True) if volume else int(det.GMSH_THREADS)
    gmsh.initialize(interruptible=False)
    gmsh.option.setNumber("General.Terminal", 1)
    gmsh.option.setNumber("General.Verbosity", 2)
    gmsh.option.setNumber("General.NumThreads", n)
    gmsh.option.setNumber("Mesh.MaxNumThreads1D", 1)
    gmsh.option.setNumber("Mesh.MaxNumThreads2D", 1)
    if volume:
        gmsh.option.setNumber("Mesh.MaxNumThreads3D", n)
    gmsh.option.setNumber("Mesh.RandomSeed", int(det.GMSH_RANDOM_SEED))


def _generate(gmsh, dim: int) -> None:
    """A mesh pass from the fixed seed, the first and every re-mesh alike (_start)."""
    from meshpipeline.engines import determinism as det
    gmsh.option.setNumber("Mesh.RandomSeed", int(det.GMSH_RANDOM_SEED))
    gmsh.model.mesh.generate(dim)


def fluid_side(vols: list[int], shared: dict[int, list[int]], cap_faces: set[int], seed_vol: int | None) -> set[int]:
    """INS-50 in the mesher: of a fluid solid in several volumes, the ones on the fluid's side of its openings - the
    volumes reached from the seed's volume across faces that are not an opening's cap (`shared`: face -> the volumes
    on its two sides). A cap face with a volume on both sides has a volume BEYOND the opening (161951 and 171119: the
    inlet's cap became an inner face and the opening vanished: "no CAD face found for the opening inlet"). Without a
    seed volume, the volumes left as they are."""
    if seed_vol is None or seed_vol not in vols:
        return set(vols)
    keep, todo = {seed_vol}, [seed_vol]
    while todo:
        v = todo.pop()
        for f, vs in shared.items():
            if f in cap_faces or v not in vs:
                continue
            for w in vs:
                if w not in keep:
                    keep.add(w)
                    todo.append(w)
    return keep


#: the fluid solid with its closed faces split, as gmsh meshes it (split_closed_faces)
SPLIT_BREP = "bodyfit_fluid_split.brep"


def solid_valid(shape) -> bool:
    """OpenCASCADE's own check of a shape (BRepCheck_Analyzer); True when the check cannot run."""
    try:
        from OCP.BRepCheck import BRepCheck_Analyzer
        return bool(BRepCheck_Analyzer(shape).IsValid())
    except Exception:  # noqa: BLE001 - no check is no verdict
        return True


def split_closed_faces(src: Path, dst: Path, rec: dict) -> Path:
    """LAD-cfd-25: THE FLUID'S CLOSED FACES SPLIT before gmsh meshes them. A face that closes on itself (a whole
    cylinder or cone on its seam, a sphere) is what gmsh meshes as a periodic surface, and under the planned sizes it
    can stop the wall: 145189's planned wall ("Impossible to mesh periodic surface 8", every 2D algorithm, every run),
    147264's finer gate wall. ShapeUpgrade_ShapeDivideClosed cuts each into open faces on the same surface, so no
    patch changes: a split face is the same wall (the openings' caps are flat faces, never closed). `dst` when anything
    was split (rec closed_faces_split: faces before, after), else `src` itself - a part with no closed face meshes as
    before, byte for byte - and `src` too when the split would break a valid solid (rec closed_faces_split_refused)."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepTools import BRepTools
    from OCP.ShapeExtend import ShapeExtend_Status
    from OCP.ShapeUpgrade import ShapeUpgrade_ShapeDivideClosed
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS_Shape

    def nfaces(shape) -> int:
        n, ex = 0, TopExp_Explorer(shape, TopAbs_FACE)
        while ex.More():
            n += 1
            ex.Next()
        return n
    try:
        shape = TopoDS_Shape()
        if not BRepTools.Read_s(shape, str(src), BRep_Builder()):
            return src
        sd = ShapeUpgrade_ShapeDivideClosed(shape)
        sd.SetNbSplitPoints(1)
        if not sd.Perform() or not sd.Status(ShapeExtend_Status.ShapeExtend_DONE):
            return src
        out = sd.Result()
        before, after = nfaces(shape), nfaces(out)
        if after <= before:
            return src
        if solid_valid(shape) and not solid_valid(out):
            # a split that breaks a valid solid is not kept: 12_y_manifold's split left edges gmsh could not close
            # ("The 1D mesh seems not to be forming a closed loop"), and the wall it meshed crossed itself where the
            # branch joins, so every 3D algorithm stopped; the solid as built meshes in 2 s
            rec["closed_faces_split_refused"] = [before, after]
            return src
        BRepTools.Write_s(out, str(dst))
        rec["closed_faces_split"] = [before, after]
        return dst
    except Exception as exc:  # noqa: BLE001 - the solid as built, unsplit
        rec["closed_faces_split_error"] = f"{type(exc).__name__}: {exc}"[:160]
        return src


def _fluid(ws: Path) -> dict:
    return json.loads((ws / "bodyfit_fluid.json").read_text())


#: INS-54 + LAD-cfd-25 ON A WRAPPED FLUID WALL: the inside wrap's wall (fluid_boundary.stl, one named solid per
#: patch) remeshed by mmgs to the plan's own sizes (its growth law at each point), its patches kept, gated (WRAP-5)
WRAPPED_REMESH_SHARE = 0.5


#: INT-tmp17: a closed piece of a triangle wall under this share of the main piece's volume, with no opening on it,
#: is dropped (cad/fluid_passages.POCKET_SHARE: not a passage anyone meant to mesh)
RULE_SMALL_PIECES = "INT-tmp17"


def drop_small_pieces(V: np.ndarray, F: np.ndarray, L: np.ndarray) -> tuple | None:
    """INT-tmp17: the wall (V, F, patch labels L: 0 the wall) without its small closed pieces - each wound like the
    main piece (another bit of fluid, not a solid island in it), under POCKET_SHARE of its volume, and with no face of
    an opening. (V, F, L, {"pieces", "share_pct", "words"}) or None when there is none to drop."""
    from meshpipeline.cad.alpha_wrap.mesh_ops import pieces, volumes
    from meshpipeline.cad.fluid_passages import POCKET_SHARE
    F = np.asarray(F, np.int64)
    L = np.asarray(L, np.int64)
    lab = pieces(F, len(V))
    vol = np.asarray(volumes(V, F, lab), float)
    if len(vol) < 2:
        return None
    main = int(np.argmax(np.abs(vol)))
    drop = [k for k in range(len(vol)) if k != main and vol[k] * vol[main] > 0
            and abs(vol[k]) < POCKET_SHARE * abs(vol[main]) and not (L[lab == k] > 0).any()]
    if not drop:
        return None
    keep = ~np.isin(lab, drop)
    F2 = F[keep]
    used = np.unique(F2)
    remap = -np.ones(len(V), np.int64)
    remap[used] = np.arange(len(used))
    share = 100.0 * float(sum(abs(vol[k]) for k in drop)) / abs(float(vol[main]))
    n = len(drop)
    words = (f"{n} small closed piece{'s' if n != 1 else ''} of the fluid's wall with no opening on "
             f"{'them' if n != 1 else 'it'} ({share:.2g}% of the fluid's size) {'were' if n != 1 else 'was'} left "
             "out of the mesh; the rest of the fluid was meshed in full")
    return (np.asarray(V)[used], remap[F2], L[keep],
            {"rule": RULE_SMALL_PIECES, "pieces": n, "share_pct": round(share, 6), "words": words})


def _graft_spots(rec: dict, W, WF, WL, W2, WF2, ck: dict, V, F, L, *, tol: float):
    """WALL-tmp19 on a wrapped fluid wall: the gated wall (W2, WF2; checks `ck`) with the staged wall's triangles (V, F,
    patches L) stitched in round each spot it crosses itself or shares an edge three ways; patches carried. Returns
    (W2, WF2, ck, (points, triangles, patches) the result's patches are read from), unchanged when it is not clean."""
    from scipy.spatial import cKDTree

    from meshpipeline.cad.alpha_wrap import gate as G
    from meshpipeline.cad.alpha_wrap import graft as GR
    from meshpipeline.cad.alpha_wrap.mesh_ops import float32_round
    _d, j = cKDTree(W[WF].mean(axis=1)).query(W2[WF2].mean(axis=1))
    Wg, WFg, gr = GR.graft(W2, WF2, V, F, labels=np.asarray(WL)[j], plabels=L, seconds=300.0)
    Lg = gr.pop("labels", None)
    if gr.get("passes") and gr.get("places") and Lg is not None:
        Wh, WFh, _g = G.gate(Wg, WFg, tol=tol, target=None, seconds=300.0)
        Wh = float32_round(Wh)
        ckh = G.checks(Wh, WFh)
        gr["passes"] = bool(ckh["passes"])
        if gr["passes"]:
            gr["words"] = GR.words(gr, edges=False)
            rec["graft"] = gr
            rec["gate"]["checks"] = ckh
            return Wh, WFh, ckh, (Wg, WFg, Lg)
    rec["graft"] = {k: gr.get(k) for k in ("rule", "crossing_before", "places", "passes", "tries", "seconds")}
    return W2, WF2, ck, (W, WF, WL)


def put_back(W: np.ndarray, WF: np.ndarray, V: np.ndarray, F: np.ndarray, reach: float) -> tuple[np.ndarray, dict]:
    """INT-tmp40: the remeshed wall (W, WF) put back on the staged triangles (V, F) it was remeshed from (mm). mmgs
    lays its new points on a smooth surface through the staged points, not on the staged triangles: where two big
    flat facets meet at under the ridge angle (a drafted face) it bends both between their corners. A staged part of
    drafted flat faces remeshed at 0.05 mm cells: 17% of the wall more than a quarter cell off the CAD, 24 um at p95,
    in the middle of flat faces; put back, 0.01% (WRAP-3's projection, its put-backs keep the wall unfolded and
    uncrossed)."""
    from meshpipeline.cad.alpha_wrap.project import project_back
    V = np.asarray(V, float)
    F = np.asarray(F, np.int64)
    # PUT-1: undone round flat overlaps too - the wall gate refuses them as crossings and cannot part them (b001_017,
    # a fan: the put-back's own test read 0 crossings, the gate's 5,389; the run ended at the wall)
    W2, prec = project_back(W, WF, V[F], np.ones(len(F), bool), float(reach), reach_offsets=1.0, overlaps=True)
    prec["rule"] = PUT_BACK_RULE
    return W2, prec


#: PUT-2: the user's words when the wall is meshed as the remesher laid it, not put back on the CAD
NOT_PUT_BACK_WORDS = ("the wall's triangles could not all be laid back exactly on your CAD without crossing each other, "
                      "so the wall was meshed as the remesher drew it: within about {off:.3g} mm of your CAD surface")


def _not_put_back(W, WF, WL, law, hmin: float, hmax: float, rr: dict, rec: dict):
    """PUT-2: (points, triangles, labels, checks) of the remeshed wall gated as the remesher laid it, or None when that
    does not come clean either. Recorded (rec["put_back_skipped"], with the words told on the delivered mesh)."""
    from scipy.spatial import cKDTree

    from meshpipeline.cad.alpha_wrap import gate as G
    from meshpipeline.cad.alpha_wrap.mesh_ops import float32_round
    t0 = time.monotonic()
    tol = 0.5 * float((rr.get("hausdorff_mm") or [hmax / 20.0])[0])
    W3, WF3, _g = G.gate(W, WF, tol=tol, target=np.clip(law.many(W), hmin, hmax))
    W3 = float32_round(W3)
    ck3 = G.checks(W3, WF3)
    ok = bool(ck3["passes"] or G.handed_on(ck3))
    off = float((rr.get("hausdorff_mm") or [hmax / 20.0])[0])
    rec["put_back_skipped"] = {"rule": "PUT-2", "passes": ok, "crossing_triangles": ck3.get("crossing_triangles"),
                               "seconds": round(time.monotonic() - t0, 1),
                               **({"words": NOT_PUT_BACK_WORDS.format(off=off)} if ok else {})}
    if not ok:
        return None
    rec["gate"]["checks"] = ck3
    if len(WF3) == len(WF) and np.array_equal(WF3, WF):
        L3 = np.asarray(WL, np.int64)
    else:
        _d, j = cKDTree(np.asarray(W)[WF].mean(axis=1)).query(W3[WF3].mean(axis=1))
        L3 = np.asarray(WL, np.int64)[j]
    return W3, WF3, L3, ck3


def surface_from_wrap(ws: Path, spec: dict, rec: dict) -> int:
    """The named surface (SURFACE_MSH, mm) of a fluid wall the inside wrap built (no CAD fluid solid): the staged
    patches read back, remeshed to the plan's size law with each patch its own reference (cad/alpha_wrap/remesh), the
    wall gate's sliver pass, then one discrete surface per patch. The wall is held to the cell limit as surface()
    holds the CAD wall: past it the sizes grow by the overshoot's square root, at most WALL_REFITS times."""
    import gmsh

    from meshpipeline.cad.alpha_wrap import gate as G
    from meshpipeline.cad.alpha_wrap import remesh as RM
    from meshpipeline.cad.alpha_wrap.mesh_ops import float32_round, weld
    from meshpipeline.cad.stl_io import read_stl_solids
    from meshpipeline.engines.bodyfit import internal_plan as IP
    solids = read_stl_solids(ws / "fluid_boundary.stl")
    wall = str(spec["wall_name"])
    names = [wall, *[str(p["name"]) for p in spec.get("ports") or []]]
    Ts, Ls = [], []
    for k, n in enumerate(names):
        T = np.asarray(solids.get(n) or [], float).reshape(-1, 3, 3) * MM
        Ts.append(T)
        Ls.append(np.full(len(T), k, np.int64))
    T = np.concatenate(Ts)
    L0 = np.concatenate(Ls)
    missing = [n for k, n in enumerate(names) if k and not (L0 == k).any()]
    rec["surfaces"] = {n: int((L0 == k).sum()) for k, n in enumerate(names)}
    rec["volumes"] = 1
    tri = spec.get("triangle_wall") if isinstance(spec.get("triangle_wall"), dict) else None
    rec["wall_from"] = "staged triangle file (INT-tmp1)" if tri and not spec.get("inside_wrap") else "inside wrap (INS-54)"
    # INT-tmp1: a drawn surface keeps its edges over PLAN-cfd-10's 30 degrees (LAD-cfd-tmp15); a wrap keeps the
    # remesher's own angle (its faceting is not the part's)
    ridge = float(tri["ridge_deg"]) if tri and not spec.get("inside_wrap") and tri.get("ridge_deg") else None
    if missing or not len(T):
        rec["why"] = "no wrapped face for the opening " + ", ".join(missing) if missing else "no wrapped wall"
        return FAILED
    diag = float(np.linalg.norm(np.ptp(T.reshape(-1, 3), axis=0)))
    V, F = weld(T, tol=1e-9 * diag)
    # each welded face keeps its patch (matched to its triangle by its centre: weld drops only collapsed ones)
    from scipy.spatial import cKDTree
    _d, j = cKDTree(T.mean(axis=1)).query(V[F].mean(axis=1))
    L = L0[j]
    hmin, hmax = float(spec["min_m"]) * MM, float(spec["max_m"]) * MM
    Ps, Hs = IP.read_sizes(ws / spec["size_file"])
    law = IP.SizeLaw(Ps * MM, Hs * MM, hmax, hold=IP.read_hold(ws / spec["size_file"]) * MM)
    sv = np.clip(law.many(V), hmin, hmax)
    allowed = wall_allowed(spec)
    t0 = time.monotonic()
    W = WF = WL = None
    for k in range(WALL_REFITS + 1):
        # INT-tmp48: mmgs runs while it progresses (watched), no clock
        W, WF, rr = RM.remesh(V, F, ws / "_isurface_remesh", hmax=hmax, hmin=hmin, thin_floor=0.0,
                              patch=L, sizes=sv, ridge_deg=ridge)
        WL = rr.pop("patch_labels")
        est = wall_cells(spec, int(len(WF)))
        rec["wall_estimate"] = est
        if not allowed or est <= allowed or k == WALL_REFITS:
            break
        grow = min(MAX_COARSEN, max(1.25, (est / allowed) ** 0.5))
        sv = np.clip(sv * grow, hmin, hmax)
        rec["wall_refits"] = k + 1
    rec["remesh_s"] = round(time.monotonic() - t0, 1)
    assert W is not None and WF is not None and WL is not None
    WL = np.asarray(WL, np.int64)
    W_remeshed = np.asarray(W, float).copy()      # PUT-2: the wall as the remesher laid it, kept for the last try
    W, rec["put_back"] = put_back(W, WF, V, F, PUT_BACK_REACH_CELLS * hmax)
    target = np.clip(law.many(W), hmin, hmax)
    W2, WF2, grec = G.gate(W, WF, tol=0.5 * float((rr.get("hausdorff_mm") or [hmax / 20.0])[0]), target=target)
    W2 = float32_round(W2)
    ck = G.checks(W2, WF2)
    rec["gate"] = {"checks": ck, "seconds": grec.get("seconds")}
    ref = (W, WF, WL)
    if (not ck["passes"] and not ck["open_edges"] and not ck.get("inward_pieces") and not ck.get("nested_pieces")
            and (int(ck.get("crossing_triangles") or 0) or int(ck.get("shared_edges") or 0))):
        # WALL-tmp19: the spots the gate could not clean take the staged wall's own triangles there (cut out round
        # each, stitched in), every other triangle as re-meshed - never the whole wall refused for a few spots
        W2, WF2, ck, ref = _graft_spots(rec, W, WF, WL, W2, WF2, ck, V, F, L, tol=0.5 * float(
            (rr.get("hausdorff_mm") or [hmax / 20.0])[0]))
    if len(WF2) == len(ref[1]) and np.array_equal(WF2, ref[1]):
        L2 = ref[2]
    else:
        _d, j = cKDTree(ref[0][ref[1]].mean(axis=1)).query(W2[WF2].mean(axis=1))
        L2 = np.asarray(ref[2])[j]
    if not ck["passes"] and ck["pieces"] > 1:
        # INT-tmp17: small closed pieces with no opening on them (a speck the remesh cut off, a pocket) are dropped
        # and told; the gate holds the rest as before
        got = drop_small_pieces(W2, WF2, L2)
        if got is not None:
            W3, WF3, L3, dropped = got
            ck3 = G.checks(W3, WF3)
            if ck3["passes"]:
                W2, WF2, L2, ck = W3, WF3, L3, ck3
                rec["gate"]["checks"] = ck
                rec["pieces_dropped"] = dropped
    if not ck["passes"] and not G.handed_on(ck):
        # PUT-2, ONE BAD SPOT NEVER ENDS THE RUN: the put-back wall would not come clean, nor its spots grafted - the
        # wall as the remesher laid it (on a smooth surface through the staged points, never more than its own
        # Hausdorff bound off them) is gated instead, and the user told the wall was not put back on the CAD
        got = _not_put_back(W_remeshed, WF, WL, law, hmin, hmax, rr, rec)
        if got is not None:
            W2, WF2, L2, ck = got
    if G.handed_on(ck):
        # WALL-join1: only flat folds or needles left (WALL-tmp37) - the rim clean below and the fill's fold mend take
        # them where they are; placed in the record
        from meshpipeline.cad.alpha_wrap.stage import _folds_handed_on
        rec["folds_handed_on"] = _folds_handed_on(ck)
    elif not ck["passes"]:
        rec["why"] = "the wrapped wall could not be made clean at the plan's sizes"
        return FAILED
    if ck["slivers"]:
        # INT-tmp5: the slivers the gate leaves at the openings' rims, taken out with every rim kept exactly
        from meshpipeline.engines.bodyfit import rim_clean as RC
        W3, WF3, L3, crec = RC.clean(W2, WF2, L2, np.clip(law.many(W2), hmin, hmax), qbad=G.QBAD)
        ck3 = G.checks(W3, WF3) if crec["moves"]["collapse"] or crec["moves"]["flip"] else ck
        crec["kept"] = bool(ck3 is not ck and ck3["passes"] and ck3["slivers"] < ck["slivers"]
                            and ck3["q_min"] >= ck["q_min"])
        if crec["kept"]:
            W2, WF2, L2, ck = float32_round(W3), WF3, L3, ck3
            rec["gate"]["checks"] = ck
        rec["rim_clean"] = crec
    rec["surfaces"] = {n: int((L2 == k).sum()) for k, n in enumerate(names)}
    lost = [n for k, n in enumerate(names) if k and not (L2 == k).any()]
    if lost:
        rec["why"] = "the remeshed wall lost the opening " + ", ".join(lost)
        return FAILED
    _start(gmsh)
    try:
        gmsh.model.add("fluid")
        tags = {k: gmsh.model.addDiscreteEntity(2) for k in range(len(names)) if (L2 == k).any()}
        first = next(iter(tags.values()))
        gmsh.model.mesh.addNodes(2, first, list(range(1, len(W2) + 1)), W2.ravel().tolist())
        etag = 1
        for k, tag in tags.items():
            f = WF2[L2 == k]
            gmsh.model.mesh.addElementsByType(tag, 2, list(range(etag, etag + len(f))), (f + 1).ravel().tolist())
            etag += len(f)
            gmsh.model.addPhysicalGroup(2, [tag], name=names[k])
        rec["triangles"] = int(len(WF2))
        gmsh.option.setNumber("Mesh.SaveAll", 0)
        gmsh.option.setNumber("Mesh.Binary", 1)
        gmsh.write(str(ws / SURFACE_MSH))
        return 0
    finally:
        gmsh.finalize()


def surface(ws: Path, spec: dict, rec: dict) -> int:
    import gmsh

    if spec.get("inside_wrap") or spec.get("triangle_wall"):
        # INS-54's wrapped wall, or INT-tmp1's staged wall of a triangle file: both are triangles, no CAD faces
        return surface_from_wrap(ws, spec, rec)

    from meshpipeline.engines.bodyfit import internal_plan as IP
    fl = _fluid(ws)
    _start(gmsh)
    try:
        gmsh.model.add("fluid")
        gmsh.option.setNumber("Geometry.OCCScaling", MM)
        gmsh.model.occ.importShapes(str(split_closed_faces(ws / "bodyfit_fluid.brep", ws / SPLIT_BREP, rec)))
        gmsh.option.setNumber("Geometry.OCCScaling", 1.0)
        gmsh.model.occ.synchronize()
        vols = gmsh.model.getEntities(3)
        if len(vols) > 1:
            gmsh.model.occ.fragment(vols[:1], vols[1:])
            gmsh.model.occ.synchronize()
            vols = gmsh.model.getEntities(3)
        rec["volumes"] = len(vols)
        bb = np.array(gmsh.model.getBoundingBox(-1, -1)).reshape(2, 3)
        diag = float(np.linalg.norm(bb[1] - bb[0]))
        caps = [c for c in fl.get("caps") or [] if c.get("role") in ("inlet", "outlet")]
        if len(vols) > 1:
            # INS-50: only the volumes on the fluid's side of its openings (fluid_side)
            shared: dict[int, list[int]] = {}
            cap_faces: set[int] = set()
            for _, f in gmsh.model.getEntities(2):
                up, _down = gmsh.model.getAdjacencies(2, f)
                if len(up) > 1:
                    shared[f] = [int(u) for u in up]
                    c = np.array(gmsh.model.occ.getCenterOfMass(2, f))
                    # INT-tmp49: on the cap's own face, as the naming below
                    if cap_of_face(c, lambda f=f: float(gmsh.model.occ.getMass(2, f)), caps, 1e-4 * diag + 1e-6,
                                   box_mm=lambda f=f: face_rim_box(gmsh, f)) is not None:
                        cap_faces.add(f)
            seed = spec.get("interior_point")
            seed_vol = None
            if seed is not None and cap_faces:
                xyz = (MM * np.asarray(seed, float)).tolist()
                seed_vol = next((v for _, v in vols if gmsh.model.isInside(3, v, xyz)), None)
            keep = fluid_side([v for _, v in vols], shared, cap_faces, seed_vol)
            drop = [(3, v) for _, v in vols if v not in keep]
            if drop:
                gmsh.model.occ.remove(drop, recursive=True)
                gmsh.model.occ.synchronize()
                vols = gmsh.model.getEntities(3)
                rec["volumes_beyond_openings_dropped"] = len(drop)
                rec["volumes"] = len(vols)
        role: dict[int, str] = {}
        for _, s in gmsh.model.getEntities(2):
            up, _down = gmsh.model.getAdjacencies(2, s)
            if len(up) > 1:
                role[s] = ""                       # between two fluid volumes: not a boundary
                continue
            c = np.array(gmsh.model.occ.getCenterOfMass(2, s))
            best = cap_of_face(c, lambda s=s: float(gmsh.model.occ.getMass(2, s)), caps, 1e-4 * diag + 1e-6,
                               box_mm=lambda s=s: face_rim_box(gmsh, s))
            role[s] = best if best else spec["wall_name"]
        names = [spec["wall_name"], *[c["name"] for c in caps]]
        missing = [n for n in names[1:] if n not in role.values()]
        rec["surfaces"] = {n: sum(1 for v in role.values() if v == n) for n in names}
        if missing:
            rec["why"] = "no CAD face found for the opening " + ", ".join(missing)
            return FAILED
        # CFDREQ-61: the wall sized point by point by the plan's growth law (internal_plan.SizeLaw): each wall point's
        # own size where it is, grown at the law's rate away from it - a CAD face spanning a narrow passage and a wide
        # chamber is fine only where it is narrow (one size per face filled 123852's chamber at its passages' size)
        hmin, hmax = float(spec["min_m"]) * MM, float(spec["max_m"]) * MM
        floor = [hmin]
        gmsh.option.setNumber("Mesh.MeshSizeMax", hmax)
        gmsh.option.setNumber("Mesh.MeshSizeMin", hmin)
        gmsh.option.setNumber("Mesh.Algorithm", 6)
        gmsh.model.mesh.setSizeCallback(size_law(ws, spec, floor))
        # PLAN-cfd-10: finer at the passage's sharp wall edges - a quarter of the size law's cell there, growing back at
        # the law's rate (wall-to-wall curves only: an opening's rim is not an edge of the wall)
        from meshpipeline.engines.bodyfit import edge_sizing as ES
        e_P, e_H = IP.read_sizes(ws / spec["size_file"])
        e_law = IP.SizeLaw(np.asarray(e_P, float) * MM, np.asarray(e_H, float) * MM, hmax,
                           hold=IP.read_hold(ws / spec["size_file"]) * MM)

        def e_local(c: int) -> float:
            lo_, hi_ = gmsh.model.getParametrizationBounds(1, c)
            return float(e_law(*gmsh.model.getValue(1, c, [0.5 * (float(lo_[0]) + float(hi_[0]))])))
        edge_rows = ES.switched(ES.sharp_curves(gmsh, {s for s, r in role.items() if r == spec["wall_name"]}), spec)
        e_ids, rec["edges"] = ES.edge_fields(gmsh, edge_rows, h=hmax, floor=hmin, local=e_local,
                                             rate=max(float(spec.get("size_growth") or IP.SIZE_GROWTH) - 1.0, 0.05))
        ES.set_background(gmsh, e_ids)
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", curvature_points(spec))
        gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
        _gate_generate(gmsh, rec, "wall")
        marked: list[dict] = []
        from meshpipeline.engines.bodyfit import mark_sizing as MKS
        if spec.get(MKS.PLAN_KEY):
            # VER-mark7: the picked faces found on this wall, and the wall meshed again with their sizes (on top of the
            # growth law, which stays the size everywhere else)
            walls = {s for s, r in role.items() if r == spec["wall_name"]}
            marked = MKS.apply(gmsh, spec, MKS.triangles_of(gmsh, walls), float(spec.get("wall_m") or 0.0) * MM, rec,
                               surfaces=walls, inner=size_law(ws, spec, floor))
            if marked:
                print("[surface] the marked faces sized as asked: meshing the wall again", flush=True)
                gmsh.model.mesh.clear()
                _gate_generate(gmsh, rec, "wall")

        def count() -> int:
            return int(sum(sum(len(x) for x in gmsh.model.mesh.getElements(2, s)[1]) for s, r in role.items() if r))
        ntri = count()
        # CFDREQ-61: THE WALL AS MESHED IS HELD TO THE PLAN (as the external wall is: bodyfit_mesh._mesh_wall). Its real
        # triangles carry the layers and a tetrahedron each; past the cell limit (wall_allowed) the smallest
        # size the curves may ask is made coarser by the overshoot's square root (2 to MAX_COARSEN times, never past
        # the plan's typical wall cell) and the wall meshed again, at most WALL_REFITS times
        allowed = wall_allowed(spec)
        h_typ = float(spec.get("wall_m") or 0.0) * MM
        lo = hmin
        for k in range(WALL_REFITS + 1):
            est = wall_cells(spec, ntri)
            rec["wall_estimate"] = est
            if not allowed or est <= allowed or k == WALL_REFITS or lo >= h_typ * 0.999:
                break
            lo = min(h_typ, lo * min(MAX_COARSEN, max(2.0, (est / allowed) ** 0.5)))
            floor[0] = lo
            gmsh.option.setNumber("Mesh.MeshSizeMin", lo)
            _gate_generate(gmsh, rec, "wall")
            ntri = count()
            rec["wall_refits"] = k + 1
            rec["wall_min_mm"] = lo
        rec["edges"].update(ES.edge_cells_on(gmsh, edge_rows))
        if not rec.get("wall_refits") and int(spec.get("gate_passes", GATE_PASSES)) > 0:
            ntri = _gate_pass(gmsh, ws, spec, rec, role, caps, floor, count, allowed)
        # the wall's triangle sizes as meshed (mm): the record of what the law gave
        _t, xyz, _p = gmsh.model.mesh.getNodes(2, -1, includeBoundary=True)
        if len(xyz):
            Ps, Hs = IP.read_sizes(ws / spec["size_file"])
            law = IP.SizeLaw(Ps * MM, Hs * MM, hmax, hold=IP.read_hold(ws / spec["size_file"]) * MM)
            hs = law.many(xyz.reshape(-1, 3))
            rec["face_size_mm"] = [float(hs.min()), float(np.median(hs)), float(hs.max())]
        if marked:
            rec["marks"] = MKS.built(marked, MKS.triangles_of(gmsh, {s for m in marked for s in m.get("surfaces") or ()}),
                                     MKS.nodes(gmsh))
        for n in names:
            tags = [s for s, r in role.items() if r == n]
            gmsh.model.addPhysicalGroup(2, tags, name=n)
        rec["triangles"] = int(ntri)
        gmsh.option.setNumber("Mesh.SaveAll", 0)
        gmsh.option.setNumber("Mesh.Binary", 1)
        gmsh.write(str(ws / SURFACE_MSH))
        return 0
    finally:
        gmsh.finalize()


def _gate_pass(gmsh, ws: Path, spec: dict, rec: dict, role: dict, caps: list, floor: list, count, allowed: int) -> int:
    """CFDREQ-61 (GATE_FLOOR): the meshed wall read by the gate's ruler; under the floor, the plan's sizes scaled there
    and the wall meshed again (the size file rewritten, so the fill follows), unless that passes the cell limit."""
    from meshpipeline.engines.bodyfit import internal_plan as IP
    t0 = time.monotonic()
    def read() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """The wall as meshed by the gate's ruler: (node coordinates by tag, wall nodes, cells across by tag)."""
        ntag, xyz, _p = gmsh.model.mesh.getNodes()
        X = np.zeros((int(ntag.max()) + 1, 3))
        X[ntag.astype(np.int64)] = xyz.reshape(-1, 3)
        tris, grp = [], []
        names = [spec["wall_name"], *[c["name"] for c in caps]]
        for s, r in role.items():
            if not r:
                continue
            for et, _e, nodes in zip(*gmsh.model.mesh.getElements(2, s), strict=True):
                if et == 2:
                    t = np.asarray(nodes, np.int64).reshape(-1, 3)
                    tris.append(t)
                    grp.append(np.full(len(t), names.index(r) if r in names else 0))
        allT = _outward(X, np.vstack(tris), np.concatenate(grp))
        Tw = allT[np.concatenate(grp) == 0]
        return X, Tw, gate_reading(X, Tw)

    backup = None
    try:
        X, Tw, across = read()
        wn = np.unique(Tw)
        rec["gate_read_s"] = round(time.monotonic() - t0, 1)
        rec["gate_p05_before"] = float(np.nanpercentile(across[wn], 5))
        size_file = ws / spec["size_file"]
        Ps, Hs = IP.read_sizes(size_file)
        hold = IP.read_hold(size_file)
        aim = float(spec.get("cells_across") or IP.CELLS_ACROSS)
        h_max = float(spec["max_m"]) * MM
        acr = clearances_set_aside(spec, X[wn], across[wn], IP.SizeLaw(Ps * MM, Hs * MM, h_max, hold=hold * MM))
        if int((~np.isfinite(acr) & np.isfinite(across[wn])).sum()):
            rec["gate_clearance_nodes_set_aside"] = int((~np.isfinite(acr) & np.isfinite(across[wn])).sum())
        low = np.isfinite(acr) & (acr < GATE_FLOOR)
        rec["gate_law_low_mm"] = _spread(IP.SizeLaw(Ps * MM, Hs * MM, h_max, hold=hold * MM).many(X[wn][low]))
        new, n = gate_scaled_sizes(Ps * MM, Hs, X[wn], acr, aim)
        rec["gate_points_scaled"] = n
        if n:
            backup = size_file.read_text()
            (ws / SIZE_PLAN_FILE).write_text(backup)
            law = IP.SizeLaw(Ps * MM, new * MM, h_max, hold=hold * MM)
            ap, ah, ahold = gate_added_points(law, X[wn], acr, aim)
            # CFDREQ-61: THE WALL THE PASS WOULD MAKE, PREDICTED BEFORE IT IS MESHED: the wall's triangles go as
            # sum(area / size^2), so the count now times that sum's ratio (new law over the law as meshed) is the
            # count the re-mesh would give. Past the cell limit the added points are kept for the worst readings first,
            # as many as fit (170318: 125,287 points, a wall past the limit meshed and undone, 52 minutes)
            plan_law = IP.SizeLaw(Ps * MM, Hs * MM, h_max, hold=hold * MM)
            sub = np.linspace(0, len(Tw) - 1, min(len(Tw), GATE_FIT_SAMPLE)).astype(np.int64)   # a fixed sample
            C = X[Tw[sub]].mean(axis=1)
            T3 = X[Tw[sub]]
            A = 0.5 * np.linalg.norm(np.cross(T3[:, 1] - T3[:, 0], T3[:, 2] - T3[:, 0]), axis=1)
            ntri0 = count()
            h0 = plan_law.many(C)

            def predicted(k: int) -> int:
                pts = np.vstack([Ps * MM, ap[:k]]) if k else Ps * MM
                law_k = IP.SizeLaw(pts, np.concatenate([new * MM, ah[:k]]), h_max,
                                   hold=np.concatenate([hold * MM, ahold[:k]]))
                return wall_triangles_predicted(ntri0, A, h0, law_k.many(C))

            order = np.argsort(ah / np.maximum(law.many(ap), 1e-12), kind="stable")   # the most refined first
            ap, ah, ahold = ap[order], ah[order], ahold[order]
            keep = len(ap)
            if allowed and len(ap) and wall_cells(spec, predicted(keep)) > allowed:
                lo_k, hi_k = 0, keep
                for _ in range(GATE_FIT_STEPS):
                    mid = (lo_k + hi_k + 1) // 2
                    if wall_cells(spec, predicted(mid)) > allowed:
                        hi_k = mid - 1
                    else:
                        lo_k = mid
                keep = lo_k
                rec["gate_points_cut_to_fit"] = int(len(ap) - keep)
            ap, ah, ahold = ap[:keep], ah[:keep], ahold[:keep]
            rec["gate_triangles_predicted"] = predicted(keep)
            if allowed and wall_cells(spec, rec["gate_triangles_predicted"]) > allowed:
                # even the plan's points scaled alone would take the wall past the limit (170318: 1.8 M triangles
                # predicted, meshed in 250 s and undone): the wall stays as planned, nothing meshed again
                size_file.write_text(backup)
                rec["gate_points_added"] = 0
                rec["gate_skipped_at_limit"] = True
                rec["gate_s"] = round(time.monotonic() - t0, 1)
                return count()
            rec["gate_points_added"] = int(len(ap))
            scaled_only = (Ps, new, hold)
            Ps, new, hold = np.vstack([Ps, ap / MM]), np.concatenate([new, ah / MM]), np.concatenate([hold, ahold / MM])
            IP.write_sizes(size_file, Ps, new, hold, cap=False)
            Ps2, Hs2 = IP.read_sizes(size_file)
            rec["gate_law_low_after_mm"] = _spread(IP.SizeLaw(Ps2 * MM, Hs2 * MM, h_max,
                                                              hold=IP.read_hold(size_file) * MM).many(X[wn][low]))
            lowest = float(np.min(new))
            if lowest < float(spec["min_m"]) and gate_may_lower_floor(spec):
                # the plan's smallest cell (its floor, or a ceiling the floor met) would undo the scaling: it comes
                # down with it - never a smallest cell the user typed, never under a wall-function stack's own floor
                floor[0] = min(floor[0], lowest * MM)
                gmsh.option.setNumber("Mesh.MeshSizeMin", floor[0])
                spec_file = ws / "bodyfit_spec.json"
                on_disk = json.loads(spec_file.read_text()) if spec_file.exists() else dict(spec)
                on_disk["min_m"] = lowest
                spec_file.write_text(json.dumps(on_disk, indent=1, sort_keys=True, default=float))
                rec["gate_floor_mm"] = round(lowest * 1e3, 4)
            t1 = time.monotonic()
            gmsh.model.mesh.setSizeCallback(size_law(ws, spec, floor))
            gmsh.model.mesh.clear()
            try:
                _gate_generate(gmsh, rec)
            except Exception as exc:  # noqa: BLE001 - the scaled plan alone is tried next
                if not len(ap):
                    raise
                # the added points' sizes could not be meshed (147264: "Impossible to mesh periodic surface 1"); the
                # plan's points scaled alone are tried before the plan itself (the except below)
                rec["gate_added_error"] = f"{type(exc).__name__}: {exc}"[:200]
                IP.write_sizes(size_file, *scaled_only)
                rec["gate_points_added"] = 0
                gmsh.model.mesh.setSizeCallback(size_law(ws, spec, floor))
                _gate_generate(gmsh, rec)
            ntri = count()
            rec["gate_remesh_s"] = round(time.monotonic() - t1, 1)
            if allowed and wall_cells(spec, ntri) > allowed:
                # past the cell limit: the gate pass is undone (the limit's own rules hold the plan there)
                size_file.write_text(backup)
                gmsh.model.mesh.setSizeCallback(size_law(ws, spec, floor))
                _gate_generate(gmsh, rec, "wall")
                rec["gate_undone_at_limit"] = True
            rec["wall_estimate"] = wall_cells(spec, count())
            if not rec.get("gate_undone_at_limit"):
                t1 = time.monotonic()
                _X2, Tw2, across2 = read()
                rec["gate_p05_after"] = float(np.nanpercentile(across2[np.unique(Tw2)], 5))
                rec["gate_read_after_s"] = round(time.monotonic() - t1, 1)
    except Exception as exc:  # noqa: BLE001 - the wall as planned stands
        rec["gate_error"] = f"{type(exc).__name__}: {exc}"[:200]
        if backup is not None:
            # the finer wall could not be meshed (147264: "Impossible to mesh periodic surface 1" left the wall with no
            # triangles): the plan's sizes and floor back, and the wall meshed as planned
            size_file.write_text(backup)
            spec_file = ws / "bodyfit_spec.json"
            if rec.pop("gate_floor_mm", None) is not None and spec_file.exists():
                on_disk = json.loads(spec_file.read_text())
                on_disk["min_m"] = float(spec["min_m"])
                spec_file.write_text(json.dumps(on_disk, indent=1, sort_keys=True, default=float))
            floor[0] = float(spec["min_m"]) * MM
            gmsh.option.setNumber("Mesh.MeshSizeMin", floor[0])
            gmsh.model.mesh.setSizeCallback(size_law(ws, spec, floor))
            _gate_generate(gmsh, rec, "wall")
            rec["gate_undone_after_error"] = True
            rec["gate_said"] = ("The wall made finer for the passages under 12 cells across could not be meshed "
                                f"({rec['gate_error']}); it was meshed as planned")
            rec["wall_estimate"] = wall_cells(spec, count())
    rec["gate_s"] = round(time.monotonic() - t0, 1)
    return count()


def _load_patches(gmsh, ws: Path, spec: dict) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """(node coordinates by tag, triangles by patch name) of the named surface (mm)."""
    gmsh.merge(str(ws / SURFACE_MSH))
    ntag, nc, _ = gmsh.model.mesh.getNodes()
    X = np.zeros((int(ntag.max()) + 1, 3))
    X[ntag.astype(np.int64)] = nc.reshape(-1, 3)
    out: dict[str, np.ndarray] = {}
    for dim, tag in gmsh.model.getPhysicalGroups(2):
        name = gmsh.model.getPhysicalName(dim, tag)
        tris = []
        for s in gmsh.model.getEntitiesForPhysicalGroup(dim, tag):
            et, _t, en = gmsh.model.mesh.getElements(2, int(s))
            tris += [en[i].reshape(-1, 3).astype(np.int64) for i, t in enumerate(et) if t == 2]
        out[name] = np.vstack(tris) if tris else np.zeros((0, 3), np.int64)
    return X, out


def _outward(X: np.ndarray, T: np.ndarray, groups: np.ndarray) -> np.ndarray:
    """Each group's triangles turned OUT of the closed fluid surface (a few points just off each group's largest
    triangles tested inside or outside, as the external route turns each CAD face)."""
    import pyvista as pv
    used = np.unique(T)
    shell = pv.PolyData(X, np.hstack([np.full((len(T), 1), 3), T]).ravel())
    diag = float(np.linalg.norm(X[used].max(axis=0) - X[used].min(axis=0)))
    T = T.copy()
    for g in np.unique(groups):
        idx = np.where(groups == g)[0]
        a, b, c = X[T[idx, 0]], X[T[idx, 1]], X[T[idx, 2]]
        n = np.cross(b - a, c - a)
        area = 0.5 * np.linalg.norm(n, axis=1)
        k = np.argsort(-area)[:7]
        nn = n[k] / np.maximum(np.linalg.norm(n[k], axis=1)[:, None], 1e-30)
        eps = np.minimum(1e-3 * diag, 0.05 * np.sqrt(area[k]))[:, None]
        pts = (a[k] + b[k] + c[k]) / 3 + eps * nn
        sel = pv.PolyData(pts).select_enclosed_points(shell, tolerance=1e-9, check_surface=False)
        if np.asarray(sel["SelectedPoints"]).astype(bool).mean() > 0.5:
            T[idx] = T[idx][:, ::-1]
    return T


def _gen3(gmsh, rec: dict) -> None:
    """LAD-cfd-25: HXT first; when it refuses the surface, Delaunay, then frontal."""
    notes = rec.setdefault("notes", [])
    for alg in ALGORITHMS_3D:
        gmsh.option.setNumber("Mesh.Algorithm3D", alg)
        try:
            _generate(gmsh, 3)
            if sum(len(t) for t in gmsh.model.mesh.getElements(3)[1]) == 0:
                raise RuntimeError("no 3D elements made")
            rec["algo3d"] = alg
            return
        except Exception as exc:  # noqa: BLE001 - the next algorithm is tried
            notes.append(f"3D algorithm {alg} failed: {str(exc)[:160]}")
            gmsh.model.mesh.clear(gmsh.model.getEntities(3))
    raise RuntimeError("every 3D algorithm failed")


def _volume_options(gmsh, spec: dict, ws: Path) -> None:
    """The fill sized by CFDREQ-61's growth law (size_law), not by the boundary's sizes carried inward: from each wall
    point's size it grows at the law's rate to the region's size."""
    gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
    gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
    gmsh.model.mesh.setSizeCallback(size_law(ws, spec))
    gmsh.option.setNumber("Mesh.MeshSizeMax", float(spec["max_m"]) * MM)
    gmsh.option.setNumber("Mesh.MeshSizeMin", float(spec["min_m"]) * MM * 0.5)
    gmsh.option.setNumber("Mesh.Optimize", 1)


#: LAD-cfd-tmp9: route iP's fill grows from the layer top as the hex core's band does (hexcore.top_size,
#: BAND_GRADE_CELLS): at each top point the cell is the local wall cell, made finer where the stack's last layer there
#: is so thin that a first tetrahedron of the wall cell would put it under L3_FLOOR of it (never under TOP_MIN_SHARE of
#: the wall cell), growing linearly to the wall cell within BAND_GRADE_CELLS wall cells. Before, the fill took the wall
#: cell straight off the layer top: the cells over a thin stack stood 13-43 times its last layer
TOP_BAND = True
RULE_TOP_BAND = "LAD-cfd-tmp9"
#: ...on a wall of at most this many triangles: the band costs cells (lab: tee +62%, exhaust +24%) and gmsh's size
#: callback is asked per point; on a large wall that time is past what the part took before (the external batch: an
#: internal part of 395 k wall triangles went from 508 s and 4.55 M cells in route iP to about 1,050 s and 6.0 M, and the
#: job past its 45 minutes). A larger wall keeps the fill's own law (the jump is measured and said as before)
TOP_BAND_MAX_WALL_TRIANGLES = 150_000


def top_band_law(base, tops: np.ndarray, wall: np.ndarray, last: np.ndarray, rec: dict | None = None):
    """The size callback `base` (gmsh's), held at each layer-top point (`tops`, mm) to the band's size: hexcore.top_size
    of its local wall cell `wall` and its last layer `last` (mm), growing to the wall cell over BAND_GRADE_CELLS wall
    cells. Points farther than that from every top keep `base`."""
    from scipy.spatial import cKDTree

    from meshpipeline.engines.bodyfit import hexcore as HX
    wall = np.asarray(wall, float)
    last = np.asarray(last, float)
    h0 = np.maximum(HX.TOP_MIN_SHARE * wall, np.minimum(wall, last / (HX.L3_FLOOR * HX.FIRST_CELL_PER_SIZE)))
    h0 = np.where(last > 0, h0, wall)
    reach = np.maximum(HX.band_grade_mm(1.0) * wall, 1e-12)
    tree = cKDTree(np.asarray(tops, float))
    far = float(reach.max()) if len(reach) else 0.0
    if rec is not None:
        fine = h0 < 0.999 * wall
        rec.update(top_band_rule=RULE_TOP_BAND, top_band_points=int(len(h0)), top_band_finer_share=round(
            float(fine.mean()) if len(fine) else 0.0, 4), top_band_p50_share=round(
            float(np.median(h0 / np.maximum(wall, 1e-12))) if len(h0) else 1.0, 4))

    def cb(dim, tag, x, y, z, lc):
        h = base(dim, tag, x, y, z, lc)
        d, k = tree.query((x, y, z), distance_upper_bound=far)
        if k >= len(h0):
            return h
        return min(h, float(h0[k] + (wall[k] - h0[k]) * min(1.0, d / reach[k])))
    return cb


def _write(gmsh, ws: Path, route: str, rec: dict) -> None:
    types = {}
    for et, etags in zip(*gmsh.model.mesh.getElements(3)[:2], strict=True):
        types[gmsh.model.mesh.getElementProperties(int(et))[0]] = int(len(etags))
    rec["elements3d"] = types
    rec["cells"] = int(sum(types.values()))
    gmsh.option.setNumber("Mesh.MshFileVersion", 2.2)
    gmsh.option.setNumber("Mesh.Binary", 0)
    gmsh.option.setNumber("Mesh.SaveAll", 0)
    gmsh.option.setNumber("Mesh.ScalingFactor", 1.0 / MM)
    gmsh.write(str(ws / f"bodyfit_{route}.msh"))


def route_b(ws: Path, spec: dict, rec: dict) -> int:
    import gmsh
    _start(gmsh, volume=True)
    try:
        gmsh.model.add("iB")
        _X, _pt = _load_patches(gmsh, ws, spec)
        surfs = [s for _, s in gmsh.model.getEntities(2)]
        geo = gmsh.model.geo
        vol = geo.addVolume([geo.addSurfaceLoop(surfs)])
        geo.synchronize()
        gmsh.model.addPhysicalGroup(3, [vol], name="fluid")
        _volume_options(gmsh, spec, ws)
        t = time.monotonic()
        _gen3(gmsh, rec)
        rec["volume_s"] = round(time.monotonic() - t, 1)
        _write(gmsh, ws, "iB", rec)
        return 0
    finally:
        gmsh.finalize()


def cap_bulge(X: np.ndarray, T: np.ndarray, sc: np.ndarray, total: float, rims) -> list[tuple]:
    """LAD-cfd-25: how far route iA's layer top stands out of each opening's plane at its rim: `rims` [(name, node
    indices on the rim, the opening's outward normal, the opening's area)] -> [(name, height out (m), fluid added
    (m3))]."""
    a, b, c = X[T[:, 0]], X[T[:, 1]], X[T[:, 2]]
    fn = np.cross(b - a, c - a)
    N = np.zeros_like(X)
    for k in range(3):
        np.add.at(N, T[:, k], fn)
    N /= np.maximum(np.linalg.norm(N, axis=1)[:, None], 1e-300)
    out = []
    for name, nodes, n_out, area in rims or ():
        nodes = np.asarray(nodes, np.int64)
        if not len(nodes):
            continue
        u = np.asarray(n_out, float) / max(float(np.linalg.norm(n_out)), 1e-300)
        h = float(max(0.0, float(np.max(float(total) * sc[nodes] * (N[nodes] @ u)))))
        out.append((name, h, h * float(area)))
    return out


def layer_scale(X: np.ndarray, T: np.ndarray, total: float, rec: dict) -> np.ndarray:
    """Route iA's layer height scale per wall node (0-1), on wall triangles that point into the fluid: cut where
    neighbouring normals converge, where a ray along the normal meets a FACING wall within reach, and where a
    layer-top triangle would fold; smoothed to its neighbours (the external route's rules, engines/bodyfit/
    bodyfit_mesh._layer_scale, on a wall with open rims at the openings)."""
    import vtk
    from vtk.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray
    a, b, c = X[T[:, 0]], X[T[:, 1]], X[T[:, 2]]
    fn = np.cross(b - a, c - a)
    N = np.zeros_like(X)
    for k in range(3):
        np.add.at(N, T[:, k], fn)
    N /= np.maximum(np.linalg.norm(N, axis=1)[:, None], 1e-300)
    E = np.unique(np.sort(np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1), axis=0)
    d = X[E[:, 1]] - X[E[:, 0]]
    dn = N[E[:, 1]] - N[E[:, 0]]
    dd = np.einsum("ij,ij->i", d, dn)
    l2 = np.einsum("ij,ij->i", d, d)
    tstar = np.where(dd < 0, -l2 / np.where(dd < 0, dd, -1), np.inf)
    sc = np.ones(len(X))
    lim = np.minimum(1.0, CONVERGE_SHARE * tstar / total)
    np.minimum.at(sc, E[:, 0], lim)
    np.minimum.at(sc, E[:, 1], lim)
    fnu = fn / np.maximum(np.linalg.norm(fn, axis=1)[:, None], 1e-300)
    vp = vtk.vtkPoints()
    vp.SetData(numpy_to_vtk(X.copy(), deep=True))
    ca = vtk.vtkCellArray()
    ca.SetCells(len(T), numpy_to_vtkIdTypeArray(np.hstack([np.full((len(T), 1), 3), T]).ravel().astype(np.int64),
                                                deep=True))
    pd = vtk.vtkPolyData()
    pd.SetPoints(vp)
    pd.SetPolys(ca)
    obb = vtk.vtkOBBTree()
    obb.SetDataSet(pd)
    obb.BuildLocator()
    used = np.unique(T)
    ng = 0
    for i in used:
        hp, hid = vtk.vtkPoints(), vtk.vtkIdList()
        obb.IntersectWithLine(X[i] + 1e-3 * total * N[i], X[i] + 3.0 * total / GAP_SHARE * N[i], hp, hid)
        for j in range(hp.GetNumberOfPoints()):
            if fnu[hid.GetId(j)] @ N[i] < -0.3:
                gd = float(np.linalg.norm(np.array(hp.GetPoint(j)) - X[i]))
                sc[i] = min(sc[i], GAP_SHARE * gd / total)
                ng += 1
                break
    rec["bl_gap_limited_nodes"] = ng
    for _ in range(5):
        nb = np.full(len(X), 2.0)
        np.minimum.at(nb, E[:, 0], sc[E[:, 1]])
        np.minimum.at(nb, E[:, 1], sc[E[:, 0]])
        sc = np.minimum(sc, 0.5 * (sc + nb))
    sc = np.maximum(sc, MIN_SCALE)
    A0 = 0.5 * np.linalg.norm(fn, axis=1)
    bad = np.zeros(len(T), bool)
    for _ in range(40):
        Y = X + (total * sc)[:, None] * N
        ft = np.cross(Y[T[:, 1]] - Y[T[:, 0]], Y[T[:, 2]] - Y[T[:, 0]])
        At = 0.5 * np.linalg.norm(ft, axis=1)
        cosang = np.einsum("ij,ij->i", ft, fnu) / np.maximum(2 * At, 1e-300)
        bad = (cosang < 0.5) | (At < 0.2 * A0)
        if not bad.any():
            break
        sc[np.unique(T[bad].ravel())] *= 0.7
    rec["bl_untangle_bad_left"] = int(bad.sum())
    s_face = sc[T].min(axis=1)
    tot = float(A0.sum()) or 1.0
    rec["wall_full_stack_share"] = float(A0[s_face >= 0.999].sum() / tot)
    rec["bl_scale_min"] = float(sc[used].min()) if len(used) else 1.0
    return sc


def route_a(ws: Path, spec: dict, rec: dict) -> int:
    import gmsh
    n = int(spec.get("layers") or 0)
    _start(gmsh, volume=True)
    try:
        gmsh.model.add("read")
        X, patches = _load_patches(gmsh, ws, spec)
        wall_name = spec["wall_name"]
        ports = {k: v for k, v in patches.items() if k != wall_name and len(v)}
        allT = np.vstack([patches[wall_name], *ports.values()])
        grp = np.concatenate([np.zeros(len(patches[wall_name]), int),
                              *[np.full(len(v), i + 1) for i, v in enumerate(ports.values())]])
        allT = _outward(X, allT, grp)
        # the wall's triangles turned INTO the fluid: gmsh extrudes along the triangle normal
        Tw = allT[grp == 0][:, ::-1]
        port_centre = {k: X[np.unique(v)].mean(axis=0) for k, v in ports.items()}
        gmsh.model.remove()
        gmsh.model.add("iA")
        used = np.unique(Tw)
        sw = gmsh.model.addDiscreteEntity(2)
        gmsh.model.mesh.addNodes(2, sw, used.tolist(), X[used].ravel().tolist())
        gmsh.model.mesh.addElementsByType(sw, 2, [], Tw.ravel().tolist())
        gmsh.model.mesh.createTopology()
        gmsh.model.mesh.reclassifyNodes()
        WL = gmsh.model.getEntities(2)
        rec["wall_pieces"] = len(WL)
        g, h1 = float(spec["layer_growth"]), float(spec["first_m"]) * MM
        hs = np.cumsum(h1 * g ** np.arange(max(n, 1)))
        rec["layer_total_mm"] = float(hs[-1])
        # the scale on every wall node at once (the pieces share their rim nodes)
        remap = -np.ones(int(used.max()) + 1, int)
        remap[used] = np.arange(len(used))
        sc = layer_scale(X[used], remap[Tw], float(hs[-1]), rec)
        # LAD-cfd-25: no cap that would stand out of the part (CAP_BULGE_SHARE)
        rims = []
        wall_nodes = set(used.tolist())
        for i, k in enumerate(ports):
            Tp = allT[grp == i + 1]
            cr = np.cross(X[Tp[:, 1]] - X[Tp[:, 0]], X[Tp[:, 2]] - X[Tp[:, 0]])
            rim = np.array(sorted(wall_nodes & set(np.unique(Tp).tolist())), np.int64)
            rims.append((k, remap[rim], cr.sum(axis=0), 0.5 * float(np.linalg.norm(cr, axis=1).sum()) / MM ** 2))
        vol = float(spec.get("volume_m3") or 0.0)
        bulge = cap_bulge(X[used] / MM, remap[Tw], sc, float(hs[-1]) / MM, rims)
        rec["cap_bulge_mm"] = {k: round(h * 1e3, 4) for k, h, _v in bulge}
        worst = max(bulge, key=lambda e: e[2], default=None)
        if worst is not None and vol > 0.0 and worst[2] > CAP_BULGE_SHARE * vol:
            rec["why"] = (f"the layers at the {worst[0]} rim would stand its cap {worst[1] * 1e3:.2f} mm out of the part "
                          "(the wall meets the opening almost along it): route iB adds the layers instead")
            return FAILED
        vt = gmsh.view.add("blscale")
        gmsh.view.addModelData(vt, 0, "iA", "NodeData", used.tolist(), [[float(s)] for s in sc])
        gmsh.option.setNumber("Geometry.ExtrudeReturnLateralEntities", 0)
        ext = gmsh.model.geo.extrudeBoundaryLayer(WL, [1] * n, hs.tolist(), True, False, gmsh.view.getIndex(vt))
        top = [ext[i - 1] for i in range(1, len(ext)) if ext[i][0] == 3]
        blv = [x[1] for x in ext if x[0] == 3]
        gmsh.model.geo.synchronize()
        loops = _rim_loops(gmsh, top)
        rec["top_rim_loops"] = len(loops)
        caps = []
        by_port: dict[str, list] = {}
        for grp_c in loops:
            pts = np.vstack([np.array(gmsh.model.getValue(0, p[1], [])) for c in grp_c
                             for p in gmsh.model.getBoundary([(1, c)], combined=False, oriented=False)])
            name = min(port_centre, key=lambda k: float(np.linalg.norm(pts.mean(axis=0) - port_centre[k])))
            by_port.setdefault(name, []).append((float(np.ptp(pts, axis=0).max()), grp_c))
        for _name, lst in by_port.items():
            lst.sort(key=lambda e: -e[0])               # the widest loop is the outer edge (a ring's inner holes)
            cls = [gmsh.model.geo.addCurveLoop(c) for _e, c in lst]
            try:
                caps.append(gmsh.model.geo.addPlaneSurface(cls))
            except Exception:  # noqa: BLE001 - a rim that is not flat
                caps += [gmsh.model.geo.addSurfaceFilling([cl]) for cl in cls]
        core = gmsh.model.geo.addVolume([gmsh.model.geo.addSurfaceLoop([t[1] for t in top] + caps)])
        gmsh.model.geo.synchronize()
        _volume_options(gmsh, spec, ws)
        t = time.monotonic()
        _gen3(gmsh, rec)
        rec["volume_s"] = round(time.monotonic() - t, 1)
        known = {w[1] for w in WL} | {t_[1] for t_ in top}
        other = [s for _, s in gmsh.model.getEntities(2) if s not in known]
        named: dict[str, list[int]] = {k: [] for k in port_centre}
        for s in other:
            _t, xyz, _p = gmsh.model.mesh.getNodes(2, s, includeBoundary=True)
            if not len(_t):
                continue
            cen = xyz.reshape(-1, 3).mean(axis=0)
            named[min(port_centre, key=lambda k: float(np.linalg.norm(cen - port_centre[k])))].append(s)
        rec["port_surfaces"] = {k: len(v) for k, v in named.items()}
        for k, v in named.items():
            if v:
                gmsh.model.addPhysicalGroup(2, v, name=k)
        gmsh.model.addPhysicalGroup(2, [w[1] for w in WL], name=wall_name)
        gmsh.model.addPhysicalGroup(3, [core, *blv], name="fluid")
        if any(not v for v in named.values()):
            rec["why"] = "an opening got no faces after the layers: " + ", ".join(k for k, v in named.items() if not v)
            return FAILED
        _write(gmsh, ws, "iA", rec)
        return 0
    finally:
        gmsh.finalize()


#: ENG-15, THE STACK MEETS EACH OPENING'S CAP (prism_layers.build `meets`): on a planar cap the wall's layers
#: run straight into the opening - the rim nodes keep their stack, turned into the cap's plane, the prisms' sides on
#: the rim are the opening's own faces (a ring of quads per layer) and the cap is meshed anew inside the ring of their
#: tops (no new point on the ring). The opening keeps its plane and its area to the last digit (the rim and the cap's
#: outline are unchanged). False, a cap that is not flat, or a ring that cannot be meshed: the rim nodes have no layers
#: and the staged cap closes the fill (as before: the stack tapers to the rim).
RIM_IN_PLANE = True
#: a cap is flat when none of its nodes is further from its plane than this share of its width (square root of area)
CAP_FLAT_SHARE = 1e-3


def cap_planes(X: np.ndarray, allT: np.ndarray, grp: np.ndarray, n_ports: int) -> list[dict]:
    """Per opening (1..n_ports in grp): {"normal" out of the fluid, "origin", "area", "flat"}, from its staged triangles
    (allT turned into the fluid)."""
    out = []
    for i in range(n_ports):
        tri = allT[grp == i + 1]
        cr = np.cross(X[tri[:, 1]] - X[tri[:, 0]], X[tri[:, 2]] - X[tri[:, 0]])
        a = 0.5 * np.linalg.norm(cr, axis=1)
        area = float(a.sum())
        nrm = -cr.sum(axis=0)
        nrm = nrm / max(float(np.linalg.norm(nrm)), 1e-300)
        origin = (X[tri].mean(axis=1) * a[:, None]).sum(axis=0) / max(area, 1e-300)
        off = np.abs((X[np.unique(tri)] - origin) @ nrm)
        out.append({"normal": nrm, "origin": origin, "area": area,
                    "flat": bool(area > 0 and float(off.max()) <= CAP_FLAT_SHARE * area ** 0.5)})
    return out


def rings_simple(P: np.ndarray, loops: list[np.ndarray], normal) -> bool:
    """Whether the closed rings `loops` (point ids into P), seen in the plane of `normal`, are simple: no segment
    crosses another (in the same ring or another), no ring point is used twice, no segment is shorter than a millionth
    of the rings' span. cap_inside_rings is only given rings that pass (gmsh can hang on a crossed one)."""
    from meshpipeline.engines.bodyfit import prism_layers as PL
    _nn, u, v = PL._plane_frame(normal)
    loops = [np.asarray(lp, np.int64) for lp in loops]
    ids = np.concatenate(loops) if loops else np.zeros(0, np.int64)
    if not len(ids) or len(np.unique(ids)) != len(ids) or any(len(lp) < 3 for lp in loops):
        return False
    a = np.concatenate([np.c_[P[lp] @ u, P[lp] @ v] for lp in loops])
    b = np.concatenate([np.c_[P[np.roll(lp, -1)] @ u, P[np.roll(lp, -1)] @ v] for lp in loops])
    owner = np.concatenate([np.full(len(lp), k) for k, lp in enumerate(loops)])
    pos = np.concatenate([np.arange(len(lp)) for lp in loops])
    size = np.concatenate([np.full(len(lp), len(lp)) for lp in loops])
    d = b - a
    span = float(np.ptp(np.vstack([a, b]), axis=0).max()) or 1.0
    if (np.linalg.norm(d, axis=1) < 1e-6 * span).any():
        return False
    for i in range(len(a)):
        den = d[i, 0] * d[:, 1] - d[i, 1] * d[:, 0]
        w = a - a[i]
        with np.errstate(divide="ignore", invalid="ignore"):
            t = (w[:, 0] * d[:, 1] - w[:, 1] * d[:, 0]) / den
            s = (w[:, 0] * d[i, 1] - w[:, 1] * d[i, 0]) / den
        same = owner == owner[i]
        gap = np.abs(pos - pos[i])
        near = same & ((gap <= 1) | (gap == size - 1))
        hit = (np.abs(den) > 1e-300) & (t >= 0) & (t <= 1) & (s >= 0) & (s <= 1) & ~near
        if hit.any():
            return False
    return True


def cap_inside_rings(P: np.ndarray, loops: list[np.ndarray], normal) -> tuple[np.ndarray, np.ndarray]:
    """A flat cap meshed inside the rings of the stack's tops (`loops`: point ids into P, in the cap's plane): no new
    point on a ring (each ring segment one mesh edge), new points inside, sized from the ring's own segments. Returns
    (new points (k, 3), triangles (m, 3): an id under len(P) a ring point, len(P) + j the new point j). Raises when the
    rings cannot be meshed (crossing rings)."""
    import gmsh
    from scipy.spatial import cKDTree

    from meshpipeline.engines.bodyfit import hexcore_band as HBand
    from meshpipeline.engines.bodyfit import prism_layers as PL
    _nn, u, v = PL._plane_frame(normal)
    ring = np.unique(np.concatenate(loops))
    _start(gmsh)
    try:
        gmsh.model.add("cap")
        g = gmsh.model.geo
        pt: dict[int, int] = {}
        for lp in loops:
            seg = np.linalg.norm(P[lp] - P[np.roll(lp, -1)], axis=1)
            near = 0.5 * (seg + np.roll(seg, 1))
            for k, h in zip(lp.tolist(), near.tolist(), strict=True):
                if k not in pt:
                    pt[k] = g.addPoint(*P[k].tolist(), float(h))
        cls, lines = [], []
        for lp in loops:
            ls = [g.addLine(pt[a], pt[b]) for a, b in zip(lp.tolist(), np.roll(lp, -1).tolist(), strict=True)]
            lines += ls
            cls.append(g.addCurveLoop(ls))
        for outer, holes in HBand.nest_loops([np.c_[P[lp] @ u, P[lp] @ v] for lp in loops]):
            g.addPlaneSurface([cls[outer]] + [cls[h] for h in holes])
        g.synchronize()
        for ln in lines:
            gmsh.model.mesh.setTransfiniteCurve(ln, 2)
        gmsh.option.setNumber("Mesh.MeshSizeFromPoints", 1)
        gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 1)
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
        gmsh.option.setNumber("Mesh.Algorithm", 6)
        _generate(gmsh, 2)
        tags, xyz, _p = gmsh.model.mesh.getNodes()
        xyz = xyz.reshape(-1, 3)
        tri = []
        for _d, sf in gmsh.model.getEntities(2):
            et, _e, en = gmsh.model.mesh.getElements(2, sf)
            tri += [c.astype(np.int64).reshape(-1, 3) for k, c in zip(et, en, strict=True) if int(k) == 2]
    finally:
        gmsh.finalize()
    if not tri:
        raise RuntimeError("the cap inside the ring got no triangles")
    tris = np.vstack(tri)
    span = float(np.ptp(P[ring], axis=0).max()) or 1.0
    d, k = cKDTree(P[ring]).query(xyz, k=1)
    on = d <= 1e-9 * span
    new_id = np.empty(len(tags), np.int64)
    new_id[on] = ring[k[on]]
    new_id[~on] = len(P) + np.arange(int((~on).sum()))
    pos = np.zeros(int(tags.max()) + 1, np.int64)
    pos[tags.astype(np.int64)] = np.arange(len(tags))
    T = new_id[pos[tris]]
    if len(np.unique(new_id[on])) != len(ring):
        raise RuntimeError("the cap's mesh lost a ring point")
    return xyz[~on], T


def _stack_and_caps(X, allT, grp, n_ports, V, T, remap, h1, g, n, rec, first_at=None):
    """Route iP's stack and the triangles that close its filler surface at the openings: (stack, points (the stack's,
    then the caps' own), filler surface + caps, {sorted cap triangle: port}, port per point for the rim's prism sides
    (0: none)). Flat caps meet the stack in their plane (RIM_IN_PLANE); the others close as staged, their rims bare."""
    from meshpipeline.engines.bodyfit import prism_layers as PL
    planes = cap_planes(X, allT, grp, n_ports) if RIM_IN_PLANE else []
    meet_ports = [i for i, c in enumerate(planes) if c["flat"]]
    rec["caps_flat"] = len(meet_ports)
    rec["rim_rule"] = PL.RULE_MEET

    def attempt(meet_ports):
        bare_ports = [i for i in range(n_ports) if i not in meet_ports]
        bare = np.zeros(len(V), dtype=bool)
        meets = []
        for i in range(n_ports):
            cn = np.unique(allT[grp == i + 1])
            rim = remap[cn[remap[cn] >= 0]]
            if i in meet_ports:
                meets.append({"nodes": rim, "normal": planes[i]["normal"], "origin": planes[i]["origin"], "port": i})
            else:
                bare[rim] = True
        rec["rim_nodes_bare"] = int(bare.sum())
        # the staged caps that still close the fill: the layer top may not cross them (PL.build closing)
        closing = None
        if bare_ports:
            cn = np.unique(np.concatenate([allT[grp == i + 1].ravel() for i in bare_ports]))
            inner0 = cn[remap[cn] < 0]
            idx0 = remap.copy()
            idx0[inner0] = len(V) + np.arange(len(inner0))
            closing = (X[inner0], np.vstack([idx0[allT[grp == i + 1]] for i in bare_ports]))
        stack = PL.build(V, T, first=h1, growth=g, n=n, rec=rec, bare_nodes=bare, closing=closing, keep_first=False,
                         meets=meets or None, first_at=first_at)
        Pp, F = stack.filler_surface()
        kept = [m["port"] for m in meets if any(np.array_equal(m["nodes"], k["nodes"]) for k in stack.meets or [])]
        if len(kept) != len(meets):
            raise RuntimeError("a cap's rim is not a simple loop")
        extra, capF = [], []
        cap_keys: dict[tuple, int] = {}
        capof = np.zeros(len(Pp), np.int64)
        rings = stack.meet_rings()
        cols = stack.meet_points()
        base = len(Pp)
        # rings that cross themselves or each other in the plane go back to their staged caps BEFORE gmsh sees them
        # (gmsh can hang meshing a crossed ring: a lab cap on 00294116 ran 20 minutes)
        crossed = [i for j, i in enumerate(kept) if not rings_simple(Pp, rings[j], planes[i]["normal"])]
        if crossed:
            raise _CapCrossed(crossed, ring=True)
        for j, i in enumerate(kept):
            pts, tri = cap_inside_rings(Pp, rings[j], planes[i]["normal"])
            tri = np.where(tri < len(Pp), tri, tri - len(Pp) + base)
            base += len(pts)
            extra.append(pts)
            capF.append((i, tri))
            capof[cols[j]] = i + 1
        for i in bare_ports:
            cn = np.unique(allT[grp == i + 1])
            inner = cn[remap[cn] < 0]
            idx = remap.copy()
            idx[inner] = base + np.arange(len(inner))
            base += len(inner)
            extra.append(X[inner])
            capF.append((i, idx[allT[grp == i + 1]]))
        for i, tri in capF:
            for r in tri:
                cap_keys[tuple(sorted(int(q) for q in r))] = i + 1
        Pall0 = np.vstack([Pp, *extra]) if extra else Pp
        Fall = np.vstack([F, *[t for _i, t in capF]])
        if kept:
            # a cap met in its plane that the filler surface still crosses (a wall meeting it at a shallow angle) goes
            # back to its staged triangles, its rim bare; the other caps keep the rule
            bad = PL.crossing_triangles(Pall0, Fall)
            hit = sorted({cap_keys.get(tuple(sorted(int(q) for q in Fall[b])), 0) - 1 for b in bad if b >= len(F)}
                         & set(kept))
            if hit:
                raise _CapCrossed(hit)
        rec["caps_met_in_plane"] = len(kept)
        return stack, Pall0, Fall, cap_keys, capof
    tried = list(meet_ports)
    for _ in range(n_ports + 1):
        try:
            return attempt(tried)
        except _CapCrossed as cc:
            key = "caps_ring_crossed_kept_staged" if cc.ring else "caps_crossed_kept_staged"
            rec.setdefault(key, []).extend(int(i) for i in cc.ports)
            tried = [i for i in tried if i not in cc.ports]
        except Exception as exc:  # noqa: BLE001 - the rims bare and the staged caps, as before
            if not tried:
                raise
            rec["rim_in_plane_undone"] = f"{type(exc).__name__}: {str(exc)[:200]}"
            tried = []
    return attempt([])


class _CapCrossed(Exception):
    """Route iP: caps met in their plane that the filler surface crosses (their ports); `ring`: the ring of the
    stack's tops the cap would be meshed in crosses itself or another ring (the cap is never meshed)."""

    def __init__(self, ports, *, ring: bool = False):
        super().__init__(f"caps {'ring ' if ring else ''}crossed: {ports}")
        self.ports = list(ports)
        self.ring = ring



def core_surface(ws: Path, spec: dict, rec: dict) -> int:
    """INT-tmp22: the fluid's closed wall - the wall and every opening's cap as staged - as the binary triangle file
    the hex core's castellation and cut read (bodyfit_mesh.SURFACE_STL, mm): capped, so the cubes cannot leak out of an
    opening, and cut short of the caps as of the wall."""
    import gmsh

    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    _start(gmsh)
    try:
        gmsh.model.add("read")
        X, patches = _load_patches(gmsh, ws, spec)
    finally:
        gmsh.finalize()
    T = np.vstack([v for v in patches.values() if len(v)])
    BM._write_stl(ws / BM.SURFACE_STL, X[T])
    rec.update(triangles=int(len(T)), rule=RULE_CUBES_INSIDE)
    return 0


#: INT-tmp22: route iP closes its fill on the hex core's join inside the fluid (internal_run wraps it, hexcore_block)
RULE_CUBES_INSIDE = "INT-tmp22"


def join_components(tris: np.ndarray) -> list[np.ndarray]:
    """INT-tmp22: the join's triangles (rows of point ids) grouped into the separate surfaces they make - one per group
    of cubes (a wide chamber each) - by shared points. Each is one hole of the band's volume."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    T = np.asarray(tris, np.int64).reshape(-1, 3)
    if not len(T):
        return []
    n = int(T.max()) + 1
    a = np.concatenate([T[:, 0], T[:, 1]])
    b = np.concatenate([T[:, 1], T[:, 2]])
    _k, lab = connected_components(coo_matrix((np.ones(len(a)), (a, b)), shape=(n, n)), directed=False)
    tl = lab[T[:, 0]]
    return [T[tl == g] for g in np.unique(tl)]


def join_size_law(base, join_xyz: np.ndarray, cube: float, rate: float, h_max: float):
    """INT-tmp22: the size callback `base` held near the cubes' join to the cube's edge `cube` growing at the plan's
    rate (`rate` per unit distance) - the band grades from the layer top (LAD-cfd-tmp9) and from the cubes alike."""
    from scipy.spatial import cKDTree
    tree = cKDTree(np.asarray(join_xyz, float))
    reach = max(float(h_max) - float(cube), 0.0) / max(float(rate), 1e-12)

    def cb(dim, tag, x, y, z, lc):
        h = base(dim, tag, x, y, z, lc)
        d, k = tree.query((x, y, z), distance_upper_bound=reach)
        if not np.isfinite(d):
            return h
        return min(h, float(cube) + float(rate) * float(d))
    return cb


def _add_join(gmsh, ws: Path, first_tag: int, rec: dict) -> tuple[list[int], np.ndarray, float]:
    """INT-tmp22: the cubes' join (HX.JOIN_FILE, mm) as discrete surfaces, one per separate surface, its nodes numbered
    from `first_tag`. (surface tags, join points, the finest cube's edge)."""
    from meshpipeline.engines.bodyfit import hexcore as HX
    j = np.load(ws / HX.JOIN_FILE)
    xyz, tris = np.asarray(j["points"], float), np.asarray(j["tris"], np.int64)
    tags = []
    for comp in join_components(tris):
        used = np.unique(comp)
        s = gmsh.model.addDiscreteEntity(2)
        gmsh.model.mesh.addNodes(2, s, (used + first_tag).tolist(), xyz[used].ravel().tolist())
        gmsh.model.mesh.addElementsByType(s, 2, [], (comp + first_tag).ravel().tolist())
        tags.append(s)
    rec.update(join_triangles=int(len(tris)), join_surfaces=len(tags), filler="cubes", rule_cubes=RULE_CUBES_INSIDE)
    return tags, xyz, float(j["band_max_mm"]) if "band_max_mm" in j.files else float(j["cube_min_mm"])


def route_p(ws: Path, spec: dict, rec: dict, *, delaunay: bool = False, cubes: bool = False) -> int:
    """Route iP (LAD-cfd-25, the external route P's layers on an internal wall): the stack grown by
    engines/bodyfit/prism_layers on the wall's own triangles, NO layers at the nodes on an opening's rim (the stack
    tapers to them, bare_nodes), the filler surface (layer top, step sides, bare wall) closed by the openings' own
    staged triangles, tetrahedra inside it (HXT; iP1: gmsh's Delaunay), stitched into constant/polyMesh with the wall
    and each opening under its declared name."""
    import gmsh
    from scipy.spatial import cKDTree

    from meshpipeline.engines.bodyfit import prism_layers as PL
    n = int(spec.get("layers") or 0)
    if n <= 0:
        rec["why"] = "no layers planned"
        return FAILED
    _start(gmsh)
    try:
        gmsh.model.add("read")
        X, patches = _load_patches(gmsh, ws, spec)
    finally:
        gmsh.finalize()
    wall_name = spec["wall_name"]
    ports = {k: v for k, v in patches.items() if k != wall_name and len(v)}
    allT = np.vstack([patches[wall_name], *ports.values()])
    grp = np.concatenate([np.zeros(len(patches[wall_name]), int),
                          *[np.full(len(v), i + 1) for i, v in enumerate(ports.values())]])
    allT = _outward(X, allT, grp)[:, ::-1]            # every triangle turned INTO the fluid
    Tw = allT[grp == 0]
    wn = np.unique(Tw)
    remap = -np.ones(int(X.shape[0]), dtype=np.int64)
    remap[wn] = np.arange(len(wn))
    V, T = X[wn], remap[Tw]
    g, h1 = float(spec["layer_growth"]), float(spec["first_m"]) * MM
    # VER-mark10 built: a thinner first layer asked at a mark, built in the stack there (bodyfit_mesh.layer_marks_at)
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    first_at = BM.layer_marks_at(spec, V)
    stack, Pall0, Fall, cap_keys, capof = _stack_and_caps(X, allT, grp, len(ports), V, T, remap, h1, g, n, rec,
                                                          first_at=first_at)
    if stack.first_at is not None:
        BM.record_layer_marks(ws, spec, stack)
    used = np.unique(Fall)
    # the layers are grown: the fill is the step now, for the live line (engines/mesher_stage)
    from meshpipeline.engines.mesher_stage import note as note_stage
    note_stage(ws, "cells", "filling the volume")
    _start(gmsh, volume=True)
    try:
        gmsh.model.add("iP")
        tag = gmsh.model.addDiscreteEntity(2)
        gmsh.model.mesh.addNodes(2, tag, (used + 1).tolist(), Pall0[used].ravel().tolist())
        gmsh.model.mesh.addElementsByType(tag, 2, [], (Fall + 1).ravel().tolist())
        geo = gmsh.model.geo
        join_tags: list[int] = []
        join_xyz = np.zeros((0, 3))
        if cubes:
            # INT-tmp22: the fill is the band between the layer top (and the caps) and the cubes' join - the join's
            # surfaces are the volume's holes (external flow's band is the other way round: the join outside, the layer
            # top the hole, hexcore_band.close_on_join)
            join_tags, join_xyz, cube_mm = _add_join(gmsh, ws, len(Pall0) + 1, rec)
            geo.addVolume([geo.addSurfaceLoop([tag]), *[geo.addSurfaceLoop([s]) for s in join_tags]])
        else:
            geo.addVolume([geo.addSurfaceLoop([tag])])
        geo.synchronize()
        _volume_options(gmsh, spec, ws)
        law = size_law(ws, spec)
        live = stack.live_nodes()
        rec["top_band_wall_triangles"] = int(len(T))
        if TOP_BAND and len(live) and len(T) > TOP_BAND_MAX_WALL_TRIANGLES:
            rec["top_band_skipped"] = (f"wall of {len(T):,} triangles, over {TOP_BAND_MAX_WALL_TRIANGLES:,}: the fill "
                                       "keeps its own law (time)")
        elif TOP_BAND and len(live):
            # LAD-cfd-tmp9: the fill grows from the layer top as the hex core's band does
            ids = stack.column_ids()
            Hl = stack.heights(live)
            E = np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]])
            el = np.linalg.norm(V[E[:, 0]] - V[E[:, 1]], axis=1)
            tot = np.bincount(E.ravel(), np.repeat(el, 2), minlength=len(V))
            cnt = np.bincount(E.ravel(), minlength=len(V))
            law = top_band_law(law, Pall0[ids[live, n]], (tot / np.maximum(cnt, 1))[live], Hl[:, n] - Hl[:, n - 1], rec)
        if cubes:
            # INT-tmp22: the band grades from the cubes' edge at the join as from the layer top
            law = join_size_law(law, join_xyz, cube_mm, float(spec.get("size_growth") or _IP.SIZE_GROWTH) - 1.0,
                                float(spec["max_m"]) * MM)
        if (TOP_BAND and len(live)) or cubes:
            gmsh.model.mesh.setSizeCallback(law)
        gmsh.option.setNumber("Mesh.Algorithm3D", 1 if delaunay else 10)
        t0 = time.monotonic()
        _generate(gmsh, 3)
        rec["volume_s"] = round(time.monotonic() - t0, 1)
        tags, xyz, fill = _fill_now(gmsh)
        opts = tuple(spec.get("core_optimisers", CORE_OPTIMISERS) or ())
        if opts:
            t0 = time.monotonic()
            before = _worst_of(tags, xyz, fill)
            from meshpipeline.engines import determinism as det
            # the fill read after EACH optimiser, the best of all (the fill as made included) kept: "" + Netgen made
            # 125115, 140633 and 165872 worse together and the whole pass was refused (66-67 degrees left)
            best, steps = before, []
            for method in opts:
                gmsh.option.setNumber("Mesh.RandomSeed", int(det.GMSH_RANDOM_SEED))
                gmsh.model.mesh.optimize(method)
                t2, x2, f2 = _fill_now(gmsh)
                now = _worst_of(t2, x2, f2)
                steps.append(round(now, 2))
                if now < best:
                    best, tags, xyz, fill = now, t2, x2, f2
            rec.update({"core_optimisers": list(opts), "core_worst_before": round(before, 2),
                        "core_worst_steps": steps, "core_worst_after": round(best, 2),
                        "core_optimised_kept": bool(best < before), "core_optimise_s": round(time.monotonic() - t0, 1)})
        dist, near = cKDTree(Pall0).query(xyz, k=1)
        span = float(np.ptp(Pall0, axis=0).max()) or 1.0
        extra = dist > 1e-9 * span
        gidx = np.full(int(tags.max()) + 1, -1, dtype=np.int64)
        gidx[tags[~extra]] = near[~extra]
        gidx[tags[extra]] = len(Pall0) + np.arange(int(extra.sum()))
        Pall = np.vstack([Pall0, xyz[extra]])
        tets = gidx[fill] if len(fill) else np.zeros((0, 4), dtype=np.int64)
    finally:
        gmsh.finalize()
    if not len(tets):
        rec["why"] = "the filler made no tetrahedra"
        return FAILED
    nv = len(stack.V)
    names = [wall_name, *ports]
    types = ["wall"] + ["patch"] * len(ports)
    on_join = np.zeros(len(Pall), bool)
    if cubes:
        # INT-tmp22: the band's side of the join is its own patch, stitched to the cubes after (hexcore_block.join_core)
        from meshpipeline.engines.bodyfit import hexcore as HX
        from meshpipeline.engines.bodyfit import hexcore_band as HBand
        flat = HBand.flat_tets(Pall, tets, float(spec["wall_m"]) * MM)
        rec["band_flat_tets"] = flat
        rec["band_cells"] = int(len(tets))
        if flat:
            # LAD-cfd-23's guard on the band: a tetrahedron with no height is a broken cell; the route is built with
            # plain tetrahedra instead (hexcore_block.filled)
            rec["why"] = f"{flat} band tetrahedra have no height"
            return FAILED
        jd, jn = cKDTree(Pall).query(join_xyz, k=1)
        on_join[jn[jd <= 1e-9 * span]] = True
        rec["join_points_matched"] = int(on_join.sum())
        names.append(HX.JOIN_BAND)
        types.append("patch")
    j_patch = len(names) - 1

    def patch_of(rows):
        rows = np.asarray(rows)
        out = np.full(len(rows), -1)
        for j, r in enumerate(rows):
            v = r[r >= 0]
            key = tuple(sorted(int(x) for x in v))
            if cubes and on_join[v].all():
                out[j] = j_patch
            elif key in cap_keys:
                out[j] = cap_keys[key]
            elif (v < nv).all():
                out[j] = 0
            elif v.max() < len(capof) and capof[v[0]] > 0 and (capof[v] == capof[v[0]]).all():
                # a prism's side on an opening's rim, in the cap's plane (the stack meets the cap): the opening's
                out[j] = capof[v[0]]
        return out
    pm = ws / "constant" / "polyMesh"
    import shutil
    shutil.rmtree(pm, ignore_errors=True)
    res = PL.write_polymesh(pm, Pall, tets, stack.prisms(), stack.split_sides(), patch_of, names, types,
                            cells=stack.step_cells())
    rec.update({f"stitch_{k}": v for k, v in res.items()})
    rec["cells"] = res["cells"]
    rec["elements3d"] = {"Tetrahedron 4": res["tets"], "Prism 6": res["prisms"]}
    off = int((res.get("problems") or {}).get("boundary_faces_off_every_patch") or
              res.get("boundary_faces_off_every_patch") or 0)
    if off:
        rec["why"] = f"{off} boundary faces belong to no patch"
        return FAILED
    return 0


def _rim_loops(gmsh, top) -> list[list[int]]:
    """The layer top's rim curves grouped into closed loops (one per rim of an opening)."""
    trim = gmsh.model.getBoundary(top, combined=False, oriented=False)
    cur = sorted({abs(c[1]) for c in trim})
    ends = {c: {p[1] for p in gmsh.model.getBoundary([(1, c)], combined=False, oriented=False)} for c in cur}
    left = set(cur)
    loops = []
    while left:
        c = min(left)
        left.discard(c)
        grp, front = [c], set(ends[c])
        grown = True
        while grown:
            grown = False
            for o in sorted(left):
                if front & ends[o]:
                    grp.append(o)
                    left.discard(o)
                    front |= ends[o]
                    grown = True
        loops.append(grp)
    return loops


def main(argv: list[str]) -> int:
    ws, stage = Path(argv[0]), argv[1]
    if len(argv) > 2 and argv[2].isdigit():
        THREADS[0] = int(argv[2])
    spec = json.loads((ws / "bodyfit_spec.json").read_text())
    rec: dict = {"stage": stage}
    t0 = time.monotonic()
    rc = FAILED
    try:
        if stage == "isurface":
            rc = surface(ws, spec, rec)
        elif stage == "iA":
            rc = route_a(ws, spec, rec)
        elif stage == "iB":
            rc = route_b(ws, spec, rec)
        elif stage == "iBprobe":
            # the fill probe (internal_run.fill_probe): whether the bare wall fills at all
            rc = route_b(ws, {**spec, "core_optimisers": ()}, rec)
        elif stage in ("iP", "iP1"):
            # INT-tmp22: "hexcore" after the threads - the fill closes on the hex core's join (internal_run)
            rc = route_p(ws, spec, rec, delaunay=stage == "iP1", cubes="hexcore" in argv[3:])
        elif stage == "icore":
            rc = core_surface(ws, spec, rec)
        else:
            rec["why"] = f"no stage {stage}"
    except Exception as exc:  # noqa: BLE001 - the stage's failure is its record; the runner decides
        rec["why"] = f"gmsh stopped: {type(exc).__name__}: {str(exc)[:300]}"
        rc = FAILED
    rec["ok"] = rc == 0
    rec["seconds"] = round(time.monotonic() - t0, 1)
    (ws / f"bodyfit_{stage}.json").write_text(json.dumps(rec, indent=1, default=float))
    print("BODYFIT", json.dumps(rec, default=float), flush=True)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
