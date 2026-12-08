# Responsibility: Find the features of a B-rep solid that a simplification could remove - holes, blends, chamfers, slot ends - and price each by the mesh size the FEA plan would spend on it.
# Boundaries: geometry only, deterministic, no model; it reads a shape and returns candidates, and never edits, writes or stages anything.
# Collaborates with: cad/simplify/inspect.py (the entry point), devtools/simplify/harness.py (the bench this was measured on), engines/fea_plan (PLAN-fea-4, the hot-spot sizing rule the cost estimate uses).
"""HOLES, BLENDS, CHAMFERS AND SLOT ENDS, FROM THE B-REP.

A HOLE grows from a concave cylinder over the coaxial cylinders and cones touching it (a chamfer or
countersink at its mouth belongs to the hole), and is a hole only when its same-radius cylinders turn
a full circle; a hole of radius HOLE_RATIO of the diagonal or more is reported and never removable
(a pipe bore, a bearing seat or a fan housing defines the part, whatever a stiffness check says). A BLEND is a torus or a cylinder spanning under a half turn, of radius under
BLEND_RATIO of the diagonal, grown over the blends of the same concavity touching it - one fillet run
along an edge loop is one feature. A concave cylinder spanning a half turn or more but not a full one
is a SLOT END, reported and never removable.

A CHAMFER is a flat or conical strip (not already part of a hole) under CHAMFER_RATIO of the diagonal wide whose
two long sides each meet a neighbour at a bevel - the neighbour's surface turning between CHAMFER_TURN degrees from
the strip's, the same way on both sides: convex (an outside edge cut off) or concave (an inside corner filled). A
strip whose long-side neighbour is itself such a strip is not a chamfer: the flats of a hexagonal bar each pass the
test against the next. A seed must also be CHAMFER_ASPECT times as long as wide with its two long sides holding
CHAMFER_SIDES of its edges; it grows over the bevel strips of the same concavity touching it, and over the small
corner patches where chamfers meet (CORNER_PATCH) - one chamfer run round an edge loop, as a blend grows.

Measured on the NIST MBE PMI corpus (docs/simplification/DEVLOG.md): the slot-end class exists because
OpenCASCADE's BRepAlgoAPI_Defeaturing cannot remove a 180-degree concave round and returns the input
unchanged while reporting success; twelve of fifty-nine candidates on nist_ftc_09 were that.

Concavity is read from the face's own normal (BRepGProp_Face honours the face orientation): a
cylinder is concave when its outward normal points toward its axis, so the material is outside it.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from meshpipeline.cad.simplify.contracts import FeatureCandidate, FeatureKind

TWO_PI = 2.0 * math.pi
#: a blend is a round of radius under this fraction of the part diagonal
BLEND_RATIO = 0.03
#: a hole is removable only under this fraction of the part diagonal in radius. On the 47-part rescreen
#: (DEVLOG pass 32) the largest hole ever kept was 0.064 (an SK08 mounting hole); the bores that define a
#: part (pipe fittings, bearing housings, fan shrouds) sat at 0.13 to 0.33
HOLE_RATIO = 0.08
#: PLAN-fea-4: a hot spot gets 6 elements per quarter-turn of its arc
ELEMENTS_PER_QUARTER_TURN = 6
#: a chamfer is a strip under this fraction of the part diagonal wide (the blend bound)
CHAMFER_RATIO = BLEND_RATIO
#: each long-side neighbour's surface turns from the strip's by more than this and less than that, in degrees: a
#: neighbour nearly tangent is the strip's own surface continued, one at a right angle a step or a wall
CHAMFER_TURN = (10.0, 80.0)
#: a seed strip is at least this many times as long as it is wide...
CHAMFER_ASPECT = 2.5
#: ...and its two long-side neighbours share at least this fraction of its edges (an equilateral triangle: 2/3)
CHAMFER_SIDES = 0.7
#: a face touching only chamfers of one kind, of area under this many squared widths of the widest, is a corner patch
CORNER_PATCH = 4.0
#: a chamfer's mesh cost: this many elements across its width
CHAMFER_ELEMENTS_ACROSS = 2


@dataclass
class _Face:
    kind: str
    area: float
    centroid: tuple[float, float, float]
    radius: float = 0.0
    span: float = 0.0
    concave: bool = False
    axis: tuple = ()


def _faces(shape):
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedMapOfShape
    fmap = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, fmap)
    return [TopoDS.Face_s(fmap.FindKey(i)) for i in range(1, fmap.Extent() + 1)], fmap


def _adjacency(shape, fmap) -> list[set[int]]:
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
    em = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, em)
    adj: list[set[int]] = [set() for _ in range(fmap.Extent())]
    for i in range(1, em.Extent() + 1):
        ids = [fmap.FindIndex(f) - 1 for f in em.FindFromIndex(i)]
        for a in ids:
            adj[a].update(b for b in ids if b != a)
    return adj


def _describe(face) -> _Face:
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepGProp import BRepGProp, BRepGProp_Face
    from OCP.BRepTools import BRepTools
    from OCP.GeomAbs import GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Plane, GeomAbs_Torus
    from OCP.gp import gp_Pnt, gp_Vec
    from OCP.GProp import GProp_GProps
    s = BRepAdaptor_Surface(face)
    t = s.GetType()
    g = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, g)
    c = g.CentreOfMass()
    kind = {GeomAbs_Plane: "plane", GeomAbs_Cylinder: "cyl", GeomAbs_Cone: "cone",
            GeomAbs_Torus: "torus"}.get(t, "other")
    info = _Face(kind, g.Mass(), (c.X(), c.Y(), c.Z()))
    if kind not in ("cyl", "cone", "torus"):
        return info
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    info.span = u1 - u0
    p, n = gp_Pnt(), gp_Vec()
    BRepGProp_Face(face).Normal(0.5 * (u0 + u1), 0.5 * (v0 + v1), p, n)
    pv, nv = np.array([p.X(), p.Y(), p.Z()]), np.array([n.X(), n.Y(), n.Z()])
    if kind in ("cyl", "cone"):
        geom = s.Cylinder() if kind == "cyl" else s.Cone()
        info.radius = geom.Radius() if kind == "cyl" else geom.RefRadius()
        ax = geom.Axis()
        o, d = ax.Location(), ax.Direction()
        ov, dv = np.array([o.X(), o.Y(), o.Z()]), np.array([d.X(), d.Y(), d.Z()])
        info.axis = (tuple(ov), tuple(dv))
        w = pv - ov
        info.concave = float(nv @ (w - (w @ dv) * dv)) < 0.0
    else:
        tor = s.Torus()
        info.radius = tor.MinorRadius()
        ax = tor.Axis()
        o, d = ax.Location(), ax.Direction()
        ov, dv = np.array([o.X(), o.Y(), o.Z()]), np.array([d.X(), d.Y(), d.Z()])
        w = pv - ov
        radial = w - (w @ dv) * dv
        rn = float(np.linalg.norm(radial))
        tube_centre = ov + (radial / rn * tor.MajorRadius() if rn > 0 else 0.0)
        info.concave = float(nv @ (tube_centre - pv)) > 0.0
    return info


def _coaxial(a: _Face, b: _Face, tol: float) -> bool:
    if not a.axis or not b.axis:
        return False
    (pa, da), (pb, db) = a.axis, b.axis
    da, db = np.asarray(da), np.asarray(db)
    if abs(abs(float(da @ db)) - 1.0) > 1e-6:
        return False
    w = np.asarray(pb) - np.asarray(pa)
    return float(np.linalg.norm(w - (w @ da) * da)) < tol


def _bbox(shapes) -> tuple[float, float, float, float, float, float]:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    b = Bnd_Box()
    for s in shapes:
        BRepBndLib.Add_s(s, b)
    x0, y0, z0, x1, y1, z1 = (float(v) for v in b.Get())
    return (x0, y0, z0, x1, y1, z1)


def feature_size(radius: float) -> float:
    """The element edge PLAN-fea-4 asks of a round: a quarter-turn of arc over 6 elements."""
    return (0.5 * math.pi * radius) / ELEMENTS_PER_QUARTER_TURN


def surface_cells(area: float, h: float) -> int:
    """Equilateral triangles of edge h needed to cover the area: the feature's own surface cost."""
    return int(math.ceil(area / (math.sqrt(3.0) / 4.0 * h * h))) if h > 0 else 0


