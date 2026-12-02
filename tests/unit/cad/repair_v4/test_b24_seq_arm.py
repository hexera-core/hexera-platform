# Responsibility: B24's sequential arm - the defect ordering, the rule table and its derivation from lane D's
#                 oracle rows, parameters read off the measurement, the pick (table vs AI), and the loop's rules.
# Boundaries: no OCCT and no pool. The judge, the sites and lane C's `verify_local` are injected.
from __future__ import annotations

from contextlib import contextmanager
from typing import Any

import pytest

from meshpipeline.cad.repair_v4 import seq
from meshpipeline.cad.repair_v4.types import Site


def _site(sid: str, kind: str = "invalid", *, entities: list[str] | None = None, graph: dict | None = None,
          failures: list[dict] | None = None) -> Site:
    g = dict(graph or {})
    if failures is not None:
        g["failures"] = failures
    return Site(id=sid, kind=kind, entities=entities or ["F1"], xyz=[], meshers_failing=[], dist_over_h=None,
                graph=g, view_png=None)


class _Finding:
    def __init__(self, code: str, entities: list[str]) -> None:
        self.code, self.entities = code, entities


class _Valid:
    def __init__(self, hard: list[_Finding]) -> None:
        self.hard, self.ok = hard, not hard


class _V:
    def __init__(self, hard: list[_Finding] | None = None, clean: bool = False) -> None:
        self.valid, self.clean = _Valid(hard or []), clean


def _local(gone: bool = True, new_hard: list[dict] | None = None, seconds: float = 0.0) -> Any:
    from meshpipeline.cad.repair_v4.local_verify import LocalResult
    return LocalResult(gone=gone, new_hard=new_hard or [], detail={}, seconds=seconds)


# --- ordering ------------------------------------------------------------------------------------------------

def test_validity_defects_are_repaired_before_any_mesher_defect_and_in_the_rulings_order() -> None:
    sites = [_site("S1", entities=["B1"], failures=[{"mesher": "gmsh_default", "error_kind": "overlapping_facets"}]),
             _site("S2", entities=["B2"])]
    verdict = _V([_Finding("open_shell", ["B2"]), _Finding("non_positive_volume", ["B1"])])
    got = [(d.kind, d.code) for d in seq.defects_of(verdict, sites)]
    assert got == [("validity", "non_positive_volume"), ("validity", "open_shell"), ("mesher", "overlapping_facets")]


def test_a_code_no_ruling_names_sorts_LAST_so_it_cannot_pre_empt_a_measured_one() -> None:
    sites = [_site("S1", entities=["B1"])]
    verdict = _V([_Finding("something_nobody_ranked", ["B1"]), _Finding("open_shell", ["B1"])])
    assert [d.code for d in seq.defects_of(verdict, sites)] == ["open_shell", "something_nobody_ranked"]


def test_one_defect_per_kind_and_site_however_many_meshers_report_it() -> None:
    site = _site("S1", failures=[{"mesher": "gmsh_default", "error_kind": "overlapping_facets"},
                                 {"mesher": "gmsh_prod", "error_kind": "overlapping_facets"},
                                 {"mesher": "valid", "error_kind": "ignored"}])
    defects = seq.defects_of(_V(), [site])
    assert [d.code for d in defects] == ["overlapping_facets"]
    assert defects[0].member == "gmsh_default"      # the member lane C's local check re-runs


# --- body_overlap clusters (owner note 1) --------------------------------------------------------------------

def test_a_CHAIN_of_overlapping_bodies_is_ONE_defect_with_its_pairs() -> None:
    """B1-B2 and B2-B3 interpenetrate: one cluster, two pairs. Repairing a pair changes what the next is
    measured on, and a cut aimed at one can push a clash onto the third body."""
    site = _site("S1", entities=["B1", "B2", "B3"],
                 graph={"clashes": [{"a": "B1", "b": "B2", "dist_mm": 0.4},
                                    {"a": "B2", "b": "B3", "dist_mm": 0.1}]})
    verdict = _V([_Finding("body_overlap", ["B1", "B2"]), _Finding("body_overlap", ["B2", "B3"])])
    [defect] = seq.defects_of(verdict, [site])
    assert defect.code == "body_overlap" and defect.kind == "validity"
    assert defect.entities == ("B1", "B2", "B3")
    assert defect.pairs == (("B1", "B2"), ("B2", "B3"))


def test_two_SEPARATE_overlaps_are_two_defects() -> None:
    site = _site("S1", entities=["B1", "B2", "B3", "B4"])
    verdict = _V([_Finding("body_overlap", ["B1", "B2"]), _Finding("body_overlap", ["B3", "B4"])])
    defects = seq.defects_of(verdict, [site])
    assert [d.pairs for d in defects] == [(("B1", "B2"),), (("B3", "B4"),)]


