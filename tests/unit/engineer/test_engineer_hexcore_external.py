# Responsibility: The hex core's external-flow settings the engineer can command: the far-field box (each side, in mm or body lengths, the far cells, its own inlet and outlet), the ground under the body, the y+ first layer, several refinement regions (box, sphere, cylinder) measured in the air, layer growth per face group, and the sharp-edge / thin-edge refinement switched off.
# Boundaries: the real hex core planner on a staged synthetic wing (no meshing); pure mapping and drawing elsewhere.
# Collaborates with: meshpipeline.engineer.routes.hexcore, meshpipeline.engines.bodyfit (driver, hexcore, hexcore_block, edge_sizing), meshpipeline.engineer.mesh_facts.
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("gmsh")

from tests.unit.engineer import synthetic_parts as SP  # noqa: E402
from tests.unit.engineer.test_engineer_cfd import _surface_in_metres  # noqa: E402

from meshpipeline.engineer.routes import hexcore as HC  # noqa: E402
from meshpipeline.engines.bodyfit.staging import CAD_RECORD  # noqa: E402

D = {"from": "derived", "how": "the test's own numbers"}


def _plan(tmp_path: Path, controls: list[dict], state: dict | None = None) -> tuple[dict, dict]:
    """The wing (100 mm chord along x, 200 mm span along y) planned by the hex core with these commands."""
    base = tmp_path / "base"
    if not base.exists():
        base.mkdir()
        wing = SP.wing(tmp_path, chord=100, span=200)
        (base / "bodyfit_input.brep").write_bytes(wing.read_bytes())
        (base / CAD_RECORD).write_text(json.dumps({"file": "bodyfit_input.brep", "to_metres": 0.001}))
        _surface_in_metres(wing, base / "input.stl")
        (base / "far_field_request.json").write_text("{}")
    route = HC.HexCore(base / "bodyfit_input.brep", 1.0, base=base,
                       state=state or {"flow_topology": "external", "up_axis": "+z"})
    run = tmp_path / "run"
    if not (run / "scene" / "scene.json").exists():
        route.scene(run)
    out = run / "builds" / f"b{len(list((run / 'builds').glob('b*'))) + 1 if (run / 'builds').exists() else 1}"
    HC.write_json(out / "job.json", {"cad": route.cad, "unit_to_mm": 1.0, "out": str(out), "controls": controls,
                                     "scene": str(run / "scene" / "scene.json"), "base": str(base),
                                     "state": route.state})
    assert HC.main(["hexcore", "plan", str(out / "job.json")]) == 0
    res = json.loads((out / "result.json").read_text())
    assert res["planned"], res
    return json.loads((out / "plan.json").read_text()), {r["id"]: r for r in res["applied"]}


FLOW = {"id": "C0", "op": "flow", "direction": "+x", "sources": {"direction": D}}


def test_the_far_field_box_takes_each_side_and_the_far_cells_asked(tmp_path):
    plan, rows = _plan(tmp_path, [FLOW, {"id": "C1", "op": "domain", "unit": "mm", "upstream": 300, "downstream": 1000,
                                          "sides": 250, "top": 250, "far_cell_mm": 40, "sources": {}}])
    bmin, bmax = np.array(plan["body_min"]) * 1e3, np.array(plan["body_max"]) * 1e3
    dmin, dmax = np.array(plan["domain_min"]) * 1e3, np.array(plan["domain_max"]) * 1e3
    assert abs((bmin[0] - dmin[0]) - 300) < 1 and abs((dmax[0] - bmax[0]) - 1000) < 1
    assert min(bmin[1] - dmin[1], dmax[1] - bmax[1]) >= 249 and abs((dmax[2] - bmax[2]) - 250) < 1
    assert abs(plan["far_m"] - 0.040) < 1e-9
    assert rows["C1"]["done"] and "300 mm upstream, 1000 mm downstream" in rows["C1"]["note"]


def test_a_box_in_body_lengths_is_kept_in_the_length_along_the_flow(tmp_path):
    plan, rows = _plan(tmp_path, [FLOW, {"id": "C1", "op": "domain", "unit": "lengths", "upstream": 3, "sources": {}}])
    assert abs((plan["body_min"][0] - plan["domain_min"][0]) * 1e3 - 3 * plan["ruler_m"] * 1e3) < 1


def test_a_ground_lays_the_floor_under_the_body_and_splits_the_box_when_asked(tmp_path):
    plan, rows = _plan(tmp_path, [FLOW, {"id": "C1", "op": "ground", "up": "+z", "on": True, "sources": {"up": D}},
                                  {"id": "C2", "op": "domain", "split_box": True, "sources": {}}])
    assert plan["ground"]["axis"] == 2 and plan["ground"]["side"] == "min"
    assert abs(plan["domain_min"][2] - plan["ground"]["at_m"]) < 1e-9
    assert plan.get("inlet_name") == "inlet" and plan.get("outlet_name") == "outlet" and plan.get("box_patches")
    assert rows["C1"]["done"] and "stands on the ground" in rows["C1"]["note"]


def test_a_ground_the_flow_runs_into_is_dropped_and_said_never_fatal(tmp_path):
    plan, rows = _plan(tmp_path, [{"id": "C0", "op": "flow", "direction": "+z", "sources": {"direction": D}},
                                  {"id": "C1", "op": "ground", "up": "+z", "on": True, "sources": {"up": D}}])
    assert not plan.get("ground")
    assert not rows["C1"]["done"] and "into the ground" in rows["C1"]["note"]


def test_the_y_plus_look_uses_the_platforms_flat_plate_estimate():
    from meshpipeline.engineer.session import EngineerSession
    fake = SimpleNamespace(_look_id=lambda name, a: "L9")
    got = EngineerSession._t_look_y_plus(fake, {"y_plus": 1, "speed_m_s": 30, "length_mm": 1000, "fluid": "air"},
                                         None)
    assert got["look"] == "L9" and 0.005 < got["first_layer_mm"] < 0.05 and "flat plate" in got["how"]
    pipe = EngineerSession._t_look_y_plus(fake, {"y_plus": 30, "speed_m_s": 2, "length_mm": 50, "fluid": "water",
                                                "flow": "internal"}, None)
    assert "smooth pipe" in pipe["how"]
    assert "refused" in EngineerSession._t_look_y_plus(fake, {"y_plus": 1, "length_mm": 1000}, None)
