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


# --- siblings: the same feature elsewhere in the body (tournament.siblings / widen / _with_siblings) ---------------

def _fillet(area: float) -> dict:
    return {"type": "Cylinder", "area_mm2": area, "width_mm": 4.6, "aspect": 15.0, "min_radius_mm": 3.175,
            "span_deg": 90.0}


def _housing() -> tuple[dict, list[dict], dict]:
    """f9501251fb30's housing B7: the diagnosed fillet pair F370-F376 and its mirror F380-F382 (same cylinders,
    same areas), one dissimilar crossing pair, one pair at another member."""
    faces = {"F370": _fillet(319.3), "F376": _fillet(302.5), "F380": _fillet(319.3), "F382": _fillet(302.5),
             "F10": {"type": "Plane", "area_mm2": 5000.0, "width_mm": 50.0},
             "F11": {"type": "Plane", "area_mm2": 4000.0, "width_mm": 40.0},
             "F390": _fillet(319.0), "F391": _fillet(302.0)}
    rows = [{"a": "F370", "b": "F376", "relation": "adjacent", "by_member": {"gmsh_default": 1}},
            {"a": "F380", "b": "F382", "relation": "adjacent", "by_member": {"gmsh_default": 1}},
            {"a": "F10", "b": "F11", "relation": "adjacent", "by_member": {"gmsh_default": 3}},
            {"a": "F390", "b": "F391", "relation": "adjacent", "by_member": {"gmsh_prod": 2}}]
    cause = {"kind": "sliver", "relation": "adjacent", "pair": ["F370", "F376"], "aim": ["F370", "F376"],
             "watch": ["F370", "F376"], "h_mm": 34.77, "turn_faces": ["F370", "F376"],
             "op_params": {"split_turn": {"max_deg": 22.5}}, "op_targets": {"split_turn": ["F370", "F376"]},
             "faces": {"F370": faces["F370"], "F376": faces["F376"]}}
    return cause, rows, faces


def test_the_mirrored_pair_is_a_sibling_and_dissimilar_or_other_member_pairs_are_not():
    from meshpipeline.cad.repair_v5 import tournament as T

    cause, rows, faces = _housing()
    got = T.siblings(cause, rows, faces, member="gmsh_default")
    assert [(r["a"], r["b"]) for r in got] == [("F380", "F382")]
    # areas off by more than the tolerance: not a copy
    faces["F380"] = _fillet(400.0)
    assert T.siblings(cause, rows, faces, member="gmsh_default") == []


def test_widen_aims_every_op_at_both_copies():
    from meshpipeline.cad.repair_v4.local_verify import Defect
    from meshpipeline.cad.repair_v4.seq import params_for
    from meshpipeline.cad.repair_v5 import tournament as T

    cause, rows, faces = _housing()
    d = Defect("S@F298@alone:B7", "mesher", "overlapping_facets", ("F298",), member="gmsh_default",
               cls="facet_crossing_local", cause=cause, rule="r",
               measurement={"alone": {"what": "body", "bodies": ["B7"], "h_mm": 34.77}})
    assert T.wants_siblings(d)
    wide = T.widen(d, [rows[1]], faces)
    assert wide.cause["siblings"] == [["F380", "F382"]] and not T.wants_siblings(wide)
    assert set(wide.cause["watch"]) == {"F370", "F376", "F380", "F382"}
    targets, params = params_for("split_turn", wide)
    assert set(targets) == {"F370", "F376", "F380", "F382"} and params["max_deg"] <= 22.5
    assert set(params_for("defeature", wide)[0]) == {"F370", "F376", "F380", "F382"}
    assert d.cause["watch"] == ["F370", "F376"]          # the diagnosed defect is untouched


def _tournament(finder, outcomes):
    from meshpipeline.cad.repair_v5 import tournament as T

    t = T.Tournament(menu_of=lambda d: (), verify=None, sibling_finder=finder)  # type: ignore[arg-type]
    played: list = []

    def play(pool, ws, defect, *, counters, step, pair=None):
        played.append(defect)
        return outcomes[len(played) - 1]

    t.play = play  # type: ignore[method-assign]
    return t, played


def _alone_defect():
    from meshpipeline.cad.repair_v4.local_verify import Defect

    cause, _rows, _faces = _housing()
    return Defect("S@F298@alone:B7", "mesher", "overlapping_facets", ("F298",), member="gmsh_default",
                  cls="facet_crossing_local", cause=cause, rule="r",
                  measurement={"alone": {"what": "body", "bodies": ["B7"], "h_mm": 34.77}})


