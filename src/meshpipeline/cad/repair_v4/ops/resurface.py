# Responsibility: PROTOTYPE (2026-11-30, not wired into any class menu): local re-surfacing - replace a small region of
#                 adjacent faces around a located defect by ONE new face: the region's canonical surface when it is
#                 really one plane/cylinder/cone/sphere, else a boundary-constrained fill G1 to the smooth neighbours.
# Owns: `ResurfaceRegion` (registered via `OPS`) and its kernel function `op_resurface_region`, plus the region growth
#       (`_grow_region`) and the measured tangent error at the fill's boundary (`_tangent_error_deg`).
# Boundaries: kernel side runs in a worker (OCP imported lazily); every replacement/measuring helper is faces.py's
#             (`_isolate`, `_match_pairs`, `_swap_in_shell`, `_first_valid`, `_two_way`, `_finish`), neighbour angles
#             and widths are repair_v5.quality_kernel's. Which seed faces is the caller's (the class's cause).
"""resurface_region - the "approximating patch" the v5 spec deferred (design:
docs/superpowers/specs/2026-11-30-crs-v5-local-resurfacing.md).

CONTRACT. targets = the seed faces at a located defect (1+, one shell). The kernel grows the seeds by every neighbour
that continues them smoothly (dihedral <= `grow_deg`) AND is itself narrow (inertia width <= `grow_width_mm`), so a
strip's small companions join it but the big faces it runs into stay, as boundary constraints. The region must have ONE
closed outline. It is replaced by ONE face on that outline:

  1. canonical: ShapeAnalysis_CanonicalRecognition on the region's shell at `tol_mm` (plane, cylinder, cone, sphere);
  2. fill: BRepOffsetAPI_MakeFilling on copies of the outline edges, G1 to the outside face across every outline edge
     whose original dihedral is <= `grow_deg` (a sharp edge stays C0), optionally pulled toward `interior_points` x
     `interior_points` sample points of each region face.

`surface` picks "auto" (1 then 2), "canonical" or "fill". The region is declared removed and the new face added (as
refit_cluster). NOTHING is gated on deviation (owner, 2026-11-29): the two-way deviation, area and volume change, and
the measured tangent error at every G1 edge are returned under `measured` for the verdict and the review screen.
"""

from __future__ import annotations

import math
import time
from typing import Any

from meshpipeline.cad.repair_v4.kernel_calls import register as register_kernel_fn
from meshpipeline.cad.repair_v4.limits import coincidence_tolerance
from meshpipeline.cad.repair_v4.ops.faces import (
    _CONTINUITY,
    _TOL,
    _area,
    _decline,
    _declines,
    _edges_in_order,
    _face_on_surface,
    _FaceOp,
    _faces_of,
    _find_in,
    _finish,
    _first_valid,
    _is_valid,
    _isolate,
    _match_pairs,
    _schema,
    _shell_of,
    _surface_kind,
    _swap_in_shell,
    _two_way,
)

#: the region never grows past this many faces (a runaway growth is a different repair, not a local patch)
MAX_REGION_FACES = 16
#: BRepOffsetAPI_MakeFilling(Degree, NbPtsOnCur, NbIter, Anisotropie, Tol2d, Tol3d, TolAng, TolCurv, MaxDeg, MaxSegments)
FILL_SETTINGS = (3, 15, 2, False, 1e-5, 1e-4, 1e-2, 0.1, 8, 9)  # OCCT defaults; more effort was slower AND worse here
#: points sampled along each G1 edge to measure the achieved tangent error
TANGENT_SAMPLES = 7


def _grow_region(old: Any, seeds: list[Any], grow_deg: float, grow_width_mm: float) -> tuple[list[Any], list[dict]]:
    """The seeds plus every face reachable through smooth (<= grow_deg) edges whose inertia width <= grow_width_mm."""
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    from meshpipeline.cad.repair_v5.quality_kernel import _ancestors, dihedral_deg, face_widths
    from meshpipeline.cad.repair_v5.quality_kernel import _faces_of as faces_across

    efmap = _ancestors(old, TopAbs_EDGE, TopAbs_FACE)
    region = list(seeds)
    log: list[dict] = []
    frontier = list(seeds)
    while frontier and len(region) < MAX_REGION_FACES:
        face = frontier.pop(0)
        ex = TopExp_Explorer(face, TopAbs_EDGE)
        while ex.More():
            edge = TopoDS.Edge_s(ex.Current())
            ex.Next()
            if BRep_Tool.Degenerated_s(edge):
                continue
            for other in faces_across(efmap, edge):
                if any(other.IsSame(r) for r in region):
                    continue
                angle = dihedral_deg(edge, face, other)
                width = face_widths(other)[1]
                take = angle is not None and angle <= grow_deg and width <= grow_width_mm
                log.append({"angle_deg": None if angle is None else round(angle, 3), "width_mm": round(width, 4),
                            "taken": take})
                if take and len(region) < MAX_REGION_FACES:
                    region.append(other)
                    frontier.append(other)
    return region, log


