# Responsibility: Pin the CRS v5 beta result contract (`RepairResultV5`), its plain wording and the progress mapping
#                 (docs/superpowers/specs/2026-11-26-crs-v5-beta-ux.md "Contract" and "User-facing language").
from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pytest

from meshpipeline.cad.repair_v4.local_verify import Defect
from meshpipeline.cad.repair_v4.seq import SeqCounters
from meshpipeline.cad.repair_v5 import events as EV
from meshpipeline.cad.repair_v5 import result as R

CONTRACT_FIELDS = {"engine", "choice", "outcome", "problems", "meshers_passing", "meshers_total", "max_change_mm",
                   "allowed_change_mm", "volume_ratio", "size_ratio", "flags", "seconds", "spend_usd",
                   "needs_review", "auto_accepted", "summary", "changes", "check", "check_reasons",
                   "meshes_with_hexera"}
PROBLEM_FIELDS = {"id", "type", "location", "status", "reason_text", "change_mm"}


def _d(i: str, cls: str, code: str = "overlapping_facets") -> Defect:
    return Defect(id=i, kind="mesher", code=code, entities=("F3", "B1"), xyz=((1.0, 2.0, 3.0),), cls=cls)


def _verdict(clean: bool, passes: int = 4, dev: float = 0.01, bound: float = 0.5, vol: float = 1.0,
             bbox: float = 1.0) -> SimpleNamespace:
    panel = [SimpleNamespace(status="pass" if k < passes else "fail") for k in range(4)]
    faithful = SimpleNamespace(max_dev_mm=dev, bound_mm=bound, volume_ratio=vol, bbox_ratio=bbox)
    return SimpleNamespace(clean=clean, panel=panel, faithful=faithful)


def test_the_spec_table_is_complete_and_plain():
    assert set(R.PROBLEM_TYPES) == {"close_faces", "overlap_self_intersection", "surface_crossing",
                                    "facet_crossing_local", "low_quality", "open_shell_volume",
                                    "invalid_brep_tolerance", "closed_periodic_face", "unknown"}
    assert R.PROBLEM_TYPES["close_faces"][1] == "thin gap"
    for _key, words in R.PROBLEM_TYPES.values():
        assert R.is_plain(words), words


def test_every_reason_text_is_plain():
    texts = [R.FIXED_TEXT, R.NOT_FIXED_TEXT, R.NOT_REACHED_TEXT, R.NOT_KEPT_TEXT, *R._LEFT_AS_IS.values()]
    for t in texts:
        assert R.is_plain(t), t


@pytest.mark.parametrize("bad", ["tournament lost", "entrant 3", "rule seed won", "fallback ran", "conformal pass",
                                 "close_faces", "split_aligned", "RuntimeError: boom", "gmsh failed"])
def test_internal_words_are_never_plain(bad):
    assert not R.is_plain(bad)


def test_a_partly_repaired_run_maps_statuses_and_carries_every_field():
    c = SeqCounters()
    a, b, x = _d("s1", "close_faces"), _d("s2", "low_quality"), _d("s3", "surface_crossing")
    for d in (a, b, x):
        c.tally("found", d)
    c.tally("fixed", a)
    c.tally("skipped", b)
    c.skipped_why["wall"] += 1
    c.tally("skipped", x)
    c.skipped_why["no_survivor"] += 1
    won = SimpleNamespace(defect_id="s1", result="won", deviation_mm=0.02)
    out = R.from_v5(choice="meshing", input_verdict=_verdict(False, 1), final_verdict=_verdict(False, 3),
                    delivered=True, history=c.history, matches=[won], seconds=12.34, spend_usd=0.5)
    d = out.to_dict()
    assert set(d) == CONTRACT_FIELDS
    assert all(set(p) == PROBLEM_FIELDS for p in d["problems"])
    assert d["engine"] == "v5" and d["outcome"] == "partly_repaired"
    assert [(p["type"], p["status"]) for p in d["problems"]] == [
        ("thin_gap", "fixed"), ("tiny_feature", "left_as_is"), ("intersecting_surfaces", "not_fixed")]
    assert d["problems"][0]["change_mm"] == 0.02
    assert d["problems"][0]["location"] == {"faces": ["F3"], "bodies": ["B1"], "points": [[1.0, 2.0, 3.0]]}
    # owner decision 2026-12-05: the customer reads whether it meshes with Hexera, never a count of meshers
    assert (d["meshers_passing"], d["meshers_total"]) == (None, None)
    assert d["meshes_with_hexera"] is False
    # no rigid movement limit (owner, 2026-11-29): `allowed_change_mm` is the auto-accept threshold used, never
    # layer 3's reported `bound_mm` (0.5 here)
    assert d["max_change_mm"] == 0.01 and d["allowed_change_mm"] == 0.1
    assert d["auto_accepted"] and not d["needs_review"]
    for p in d["problems"]:
        assert R.is_plain(p["reason_text"]), p["reason_text"]


