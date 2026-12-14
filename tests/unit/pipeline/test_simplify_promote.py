# Responsibility: Verify simplified geometry becomes the run's geometry only after it provably stages, refuses the cases repair promotion refuses, and never touches the repair lineage it follows.
from __future__ import annotations

import pytest
from tests._geometry_support import geometry_state, source_ref

import meshpipeline.settings.cad_simplify as scfg
from meshpipeline.contracts.geometry_source import GeometryInterpretationRef, MaterializedGeometry
from meshpipeline.pipeline.simplify_promote import PromotionRefused, derived_interpretation, promote


def _original(tmp_path, **over):
    from meshpipeline.pipeline.geometry_state import materialized
    state = {"job_id": "job-1", "engine": "gmsh", "geometry": geometry_state(tmp_path), **over}
    return state, materialized(state)


def _simplified(tmp_path, original, *, marker="simplified", unit=None, scale=None):
    ref = source_ref(tmp_path=tmp_path, filename="part-simplified.step", marker=marker,
                     owner_id=original.ref.owner_id)
    interpretation = derived_interpretation(original, source_id=ref.source_id)
    if unit is not None:
        interpretation = GeometryInterpretationRef(
            interpretation_id=interpretation.interpretation_id, geometry_source_id=ref.source_id,
            unit=unit, scale_to_metres=scale, basis=interpretation.basis,
            evidence=interpretation.evidence)
    return MaterializedGeometry(ref=ref, interpretation=interpretation,
                                local_path=tmp_path / "part-simplified.step")


floors: list = []


@pytest.fixture
def staging(monkeypatch):
    seen: list = []
    answer = {"ok": True}
    floors.clear()

    def _stages(geometry, *, engine="", budget_s=None, min_attempt_s=None, say_clock=False):
        seen.append((geometry.ref.sha256, engine, budget_s))
        floors.append(min_attempt_s)
        return (True, "") if answer["ok"] else (False, "RuntimeError: empty shape")

    monkeypatch.setattr("meshpipeline.pipeline.simplify_promote.stages_for", _stages)
    return seen, answer


def test_simplified_geometry_that_stages_becomes_the_geometry_with_its_lineage(tmp_path, staging):
    state, original = _original(tmp_path)
    simplified = _simplified(tmp_path, original)

    update = promote(state, simplified=simplified, engine="gmsh", attempt=1, features=("hole0",),
                     estimated_change=-2e-5)

    assert update["geometry"]["ref"]["sha256"] == simplified.ref.sha256
    lineage = update["simplify_lineage"]
    assert lineage["original"]["sha256"] == original.ref.sha256
    assert lineage["simplified"]["sha256"] == simplified.ref.sha256
    assert (lineage["engine_staged_for"], lineage["attempt"]) == ("gmsh", 1)
    assert lineage["features"] == ["hole0"] and lineage["estimated_change"] == -2e-5
    # with no budget given, the staging proof has the attempt's whole clock
    assert staging[0] == [(simplified.ref.sha256, "gmsh", float(scfg.CAD_SIMPLIFY_TIMEOUT_S))]


def test_the_repair_lineage_before_it_is_left_alone(tmp_path, staging):
    state, original = _original(tmp_path, repair_lineage={"original": {"sha256": "a" * 64}})
    update = promote(state, simplified=_simplified(tmp_path, original), engine="gmsh")
    assert "repair_lineage" not in update


def test_the_lineage_keeps_the_replaced_file_so_the_repaired_cad_is_still_delivered(tmp_path, staging):
    """After repair -> simplify, `geometry` is the simplified file; the repaired one is delivered
    from the lineage, so it must still materialise there."""
    from meshpipeline.contracts.geometry_source import MaterializedGeometry
    state, original = _original(tmp_path, repair_lineage={"original": {"sha256": "a" * 64}})
    update = promote(state, simplified=_simplified(tmp_path, original), engine="gmsh")
    replaced = MaterializedGeometry.from_state(update["simplify_lineage"]["replaced_geometry"])
    assert replaced is not None
    assert replaced.ref.sha256 == original.ref.sha256
    assert str(replaced.path) == str(original.path)


