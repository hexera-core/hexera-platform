# Responsibility: Give every cfMesh step, and the engine run as a whole, a wall-clock budget scaled by the plan's cells,
# decide before the mesher starts whether the run can fit the machine's memory at all, and word both in plain terms.
# Owns: the measured rates and fixed parts each budget is built from, the budget arithmetic, the memory estimate against
# the machine, and the sentences a budget stop or an early stop is told in.
# Boundaries: pure arithmetic over the plan's numbers, plus one read of the case's run plan and of the machine's memory.
# It starts nothing and stops nothing: engines/cfmesh/native and engines/cfmesh/rescue run the steps under these budgets.
"""A cfMESH STEP NEVER RUNS PAST ITS BUDGET (TIME-28).

A real console run of a 2.5 M-cell wing sat in cfMesh for 2 h 45 min (the mesher's layer phase silent for 22 minutes,
then 17 optimiser loops for over half an hour) before it failed its last check, and only then did the next engine
build a good mesh in 5 minutes. The run's only clocks were the machine's wall (a VM: 20 hours) and the rescue's guard
(3 times its planned work at a slow rate: 6.5 hours for the optimiser on 2.3 M cells). So each step now has a budget
from the cells the plan asks for, and so has the engine:

    budget = BUDGET_FACTOR x (fixed part + planned work / measured rate)

THE RATES ARE MEASURED (lab VM areen-testlab-1, 4-5 cores per job, the cfMesh meshes of the engine comparison of
4 Dec and the abc / bend runs on the same VM; planned = the run plan's `estimated_cells`):

    part                planned    cartesianMesh   planned cells/s
    pipe (internal)       123,663          4.8 s           25,800
    silencer (internal)   376,068         13.9 s           27,000
    elbow (internal)      300,965        192.8 s            1,560   <- a slow small case: the fixed part covers it
    tee (internal)         66,236         50.7 s            1,310   <- the same
    abc 968k (internal)   968,325   47.4-57.3 s     16,900-20,400
    abc 1.5M (internal) 1,533,700   16.2-50.6 s     30,300-94,700
    notchback           4,085,112        119.1 s           34,300
    car with wheels     5,193,376        303.3 s           17,100

MESHER_RATE is the slowest of the meshes planned at about a million cells or more (17,000/s: the car with wheels and
the 968k abc part); MESHER_FIXED_S covers every small slow case (the elbow's 193 s is 0.97 of it with the rate's
18 s added). The optimiser's rate is the car with wheels' 10 loops over 5.24 M cells in 179 s (293,000 cell-loops a
second) halved: the tangled dev meshes of TIME-7 ran 56,000-341,000, and one that does not untangle buys nothing
after its first loops (the tee: 952 s, bad faces 4,441 then never under 34). The checks after the mesh (checkMesh,
the layer census, the volume export) ran 40,000-120,000 cells a second.

THE BUDGET IS A BUDGET, NOT A GUARD (the difference from TIME-3): when one runs out the run does not replay the same
work - it keeps the best mesh so far if that mesh is valid and goes on to its checks (TIME-8), else it hands the run to
the next engine at once with the reason in plain words. A run handed on at 16 minutes is told why; a run left to its
machine's wall was told nothing for hours.

EARLY STOP (LAD-cfd-32): before the mesher starts, the cells the plan asks for are priced in memory at the product's
own FLOW_GIB_PER_MCELL (contracts/mesh_machine, RUN-9) against what the machine the run is on allows. A plan that
cannot fit is not started: it goes one machine up at once (RUN-3's step up, minutes earlier than an out-of-memory
stop), and on the largest machine it is handed to the next engine with both numbers said. The lab's wing planned
17.5 M cells (about 44 GiB) on an 18 GB slot and was stopped twice for memory after 29 and 38 minutes.
"""
from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from pathlib import Path

from meshpipeline.contracts.work_limits import GUARD_FACTOR, TIME_STEP_BUDGET

logger = logging.getLogger(__name__)

#: TIME-28: every cfMesh step and the engine as a whole run under a budget from the plan's cells; a budget that runs out
#: keeps the best valid mesh so far, else hands the run to the next engine at once - never a replay of the same work.
BUDGET_RULE = TIME_STEP_BUDGET
#: TIME-29: a running cfMesh step says how far it is, from the tool's own log (passes, bad faces left).
PROGRESS_RULE = "TIME-29"
#: LAD-cfd-32: a plan that cannot fit the machine's memory is not started.
EARLY_RULE = "LAD-cfd-32"

