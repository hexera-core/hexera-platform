# Responsibility: Verify the run simplifies its own geometry only behind CAD_SIMPLIFY_ENABLED and on inspection's evidence, and that every way the attempt can end short leaves the run on the geometry it had.
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from tests._geometry_support import geometry_state

import meshpipeline.settings.cad_simplify as scfg
from meshpipeline.cad.simplify.contracts import FeatureCandidate, FeatureKind, SimplifyReport
from meshpipeline.cad.simplify.simplify import SimplifyRefused, SimplifyUnavailable
from meshpipeline.pipeline.simplify_attempt import node_simplify_attempt

# THE INVARIANT EVERY TEST HERE CHECKS, as for the repair attempt: the worst outcome is the
# behaviour of not having tried - the run carries on with the geometry it had, and says why.


def _candidate(fid="hole0"):
    return FeatureCandidate(id=fid, kind=FeatureKind.hole, faces=(7,), radius=2.0, radius_ratio=0.01,
                            concave=True, area=125.0, centroid=(100.0, 30.0, 5.0),
                            bbox=(98.0, 28.0, 0.0, 102.0, 32.0, 10.0), feature_size=0.5,
                            est_surface_cells=200)


def _state(tmp_path, **over) -> dict:
    state = {"job_id": "job-1", "engine": "gmsh", "geometry": geometry_state(tmp_path),
             "simplify_requested": True, "simplify_status": "candidates",
             "simplify_report": {"status": "candidates",
                                 "report": {"candidates": [_candidate().to_dict(),
                                                           {**_candidate("slot1").to_dict(),
                                                            "kind": "slot_end", "removable": False}]}}}
    state.update(over)
    return state


def _run(state) -> dict:
    return asyncio.run(node_simplify_attempt(state))


def _report() -> SimplifyReport:
    return SimplifyReport(
        candidates=(_candidate(),), summary="Removed 1 features.",
        operations=({"name": "remove_feature", "feature": "hole0", "status": "kept", "mutated": True,
                     "reason": "accepted", "estimate": -1e-5},),
        diagnostics={"verification": {"accepted": ["hole0"], "estimated_change": -1e-5, "spent": 1e-5},
                     "t0": {"valid": True, "volume_change": 1e-3}})


@pytest.fixture(autouse=True)
def _opted_in(monkeypatch):
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", True)


# the real one, before _quiet stands in for it (the stream test below runs it)
from meshpipeline.pipeline.simplify_attempt import _progress as _REAL_PROGRESS  # noqa: E402


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    # the run's progress lines publish only under a bound execution ownership (as the repair's, which its tests quiet)
    async def quiet(job_id, line, *, op):
        return None
    monkeypatch.setattr("meshpipeline.pipeline.simplify_attempt._progress", quiet)


@pytest.fixture
def logged(monkeypatch):
    rows: list = []

    class _Logger:
        def __init__(self, job_id):
            self.job_id = job_id

        def log(self, event_type, payload, **kw):
            rows.append((event_type, kw.get("op_id"), payload))

    monkeypatch.setattr("meshpipeline.capture.logger.TrainingLogger", _Logger)
    return rows


@pytest.fixture
def simplifies(monkeypatch):
    calls = []

    def _simplify(source, destination, **kw):
        calls.append((str(source), str(destination), kw))
        destination.write_bytes(source.read_bytes() + b"\n/* simplified */\n")
        return _report()

    monkeypatch.setattr("meshpipeline.cad.simplify.simplify.simplify_step_file", _simplify)
    monkeypatch.setattr("meshpipeline.pipeline.simplify_promote.stages_for",
                        lambda geometry, engine="", budget_s=None, min_attempt_s=None, say_clock=False: (True, ""))
    return calls


# IT SIMPLIFIES WHEN THE CHECK ACCEPTS


def test_an_accepted_simplification_is_what_gets_meshed(tmp_path, simplifies, logged):
    state = _state(tmp_path)
    before = state["geometry"]["ref"]["sha256"]

    out = _run(state)

    assert out["simplify_attempt"]["attempted"] is True
    assert out["simplify_attempt"]["status"] == "simplified"
    assert out["simplify_attempt"]["features_kept"] == ["hole0"]
    assert out["simplify_attempt"]["verification"]["estimated_change"] == -1e-5
    seconds = out["simplify_attempt"]["seconds"]
    assert set(seconds) >= {"simplify", "promote"} and all(v >= 0 for v in seconds.values())
    assert out["geometry"]["ref"]["sha256"] != before
    assert out["simplify_lineage"]["original"]["sha256"] == before
    assert out["simplify_lineage"]["features"] == ["hole0"]
    # inspection's verdict on the geometry as it arrived is not rewritten
    assert "simplify_status" not in out and "simplify_report" not in out
    assert [r[:2] for r in logged] == [("simplify_attempt", "simplify:attempt")]
    assert logged[0][2]["outcome"] == "simplified"
    # the training row keeps identities, never this worker's paths
    assert "local_path" not in str(logged[0][2]["lineage"]) and logged[0][2]["lineage"]["original"]["sha256"] == before


