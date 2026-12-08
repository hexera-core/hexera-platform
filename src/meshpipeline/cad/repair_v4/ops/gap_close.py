# Responsibility: CRS v5's GAP-CLOSING repair (owner decisions GAP CLOSING 2026-11-26 and CLOSE AIR GAPS 2026-11-30:
#                 v5 closes a gap between two faces or bodies, of any size, when that makes the part meshable; each
#                 closure goes to review): `fill_gap` (one body or two: a fill over the gap, fused into one body,
#                 measured so no boundary moves farther than the gap it closes), and its other direction `open_gap`
#                 (the same pair and patch, cut back from the smaller body to a set clearance: contact repair
#                 option b, 2026-11-30).
# Owns: `FillGap`, `OpenGap` (`OPS`), the ONE kernel fn `op_fill_gap` (fill, or open when the params carry
#       `clearance_mm`) and its pieces (`_near_patch`, `_slab`, `_tube`, `_open_slab`, `_open`).
# Boundaries: the parent half never loads OCCT. The pair and the measured gap come from the close_faces cause
#             (`repair_v5.gap_close` is the class's menu rows and aim, not an op; `seq.params_for`); the kernel
#             re-measures the gap and declines one over `max_mm`. Two bodies a SLIP apart are glued by the registry's
#             `conformalise` (fragment, fuzzy), not by a copy of it here. The Boolean assembly, its history and its
#             checks are body_kernel's (`_builder`, `_finish`, `_drop_zero_volume`), the closest-point measurement is
#             conformal_kernel's (`closest`), reused, not copied. `v5_class_only`: v4's proposer and det sweep never
#             see it.
"""Close the gap between two faces by filling it (any size, one body or two).

WHY: a face pair close against the element size is bridged by the meshers' facets, and no split closes it - splits
only subdivide faces (round 3: split_angle 1/396 wins, split_aligned 0/56, split_by_proximity 9/209 on such pairs;
wave snap-nrm-202611290944: splits left close_faces "still there" 106 times). GAP CLOSING (2026-11-26) let v5 close a
gap under the old fidelity bound; CLOSE AIR GAPS (2026-11-30) lifts the size limit: an air gap of 1 to 6 mm between
bodies or faces is closed when that makes the part meshable, the least change still wins, and every closure goes to
review. The moved distance is measured and reported as the deviation.

`max_mm` is the most the closure may move a boundary: `seq.params_for` sets it from the measured gap (a margin over
it), so a fill that reaches past the gap it closes is declined, whatever the gap's size.

A SLAB over the NEAR PATCH - the sampled points of one side within `max_mm` of the
other (two bodies: every face of each body within `max_mm` of the other body; one body: the pair's two faces) -
boxed in the frame of the closest-point direction and reaching half a gap past the patch along it, minus every other
solid, fused into ONE body (two bodies: the smaller grows and the slab stops at its partner's surface, then the pair is
fragmented so that face is shared). Declined when the patch's gap midpoints are mostly INSIDE a body (the faces bound
material: a thin wall, valid geometry the check's thin-wall sizing resolves, not a gap), when the fill leaves them
outside (`not_closed`), or when the grown body's new boundary lies farther than `max_mm` from its old one
(`deviation_over_bound`: the slab reached past the gap).
Deviation: the larger of the gap and that farthest new-boundary point from the grown body's old surface, measured.
Two COAXIAL cylinders (a shaft in a bore) get a TUBE over the patch's axial span instead of the box: a box over sampled
points never reaches a cylinder's tangential extremes and left slit voids that still failed gmsh_default.
"""

from __future__ import annotations

import math
import time
from typing import Any

from meshpipeline.cad.repair_v4.kernel_calls import register as register_kernel_fn
from meshpipeline.cad.repair_v4.ops import check_call, run_kernel_op
from meshpipeline.cad.repair_v4.types import Site, StableId
from meshpipeline.cad.repair_v4.worker_pool import WorkerPool
from meshpipeline.cad.repair_v4.workspace import Diff, Workspace

#: a gap at or under this is contact (= sites_kernel.CONTACT_MM)
CONTACT_MM = 1e-7
#: points sampled per side for the near patch, and per new face for the deviation
PATCH_SAMPLES = 160
DEVIATION_SAMPLES = 24
#: the fill's new boundary may lie this share over `max_mm` from the old surface (the sampling's own slack)
DEVIATION_SLACK = 1.05
#: the slab reaches this share of the gap past the patch along the gap (so the fuse overlaps, never grazes)
REACH_SHARE = 0.5
#: the fragment that shares a fill with its partner body: the kernel's own precision (the slab's face IS the partner's)
SHARE_FUZZY_MM = 1e-7
#: two bodies: at most this many faces per side make the near patch
MAX_SIDE_FACES = 32
#: the patch's gap midpoints classified (out = a gap; in = the faces bound material), and the share of them that must
#: be inside the body after a fill
MID_SAMPLES = 24
CLOSED_SHARE = 0.8
#: the fewest patch points a slab is built over (fewer: the pair is close only at a point or an edge)
MIN_PATCH = 4
#: points sampled per boundary edge of a patch face
EDGE_SAMPLES = 12
#: a slab narrower than this many gaps across is a LINE contact (a near-tangent cylinder on a plane): its
#: fill would be a sliver fin, worse for a mesher than the gap - declined (`line_contact`)
LINE_WIDTH_GAPS = 4.0
#: thicken_wall: a face is on the wall's grown side when it lies within this many wall thicknesses of the other face;
#: the outward slab may lie this share inside the body (its rim, where the wall meets the rest of the part); the
#: new boundary must have moved at least this share of the thickening
WALL_SIDE_GAPS = 1.5
WALL_SIDE_DEG = 30.0
MAX_INSIDE_SHARE = 0.25
THICKENED_SHARE = 0.8

