# Responsibility: SHMESH-144 - a mid-surface's (or a surface model's) edges joined where nothing but the CAD stops
# them: before a shell is meshed, each run of edges that meet at points joining exactly two edges, both edges bounding
# the same faces and running on smoothly, is made one edge (the same curve, end to end), so the mesh need not stop at
# those points.
"""SHMESH-144: SHORT CAD EDGES DO NOT PIN THE SHELL MESH.

A mid-surface is sewn from pairs of skin faces; each mid face's boundary is cut wherever a skin face's was, so a face
of a few square centimetres can have 30-60 edges, many under a millimetre. Every model point is a mesh node, so each
short edge pinned nodes a fraction of the element size apart and the quad mesher filled the face round them with small
quads: on a customer part the faces holding most of the edges under half the size asked had 17-64 edges each, the
shortest a hundredth of the size.

Here a model point is dropped when
  * exactly two edges meet at it (no third edge: a junction, a branch or a corner of a third face stays),
  * both edges bound the same faces (one face for a free edge, the same two for a shared one),
  * the line runs on smoothly through it (turning under JOIN_TURN degrees),
  * not two arcs of a hole's rim (an inner loop's circles: the washer step reads them, SHMESH-45),
and each run of edges through such points is made one edge: their curves joined end to end into one B-spline (the
same points, to JOIN_TOL), between the run's two end points. A run that would close on itself keeps its two sharpest
points. Faces, their surfaces, their order and every other edge are kept; the faces' areas are checked unchanged.
Any failure leaves the model as it was (the record says why).
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np

#: on/off
JOIN = True
#: (a point is dropped only where the line turns by less than this many degrees)
JOIN_TURN = 10.0
#: (the pieces' ends meet within their own tolerance, at least JOIN_TOL mm; each face's area is kept to JOIN_AREA_TOL of
#: itself - a check the faces were rebuilt whole, not of the shape: that is JOIN_GAP, below)
JOIN_TOL = 1e-4
JOIN_AREA_TOL = 1e-3
#: (the most two pieces' ends may be apart to be joined, and the joined curve from any piece, mm)
JOIN_GAP = 0.05


def _items(lst) -> list:
    return list(lst)


def _concat(pieces: list, dim: int, tol: float | None, gap=None):
    """B-spline pieces [(curve, forward)] joined end to end into one (degrees raised to the highest; each piece's
    parameter shifted on from the last's end, never scaled; one pole where two meet). Their ends must meet within
    `tol` (3D) or, on a face, `gap(a, b)` of the end points under JOIN_GAP. Rational pieces are not joined."""
    from OCP.Geom import Geom_BSplineCurve
    from OCP.Geom2d import Geom2d_BSplineCurve
    from OCP.gp import gp_Pnt, gp_Pnt2d
    from OCP.TColgp import TColgp_Array1OfPnt, TColgp_Array1OfPnt2d
    from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal

    deg = max(int(c.Degree()) for c, _f in pieces)
    K: list[float] = []
    P: list = []
    for c, fwd in pieces:
        if c.IsRational():
            raise ValueError("a rational piece")
        if c.Degree() < deg:
            c.IncreaseDegree(deg)
        n = c.NbPoles()
        poles = [c.Pole(i + 1) for i in range(n)]
        pts = np.asarray([[q.X(), q.Y(), q.Z()] if dim == 3 else [q.X(), q.Y()] for q in poles])
        kn = [c.Knot(i + 1) for i in range(c.NbKnots())]
        mults = [c.Multiplicity(i + 1) for i in range(c.NbKnots())]
        flat = np.repeat(np.asarray(kn), np.asarray(mults))
        if not fwd:
            flat = (flat[0] + flat[-1]) - flat[::-1]
            pts = pts[::-1]
        if not K:
            K, P = list(flat), list(pts)
            continue
        a, b = P[-1], pts[0]
        d = float(np.linalg.norm(a - b)) if dim == 3 else float(gap(a, b))
        if d > (float(tol or 0.0) if dim == 3 else JOIN_GAP):
            raise ValueError("pieces do not meet" + ("" if dim == 3 else " on a face"))
        end = K[-1]
        flat = flat - flat[0] + end
        P[-1] = 0.5 * (a + b)
        K = K[:-(deg + 1)] + [end] * deg + list(flat[deg + 1:])
        P += list(pts[1:])
    uk: list[float] = []
    mu: list[int] = []
    for k in K:
        if uk and abs(k - uk[-1]) <= 1e-12 * max(1.0, abs(k)):
            mu[-1] += 1
        else:
            uk.append(float(k))
            mu.append(1)
    ka, ma = TColStd_Array1OfReal(1, len(uk)), TColStd_Array1OfInteger(1, len(uk))
    for i, (k, m) in enumerate(zip(uk, mu, strict=True)):
        ka.SetValue(i + 1, k)
        ma.SetValue(i + 1, m)
    if dim == 3:
        pa = TColgp_Array1OfPnt(1, len(P))
        for i, q in enumerate(P):
            pa.SetValue(i + 1, gp_Pnt(*map(float, q)))
        return Geom_BSplineCurve(pa, ka, ma, deg)
    pa2 = TColgp_Array1OfPnt2d(1, len(P))
    for i, q in enumerate(P):
        pa2.SetValue(i + 1, gp_Pnt2d(*map(float, q)))
    return Geom2d_BSplineCurve(pa2, ka, ma, deg)


def join_smooth_edges(src: Path | str, out: Path | str) -> dict:
    """SHMESH-144 (module notes): the model in `src` (BREP) with its smooth runs of edges joined, written to `out`.
    Returns {"joined": points dropped, "runs": edges made, "edges": [before, after], "why": ...}; "joined" 0 and no
    file written when nothing was joined or the join failed."""
    from OCP.BRep import BRep_Builder, BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepGProp import BRepGProp
    from OCP.BRepLib import BRepLib
    from OCP.BRepTools import BRepTools
    from OCP.Geom import Geom_TrimmedCurve
    from OCP.Geom2d import Geom2d_TrimmedCurve
    from OCP.Geom2dConvert import Geom2dConvert
    from OCP.GeomAbs import GeomAbs_Circle
    from OCP.GeomAPI import GeomAPI_ProjectPointOnCurve
    from OCP.GeomConvert import GeomConvert
    from OCP.gp import gp_Pnt, gp_Vec
    from OCP.GProp import GProp_GProps
    from OCP.ShapeBuild import ShapeBuild_ReShape
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_FORWARD, TopAbs_VERTEX, TopAbs_WIRE
    from OCP.TopExp import TopExp, TopExp_Explorer
    from OCP.TopoDS import TopoDS, TopoDS_Shape
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape

    rec: dict = {"joined": 0, "runs": 0}
    shape = TopoDS_Shape()
    if not BRepTools.Read_s(shape, str(src), BRep_Builder()):
        rec["why"] = "not read"
        return rec
    emap, fmap, vmap = TopTools_IndexedMapOfShape(), TopTools_IndexedMapOfShape(), TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_EDGE, emap)
    TopExp.MapShapes_s(shape, TopAbs_FACE, fmap)
    TopExp.MapShapes_s(shape, TopAbs_VERTEX, vmap)
    e2f = TopTools_IndexedDataMapOfShapeListOfShape()
    v2e = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, e2f)
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_VERTEX, TopAbs_EDGE, v2e)
    n_e = emap.Extent()
    rec["edges"] = [n_e, n_e]

    def faces_of(e) -> frozenset:
        return frozenset(fmap.FindIndex(f) for f in _items(e2f.FindFromKey(e)))

    # (edges on a hole's rim: any edge of a face's inner loop)
    rim: set[int] = set()
    for i in range(1, fmap.Extent() + 1):
        face = TopoDS.Face_s(fmap.FindKey(i))
        outer = BRepTools.OuterWire_s(face)
        ex = TopExp_Explorer(face, TopAbs_WIRE)
        while ex.More():
            w = ex.Current()
            if not w.IsSame(outer):
                ee = TopExp_Explorer(w, TopAbs_EDGE)
                while ee.More():
                    rim.add(emap.FindIndex(ee.Current()))
                    ee.Next()
            ex.Next()

    def circle(ei: int) -> bool:
        return BRepAdaptor_Curve(TopoDS.Edge_s(emap.FindKey(ei))).GetType() == GeomAbs_Circle

    def ends(ei: int) -> tuple[int, int]:
        e = TopoDS.Edge_s(emap.FindKey(ei))
        return vmap.FindIndex(TopExp.FirstVertex_s(e)), vmap.FindIndex(TopExp.LastVertex_s(e))

    def tangent_away(ei: int, vi: int):
        e = TopoDS.Edge_s(emap.FindKey(ei))
        v = TopoDS.Vertex_s(vmap.FindKey(vi))
        c = BRepAdaptor_Curve(e)
        u = BRep_Tool.Parameter_s(v, e)
        p, d = gp_Pnt(), gp_Vec()
        c.D1(u, p, d)
        if d.Magnitude() < 1e-12:
            return None
        d.Normalize()
        first = ends(ei)[0] == vi
        return d if first else d.Reversed()

    # each point that may be dropped: (its two edges, its turn)
    ok: dict[int, tuple[int, int, float]] = {}
    for vi in range(1, vmap.Extent() + 1):
        es = sorted({emap.FindIndex(e) for e in _items(v2e.FindFromKey(vmap.FindKey(vi)))})
        if len(es) != 2 or (es[0] in rim and es[1] in rim and circle(es[0]) and circle(es[1])):
            continue
        a, b = es
        if vi in ends(a) and ends(a)[0] == ends(a)[1] or ends(b)[0] == ends(b)[1]:
            continue                            # (a closed edge)
        ea, eb = emap.FindKey(a), emap.FindKey(b)
        if faces_of(ea) != faces_of(eb) or not faces_of(ea):
            continue
        ta, tb = tangent_away(a, vi), tangent_away(b, vi)
        if ta is None or tb is None:
            continue
        turn = math.degrees(math.acos(max(-1.0, min(1.0, -ta.Dot(tb)))))
        if turn < JOIN_TURN:
            ok[vi] = (a, b, turn)

    def runs_of(points: dict) -> list[list[int]]:
        parent: dict = {}

        def root(x):
            parent.setdefault(x, x)
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        for a, b, _t in points.values():
            parent[root(a)] = root(b)
        groups: dict[int, list[int]] = {}
        for a, b, _t in points.values():
            for x in (a, b):
                groups.setdefault(root(x), [])
                if x not in groups[root(x)]:
                    groups[root(x)].append(x)
        return list(groups.values())

    # (a run that closes on itself keeps its two sharpest points)
    for _round in range(3):
        closed = False
        for g in runs_of(ok):
            inner = [vi for vi, (a, b, _t) in ok.items() if a in g]
            vs = {v for ei in g for v in ends(ei)}
            if len(inner) >= len(vs):
                closed = True
                for vi in sorted(inner, key=lambda v: -ok[v][2])[:2]:
                    del ok[vi]
        if not closed:
            break
    runs = [g for g in runs_of(ok) if len(g) >= 2]
    if not runs:
        rec["why"] = "no smooth points"
        return rec
    def _joined_edge(order: list, v_start: int, v_end: int, tol: float):
        """One edge for a run: its 3D curves joined end to end, and on each of its faces its curves there joined the
        same way (each piece shifted on, never scaled: the joined curve and its curves on the faces keep one
        parameter - the pieces' own, run on)."""
        faces = [TopoDS.Face_s(f) for f in _items(e2f.FindFromKey(emap.FindKey(order[0][0])))]
        p3: list = []
        p2: list[list] = [[] for _f in faces]
        for ei, fwd in order:
            e = TopoDS.Edge_s(emap.FindKey(ei))
            c = BRepAdaptor_Curve(e)
            f_, l_ = c.FirstParameter(), c.LastParameter()
            p3.append((GeomConvert.CurveToBSplineCurve_s(Geom_TrimmedCurve(BRep_Tool.Curve_s(e, 0.0, 0.0), f_, l_)), fwd))
            for k, face in enumerate(faces):
                c2 = BRep_Tool.CurveOnSurface_s(e, face, 0.0, 0.0)
                if c2 is None:
                    raise ValueError("a piece has no curve on its face")
                p2[k].append((Geom2dConvert.CurveToBSplineCurve_s(Geom2d_TrimmedCurve(c2, f_, l_)), fwd))
        c3 = _concat(p3, 3, tol)
        # (how far the joined curve is from the pieces, mm: each piece sampled)
        dev = 0.0
        for ei, _fwd in order:
            c = BRepAdaptor_Curve(TopoDS.Edge_s(emap.FindKey(ei)))
            for k in range(11):
                q = c.Value(c.FirstParameter() + (c.LastParameter() - c.FirstParameter()) * k / 10.0)
                pr = GeomAPI_ProjectPointOnCurve(q, c3)
                dev = max(dev, pr.LowerDistance() if pr.NbPoints() else math.inf)
        if dev > JOIN_GAP:
            raise ValueError(f"the joined curve leaves the pieces by {dev:.3f} mm")
        devs.append(dev)
        v0, v1 = TopoDS.Vertex_s(vmap.FindKey(v_start)), TopoDS.Vertex_s(vmap.FindKey(v_end))
        mk = BRepBuilderAPI_MakeEdge(c3, v0, v1, c3.FirstParameter(), c3.LastParameter())
        if not mk.IsDone():
            raise ValueError("edge not made")
        new = mk.Edge()
        bb = BRep_Builder()
        for face, pcs in zip(faces, p2, strict=True):
            srf = BRep_Tool.Surface_s(face)
            c2 = _concat(pcs, 2, None, lambda a, b, srf=srf: srf.Value(a[0], a[1]).Distance(srf.Value(b[0], b[1])))
            bb.UpdateEdge(new, c2, face, tol)
        bb.SameRange(new, True)
        bb.SameParameter(new, False)
        BRepLib.SameParameter_s(new, tol)
        if BRep_Tool.Tolerance_s(new) > JOIN_GAP:
            raise ValueError("the curves on a face do not follow the edge")
        return new

    devs: list[float] = []
    made = []
    for g in runs:
        gset = set(g)
        # (walk the run from an end: an end point is one not dropped)
        deg: dict[int, int] = {}
        for ei in g:
            for v in ends(ei):
                deg[v] = deg.get(v, 0) + 1
        start_v = next((v for v, k in deg.items() if k == 1), None)
        if start_v is None:
            continue
        order, v, left = [], start_v, set(gset)
        while left:
            nxt = next((ei for ei in left if v in ends(ei)), None)
            if nxt is None:
                break
            fwd = ends(nxt)[0] == v
            order.append((nxt, fwd))
            left.discard(nxt)
            v = ends(nxt)[1] if fwd else ends(nxt)[0]
        if left:
            continue
        # (the pieces meet within their points' own tolerance - a sewn model's - and never more than JOIN_GAP)
        tol = JOIN_TOL
        for ei, _f in order:
            tol = max(tol, 2.0 * BRep_Tool.Tolerance_s(TopoDS.Edge_s(emap.FindKey(ei))))
            for vv in ends(ei):
                tol = max(tol, 2.0 * BRep_Tool.Tolerance_s(TopoDS.Vertex_s(vmap.FindKey(vv))))
        tol = min(tol, JOIN_GAP)
        # (cut where two pieces' ends are further apart than that: each part a run of its own)
        verts = [start_v]
        for ei, fwd in order:
            verts.append(ends(ei)[1] if fwd else ends(ei)[0])

        def end_pt(ei: int, at_end: bool):
            c = BRepAdaptor_Curve(TopoDS.Edge_s(emap.FindKey(ei)))
            return c.Value(c.LastParameter() if at_end else c.FirstParameter())

        parts, cur = [], [0]
        for k in range(1, len(order)):
            (ea, fa), (eb, fb) = order[k - 1], order[k]
            if end_pt(ea, fa).Distance(end_pt(eb, not fb)) > tol:
                parts.append(cur)
                cur = []
            cur.append(k)
        parts.append(cur)
        for part in parts:
            if len(part) < 2:
                continue
            sub = [order[k] for k in part]
            try:
                new = _joined_edge(sub, verts[part[0]], verts[part[-1] + 1], tol)
            except Exception as exc:  # noqa: BLE001 - this run is left as it was
                rec.setdefault("runs_left", []).append(str(exc)[:60])
                continue
            made.append((new, sub))
    if not made:
        rec["why"] = "no run joined"
        return rec

    def props(f) -> tuple[float, np.ndarray]:
        p = GProp_GProps()
        BRepGProp.SurfaceProperties_s(f, p, 1e-7)
        c = p.CentreOfMass()
        return float(p.Mass()), np.array([c.X(), c.Y(), c.Z()])

    def faces_of_shape(sh) -> list:
        fm = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(sh, TopAbs_FACE, fm)
        return [fm.FindKey(i) for i in range(1, fm.Extent() + 1)]

    base = [props(f) for f in faces_of_shape(shape)]
    A0 = np.array([a for a, _c in base])
    C0 = np.array([c for _a, c in base])

    def changed(sh, touched: list) -> float | None:
        """The worst change of a touched face's area (and of its centre, over its size), each matched to the model's
        face by its centre (None: a face lost)."""
        if len(faces_of_shape(sh)) != len(base):
            return None
        worst = 0.0
        for f in touched:
            a, c = props(f)
            i = int(np.argmin(np.linalg.norm(C0 - c, axis=1)))
            worst = max(worst, abs(a - A0[i]) / max(abs(A0[i]), 1e-12),
                        float(np.linalg.norm(C0[i] - c)) / max(math.sqrt(abs(A0[i])), 1e-12))
        return worst

    def apply(chosen: list):
        """The model with the chosen runs joined, the joined edges' curves on their faces made; and the worst change
        of a face's area (faces in place order), or None when a face went missing or an edge is not in it."""
        reshape = ShapeBuild_ReShape()
        for new, order in chosen:
            first, fwd0 = order[0]
            # (the edge as it runs itself - forward - stands for every use of it, either way round)
            reshape.Replace(emap.FindKey(first).Oriented(TopAbs_FORWARD), new if fwd0 else new.Reversed())
            for ei, _f in order[1:]:
                reshape.Remove(emap.FindKey(ei).Oriented(TopAbs_FORWARD))
        result = reshape.Apply(shape)
        e2f2 = TopTools_IndexedDataMapOfShapeListOfShape()
        TopExp.MapShapesAndAncestors_s(result, TopAbs_EDGE, TopAbs_FACE, e2f2)
        touched = []
        for new, _o in chosen:
            if not e2f2.Contains(new):
                return result, None
            touched += _items(e2f2.FindFromKey(new))
        # (each face it touched still a valid face)
        if not all(BRepCheck_Analyzer(f).IsValid() for f in touched):
            return result, None
        return result, changed(result, touched)

    # (each run tried alone first: one whose faces change is left as it was)
    good = []
    for run in made:
        try:
            _r, worst = apply([run])
        except Exception:  # noqa: BLE001
            worst = None
        if worst is not None and worst <= JOIN_AREA_TOL:
            good.append(run)
        else:
            rec["runs_kept_cut"] = rec.get("runs_kept_cut", 0) + 1
            rec.setdefault("cut_worst", []).append(None if worst is None else float(f"{worst:.3g}"))
    if not good:
        rec["why"] = "no run joined without changing a face"
        return rec
    result, worst = apply(good)
    rec["area_change"] = worst
    if worst is None or worst > JOIN_AREA_TOL:
        return {"joined": 0, "runs": 0, "why": f"the faces changed ({worst})"}
    rec["valid"] = bool(BRepCheck_Analyzer(result).IsValid())
    emap2 = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(result, TopAbs_EDGE, emap2)
    BRepTools.Write_s(result, str(out))
    rec.update(joined=sum(len(o) - 1 for _e, o in good), runs=len(good), edges=[n_e, emap2.Extent()])
    rec["gap_mm"] = float(f"{max(devs, default=0.0):.4f}")
    return rec


# --- SHMESH-150: faces on one surface made one face ------------------------------------------------------------------


def _seamed(face) -> bool:
    """SHMESH-157: whether an OCP face is closed on itself (an edge runs twice round it: its seam)."""
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer

    seen: list = []
    ex = TopExp_Explorer(face, TopAbs_EDGE)
    while ex.More():
        e = ex.Current()
        if any(e.IsSame(x) for x in seen):
            return True
        seen.append(e)
        ex.Next()
    return False


def _ring_edges(sewn, sw, faces: list, u, nmap, new: list) -> list:
    """SHMESH-157: the edges (of the sewn model) between pieces that the merge made one face closed on itself while no
    piece was - kept, so those pieces stay apart."""
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape

    hist = u.History()
    pieces: dict[int, list] = {}
    for f in faces:
        f_s = TopoDS.Face_s(sw.ModifiedSubShape(f)) if sw.IsModifiedSubShape(f) else f
        imgs = [TopoDS.Face_s(x) for x in hist.Modified(f_s)] or ([] if hist.IsRemoved(f_s) else [f_s])
        for g in imgs:
            j = nmap.FindIndex(g) - 1
            if j >= 0:
                pieces.setdefault(j, []).append(f_s)
    rings = [ps for j, ps in pieces.items() if len(ps) > 1 and _seamed(new[j]) and not any(_seamed(x) for x in ps)]
    if not rings:
        return []
    anc = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(sewn, TopAbs_EDGE, TopAbs_FACE, anc)
    keep = []
    for ps in rings:
        for i in range(1, anc.Extent() + 1):
            owners_ = [x for x in anc.FindFromIndex(i)]
            if len(owners_) >= 2 and all(any(o.IsSame(p_) for p_ in ps) for o in owners_):
                keep.append(anc.FindKey(i))
    return keep

#: on/off: faces lying on the same surface (one plane, one cylinder, one cone, one torus, one sphere, one B-spline)
#: and meeting along edges only they share are made one face before the shell is meshed (virtual topology for the
#: CAD's own cuts: a flank cut into several faces and a sliver between them meshes as the one wall it is)
MERGE = True
#: (the faces' total area is kept to this share of itself)
MERGE_AREA_TOL = 1e-4
#: (the sewing tolerance before the merge, model units: edges this close are one edge)
MERGE_SEW = 1e-4
#: SHMESH-157: pieces that would close into a ring (a groove's fillet cut in two halves made one face closed on itself)
#: stay apart. A ring keeps a seam edge anyway - the mesh stops there as before - and a face closed on itself is one the
#: mesher cannot mesh after the quad mesher ("Impossible to mesh periodic surface") nor lay as mapped rows (no four
#: sides): lv_boss lost every fillet strip with its rings merged (triangles 28 to 104 in its fillets)
MERGE_NO_RINGS = True


def merge_same_surface(src: Path | str, owners: list, out: Path | str) -> tuple[list | None, dict]:
    """SHMESH-150: the model in `src` (BREP) with the faces on one surface that meet along edges only they share made
    one face each (OpenCASCADE's ShapeUpgrade_UnifySameDomain, faces and edges, no internal edges kept), written to
    `out`. `owners` is the sewn face of each face in order; each made face takes the owner of its largest piece.
    Returns (the new owners, record) - (None, record) when nothing was merged or the result failed a check (valid
    shape, every face owned, the area kept): the model is then meshed as it was."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepGProp import BRepGProp
    from OCP.BRepTools import BRepTools
    from OCP.GProp import GProp_GProps
    from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS, TopoDS_Shape
    from OCP.TopTools import TopTools_IndexedMapOfShape

    rec: dict = {"merged": 0}
    shape = TopoDS_Shape()
    if not BRepTools.Read_s(shape, str(src), BRep_Builder()):
        rec["why"] = "not read"
        return None, rec

    def faces_of(s):
        m = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(s, TopAbs_FACE, m)
        return m, [TopoDS.Face_s(m.FindKey(i)) for i in range(1, m.Extent() + 1)]

    def area(f) -> float:
        g = GProp_GProps()
        BRepGProp.SurfaceProperties_s(f, g)
        return float(g.Mass())

    _m0, faces = faces_of(shape)
    if len(faces) != len(owners):
        rec["why"] = f"{len(faces)} faces against {len(owners)} owners"
        return None, rec
    # (sewn first, to MERGE_SEW: faces read from a file or made apart may carry each its own copy of an edge they
    # share, and the merge sees only edges that are one)
    sw = BRepBuilderAPI_Sewing(MERGE_SEW)
    sw.Add(shape)
    sw.Perform()
    sewn = sw.SewedShape()

    def unify(keep: list):
        u_ = ShapeUpgrade_UnifySameDomain(sewn, True, True, False)
        u_.AllowInternalEdges(False)
        for e_ in keep:
            u_.KeepShape(e_)
        u_.Build()
        r_ = u_.Shape()
        return u_, r_, *faces_of(r_)

    u, res, nmap, new = unify([])
    if MERGE_NO_RINGS and len(new) < len(faces):
        keep = _ring_edges(sewn, sw, faces, u, nmap, new)
        if keep:
            rec["rings_kept"] = len(keep)
            u, res, nmap, new = unify(keep)
    rec["faces"] = [len(faces), len(new)]
    if len(new) >= len(faces):
        rec["why"] = "no two faces on one surface"
        return None, rec
    hist = u.History()
    best: dict[int, tuple[float, object]] = {}
    for f, own in zip(faces, owners, strict=True):
        f_s = TopoDS.Face_s(sw.ModifiedSubShape(f)) if sw.IsModifiedSubShape(f) else f
        imgs = [TopoDS.Face_s(x) for x in hist.Modified(f_s)] or ([] if hist.IsRemoved(f_s) else [f_s])
        a = area(f)
        for g in imgs:
            j = nmap.FindIndex(g) - 1
            if j >= 0 and (j not in best or a > best[j][0]):
                best[j] = (a, own)
    if len(best) != len(new):
        rec["why"] = f"{len(new) - len(best)} made face(s) with no piece found"
        return None, rec
    a0, a1 = sum(area(f) for f in faces), sum(area(f) for f in new)
    if abs(a1 - a0) > MERGE_AREA_TOL * max(a0, 1e-30):
        rec["why"] = f"the area moved ({a0:.6g} to {a1:.6g})"
        return None, rec
    if not BRepCheck_Analyzer(res).IsValid():
        rec["why"] = "the merged model is not valid"
        return None, rec
    BRepTools.Write_s(res, str(out))
    rec["merged"] = len(faces) - len(new)
    return [best[j][1] for j in range(len(new))], rec


#: SHMESH-151: A SLIVER IS TAKEN INTO THE FACE BESIDE IT BEFORE MESHING. A face narrower than SLIVER_SHARE x the
#: element size asked (without one, SLIVER_WALLS x its wall), whose normal turns less than SLIVER_TURN degrees across
#: it (not a fillet or a bend), is made part of the neighbour it shares the most edge length with, when that
#: neighbour is larger, of the same wall and tangent to it along those edges (within SLIVER_TURN): the neighbour's
#: surface is extended over the sliver and bounded by the two faces' outline. Kept only when every point of the
#: sliver lies within max(SLIVER_DEV_WALL x wall, SLIVER_DEV_MM) of the extended surface, the area is kept, and
#: the model stays valid; otherwise that face stays as it was. The made face keeps the larger neighbour's owner.
#: Why: SHMESH-150 joins only faces on one surface; on a part whose every face is its own B-spline (as many
#: customer files come) a 2 mm sliver and a 1 mm band down a smooth flank were meshed as strips 0.5 mm across,
#: and their spacing spread round them (915 of 1735 elements with an edge under 0.5 G on the look-alike)
SLIVER = True
SLIVER_ENV = "HEXERA_SHELL_SLIVERS"         # (lab and support: "0" turns the absorb off for a run)
SLIVER_SHARE = 0.5
SLIVER_WALLS = 1.0
SLIVER_TURN = 15.0
SLIVER_DEV_WALL = 0.1
SLIVER_DEV_MM = 0.05
SLIVER_AREA_TOL = 0.02
SLIVER_ROUNDS = 200


def _occ():
    """The OpenCASCADE names absorb_slivers uses, imported once on first use."""
    import OCP.BRep as _b
    import OCP.BRepAdaptor as _ba
    import OCP.BRepBuilderAPI as _bb
    import OCP.BRepCheck as _bc
    import OCP.BRepClass as _bcl
    import OCP.BRepGProp as _bg
    import OCP.BRepLib as _bl
    import OCP.BRepTools as _bt
    import OCP.GeomAPI as _ga
    import OCP.GeomLProp as _gl
    import OCP.gp as _g
    import OCP.GProp as _gp
    import OCP.ShapeAnalysis as _sa
    import OCP.ShapeBuild as _sb
    import OCP.ShapeFix as _sf
    import OCP.TopAbs as _ta
    import OCP.TopExp as _te
    import OCP.TopoDS as _td
    import OCP.TopTools as _tt
    return {m.__name__.split(".")[-1]: m for m in (_b, _ba, _bb, _bc, _bcl, _bg, _bl, _bt, _ga, _gl, _gp, _g, _sa, _sb,
                                                     _sf, _ta, _te, _td, _tt)}


def _sub(shape, kind) -> list:
    o = _occ()
    m = o["TopTools"].TopTools_IndexedMapOfShape()
    o["TopExp"].TopExp.MapShapes_s(shape, kind, m)
    return [m.FindKey(i) for i in range(1, m.Extent() + 1)]


def _area(f) -> float:
    o = _occ()
    g = o["GProp"].GProp_GProps()
    o["BRepGProp"].BRepGProp.SurfaceProperties_s(f, g)
    return float(g.Mass())


def _length(e) -> float:
    o = _occ()
    g = o["GProp"].GProp_GProps()
    o["BRepGProp"].BRepGProp.LinearProperties_s(e, g)
    return float(g.Mass())


def _normal_at(surf, p) -> np.ndarray | None:
    """The unit normal of `surf` at the point of it nearest `p` (None: no point found or no normal there)."""
    o = _occ()
    pr = o["GeomAPI"].GeomAPI_ProjectPointOnSurf(p, surf)
    if pr.NbPoints() == 0:
        return None
    u, v = pr.LowerDistanceParameters()
    pp = o["GeomLProp"].GeomLProp_SLProps(surf, u, v, 1, 1e-9)
    if not pp.IsNormalDefined():
        return None
    n = pp.Normal()
    return np.array([n.X(), n.Y(), n.Z()])


def _face_points(f, n: int = 7) -> list:
    """Points of face `f`: an n x n grid of its parameter box kept where inside it, and n along each of its edges."""
    o = _occ()
    TopAbs = o["TopAbs"]
    pts = []
    u0, u1, v0, v1 = o["BRepTools"].BRepTools.UVBounds_s(f)
    s = o["BRepAdaptor"].BRepAdaptor_Surface(f)
    cl = o["BRepClass"].BRepClass_FaceClassifier()
    for i in range(n):
        for j in range(n):
            u = u0 + (u1 - u0) * (i + 0.5) / n
            v = v0 + (v1 - v0) * (j + 0.5) / n
            cl.Perform(f, o["gp"].gp_Pnt2d(u, v), 1e-9)
            if cl.State() == TopAbs.TopAbs_IN:
                pts.append(s.Value(u, v))
    for e in _sub(f, TopAbs.TopAbs_EDGE):
        c = o["BRepAdaptor"].BRepAdaptor_Curve(o["TopoDS"].TopoDS.Edge_s(e))
        a, b = c.FirstParameter(), c.LastParameter()
        pts += [c.Value(a + (b - a) * k / (n - 1)) for k in range(n)]
    return pts


def _absorb_one(shape, s_face, pairs: list, walls: dict, tol: float, rec_why) -> tuple | None:
    """One sliver into its neighbour: (the new shape, its (face, owner) pairs, the neighbour's owner, the largest
    distance) or None (why counted in rec_why)."""
    o = _occ()
    TopAbs, TopoDS = o["TopAbs"], o["TopoDS"].TopoDS
    BRep_Tool = o["BRep"].BRep_Tool
    own_s = next(w for g, w in pairs if g.IsSame(s_face))
    if len(_sub(s_face, TopAbs.TopAbs_WIRE)) != 1:
        rec_why["a hole in it"] += 1
        return None
    s_f = TopoDS.Face_s(s_face)
    surf_s = BRep_Tool.Surface_s(s_f)
    pts = _face_points(s_f)
    # (how far its normal turns across it, at most: its width x its largest curvature - along a long band on a
    # cylinder the normal turns, across it hardly; across a fillet a quarter turn)
    width = 2.0 * _area(s_f) / max(sum(_length(e) for e in _sub(s_f, TopAbs.TopAbs_EDGE)), 1e-300)
    kmax = 0.0
    for p in pts:
        pr = o["GeomAPI"].GeomAPI_ProjectPointOnSurf(p, surf_s)
        if pr.NbPoints() == 0:
            continue
        u, v = pr.LowerDistanceParameters()
        pp = o["GeomLProp"].GeomLProp_SLProps(surf_s, u, v, 2, 1e-9)
        if pp.IsCurvatureDefined():
            kmax = max(kmax, abs(float(pp.MaxCurvature())), abs(float(pp.MinCurvature())))
    if math.degrees(width * kmax) > SLIVER_TURN:
        rec_why["it turns (a fillet or bend)"] += 1
        return None
    e2f = o["TopTools"].TopTools_IndexedDataMapOfShapeListOfShape()
    o["TopExp"].TopExp.MapShapesAndAncestors_s(shape, TopAbs.TopAbs_EDGE, TopAbs.TopAbs_FACE, e2f)
    share: dict[int, float] = {}
    shared: dict[int, list] = {}
    for e in _sub(s_face, TopAbs.TopAbs_EDGE):
        lst = e2f.FindFromKey(e)
        for g in list(lst):
            if g.IsSame(s_face):
                continue
            j = next((i for i, (h, _w) in enumerate(pairs) if h.IsSame(g)), None)
            if j is None:
                continue
            share[j] = share.get(j, 0.0) + _length(e)
            shared.setdefault(j, []).append(e)
    a_s = _area(s_face)
    for j in sorted(share, key=lambda j_: -share[j_]):
        a_face, own_a = pairs[j]
        if _area(a_face) <= a_s:
            rec_why["its neighbours are smaller"] += 1
            continue
        w_a, w_s = walls.get(own_a), walls.get(own_s)
        if w_a is not None and w_s is not None and abs(float(w_a) - float(w_s)) > 0.01 * max(float(w_s), 1e-12):
            rec_why["another wall"] += 1
            continue
        surf_a = BRep_Tool.Surface_s(TopoDS.Face_s(a_face))
        tangent = True
        for e in shared[j]:
            c = o["BRepAdaptor"].BRepAdaptor_Curve(TopoDS.Edge_s(e))
            for k in range(3):
                p = c.Value(c.FirstParameter() + (c.LastParameter() - c.FirstParameter()) * (0.1 + 0.4 * k))
                n1, n2 = _normal_at(surf_s, p), _normal_at(surf_a, p)
                if n1 is None or n2 is None or \
                        float(np.degrees(np.arccos(min(1.0, abs(float(n1 @ n2)))))) > SLIVER_TURN:
                    tangent = False
        if not tangent:
            rec_why["not tangent"] += 1
            continue
        got = _merge_into(shape, a_face, s_face, shared[j], pts, tol, rec_why)
        if got is None:
            continue
        new_shape, new_face, dev, rs, sw = got
        out = []
        for g, w in pairs:
            if g.IsSame(s_face):
                continue
            h = new_face if g.IsSame(a_face) else rs.Value(g)
            if sw.IsModifiedSubShape(h):
                h = sw.ModifiedSubShape(h)
            out.append((h, w))
        faces_now = _sub(new_shape, TopAbs.TopAbs_FACE)
        if len(faces_now) != len(out) or not all(any(h.IsSame(x) for x in faces_now) for h, _w in out):
            rec_why["the faces lost their owners"] += 1
            continue
        return new_shape, out, own_a, dev
    return None


def _merge_into(shape, a_face, s_face, shared: list, pts: list, tol: float, rec_why):
    """`s_face` made part of `a_face` on `a_face`'s surface extended: (shape, made face, largest distance, reshape,
    sewing) or None."""
    o = _occ()
    TopAbs, TopoDS = o["TopAbs"], o["TopoDS"].TopoDS
    BRep_Tool = o["BRep"].BRep_Tool
    a_f, s_f = TopoDS.Face_s(a_face), TopoDS.Face_s(s_face)
    width = 2.0 * _area(s_f) / max(sum(_length(e) for e in _sub(s_f, TopAbs.TopAbs_EDGE)), 1e-300)
    ext = o["TopoDS"].TopoDS_Face()
    try:
        o["BRepLib"].BRepLib.ExtendFace_s(a_f, 3.0 * width, True, True, True, True, ext)
    except Exception:  # noqa: BLE001
        ext = o["TopoDS"].TopoDS_Face()
    if ext.IsNull():
        rec_why["the surface would not extend"] += 1
        return None
    surf = BRep_Tool.Surface_s(ext)
    dev = 0.0
    for p in pts:
        pr = o["GeomAPI"].GeomAPI_ProjectPointOnSurf(p, surf)
        if pr.NbPoints() == 0:
            dev = math.inf
            break
        dev = max(dev, float(pr.LowerDistance()))
    if dev > tol:
        rec_why["the surface would move too far"] += 1
        return None
    outer_a = o["BRepTools"].BRepTools.OuterWire_s(a_f)
    a_edges = _sub(outer_a, TopAbs.TopAbs_EDGE)
    if not all(any(e.IsSame(x) for x in a_edges) for e in shared):
        rec_why["inside a hole of its neighbour"] += 1
        return None
    seq = o["TopTools"].TopTools_HSequenceOfShape()
    for e in a_edges + _sub(s_f, TopAbs.TopAbs_EDGE):
        if not any(e.IsSame(x) for x in shared):
            seq.Append(e)
    wires = o["TopTools"].TopTools_HSequenceOfShape()
    o["ShapeAnalysis"].ShapeAnalysis_FreeBounds.ConnectEdgesToWires_s(seq, 1e-7, True, wires)
    if wires.Length() != 1:
        rec_why["the outline is not one loop"] += 1
        return None
    def build(wire):
        mk = o["BRepBuilderAPI"].BRepBuilderAPI_MakeFace(surf, wire, True)
        if not mk.IsDone():
            return None
        for w in _sub(a_f, TopAbs.TopAbs_WIRE):
            if not w.IsSame(outer_a):
                mk.Add(TopoDS.Wire_s(w))
        sf = o["ShapeFix"].ShapeFix_Face(mk.Face())
        sf.Perform()
        return sf.Face()

    loop = TopoDS.Wire_s(wires.Value(1))
    new_f = build(loop)
    if new_f is not None and _area(new_f) < 0:
        # (the loop came round the other way: the face would be all but it)
        new_f = build(TopoDS.Wire_s(loop.Reversed()))
    if new_f is None:
        rec_why["the face would not build"] += 1
        return None
    a_new, a_old = _area(new_f), _area(a_f) + _area(s_f)
    if abs(a_new - a_old) > SLIVER_AREA_TOL * _area(s_f) + 1e-9 * a_old:
        rec_why["the area moved"] += 1
        return None
    # (the made face turned as its neighbour was)
    c_a = pts[0] if pts else None
    if c_a is not None:
        n_old, n_new = _normal_at(BRep_Tool.Surface_s(a_f), c_a), _normal_at(surf, c_a)
        flip_old = a_f.Orientation() == TopAbs.TopAbs_REVERSED
        flip_new = new_f.Orientation() == TopAbs.TopAbs_REVERSED
        if n_old is not None and n_new is not None and (float(n_old @ n_new) < 0) != (flip_old != flip_new):
            new_f = TopoDS.Face_s(new_f.Reversed())
    rs = o["ShapeBuild"].ShapeBuild_ReShape()
    rs.Replace(a_f, new_f)
    rs.Remove(s_f)
    res = rs.Apply(shape)
    sw = o["BRepBuilderAPI"].BRepBuilderAPI_Sewing(MERGE_SEW)
    sw.Add(res)
    sw.Perform()
    res2 = sw.SewedShape()
    if not o["BRepCheck"].BRepCheck_Analyzer(res2).IsValid():
        rec_why["the model would not be valid"] += 1
        return None
    made = sw.ModifiedSubShape(new_f) if sw.IsModifiedSubShape(new_f) else new_f
    return res2, made, dev, rs, sw


def sliver_on() -> bool:
    """SHMESH-151 on for this run: SLIVER, and not turned off by SLIVER_ENV."""
    import os

    return SLIVER and os.environ.get(SLIVER_ENV, "1").strip().lower() not in ("0", "off", "false", "no")


def absorb_slivers(src: Path | str, owners: list, out: Path | str, *, size_mm: float | None, walls: dict,
                   mm: float = 1.0) -> tuple[list | None, dict]:
    """SHMESH-151 (notes above): the model in `src` (BREP) with each sliver taken into its tangent neighbour,
    written to `out`. `owners`: the owner of each face in order; `walls`: owner -> wall (mm); `mm`: mm per model
    unit. Returns (the new owners, record) - (None, record) when none was taken: the model is meshed as it was."""
    from collections import Counter

    o = _occ()
    TopAbs = o["TopAbs"]
    rec: dict = {"absorbed": {}, "tried": 0}
    why: Counter = Counter()
    shape = o["TopoDS"].TopoDS_Shape()
    if not o["BRepTools"].BRepTools.Read_s(shape, str(src), o["BRep"].BRep_Builder()):
        rec["why"] = {"not read": 1}
        return None, rec
    faces = _sub(shape, TopAbs.TopAbs_FACE)
    if len(faces) != len(owners):
        rec["why"] = {f"{len(faces)} faces against {len(owners)} owners": 1}
        return None, rec
    sw = o["BRepBuilderAPI"].BRepBuilderAPI_Sewing(MERGE_SEW)
    sw.Add(shape)
    sw.Perform()
    shape = sw.SewedShape()
    pairs = [(sw.ModifiedSubShape(f) if sw.IsModifiedSubShape(f) else f, w) for f, w in zip(faces, owners, strict=True)]
    given_up: list = []
    for _round in range(SLIVER_ROUNDS):
        cand = []
        for f, w in pairs:
            if any(f.IsSame(g) for g in given_up):
                continue
            ff = o["TopoDS"].TopoDS.Face_s(f)
            a = _area(ff)
            per = sum(_length(e) for e in _sub(ff, TopAbs.TopAbs_EDGE))
            width = 2.0 * a / max(per, 1e-300) * mm
            wall = walls.get(w)
            thr = SLIVER_SHARE * float(size_mm) if size_mm else (SLIVER_WALLS * float(wall) if wall else 0.0)
            if width < thr:
                cand.append((width, f, w))
        if not cand:
            break
        _width, f, w = min(cand, key=lambda c: c[0])
        given_up.append(f)
        rec["tried"] += 1
        wall = walls.get(w)
        tol = max(SLIVER_DEV_WALL * float(wall), SLIVER_DEV_MM) if wall else SLIVER_DEV_MM
        got = _absorb_one(shape, f, pairs, walls, tol / mm, why)
        if got is None:
            continue
        shape, pairs, own_a, dev = got
        rec["absorbed"].setdefault(str(w), {"into": str(own_a), "dev_mm": round(dev * mm, 4)})
    rec["why"] = dict(sorted(why.items()))
    if not rec["absorbed"]:
        return None, rec
    faces = _sub(shape, TopAbs.TopAbs_FACE)
    own = []
    for f in faces:
        w = next((w_ for g, w_ in pairs if g.IsSame(f)), None)
        if w is None:
            rec["why"]["a face with no owner"] = 1
            rec["absorbed"] = {}
            return None, rec
        own.append(w)
    o["BRepTools"].BRepTools.Write_s(shape, str(out))
    rec["faces"] = [len(owners), len(faces)]
    return own, rec


#: SURF-21: the model steps here (SHMESH-144, -150, -151: sewing, UnifySameDomain, surface extension, edge joins)
#: run in a forked child stopped after BOUNDED_S seconds; stopped, the model is meshed as it was (the caller's
#: exception path). Without fork (not Linux) they run here, unbounded
BOUNDED_S = 180.0


def bounded(fn, *args, limit: float | None = None, **kw):
    """`fn(*args, **kw)` in a forked child (its result must pickle; files it writes stay), stopped after `limit`
    (default BOUNDED_S) seconds with TimeoutError; its own exception comes back as ValueError."""
    import multiprocessing as mp
    import os

    lim = BOUNDED_S if limit is None else float(limit)
    if "fork" not in mp.get_all_start_methods() or lim <= 0:
        return fn(*args, **kw)
    recv, send = mp.get_context("fork").Pipe(duplex=False)

    def child() -> None:
        try:
            send.send(("ok", fn(*args, **kw)))
        except BaseException as exc:  # noqa: BLE001 - told to the parent
            send.send(("error", f"{type(exc).__name__}: {exc}"))
        finally:
            send.close()
            os._exit(0)

    proc = mp.get_context("fork").Process(target=child, daemon=True)
    proc.start()
    send.close()
    try:
        if not recv.poll(lim):
            raise TimeoutError(f"{getattr(fn, '__name__', 'a model step')} ran past {lim:.0f} s and was stopped")
        status, got = recv.recv()
    finally:
        if proc.is_alive():
            proc.kill()
        proc.join()
        recv.close()
    if status != "ok":
        raise ValueError(got)
    return got
