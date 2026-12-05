# Responsibility: The hex core's ladder clock: the clock a plan is made on (read once, when the hex core starts, in whole steps) and the ladder planned from it - when each route must end - so one input gets one plan and no slow route takes a later route's time.
# Owns: INT-tmp42 (the plan's clock) and INT-tmp43 (the ladder's slices): their numbers and the arithmetic.
# Boundaries: numbers only - no file, no clock read here; the drivers (driver.drive, internal.plan_clock_s) read the job's clock and the runners (runner._run_bodyfit_once, internal_run._run_one) read their own and pass them in.
# Collaborates with: engines/bodyfit/internal_plan.cells_for_time (the plan held to the first route's slice), engines/bodyfit/internal.py, driver.py, runner.py, internal_run.py.
"""INT-tmp42  THE PLAN IS MADE ON THE JOB'S CLOCK, NOT ON THE TIME LEFT AFTER THE STEPS BEFORE IT. The time a plan is
           held to (INT-tmp11) and the routes' shares are taken of (LAD-cfd-21) is the job's time as read ONCE, when
           the hex core's driver starts (before the staging), in whole PLAN_CLOCK_STEP_S: a job's deadline is set in
           whole minutes and what runs before the driver takes seconds, so every run of one job reads one clock. The
           staging's own time - 258 s on one run of a part, 273 s on the next; 1.5 to 2.5 minutes for the wall on
           another - no longer moves the plan. Only a staging that overran its own share (INT-tmp21: half the job)
           is a different run: then the time actually left is the clock, said as before.
INT-tmp43  THE LADDER IS PLANNED ONCE, IN SLICES, AND THE CLOCK ONLY STOPS A STEP. The first route ends by its share
           (ROUTES_SHARE of the clock); the routes after it share LATER_SHARE of the clock after that, each to its
           own mark, in proportion to its counted time (the plan's cells at the fixed rates: internal_plan's
           FIRST_MESH_CELLS_PER_S and these shares of it). A route is tried for a counted reason only (the route
           before it gave no mesh, or one that missed a check) - never on a time-left floor - and a slow first route
           is stopped at its own end, so it can never take a later route's slice; a later route keeps at least its
           slice from the moment it starts, inside the ladder's end. A route whose time is spent when its turn comes
           (the job's own deadline) is passed, said, and the next planned step is taken. The plan itself is held so
           the first sound mesh takes 1/FIRST_ROUTE_MARGIN of the first share (the margin every start was judged by).
"""
from __future__ import annotations

import math
from collections.abc import Sequence

RULE_PLAN_CLOCK = "INT-tmp42"
RULE_SLICES = "INT-tmp43"
#: INT-tmp42: the plan's clock is read in whole steps of this many seconds (rounded down: never more than the job has)
PLAN_CLOCK_STEP_S = 300.0
#: INT-tmp42: with less than this share of the clock left when the plan is made (the staging overran its own share,
#: internal.STAGING_BUDGET_SHARE), the time actually left is planned on
SHORT_CLOCK_SHARE = 0.5
#: INT-tmp43: the later routes' window, after the first route's share (LAD-cfd-21's 0.35, to 0.6 of the job: the
#: second share internal_run.ROUTES_SHARE_ALL)
LATER_SHARE = 0.25
#: INT-tmp43: the plan's first sound mesh is held to 1/FIRST_ROUTE_MARGIN of the first share (the margin INT-tmp11
#: started a later route on): the board's first meshes ran 3,870-4,100 cells a second against the 4,000 planned (two
#: runs of one part 1.62 M in 419 s and 1.90 M stopped at 483 s), so a plan filling the whole share was stopped on
#: one run in two
FIRST_ROUTE_MARGIN = 1.2
#: INT-tmp43, THE INTERNAL LADDER'S COUNTED TIMES as shares of the first sound mesh's planned time (its cells at
#: FIRST_MESH_CELLS_PER_S): route iB is the probe's fill plus its layers (the probe took 0.11-0.26 of the first mesh on
#: four board parts, iB 64-75 s against probes of 48-139 s), route iP 0.36-0.70 of it, route iA A_OF_P of iP's (0.45-0.55
#: measured on three parts)
B_OF_FIRST = 0.25
P_OF_FIRST = 0.7
A_OF_P = 0.6
#: INT-tmp43, THE EXTERNAL LADDER'S LATER ROUTES, by their counted weight: route P builds the full stack and the fill as
#: route A does; A2's passes and route B (a plain fill plus snappyHexMesh's layers) are each about half of that
EXTERNAL_WEIGHTS = (("P", 2.0), ("A2", 1.0), ("B", 1.0))


