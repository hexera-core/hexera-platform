# Responsibility: Tapered round holes (a countersink, a chamfered hole mouth: a CONE on a hole's own axis) for the
# brick route - find them on a solid, give the same solid with each cone SQUARED OFF into a step (a counterbore),
# and move the nodes of a brick mesh built on that squared solid back onto the cones.
# Boundaries: pure OpenCASCADE reading and boolean work on one body, and numpy on node coordinates; it meshes
# nothing and decides nothing about the route (engines/model_build keeps its result only when the moved mesh is the
# body).
# Collaborates with: engines/model_build.py (the one caller), engines/plate_prism.py (shape helpers), engines/
# plate_ring_grid.py (the rings a squared hole is laid out with, PLAN-hex13).
"""TAPERED HOLES AS BRICKS (PLAN-hex14).

A swept brick mesh needs every face flat on a level or straight along the sweep. A countersunk hole has a cone, so
the whole body used to fall to bricks-and-tetrahedra. But a cone on a hole's axis is a step whose corner has been
cut straight: SQUARE it (cut a cylinder of the cone's wide radius over the cone's own height) and the body sweeps,
the hole a ring inside a ring. Then every node of the step's floor and wall is moved onto the cone, in the order it
lies along floor-then-wall; no other node moves and no element is added or removed.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, replace

import numpy as np

from meshpipeline.engines import plate_prism as pp

_log = logging.getLogger(__name__)

#: PLAN-hex14 (Areen, 12 Dec, "yes, start" on real-style parts): A COUNTERSUNK HOLE IS BRICKS. See the module's text.
RULE_TAPER = "PLAN-hex14"
#: PLAN-hex15 (12 Dec, the next piece): A CHAMFERED EDGE IS BRICKS, the same way. A flat chamfer between two of the
#: body's flat faces at right angles is that corner with a slice cut off: SQUARE it (cut the box the chamfer spans)
#: and the body is a stepped prism; then the step's floor and wall nodes are moved onto the chamfer.
RULE_RAMP = "PLAN-hex15"
#: PLAN-hex17 (12 Dec, the next piece: fillets): A FILLET IN AN INNER CORNER IS HEXAHEDRA, the same way. A quarter-round
#: face that fills the corner between two of the body's flat faces at right angles (tangent to both) is that corner
#: with material added: SQUARE it (cut the box the fillet spans - the corner is sharp again) and the body is a stepped
#: prism; then the nodes of the corner's two faces, within the fillet's radius of the corner, are moved onto the
#: round face in the order they lie, and the rows behind them follow. The round face meets both flat faces smoothly,
#: so no element is folded at its ends. (A ROUNDED OUTER EDGE is not this: its ends would fold flat - not built yet.)
RULE_FILLET = "PLAN-hex17"
#: PLAN-hex18 (12 Dec, read on dev's quality panel: warp 60 where two chamfers meet, edge ratio 8.8 beside a 1 mm
#: chamfer at 4 mm). Two parts.
#: (a) WHERE TWO CHAMFERS MEET AT A CORNER, AN ELEMENT EDGE LIES ON THE LINE BETWEEN THEM (a mitre, as a picture frame
#: has). Squared, the two steps share a square of floor in the corner, and the line between the chamfers runs across
#: that square's hexahedra: each has one face folded along its diagonal (warp 60 degrees). So the corner's column of
#: hexahedra is taken out and the two sides it leaves are joined node for node on the corner's diagonal (`mitred`):
#: all hexahedra still, the rows of each chamfer ending on the mitre. A face folded on any other crease of the body
#: has its hexahedron, and the ones behind it to the body's far face, cut on the crease into two wedges
#: (`split_creased`): the same nodes, none moved.
#: (b) A CHAMFER SMALLER THAN AN ELEMENT IS ONE LINE OF NODES. Squared into a step it puts a column as thin as itself
#: beside the edge. So a chamfer narrower than FILL_BELOW of the size is FILLED instead (the edge is sharp again), and
#: the nodes that end up outside the chamfer are moved straight onto it: the edge's own line carries the chamfer.
RULE_CREASE = "PLAN-hex18"
#: a chamfer is filled, not squared, when it is narrower than this share of the element size (squared, its column
#: is half the chamfer wide: an edge ratio past 5)
FILL_BELOW = 0.4
#: PLAN-hex19: TWO FEATURES' LEVELS A FRACTION OF AN ELEMENT APART ARE ONE LAYER LINE, NOT A THIN LAYER. A 3 mm
#: chamfer beside a 4 mm countersink on a 12 mm plate: squared, one step's floor is at 9 mm and the other's at 8 mm,
#: and every element between is 1 mm thick whatever the size asked (edge ratio 8.4 at 4 mm, on 194 elements). So a
#: chamfer's step is cut ON a level the body already has when that level is within LEVEL_SNAP of the element size
#: of its own (deeper, or shallower by no more than half the step), and its nodes are moved the difference with the
#: rest of their move: the layer line bends that much at the chamfer and nowhere is there a thin layer.
RULE_LEVEL = "PLAN-hex19"
LEVEL_SNAP = 0.5
#: a four-sided face is folded when its two halves are this far (degrees) from one plane: the panel's own limit
CREASE_WARP_DEG = 10.0
#: PLAN-hex30 (13 Dec, read on dev: a plate with a 3 mm chamfer all round and countersinks near its edges at 8 mm -
#: warp 23.93 on 28 elements, scaled Jacobian 0.493, a corner of 141 degrees). A chamfer smaller than an element is
#: one line of nodes (PLAN-hex18), and each node went straight in onto the chamfer's plane - across its edge. Where a
#: ring is run out to that edge the rows leave the edge at a slant (measured 0.72 of their length), so the node
#: left its row's own line and the element face along that row was twisted 17 to 24 degrees. Sliding the node along
#: its row mends one face and not the other where two rows leave one node (the corner of a ring's block: 29
#: degrees, measured). So where a row meets a small chamfer's edge at a slant of more than COLUMN_FROM, every small
#: chamfer's nodes go onto its plane ALONG THEIR OWN COLUMNS (to the chamfer's lower edge): no node moves in the
#: layout, no row is bent, the faces between the elements stay plane. The nodes under each go by their share of the
#: way up the column, so the layers stay evenly spaced. (COLUMN_FROM <= 0: off, as before.)
RULE_COLUMN = "PLAN-hex30"
COLUMN_FROM = 0.2
COLUMN_STRAIGHT = 0.02
#: a cone is a tapered hole when its faces close all the way round (share of a full turn)
FULL_TURN = 0.999
#: the cone's narrow end is a hole or a floor, never a point: its radius is at least this share of the wide one
POINT_SHARE = 0.02


@dataclass(frozen=True)
class Taper:
    """One cone on a hole's axis. Millimetres, global coordinates; `z` is measured from `at` along `axis`."""
    at: np.ndarray          # (3,) a point of the axis
    axis: np.ndarray        # (3,) unit
    z_narrow: float
    r_narrow: float
    z_wide: float
    r_wide: float

    @property
    def floor(self) -> float:
        return self.r_wide - self.r_narrow

    @property
    def wall(self) -> float:
        return abs(self.z_wide - self.z_narrow)


#: PLAN-hex23: A CHAMFER ON AN END FACE'S EDGE IS MADE BY TAPERING THE LAYERS. Built as a step with its corners
#: mitred (PLAN-hex15, PLAN-hex18), the element in each corner is the chamfer's width and an element long: its edge
#: ratio is about n + 1 below the chamfer and 1.4 (n + 1) on it, n the chamfer's width in elements. Measured 12 Dec
#: on a 4 mm chamfer: 40 elements past the limit at 1.5 mm, 152 at 1 mm, worse the finer the mesh. Here the body is
#: meshed with the chamfer FILLED (a sharp edge), a layer line on the chamfer's lower edge, and each layer above it
#: has its outline moved in by its height above that edge (times the chamfer's slope), the rows within TAPER_REACH
#: chamfer widths of the outline following (never past a hole or another face: with less room than TAPER_ROOM
#: widths this is not done). The rows follow by (1 - depth / reach) ** p: p = 1 squeezes every row in the reach the
#: same and leaves a jump in the spacing where the reach ends (seen 12 Dec: 1.1 mm rows beside 1.5 mm ones); p above
#: 1 squeezes the rows at the outline most and none at the reach's end. p is TAPER_SQUEEZE x reach / width - so
#: the rows at the outline keep 1 - TAPER_SQUEEZE of their spacing - within 1 to TAPER_EASE.
#: No step, no mitre, no wedge; the line between two chamfers is the column of
#: corner nodes. The elements on the chamfer have its own angle as their corner (45 degrees on an even chamfer: AT
#: the limit, not past it). The builder keeps this mesh only when fewer elements end past a limit than the step's.
RULE_LAYERS = "PLAN-hex23"
TAPER_REACH = 6.0
TAPER_ROOM = 2.0
TAPER_SQUEEZE = 0.3
TAPER_EASE = 1.5