def test_a_pairs_OWN_measured_clash_is_what_its_line_reports() -> None:
    site = _site("S1", entities=["B1", "B2", "B3"],
                 graph={"clashes": [{"a": "B1", "b": "B2", "dist_mm": 0.4},
                                    {"a": "B2", "b": "B3", "dist_mm": 0.1}]})
    [defect] = seq.defects_of(_V([_Finding("body_overlap", ["B1", "B2"]),
                                  _Finding("body_overlap", ["B2", "B3"])]), [site])
    # each pair's own measured clash is on the defect and in its trace line, and both run at zero fuzzy
    assert defect.measurement["clash_by_pair"] == {"B1|B2": 0.4, "B2|B3": 0.1}
    assert "clash 0.1 mm" in seq.defect_line(defect, pair=("B2", "B3"))
    assert "clash 0.4 mm" in seq.defect_line(defect, pair=("B1", "B2"))
    assert seq.params_for("fuse", defect, pair=("B2", "B3"))[1]["fuzzy_mm"] == 0.0
# --- the rule table ------------------------------------------------------------------------------------------

def test_the_table_is_what_lane_Ds_rows_derive_ranked_by_DISTINCT_FILES() -> None:
    """Two files beat four winning paths in one file - LEAD-3's ruling, and B21c's reason for it."""
    rows = [
        {"label_family": "open_shell", "path": ["fuse"], "sha256": "a" * 64},
        {"label_family": "open_shell", "path": ["fuse"], "sha256": "a" * 64},
        {"label_family": "open_shell", "path": ["fuse"], "sha256": "a" * 64},
        {"label_family": "open_shell", "path": ["fuse"], "sha256": "a" * 64},
        {"label_family": "open_shell", "path": ["defeature", "run_stage"], "sha256": "b" * 64},
        {"label_family": "open_shell", "path": ["defeature", "run_stage"], "sha256": "c" * 64},
    ]
    assert seq.rule_table_from_winners(rows)["open_shell"][0] == ("defeature", "run_stage")


def test_a_gamed_win_and_one_an_arm_already_solves_are_not_in_the_table() -> None:
    rows = [{"label_family": "open_shell", "path": ["defeature"], "sha256": "a" * 64, "gaming": True},
            {"label_family": "open_shell", "path": ["fuse"], "sha256": "b" * 64, "solved_by_v4_arm": True}]
    assert seq.rule_table_from_winners(rows) == {}


# --- parameters ----------------------------------------------------------------------------------------------

def test_remove_smalls_width_comes_from_the_measured_face_not_a_ladder() -> None:
    defect = _defect("open_shell", entities=("F7",),
                     measurement={"narrowest_face": {"id": "F7", "width_mm": 0.4, "length_mm": 11.0}})
    targets, params = seq.params_for("remove_small", defect)
    assert targets == ["F7"]
    assert params["max_width_mm"] == pytest.approx(seq.REMOVE_SMALL_MARGIN * 11.4)


def test_the_fuzzy_value_is_ZERO_and_the_clash_only_selects_the_repair() -> None:
    """Lane D's oracle won body_overlap with fuzzy_mm 0.0 on every one of its 7 conformalise and 8 fuse files,
    and on 8c6a3f2186e7 - whose three pairs really do overlap, 308/458/24 mm3 measured - a 1.375 mm fuzzy made
    conformalise return cut_degenerate and fuse say "the bodies do not touch or overlap". A fuzzy that large
    moves the Boolean's own tolerance past the interface it was given. The clash picks and orders the repair
    and is reported in the trace; the Boolean runs at the kernel's tolerance."""
    defect = _defect("body_overlap", entities=("B1", "B2"),
                     measurement={"clash": {"a": "B1", "b": "B2", "dist_mm": 0.25}})
    for op in ("fuse", "conformalise"):
        _t, params = seq.params_for(op, defect)
        assert params["fuzzy_mm"] == 0.0


def test_a_defect_with_no_measurement_gets_NO_repair_rather_than_a_guessed_parameter() -> None:
    defect = _defect("open_shell", entities=())
    with pytest.raises(seq.NoParameters):
        seq.params_for("remove_small", defect)
    with pytest.raises(seq.NoParameters):
        seq.params_for("defeature", defect)


# --- the pick ------------------------------------------------------------------------------------------------

def _defect(code: str, kind: str = "validity", *, entities: tuple = ("F1",), **kw: Any) -> seq.Defect:
    return seq.Defect(id="S1", kind=kind, code=code, entities=entities, **kw)


def test_the_table_decides_where_it_has_a_leader_and_the_model_is_not_asked() -> None:
    asked: list[Any] = []
    pick = seq.pick_repair(_defect("edge_through_face"), ai_pick=lambda d, c: asked.append(d) or ("fuse",))
    assert pick.by == "table" and pick.repair == ("defeature",) and asked == []


