# Responsibility: INT-tmp13 - A LEAK THROUGH AN UNMARKED HOLE, SETTLED FOR THE HEX CORE'S INTERNAL FLOW: a hole no wider
# than the wall cells the plan gives that place is closed for this run and staged again once, and carried as a problem
# to fix; a wider one stops before meshing with the two choices (use it as an opening, or close it).
# Owns: which leak a staging stop names (the surface staging's, INT-tmp12, or the inside wrap's), the local wall cell
# it is weighed against, the closing written into this run's workspace, the one second staging, the told problem and
# the stop's choice record.
# Boundaries: never the customer's file; the closing goes into this attempt's workspace only (every attempt's
# workspace is written afresh from the run's state: agents/builder/attempt). Meshes nothing.
# Collaborates with: engines/bodyfit/internal.drive (wraps its two staging calls), cad/internal_surface (the leak a
# staging stop carries), cad/alpha_wrap/inside_stage (the wrap's report), engines/workspace_facts (the INS-8 leak size
# and the INS-54 closed holes it writes), engines/bodyfit/internal_plan (the wall cell's law).
"""INT-tmp13, IN ONE PARAGRAPH.

When the hex core's staging stops on a leak (the fluid flooded from inside gets out by a hole nobody marked), the hole's
place and width are read off the stop. The wall cell the plan would put there is CFDREQ-61's law on the passage beside
the hole: twice its radius over the cells across a passage, held between the smallest opening / 40 and the largest / 8
(the plan has not run yet: it is made from the staged wall, which this stop is about). A hole no wider than that cell
could carry no flow on the mesh anyway: it is closed for this run - marked as a hole that is not an opening (the inside
wrap lids it) and, for the surface staging, the leak size raised to it (INS-8) - the staging runs once more, and the
delivered mesh carries "A hole of X mm at (a, b, c) mm was closed; mark it as an opening if flow should pass." as a
problem to fix. A wider hole, or one that still leaks after the second staging, stops before meshing with its place,
its width and two choices - use it as an opening, or close it - each the stage's own sticker at that place; its one
click (INT-tmp45) shows the part again on the stage, where either is marked.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from meshpipeline.cad.internal_surface import InternalSurfaceError
from meshpipeline.contracts import one_click as OC

logger = logging.getLogger(__name__)
_R = TypeVar("_R")

RULE = "INT-tmp13"
#: the stop's choice, beside the run (and in the staging refusal's facts)
CHOICE_FILE = "leak_choice.json"
#: what was closed on its own, beside the run
CLOSED_FILE = "bodyfit_leak_closed.json"
#: the told note's key when the problems-to-fix record is not there
REMARK = "bodyfit_leak_closed"
#: the inside wrap's report of the first try is kept under this name when it is tried again
WRAP_REPORT_BEFORE = "inside_wrap_report.before_leak_close.json"
#: the leak size written is the hole's width with this margin (the measure is good to a cube)
CLOSE_MARGIN = 1.25


class LeakAsked(InternalSurfaceError):
    """A hole too wide to close on its own: the stop with its two choices was recorded and said."""


# ------------------------------------------------------------------------------------------------ reading ----
def leak_of(ws: Path, exc: BaseException) -> dict | None:
    """The hole a staging stop names: {at_mm, width_mm, passage_mm, from} - the surface staging's (INT-tmp12, on the
    exception) or the inside wrap's leak refusal (its report, when these are its words); None for any other stop, and
    for a way out past an opening's own lid (that opening's mark is the user's to move, never a hole to close)."""
    got = getattr(exc, "leak", None)
    if isinstance(got, dict) and got.get("at_mm") and got.get("width_mm"):
        return {"at_mm": [float(v) for v in got["at_mm"]], "width_mm": float(got["width_mm"]),
                "passage_mm": got.get("passage_mm"), "from": "staging"}
    from meshpipeline.cad.alpha_wrap.inside_stage import read_report
    rep = read_report(ws) or {}
    said = " ".join(str(rep.get("words") or "").split())
    if rep.get("refused") != "leak" or not said or said[:80] not in " ".join(str(exc).split()):
        return None
    record = rep.get("record") or {}
    rf = record.get("refusal") or {}
    if rf.get("lid"):
        return None
    if rf.get("at") and rf.get("width_mm"):
        got = _wrap_leak(ws)
        return {"at_mm": [float(v) for v in rf["at"]], "width_mm": float(rf["width_mm"]),
                "passage_mm": None if got is None else got["passage_mm"], "from": "wrap"}
    # INT-tmp32: the wrap could not place its way out (its coarser wraps and its grid gave none): the flood leak test
    # (INT-tmp12, which always gives a leak a place and a width) places it on the wrap's own soup
    got = _wrap_leak(ws)
    if got is None or got["width_mm"] is None or past_a_lid(got["at_mm"], record):
        return None
    return {**got, "from": "wrap", "placed_by": RULE_PLACED}


