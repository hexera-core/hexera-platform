# Responsibility: the low_quality class's dedicated topology edits (CRS v5 step 10): merge a sliver face into its
#                 neighbour, collapse a short edge into one vertex, drop a small solid - each a parent-side `Op` plus
#                 its kernel function.
# Owns: `MergeSliver`, `CollapseEdge`, `DropSolid` (`OPS`) and `op_merge_sliver` / `op_collapse_edge` /
#       `op_drop_solid`.
# Boundaries: the parent half never loads OCCT. Thresholds (what is a sliver, what deviation is allowed, which
#             edges are features) come in as parameters from `repair_v5.quality`; the kernel only measures and
#             refuses what breaks them. The shell ops' `_run`/`_record`/history helpers are reused, not copied.
"""Real topology edits for slivers, short edges and small solids, with the deviation MEASURED.

- `merge_sliver`: the face is removed and its neighbours are extended/trimmed to close over it
  (`BRepAlgoAPI_Defeaturing`). A face is a FEATURE and is protected when every neighbour it could merge into meets it
  at more than `feature_deg` (a chamfer, a step): then the op declines. The deviation (`measured.old_to_new`: the
  farthest sample of the removed face from the result) is measured and the op declines over `max_dev_mm`.
- `collapse_edge`: a short edge is REMOVED: its two vertices become one new vertex, the edges that met it are bent to
  end there and the faces round it keep or re-fit their surface (`edge_collapse`). The farthest shift of a moved
  vertex, edge or face is `measured.old_to_new`; nothing is hidden inside a grown tolerance.
- `drop_solid`: a solid under `max_volume_fraction` of the part is removed from the compound. The loss guard judges
  it like any other edit (it counts a lost body), so this op is only ever kept where that rule allows it.
"""

from __future__ import annotations

import collections
import time
from typing import Any

from meshpipeline.cad.repair_v4.kernel_calls import register as register_kernel_fn
from meshpipeline.cad.repair_v4.ops.shells import _entities, _history_from_lookup, _record, _run
from meshpipeline.cad.repair_v4.types import Site, StableId
from meshpipeline.cad.repair_v4.worker_pool import WorkerPool
from meshpipeline.cad.repair_v4.workspace import Diff, Workspace

#: samples per direction on a removed face (UV grid, inside points only) for the deviation
DEVIATION_GRID = 5


class _QualityOp:
    name = ""
    kernel_fn = ""
    params_schema: dict = {}
    #: aimed only by v5's low_quality class menu (parameters from a measured cause): never offered to v4's
    #: proposer (`proposer.offered_ops`) nor swept by its det generator
    v5_class_only = True

    def applies_to(self, site: Site) -> bool:
        return False

    def apply(self, pool: WorkerPool, ws: Workspace, targets: list[StableId], params: dict, *,
              timeout_s: float) -> tuple[Workspace, Diff]:
        return _run(pool, ws, self.name, self.kernel_fn, targets, params, timeout_s)


class MergeSliver(_QualityOp):
    name = "merge_sliver"
    kernel_fn = "op_merge_sliver"
    params_schema = {
        "type": "object",
        "x-targets": {"kind": "face", "min": 1, "max": None},
        "properties": {
            "max_dev_mm": {"type": "number", "minimum": 0},
            # 180 = no edge is protected (a tiny face is small both ways: removing it moves less than its size)
            "feature_deg": {"type": "number", "minimum": 0, "maximum": 180},
        },
        "required": ["max_dev_mm", "feature_deg"],
        "additionalProperties": False,
    }


class CollapseEdge(_QualityOp):
    name = "collapse_edge"
    kernel_fn = "op_collapse_edge"
    params_schema = {
        "type": "object",
        "x-targets": {"kind": "edge", "min": 1, "max": None},
        "properties": {"max_length_mm": {"type": "number", "minimum": 1e-9}},
        "required": ["max_length_mm"],
        "additionalProperties": False,
    }


class DropSolid(_QualityOp):
    name = "drop_solid"
    kernel_fn = "op_drop_solid"
    params_schema = {
        "type": "object",
        "x-targets": {"kind": "solid", "min": 1, "max": None},
        "properties": {"max_volume_fraction": {"type": "number", "minimum": 0, "maximum": 0.1}},
        "required": ["max_volume_fraction"],
        "additionalProperties": False,
    }