def test_with_siblings_plays_the_widened_defect_and_falls_back_to_the_diagnosed_one():
    from meshpipeline.cad.repair_v5 import tournament as T

    d = _alone_defect()
    _cause, rows, faces = _housing()
    wide = T.widen(d, [rows[1]], faces)
    # the widened one wins: the diagnosed one is not played
    t, played = _tournament(lambda pool, ws, x: wide, [("won-state", "")])
    assert t._with_siblings(None, "ws", d, counters=None, step=lambda s: None) == ("won-state", "")
    assert played == [wide]
    # nothing survived widened: the diagnosed defect gets its own tournament
    t, played = _tournament(lambda pool, ws, x: wide, [(None, "no_survivor"), ("narrow-state", "")])
    assert t._with_siblings(None, "ws", d, counters=None, step=lambda s: None) == ("narrow-state", "")
    assert played == [wide, d]
    # the slice stopped it: no second tournament
    t, played = _tournament(lambda pool, ws, x: wide, [(None, T.SLICE)])
    assert t._with_siblings(None, "ws", d, counters=None, step=lambda s: None) == (None, T.SLICE)
    assert played == [wide]


def test_with_siblings_leaves_other_defects_and_failed_measurements_alone():
    from meshpipeline.cad.repair_v5 import tournament as T

    def boom(pool, ws, x):
        raise RuntimeError("kernel")

    d = _alone_defect()
    t, played = _tournament(boom, [("s", "")])
    lines: list[str] = []
    assert t._with_siblings(None, "ws", d, counters=None, step=lines.append) == ("s", "")
    assert played == [d] and "siblings not measured" in lines[0]
    whole = dataclasses_replace(d, measurement={})
    assert not T.wants_siblings(whole)


def dataclasses_replace(d, **kw):
    import dataclasses

    return dataclasses.replace(d, **kw)


# --- carry-on: a round that fixed defects and moved the whole-part failure starts the next round (seq) -------------

class _SeqJudge:
    """ws = SimpleNamespace(labels={...}): `fails_at` names where the one failing member fails (None: clean)."""

    def full(self, pool, ws, original):
        at = ws.labels["fails_at"]
        panel = [SimpleNamespace(name="gmsh_default", status="pass" if at is None else "fail",
                                 error_kind=None if at is None else "overlapping_facets",
                                 message="" if at is None else f"overlapping facets on {at}", min_sicn=None)]
        return SimpleNamespace(valid=SimpleNamespace(ok=True, hard=[]), panel=panel, clean=at is None)

    @staticmethod
    def score(v):
        return (1, sum(m.status == "pass" for m in v.panel), -1.0, 0.0, 0)


def _ws(name: str, fails_at, dev: float = 0.0):
    return SimpleNamespace(labels={"fails_at": fails_at, "dev": dev}, brep_path=f"/x/{name}.brep", history=[],
                           ids={}, indices={})


def _seq(steps: list, cleared: bool = False):
    """Run the loop over a scripted sequence of states: each round's one defect is 'fixed' into the next state (or,
    `cleared`, its crossing cleared: kept as MOVED progress, never counted fixed)."""
    from meshpipeline.cad.repair_v4 import seq as Q
    from meshpipeline.cad.repair_v4.local_verify import Defect

    states = iter(steps[1:])

    def repair(pool, ws, defect, *, counters, step):
        if cleared:
            counters.tally("skipped", defect)
            counters.crossings_cleared += 1
        else:
            counters.tally("fixed", defect)
        counters.kept_in_round += 1
        return next(states)

    def diagnose(pool, ws, verdict, sites, defects):
        return [Defect(f"S@{ws.labels['fails_at']}", "mesher", "overlapping_facets", ("F1",), member="gmsh_default",
                       cls="facet_crossing_local")]

    judge = _SeqJudge()
    return Q.repair_sequentially(None, steps[0], "o.step", judge=judge, sites_of=lambda pool, ws, v: [],
                                 start_verdict=judge.full(None, steps[0], "o"), diagnose=diagnose,
                                 repair_defect=repair, max_rounds=3)


def test_a_round_that_moved_the_failure_carries_on_and_the_next_round_cleans_the_part():
    # the shaft fixed in round 1 (the part now fails at the housing: same score), the housing in round 2: clean
    out = _seq([_ws("w0", "B2"), _ws("w1", "B7", dev=0.1), _ws("w2", None, dev=0.2)])
    assert out.counters.rounds == 2 and out.verdict.clean and out.best.brep_path == "/x/w2.brep"
    assert "carried on" in out.rounds[0].full_check


def test_a_round_that_left_the_failure_where_it_was_stops_and_keeps_the_better_state():
    out = _seq([_ws("w0", "B7"), _ws("w1", "B7", dev=0.1), _ws("w2", None)])
    assert out.counters.rounds == 1 and out.best.brep_path == "/x/w0.brep"


