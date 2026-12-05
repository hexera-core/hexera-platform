# Responsibility: Measure how many cells span the flow passage of an internal-flow mesh, and cap sizes so the industry floor is met.
# Boundaries: engine-neutral geometry - reads a closed boundary surface or a polyMesh, judges nothing; each engine's gate judges.
# Collaborates with: cfmesh (size caps in render_cfmesh_case, the measure beside the mesh in native.py), snappy (the measure
# beside the mesh), gmsh (its driver carries the same measure), and every flow engine's resolution_floor gate.
from __future__ import annotations

import contextlib
import logging
import signal
import threading
import time
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

#: INDUSTRY DENSITY for a fluid domain: about this many cells across the LOCAL passage (twice
#: the local radius) - the target VMTK fills to (2 / edge_length_factor 0.15) and gmsh sizes to.
#: cfMesh's cut-cell hexes reach it with far fewer cells than tets do: 13 across a pipe is
#: ~130 cells per cross-section, so a 1 m reducer is ~15k hexes, not 900k tets.
PASSAGE_CELLS_ACROSS = 13
#: The floor the resolution_floor gate holds at the narrowest wall (5th percentile of the
#: boundary points). Industry practice for RANS internal flow is 20-40 across.
PASSAGE_FLOOR_CELLS = 12
#: The most cells across the narrowest passage a wall band or a refinement box may ask for:
#: the top of industry practice. Without it the builder refined a tee to 79 across, a 16.4 M
#: hex fill that ran cartesianMesh to the edge of its budget, wrote an 886 MB deliverable and
#: held the mesh service for 161 minutes (2026-09-12); at 40 across the same tee is ~2 M.
PASSAGE_CEILING_CELLS = 40

#: The chord loop casts one ray per boundary point (about 0.25 ms each). A production fill can
#: put several hundred thousand points on its boundary, so above this many the surface is
#: DECIMATED for the chords and the radius is mapped back; the cells-across figure is still
#: taken at every real boundary point, against the real boundary edges.
MAX_MEASURE_POINTS = 60_000

#: The FLOOR of the measure's guard (the old fixed cap, TIME-2: nothing that finished under it is
#: cut now). Before any cap the measure read the WHOLE volume through a VTK OpenFOAM reader with
#: no limit at all, and a 0.8 M-cell cut-cell fill spent 17 minutes there after a 13-second
#: cartesianMesh (Cloud Run execution f5r99, 2026-09-12); a bigger fill sat for 161 minutes and
#: held the mesh service's capacity while every other run queued behind it. It now reads the
#: boundary files only, and its guard follows from that work (measure_guard).
PASSAGE_MEASURE_BUDGET_S = 240.0

#: THE MEASURE IS PLANNED WORK (docs/RULES.md TIME-2): its work is the boundary it reads - every
#: boundary face of the mesh (the chords are capped at MAX_MEASURE_POINTS, the cells-across figure
#: is read at every real boundary point) - so its guard is set from the mesh's boundary face count,
#: read from the polyMesh's own `boundary` file before anything else is read. The slow rate is the
#: 10th percentile over the 306 measures of the full benchmark (30 Oct, both sides; there the
#: measure ran in a worker thread, where its clock never arms, so each ran to its end): 143
#: boundary points a second (median 929; slowest 62, the gyroid and cerebral-vessel walls), at
#: about one boundary point per face on these hex-dominant fills. With the guard 3 times that, every
#: one of the 306 fits. 114 of them took more than the old fixed 240 s (up to 1,622 s): on the mesh
#: job, where the clock does arm, each of those tripped, and the valid mesh beside it was replayed
#: and then lost as "ran out of time" (dev-areen, 2 Nov: the FDA pump housing and the gyroid
#: phantom).
PASSAGE_MEASURE_FACES_PER_S = 120.0
#: The longest guard the measure gets: well inside the mesh job's wall around the run, and twice
#: the slowest measure the benchmark saw (annular_008, 1.8 M boundary points, 1,622 s).
PASSAGE_MEASURE_CEILING_S = 3600.0


def measure_guard(polymesh):
    """The planned work and GUARD of the passage measure of `polymesh` (contracts/work_limits,
    TIME-2): its boundary faces at the measure's slow rate, three times over, never under the old
    fixed 240 s, never over PASSAGE_MEASURE_CEILING_S. The face count comes from the boundary file,
    so the same mesh gets the same guard on any machine; a boundary that cannot be read gets the
    floor."""
    from meshpipeline.contracts.work_limits import PlannedWork
    try:
        from meshpipeline.engines.cfmesh.polymesh_surface import read_boundary_patches
        faces = float(sum(int(p["n_faces"]) for p in read_boundary_patches(Path(polymesh))))
    except Exception:  # noqa: BLE001 - an unreadable boundary plans nothing; the floor guards it
        faces = 0.0
    return PlannedWork(where="passage.measure", unit="boundary faces", amount=faces or None,
                       rate=PASSAGE_MEASURE_FACES_PER_S, floor_s=PASSAGE_MEASURE_BUDGET_S,
                       ceiling_s=PASSAGE_MEASURE_CEILING_S)


class MeasureOverdue(Exception):
    """The passage measure ran past its budget."""


@contextlib.contextmanager
def measure_deadline(seconds: float):
    """Raise MeasureOverdue inside the block after `seconds` of wall time. SIGALRM, so only in
    the main thread on a POSIX host; elsewhere the block simply runs unbounded."""
    usable = (seconds and seconds > 0 and hasattr(signal, "SIGALRM")
              and threading.current_thread() is threading.main_thread())
    if not usable:
        yield
        return

    def _overdue(signum, frame):
        raise MeasureOverdue(f"passage measure past its {seconds:.0f} s budget")
    previous = signal.signal(signal.SIGALRM, _overdue)
    signal.setitimer(signal.ITIMER_REAL, float(seconds))
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0.0)
        signal.signal(signal.SIGALRM, previous)


def triangle_edges(faces) -> np.ndarray:
    """The three edges of every triangle, as (k, 2) point ids (an edge two triangles share is
    listed twice, so each point's mean weighs its faces alike)."""
    f = np.asarray(faces, dtype=np.int64).reshape(-1, 3)
    return np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])


def polygon_edges(polys) -> np.ndarray:
    """The edges a mesh's boundary polygons really have, as (k, 2) point ids: each polygon's
    sides, never the diagonals a fan triangulation adds inside it."""
    rows = [np.stack([np.asarray(p, dtype=np.int64), np.roll(np.asarray(p, dtype=np.int64), -1)],
                     axis=1) for p in polys if len(p) >= 3]
    return np.concatenate(rows) if rows else np.zeros((0, 2), dtype=np.int64)


def mean_edge(points, edges) -> np.ndarray:
    """The mean length of the edges meeting each point (0 where none does)."""
    pts = np.asarray(points, dtype=float)
    e = np.asarray(edges, dtype=np.int64).reshape(-1, 2)
    length = np.linalg.norm(pts[e[:, 1]] - pts[e[:, 0]], axis=1)
    acc = (np.bincount(e[:, 0], weights=length, minlength=len(pts))
           + np.bincount(e[:, 1], weights=length, minlength=len(pts)))
    cnt = np.bincount(e[:, 0], minlength=len(pts)) + np.bincount(e[:, 1], minlength=len(pts))
    return np.where(cnt > 0, acc / np.maximum(cnt, 1), 0.0)


def measure_passage(points, faces, radius, *, edges=None) -> dict:
    """Cells across the passage at every boundary point: twice the local radius over the mean
    length of the boundary edges that meet the point (the surface cell is what the volume is
    cut to beside it). Median, 5th percentile (the narrowest wall, less a few outliers), min.

    `edges` are the boundary's REAL edges when the triangles are a fan of polygons (a polyMesh
    boundary, see boundary_triangles_of_polymesh): a fan adds a diagonal inside every quad, and
    counting it as a cell edge read a hex wall 12-14% coarser than it is - three cfMesh elbows
    with 12.7, 10.8 and 20.7 cells across at the narrowest wall read 11.2, 9.5 and 18.3, and the
    first was refused as under 12 (2026-10-04). Without `edges` the triangles' own edges are
    used, which IS the cell edge on a triangulated wall (VMTK, gmsh, a staged surface)."""
    pts = np.asarray(points, dtype=float)
    f = np.asarray(faces, dtype=np.int64)
    r = np.asarray(radius, dtype=float)
    if len(f) == 0 or len(pts) == 0:
        return {}
    h = mean_edge(pts, triangle_edges(f) if edges is None else edges)
    ok = (h > 0.0) & (r > 0.0)
    if not ok.any():
        return {}
    across = 2.0 * r[ok] / h[ok]
    return {"median": round(float(np.median(across)), 1),
            "p05": round(float(np.percentile(across, 5)), 1),
            "min": round(float(across.min()), 1), "points": int(ok.sum())}


def radius_stats(radius) -> dict:
    r = np.asarray(radius, dtype=float)
    r = r[r > 0.0]
    if len(r) == 0:
        return {}
    return {"min": round(float(r.min()), 6), "p05": round(float(np.percentile(r, 5)), 6),
            "median": round(float(np.median(r)), 6), "max": round(float(r.max()), 6),
            "points": int(len(r))}


def port_radius_stats(openings, hydraulic: dict | None = None) -> dict:
    """Radii of the bound openings: the passage radius AT the ports, always readable, the
    yardstick for the chord reading. Half the lid's hydraulic diameter where `hydraulic` has it
    (lid_hydraulic_diameters - an annulus is its gap, not its bore), else the equivalent radius
    sqrt(area / pi). {} without areas."""
    radii = []
    for name, rec in (openings or {}).items():
        if not isinstance(rec, dict):
            continue
        area = (rec.get("opening") or {}).get("area") if isinstance(rec.get("opening"), dict) else None
        if area is None:
            area = rec.get("area")
        if area is None:
            continue
        try:
            a = float(area)
        except (TypeError, ValueError):
            continue
        if a > 0.0:
            r_eq = float(np.sqrt(a / np.pi))
            # the lid only ever NARROWS the reading: a wall solid's lid can be its whole end
            # (flange and all, wider than the bore the opening area measures)
            dh = (hydraulic or {}).get(str(name))
            radii.append(min(r_eq, 0.5 * float(dh)) if dh else r_eq)
    if not radii:
        return {}
    r = np.asarray(radii, dtype=float)
    return {"min": round(float(r.min()), 6), "p05": round(float(r.min()), 6),
            "median": round(float(np.median(r)), 6), "max": round(float(r.max()), 6),
            "points": int(len(r)), "source": "ports"}


def plausible_radius(chord: dict, ports: dict, *, low: float = 0.3, high: float = 1.5,
                     fluid_boundary: bool = False) -> bool:
    """A chord reading is trusted only when its 5th percentile sits within low..high times the
    smallest port radius: a reading off the outer skin (straight_reducer_015: 210 mm on a
    ~100 mm bore) or the wall thickness (006: 4 mm) is not the passage.

    On the fluid's own boundary (`fluid_boundary`: a fluid domain, or a surface staged from its
    fluid side) every chord crosses the fluid - there is no wall thickness to misread - so a
    passage much narrower than the ports is real (a tube bank's 15 mm gaps behind 60 mm nozzles:
    0.25 of the port radius), and the lower bound is FLUID_BOUNDARY_LOW of it: a reading at the
    field's clip floor is a failed read, not a passage (a square-to-round loft read 0.01 mm)."""
    try:
        c, p = float(chord["p05"]), float(ports["p05"])
    except (KeyError, TypeError, ValueError):
        return False
    return p > 0.0 and (FLUID_BOUNDARY_LOW if fluid_boundary else low) * p <= c <= high * p


#: The narrowest passage a fluid boundary's reading may report, as a fraction of the smallest port
#: radius, before it is taken for a failed read (plausible_radius).
FLUID_BOUNDARY_LOW = 0.05

def vouched_by_ports(chord: dict, ports: dict, *, low: float = 0.3, high: float = 1.5) -> bool:
    """plausible_radius for a part whose ports differ in size: the chord reading's 5th percentile
    sits between low x the SMALLEST port radius and high x the LARGEST. A reading off a hollow
    part's outer skin is still wider than every port it serves, and one across the wall metal
    still thinner than every port; but a vessel with a 20 mm inlet and a 1.6 mm side branch
    reads its 5th percentile in its many small branches - a true reading that the smallest
    port's own band (0.24 - 1.2 mm) refused, and the aorta lost its local refinement with it."""
    try:
        c, lo, hi = float(chord["p05"]), float(ports["min"]), float(ports["max"])
    except (KeyError, TypeError, ValueError):
        return False
    return lo > 0.0 and low * lo <= c <= high * max(hi, lo)


