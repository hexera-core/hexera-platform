# Responsibility: Prove on the REAL kernel CRS v5 fix #2's op guard (`shells.introduced_fault`): an edit that hides
#                 an entity inside a grown tolerance, or makes a valid part invalid, is refused; one that does not, passes.
# Boundaries: the native tier. The tournament/converge rules are unit-tested on fakes
#             (tests/unit/cad/repair_v5/test_low_quality_converge.py).
from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("OCP.BRepPrimAPI", reason="the CAD kernel is a native-tier dependency")

from meshpipeline.cad.repair_v4.ops.shells import _max_tolerance, introduced_fault  # noqa: E402


def _box() -> Any:
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox

    return BRepPrimAPI_MakeBox(100.0, 50.0, 20.0).Shape()


def _with_vertex_tolerance(shape: Any, tol: float) -> Any:
    """A copy of `shape` whose first vertex carries tolerance `tol` (what ShapeFix_Wire::FixSmall leaves when it merges
    the two ends of a 0.9 mm edge: a 0.45 mm vertex, measured on 84148b671b4f)."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
    from OCP.TopAbs import TopAbs_VERTEX
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    copy = BRepBuilderAPI_Copy(shape).Shape()
    vertex = TopoDS.Vertex_s(TopExp_Explorer(copy, TopAbs_VERTEX).Current())
    BRep_Builder().UpdateVertex(vertex, tol)
    return copy


def test_an_unchanged_part_passes() -> None:
    box = _box()
    assert introduced_fault(box, box, 111.0) is None


def test_a_tolerance_grown_past_layer_ones_line_is_refused() -> None:
    box = _box()
    hidden = _with_vertex_tolerance(box, 0.45)
    assert _max_tolerance(hidden) == pytest.approx(0.45)
    why = introduced_fault(box, hidden, 111.0)          # line = 1e-3 x 111 mm = 0.111 mm
    assert why is not None and why.startswith("tolerance_grown")


def test_a_small_growth_under_the_line_passes() -> None:
    box = _box()
    # a 0.002 mm edge collapsed on a large part (7e626274654e kept such collapses): under 1e-3 x diagonal
    assert introduced_fault(box, _with_vertex_tolerance(box, 0.001), 111.0) is None


def test_a_tolerance_the_input_already_had_passes() -> None:
    worn = _with_vertex_tolerance(_box(), 0.5)
    assert introduced_fault(worn, worn, 111.0) is None
