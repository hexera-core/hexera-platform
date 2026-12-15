# Responsibility: Verify a body-fitted plan asks for a machine that holds it, rather than being
# refused for not fitting one nobody chose.
# Boundaries: the plan's memory arithmetic, contracts/mesh_machine's choice, and the driver's own
# order of operations. No mesher, no provider call, no model.
#
# WHY THIS FILE EXISTS. The first run of the real Corintis cold plate through the whole product,
# 9 December, ended here:
#
#     bodyfit: the plan was refused before meshing - this plan is 69,704,256 cells, which needs
#     about 140.3 GB at 1610 B/cell with a 1.25x margin, against 30.9 GB available.
#
# 30.9 GB is 0.9 x the Cloud Run mesh job's 32 GiB. `driver.available_bytes` reads
# contracts/mesh_machine for the machine the job was given, and its docstring is explicit that
# pricing against the composing host's RAM would be wrong in both directions. Nothing ever WROTE a
# decision for this engine, so the read returned nothing, `usable_gib(None)` answered Cloud Run,
# and the plate was priced against a machine a quarter of the size the plan needed. The customer
# was then told the mesh was "over the 19,207,307-cell limit" and offered less detail, when their
# stated requirement was 12 to 15 cells across the channel.
#
# RUN-1, from contracts/mesh_machine's own header: "a bigger machine replaces shrinking a mesh to
# fit ... only a plan past the largest machine is coarsened, the last resort". Six engines ask for
# one. cfmesh_conjugate's driver carries the comment describing this same bug before it was fixed
# there: "this one did not, so every conjugate mesh landed on Cloud Run whatever it needed and a
# part that wanted more was simply refused for being too big."
from __future__ import annotations

import meshpipeline.engines.bodyfit.spec as SPECMOD
import meshpipeline.engines.registry as REG

import ast
import inspect
import json
from pathlib import Path

import pytest

from meshpipeline.contracts import mesh_machine as MM
from meshpipeline.engines.bodyfit import driver as DRV
from meshpipeline.engines.bodyfit import plan as PLAN
from meshpipeline.engines.bodyfit.plan import Box, plan_for_passages

M = 1e-3
UM = 1e-6

#: The real part, the same boxes the refusal test uses, so this prices the plate and not a shape
#: invented to make a point.
PLATE = Box("plate", (0.0, 20.1102 * M, 0.0), (177.5 * M, 61.9462 * M, 101.0 * M))
FIN = Box("fin_field", (0.0, 21.610162 * M, 0.0), (57.71 * M, 23.11 * M, 50.01 * M))
CHANNEL = 100.63 * UM
DEPTH = 1.4998 * M

#: The placement reading `check_plan` requires, real rather than empty: the plate holds the whole
#: fin field, so the first of its three questions passes and the size refusal below is what is
#: being tested. See the preflight test file for why the keyword has no default.
ON_THE_PART: dict = {"coolant": (FIN.lo, FIN.hi)}


def _plate_plan():
    return plan_for_passages(PLATE, FIN, CHANNEL, DEPTH)


def _as_the_driver_prices_it(plan):
    """The two numbers the driver hands to `choose`, read off the same constants it reads."""
    return (plan.peak_bytes() * PLAN.MEMORY_MARGIN / (1024.0 ** 3),
            plan.total_cells() * PLAN.WRITTEN_BYTES_PER_CELL / (1024.0 ** 3))


# #
# the machine
# #

def test_the_real_plate_asks_for_a_machine_instead_of_being_refused():
    plan = _plate_plan()
    process, files = _as_the_driver_prices_it(plan)
    d = MM.choose(process_gib=process, workspace_gib=files, why="test")
    assert d["where"] == "gce", (
        f"the plate needs {process:.0f} GiB and Cloud Run has {MM.CLOUD_RUN_GIB:.0f}: "
        f"{json.dumps(d)}")
    assert d["over_ceiling"] is False, "the plate is nowhere near the ceiling"
    assert d["machine"] != MM.CEILING.name, (
        "a plate that lands on the largest machine allowed leaves no room for a bigger part")


def test_the_machine_it_asks_for_is_one_the_gate_then_admits():
    """THE WHOLE POINT. A machine chosen on one number and a gate refusing on another is the bug
    with extra steps: the plan has to pass `refuse_for_memory` on the machine that was chosen."""
    plan = _plate_plan()
    process, files = _as_the_driver_prices_it(plan)
    d = MM.choose(process_gib=process, workspace_gib=files, why="test")
    chosen = MM._by_name(d["machine"])
    assert chosen is not None
    admitted = MM.usable_gib(chosen) * (1024.0 ** 3)
    assert PLAN.refuse_for_memory(plan, admitted) == "", (
        "the machine the engine asked for does not hold the plan it asked for it with: "
        + PLAN.refuse_for_memory(plan, admitted))