def test_the_lineage_names_the_simplified_file_for_its_delivery(tmp_path, staging):
    """The simplified STEP is delivered from the lineage (`simplified_cad`), so it names exactly the
    bytes `geometry` was set to at promotion."""
    from meshpipeline.contracts.geometry_source import MaterializedGeometry
    state, original = _original(tmp_path)
    simplified = _simplified(tmp_path, original)
    update = promote(state, simplified=simplified, engine="gmsh")
    named = MaterializedGeometry.from_state(update["simplify_lineage"]["simplified_geometry"])
    assert named is not None and named.ref.sha256 == simplified.ref.sha256
    assert update["simplify_lineage"]["simplified_geometry"] == update["geometry"]


def test_it_refuses_what_repair_promotion_refuses(tmp_path, staging):
    state, original = _original(tmp_path)
    with pytest.raises(PromotionRefused, match="byte-identical"):
        promote(state, simplified=original, engine="gmsh")
    with pytest.raises(PromotionRefused, match="reinterpret scale"):
        promote(state, simplified=_simplified(tmp_path, original, unit="m", scale=1.0), engine="gmsh")
    with pytest.raises(PromotionRefused, match="no simplified"):
        promote(state, simplified=None, engine="gmsh")
    with pytest.raises(PromotionRefused, match="no geometry"):
        promote({"job_id": "j"}, simplified=_simplified(tmp_path, original), engine="gmsh")
    staging[1]["ok"] = False
    with pytest.raises(PromotionRefused, match="does not stage for gmsh"):
        promote(state, simplified=_simplified(tmp_path, original), engine="gmsh")


# WHICH FILES ARE HANDED BACK: the order of a repair and a simplification decides


def _geo(tmp_path, name):
    from tests._geometry_support import materialized
    sub = tmp_path / name
    sub.mkdir()
    return materialized(sub, marker=name)


def _lineages(upload, repaired, simplified, *, handback=None):
    """A run's lineage: repaired (or not) before the simplification, and optionally a handback after it."""
    from meshpipeline.pipeline.simplify_promote import (
        repair_followed_simplification,
        repaired_cad_state,
        simplified_cad_is_meshed,
    )
    before = repaired or upload
    state = {"geometry": (handback or simplified).to_state(),
             "simplify_lineage": {"original": before.ref.identity(), "simplified": simplified.ref.identity(),
                                  "replaced_geometry": before.to_state(),
                                  "simplified_geometry": simplified.to_state()}}
    if repaired is not None:
        state["repair_lineage"] = {"original": upload.ref.identity(), "repaired": repaired.ref.identity()}
    if handback is not None:
        state["repair_lineage"] = {"original": simplified.ref.identity(), "repaired": handback.ref.identity()}
    return state, repaired_cad_state, repair_followed_simplification, simplified_cad_is_meshed


def test_a_repair_before_the_simplification_is_handed_back_as_the_repaired_file(tmp_path):
    upload, repaired, simplified = (_geo(tmp_path, n) for n in ("upload", "repaired", "simplified"))
    state, repaired_cad, after, meshed = _lineages(upload, repaired, simplified)
    assert not after(state)
    assert repaired_cad(state)["ref"]["sha256"] == repaired.ref.sha256     # not the simplified bytes it meshed
    assert meshed(state)                                                   # and the simplified file is the mesh's


def test_a_handback_repair_after_the_simplification_is_what_was_meshed_and_handed_back(tmp_path):
    upload, simplified, handback = (_geo(tmp_path, n) for n in ("upload", "simplified", "handback"))
    state, repaired_cad, after, meshed = _lineages(upload, None, simplified, handback=handback)
    assert after(state)
    # never the upload labelled repaired: the repaired file is the handback's, which the mesh was built from
    assert repaired_cad(state)["ref"]["sha256"] == handback.ref.sha256
    assert not meshed(state)                     # the simplified file is no longer what the mesh was built from


def test_a_simplification_alone_hands_back_the_simplified_file(tmp_path):
    upload, simplified = (_geo(tmp_path, n) for n in ("upload", "simplified"))
    state, repaired_cad, after, meshed = _lineages(upload, None, simplified)
    assert not after(state) and meshed(state)
    state["geometry"] = upload.to_state()        # something else is meshed now: not shown as the mesh's part
    assert not meshed(state)


