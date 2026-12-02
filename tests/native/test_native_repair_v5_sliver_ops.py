# Responsibility: Prove on the REAL kernel that the sliver ops (merge_sliver, collapse_edge) repair small synthetic
#                 sliver parts, and refuse an edit only for the BRepCheck faults it ADDS - a fault the part already
#                 had elsewhere no longer blocks the repair (wave snap-nrm-202611290944: 4 files declined that way).
# Boundaries: the native tier; the kernel functions are called directly (no pool, no workspace).
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("OCP.BRepAlgoAPI", reason="the CAD kernel is a native-tier dependency")

from meshpipeline.cad.repair_v4.ops import quality as Q  # noqa: E402
from meshpipeline.cad.repair_v4.ops.shells import _entities  # noqa: E402

#: the short edge / narrow side of the pentagon prism (mm)
SHORT = 0.007


def _prism(short: float = SHORT) -> Any:
    """A 100 x 50 x 30 block whose top-left corner is cut by a `short` edge: its side face there is a `short` x 30 mm
    sliver, and the top and bottom faces carry a `short` mm edge."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon
    from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
    from OCP.gp import gp_Pnt, gp_Vec

    d = short / 2 ** 0.5
    poly = BRepBuilderAPI_MakePolygon()
    for x, y in ((0, 0), (100, 0), (100, 50), (50 + d, 50), (50, 50 - d), (0, 50 - d)):
        poly.Add(gp_Pnt(x, y, 0))
    poly.Close()
    return BRepPrimAPI_MakePrism(BRepBuilderAPI_MakeFace(poly.Wire()).Face(), gp_Vec(0, 0, 30)).Shape()


def _broken_box() -> Any:
    """A separate box, BRepCheck-invalid: one edge's SameParameter flag cleared."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    from OCP.TopoDS import TopoDS

    box = BRepBuilderAPI_Copy(BRepPrimAPI_MakeBox(gp_Pnt(300, 0, 0), 10.0, 10.0, 10.0).Shape()).Shape()
    BRep_Builder().SameParameter(TopoDS.Edge_s(_entities(box, "edge")[0]), False)
    return box


def _with(shape: Any, other: Any) -> Any:
    return Q._compound([shape, other])


def _write(shape: Any, path: Path) -> str:
    from OCP.BRepTools import BRepTools

    assert BRepTools.Write_s(shape, str(path))
    return str(path)


def _index(shape: Any, kind: str, pick: Any) -> int:
    """1-based index of the first `kind` entity of `shape` that `pick` accepts."""
    return next(i for i, s in enumerate(_entities(shape, kind), start=1) if pick(s))


def _length(edge: Any) -> float:
    from meshpipeline.cad.repair_v5.quality_kernel import _length as length

    return float(length(edge))


def _area(face: Any) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props)
    return float(props.Mass())


def _call(fn: Any, shape: Any, tmp_path: Path, kind: str, index: int, params: dict) -> tuple[dict, Any]:
    payload = {"brep_path": _write(shape, tmp_path / "in.brep"), "out_path": str(tmp_path / "out.brep"),
               "quantum": 1e-6, "params": params, "part_diag_mm": 120.0,
               "targets": [{"id": f"{kind[0].upper()}{index}", "type": kind, "index": index}], "ids": {}}
    answer = fn(payload)
    if "declined" in answer:
        return answer, None
    from meshpipeline.cad.repair_v4.ws_kernel import read_brep

    return answer, read_brep(payload["out_path"])


def test_worse_counts_the_faults_an_edit_adds_not_the_ones_the_part_had() -> None:
    good, broken = _prism(), _with(_prism(), _broken_box())
    assert not Q._faults(good) and Q._faults(broken)
    assert not Q._worse(good, good)
    assert not Q._worse(broken, broken)            # the part's own fault: not added
    assert Q._worse(good, broken)                  # a valid part made invalid
    # a DIFFERENT broken box: its fault is a new sub-shape, so the old fault cannot pay for it
    assert Q._worse(broken, _with(_prism(), _broken_box()))