def _removable(kind: FeatureKind, radius: float, diag: float) -> bool:
    """Never a slot end (OCCT hands it back unchanged), never a hole of radius HOLE_RATIO of the diagonal or more."""
    if kind is FeatureKind.slot_end:
        return False
    return not (kind is FeatureKind.hole and radius >= HOLE_RATIO * diag)


@dataclass
class _Bevel:
    width: float
    concave: bool
    sides: tuple[int, int]
    seed: bool


def _unit_normal(face, pnt) -> np.ndarray | None:
    """The outward unit normal of `face` (its orientation honoured) at the point of its surface nearest `pnt`."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepGProp import BRepGProp_Face
    from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
    from OCP.gp import gp_Pnt, gp_Vec
    proj = GeomAPI_ProjectPointOnSurf(pnt, BRep_Tool.Surface_s(face))
    if not proj.IsDone() or proj.NbPoints() == 0:
        return None
    u, v = proj.LowerDistanceParameters()
    p, n = gp_Pnt(), gp_Vec()
    BRepGProp_Face(face).Normal(u, v, p, n)
    nv = np.array([n.X(), n.Y(), n.Z()])
    norm = float(np.linalg.norm(nv))
    return nv / norm if norm > 0 else None


def _into(face, pnt, across: np.ndarray, step: float) -> np.ndarray | None:
    """The unit direction from `pnt` on an edge of `face` into the face: whichever of +-`across` (perpendicular to
    the edge, in the face's tangent plane) a point `step` along lands inside the face; None when neither or both."""
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_IN
    norm = float(np.linalg.norm(across))
    if norm <= 0 or step <= 0:
        return None
    unit = across / norm
    inside = []
    for sign in (1.0, -1.0):
        q = np.array([pnt.X(), pnt.Y(), pnt.Z()]) + sign * step * unit
        cls = BRepClass_FaceClassifier(face, gp_Pnt(*(float(v) for v in q)), 0.1 * step)
        inside.append(cls.State() == TopAbs_IN)
    if inside[0] == inside[1]:
        return None
    return unit if inside[0] else -unit


def _strip_size(face, f: _Face) -> tuple[float, float] | None:
    """(width, length) of a flat or conical face read as a strip, or None when it is not one: a cone's width is its
    slant (the generatrix span), a plane's the short side of the rectangle of its area and perimeter."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepTools import BRepTools
    from OCP.GCPnts import GCPnts_AbscissaPoint
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    if f.area <= 0:
        return None
    if f.kind == "cone":
        _u0, _u1, v0, v1 = BRepTools.UVBounds_s(face)
        width = abs(v1 - v0)
        return (width, f.area / width) if width > 0 else None
    perimeter = 0.0
    ex = TopExp_Explorer(face, TopAbs_EDGE)
    while ex.More():
        perimeter += GCPnts_AbscissaPoint.Length_s(BRepAdaptor_Curve(TopoDS.Edge_s(ex.Current())))
        ex.Next()
    disc = perimeter * perimeter / 16.0 - f.area
    if disc < 0:
        return None
    width = perimeter / 4.0 - math.sqrt(disc)
    return (width, f.area / width) if width > 0 else None


def _bevels(shape, faces, info: list[_Face], used: set[int], diag: float) -> dict[int, _Bevel]:
    """Every flat or conical face not yet in a feature that is a narrow strip bevelled the same way on both long
    sides (module docstring): {face index: _Bevel}."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.GCPnts import GCPnts_AbscissaPoint
    from OCP.gp import gp_Pnt, gp_Vec
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp, TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape
    fmap = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, fmap)
    em = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, em)
    lo, hi = (math.sin(math.radians(a)) for a in CHAMFER_TURN)
    out: dict[int, _Bevel] = {}
    for i, f in enumerate(info):
        if i in used or f.kind not in ("plane", "cone"):
            continue
        size = _strip_size(faces[i], f)
        if size is None or size[0] >= CHAMFER_RATIO * diag:
            continue
        width, length = size
        # each neighbour's shared edge length, and the longest edge it shares (where the bevel is read)
        shared: dict[int, float] = {}
        longest: dict[int, tuple[float, Any]] = {}
        perimeter = 0.0
        ex = TopExp_Explorer(faces[i], TopAbs_EDGE)
        while ex.More():
            edge = TopoDS.Edge_s(ex.Current())
            ex.Next()
            others = {fmap.FindIndex(g) - 1 for g in em.FindFromKey(edge)} - {i}
            if not others:
                continue                    # a seam: the face meets itself
            length_e = GCPnts_AbscissaPoint.Length_s(BRepAdaptor_Curve(edge))
            perimeter += length_e
            for k in others:
                shared[k] = shared.get(k, 0.0) + length_e
                if length_e > longest.get(k, (0.0, None))[0]:
                    longest[k] = (length_e, edge)
        if len(shared) < 2 or perimeter <= 0:
            continue
        a, b = sorted(shared, key=lambda k: -shared[k])[:2]
        signs = []
        for k in (a, b):
            curve = BRepAdaptor_Curve(longest[k][1])
            p, d1 = gp_Pnt(), gp_Vec()
            curve.D1(0.5 * (curve.FirstParameter() + curve.LastParameter()), p, d1)
            n_c, n_k = _unit_normal(faces[i], p), _unit_normal(faces[k], p)
            if n_c is None or n_k is None or float(n_k @ n_c) <= 0:
                break
            into = _into(faces[i], p, np.cross(n_c, np.array([d1.X(), d1.Y(), d1.Z()])), 0.25 * width)
            if into is None:
                break
            turn = float(n_k @ into)
            if not lo < abs(turn) < hi:
                break
            signs.append(turn > 0)
        if len(signs) != 2 or signs[0] != signs[1]:
            continue
        seed = length >= CHAMFER_ASPECT * width and (shared[a] + shared[b]) >= CHAMFER_SIDES * perimeter
        out[i] = _Bevel(width=float(width), concave=signs[0], sides=(a, b), seed=seed)
    return out