@dataclass(frozen=True)
class Ramp:
    """PLAN-hex15: one flat chamfer between two of the body's flat faces at right angles (`up` and `out` are their
    outward normals). Millimetres; a point is (x . up, x . out, x . along). The chamfer runs from the edge on the
    `up` face (up_hi, out_lo) down to the edge on the `out` face (up_lo, out_hi); squared, it is the step with its
    floor at up_lo and its wall at out_lo."""
    up: np.ndarray
    out: np.ndarray
    along: np.ndarray
    up_lo: float
    up_hi: float
    out_lo: float
    out_hi: float
    run: tuple[float, float]
    #: PLAN-hex17: not a flat chamfer but a FILLET in an inner corner - the quarter-round face of radius floor = wall
    #: centred at (up_hi, out_hi), tangent to the corner's floor (up_lo) and its wall (out_lo)
    arc: bool = False
    #: PLAN-hex18: a chamfer smaller than an element - the body is built with it FILLED (a sharp edge), and the nodes
    #: left outside it are moved straight onto it
    fill: bool = False
    #: PLAN-hex19: the step is cut on a level the body already has - its floor `lift` below the chamfer's lower edge
    #: (up_lo is the step's floor, the edge is at up_lo + lift), its wall `inset` behind the chamfer's upper edge
    #: (out_lo is the step's wall, the edge is at out_lo + inset). Either may be negative (a shallower step).
    lift: float = 0.0
    inset: float = 0.0
    #: PLAN-hex23: a chamfer on an edge of an END face of the sweep, made by tapering the layers - the body is built
    #: with it filled (as `fill`), a layer line lies on its lower edge, and each layer's outline is moved in onto it
    taper: bool = False

    @property
    def floor(self) -> float:
        return self.out_hi - self.out_lo

    @property
    def wall(self) -> float:
        return self.up_hi - self.up_lo

    def point(self, up: float, out: float, along: float) -> np.ndarray:
        return self.up * up + self.out * out + self.along * along


def _state(solid, p: np.ndarray, tol: float) -> str:
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_IN, TopAbs_OUT

    s = BRepClass3d_SolidClassifier(solid, gp_Pnt(*[float(x) for x in p]), tol).State()
    return "in" if s == TopAbs_IN else "out" if s == TopAbs_OUT else "on"


def _across(axis: np.ndarray) -> np.ndarray:
    k = int(np.argmin(np.abs(axis)))
    e = np.zeros(3)
    e[k] = 1.0
    e = e - axis * float(e @ axis)
    return e / np.linalg.norm(e)


def tapers_of(solid) -> list[Taper]:
    """Every whole cone of `solid` that is a hole's wall (void on its axis side, material outside it) and has two
    round ends, the narrow one no point. Never raises: a face it cannot read is no taper."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepTools import BRepTools
    from OCP.GeomAbs import GeomAbs_Cone

    lo, hi = pp.bbox(solid)
    diag = float(np.linalg.norm(hi - lo))
    tol = 1e-6 * diag + 1e-7
    found: dict[tuple, list] = {}
    for f in pp.faces_of(solid):
        try:
            s = BRepAdaptor_Surface(f)
            if s.GetType() != GeomAbs_Cone:
                continue
            cone = s.Cone()
            at, ax = pp._v(cone.Axis().Location()), pp._v(cone.Axis().Direction())
            u0, u1, v0, v1 = BRepTools.UVBounds_s(f)
            ends = []
            for v in (v0, v1):
                p = pp._v(s.Value(0.5 * (u0 + u1), v))
                z = float((p - at) @ ax)
                ends.append((z, float(np.linalg.norm((p - at) - z * ax))))
            if ax[int(np.argmax(np.abs(ax)))] < 0:      # one direction per axis line, whichever way the CAD wrote it
                ax, ends = -ax, [(-z, r) for z, r in ends]
            base = at - ax * float(at @ ax)             # the axis line's own point nearest the origin
            shift = float(at @ ax)
            (zn, rn), (zw, rw) = sorted(((z + shift, r) for z, r in ends), key=lambda e: e[1])
            key = (*np.round(base, 5).tolist(), *np.round(ax, 6).tolist(),
                   round(zn, 5), round(rn, 5), round(zw, 5), round(rw, 5))
            got = found.setdefault(key, [base, ax, zn, rn, zw, rw, 0.0])
            got[6] += abs(u1 - u0)
        except Exception as exc:  # noqa: BLE001 - a face that cannot be read is no taper
            _log.debug("cone face not read (%s)", exc)
            continue
    out: list[Taper] = []
    for base, ax, zn, rn, zw, rw, turn in found.values():
        if turn < FULL_TURN * 2.0 * math.pi or rw - rn <= tol or abs(zw - zn) <= tol or rn < POINT_SHARE * rw:
            continue
        zm, rm = 0.5 * (zn + zw), 0.5 * (rn + rw)
        e = _across(ax)
        try:
            # void inside the cone, material just outside it, on four sides
            sides = [e, np.cross(ax, e), -e, -np.cross(ax, e)]
            inside = [_state(solid, base + ax * zm + s * (rm * 0.5), tol) for s in sides[:1]]
            outside = [_state(solid, base + ax * zm + s * (rm + min(0.05 * rm, 0.25 * (rw - rn))), tol) for s in sides]
        except Exception as exc:  # noqa: BLE001 - a cone that cannot be probed is no taper
            _log.debug("cone not probed (%s)", exc)
            continue
        if inside == ["out"] and all(o == "in" for o in outside):
            out.append(Taper(at=base, axis=ax, z_narrow=float(zn), r_narrow=float(rn), z_wide=float(zw),
                             r_wide=float(rw)))
    return out


def _outward(face) -> tuple[np.ndarray, np.ndarray] | None:
    """(a point, the outward unit normal) of a flat face; None for a face that is not flat. The normal is the
    surface's own (d/du x d/dv - a plane's axis may point the other way), turned by the face's orientation."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane
    from OCP.gp import gp_Pnt, gp_Vec
    from OCP.TopAbs import TopAbs_REVERSED

    s = BRepAdaptor_Surface(face)
    if s.GetType() != GeomAbs_Plane:
        return None
    p, du, dv = gp_Pnt(), gp_Vec(), gp_Vec()
    s.D1(0.5 * (s.FirstUParameter() + s.LastUParameter()), 0.5 * (s.FirstVParameter() + s.LastVParameter()), p, du, dv)
    n = np.cross([du.X(), du.Y(), du.Z()], [dv.X(), dv.Y(), dv.Z()])
    n = n / np.linalg.norm(n)
    return pp._v(p), (-n if face.Orientation() == TopAbs_REVERSED else n)


def _corners(face) -> np.ndarray:
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_VERTEX
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    out, ex = [], TopExp_Explorer(face, TopAbs_VERTEX)
    while ex.More():
        out.append(pp._v(BRep_Tool.Pnt_s(TopoDS.Vertex_s(ex.Current()))))
        ex.Next()
    return np.array(out)


def ramps_of(solid) -> list[Ramp]:
    """PLAN-hex15: every flat face of `solid` that is a chamfer between two of its flat faces at right angles: the
    material fills the corner under it, there is nothing past the two faces or over the chamfer, and the chamfer
    runs to the body's end both ways (a rib or a ramp that stops part-way along is none). Never raises."""
    lo, hi = pp.bbox(solid)
    tol = 1e-6 * float(np.linalg.norm(hi - lo)) + 1e-7
    flats = []
    for f in pp.faces_of(solid):
        try:
            got = _outward(f)
        except Exception as exc:  # noqa: BLE001 - a face that cannot be read is no chamfer
            _log.debug("flat face not read (%s)", exc)
            continue
        if got is not None:
            flats.append((f, got[0], got[1]))
    normals: list[np.ndarray] = []
    for _f, _p, n in flats:
        if not any(float(n @ u) > 1.0 - 1e-9 for u in normals):
            normals.append(n)
    def key(n: np.ndarray, d: float) -> tuple:
        return (*[round(float(x), 6) for x in n], round(d / max(tol, 1e-12) / 1000.0))

    cands: list[tuple[float, int, Ramp, tuple, tuple, tuple]] = []
    for k, (f, p, m) in enumerate(flats):
        try:
            pts = _corners(f)
        except Exception as exc:  # noqa: BLE001 - a face that cannot be read is no chamfer
            _log.debug("flat face not read (%s)", exc)
            continue
        for i, up in enumerate(normals):
            c1 = float(m @ up)
            if not 1e-6 < c1 < 1.0 - 1e-9:
                continue
            for side in normals[i + 1:]:
                c2 = float(m @ side)
                if not (1e-6 < c2 < 1.0 - 1e-9 and abs(float(up @ side)) < 1e-9 and abs(c1 * c1 + c2 * c2 - 1.0) < 1e-9):
                    continue
                try:
                    r = _ramp(solid, m, up, side, pts, tol)
                except Exception as exc:  # noqa: BLE001 - a face that cannot be probed is no chamfer
                    _log.debug("flat face not probed (%s)", exc)
                    r = None
                if r is not None:
                    cands.append((float(np.hypot(r.floor, r.wall)), k, r, key(m, float(p @ m)), key(up, r.up_hi),
                                  key(side, r.out_hi)))
    # A side face between two chamfers reads as a chamfer between THEIR planes. The narrower face is the chamfer:
    # taken narrowest first, a face is none when it is one of the two faces a chamfer already taken lies between,
    # or lies between a chamfer already taken.
    out: list[Ramp] = []
    taken: set[tuple] = set()
    beside: set[tuple] = set()
    for _width, _k, r, me, a, b in sorted(cands, key=lambda c: (round(c[0], 9), c[1])):
        if me in beside or me in taken or a in taken or b in taken:
            continue
        out.append(r)
        taken.add(me)
        beside.update((a, b))
    return out


