# Responsibility: The audit of 16 Dec (Areen: Opus governs, nothing hard-coded): on the engineer's routes a build takes only the engineer's commands and the mesher's documented defaults, which the engineer reads before it decides; no shape pass runs unasked; the layer builder is the engineer's choice; the prompt gives guidance, not recipes.
# Boundaries: no mesher, no model - the case files, the plan mapping, the defaults and a source scan.
# Collaborates with: meshpipeline.engineer.routes.hexcore, .routes.gmsh_fea, .prompts, .tools, agents/builder/invoke.
from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from meshpipeline.engineer import prompts as PR
from meshpipeline.engineer import tools as TL
from meshpipeline.engineer.routes import gmsh_fea as GF
from meshpipeline.engineer.routes import hexcore as HC

SRC = Path(__file__).resolve().parents[3] / "src" / "meshpipeline"


def test_a_hex_core_build_case_carries_no_reading_of_the_users_words(tmp_path):
    ws = tmp_path
    (ws / "request.txt").write_text("12 layers please, 30 lengths downstream, take your time")
    (ws / "mesh_requirements.json").write_text(json.dumps({"rows": [{"id": "R1", "field": "layers:count"}]}))
    (ws / "cfd_requirements_plan.json").write_text("{}")
    (ws / "far_field_request.json").write_text(json.dumps({"requested_extents": {"downstream": 30},
                                                           "reference_length_m": 1.0}))
    (ws / "input.step").write_text("cad")
    state = {"request_txt": "12 layers", "user_notes": "slow is fine", "notes": "x",
             "effective_mesh_fidelity": "fine", "up_axis": "+z", "intake_patches": [{"id": 1}]}
    got = HC.commands_only(ws, state)
    assert got == {"up_axis": "+z", "intake_patches": [{"id": 1}]}
    assert not any((ws / f).exists() for f in HC.WORDS_FILES)
    assert json.loads((ws / "far_field_request.json").read_text()) == {"reference_length_m": 1.0}
    assert (ws / "input.step").exists()
    assert set(HC.PLAN_STATE) & set(HC.WORDS_STATE) == set()


def test_the_old_flow_notes_reader_does_not_run_under_the_engineer(monkeypatch, tmp_path):
    from meshpipeline.agents.builder import invoke as INV
    from meshpipeline.engines import cfd_engineer as CE
    from meshpipeline.engines import cfd_requirements as CR
    called = []

    async def read(*a, **k):
        called.append(k.get("engine"))
    monkeypatch.setattr(CR, "read_for_attempt", read)
    monkeypatch.setattr(CR, "flow_run", lambda ws, state: True)
    attempt = SimpleNamespace(workspace=tmp_path, engine="bodyfit")
    monkeypatch.setattr(CE, "applies", lambda state: True)
    asyncio.run(INV._read_flow_requirements(attempt, {}, job_id="j", publish=None))
    assert called == []                                   # the engineer reads the words itself
    monkeypatch.setattr(CE, "applies", lambda state: False)
    asyncio.run(INV._read_flow_requirements(attempt, {}, job_id="j", publish=None))
    assert called == ["bodyfit"]                          # the platform's own route keeps its reader


def test_the_engineer_knows_each_meshers_defaults_before_it_decides():
    d = HC.mesher_defaults([0, 0, 0, 1044, 389, 288])
    from meshpipeline.engines.bodyfit import plan as P
    assert d["curved_faces"]["points_per_circle"] == P.CURVATURE_POINTS
    assert d["layers"]["count"] == P.DEFAULT_LAYERS and abs(d["wall_cell_mm"]["value"] - 1044 / 64) < 1e-3
    assert d["layer_routes"]["order"] == list(P.ROUTE_ORDER) and "shape_mend" in d
    g = GF.GmshFea.defaults(None, None)
    assert g["element_order"]["value"] == 2 and "quadratic" in g["element_order"]["words"]
    assert g["automatic_refinement"]["points_per_circle"] == 12 and "none unless set" in g["shape_pass"]
    auto = next(t["function"] for t in TL.ALL if t["function"]["name"] == "set_automatic_refinement")
    assert "12 unless" not in auto["description"] and "defaults_when_unset" in auto["description"]


def test_no_shape_pass_runs_on_an_fea_mesh_unless_the_engineer_asks():
    tree = ast.parse((SRC / "engineer" / "routes" / "gmsh_fea.py").read_text(encoding="utf-8"))
    callers = set()
    for fn in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
        for sub in ast.walk(fn):
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and sub.func.attr == "optimize":
                callers.add(fn.name)
    assert callers <= {"_optimise", "_own_pass"}, callers
    assert not hasattr(GF, "_mend_slivers")


def test_the_engineer_chooses_the_hex_core_layer_builder():
    scene = {"parts": [{"id": "P1"}], "faces": [{"id": "F1", "parts": ["P1"]}]}
    plan = {"wall_m": 0.004, "min_m": 0.001, "far_m": 0.4, "layers": 5, "first_m": 6e-4, "layer_growth": 1.2,
            "growth_rate": 0.2, "estimated_cells": 400_000}
    applied: list = []
    got = HC.plan_overrides(dict(plan), [{"id": "C1", "op": "layers", "where": ["all"], "count": 6, "first_mm": 0.3,
                                          "growth": 1.25, "builder": "cell_by_cell"}], scene, applied)
    assert got["layer_route"] == "P" and "cell by cell first" in applied[0]["note"]
    got = HC.plan_overrides(dict(plan), [{"id": "C1", "op": "layers", "where": ["all"], "count": 6,
                                          "builder": "auto"}], scene, [])
    assert "layer_route" not in got
    runner = (SRC / "engines" / "bodyfit" / "runner.py").read_text(encoding="utf-8")
    assert 'spec.get("layer_route") == "P"' in runner


def test_the_prompt_gives_guidance_not_recipes_and_never_weighs_time_against_a_miss():
    text = PR.ENGINEER
    assert "thin walls get at least 2 elements through" not in text
    assert "about 12 elements round a full circle" not in text
    assert "how long builds take on this part" not in text
    assert "build time is never a reason to deliver a miss" in " ".join(text.split())


def test_the_codes_last_resort_report_names_each_catch_by_its_own_name():
    # lab, 16 Dec: a CFD checkMesh fault was called "Past the shape limit (scaled Jacobian 0.1)"
    from meshpipeline.engineer.session import EngineerSession
    cfd = EngineerSession._floor_line({"what": "checkMesh faults", "measured": 1, "floor": 0, "op": "=="})
    assert cfd.startswith("CheckMesh faults: measured 1") and "Jacobian" not in cfd
    fea = EngineerSession._floor_line({"what": "elements past the shape limit (scaled Jacobian 0.1)", "measured": 0.06,
                                       "under_floor": 3, "where": {"touches": ["F15"]}})
    assert fea == "Elements past the shape limit (scaled Jacobian 0.1): 3 element(s), measured 0.06 at F15."
