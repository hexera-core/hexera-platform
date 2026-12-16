# Responsibility: Verify the CFD simplification's flow check case files (engines/snappy/flow_check): the standard test flow written so the product's case guard passes it (no `libs`, no directive), a freestream far field for any flow direction, the forces read back along and across the flow, and the change and verdict a candidate is judged by.
# Boundaries: files only; nothing is meshed or solved here (the bench solves: docs/simplification/CFD-NOTES.md).
from __future__ import annotations

import math

import pytest

from meshpipeline.engines.snappy import flow_check as F
from meshpipeline.sandbox.foam_case_guard import scan_case_dicts


def test_the_flow_setup_passes_the_case_guard_and_names_no_library(tmp_path):
    # the guard refuses any `libs` in system/ - the forces are computed after the solve from the installed template
    F.write_flow_setup(tmp_path, F.TestFlow(flow=(1.0, 0.0, 0.0), length_m=0.05))
    assert scan_case_dicts(tmp_path) is None
    assert "libs" not in (tmp_path / "system" / "controlDict").read_text()
    assert "forcesIncompressible(patches=(body)" in F.force_command(F.TestFlow(flow=(1, 0, 0), length_m=0.05))
    assert F.solve_commands(F.TestFlow(flow=(1, 0, 0), length_m=0.05))[1] == "simpleFoam"


def test_the_far_field_is_a_freestream_for_any_flow_direction(tmp_path):
    tf = F.TestFlow(flow=(0.0, 1.0, 0.0), length_m=0.2)
    F.write_flow_setup(tmp_path, tf)
    u = (tmp_path / "0.orig" / "U").read_text()
    assert "farfield { type freestreamVelocity; freestreamValue uniform (0 1 0)" in u and "noSlip" in u
    assert "freestreamPressure" in (tmp_path / "0.orig" / "p").read_text()
    # Reynolds 500 on the part's length, at 1 m/s
    assert tf.nu == pytest.approx(0.2 / 500)
    assert "nu 0.0004" in (tmp_path / "constant" / "transportProperties").read_text()


def test_a_turbulent_runs_flow_is_tested_at_its_own_reynolds_number_with_a_wall_at_any_y_plus(tmp_path):
    # one level relaxed moves the heat sink's laminar drag 0.3% and its turbulent drag 4.2% (CFD-NOTES, 16 Dec)
    tf = F.TestFlow(flow=(1.0, 0.0, 0.0), length_m=0.2, re=1e5)
    F.write_flow_setup(tmp_path, tf)
    assert tf.turbulent and scan_case_dicts(tmp_path) is None
    assert "kOmegaSST" in (tmp_path / "constant" / "turbulenceProperties").read_text()
    assert "nu 2e-06" in (tmp_path / "constant" / "transportProperties").read_text()
    assert f"purgeWrite {F.TURBULENT_TAIL_KEEP};" in (tmp_path / "system" / "controlDict").read_text()
    for name in ("k", "omega", "nut"):
        assert '"body.*"' in (tmp_path / "0.orig" / name).read_text()
    assert "nutUSpaldingWallFunction" in (tmp_path / "0.orig" / "nut").read_text()
    laminar = tmp_path / "laminar"
    F.write_flow_setup(laminar, F.TestFlow(flow=(1.0, 0.0, 0.0), length_m=0.2))
    assert "laminar" in (laminar / "constant" / "turbulenceProperties").read_text()
    assert not (laminar / "0.orig" / "k").exists()


def test_the_regime_is_the_runs_own_and_the_standard_one_when_it_is_slow_or_unknown():
    # 10 m/s of air past a 0.2 m part: Re 132,000
    own = F.run_reynolds(10.0, 1.516e-5, 0.2)
    assert own == pytest.approx(131_926, rel=1e-3) and F.tested_reynolds(own) == own
    assert F.tested_reynolds(F.run_reynolds(0.01, 1.516e-5, 0.2)) == F.STANDARD_RE
    assert F.run_reynolds(None, 1.516e-5, 0.2) is None and F.run_reynolds(10.0, None, 0.2) is None
    assert F.tested_reynolds(None) == F.STANDARD_RE


def test_lift_and_side_are_across_the_flow_and_lift_as_near_vertical_as_it_can_be():
    lift, side = F.TestFlow(flow=(1.0, 0.0, 0.0), length_m=1.0).across()
    assert lift == pytest.approx((0.0, 0.0, 1.0)) and abs(side[1]) == pytest.approx(1.0)
    lift, side = F.TestFlow(flow=(0.0, 0.0, 1.0), length_m=1.0).across()       # flow straight up: lift along y
    assert abs(lift[1]) == pytest.approx(1.0) and sum(a * b for a, b in zip(lift, side, strict=True)) == pytest.approx(0)