@pytest.mark.parametrize("already_broken", [False, True])
def test_merge_sliver_merges_a_narrow_side_face_into_its_neighbour(tmp_path: Path, already_broken: bool) -> None:
    part = _prism()
    shape = _with(part, _broken_box()) if already_broken else part
    sliver = _index(shape, "face", lambda f: 0 < _area(f) < 1.0)
    faces_before = len(_entities(shape, "face"))
    answer, out = _call(Q._merge_sliver, shape, tmp_path, "face", sliver, {"max_dev_mm": 1.0, "feature_deg": 30.0})
    assert out is not None, answer
    assert len(_entities(out, "face")) < faces_before
    assert not any(0 < _area(f) < 1.0 for f in _entities(out, "face"))
    assert len(Q._faults(out)) <= len(Q._faults(shape))     # read back from a file: no identity to match by
    assert answer["params"]["measured"]["old_to_new"] <= 1.0


@pytest.mark.parametrize("already_broken", [False, True])
@pytest.mark.parametrize("short", [SHORT, 0.5])
def test_collapse_edge_removes_a_short_edge_for_real(tmp_path: Path, already_broken: bool, short: float) -> None:
    # PR #581's probe: the old collapse (ShapeFix_Wire::FixSmall) grew the merged vertex's tolerance to about half the
    # edge in 125 of 131 applied collapses and moved nothing. A real collapse moves the neighbouring edges' ends to one
    # vertex and re-fits the faces round it: the edge is gone, the tolerances stay as they were, the part stays valid.
    part = _prism(short)
    shape = _with(part, _broken_box()) if already_broken else part
    edge = _index(shape, "edge", lambda e: abs(_length(e) - short) < 1e-6)
    edges_before = len(_entities(shape, "edge"))
    answer, out = _call(Q._collapse_edge, shape, tmp_path, "edge", edge, {"max_length_mm": 1.05 * short})
    assert out is not None, answer
    assert len(_entities(out, "edge")) == edges_before - 1
    assert sum(1 for e in _entities(out, "edge") if abs(_length(e) - short) < 1e-6) == sum(
        1 for e in _entities(shape, "edge") if abs(_length(e) - short) < 1e-6) - 1
    assert Q._max_tolerance(out) <= max(Q._max_tolerance(shape), 1e-3)     # nothing hidden in a tolerance
    assert len(Q._faults(out)) <= len(Q._faults(shape))     # read back from a file: no identity to match by
    moved = answer["params"]["measured"]
    assert 0 < moved["old_to_new"] <= 1.05 * short
    assert moved["collapsed"][0]["edges_moved"] >= 2


def test_collapse_edge_leaves_a_part_it_cannot_collapse_untouched(tmp_path: Path) -> None:
    # a cylinder's seam closes the face on itself: there is no pair of vertices to merge, so the op declines
    from OCP.BRep import BRep_Tool
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.TopoDS import TopoDS

    shape = BRepPrimAPI_MakeCylinder(5.0, 0.4).Shape()
    seam = _index(shape, "edge", lambda e: not BRep_Tool.Degenerated_s(TopoDS.Edge_s(e)) and _length(e) < 0.5)
    answer, out = _call(Q._collapse_edge, shape, tmp_path, "edge", seam, {"max_length_mm": 0.5})
    assert out is None and "seam" in answer["declined"], answer


