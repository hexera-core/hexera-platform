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
from dataclasses import dataclass

import numpy as np

from meshpipeline.engines import plate_prism as pp

_log = logging.getLogger(__name__)

#: PLAN-hex14 (Areen, 12 Dec, "yes, start" on real-style parts): A COUNTERSUNK HOLE IS BRICKS. See the module's text.
RULE_TAPER = "PLAN-hex14"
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


def squared(solid) -> tuple[object, list[Taper]] | None:
    """(the solid with every tapered hole squared into a step, the tapers); None when it has none or the cut does not
    leave one solid. Never raises."""
    try:
        tapers = tapers_of(solid)
        if not tapers:
            return None
        from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
        from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
        from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
        from OCP.TopTools import TopTools_ListOfShape

        lo, hi = pp.bbox(solid)
        tol = 1e-6 * float(np.linalg.norm(hi - lo)) + 1e-7
        args, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
        args.Append(solid)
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
        if len(got) != 1 or tapers_of(got[0]):
            return None
        return got[0], tapers
    except Exception as exc:  # noqa: BLE001 - no squared solid: the body is meshed as it is
        _log.info("tapered holes not squared (%s: %s)", type(exc).__name__, exc)
        return None


def move_onto(xyz: np.ndarray, tapers: list[Taper], tol: float) -> tuple[np.ndarray, list[dict]]:
    """The nodes of a mesh of the squared solid with each step's floor and wall nodes moved onto its cone: a node s
    along floor-then-wall (of length floor + wall) goes to the same share of the way along the cone's line, at its
    own angle round the axis. Returns (the moved nodes, one record per taper: {"floor_nodes", "wall_nodes",
    "moved_mm" (the furthest)})."""
    out = np.array(xyz, float)
    recs: list[dict] = []
    for t in tapers:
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
        recs.append({"floor_nodes": int(floor.sum()), "wall_nodes": int(wall.sum()), "moved_mm": round(moved, 4)})
    return out, recs