def test_the_model_decides_only_on_a_TIE_and_only_among_the_tables_own_candidates() -> None:
    # a BODY defect, because body_overlap's entries are body ops and the entity-kind filter now runs first
    tied = _defect("body_overlap", entities=("B1", "B2"))
    pick = seq.pick_repair(tied, ai_pick=lambda d, c: ("fuse",))
    assert pick.by == "ai" and pick.repair == ("fuse",)
    # an answer that was not offered is ignored and the table's order stands
    other = seq.pick_repair(tied, ai_pick=lambda d, c: ("invent_something",))
    assert other.by == "table" and other.repair == ("conformalise",)


def test_an_empty_table_and_no_model_picks_NOTHING_rather_than_anything() -> None:
    pick = seq.pick_repair(_defect("a_kind_nobody_has_measured"))
    assert pick.repair is None and pick.by == "none"




# --- the loop ------------------------------------------------------------------------------------------------

class _Judge:
    """A fake judge over one integer: `labels['q']` is the panel-pass count, clean at 4."""

    def __init__(self) -> None:
        self.full_calls = 0

    def full(self, pool: Any, ws: Any, original: str) -> Any:
        self.full_calls += 1
        v = _V(clean=int(ws.labels.get("q", 0)) >= 4)
        v.q = int(ws.labels.get("q", 0))
        return v

    @staticmethod
    def score(v: Any) -> tuple:
        return (1, getattr(v, "q", 0), 0.0, 0.0, 0)


class _WS:
    def __init__(self, q: int = 0, name: str = "w0") -> None:
        self.labels, self.brep_path, self.original, self.history = {"q": q}, f"/fake/{name}.brep", "/fake/o.brep", []

    def fork(self) -> _WS:
        return self


@contextmanager
def _patched(apply: Any, relocate: Any = None) -> Any:
    """`seq.apply_repair` replaced (the loop's rules are what these tests are about, not the op layer), and
    `relocate` too: carrying ids across ops is lane C's, and these fakes have no real workspace to carry."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(seq, "apply_repair", apply)
        mp.setattr(seq, "relocate", relocate or (lambda pool, before, after, defect: defect))
        yield mp


def _bump(by: int = 1, name: str = "up") -> Any:
    """A repair that always applies and improves the part by `by`, carrying the REAL derived parameters so the
    trace line under test is the line the arm would really write."""
    def apply(pool: Any, ws: Any, repair: Any, defect: Any, *, timeout_s: float, pair: Any = None,
              run_stage: Any = None) -> Any:
        params = []
        for op in repair:
            try:
                params.append(seq.params_for(op, defect, pair=pair)[1])
            except seq.NoParameters:
                params.append({})
        return seq._Applied(_WS(int(ws.labels["q"]) + by, name=name), [], ("B1",), params)
    return apply


def _mesher_site() -> Site:
    return _site("S1", kind="invalid", entities=["F1"],
                 failures=[{"mesher": "gmsh_default", "error_kind": "edge_through_face"}],
                 graph={"nodes": [{"id": "F1", "area": 4.4, "min_width": 0.4}], "mesher_faces": ["F1"]})


def _run(site: Site | None = None, **kw: Any) -> tuple:
    judge = _Judge()
    start = _WS(0)
    out = seq.repair_sequentially(None, start, "o.step", judge=judge,
                                  sites_of=lambda pool, ws, v: [site or _mesher_site()],
                                  start_verdict=judge.full(None, start, "o.step"), **kw)
    return judge, out


def test_TWO_defects_in_a_round_cost_ONE_full_panel_between_them() -> None:
    """The arm's whole claim, and the headline number: FULL CHECKS PER FILE."""
    site = _site("S1", kind="invalid", entities=["F1"],
                 failures=[{"mesher": "gmsh_default", "error_kind": "edge_through_face"},
                           {"mesher": "gmsh_prod", "error_kind": "no_volume"}],
                 graph={"nodes": [{"id": "F1", "area": 4.4, "min_width": 0.4}], "mesher_faces": ["F1"]})
    with _patched(_bump(2)):
        _judge, out = _run(site, verify=lambda *a, **k: _local(seconds=0.25))
    assert sorted(out.counters.fixed) == ["edge_through_face", "no_volume"]
    assert out.counters.local_checks == 2 and out.counters.local_s == 0.5
    assert out.counters.full_checks == 1 and out.counters.rounds == 1
    assert out.verdict.clean and out.best.labels["q"] == 4


def test_a_local_pass_the_whole_part_panel_does_not_confirm_keeps_the_BETTER_state() -> None:
    with _patched(_bump(0, name="worse")):
        _judge, out = _run(verify=lambda *a, **k: _local())
    assert out.counters.rounds == 1 and out.counters.full_checks == 1
    assert out.best.brep_path == "/fake/w0.brep"


def test_the_arm_stops_at_its_round_cap_however_well_it_is_going() -> None:
    assert seq.MAX_ROUNDS == 5                     # raised from 3 by owner rule 2026-12-02
    with _patched(_bump(1)):                       # clean at q 4, so a cap of 3 shows the stop before it
        _judge, out = _run(verify=lambda *a, **k: _local(), max_rounds=3)
    assert out.counters.rounds == 3 and out.counters.full_checks == 3
    assert out.best.labels["q"] == 3 and not out.verdict.clean


