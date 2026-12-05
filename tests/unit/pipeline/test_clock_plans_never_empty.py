"""TIME-tmp1 amended (4 Dec): the run's clock plans and never ends a run empty. On the fb8 lab both owner shapes ended
with NO mesh at 60 min, where before they ended with one: the snapped pass was stopped while adding its wall layers,
its snapped 4.3 M and 4.4 M-cell meshes written 10-15 min before. Also LAD-cfd-3 (G5, G7), LAD-cfd-8 (G8) and
WORD-tmp10."""
from __future__ import annotations

import json
import time

import pytest

from meshpipeline.contracts import run_clock as RC


@pytest.fixture
def job(tmp_path, monkeypatch):
    import meshpipeline.settings.runtime as rtcfg
    from meshpipeline.engines.live_estimate import planned_live_count
    monkeypatch.setattr(rtcfg, "WORKSPACE_BASE", tmp_path)
    RC.set_planned_reader(planned_live_count)

    def attempt(n: int, gen: int = 0, name: str = "job-1"):
        ws = tmp_path / name / f"generation_{gen}" / f"attempt_{n}"
        ws.mkdir(parents=True)
        return ws
    return attempt


def _age(ws, seconds: float) -> None:
    """Move the run's clock start `seconds` into the past."""
    p = RC.job_root(ws) / RC.CLOCK_FILE
    rec = json.loads(p.read_text())
    rec["start"] = time.time() - seconds
    p.write_text(json.dumps(rec))


# the guarantee

def test_the_default_bound_is_90_min_and_the_first_engine_gets_40_percent():
    assert RC.ceiling_s() == 5400 and RC.FIRST_SHARE == pytest.approx(0.40)
    assert RC.share_s(4000, first=True) == pytest.approx(1600)


def test_the_last_rung_is_reserved_before_any_share_is_dealt(job):
    ws = job(1)
    RC.open_attempt(ws, engine="bodyfit")
    rec = RC.plan(ws, cells=4_000_000)
    res = RC.reserve_s(rec)
    assert RC.NEXT_RUNG_MIN_S <= res <= RC.LAST_RUNG_MAX_SHARE * rec["bound_s"] + 1
    assert RC.ladder_ends_at(RC.job_root(ws)) == pytest.approx(RC.ends_at(RC.job_root(ws)) - res)
    # the first engine's share is of the ladder's time, never of the reserve
    assert RC.share_by(ws) <= RC.ladder_ends_at(RC.job_root(ws))


def test_the_last_rung_always_runs_and_past_the_bound_says_so(job):
    from meshpipeline.pipeline.engine_fallback import run_clock_spent
    ws1 = job(1)
    RC.open_attempt(ws1, engine="snappy")
    RC.plan(ws1, cells=4_000_000)
    _age(ws1, 7000)                                              # the whole 89-min bound is used up
    root = RC.job_root(ws1)
    assert RC.past_bound(root) and run_clock_spent({"job_id": "job-1"})   # no other engine of the ladder starts
    ws2 = job(2)
    RC.open_attempt(ws2, engine="gmsh", last=True, final=True)
    by = RC.share_by(ws2)
    assert by is not None and by - time.time() >= RC.reserve_s(RC.clock(root)) - 2    # it still gets its time
    said = RC.over_words(root)
    assert said.startswith("The 90 min planned for this run are used up") and "takes longer than planned" in said


def test_past_the_bound_the_wrap_goes_to_its_quickest_step(job):
    from meshpipeline.pipeline import cfd_wrap as W
    ws = job(1)
    RC.open_attempt(ws, engine="snappy")
    RC.plan(ws, cells=4_000_000)
    steps = ["snappy", "cfmesh", W.DEGRADED_ENGINE]
    assert W._step_due(steps, 1, {"job_id": "job-1"}) == 1
    _age(ws, 7000)
    assert W._step_due(steps, 1, {"job_id": "job-1"}) == 2
    assert W._step_due(steps, 1, {"job_id": "job-1", "user_dispute": "finer"}) == 1


