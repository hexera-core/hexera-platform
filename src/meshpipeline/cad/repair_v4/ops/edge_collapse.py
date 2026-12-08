# Responsibility: the geometry of `collapse_edge` (CRS v5, low_quality small edge): REMOVE a short edge by moving
#                 the ends of the edges that met it to one new vertex and re-fitting the faces round it.
# Owns: `collapse_one` (one edge of one shape -> the new shape and what became of each old sub-shape) and its
#       helpers. The op itself (`quality.CollapseEdge` / `op_collapse_edge`) calls it; nothing else does.
# Boundaries: kernel side only (OCP). It measures and refuses; it never judges a verdict. The edge-length limit and the
#             movement bound come in from the op's parameters.
"""A short edge collapsed for real: the edge goes, its two vertices become one, nothing hides in a tolerance.

Measured on the 49 sliver-set inputs (PR #581): `ShapeFix_Wire::FixSmall` (the old collapse_edge) grew the merged
vertex's tolerance to about half the edge in 125 of 131 applied collapses, and `ShapeFix_Wireframe::FixSmallEdges`
did the same to 88 of 118 edges; neither moved anything. Here the geometry moves:

1. ONE NEW VERTEX at `P`: the edge's midpoint, one of its ends, or the point nearest the midpoint common to the
   surfaces round it. The candidate that leaves the fewest faces to re-fit is tried first, then the least movement.
2. EVERY EDGE THAT ENDED AT EITHER OLD VERTEX is rebuilt to end at `P`. When one of its faces contains `P` (its
   surface passes within `KEEP_TOL_MM`), the edge's curve ON that face is bent: its pcurve's end pole goes to `P`'s
   (u, v), so the new edge lies exactly on that face. Otherwise its 3D curve's end pole goes to `P`.
3. EVERY FACE ROUND THE OLD VERTICES keeps its own surface when its new boundary still lies on it within
   `KEEP_TOL_MM`. Otherwise its surface is re-fitted to the new boundary (`BRepOffsetAPI_MakeFilling` started from
   the face's own surface, G1 to the neighbours across its unchanged edges, C0 along the moved ones).
4. The faces are rebuilt round the SAME new edges and vertex (shared topology, no sewing), substituted into the part
   (`ShapeBuild_ReShape`), and their tolerances settled. The op then refuses any BRepCheck fault it adds and any
   tolerance grown past layer 1's line, exactly as before.

The movement is MEASURED: the farthest sample of an old moved edge or re-fitted face from what replaced it, and the
vertices' own shift. It is bounded by the edge's length limit (a collapse that moves the part further than the edge is
long did not collapse that edge)."""

from __future__ import annotations

from typing import Any

#: a face KEEPS its own surface when every moved boundary curve lies on it within this (mm). The new edges' and the
#: new vertex's tolerances are of this order, far under layer 1's large-tolerance line (1e-3 x diagonal)
KEEP_TOL_MM = 1e-4
#: samples along a moved edge (the keep test and the movement)
EDGE_SAMPLES = 9
#: a re-fit is a plate deformation over the face's whole boundary: a face with more boundary edges than this is not
#: re-fitted (its new vertex must then lie on it: an end of the short edge does)
MAX_FIT_EDGES = 48
#: BRepOffsetAPI_MakeFilling's 3D tolerance for the re-fitted surface (mm)
FIT_TOL3D_MM = 1e-5
#: a re-fit is refused when the new surface misses an unchanged boundary edge of the face by more than this (mm): the
#: edge's tolerance would have to grow to it, and a collapse must not hide anything in a tolerance
FIT_EDGE_GAP_MM = 1e-2
#: points the plate is held to along each bound (BRepOffsetAPI_MakeFilling's NbPtsOnCur; its default is 15)
FIT_POINTS_PER_EDGE = 15
#: no rebuilt edge or vertex may need a tolerance over this (mm; twice `FIT_EDGE_GAP_MM`, the margin a fitted edge's
#: tolerance is given), unless the faces round the short edge already had one: a collapse that only meets within a grown tolerance has hidden the edge, not removed it
MAX_NEW_TOLERANCE_MM = 2e-2
#: one plate (one child process) may take this long (s) before it is killed and the candidate dropped
#: raised 3x by owner rule 2026-12-02 (was 60.0)
PLATE_TIMEOUT_S = 180.0
#: rounds of alternating projection for the point common to the faces round the short edge
COMMON_ROUNDS = 40
#: the plate starts from the face's own surface over its (u, v) box grown by this share on each side
START_MARGIN = 0.1
#: the local self-intersection check takes at most this many neighbouring faces; a denser neighbourhood is left to
#: layer 1's check of the whole solid
MAX_NEAR_FACES = 200


def _sub(shape: Any, kind: Any) -> list[Any]:
    from OCP.TopExp import TopExp_Explorer

    out = []
    ex = TopExp_Explorer(shape, kind)
    while ex.More():
        out.append(ex.Current())
        ex.Next()
    return out


def _children(shape: Any) -> list[Any]:
    """The direct sub-shapes of `shape`, WITH their orientation in it."""
    from OCP.TopoDS import TopoDS_Iterator

    out = []
    it = TopoDS_Iterator(shape, False, False)
    while it.More():
        out.append(it.Value())
        it.Next()
    return out


def _ends(edge: Any) -> tuple[Any, Any]:
    from OCP.TopAbs import TopAbs_FORWARD
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS

    fwd = TopoDS.Edge_s(edge.Oriented(TopAbs_FORWARD))
    return TopExp.FirstVertex_s(fwd), TopExp.LastVertex_s(fwd)


