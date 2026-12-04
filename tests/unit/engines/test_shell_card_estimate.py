# Responsibility: Pin SHSTAGE-n (card size) - the part check's "Mesh size" for a part meshed as a shell is the SHELL plan's own
# count, made by the one function the shell mesh plans with (engines/gmsh/shell_adapter._plan_sizes), with nothing
# typed and again with a size the user typed; and the card's words for it (application/shell_check). s06, 3 Dec: an
# L bracket asked as a shell read "about 132,103 elements" (the solid's), the shell plan was 2,114 and the build 2,358.
# Boundaries: a plate built with OpenCASCADE, its mid-surface extracted in-process; one small real shell mesh is made
# in this process (its planned count read where the mesh says it), nothing stored.
from __future__ import annotations

import json

import pytest

from meshpipeline.application import shell_check as SC


def _plate_step(path):
    pytest.importorskip("OCP.BRepPrimAPI")
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    from tests.cad_fixtures import _write_step

    plate = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 120.0, 80.0, 3.0).Shape()
    hole = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(60, 40, -1), gp_Dir(0, 0, 1)), 5.0, 6.0).Shape()
    return _write_step(BRepAlgoAPI_Cut(plate, hole).Shape(), path, "MM")


@pytest.fixture(scope="module")
def checked(tmp_path_factory):
    """The part check's shell child on the plate: its record, mid-surface and the plan inputs it keeps."""
    from meshpipeline.cad import shell_preview

    tmp = tmp_path_factory.mktemp("shell_card")
    out = tmp / "out"
    record = shell_preview.run(_plate_step(tmp / "plate.step"), out, mm_per_unit=1.0)
    inputs = json.loads((out / shell_preview.PLAN_FILE).read_text())
    return out, record, inputs


def test_the_check_keeps_the_shell_plans_inputs_and_counts_them(checked):
    _out, _record, inputs = checked
    from meshpipeline.engines.gmsh.shell_adapter import planned_elements

    rules = planned_elements(inputs)
    area = sum(f["area"] for f in inputs["faces"])
    assert area == pytest.approx(120 * 80 - 3.14159 * 25, rel=0.01)    # the mid-surface, mm2
    assert rules["elements"] > 0 and rules["size_mm"] is None and not rules["user_size"]
    # a size typed for the whole part: the plate's area over the size squared, as the shell plan counts it
    typed = planned_elements(inputs, requirements={"sizes": {"global_mm": 3.0}})
    assert typed["size_mm"] == 3.0 and typed["user_size"]
    # (FEAREQ-new2: the size is handed to the mesher SET_OVER_TYPED times over so it builds at 3 mm)
    from meshpipeline.engines.shell_requirements import SET_OVER_TYPED
    assert typed["elements"] == pytest.approx(area / (3.0 * SET_OVER_TYPED) ** 2, rel=0.02)
    # a count asked: the plan is aimed at it
    assert planned_elements(inputs, target={"elements": 5000, "mode": "about"})["elements"] == pytest.approx(5000, rel=0.02)
    # inputs from other code are never counted
    assert planned_elements({**inputs, "version": -1}) is None


def test_the_card_count_is_the_count_the_shell_mesh_plans(checked, monkeypatch):
    """The two can never disagree: the mesh's own "about N elements planned" is the card's number, with nothing
    typed and with a typed size."""
    out, _record, inputs = checked
    from meshpipeline.engines.gmsh import shell_adapter as sa

    monkeypatch.setattr(sa, "MESH_DEADLINE_S", 0)            # meshed in this process, so its plan can be read
    seen: list[float] = []
    real = sa._reprice
    monkeypatch.setattr(sa, "_reprice", lambda planned=None, **kw: (seen.append(planned) if planned else None,
                                                                    real(planned=planned, **kw))[1])
    for req in (None, {"sizes": {"global_mm": 3.0}}):
        seen.clear()
        sa.mesh_run(out, mm_per_unit=1.0, requirements=req)
        assert seen, "the mesh planned no count"
        assert int(round(seen[0])) == sa.planned_elements(inputs, requirements=req)["elements"]