def test_a_clean_delivery_fixes_everything_and_no_delivery_fixes_nothing():
    c = SeqCounters()
    a = _d("s1", "close_faces")
    c.tally("found", a)
    c.tally("fixed", a)
    b = _d("s2", "open_shell_volume")
    c.tally("found", b)
    clean = R.from_v5(choice="meshing", input_verdict=_verdict(False), final_verdict=_verdict(True),
                      delivered=True, history=c.history, matches=(), seconds=1, spend_usd=0)
    assert clean.outcome == "repaired" and {p.status for p in clean.problems} == {"fixed"}
    kept_nothing = R.from_v5(choice="meshing", input_verdict=_verdict(False), final_verdict=_verdict(False),
                             delivered=False, history=c.history, matches=(), seconds=1, spend_usd=0)
    assert kept_nothing.outcome == "unrepairable"
    assert kept_nothing.problems[0].status == "not_fixed"
    assert kept_nothing.problems[0].reason_text == R.NOT_KEPT_TEXT
    assert not kept_nothing.needs_review and not kept_nothing.auto_accepted


def test_a_second_turn_does_not_leave_a_stale_skip():
    from meshpipeline.cad.repair_v4.seq import _untally_skip

    c = SeqCounters()
    a = _d("s1", "close_faces")
    c.tally("found", a)
    c.tally("skipped", a)
    c.skipped_why["slice"] += 1
    _untally_skip(c, a, "slice")
    c.tally("fixed", a)
    assert c.skipped_why == {}
    got = R.problems_from(c.history, delivered=True, clean=False)
    assert got[0].status == "fixed"


def test_flags_send_a_delivery_to_review():
    out = R.from_v5(choice="standalone", input_verdict=_verdict(False), final_verdict=_verdict(True, vol=1.4),
                    delivered=True, history=(), matches=(), seconds=1, spend_usd=0)
    assert out.flags == ("volume_changed",) and out.needs_review and not out.auto_accepted
    beyond = R.from_v5(choice="meshing", input_verdict=_verdict(False), final_verdict=_verdict(True, dev=0.3),
                       delivered=True, history=(), matches=(), seconds=1, spend_usd=0, auto_accept_mm=0.1)
    assert beyond.needs_review


def test_v3_contract():
    out = R.from_v3(choice="meshing", delivered=True, seconds=3)
    assert out.engine == "v3" and out.outcome == "repaired" and out.problems == ()
    assert set(out.to_dict()) == CONTRACT_FIELDS


def test_progress_mapper_speaks_plainly_and_in_order():
    m = R.ProgressMapper()
    recs = [{"event": "v5_start"}, {"event": "phase", "phase": "read"}, {"event": "diagnosed", "defects": 12},
            {"event": "phase", "phase": "conformal"},
            {"event": "phase", "phase": "tournament", "problem_index": 3, "problem_total": 12,
             "defect_class": "close_faces"},
            {"event": "defect_result", "what": "fixed", "defect_class": "close_faces"},
            {"event": "phase", "phase": "tournament", "problem_index": 4, "problem_total": 12,
             "defect_class": "unknown"},
            {"event": "defect_result", "what": "skipped", "defect_class": "unknown"},
            {"event": "phase", "phase": "fallback"}, {"event": "phase", "phase": "round_panel"},
            {"event": "phase", "phase": "deliver"}, {"event": "v5_done", "fixed": 10, "total": 12}]
    got = [e for e in (m(r) for r in recs) if e is not None]
    texts = [e["text"] for e in got]
    assert texts == ["Checking your CAD", "Found 12 problems to fix", "Lining up parts that should touch",
                     "Repairing a thin gap - problem 3 of 12", "Fixed", "Repairing a problem - problem 4 of 12",
                     "Couldn't fix this one - left as is", "Trying a broader repair", "Checking the repaired part",
                     "Repair finished: 10 of 12 fixed"]
    assert [e["stage"] for e in got][-3:] == ["broader_repair", "verifying", "done"]
    assert got[3]["problem_type"] == "thin_gap" and got[3]["problem_index"] == 3
    assert all(set(e) == {"stage", "problem_index", "problem_total", "problem_type", "text"} for e in got)
    assert all(R.is_plain(t) for t in texts)