#: How many times the planned time a budget gives (the product's guard factor, TIME-2).
BUDGET_FACTOR = float(GUARD_FACTOR)
#: The mesher (cartesianMesh): its fixed part (seconds) and its rate (planned cells a second, wall clock) - see the
#: module docstring for the table they come from.
MESHER_FIXED_S = 180.0
MESHER_RATE = 17_000.0
#: The optimiser (improveMeshQuality): a fixed part and cell-loops a second.
OPTIMISE_FIXED_S = 60.0
OPTIMISE_RATE = 150_000.0
#: The measures after the mesh (checkMesh, the layer census, the volume export): a fixed part and cells a second.
POST_FIXED_S = 30.0
POST_RATE = 40_000.0
#: The sharp-edge finder runs in seconds on every lab surface; its budget is fixed.
FEATURES_BUDGET_S = 300.0
#: The least budget any step gets (a plan with no cells on record gets the floors).
STEP_FLOOR_S = 120.0
#: Where a case records what its budgets were and which one ran out (beside the mesh, for the run's record).
BUDGET_FILE = "cfmesh_budget.json"

#: Each step, in the words the user reads (never a tool name).
STEP_WORDS = {
    "features": "finding the sharp edges",
    "mesher": "building the cells",
    "remesh": "re-building the cells to protect the wall layers",
    "optimise": "improving cell quality",
    "post": "checking the finished cells",
    "engine": "this mesher's whole run",
}


@dataclass(frozen=True)
class StepBudget:
    """One step's budget: its planned seconds (fixed part + work / rate) and the budget (BUDGET_FACTOR times that,
    never under STEP_FLOOR_S)."""
    step: str
    cells: int
    planned_s: float
    budget_s: int

    def as_dict(self) -> dict:
        return {**asdict(self), "factor": BUDGET_FACTOR, "rule": BUDGET_RULE}


def _budget(step: str, cells: float | None, fixed: float, work: float, rate: float) -> StepBudget:
    n = max(0.0, float(cells or 0.0))
    planned = float(fixed) + (max(0.0, float(work)) / float(rate) if rate > 0 else 0.0)
    return StepBudget(step=step, cells=int(n), planned_s=round(planned, 1),
                      budget_s=int(max(STEP_FLOOR_S, BUDGET_FACTOR * planned)))


def mesher(cells: float | None) -> StepBudget:
    """The mesher's budget for a plan of `cells` cells."""
    return _budget("mesher", cells, MESHER_FIXED_S, float(cells or 0.0), MESHER_RATE)


def remesh(cells: float | None) -> StepBudget:
    """The protective re-mesh: one more mesher run of the same cells."""
    b = mesher(cells)
    return StepBudget(step="remesh", cells=b.cells, planned_s=b.planned_s, budget_s=b.budget_s)


def optimise(cells: float | None, loops: int) -> StepBudget:
    """The optimiser's budget: `loops` loops over `cells` cells."""
    return _budget("optimise", cells, OPTIMISE_FIXED_S, float(cells or 0.0) * max(1, int(loops)), OPTIMISE_RATE)


def post(cells: float | None) -> StepBudget:
    """The measures after the mesh."""
    return _budget("post", cells, POST_FIXED_S, float(cells or 0.0), POST_RATE)


def features() -> StepBudget:
    return StepBudget(step="features", cells=0, planned_s=round(FEATURES_BUDGET_S / BUDGET_FACTOR, 1),
                      budget_s=int(FEATURES_BUDGET_S))


def engine(cells: float | None, loops: int = 10) -> StepBudget:
    """The engine's budget as a whole: BUDGET_FACTOR times the planned time of one mesher run, one optimiser run and
    the measures after them - the run a plan of `cells` cells is expected to take, rescue included."""
    n = float(cells or 0.0)
    planned = mesher(n).planned_s + optimise(n, loops).planned_s + post(n).planned_s
    return StepBudget(step="engine", cells=int(n), planned_s=round(planned, 1),
                      budget_s=int(max(STEP_FLOOR_S, BUDGET_FACTOR * planned)))


def for_step(step: str, cells: float | None, *, loops: int = 10) -> StepBudget:
    """The budget of `step` ('mesher', 'remesh', 'optimise', 'post', 'features', 'engine')."""
    if step == "optimise":
        return optimise(cells, loops)
    if step == "remesh":
        return remesh(cells)
    if step == "post":
        return post(cells)
    if step == "features":
        return features()
    if step == "engine":
        return engine(cells, loops)
    return mesher(cells)