def test_a_round_that_keeps_nothing_stops_and_pays_NO_panel() -> None:
    with _patched(_bump(1)):
        _judge, out = _run(verify=lambda *a, **k: _local(gone=False))
    assert out.counters.full_checks == 0 and out.counters.rounds == 1
    assert out.rounds[0].full_check == "not run: the round kept nothing"


def test_a_repair_that_breaks_something_else_is_NOT_kept() -> None:
    with _patched(_bump(1)):
        _judge, out = _run(verify=lambda *a, **k: _local(gone=True, new_hard=[{"code": "open_shell",
                                                                              "entities": ["B3"]}]))
    assert out.counters.fixed == {} and out.counters.skipped["edge_through_face"] == 1
    assert "new defect: open_shell on B3" in out.rounds[0].steps[-1]


def test_a_check_that_could_not_be_had_is_not_a_failed_repair_and_stops_the_alternatives() -> None:
    """`CheckerUnavailable` is infrastructure. The row must say the check could not be had, and the arm must not
    apply two more repairs that nothing will check either."""
    tried: list[Any] = []

    def apply(pool: Any, ws: Any, repair: Any, defect: Any, *, timeout_s: float, pair: Any = None,
              run_stage: Any = None) -> Any:
        tried.append(repair)
        return seq._Applied(_WS(1), [], ("B1",), [{}])

    def dead(*a: Any, **k: Any) -> Any:
        raise seq.CheckerUnavailable("the worker died")

    with _patched(apply):
        _judge, out = _run(verify=dead)
    assert len(tried) == 1
    assert out.counters.skipped_why["local_check_unavailable"] == 1 and out.counters.local_checks == 0
    assert "NOT CHECKED: CheckerUnavailable" in out.rounds[0].steps[-1]


def test_a_measured_local_FAILURE_moves_on_to_the_next_alternative() -> None:
    tried: list[Any] = []

    def apply(pool: Any, ws: Any, repair: Any, defect: Any, *, timeout_s: float, pair: Any = None,
              run_stage: Any = None) -> Any:
        tried.append(repair)
        return seq._Applied(_WS(1), [], ("B1",), [{}])

    with _patched(apply):
        _judge, out = _run(verify=lambda *a, **k: _local(gone=False))
    # `conformalise` is no longer among them: it is a BODY op and this defect carries a face, so the
    # entity-kind filter drops it before the cap rather than letting it waste an alternative
    assert tried == [("defeature",), ("defeature", "defeature"), ("defeature", "run_stage:bodies")]
    assert out.counters.local_checks == 3 and out.counters.skipped["edge_through_face"] == 1


# --- clusters, pair by pair (owner note 1) -------------------------------------------------------------------

def _cluster_site() -> Site:
    return _site("S1", kind="overlap", entities=["B1", "B2", "B3"],
                 graph={"clashes": [{"a": "B1", "b": "B2", "dist_mm": 0.4},
                                    {"a": "B2", "b": "B3", "dist_mm": 0.1}]})


def _cluster_run(verify: Any) -> Any:
    judge = _Judge()
    start = _WS(0)
    verdict = _V([_Finding("body_overlap", ["B1", "B2"]), _Finding("body_overlap", ["B2", "B3"])])
    verdict.q = 0
    return seq.repair_sequentially(None, start, "o.step", judge=judge,
                                   sites_of=lambda pool, ws, v: [_cluster_site()], start_verdict=verdict,
                                   verify=verify)


def test_one_bad_pair_is_skipped_WITHOUT_blocking_the_rest_of_the_cluster() -> None:
    seen: list[Any] = []

    def verify(pool: Any, before: Any, after: Any, defect: Any, touched: Any = None, *, pair: Any = None,
               timeout_s: float = 0.0) -> Any:
        seen.append(pair)
        return _local(gone=pair != ("B1", "B2"))      # the first pair cannot be repaired, the second can

    with _patched(_bump(1)):
        out = _cluster_run(verify)
    # every pair was attempted, and each was checked on its own
    assert [p for p in seen if p is not None] and ("B2", "B3") in seen
    assert out.counters.pairs_fixed == 1 and out.counters.pairs_skipped == 1
    # the cluster did not end repaired, and the row says so rather than counting a half-fixed part as fixed
    assert out.counters.fixed == {} and out.counters.skipped["body_overlap"] == 1
    assert "cluster partly repaired: 1 of 2 pairs" in out.rounds[0].steps[-1]


def test_a_cluster_whose_every_pair_goes_counts_as_ONE_fixed_defect() -> None:
    with _patched(_bump(2)):
        out = _cluster_run(lambda *a, **k: _local())
    assert out.counters.pairs_fixed == 2 and out.counters.pairs_skipped == 0
    assert out.counters.fixed == {"body_overlap": 1}


