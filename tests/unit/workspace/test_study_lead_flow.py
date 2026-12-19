# Responsibility: Verify the lead's goal loop on a fake study engine and a fake Opus: the card's budget is the study's,
#   nothing runs before Proceed, the budget is never passed, the lead wakes once per round with the round's results,
#   a failed build is read like any result, the best offered passes every check, a study with no passing build ends
#   saying so with the closest build, and the user's Stop wakes the lead once and sends the notice.
from __future__ import annotations

import pytest

from meshpipeline.engineer.ws_tools import study_lead as T

from .test_study_lead_fakes import Lead, check, says

LIMITS = [{"field": "cells", "op": "<=", "value": 20_000_000}, {"field": "worst_shape", "op": ">=", "value": 0.1}]
AIM = {"field": "worst_shape", "better": "high", "tolerance": 0.01}


@pytest.fixture
def lead(fake_ledger, fake_session, monkeypatch):
    got = Lead(fake_ledger, fake_session(), monkeypatch)
    yield got
    got.close()


def _propose(s, budget=12, n=3, **kw):
    args = {"name": "Best shape under 20 M", "aim": AIM, "limits": LIMITS,
            "vary": [{"field": "base_size_mm", "from": 2, "to": 8}, {"field": "growth", "from": 1.1, "to": 1.3}],
            "worker_mode": "fix", "plan": "a map of 6, then up to 6 more where it is best", "budget": budget,
            "card_numbers": ["cells", "worst_shape"], "points": _points(n), **kw}
    return T.propose_study(s, args)


def _points(k):
    return [{"commands": [{"op": "size", "base_mm": 2 + i}], "note": f"point {i}"} for i in range(k)]


def _finish(lead, number, cells, shape, status="passed", pictures=None):
    if status == "not_delivered":
        lead.finish(number, status="not_delivered", summary="Layers collapsed at the trailing edge.")
        return
    lead.finish(number, status=status, facts={"cells": cells, "worst_shape": shape},
                       checks=[check("Cells", "cells", "<=", 20_000_000, cells),
                               check("Worst shape", "worst_shape", ">=", 0.1, shape)],
                       summary=f"Passed at {cells / 1e6:.1f} M cells.", pictures=pictures or [])


def test_the_card_budget_is_the_one_passed_to_create_study(lead):
    s = lead.s
    got = _propose(s, budget=12)
    assert lead.engine.calls[0] == ("create_study", 12)
    (card,) = lead.cards
    assert lead.pushed[0][0] == lead.sid and card["kind"] == "study" and card["buttons"] == ["proceed"]
    rows = dict(card["rows"])
    assert rows["Budget"] == "12 builds · about 10 min (8 at once)"
    assert rows["Aim"] == "Worst shape, as high as possible (within 0.01)"
    assert rows["Limits"] == "Cells ≤ 20 M · Worst shape ≥ 0.1"
    assert rows["Vary"] == "Base size 2 – 8 mm · Growth 1.1 – 1.3"
    assert got["status"] == "waiting_proceed"
    assert not any(c[0] == "start_round" for c in lead.engine.calls)
    for _k, v in card["rows"]:
        assert v and "None" not in v and "TODO" not in v


def test_nothing_runs_before_the_press_and_the_budget_is_never_passed(lead):
    s = lead.s
    assert "more than the budget of 8" in _propose(s, budget=8, n=9)["refused"]
    study = _propose(s, budget=8, n=6)["study"]
    for words in ("go on then", "Proceed"):                # (no words start it: only the card's press)
        refused = T.study_round(says(s, words, {"study": study}), {"why": "map", "points": _points(4)})
        assert "only the Proceed button on the card starts it" in refused["refused"]
    assert lead.engine.briefs[study] == []
    got = lead.press(study)
    assert got["round"] == 1 and len(got["builds"]) == 6
    assert got["budget"] == {"builds": 8, "used": 6}
    says(s, "next")
    over = T.study_round(s, {"why": "search", "points": _points(3)})
    assert "2 of 8 left" in over["refused"]
    assert len(lead.engine.briefs[study]) == 1
    # inside the approved budget the next round is Opus's: no new press
    assert T.study_round(s, {"why": "search", "points": _points(2)})["round"] == 2