def test_the_terminal_record_keeps_identities_and_whether_it_was_meshed(tmp_path):
    from meshpipeline.pipeline.simplify_promote import simplify_lineage_record
    upload, simplified, handback = (_geo(tmp_path, n) for n in ("upload", "simplified", "handback"))
    state, *_ = _lineages(upload, None, simplified)
    state["simplify_lineage"].update(features=["hole1"], estimated_change=-1e-5, engine_staged_for="gmsh")
    rec = simplify_lineage_record(state)
    assert rec["meshed"] is True and rec["original"] == upload.ref.identity() and rec["features"] == ["hole1"]
    assert "replaced_geometry" not in rec and "simplified_geometry" not in rec     # never a local path
    assert str(upload.path) not in repr(rec)
    assert rec["repaired_after"] is False
    state, *_ = _lineages(upload, None, simplified, handback=handback)
    assert simplify_lineage_record(state)["meshed"] is False
    assert simplify_lineage_record(state)["repaired_after"] is True
    assert simplify_lineage_record(state)["upload"] == upload.ref.identity()   # never the simplified part
    assert simplify_lineage_record({}) == {}


def test_the_record_names_the_customers_upload_when_a_repair_came_first(tmp_path):
    # `original` is the repaired part then: a dispute delivering this mesh again names the upload as its source
    from meshpipeline.pipeline.simplify_promote import simplify_lineage_record
    upload, repaired, simplified = (_geo(tmp_path, n) for n in ("upload", "repaired", "simplified"))
    state, *_ = _lineages(upload, repaired, simplified)
    rec = simplify_lineage_record(state)
    assert rec["original"] == repaired.ref.identity() and rec["upload"] == upload.ref.identity()
    state["repair_lineage"]["upload"] = {"sha256": "u"}                         # the repair's own record of it wins
    assert simplify_lineage_record(state)["upload"] == {"sha256": "u"}
    parent = {"features": ["hole1"], "original": {"sha256": "r"}, "simplified": {"sha256": "s"},
              "upload": {"sha256": "u"}, "meshed": True}
    inherited = simplify_lineage_record({"user_dispute": {"of_job_id": "job-a", "parent_simplify_lineage": parent},
                                         "retry_count": 0})
    assert inherited["upload"] == {"sha256": "u"}


def test_the_final_result_carries_the_simplify_lineage_through_a_round_trip():
    from meshpipeline.application import final_result as fr
    rec = {"original": {"sha256": "a"}, "simplified": {"sha256": "b"}, "meshed": True}
    got = fr.with_simplify_lineage(fr.FinalResult(
        schema_version=max(fr._READABLE_SCHEMA_VERSIONS), job_id="j", owner_id="o",
        status=fr.TerminalStatus.succeeded, engine="gmsh"), rec)
    assert fr.FinalResult.from_dict(got.to_dict()).simplify_lineage == rec


def test_the_customers_own_format_copy_is_handed_back_only_for_the_repair_it_was_made_of(tmp_path):
    # an IGES upload: the repair before the simplification wrote a STEP and an IGES copy of it
    from meshpipeline.pipeline.simplify_promote import native_copy_path
    upload, repaired, simplified, handback = (_geo(tmp_path, n) for n in ("upload", "repaired", "simplified",
                                                                         "handback"))
    copy = {"repair_attempt": {"native_copy": {"path": "/w/repaired.igs"}}}
    state, *_ = _lineages(upload, repaired, simplified)
    assert native_copy_path({**state, **copy}) == "/w/repaired.igs"
    # a handback then repaired the simplified part: the copy has the removed features and not the handback's fix
    state, *_ = _lineages(upload, None, simplified, handback=handback)
    assert native_copy_path({**state, **copy}) == ""
    assert native_copy_path({}) == ""


