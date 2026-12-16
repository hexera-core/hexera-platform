# Responsibility: The hex core's honest stand-ins and facts for what it has no setting of its own for: a size formula sampled into wall bands and air boxes, quality limits set where it can and measured after the build, and the run's named walls and openings shown to the engineer.
# Boundaries: the real hex core planner on a staged synthetic wing (no meshing); a fake checkMesh result for the limits.
# Collaborates with: meshpipeline.engineer.routes.hexcore, meshpipeline.engineer.formula, meshpipeline.engineer.controls.
from __future__ import annotations

import json

import numpy as np
import pytest

from meshpipeline.engineer import controls as CTL
from meshpipeline.engineer.formula import FormulaError, evaluate
from meshpipeline.engineer.routes import hexcore as HC


def test_a_formula_reads_only_maths_of_x_y_z():
    got = evaluate("0.5 + 2.5*Fabs(y-100)/100", [[0, 0, 0], [0, 100, 0], [0, 200, 0]])
    assert np.allclose(got, [3.0, 0.5, 3.0])
    assert np.allclose(evaluate("Min(2, 0.1*Sqrt(x^2+z^2))", [[3, 0, 4]]), [0.5])
    for bad in ("__import__('os')", "x.real", "open(1)", "[1]", "(lambda: 1)()", ""):
        with pytest.raises(FormulaError):
            evaluate(bad, [[0, 0, 0]])


def test_a_formula_is_sampled_into_wall_bands_and_air_boxes_and_said_as_a_stand_in(tmp_path):
    pytest.importorskip("gmsh")
    from tests.unit.engineer.test_engineer_hexcore_external import FLOW, _plan
    plan, rows = _plan(tmp_path, [FLOW, {"id": "C1", "op": "expression_size", "expression":
                                         "0.5 + 0.05*Sqrt((x-0)^2 + (z-0)^2)", "sources": {}}])
    assert rows["C1"]["done"] and "stand-in" in rows["C1"]["note"] and "finer bands" in rows["C1"]["note"]
    bands = [m for m in plan["marks"] if m["id"] == "C1"]
    assert len(bands) >= 2 and all(m.get("line_m") for m in bands)
    sizes = sorted({m["mm"] for m in bands})
    assert all(abs(b / a - 2.0) < 1e-6 for a, b in zip(sizes, sizes[1:], strict=False))   # halvings of the wall cell
    assert plan["regions"] and all(r["id"] == "C1" for r in plan["regions"])
    bad = _plan(tmp_path, [FLOW, {"id": "C2", "op": "expression_size", "expression": "open('x')", "sources": {}}])[1]
    assert not bad["C2"]["done"] and "not used" in bad["C2"]["note"]


def test_quality_limits_set_what_the_hex_core_can_and_are_measured_after(tmp_path):
    applied: list = []
    plan = HC.plan_overrides({"wall_m": 0.006, "far_m": 0.2, "min_m": 1e-4, "growth_rate": 0.3},
                             [{"id": "C1", "op": "quality_limits", "max_non_ortho": 60, "max_skewness": 4,
                               "max_growth": 1.2, "max_aspect_ratio": 100, "sources": {}}],
                             {"parts": [], "faces": [], "edges": []}, applied)
    assert abs(plan["growth_rate"] - 0.2) < 1e-9
    note = applied[0]["note"]
    # B10 (d44fe8953): a limit under checkMesh's 70 is worked on by the band mend after the build, and what it
    # cannot square is said with the closest reached and why
    assert "band mend squares the faces past 60" in note and "the closest it reached is said with why" in note
    assert "squares faces past checkMesh's 4" in note
    (tmp_path / "log.checkMesh").write_text("    Max aspect ratio = 41.5 OK.\n")
    rows = HC._limits_built(tmp_path, plan, {"max_non_ortho": 67.1, "max_skewness": 2.5}, applied)
    assert rows["max_non_ortho"]["met"] is False and rows["max_skewness"]["met"] and rows["max_aspect_ratio"]["met"]
    assert not applied[0]["done"] and "missed: max non ortho 67.1 (limit 60)" in applied[0]["note"]
    assert CTL.QUALITY_LIMITS[0] == "max_non_ortho"


def test_the_runs_named_walls_and_openings_are_facts(tmp_path):
    route = HC.HexCore(tmp_path / "x.brep", 1.0, state={
        "flow_topology": "external", "up_axis": "+z",
        "intake_patches": [{"name": "hull", "type": "wall"}, {"name": "tunnel_in", "type": "inlet"},
                           {"name": "tunnel_out", "type": "outlet"}, {"name": "ground", "type": "wall"}]})
    named = {r["name"]: r["is"] for r in route.named()}
    assert named["hull"].startswith("the body's wall") and named["tunnel_in"].startswith("the box face the flow enters")
    assert named["ground"].startswith("the ground under the body") and "farfield" in named
    json.dumps(route.named())


def test_the_builds_downloads_are_facts(tmp_path):
    assert HC.downloads(tmp_path) == {"written_on_delivery": ["OpenFOAM case (.zip)", "Ansys Fluent mesh (.msh)",
                                                              "EnSight case (.case)"]}
    (tmp_path / "cfd_exports.json").write_text(json.dumps({
        "files": {"export_openfoam_case.zip": {"bytes": 1}, "export_fluent.zip": {"bytes": 2}},
        "left_out": {"export_ensight.zip": "foamToEnsight failed"}}))
    got = HC.downloads(tmp_path)
    assert got["written"] == ["OpenFOAM case (.zip)", "Ansys Fluent mesh (.msh)"]
    assert got["left_out"] == {"EnSight case (.case)": "foamToEnsight failed"}


def test_the_layer_group_row_says_the_taper_width_and_its_first_layer(tmp_path):
    # the integration session, 16 Dec: the stack reaches full height some way in from a bare border; the row says
    # how far and how thin the first layer is in that band
    import json
    rec = {"P": {"layer_groups": {"groups": [
        {"id": "C7", "faces": ["F1"], "count": 5, "taper_mm": 1.15, "first_min_mm": 0.015, "first_max_mm": 0.098,
         "border": [{"group": "rest", "faces": ["F4", "F2"], "count": 0}]}]}}}
    (tmp_path / "bodyfit_P.json").write_text(json.dumps(rec))
    rows = [{"group": "C7", "faces": ["F1"], "median": 5}]
    applied = [{"id": "C7", "note": "5 layers on F1", "done": True}]
    HC._taper_rows(tmp_path, {"layer_groups": [{"id": "C7", "faces": ["F1"], "first_m": 1e-4}]}, rows, applied)
    assert rows[0]["taper_mm"] == 1.15
    assert ("F1: full 0.1 mm stack from 1.15 mm in from its border with F2, F4; first layer 0.015-0.098 mm in that "
            "band") in applied[0]["note"]
    assert HC.taper_words({"faces": ["F1"], "taper_mm": 0}, 0.1) == ""