OPS: tuple[Any, ...] = (MergeSliver(), CollapseEdge(), DropSolid())


# --- kernel side ---------------------------------------------------------------------------------


def _face_samples(face: Any) -> list[Any]:
    """Points ON `face`: its vertices and the inside points of a UV grid."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Pnt2d
    from OCP.TopAbs import TopAbs_IN, TopAbs_ON, TopAbs_VERTEX
    from OCP.TopoDS import TopoDS

    pts = [BRep_Tool.Pnt_s(TopoDS.Vertex_s(v)) for v in _sub(face, TopAbs_VERTEX)]
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    surface = BRep_Tool.Surface_s(face)
    for a in range(DEVIATION_GRID):
        for b in range(DEVIATION_GRID):
            u = u0 + (u1 - u0) * (a + 0.5) / DEVIATION_GRID
            v = v0 + (v1 - v0) * (b + 0.5) / DEVIATION_GRID
            if BRepClass_FaceClassifier(face, gp_Pnt2d(u, v), 1e-9).State() in (TopAbs_IN, TopAbs_ON):
                pts.append(surface.Value(u, v))
    return pts


def _edge_samples(edge: Any) -> list[Any]:
    from OCP.BRepAdaptor import BRepAdaptor_Curve

    curve = BRepAdaptor_Curve(edge)
    t0, t1 = curve.FirstParameter(), curve.LastParameter()
    return [curve.Value(t0 + (t1 - t0) * k / 4) for k in range(5)]


def _sub(shape: Any, kind: Any) -> list[Any]:
    from OCP.TopExp import TopExp_Explorer

    out = []
    ex = TopExp_Explorer(shape, kind)
    while ex.More():
        out.append(ex.Current())
        ex.Next()
    return out


def _deviation(points: list[Any], onto: Any) -> float | None:
    """The farthest of `points` from the shape `onto` (mm); None when nothing could be measured."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape

    worst = None
    for p in points:
        dist = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(p).Vertex(), onto)
        if dist.IsDone():
            worst = dist.Value() if worst is None else max(worst, dist.Value())
    return None if worst is None else float(worst)


def _compound(shapes: list[Any]) -> Any:
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    out, builder = TopoDS_Compound(), BRep_Builder()
    builder.MakeCompound(out)
    for s in shapes:
        builder.Add(out, s)
    return out


def _valid(shape: Any) -> bool:
    from OCP.BRepCheck import BRepCheck_Analyzer

    return bool(BRepCheck_Analyzer(shape).IsValid())


def _own_fault(result: Any) -> bool:
    """Does one BRepCheck result carry a status of its OWN - on the sub-shape itself, or on it within one of the shapes
    it lies in (an edge's curve on one face, a wire's closure in one face)?"""
    from OCP.BRepCheck import BRepCheck_NoError

    if any(status != BRepCheck_NoError for status in result.Status()):
        return True
    result.InitContextIterator()
    while result.MoreShapeInContext():
        if any(status != BRepCheck_NoError for status in result.StatusOnShape()):
            return True
        result.NextShapeInContext()
    return False


def _faults(shape: Any) -> list[Any]:
    """The vertices, edges, faces, shells and solids of `shape` that carry a BRepCheck status of their OWN ([] when it
    is valid; the shape itself when BRepCheck names no sub-shape). A wire's fault is its face's.

    `BRepCheck_Analyzer.IsValid(sub)` is False for every shell and solid that merely CONTAINS a bad face, and
    defeaturing rebuilds those (new TShapes its history does not map). Counted that way, a part with one invalid face
    of its own "gained" a fault on every merge: measured on the sliver set's inputs (dev 78cbab541afb F248/F251), the
    merge added no BRepCheck status at all and was refused `invalid_result`. Own statuses only, so the identity test in
    `_worse` sees exactly the faults that exist."""
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SHELL, TopAbs_SOLID, TopAbs_VERTEX, TopAbs_WIRE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape

    check = BRepCheck_Analyzer(shape)
    if check.IsValid():
        return []
    bad = []
    for kind in (TopAbs_VERTEX, TopAbs_EDGE, TopAbs_FACE, TopAbs_SHELL, TopAbs_SOLID):
        subs = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(shape, kind, subs)
        for i in range(1, subs.Extent() + 1):
            result = check.Result(subs.FindKey(i))
            if result is not None and _own_fault(result):
                bad.append(subs.FindKey(i))
    wire_faces = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_WIRE, TopAbs_FACE, wire_faces)
    for i in range(1, wire_faces.Extent() + 1):
        result = check.Result(wire_faces.FindKey(i))
        if result is not None and _own_fault(result):
            bad.extend(wire_faces.FindFromIndex(i))
    return bad or [shape]