def test_a_dispute_that_delivered_the_disputed_mesh_again_records_what_it_inherited():
    # so a dispute of THIS run is told the removals too; never `meshed`: this run promoted nothing
    from meshpipeline.pipeline.simplify_promote import simplify_lineage_record
    parent = {"features": ["hole1", "hole2"], "estimated_change": -2e-5}
    state = {"user_dispute": {"of_job_id": "job-a", "parent_simplify_lineage": parent}, "retry_count": 0}
    assert simplify_lineage_record(state) == {"features": ["hole1", "hole2"], "estimated_change": -2e-5,
                                              "inherited_from": "job-a"}
    assert simplify_lineage_record({**state, "retry_count": 1}) == {}          # rebuilt: its own, unsimplified part
    assert simplify_lineage_record({"user_dispute": {"of_job_id": "job-a"}}) == {}
    # failed before any rebuild: it delivered no mesh, its parent's included, so it inherits nothing
    assert simplify_lineage_record(state, delivered=False) == {}


def test_an_inherited_record_names_the_geometry_and_the_job_that_simplified_it():
    from meshpipeline.pipeline.simplify_promote import simplify_lineage_record
    parent = {"features": ["hole1"], "estimated_change": -1e-5, "original": {"sha256": "u"},
              "simplified": {"sha256": "s"}, "inherited_from": "job-a"}
    rec = simplify_lineage_record({"user_dispute": {"of_job_id": "job-b", "parent_simplify_lineage": parent},
                                   "retry_count": 0})
    # a dispute of a dispute still names job-a, the job that simplified the part
    assert rec["inherited_from"] == "job-a" and rec["original"] == {"sha256": "u"} and rec["simplified"] == {"sha256": "s"}


def test_a_repaired_step_of_the_simplified_part_says_so_on_both_cards(tmp_path):
    # a handback repaired the simplified part: the repair card's STEP is that part (features removed), and the
    # simplification card says where it went - never a "Repaired STEP" that looks like the customer's own part
    from meshpipeline.application import pipeline_run as PR
    from meshpipeline.pipeline.simplify_result import REPAIRED_AFTER_WORDS, section
    upload, simplified, handback = (_geo(tmp_path, n) for n in ("upload", "simplified", "handback"))
    state, *_ = _lineages(upload, None, simplified, handback=handback)
    state["simplify_requested"] = True
    state["simplify_attempt"] = {"attempted": True, "status": "simplified", "outcome": "simplified",
                                 "verification": {"accepted": ["hole0"], "budget": 0.001, "spent": 0.0001,
                                                  "estimated_change": -0.0001}}
    flags = PR._repair_section(state).get("flags") or []
    assert PR.SIMPLIFIED_BEFORE_REPAIR in flags
    assert section(state)["said"].endswith(REPAIRED_AFTER_WORDS)
    assert not section(state, delivered=False)["said"].endswith(REPAIRED_AFTER_WORDS)
    # a repair BEFORE the simplification is the customer's part repaired: neither line
    upload2, repaired, simplified2 = (_geo(tmp_path, n) for n in ("upload2", "repaired", "simplified2"))
    before, *_ = _lineages(upload2, repaired, simplified2)
    before["simplify_requested"] = True
    before["simplify_attempt"] = state["simplify_attempt"]
    assert PR.SIMPLIFIED_BEFORE_REPAIR not in (PR._repair_section(before).get("flags") or [])
    assert not section(before)["said"].endswith(REPAIRED_AFTER_WORDS)


def test_a_simplified_run_resumed_on_another_worker_says_its_mesh_is_of_the_upload(tmp_path):
    # a resume fetches the upload again (application/fenced_checkpointer) and the simplified file stayed behind: the
    # card never claims the mesh lost features it still has, and the record says it was not meshed simplified
    from meshpipeline.pipeline.simplify_promote import simplify_lineage_record
    from meshpipeline.pipeline.simplify_result import RESUMED_WORDS, section
    upload, simplified = (_geo(tmp_path, n) for n in ("upload", "simplified"))
    state, *_ = _lineages(upload, None, simplified)
    state["simplify_requested"] = True
    state["simplify_attempt"] = {"attempted": True, "status": "simplified", "outcome": "simplified",
                                 "verification": {"accepted": ["hole0"], "budget": 0.001, "spent": 0.0001,
                                                  "estimated_change": -0.0001}}
    assert section(state)["said"].startswith("Removed")          # meshed simplified: as before
    state["geometry"] = upload.to_state()                        # the resume's refresh
    resumed = section(state)
    assert resumed == {"asked": True, "ran": False, "outcome": "resumed", "said": RESUMED_WORDS}
    # ...and resumed, then failed: still none of the removal claimed - never "removed before meshing"
    from meshpipeline.pipeline.simplify_result import RESUMED_UNDELIVERED_WORDS
    failed = section(state, delivered=False)
    assert failed == {"asked": True, "ran": False, "outcome": "resumed", "said": RESUMED_UNDELIVERED_WORDS}
    assert simplify_lineage_record(state)["meshed"] is False
    # and the reviewer is not told the features are missing by design: every one is in this mesh
    from meshpipeline.agents.reviewer.context import simplification_note
    from meshpipeline.pipeline.simplify_promote import simplified_part_in_use
    assert not simplified_part_in_use(state) and simplification_note(state) == ""
    state["simplify_lineage"]["features"] = ["hole0"]
    state["geometry"] = simplified.to_state()
    assert simplified_part_in_use(state) and "1 small hole" in simplification_note(state)