def test_a_carried_round_that_ends_no_better_delivers_the_floor():
    out = _seq([_ws("w0", "B2"), _ws("w1", "B7"), _ws("w2", "B7"), _ws("w3", "B7")])
    # round 1 carried (the failure moved), round 2 left it where it was: stop; the start stays the best
    assert out.counters.rounds == 2 and out.best.brep_path == "/x/w0.brep"


def test_carry_on_ties_only_on_validity_passes_and_sicn():
    from meshpipeline.cad.repair_v4.seq import carry_on_from

    assert carry_on_from((1, 0, -1.0, 0.0, 0), (1, 0, -1.0, -0.4, -3))
    assert not carry_on_from((1, 1, -1.0, 0.0, 0), (1, 0, -1.0, 0.0, 0))


def test_a_member_the_doomed_cap_cut_is_not_meshed_body_by_body():
    v = SimpleNamespace(panel=[_r("netgen_occ", "fail", "capped_after_doom"), _r("gmsh_default", "fail",
                                                                                  "overlapping_facets"),
                               _r("gmsh_alt", "crashed", "infrastructure"), _r("gmsh_prod")])
    assert PB.failing_members(v) == ["gmsh_default"]


# --- tiny edges: collapse_edge aimed at a body's edges far under e when the cause gives it nothing ------------------

def _lq_defect(**cause):
    from meshpipeline.cad.repair_v4.local_verify import Defect

    base = {"kind": "sliver", "aim": ["F417", "F418"], "fault": {"e_mm": 4.371}, "max_dev_mm": 4.371,
            "feature_deg": 30.0}
    return Defect("S@F298@alone:B7", "mesher", "low_quality", ("F298",), member="gmsh_prod", cls="low_quality",
                  cause={**base, **cause}, rule="r",
                  measurement={"alone": {"what": "body", "bodies": ["B7"], "h_mm": 34.77}})


def test_tiny_edges_are_wanted_once_for_a_body_defect_with_collapse_edge_on_its_menu():
    from meshpipeline.cad.repair_v5 import quality as QL
    from meshpipeline.cad.repair_v5 import tournament as T

    assert T.wants_tiny_edges(_lq_defect(), QL.SLIVER_LADDER)
    # lane B (e63710eae340): a cause that already aims something still gets its body's tiny edges looked for
    assert T.wants_tiny_edges(_lq_defect(ends=["E5"]), QL.SLIVER_LADDER)
    assert T.wants_tiny_edges(_lq_defect(aim=["E5"]), QL.SLIVER_LADDER)
    assert not T.wants_tiny_edges(_lq_defect(tiny_edges=["E860"]), QL.SLIVER_LADDER)
    assert not T.wants_tiny_edges(_lq_defect(), (("merge_sliver",),))
    whole = dataclasses_replace(_lq_defect(), measurement={})
    assert not T.wants_tiny_edges(whole, QL.SLIVER_LADDER)


def test_the_housing_tiny_edges_become_collapse_edges_ends():
    from meshpipeline.cad.repair_v4.seq import aim_reason, params_for
    from meshpipeline.cad.repair_v5 import quality as QL
    from meshpipeline.cad.repair_v5 import tournament as T

    def edge(sid, length, faces):
        return QL.QualityFault("small_edge", sid, length / 4.371, "", faces=faces,
                               measured={"length_mm": length, "e_mm": 4.371})

    faults = [edge("E860", 0.0669, ("F314", "F456")), edge("E1215", 0.1992, ("F424", "F431")),
              edge("E1140", 0.611, ("F397", "F424")),        # 0.14 e: small, not tiny
              edge("E63", 0.1294, ("F30", "F33"))]           # tiny, on another body
    got = T.tiny_edges(faults, {"F314", "F456", "F424", "F431", "F397"}, 4.371)
    assert [f.entity for f in got] == ["E860", "E1215"]
    d = _lq_defect()
    assert aim_reason("collapse_edge", d) is not None
    aimed = T.aim_tiny_edges(d, got)
    assert aim_reason("collapse_edge", aimed) is None
    targets, params = params_for("collapse_edge", aimed)
    assert targets == ["E860", "E1215"] and params["max_length_mm"] == pytest.approx(0.1992 * QL.SIZE_MARGIN)
    # the other rungs are aimed as before
    assert params_for("merge_sliver", aimed)[0] == ["F417", "F418"]