# --- the readable trace (owner note 2) -----------------------------------------------------------------------

def test_every_step_is_one_readable_line_defect_then_repair_then_local_result() -> None:
    with _patched(_bump(4, name="clean")):
        _judge, out = _run(verify=lambda *a, **k: _local(seconds=1.2))
    [line] = out.rounds[0].steps
    assert line == ("edge_through_face on F1 (narrowest face F1 0.4 mm, member gmsh_default) -> "
                    "defeature{source=located} [table: the top rule for 'edge_through_face'] -> gone (1.2 s)")
    assert out.lines()[0] == "round 1:"
    assert out.lines()[-1].startswith("  full check: clean, score (1, 4, 0.0, 0.0, 0), improved")


def test_the_line_says_WHICH_pair_of_a_cluster_and_its_own_measurement() -> None:
    with _patched(_bump(2)):
        out = _cluster_run(lambda *a, **k: _local(seconds=0.5))
    assert out.rounds[0].steps[0].startswith("body_overlap on B1+B2 (clash 0.4 mm) -> conformalise{")
    assert out.rounds[0].steps[1].startswith("body_overlap on B2+B3 (clash 0.1 mm) -> conformalise{")
    assert "fuzzy_mm=0" in out.rounds[0].steps[1]          # the Boolean runs at the kernel's own tolerance


def test_an_INCONCLUSIVE_verdict_stops_the_arm_and_says_so_rather_than_crashing() -> None:
    """Found by the first end-to-end run on a real part: this host has no netgen, so the panel came back
    inconclusive and `judge.score` refused it (by design) - and the arm crashed. An inconclusive verdict says
    nothing about the file, so it can neither rank a state nor end a round: the arm stops and the row counts it."""
    class _Inconclusive(_Judge):
        def score(self, v: Any) -> tuple:                      # type: ignore[override]
            from meshpipeline.cad.repair_v4.verdict.assemble import InconclusiveVerdict
            raise InconclusiveVerdict("a panel member failed for pool reasons")

    judge = _Inconclusive()
    start = _WS(0)
    out = seq.repair_sequentially(None, start, "o.step", judge=judge,
                                  sites_of=lambda pool, ws, v: [_mesher_site()],
                                  start_verdict=judge.full(None, start, "o.step"))
    assert out.best is start and out.rounds == []
    assert out.counters.inconclusive_verdicts == 1
    assert out.counters.skipped_why["start_verdict_inconclusive"] == 1


def test_a_defect_an_earlier_repair_took_WITH_IT_is_resolved_not_skipped() -> None:
    """Ops rename faces, so a defect diagnosed earlier in the round may no longer be locatable. The design's
    reading: re-check it, and if nothing of it is left, it was resolved by the earlier repair - not a failure
    and not a repair of its own. (The first end-to-end run hit the other half of this: the NEXT defect was
    refused for naming an id `remove_small` had replaced.)"""
    site = _site("S1", kind="invalid", entities=["F1"],
                 failures=[{"mesher": "gmsh_default", "error_kind": "edge_through_face"},
                           {"mesher": "gmsh_prod", "error_kind": "no_volume"}],
                 graph={"nodes": [{"id": "F1", "area": 4.4, "min_width": 0.4}], "mesher_faces": ["F1"]})
    judge = _Judge()
    start = _WS(0)
    with _patched(_bump(2), relocate=lambda pool, before, after, defect: None):
        out = seq.repair_sequentially(None, start, "o.step", judge=judge, sites_of=lambda pool, ws, v: [site],
                                      start_verdict=judge.full(None, start, "o.step"), max_rounds=1,
                                      verify=lambda *a, **k: _local())
    # the first defect was repaired; the second could not be located afterwards and is RESOLVED, not skipped
    assert out.counters.fixed == {"edge_through_face": 1}
    assert out.counters.resolved_by_earlier_repair == 1
    assert out.counters.skipped == {}
    assert "resolved_by_earlier_repair" in out.rounds[0].steps[-1]


def test_a_parameter_is_never_derived_from_an_id_the_workspace_no_longer_has() -> None:
    """The second end-to-end run's remaining bug: a measurement taken on the diagnosis state still named F11
    after `remove_small` replaced it, and `split_by_proximity` was refused for naming it. Derived parameters are
    filtered to the LIVE ids, and a defect with nothing live left is skipped rather than guessed at."""
    defect = _defect("low_quality", entities=("F11", "F12"),
                     measurement={"diagonal_mm": 250.0, "clash_by_pair": {"F11|F12": 0.4}})
    # with both ids live the pairs are handed over as measured
    _t, params = seq.params_for("split_by_proximity", defect, live={"F11", "F12"})
    assert params["face_pairs"] == [["F11", "F12"]]
    # with F11 replaced, the pair is dropped - and with nothing left there is no repair, not a guess
    with pytest.raises(seq.NoParameters, match="still live"):
        seq.params_for("split_by_proximity", defect, live={"F12", "F16"})
    with pytest.raises(seq.NoParameters, match="live any more"):
        seq.params_for("defeature", defect, live={"F16"})


