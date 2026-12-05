# Responsibility: TIME-tmp1 - one clock for a whole flow (CFD) run: its bound, each attempt's share of it, and the plain
#                 line that tells the user the bound before the mesher starts.
# Owns: the bound (from the plan's cells and the machine, under settings/policy.CFD_RUN_TIME_CEILING_S), the share rule,
#       the clock file at the job's root and the share file beside each attempt.
# Boundaries: numbers and files only. contracts/native_time caps every native run by the share (wall_for), the builder
#             caps the attempt's guard by it and turns a run its share stopped into a told step aside
#             (agents/builder/tools/meshing), the ladder and the wrap rung start nothing once the clock is spent.
"""ONE CLOCK FOR THE WHOLE FLOW RUN - A PLANNER, NEVER A KILLER (docs/RULES.md TIME-tmp1).

Each clock before this was an engine's own: the hex core's routes took 35% of whatever cap their run was given, and
on a run with no pipeline deadline that cap was the machine's wall (13,800 s), so the hex core spent 4,830 s on the
hull of 4 Dec before it stepped aside, and the whole run took 61 minutes (the vehicle 131). Now the run has one bound,
said before the mesher starts ("up to about N min"), set from what the plan predicts - its cells at the measured rough
rate, on the machine it runs on - and never past a stated ceiling (90 min by default).

THE GUARANTEE: the clock never ends a run without a mesh. The last rung's (the wrap's) estimated time is kept out of
the bound before any share is dealt (reserve_s); the ladder's engines share the rest (the first 40%, a later one 75%,
or all of it when what would remain could not carry another engine), each told its share as its deadline before it
plans (engines/cell_need.fit_to_share, the hex core's time budget) and planning to fit it; and the last rung always
runs - with its reserve, or past the bound when the ladder used it up, said. The first lab of this clock (fb8, 4 Dec)
ended both owner shapes with no mesh at 60 min, where before they ended with one at 61 and 131: a clock that only
stops engines is worse than none.
"""
from __future__ import annotations

import json
import math
import time
from pathlib import Path

RULE = "TIME-tmp1"
#: the clock, at the job's root (WORKSPACE_BASE/<job>): shared by every attempt of the run
CLOCK_FILE = "run_clock.json"
#: the attempt's start and engine, beside its case
SHARE_FILE = "run_share.json"
#: the bound is this many times the plan's own predicted time: the first engine, and the rungs after it if it fails
RUN_FACTOR = 2.0
#: the least bound, whatever the plan predicts: a small part still has time for two short attempts and the last rung
RUN_FLOOR_S = 1800
#: the FIRST attempt's share of the ladder's time when it starts: the engine picked first is quick when it works (the
#: hex core built 95% of the 123-part board in 1-20 min; LAD-cfd-21 gave its routes 35%), and the rest is the ladder's
FIRST_SHARE = 0.40
#: THE LAST RUNG'S RESERVE (the wrap, pipeline/cfd_wrap): its estimated time - the plan's own one-engine time - kept
#: out of the bound before any share is dealt, at least NEXT_RUNG_MIN_S and at most this share of the bound
LAST_RUNG_MAX_SHARE = 0.25
#: a later attempt's share: most of what is left - the engine the run moved to is the one expected to deliver - with
#: the rest kept for one more rung (the hull of 4 Dec, at half and half: the hex core failed after 21 min and the
#: snapped cube mesh, planned at 44 min, was stopped at its 17)
RUNG_SHARE = 0.75
#: the least an engine is started with; an attempt whose leftover would be less keeps all of it (it is the last), and
#: a clock with less than this left starts no other engine (spent)
NEXT_RUNG_MIN_S = 600
#: the least a native run is given once started (it is stopped as soon as it reads its cap)
MIN_RUN_S = 60
#: an attempt's own guard is its share and this much more: its native run, capped at the share, is stopped first and
#: hands over with its reason - or hands back the mesh it kept (a snapped mesh put together after the stop, then
#: measured: engines/snappy/native KEPT_PASS_S); the guard is the backstop for work outside a mesher
ATTEMPT_GRACE_S = 900
#: the rough flow-meshing rate the bound is priced at (cells a second, end to end): engines/cell_need.ROUGH_CELLS_PER_S,
#: kept equal to it by tests/unit/contracts/test_run_clock.py (contracts sit below engines and do not import them)
ROUGH_CELLS_PER_S = 1500.0
#: a machine with more CPUs than the standard one builds a flow mesh this much sooner: the lowest whole-job gain of the
#: parts that gained in the 26 Nov bench (1.37x at 16-32 CPUs; contracts/mesh_machine RUN-13)
MACHINE_SPEEDUP = 1.37


