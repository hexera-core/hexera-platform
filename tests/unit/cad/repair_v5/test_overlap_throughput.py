"""CRS v5 overlap throughput on multi-body parts (fix 4 of the snap-nrm-202611290944 why-analysis), on fakes and pure
functions: a cluster of overlap pairs is played WHOLE first (one General Fuse, one guard, one check) and pair by pair
only when that fails; the pieces are given to bodies by volume and identity; the conformal pass resolves its clusters
the same way; and the loss guard's point-set screen spares a Boolean for a body whose faces were only split."""

from __future__ import annotations

from typing import Any

import pytest
from tests.unit.cad.repair_v4.test_b24_seq_arm import _local, _patched
from tests.unit.cad.repair_v5.test_conformal import _Judge, _Op, _Pool, _verdict, _ws
from tests.unit.cad.repair_v5.test_tournament import _WS, _apply, _defect, _volume

from meshpipeline.cad.repair_v4 import limits, seq
from meshpipeline.cad.repair_v4.loss_kernel import same_shape
from meshpipeline.cad.repair_v4.ops import REGISTRY
from meshpipeline.cad.repair_v4.workspace import Diff
from meshpipeline.cad.repair_v5 import conformal as C
from meshpipeline.cad.repair_v5 import loop
from meshpipeline.cad.repair_v5 import tournament as T
from meshpipeline.cad.repair_v5.overlap_kernel import piece_groups
from meshpipeline.cad.repair_v5.tournament import Guarded


def _cluster(n: int) -> Any:
    pairs = tuple((f"B{k}", f"B{k + 1}") for k in range(1, n + 1))
    return _defect("body_overlap", "overlap_self_intersection", "validity",
                   entities=tuple(sorted({b for p in pairs for b in p})), pairs=pairs)


def _menu(d: Any) -> Any:
    return loop.CLASS_REPAIRS[loop.table_key(d)]


# --- the tournament: whole cluster first ------------------------------------------------------------------------


def test_a_cluster_is_played_whole_first_and_one_win_fixes_every_pair() -> None:
    tried: list = []
    t = T.Tournament(menu_of=_menu, verify=lambda *a, **k: _local(), guard=_volume({}))
    counters, lines = seq.SeqCounters(), []
    with _patched(_apply(tried)):
        out = t(None, _WS(), _cluster(151), counters=counters, step=lines.append)
    assert [r for r, _ in tried] == [("resolve_cluster",)]          # ONE op for 151 pairs, no pair tournament
    assert t._games == 1 and out.brep_path.endswith("/resolve_cluster.brep")
    assert counters.pairs_fixed == 151 and counters.fixed == {"body_overlap": 1} and counters.kept_in_round == 1


def test_a_whole_cluster_that_does_not_survive_falls_back_to_the_pairs() -> None:
    def verify(pool: Any, before: Any, after: Any, defect: Any, touched: Any = None, **kw: Any) -> Any:
        return _local(gone="resolve_cluster" not in after.brep_path)
    tried: list = []
    t = T.Tournament(menu_of=_menu, verify=verify, guard=_volume({}))
    counters, lines = seq.SeqCounters(), []
    with _patched(_apply(tried)):
        t(None, _WS(), _cluster(2), counters=counters, step=lines.append)
    assert tried[0][0] == ("resolve_cluster",) and len({r for r, _ in tried[1:]}) > 1
    assert any("the whole cluster at once: no_survivor; pair by pair" in line for line in lines)
    assert counters.pairs_fixed == 2


def test_a_single_pair_is_not_played_whole() -> None:
    tried: list = []
    t = T.Tournament(menu_of=_menu, verify=lambda *a, **k: _local(), guard=_volume({}))
    with _patched(_apply(tried)):
        t(None, _WS(), _cluster(1), counters=seq.SeqCounters(), step=lambda line: None)
    assert ("resolve_cluster",) not in [r for r, _ in tried]


def test_the_whole_cluster_is_aimed_at_every_live_body_of_the_cluster() -> None:
    whole = _cluster(3)
    targets, params = seq.params_for("resolve_cluster", whole, live={"B1", "B2", "B4"})
    assert targets == ["B1", "B2", "B4"] and params == {}


# --- the kernel's rule: which body each piece goes to (pure) ----------------------------------------------------


def test_an_overlap_piece_goes_to_the_larger_body_so_the_smaller_is_cut() -> None:
    # pieces: A only, B only, A&B (10% of B): the shared piece stays with A, so B is cut by A
    groups, how = piece_groups([[0], [1], [0, 1]], [90.0, 89.0, 10.0], [100.0, 99.0], [], 0.5)
    assert groups == [0, 1, 0] and how == {"fused": [], "cut": 1}