def _solved(ws, fx, fy, fz, *, log="Time = 230\\nSIMPLE solution converged in 230 iterations\\nEnd\\n"):
    (ws / "log.simpleFoam").write_text(log.replace("\\n", "\n"))
    d = ws / "postProcessing" / "forcesIncompressible(patches=(body),rhoInf=1,CofR=(000))" / "230"
    d.mkdir(parents=True)
    (d / "force.dat").write_text("# Time total_x total_y total_z pressure_x pressure_y pressure_z viscous_x viscous_y "
                                 f"viscous_z\n230 {fx} {fy} {fz} 0 0 0 {fx} {fy} {fz}\n")


def test_the_forces_are_read_along_and_across_the_flow(tmp_path):
    tf = F.TestFlow(flow=(1.0, 0.0, 0.0), length_m=0.05)
    _solved(tmp_path, 0.02, 0.001, -0.003)
    r = F.read_flow(tmp_path, tf)
    assert r["ok"] and r["converged"] and r["iterations"] == 230
    assert r["drag"] == pytest.approx(0.02) and r["lift"] == pytest.approx(-0.003) and abs(r["side"]) == pytest.approx(0.001)


def test_a_solve_that_failed_or_left_no_forces_is_not_read_as_a_flow(tmp_path):
    tf = F.TestFlow(flow=(1.0, 0.0, 0.0), length_m=0.05)
    assert F.read_flow(tmp_path, tf)["why"] == "the solver left no log"
    (tmp_path / "log.simpleFoam").write_text("Time = 3\n--> FOAM FATAL ERROR\n")
    assert not F.read_flow(tmp_path, tf)["ok"]
    (tmp_path / "log.simpleFoam").write_text("Time = 3\nEnd\n")
    assert F.read_flow(tmp_path, tf)["why"] == "no force record"


def test_a_candidates_change_is_judged_on_every_quantity_against_the_budget():
    ref = {"drag": 0.02, "lift": 0.0, "side": 0.0}
    c = F.change({"drag": 0.0201, "lift": 0.00005, "side": 0.0}, ref)
    assert c["drag"] == pytest.approx(0.005) and c["lift/drag"] == pytest.approx(0.0025)
    v = F.verdict([c], 0.005)
    assert v["decided"] and v["accept"] and v["quantity"] == "drag"
    v = F.verdict([{"drag": -0.022, "side/drag": -0.017}], 0.005, noise=0.0013, most=3)
    assert v["decided"] and not v["accept"] and v["worst"] == pytest.approx(0.022)
    assert not F.verdict([], 0.005)["accept"] and not F.verdict([{}], 0.005)["decided"]
    assert math.isfinite(F.change({"drag": 1.0, "lift": 0, "side": 0}, {"drag": 2.0, "lift": 0, "side": 0})["drag"])


def test_a_check_on_several_ranks_is_decomposed_solved_in_parallel_and_put_back_before_its_forces():
    # a 2M-cell check solved on one core took hours on the bench
    tf = F.TestFlow(flow=(1.0, 0.0, 0.0), length_m=0.05)
    fields, solve, forces = F.solve_commands(tf, nproc=8)
    assert "numberOfSubdomains 8" in fields and fields.endswith("decomposePar -force")
    assert solve == "mpirun --allow-run-as-root --oversubscribe -np 8 simpleFoam -parallel"
    # every time the solve kept is put back - an unconverged solve is read over its tail
    assert forces.startswith("reconstructPar -noZero && ") and forces.endswith(F.force_command(tf))
    assert F.solve_commands(tf, nproc=1)[1] == "simpleFoam"


def _tail(ws, drags, *, converged):
    """A solve's force record over the times it kept: one row per time, drag along x, a little lift along z."""
    last = 3000 if not converged else 2300
    log = f"Time = {last}\n" + ("SIMPLE solution converged in 2300 iterations\n" if converged else "") + "End\n"
    (ws / "log.simpleFoam").write_text(log)
    times = [last - F.TAIL_EVERY * (len(drags) - 1 - i) for i in range(len(drags))]
    d = ws / "postProcessing" / "forcesIncompressible(patches=(body),rhoInf=1,CofR=(000))" / str(times[0])
    d.mkdir(parents=True)
    rows = [f"{tm} {fx} 0 0.001 0 0 0 {fx} 0 0.001" for tm, fx in reversed(list(zip(times, drags, strict=True)))]
    (d / "force.dat").write_text("# Time total_x total_y total_z ...\n" + "\n".join(rows) + "\n")