Pt = tuple[float, float, float]


class FillGap:
    name = "fill_gap"
    params_schema: dict = {
        "type": "object",
        "x-targets": {"kind": "face", "min": 2, "max": 2},   # the close pair's two faces
        # the most the closure may move a boundary (a margin over the measured gap): no size limit (CLOSE AIR GAPS,
        # owner 2026-11-30), only "no farther than the gap it closes"
        "properties": {"max_mm": {"type": "number", "minimum": 1e-7}},
        "required": ["max_mm"],
        "additionalProperties": False,
    }
    #: aimed only by v5's close_faces class menu (the pair and the gap come from its measured cause)
    v5_class_only = True

    def applies_to(self, site: Site) -> bool:
        return False

    def apply(self, pool: WorkerPool, ws: Workspace, targets: list[StableId], params: dict, *,
              timeout_s: float) -> tuple[Workspace, Diff]:
        from meshpipeline.cad.repair_v4.ops.bodies import _ids_by_index

        check_call(self.name, targets, params, ws)
        return run_kernel_op(pool, ws, kernel_fn="op_fill_gap", op=self.name,  # open_gap: the params say open
                             payload={"faces": [ws.indices[t] for t in targets], "params": dict(params),
                                      "target_ids": list(targets), "ids": _ids_by_index(ws)},
                             timeout_s=timeout_s)


class OpenGap(FillGap):
    """THE SAME KERNEL, THE OTHER DIRECTION (contact repair, 2026-11-30): instead of filling the gap, the smaller body
    (one body: the first face's side) is cut back over the same near patch until the pair is `clearance_mm` apart. A
    contact a mesher's facets bridge at gap g is opened to a clearance its facets cannot bridge; the boundary moves
    `clearance_mm - g`, bounded by `max_mm`. Aimed only by v5's close_faces rows (`repair_v5.gap_close`)."""

    name = "open_gap"
    params_schema: dict = {
        "type": "object",
        "x-targets": {"kind": "face", "min": 2, "max": 2},
        # the clearance the pair is opened to, and the most the cut may move a boundary (clearance - gap, a margin)
        "properties": {"clearance_mm": {"type": "number", "minimum": 1e-7},
                       "max_mm": {"type": "number", "minimum": 1e-7}},
        "required": ["clearance_mm", "max_mm"],
        "additionalProperties": False,
    }


class ThickenWall(FillGap):
    """THE SAME KERNEL, A THIRD DIRECTION (owner 2026-12-04: a thin wall MAY be thickened; past the same-part limits
    the verifier decides): a MATERIAL WALL - the pair's two faces with the body's material between them - thinner than
    the check's meshers can facet without crossing is grown OUTWARD from the first face's side to `thickness_mm`. The
    side is every face of the body that lies across the wall from the second face (a wall continues over several
    faces); it is offset as one shell (`BRepOffsetAPI_MakeThickSolid`, simple offset: the slab follows a curved wall,
    which fill_gap's box cannot) away from the material, cut by every other solid and fused into the body. The
    boundary moves `thickness_mm - gap`, bounded by `max_mm`. Aimed only by v5's close_faces wall rows
    (`repair_v5.gap_close`); every thickened part goes to review (`result.WALL_THICKENED`)."""

    name = "thicken_wall"
    params_schema: dict = {
        "type": "object",
        "x-targets": {"kind": "face", "min": 2, "max": 2},   # the wall's two faces: the first's side grows
        "properties": {"thickness_mm": {"type": "number", "minimum": 1e-7},
                       "max_mm": {"type": "number", "minimum": 1e-7}},
        "required": ["thickness_mm", "max_mm"],
        "additionalProperties": False,
    }


OPS: tuple[Any, ...] = (FillGap(), OpenGap(), ThickenWall())


# --- kernel ---------------------------------------------------------------------------------------------------------


def _decline(why: str, /, **detail: Any) -> dict:
    """A decline in `run_kernel_op`'s shape: the reason and its measured detail in one string."""
    said = ", ".join(f"{k}={v:.4g}" if isinstance(v, float) else f"{k}={v}" for k, v in detail.items())
    return {"declined": f"{why}: {said}" if said else why}


def _done(finished: dict) -> dict:
    """body_kernel._finish's answer as `run_kernel_op` takes it: the history record, or the decline."""
    if "declined" in finished:
        return _decline(str(finished["declined"]), **(finished.get("detail") or {}))
    return finished["record"]


def _owner(shape: Any, face: Any) -> list[Any]:
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID

    from meshpipeline.cad.repair_v5.quality_kernel import _ancestors

    owners = _ancestors(shape, TopAbs_FACE, TopAbs_SOLID)
    out: list[Any] = []
    for s in (owners.FindFromKey(face) if owners.Contains(face) else []):
        if not any(s.IsSame(t) for t in out):
            out.append(s)
    return out


def _state(solid: Any, xyz: Pt) -> str:
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_IN, TopAbs_ON

    c = BRepClass3d_SolidClassifier(solid, gp_Pnt(*xyz), 1e-7)
    return {TopAbs_IN: "in", TopAbs_ON: "on"}.get(c.State(), "out")