def test_the_lead_wakes_once_per_round_with_the_results_and_where_to_see_everything(lead):
    from meshpipeline.application import study_lead as LEAD
    s = lead.s
    study = _propose(s, n=3)["study"]
    got = lead.press(study)
    a, b, c = got["builds"]
    _finish(lead, a, 3_400_000, 0.23, pictures=[{"url": "u/1.png", "caption": "Flap root, coloured by shape"},
                                                 {"url": "u/2.png", "caption": "Trailing edge"},
                                                 {"url": "u/3.png", "caption": "third"}])
    _finish(lead, b, 2_900_000, 0.19)
    _finish(lead, c, 0, 0, status="not_delivered")
    LEAD.on_round_done(study, 1)
    LEAD.on_round_done(study, 1)          # (a second call for the same round wakes nobody)
    assert len(lead.woken) == 1 and "round 1" in lead.woken[0][1]
    ctx = LEAD.turn_context(says(s, lead.woken[0][1]))
    assert f"#{a} Passed · cells 3.4 M · worst shape 0.23 · passes every check" in ctx
    # no cap on what the lead may see (18 Dec): a build with no kept record says how many pictures it has and how
    # to open them all (a kept record is listed whole: test_worker_records, test_study_lead_real_engine)
    assert f"no full record was kept for #{a}; its 3 picture(s) open with look_worker(build={a})" in ctx
    assert f"no full record was kept for #{b}" in ctx
    assert f"#{c} Not delivered" in ctx and "Layers collapsed" in ctx
    assert f"Best so far by worst shape, among builds that pass every check: #{a} 0.23, #{b} 0.19." in ctx
    assert "Budget: 3 of 12 builds used." in ctx
    later = LEAD.turn_context(says(s, "thanks"))              # the results are said once; the card stands as approved
    assert "Passed" not in later and "was approved with its Proceed button and has started" in later
    # a failed build never ends the study: the next round starts
    nxt = T.study_round(says(s, "study round"), {"why": f"near #{a}", "points": _points(2)})
    assert nxt["round"] == 2


def test_a_wake_during_a_running_turn_waits_for_its_end(lead):
    from meshpipeline.application import study_lead as LEAD
    s = lead.s
    study = _propose(s, n=1)["study"]
    got = lead.press(study)
    _finish(lead, got["builds"][0], 1_000_000, 0.3)
    lead.busy = True
    LEAD.on_round_done(study, 1)
    assert lead.woken == []
    lead.busy = False
    LEAD.on_turn_end(s, None)
    assert len(lead.woken) == 1
    LEAD.on_turn_end(s, None)
    assert len(lead.woken) == 1


def test_the_best_offered_passes_every_check_and_the_closing_facts(lead):
    s = lead.s
    study = _propose(s, n=3)["study"]
    a, b, c = lead.press(study)["builds"]
    _finish(lead, a, 25_000_000, 0.40)       # best shape, but fails Cells
    _finish(lead, b, 3_400_000, 0.23)
    _finish(lead, c, 2_900_000, 0.19)
    says(s, "study round")
    wrong = T.end_study(s, {"best": a, "why": "highest shape"})
    assert "does not pass every check" in wrong["refused"] and f"#{b}, #{c}" in wrong["refused"]
    looked = T.look_study(s, {})
    assert f"#{b} 0.23, #{c} 0.19" in looked["facts"]
    got = T.end_study(s, {"best": b, "why": "Highest worst shape that passes every limit."})
    assert got["best"] == {"build": b, "value": 0.23, "numbers": {"cells": 3_400_000, "worst_shape": 0.23},
                           "passes_every_check": True}
    assert got["compare"] == [b, c]
    assert "plot" in got["next"] and "compare_builds" in got["next"] and "base_size_mm" in got["next"]
    st = lead.engine.get_study(study)
    assert st["status"] == "ended" and st["best"]["build"] == b and st["best"]["value"] == 0.23


def test_a_study_with_no_passing_build_ends_saying_so_with_the_closest(lead):
    s = lead.s
    study = _propose(s, n=2)["study"]
    a, b = lead.press(study)["builds"]
    _finish(lead, a, 30_000_000, 0.05)       # fails both
    _finish(lead, b, 21_000_000, 0.20)       # fails cells by 5 %
    says(s, "study round")
    assert f"closest is #{b}" in T.end_study(s, {"best": a, "why": "x"})["refused"]
    got = T.end_study(s, {"why": "nothing passed"})
    assert got["none_passed"] is True and got["closest"]["build"] == b and got["closest"]["failed"] == ["Cells"]
    assert "best" not in got
    assert lead.engine.get_study(study)["best"] is None


