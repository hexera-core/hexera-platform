# Responsibility: Verify the CFD simplification in shadow (application/cfd_simplify_shadow): which runs it follows (an external CFD run that delivered, only where the deployment asks), each candidate judged against the original (cells saved, flow changes, the verdict), and its start and its watch - sent away, looked at, collected and recorded, the machine released whatever the end - never raising and never touching the run.
# Boundaries: the remote route, the queue and the case building are faked; nothing is meshed, solved or sent.
from __future__ import annotations

import pytest

import meshpipeline.settings.cad_simplify as scfg
from meshpipeline.application import cfd_simplify_shadow as S
from meshpipeline.contracts import cfd_check_remote as seam
from meshpipeline.contracts import cfd_simplify_shadow as queue


@pytest.fixture
def shadow(monkeypatch):
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_CFD", "shadow")
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_CFD_BUDGET", 0.005)
    records: list = []
    monkeypatch.setattr(S, "_record", lambda job_id, rec: records.append((job_id, rec)))
    return records


def test_the_shadow_follows_only_an_external_cfd_run_and_only_where_the_deployment_asks(monkeypatch):
    run = {"flow_topology": "external", "geometry": {"ref": {}}}
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_CFD", "off")
    assert S.unwanted(run) == "off"
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_CFD", "shadow")
    assert S.unwanted(run) == ""
    assert S.unwanted({**run, "flow_topology": "internal"}) == "not an external flow"
    assert S.unwanted({"flow_topology": "external"}) == "no geometry"


def test_a_runs_flow_axis_is_a_direction_and_none_when_it_named_none():
    assert S.flow_direction("+x") == (1.0, 0.0, 0.0) and S.flow_direction("-y") == (0.0, -1.0, 0.0)
    assert S.flow_direction("z") == (0.0, 0.0, 1.0)
    assert S.flow_direction(None) is None and S.flow_direction("up") is None


def test_the_shadow_takes_the_runs_speed_and_viscosity_from_its_confirmed_conditions():
    from meshpipeline.contracts import flow_conditions as FC
    said = "Mesh the part. " + FC.sentence("air", "20 m/s", "functions", internal=False)
    facts = S.facts_of("j", {"geometry": {}, "request_txt": said, "intake_patches": None})
    assert facts["speed_ms"] == 20.0 and facts["nu_m2s"] == FC.NU["air"]
    silent = S.facts_of("j", {"geometry": {}, "request_txt": "Mesh the part."})
    assert silent["speed_ms"] is None and silent["nu_m2s"] is None


def _flow(drag, lift=0.0, side=0.0):
    return {"ok": True, "drag": drag, "lift": lift, "side": side}


def test_each_candidate_is_kept_only_when_it_saves_cells_and_moves_no_flow_quantity_past_the_budget(shadow):
    plan = {"candidates": {"package": {"kind": "brep"}, "relax1": {"kind": "mesh"}, "relax2": {"kind": "mesh"}},
            "skipped": {}}
    result = {"cases": {
        "original": {"ok": True, "cells": 1_000_000, "flow": _flow(0.020)},
        "package": {"ok": True, "cells": 750_000, "flow": _flow(0.0204)},       # saves 25%, drag +2%: refused
        "relax1": {"ok": True, "cells": 500_000, "flow": _flow(0.02005)},       # saves 50%, drag +0.25%: kept
        "relax2": {"ok": False, "why": "the case did not mesh", "cells": None},
    }}
    j = S.judge(result, plan)["candidates"]
    assert j["package"]["verdict"] == "refuse" and j["package"]["cells_saved"] == pytest.approx(0.25)
    assert j["relax1"]["verdict"] == "keep" and j["relax1"]["worst"] == pytest.approx(0.0025)
    assert "verdict" not in j["relax2"] and j["relax2"]["why"] == "the case did not mesh"