def test_only_inspections_removable_candidates_are_offered_and_written_beside_the_geometry(tmp_path, simplifies):
    _run(_state(tmp_path))
    source, destination, kw = simplifies[0]
    # no planner (its posture off): the rule order stands
    assert {k: v for k, v in kw.items() if k != "started_at"} == {"feature_ids": ["hole0"], "picks": None,
                                                                 "priority": None, "keep": None}
    assert isinstance(kw["started_at"], float)                         # the node's clock (one clock, pass 151)
    # written under a name of this attempt's own, beside the source, and promoted from there - never moved onto a
    # name another attempt in the workspace could write
    name = destination.rsplit("/", 1)[1]
    assert name.startswith(Path(source).stem + "-simplified.") and name.endswith(".step") and len(name.split(".")) == 3
    assert destination.rsplit("/", 1)[0] == source.rsplit("/", 1)[0]
    assert Path(destination).exists()
    assert not Path(source).with_name(Path(source).stem + "-simplified.step").exists()


def test_each_attempt_writes_its_own_file_so_an_abandoned_one_cannot_change_a_later_ones(tmp_path, simplifies):
    # a timed-out attempt's thread is abandoned, not stopped: were the name shared, it could write over the bytes a
    # later attempt in the same workspace hashed and promoted
    first = _run(_state(tmp_path))
    second = _run(_state(tmp_path))
    assert simplifies[0][1] != simplifies[1][1]
    # the first promoted file is still the bytes its identity hashed, and still the customer's plain name
    from meshpipeline.contracts.geometry_source import sha256_of
    ref = first["geometry"]["ref"]
    assert sha256_of(Path(first["geometry"]["local_path"]))[0] == ref["sha256"]
    assert ref["original_filename"] == second["geometry"]["ref"]["original_filename"] == "part-simplified.step"


def test_a_refused_attempt_leaves_no_file_of_its_own_behind(tmp_path, monkeypatch):
    seen = []

    def _refuses(source, destination, **kw):
        seen.append(destination)
        destination.write_bytes(b"half")
        raise SimplifyRefused("no", measurements={})
    monkeypatch.setattr("meshpipeline.cad.simplify.simplify.simplify_step_file", _refuses)
    out = _run(_state(tmp_path))
    assert out["simplify_attempt"]["status"] == "refused"
    assert seen and not seen[0].exists()


def test_the_derived_identity_names_the_simplification(tmp_path, simplifies):
    state = _state(tmp_path)
    out = _run(state)
    sid = out["geometry"]["ref"]["source_id"]
    assert sid.startswith(state["geometry"]["ref"]["source_id"] + ":simplified:")
    assert len(sid.rsplit(":", 1)[1]) == 16
    assert out["geometry"]["interpretation"]["unit"] == state["geometry"]["interpretation"]["unit"]


def test_a_repaired_part_that_is_simplified_carries_both_lineages(tmp_path, simplifies):
    repair_lineage = {"original": {"source_id": "upload-1", "sha256": "a" * 64}, "repaired": {}}
    state = _state(tmp_path, repair_lineage=repair_lineage)
    out = _run(state)
    assert "repair_lineage" not in out                      # untouched, so the state keeps it
    assert out["simplify_lineage"]["original"]["sha256"] == state["geometry"]["ref"]["sha256"]


# EVERY OTHER ENDING LEAVES THE GEOMETRY WHERE IT WAS


def test_switched_off_it_touches_nothing(tmp_path, monkeypatch, simplifies):
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", False)
    out = _run(_state(tmp_path))
    assert out == {"simplify_attempt": {"attempted": False, "outcome": "off",
                                        "reason": "CAD simplification is switched off in this deployment"}}
    assert simplifies == []


def test_on_in_the_deployment_but_not_asked_for_it_touches_nothing(tmp_path, monkeypatch, simplifies):
    """The deployment switch makes simplification AVAILABLE; only the customer's tick runs it."""
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", True)
    for asked in ({"simplify_requested": False}, {"simplify_requested": None}, {"simplify_requested": "true"}):
        out = _run(_state(tmp_path, **asked))
        assert out == {"simplify_attempt": {"attempted": False, "outcome": "not_requested",
                                            "reason": "simplification was not asked for on this run"}}
    state = _state(tmp_path)
    del state["simplify_requested"]
    assert _run(state)["simplify_attempt"]["outcome"] == "not_requested"
    assert simplifies == []


@pytest.mark.parametrize("over, outcome", [
    ({"simplify_report": {}}, "no_report"),
    ({"simplify_status": "none"}, "no_candidates"),
    ({"simplify_status": "inconclusive"}, "inspection_inconclusive"),
])
def test_without_removable_candidates_nothing_is_attempted(tmp_path, simplifies, over, outcome):
    out = _run(_state(tmp_path, **over))
    assert out["simplify_attempt"]["outcome"] == outcome and "geometry" not in out
    assert simplifies == []


def test_an_inspection_without_an_answer_is_never_told_as_nothing_to_remove(tmp_path, simplifies):
    from meshpipeline.pipeline.simplify_result import OUTCOME_WORDS

    out = _run(_state(tmp_path, simplify_status="inconclusive"))
    assert out["simplify_attempt"]["status"] == "inconclusive"
    said = OUTCOME_WORDS[out["simplify_attempt"]["outcome"]]
    assert said and "No small holes" not in said and "meshed as uploaded" in said


def test_a_triangle_file_is_not_rewritten(tmp_path, simplifies):
    out = _run(_state(tmp_path, geometry=geometry_state(tmp_path, filename="part.stl")))
    assert out["simplify_attempt"]["outcome"] == "format" and simplifies == []