def _diagnosed_events(*defects: Defect) -> list[dict]:
    """The records the engine writes for one round's diagnosis (`EV.diagnosed`, the path seq.py takes)."""
    got: list = []
    EV.add_listener(got.append)
    try:
        EV.diagnosed(1, list(defects), classes={})
    finally:
        EV.remove_listener(got.append)
    return got


def _feed(m: R.ProgressMapper, recs: list[dict]) -> list[dict]:
    return [e for e in (m(r) for r in recs) if e is not None]


def _took_up(d: Defect, index: int, total: int) -> dict:
    return {"event": "phase", "phase": "tournament", "problem_index": index, "problem_total": total,
            **EV.defect_fields(d)}


def test_the_progress_count_is_the_results_count_when_later_rounds_find_more():
    # prod, 0057_00578564: round 1 found 1 problem, later rounds found the rest; the lane said "Found 1 problem to fix"
    # and the result listed 5. The lane now counts every distinct problem any round found, as the result does.
    a, b, c = _d("s1", "close_faces"), _d("s2", "low_quality"), _d("s3", "unknown")
    counters = SeqCounters()
    m = R.ProgressMapper()
    recs = _diagnosed_events(a)
    counters.tally("found", a)
    recs += [_took_up(a, 1, 1), {"event": "defect_result", "what": "fixed", **EV.defect_fields(a)}]
    counters.tally("fixed", a)
    # round 2 sees `a` again (left over) and two new problems: its queue numbers them 1..3, the run 1..3 too
    recs += _diagnosed_events(a, b, c)
    for d in (a, b, c):
        counters.tally("found", d)
    recs += [_took_up(b, 2, 3), {"event": "defect_result", "what": "skipped", **EV.defect_fields(b)}]
    counters.tally("skipped", b)
    # round 3 finds nothing new
    recs += _diagnosed_events(c)
    recs.append(_took_up(c, 1, 1))
    got = [e for e in (m(r) for r in recs) if e is not None]
    texts = [e["text"] for e in got]
    assert texts[0] == "Found 1 problem to fix"
    assert "Found 2 more problems" in texts and "Checked again: no new problems" in texts
    grew = next(e for e in got if e["text"] == "Found 2 more problems")
    assert grew["problem_total"] == 3 and grew["problems_new"] == 2
    # a problem keeps its number in the whole run, not its place in the round's queue: `c` is problem 3 of 3
    assert got[-1]["text"] == "Repairing a problem - problem 3 of 3" and got[-1]["problem_index"] == 3
    left = next(e for e in got if e["text"].startswith("Couldn't fix"))
    assert left["problem_index"] == 2
    # THE SAME SOURCE: the lane's last total is the result's problem count, and its numbers are the problems' ids
    problems = R.problems_from(counters.history, delivered=True, clean=False)
    assert got[-1]["problem_total"] == len(problems) == 3
    assert [p.id for p in problems] == [f"p{m.numbers[EV.problem_key(d)]}" for d in (a, b, c)]
    assert all(R.is_plain(t) for t in texts)


def test_an_engine_that_names_no_problems_is_counted_as_before():
    m = R.ProgressMapper()
    assert m({"event": "diagnosed", "defects": 2})["text"] == "Found 2 problems to fix"
    assert m({"event": "diagnosed", "defects": 1})["text"] == "Checking again: 1 problem left"