def _states(solids: list[Any], points: list[Pt]) -> dict[str, int]:
    """How many of `points` lie in (any of) / on (any of) / out of every one of `solids`."""
    got = {"in": 0, "on": 0, "out": 0}
    for p in points:
        states = [_state(s, p) for s in solids]
        got["in" if "in" in states else "on" if "on" in states else "out"] += 1
    return got


def _nearest(point: Pt, onto: Any) -> tuple[float, Pt | None]:
    """(distance, the nearest point of `onto`) from `point`."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.gp import gp_Pnt

    d = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*point)).Vertex(), onto)
    if not d.IsDone() or d.NbSolution() < 1:
        return math.inf, None
    q = d.PointOnShape2(1)
    return float(d.Value()), (q.X(), q.Y(), q.Z())


def _near_faces(solid: Any, other: Any, max_mm: float) -> list[Any]:
    """The faces of `solid` within `max_mm` of `other` (boxes first, then the exact distance), at most
    MAX_SIDE_FACES."""
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape

    from meshpipeline.cad.repair_v4.verdict.faithful_kernel import _faces
    from meshpipeline.cad.repair_v5.conformal_kernel import _box

    reach = _box(other, max_mm)
    out = []
    for f in _faces(solid):
        if _box(f, 0.0).IsOut(reach):
            continue
        d = BRepExtrema_DistShapeShape(f, other)
        if d.IsDone() and d.Value() <= max_mm:
            out.append(f)
            if len(out) >= MAX_SIDE_FACES:
                break
    return out


def _near_patch(sides: list[tuple[list[Any], Any]], max_mm: float) -> list[tuple[Pt, Pt]]:
    """(p, q) for every sampled point p of a side's faces within `max_mm` of that side's partner shape, q the nearest
    partner point: the near patch, with the gap across it."""
    from meshpipeline.cad.repair_v4.verdict.faithful_kernel import _face_points

    out: list[tuple[Pt, Pt]] = []
    for faces, onto in sides:
        per = max(12, PATCH_SAMPLES // max(1, len(faces)))
        for f in faces:
            # the face's interior AND its boundary: interior samples alone stop short of the face's edges, and a slab
            # over them would leave the gap open in a rim round the patch
            for p in [*_face_points(f, per), *_edge_points(f, EDGE_SAMPLES)]:
                d, q = _nearest(p, onto)
                if q is not None and d <= max_mm:
                    out.append((p, q))
    return out


def _edge_points(face: Any, per_edge: int) -> list[Pt]:
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    out: list[Pt] = []
    exp = TopExp_Explorer(face, TopAbs_EDGE)
    while exp.More():
        try:
            c = BRepAdaptor_Curve(TopoDS.Edge_s(exp.Current()))
            t0, t1 = c.FirstParameter(), c.LastParameter()
            for i in range(per_edge):
                p = c.Value(t0 + (t1 - t0) * (i + 0.5) / per_edge)
                out.append((p.X(), p.Y(), p.Z()))
        except Exception:  # noqa: BLE001 - a degenerate edge has no points to give
            pass
        exp.Next()
    return out


def _frame(pa: list[float], pb: list[float]) -> tuple[Any, Any, Any]:
    """(z along the closest-point vector, x, y) as gp_Dir, right-handed."""
    from OCP.gp import gp_Dir, gp_Vec

    zd = gp_Dir(gp_Vec(*(pb[k] - pa[k] for k in range(3))))
    helper = gp_Dir(1, 0, 0) if abs(zd.X()) < 0.9 else gp_Dir(0, 1, 0)
    xd = gp_Dir(gp_Vec(zd).Crossed(gp_Vec(helper)))
    yd = gp_Dir(gp_Vec(zd).Crossed(gp_Vec(xd)))
    return zd, xd, yd


def _slab(points: list[Pt], pa: list[float], pb: list[float], gap: float) -> tuple[Any, float]:
    """(a box over `points` in the closest-point frame, reaching REACH_SHARE x gap past them along the gap; its
    narrower width across the gap)."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Ax2, gp_Pnt

    zd, xd, yd = _frame(pa, pb)
    axes = [(xd.X(), xd.Y(), xd.Z()), (yd.X(), yd.Y(), yd.Z()), (zd.X(), zd.Y(), zd.Z())]
    coords = [[sum(p[k] * a[k] for k in range(3)) for a in axes] for p in points]
    lo = [min(c[i] for c in coords) for i in range(3)]
    hi = [max(c[i] for c in coords) for i in range(3)]
    reach = REACH_SHARE * gap
    # NO lateral margin: the patch's own boundary samples put the slab's sides ON the faces' edges, so a side meeting a
    # face that continues is coplanar with it and UnifySameDomain merges them. A 1e-3 x gap margin left a 3e-5 mm step
    # round the filled annulus and gmsh_default still failed overlapping_facets (VM r2k, thin_wall_gap, 3/3)
    side = 0.0
    lo = [lo[0] - side, lo[1] - side, lo[2] - reach]
    hi = [hi[0] + side, hi[1] + side, hi[2] + reach]
    corner = gp_Pnt(*(sum(lo[i] * axes[i][k] for i in range(3)) for k in range(3)))
    box = BRepPrimAPI_MakeBox(gp_Ax2(corner, zd, xd), hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]).Shape()
    return box, min(hi[0] - lo[0], hi[1] - lo[1])


