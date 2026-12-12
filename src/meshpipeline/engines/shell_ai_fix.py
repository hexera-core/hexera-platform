# Responsibility: AILOOP-11 - the product's side of the shell AI fix loop: where the run is made when the loop is on,
# what the worker hands the run (job, owner, the hard end), the run's stop moved out by the loop's own budget, and the
# loop's progress lines and result lines in plain words.
# Owns: the hand-over file (HAND_OVER), the entry the run is started through (ENTRY), the loop's time room (ROOM),
# the words (progress_area, result_lines).
# Boundaries: decides nothing about the mesh (engines/shell_ai_loop does); never raises into a run.
# Collaborates with: engines/shell_machine (where the run is made), engines/fea_driver.shell_pass and
# engines/surface_run.surface_pass (the hand-over), engines/shell_ai_loop.after_mesh (reads it, says the lines),
# runtime/shell_ai_entry (the router in the run's process), engines/shell_ai_settings (the switch and budgets).
"""THE SHELL AI FIX IN THE PRODUCT (AILOOP-11).

SHELL_AI_FIX=on: the shell or surface run is made on the worker (the mesh job is compute only and holds no model key),
started through runtime/shell_ai_entry so its process has the model router and the decision cache. The worker writes
HAND_OVER into the workspace (the job, its owner - the decision cache keeps no ownerless answer - and the hard end
of the run), and moves the run's outer stop out by ROOM: the loop's own budget plus the time to write the files, so
the shell mesh keeps every second it had before and the loop never makes the run be stopped.
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

logger = logging.getLogger(__name__)

RULE = "AILOOP-11"
#: what the worker hands the run, in the workspace
HAND_OVER = "shell_ai_fix.json"
#: the entry a run is started through when the loop is on (runtime/shell_ai_entry)
ENTRY = "meshpipeline.runtime.shell_ai_entry"
#: the runs the loop is on for (a mixed run, the bodies and the analysis model routes are not tidied yet)
MODULES = frozenset({"meshpipeline.engines.shell_run", "meshpipeline.engines.surface_run"})
#: seconds kept, past the loop's own budget, for writing the files after it
WRITE_S = 180.0
#: set by runtime/shell_ai_entry when the router could not be installed in this process: why
NOT_INSTALLED: list[str] = [""]
#: set by runtime/shell_ai_entry: this process was started for the loop (a shell made inside any other run - the
#: mixed route, the bodies - is not tidied, and nothing is said about it)
ENTERED: list[bool] = [False]


def enabled() -> bool:
    from meshpipeline.engines import shell_ai_settings as S
    return S.enabled()


def room_s() -> float:
    """ROOM: what the run's outer stop moves out by when the loop is on - its budget and the writing after it."""
    from meshpipeline.engines import shell_ai_settings as S
    return float(S.max_seconds()) + WRITE_S


def placed(argv: list[str]) -> list[str] | None:
    """The run's argv started through ENTRY when the loop is on for it ([python, -m, ENTRY, module, args...]);
    None when the loop is off or not for this run (it is then placed as before)."""
    if len(argv) < 3 or argv[1] != "-m" or argv[2] not in MODULES or not enabled():
        return None
    return [argv[0], "-m", ENTRY, *argv[2:]]


def hand_over(ws: Path | str, *, job_id: str = "", owner: str = "") -> None:
    """The worker's part: the job and its owner, for the run in `ws`. Never raises."""
    if not enabled():
        return
    try:
        p = Path(ws) / HAND_OVER
        got = read(ws)
        got.update(job_id=str(job_id or ""), owner=str(owner or ""))
        p.write_text(json.dumps(got, indent=1))
    except Exception as exc:  # noqa: BLE001 - the loop then runs with no owner: asked, never kept
        logger.warning("shell AI fix: the hand-over was not written (%s)", type(exc).__name__)


def stamp_end(ws: Path | str, hard_end: float) -> None:
    """The run's hard end (seconds since the epoch: past it the runner stops the run), for the loop's budget."""
    try:
        got = read(ws)
        got["hard_end"] = float(hard_end)
        (Path(ws) / HAND_OVER).write_text(json.dumps(got, indent=1))
    except Exception as exc:  # noqa: BLE001 - the loop then keeps to its own budget and the run's usual end
        logger.warning("shell AI fix: the run's end was not written (%s)", type(exc).__name__)


def read(ws: Path | str) -> dict:
    try:
        got = json.loads((Path(ws) / HAND_OVER).read_text())
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def budget_s(ws: Path | str, now: float | None = None) -> float:
    """The seconds the loop may take in this run: SHELL_AI_FIX_MAX_SECONDS, less where the run's hard end (less
    WRITE_S for the files) comes sooner. Never negative."""
    from meshpipeline.engines import shell_ai_settings as S
    budget = float(S.max_seconds())
    end = read(ws).get("hard_end")
    if isinstance(end, (int, float)):
        budget = min(budget, float(end) - (time.time() if now is None else now) - WRITE_S)
    return max(0.0, budget)