#: CFDREQ-39: the ports vouch for a hollow part's reading by its TYPICAL passage (docs/RULES.md)
TYPICAL_VOUCH_RULE = "CFDREQ-39"


#: CFDREQ-39: a reading's narrowest 5% is a tail of narrow spots, not the wall metal, when it is at most this share of
#: its typical passage: a reading across the metal is the wall thickness nearly everywhere (p05 near the median)
NARROW_TAIL_SHARE = 0.5


def typical_passage_vouched(chord: dict, ports: dict, *, low: float = 0.3, high: float = 1.5) -> bool:
    """CFDREQ-39, A HOLLOW PART'S READING IS JUDGED BY ITS TYPICAL PASSAGE: the reading's median (by area) within
    low..high times the SMALLEST port radius (plausible_radius's band, held by the median), its narrowest 5% a TAIL of
    narrow spots (at most NARROW_TAIL_SHARE of that median: a reading across the wall metal is the wall thickness nearly
    everywhere, its 5th percentile near its median - a tube bank's 7.4 / 9.3 mm stays refused) and a reading at all (at least
    FLUID_BOUNDARY_LOW of the smallest port: not the field's clip floor). A reading off the outer skin is wider than
    every port at its median too, and one across the wall metal thinner than every port at its median too, so both
    stay refused; but a bore with a few narrow spots - the very spots the gap plan refines - reads its 5th
    percentile in them, and that tail alone refused the whole reading (abc 00136432: 1.0 mm at the 5th percentile
    in a bore whose median reads 6.3 mm, behind 15.8 mm ports: no narrow spot refined, 4 cells across them)."""
    try:
        p05, med = float(chord["p05"]), float(chord["median"])
        lo = float(ports["min"] if ports.get("min") is not None else ports["p05"])
    except (KeyError, TypeError, ValueError):
        return False
    return (lo > 0.0 and low * lo <= med <= high * lo and FLUID_BOUNDARY_LOW * lo <= p05
            <= NARROW_TAIL_SHARE * med)


def choose_passage_radius(chord: dict | None, ports: dict | None, *,
                          fluid_boundary: bool = False) -> dict | None:
    """The radius statistics the size caps use: the chord reading when the ports vouch for it,
    the port figures otherwise, None without either (`fluid_boundary`: see plausible_radius).

    ON THE FLUID'S OWN BOUNDARY THE PORTS VOUCH BY THEIR RANGE (vouched_by_ports, as the snappy
    driver reads them). There is no outer skin to misread there, and a branching vessel's narrowest
    5% lies in its branches, between its smallest outlet and its inlet: held to the smallest port
    alone (plausible_radius), a coronary tree's true 0.39 mm reading was refused beside a 0.16 mm
    outlet lid. A hollow part's metal skin keeps the smallest port's band - a reducer's outer skin
    (210 mm) sits within 1.5 times its wider port (165 mm).

    ...AND THE PORT FIGURES NEVER SPREAD THE SMALLEST OPENING OVER IT: without a trusted reading a
    fluid boundary is banded at the TYPICAL port (its median), and an opening narrower than that gets
    its own finer cell at the opening (PLAN-cfd-2, the cfMesh writer's port cells). Banded at the
    smallest outlet, the coronary tree asked for 22 um cells over 4,900 mm2 of wall - about 85 M
    cells - and cartesianMesh ran out of memory on every machine the run stepped up to (the CFD
    board's failure hunt, 21 Nov; rulebook 75)."""
    chord = chord or {}
    ports = ports or {}
    if chord and ports:
        if fluid_boundary:
            rng = {**ports, "min": ports.get("min", ports.get("p05")),
                   "max": ports.get("max", ports.get("p05"))}
            if vouched_by_ports(chord, rng, low=FLUID_BOUNDARY_LOW):
                return {**chord, "source": "chord"}
        elif plausible_radius(chord, ports) or typical_passage_vouched(chord, ports):
            # CFDREQ-39: or its typical passage is the ports', and its narrow spots are real readings
            return {**chord, "source": "chord"}
    if chord and not ports:
        return {**chord, "source": "chord-unchecked"}
    if ports:
        med = ports.get("median")
        return {**ports, "band": med} if (fluid_boundary and med) else ports
    return None


def declared_hydraulic_diameters(intake_patches) -> dict:
    """{port name: hydraulic diameter in metres} of every sized declared inlet/outlet: the bore
    of a round port, D - d of an annulus, 2wh / (w + h) of a rectangle. The intake states these
    in millimetres. A port declared by area alone has no perimeter, so it is left out."""
    from meshpipeline.engines.port_binding import DeclaredPatch
    out: dict = {}
    for p in intake_patches or []:
        if not isinstance(p, dict) or str(p.get("type") or "") not in ("inlet", "outlet"):
            continue
        try:
            dp = DeclaredPatch.from_intake(p)
        except (KeyError, TypeError, ValueError):
            continue
        d, inner = dp.diameter_mm, dp.inner_diameter_mm
        dh = None
        if d is not None and d > 0:
            dh = d - inner if inner is not None and 0.0 < inner < d else d
        elif dp.width_mm and dp.height_mm and dp.width_mm > 0 and dp.height_mm > 0:
            dh = 2.0 * dp.width_mm * dp.height_mm / (dp.width_mm + dp.height_mm)
        if dh and dh > 0 and p.get("name"):
            out[str(p["name"])] = float(dh) / 1000.0
    return out


def declared_port_half_width(intake_patches) -> float | None:
    """Half the narrowest width the flow crosses at a DECLARED port, in metres: half a bore,
    half a rectangle's SHORT side, half an annulus's radial gap, the equivalent radius of a port
    declared by area only. None without a sized port. The intake states these in millimetres."""
    from meshpipeline.engines.port_binding import DeclaredPatch
    best: float | None = None
    for p in intake_patches or []:
        if not isinstance(p, dict) or str(p.get("type") or "") not in ("inlet", "outlet"):
            continue
        try:
            dp = DeclaredPatch.from_intake(p)
        except (KeyError, TypeError, ValueError):
            continue
        width = None
        d, inner = dp.diameter_mm, dp.inner_diameter_mm
        if d is not None and d > 0:
            width = (d - inner) / 2.0 if inner is not None and 0.0 < inner < d else d
        elif dp.width_mm and dp.height_mm and dp.width_mm > 0 and dp.height_mm > 0:
            width = min(dp.width_mm, dp.height_mm)
        elif dp.area_mm2 and dp.area_mm2 > 0:
            width = 2.0 * float(np.sqrt(dp.area_mm2 / np.pi))
        if width is not None and width > 0 and (best is None or width < best):
            best = float(width)
    return best / 2000.0 if best is not None else None


def size_caps(passage_radius: dict, *, target: float = PASSAGE_CELLS_ACROSS,
              ceiling: float = PASSAGE_CEILING_CELLS) -> dict:
    """The largest cells that still put `target` across the passage: the wall band at the
    band radius (field_radius_stats; the narrowest passage, the 5th-percentile radius, when the
    statistics carry none - and then nothing narrower is refined locally), the background at the
    typical one (median), and a wall band thick enough to carry the wall size across a band-wide
    passage entirely. Also the SMALLEST wall cell worth cutting, `wall_cell_floor`: `ceiling`
    across the narrowest passage, the top of industry practice."""
    p05 = float(passage_radius["p05"])
    med = float(passage_radius["median"])
    band = float(passage_radius.get("band") or p05)
    return {"wall_cell": 2.0 * band / target, "max_cell": 2.0 * max(med, band) / target,
            "refinement_thickness": 1.1 * band, "wall_cell_floor": 2.0 * p05 / ceiling}


def inside_point(surface):
    """A point inside a closed surface: boundary cell centres nudged along the inward normal,
    tested with vtkSelectEnclosedPoints (a bounding-box centre lies OUTSIDE a bent duct or a
    scroll, and a wrong point flips every chord the radius is read from)."""
    import pyvista as pv
    s = surface.compute_normals(cell_normals=True, point_normals=False,
                                auto_orient_normals=True, consistent_normals=True)
    from scipy.spatial import cKDTree
    centres = np.asarray(s.cell_centers().points, dtype=float)
    normals = np.asarray(s["Normals"], dtype=float)
    sizes = np.sqrt(np.asarray(s.compute_cell_sizes(length=False, volume=False)["Area"]))
    rng = np.random.default_rng(0)
    pick = rng.choice(len(centres), size=min(64, len(centres)), replace=False)
    # both ways off each sampled cell, at several depths: the DEEPEST enclosed candidate wins.
    # A point one cell off the wall is inside but useless - the orientation vote that decides
    # which way the chords run needs a point the wall normals agree about, near the axis.
    cands = np.concatenate([centres[pick] + sgn * k * normals[pick] * sizes[pick, None]
                            for sgn in (-1.0, 1.0) for k in (1.0, 3.0, 10.0, 30.0, 100.0)])
    sel = pv.PolyData(cands).select_enclosed_points(surface, check_surface=False)
    inside = np.asarray(sel["SelectedPoints"]).astype(bool)
    if not inside.any():
        return None
    depth, _ = cKDTree(np.asarray(surface.points, dtype=float)).query(cands[inside])
    return cands[inside][int(np.argmax(depth))]


def interior_from_ports(wall_points, cap_points, port_centroids):
    """A point deep inside the passage, from the ports: each port centroid lies on its branch
    axis at the fluid boundary; step a tenth of the way toward the wall's centroid (into the
    fluid for any duct), then walk away from the nearest boundary point until the distance
    stops growing (the caps count as boundary, so the walk cannot leave through a port). The
    deepest of the per-port results wins. None without ports."""
    from scipy.spatial import cKDTree
    wall = np.asarray(wall_points, dtype=float)
    caps = np.asarray(cap_points, dtype=float).reshape(-1, 3)
    if len(wall) == 0 or len(port_centroids) == 0:
        return None
    tree = cKDTree(np.concatenate([wall, caps]) if len(caps) else wall)
    wc = wall.mean(axis=0)
    best, best_d = None, -1.0
    for c in port_centroids:
        p = np.asarray(c, dtype=float) + 0.1 * (wc - np.asarray(c, dtype=float))
        d, i = tree.query(p)
        for _ in range(40):
            q = p + 0.5 * (p - tree.data[i])
            dq, iq = tree.query(q)
            if dq <= d:
                break
            p, d, i = q, dq, iq
        if d > best_d:
            best, best_d = p, d
    return best


#: Directions a point is tested along for being shut in by the staged wall and its caps.
_ENCLOSURE_DIRS = np.asarray([[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1],
                              [0.577, 0.577, 0.577], [-0.577, -0.577, 0.577],
                              [0.577, -0.577, -0.577], [-0.577, 0.577, -0.577],
                              [0.267, 0.802, -0.535], [-0.802, 0.267, 0.535]], dtype=float)


def _shut_in(tris: np.ndarray, p: np.ndarray) -> bool:
    """Whether every test ray from p hits one of the triangles: p is in a closed pocket (the
    capped cavity, or the metal itself), not in the open air around the part."""
    v0, e1, e2 = tris[:, 0], tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0]
    s = p - v0
    q = np.cross(s, e1)
    for d in _ENCLOSURE_DIRS / np.linalg.norm(_ENCLOSURE_DIRS, axis=1, keepdims=True):
        pv_ = np.cross(d, e2)
        det = np.einsum("ij,ij->i", e1, pv_)
        ok = np.abs(det) > 1e-30
        inv = np.divide(1.0, det, out=np.zeros_like(det), where=ok)
        u = np.einsum("ij,ij->i", s, pv_) * inv
        v = (q @ d) * inv
        t = np.einsum("ij,ij->i", e2, q) * inv
        if not np.any(ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (t > 0)):
            return False
    return True


def _inside_solid(tris: np.ndarray, p: np.ndarray) -> bool:
    """Whether p is inside the closed surface `tris` by ray parity (majority over the test
    directions): odd crossings - inside."""
    v0, e1, e2 = tris[:, 0], tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0]
    s = p - v0
    q = np.cross(s, e1)
    odd = 0
    dirs = _ENCLOSURE_DIRS / np.linalg.norm(_ENCLOSURE_DIRS, axis=1, keepdims=True)
    for d in dirs:
        pv_ = np.cross(d, e2)
        det = np.einsum("ij,ij->i", e1, pv_)
        ok = np.abs(det) > 1e-30
        inv = np.divide(1.0, det, out=np.zeros_like(det), where=ok)
        u = np.einsum("ij,ij->i", s, pv_) * inv
        v = (q @ d) * inv
        t = np.einsum("ij,ij->i", e2, q) * inv
        odd += int(np.sum(ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (t > 0))) % 2
    return odd * 2 > len(dirs)