def _ramp(solid, m: np.ndarray, up: np.ndarray, side: np.ndarray, pts: np.ndarray, tol: float) -> Ramp | None:
    """The chamfer a flat face (outward normal `m`, corners `pts`) is between the faces looking `up` and `side`;
    None when the body is not that corner with a slice off."""
    along = np.cross(up, side)
    a, b, c = pts @ up, pts @ side, pts @ along
    r = Ramp(up=up, out=side, along=along, up_lo=float(a.min()), up_hi=float(a.max()), out_lo=float(b.min()),
             out_hi=float(b.max()), run=(float(c.min()), float(c.max())))
    if r.floor <= tol or r.wall <= tol or r.run[1] - r.run[0] <= tol:
        return None
    eps = 0.05 * min(r.floor, r.wall)
    mid = 0.5 * (r.run[0] + r.run[1])
    um, om = 0.5 * (r.up_lo + r.up_hi), 0.5 * (r.out_lo + r.out_hi)
    checks = [
        (r.point(r.up_lo + r.wall / 3.0, r.out_lo + r.floor / 3.0, mid), "in"),       # under the chamfer
        (r.point(um, om, mid) + m * eps, "out"),                                      # over it
        (r.point(um, r.out_hi + eps, mid), "out"),                                    # past the `out` face
        (r.point(r.up_hi + eps, om, mid), "out"),                                     # past the `up` face
        (r.point(r.up_lo - eps, r.out_lo - eps, mid), "in"),                          # material in the corner
        (r.point(r.up_lo - eps, r.out_lo - eps, r.run[1] + eps), "out"),              # it runs to the body's end
        (r.point(r.up_lo - eps, r.out_lo - eps, r.run[0] - eps), "out"),              # both ways (a rib is none)
    ]
    return r if all(_state(solid, p, tol) == want for p, want in checks) else None


def fillets_of(solid) -> list[Ramp]:
    """PLAN-hex17: every quarter-round face of `solid` that is a fillet in an inner corner between two of its flat
    faces at right angles: open space on the round face's axis side, material in the corner behind it, the two flat
    faces going on past it, and the fillet running to the body's end both ways. Never raises."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepTools import BRepTools
    from OCP.GeomAbs import GeomAbs_Cylinder

    lo, hi = pp.bbox(solid)
    tol = 1e-6 * float(np.linalg.norm(hi - lo)) + 1e-7
    out: list[Ramp] = []
    for f in pp.faces_of(solid):
        try:
            s = BRepAdaptor_Surface(f)
            if s.GetType() != GeomAbs_Cylinder:
                continue
            cyl = s.Cylinder()
            rad = float(cyl.Radius())
            at, ax = pp._v(cyl.Axis().Location()), pp._v(cyl.Axis().Direction())
            u0, u1, v0, v1 = BRepTools.UVBounds_s(f)
            if abs(abs(u1 - u0) - 0.5 * math.pi) > 1e-6 or rad <= tol:
                continue
            p0, p1, far = pp._v(s.Value(u0, v0)), pp._v(s.Value(u1, v0)), pp._v(s.Value(u0, v1))
            centre = at + ax * float((p0 - at) @ ax)
            up, side = (centre - p0) / rad, (centre - p1) / rad        # (from each end of the arc towards the axis)
            if abs(float(up @ side)) > 1e-6:
                continue
            along = np.cross(up, side)
            c = sorted((float(p0 @ along), float(far @ along)))
            r = Ramp(up=up, out=side, along=along, up_lo=float(centre @ up) - rad, up_hi=float(centre @ up),
                     out_lo=float(centre @ side) - rad, out_hi=float(centre @ side), run=(c[0], c[1]), arc=True)
            if r.run[1] - r.run[0] <= tol:
                continue
            eps, mid = 0.05 * rad, 0.5 * (r.run[0] + r.run[1])
            checks = [
                (r.point(r.up_hi - 0.15 * rad, r.out_hi - 0.15 * rad, mid), "out"),      # open on the axis side
                (r.point(r.up_lo + 0.1 * rad, r.out_lo + 0.1 * rad, mid), "in"),         # the fillet's own material
                (r.point(r.up_lo - eps, r.out_hi + eps, mid), "in"),                     # the floor goes on past it
                (r.point(r.up_lo + eps, r.out_hi + eps, mid), "out"),
                (r.point(r.up_hi + eps, r.out_lo - eps, mid), "in"),                     # and so does the wall
                (r.point(r.up_hi + eps, r.out_lo + eps, mid), "out"),
                (r.point(r.up_lo - eps, r.out_lo - eps, mid), "in"),                     # material in the corner
                (r.point(r.up_lo - eps, r.out_lo - eps, r.run[1] + eps), "out"),         # it runs to the body's end
                (r.point(r.up_lo - eps, r.out_lo - eps, r.run[0] - eps), "out"),         # both ways
            ]
            if all(_state(solid, p, tol) == want for p, want in checks):
                out.append(r)
        except Exception as exc:  # noqa: BLE001 - a face that cannot be read is no fillet
            _log.debug("round face not read (%s)", exc)
    return out


def _onto(feat, s):
    """Where the point `s` along a step's floor-then-wall (from the floor's outer edge) goes: (up the wall from the
    floor's level, along the floor from its outer edge). A cone or a chamfer: the same share of the way along the
    slanted line. A fillet (PLAN-hex17): the same share of the way round the quarter circle, which leaves the floor
    and reaches the wall smoothly."""
    floor, wall = feat.floor, feat.wall
    share = np.clip(np.asarray(s, float) / (floor + wall), 0.0, 1.0)
    if isinstance(feat, Ramp) and feat.arc:
        turn = share * (0.5 * math.pi)
        return wall * (1.0 - np.cos(turn)), floor * np.sin(turn)
    if isinstance(feat, Ramp) and (feat.lift or feat.inset):
        # PLAN-hex19: the chamfer's own line, from its lower edge (`lift` above the step's floor) to its upper edge
        # (`inset` short of the step's wall)
        return feat.lift + share * (wall - feat.lift), share * (floor - feat.inset)
    return share * wall, share * floor


def _step_of(r: Ramp, solid, tol: float):
    """The box that squares this chamfer: from the step's inner corner out past both faces and both ends (open
    space there, by the reading)."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    del solid, tol
    pad = 0.05 * min(r.floor, r.wall)
    p = r.point(r.up_lo, r.out_lo, r.run[0] - pad)
    ax = gp_Ax2(gp_Pnt(*[float(x) for x in p]), gp_Dir(*[float(x) for x in r.up]), gp_Dir(*[float(x) for x in r.out]))
    return BRepPrimAPI_MakeBox(ax, float(r.floor + pad), float(r.run[1] - r.run[0] + 2.0 * pad), float(r.wall + pad)).Shape()


