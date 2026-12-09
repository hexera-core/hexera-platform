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

  MEMORY. A plan that cannot fit in RAM cannot run, at a measured 1,610 bytes per cell: 67.8M
  cells is 109.2 GB, and 136.5 GB at the 1.25x margin this refusal applies. A run that dies at 80%
  costs the whole 80%, so the arithmetic is done first.

  BUT MEMORY IS NOT THE CEILING OF THIS ROUTE, which this file used to claim in capitals. The
  first plate-scale run held 42 GB of 256 with 190 GB free and was still bound: snappy's snap is
  single-threaded, so the limit that binds is SERIAL SNAP TIME - about 14 minutes per morph
  iteration at 59M cells, against the fifteen iterations the dict asks for. There is no preflight
  for that. Nothing here measures or refuses a plan whose snap cannot finish in the time available,
  and that is the gap this refusal does not cover.

WHY THE CAUSE MATTERS AS MUCH AS THE REFUSAL. A memory refusal prices the mesh against a limit of
OURS - the customer's file is sound, the approved setup is sound, and the number that stopped it is
a box we did not provision. `CELL_BUDGET` says that. Reaching for `NOT_BUILT` would have the user
reading "could not prepare its input from your file" and going looking for a fault that is not
there.
"""
from __future__ import annotations

from meshpipeline.engines.bodyfit.plan import (
    FLOOR_CELLS_ACROSS,
    PEAK_BYTES_PER_CELL,
    Plan,
    refuse_for_memory,
    refuse_for_resolution,
)

#: The gate these stand in for, so the classifier and the planner read one key for both.
REFUSAL_GATE = "bodyfit_plan"


def check_plan(plan: Plan, *, passage_m: float, available_bytes: float,
               workspace=None, fidelity: str = "", coarser_fidelity: str = ""):
    """The refusal this plan earns, or None.

    Writes the record into `workspace` when one is given, which is the only thing that crosses
    from the builder to the executor.
    """
    from meshpipeline.contracts.failure_cause import FailureCause
    from meshpipeline.engines.preflight import PreflightRefusal

    # THE KEYS THE PRODUCT'S OWN READER READS, and that is the whole reason they are named here.
    # `contracts/failure_cause.py` builds the customer's two sentences from `cells_across` AND
    # `needed` for UNDER_RESOLVED, and from `cells` AND `limit` for CELL_BUDGET. Written without
    # the second of each pair, both sentences came out with no numbers in them at all - "The mesh
    # is too coarse where the passage is narrowest." and "The mesh came out too big for one job."
    # - which is a refusal that tells the customer nothing they can act on.
    why = refuse_for_resolution(plan, passage_m)
    cause = FailureCause.UNDER_RESOLVED.value
    facts: dict = {"cells_across": round(plan.cells_across(passage_m), 4),
                   "needed": FLOOR_CELLS_ACROSS,
                   "passage_um": round(passage_m * 1e6, 4),
                   # the DELIVERED cell on the ACROSS axis, which is the one the count came off
                   "across_cell_um": round(plan.delivered_m[plan.across_axis] * 1e6, 4)}
    if not why:
        why = refuse_for_memory(plan, available_bytes)
        cause = FailureCause.CELL_BUDGET.value
        facts = {"cells": plan.total_cells(),
                 "limit": int(available_bytes / PEAK_BYTES_PER_CELL),
                 "peak_gb": round(plan.peak_bytes() / 1e9, 2),
                 "available_gb": round(available_bytes / 1e9, 2),
                 "bytes_per_cell": PEAK_BYTES_PER_CELL,
                 # A size refusal prices the mesh against a limit of OURS, not a fault in the file.
                 "ours_not_theirs": True,
                 # WHAT THE CUSTOMER COULD ACTUALLY TURN DOWN. contracts/failure_cause renders the
                 # advice and cannot import an engine, so the rung names come from here or not at
                 # all. Empty when the caller did not say, which keeps the generic wording.
                 "fidelity": str(fidelity or ""),
                 "coarser_fidelity": str(coarser_fidelity or "")}
    if not why:
        return None
    refusal = PreflightRefusal(gate=REFUSAL_GATE, cause=cause,
                               builder_text=f"[{REFUSAL_GATE.upper()}] {why}",
                               # `deterministic` ALONE leaves the refusal retryable: the product's
                               # `retry_can_help` only stops a retry when `ladder_exhausted` is
                               # there too. This is pure arithmetic over the same inputs, so a
                               # second attempt builds the identical plan and earns the identical
                               # refusal - there is no ladder left to walk.
                               facts={**facts, "reason": why, "deterministic": True,
                                      "ladder_exhausted": True})
    if workspace is not None:
        refusal.write(workspace)
    return refusal