class _RayCaster:
    """Ray queries against a triangle set through a VTK cell locator: how many triangles a ray from
    p crosses (to `reach`), counted hit by hit. The numpy loops above test every triangle for every
    ray; a staged wall of 100k+ triangles split into hundreds of pieces took minutes there."""

    def __init__(self, tris: np.ndarray, reach: float):
        import pyvista as pv
        import vtk
        pts = tris.reshape(-1, 3)
        faces = np.arange(len(pts)).reshape(-1, 3)
        poly = pv.PolyData(pts, np.hstack([np.full((len(faces), 1), 3), faces]).ravel())
        self._loc = vtk.vtkCellLocator()
        self._loc.SetDataSet(poly)
        self._loc.BuildLocator()
        self._reach = float(reach)
        self._step = 1e-7 * float(reach)
        # A HIT ON A FLAT, AXIS-ALIGNED CAP NEEDS A TOLERANCE. Such a cap's bounds have zero
        # thickness along its normal, and over a ray this long the computed hit lands a rounding
        # error outside them (x = -1.7e-18 on a cap at x = 0): with tolerance 0 the locator
        # dropped it, so a ray from inside transition_013's bore "escaped" through its inlet cap,
        # no wall piece read as the cavity's, the bore-only staging was skipped without a word and
        # cfMesh meshed the metal (4.9 cells across a "passage" that was the 27 mm wall,
        # 2026-10-18). A billionth of the reach is far under any wall and the step past a hit.
        self._tol = 1e-9 * float(reach)
        self._dirs = _ENCLOSURE_DIRS / np.linalg.norm(_ENCLOSURE_DIRS, axis=1, keepdims=True)
        import vtk as _vtk
        self._t = _vtk.reference(0.0)
        self._x = [0.0, 0.0, 0.0]
        self._pc = [0.0, 0.0, 0.0]
        self._sub = _vtk.reference(0)

    def _count(self, p: np.ndarray, d: np.ndarray, limit: int = 64) -> int:
        n = 0
        o = np.asarray(p, dtype=float)
        end = o + self._reach * d
        while n < limit:
            hit = self._loc.IntersectWithLine(o, end, self._tol, self._t, self._x, self._pc,
                                              self._sub)
            if not hit:
                break
            n += 1
            o = np.asarray(self._x, dtype=float) + self._step * d
        return n

    def crossings(self, p: np.ndarray) -> list[int]:
        return [self._count(p, d) for d in self._dirs]

    def shut_in(self, p: np.ndarray) -> bool:
        return all(self._count(p, d, limit=1) > 0 for d in self._dirs)

    def inside(self, p: np.ndarray) -> bool:
        odd = sum(c % 2 for c in self.crossings(p))
        return odd * 2 > len(self._dirs)


def cavity_skin(points, faces, cap_polys, *, feature_angle: float = 60.0, samples: int = 5):
    """The part of a staged wall that bounds the FLUID: a hollow solid with flanges stages its
    bore skin, its outer skin and the annular flange faces all as 'wall' (straight_reducer_006:
    8.6 mm between the skins, and every chord stopped there). The wall is split at sharp edges and
    a piece is the cavity's when one of its sides is CAVITY: outside the metal (even ray parity
    against the wall) and shut in by the wall and the caps (every test ray hits one). The other
    side of a bore piece is the metal; the outer skin and the end rings have the metal on one side
    and open air on the other. Returns (points, faces) of the kept pieces, or the input unchanged when
    none is kept.

    It used to keep the pieces that touch a cap's rim. The caps span the whole mouth (bore and end
    ring), so their rim is the mouth's OUTER edge: a rocket nozzle kept 832 of 3,326 wall faces
    near its two ends, read the 25 mm port radius everywhere and never saw its 16.5 mm throat
    (cfMesh: 4.1 cells across it); 19 of 37 hollow-wall parts fell back to the port sizes."""
    import pyvista as pv
    pts = np.asarray(points, dtype=float)
    f = np.asarray(faces, dtype=np.int64)
    cap_tris = []
    for cap in cap_polys:
        try:
            cp, cf_ = _triangles(cap)
            if len(cf_):
                cap_tris.append(cp[cf_])
        except Exception:  # noqa: BLE001 - a cap that cannot be read is left out
            logger.debug("cap unreadable; left out of the enclosure test", exc_info=True)
    if not cap_tris or len(f) == 0:
        return pts, f
    wall_tris = pts[f]
    closed = np.concatenate([wall_tris, *cap_tris])
    span = float(np.linalg.norm(closed.reshape(-1, 3).max(axis=0) - closed.reshape(-1, 3).min(axis=0)))
    wall_rays = _RayCaster(wall_tris, 4.0 * span)
    closed_rays = _RayCaster(closed, 4.0 * span)
    poly = pv.PolyData(pts, np.hstack([np.full((len(f), 1), 3, dtype=np.int64), f]).ravel())
    split = poly.compute_normals(cell_normals=False, point_normals=True, split_vertices=True,
                                 feature_angle=feature_angle, consistent_normals=False,
                                 auto_orient_normals=False)
    conn = split.connectivity(extraction_mode="all")
    cpts = np.asarray(conn.points, dtype=float)
    cf = np.asarray(conn.faces).reshape(-1, 4)[:, 1:]
    region = np.asarray(conn.cell_data["RegionId"], dtype=np.int64)
    tri = cpts[cf]
    cr = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    area = 0.5 * np.linalg.norm(cr, axis=1)
    nrm = cr / (2.0 * area[:, None]).clip(1e-30)
    cen = tri.mean(axis=1)
    b = np.asarray(poly.bounds, dtype=float)
    diag = float(np.linalg.norm(b[1::2] - b[0::2])) or 1.0
    keep_regions = []
    for rid in np.unique(region):
        idx = np.flatnonzero(region == rid)
        pick = idx[np.argsort(-area[idx], kind="stable")[:samples]]
        votes = 0
        for i in pick:
            eps = min(1e-4 * diag, 0.25 * float(np.sqrt(area[i])))
            if eps <= 0.0:
                continue
            cavity = any(not wall_rays.inside(p) and closed_rays.shut_in(p)
                         for p in (cen[i] + eps * nrm[i], cen[i] - eps * nrm[i]))
            votes += 1 if cavity else -1
        if votes > 0:
            keep_regions.append(rid)
    if not keep_regions:
        return pts, f
    keep = np.isin(region, keep_regions)
    return cpts, cf[keep]


def orient_wall_faces(points, faces, port_centroids):
    """The staged wall STL is a set of separately wound CAD faces: after cleaning, each is its own
    connected component, and their windings disagree (production reducers: half outward, half
    inward, mean radial normal 0.0). Every component is flipped or kept by its own majority vote,
    each point judged against the port centroid nearest to it (a point on that point's branch
    axis), so that every face normal points OUT of the fluid. Returns (points, faces) in the
    connectivity filter's order - the faces index THOSE points."""
    import pyvista as pv
    from scipy.spatial import cKDTree
    pts = np.asarray(points, dtype=float)
    f = np.asarray(faces, dtype=np.int64).copy()
    if len(f) == 0 or len(port_centroids) == 0:
        return pts, f
    poly = pv.PolyData(pts, np.hstack([np.full((len(f), 1), 3, dtype=np.int64), f]).ravel())
    conn = poly.connectivity(extraction_mode="all")
    # the connectivity filter RE-ORDERS cells: read regions, normals and faces off its output
    f = np.asarray(conn.faces).reshape(-1, 4)[:, 1:].copy()
    pts = np.asarray(conn.points, dtype=float)
    region = np.asarray(conn.cell_data["RegionId"], dtype=np.int64)
    # cell normals straight from the winding (numpy cross products: vtkPolyDataNormals was
    # not deterministic here - a third of a piece came back flipped on some runs)
    tri = pts[f]
    cn = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    cn /= np.linalg.norm(cn, axis=1, keepdims=True).clip(1e-30)
    centres = tri.mean(axis=1)
    _, near = cKDTree(np.asarray(port_centroids, dtype=float)).query(centres)
    toward = np.asarray(port_centroids, dtype=float)[near] - centres
    inward = np.einsum("ij,ij->i", cn, toward) > 0.0        # normal points toward the fluid
    for rid in np.unique(region):
        cells = region == rid
        if inward[cells].mean() > 0.5:                        # majority inward: flip the piece
            f[cells, 1], f[cells, 2] = f[cells, 2].copy(), f[cells, 1].copy()
    return pts, f


#: Ray directions for the inside test below: irrational enough to miss shared edges and vertices.
_PARITY_DIRS = np.asarray([[0.5773, 0.5774, 0.5774], [-0.6400, 0.4300, 0.6370],
                           [0.2110, -0.8930, 0.3970]], dtype=float)


def _crossings(tris: np.ndarray, p: np.ndarray) -> list[int]:
    """How many of the triangles each _PARITY_DIRS ray from p crosses (Moller-Trumbore)."""
    v0, e1, e2 = tris[:, 0], tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0]
    s = p - v0
    q = np.cross(s, e1)
    out = []
    for d in _PARITY_DIRS / np.linalg.norm(_PARITY_DIRS, axis=1, keepdims=True):
        pv_ = np.cross(d, e2)
        det = np.einsum("ij,ij->i", e1, pv_)
        ok = np.abs(det) > 1e-30
        inv = np.divide(1.0, det, out=np.zeros_like(det), where=ok)
        u = np.einsum("ij,ij->i", s, pv_) * inv
        v = (q @ d) * inv
        t = np.einsum("ij,ij->i", e2, q) * inv
        out.append(int(np.sum(ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (t > 0))))
    return out


def orient_fluid_boundary(points, faces, cap_polys, *, samples: int = 9):
    """Every piece of a FLUID's own wall wound so its normals point OUT of the fluid, judged by the
    fluid itself: a point just off a face along its normal is inside the closed boundary (wall +
    port caps, by ray parity on three rays) when the normal points into the fluid, and the piece
    is flipped on its faces' majority (its largest faces vote). orient_wall_faces votes by the
    nearest port's axis instead, which holds for a wall that wraps the flow and turns an obstacle
    IN the flow (a tube of a tube bank, a blade) inside out - its chords then cross the obstacle,
    not the gap round it. Returns (points, faces) in the connectivity filter's order."""
    import pyvista as pv
    pts = np.asarray(points, dtype=float)
    f = np.asarray(faces, dtype=np.int64).copy()
    if len(f) == 0:
        return pts, f
    poly = pv.PolyData(pts, np.hstack([np.full((len(f), 1), 3, dtype=np.int64), f]).ravel())
    # one winding within each piece first (a piece of separately wound CAD faces disagrees with
    # itself), then the whole piece is turned by the vote
    poly = poly.compute_normals(cell_normals=True, point_normals=False, split_vertices=False,
                                consistent_normals=True, auto_orient_normals=False)
    conn = poly.connectivity(extraction_mode="all")
    f = np.asarray(conn.faces).reshape(-1, 4)[:, 1:].copy()
    pts = np.asarray(conn.points, dtype=float)
    region = np.asarray(conn.cell_data["RegionId"], dtype=np.int64)
    tri = pts[f]
    cap_tris = []
    for c in cap_polys:
        if not c.n_cells:
            continue
        cp, cf = _triangles(c)
        if len(cf):
            cap_tris.append(cp[cf])
    closed = np.concatenate([tri, *cap_tris]) if cap_tris else tri
    cn = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    area = 0.5 * np.linalg.norm(cn, axis=1)
    cn /= (2.0 * area[:, None]).clip(1e-30)
    centres = tri.mean(axis=1)
    diag = float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0))) or 1.0
    step = np.minimum(0.2 * np.sqrt(area), 1e-3 * diag)
    for rid in np.unique(region):
        idx = np.flatnonzero(region == rid)
        pick = idx[np.argsort(-area[idx], kind="stable")[:samples]]
        vote = 0
        for i in pick:
            if area[i] <= 0.0:
                continue
            odd = sum(c % 2 for c in _crossings(closed, centres[i] + step[i] * cn[i]))
            vote += 1 if odd >= 2 else -1
        if vote > 0:                                   # the normals point into the fluid: flip
            f[region == rid] = f[region == rid][:, [0, 2, 1]]
    return pts, f


#: TIME-16: the longest the quadric decimation of a measured surface may take before the measure falls back to vertex
#: clustering. A 750k-point, 1.5 M-triangle voxel surface decimates in 13 s; abc 63401's merged 717k-point wall did
#: not finish in 58 minutes (the stack the trip logged was inside vtkQuadricDecimation).
DECIMATE_BOUND_S = 300.0