def keep_run_open(out: Path | str, seconds: float, now: float | None = None) -> None:
    """The run's outer stop (engines/gmsh/shell_adapter.outer_end) follows the loop: a clock file under the run
    folder says when the loop will be done. Never past the runner's own cap."""
    try:
        from meshpipeline.engines.gmsh.shell_adapter import CLOCK_FILE
        d = Path(out) / "ai_loop"
        d.mkdir(parents=True, exist_ok=True)
        (d / CLOCK_FILE).write_text(json.dumps({"end": (time.time() if now is None else now) + float(seconds),
                                                "by": RULE}))
    except Exception as exc:  # noqa: BLE001 - the run's stop is then the shell mesh's own
        logger.warning("shell AI fix: the run's stop was not moved for the loop (%s)", type(exc).__name__)


# ------------------------------------------------------------------------------------------------ words
#: what each tool does, in the user's words (never the tool's name)
TOOL_WORDS = {
    "remesh_rows": "even rows",
    "strip_rows": "rows along a narrow band",
    "remesh_free": "a fresh fill",
    "set_hole_rings": "rings round a hole",
    "split_region": "split in two",
    "smooth": "smoother rows",
}


def why_again(why: str) -> str:
    """The last try's undo reason in plain words."""
    w = str(why or "")
    if w.startswith("it looked"):
        return "the last try did not look tidier"
    if "stalled" in w:
        return "the last try took too long"
    if "did not measure better" in w:
        return "the last try did not make it tidier"
    return "the last try did not hold"


def progress_area(k: int, n: int, tool: str, attempt: int, attempts: int, last_why: str = "") -> str:
    """ "Area 4 of 12: rings round a hole" / "Area 4 of 12, attempt 2 of 3: even rows (the last try did not look
    tidier)" """
    what = TOOL_WORDS.get(tool, "a closer look")
    head = f"Area {k} of {max(n, k)}"
    if attempt > 1:
        return f"{head}, attempt {attempt} of {attempts}: {what} ({why_again(last_why)})"
    return f"{head}: {what}"


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n:,} {one if n == 1 else (many or one + 's')}"


#: the loop's stop, as the user reads it ("" when it ended on its own)
STOP_WORDS = {
    "time budget spent": "It stopped at its time limit.",
    "model call limit reached": "It stopped at its limit of AI checks.",
    "the AI could not answer": "It stopped early because the AI could not answer; the mesh is kept as it stood.",
    "stopped by an error": "It stopped early on a problem; the mesh is kept as it stood.",
}


def result_lines(log: dict, trias_before: int, trias_after: int, *, undone_all: str = "") -> list[str]:
    """One or two plain lines for the result: areas looked at, fixed, triangles before -> after, and what it could
    not fix and why."""
    by: dict[str, list[str]] = {}
    for ev in log.get("events") or []:
        by.setdefault(str(ev.get("signature")), []).append(str(ev.get("outcome") or ""))
    looked = fixed = mid = lack = stuck = 0
    for outs in by.values():
        if outs and all(o == "split" for o in outs):
            continue
        looked += 1
        if "kept" in outs:
            fixed += 1
        elif outs[-1].startswith("sent back"):
            mid += 1
        elif outs[-1] == "needs a tool we lack":
            lack += 1
        elif outs[-1] == "undone":
            stuck += 1
    if undone_all:
        fixed = 0
    if not looked:
        first = "Tidying the mesh: nothing needed tidying."
    else:
        first = (f"Tidying the mesh: looked at {_plural(looked, 'area')} and fixed {fixed:,}; triangles "
                 f"{trias_before:,} to {trias_after:,}.")
    rest = []
    if undone_all:
        rest.append(undone_all)
    not_fixed = []
    if mid:
        not_fixed.append(f"{_plural(mid, 'area')} need{'s' if mid == 1 else ''} a change to the mid-surface")
    if lack:
        not_fixed.append(f"{_plural(lack, 'area')} need{'s' if lack == 1 else ''} a kind of fix we do not have yet")
    if stuck:
        not_fixed.append(f"{_plural(stuck, 'area')} could not be made tidier")
    if not_fixed:
        rest.append("Not fixed: " + ", ".join(not_fixed) + ".")
    stop = STOP_WORDS.get(str(log.get("stop") or ""), "")
    if stop:
        rest.append(stop)
    return [first, " ".join(rest)] if rest else [first]


__all__ = ["ENTERED", "ENTRY", "HAND_OVER", "MODULES", "NOT_INSTALLED", "RULE", "STOP_WORDS", "TOOL_WORDS", "WRITE_S", "budget_s",
           "enabled", "hand_over", "keep_run_open", "placed", "progress_area", "read", "result_lines", "room_s",
           "stamp_end", "why_again"]