def test_an_unsettled_solve_widens_the_change_and_its_record_says_which_solves_converged(shadow):
    # the original's wake never settled (read over its tail, drag spread 0.0001 = 0.5% of it): relax1's 0.25% change
    # may be off by that much, so it no longer fits the 0.5% budget
    plan = {"candidates": {"relax1": {"kind": "mesh"}}, "skipped": {}}
    unsettled = {**_flow(0.020), "converged": False, "iterations": 3000,
                 "spread": {"drag": 0.0001, "lift": 0.0, "side": 0.0}}
    settled = {**_flow(0.02005), "converged": True, "iterations": 420, "spread": {"drag": 0.0, "lift": 0.0, "side": 0.0}}
    result = {"cases": {"original": {"ok": True, "cells": 1_000_000, "flow": unsettled},
                        "relax1": {"ok": True, "cells": 500_000, "flow": settled}}}
    j = S.judge(result, plan)
    row = j["candidates"]["relax1"]
    assert row["verdict"] == "refuse" and row["uncertainty"]["drag"] == pytest.approx(0.005)
    assert row["worst"] == pytest.approx(0.0075) and row["converged"] and row["iterations"] == 420
    assert j["original"]["converged"] is False and j["original"]["iterations"] == 3000
    assert j["original"]["drag"] == pytest.approx(0.020) and row["drag"] == pytest.approx(0.02005)


def test_an_original_whose_flow_never_settles_leaves_its_candidates_undecided_their_cells_still_counted(shadow):
    # lbracket_b: lift moved by a fifth of the drag for good, so nothing could be refused or kept against it
    plan = {"candidates": {"relax1": {"kind": "mesh"}}, "skipped": {}}
    wild = {**_flow(0.020), "converged": False, "iterations": 1000, "re": 500.0, "settled": False,
            "spread": {"drag": 0.001, "lift": 0.004, "side": 0.0}}
    result = {"cases": {"original": {"ok": True, "cells": 1_000_000, "flow": wild},
                        "relax1": {"ok": False, "why": "not solved: the original's flow did not settle",
                                   "cells": 700_000, "flow": {"ok": False}}}}
    j = S.judge(result, plan)
    row = j["candidates"]["relax1"]
    assert row["verdict"] == "undecided" and row["cells_saved"] == pytest.approx(0.3) and "changes" not in row
    assert j["original"]["settled"] is False and j["original"]["re"] == 500.0


def test_a_candidate_that_saves_no_cells_is_never_kept_however_little_it_moves_the_flow(shadow):
    plan = {"candidates": {"package": {"kind": "brep"}}, "skipped": {}}
    result = {"cases": {"original": {"ok": True, "cells": 1_000_000, "flow": _flow(0.02)},
                        "package": {"ok": True, "cells": 1_100_000, "flow": _flow(0.02)}}}
    assert S.judge(result, plan)["candidates"]["package"]["verdict"] == "refuse"


@pytest.mark.parametrize("settled", [True, False])
def test_a_candidate_not_solved_for_saving_no_cells_is_refused_on_its_cost_alone(shadow, settled):
    # whether the original's flow settled does not matter: there is nothing to gain either way
    plan = {"candidates": {"package": {"kind": "brep"}}, "skipped": {}}
    result = {"cases": {"original": {"ok": True, "cells": 1_000_000, "flow": {**_flow(0.02), "settled": settled}},
                        "package": {"ok": False, "why": "not solved: it saves no cells", "cells": 1_160_000}}}
    row = S.judge(result, plan)["candidates"]["package"]
    assert row["verdict"] == "refuse" and row["cells_saved"] == pytest.approx(-0.16)
    assert row["why"] == "not solved: it saves no cells" and "changes" not in row


class _Remote:
    def __init__(self, state="running"):
        self.state, self.started, self.released = state, [], []

    def start(self, ws, *, key, timeout_s):
        self.started.append((key, sorted(p.name for p in (ws / "cases").iterdir())))
        return {"op": "x", "vm": "vm-1", "machine": "c2d", "started_at": 0.0}

    def look(self, handle):
        return {"state": self.state, "why": "gone" if self.state == "lost" else ""}

    def collect(self, handle, dest):
        return {"rc": 0, "cases": {"original": {"ok": True, "cells": 10, "flow": _flow(1.0)},
                                   "relax1": {"ok": True, "cells": 5, "flow": _flow(1.001)}}}

    def release(self, handle, *, why):
        self.released.append(why)