#: INT-tmp32: A WAY OUT THE INSIDE WRAP COULD NOT PLACE is placed by the flood leak test on the wrap's own soup
RULE_PLACED = "INT-tmp32"


def _wrap_leak(ws: Path) -> dict | None:
    """The wrap's way out by the leak test (INT-tmp12) on its own soup (the part and its lids, mm), flooded from each
    opening's seed in turn until one gets out: {at_mm, width_mm, passage_mm} (width or passage None when not read);
    None when every seed stays in, or the soup or seeds are not there."""
    try:
        import numpy as np

        from meshpipeline.cad.alpha_wrap.inside_stage import WORK_DIR
        from meshpipeline.cad.alpha_wrap.mesh_ops import read_stl
        from meshpipeline.cad.inside_space import LEAK_CELLS, leak_test
        wd = Path(ws) / WORK_DIR
        T = np.asarray(read_stl(wd / "inside_soup.stl"), float).reshape(-1, 3, 3)
        seeds = np.atleast_2d(np.loadtxt(wd / "inside_seeds.xyz"))
        V, inv = np.unique(T.reshape(-1, 3), axis=0, return_inverse=True)
        F = inv.reshape(-1, 3)
        lids = None
        try:      # the soup is the part's triangles, then the lids' (the wrap's own record says how many are the part's)
            n_part = int(json.loads((wd / "inside_wrap_record.json").read_text(encoding="utf-8"))["part_triangles"])
            if 0 < n_part < len(F):
                lids = np.arange(len(F)) >= n_part
        except (OSError, ValueError, KeyError, TypeError):
            lids = None
        for s in seeds:
            leak, _f = leak_test(V, F, s, cells=LEAK_CELLS, lids=lids)
            if leak is None:
                continue
            return {"at_mm": [round(float(v), 3) for v in leak.point],
                    "width_mm": round(float(leak.width), 4) if math.isfinite(leak.width) and leak.width > 0 else None,
                    "passage_mm": round(float(leak.passage), 4) if math.isfinite(leak.passage) else None}
        return None
    except Exception:  # noqa: BLE001 - not measured: the stop stands as it came
        logger.debug("bodyfit internal (%s): the wrap's way out was not read", RULE_PLACED, exc_info=True)
        return None


def past_a_lid(at_mm, record: dict) -> bool:
    """A way out at an opening's own lid (within 1.25 lid radii of its centre in the lid's plane, and about the plane:
    the wrap's own test, inside._leak_refusal) is past that opening's mark - the user's to move, never a hole to
    close."""
    import numpy as np
    at = np.asarray(at_mm, float)
    offset = 0.1 * float(record.get("alpha_mm") or 0.0)
    for o in (record.get("openings") or {}).values():
        try:
            c, n = np.asarray(o["centre_mm"], float), np.asarray(o["normal"], float)
            half, lid = float(o["half_mm"]), float(o["lid_radius_mm"])
        except (KeyError, TypeError, ValueError):
            continue
        if not np.linalg.norm(n) > 0:
            continue
        n = n / np.linalg.norm(n)
        rel = at - c
        ax = float(rel @ n)
        if float(np.linalg.norm(rel - ax * n)) <= 1.25 * lid and abs(ax) <= max(0.5 * half, 4.0 * offset):
            return True
    return False


def _opening_sizes(patches: list) -> list[float]:
    out = []
    for p in patches or []:
        if not isinstance(p, dict) or str(p.get("type") or "") not in ("inlet", "outlet"):
            continue
        d, w, h, a = (p.get(k) for k in ("diameter_mm", "width_mm", "height_mm", "area_mm2"))
        try:
            if d:
                out.append(float(d))
            elif w and h:
                out.append(2.0 * math.sqrt(float(w) * float(h) / math.pi))
            elif a:
                out.append(2.0 * math.sqrt(float(a) / math.pi))
        except (TypeError, ValueError):
            continue
    return [x for x in out if x > 0]


