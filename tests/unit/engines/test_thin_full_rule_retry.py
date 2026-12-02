# Responsibility: Verify CFDREQ-46: a sound mesh whose wall missed the thin parts (follows_body a concern) while their plan was held back, the full rule within one job, gets another attempt on the same engine - and that attempt plans the thin parts at their full rule; delivered with the note only when the full rule does not fit or the plan was not held; counted and said once (as the CAD-fidelity row).
# Boundaries: engines/thin_body's records on disk, resolution_policy's retry and count, snappy's render on a thin plate (no mesher runs).
from __future__ import annotations

import json

import pytest

from meshpipeline.engines import resolution_policy as RP
from meshpipeline.engines import thin_body as TB


def _attempt(root, n, *, held=True, cells=9_000, full=1_194_391, base=29_310, limit=8_000_000, verdict="concern",
             engine="cfmesh"):
    ws = root / f"attempt_{n}"
    ws.mkdir(parents=True)
    (ws / TB.FILE).write_text(json.dumps({"engine": engine, "held": held, "cells": cells, "full_cells": full,
                                          "base_cells": base, "limit": limit, "thinnest_mm": 0.86}))
    man = {"quality": {"cad_fidelity": {"verdicts": {"follows_body": verdict}}}}
    (ws / "mesh_manifest.json").write_text(json.dumps(man))
    return ws, man


def test_a_wall_that_missed_held_thin_parts_asks_for_another_attempt(tmp_path):
    ws, man = _attempt(tmp_path, 1)
    c = TB.retry_caveat(ws, man, engine="cfmesh")
    assert c is not None and c["kind"] == TB.THIN_SHORT and c["rule"] == "CFDREQ-46"
    assert c["total_cells"] == 29_310 + 1_194_391 and c["cell_limit"] == 8_000_000
    assert "full share" in c["words"] and "1.22 M cells" in c["words"]
    # the router sends it on (any attempt left), and the verdict counts the miss once: the CAD-fidelity row
    assert RP.retry_can_change([c], {}) is True
    assert RP.near_misses([c]) == 0


@pytest.mark.parametrize("change", [{"verdict": "pass"}, {"held": False, "cells": 1_194_391},
                                    {"full": 9_000_000, "cells": 4_000_000}, {"base": 7_500_000, "cells": 400_000}])
def test_no_attempt_when_it_followed_was_not_held_or_does_not_fit(tmp_path, change):
    ws, man = _attempt(tmp_path, 1, **change)
    assert TB.retry_caveat(ws, man, engine="cfmesh") is None


def test_the_next_attempt_on_the_same_engine_plans_the_full_rule(tmp_path):
    _attempt(tmp_path, 1, engine="snappy")
    nxt = tmp_path / "attempt_2"
    nxt.mkdir()
    assert TB.full_rule_asked(nxt, "snappy") is True
    assert TB.full_rule_asked(nxt, "cfmesh") is False, "another engine plans its own"
    first = tmp_path / "attempt_1"
    assert TB.full_rule_asked(first, "snappy") is False
    assert TB.full_budget(29_310, 8e6) == 8e6 - 29_310 and TB.full_budget(9e6, 8e6) == 0.0


def test_the_delivery_and_the_policy_name_the_same_kind():
    from meshpipeline.application import final_result as FR
    assert FR._THIN_SHORT == TB.THIN_SHORT


def _render(ws, box, max_cells, plan_cells=None):
    import pyvista as pv

    from meshpipeline.engines.snappy import snappy_runner as R
    (ws / "system").mkdir(parents=True)
    (ws / "constant" / "triSurface").mkdir(parents=True)
    lo, hi = box
    pv.Box(bounds=(lo[0], hi[0], lo[1], hi[1], lo[2], hi[2]), level=10).triangulate().save(
        str(ws / "constant" / "triSurface" / "body.stl"))
    ext = [h - lo_ for lo_, h in zip(lo, hi, strict=True)]
    analysis = {"bbox_min": list(lo), "bbox_max": list(hi), "L": max(ext), "extent": ext,
                "surface_area": 2.0 * (ext[0] * ext[1] + ext[1] * ext[2] + ext[0] * ext[2])}
    rec = {"base_cell": 0.02, "surface_level": [3, 3], "feature_level": 4, "afford_level": 5,
           "distance_bands": [(0.04, 3), (0.12, 2)], "resolve_feature_angle": 30.0}
    R.render_snappy_case(ws, surface_name="body", feature_file="body.eMesh", analysis=analysis, recommendation=rec,
                         domain_min=[-1.0, -2.0, -2.0], domain_max=[2.0, 2.0, 2.0],
                         strategy={"n_layers": 3, "max_cells": max_cells,
                                   **({"_plan_cells": plan_cells} if plan_cells else {})})
    return json.loads((ws / TB.FILE).read_text())


