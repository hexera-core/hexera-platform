"""The acceptance verdict has to name the cause it was handed and qualify the claims it makes.

WHY THIS FILE EXISTS. Four sentences in `collect` misled a reader on one real run, run500, which
was killed by its own 7200 s per-stage timeout after spending 6351.8 s of it building the
coolant-to-metal interface map. The verdict it produced said the run "either diverged or hit an
error" when the driver was already holding rc 124 and the stage duration; it said to "Raise
--iterations" when the run had stopped at iteration 9 of 200 so the cap was never binding; it
called a temperature from an unsettled field "the converged minimum temperature" that "is in the
answer rather than on the way to it"; and its passing arm said the heat agreed without the
convergence caveat its failing arm carries. Following its advice would have bought another run with
the same ending.

A FIFTH defect sat under all of them: `read_log` counted the last `Time = N` header, which on a
killed run belongs to an iteration that never finished. run500 reported 10 iterations and a state
stitched from two: the fluid's residuals and Min/max T from the half-printed iteration 10 beside
the solid's and chip's from iteration 9. Measured on that log, it made the fluid look better
converged than it was (fluid:Uy 0.055 against the true 0.0868, fluid:h 0.0729 against 0.0813).

NONE OF THIS WEAKENS THE VERDICT, and one test here pins that: `ok` is `not problems`, and every
non-converged run appends a problem before any of this prose is reached, so the changes are
rewordings and reclassifications rather than removed checks.

cht.py lives in devtools/ and is not importable as a package, so it is loaded by path.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

_CHT = Path(__file__).resolve().parents[3] / "devtools" / "semiconductor" / "cht.py"


def _load():
    spec = importlib.util.spec_from_file_location("_cht_verdict_prose", _CHT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def cht():
    if not _CHT.is_file():
        pytest.skip(f"no {_CHT}")
    return _load()


#: The plate's heat, in WATTS: 100 W/cm2 over the 2.540349e-3 m2 face the mesh gave it, which is
#: the 2540.3 W the real solve was measured at. The same run, stated the way `mode power` takes it.
_PLATE_WATTS = 2540.349


def _spec(cht, iterations=200):
    return cht.SolveSpec(inlet="inlet", outlet="outlet", heated_face="domain_box",
                         heated_region="chip", inlet_axis="zmin", iterations=iterations,
                         heat_power=_PLATE_WATTS)


# --------------------------------------------------------------- logs
def _iteration(n, *, finish=True, fluid_h=0.08, solid_h=0.09, t_fluid=(300.0, 301.7)):
    """One outer iteration as chtMultiRegionSimpleFoam prints it."""
    out = [f"Time = {n}", "", "Solving for fluid region fluid",
           "DILUPBiCGStab:  Solving for Ux, Initial residual = 0.0043, "
           "Final residual = 4e-06, No Iterations 2",
           f"DILUPBiCGStab:  Solving for h, Initial residual = {fluid_h}, "
           "Final residual = 4e-04, No Iterations 2",
           f"Min/max T:{t_fluid[0]} {t_fluid[1]}"]
    if finish:
        out += ["GAMG:  Solving for p_rgh, Initial residual = 0.024, "
                "Final residual = 2e-04, No Iterations 51",
                "Solving for solid region solid",
                f"GAMG:  Solving for h, Initial residual = {solid_h}, "
                "Final residual = 8e-04, No Iterations 11",
                "Min/max T:300.01536 303.87327",
                f"ExecutionTime = {6351.8 + 104.3 * n} s  ClockTime = {int(6352 + 104 * n)} s"]
    return "\n".join(out) + "\n"


def _converged_log(n=200):
    """A run whose last iteration meets every target."""
    body = "".join(_iteration(i) for i in range(1, n))
    return body + _iteration(n, fluid_h=1e-9, solid_h=1e-9).replace(
        "Initial residual = 0.0043", "Initial residual = 1e-9").replace(
        "Initial residual = 0.024", "Initial residual = 1e-9")


# --------------------------------------------------------------- two numbers, two windows
def test_the_iteration_the_run_reached_is_reported_even_if_it_did_not_finish(cht):
    # THE COUNT IS WHERE THE RUN GOT TO. `Time = N` is printed on the way IN, so a run killed
    # inside iteration 4 reached 4, and "stopped at iteration 4 of 200" is what a reader wants.
    # Counting only FINISHED iterations was tried first and is wrong: see the compatibility test
    # below for what it broke.
    text = "".join(_iteration(i) for i in (1, 2, 3)) + _iteration(4, finish=False)
    iterations, _res, _lo, _hi, _elo, _ehi = cht.read_log(text)
    assert iterations == 4


def test_the_state_reported_is_not_stitched_from_two_iterations(cht):
    # THE DEFECT, AND IT IS THE READINGS AND NOT THE COUNT. run500's iteration 10 printed the
    # fluid and nothing else, so the fluid's residual came from iteration 10 while the solid's and
    # chip's came from 9. A state that never existed. Measured on that log it reported fluid:Uy as
    # 0.055 where the last complete value was 0.0868, so the fluid looked about 19% better
    # converged than it was.
    text = ("".join(_iteration(i) for i in (1, 2))
            + _iteration(3, fluid_h=0.0813, t_fluid=(300.0, 301.7))
            + _iteration(4, finish=False, fluid_h=0.0001, t_fluid=(288.0, 301.7)))
    iterations, res, lo, _hi, _elo, _ehi = cht.read_log(text)
    assert iterations == 4, "the count is where it got to"
    assert res["fluid:h"][1] == pytest.approx(0.0813), (
        "the half-finished iteration's residual was reported as the run's state")
    assert lo == pytest.approx(300.0), (
        "the half-finished iteration's temperature was reported as the final one")
    assert res["fluid:h"][1] != pytest.approx(0.0001)


def test_the_transient_also_ignores_the_half_finished_iteration(cht):
    # `t_ever_min` is the coldest the field was at ANY iteration, and it feeds a note about the
    # relaxation being aggressive. A 288 K excursion that only a killed half-iteration ever printed
    # would put a sentence about this mesh's relaxation into the report on no evidence.
    text = ("".join(_iteration(i) for i in (1, 2))
            + _iteration(3, t_fluid=(300.0, 301.7))
            + _iteration(4, finish=False, t_fluid=(288.0, 301.7)))
    _it, _res, _lo, _hi, ever_lo, _ehi = cht.read_log(text)
    assert ever_lo == pytest.approx(300.0)


def test_an_abbreviated_log_with_no_execution_time_reads_as_it_always_did(cht):
    # THE COMPATIBILITY THIS COST ME. Fixtures across this suite write COMPLETE iterations and no
    # ExecutionTime, because until now nothing read one - see
    # test_conjugate_review_fixes.py::test_the_converged_temperature_is_told_apart_from_the_transient,
    # which builds two full iterations that way and asserts the second one's temperatures. A reader
    # that counts only finished iterations reports 0 for all of them and judges their readings as
    # though nothing ran. So an absent ExecutionTime means "not instrumented", never "not finished".
    text = "".join(_iteration(i, finish=False) for i in (1, 2))
    iterations, res, lo, hi, _elo, _ehi = cht.read_log(text)
    assert iterations == 2
    assert "fluid:h" in res
    assert (lo, hi) == (pytest.approx(300.0), pytest.approx(301.7))


def test_a_complete_run_counts_every_iteration_as_before(cht):
    # The common case must not move: a log that ends cleanly reports its last iteration.
    iterations, _r, _lo, _hi, _elo, _ehi = cht.read_log("".join(_iteration(i)
                                                                for i in range(1, 21)))
    assert iterations == 20


# --------------------------------------------------------------- the cause is named, not guessed
def test_a_run_killed_by_its_timeout_is_told_so_and_not_asked_to_look_for_divergence(cht, tmp_path):
    r = cht.collect(tmp_path, _spec(cht), "".join(_iteration(i) for i in range(1, 10)),
                    exit_code=124, stage_seconds=7200.0, timeout_seconds=7200)
    stopped = next(p for p in r.problems if "stopped at iteration" in p)
    assert "KILLED BY ITS OWN TIMEOUT" in stopped
    assert "7200" in stopped
    assert "diverged" not in stopped, (
        "the verdict still offers divergence as a cause when it was handed rc 124")
    assert "raise --timeout" in stopped


def test_a_run_that_exited_nonzero_for_another_reason_says_the_code(cht, tmp_path):
    r = cht.collect(tmp_path, _spec(cht), "".join(_iteration(i) for i in range(1, 10)),
                    exit_code=1)
    stopped = next(p for p in r.problems if "stopped at iteration" in p)
    assert "exited 1" in stopped
    assert "KILLED BY ITS OWN TIMEOUT" not in stopped


def test_a_caller_that_knows_nothing_gets_the_wording_it_had_before(cht, tmp_path):
    # semi.py calls collect positionally with no exit code. Its verdict must not change.
    text = "".join(_iteration(i) for i in range(1, 10))
    r = cht.collect(tmp_path, _spec(cht), text)
    stopped = next(p for p in r.problems if "stopped at iteration" in p)
    assert "It either diverged or hit an error" in stopped
    assert cht.collect(tmp_path, _spec(cht), text, exit_code=0).problems[0] == stopped


# --------------------------------------------------------------- the advice fits the run
def test_a_run_that_stopped_early_is_not_told_to_raise_the_iteration_cap(cht, tmp_path):
    # THE EXPENSIVE WRONG ANSWER. run500 stopped at 9 of 200, so --iterations was never the
    # binding constraint and raising it buys another run with the same ending.
    r = cht.collect(tmp_path, _spec(cht), "".join(_iteration(i) for i in range(1, 10)),
                    exit_code=124, stage_seconds=7200.0, timeout_seconds=7200)
    unmet = next(p for p in r.problems if "never met their targets" in p)
    assert "Raise --iterations" not in unmet
    assert "never reached its iteration cap" in unmet


def test_a_run_that_used_every_iteration_is_still_told_to_raise_the_cap(cht, tmp_path):
    # And the advice must survive where it is right, which is the whole reason it was written.
    r = cht.collect(tmp_path, _spec(cht, iterations=20),
                    "".join(_iteration(i) for i in range(1, 21)))
    unmet = next(p for p in r.problems if "never met their targets" in p)
    assert "Raise --iterations" in unmet


# --------------------------------------------------------------- claims about convergence
def test_a_sub_inlet_temperature_on_an_unsettled_field_is_not_called_the_converged_minimum(
        cht, tmp_path):
    text = ("".join(_iteration(i) for i in (1, 2))
            + _iteration(3, t_fluid=(280.0, 301.7)))
    r = cht.collect(tmp_path, _spec(cht), text)
    assert not r.converged
    cold = next(p for p in r.problems if "below the" in p and "coolant enters at" in p)
    assert "converged minimum temperature" not in cold
    assert "in the answer rather than on the way to it" not in cold
    assert "has not converged" in cold


def test_a_sub_inlet_temperature_on_a_converged_field_keeps_the_original_wording(cht, tmp_path):
    # Where the claim is true it has to still be made: this is the gate that caught three parts.
    text = _converged_log(4).replace("Min/max T:300.0 301.7", "Min/max T:280.0 301.7")
    r = cht.collect(tmp_path, _spec(cht, iterations=4), text)
    assert r.converged, r.residuals
    cold = next(p for p in r.problems if "below the" in p and "coolant enters at" in p)
    assert "in the answer rather than on the way to it" in cold


# --------------------------------------------------------------- both arms name the dependency
def _readings(ws: Path, cht, spec, *, q_scale=1.0):
    """A workspace whose four heat readings agree, which is what drives the PASSING arm."""
    # The area the mesh gave the heated face. `heatedArea` still reports it; Q_in no longer
    # contains it, because the condition imposes the watts.
    area = 2.540349e-3
    q_in = spec.heat_power
    mdot = 0.014178998
    d_t = q_in / (mdot * spec.coolant.cp)

    def dat(region, fn, header, row):
        d = ws / cht.POST / region / fn / "0"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{fn}.dat").write_text("# " + " ".join(header) + chr(10)
                                     + " ".join(str(x) for x in row) + chr(10))

    dat("fluid", cht.FN_INLET, ["Time", "Area", "sum(phi)"], [9, 1.3766e-05, -mdot])
    dat("fluid", cht.FN_OUTLET, ["Time", "Area", "sum(phi)"], [9, 1.3766e-05, mdot])
    dat("fluid", "inletBulkT", ["Time", "weightedSum(T)"], [9, -mdot * 300.0])
    dat("fluid", "outletBulkT", ["Time", "weightedSum(T)"], [9, mdot * (300.0 + d_t)])
    dat("chip", cht.FN_HEATED_AREA, ["Time", "Area", "areaAverage(T)"], [9, area, 310.0])
    for region, fn, patch in (
            ("solid", cht.FN_HEAT_SOLID, "solid_to_fluid"),
            ("fluid", cht.FN_HEAT_FLUID, "fluid_to_solid"),
            ("chip", cht.heat_function("chip"), "chip_to_solid"),
            ("solid", cht.FN_HEAT_SOLID, "solid_to_chip")):
        d = ws / cht.POST / region / fn / "0"
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{fn}.dat"
        head = "# Time patch min max integral" + chr(10)
        line = f"9 {patch} -1 1 {q_in * q_scale}" + chr(10)
        f.write_text((f.read_text() if f.exists() else head) + line)
    return q_in


def test_the_passing_arm_says_the_agreement_is_not_yet_evidence_when_the_run_is_unconverged(
        cht, tmp_path):
    # THE MIRROR OF THE DEFECT. The failing arm already says a gap is "either a mesh that is not
    # transferring what its interface says it is or a run nowhere near converged". The passing arm
    # said only that the heat agreed, so on a run where almost nothing has happened two small
    # readings inside the 5% allowance produce a stored note that reads as the mesh conserving
    # energy. On run500 the coolant had picked up 2.789 W of an eventual 2540.3 W.
    spec = _spec(cht)
    _readings(tmp_path, cht, spec)
    r = cht.collect(tmp_path, spec, "".join(_iteration(i) for i in range(1, 10)),
                    exit_code=124)
    assert not r.converged
    agrees = [n for n in r.notes if "heat agrees to" in n]
    assert agrees, f"the passing arm never fired, so this test checked nothing. notes={r.notes} "
    for n in agrees:
        assert "not yet evidence about the mesh" in n


def test_the_passing_arm_stays_plain_on_a_converged_run(cht, tmp_path):
    spec = _spec(cht, iterations=4)
    _readings(tmp_path, cht, spec)
    r = cht.collect(tmp_path, spec, _converged_log(4))
    assert r.converged, r.residuals
    agrees = [n for n in r.notes if "heat agrees to" in n]
    assert agrees, f"the passing arm never fired. notes={r.notes}"
    for n in agrees:
        assert "not yet evidence" not in n


# --------------------------------------------------------------- nothing here weakens the verdict
def test_no_rewording_can_let_an_unconverged_run_pass(cht, tmp_path):
    # `ok` is `not problems`, and a non-converged run always appends one before any of this prose
    # is reached. That is the property that makes these changes rewordings rather than lost checks,
    # and it is worth pinning so a later reader does not re-tighten them.
    spec = _spec(cht)
    _readings(tmp_path, cht, spec)
    for kw in ({}, {"exit_code": 0}, {"exit_code": 1},
               {"exit_code": 124, "stage_seconds": 7200.0, "timeout_seconds": 7200}):
        r = cht.collect(tmp_path, spec, "".join(_iteration(i) for i in range(1, 10)), **kw)
        assert not r.converged
        assert r.ok is False, kw
        assert r.problems
