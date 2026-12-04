# Responsibility: the kernel half of v5's MIRROR-PAIR detector: find, in the solids a low_quality defect sits in, the
#                 pairs of faces that are mirror images of each other across a thin stretch of the same solid's material.
#                 Never decides; `mirror.py` does.
# Owns: `v5_mirror_pairs` (registered kernel fn) and the per-face measurements it is built from (`face_facts`,
#       `mirror_of`).
# Boundaries: runs inside a kernel worker only; OCP is imported inside functions. Indices are the BREP's own TopExp
#             map indices (`ws_kernel._maps`), i.e. what `ws.indices` holds.
"""Mirror pairs: two faces of ONE solid that are each other's reflection across the plane half-way between them, with
that solid's material between them (a tooth's two flanks, a web's two sides, a rim's two fillets).

WHY (measured, the shaft-in-bore part e63710eae340 and its six ABC copies, gmsh_alt = MeshAdapt 2D + Frontal 3D): a
mesher meshes two mirror-image faces into mirror-image surface meshes, and ANY two mirrored node pairs are coplanar
(both chords are normal to the mirror plane). Where the material between the faces is thinner than about one element,
the Frontal fill closes across it with such a quad and makes a FLAT tet: the worst elements of every copy were four
exactly coplanar nodes, two on each face of a mirror pair (SICN 1.8e-6 - 9.8e-6, against the 0.01 floor).

A face is a candidate when its partner has the same surface type and the same area (within `AREA_REL`); the pair is
kept when the reflection of `SAMPLES` points inside the first face (and its vertices) lands on the second within
`tol_mm`, the faces are at most `max_gap_mm` apart (centroid to centroid), and a midpoint between a sample and its
reflection is inside the solid. Each face is in at most one pair (nearest first). Bounded by `CALL_BUDGET_S` and
`max_pairs` (`truncated` says so).
"""

from __future__ import annotations

import math
import time
from typing import Any

from meshpipeline.cad.repair_v4.kernel_calls import register

CALL_BUDGET_S = 60.0
#: two faces' areas agree within this share to be a candidate pair
AREA_REL = 1e-4
#: sample points per face side (GRID x GRID in the face's parameter box, those inside the face)
GRID = 4