def _fake_build(facts, ws):
    for name in ("original", "relax1"):
        (ws / "cases" / name).mkdir(parents=True)
    return {"cases": [{"name": "original", "solve": True, "flow": [1, 0, 0], "length_m": 0.1},
                      {"name": "relax1", "solve": True, "flow": [1, 0, 0], "length_m": 0.1}],
            "candidates": {"relax1": {"kind": "mesh", "feature_offset": 1}}, "skipped": {}, "rendered": {},
            "flow": [1, 0, 0], "length_m": 0.1, "budget": 1_000_000}


def test_a_start_sends_the_check_away_and_queues_its_watch(shadow, monkeypatch):
    remote, watches = _Remote(), []
    monkeypatch.setattr(seam, "_remote", remote)
    monkeypatch.setattr(queue, "_watch", lambda **k: watches.append(k))
    monkeypatch.setattr(S, "build", _fake_build)
    assert S.start({"job_id": "j1"}) == "started"
    assert remote.started == [("j1", ["original", "relax1"])] and watches[0]["countdown"] == S.WATCH_EVERY_S
    assert watches[0]["plan"]["candidates"] == {"relax1": {"kind": "mesh", "feature_offset": 1}}


def test_a_start_with_no_route_or_no_machine_records_why_and_leaves_nothing_running(shadow, monkeypatch):
    monkeypatch.setattr(seam, "_remote", None)
    assert S.start({"job_id": "j1"}) == "no route" and shadow[-1][1]["outcome"] == "no_route"

    class _NoMachine(_Remote):
        def start(self, ws, *, key, timeout_s):
            raise seam.CheckNotStarted("QUOTA_EXCEEDED")
    monkeypatch.setattr(seam, "_remote", _NoMachine())
    monkeypatch.setattr(S, "build", _fake_build)
    assert S.start({"job_id": "j1"}) == "not started" and shadow[-1][1]["outcome"] == "not_started"


def test_a_running_check_is_looked_at_again_a_done_one_judged_and_recorded_and_released(shadow, monkeypatch):
    watches: list = []
    monkeypatch.setattr(queue, "_watch", lambda **k: watches.append(k))
    plan = {"candidates": {"relax1": {"kind": "mesh", "feature_offset": 1}}, "skipped": {}, "started_at": 0.0}
    running = _Remote("running")
    monkeypatch.setattr(seam, "_remote", running)
    assert S.watch("j1", {"vm": "vm-1"}, plan, now=60.0) == "waiting" and len(watches) == 1 and not running.released
    done = _Remote("done")
    monkeypatch.setattr(seam, "_remote", done)
    assert S.watch("j1", {"vm": "vm-1"}, plan, now=60.0) == "judged" and done.released == ["collected"]
    rec = shadow[-1][1]
    assert rec["outcome"] == "judged" and rec["candidates"]["relax1"]["verdict"] == "keep"
    assert rec["candidates"]["relax1"]["cells_saved"] == pytest.approx(0.5)


def test_a_lost_or_overdue_check_is_released_and_said_so(shadow, monkeypatch):
    lost = _Remote("lost")
    monkeypatch.setattr(seam, "_remote", lost)
    assert S.watch("j1", {"vm": "vm-1"}, {"started_at": 0.0}, now=60.0) == "lost" and lost.released == ["gone"]
    overdue = _Remote("running")
    monkeypatch.setattr(seam, "_remote", overdue)
    late = scfg.CAD_SIMPLIFY_CFD_CHECK_S + S.GIVE_UP_S + 1
    assert S.watch("j1", {"vm": "vm-1"}, {"started_at": 0.0}, now=late) == "out of time"
    assert overdue.released and shadow[-1][1]["outcome"] == "out_of_time"


def test_the_shadow_is_queued_after_a_run_only_when_it_delivered_and_is_wanted(monkeypatch):
    import logging

    from meshpipeline.application import post_terminal as pt
    started: list = []
    monkeypatch.setattr(queue, "_start", lambda **k: started.append(k))
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_CFD", "shadow")
    run = {"flow_topology": "external", "geometry": {"ref": {}}, "flow_axis": "+x", "engine": "snappy"}
    log = logging.getLogger("test")
    pt.enqueue_cfd_simplify_shadow("j1", run, delivered=False, jlog=log)
    assert started == []
    pt.enqueue_cfd_simplify_shadow("j1", run, delivered=True, jlog=log)
    assert started[0]["facts"]["job_id"] == "j1" and started[0]["facts"]["flow_axis"] == "+x"
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_CFD", "off")
    pt.enqueue_cfd_simplify_shadow("j2", run, delivered=True, jlog=log)
    assert len(started) == 1