def test_the_cloud_run_share_is_what_refused_the_plate():
    """The number in the real refusal, so this file is anchored to the run it came from rather
    than to my retelling of it."""
    cloud = MM.usable_gib(None) * (1024.0 ** 3)
    assert cloud / 1e9 == pytest.approx(30.9, abs=0.1)
    plan = _plate_plan()
    assert PLAN.refuse_for_memory(plan, cloud) != "", (
        "on Cloud Run's share the plate must still be refused: that refusal is correct, and the "
        "fix is the machine, not the gate")
    # ...and the ceiling the customer was quoted moves with the machine
    assert int(cloud / PLAN.PEAK_BYTES_PER_CELL) == pytest.approx(19_207_307, rel=0.001)
    best = MM.usable_gib(MM._by_name("n2-highmem-32")) * (1024.0 ** 3)
    assert int(best / PLAN.PEAK_BYTES_PER_CELL) > 150_000_000


def test_a_plan_that_fits_cloud_run_does_not_buy_a_machine():
    """A VM for every mesh would be the opposite mistake and it costs real money."""
    d = MM.choose(process_gib=4.0, workspace_gib=2.0, why="test")
    assert d["where"] == "cloud_run" and d["machine"] is None


def test_a_plan_past_the_largest_machine_is_still_coarsened():
    """The last resort survives the fix: asking for a bigger box is not unlimited."""
    d = MM.choose(process_gib=10_000.0, workspace_gib=1.0, why="test")
    assert d["machine"] == MM.CEILING.name
    assert d["over_ceiling"] is True
    assert "coarsened" in d["words"]


# #
# the wiring, which is the part that was missing
# #

def test_the_driver_writes_a_decision_before_the_gate_reads_one():
    """`available_bytes` has always read the record. Nothing wrote one, which is why the plate was
    priced against Cloud Run. Read off the source so the ORDER is what is asserted: a write after
    the gate would price the run on the machine it was about to be refused for."""
    src = inspect.getsource(DRV)
    tree = ast.parse(src)
    fn = next((n for n in ast.walk(tree)
               if isinstance(n, (ast.AsyncFunctionDef, ast.FunctionDef)) and n.name == "drive"),
              None)
    assert fn is not None, "driver.drive is gone; this test is about its order of operations"

    wrote = checked = None
    for node in ast.walk(fn):
        if not isinstance(node, ast.Call):
            continue
        name = ast.unparse(node.func)
        if name.endswith("MM.write") and wrote is None:
            wrote = node.lineno
        if name.endswith("check_plan") and checked is None:
            checked = node.lineno
    assert wrote is not None, (
        "driver.drive never writes a machine decision, so available_bytes reads nothing and "
        "every plan is priced against the Cloud Run share - the defect this file exists for")
    assert checked is not None, "driver.drive no longer checks the plan"
    assert wrote < checked, (
        f"the machine is written at line {wrote} and the gate reads it at {checked}: a decision "
        "written after the gate prices the run on a machine it has already been refused for")


def test_available_bytes_reports_the_machine_that_was_written(tmp_path: Path):
    """The read half, measured rather than assumed: with a decision in the workspace the engine
    prices against that machine's share, and with none it prices against Cloud Run."""
    assert DRV.available_bytes(tmp_path) == pytest.approx(MM.usable_gib(None) * 1024.0 ** 3)
    MM.write(tmp_path, MM.choose(process_gib=200.0, workspace_gib=50.0, why="test"))
    got = DRV.available_bytes(tmp_path)
    assert got > MM.usable_gib(None) * 1024.0 ** 3
    assert got == pytest.approx(MM.usable_gib(MM._by_name("n2-highmem-32")) * 1024.0 ** 3)


# #
# the two constants
# #

def test_the_memory_margin_is_one_number_read_by_both():
    """A margin restated in two places is the trap this project has hit before: the gate and the
    machine choice would disagree about what fits, in whichever direction the drift went."""
    default = inspect.signature(PLAN.refuse_for_memory).parameters["margin"].default
    assert default == PLAN.MEMORY_MARGIN
    assert PLAN.MEMORY_MARGIN == 1.25, "the measured margin, not a round number someone liked"