def test_a_first_look_that_found_nothing_is_not_followed_by_more():
    m = R.ProgressMapper()
    assert [e["text"] for e in _feed(m, _diagnosed_events())] == ["No problems left to fix"]
    got = _feed(m, _diagnosed_events(_d("s1", "close_faces")))
    assert got[0]["text"] == "Found 1 problem to fix" and "problems_new" not in got[0]


def test_a_part_with_hundreds_of_problems_is_counted_whole():
    # an event's list is cut at EV.LIST_CAP items; the names travel in chunks so none is lost or miscounted
    many = [_d(f"s{i}", "close_faces") for i in range(450)]
    recs = _diagnosed_events(*many)
    assert sum(r["event"] == "diagnosed_keys" for r in recs) == 3
    m = R.ProgressMapper()
    got = _feed(m, recs)
    assert got[-1]["text"] == "Found 450 problems to fix" and got[-1]["problem_total"] == 450
    assert len(m.numbers) == 450 and all(not k.startswith("...") for k in m.numbers)
    # the last problem keeps its number: it is p450 in the result
    took = _feed(m, [_took_up(many[-1], 1, 1)])
    assert took[0]["problem_index"] == 450 and took[0]["problem_total"] == 450


def test_an_older_record_with_its_keys_inline_is_still_read():
    m = R.ProgressMapper()
    got = m({"event": "diagnosed", "defects": 2, "keys": ["a:s1", "a:s2"]})
    assert got["text"] == "Found 2 problems to fix" and m.numbers == {"a:s1": 1, "a:s2": 2}


def test_listeners_get_events_with_the_log_off(monkeypatch):
    monkeypatch.delenv("CRS_V5_EVENT_LOG", raising=False)
    monkeypatch.delenv("CRS_V5_EVENT_STDOUT", raising=False)
    got: list = []
    EV.add_listener(got.append)
    try:
        EV.enter("tournament", problem_index=1, problem_total=2, defect_class="close_faces")
        EV.emit("diagnosed", defects=2)
    finally:
        EV.remove_listener(got.append)
    EV.emit("after", x=1)
    assert [r["event"] for r in got] == ["phase", "diagnosed"]
    assert got[0]["phase"] == "tournament" and got[0]["problem_index"] == 1
    EV.set_context(**dict.fromkeys(("phase", *EV.NO_DEFECT)))


def test_counters_still_pickle_as_plain_counts():
    import copy

    c = SeqCounters()
    c.skipped_why["wall"] += 2
    assert copy.deepcopy(c.skipped_why) == {"wall": 2}
    assert dataclasses.asdict(c)["skipped_why"] == {"wall": 2}


def test_meshes_with_hexera_is_the_final_verdicts_answer_and_never_a_panel_count():
    yes = R.from_v5(choice="meshing", input_verdict=_verdict(False), final_verdict=_verdict(True, passes=1),
                    delivered=True, history=(), matches=(), seconds=1.0, spend_usd=0.0)
    assert yes.meshes_with_hexera is True and yes.meshers_passing is None and yes.meshers_total is None
    unknown = SimpleNamespace(**{**vars(_verdict(False)), "inconclusive": True})
    assert R.meshes_with_hexera(unknown) is None
    assert R.meshes_with_hexera(None) is None
    assert R.from_v3(choice="meshing", delivered=True, seconds=1.0).meshes_with_hexera is None


def test_a_part_hexera_refuses_with_no_located_problem_says_so_once():
    """`product` mode: Hexera's mesh pass names no place, and when the proxy found nothing either the loop has no
    defect - the result must not read "nothing was wrong"."""
    out = R.from_v5(choice="meshing", input_verdict=_verdict(False), final_verdict=_verdict(False, passes=4),
                    delivered=False, history=(), matches=(), seconds=1.0, spend_usd=0.0)
    assert out.meshes_with_hexera is False and out.outcome == "unrepairable"
    assert [(p.type, p.status) for p in out.problems] == [("unidentified", "left_as_is")]
    assert R.is_plain(out.problems[0].reason_text)
    already = R.from_v5(choice="meshing", input_verdict=_verdict(True), final_verdict=_verdict(True),
                        delivered=False, history=(), matches=(), seconds=1.0, spend_usd=0.0)
    assert already.problems == () and already.outcome == "unchanged"