def _solids_of(shape: Any) -> list[Any]:
    from meshpipeline.cad.repair_v4.ws_kernel import _maps

    m = _maps(shape)["solid"]
    return [m.FindKey(i) for i in range(1, m.Extent() + 1)]


def _new_face_deviation(result: Any, before: Any) -> float | None:
    """The farthest sampled point of any face of `result` that is not a face of `before`, from `before`'s faces."""
    from OCP.TopTools import TopTools_IndexedMapOfShape

    from meshpipeline.cad.repair_v4.ops.quality import _compound
    from meshpipeline.cad.repair_v4.verdict.faithful_kernel import _face_points, _faces

    old = TopTools_IndexedMapOfShape()
    old_faces = _faces(before)
    for f in old_faces:
        old.Add(f)
    onto = _compound(old_faces)
    worst = None
    for f in _faces(result):
        if old.Contains(f):
            continue
        for p in _face_points(f, DEVIATION_SAMPLES):
            d = _nearest(p, onto)[0]
            worst = d if worst is None else max(worst, d)
    return worst


def _tube(fa: Any, fb: Any, points: list[Pt], gap: float) -> Any | None:
    """For two COAXIAL cylinders: the tube from the inner radius minus REACH_SHARE x gap to the outer plus it, spanning
    `points` along the axis exactly; None for any other pair."""
    import math as _m

    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.GeomAbs import GeomAbs_Cylinder
    from OCP.gp import gp_Ax2, gp_Lin, gp_Pnt

    sa, sb = BRepAdaptor_Surface(fa), BRepAdaptor_Surface(fb)
    if sa.GetType() != GeomAbs_Cylinder or sb.GetType() != GeomAbs_Cylinder:
        return None
    ca, cb = sa.Cylinder(), sb.Cylinder()
    da, db = ca.Axis().Direction(), cb.Axis().Direction()
    if min(da.Angle(db), _m.pi - da.Angle(db)) > 1e-3 or gp_Lin(ca.Axis()).Distance(cb.Location()) > 0.5 * gap:
        return None
    o, d = ca.Location(), da
    ts = [(p[0] - o.X()) * d.X() + (p[1] - o.Y()) * d.Y() + (p[2] - o.Z()) * d.Z() for p in points]
    lo, hi = min(ts), max(ts)
    if hi - lo <= gap:
        return None
    reach = REACH_SHARE * gap
    r_in, r_out = min(ca.Radius(), cb.Radius()) - reach, max(ca.Radius(), cb.Radius()) + reach
    base = gp_Pnt(o.X() + lo * d.X(), o.Y() + lo * d.Y(), o.Z() + lo * d.Z())
    ax = gp_Ax2(base, d)
    outer = BRepPrimAPI_MakeCylinder(ax, r_out, hi - lo).Shape()
    if r_in <= 0:
        return outer
    return BRepAlgoAPI_Cut(outer, BRepPrimAPI_MakeCylinder(ax, r_in, hi - lo).Shape()).Shape()


def _solid_lineage(originals: list[Any], grown: list[Any], finals: list[Any]) -> Any:
    """A history stage reporting each original solid (the first one also through its grown image) MODIFIED into the
    final solid nearest it in volume - the first original is the grown body, the rest keep their place."""
    from OCP.BRepTools import BRepTools_History

    from meshpipeline.cad.repair_v4.body_kernel import _volume

    hist = BRepTools_History()
    left = list(finals)
    for i, o in enumerate(originals):
        if not left:
            break
        ref = abs(_volume(grown[0] if i == 0 and grown else o))
        f = min(left, key=lambda s: abs(abs(_volume(s)) - ref))
        left = [s for s in left if not s.IsSame(f)]
        for src in ([o, *grown] if i == 0 else [o]):
            if not src.IsSame(f):
                hist.AddModified(src, f)
    return hist


def _boolean(kind: Any, args: list[Any], tools: list[Any]) -> Any:
    from meshpipeline.cad.repair_v4.body_kernel import _list

    op = kind()
    op.SetArguments(_list(args))
    op.SetTools(_list(tools))
    op.SetToFillHistory(True)
    op.Build()
    if not op.IsDone():
        raise RuntimeError(f"{kind.__name__} reported errors")
    return op


def _coaxial(fa: Any, fb: Any, gap: float) -> tuple[Any, Any] | None:
    """(the two gp_Cylinder) when `fa` and `fb` are coaxial cylinders (within half a gap), else None."""
    import math as _m

    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Cylinder
    from OCP.gp import gp_Lin

    sa, sb = BRepAdaptor_Surface(fa), BRepAdaptor_Surface(fb)
    if sa.GetType() != GeomAbs_Cylinder or sb.GetType() != GeomAbs_Cylinder:
        return None
    ca, cb = sa.Cylinder(), sb.Cylinder()
    da, db = ca.Axis().Direction(), cb.Axis().Direction()
    if min(da.Angle(db), _m.pi - da.Angle(db)) > 1e-3 or gp_Lin(ca.Axis()).Distance(cb.Location()) > 0.5 * gap:
        return None
    return ca, cb


