# Responsibility: Say which hole candidates of an assembly another solid passes through - a screw, a pin, a rod, an insert - so the hole is that part's seat, not a small feature to fill.
# Boundaries: geometry only, exact and total: it samples points on each hole's own axis and asks the kernel whether another solid holds them; it decides nothing - cad/simplify/simplify.eligible keeps an occupied hole in the part.
# Collaborates with: cad/simplify/simplify.py (eligible's `occupied`), cad/simplify/verify.py (solids_of, bbox_of).
"""A HOLE ANOTHER SOLID PASSES THROUGH IS ITS SEAT.

Measured on 66 recognised candidates of 9 parts (13 Dec, docs/simplification/RECOGNISER-REVIEW.md): 16 of the 42 on
the real assemblies were holes a screw, a pin, a tie rod or a heat insert sits in - the recogniser calls them holes,
and they are, but filling one fills round the part in it (the overlap guard then puts it back, after a removal spent
on it). Whether another solid is there is not a judgement: points on the hole's axis are inside another solid or
they are not.
"""
from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

logger = logging.getLogger(__name__)

#: points sampled along each cylindrical face's axis, ends excluded
AXIS_SAMPLES = 5


def _axis_points(face) -> list[tuple[float, float, float]]:
    """Points on the axis of a cylindrical face, inside its own extent along the axis; [] for any other face."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Cylinder
    surf = BRepAdaptor_Surface(face)
    if surf.GetType() != GeomAbs_Cylinder:
        return []
    cyl = surf.Cylinder()
    axis = cyl.Axis()
    o, d = axis.Location(), axis.Direction()
    v0, v1 = surf.FirstVParameter(), surf.LastVParameter()
    out = []
    for k in range(1, AXIS_SAMPLES + 1):
        v = v0 + (v1 - v0) * k / (AXIS_SAMPLES + 1)
        out.append((o.X() + d.X() * v, o.Y() + d.Y() * v, o.Z() + d.Z() * v))
    return out


def occupied(solids: Sequence[Any], holes: Sequence[tuple[str, int, Sequence[Any]]], *,
             tol: float) -> dict[str, int]:
    """{hole id: the index of a solid other than its own that holds a point of its axis}, for (id, own solid index,
    its faces) of each hole. Total: a hole it cannot read is simply not reported occupied."""
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_IN

    from meshpipeline.cad.simplify.verify import bbox_of
    if len(solids) < 2:
        return {}
    boxes: list[tuple[float, float, float, float, float, float] | None] = []
    for s in solids:
        try:
            boxes.append(bbox_of(s))
        except Exception:  # noqa: BLE001 - a solid without a box holds nothing here
            boxes.append(None)
    out: dict[str, int] = {}
    for hid, own, faces in holes:
        try:
            pts = [p for f in faces for p in _axis_points(f)]
            for p in pts:
                for k, b in enumerate(boxes):
                    if k == own or b is None or not all(b[i] - tol <= p[i] <= b[i + 3] + tol for i in range(3)):
                        continue
                    cls = BRepClass3d_SolidClassifier(solids[k], gp_Pnt(*p), tol)
                    if cls.State() == TopAbs_IN:
                        out[hid] = k
                        break
                if hid in out:
                    break
        except Exception as exc:  # noqa: BLE001 - total: unread is not occupied
            logger.info("occupancy: hole %s not read (%s)", hid, type(exc).__name__)
    return out


def _axis(face) -> tuple | None:
    """(origin, unit direction, radius, v0, v1) of a cylindrical face; None for any other face."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Cylinder
    surf = BRepAdaptor_Surface(face)
    if surf.GetType() != GeomAbs_Cylinder:
        return None
    cyl = surf.Cylinder()
    a = cyl.Axis()
    o, d = a.Location(), a.Direction()
    return ((o.X(), o.Y(), o.Z()), (d.X(), d.Y(), d.Z()), float(cyl.Radius()),
            float(surf.FirstVParameter()), float(surf.LastVParameter()))


#: two holes are one joint's when their axes are parallel within this sine, within this share of the radius of each
#: other, their radii within this ratio, and their extents along the axis within this many radii of each other
JOINT_SINE = 0.02
JOINT_AXIS_SHARE = 0.1
JOINT_RADIUS_RATIO = 1.35
JOINT_GAP_RADII = 2.0


def joints(holes: Sequence[tuple[str, int, Sequence[Any]]]) -> dict[str, str]:
    """{hole id: the id of a hole of ANOTHER solid on its axis}: coaxial holes of about one size through two solids are
    one bolt's or pin's path through a joint, whether or not the fastener is modelled (13 Dec: the toolhead and the
    quadruped frame model none). Total."""
    import math
    axes = []
    for hid, own, faces in holes:
        try:
            ax = next((x for x in (_axis(f) for f in faces) if x is not None), None)
        except Exception:  # noqa: BLE001 - unread is not a joint
            ax = None
        if ax is not None:
            axes.append((hid, own, ax))
    out: dict[str, str] = {}
    for i, (ha, sa, (oa, da, ra, a0, a1)) in enumerate(axes):
        for hb, sb, (ob, db, rb, b0, b1) in axes[i + 1:]:
            if sa == sb or max(ra, rb) > JOINT_RADIUS_RATIO * min(ra, rb):
                continue
            cross = (da[1] * db[2] - da[2] * db[1], da[2] * db[0] - da[0] * db[2], da[0] * db[1] - da[1] * db[0])
            if math.sqrt(sum(c * c for c in cross)) > JOINT_SINE:
                continue
            w = tuple(ob[k] - oa[k] for k in range(3))
            along = sum(w[k] * da[k] for k in range(3))
            off = math.sqrt(max(sum(w[k] * w[k] for k in range(3)) - along * along, 0.0))
            if off > JOINT_AXIS_SHARE * min(ra, rb):
                continue
            # b's extent along a's axis
            sign = 1.0 if sum(da[k] * db[k] for k in range(3)) >= 0 else -1.0
            lo_b, hi_b = sorted((along + sign * b0, along + sign * b1))
            gap = max(lo_b - max(a0, a1), min(a0, a1) - hi_b, 0.0)
            if gap > JOINT_GAP_RADII * max(ra, rb):
                continue
            out.setdefault(ha, hb)
            out.setdefault(hb, ha)
    return out