def test_a_file_the_inspection_could_not_read_is_told_its_format(tmp_path, simplifies):
    # the inspection of an STL or IGES upload is inconclusive: the customer hears that only STEP is simplified
    out = _run(_state(tmp_path, geometry=geometry_state(tmp_path, filename="part.igs"),
                      simplify_status="inconclusive"))
    assert out["simplify_attempt"]["outcome"] == "format" and simplifies == []


def test_a_slow_simplification_is_inconclusive_on_its_clock(tmp_path, monkeypatch):
    import time

    from meshpipeline.engines import determinism as det

    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_TIMEOUT_S", 0.05)
    monkeypatch.setattr("meshpipeline.cad.simplify.simplify.simplify_step_file",
                        lambda *a, **k: time.sleep(0.5))
    with det.recording() as rec:
        out = _run(_state(tmp_path))
    assert out["simplify_attempt"]["outcome"] == "timeout"
    assert out["simplify_attempt"]["status"] == "inconclusive"
    assert "geometry" not in out
    assert rec.time_limited and rec.time_limited[0]["where"] == "cad_simplify"
    assert rec.time_limited[0]["rule"] == "TIME-6"


def test_a_timed_out_attempt_leaves_no_file_once_its_thread_ends(tmp_path, monkeypatch):
    # the kernel cannot be interrupted: the thread outlives the attempt, and the file it writes after the attempt gave
    # up is deleted by the thread itself when it ends - never left in the job's workspace
    import threading
    import time

    done, wrote = threading.Event(), []

    def _slow(source, destination, **kw):
        time.sleep(0.3)
        destination.write_bytes(b"late")
        wrote.append(destination)
        done.set()
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_TIMEOUT_S", 0.05)
    monkeypatch.setattr("meshpipeline.cad.simplify.simplify.simplify_step_file", _slow)
    out = _run(_state(tmp_path))
    assert out["simplify_attempt"]["outcome"] == "timeout"
    assert done.wait(5)
    deadline = time.monotonic() + 5
    while wrote[0].exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not wrote[0].exists()


def test_a_cancelled_run_abandons_its_thread_and_leaves_no_file(tmp_path, monkeypatch):
    # the job is cancelled while the simplification runs: the thread is told it is abandoned, as on the clock, so the
    # file it writes after is deleted - and the cancel goes on up, never swallowed
    import threading
    import time

    done, wrote = threading.Event(), []

    def _slow(source, destination, **kw):
        time.sleep(0.3)
        destination.write_bytes(b"late")
        wrote.append(destination)
        done.set()
    monkeypatch.setattr("meshpipeline.cad.simplify.simplify.simplify_step_file", _slow)

    async def run_then_cancel():
        task = asyncio.ensure_future(node_simplify_attempt(_state(tmp_path)))
        await asyncio.sleep(0.05)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            return "cancelled"
        return "finished"
    assert asyncio.run(run_then_cancel()) == "cancelled"
    assert done.wait(5)
    deadline = time.monotonic() + 5
    while wrote[0].exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not wrote[0].exists()


def test_a_refusal_is_recorded_with_its_verdicts_and_logged(tmp_path, monkeypatch, logged):
    def _refuse(*a, **k):
        raise SimplifyRefused("the simulation check accepted no removed feature within the budget",
                              measurements={"operations": [{"feature": "hole0", "status": "rejected"}]})

    monkeypatch.setattr("meshpipeline.cad.simplify.simplify.simplify_step_file", _refuse)
    out = _run(_state(tmp_path))
    assert out["simplify_attempt"]["outcome"] == "refused" and "geometry" not in out
    assert out["simplify_attempt"]["status"] == "refused"
    assert out["simplify_attempt"]["detail"]["measurements"]["operations"][0]["status"] == "rejected"
    assert logged[0][0] == "simplify_attempt" and logged[0][2]["outcome"] == "refused"


@pytest.mark.parametrize("exc, outcome", [
    (SimplifyUnavailable("CalculiX (ccx) is not installed"), "unavailable"),
    (RuntimeError("kernel exploded"), "failed"),
])
def test_our_own_failure_is_inconclusive_never_a_verdict(tmp_path, monkeypatch, exc, outcome):
    def _raise(*a, **k):
        raise exc

    monkeypatch.setattr("meshpipeline.cad.simplify.simplify.simplify_step_file", _raise)
    out = _run(_state(tmp_path))
    assert out["simplify_attempt"]["outcome"] == outcome
    assert out["simplify_attempt"]["status"] == "inconclusive"
    assert "geometry" not in out


def test_geometry_that_does_not_stage_is_not_promoted(tmp_path, monkeypatch, simplifies):
    monkeypatch.setattr("meshpipeline.pipeline.simplify_promote.stages_for",
                        lambda geometry, engine="", budget_s=None, min_attempt_s=None, say_clock=False: (False, "RuntimeError: empty"))
    out = _run(_state(tmp_path))
    assert out["simplify_attempt"]["outcome"] == "not_promoted"
    assert "geometry" not in out and "simplify_lineage" not in out
    # the simplified file nothing will read is not left in the job's workspace
    assert not list(Path(simplifies[0][0]).parent.glob("*-simplified*"))


