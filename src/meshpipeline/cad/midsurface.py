# Responsibility: Extract a thin-walled part's MID-SURFACE from its B-rep: each even wall pair's mid-face (the
# overlap of the two faces each offset half the wall inward), each mid-face extended to meet the mid-face it
# runs into at a junction (T, L, cross), all of them sewn into one connected surface per body - and the
# checks that it is faithful (half the wall from both faces, every face accounted for, no open edge inside the
# material). With the record of which body is a shell, which is solid and which is mixed.
# Boundaries: geometry only, deterministic, no model call, no persistence beyond the files it is asked to
# write. It meshes nothing (the shell mesher reads its surface and record). OpenCASCADE throughout: offsets
# (BRepOffsetAPI_MakeOffsetShape, simple mode), Booleans and the general fuse (BOPAlgo_Builder), one thread.
# Collaborates with: cad/shell_pairs.py (the pairs and the face roles), cad/fea_measure.py (the labelled
# surface, Face_k order, face radii), cad/fea_assembly.py (Part_k_Face_j names), docs/design/shell/README.md.
"""THE SHELL RECORD (shell.json) AND THE MID-SURFACE (midsurface.brep).

    {"version": 1, "unit": "mm", "ratio": 0.1, "bodies": [{"body": "Part_1", "verdict": "shell" | "mixed" |
     "solid", "why", "area_mm2", "volume_mm3", "shell_area_share", "mid_volume_ratio", "solid_regions": [...]}],
     "pairs": [{"id": "P1", "faces": [..], "thickness_mm", "spread", "rays", "even", "why", "width_mm",
                "ratio", "shell", "mids": ["Mid_1"]}],
     "faces": [{"face", "kind", "role", "pairs", "body"}...],
     "mids": [{"id": "Mid_1", "pair": "P1", "body": "Part_1", "faces": [..], "thickness_mm", "area_mm2",
               "kind", "extended": [{"to": "Mid_2", "by_mm": ..}], "fidelity": {"max_error_mm", "points"}}],
     "sewn": {"faces", "edges", "shared_edges", "junction_edges", "boundary_edges", "open_edges",
              "open_at_mm": [...]},
     "checks": {"fidelity": bool, "connected": bool, "faces_accounted": bool, "volume": bool},
     "complete": bool, "notes": [...], "seconds"}

midsurface.brep holds one compound: every sewn mid-face, in the order of "surface_faces" in the record (each
entry: the mid-face it came from, so its thickness and its source faces).
"""
from __future__ import annotations

import json
import logging
import math
import os
import time
from pathlib import Path

import numpy as np

from meshpipeline.cad import shell_pairs as sp
from meshpipeline.cad.fea_measure import listed as _listed
from meshpipeline.cad.fork_map import LATE, fork_map
from meshpipeline.cad.fork_map import workers as fork_workers
from meshpipeline.cad.shell_words import num as _num
from meshpipeline.cad.shell_words import short_wall_words
from meshpipeline.settings.env import optional_env

logger = logging.getLogger(__name__)

VERSION = 1
RECORD_FILE = "shell.json"
SURFACE_FILE = "midsurface.brep"
#: EXTENSION (SHELL-3): a mid-face's straight edge is carried on to the mid-plane it runs into when every one
#: of EXTEND_SAMPLES points along it, moved outward in the face's plane, meets that plane within the reach -
#: half the target's wall plus EXTEND_WALLS times the thicker of the two walls (a fillet up to twice the wall
#: at the junction is bridged) - and the whole way there is inside the part's material. The edge then runs
#: along the line where the two mid-planes meet. Planes within NOT_PARALLEL_DEG of parallel are not met.
EXTEND_SAMPLES = (0.2, 0.5, 0.8)
EXTEND_WALLS = 2.0
NOT_PARALLEL_DEG = 5.0
#: A mid-face edge lying within JOINED_SHARE of a wall from another mid-face already meets it (a sheet's bend:
#: the flange's mid-plane and the bend's mid-cylinder share their edge) and is not extended.
JOINED_SHARE = 1e-3
#: THE SEW (SHELL-4): the mid-faces of one body are fused (general fuse) with this fuzzy tolerance, as a share
#: of the thinnest wall: edges that meet within it become one edge, a face another face's edge lies on is split
#: there - a conformal shell, shared nodes at every junction.
SEW_SHARE = 1e-3
#: ... but never below SEW_TOL_FACTOR times the largest tolerance the mid-faces carry themselves (offset B-spline
#: walls of a lofted cyclone funnel came out of the overlap with 0.0125 mm on 5 mm walls, and a fuzzy value
#: under that broke the general fuse), up to SEW_SHARE_MAX of the thinnest wall
SEW_TOL_FACTOR = 4.0
SEW_SHARE_MAX = 1e-2
#: AN OPEN EDGE: a free edge of the sewn surface (one face) whose outward side, OPEN_STEP of the wall past
#: it, is still inside the material - a junction the mid-faces did not reach. A real boundary (a plate's
#: rim, a hole) has the outside there - read also at each of SLIT_STEPS of the wall nearer the edge: outside
#: anywhere along the way is a real cut, however narrow (a lanced slit 0.3 mm wide in a 1.6 mm panel has the
#: next web's metal 0.48 mm past it).
OPEN_STEP = 0.3
SLIT_STEPS = (0.05, 0.15)
#: ... and no open edge is shorter than FLOOR_SHARE of its wall: the shell mesh's floor (SHMESH-2, no element
#: under half the wall) cannot see it, so no junction can be there (the 0.23 mm side of a sheet's rounded tongue
#: tip). Such an edge is counted apart, as below the floor.
FLOOR_SHARE = 0.5
#: FIDELITY (SHELL-5): every mid-face point read (FIDELITY_SAMPLES x FIDELITY_SAMPLES over its parameters)
#: lies half the wall from both of its faces within FIDELITY_SHARE of the wall.
FIDELITY_SAMPLES = 5
FIDELITY_SHARE = 0.02
#: THE VOLUME CHECK: a shell body's mid-faces times their walls hold its volume within VOLUME_BAND (rims,
#: blends and the corners of junctions are counted once, or not at all).
VOLUME_BAND = (0.85, 1.10)


def _r(v: float) -> float:
    v = float(v)
    return float(f"{v:.6g}") if math.isfinite(v) else v


def _pt(p) -> list[float]:
    return [_r(x) for x in np.asarray(p, dtype=float)]


# ----------------------------------------------------------------------------------- OCC helpers ----
def _map(shape, kind):
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape

    m = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, kind, m)
    return m


def _faces(shape) -> list:
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopoDS import TopoDS

    m = _map(shape, TopAbs_FACE)
    return [TopoDS.Face_s(m.FindKey(i)) for i in range(1, m.Extent() + 1)]


#: SHELL-53: a face's area read once (the extraction asks the same faces' areas tens of thousands of times: 16,812
#: readings, 65 s of a 1,451-face antenna cover). Kept by the face itself (OpenCASCADE's IsSame: the same face, either
#: way round), so the answer is the one OpenCASCADE gave the first time
_AREAS: dict[int, tuple] = {}
AREAS_KEPT = 65536


def _area(shape) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_FACE

    face = shape.ShapeType() == TopAbs_FACE
    key = hash(shape) if face else 0
    if face:
        got = _AREAS.get(key)
        if got is not None and got[0].IsSame(shape):
            return float(got[1])
    g = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, g)
    a = abs(float(g.Mass()))
    if face:
        if len(_AREAS) >= AREAS_KEPT:
            _AREAS.clear()
        _AREAS[key] = (shape, a)
    return a


def _volume(shape) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    g = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, g)
    return abs(float(g.Mass()))


def _length(shape) -> float:
    from OCP.BRep import BRep_Tool
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopoDS import TopoDS

    if shape.ShapeType() == TopAbs_EDGE:
        e = TopoDS.Edge_s(shape)
        if BRep_Tool.Degenerated_s(e) or not BRep_Tool.IsGeometric_s(e):
            # SHELL-54: an edge with no 3D curve (a degenerated edge: a point a face's outline passes through) has no
            # length - OpenCASCADE's linear properties read a curve that is not there and the process died (a hat
            # rail's sewn mid-surface: a 4e-6 long degenerated edge on a flat face; the mesher's census of its edges
            # ended in a segmentation fault)
            return 0.0
    g = GProp_GProps()
    BRepGProp.LinearProperties_s(shape, g)
    return abs(float(g.Mass()))


def _compound(shapes):
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    c = TopoDS_Compound()
    b = BRep_Builder()
    b.MakeCompound(c)
    for s in shapes:
        b.Add(c, s)
    return c


def _dist(a, b) -> float:
    if DIST_FAST:
        got = _point_face_dist(a, b)
        if got is not None:
            return got
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape

    d = BRepExtrema_DistShapeShape(a, b)
    return float(d.Value()) if d.IsDone() else float("inf")


#: A POINT'S DISTANCE TO A PLANE OR CYLINDER FACE, READ STRAIGHT: the extraction reads tens of thousands of point to
#: face distances (the checks, the joins, the edge census), each a general BRepExtrema search over the face, its edges
#: and its vertices - a sixth of a milled box's extraction. On a plane or a cylinder the nearest point of the whole
#: surface is known in closed form (the foot of the perpendicular; the foot along the radius); when that foot lies IN
#: the face (OpenCASCADE's own face classifier, clear of every edge by the face's tolerance) it is the nearest point
#: of the face too, and its distance is the answer BRepExtrema gives. Any other case - a foot on or past an edge, a
#: point on a cylinder's axis, any other surface, a shape that is not a point and a face - is read by BRepExtrema,
#: as before.
DIST_FAST = True
_FAST_FACES: dict[int, tuple] = {}
FAST_FACES_KEPT = 65536


def _fast_face(face):
    """(face, kind, data, (u0, u1), tol, adaptor) of a plane or cylinder face, kept per face; kind None for other
    faces."""
    key = hash(face)
    got = _FAST_FACES.get(key)
    if got is not None and got[0].IsSame(face):
        return got
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepTools import BRepTools
    from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Plane

    s = BRepAdaptor_Surface(face, False)
    kind, data = None, None
    if s.GetType() == GeomAbs_Plane:
        kind, data = "plane", s.Plane()
    elif s.GetType() == GeomAbs_Cylinder:
        kind, data = "cylinder", s.Cylinder()
    u0, u1, _v0, _v1 = BRepTools.UVBounds_s(face) if kind == "cylinder" else (0.0, 0.0, 0.0, 0.0)
    out = (face, kind, data, (u0, u1), max(BRep_Tool.Tolerance_s(face), 1e-7), s)
    if len(_FAST_FACES) >= FAST_FACES_KEPT:
        _FAST_FACES.clear()
    _FAST_FACES[key] = out
    return out


def _point_face_dist(a, b) -> float | None:
    """DIST_FAST: the distance from a vertex to a plane or cylinder face (either way round) when the surface's nearest
    point lies inside the face; None when BRepExtrema must read it."""
    from OCP.TopAbs import TopAbs_FACE, TopAbs_VERTEX

    ta, tb = a.ShapeType(), b.ShapeType()
    if ta == TopAbs_VERTEX and tb == TopAbs_FACE:
        v, f = a, b
    elif ta == TopAbs_FACE and tb == TopAbs_VERTEX:
        v, f = b, a
    else:
        return None
    from OCP.BRep import BRep_Tool
    from OCP.TopoDS import TopoDS

    face, kind, data, (u0, _u1), tol, adaptor = _fast_face(TopoDS.Face_s(f))
    if kind is None:
        return None
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.ElSLib import ElSLib
    from OCP.gp import gp_Pnt2d
    from OCP.TopAbs import TopAbs_IN

    p = BRep_Tool.Pnt_s(TopoDS.Vertex_s(v))
    if kind == "plane":
        u, w = ElSLib.Parameters_s(data, p)
        foot = ElSLib.Value_s(u, w, data)
        d = p.Distance(foot)
        tol_uv = tol
    else:
        ax = data.Axis()
        o, z = ax.Location(), ax.Direction()
        r = data.Radius()
        dx, dy, dz = p.X() - o.X(), p.Y() - o.Y(), p.Z() - o.Z()
        along = dx * z.X() + dy * z.Y() + dz * z.Z()
        rho = math.sqrt(max(dx * dx + dy * dy + dz * dz - along * along, 0.0))
        if rho <= 1e-6 * max(r, 1e-12):
            return None                     # on the axis: every point of a circle is nearest
        u, w = ElSLib.Parameters_s(data, p)
        u = u0 + (u - u0) % (2.0 * math.pi)
        d = abs(rho - r)
        tol_uv = min(tol, tol / r) if r > 0 else tol
    if BRepClass_FaceClassifier(face, gp_Pnt2d(u, w), tol_uv).State() != TopAbs_IN:
        return None
    # the face's own surface at those parameters must be the foot (its parameters are the analytic surface's)
    q = adaptor.Value(u, w)
    if abs(p.Distance(q) - d) > 1e-9 * max(1.0, d, abs(p.X()) + abs(p.Y()) + abs(p.Z())):
        return None
    return float(d)


def _vertex(p):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.gp import gp_Pnt

    return BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, p))).Vertex()


def width_of(shape) -> float:
    """A face's (or a set of faces') in-plane WIDTH, in its own units: the narrower of the middle side of its
    oriented bounding box and 4 x area / outer perimeter (a strip's width, a square's side; an L-shaped plate
    reads its arms, not its box)."""
    from OCP.Bnd import Bnd_OBB
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepTools import BRepTools

    obb = Bnd_OBB()
    BRepBndLib.AddOBB_s(shape, obb, True, True, False)
    sides = sorted(2.0 * x for x in (obb.XHSize(), obb.YHSize(), obb.ZHSize()))
    area = _area(shape)
    per = sum(_length(BRepTools.OuterWire_s(f)) for f in _faces(shape))
    w = sides[1]
    if per > 0:
        w = min(w, 4.0 * area / per)
    return float(w)


def union_width(faces: list) -> float:
    """SHELL-2b: the WIDTH of a set of CAD faces taken as one region, in its own units: as width_of, but its
    perimeter counts only the edges on the set's own boundary - an edge two faces of the set share is inside it. A
    printed wall split lengthwise into strips (an Inventor export: 6 strips of a 6 mm cyclone wall, each 11 mm
    wide) is as wide as the wall, not as one strip."""
    from OCP.Bnd import Bnd_OBB
    from OCP.BRepBndLib import BRepBndLib
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape

    if not faces:
        return 0.0
    comp = _compound(faces)
    obb = Bnd_OBB()
    BRepBndLib.AddOBB_s(comp, obb, True, True, False)
    sides = sorted(2.0 * x for x in (obb.XHSize(), obb.YHSize(), obb.ZHSize()))
    m = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(comp, TopAbs_EDGE, TopAbs_FACE, m)
    per = 0.0
    for i in range(1, m.Extent() + 1):
        seen = TopTools_IndexedMapOfShape()
        for f in _listed(m.FindFromIndex(i)):
            seen.Add(f)
        if seen.Extent() == 1:
            per += _length(m.FindKey(i))
    area = sum(_area(f) for f in faces)
    return float(min(sides[1], 4.0 * area / per)) if per > 0 else float(sides[1])


def _full_turn(face) -> bool:
    """Does a face on a cylinder or a cone go the whole way round its axis (its angle range a full turn)?"""
    from OCP.BRepTools import BRepTools

    u0, u1, _v0, _v1 = BRepTools.UVBounds_s(face)
    return (u1 - u0) >= 2.0 * math.pi * (1.0 - 1e-6)


def strip_width(face) -> float:
    """A face's STRIP width, its own units: twice its area over its whole perimeter (holes included) - a
    strip's width, a ring's radial width, a hole's bore depth; never more than its oriented box's middle
    side. A plate's rim reads the plate's thickness."""
    from OCP.Bnd import Bnd_OBB
    from OCP.BRepBndLib import BRepBndLib

    obb = Bnd_OBB()
    BRepBndLib.AddOBB_s(face, obb, True, True, False)
    sides = sorted(2.0 * x for x in (obb.XHSize(), obb.YHSize(), obb.ZHSize()))
    per = _length(face)
    return float(min(sides[1], 2.0 * _area(face) / per)) if per > 0 else float(sides[1])


def _plane(face):
    """(origin, unit normal, x axis, y axis) of a planar face, numpy, the face's own coordinates; None for
    any other surface."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane

    a = BRepAdaptor_Surface(face, True)
    if a.GetType() != GeomAbs_Plane:
        return None
    pos = a.Plane().Position()

    def v(d):
        return np.array([d.X(), d.Y(), d.Z()], dtype=float)

    return v(pos.Location()), v(pos.Direction()), v(pos.XDirection()), v(pos.YDirection())


#: a point farther than this (the shape's own units) from the face's surface is not in the face: OCC's own face
#: classifier's gap check (BRepClass_FaceClassifier, 0.1), kept as it was
IN_FACE_GAP = 0.1
#: a piece of the general fuse is a piece of a source face when a point inside it lies within the ownership
#: tolerance of that face and inside it this share of that tolerance clear of its edges
IN_FACE_SHARE = 1.0


def _in_range(face, surf, uv):
    """The point's parameters moved by whole periods into the face's own range (a closed surface's projection
    comes back in its first period; a cone face may run from pi to 3 pi)."""
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Pnt2d

    u0, _u1, v0, _v1 = BRepTools.UVBounds_s(face)
    u, v = uv.X(), uv.Y()
    if surf.IsUPeriodic():
        per = surf.UPeriod()
        u = u0 + (u - u0) % per
    if surf.IsVPeriodic():
        per = surf.VPeriod()
        v = v0 + (v - v0) % per
    return gp_Pnt2d(u, v)


def _free_form() -> tuple:
    from OCP.Geom import Geom_BezierSurface, Geom_BSplineSurface, Geom_OffsetSurface

    return (Geom_BSplineSurface, Geom_BezierSurface, Geom_OffsetSurface)


#: the surfaces whose parameters are no lengths or angles (_in_face)
FREE_FORM = _free_form()


#: one surface analyser per face, kept: building one reads the whole surface (a B-spline hull's: 5 ms), and the
#: same faces are asked about thousands of times (the extension and the edge census)
_ANALYSERS: dict[int, tuple] = {}
ANALYSERS_KEPT = 4096


def _analyser(face):
    """The face's surface (as BRep_Tool gives it, placed) and its ShapeAnalysis_Surface, built once per face."""
    from OCP.BRep import BRep_Tool
    from OCP.ShapeAnalysis import ShapeAnalysis_Surface

    key = hash(face)
    got = _ANALYSERS.get(key)
    if got is not None and got[0].IsSame(face):
        return got[1], got[2]
    if len(_ANALYSERS) >= ANALYSERS_KEPT:
        _ANALYSERS.clear()
    surf = BRep_Tool.Surface_s(face)
    sa = ShapeAnalysis_Surface(surf)
    _ANALYSERS[key] = (face, surf, sa)
    return surf, sa


def _in_face(face, p, tol) -> bool:
    """Does point p (on or near the face's surface) lie inside the face, `tol` (its own units) clear of its edges?
    OCC's face classifier reads its tolerance in the surface's PARAMETERS. On the analytic surfaces those are
    lengths or angles; on a free-form one (B-spline, Bezier, an offset of either) they run 0..1 over the whole
    surface, so 0.05 read as 26 mm of a 500 mm wall and a point well inside a grown band came back ON its edge.
    So on a free-form surface the tolerance is turned into parameters first, by how fast the surface runs at the
    point."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.gp import gp_Pnt, gp_Vec
    from OCP.TopAbs import TopAbs_IN

    q = gp_Pnt(*map(float, p))
    surf = BRep_Tool.Surface_s(face)
    if isinstance(surf, FREE_FORM):
        try:
            surf, sa = _analyser(face)
            uv = _in_range(face, surf, sa.ValueOfUV(q, float(tol)))
            if sa.Gap() > max(tol, IN_FACE_GAP):
                return False                # off the surface: not in the face (as OCC's own classifier says)
            at, du, dv = gp_Pnt(), gp_Vec(), gp_Vec()
            surf.D1(uv.X(), uv.Y(), at, du, dv)
            speed = max(du.Magnitude(), dv.Magnitude())
            if speed > 0:
                c = BRepClass_FaceClassifier()
                c.Perform(face, uv, float(tol) / speed)
                return c.State() == TopAbs_IN
        except Exception:  # noqa: BLE001,S110 - the classifier on the point itself below
            pass
    return BRepClass_FaceClassifier(face, q, tol).State() == TopAbs_IN


#: THE QUICK INSIDE TEST: OpenCASCADE's solid classifier reads every face of the body for every point (47 ms a point,
#: 1,300 s of one 26-minute wave-energy float). So a point clear of the body's skin is told by its own closed
#: triangulation instead - a copy of the body meshed within QUICK_DEFLECTION of the thinnest wall, three rays
#: from the point counting the triangles they cross (odd: inside), all three agreeing. "Clear" is farther than
#: QUICK_CLEAR deflections plus twice the tolerance from every triangle: the true skin lies within the deflection of
#: its triangles, so no skin passes between the point and where the triangles say. A point nearer the skin, rays
#: that disagree, a body whose triangulation is not closed: the exact classifier, as before. The same answer, read
#: faster.
QUICK_DEFLECTION = 0.005
QUICK_CLEAR = 4.0
QUICK_ANGLE = 0.35
#: SHELL-52, NO QUICK TEST PAST ITS TRIANGLE BUDGET: a body's quick triangulation is first ESTIMATED from the one the
#: pairing already made (cad/fea_measure): each face's triangles there times that tessellation's measured error over
#: the quick deflection (a curved face's triangle count grows as one over its deflection: its chords' sag goes as
#: their length squared; a flat face's does not grow), never fewer than it has. A body whose estimate passes
#: QUICK_MAX_TRIANGLES is told by the exact classifier alone: a 1000 x 700 mm floor panel 0.9 mm thick asked for a
#: copy meshed within 0.0045 mm (an estimated 200 million triangles: meshed at 0.2 mm it already took 318,000 and
#: 1.9 GB), and the extraction process died. Any other body is read as before.
QUICK_MAX_TRIANGLES = 2_000_000
#: the three ray directions (fixed, off every axis and diagonal: a ray along a mesh edge or a face plane is rare)
QUICK_RAYS = ((0.5376, 0.6232, 0.5679), (-0.7081, 0.2214, 0.6705), (0.1523, -0.8734, 0.4625))


class _QuickInside:
    """A closed triangulation of a copy of the body and a cell locator on it; `state(p)` is True (inside), False
    (outside) or None (not clear of the skin, or the rays disagree: ask the exact classifier)."""

    def __init__(self, solid, deflection: float, tol: float):
        from OCP.BRep import BRep_Tool
        from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
        from OCP.TopLoc import TopLoc_Location
        from vtkmodules.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray
        from vtkmodules.vtkCommonCore import vtkPoints
        from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData, vtkStaticCellLocator
        from vtkmodules.vtkFiltersFlowPaths import vtkModifiedBSPTree

        from meshpipeline.cad.occ_box import incremental_mesh

        self.ok = False
        copy = BRepBuilderAPI_Copy(solid, True, False).Shape()     # the body's own faces keep their meshes
        incremental_mesh(copy, float(deflection), QUICK_ANGLE, relative=False, parallel=False)
        xyz, tris, base = [], [], 0
        for f in _faces(copy):
            loc = TopLoc_Location()
            tri = BRep_Tool.Triangulation_s(f, loc)
            if tri is None or tri.NbTriangles() == 0:
                return                                              # a face with no mesh: no quick test
            tr = loc.Transformation()
            for k in range(1, tri.NbNodes() + 1):
                q = tri.Node(k).Transformed(tr)
                xyz.append((q.X(), q.Y(), q.Z()))
            for k in range(1, tri.NbTriangles() + 1):
                a, b, c = tri.Triangle(k).Get()
                tris.append((base + a - 1, base + b - 1, base + c - 1))
            base += tri.NbNodes()
        pts_np = np.asarray(xyz, dtype=float)
        tri_np = np.asarray(tris, dtype=np.int64)
        # closed: every triangle edge is shared by an even number of triangles once the faces' copies of their shared
        # edge nodes are welded (they are the same points of the same edge)
        def closed(keys) -> bool:
            _, weld = np.unique(keys, axis=0, return_inverse=True)
            w = weld.ravel()[tri_np]
            edges = np.sort(np.concatenate([w[:, [0, 1]], w[:, [1, 2]], w[:, [2, 0]]]), axis=1)
            edges = edges[edges[:, 0] != edges[:, 1]]
            _, counts = np.unique(edges, axis=0, return_counts=True)
            return len(counts) > 0 and not np.any(counts % 2)

        if not (closed(pts_np) or closed(np.round(pts_np / max(tol, 1e-12)))):
            return
        pts = vtkPoints()
        pts.SetData(numpy_to_vtk(np.ascontiguousarray(pts_np), deep=True))
        cells = vtkCellArray()
        offsets = np.arange(0, 3 * len(tri_np) + 1, 3, dtype=np.int64)
        cells.SetData(numpy_to_vtkIdTypeArray(offsets, deep=True),
                      numpy_to_vtkIdTypeArray(np.ascontiguousarray(tri_np.ravel()), deep=True))
        pd = vtkPolyData()
        pd.SetPoints(pts)
        pd.SetPolys(cells)
        self.loc = vtkStaticCellLocator()           # the nearest triangle
        self.loc.SetDataSet(pd)
        self.loc.BuildLocator()
        self.rays = vtkModifiedBSPTree()            # every triangle a ray crosses (the static locator missed some)
        self.rays.SetDataSet(pd)
        self.rays.BuildLocator()
        self.pd = pd
        lo, hi = pts_np.min(axis=0), pts_np.max(axis=0)
        self.reach = 2.0 * float(np.linalg.norm(hi - lo)) + 1.0
        self.clear = QUICK_CLEAR * float(deflection) + 2.0 * tol
        self.ok = True

    def state(self, p) -> bool | None:
        from vtkmodules.vtkCommonCore import mutable, vtkIdList, vtkPoints
        from vtkmodules.vtkCommonDataModel import vtkGenericCell

        if not self.ok:
            return None
        x = [float(p[0]), float(p[1]), float(p[2])]
        closest = [0.0, 0.0, 0.0]
        cid, sub, d2 = mutable(0), mutable(0), mutable(0.0)
        self.loc.FindClosestPoint(x, closest, vtkGenericCell(), cid, sub, d2)  # type: ignore[call-overload]
        if float(d2) <= self.clear * self.clear:  # type: ignore[arg-type]
            return None
        votes = []
        for d in QUICK_RAYS:
            end = [x[i] + self.reach * d[i] for i in range(3)]
            hit_pts, hit_ids = vtkPoints(), vtkIdList()
            self.rays.IntersectWithLine(x, end, 0.0, hit_pts, hit_ids)
            votes.append(hit_ids.GetNumberOfIds() % 2 == 1)
        return votes[0] if votes[0] == votes[1] == votes[2] else None


def quick_triangles(surface, body_faces: list[int], wall_mm: float) -> float:
    """SHELL-52: the estimated triangle count of a body's quick triangulation (QUICK_DEFLECTION of `wall_mm`), from the
    pairing's labelled surface (cad/fea_features.Surface: its triangles per face and each face's measured deflection)."""
    if surface.defl_mm is None or wall_mm <= 0:
        return 0.0
    counts = np.bincount(surface.label, minlength=len(surface.names))
    d = QUICK_DEFLECTION * wall_mm
    return float(sum(counts[k] * max(1.0, float(surface.defl_mm[k]) / d) for k in body_faces))


class _Solid:
    """Is a point inside a body (or on its skin)? A point outside the body's box is outside without the classifier,
    a point clear of the skin is told by the body's triangulation (_QuickInside), and every point's state is kept:
    the joins and the edge census ask about the same points again and again."""

    def __init__(self, solid, tol: float, wall: float | None = None, quick: bool = True):
        from OCP.BRepClass3d import BRepClass3d_SolidClassifier

        self.c = BRepClass3d_SolidClassifier(solid)
        self.tol = tol
        self.quick = None
        if wall is not None and wall > 0 and quick:
            try:
                self.quick = _QuickInside(solid, QUICK_DEFLECTION * wall, tol)
            except Exception as exc:  # noqa: BLE001 - the exact classifier alone
                logger.debug("shell: no quick inside test for a body (%s)", exc)
                self.quick = None
        from OCP.Bnd import Bnd_Box
        from OCP.BRepBndLib import BRepBndLib

        b = Bnd_Box()
        BRepBndLib.Add_s(solid, b, False)       # the exact geometry, not a mesh inside a curved face
        x0, y0, z0, x1, y1, z1 = b.Get()
        self.lo = np.array([x0, y0, z0]) - 2.0 * tol
        self.hi = np.array([x1, y1, z1]) + 2.0 * tol
        self.states: dict[tuple[float, float, float], int] = {}

    def _state(self, p):
        from OCP.gp import gp_Pnt
        from OCP.TopAbs import TopAbs_OUT

        key = (float(p[0]), float(p[1]), float(p[2]))
        st = self.states.get(key)
        if st is None:
            from OCP.TopAbs import TopAbs_IN

            quick = None
            if any(key[i] < self.lo[i] or key[i] > self.hi[i] for i in range(3)):
                st = TopAbs_OUT
            elif self.quick is not None and (quick := self.quick.state(key)) is not None:
                st = TopAbs_IN if quick else TopAbs_OUT
            else:
                self.c.Perform(gp_Pnt(*key), self.tol)
                st = self.c.State()
            self.states[key] = st
        return st

    def inside(self, p) -> bool:
        from OCP.TopAbs import TopAbs_IN, TopAbs_ON

        return self._state(p) in (TopAbs_IN, TopAbs_ON)

    def strictly_inside(self, p) -> bool:
        from OCP.TopAbs import TopAbs_IN

        return self._state(p) == TopAbs_IN


# ------------------------------------------------------------------------------------ mid-faces ----
def half_offset(face, half: float):
    """The face offset `half` (its own units) INTO the material: OpenCASCADE's simple offset along the
    face's oriented normal (outward), so a negative distance."""
    from OCP.BRepOffsetAPI import BRepOffsetAPI_MakeOffsetShape

    mk = BRepOffsetAPI_MakeOffsetShape()
    mk.PerformBySimple(face, -float(half))
    if not mk.IsDone():
        raise ValueError("the face could not be offset")
    return mk.Shape()


def overlap(a, b, fuzzy: float) -> list:
    """The faces where two faces on one surface overlap (a Boolean common, one thread)."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
    from OCP.TopTools import TopTools_ListOfShape

    c = BRepAlgoAPI_Common()
    la, lb = TopTools_ListOfShape(), TopTools_ListOfShape()
    la.Append(a)
    lb.Append(b)
    c.SetArguments(la)
    c.SetTools(lb)
    c.SetFuzzyValue(fuzzy)
    c.SetRunParallel(False)
    c.SetNonDestructive(True)
    c.Build()
    if not c.IsDone():
        return []
    return [f for f in _faces(c.Shape()) if _area(f) > 0]


def _centre_point(face):
    """The point at the middle of the face's parameter box when it lies inside the face, else None."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Pnt2d
    from OCP.TopAbs import TopAbs_IN

    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    u, v = 0.5 * (u0 + u1), 0.5 * (v0 + v1)
    if not all(math.isfinite(x) for x in (u, v)):
        return None
    if BRepClass_FaceClassifier(face, gp_Pnt2d(u, v), 1e-9).State() != TopAbs_IN:
        return None
    q = BRepAdaptor_Surface(face, False).Value(u, v)
    return np.array([q.X(), q.Y(), q.Z()])


def _centre_gap(shape, other) -> float | None:
    """How far the middle of an offset face lies from `other` (a point to a face), or None when its middle is not
    inside it."""
    try:
        q = _centre_point(_faces(shape)[0])
    except Exception:  # noqa: BLE001 - no quick reading
        return None
    return None if q is None else _dist(_vertex(q), other)


def toward(face, other, half: float):
    """The face offset `half` toward `other` (its wall partner): the inward offset, checked by distance - the
    simple offset follows the surface's own normal, which is not the face's outward side on every surface (a
    revolved cone's), so the side that lands half the wall from `other` is taken. Read first from the offset's
    middle (a point to a face): when that lies half the wall from `other`, it is the side. Else face to face, the
    nearer of the two sides (the face to face distance ran 90 s on one offset B-spline pair of a plywood hull, and
    the middle alone misreads a small bend whose partner lies to one side)."""
    first = half_offset(face, half)
    quick = _centre_gap(first, other)
    if quick is not None and abs(quick - half) <= 0.05 * half:
        return first
    d1 = _dist(first, other)
    if abs(d1 - half) <= 0.05 * half:
        return first
    second = half_offset(face, -half)
    return second if abs(_dist(second, other) - half) < abs(d1 - half) else first


def mid_faces(fa, fb, t: float, fuzzy: float) -> list:
    """The mid-faces of an even wall pair: both faces offset half the wall toward each other, and where they
    overlap."""
    return overlap(toward(fa, fb, t / 2.0), toward(fb, fa, t / 2.0), fuzzy)


# ----------------------------------------------------------------------------- fitted mid-faces ----
#: SHELL-9, A MID-SURFACE FITTED THROUGH THE MIDPOINTS: for a TAPERED wall (shell_pairs.tapered_wall), and for an
#: even wall whose two half-offsets do not overlap (two free-form faces whose offsets are not the same surface: a
#: twisted strap). Over a FIT_SAMPLES x FIT_SAMPLES grid of face A's parameters, each point of A is paired with its
#: foot on B's surface; their midpoint is moved along the line between them until it lies as far from A's surface
#: as from B's (FIT_ITERATIONS steps). A cubic B-spline surface interpolates the grid of midpoints, its parameters
#: A's own scaled to 0..1 (iso-parametric), so A's outline maps onto it exactly; B's outline is projected onto it,
#: and the mid-face is where the two overlap. The wall's thickness at a point is its distance to A plus its
#: distance to B. A fitted mid-face is kept only when every point read on it lies as far from A as from B within
#: FIDELITY_SHARE of the local thickness.
FIT_SAMPLES = 17
#: SHELL-55, A WALL IS READ WHERE ITS FACES FACE EACH OTHER: the even test (shell_pairs.even_wall) reads every point of
#: the smaller face against the other face's whole surface, and on a funnel's two coaxial 45-degree cones 7.8 mm apart
#: the points near the inner cone's narrow end found their foot past the outer cone's apex: "turned 90 degrees", no
#: even wall, and the taper fit through those points was off its middle by 35% - the funnel had no wall at all. When
#: a tapered pair's fitted mid-face cannot be made and the tapered reading (only the points whose foot lies on the
#: other face itself) found the same thickness everywhere (within EVEN_SHARE) and the faces parallel there (within
#: PAIR_DEG), the pair is an even wall, made as every even wall is (the overlap of the two half-offsets). A pair whose
#: fitted mid-face is made, and every other pair, is read exactly as before.
EVEN_WHERE_FACING = True
#: a pair whose two faces are both narrower than four walls by this margin is not fitted (its mid-face would be
#: rejected as narrower than four walls; the margin covers a mid-face a little wider than either face)
FIT_WIDTH_SLACK = 1.5
#: SHELL-2b: a pair's width judged over its whole wall (its sheet's CAD faces as one region)
WALL_WIDTH = True
#: SHELL-19: A WALL WHOSE THICKNESS CHANGES is judged whole. A sheet (SHELL-2) is one thickness, so a printed or
#: machined plate with pockets, grooves, a thicker band or a thread is cut into many small sheets, each too short
#: against its own wall to pass alone (a 60 mm angle with 2.0, 2.4 and 3.7 mm stretches; a 27 mm threaded ring).
#: Sheets of one body whose faces are the same or meet at a CAD edge, whatever their thickness, form a WALL REGION;
#: a sheet is a shell when its own thickness passes SHELL-2's two rules against its region's size (the square root
#: of the region's mid area) and width (the region's CAD faces as one region). A sheet that fails is taken out and
#: the regions are read again, until none fails: a thick block never lends its size to a thin fin on it. Only
#: sheets at least REGION_MIN_WIDTH walls wide on their own join a region (a chamfer's or a thread crest's sliver
#: pair is no wall). Only a body with no shell sheet of its own is read this way: a body shelled where its walls
#: pass alone keeps its thicker steps solid (mixed), which joins cleanly.
WALL_REGIONS = True
REGION_MIN_WIDTH = 1.0
FIT_ITERATIONS = 3
FIT_EDGE_SAMPLES = 24


def _np(p) -> np.ndarray:
    return np.array([p.X(), p.Y(), p.Z()])


def _surface_distance(proj, x: np.ndarray) -> float | None:
    from OCP.gp import gp_Pnt

    proj.Perform(gp_Pnt(*map(float, x)))
    return float(proj.LowerDistance()) if proj.NbPoints() > 0 else None


def _midpoint(pa_proj, pb_proj, p: np.ndarray) -> tuple[np.ndarray, float] | None:
    """The point midway between A and B on the line from A's point `p` to its foot on B, and the wall there."""
    from OCP.gp import gp_Pnt

    pb_proj.Perform(gp_Pnt(*map(float, p)))
    if pb_proj.NbPoints() < 1:
        return None
    q = _np(pb_proj.NearestPoint())
    d = q - p
    n = float(np.linalg.norm(d))
    if n <= 0:
        return None
    d /= n
    m = 0.5 * (p + q)
    for _ in range(FIT_ITERATIONS):
        ra, rb = _surface_distance(pa_proj, m), _surface_distance(pb_proj, m)
        if ra is None or rb is None:
            return None
        m = m + d * 0.5 * (rb - ra)
    da, db = _surface_distance(pa_proj, m), _surface_distance(pb_proj, m)
    if da is None or db is None:
        return None
    return m, da + db


def _mapped_curve(edge, face, box):
    """The edge's curve on `face`, as a 2D B-spline in the face's parameters scaled by `box` to 0..1 (exact: an
    affine map of a B-spline's poles)."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve2d
    from OCP.Geom2d import Geom2d_TrimmedCurve
    from OCP.Geom2dConvert import Geom2dConvert
    from OCP.gp import gp_Pnt2d

    a = BRepAdaptor_Curve2d(edge, face)
    c = Geom2dConvert.CurveToBSplineCurve_s(Geom2d_TrimmedCurve(a.Curve(), a.FirstParameter(),
                                                                a.LastParameter()))
    u0, u1, v0, v1 = box
    for i in range(1, c.NbPoles() + 1):
        q = c.Pole(i)
        c.SetPole(i, gp_Pnt2d((q.X() - u0) / (u1 - u0), (q.Y() - v0) / (v1 - v0)))
    from OCP.TopAbs import TopAbs_REVERSED

    if edge.Orientation() == TopAbs_REVERSED:
        c.Reverse()                      # run the way the wire runs: each new edge is forward in its wire
    return c


def _wire_on(surf, curves: list):
    """A wire on `surf` through 2D curves given in order, end to end (each edge with its 3D curve), or None."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeWire
    from OCP.BRepLib import BRepLib

    mw = BRepBuilderAPI_MakeWire()
    for c in curves:
        me = BRepBuilderAPI_MakeEdge(c, surf)
        if not me.IsDone():
            return None
        e = me.Edge()
        if not BRepLib.BuildCurve3d_s(e, 1e-7):
            return None
        mw.Add(e)
        if not mw.IsDone():
            return None
    return mw.Wire()


def _wire_edges(wire, face) -> list:
    from OCP.BRepTools import BRepTools_WireExplorer

    out = []
    ex = BRepTools_WireExplorer(wire, face)
    while ex.More():
        out.append(ex.Current())
        ex.Next()
    return out


#: SHELL-42, AN OUTLINE IS CLOSED, AS THE FILE SAYS IT IS: the pieces of a face's outline share their end points
#: in the B-rep, but their parameter curves meet only within the file's own tolerance (up to 7e-6 of the face's
#: parameter box on the real parts measured: free-form walls of a cyclone, a duct and an enclosure, and a
#: bracket's drafted flat walls), and the wire builder asks 1e-7: the outline came out in pieces ("the two faces
#: do not overlap") or as a wire that does not close ("not a valid face"). Each piece is made to start where the
#: one before ends, and the last to end where the first starts. CHAIN_GAP only keeps apart two ends that are not
#: one point at all (an outline wound round a closed surface ends a whole period away: 1 or more of the box).
CHAIN_GAP = 1e-3
#: ... and the flat overlap of two outlines, when it finds nothing, is asked again at these multiples of its
#: tolerance (10 times, a tenth, 100 times), the first that finds an overlap kept
OVERLAP_RETRY = (10.0, 0.1, 100.0)


def _chained(curves: list) -> list:
    """SHELL-42: 2D B-spline curves given in order round an outline, each made to start exactly where the one
    before ends (and the last to end where the first starts), when they lie within CHAIN_GAP of it. A curve
    that cannot be moved (periodic, or its end pole not its end point) is left as it is."""
    n = len(curves)
    if n < 2:
        return curves
    for i in range(n):
        prev, cur = curves[i - 1], curves[i]
        try:
            end = prev.Value(prev.LastParameter())
            start = cur.Value(cur.FirstParameter())
            gap = end.Distance(start)
            if gap <= 0.0 or gap > CHAIN_GAP or cur.IsPeriodic():
                continue
            if cur.Pole(1).Distance(start) > 1e-12:
                continue                      # not clamped: its first pole is not its start
            cur.SetPole(1, end)
        except Exception as exc:  # noqa: BLE001 - the piece stays as the file gave it
            logger.debug("shell: an outline piece could not be joined to the one before (%s)", exc)
    return curves


def _curves_of_a(fa, box) -> list[list]:
    """Face A's outline and holes as 2D curves in the fitted surface's parameters (outline first), each wire's
    pieces joined end to end (SHELL-42)."""
    return [_chained([_mapped_curve(e, fa, box) for e in _wire_edges(w, fa)])
            for w in [_outer_wire(fa), *_inner_wires(fa)]]


def _region_on(surf, wires: list[list]):
    """The face on `surf` bounded by 2D-curve wires (outline first), or None."""
    built = [_wire_on(surf, w) for w in wires]
    if not built or any(w is None for w in built):
        return None
    return _face_with_holes(surf, built[0], built[1:])


def _overlap_2d(wires_a: list[list], wires_b: list[list], surf, fuzzy: float) -> list:
    """The overlap of two regions given as 2D-curve wires in the fitted surface's parameters, worked out FLAT (in
    the plane of the parameters, where a Boolean is plain: on a fitted surface closed round a cylinder's seam it
    found nothing) and laid back onto `surf`."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.Geom import Geom_Plane
    from OCP.Geom2d import Geom2d_TrimmedCurve
    from OCP.Geom2dConvert import Geom2dConvert
    from OCP.GeomAPI import GeomAPI
    from OCP.gp import gp_Pln
    from OCP.TopAbs import TopAbs_REVERSED

    pln = gp_Pln()
    flat = Geom_Plane(pln)

    def flat_region(wires):
        from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeWire

        built = []
        for w in wires:
            mw = BRepBuilderAPI_MakeWire()
            for c in w:
                mw.Add(BRepBuilderAPI_MakeEdge(GeomAPI.To3d_s(c, pln)).Edge())
                if not mw.IsDone():
                    return None
            built.append(mw.Wire())
        return _face_with_holes(flat, built[0], built[1:])

    ra, rb = flat_region(wires_a), flat_region(wires_b)
    if ra is None or rb is None:
        return []
    pieces = overlap(ra, rb, fuzzy)
    # SHELL-42: OpenCASCADE's flat Boolean found NOTHING at one tolerance where it finds the overlap at the ones
    # either side of it (a bracket's drafted wall, two outlines sharing three sides: 0.358 of the box at 1e-7,
    # 1e-5, 1e-4 and 1e-3, nothing at 1e-6). Nothing found is asked again at OVERLAP_RETRY; an overlap found is
    # kept as it was. A wrong piece cannot pass: every fitted mid-face is read against both faces (SHELL-9).
    for retry in OVERLAP_RETRY:
        if pieces:
            break
        pieces = overlap(ra, rb, retry * fuzzy)
    out = []
    for f in pieces:
        wires = []
        for w in [_outer_wire(f), *_inner_wires(f)]:
            curves = []
            for e in _wire_edges(w, f):
                a = BRepAdaptor_Curve(e)
                c = Geom2d_TrimmedCurve(GeomAPI.To2d_s(a.Curve().Curve(), pln), a.FirstParameter(), a.LastParameter())
                curves.append(c.Reversed() if e.Orientation() == TopAbs_REVERSED else c)
            wires.append(curves)
        g = _region_on(surf, wires)
        if g is None:
            # SHELL-42: the Boolean's pieces meet within its tolerance, not exactly: joined end to end
            g = _region_on(surf, [_chained([Geom2dConvert.CurveToBSplineCurve_s(c) for c in w]) for w in wires])
        if g is not None:
            out.append(g)
    return out


def _edge_points(edge, k: int) -> list[np.ndarray]:
    """k + 1 points along an edge, in the edge's own direction in its wire."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.TopAbs import TopAbs_REVERSED

    c = BRepAdaptor_Curve(edge)
    f, l = c.FirstParameter(), c.LastParameter()
    pts = [_np(c.Value(f + (l - f) * i / k)) for i in range(k + 1)]
    return pts[::-1] if edge.Orientation() == TopAbs_REVERSED else pts


def _covers(fb, fa) -> bool:
    """Every point read along face A's edges has its foot on face B (B lies across the whole of A)."""
    from OCP.BRep import BRep_Tool
    from OCP.gp import gp_Pnt

    proj = sp._projector(fb)
    tol = max(BRep_Tool.Tolerance_s(fb), 1e-7)
    for w in [_outer_wire(fa), *_inner_wires(fa)]:
        for e in _wire_edges(w, fa):
            for p in _edge_points(e, FIT_EDGE_SAMPLES // 4):
                proj.Perform(gp_Pnt(*map(float, p)))
                if proj.NbPoints() < 1:
                    return False
                u, v = proj.LowerDistanceParameters()
                # SHELL-41: the foot's parameters in the face's own range (a closed face: a drafted tube)
                if not sp.foot_on_face(fb, u, v, tol):
                    return False
    return True


def _curves_of_b(fb, fa, box) -> list[list] | None:
    """Face B's outline and holes projected onto A's surface, as 2D curves in the fitted surface's parameters
    (outline first), or None. Points on a periodic surface are kept continuous with the one before, and the whole
    outline is moved by whole periods onto A's range."""
    from OCP.BRep import BRep_Tool
    from OCP.Geom2dAPI import Geom2dAPI_PointsToBSpline
    from OCP.gp import gp_Pnt, gp_Pnt2d
    from OCP.TColgp import TColgp_Array1OfPnt2d

    sa = BRep_Tool.Surface_s(fa)
    proj = sp._projector(fa)
    u0, u1, v0, v1 = box
    per_u = sa.UPeriod() if sa.IsUPeriodic() else None
    per_v = sa.VPeriod() if sa.IsVPeriodic() else None
    last = [0.5 * (u0 + u1), 0.5 * (v0 + v1)]

    def near(x: float, ref: float, per: float | None) -> float:
        return x if per is None else x + per * round((ref - x) / per)

    def points(w) -> list[np.ndarray] | None:
        """Each edge's points in A's parameters scaled to 0..1, end to end and closed."""
        out: list[np.ndarray] = []
        for e in _wire_edges(w, fb):
            uv = []
            for p in _edge_points(e, FIT_EDGE_SAMPLES):
                proj.Perform(gp_Pnt(*map(float, p)))
                if proj.NbPoints() < 1:
                    return None
                u, v = proj.LowerDistanceParameters()
                u, v = near(u, last[0], per_u), near(v, last[1], per_v)
                last[0], last[1] = u, v
                uv.append(((u - u0) / (u1 - u0), (v - v0) / (v1 - v0)))
            if out:
                uv[0] = tuple(out[-1][-1])
            out.append(np.array(uv))
        if not out or np.linalg.norm(out[-1][-1] - out[0][0]) > CHAIN_GAP:
            return None              # the outline did not close (it wound round a periodic surface)
        out[-1][-1] = out[0][0]
        return out

    def shifted(wires: list, per: float | None, axis: int, span: float) -> None:
        """Move the wires by whole periods onto A's range 0..1 (most overlap; a whole turn lands on it)."""
        if per is None:
            return
        step = per / span
        lo = min(float(c[:, axis].min()) for c in wires[0])
        hi = max(float(c[:, axis].max()) for c in wires[0])
        best = max(range(-3, 4), key=lambda k: (min(hi + k * step, 1.0) - max(lo + k * step, 0.0), -abs(k)))
        for w in wires:
            for c in w:
                c[:, axis] += best * step

    def wire(w):
        curves = []
        for uv in w:
            # points that coincide (a short edge sampled onto one spot) are one; under two points there is no
            # curve, and the degree is held under the point count - OpenCASCADE's fit corrupts memory otherwise
            # (a whole-process crash on a cyclone cone)
            keep = [np.asarray(uv[0], dtype=float)]
            for p in uv[1:]:
                if np.linalg.norm(np.asarray(p, dtype=float) - keep[-1]) > 1e-12:
                    keep.append(np.asarray(p, dtype=float))
            if len(keep) < 2:
                return None
            deg = min(3, len(keep) - 1)
            arr = TColgp_Array1OfPnt2d(1, len(keep))
            for i, (s, t) in enumerate(keep, 1):
                arr.SetValue(i, gp_Pnt2d(float(s), float(t)))
            fit = Geom2dAPI_PointsToBSpline(arr, deg, deg)
            if not fit.IsDone():
                return None
            curves.append(fit.Curve())
        return curves

    wires = [points(_outer_wire(fb))]
    if wires[0] is None:
        return None
    for w in _inner_wires(fb):
        wires.append(points(w))
        if wires[-1] is None:
            return None
    shifted(wires, per_u, 0, u1 - u0)
    shifted(wires, per_v, 1, v1 - v0)
    out = [wire(w) for w in wires]
    return None if any(c is None for c in out) else out


def _seamed(face, tol: float):
    """The face with its own coincident boundary edges sewn into one (a seam), when that leaves one face of the
    same area; else the face as it was."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing

    sw = BRepBuilderAPI_Sewing(tol)
    sw.Add(face)
    sw.Perform()
    out = _faces(sw.SewedShape())
    if len(out) == 1 and abs(_area(out[0]) - _area(face)) <= 1e-6 * _area(face):
        return out[0]
    return face


def _valid_faces(face) -> list:
    """The face when it is valid; else as OpenCASCADE's shape fixer leaves it, when that is valid; else none."""
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.ShapeFix import ShapeFix_Shape

    if BRepCheck_Analyzer(face).IsValid():
        return [face]
    fx = ShapeFix_Shape(face)
    fx.Perform()
    out = [f for f in _faces(fx.Shape()) if _area(f) > 0]
    return out if out and all(BRepCheck_Analyzer(f).IsValid() for f in out) else []


def fitted_fidelity(mid, fa, fb) -> tuple[float, float, int, float, float]:
    """A fitted mid-face read on a FIDELITY_SAMPLES grid: (the largest |dA - dB| / 2, its own units; the largest
    |dA - dB| / (dA + dB); points read; the thinnest and thickest dA + dB)."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.gp import gp_Pnt2d
    from OCP.TopAbs import TopAbs_IN

    a = BRepAdaptor_Surface(mid, True)
    u0, u1, v0, v1 = a.FirstUParameter(), a.LastUParameter(), a.FirstVParameter(), a.LastVParameter()
    worst, rel, n, lo, hi = 0.0, 0.0, 0, math.inf, 0.0
    k = FIDELITY_SAMPLES
    for i in range(k):
        for j in range(k):
            u, v = u0 + (u1 - u0) * (i + 0.5) / k, v0 + (v1 - v0) * (j + 0.5) / k
            if BRepClass_FaceClassifier(mid, gp_Pnt2d(u, v), 1e-9).State() != TopAbs_IN:
                continue
            vx = _vertex(_np(a.Value(u, v)))
            da, db = _dist(vx, fa), _dist(vx, fb)
            worst = max(worst, 0.5 * abs(da - db))
            rel = max(rel, abs(da - db) / (da + db) if da + db > 0 else math.inf)
            lo, hi = min(lo, da + db), max(hi, da + db)
            n += 1
    return worst, rel, n, lo, hi


#: a wall varies when its thickest point is more than WALL_VARIES thicker than its thinnest
WALL_VARIES = 0.01
#: SHELL-9b: a fitted mid-face's wall is read at WALL_SAMPLES x WALL_SAMPLES points inside it and WALL_EDGE_SAMPLES
#: along each of its edges (distance to A plus distance to B), and the record carries them, so the mesh can give
#: every node its own wall (a tapered wall meshed at its thickest point was 41 to 147% too stiff)
WALL_SAMPLES = 9
WALL_EDGE_SAMPLES = 8


def wall_samples(mid, fa, fb) -> list[list[float]]:
    """SHELL-9b: [x, y, z, wall] (own units) at points read inside the mid-face and along its edges."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.gp import gp_Pnt2d
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_IN
    from OCP.TopoDS import TopoDS

    a = BRepAdaptor_Surface(mid, True)
    u0, u1, v0, v1 = a.FirstUParameter(), a.LastUParameter(), a.FirstVParameter(), a.LastVParameter()
    pts = []
    k = WALL_SAMPLES
    for i in range(k):
        for j in range(k):
            u, v = u0 + (u1 - u0) * (i + 0.5) / k, v0 + (v1 - v0) * (j + 0.5) / k
            if BRepClass_FaceClassifier(mid, gp_Pnt2d(u, v), 1e-9).State() == TopAbs_IN:
                pts.append(_np(a.Value(u, v)))
    emap = _map(mid, TopAbs_EDGE)
    for i in range(1, emap.Extent() + 1):
        pts += _edge_points(TopoDS.Edge_s(emap.FindKey(i)), WALL_EDGE_SAMPLES)
    out = []
    for x in pts:
        v = _vertex(x)
        out.append([float(x[0]), float(x[1]), float(x[2]), _dist(v, fa) + _dist(v, fb)])
    return out


#: SHELL-43, A FINER FIT WHERE THE FIRST IS OFF THE MIDDLE: a free-form wall that curves between the
#: FIT_SAMPLES x FIT_SAMPLES midpoints (a blow-moulded tank's side, a duct's swept corner) had its fitted
#: mid-surface up to 5% of the wall off the middle between them, and the wall was thrown out (FIDELITY_SHARE,
#: 2%). The fit is made again through twice the points a side (33: a cubic fit's error falls 16 times, 5% to
#: 0.4% on that tank), FIT_REFINEMENTS times at most, and kept only when it holds the middle as any fitted
#: mid-face must. A wall whose first fit holds is fitted once, as before. Once, not twice: a fit through 65 a
#: side takes 5 to 7 s a pair.
FIT_REFINEMENTS = 1
FIT_OFF_MIDDLE = "the fitted mid-surface is off the middle"


def fitted_mid_refined(fa, fb, t_hint: float, fuzzy: float, *, wall_wide: bool = False) -> tuple[list, float, float, float, str]:
    """SHELL-43: fitted_mid, made again through twice the points a side while it is off the middle
    (FIT_REFINEMENTS times at most)."""
    n = FIT_SAMPLES
    got = fitted_mid(fa, fb, t_hint, fuzzy, wall_wide=wall_wide)
    for _ in range(FIT_REFINEMENTS):
        if got[0] or not got[4].startswith(FIT_OFF_MIDDLE):
            break
        n = 2 * n - 1
        got = fitted_mid(fa, fb, t_hint, fuzzy, wall_wide=wall_wide, samples=n)
    return got


def fitted_mid(fa, fb, t_hint: float, fuzzy: float, *, wall_wide: bool = False,
               samples: int | None = None) -> tuple[list, float, float, float, str]:
    """SHELL-9: the fitted mid-faces of faces fa, fb ([] when none can be made, with why), and the wall's thinnest,
    thickest and mean thickness over them (own units). `t_hint`: the wall as read by the pair test. `samples`:
    the midpoints a side (FIT_SAMPLES when not given; SHELL-43 asks for more)."""
    from OCP.Approx import Approx_IsoParametric
    from OCP.BRep import BRep_Tool
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.BRepTools import BRepTools
    from OCP.GeomAPI import GeomAPI_PointsToBSplineSurface
    from OCP.gp import gp_Pnt, gp_Pnt2d
    from OCP.TColgp import TColgp_Array2OfPnt
    from OCP.TopAbs import TopAbs_IN, TopAbs_ON

    box = BRepTools.UVBounds_s(fa)
    u0, u1, v0, v1 = box
    if not all(math.isfinite(x) for x in box) or u1 <= u0 or v1 <= v0:
        return [], 0.0, 0.0, 0.0, "a face without bounds"
    sa = BRep_Tool.Surface_s(fa)
    pa_proj, pb_proj = sp._projector(fa), sp._projector(fb)
    n = FIT_SAMPLES if samples is None else int(samples)
    grid = TColgp_Array2OfPnt(1, n, 1, n)
    walls = np.zeros((n, n))
    for i in range(n):
        for j in range(n):
            p = sa.Value(u0 + (u1 - u0) * i / (n - 1), v0 + (v1 - v0) * j / (n - 1))
            got = _midpoint(pa_proj, pb_proj, _np(p))
            if got is None:
                return [], 0.0, 0.0, 0.0, "a point of the wall has no midpoint"
            m, w = got
            grid.SetValue(i + 1, j + 1, gp_Pnt(*map(float, m)))
            walls[i, j] = w
    # a cubic interpolation through the midpoints (an approximation of higher degree waved between them: a twisted
    # strap's mid-surface came out 14 times its area)
    fit = GeomAPI_PointsToBSplineSurface()
    fit.Interpolate(grid, Approx_IsoParametric)
    if not fit.IsDone():
        return [], 0.0, 0.0, 0.0, "no surface could be fitted through the midpoints"
    surf = fit.Surface()
    wires_a = _curves_of_a(fa, box)
    if _covers(fb, fa):
        region = _region_on(surf, wires_a)
        if region is None:
            return [], 0.0, 0.0, 0.0, "the face's outline could not be laid on the fitted surface"
        faces = [region]
    else:
        wires_b = _curves_of_b(fb, fa, box)
        faces = _overlap_2d(wires_a, wires_b, surf, 1e-6) if wires_b is not None else []
        # SHELL-43: an overlap under a tenth of the wall wide is no mid-face (SHELL-16's sliver): where B's
        # outline, laid on A's surface, runs along A's own edge, the flat overlap can come back as slivers
        # alone, and read finely enough a sliver lies in the middle of its wall
        faces = [f for f in faces if width_of(f) >= SLIVER_WALLS * t_hint]
        if not faces:
            return [], 0.0, 0.0, 0.0, "the two faces do not overlap"
    from OCP.BRepLib import BRepLib

    for f in faces:
        BRepLib.BuildCurves3d_s(f)
    if surf.IsUClosed() or surf.IsVClosed():
        # a wall closed round (a drafted tube): the fitted face's two sides along the seam are one edge
        faces = [_seamed(f, 1e-4 * t_hint) for f in faces]
    faces = [g for f in faces for g in _valid_faces(f)]
    if not faces:
        return [], 0.0, 0.0, 0.0, "the fitted mid-face is not a valid face"
    read = [walls[i, j] for i in range(n) for j in range(n)
            if any(BRepClass_FaceClassifier(f, gp_Pnt2d(i / (n - 1), j / (n - 1)), 1e-9).State()
                   in (TopAbs_IN, TopAbs_ON) for f in faces)]
    worst_rel, lo, hi = 0.0, math.inf, 0.0
    for f in faces:
        _w, rel, _n, flo, fhi = fitted_fidelity(f, fa, fb)
        worst_rel = max(worst_rel, rel)
        lo, hi = min(lo, flo), max(hi, fhi)
    if worst_rel > FIDELITY_SHARE:
        return [], 0.0, 0.0, 0.0, (f"{FIT_OFF_MIDDLE} by {100 * worst_rel:.1f}% of the wall")
    if not read and not math.isfinite(lo):
        return [], 0.0, 0.0, 0.0, "no point of the fitted mid-surface could be read"
    read = read or [lo, hi]
    lo, hi = min(lo, *read), max(hi, *read)
    # a fitted mid-face is itself a few walls wide (as a shell sheet is, SHELL-2): a narrower one is a local feature
    # of the wall beside it (a flat dimple 1.4 walls wide in a printed cylinder's side), which that wall's own
    # mid-face runs across when it is joined
    # ... unless its WALL is wide (SHELL-2b): a strip of a wall split lengthwise is one piece of a wide wall
    if not wall_wide and width_of(_compound(faces)) < hi / fit_width_ratio():
        return [], 0.0, 0.0, 0.0, "it is narrower than four walls (a local feature of the wall beside it)"
    return faces, float(lo), float(hi), float(np.mean(read)), ""


# ---------------------------------------------------------------------- offset free-form skins ----
#: SHELL-50, TWO FREE-FORM SKINS A WALL APART: a stamped or drawn panel's two skins are two B-spline faces about one
#: wall apart (one made by offsetting the other, or both fitted through points a wall apart). Two things lost them:
#:   - an even pair's mid-face is where its two half-offsets overlap (mid_faces): a Boolean common of two different
#:     free-form surfaces lying on each other. On a 153 x 103-pole panel skin it ran past the 1800 s extraction
#:     deadline (3 stamped panels of the board: no mesh);
#:   - a skin pair that is not quite even (the skins fitted through points a wall apart wave between them: 1.44 to
#:     1.59 mm on a 1.5 mm panel, their normals turning up to 9 degrees) is a tapered wall (SHELL-9), whose mid-face is
#:     fitted through 17 x 17, then 33 x 33 midpoints; a bead or a swage narrower than that grid was missed and the fit
#:     lay up to 65% of the wall off the middle: no mid-face (4 stamped panels: "no two faces run side by side").
#: Such a pair - both faces open B-splines (or Beziers) - has its mid-face made as the OFFSET of one skin (the smaller,
#: A) by half its mean wall toward the other: the offset carries every bead, dimple and swage of A exactly, however
#: fine. It is bounded as a fitted mid-face is, in A's parameters (worked out flat, SHELL-9 and SHELL-42): A's own
#: outline when B lies across all of A, else where A's outline and B's (projected onto A) overlap. It is kept only
#: when every point read on it lies within OFFSET_OFF_MIDDLE of the middle of its wall (|dA - dB| / (dA + dB): the
#: mid-face at most 5% of the wall off the middle, which moves a shell's bending stiffness about it by under 3%,
#: 12 (e / t)^2) and the wall read on it varies by at most OFFSET_VARIES; an uneven pair's thickness is then carried
#: point by point (SHELL-9b) as a fitted one's is. An even pair tries this first and the overlap of its two
#: half-offsets after it; a tapered pair tries it after its fitted mid-face is off the middle.
OFFSET_SKINS = True
OFFSET_OFF_MIDDLE = 0.10
OFFSET_VARIES = 0.15


def open_bspline(face):
    """SHELL-50: the face's surface (placed) as a B-spline when it is one (a Bezier is converted) and is open both
    ways - not periodic, not closed; else None."""
    from OCP.BRep import BRep_Tool
    from OCP.Geom import Geom_BezierSurface, Geom_BSplineSurface
    from OCP.GeomConvert import GeomConvert

    s = BRep_Tool.Surface_s(face)
    if isinstance(s, Geom_BezierSurface):
        s = GeomConvert.SurfaceToBSplineSurface_s(s)
    if not isinstance(s, Geom_BSplineSurface):
        return None
    if s.IsUPeriodic() or s.IsVPeriodic() or s.IsUClosed() or s.IsVClosed():
        return None
    return s


#: SHELL-50c: an EVEN skin pair is read as an offset only when a skin has at least OFFSET_EVEN_POLES poles: the overlap
#: of two half-offsets (mid_faces) stalled on 153 x 103 = 15,759-pole skins (past the 1800 s deadline) and meshes
#: well on small ones (a hat rail's bends and joggles: read as offsets, their joins left points where an outline
#: closed - degenerated edges on the flat faces beside them - and gmsh stopped on them), so a small even pair is read
#: exactly as before
OFFSET_EVEN_POLES = 5000


def big_skins(fa, fb) -> bool:
    """SHELL-50c: has either open B-spline skin at least OFFSET_EVEN_POLES poles?"""
    for f in (fa, fb):
        s = open_bspline(f)
        if s is not None and s.NbUPoles() * s.NbVPoles() >= OFFSET_EVEN_POLES:
            return True
    return False


def offset_skins(fa, fb) -> bool:
    """SHELL-50: are faces fa, fb two open free-form skins (both open B-splines or Beziers)?"""
    return OFFSET_SKINS and open_bspline(fa) is not None and open_bspline(fb) is not None


def _unit_params(s, box):
    """A copy of B-spline surface `s` whose parameters are its own scaled by `box` (u0, u1, v0, v1) to 0..1: its knots
    moved by the same affine map, the surface itself unchanged."""
    from OCP.TColStd import TColStd_Array1OfReal

    c = s.Copy()
    u0, u1, v0, v1 = box
    for n, get, put, lo, span in ((c.NbUKnots(), c.UKnot, c.SetUKnots, u0, u1 - u0),
                                  (c.NbVKnots(), c.VKnot, c.SetVKnots, v0, v1 - v0)):
        arr = TColStd_Array1OfReal(1, n)
        for i in range(1, n + 1):
            arr.SetValue(i, (get(i) - lo) / span)
        put(arr)
    return c


def _skin_walls(fa, fb, tol: float) -> tuple[list[float], list[tuple[float, float, float]]]:
    """SHELL-50: the wall read from points of A (SHELL-40's grid) to their feet on B itself - [distances], and
    [(u, v, side)] where `side` is +1 when B lies along A's surface normal (dU x dV) there, -1 against it."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepLProp import BRepLProp_SLProps
    from OCP.GeomAdaptor import GeomAdaptor_Surface
    from OCP.GeomLProp import GeomLProp_SLProps

    sa = BRepAdaptor_Surface(fa, True)
    raw = GeomAdaptor_Surface(BRep_Tool.Surface_s(fa))
    proj = sp._projector(fb)
    tol_b = max(BRep_Tool.Tolerance_s(fb), 1e-9)
    walls, sides = [], []
    for u, v in sp.face_grid(fa, sa, tol):
        pa = BRepLProp_SLProps(sa, u, v, 1, 1e-9)
        p = pa.Value()
        proj.Perform(p)
        if proj.NbPoints() < 1:
            continue
        ub, vb = proj.LowerDistanceParameters()
        if not sp.foot_on_face(fb, ub, vb, tol_b):
            continue
        q = proj.NearestPoint()
        g = GeomLProp_SLProps(raw.Surface(), u, v, 1, 1e-9)
        if not g.IsNormalDefined():
            continue
        n = g.Normal()
        d = (q.X() - p.X()) * n.X() + (q.Y() - p.Y()) * n.Y() + (q.Z() - p.Z()) * n.Z()
        walls.append(float(proj.LowerDistance()))
        sides.append((u, v, 1.0 if d > 0 else -1.0))
    return walls, sides


def offset_mid(fa, fb, t_hint: float, fuzzy: float) -> tuple[list, float, float, float, str]:
    """SHELL-50: the mid-faces of two free-form skins fa (A, whose outline bounds it) and fb, as A's offset by half
    their mean wall toward B ([] when none is kept, with why), and the wall's thinnest, thickest and mean over them
    (own units). `t_hint`: the wall as the pair test read it."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepLib import BRepLib
    from OCP.BRepTools import BRepTools
    from OCP.Geom import Geom_OffsetSurface

    base = open_bspline(fa)
    if base is None or open_bspline(fb) is None:
        return [], 0.0, 0.0, 0.0, "the faces are not two open free-form skins"
    box = BRepTools.UVBounds_s(fa)
    u0, u1, v0, v1 = box
    if not all(math.isfinite(x) for x in box) or u1 <= u0 or v1 <= v0:
        return [], 0.0, 0.0, 0.0, "a face without bounds"
    walls, sides = _skin_walls(fa, fb, max(BRep_Tool.Tolerance_s(fa), 1e-9))
    if len(walls) < sp.TAPER_MIN_POINTS:
        return [], 0.0, 0.0, 0.0, "too few points of the faces face each other"
    lo_r, hi_r = min(walls), max(walls)
    if lo_r <= 0 or hi_r > lo_r * (1.0 + OFFSET_VARIES):
        return [], 0.0, 0.0, 0.0, f"the wall varies by {100 * (hi_r / lo_r - 1.0) if lo_r > 0 else math.inf:.0f}%"
    side = [s for _u, _v, s in sides]
    if abs(sum(side)) < len(side):
        return [], 0.0, 0.0, 0.0, "the other face lies on both sides of it"
    half = 0.5 * float(np.mean(walls))
    unit = _unit_params(base, box)
    try:
        surf = Geom_OffsetSurface(unit, side[0] * half)
    except Exception:  # noqa: BLE001 - OCC: "Offset with no C1 Surface" (a C0 knot, a crease or none at it)
        # SHELL-50e: the skin made C1 within OFFSET_SMOOTH_WALLS of itself, on the same parameters (its outline's
        # curves still lie on it), and offset as ONE face
        smooth = _c1_of(unit, OFFSET_SMOOTH_WALLS * t_hint)
        try:
            if smooth is None:
                raise ValueError("not made C1")
            surf = Geom_OffsetSurface(smooth, side[0] * half)
        except Exception:  # noqa: BLE001 - a real crease: refused, the next maker tries (or pieces, when allowed)
            return _offset_mid_c1(fa, fb, t_hint, fuzzy)
    wires_a = _curves_of_a(fa, box)
    if _covers(fb, fa):
        region = _region_on(surf, wires_a)
        faces = [region] if region is not None else []
    else:
        wires_b = _curves_of_b(fb, fa, box)
        faces = _overlap_2d(wires_a, wires_b, surf, 1e-6) if wires_b is not None else []
    faces = [f for f in faces if width_of(f) >= SLIVER_WALLS * t_hint]
    if not faces:
        return [], 0.0, 0.0, 0.0, "the two faces do not overlap"
    for f in faces:
        BRepLib.BuildCurves3d_s(f)
    faces = [g for f in faces for g in _valid_faces(f)]
    if not faces:
        return [], 0.0, 0.0, 0.0, "the offset mid-face is not a valid face"
    worst_rel, lo, hi = 0.0, lo_r, hi_r
    for f in faces:
        _w, rel, _n, flo, fhi = fitted_fidelity(f, fa, fb)
        worst_rel = max(worst_rel, rel)
        lo, hi = min(lo, flo), max(hi, fhi)
    if worst_rel > OFFSET_OFF_MIDDLE:
        return [], 0.0, 0.0, 0.0, f"the offset mid-surface is off the middle by {100 * worst_rel:.1f}% of the wall"
    return faces, float(lo), float(hi), float(np.mean(walls)), ""


#: SHELL-50d, A SKIN WITH A C0 KNOT IS OFFSET IN PIECES. OCC offsets only a surface that is C1 everywhere; a B-spline
#: skin with a knot of full multiplicity and the least crease at it (IGES writes many) was refused outright ("Offset
#: with no C1 Surface") and the pair went to the half-offsets' overlap, whose mid-face the cut to where both skins are
#: then took 20 to 76% of (a customer part: 3 of the 4 mid-faces put back). So skin A is divided at its C0 knots
#: (ShapeUpgrade_ShapeDivideContinuity to C1) and each piece is offset as one skin, against the same B; the pieces'
#: mid-faces meet across each crease within half the wall times the crease's angle (the sewing and the junctions close
#: that). Any piece refused: the whole pair refused, as before.
OFFSET_C0_PIECES = False
#: SHELL-50e, A SKIN WITH C0 KNOTS IS MADE C1, NEVER CUT AT THEM. CAD exports of fillets and lofts are often B-splines
#: whose knots are C0 every millimetre or so, with no crease or the least one at them. Cut at every such knot
#: (SHELL-50d), a 424 mm2 band came back as twelve and a half 1 mm strips - its own face each, each meshed as its own
#: row (the customer part: 9 pairs, 117 faces under 50 mm2, the band round the opening stacked thin rows). So the skin
#: is approximated by a C1 B-spline on the same parameters within OFFSET_SMOOTH_WALLS of the wall and offset whole;
#: where that cannot be done (a real crease) the offset maker refuses the pair and the next maker makes it. SHELL-50d's
#: pieces are off (OFFSET_C0_PIECES): a maker never returns pieces of one smooth face
OFFSET_SMOOTH_WALLS = 0.01


def _c1_of(surf, tol: float):
    """A C1 B-spline within `tol` of `surf` on its own parameters, or None."""
    from OCP.GeomAbs import GeomAbs_C1
    from OCP.GeomConvert import GeomConvert_ApproxSurface

    try:
        ap = GeomConvert_ApproxSurface(surf, float(tol), GeomAbs_C1, GeomAbs_C1, 8, 8, 400, 1)
    except Exception:  # noqa: BLE001 - not approximated
        return None
    if not ap.HasResult() or ap.MaxError() > tol:
        return None
    got = ap.Surface()
    if int(got.Continuity().value) < int(GeomAbs_C1.value):
        return None
    return got


def _offset_mid_c1(fa, fb, t_hint: float, fuzzy: float) -> tuple[list, float, float, float, str]:
    """SHELL-50d: offset_mid of skin A divided at its C0 knots, piece by piece (same return)."""
    from OCP.GeomAbs import GeomAbs_C1
    from OCP.ShapeUpgrade import ShapeUpgrade_ShapeDivideContinuity

    refused = (([], 0.0, 0.0, 0.0, "the skin is not C1 (a crease at a knot) and could not be offset in pieces"))
    if not OFFSET_C0_PIECES:
        return refused
    div = ShapeUpgrade_ShapeDivideContinuity(fa)
    div.SetBoundaryCriterion(GeomAbs_C1)
    div.SetPCurveCriterion(GeomAbs_C1)
    div.SetSurfaceCriterion(GeomAbs_C1)
    if not div.Perform():
        return refused
    pieces = _faces(div.Result())
    if len(pieces) < 2:
        return refused
    out: list = []
    lo, hi, means, areas = math.inf, 0.0, [], []
    for p in pieces:
        base = open_bspline(p)
        if base is None or int(base.Continuity().value) < int(GeomAbs_C1.value):
            return refused
        got, plo, phi, mean, why = offset_mid(p, fb, t_hint, fuzzy)
        if not got:
            return [], 0.0, 0.0, 0.0, f"a piece of the skin between its creases: {why}"
        out += got
        lo, hi = min(lo, plo), max(hi, phi)
        means.append(mean)
        areas.append(abs(_area(p)))
    return out, float(lo), float(hi), float(np.average(means, weights=areas)), ""


# ----------------------------------------------------------------- every plate is a shell ----
#: SHELL-23, EVERY PLATE IS A SHELL (10 Nov, the founder's call: a shell is only ever made because the user asked
#: for one in words, and their request beats our accuracy minimums - warn, do not refuse). A sheet that fails
#: SHELL-2's thin rule (10 walls across, 4 wide) is still a shell when it is PLATE-LIKE:
#:   - it is at least 1 / sp.PLATE_WIDTH_RATIO (2) walls wide, read on its own mid-faces: the narrower of width_of
#:     and its widest place (inscribed_width: the largest circle that fits in a mid-face, holes counted, so a
#:     flange ring reads its radial width and a frame its bars). Narrower, the pair of faces across its width is
#:     nearly as close as the pair across its thickness - a bar or a block, with no one mid-surface - and the shell
#:     mesh's four elements across it would each be under half the wall (SHMESH-1 against SHMESH-2's floor);
#:   - at least PLATE_FLAT_SHARE of its mid-surface is flat or gently curved: a wall round a radius under
#:     PLATE_CURVE_WALLS of its thickness (a bush, a nut, a hollow boss: its bore under three walls across) is a
#:     thick ring, which no shell stands for. A tight bend rides with the flat plates it joins, as in SHELL-2;
#:   - each of its pairs is NO PAD ON A THINNER WALL: neither of its faces is also a side of a shell wall under half
#:     its thickness (SHELL-23c; a step up to twice the wall is a shell). A
#:     pad, a boss or a land standing on a plate shares the plate's far face; it is thicker metal on that plate, not
#:     a plate of its own, and stays solid as it did (two plates stacked are a lap, SHELL-8, as before);
#:   - and each of its pairs has its mid-face IN THE METAL (PLATE_METAL_SHARE of the points read on it): two faces
#:     that look at each other across a gap (a channel's two flanges, across its open side) are no wall.
#: What fails stays as it was: thick (a side only of walls that are no plate) or solid.
#: AND THE BODY MUST BE MOSTLY PLATE: the plates SHELL-23 finds in a body are kept only when the body's shell walls,
#: the thin ones and these, then hold at least PLATE_BODY_SHARE of its metal - its sewn mid-faces times their walls
#: over its volume, MIXED-4's measure and MIXED-4's half. A plate with a lump on it is a shell with a solid region;
#: a lump with a tab on it is a lump, and a shell of the tab alone would be a scrap of the part. Under that share
#: the body is read again without its plates: left exactly as it was. The line is drawn twice: before any join on
#: the bare mid-faces (PLATE_BODY_QUICK, half too: junction metal is not in them, so a body of short thick walls
#: that is half junction is left as it was), and after the joins on the sewn shell. Measured on the dev set with the
#: first line at a quarter: of 7 parts whose bare mid-faces hold a quarter to a half, 5 shelled well and 2 that
#: meshed before lost their mesh (gmsh could not close a boundary where the short walls join). So it stays at half
#: until those junctions mesh.
#: AND THEY MUST JOIN (PLATE_OPEN_GUARD): a body whose new plates leave edges open where they meet its other walls
#: is read again without them, and keeps the reading with fewer open edges - so a body that sewed shut before
#: still does, and the plates that would hang loose stay solid, said in a note.
EVERY_PLATE = True
#: SHELL-23b (11 Nov): THE BODY SHARE IS OFF (0). It refused the plates of bodies whose plates hold under half their
#: metal, and was the guard behind most of the thin-wall skin still missed: on 282 lab and real parts, 24 files and
#: 14.0 of the 18.5 file-shares (the walls stream's skin measure), among them plates 7 walls wide and 14 long on a thick
#: body. A plate on a lump is a shell with a solid region, as a thin plate on a lump always was (SHELL-2 never had
#: this guard). The two parts it was kept for - 2 frames whose short plates the mesher could not close - are made by
#: SHELL-26 instead (the shell without those plates, said).
PLATE_BODY_SHARE = 0.0
PLATE_BODY_QUICK = 0.0
#: SHELL-23c (11 Nov): A STEP IS NO PAD. A wall one of whose faces is a side of a thinner shell wall is a pad (it
#: stands on that wall) only when it is more than PAD_STEP_WALLS of that wall thick: its mid-plane then lies outside
#: the thinner wall's metal, and SHELL-7 could not lay the thinner wall onto it with an offset inside its own wall. Up
#: to that, it is a thickness step flush on one side (a doubler, a land, a thicker band): a shell, the thinner wall
#: snapped onto its mid-plane with its offset (SHELL-7), as industry models a one-sided step.
PAD_STEP_WALLS = 2.0
PLATE_OPEN_GUARD = True
PLATE_PASS_SLACK = 1.5
#: SHELL-61: False - the plate passes are no longer skipped by the clock (True: as before, skipped with under
#: PLATE_PASS_SLACK x the time spent left in the work budget); CLOSING_TIMED the same for SHELL-30 and SHELL-22
PLATE_PASS_TIMED = False
CLOSING_TIMED = False
PLATE_FLAT_SHARE = 0.5
PLATE_CURVE_WALLS = 2.0
PLATE_METAL_SHARE = 0.9
PLATE_METAL_SAMPLES = 7
#: SHELL-64 (23 Nov): A HOLLOW SECTION IS NOT A WALL ACROSS ITS DEPTH. A closed tube - a square tube of a welded or
#: mitred frame - has two thin walls top and bottom and two side walls standing between them. Rays fired from its top
#: face down through a side wall run the whole depth in metal and leave through the bottom face (a fifth of them on a
#: 30 x 3 mm tube), so the top and bottom faces read as one even wall as thick as the tube is deep, and SHELL-2 made a
#: mid-plane through the middle of the tube (6 of 12 square-tube frames of the development set: their shell held 5.5
#: to 7.4 times the part's metal, with 800 to 3,600 open element edges). A pair SHELL-2 calls thin is no wall when a
#: face of it is also a side of a shell wall under 1 / PAD_STEP_WALLS of its thickness AND its mid-faces are under
#: PLATE_METAL_SHARE in the metal (SHELL-23's own two tests): the space between its faces is mostly hollow. A step,
#: a doubler or a land (its middle in metal) is not touched; nor is any pair without a thinner wall on its faces.
HOLLOW_ACROSS = True
#: ... read on a HOLLOW_SAMPLES x HOLLOW_SAMPLES grid: a frame's mid-face is a ring of bars a tube wide, which
#: SHELL-23's 7 x 7 grid can miss (a 700 x 400 mitred frame of 30 mm tube: all its points fell on the side walls)
HOLLOW_SAMPLES = 48
HOLLOW_WHY = "its two faces look at each other across a hollow section, not across metal"
#: the widest place of a mid-face is looked for on a PLATE_WIDTH_SAMPLES grid over its parameters, then closed in on
#: by PLATE_WIDTH_STEPS halvings of the grid's step (a fixed search: the same answer twice)
PLATE_WIDTH_SAMPLES = 15
PLATE_WIDTH_STEPS = 8


#: SHELL-65, A THIN WALL IS WIDE IN ITS METAL, NOT ONLY BY ITS OUTLINE: SHELL-2 reads a sheet's width from its outline
#: (width_of: its box and 4 x area / OUTER perimeter, its holes not counted), so a ring of bar - a 6 x 6 mm lip round a
#: 200 x 180 mm plate - read as wide as its outline and passed as a thin wall 6 mm thick, and its mid-surface held 29 to
#: 47% more metal than the part (the plate-with-lip development parts, volume check False). A sheet SHELL-2 calls thin
#: must also be at least 1 / PLATE_WIDTH_RATIO of its walls wide at its widest place (inscribed_width, SHELL-23's
#: measure) on some mid-face of it; a face whose area over its whole outline (every hole counted) already reaches that
#: is wide without the measure (a region holds a circle about that wide), so the measure is paid only on narrow faces.
THIN_WIDEST = True


def wide_somewhere(faces: list, need: float) -> bool:
    """SHELL-65: some face of `faces` is at least `need` wide at its widest place (own units). A face whose area over
    its whole outline reaches `need` is wide without inscribed_width; a face that cannot be measured counts wide."""
    for f in faces:
        try:
            per = _length(f)
            if per > 0 and _area(f) / per >= need:
                return True
            if inscribed_width(f) >= need * (1.0 - 1e-9):
                return True
        except Exception as exc:  # noqa: BLE001 - read as before SHELL-65
            logger.debug("shell: a face's widest place could not be read (%s)", exc)
            return True
    return False


def inscribed_width(face) -> float:
    """SHELL-23: a face's WIDEST PLACE, its own units: twice the largest distance from a point inside it to its
    outline, every hole's edge counted - the diameter of the largest circle that fits in it. A strip reads its
    width, a square its side, a ring its radial width, a frame its bars, a plate with a narrow neck its wide part."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.gp import gp_Pnt2d
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_IN
    from OCP.TopoDS import TopoDS

    emap = _map(face, TopAbs_EDGE)
    outline = _compound([TopoDS.Edge_s(emap.FindKey(i)) for i in range(1, emap.Extent() + 1)])
    a = BRepAdaptor_Surface(face, True)
    u0, u1, v0, v1 = a.FirstUParameter(), a.LastUParameter(), a.FirstVParameter(), a.LastVParameter()
    if not all(math.isfinite(x) for x in (u0, u1, v0, v1)):
        return 0.0

    def clear(u: float, v: float) -> float:
        if BRepClass_FaceClassifier(face, gp_Pnt2d(u, v), 1e-9).State() != TopAbs_IN:
            return -1.0
        return _dist(_vertex(_np(a.Value(u, v))), outline)

    k = PLATE_WIDTH_SAMPLES
    du, dv = (u1 - u0) / k, (v1 - v0) / k
    best, at = -1.0, None
    for i in range(k):
        for j in range(k):
            u, v = u0 + du * (i + 0.5), v0 + dv * (j + 0.5)
            d = clear(u, v)
            if d > best:
                best, at = d, (u, v)
    if at is None:
        return 0.0
    for _ in range(PLATE_WIDTH_STEPS):
        du, dv = du / 2.0, dv / 2.0
        moved = True
        while moved:
            moved = False
            for su, sv in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)):
                d = clear(at[0] + su * du, at[1] + sv * dv)
                if d > best * (1.0 + 1e-12):
                    best, at, moved = d, (at[0] + su * du, at[1] + sv * dv), True
                    break
    return 2.0 * max(best, 0.0)


def _metal_grid(face, k: int) -> list:
    """metal_share's points: a k x k grid over the face's parameters, the ones inside it."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.gp import gp_Pnt2d
    from OCP.TopAbs import TopAbs_IN

    a = BRepAdaptor_Surface(face, True)
    u0, u1, v0, v1 = a.FirstUParameter(), a.LastUParameter(), a.FirstVParameter(), a.LastVParameter()
    pts = []
    if all(math.isfinite(x) for x in (u0, u1, v0, v1)):
        for i in range(k):
            for j in range(k):
                u, v = u0 + (u1 - u0) * (i + 0.5) / k, v0 + (v1 - v0) * (j + 0.5) / k
                if BRepClass_FaceClassifier(face, gp_Pnt2d(u, v), 1e-9).State() == TopAbs_IN:
                    pts.append(_np(a.Value(u, v)))
    return pts


def metal_share(face, solid: _Solid, k: int = PLATE_METAL_SAMPLES, grid: list | None = None) -> float:
    """SHELL-23: the share of the points read on a mid-face (a k x k grid over its parameters, PLATE_METAL_SAMPLES
    unless told, the ones inside it; its inner point when the grid misses it) that lie in the body's metal. `grid`:
    those grid points when already read (_metal_grid)."""
    pts = list(grid) if grid is not None else _metal_grid(face, k)
    if len(pts) < 3:
        q = _inner_point(face)
        if q is not None:
            pts.append(np.asarray(q, float))
    if not pts:
        return 0.0
    return sum(1 for p in pts if solid.inside(p)) / len(pts)


def across_hollow(pairs: list, mids: list, metal_of) -> list[int]:
    """SHELL-64: the shell pairs read across a hollow section - a face of them is also a side of a shell wall under
    1 / PAD_STEP_WALLS of their thickness and their mid-faces are under PLATE_METAL_SHARE in the metal - made no wall
    (shell False, why HOLLOW_WHY). `metal_of(pair)` gives the pair's body metal (a _Solid). Returns their indexes."""
    thinnest: dict[int, float] = {}
    for pr in pairs:
        if pr.shell:
            for k in (pr.a, pr.b):
                thinnest[k] = min(thinnest.get(k, math.inf), pr.thickness)
    dropped: list[int] = []

    def read(pr) -> bool:
        return pr.shell and any(thinnest.get(k, math.inf) * PAD_STEP_WALLS < pr.thickness * (1.0 - sp.EVEN_SHARE)
                                for k in (pr.a, pr.b))

    # the mid-faces' grid points, read ahead on several cores (FORK MAP: each exactly as metal_share reads them)
    ahead = [mids[k].face for pr in pairs if read(pr) for k in pr.mids]
    grids = {id(f): g for f, g in zip(ahead, fork_map(lambda f: _metal_grid(f, HOLLOW_SAMPLES), ahead,
                                                      what="mid-face grids"), strict=True)}
    for i, pr in enumerate(pairs):
        if not read(pr):
            continue
        faces_i = [mids[k].face for k in pr.mids]
        area_i = sum(_area(f) for f in faces_i)
        if area_i <= 0:
            continue
        solid = metal_of(pr)
        share = sum(_area(f) * metal_share(f, solid, HOLLOW_SAMPLES, grids.get(id(f))) for f in faces_i)
        if share >= PLATE_METAL_SHARE * area_i:
            continue
        pr.shell, pr.why = False, HOLLOW_WHY
        dropped.append(i)
    return dropped


def _outer_normal(face) -> np.ndarray | None:
    """A planar face's unit normal pointing OUT of the body it bounds; None for any other surface."""
    from OCP.TopAbs import TopAbs_REVERSED

    pl = _plane(face)
    if pl is None:
        return None
    return -pl[1] if face.Orientation() == TopAbs_REVERSED else pl[1]


def _outline_points(face, k: int = 6) -> list[np.ndarray]:
    """Points along every edge of a face (k along each), for its extent in a direction."""
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopoDS import TopoDS

    emap = _map(face, TopAbs_EDGE)
    return [x for i in range(1, emap.Extent() + 1) for x in _edge_points(TopoDS.Edge_s(emap.FindKey(i)), k)]


#: SHELL-24, A SHORT TAPERED PLATE IS ONE FLAT PLATE AT ITS MEAN THICKNESS (a rolled section's flange: a channel's,
#: an S or IPN beam's, a tee's cut from one). Two PLANES turned from each other by at most sp.TAPER_DEG, the wall no
#: more than FLAT_TAPER_WALLS of its mean thickness long ALONG its taper:
#:   - its mid-face is flat, parallel to the larger of its two faces (the flange's flat outside: the datum) and half
#:     the mean thickness inside it. That is the plate every section table, hand check and solver property card
#:     assumes; a wall that short does not bend along its taper as a plate, it carries load in its own plane, where
#:     only its area and its distance from the section's middle count - and the mean thickness keeps both;
#:   - the MEAN THICKNESS is read on the two planes at the middle of the wall's whole length along the taper: from
#:     the face of the wall it grows out of (the next flat face past its root fillet: the web's) to its own end face
#:     (past its toe round). The wall is linear between, so that is its mean over that length - what the section
#:     tables call the flange thickness;
#:   - it covers the datum face's own outline, so it runs to the wall's true end under a rounded toe, and stops at
#:     the smaller face's end on a side where another wall begins (SHELL-3 carries it on to that wall's mid-plane).
#: A longer tapered wall (a wedge, a drafted side, a printed cone) keeps SHELL-9's fitted mid-surface and its true
#: thickness at every node: it bends along its taper, where stiffness goes with the cube of the thickness. So does a
#: tapered wall under two of its walls wide (no plate by SHELL-23): it is read exactly as before.
FLAT_TAPER = True
FLAT_TAPER_WALLS = 10.0
#: The wall a flat tapered plate is meshed at: "mean" - one thickness, the mean (the section table's; the default) -
#: or "true" - the flat face keeps its place, and every node gets the wall's own thickness there (the record carries
#: SHELL-9b's readings, taken on the two planes). Measured both ways in the design note (2.2.2).
FLAT_TAPER_WALL = "mean"
#: the next flat face past the smaller face's end bounds the wall when it lies within this many mean walls of it
#: (SHELL-2's largest blend, as RIM_WALLS) and faces along the taper within FLAT_BOUND_DEG
FLAT_BOUND_WALLS = 2.0
FLAT_BOUND_DEG = 45.0


def flat_mid(ka: int, kb: int, faces: list, kinds: list[str], neighbours: list[set[int]], fuzzy: float):
    """SHELL-24: the flat mid-face(s) of the tapered pair of PLANAR faces ka, kb (indices into `faces`), or None
    when the pair is not such a wall (not two planes, no taper, longer along its taper than FLAT_TAPER_WALLS).
    Returns (faces, thinnest, thickest, mean thickness, datum index) in the shape's own units; the thinnest and
    thickest are read at the two ends of the wall's whole length."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon, BRepBuilderAPI_Transform
    from OCP.gp import gp_Pnt, gp_Trsf, gp_Vec

    if kinds[ka] != "plane" or kinds[kb] != "plane":
        return None
    a, b = (ka, kb) if _area(faces[ka]) >= _area(faces[kb]) else (kb, ka)
    na, nb = _outer_normal(faces[a]), _outer_normal(faces[b])
    if na is None or nb is None:
        return None
    oa, ob = _plane(faces[a])[0], _plane(faces[b])[0]
    c = float(np.dot(na, nb))
    if c >= -math.cos(math.radians(sp.TAPER_DEG + 1.0)):
        return None
    grad = (nb - c * na) / c                    # how fast the wall thickens along the datum plane
    slope = float(np.linalg.norm(grad))
    if slope < 1e-9:
        return None
    g = grad / slope                            # ... and the way it thickens: the taper's direction
    lat = np.cross(na, g)

    def depth(x) -> float:                      # the wall under point x of the datum plane
        return float(np.dot(x - ob, nb)) / c

    pts_a, pts_b = _outline_points(faces[a]), _outline_points(faces[b])
    if not pts_a or not pts_b:
        return None
    ga = [float(np.dot(x - oa, g)) for x in pts_a]
    gb = [float(np.dot(x - oa, g)) for x in pts_b]
    lb = [float(np.dot(x - oa, lat)) for x in pts_b]
    la = [float(np.dot(x - oa, lat)) for x in pts_a]
    centre = oa + lat * (0.5 * (min(lb) + max(lb)))        # a line along the taper, through the wall's middle
    t_mid = depth(centre + g * (0.5 * (min(gb) + max(gb))))
    if t_mid <= 0:
        return None
    # the flat faces that bound the wall along its taper: past the smaller face's end, across its rounds
    past: list[int] = []
    for f in sorted(neighbours[b]):
        if f == a:
            continue
        if kinds[f] == "plane":
            past.append(f)
        else:
            past += [w for w in sorted(neighbours[f]) if w not in (a, b) and kinds[w] == "plane"]
            if a in neighbours[f]:
                past.append(a)                  # a round straight onto the datum: the datum's own end is the end
    cos_lim = math.cos(math.radians(FLAT_BOUND_DEG))
    reach = FLAT_BOUND_WALLS * t_mid
    ends = {}
    for side, own in (("lo", min(gb)), ("hi", max(gb))):
        best = None                             # (distance past the smaller face's end, coordinate, is the wall's end)
        for w in dict.fromkeys(past):
            if w == a:
                at, rim = (min(ga) if side == "lo" else max(ga)), True
            else:
                nw, ow = _outer_normal(faces[w]), _plane(faces[w])[0]
                if nw is None or abs(float(np.dot(nw, g))) < cos_lim:
                    continue
                at = float(np.dot(ow - centre, nw)) / float(np.dot(g, nw)) + float(np.dot(centre - oa, g))
                rim = w in neighbours[a]        # an end face meets the datum; another wall's face does not
            gap = (own - at) if side == "lo" else (at - own)
            if -1e-6 * t_mid <= gap <= reach and (best is None or gap < best[0]):
                best = (gap, at, rim)
        ends[side] = (own, False) if best is None else (best[1], best[2])
    lo, hi = ends["lo"][0], ends["hi"][0]
    if hi - lo <= 0:
        return None
    t_lo, t_hi = sorted((depth(centre + g * lo), depth(centre + g * hi)))
    t_mean = depth(centre + g * (0.5 * (lo + hi)))
    if t_lo <= 0 or t_mean <= 0 or hi - lo > FLAT_TAPER_WALLS * t_mean:
        return None
    # the datum face moved half the mean wall into the metal, kept inside the wall's own length: the datum's own
    # end where the wall ends, the smaller face's end where another wall begins
    tr = gp_Trsf()
    tr.SetTranslation(gp_Vec(*map(float, -na * (0.5 * t_mean))))
    moved = _faces(BRepBuilderAPI_Transform(faces[a], tr, True).Shape())
    if len(moved) != 1:
        return None
    pad = 10.0 * (max(ga) - min(ga) + max(la) - min(la))
    g0 = min(gb) if not ends["lo"][1] else min(ga) - pad
    g1 = max(gb) if not ends["hi"][1] else max(ga) + pad
    l0, l1 = min(lb), max(lb)
    if min(la) >= l0 - 1e-6 * t_mean and max(la) <= l1 + 1e-6 * t_mean:
        l0, l1 = l0 - pad, l1 + pad
    om = oa - na * (0.5 * t_mean)
    corners = [om + g * x + lat * y for x, y in ((g0, l0), (g1, l0), (g1, l1), (g0, l1))]
    poly = BRepBuilderAPI_MakePolygon()
    for q in corners:
        poly.Add(gp_Pnt(*map(float, q)))
    poly.Close()
    window = BRepBuilderAPI_MakeFace(poly.Wire(), True).Face()
    got = overlap(moved[0], window, fuzzy)
    if not got:
        return None
    # a wall too narrow to be a plate at all (under SHELL-23's two walls, on its own face and on its datum's widest
    # place) is no flat plate either: it is read as before (a draft on a small rib, a chamfer's two sides)
    need = t_mean / sp.PLATE_WIDTH_RATIO
    if width_of(_compound(got)) < need and inscribed_width(faces[a]) < need:
        return None
    return got, float(t_lo), float(t_hi), float(t_mean), a


def flat_wall_samples(mid, datum, other, lo: float, hi: float) -> list[list[float]]:
    """SHELL-24 with FLAT_TAPER_WALL "true": [x, y, z, wall] (own units) at points inside the flat mid-face and along
    its edges, the wall read between the two faces' PLANES under each point (never outside its thinnest and
    thickest: past the smaller face's end the planes run on, the wall does not)."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.gp import gp_Pnt2d
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_IN
    from OCP.TopoDS import TopoDS

    na, nb = _outer_normal(datum), _outer_normal(other)
    pa, pb = _plane(datum), _plane(other)
    if na is None or nb is None or pa is None or pb is None:
        return []
    oa, ob = pa[0], pb[0]
    c = float(np.dot(na, nb))
    a = BRepAdaptor_Surface(mid, True)
    u0, u1, v0, v1 = a.FirstUParameter(), a.LastUParameter(), a.FirstVParameter(), a.LastVParameter()
    pts = []
    k = WALL_SAMPLES
    for i in range(k):
        for j in range(k):
            u, v = u0 + (u1 - u0) * (i + 0.5) / k, v0 + (v1 - v0) * (j + 0.5) / k
            if BRepClass_FaceClassifier(mid, gp_Pnt2d(u, v), 1e-9).State() == TopAbs_IN:
                pts.append(_np(a.Value(u, v)))
    emap = _map(mid, TopAbs_EDGE)
    for i in range(1, emap.Extent() + 1):
        pts += _edge_points(TopoDS.Edge_s(emap.FindKey(i)), WALL_EDGE_SAMPLES)
    out = []
    for x in pts:
        on_a = x - na * float(np.dot(x - oa, na))          # the point of the datum plane over it
        w = float(np.dot(on_a - ob, nb)) / c
        out.append([float(x[0]), float(x[1]), float(x[2]), min(max(w, lo), hi)])
    return out


def flat_fidelity(mid, datum, t: float) -> tuple[float, int]:
    """SHELL-24: a flat mid-face read on a FIDELITY_SAMPLES grid: the largest error of its distance to the datum
    face's plane from half the wall (its own units), and the points read."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.gp import gp_Pnt2d
    from OCP.TopAbs import TopAbs_IN

    o, n = _plane(datum)[0], _plane(datum)[1]
    a = BRepAdaptor_Surface(mid, True)
    u0, u1, v0, v1 = a.FirstUParameter(), a.LastUParameter(), a.FirstVParameter(), a.LastVParameter()
    worst, count = 0.0, 0
    k = FIDELITY_SAMPLES
    for i in range(k):
        for j in range(k):
            u, v = u0 + (u1 - u0) * (i + 0.5) / k, v0 + (v1 - v0) * (j + 0.5) / k
            if BRepClass_FaceClassifier(mid, gp_Pnt2d(u, v), 1e-9).State() != TopAbs_IN:
                continue
            worst = max(worst, abs(abs(float(np.dot(_np(a.Value(u, v)) - o, n))) - t / 2.0))
            count += 1
    return worst, count


#: SHELL-25, A FITTED WALL IS AS WIDE AS A PLATE NEEDS (11 Nov). SHELL-9 fits a tapered or free-form wall only when
#: it is at least four of its walls wide (SHELL-2's width rule, read early so a fan housing's hundreds of narrow
#: pairs are not fitted). Once every plate is a shell (SHELL-23), the line is the plate's own: two walls
#: (sp.PLATE_WIDTH_RATIO). A drafted enclosure wall 4.4 to 5.3 mm thick and 4 walls wide was left solid by the old
#: line while the even plate beside it, as wide, was a shell.
FIT_PLATE_WIDTH = True


def fit_width_ratio() -> float:
    """SHELL-25: the least width, in walls (as a ratio t / width), at which a fitted mid-face is made and kept."""
    return sp.PLATE_WIDTH_RATIO if (EVERY_PLATE and FIT_PLATE_WIDTH) else sp.SHELL_WIDTH_RATIO


# ------------------------------------------------------------------------------------ extension ----
class _Mid:
    """One mid-face while it is built."""

    def __init__(self, k: int, face, pair: int, body: int, t: float):
        self.k, self.face, self.pair, self.body, self.t = k, face, pair, body, t
        self.fitted = False              # fitted through the midpoints (SHELL-9)
        self.flat = None                 # SHELL-24: the datum face's index when it is a tapered wall's flat plate
        self.t_min = self.t_max = t      # the wall's thinnest and thickest over it (a tapered wall's differ)
        self.plane = _plane(face)
        self.extended: list[dict] = []
        self.original = face
        self.true_face = face            # where the mid-face really lies (the checks read this one)
        self.offset = 0.0                # how far it was moved onto a thicker neighbour's mid-plane (SHELL-7)
        self.offset_normal = np.zeros(3)  # the direction the true mid-face lies at that distance from it
        self.remade = False              # an offset surface re-made as a B-spline before the join (remade_offset)
        self.box = _box(face)            # the original face's box, its own units
        self.face_box = self.box         # the (extended) face's


#: AN OFFSET MID-FACE IS RE-MADE AS A B-SPLINE before it is joined (OpenCASCADE's ShapeCustom, offset surfaces
#: only): the same face, every point read on it within OFFSET_REMAKE_SHARE of the wall of where it was, else it
#: stays an offset. The general fuse of the offset of an extruded B-spline with a plane ran for over 40 minutes (a
#: fan housing), the same B-spline in 0.01 s. The checks still read the offset itself (true_face).
OFFSET_REMAKE_SHARE = 1e-4
OFFSET_REMAKE_SAMPLES = 3


def remade_offset(face, tol: float):
    """The face, its offset surface re-made as a B-spline, when every point read on it lies within `tol` (its own
    units) of the face; None for any other surface, or when it cannot be re-made that close."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.Geom import Geom_BSplineSurface, Geom_OffsetSurface
    from OCP.gp import gp_Pnt2d
    from OCP.ShapeCustom import ShapeCustom
    from OCP.TopAbs import TopAbs_IN

    if not isinstance(BRep_Tool.Surface_s(face), Geom_OffsetSurface):
        return None
    try:
        out = _faces(ShapeCustom.ConvertToBSpline_s(face, False, False, True, False))
        if len(out) != 1 or not isinstance(BRep_Tool.Surface_s(out[0]), Geom_BSplineSurface):
            return None
        g = out[0]
        a = BRepAdaptor_Surface(g, True)
        u0, u1, v0, v1 = a.FirstUParameter(), a.LastUParameter(), a.FirstVParameter(), a.LastVParameter()
        k = OFFSET_REMAKE_SAMPLES
        read = 0
        for i in range(k):
            for j in range(k):
                u, v = u0 + (u1 - u0) * (i + 0.5) / k, v0 + (v1 - v0) * (j + 0.5) / k
                if BRepClass_FaceClassifier(g, gp_Pnt2d(u, v), 1e-9).State() != TopAbs_IN:
                    continue
                q = a.Value(u, v)
                if _dist(_vertex((q.X(), q.Y(), q.Z())), face) > tol:
                    return None
                read += 1
        if read == 0 or abs(_area(g) - _area(face)) > 1e-6 * max(_area(face), 1e-300):
            return None
        return g
    except Exception as exc:  # noqa: BLE001 - the offset stays
        logger.debug("shell: an offset mid-face could not be re-made as a B-spline (%s)", exc)
        return None


def _box(shape) -> tuple[np.ndarray, np.ndarray]:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    b = Bnd_Box()
    BRepBndLib.Add_s(shape, b)
    x0, y0, z0, x1, y1, z1 = b.Get()
    return np.array([x0, y0, z0]), np.array([x1, y1, z1])


def _near_box(p, box, reach: float) -> bool:
    """Is point p within `reach` of the box (a quick test before an exact distance)?"""
    lo, hi = box
    # SHELL-53: three plain comparisons a side, not numpy's - the same answer, a fraction of the time (over a million
    # calls on a 1,451-face part)
    for i in range(3):
        x = float(p[i])
        if not (x >= float(lo[i]) - reach and x <= float(hi[i]) + reach):
            return False
    return True


def _ordered_edges(wire, face) -> list:
    from OCP.BRepTools import BRepTools_WireExplorer

    out = []
    ex = BRepTools_WireExplorer(wire, face)
    while ex.More():
        out.append(ex.Current())
        ex.Next()
    return out


def _ends(edge):
    from OCP.BRep import BRep_Tool
    from OCP.TopExp import TopExp

    a, b = TopExp.FirstVertex_s(edge, True), TopExp.LastVertex_s(edge, True)

    def xyz(v):
        p = BRep_Tool.Pnt_s(v)
        return np.array([p.X(), p.Y(), p.Z()])

    return xyz(a), xyz(b)


def _is_line(edge) -> bool:
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.GeomAbs import GeomAbs_Line

    return BRepAdaptor_Curve(edge).GetType() == GeomAbs_Line


def _outward(face, p0, p1, n, step) -> np.ndarray | None:
    t = p1 - p0
    L = float(np.linalg.norm(t))
    if L <= 0:
        return None
    d = np.cross(t / L, n)
    d /= max(float(np.linalg.norm(d)), 1e-300)
    mid = 0.5 * (p0 + p1)
    tol = 1e-3 * step
    if _in_face(face, mid + d * step, tol):
        d = -d
    if _in_face(face, mid + d * step, tol) or not _in_face(face, mid - d * step, tol):
        return None
    return d


#: THE STRAIGHT JOIN'S CHEAP TESTS, A WHOLE BODY AT ONCE: extend reads every straight edge of every planar mid-face
#: against every other mid-face of its body (three samples an edge), one by one in Python - on a milled plate of 746
#: mid-faces, millions of plane and box tests, a tenth of its extraction. _MidIndex holds the body's planes, walls and
#: boxes as arrays and drops, for a whole sample at once, every mid-face that a cheap test (parallel, out of reach, off
#: its box) would drop - with a margin, so it drops only what the one-by-one tests drop. What is left is read one by
#: one, in the same order, by the very same tests as before: the same answer.
MID_INDEX = True
_SLACK = 1e-7


class _MidIndex:
    """The mid-faces of one join as arrays (see MID_INDEX)."""

    def __init__(self, mids: list[_Mid]):
        self.mids = mids
        self.at = {id(o): i for i, o in enumerate(mids)}
        self.body = np.array([o.body for o in mids])
        self.t = np.array([float(o.t) for o in mids])
        self.planar = np.array([o.plane is not None for o in mids])
        self.origin = np.array([o.plane[0] if o.plane is not None else np.zeros(3) for o in mids], float).reshape(-1, 3)
        self.normal = np.array([o.plane[1] if o.plane is not None else np.zeros(3) for o in mids], float).reshape(-1, 3)
        self.lo = np.array([o.box[0] for o in mids], float).reshape(-1, 3)
        self.hi = np.array([o.box[1] for o in mids], float).reshape(-1, 3)
        self.face_lo = np.array([o.face_box[0] for o in mids], float).reshape(-1, 3)
        self.face_hi = np.array([o.face_box[1] for o in mids], float).reshape(-1, 3)

    def moved(self, m: _Mid) -> None:
        """m's (extended) face box changed."""
        i = self.at.get(id(m))
        if i is not None:
            self.face_lo[i], self.face_hi[i] = m.face_box

    def targets(self, m: _Mid, p, d) -> list[_Mid]:
        """The planar mid-faces of m's body (not m) that _target's cheap tests may keep for sample p, direction d, in
        `mids` order."""
        p = np.asarray(p, float)
        d = np.asarray(d, float)
        keep = self.planar & (self.body == m.body)
        i = self.at.get(id(m))
        if i is not None:
            keep[i] = False
        if not keep.any():
            return []
        nn = self.normal
        par = np.abs(nn @ np.asarray(m.plane[1], float))
        cos = nn @ d
        keep &= par <= math.cos(math.radians(NOT_PARALLEL_DEG)) + _SLACK
        keep &= np.abs(cos) >= 1e-6 * (1.0 - _SLACK)
        safe = np.where(np.abs(cos) > 0, cos, 1.0)
        s = np.einsum("ij,ij->i", self.origin - p, nn) / safe
        reach = 0.5 * self.t + EXTEND_WALLS * np.maximum(float(m.t), self.t)
        slack = _SLACK * (np.abs(reach) + np.abs(s) + 1.0)
        keep &= (s > 1e-9 * reach - slack) & (s <= reach + slack)
        q = p[None, :] + d[None, :] * s[:, None]
        r = (reach + slack)[:, None]
        keep &= np.all((q >= self.lo - r) & (q <= self.hi + r), axis=1)
        return [self.mids[j] for j in np.flatnonzero(keep)]

    def joined_candidates(self, m: _Mid, p, fuzzy: float) -> list[_Mid]:
        """The mid-faces of m's body (not m) whose face box p may lie within extend's joined reach of, in order."""
        p = np.asarray(p, float)
        keep = self.body == m.body
        i = self.at.get(id(m))
        if i is not None:
            keep[i] = False
        reach = JOINED_SHARE * np.maximum(float(m.t), self.t) + fuzzy
        r = (reach + _SLACK * (np.abs(reach) + 1.0))[:, None]
        keep &= np.all((p[None, :] >= self.face_lo - r) & (p[None, :] <= self.face_hi + r), axis=1)
        return [self.mids[j] for j in np.flatnonzero(keep)]


def _target(m: _Mid, p0, p1, d, mids: list[_Mid], solid: _Solid,
            index: _MidIndex | None = None) -> tuple[_Mid, float] | None:
    """The planar mid-face whose plane every sample of the edge p0-p1 meets, moving along d, inside the
    material and within the reach; and the farthest such distance. None when the samples do not agree. `index`
    (MID_INDEX): `mids` as arrays, which drops at once what the cheap tests below would drop one by one."""
    found = []
    for f in EXTEND_SAMPLES:
        p = p0 + (p1 - p0) * f
        best = None
        for o in (mids if index is None else index.targets(m, p, d)):
            if o is m or o.plane is None or o.body != m.body:
                continue
            on, nn = o.plane[0], o.plane[1]
            cos = float(np.dot(d, nn))
            if abs(float(np.dot(m.plane[1], nn))) > math.cos(math.radians(NOT_PARALLEL_DEG)) or abs(cos) < 1e-6:
                continue
            s = float(np.dot(on - p, nn)) / cos
            reach = 0.5 * o.t + EXTEND_WALLS * max(m.t, o.t)
            if not (1e-9 * reach < s <= reach):
                continue
            if best is not None and s >= best[1] - 1e-9 * reach:
                continue
            # the cheap tests first: the solid classifier on a large body is the slowest call of the extension (an
            # offshore assembly spent over 30 minutes in it), and every test must pass anyway
            if not _near_box(p + d * s, o.box, reach) or _dist(_vertex(p + d * s), o.original) > reach:
                continue
            if not all(solid.inside(p + d * s * g) for g in (0.25, 0.5, 0.75)):
                continue
            best = (o, s)
        if best is None:
            return None
        found.append(best)
    planes = {(tuple(np.round(o.plane[1] * np.sign(o.plane[1][np.argmax(np.abs(o.plane[1]))]), 9)),
               round(float(np.dot(o.plane[0], o.plane[1] * np.sign(o.plane[1][np.argmax(np.abs(o.plane[1]))]))), 9))
              for o, _s in found}
    if len(planes) != 1:
        return None
    return min(found, key=lambda x: x[0].k)[0], max(s for _o, s in found)


def _meet_line(m: _Mid, o: _Mid):
    """The line where two planes meet, in m's plane frame: (point, unit direction), 2D."""
    om, nm, ex, ey = m.plane
    oo, no = o.plane[0], o.plane[1]
    u = np.cross(nm, no)
    u /= np.linalg.norm(u)
    # a point on both planes: the one nearest om
    A = np.array([nm, no, u])
    q = np.linalg.solve(A, np.array([np.dot(nm, om), np.dot(no, oo), np.dot(u, om)]))
    to2 = lambda v: np.array([np.dot(v - om, ex), np.dot(v - om, ey)])  # noqa: E731
    return to2(q), np.array([np.dot(u, ex), np.dot(u, ey)])


def _cross2(a, b) -> float:
    return float(a[0] * b[1] - a[1] * b[0])


def _intersect(l1, l2):
    (p, u), (q, v) = l1, l2
    den = _cross2(u, v)
    if abs(den) < 1e-9:
        return None
    s = _cross2(q - p, v) / den
    return p + u * s


def _foot(x, line):
    p, u = line
    return p + u * float(np.dot(x - p, u))


def extend(m: _Mid, mids: list[_Mid], solid: _Solid, fuzzy: float, index: _MidIndex | None = None) -> None:
    """SHELL-3: carry m's straight edges on to the mid-planes they run into (see EXTEND_*). m.face is
    replaced by the extended face; m.extended says which edges went where. An edge already meeting another
    mid-face (JOINED_SHARE) stays. A face that cannot be rebuilt keeps its own shape."""
    if m.plane is None:
        return
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Ax3, gp_Dir, gp_Pln, gp_Pnt
    from OCP.TopAbs import TopAbs_WIRE
    from OCP.TopoDS import TopoDS

    om, nm, ex, ey = m.plane
    to2 = lambda v: np.array([np.dot(v - om, ex), np.dot(v - om, ey)])  # noqa: E731
    to3 = lambda w: om + ex * w[0] + ey * w[1]  # noqa: E731
    face = m.face
    outer = BRepTools.OuterWire_s(face)
    wires = [outer] + [TopoDS.Wire_s(w) for w in (_map(face, TopAbs_WIRE).FindKey(i)
                                                    for i in range(1, _map(face, TopAbs_WIRE).Extent() + 1))
                       if not w.IsSame(outer)]
    others = [o for o in mids if o is not m and o.body == m.body]
    changed = False
    new_wires = []
    for wire in wires:
        edges = _ordered_edges(wire, face)
        items = []
        for e in edges:
            p0, p1 = _ends(e)
            item = {"edge": e, "line": _is_line(e), "p0": to2(p0), "p1": to2(p1), "new": None}
            if item["line"]:
                mid3 = 0.5 * (p0 + p1)
                near = others if index is None else index.joined_candidates(m, mid3, fuzzy)
                joined = any(_near_box(mid3, o.face_box, JOINED_SHARE * max(m.t, o.t) + fuzzy)
                             and _dist(_vertex(mid3), o.face) <= JOINED_SHARE * max(m.t, o.t) + fuzzy for o in near)
                d = None if joined else _outward(face, p0, p1, nm, 0.01 * m.t)
                hit = _target(m, p0, p1, d, mids, solid, index) if d is not None else None
                if hit is not None:
                    o, s = hit
                    item["new"] = _meet_line(m, o)
                    item["to"] = o
                    item["by"] = s
                    changed = True
            items.append(item)
        new_wires.append(items)
    if not changed:
        return

    def line_of(it):
        if it["new"] is not None:
            return it["new"]
        u = it["p1"] - it["p0"]
        return it["p0"], u / max(float(np.linalg.norm(u)), 1e-300)

    built = []
    for items in new_wires:
        n = len(items)
        starts: list[np.ndarray] = [np.zeros(2)] * n
        ends: list[np.ndarray] = [np.zeros(2)] * n
        for i in range(n):
            a, b = items[i], items[(i + 1) % n]
            v = a["p1"]                       # the shared vertex (a's end, b's start)
            if a["new"] is None and b["new"] is None:
                ends[i], starts[(i + 1) % n] = v, v
                continue
            if a["line"] and b["line"]:
                x = _intersect(line_of(a), line_of(b))
                if x is not None:
                    ends[i], starts[(i + 1) % n] = x, x
                    continue
            ends[i] = _foot(v, line_of(a)) if a["line"] else v
            starts[(i + 1) % n] = _foot(v, line_of(b)) if b["line"] else v
        mk = BRepBuilderAPI_MakeWire()
        tiny = 1e-7 * max(m.t, 1e-9)
        for i, it in enumerate(items):
            s0, e0 = starts[i], ends[i]
            if it["line"]:
                if it["new"] is not None or np.linalg.norm(s0 - it["p0"]) > tiny or np.linalg.norm(e0 - it["p1"]) > tiny:
                    u0 = it["p1"] - it["p0"]
                    if float(np.dot(e0 - s0, u0)) <= 0:
                        return            # the edge turned round: an extension this simple rule cannot draw
                    mk.Add(BRepBuilderAPI_MakeEdge(gp_Pnt(*to3(s0)), gp_Pnt(*to3(e0))).Edge())
                else:
                    mk.Add(it["edge"])
            else:
                mk.Add(it["edge"])
            nxt = starts[(i + 1) % n]
            if np.linalg.norm(nxt - e0) > tiny:
                mk.Add(BRepBuilderAPI_MakeEdge(gp_Pnt(*to3(e0)), gp_Pnt(*to3(nxt))).Edge())
        if not mk.IsDone():
            return
        built.append(mk.Wire())
    pln = gp_Pln(gp_Ax3(gp_Pnt(*om), gp_Dir(*nm), gp_Dir(*ex)))
    mf = BRepBuilderAPI_MakeFace(pln, built[0], True)
    for w in built[1:]:
        mf.Add(w)
    if not mf.IsDone():
        return
    from OCP.ShapeFix import ShapeFix_Face

    fix = ShapeFix_Face(mf.Face())
    fix.Perform()
    new = fix.Face()
    if not BRepCheck_Analyzer(new).IsValid() or _area(new) < _area(face) * (1 - 1e-9):
        return
    m.face = new
    m.face_box = _box(new)
    if index is not None:
        index.moved(m)
    for items in new_wires:
        for it in items:
            if it["new"] is not None:
                m.extended.append({"to": it["to"].k, "by": float(it["by"])})


# ------------------------------------------------------------------------------------------ sew ----
def touching_groups(boxes: list, reach: float) -> list[list[int]]:
    """The faces in groups that can touch: two faces whose boxes, each grown by `reach`, overlap are in one
    group (and so on, transitively). Faces in different groups are apart by more than `reach` - no fuse can
    join them. Each group in index order, the groups by their first index: deterministic."""
    n = len(boxes)
    if n == 0:
        return []
    lo = np.array([b[0] for b in boxes]) - reach
    hi = np.array([b[1] for b in boxes]) + reach
    parent = list(range(n))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(n):
        touch = np.nonzero(np.all(lo[i + 1:] <= hi[i], axis=1) & np.all(hi[i + 1:] >= lo[i], axis=1))[0] + i + 1
        for j in touch.tolist():
            a, b = root(i), root(j)
            if a != b:
                parent[max(a, b)] = min(a, b)
    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(root(i), []).append(i)
    return [groups[k] for k in sorted(groups)]


def _fuse(faces: list, fuzzy: float):
    from OCP.BOPAlgo import BOPAlgo_Builder

    b = BOPAlgo_Builder()
    for f in faces:
        b.AddArgument(f)
    b.SetFuzzyValue(fuzzy)
    b.SetRunParallel(False)
    b.SetNonDestructive(True)
    b.Perform()
    if b.HasErrors():
        raise ValueError("the mid-faces could not be sewn")
    images = []
    for f in faces:
        mod = _listed(b.Modified(f))
        images.append(mod if mod else ([] if b.IsDeleted(f) else [f]))
    return b.Shape(), images


def sew(faces: list, fuzzy: float):
    """The general fuse of the faces (one thread): (the fused shape, for each input the faces it became). Faces
    that cannot touch (touching_groups) are fused apart, group by group, and the results put in one compound: the
    same surface, without one fuse over every face of a large part at once (a fan housing's 400 mid-faces stalled
    a single fuse for over 40 minutes)."""
    groups = touching_groups([_box(f) for f in faces], 2.0 * fuzzy)
    if len(groups) <= 1:
        return _fuse(faces, fuzzy)
    images: list = [None] * len(faces)
    parts = []
    for g in groups:
        if len(g) == 1:
            parts.append(faces[g[0]])
            images[g[0]] = [faces[g[0]]]
            continue
        out, imgs = _fuse([faces[i] for i in g], fuzzy)
        parts.append(out)
        for i, im in zip(g, imgs, strict=True):
            images[i] = im
    return _compound(parts), images


def _edge_mid(edge):
    from OCP.BRepAdaptor import BRepAdaptor_Curve

    c = BRepAdaptor_Curve(edge)
    u = 0.5 * (c.FirstParameter() + c.LastParameter())
    p = c.Value(u)
    return np.array([p.X(), p.Y(), p.Z()])


def _face_normal_at(face, p):
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepLProp import BRepLProp_SLProps
    from OCP.gp import gp_Pnt

    uv = _analyser(face)[1].ValueOfUV(gp_Pnt(*map(float, p)), 1e-9)
    pr = BRepLProp_SLProps(BRepAdaptor_Surface(face), uv.X(), uv.Y(), 1, 1e-9)
    if not pr.IsNormalDefined():
        return None
    n = pr.Normal()
    return np.array([n.X(), n.Y(), n.Z()])


#: an edge ENDS IN ANOTHER WALL when both it and the point past it lie within this share over half of that
#: wall's thickness from that wall's mid-face
IN_WALL_SLACK = 1.05
#: ... and when the step past it runs along that wall: within 60 degrees of parallel to it
IN_WALL_COS = 0.5


def _sewn_reach(start: int, adjacency: dict[int, set[int]]) -> set[int]:
    """Every sewn face reachable from `start` through shared edges: the connected surface it belongs to."""
    seen, todo = {start}, [start]
    while todo:
        k = todo.pop()
        for j in adjacency.get(k, ()):
            if j not in seen:
                seen.add(j)
                todo.append(j)
    return seen


def _ends_in_wall(p, q, own: int, walls: list, tol: float, sewn_to: set | None = None, ends: tuple | None = None) -> bool:
    """Do the edge point p and the point q just past it both lie inside the wall of a sewn face that the edge's own
    sheet is sewn to (`sewn_to`: the face indices joined to it through the surface)? Two sheets that never meet -
    a butt step left unsnapped - are a gap, not one wall holding the other. The step past the edge must run along
    that wall - or the edge must END IN THE JUNCTION: both its `ends` inside sewn walls and at least one of them on
    a sewn mid-face. Such an edge is the side of a band that runs into a wall and stops on its mid-face (a
    gusset's slanted edge carried into the plate it stands on, or across the corner of the two plates it joins),
    wherever its step points; a junction stopped short runs alongside the wall, its ends on no mid-face."""
    live = [(k, f, w, box) for k, f, w, box in walls if k != own and (sewn_to is None or k in sewn_to)]
    vp = vq = None
    held = False
    for _k, f, w, box in live:
        reach = 0.5 * w * IN_WALL_SLACK + tol
        if not (_near_box(p, box, reach) and _near_box(q, box, reach)):
            continue
        vp = vp if vp is not None else _vertex(p)
        vq = vq if vq is not None else _vertex(q)
        if _dist(vp, f) <= reach and _dist(vq, f) <= reach:
            n = _face_normal_at(f, p)
            step = q - p
            # it runs ALONG that wall (a plate side inside a thicker plate), not INTO it (a junction stopped short)
            if n is not None and abs(float(np.dot(step / max(float(np.linalg.norm(step)), 1e-300), n))) <= IN_WALL_COS:
                return True
            held = True
    if not held or ends is None:
        return False
    on_mid = False
    for e in ends:
        inside = False
        ve = _vertex(e)
        for _k, f, w, box in live:
            reach = 0.5 * w * IN_WALL_SLACK + tol
            if not _near_box(e, box, reach):
                continue
            d = _dist(ve, f)
            inside = inside or d <= reach
            on_mid = on_mid or d <= tol
            if inside and on_mid:
                break
        if not inside:
            return False
    return on_mid


def _near_any(p, faces_boxes, reach: float) -> bool:
    """Is point p within `reach` of any of the faces (each with its box: boxes first, exact distance after)?"""
    v = None
    for f, box in faces_boxes:
        if _near_box(p, box, reach):
            v = v if v is not None else _vertex(p)
            if _dist(v, f) <= reach:
                return True
    return False


def _inside_edge(edge, face) -> bool:
    """Is the edge inside its one face rather than on its border: a closed surface's seam, or a SLIT (an edge the
    face's boundary runs along on both sides - where the general fuse cut a face along a line that ends inside
    it)? Either way the face is on both sides of it: no free edge."""
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer

    if BRep_Tool.IsClosed_s(edge, face):
        return True
    from OCP.TopAbs import TopAbs_EXTERNAL, TopAbs_INTERNAL

    n = 0
    ex = TopExp_Explorer(face, TopAbs_EDGE)
    while ex.More():
        if ex.Current().IsSame(edge):
            if ex.Current().Orientation() in (TopAbs_INTERNAL, TopAbs_EXTERNAL):
                return True             # the fuse writes a slit once, as an internal edge
            n += 1
        ex.Next()
    return n >= 2


#: where along a free edge its outward side is read: the middle first, then off it (a point on a closed
#: surface's seam, or at a vertex, cannot tell the face's side from the other)
SIDE_FRACTIONS = (0.5, 0.37, 0.63, 0.21, 0.79)


def _outward_at(edge, face, step: float, fractions: tuple = SIDE_FRACTIONS):
    """(a point on the edge, the unit direction in the face's surface away from the face there) at the first
    place along the edge (of `fractions` of its length) where exactly one side lies in the face; None when no
    place tells."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.gp import gp_Pnt, gp_Vec

    c = BRepAdaptor_Curve(edge)
    a, b = c.FirstParameter(), c.LastParameter()
    for frac in fractions:
        q, v = gp_Pnt(), gp_Vec()
        c.D1(a + (b - a) * frac, q, v)
        p = np.array([q.X(), q.Y(), q.Z()])
        tan = np.array([v.X(), v.Y(), v.Z()])
        n = _face_normal_at(face, p)
        if n is None or np.linalg.norm(tan) <= 0:
            continue
        d = np.cross(tan / np.linalg.norm(tan), n)
        if np.linalg.norm(d) <= 0:
            continue
        d /= float(np.linalg.norm(d))
        plus, minus = _in_face(face, p + d * step, 1e-3 * step), _in_face(face, p - d * step, 1e-3 * step)
        if plus != minus:
            return p, (-d if plus else d)
    return None


def _unjoined(census: dict) -> int:
    """The edges a join is judged by: the open ones, and the links SHELL-6b finds across a blend or into a thick
    wall's slab (a join that meets the walls themselves is preferred to those)."""
    return (int(census["open_edges"]) + int(census.get("blend_link_edges", 0))
            + int(census.get("bulk_link_edges", 0)) + int(census.get("rim_edges", 0)))


def _in_thick_wall(p, walls: list, tol: float) -> bool:
    """SHELL-6b: does point p lie in the wall of a thick pair - as far from its two faces, added up, as the wall is
    thick (within 2%)? `walls`: (face a, face b, wall, box) in own units."""
    v = None
    for fa, fb, w, box in walls:
        if not _near_box(p, box, tol):
            continue
        v = v if v is not None else _vertex(p)
        da = _dist(v, fa)
        if da > w:
            continue
        db = _dist(v, fb)
        if db <= w and da + db <= 1.02 * w + tol:
            return True
    return False


#: SHELL-21, WHAT LIES PAST AN EDGE THE JOIN LEFT, read on the part itself (not on the names its faces were given):
#: an edge with metal past it is OPEN only when a shell wall is there to meet. Walking outward from the edge in its
#: own face, in AHEAD_STEPS steps to SHELL-3's reach and only while in the metal: a point inside another sewn
#: wall's slab (half its wall of its mid-face, IN_WALL_SLACK), or the edge carried straight on meeting another
#: wall's surface within half of each wall of its mid-face, is a junction the join did not close - open, as before.
AHEAD_STEPS = 8
#: a junction exactly at the reach (a corner post whose faces are two walls from the walls' mid-planes) is in reach
REACH_SLACK = 1e-6
#: ... with no wall ahead, the metal past the edge is THE WALL'S OWN END when it stops within RIM_WALLS walls and
#: never leaves the wall's own slab on the way (half a wall each side of the mid-face, read at RIM_STEPS of the
#: way): a plate's edge bevelled or rounded, where its two faces stop facing each other before the plate does. A
#: real free edge. 2 walls: the largest round SHELL-2 takes for a blend.
RIM_WALLS = 2.0
RIM_STEPS = (0.25, 0.5, 0.75)
RIM_MARCH = 20
#: ... and in a mixed body it is A THICK REGION when, BULK_STEPS walls past the edge, the metal reaches BULK_OFF
#: walls off the mid-plane (half a wall past where the wall's own face would be): the wall runs into a boss, a
#: rib's foot, a block. A solid link, as SHELL-6 calls a thick face right at the edge - but the thick region's
#: faces beside the edge are often its chamfers and fillets, named rim or blend, and the link was not seen.
BULK_STEPS = (0.5, 1.0, 1.5)
BULK_OFF = 1.0
#: ... read at the place the census reads the edge, and at these shares of its length besides
PAST_FRACTIONS = (0.21, 0.79)
PAST_EDGE = True


#: SHELL-32, A WALL AHEAD IS A WALL THE WALK COMES OVER: the walk's point counts as inside another wall's slab only
#: when it lies OVER that wall's mid-face - its nearest point on the mid-face is where the mid-face's own normal
#: through the point meets it (within AHEAD_OVER_DEG), not a point of the mid-face's border reached sideways. A point
#: just past a wall's border, beside it, is within half a wall of that border but in no slab of that wall: SHELL-21
#: read a wall "ahead" from the pieces of wall lying BESIDE the way (above and below the edge along a seam, either
#: side of a rib's foot), and an edge with a boss, a post or a rib's foot past it stayed open where it is a link to
#: that thick region (16 open edges of 57 on the dev sets and the lab, 6 files). The nearest point must lie inside
#: the mid-face, AHEAD_OVER_CLEAR of that wall clear of its border (a straight walk off a curved wall drifts off
#: its surface, so a point past the border of the next piece of a cylinder stood 1.3 mm off it radially and 1.15 mm
#: past its border: by the angle alone, "over" it), and the line to it within AHEAD_OVER_DEG of the normal there:
#: 45 degrees, halfway between a point straight over the mid-face (0) and one straight out past its border (90).
AHEAD_OVER = True
AHEAD_OVER_DEG = 45.0
AHEAD_OVER_CLEAR = 0.05


def _over_face(x, face, tol: float, clear: float) -> bool:
    """SHELL-32: does point x lie over the face - its nearest point on the face inside it (`clear` from its border)
    and the line from that point to x along the face's normal there (within AHEAD_OVER_DEG)?"""
    y = _nearest_on(x, face)
    if y is None or not _in_face(face, y, clear):
        return False
    off = x - y
    gap = float(np.linalg.norm(off))
    if gap <= tol:
        return True
    n = _face_normal_at(face, y)
    if n is None:
        return False
    return abs(float(np.dot(off / gap, n))) >= math.cos(math.radians(AHEAD_OVER_DEG))


def _wall_ahead(p, d, own: int, walls: list, t: float, solid: _Solid) -> bool:
    """SHELL-21: is another sewn wall there to meet, outward from edge point p (direction d, in the edge's own
    face) within SHELL-3's reach? Either the walk, while in the metal, comes inside that wall's own slab (half
    its wall of its mid-face: a plate it runs into, a wall in line a step away, another piece of its own wall), or
    the edge carried straight on meets that wall's SURFACE, the way in the metal and the meeting point within half
    of each wall of the mid-face itself (a corner whose two walls both stop short) - what SHELL-22 joins."""
    for k, f, w, box in walls:
        if k == own:
            continue
        reach = (0.5 * w + EXTEND_WALLS * max(t, w)) * (1.0 + REACH_SLACK)
        near = 0.5 * (w + t) * IN_WALL_SLACK + solid.tol
        if not _near_box(p, box, reach + near):
            continue
        slab = 0.5 * w * IN_WALL_SLACK + solid.tol
        for i in range(1, AHEAD_STEPS + 1):
            x = p + d * (reach * i / AHEAD_STEPS)
            if not solid.inside(x):
                break
            if not _near_box(x, box, slab):
                continue
            gap = _dist(_vertex(x), f)
            # SHELL-32: ... over that wall's mid-face, and the mid-face itself within the reach (the way so far plus
            # what is left to it): a wall whose slab the walk only enters at the end of the reach is one no join
            # carries the edge on to (SHELL-3, SHELL-22 and SHELL-30 all stop at the reach)
            if gap <= slab and (not AHEAD_OVER or (reach * i / AHEAD_STEPS + gap <= reach
                                                   and _over_face(x, f, solid.tol, AHEAD_OVER_CLEAR * w))):
                return True
        try:
            s_hit = _ray_on_surface(p, d, f, reach)
        except Exception:  # noqa: BLE001 - a surface the line cannot be met with: no meeting read
            s_hit = None
        if s_hit is not None:
            x = p + d * s_hit
            if (_near_box(x, box, near) and _dist(_vertex(x), f) <= near
                    and all(solid.inside(p + d * (s_hit * c)) for c in (0.25, 0.5, 0.75))):
                return True
    return False


def _own_rim(p, d, n, t: float, solid: _Solid) -> bool:
    """SHELL-21: is the metal past edge point p (outward d, face normal n, wall t) the wall's own end - gone
    within RIM_WALLS walls, and inside the wall's own slab all the way?"""
    end = None
    for i in range(1, RIM_MARCH + 1):
        s = RIM_WALLS * t * i / RIM_MARCH
        if not solid.strictly_inside(p + d * s):
            end = s
            break
    if end is None:
        return False
    off = 0.5 * t * IN_WALL_SLACK + solid.tol
    for f in RIM_STEPS:
        q = p + d * (end * f)
        if solid.strictly_inside(q + n * off) or solid.strictly_inside(q - n * off):
            return False
    return True


def _bulk_past(p, d, n, t: float, solid: _Solid) -> bool:
    """SHELL-21: does the metal past edge point p reach BULK_OFF walls off the wall's mid-plane within BULK_STEPS
    walls of the edge - a region thicker than the wall?"""
    for f in BULK_STEPS:
        q = p + d * (f * t)
        if not solid.strictly_inside(q):
            break
        if solid.strictly_inside(q + n * (BULK_OFF * t)) or solid.strictly_inside(q - n * (BULK_OFF * t)):
            return True
    return False


#: SHELL-33, EVERY OPEN EDGE IS OFFERED TO THE CLOSING PASSES: the record lists the first 50 open edges of a body
#: (open_at_mm), and SHELL-13, SHELL-22 and SHELL-30 ran only when every open edge was listed - a body with more than
#: 50 got none of them (a 9.525 mm plate whose 18 pocket floors the walls round found: 100 open edges, no pass run).
#: The census now keeps every open edge for the joins under OPEN_ALL_KEY; the record still lists 50.
OPEN_ALL_KEY = "_open_at_all_mm"


def _open_points(census: dict) -> list:
    """SHELL-33: every open edge's point (mm) a census read, for the closing passes."""
    return census.get(OPEN_ALL_KEY, census.get("open_at_mm", []))


def edge_census(fused, owner_t: dict, solid: _Solid | None, *, scale: float, thick_faces: list | None = None,
                thick_walls: list | None = None, thick_rounds: list | None = None, mixed: bool = False,
                past: bool = True) -> dict:
    """The sewn surface's edges: shared by two faces (a closed face's seam counts so), a junction (three or
    more), a real boundary (one face, the outside just past it), a SOLID LINK (one face, the material past it
    belonging to a thick region of the same body - where a mixed part's shell meets its solid) or OPEN (one
    face, still material past it, no thick region there: a junction the mid-faces did not reach). `owner_t`:
    each fused face's wall (its own units) by its index in the fused shape's face map; `scale`: mm per unit;
    `thick_faces`: the body's faces of thick regions (cad/shell_pairs SOLID and THICK roles); `thick_walls`: its
    thick pairs (face a, face b, wall, box), whose wall the material past an edge may be, and `thick_rounds` the
    blends that round into its thick regions (SHELL-6b). Such links are also counted apart (blend_link_edges):
    the joins are chosen as if they were open, so a join that meets the walls themselves is still preferred.
    `mixed`: the body has thick regions; `past`: read what lies past an edge that would be open (SHELL-21) - off
    while the joins are made and judged, on for the body's last census."""
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape

    e2f = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(fused, TopAbs_EDGE, TopAbs_FACE, e2f)
    fmap = _map(fused, TopAbs_FACE)
    shared = junction = boundary = 0
    open_at: list[list[float]] = []
    links: list[list[float]] = []
    thick = [(f, _box(f)) for f in thick_faces] if thick_faces else []
    rounds = [(f, _box(f)) for f in thick_rounds] if thick_rounds else []
    soft = 0
    # every sewn face with its wall: an edge that ends INSIDE ANOTHER SHELL WALL is no open edge
    sewn = [(k, TopoDS.Face_s(fmap.FindKey(k)), owner_t.get(k, 0.0)) for k in range(1, fmap.Extent() + 1)]
    walls = [(k, f, w, _box(f)) for k, f, w in sewn if w > 0]
    in_wall = below_floor = bulk = rim = 0
    adjacency: dict[int, set[int]] = {}
    for i in range(1, e2f.Extent() + 1):
        ks = {fmap.FindIndex(f) for f in _listed(e2f.FindFromIndex(i))} - {0}
        for k in ks:
            adjacency.setdefault(k, set()).update(ks - {k})
    # each face's connected surface, read once (one set shared by every face in it)
    component: dict[int, set[int]] = {}

    def reach_of(k: int) -> set[int]:
        if k not in component:
            comp = _sewn_reach(k, adjacency)
            for j in comp:
                component[j] = comp
        return component[k]

    for i in range(1, e2f.Extent() + 1):
        e = TopoDS.Edge_s(e2f.FindKey(i))
        if BRep_Tool.Degenerated_s(e):
            continue
        faces = []
        for f in _listed(e2f.FindFromIndex(i)):
            k = fmap.FindIndex(f)
            if k not in faces:
                faces.append(k)
        if len(faces) == 2 or (len(faces) == 1 and _inside_edge(e, TopoDS.Face_s(fmap.FindKey(faces[0])))):
            shared += 1
            continue
        if len(faces) > 2:
            junction += 1
            continue
        face = TopoDS.Face_s(fmap.FindKey(faces[0]))
        t = owner_t.get(faces[0], 0.0)
        if solid is None or t <= 0:
            boundary += 1
            continue
        found = _outward_at(e, face, 0.01 * t)
        if found is None:
            boundary += 1
            continue
        p, d = found
        q = p + d * OPEN_STEP * t
        if not solid.strictly_inside(q) or not all(solid.strictly_inside(p + d * f * t) for f in SLIT_STEPS):
            boundary += 1
        elif _ends_in_wall(p, q, faces[0], walls, solid.tol, sewn_to=reach_of(faces[0]), ends=_ends(e)):
            # SHELL-3: the edge of a thinner plate's band that runs into a thicker plate's wall and ends there (the
            # thinner plate's own side, inside the junction): the material past it is the other wall, meshed
            in_wall += 1
        elif _near_any(p, thick, (0.5 + OPEN_STEP) * t + solid.tol):
            links.append(_pt(p * scale))
        elif (_near_any(p, rounds, (0.5 + OPEN_STEP) * t + solid.tol)
              or (thick_walls and _in_thick_wall(q, thick_walls, solid.tol))):
            # SHELL-6b: a link across the blend that rounds into a thick region, or into a thick wall's slab
            links.append(_pt(p * scale))
            soft += 1
        elif _length(e) < FLOOR_SHARE * t:
            below_floor += 1
        elif PAST_EDGE and past:
            # SHELL-21: is a shell wall there to meet past this edge? Read at PAST_FRACTIONS of the edge (a hole's
            # circle looks three ways). None anywhere: the wall's own end (at every place read), or in a mixed
            # body a thick region (at any) - else, and with a wall ahead, still open
            here = [(p, d)] + [x for x in (_outward_at(e, face, 0.01 * t, (f,)) for f in PAST_FRACTIONS) if x]
            read = [(pp, dd, _face_normal_at(face, pp)) for pp, dd in here]
            read = [(pp, dd, nn) for pp, dd, nn in read if nn is not None]
            if not read or any(_wall_ahead(pp, dd, faces[0], walls, t, solid) for pp, dd, _n in read):
                open_at.append(_pt(p * scale))
            elif all(_own_rim(pp, dd, nn, t, solid) for pp, dd, nn in read):
                boundary += 1
                rim += 1
            elif mixed and any(_bulk_past(pp, dd, nn, t, solid) for pp, dd, nn in read):
                links.append(_pt(p * scale))
                bulk += 1
            else:
                open_at.append(_pt(p * scale))
        else:
            open_at.append(_pt(p * scale))
    return {"faces": int(fmap.Extent()), "edges": int(e2f.Extent()), "shared_edges": shared,
            "junction_edges": junction, "boundary_edges": boundary, "ends_in_wall_edges": in_wall, "below_floor_edges": below_floor,
            "solid_link_edges": len(links), "blend_link_edges": soft, "bulk_link_edges": bulk, "rim_edges": rim,
            "open_edges": len(open_at), "open_at_mm": open_at[:50], "solid_link_at_mm": links[:50],
            OPEN_ALL_KEY: open_at}


# ------------------------------------------------------------------------------------- fidelity ----
def fidelity(mid, fa, fb, t: float) -> tuple[float, int]:
    """The largest distance error of the mid-face from half the wall to each of its faces (its own units),
    over the points read, and how many points."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.gp import gp_Pnt2d
    from OCP.TopAbs import TopAbs_IN

    a = BRepAdaptor_Surface(mid, True)
    u0, u1, v0, v1 = a.FirstUParameter(), a.LastUParameter(), a.FirstVParameter(), a.LastVParameter()
    worst, n = 0.0, 0
    k = FIDELITY_SAMPLES
    for i in range(k):
        for j in range(k):
            u = u0 + (u1 - u0) * (i + 0.5) / k
            v = v0 + (v1 - v0) * (j + 0.5) / k
            if BRepClass_FaceClassifier(mid, gp_Pnt2d(u, v), 1e-9).State() != TopAbs_IN:
                continue
            p = a.Value(u, v)
            vx = _vertex((p.X(), p.Y(), p.Z()))
            worst = max(worst, abs(_dist(vx, fa) - t / 2), abs(_dist(vx, fb) - t / 2))
            n += 1
    return worst, n


# -------------------------------------------------------------------------------------- extract ----
# ------------------------------------------------------------------------- join: grow, cut, keep ----
#: SHELL-3 (v2, 29 Oct): every shell mid-face of a body is GROWN on its own surface by GROW_REACH (half the body's
#: thickest wall plus GROW_WALLS times its own wall) past every edge; the grown faces, the mid-faces themselves and
#: the body's own CAD faces are fused (general fuse, one thread); and each mid-face keeps, besides itself, the
#: grown pieces that (a) lie inside the part's material, (b) are reached from it without crossing another
#: mid-face, and (c) reach another mid-face. So a mid-face runs on until it meets the mid-face it runs into -
#: whatever the two surfaces are: plane to plane (T, L, cross, box), cylinder to plane (a tube on a plate),
#: cylinder to cone, a flange that faces only part of an edge (a relief cut) - and stops there; past a plate's
#: rim or into a hole it is outside the material and is dropped; into a thick region with no mid-face to meet
#: (a mixed part's solid) it is dropped too, and the edge there is a solid link.
GROW_WALLS = 2.0


def joined_edges(m: _Mid, others: list[_Mid], fuzzy: float, *, curved_only: bool = False) -> list:
    """The edges of mid-face m that already meet another mid-face of its body (a flange running into its bend,
    two pieces of one plate side by side): within JOINED_SHARE of a wall of it."""
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopoDS import TopoDS

    out = []
    em = _map(m.original, TopAbs_EDGE)
    for i in range(1, em.Extent() + 1):
        e = TopoDS.Edge_s(em.FindKey(i))
        p = _edge_mid(e)
        for o in others:
            if o is m or (curved_only and o.plane is not None):
                continue
            reach = JOINED_SHARE * max(m.t, o.t) + fuzzy
            if _near_box(p, o.box, reach) and _dist(_vertex(p), o.original) <= reach:
                out.append(e)
                break
    return out


def grow(face, reach: float, joined: list | None = None, *, remake: bool = True, extend: bool = True):
    """The face grown `reach` (its own units) past its edges on its own surface; None when it cannot be grown.
    A plane grows by offsetting its outline outward and its holes inward (sharp corners kept); any other
    surface by widening its parameter range by `reach` measured at the face's middle (a periodic direction that
    already closes stays closed). It never grows past a JOINED edge (one that already meets another mid-face):
    a band laid tangent along a bend it already meets would only spoil that shared edge. `extend`: False keeps the
    surface within its own ends (a re-made offset in the join that does not re-make offsets, as the offset was)."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Pnt, gp_Vec

    surf = BRep_Tool.Surface_s(face)
    own_surf = surf
    joined = joined or []
    if _plane(face) is not None:
        grown = _grow_plane(face, reach, joined)
        if grown is not None:
            return grown
        # the outline offset failed (a disc bounded by one circle did): grow its parameter range as tiles instead
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    hold = _held_sides(face, joined, (u0, u1, v0, v1))
    a = BRepAdaptor_Surface(face, True)
    p, du_vec, dv_vec = gp_Pnt(), gp_Vec(), gp_Vec()
    a.D1(0.5 * (u0 + u1), 0.5 * (v0 + v1), p, du_vec, dv_vec)
    su, sv = du_vec.Magnitude(), dv_vec.Magnitude()
    if su <= 0 or sv <= 0:
        return None
    du, dv = reach / su, reach / sv
    for name, per in (("u", surf.UPeriod() if surf.IsUPeriodic() else None),
                      ("v", surf.VPeriod() if surf.IsVPeriodic() else None)):
        if per:
            span = (u1 - u0) if name == "u" else (v1 - v0)
            cap = max(0.0, min(0.25 * per, 0.45 * (per - span)))
            if name == "u":
                du = min(du, cap)
            else:
                dv = min(dv, cap)
    lo_u = u0 if "u0" in hold else u0 - du
    hi_u = u1 if "u1" in hold else u1 + du
    lo_v = v0 if "v0" in hold else v0 - dv
    hi_v = v1 if "v1" in hold else v1 + dv
    if surf.IsUPeriodic() and hi_u - lo_u >= surf.UPeriod():
        lo_u, hi_u = u0, u0 + surf.UPeriod()
    if surf.IsVPeriodic() and hi_v - lo_v >= surf.VPeriod():
        lo_v, hi_v = v0, v0 + surf.VPeriod()
    b = surf.Bounds()
    short = {name for name, want, have, up in (("u0", lo_u, b[0], False), ("u1", hi_u, b[1], True),
                                               ("v0", lo_v, b[2], False), ("v1", hi_v, b[3], True))
             if not (surf.IsUPeriodic() if name[0] == "u" else surf.IsVPeriodic())
             and (want > have if up else want < have)}
    if short and extend:
        surf = _extended_surface(face, surf, GROW_EXTEND * reach, short, (u0, u1, v0, v1), remake=remake)
        b = surf.Bounds()
    if not surf.IsUPeriodic():
        lo_u, hi_u = max(lo_u, b[0]), min(hi_u, b[1])
    if not surf.IsVPeriodic():
        lo_v, hi_v = max(lo_v, b[2]), min(hi_v, b[3])
    # SHELL-14: grown only along directions that do not close (a tube along its axis, a run past its ends) on its
    # own surface, it is ONE face: tiles there leave the face's old end in it as an edge, and the join a sliver
    # half a wall wide between that old end and the junction (an equal tee, a 45 degree lateral, a mitred bend:
    # gmsh's "1D mesh not a closed loop")
    if GROW_ONE_FACE and surf is own_surf and not any(
            per and (lo != a0 or hi != a1) and (hi - lo) < per * (1.0 - 1e-9)
            for per, lo, hi, a0, a1 in ((surf.UPeriod() if surf.IsUPeriodic() else None, lo_u, hi_u, u0, u1),
                                        (surf.VPeriod() if surf.IsVPeriodic() else None, lo_v, hi_v, v0, v1))):
        mk = BRepBuilderAPI_MakeFace(surf, lo_u, hi_u, lo_v, hi_v, 1e-7)
        if mk.IsDone():
            return _compound([mk.Face()])
    # as TILES - the face's own range and a band on each grown side - so no one face runs across a closed
    # surface's seam (the general fuse could not split a grown torus that did, and lost the whole mid-face)
    us = [lo_u, u0, u1, hi_u]
    vs = [lo_v, v0, v1, hi_v]
    tiles = []
    for a0, a1 in zip(us[:-1], us[1:], strict=True):
        for b0, b1 in zip(vs[:-1], vs[1:], strict=True):
            if a1 - a0 <= 1e-12 or b1 - b0 <= 1e-12:
                continue
            # the face's own range on its own surface (an extended copy of it, re-made as a B-spline, would lie
            # over the mid-face itself a hair off and spoil the fuse); the grown bands on the extended surface
            own = (a0, a1) == (u0, u1) and (b0, b1) == (v0, v1)
            mk = BRepBuilderAPI_MakeFace(own_surf if own else surf, a0, a1, b0, b1, 1e-7)
            if mk.IsDone():
                tiles.append(mk.Face())
    return _compound(tiles) if tiles else None


#: SHELL-16: drop sliver faces after the join
SLIVERS = True

#: SHELL-14: a face grown only along directions that do not close is grown as one face, not tiles
GROW_ONE_FACE = True

#: a surface that ends where its face does (a lofted B-spline wall, its offset) is carried on past its own ends by
#: this share of the reach before the face is grown on it, so it can reach the wall it runs into
GROW_EXTEND = 1.5


def _extended_surface(face, surf, length: float, sides: set[str], bounds, *, remake: bool = True):
    """The face's surface carried on `length` (its own units) past each of its own parameter ends in `sides`
    (OCC's BRepLib::ExtendFace: a B-spline or Bezier continued smoothly), or the surface itself when it cannot
    be: the extension must keep the face's own points where they are. An offset surface (the mid-face of a
    drafted wall whose one side is a B-spline) is not carried on by ExtendFace, so it is first re-made as a
    B-spline within EXTEND_APPROX of the length, on the same parameters, and that is carried on. (Its basis
    carried on and offset again is exact, but the general fuse took over 10 minutes on such offsets.)"""
    ext = _extend_face_surface(face, surf, length, sides, bounds)
    if ext is None and remake:
        bs = _as_bspline_face(surf, EXTEND_APPROX * length)
        if bs is not None:
            ext = _extend_face_surface(bs, surf, length, sides, bounds, slack=EXTEND_APPROX * length)
    return surf if ext is None else ext


#: an offset surface is re-made as a B-spline within this share of the extension length (far under the sew's
#: fuzzy value) before it is extended, of at most this degree and this many spans each way (a heavier B-spline
#: only slows the general fuse: degree 14 and 50 spans made one offshore part's fuse 70 s)
EXTEND_APPROX = 1e-5
EXTEND_APPROX_DEGREE = 6
EXTEND_APPROX_SPANS = 16


def _as_bspline_face(surf, tol: float):
    """A face over the whole of an offset surface re-made as a B-spline (the same parameters), or None."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.Geom import Geom_OffsetSurface
    from OCP.GeomAbs import GeomAbs_C2
    from OCP.GeomConvert import GeomConvert_ApproxSurface

    if not isinstance(surf, Geom_OffsetSurface):
        return None
    try:
        ap = GeomConvert_ApproxSurface(surf, float(tol), GeomAbs_C2, GeomAbs_C2, EXTEND_APPROX_DEGREE,
                                       EXTEND_APPROX_DEGREE, EXTEND_APPROX_SPANS, 0)
        if not ap.HasResult() or ap.MaxError() > tol:
            return None
        u0, u1, v0, v1 = surf.Bounds()
        mk = BRepBuilderAPI_MakeFace(ap.Surface(), u0, u1, v0, v1, 1e-7)
        return mk.Face() if mk.IsDone() else None
    except Exception as exc:  # noqa: BLE001 - the offset surface is grown as far as it goes
        logger.debug("shell: an offset surface could not be re-made as a B-spline (%s)", exc)
        return None


def _extend_face_surface(face, surf, length: float, sides: set[str], bounds, slack: float = 0.0):
    """ExtendFace on `face`; its surface when it reaches past `surf`'s own ends on every side asked and keeps the
    original face's points (those of `surf` over `bounds`) where they are, else None."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepLib import BRepLib
    from OCP.TopoDS import TopoDS_Face

    try:
        out = TopoDS_Face()
        BRepLib.ExtendFace_s(face, float(length), "u0" in sides, "u1" in sides, "v0" in sides, "v1" in sides, out)
        if out.IsNull():
            return None
        ext = BRep_Tool.Surface_s(out)
        have, got = surf.Bounds(), ext.Bounds()
        if not any((got[0] < have[0]) if n == "u0" else (got[1] > have[1]) if n == "u1" else
                   (got[2] < have[2]) if n == "v0" else (got[3] > have[3]) for n in sides):
            return None
        u0, u1, v0, v1 = bounds
        scale = max(length, 1e-12)
        for fu, fv in ((0.5, 0.5), (0.0, 0.0), (1.0, 1.0), (0.0, 1.0), (1.0, 0.0)):
            u, v = u0 + fu * (u1 - u0), v0 + fv * (v1 - v0)
            if surf.Value(u, v).Distance(ext.Value(u, v)) > 1e-6 * scale + 2.0 * slack:
                return None
        return ext
    except Exception as exc:  # noqa: BLE001 - the surface is grown as far as it goes
        logger.debug("shell: a surface could not be extended (%s)", exc)
        return None


def _held_sides(face, joined: list, bounds) -> set[str]:
    """Which sides of a face's parameter rectangle (u0, u1, v0, v1) a joined edge lies on: those are not grown."""
    from OCP.BRep import BRep_Tool
    from OCP.gp import gp_Pnt
    from OCP.ShapeAnalysis import ShapeAnalysis_Surface

    u0, u1, v0, v1 = bounds
    surf = BRep_Tool.Surface_s(face)
    sa = ShapeAnalysis_Surface(surf)
    eu, ev = 1e-6 * max(abs(u1 - u0), 1e-12), 1e-6 * max(abs(v1 - v0), 1e-12)
    pu = surf.UPeriod() if surf.IsUPeriodic() else None
    pv = surf.VPeriod() if surf.IsVPeriodic() else None

    def near(val: float, ref: float, eps: float, period: float | None) -> bool:
        d = val - ref
        if period:
            d = (d + 0.5 * period) % period - 0.5 * period
        return abs(d) <= max(eps, 1e-9)

    out: set[str] = set()
    for e in joined:
        uv = sa.ValueOfUV(gp_Pnt(*map(float, _edge_mid(e))), 1e-7)
        for name, val, ref, eps, per in (("u0", uv.X(), u0, eu, pu), ("u1", uv.X(), u1, eu, pu),
                                         ("v0", uv.Y(), v0, ev, pv), ("v1", uv.Y(), v1, ev, pv)):
            if near(val, ref, eps, per):
                out.add(name)
    return out


def _plane_union(a, b):
    """The union of two faces on one plane, as one face (the larger piece when it comes apart)."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain

    f = BRepAlgoAPI_Fuse(a, b)
    if not f.IsDone():
        return a
    u = ShapeUpgrade_UnifySameDomain(f.Shape(), True, True, True)
    u.Build()
    fs = _faces(u.Shape())
    return _compound(fs) if fs else a


def _cut_beyond(grown, face, joined: list, reach: float):
    """The grown plane with the strip beyond each joined straight edge taken off (a 2D cut in the plane)."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon
    from OCP.gp import gp_Pnt

    pl = _plane(face)
    if pl is None:
        return grown
    out = grown
    for e in joined:
        if not _is_line(e):
            continue
        p0, p1 = _ends(e)
        d = _outward(face, p0, p1, pl[1], 1e-3 * reach)
        if d is None:
            continue
        poly = BRepBuilderAPI_MakePolygon()
        for q in (p0, p1, p1 + d * 1.01 * reach, p0 + d * 1.01 * reach):
            poly.Add(gp_Pnt(*map(float, q)))
        poly.Close()
        strip = BRepBuilderAPI_MakeFace(BRep_Tool.Surface_s(face), poly.Wire(), True)
        if not strip.IsDone():
            continue
        cut = BRepAlgoAPI_Cut(out, strip.Face())
        if cut.IsDone():
            fs = _faces(cut.Shape())
            if fs:
                out = _compound(fs)          # every piece: a strip can part the band in two
    return out


#: an offset outline whose tolerance is above this share of the reach is rebuilt from its edges' 3D curves
GROW_TOL_SHARE = 1e-4


def _max_tol(shape) -> float:
    from OCP.ShapeAnalysis import ShapeAnalysis_ShapeTolerance
    from OCP.TopAbs import TopAbs_SHAPE

    return float(ShapeAnalysis_ShapeTolerance().Tolerance(shape, 1, TopAbs_SHAPE))


def _clean_wire(wire, reach: float):
    """The offset outline, or the same outline rebuilt edge by edge from its 3D curves when OCC's 2D offset left
    it a wild tolerance (a hole's circle came back with a tolerance of 138 mm on a plate whose plane is placed at
    its corner, and that one wire broke the general fuse of the whole body); None when it cannot be mended."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeWire
    from OCP.BRepTools import BRepTools_WireExplorer
    from OCP.TopoDS import TopoDS

    limit = GROW_TOL_SHARE * reach
    if _max_tol(wire) <= limit:
        return wire
    mw = BRepBuilderAPI_MakeWire()
    ex = BRepTools_WireExplorer(wire)
    while ex.More():
        e = ex.Current()
        if not BRep_Tool.Degenerated_s(e):
            first, last = BRep_Tool.Range_s(e)
            curve = BRep_Tool.Curve_s(e, 0.0, 1.0)
            if curve is None:
                return None
            mk = BRepBuilderAPI_MakeEdge(curve, first, last)
            if not mk.IsDone():
                return None
            # the wire runs the same way round (an outline one way, a hole the other)
            mw.Add(TopoDS.Edge_s(mk.Edge().Oriented(e.Orientation())))
            if not mw.IsDone():
                return None
        ex.Next()
    if not mw.IsDone():
        return None
    out = TopoDS.Wire_s(mw.Wire().Oriented(wire.Orientation()))
    return out if _max_tol(out) <= limit else None


def _outer_wire(face):
    from OCP.BRepTools import BRepTools

    return BRepTools.OuterWire_s(face)


def _inner_wires(face) -> list:
    """The face's wires other than its outline (its holes), in the face's own order."""
    from OCP.TopAbs import TopAbs_WIRE
    from OCP.TopoDS import TopoDS

    outer = _outer_wire(face)
    wm = _map(face, TopAbs_WIRE)
    return [TopoDS.Wire_s(wm.FindKey(i)) for i in range(1, wm.Extent() + 1) if not wm.FindKey(i).IsSame(outer)]


def _face_with_holes(surf, outline, holes: list):
    """A face on the plane `surf` bounded by `outline` with `holes` cut out, each hole run the other way round
    from the outline (one that would ADD area is turned round), or None."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.TopoDS import TopoDS

    if outline is None or outline.IsNull():
        return None
    mf = BRepBuilderAPI_MakeFace(surf, outline, True)
    if not mf.IsDone():
        return None
    face = mf.Face()
    if _signed_area(face) < 0:
        face = BRepBuilderAPI_MakeFace(surf, TopoDS.Wire_s(outline.Reversed()), True).Face()
    whole = _signed_area(face)
    for w in holes:
        for cand in (w, TopoDS.Wire_s(w.Reversed())):
            mk = BRepBuilderAPI_MakeFace(face)
            mk.Add(cand)
            if mk.IsDone() and 0 <= _signed_area(mk.Face()) < whole:
                face = mk.Face()
                whole = _signed_area(face)
                break
        else:
            return None
    return face


def _signed_area(face) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    g = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, g)
    return float(g.Mass())


def _left_over(face, grown) -> float:
    """The area of `face` not covered by `grown` (both on one plane)."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut

    cut = BRepAlgoAPI_Cut(face, grown)
    if not cut.IsDone():
        return float("inf")
    return sum(_area(f) for f in _faces(cut.Shape()))


def _offset_region(surf, wire, dist: float, join) -> list:
    """The region inside `wire` (on the plane `surf`) offset by `dist` (outward when positive, inward when
    negative), as faces - the largest first; [] when nothing is left (a hole shrunk away) or it cannot be done.
    OCC's 2D offset takes its sign from how the wire runs against the plane's normal, so the sign is checked
    on the result: an offset that went the wrong way (a 20 mm hole of a base plate grew to 30 mm when asked
    to shrink to 10) is done again the other way."""
    from OCP.BRepOffsetAPI import BRepOffsetAPI_MakeOffset
    from OCP.TopAbs import TopAbs_WIRE
    from OCP.TopoDS import TopoDS

    region = _face_with_holes(surf, wire, [])
    if region is None:
        return []
    whole = _area(region)
    for signed in (dist, -dist):
        mk = BRepOffsetAPI_MakeOffset(region, join)
        mk.Perform(signed)
        if not mk.IsDone():
            if signed == dist:
                continue
            return []
        wm = _map(mk.Shape(), TopAbs_WIRE)
        out = []
        for i in range(1, wm.Extent() + 1):
            w = _clean_wire(TopoDS.Wire_s(wm.FindKey(i)), abs(dist))
            f = _face_with_holes(surf, w, []) if w is not None else None
            if f is not None and _area(f) > 0:
                out.append(f)
        total = sum(_area(f) for f in out)
        if (total > whole) if dist > 0 else (total < whole):
            out.sort(key=lambda f: -_area(f))
            return out
    return []


def _grow_plane(face, reach: float, joined: list | None = None):
    """A plane face grown `reach` past its edges in its own plane: its outline offset outward and each hole
    offset inward on its own (a hole that shrinks away is gone), the shrunk holes cut from the grown outline.
    Each wire is offset alone: OCC's 2D offset of a whole face with holes grew a 20 mm hole of a bolted base
    plate to 30 mm instead of 10 mm, and left another hole's circle a 138 mm tolerance."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.GeomAbs import GeomAbs_Arc, GeomAbs_Intersection
    from OCP.ShapeFix import ShapeFix_Face

    surf = BRep_Tool.Surface_s(face)
    holes = _inner_wires(face)
    for join in (GeomAbs_Intersection, GeomAbs_Arc):
        try:
            grown = _offset_region(surf, _outer_wire(face), reach, join)
            if not grown:
                continue
            out = grown[0]
            for w in holes:
                for left in _offset_region(surf, w, -reach, join):
                    cut = BRepAlgoAPI_Cut(out, left)
                    if not cut.IsDone():
                        raise ValueError("a shrunk hole could not be cut out")
                    fs = _faces(cut.Shape())
                    if not fs:
                        raise ValueError("a shrunk hole took the whole face")
                    out = _compound(fs) if len(fs) > 1 else fs[0]
            if len(_faces(out)) == 1:
                fix = ShapeFix_Face(_faces(out)[0])
                fix.Perform()
                out = fix.Face()
            if joined:
                out = _cut_beyond(out, face, joined, reach)
                out = _plane_union(out, face)
            # the grown face must hold the whole face it was grown from
            if _area(out) >= _area(face) * (1 - 1e-9) and _left_over(face, out) <= 1e-6 * _area(face):
                return out
        except Exception as exc:  # noqa: BLE001 - try the other join, then give up growing this face
            logger.debug("shell: a plane could not be grown (%s)", exc)
    return None


#: the deflections (shares of the face's box diagonal) _inner_point meshes a face at, coarse first
INNER_MESH_SHARES = (0.05, 0.005, 0.0005)
#: ... and how many of each mesh's largest triangles it tries for a middle inside the face
INNER_TRIES = 64


def _inner_point(face):
    """A point inside the face (its own units), or None: the middle of the largest triangle of the face's own
    triangulation (UV coordinates, so on the surface exactly) - inside any face, however thin (a 1.5 mm band
    along a 200 mm edge has no point of a coarse parameter grid in it). A curved sliver the coarse mesher
    cannot triangulate (a 1 mm band along a 550 mm curved edge) is meshed again finer. The point must lie IN the
    face: a coarse mesh cuts across a curved border (a 2 mm ring round a 40 mm hole, meshed at a 9 mm sag), so a
    triangle's middle can fall outside it; the largest triangle whose middle is in the face is taken, finer
    meshes after."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.gp import gp_Pnt2d
    from OCP.TopAbs import TopAbs_IN
    from OCP.TopLoc import TopLoc_Location

    from meshpipeline.cad.occ_box import incremental_mesh

    lo, hi = _box(face)
    size = float(np.linalg.norm(hi - lo)) or 1.0
    fallback = None
    for share in INNER_MESH_SHARES:
        incremental_mesh(face, share * size, 0.5, relative=False, parallel=False)
        tri = BRep_Tool.Triangulation_s(face, TopLoc_Location())
        if tri is None or tri.NbTriangles() == 0 or not tri.HasUVNodes():
            continue
        sized = []
        for k in range(1, tri.NbTriangles() + 1):
            a, b, c = tri.Triangle(k).Get()
            pa, pb, pc = tri.UVNode(a), tri.UVNode(b), tri.UVNode(c)
            A = abs((pb.X() - pa.X()) * (pc.Y() - pa.Y()) - (pc.X() - pa.X()) * (pb.Y() - pa.Y()))
            sized.append((-A, k, ((pa.X() + pb.X() + pc.X()) / 3.0, (pa.Y() + pb.Y() + pc.Y()) / 3.0)))
        sized.sort()
        if fallback is None:
            fallback = sized[0][2]
        for _a, _k, uv in sized[:INNER_TRIES]:
            if BRepClass_FaceClassifier(face, gp_Pnt2d(*uv), 1e-9).State() == TopAbs_IN:
                q = BRepAdaptor_Surface(face, False).Value(*uv)
                return np.array([q.X(), q.Y(), q.Z()])
    if fallback is None:
        return None
    q = BRepAdaptor_Surface(face, False).Value(*fallback)
    return np.array([q.X(), q.Y(), q.Z()])


def join_body(mine: list[_Mid], body_faces: list, solid: _Solid, *, t_max: float, fuzzy: float,
              remake: bool = True, patch_alone: bool = True):
    """SHELL-3 v2 for one body: (the fused shape, the kept faces, each kept face's mid-face index into `mine`,
    for each mid-face the extensions it kept as [(other mid index or None, area)])."""
    from OCP.BOPAlgo import BOPAlgo_Builder
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape

    grown = []
    for m in mine:
        g = grow(m.original, 0.5 * t_max + GROW_WALLS * m.t,
                 joined_edges(m, mine, fuzzy, curved_only=m.plane is not None), remake=remake,
                 extend=remake or not m.remade)
        grown.append(g)
    b = BOPAlgo_Builder()
    from OCP.BRep import BRep_Tool as _BT

    for m, g in zip(mine, grown, strict=True):
        # a free-form mid-face's grown patch lies over the mid-face itself (its parameter box widened), on a surface
        # the fuse does not merge with the mid-face's own: both in the fuse were the same wall twice (a twisted
        # strap held 29% more metal than it has). The patch alone goes in; its pieces inside the mid-face are the
        # mid-face's own (read by geometry below).
        if patch_alone and g is not None and isinstance(_BT.Surface_s(m.original), FREE_FORM):
            continue
        b.AddArgument(m.original)
    for g in grown:
        for tile in (_faces(g) if g is not None else []):
            b.AddArgument(tile)
    # the faces of the part itself as ONE argument: they already meet edge to edge, and the general fuse does not
    # intersect the faces of one argument with each other (a fan housing's skin against itself was most of its join)
    if body_faces:
        b.AddArgument(_compound(body_faces))
    b.SetFuzzyValue(fuzzy)
    b.SetRunParallel(False)
    b.SetNonDestructive(True)
    b.Perform()
    if b.HasErrors():
        raise ValueError("the grown mid-faces could not be fused")
    fused = b.Shape()
    fmap = _map(fused, TopAbs_FACE)
    n = fmap.Extent()
    owners: list[set[int]] = [set() for _ in range(n + 1)]
    core: list[set[int]] = [set() for _ in range(n + 1)]
    skin = [False] * (n + 1)          # a piece of the part's own CAD faces

    # WHICH FACE EACH PIECE IS A PIECE OF, by geometry (a point inside the piece, lying in that face): the fuse's
    # own history loses a face it merges with a coincident one (a torus mid-face and its grown copy that wraps
    # round the seam came back "deleted")
    tol = 10.0 * fuzzy + 1e-9
    sources = [(i, "core", m.original, m.box) for i, m in enumerate(mine)]
    sources += [(i, "grown", tile, _box(tile)) for i, g in enumerate(grown) if g is not None for tile in _faces(g)]
    sources += [(-1, "skin", f, _box(f)) for f in body_faces]
    from OCP.TopoDS import TopoDS as _T

    # a piece the fuse's history gives only to the part's own faces is skin, read without a point (meshing every
    # skin piece of a fan housing's extruded B-spline walls for a point took minutes); a piece any mid-face or grown
    # tile may share is read by geometry, as below
    def pieces_of(f) -> list[int]:
        mod = _listed(b.Modified(f))
        got = mod if mod else ([] if b.IsDeleted(f) else [f])
        return [k for k in (fmap.FindIndex(x) for x in got) if k > 0]

    of_skin = {k for f in body_faces for k in pieces_of(f)}
    of_mids = {k for m in mine for k in pieces_of(m.original)}
    of_mids |= {k for g in grown if g is not None for tile in _faces(g) for k in pieces_of(tile)}
    # MID_INDEX: the sources' boxes as arrays - a piece is read only against the sources whose box it lies near (with
    # a margin), in the same order: the box test below drops the rest anyway
    src_lo = np.array([box[0] for _i, _w, _f, box in sources], float).reshape(-1, 3)
    src_hi = np.array([box[1] for _i, _w, _f, box in sources], float).reshape(-1, 3)
    for k in range(1, n + 1):
        if k in of_skin and k not in of_mids:
            skin[k] = True
            continue
        q = _inner_point(_T.Face_s(fmap.FindKey(k)))
        if q is None:
            continue
        if MID_INDEX:
            r = tol + _SLACK * (tol + 1.0)
            near = np.flatnonzero(np.all((q >= src_lo - r) & (q <= src_hi + r), axis=1))
            near_sources = [sources[j] for j in near]
        else:
            near_sources = sources
        for i, what, f, box in near_sources:
            if not _near_box(q, box, tol) or not _in_face(f, q, IN_FACE_SHARE * tol) or _dist(_vertex(q), f) > tol:
                continue
            if what == "skin":
                skin[k] = True
            else:
                owners[k].add(i)
                if what == "core":
                    core[k].add(i)
    # ... and by the fuse's own history too, for the mid-faces themselves: a piece of a mid-face whose inner point
    # cannot be read (an offset B-spline piece the mesher will not triangulate) is still that mid-face, never lost
    for i, m in enumerate(mine):
        pieces = _listed(b.Modified(m.original))
        if not pieces and not b.IsDeleted(m.original):
            pieces = [m.original]
        for piece in pieces:
            k = fmap.FindIndex(piece)
            if k > 0 and not core[k] and not owners[k]:
                owners[k].add(i)
                core[k].add(i)
    e2f = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(fused, TopAbs_EDGE, TopAbs_FACE, e2f)
    face_edges: list[list[int]] = [[] for _ in range(n + 1)]
    edge_faces: list[list[int]] = [[]]
    for ei in range(1, e2f.Extent() + 1):
        fs = sorted({fmap.FindIndex(f) for f in _listed(e2f.FindFromIndex(ei))} - {0})
        edge_faces.append(fs)
        for k in fs:
            face_edges[k].append(ei)
    inside: dict[int, bool] = {}

    def in_material(k: int) -> bool:
        if k not in inside:
            from OCP.TopoDS import TopoDS

            p = _inner_point(TopoDS.Face_s(fmap.FindKey(k)))
            inside[k] = p is not None and solid.strictly_inside(p)
        return inside[k]

    def blocked(ei: int, i: int) -> bool:
        return any(owners[h] and i not in owners[h] for h in edge_faces[ei])

    kept_ext: dict[int, set[int]] = {}
    for i in range(len(mine)):
        start = [k for k in range(1, n + 1) if i in core[k]]
        seen = set(start)
        todo = list(start)
        ext: set[int] = set()
        while todo:
            k = todo.pop()
            for ei in face_edges[k]:
                if blocked(ei, i):
                    continue
                for g in edge_faces[ei]:
                    if g in seen or i not in owners[g] or core[g]:
                        continue
                    seen.add(g)
                    if in_material(g):
                        ext.add(g)
                        todo.append(g)
        # (c): keep the pieces of an extension that reach another mid-face, or run to the part's own skin (a wall
        # whose mid-face stopped short of its end); a stub ending inside the material (a thick region) is dropped
        comps, left = [], set(ext)
        while left:
            s0 = min(left)
            comp, stack = {s0}, [s0]
            left.discard(s0)
            while stack:
                k = stack.pop()
                for ei in face_edges[k]:
                    for g in edge_faces[ei]:
                        if g in left:
                            left.discard(g)
                            comp.add(g)
                            stack.append(g)
            comps.append(comp)
        keep: set[int] = set()
        for comp in comps:
            meets = any(blocked(ei, i) and any(owners[h] and i not in owners[h] and (core[h] or in_material(h))
                                               for h in edge_faces[ei])
                        for k in comp for ei in face_edges[k])
            meets = meets or any(any(skin[h] for h in edge_faces[ei]) and not any(i in core[h] for h in edge_faces[ei])
                                 for k in comp for ei in face_edges[k])
            if meets:
                keep |= comp
        kept_ext[i] = keep
    chosen: dict[int, int] = {}
    for k in range(1, n + 1):
        if core[k]:
            chosen[k] = min(core[k])
    for i in sorted(kept_ext):
        for k in sorted(kept_ext[i]):
            chosen.setdefault(k, i)
    from OCP.TopoDS import TopoDS

    kept =[TopoDS.Face_s(fmap.FindKey(k)) for k in sorted(chosen)]
    owner = [chosen[k] for k in sorted(chosen)]
    reached: list[list[tuple[int | None, float]]] = [[] for _ in mine]
    for i, ks in kept_ext.items():
        for k in sorted(ks):
            others = sorted({o for ei in face_edges[k] for h in edge_faces[ei] for o in owners[h]} - {i})
            reached[i].append((others[0] if others else None, _area(TopoDS.Face_s(fmap.FindKey(k)))))
    return _compound(kept), kept, owner, reached


def _face_bodies(shape, faces_map) -> tuple[list[int], list]:
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    smap = _map(shape, TopAbs_SOLID)
    solids = [TopoDS.Solid_s(smap.FindKey(i)) for i in range(1, smap.Extent() + 1)]
    body = [-1] * faces_map.Extent()
    for b, s in enumerate(solids):
        ex = TopExp_Explorer(s, TopAbs_FACE)
        while ex.More():
            k = faces_map.FindIndex(ex.Current())
            if k > 0 and body[k - 1] < 0:
                body[k - 1] = b
            ex.Next()
    return body, solids


def _neighbours(shape, faces_map) -> list[set[int]]:
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape

    e2f = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, e2f)
    out: list[set[int]] = [set() for _ in range(faces_map.Extent())]
    for i in range(1, e2f.Extent() + 1):
        ks = {faces_map.FindIndex(f) - 1 for f in _listed(e2f.FindFromIndex(i))} - {-1}
        for a in ks:
            out[a] |= ks - {a}
    return out


def _regions(faces: list[int], neighbours: list[set[int]]) -> list[list[int]]:
    left, out = set(faces), []
    for f in sorted(faces):
        if f not in left:
            continue
        group, todo = [], [f]
        left.discard(f)
        while todo:
            x = todo.pop()
            group.append(x)
            for y in sorted(neighbours[x] & left):
                left.discard(y)
                todo.append(y)
        out.append(sorted(group))
    return out


#: SHELL-56, A THICK REGION IS THICK METAL, NOT A SPECK: a body is mixed (thin walls and thick regions) when faces of
#: it are thick or solid, and on 50 of the 334 board parts that made it so. On 8 of them every such region was a face
#: or two of 0.04 to 562 mm2 against walls of 0.2 to 19 mm - a counterbore's seat, a 4 x 4 mm land, a dimple, a
#: faceplate's 34 lands (0.06% of its surface) - and the part was told "a thick region stays solid" for nothing. No
#: lump of metal thicker than its wall fits in so little surface: a boss two walls across and one wall high has about
#: 9 walls squared of it. A region is THICK when its surface is at least SPECK_WALLS2 times the square of the
#: thickest shell wall it touches (its faces' neighbours, else theirs, else the body's thickest shell wall); a region
#: under that is a speck, counted in the body's row ("specks") and not listed among the regions that stay solid; a
#: body all of whose regions are specks reads "shell". Read on the board, any floor from 4 to 6 walls squared turns
#: the same 8 parts to shell (renders: each a plate with seats, lands or dimples), and keeps mixed every part whose
#: bosses, lips, flanges, studs and cores show in its render. Reporting only: the mid-surface, its joins and the
#: record's checks are made from the faces' roles exactly as before.
SPECK_FLOOR = True
SPECK_WALLS2 = 4.0


def _shell_walls(pairs: list) -> dict[int, float]:
    """Each face's thickest shell wall (mm), for the faces that are a side of one."""
    shell_wall: dict[int, float] = {}
    for p in pairs:
        if p.shell and math.isfinite(p.thickness):
            for k in (p.a, p.b):
                shell_wall[k] = max(shell_wall.get(k, 0.0), float(p.thickness))
    return shell_wall


def _touching_wall(g: dict, index: dict, neighbours: list[set[int]], shell_wall: dict[int, float],
                   default: float) -> float:
    """The thickest shell wall a region of faces touches: its faces' neighbours', else theirs, else `default`."""
    ring = {index[n] for n in g["faces"] if n in index}
    for _depth in range(2):
        ring = ring.union(*(neighbours[k] for k in ring))
        near = [shell_wall[k] for k in ring if k in shell_wall]
        if near:
            return max(near)
    return default


def _drop_specks(bodies: list[dict], pairs: list, body_of: list[int], body_names: list[str], names: list[str],
                 neighbours: list[set[int]]) -> None:
    """SHELL-56 on the body rows (in place): each mixed body's regions under SPECK_WALLS2 x (the thickest shell wall
    they touch)^2 are taken out of its solid regions and counted as specks; a body left with none reads shell."""
    index = {n: k for k, n in enumerate(names)}
    shell_wall = _shell_walls(pairs)
    for row in bodies:
        if row.get("verdict") != "mixed" or not row.get("solid_regions"):
            continue
        b = body_names.index(row["body"])
        body_walls = [w for k, w in shell_wall.items() if body_of[k] == b]
        if not body_walls:
            continue
        real: list[dict] = []
        specks: list[dict] = []
        for g in row["solid_regions"]:
            wall = _touching_wall(g, index, neighbours, shell_wall, max(body_walls))
            (real if float(g["area_mm2"]) >= SPECK_WALLS2 * wall * wall else specks).append(g)
        if not specks:
            continue
        speck_area = float(sum(float(g["area_mm2"]) for g in specks))
        row["specks"] = {"regions": len(specks), "area_mm2": _r(speck_area)}
        if real:
            row["solid_regions"] = real
            continue
        del row["solid_regions"]
        row["verdict"] = "shell"
        row["why"] = (f"every wall is a plate or a thin wall ({len(specks)} small face region"
                      f"{'' if len(specks) == 1 else 's'} too small to hold metal thicker than the wall)")


#: SHELL-60, HOW BIG WHAT A SHELL LEAVES OUT IS: a shell mesh has no element for a mixed body's thick regions (no
#: solid is made beside a shell, SHSTAGE-7), nor for a body with no shell. To say so in numbers (SHSTAGE-9), each
#: thick region gets its SIZE (its faces' box, mm, largest side first) and about how much METAL it holds (mm3): the
#: points of a grid over the regions' boxes (grown by the body's thickest shell wall) that lie inside the body and
#: more than half a wall from every sewn mid-face - metal no shell element stands for - each counted for the region
#: whose box is nearest; a body with no shell gets its size (its volume is measured already). About THICK_POINTS
#: points a body and THICK_WORK exact readings a part at most (each point's inside test and each distance to a
#: mid-face counts one) - counted in work, never in seconds, so the record is the same on any machine under any load:
#: past it a region's metal is not given (None) and the words say only its surface. Reporting only: the mid-surface,
#: its joins and the record's checks are made exactly as before.
THICK_MEASURE = True
THICK_POINTS = 6000
THICK_WORK = 60000
#: FORK MAP: the points read ahead in one piece (on one core) by the SHELL-60 measure
THICK_SPAN = 400
#: SHELL-60 READ BY RUNS: the exact solid classifier reads every face of the body for every grid point (10 ms a point
#: on a 400-face milled plate: a quarter of a 10-plate assembly's extraction, a third of a pocketed box's - only to
#: say what was left out). But inside or outside changes only across the skin. So every grid segment between two
#: neighbouring points that the skin may come near is marked, and points joined by unmarked segments along a grid
#: line - no skin between them - are one RUN: the exact classifier reads one point of it for all. A point the skin
#: comes near is a run of its own and read as before. Where the skin may be: each face's own box (from its geometry,
#: never smaller than the face), grown by its tolerance and THICK_RUN_GROW deflections - or, finer, the boxes of the
#: triangles of a COPY of the body meshed within THICK_RUN_DEFLECTION cells (the body itself is not touched), but only
#: on a face whose triangles are CHECKED: their area within THICK_RUN_AREA of the face's own and every triangle's
#: centre and corner within one deflection of the exact surface. A stamped part's faces were meshed up to 17% off
#: their area and 0.48 mm off their surface (s09's runout): a mesh is not trusted unchecked. (Cutting each line with
#: the skin by OpenCASCADE's line intersector was tried first: it missed crossings beside a fillet running along the
#: line, 8 points of s09 wrong, and its answers changed with what had been read on the body before.)
THICK_RUNS = True
THICK_RUN_DEFLECTION = 0.03
THICK_RUN_GROW = 3.0
THICK_RUN_AREA = 0.005
#: ... a face of any other surface (free-form, cone, sphere, torus) is checked the same way, its centres' gaps read
#: one by one: up to this many triangles (past it, its box)
THICK_RUN_FREE_MAX = 2000


def _face_box_grown(f, grow: float) -> np.ndarray | None:
    """THICK_RUNS: a face's box from its geometry, grown; None when it has none."""
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    b = Bnd_Box()
    BRepBndLib.Add_s(f, b, False)
    if b.IsVoid():
        return None
    x0, y0, z0, x1, y1, z1 = b.Get()
    return np.array([[[x0 - grow, y0 - grow, z0 - grow], [x1 + grow, y1 + grow, z1 + grow]]])


def _checked_triangles(f, deflection: float) -> np.ndarray | None:
    """THICK_RUNS: (triangles, 3, xyz) of a meshed face when its triangles hold the face's own area (THICK_RUN_AREA)
    and every centre and corner lies within `deflection` of the exact surface; else None."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Plane
    from OCP.TopLoc import TopLoc_Location

    s = BRepAdaptor_Surface(f, True)
    kind = s.GetType()
    loc = TopLoc_Location()
    tri = BRep_Tool.Triangulation_s(f, loc)
    if tri is None or tri.NbTriangles() == 0:
        return None
    if kind not in (GeomAbs_Plane, GeomAbs_Cylinder) and tri.NbTriangles() > THICK_RUN_FREE_MAX:
        return None
    trsf = loc.Transformation()
    nodes = np.array([tri.Node(i).Transformed(trsf).Coord() for i in range(1, tri.NbNodes() + 1)])
    ids = np.array([tri.Triangle(i).Get() for i in range(1, tri.NbTriangles() + 1)]) - 1
    corners = nodes[ids]
    area = 0.5 * float(np.linalg.norm(np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]),
                                      axis=1).sum())
    true = _area(f)
    if true <= 0 or abs(area - true) > THICK_RUN_AREA * true:
        return None
    centres = np.vstack([corners.mean(axis=1), corners.reshape(-1, 3)])
    if kind == GeomAbs_Plane:
        pl = s.Plane()
        off = np.abs((centres - np.array(pl.Location().Coord())) @ np.array(pl.Axis().Direction().Coord()))
    elif kind == GeomAbs_Cylinder:
        c = s.Cylinder()
        o, z = np.array(c.Location().Coord()), np.array(c.Axis().Direction().Coord())
        v = centres - o
        off = np.abs(np.linalg.norm(v - np.outer(v @ z, z), axis=1) - c.Radius())
    else:
        # any other surface: each centre's gap to the point of the surface found for it - a point OF the surface, so
        # never less than the true distance (a search that finds a farther point only turns the face's mesh down)
        from OCP.gp import gp_Pnt
        from OCP.ShapeAnalysis import ShapeAnalysis_Surface

        sa = ShapeAnalysis_Surface(BRep_Tool.Surface_s(f))
        centres = corners.mean(axis=1)                  # (the corners are the surface's own points, made from (u, v))
        off = np.empty(len(centres))
        for k, q in enumerate(centres):
            sa.ValueOfUV(gp_Pnt(*map(float, q)), 1e-3 * deflection)
            off[k] = sa.Gap()
            if off[k] > deflection:
                return None
    return corners if float(off.max()) <= deflection else None


def _skin_triangle_boxes(solid, deflection: float) -> np.ndarray | None:
    """THICK_RUNS: (n, 2, 3) boxes the skin lies in: a checked face's triangles' boxes, every other face's own box;
    each grown by THICK_RUN_GROW deflections and its face's tolerance. None when a face has no box."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
    from OCP.BRepMesh import BRepMesh_IncrementalMesh

    copy = BRepBuilderAPI_Copy(solid, True, False).Shape()
    BRepMesh_IncrementalMesh(copy, deflection, False, 0.5, False)
    boxes = []
    for f in _faces(copy):
        grow = THICK_RUN_GROW * deflection + BRep_Tool.Tolerance_s(f)
        corners = _checked_triangles(f, deflection)
        if corners is None:
            box = _face_box_grown(f, grow)
            if box is None:
                return None
            boxes.append(box)
            continue
        boxes.append(np.stack([corners.min(axis=1) - grow, corners.max(axis=1) + grow], axis=1))
    return np.concatenate(boxes) if boxes else None


def _told_by_runs(solid, pts: np.ndarray, origin: np.ndarray, h: float, classify) -> list[bool] | None:
    """THICK_RUNS: each grid point's inside reading (True: IN); `pts` = origin + (index + 0.5) h; `classify(points)`
    the exact classifier's readings of those points (a list of indices, in order; read on several cores by the
    caller). None (read every point as before) when a face of the body has no box."""
    n = len(pts)
    if n == 0:
        return []
    boxes = _skin_triangle_boxes(solid, THICK_RUN_DEFLECTION * h)
    if boxes is None:
        return None
    idx = np.rint((pts - origin) / h - 0.5).astype(np.int64)
    lo_i = idx.min(axis=0)
    dims = idx.max(axis=0) - lo_i + 1
    axis = int(np.argmax(dims))                             # (runs along the longest side: fewest lines)
    b, c = [k for k in range(3) if k != axis]
    # touched[j_b, j_c, j]: the segment from index j to j + 1 along the axis, on the line (j_b, j_c), meets a box
    touched = np.zeros((dims[b], dims[c], max(int(dims[axis]) - 1, 1)), dtype=bool)
    rel = (boxes - origin) / h - 0.5 - lo_i                 # (boxes in index units, relative to the grid's corner)
    lb = np.ceil(rel[:, 0, b]).astype(np.int64)
    hb = np.floor(rel[:, 1, b]).astype(np.int64)
    lc = np.ceil(rel[:, 0, c]).astype(np.int64)
    hc = np.floor(rel[:, 1, c]).astype(np.int64)
    la = np.ceil(rel[:, 0, axis] - 1.0).astype(np.int64)     # (segment j spans index j to j + 1)
    ha = np.floor(rel[:, 1, axis]).astype(np.int64)
    keep = (hb >= 0) & (lb < dims[b]) & (hc >= 0) & (lc < dims[c]) & (ha >= 0) & (la < touched.shape[2])
    for x0, x1, y0, y1, z0, z1 in zip(lb[keep], hb[keep], lc[keep], hc[keep], la[keep], ha[keep], strict=True):
        touched[max(x0, 0):x1 + 1, max(y0, 0):y1 + 1, max(z0, 0):z1 + 1] = True
    rel_idx = idx - lo_i
    order = np.lexsort((rel_idx[:, axis], rel_idx[:, c], rel_idx[:, b]))
    runs: list[list[int]] = []
    prev = None
    for i in order:
        jb, jc, ja = int(rel_idx[i, b]), int(rel_idx[i, c]), int(rel_idx[i, axis])
        joined = (prev is not None and int(rel_idx[prev, b]) == jb and int(rel_idx[prev, c]) == jc
                  and int(rel_idx[prev, axis]) == ja - 1 and not touched[jb, jc, ja - 1])
        if joined:
            runs[-1].append(int(i))
        else:
            runs.append([int(i)])
        prev = i
    # each run's first and last point are read; a run whose two readings differ - the classifier itself slipped on
    # one (a funnel: a point 1.4 mm clear of the skin read outside, the next inside) - is read point by point
    ends = sorted({r[0] for r in runs} | {r[-1] for r in runs})
    state = dict(zip(ends, (bool(x) for x in classify(ends)), strict=True))     # (in point order, as today)
    split = sorted(i for r in runs if state[r[0]] != state[r[-1]] for i in r[1:-1])
    if split:
        state.update(zip(split, (bool(x) for x in classify(split)), strict=True))
    out = [False] * n
    for r in runs:
        for i in r:
            out[i] = state[i] if i in state else state[r[0]]
    return out


def _box_gap_to(points: np.ndarray, lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
    """Each point's distance to the box (0 inside it)."""
    return np.linalg.norm(np.maximum(np.maximum(lo - points, 0.0), points - hi), axis=1)


def _thick_measure(solid, regions: list[list], walls: list[tuple], *, mm: float, work: list[int]) -> list[dict]:
    """SHELL-60 for one body: [{"size_mm", "volume_mm3"}] per region (a list of the body's CAD faces); `walls` the
    body's sewn mid-faces as (face, wall) in the shape's units. `work`: [the exact readings left to the part], spent
    here; "volume_mm3" is None for every region when it runs out. The exact classifier reads every point (the quick
    inside test's answers differ near the skin and change the volume): the points the work can reach are read ahead
    on several cores instead."""
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_IN

    boxes = [_box(_compound(r)) for r in regions]
    out: list[dict] = [{"size_mm": [_r(x * mm) for x in sorted((hi - lo).tolist(), reverse=True)],
                        "volume_mm3": None} for lo, hi in boxes]
    t_max = max((float(t) for _f, t in walls), default=0.0)
    grown = [(lo - t_max, hi + t_max) for lo, hi in boxes]
    total = sum(float(np.prod(hi - lo)) for lo, hi in grown)
    if total <= 0 or not walls:
        return out
    h = (total / THICK_POINTS) ** (1.0 / 3.0)
    origin = np.min(np.array([lo for lo, _hi in grown]), axis=0)
    cells = []
    for lo, hi in grown:
        i0 = np.floor((lo - origin) / h).astype(np.int64)
        i1 = np.ceil((hi - origin) / h).astype(np.int64)
        axes = [np.arange(a, b) for a, b in zip(i0, i1, strict=True)]
        cells.append(np.stack(np.meshgrid(*axes, indexing="ij"), axis=-1).reshape(-1, 3))
    idx = np.unique(np.concatenate(cells), axis=0)
    pts = origin + (idx + 0.5) * h
    owner = np.argmin(np.stack([_box_gap_to(pts, lo, hi) for lo, hi in boxes], axis=1), axis=1)
    wall_lo = np.array([_box(f)[0] for f, _t in walls])
    wall_hi = np.array([_box(f)[1] for f, _t in walls])
    half = np.array([0.5 * float(t) for _f, t in walls])
    clf = BRepClass3d_SolidClassifier(solid)
    tol = 1e-6 * h
    counts = [0] * len(regions)
    inside = 0
    metal_lo = [np.full(3, np.inf) for _ in regions]
    metal_hi = [np.full(3, -np.inf) for _ in regions]

    def told_of(span: tuple[int, int]) -> list[bool]:
        # each point's reading, as the loop below reads it (FORK MAP: read ahead on several cores, in spans)
        c = BRepClass3d_SolidClassifier(solid)
        got = []
        for q in pts[span[0]:span[1]]:
            c.Perform(gp_Pnt(*map(float, q)), tol)
            got.append(c.State() == TopAbs_IN)
        return got

    # only the points the work left can reach are read ahead (each costs at least one reading)
    reach = min(len(pts), max(0, work[0]))
    ahead: list[bool] = []
    if THICK_RUNS:
        def told_at(which: list[int]) -> list[bool]:
            # these points' readings (FORK MAP: on several cores, in pieces of THICK_SPAN points)
            c = BRepClass3d_SolidClassifier(solid)
            got = []
            for i in which:
                c.Perform(gp_Pnt(*map(float, pts[i])), tol)
                got.append(c.State() == TopAbs_IN)
            return got

        def exact(which: list[int]) -> list[bool]:
            pieces = [which[a:a + THICK_SPAN] for a in range(0, len(which), THICK_SPAN)]
            if fork_workers(len(pieces), 2) > 1:
                return [t for got in fork_map(told_at, pieces, what="metal points", min_items=2) for t in got]
            return told_at(which)

        try:
            ahead = _told_by_runs(solid, pts[:reach], origin, h, exact) or []
        except Exception as exc:  # noqa: BLE001 - read point by point, as before
            logger.debug("shell: the metal points were not read in runs (%s)", type(exc).__name__)
            ahead = []
    if not ahead:
        spans = [(a, min(a + THICK_SPAN, reach)) for a in range(0, reach, THICK_SPAN)]
        # (on one core nothing is read ahead: the loop reads each point as before, and stops where the work ends)
        ahead = ([t for got in fork_map(told_of, spans, what="metal points", min_items=2) for t in got]
                 if fork_workers(len(spans), 2) > 1 else [])
    for n_p, (p, k) in enumerate(zip(pts, owner, strict=True)):
        work[0] -= 1
        if work[0] < 0:
            return out
        if n_p < len(ahead):
            told = ahead[n_p]
        else:
            clf.Perform(gp_Pnt(*map(float, p)), tol)
            told = clf.State() == TopAbs_IN
        if not told:
            continue
        inside += 1
        gap = np.linalg.norm(np.maximum(np.maximum(wall_lo - p, 0.0), p - wall_hi), axis=1)
        near = [int(j) for j in np.argsort(gap, kind="stable") if gap[j] <= half[j]]
        carried = False
        if near:
            v = _vertex(p)
            for j in near:
                work[0] -= 1
                if _dist(v, walls[j][0]) <= half[j] * (1.0 + 1e-6):
                    carried = True
                    break
        if work[0] < 0:
            return out
        if not carried:
            counts[int(k)] += 1
            metal_lo[int(k)] = np.minimum(metal_lo[int(k)], p)
            metal_hi[int(k)] = np.maximum(metal_hi[int(k)], p)
    cell = (h * mm) ** 3
    scale = _metal_scale(solid, grown, inside * cell, mm)
    for row, c, lo, hi, (flo, fhi) in zip(out, counts, metal_lo, metal_hi, boxes, strict=True):
        row["volume_mm3"] = _r(c * cell * scale)
        if c:
            # MIXED-17: a side of the faces' box thinner than one cell (a flat face's) is told as its metal's
            ext = np.where(fhi - flo < h, hi - lo + h, fhi - flo)
            row["size_mm"] = [_r(x * mm) for x in sorted(ext.tolist(), reverse=True)]
    return out


#: MIXED-17, A REGION'S METAL IS NEVER MORE THAN THE BODY: SHELL-60 counts each inside grid point as a whole cell of
#: side h = (grown boxes' volume / THICK_POINTS)^(1/3). Where h passes the wall (cen_r0553: h about 3.5 mm on 2 mm
#: walls) the points fall on the walls in step with the grid and the count runs over the metal: one region read 59,667
#: mm3 of a 49,873 mm3 body, "120% of the part's volume". The body's exact volume is known, so the count is scaled to
#: it: when the grown boxes hold the whole body, the inside points stand for exactly the body's volume (each region
#: then gets its share of the points times that volume - a ratio, true on average at any h); when they hold part of
#: it, the inside points never stand for more than the body. Same points, same work: a finer grid would cost cubes.
#: The told size was the faces' box (pub_0018's one flat annulus face: "60.5 x 60.5 x 2e-07 mm" for 5,123 mm3): a
#: side of it thinner than one cell is now the side of the cells counted as the region's metal.
METAL_TRUE = True


def _metal_scale(solid, grown: list[tuple], counted_mm3: float, mm: float) -> float:
    """MIXED-17: the factor the counted cells are scaled by (1.0 when off or unmeasurable)."""
    if not METAL_TRUE or counted_mm3 <= 0:
        return 1.0
    body = _volume(solid) * mm ** 3
    if body <= 0:
        return 1.0
    blo, bhi = _box(solid)
    whole = any(bool(np.all(lo <= blo) and np.all(hi >= bhi)) for lo, hi in grown)
    return body / counted_mm3 if whole else min(1.0, body / counted_mm3)


#: SHELL-62, A THICK REGION HOLDS METAL: the faces a body's reading calls thick or solid make a thick region only when
#: metal lies behind them that no shell wall carries. Measured (SHELL-60) on the board, four perforated plates (r0001,
#: r0002, r0043, r0051: 3 to 9 regions each, 42 to 721 mm2) held 0 mm3 past half a wall of every mid-face - the
#: side faces round their cut-outs, read thick - so a shell told "N thick regions are not in this shell mesh" and the
#: shell + solid route stopped with "no thick region is left once the shell walls are taken out": the split was right
#: and the reading wrong. A region whose measured metal is under BARE_DEPTH of the thickest shell wall it touches, times
#: its surface, holds no thick metal: it is counted in the body's row as `bare` and is not listed among the regions
#: left out; a body left with no region reads "shell". A region whose metal was not measured (SHELL-60's work ran
#: out) stays a thick region. Reporting only, as SHELL-56: the faces' roles, the mid-surface, its joins and the
#: record's checks are made exactly as before.
BARE_FLOOR = True
BARE_DEPTH = 0.1


def _drop_bare(bodies: list[dict], pairs: list, body_of: list[int], body_names: list[str], names: list[str],
               neighbours: list[set[int]]) -> None:
    """SHELL-62 on the body rows (in place), after SHELL-60's measure."""
    index = {n: k for k, n in enumerate(names)}
    shell_wall = _shell_walls(pairs)
    for row in bodies:
        if row.get("verdict") != "mixed" or not row.get("solid_regions"):
            continue
        b = body_names.index(row["body"])
        body_walls = [w for k, w in shell_wall.items() if body_of[k] == b]
        if not body_walls:
            continue
        real: list[dict] = []
        bare: list[dict] = []
        for g in row["solid_regions"]:
            metal = g.get("volume_mm3")
            wall = _touching_wall(g, index, neighbours, shell_wall, max(body_walls))
            (real if metal is None or float(metal) >= BARE_DEPTH * float(g["area_mm2"]) * wall else bare).append(g)
        if not bare:
            continue
        row["bare"] = {"regions": len(bare), "area_mm2": _r(sum(float(g["area_mm2"]) for g in bare))}
        if real:
            row["solid_regions"] = real
            continue
        del row["solid_regions"]
        row["verdict"] = "shell"
        row["why"] = (f"every wall is a plate or a thin wall ({len(bare)} face region"
                      f"{'' if len(bare) == 1 else 's'} read as thick hold no metal past the walls)")


def _measure_left_out(bodies: list[dict], solids: list, faces: list, names: list[str], body_names: list[str],
                      surface_faces: list, surface_owner: list[int], mids: list, mm: float) -> None:
    """SHELL-60 on the body rows (in place): each kept thick region's "size_mm" and "volume_mm3", and each body with
    no shell its "size_mm" - only on a part some body of which is a shell (else no shell mesh is made)."""
    if not any(r.get("verdict") in ("shell", "mixed") for r in bodies):
        return
    work = [THICK_WORK]
    index = {n: k for k, n in enumerate(names)}
    for b, row in enumerate(bodies):
        try:
            if row.get("verdict") == "solid":
                lo, hi = _box(solids[b])
                row["size_mm"] = [_r(x * mm) for x in sorted((hi - lo).tolist(), reverse=True)]
                continue
            regs = row.get("solid_regions") or []
            if not regs:
                continue
            b_ = body_names.index(row["body"])
            walls = [(f, mids[k].t) for f, k in zip(surface_faces, surface_owner, strict=True) if mids[k].body == b_]
            got = _thick_measure(solids[b_], [[faces[index[n]] for n in g["faces"] if n in index] for g in regs],
                                 walls, mm=mm, work=work)
            for g, m in zip(regs, got, strict=True):
                g.update(m)
        except Exception as exc:  # noqa: BLE001 - reporting only: the words then say the region's surface alone
            logger.info("shell: the thick regions of %s were not measured (%s)", row.get("body"), type(exc).__name__)


#: SHELL-6, NEVER FAIL: a region the mid-faces do not close - the part's faces within FALLBACK_WALLS times the
#: thicker wall there of an open edge - is named and placed, and said to be open (SHSTAGE-9: no solid is made for it
#: beside a shell; the record once said it was meshed solid and tied, which no route does). A body the
#: extraction cannot read at all is meshed solid whole. The record never stops a run.
FALLBACK_WALLS = 3.0
#: a join's sewn faces must hold the body's mid-faces' own area to within this share (SHELL-3)
JOIN_KEEP_SHARE = 0.01
#: SHELL-12: ... and leave no edge or vertex with a tolerance over JOIN_TOL_WALLS of the body's thinnest wall. The
#: general fuse can hand back vertices it widened to tens of millimetres to close a gap (a funnel's cone: 39 mm on
#: 5 mm walls); their edges stand that far off their faces, gmsh cannot close such a face's loop, and the mesh fails.
JOIN_TOL_WALLS = 0.5
#: SHELL-17: a general join whose sewn faces x walls hold more than JOIN_METAL_MAX of the body's volume (VOLUME_BAND's
#: top, the bound the record's own volume check holds a shell body to) AND more than JOIN_METAL_ADDED of it on top
#: of what the straight join holds is not used - on a SHELL body, as the volume check: a mixed body's mid-faces run
#: on into its thick regions (a PVC tee's sockets, fresh fr017: 1.2 x, every junction met)
JOIN_METAL_MAX = VOLUME_BAND[1]
JOIN_METAL_ADDED = 0.10


def _overfilled(images: list[list], straight: list[list], mine: list, volume: float) -> bool:
    """SHELL-17: does a join's surface hold more metal than the body has (see JOIN_METAL_MAX)?"""
    if volume <= 0:
        return False
    held = sum(_area(f) * m.t for m, imgs in zip(mine, images, strict=True) for f in imgs)
    base = sum(_area(f) * m.t for m, imgs in zip(mine, straight, strict=True) for f in imgs)
    return held > JOIN_METAL_MAX * volume and held - base > JOIN_METAL_ADDED * volume


#: SHELL-31, NO JOIN WITH A FACE THAT IS NO FACE: OpenCASCADE's general fuse can hand back a face whose boundary does
#: not close or cannot be oriented (a thick valve body's discs and bores, dev t0039: 19 of its 104 sewn faces; a
#: tank's nozzle, t0010: 2 of 26). gmsh cannot mesh such a face ("could not close the boundary of 5 faces in turn"),
#: so the whole shell mesh failed and the part fell back to a solid mesh. A join that leaves any face OpenCASCADE's
#: own checker (BRepCheck) calls invalid is not used; the joins already made stand, and the record says so. On the
#: 282 lab and dev files it turned a general join down in 11 parts: the two above and a duct (t0052) became fully
#: good, a cyclone (sh0011) with SHELL-30 too, an enclosure whose join ran its mesh past 15 minutes now meshes in 7 s
#: (e0009), and the other 6 kept their verdict.
JOIN_SOUND = True


def unsound_faces(images: list[list]) -> int:
    """SHELL-31: how many of a join's sewn faces OpenCASCADE's checker calls invalid (each face once)."""
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.TopTools import TopTools_IndexedMapOfShape

    seen = TopTools_IndexedMapOfShape()
    bad = 0
    for imgs in images:
        for f in imgs:
            if seen.Contains(f):
                continue
            seen.Add(f)
            try:
                bad += not BRepCheck_Analyzer(f).IsValid()
            except Exception:  # noqa: BLE001 - a face the checker cannot read is no sound face
                bad += 1
    return bad


#: SHELL-11: one general join may take at most JOIN_DEADLINE_S seconds. OpenCASCADE's general fuse cannot be
#: stopped from inside (no time budget reaches its Perform), and on a cone meeting a ring (fr018) it ran past 40
#: minutes; no join of the training corpus comes near it. Where the system can fork, the join runs in a child
#: process and is stopped at the deadline; the straight join then stands, and the record says so.
#: SHELL-61 (TIME-1): the deadline is a GUARD, never a decision. At 300 s it decided: cen_s0094's join took 206 s
#: and 299.1 s on two loaded lab machines and was stopped on a more loaded board run, so the part had two shells; it fired on five more
#: board parts (r0031, r0228, r0527, s0084, fr018) whose joins take 191 to 474 s. At 1200 s only a join that never
#: ends (fr018's cone into a ring: past 40 minutes) meets it - but then r0031, fr018 and s0084 took 1,933 to 2,593 s,
#: past production's 1,800 s extraction deadline (meshed solid). Until the general join has a work budget (option 2),
#: the stop stays at 300 s as deployed; each trip is said and recorded (engines/determinism.note_time_limit).
JOIN_DEADLINE_S = 300.0

#: SHELL-18, THE EXTRACTION'S WORK BUDGET: an extraction plans its work against EXTRACT_BUDGET_S seconds. The stages
#: before the joins check the clock as they go and give up, with the reason in words, when the budget is spent; each
#: general join gets at most what is left of it (less JOIN_RESERVE_S kept for the checks after it), and none is
#: started with under JOIN_MIN_S left - the straight join then stands, and the record says so. Where the system can
#: fork, the whole extraction also runs in a child stopped at EXTRACT_DEADLINE_S (one OpenCASCADE call cannot be
#: stopped from inside). A part that runs out is meshed solid and told why - never a wait with no end. An
#: open-hardware part ran past 30 minutes.
#: SHELL-18c: the clock is the machine's, so the budget must sit far above any part that finishes: at 540 / 780 s,
#: on a lab VM eight at once (as slow as a worker), five training parts that shell in 290-410 s on a laptop ran out
#: and were thrown back solid whole; the old heads take up to 1244 s there (sh0105). Past the budget while joining, a
#: body keeps its straight join (no check there).
EXTRACT_BUDGET_S = 1500.0
EXTRACT_DEADLINE_S = 1800.0
#: BODY BY BODY AT THE BUDGET'S END: the bodies of a part of several that are still being joined when the work budget
#: runs out are given back unshelled (verdict solid, "out_of_time"); every body joined by then keeps its shell. A
#: 10-plate assembly whose bodies were joined one after another ran past the deadline and the whole part went solid.
OUT_OF_TIME_WHY = "its mid-surface ran out of time ({m:.0f} min)"


def out_of_time_words(late: list[str], done: int, minutes: float) -> str:
    """The plain sentence for the bodies the work budget ran out on: "Plate_3 and Plate_7 ran out of time for the
    mid-surface (25 min) and are not shelled; the other 8 are shells." """
    named = late[0] if len(late) == 1 else ", ".join(late[:-1]) + " and " + late[-1]
    rest = ("the other body is a shell" if done == 1 else f"the other {done} are shells") if done else "no body is a shell"
    return (f"{named} ran out of time for the mid-surface ({minutes:.0f} min) and "
            f"{'is' if len(late) == 1 else 'are'} not shelled; {rest}.")


def whole_part_out_of_time(limit_s: float) -> str:
    """The plain words for a part the extraction's deadline stopped whole."""
    took = f"{limit_s / 60.0:.0f} min" if limit_s >= 60.0 else f"{limit_s:.0f} s"
    return f"the mid-surface ran out of time ({took}); meshing the part as solid instead"
JOIN_RESERVE_S = 60.0
JOIN_MIN_S = 30.0
#: SHELL-61 (TIME-1): False - a general join is started whenever it is called for and stopped only at its own
#: JOIN_DEADLINE_S, never by what is left of the work budget (that made a loaded machine skip it or cut it sooner,
#: and so make another shell); True: as before
JOIN_TIMED = False
#: CANDIDATE, OFF (option 2 of SHELL-61's join choice, measured on the whole board before it is turned on): the
#: straight join's closing passes (SHELL-35) first, kept without a general join when they leave it CLEAN (_closed_clean:
#: nothing unjoined, no edge under SLIVER_EDGE_WALLS of the thinnest wall, and on a shell body the metal its faces
#: hold within VOLUME_BAND of the body's); otherwise the joins are chosen as before (the general join the fallback)
JOIN_CLOSE_FIRST = False
SLIVER_EDGE_WALLS = 0.02
#: ... and (CLEAN_ON_OWN) every face a wall owns lies within ON_OWN_WALLS of the thinnest wall of that wall's own surface
CLEAN_ON_OWN = True
ON_OWN_WALLS = 0.01
#: SHELL-63, THE GENERAL JOIN STOPS ON ITS OWN SIGNS, NEVER ON THE CLOCK: JOIN_EARLY_TOL - a fuse that already widened
#: a tolerance past what SHELL-12 allows stops before its re-sew; JOIN_STOP_AFTER - a way turned down for that is not
#: tried again with the same walls (offsets re-made or not), and once a way could not be made no other way is tried.
#: CANDIDATES, measured on the board.
JOIN_EARLY_TOL = False
JOIN_STOP_AFTER = False


def _closed_first(straight, census: dict, mine: list, solid, fuzzy: float, *, mm: float, census_of, body: str,
                  t_min: float, clock, verdict: str, volume: float):
    """JOIN_CLOSE_FIRST: the straight join's closing passes, made in a FORKED CHILD - sewing widens the tolerances of
    the shapes it is given, in place, so passes made here and then set aside changed the general join made after them
    (29 board parts got other bytes for the same join) - and read back: ((fused, images, census, notes, each mid-face's
    extensions), clean). Clean (_closed_clean), the straight join stands without a general join; otherwise the result is
    kept for the end, where it IS the straight join's closing passes if the straight join stays (no second payment: on
    the slowest board parts the passes took as long as the joins). The parent is never touched. Without fork, or when
    the child fails or runs past JOIN_DEADLINE_S (said), None: the joins go on as before."""
    import multiprocessing as mp
    import os
    import tempfile

    if "fork" not in mp.get_all_start_methods():
        return None
    from OCP.TopAbs import TopAbs_FACE, TopAbs_Orientation
    from OCP.TopoDS import TopoDS, TopoDS_Shape

    from meshpipeline.cad.two_skins import shape_from, shape_to

    with tempfile.TemporaryDirectory(prefix="shell_close_") as tmp:
        path = os.path.join(tmp, "closed.bin")
        recv, send = mp.get_context("fork").Pipe(duplex=False)

        def child() -> None:
            try:
                first_notes: list[str] = []
                f, imgs, c = _closing_passes(straight[0], straight[1], census, mine, solid, fuzzy, mm=mm,
                                             census_of=census_of, notes=first_notes, body=body, t_min=t_min,
                                             clock=clock)
                clean = _closed_clean(f, imgs, c, mine, verdict, volume, t_min)
                shape_to(f, path)
                fmap = _map(f, TopAbs_FACE)
                send.send(("clean" if clean else "unclean",
                           ([[(fmap.FindIndex(x), int(x.Orientation())) for x in im] for im in imgs],
                            c, first_notes, [list(m.extended) for m in mine])))
            except BaseException as exc:  # noqa: BLE001 - told to the parent, which goes on as before
                send.send(("error", f"{type(exc).__name__}: {exc}"))
            finally:
                send.close()
                os._exit(0)

        proc = mp.get_context("fork").Process(target=child, daemon=True)
        proc.start()
        send.close()
        try:
            if not recv.poll(JOIN_DEADLINE_S):
                _clock_decided("the straight join's closing passes were stopped; the joins go on as before",
                               body=body, limit_s=JOIN_DEADLINE_S)
                return None
            status, got = recv.recv()
        except EOFError:
            return None
        finally:
            if proc.is_alive():
                proc.kill()
            proc.join()
            recv.close()
        if status not in ("clean", "unclean"):
            return None
        fused = TopoDS_Shape()
        if not shape_from(fused, path):
            return None
    images, c, first_notes, ext = got
    fmap = _map(fused, TopAbs_FACE)
    return (fused, [[TopoDS.Face_s(fmap.FindKey(k)).Oriented(TopAbs_Orientation(o)) for k, o in im if k > 0]
                     for im in images], c, first_notes, ext), status == "clean"


def _closed_clean(fused, images: list[list], census: dict, mine: list, verdict: str, volume: float,
                  t_min: float) -> bool:
    """JOIN_CLOSE_FIRST: is a closed straight join clean enough to keep without trying the general join?"""
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopoDS import TopoDS

    if _unjoined(census):
        return False
    edges = _map(fused, TopAbs_EDGE)
    for i in range(1, edges.Extent() + 1):
        e = TopoDS.Edge_s(edges.FindKey(i))
        if not BRep_Tool.Degenerated_s(e) and _length(e) < SLIVER_EDGE_WALLS * t_min:
            return False
    if verdict == "shell" and volume > 0:
        held = sum(_area(f) * m.t for m, imgs in zip(mine, images, strict=True) for f in imgs)
        if not VOLUME_BAND[0] <= held / volume <= VOLUME_BAND[1]:
            return False
    # every face a wall owns lies on that wall's own surface: a closing strip in another wall's plane (SHELL-13's
    # bridge from a channel's web up a flange) carries the wrong wall, and a grid cannot cut straight across the joint
    # there (the structured mesher's channel lost three grids); the general join gives each wall its own strip
    return not CLEAN_ON_OWN or all(_on_own_surface(f, m, t_min) for m, imgs in zip(mine, images, strict=True)
                                   for f in imgs)


def _on_own_surface(face, m, t_min: float) -> bool:
    """JOIN_CLOSE_FIRST: does a face mid-face m owns lie on m's own surface (its middle within ON_OWN_WALLS of the
    thinnest wall)? A surface the point cannot be projected onto reads as off it."""
    from OCP.BRep import BRep_Tool
    from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
    from OCP.gp import gp_Pnt

    p = _inner_point(face)
    if p is None:
        return True
    try:
        proj = GeomAPI_ProjectPointOnSurf(gp_Pnt(*map(float, p)), BRep_Tool.Surface_s(m.original))
        return proj.NbPoints() > 0 and float(proj.LowerDistance()) <= ON_OWN_WALLS * t_min
    except Exception:  # noqa: BLE001 - a surface that cannot be read: off it, so the join choice goes on as before
        return False


#: what the clocks decided while one body was joined (FORK MAP: a body joined in a child has them said in the parent)
_CLOCK_SEEN: list = [None]
#: the memory each body's join is planned to need in its own child, MB (the fuse of a 2,000-face plate's general join)
JOIN_WORKER_MB = 900.0


def _clock_decided(decision: str, **facts) -> None:
    """SHELL-61: a clock changed what the extraction made - recorded in the run (engines/determinism, the stamp's
    `time_limited`), as well as said in the record's notes. Never raises."""
    _CLOCK_HITS[0] += 1
    if _CLOCK_SEEN[0] is not None:
        _CLOCK_SEEN[0].append((decision, facts))
    try:
        from meshpipeline.engines.determinism import note_time_limit

        note_time_limit("shell_extraction", decision, **facts)
    except Exception as exc:  # noqa: BLE001 - the note in the record still says it
        logger.debug("shell: the time limit was not recorded (%s)", type(exc).__name__)


class OutOfBudget(RuntimeError):
    """SHELL-18: the extraction spent its work budget before it could finish (the message says where)."""


def _budget_words(where: str, seconds: float) -> str:
    return (f"the mid-surface extraction used its {seconds:.0f} s work budget while {where}, so it was stopped; "
            "the part has more walls than can be shelled in that time")


class _Clock:
    """SHELL-18: the extraction's budget, read by its stages (budget <= 0: unbounded)."""

    def __init__(self, budget_s: float | None) -> None:
        self.started = time.monotonic()
        self.budget = EXTRACT_BUDGET_S if budget_s is None else float(budget_s)

    def left(self) -> float:
        return float("inf") if self.budget <= 0 else self.budget - (time.monotonic() - self.started)

    def check(self, where: str) -> None:
        if self.left() < 0:
            raise OutOfBudget(_budget_words(where, self.budget))


def _join_tolerance(exc: BaseException) -> float | None:
    """SHELL-63: the tolerance a general join stopped on (JoinTolerance, here or across its child's pipe), else None."""
    text = str(exc)
    if isinstance(exc, JoinTolerance):
        text = "JoinTolerance: " + text
    if not text.startswith("JoinTolerance: "):
        return None
    try:
        return float(text.split(": ", 1)[1])
    except ValueError:
        return None


def _join_failure(exc: BaseException) -> str:
    """SHELL-61: why a general join was not made, in a few words for the record's note."""
    if isinstance(exc, EOFError):
        return "its process stopped without a result"
    text = str(exc).split("\n")[0][:160]
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def _join_general_bounded(mine: list[_Mid], body_faces: list, solid: _Solid, *, t_max: float, fuzzy: float,
                          remake: bool, patch_alone: bool, deadline_s: float | None = None,
                          tol_cap: float | None = None):
    """_join_general, run in a forked child stopped after `deadline_s` seconds (TimeoutError). The child hands back
    the fused shape (a binary BRep file: every number exact; BRep text where binary would not read back), each mid-face's faces as indices into it with their orientation, and the
    extensions each mid-face kept. Without fork (not Linux), the join runs here, unbounded."""
    import multiprocessing as mp
    import os
    import tempfile

    limit = JOIN_DEADLINE_S if deadline_s is None else deadline_s
    if "fork" not in mp.get_all_start_methods() or limit <= 0:
        return _join_general(mine, body_faces, solid, t_max=t_max, fuzzy=fuzzy, remake=remake,
                             patch_alone=patch_alone, tol_cap=tol_cap)
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopoDS import TopoDS, TopoDS_Shape

    from meshpipeline.cad.two_skins import shape_from, shape_to

    with tempfile.TemporaryDirectory(prefix="shell_join_") as tmp:
        path = os.path.join(tmp, "fused.bin")
        recv, send = mp.get_context("fork").Pipe(duplex=False)

        def child() -> None:
            try:
                fused, images = _join_general(mine, body_faces, solid, t_max=t_max, fuzzy=fuzzy, remake=remake,
                                              patch_alone=patch_alone, tol_cap=tol_cap)
                shape_to(fused, path)
                fmap = _map(fused, TopAbs_FACE)
                send.send(("ok", [[(fmap.FindIndex(f), int(f.Orientation())) for f in imgs] for imgs in images],
                           [list(m.extended) for m in mine]))
            except BaseException as exc:  # noqa: BLE001 - told to the parent, which keeps the straight join
                send.send(("error", f"{type(exc).__name__}: {exc}", None))
            finally:
                send.close()
                os._exit(0)

        proc = mp.get_context("fork").Process(target=child, daemon=True)
        proc.start()
        send.close()
        try:
            if not recv.poll(limit):
                raise TimeoutError(f"the general join ran past {limit:.0f} s and was stopped")
            status, images, extended = recv.recv()
        finally:
            if proc.is_alive():
                proc.kill()
            proc.join()
            recv.close()
        if status != "ok":
            raise ValueError(images)
        fused = TopoDS_Shape()
        if not shape_from(fused, path):
            raise ValueError("the general join's result could not be read back")
    fmap = _map(fused, TopAbs_FACE)
    for m, ext in zip(mine, extended, strict=True):
        m.extended = ext
    from OCP.TopAbs import TopAbs_Orientation

    return fused, [[TopoDS.Face_s(fmap.FindKey(k)).Oriented(TopAbs_Orientation(o)) for k, o in imgs if k > 0]
                   for imgs in images]


#: SHELL-7, PLATES OF TWO THICKNESSES MEETING IN LINE (a butt step, flush on one side): their mid-planes are
#: parallel and apart by half the difference, so nothing meets. The thinner plate's mid-face is moved onto the
#: thicker one's mid-plane - when the two are parallel within STEP_PARALLEL_DEG, apart by no more than half the
#: thicker wall, and touch edge to edge (the faces come within the offset plus STEP_TOUCH of the thicker wall:
#: a plate crossing right at the step parts them by its own wall) - and the offset is kept for the solver (Nastran ZOFFS, Abaqus / CalculiX OFFSET): the same stiffness and mass,
#: one flat shell. The checks still read where the mid-face really lies.
STEP_PARALLEL_DEG = 1.0
STEP_TOUCH = 0.5



#: SHELL-10, A FITTED MID-FACE BRIDGED TO THE MID-FACE IT CONTINUES: a bend whose outside is not concentric with its
#: inside (a CAD model that rounds both corners of a sheet alike) is a tapered wall, and its fitted mid-face ends
#: where its two faces stop facing each other - short of its flanges' mid-faces, which run on almost tangent to
#: it, so neither extension nor the general fuse meets them. A free edge of a fitted mid-face that runs alongside
#: a free edge of another mid-face of the body - every one of BRIDGE_SAMPLES + 1 points of each edge within
#: BRIDGE_WALLS of the thicker wall of the other edge, the two edges apart by more than the sewing tolerance, and
#: the strip between them inside the material - is joined to it by the ruled strip between the two edges, a part
#: of the fitted mid-face.
BRIDGE_WALLS = 1.0
BRIDGE_SAMPLES = 4


def _geometry_box(shape) -> tuple[np.ndarray, np.ndarray]:
    """SHELL-53: a box that holds the shape, read on its exact geometry (never on a mesh of it)."""
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    b = Bnd_Box()
    BRepBndLib.Add_s(shape, b, False)
    x0, y0, z0, x1, y1, z1 = b.Get()
    return np.array([x0, y0, z0]), np.array([x1, y1, z1])


def _box_gap(a: tuple[np.ndarray, np.ndarray], b: tuple[np.ndarray, np.ndarray]) -> float:
    """SHELL-53: how far apart two boxes are (0 when they touch or overlap): no point of one shape lies nearer than
    this to the other."""
    d = np.maximum(0.0, np.maximum(a[0] - b[1], b[0] - a[1]))
    return float(np.linalg.norm(d))


def _free_edges(face, others: list, tol: float, boxes: list | None = None) -> list:
    """The edges of a face that no other face (in `others`) lies along (its middle point further than tol).
    `boxes`: the others' geometry boxes (SHELL-53), when known - a face whose box the point is not within tol of is
    not read."""
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopoDS import TopoDS

    emap = _map(face, TopAbs_EDGE)
    out = []
    for i in range(1, emap.Extent() + 1):
        e = TopoDS.Edge_s(emap.FindKey(i))
        if _length(e) <= tol:
            continue
        p = _edge_points(e, 2)[1]
        mid = _vertex(p)
        near = others if boxes is None else [o for o, bx in zip(others, boxes, strict=True) if _near_box(p, bx, tol)]
        if not any(_dist(mid, o) <= tol for o in near):
            out.append(e)
    return out


#: SHELL-53, THE JOINS' DISTANCE READINGS SKIP WHAT A BOX ALREADY SETTLES: the bridges between fitted mid-faces
#: (SHELL-10) read every free edge of every mid-face against every other mid-face, and each candidate pair of edges at
#: ten points, with an exact distance each (BRepExtrema): on a 1,451-face antenna cover, hundreds of mid-faces, it ran
#: for over 20 minutes. A face or an edge whose box lies farther than the reach (or the tolerance) is not read: no
#: point of it can be nearer than its box, so the answer is the same, and a pair stops being read at its first point
#: past the reach.
BOX_PRUNE = True


def bridges(mine: list[_Mid], solid: _Solid, fuzzy: float) -> list[tuple[int, int, object]]:
    """SHELL-10: the ruled strips joining fitted mid-faces to the mid-faces they continue: [(fitted mid index,
    other mid index, strip face)]."""
    from OCP.BRepFill import BRepFill
    from OCP.TopoDS import TopoDS

    out: list[tuple[int, int, object]] = []
    if not any(m.fitted for m in mine):
        return out
    faces = [m.face for m in mine]
    tol = 10.0 * fuzzy
    boxes = [_geometry_box(f) for f in faces] if BOX_PRUNE else None
    free = [_free_edges(f, faces[:i] + faces[i + 1:], tol, None if boxes is None else boxes[:i] + boxes[i + 1:])
            for i, f in enumerate(faces)]
    edge_boxes = [[_geometry_box(e) for e in fr] for fr in free] if BOX_PRUNE else None
    points = [[_edge_points(e, BRIDGE_SAMPLES) for e in fr] for fr in free]

    def gaps_within(pa, eb, pb, ea, reach: float) -> list[float] | None:
        """The exact gaps of each edge's points to the other edge, or None at the first one past the reach."""
        got = []
        for x, other in [(x, eb) for x in pa] + [(x, ea) for x in pb]:
            g = _dist(_vertex(x), other)
            if g > reach:
                return None
            got.append(g)
        return got

    used: set[tuple[int, int, int, int]] = set()
    for i, m in enumerate(mine):
        if not m.fitted:
            continue
        for a, ea in enumerate(free[i]):
            pa = points[i][a]
            for j, o in enumerate(mine):
                if j == i:
                    continue
                reach = BRIDGE_WALLS * max(m.t_max, o.t_max)
                if boxes is not None and _box_gap(boxes[i], boxes[j]) > reach:
                    continue
                for b, eb in enumerate(free[j]):
                    key = (min(i, j), a if i < j else b, max(i, j), b if i < j else a)
                    if key in used:
                        continue
                    if edge_boxes is not None and _box_gap(edge_boxes[i][a], edge_boxes[j][b]) > reach:
                        continue
                    pb = points[j][b]
                    gaps = gaps_within(pa, eb, pb, ea, reach)
                    if gaps is None or max(gaps) <= tol:
                        continue
                    # the strip between them, its middle in the material
                    flip = (np.linalg.norm(pa[0] - pb[0]) + np.linalg.norm(pa[-1] - pb[-1])
                            > np.linalg.norm(pa[0] - pb[-1]) + np.linalg.norm(pa[-1] - pb[0]))
                    mids = [0.5 * (x + y) for x, y in zip(pa, pb[::-1] if flip else pb, strict=True)]
                    if not all(solid.inside(x) for x in mids[1:-1]):
                        continue
                    try:
                        strip = BRepFill.Face_s(ea, TopoDS.Edge_s(eb.Reversed()) if flip else eb)
                    except Exception as exc:  # noqa: BLE001 - no strip, the edge stays open
                        logger.debug("shell: no strip between Mid_%d and Mid_%d (%s)", m.k + 1, o.k + 1, exc)
                        continue
                    if strip.IsNull() or _area(strip) <= tol * _length(ea):
                        continue
                    used.add(key)
                    out.append((i, j, strip))
    return out


#: SHELL-13, AN OPEN EDGE BRIDGED TO THE JUNCTION IT STOPS SHORT OF: after the join, an edge still open (material
#: past it) that runs alongside an edge of another mid-face of the body - a junction line where two mid-faces meet,
#: or another free edge - is joined to it by the ruled strip between the two, when every one of BRIDGE_SAMPLES + 1
#: points of each edge lies within SHELL-3's reach of the other (half the other wall plus EXTEND_WALLS of the
#: thicker), the two are further apart than the sewing tolerance, and the strip's middle is in the material. The
#: nearest such edge is taken. An extruded profile's curved (fitted) wall grown to the corner of its two flat walls
#: stopped 0.7 mm short of it (fresh fr013). The strip belongs to the open edge's mid-face; the joined surface is
#: kept only when it leaves fewer open edges.
CLOSE_STRIPS = True


def close_strips(fused, images: list[list], mine: list[_Mid], solid: _Solid, fuzzy: float, open_at: list):
    """SHELL-13 on one body's joined surface: (fused, images, strips made) with the open edges at `open_at` (points
    on them, own units) bridged where they can be; None when none can."""
    from OCP.BRepFill import BRepFill
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape

    tol = 10.0 * fuzzy
    fmap = _map(fused, TopAbs_FACE)
    owner: dict[int, int] = {}
    for i, imgs in enumerate(images):
        for f in imgs:
            k = fmap.FindIndex(f)
            if k > 0:
                owner.setdefault(k, i)
    e2f = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(fused, TopAbs_EDGE, TopAbs_FACE, e2f)
    edges = []  # (edge, owner mids, free)
    for n in range(1, e2f.Extent() + 1):
        e = TopoDS.Edge_s(e2f.FindKey(n))
        if _length(e) <= tol:
            continue
        ks = {fmap.FindIndex(f) for f in _listed(e2f.FindFromIndex(n))} - {0}
        own = {owner[k] for k in ks if k in owner}
        if own:
            edges.append((e, own, len(ks) == 1))
    points = [_vertex(np.asarray(q, float)) for q in open_at]
    strips: list[tuple[int, object]] = []
    for e, own, free in edges:
        if not free or not any(_dist(q, e) <= tol for q in points):
            continue
        (i,) = own
        pa = _edge_points(e, BRIDGE_SAMPLES)
        best = None
        for eb, own_b, _free_b in edges:
            if eb.IsSame(e) or i in own_b:
                continue
            j = min(own_b)
            reach = 0.5 * mine[j].t_max + EXTEND_WALLS * max(mine[i].t_max, mine[j].t_max)
            if not _near_box(pa[len(pa) // 2], _box(eb), reach):
                continue
            pb = _edge_points(eb, BRIDGE_SAMPLES)
            gaps = [_dist(_vertex(x), eb) for x in pa] + [_dist(_vertex(x), e) for x in pb]
            if max(gaps) > reach or max(gaps) <= tol or (best is not None and max(gaps) >= best[0]):
                continue
            flip = (np.linalg.norm(pa[0] - pb[0]) + np.linalg.norm(pa[-1] - pb[-1])
                    > np.linalg.norm(pa[0] - pb[-1]) + np.linalg.norm(pa[-1] - pb[0]))
            mids = [0.5 * (x + y) for x, y in zip(pa, pb[::-1] if flip else pb, strict=True)]
            if not all(solid.inside(x) for x in mids[1:-1]):
                continue
            try:
                strip = BRepFill.Face_s(e, TopoDS.Edge_s(eb.Reversed()) if flip else eb)
            except Exception as exc:  # noqa: BLE001 - no strip, the edge stays open
                logger.debug("shell: no strip from Mid_%d to Mid_%d (%s)", mine[i].k + 1, mine[j].k + 1, exc)
                continue
            if strip.IsNull() or _area(strip) <= tol * _length(e):
                continue
            best = (max(gaps), strip)
        if best is not None:
            strips.append((i, best[1]))
    if not strips:
        return None
    faces = [TopoDS.Face_s(fmap.FindKey(k)) for k in range(1, fmap.Extent() + 1)]
    out, imgs = _sew_safe(faces + [f for _i, f in strips], fuzzy)
    new_images: list[list] = [[] for _ in mine]
    for k in range(1, len(faces) + 1):
        if k in owner:
            new_images[owner[k]] += list(imgs[k - 1])
    for n, (i, _f) in enumerate(strips):
        new_images[i] += list(imgs[len(faces) + n])
    return out, new_images, strips


#: SHELL-22, AN OPEN EDGE CARRIED ON TO THE WALL IT STOPS SHORT OF: after the joins and SHELL-13, each edge still open
#: is carried on, point by point (GAP_SAMPLES and more on a long edge, one a wall), in its own face's surface to the
#: SURFACE of the nearest other mid-face it meets within SHELL-3's reach - the way in the metal, the meeting point
#: within half of each wall of that mid-face itself - and the strip between the edge and the meeting curve is sewn
#: in: a junction closed for one edge, whatever stopped the joins for the whole face or the whole body (a face the
#: straight extension could not redraw, a general join that crashed, ran out of time or was not used). An edge
#: that meets no surface that way but lies within the reach of another mid-face, the way to it in the metal (walls
#: in line whose mid-surfaces are a step apart: a thickness change round a tube, a curved wall into a flat one)
#: is joined to its nearest points on that mid-face. The joined surface is kept only when it leaves fewer open
#: edges and no tolerance past SHELL-12.
CLOSE_GAPS = True
GAP_SAMPLES = 8
GAP_SAMPLES_MAX = 128


def _outward_points(edge, face, t: float, k: int) -> list | None:
    """k + 1 (point, outward unit direction in the face's surface) along an edge of a face; None when a side
    cannot be told. The face's normal and its side are read a hair inside the edge's ends (a vertex tells no
    side)."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.gp import gp_Pnt, gp_Vec

    c = BRepAdaptor_Curve(edge)
    a, b = c.FirstParameter(), c.LastParameter()
    out = []
    sign = None
    for i in range(k + 1):
        q, v = gp_Pnt(), gp_Vec()
        c.D1(a + (b - a) * i / k, q, v)
        p = np.array([q.X(), q.Y(), q.Z()])
        tan = np.array([v.X(), v.Y(), v.Z()])
        q2 = c.Value(a + (b - a) * min(max(i / k, 0.02), 0.98))
        p2 = np.array([q2.X(), q2.Y(), q2.Z()])
        n = _face_normal_at(face, p2)
        if n is None or np.linalg.norm(tan) <= 0:
            return None
        d = np.cross(tan / np.linalg.norm(tan), n)
        if np.linalg.norm(d) <= 0:
            return None
        d /= float(np.linalg.norm(d))
        if sign is None and 0 < i < k:
            step = 0.01 * t
            plus, minus = _in_face(face, p + d * step, 1e-3 * step), _in_face(face, p - d * step, 1e-3 * step)
            if plus != minus:
                sign = -1.0 if plus else 1.0
        out.append((p, d))
    if sign is None:
        return None
    return [(p, d * sign) for p, d in out]


def _ray_on_surface(p, d, face, reach: float) -> float | None:
    """How far along the ray from p (unit direction d) the SURFACE of `face` is first met, within `reach`."""
    from OCP.BRep import BRep_Tool
    from OCP.Geom import Geom_Line
    from OCP.GeomAPI import GeomAPI_IntCS
    from OCP.gp import gp_Dir, gp_Pnt

    ic = GeomAPI_IntCS(Geom_Line(gp_Pnt(*map(float, p)), gp_Dir(*map(float, d))), BRep_Tool.Surface_s(face))
    if not ic.IsDone():
        return None
    best = None
    for i in range(1, ic.NbPoints() + 1):
        w = float(ic.Parameters(i)[2])
        if 1e-9 * reach < w <= reach and (best is None or w < best):
            best = w
    return best


def _nearest_on(p, face) -> np.ndarray | None:
    """The point of `face` nearest to p."""
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape

    ex = BRepExtrema_DistShapeShape(_vertex(p), face)
    if not ex.IsDone() or ex.NbSolution() < 1:
        return None
    q = ex.PointOnShape2(1)
    return np.array([q.X(), q.Y(), q.Z()])


def _curve_edge(points: list):
    """An edge through the points: the straight line when they lie on one, else the cubic B-spline through them
    (closed when the last point is the first)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
    from OCP.GeomAPI import GeomAPI_Interpolate
    from OCP.gp import gp_Pnt
    from OCP.TColgp import TColgp_HArray1OfPnt

    a, b = points[0], points[-1]
    span = float(np.linalg.norm(b - a))
    size = max(float(np.linalg.norm(q - a)) for q in points)
    if size <= 0:
        return None
    if span > 0 and all(float(np.linalg.norm(np.cross(q - a, b - a))) / span <= 1e-9 * size for q in points):
        mk = BRepBuilderAPI_MakeEdge(gp_Pnt(*map(float, a)), gp_Pnt(*map(float, b)))
        return mk.Edge() if mk.IsDone() else None
    closed = span <= 1e-9 * size
    pts = points[:-1] if closed else points
    arr = TColgp_HArray1OfPnt(1, len(pts))
    for i, q in enumerate(pts, start=1):
        arr.SetValue(i, gp_Pnt(*map(float, q)))
    it = GeomAPI_Interpolate(arr, closed, 1e-9 * size)
    it.Perform()
    if not it.IsDone():
        return None
    mk = BRepBuilderAPI_MakeEdge(it.Curve())
    return mk.Edge() if mk.IsDone() else None


def close_gaps(fused, images: list[list], mine: list[_Mid], solid: _Solid, fuzzy: float, open_at: list, *,
               square_only: bool = False):
    """SHELL-22 on one body's joined surface: (fused, images, [(mid index, other mid index, strip)]) with the open
    edges at `open_at` (points on them, own units) carried on to the mid-face they stop short of; None when none
    can be."""
    from OCP.BRepFill import BRepFill
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape

    tol = 10.0 * fuzzy
    fmap = _map(fused, TopAbs_FACE)
    owner: dict[int, int] = {}
    for i, imgs in enumerate(images):
        for f in imgs:
            k = fmap.FindIndex(f)
            if k > 0:
                owner.setdefault(k, i)
    faces = {k: TopoDS.Face_s(fmap.FindKey(k)) for k in sorted(owner)}
    boxes = {k: _box(f) for k, f in faces.items()}
    e2f = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(fused, TopAbs_EDGE, TopAbs_FACE, e2f)
    points = [_vertex(np.asarray(q, float)) for q in open_at]
    strips: list[tuple[int, int, object]] = []
    for n in range(1, e2f.Extent() + 1):
        e = TopoDS.Edge_s(e2f.FindKey(n))
        ks = sorted({fmap.FindIndex(f) for f in _listed(e2f.FindFromIndex(n))} - {0})
        if len(ks) != 1 or ks[0] not in owner or _length(e) <= tol or not any(_dist(q, e) <= tol for q in points):
            continue
        k0 = ks[0]
        i = owner[k0]
        t = mine[i].t_max
        # an edge an earlier strip already lies along needs no second one (the two sides of one step)
        mid_pt = _vertex(_edge_mid(e))
        if any(_dist(mid_pt, st) <= tol for _i, _j, st in strips):
            continue
        count = int(min(GAP_SAMPLES_MAX, max(GAP_SAMPLES, math.ceil(_length(e) / t))))
        try:
            pd = _outward_points(e, faces[k0], t, count)
        except Exception as exc:  # noqa: BLE001 - the edge stays open
            logger.debug("shell: an open edge of Mid_%d could not be read (%s)", mine[i].k + 1, exc)
            pd = None
        if pd is None:
            continue
        best = None                                   # ((rank, farthest way, other mid, face), far points)
        for k, g in faces.items():
            j = owner[k]
            if k == k0:
                continue
            w = mine[j].t_max
            reach = (0.5 * w + EXTEND_WALLS * max(t, w)) * (1.0 + REACH_SLACK)
            near = 0.5 * (w + t) * IN_WALL_SLACK + solid.tol
            if not any(_near_box(p, boxes[k], reach + near) for p, _d in pd):
                continue
            # carried on in its own surface to the other's surface (another piece of its own mid-face lies in that
            # surface: only the nearest points, below) ...
            far, ways = [], []
            for p, d in pd:
                s_hit = _ray_on_surface(p, d, g, reach) if j != i else None
                if s_hit is None:
                    break
                x = p + d * s_hit
                if _dist(_vertex(x), g) > near or not all(solid.inside(p + d * (s_hit * c)) for c in (0.25, 0.5, 0.75)):
                    break
                far.append(x)
                ways.append(s_hit)
            rank = 0
            if len(far) != len(pd) and square_only:
                continue                              # SHELL-35: the square carry only, on this pass
            if len(far) != len(pd):
                # ... or, walls in line a step apart, to its nearest points on the other mid-face
                far, ways = [], []
                for p, _d in pd:
                    x = _nearest_on(p, g)
                    if x is None:
                        break
                    gap = float(np.linalg.norm(x - p))
                    if gap > reach or not solid.inside(0.5 * (p + x)):
                        break
                    far.append(x)
                    ways.append(gap)
                rank = 1
            if len(far) != len(pd) or max(ways) <= fuzzy:
                continue
            key = (rank, max(ways), j, k)
            if best is None or key < best[0]:
                best = (key, far)
        if best is None:
            continue
        (rank, _way, j, _k), far = best
        try:
            moves = [x - p for (p, _d), x in zip(pd, far, strict=True)]
            if all(float(np.linalg.norm(mv - moves[0])) <= 1e-9 * t for mv in moves):
                # the same way everywhere: the edge itself, moved (the strip is its own surface carried on exactly)
                from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
                from OCP.gp import gp_Trsf, gp_Vec

                tr = gp_Trsf()
                tr.SetTranslation(gp_Vec(*map(float, moves[0])))
                far_edge = TopoDS.Edge_s(BRepBuilderAPI_Transform(e, tr, True).Shape())
            else:
                far_edge = _curve_edge(far)
            if far_edge is None:
                continue
            # the two sides run the same way (read off their ends: a closed edge's first point is its last)
            pa, pb = _edge_points(e, 4), _edge_points(far_edge, 4)
            if (np.linalg.norm(pa[1] - pb[1]) + np.linalg.norm(pa[3] - pb[3])
                    > np.linalg.norm(pa[1] - pb[3]) + np.linalg.norm(pa[3] - pb[1])):
                far_edge = TopoDS.Edge_s(far_edge.Reversed())
            strip = BRepFill.Face_s(e, far_edge)
        except Exception as exc:  # noqa: BLE001 - no strip, the edge stays open
            logger.debug("shell: no strip from Mid_%d to Mid_%d (%s)", mine[i].k + 1, mine[j].k + 1, exc)
            continue
        if strip.IsNull() or _area(strip) <= fuzzy * _length(e):
            continue
        strips.append((i, j, strip))
    if not strips:
        return None
    order = [faces[k] for k in sorted(faces)]
    out, imgs = _sew_safe(order + [f for _i, _j, f in strips], fuzzy)
    new_images: list[list] = [[] for _ in mine]
    for pos, k in enumerate(sorted(faces)):
        new_images[owner[k]] += list(imgs[pos])
    for n, (i, _j, _f) in enumerate(strips):
        new_images[i] += list(imgs[len(order) + n])
    return out, new_images, strips


#: SHELL-35, SQUARE CORNERS BEFORE STRIPS LAID ACROSS: the passes that close an open edge after the joins ran SHELL-13
#: (a ruled strip to the nearest edge of another mid-face, at whatever angle) first, then SHELL-30 and SHELL-22. A
#: junction SHELL-13 closed was closed by a strip laid across the corner, off both walls' surfaces (31 files, 16.3 m
#: of such kinks on the lab sets), where SHELL-30 or SHELL-22's own carry would have drawn the corner. A second order:
#: SHELL-30 first, then SHELL-22 only where the edge carried on in its own surface meets the other wall's surface, and
#: only then SHELL-13 and SHELL-22's nearest points for what is left - run when the old order leaves a junction open,
#: the one leaving fewer kept (on a tie the old one). Square first as the rule, winning ties itself, took four
#: parts the old order closes (t0039, t0052, r0008, r0053) out of Nastran's limits (1 to 9 elements in the new
#: corners' strips), and the old order alone closes two enclosures (e0004, e0032) the square one cannot.
SQUARE_FIRST = True


def _closing_passes(fused, images, census, mine, solid, fuzzy, *, mm, census_of, notes, body, t_min, clock):
    """SHELL-13, SHELL-30 and SHELL-22 on one body's joined surface, in SHELL-35's order: (fused, images, census)."""
    def pts():
        return [np.asarray(q, float) / mm for q in _open_points(census)]

    def offered(timed: bool) -> bool:
        # SHELL-61: a closing pass is made whenever an edge is open, never skipped for the time left (it was skipped
        # SILENTLY with under JOIN_MIN_S left, so a slower machine left more edges open); CLOSING_TIMED: as before
        return (census["open_edges"] > 0 and census["open_edges"] <= len(_open_points(census))
                and (not (timed and CLOSING_TIMED) or clock.left() - JOIN_RESERVE_S >= JOIN_MIN_S))

    def pass13():
        nonlocal fused, images, census
        if not (CLOSE_STRIPS and offered(False)):
            return
        try:
            closed = close_strips(fused, images, mine, solid, fuzzy, pts())
        except Exception as exc:  # noqa: BLE001 - the join stands
            logger.debug("shell: open edges of %s could not be bridged (%s)", body, exc)
            closed = None
        if closed is not None:
            census_c = census_of(closed[0], closed[1])
            if census_c["open_edges"] < census["open_edges"] and _max_tol(closed[0]) <= JOIN_TOL_WALLS * t_min:
                fused, images, census = closed[0], closed[1], census_c
                for i, strip in closed[2]:
                    mine[i].extended.append({"to": None, "area": _area(strip)})
                notes.append(f"{body}: {len(closed[2])} open edge(s) bridged to the junction beside them (SHELL-13).")

    def pass30():
        # SHELL-30: the pieces of an open edge that meet another wall's surface, and that wall where it stops short of
        # the same line (one more sewing of the body, so only with time left in the work budget)
        nonlocal fused, images, census
        if not (CARRY_PIECES and offered(True)):
            return
        try:
            closed = carry_on(fused, images, mine, solid, fuzzy, pts())
        except Exception as exc:  # noqa: BLE001 - the join stands
            logger.debug("shell: open edges of %s could not be carried on piece by piece (%s)", body, exc)
            closed = None
        if closed is not None:
            # judged by the junctions still to close once what lies past each edge is read (SHELL-21): a piece
            # carried on leaves the rest of its edge, and the ends of its strip, facing whatever stopped the wall
            # there (a corner post, a rib's foot) - more edges with metal past them, fewer junctions left open
            left = census_of(fused, images, past=True)["open_edges"]
            left_c = census_of(closed[0], closed[1], past=True)["open_edges"]
            if left_c < left and _max_tol(closed[0]) <= JOIN_TOL_WALLS * t_min and not unsound_faces(closed[1]):
                notes.append(f"{body}: {left - left_c} open edge(s) closed by carrying both walls on to the line where "
                             "they meet (SHELL-30).")
                fused, images, census = closed[0], closed[1], census_of(closed[0], closed[1])
                for i, j, strip in closed[2]:
                    mine[i].extended.append({"to": mine[j].k, "area": _area(strip)})

    def pass22(square_only: bool = False):
        # (SHELL-18: one more sewing of the body, so only with time for it left in the work budget)
        nonlocal fused, images, census
        if not (CLOSE_GAPS and offered(True)):
            return
        try:
            closed = close_gaps(fused, images, mine, solid, fuzzy, pts(), square_only=square_only)
        except Exception as exc:  # noqa: BLE001 - the join stands
            logger.debug("shell: open edges of %s could not be carried on (%s)", body, exc)
            closed = None
        if closed is not None:
            census_c = census_of(closed[0], closed[1])
            if census_c["open_edges"] < census["open_edges"] and _max_tol(closed[0]) <= JOIN_TOL_WALLS * t_min:
                notes.append(f"{body}: {census['open_edges'] - census_c['open_edges']} open edge(s) carried on to the "
                             "wall they stopped short of (SHELL-22).")
                fused, images, census = closed[0], closed[1], census_c
                for i, j, strip in closed[2]:
                    mine[i].extended.append({"to": mine[j].k, "area": _area(strip)})

    def run(order) -> tuple:
        """The passes in this order from the joined surface as it came: (fused, images, census, extended, notes)."""
        nonlocal fused, images, census
        start = (fused, images, census)
        ext0 = [list(m.extended) for m in mine]
        n0 = len(notes)
        for step in order:
            step()
        out = (fused, images, census, [list(m.extended) for m in mine], notes[n0:])
        fused, images, census = start
        for m, ext in zip(mine, ext0, strict=True):
            m.extended = ext
        del notes[n0:]
        return out

    old_order = (pass13, pass30, pass22)
    got = run(old_order)
    if SQUARE_FIRST and got[2]["open_edges"]:
        # the old order left an edge open: the square order too, and the one leaving fewer junctions open is kept,
        # judged as the record will read them (what lies past each edge read, SHELL-21); on a tie the old one
        other = run((pass30, lambda: pass22(square_only=True), pass13, pass22))
        left = [census_of(r[0], r[1], past=True)["open_edges"] for r in (got, other)]
        if left[1] < left[0]:
            got = other
    fused, images, census, ext, said = got
    for m, e in zip(mine, ext, strict=True):
        m.extended = e
    notes.extend(said)
    return fused, images, census


#: SHELL-30, AN OPEN EDGE CARRIED ON PIECE BY PIECE, AND THE WALL IT MEETS CARRIED ON TO THE SAME LINE: SHELL-22 carries
#: an edge on only when EVERY point read along it meets the other wall, and takes the other wall as it stands. On real
#: parts a wall's edge meets its neighbour over part of its length only (the neighbour is notched for ribs or slots, or
#: gives way to a corner post), and both walls stop short of the corner. There SHELL-22 fell back to joining the edge
#: to its nearest points on the other wall - a strip laid across the corner - while the other wall's own edges were
#: carried on to the true corner line, and the two did not meet (a printed enclosure, dev e0032: three edges, 149 mm,
#: left open 0.55 walls from the skin). Now, before SHELL-22: each edge still open is read at one point a wall
#: (GAP_SAMPLES to GAP_SAMPLES_MAX, as SHELL-22), each point carried on in its own surface to the other wall's surface
#: under SHELL-22's own conditions (within SHELL-3's reach, the way in the metal, the meeting point within half of
#: each wall of that wall's mid-face). Every run of points that meet, at least CARRY_MIN_WALLS walls long, its ends
#: found by halving CARRY_BISECT times, gets the strip from that piece of the edge to the meeting line; and where
#: the meeting line lies off the other wall's own mid-face, that wall is carried on to it too, by the strip between
#: the meeting line and its nearest points on that mid-face (its border). Both strips end on the one line: a
#: corner as SHELL-3 draws it, for the pieces of the edge that have one. An edge that meets the other wall over
#: its whole length is left to SHELL-22, made as before. Kept only when it leaves fewer junctions open (read as
#: SHELL-21 reads them: the rest of the edge and the ends of the strips face whatever stopped the wall there), no
#: tolerance past SHELL-12 and no unsound face (SHELL-31).
CARRY_PIECES = True
#: the shortest piece carried on: one wall (the spacing of the points read; a shorter one is a neighbour's corner)
CARRY_MIN_WALLS = 1.0
#: the ends of a piece are found to within 2^-CARRY_BISECT of the spacing of the points read (1/64 of a wall)
CARRY_BISECT = 6
#: the other wall's border under the meeting line must run with it: its nearest point to a meeting point within this
#: of square across from it, and no turn over this between three such points
CARRY_TURN_DEG = 30.0


def _outward_reader(edge, face, t: float):
    """(first parameter, last parameter, read) for an edge of a face: read(u) -> (point, outward unit direction in
    the face's surface, the edge's unit tangent) or None; None altogether when the face's side cannot be told (as
    _outward_points)."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.gp import gp_Pnt, gp_Vec

    c = BRepAdaptor_Curve(edge)
    a, b = c.FirstParameter(), c.LastParameter()

    def raw(u: float):
        q, v = gp_Pnt(), gp_Vec()
        c.D1(u, q, v)
        p = np.array([q.X(), q.Y(), q.Z()])
        tan = np.array([v.X(), v.Y(), v.Z()])
        q2 = c.Value(a + (b - a) * min(max((u - a) / (b - a), 0.02), 0.98))
        n = _face_normal_at(face, np.array([q2.X(), q2.Y(), q2.Z()]))
        if n is None or np.linalg.norm(tan) <= 0:
            return None
        tan = tan / np.linalg.norm(tan)
        d = np.cross(tan, n)
        if np.linalg.norm(d) <= 0:
            return None
        return p, d / float(np.linalg.norm(d)), tan

    sign = None
    for frac in SIDE_FRACTIONS:
        got = raw(a + (b - a) * frac)
        if got is None:
            continue
        p, d, _tan = got
        step = 0.01 * t
        plus, minus = _in_face(face, p + d * step, 1e-3 * step), _in_face(face, p - d * step, 1e-3 * step)
        if plus != minus:
            sign = -1.0 if plus else 1.0
            break
    if sign is None:
        return None

    def read(u: float):
        got = raw(u)
        return None if got is None else (got[0], got[1] * sign, got[2])

    return a, b, read


def _runs(flags: list[bool]) -> list[tuple[int, int]]:
    """The maximal runs of True in a list: [(first index, last index)]."""
    out, start = [], None
    for i, ok in enumerate(flags):
        if ok and start is None:
            start = i
        if not ok and start is not None:
            out.append((start, i - 1))
            start = None
    if start is not None:
        out.append((start, len(flags) - 1))
    return out


def _smooth(points: list, limit_deg: float) -> bool:
    """Do the points run on without a turn over `limit_deg` between three in a row (points that coincide aside)?"""
    cos_lim = math.cos(math.radians(limit_deg))
    last = None
    for a, b in zip(points[:-1], points[1:], strict=True):
        v = b - a
        n = float(np.linalg.norm(v))
        if n <= 0:
            continue
        v = v / n
        if last is not None and float(np.dot(last, v)) < cos_lim:
            return False
        last = v
    return True


def carry_on(fused, images: list[list], mine: list[_Mid], solid: _Solid, fuzzy: float, open_at: list):
    """SHELL-30 on one body's joined surface: (fused, images, [(mid index, other mid index, strip)]) with the pieces
    of the open edges at `open_at` (points on them, own units) that meet another wall's surface carried on to it,
    and that wall carried on to the same line where it stops short; None when there is no such piece."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_Transform
    from OCP.BRepFill import BRepFill
    from OCP.gp import gp_Trsf, gp_Vec
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape

    tol = 10.0 * fuzzy
    fmap = _map(fused, TopAbs_FACE)
    owner: dict[int, int] = {}
    for i, imgs in enumerate(images):
        for f in imgs:
            k = fmap.FindIndex(f)
            if k > 0:
                owner.setdefault(k, i)
    faces = {k: TopoDS.Face_s(fmap.FindKey(k)) for k in sorted(owner)}
    boxes = {k: _box(f) for k, f in faces.items()}
    e2f = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(fused, TopAbs_EDGE, TopAbs_FACE, e2f)
    points = [_vertex(np.asarray(q, float)) for q in open_at]
    strips: list[tuple[int, int, object]] = []
    made: list[tuple[object, tuple]] = []           # every strip of this pass, with its box

    def covered(p) -> bool:
        return any(_near_box(p, box, tol) and _dist(_vertex(p), st) <= tol for st, box in made)

    def meets(pd, g, box, t: float, w: float):
        """Where the point carried on meets face g's surface (SHELL-22's conditions), the other wall square across
        from it: (point, way) or None."""
        if pd is None:
            return None
        p, d, tan = pd
        reach = (0.5 * w + EXTEND_WALLS * max(t, w)) * (1.0 + REACH_SLACK)
        near = 0.5 * (w + t) * IN_WALL_SLACK + solid.tol
        if not _near_box(p, box, reach + near):
            return None
        try:
            s_hit = _ray_on_surface(p, d, g, reach)
        except Exception:  # noqa: BLE001 - a surface the line cannot be met with
            return None
        if s_hit is None or s_hit <= fuzzy:
            return None
        x = p + d * s_hit
        if not _near_box(x, box, near) or _dist(_vertex(x), g) > near:
            return None
        if not all(solid.inside(p + d * (s_hit * c)) for c in (0.25, 0.5, 0.75)):
            return None
        # the other wall lies SQUARE ACROSS from the meeting point: its nearest point is not one reached along the
        # meeting line, past the end of its border (a piece ends where the other wall does, not half a wall further)
        y = _nearest_on(x, g)
        if y is None:
            return None
        gap = float(np.linalg.norm(x - y))
        if gap > tol and abs(float(np.dot(x - y, tan))) > math.sin(math.radians(CARRY_TURN_DEG)) * gap:
            return None
        return x, s_hit

    def moved(edge, moves: list, pts: list, t: float):
        """The edge moved by the one way all its points go, or the curve through `pts`."""
        if all(float(np.linalg.norm(mv - moves[0])) <= 1e-9 * t for mv in moves):
            tr = gp_Trsf()
            tr.SetTranslation(gp_Vec(*map(float, moves[0])))
            return TopoDS.Edge_s(BRepBuilderAPI_Transform(edge, tr, True).Shape())
        return _curve_edge(pts)

    def same_way(e1, e2):
        pa, pb = _edge_points(e1, 4), _edge_points(e2, 4)
        if (np.linalg.norm(pa[1] - pb[1]) + np.linalg.norm(pa[3] - pb[3])
                > np.linalg.norm(pa[1] - pb[3]) + np.linalg.norm(pa[3] - pb[1])):
            return TopoDS.Edge_s(e2.Reversed())
        return e2

    for n in range(1, e2f.Extent() + 1):
        e = TopoDS.Edge_s(e2f.FindKey(n))
        ks = sorted({fmap.FindIndex(f) for f in _listed(e2f.FindFromIndex(n))} - {0})
        length = _length(e)
        if len(ks) != 1 or ks[0] not in owner or length <= tol or not any(_dist(q, e) <= tol for q in points):
            continue
        k0 = ks[0]
        i = owner[k0]
        t = mine[i].t_max
        try:
            reader = _outward_reader(e, faces[k0], t)
        except Exception as exc:  # noqa: BLE001 - the edge stays open
            logger.debug("shell: an open edge of Mid_%d could not be read (%s)", mine[i].k + 1, exc)
            reader = None
        if reader is None:
            continue
        a, b, read = reader
        count = int(min(GAP_SAMPLES_MAX, max(GAP_SAMPLES, math.ceil(length / t))))
        us = [a + (b - a) * c / count for c in range(count + 1)]
        pds = [read(u) for u in us]
        pds = [None if pd is None or covered(pd[0]) else pd for pd in pds]
        pieces = []                                   # (-(span), farthest way, other mid, face, u0, u1, whole)
        for k, g in faces.items():
            j = owner[k]
            if k == k0 or j == i:
                continue
            w = mine[j].t_max
            got = [meets(pd, g, boxes[k], t, w) for pd in pds]
            for first, last in _runs([x is not None for x in got]):
                u0, u1 = us[first], us[last]
                # the ends, between the last point that meets and the first that does not
                for end, inside_i, outside_i in ((0, first, first - 1), (1, last, last + 1)):
                    if outside_i < 0 or outside_i > count:
                        continue
                    lo, hi = us[inside_i], us[outside_i]
                    for _ in range(CARRY_BISECT):
                        mid_u = 0.5 * (lo + hi)
                        pd = read(mid_u)
                        if pd is not None and not covered(pd[0]) and meets(pd, g, boxes[k], t, w) is not None:
                            lo = mid_u
                        else:
                            hi = mid_u
                    if end == 0:
                        u0 = lo
                    else:
                        u1 = lo
                span = abs(u1 - u0) / abs(b - a) * length
                if span < CARRY_MIN_WALLS * t:
                    continue
                way = max(x[1] for x in got[first:last + 1])
                pieces.append((-span, way, j, k, u0, u1, first == 0 and last == count))
        taken: list[tuple[float, float]] = []
        for _span, _way, j, k, u0, u1, whole in sorted(pieces):
            lo, hi = min(u0, u1), max(u0, u1)
            if any(lo < t1 and hi > t0 for t0, t1 in taken):
                continue
            g, w = faces[k], mine[j].t_max
            m = int(min(GAP_SAMPLES_MAX, max(GAP_SAMPLES, math.ceil(abs(u1 - u0) / abs(b - a) * length / t))))
            sub = [read(u0 + (u1 - u0) * c / m) for c in range(m + 1)]
            hit = [meets(pd, g, boxes[k], t, w) for pd in sub]
            if any(x is None for x in hit):
                continue
            far = [x[0] for x in hit]
            near_pts = [_nearest_on(x, g) for x in far]
            if any(y is None for y in near_pts):
                continue
            gaps = [float(np.linalg.norm(x - y)) for x, y in zip(far, near_pts, strict=True)]
            off = max(gaps) > tol
            if whole:
                continue                              # a whole edge that meets the other wall: SHELL-22's, as before
            if off and (min(gaps) <= fuzzy or not _smooth(near_pts, CARRY_TURN_DEG)
                        or not all(solid.inside(0.5 * (x + y)) for x, y in zip(far[1:-1], near_pts[1:-1], strict=True))):
                continue
            try:
                mk = BRepBuilderAPI_MakeEdge(BRep_Tool.Curve_s(e, 0.0, 0.0), lo, hi)
                if not mk.IsDone():
                    continue
                piece = mk.Edge()
                far_edge = moved(piece, [x - pd[0] for pd, x in zip(sub, far, strict=True)], far, t)
                if far_edge is None:
                    continue
                far_edge = same_way(piece, far_edge)
                strip = BRepFill.Face_s(piece, far_edge)
                if strip.IsNull() or _area(strip) <= fuzzy * _length(piece):
                    continue
                back = None
                if off:
                    near_edge = moved(far_edge, [y - x for x, y in zip(far, near_pts, strict=True)], near_pts, t)
                    if near_edge is None:
                        continue
                    back = BRepFill.Face_s(far_edge, same_way(far_edge, near_edge))
                    if back.IsNull() or _area(back) <= fuzzy * _length(far_edge):
                        continue
            except Exception as exc:  # noqa: BLE001 - no strip, the piece stays open
                logger.debug("shell: no strip from Mid_%d to Mid_%d (%s)", mine[i].k + 1, mine[j].k + 1, exc)
                continue
            taken.append((lo, hi))
            strips.append((i, j, strip))
            made.append((strip, _box(strip)))
            if back is not None:
                strips.append((j, i, back))
                made.append((back, _box(back)))
    if not strips:
        return None
    order = [faces[k] for k in sorted(faces)]
    out, imgs = _sew_safe(order + [f for _i, _j, f in strips], fuzzy)
    new_images: list[list] = [[] for _ in mine]
    for pos, k in enumerate(sorted(faces)):
        new_images[owner[k]] += list(imgs[pos])
    for n, (i, _j, _f) in enumerate(strips):
        new_images[i] += list(imgs[len(order) + n])
    return out, new_images, strips


#: SHELL-34, A JOIN THE GENERAL FUSE CANNOT SEW IS SEWN EDGE TO EDGE: OpenCASCADE's general fuse fails outright on some
#: sets of mid-faces (two cyclone parts whose free-form walls the walls round found: fr018, fr019), and the straight
#: join then handed back its mid-faces UNSEWN - every edge where two of them meet open (fr018: 53, fr019: 13) - and
#: every pass after it (SHELL-13, 22, 30) failed on the same fuse. Now, where the fuse fails, the faces are sewn edge
#: to edge (BRepBuilderAPI_Sewing at SEW_AGAIN_SHARE of the thinnest wall's sewing tolerance: it joins edges that lie
#: on each other and cuts no face, so a T stays open for the passes, whose strips are sewn the same way). The fuse
#: tried again 2 and 10 times wider first failed as well, at about 80 s a try on fr019, so it is not tried again.
SEW_AGAIN = True
SEW_AGAIN_SHARE = 10.0


def _sew_again(faces: list, fuzzy: float):
    """SHELL-34: (fused, images) for faces the general fuse would not sew at `fuzzy` - sewn edge to edge - or None."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopoDS import TopoDS

    sw = BRepBuilderAPI_Sewing(SEW_AGAIN_SHARE * fuzzy)
    for f in faces:
        sw.Add(f)
    sw.Perform()
    out = sw.SewedShape()
    omap = _map(out, TopAbs_FACE)
    images = []
    for f in faces:
        g = TopoDS.Face_s(sw.Modified(f)) if sw.IsModified(f) else f
        if omap.FindIndex(g) <= 0:
            return None
        images.append([g])
    return out, images


#: SHELL-34: the general fuse failed on this body's joined surface already: its passes sew edge to edge straight away
#: (each failed fuse cost about 36 s on fr019, six passes). Reset for every body (extract).
_FUSE_FAILED = [False]


def _sew_safe(faces: list, fuzzy: float):
    """sew, or - where the general fuse fails - SHELL-34's sewing edge to edge (ValueError when that fails too)."""
    if not (SEW_AGAIN and _FUSE_FAILED[0]):
        try:
            return sew(faces, fuzzy)
        except ValueError:
            if not SEW_AGAIN:
                raise
            _FUSE_FAILED[0] = True
    got = _sew_again(faces, fuzzy)
    if got is None:
        raise ValueError("the mid-faces could not be sewn")
    return got


def _join_straight(mine: list[_Mid], solid: _Solid, fuzzy: float, notes: list[str], body: str):
    """The straight-edge extension (extend) and a plain sew: (fused shape, each mid-face's faces in it)."""
    index = _MidIndex(mine) if MID_INDEX else None
    for m in mine:
        m.face = m.original
        try:
            extend(m, mine, solid, fuzzy, index)
        except Exception as exc:  # noqa: BLE001 - a mid-face that cannot be extended keeps its shape
            logger.debug("shell: Mid_%d could not be extended (%s)", m.k + 1, exc)
    if len(mine) == 1:
        return _compound([mine[0].face]), [[mine[0].face]]
    try:
        strips = bridges(mine, solid, fuzzy)
    except Exception as exc:  # noqa: BLE001 - no strips, the edges stay as they are
        logger.debug("shell: the fitted mid-faces could not be bridged on %s (%s)", body, exc)
        strips = []
    for i, j, strip in strips:
        mine[i].extended.append({"to": mine[j].k, "area": _area(strip)})
    try:
        fused, images = sew([m.face for m in mine] + [f for _i, _j, f in strips], fuzzy)
    except ValueError as exc:
        got = _sew_again([m.face for m in mine] + [f for _i, _j, f in strips], fuzzy) if SEW_AGAIN else None
        _FUSE_FAILED[0] = got is not None
        if got is None:
            notes.append(f"{body}: {exc}.")
            return _compound([m.face for m in mine]), [[m.face] for m in mine]
        fused, images = got
        notes.append(f"{body}: the mid-faces were sewn edge to edge (SHELL-34).")
    out = [list(images[i]) for i in range(len(mine))]
    for n, (i, _j, _f) in enumerate(strips):
        out[i] += images[len(mine) + n]
    return fused, out


#: SHELL-16: a sewn face narrower than SLIVER_WALLS of its wall (a strip a join cut off between two nearly
#: coincident edges: 0.03 mm x 5 mm on a 2 mm duct) is dropped and its neighbours sewn across the gap it leaves,
#: at SLIVER_SEW times its width - never wider than SHELL-12 allows
SLIVER_WALLS = 0.1
SLIVER_SEW = 1.5


def drop_slivers(fused, images: list[list], walls: list[float]):
    """SHELL-16: (fused, images, dropped) with every sewn face narrower than SLIVER_WALLS of its own wall (`walls`:
    each mid-face's wall, own units) taken out and the rest sewn across the gaps they leave. gmsh's 1D mesh of
    such a face is \"not a closed loop\" (fresh fr015, fr017): its two long edges are nearly one. Returns the input
    with dropped 0 when there is none, or when the faces left do not sew."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedMapOfShape

    drop, keep, widest = [], [], 0.0
    seen = TopTools_IndexedMapOfShape()
    for i, imgs in enumerate(images):
        for f in imgs:
            if seen.Contains(f):
                continue        # a face a join handed back twice (SHELL-4's note): once only
            seen.Add(f)
            try:
                w = strip_width(f)
            except Exception:  # noqa: BLE001 - a face whose width cannot be read stays
                w = float("inf")
            if w < SLIVER_WALLS * walls[i]:
                drop.append(f)
                widest = max(widest, w)
            else:
                keep.append((i, f))
    if not drop or not keep:
        return fused, images, 0
    sw = BRepBuilderAPI_Sewing(max(SLIVER_SEW * widest, 1e-7))
    for _i, f in keep:
        sw.Add(f)
    sw.Perform()
    out = sw.SewedShape()
    omap = _map(out, TopAbs_FACE)
    new: list[list] = [[] for _ in images]
    for i, f in keep:
        g = sw.Modified(f) if sw.IsModified(f) else f
        g = TopoDS.Face_s(g)
        if omap.FindIndex(g) <= 0:
            return fused, images, 0
        new[i].append(g)
    if sum(len(x) for x in new) != omap.Extent() or not all(BRepCheck_Analyzer(g).IsValid() for x in new for g in x):
        return fused, images, 0
    return out, new, len(drop)


class JoinTolerance(ValueError):
    """SHELL-63: the general join's fuse widened a tolerance past what SHELL-12 allows; the join stops before its
    re-sew. The message is the tolerance in the shape's units (read back across the forked child's pipe)."""


def _join_general(mine: list[_Mid], body_faces: list, solid: _Solid, *, t_max: float, fuzzy: float,
                  remake: bool = True, patch_alone: bool = True, tol_cap: float | None = None):
    """The general join (join_body) and one more sew of what it kept: (fused shape, each mid-face's faces).
    `tol_cap` (SHELL-63): when the pieces the fuse kept already carry a tolerance over it, JoinTolerance is raised
    before the re-sew (a sew never narrows a tolerance: SHELL-12 would turn the join down after it)."""
    fused, kept, owner_i, reached = join_body(mine, body_faces, solid, t_max=t_max, fuzzy=fuzzy, remake=remake,
                                              patch_alone=patch_alone)
    if tol_cap is not None and kept:
        tol = max(_max_tol(f) for f in kept)
        if tol > tol_cap:
            raise JoinTolerance(f"{tol!r}")
    for i, m in enumerate(mine):
        for other, area in reached[i]:
            m.extended.append({"to": None if other is None else mine[other].k, "area": area})
    images = [[f for f, o in zip(kept, owner_i, strict=True) if o == i] for i in range(len(mine))]
    if len(kept) > 1:
        fused, again = sew(kept, fuzzy)
        images = [[g for f, o in zip(kept, owner_i, strict=True) if o == i for g in again[kept.index(f)]]
                  for i in range(len(mine))]
    return fused, images


def snap_steps(mine: list[_Mid], solid: _Solid) -> None:
    """SHELL-7 on one body's mid-faces, thickest first (a plate snaps to a neighbour already settled)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Trsf, gp_Vec

    cos_lim = math.cos(math.radians(STEP_PARALLEL_DEG))
    order = sorted(mine, key=lambda m: (-m.t, m.k))
    for m in order:
        if m.plane is None:
            continue
        best = None
        for o in order:
            if o is m or o.plane is None or o.t <= m.t * (1 + 1e-6):
                continue
            no = o.plane[1]
            if abs(float(np.dot(m.plane[1], no))) < cos_lim:
                continue
            d = float(np.dot(o.plane[0] - m.plane[0], no))      # m's plane to o's plane, along o's normal
            if abs(d) <= 1e-9 * o.t or abs(d) > 0.5 * o.t * (1 + 1e-6):
                continue
            if not _near_box(m.box[0], (o.box[0], o.box[1]), abs(d) + o.t + max(m.box[1] - m.box[0])):
                continue
            if _dist(m.original, o.original) > abs(d) + STEP_TOUCH * o.t:
                continue
            if best is None or o.t > best[0].t:
                best = (o, d)
        if best is None:
            continue
        o, d = best
        tr = gp_Trsf()
        tr.SetTranslation(gp_Vec(*map(float, o.plane[1] * d)))
        moved = BRepBuilderAPI_Transform(m.original, tr, True).Shape()
        moved_face = _faces(moved)[0]
        q = _inner_point(moved_face)
        if q is None or not solid.inside(q):
            continue
        m.original, m.face = moved_face, moved_face
        m.plane = _plane(moved_face)
        m.box = m.face_box = _box(moved_face)
        m.offset = -d                         # the true mid-face lies this far from the shell's reference plane
        m.offset_normal = np.asarray(o.plane[1], float)   # ... along this direction (SHELL-7: ZOFFS / OFFSET)


def fallback_regions(sewn_rows: list[dict], faces: list, names: list[str], body_of: list[int],
                     body_names: list[str], pairs: list, mm: float) -> list[dict]:
    """SHELL-6: one region per group of open edges of a body (open points within FALLBACK_WALLS walls of each
    other share a region): the CAD faces round them, where they are, and why."""
    out: list[dict] = []
    for row in sewn_rows:
        pts = [np.asarray(q, dtype=float) / mm for q in row.get("open_at_mm", [])]
        if not pts:
            continue
        b = body_names.index(row["body"])
        walls = [pr.thickness for pr in pairs if pr.shell and body_of[pr.a] == b]
        reach = FALLBACK_WALLS * (max(walls) if walls else 0.0) / mm
        mine = [(k, _box(faces[k])) for k in range(len(faces)) if body_of[k] == b]
        groups: list[list[np.ndarray]] = []
        for q in pts:
            for g in groups:
                if any(np.linalg.norm(q - r) <= reach for r in g):
                    g.append(q)
                    break
            else:
                groups.append([q])
        for g in groups:
            near = sorted({k for q in g for k, box in mine
                           if _near_box(q, box, reach) and _dist(_vertex(q), faces[k]) <= reach})
            out.append({"body": row["body"], "faces": [names[k] for k in near], "at_mm": [_pt(q * mm) for q in g],
                        "why": "the mid-faces do not meet here: the shell has open edges here"})
    return out


#: SHELL-15: faces outside every solid (an IGES file's trimmed surfaces, which carry no topology) are sewn into
#: shells and the closed ones made solids. The sewing tolerance is MEASURED: first SEW_FIRST of the part's size;
#: then the gaps the free edges left (each free edge to the nearest other free edge), times SEW_GAP_SLACK - and
#: never more than SEW_CAP of the narrowest face (a rim, a wall's edge face: a tolerance that reaches across it
#: would sew the wall's two sides together)
SEW_FIRST = 1e-6
SEW_GAP_SLACK = 1.5
SEW_CAP = 0.1
SEW_EDGES_MAX = 4000
SEW_GAP_SAMPLES = 5
#: SHELL-15c: loose faces re-made on the analytic surface they lie on (within the first sewing tolerance)
SEW_ANALYTIC = True
#: SHELL-15g: an analytic re-make that reads invalid is made again with its wires reversed before it is judged
SEW_ANALYTIC_MEND = True
#: SHELL-15b: the largest faces of a volume that vote on whether it is material
VOLUME_VOTERS = 12
#: SHELL-15l: a closed shell enclosing less than this share of the part's size cubed encloses nothing
#: (cad/validity.ZERO_VOLUME_RATIO)
SEW_NO_VOLUME = 1e-9


def _free_edge_list(shape) -> list:
    """The free edges of a shape (each on one face only), degenerate ones left out."""
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape

    m = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, m)
    out = []
    for i in range(1, m.Extent() + 1):
        e = TopoDS.Edge_s(m.FindKey(i))
        if m.FindFromIndex(i).Extent() == 1 and not BRep_Tool.Degenerated_s(e):
            out.append(e)
    return out


def _sew(faces: list, tol: float):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing

    sw = BRepBuilderAPI_Sewing(float(tol))
    for f in faces:
        sw.Add(f)
    sw.Perform()
    return sw.SewedShape()


def _gaps(free: list, cap: float) -> list[float]:
    """Each free edge's GAP to the nearest OTHER free edge - the farthest of SEW_GAP_SAMPLES points along it from
    that edge (two edges that meet at a corner but part along their length are that far apart, not 0) - those
    within the cap (a real opening's rim has no free edge that near: the wall's other rim is a wall away)."""
    mids = [np.asarray(_edge_mid(e), float) for e in free]
    lens = [_length(e) for e in free]
    pts = [[_vertex(p) for p in _edge_points(e, SEW_GAP_SAMPLES)] for e in free]
    out = []
    for i, _e in enumerate(free):
        best = float("inf")
        for j, f in enumerate(free):
            if j == i or np.linalg.norm(mids[j] - mids[i]) > min(best, cap) + 0.5 * (lens[i] + lens[j]):
                continue
            far = 0.0
            for v in pts[i]:
                far = max(far, _dist(v, f))
                if far >= best:
                    break
            best = min(best, far)
        if best <= cap:
            out.append(best)
    return out


#: SHELL-15d: the volumes read from loose faces each own their faces (no face shared by two bodies)
SEW_OWN_FACES = True
#: SHELL-15e: a face made from two of the file's faces (touching bodies) does not vote on material or cavity
SEW_SHARED_SKIP = True


def _volumes_of(loose: list, tol: float) -> list:
    """SHELL-15b: the solids a set of loose faces bounds, read by splitting space with them (OpenCASCADE's volume
    maker) and keeping each closed volume whose faces' own normals point out of it - material, not a cavity. Bodies
    that touch (a welded frame's tubes, end to end) stay apart: sewing alone pairs their coincident edges across
    bodies and makes one invalid shell."""
    from OCP.BOPAlgo import BOPAlgo_MakerVolume
    from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED, TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedMapOfShape

    mv = BOPAlgo_MakerVolume()
    for f in loose:
        mv.AddArgument(f)
    mv.SetRunParallel(False)
    mv.SetIntersect(True)
    mv.SetFuzzyValue(float(tol))
    mv.Perform()
    if mv.HasErrors():
        return []
    origin: dict[int, list] = {}
    images = TopTools_IndexedMapOfShape()
    for f in loose:
        got = _listed(mv.Modified(f)) or ([] if mv.IsDeleted(f) else [f])
        for g in got:
            k = images.Add(g)
            origin.setdefault(k, []).append(f)
    out = []
    ex = TopExp_Explorer(mv.Shape(), TopAbs_SOLID)
    while ex.More():
        sol = TopoDS.Solid_s(ex.Current())
        ex.Next()
        # the largest faces vote, by area (a face two touching bodies share is one face of both, turned one way)
        fs = []
        fx = TopExp_Explorer(sol, TopAbs_FACE)
        while fx.More():
            g = TopoDS.Face_s(fx.Current())
            fx.Next()
            if images.FindIndex(g) > 0:
                fs.append((_area(g), g))
        fs.sort(key=lambda x: -x[0])
        votes = 0.0
        # SHELL-15e: a face that came from two of the file's faces (two touching bodies' coincident sides: a duct and
        # its insulation) is turned one way in one body and the other in the other: it does not vote, the next
        # largest faces do (it once out-voted a duct wall's other faces, and the wall was read as a cavity)
        fs = [(a, g) for a, g in fs if len(origin[images.FindIndex(g)]) == 1 or not SEW_SHARED_SKIP]
        for a, g in fs[:VOLUME_VOTERS]:
            o = origin[images.FindIndex(g)][0]
            q = _inner_point(g)
            n = _face_normal_at(g, q) if q is not None else None
            if n is None:
                continue
            n_sol = -n if g.Orientation() == TopAbs_REVERSED else n
            n_org = -n if o.Orientation() == TopAbs_REVERSED else n
            # the face as it lies in the volume vs as the file wrote it (a copy of the same surface: same normal)
            votes += a if float(np.dot(n_sol, n_org)) > 0 else -a
        if votes > 0:
            out.append(sol)
    if SEW_OWN_FACES and len(out) > 1:
        # SHELL-15d: the volume maker hands touching bodies ONE face where they meet, held by both; a STEP file's
        # bodies each have their own. A face held by two bodies is read as one body's only, and the other loses a
        # side of its walls (a bent duct: 52 faces read as 35, both bodies "solid", walls of 250 mm). Each volume is
        # copied, so each owns its faces, as in the STEP.
        from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy

        out = [TopoDS.Solid_s(BRepBuilderAPI_Copy(v, True, False).Shape()) for v in out]
    return out


def _analytic_face(face, tol: float):
    """SHELL-15c: a loose face whose surface is a plane, cylinder, cone, sphere or torus written in another form (an
    IGES file's surface of revolution or B-spline) on that analytic surface within `tol`, its own edges kept; the
    face itself when it is not one. A bend written as a surface of revolution had its mid-face 1.1 mm off the
    middle of a 2 mm wall (its offset is no exact offset): as a cylinder it is the STEP's bend."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.Geom import (
        Geom_ConicalSurface,
        Geom_CylindricalSurface,
        Geom_Plane,
        Geom_SphericalSurface,
        Geom_ToroidalSurface,
    )
    from OCP.GeomConvert import GeomConvert_SurfToAnaSurf
    from OCP.ShapeFix import ShapeFix_Face
    from OCP.TopoDS import TopoDS

    surf = BRep_Tool.Surface_s(face)
    analytic = (Geom_Plane, Geom_CylindricalSurface, Geom_ConicalSurface, Geom_SphericalSurface, Geom_ToroidalSurface)
    if isinstance(surf, analytic):
        return face
    if SEW_SWEPT:
        swept = _swept_face(face)
        if swept is not None:
            return swept
    try:
        conv = GeomConvert_SurfToAnaSurf(surf)
        new = conv.ConvertToAnalytical(float(tol))
    except Exception:  # noqa: BLE001 - the face as written
        return face
    if new is None or not isinstance(new, analytic) or conv.Gap() > tol:
        return face
    from OCP.BRepTools import BRepTools

    mk = BRepBuilderAPI_MakeFace(new, BRepTools.OuterWire_s(face), True)
    if not mk.IsDone():
        return face
    for w in _inner_wires(face):
        mk.Add(w)
    fix = ShapeFix_Face(mk.Face())
    fix.Perform()
    out = TopoDS.Face_s(fix.Face())
    mended = False
    if not BRepCheck_Analyzer(out).IsValid() and SEW_ANALYTIC_MEND:
        # SHELL-15g: the analytic surface can run the other way round from the surface of revolution it replaces, so
        # the file's wire turns against it and the face reads invalid (13 of a sheet-metal part's 26 bends; its
        # spheres and tori too): made again with its wires reversed, the area still checked below (a general mend
        # made the complement instead: a torus face of 62 mm2 came back as 1747)
        mk = BRepBuilderAPI_MakeFace(new, TopoDS.Wire_s(BRepTools.OuterWire_s(face).Reversed()), True)
        if mk.IsDone():
            for w in _inner_wires(face):
                mk.Add(TopoDS.Wire_s(w.Reversed()))
            fix = ShapeFix_Face(mk.Face())
            fix.Perform()
            out = TopoDS.Face_s(fix.Face())
            mended = True
    out = TopoDS.Face_s(out.Oriented(face.Orientation()))
    if mended:
        # SHELL-15g: a face made again with its wires reversed takes its material side from the two surfaces'
        # normals at one point of it (the analytic surface runs the other way round: a sphere made from a surface
        # of revolution). SHELL-15g2: ONLY such a face - a face that re-made as it was keeps the file's orientation.
        # Turning every face by its normals turned 468 of a frame's 880 faces (sh0104, all re-made as planes and
        # cylinders), so the volumes' votes flipped and 51 of its 86 bodies were read as cavities
        from OCP.TopAbs import TopAbs_REVERSED

        q = _inner_point(face)
        n0, n1 = (_face_normal_at(face, q), _face_normal_at(out, q)) if q is not None else (None, None)
        if n0 is not None and n1 is not None:
            s0 = -1.0 if face.Orientation() == TopAbs_REVERSED else 1.0
            s1 = -1.0 if out.Orientation() == TopAbs_REVERSED else 1.0
            if float(np.dot(s0 * n0, s1 * n1)) < 0:
                out = TopoDS.Face_s(out.Reversed())
    if not BRepCheck_Analyzer(out).IsValid() or abs(_area(out) - _area(face)) > 1e-4 * _area(face):
        return face
    if not _meshes(out):
        # SHELL-15g: a re-made face that the tessellator cannot mesh (a sphere whose wire now crosses its seam) has no
        # triangles, so no ray finds it and its wall goes unpaired: the face as the file wrote it. SHELL-15g3: EVERY
        # re-made face, not only one made with reversed wires - two spheres of a dome re-made with their own wires
        # (sh0076's IGES copy) had no triangles, and its 1.5 mm walls lost two pairs (shell -> mixed)
        return face
    return out


#: SHELL-15m: a loose face written as a surface of revolution or of extrusion is first re-made by OpenCASCADE's own
#: whole-face conversion (ShapeCustom.SweptToElementary: the surface and every curve on it converted together)
SEW_SWEPT = True


def _revolved_sphere(surf) -> bool:
    """SHELL-15m: whether a surface of revolution turns an arc of a circle centred on its own axis (a sphere)."""
    from OCP.Geom import Geom_Circle, Geom_SurfaceOfRevolution, Geom_TrimmedCurve
    from OCP.gp import gp_Lin

    if not isinstance(surf, Geom_SurfaceOfRevolution):
        return False
    try:
        c = surf.BasisCurve()
        while isinstance(c, Geom_TrimmedCurve):
            c = c.BasisCurve()
        if not isinstance(c, Geom_Circle):
            return False
        return gp_Lin(surf.Axis()).Distance(c.Location()) <= 1e-7 * max(c.Radius(), 1e-12)
    except Exception:  # noqa: BLE001 - not known: treated as a sphere, the safe side
        return True


def _swept_face(face):
    """SHELL-15m: a face on a surface of revolution or of linear extrusion (how an IGES writer stores a cylinder,
    cone, sphere or torus) re-made on the elementary surface it is by OpenCASCADE's whole-face conversion - the
    surface AND the face's curves on it converted together, so its wires stay its own (the surface-only re-make of
    SHELL-15c leaves curves made for the old surface, and on a torus bend or a funnel's cone it read invalid and the
    face was kept as written: 8 of a pipe bend's 16 faces, 213 of a frame's 225). None unless the result is one valid
    face with the same area that meshes, its material side kept."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.Geom import Geom_SphericalSurface, Geom_SurfaceOfLinearExtrusion, Geom_SurfaceOfRevolution
    from OCP.ShapeCustom import ShapeCustom
    from OCP.TopAbs import TopAbs_REVERSED
    from OCP.TopoDS import TopoDS

    if not isinstance(BRep_Tool.Surface_s(face), (Geom_SurfaceOfRevolution, Geom_SurfaceOfLinearExtrusion)):
        return None
    from OCP.TopAbs import TopAbs_EDGE

    em = _map(face, TopAbs_EDGE)
    if any(BRep_Tool.Degenerated_s(TopoDS.Edge_s(em.FindKey(i))) for i in range(1, em.Extent() + 1)):
        # A FACE WITH A POLE (a dome's cap, a cone's tip) is left to SHELL-15c/g: OpenCASCADE's whole-face conversion
        # crashes the process on a sphere's pole (the IGES dome's extraction child stopped and it read as solid)
        return None
    if _revolved_sphere(BRep_Tool.Surface_s(face)):
        return None                     # a sphere written as a revolved arc: SHELL-15c/g, as for a pole
    try:
        got = _faces(ShapeCustom.SweptToElementary_s(face))
        if len(got) != 1:
            return None
        out = TopoDS.Face_s(got[0])
        if isinstance(BRep_Tool.Surface_s(out), Geom_SphericalSurface):
            return None                 # a sphere too: SHELL-15c/g's re-make, measured on domes, stands
        if not BRepCheck_Analyzer(out).IsValid() or abs(_area(out) - _area(face)) > 1e-6 * _area(face):
            return None
        q = _inner_point(face)
        n0, n1 = (_face_normal_at(face, q), _face_normal_at(out, q)) if q is not None else (None, None)
        if n0 is None or n1 is None:
            return None
        s0 = -1.0 if face.Orientation() == TopAbs_REVERSED else 1.0
        s1 = -1.0 if out.Orientation() == TopAbs_REVERSED else 1.0
        if float(np.dot(s0 * n0, s1 * n1)) < 0:
            out = TopoDS.Face_s(out.Reversed())
        return out if _meshes(out) else None
    except Exception as exc:  # noqa: BLE001 - the surface-only re-make is tried next
        logger.debug("shell: a swept face was not re-made whole (%s)", type(exc).__name__)
        return None


def _meshes(face) -> bool:
    """SHELL-15g: a copy of the face meshes to at least one triangle (the face itself keeps no mesh)."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
    from OCP.TopLoc import TopLoc_Location

    from meshpipeline.cad.occ_box import incremental_mesh

    copy = BRepBuilderAPI_Copy(face, True, False).Shape()
    lo, hi = _box(copy)
    incremental_mesh(copy, 0.05 * float(np.linalg.norm(hi - lo)) or 1e-3, 0.5, relative=False, parallel=False)
    tri = BRep_Tool.Triangulation_s(_faces(copy)[0], TopLoc_Location())
    return tri is not None and tri.NbTriangles() > 0


#: SHELL-15f: faces whose seam was written as two free edges are split across their closed direction
SEW_SELF_SEAMS = True
#: SHELL-15f: two free edges of one face are its seam when their ends and middles lie within the sewing tolerance (or
#: this share of the cap, if larger)
SEW_SEAM_SHARE = 0.1


def _split_self_seams(sewn, free: list, tol: float) -> list | None:
    """SHELL-15f: the faces of `sewn`, each face that holds two of the free edges lying on each other (its seam, written
    twice) split in two across its closed direction; None when no face does."""
    from OCP.ShapeUpgrade import ShapeUpgrade_ShapeDivideClosed
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape

    owners = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(sewn, TopAbs_EDGE, TopAbs_FACE, owners)
    by_face: dict[int, list] = {}
    fmap = _map(sewn, TopAbs_FACE)
    for e in free:
        if not owners.Contains(e):
            continue
        fs = owners.FindFromKey(e)
        if fs.Size() != 1:
            continue
        by_face.setdefault(fmap.FindIndex(fs.First()), []).append(e)
    marked = TopTools_IndexedMapOfShape()
    for k, es in sorted(by_face.items()):
        pts = [np.array([_ends(e)[0], _edge_mid(e), _ends(e)[1]]) for e in es]
        for i in range(len(es)):
            for j in range(i + 1, len(es)):
                a, b = pts[i], pts[j]
                same = (np.linalg.norm(a - b, axis=1).max() <= tol or
                        np.linalg.norm(a - b[::-1], axis=1).max() <= tol)
                if same:
                    marked.Add(fmap.FindKey(k))
    if not marked.Extent():
        return None
    out = []
    for f in _faces(sewn):
        if marked.Contains(f):
            d = ShapeUpgrade_ShapeDivideClosed(f)
            d.SetNbSplitPoints(1)
            d.Perform()
            got = _faces(d.Result())
            out += got if len(got) > 1 else [f]
        else:
            out.append(f)
    return out


#: SHELL-15h: a closed shell sewn inside another is the other's inner void, not a body of its own
SEW_VOIDS = True


def _with_voids(made: list) -> list:
    """SHELL-15h: the solids sewn from loose faces, each one that lies inside another (a point of its skin inside it,
    its box inside its box) put into that one as a void - a closed box with a sealed cavity is one body with two
    shells, as its STEP is, not a box and a solid block the size of the cavity (a 147 cm3 part read as 221 + 74).
    Deterministic: the largest first; a void goes into the smallest solid holding it. Each solid's volume is read
    once (SHELL-15h2): read again for every pair, 45 solids cost 4261 volume reads, 66 s of a 1946-face IGES file."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeSolid
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_IN, TopAbs_SHELL
    from OCP.TopoDS import TopoDS

    vol = [_volume(m) for m in made]
    order = sorted(range(len(made)), key=lambda k: (-vol[k], k))
    boxes = [_box(m) for m in made]
    host: dict[int, int] = {}
    for i in order:
        q = _inner_point(_faces(made[i])[0])
        if q is None:
            continue
        lo, hi = boxes[i]
        holders = [j for j in order if j != i and vol[j] > vol[i]
                   and bool(np.all(boxes[j][0] <= lo)) and bool(np.all(hi <= boxes[j][1]))
                   and BRepClass3d_SolidClassifier(made[j], gp_Pnt(*map(float, q)), 1e-7).State() == TopAbs_IN]
        if holders:
            host[i] = min(holders, key=lambda j: (vol[j], j))
    if not host:
        return made
    out = []
    for j in range(len(made)):
        if j in host:
            continue
        voids = [i for i in order if host.get(i) == j]
        if not voids:
            out.append(made[j])
            continue
        mk = BRepBuilderAPI_MakeSolid()
        for k in [j] + voids:
            sh = _map(made[k], TopAbs_SHELL)
            for n in range(1, sh.Extent() + 1):
                shell = TopoDS.Shell_s(sh.FindKey(n))
                mk.Add(shell if k == j else TopoDS.Shell_s(shell.Reversed()))   # a void's skin faces into it
        sol = mk.Solid()
        want = vol[j] - sum(vol[i] for i in voids)
        ok = want > 0 and abs(_volume(sol) - want) <= 1e-6 * vol[j] and BRepCheck_Analyzer(sol).IsValid()
        out.append(sol if ok else made[j])
        if not ok:
            out += [made[i] for i in voids]
    return out


#: SHELL-15i: loose faces of bodies that lie on each other along edges are told apart by the angles round each edge
SEW_BY_ANGLE = True
#: SHELL-15i: two faces leave an edge at one angle (they lie on each other) within this many radians
ANGLE_SAME = 1e-4
#: SHELL-15i: the wedges round an edge are read this share of the faces' box diagonal off the edge
ANGLE_PROBE = 1e-3
#: SHELL-15i: at most this many edges held by more than two faces are read (past it, the sewing as it came stands)
ANGLE_EDGES_MAX = 2000
#: SHELL-15i: fixed ray directions (none along an axis, so no ray runs along a CAD face) for the inside test
_RAYS = ((0.5773, 0.5774, 0.5772), (-0.3011, 0.8123, 0.4994), (0.7071, -0.1903, -0.6810))


def _into_face(edge, face, t: float):
    """SHELL-15i: the unit direction from the edge (at its parameter t) into the face; None when it cannot be read."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Pnt, gp_Pnt2d, gp_Vec, gp_Vec2d
    from OCP.TopAbs import TopAbs_IN

    pc = BRep_Tool.CurveOnSurface_s(edge, face, 0.0, 0.0)
    if pc is None:
        return None
    uv, duv = gp_Pnt2d(), gp_Vec2d()
    pc.D1(t, uv, duv)
    if duv.Magnitude() < 1e-14:
        return None
    perp = np.array([-duv.Y(), duv.X()]) / duv.Magnitude()
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    span = max(u1 - u0, v1 - v0)
    span = span if math.isfinite(span) and span > 0 else 1.0
    srf = BRepAdaptor_Surface(face, False)
    tol = BRep_Tool.Tolerance_s(face)
    for h in (1e-4, 1e-3, 1e-2):
        for s in (1.0, -1.0):
            q = gp_Pnt2d(uv.X() + s * h * span * perp[0], uv.Y() + s * h * span * perp[1])
            if BRepClass_FaceClassifier(face, q, tol).State() == TopAbs_IN:
                p, du, dv = gp_Pnt(), gp_Vec(), gp_Vec()
                srf.D1(uv.X(), uv.Y(), p, du, dv)
                d = s * (perp[0] * np.array([du.X(), du.Y(), du.Z()]) + perp[1] * np.array([dv.X(), dv.Y(), dv.Z()]))
                n = float(np.linalg.norm(d))
                return d / n if n > 0 else None
    return None


def _odd_inside(inter, q) -> bool | None:
    """SHELL-15i: is q inside material - an odd number of the file's faces (loaded in `inter`, an
    IntCurvesFace_ShapeIntersector) crossed by a ray from it, the most of three rays? Each body is closed, so the
    count is odd inside one body; None when no ray could be cast."""
    from OCP.gp import gp_Dir, gp_Lin, gp_Pnt

    votes = []
    for d in _RAYS:
        inter.Perform(gp_Lin(gp_Pnt(*map(float, q)), gp_Dir(*d)), 0.0, 1e300)
        if inter.IsDone():
            votes.append(inter.NbPnt() % 2 == 1)
    return None if not votes else 2 * sum(votes) > len(votes)


def _groups_by_angle(loose: list, tol: float, probe: float) -> list[list] | None:
    """SHELL-15i: the loose faces, sewn letting an edge hold more than two faces, in one group per body; None when
    no edge holds more than two or some edge cannot be read. Round an edge held by more than two faces, the faces
    are taken in the order of the angle at which they leave it:
    - each leaving at its own angle (bodies touching along the edge): the two faces either side of each wedge of
      material (read by rays: inside one body) are one body's;
    - two clusters of two faces lying on each other (one body lying on another along the edge - a short tube on a
      longer one): each body holds one face of each cluster. The two faces of a cluster are in different bodies;
      the bodies are two-coloured by that and each edge's faces of one colour joined.
    Any other edge, and an edge whose wedges do not give each face one side of material, is not read (None)."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing
    from OCP.gp import gp_Pnt, gp_Vec
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape

    sw = BRepBuilderAPI_Sewing(float(tol), True, True, True, True)
    for f in loose:
        sw.Add(f)
    sw.Perform()
    sewn = sw.SewedShape()
    fmap = _map(sewn, TopAbs_FACE)
    faces = [TopoDS.Face_s(fmap.FindKey(k)) for k in range(1, fmap.Extent() + 1)]
    owners = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(sewn, TopAbs_EDGE, TopAbs_FACE, owners)
    parent = list(range(len(faces)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def join(a: int, b: int) -> None:
        a, b = find(a), find(b)
        if a != b:
            parent[max(a, b)] = min(a, b)

    from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector

    inter = IntCurvesFace_ShapeIntersector()
    inter.Load(_compound(loose), 1e-9)
    crowded, twins = 0, []
    for i in range(1, owners.Extent() + 1):
        ids = sorted({fmap.FindIndex(f) - 1 for f in _listed(owners.FindFromIndex(i))})
        if len(ids) == 2:
            join(*ids)
        if len(ids) <= 2:
            continue
        crowded += 1
        if crowded > ANGLE_EDGES_MAX:
            return None
        e = TopoDS.Edge_s(owners.FindKey(i))
        c = BRepAdaptor_Curve(e)
        tm = 0.5 * (c.FirstParameter() + c.LastParameter())
        p, v = gp_Pnt(), gp_Vec()
        c.D1(tm, p, v)
        if v.Magnitude() < 1e-14:
            return None
        t = np.array([v.X(), v.Y(), v.Z()]) / v.Magnitude()
        at = np.array([p.X(), p.Y(), p.Z()])
        e1 = np.cross(t, [1.0, 0.0, 0.0] if abs(t[0]) < 0.9 else [0.0, 1.0, 0.0])
        e1 /= np.linalg.norm(e1)
        e2 = np.cross(t, e1)
        ang = []
        for k in ids:
            d = _into_face(e, faces[k], tm)
            if d is None:
                return None
            d = d - float(d @ t) * t
            ang.append((math.atan2(float(d @ e2), float(d @ e1)) % (2 * math.pi), k))
        ang.sort()
        clusters = [[ang[0]]]
        for a in ang[1:]:
            if a[0] - clusters[-1][-1][0] < ANGLE_SAME:
                clusters[-1].append(a)
            else:
                clusters.append([a])
        if len(clusters) > 1 and ang[0][0] + 2 * math.pi - clusters[-1][-1][0] < ANGLE_SAME:
            clusters[0] = clusters.pop() + clusters[0]
        if any(len(cl) > 1 for cl in clusters):
            if len(clusters) == 2 and all(len(cl) == 2 for cl in clusters):
                twins.append(([k for _a, k in clusters[0]], [k for _a, k in clusters[1]]))
                continue
            return None
        n = len(ang)
        used: set[int] = set()
        for j in range(n):
            a0, a1 = ang[j][0], ang[(j + 1) % n][0] + (2 * math.pi if j == n - 1 else 0.0)
            m = 0.5 * (a0 + a1)
            inside = _odd_inside(inter, at + probe * (math.cos(m) * e1 + math.sin(m) * e2))
            if inside is None:
                return None
            if inside:
                x, y = ang[j][1], ang[(j + 1) % n][1]
                if x in used or y in used:
                    return None
                used |= {x, y}
                join(x, y)
        if len(used) != n:
            return None
    if not crowded:
        return None
    if twins:
        apart: dict[int, set[int]] = {}
        for pair in twins:
            for x, y in pair:
                rx, ry = find(x), find(y)
                if rx == ry:
                    return None
                apart.setdefault(rx, set()).add(ry)
                apart.setdefault(ry, set()).add(rx)
        colour: dict[int, int] = {}
        for r0 in sorted(apart):
            if r0 in colour:
                continue
            colour[r0] = 0
            todo = [r0]
            while todo:
                r = todo.pop()
                for s in sorted(apart[r]):
                    if s not in colour:
                        colour[s] = 1 - colour[r]
                        todo.append(s)
                    elif colour[s] == colour[r]:
                        return None
        for ca, cb in twins:
            for x in ca:
                join(x, next(k for k in cb if colour[find(k)] == colour[find(x)]))
    out: dict[int, list] = {}
    for k in range(len(faces)):
        out.setdefault(find(k), []).append(faces[k])
    return [out[r] for r in sorted(out)]


def _solids_by_angle(loose: list, tol: float, probe: float) -> list | None:
    """SHELL-15i: one valid solid per group of _groups_by_angle, each sewn alone from copies of its faces (so each
    body owns its faces, SHELL-15d); None unless every group closes into one."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy, BRepBuilderAPI_MakeSolid
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepLib import BRepLib
    from OCP.TopAbs import TopAbs_SHELL
    from OCP.TopoDS import TopoDS

    groups = _groups_by_angle(loose, tol, probe)
    if not groups or len(groups) < 2:
        return None
    made = []
    for g in groups:
        sewn = _sew([TopoDS.Face_s(BRepBuilderAPI_Copy(f, True, False).Shape()) for f in g], tol)
        shells = _map(sewn, TopAbs_SHELL)
        if shells.Extent() != 1 or _free_edge_list(sewn):
            return None
        mk = BRepBuilderAPI_MakeSolid(TopoDS.Shell_s(shells.FindKey(1)))
        if not mk.IsDone():
            return None
        s = mk.Solid()
        BRepLib.OrientClosedSolid_s(s)
        if not BRepCheck_Analyzer(s).IsValid() or _volume(s) <= 0:
            return None
        made.append(s)
    return made


class VolumesStopped(RuntimeError):
    """TIME-10: the volume maker of solidify ran past its limit and was stopped."""


#: TIME-10: what the volume maker's bounded child runs
VOLUMES_ENTRY = "meshpipeline.cad.midsurface:volumes_file"


def volumes_file(path: str, tol: float, out: str) -> int:
    """TIME-10: _volumes_of on the faces of the compound at `path`, in their order (the bounded child's work): the
    volumes written to `out` as one compound, how many returned."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepTools import BRepTools
    from OCP.TopoDS import TopoDS_Shape

    comp = TopoDS_Shape()
    BRepTools.Read_s(comp, path, BRep_Builder())
    vols = _volumes_of(_faces(comp), float(tol))
    BRepTools.Write_s(_compound(vols), out)
    return len(vols)


def _volumes_bounded(loose: list, tol: float, limit_s: float) -> list:
    """TIME-10: _volumes_of in a process of its own, stopped at `limit_s` (VolumesStopped). The faces go to it as one
    compound, in order and with the edges they share, and the volumes come back the same way."""
    import tempfile

    from OCP.BRep import BRep_Builder
    from OCP.BRepTools import BRepTools
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopoDS import TopoDS, TopoDS_Shape

    with tempfile.TemporaryDirectory(prefix="volumes_") as tmp:
        src, out = str(Path(tmp) / "faces.brep"), str(Path(tmp) / "volumes.brep")
        BRepTools.Write_s(_compound(loose), src)
        status, got = run_bounded(VOLUMES_ENTRY, {"path": src, "tol": tol, "out": out}, limit_s)
        if status == "timeout":
            raise VolumesStopped(f"the volume maker ran past {limit_s:.0f} s and was stopped")
        if status != "ok":
            raise RuntimeError(f"the volume maker stopped with no answer ({got})")
        comp = TopoDS_Shape()
        BRepTools.Read_s(comp, out, BRep_Builder())
        sm = _map(comp, TopAbs_SOLID)
        return [TopoDS.Solid_s(sm.FindKey(i)) for i in range(1, sm.Extent() + 1)]


def solidify(shape, mm: float, *, volumes_limit_s: float | None = None) -> tuple[object, list[str]]:
    """SHELL-15: the shape with its loose faces (no solid holds them) sewn and every closed shell made a solid, and
    notes saying so; the shape itself when it has no loose face. An IGES copy of a STEP part then reads as the
    STEP does. Deterministic: faces in file order, tolerances from the faces' own gaps. `volumes_limit_s` (TIME-10):
    the volume maker runs in a process of its own and stops there (VolumesStopped); None: here, unbounded."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeSolid
    from OCP.BRepLib import BRepLib
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SHELL
    from OCP.TopoDS import TopoDS

    fmap = _map(shape, TopAbs_FACE)
    body_of, solids = _face_bodies(shape, fmap)
    loose = [TopoDS.Face_s(fmap.FindKey(k + 1)) for k, b in enumerate(body_of) if b < 0]
    if not loose:
        return shape, []
    lo, hi = _box(_compound(loose))
    diag = float(np.linalg.norm(hi - lo))
    widths = []
    for f in loose:
        try:
            w = strip_width(f)
        except Exception as exc:  # noqa: BLE001 - a face whose width cannot be read does not set the cap
            logger.debug("shell: a loose face's width could not be read (%s)", exc)
            continue
        if w > 1e-9 * diag:
            widths.append(w)
    cap = SEW_CAP * min(widths) if widths else SEW_FIRST * diag
    tol = min(SEW_FIRST * diag, cap)
    if SEW_ANALYTIC:
        # SHELL-15c: surfaces written in another form re-made as the planes, cylinders and cones they are
        loose = [_analytic_face(f, tol) for f in loose]
    sewn = _sew(loose, tol)
    free = _free_edge_list(sewn)
    if free and len(free) <= SEW_EDGES_MAX:
        gaps = _gaps(free, cap)
        want = min(SEW_GAP_SLACK * max(gaps), cap) if gaps else 0.0
        if want > tol:
            sewn2 = _sew(loose, want)
            free2 = _free_edge_list(sewn2)
            if len(free2) < len(free):
                sewn, free, tol = sewn2, free2, want
    if free and SEW_SELF_SEAMS:
        # SHELL-15f: a closed face (a bend's cylinder, a ring) whose seam the file wrote as two edges of its one wire:
        # sewing never joins a face to itself, so both stay free and the body never closes (a sheet-metal part with
        # 129 faces: 2 free edges, gap 0). Such a face is split in two across its closed direction; the seam is then
        # an edge between two faces and is sewn. Only those faces: the others keep their names.
        split = _split_self_seams(sewn, free, max(tol, SEW_SEAM_SHARE * cap))
        if split is not None:
            sewn3 = _sew(split, tol)
            free3 = _free_edge_list(sewn3)
            if len(free3) < len(free):
                sewn, free, loose = sewn3, free3, split
    if SEW_BY_ANGLE:
        # SHELL-15i: bodies lying on each other along edges (a frame's short tube on a longer one): sewing pairs
        # their edges as the faces come - one closed shell that is no valid solid, or one valid solid made of both
        # tubes' faces, by file order alone. The volume maker merges what they share. The faces are told apart by
        # the angles round each edge held by more than two of them, and each body is sewn alone
        try:
            by_angle = _solids_by_angle(loose, tol, ANGLE_PROBE * diag)
        except Exception as exc:  # noqa: BLE001 - the sewing as it came stands
            logger.debug("shell: the faces round crowded edges could not be read (%s)", exc)
            by_angle = None
        if by_angle:
            return _compound(solids + by_angle), [
                f"{len(loose)} loose face(s) (an IGES file's surfaces) make {len(by_angle)} solid(s) that lie on each "
                f"other along edges, told apart by the angles round those edges, sewn at a measured {tol * mm:.3g} mm "
                "(SHELL-15i)."]
    from OCP.BRepCheck import BRepCheck_Analyzer

    shells = _map(sewn, TopAbs_SHELL)
    made, left, bad = [], 0, False
    for i in range(1, shells.Extent() + 1):
        sh = TopoDS.Shell_s(shells.FindKey(i))
        if not _free_edge_list(sh):
            mk = BRepBuilderAPI_MakeSolid(sh)
            if mk.IsDone():
                s = mk.Solid()
                BRepLib.OrientClosedSolid_s(s)
                # SHELL-15l: a closed shell that encloses no volume is no body - two touching bodies' coincident
                # faces sewn to each other (a pipe's outer face and its insulation's inner face: a pocket of nothing,
                # and the insulation left without its inner side). It counts as a bad shell: the volumes are read
                if BRepCheck_Analyzer(s).IsValid() and abs(_volume(s)) > SEW_NO_VOLUME * diag ** 3:
                    made.append(s)
                    continue
                bad = True
        left += _map(sh, TopAbs_FACE).Extent()
    if bad or left:
        # SHELL-15b: a sewn shell that is no valid solid, or faces left in no body, joined touching bodies (a duct and
        # its insulation, a frame's tubes end to end): the volumes the faces bound instead, when they hold more faces
        vols = _volumes_of(loose, tol) if volumes_limit_s is None else _volumes_bounded(loose, tol, volumes_limit_s)
        n_in = sum(_map(v, TopAbs_FACE).Extent() for v in vols)
        n_made = sum(_map(v, TopAbs_FACE).Extent() for v in made)
        if vols and n_in > n_made and all(BRepCheck_Analyzer(v).IsValid() for v in vols):
            return _compound(solids + vols), [
                f"{len(loose)} loose face(s) (an IGES file's surfaces) make {len(vols)} solid(s), read as the volumes "
                f"they bound at a measured {tol * mm:.3g} mm (SHELL-15b; {n_in} faces)."]
    if not made:
        return shape, [f"{len(loose)} loose face(s) (no solid holds them) were sewn at a measured {tol * mm:.3g} mm "
                       "but closed no body; they are not shelled (SHELL-15)."]
    if SEW_VOIDS and len(made) > 1:
        made = _with_voids(made)
    in_made = _map(_compound(made), TopAbs_FACE)
    rest = [f for f in _faces(sewn) if not in_made.Contains(f)]
    note = (f"{len(loose)} loose face(s) (an IGES file's surfaces) sewn into {len(made)} solid(s) at a measured "
            f"{tol * mm:.3g} mm (SHELL-15)")
    if left:
        note += f"; {left} face(s) closed no body and are not shelled"
    return _compound(solids + made + rest), [note + "."]


#: a solid body's verdict, before its measured reason (engines/shell_run.no_shell_why reads the reason after it)
NO_PLATE = "no wall of it is a plate"


def _closest_wall(pairs: list, body_of: list[int], b: int, plate_width: dict | None = None,
                  plate_fail: dict | None = None) -> dict | None:
    """SHELL-2c: of a body judged solid, the wall that came CLOSEST to being a plate (SHELL-23) - its thickness, its
    sheet's span (the square root of its mid-surface area) and its width on its own mid-faces, each in walls, and
    what it failed ("narrow": under 1 / PLATE_WIDTH_RATIO walls wide; "ring": a wall round too tight a radius;
    "gap": its two faces look at each other across a gap). None when no two of its faces form a wall. The user's
    reason, in numbers: a block 30 mm thick and 40 mm wide is 1.3 walls wide, not 2."""
    plate_width, plate_fail = plate_width or {}, plate_fail or {}
    best, score = None, -1.0
    for i, p in enumerate(pairs):
        if body_of[p.a] != b or not (p.even or p.tapered) or not p.size or not p.thickness:
            continue
        w = plate_width.get(i, p.width)
        if not w:
            continue
        s = (w / p.thickness) * (0.0 if plate_fail.get(i) == "gap" else 1.0)
        if s > score:
            best, score = (i, p, w), s
    if best is None:
        return None
    i, p, w = best
    return {"thickness_mm": _r(p.thickness), "span_mm": _r(p.size), "width_mm": _r(w),
            "span_walls": round(p.size / p.thickness, 1), "width_walls": round(w / p.thickness, 1),
            "why": plate_fail.get(i, "narrow")}


def _solid_words(closest: dict | None) -> str:
    """SHELL-2c: why a body stays solid, in plain words with its numbers."""
    need = 1.0 / sp.PLATE_WIDTH_RATIO
    if closest is None:
        return "no two of its faces run side by side across the metal, so it has no wall a shell could stand for"
    t, width = closest["thickness_mm"], closest["width_mm"]
    if closest.get("why") == "ring":
        return (f"its most plate-like wall is {_num(t)} mm thick round a tight bore, a thick ring; a curved wall is "
                f"a shell when its radius is at least {PLATE_CURVE_WALLS:g} times its thickness")
    if closest.get("why") == "loose":
        return (f"its most plate-like wall is {_num(t)} mm thick and {_num(width)} mm wide, a plate; but its plates "
                "do not meet its other walls, so the part is left solid")
    if closest.get("why") == "lump":
        return (f"its most plate-like wall is {_num(t)} mm thick and {_num(width)} mm wide, a plate; but its plates "
                f"hold under {100 * PLATE_BODY_SHARE:.0f}% of its metal, so the part is mostly thick")
    if closest.get("why") == "gap":
        return "its faces look at each other across a gap, not across metal, so it has no wall a shell could stand for"
    # (the times shown rounded DOWN: a wall 1.98 times as wide as thick is "1.9 times", never "2 times ... under 2")
    shown = math.floor(10.0 * width / t + 1e-9) / 10.0 if t > 0 else closest["width_walls"]
    return (f"its most plate-like wall is {_num(t)} mm thick but only {_num(width)} mm wide, "
            f"{shown:g} times its thickness; under {need:g} times, it is a bar or a block, not a "
            "plate")


def _open_by_body(record: dict) -> dict[str, int]:
    return {str(r["body"]): int(r.get("open_edges") or 0) for r in record.get("sewn") or []}


def _low_share(record: dict) -> dict[str, float]:
    """SHELL-23: the bodies holding short plates whose shell, once joined, holds under PLATE_BODY_SHARE of their
    metal ({body: the share}): mostly thick, with a scrap of shell."""
    plated = {str(r["body"]) for r in record.get("short_walls") or []}
    return {str(b["body"]): float(b.get("mid_volume_ratio") or 0.0) for b in record.get("bodies") or []
            if str(b["body"]) in plated and b.get("verdict") == "mixed"
            and float(b.get("mid_volume_ratio") or 0.0) < PLATE_BODY_SHARE}


def _plate_bodies(record: dict) -> set[str]:
    """The bodies that hold a wall made by SHELL-23 (a short plate) or SHELL-24 (a flat tapered plate)."""
    return ({str(r["body"]) for r in record.get("short_walls") or []}
            | {str(m["body"]) for m in record.get("mids") or [] if m.get("flat") and m.get("shell")})


def _joined(items: list[int], linked) -> dict[int, list[int]]:
    """The groups of `items` (sorted) joined two by two by `linked(a, b)`, keyed by their first item."""
    parent = {s: s for s in items}

    def root(s: int) -> int:
        while parent[s] != s:
            parent[s] = parent[parent[s]]
            s = parent[s]
        return s

    for x, s in enumerate(items):
        for o in items[x + 1:]:
            if linked(s, o):
                a, b = root(s), root(o)
                if a != b:
                    parent[max(a, b)] = min(a, b)
    groups: dict[int, list[int]] = {}
    for s in items:
        groups.setdefault(root(s), []).append(s)
    return groups


#: SHELL-57, A WALL REGION IS AS WIDE AS ITS STEPS LET IT BE: a wall whose thickness changes in steps (a printed lid's
#: 3.5 mm floor with 4 mm bands, a 0.5 mm step between them) is judged whole (SHELL-19), against its region's width -
#: its CAD faces taken as one region (union_width). But the faces of the steps belong to no pair, so the bands' faces
#: did not meet: each band's outline counted whole, and a 73 x 38 mm lid read 5.5 mm wide, "a bar or a block", no
#: shell. The region's width is read with its STEP faces in it: a face of no pair of the region that meets two or
#: more of the region's faces, no two of them the two sides of one wall (that is a rim, round the wall's edge), no
#: wider (2 x area / perimeter) than the region's thickest wall, and itself the side of no wall - unless that wall
#: is a sliver read across, narrower than it is thick (a 0.5 mm rib's two sides). A region without steps reads as
#: before.
REGION_STEPS = True


def _region_steps(ks: set[int], reg: list[int], by_sheet: dict[int, list[int]], pairs: list, faces: list,
                  neighbours: list[set[int]], t_u: float) -> set[int]:
    """SHELL-57: the step faces of a wall region whose faces are `ks` (sheets `reg`), its thickest wall `t_u` (own
    units)."""
    sides = {frozenset((pairs[i].a, pairs[i].b)) for s in reg for i in by_sheet[s]}
    # a face of a wall is never a step - except a wall read across a sliver narrower than it is thick (a 0.5 mm high
    # rib's two sides, read across the rib): that is the step's own metal, not a wall
    paired = {k for p in pairs if p.shell or not (p.width is not None and p.width < p.thickness)
              for k in (p.a, p.b)}
    out: set[int] = set()
    for k in sorted(set().union(*(neighbours[j] for j in ks)) - ks - paired):
        touch = sorted(neighbours[k] & ks)
        if len(touch) < 2:
            continue
        if any(frozenset((a, b)) in sides for i, a in enumerate(touch) for b in touch[i + 1:]):
            continue
        if strip_width(faces[k]) <= t_u * (1.0 + 1e-9):
            out.add(k)
    return out


def _wall_regions(pairs: list, mids: list, faces: list, neighbours: list[set[int]], body_of: list[int],
                  mm: float) -> None:
    """SHELL-19: sheets that fail SHELL-2 alone but pass it against their WALL REGION (the sheets of one body, any
    thickness, whose faces are the same or meet at a CAD edge) are made shells, the reason on each pair. Regions are
    read again without every sheet that fails, until none fails. Deterministic: in sheet order."""
    # only a body with no shell sheet at all: one that has one is shelled where its walls pass alone, and a thicker
    # step added to it brought open edges at the steps (two printed enclosures of the development set, good before)
    shelled = {body_of[p.a] for p in pairs if p.shell}
    by_sheet: dict[int, list[int]] = {}
    for i, p in enumerate(pairs):
        if p.sheet is not None and p.mids and body_of[p.a] not in shelled:
            by_sheet.setdefault(p.sheet, []).append(i)
    info = {}
    for s, group in sorted(by_sheet.items()):
        t = max(pairs[i].thickness for i in group)
        width = pairs[group[0]].width or 0.0
        if width < REGION_MIN_WIDTH * t:
            continue
        ks = sorted({k for i in group for k in (pairs[i].a, pairs[i].b)})
        info[s] = {"t": t, "area": sum(_area(mids[k].face) for i in group for k in pairs[i].mids) * mm * mm,
                   "faces": set(ks), "near": set(ks).union(*(neighbours[k] for k in ks)),
                   "body": body_of[pairs[group[0]].a], "shell": pairs[group[0]].shell}
    if not any(not v["shell"] for v in info.values()):
        return
    live = sorted(info)
    while True:
        regions = _joined(live, lambda s, o: info[s]["body"] == info[o]["body"] and bool(info[o]["faces"] & info[s]["near"]))
        failed: set[int] = set()
        passed: list[tuple[list[int], float, float]] = []
        for reg in (regions[k] for k in sorted(regions)):
            if len(reg) < 2 or all(info[s]["shell"] for s in reg):
                continue
            size = math.sqrt(sum(info[s]["area"] for s in reg))
            try:
                in_region: set[int] = set().union(*(info[s]["faces"] for s in reg))
                if REGION_STEPS:
                    in_region |= _region_steps(in_region, reg, by_sheet, pairs, faces, neighbours,
                                               max(info[s]["t"] for s in reg) / mm)
                width = union_width([faces[k] for k in sorted(in_region)]) * mm
            except Exception:  # noqa: BLE001 - a region whose width cannot be read lends nothing
                failed.update(s for s in reg if not info[s]["shell"])
                continue
            bad = {s for s in reg if info[s]["t"] > sp.SHELL_RATIO * size or info[s]["t"] > sp.SHELL_WIDTH_RATIO * width}
            failed |= bad
            passed.append((reg, size, width))
        if not failed:
            break
        live = [s for s in live if s not in failed]
    for reg, size, width in passed:
        for s in reg:
            if info[s]["shell"]:
                continue
            for i in by_sheet[s]:
                pairs[i].shell = True
                pairs[i].why = (f"a step of a wall whose thickness changes: thin against its whole wall "
                                f"({size:.3g} mm across, {width:.3g} mm wide)")


def has_slivers(record: dict) -> bool:
    """SHELL-59: did the extraction drop sliver faces and sew across them (SHELL-16)?"""
    return any("(SHELL-16)" in str(n) for n in record.get("notes") or [])


def has_plates(record: dict) -> bool:
    """SHELL-26: does the record hold a wall made by SHELL-23 (a short plate) or SHELL-24 (a flat tapered plate)?"""
    return bool(_plate_bodies(record))


#: SHELL-61, ONE THREAD, SO A FORKED JOIN IS A WHOLE COPY: the general join runs in a forked child (SHELL-11), and
#: OpenCASCADE's parallel tessellation (cad/fea_measure through occ_box.incremental_mesh) had left its worker pool
#: running in the extraction process - 15 threads on a 16-core machine (33 on a 32-core one), whatever the core
#: pinning. A fork copies only the thread that forks: a child forked while a worker held a lock, or that used the
#: pool it believes it has, could hang until the join's deadline or die - and a child that died was SAID NOTHING
#: (the straight join stood). None was seen on the board runs measured; it is a hazard by construction, so the
#: extraction now runs with the pool held to its calling thread (OSD_ThreadPool.Init(1): no worker threads at all),
#: and the caller's pool is given back its size after. (The two mid-surfaces of cen_s0094 came from SHELL-11's
#: deadline: see JOIN_DEADLINE_S.)
ONE_THREAD = True


class _OneThread:
    """SHELL-61: OpenCASCADE's default thread pool held to the calling thread while the extraction runs."""

    def __enter__(self):
        self.was = 0
        if not ONE_THREAD:
            return self
        try:
            from OCP.OSD import OSD_ThreadPool

            self.pool = OSD_ThreadPool.DefaultPool_s(1)
            self.was = int(self.pool.NbThreads())
            if self.was > 1:
                self.pool.Init(1)
        except Exception as exc:  # noqa: BLE001 - no pool to hold: the extraction runs as it is
            logger.info("shell: the thread pool could not be held to one thread (%s)", type(exc).__name__)
            self.was = 0
        return self

    def __exit__(self, *_exc) -> None:
        if self.was > 1:
            self.pool.Init(self.was)


def extract(shape, *, mm_per_unit: float, names: list[str] | None = None,
            budget_s: float | None = None, plates: bool = True, slivers: bool = True) -> tuple[dict, object]:
    """The shell record and the sewn mid-surface (a compound, the shape's own units) of an OpenCASCADE shape
    whose coordinates are `mm_per_unit` millimetres each. Never raises for a part it cannot shell: the record
    says what was not shelled and why. SHELL-61: run with OpenCASCADE's thread pool held to one thread."""
    with _OneThread():
        unplaced = _RR.get("unplaced") if _rr_on() else None
        if unplaced is not None and unplaced[0] is shape:
            shape, _PLACED[0] = unplaced[1], unplaced[2]        # RE-READ: the same shape as before, placed alike
        else:
            source = shape
            shape, _PLACED[0] = _unplaced(shape)
            if _rr_on():
                _RR.clear()
                _RR["unplaced"] = (source, shape, _PLACED[0])
        _CLOCK_HITS[0] = 0
        try:
            record, surface = _extract_passes(shape, mm_per_unit=mm_per_unit, names=names, budget_s=budget_s,
                                              plates=plates, slivers=slivers)
        finally:
            _PLACED[0] = False
        if _CLOCK_HITS[0]:
            # SHELL CACHE: a clock changed what was made (the machine's speed did): never kept for reuse
            record["clock_limited"] = True
            _RR.pop("stages", None)         # RE-READ: nor its stages
        return record, surface


#: SHELL CACHE: the clock decisions (_clock_decided) of the extraction running, a worker's told here included
_CLOCK_HITS = [0]


#: FORK MAP: a part whose placements could not be taken into its geometry (_unplaced) keeps them; its mid-faces and
#: joins are then made here, one after another, as before (shapes read back from a worker carry copies of the
#: placements, which OpenCASCADE no longer cancels against the originals - the same numbers, written otherwise)
_PLACED = [False]


def _unplaced(shape) -> tuple[object, bool]:
    """FORK MAP: the shape with each body's placement (an assembly's location) taken into its geometry, and whether
    a placement was left. A placement that moves nothing (a STEP product's identity placement) is dropped - exactly
    the same numbers; one that moves is applied to the body's geometry once. Face order is kept; a shape this would
    change otherwise (faces shared by placed bodies) is returned as it was, with True."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.TopAbs import TopAbs_COMPOUND, TopAbs_COMPSOLID, TopAbs_FACE
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS_Compound, TopoDS_Iterator

    def placed(s) -> bool:
        if not s.Location().IsIdentity():
            return True
        if s.ShapeType() not in (TopAbs_COMPOUND, TopAbs_COMPSOLID):
            return False
        it = TopoDS_Iterator(s, False, False)
        while it.More():
            if placed(it.Value()):
                return True
            it.Next()
        return False

    def bare(s):
        if s.ShapeType() in (TopAbs_COMPOUND, TopAbs_COMPSOLID):
            out = TopoDS_Compound()
            b = BRep_Builder()
            b.MakeCompound(out)
            it = TopoDS_Iterator(s, True, True)
            while it.More():
                b.Add(out, bare(it.Value()))
                it.Next()
            return out
        loc = s.Location()
        if loc.IsIdentity():
            return s
        trsf = loc.Transformation()
        flat = s.Located(TopLoc_Location())
        m = [trsf.Value(r, c) for r in (1, 2, 3) for c in (1, 2, 3, 4)]
        if m == [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0]:
            return flat
        return BRepBuilderAPI_Transform(flat, trsf, True).Shape()

    try:
        if not placed(shape):
            return shape, False
        got = bare(shape)
        if _map(got, TopAbs_FACE).Extent() != _map(shape, TopAbs_FACE).Extent():
            return shape, True
        return got, False
    except Exception as exc:  # noqa: BLE001 - read as it is, its placements kept
        logger.info("shell: the part's placements could not be taken into its geometry (%s)", type(exc).__name__)
        return shape, True


#: RE-READ (shell_run: the mesher turned the shell down, and the part is read again without its short plates, then
#: with its slivers kept - a customer part's whole extraction again, about 30 minutes, each time): in the extraction's
#: warm process (warm_extractions, run_warm) every stage the changed setting does not reach is kept from the reading
#: before and used again as it was - the file read, the faces, the surface and its rays, the wall pairs, each face's
#: sizes and widest place, the mid-faces (made again only where a body's plates are now read otherwise), each body's
#: joins before its slivers are dropped (made again for a body whose mid-faces or roles changed) and each mid-face's
#: checks. A stage's answer is the same as made again: plain values are the same numbers, shapes the same shapes. On
#: only in that process (REREAD_ENV, set by run_warm): a long-lived process never holds a part. A reading a clock
#: decided keeps nothing.
REREAD_ENV = "HEXERA_SHELL_REREAD"
#: (the stages kept, for the shape being read: {"key", "shape", "stages": {stage: {key: (reference, answer)}}})
_RR: dict = {}
#: (the file read last, in the warm process: {"key": (path, size, mtime), "shape"})
_READ_ONCE: dict = {}


def _rr_on() -> bool:
    return optional_env("HEXERA_SHELL_REREAD", "") == "1"


def _rr_begin(shape, mm: float, names) -> None:
    """RE-READ: the stages kept are this shape's (the same object), at this scale, with these names - else none."""
    if not _rr_on():
        _RR.clear()
        return
    key = (id(shape), float(mm), tuple(names) if names else None)
    if _RR.get("key") != key or _RR.get("shape") is not shape:
        unplaced = _RR.get("unplaced")
        _RR.clear()
        _RR.update(key=key, shape=shape, stages={})
        if unplaced is not None:
            _RR["unplaced"] = unplaced


def _rr_stage(name: str) -> dict | None:
    """RE-READ: one stage's kept answers (None when nothing is kept)."""
    if not _rr_on() or "stages" not in _RR:
        return None
    return _RR["stages"].setdefault(name, {})


def _rr_map(stage: str, fn, items: list, keys: list, *, refs: list | None = None, copy=None, **kw) -> list:
    """RE-READ: fork_map(fn, items, **kw) for a stage whose answers are plain values (the same numbers wherever they
    are made): the items kept (by `keys`; `refs`: a shape each, the same shape, IsSame) are used again, the others
    made. `copy`: an answer handed out as a copy (the caller may change it)."""
    memo = _rr_stage(stage)
    if memo is None:
        return fork_map(fn, items, **kw)

    def kept(i: int) -> bool:
        got = memo.get(keys[i])
        return got is not None and (refs is None or got[0].IsSame(refs[i]))

    todo = [i for i in range(len(items)) if not kept(i)]
    if todo:
        for i, got in zip(todo, fork_map(fn, [items[i] for i in todo], **kw), strict=True):
            memo[keys[i]] = (None if refs is None else refs[i], got if copy is None else copy(got))
    out = [memo[keys[i]][1] for i in range(len(items))]
    return out if copy is None else [copy(x) for x in out]


def _rr_pair(got: tuple) -> tuple:
    import dataclasses

    pair, facing = got
    return dataclasses.replace(pair, mids=list(pair.mids)), facing


def _rr_state(m) -> dict:
    return {k: (list(v) if isinstance(v, list) else v) for k, v in m.__dict__.items()}


def _read_once(path: str):
    """RE-READ: the file read, once for its re-reads (the same object: every stage kept is that object's)."""
    from meshpipeline.cad.scout import read_cad

    if not _rr_on():
        return read_cad(Path(path))
    st = os.stat(path)
    key = (os.path.realpath(path), st.st_size, st.st_mtime_ns)
    if _READ_ONCE.get("key") != key:
        _READ_ONCE.clear()
        _RR.clear()
        _READ_ONCE.update(key=key, shape=read_cad(Path(path)))
    return _READ_ONCE["shape"]


def _extract_passes(shape, *, mm_per_unit: float, names: list[str] | None = None,
                    budget_s: float | None = None, plates: bool = True, slivers: bool = True) -> tuple[dict, object]:
    """extract()'s work (see there).

    SHELL-23's last guards: a body whose short plates hold under half its metal once joined is read again without
    them (PLATE_BODY_SHARE), and so is one whose short plates or flat flanges leave edges open, which keeps the
    reading with fewer open edges (PLATE_OPEN_GUARD). At most two more passes, inside the same work budget.

    `plates` False (SHELL-26): the whole part is read as before SHELL-23 and SHELL-24 - the shell the mesher makes when
    a mesh of the short plates could not be made."""
    started = time.time()
    keep = {} if slivers else {"slivers": False}       # SHELL-59: slivers kept, said only when asked
    clock = _Clock(budget_s)
    if not plates:
        record, surface = _extract(shape, mm_per_unit=mm_per_unit, names=names, clock=clock, **keep, no_plate={ALL_BODIES: "mesh"})
        record["seconds"] = round(time.time() - started, 2)
        return record, surface
    record, surface = _extract(shape, mm_per_unit=mm_per_unit, names=names, clock=clock, **keep, no_plate={})
    if PLATE_OPEN_GUARD and (EVERY_PLATE or FLAT_TAPER):
        opened = _open_by_body(record)
        low = _low_share(record)
        bad = sorted(b for b in _plate_bodies(record) if opened.get(b, 0) > 0 and b not in low)
        # SHELL-61: the passes are made whenever they are called for, never skipped for the time they might take (a
        # part that needed most of its budget once kept its first reading SILENTLY, so a slower machine made another
        # shell); the work budget's own stop (SHELL-18, OutOfBudget below) is the one guard, and it is said
        if (low or bad) and PLATE_PASS_TIMED:
            spent = time.time() - started
            if clock.left() <= PLATE_PASS_SLACK * spent + JOIN_MIN_S:
                low, bad = {}, []
        if low or bad:
            try:
                why = {**dict.fromkeys(bad, "loose"), **dict.fromkeys(low, "lump")}
                trial = _extract(shape, mm_per_unit=mm_per_unit, names=names, clock=clock, **keep, no_plate=why)
                better = sorted(b for b in bad if _open_by_body(trial[0]).get(b, 0) < opened[b])
                out = sorted(set(low) | set(better))
                if out and better != bad:
                    trial = _extract(shape, mm_per_unit=mm_per_unit, names=names, clock=clock, **keep,
                                     no_plate={b: why[b] for b in out})
                if out:
                    record, surface = trial
                    left = _open_by_body(record)
                    for b in sorted(low):
                        record["notes"].append(
                            f"{b}: its plates would hold only {100 * low[b]:.0f}% of its metal as a shell: it is mostly "
                            "thick, so it is left as it was (SHELL-23).")
                    for b in better:
                        record["notes"].append(
                            f"{b}: its short plates would leave {opened[b]} edge(s) open where they meet its other "
                            f"walls ({left.get(b, 0)} without them), so they are read as thick metal, as before "
                            "(SHELL-23).")
            except OutOfBudget:
                # no time to read it again: the first reading stands, its open edges said
                record["notes"].append("The work budget left no time to read the bodies with open edges again "
                                       "without their short plates (SHELL-23); the first reading stands.")
    record["seconds"] = round(time.time() - started, 2)
    return record, surface


#: SHELL-26: the key of `no_plate` that stands for every body of the part
ALL_BODIES = "*"


def _extract(shape, *, mm_per_unit: float, names: list[str] | None, clock: _Clock,
             no_plate: dict[str, str], slivers: bool = True) -> tuple[dict, object]:
    """One pass of the extraction. `no_plate`: the bodies (by name) read without SHELL-23 and SHELL-24, as before
    those rules, each with why ("lump": its plates hold too little of it; "loose": they do not join)."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.TopAbs import TopAbs_FACE

    from meshpipeline.cad import fea_measure as fm

    started = time.time()
    mm = float(mm_per_unit)
    _rr_begin(shape, mm, names)
    reading = _rr_stage("reading")
    if reading:
        shape, sew_notes, fmap, faces, body_of, solids, names = reading["v"]     # RE-READ
    else:
        # SHELL-15: an IGES file's loose surfaces sewn into solids first
        shape, sew_notes = solidify(shape, mm)
        fmap = _map(shape, TopAbs_FACE)
        faces = _faces(shape)
        body_of, solids = _face_bodies(shape, fmap)
        if names is None:
            if len(solids) > 1:
                from meshpipeline.cad.fea_assembly import global_face_names

                names = global_face_names(shape)
            else:
                names = [f"Face_{k}" for k in range(1, len(faces) + 1)]
        if reading is not None:
            reading["v"] = (shape, sew_notes, fmap, faces, body_of, solids, names)
    body_names = [f"Part_{b + 1}" for b in range(len(solids))] or ["Part_1"]
    if ALL_BODIES in no_plate:
        no_plate = dict.fromkeys(body_names, no_plate[ALL_BODIES])
    notes: list[str] = list(sew_notes)
    rays_kept = _rr_stage("surface")
    if rays_kept:
        surface, kinds, kept_restored, kept_partners = rays_kept["v"]                # RE-READ
        restored: set[tuple[int, int]] = set(kept_restored)
        partners = dict(kept_partners)
    else:
        surface, _f, kinds = fm._brep_surface(shape, mm)
        restored = set()
        partners = sp.ray_partners(surface, restored)
        if rays_kept is not None:
            rays_kept["v"] = (surface, kinds, frozenset(restored), dict(partners))
    body_faces_of = [[k for k in range(len(faces)) if body_of[k] == b] for b in range(len(solids))]
    diag_mm = float(surface.diag)
    lying_floor_mm = sp.LYING_FLOOR_FRACTION * diag_mm

    # SHELL-1: the even wall pairs, confirmed on the exact faces (read from the smaller face)
    pairs: list[sp.Pair] = []
    facing_even: dict[int, bool] = {}        # SHELL-55: a tapered pair that reads even where its faces face

    def read_pair(item) -> tuple[sp.Pair, bool | None]:
        # one pair's reading (FORK MAP: the pairs are read on several cores, each exactly as here)
        (a, b), rays = item
        clock.check("reading the wall pairs")
        small, big = (a, b) if _area(faces[a]) <= _area(faces[b]) else (b, a)
        try:
            ok, t, spread, why = sp.even_wall(faces[small], faces[big], mm)
        except Exception as exc:  # noqa: BLE001 - a pair that cannot be read is no pair
            logger.debug("shell: pair %s/%s could not be read (%s)", names[a], names[b], exc)
            ok, t, spread, why = False, float("nan"), float("nan"), "the faces could not be read"
        if (a, b) in restored and not (math.isfinite(t) and t > lying_floor_mm):
            # SHELL-51: given back by the rays, but on the exact faces they lie on each other: no wall
            ok, why = False, "the faces lie on each other"
        pair = sp.Pair(a=a, b=b, thickness=t, spread=spread, rays=rays, even=ok, why=why)
        facing = None
        # SHELL-9: a wall that is not even but turns little is a TAPERED wall, judged at its thickest point
        if not ok and ("not parallel" in why or "not even" in why):
            try:
                tap, lo, hi, _turn, why_t = sp.tapered_wall(faces[small], faces[big], mm)
            except Exception as exc:  # noqa: BLE001 - no taper read: the pair stays as it was
                logger.debug("shell: taper of %s/%s could not be read (%s)", names[a], names[b], exc)
                tap = False
            if tap:
                pair.tapered, pair.t_min, pair.t_max, pair.thickness = True, lo, hi, hi
                pair.why = f"a tapered wall, {lo:.3g} to {hi:.3g} mm"
                # SHELL-55: read where the two faces face each other, the wall is even (made so below, when the
                # taper's fitted mid-face cannot be made)
                facing = hi <= lo * (1.0 + sp.EVEN_SHARE) and _turn <= sp.PAIR_DEG
        return pair, facing

    readable = [((a, b), rays) for (a, b), rays in partners.items() if body_of[a] == body_of[b] and body_of[a] >= 0]
    for pair, facing in _rr_map("pairs", read_pair, readable, [(a, b, rays) for (a, b), rays in readable],
                                copy=_rr_pair, what="wall pairs"):
        if facing is not None:
            facing_even[len(pairs)] = facing
        pairs.append(pair)

    # SHELL-2b: each even or tapered pair's WALL - the pairs of one thickness whose faces meet (as a sheet, before
    # any mid-face is made) - and that wall's width, its CAD faces taken as one region
    kept_neighbours = _rr_stage("neighbours")
    if kept_neighbours:
        neighbours = kept_neighbours["v"]                                            # RE-READ
    else:
        neighbours = _neighbours(shape, fmap)
        if kept_neighbours is not None:
            kept_neighbours["v"] = neighbours
    wall_width: dict[int, float] = {}
    if WALL_WIDTH:
        for group in sp.sheets(pairs, neighbours, body_of, need_mids=False):
            if len(group) < 2:
                continue
            ks = sorted({k for i in group for k in (pairs[i].a, pairs[i].b)})
            try:
                w = union_width([faces[k] for k in ks])
            except Exception as exc:  # noqa: BLE001 - the pairs are judged one by one, as before
                logger.debug("shell: a wall's width could not be read (%s)", exc)
                continue
            for i in group:
                wall_width[i] = w
    # the mid-faces of every even or tapered pair, and each pair's width and verdict (SHELL-2)
    mids: list[_Mid] = []

    def make_mid(i: int) -> tuple:
        # one pair's mid-faces (FORK MAP: made on several cores, each exactly as here): (the pair as it then reads,
        # its mid-faces or None for none, fitted, thinnest, thickest, mean, flat datum, wall - own units)
        p = pairs[i]
        clock.check("making the mid-faces")
        t_u = p.thickness / mm
        got: list = []
        skins = offset_skins(faces[p.a], faces[p.b])
        small_i, big_i = (p.a, p.b) if _area(faces[p.a]) <= _area(faces[p.b]) else (p.b, p.a)
        fitted, lo_u, hi_u, mean_u = False, t_u, t_u, t_u
        if p.even and skins and big_skins(faces[p.a], faces[p.b]):
            # SHELL-50: two free-form skins: the offset of one, not a Boolean of two surfaces lying on each other
            try:
                got, o_lo, o_hi, o_mean, _why_o = offset_mid(faces[small_i], faces[big_i], t_u, 1e-4 * t_u)
                if got and o_hi > o_lo * (1.0 + WALL_VARIES):
                    # SHELL-50b: big skins that are not each other's exact offset (the wall read across them varies
                    # by over WALL_VARIES): a mid-face like a fitted one - bridged to the mid-faces it continues
                    # (SHELL-10), its wall carried point by point (SHELL-9b)
                    fitted, lo_u, hi_u, mean_u = True, o_lo, o_hi, o_mean
            except Exception as exc:  # noqa: BLE001 - the overlap of the half-offsets is tried, as before
                logger.debug("shell: the offset mid-face of %s/%s failed (%s)", names[p.a], names[p.b], exc)
                got = []
        if p.even and not got:
            try:
                got = mid_faces(faces[p.a], faces[p.b], t_u, 1e-4 * t_u)
            except Exception as exc:  # noqa: BLE001
                logger.debug("shell: the mid-face of %s/%s failed (%s)", names[p.a], names[p.b], exc)
        flat_datum = None
        if not got and p.tapered and FLAT_TAPER and body_names[body_of[p.a]] not in no_plate:
            # SHELL-24: a short tapered plate (a rolled flange) is one flat plate at its mean thickness
            try:
                made = flat_mid(p.a, p.b, faces, kinds, neighbours, 1e-4 * t_u)
            except Exception as exc:  # noqa: BLE001 - the fitted mid-face is tried next, as before
                logger.debug("shell: the flat mid-face of %s/%s failed (%s)", names[p.a], names[p.b], exc)
                made = None
            if made is not None:
                got, lo_u, hi_u, mean_u, flat_datum = made
                p.t_min, p.t_max, p.thickness = lo_u * mm, hi_u * mm, mean_u * mm
                p.why = (f"a tapered plate, {p.t_min:.3g} to {p.t_max:.3g} mm: one flat plate at its mean, "
                         f"{p.thickness:.3g} mm")
        if not got:
            # SHELL-9: a tapered wall, or an even one whose half-offsets do not overlap (a twisted strap): fitted
            small, big = (p.a, p.b) if _area(faces[p.a]) <= _area(faces[p.b]) else (p.b, p.a)
            try:
                # a fitted mid-face lies between its two faces: when both are far narrower than four of its
                # walls, so is it - not fitted at all (17 x 17 midpoints each; a fan housing has hundreds)
                wall_wide = wall_width.get(i, 0.0) >= t_u / fit_width_ratio()
                wide = FIT_WIDTH_SLACK * max(width_of(faces[p.a]), width_of(faces[p.b]))
                if wide < t_u / fit_width_ratio() and not wall_wide:
                    got, why_f = [], "it is narrower than four walls (a local feature of the wall beside it)"
                else:
                    got, lo_u, hi_u, mean_u, why_f = fitted_mid_refined(faces[small], faces[big], t_u, 1e-4 * t_u,
                                                                        wall_wide=wall_wide)
            except Exception as exc:  # noqa: BLE001
                logger.debug("shell: the fitted mid-face of %s/%s failed (%s)", names[p.a], names[p.b], exc)
                got, why_f = [], "the faces could not be read"
            if not got and skins and p.tapered and why_f.startswith(FIT_OFF_MIDDLE):
                # SHELL-50: two free-form skins whose fit missed their beads: the offset of one, read on both
                try:
                    got, lo_u, hi_u, mean_u, why_o = offset_mid(faces[small], faces[big], t_u, 1e-4 * t_u)
                except Exception as exc:  # noqa: BLE001 - the fitted mid-face's reason stands
                    logger.debug("shell: the offset mid-face of %s/%s failed (%s)", names[p.a], names[p.b], exc)
                    got, why_o = [], "the faces could not be read"
                if not got:
                    why_f = f"{why_f}; {why_o}"
            fitted = bool(got)
            if not got and p.tapered and EVEN_WHERE_FACING and facing_even.get(i):
                # SHELL-55: no fitted mid-face, but the wall reads even where its faces face each other: an even
                # wall, made as every even wall is
                t_even = 0.5 * (float(p.t_min or p.thickness) + float(p.t_max or p.thickness))
                try:
                    got = mid_faces(faces[p.a], faces[p.b], t_even / mm, 1e-4 * t_even / mm)
                except Exception as exc:  # noqa: BLE001 - the taper's reason stands
                    logger.debug("shell: the even mid-face of %s/%s failed (%s)", names[p.a], names[p.b], exc)
                    got = []
                if got:
                    p.even, p.tapered, p.thickness = True, False, t_even
                    p.spread = (float(p.t_max or t_even) - float(p.t_min or t_even)) / max(float(p.t_max or t_even), 1e-12)
                    p.why = ""
                    t_u = t_even / mm
            if not got:
                p.why = "the two faces do not overlap" if p.even else f"{p.why}; no mid-surface: {why_f}"
                p.tapered = False
                return p, None, fitted, lo_u, hi_u, mean_u, flat_datum, t_u
            if p.tapered:
                p.t_min, p.t_max, p.thickness = lo_u * mm, hi_u * mm, hi_u * mm
                p.why = f"a tapered wall, {p.t_min:.3g} to {p.t_max:.3g} mm"
        return p, got, fitted, lo_u, hi_u, mean_u, flat_datum, t_u

    walled = [i for i, p in enumerate(pairs) if p.even or p.tapered]
    # RE-READ: the mid-faces are shapes: kept only all together (made again all together when one pair now reads
    # otherwise - a tapered pair of a body whose plates are now read otherwise, SHELL-24)
    kept_mids = _rr_stage("mids")
    mid_key = tuple((i, pairs[i].a, pairs[i].b, bool(pairs[i].tapered and FLAT_TAPER
                                                     and body_names[body_of[pairs[i].a]] in no_plate))
                    for i in walled)
    if kept_mids is None or mid_key not in kept_mids:
        made_mids = fork_map(make_mid, walled, what="mid-faces", n_workers=1 if _PLACED[0] else None)
        if kept_mids is not None:
            import dataclasses

            kept_mids[mid_key] = [(dataclasses.replace(g[0], mids=list(g[0].mids)),
                                   None if g[1] is None else list(g[1]), *g[2:]) for g in made_mids]
    if kept_mids is not None:
        import dataclasses

        made_mids = [(dataclasses.replace(g[0], mids=list(g[0].mids)), None if g[1] is None else list(g[1]), *g[2:])
                     for g in kept_mids[mid_key]]
    for i, (p, got, fitted, lo_u, hi_u, mean_u, flat_datum, t_u) in zip(walled, made_mids, strict=True):
        pairs[i] = p
        if got is None:
            continue
        for f in got:
            p.mids.append(len(mids))
            m = _Mid(len(mids), f, i, body_of[p.a], mean_u if fitted or flat_datum is not None else t_u)
            if fitted:
                m.fitted, m.t_min, m.t_max = True, lo_u, hi_u
            m.flat = flat_datum
            mids.append(m)
    # each face's own width, radius and developed width (the roles below, and SHELL-23's tight rings)
    def face_sizes(k: int) -> tuple:
        # (FORK MAP: read on several cores, each exactly as here)
        f = faces[k]
        try:
            width = strip_width(f) * mm
        except Exception:  # noqa: BLE001
            width = float("inf")
        per = _length(f)
        # a cylinder or cone that closes round its axis is a boss, a pin or a bore - never a fillet, whose arc runs
        # across it: a 6 mm stand-off of radius 3 on a 3 mm wall read as a blend by its developed width
        arc = (float("inf") if kinds[k] in ("cylinder", "cone") and _full_turn(f)
               else 2.0 * _area(f) / per * mm if per > 0 else float("inf"))
        return width, arc, None if kinds[k] == "plane" else fm.face_radius(f, mm)

    sizes = _rr_map("sizes", face_sizes, list(range(len(faces))), list(range(len(faces))), what="face sizes")
    widths = [s[0] for s in sizes]
    arcs = [s[1] for s in sizes]
    radii = [s[2] for s in sizes]

    def tight(pr: sp.Pair) -> bool:
        # SHELL-23: a wall round a radius under PLATE_CURVE_WALLS of its thickness (read at its middle)
        rr = [r for r in (radii[pr.a], radii[pr.b]) if r is not None]
        return bool(rr) and min(rr) + 0.5 * pr.thickness < PLATE_CURVE_WALLS * pr.thickness

    # SHELL-2: shell or solid, sheet by sheet
    plate_width: dict[int, float] = {}       # each judged pair's sheet width on its own mid-faces, mm (SHELL-23)
    plate_fail: dict[int, str] = {}          # ... and why it is no plate, when it is none
    short_walls: list[dict] = []             # the sheets that are a shell by SHELL-23 alone: the advice
    thick_sheets: list[tuple] = []           # the sheets that are not thin: (wall, sheet, pairs, size, own width)
    for s_i, group in enumerate(sp.sheets(pairs, neighbours, body_of)):
        sheet_faces = [mids[k].face for i in group for k in pairs[i].mids]
        size = math.sqrt(sum(_area(f) for f in sheet_faces)) * mm
        width = width_of(_compound(sheet_faces)) * mm
        own_width = width
        if WALL_WIDTH and len(group) > 1:
            # SHELL-2b: its mid-faces do not share edges, so their outlines add up; the CAD faces as one region do
            try:
                ks = sorted({k for i in group for k in (pairs[i].a, pairs[i].b)})
                width = max(width, union_width([faces[k] for k in ks]) * mm)
            except Exception:  # noqa: BLE001 - the mid-faces' width stands
                pass
        t = max(pairs[i].thickness for i in group)
        shell = t <= sp.SHELL_RATIO * size and t <= sp.SHELL_WIDTH_RATIO * width
        if shell and THIN_WIDEST:
            # SHELL-65: wide by its outline, and wide somewhere in its metal too (a lip ring is as wide as its bar)
            clock.check("reading the walls")
            shell = wide_somewhere(sheet_faces, t / sp.PLATE_WIDTH_RATIO / mm)
        if not shell:
            thick_sheets.append((t, s_i, group, size, own_width, sheet_faces, width))
        for i in group:
            plate_width[i] = own_width
            pairs[i].sheet, pairs[i].size, pairs[i].width, pairs[i].shell = s_i, size, width, shell
    if WALL_REGIONS:
        # SHELL-19, before SHELL-23 below: a step of a wall whose thickness changes is judged against its whole
        # wall first (a body with no shell sheet of its own); SHELL-23 then reads only the sheets still not shells
        _wall_regions(pairs, mids, faces, neighbours, body_of, mm)
    # SHELL-8: a lap (two shell plates stacked and fused) is shelled with the plates it is made of
    for i in sp.laps(pairs):
        pairs[i].shell = True
        pairs[i].why = "a lap: two shell plates stacked, shelled with them"
    if HOLLOW_ACROSS:
        # SHELL-64: a thin pair read across a hollow section (a tube's top and bottom faces) is no wall
        hollow_metal: dict[int, _Solid] = {}

        def _hollow_metal(pr: sp.Pair) -> _Solid:
            b = body_of[pr.a]
            if b not in hollow_metal:
                t_b = min(q.thickness for q in pairs if q.shell and body_of[q.a] == b)
                hollow_metal[b] = _Solid(solids[b], 1e-3 * t_b / mm, wall=t_b / mm,
                                         quick=quick_triangles(surface, body_faces_of[b], t_b) <= QUICK_MAX_TRIANGLES)
            clock.check("reading the walls")
            return hollow_metal[b]

        across_hollow(pairs, mids, _hollow_metal)
    # SHELL-23: a sheet that is not thin is still a shell when it is plate-like - wide against its wall, not a thick
    # ring, its middle in the metal, and no pad on a thinner wall. Thinnest first: a pad is told by the wall under it
    if EVERY_PLATE:
        metal: dict[int, _Solid] = {}
        wall_of: dict[int, float] = {}       # each face's thinnest shell wall so far, mm
        for pr in pairs:
            if pr.shell:
                for k in (pr.a, pr.b):
                    wall_of[k] = min(wall_of.get(k, math.inf), pr.thickness)
        admitted: dict[int, list[int]] = {}          # per body, the pairs SHELL-23 made shell
        rows_of: dict[int, list[dict]] = {}
        # each face's widest place, read ahead on several cores for the sheets that will ask for it (FORK MAP; a
        # face asked for and not read ahead is read where it is asked for, as before)
        ahead: list = []
        for t, _s, group, _z, own_width, sheet_faces, _w in thick_sheets:
            left = [i for i in group if not pairs[i].shell]
            if (not left or body_names[body_of[pairs[left[0]].a]] in no_plate
                    or t > sp.PLATE_WIDTH_RATIO * own_width * (1.0 + 1e-9)):
                continue
            sides = [k for i in left for k in (pairs[i].a, pairs[i].b)]
            ahead += list(sheet_faces) + [faces[k] for k in sorted({k for k in sides if sides.count(k) > 1})]

        def widest_of(f) -> tuple[bool, float | str]:
            try:
                return True, inscribed_width(f)
            except Exception as exc:  # noqa: BLE001 - raised again where it is asked for
                return False, f"{type(exc).__name__}: {exc}"

        read_ahead = {id(f): got for f, got in zip(ahead, _rr_map("widest", widest_of, ahead, [hash(f) for f in ahead],
                                                                  refs=ahead, what="widest places"),
                                                   strict=True)}

        def widest_place(f) -> float:
            # the read-ahead answer, else read here
            got = read_ahead.get(id(f))
            if got is None:
                return inscribed_width(f)
            if not got[0]:
                raise ValueError(got[1])
            return got[1]

        for t, s_i, group, size, own_width, sheet_faces, cad_width in sorted(thick_sheets, key=lambda x: (x[0], x[1])):
            group = [i for i in group if not pairs[i].shell]
            if not group:
                continue
            if body_names[body_of[pairs[group[0]].a]] in no_plate:
                # read as before SHELL-23; a wall of it that is wide enough says why it is no shell all the same
                if t <= sp.PLATE_WIDTH_RATIO * own_width * (1.0 + 1e-9):
                    for i in group:
                        plate_fail[i] = no_plate[body_names[body_of[pairs[i].a]]]
                continue
            if t <= sp.PLATE_WIDTH_RATIO * own_width * (1.0 + 1e-9):
                # wide by its outline: and at its widest place? (a flange ring is as wide as its metal, not its hole)
                clock.check("reading the plates")
                try:
                    widest = max(widest_place(f) for f in sheet_faces) * mm
                    # a plate split by a wall standing on it (a beam's flange, its two halves either side of the
                    # web) is as wide as the face its pairs share, read with its CAD faces as one region (SHELL-2b)
                    sides = [k for i in group for k in (pairs[i].a, pairs[i].b)]
                    shared = sorted({k for k in sides if sides.count(k) > 1})
                    if shared:
                        widest = max(widest, min(cad_width, max(widest_place(faces[k]) for k in shared) * mm))
                    own_width = min(own_width, widest)
                except Exception as exc:  # noqa: BLE001 - the outline's width stands
                    logger.debug("shell: a sheet's widest place could not be read (%s)", exc)
                for i in group:
                    plate_width[i] = own_width
            area_all = sum(_area(mids[k].face) for i in group for k in pairs[i].mids)
            area_flat = sum(_area(mids[k].face) for i in group for k in pairs[i].mids if not tight(pairs[i]))
            why = ("narrow" if t > sp.PLATE_WIDTH_RATIO * own_width * (1.0 + 1e-9)
                   else "ring" if area_flat < PLATE_FLAT_SHARE * area_all else "")
            plate: list[int] = []
            for i in group:
                if why:
                    plate_fail[i] = why
                    continue
                pr = pairs[i]
                b = body_of[pr.a]
                if b not in metal:
                    metal[b] = _Solid(solids[b], 1e-3 * t / mm, wall=t / mm,
                                      quick=quick_triangles(surface, body_faces_of[b], t) <= QUICK_MAX_TRIANGLES)
                clock.check("reading the plates")
                faces_i = [mids[k].face for k in pr.mids]
                area_i = sum(_area(f) for f in faces_i)
                in_metal = sum(_area(f) * metal_share(f, metal[b]) for f in faces_i)
                if not (area_i > 0 and in_metal >= PLATE_METAL_SHARE * area_i):
                    plate_fail[i] = "gap"
                    pr.why = "the two faces look at each other across a gap, not across metal"
                elif any(wall_of.get(k, math.inf) * PAD_STEP_WALLS < pr.thickness * (1.0 - sp.EVEN_SHARE)
                         for k in (pr.a, pr.b)):
                    # a face of it is a side of a thinner shell wall: a pad, a boss or a land standing on that wall
                    plate_fail[i] = "pad"
                    pr.why = "a pad on a thinner wall: thicker metal standing on a plate, not a plate of its own"
                else:
                    plate.append(i)
            for i in plate:
                pairs[i].shell = True
                for k in (pairs[i].a, pairs[i].b):
                    wall_of[k] = min(wall_of.get(k, math.inf), pairs[i].thickness)
            if plate:
                b = body_of[pairs[plate[0]].a]
                admitted.setdefault(b, []).extend(plate)
                rows_of.setdefault(b, []).append(
                    {"body": body_names[b], "sheet": f"S{s_i + 1}", "thickness_mm": _r(t), "span_mm": _r(size),
                     "width_mm": _r(own_width), "span_walls": round(size / t, 1),
                     "width_walls": round(own_width / t, 1)})
        # ... and the body must then be mostly plate (PLATE_BODY_SHARE): else its plates are a scrap of a lump, and
        # the body is left as it was
        for b in sorted(admitted):
            plate_metal = sum(_area(mids[k].face) * mids[k].t for pr in pairs if pr.shell and body_of[pr.a] == b
                              for k in pr.mids)
            vol = _volume(solids[b])
            if vol > 0 and plate_metal >= PLATE_BODY_QUICK * vol:
                short_walls.extend(rows_of[b])
                continue
            for i in admitted[b]:
                pairs[i].shell = False
                plate_fail[i] = "lump"
                pairs[i].why = (f"a plate, but the part's plates hold only "
                                f"{100 * plate_metal / vol if vol > 0 else 0:.0f}% of its metal: "
                                "the part is mostly thick, so it is left solid")

    # SHELL-2: every face's role
    roles = sp.face_roles(names, pairs, kinds=kinds, widths=widths, radii=radii, neighbours=neighbours,
                          arcs=arcs)
    for k, row in enumerate(roles):
        row["body"] = body_names[body_of[k]] if body_of[k] >= 0 else None

    # the body verdicts
    bodies = []
    shell_bodies: set[int] = set()
    for b, sol in enumerate(solids):
        ks = [k for k in range(len(faces)) if body_of[k] == b]
        area = sum(_area(faces[k]) for k in ks) * mm * mm
        shellish = [k for k in ks if roles[k]["role"] in (sp.PAIRED, sp.RIM, sp.BLEND)]
        solid_faces = [k for k in ks if roles[k]["role"] in (sp.SOLID, sp.THICK)]
        has_shell = any(roles[k]["role"] == sp.PAIRED for k in ks)
        share = sum(_area(faces[k]) for k in shellish) * mm * mm / area if area > 0 else 0.0
        if has_shell and not solid_faces:
            verdict, why = "shell", "every wall is a plate or a thin wall"
            shell_bodies.add(b)
        elif has_shell:
            verdict, why = "mixed", "plates or thin walls, and thick regions"
        else:
            verdict, why = "solid", NO_PLATE
        closest = _closest_wall(pairs, body_of, b, plate_width, plate_fail) if verdict == "solid" else None
        if verdict == "solid":
            why = f"{why}: {_solid_words(closest)}"
        row = {"body": body_names[b], "verdict": verdict, "why": why, "area_mm2": _r(area),
               "volume_mm3": _r(_volume(sol) * mm ** 3), "shell_area_share": _r(share)}
        if closest is not None:
            row["closest_wall"] = closest
        if verdict == "mixed":
            row["solid_regions"] = [{"faces": [names[k] for k in reg],
                                     "area_mm2": _r(sum(_area(faces[k]) for k in reg) * mm * mm)}
                                    for reg in _regions(solid_faces, neighbours)]
        bodies.append(row)

    # SHELL-3 / SHELL-4: extend and sew the shell mid-faces of every shell or mixed body
    from OCP.TopTools import TopTools_IndexedMapOfShape

    surface_faces: list = []
    surface_owner: list[int] = []
    seen = TopTools_IndexedMapOfShape()
    sewn_rows = []

    def join_one(b: int) -> dict:
        # ONE BODY'S JOINS (FORK MAP: the bodies are joined on several cores at once, each exactly as here): its sewn
        # faces, census and notes, and its mid-faces as the joins left them
        sol = solids[b]
        mine = [m for m in mids if m.body == b and pairs[m.pair].shell]
        notes: list[str] = []                   # this body's notes (put after the part's, in body order, below)
        _CLOCK_SEEN[0] = []
        mid_refs = [m.face for m in mine]       # (RE-READ: the mid-faces as made, before the joins change them)
        mid_ids = [(m.k, m.pair, hash(m.face), m.t, m.fitted, m.flat) for m in mine]
        # SHELL-18c: no check here - out of budget while joining, a body keeps its straight join (no general join is
        # started, below) instead of the whole part being thrown back solid
        t_min = min(m.t for m in mine)
        fuzzy = min(max(SEW_SHARE * t_min, SEW_TOL_FACTOR * max(_max_tol(m.original) for m in mine)),
                    SEW_SHARE_MAX * t_min)
        quick = quick_triangles(surface, body_faces_of[b], t_min * mm) <= QUICK_MAX_TRIANGLES
        solid = _Solid(sol, 1e-3 * t_min, wall=t_min, quick=quick)
        body_faces = [faces[k] for k in range(len(faces)) if body_of[k] == b]
        t_max = max(pairs[i].thickness for i in range(len(pairs))
                    if (pairs[i].even or pairs[i].tapered) and body_of[pairs[i].a] == b and pairs[i].shell) / mm
        snap_steps(mine, solid)
        for m in mine:
            g = remade_offset(m.original, OFFSET_REMAKE_SHARE * m.t)
            if g is not None:
                m.original = m.face = g
                m.box = m.face_box = _box(g)
                m.remade = True
        thick_k = {k for k in range(len(faces)) if body_of[k] == b and roles[k]["role"] in (sp.SOLID, sp.THICK)}
        # SHELL-6b: a blend that rounds into a thick region is that region's side (a pad whose foot is all fillet
        # and round, no flat side: the plate's edge lies past the fillet, further than the plain test reaches;
        # a power-supply bracket's pad, fresh fr003, 4 edges)
        round_k = {k for k in range(len(faces)) if body_of[k] == b and roles[k]["role"] == sp.BLEND
                   and neighbours[k] & thick_k}
        thick_faces = [faces[k] for k in sorted(thick_k)]
        thick_rounds = [faces[k] for k in sorted(round_k)]
        # SHELL-6b: and the walls of its thick pairs (an edge whose material past it is a thick wall - a plate
        # running onto a pad, the edge inside the pad's slab - meets that solid region)
        thick_walls = []
        for pr in pairs:
            if pr.shell or body_of[pr.a] != b or not ({pr.a, pr.b} & thick_k) or not (pr.even or pr.tapered):
                continue
            lo_a, hi_a = _box(faces[pr.a])
            lo_b, hi_b = _box(faces[pr.b])
            thick_walls.append((faces[pr.a], faces[pr.b], pr.thickness / mm,
                                (np.minimum(lo_a, lo_b), np.maximum(hi_a, hi_b))))

        def census_of(fused, images, mine=mine, solid=solid, thick_faces=thick_faces, thick_walls=thick_walls,
                      thick_rounds=thick_rounds, mixed=bodies[b]["verdict"] == "mixed", past=False):
            fmap_f = _map(fused, TopAbs_FACE)
            owner_t = {}
            for m, imgs in zip(mine, images, strict=True):
                for f in imgs:
                    k = fmap_f.FindIndex(f)
                    if k > 0:
                        owner_t[k] = m.t
            return edge_census(fused, owner_t, solid, scale=mm, thick_faces=thick_faces, thick_walls=thick_walls,
                               thick_rounds=thick_rounds, mixed=mixed, past=past)

        # SHELL-3, BOTH JOINS, THE BETTER KEPT: the straight-edge extension (plane to plane: T, L, box, the bent and
        # slotted sheets of the corpus) and the general join (grow, cut, keep: any surfaces - a tube on a plate,
        # a cylinder into a cone, a relief-cut flange). The one leaving fewer open edges is kept; on a tie, the
        # straight one. Deterministic: each is.
        # RE-READ: this body's joins before its slivers are dropped, kept when its mid-faces (the same shapes), their
        # pairs' walls and its faces' roles are as they were: the joins are made from nothing else
        kept_joins = _rr_stage("joins")
        join_key = (b, tuple(mid_ids), tuple(sorted(no_plate.items())),
                    tuple(roles[k]["role"] for k in range(len(faces)) if body_of[k] == b))
        pre = kept_joins.get(join_key) if kept_joins is not None else None
        if pre is not None and all(x.IsSame(y) for x, y in zip(pre[0], mid_refs, strict=True)):
            fused, images, census, method, pre_notes, pre_state, _FUSE_FAILED[0] = pre[1]
            census = dict(census)
            notes.extend(pre_notes)
            for m, st in zip(mine, pre_state, strict=True):
                m.__dict__.update({k: (list(v) if isinstance(v, list) else v) for k, v in st.items()})
        else:
            notes_before = len(notes)
            _FUSE_FAILED[0] = False
            straight = _join_straight(mine, solid, fuzzy, notes, body_names[b])
            census = census_of(*straight)
            chosen, method, ext_straight = straight, "straight", [list(m.extended) for m in mine]
            # JOIN_CLOSE_FIRST (candidate, measured on the board before it is turned on): the straight join's closing passes
            # are made first, and a straight join they leave with nothing unjoined is kept without a general join
            closed_first = None          # the straight join closed by its passes in a child (JOIN_CLOSE_FIRST)
            clean = False
            if JOIN_CLOSE_FIRST and _unjoined(census):
                got_first = _closed_first(straight, census, mine, solid, fuzzy, mm=mm, census_of=census_of,
                                          body=body_names[b], t_min=t_min, clock=clock,
                                          verdict=bodies[b]["verdict"], volume=_volume(sol))
                if got_first is not None:
                    closed_first, clean = got_first
            if _unjoined(census) and not clean:
                for m in mine:
                    m.extended = []
                # the general join, and - when a mid-face is an offset surface, re-made as a B-spline to be grown past its
                # own ends - the same without that re-making: the better of the two is kept, as between the joins
                from OCP.BRep import BRep_Tool
                from OCP.Geom import Geom_OffsetSurface

                offsets = any(m.remade or isinstance(BRep_Tool.Surface_s(m.original), Geom_OffsetSurface) for m in mine)
                # a free-form mid-face's grown patch goes in alone (a twisted strap's wall was there twice with both),
                # and also with the mid-face beside it, as alone can leave a re-made offset wall's junctions open that
                # both close (a cyclone): the one leaving fewer open edges is kept, on a tie the alone one
                free = any(isinstance(BRep_Tool.Surface_s(m.original), FREE_FORM) for m in mine)
                core = sum(_area(m.true_face) for m in mine)
                ext_general: list = []
                stopped = ""
                wide_remake: set = set()
                for remake, alone in [(r, a) for r in ((True, False) if offsets else (True,))
                                      for a in ((True, False) if free else (True,))]:
                    if method == "general" and _unjoined(census) == 0:
                        break
                    if stopped:
                        # SHELL-63: a general join whose fuse failed is not tried again another way
                        notes.append(f"{body_names[b]}: the general join was not tried another way: {stopped} (SHELL-63).")
                        break
                    if remake in wide_remake:
                        # SHELL-63: a way turned down by a check is not tried again with the same walls (re-made offsets or
                        # not); the other walls are (a hat rail's third way, offsets not re-made, was kept)
                        notes.append(f"{body_names[b]}: the general join was not tried again with the same walls: a way "
                                     "with them was turned down (SHELL-63).")
                        continue
                    # a variant joins differently only near the walls it treats differently: with the mid-faces in
                    # beside their patches, the free-form walls; without the re-making, the offset walls. It is tried
                    # only when an open edge left is within a grown patch's reach of such a wall - measured to the
                    # wall itself, its box first (a fan housing's free-form wall spans the whole body, so its box
                    # held every open edge: 3 joins of 1 to 2 minutes each, none closing an edge)
                    if not (remake and alone):
                        reach = 0.5 * t_max + GROW_WALLS * max(m.t for m in mine)
                        listed = census["open_edges"] <= len(_open_points(census))
                        walls = [m for m in mine
                                 if (alone or isinstance(BRep_Tool.Surface_s(m.original), FREE_FORM))
                                 and (remake or m.remade or isinstance(BRep_Tool.Surface_s(m.original), Geom_OffsetSurface))]
                        if listed and not any(_near_box(q, m.box, reach) and _dist(_vertex(q), m.original) <= reach
                                              for q in (np.asarray(x, float) / mm for x in _open_points(census))
                                              for m in walls):
                            continue
                    deadline = JOIN_DEADLINE_S
                    if JOIN_TIMED:
                        left = clock.left() - JOIN_RESERVE_S
                        if left < JOIN_MIN_S:
                            notes.append(f"{body_names[b]}: the work budget ({clock.budget:.0f} s) left no time for the "
                                         "general join; the straight join stands (SHELL-18).")
                            break
                        deadline = min(JOIN_DEADLINE_S, left)
                    for m in mine:
                        m.extended = []
                    try:
                        general = _join_general_bounded(mine, body_faces, solid, t_max=t_max, fuzzy=fuzzy, remake=remake,
                                                        patch_alone=alone, deadline_s=deadline,
                                                        tol_cap=JOIN_TOL_WALLS * t_min if JOIN_EARLY_TOL else None)
                        census_g = census_of(*general)
                    except TimeoutError as exc:
                        notes.append(f"{body_names[b]}: {exc} (SHELL-11); the joins already made stand.")
                        _clock_decided("the general join was stopped; the joins already made stand", body=body_names[b],
                                       limit_s=deadline)
                        break
                    except Exception as exc:  # noqa: BLE001 - the straight join stands
                        logger.debug("shell: the general join failed on %s (%s)", body_names[b], exc)
                        wide_tol = _join_tolerance(exc)
                        if wide_tol is not None:
                            # SHELL-63: stopped after its fuse, before its re-sew - what SHELL-12 would have turned down
                            notes.append(f"{body_names[b]}: a general join left a tolerance of {wide_tol * mm:.3g} mm (over "
                                         f"{JOIN_TOL_WALLS:g} of the thinnest wall) and was not used (SHELL-12).")
                            if JOIN_STOP_AFTER:
                                wide_remake.add(remake)
                            continue
                        # SHELL-61: never silent - a join that could not be made (its process died, OCC raised) is said
                        notes.append(f"{body_names[b]}: a general join could not be made ({_join_failure(exc)}); the "
                                     "joins already made stand (SHELL-11).")
                        stopped = stopped or ("a way could not be made" if JOIN_STOP_AFTER else "")
                        continue
                    # a join must keep every mid-face whole: one that dropped mid-faces (a cyclone funnel's whole
                    # surface once came back empty, and so with no open edge) is no join
                    kept = sum(_area(f) for imgs in general[1] for f in imgs)
                    turned_down = True
                    if kept < (1.0 - JOIN_KEEP_SHARE) * core:
                        notes.append(f"{body_names[b]}: a general join lost {100 * (1 - kept / core):.0f}% of the "
                                     "mid-faces' area and was not used.")
                    elif _max_tol(general[0]) > JOIN_TOL_WALLS * t_min:
                        notes.append(f"{body_names[b]}: a general join left a tolerance of {_max_tol(general[0]) * mm:.3g} "
                                     f"mm (over {JOIN_TOL_WALLS:g} of the thinnest wall) and was not used (SHELL-12).")
                    elif JOIN_SOUND and unsound_faces(general[1]):
                        notes.append(f"{body_names[b]}: a general join left {unsound_faces(general[1])} face(s) whose "
                                     "boundary does not close and was not used (SHELL-31).")
                    elif JOIN_METAL_MAX and bodies[b]["verdict"] == "shell" and _overfilled(general[1], straight[1], mine,
                                                                                       _volume(sol)):
                        # SHELL-17: a join must not hold more metal than the part has: its sewn faces times their walls
                        # over JOIN_METAL_MAX of the body's volume, and JOIN_METAL_ADDED of it more than the straight join
                        # holds, kept grown pieces that are no wall (a ring frame on a curved skin held 5.8 times the
                        # metal; a saddle 1.27 - gmsh then could not close their loops)
                        notes.append(f"{body_names[b]}: a general join held more metal than the body has and was not "
                                     "used (SHELL-17).")
                    elif _unjoined(census_g) < _unjoined(census):
                        chosen, method, census = general, "general", census_g
                        ext_general = [list(m.extended) for m in mine]
                        turned_down = False
                    else:
                        turned_down = False
                    if turned_down and JOIN_STOP_AFTER:
                        wide_remake.add(remake)
                if method == "general":
                    for m, ext in zip(mine, ext_general, strict=True):
                        m.extended = ext
                if method == "straight":
                    for m, ext in zip(mine, ext_straight, strict=True):
                        m.extended = ext
            fused, images = chosen
            if method == "general":
                _FUSE_FAILED[0] = False         # SHELL-34's shortcut is for the straight join's surface only
            if closed_first is not None and method == "straight":
                # JOIN_CLOSE_FIRST: the straight join closed by its passes in a child, read back here - kept clean without
                # a general join, or kept because no general join beat it: its passes are not made again
                fused, images, census, first_notes, ext = closed_first
                notes.extend(first_notes)
                for m, e in zip(mine, ext, strict=True):
                    m.extended = list(e)
            else:
                # SHELL-35: the passes that close what the joins left open, square corners first
                fused, images, census = _closing_passes(fused, images, census, mine, solid, fuzzy, mm=mm,
                                                        census_of=census_of, notes=notes, body=body_names[b], t_min=t_min,
                                                        clock=clock)
            if kept_joins is not None:
                kept_joins[join_key] = (mid_refs, (fused, images, dict(census), method, notes[notes_before:],
                                                   [_rr_state(m) for m in mine], _FUSE_FAILED[0]))
        if SLIVERS and slivers:
            try:
                cut = drop_slivers(fused, images, [m.t for m in mine])
            except Exception as exc:  # noqa: BLE001 - the join stands as made
                logger.debug("shell: the slivers of %s could not be dropped (%s)", body_names[b], exc)
                cut = (fused, images, 0)
            if cut[2]:
                census_s = census_of(cut[0], cut[1])
                if census_s["open_edges"] <= census["open_edges"] and _max_tol(cut[0]) <= JOIN_TOL_WALLS * t_min:
                    fused, images, census = cut[0], cut[1], census_s
                    notes.append(f"{body_names[b]}: {cut[2]} sliver face(s) under a tenth of a wall wide dropped and "
                                 "their neighbours sewn across them (SHELL-16).")
        if PAST_EDGE and census["open_edges"]:
            # SHELL-21, LAST: the joins, SHELL-13 and SHELL-22 above saw every edge with metal past it as open, as
            # they always did (so a part they close is made exactly as before). Only the edges still open now are
            # read for what lies past them: a wall to meet (open), the wall's own end, a thick region.
            census = census_of(fused, images, past=True)
        census["body"] = body_names[b]
        census["join"] = method
        census.pop(OPEN_ALL_KEY, None)
        seen_clock, _CLOCK_SEEN[0] = _CLOCK_SEEN[0], None
        return {"census": census, "images": images, "notes": notes, "mids": [dict(m.__dict__) for m in mine],
                "clock": seen_clock or [], "pid": os.getpid()}

    joined_bodies = []
    for b in range(len(solids)):
        if any(m.body == b and pairs[m.pair].shell for m in mids):
            joined_bodies.append(b)
    # BODY BY BODY AT THE BUDGET'S END: the bodies still joining when the work budget runs out are given back
    # unshelled, and every body joined by then keeps its shell (one body alone runs as before: the part is it)
    join_by = (clock.started + clock.budget if clock.budget > 0 and len(joined_bodies) > 1 and not _PLACED[0]
               else None)
    late_bodies: list[int] = []
    for b, got in zip(joined_bodies, fork_map(join_one, joined_bodies, what="bodies", min_items=2,
                                              worker_mb=JOIN_WORKER_MB, n_workers=1 if _PLACED[0] else None,
                                              deadline=join_by),
                      strict=True):
        if got is LATE:
            late_bodies.append(b)
            continue
        mine = [m for m in mids if m.body == b and pairs[m.pair].shell]
        # its mid-faces as the joins left them (handed back with the images: the same shapes), wherever it was joined
        for m, state in zip(mine, got["mids"], strict=True):
            m.__dict__.update(state)
        if got["pid"] != os.getpid():
            # joined in a child: what its clocks decided, said here
            for decision, facts in got["clock"]:
                _clock_decided(decision, **facts)
        notes.extend(got["notes"])
        sewn_rows.append(got["census"])
        for m, imgs in zip(mine, got["images"], strict=True):
            for f in imgs:
                # a face once only: a join can hand back one face twice, turned both ways (sh0011's cyclone),
                # and the surface written would hold fewer faces than the record names
                if seen.Contains(f):
                    continue
                seen.Add(f)
                surface_faces.append(f)
                surface_owner.append(m.k)
    if late_bodies:
        minutes = clock.budget / 60.0
        for b in late_bodies:
            for pr in pairs:
                if pr.shell and body_of[pr.a] == b:
                    pr.shell, pr.why = False, OUT_OF_TIME_WHY.format(m=minutes)
            bodies[b].update(verdict="solid", why=OUT_OF_TIME_WHY.format(m=minutes), out_of_time=True)
            bodies[b].pop("solid_regions", None)
            shell_bodies.discard(b)
        late_names = [body_names[b] for b in late_bodies]
        notes.append(out_of_time_words(late_names, sum(1 for r in bodies if r["verdict"] in ("shell", "mixed")),
                                       minutes))
        _clock_decided("bodies still joining at the end of the work budget were given back unshelled",
                       bodies=len(late_bodies), budget_s=clock.budget)

    # SHELL-5: the checks
    mid_rows = []
    worst_rel = 0.0

    def read_mid(k: int) -> tuple:
        # each mid-face's fidelity and wall samples (FORK MAP: read on several cores, each exactly as here)
        m = mids[k]
        p = pairs[m.pair]
        if m.fitted:
            # SHELL-9: as far from one face as from the other, within FIDELITY_SHARE of the wall there
            err, rel, npts, _lo, _hi = fitted_fidelity(m.true_face, faces[p.a], faces[p.b])
        elif m.flat is not None:
            # SHELL-24: half its (mean) wall inside its datum face, everywhere
            err, npts = flat_fidelity(m.true_face, faces[m.flat], m.t)
            rel = err / m.t if m.t > 0 else 0.0
        else:
            err, npts = fidelity(m.true_face, faces[p.a], faces[p.b], m.t)
            rel = err / m.t if m.t > 0 else 0.0
        # SHELL-9b: a fitted mid-face's wall where it varies, read at points over it (for the mesh's nodes)
        samples = []
        if m.fitted and m.t_max > m.t_min * (1.0 + WALL_VARIES):
            samples = [[_r(c * mm) for c in row] for row in wall_samples(m.true_face, faces[p.a], faces[p.b])]
        return err, rel, npts, samples

    check_keys = [(hash(m.true_face), pairs[m.pair].a, pairs[m.pair].b, m.t, m.fitted, m.flat, m.t_min, m.t_max)
                  for m in mids]
    for m, (err, rel, npts, samples) in zip(mids, _rr_map("checks", read_mid, list(range(len(mids))), check_keys,
                                                          refs=[m.true_face for m in mids],
                                                          what="mid-face checks"),
                                            strict=True):
        p = pairs[m.pair]
        worst_rel = max(worst_rel, rel)
        t_lo, t_hi = p.span()
        flat_true = m.flat is not None and FLAT_TAPER_WALL == "true" and t_hi > t_lo * (1.0 + WALL_VARIES)
        if m.flat is not None and flat_true:
            # (read on the sewn face's own place: the flat plate as joined runs past the smaller face's end)
            other = p.b if m.flat == p.a else p.a
            samples = [[_r(c * mm) for c in row]
                       for f in ([m.face] if m.face is not None else [m.true_face])
                       for row in flat_wall_samples(f, faces[m.flat], faces[other], t_lo / mm, t_hi / mm)]
        mid_rows.append({"id": f"Mid_{m.k + 1}", "pair": f"P{m.pair + 1}", "body": body_names[m.body],
                         "faces": [names[p.a], names[p.b]], "thickness_mm": _r(p.thickness),
                         **({"fitted": True, "thickness_range_mm": [_r(m.t_min * mm), _r(m.t_max * mm)],
                             "thickness_mean_mm": _r(m.t * mm)} if m.fitted else {}),
                         **({"flat": True, "datum": names[m.flat],
                             "taper_mm": [_r(t_lo), _r(t_hi)]} if m.flat is not None else {}),
                         **({"thickness_range_mm": [_r(t_lo), _r(t_hi)]} if flat_true else {}),
                         "shell": bool(p.shell), "area_mm2": _r(_area(m.true_face) * mm * mm),
                         **({"offset_mm": _r(m.offset * mm),
                             "offset_normal": [_r(c) for c in m.offset_normal]} if m.offset else {}),
                         **({"wall_samples_mm": samples} if samples else {}),
                         "kind": fm._kind_word(BRepAdaptor_Surface(m.true_face if m.remade else m.original,
                                                                   True).GetType()),
                         "extended": [{"to": None if e["to"] is None else f"Mid_{e['to'] + 1}",
                                       **({"by_mm": _r(e["by"] * mm)} if "by" in e else {}),
                                       **({"area_mm2": _r(e["area"] * mm * mm)} if "area" in e else {})}
                                      for e in m.extended],
                         "fidelity": {"max_error_mm": _r(err * mm), "points": npts}})
    # the volume the sewn surface holds: each sewn face (a mid-face as extended to its junctions) times its wall -
    # a short-legged angle's corner is a quarter of its metal, and the mid-faces alone left it out
    held = [0.0] * len(solids)
    for f, k in zip(surface_faces, surface_owner, strict=True):
        held[mids[k].body] += _area(f) * mids[k].t
    for row, b in zip(bodies, range(len(solids)), strict=True):
        if held[b] > 0 and row["volume_mm3"]:
            row["mid_volume_ratio"] = _r(held[b] * mm ** 3 / row["volume_mm3"])
    open_edges = sum(c["open_edges"] for c in sewn_rows)
    accounted = all(roles[k]["role"] in (sp.PAIRED, sp.RIM, sp.BLEND)
                    for k in range(len(faces)) if body_of[k] in shell_bodies)
    vol_ok = all(VOLUME_BAND[0] <= r.get("mid_volume_ratio", 1.0) <= VOLUME_BAND[1]
                 for r in bodies if r["verdict"] == "shell")
    checks = {"fidelity": worst_rel <= FIDELITY_SHARE, "connected": open_edges == 0,
              "faces_accounted": accounted, "volume": vol_ok}
    fallback = fallback_regions(sewn_rows, faces, names, body_of, body_names, pairs, mm)
    if fallback:
        # SHSTAGE-9: nothing is meshed solid there (no solid is made beside a shell): the shell is open there
        notes.append(f"{len(fallback)} region(s) where the mid-faces do not meet: the shell has open edges there "
                     "(SHELL-6).")
    loose = sum(1 for k in range(len(faces)) if body_of[k] < 0)
    if loose:
        notes.append(f"{loose} face(s) belong to no solid body (a sheet beside the bodies); they are not shelled.")
    if SPECK_FLOOR:
        _drop_specks(bodies, pairs, body_of, body_names, names, neighbours)
    if THICK_MEASURE:
        _measure_left_out(bodies, solids, faces, names, body_names, surface_faces, surface_owner, mids, mm)
        if BARE_FLOOR:
            _drop_bare(bodies, pairs, body_of, body_names, names, neighbours)
    record = {"version": VERSION, "unit": "mm", "ratio": sp.SHELL_RATIO, "diag_mm": _r(diag_mm),
              "bodies": bodies,
              "pairs": [{"id": f"P{i + 1}", "faces": [names[p.a], names[p.b]], "thickness_mm": _r(p.thickness),
                         "spread": _r(p.spread), "rays": p.rays, "even": p.even, "why": p.why,
                         **({"tapered": True, "thickness_range_mm": [_r(p.span()[0]), _r(p.span()[1])]}
                            if p.tapered else {}),
                         "sheet": None if p.sheet is None else f"S{p.sheet + 1}",
                         "size_mm": None if p.size is None else _r(p.size),
                         "width_mm": None if p.width is None else _r(p.width),
                         "ratio": None if not p.size else _r(p.thickness / p.size), "shell": p.shell,
                         "mids": [f"Mid_{k + 1}" for k in p.mids]} for i, p in enumerate(pairs)],
              "faces": roles, "mids": mid_rows, "sewn": sewn_rows,
              "surface_faces": [f"Mid_{k + 1}" for k in surface_owner],
              "short_walls": short_walls, "advice": short_wall_words(short_walls),
              "checks": checks, "fallback_regions": fallback, "complete": True, "notes": notes,
              "seconds": round(time.time() - started, 2)}
    return record, _compound(surface_faces)


def solid_record(shape, why: str) -> dict:
    """SHELL-6: the record of a part that is meshed solid whole - every body solid, with the reason."""
    from OCP.TopAbs import TopAbs_SOLID

    n = _map(shape, TopAbs_SOLID).Extent()
    return {"version": VERSION, "unit": "mm", "ratio": sp.SHELL_RATIO,
            "bodies": [{"body": f"Part_{b + 1}", "verdict": "solid", "why": why} for b in range(max(n, 1))],
            "pairs": [], "faces": [], "mids": [], "sewn": [], "surface_faces": [],
            "checks": {"fidelity": True, "connected": True, "faces_accounted": True, "volume": True},
            "fallback_regions": [], "complete": False, "notes": [f"The whole part is meshed solid: {why}."],
            "seconds": 0.0}


def extract_file(path: Path | str, out_dir: Path | str | None = None, *, mm_per_unit: float,
                 budget_s: float | None = None, deadline_s: float | None = None, plates: bool = True,
                 slivers: bool = True) -> dict:
    """Read a STEP, IGES or BREP file, extract its mid-surface, and (when `out_dir` is given) write
    shell.json and midsurface.brep there. SHELL-18: the work runs in a new Python process that reads the file itself,
    stopped after `deadline_s` s (EXTRACT_DEADLINE_S; <= 0: here, unbounded); a part stopped is meshed solid, told
    why."""
    import tempfile

    limit = EXTRACT_DEADLINE_S if deadline_s is None else float(deadline_s)
    if limit <= 0:
        return extract_path(str(path), None if out_dir is None else str(out_dir), mm_per_unit, budget_s, plates,
                            **({} if slivers else {"slivers": False}))
    with tempfile.TemporaryDirectory(prefix="shell_x_") as tmp:
        out = Path(out_dir) if out_dir is not None else Path(tmp)
        # (RE-READ: in the warm process when the caller keeps one - its re-reads use what it read before)
        run = run_warm if _WARM else run_bounded
        status, got = run(EXTRACT_ENTRY, {"path": str(path), "out_dir": str(out), "mm_per_unit": mm_per_unit,
                                          "budget_s": budget_s, "plates": bool(plates),
                                          **({} if slivers else {"slivers": False})}, limit)
        if status == "ok" and isinstance(got, dict):
            return got
        from meshpipeline.cad.scout import read_cad

        why = (whole_part_out_of_time(limit) if status == "timeout"
               else f"the mid-surface could not be extracted ({str(got).split(':')[0]})")
        logger.warning("shell: %s; the part is meshed solid", why)
        record = solid_record(read_cad(Path(path)), why)
        _write(record, _compound([]), out_dir)
        return record


def extract_path(path: str, out_dir: str | None, mm_per_unit: float, budget_s: float | None,
                 plates: bool = True, slivers: bool = True) -> dict:
    """SHELL-18: read the file and extract it here (the work of extract_file's bounded child)."""
    import tempfile

    from meshpipeline.cad import shell_cache as SC

    shape = _read_once(path)
    key = None
    alias = finger = None
    try:
        key, alias, finger = SC.keys_of(shape, mm_per_unit=mm_per_unit, budget_s=budget_s, plates=plates,
                                        slivers=slivers)
        got = SC.lookup(key, out_dir, alias=alias)
        if got is not None:
            logger.info("shell: the mid-surface of this geometry was extracted before; reused (%s)", key[:12])
            return got[0]
    except Exception as exc:  # noqa: BLE001 - SHELL CACHE: no key is a miss; the extraction runs as before
        logger.info("shell: the shell cache was not read (%s)", type(exc).__name__)
    with tempfile.TemporaryDirectory(prefix="shell_out_") as tmp:
        out = out_dir if out_dir is not None else tmp
        record, made = _extract_and_write(shape, out, mm_per_unit=mm_per_unit, budget_s=budget_s, plates=plates,
                                          slivers=slivers)
        if key is not None and made and SC.remember(key, Path(out) / RECORD_FILE, Path(out) / SURFACE_FILE,
                                                    alias=alias):
            SC.write_keys(out, key, alias, finger)
    return record


#: SHELL-18d: what the bounded child runs
EXTRACT_ENTRY = "meshpipeline.cad.midsurface:extract_path"

_CHILD = """
import importlib, json, os, sys
mod, fn = sys.argv[1].split(":")
with open(sys.argv[2]) as fh:
    kw = json.load(fh)
sys.path[:0] = [p for p in kw.pop("_import_path") if p not in sys.path]
try:
    out = {"status": "ok", "value": getattr(importlib.import_module(mod), fn)(**kw)}
except BaseException as exc:
    out = {"status": "error", "value": type(exc).__name__ + ": " + str(exc)}
with open(sys.argv[3] + ".part", "w") as fh:
    json.dump(out, fh)
os.replace(sys.argv[3] + ".part", sys.argv[3])
"""


def _write(record: dict, surface, out_dir) -> None:
    if out_dir is None:
        return
    from OCP.BRepTools import BRepTools

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    BRepTools.Write_s(surface, str(out / SURFACE_FILE))
    (out / RECORD_FILE).write_text(json.dumps(record, indent=1, sort_keys=True))


def _extract_and_write(shape, out_dir, *, mm_per_unit: float, budget_s: float | None, plates: bool = True,
                       slivers: bool = True) -> tuple[dict, bool]:
    """(the record, whether the extraction finished: False for the solid kept when it failed or ran out)."""
    made = False
    try:
        record, surface = extract(shape, mm_per_unit=mm_per_unit, budget_s=budget_s, plates=plates, slivers=slivers)
        made = True
    except OutOfBudget as exc:  # SHELL-18: told in numbers, the solid mesh delivered
        logger.warning("shell: %s; the part is meshed solid", exc)
        record, surface = solid_record(shape, str(exc)), _compound([])
    except Exception as exc:  # noqa: BLE001 - SHELL-6: never fail; the whole part is meshed solid and told so
        logger.warning("shell: the extraction failed (%s); the part is meshed solid", exc)
        record, surface = solid_record(shape, f"the mid-surface could not be extracted ({type(exc).__name__})"), \
            _compound([])
    _write(record, surface, out_dir)
    return record, made


#: SHELL-61: numpy's BLAS / OpenMP pools start 15 worker threads during the wall pairing (16-core machine), so the
#: process the general join is forked from held them all; the extraction's own process runs them on one thread
SINGLE_THREAD_ENV = {"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}


def child_environment() -> dict[str, str]:
    """SHELL-61: the environment of the extraction's bounded child: the caller's, BLAS and OpenMP on one thread."""
    import os

    return {**os.environ, **SINGLE_THREAD_ENV}


def run_bounded(entry: str, kwargs: dict, deadline_s: float) -> tuple[str, object]:
    """SHELL-18d: `entry` ("module:function") called with `kwargs` (JSON) in a NEW Python process, stopped after
    `deadline_s` s with every process it forked (SHELL-18b). Returns ("ok", what it returned, through JSON),
    ("error", "Type: message") or ("timeout", None).

    A new process, not a fork: a fork copies the caller's threads' locks but not its threads, and OpenCASCADE's
    thread pool, once a parallel call has started it, then waits in the child for workers that are not there (a test
    process that had meshed in parallel hung a 2 s extraction until the deadline, twice). The child reads the file
    itself; it gets the caller's import path (in its arguments file)."""
    import os
    import subprocess
    import sys
    import tempfile

    with tempfile.TemporaryDirectory(prefix="shell_run_") as tmp:
        args, res = os.path.join(tmp, "args.json"), os.path.join(tmp, "result.json")
        with open(args, "w") as fh:
            json.dump({**kwargs, "_import_path": [p for p in sys.path if p]}, fh)
        proc = subprocess.Popen([sys.executable, "-c", _CHILD, entry, args, res], stdin=subprocess.DEVNULL,
                                env=child_environment())
        try:
            proc.wait(timeout=deadline_s)
        except subprocess.TimeoutExpired:
            for pid in _descendants(proc.pid):
                try:
                    os.kill(pid, 9)
                except OSError:
                    pass
            proc.kill()
            proc.wait()
            return "timeout", None
        try:
            with open(res) as fh:
                got = json.load(fh)
        except (OSError, ValueError):
            return "error", f"ChildExit: the extraction process ended ({proc.returncode}) without a result"
        return str(got["status"]), got["value"]


#: RE-READ: the warm extraction process of the caller that keeps one (warm_extractions): {"proc", "dir", "n"}
_WARM: dict = {}

_WARM_CHILD = """
import importlib, json, os, sys
os.environ["HEXERA_SHELL_REREAD"] = "1"
mod, fn = sys.argv[1].split(":")
first = True
for line in sys.stdin:
    args, res = line.rstrip("\\n").split("\\t")
    with open(args) as fh:
        kw = json.load(fh)
    path = kw.pop("_import_path")
    if first:
        sys.path[:0] = [p for p in path if p not in sys.path]
        first = False
    try:
        out = {"status": "ok", "value": getattr(importlib.import_module(mod), fn)(**kw)}
    except BaseException as exc:
        out = {"status": "error", "value": type(exc).__name__ + ": " + str(exc)}
    with open(res + ".part", "w") as fh:
        json.dump(out, fh)
    os.replace(res + ".part", res)
"""


class warm_extractions:  # noqa: N801 - used as a context manager, like a function
    """RE-READ: `with warm_extractions():` - the bounded extractions made inside (extract_file) run one after another in
    ONE process kept warm between them, stopped at each's deadline as run_bounded stops its own, so a re-read of the
    same file (shell_run's plates=False, slivers=False) reuses every stage its changed setting does not reach. The
    process ends with the block (or with this one, which it reads from)."""

    def __enter__(self):
        _WARM["on"] = True
        return self

    def __exit__(self, *exc):
        _warm_stop()
        _WARM.clear()
        return False


def _warm_stop() -> None:
    proc = _WARM.pop("proc", None)
    if proc is not None:
        try:
            proc.stdin.close()
            proc.wait(timeout=30)
        except Exception:  # noqa: BLE001 - it is stopped instead
            _warm_kill(proc)
    tmp = _WARM.pop("dir", None)
    if tmp is not None:
        tmp.cleanup()


def _warm_kill(proc) -> None:
    for pid in _descendants(proc.pid):
        try:
            os.kill(pid, 9)
        except OSError:
            pass
    proc.kill()
    proc.wait()


def run_warm(entry: str, kwargs: dict, deadline_s: float) -> tuple[str, object]:
    """RE-READ: run_bounded's call, made in the warm process (started on the first call, kept for the next ones): the
    same answers, the same stop at `deadline_s` (the process and every process it forked; the next call starts a new
    one)."""
    import subprocess
    import sys
    import tempfile

    proc = _WARM.get("proc")
    if proc is None or proc.poll() is not None:
        _warm_stop()
        _WARM["dir"] = tempfile.TemporaryDirectory(prefix="shell_warm_")
        proc = subprocess.Popen([sys.executable, "-c", _WARM_CHILD, entry], stdin=subprocess.PIPE,
                                stdout=subprocess.DEVNULL, env=child_environment(), text=True)
        _WARM.update(proc=proc, n=0)
    _WARM["n"] = _WARM.get("n", 0) + 1
    tmp = _WARM["dir"].name
    args, res = os.path.join(tmp, f"args{_WARM['n']}.json"), os.path.join(tmp, f"result{_WARM['n']}.json")
    with open(args, "w") as fh:
        json.dump({**kwargs, "_import_path": [p for p in sys.path if p]}, fh)
    try:
        proc.stdin.write(f"{args}\t{res}\n")
        proc.stdin.flush()
    except OSError:
        _warm_stop()
        return "error", "ChildExit: the extraction process ended without a result"
    end = time.monotonic() + float(deadline_s)
    while not os.path.exists(res):
        if proc.poll() is not None:
            _warm_stop()
            return "error", f"ChildExit: the extraction process ended ({proc.returncode}) without a result"
        if time.monotonic() >= end:
            _warm_kill(proc)
            _warm_stop()
            return "timeout", None
        time.sleep(0.05)
    try:
        with open(res) as fh:
            got = json.load(fh)
    except (OSError, ValueError):
        return "error", "ChildExit: the extraction process gave no result"
    return str(got["status"]), got["value"]


def _descendants(pid: int) -> list[int]:
    """SHELL-18b: every process forked under `pid`, children first, read from /proc (Linux, where fork is used);
    an empty list where /proc cannot be read."""
    import os

    out: list[int] = []
    todo = [pid]
    while todo:
        p = todo.pop()
        try:
            tids = os.listdir(f"/proc/{p}/task")
        except OSError:
            continue
        for tid in tids:
            try:
                with open(f"/proc/{p}/task/{tid}/children") as fh:
                    kids = [int(x) for x in fh.read().split()]
            except (OSError, ValueError):
                continue
            for k in kids:
                if k not in out:
                    out.append(k)
                    todo.append(k)
    return out


__all__ = ["RECORD_FILE", "SURFACE_FILE", "VERSION", "extract", "extract_file", "mid_faces", "width_of"]