def _fill_of(r: Ramp):
    """PLAN-hex18: the slice a chamfer cut off its edge (a three-sided bar along its whole length)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon
    from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
    from OCP.gp import gp_Pnt, gp_Vec

    pts = [r.point(r.up_hi, r.out_lo, r.run[0]), r.point(r.up_hi, r.out_hi, r.run[0]),
           r.point(r.up_lo, r.out_hi, r.run[0])]
    wire = BRepBuilderAPI_MakePolygon(*[gp_Pnt(*[float(v) for v in p]) for p in pts], True).Wire()
    length = r.along * (r.run[1] - r.run[0])
    return BRepPrimAPI_MakePrism(BRepBuilderAPI_MakeFace(wire).Face(), gp_Vec(*[float(v) for v in length])).Shape()


def _on_levels(solid, tapers: list, ramps: list, size_mm: float, tol: float) -> list:
    """PLAN-hex19: the chamfers with each step's floor and wall cut on a level the body already has, where one lies
    within LEVEL_SNAP of the element size: a flat face's, a cone's narrow end, or the step of a chamfer taken before
    it (larger first). A deeper step must still have material in its corner. Fillets and filled chamfers: as read."""
    reach = LEVEL_SNAP * float(size_mm)
    have: list[tuple[np.ndarray, float]] = []
    for f in pp.faces_of(solid):
        try:
            got = _outward(f)
        except Exception as exc:  # noqa: BLE001 - a face that cannot be read gives no level
            _log.debug("flat face not read (%s)", exc)
            continue
        if got is not None:
            have.append((got[1], float(got[0] @ got[1])))
    for t in tapers:
        have.append((t.axis, float((t.at + t.axis * t.z_narrow) @ t.axis)))

    def shift(d: np.ndarray, lo: float, span: float) -> float:
        at = [float(n @ d) * level for n, level in have if abs(float(n @ d)) > 1.0 - 1e-9]
        deeper = [lo - x for x in at if tol < lo - x < reach - tol]       # (half an element apart: two layers)
        if deeper:
            return min(deeper)
        shallower = [x - lo for x in at if tol < x - lo < min(reach, 0.5 * span) - tol]
        return -min(shallower) if shallower else 0.0

    out: list = list(ramps)
    order = sorted(range(len(ramps)), key=lambda k: (-round(min(ramps[k].floor, ramps[k].wall), 9), k))
    for k in order:
        r = ramps[k]
        if not r.arc and not r.fill:
            lift, inset = shift(r.up, r.up_lo, r.wall), shift(r.out, r.out_lo, r.floor)
            if lift or inset:
                cut = replace(r, up_lo=r.up_lo - lift, out_lo=r.out_lo - inset, lift=lift, inset=inset)
                eps = 0.05 * min(r.floor, r.wall)
                mid = 0.5 * (r.run[0] + r.run[1])
                if _state(solid, cut.point(cut.up_lo - eps, cut.out_lo - eps, mid), tol) == "in":
                    out[k] = r = cut
        have.extend(((r.up, r.up_lo), (r.out, r.out_lo)))
    return out


def squared(solid, size_mm: float | None = None, *, levels: bool = True) -> tuple[object, list] | None:
    """(the solid with every tapered hole squared into a step, the tapers); None when it has none or the cut does not
    leave one solid. With the element size given, a chamfer smaller than an element is filled instead (PLAN-hex18)
    and, with `levels`, a step is cut on a level the body already has within half an element (PLAN-hex19; as read
    when that cut does not leave one solid). Never raises."""
    try:
        tapers = tapers_of(solid)
        ramps = [*ramps_of(solid), *fillets_of(solid)]
        if not tapers and not ramps:
            return None
        if size_mm:
            # (PLAN-hex21: AT the share counts as under it, firmly - a 1 mm chamfer at 2.5 mm measured either side of
            # it edge by edge: two edges filled, two not, one corner mitred, a hexahedron inside out)
            ramps = [replace(r, fill=True) if not r.arc and min(r.floor, r.wall) <= FILL_BELOW * float(size_mm) * (1.0 + 1e-6) else r
                     for r in ramps]
        if size_mm and levels:
            lo, hi = pp.bbox(solid)
            on = _on_levels(solid, tapers, ramps, float(size_mm), 1e-6 * float(np.linalg.norm(hi - lo)) + 1e-7)
            if any(a is not b for a, b in zip(on, ramps, strict=True)):
                got = _cut_steps(solid, tapers, on)
                if got is not None:
                    return got
        return _cut_steps(solid, tapers, ramps)
    except Exception as exc:  # noqa: BLE001 - no squared solid: the body is meshed as it is
        _log.info("tapered holes not squared (%s: %s)", type(exc).__name__, exc)
        return None


def _end_leg(r: Ramp, axis: np.ndarray):
    """PLAN-hex23: a chamfer seen from the END face it lies on - (that face's outward normal c, the level of the
    chamfer's lower edge along c, the side face's outward normal d, that face's position along d, the chamfer's width
    in from it, its height); None when neither of its faces is an end face of a sweep along `axis`."""
    for c in (r.up, r.out):
        if abs(float(c @ axis)) > 1.0 - 1e-9:
            level, d, at, width = _legs(r, c)
            return c, float(level), d, float(at), float(width), float(r.wall if c is r.up else r.floor)
    return None


def tapering(solid, axis: np.ndarray, size_mm: float | None = None) -> tuple[object, list] | None:
    """PLAN-hex23: (the solid with every chamfer on an edge of an end face of a sweep along `axis` FILLED and every
    other slanted face squared as `squared` does, the tapers - those chamfers with `taper` set); None when the body
    has no such chamfer or the cut does not leave one solid. Never raises."""
    try:
        axis = np.asarray(axis, float)
        ramps = [*ramps_of(solid), *fillets_of(solid)]
        ramps = [replace(r, fill=True, taper=True) if not r.arc and _end_leg(r, axis) is not None else r
                 for r in ramps]
        if not any(r.taper for r in ramps):
            return None
        if size_mm:
            # (a chamfer smaller than an element stays PLAN-hex18's: one line of nodes, no thin layer of its own)
            ramps = [replace(r, taper=False) if not r.arc
                     and min(r.floor, r.wall) <= FILL_BELOW * float(size_mm) * (1.0 + 1e-6) else r for r in ramps]
            if not any(r.taper for r in ramps):
                return None
        return _cut_steps(solid, tapers_of(solid), ramps)
    except Exception as exc:  # noqa: BLE001 - no such body: the step's mesh stands
        _log.info("chamfers not filled for tapered layers (%s: %s)", type(exc).__name__, exc)
        return None


def layer_lines(tapers: list, axis: np.ndarray) -> list[float]:
    """PLAN-hex23: where a layer line must lie for the tapered chamfers - each one's lower edge, as x . axis."""
    out: list[float] = []
    for r in tapers:
        if isinstance(r, Ramp) and r.taper:
            c, level, *_rest = _end_leg(r, np.asarray(axis, float))
            out.append(level * float(c @ axis))
    return sorted({round(v, 9) for v in out})


#: PLAN-hex28: A LAYER LINE NEARER THAN A QUARTER OF AN ELEMENT TO A CHAMFER'S LOWER EDGE IS THAT CHAMFER'S LINE.
#: Tapered layers need a layer line on each chamfer's lower edge. When another level of the body lies just beside it
#: (a countersink ending 1 mm under a 3 mm chamfer's lower edge), the two lines made a layer 1 mm thin across the
#: whole body: fine at 4 mm elements, every one of its cells past the limit of five from 5 mm up (a plate with four
#: countersinks and chamfered edges at 7 mm: 216 of 1,120 elements, longest edge over shortest 12.2 - and at 6 mm
#: the tapered layers lost to the older way, which left 48 past a limit at the plate's corners). Now a chamfer's
#: line nearer than LAYER_MERGE elements to a level the body already has makes no layer of its own: the layer line
#: there is lifted onto the chamfer's lower edge at the outline, the rows within the chamfer's reach following
#: (never as far as a face that line lies on - a countersink's floor stays where it is).
RULE_MERGE = "PLAN-hex28"
LAYER_MERGE = 0.25


def taper_layers(xyz: np.ndarray, hexa, penta, tapers: list, axis: np.ndarray, tol: float, lift: float = 0.0,
                 share: float = 1.0) -> tuple:
    """PLAN-hex23: (the nodes of a mesh of the body with its tapered chamfers FILLED, each layer's outline moved in
    onto its chamfer and the rows near the outline following; {"edges", "reach_mm" (per chamfer), "moved_mm"}; the
    nodes now on a chamfer, above its lower edge).
    Every move is read from the nodes as they are given (two chamfers at a corner each move the corner's nodes their
    own way: the corner's column is the line between them). Raises ValueError when a chamfer has no room for its
    rows to follow (a hole or another face nearer than TAPER_ROOM of its widths) or no layer line on its lower
    edge."""
    xyz = np.asarray(xyz, float)
    axis = np.asarray(axis, float)
    faces, normals = _skin(xyz, hexa, penta)
    # PLAN-hex28, `lift`: a chamfer with no layer line on its lower edge takes the nearest one, no farther than
    # `lift`: lifted onto the edge at the outline, less and less over the chamfer's reach (two chamfers at a corner:
    # the greater move of the two)
    lifted, lift_by = np.zeros_like(xyz), np.zeros(len(xyz))
    for r in tapers:
        if not (isinstance(r, Ramp) and r.taper) or lift <= 0.0:
            continue
        c, level, d, at, width, height = _end_leg(r, axis)
        up, depth, run = xyz @ c - level, at - xyz @ d, xyz @ r.along
        inside = (run >= r.run[0] - tol) & (run <= r.run[1] + tol) & (depth >= -tol)
        edge = inside & (np.abs(depth) <= tol)
        if not edge.any() or (edge & (np.abs(up) <= tol)).any():
            continue
        u0 = float(up[edge][np.argmin(np.abs(up[edge]))])
        if abs(u0) > lift + tol:
            continue
        line = inside & (np.abs(up - u0) <= tol)
        room = np.inf
        for fc, nm in zip(faces, normals, strict=True):
            other = fc[np.abs(nm @ c) > 1e-6].ravel()
            other = other[line[other] & (depth[other] > 10.0 * tol)]
            if len(other):
                room = min(room, float(depth[other].min()))
        reach = min(TAPER_REACH * width, room)
        if reach < TAPER_ROOM * width - tol:
            continue
        # (a straight slope: every face of the lifted line stays flat, whatever its shape in plan)
        by = np.where(line, abs(u0) * np.clip(1.0 - depth / reach, 0.0, 1.0), 0.0)
        more = by > lift_by
        lifted[more] = (-np.sign(u0) * c)[None, :] * by[more, None]
        lift_by[more] = by[more]
    xyz = xyz + lifted
    total = np.zeros_like(xyz)
    reaches: list[float] = []
    on = np.zeros(len(xyz), bool)
    for r in tapers:
        if not (isinstance(r, Ramp) and r.taper):
            continue
        c, level, d, at, width, height = _end_leg(r, axis)
        up, depth, run = xyz @ c - level, at - xyz @ d, xyz @ r.along
        inside = (run >= r.run[0] - tol) & (run <= r.run[1] + tol) & (depth >= -tol)
        above = inside & (up > tol)
        if not (inside & (np.abs(up) <= tol) & (np.abs(depth) <= tol)).any():
            raise ValueError("no layer line on a chamfer's lower edge")
        # the room: the nearest node of the skin, over the lower edge, on a face this move would carry off its place
        room = np.inf
        for fc, nm in zip(faces, normals, strict=True):
            other = fc[np.abs(nm @ d) > 1e-6].ravel()
            other = other[above[other] & (depth[other] > 10.0 * tol)]
            if len(other):
                room = min(room, float(depth[other].min()))
        reach = min(TAPER_REACH * width, room)
        if reach < TAPER_ROOM * width - tol:
            raise ValueError(f"a chamfer {width:.3g} mm wide has {room:.3g} mm of room for its rows")
        reach = max(TAPER_ROOM * width, float(share) * reach)        # (`share`: the rows follow over less of it)
        ease = float(np.clip(TAPER_SQUEEZE * reach / width, 1.0, TAPER_EASE))
        follow = np.clip(1.0 - depth / reach, 0.0, 1.0) ** ease
        shift = np.where(above, np.clip(up, 0.0, height) * (width / height) * follow, 0.0)
        total -= d[None, :] * shift[:, None]
        on |= above & (np.abs(depth) <= tol)
        reaches.append(round(float(reach), 4))
    if not reaches:
        return xyz.copy(), {"edges": 0, "reach_mm": [], "moved_mm": 0.0}, on
    rec = {"edges": len(reaches), "reach_mm": reaches, "moved_mm": round(float(np.linalg.norm(total, axis=1).max()), 4)}
    if float(lift_by.max()) > 0.0:
        rec["line_lifted_mm"] = round(float(lift_by.max()), 4)
    return xyz + total, rec, on


