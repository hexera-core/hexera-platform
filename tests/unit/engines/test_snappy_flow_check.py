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


def test_a_candidates_change_is_judged_on_every_quantity_against_the_budget_and_the_noise():
    ref = {"drag": 0.02, "lift": 0.0, "side": 0.0}
    c = F.change({"drag": 0.0201, "lift": 0.00005, "side": 0.0}, ref)
    assert c["drag"] == pytest.approx(0.005) and c["lift/drag"] == pytest.approx(0.0025)
    v = F.verdict(c, 0.005)
    assert v["accept"] and v["quantity"] == "drag"
    v = F.verdict({"drag": -0.022, "side/drag": -0.017}, 0.005, floor={"drag": 0.0015})
    assert not v["accept"] and v["worst"] == pytest.approx(0.022) and not v["within_noise"]
    # a change under the mesh's own floor is the noise's, said so
    assert F.verdict({"drag": 0.006}, 0.005, floor={"drag": 0.008})["within_noise"]
    assert not F.verdict({}, 0.005)["accept"]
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
    assert F.verdict(c, 0.005)["accept"]                    # the change alone fits
    v = F.verdict(c, 0.005, uncertain=u)                    # ...but it may be off by twice itself
    assert not v["accept"] and v["worst"] == pytest.approx(0.006) and v["quantity"] == "drag"


def test_an_original_is_settled_when_it_converged_or_its_tail_moves_less_than_the_budget():
    ref = {"ok": True, "drag": 0.02, "lift": 0.0, "side": 0.0}
    assert F.settled({**ref, "spread": {"drag": 0.0, "lift": 0.0, "side": 0.0}}, 0.005)
    assert F.settled({**ref, "spread": {"drag": 0.00009, "lift": 0.0, "side": 0.0}}, 0.005)
    assert not F.settled({**ref, "spread": {"drag": 0.0, "lift": 0.0002, "side": 0.0}}, 0.005)   # 1% of the drag
    assert not F.settled({"ok": False, "why": "the solver failed"}, 0.005)


def test_a_case_solved_again_reads_nothing_of_its_last_solve():
    fields = F.solve_commands(F.TestFlow(flow=(1, 0, 0), length_m=0.05))[0]
    assert fields.startswith("rm -rf 0 [1-9]* processor* postProcessing && ")