def _outline(faces: list[Any]) -> Any | None:
    """The one closed outline wire of `faces` (edges used by exactly one of them), or None."""
    from OCP.BRep import BRep_Builder
    from OCP.ShapeAnalysis import ShapeAnalysis_FreeBounds
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS, TopoDS_Compound
    from OCP.TopTools import TopTools_HSequenceOfShape, TopTools_IndexedDataMapOfShapeListOfShape

    inside = TopTools_IndexedDataMapOfShapeListOfShape()
    builder = BRep_Builder()
    cluster = TopoDS_Compound()
    builder.MakeCompound(cluster)
    for f in faces:
        builder.Add(cluster, f)
    TopExp.MapShapesAndAncestors_s(cluster, TopAbs_EDGE, TopAbs_FACE, inside)
    outline = TopTools_HSequenceOfShape()
    for i in range(1, inside.Extent() + 1):
        if inside.FindFromIndex(i).Size() == 1:
            outline.Append(inside.FindKey(i))
    wires = TopTools_HSequenceOfShape()
    ShapeAnalysis_FreeBounds.ConnectEdgesToWires_s(outline, 1e-7, True, wires)
    if wires.Length() != 1 or not wires.Value(1).Closed():
        return None
    return TopoDS.Wire_s(wires.Value(1))


def _canonical(region: list[Any], tol: float) -> tuple[Any | None, str, float]:
    """(surface, kind, gap) of the plane/cylinder/cone/sphere the region's shell lies within `tol` of, or None."""
    from OCP.BRep import BRep_Builder
    from OCP.Geom import Geom_ConicalSurface, Geom_CylindricalSurface, Geom_Plane, Geom_SphericalSurface
    from OCP.gp import gp_Cone, gp_Cylinder, gp_Pln, gp_Sphere
    from OCP.ShapeAnalysis import ShapeAnalysis_CanonicalRecognition
    from OCP.TopoDS import TopoDS_Shell

    shell = TopoDS_Shell()
    builder = BRep_Builder()
    builder.MakeShell(shell)
    for f in region:
        builder.Add(shell, f)
    recogniser = ShapeAnalysis_CanonicalRecognition(shell)
    tries = (("plane", gp_Pln(), recogniser.IsPlane, Geom_Plane),
             ("cylinder", gp_Cylinder(), recogniser.IsCylinder, Geom_CylindricalSurface),
             ("cone", gp_Cone(), recogniser.IsCone, Geom_ConicalSurface),
             ("sphere", gp_Sphere(), recogniser.IsSphere, Geom_SphericalSurface))
    for kind, primitive, test, carrier in tries:
        try:  # OCCT raises (e.g. gp_Cone construction) on a region that is far from the primitive
            if test(tol, primitive):
                return carrier(primitive), kind, float(recogniser.GetGap())
        except Exception:  # noqa: BLE001,S112 - "not this primitive"; the next one is tried
            continue
    return None, "none", math.inf