def ceiling_s() -> int:
    """settings/policy.CFD_RUN_TIME_CEILING_S: the most any flow run is held to, whatever its plan."""
    import meshpipeline.settings.policy as polcfg
    return max(1, int(polcfg.CFD_RUN_TIME_CEILING_S))


def build_rate(engine: str | None = None) -> float:
    """Cells a second an engine builds on the standard machine: its usual rate from the fixed lab table
    (contracts/work_limits.USUAL_FILL_RATES) - never one measured during the run - else the rough rate."""
    from meshpipeline.contracts.work_limits import USUAL_FILL_RATES
    return float(USUAL_FILL_RATES.get(str(engine or ""), ROUGH_CELLS_PER_S))


def planned_seconds(cells: float, machine: dict | None = None, engine: str | None = None) -> float:
    """The plan's own predicted time for one engine: its cells at that engine's usual rate (build_rate; the rough rate,
    engines/cell_need ROUGH_CELLS_PER_S, when no engine is named or it has no lab record), sooner on a machine with more
    CPUs than the standard one."""
    from meshpipeline.contracts.mesh_machine import CLOUD_RUN_CPUS, cpus_of
    speed = MACHINE_SPEEDUP if cpus_of(machine) > CLOUD_RUN_CPUS else 1.0
    return max(0.0, float(cells or 0.0)) / (build_rate(engine) * speed)


def attempt_engine(workspace) -> str:
    """The engine an attempt was opened for ('' when none was recorded)."""
    return str(_read(Path(workspace) / SHARE_FILE).get("engine") or "")


def bound_s(cells: float | None, machine: dict | None = None) -> int:
    """The run's bound: RUN_FACTOR x the plan's predicted time, at least RUN_FLOOR_S, never past the ceiling (the
    ceiling wins when the two cross). No plan: the ceiling."""
    top = ceiling_s()
    if not cells or float(cells) <= 0:
        return top
    return int(min(top, max(RUN_FLOOR_S, RUN_FACTOR * planned_seconds(float(cells), machine))))


def share_s(left_s: float, *, first: bool = False) -> float:
    """An attempt's share of `left_s`: FIRST_SHARE of it for the run's first attempt, RUNG_SHARE for a later one, at
    least NEXT_RUNG_MIN_S - or all of it when what would remain could not carry another engine."""
    left = max(0.0, float(left_s))
    share = FIRST_SHARE if first else RUNG_SHARE
    if left * (1.0 - share) < NEXT_RUNG_MIN_S:
        return left
    return max(float(NEXT_RUNG_MIN_S), share * left)


def job_root(workspace) -> Path:
    """The job's root for an attempt's workspace (WORKSPACE_BASE/<job>/generation_<g>/attempt_<n>)."""
    ws = Path(workspace)
    return ws.parent.parent if ws.parent.name.startswith("generation_") else ws


def root_of_job(job_id: str) -> Path | None:
    if not str(job_id or "").strip():
        return None
    import meshpipeline.settings.runtime as rtcfg
    return Path(rtcfg.WORKSPACE_BASE) / str(job_id)


def _read(p: Path) -> dict:
    try:
        got = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return got if isinstance(got, dict) else {}


def _write(p: Path, rec: dict) -> None:
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(rec), encoding="utf-8")
    except (OSError, TypeError, ValueError):
        pass


def clock(root: Path | None) -> dict:
    """The run's clock ({} before it started, or with no root)."""
    return _read(Path(root) / CLOCK_FILE) if root is not None else {}


def open_attempt(workspace, *, engine: str, now: float | None = None, last: bool = False,
                 final: bool = False) -> dict:
    """At an attempt's start: the run's clock is started if it is not yet (its bound the ceiling until a plan sets it),
    and the attempt's start and engine are kept beside its case. `last`: a step of the last rung (the wrap), which
    always gets its time; `final`: its last step, which gets all of it. Returns the clock. Never raises."""
    t = time.time() if now is None else float(now)
    root = job_root(workspace)
    rec = clock(root)
    if not rec.get("start"):
        rec = {"start": t, "bound_s": ceiling_s(), "planned": False, "said": False, "rule": RULE, "attempts": 0}
    rec["attempts"] = int(rec.get("attempts") or 0) + 1
    # the attempt now running: its share is the deadline an engine reads before it plans (current_share_by)
    rec["current"] = str(workspace)
    _write(root / CLOCK_FILE, rec)
    _write(Path(workspace) / SHARE_FILE, {"start": t, "engine": str(engine or ""), "rule": RULE,
                                          "first": rec["attempts"] == 1, "last": bool(last), "final": bool(final)})
    return rec


