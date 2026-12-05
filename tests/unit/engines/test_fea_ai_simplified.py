"""AI-fea-10: a simplified part gets the AI's judgement on the part as uploaded, carried by faces."""
from __future__ import annotations

import asyncio
import json

import numpy as np
import pytest

from meshpipeline.engines import fea_ai_simplified as FAS


def _place(kind: str, area: float, at: tuple[float, float, float]) -> tuple[str, float, np.ndarray]:
    return kind, area, np.asarray(at, dtype=float)


ORIG = {
    "Face_1": _place("plane", 1.0e-2, (0.0, 0.0, 0.0)),
    "Face_2": _place("torus", 2.0e-4, (0.05, 0.0, 0.0)),    # a fillet that stays
    "Face_3": _place("cylinder", 1.0e-4, (0.0, 0.05, 0.0)),  # a hole that is removed
    "Face_4": _place("plane", 4.0e-3, (0.0, 0.0, 0.08)),     # pierced by the hole: its area changes
}
SIMP = {
    "Face_1": _place("plane", 1.0e-2, (0.0, 0.0, 0.0)),
    "Face_2": _place("plane", 4.4e-3, (0.0, 0.0, 0.08)),
    "Face_3": _place("torus", 2.0e-4, (0.05, 0.0, 0.0)),
}


def test_faces_match_by_kind_area_and_centre():
    got = FAS.match_faces(ORIG, SIMP, diag_m=0.2)
    assert got == {"Face_1": "Face_1", "Face_2": "Face_3"}


def test_two_originals_on_one_face_map_neither():
    twins = {"A": _place("plane", 1.0e-2, (0.0, 0.0, 0.0)), "B": _place("plane", 1.0e-2, (0.0, 0.0, 0.0001))}
    assert FAS.match_faces(twins, {"X": _place("plane", 1.0e-2, (0.0, 0.0, 0.0))}, diag_m=0.2) == {}


def test_zone_ids_carry_onto_the_zone_with_the_same_faces():
    orig = [{"id": "H1", "kind": "fillet", "faces": ["Face_2"]}, {"id": "H2", "kind": "hole", "faces": ["Face_3"]},
            {"id": "W1", "kind": "wall", "faces": ["Face_1", "Face_4"]}]
    simp = [{"id": "H1", "kind": "fillet", "faces": ["Face_3"]}, {"id": "W1", "kind": "wall", "faces": ["Face_1", "Face_2"]}]
    ids = FAS.id_map(orig, simp, {"Face_1": "Face_1", "Face_2": "Face_3"})
    # the fillet carries (renumbered faces), the removed hole and the wall whose face changed do not
    assert ids == {"H1": "H1"}


def test_a_kind_that_differs_does_not_carry():
    ids = FAS.id_map([{"id": "H1", "kind": "fillet", "faces": ["F"]}], [{"id": "H7", "kind": "hole", "faces": ["G"]}],
                     {"F": "G"})
    assert ids == {}


def test_the_answer_moves_its_ids_and_drops_removed_features():
    answer = json.dumps({"analysis": "static", "words": ["w"],
                         "zones": [{"id": "H3", "priority": "refine", "reason": "fillet"},
                                   {"id": "H9", "priority": "refine", "reason": "hole"}],
                         "features": [{"id": "M2", "action": "keep", "reason": "r"}]})
    args, info = FAS.carry(answer, {"H3": "H1", "M2": "M1"})
    got = json.loads(args)
    assert [z["id"] for z in got["zones"]] == ["H1"]
    assert got["features"][0]["id"] == "M1"
    assert info == {"carried": 2, "dropped": ["H9"], "unsaid": 0}
    assert got["analysis"] == "static" and got["words"] == ["w"]


def test_the_answers_own_words_never_name_an_id_that_moved_or_did_not_carry():
    # "refine H9" names a hole that was removed; "H3" is H1 on the simplified part: those sentences are left out
    answer = json.dumps({"analysis": "static", "matters": "The fillet H3 carries the load.",
                         "words": ["Refined H3 and H9 for the stress there.", "Kept the standard sizes elsewhere.",
                                   "M2 kept as you asked.", "H30 is a wall."],
                         "zones": [{"id": "H3", "priority": "refine", "reason": "fillet"},
                                   {"id": "H9", "priority": "refine", "reason": "hole"}],
                         "features": [{"id": "M2", "action": "keep", "reason": "r"}]})
    args, info = FAS.carry(answer, {"H3": "H1", "M2": "M2", "H30": "H30"})
    got = json.loads(args)
    # M2 kept its id, and H30 is not H3: both still said
    assert got["words"] == ["Kept the standard sizes elsewhere.", "M2 kept as you asked.", "H30 is a wall."]
    assert got["matters"] == "" and info["unsaid"] == 2