def _cut_steps(solid, tapers: list, ramps: list) -> tuple[object, list] | None:
    """`squared`'s cut: None when it does not leave one solid with no taper, chamfer or fillet left."""
    try:
        from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
        from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
        from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
        from OCP.TopTools import TopTools_ListOfShape

        lo, hi = pp.bbox(solid)
        tol = 1e-6 * float(np.linalg.norm(hi - lo)) + 1e-7
        args, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
        body = solid
        if any(r.fill for r in ramps):
            from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse

            f_args, f_tools = TopTools_ListOfShape(), TopTools_ListOfShape()
            f_args.Append(solid)
            for r in ramps:
                if r.fill:
                    f_tools.Append(_fill_of(r))
            fuse = BRepAlgoAPI_Fuse()
            fuse.SetArguments(f_args)
            fuse.SetTools(f_tools)
            fuse.SetRunParallel(False)
            fuse.Build()
            if not fuse.IsDone():
                return None
            whole = ShapeUpgrade_UnifySameDomain(fuse.Shape(), True, True, True)
            whole.Build()
            filled = pp.solids_of(whole.Shape())
            if len(filled) != 1:
                return None
            body = filled[0]
        args.Append(body)
        for t in tapers:
            up = 1.0 if t.z_wide > t.z_narrow else -1.0
            # past the wide end only into open space (the hole's mouth): never into material
            past = 0.05 * t.wall
            e = _across(t.axis)
            open_ = all(_state(solid, t.at + t.axis * (t.z_wide + up * past) + s * (0.98 * t.r_wide), tol) == "out"
                        for s in (e, -e, np.cross(t.axis, e), -np.cross(t.axis, e)))
            length = t.wall + (past if open_ else 0.0)
            start = t.at + t.axis * t.z_narrow
            tools.Append(BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(*[float(x) for x in start]),
                                                         gp_Dir(*[float(x) for x in t.axis * up])),
                                                  float(t.r_wide), float(length)).Shape())
        for r in ramps:
            if not r.fill:
                tools.Append(_step_of(r, solid, tol))
        if tools.Size():
            op = BRepAlgoAPI_Cut()
            op.SetArguments(args)
            op.SetTools(tools)
            op.SetRunParallel(False)
            op.Build()
            if not op.IsDone():
                return None
            u = ShapeUpgrade_UnifySameDomain(op.Shape(), True, True, True)
            u.Build()
            got = pp.solids_of(u.Shape())
        else:
            got = [body]
        if len(got) != 1 or tapers_of(got[0]) or ramps_of(got[0]) or fillets_of(got[0]):
            return None
        return got[0], [*tapers, *ramps]
    except Exception as exc:  # noqa: BLE001 - no squared solid: the body is meshed as it is
        _log.info("tapered holes not squared (%s: %s)", type(exc).__name__, exc)
        return None


#: PLAN-hex15: THE ROWS BEHIND A SLANTED FACE FOLLOW IT. Moving only the step's own nodes leaves the whole move in
#: the first row behind them: a chamfer 1.5 elements wide or more shears that row to 30 - 37 degrees. So the nodes
#: behind the step take a share of the move of the step point nearest them, falling to nothing over SPREAD_REACH
#: times the step's size - and sooner wherever a node that must stay where it is (one on another face of the body,
#: on a hole, on another step) stands nearer. No node on the body's surface leaves its face.
SPREAD_REACH = 3.0
#: ... and beside a corner where two chamfers meet, the length (in reaches) over which the rows' share rises from none
SPREAD_RISE = 1.0
_HEX_FACES = ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7))
_PENTA_QUADS = ((0, 1, 4, 3), (1, 2, 5, 4), (2, 0, 3, 5))
_PENTA_TRIS = ((0, 2, 1), (3, 4, 5))


def _skin(xyz: np.ndarray, hexa, penta) -> tuple[list[np.ndarray], list[np.ndarray]]:
    """The mesh's outer faces: ([quads (m, 4), triangles (k, 3)], their unit normals, either way round)."""
    hexa = np.asarray(hexa, int).reshape(-1, 8)
    penta = np.asarray(penta, int).reshape(-1, 6)
    faces, normals = [], []
    for stack, width in (([hexa[:, list(fc)] for fc in _HEX_FACES] + [penta[:, list(fc)] for fc in _PENTA_QUADS], 4),
                         ([penta[:, list(fc)] for fc in _PENTA_TRIS], 3)):
        every = np.vstack(stack) if stack else np.zeros((0, width), int)
        if len(every):
            _u, first, count = np.unique(np.sort(every, axis=1), axis=0, return_index=True, return_counts=True)
            every = every[first[count == 1]]
        p = xyz[every]
        n = (np.cross(p[:, 2] - p[:, 0], p[:, 3] - p[:, 1]) if width == 4
             else np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])) if len(every) else np.zeros((0, 3))
        faces.append(every)
        normals.append(n / np.maximum(np.linalg.norm(n, axis=1), 1e-300)[:, None])
    return faces, normals


def _frame(feat, xyz: np.ndarray, tol: float):
    """A step's own coordinates of every node: (a: up the wall from the floor's level; t: along the floor from the
    edge that does not move toward the wall; c: along the step's length; the unit vectors of a and of t; floor;
    wall; the length round when the step closes on itself, else 0; whether the node lies within its length)."""
    n = len(xyz)
    if isinstance(feat, Ramp):
        a = xyz @ feat.up - feat.up_lo
        t = feat.out_hi - xyz @ feat.out
        c = xyz @ feat.along
        within = (c >= feat.run[0] - tol) & (c <= feat.run[1] + tol)
        return (a, t, c, np.broadcast_to(feat.up, (n, 3)), np.broadcast_to(-feat.out, (n, 3)), feat.floor, feat.wall,
                0.0, within)
    rel = xyz - feat.at
    z = rel @ feat.axis
    radial = rel - z[:, None] * feat.axis
    rho = np.linalg.norm(radial, axis=1)
    unit = radial / np.maximum(rho, 1e-300)[:, None]
    sign = 1.0 if feat.z_wide > feat.z_narrow else -1.0
    u = np.cross(feat.axis, [1.0, 0.0, 0.0] if abs(feat.axis[0]) < 0.9 else [0.0, 1.0, 0.0])
    u = u / np.linalg.norm(u)
    c = np.arctan2(radial @ np.cross(feat.axis, u), radial @ u) * feat.r_wide
    return ((z - feat.z_narrow) * sign, rho - feat.r_narrow, c, np.broadcast_to(feat.axis * sign, (n, 3)), unit,
            feat.floor, feat.wall, 2.0 * np.pi * feat.r_wide, np.ones(n, bool))


def _spread(xyz: np.ndarray, feats: list, picks: list[np.ndarray], tol: float, hexa, penta) -> np.ndarray:
    """PLAN-hex15: the move of every node that is on no step - its share of the move of the step point nearest it.
    `picks`: per step, the nodes on it (they have their own move)."""
    steps = np.logical_or.reduce(picks) if picks else np.zeros(len(xyz), bool)
    faces, normals = _skin(xyz, hexa, penta)
    n = len(xyz)
    skin = np.zeros(n, bool)
    for fc in faces:
        skin[fc.ravel()] = True
    extra = np.zeros_like(xyz)
    for feat, own in zip(feats, picks, strict=True):
        if isinstance(feat, Ramp) and feat.fill:
            continue                                   # (one line of nodes, moved less than half an element: no rows)
        a, t, c, e_a, e_t, floor, wall, round_, within = _frame(feat, xyz, tol)
        under = (a < -tol) & (t >= -tol) & (t <= floor + tol)                 # under the floor
        behind = (t > floor + tol) & (a >= -tol) & (a <= wall + tol)          # behind the wall
        corner = (a < -tol) & (t > floor + tol)
        # the step point nearest each node (s along floor-then-wall) and where that point goes
        s_near = np.where(under, np.clip(t, 0.0, floor), np.where(behind, floor + np.clip(a, 0.0, wall), floor))
        to_a, to_t = _onto(feat, s_near)
        d_a = to_a - np.where(behind, np.clip(a, 0.0, wall), 0.0)
        d_t = to_t - np.where(under, np.clip(t, 0.0, floor), floor)
        size = np.where(under | behind | corner, np.maximum(np.abs(d_a), np.abs(d_t)), 0.0)
        deep = np.where(under, -a, np.where(behind, t - floor, np.where(corner, np.maximum(-a, t - floor), np.inf)))
        reach = SPREAD_REACH * max(floor, wall)
        near = (under | behind | corner) & within & (size > tol) & (deep < reach)
        sup = near & ~steps
        if not sup.any():
            continue
        # the nodes that must stay: on the body's surface (but for a chamfer's own end faces, where the move lies in
        # the face), and on any other step
        held = skin.copy()
        if isinstance(feat, Ramp):
            held[:] = False
            for fc, nm in zip(faces, normals, strict=True):
                bad = np.linalg.norm(np.cross(nm, feat.along), axis=1) > 1e-6
                held[fc[bad].ravel()] = True
        stay = near & (held | steps) & ~own
        cs = np.linspace(float(c[sup].min()), float(c[sup].max()), 257)
        room = np.full(len(cs), reach)

        def along(mask: np.ndarray, cs=cs, c=c, round_=round_) -> np.ndarray:
            gap = np.abs(cs[:, None] - c[mask][None, :])
            return np.minimum(gap, round_ - gap) if round_ > 0.0 else gap

        if stay.any():
            room = np.minimum(room, (deep[stay][None, :] + along(stay)).min(axis=1))
        # ... and where this step shares nodes with another (two chamfers at a corner of the body: there the step's
        # own nodes take the lesser move), the rows behind take none AT the corner and their full share only a
        # reach away from it, rising evenly along the step - not steeply, which twists the faces beside the corner
        shared = own & np.logical_or.reduce([p for p in picks if p is not own] or [np.zeros(n, bool)])
        rise = (np.clip(along(shared).min(axis=1) / (SPREAD_RISE * reach), 0.0, 1.0) if shared.any()
                else np.ones(len(cs)))
        here = np.interp(c[sup], cs, room)
        share = np.where(here > 1e-9, np.clip(1.0 - deep[sup] / np.maximum(here, 1e-9), 0.0, 1.0), 0.0)
        share = share * np.interp(c[sup], cs, rise)
        share[held[sup]] = 0.0
        extra[sup] += (d_a[sup] * share)[:, None] * e_a[sup] + (d_t[sup] * share)[:, None] * e_t[sup]
    return extra