#: layer 1's large-tolerance line as a share of the part's diagonal (`brep_faults.LARGE_TOLERANCE_FRACTION`)
LARGE_TOLERANCE_FRACTION = 1e-3


def _max_tolerance(shape: Any) -> float:
    """The largest vertex or edge tolerance of `shape` (mm)."""
    from OCP.ShapeAnalysis import ShapeAnalysis_ShapeTolerance
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_VERTEX

    measure = ShapeAnalysis_ShapeTolerance()
    return max(float(measure.Tolerance(shape, 1, TopAbs_VERTEX)), float(measure.Tolerance(shape, 1, TopAbs_EDGE)))


def _hidden_in_tolerance(old: Any, new: Any, diag_mm: float) -> str | None:
    """Why `new` only HID an entity inside a grown tolerance, or None. The low-quality agent's measurement (handed
    over, snap-nrm wave 84148b671b4f: a 0.905 mm edge on a 99.5 mm part): ShapeFix_Wire::FixSmall "collapsed" it by
    growing the merged vertex's tolerance to 0.45 mm (the input's largest 0.0005 mm); nothing moved, and the local
    check read self_intersection where that sphere met the next face. Refused when a tolerance grows past layer 1's
    large-tolerance line AND past the input's own largest; a growth under the line (a 0.002 mm edge on a large part)
    passes."""
    before, after = _max_tolerance(old), _max_tolerance(new)
    line = LARGE_TOLERANCE_FRACTION * diag_mm if diag_mm and diag_mm > 0 else 0.0
    if after > max(before, line):
        return (f"tolerance_grown: a tolerance of {after:.4g} mm (the input's largest {before:.4g} mm, layer 1's line "
                f"{line:.4g} mm): the edge was hidden inside a tolerance, not collapsed")
    return None


def _history_image(history: Any) -> Any:
    """old sub-shape -> what `history` made of it (a BRepTools_History)."""
    return lambda sub: list(history.Modified(sub))


def _worse(old: Any, new: Any, image: Any = None) -> bool:
    """Does `new` carry a BRepCheck fault that is not one `old` already had - the same sub-shape, or what the edit made
    of it (`image`: old sub-shape -> its replacements)? An edit is refused for the faults it ADDS, never for the ones
    the part already had: on the snap-nrm wave (202611290944) merge_sliver / collapse_edge declined "invalid_result"
    on bcf201b55323, 78cbab541afb, e8ed99fcd877 and 782680a42964 with exactly the input's own invalid faces left
    (2, 2, 1, 1) - measured on the VM: the merge and the collapse themselves added none. Faults are matched by
    identity through the edit, so an old fault repaired cannot pay for a new one."""
    from OCP.TopTools import TopTools_IndexedMapOfShape

    added = _faults(new)
    if not added:
        return False
    carried = TopTools_IndexedMapOfShape()
    for sub in _faults(old):
        carried.Add(sub)
        for piece in (image(sub) if image is not None else ()):
            carried.Add(piece)
    return any(not carried.Contains(sub) for sub in added)


def _settled(old: Any, new: Any, history: Any) -> tuple[Any, Any] | None:
    """(`new`, `history`) when it adds no fault to `old`; else the same after `ShapeFix_Shape` (pcurve ends and
    tolerances round a merge re-settled, as collapse_edge does), its replacements merged into `history`; None when
    that does not help either."""
    from OCP.ShapeFix import ShapeFix_Shape

    if not _worse(old, new, _history_image(history)):
        return new, history
    settle = ShapeFix_Shape(new)
    settle.Perform()
    fixed = settle.Shape()
    history.Merge(_history_from_lookup(new, settle.Context().Apply))
    return None if _worse(old, fixed, _history_image(history)) else (fixed, history)


def _decline(why: str) -> dict:
    return {"declined": why}


#: two faces whose outward normals at the sliver are within this (deg) are parallel (a step's top and floor)
STEP_PARALLEL_DEG = 1.0
#: a step's wall meets both sides at more than this (deg) - also when the caller set no feature protection
FEATURE_WALL_DEG = 30.0