def test_snappy_gives_the_thin_parts_their_full_rule_on_the_next_attempt(tmp_path):
    # a 3 mm plate (full rule fits one job) on a pass whose own budget held its thin parts back (a coarser re-plan)
    plate = ((0.0, -0.3, 0.0), (0.1, 0.3, 0.003))
    first = _render(tmp_path / "attempt_1", plate, 400_000, plan_cells=4_000_000)
    assert first["held"] and first["engine"] == "snappy" and first["limit"] > 0 and not first["full_rule"]
    (tmp_path / "attempt_1" / "mesh_manifest.json").write_text(json.dumps(
        {"quality": {"cad_fidelity": {"verdicts": {"follows_body": "concern"}}}}))
    second = _render(tmp_path / "attempt_2", plate, 400_000)
    assert second["full_rule"] is True
    assert not second["held"] and second["cells"] == second["full_cells"] > first["cells"]


def test_the_first_plan_takes_the_full_rule_when_it_fits_the_job_limit(tmp_path):
    # RUN-18: the aircraft of 30 Nov reached its thin parts' rule only on a retry; now the first plan has all the room
    # the job limit leaves over the base, whatever the planner's own budget (400 k here), and says what it needs
    from meshpipeline.engines import cell_need as CN
    plate = ((0.0, -0.3, 0.0), (0.1, 0.3, 0.003))
    first = _render(tmp_path / "attempt_1", plate, 400_000)
    assert not first["held"] and first["cells"] == first["full_cells"] and not first["full_rule"]
    need = CN.read_need(tmp_path / "attempt_1")
    assert need["held"] is False and need["need"] >= first["full_cells"]
    assert need["words"].startswith("this part needs about")


def test_the_router_sends_the_sound_mesh_to_another_attempt_while_one_is_left(tmp_path):
    import meshpipeline.agents.builder.settings as bcfg
    from meshpipeline.pipeline.graph import route_after_executor
    ws, man = _attempt(tmp_path, 1)
    c = TB.retry_caveat(ws, man, engine="cfmesh")
    state = {"executor_success": True, "requirement_caveats": [c], "retry_count": 1, "engine": "cfmesh",
             "openfoam_workspace": str(ws)}
    assert route_after_executor(state) == "node_classifier"
    # no attempt left: the mesh goes on to review and delivery, with the CAD check's note only
    spent = {**state, "retry_count": bcfg.MAX_BUILDER_RETRIES + 1}
    assert route_after_executor(spent) != "node_classifier"


def test_a_full_rule_over_the_limit_still_gets_the_room_the_limit_leaves(tmp_path):
    # the aircraft of job b9e4082f: 1.64 M given, full rule 5.66 M on a 2.68 M plan (8.34 M > 8 M): 5.32 M are left
    ws, man = _attempt(tmp_path, 1, cells=1_640_000, full=5_660_000, base=2_680_000)
    c = TB.retry_caveat(ws, man, engine="cfmesh")
    assert c is not None and c["full_fits"] is False and c["total_cells"] == 8_000_000
    assert "all the room one job leaves them" in c["words"]
    # and the next attempt takes it: all the limit leaves over the plan without them
    assert TB.full_budget(2_680_000, 8e6) == 5_320_000
    # under twice what was given, it is the note only
    ws2, man2 = _attempt(tmp_path / "x", 1, cells=3_000_000, full=5_660_000, base=2_680_000)
    assert TB.retry_caveat(ws2, man2, engine="cfmesh") is None