def _pnt(vertex: Any) -> Any:
    from OCP.BRep import BRep_Tool

    return BRep_Tool.Pnt_s(vertex)


def _gap(point: Any, surface: Any) -> float:
    """Distance (mm) from `point` to an (unbounded) surface."""
    from OCP.ShapeAnalysis import ShapeAnalysis_Surface

    sas = ShapeAnalysis_Surface(surface)
    sas.ValueOfUV(point, 1e-9)
    return float(sas.Gap())


def _curve_points(curve: Any, first: float, last: float, n: int = EDGE_SAMPLES) -> list[Any]:
    return [curve.Value(first + (last - first) * k / (n - 1)) for k in range(n)]


def _edge_points(edge: Any, n: int = EDGE_SAMPLES) -> list[Any]:
    from OCP.BRepAdaptor import BRepAdaptor_Curve

    c = BRepAdaptor_Curve(edge)
    return _curve_points(c, c.FirstParameter(), c.LastParameter(), n)


def _is_seam_anywhere(edge: Any, faces: list[Any]) -> bool:
    from OCP.BRep import BRep_Tool

    return any(BRep_Tool.IsClosed_s(edge, f) for f in faces)


def _faces_of(efmap: Any, edge: Any) -> list[Any]:
    from OCP.TopoDS import TopoDS

    if not efmap.Contains(edge):
        return []
    out: list[Any] = []
    for f in efmap.FindFromKey(edge):
        face = TopoDS.Face_s(f)
        if not any(face.IsSame(g) for g in out):
            out.append(face)
    return out


def _bent_pcurve(edge: Any, face: Any, at_first: bool, point: Any) -> Any | None:
    """`edge`'s pcurve on `face` as a 2D BSpline whose end pole at the moved vertex (`at_first`: its FORWARD first
    vertex) is `point`'s (u, v) on the face's surface, the (u, v) nearest the old end (a periodic face stays on its
    side of the seam). A clamped BSpline passes through its end poles, so the end lands exactly there and the rest of
    the curve follows within its first span. None when the edge has no pcurve on `face`."""
    from OCP.BRep import BRep_Tool
    from OCP.Geom2d import Geom2d_TrimmedCurve
    from OCP.Geom2dConvert import Geom2dConvert
    from OCP.ShapeAnalysis import ShapeAnalysis_Surface
    from OCP.TopAbs import TopAbs_FORWARD
    from OCP.TopoDS import TopoDS

    fwd = TopoDS.Edge_s(edge.Oriented(TopAbs_FORWARD))
    face_f = TopoDS.Face_s(face.Oriented(TopAbs_FORWARD))
    got = BRep_Tool.CurveOnSurface_s(fwd, face_f, 0.0, 0.0)
    c2d = got[0] if isinstance(got, tuple) else got
    if c2d is None:
        return None
    first, last = BRep_Tool.Range_s(fwd, face_f)
    bs = Geom2dConvert.CurveToBSplineCurve_s(Geom2d_TrimmedCurve(c2d, first, last))
    k = 1 if at_first else bs.NbPoles()
    surface = BRep_Tool.Surface_s(face_f)
    seed = bs.Pole(k)
    uv = ShapeAnalysis_Surface(surface).NextValueOfUV(seed, point, 1e-9, -1.0)
    bs.SetPole(k, _near_seed(surface, uv.X(), uv.Y(), seed))
    return bs


def _near_seed(surface: Any, u: float, v: float, seed: Any) -> Any:
    """(u, v) moved by whole periods of a closed or periodic surface to lie nearest `seed` (a vertex on the seam reads
    0 on one side and 2 pi on the other; the bent end must stay on its own edge's side)."""
    from OCP.gp import gp_Pnt2d

    u1, u2, v1, v2 = surface.Bounds()
    if (surface.IsUPeriodic() or surface.IsUClosed()) and u2 > u1:
        per = surface.UPeriod() if surface.IsUPeriodic() else u2 - u1
        u += per * round((seed.X() - u) / per)
    if (surface.IsVPeriodic() or surface.IsVClosed()) and v2 > v1:
        per = surface.VPeriod() if surface.IsVPeriodic() else v2 - v1
        v += per * round((seed.Y() - v) / per)
    return gp_Pnt2d(u, v)