def test_a_body_mostly_inside_another_is_fused_into_it_and_a_duplicate_is_dropped() -> None:
    # B is 80% inside A: one group; C duplicates A: one group too
    groups, how = piece_groups([[0], [0, 1], [1], [0, 2]], [100.0, 8.0, 2.0, 50.0], [158.0, 10.0, 50.0],
                               [(0, 2)], 0.5)
    assert set(groups) == {0} and how["fused"] == [[0, 1], [0, 2]]


def test_three_bodies_in_a_chain_resolve_every_pair_at_once() -> None:
    owners = [[0], [0, 1], [1], [1, 2], [2]]
    groups, how = piece_groups(owners, [50.0, 1.0, 50.0, 1.0, 80.0], [51.0, 52.0, 81.0], [], 0.5)
    assert groups == [0, 1, 1, 2, 2] and how["cut"] == 2


# --- the conformal pass: its clusters ---------------------------------------------------------------------------


def test_overlap_clusters_are_connected_components_most_pairs_first() -> None:
    got = C.overlap_clusters([("B1", "B2"), ("B5", "B6"), ("B2", "B3"), ("B3", "B1")])
    assert got == [(["B1", "B2", "B3"], 3), (["B5", "B6"], 1)]


def test_after_a_resolved_cluster_the_other_pairs_are_carried_not_re_measured() -> None:
    # B1+B2 were the cluster (resolved: B1 is now B9); the B3-B4 pair and its volumes move to the new indices
    diff = Diff(op="resolve_cluster", params={}, modified={"B1": ["B9"]}, generated={}, removed=[], declared_added=[],
                declared_removed=[], seconds=0.0)
    before, after = _ws(("B1", "B2", "B3", "B4")), _ws(("B2", "B3", "B4", "B9"), [diff], name="w1")
    measured = {"pairs": [{"a": 1, "b": 2, "gap_mm": 0.0, "overlap_mm3": 3.0},
                          {"a": 3, "b": 4, "gap_mm": 0.0, "overlap_mm3": 5.0}],
                "volumes": {"1": 10.0, "2": 20.0, "3": 30.0, "4": 40.0}, "truncated": ""}
    got = C.carry_pairs(measured, before, after, {"B1", "B2"})
    assert got["pairs"] == [{"a": 2, "b": 3, "gap_mm": 0.0, "overlap_mm3": 5.0}]
    assert got["volumes"] == {"2": 30.0, "3": 40.0}


# --- the pre-round budget: no guard or full check started past the pass's share ---------------------------------


class _Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def _pass(monkeypatch: pytest.MonkeyPatch, *, check_by_s: float, guard_s: float) -> Any:
    monkeypatch.setitem(REGISTRY, "tweak", _Op("tweak"))
    monkeypatch.setitem(REGISTRY, "conformalise", _Op("conformalise"))
    clock, guarded = _Clock(), []

    def guard(*a: Any) -> Guarded:
        guarded.append(1)
        clock.t += guard_s
        return Guarded(None, 0.0)

    judge, lines = _Judge(_verdict()), []
    cp = C.ConformalPass(judge=judge, original="o.step", guard=guard, clock=clock, check_by_s=check_by_s)
    got = cp(_Pool(), _ws(), _verdict(kinds=("edge_through_face",)), counters=seq.SeqCounters(), step=lines.append)
    return got, cp, guarded, judge, lines


def test_a_pass_past_its_share_starts_no_guard_and_no_full_check(monkeypatch: pytest.MonkeyPatch) -> None:
    got, cp, guarded, judge, lines = _pass(monkeypatch, check_by_s=0.0, guard_s=0.0)
    assert got is None and not guarded and judge.calls == 0
    assert cp.log.records[-1].result == "not_checked"
    assert any("no loss guard started" in line for line in lines)


def test_a_guard_that_runs_past_the_share_starts_no_full_check(monkeypatch: pytest.MonkeyPatch) -> None:
    got, _cp, guarded, judge, lines = _pass(monkeypatch, check_by_s=100.0, guard_s=150.0)
    assert got is None and guarded and judge.calls == 0
    assert any("no full check started" in line for line in lines)


def test_within_its_share_the_pass_is_guarded_and_judged(monkeypatch: pytest.MonkeyPatch) -> None:
    got, _cp, guarded, judge, _lines = _pass(monkeypatch, check_by_s=100.0, guard_s=10.0)
    assert got is not None and guarded and judge.calls == 1


