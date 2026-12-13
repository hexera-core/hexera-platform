# Responsibility: Say which candidates are a fastener's seat - a counterbored or countersunk hole, a hole that is one bolt's path through two solids, and the round at such a hole's mouth - so they are kept (owner, 13 Dec: fastener holes are never removed).
# Boundaries: geometry only, exact and total: it reads the candidates' own faces and axes, decides nothing (cad/simplify/simplify.eligible keeps them), and reports nothing for a face it cannot read.
# Collaborates with: cad/simplify/occupancy.py (a hole a modelled fastener passes through, and coaxial holes through two solids), cad/simplify/recognise.py (a hole's faces already hold its coaxial counterbore or countersink), cad/simplify/simplify.py (eligible's `seats`).
"""A FASTENER'S SEAT IS KEPT.

The owner's decision (13 Dec): fastener holes are never removed, even when the stiffness check would pass - a bolt hole
is where a real analysis puts its supports and loads, and the standard test load's 0.1% says nothing about those. The
vision reviewer keeps them when it runs (`fastener_seat`); this keeps the ones geometry can name, when it does not:

- a STEPPED hole: a hole with a coaxial countersink (a cone opening wider than the bore - not the drill point at a
  blind hole's bottom, which narrows) or counterbore (a larger cylinder) at its mouth - the
  recogniser groups a countersink with its hole but reads a counterbore as a second hole, so two coaxial holes that
  touch with radii a step apart are both the seat;
- a BOLT PATH: a hole on one axis with a hole of another solid (occupancy.joints) - a joint, modelled bolt or not;
- a MOUTH ROUND: a round coaxial with such a hole and touching it - part of the seat (the hinge's, 13 Dec).

A plain hole is none of these by its geometry alone: it stays a candidate, the check decides, and the reviewer and the
customer's marks may still keep it.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

#: two radii of a hole's cylinders are one step apart when they differ by more than this share of the smaller
STEP_SHARE = 0.1
#: a round is at a hole's mouth when its ring's radius is within this share of the hole's radius of it - a round on a
#: collar's rim round a bored shaft shares the bore's axis but not its radius (the hub, 18 against 5)
MOUTH_RADIUS_SHARE = 0.6


def _axis_of(face) -> tuple[np.ndarray, np.ndarray, float, str] | None:
    """(origin, unit direction, radius, kind) of a cylindrical, conical or toroidal face; None for any other. A cone's
    radius is its widest, over the face: a countersink opens wider than its bore, a drill point never does."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Torus
    s = BRepAdaptor_Surface(face)
    t = s.GetType()
    if t == GeomAbs_Cylinder:
        g, kind, r = s.Cylinder(), "cyl", s.Cylinder().Radius()
    elif t == GeomAbs_Cone:
        g, kind = s.Cone(), "cone"
        sin = np.sin(g.SemiAngle())
        r = max(abs(g.RefRadius() + v * sin) for v in (s.FirstVParameter(), s.LastVParameter()))
    elif t == GeomAbs_Torus:
        g, kind, r = s.Torus(), "torus", s.Torus().MajorRadius()
    else:
        return None
    a = g.Axis()
    o, d = a.Location(), a.Direction()
    return np.array([o.X(), o.Y(), o.Z()]), np.array([d.X(), d.Y(), d.Z()]), float(r), kind


def _coaxial(a: tuple, b: tuple, tol: float) -> bool:
    (oa, da), (ob, db) = a[:2], b[:2]
    if abs(abs(float(da @ db)) - 1.0) > 1e-6:
        return False
    w = ob - oa
    return float(np.linalg.norm(w - (w @ da) * da)) < tol


def _boxes_touch(a: Sequence[float], b: Sequence[float], pad: float) -> bool:
    return all(a[i] - pad <= b[i + 3] and b[i] - pad <= a[i + 3] for i in range(3))


def seats(candidates: Sequence[Any], faces: Sequence[Any], *, joints: Mapping[str, str] | None = None,
          occupied: Mapping[str, int] | None = None, tol: float) -> dict[str, str]:
    """{candidate id: why it is a fastener's seat} for `candidates` (recognise's, `faces` its face list: a candidate's
    faces are 1-based into it). `joints` and `occupied` are occupancy's. Total: a candidate it cannot read is not one."""
    out: dict[str, str] = {}
    hole_axes: list[tuple[str, tuple, Sequence[float]]] = []
    holes: list[tuple[Any, list[tuple], tuple]] = []      # (candidate, its axes, its bore: the narrowest cylinder)
    for c in candidates:
        if c.kind.value != "hole":
            continue
        try:
            axes = [a for a in (_axis_of(faces[i - 1]) for i in c.faces if 1 <= i <= len(faces)) if a is not None]
        except Exception:  # noqa: BLE001, S112 - total: an unread hole is not a seat
            continue
        if axes:
            holes.append((c, axes, min((a for a in axes if a[3] == "cyl"), key=lambda a: a[2], default=axes[0])))
    # A COUNTERBORE IS A SECOND HOLE: coaxial with the bore, touching it, a step wider
    counterbored = {c.id for c, _, bore in holes for d, _, other in holes
                    if d is not c and _coaxial(bore, other, tol) and _boxes_touch(c.bbox, d.bbox, tol)
                    and max(bore[2], other[2]) > (1.0 + STEP_SHARE) * min(bore[2], other[2])}
    for c, axes, bore in holes:
        radii = sorted(a[2] for a in axes if a[3] == "cyl")
        countersunk = any(a[3] == "cone" and a[2] > (1.0 + STEP_SHARE) * bore[2] for a in axes)
        stepped = c.id in counterbored or countersunk or (
            len(radii) >= 2 and radii[-1] > (1.0 + STEP_SHARE) * radii[0])
        if stepped:
            out[c.id] = "a counterbored or countersunk hole: a screw head's seat"
        elif joints and c.id in joints:
            out[c.id] = "a bolt's path through two solids"
        if c.id in out or (occupied and c.id in occupied):
            hole_axes.append((c.id, bore, c.bbox))
    # THE ROUND AT A SEAT'S MOUTH: coaxial with it and touching it
    for c in candidates:
        if c.kind.value not in ("blend", "chamfer") or c.id in out:
            continue
        try:
            axes = [a for a in (_axis_of(faces[i - 1]) for i in c.faces if 1 <= i <= len(faces)) if a is not None]
        except Exception:  # noqa: BLE001, S112 - total: an unread round is not a seat
            continue
        for hid, hax, hbox in hole_axes:
            at_mouth = [a for a in axes if _coaxial(a, hax, tol)
                        and abs(a[2] - hax[2]) <= MOUTH_RADIUS_SHARE * hax[2] + tol]
            if at_mouth and _boxes_touch(c.bbox, hbox, tol):
                out[c.id] = f"the round or chamfer at the mouth of {hid}, a fastener's seat"
                break
    return out