def _interior_points(region: list[Any], n: int) -> list[Any]:
    """`n` x `n` UV-grid points strictly inside each region face (edge points excluded: the boundary is constrained)."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.gp import gp_Pnt2d
    from OCP.TopAbs import TopAbs_IN

    out: list[Any] = []
    for face in region:
        s = BRepAdaptor_Surface(face, True)
        u0, u1, v0, v1 = s.FirstUParameter(), s.LastUParameter(), s.FirstVParameter(), s.LastVParameter()
        for i in range(1, n + 1):
            for j in range(1, n + 1):
                u, v = u0 + (u1 - u0) * i / (n + 1), v0 + (v1 - v0) * j / (n + 1)
                if BRepClass_FaceClassifier(face, gp_Pnt2d(u, v), 1e-7).State() == TopAbs_IN:
                    out.append(s.Value(u, v))
    return out


def _fill(old: Any, region: list[Any], outline: Any, *, continuity: str, smooth_deg: float,
          interior: list[Any]) -> tuple[Any | None, list[tuple[Any, Any]], str]:
    """(face, [(copy edge, outside face)] constrained G1, achieved) of a MakeFilling over copies of `outline`."""
    from OCP.BRepOffsetAPI import BRepOffsetAPI_MakeFilling
    from OCP.GeomAbs import GeomAbs_C0, GeomAbs_G1
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopoDS import TopoDS

    from meshpipeline.cad.repair_v5.quality_kernel import _ancestors, dihedral_deg
    from meshpipeline.cad.repair_v5.quality_kernel import _faces_of as faces_across

    efmap = _ancestors(old, TopAbs_EDGE, TopAbs_FACE)
    (copied,) = _isolate([outline], old)
    copies = [TopoDS.Edge_s(e) for e in _edges_in_order(copied)]
    originals = [TopoDS.Edge_s(e) for e in _edges_in_order(outline)]
    filler = BRepOffsetAPI_MakeFilling(*FILL_SETTINGS)
    tangent: list[tuple[Any, Any]] = []
    for copy, original in zip(copies, originals, strict=True):
        faces = faces_across(efmap, original)
        inner = next((f for f in faces if any(f.IsSame(r) for r in region)), None)
        outside = next((f for f in faces if not any(f.IsSame(r) for r in region)), None)
        angle = dihedral_deg(original, inner, outside) if inner is not None and outside is not None else None
        if continuity == "G1" and outside is not None and angle is not None and angle <= smooth_deg:
            filler.Add(copy, outside, GeomAbs_G1, True)
            tangent.append((copy, outside))
        else:
            filler.Add(copy, GeomAbs_C0, True)
    for point in interior:
        filler.Add(point)
    filler.Build()
    if not filler.IsDone():
        return None, [], "none"
    return TopoDS.Face_s(filler.Shape()), tangent, f"G1 on {len(tangent)} of {len(copies)} outline edges"


def _tangent_error_deg(new_face: Any, constrained: list[tuple[Any, Any]]) -> list[float]:
    """Largest angle (deg) between the new face's and the outside face's normal lines along the G1 edges (measured,
    so a requested G1 the filler did not deliver shows)."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve

    from meshpipeline.cad.repair_v5.quality_kernel import _normal_at

    out: list[float] = []
    for edge, outside in constrained:
        worst = 0.0
        curve = BRepAdaptor_Curve(edge)
        a, b = curve.FirstParameter(), curve.LastParameter()
        for k in range(1, TANGENT_SAMPLES + 1):
            p = curve.Value(a + (b - a) * k / (TANGENT_SAMPLES + 1))
            na, nb = _normal_at(new_face, p), _normal_at(outside, p)
            if na is None or nb is None:
                continue
            angle = math.degrees(na.Angle(nb))
            worst = max(worst, min(angle, 180.0 - angle))
        out.append(round(worst, 3))
    return out


def _volume(shape: Any) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return float(props.Mass())