def wall_cell_mm(passage_mm: float | None, patches: list) -> tuple[float | None, str]:
    """The wall cell the plan gives the place (CFDREQ-61's law, internal_plan.make_sizes before any budget hold):
    2 x the passage's radius / CELLS_ACROSS, held between the smallest opening / FLOOR_DIVISIONS and the largest /
    CEILING_DIVISIONS; the floor when the passage was not measured. (None, why) with no opening sizes."""
    from meshpipeline.engines.bodyfit import internal_plan as IP
    d = _opening_sizes(patches)
    if not d:
        return None, "no opening has a size"
    floor, ceiling = min(d) / IP.FLOOR_DIVISIONS, max(d) / IP.CEILING_DIVISIONS
    floor = min(floor, ceiling)
    if passage_mm is None or not math.isfinite(float(passage_mm)) or float(passage_mm) <= 0:
        return floor, "the plan's smallest wall cell (the passage there was not measured)"
    h = min(max(2.0 * float(passage_mm) / IP.CELLS_ACROSS, floor), ceiling)
    return h, f"the plan's wall cell beside it ({IP.CELLS_ACROSS:g} cells across its {2 * float(passage_mm):.3g} mm passage)"


# ------------------------------------------------------------------------------------------------ words ----
def _at(at) -> str:
    return "(" + ", ".join(f"{float(v):.1f}" for v in at) + ") mm"


def _mm(v: float) -> str:
    return f"{float(v):.3g}"


def closed_words(leak: dict) -> str:
    return (f"A hole of {_mm(leak['width_mm'])} mm at {_at(leak['at_mm'])} was closed; mark it as an opening if flow "
            "should pass.")


def choice_words(leak: dict, cell: float | None, *, tried: bool) -> str:
    """What the stop found, in plain words (the way forward is its own sentence, LEAK_WAY)."""
    head = (f"The fluid gets out through a hole about {_mm(leak['width_mm'])} mm wide at {_at(leak['at_mm'])} that is "
            "not marked as an opening")
    if tried:
        why = (f". It is no wider than the wall cells there (about {_mm(cell or 0)} mm), so it was closed for this "
               "run, but the fluid still got out")
    elif cell:
        why = f", wider than the wall cells there (about {_mm(cell)} mm), so it is not closed on its own"
    else:
        why = ""
    return head + why + "."


#: INT-tmp45: the stop's way forward - one sentence and its one click (contracts/one_click): the stage shows the part
#: again, where the hole is marked an opening or closed (the two stickers below, proposed there)
LEAK_WAY = OC.way("and I will show your part again, so you can mark that hole as an outlet or as closed (closed for "
                  "the mesh only - your file stays as it is)")


def choice_record(leak: dict, cell: float | None, words: str) -> dict:
    """The stop's record: its one-click way forward (LEAK_WAY, the product's click record) and the two stage stickers
    at the hole it proposes (the confirmation's opening shape: role, centroid_mm, diameter_mm) - use it as an
    opening, or close it."""
    at = [round(float(v), 2) for v in leak["at_mm"]]
    size = round(float(leak["width_mm"]), 3)
    return {"rule": RULE, "at_mm": at, "width_mm": size, "wall_cell_mm": None if cell is None else round(cell, 3),
            "passage_mm": leak.get("passage_mm"), "from": leak.get("from"), "words": words,
            OC.WAY_KEY: dict(LEAK_WAY), "choices": [dict(c) for c in LEAK_WAY["choices"]],
            "stickers": [{"role": "outlet", "centroid_mm": at, "diameter_mm": size},
                         {"role": "not_an_opening", "centroid_mm": at, "diameter_mm": size}]}


# ------------------------------------------------------------------------------------------------ doing ----
def close_for_run(ws: Path, leak: dict) -> dict:
    """The hole closed for this run only: a hole marked not an opening (closed_holes.json - the inside wrap lids it)
    and, for the surface staging's leak, the leak size raised to cover it (leak_closing.json, INS-8). The user's own
    entries are kept. The wrap's report of the first try is set aside so the wrap runs again. Returns what was written."""
    from meshpipeline.cad.alpha_wrap.inside_stage import REPORT_FILE
    from meshpipeline.engines.workspace_facts import (
        CLOSED_HOLES_FILE,
        LEAK_CLOSING_FILE,
        read_closed_holes,
        read_leak_closing,
    )
    ws = Path(ws)
    holes = read_closed_holes(ws)
    hole = {"name": f"closed_leak_{len(holes) + 1}", "near_mm": [round(float(v), 3) for v in leak["at_mm"]],
            "diameter_mm": round(float(leak["width_mm"]), 3), "rule": RULE}
    (ws / CLOSED_HOLES_FILE).write_text(json.dumps([*holes, hole]), encoding="utf-8")
    done: dict = {"rule": RULE, "hole": hole}
    if leak.get("from") == "staging":
        user_m = read_leak_closing(ws)
        size_m = max(user_m, CLOSE_MARGIN * float(leak["width_mm"]) / 1000.0)
        (ws / LEAK_CLOSING_FILE).write_text(json.dumps({"close_up_to_m": size_m, "rule": RULE,
                                                        "user_close_up_to_m": user_m or None}), encoding="utf-8")
        done["close_up_to_mm"] = round(size_m * 1000.0, 4)
    rep = ws / REPORT_FILE
    if rep.exists():
        rep.replace(ws / WRAP_REPORT_BEFORE)
    return done