def _open_slab(fs: Any, fp: Any, points: list[Pt], ps: list[float], pp: list[float], gap: float,
               depth: float) -> Any | None:
    """The region to cut from the shrinking body so the pair is `gap + depth` apart: `depth` into it under the near
    patch, reaching half way across the gap (never into the partner). Coaxial cylinders: an annulus over the patch's
    axial span; else a box in the closest-point frame. None when the cut would hollow a shaft through its axis."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Pnt

    cyl = _coaxial(fs, fp, gap)
    if cyl is not None:
        cs, cp = cyl
        o, d = cs.Location(), cs.Axis().Direction()

        def along(pts: list[Pt]) -> list[float]:
            return [(p[0] - o.X()) * d.X() + (p[1] - o.Y()) * d.Y() + (p[2] - o.Z()) * d.Z() for p in pts]

        ts = along(points)
        # past the patch's ends by the clearance (a partner face across the axis there - the bore's end - would
        # otherwise stay a gap from the uncut shaft), but never past the shrinking face's own ends (a shoulder
        # beyond them would be hollowed)
        own = along(_edge_points(fs, EDGE_SAMPLES))
        reach = gap + depth
        lo, hi = min(ts) - reach, max(ts) + reach
        if own:
            lo, hi = max(lo, min(own)), min(hi, max(own))
        rs, rp = cs.Radius(), cp.Radius()
        r_in, r_out = (rs - depth, 0.5 * (rs + rp)) if rs < rp else (0.5 * (rs + rp), rs + depth)
        if r_in <= 0 or hi - lo <= gap:
            return None
        ax = gp_Ax2(gp_Pnt(o.X() + lo * d.X(), o.Y() + lo * d.Y(), o.Z() + lo * d.Z()), d)
        return BRepAlgoAPI_Cut(BRepPrimAPI_MakeCylinder(ax, r_out, hi - lo).Shape(),
                               BRepPrimAPI_MakeCylinder(ax, r_in, hi - lo).Shape()).Shape()
    zd, xd, yd = _frame(ps, pp)              # z from the shrinking side across the gap
    axes = [(xd.X(), xd.Y(), xd.Z()), (yd.X(), yd.Y(), yd.Z()), (zd.X(), zd.Y(), zd.Z())]
    coords = [[sum(p[k] * a[k] for k in range(3)) for a in axes] for p in points]
    low = [min(c[i] for c in coords) for i in range(3)]
    high = [max(c[i] for c in coords) for i in range(3)]
    z_s = sum(ps[k] * axes[2][k] for k in range(3))
    low[2], high[2] = min(low[2], z_s) - depth, z_s + 0.5 * gap
    corner = gp_Pnt(*(sum(low[i] * axes[i][k] for i in range(3)) for k in range(3)))
    return BRepPrimAPI_MakeBox(gp_Ax2(corner, zd, xd), high[0] - low[0], high[1] - low[1],
                               high[2] - low[2]).Shape()


def _open(payload: dict, old: Any, start: float, *, fa: Any, fb: Any, shrink: Any, partner: Any | None,
          patch: list[tuple[Pt, Pt]], pa: list[float], pb: list[float], gap: float, clearance: float, max_mm: float,
          measured: dict[str, Any]) -> dict:
    """open_gap's half: cut the near patch's region `clearance - gap` deep out of `shrink`, so the pair is
    `clearance` apart. Declined when the cut splits the body, leaves the partner closer than the clearance over most
    of the patch (`not_opened`), or moves a boundary farther than `max_mm`."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain

    from meshpipeline.cad.repair_v4.body_kernel import _finish, _volume

    depth = clearance - gap
    shrink_is_a = any(shrink.IsSame(s) for s in _owner(old, fa))
    fs, fp = (fa, fb) if shrink_is_a else (fb, fa)
    ps, pp = (pa, pb) if shrink_is_a else (pb, pa)
    slab = _open_slab(fs, fp, [x for pq in patch for x in pq], ps, pp, gap, depth)
    if slab is None:
        return _decline("no_room", detail="the cut would hollow the body through its axis", depth_mm=depth)
    try:
        cut = _boolean(BRepAlgoAPI_Cut, [shrink], [slab])
    except Exception as why:  # noqa: BLE001 - a kernel refusal is a decline
        return _decline("boolean_failed", detail=f"{type(why).__name__}: {why}")
    unify = ShapeUpgrade_UnifySameDomain(cut.Shape(), True, True, False)
    unify.Build()
    pieces = _solids_of(unify.Shape())
    if len(pieces) != 1:
        return _decline("split_failed", detail=f"the cut left {len(pieces)} solids where one was")
    shrunk = pieces[0]
    # the partner's side of the patch must now lie `clearance` from the shrunk body (most of it: the rim may not)
    onto = partner if partner is not None else fp
    far = [p for pq in patch for p in pq if _nearest(p, onto)[0] <= 1e-6]
    opened = sum(1 for p in far if _nearest(p, shrunk)[0] >= 0.9 * clearance)
    if not far or opened < CLOSED_SHARE * len(far):
        return _decline("not_opened", detail=f"{opened} of {len(far)} partner-side points are the clearance away",
                        clearance_mm=clearance)
    dev = _new_face_deviation(shrunk, shrink)
    if dev is None:
        return _decline("unmeasured", detail="the cut's new boundary could not be sampled")
    if dev > DEVIATION_SLACK * max_mm:
        return _decline("deviation_over_bound", deviation_mm=dev, max_mm=max_mm,
                        detail="the cut's new boundary lies farther from the old surface than the opening needs")
    stages = [(_solid_lineage([shrink], [shrunk], [shrunk]), None), (cut.History(), shrink), (unify.History(), None)]
    removed = abs(_volume(shrink)) - abs(_volume(shrunk))
    measured.update(moved_mm=dev, clearance_mm=clearance, method="open", patch_points=len(patch),
                    opened_points=f"{opened}/{len(far)}", slab="tube" if _coaxial(fs, fp, gap) else "box",
                    volume_removed_mm3=removed, volume_removed_share_of_body=removed / max(abs(_volume(shrink)), 1e-12))
    return _done(_finish(payload, old, stages, [shrink], [shrunk], op="open_gap",
                         params={**payload["params"], "measured": measured}, start=start))