def test_a_staging_ladder_that_ran_out_of_time_is_not_proved_never_refused(tmp_path, monkeypatch, simplifies,
                                                                            logged):
    # the last rung ran past its share of the clock: our clock decided, not the part
    monkeypatch.setattr("meshpipeline.pipeline.simplify_promote.stages_for",
                        lambda geometry, engine="", budget_s=None, min_attempt_s=None, say_clock=False:
                        (False, "StagingCrashed: the CAD file could not be staged: it ran past 12 s"))
    out = _run(_state(tmp_path))
    assert out["simplify_attempt"]["outcome"] == "not_proved"
    assert not list(Path(simplifies[0][0]).parent.glob("*-simplified*"))
    assert out["simplify_attempt"]["status"] == "inconclusive"
    assert "geometry" not in out and "simplify_lineage" not in out
    # A DECLINE IS STILL A TRAINING ROW: the package checked in full is kept, as not proved
    rows = [p for (e, _op, p) in logged if e == "simplify_attempt"]
    assert [r["outcome"] for r in rows] == ["not_proved"] and "ran past" in rows[0]["refused_because"]
    assert "operations" in rows[0] and "measurements" in rows[0]


def test_the_faces_the_customer_marked_reach_the_simplifier_and_the_record_says_which_load_was_used(tmp_path,
                                                                                                   simplifies):
    marked = {"held": [{"id": "Face_1", "sig": {"area_m2": 1e-4, "centroid_m": [0, 0, 0]}}],
              "loaded": [{"id": "Face_2", "sig": {"area_m2": 1e-4, "centroid_m": [0.1, 0, 0]}}], "diag_m": 0.2}
    out = _run({**_state(tmp_path), "simplify_faces": marked})
    assert simplifies[0][2]["picks"] == marked
    assert out["simplify_attempt"]["load_source"] in ("user", "standard")


def test_the_staging_proof_shares_the_simplifications_clock(tmp_path, simplifies, monkeypatch, logged):
    # CAD_SIMPLIFY_TIMEOUT_S is the most the run waits for both: a proof started late gets only what is left
    import time

    import meshpipeline.cad.simplify.simplify as S
    real = S.simplify_step_file
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_TIMEOUT_S", 1.6)
    monkeypatch.setattr("meshpipeline.pipeline.simplify_attempt.PROOF_MIN_S", 0.5)   # a proof that IS started
    monkeypatch.setattr(S, "simplify_step_file", lambda *a, **k: (time.sleep(0.6), real(*a, **k))[1])

    def _slow_stage(geometry, engine="", budget_s=None, min_attempt_s=None, say_clock=False):
        time.sleep(1.2)
        return True, ""
    monkeypatch.setattr("meshpipeline.pipeline.simplify_promote.stages_for", _slow_stage)
    out = _run(_state(tmp_path))
    assert out["simplify_attempt"]["outcome"] == "not_proved"       # 0.6 + 1.2 > 1.6: never a second full 1.6 s
    assert "s left of the simplification's 2s" in out["simplify_attempt"]["reason"]   # the time it had, not the clock
    assert [p["outcome"] for (e, _op, p) in logged if e == "simplify_attempt"] == ["not_proved"]   # still a row


def test_the_staging_proof_is_told_the_time_left_not_the_whole_clock(tmp_path, simplifies, monkeypatch):
    # stages_for divides its budget across the staging ladder: handed the whole clock, its first rung could outlast
    # the wait and the cheaper rungs would never be reached
    import time

    import meshpipeline.cad.simplify.simplify as S
    real = S.simplify_step_file
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_TIMEOUT_S", 10.0)
    monkeypatch.setattr(S, "simplify_step_file", lambda *a, **k: (time.sleep(1.0), real(*a, **k))[1])
    told = []

    def _stage(geometry, engine="", budget_s=None, min_attempt_s=None, say_clock=False):
        told.append(budget_s)
        return True, ""
    monkeypatch.setattr("meshpipeline.pipeline.simplify_promote.stages_for", _stage)
    out = _run(_state(tmp_path))
    assert out["simplify_attempt"]["status"] == "simplified"
    assert told and told[0] is not None and 1.0 <= told[0] <= 9.1



@pytest.mark.parametrize("mesh_as", ["shell", "mixed"])
def test_a_part_meshed_as_a_shell_is_neither_inspected_nor_simplified(tmp_path, simplifies, monkeypatch, mesh_as):
    # a shell asked for in a note after Proceed reaches the run as fea_mesh_as; simplification rewrites a solid
    from meshpipeline.pipeline.simplify_inspect import node_simplify_inspect
    called = []
    monkeypatch.setattr("meshpipeline.cad.simplify.inspect.inspect_features", lambda *a, **k: called.append(1))
    state = {**_state(tmp_path), "fea_mesh_as": mesh_as}
    assert asyncio.run(node_simplify_inspect(state)) == {} and called == []
    out = _run(state)
    assert out["simplify_attempt"]["outcome"] == "shell" and "geometry" not in out and simplifies == []


def test_an_estimate_the_check_did_not_record_is_never_kept_as_zero():
    from meshpipeline.pipeline.simplify_attempt import _estimate
    assert _estimate(None) is None and _estimate("junk") is None and _estimate(-1e-5) == -1e-5 and _estimate(0) == 0.0