def _with_vertex_tolerance(shape: Any, tol: float) -> Any:
    """A copy of `shape` whose first vertex carries tolerance `tol` (what FixSmall leaves when it hides an edge)."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
    from OCP.TopAbs import TopAbs_VERTEX
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    copy = BRepBuilderAPI_Copy(shape).Shape()
    BRep_Builder().UpdateVertex(TopoDS.Vertex_s(TopExp_Explorer(copy, TopAbs_VERTEX).Current()), tol)
    return copy


def test_an_edge_hidden_in_a_grown_tolerance_is_refused_and_a_small_growth_passes() -> None:
    # the low-quality agent's handover (84148b671b4f: a 0.45 mm vertex where a 0.9 mm edge was "collapsed")
    part = _prism()
    assert Q._hidden_in_tolerance(part, part, 120.0) is None
    why = Q._hidden_in_tolerance(part, _with_vertex_tolerance(part, 0.45), 120.0)   # line 0.12 mm
    assert why is not None and why.startswith("tolerance_grown")
    assert Q._hidden_in_tolerance(part, _with_vertex_tolerance(part, 0.001), 120.0) is None
    worn = _with_vertex_tolerance(part, 0.5)                                        # the input already had it
    assert Q._hidden_in_tolerance(worn, worn, 120.0) is None


def _rounded_block() -> Any:
    """A 40 x 30 x 10 block with every edge rounded (r = 1 mm): 12 cylinder rounds and 8 sphere corners, every one
    meeting its neighbours at 0 deg - one blend. A single round is a sliver at e > 1.6 mm."""
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.TopoDS import TopoDS

    box = BRepPrimAPI_MakeBox(40.0, 30.0, 10.0).Shape()
    fillet = BRepFilletAPI_MakeFillet(box)
    for edge in _entities(box, "edge"):
        fillet.Add(1.0, TopoDS.Edge_s(edge))
    return fillet.Shape()


def _is_round(face: Any) -> bool:
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane
    from OCP.TopoDS import TopoDS

    return BRepAdaptor_Surface(TopoDS.Face_s(face)).GetType() != GeomAbs_Plane


@pytest.mark.parametrize("already_broken", [False, True])
def test_merge_sliver_takes_a_blend_piece_off_with_the_rest_of_its_blend(tmp_path: Path, already_broken: bool) -> None:
    # the sliver set's probe: 70 of 154 single-face merges were handed back by defeaturing, every one a piece of a
    # tangent blend; one round cannot come off while its tangent corner pieces stay
    shape = _with(_rounded_block(), _broken_box()) if already_broken else _rounded_block()
    assert sum(1 for f in _entities(shape, "face") if _is_round(f)) == 20
    one = _index(shape, "face", _is_round)
    answer, out = _call(Q._merge_sliver, shape, tmp_path, "face", one, {"max_dev_mm": 2.0, "feature_deg": 30.0})
    assert out is not None, answer
    assert sum(1 for f in _entities(out, "face") if _is_round(f)) == 0      # the whole blend came off
    assert answer["params"]["measured"]["old_to_new"] <= 2.0
    assert len(Q._faults(out)) <= len(Q._faults(shape))


def test_a_blend_wider_than_the_bound_is_not_taken() -> None:
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedMapOfShape

    from meshpipeline.cad.repair_v5.quality_kernel import _ancestors

    shape = _rounded_block()
    fmap, emap = TopTools_IndexedMapOfShape(), TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, fmap)
    TopExp.MapShapes_s(shape, TopAbs_EDGE, emap)
    efmap = _ancestors(shape, TopAbs_EDGE, TopAbs_FACE)
    face = TopoDS.Face_s(fmap.FindKey(_index(shape, "face", _is_round)))
    assert len(Q._tangent_chain(face, fmap, emap, efmap, 2.0)) == 19       # the rest of the blend
    assert Q._tangent_chain(face, fmap, emap, efmap, 1e-3) == []


def test_a_shell_or_solid_round_a_bad_face_is_not_a_fault_of_its_own() -> None:
    # a rebuilt solid is a new TShape: counted as a fault, it made every merge on an already-invalid part "add" one
    # (dev 78cbab541afb F248/F251: no BRepCheck status added, refused invalid_result)
    from OCP.TopAbs import TopAbs_SHELL, TopAbs_SOLID

    kinds = {f.ShapeType() for f in Q._faults(_broken_box())}
    assert kinds and not kinds & {TopAbs_SHELL, TopAbs_SOLID}, kinds