def _step_floor(sliver: Any, near: list[dict], fmap: Any, feature_deg: float) -> tuple[int, Any] | None:
    """(index, face) of the SMALLER of the two faces along the sliver's long sides when the sliver meets both
    above the feature angle (a wall, not an in-plane strip) and those two are parallel and face the same way (a
    step: top and floor), else None."""
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.TopoDS import TopoDS

    from meshpipeline.cad.repair_v5.quality_kernel import _normal_at

    sides = sorted(near, key=lambda n: -n["shared_mm"])[:2]
    if len(sides) < 2 or any(n["dihedral_deg"] is None or n["dihedral_deg"] <= min(feature_deg, FEATURE_WALL_DEG)
                             for n in sides):
        return None
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(sliver, props)
    mid = props.CentreOfMass()
    faces = [TopoDS.Face_s(fmap.FindKey(n["face"])) for n in sides]
    normals = [_normal_at(f, mid) for f in faces]
    if any(n is None for n in normals) or normals[0].Angle(normals[1]) * 57.29577951308232 > STEP_PARALLEL_DEG:  # type: ignore[union-attr]
        return None

    def area(f: Any) -> float:
        p = GProp_GProps()
        BRepGProp.SurfaceProperties_s(f, p)
        return float(p.Mass())

    i = min(range(2), key=lambda j: area(faces[j]))
    return sides[i]["face"], faces[i]


def _defeatured(shape: Any, faces: list[Any]) -> tuple[Any, Any] | None:
    """BRepAlgoAPI_Defeaturing of `faces` from `shape`, per solid where it can be (`defeature.defeaturing`: 0.94 s
    against 85-175 s on f9501251fb30's 7-solid part): (result, history), or None when OCCT could not."""
    from meshpipeline.cad.repair_v4.ops.defeature import defeaturing

    new, history, _why = defeaturing(shape, faces)
    return None if new is None else (new, history)


def _now(history: Any, face: Any) -> Any | None:
    """What `face` became under `history`: itself, its one same-kind replacement, or None (removed or split)."""
    if history is None:
        return face
    if history.IsRemoved(face):
        return None
    pieces = [g for g in history.Modified(face) if g.ShapeType() == face.ShapeType()]
    return face if not pieces else pieces[0] if len(pieces) == 1 else None


def _left(shape: Any, faces: list[Any]) -> bool:
    """Is any of `faces` still a face of `shape` (OCCT handed it back instead of merging it)? Defeaturing's history
    names a merged sliver MODIFIED into the neighbour that grew over it, not removed, so presence is the test."""
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape

    present = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, present)
    return any(present.Contains(f) for f in faces)


#: a sliver's tangent chain: neighbours met at or under this dihedral (deg) continue it smoothly (a blend's flats,
#: rounds and corner pieces meet at 0)
CHAIN_TANGENT_DEG = 1.0
#: at most this many faces in one sliver's chain (the sliver included). 16 cut the blend short on dev a0bc55165678
#: (F62: 16 reached, the round handed back); a block rounded all round is 20
CHAIN_MAX_FACES = 32


def _tangent_chain(face: Any, fmap: Any, emap: Any, efmap: Any, width_mm: float) -> list[int]:
    """The 1-based indices of the faces `face` continues tangentially that are no wider than `width_mm` (by the same
    inertia width the detector flags a sliver with), and theirs, transitively, up to `CHAIN_MAX_FACES`; `face` itself
    is not listed.

    The probe on the sliver set's inputs (49 files, every sliver, small face and small edge on its own, 2026-11-30):
    70 of 154 single-face merges were refused because `BRepAlgoAPI_Defeaturing` handed the face back unchanged - no
    BRepCheck status, no layer-1 code, the face simply still there (the op called it `invalid_result`). Every one of
    them meets its neighbours at 0 deg: a narrow flat between two rounds, a round between two planes ending in sphere
    or torus corners, a torus band. Such a face is one piece of a BLEND, and a blend comes off whole or not at all:
    the neighbours cannot be extended over one piece while the tangent pieces beside it stay."""
    from OCP.TopoDS import TopoDS

    from meshpipeline.cad.repair_v5.quality_kernel import face_widths, neighbours

    start = fmap.FindIndex(face)
    chain, todo = [start], [start]
    while todo and len(chain) < CHAIN_MAX_FACES:
        here = TopoDS.Face_s(fmap.FindKey(todo.pop()))
        for n in neighbours(here, fmap, emap, efmap):
            j = n["face"]
            if j in chain or n["dihedral_deg"] is None or n["dihedral_deg"] > CHAIN_TANGENT_DEG:
                continue
            if face_widths(TopoDS.Face_s(fmap.FindKey(j)))[1] <= width_mm:
                chain.append(j)
                todo.append(j)
                if len(chain) >= CHAIN_MAX_FACES:
                    break
    return chain[1:]