def _quadric_arrays(surf, max_points: int):
    coarse = surf.decimate(1.0 - max_points / float(surf.n_points)).clean()
    return np.asarray(coarse.points, dtype=float), np.asarray(coarse.faces).reshape(-1, 4)[:, 1:]


def _clustered_arrays(surf, max_points: int):
    """Vertex clustering (vtkQuadricClustering) to about `max_points` points: linear in the triangles, so bounded,
    but it merges walls closer than a bin (about sqrt(area / max_points)) - a passage narrower than that is read
    wider at the chords; the cells-across figure is still taken at every real boundary point."""
    import pyvista as pv
    import vtk
    b = np.asarray(surf.bounds, dtype=float).reshape(3, 2)
    ext = np.maximum(b[:, 1] - b[:, 0], 1e-12)
    h = max(float(np.sqrt(max(float(surf.area), 1e-24) / max_points)), float(ext.max()) / 1024.0)
    div = np.clip(np.ceil(ext / h), 1, 1024).astype(int)
    q = vtk.vtkQuadricClustering()
    q.SetInputData(surf)
    q.AutoAdjustNumberOfDivisionsOff()
    q.SetNumberOfDivisions(int(div[0]), int(div[1]), int(div[2]))
    q.Update()
    coarse = pv.wrap(q.GetOutput()).triangulate().clean()
    return np.asarray(coarse.points, dtype=float), np.asarray(coarse.faces).reshape(-1, 4)[:, 1:]


def coarse_copy(surf, max_points: int):
    """(points, triangles) of a copy of `surf` with about `max_points` points for the chords: quadric decimation
    (keeps the shape) within DECIMATE_BOUND_S, else vertex clustering (TIME-16)."""
    td = time.monotonic()
    try:
        cpts, cf = _bounded(_quadric_arrays, surf, max_points, budget_s=DECIMATE_BOUND_S, what="decimation")
        how = "decimated"
    except MeasureOverdue:
        cpts, cf = _clustered_arrays(surf, max_points)
        how = f"clustered (the decimation ran past {DECIMATE_BOUND_S:.0f} s, {MEASURE_CHILD_RULE})"
    logger.info("passage measure: %d points %s to %d in %.1f s", surf.n_points, how, len(cpts),
                time.monotonic() - td)
    return cpts, cf


def wind_like(cpts, cfaces, points, faces) -> np.ndarray:
    """The coarse copy's triangles wound as the real triangles nearest them are (a decimated or clustered copy
    of a wound boundary keeps the real winding, face by face)."""
    from scipy.spatial import cKDTree
    P, F = np.asarray(points, dtype=float), np.asarray(faces, dtype=np.int64)
    C, G = np.asarray(cpts, dtype=float), np.asarray(cfaces, dtype=np.int64).copy()
    if not len(G) or not len(F):
        return G
    fn = np.cross(P[F[:, 1]] - P[F[:, 0]], P[F[:, 2]] - P[F[:, 0]])
    gn = np.cross(C[G[:, 1]] - C[G[:, 0]], C[G[:, 2]] - C[G[:, 0]])
    near = cKDTree(P[F].mean(axis=1)).query(C[G].mean(axis=1))[1]
    back = np.einsum("ij,ij->i", gn, fn[near]) < 0
    G[back] = G[back][:, [0, 2, 1]]
    return G


#: A polyMesh's boundary faces point out of the domain (OpenFOAM's own rule; checkMesh holds every mesh to it), so
#: the chords cast from its wall need no vote on which way is in. The vote (a point count against an interior
#: point) turned the CAD-fitted mesh of 131564 the wrong way (lab bfg6, 2026-11-30): 95% of its wall points lie in
#: a finely meshed band whose normals lean toward the point found inside, so every chord ran out of the fluid,
#: nothing was read and the field fell to its floor (2.8 microns) - the resolution gate read 0.0 cells across.
#: Wound as meshed, the same wall reads a 7.5 mm narrowest passage (cfMesh's mesh of it: 7.4 mm), 21 mm at the 5th
#: percentile, 39 cells across there.
POLYMESH_ORIENTED = True


def passage_of_surface(points, faces, *, max_points: int = MAX_MEASURE_POINTS,
                       wall=None, edges=None, oriented: bool = False, part_wall: str | None = None) -> dict:
    """Local radius (half the inward chord to the opposite wall, engines/vmtk/lumen_staging)
    at every point of a closed triangulated boundary, and the cells-across it implies.

    `wall`, when given as (points, faces), is the WALL part of that boundary: the chords are
    cast at its points and against its faces only, and the cells-across figure is taken
    there. The full closed boundary is still what locates the interior point. Port caps are
    not walls: on a cut-cell fill a cap can be a stepped sheet of tiny faces, and a chord
    cast from one step hits the next step a couple of millimetres away - the elbow
    bend_elbow_014 read 0.5 cells across at its narrowest 'wall' that way (99% of its cap
    points at a 2 mm chord) while every wall point read 28 (2026-09-13). A wall chord that
    leaves through an open port misses and borrows its neighbour's radius, as it does for
    VMTK's staged lumen.

    Above `max_points` points the chords are cast on a decimated copy of the surface
    (vtkQuadricDecimation keeps the shape; the radius varies over metres, not over one cell)
    and each real point takes the radius of its nearest decimated point. The cells-across
    figure is always measured on the real boundary, against the real boundary edges: `edges`
    (in the numbering of the points measured - the wall's when `wall` is given) when the
    triangles are a fan of polygons, which measure_passage explains.

    `oriented`: the triangles are wound with their normals OUT of the fluid (a polyMesh boundary,
    POLYMESH_ORIENTED): the chords take that winding, with no vote against the interior point.

    `part_wall` (CFDREQ-57): the part's own inside faces under a wall the inside wrap built - each wall point then
    takes the passage read there (wrapped_wall_radius), never the wrap's rounded corners."""
    import pyvista as pv

    from meshpipeline.engines.vmtk.lumen_staging import local_radius
    pts = np.asarray(points, dtype=float)
    f = np.asarray(faces, dtype=np.int64)
    surf = pv.PolyData(pts, np.hstack([np.full((len(f), 1), 3, dtype=np.int64), f]).ravel())
    t0 = time.monotonic()
    interior = inside_point(surf)
    logger.info("passage measure: interior point in %.1f s (%d triangles)", time.monotonic() - t0, len(f))
    if interior is None:
        return {}
    diag = float(np.linalg.norm(np.asarray(surf.bounds[1::2]) - np.asarray(surf.bounds[0::2])))
    if wall is not None:
        pts = np.asarray(wall[0], dtype=float)
        f = np.asarray(wall[1], dtype=np.int64)
        if len(f) < 4:
            return {}
        surf = pv.PolyData(pts, np.hstack([np.full((len(f), 1), 3, dtype=np.int64), f]).ravel())
    part = part_passage_field(part_wall) if part_wall else None
    if part is not None and len(part[0]):
        from scipy.spatial import cKDTree
        r = np.asarray(part[1], float)[cKDTree(part[0]).query(pts)[1]]
        logger.info("passage measure (%s): read on the part's own inside faces (an inside-wrapped wall)",
                    PART_FIELD_RULE)
    elif max_points and len(pts) > max_points:
        from scipy.spatial import cKDTree
        cpts, cf = coarse_copy(surf, max_points)
        if len(cf) < 4:
            return {}
        if oriented:
            cf = wind_like(cpts, cf, pts, f)
        r = local_radius(cpts, cf, interior, diag * 1e-5, diag / 2.0, oriented=oriented)
        r = r[cKDTree(cpts).query(pts)[1]]
        logger.info("passage measure: %d boundary points, chords cast on %d", len(pts), len(cpts))
    else:
        r = local_radius(pts, f, interior, diag * 1e-5, diag / 2.0, oriented=oriented)
    t1 = time.monotonic()
    out = {"passage_radius": radius_stats(r),
           "passage_cells_across_local": measure_passage(pts, f, r, edges=edges)}
    logger.info("passage measure: chords done %.1f s after the interior point; cells across in %.1f s",
                t1 - t0, time.monotonic() - t1)
    local = out["passage_cells_across_local"]
    if local and float(local.get("p05") or 0.0) < PASSAGE_FLOOR_CELLS:
        try:
            h = mean_edge(pts, triangle_edges(f) if edges is None else edges)
            regions = under_floor_regions(pts, r, h)
            if regions:
                out["passage_under_floor"] = regions
        except Exception:  # noqa: BLE001 - where it fell short is a retry's aid, never a verdict
            logger.warning("under-floor regions of the passage measure failed", exc_info=True)
    return out


#: The wall points under the floor are boxed in at most this many groups (under_floor_regions).
UNDER_FLOOR_MAX_REGIONS = 128


def under_floor_regions(points, radius, edge, *, floor: float = PASSAGE_FLOOR_CELLS,
                        max_regions: int = UNDER_FLOOR_MAX_REGIONS) -> dict:
    """WHERE a finished mesh's wall falls under the floor, as boxes a retry can refine there:
    the wall points reading under `floor` cells across, grouped in bins about one passage wide
    (coarser while there are more than `max_regions` groups), each boxed tight round its points
    (two of their cells out). A narrow branch's box spans the branch, wall to wall; a wider
    passage's wall that reads a narrow neighbour's radius (the measure floors every point to the
    narrowest within its reach - the trunk round a branch's mouth) gets a box hugging that wall,
    not its whole passage. {"points": wall points measured, "regions": [{min, max (metres),
    radius_m (the passage there, median), edge_m (the cell at the wall there, median), cells
    (5th percentile there), points}]}; {} when no point is under. Measured on the mesh, so it
    names the passages the gate measured - not the ones a reading of the staged wall expected."""
    pts = np.asarray(points, dtype=float)
    r = np.asarray(radius, dtype=float)
    h = np.asarray(edge, dtype=float)
    ok = (h > 0.0) & (r > 0.0) & np.isfinite(r)
    cells = np.where(ok, 2.0 * r / np.maximum(h, 1e-300), np.inf)
    under = ok & (cells < float(floor))
    if not under.any():
        return {}
    P, R, H, C = pts[under], r[under], h[under], cells[under]
    size = max(3.0 * float(np.median(H)), 2.0 * float(np.median(R)))
    groups: list[np.ndarray] = []
    for _ in range(40):
        keys = np.floor(P / size).astype(np.int64)
        _, lab = np.unique(keys, axis=0, return_inverse=True)
        lab = np.asarray(lab).ravel()
        groups = [np.flatnonzero(lab == g) for g in range(int(lab.max()) + 1)]
        if len(groups) <= max_regions:
            break
        size *= 1.5
    regions = []
    for idx in sorted(groups, key=len, reverse=True):
        pad = 2.0 * float(H[idx].max())
        regions.append({"min": [round(float(v), 6) for v in P[idx].min(axis=0) - pad],
                        "max": [round(float(v), 6) for v in P[idx].max(axis=0) + pad],
                        "radius_m": round(float(np.median(R[idx])), 7),
                        "edge_m": round(float(np.median(H[idx])), 7),
                        "cells": round(float(np.percentile(C[idx], 5)), 2),
                        "points": int(len(idx))})
    return {"points": int(ok.sum()), "regions": regions}


def _triangles(poly):
    # the staged STLs share their rim points only approximately: merge within 1e-5 of the diagonal
    # so the caps close the wall (an open rim leaks every chord that runs through it)
    b = np.asarray(poly.bounds, dtype=float)
    diag = float(np.linalg.norm(b[1::2] - b[0::2])) or 1.0
    poly = poly.triangulate().clean(tolerance=diag * 1e-5, absolute=True)
    faces = np.asarray(poly.faces).reshape(-1, 4)[:, 1:]
    return np.asarray(poly.points, dtype=float), faces


#: OpenFOAM patch types that are a wall of the flow passage (everything else - `patch` ports,
#: `empty`, `symmetry` - is an opening or a plane the flow crosses, not a wall).
WALL_PATCH_TYPES = frozenset({"wall"})


def boundary_triangles_of_polymesh(polymesh, *, wall_only: bool = False) -> tuple[np.ndarray, np.ndarray]:
    """The boundary of an OpenFOAM polyMesh as triangles, read straight from its `points`,
    `faces` and `boundary` files (the boundary faces are the tail of the faces list, one run
    per patch). Polygons are fanned from their first vertex; only the points the boundary
    uses are kept. `wall_only` keeps the patches typed `wall` (empty when there are none).
    Never the volume: a VTK OpenFOAM reader decomposes every polyhedron of the fill to hand
    back a surface that is a few percent of it."""
    pts, tri, _edges = boundary_of_polymesh(polymesh, wall_only=wall_only)
    return pts, tri