def test_an_id_the_words_name_that_no_row_lists_is_stale_when_it_did_not_keep_its_name():
    # "Z4 is the critical bolt hole" with no row for Z4: removed (or renumbered) on the simplified part, the sentence
    # would name another zone - the upload's own ids (`known`) make it stale, row or no row
    answer = json.dumps({"analysis": "static", "matters": "Z4 is the critical bolt hole.",
                         "words": ["Refined Z2.", "Z4 matters most.", "Z1 is a wall."],
                         "zones": [{"id": "Z2", "priority": "refine", "reason": "r"}], "features": []})
    args, info = FAS.carry(answer, {"Z2": "Z2", "Z1": "Z1"}, known=["Z1", "Z2", "Z4"])
    got = json.loads(args)
    assert got["words"] == ["Refined Z2.", "Z1 is a wall."] and got["matters"] == "" and info["unsaid"] == 2


def test_an_answer_that_is_not_an_object_is_none():
    assert FAS.carry("not json", {})[0] is None
    assert FAS.carry("[1, 2]", {})[0] is None


def test_a_run_that_was_not_simplified_asks_nothing():
    got = asyncio.run(FAS.decision({}, {"bodies": 1}, None, diag_m=0.1, asked=None, job_id="j"))
    assert got is None


def test_no_original_on_this_worker_is_none(tmp_path):
    state = {"simplify_lineage": {"replaced_geometry": None}}
    assert asyncio.run(FAS.decision(state, {"bodies": 1}, None, diag_m=0.1, asked=None, job_id="j")) is None


def test_an_inch_original_is_staged_at_the_runs_own_factor(tmp_path, monkeypatch):
    """The reader applies the file's inches, so the original is staged at 0.001 as the run stages it, not 0.0254."""
    from tests._geometry_support import materialized

    from meshpipeline.contracts.geometry_units import LengthUnit
    from meshpipeline.engines import fea_plan_options as PO

    orig = materialized(tmp_path, unit=LengthUnit.inch, filename="part.step")
    monkeypatch.setattr("meshpipeline.cad.unit_evidence.parser_applied_unit", lambda p: LengthUnit.inch)
    seen = []

    class Stop(Exception):
        pass

    def _stage(src, ws, *, to_metres):
        seen.append(to_metres)
        raise Stop

    monkeypatch.setattr(PO, "stage_file", _stage)
    try:
        FAS._measure_original({"simplify_lineage": {"replaced_geometry": orig.to_state()}})
    except Stop:
        pass
    assert seen == [0.001]


def test_the_carried_answer_holds_on_the_simplified_brief():
    """engines/fea_ai checks the carried answer on the simplified part's own brief, as it checks the plan step's."""
    from meshpipeline.engines import fea_ai as FA

    brief = {"zones": [{"id": "H1"}, {"id": "H2"}], "micro_details": []}
    args, _ = FAS.carry(json.dumps({"analysis": "static", "words": [],
                                    "zones": [{"id": "H5", "priority": "refine", "reason": "r"},
                                              {"id": "H6", "priority": "coarser", "reason": "r"}]}),
                        {"H5": "H2"})
    decided, problems = FA.validate(args, brief)
    assert decided is not None and decided["zones"] == {"H2": {"priority": "refine", "reason": "r"}}
    assert problems == []


def test_the_citation_names_the_rule_and_what_dropped():
    c = FAS.cite({"key": "k", "carried": 19, "dropped": ["H4", "H5"], "faces_matched": 34})
    assert c["rule"] == "AI-fea-10" and c["inputs"]["dropped"] == ["H4", "H5"]
    assert "2 on removed or changed features" in c["words"]


def _measure_with(monkeypatch, fn):
    """The child's contract in process (FAS._measure_bounded): `fn(state)`'s answer, TimeoutError past the bound."""
    import concurrent.futures as cf

    def bounded(state, timeout_s):
        pool = cf.ThreadPoolExecutor(1)
        try:
            return pool.submit(fn, state).result(timeout=timeout_s)
        except cf.TimeoutError:
            raise TimeoutError from None
        finally:
            pool.shutdown(wait=False)
    monkeypatch.setattr(FAS, "_measure_bounded", bounded)


def test_with_the_ai_step_off_the_upload_is_not_measured_again(monkeypatch):
    from meshpipeline.engines import fea_ai as FA
    monkeypatch.setattr(FA, "FEA_AI", False)
    measured = []
    _measure_with(monkeypatch, lambda state: measured.append(1))
    state = {"simplify_lineage": {"replaced_geometry": {"ref": {}}}}
    assert asyncio.run(FAS.decision(state, {"bodies": 1}, None, diag_m=0.1, asked=None, job_id="j")) is None
    assert measured == []