def whole(seconds: float) -> float:
    """INT-tmp42: `seconds` in whole PLAN_CLOCK_STEP_S, rounded down (itself when under one step)."""
    s = float(seconds)
    w = math.floor(s / PLAN_CLOCK_STEP_S) * PLAN_CLOCK_STEP_S
    return w if w > 0 else s


def _pos(v: float | None) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and f > 0 else None


def job_clock_s(at_start: float | None, left_now: float | None) -> float | None:
    """INT-tmp42: the clock a plan is made on - the job's time when the hex core started (`at_start`, seconds) in whole
    steps; the time left now (`left_now`) only when it is under SHORT_CLOCK_SHARE of that (the staging overran its
    share); None when the job has no clock."""
    start, now = _pos(at_start), _pos(left_now)
    if start is None:
        return None if now is None else whole(now)
    clock = whole(start)
    if now is not None and now < SHORT_CLOCK_SHARE * clock:
        return now
    return clock


def marks(budget_s: float, first_share: float, weights: Sequence[float]) -> list[float]:
    """INT-tmp43: when each step of the ladder must end, in seconds from the routes' start: the first route's at
    `first_share` of the clock, then each later route's, the LATER_SHARE after it shared by `weights`."""
    b = max(0.0, float(budget_s))
    first = float(first_share) * b
    later = LATER_SHARE * b
    total = float(sum(max(0.0, float(w)) for w in weights))
    out = [first]
    acc = 0.0
    for w in weights:
        acc += max(0.0, float(w))
        out.append(first + (later * acc / total if total > 0 else later))
    return out


def later_until(t0: float, m: Sequence[float], k: int, now: float, *, followed: bool) -> float:
    """INT-tmp43: the end of the k-th later route (1-based, in `m` from `marks`), started at `now` (both on the same
    clock as `t0`): its own mark, or its slice from now when a step before it ran late, never past the ladder's end;
    the ladder's end when no route can follow it."""
    end = float(t0) + float(m[-1])
    if not followed or k >= len(m) - 1:
        return end
    own = float(m[k]) - float(m[k - 1])
    return min(end, max(float(t0) + float(m[k]), float(now) + own))


def internal_weights() -> tuple[float, float]:
    """INT-tmp43: routes iB's and iA's counted times, as shares of the first sound mesh's."""
    return B_OF_FIRST, A_OF_P * P_OF_FIRST


def planned_seconds(cells: float, rate: float) -> dict:
    """INT-tmp43: the internal ladder's counted times (seconds) for a plan of `cells` at `rate` cells a second."""
    first = max(0.0, float(cells or 0.0)) / max(float(rate), 1e-9)
    wb, wa = internal_weights()
    return {"first_mesh": round(first, 1), "iB": round(wb * first, 1), "iA": round(wa * first, 1)}


__all__ = ["A_OF_P", "B_OF_FIRST", "EXTERNAL_WEIGHTS", "FIRST_ROUTE_MARGIN", "LATER_SHARE", "PLAN_CLOCK_STEP_S",
           "P_OF_FIRST", "RULE_PLAN_CLOCK", "RULE_SLICES", "SHORT_CLOCK_SHARE", "internal_weights", "job_clock_s",
           "later_until", "marks", "planned_seconds", "whole"]