def recognise(shape) -> tuple[list[FeatureCandidate], float]:
    """Candidates and the part diagonal they are scaled against."""
    faces, fmap = _faces(shape)
    info = [_describe(f) for f in faces]
    adj = _adjacency(shape, fmap)
    box = _bbox([shape])
    diag = math.dist(box[:3], box[3:])
    tol = 1e-4 * diag
    used: set[int] = set()
    groups: list[tuple[FeatureKind, set[int], _Face]] = []

    for i, fi in enumerate(info):
        if i in used or fi.kind != "cyl" or not fi.concave:
            continue
        group, stack = {i}, [i]
        while stack:
            j = stack.pop()
            for k in adj[j]:
                fk = info[k]
                if k in group or k in used:
                    continue
                if fk.kind in ("cyl", "cone") and _coaxial(fi, fk, tol) and (fk.concave or fk.kind == "cone"):
                    group.add(k)
                    stack.append(k)
        span = sum(info[j].span for j in group if info[j].kind == "cyl" and abs(info[j].radius - fi.radius) < tol)
        if span >= TWO_PI - 1e-3:
            used |= group
            groups.append((FeatureKind.hole, group, fi))
        elif span >= math.pi - 1e-3:
            used |= group
            groups.append((FeatureKind.slot_end, group, fi))

    def is_blend(f: _Face) -> bool:
        return (f.kind == "torus" or (f.kind == "cyl" and f.span < math.pi - 1e-3)) and f.radius < BLEND_RATIO * diag

    for i, fi in enumerate(info):
        if i in used or not is_blend(fi):
            continue
        group, stack = {i}, [i]
        while stack:
            j = stack.pop()
            for k in adj[j]:
                if k not in group and k not in used and is_blend(info[k]) and info[k].concave == fi.concave:
                    group.add(k)
                    stack.append(k)
        used |= group
        groups.append((FeatureKind.blend, group, fi))

    bevels = _bevels(shape, faces, info, used, diag)
    chamfers = {i: b for i, b in bevels.items() if not any(k in bevels for k in b.sides)}
    # A CORNER PATCH - the small face where three chamfers meet at a block's corner - is part of the run: left out,
    # the kernel squares the edges and leaves the corner cut (a chamfered block came back 10.7 mm3 short of 80000)
    side: dict[int, bool] = {i: b.concave for i, b in chamfers.items()}
    for i in range(len(info)):
        if i in used or i in chamfers or not adj[i] or not all(k in chamfers for k in adj[i]):
            continue
        kinds = {chamfers[k].concave for k in adj[i]}
        if len(kinds) == 1 and info[i].area <= CORNER_PATCH * max(chamfers[k].width for k in adj[i]) ** 2:
            side[i] = kinds.pop()
    widths: dict[int, float] = {}
    for i, b in sorted(chamfers.items()):
        if i in used or not b.seed:
            continue
        group, stack = {i}, [i]
        while stack:
            j = stack.pop()
            for k in adj[j]:
                if k not in group and k not in used and side.get(k) is b.concave:
                    group.add(k)
                    stack.append(k)
        used |= group
        n = len(groups)
        groups.append((FeatureKind.chamfer, group, info[i]))
        widths[n] = max(chamfers[j].width for j in group if j in chamfers)

    out: list[FeatureCandidate] = []
    for n, (kind, group, seed) in enumerate(groups):
        ids = sorted(group)
        areas = [info[j].area for j in ids]
        area = float(sum(areas))
        cx, cy, cz = (float(v) for v in np.average([info[j].centroid for j in ids], axis=0,
                                                   weights=areas if area > 0 else None))
        centroid = (cx, cy, cz)
        radius = max(info[j].radius for j in ids) if kind is FeatureKind.blend else seed.radius
        concave = bool(seed.concave)
        if kind is FeatureKind.chamfer:
            # its size is its width - the pad round it, the region its check solves, its mesh cost - and its
            # concavity the bevel's (a conical strip's own axis concavity says nothing about the edge it cuts)
            radius = widths[n]
            concave = next(chamfers[j].concave for j in ids if j in chamfers)
        h = feature_size(radius) if kind is not FeatureKind.chamfer else radius / CHAMFER_ELEMENTS_ACROSS
        if kind is FeatureKind.hole:
            # A STEPPED HOLE (a counterbore, a bearing seat over a smaller bore) is one feature, and its size is its
            # widest cylinder - whichever one seeded it: the size limit (HOLE_RATIO) and the protection pad read it.
            # Its mesh cost stays the seed's, the bore the group was found from
            radius = max([info[j].radius for j in ids if info[j].kind == "cyl"] or [seed.radius])
        out.append(FeatureCandidate(
            id=f"{kind.value}{n}", kind=kind, faces=tuple(j + 1 for j in ids), radius=float(radius),
            radius_ratio=float(radius / diag) if diag else 0.0, concave=concave, area=area,
            centroid=centroid, bbox=_bbox([faces[j] for j in ids]), feature_size=h,
            est_surface_cells=surface_cells(area, h), removable=_removable(kind, radius, diag)))
    return out, diag