def test_the_disk_figure_is_declared_here_rather_than_borrowed():
    """cfmesh_conjugate's budget carries the same two numbers for the same reason, and reaching
    into it is what tests/unit/architecture/test_engine_contract_layers forbids."""
    assert PLAN.WRITTEN_BYTES_PER_CELL > PLAN.PEAK_BYTES_PER_CELL * 0.5
    here = Path(inspect.getfile(PLAN)).parent
    # IMPORTS, not mentions. _shared.py names cfmesh_conjugate in a comment, citing the same split
    # for the same measured reason, and a comment that credits its source is the opposite of the
    # thing being guarded against.
    for py in sorted(here.glob("*.py")):
        for node in ast.walk(ast.parse(py.read_text(encoding="utf-8"))):
            mods = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                mods = [node.module or ""]
            assert not any("cfmesh_conjugate" in m for m in mods), (
                f"{py.name}:{node.lineno} imports another engine's bundle: {mods}")


def test_the_disk_figure_sizes_a_disk_and_not_the_machine():
    """`choose` adds the workspace only on Cloud Run, which holds it in memory; on a VM it is on
    disk. So a large workspace must not by itself buy a bigger machine."""
    small = MM.choose(process_gib=100.0, workspace_gib=1.0, why="test")
    large = MM.choose(process_gib=100.0, workspace_gib=900.0, why="test")
    assert small["machine"] == large["machine"], (
        "the workspace moved the machine, so a mesh would be priced as though its files lived in "
        "the VM's RAM")


# #
# and when it IS refused, the advice names something the customer has not already done
# #
#
# The same run read this, at "standard" fidelity:
#
#   "You can run it again ..., or ask for less detail - for example 'standard' instead of 'max'."
#
# The only action offered was the one already taken, and the sentence read as though the customer
# had asked for max when they had asked for 12 to 15 cells across a channel.

CELLS = {"cells": 69_704_256, "limit": 19_207_307}


def test_the_advice_names_a_rung_below_the_one_in_force():
    from meshpipeline.contracts.failure_cause import FailureCause, describe
    _, how = describe(FailureCause.CELL_BUDGET,
                      {**CELLS, "fidelity": "standard", "coarser_fidelity": "draft"})
    assert "'draft' instead of 'standard'" in how, how
    assert "instead of 'max'" not in how, (
        "the old wording offered a rung the run was not on: " + how)


def test_the_advice_does_not_offer_what_is_already_in_force():
    """Whatever the rung, the sentence must never propose the rung the run used."""
    from meshpipeline.contracts.failure_cause import FailureCause, describe
    for now in DRV.FIDELITY_ORDER:
        down = DRV._coarser(now)
        _, how = describe(FailureCause.CELL_BUDGET,
                          {**CELLS, "fidelity": now, "coarser_fidelity": down})
        assert f"ask for less detail: '{now}'" not in how, (
            f"at {now} the advice offered {now}: {how}")
        if down:
            assert f"'{down}'" in how, how


def test_the_coarsest_rung_is_told_there_is_nothing_to_turn_down():
    from meshpipeline.contracts.failure_cause import FailureCause, describe
    coarsest = DRV.FIDELITY_ORDER[0]
    assert DRV._coarser(coarsest) == ""
    _, how = describe(FailureCause.CELL_BUDGET,
                      {**CELLS, "fidelity": coarsest, "coarser_fidelity": ""})
    assert "nothing to turn down" in how, how
    assert "instead of" not in how, ("a rung was named when none exists: " + how)


def test_an_engine_with_no_ladder_gets_no_invented_setting():
    """contracts/failure_cause cannot import an engine, so the rung names come from the refusal's
    own facts. Without them the advice has to stay general rather than name a setting that may
    not exist in whichever engine was running."""
    from meshpipeline.contracts.failure_cause import FailureCause, describe
    _, how = describe(FailureCause.CELL_BUDGET, dict(CELLS))
    assert "ask for less detail." in how
    for rung in DRV.FIDELITY_ORDER:
        assert f"'{rung}'" not in how, how


def test_the_ladder_goes_both_ways():
    """`_finer` existed for a review that asks for more. Nothing said what there was less of,
    which is why the refusal could only name a rung by guessing."""
    for i, now in enumerate(DRV.FIDELITY_ORDER):
        down, up = DRV._coarser(now), DRV._finer(now)
        assert down == (DRV.FIDELITY_ORDER[i - 1] if i else "")
        assert up == (DRV.FIDELITY_ORDER[i + 1] if i + 1 < len(DRV.FIDELITY_ORDER) else "")
    assert DRV._coarser("not a rung") == ""