def boundary_of_polymesh(polymesh, *, wall_only: bool = False
                         ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(points, fan triangles, the polygons' own edges) of a polyMesh boundary, read as
    boundary_triangles_of_polymesh reads it. The edges are what a cell-size figure is taken
    from (measure_passage): the triangles carry the fan's diagonals as well."""
    from meshpipeline.engines.cfmesh.polymesh_surface import (
        read_boundary_faces,
        read_boundary_patches,
        read_points,
    )
    pm = Path(polymesh)
    patches = read_boundary_patches(pm)
    empty = (np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64), np.zeros((0, 2), dtype=np.int64))
    if wall_only:
        patches = [p for p in patches if p["type"] in WALL_PATCH_TYPES]
    if not patches:
        return empty
    points = np.asarray(read_points(pm), dtype=float)
    first = min(p["start_face"] for p in patches)
    last = max(p["start_face"] + p["n_faces"] for p in patches)
    tail = read_boundary_faces(pm, first, last - first)
    polys = [f for p in patches
             for f in tail[p["start_face"] - first:p["start_face"] - first + p["n_faces"]]
             if len(f) >= 3]
    if not polys:
        return empty
    sizes = np.fromiter((len(f) for f in polys), dtype=np.int64, count=len(polys))
    fans = []
    for n in np.unique(sizes):
        ids = np.asarray([polys[i] for i in np.flatnonzero(sizes == n)], dtype=np.int64)
        for k in range(1, int(n) - 1):
            fans.append(np.stack([ids[:, 0], ids[:, k], ids[:, k + 1]], axis=1))
    tri = np.concatenate(fans)
    used, inv = np.unique(tri, return_inverse=True)
    # every polygon corner is a corner of its fan, so the same numbering holds the edges
    edges = np.searchsorted(used, polygon_edges(polys))
    return points[used], inv.reshape(tri.shape), edges


def _measure_polymesh(pm: Path) -> dict:
    """The passage measure of the polyMesh `pm`, unbounded (passage_of_polymesh bounds it). On a wall the inside wrap
    built (its part's own inside faces beside the case: PART_WALL_FILE) the passages are read there (CFDREQ-57)."""
    pw = pm.parent.parent / PART_WALL_FILE
    part_wall = str(pw) if pw.exists() else None
    t0 = time.monotonic()
    pts, faces, edges = boundary_of_polymesh(pm)
    if len(faces) < 4:
        return {}
    wpts, wfaces, wedges = boundary_of_polymesh(pm, wall_only=True)
    logger.info("passage measure: boundary read in %.1f s (%d triangles, %d wall points)", time.monotonic() - t0,
                len(faces), len(wpts))
    if len(wfaces) >= 4:
        return passage_of_surface(pts, faces, wall=(wpts, wfaces), edges=wedges, oriented=POLYMESH_ORIENTED,
                                  part_wall=part_wall)
    return passage_of_surface(pts, faces, edges=edges, oriented=POLYMESH_ORIENTED, part_wall=part_wall)


#: TIME-16: the passage measure runs in a forked child the parent stops at its guard. The SIGALRM guard
#: (measure_deadline) cannot stop a VTK call - Python sees the signal only when the call returns - nor a
#: measure run in a worker thread, where it never arms: abc 63401's 11.4 M-cell merged mesh sat 2 hours on
#: one core in this measure under a 3,600 s guard.
MEASURE_CHILD_RULE = "TIME-16"


def _bounded(fn, *args, budget_s: float, what: str = "passage measure"):
    """fn(*args) in a forked child stopped after `budget_s` (MeasureOverdue); its exception re-raised here. Without
    fork (not Linux) or without a budget, it runs here under measure_deadline as before."""
    import multiprocessing as mp
    import os

    if not budget_s or budget_s <= 0 or "fork" not in mp.get_all_start_methods():
        with measure_deadline(budget_s):
            return fn(*args)
    import faulthandler
    import tempfile

    recv, send = mp.get_context("fork").Pipe(duplex=False)
    # where the child was when it was stopped: its Python stack, dumped on SIGUSR1 into this file
    fd, where = tempfile.mkstemp(prefix="passage_measure_", suffix=".stack")
    os.close(fd)

    def child() -> None:
        try:
            with open(where, "w") as stack:
                faulthandler.register(signal.SIGUSR1, file=stack, all_threads=False)
                send.send(("ok", fn(*args)))
        except BaseException as exc:  # noqa: BLE001 - told to the parent, which raises it there
            send.send(("error", exc if isinstance(exc, Exception) else RuntimeError(repr(exc))))
        finally:
            send.close()
            os._exit(0)

    # not a daemon: a daemonic child may not fork one of its own, and the measure's child bounds its decimation
    # the same way (coarse_copy); the finally below always kills and joins it
    proc = mp.get_context("fork").Process(target=child, daemon=False)
    proc.start()
    send.close()
    try:
        if not recv.poll(budget_s):
            _say_where(proc, where, what)
            raise MeasureOverdue(f"{what} past its {budget_s:.0f} s budget ({MEASURE_CHILD_RULE})")
        try:
            status, out = recv.recv()
        except EOFError as exc:      # the child died without a word (killed, out of memory)
            raise RuntimeError(f"the {what}'s child process ended without a result") from exc
    finally:
        if proc.is_alive():
            proc.kill()
        proc.join()
        recv.close()
        with contextlib.suppress(OSError):
            os.unlink(where)
    if status != "ok":
        raise out
    return out


#: TIME-16: the longest the guard waits for a stopped measure's stack dump before it kills the child. faulthandler
#: writes the dump from its C signal handler in milliseconds; the wait ends as soon as the dump stops growing.
STACK_DUMP_WAIT_S = 2.0


def _say_where(proc, where: str, what: str = "passage measure") -> None:
    """Log the innermost frames of a measure stopped at its guard (TIME-16), so the slow step is named. A frame
    inside a C call shows the Python line that made the call (faulthandler dumps from its C signal handler)."""
    import os
    try:
        os.kill(proc.pid, signal.SIGUSR1)
        # wait for the dump, not a fixed STACK_DUMP_WAIT_S: done once it is written and has stopped growing
        deadline, last = time.monotonic() + STACK_DUMP_WAIT_S, -1
        while time.monotonic() < deadline:
            time.sleep(0.05)
            size = os.path.getsize(where)
            if size and size == last:
                break
            last = size
        lines = [ln.strip() for ln in Path(where).read_text(errors="replace").splitlines() if ln.strip()]
    except OSError:
        return
    if lines:
        logger.warning("%s stopped at its guard (%s), in: %s", what, MEASURE_CHILD_RULE, " | ".join(lines[:8]))
    else:
        logger.warning("%s stopped at its guard (%s); no Python stack was dumped", what, MEASURE_CHILD_RULE)


def passage_of_polymesh(workspace, *, budget_s: float | None = None) -> dict:
    """The passage measure of the polyMesh under <workspace>/constant, from its boundary
    files alone, under its guard: `budget_s`, else the guard its planned work gives it
    (measure_guard). {} when anything is missing or the guard trips - a measurement never loses
    a finished mesh."""
    ws = Path(workspace)
    pm = ws / "constant" / "polyMesh"
    if not (pm / "owner").exists():
        return {}
    work = measure_guard(pm)
    if budget_s is None:
        budget_s = float(work.guard_seconds)
    try:
        return _bounded(_measure_polymesh, pm, budget_s=float(budget_s))
    except MeasureOverdue:
        # PLANNED WORK (the mesh's boundary faces, MAX_MEASURE_POINTS chords); the clock is its
        # guard, set from that work (measure_guard). The measure is read beside a mesh checkMesh
        # has already measured, so a trip here never throws that mesh away (docs/RULES.md
        # TIME-8): the mesh goes on to its checks without the measure, and the trip is recorded
        # as one that kept the mesh - never a replay that measures the same mesh on the same
        # machine, trips again, and ends a valid mesh as "ran out of time".
        logger.warning("passage measure ran past its %.0f s guard - the mesh is checked without "
                       "it (TIME-8)", budget_s)
        from meshpipeline.contracts.work_limits import TIME_KEEP_VALID
        from meshpipeline.engines.determinism import note_guard_trip
        planned = work.as_dict()
        note_guard_trip("passage.measure", rule=TIME_KEEP_VALID, guard_s=float(budget_s),
                        amount=planned.get("amount"), unit=planned.get("unit"),
                        planned_s=planned.get("planned_s"),
                        kept="the mesh, checked without the passage measure")
        return {}
    except Exception:  # noqa: BLE001 - evidence, not a verdict
        logger.warning("passage measure of the polyMesh failed", exc_info=True)
        return {}


def passage_of_stls(paths, *, interior_point=None, cap_paths=(), port_centroids=()) -> dict:
    """The radius statistics of the staged WALL (open at the ports) BEFORE meshing, for sizing
    (passage_field_of_stls says how the field is read). {} when nothing reads."""
    field = passage_field_of_stls(paths, interior_point=interior_point, cap_paths=cap_paths,
                                  port_centroids=port_centroids)
    if field is None:
        return {}
    return radius_stats(field[2])


#: The staged wall is read at points no farther apart than this fraction of the part's diagonal.
#: A CAD tessellation puts no point inside a flat face and none along a straight pipe - only at
#: the face's edges, where the normal leans 45 degrees into a corner and the chord reads a
#: glance - so a rectangular duct read its LONG side everywhere (bend_elbow_003: 200 points, all
#: 192 mm on a 140 x 384 mm duct) and a narrow branch had readings at its two ends only.
FIELD_EDGE_FRACTION = 1.0 / 150.0

#: The sizing field is read at no more points than this: a chord per point, about a millisecond
#: each - 20,000 read the Fluent aorta's 31,000-point wall in under 20 s (the gate's measure of a
#: finished mesh keeps MAX_MEASURE_POINTS).
FIELD_MAX_POINTS = 20_000


def point_areas(points, faces) -> np.ndarray:
    """The wall area each point stands for: a third of every triangle it belongs to."""
    p = np.asarray(points, dtype=float)
    f = np.asarray(faces, dtype=np.int64)
    a = 0.5 * np.linalg.norm(np.cross(p[f[:, 1]] - p[f[:, 0]], p[f[:, 2]] - p[f[:, 0]]), axis=1)
    return np.bincount(f.ravel(), weights=np.repeat(a / 3.0, 3), minlength=len(p))


def weighted_percentile(values, weights, q: float) -> float:
    """The q-th percentile of values, each counted by its weight."""
    v = np.asarray(values, dtype=float)
    w = np.asarray(weights, dtype=float)
    order = np.argsort(v)
    c = np.cumsum(w[order])
    if c[-1] <= 0.0:
        return float(np.percentile(v, q))
    return float(v[order][min(len(v) - 1, int(np.searchsorted(c, q / 100.0 * c[-1])))])


#: INT-tmp44 (placeholder id), A CLEARANCE IS NOT THE PASSAGE. The main passage is the one half the fluid lies in: the
#: median of the passage reading weighted by each wall point's area times its reading (the fluid that wall bounds). By
#: wall area alone a small axial fan's passage was a clearance: half its wall is the 0.03-0.3 mm sleeve between its
#: rotor's rim and its frame (area median 0.22 mm), while the fluid lies in the 11 mm annulus between hub and frame
#: (fluid median 5.4 mm). Weighted by the fluid, the sleeve holds under 4% of it.
CLEARANCE_RULE = "INT-tmp44"
MAIN_FLUID_PERCENTILE = 50.0
#: a wall point is in a clearance when its passage is narrower than this share of the main passage (a twentieth: the
#: fan's 0.03-0.27 mm gaps against its 5.4 mm passage; a 12 mm side passage of a 145 mm chamber is far over it)
CLEARANCE_SHARE = 0.05
#: ...and only while all of them together bound at most this share of the fluid: gaps that hold more of it (a tube
#: bank, a fin stack) are the flow's way through, sized as passages
CLEARANCE_FLUID_MAX = 0.1
#: clearance points closer than the main passage's half-width (or this many times the field's own spacing) are one
#: place: counted on cubes of that size, joined face, edge or corner (a rotor's rim sleeve read point by point made
#: 408 "places" at three spacings)
CLEARANCE_PLACE_SPACINGS = 3.0


def clearance_split(radius, areas) -> dict | None:
    """INT-tmp44: the main passage and the clearances far narrower than it, from a passage reading per wall point
    (`radius`, any length unit: half-widths or widths alike - only ratios are read) and the wall area each stands for.
    {"main", "under" (the clearance bound: CLEARANCE_SHARE of the main), "mask" (the clearance points), "wall_share",
    "fluid_share", "narrowest"} in the reading's own unit; None when no point is a clearance, or when the narrow points
    hold more than CLEARANCE_FLUID_MAX of the fluid (then they are passages)."""
    r = np.asarray(radius, dtype=float)
    a = np.asarray(areas, dtype=float)
    if len(r) != len(a) or len(r) < 2:
        return None
    ok = np.isfinite(r) & (r > 0.0) & np.isfinite(a) & (a > 0.0)
    if int(ok.sum()) < 2:
        return None
    w = np.where(ok, a * np.where(ok, r, 0.0), 0.0)
    main = weighted_percentile(r[ok], w[ok], MAIN_FLUID_PERCENTILE)
    under = CLEARANCE_SHARE * main
    mask = ok & (r < under)
    if not mask.any():
        return None
    fluid = float(w[mask].sum() / max(float(w.sum()), 1e-300))
    if fluid > CLEARANCE_FLUID_MAX:
        return None
    return {"rule": CLEARANCE_RULE, "main": float(main), "under": float(under), "mask": mask,
            "wall_share": float(a[mask].sum() / max(float(a[ok].sum()), 1e-300)), "fluid_share": fluid,
            "narrowest": float(r[mask].min())}


def clearance_places(points, mask, main: float) -> int:
    """INT-tmp44: how many places the clearance points (`mask`) make: their cubes - the main passage's half-width
    `main` on a side, never under CLEARANCE_PLACE_SPACINGS of the field's own spacing - joined face, edge or corner."""
    from scipy import ndimage
    from scipy.spatial import cKDTree
    P = np.asarray(points, dtype=float)
    m = np.asarray(mask, dtype=bool)
    Q = P[m]
    if len(Q) < 2:
        return int(len(Q))
    spacing = float(np.median(cKDTree(P).query(P, k=2)[0][:, 1]))
    cube = max(CLEARANCE_PLACE_SPACINGS * spacing, float(main), 1e-12)
    ijk = np.floor((Q - Q.min(axis=0)) / cube).astype(np.int64)
    occupied = np.zeros(tuple(ijk.max(axis=0) + 1), dtype=bool)
    occupied[tuple(ijk.T)] = True
    return int(ndimage.label(occupied, structure=np.ones((3, 3, 3)))[1])


#: CFDREQ-58: a narrow passage counts only where its gap is the fluid the mesh fills
FLUID_GAP_RULE = "CFDREQ-58"
#: the cubes of the fluid map (cad/inside_space.Grid): about 1 mm on a 200 mm part
FLUID_MAP_CELLS = 3_000_000
#: how far round a wall point (in cubes) its fluid is looked for: the raster marks a wall one to two cubes thick
FLUID_MAP_REACH = 2


class FluidMap:
    """CFDREQ-58: the space round a staged internal wall, in cubes (cad/inside_space's grid and raster): the wall and
    the port caps are the cubes they pass through, the rest is split into connected spaces - the FLUID the mesh fills
    (the one holding the staging's proven seed), the METAL of a hollow part (inside the part's own skin by ray parity,
    `hollow`), and every other space (the open air round the part, a bolt hole the staging sealed into the wall).
    `ok` is False when the seed cannot be placed or its space reaches the grid's edge (a leak: the map then tells
    nothing, and nothing is dropped)."""

    def __init__(self, wall_tris: np.ndarray, cap_tris: np.ndarray | None, seed, *, hollow: bool,
                 cells: int = FLUID_MAP_CELLS):
        from scipy import ndimage

        from meshpipeline.cad.inside_space import Grid, raster
        W = np.asarray(wall_tris, dtype=float).reshape(-1, 3, 3)
        T = W if cap_tris is None or not len(cap_tris) else np.concatenate(
            [W, np.asarray(cap_tris, dtype=float).reshape(-1, 3, 3)])
        V = T.reshape(-1, 3)
        self.grid = g = Grid.around(V.min(axis=0), V.max(axis=0), cells=cells)
        wall = np.zeros(g.n, dtype=bool)
        wall[raster(T, g)] = True
        self.labels, _n = ndimage.label(~wall.reshape(g.shape))
        self.fluid = 0
        self.ok = False
        self._hollow = bool(hollow)
        self._metal: dict[int, bool] = {}
        self._wall_rays: _RayCaster | None = None
        self._wall_tris = W
        if seed is None:
            return
        q = np.asarray(g.index(np.asarray(seed, dtype=float)))
        lab = int(self.labels[tuple(q)])
        if lab == 0:
            # the seed's cube is a wall cube: the nearest free cube round it
            lab = next((int(v) for v in self._around(q[None, :], 2)[0] if v), 0)
        border = set(np.unique(np.concatenate([self.labels[[0, -1], :, :].ravel(), self.labels[:, [0, -1], :].ravel(),
                                               self.labels[:, :, [0, -1]].ravel()])).tolist())
        self.fluid = lab
        self.ok = lab != 0 and lab not in border

    def _around(self, q: np.ndarray, reach: int) -> np.ndarray:
        """The labels of the cubes within `reach` (Chebyshev) of each cube q (n, 3): (n, (2 reach + 1)^3)."""
        r = np.arange(-reach, reach + 1)
        off = np.stack(np.meshgrid(r, r, r, indexing="ij"), axis=-1).reshape(-1, 3)
        shape = np.asarray(self.labels.shape)
        c = np.clip(q[:, None, :] + off[None, :, :], 0, shape - 1)
        return self.labels[c[..., 0], c[..., 1], c[..., 2]]

    def cubes(self, p: np.ndarray) -> np.ndarray:
        return np.clip(np.floor((np.asarray(p, dtype=float) - self.grid.origin) / self.grid.h).astype(np.int64), 0,
                       np.asarray(self.labels.shape) - 1)

    def metal(self, lab: int) -> bool:
        """Whether the space `lab` is the part's metal (hollow wall only): one cube of it, by ray parity."""
        lab = int(lab)
        if not self._hollow or lab in (0, self.fluid):
            return False
        if lab not in self._metal:
            idx = np.argwhere(self.labels == lab)
            p = self.grid.centre(idx[len(idx) // 2])
            if self._wall_rays is None:
                span = float(np.linalg.norm(np.ptp(self._wall_tris.reshape(-1, 3), axis=0))) or 1.0
                self._wall_rays = _RayCaster(self._wall_tris, 4.0 * span)
            self._metal[lab] = bool(self._wall_rays.inside(p))
        return self._metal[lab]

    def wetted(self, p: np.ndarray) -> np.ndarray:
        """Per point: False where the space round it holds no fluid but some space that is neither the fluid nor the
        metal (the open air, a sealed bolt hole) - a face the mesh's fluid never touches. A point with only wall and
        metal round it (a slot thinner than the cubes) is kept: the map cannot see into it."""
        L = self._around(self.cubes(p), FLUID_MAP_REACH)
        has_fluid = (L == self.fluid).any(axis=1)
        foreign = np.zeros(len(L), dtype=bool)
        for lab in np.unique(L):
            if lab in (0, self.fluid) or self.metal(int(lab)):
                continue
            foreign |= (L == lab).any(axis=1)
        return has_fluid | ~foreign

    def fluid_side(self, p: np.ndarray) -> np.ndarray:
        """Per point, the mean offset (in cubes) towards the fluid cubes round it; zero where there are none."""
        reach = FLUID_MAP_REACH
        r = np.arange(-reach, reach + 1)
        off = np.stack(np.meshgrid(r, r, r, indexing="ij"), axis=-1).reshape(-1, 3).astype(float)
        L = self._around(self.cubes(p), reach)
        m = (L == self.fluid).astype(float)
        return (m @ off) / np.maximum(m.sum(axis=1, keepdims=True), 1.0)

    def orient(self, pts: np.ndarray, faces: np.ndarray) -> np.ndarray:
        """CFDREQ-58: the faces wound with their normals OUT of the fluid, piece by piece (pieces = faces joined by a
        shared point), each piece by where the fluid cubes round its faces lie (area-weighted) - so every chord the
        radius field casts runs INTO the fluid and reads the passage, never the metal's thickness (a 0.24 mm cup wall
        read as a 0.24 mm passage, 00305605). A piece with no fluid round it is turned so its normals point into the
        metal (ray parity), else left as it is."""
        from scipy.sparse import coo_matrix
        from scipy.sparse.csgraph import connected_components
        pts = np.asarray(pts, dtype=float)
        f = np.asarray(faces, dtype=np.int64).copy()
        nf = len(f)
        if not nf:
            return f
        rows = np.repeat(np.arange(nf), 3)
        g = coo_matrix((np.ones(3 * nf), (rows, f.ravel())), shape=(nf, len(pts))).tocsr()
        _n, piece = connected_components(g @ g.T, directed=False)
        tri = pts[f]
        cr = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        lean = np.einsum("ij,ij->i", cr, self.fluid_side(tri.mean(axis=1)))     # area-weighted
        flip = np.zeros(nf, dtype=bool)
        for k in np.unique(piece):
            idx = piece == k
            s = float(lean[idx].sum())
            if s > 0.0:
                flip |= idx
            elif s == 0.0 and self._hollow:
                i = np.flatnonzero(idx)[int(np.argmax(np.linalg.norm(cr[idx], axis=1)))]
                n = cr[i] / (np.linalg.norm(cr[i]) or 1.0)
                c = tri[i].mean(axis=0)
                e = 1e-3 * float(np.sqrt(0.5 * np.linalg.norm(cr[i])))
                if self._wall_rays is None:
                    span = float(np.linalg.norm(np.ptp(self._wall_tris.reshape(-1, 3), axis=0))) or 1.0
                    self._wall_rays = _RayCaster(self._wall_tris, 4.0 * span)
                if not self._wall_rays.inside(c + e * n):
                    flip |= idx
        f[flip] = f[flip][:, [0, 2, 1]]
        return f


def _point_normals(pts: np.ndarray, faces: np.ndarray) -> np.ndarray:
    fn = np.cross(pts[faces[:, 1]] - pts[faces[:, 0]], pts[faces[:, 2]] - pts[faces[:, 0]])
    pn = np.zeros_like(pts)
    for k in range(3):
        np.add.at(pn, faces[:, k], fn)
    return pn / np.maximum(np.linalg.norm(pn, axis=1, keepdims=True), 1e-300)


def _compact(pts: np.ndarray, faces: np.ndarray, keep_faces: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    f = faces[keep_faces]
    used = np.unique(f)
    new = np.full(len(pts), -1, dtype=np.int64)
    new[used] = np.arange(len(used))
    return pts[used], new[f]


def passage_field_of_stls(paths, *, interior_point=None, cap_paths=(), port_centroids=(),
                          max_points: int = FIELD_MAX_POINTS, hollow_wall: bool = True,
                          read_sharp_edges: bool = False, fluid_seed=None):
    """(points, faces, radius at each point) of the staged WALL (open at the ports) BEFORE
    meshing, read the way VMTK's staging reads them (a ray leaving through a port borrows its
    neighbour). The chords are oriented from a point deep in the cavity found from the port
    centroids (interior_from_ports); the tessellation's own interior point is NOT trusted - for a
    hollow wall solid it sits inside the wall material, a wall thickness off the cavity surface,
    and the orientation vote from there is a coin toss (production read a 6 mm radius on a 173 mm
    bore and cartesianMesh was killed at 1 mm cells). The staged caps do not stitch to the wall
    rim exactly, so a merged 'closed' surface is only the last resort.

    The wall is read at points FIELD_EDGE_FRACTION of the diagonal apart at most (long edges are
    halved, which keeps the shape), and on a decimated copy when it has more than `max_points`
    points (a scanned vessel), so the field covers every passage at a bounded cost. The points
    returned are the ones read. None when nothing reads.

    `hollow_wall`: whether the wall is a hollow part's METAL skin (bore, outer skin and flange
    faces), so only the cavity's own skin is read (cavity_skin). A wall that is the fluid's own
    boundary - a fluid domain, or a surface staged from its fluid side - is read whole: split at
    its sharp edges and kept where it touches a port, a heat exchanger's shell side lost its shell,
    its 19 tubes and its baffles, and read the 60 mm nozzle pipes everywhere.

    `read_sharp_edges`: also read each face meeting a sharp edge along its own normal
    (radius_field.local_radius) - the only reading a SHORT narrow passage gets. An orifice plate's
    bore carries vertices on its two rims alone, each on a 90-degree edge, so without it
    venturi_orifice_007's 26 mm orifice read as its 53 mm pipe at every point and was sized for
    the pipe (2026-10-18)."""
    import pyvista as pv

    from meshpipeline.engines.vmtk.lumen_staging import local_radius
    from meshpipeline.engines.vmtk.rims import _halve_long_edges
    try:
        parts = [pv.read(str(p)) for p in paths if Path(p).exists()]
        if not parts:
            return None
        merged = parts[0].merge(parts[1:]) if len(parts) > 1 else parts[0]
        pts, faces = _triangles(merged.extract_surface())
        caps = [pv.read(str(p)) for p in cap_paths if Path(p).exists()]
        cap_pts = (np.concatenate([np.asarray(c.points, dtype=float) for c in caps])
                   if caps else np.zeros((0, 3)))
        oriented = False
        fmap = None
        if fluid_seed is not None:
            # CFDREQ-58: the space round the wall, to read only the faces the mesh's fluid touches (below)
            try:
                cap_tris = [cp[cf_] for cp, cf_ in (_triangles(c) for c in caps)]
                fmap = FluidMap(pts[faces], np.concatenate(cap_tris) if cap_tris else None, fluid_seed,
                                hollow=hollow_wall)
                if not fmap.ok:
                    logger.info("passage (%s): the fluid could not be mapped round the wall (no seed, or it "
                                "leaks) - read as before", FLUID_GAP_RULE)
                    fmap = None
            except Exception:  # noqa: BLE001 - the reading as before
                logger.warning("passage (%s): fluid map failed - read as before", FLUID_GAP_RULE, exc_info=True)
                fmap = None
        if caps and hollow_wall:
            pts, faces = cavity_skin(pts, faces, caps)
        if fmap is not None and len(faces):
            wet = fmap.wetted(pts[faces].mean(axis=1))
            if 4 <= int(wet.sum()) < len(faces):
                logger.info("passage (%s): %d of %d wall faces border no fluid the mesh fills (a sealed bolt hole, "
                            "the outer skin) - not read as passages", FLUID_GAP_RULE, int((~wet).sum()), len(faces))
                pts, faces = _compact(pts, faces, wet)
        deep = interior_from_ports(pts, cap_pts, list(port_centroids)) if len(port_centroids) else None
        if deep is None and interior_point is not None:
            deep = np.asarray(interior_point, dtype=float)
        b = np.asarray(merged.bounds, dtype=float)
        diag = float(np.linalg.norm(b[1::2] - b[0::2]))
        if deep is None:
            surf = pv.PolyData(pts, np.hstack([np.full((len(faces), 1), 3, dtype=np.int64),
                                               faces]).ravel())
            deep = inside_point(surf)
            if deep is None:
                return None
        elif fmap is not None or (not hollow_wall and caps):
            # the fluid's own boundary, closed by its caps - or (CFDREQ-58) any wall the fluid map reads: turned by
            # where the fluid is, once the wall has its final points (below)
            oriented = True
        elif len(port_centroids):
            pts, faces = orient_wall_faces(pts, faces, list(port_centroids))
        if len(pts) > max_points:
            surf = pv.PolyData(pts, np.hstack([np.full((len(faces), 1), 3, dtype=np.int64),
                                               faces]).ravel())
            coarse = surf.decimate(1.0 - max_points / float(len(pts))).clean()
            cf = np.asarray(coarse.faces).reshape(-1, 4)[:, 1:]
            if len(cf) >= 4:
                pts, faces = np.asarray(coarse.points, dtype=float), cf
        else:
            # no edge longer than the field spacing - nor so many points that the read runs
            # long: halving a CAD pipe's end-to-end slivers multiplies points far past the
            # area's share (a 48-point cylinder came back with 210,000 at 1/150 of its length,
            # and the chords took 8 minutes), so the spacing widens until the count fits
            area = float(point_areas(pts, faces).sum())
            h = max(diag * FIELD_EDGE_FRACTION, float(np.sqrt(area / (0.6 * max_points))))
            p0, f0 = np.asarray(pts, dtype=float), np.asarray(faces, dtype=np.int64)
            for _ in range(24):
                pts, faces = _halve_long_edges(p0, f0, h)
                if len(pts) <= max_points:
                    break
                h *= 1.5
        if fmap is not None:
            # CFDREQ-58: every chord runs into the fluid the mesh fills - after the edge halving (see below)
            faces = fmap.orient(pts, faces)
        elif oriented:
            # each piece by where the fluid is, not by the nearest port axis (an obstacle in the
            # flow faces away from it) - after the edge halving, which does not keep the winding
            pts, faces = orient_fluid_boundary(pts, faces, caps)
        r = local_radius(pts, faces, deep, diag * 1e-5, diag / 2.0, oriented=oriented,
                         read_sharp_edges=read_sharp_edges)
        r = np.asarray(r, dtype=float)
        return pts, faces, r
    except Exception:  # noqa: BLE001 - sizing aid, not a verdict
        logger.warning("passage radius of the staged surface failed", exc_info=True)
        return None


#: The wall band is sized for the passage half the wall AREA is at least as narrow as (the
#: median by area); what is narrower than the band can carry is refined locally, level by level
#: (narrow_passage_regions). By area, not by point: a scanned vessel's small branches carry many
#: more points per square millimetre than its trunk. Lower, the band itself cost the cells: on
#: the Fluent aorta, where a fifth of the wall bounds vessels under 1.7 mm in radius, a band at
#: that 20th percentile was a 0.26 mm shell over the whole 19,000 mm^2 wall.
BAND_AREA_PERCENTILE = 50.0


def field_radius_stats(points, faces, radius) -> dict:
    """radius_stats of a passage field, plus `band` (the BAND_AREA_PERCENTILE radius by area)
    and the median by area (the background's yardstick); the narrow end (min, p05) stays by
    point - it is what the resolution floor measures."""
    r = np.asarray(radius, dtype=float)
    out = radius_stats(r)
    if not out:
        return out
    w = point_areas(points, faces)
    ok = r > 0.0
    if w[ok].sum() > 0.0:
        out["band"] = round(weighted_percentile(r[ok], w[ok], BAND_AREA_PERCENTILE), 6)
        out["median"] = round(max(weighted_percentile(r[ok], w[ok], 50.0), out["band"]), 6)
    return out


#: A declared port vouches for the passage within this many port diameters of it: the passage
#: there is never wider than the port the flow crosses (a reading off a hollow part's outer skin,
#: or along a rectangular duct's long side, is corrected by it).
PORT_VOUCH_DIAMETERS = 1.5


def port_corrected_radius(points, radius, ports) -> np.ndarray:
    """The radius field with every point within PORT_VOUCH_DIAMETERS of a declared port held to
    that port's half flow-width. ports: [(centroid in metres, half width in metres)]."""
    pts = np.asarray(points, dtype=float)
    out = np.asarray(radius, dtype=float).copy()
    for c, hw in ports or ():
        if not hw or hw <= 0.0 or c is None:
            continue
        d = np.linalg.norm(pts - np.asarray(c, dtype=float), axis=1)
        near = d < PORT_VOUCH_DIAMETERS * 2.0 * float(hw)
        out[near] = np.minimum(out[near], float(hw))
    return out


def declared_port_widths(intake_patches, openings: dict | None = None) -> list[tuple]:
    """[(centroid in metres, half flow-width in metres)] of every sized declared port: the bound
    opening's measured centroid when there is one, else the declared location."""
    out = []
    for p in intake_patches or []:
        if not isinstance(p, dict) or str(p.get("type") or "") not in ("inlet", "outlet"):
            continue
        hw = declared_port_half_width([p])
        if not hw:
            continue
        rec = (openings or {}).get(str(p.get("name"))) or {}
        c = rec.get("centroid") if isinstance(rec, dict) else None
        if c is None and p.get("near_mm") is not None:
            c = [float(v) / 1000.0 for v in p["near_mm"]]
        if c is not None:
            out.append((tuple(float(v) for v in c), hw))
    return out


#: A wall band at the NARROWEST passage is kept while it costs fewer cells than this (estimated
#: by band_shell_cells); above it, the band is the typical passage and the narrow ones are refined
#: locally. Sized from the narrowest passage everywhere, a part with one passage width meshes
#: as it always did (most of the corpus: 50-430k cells); a multi-scale one - the Fluent aorta
#: (an estimated 3.8 M in the band alone, no mesh in 47 min), manifold_003 (4.6 M cells),
#: manifold_004's wall solid (6.6 M) - is not cut at its smallest passage's cell end to end.
GLOBAL_BAND_MAX_CELLS = 300_000


def band_shell_cells(points, faces, radius, band_radius: float,
                     target: float = PASSAGE_CELLS_ACROSS) -> float:
    """Cells a wall band sized for `band_radius` costs: the wall's area, a band one radius thick
    (thinner where the passage is), at `target` cells across that radius."""
    if not band_radius or band_radius <= 0.0:
        return float("inf")
    a = point_areas(points, faces)
    cell = 2.0 * float(band_radius) / float(target)
    depth = np.minimum(1.1 * float(band_radius), np.asarray(radius, dtype=float))
    return float((a * depth).sum()) / cell ** 3


def lid_hydraulic_diameter(path) -> float | None:
    """The hydraulic diameter of a staged port lid, 4 x area / perimeter, in its file's unit:
    the bore of a round lid, twice the gap of an annulus (an annular port with a centre body),
    the right width of a slot or a rectangle - where the area-equivalent diameter read an
    annulus as its 151 mm bore while the flow crosses a 13.2 mm gap (annular_001: 3 cells across
    the gap, 2026-10-04). The perimeter is the lid's free boundary once coincident points are
    merged. None when the lid cannot be read or its boundary is not a few closed loops."""
    import pyvista as pv
    try:
        lid = pv.read(str(path)).extract_surface().triangulate()
        if lid.n_cells == 0:
            return None
        area = float(lid.area)
        span = float(np.linalg.norm(np.asarray(lid.bounds[1::2]) - np.asarray(lid.bounds[0::2])))
        lid = lid.clean(tolerance=1e-6 * max(span, 1e-12), absolute=True)
        edges = lid.extract_feature_edges(boundary_edges=True, feature_edges=False,
                                          manifold_edges=False, non_manifold_edges=False)
        if edges.n_cells == 0:
            return None
        e = np.asarray(edges.lines).reshape(-1, 3)[:, 1:]
        p = np.asarray(edges.points, dtype=float)
        perimeter = float(np.linalg.norm(p[e[:, 1]] - p[e[:, 0]], axis=1).sum())
    except Exception:  # noqa: BLE001 - a sizing aid; the caller keeps its own yardstick
        logger.warning("hydraulic diameter of %s could not be read", path, exc_info=True)
        return None
    if area <= 0.0 or perimeter <= 0.0:
        return None
    dh = 4.0 * area / perimeter
    d_eq = 2.0 * float(np.sqrt(area / np.pi))
    # never wider than the circle of the same area (a circle is the widest); far narrower than
    # any real slot means the boundary is a soup of unjoined triangles, not the lid's outline
    return dh if 0.02 * d_eq <= dh <= 1.0001 * d_eq else None


def lid_hydraulic_diameters(srcs: dict, wall_key: str) -> dict:
    """{port name: hydraulic diameter} of every staged lid that reads (lid_hydraulic_diameter)."""
    out = {}
    for name, v in (srcs or {}).items():
        if name == wall_key:
            continue
        paths = v if isinstance(v, list) else [v]
        if len(paths) != 1:
            continue
        dh = lid_hydraulic_diameter(paths[0])
        if dh:
            out[str(name)] = dh
    return out


def at_field_spacing(points, faces, diag: float, max_points: int = FIELD_MAX_POINTS):
    """(points, faces) with no edge longer than the field spacing (FIELD_EDGE_FRACTION of `diag`), the spacing widened
    until the count fits `max_points` - the staged field's own spacing, for any other wall read the same way."""
    from meshpipeline.engines.vmtk.rims import _halve_long_edges
    p0, f0 = np.asarray(points, dtype=float), np.asarray(faces, dtype=np.int64)
    h = max(float(diag) * FIELD_EDGE_FRACTION, float(np.sqrt(point_areas(p0, f0).sum() / (0.6 * max_points))))
    pts, fs = p0, f0
    for _ in range(24):
        pts, fs = _halve_long_edges(p0, f0, h)
        if len(pts) <= max_points:
            break
        h *= 1.5
    return np.asarray(pts, dtype=float), np.asarray(fs, dtype=np.int64)


def staged_passage_field(t: dict, srcs: dict, wall_key: str, declaration, *,
                         corrected: bool = True, field=None, read_sharp_edges: bool = False,
                         fluid_seed=None):
    """(points, faces, radius) of an internal-flow staging's cavity wall - the record
    tessellate_internal returns (`openings` with their centroids) and its surfaces by patch
    (`srcs`: the wall under `wall_key`, the port caps the rest) - with the radius held near each
    declared port to that port's half flow-width (port_corrected_radius) unless `corrected` is
    False. A `field` already read (uncorrected) is corrected rather than read again. None when
    the wall cannot be read. `read_sharp_edges` as in passage_field_of_stls."""
    openings = t.get("openings") or {}
    if field is None:
        wall_src = srcs.get(wall_key) or []
        wall_paths = wall_src if isinstance(wall_src, list) else [wall_src]
        cap_paths = [p for k, v in srcs.items() if k != wall_key
                     for p in (v if isinstance(v, list) else [v])]
        centroids = [o.get("centroid") for o in openings.values()
                     if isinstance(o, dict) and o.get("centroid")]
        # a record that does not say is read as a hollow wall, as before
        field = passage_field_of_stls(wall_paths, cap_paths=cap_paths, port_centroids=centroids,
                                      hollow_wall=not t.get("wall_bounds_fluid"),
                                      read_sharp_edges=read_sharp_edges, fluid_seed=fluid_seed)
    if field is None:
        return None
    pts, faces, r = field
    if t.get("passage_wall"):
        # CFDREQ-57: a wall the inside wrap built (INS-54) reads its passages on the PART's own faces
        r = wrapped_wall_radius(pts, r, str(t["passage_wall"]))
    if not corrected:
        return pts, faces, r
    return pts, faces, port_corrected_radius(pts, r, declared_port_widths(declaration, openings))


#: CFDREQ-57: the passages of a wrapped fluid wall, read once per part (by its passage wall's path and size)
_PART_FIELDS: dict[tuple[str, int], tuple[np.ndarray, np.ndarray] | None] = {}
PART_FIELD_RULE = "CFDREQ-57"
#: the part's own inside faces under an inside-wrapped wall, beside the case (cad/alpha_wrap/inside_stage)
PART_WALL_FILE = "passage_wall.stl"


def part_passage_field(path: str) -> tuple[np.ndarray, np.ndarray] | None:
    """CFDREQ-57: (points, radius) of the passages read on the part's own inside faces (the inside wrap's
    passage_wall.stl: the faces its skin lies along, wound out of the fluid, no lids) - read as the fluid solid's
    field is (bodyfit internal.solid_passage_field): edges halved to the field's spacing, chords along each face's
    own winding, the sharp edges read along both faces. None when it cannot be read."""
    p = Path(path)
    try:
        key = (str(p), p.stat().st_size)
    except OSError:
        return None
    if key in _PART_FIELDS:
        return _PART_FIELDS[key]
    out = None
    try:
        from meshpipeline.cad.alpha_wrap.mesh_ops import read_wall
        from meshpipeline.engines.radius_field import local_radius
        V, F = read_wall(p)
        if len(F) >= 4:
            diag = float(np.linalg.norm(np.ptp(V, axis=0)))
            pts, fs = at_field_spacing(V, F, diag)
            r = local_radius(pts, fs, None, diag * 1e-5, diag / 2.0, oriented=True, read_sharp_edges=True)
            out = (np.asarray(pts, float), np.asarray(r, float))
    except Exception:  # noqa: BLE001 - the wall's own reading stands
        logger.debug("passage: the part's own field was not read", exc_info=True)
        out = None
    if len(_PART_FIELDS) >= 4:
        _PART_FIELDS.pop(next(iter(_PART_FIELDS)))
    _PART_FIELDS[key] = out
    return out


def wrapped_wall_radius(pts, r, path: str) -> np.ndarray:
    """CFDREQ-57: the radius at each point of a wrapped fluid wall - the part's own reading at the nearest of its
    points. The wrap rounds every inside corner by about its size, and read on the skin those rounds look like
    passages a millimetre wide (lab: a 30 mm chamber read 0.5 mm on 65% of its wall; the plans asked millions of
    cells); read on the part, a corner is a corner, as on the fluid built from the CAD. The wall's own reading when
    the part's cannot be read."""
    field = part_passage_field(path)
    if field is None or not len(field[0]) or not len(pts):
        return np.asarray(r, float)
    from scipy.spatial import cKDTree
    _d, j = cKDTree(field[0]).query(np.asarray(pts, float))
    logger.info("passage (%s): the wrapped wall's passages read on the part's own faces", PART_FIELD_RULE)
    return np.asarray(field[1], float)[j]


class NarrowRegions(list):
    """Refinement boxes for narrow passages; `note` says what a budget left out."""

    note: str = ""


#: A wall point is in a narrow passage when the planned wall cell puts fewer than this many
#: cells across it: the floor, with half a cell to spare for a reading's noise.
NARROW_DETECT_CELLS = PASSAGE_FLOOR_CELLS + 0.5


def narrow_passage_regions(points, radius, *, cell_m: float, areas=None,
                           target: float = PASSAGE_CELLS_ACROSS,
                           detect: float = NARROW_DETECT_CELLS, max_level_bump: int = 4,
                           max_regions: int = 128,
                           budget_cells: float | None = None, whole_box: bool = False) -> NarrowRegions:
    """Boxes around the walls of passages too NARROW for the planned wall cell (fewer than
    `detect` cells across), each with the cell that puts `target` across its narrowest point
    (`cell_needed_m`) and the octree level bump over cell_m that reaches it (`level_bump`,
    `cell_m`).

    The wall cell of a mesh is one number; the passage is not. Sized from the inlet (snappy) or
    the typical passage (cfMesh), the branches of an aorta or a manifold came in under the
    12-across floor; sized from the narrowest passage everywhere, the Fluent aorta's 20 mm trunk
    was cut at its 3 mm branches' cell and cfMesh made no mesh in 47 minutes. So the cell is held
    where the passage is narrow, and only there - the same local treatment cad/thin_features
    gives thin plates: the narrow wall points are sorted by the level they need (one octree
    level per halving of the cell), each level's points binned into compact groups (a few cells,
    or a few radii, across), and each group boxed out to its passage (padded by its widest
    radius). Where boxes overlap, the finer level wins in both meshers. More than `max_regions`
    groups coarsen the bins.

    With a `budget_cells`, the extra levels are lowered while the boxes' cost exceeds it, and if
    even +1 does not fit, the cheapest boxes that fit are kept (and `note` says so). The cost is
    the fluid a box refines at its cell: with the wall `areas` of the points, the passage their
    wall bounds (area x radius, a tube's volume twice over); without, the box's whole volume.
    `whole_box` costs every box at its whole volume whatever the areas say: what a mesher that refines
    every cell inside a box (cfMesh's objectRefinements) makes there (gap_sizing.box_cost), so a budget
    held here holds the plan that prices the boxes the same way (PLAN-cfd-8)."""
    pts = np.asarray(points, dtype=float)
    r = np.asarray(radius, dtype=float)
    out = NarrowRegions()
    if not (cell_m and cell_m > 0.0) or len(pts) == 0 or len(r) != len(pts):
        return out
    narrow = np.isfinite(r) & (r > 0.0) & (2.0 * r / float(cell_m) < float(detect))
    if not narrow.any():
        return out
    where_narrow = np.flatnonzero(narrow)
    P, R = pts[narrow], r[narrow]
    A = (np.asarray(areas, dtype=float)[narrow]
         if areas is not None and len(areas) == len(pts) else None)
    need = 2.0 * R / float(target)
    # a spot DETECTED narrow that the planned cell already puts `target` across (detect above
    # target: engines/gap_sizing asks what fewer cells across would cost) needs no level at all
    keep = float(cell_m) > need * (1.0 + 1e-9)
    if not keep.all():
        where_narrow = where_narrow[keep]
        P, R, need = P[keep], R[keep], need[keep]
        A = A[keep] if A is not None else None
        if not len(R):
            return out
    level = np.clip(np.ceil(np.log2(np.maximum(float(cell_m) / need, 1.0)) - 1e-9), 1,
                    int(max_level_bump)).astype(np.int64)
    classes = sorted(set(level.tolist()))
    base_bin = {b: max(3.0 * float(cell_m) / (2 ** b), 8.0 * float(R[level == b].min()))
                for b in classes}
    scale = 1.0
    groups: list[tuple[int, np.ndarray]] = []
    for _ in range(40):
        groups = []
        for b in classes:
            sel = np.flatnonzero(level == b)
            keys = np.floor(P[sel] / (base_bin[b] * scale)).astype(np.int64)
            _, lab = np.unique(keys, axis=0, return_inverse=True)
            lab = np.asarray(lab).ravel()
            groups += [(b, sel[lab == g]) for g in range(int(lab.max()) + 1)]
        if len(groups) <= max_regions:
            break
        scale *= 1.5
    boxes = []
    for b, idx in groups:
        if not len(idx):
            continue
        rg = R[idx]
        lo = P[idx].min(axis=0) - float(rg.max())
        hi = P[idx].max(axis=0) + float(rg.max())
        rmin = float(rg.min())
        box_volume = float(np.prod(np.maximum(hi - lo, 0.0)))
        fluid = (min(box_volume, float((A[idx] * rg).sum())) if A is not None else box_volume)
        boxes.append({"min": lo.tolist(), "max": hi.tolist(), "radius_m": rmin,
                      "radius_max_m": float(rg.max()),
                      "cell_needed_m": 2.0 * rmin / float(target), "level_bump": int(b),
                      "n_points": int(len(idx)), "volume_m3": fluid,
                      # the passage the points bound, as a tube holds it (area x r / 2): what
                      # engines/gap_sizing costs a box at, where the budget held here keeps the
                      # cautious twice-over figure above
                      "fluid_m3": (min(box_volume, 0.5 * float((A[idx] * rg).sum()))
                                   if A is not None else box_volume),
                      # which of the given points the box was drawn round (their wall can be
                      # refined by distance instead of by the whole box: engines/gap_sizing)
                      "point_ids": where_narrow[idx]})

    def _vol(b) -> float:
        if whole_box:
            return float(np.prod(np.maximum(np.asarray(b["max"]) - np.asarray(b["min"]), 0.0)))
        return float(b["volume_m3"])

    def _cost(bs) -> float:
        return sum(_vol(b) / (float(cell_m) / (2 ** b["level_bump"])) ** 3 for b in bs)

    note = ""
    if budget_cells is not None and budget_cells > 0 and boxes:
        while _cost(boxes) > float(budget_cells) and max(b["level_bump"] for b in boxes) > 1:
            top = max(b["level_bump"] for b in boxes)
            for b in boxes:
                if b["level_bump"] == top:
                    b["level_bump"] -= 1
            note = "refinement held back by the cell budget"
        if _cost(boxes) > float(budget_cells):
            kept, spent = [], 0.0
            for b in sorted(boxes, key=_vol):
                c = _cost([b])
                if spent + c <= float(budget_cells):
                    kept.append(b)
                    spent += c
            note = (f"{len(boxes) - len(kept)} of {len(boxes)} narrow region(s) not refined: "
                    "the cell budget does not cover them")
            boxes = kept
    for b in boxes:
        b["cell_m"] = float(cell_m) / (2 ** b["level_bump"])
        # never finer than its level reaches (a level held back by the budget, or the deepest
        # level allowed): what cfMesh is asked for is what the octree can afford
        b["cell_needed_m"] = max(b["cell_needed_m"], b["cell_m"])
    out.extend(boxes)
    out.note = note
    return out


__all__ = ["TYPICAL_VOUCH_RULE", "typical_passage_vouched", "MAX_MEASURE_POINTS", "PASSAGE_CEILING_CELLS", "PASSAGE_CELLS_ACROSS",
           "PASSAGE_FLOOR_CELLS", "PASSAGE_MEASURE_BUDGET_S", "PASSAGE_MEASURE_CEILING_S",
           "PASSAGE_MEASURE_FACES_PER_S", "MeasureOverdue", "NarrowRegions",
           "boundary_of_polymesh", "boundary_triangles_of_polymesh",
           "declared_port_half_width", "declared_port_widths", "field_radius_stats",
           "narrow_passage_regions", "passage_field_of_stls", "point_areas",
           "port_corrected_radius", "staged_passage_field", "weighted_percentile",
           "FIELD_MAX_POINTS", "CLEARANCE_RULE", "clearance_places", "clearance_split",
           "cavity_skin", "choose_passage_radius", "orient_fluid_boundary", "inside_point", "interior_from_ports",
           "mean_edge", "measure_deadline", "measure_guard", "measure_passage", "orient_wall_faces",
           "passage_of_polymesh", "polygon_edges", "triangle_edges",
           "passage_of_stls", "passage_of_surface", "plausible_radius", "port_radius_stats",
           "radius_stats", "size_caps", "under_floor_regions", "vouched_by_ports",
           "UNDER_FLOOR_MAX_REGIONS"]