def _lifted(pcurve: Any, face: Any) -> Any | None:
    """(3D curve, first, last) of `pcurve` on `face`'s surface - the curve lies exactly on the face."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
    from OCP.BRepLib import BRepLib
    from OCP.TopAbs import TopAbs_FORWARD
    from OCP.TopoDS import TopoDS

    surface = BRep_Tool.Surface_s(TopoDS.Face_s(face.Oriented(TopAbs_FORWARD)))
    tmp = BRepBuilderAPI_MakeEdge(pcurve, surface, pcurve.FirstParameter(), pcurve.LastParameter())
    if not tmp.IsDone():
        return None
    e = tmp.Edge()
    if not BRepLib.BuildCurve3d_s(e, 1e-7):
        return None
    got = BRep_Tool.Curve_s(e, 0.0, 0.0)
    c3d = got[0] if isinstance(got, tuple) else got
    if c3d is None:
        return None
    lo, hi = BRep_Tool.Range_s(e)
    return c3d, lo, hi


def _reparametrized(pcurve: Any, first: float, last: float) -> Any:
    """A copy of the 2D BSpline `pcurve` whose parameter runs over [first, last] (its knots mapped linearly)."""
    from OCP.BSplCLib import BSplCLib
    from OCP.TColStd import TColStd_Array1OfReal

    out = pcurve.Copy()
    if abs(out.FirstParameter() - first) < 1e-12 and abs(out.LastParameter() - last) < 1e-12:
        return out
    knots = TColStd_Array1OfReal(1, out.NbKnots())
    out.Knots(knots)
    BSplCLib.Reparametrize_s(first, last, knots)
    out.SetKnots(knots)
    return out


def _bent_in_space(edge: Any, at_first: bool, point: Any) -> Any | None:
    """The 3D curve of `edge` as a BSpline whose end pole at the moved vertex is `point` (a clamped BSpline passes
    through its end poles, so the end lands exactly there; the rest of the curve follows within the first span)."""
    from OCP.BRep import BRep_Tool
    from OCP.Geom import Geom_TrimmedCurve
    from OCP.GeomConvert import GeomConvert
    from OCP.TopAbs import TopAbs_FORWARD
    from OCP.TopoDS import TopoDS

    fwd = TopoDS.Edge_s(edge.Oriented(TopAbs_FORWARD))
    got = BRep_Tool.Curve_s(fwd, 0.0, 0.0)
    curve = got[0] if isinstance(got, tuple) else got
    if curve is None:
        return None
    first, last = BRep_Tool.Range_s(fwd)
    bs = GeomConvert.CurveToBSplineCurve_s(Geom_TrimmedCurve(curve, first, last))
    bs.SetPole(1 if at_first else bs.NbPoles(), point)
    return bs, bs.FirstParameter(), bs.LastParameter()


def _make_edge(curve: Any, first: float, last: float, v_first: Any, v_last: Any) -> Any:
    from OCP.BRep import BRep_Builder
    from OCP.TopAbs import TopAbs_FORWARD, TopAbs_REVERSED
    from OCP.TopoDS import TopoDS_Edge

    builder, edge = BRep_Builder(), TopoDS_Edge()
    builder.MakeEdge(edge, curve, 1e-7)
    builder.Add(edge, v_first.Oriented(TopAbs_FORWARD))
    builder.Add(edge, v_last.Oriented(TopAbs_REVERSED))
    builder.Range(edge, first, last)
    return edge


def _refit_surface(face: Any, outer: list[Any], inner: list[Any], moved: Any, efmap: Any,
                   affected: Any) -> tuple[Any, list[tuple[Any, Any]]] | None:
    """A surface for `face`'s new boundary (`BRepOffsetAPI_MakeFilling`): the new outer wire's edges as its bounds (G1
    to the unchanged neighbour across an unchanged edge, C0 along a moved one), the inner wires' edges as free C0
    constraints and the face's own inside points as free point constraints, so the plate keeps the face's shape. It
    starts from the face's own surface made bounded (`_bounded_start`), else from the points alone; the first plate
    that lies on every bound within `FIT_EDGE_GAP_MM` is taken. Each plate is built in a child process
    (`_plate_in_child`): OCCT's BRepFill_Filling segfaulted on 22 of 191 sliver-set tries, and a crash must cost one
    candidate, not the kernel worker. (surface, [(bound edge, its pcurve on the surface)] - the plate's own 2D curves
    of its bounds -), or None."""
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_FORWARD
    from OCP.TopoDS import TopoDS

    if len(outer) + len(inner) > MAX_FIT_EDGES:
        return None
    fwd = TopoDS.Face_s(face.Oriented(TopAbs_FORWARD))
    inside = _inside_points(fwd)
    start = _bounded_start(fwd)
    for init, g1 in ((True, True), (True, False), (False, True), (False, False)):
        if init and start is None:
            continue
        bounds = []
        for e in outer:
            support = None
            if g1 and not moved.Contains(e):
                support = next((f for f in _faces_of(efmap, e) if not f.IsSame(face) and not affected.Contains(f)),
                               None)
            bounds.append((e, support))
        got = _plate_in_child(start if init else None, inside, bounds, inner)
        if got is None:
            continue
        made, generated = got
        pcurves = []
        for e, gen in zip(outer, generated, strict=True):
            pc = _pcurve_on(gen, made)
            if pc is None or _curve_gap(gen, made) > FIT_EDGE_GAP_MM:
                break
            pcurves.append((e, pc))
        else:
            return _facing(fwd, BRep_Tool.Surface_s(made), pcurves)
    return None


def _plate(start: Any | None, inside: list[Any], bounds: list[tuple[Any, Any]], inner: list[Any]) -> Any | None:
    """One BRepOffsetAPI_MakeFilling: (the plate's face, the edge it generated for each bound, in order) or None."""
    from OCP.BRepOffsetAPI import BRepOffsetAPI_MakeFilling
    from OCP.GeomAbs import GeomAbs_C0, GeomAbs_G1
    from OCP.TopoDS import TopoDS

    fill = BRepOffsetAPI_MakeFilling(3, FIT_POINTS_PER_EDGE, 2, False, 1e-5, FIT_TOL3D_MM, 0.01, 0.1, 8, 9)
    try:
        if start is not None:
            fill.LoadInitSurface(start)
        for p in inside:
            fill.Add(p)
        for e, support in bounds:
            if support is not None:
                fill.Add(e, support, GeomAbs_G1, True)
            else:
                fill.Add(e, GeomAbs_C0, True)
        for e in inner:
            fill.Add(e, GeomAbs_C0, False)
        fill.Build()
    except Exception:  # noqa: BLE001 - an OCCT Standard_Failure: the plate could not be built this way
        return None
    if not fill.IsDone():
        return None
    made = TopoDS.Face_s(_sub(fill.Shape(), _face_kind())[0])
    generated = []
    for e, _support in bounds:
        gen = [TopoDS.Edge_s(g) for g in fill.Generated(e) if g.ShapeType() == e.ShapeType()]
        if len(gen) != 1:
            return None
        generated.append(gen[0])
    return made, generated


def _plate_in_child(start: Any | None, inside: list[Any], bounds: list[tuple[Any, Any]], inner: list[Any]) -> Any:
    """`_plate` run in a forked child (it can segfault inside OCCT): the child writes the plate's face and, for each
    bound, the index of its generated edge among the face's edges; the parent reads them back. None when the child
    found no plate, crashed or overran `PLATE_TIMEOUT_S`."""
    import os
    import signal
    import tempfile
    import time

    from OCP.BRep import BRep_Builder
    from OCP.BRepTools import BRepTools
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS, TopoDS_Shape
    from OCP.TopTools import TopTools_IndexedMapOfShape

    fd, path = tempfile.mkstemp(suffix=".brep")
    os.close(fd)
    order_path = path + ".order"
    try:
        pid = os.fork()
        if pid == 0:                                    # the child: build, write, leave without cleanup
            code = 1
            try:
                got = _plate(start, inside, bounds, inner)
                if got is not None:
                    made, generated = got
                    edges = TopTools_IndexedMapOfShape()
                    TopExp.MapShapes_s(made, TopAbs_EDGE, edges)
                    order = [edges.FindIndex(g) for g in generated]
                    if all(order) and BRepTools.Write_s(made, path):
                        with open(order_path, "w") as fh:
                            fh.write(" ".join(str(i) for i in order))
                        code = 0
            finally:
                os._exit(code)
        deadline = time.monotonic() + PLATE_TIMEOUT_S
        while True:
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                break
            if time.monotonic() > deadline:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
                return None
            time.sleep(0.01)
        if not (os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0):
            return None
        shape = TopoDS_Shape()
        if not BRepTools.Read_s(shape, path, BRep_Builder()):
            return None
        with open(order_path) as fh:
            order = [int(x) for x in fh.read().split()]
        made = TopoDS.Face_s(_sub(shape, _face_kind())[0])
        edges = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(made, TopAbs_EDGE, edges)
        return made, [TopoDS.Edge_s(edges.FindKey(i)) for i in order]
    finally:
        for f in (path, order_path):
            if os.path.exists(f):
                os.unlink(f)


def _facing(face: Any, surface: Any, pcurves: list[tuple[Any, Any]]) -> tuple[Any, list[tuple[Any, Any]]]:
    """(`surface`, `pcurves`) with the surface's u reversed - and every pcurve mirrored with it - when its normal
    points against the face's own (FORWARD) normal: the rebuilt face keeps the old face's wires and orientation, so the
    material must stay on the same side of the new surface."""
    from OCP.BRep import BRep_Tool
    from OCP.GeomLProp import GeomLProp_SLProps
    from OCP.gp import gp_Ax2d, gp_Dir2d, gp_Pnt2d
    from OCP.ShapeAnalysis import ShapeAnalysis_Surface

    old = BRep_Tool.Surface_s(face)
    inside = _inside_points(face)
    if not inside:
        return surface, pcurves
    p = inside[len(inside) // 2]
    uv_old = ShapeAnalysis_Surface(old).ValueOfUV(p, 1e-7)
    uv_new = ShapeAnalysis_Surface(surface).ValueOfUV(p, 1e-7)
    a = GeomLProp_SLProps(old, uv_old.X(), uv_old.Y(), 1, 1e-9)
    b = GeomLProp_SLProps(surface, uv_new.X(), uv_new.Y(), 1, 1e-9)
    if not (a.IsNormalDefined() and b.IsNormalDefined()) or a.Normal().Dot(b.Normal()) >= 0:
        return surface, pcurves
    u1, u2, _v1, _v2 = surface.Bounds()
    surface.UReverse()
    axis = gp_Ax2d(gp_Pnt2d(0.5 * (u1 + u2), 0.0), gp_Dir2d(0.0, 1.0))
    return surface, [(e, pc.Mirrored(axis)) for e, pc in pcurves]


def _bounded_start(face: Any) -> Any | None:
    """A face to start the plate from: the face's own surface as a B-spline over its (u, v) box grown by
    `START_MARGIN`, its knots mapped to [0, 1] x [0, 1]. Bounded, so OCCT's plate does not segfault on an infinite
    plane or cylinder (22 of 191 tries started from the raw surface crashed), and in unit parameters, so a plane
    written 500 m from its origin keeps its accuracy. None when the surface cannot be converted."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.BRepTools import BRepTools
    from OCP.BSplCLib import BSplCLib
    from OCP.Geom import Geom_RectangularTrimmedSurface
    from OCP.GeomConvert import GeomConvert
    from OCP.TColStd import TColStd_Array1OfReal

    try:
        surface = BRep_Tool.Surface_s(face)
        u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
        du, dv = (u1 - u0) * START_MARGIN, (v1 - v0) * START_MARGIN
        s0, s1, t0, t1 = surface.Bounds()
        lo_u, hi_u = max(u0 - du, s0), min(u1 + du, s1)
        lo_v, hi_v = max(v0 - dv, t0), min(v1 + dv, t1)
        if surface.IsUPeriodic():
            lo_u, hi_u = u0 - du, u1 + du
        if surface.IsVPeriodic():
            lo_v, hi_v = v0 - dv, v1 + dv
        bs = GeomConvert.SurfaceToBSplineSurface_s(Geom_RectangularTrimmedSurface(surface, lo_u, hi_u, lo_v, hi_v))
        if bs.IsUPeriodic():
            bs.SetUNotPeriodic()
        if bs.IsVPeriodic():
            bs.SetVNotPeriodic()
        uk, vk = TColStd_Array1OfReal(1, bs.NbUKnots()), TColStd_Array1OfReal(1, bs.NbVKnots())
        bs.UKnots(uk)
        bs.VKnots(vk)
        BSplCLib.Reparametrize_s(0.0, 1.0, uk)
        BSplCLib.Reparametrize_s(0.0, 1.0, vk)
        bs.SetUKnots(uk)
        bs.SetVKnots(vk)
        made = BRepBuilderAPI_MakeFace(bs, 1e-7)
        return made.Face() if made.IsDone() else None
    except Exception:  # noqa: BLE001 - an OCCT Standard_Failure: no bounded start, the plate starts from its points
        return None


def _inside_points(face: Any) -> list[Any]:
    """The face's own inside points (the UV grid of `quality._face_samples`, without its vertices)."""
    from OCP.TopAbs import TopAbs_VERTEX

    from meshpipeline.cad.repair_v4.ops.quality import _face_samples

    return _face_samples(face)[len(_sub(face, TopAbs_VERTEX)):]


def _pcurve_on(edge: Any, face: Any) -> Any | None:
    """`edge`'s pcurve on `face` re-parametrised to the edge's own 3D range, or None."""
    from OCP.BRep import BRep_Tool
    from OCP.Geom2d import Geom2d_TrimmedCurve
    from OCP.Geom2dConvert import Geom2dConvert
    from OCP.TopAbs import TopAbs_FORWARD
    from OCP.TopoDS import TopoDS

    fwd = TopoDS.Edge_s(edge.Oriented(TopAbs_FORWARD))
    face_f = TopoDS.Face_s(face.Oriented(TopAbs_FORWARD))
    got = BRep_Tool.CurveOnSurface_s(fwd, face_f, 0.0, 0.0)
    c2d = got[0] if isinstance(got, tuple) else got
    if c2d is None:
        return None
    first, last = BRep_Tool.Range_s(fwd, face_f)
    lo, hi = BRep_Tool.Range_s(fwd)
    if abs(first - lo) < 1e-12 and abs(last - hi) < 1e-12:
        return c2d
    return _reparametrized(Geom2dConvert.CurveToBSplineCurve_s(Geom2d_TrimmedCurve(c2d, first, last)), lo, hi)


def _face_kind() -> Any:
    from OCP.TopAbs import TopAbs_FACE

    return TopAbs_FACE


def _has_pcurve(edge: Any, face: Any) -> bool:
    from OCP.BRep import BRep_Tool

    got = BRep_Tool.CurveOnSurface_s(edge, face, 0.0, 0.0)
    c = got[0] if isinstance(got, tuple) else got
    return c is not None


def _rebuilt_face(face: Any, surface: Any, location: Any, swap: list, drop: Any) -> tuple[Any, list[Any], list[Any]]:
    """`face` (FORWARD) rebuilt on `surface`/`location`: each wire with `drop` left out and every edge in `swap`
    ((old edge, new edge) pairs, both FORWARD) put in its place with the same orientation. (face, outer edges, inner
    edges) - the edges as they are in the new wires."""
    from OCP.BRep import BRep_Builder, BRep_Tool
    from OCP.BRepTools import BRepTools
    from OCP.TopoDS import TopoDS, TopoDS_Face, TopoDS_Wire

    builder = BRep_Builder()
    new = TopoDS_Face()
    builder.MakeFace(new, surface, location, BRep_Tool.Tolerance_s(face))
    outer_old = BRepTools.OuterWire_s(face)
    outer: list[Any] = []
    inner: list[Any] = []
    for w in _children(face):
        wire = TopoDS_Wire()
        builder.MakeWire(wire)
        edges = []
        for e in _children(w):
            if e.IsSame(drop):
                continue
            hit = next((n for o, n in swap if e.IsSame(o)), None)
            piece = hit.Oriented(e.Orientation()) if hit is not None else e
            builder.Add(wire, piece)
            edges.append(TopoDS.Edge_s(piece))
        wire.Closed(True)
        builder.Add(new, wire.Oriented(w.Orientation()))
        (outer if w.IsSame(outer_old) else inner).extend(edges)
    return new, outer, inner


def _max_dist(points: list[Any], onto: Any) -> float | None:
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape

    worst = None
    for p in points:
        d = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(p).Vertex(), onto)
        if d.IsDone():
            worst = d.Value() if worst is None else max(worst, d.Value())
    return None if worst is None else float(worst)


def _plan(shape: Any, edge: Any) -> tuple[Any, Any, list, list[Any], Any, Any] | str:
    """(v1, v2, the edges that met the short edge - (edge FORWARD, first end moves, last end moves) -, the faces round
    it, the edge -> faces map, those faces as a map), or why the edge cannot be collapsed."""
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_FORWARD, TopAbs_VERTEX
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape

    if BRep_Tool.Degenerated_s(edge):
        return "degenerate: the edge has no length to remove"
    v1, v2 = _ends(edge)
    if v1.IsSame(v2):
        return "closed: the edge starts and ends at one vertex (a loop is a face's boundary, not a short edge)"
    efmap, vemap = TopTools_IndexedDataMapOfShapeListOfShape(), TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, efmap)
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_VERTEX, TopAbs_EDGE, vemap)
    own_faces = _faces_of(efmap, edge)
    if _is_seam_anywhere(edge, own_faces):
        return "seam: the edge closes a periodic face on itself"
    moved: list[tuple[Any, bool, bool]] = []
    seen = TopTools_IndexedMapOfShape()
    for v in (v1, v2):
        for e in vemap.FindFromKey(v):
            ed = TopoDS.Edge_s(e)
            if ed.IsSame(edge) or seen.Contains(ed):
                continue
            seen.Add(ed)
            if BRep_Tool.Degenerated_s(ed):
                return "degenerate_neighbour: a degenerate edge (a pole) meets the short edge"
            a, b = _ends(ed)
            at_a, at_b = a.IsSame(v1) or a.IsSame(v2), b.IsSame(v1) or b.IsSame(v2)
            if at_a and at_b:
                return ("would_close: another edge also joins the short edge's two vertices; collapsing would leave it "
                        "a loop")
            moved.append((TopoDS.Edge_s(ed.Oriented(TopAbs_FORWARD)), at_a, at_b))
    affected = TopTools_IndexedMapOfShape()
    for f in own_faces:
        affected.Add(f)
    for ed, _, _ in moved:
        faces = _faces_of(efmap, ed)
        if _is_seam_anywhere(ed, faces):
            return "seam_neighbour: an edge meeting the short edge is a seam of a periodic face"
        for f in faces:
            affected.Add(f)
    faces = [TopoDS.Face_s(affected.FindKey(i)) for i in range(1, affected.Extent() + 1)]
    return v1, v2, moved, faces, efmap, affected