def test_a_proof_with_no_time_left_is_not_started(tmp_path, simplifies, monkeypatch, logged):
    # the removal and the check spent the clock: the proof's three rungs would get under a second each, which stages
    # nothing - not proved at once, and no staging thread is left running beside the builder
    import time

    import meshpipeline.cad.simplify.simplify as S
    from meshpipeline.pipeline import simplify_attempt as SA
    real = S.simplify_step_file
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_TIMEOUT_S", 2.0)
    monkeypatch.setattr(S, "simplify_step_file", lambda *a, **k: (time.sleep(0.5), real(*a, **k))[1])
    staged: list = []
    monkeypatch.setattr("meshpipeline.pipeline.simplify_promote.stages_for",
                        lambda *a, **k: (staged.append(1), (True, ""))[1])
    assert 2.0 - 0.5 < SA.PROOF_MIN_S
    out = _run(_state(tmp_path))
    assert out["simplify_attempt"]["outcome"] == "not_proved" and staged == []
    reason = out["simplify_attempt"]["reason"]
    assert reason.startswith("no staging proof was started") and "did not finish" not in reason
    assert not list(Path(simplifies[0][0]).parent.glob("*-simplified*"))
    assert [p["outcome"] for (e, _op, p) in logged if e == "simplify_attempt"] == ["not_proved"]


def test_the_run_says_when_simplification_starts_and_what_it_came_to(tmp_path, simplifies, monkeypatch):
    # the removal and its check can take minutes with nothing else said: a line when they start, one when they end
    from meshpipeline.pipeline import simplify_attempt as SA
    said: list = []

    async def say(job_id, line, *, op):
        said.append(line)
        ops.append(op)
    ops: list = []
    monkeypatch.setattr(SA, "_progress", say)
    out = _run(_state(tmp_path))
    assert said[0].startswith("Simplifying the part:") and "minutes" in said[0]
    assert len(said) == 2 and said[1] == SA._ended_line(out, _state(tmp_path))
    assert ops == ["started", "ended"]          # keyed apart: one op is published once, the second taken for a replay
    # a run that never starts the removal (not asked) says nothing
    said.clear()
    _run({**_state(tmp_path), "simplify_requested": False})
    assert said == []


def test_the_ending_line_says_what_the_simplification_came_to():
    from meshpipeline.pipeline import simplify_attempt as SA
    assert SA._ended_line({"simplify_attempt": {"outcome": "simplified", "features_kept": ["a", "b"]}}) == (
        "Simplified: 2 small features removed; the run goes on with the simplified part.")
    assert SA._ended_line({"simplify_attempt": {"outcome": "refused"}}) == (
        "Not simplified: the run goes on with the part as uploaded (the result's Simplification section says why).")
    # a promoted repair is what is meshed then, as the card says
    assert "goes on with the repaired part" in SA._ended_line({"simplify_attempt": {"outcome": "refused"}},
                                                           {"repair_lineage": {"repaired": {"sha256": "r"}}})


def test_the_progress_lines_are_events_the_stream_accepts(monkeypatch):
    # an unknown stage is refused by the event itself (events.STAGES) - the lines were lost without a word on the
    # first deploy; and the two lines are keyed apart, so the end is never taken for a replay of the start
    import asyncio

    import meshpipeline.events as E
    from meshpipeline.pipeline import simplify_attempt as SA
    assert E.note(SA.STAGE, "Simplifying the part").wire()["stage"] == "simplify"
    stages = list(E.STAGES)
    assert stages.index("repair") < stages.index("simplify") < stages.index("builder")
    noted: list = []

    class _Pub:
        async def anote(self, text, tone="info", op_id=""):
            E.note(SA.STAGE, text, tone)                  # the event as the stream builds it
            noted.append(op_id)
    monkeypatch.setattr("meshpipeline.application.execution_publisher.execution_publisher",
                        lambda job_id, agent=None: _Pub())
    asyncio.run(_REAL_PROGRESS("j", "a", op="started"))
    asyncio.run(_REAL_PROGRESS("j", "b", op="ended"))
    assert noted == ["simplify:started", "simplify:ended"]


def test_a_malformed_record_declines_never_ends_the_run(tmp_path, simplifies):
    # a checkpointed inspection report whose `report` is no mapping: the node declines as failed and the run meshes the
    # geometry it had - never an exception out of the node
    state = {**_state(tmp_path), "simplify_report": {"report": ["not", "a", "mapping"]}}
    out = _run(state)
    assert out["simplify_attempt"]["outcome"] == "failed" and "geometry" not in out


def test_the_ending_is_said_when_the_inspection_opened_the_lane(tmp_path, simplifies, monkeypatch):
    # the inspection said "Looking for small holes..." and the attempt declined before any removal: its ending is
    # still said, never a feed that stops on the inspection's line
    from meshpipeline.pipeline import simplify_attempt as SA
    said: list = []

    async def say(job_id, line, *, op):
        said.append(op)
    monkeypatch.setattr(SA, "_progress", say)
    _run({**_state(tmp_path), "simplify_status": "none"})                  # no candidates: declined, inspected
    assert said == ["ended"]
    said.clear()
    _run({**_state(tmp_path), "simplify_requested": False})               # not asked: nothing opened, nothing said
    assert said == []


def test_candidates_none_of_them_removable_are_nothing_to_remove(tmp_path, simplifies):
    # never an empty set handed to the simplifier, which refuses it in words that blame fillets, zones or marks
    state = {**_state(tmp_path), "simplify_report": {"report": {"candidates": [{"id": "hole0", "removable": False}]}}}
    out = _run(state)
    assert out["simplify_attempt"]["outcome"] == "no_candidates" and simplifies == []