def _ai_on(monkeypatch):
    from meshpipeline.engines import fea_ai as FA
    from meshpipeline.engines import fea_driver as FD
    monkeypatch.setattr(FA, "FEA_AI", True)
    monkeypatch.setattr(FD, "ai_wait_s", lambda run: 300.0)
    return {"simplify_lineage": {"replaced_geometry": {"ref": {}}}}


def test_a_slow_measure_of_the_upload_falls_back_within_its_bound(monkeypatch):
    import time
    state = _ai_on(monkeypatch)
    monkeypatch.setattr(FAS, "MEASURE_ORIGINAL_S", 0.05)
    _measure_with(monkeypatch, lambda state: time.sleep(0.5))

    async def _timed():
        t0 = time.monotonic()
        got = await FAS.decision(state, {"bodies": 1}, None, diag_m=0.1, asked=None, job_id="j")
        return got, time.monotonic() - t0
    got, took = asyncio.run(_timed())
    assert got is None and took < 0.45   # the run went on before the measure finished


def test_the_bound_is_never_past_what_the_ai_step_may_wait(monkeypatch):
    from meshpipeline.engines import fea_driver as FD
    state = _ai_on(monkeypatch)
    monkeypatch.setattr(FD, "ai_wait_s", lambda run: 0.0)
    called = []
    _measure_with(monkeypatch, lambda state: called.append(1) or None)
    assert asyncio.run(FAS.decision(state, {"bodies": 1}, None, diag_m=0.1, asked=None, job_id="j")) is None
    assert called == []


@pytest.mark.parametrize("stale", ["fenced", "publish"])
def test_a_fenced_worker_stops_and_never_falls_back(monkeypatch, stale):
    from meshpipeline.contracts.event_stream import StaleExecutionPublish
    from meshpipeline.contracts.execution_guard import StaleWorkerFenced
    state = _ai_on(monkeypatch)
    exc = StaleWorkerFenced("fea ai decision", "j", 2) if stale == "fenced" else StaleExecutionPublish("stale")

    def _raise(state):
        raise exc
    _measure_with(monkeypatch, _raise)
    with pytest.raises(type(exc)):
        asyncio.run(FAS.decision(state, {"bodies": 1}, None, diag_m=0.1, asked=None, job_id="j"))


def test_any_other_failure_still_falls_back(monkeypatch):
    state = _ai_on(monkeypatch)

    def _raise(state):
        raise RuntimeError("kernel")
    _measure_with(monkeypatch, _raise)
    assert asyncio.run(FAS.decision(state, {"bodies": 1}, None, diag_m=0.1, asked=None, job_id="j")) is None


def test_the_carry_keeps_to_the_runs_one_ai_clock_which_starts_after_the_upload_is_measured(monkeypatch):
    # the carry and the AI question it falls back to share one clock - what a model is waited for here, the fallback
    # does not get - but measuring the upload is not the model: it has its own bound and starts no clock
    import time

    from meshpipeline.engines import fea_ai as FA
    from meshpipeline.engines import fea_driver as FD
    state = _ai_on(monkeypatch)
    monkeypatch.setattr(FD, "ai_wait_s", lambda run: 0.0)
    called = []
    _measure_with(monkeypatch, lambda state: called.append(1) or None)
    assert asyncio.run(FAS.decision(state, {"bodies": 1}, None, diag_m=0.1, asked=None, job_id="j")) is None
    assert called == []                     # no time for the AI step at all: the upload is not measured
    # a measure that overruns its own bound gives up there, and leaves the clock unstarted for the run's AI step
    monkeypatch.setattr(FD, "ai_wait_s", lambda run: 600.0)
    monkeypatch.setattr(FAS, "MEASURE_ORIGINAL_S", 0.05)
    _measure_with(monkeypatch, lambda state: time.sleep(0.5))
    clock: dict = {}

    async def _timed():
        t0 = time.monotonic()
        got = await FAS.decision(state, {"bodies": 1}, None, diag_m=0.1, asked=None, job_id="j", clock=clock)
        return got, time.monotonic() - t0
    got, took = asyncio.run(_timed())
    assert got is None and took < 0.45 and clock == {}
    # measured: the clock starts then, and the model is given the whole wait, not what the measure left of it
    monkeypatch.setattr(FAS, "MEASURE_ORIGINAL_S", 60.0)
    _measure_with(monkeypatch, lambda state: (time.sleep(0.2), ({"bodies": 1}, {}, 0.1))[1])
    monkeypatch.setattr(FD, "plan_step_ai", lambda state: None)
    waits = []

    async def _decide(*a, wait_s, **k):
        waits.append(wait_s)
        return {"status": "failed"}
    monkeypatch.setattr(FA, "decide", _decide)
    assert asyncio.run(FAS.decision(state, {"bodies": 1}, None, diag_m=0.1, asked=None, job_id="j", clock=clock)) is None
    assert "until" in clock and waits and waits[0] > 599.0