def _common_point(start: Any, surfaces: list[Any]) -> Any:
    """The point nearest `start` that lies on as many of `surfaces` as it can: projected onto each in turn,
    `COMMON_ROUNDS` times (alternating projections). Where the faces round a short edge meet in one point - a tiny
    edge between two nearly coplanar faces - every face keeps its own surface and nothing is re-fitted: measured on
    the sliver set, the plate could not hold a large plane's many edges within `FIT_EDGE_GAP_MM` (gaps of 0.05-20 mm
    on 20-edge planes), so a point that keeps those planes is what makes the collapse possible."""
    from OCP.ShapeAnalysis import ShapeAnalysis_Surface

    point = start
    projectors = [ShapeAnalysis_Surface(x) for x in surfaces]
    for _ in range(COMMON_ROUNDS):
        for sas in projectors:
            uv = sas.ValueOfUV(point, 1e-9)
            point = sas.Value(uv)
    return point


def collapse_one(shape: Any, edge: Any, max_move_mm: float) -> tuple[Any, Any, dict] | str:
    """Remove `edge` from `shape` for real (module doc). (new shape, `lookup`: old sub-shape -> what it became, a null
    shape when removed - the edge itself is -, and the measurement), or WHY NOT in words. `shape` is never touched:
    each try works on a copy (settling tolerances and adding pcurves edits the shared edges in place)."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
    from OCP.TopoDS import TopoDS

    plan = _plan(shape, edge)
    if isinstance(plan, str):
        return plan
    v1, v2, _moved, faces, _efmap, _affected = plan
    surfaces = [BRep_Tool.Surface_s(f) for f in faces]
    curve = BRepAdaptor_Curve(edge)
    mid = curve.Value(0.5 * (curve.FirstParameter() + curve.LastParameter()))
    p1, p2 = _pnt(v1), _pnt(v2)
    candidates = []
    for name, p in (("midpoint", mid), ("first_end", p1), ("last_end", p2), ("common", _common_point(mid, surfaces))):
        off = sum(1 for s in surfaces if _gap(p, s) > KEEP_TOL_MM)
        candidates.append((off, max(p.Distance(p1), p.Distance(p2)), name, p))
    candidates.sort(key=lambda c: (c[0], c[1]))
    why: list[str] = []
    for _off, shift, name, point in candidates:
        if shift > max_move_mm:
            why.append(f"{name}: moves a vertex {shift:.4g} mm, over {max_move_mm:.4g}")
            continue
        copier = BRepBuilderAPI_Copy(shape, False, False)
        work = copier.Shape()
        mine = TopoDS.Edge_s(copier.ModifiedShape(edge))
        wplan = _plan(work, mine)
        if isinstance(wplan, str):
            why.append(f"{name}: {wplan}")
            continue
        got = _collapse_at(work, mine, point, *wplan, max_move_mm)
        if isinstance(got, str):
            why.append(f"{name}: {got}")
            continue
        new, context, measured = got
        measured.update(at=name, vertex_shift_mm=round(shift, 9))

        def lookup(sub: Any, copier: Any = copier, context: Any = context) -> Any:
            return context.Apply(copier.ModifiedShape(sub))

        return new, lookup, measured
    return "; ".join(why)


def _curve_gap(edge: Any, face: Any) -> float:
    """The farthest the edge's 3D curve is from its pcurve on `face` lifted onto the face's surface (mm), sampled."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Curve2d, BRepAdaptor_Surface

    c3, c2, surface = BRepAdaptor_Curve(edge), BRepAdaptor_Curve2d(edge, face), BRepAdaptor_Surface(face, False)
    a, b = c3.FirstParameter(), c3.LastParameter()
    worst = 0.0
    for k in range(2 * EDGE_SAMPLES + 1):
        t = a + (b - a) * k / (2 * EDGE_SAMPLES)
        uv = c2.Value(t)
        worst = max(worst, surface.Value(uv.X(), uv.Y()).Distance(c3.Value(t)))
    return worst