def plan(workspace, *, cells: float | None = None, machine: dict | None = None) -> dict:
    """Once per run, from the first plan on record: the bound set from its cells and machine (the engine's own planned
    count beside the case when `cells` is not given). The clock as it then stands; {} when no clock runs."""
    root = job_root(workspace)
    rec = clock(root)
    if not rec.get("start") or rec.get("planned"):
        return rec
    if cells is None:
        cells = _planned_cells(workspace)
    if not cells:
        return rec
    if machine is None:
        from meshpipeline.contracts import mesh_machine
        machine = mesh_machine.read(workspace)
    rec.update(bound_s=bound_s(cells, machine), planned=True, cells=int(cells),
               planned_s=round(planned_seconds(cells, machine), 1), ceiling_s=ceiling_s())
    _write(root / CLOCK_FILE, rec)
    return rec


#: how an engine's planned count is read beside its case: (engine, workspace) -> (count, unit). Set by the layer that
#: knows the engines (agents/builder/agent.open_run_clock: engines/live_estimate.planned_live_count); contracts sit
#: below engines and do not import them.
_PLANNED_READER = None


def set_planned_reader(reader) -> None:
    global _PLANNED_READER
    _PLANNED_READER = reader


def _planned_cells(workspace) -> int | None:
    eng = str(_read(Path(workspace) / SHARE_FILE).get("engine") or "")
    if not eng or _PLANNED_READER is None:
        return None
    try:
        n, unit = _PLANNED_READER(eng, workspace)
    except Exception:  # noqa: BLE001 - no plan read: the bound stays the ceiling
        return None
    return int(n) if n and str(unit or "cells") == "cells" else None


def ends_at(root: Path | None) -> float | None:
    """The end of the whole bound (the ladder's time and the last rung's reserve); None when no clock runs."""
    rec = clock(root)
    try:
        return float(rec["start"]) + float(rec["bound_s"])
    except (KeyError, TypeError, ValueError):
        return None


def reserve_s(rec: dict) -> float:
    """THE LAST RUNG'S RESERVE: its estimated time - the plan's own one-engine time (planned_s; a quarter of the bound
    before a plan is read) - at least NEXT_RUNG_MIN_S and at most LAST_RUNG_MAX_SHARE of the bound (and never more
    than half of it)."""
    bound = max(0.0, float(rec.get("bound_s") or 0.0))
    est = float(rec.get("planned_s") or 0.0) or LAST_RUNG_MAX_SHARE * bound
    return min(0.5 * bound, max(float(NEXT_RUNG_MIN_S), min(est, LAST_RUNG_MAX_SHARE * bound)))


def ladder_ends_at(root: Path | None) -> float | None:
    """The end of the LADDER's time: the bound less the last rung's reserve. None when no clock runs."""
    end = ends_at(root)
    return None if end is None else end - reserve_s(clock(root))


def left_s(root: Path | None, *, now: float | None = None) -> float | None:
    """The seconds left of the ladder's time (the bound less the last rung's reserve); None when no clock runs."""
    end = ladder_ends_at(root)
    return None if end is None else end - (time.time() if now is None else float(now))


def spent(root: Path | None, *, now: float | None = None) -> bool:
    """The ladder's time has less than NEXT_RUNG_MIN_S left: no other engine of the ladder is started. The last rung is
    never held back by this - it has its reserve, and runs past the bound when the ladder used it up."""
    left = left_s(root, now=now)
    return left is not None and left < NEXT_RUNG_MIN_S


def past_bound(root: Path | None, *, now: float | None = None) -> bool:
    """The whole bound is used up (the run now takes longer than it said)."""
    end = ends_at(root)
    return end is not None and (time.time() if now is None else float(now)) >= end - 1.0


def share_by(workspace) -> float | None:
    """The time by which this attempt's work must end (its start + its share of what was left then); None when no
    clock runs for it. A ladder attempt's share is of the ladder's time; a last-rung step's is of what is left of the
    whole bound, never less than the reserve - past the bound when the ladder used it up (THE GUARANTEE)."""
    try:
        plan(workspace)
    except Exception:  # noqa: BLE001 - a plan not read leaves the bound as it was
        pass
    root = job_root(workspace)
    mine = _read(Path(workspace) / SHARE_FILE)
    a0 = mine.get("start")
    if not isinstance(a0, (int, float)) or isinstance(a0, bool):
        return None
    if mine.get("last"):
        end = ends_at(root)
        if end is None:
            return None
        window = max(end - float(a0), reserve_s(clock(root)))
        return float(a0) + (window if mine.get("final") else share_s(window))
    end = ladder_ends_at(root)
    if end is None:
        return None
    return float(a0) + share_s(end - float(a0), first=bool(mine.get("first")))