def test_a_face_op_on_a_defect_that_re_located_onto_a_BODY_says_so() -> None:
    defect = _defect("low_quality", entities=("B1",))
    with pytest.raises(seq.NoParameters, match="re-located onto B1"):
        seq.params_for("reapproximate", defect, live={"B1"})


# --- B24 fix: layer 1 names solids, the workspace names bodies ------------------------------------------------

def test_a_mesher_defect_an_earlier_repair_CHANGED_is_re_checked_before_its_own_repair() -> None:
    """Shaft group (f9501251fb30): the split of the shaft's cylinder for its crossing also cleared gmsh_alt's low
    quality there; the low_quality defect, carried onto the split faces, was still played. Now a mesher defect whose
    own faces an earlier repair replaced is checked locally first: gone -> resolved, not played; still there -> played."""
    import dataclasses

    site = _site("S1", kind="invalid", entities=["F1"],
                 failures=[{"mesher": "gmsh_default", "error_kind": "edge_through_face"},
                           {"mesher": "gmsh_prod", "error_kind": "no_volume"}],
                 graph={"nodes": [{"id": "F1", "area": 4.4, "min_width": 0.4}], "mesher_faces": ["F1"]})

    def run(first_check_gone: bool) -> Any:
        judge, start, calls = _Judge(), _WS(0), []

        def verify(*a: Any, **k: Any) -> Any:
            calls.append(a[3].code)
            return _local(gone=first_check_gone if len(calls) == 2 else True)
        with _patched(_bump(2), relocate=lambda pool, before, after, d: dataclasses.replace(d, entities=("F9",))):
            out = seq.repair_sequentially(None, start, "o.step", judge=judge, sites_of=lambda pool, ws, v: [site],
                                          start_verdict=judge.full(None, start, "o.step"), max_rounds=1,
                                          verify=verify)
        return out, calls

    out, calls = run(first_check_gone=True)
    assert out.counters.fixed == {"edge_through_face": 1}
    assert out.counters.resolved_by_earlier_repair == 1
    assert calls == ["edge_through_face", "no_volume"]          # the second defect: one check, no repair
    assert "an earlier repair changed its faces" in out.rounds[0].steps[-1]
    out, calls = run(first_check_gone=False)
    assert out.counters.resolved_by_earlier_repair == 0
    assert out.counters.fixed == {"edge_through_face": 1, "no_volume": 1}
    assert calls == ["edge_through_face", "no_volume", "no_volume"]  # checked, still there, then repaired


class _WSIds:
    """The least workspace `body_ids_of` reads: stable id -> that entity's index in its kind's map."""

    def __init__(self, indices: dict[str, int]) -> None:
        self.indices = indices
        self.ids = dict.fromkeys(indices, "fp")
        self.labels, self.brep_path, self.original, self.history = {}, "/fake/w.brep", "/fake/o.brep", []


def test_a_layer1_solid_name_is_translated_to_the_workspace_BODY_id() -> None:
    """The wave-202611242007 bug: `valid_kernel` emits S1, S4 over its own solid list while the workspace names
    bodies B..., so every body defect was built with ids the workspace had never heard of and B26's live-id
    filter refused them - 18 of 52 steps, none of them after a kept repair."""
    ws = _WSIds({"B7": 1, "B9": 2, "B4": 3, "B2": 4, "F1": 1})
    mapped, unmapped = seq.body_ids_of(ws, ("S1", "S4"))
    assert mapped == ["B7", "B2"] and unmapped == []
    # a workspace id passes through untouched, whatever its kind
    assert seq.body_ids_of(ws, ("B9", "F1")) == (["B9", "F1"], [])


def test_a_layer1_name_the_workspace_cannot_place_is_reported_NOT_guessed() -> None:
    """A wrong body id would aim a cut at the wrong solid, which is worse than skipping the defect."""
    ws = _WSIds({"B7": 1})
    assert seq.body_ids_of(ws, ("S1", "S4", "Sx")) == (["B7"], ["S4", "Sx"])


def test_body_defects_are_built_with_workspace_ids_when_the_workspace_is_given() -> None:
    ws = _WSIds({"B7": 1, "B2": 4})
    site = _site("S1", kind="overlap", entities=["B7", "B2"])
    verdict = _V([_Finding("body_overlap", ["S1", "S4"])])
    [defect] = seq.defects_of(verdict, [site], ws)
    assert defect.entities == ("B2", "B7") and defect.pairs == (("B2", "B7"),)