def _collapse_at(shape: Any, edge: Any, point: Any, v1: Any, v2: Any, moved: list, faces: list[Any], efmap: Any,
                 affected: Any, max_move_mm: float) -> tuple[Any, Any, dict] | str:
    from OCP.BRep import BRep_Builder, BRep_Tool
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepLib import BRepLib
    from OCP.ShapeBuild import ShapeBuild_ReShape
    from OCP.ShapeFix import ShapeFix_Edge
    from OCP.TopAbs import TopAbs_FORWARD
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS, TopoDS_Compound, TopoDS_Vertex
    from OCP.TopTools import TopTools_IndexedMapOfShape

    # the tolerances round the edge as the part had them, read before anything below settles one in place
    had = _max_tolerance(_compound_of(faces))
    builder = BRep_Builder()
    vnew = TopoDS_Vertex()
    builder.MakeVertex(vnew, point, 1e-7)
    swap: list[tuple[Any, Any]] = []
    bent: list[list[tuple[Any, Any]]] = []          # per moved edge: [(the face it was lifted from, the pcurve)]
    moved_map = TopTools_IndexedMapOfShape()
    for ed, at_a, _at_b in moved:
        a, b = _ends(ed)
        pcs = [(f, _bent_pcurve(ed, f, at_a, point)) for f in _faces_of(efmap, ed)]
        if any(pc is None for _f, pc in pcs):
            return "no_pcurve: an edge meeting the short edge has no curve on one of its faces"
        curve, host = None, []
        for f, pc in pcs:
            if _gap(point, BRep_Tool.Surface_s(f)) <= KEEP_TOL_MM:
                curve = _lifted(pc, f)          # on a face that keeps its surface: the new edge lies exactly on it
                if curve is not None:
                    host = [(f, pc)]
                    break
        if curve is None:
            curve = _bent_in_space(ed, at_a, point)
        if curve is None:
            return "no_curve: an edge meeting the short edge has no curve to bend"
        c3d, lo, hi = curve
        swap.append((ed, _make_edge(c3d, lo, hi, vnew if at_a else a, b if at_a else vnew)))
        bent.append(host)
        moved_map.Add(ed)

    rebuilt: list[tuple[Any, Any, bool]] = []       # (old face FORWARD, new face, re-fitted)
    fill_pcurves: list[tuple[Any, Any, Any]] = []   # (new face, bound edge, its pcurve from the plate)
    for face in faces:
        fwd = TopoDS.Face_s(face.Oriented(TopAbs_FORWARD))
        loc = TopLoc_Location()
        surface = BRep_Tool.Surface_s(fwd, loc)
        located = BRep_Tool.Surface_s(fwd)
        own = TopTools_IndexedMapOfShape()
        for x in _sub(fwd, _edge_kind()):
            own.Add(x)
        if all(_gap(p, located) <= KEEP_TOL_MM for o, n in swap if own.Contains(o) for p in _edge_points(n)):
            new_face, _outer, _inner = _rebuilt_face(fwd, surface, loc, swap, edge)
            rebuilt.append((fwd, new_face, False))
            continue
        if any(BRep_Tool.IsClosed_s(TopoDS.Edge_s(x), fwd) for x in _sub(fwd, _edge_kind())):
            return "no_fit: a face round the short edge closes on itself (a seam) and cannot be re-fitted"
        _probe, outer, inner = _rebuilt_face(fwd, surface, loc, swap, edge)
        fitted = _refit_surface(fwd, outer, inner, moved_map, efmap, affected)
        if fitted is None:
            return "no_fit: a face round the short edge could not be re-fitted to its new boundary"
        new_face, _outer, _inner = _rebuilt_face(fwd, fitted[0], TopLoc_Location(), swap, edge)
        rebuilt.append((fwd, new_face, True))
        fill_pcurves.extend((new_face, e, pc) for e, pc in fitted[1])
    for _old, new_face, _fit in rebuilt:
        if not _sub(new_face, _edge_kind()):
            return "empty_face: a face would be left with no edge"

    # pcurves: a moved edge keeps the bent pcurve it was lifted from on that face; on a re-fitted face every bound
    # takes the plate's own 2D curve of it; anything else (a moved edge on its other kept face, an inner wire's edge on
    # a re-fitted face) is projected
    refit = [n for _o, n, fit in rebuilt if fit]
    for (_old_e, new_e), pcs in zip(swap, bent, strict=True):
        lo, hi = BRep_Tool.Range_s(new_e)
        for f_old, pc in pcs:
            target = next((n for o, n, fit in rebuilt if o.IsSame(f_old) and not fit), None)
            if target is not None:
                builder.UpdateEdge(new_e, _reparametrized(pc, lo, hi), target, 1e-7)
    for new_face, e, pc in fill_pcurves:
        mine = next((n for o, n in swap if o.IsSame(e) or n.IsSame(e)), e)
        builder.UpdateEdge(TopoDS.Edge_s(mine), pc, new_face, BRep_Tool.Tolerance_s(mine))
    fix = ShapeFix_Edge()
    for _old, new_face, _fit in rebuilt:
        for x in _sub(new_face, _edge_kind()):
            if not _has_pcurve(TopoDS.Edge_s(x), new_face):
                fix.FixAddPCurve(TopoDS.Edge_s(x), new_face, False, KEEP_TOL_MM)
    for _old_e, new_e in swap:
        BRepLib.SameParameter_s(new_e, 1e-7, True)
    fit_gap = 0.0
    for new_face in refit:
        for x in _sub(new_face, _edge_kind()):
            e = TopoDS.Edge_s(x)
            if any(e.IsSame(n) for _o, n in swap):
                continue
            gap = _curve_gap(e, new_face)
            fit_gap = max(fit_gap, gap)
            if gap > BRep_Tool.Tolerance_s(e):
                BRepLib.SameParameter_s(e, gap, True)
    if fit_gap > FIT_EDGE_GAP_MM:
        return (f"loose_fit: the re-fitted surface misses the face's unchanged boundary by {fit_gap:.3g} mm (over "
                f"{FIT_EDGE_GAP_MM:g})")
    for _old, new_face, _fit in rebuilt:
        for x in _sub(new_face, _edge_kind()):
            e = TopoDS.Edge_s(x)
            if any(e.IsSame(n) for _o, n in swap):
                gap = _curve_gap(e, new_face)
                if gap > 0.5 * BRep_Tool.Tolerance_s(e):
                    builder.UpdateEdge(e, 2.0 * gap)
    group = TopoDS_Compound()
    builder.MakeCompound(group)
    for _old, new_face, _fit in rebuilt:
        builder.Add(group, new_face)
    BRepLib.UpdateTolerances_s(group, False)
    for _old, new_face, _fit in rebuilt:
        if not BRepCheck_Analyzer(new_face).IsValid():
            return "invalid_face: a rebuilt face round the short edge fails BRepCheck"
    grown = _max_tolerance(group)
    if grown > max(MAX_NEW_TOLERANCE_MM, had):
        return (f"tolerance: a rebuilt edge or vertex needs a {grown:.3g} mm tolerance (over "
                f"{MAX_NEW_TOLERANCE_MM:g} mm): the new geometry does not meet")

    context = ShapeBuild_ReShape()
    context.Remove(edge)
    for old_e, new_e in swap:
        context.Replace(old_e, new_e)
    for old_f, new_f, _fit in rebuilt:
        context.Replace(old_f, new_f)
    new = context.Apply(shape)
    crossing = _crossings_added(shape, [o for o, _n, _f in rebuilt], [n for _o, n, _f in rebuilt], context)
    if crossing:
        return crossing

    # the movement: the vertices' shift, the old moved edges against their replacements, the rebuilt faces
    worst = max(point.Distance(_pnt(v1)), point.Distance(_pnt(v2)))
    for old_e, new_e in swap:
        d = _max_dist(_edge_points(old_e), new_e)
        if d is None:
            return "unmeasured: a moved edge's shift could not be measured"
        worst = max(worst, d)
    from meshpipeline.cad.repair_v4.ops.quality import _face_samples

    for old_f, new_f, _fit in rebuilt:
        d = _max_dist(_face_samples(old_f), new_f)
        if d is None:
            return "unmeasured: a rebuilt face's shift could not be measured"
        worst = max(worst, d)
    if worst > max_move_mm:
        return f"moved {worst:.4g} mm, over the {max_move_mm:.4g} mm the collapse may move the part"
    refitted = sum(1 for *_x, fit in rebuilt if fit)
    return new, context, {"old_to_new": worst, "faces_refitted": refitted, "faces_kept": len(rebuilt) - refitted,
                          "edges_moved": len(swap), "fit_gap_mm": fit_gap}