@register_kernel_fn("op_resurface_region")
@_declines
def _resurface_region(payload: dict) -> dict:
    """Replace the grown region around the seed faces by one canonical or filled face (module docstring)."""
    from OCP.TopoDS import TopoDS

    from meshpipeline.cad.repair_v4 import ws_kernel

    start = time.perf_counter()
    old = ws_kernel.read_brep(payload["brep_path"])
    bound = coincidence_tolerance(ws_kernel.part_diagonal(payload, old))
    seeds = _faces_of(old, payload["faces"])
    region, growth = _grow_region(old, seeds, payload["grow_deg"], payload["grow_width_mm"])
    shell = _shell_of(old, region)
    if shell is None:
        return _decline(payload, "no_shell: the region's faces are not all in one shell")
    outline = _outline(region)
    if outline is None:
        return _decline(payload, "no_single_outline: the region must have one closed outline (no holes, no pinch)")

    candidate, how, extra = None, "", {}
    tried: list[str] = []
    if payload["surface"] in ("auto", "canonical"):
        surface, kind, gap = _canonical(region, payload["tol_mm"])
        if surface is not None and len(region) == 1 and _surface_kind(region[0]).lower() == kind:
            surface = None
            tried.append(f"canonical: already a {kind}")
        if surface is not None:
            face = _face_on_surface(_isolate([outline], old), surface)
            if _is_valid(face):
                candidate, how, extra = face, f"canonical {kind}", {"canonical": kind, "recognition_gap_mm": gap}
            else:
                tried.append(f"canonical {kind}: face not valid")
        elif not tried:
            tried.append(f"canonical: not one surface within {payload['tol_mm']:g} mm")
    constrained: list = []
    if candidate is None and payload["surface"] in ("auto", "fill"):
        interior = _interior_points(region, payload["interior_points"])
        face, constrained, achieved = _fill(old, region, outline, continuity=payload["continuity"],
                                            smooth_deg=payload["grow_deg"], interior=interior)
        if face is not None and _is_valid(face):
            candidate, how = face, "fill"
            extra = {"continuity_achieved": achieved, "interior_points": len(interior)}
        else:
            tried.append("fill: " + ("MakeFilling did not build" if face is None else "face not valid"))
    if candidate is None:
        return _decline(payload, "no_valid_surface: " + "; ".join(tried))

    pairs = _match_pairs([outline], candidate)
    chosen: dict = {}

    def build(flipped: bool) -> Any:
        face = TopoDS.Face_s(candidate.Reversed()) if flipped else candidate
        chosen["face"] = face
        return _swap_in_shell(old, shell, region, face, pairs)

    built, reason = _first_valid(old, build)
    if built is None:
        return _decline(payload, f"no_valid_replacement ({how}): {reason}")
    new, history = built
    added = chosen["face"]
    area_old, area_new = sum(_area(f) for f in region), _area(added)
    vol_old, vol_new = _volume(old), _volume(new)
    measured = {"bound_mm": bound, "how": how, "tried": tried, **extra, **_two_way(region, [added]),
                "region_faces": len(region), "region_growth": growth,
                "area_change_ratio": abs(area_new - area_old) / max(area_old, 1e-12),
                "volume_change_ratio": abs(vol_new - vol_old) / max(abs(vol_old), 1e-12),
                "fit_surface": _surface_kind(added),
                "tangent_error_deg": _tangent_error_deg(added, constrained) if constrained else None,
                "region_indices": [int(ws_kernel._maps(old)["face"].FindIndex(f)) for f in region]}
    return _finish(old, new, history, payload, op="resurface_region",
                   params={k: payload[k] for k in ("tol_mm", "continuity", "grow_deg", "grow_width_mm", "surface",
                                                   "interior_points")},
                   start=start, measured=measured, added_faces=[_find_in(new, added)])


class ResurfaceRegion(_FaceOp):
    """Declares the one face it adds and the region it removes (the grown region, which may be more than `targets`:
    `measured.region_indices` says which)."""

    name = "resurface_region"
    kernel_fn = "op_resurface_region"
    params_schema = {**_schema("face", 1, None, {
        "tol_mm": _TOL, "continuity": _CONTINUITY,
        "grow_deg": {"type": "number", "minimum": 0, "maximum": 90},
        "grow_width_mm": {"type": "number", "minimum": 0},
        "surface": {"type": "string", "enum": ["auto", "canonical", "fill"]},
        "interior_points": {"type": "integer", "minimum": 0, "maximum": 12}}),
        "description": "PROTOTYPE. Replace the seed faces and their narrow smooth companions by ONE face: the "
                       "canonical surface if the region is one, else a fill G1 to its smooth neighbours. Deviation, "
                       "area/volume change and tangent error are measured and reported, not gated."}
    site_kinds = frozenset({"sliver", "self_overlap", "intersection"})
    entity_prefix = "F"
    declares_added = True
    declares_removed = True
    #: aimed only by a v5 class menu (never offered to the v4 proposer, never swept by search_det)
    v5_class_only = True

    def apply(self, pool: Any, ws: Any, targets: list, params: dict, *, timeout_s: float) -> tuple[Any, Any]:
        new, diff = super().apply(pool, ws, targets, params, timeout_s=timeout_s)
        # the GROWN region is what was removed, not only the seeds
        face_at = {index: sid for sid, index in ws.indices.items() if sid.startswith("F")}
        region = diff.params.get("measured", {}).get("region_indices") or []
        diff.declared_removed = [face_at[i] for i in region if i in face_at] or list(targets)
        return new, diff


OPS = (ResurfaceRegion(),)
