# Responsibility: Verify the whole goal loop of spec 6.3 on a fake study engine, a fake mesher and a scripted lead
#   standing in for Opus: "best worst shape under 20 M cells, at least 3 cells across thin walls, base 2-8 mm, growth
#   1.1-1.3". The map and the search rounds run inside the 24-build budget, the lead is woken once per round, a build
#   that fails is read like any other, and the study ends on the best passing build, which the closing facts name.
from __future__ import annotations

import pytest
from test_study_lead_fakes import Lead, Session, check

from meshpipeline.application import study_lead as LEAD
from meshpipeline.application.study_pick import best_by_aim
from meshpipeline.engineer.ws_tools import study_lead as T

LIMITS = [{"field": "cells", "op": "<=", "value": 20_000_000},
          {"field": "cells_across_min", "op": ">=", "value": 3}]
AIM = {"field": "worst_shape", "better": "high", "tolerance": 0.005}
VARY = [{"field": "base_size_mm", "from": 2, "to": 8}, {"field": "growth", "from": 1.1, "to": 1.3}]


def mesher(base, growth):
    """A made-up but smooth part: finer is more cells and more cells across walls; shape peaks near base 3.6, growth
    1.18; very fine meshes do not finish."""
    cells = int(3_400_000 * (4.0 / base) ** 3 * (1.3 / growth))
    shape = round(0.25 - 0.01 * (base - 3.6) ** 2 - 4.0 * (growth - 1.18) ** 2, 4)
    across = int(12 / base)
    return cells, shape, across


@pytest.fixture
def lead():
    got = Lead()
    yield got
    got.close()


def _build_round(lead, numbers):
    for n in numbers:
        brief = lead.ledger.builds[n]["_brief"]
        cmd = brief["commands"][0]
        if cmd["base_mm"] < 2.2:
            lead.ledger.finish(n, status="not_delivered", summary="The volume fill ran out of memory.")
            continue
        cells, shape, across = mesher(cmd["base_mm"], cmd["growth"])
        lead.ledger.finish(n, facts={"base_size_mm": cmd["base_mm"], "growth": cmd["growth"], "cells": cells,
                                     "worst_shape": shape, "cells_across_min": across},
                           checks=[check("Cells", "cells", "<=", 20_000_000, cells),
                                   check("Cells across thin walls", "cells_across_min", ">=", 3, across)],
                           summary=f"{cells / 1e6:.1f} M cells, worst shape {shape}.")


def _point(base, growth):
    base = round(min(8.0, max(2.0, base)), 3)
    growth = round(min(1.3, max(1.1, growth)), 3)
    return {"commands": [{"op": "size", "base_mm": base, "growth": growth}]}


def test_the_demo_goal_ends_inside_the_budget_on_the_best_passing_build(lead):
    s = Session()
    study = T.propose_study(s, {"name": "Best shape under 20 M", "aim": AIM, "limits": LIMITS, "vary": VARY,
                                "worker_mode": "fix", "plan": "A map of 8, then up to 16 more near the best.",
                                "budget": 24, "card_numbers": ["cells", "worst_shape"]})["study"]
    sample = T.look_sample_points(s, {"n": 8, "vary": VARY})["points"]
    got = T.study_round(s.says("Proceed", {"study": study}),
                        {"why": "A map of 8.", "points": [_point(p["base_size_mm"], p["growth"]) for p in sample]})
    step = (1.0, 0.04)
    best_seen, still = None, 0
    rounds = 1
    while True:
        _build_round(lead, got["builds"])
        LEAD.on_round_done(study, got["round"])
        assert len(lead.woken) == rounds                     # woken once per round
        ctx = LEAD.turn_context(s.says(lead.woken[-1][1]))
        assert f"round {got['round']}" in ctx
        # the scripted lead reads the same facts the turn input carries
        st = lead.engine.get_study(study)
        facts = best_by_aim(LEAD.study_builds(st), AIM, LIMITS, ["cells", "worst_shape"])
        top = facts["ranked"][0]
        if best_seen is not None and top["value"] <= best_seen + AIM["tolerance"]:
            still += 1
        else:
            still = 0
        best_seen = max(best_seen or top["value"], top["value"])
        left = st["budget"]["builds"] - st["budget"]["used"]
        if still >= 2 or left == 0:
            break
        b = lead.ledger.builds[top["build"]]["facts"]
        pts = [_point(b["base_size_mm"] + db * step[0], b["growth"] + dg * step[1])
               for db, dg in ((-1, 0), (1, 0), (0, -1), (0, 1), (-0.5, -0.5), (0.5, 0.5))][:min(6, left)]
        step = (step[0] / 2, step[1] / 2)
        got = T.study_round(s.says("study round"), {"why": f"Searching near #{top['build']}.", "points": pts})
        assert "refused" not in got, got
        rounds += 1
    st = lead.engine.get_study(study)
    assert st["budget"]["used"] <= 24
    winner = facts["ranked"][0]["build"]
    end = T.end_study(s, {"best": winner, "why": "Highest worst shape that passes every limit."})
    assert end["best"]["build"] == winner and end["best"]["passes_every_check"]
    every = [lead.ledger.builds[n] for n in lead.ledger.builds if lead.ledger.builds[n].get("study_id") == study]
    passing = [b for b in every if b["status"] == "passed" and b["facts"]["cells"] <= 20e6
               and b["facts"]["cells_across_min"] >= 3]
    assert winner == max(passing, key=lambda b: b["facts"]["worst_shape"])["number"]
    assert lead.engine.get_study(study)["best"]["build"] == winner
    assert end["compare"][0] == winner and len(end["compare"]) == 2