def _max_tolerance(shape: Any) -> float:
    from OCP.ShapeAnalysis import ShapeAnalysis_ShapeTolerance
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_VERTEX

    measure = ShapeAnalysis_ShapeTolerance()
    return max(float(measure.Tolerance(shape, 1, TopAbs_VERTEX)), float(measure.Tolerance(shape, 1, TopAbs_EDGE)))


def _compound_of(shapes: list[Any]) -> Any:
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    out, builder = TopoDS_Compound(), BRep_Builder()
    builder.MakeCompound(out)
    for x in shapes:
        builder.Add(out, x)
    return out


def _self_crossings(shape: Any) -> int:
    """How many interferences OCCT's self-intersection check (`BOPAlgo_ArgumentAnalyzer`, SelfInterMode - the check
    layer 1's `self_intersection` runs on a solid) finds in `shape`."""
    from OCP.BOPAlgo import BOPAlgo_ArgumentAnalyzer

    analyzer = BOPAlgo_ArgumentAnalyzer()
    analyzer.SetShape1(shape)
    analyzer.ArgumentTypeMode = False
    analyzer.SmallEdgeMode = False
    analyzer.RebuildFaceMode = False
    analyzer.TangentMode = False
    analyzer.MergeVertexMode = False
    analyzer.MergeEdgeMode = False
    analyzer.ContinuityMode = False
    analyzer.CurveOnSurfaceMode = False
    analyzer.SelfInterMode = True
    analyzer.Perform()
    return sum(1 for _r in analyzer.GetCheckResult()) if analyzer.HasFaulty() else 0


