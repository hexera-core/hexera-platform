"""The facet-crossing predictors mesh as the members do: the members' thin-wall sizing (`thin_sizing`) is applied in
the predictor's gmsh session (`mesh_child.predictor_sizing`), measured on the state's BREP (`thin_sizing._read_step`
reads one) and handed to both predictor children (`thin_sizing.plan_within`). No real gmsh."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.unit.cad.repair_v4.test_thin_sizing import _FakeGmsh, _sizing

from meshpipeline.cad.repair_v4.verdict import mesh_child as MC
from meshpipeline.cad.repair_v4.verdict import thin_sizing as TS


class _Gmsh(_FakeGmsh):
    """The thin-sizing fake plus the option and box calls the predictor's session makes."""

    def __init__(self, t: float) -> None:
        super().__init__(t)
        self.options: dict[str, float] = {}
        outer = self

        class Option:
            def setNumber(self, key: str, value: float) -> None:  # noqa: N802 - gmsh's own name
                outer.options[key] = value

        boxes = {1: (0, 0, 0, 1, 1, 0), 2: (0, 0, t, 1, 1, t), 3: (0, 0, 50, 1, 1, 50)}
        self.option = Option()
        self.model.getBoundingBox = staticmethod(lambda dim, tag: boxes[tag])  # type: ignore[attr-defined]


def test_a_measured_wall_is_sized_in_the_predictor_with_the_members_floor() -> None:
    t = 0.05
    gmsh = _Gmsh(t)
    got = MC.predictor_sizing(gmsh, _sizing(t, t / 2), 1.0, {"Mesh.MeshSizeMax": 20.0}, 60.0)
    assert got is not None and got["fields"] == 1 and gmsh.fields[gmsh.background]["kind"] == "Min"
    assert gmsh.options == MC.wall_options(60.0)                          # exactly what a member adds


def test_no_plan_or_no_wall_leaves_the_predictor_unsized() -> None:
    gmsh = _Gmsh(0.05)
    assert MC.predictor_sizing(gmsh, None, 1.0, {}, 60.0) is None
    assert MC.predictor_sizing(gmsh, {"status": "measured", "walls": []}, 1.0, {}, 60.0) is None
    assert not gmsh.fields and not gmsh.options


def test_the_wall_plan_is_measured_on_the_states_brep_within_half_the_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list = []

    def plan_for(step: str, timeout_s: float) -> dict:
        asked.append((step, timeout_s))
        return _sizing(0.05, 0.025)
    monkeypatch.setattr(TS, "plan_for", plan_for)
    assert (TS.plan_within("/w/state.brep", 100.0) or {})["walls"]
    assert asked == [("/w/state.brep", 50.0)]
    assert TS.plan_within("/w/state.brep", 1000.0) is not None and asked[-1][1] == TS.MEASURE_TIMEOUT_S
    assert TS.plan_within("/w/state.brep", 1.0) is None and len(asked) == 2  # no time: unsized, nothing measured
    monkeypatch.setattr(TS, "plan_for", lambda step, timeout_s: {"status": "measured", "walls": []})
    assert TS.plan_within("/w/state.brep", 100.0) is None


def test_a_brep_state_is_read_for_the_wall_scan(tmp_path: Path) -> None:
    pytest.importorskip("OCP")
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.BRepTools import BRepTools

    path = str(tmp_path / "state.brep")
    BRepTools.Write_s(BRepPrimAPI_MakeBox(10.0, 10.0, 0.1).Shape(), path)
    assert not TS._read_step(path).IsNull()
    bad = tmp_path / "bad.brep"
    bad.write_text("not a brep")
    with pytest.raises(ValueError):
        TS._read_step(str(bad))