def face_facts(face: Any) -> dict:
    """Surface type, area, centroid and a few points ON the face (inside it, then its vertices)."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.BRepGProp import BRepGProp
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Pnt2d
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_IN, TopAbs_VERTEX
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props)
    c = props.CentreOfMass()
    surf = BRepAdaptor_Surface(face)
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    inside = []
    for i in range(GRID):
        for j in range(GRID):
            u = u0 + (u1 - u0) * (i + 0.5) / GRID
            v = v0 + (v1 - v0) * (j + 0.5) / GRID
            if BRepClass_FaceClassifier(face, gp_Pnt2d(u, v), 1e-7).State() == TopAbs_IN:
                p = surf.Value(u, v)
                inside.append((p.X(), p.Y(), p.Z()))
    corners = []
    exp = TopExp_Explorer(face, TopAbs_VERTEX)
    while exp.More():
        p = BRep_Tool.Pnt_s(TopoDS.Vertex_s(exp.Current()))
        corners.append((p.X(), p.Y(), p.Z()))
        exp.Next()
    return {"type": int(surf.GetType()), "area": float(props.Mass()), "centroid": (c.X(), c.Y(), c.Z()),
            "inside": inside, "corners": list(dict.fromkeys(corners))}


def reflect(p: tuple, origin: tuple, normal: tuple) -> tuple:
    """`p` reflected across the plane through `origin` with unit `normal`. Pure."""
    d = sum((p[k] - origin[k]) * normal[k] for k in range(3))
    return tuple(p[k] - 2.0 * d * normal[k] for k in range(3))


def mirror_plane(a: dict, b: dict) -> tuple[tuple, tuple, float] | None:
    """(origin, unit normal, distance) of the plane half-way between two faces' centroids, or None when they
    coincide. Pure."""
    ca, cb = a["centroid"], b["centroid"]
    d = math.dist(ca, cb)
    if d <= 0.0:
        return None
    return (tuple(0.5 * (ca[k] + cb[k]) for k in range(3)), tuple((cb[k] - ca[k]) / d for k in range(3)), d)


def _on_face(face: Any, p: tuple) -> float:
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.gp import gp_Pnt

    dist = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*p)).Vertex(), face)
    return float(dist.Value()) if dist.IsDone() else math.inf


def mirror_of(fa: Any, fb: Any, a: dict, b: dict, solid: Any, tol: float) -> float | None:
    """The distance between the two faces' centroids when `fb` is `fa`'s mirror image with the solid's material
    between them, else None."""
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_IN

    plane = mirror_plane(a, b)
    if plane is None or not a["inside"]:
        return None
    origin, normal, d = plane
    for p in [*a["inside"], *a["corners"]]:
        if _on_face(fb, reflect(p, origin, normal)) > tol:
            return None
    for p in a["inside"]:
        q = reflect(p, origin, normal)
        mid = gp_Pnt(*(0.5 * (p[k] + q[k]) for k in range(3)))
        if BRepClass3d_SolidClassifier(solid, mid, 1e-7).State() == TopAbs_IN:
            return d
    return None


@register("v5_mirror_pairs")
def v5_mirror_pairs(payload: dict) -> dict:
    """{"pairs": [[a, b, gap_mm], ...] nearest first, "truncated": bool} for the solids holding `faces` and the
    `solids` given (every solid when both are empty), pairs at most `max_gap_mm` apart, at most `max_pairs`."""
    from OCP.TopoDS import TopoDS

    from meshpipeline.cad.repair_v4 import ws_kernel
    from meshpipeline.cad.repair_v5.diagnose_kernel import _solid_of

    start = time.monotonic()
    shape = ws_kernel.read_brep(payload["brep_path"])
    maps = ws_kernel._maps(shape)
    faces, solids = maps["face"], maps["solid"]
    solid_of = _solid_of(maps)
    seeds = [int(f) for f in payload.get("faces") or []]
    # scope "part": every solid (the mirror break is whole-part: a body left mirrored still folds); else the solids
    # holding `faces` and the `solids` given, every solid when both are empty
    wanted = (set(range(1, solids.Extent() + 1)) if payload.get("scope") == "part" else
              {solid_of[f] for f in seeds if f in solid_of} | {int(b) for b in payload.get("solids") or []}
              or set(range(1, solids.Extent() + 1)))
    max_gap, tol = float(payload["max_gap_mm"]), float(payload["tol_mm"])
    max_pairs = int(payload.get("max_pairs") or 64)
    found: list[tuple[float, int, int]] = []
    truncated = False
    for s in sorted(wanted):
        mine = sorted(f for f, owner in solid_of.items() if owner == s)
        facts = {f: face_facts(TopoDS.Face_s(faces.FindKey(f))) for f in mine}
        by_kind: dict[int, list[int]] = {}
        for f in mine:
            by_kind.setdefault(facts[f]["type"], []).append(f)
        solid = solids.FindKey(s)
        for group in by_kind.values():
            group.sort(key=lambda f: facts[f]["area"])
            for i, a in enumerate(group):
                for b in group[i + 1:]:
                    if facts[b]["area"] - facts[a]["area"] > AREA_REL * max(facts[a]["area"], 1e-12):
                        break
                    gap = math.dist(facts[a]["centroid"], facts[b]["centroid"])
                    if not 0.0 < gap <= max_gap:
                        continue
                    if time.monotonic() - start > CALL_BUDGET_S:
                        truncated = True
                        break
                    got = mirror_of(TopoDS.Face_s(faces.FindKey(a)), TopoDS.Face_s(faces.FindKey(b)), facts[a],
                                    facts[b], solid, tol)
                    if got is not None:
                        found.append((got, a, b))
    taken: set[int] = set()
    pairs = []
    # seeds' pairs first (the located failure's own), then nearest first; each face in one pair
    seed_set = set(seeds)
    for gap, a, b in sorted(found, key=lambda t: (not ({t[1], t[2]} & seed_set), t[0], t[1], t[2])):
        if a in taken or b in taken:
            continue
        taken.update((a, b))
        pairs.append([a, b, round(gap, 9)])
        if len(pairs) >= max_pairs:
            truncated = truncated or len(found) > len(pairs)
            break
    return {"pairs": pairs, "truncated": truncated, "solids": sorted(wanted)}
