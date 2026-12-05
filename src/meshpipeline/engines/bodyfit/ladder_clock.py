# Responsibility: The hex core's ladder, planned once from counts: which routes run and in what order (each tried for its counted reason), and their counted times at fixed rates (said with the plan, never a stop) - so one input gets one plan and one ladder whatever time passed before it.
# Owns: INT-tmp42 (the plan holds no clock), INT-tmp43 (the ladder's order, from counts), the internal and external route orders and the counted-time shares.
# Boundaries: numbers only - no file, no clock read here; no step is stopped here (each step stops only on its progress watch, engines/watched_step, INT-tmp48).
# Collaborates with: engines/bodyfit/runner.py, internal_run.py (they walk the ladder), engines/bodyfit/internal_plan.py (the fixed rates), engines/watched_step.py.
"""INT-tmp42  THE PLAN HOLDS NO CLOCK. The plan's cells and sizes come from the part's counts and the cells built
           without asking (or the user's own count): never from the job's time left, the time the staging took, or
           any second measured on this machine - so the same file gets the same plan however long the steps before
           it took (5 Dec: "sizes and cell counts never come from a measured second"). A plan past an hour of meshing
           is said before the run (PLAN-cfd-9); it is never cut to fit a clock.
INT-tmp43  THE LADDER IS PLANNED ONCE, FROM COUNTS. The routes and their order are fixed by the plan (INTERNAL_ORDER,
           EXTERNAL_ORDER); a later route is tried for its counted reason only (the route before it gave no mesh, or
           one that missed a check). INT-tmp48: every route runs to its end while it makes progress; a route gives way
           only when its progress watch finds it stalled or crawling - then that route alone fails, the next planned
           route runs, and the user is told in the watch's own sentence. Nothing is skipped or stopped because "no
           time is left". The counted times (planned_seconds: the plan's cells at internal_plan's fixed
           FIRST_MESH_CELLS_PER_S and these shares of it) are said with the plan and never stop a step.
"""
from __future__ import annotations

RULE_PLAN_CLOCK = "INT-tmp42"
RULE_SLICES = "INT-tmp43"
#: INT-tmp48: a step stops on its progress watch only (engines/watched_step.RULE)
RULE_WATCH = "INT-tmp48"
#: INT-tmp43, THE INTERNAL LADDER: the layer route (iP, then iP1 - gmsh's Delaunay filler - when iP gave no mesh or
#: HXT cannot fill the wall), then iB while no clean mesh is built, then iA while no sound one is; iB alone with no
#: layers planned
INTERNAL_ORDER = ("iP", "iP1", "iB", "iA")
#: INT-tmp43, THE EXTERNAL LADDER: A, then P (P1), A2 and B, each for its counted reason (runner._run_bodyfit_once)
EXTERNAL_ORDER = ("A", "P", "P1", "A2", "B")
#: INT-tmp43, THE INTERNAL LADDER'S COUNTED TIMES as shares of the first sound mesh's planned time (its cells at
#: FIRST_MESH_CELLS_PER_S): route iB is the probe's fill plus its layers (the probe took 0.11-0.26 of the first mesh on
#: four board parts, iB 64-75 s against probes of 48-139 s), route iP 0.36-0.70 of it, route iA A_OF_P of iP's (0.45-0.55
#: measured on three parts). Said with the plan; never a stop.
B_OF_FIRST = 0.25
P_OF_FIRST = 0.7
A_OF_P = 0.6


def internal_order(layers: int, *, hxt_fills: bool | None = True) -> tuple[str, ...]:
    """INT-tmp43: the internal routes in their planned order, from counts only: with layers, iP (left out when the fill
    probe found HXT cannot fill the bare wall), iP1, iB, iA; with none, iB alone."""
    if int(layers or 0) <= 0:
        return ("iB",)
    return tuple(r for r in INTERNAL_ORDER if not (r == "iP" and hxt_fills is False))


def internal_weights() -> tuple[float, float]:
    """INT-tmp43: routes iB's and iA's counted times, as shares of the first sound mesh's."""
    return B_OF_FIRST, A_OF_P * P_OF_FIRST


def planned_seconds(cells: float, rate: float) -> dict:
    """INT-tmp43: the internal ladder's counted times (seconds) for a plan of `cells` at `rate` cells a second - said
    with the plan, never a stop."""
    first = max(0.0, float(cells or 0.0)) / max(float(rate), 1e-9)
    wb, wa = internal_weights()
    return {"first_mesh": round(first, 1), "iB": round(wb * first, 1), "iA": round(wa * first, 1)}


__all__ = ["A_OF_P", "B_OF_FIRST", "EXTERNAL_ORDER", "INTERNAL_ORDER", "P_OF_FIRST", "RULE_PLAN_CLOCK", "RULE_SLICES",
           "RULE_WATCH", "internal_order", "internal_weights", "planned_seconds"]
