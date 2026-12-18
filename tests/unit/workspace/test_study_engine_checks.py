# Responsibility: Verify that every study build gets the same checks as any build (18 Dec): when a worker finishes, the
#   part's check list (Opus's set_checks, else Hexera's defaults for the route) is marked on the build's facts and
#   written into its ledger row before its round settles, so a build that meets the study's limits but fails a part
#   check is never the best.
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("meshpipeline.contracts.workspace")

from meshpipeline.application import study_pick as PICK  # noqa: E402
from meshpipeline.application import study_service as SS  # noqa: E402
from meshpipeline.application import study_workers as SW  # noqa: E402

SID = "33333333-3333-4333-8333-333333333333"
LIMITS = [{"field": "cells", "op": "<=", "value": 20_000_000}]
AIM = {"field": "worst_shape", "better": "high", "tolerance": 0.0}


@pytest.fixture
def eng(fake_ledger):
    """The engine on the seam's in-memory ledger (application/build_ledger itself, as in production)."""
    SS.reset()
    SS.use_memory()
    started: list[tuple[str, int]] = []
    hooks: list[tuple] = []
    t = {"now": datetime(2026, 12, 18, 9, 0, tzinfo=UTC)}

    def clock() -> datetime:
        t["now"] += timedelta(seconds=1)
        return t["now"]
    SS.configure(pusher=lambda *a: None, hooks=lambda name, *a: hooks.append((name, *a)),
                 starter=lambda study_id, build: started.append((study_id, build)),
                 owner=lambda sid: ("u1", None), history=lambda engine, purpose: None, pool=16, clock=clock)
    outcomes: dict[int, dict] = {}
    old = SW.use_runner(lambda *, study, build, round_n, brief, doing: dict(outcomes[build]))
    yield fake_ledger, started, outcomes, hooks
    SW.use_runner(old)
    SS.reset()


def _round(started, n: int):
    st = SS.create_study(SID, kind="study", name="Best shape", aim=AIM, limits=LIMITS,
                         vary=[{"field": "base_size_mm", "from": 2, "to": 3}], worker_mode="as_set",
                         plan="Two points.", budget_builds=n, card_numbers=["cells", "worst_shape"])
    SS.start_round(st.id, why="Two points.",
                   briefs=[{"commands": [{"op": "size", "where": ["all"], "size_mm": 2 + i}], "mode": "as_set"}
                           for i in range(n)])
    return st


def test_a_build_inside_the_study_s_limits_that_fails_a_part_check_is_never_the_best(eng):
    ledger, started, outcomes, hooks = eng
    ledger.set_part_checks(SID, [{"name": "Cells", "field": "cells", "op": "<=", "limit": 200_000}])
    st = _round(started, 2)
    (_, b1), (_, b2) = started
    # b1 has the best worst shape and is far inside the study's 20 M limit, but over the part's 200 k check
    outcomes[b1] = {"status": "passed", "facts": {"cells": 300_000, "worst_shape": 0.40}, "engine": "gmsh"}
    outcomes[b2] = {"status": "passed", "facts": {"cells": 150_000, "worst_shape": 0.30}, "engine": "gmsh"}
    SW.run_worker(st.id, b1)
    SW.run_worker(st.id, b2)

    row1, row2 = ledger.get_build(SID, b1), ledger.get_build(SID, b2)
    assert [(c.field, c.result, c.value) for c in row1.checks] == [("cells", "failed", 300_000)]
    assert row1.fails == 1
    assert [(c.field, c.result) for c in row2.checks] == [("cells", "passed")]
    # the round's hook fired after both builds were checked; the lead reads the round's builds from the ledger
    assert [h[0] for h in hooks].count("study_round_done") == 1
    builds = SS.round_results(st.id, 1)
    assert PICK.judge(builds[0], LIMITS)["passes"] is False
    assert PICK.judge(builds[0], LIMITS)["failed"] == ["Cells"]
    best = PICK.best_by_aim(builds, AIM, LIMITS, ["cells", "worst_shape"])
    assert [r["build"] for r in best["ranked"]] == [b2]


def test_a_part_with_no_check_list_gets_hexera_s_defaults_for_the_route(eng):
    ledger, started, outcomes, _hooks = eng
    st = _round(started, 1)
    (_, b), = started
    outcomes[b] = {"status": "passed", "facts": {"cells": 1_200_000, "worst_shape": 0.3}, "engine": "hexcore"}
    SW.run_worker(st.id, b)
    row = ledger.get_build(SID, b)
    # the flow-mesh default (20 M cells without asking) is the build's check, as for a chat build
    assert [(c.field, c.op, c.limit, c.result) for c in row.checks] == [("cells", "<=", 20_000_000, "passed")]


def test_a_build_that_was_not_delivered_carries_its_checks_as_not_measured(eng):
    ledger, started, outcomes, _hooks = eng
    ledger.set_part_checks(SID, [{"name": "Cells", "field": "cells", "op": "<=", "limit": 200_000}])
    st = _round(started, 1)
    (_, b), = started
    outcomes[b] = {"status": "not_delivered", "facts": {}, "reason": "The mesher stopped."}
    SW.run_worker(st.id, b)
    row = ledger.get_build(SID, b)
    assert row.status == "not_delivered" and [c.result for c in row.checks] == ["not_measured"]