def _wall_side(body: Any, fa: Any, fb: Any, gap: float) -> list[Any]:
    """The faces of `body` across the wall from `fb`: `fa` and every face within WALL_SIDE_GAPS x the wall's thickness
    of `fb` that FACES it - closest points interior to both faces, normals within WALL_SIDE_DEG of parallel. fb's own
    neighbours share an edge with it (distance 0), and a face meeting the wall square-on (a pocket's side) is close
    only at its edge: neither is part of the wall's side."""
    from meshpipeline.cad.repair_v4.verdict.faithful_kernel import _faces
    from meshpipeline.cad.repair_v5.conformal_kernel import closest

    out = [fa]
    for f in _faces(body):
        if f.IsSame(fa) or f.IsSame(fb):
            continue
        facts = closest(f, fb)
        d, angle = facts["gap_mm"], facts["normal_angle_deg"]
        if d is not None and CONTACT_MM < d <= WALL_SIDE_GAPS * gap and angle is not None and angle <= WALL_SIDE_DEG:
            out.append(f)
            if len(out) >= MAX_SIDE_FACES:
                break
    return out


def _outward_slab(side: list[Any], body: Any, depth: float) -> tuple[Any | None, float]:
    """(the solid `depth` thick grown off `side` AWAY from `body`'s material, the share of it inside the body): both
    directions of a simple offset are built and the one overlapping the body least is kept (a face's orientation does
    not say which side its material is once it is out of its shell)."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
    from OCP.BRepOffsetAPI import BRepOffsetAPI_MakeThickSolid
    from OCP.TopoDS import TopoDS_Shell

    from meshpipeline.cad.repair_v4.body_kernel import _volume

    if len(side) == 1:
        sheet: Any = side[0]
    else:
        sheet = TopoDS_Shell()
        b = BRep_Builder()
        b.MakeShell(sheet)
        for f in side:
            b.Add(sheet, f)
    best: tuple[Any | None, float] = (None, math.inf)
    # both sides of both orientations: the simple offset builds an INSIDE-OUT solid (negative volume) when the sheet's
    # normal points into the slab, and Booleans read one as a void (turning it in place did not survive the cut by
    # the other solids: the fuse added nothing on 0061_00619937) - only a well-oriented slab is kept
    for oriented in (sheet, sheet.Reversed()):
        for sign in (1.0, -1.0):
            try:
                mk = BRepOffsetAPI_MakeThickSolid()
                mk.MakeThickSolidBySimple(oriented, sign * depth)
                mk.Build()
                if not mk.IsDone():
                    continue
                slab = mk.Shape()
                vol = _volume(slab)
                if vol <= 0:
                    continue
                inside = abs(_volume(BRepAlgoAPI_Common(body, slab).Shape())) / vol
            except Exception:  # noqa: BLE001, S112 - an offset OCCT cannot build is no slab
                continue
            if inside < best[1]:
                best = (slab, inside)
    return best


def _thicken(payload: dict, old: Any, start: float, *, fa: Any, fb: Any, body: Any, gap: float, thickness: float,
             max_mm: float, measured: dict[str, Any]) -> dict:
    """thicken_wall's half: grow the wall's `fa` side outward by `thickness - gap` (see `ThickenWall`). Declined when no
    outward slab can be built (`no_outside`), the fuse splits the body, or the new boundary lies farther than
    `max_mm` from the old one or nearer than the thickening needs (`not_thickened`)."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain

    from meshpipeline.cad.repair_v4.body_kernel import _finish, _volume

    depth = thickness - gap
    side = _wall_side(body, fa, fb, gap)
    slab, inside = _outward_slab(side, body, depth)
    if slab is None or inside > MAX_INSIDE_SHARE:
        return _decline("no_outside", detail=f"no slab grows the wall's {len(side)} faces away from its material",
                        inside_share=inside if slab is not None else -1.0)
    others = [s for s in _solids_of(old) if not s.IsSame(body)]
    try:
        slab = _boolean(BRepAlgoAPI_Cut, [slab], others).Shape() if others else slab
        fuse = _boolean(BRepAlgoAPI_Fuse, [body], [slab])
    except Exception as why:  # noqa: BLE001 - a kernel refusal is a decline
        return _decline("boolean_failed", detail=f"{type(why).__name__}: {why}")
    unify = ShapeUpgrade_UnifySameDomain(fuse.Shape(), True, True, False)
    unify.Build()
    pieces = _solids_of(unify.Shape())
    if len(pieces) != 1:
        return _decline("split_failed", detail=f"the thickening left {len(pieces)} solids where one was")
    grown = pieces[0]
    dev = _new_face_deviation(grown, body)
    if dev is None:
        return _decline("unmeasured", detail="the thickened wall's new boundary could not be sampled")
    if dev > DEVIATION_SLACK * max_mm:
        return _decline("deviation_over_bound", deviation_mm=dev, max_mm=max_mm,
                        detail="the thickened wall's new boundary lies farther than the thickening needs")
    if dev < THICKENED_SHARE * depth:
        return _decline("not_thickened", deviation_mm=dev, depth_mm=depth,
                        detail="the slab moved the wall's boundary less than the thickening needs")
    stages = [(_solid_lineage([body], [grown], [grown]), None), (fuse.History(), body), (unify.History(), None)]
    added = abs(_volume(grown)) - abs(_volume(body))
    measured.update(moved_mm=dev, thickness_before_mm=gap, thickness_mm=thickness, method="thicken",
                    side_faces=len(side), slab_inside_share=inside, volume_added_mm3=added,
                    volume_added_share_of_body=added / max(abs(_volume(body)), 1e-12))
    return _done(_finish(payload, old, stages, [body], [grown], op="thicken_wall",
                         params={**payload["params"], "measured": measured}, start=start))