def test_an_unmappable_body_defect_is_skipped_with_its_OWN_reason() -> None:
    """Never again indistinguishable from "the ids died in an earlier repair"."""
    ws = _WSIds({"B7": 1})
    site = _site("S1", kind="invalid", entities=["B7"])
    verdict = _V([_Finding("open_shell", ["S9"])])
    [defect] = seq.defects_of(verdict, [site], ws)
    assert defect.entities == () and defect.measurement["unmapped_layer1_entities"] == ["S9"]

    judge = _Judge()
    start = _WS(0)
    with _patched(_bump(1)):
        out = seq.repair_sequentially(None, start, "o.step", judge=judge,
                                      sites_of=lambda pool, w, v: [site], start_verdict=_V([_Finding("open_shell",
                                                                                                     ["S9"])]),
                                      verify=lambda *a, **k: _local())
    assert out.counters.skipped_why["layer1_entity_unmapped"] == 1
    assert "could not be mapped to a body" in out.rounds[0].steps[0]


# --- B24 fix: a removal is sized only from a face that is actually a sliver -----------------------------------

def test_a_removal_is_NOT_sized_from_a_face_that_is_not_narrow() -> None:
    """Wave 202611242007 derived limits of 1211 mm and 974 mm from `area/width` on big faces and the op declined
    all 13 ("nothing at or under X mm to remove"). The det sweep's margin rule only ever applied to slivers."""
    wide = _defect("overlapping_facets", entities=("F7",),
                   measurement={"narrowest_face": {"id": "F7", "width_mm": 40.0, "length_mm": 120.0}})
    with pytest.raises(seq.NoParameters, match="nothing here is a sliver"):
        seq.params_for("remove_small", wide)


def test_a_removal_limit_LARGER_THAN_THE_PART_is_refused_as_a_derivation_bug() -> None:
    huge = _defect("overlapping_facets", entities=("F7",),
                   measurement={"diagonal_mm": 250.0,
                                "narrowest_face": {"id": "F7", "width_mm": 0.5, "length_mm": 1100.0}})
    with pytest.raises(seq.NoParameters, match="larger than the part"):
        seq.params_for("remove_small", huge)
    # and a real sliver on the same part still sizes one
    fine = _defect("overlapping_facets", entities=("F7",),
                   measurement={"diagonal_mm": 250.0,
                                "narrowest_face": {"id": "F7", "width_mm": 0.4, "length_mm": 11.0}})
    assert seq.params_for("remove_small", fine)[1]["max_width_mm"] == pytest.approx(1.05 * 11.4)


def test_low_quality_now_leads_with_the_repair_that_actually_applied() -> None:
    """`reapproximate` declined no_valid_face on all 10 real attempts; `split_by_proximity` made every fix."""
    assert seq.RULE_TABLE["low_quality"][0] == ("split_by_proximity",)


# --- a repair that cannot be applied is a skipped DEFECT, never a lost file -----------------------------------

def test_the_workspaces_own_history_check_is_a_SKIP_not_an_excluded_file() -> None:
    """Wave 202611242110 excluded 0051_00518960 in BOTH seq arms on a ValueError from `workspace._check_record`
    - after the arm had already repaired two pairs of that cluster. The whole file was thrown away over the
    third defect: the expensive work done and the result discarded by a cheap step at the end."""
    def apply(pool: Any, ws: Any, repair: Any, defect: Any, *, timeout_s: float, pair: Any = None,
              run_stage: Any = None) -> Any:
        raise ValueError("history row for E583 has fingerprint 'edge:8e9a' but the workspace holds "
                         "'edge:e181': the record is for a different shape")

    with _patched(apply):
        _judge, out = _run(verify=lambda *a, **k: _local())
    assert out.counters.skipped_why["record_mismatch"] == 3          # one per alternative, then on to the next
    assert out.counters.skipped["edge_through_face"] == 1
    assert "not applied: record_mismatch" in out.rounds[0].steps[0]


def test_the_arms_OWN_refusal_is_still_told_apart_from_the_workspaces() -> None:
    """`NoParameters` is this arm refusing to invent a number; `record_mismatch` is the workspace saying its own
    ids no longer describe its BREP. Opposite meanings about whose fault it is, so they stay distinct keys."""
    assert seq.apply_failure_reason(seq.NoParameters("no measured width")) == "NoParameters"
    assert seq.apply_failure_reason(ValueError("history row for E1 ... the record is for a different shape")) \
        == "record_mismatch"
    assert seq.apply_failure_reason(ValueError("history record is missing ['entities']")) == "record_malformed"
    from meshpipeline.cad.repair_v4.ops import OpDeclined
    assert seq.apply_failure_reason(OpDeclined("no_change")) == "OpDeclined"


# --- the entity-kind filter runs BEFORE the alternatives cap --------------------------------------------------

def test_a_BODY_defect_is_offered_the_body_op_the_cap_used_to_hide() -> None:
    """self_intersection's table is (defeature), (defeature, conformalise), (defeature, fuse), (conformalise),
    and MAX_ALTERNATIVES is 3 - so plain conformalise, its one body op and a measured oracle winner, was never
    reached. Wave 202611242110 relocated both of that kind's defects onto BODIES and all six attempts failed on
    face ops while the repair that could have applied sat at index 3."""
    body = _defect("self_intersection", entities=("B2",))
    pick = seq.pick_repair(body)
    assert pick.repair == ("conformalise",) and pick.by == "table"
    # and the face-op entries are not merely ranked lower, they are not candidates at all
    assert all("defeature" not in r for r in pick.candidates)


