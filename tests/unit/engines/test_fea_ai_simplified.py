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
    assert info == {"carried": 2, "dropped": ["H9"]}
    assert got["analysis"] == "static" and got["words"] == ["w"]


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


def test_with_the_ai_step_off_the_upload_is_not_measured_again(monkeypatch):
    from meshpipeline.engines import fea_ai as FA
    monkeypatch.setattr(FA, "FEA_AI", False)
    measured = []
    monkeypatch.setattr(FAS, "_measure_original", lambda state: measured.append(1))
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
    monkeypatch.setattr(FAS, "_measure_original", lambda state: time.sleep(0.5))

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
    monkeypatch.setattr(FAS, "_measure_original", lambda state: called.append(1) or None)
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
    monkeypatch.setattr(FAS, "_measure_original", _raise)
    with pytest.raises(type(exc)):
        asyncio.run(FAS.decision(state, {"bodies": 1}, None, diag_m=0.1, asked=None, job_id="j"))


def test_any_other_failure_still_falls_back(monkeypatch):
    state = _ai_on(monkeypatch)

    def _raise(state):
        raise RuntimeError("kernel")
    monkeypatch.setattr(FAS, "_measure_original", _raise)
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
    monkeypatch.setattr(FAS, "_measure_original", lambda state: called.append(1) or None)
    assert asyncio.run(FAS.decision(state, {"bodies": 1}, None, diag_m=0.1, asked=None, job_id="j")) is None
    assert called == []                     # no time for the AI step at all: the upload is not measured
    # a measure that overruns its own bound gives up there, and leaves the clock unstarted for the run's AI step
    monkeypatch.setattr(FD, "ai_wait_s", lambda run: 600.0)
    monkeypatch.setattr(FAS, "MEASURE_ORIGINAL_S", 0.05)
    monkeypatch.setattr(FAS, "_measure_original", lambda state: time.sleep(0.5))
    clock: dict = {}

    async def _timed():
        t0 = time.monotonic()
        got = await FAS.decision(state, {"bodies": 1}, None, diag_m=0.1, asked=None, job_id="j", clock=clock)
        return got, time.monotonic() - t0
    got, took = asyncio.run(_timed())
    assert got is None and took < 0.45 and clock == {}
    # measured: the clock starts then, and the model is given the whole wait, not what the measure left of it
    monkeypatch.setattr(FAS, "MEASURE_ORIGINAL_S", 60.0)
    monkeypatch.setattr(FAS, "_measure_original", lambda state: (time.sleep(0.2), ({"bodies": 1}, None, 0.1))[1])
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
    gate = body[body.rindex("if ((state or {}).get('simplify_lineage')".replace("'", '"'), 0, at):at]
    assert 'ai.get("status") != "off"' in gate and 'not (carried and ai.get("source") == "plan step")' in gate