def _view(state=SC.READY, plan=None):
    return {"mesh_as": "shell", "state": state, "said": "shell", **({"plan": plan} if plan else {})}


def test_the_cards_words_for_a_shell():
    assert SC.card_plan(_view(SC.MEASURING))["words"] == SC.COUNTING_WORDS
    assert SC.card_plan(_view())["state"] == "not_sized"
    got = SC.card_plan(_view(plan={"elements": 548, "size_mm": None}))
    assert got["words"] == "About 548 elements." and got["state"] == "sized" and not got["choice"]
    typed = SC.card_plan(_view(plan={"elements": 548}), {"elements": 2114, "size_mm": 3.0, "user_size": True})
    assert typed["words"] == "About 2,114 elements, at your 3 mm size."
    # a solid's card is not a shell's
    assert SC.card_plan({"mesh_as": "solid", "state": SC.READY}) is None


def test_the_hot_spots_line_says_what_the_shell_does():
    assert SC.refine_words(None) == "holes and bends refined"
    assert SC.refine_words({"elements": 2114, "size_mm": 3.0, "user_size": True}) == "your 3 mm size is used everywhere"
    assert SC.refine_words({"elements": 5000, "size_mm": None, "user_size": True}) == "sized to your element count"


def test_a_shells_card_replaces_the_solid_count_and_follows_a_typed_size(checked, monkeypatch):
    _out, _record, inputs = checked
    from meshpipeline.engines.gmsh.shell_adapter import planned_elements

    solid = {"plan": {"state": "sized", "words": "About 132,103 elements, up to about 2 minutes."},
             "measure": {"measured": True, "hot_spots": []}}
    view = _view(plan=planned_elements(inputs))
    monkeypatch.setattr(SC, "plan_inputs_of", lambda _sid: inputs)
    monkeypatch.setattr(SC, "typed_requirements", lambda _sid: None)
    got = SC.with_shell_card(solid, view, "s1")
    assert got["plan"]["words"] == f"About {planned_elements(inputs)['elements']:,} elements."
    assert got["measure"]["refine_words"] == "holes and bends refined"
    # the user types 3 mm: the count follows, from the same function
    monkeypatch.setattr(SC, "typed_requirements", lambda _sid: {"sizes": {"global_mm": 3.0}})
    got = SC.with_shell_card(solid, view, "s1")
    n = planned_elements(inputs, requirements={"sizes": {"global_mm": 3.0}})["elements"]
    assert got["plan"]["words"] == f"About {n:,} elements, at your 3 mm size."
    assert got["measure"]["refine_words"] == "your 3 mm size is used everywhere"
    # a solid's view is left as it is
    assert SC.with_shell_card(solid, {"mesh_as": "solid"}, "s1") is solid


def test_the_typed_requirements_are_the_kept_readings(monkeypatch):
    from meshpipeline.application import part_matches as PMX
    from meshpipeline.engines import mesh_requirements as MR

    asked = MR.section("used", requirements={**MR.empty(), "sizes": {**MR.empty()["sizes"], "global_mm": 3.0}})
    kept = {"status": "done", "fea_inputs": {"asked": asked}}
    monkeypatch.setattr(PMX, "_read", lambda sid, name: kept)
    assert SC.typed_requirements("s1")["sizes"]["global_mm"] == 3.0
    # a reading still running: the last one kept stands
    monkeypatch.setattr(PMX, "_read", lambda sid, name: {"status": "reading", "previous": kept})
    assert SC.typed_requirements("s1")["sizes"]["global_mm"] == 3.0
    monkeypatch.setattr(PMX, "_read", lambda sid, name: None)
    assert SC.typed_requirements("s1") is None