def _built(monkeypatch, tmp_path, whole_kinds, holes_kinds=None, rendered=None, facts=None):
    """build() over a STEP part with the kernel, the staging and the rendering faked: which packages it makes."""
    from meshpipeline.cad.simplify import cfd_package as P
    from meshpipeline.contracts import geometry_source as G
    made: list = []
    planned_from: list = []
    tmp_path.mkdir(parents=True, exist_ok=True)
    step = tmp_path / "part.step"
    step.write_text("ISO-10303-21;")

    class _Held:
        ref, interpretation = object(), object()

    monkeypatch.setattr(G.MaterializedGeometry, "from_state", staticmethod(lambda s: _Held()))
    import meshpipeline.application.geometry_materializer as GM
    monkeypatch.setattr(GM, "materialize", lambda *a, **k: type("G", (), {"path": str(step)})())
    monkeypatch.setattr(S, "_stage", lambda g, dest: dest)
    import meshpipeline.cad.analysis as A
    monkeypatch.setattr(A, "analyze_surface", lambda s: {"bbox_min": (0, 0, 0), "bbox_max": (0.2, 0.08, 0.006), "L": 0.2})
    import meshpipeline.engines.snappy.cfd_check_case as C
    monkeypatch.setattr(C, "placed_box", lambda box, a, budget, f: ([v + f for v in box[0]], [v + f for v in box[1]]))

    monkeypatch.setattr(C, "run_level_cells", lambda analysis, run_cells, least: planned_from.append(run_cells) or least)
    def render(surface, ws, *, box, re, **k):
        if rendered is not None:
            rendered.append((ws, box, re))
        return {"feature_level": 5}
    monkeypatch.setattr(C, "render_check_case", render)
    import meshpipeline.pipeline.simplify_attempt as SA
    monkeypatch.setattr(SA, "_derived_source", lambda g, p, name="": g)

    def build_package(src, dest, *, kinds=None, **k):
        made.append(kinds)
        got = whole_kinds if kinds is None else holes_kinds
        if not got:
            raise P.PackageRefused("no candidate feature may be removed for the flow mesh", P.CfdPackage())
        return P.CfdPackage(removed=list(got), removed_kinds=dict(got))
    monkeypatch.setattr(P, "build_package", build_package)
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_CFD_RELAX", "")
    plan = S.build({"job_id": "j1", "geometry": {}, "flow_axis": "+x", **(facts or {})}, tmp_path / "ws")
    assert planned_from == [(facts or {}).get("cells") or S.RUN_CELLS]      # the run's own plan sets the check's
    return plan, made


def test_a_package_that_sharpened_a_round_is_tried_again_with_its_holes_alone(monkeypatch, tmp_path):
    from meshpipeline.cad.simplify.contracts import FeatureKind
    plan, made = _built(monkeypatch, tmp_path, {"hole0": "hole", "blend1": "blend"}, {"hole0": "hole"})
    assert made == [None, {FeatureKind.hole}]
    assert plan["candidates"]["package"]["scope"] == "all" and plan["candidates"]["holes"]["scope"] == "holes"


def test_a_package_of_holes_alone_is_not_made_twice(monkeypatch, tmp_path):
    plan, made = _built(monkeypatch, tmp_path, {"hole0": "hole"})
    assert made == [None] and "holes" not in plan["candidates"]
    assert plan["skipped"]["holes"] == "the package removed no round or chamfer: it is the same part"


def _measured(relaxed, *, most=3, refs=None):
    """judge() of one candidate measured on several placements: its drag on each, the original's 0.020 unless given."""
    refs = refs or [0.020] * len(relaxed)
    def case(cells, drags):
        first, *more = [{"ok": True, "cells": cells, "flow": _flow(d)} for d in drags]
        return {**first, "placements": more} if more else first
    plan = {"candidates": {"relax1": {"kind": "mesh"}}, "skipped": {}, "placements": most}
    return S.judge({"cases": {"original": case(1_000_000, refs), "relax1": case(600_000, relaxed)}}, plan)