def _crossings_added(shape: Any, old_faces: list[Any], new_faces: list[Any], context: Any) -> str | None:
    """Why the rebuilt faces cross something the old ones did not, or None. Checked LOCALLY, as layer 1 would on the
    solid: the rebuilt faces together with every face whose box meets theirs, against the same neighbourhood before.
    A vertex grown past its neighbour, a bent edge pushed through a face next to it, a re-fitted surface that bulges
    into one: measured on the sliver set (45 of 102 first-version collapses added layer 1's self_intersection)."""
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.TopAbs import TopAbs_FACE

    box = Bnd_Box()
    for f in new_faces:
        BRepBndLib.Add_s(f, box)
    box.Enlarge(max(MAX_NEW_TOLERANCE_MM, 1e-3))
    near = []
    for f in _sub(shape, TopAbs_FACE):
        if any(f.IsSame(o) for o in old_faces):
            continue
        fb = Bnd_Box()
        BRepBndLib.Add_s(f, fb)
        if not fb.IsOut(box):
            near.append(f)
        if len(near) > MAX_NEAR_FACES:
            return None         # too crowded to check locally: layer 1 checks the whole solid
    before = _self_crossings(_compound_of([*old_faces, *near]))
    after = _self_crossings(_compound_of([*new_faces, *(context.Apply(f) for f in near)]))
    if after > before:
        return (f"crossing: the rebuilt faces cross their neighbourhood ({after} self-intersection(s) where the part "
                f"had {before})")
    return None


def _edge_kind() -> Any:
    from OCP.TopAbs import TopAbs_EDGE

    return TopAbs_EDGE