def test_a_FACE_defect_of_the_same_kind_still_gets_the_face_ops() -> None:
    face = _defect("self_intersection", entities=("F9",))
    pick = seq.pick_repair(face)
    assert pick.repair == ("defeature",)
    assert ("conformalise",) not in pick.candidates      # a body op has no body to aim at here


def test_can_aim_fails_SHUT_on_an_op_it_has_no_rule_for() -> None:
    assert not seq.can_aim("an_op_nobody_declared", _defect("self_intersection", entities=("B2",)))
    assert seq.can_aim("run_stage:bodies", _defect("brep_invalid", entities=()))   # the macro needs no targets
    assert seq.can_aim("split_by_proximity", _defect("low_quality", entities=("B1",)))  # whole-part op


def test_low_qualitys_demotion_is_evidence_now_and_the_rollback_entry_is_UNTOUCHED() -> None:
    assert seq.RULE_TABLE["low_quality"] == (("split_by_proximity",), ("reapproximate",))
    # LEAD-3: C23's `split_aligned` now LEADS overlapping_facets - it is the op for the MEASURED mechanism of the
    # kind (nearby curved faces whose discretisations cross; on f9501251fb30 all three gmsh members stopped failing
    # boundary recovery). The cheap-score rollback entry is NOT demoted relative to its alternatives - it applied
    # 4 of 9 in 2110 and 3 of 9 in 2007, so it stays ahead of every remove_small entry; a new leader is not a
    # demotion. Both halves are pinned so neither lane's intent can be lost in a merge again.
    table = seq.RULE_TABLE["overlapping_facets"]
    assert table[0] == ("split_aligned",)
    assert table[1] == ("split_angle", "run_stage:condition")
    assert table.index(("split_angle", "run_stage:condition")) < table.index(("remove_small", "split_angle"))


# --- v5 step 5: layer 1's FACE and EDGE names are kernel indices too -----------------------------------------

def test_a_layer1_face_or_edge_name_is_translated_by_INDEX_not_passed_through() -> None:
    """Layer-1 `F2` is the 2nd face in map order; workspace `F2` is whatever was minted 2nd. Passing it through
    aimed tighten_tolerances/split_closed/edge ops at the wrong entity."""
    ws = _WSIds({"B7": 1, "F9": 2, "F2": 5, "E30": 2, "E2": 1})
    assert seq.layer1_ids(ws, ("F2", "E2", "S1")) == (["F9", "E30", "B7"], [])
    # a shell has no workspace id; an index the workspace does not have is refused, not guessed
    assert seq.layer1_ids(ws, ("H1", "F7", "E3")) == ([], ["H1", "F7", "E3"])


def test_a_retired_id_is_never_the_translation() -> None:
    ws = _WSIds({"F9": 2})
    ws.ids = {}                     # F9 still has an index on record but is no longer live
    assert seq.layer1_ids(ws, ("F2",)) == ([], ["F2"])


def test_a_brep_invalid_defect_carries_workspace_face_and_edge_ids() -> None:
    ws = _WSIds({"B7": 1, "F9": 2, "E30": 2})
    site = _site("S1", kind="invalid", entities=["F9"])
    [defect] = seq.defects_of(_V([_Finding("brep_invalid", ["S1", "F2", "E2"])]), [site], ws)
    assert defect.entities == ("B7", "F9", "E30")
    _t, params = seq.params_for("tighten_tolerances", defect)
    assert set(_t) == {"B7", "F9", "E30"}


def test_a_shell_only_finding_is_a_whole_part_defect_not_an_unmapped_one() -> None:
    ws = _WSIds({"B7": 1})
    [defect] = seq.defects_of(_V([_Finding("brep_invalid", ["H1"])]), [_site("S1", entities=["B7"])], ws)
    assert defect.entities == () and "unmapped_layer1_entities" not in defect.measurement


def test_located_points_are_read_from_the_sites_point_dicts() -> None:
    """sites.py stores a site's located mesher notes as dicts with an `xyz` key; `seq._points` read them as triples
    and dropped every one (v5 round 2, fix E). Both shapes must come through."""
    from types import SimpleNamespace

    from meshpipeline.cad.repair_v4 import seq

    site = SimpleNamespace(graph={"points": [{"xyz": [1.0, 2.0, 3.0], "entity": "F1"}, {"xyz": None}]}, xyz=[])
    assert seq._points(site) == ((1.0, 2.0, 3.0),)
    bare = SimpleNamespace(graph={}, xyz=[(4.0, 5.0, 6.0)])
    assert seq._points(bare) == ((4.0, 5.0, 6.0),)