def tell_closed(ws: Path, leak: dict) -> tuple[str, bool]:
    """The closed hole as a problem to fix on the delivered mesh (contracts/problems_to_fix, when present); else kept as
    a told note for the result. (the sentence, whether it went as a problem)."""
    words = closed_words(leak)
    try:
        from meshpipeline.contracts import problems_to_fix  # type: ignore[attr-defined]
    except ImportError:
        problems_to_fix = None
    if problems_to_fix is not None:
        problems_to_fix.add(ws, words, label="a hole was closed", where=_at(leak["at_mm"]))
        return words, True
    from meshpipeline.contracts.user_notes import record_remark
    record_remark(ws, words, by=REMARK)
    return words, False


def record_choice(ws: Path, leak: dict, cell: float | None, *, tried: bool) -> str:
    """The stop with its way forward: the staging refusal (INS-44's record, its facts carrying the way and the choice)
    and the choice file beside the run. Returns the words said live (what was found, then the way's sentence)."""
    from meshpipeline.cad.internal_surface import record_staging_stop
    words = choice_words(leak, cell, tried=tried)
    choice = choice_record(leak, cell, words)
    record_staging_stop(ws, "hex core", words, way=LEAK_WAY)
    try:
        from meshpipeline.engines.preflight import PREFLIGHT_RECORD
        p = Path(ws) / PREFLIGHT_RECORD
        rec = json.loads(p.read_text(encoding="utf-8"))
        rec.setdefault("facts", {})["leak_choice"] = choice
        p.write_text(json.dumps(rec, default=str), encoding="utf-8")
    except (OSError, ValueError, ImportError):
        logger.warning("bodyfit internal (%s): the choice was not added to the staging refusal", RULE, exc_info=True)
    (Path(ws) / CHOICE_FILE).write_text(json.dumps(choice, indent=1), encoding="utf-8")
    return f"{words} {LEAK_WAY['words']}"


async def staged(ws: Path, state, publish, again: Callable[[], _R]) -> _R:
    """INT-tmp13 round one staging call of the hex core's internal drive: its record; on a leak stop, a hole no wider
    than its wall cell is closed and the staging run once more (its record, or its own stop), a wider one raises
    LeakAsked with the choice recorded and said. Any other stop is raised as it came."""
    from meshpipeline.engines.bodyfit.driver import _tell
    ws = Path(ws)
    try:
        return await asyncio.to_thread(again)
    except InternalSurfaceError as exc:
        leak = leak_of(ws, exc)
        if leak is None:
            raise
        first = exc
    patches = [p for p in ((state or {}).get("intake_patches") or []) if isinstance(p, dict)]
    cell, why = wall_cell_mm(leak.get("passage_mm"), patches)
    logger.info("bodyfit internal (%s): leak %s mm wide at %s; wall cell %s mm (%s)", RULE, leak["width_mm"],
                leak["at_mm"], cell, why)
    if cell is None or float(leak["width_mm"]) > cell:
        words = record_choice(ws, leak, cell, tried=False)
        await _tell(publish, words, "bodyfit:leak-choice")
        raise LeakAsked(words) from first
    done = close_for_run(ws, leak)
    try:
        rec = await asyncio.to_thread(again)
    except InternalSurfaceError as exc2:
        if leak_of(ws, exc2) is None and not isinstance(exc2, LeakAsked):
            raise
        words = record_choice(ws, leak, cell, tried=True)
        await _tell(publish, words, "bodyfit:leak-choice")
        raise LeakAsked(words) from exc2
    words, as_problem = tell_closed(ws, leak)
    (ws / CLOSED_FILE).write_text(json.dumps({**done, "leak": leak, "wall_cell_mm": round(cell, 3), "cell_from": why,
                                              "words": words, "as_problem": as_problem}, indent=1), encoding="utf-8")
    await _tell(publish, words, "bodyfit:leak-closed")
    return rec


__all__ = ["CHOICE_FILE", "CLOSED_FILE", "LEAK_WAY", "RULE_PLACED", "LeakAsked", "RULE", "choice_record", "choice_words",
           "close_for_run", "closed_words", "leak_of", "past_a_lid", "staged", "tell_closed", "wall_cell_mm"]