class _SlowJudge:
    """A full check whose one kernel call takes `call_s` (clipped by the pool it is handed), then a clean verdict."""

    def __init__(self, clock: _Clock, call_s: float) -> None:
        self.clock, self.call_s, self.timeouts = clock, call_s, []

    def full(self, pool: Any, ws: Any, original: str) -> Any:
        class _Inner:
            def call(inner, fn: str, payload: dict, *, timeout_s: float) -> Any:  # noqa: N805
                self.timeouts.append(timeout_s)
                self.clock.t += min(self.call_s, timeout_s)
        pool._pool = _Inner() if hasattr(pool, "_pool") else pool
        pool.call("check_valid", {}, timeout_s=900.0)
        return _verdict()


def _clipped(monkeypatch: pytest.MonkeyPatch, call_s: float) -> Any:
    monkeypatch.setitem(REGISTRY, "tweak", _Op("tweak"))
    monkeypatch.setitem(REGISTRY, "conformalise", _Op("conformalise"))
    clock, lines = _Clock(), []
    judge = _SlowJudge(clock, call_s)
    cp = C.ConformalPass(judge=judge, original="o.step", guard=lambda *a: Guarded(None, 0.0), clock=clock,
                         check_by_s=50.0, end_s=100.0)
    got = cp(_Pool(), _ws(), _verdict(kinds=("edge_through_face",)), counters=seq.SeqCounters(), step=lines.append)
    return got, judge, lines


def test_a_full_check_that_reaches_the_pass_end_is_cut_and_the_pass_reverted(monkeypatch: pytest.MonkeyPatch) -> None:
    got, judge, lines = _clipped(monkeypatch, call_s=400.0)
    assert got is None and judge.timeouts == [100.0]                 # the 900 s call clipped to the pass's end
    assert any("the full check reached the pass's end" in line for line in lines)


def test_a_full_check_that_ends_in_time_judges_the_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    got, _judge, _lines = _clipped(monkeypatch, call_s=20.0)
    assert got is not None


def test_the_pre_round_budget_is_data_in_limits() -> None:
    assert loop.CONFORMAL_SHARE == limits.PRE_ROUND_STEPS_SHARE
    assert loop.CONFORMAL_CHECK_BY_SHARE == limits.PRE_ROUND_CHECK_BY_SHARE > limits.PRE_ROUND_STEPS_SHARE
    assert loop.CONFORMAL_END_SHARE == limits.PRE_ROUND_END_SHARE > limits.PRE_ROUND_CHECK_BY_SHARE


# --- the loss guard's point-set screen (pure) -------------------------------------------------------------------


def _shape(v: float = 1000.0, dx: float = 0.0, inertia: float = 1.0e5) -> tuple:
    return (v, (5.0 + dx, 5.0, 5.0), (inertia, inertia, inertia, 0.0, 0.0, 0.0), (dx, 0.0, 0.0, 10.0 + dx, 10.0, 10.0))


def test_a_body_whose_faces_were_only_split_passes_the_point_set_screen() -> None:
    assert same_shape(_shape(), _shape(v=1000.0 * (1 + 1e-12)))


def test_a_moved_shrunk_or_reshaped_body_does_not() -> None:
    assert not same_shape(_shape(), _shape(dx=1e-3))                    # moved 1e-3 mm on a 17 mm body
    assert not same_shape(_shape(), _shape(v=999.0))                     # lost volume
    assert not same_shape(_shape(), _shape(inertia=1.01e5))              # same volume and box, other shape
    assert not same_shape((0.0, (0, 0, 0), (0,) * 6, ()), _shape())       # nothing to compare


# --- the pass's pair Booleans: measured once, carried, chosen in the kernel ----------------------------------------


def test_after_a_pair_boolean_the_played_pair_is_dropped_and_the_rest_carried() -> None:
    # B1+B2 fused into B9 (both ids carry to it): B1-B3 and B2-B3 both become B9-B3, kept once; B1-B2 itself is gone
    diff = Diff(op="boolean_by_volume", params={}, modified={"B1": ["B9"], "B2": ["B9"]}, generated={}, removed=[],
                declared_added=[], declared_removed=[], seconds=0.0)
    before, after = _ws(("B1", "B2", "B3")), _ws(("B3", "B9"), [diff], name="w1")
    measured = {"pairs": [{"a": 1, "b": 2, "gap_mm": 0.0, "overlap_mm3": 9.0},
                          {"a": 1, "b": 3, "gap_mm": 0.0, "overlap_mm3": 5.0},
                          {"a": 2, "b": 3, "gap_mm": 0.0, "overlap_mm3": 4.0}],
                "volumes": {"1": 10.0, "2": 20.0, "3": 30.0}, "truncated": ""}
    got = C.carry_after_pair(measured, before, after, 1, 2)
    assert got["pairs"] == [{"a": 2, "b": 1, "gap_mm": 0.0, "overlap_mm3": 5.0}]