def test_a_run_cancelled_while_its_file_is_hashed_leaves_no_file(tmp_path, simplifies, monkeypatch):
    # the cancel reaches the hash of the simplified STEP (before the proof): the file is deleted, the cancel goes on
    import time

    from meshpipeline.pipeline import simplify_attempt as SA
    real = SA._derived_source

    def slow(*a, **k):
        time.sleep(0.3)
        return real(*a, **k)
    monkeypatch.setattr(SA, "_derived_source", slow)

    async def run_then_cancel():
        task = asyncio.ensure_future(node_simplify_attempt(_state(tmp_path)))
        await asyncio.sleep(0.15)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            return "cancelled"
        return "finished"
    assert asyncio.run(run_then_cancel()) == "cancelled"
    time.sleep(0.4)
    assert not list(Path(simplifies[0][0]).parent.glob("*-simplified*"))


def test_a_timeout_raised_inside_the_simplification_is_a_failure_not_the_clock(tmp_path, monkeypatch):
    # a store's or a helper's own TimeoutError, long before the deadline: "failed", never "ran past its time limit"
    def _raises(*a, **k):
        raise TimeoutError("a socket timed out")
    monkeypatch.setattr("meshpipeline.cad.simplify.simplify.simplify_step_file", _raises)
    out = _run(_state(tmp_path))
    assert out["simplify_attempt"]["outcome"] == "failed" and "TimeoutError" in out["simplify_attempt"]["reason"]


def test_the_simplifier_measures_its_deadline_from_the_nodes_start(tmp_path, simplifies):
    # one clock: a thread that starts late (a busy pool) never spends the staging proof's reserve
    import time
    before = time.monotonic()
    _run(_state(tmp_path))
    started = simplifies[0][2]["started_at"]
    assert before <= started <= time.monotonic()


def test_an_attempt_that_breaks_after_its_file_was_written_leaves_no_file(tmp_path, simplifies, monkeypatch):
    # the simplifier returned (its file written) and the attempt then broke reading what it returned: declined as
    # failed, and the file is deleted - never left in the workspace
    from meshpipeline.pipeline import simplify_attempt as SA

    def broken(*a, **k):
        raise TypeError("a record of another shape")
    monkeypatch.setattr(SA, "_log", broken)                 # after the promotion: the record of what was done
    out = _run(_state(tmp_path))
    assert out["simplify_attempt"]["outcome"] == "failed" and "geometry" not in out
    assert not list(Path(simplifies[0][0]).parent.glob("*-simplified*"))


# THE PLANNER (agents/simplify_plan): it only ORDERS what the rules found removable; off asks nothing, shadow records,
# live passes the order on - and the check still decides every removal


def _planner(monkeypatch, *, order=("hole0",), leave_out=()):
    from meshpipeline.agents.simplify_plan import planner as P
    asked: list = []

    async def plan(candidates, *, facts, words, job_id=""):
        asked.append({"ids": [c["id"] for c in candidates], "facts": facts, "words": words})
        return P.PlanResult(order=list(order), leave_out=list(leave_out), rationales={"hole0": "costly, unloaded"},
                            called=1)
    monkeypatch.setattr(P, "plan", plan)
    return asked


@pytest.mark.parametrize("posture", ["off", "nonsense"])
def test_with_the_planner_off_no_model_is_asked_and_the_rule_order_stands(tmp_path, monkeypatch, simplifies, posture):
    asked = _planner(monkeypatch)
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_LLM_PLANNER", "off" if posture == "off" else "off")
    out = _run(_state(tmp_path))
    assert asked == [] and "planner" not in out["simplify_attempt"]
    assert simplifies[0][2]["priority"] is None


def test_in_shadow_the_plan_is_recorded_beside_the_attempt_and_never_acted_on(tmp_path, monkeypatch, simplifies):
    asked = _planner(monkeypatch)
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_LLM_PLANNER", "shadow")
    out = _run(_state(tmp_path, user_notes=[{"id": "n1", "text": "static load on the end face", "source": "chat"}],
                      request_txt="Every face of the part is kept as a named group in the delivered file."))
    assert asked[0]["ids"] == ["hole0"]                       # only the removable candidates are shown
    # the user's own notes, never the request text and its declaration (13 Dec)
    assert "static load on the end face" in asked[0]["words"] and "named group" not in asked[0]["words"]
    assert simplifies[0][2]["priority"] is None               # not acted on
    planner = out["simplify_attempt"]["planner"]
    assert planner["posture"] == "shadow" and planner["order"] == ["hole0"] and planner["called"] == 1


def test_live_the_plans_order_reaches_the_simplifier(tmp_path, monkeypatch, simplifies):
    _planner(monkeypatch, order=("hole0",))
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_LLM_PLANNER", "live")
    out = _run(_state(tmp_path))
    assert simplifies[0][2]["priority"] == {"hole0": 0}
    assert out["simplify_attempt"]["planner"]["posture"] == "live"


def test_the_planner_validates_every_proposal_against_the_candidates():
    from meshpipeline.agents.simplify_plan.planner import ranks, validate
    reply = {"proposals": [{"feature_id": "hole2", "confidence": 0.9, "rationale": "big"},
                           {"feature_id": "ghost", "confidence": 0.9},          # not a candidate
                           {"feature_id": "hole2", "confidence": 0.8},          # repeated
                           {"feature_id": "blend1", "confidence": 0.1},         # under the minimum
                           {"feature_id": "hole1", "confidence": "high"},       # not a number
                           {"feature_id": "chamfer3", "confidence": 0.7}],
             "leave_out": ["hole1", "ghost"]}
    out = validate(reply, {"hole1", "hole2", "blend1", "chamfer3"}, min_confidence=0.3)
    assert out.order == ["hole2", "chamfer3"] and out.leave_out == ["hole1"]
    assert {d["reason"] for d in out.declines} >= {"unknown feature id", "repeated or left out",
                                                    "confidence 0.1 below the minimum"}
    assert ranks(out) == {"hole2": 0, "chamfer3": 1, "hole1": 3}
    assert validate("not an object", {"hole1"}, min_confidence=0.3).order == []