def planned_cells(workspace) -> int | None:
    """The cells the case in `workspace` was planned at (its run plan's `estimated_cells`), None when it has none."""
    from meshpipeline.engines.cfmesh.cfmesh_runner import planned_cells_on_record
    try:
        return planned_cells_on_record(workspace)
    except Exception:  # noqa: BLE001 - no plan read is a plan with the floors
        return None


def _minutes(seconds: float) -> str:
    m = max(1, int(round(float(seconds) / 60.0)))
    return f"{m} minute" + ("" if m == 1 else "s")


def cells_words(n: float) -> str:
    """'about 2.5 million cells', 'about 79,000 cells'."""
    n = float(n or 0.0)
    if n >= 1e6:
        return f"about {n / 1e6:.1f} million cells"
    if n >= 1e4:
        return f"about {round(n, -3):,.0f} cells"
    return f"about {n:,.0f} cells"


def trip_words(step: str, budget_s: float, cells: float | None) -> str:
    """'building the cells ran past the 16 minutes given to a mesh of about 2.5 million cells'."""
    what = STEP_WORDS.get(step, "a step")
    if cells:
        return f"{what} ran past the {_minutes(budget_s)} given to a mesh of {cells_words(cells)}"
    return f"{what} ran past its {_minutes(budget_s)}"


def record(workspace, **facts) -> None:
    """Add `facts` to the case's budget record (BUDGET_FILE). Never raises."""
    path = Path(workspace) / BUDGET_FILE
    try:
        have = json.loads(path.read_text()) if path.exists() else {}
        have = have if isinstance(have, dict) else {}
        have.update(facts)
        path.write_text(json.dumps(have, default=str))
    except (OSError, ValueError, TypeError):
        logger.debug("cfMesh budget record not written", exc_info=True)


def read_record(workspace) -> dict:
    try:
        got = json.loads((Path(workspace) / BUDGET_FILE).read_text())
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


# #
# the early stop (LAD-cfd-32)
# #

#: Share of what the machine allows that a run may plan to use (the memory watch stops a run at 92%: sandbox/liveness).
MEMORY_PLAN_SHARE = 0.9


def memory_need_gib(cells: float | None) -> float:
    """The memory a cfMesh run of `cells` planned cells needs (GiB), at the product's own per-cell figure."""
    from meshpipeline.contracts.mesh_machine import FLOW_GIB_PER_MCELL
    return max(0.0, float(cells or 0.0)) / 1e6 * float(FLOW_GIB_PER_MCELL)


def machine_gib() -> float | None:
    """What the machine (or container) this runs on allows, in GiB; None when it cannot be read."""
    try:
        from meshpipeline.sandbox.liveness import memory_in_use
        got = memory_in_use()
    except Exception:  # noqa: BLE001 - an unread machine starts the run as before
        return None
    if not got:
        return None
    return float(got[1]) / 2 ** 30


def memory_stop(cells: float | None, *, allowed_gib: float | None = None) -> dict | None:
    """LAD-cfd-32: {"need_gib", "allowed_gib", "words"} when a plan of `cells` cells cannot fit the memory the machine
    allows (`allowed_gib`, else read here) - the run is then not started; None when it fits or nothing is known."""
    need = memory_need_gib(cells)
    have = machine_gib() if allowed_gib is None else float(allowed_gib)
    if not cells or need <= 0.0 or not have or have <= 0.0:
        return None
    if need <= MEMORY_PLAN_SHARE * have:
        return None
    words = (f"a mesh of {cells_words(cells)} needs about {need:.0f} GB of memory, more than the "
             f"{have:.0f} GB this machine has")
    return {"need_gib": round(need, 1), "allowed_gib": round(have, 1), "cells": int(cells), "words": words,
            "rule": EARLY_RULE}


__all__ = ["BUDGET_FACTOR", "BUDGET_FILE", "BUDGET_RULE", "EARLY_RULE", "FEATURES_BUDGET_S", "MESHER_FIXED_S",
           "MESHER_RATE", "OPTIMISE_FIXED_S", "OPTIMISE_RATE", "POST_FIXED_S", "POST_RATE", "PROGRESS_RULE",
           "STEP_FLOOR_S", "STEP_WORDS", "StepBudget", "cells_words", "engine", "features", "for_step", "memory_need_gib",
           "memory_stop", "mesher", "optimise", "planned_cells", "post", "read_record", "record", "remesh",
           "trip_words"]
