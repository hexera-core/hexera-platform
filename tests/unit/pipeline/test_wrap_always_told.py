"""WRAP-told: a CFD mesh built on a WRAPPED surface is never delivered silently - one note, on every path.

The paths by which a delivered CFD mesh can be a wrapped one:
  1. the ladder's last rung (pipeline/cfd_wrap, LAD-cfd-5): snappyHexMesh / cfMesh on the wrapped body;
  2. the hex core's own wrapped wall (engines/bodyfit/wrapped_run, WRAP-6) - a file whose surface stage refused it;
  3. the hex core's direct re-mesh of a triangle file that fell back to the wrap (LAD-cfd-tmp15);
  4. the inside wrap's fluid wall for flow through a part (cad/alpha_wrap/inside_stage, WRAP-8), any engine.
Each test fails if the delivery's note (application/final_result.wrapped_surface_caveat) is missing.
Paths 2-4 used to be said only inside the size line, so the delivery read as a clean pass with no note
(clean bench abc_00000121_000: delivered wrapped by the hex core, wrap_told false)."""
from __future__ import annotations

import json

from meshpipeline.application import final_result as FR
from meshpipeline.engines.bodyfit import wrapped_run as WRP
from meshpipeline.pipeline import cfd_wrap as cw


def _hexcore_record(**wrap) -> dict:
    return {"wrap": {"reason": "not_closed", "alpha_mm": 1.3, "sealed_gap_mm": 2.6, "wall_triangles": 146080,
                     "bare_spots": 9, "bare_area_share": 0.00016, "rounds": [{}, {}], "chosen_round": 1,
                     "distances": {"wall_to_file_p95_mm": 0.0634, "wall_to_file_max_mm": 0.493,
                                   "file_to_wall_p95_mm": 0.0626, "file_to_wall_max_mm": 3.99,
                                   "sharp_edges_p95_mm": 0.8, "sharp_edges_max_mm": 3.1}, **wrap}}


def _message(outcome: FR.RunOutcome, caveat: dict | None, workspace) -> str:
    fr = FR.build_final_result(job_id="j", owner_id="o", status=FR.TerminalStatus.succeeded, engine="bodyfit",
                               purpose="external_cfd", dimensionality="3d", approved_snapshot_id="s",
                               executor_success=True, reviewer_verdict="", failed_gate="", api_failure="",
                               attempts=0, attempts_max=3, required_ready=True, delivered_types=[],
                               optional_warnings=[], requirement_caveats=[caveat] if caveat else [])
    fr = FR.with_mesh_size(fr, FR.mesh_size_record(outcome, str(workspace)))
    return FR.render_message(fr)


def _assert_told(text: str) -> None:
    assert "Delivered on a wrapped surface:" in text
    assert "built on a wrapped surface laid over your CAD" in text


# ---------------------------------------------------------------------------------------------- path 1 ----

def test_path1_the_rung_wrap_is_told(tmp_path):
    from meshpipeline.cad.surface_wrap import WRAP_REPORT_FILE, summary_words
    rep = {"distance_m": 0.0002, "cube_m": 8e-5, "max_m": 0.0011, "p95_m": 0.0001, "max_on_cad_m": 0.0004,
           "bridged_spots": 1, "spots": [{"centre_m": [0.1, 0.2, 0.3], "patch": "body", "max_m": 0.0011}]}
    rep["words"] = summary_words(rep)
    (tmp_path / WRAP_REPORT_FILE).write_text(json.dumps(rep))
    st = {"cfd_wrap": {"tried": True, "engine": "snappy", "after": ["cfmesh"]},
          "openfoam_workspace": str(tmp_path), "executor_success": True}
    c = FR.wrapped_surface_caveat(FR.RunOutcome.from_graph_state(st))
    assert c and c["kind"] == FR.WRAPPED_SURFACE
    text = "\n".join(cw.caveat_lines(c))
    assert "wrap" in text.lower() and "(100, 200, 300) mm on body" in text


# ---------------------------------------------------------------------------------------------- path 2 ----

def test_path2_the_hex_core_wrapped_wall_is_told_once(tmp_path):
    q = {"cells": 1_106_300, "wrap": WRP.delivered(_hexcore_record())}
    outcome = FR.RunOutcome(executor_success=True, quality=q, engine="bodyfit")
    c = FR.wrapped_surface_caveat(outcome)
    assert c is not None, "a hex core mesh on a wrapped wall must carry the wrapped-surface note"
    assert c["kind"] == FR.WRAPPED_SURFACE and c["source"] == "mesh"
    text = _message(outcome, c, tmp_path)
    _assert_told(text)
    # what changed, with numbers, in plain words
    assert "narrower than about 2.6 mm were sealed over" in text and "3.1 mm at the most" in text
    # the engine's own sentence is said once (in the note, no longer also in the size line)
    words = q["wrap"]["words"]
    assert text.count(words[:60]) == 1
    # no internal names
    for internal in ("bodyfit", "alpha", "LAD-", "WRAP-"):
        assert internal not in "\n".join(cw.caveat_lines(c)), internal


def test_path2_told_even_when_the_cells_were_not_counted(tmp_path):
    # the size line (where the wrap used to be said) is not written without a cell count - the note still is
    outcome = FR.RunOutcome(executor_success=True, quality={"wrap": WRP.delivered(_hexcore_record())})
    assert FR.mesh_size_record(outcome, str(tmp_path)) == {}
    assert FR.wrapped_surface_caveat(outcome) is not None