def test_a_solve_that_never_converged_is_read_over_its_tail_and_says_how_far_off_it_may_be(tmp_path):
    # a bluff part's laminar wake can oscillate for good (lbracket_b): its last iteration is one instant of that
    tf = F.TestFlow(flow=(1.0, 0.0, 0.0), length_m=0.05)
    _tail(tmp_path, [0.020, 0.022, 0.018, 0.021, 0.019], converged=False)
    r = F.read_flow(tmp_path, tf)
    assert r["ok"] and not r["converged"] and r["samples"] == 5
    assert r["drag"] == pytest.approx(0.020) and r["spread"]["drag"] == pytest.approx(0.002)
    assert r["lift"] == pytest.approx(0.001) and r["spread"]["lift"] == pytest.approx(0.0)
    # the solve keeps a tail to read: written every TAIL_EVERY iterations, the last TAIL_KEEP kept, forces at each
    F.write_flow_setup(tmp_path, tf)
    cd = (tmp_path / "system" / "controlDict").read_text()
    assert f"writeInterval {F.TAIL_EVERY};" in cd and f"purgeWrite {F.TAIL_KEEP};" in cd
    assert F.force_command(tf).endswith("-noZero")


def test_a_converged_solve_is_read_at_its_last_time_with_nothing_to_widen(tmp_path):
    tf = F.TestFlow(flow=(1.0, 0.0, 0.0), length_m=0.05)
    _tail(tmp_path, [0.030, 0.021, 0.020], converged=True)
    r = F.read_flow(tmp_path, tf)
    assert r["converged"] and r["samples"] == 1 and r["drag"] == pytest.approx(0.020)
    assert r["spread"] == {"drag": 0.0, "lift": 0.0, "side": 0.0}
    assert not any(F.uncertainty(r, r).values())


def test_a_change_inside_the_budget_is_refused_when_an_unsettled_solve_could_put_it_outside():
    ref = {"drag": 0.02, "lift": 0.0, "side": 0.0, "spread": {"drag": 0.00004, "lift": 0.0, "side": 0.0}}
    cand = {"drag": 0.02004, "lift": 0.0, "side": 0.0, "spread": {"drag": 0.00004, "lift": 0.0, "side": 0.0}}
    c = F.change(cand, ref)
    assert c["drag"] == pytest.approx(0.002)
    u = F.uncertainty(cand, ref)
    assert u["drag"] == pytest.approx(0.004) and u["lift/drag"] == 0.0
    assert F.verdict([c], 0.005)["accept"]                  # the change alone fits
    v = F.verdict([c], 0.005, uncertain=[u])                # ...but it may be off by twice itself
    assert not v["accept"] and v["worst"] == pytest.approx(0.006) and v["quantity"] == "drag"


def test_a_turbulent_solve_is_so_many_readings_of_one_mean_and_widens_nothing_of_its_own(tmp_path):
    # the heat sink's drag swings 0.2% and its lift 1.7% of the drag for good, and the mean of a dozen of them does not
    tf = F.TestFlow(flow=(1.0, 0.0, 0.0), length_m=0.05, re=1e5)
    _tail(tmp_path, [0.020, 0.022, 0.018, 0.021, 0.019], converged=False)
    r = F.read_flow(tmp_path, tf)
    assert r["sampled"] and r["drag"] == pytest.approx(0.020)
    assert r["spread"]["drag"] == pytest.approx(0.0015811 / math.sqrt(5), rel=1e-3)          # its standard error
    assert F.settled(r, 0.04) and not F.settled(r, 0.03)
    assert not any(F.uncertainty(r, r).values())


def test_an_original_is_settled_when_it_converged_or_its_tail_moves_less_than_the_budget():
    ref = {"ok": True, "drag": 0.02, "lift": 0.0, "side": 0.0}
    assert F.settled({**ref, "spread": {"drag": 0.0, "lift": 0.0, "side": 0.0}}, 0.005)
    assert F.settled({**ref, "spread": {"drag": 0.00009, "lift": 0.0, "side": 0.0}}, 0.005)
    assert not F.settled({**ref, "spread": {"drag": 0.0, "lift": 0.0002, "side": 0.0}}, 0.005)   # 1% of the drag
    assert not F.settled({"ok": False, "why": "the solver failed"}, 0.005)