def test_a_refused_but_kept_mesh_whose_thin_parts_were_held_gets_the_retry_on_its_engine(tmp_path, monkeypatch):
    # 00111789 on the lab: thin plan held (1.70 M of a 3.35 M full rule), layer_stack refused the sound mesh, and the
    # earlier sound mesh was delivered with no thin retry (LAD-cfd-8: layer_stack has no lever on cfMesh)
    import meshpipeline.agents.builder.settings as bcfg
    import meshpipeline.settings.policy as polcfg
    from meshpipeline.pipeline import engine_fallback as EF
    from meshpipeline.pipeline.graph import route_after_executor
    monkeypatch.setattr(bcfg, "MAX_BUILDER_RETRIES", 2)
    monkeypatch.setattr(polcfg, "ENGINE_FALLBACK_ENABLED", True)
    ws, man = _attempt(tmp_path, 1, cells=1_697_157, full=3_353_961, base=3_100_000)
    thin = TB.retry_caveat(ws, None, engine="cfmesh")
    assert thin is not None
    base = {"job_id": "j", "engine": "cfmesh", "purpose": "external_cfd", "input_kind": "body-surface",
            "dimensionality": "3D", "intake_patches": [{"name": "body", "type": "wall"},
                                                         {"name": "farfield", "type": "farfield"}],
            "engine_params": {}, "request_txt": "External flow.", "review_brief_txt": "", "retry_count": 1,
            "executor_success": False, "executor_failed_gate": "layer_stack",
            "executor_failure_cause": "mesh_quality", "builder_deadline_epoch": 0.0,
            "pipeline_deadline_epoch": 0.0, "engine_ladder": {}}
    without = {**base, "executor_failure_facts": {}}
    with_thin = {**base, "executor_failure_facts": {EF.THIN_RETRY_FACT: thin}}
    assert EF.refusal_without_lever(without) is True, "layer_stack has no lever on cfMesh"
    assert EF.refusal_without_lever(with_thin) is False, "the thin parts' full rule is the lever"
    assert route_after_executor(with_thin) == "node_classifier"
    # no attempt left: the run's best sound mesh, as before
    spent = {**with_thin, "retry_count": bcfg.MAX_BUILDER_RETRIES + 1}
    assert route_after_executor(spent) != "node_classifier"
    # and the next attempt on the same engine plans the full rule from this attempt's records
    nxt = tmp_path / "attempt_2"
    nxt.mkdir()
    assert TB.full_rule_asked(nxt, "cfmesh") is True


#: CFDREQ-47: the lab's cfMesh meshes - (band cells the plan priced, band cells the mesh built: cells with the bands
#: less cells without them)
CFMESH_BANDS_MEASURED = {"00054680 levels 1-4": (858_662, 4_543_066 - 3_457_413),
                         "00046824 levels 3-4": (1_241_920, 4_358_624 - 2_348_847),
                         "00046824 retry, levels 1-4": (3_686_501, 9_236_294 - 2_348_847)}


def test_cfmesh_bands_are_priced_at_what_cfmesh_builds():
    for name, (planned, built) in CFMESH_BANDS_MEASURED.items():
        assert planned * TB.CFMESH_BAND_SCALE >= built * 0.99, name
    tris = _plate_tris()
    plain = TB.plan(tris, wall_cell=0.036, budget_cells=1e12)
    cf = TB.plan(tris, wall_cell=0.036, budget_cells=1e12, cost_scale=TB.CFMESH_BAND_SCALE)
    assert cf.full_cells == pytest.approx(TB.CFMESH_BAND_SCALE * plain.full_cells)
    # held to a budget, the cfMesh plan fits it by construction, at its own price
    held = TB.plan(tris, wall_cell=0.036, budget_cells=0.5 * cf.full_cells, cost_scale=TB.CFMESH_BAND_SCALE)
    assert held.held and held.cells <= 0.5 * cf.full_cells


def _plate_tris():
    from tests.unit.engines.test_thin_body import _plate
    return _plate(0.004)