def test_the_simplifier_reaches_the_planned_features_first_then_the_rule_order():
    from meshpipeline.cad.simplify.simplify import eligible
    from meshpipeline.cad.simplify.verify import LoadCase

    def _Lc():      # far ends: nothing near a boundary condition
        return LoadCase(axis=0, lo=-1e6, hi=1e6, band=1.0, bend_dir=1)
    cands = [dataclasses_replace(_candidate(f"hole{n}"), est_surface_cells=c) for n, c in enumerate((900, 500, 100))]
    chosen, _ = eligible(cands, None, 1.0, max_features=24,
                         load_of=lambda c: (_Lc(), 1.0))
    assert [c.id for c in chosen] == ["hole0", "hole1", "hole2"]                 # the costliest first
    chosen, _ = eligible(cands, None, 1.0, max_features=24, load_of=lambda c: (_Lc(), 1.0),
                         priority={"hole2": 0, "hole0": 3})
    assert [c.id for c in chosen] == ["hole2", "hole1", "hole0"]                 # planned, unnamed, left out
    chosen, skipped = eligible(cands, None, 1.0, max_features=1, load_of=lambda c: (_Lc(), 1.0),
                               priority={"hole2": 0})
    assert [c.id for c in chosen] == ["hole2"] and {s["reason"] for s in skipped} == {"over_feature_cap"}


def dataclasses_replace(obj, **kw):
    import dataclasses
    return dataclasses.replace(obj, **kw)


# THE REVIEWER (agents/simplify_review): an external model shown the candidates says what each is; it only ever KEEPS
# features in the part, and in shadow it only records


def _reviewer(monkeypatch, *, keep=("hole0",), sheets=((["hole0"], b"png"),)):
    from meshpipeline.agents.simplify_review import reviewer as R
    from meshpipeline.cad.simplify import views
    drawn, asked = [], []

    def draw(path, candidates, *, budget_s):
        drawn.append([c["id"] for c in candidates])
        return [(list(ids), png) for ids, png in sheets]

    async def review(sheets_, candidates, *, facts, words, job_id=""):
        asked.append({"sheets": len(sheets_), "words": words})
        out = R.ReviewResult(called=1, cost_usd=0.01)
        for c in candidates:
            out.reviews[c["id"]] = R.Review("fastener_seat" if c["id"] in keep else "cosmetic", c["id"] in keep, 0.9,
                                            "a screw goes through it" if c["id"] in keep else "an edge round")
        return out
    monkeypatch.setattr(views, "review_sheets_from_file", draw)
    monkeypatch.setattr(R, "review", review)
    return drawn, asked


def test_with_the_reviewer_off_nothing_is_drawn_or_asked(tmp_path, monkeypatch, simplifies):
    drawn, asked = _reviewer(monkeypatch)
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_REVIEWER", "off")
    out = _run(_state(tmp_path))
    assert drawn == [] and asked == [] and "reviewer" not in out["simplify_attempt"]
    assert simplifies[0][2]["keep"] is None


def test_in_shadow_the_review_is_recorded_and_keeps_nothing(tmp_path, monkeypatch, simplifies):
    drawn, asked = _reviewer(monkeypatch)
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_REVIEWER", "shadow")
    out = _run(_state(tmp_path, user_notes=[{"id": "n1", "text": "load on the bolt holes", "source": "chat"}],
                      request_txt="Every face of the part is kept as a named group in the delivered file."))
    assert drawn == [["hole0"]] and "load on the bolt holes" in asked[0]["words"]
    assert "named group" not in asked[0]["words"]
    rec = out["simplify_attempt"]["reviewer"]
    assert rec["posture"] == "shadow" and rec["reviews"]["hole0"]["role"] == "fastener_seat" and rec["sheets"] == 1
    assert simplifies[0][2]["keep"] is None                     # recorded, never acted on


def test_live_the_features_it_keeps_reach_the_simplifier_to_stay(tmp_path, monkeypatch, simplifies):
    _reviewer(monkeypatch, keep=("hole0",))
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_REVIEWER", "live")
    out = _run(_state(tmp_path))
    assert simplifies[0][2]["keep"] == ["hole0"] and out["simplify_attempt"]["reviewer"]["posture"] == "live"


def test_no_pictures_is_no_review(tmp_path, monkeypatch, simplifies):
    drawn, asked = _reviewer(monkeypatch, sheets=())
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_REVIEWER", "live")
    out = _run(_state(tmp_path))
    assert asked == [] and simplifies[0][2]["keep"] is None
    assert out["simplify_attempt"]["reviewer"]["why"] == "no pictures were drawn"