#: PLAN-hex20: ONE SMOOTH MOVE FOR ALL THE NODES NEAR THE STEPS. `_spread` gives each node a share of the move of
#: ONE step's nearest point, and stops at the first node that must stay: beside a 4 mm chamfer at 4 mm the top
#: face's own nodes stop every row, and where two chamfers meet the corner's first inner node stays while its three
#: neighbours rise (a face twisted 25 degrees, read on dev). Here every free node's move is solved at once: each of
#: its three components is the weighted mean of its neighbours' (a Laplace solve), with the steps' nodes held at
#: their own move, a node of the skin held in the direction of its face (it slides in the face, never off it), and
#: nothing moving further than SPREAD_REACH from a step. An edge ALONG a component weighs SMOOTH_ALONG of one across
#: it: squeezing a row costs little, shearing it costs a folded face.
RULE_SMOOTH = "PLAN-hex20"
SMOOTH_ALONG = 0.25
SMOOTH_SKIN = 1.0
_HEX_EDGES = ((0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7))
_PENTA_EDGES = ((0, 1), (1, 2), (2, 0), (3, 4), (4, 5), (5, 3), (0, 3), (1, 4), (2, 5))


def _smooth(start: np.ndarray, moved: np.ndarray, pinned: np.ndarray, hexa, penta, reach: float,
            lines: list[tuple] = ()) -> np.ndarray:
    """PLAN-hex20: `moved` (the steps' own nodes on their slanted faces, every other node where it was) with the
    nodes within `reach` of a step moved smoothly after them. `pinned`: the steps' nodes. `lines`: _mitre_lines."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.linalg import spsolve
    from scipy.spatial import cKDTree

    n = len(start)
    hexa = np.asarray(hexa, int).reshape(-1, 8)
    penta = np.asarray(penta, int).reshape(-1, 6)
    pairs = [hexa[:, list(e)] for e in _HEX_EDGES] + [penta[:, list(e)] for e in _PENTA_EDGES]
    edges = np.unique(np.sort(np.vstack(pairs), axis=1), axis=0)
    step = moved - start
    went = pinned & (np.linalg.norm(step, axis=1) > 1e-12)
    if not went.any():
        return moved
    near = cKDTree(start[went]).query(start, distance_upper_bound=float(reach))[0] < np.inf
    faces, normals = _skin(start, hexa, penta)
    out = np.array(moved, float)
    skin = np.zeros(n, bool)
    for fc in faces:
        skin[np.asarray(fc, int).ravel()] = True
    on_skin = skin[edges[:, 0]] & skin[edges[:, 1]]
    e = start[edges[:, 1]] - start[edges[:, 0]]
    e = e / np.maximum(np.linalg.norm(e, axis=1), 1e-300)[:, None]
    for k in range(3):
        held = pinned | ~near
        for fc, nm in zip(faces, normals, strict=True):
            held[fc[np.abs(nm[:, k]) > 1e-6].ravel()] = True
        free = np.flatnonzero(~held)
        if not len(free):
            continue
        w = SMOOTH_ALONG + (1.0 - SMOOTH_ALONG) * (1.0 - e[:, k] ** 2)
        w = np.where(on_skin, SMOOTH_SKIN + (1.0 - SMOOTH_SKIN) * (1.0 - e[:, k] ** 2), w)
        at = np.full(n, -1)
        at[free] = np.arange(len(free))
        i, j = edges[:, 0], edges[:, 1]
        rhs = np.zeros(len(free))
        rows, cols, vals = [], [], []
        for a, b in ((i, j), (j, i)):
            mine = at[a] >= 0
            rows.append(at[a][mine])
            cols.append(at[a][mine])
            vals.append(w[mine])
            both = mine & (at[b] >= 0)
            rows.append(at[a][both])
            cols.append(at[b][both])
            vals.append(-w[both])
            edge = mine & (at[b] < 0)
            np.add.at(rhs, at[a][edge], w[edge] * step[b[edge], k] * pinned[b[edge]])
        lap = coo_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))),
                         shape=(len(free), len(free))).tocsc()
        out[free, k] = start[free, k] + spsolve(lap, rhs)
    for on, line, c in lines:
        sel = on & ~pinned
        u = out[sel] - start[sel]
        out[sel] = start[sel] + (u @ c)[:, None] * c[None, :] + (u @ line)[:, None] * line[None, :]
    return out


def _move_ramp(xyz: np.ndarray, r: Ramp, tol: float) -> tuple[np.ndarray, np.ndarray, dict]:
    """Per node: (picked, its move) onto this chamfer - a node s along floor-then-wall, from the floor's outer edge,
    goes to the same share of the way up the chamfer's line."""
    up, side, run = xyz @ r.up, xyz @ r.out, xyz @ r.along
    inside = (run >= r.run[0] - tol) & (run <= r.run[1] + tol)
    if r.fill:
        # PLAN-hex18: every node left outside the chamfer's plane (in the slice that was filled) goes straight onto it
        beyond = (up - r.up_lo) / r.wall + (side - r.out_lo) / r.floor - 1.0
        pick = inside & (beyond > tol / min(r.floor, r.wall)) & (up <= r.up_hi + tol) & (side <= r.out_hi + tol)
        dist = beyond / (1.0 / r.wall ** 2 + 1.0 / r.floor ** 2)
        move = np.zeros_like(xyz)
        move[pick] = -(r.up[None, :] * (dist[pick] / r.wall)[:, None] + r.out[None, :] * (dist[pick] / r.floor)[:, None])
        return pick, move, {"floor_nodes": int(pick.sum()), "wall_nodes": int(pick.sum()),
                            "moved_mm": round(float(np.linalg.norm(move, axis=1).max()) if pick.any() else 0.0, 4)}
    floor = inside & (np.abs(up - r.up_lo) <= tol) & (side >= r.out_lo - tol) & (side <= r.out_hi + tol)
    wall = inside & (np.abs(side - r.out_lo) <= tol) & (up >= r.up_lo - tol) & (up <= r.up_hi + tol) & ~floor
    s = np.where(floor, r.out_hi - side, r.floor + (up - r.up_lo))
    to_up, to_in = _onto(r, s)
    pick = floor | wall
    move = np.zeros_like(xyz)
    move[pick] = (r.up[None, :] * (r.up_lo + to_up[pick] - up[pick])[:, None]
                  + r.out[None, :] * (r.out_hi - to_in[pick] - side[pick])[:, None])
    # (a fillet smaller than an element has the corner's own line of nodes and no other: that line carries it)
    return pick, move, {"floor_nodes": int(floor.sum()), "wall_nodes": int(wall.sum()) + (int(floor.sum()) if r.arc else 0),
                        "moved_mm": round(float(np.linalg.norm(move, axis=1).max()) if pick.any() else 0.0, 4)}


def _edge_pairs(hexa, penta) -> np.ndarray:
    """Every element edge of the mesh, both ways round: (n, 2) node pairs."""
    pairs = []
    for conn, idx in ((hexa, _HEX_EDGES), (penta, _PENTA_EDGES)):
        if conn is not None and len(conn):
            conn = np.asarray(conn, int)
            pairs.append(np.vstack([conn[:, [a, b]] for a, b in idx]))
    if not pairs:
        return np.zeros((0, 2), int)
    pairs = np.unique(np.sort(np.vstack(pairs), axis=1), axis=0)
    return np.vstack([pairs, pairs[:, ::-1]])


def _column_axis(xyz: np.ndarray, ramps: list, pairs: np.ndarray, tol: float) -> np.ndarray | None:
    """PLAN-hex30: the direction of the mesh's columns beside its small (filled) chamfers, where a ROW meets such a
    chamfer's edge at a slant of more than COLUMN_FROM - else None. Of the two faces that met at the sharp edge,
    the one whose element edges leave the edge at a slant is the face the mesh was laid out on; the columns go
    square to it."""
    picks = [_move_ramp(xyz, r, tol)[0] for r in ramps]
    on = np.sum(picks, axis=0)
    for r, pick in zip(ramps, picks, strict=True):
        if not r.fill:
            continue
        mine = pairs[pick[pairs[:, 0]] & (on[pairs[:, 0]] == 1) & (on[pairs[:, 1]] == 0)]
        if not len(mine):
            continue
        d = xyz[mine[:, 1]] - xyz[mine[:, 0]]
        worst = []
        for level, into in ((r.out, r.up), (r.up, r.out)):
            inward = -(d @ into)
            ok = (np.abs(d @ level) <= tol) & (inward > tol)
            worst.append(float(np.abs(d[ok] @ r.along / inward[ok]).max()) if ok.any() else 0.0)
        if max(worst) > COLUMN_FROM and min(worst) <= COLUMN_STRAIGHT:
            return np.asarray(r.out if worst[0] > worst[1] else r.up, float)
    return None