def test_a_handback_repair_of_the_simplified_part_then_a_resume_is_said_as_the_upload_meshed(tmp_path):
    # simplified, a handback repaired the simplified part, then the run resumed (the upload fetched again): the
    # lineages still say both happened, but the mesh is of the upload - never "simplified and then repaired", the
    # record never built from simplified geometry, the reviewer told nothing, the repair card not flagged
    from meshpipeline.agents.reviewer.context import simplification_note
    from meshpipeline.application import pipeline_run as PR
    from meshpipeline.pipeline.simplify_promote import (
        handback_repair_in_use,
        simplified_part_in_use,
        simplify_lineage_record,
    )
    from meshpipeline.pipeline.simplify_result import RESUMED_WORDS, section
    upload, simplified, handback = (_geo(tmp_path, n) for n in ("upload", "simplified", "handback"))
    state, *_ = _lineages(upload, None, simplified, handback=handback)
    state["simplify_requested"] = True
    state["simplify_lineage"]["features"] = ["hole0"]
    state["simplify_attempt"] = {"attempted": True, "status": "simplified", "outcome": "simplified",
                                 "verification": {"accepted": ["hole0"], "budget": 0.001, "spent": 0.0001,
                                                  "estimated_change": -0.0001}}
    assert handback_repair_in_use(state) and simplified_part_in_use(state)      # the handback's repair meshed
    state["geometry"] = upload.to_state()                                        # the resume's refresh
    assert not handback_repair_in_use(state) and not simplified_part_in_use(state)
    assert section(state) == {"asked": True, "ran": False, "outcome": "resumed", "said": RESUMED_WORDS}
    rec = simplify_lineage_record(state)
    assert rec["meshed"] is False and rec["repaired_after"] is False
    assert simplification_note(state) == ""
    assert PR.SIMPLIFIED_BEFORE_REPAIR not in (PR._repair_section(state).get("flags") or [])


def test_after_a_resume_and_a_mesher_repair_the_repair_meshed_is_handed_back(tmp_path):
    # simplified on one worker, resumed on another (the upload fetched again), then a handback repaired the upload:
    # the repaired CAD is that repair - never the file the simplification replaced, left on the first worker
    from meshpipeline.pipeline.simplify_promote import native_copy_path, repaired_cad_state
    upload, simplified, rep = (_geo(tmp_path, n) for n in ("upload", "simplified", "rep"))
    state, *_ = _lineages(upload, None, simplified)
    state["geometry"] = rep.to_state()
    state["repair_lineage"] = {"original": upload.ref.identity(), "repaired": rep.ref.identity()}
    state["repair_attempt"] = {"native_copy": {"path": str(tmp_path / "part.igs")}}
    assert repaired_cad_state(state)["ref"]["sha256"] == rep.ref.sha256
    assert native_copy_path(state) == ""


def test_a_section_that_could_not_be_built_never_says_simplified_of_a_run_resumed_elsewhere(monkeypatch, tmp_path):
    # the resume fetched the upload again: the fallback says what the main path says, never "simplified"
    from meshpipeline.pipeline import simplify_result as sr
    from meshpipeline.pipeline.simplify_result import section

    def broken(_state):
        raise ValueError("a malformed record")
    monkeypatch.setattr(sr, "_section", broken)
    upload, simplified = (_geo(tmp_path, n) for n in ("upload", "simplified"))
    state, *_ = _lineages(upload, None, simplified)
    state["simplify_requested"] = True
    assert section(state)["said"] == sr.FALLBACK_SAID                     # meshed simplified: as before
    state["geometry"] = upload.to_state()                                 # the resume's refresh
    assert section(state) == {"asked": True, "ran": False, "outcome": "resumed", "said": sr.RESUMED_WORDS}