#: up to this many units are first removed in ONE defeaturing call. More go one at a time: on dev 7f07861fcd0f's
#: ring of six 0.27 mm chamfer strips each one merged alone in 2-5 s, while one call with all six never returned
#: (killed at 100 s; in the eval merge_sliver, remove_small and defeature all hit the 300 s op limit on the site's
#: three). A single unit is still one call, as before.
BATCH_MAX_UNITS = 1


def _merge_units(old: Any, units: list[list[Any]], chains: list[list[Any]] | None = None
                 ) -> tuple[Any, Any, list[int]] | str:
    """Remove every unit (a sliver, or a step's wall and floor) from `old` at once; when that adds a BRepCheck fault
    even after a settle (`_settled`), ONE UNIT AT A TIME, keeping each removal only while it adds none - one sliver
    that cannot be merged no longer spoils the rest. OCCT may report success and leave a face in place (`defeature`
    says so): a unit whose faces the history does not remove is retried on its own, then together with its tangent
    chain (`chains[i]`, `_tangent_chain`: the rest of the blend it is a piece of), and reported when it stays. A unit
    removed with its chain has the chain's faces APPENDED to it in `units`, so the caller measures them too.
    (result, history, the units left) or why nothing could be."""
    chains = chains or [[] for _ in units]
    current, history = old, None
    if len(units) <= BATCH_MAX_UNITS:
        whole = _defeatured(old, [f for unit in units for f in unit])
        kept = _settled(old, *whole) if whole is not None else None
        current, history = (kept[0], kept[1]) if kept is not None else (old, None)
    todo = [i for i, unit in enumerate(units) if history is None or _left(current, unit)]
    if len(todo) == len(units):
        current, history = old, None          # the batch removed nothing: one unit at a time from the part
    left: list[int] = []
    why: collections.Counter[str] = collections.Counter()
    for i in todo:
        now = [_now(history, f) for f in units[i]]
        if any(f is None for f in now):
            left.append(i)
            why["replaced"] += 1
            continue
        step = _defeatured(current, now)
        got = _settled(current, *step) if step is not None else None
        if got is None or _left(got[0], now):
            more = [_now(history, f) for f in chains[i]]
            more = [f for f in more if f is not None and not any(f.IsSame(g) for g in now)]
            if more:
                step = _defeatured(current, [*now, *more])
                grown = _settled(current, *step) if step is not None else None
                if grown is not None and not _left(grown[0], [*now, *more]):
                    got = grown
                    units[i] = [*units[i], *(f for f in chains[i] if any(f.IsSame(g) for g in more))]
        if got is None or _left(got[0], now):
            left.append(i)
            why["no_extension" if step is None else "left_in_place" if got is not None else "invalid"] += 1
            continue
        current = got[0]
        if history is None:
            history = got[1]
        else:
            history.Merge(got[1])
    if history is None:
        if why["no_extension"] == len(units):
            return "defeaturing_failed: the neighbours could not be extended over the sliver"
        if why["invalid"]:
            return ("invalid_result: the merged shape fails BRepCheck where the part did not "
                    f"({why['invalid']} of {len(units)} sliver(s); the others: {dict(why)})")
        return ("left_in_place: defeaturing handed the sliver back, on its own and with its tangent chain "
                f"({dict(why)})")
    return current, history, left