def _down_columns(xyz: np.ndarray, move: np.ndarray, tops: np.ndarray, fixed: np.ndarray, pairs: np.ndarray,
                  axis: np.ndarray, tol: float) -> tuple[np.ndarray, np.ndarray]:
    """PLAN-hex30: (per node its move, the nodes moved) for the nodes in the column under each node of `tops`, which
    moves by `move` along `axis`: each by its share of the way up its column (the column's foot, or its first node
    another step holds, stays), so the layers under a chamfer's line stay evenly spaced."""
    more = np.zeros_like(xyz)
    took = np.zeros(len(xyz), bool)
    d = xyz[pairs[:, 1]] - xyz[pairs[:, 0]]
    run = d @ axis
    straight = np.linalg.norm(d - run[:, None] * axis[None, :], axis=1) <= tol
    step = {}
    for (a, b), go, ok in zip(pairs.tolist(), run.tolist(), straight.tolist(), strict=True):
        if ok and abs(go) > tol:
            step[(a, go > 0.0)] = b
    for top in np.flatnonzero(tops).tolist():
        went = float(move[top] @ axis)
        if abs(went) <= tol:
            continue
        chain, at = [], top
        while (at, went > 0.0) in step:
            at = step[(at, went > 0.0)]
            chain.append(at)
            if fixed[at] or tops[at]:
                break
        if len(chain) < 2:
            continue
        foot = xyz[chain[-1]] @ axis
        whole = (xyz[top] @ axis) - foot
        for n in chain[:-1]:
            more[n] += went * ((xyz[n] @ axis) - foot) / whole * axis
            took[n] = True
    return more, took


def move_onto(xyz: np.ndarray, tapers: list, tol: float, *, hexa=None, penta=None,
              follow: float | str = 1.0, stay: np.ndarray | None = None) -> tuple[np.ndarray, list[dict]]:
    """The nodes of a mesh of the squared solid with each step's floor and wall nodes moved onto its cone or its
    chamfer: a node s along floor-then-wall (of length floor + wall) goes to the same share of the way along the
    slanted line; on a cone, at its own angle round the axis. With the mesh's bricks (`hexa`, `penta`) given, the
    nodes behind each step follow it (`_spread`, by the share `follow` of their full move); without, no other node
    moves. A node on two chamfers that meet at a corner of the
    body takes both moves, and along the direction they share the smaller one (the corner's own ridge). `stay`
    (PLAN-hex23): nodes no step's rows take with them - the elements ON a chamfer made by tapered layers, whose
    corners are AT the limit as they lie (measured: a countersink's smooth move 12 mm away turned them 2 degrees,
    120 elements past; a step's own nodes still go onto its face). Returns
    (the moved nodes, one record per taper or chamfer: {"floor_nodes", "wall_nodes", "moved_mm" (the furthest)})."""
    out = np.array(xyz, float)
    start = out.copy()
    picks: dict[int, np.ndarray] = {}
    recs: list[dict] = []
    # chamfers first, all read from the nodes as they are (two of them share the nodes of a corner)
    ramps = [r for r in tapers if isinstance(r, Ramp)]
    axis, columns = None, np.zeros(len(out), bool)
    if hexa is not None and COLUMN_FROM > 0.0 and any(r.fill for r in ramps):
        pairs = _edge_pairs(hexa, penta)
        axis = _column_axis(out, ramps, pairs, tol)
    total = np.zeros_like(out)
    held: list[tuple[Ramp, np.ndarray, np.ndarray]] = []
    for k, r in enumerate(tapers):
        if not isinstance(r, Ramp):
            continue
        pick, move, rec = _move_ramp(out, r, tol)
        if axis is not None and r.fill and pick.any():
            # PLAN-hex30: onto the chamfer's plane along the node's own column, not across the edge
            beyond = ((out @ r.up) - r.up_lo) / r.wall + ((out @ r.out) - r.out_lo) / r.floor - 1.0
            slope = float(r.up @ axis) / r.wall + float(r.out @ axis) / r.floor
            move = np.zeros_like(out)
            move[pick] = -(beyond[pick] / slope)[:, None] * axis[None, :]
            rec = {**rec, "moved_mm": round(float(np.linalg.norm(move, axis=1).max()), 4), "columns": True}
        picks[k] = pick
        for other, opick, omove in held:
            both = pick & opick
            if not both.any():
                continue
            for c in (r.up, r.out):
                if any(float(c @ d) > 1.0 - 1e-9 for d in (other.up, other.out)):
                    mine, theirs = move[both] @ c, omove[both] @ c
                    # (the shared direction counted once, at the smaller of the two moves)
                    total[both] -= np.maximum(mine, theirs)[:, None] * c[None, :]
        total += move
        held.append((r, pick, move))
        recs.append(rec)
    if axis is not None:
        tops = np.logical_or.reduce([p for r, p, _m in held if r.fill])
        fixed = np.logical_or.reduce([p for r, p, _m in held if not r.fill] or [np.zeros(len(out), bool)])
        more, took = _down_columns(out, total, tops, fixed, pairs, axis, tol)
        total = total + more
        columns = tops | took
    out = out + total
    for k, t in enumerate(tapers):
        if isinstance(t, Ramp):
            continue
        rel = out - t.at
        z = rel @ t.axis
        radial = rel - z[:, None] * t.axis
        rho = np.linalg.norm(radial, axis=1)
        lo_z, hi_z = min(t.z_narrow, t.z_wide), max(t.z_narrow, t.z_wide)
        floor = (np.abs(z - t.z_narrow) <= tol) & (rho >= t.r_narrow - tol) & (rho <= t.r_wide + tol)
        wall = (np.abs(rho - t.r_wide) <= tol) & (z >= lo_z - tol) & (z <= hi_z + tol) & ~floor
        s = np.where(floor, rho - t.r_narrow, t.floor + np.abs(z - t.z_narrow))
        share = np.clip(s / (t.floor + t.wall), 0.0, 1.0)
        pick = floor | wall
        unit = radial[pick] / np.maximum(rho[pick], 1e-300)[:, None]
        new = (t.at + t.axis * (t.z_narrow + share[pick] * (t.z_wide - t.z_narrow))[:, None]
               + unit * (t.r_narrow + share[pick] * t.floor)[:, None])
        moved = float(np.linalg.norm(new - out[pick], axis=1).max()) if pick.any() else 0.0
        out[pick] = new
        picks[k] = pick
        recs.append({"floor_nodes": int(floor.sum()), "wall_nodes": int(wall.sum()), "moved_mm": round(moved, 4)})
    if columns.any():
        stay = columns if stay is None else np.asarray(stay, bool) | columns
    if hexa is not None and follow == "smooth":
        own = np.logical_or.reduce([picks[k] for k in range(len(tapers))])
        return _smooth(start, out, own if stay is None else own | np.asarray(stay, bool), hexa,
                       penta if penta is not None else np.zeros((0, 6), int),
                       SPREAD_REACH * max(max(f.floor, f.wall) for f in tapers),
                       _mitre_lines(start, list(tapers), tol)), recs
    if hexa is not None:
        # (PLAN-hex30: a small chamfer whose nodes went along their columns takes no row with it)
        spreads = [k for k, t in enumerate(tapers) if not (axis is not None and isinstance(t, Ramp) and t.fill)]
        more = float(follow) * _spread(start, [tapers[k] for k in spreads], [picks[k] for k in spreads], tol, hexa,
                                       penta if penta is not None else np.zeros((0, 6), int))
        if stay is not None:
            more[np.asarray(stay, bool)] = 0.0
        out = out + more
    return out, recs


#: across a hexahedron from each of its faces (_HEX_FACES order): the node opposite each of its eight
_ACROSS = ((4, 5, 6, 7, 0, 1, 2, 3), (4, 5, 6, 7, 0, 1, 2, 3), (3, 2, 1, 0, 7, 6, 5, 4), (1, 0, 3, 2, 5, 4, 7, 6),
           (3, 2, 1, 0, 7, 6, 5, 4), (1, 0, 3, 2, 5, 4, 7, 6))


def crease_ends(xyz: np.ndarray, tapers: list, tol: float) -> np.ndarray:
    """Per node of the mesh of the squared body: it is on two small (filled) chamfers - a corner of the body where
    the crease between the two starts."""
    on = np.zeros(len(xyz), int)
    for r in tapers:
        if isinstance(r, Ramp) and r.fill:
            on += _move_ramp(np.asarray(xyz, float), r, tol)[0].astype(int)
    return on >= 2