def test_the_tiny_edges_join_what_the_cause_already_aims():
    # e63710eae340 round 2: the sliver site's own ends (E103, 2.1 mm) and a small_edge site's aimed edge stay; the
    # body's tiny edges go first; the size is the larger of the two
    from meshpipeline.cad.repair_v4.seq import params_for
    from meshpipeline.cad.repair_v5 import quality as QL
    from meshpipeline.cad.repair_v5 import tournament as T

    tiny = [QL.QualityFault("small_edge", sid, n / 4.371, "", faces=("F1",), measured={"length_mm": n})
            for sid, n in (("E860", 0.0669), ("E1215", 0.1992))]
    sliver = T.aim_tiny_edges(_lq_defect(ends=["E103"], max_length_mm=2.2), tiny)
    targets, params = params_for("collapse_edge", sliver)
    assert targets == ["E860", "E1215", "E103"] and params["max_length_mm"] == 2.2
    edge = T.aim_tiny_edges(_lq_defect(kind="small_edge", aim=["E860"], max_length_mm=0.0703), tiny)
    targets, params = params_for("collapse_edge", edge)
    assert targets == ["E860", "E1215"]
    assert params["max_length_mm"] == pytest.approx(0.1992 * QL.SIZE_MARGIN)


def test_a_widened_defect_is_played_with_its_pure_splits_only():
    from meshpipeline.cad.repair_v5 import quality as QL
    from meshpipeline.cad.repair_v5 import tournament as T

    d = _alone_defect()
    _cause, rows, faces = _housing()
    wide = T.widen(d, [rows[1]], faces)
    assert T.sibling_menu(wide, QL.SLIVER_LADDER) == (("split_turn",),)
    assert T.sibling_menu(d, QL.SLIVER_LADDER) == QL.SLIVER_LADDER
    brief = T.Brief(wide, T.sibling_menu(wide, QL.SLIVER_LADDER), None)  # type: ignore[arg-type]
    assert [e.repair for e in T.rule_seed(brief)] == [("split_turn",)]


def test_a_crossing_fix_that_leaves_a_quality_failure_is_progress_not_still_there():
    from meshpipeline.cad.repair_v5 import tournament as T

    d = _alone_defect()
    ok = {"member": "gmsh_default", "member_status": "fail", "member_error_kind": "low_quality",
          "predicted_after": {"gmsh_default": 0, "gmsh_prod": 0}}
    assert T.crossing_cleared(d, ok)
    assert not T.crossing_cleared(d, {**ok, "member_error_kind": "overlapping_facets"})
    assert not T.crossing_cleared(d, {**ok, "predicted_after": {"gmsh_default": 2}})
    assert not T.crossing_cleared(d, {**ok, "predicted_after": None})
    assert not T.crossing_cleared(d, {**ok, "member_status": "pass"})
    assert not T.crossing_cleared(dataclasses_replace(d, cls="low_quality"), ok)


# --- review of PR #589 --------------------------------------------------------------------------------------------


def test_a_round_that_only_CLEARED_a_crossing_still_carries_on():
    """`crossing_cleared` progress is MOVED (not fixed); the score ties because another member still has no mesh. The
    round must still carry on, so the next round can repair the quality failure it exposed."""
    out = _seq([_ws("w0", "B2"), _ws("w1", "B7", dev=0.1), _ws("w2", None, dev=0.2)], cleared=True)
    assert out.counters.rounds == 2 and out.verdict.clean
    assert "carried on" in out.rounds[0].full_check


def test_the_searches_get_a_pool_clipped_to_a_share_of_the_defects_slice():
    """The sibling / tiny-edge searches are paid out of the defect's own slice (SEARCH_SHARE of it), not the loop's
    wall: their pool clips every call to that share, and a call asked for after it is not started."""
    from meshpipeline.cad.repair_v4 import seq as Q
    from meshpipeline.cad.repair_v5 import tournament as T

    now = [1000.0]
    seen: list = []

    def finder(pool, ws, x):
        seen.append(pool)
        return None

    t, _played = _tournament(finder, [("s", "")])
    t.clock = lambda: now[0]
    t.deadline = 1000.0 + 400.0                       # the loop has 400 s; two defects left -> a 200 s slice
    counters = Q.SeqCounters(defects_left=2)
    assert t._with_siblings("POOL", "ws", _alone_defect(), counters=counters, step=lambda s: None) == ("s", "")
    clipped = seen[0]
    assert isinstance(clipped, Q.DeadlinePool) and clipped._until == 1000.0 + T.SEARCH_SHARE * 200.0
    calls: list = []
    clipped._pool = SimpleNamespace(call=lambda fn, payload, *, timeout_s: calls.append(timeout_s) or "ok")
    assert clipped.call("v5_local_cross", {}, timeout_s=90.0) == "ok" and calls == [50.0]
    now[0] = 1000.0 + T.SEARCH_SHARE * 200.0 + 1
    assert clipped.call("v5_local_cross", {}, timeout_s=90.0).status == "timeout" and len(calls) == 1