def current_share_by(root: Path | None) -> float | None:
    """The deadline of the attempt now running (open_attempt's `current`): what an engine is told before it plans.
    None when no clock runs or no attempt is open."""
    ws = clock(root).get("current") if root is not None else None
    if not ws:
        return None
    try:
        return share_by(Path(str(ws)))
    except Exception:  # noqa: BLE001 - a deadline not read leaves the engine's own cap
        return None


def share_cap(workspace, *, now: float | None = None) -> int | None:
    """The seconds a native run started now may take inside this attempt's share; None when no clock runs."""
    by = share_by(workspace)
    if by is None:
        return None
    return max(MIN_RUN_S, int(by - (time.time() if now is None else float(now))))


def within_share(workspace, seconds: float) -> int:
    """`seconds`, no longer than the attempt's share. Never raises."""
    try:
        cap = share_cap(workspace)
    except Exception:  # noqa: BLE001 - a clock question never stops a run
        return int(seconds)
    return int(seconds) if cap is None else min(int(seconds), cap)


def attempt_guard(workspace, seconds: float) -> tuple[int, bool]:
    """An attempt's guard: `seconds`, no longer than its share and ATTEMPT_GRACE_S; and whether the clock cut it."""
    try:
        cap = share_cap(workspace)
    except Exception:  # noqa: BLE001 - a clock question never stops an attempt
        cap = None
    if cap is None or cap + ATTEMPT_GRACE_S >= int(seconds):
        return int(seconds), False
    return int(cap + ATTEMPT_GRACE_S), True


def past_share(workspace, *, now: float | None = None, slack_s: float = 5.0) -> bool:
    """Whether this attempt's share has run out (a run stopped now was stopped by it)."""
    by = share_by(workspace)
    return by is not None and (time.time() if now is None else float(now)) >= by - slack_s


def minutes(seconds: float) -> int:
    """Seconds as whole minutes, up to the next 5."""
    return int(5 * math.ceil(max(0.0, float(seconds)) / 300.0))


def plan_words(rec: dict) -> str:
    """The line said before the mesher starts."""
    n = minutes(float(rec.get("bound_s") or 0))
    return (f"This run takes up to about {n} min. Each engine it tries gets a share of that time and plans its mesh "
            "to fit it. A last try always runs, even if that takes longer.")


def over_words(root: Path | None, *, now: float | None = None) -> str:
    """Said when the last rung starts past the bound: the run takes longer than it said ('' when it does not)."""
    if not past_bound(root, now=now):
        return ""
    n = minutes(float(clock(root).get("bound_s") or 0))
    return (f"The {n} min planned for this run are used up, so this last try runs past them: the run takes longer "
            "than planned.")


def share_words(workspace) -> str:
    """Why a run its share stopped stepped aside, in plain words."""
    a0 = _read(Path(workspace) / SHARE_FILE).get("start")
    by = share_by(workspace)
    if by is None or not isinstance(a0, (int, float)):
        return "it ran past its share of this run's time without a finished mesh"
    # (a share already spent is said as it was, to the minute - only the plan ahead is rounded up)
    return (f"it ran past its share of this run's time ({max(1, round((by - float(a0)) / 60.0))} min) without a "
            "finished mesh")


async def asay_plan(publish, workspace) -> bool:
    """Say the run's bound once, before the mesher starts (TIME-tmp1). Never raises but a lost claim."""
    from meshpipeline.contracts.event_stream import EventStreamError
    root = job_root(workspace)
    try:
        rec = plan(workspace)
        if not rec.get("start") or rec.get("said"):
            return False
        note = getattr(publish, "anote", None)
        if note is None:
            return False
        await note(plan_words(rec), op_id="run_clock:plan")
        rec["said"] = True
        _write(root / CLOCK_FILE, rec)
        return True
    except EventStreamError:
        raise
    except Exception:  # noqa: BLE001 - the line is a courtesy; the clock holds either way
        return False


__all__ = ["ATTEMPT_GRACE_S", "attempt_guard", "CLOCK_FILE", "FIRST_SHARE", "LAST_RUNG_MAX_SHARE", "ROUGH_CELLS_PER_S",
           "set_planned_reader", "MACHINE_SPEEDUP", "MIN_RUN_S", "NEXT_RUNG_MIN_S", "RULE", "RUN_FACTOR", "RUN_FLOOR_S",
           "RUNG_SHARE", "SHARE_FILE", "asay_plan", "bound_s", "ceiling_s", "clock", "current_share_by", "ends_at",
           "job_root", "ladder_ends_at", "left_s", "minutes", "open_attempt", "over_words", "past_bound", "past_share",
           "plan", "plan_words", "planned_seconds", "reserve_s", "root_of_job", "share_by", "share_cap", "share_s",
           "share_words", "spent", "within_share"]