class _OverlapPool:
    """`v5_body_gaps`: three bodies, all three pairs overlapping (counts every measurement)."""

    def __init__(self) -> None:
        self.measures = 0

    def call(self, fn: str, payload: dict, *, timeout_s: float) -> Any:
        assert fn == "v5_body_gaps"
        self.measures += 1
        value = {"pairs": [{"a": 1, "b": 2, "gap_mm": 0.0, "overlap_mm3": 3.0},
                           {"a": 4, "b": 5, "gap_mm": 0.0, "overlap_mm3": 2.0}],
                 "volumes": {"1": 10.0, "2": 20.0, "4": 30.0, "5": 40.0}, "truncated": ""}
        return type("R", (), {"ok": True, "value": value})()


def test_the_pass_plays_every_pair_by_volume_in_the_kernel_without_re_measuring(
        monkeypatch: pytest.MonkeyPatch) -> None:
    bbv = _Op("boolean_by_volume")
    monkeypatch.setitem(REGISTRY, "boolean_by_volume", bbv)
    monkeypatch.setitem(REGISTRY, "resolve_cluster", _Op("resolve_cluster"))
    pool, lines = _OverlapPool(), []
    cp = C.ConformalPass(judge=_Judge(_verdict()), original="o.step", guard=lambda *a: Guarded(None, 0.0))
    got = cp(pool, _ws(("B1", "B2", "B3", "B4", "B5")), _verdict(hard=("body_overlap", "body_overlap")),
             counters=seq.SeqCounters(), step=lines.append)
    assert got is not None
    assert [t for t, _ in bbv.calls] == [["B1", "B2"], ["B4", "B5"]]      # largest overlap first, both played
    assert pool.measures == 1                                            # one measurement for the whole pass


def test_a_declined_cluster_splits_into_stars_and_a_hub_over_everything_is_halved() -> None:
    chain = [("B1", "B2"), ("B2", "B3"), ("B3", "B4"), ("B4", "B5")]
    parts = C.split_cluster(["B1", "B2", "B3", "B4", "B5"], chain)
    assert parts == [["B1", "B2", "B3"], ["B3", "B4", "B5"]]
    assert all(any({a, b} <= set(p) for p in parts) for a, b in chain)      # every pair in a part
    hub = [("B1", "B2"), ("B1", "B3"), ("B1", "B4"), ("B1", "B5")]
    assert C.split_cluster(["B1", "B2", "B3", "B4", "B5"], hub) == [["B1", "B2", "B3"], ["B1", "B4", "B5"]]
    assert C.split_cluster(["B1", "B2"], [("B1", "B2")]) == [["B1", "B2"]]


class _ClusterOp(_Op):
    """`resolve_cluster` that declines any cluster of more than `most` bodies."""

    def __init__(self, most: int) -> None:
        super().__init__("resolve_cluster")
        self.most = most

    def apply(self, pool: Any, ws: Any, targets: list, params: dict, *, timeout_s: float) -> Any:
        if len(targets) > self.most:
            self.calls.append((list(targets), dict(params)))
            return ws, Diff(op=self.name, params={"declined": "invalid_result"}, modified={}, generated={},
                            removed=[], declared_added=[], declared_removed=[], seconds=0.0)
        return super().apply(pool, ws, targets, params, timeout_s=timeout_s)


class _ChainPool:
    def call(self, fn: str, payload: dict, *, timeout_s: float) -> Any:
        value = {"pairs": [{"a": k, "b": k + 1, "gap_mm": 0.0, "overlap_mm3": 1.0} for k in range(1, 5)],
                 "volumes": {str(k): 10.0 for k in range(1, 6)}, "truncated": ""}
        return type("R", (), {"ok": True, "value": value})()


def test_a_cluster_the_general_fuse_declines_is_resolved_in_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    rc, bbv = _ClusterOp(most=3), _Op("boolean_by_volume")
    monkeypatch.setitem(REGISTRY, "resolve_cluster", rc)
    monkeypatch.setitem(REGISTRY, "boolean_by_volume", bbv)
    cp = C.ConformalPass(judge=_Judge(_verdict()), original="o.step", guard=lambda *a: Guarded(None, 0.0))
    got = cp(_ChainPool(), _ws(("B1", "B2", "B3", "B4", "B5")), _verdict(hard=("body_overlap",) * 4),
             counters=seq.SeqCounters(), step=[].append)
    assert got is not None
    assert [t for t, _ in rc.calls] == [["B1", "B2", "B3", "B4", "B5"], ["B1", "B2", "B3"], ["B3", "B4", "B5"]]
    assert bbv.calls == []                                           # no pair left for the pair Booleans