def test_a_case_solved_again_reads_nothing_of_its_last_solve():
    fields = F.solve_commands(F.TestFlow(flow=(1, 0, 0), length_m=0.05))[0]
    assert fields.startswith("rm -rf 0 [1-9]* processor* postProcessing && ")


def _rule(seen, most=3):
    """The verdict as the check reaches it: one placement at a time until it is decided."""
    for n in range(1, len(seen) + 1):
        v = F.verdict(seen[:n], 0.005, noise=0.0013, most=most)
        if v["decided"]:
            return v["accept"], n
    return None, len(seen)


def test_one_mesh_decides_only_what_its_noise_could_not_turn():
    assert _rule([{"drag": 0.0092}]) == (False, 1)
    assert _rule([{"drag": 0.0045}]) == (None, 1) and _rule([{"drag": 0.0066}]) == (None, 1)
    # ...and every quantity has to be clear of the budget for a keep
    assert _rule([{"drag": 0.0001, "lift/drag": 0.0040}]) == (None, 1)
    # once every placement is in, their mean decides however near it is
    assert _rule([{"drag": 0.0047}, {"drag": 0.0049}, {"drag": 0.0048}]) == (True, 3)
    # two placements further apart than the noise asked for are themselves the noise
    assert _rule([{"drag": 0.0060}, {"drag": -0.0030}]) == (None, 2)


#: drag, lift and side changes (% of the drag) of four live parts one and two feature levels relaxed, on three
#: placements of the mesh and on the live check's (16 Dec, CFD-NOTES), and SK08 as the live check read it
MEASURED = {
    ("ctc05", 1, True): [(.44, -.43, .06), (.21, -.06, .02), (.36, -.19, .07), (.43, -.66, -.03)],
    ("ctc05", 2, False): [(.68, -.43, .20), (.56, -.18, .30), (.49, -.32, .08), (.68, -.64, .09)],
    ("kp08", 1, True): [(.38, .04, -.01), (.31, -.10, .03), (.35, -.03, .05), (.38, .09, 0)],
    ("kp08", 2, False): [(.92, -.06, -.01), (1.0, -.06, -.01), (1.0, -.19, -.01), (.92, .04, 0)],
    ("heatsink", 1, True): [(.24, .23, .03), (.34, .18, -.05), (.28, .07, .02), (.28, .22, .02)],
    ("heatsink", 2, False): [(.45, .45, -.01), (.67, .35, -.10), (.93, .32, .01), (.45, .42, -.03)],
    ("ctc04", 1, True): [(.34, .52, -.05), (.16, .08, -.03), (.12, .16, -.01), (.34, .60, -.06)],
    ("ctc04", 2, False): [(.54, .57, -.10), (.49, .37, -.09), (.55, .39, -.11), (.55, .72, -.10)],
    ("sk08", 1, False): [(.59, -.04, .03), (1.81, -.42, .10), (1.43, -.32, -.12)],          # the live check alone
}


@pytest.mark.parametrize("part,level,kept", list(MEASURED))
def test_a_measured_candidate_gets_one_verdict_whichever_placements_it_was_measured_on(part, level, kept):
    import itertools
    seen = [dict(zip(("drag", "lift/drag", "side/drag"), (x / 100 for x in c), strict=True))
            for c in MEASURED[part, level, kept]]
    assert {_rule(list(o))[0] for o in itertools.permutations(seen, 3)} == {kept}


def test_nothing_is_kept_on_one_mesh_however_little_it_reads_there():
    # a part noisier than the noise measured could read near nothing once; asked twice, it shows its own
    assert _rule([{"drag": 0.0005}]) == (None, 1) and _rule([{"drag": 0.0005}, {"drag": 0.0007}]) == (True, 2)
    assert _rule([{"drag": 0.0005}, {"drag": 0.0140}]) == (None, 2)
    assert _rule([{"drag": 0.0005}], most=1) == (True, 1)                    # ...unless one is all there is to be


def test_a_candidate_is_set_beside_the_original_on_its_own_placement_and_one_without_either_is_left_out():
    ok = {"ok": True, "drag": 0.02, "lift": 0.0, "side": 0.0}
    refs = [ok, {**ok, "drag": 0.04}, {**ok, "settled": False}, ok]
    cands = [{**ok, "drag": 0.0202}, {**ok, "drag": 0.0402}, ok, {"ok": False}]
    changes, uncertain = F.compared(cands, refs)
    assert [c["drag"] for c in changes] == [pytest.approx(0.01), pytest.approx(0.005)] and len(uncertain) == 2