def test_the_proof_gives_each_staging_rung_its_share_not_the_repairs_floor(tmp_path, staging):
    # the proof gets what is left of the attempt's clock (~90 s at worst): the repair's 60 s a rung would spend it on
    # two rungs and never reach the third - so no floor, each rung its share (repair_promote.stages_for)
    from meshpipeline.pipeline import simplify_promote
    state, original = _original(tmp_path)
    simplify_promote.promote(state, simplified=_simplified(tmp_path, original), budget_s=95.0)
    assert floors == [0.0]


def test_with_little_left_each_rung_gets_its_share_so_the_ladder_ends_inside_the_wait(tmp_path, staging, monkeypatch):
    # 5 s left of the attempt's clock: three 10 s rungs would outlive the wait and stage on beside the builder
    from meshpipeline.engines.gmsh.gmsh_runner import STAGE_MODES
    from meshpipeline.pipeline import simplify_promote
    state, original = _original(tmp_path)
    simplify_promote.promote(state, simplified=_simplified(tmp_path, original), budget_s=5.0)
    assert floors[-1] * len(STAGE_MODES) <= 5.0
    # ...and the ladder that floor gives fits the 5 s
    from meshpipeline.pipeline import repair_promote
    told: list = []
    monkeypatch.setattr("meshpipeline.cad.staging.prepare_surface",
                        lambda geometry, out, *, engine, stage_timeout_s=None: told.append(stage_timeout_s))
    repair_promote.stages_for(object(), engine="gmsh", budget_s=5.0, min_attempt_s=floors[-1])
    assert told and told[0] * len(STAGE_MODES) <= 5.0


def test_the_staging_ladder_fits_the_budget_it_is_given_above_its_floor(monkeypatch, tmp_path):
    from meshpipeline.engines.gmsh.gmsh_runner import STAGE_MODES
    from meshpipeline.pipeline import repair_promote
    told: list = []
    monkeypatch.setattr("meshpipeline.cad.staging.prepare_surface",
                        lambda geometry, out, *, engine, stage_timeout_s=None: told.append(stage_timeout_s))
    repair_promote.stages_for(object(), engine="gmsh", budget_s=95.0, min_attempt_s=10.0)
    assert told[-1] * len(STAGE_MODES) <= 95.0
    repair_promote.stages_for(object(), engine="gmsh", budget_s=95.0)          # the repair's own floor, unchanged
    assert told[-1] == 60.0


def test_a_ladder_a_clock_cut_short_is_said_so_only_to_the_simplification(monkeypatch):
    # gmsh's StagingCrashed carries `clock_cut`; its message (which a customer may read) is the last reason alone.
    # The simplification's proof is told the clock in `why` (so it is not_proved); the repair's `why` is as it was
    from meshpipeline.engines.gmsh.gmsh_runner import StagingCrashed
    from meshpipeline.pipeline import repair_promote

    def crash(geometry, out, *, engine, stage_timeout_s=None):
        err = StagingCrashed("the CAD file could not be staged: the CAD kernel stopped (exit 1)")
        err.clock_cut = True
        raise err
    monkeypatch.setattr("meshpipeline.cad.staging.prepare_surface", crash)
    ok, why = repair_promote.stages_for(object(), engine="gmsh", budget_s=9.0, min_attempt_s=0.0, say_clock=True)
    assert not ok and "ran past" in why and "exit 1" in why
    ok, why = repair_promote.stages_for(object(), engine="gmsh", budget_s=9.0)
    assert not ok and "ran past" not in why


def test_an_inherited_record_with_malformed_features_names_none():
    from meshpipeline.pipeline.simplify_promote import simplify_lineage_record
    rec = simplify_lineage_record({"user_dispute": {"of_job_id": "job-a",
                                                    "parent_simplify_lineage": {"features": 3, "meshed": True}},
                                   "retry_count": 0})
    assert rec["features"] == [] and rec["inherited_from"] == "job-a"


