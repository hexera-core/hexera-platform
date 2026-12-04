"""Lane F on fakes: a mid-loop inconclusive never loses the file. The fallback starts from a class state strictly
better on the members it finished, an inconclusive search start is skipped (not raised as `checker_failed`), a kept
inconclusive state is ranked by what it measured, and the search takes the start's verdict it is handed.

Measured on lane B's run subset-lane_b_cluster-202612040923-d067: 5 of 7 files held a 3-of-4 class state, the
fallback searched from the 1-of-4 start for its whole wall, then re-judged the 3-of-4 state (clipped harder), got an
inconclusive verdict, and the file ended `checker_failed`."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from meshpipeline.cad.repair_v4 import search as S
from meshpipeline.cad.repair_v4.verdict import assemble
from meshpipeline.cad.repair_v4.verdict.assemble import InconclusiveVerdict, Verdict
from meshpipeline.cad.repair_v4.verdict.valid import CheckerUnavailable
from meshpipeline.cad.repair_v4.workspace import Workspace
from meshpipeline.cad.repair_v5 import loop

NAMES = ("gmsh_prod", "gmsh_default", "gmsh_alt", "netgen_occ")


def _v(statuses: tuple[str, ...], *, inconclusive: bool = False) -> Verdict:
    panel = [SimpleNamespace(name=n, status=s, min_sicn=0.3 if s == "pass" else None,
                             error_kind="timeout" if s == "timeout" else None)
             for n, s in zip(NAMES, statuses, strict=True)]
    clean = all(s == "pass" for s in statuses) and not inconclusive
    return Verdict(SimpleNamespace(ok=True, hard=[], soft=[], unbounded=False), panel, None, clean, "full",
                   inconclusive)


class _Judge:
    score = staticmethod(assemble.score)


class _WS:
    def __init__(self, name: str) -> None:
        self.brep_path = f"/fake/{name}.brep"


class _Clock:
    t = 0.0

    def __call__(self) -> float:
        return self.t


class _Result:
    def __init__(self, ws: Any, v: Verdict) -> None:
        self.best, self.best_verdict, self.changed, self.clean, self.reason = ws, v, True, v.clean, "wall"


START, CLASS = _WS("start"), _WS("class")
ONE_OF_4 = ("pass", "fail", "fail", "fail")
THREE_OF_4 = ("pass", "pass", "fail", "pass")


def test_the_fallback_starts_from_a_class_state_strictly_better_on_its_members() -> None:
    starts = loop.fallback_starts(_Judge(), START, _v(ONE_OF_4), CLASS, _v(THREE_OF_4))
    assert [n for n, _, _ in starts] == ["class-repaired", "start"]
    # an INCONCLUSIVE class state strictly better on the members that finished goes first too
    starts = loop.fallback_starts(_Judge(), START, _v(ONE_OF_4), CLASS,
                                  _v(("pass", "pass", "timeout", "pass"), inconclusive=True))
    assert [n for n, _, _ in starts] == ["class-repaired", "start"]
    # not strictly better (a member that passed on the start fails): search_ai's own start first, as before
    starts = loop.fallback_starts(_Judge(), START, _v(ONE_OF_4), CLASS, _v(("fail", "pass", "pass", "pass")))
    assert [n for n, _, _ in starts] == ["start", "class-repaired"]


def test_an_inconclusive_search_start_is_skipped_and_the_next_start_still_runs() -> None:
    calls: list[str] = []

    def fallback(ws: Any, v: Any, left: float) -> Any:
        calls.append(ws.brep_path)
        if ws is CLASS:
            raise InconclusiveVerdict("a panel member failed for pool reasons")
        return _Result(_WS("from_start"), _v(("pass", "pass", "fail", "fail")))

    got, best, verdict, improved, why = loop._run_fallback(fallback, _Judge(), START, _v(ONE_OF_4), CLASS,
                                                           _v(THREE_OF_4), 2000.0, _Clock())
    assert calls == ["/fake/class.brep", "/fake/start.brep"]
    assert best is CLASS and not improved, "the 3-of-4 class state stands against a 2-of-4 search"
    assert "could not be judged" in why


def test_every_search_start_inconclusive_keeps_the_class_state_and_raises_nothing() -> None:
    def fallback(ws: Any, v: Any, left: float) -> Any:
        raise CheckerUnavailable("pool died")

    got, best, verdict, improved, why = loop._run_fallback(fallback, _Judge(), START, _v(ONE_OF_4), CLASS,
                                                           _v(THREE_OF_4), 2000.0, _Clock())
    assert got is None and best is CLASS and not improved
    assert why.endswith("no better than the class loop")


def test_a_kept_inconclusive_state_is_not_beaten_by_a_worse_search() -> None:
    """Ranked by its lower bound (3 of 4 measured), not below every measured state."""
    kept = _v(("pass", "pass", "timeout", "pass"), inconclusive=True)

    def fallback(ws: Any, v: Any, left: float) -> Any:
        return _Result(_WS("worse"), _v(("pass", "fail", "fail", "fail")))

    got, best, verdict, improved, why = loop._run_fallback(fallback, _Judge(), START, _v(ONE_OF_4), CLASS, kept,
                                                           2000.0, _Clock())
    assert best is CLASS and verdict is kept and not improved


def test_the_delivery_gate_ranks_a_kept_inconclusive_state_by_what_it_measured() -> None:
    kept = _v(("pass", "pass", "timeout", "pass"), inconclusive=True)
    stand_in = SimpleNamespace(changed=True, best=CLASS, best_verdict=kept)
    with pytest.raises(InconclusiveVerdict):
        S.deliverable(stand_in, _v(ONE_OF_4))
    assert S.deliverable(stand_in, _v(ONE_OF_4), score_fn=assemble.bound_score) is CLASS


def _ws() -> Workspace:
    ids = {"F1": "a", "B1": "c"}
    return Workspace(brep_path="/fake/a.brep", ids=ids, labels={}, history=[], original="/fake/o.brep",
                     indices={k: i for i, k in enumerate(ids, start=1)})


@pytest.mark.parametrize("handed, judged", [("conclusive", 0), ("inconclusive", 1), (None, 1)])
def test_the_search_takes_the_start_verdict_it_is_handed(handed: str | None, judged: int) -> None:
    full_calls: list[int] = []

    class _VV:
        clean = False

        def __init__(self, inconclusive: bool = False) -> None:
            self.inconclusive = inconclusive

    def full(*a: Any) -> Any:
        full_calls.append(1)
        return _VV()

    judge = S.Judge(cheap=lambda *a: _VV(), full=full, score=lambda v: (1, 0, 0.0, 0.0, 0), sites=lambda *a: [])
    given = None if handed is None else _VV(inconclusive=handed == "inconclusive")
    start = _ws()
    S.search(None, start, start.original, [], S.Budget(wall_s=5, ops=1, model_calls=0, model_usd=0.0),
             workers=1, judge=judge, patience=1, start_verdict=given)
    # the start is meshed again only when no conclusive verdict was handed in
    assert len(full_calls) == judged