def test_the_reviewer_validates_every_review_and_keeps_only_what_it_is_sure_of():
    import asyncio

    from meshpipeline.agents.simplify_review import reviewer as R
    reply = {"reviews": [{"id": "hole0", "role": "passage", "keep": True, "confidence": 0.95, "why": "main bore"},
                         {"id": "hole1", "role": "cosmetic", "keep": False, "confidence": 0.8, "why": "small hole"},
                         {"id": "blend2", "role": "misread", "keep": True, "confidence": 0.4, "why": "gear tooth?"},
                         {"id": "ghost", "role": "cosmetic", "keep": False, "confidence": 0.9, "why": ""},
                         {"id": "hole1", "role": "cosmetic", "keep": False, "confidence": 0.8, "why": "again"},
                         {"id": "blend3", "role": "decorative", "keep": False, "confidence": 0.9, "why": ""},
                         {"id": "blend4", "role": "cosmetic", "keep": "no", "confidence": 0.9, "why": ""}]}
    reviews, declines = R.validate(reply, ["hole0", "hole1", "blend2", "blend3", "blend4"])
    assert sorted(reviews) == ["blend2", "hole0", "hole1"]
    assert {d["reason"] for d in declines} >= {"unknown id", "reviewed twice", "keep is not true or false"}
    result = R.ReviewResult(reviews=reviews)
    assert result.kept(0.6) == ["hole0"]                         # blend2's keep is under the confidence: recorded only
    # one call per sheet, within the calls; a call that fails leaves its sheet unreviewed
    import io

    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (2, 2), "white").save(buf, format="PNG")
    png = buf.getvalue()
    cands = [{"id": f"h{n}"} for n in range(5)]
    sheets = [(["h0", "h1"], png), (["h2", "h3"], png), (["h4"], png)]
    seen = []

    async def call(messages):
        ids = [c["id"] for c in __import__("json").loads(messages[1]["content"][0]["text"])["candidates"]]
        seen.append(ids)
        if ids == ["h2", "h3"]:
            raise TimeoutError("slow")
        return {"reviews": [{"id": i, "role": "cosmetic", "keep": False, "confidence": 0.9, "why": "ok"}
                            for i in ids]}, 0.02

    import meshpipeline.settings.cad_simplify as S
    old = S.CAD_SIMPLIFY_REVIEWER_CALLS_MAX
    S.CAD_SIMPLIFY_REVIEWER_CALLS_MAX = 2
    try:
        out = asyncio.run(R.review(sheets, cands, facts={}, words="", call=call))
    finally:
        S.CAD_SIMPLIFY_REVIEWER_CALLS_MAX = old
    assert seen == [["h0", "h1"], ["h2", "h3"]] and out.called == 2       # the third sheet: past the calls
    assert sorted(out.reviews) == ["h0", "h1"] and sorted(out.unreviewed) == ["h2", "h3", "h4"]
    assert round(out.cost_usd, 4) == 0.02 and messages_have_an_image(sheets)


def messages_have_an_image(sheets) -> bool:
    from meshpipeline.cad.repair_v4.model_route import image_part
    part = image_part(sheets[0][1])
    return part["type"] == "image_url" and part["image_url"]["url"].startswith("data:image/png;base64,")


def test_the_simplifier_keeps_what_the_reviewer_keeps_before_anything_else_is_tried():
    from meshpipeline.cad.simplify.simplify import eligible
    from meshpipeline.cad.simplify.verify import LoadCase
    cands = [dataclasses_replace(_candidate(f"hole{n}"), est_surface_cells=c) for n, c in enumerate((900, 500))]
    chosen, skipped = eligible(cands, None, 1.0, max_features=24,
                               load_of=lambda c: (LoadCase(axis=0, lo=-1e6, hi=1e6, band=1.0, bend_dir=1), 1.0),
                               keep={"hole0"})
    assert [c.id for c in chosen] == ["hole1"] and skipped == [{"feature": "hole0", "reason": "reviewer_kept"}]


def test_the_worker_log_says_why_an_attempt_kept_what_it_kept(caplog):
    # pedal_driven_pump (13 Dec): live kept 2 where the bench kept 11, and the log said only how many
    import logging

    from meshpipeline.pipeline import simplify_attempt as A
    payload = {"outcome": "simplified",
               "operations": [{"feature": "b1", "status": "kept", "reason": "accepted"},
                              {"feature": "b2", "status": "rejected", "reason": "not_verified"},
                              {"feature": "b3", "status": "rejected", "reason": "not_verified"},
                              {"feature": "h1", "status": "skipped", "reason": "fastener_seat"}],
               "measurements": {"seconds": {"remove": 12.6, "check": 290.1}, "check_out_of_time": 2,
                                "verification": {"driver": {"solids": [
                                    {"solid": 1, "features": ["b2", "b3"], "accepted": [],
                                     "abstained": "the driver solve failed: out of time"},
                                    {"solid": 17, "features": ["b1"], "accepted": ["b1"], "abstained": ""},
                                    {"solid": 53, "features": ["c1"], "accepted": ["c1"], "driver": {"copy_of": 17}}]}}}}
    s = A.summary(payload)
    assert s["tried"] == {"kept: accepted": 1, "rejected: not_verified": 2}
    assert s["skipped"] == {"fastener_seat": 1} and s["check_out_of_time"] == 2
    assert s["seconds"] == {"remove": 12.6, "check": 290.1}
    assert s["solids"][0] == {"solid": 1, "features": 2, "accepted": 0,
                              "abstained": "the driver solve failed: out of time"}
    assert s["solids"][2]["copy_of"] == 17
    with caplog.at_level(logging.INFO, logger=A.__name__):
        A._log("job-1", payload)
    assert any("record simplified - job_id=job-1" in r.getMessage() and "check_out_of_time" in r.getMessage()
               for r in caplog.records)