def test_the_plan_line_says_engines_plan_to_fit_and_a_last_try_always_runs():
    words = RC.plan_words({"bound_s": 5400})
    assert words == ("This run takes up to about 90 min. Each engine it tries gets a share of that time and plans its "
                     "mesh to fit it. A last try always runs, even if that takes longer.")


# planning: the share is the deadline, before the plan

def test_a_plan_made_inside_an_attempt_fits_its_share(job):
    from meshpipeline.engines import cell_need as CN
    ws = job(1)
    RC.open_attempt(ws, engine="snappy")
    RC.plan(ws, cells=4_000_000)
    assert CN.time_fit() is None                                 # outside the attempt nothing changes
    with CN.fit_to_share(ws):
        fit = CN.time_fit()
        cap = RC.share_cap(ws)
        assert fit == int(max(CN.FIT_FLOOR_CELLS, CN.FIT_SHARE * cap / (RC.planned_seconds(1e6, engine="snappy") / 1e6)))
        assert CN.job_limit() <= fit and CN.held_by_time(fit) and not CN.held_by_time(fit // 2)
    # a 27-min first share at the snapped mesh's usual rate holds a plan near 4.3 M cells - not the 13.8 M fb8 planned
    assert fit < 13_800_000
    assert "coarser than planned to fit this run's time" == CN.TIME_WORDS


def test_a_spent_share_still_plans_a_mesh(job):
    from meshpipeline.engines import cell_need as CN
    ws = job(1)
    RC.open_attempt(ws, engine="snappy", now=time.time() - 9000)
    RC.plan(ws, cells=4_000_000)
    with CN.fit_to_share(ws):
        assert CN.time_fit() == CN.FIT_FLOOR_CELLS                # a mesh at all comes first


def test_the_hex_core_is_told_its_share_as_its_deadline(job):
    from meshpipeline.pipeline.engine_fallback import remaining_seconds
    ws = job(1)
    RC.open_attempt(ws, engine="bodyfit")
    RC.plan(ws, cells=4_000_000)
    left = remaining_seconds({"job_id": "job-1"}, now=time.time())
    assert left == pytest.approx(RC.share_by(ws) - time.time(), abs=3)


# the kept pass

_LOG = ("Writing mesh to time 0\nWrote mesh in = 3 s.\nMesh refined in = 1244 s.\nSnapped mesh : cells:4278093  "
        "faces:13000000\nWriting mesh to time 0\nWrote mesh in = 9 s.\nMesh snapped in = 372 s.\nAdding layers\n")


def _poly(d):
    (d / "polyMesh").mkdir(parents=True, exist_ok=True)
    (d / "polyMesh" / "owner").write_text("x")


def test_a_snapped_mesh_written_whole_is_kept_when_the_layers_were_stopped(tmp_path):
    from meshpipeline.engines.snappy.native import RULE_KEPT_PASS, kept_snapped_phase
    _poly(tmp_path / "processor0" / "constant")
    got = kept_snapped_phase(tmp_path, _LOG, ranks=10)
    assert got == {"rule": RULE_KEPT_PASS, "phase": "snapped", "time": "constant", "cells": 4278093}
    assert kept_snapped_phase(tmp_path, _LOG + "Layers added in = 2 s.\n", ranks=10) is None    # it finished
    assert kept_snapped_phase(tmp_path, _LOG + "Writing mesh to time 0\n", ranks=10) is None    # stopped writing
    assert kept_snapped_phase(tmp_path, _LOG.replace("Mesh snapped in", "Snapping"), ranks=10) is None


def test_a_background_or_staircase_mesh_is_never_kept(tmp_path):
    from meshpipeline.engines.snappy.native import kept_snapped_phase
    _poly(tmp_path / "processor0" / "1")                         # only the castellated phase's folder
    assert kept_snapped_phase(tmp_path, _LOG, ranks=10) is None
    _poly(tmp_path / "processor0" / "2")
    assert kept_snapped_phase(tmp_path, _LOG, ranks=10)["time"] == "2"


def test_a_kept_pass_is_said_with_its_missing_layers():
    from meshpipeline.engines.snappy import drivers as D
    words = D._shortfall("4,278,093 cells", "", timed_out=False, minutes=37, repeat=True, kept_pass=4278093)
    assert words.startswith("ran out of its share of this run's time while adding the wall layers after 37 min")
    assert "is kept" in words and "no wall layers" in words


# G7: the best sound pass, not the newest

def _mesh(ws, tag):
    d = ws / "constant" / "polyMesh"
    d.mkdir(parents=True, exist_ok=True)
    (d / "owner").write_text(tag)


def test_the_best_sound_pass_is_kept_not_the_newest(tmp_path):
    from meshpipeline.engines.snappy import drivers as D
    _mesh(tmp_path, "A")
    assert D._keep_sound_mesh(tmp_path, [0, -0.9, 0.0])         # layers on 90% of the wall
    _mesh(tmp_path, "B")
    assert D._keep_sound_mesh(tmp_path, [1, -0.2, 0.0])         # worse: A stays kept
    assert D._end_passes(tmp_path, True, "j", [1, -0.2, 0.0])
    assert (tmp_path / "constant" / "polyMesh" / "owner").read_text() == "A"


def test_a_newer_pass_that_measures_no_worse_is_delivered(tmp_path):
    from meshpipeline.engines.snappy import drivers as D
    _mesh(tmp_path, "A")
    D._keep_sound_mesh(tmp_path, [1, -0.5, 0.0])
    _mesh(tmp_path, "B")
    assert D._end_passes(tmp_path, True, "j", [1, -0.5, 0.0])
    assert (tmp_path / "constant" / "polyMesh" / "owner").read_text() == "B"


def test_a_pass_with_more_wall_layers_scores_better():
    from meshpipeline.engines.snappy import drivers as D
    q = {"fatal": [], "skew_fraction": 0.0, "max_non_ortho": 60.0, "cells": 1000}
    with_layers = D._pass_score({"rc": 0, "layer_coverage": 0.9}, q, 100)
    without = D._pass_score({"rc": 0, "kept_pass": {"cells": 1000}}, q, 100)
    assert with_layers < without


# G5: the model-led loop never loses a valid mesh

def test_a_later_broken_run_puts_the_valid_mesh_back(tmp_path):
    from meshpipeline.agents.builder.tools import meshing as M
    _mesh(tmp_path, "valid")
    assert M._never_lose_a_valid_mesh(tmp_path, {"success": True}) == {"success": True}
    _mesh(tmp_path, "broken")
    out = M._never_lose_a_valid_mesh(tmp_path, {"success": False, "guidance": "Not valid."})
    assert out["restored_valid_mesh"] and "never lost" in out["guidance"]
    assert (tmp_path / "constant" / "polyMesh" / "owner").read_text() == "valid"
    # and it stays kept for the next run of the attempt
    _mesh(tmp_path, "broken again")
    M._never_lose_a_valid_mesh(tmp_path, {"success": False})
    assert (tmp_path / "constant" / "polyMesh" / "owner").read_text() == "valid"


def test_with_no_valid_mesh_nothing_is_put_back(tmp_path):
    from meshpipeline.agents.builder.tools import meshing as M
    _mesh(tmp_path, "broken")
    out = M._never_lose_a_valid_mesh(tmp_path, {"success": False})
    assert "restored_valid_mesh" not in out
    assert (tmp_path / "constant" / "polyMesh" / "owner").read_text() == "broken"


# G8: three more refusals of a sound mesh keep it, said

def test_a_box_short_of_the_size_asked_is_kept_and_said():
    from meshpipeline.pipeline.engine_fallback import GATE_CONCERN, deliverable_refusal
    c = deliverable_refusal("domain_extent", {"fatal": []},
                            {"misses": [{"direction": "x-", "requested": 5, "measured": 3.2}]})
    assert c["kind"] == GATE_CONCERN and "x- 3.2 body lengths against the 5 asked" in c["words"]
    c2 = deliverable_refusal("domain_extent", {"fatal": []}, {})
    assert "could not be measured" in c2["words"]
    assert deliverable_refusal("domain_extent", {"fatal": ["negative volume"]}, {}) is None   # never a broken mesh


def test_a_mesh_in_pieces_is_kept_and_said():
    from meshpipeline.pipeline.engine_fallback import deliverable_refusal
    c = deliverable_refusal("solvability", {"fatal": []}, {"disconnected": "3 regions"})
    assert "separate pieces" in c["words"]


def test_an_unmeasured_shape_row_is_said_but_an_unmeasured_validity_row_is_not():
    from meshpipeline.pipeline.engine_fallback import deliverable_refusal
    q = {"fatal": [], "cells": 1000}
    c = deliverable_refusal("quality_floor", q, {"unmeasured": ["Worst non-orthogonality"],
                                                 "unmeasured_keys": ["max_non_ortho"]})
    assert c is not None and "Worst non-orthogonality could not be measured" in c["words"]
    assert deliverable_refusal("quality_floor", q, {"unmeasured": ["Wall"], "unmeasured_keys": ["wall_faces"]}) is None
    assert deliverable_refusal("quality_floor", {"cells": 1000}, {"unmeasured": ["x"],
                                                                  "unmeasured_keys": ["max_non_ortho"]}) is None


# WORD-tmp10

def test_a_step_aside_is_said_in_plain_words():
    from meshpipeline.pipeline.engine_fallback import plain_step_aside
    assert plain_step_aside("stopped by the time limit at route P round 0 before any round was sound; the other "
                            "meshers take the file as drawn instead") == \
        "it ran out of its time before it had a finished mesh"
    said = plain_step_aside("the wall crosses itself at route B round 2; the other meshers take the file as drawn")
    assert said == "the wall crosses itself"


def test_the_hex_core_is_never_called_tetrahedral_in_a_switch_note():
    from meshpipeline.engines.registry import get_spec
    from meshpipeline.pipeline.engine_fallback import _cells_change
    said = _cells_change(get_spec("snappy"), get_spec("bodyfit"))
    assert "tetrahedral" not in said and "wall layers with cubes where they fit" in said
    assert _cells_change(get_spec("gmsh"), get_spec("snappy")) == "tetrahedral cells instead of hex-dominant ones"


def test_no_mesh_no_check_lines():
    import inspect

    from meshpipeline.pipeline import executor as E
    src = inspect.getsource(E.node_executor)
    for line in ("Checking the mesh", "The mesh did not pass its checks"):
        at = src.index(f'"{line}"')
        assert "if _refusal is None" in src[max(0, at - 700):at], line
    # WORD-tmp11: nor over a sound mesh kept deliverable
    at = src.index('"The mesh did not pass its checks"')
    assert "_refused_deliverable is None" in src[max(0, at - 700):at]


# the fit uses the engine's usual rate, from a fixed table (follow-up 1)

def test_the_fit_reads_each_engines_usual_rate_from_a_fixed_table():
    from meshpipeline.contracts.work_limits import FILL_RATES, USUAL_FILL_RATES
    assert RC.build_rate("snappy") == USUAL_FILL_RATES["snappy"] == 2700.0
    assert RC.build_rate("cfmesh") == USUAL_FILL_RATES["cfmesh"]
    assert RC.build_rate("bodyfit") == RC.ROUGH_CELLS_PER_S                # no lab record: the rough rate
    assert all(USUAL_FILL_RATES[e] > FILL_RATES[e] for e in USUAL_FILL_RATES)  # usual, never the guard's slow rate
    assert RC.planned_seconds(2_700_000, engine="snappy") == pytest.approx(1000.0)


def test_the_hulls_plan_is_not_cut_when_it_fits_its_share(job):
    """fb9: the hex core stepped aside after 14 min, and the snapped mesh's 4.0 M-cell plan was cut to 2.76 M in a
    40-min share at the rough rate; it ran at about 2,800 cells a second and used 10 of its 40 minutes."""
    from meshpipeline.engines import cell_need as CN
    ws1 = job(1)
    RC.open_attempt(ws1, engine="bodyfit", now=time.time() - 864)
    RC.plan(ws1, cells=9_400_000)
    ws2 = job(2)
    RC.open_attempt(ws2, engine="snappy")
    with CN.fit_to_share(ws2):
        assert CN.time_fit() > 4_000_000 and not CN.held_by_time(4_000_000)


def test_a_plan_that_really_does_not_fit_is_cut(job):
    from meshpipeline.engines import cell_need as CN
    ws1 = job(1)
    RC.open_attempt(ws1, engine="bodyfit", now=time.time() - 3000)
    RC.plan(ws1, cells=9_400_000)
    ws2 = job(2)
    RC.open_attempt(ws2, engine="snappy")
    with CN.fit_to_share(ws2):
        fit = CN.time_fit()
        assert fit < 13_800_000 and CN.held_by_time(min(13_800_000, fit))
        assert fit == pytest.approx(RC.share_cap(ws2) * 2700.0, rel=0.01)


def test_the_same_part_plans_the_same_mesh_every_time(job):
    from meshpipeline.engines import cell_need as CN
    got = []
    for name in ("job-a", "job-b"):
        ws = job(1, name=name)
        RC.open_attempt(ws, engine="snappy", now=1_000.0)
        RC.plan(ws, cells=4_000_000)
        got.append(RC.share_by(ws))
    assert got[0] == got[1]                                               # a fixed rate: the same deadline, same plan


# a delivered mesh ends on its delivery headline (follow-up 2)

def test_a_mesh_delivered_with_concerns_ends_on_the_delivery_headline():
    from meshpipeline.pipeline.graph import DELIVERED_WITH_CONCERNS, delivery_headline
    best = {"refused": "wall_function_layer", "requirement_caveats": [
        {"kind": "gate_concern", "words": "The wall-function first layer sits under a cell more than twice thinner on "
                                          "22% of the wall."},
        {"kind": "gate_concern", "words": "About 3.5% of your CAD surface is more than two cells from the mesh"}]}
    said = delivery_headline(best)
    assert said.startswith(f"{DELIVERED_WITH_CONCERNS}: The wall-function first layer")
    assert said.endswith("22% of the wall; and 1 more, listed with the result") and "did not pass" not in said
    assert delivery_headline({"requirement_caveats": []}) == ""
    assert delivery_headline({"refused": "solvability"}) == DELIVERED_WITH_CONCERNS


CONCERN_INPUTS = [
    ["The wall-function first layer sits under a cell more than twice thinner on 22% of the wall."],
    ["The far field is 4 body lengths, not the 5 asked.", "  About 3.5%  of your CAD surface is off  ",
     "Important: cells degrade at sharp edges"],
    [],
]


@pytest.mark.parametrize("concerns", CONCERN_INPUTS, ids=["one", "several", "none"])
def test_our_headline_is_the_results_word_for_word(concerns):
    """The fallback sentence is the shared one (final_result.concerns_headline, LOCAL-tmp117) word for word: the
    expected strings below are that function's output for these inputs."""
    from meshpipeline.pipeline import graph as G
    expected = {
        0: "Delivered with concerns: The wall-function first layer sits under a cell more than twice thinner on 22% "
           "of the wall",
        1: "Delivered with concerns: The far field is 4 body lengths, not the 5 asked; and 2 more, listed with the "
           "result",
        2: "Delivered with concerns",
    }[CONCERN_INPUTS.index(concerns)]
    assert G._own_concerns_headline(concerns) == expected
    assert G.concerns_headline(concerns) == expected
    try:
        from meshpipeline.application.final_result import concerns_headline as shared
    except ImportError:
        return
    assert shared(list(concerns)) == expected


def test_the_headline_uses_the_results_own_words():
    from meshpipeline.application.final_result import review_outcome_of
    from meshpipeline.pipeline.graph import DELIVERED_WITH_CONCERNS
    assert DELIVERED_WITH_CONCERNS == "Delivered with concerns"
    assert review_outcome_of({"status": "succeeded", "requirement_caveats": [{"kind": "gate_concern"}]}) ==         "delivered_with_concerns"