def test_a_simplified_plan_made_without_the_carry_says_so():
    from meshpipeline.engines import fea_ai as FA
    used = {"status": "used", "decision": {"matters": "the bore"}, "not_carried": True}
    assert FA.NOT_CARRIED_WORDS in FA.words(used)
    assert FA.words({"status": "no_time", "note": "no time", "not_carried": True}) == ["no time", FA.NOT_CARRIED_WORDS]
    assert FA.NOT_CARRIED_WORDS not in FA.words({"status": "used", "decision": {"matters": "the bore"}})


def test_the_driver_says_not_carried_for_a_refused_carry_and_never_with_the_ai_off():
    # a carried answer this part's brief refused makes decide() ask again: that is not carried either; with the AI step
    # off there was nothing to carry
    import inspect

    from meshpipeline.engines import fea_driver as FD
    body = inspect.getsource(FD)
    at = body.index('ai["not_carried"] = True')
    gate = body[body.rindex("if (simplified_here", 0, at):at]
    assert 'ai.get("status") != "off"' in gate and 'not (carried and ai.get("source") == "plan step")' in gate
    # nor on an assembly, which the carry never takes on (FAS.decision gives up on bodies > 1 before any try)
    assert 'int(record.get("bodies") or 1) <= 1' in gate
    # nor when the upload had no answer to carry: the plan step saved none and the upload's AI step answered nothing
    assert '(planned_answer or ai_clock.get("answered") or carried)' in gate
    assert "planned_answer = bool(kept_ai)" in body
    import meshpipeline.engines.fea_ai_simplified as FAS
    assert 'clock["answered"] = True' in inspect.getsource(FAS.decision)
    # and both the carry and this line are of the part being meshed: never after a resume fetched the upload again
    assert "simplified_here = simplified_part_in_use(state or {})" in body
    assert "    if simplified_here:\n        from meshpipeline.engines import fea_ai_simplified as FAS" in body


def test_the_upload_is_measured_in_a_child_that_its_bound_stops():
    # a new interpreter cannot even start in a hundredth of a second: the bound is reached, the child is killed and
    # the run is told so at once - nothing goes on measuring beside it
    import time
    t0 = time.monotonic()
    with pytest.raises(TimeoutError):
        FAS._measure_bounded({"simplify_lineage": {"replaced_geometry": {"ref": {}}}}, 0.01)
    assert time.monotonic() - t0 < 5.0


def test_what_the_child_measures_of_a_real_upload_comes_back_whole_through_json(tmp_path):
    # a real STEP measured as the child measures it: the record, every face's place and the diagonal are plain JSON,
    # and the places read back as the in-process face_places gives them
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    from tests import fea_fixtures as fx
    from tests._geometry_support import interpretation_ref, source_ref

    from meshpipeline.contracts.geometry_source import MaterializedGeometry
    step = tmp_path / "part.step"
    w = STEPControl_Writer()
    w.Transfer(fx.plate_with_hole(), STEPControl_AsIs)
    assert w.Write(str(step)) == IFSelect_RetDone
    ref = source_ref(local_file=step, tmp_path=None, filename="part.step")
    orig = MaterializedGeometry(ref=ref, interpretation=interpretation_ref(geometry_source_id=ref.source_id),
                                local_path=step)
    got = FAS.measure_original_child({"replaced_geometry": orig.to_state()})
    assert got is not None and json.loads(json.dumps(got)) == got
    assert got["diag"] > 0 and got["places"] and got["record"].get("faces")
    record, surface, diag = FAS._measure_original({"simplify_lineage": {"replaced_geometry": orig.to_state()}})
    mine = FAS.face_places(record, surface)
    assert set(got["places"]) == set(mine)
    name = next(iter(mine))
    assert got["places"][name][1] == pytest.approx(mine[name][1])
    # and through the real child process, end to end
    rec, places, d = FAS._measure_bounded({"simplify_lineage": {"replaced_geometry": orig.to_state()}}, 120.0)
    assert set(places) == set(mine) and d == pytest.approx(diag) and rec.get("faces")
    assert places[name][2] == pytest.approx(mine[name][2])