def test_the_users_stop_wakes_the_lead_once_and_sends_the_notice(lead):
    from meshpipeline.application import study_lead as LEAD
    s = lead.s
    study = _propose(s, n=1)["study"]
    got = lead.press(study)
    _finish(lead, got["builds"][0], 1_000_000, 0.3)
    lead.engine.stop_study(study)
    LEAD.on_study_ended(study)
    LEAD.on_study_ended(study)
    assert len(lead.woken) == 1 and "stopped" in lead.woken[0][1]
    ctx = LEAD.turn_context(says(s, lead.woken[0][1]))
    assert "WAS STOPPED" in ctx and "end_study" in ctx
    assert lead.notices and "has ended" in lead.notices[0][1]


def test_the_lead_ending_itself_is_not_woken_again(lead):
    from meshpipeline.application import study_lead as LEAD
    s = lead.s
    study = _propose(s, n=1)["study"]
    got = lead.press(study)
    _finish(lead, got["builds"][0], 1_000_000, 0.3)
    T.end_study(says(s, "study round"), {"best": got["builds"][0], "why": "only one"})
    LEAD.on_study_ended(study)
    assert lead.woken == []
    assert lead.notices == [(lead.sid, f"Study “Best shape under 20 M” has ended. Best: #{got['builds'][0]}.")]


def test_sample_points_are_spread_repeatable_and_inside_the_ranges():
    vary = [{"field": "base_size_mm", "from": 2, "to": 8}, {"field": "layers", "from": 4, "to": 12, "step": 1}]
    one = T.look_sample_points(object(), {"n": 8, "vary": vary})["points"]
    assert one == T.look_sample_points(object(), {"n": 8, "vary": vary})["points"]
    assert len(one) == 8
    bins = sorted(int((p["base_size_mm"] - 2) / 6 * 8) for p in one)
    assert bins == list(range(8))                   # one point in each eighth of the range
    assert all(2 <= p["base_size_mm"] <= 8 and float(p["layers"]).is_integer() and 4 <= p["layers"] <= 12
               for p in one)
    assert "refused" in T.look_sample_points(object(), {"n": 0, "vary": vary})


def test_a_card_with_a_bad_mode_or_budget_is_refused(lead):
    s = lead.s
    assert "worker_mode" in _propose(s, worker_mode="maybe")["refused"]
    assert "at least 1" in _propose(s, budget=0)["refused"]
    assert lead.cards == []


def test_the_real_registry_loads_the_lead_tools_hooks_and_prompt():
    from meshpipeline.engineer import ws_registry as R
    R.load_all()
    names = {s["function"]["name"] for s in R.tools("lead")}
    assert {"look_sample_points", "propose_study", "study_round", "look_study", "end_study", "plan_region_swarm",
            "join_reworks"} <= names
    assert not names & {s["function"]["name"] for s in R.tools("worker")} & {"propose_study", "end_study"}
    assert R.registered("look_study").lists == frozenset({"talk", "running"})
    for point in ("turn_context", "turn_end", "study_round_done", "study_ended"):
        assert any(fn.__module__.endswith("ws_tools.study_lead") for fn in R._ordered(point))
    assert "STUDIES: A GOAL SEARCHED WITH MANY BUILDS AT ONCE." in R.prompt_text("lead")
    assert "STUDIES" not in R.prompt_text("worker")


def test_each_round_sends_its_card_where_the_round_began(lead):
    s = lead.s
    study = _propose(s, n=2)["study"]
    lead.press(study)
    T.study_round(says(s, "study round"), {"why": "search", "points": _points(3)})
    rounds = [c for c in lead.cards if c.get("round") is not None]
    assert [(c["kind"], c["ref"], c["round"]) for c in rounds] == [("study", study, 1), ("study", study, 2)]
    assert rounds[0]["title"] == "Study · Best shape under 20 M · round 1 · 2 workers"
    assert rounds[1]["title"] == "Study · Best shape under 20 M · round 2 · 3 workers"
    assert lead.cards[0]["title"].startswith("Study · ") and "round" not in lead.cards[0]


def test_no_round_card_on_a_contract_without_round(lead, monkeypatch):
    from typing import Any

    from pydantic import BaseModel, ConfigDict

    from meshpipeline.contracts import workspace as W

    class OldCard(BaseModel):
        model_config = ConfigDict(extra="forbid")
        kind: str
        ref: Any
        title: str
        rows: list = []
        more: int = 0
        buttons: list = []
        pictures: list = []
    monkeypatch.setattr(W, "Card", OldCard)
    s = lead.s
    study = _propose(s, n=2)["study"]
    got = lead.press(study)
    assert got["round"] == 1
    assert [c["title"].split(" · ")[0] for c in lead.cards] == ["Study"]