def split_creased(xyz: np.ndarray, hexa, penta, gap, warp_deg: float = CREASE_WARP_DEG, ends=None) -> tuple:
    """PLAN-hex18 (a): (hexahedra, wedges, {"columns", "wedges", "left"}) with every hexahedron that has an OUTER
    face folded on a crease of the body cut on that crease into two wedges - and so each hexahedron behind it, to the
    body's far face (the cut must end on the body's surface: a column that does not is left whole, and counted).
    `gap(point)` is a point's distance to the body's surface: the crease is the diagonal whose middle lies on it.
    `ends` (per node: it is on two small chamfers, `crease_ends`): where no middle does, the diagonal from such a node.
    No node is added or moved."""
    hexa = np.asarray(hexa, int).reshape(-1, 8)
    penta = np.asarray(penta, int).reshape(-1, 6)
    owner: dict[tuple, list[tuple[int, int]]] = {}
    for h, el in enumerate(hexa):
        for f, fc in enumerate(_HEX_FACES):
            owner.setdefault(tuple(sorted(int(el[i]) for i in fc)), []).append((h, f))
    for el in penta:
        for fc in _PENTA_QUADS:
            owner.setdefault(tuple(sorted(int(el[i]) for i in fc)), []).append((-1, -1))

    def fold(q: list[int], k: int) -> float:
        a, b, c, d = (xyz[q[(k + i) % 4]] for i in range(4))
        n1, n2 = np.cross(b - a, c - a), np.cross(c - a, d - a)
        den = float(np.linalg.norm(n1) * np.linalg.norm(n2))
        return 180.0 if den < 1e-300 else math.degrees(math.acos(max(-1.0, min(1.0, float(n1 @ n2) / den))))

    cut: dict[int, tuple[list[int], list[int]]] = {}
    columns = left = 0
    for key in sorted(k for k, own in owner.items() if len(own) == 1 and own[0][0] >= 0):
        h, f = owner[key][0]
        q = [int(hexa[h][i]) for i in _HEX_FACES[f]]
        if h in cut or max(fold(q, 0), fold(q, 1)) <= warp_deg:
            continue
        g = [float(gap(0.5 * (xyz[q[k]] + xyz[q[k + 2]]))) for k in (0, 1)]
        k = 0 if g[0] <= g[1] else 1
        if g[k] > 0.5 * g[1 - k]:
            # no diagonal's middle is on the body: a twisted face, not a folded one - but for a face at a corner of
            # the body where two small chamfers meet (PLAN-hex30: its nodes are a whole element from the crease's
            # other end, so neither middle is on the body), whose crease is the diagonal from that corner
            at = [i for i in range(4) if ends is not None and ends[q[i]]]
            if len(at) != 1:
                left += 1
                continue
            k = at[0] % 2
        q = q[k:] + q[:k]
        column: list[tuple[int, list[int], list[int]]] = []
        whole = True
        while True:
            if h in cut or any(h == c[0] for c in column):
                whole = False
                break
            at = {int(n): i for i, n in enumerate(hexa[h])}
            far = [int(hexa[h][_ACROSS[f][at[n]]]) for n in q]
            column.append((h, q, far))
            beyond = [o for o in owner[tuple(sorted(far))] if o[0] != h]
            if not beyond:
                break
            if len(beyond) > 1 or beyond[0][0] < 0:
                whole = False
                break
            (h, f), q = beyond[0], far
        if not whole:
            left += 1
            continue
        columns += 1
        for h, q, far in column:
            cut[h] = (q, far)
    if not cut:
        return hexa, penta, {"columns": 0, "wedges": 0, "left": left}
    made = []
    for _h, (q, far) in sorted(cut.items()):
        (a, b, c, d), (a2, b2, c2, d2) = q, far
        for tri, top in (((a, b, c), (a2, b2, c2)), ((a, c, d), (a2, c2, d2))):
            p = xyz[list(tri)]
            if float(np.cross(p[1] - p[0], p[2] - p[0]) @ (xyz[top[0]] - p[0])) < 0.0:
                tri, top = (tri[0], tri[2], tri[1]), (top[0], top[2], top[1])
            made.append([*tri, *top])
    keep = np.ones(len(hexa), bool)
    keep[list(cut)] = False
    return hexa[keep], np.vstack([penta, np.asarray(made, int)]), {"columns": columns, "wedges": len(made), "left": left}


def _legs(r: Ramp, c: np.ndarray):
    """A chamfer seen from the face (normal c) it shares with another: (the level of its step's flat along c, its
    other face's normal, that face's position, the step's width in from it); None when c is neither of its faces.
    (Which of a chamfer's two faces is `up` is only the order they were read in.)"""
    if float(r.up @ c) > 1.0 - 1e-9:
        return r.up_lo, r.out, r.out_hi, r.floor
    if float(r.out @ c) > 1.0 - 1e-9:
        return r.out_lo, r.up, r.up_hi, r.wall
    return None


def _mitre_lines(xyz: np.ndarray, tapers: list, tol: float) -> list[tuple]:
    """Per corner where two chamfers' steps share a floor: (the nodes on the corner's diagonal under that floor, the
    diagonal's unit direction, the direction the two chamfers share). PLAN-hex20: such a node moves along its
    diagonal and up or down it only - a mitre's corners are 45 degrees, AT their limit, and stay there."""
    ramps = [r for r in tapers if isinstance(r, Ramp) and not r.arc and not r.fill]
    out: list[tuple] = []
    for i, r1 in enumerate(ramps):
        for r2, c in ((r, c) for r in ramps[i + 1:] for c in (r1.up, r1.out)):
            g1, g2 = _legs(r1, c), _legs(r2, c)
            if g1 is None or g2 is None or abs(g1[0] - g2[0]) > tol or abs(float(g1[1] @ g2[1])) > 1e-9:
                continue
            (level, d1, at1, a), (_level, d2, at2, b) = g1, g2
            t1, t2 = at1 - xyz @ d1, at2 - xyz @ d2
            on = ((xyz @ c <= level + tol) & (t1 >= -tol) & (t1 <= a + tol)
                  & (np.abs(t1 * b - t2 * a) <= tol * max(a, b)))
            line = -(d1 * a + d2 * b)
            out.append((on, line / np.linalg.norm(line), c))
    return out


def mitred(xyz: np.ndarray, hexa, penta, tapers: list, tol: float) -> tuple:
    """PLAN-hex18 (a): (nodes, hexahedra, wedges, {"corners", "left"}) of a mesh of the SQUARED body with each corner
    where two chamfers' steps share their floor mitred: the hexahedra of that corner's column (under the shared floor,
    to the body's far face) are taken out, and the two sides they leave - one under each step's inner edge - are
    joined node for node, each pair put on the corner's diagonal at its own share of the way in. Done only where the
    column is the body's own corner all the way (nothing else touches it) and the two sides pair off exactly; else
    that corner is left as it was, and counted."""
    xyz = np.array(xyz, float)
    hexa = np.asarray(hexa, int).reshape(-1, 8)
    penta = np.asarray(penta, int).reshape(-1, 6)
    ramps = [r for r in tapers if isinstance(r, Ramp) and not r.arc and not r.fill]
    corners = left = 0

    legs = _legs

    for i, r1 in enumerate(ramps):
        for r2, c in ((r, c) for r in ramps[i + 1:] for c in (r1.up, r1.out)):
            g1, g2 = legs(r1, c), legs(r2, c)
            if g1 is None or g2 is None or abs(g1[0] - g2[0]) > tol or abs(float(g1[1] @ g2[1])) > 1e-9:
                continue
            (level, d1, at1, a), (_level, d2, at2, b) = g1, g2
            up = xyz @ c
            t1, t2 = at1 - xyz @ d1, at2 - xyz @ d2                              # in from each outer face
            inb = (up <= level + tol) & (t1 >= -tol) & (t1 <= a + tol) & (t2 >= -tol) & (t2 <= b + tol)
            block = inb[hexa].all(axis=1)
            if not block.any() or not (inb & (np.abs(up - level) <= tol)).any():
                continue
            on_a, on_b = inb & (np.abs(t1 - a) <= tol), inb & (np.abs(t2 - b) <= tol)
            # the column is the body's own corner: every face of it is another of its faces, an outer face of the
            # body, or lies under one of the two inner edges
            seen: dict[tuple, int] = {}
            for el in hexa:
                for fc in _HEX_FACES:
                    key = tuple(sorted(int(el[k]) for k in fc))
                    seen[key] = seen.get(key, 0) + 1
            own: dict[tuple, int] = {}
            for el in hexa[block]:
                for fc in _HEX_FACES:
                    key = tuple(sorted(int(el[k]) for k in fc))
                    own[key] = own.get(key, 0) + 1
            alone = not (len(penta) and inb[penta].any()) and all(
                n == seen[key] or (seen[key] == 2 and (on_a[list(key)].all() or on_b[list(key)].all()))
                for key, n in own.items())
            ia, ib = np.flatnonzero(on_a), np.flatnonzero(on_b)
            pairs: list[tuple[int, int, float]] = []
            if alone and len(ia) == len(ib):
                sa, sb = t2[ia] / b, t1[ib] / a
                gap = np.abs(sa[:, None] - sb[None, :]) * max(a, b) + np.abs(up[ia][:, None] - up[ib][None, :])
                near = gap.argmin(axis=1)
                if len(set(near.tolist())) == len(ia) and float(gap[np.arange(len(ia)), near].max()) <= 10.0 * tol:
                    pairs = [(int(ia[k]), int(ib[near[k]]), float(sa[k])) for k in range(len(ia))]
            if not pairs:
                left += 1
                continue
            to = np.arange(len(xyz))
            for na, nb, share in pairs:
                xyz[na] = xyz[na] + d1 * (a - share * a)
                to[nb] = na
            hexa = to[hexa[~block]]
            penta = to[penta]
            corners += 1
    if corners:
        used = np.unique(np.concatenate([hexa.ravel(), penta.ravel()]))
        new = np.full(len(xyz), -1)
        new[used] = np.arange(len(used))
        xyz, hexa, penta = xyz[used], new[hexa], new[penta]
    return xyz, hexa, penta, {"corners": corners, "left": left}