def test_the_refusal_carries_the_rungs_the_advice_needs():
    """The write half: a refusal built with a fidelity must put both words in its facts, or the
    advice above has nothing to read."""
    from meshpipeline.engines.bodyfit.preflight import check_plan
    cloud = MM.usable_gib(None) * (1024.0 ** 3)
    r = check_plan(_plate_plan(), surface_bounds=ON_THE_PART, passage_m=CHANNEL, available_bytes=cloud,
                   fidelity="standard", coarser_fidelity="draft")
    assert r is not None, "the plate on Cloud Run's share must still be refused"
    assert r.facts["fidelity"] == "standard"
    assert r.facts["coarser_fidelity"] == "draft"
    # ...and a caller that says nothing leaves them empty rather than guessing
    r2 = check_plan(_plate_plan(), surface_bounds=ON_THE_PART, passage_m=CHANNEL, available_bytes=cloud)
    assert r2 is not None and r2.facts["fidelity"] == "" and r2.facts["coarser_fidelity"] == ""


def test_the_driver_tells_the_refusal_which_rung_it_used():
    """Read off the source: the call has to pass both, or every refusal carries empty rungs and
    the advice silently falls back to the general wording."""
    call = next((n for n in ast.walk(ast.parse(inspect.getsource(DRV)))
                 if isinstance(n, ast.Call) and ast.unparse(n.func).endswith("check_plan")), None)
    assert call is not None, "driver no longer calls check_plan"
    kw = {k.arg for k in call.keywords}
    assert {"fidelity", "coarser_fidelity"} <= kw, (
        f"driver.check_plan passes {sorted(kw)}: without the rungs the advice cannot name one")


# #
# and the box it asks for has to outlive the build this engine says it did
# #
#
# The VM self-deletes at run_timeout + LIFETIME_MARGIN_S, so run_timeout is not a patience limit
# on this route, it is how long the plate is allowed to exist. The old expression was
# min(72_000, OPENFOAM_COMMAND_TIMEOUT * 20), which read 30,000 s here: a 9.33 h wall under a
# build the engine's own validation_notes record at 28.34 h.

def _hours_in_validation_notes() -> float:
    """The longest build this engine says it has finished, read off its own declaration."""
    import re
    notes = REG.get_spec("bodyfit").validation_notes or ""
    found = [float(h) for h in re.findall(r"([0-9]+\.[0-9]+|[0-9]+) h\b", notes)]
    assert found, "validation_notes no longer states a build time: " + notes[:200]
    return max(found)


def test_the_box_outlives_the_build_this_engine_says_it_did():
    from meshpipeline.adapters.mesh_execution import gce_vm as GCE
    said_h = _hours_in_validation_notes()
    wall_h = (REG.get_spec("bodyfit").run_policy.run_timeout() + GCE.LIFETIME_MARGIN_S) / 3600.0
    assert wall_h > said_h, (
        f"the VM is deleted at {wall_h:.2f} h and this engine says it built a plate in "
        f"{said_h:.2f} h, so its own measured run would be killed with the mesh unfinished")


def test_the_environment_cannot_shorten_the_wall_below_a_measured_run(monkeypatch):
    """The lever may lengthen the wall for a slower part. A dev config must not be able to
    shorten it: `min` is what turned a 20 h policy into a 9.33 h one here."""
    from meshpipeline.settings import runtime as rtcfg
    policy = REG.get_spec("bodyfit").run_policy
    for tiny in (1, 60, 1500):
        monkeypatch.setattr(rtcfg, "OPENFOAM_COMMAND_TIMEOUT", tiny, raising=False)
        assert policy.run_timeout() == SPECMOD.PLATE_RUN_S, (
            f"OPENFOAM_COMMAND_TIMEOUT={tiny} shortened the wall to "
            f"{policy.run_timeout()} s, under the floor {SPECMOD.PLATE_RUN_S}")


def test_the_environment_can_still_lengthen_it(monkeypatch):
    from meshpipeline.settings import runtime as rtcfg
    policy = REG.get_spec("bodyfit").run_policy
    monkeypatch.setattr(rtcfg, "OPENFOAM_COMMAND_TIMEOUT", 20_000, raising=False)
    assert policy.run_timeout() == 400_000


def test_the_floor_is_stated_once_and_read_from_there():
    """Not a literal in the lambda: the number carries the reason it is that number, and a test
    that reads it from somewhere else would pass while the policy used a different one."""
    import inspect
    src = inspect.getsource(SPECMOD)
    line = next(ln for ln in src.splitlines() if "run_timeout=lambda" in ln)
    assert "PLATE_RUN_S" in line, line
    assert "min(" not in line, ("a cap is back in the lever: " + line)