@register_kernel_fn("op_fill_gap")
def _fill_gap(payload: dict) -> dict:
    """`_fill_gap_on`, with an OCCT exception (Standard_DomainError on a degenerate frame, ...) a decline: a geometry
    the construction cannot handle is not a closed gap, and never a crashed call."""
    try:
        return _fill_gap_on(payload)
    except Exception as why:  # noqa: BLE001 - OCCT raises its own types; every one is a decline here
        return _decline("kernel_error", detail=f"{type(why).__name__}: {why}"[:200])


def _fill_gap_on(payload: dict) -> dict:  # noqa: PLR0911 - one decline per measured reason
    """Fill the gap between faces `faces[0]` and `faces[1]`. See the module docstring."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
    from OCP.TopoDS import TopoDS

    from meshpipeline.cad.repair_v4.body_kernel import (
        _builder,
        _drop_zero_volume,
        _finish,
        _volume,
        zero_volume_mm3,
    )
    from meshpipeline.cad.repair_v4.ws_kernel import _maps, part_diagonal, read_brep
    from meshpipeline.cad.repair_v5.conformal_kernel import closest

    start = time.perf_counter()
    old = read_brep(payload["brep_path"])
    faces = _maps(old)["face"]
    fa, fb = (TopoDS.Face_s(faces.FindKey(int(i))) for i in payload["faces"])
    max_mm = float(payload["params"]["max_mm"])
    # open_gap: the same pair, patch and checks; the slab is cut from the smaller body instead of fused to it
    clearance = payload["params"].get("clearance_mm")
    opening = clearance is not None
    # thicken_wall: the same pair, measured as a wall; its side grows outward instead
    thickness = payload["params"].get("thickness_mm")
    thickening = thickness is not None
    reach = float(clearance) if opening else max_mm
    owners_a, owners_b = _owner(old, fa), _owner(old, fb)
    if len(owners_a) != 1 or len(owners_b) != 1:
        return _decline("no_body", faces_bound=f"{len(owners_a)} and {len(owners_b)} solids (one each is needed)")
    sa, sb = owners_a[0], owners_b[0]
    facts = closest(fa, fb)
    gap = facts["gap_mm"]
    if gap is None:
        return _decline("unmeasured", detail="BRepExtrema found no distance between the faces")
    if gap <= CONTACT_MM:
        return _decline("touching", gap_mm=gap)
    if opening and gap >= float(clearance):
        return _decline("already_clear", gap_mm=gap, clearance_mm=float(clearance))
    if thickening and gap >= float(thickness):
        return _decline("already_thick", gap_mm=gap, thickness_mm=float(thickness))
    if thickening and not sa.IsSame(sb):
        return _decline("two_bodies", detail="a wall is two faces of one body")
    if not opening and not thickening and gap > max_mm:
        return _decline("gap_over_bound", gap_mm=gap, max_mm=max_mm)
    if thickening:
        reach = WALL_SIDE_GAPS * gap
    pa, pb = facts["point_a"], facts["point_b"]
    two = not sa.IsSame(sb)
    zero = zero_volume_mm3(part_diagonal(payload, old))
    measured: dict[str, Any] = {"gap_mm": gap, "normal_angle_deg": facts["normal_angle_deg"], "max_mm": max_mm,
                                "bodies": 2 if two else 1}

    # --- fill: the near patch (two bodies: every face of each within max_mm of the other body; one: the pair) ---
    sides = ([(_near_faces(sa, sb, reach), sb), (_near_faces(sb, sa, reach), sa)] if two
             else [([fa], fb), ([fb], fa)])
    patch = _near_patch(sides, reach)
    if len(patch) < MIN_PATCH:
        return _decline("no_patch", detail=f"{len(patch)} sampled points lie within max_mm of the partner: the "
                                           "pair is close only at a point or an edge", gap_mm=gap)
    step = max(1, len(patch) // MID_SAMPLES)
    mids: list[Pt] = [(0.5 * (p[0] + q[0]), 0.5 * (p[1] + q[1]), 0.5 * (p[2] + q[2])) for p, q in patch[::step]
                      if math.dist(p, q) > CONTACT_MM]
    bodies = [sa, sb] if two else [sa]
    before = _states(bodies, mids)
    if thickening:
        if before["in"] <= before["out"]:
            return _decline("not_a_wall", detail=f"the pair's midpoints are not inside the body ({before}): air "
                                                 "between them is a gap, not a wall", gap_mm=gap)
        return _thicken(payload, old, start, fa=fa, fb=fb, body=sa, gap=gap, thickness=float(thickness),
                        max_mm=max_mm, measured=measured)
    if before["out"] <= before["in"]:
        return _decline("material_between", detail=f"the gap's midpoints are inside a body ({before}): the faces "
                                                    "bound material (a thin wall), not a gap", gap_mm=gap)
    gaps = [m for m in mids if _states(bodies, [m])["out"]]
    box, width = _slab([tuple(pa), tuple(pb), *(x for pq in patch for x in pq)], pa, pb, gap)
    if width < LINE_WIDTH_GAPS * gap:
        return _decline("line_contact", width_mm=width, gap_mm=gap,
                        detail="the near patch is a line (near-tangent faces): a fill would be a sliver fin")
    # COAXIAL CYLINDERS (a shaft in a bore) are filled by a TUBE, not the box: a box over the sampled patch never
    # reaches a cylinder's tangential extremes and left slit voids that still failed gmsh_default (VM r2k,
    # thin_wall_gap 3/3). The tube spans the patch along the axis exactly and reaches past both radii.
    others = [s for s in _solids_of(old) if not any(s.IsSame(b) for b in bodies)]
    # two bodies: the SMALLER grows (as tweak moves the smaller), and the slab stops at its partner's surface
    grow, partner = sa, (sb if two else None)
    if two and abs(_volume(sb)) < abs(_volume(sa)):
        grow, partner = sb, sa
    if opening:
        return _open(payload, old, start, fa=fa, fb=fb, shrink=grow, partner=partner, patch=patch, pa=pa, pb=pb,
                     gap=gap, clearance=float(clearance), max_mm=max_mm, measured=measured)
    tube = _tube(fa, fb, [x for pq in patch for x in pq], gap)
    slab = tube if tube is not None else box
    tools = ([partner] if partner is not None else []) + others
    try:
        slab = _boolean(BRepAlgoAPI_Cut, [slab], tools).Shape() if tools else slab
        fuse = _boolean(BRepAlgoAPI_Fuse, [grow], [slab])
    except Exception as why:  # noqa: BLE001 - a kernel refusal is a decline
        return _decline("boolean_failed", detail=f"{type(why).__name__}: {why}")
    unify = ShapeUpgrade_UnifySameDomain(fuse.Shape(), True, True, False)
    unify.Build()
    pieces = _solids_of(unify.Shape())
    if len(pieces) != 1:
        return _decline("split_failed", detail=f"the fill left {len(pieces)} solids where one was")
    grown = pieces[0]
    left = _states([grown], gaps)["out"]
    if left > (1.0 - CLOSED_SHARE) * max(1, len(gaps)):
        return _decline("not_closed", detail=f"the fill left {left} of {len(gaps)} gap midpoints outside the body",
                        gap_mm=gap)
    # how far the GROWN body's boundary moved: its new faces against its own old ones (a slab face on the partner's
    # surface moved the gap; one reaching past the gap is refused)
    dev = _new_face_deviation(grown, grow)
    if dev is None:
        return _decline("unmeasured", detail="the fill's new boundary could not be sampled")
    if dev > DEVIATION_SLACK * max_mm:
        return _decline("deviation_over_bound", deviation_mm=dev, max_mm=max_mm,
                        detail="the fill's new boundary lies farther from the old surface than the gap it closes")
    stages = [(fuse.History(), grow), (unify.History(), None)]
    new_solids, targets = [grown], [grow]
    if two:
        try:
            frag = _builder([grown, partner], SHARE_FUZZY_MM)
        except RuntimeError as why:
            return _decline("boolean_failed", detail=str(why))
        stages.append((frag.History(), None))
        new_solids, dropped = _drop_zero_volume(_solids_of(frag.Shape()), zero)
        if dropped["history"] is not None:
            stages.append((dropped["history"], None))
        targets = [grow, partner]
        if len(new_solids) != 2:
            return _decline("changes_body_count", detail=f"the fill's fragment left {len(new_solids)} solids")
    # THE SOLIDS' OWN LINEAGE. A Fuse's history speaks about faces, edges and vertices, not the argument solid: without
    # this stage the grown body read as removed and a new one born, so the local check found no body before the repair
    # to compare with ("cannot write region_before as STEP", jig r2k on thin_wall_gap). Each original solid (and its
    # intermediate image) is reported modified into the final solid nearest it in volume. FIRST: the Fuse's history
    # reports its argument solid REMOVED, which no later stage could undo.
    stages.insert(0, (_solid_lineage([grow, *([partner] if two else [])], [grown], new_solids), None))
    added = abs(_volume(grown)) - abs(_volume(grow))
    # the DEVIATION is at least the gap: the faces across it were closed onto each other (a fill whose new boundary
    # lies on the old surfaces measures ~0 against them, and that would under-report the move)
    measured.update(moved_mm=max(dev, gap), new_boundary_mm=dev, method="fill", patch_points=len(patch),
                    gap_midpoints=len(gaps), slab="tube" if tube is not None else "box",
                    volume_added_mm3=added, volume_added_share_of_body=added / max(abs(_volume(grow)), 1e-12))
    return _done(_finish(payload, old, stages, targets, new_solids, op="fill_gap",
                         params={**payload["params"], "measured": measured}, start=start, require_shared=two))


__all__ = ["OPS", "FillGap", "OpenGap", "ThickenWall"]