def test_any_engines_timeout_is_said_as_the_clock_to_the_simplification(monkeypatch):
    # not only gmsh's ladder: a TimeoutExpired (or one a staging error was raised from) is our clock
    import subprocess

    from meshpipeline.pipeline import repair_promote

    def slow(geometry, out, *, engine, stage_timeout_s=None):
        try:
            raise subprocess.TimeoutExpired(["vmtk"], 3)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("the geometry could not be staged for vmtk") from exc
    monkeypatch.setattr("meshpipeline.cad.staging.prepare_surface", slow)
    ok, why = repair_promote.stages_for(object(), engine="vmtk", budget_s=9.0, min_attempt_s=0.0, say_clock=True)
    assert not ok and "ran past" in why
    ok, why = repair_promote.stages_for(object(), engine="vmtk", budget_s=9.0)       # the repair's: as it was
    assert not ok and "ran past" not in why


def test_a_repair_is_in_use_until_a_resume_fetches_the_upload_again(tmp_path):
    # what the card's "the repaired part was meshed" and the run's last line rest on: the repaired file, or the part
    # simplified from it, is the run's geometry - not after a resume fetched the upload again
    from meshpipeline.pipeline.simplify_promote import repair_in_use
    from meshpipeline.pipeline.simplify_result import _as_meshed
    upload, repaired, simplified = (_geo(tmp_path, n) for n in ("upload", "repaired", "simplified"))
    assert repair_in_use({}) is False
    alone = {"geometry": repaired.to_state(),
             "repair_lineage": {"original": upload.ref.identity(), "repaired": repaired.ref.identity()}}
    assert repair_in_use(alone) is True
    state, *_ = _lineages(upload, repaired, simplified)                    # repaired, then simplified (in use)
    assert repair_in_use(state) is True
    resumed = {**alone, "geometry": upload.to_state()}                     # the resume's refresh
    assert repair_in_use(resumed) is False
    # a resume BETWEEN the repair and the simplification: the upload was simplified, not the repaired part
    between, *_ = _lineages(upload, None, simplified)
    between["repair_lineage"] = {"original": upload.ref.identity(), "repaired": repaired.ref.identity()}
    assert repair_in_use(between) is False
    said = "No small holes, fillets or chamfers were found that could be removed, so the part was meshed as uploaded."
    assert _as_meshed(said, alone).endswith("so the repaired part was meshed without simplification.")
    assert _as_meshed(said, resumed) == said


def test_a_proof_given_no_time_is_not_proved_never_staged_unbounded(tmp_path, staging):
    from meshpipeline.pipeline import simplify_promote
    state, original = _original(tmp_path)
    with pytest.raises(simplify_promote.ProofOutOfTime):
        simplify_promote.promote(state, simplified=_simplified(tmp_path, original), budget_s=0.0)
    assert floors == []                                                     # stages_for never called


def test_a_geometry_that_cannot_be_read_leaves_the_lineage_to_decide(tmp_path):
    # never "resumed on the upload" for a geometry state nobody can compare: the lineage says it was simplified
    from meshpipeline.pipeline.simplify_promote import simplified_part_in_use
    upload, simplified = (_geo(tmp_path, n) for n in ("upload", "simplified"))
    state, *_ = _lineages(upload, None, simplified)
    state["geometry"] = {"not": "a geometry"}
    assert simplified_part_in_use(state) is True


def test_a_sockets_timeout_in_the_staging_is_not_the_proofs_clock(monkeypatch):
    # a store or socket TimeoutError under the staging is a failure - never said as "ran past its time"
    from meshpipeline.pipeline import repair_promote

    def store_down(geometry, out, *, engine, stage_timeout_s=None):
        try:
            raise TimeoutError("the store timed out")
        except TimeoutError as exc:
            raise RuntimeError("the geometry could not be read") from exc
    monkeypatch.setattr("meshpipeline.cad.staging.prepare_surface", store_down)
    ok, why = repair_promote.stages_for(object(), engine="gmsh", budget_s=9.0, min_attempt_s=0.0, say_clock=True)
    assert not ok and "ran past" not in why