def test_path2_with_no_sentence_from_the_engine_the_note_says_what_changed_from_its_numbers():
    w = {k: v for k, v in WRP.delivered(_hexcore_record()).items() if k != "words"}
    c = FR.wrapped_surface_caveat(FR.RunOutcome(executor_success=True, quality={"cells": 9, "wrap": w}))
    text = "\n".join(cw.caveat_lines(c))
    assert "built on a wrapped surface laid over your CAD" in text
    assert "gaps narrower than about 2.6 mm were closed" in text and "rounded by up to 3.1 mm" in text


# ---------------------------------------------------------------------------------------------- path 3 ----

def test_path3_a_direct_remesh_that_fell_back_to_the_wrap_is_told_and_a_clean_one_is_not():
    fell = WRP.delivered(_hexcore_record(direct={"fell_back": True, "words": "Your triangles could not be re-meshed."}))
    assert fell["wrapped"]
    assert FR.wrapped_surface_caveat(FR.RunOutcome(executor_success=True, quality={"cells": 9, "wrap": fell}))
    clean = WRP.delivered(_hexcore_record(direct={"used": True}))
    assert not clean["wrapped"] and clean["direct"]
    # re-meshed from its own clean triangles: no wrap, so no wrap note
    assert FR.wrapped_surface_caveat(FR.RunOutcome(executor_success=True, quality={"cells": 9, "wrap": clean})) is None


# ---------------------------------------------------------------------------------------------- path 4 ----

def test_path4_the_inside_wrap_fluid_wall_is_told(tmp_path):
    from meshpipeline.cad.alpha_wrap.inside_stage import REPORT_FILE, delivered_quality
    (tmp_path / REPORT_FILE).write_text(json.dumps({
        "built": True, "why": "the openings were measured elsewhere", "alpha_mm": 0.8, "sealed_gap_mm": 1.6,
        "distances": {"wall_to_file_max_mm": 0.4, "sharp_edges_max_mm": 0.9},
        "words": "The flow space was built on a wrapped wall near the outlet."}))
    q = {"cells": 400_000, **delivered_quality(tmp_path)}
    outcome = FR.RunOutcome(executor_success=True, quality=q, engine="snappy", flow_topology="internal")
    c = FR.wrapped_surface_caveat(outcome)
    assert c is not None, "a mesh on the inside wrap's fluid wall must carry the wrapped-surface note"
    text = _message(outcome, c, tmp_path)
    _assert_told(text)
    assert "near the outlet" in text


# ------------------------------------------------------------------------------------------ never a note ----

def test_no_note_for_a_failed_mesh_or_an_unwrapped_one():
    q = {"cells": 9, "wrap": WRP.delivered(_hexcore_record())}
    assert FR.wrapped_surface_caveat(FR.RunOutcome(executor_success=False, quality=q)) is None
    assert FR.wrapped_surface_caveat(FR.RunOutcome(executor_success=True, quality=q, failed_gate="mesh_quality")) is None
    assert FR.wrapped_surface_caveat(FR.RunOutcome(executor_success=True, quality={"cells": 9})) is None


# ------------------------------------------------------------------------------------ the run box ----

def test_the_run_box_notes_the_wrap_with_where_on_every_path(tmp_path):
    from meshpipeline.cad.surface_wrap import WRAP_REPORT_FILE
    from meshpipeline.contracts import narration as N
    # paths 2-4: the mesh's own quality record carries the wrap - a Note among the review's facts, with how far
    q = {"cells": 1_200_000, "max_non_ortho": 61.0, "wrap": WRP.delivered(_hexcore_record())}
    notes = [r["why"] for r in N.quality_facts(q) if r["label"] == "Note"]
    assert len(notes) == 1 and "wrapped surface laid over your CAD" in notes[0] and "0.49 mm" in notes[0]
    assert "9 small spots left uncovered" in notes[0]
    # path 1: the rung's wrap, in the same shape, says where it strays most (the bridged spot's face)
    rep = {"distance_m": 0.0002, "max_on_cad_m": 0.0004,
           "spots": [{"centre_m": [0.1, 0.2, 0.3], "patch": "Part_1_Face_7", "max_m": 0.0011}]}
    (tmp_path / WRAP_REPORT_FILE).write_text(json.dumps(rep))
    st = {"cfd_wrap": {"tried": True, "engine": "snappy", "after": ["cfmesh"]}, "openfoam_workspace": str(tmp_path)}
    rung = cw.fact_record(cw.delivered(st))
    note = N.wrap_note(rung)
    assert "0.4 mm from your CAD at the worst point" in note and "face 7" not in note
    # an unwrapped mesh, and a clean file re-meshed from its own triangles, carry no such note
    assert not [r for r in N.quality_facts({"cells": 10, "max_non_ortho": 40.0}) if r["label"] == "Note"]
    assert N.wrap_note({"wrapped": False, "direct": True}) == ""


def test_a_wrapped_delivery_is_passed_with_notes_never_a_plain_pass():
    wrap = {"kind": FR.WRAPPED_SURFACE, "source": "mesh", "words": "wrapped"}
    base = {"status": FR.TerminalStatus.succeeded.value}
    assert FR.review_outcome_of({**base, "reviewer_verdict": "passed", "requirement_caveats": [wrap]}) \
        == "passed_with_notes"
    measured = {"kind": FR.MEASURED_VERDICT, "outcome": "passed"}
    assert FR.review_outcome_of({**base, "requirement_caveats": [measured, wrap]}) == "passed_with_notes"
    # with no wrap, the same records stay a plain pass
    assert FR.review_outcome_of({**base, "reviewer_verdict": "passed", "requirement_caveats": []}) == "passed"
    assert FR.review_outcome_of({**base, "requirement_caveats": [measured]}) == "passed"
