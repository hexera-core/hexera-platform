"""CRS v5 blocker round 2 (shaft-in-bore, f9501251fb30 and its 6 copies): per-body answers reused between rounds.
No kernel, no mesher: the STEP writer, the panel runner and the cache are faked."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from meshpipeline.cad.repair_v4 import stages
from meshpipeline.cad.repair_v4.verdict import cache as C
from meshpipeline.cad.repair_v4.verdict import panel as P
from meshpipeline.cad.repair_v4.verdict.panel import MemberResult
from meshpipeline.cad.repair_v5 import per_body as PB


def _r(name: str, status: str = "pass", kind: str | None = None) -> MemberResult:
    return MemberResult(name, status, kind)  # type: ignore[arg-type]


class _Cache:
    def get(self, sha, config):
        return None

    def put(self, sha, config, results):
        pass


@pytest.fixture
def panel(monkeypatch):
    """brep path -> its STEP sha (`sha_of`), name -> the result the fake mesher gives (`answers`), every run logged."""
    sha_of: dict[str, str] = {}
    answers: dict[str, MemberResult] = {}
    runs: list[tuple[str, tuple[str, ...], float]] = []

    def run_panel(pool, step, members, *, timeout_s, doomed_cap_s=None, order=None):
        runs.append((step, tuple(m.name for m in members), timeout_s))
        return [answers.get(m.name, _r(m.name)) for m in members]

    monkeypatch.setattr(stages, "step_for", lambda pool, brep: brep)
    monkeypatch.setattr(C, "file_sha256", lambda path: sha_of[path])
    monkeypatch.setattr(C, "default_verdict_cache", lambda: _Cache())
    monkeypatch.setattr(C, "mesher_versions", lambda pool: {})
    monkeypatch.setattr(P, "run_panel", run_panel)
    monkeypatch.setattr(PB, "_DEFINITIVE", {})
    return sha_of, answers, runs


def test_definitive_is_a_pass_or_a_failure_about_the_geometry():
    assert PB.definitive(_r("gmsh_prod"))
    assert PB.definitive(_r("gmsh_prod", "fail", "overlapping_facets"))
    assert not PB.definitive(_r("netgen_occ", "fail", "capped_after_doom"))
    assert not PB.definitive(_r("gmsh_prod", "timeout", "timeout"))
    assert not PB.definitive(_r("gmsh_prod", "crashed", "infrastructure"))


def test_an_unchanged_body_is_not_meshed_again_in_the_next_round_whatever_its_slot(panel):
    sha_of, answers, runs = panel
    sha_of["/r1/body_3.brep"] = sha_of["/r2/body_3.brep"] = "same-geometry"
    answers["gmsh_prod"] = _r("gmsh_prod", "fail", "low_quality")
    first, cached = PB._mesh(None, "/r1/body_3.brep", ["gmsh_prod", "gmsh_alt"], timeout_s=15.0)
    assert not cached and len(runs) == 1
    again, cached = PB._mesh(None, "/r2/body_3.brep", ["gmsh_prod", "gmsh_alt"], timeout_s=40.0)
    assert cached and len(runs) == 1                       # round 2: another slot, same bytes -> no mesh
    assert [r.status for r in again] == [r.status for r in first]


def test_a_changed_body_is_meshed_again(panel):
    sha_of, _answers, runs = panel
    sha_of["/r1/body_7.brep"], sha_of["/r2/body_7.brep"] = "before", "after-the-split"
    PB._mesh(None, "/r1/body_7.brep", ["gmsh_default"], timeout_s=15.0)
    PB._mesh(None, "/r2/body_7.brep", ["gmsh_default"], timeout_s=15.0)
    assert len(runs) == 2


def test_an_undecided_answer_is_never_kept_and_only_that_member_runs_again(panel):
    sha_of, answers, runs = panel
    sha_of["/r1/b.brep"] = sha_of["/r2/b.brep"] = "g"
    answers["gmsh_prod"] = _r("gmsh_prod", "fail", "overlapping_facets")
    answers["netgen_occ"] = _r("netgen_occ", "fail", "capped_after_doom")
    PB._mesh(None, "/r1/b.brep", ["gmsh_prod", "netgen_occ"], timeout_s=30.0)
    answers["netgen_occ"] = _r("netgen_occ", "pass")
    got, cached = PB._mesh(None, "/r2/b.brep", ["gmsh_prod", "netgen_occ"], timeout_s=120.0)
    assert not cached
    # only Netgen ran, and under the doomed cap: the memo's gmsh_prod already failed the body
    assert runs[-1][1] == ("netgen_occ",) and runs[-1][2] == pytest.approx(60.0)
    assert [(r.name, r.status) for r in got] == [("gmsh_prod", "fail"), ("netgen_occ", "pass")]


def test_a_memo_without_a_step_hash_runs_the_members(panel, monkeypatch):
    _sha_of, _answers, runs = panel

    def boom(path):
        raise OSError("gone")

    monkeypatch.setattr(C, "file_sha256", boom)
    PB._mesh(None, "/x.brep", ["gmsh_prod"], timeout_s=10.0)
    PB._mesh(None, "/x.brep", ["gmsh_prod"], timeout_s=10.0)
    assert len(runs) == 2 and PB._DEFINITIVE == {}


def test_memo_keys_hold_the_member_config():
    a = SimpleNamespace(name="gmsh_prod", config={"algo": 1})
    b = SimpleNamespace(name="gmsh_prod", config={"algo": 4})
    assert PB._memo_key("s", a) != PB._memo_key("s", b)


# --- the conformal pre-pass is not re-run after a measured no-drop revert (loop.NoRepeatPass) --------------------

def _verdict(*, overlaps: int = 0, crossing: bool = True, hard: tuple[str, ...] = ()) -> SimpleNamespace:
    codes = [*(["body_overlap"] * overlaps), *hard]
    panel = [SimpleNamespace(name="gmsh_default", status="fail" if crossing else "pass",
                             error_kind="overlapping_facets" if crossing else None)]
    return SimpleNamespace(valid=SimpleNamespace(hard=[SimpleNamespace(code=c) for c in codes]), panel=panel,
                           clean=False)


class _Pass:
    """A fake ConformalPass: logs its final match with `result`, returns `got`."""

    def __init__(self, result: str, got=None) -> None:
        from meshpipeline.cad.repair_v5 import tournament as T

        self.log, self.result, self.got, self.calls = T.MatchLog(), result, got, 0

    def __call__(self, pool, ws, verdict, *, counters, step):
        from meshpipeline.cad.repair_v5 import conformal as Cf
        from meshpipeline.cad.repair_v5 import tournament as T

        self.calls += 1
        self.log.records.append(T.Match(Cf.TIER, Cf.TIER, "", Cf.TIER, Cf.TIER, [], True, "", "", "validity",
                                        self.result))
        return self.got


def test_a_pass_that_made_no_drop_is_not_run_again_on_the_same_failures():
    from meshpipeline.cad.repair_v5.loop import NoRepeatPass

    inner = _Pass("still_there")
    pre, lines = NoRepeatPass(inner), []
    assert pre(None, None, _verdict(), counters=None, step=lines.append) is None
    assert pre(None, None, _verdict(), counters=None, step=lines.append) is None
    assert inner.calls == 1 and "not run again" in lines[-1]


def test_the_pass_runs_again_when_an_overlap_or_crossing_was_added():
    from meshpipeline.cad.repair_v5.loop import NoRepeatPass

    inner = _Pass("still_there")
    pre = NoRepeatPass(inner)
    pre(None, None, _verdict(crossing=False), counters=None, step=lambda s: None)
    pre(None, None, _verdict(crossing=True), counters=None, step=lambda s: None)
    pre(None, None, _verdict(crossing=True, overlaps=1), counters=None, step=lambda s: None)
    assert inner.calls == 3


def test_an_unchecked_or_kept_pass_runs_again():
    from meshpipeline.cad.repair_v5.loop import NoRepeatPass

    for result in ("not_checked", "guard_refused", "new_defect"):
        inner = _Pass(result)
        pre = NoRepeatPass(inner)
        pre(None, None, _verdict(), counters=None, step=lambda s: None)
        pre(None, None, _verdict(), counters=None, step=lambda s: None)
        assert inner.calls == 2, result
    kept = _Pass("won", got=("ws", "verdict"))
    pre = NoRepeatPass(kept)
    assert pre(None, None, _verdict(), counters=None, step=lambda s: None) == ("ws", "verdict")
    pre(None, None, _verdict(), counters=None, step=lambda s: None)
    assert kept.calls == 2
