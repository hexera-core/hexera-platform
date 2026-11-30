# Responsibility: Refuse a body-fitted run before the mesher starts, through the shared refusal record, when the plan already decides it will fail.
# Owns: turning plan.py's two refusals into a PreflightRefusal with the right failure cause.
# Boundaries: it refuses; it never changes a plan to make one fit. Deciding the plan is plan.py's, reporting it is pipeline/executor.py's.
"""The two things about a body-fitted plan that are known before any mesher runs.

Job ac1daa3e meshed a car for 26 minutes, twice, then failed on something readable from the case
before snappyHexMesh started. Both refusals here are that shape: arithmetic that settles the run.

  RESOLUTION. Below about 6.5 cells across a passage the snap stops working, measured on the real
  coolant surface: at 3.23 across the run reported `Finished meshing with 25 illegal faces` AND
  EXITED 0, so nothing downstream would have called it a failure. At 6.46 it was clean. A plan
  under the floor is refused rather than run.

  MEMORY. The ceiling of this whole route is resident memory in ONE process, at a measured 1,610
  bytes per cell. Not the mesher's time, and not the 2^31 face-label limit: the measured parallel
  path aborts in `fvMeshDistribute::findNonEmptyPatch` on a region whose only patches are mapped or
  coupled, which is exactly an enclosed chip region. 67.7M cells is 109 GB. A run that dies at 80%
  costs the whole 80%, so the arithmetic is done first.

WHY THE CAUSE MATTERS AS MUCH AS THE REFUSAL. A memory refusal prices the mesh against a limit of
OURS - the customer's file is sound, the approved setup is sound, and the number that stopped it is
a box we did not provision. `CELL_BUDGET` says that. Reaching for `NOT_BUILT` would have the user
reading "could not prepare its input from your file" and going looking for a fault that is not
there.
"""
from __future__ import annotations

from meshpipeline.engines.bodyfit.plan import (
    PEAK_BYTES_PER_CELL,
    Plan,
    refuse_for_memory,
    refuse_for_resolution,
)

#: The gate these stand in for, so the classifier and the planner read one key for both.
REFUSAL_GATE = "bodyfit_plan"


def check_plan(plan: Plan, *, passage_m: float, available_bytes: float,
               workspace=None):
    """The refusal this plan earns, or None.

    Writes the record into `workspace` when one is given, which is the only thing that crosses
    from the builder to the executor.
    """
    from meshpipeline.contracts.failure_cause import FailureCause
    from meshpipeline.engines.preflight import PreflightRefusal

    why = refuse_for_resolution(plan, passage_m)
    cause = FailureCause.UNDER_RESOLVED.value
    facts: dict = {"cells_across": round(plan.cells_across(passage_m), 4),
                   "passage_um": round(passage_m * 1e6, 4),
                   "across_cell_um": round(min(plan.target_m) * 1e6, 4)}
    if not why:
        why = refuse_for_memory(plan, available_bytes)
        cause = FailureCause.CELL_BUDGET.value
        facts = {"cells": plan.total_cells(),
                 "peak_gb": round(plan.peak_bytes() / 1e9, 2),
                 "available_gb": round(available_bytes / 1e9, 2),
                 "bytes_per_cell": PEAK_BYTES_PER_CELL,
                 # A size refusal prices the mesh against a limit of OURS, not a fault in the file.
                 "ours_not_theirs": True}
    if not why:
        return None
    refusal = PreflightRefusal(gate=REFUSAL_GATE, cause=cause,
                               builder_text=f"[{REFUSAL_GATE.upper()}] {why}",
                               facts={**facts, "reason": why, "deterministic": True})
    if workspace is not None:
        refusal.write(workspace)
    return refusal