@register_kernel_fn("op_merge_sliver")
def _merge_sliver(payload: dict) -> dict:
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedMapOfShape

    from meshpipeline.cad.repair_v4 import ws_kernel
    from meshpipeline.cad.repair_v5.quality_kernel import _ancestors, neighbours

    start = time.perf_counter()
    old = ws_kernel.read_brep(payload["brep_path"])
    params = dict(payload["params"])
    max_dev, feature = float(params["max_dev_mm"]), float(params["feature_deg"])
    fmap, emap = TopTools_IndexedMapOfShape(), TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(old, TopAbs_FACE, fmap)
    TopExp.MapShapes_s(old, TopAbs_EDGE, emap)
    efmap = _ancestors(old, TopAbs_EDGE, TopAbs_FACE)
    units, ids, into, partners, protected, chains = [], [], {}, [], [], []  # type: ignore[var-annotated]
    for target in payload["targets"]:
        if target["type"] != "face":
            raise ValueError(f"{target['id']}: merge_sliver takes faces, not {target['type']}s")
        face = TopoDS.Face_s(fmap.FindKey(target["index"]))
        near = neighbours(face, fmap, emap, efmap)
        # merge INTO the neighbour it continues most smoothly into, along the longest shared boundary
        ok = [n for n in near if n["dihedral_deg"] is not None and n["dihedral_deg"] <= feature]
        # a WALL between two parallel faces is a step whatever the angles: removing the wall alone leaves two
        # parallel faces that can never be extended to meet (VM, injected step: merged "alone", mesh still failed)
        floor = _step_floor(face, near, fmap, feature)
        if floor is not None or not ok:
            if floor is None:
                angles = [n["dihedral_deg"] for n in near]
                protected.append(f"{target['id']} meets every neighbour above the {feature:g} deg feature angle "
                                 f"({angles}) and is no step between parallel faces")
                continue
            # A STEP lower than e between two parallel faces (the sliver is its wall): a narrow region, not a feature
            # at this mesh size. The wall and the smaller side go; the other side is extended over them, so the
            # part moves by the step's height - measured below and bounded by max_dev_mm like any merge.
            k, floor_face = floor
            into[target["id"]] = "step:" + payload["ids"].get(f"face:{k}", f"face:{k}")
            units.append([face, floor_face])
            chains.append([])
            ids.append(target["id"])
            partners.extend(fmap.FindKey(n["face"]) for n in near)
            continue
        pick = max(ok, key=lambda n: n["shared_mm"])
        into[target["id"]] = payload["ids"].get(f"face:{pick['face']}", f"face:{pick['face']}")
        units.append([face])
        # the rest of the blend this face is a piece of, no wider than the merge may move the part
        chain = _tangent_chain(face, fmap, emap, efmap, max_dev)
        chains.append([TopoDS.Face_s(fmap.FindKey(j)) for j in chain])
        ids.append(target["id"])
        partners.extend(fmap.FindKey(n["face"]) for n in near)
        for j in chain:
            partners.extend(fmap.FindKey(n["face"]) for n in neighbours(TopoDS.Face_s(fmap.FindKey(j)), fmap, emap,
                                                                        efmap))
    if not units:
        return _decline("protected: " + "; ".join(protected) + " - a feature, not a sliver")
    params["protected"] = protected
    merged = _merge_units(old, units, chains)
    if isinstance(merged, str):
        return _decline(merged)
    new, history, left = merged
    if left:
        params["left_unmerged"] = [ids[i] for i in left]
    faces = [f for i, unit in enumerate(units) if i not in left for f in unit]
    grown = [g for p in partners for g in [*history.Modified(p)] if g.ShapeType() == p.ShapeType()]
    grown += [p for p in partners if not history.IsRemoved(p) and not history.Modified(p).Size()]
    dev = _deviation([q for f in faces for q in _face_samples(f)], _compound(grown) if grown else new)
    if dev is None:
        return _decline("unmeasured: the deviation of the merged faces could not be measured")
    if dev > max_dev:
        return _decline(f"deviation {dev:.4g} mm over the {max_dev:.4g} mm limit")
    params.update(into=into, measured={"old_to_new": dev})
    return _record(old, new, history, payload, "merge_sliver", params, start, declare_removed=True)