def test_a_candidate_measured_on_several_placements_is_judged_on_their_mean_and_each_is_recorded(shadow):
    # ctc04's relax1: +0.60% on the live check's mesh, refused; +0.08% and +0.16% on two others
    j = _measured([0.02012, 0.020016, 0.020032])
    row = j["candidates"]["relax1"]
    assert row["verdict"] == "keep" and row["worst"] == pytest.approx(0.0028)
    assert [e["drag"] for e in row["each"]] == [0.006, 0.0008, 0.0016] and row["cells_saved"] == pytest.approx(0.4)
    assert len(j["original"]["placements"]) == 2


def test_a_candidate_not_decided_when_the_check_ended_is_undecided_not_guessed(shadow):
    assert _measured([0.020080])["candidates"]["relax1"]["verdict"] == "undecided"     # +0.40% on one mesh of three
    assert _measured([0.020080], most=1)["candidates"]["relax1"]["verdict"] == "keep"  # ...the only one asked for
    assert _measured([0.020010])["candidates"]["relax1"]["verdict"] == "undecided"     # +0.05%: a keep takes two
    assert _measured([0.020010] * 2)["candidates"]["relax1"]["verdict"] == "keep"
    assert _measured([0.0204])["candidates"]["relax1"]["verdict"] == "refuse"          # +2%: one was enough


def test_every_case_is_rendered_again_for_each_further_placement(monkeypatch, tmp_path):
    rendered: list = []
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_CFD_PLACEMENTS", 3)
    plan, _ = _built(monkeypatch, tmp_path, {"hole0": "hole"}, rendered=rendered)
    assert plan["placements"] == 3
    root = tmp_path / "ws"
    assert [str(p.relative_to(root)) for p, _, _ in rendered] == [
        f"{d}/{n}" for n in ("original", "package") for d in ("cases", "placements/1", "placements/2")]
    boxes = [b for _, b, _ in rendered]
    assert boxes[:3] == boxes[3:] and len({str(b) for b in boxes}) == 3       # the original's placements, for every case


def test_every_case_is_tested_in_the_runs_own_regime_and_the_plan_says_which(monkeypatch, tmp_path):
    rendered: list = []
    fast = {"speed_ms": 20.0, "nu_m2s": 1.516e-5, "cells": 12_000_000}
    plan, _ = _built(monkeypatch, tmp_path / "fast", {"hole0": "hole"}, rendered=rendered, facts=fast)
    own = plan["run_re"]
    assert own > 5000 and plan["re"] == own and {c["re"] for c in plan["cases"]} == {own}
    assert {re for _, _, re in rendered} == {own}
    plan, _ = _built(monkeypatch, tmp_path / "unsaid", {"hole0": "hole"})
    assert plan["re"] == 500.0 and plan["run_re"] is None


def test_a_level_further_than_a_refused_one_is_refused_with_it(shadow):
    plan = {"candidates": {"relax1": {"kind": "mesh"}, "relax2": {"kind": "mesh", "after": "relax1"}}, "skipped": {}}
    cases = {"original": {"ok": True, "cells": 1_000_000, "flow": _flow(0.020)},
             "relax1": {"ok": True, "cells": 700_000, "flow": _flow(0.0208)},
             "relax2": {"ok": False, "why": "not tried: relax1, which it goes further than, is refused"}}
    j = S.judge({"cases": cases}, plan)["candidates"]
    assert j["relax1"]["verdict"] == j["relax2"]["verdict"] == "refuse"


def test_a_turbulent_check_is_judged_by_the_turbulent_noise():
    assert S._noise(1e5) == scfg.CAD_SIMPLIFY_CFD_TURBULENT_NOISE and S._noise(500.0) == scfg.CAD_SIMPLIFY_CFD_NOISE
    assert S._noise(None) == scfg.CAD_SIMPLIFY_CFD_NOISE


def test_the_shadow_takes_the_cells_the_runs_mesh_was_planned_at(tmp_path):
    (tmp_path / ".last_plan.json").write_text('{"max_cells": 12000000}')
    assert S.facts_of("j", {"openfoam_workspace": str(tmp_path)})["cells"] == 12_000_000
    assert S.facts_of("j", {"openfoam_workspace": str(tmp_path / "gone")})["cells"] is None
    assert S.facts_of("j", {})["cells"] is None