@register_kernel_fn("op_collapse_edge")
def _collapse_edge(payload: dict) -> dict:
    """Each target edge REMOVED for real (`edge_collapse.collapse_one`): the edges that met it are bent to one new
    vertex and the faces round it keep or re-fit their surface. Edges one at a time on the running shape; one that
    cannot be collapsed is left and named (`left_uncollapsed`), the rest still go. The movement is measured and bounded
    by `max_length_mm`."""
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopoDS import TopoDS

    from meshpipeline.cad.repair_v4 import ws_kernel
    from meshpipeline.cad.repair_v4.ops.edge_collapse import collapse_one
    from meshpipeline.cad.repair_v5.quality_kernel import _length

    start = time.perf_counter()
    old = ws_kernel.read_brep(payload["brep_path"])
    params = dict(payload["params"])
    limit = float(params["max_length_mm"])
    edges = _entities(old, "edge")
    targets = []
    for target in payload["targets"]:
        if target["type"] != "edge":
            raise ValueError(f"{target['id']}: collapse_edge takes edges, not {target['type']}s")
        edge = TopoDS.Edge_s(edges[target["index"] - 1])
        length = _length(edge)
        if length > limit:
            raise ValueError(f"{target['id']} is {length:.6g} mm long, over max_length_mm {limit}; "
                             "refusing to collapse an edge that is not short")
        targets.append((target["id"], edge))
    current, steps, left, why, moved = old, [], [], {}, []  # type: ignore[var-annotated]

    def lookup(sub: Any) -> Any:
        for step in steps:
            sub = step(sub)
            if sub.IsNull():
                return sub
        return sub

    for sid, edge in targets:
        now = lookup(edge)
        if now.IsNull() or now.ShapeType() != TopAbs_EDGE:
            left.append(sid)
            why[sid] = "gone: an earlier collapse removed or split it"
            continue
        got = collapse_one(current, TopoDS.Edge_s(now), limit)
        if isinstance(got, str):
            left.append(sid)
            why[sid] = got
            continue
        new, step, measured = got
        if _worse(current, new, lambda sub, step=step: [] if step(sub).IsNull() else [step(sub)]):
            left.append(sid)
            why[sid] = "invalid_result: the collapsed shape fails BRepCheck where the part did not"
            continue
        current = new
        steps.append(step)
        moved.append({"edge": sid, **measured})
    if not steps:
        return _decline("not_collapsed: " + "; ".join(f"{k}: {v}" for k, v in why.items()))
    hidden = _hidden_in_tolerance(old, current, ws_kernel.part_diagonal(payload, old))
    if hidden is not None:
        return _decline(hidden)
    history = _history_from_lookup(old, lookup)
    params["measured"] = {"old_to_new": max(m["old_to_new"] for m in moved), "collapsed": moved}
    if left:
        params["left_uncollapsed"] = left
        params["why_left"] = why
    return _record(old, current, history, payload, "collapse_edge", params, start, declare_removed=True)


@register_kernel_fn("op_drop_solid")
def _drop_solid(payload: dict) -> dict:
    from OCP.BRepGProp import BRepGProp
    from OCP.BRepTools import BRepTools_History
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape

    from meshpipeline.cad.repair_v4 import ws_kernel

    start = time.perf_counter()
    old = ws_kernel.read_brep(payload["brep_path"])
    params = dict(payload["params"])
    solids = _entities(old, "solid")

    def volume(s: Any) -> float:
        props = GProp_GProps()
        BRepGProp.VolumeProperties_s(s, props)
        return abs(float(props.Mass()))

    total = sum(volume(s) for s in solids)
    drop = []
    for target in payload["targets"]:
        if target["type"] != "solid":
            raise ValueError(f"{target['id']}: drop_solid takes solids, not {target['type']}s")
        s = solids[target["index"] - 1]
        share = volume(s) / total if total > 0 else 1.0
        if share > float(params["max_volume_fraction"]):
            raise ValueError(f"{target['id']} is {share:.3g} of the part, over max_volume_fraction "
                             f"{params['max_volume_fraction']}; refusing to drop a solid that is not small")
        drop.append(s)
    if len(drop) >= len(solids):
        return _decline("would_empty: dropping these would leave no solid")
    keep = [s for s in solids if not any(s.IsSame(d) for d in drop)]
    new = _compound(keep) if len(keep) > 1 else keep[0]
    kept = TopTools_IndexedMapOfShape()
    for kind in (TopAbs_FACE, TopAbs_EDGE):
        TopExp.MapShapes_s(new, kind, kept)
    history = BRepTools_History()
    for d in drop:
        history.Remove(d)
        for sub in [*_sub(d, TopAbs_FACE), *_sub(d, TopAbs_EDGE)]:
            if not kept.Contains(sub):          # a face or edge the dropped solid shared with a kept one stays
                history.Remove(sub)
    params["dropped_share"] = round(sum(volume(d) for d in drop) / total, 9) if total > 0 else None
    return _record(old, new, history, payload, "drop_solid", params, start, declare_removed=True)
