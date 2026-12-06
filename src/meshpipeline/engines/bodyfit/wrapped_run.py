# Responsibility: LAD-cfd-30 - the CAD-fitted run on a WRAPPED wall: when the file is not one clean closed solid (or its
# wall guards refuse it) in external flow, wrap it, grow route P's layers on the wrap with the cube fill, and give up the
# layers only at the spots under checkMesh's bad cells, at most BARE_ROUNDS times.
# Owns: when the wrapped path runs, its rounds and their bare spots, the pick among them, and the record and words the
# delivery carries (WRAP-6).
# Boundaries: runs inside the mesh image through the runner's own stage and route functions (handed in); the wrap is
# cad/alpha_wrap's, the layers prism_layers', the cubes hexcore_block's. Decides nothing about other engines: a refused
# wrap or an unsound mesh ends this engine's attempt and the ladder goes on (LAD-cfd-31).
# Collaborates with: engines/bodyfit/runner.py (calls wanted / run / result_words), engines/bodyfit/bodyfit_mesh.py
# (the wrap stage, BARE_FILE), engines/bodyfit/bad_cells.py (where checkMesh flagged).
"""THE WRAPPED RUN (docs/RULES.md LAD-cfd-30).

Route A (gmsh's own layers) and route B (snappyHexMesh's layers on the tetrahedra) were measured on wrap walls and fail
there: A's layers collide in narrow gaps, B leaves inverted cells in its layers (lab, 30 Nov: Camaro, broken car, 25
board bodies). Route P - the product's own prism columns, stepped where there is no room - with the cube fill gave no
broken cell on any wrap wall. What it leaves is a few skewed faces at the wall; checkMesh names them in its sets. Each
round takes the layers off the wall columns under those places (within two stacks of the wall) and a ring of
BARE_RING edges round them, and builds route P again - at most BARE_ROUNDS rounds, the best round kept (a clean one
first, else the better by the product's route pick). The fill runs on the job's cores (determinism.fill_threads), so
two runs may differ a little.
"""
from __future__ import annotations

import shutil
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np

RULE = "LAD-cfd-30"
#: the shared rule (engines/progress_watch): no clock ends or refuses a step that still makes progress - the wrapped
#: attempt's layers, rounds and retry are no longer cut or refused by predicted or measured minutes
RULE_NO_CLOCK = "WATCH-1"
BARE_ROUNDS = 3
BARE_RING = 2
#: bad places this many stack heights from the wall or nearer are the layers' (farther ones the fill's)
NEAR_STACKS = 2.0
#: the wrap stage's own time, at most this share of the job's (its escalation and remesh included)
WRAP_TIME_SHARE = 0.45
WRAP_MAX_SECONDS = 3600.0
#: LAD-cfd-30's CLOCK: the whole wrapped attempt (wrap, hex core, route P and its rounds, the run's own tail) keeps to
#: this share of the job's time, so the meshers after it on the ladder keep the rest (as LAD-cfd-21's route share);
#: the Camaro and a propeller ran past a 90-minute job and it ended with NO mesh at all
WRAP_ATTEMPT_SHARE = 0.6
#: ...and never more than the setting BODYFIT_WRAPPED_ATTEMPT_MAX_S (60 minutes; settings/policy.py) of a user's time,
#: unless the user asked for the detail or said to wait (the plan's "attempt_lifted"): then the share alone holds
ATTEMPT_MAX_DEFAULT_S = 3600.0
#: a bare round whose mesh comes out past the cells a job builds without asking (CELL_BUILD_WITHOUT_ASKING, handed on
#: in the plan) never replaces a sound round within it: on the glider the cube fill of round 1 stopped and the
#: tetrahedra filled from the 0.1 mm wall - 46 M cells against round 0's 3 M, 23 minutes
CELL_CEILING_DEFAULT = 20_000_000
#: THE MEASURED RATES, per million wall triangles (M), on the proof rows (8 cores each, 4 jobs to an e2-standard-32;
#: the slow steps run on one thread, so more cores do not change them):
#: the wrap stage (caps, the wrap, projection, mmgs, the gate, the measures): aircraft 0.45 M 6-7 min, glider 0.65 M
#: 15, Camaro 1.55 M 39 (two mmgs passes, busy machine) ~ WRAP_STAGE_MIN + WRAP_STAGE_MIN_M x M;
#: the hex core build ~ HEXCORE_MIN x M + 1; one route P round ~ ROUND_MIN x M + ROUND_MIN2 x M^2 (0.56 M: 3.7 min,
#: 0.83 M: 4.8, 2.2 M: 25-30); the run's tail (census, export, checks) ~ TAIL_MIN + TAIL_MIN_M x M. End to end:
#: aircraft 0.45 M 28 min (3 rounds), glider faces 0.83 M 38 min (round 1), glider open 0.83 M 44 min (round 2)
WRAP_STAGE_MIN = 2.0
WRAP_STAGE_MIN_M = 24.0
#: THE JOB'S STATED TIME, as the plan reads it: the time left when the attempt starts, to the nearest JOB_STEP_MIN
#: (the minutes spent before it - intake, staging - move with the machine; the job's stated time does not)
JOB_STEP_MIN = 30.0
#: WALL-tmp31, THE WALL IS PLANNED BY ONE FIXED NUMBER, NEVER BY THE CLOCK OR THE JOB'S MINUTES (the owner: the same
#: input gives the same mesh every run; no size may hang on a measured second). Under the progress watch everything the
#: wrap stage sizes by - the first wrap's faces allowed (a count from the soup's triangles), the finer gap wrap's plan,
#: the wall's aim (fit) and the check after the re-mesher's first pass - comes from this fixed plan: the standard
#: 30-minute job's numbers, so the walls delivered today keep their sizes. Before, the plan read "the time left at the
#: attempt's start" rounded to JOB_STEP_MIN: a surface step a few seconds slower near a step boundary flipped it, and
#: a shorter job planned a coarser wall (fill helper, 5 Dec: the vehicle's first wrap 2.0767 vs 2.0754 mm, two walls)
RULE_WALL_PLAN = "WALL-tmp31"
WALL_PLAN_JOB_S = 1800.0
#: the hex core build per M. Measured with the pinch repair that gives way locally (fix/cfd-hexcore-fill 326a875e9,
#: testlab-1, 3 wrapped jobs at once on 4 cores each): aircraft 0.56 M 2.64 min (4.7 min/M), glider 0.65 M 2.42 (3.7),
#: prop12 0.86 M 2.24 (2.6; its cut pinched and was mended in 2 rounds) - priced at about the slowest x 1.6. (Site job
#: 0828d46c took 13.0 min on its 1.2 M wall before "the cut stayed pinched": the old repair's 30 rounds, on the site's
#: machine; on the lab prop12's core with those 30 rounds took 2.0 min in all)
HEXCORE_MIN = 7.5
ROUND_MIN = 5.5
ROUND_MIN2 = 3.2
TAIL_MIN = 3.0
TAIL_MIN_M = 3.0
#: WHEN THE CUBE FILL IS NOT BUILT the fill falls to route P's plain tetrahedra, graded from the layer top's own size
#: at the plan's growth (bodyfit_mesh.fill_sizes, 200dade48). Measured: glider 0.65 M wall 6,296,895 cells (9.7 per
#: wall triangle), 7.0 min a round (10.8 min/M); prop12 0.85 M 8,356,373 (9.8), 10.6 min (12.5 min/M) - priced at
#: the largest x 1.5. (Before the grading the glider's were 46,270,773 cells, 71 per triangle, 27.8 min.)
TETS_CELLS_PER_WALL_TRIANGLE = 15.0
TETS_ROUND_MIN = 19.0
#: words a user may write that say to wait for the wrapped hex core mesh (lift the 60-minute cap)
PATIENCE = ("take longer", "takes longer", "taking longer", "however long", "no matter how long", "don't mind waiting",
            "do not mind waiting", "happy to wait", "willing to wait", "can wait", "even if it is slow",
            "even if slow", "no time limit", "take as long", "takes as long")
#: the reasons a file is wrapped (bodyfit_spec.json "wrap": {"reason": ...})
REASON_STL = "stl"
REASON_NOT_CLOSED = "not_closed"
REASON_FOLDED = "folded"
#: WALL-tmp1: the CAD wall stage ran out of its share of the time, or died, on the file as drawn (both ways)
REASON_WALL_SLOW = "wall_slow"
REASON_WALL_DIED = "wall_died"


def wanted(spec: dict, surface_rc: int | None) -> tuple[bool, str]:
    """(whether the wrapped path runs, why not when it does not). It runs in external flow when the plan allows it
    (spec["wrap"]) and the file needs it: a triangle file (no surface stage), or the surface stage refused the CAD -
    not closed (exit NOT_CLOSED) or folded / crossing (exit FOLDED). A body on the ground is wrapped too: its wrapped
    wall is cut at the floor (LAD-cfd-tmp14, cad/alpha_wrap/floor_cut + engines/bodyfit/wrap_floor)."""
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    info = spec.get("wrap")
    if not isinstance(info, dict) or not info.get("allowed"):
        return False, "the plan does not allow a wrap"
    if spec.get("flow") == "internal":
        return False, "internal flow is not wrapped here"
    if info.get("reason") == REASON_STL:
        return True, ""
    if surface_rc in (BM.NOT_CLOSED, BM.FOLDED):
        return True, ""
    if surface_rc is not None and surface_rc not in (0, BM.WRAP_REFUSED):
        # LAD-cfd-tmp6: the wall stage stopped on the file as drawn (gmsh raised, or the process died) - the file is
        # wrapped from its tessellation instead of the engine stopping with no mesh (a 30-solid hull: "it stopped
        # before it finished the mesh", 43 s in)
        return True, ""
    return False, "the file's own surface is sound"


#: CFDREQ-56: the layer count keeps the asked first cell (all its layers at the asked height) on this share of the wall
AT_ASK_AREA_SHARE = 0.9
AT_ASK_AREA_SHARE_MISS = 1.0 - AT_ASK_AREA_SHARE


def predict_minutes(wall_triangles: int, bare_rounds: int) -> float:
    """LAD-cfd-30: the minutes the attempt needs after the wall exists - the hex core, round 0 and `bare_rounds` more
    route P rounds, the run's tail - from the wall's size (the measured rates above)."""
    m = max(0.0, float(wall_triangles)) / 1e6
    round_min = ROUND_MIN * m + ROUND_MIN2 * m * m
    return HEXCORE_MIN * m + 1.0 + (1 + int(bare_rounds)) * round_min + TAIL_MIN + TAIL_MIN_M * m


def says_to_wait(text: str) -> str:
    """The words in the user's request that say to wait for the mesh however long it takes ('' when none)."""
    low = " ".join(str(text or "").lower().replace("\u2019", "'").split())
    return next((p for p in PATIENCE if p in low), "")


def attempt_minutes(budget_s: float, info: dict | None = None) -> tuple[float, float | None]:
    """LAD-cfd-30: (the wrapped attempt's minutes, the cap that bound it or None): the share of the job's stated time,
    and at most the setting's cap unless the plan lifted it (the user asked for the detail, or said to wait)."""
    info = info or {}
    share = WRAP_ATTEMPT_SHARE * job_minutes(budget_s)
    if info.get("attempt_lifted"):
        return share, None
    cap = float(info.get("attempt_max_s") or ATTEMPT_MAX_DEFAULT_S) / 60.0
    return (cap, cap) if cap < share else (share, None)


def job_minutes(budget_s: float) -> float:
    """LAD-cfd-30: the job's stated minutes - the time left at the attempt's start to the nearest JOB_STEP_MIN, at least
    one step."""
    return max(JOB_STEP_MIN, JOB_STEP_MIN * round(max(0.0, float(budget_s)) / 60.0 / JOB_STEP_MIN))


def wall_plan_seconds(budget_s: float) -> float:
    """The seconds the wrap stage plans by for a job planned at `budget_s` (WALL-tmp31: under the watch always
    WALL_PLAN_JOB_S, so 810 s): its WRAP_TIME_SHARE of the job's stated minutes, at most WRAP_MAX_SECONDS."""
    return round(min(WRAP_MAX_SECONDS, WRAP_TIME_SHARE * 60.0 * job_minutes(budget_s)), 1)


def wrap_stage_minutes(wall_triangles: int) -> float:
    """LAD-cfd-30: the wrap stage's predicted minutes from the wall it made (never its measured minutes)."""
    return WRAP_STAGE_MIN + WRAP_STAGE_MIN_M * max(0.0, float(wall_triangles)) / 1e6


def layer_minutes(wall_triangles: int, budget_s: float, info: dict | None = None) -> float:
    """LAD-cfd-30: the minutes the layers, the fill and the tail may take - the attempt's minutes (attempt_minutes) less
    the wrap stage's predicted minutes. A function of the wall's size, the job's stated time and the plan only, so the
    same file in the same job plans the same rounds on any machine."""
    return attempt_minutes(budget_s, info)[0] - wrap_stage_minutes(wall_triangles)


def early_check(info: dict) -> Callable[[int, int], str]:
    """LAD-cfd-30 AFTER mmgs's FIRST PASS (cad/alpha_wrap/remesh): given the second pass's predicted wall and the first
    pass's, '' when the attempt can still layer and fill it in its minutes (info["attempt_min"], set by run), else the
    words it steps aside with. Sizes only, the same prediction as the plan after the wrap.
    NOT CALLED BY THE RUN since WATCH-1 (bodyfit_mesh._early_check): no predicted minutes refuse the layers; kept for
    the record's prediction words only."""
    att = float(info.get("attempt_min") or 0.0)
    cap = info.get("cap_min")

    def check(n_pred: int, first_n: int) -> str:
        if att <= 0:
            return ""
        left = att - wrap_stage_minutes(n_pred)
        if plan_rounds(n_pred, left) is not None:
            return ""
        said = (f"the wrapped wall would come out at about {int(n_pred):,} triangles (its first pass made "
                f"{int(first_n):,}), and its layers and fill would take about {predict_minutes(n_pred, 0):.0f} minutes, "
                f"more than the {max(0.0, left):.0f} minutes left for them")
        if cap is not None:
            said += (f" (the wrapped hex core mesh keeps to {float(cap):.0f} minutes so the other meshers have their "
                     "time; to get it anyway, ask for the hex core mesh even if it takes longer, or type a wall size)")
        return said + "; the other meshers take the file as drawn instead"
    return check


#: WALL-tmp2, THE WRAPPED WALL FITS THE ATTEMPT: the wall the wrap aims at is never larger than the largest wall whose
#: wrap stage and first round of layers and fill (the measured rates above, sizes only) fit the attempt's minutes; mmgs's
#: second pass aims under it with SECOND_PASS_FACTOR's overshoot priced in - coarser than the plan's wall cell when it
#: must be, and said - instead of the attempt stepping aside because the wall came out fine (lab sweep, batch 001: four
#: parts refused at about 1.56 M predicted triangles, their first pass 1.3-2.2 M, the attempt's minutes fitting about
#: 1.2 M)
RULE_FIT = "WALL-tmp2"


def fit_triangles(attempt_min: float) -> int:
    """WALL-tmp2: the largest wall (triangles) whose wrap stage and round 0 (wrap_stage_minutes + predict_minutes) fit
    `attempt_min` minutes; 0 when not even an empty wall does. A function of sizes only (repeatable)."""
    def total(n: int) -> float:
        return wrap_stage_minutes(n) + predict_minutes(n, 0)
    att = float(attempt_min or 0.0)
    if att <= 0 or total(0) > att:
        return 0
    lo, hi = 0, 1_000
    while total(hi) <= att and hi < 64_000_000:
        lo, hi = hi, hi * 2
    while hi - lo > 1_000:
        mid = (lo + hi) // 2
        lo, hi = (mid, hi) if total(mid) <= att else (lo, mid)
    return int(lo)


#: WALL-tmp8: the minutes kept back from the run's own end when round 0 runs past the attempt's share (the census, the
#: export and the checks after it)
RULE_OVER = "WALL-tmp8"
TIME_SAFETY_MIN = 2.0


def layers_for_time(wall_triangles: int, layers: int, minutes_left: float) -> dict:
    """WALL-tmp8: round 0 on a wall of `wall_triangles` in the run's own `minutes_left` (less TIME_SAFETY_MIN): all
    `layers` when predict_minutes(.., 0) fits, else the most layers that fit with the route rounds' minutes taken in
    proportion to the layers (the hex core and the tail are not). "go": whether round 0 runs."""
    m = max(0.0, float(wall_triangles)) / 1e6
    rnd = ROUND_MIN * m + ROUND_MIN2 * m * m
    need = predict_minutes(wall_triangles, 0)
    left = float(minutes_left) - TIME_SAFETY_MIN
    n = max(0, int(layers))
    if need > left:
        n = int(n * max(0.0, (left - (need - rnd)) / rnd)) if rnd > 0 else 0
    go = need <= left or n >= 1
    return {"rule": RULE_OVER, "layers_asked": int(layers), "layers_used": min(int(layers), n) if go else 0,
            "minutes_left": round(left, 1), "predicted_min": round(need, 1), "go": bool(go)}


def layers_for_by_plan(wall_triangles: int, layers: int, planned_min: float, real_min: float) -> dict:
    """WALL-tmp8 by the plan (WALL-tmp21): the layers PLANNED from the planned minutes (a count from counts - the same
    job gives the same count on any load); only when the run really has less than that does its safety stop take the
    next planned steps down - halves of the planned count, down to one layer - recorded "by_clock" and said. (b001_039,
    5 Dec: 15 asked layers cut to 2 because 7.8 minutes were read off the clock.)"""
    plan = layers_for_time(wall_triangles, layers, planned_min)
    fit = {**plan, "planned_min": round(float(planned_min), 1), "layers_planned": int(plan["layers_used"]),
           "by_clock": False}
    if float(real_min) >= float(planned_min):
        return fit
    real = layers_for_time(wall_triangles, layers, real_min)
    if real["go"] and int(real["layers_used"]) >= int(plan["layers_used"]) and plan["go"]:
        return fit
    n = int(plan["layers_used"]) if plan["go"] else int(layers)
    while n > 1 and n > int(real["layers_used"]):
        n = max(1, n // 2)
    return {**fit, "layers_used": n if real["go"] else 0, "go": bool(real["go"]),
            "minutes_left": real["minutes_left"], "by_clock": True}


#: WALL-tmp35, THE WRAPPED ATTEMPT'S LAYERS AND ROUNDS COME FROM COUNTS (the owner, 5 Dec: no planned minutes refuse,
#: thin or end a step). Under the progress watch the layer count is the plan's and the user's: it is never lowered for
#: predicted or measured minutes, and the bare rounds are the plan's fixed BARE_ROUNDS. Only two things lower it, each
#: told with its numbers: the cells (the ceiling built without asking, or the one the user typed) and route P's memory
#: on the plan's machine (WALL-tmp33: a number of the plan, never the box). A count the user typed wins over the cell
#: arithmetic: when it would make more cells than the ceiling the attempt stops and says so (the user must be asked) -
#: never a silent coarsening. The predicted minutes stay in the record, for information only. With the WALL-tmp34 count
#: rule the walls are about 3x bigger and the old minutes plan (LAD-cfd-30's step-aside "its layers and fill would take
#: about N minutes") cut or refused them. TIME_LAYERS: the old minutes plan's switch, default OFF.
#: LAD-cfd-tmp82: no cube fill and a tetrahedra fill past the cells built without asking - the product asks (the part
#: decides up to that ceiling, past it the user); [False] restores the old step aside to the other meshers
TETS_PAST_CEILING_ASKS = [True]
RULE_TETS_ASK = "LAD-cfd-tmp82"
RULE_LAYERS_COUNT = "WALL-tmp35"
TIME_LAYERS = [False]


def counts_only() -> bool:
    """WALL-tmp35: whether the wrapped attempt is planned by counts alone (the progress watch, the old switch off)."""
    from meshpipeline.cad.alpha_wrap import wrap as WR
    return bool(WR.WATCHED[0]) and not TIME_LAYERS[0]


def layers_by_counts(wall_triangles: int, layers: int, *, ceiling: int, typed: bool = False,
                     room: float | None = None, plan_cells: float = 0.0, cubes: bool = True) -> dict:
    """WALL-tmp35: the layers built on a wrapped wall of `wall_triangles` when `layers` were planned or asked.
    Cells: each layer is one prism a wall triangle, the band round them P_BAND_PER_TRIANGLE (bodyfit_mesh, the same
    measure as the wall's count cap). Memory: route P's need (bodyfit_mesh.p_memory_estimate, the cube fill's band in
    place of the plan's cells when `cubes`) against `room`, the plan machine's bytes (None: not bound). Returns
    {layers_asked, layers_used, cells, ceiling, by, stop, words}: `stop` when even the asked (typed) or one layer would
    pass the ceiling - the user must be asked. Counts only: the same input gives the same layers anywhere."""
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    t = max(0, int(wall_triangles))
    asked = max(0, int(layers))
    band = BM.P_BAND_PER_TRIANGLE

    def cells(n: int) -> int:
        return int(t * (n + band))

    def mem_fits(n: int) -> bool:
        if room is None:
            return True
        fill = band * t if cubes else float(plan_cells)
        need, _c = BM.p_memory_estimate(t, n, fill)
        return need <= float(room)
    out = {"rule": RULE_LAYERS_COUNT, "layers_asked": asked, "layers_used": asked, "wall_triangles": t,
           "ceiling": int(ceiling), "typed": bool(typed), "by": "", "stop": False, "words": ""}
    if asked <= 0 or t <= 0:
        return {**out, "cells": cells(asked)}
    n = asked
    if not typed:
        while n > 1 and cells(n) > int(ceiling):
            n -= 1
    if cells(n) > int(ceiling):
        said = (f"{asked} layer{'s' if asked != 1 else ''} {'you asked for' if typed else 'planned'} on this wall of "
                f"{t:,} triangles make about {cells(n):,} cells, more than the {int(ceiling):,}-cell limit for this mesh; "
                "say if it should be built anyway, or ask for fewer layers or a coarser wall")
        return {**out, "layers_used": 0, "cells": cells(n), "by": "cells", "stop": True, "words": said}
    by = "cells" if n < asked else ""
    m = n
    while m > 1 and not mem_fits(m):
        m -= 1
    if m < n:
        n, by = m, "memory"
    out.update(layers_used=n, cells=cells(n), by=by)
    if n < asked:
        why = (f"{cells(asked):,} cells would pass the {int(ceiling):,}-cell limit for this mesh" if by == "cells" else
               "the memory of the machine planned for this mesh holds no more")
        out["words"] = (f"{asked} layers asked, {n} built because on this wall of {t:,} triangles {why} "
                        f"({cells(n):,} cells with {n})")
    return out


def plan_rounds(wall_triangles: int, minutes_left: float) -> int | None:
    """LAD-cfd-30: the most bare rounds (0..BARE_ROUNDS) whose predicted minutes fit `minutes_left`; None when not even
    round 0 fits - the attempt then steps aside before the layers start."""
    for k in range(BARE_ROUNDS, -1, -1):
        if predict_minutes(wall_triangles, k) <= minutes_left:
            return k
    return None


def wall_layer_count(V: np.ndarray, T: np.ndarray, *, first: float, growth: float, n: int) -> int:
    """CFDREQ-56: the most layers (at most `n`) whose TOP layer, grown from the asked first height at the asked growth
    (first x growth^(n-1)), stays within the room the builder's flat-top rule leaves it - prism_layers.LOCAL_PLAN_MARGIN
    x FLAT_TOP x the node's smallest face width (the square root of its area), the same bound local_plan_scale puts on
    every node - over AT_ASK_AREA_SHARE of the wall's AREA (area-weighted: a count-median read the many small triangles
    of the edges and thin parts and gave the aircraft 2 layers; an area MEDIAN gave it 7 with the first cell at the ask
    on only 40% of the wall, which a wall-function ask is judged on, CFDREQ-52). Where the wall is finer than that,
    local_plan_scale scales the stack down there. At least 1."""
    from meshpipeline.engines.bodyfit import prism_layers as PL
    if n <= 1 or first <= 0 or not len(T):
        return int(n)
    V = np.asarray(V, float)
    T = np.asarray(T, np.int64)
    _nrm, area = PL._face_normals(V, T)
    root = np.full(len(V), np.inf)
    np.minimum.at(root, T.ravel(), np.repeat(np.sqrt(np.maximum(area, 0.0)), 3))
    node_area = np.zeros(len(V))
    np.add.at(node_area, T.ravel(), np.repeat(area / 3.0, 3))
    ok = np.isfinite(root) & (node_area > 0)
    if not ok.any():
        return int(n)
    o = np.argsort(root[ok])
    c = np.cumsum(node_area[ok][o]) / float(node_area[ok].sum())
    width = float(root[ok][o][min(int(np.searchsorted(c, AT_ASK_AREA_SHARE_MISS)), len(o) - 1)])
    room = PL.LOCAL_PLAN_MARGIN * PL.FLAT_TOP * width
    k = 1
    while k < n and first * growth ** k <= room:
        k += 1
    return int(k)


def reason_of(spec: dict, surface_rc: int | None, surf: dict) -> str:
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    if (spec.get("wrap") or {}).get("reason") == REASON_STL:
        return REASON_STL
    if surface_rc == BM.NOT_CLOSED and surf.get("wrap_reason") in (BM.WRAP_JOIN, BM.WRAP_FACES):
        # LAD-cfd-tmp6: the solids would not join into one body, or faces would not mesh, as drawn
        return str(surf["wrap_reason"])
    if surface_rc not in (BM.NOT_CLOSED, BM.FOLDED):
        # the wall stage stopped on the file as drawn (wanted: LAD-cfd-tmp6): WALL-tmp1 tells a wall stage stopped at
        # its share of the time, and one that died, apart from faces the mesher stopped on
        if surf.get("stopped"):
            return REASON_WALL_SLOW
        if surf.get("signal") or (surface_rc is not None and surface_rc < 0):
            return REASON_WALL_DIED
        return BM.WRAP_FACES
    if surface_rc == BM.FOLDED:
        return "crossing" if int(surf.get("crossing_triangles") or 0) else REASON_FOLDED
    return REASON_NOT_CLOSED


#: LAD-cfd-tmp41, THE BARE ROUNDS TAKE LAYERS OFF ONLY WHERE THE LAYERS ARE BAD: a place checkMesh flagged takes the
#: layers off its column only when it is IN that column's layers - within NEAR_STACKS of the column's own built top
#: (bodyfit_mesh.STACK_TOPS_FILE), plus the node's own width sideways - not within NEAR_STACKS of the PLANNED stack
#: (a wrapped wall's planned stack is many times what is built: every bad face of the band and the cubes over it took
#: its column's layers off, and the rounds took them off 88% of one wall to mend 4,875 faces). The ring round each
#: spot starts at BARE_RING_FIRST edges and grows one a round (bare_ring); the result says how much of the wall is
#: bare and where (first_cells' bare_spots)
RULE_BARE_LOCAL = "LAD-cfd-tmp41"
BARE_RING_FIRST = 1


def bare_ring(round_no: int) -> int:
    """LAD-cfd-tmp41: the edges round each bad column taken off in bare round `round_no` (1, 2, ...): BARE_RING_FIRST,
    one more each round, at most BARE_RING + 1."""
    return int(min(BARE_RING_FIRST + max(int(round_no), 1) - 1, BARE_RING + 1))


def _built_tops(ws: Path, nv: int) -> np.ndarray | None:
    """LAD-cfd-tmp41: each wall node's built stack top (mm) as the last layer build saved it, or None (no file, or one
    for another wall)."""
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    p = ws / BM.STACK_TOPS_FILE
    try:
        t = np.asarray(np.load(p), float).reshape(-1) if p.is_file() else None
    except (OSError, ValueError):
        return None
    return t if t is not None and len(t) == nv else None


def bare_points(ws: Path, spec: dict, *, ring: int = BARE_RING) -> tuple[np.ndarray, dict]:
    """(wall points in mm to take the layers off, record): the wall nodes nearest every place checkMesh flagged in the
    layers of the column under it (LAD-cfd-tmp41: within NEAR_STACKS of that column's built top, and the node's width
    sideways; with no built tops, within NEAR_STACKS planned stacks of the wall, as before), and `ring` edges round
    them."""
    from scipy.spatial import cKDTree

    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    from meshpipeline.engines.bodyfit import plan as P
    from meshpipeline.engines.bodyfit import prism_layers as PL
    from meshpipeline.engines.bodyfit.bad_cells import bad_places
    places, counts = bad_places(ws)
    rec: dict = {"sets": counts, "places": int(len(places)), "ring": int(ring)}
    if not len(places):
        return np.zeros((0, 3)), rec
    V, T = BM._read_wall(ws)
    d, vi = cKDTree(V).query(np.asarray(places, float) * BM.MM)
    tops = _built_tops(ws, len(V))
    if tops is not None:
        rec["rule"] = RULE_BARE_LOCAL
        width = PL.node_width(V, T)
        width = np.where(np.isfinite(width), width, 0.0)
        near = (tops[vi] > 0) & (d <= NEAR_STACKS * tops[vi] + width[vi])
    else:
        band = P.stack_height(float(spec.get("first_m") or 0.0), float(spec.get("layer_growth") or 1.2),
                              int(spec.get("layers") or 0)) * BM.MM
        near = d <= NEAR_STACKS * max(band, 1e-9)
    rec["near_wall"] = int(near.sum())
    mask = np.zeros(len(V), bool)
    mask[vi[near]] = True
    E = np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]])
    for _ in range(int(ring)):
        hit = mask[E[:, 0]] | mask[E[:, 1]]
        mask[E[hit].ravel()] = True
    rec["nodes"] = int(mask.sum())
    return V[mask], rec


def _spots(V: np.ndarray, T: np.ndarray, pts: np.ndarray) -> tuple[int, float]:
    """(connected spots, share of the wall's area) of the wall nodes at `pts`."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import cKDTree
    if not len(pts):
        return 0, 0.0
    d, _i = cKDTree(pts).query(V)
    m = d <= 1e-6 * float(np.ptp(V, axis=0).max())
    E = np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]])
    ins = m[E[:, 0]] & m[E[:, 1]]
    g = coo_matrix((np.ones(int(ins.sum())), (E[ins, 0], E[ins, 1])), shape=(len(V), len(V)))
    _n, lab = connected_components(g, directed=False)
    a = 0.5 * np.linalg.norm(np.cross(V[T[:, 1]] - V[T[:, 0]], V[T[:, 2]] - V[T[:, 0]]), axis=1)
    touched = m[T].any(axis=1)
    return int(len(np.unique(lab[m]))), float(a[touched].sum() / max(float(a.sum()), 1e-300))


#: WALL-tmp9: a wrapped wall that could not be meshed (the wrap stage refused it, or no round of its layers and fill was
#: sound) is made once more one wrap size coarser (twice the gap closed) - never refused for the minutes left (WATCH-1)
RULE_RETRY = "WALL-tmp9"
#: WALL-tmp21, THE STAGE IS NOT KILLED BEFORE ITS OWN LAST STEPS: past its stop the wrap stage still owes the coarsest
#: wrap its LAST_WRAP_S, one remesh and one gate at their floors (REMESH_MIN_S, GATE_MIN_S) and its measures - its kill
#: sits that far past the stop (STAGE_KILL_GRACE_S more), never past the run's own end. Lab b001_070 (5 Dec): killed
#: "the wrap stage did not finish within 14 minutes" by a kill 2 minutes past the stop, with no wall delivered
STAGE_KILL_GRACE_S = 120.0
#: WALL-tmp13: the least the retry plans by (minutes; a plan floor, never a refusal - WATCH-1)
RETRY_PLAN_MIN_MINUTES = 8.0
RETRY_ALPHA_FACTOR = 2.0
#: WALL-tmp38, A WRAP STOPPED BY MEMORY KEEPS ITS PLAN (the owner: the same input gives the same wall on any machine;
#: as the fill's LAD-cfd-tmp72): the wall is planned on the memory of the machine the product gives this plan
#: (WALL-tmp33), so a wrap the memory guard stops ran on a box smaller than that - the run ends there as out of memory,
#: the plan kept, and the product runs the SAME plan one machine up. Never one wrap size coarser because this box was
#: small. Only on the largest product machine (none bigger left) is the wall made one size coarser - a fixed step, by
#: count (RETRY_ALPHA_FACTOR) - and the user told with the numbers. MEMORY_COARSER = [True] restores the old way (the
#: WALL-tmp9 retry on any box).
RULE_OOM = "WALL-tmp38"
MEMORY_COARSER = [False]


def _bigger_machine(ws: Path) -> bool:
    """WALL-tmp38: whether the product has a bigger machine for this workspace's plan (mesh_machine.step_up from the
    machine it is on - the standard machine when none is written). A decision that cannot be read: a bigger one is
    assumed (the plan is kept, never coarsened on a guess)."""
    from meshpipeline.contracts import mesh_machine as MM
    try:
        return MM.step_up(MM.read(ws)) is not None
    except Exception:  # noqa: BLE001
        return True


def _gib(x: object) -> str:
    return f"{float(x or 0.0):.1f}"


def stage_kill_seconds(stop_s: float, run_left_s: float) -> float:
    """WALL-tmp21: when the wrap stage is killed - its stop plus what it still owes past it (the coarsest wrap's
    LAST_WRAP_S, a remesh and a gate at their floors) plus STAGE_KILL_GRACE_S, never past the run's own end
    (`run_left_s`, less STAGE_KILL_GRACE_S), never under the stop plus STAGE_KILL_GRACE_S."""
    from meshpipeline.cad.alpha_wrap import stage as ST
    from meshpipeline.cad.alpha_wrap import wrap as WR
    if WR.WATCHED[0]:
        # WATCH-1 (the owner, 5 Dec): no clock of the wrap's own ends the stage while it works - only the run's own
        # end; a stuck stage is stopped by its output watch (runner._stage's stall guard)
        return round(max(float(stop_s) + STAGE_KILL_GRACE_S, float(run_left_s)), 1)
    owed = WR.LAST_WRAP_S + ST.REMESH_MIN_S + ST.GATE_MIN_S + STAGE_KILL_GRACE_S
    floor = float(stop_s) + STAGE_KILL_GRACE_S
    return round(max(floor, min(float(stop_s) + owed, float(run_left_s) - STAGE_KILL_GRACE_S)), 1)


def run(ws: Path, spec: dict, record: dict, *, stage: Callable, route: Callable, keep: Callable, restore: Callable,
        prepare: Callable, bashrc: str, deadline: float, threads: int, share_by: float | None = None,
        log_lines: list, budget_s: float | None = None) -> dict | None:
    """THE WRAPPED RUN (_run_once), and WALL-tmp9's one retry a wrap size coarser when it gave no mesh and the run's
    time holds it - recorded (record["wrap"]["retry_coarser"]) and said."""
    def once(b: float | None) -> dict | None:
        return _run_once(ws, spec, record, stage=stage, route=route, keep=keep, restore=restore, prepare=prepare,
                         bashrc=bashrc, deadline=deadline, share_by=share_by, threads=threads, log_lines=log_lines,
                         budget_s=b)
    layers0 = spec.get("layers")
    got = once(budget_s)
    if got is not None:
        return got
    w = dict(record.get("wrap") or {})
    info = dict(spec.get("wrap") or {})
    alpha = float(w.get("alpha_mm") or 0.0)
    oom = w.get("out_of_memory") if isinstance(w.get("out_of_memory"), dict) else None
    if oom is not None and not MEMORY_COARSER[0]:
        if _bigger_machine(ws):
            # WALL-tmp38: a box smaller than the plan's machine - the run ends as out of memory, the plan kept
            oom.update(rule=RULE_OOM, plan_kept=True, largest_machine=False)
            said = (f"This machine ran out of memory building the wall ({_gib(oom.get('used_gib'))} GB in use). "
                    "The plan is kept: the same mesh is built on a bigger machine.")
            record["wrap"].update(out_of_memory=oom, words=said)
            log_lines.append(f"[bodyfit] wrap out of memory ({_gib(oom.get('used_gib'))} GB): the plan is kept for a "
                             "bigger machine")
            return None
        # ...the largest product machine cannot hold it: one wrap size coarser, by count (below), told
        oom.update(rule=RULE_OOM, plan_kept=False, largest_machine=True)
        record["wrap"]["out_of_memory"] = oom
    if info.get("alpha_min_mm") or alpha <= 0:
        return None
    tris = int(w.get("wall_triangles") or 0)
    first = {"refused": w.get("refused"), "alpha_mm": alpha, "wall_triangles": tris,
             "stage_seconds": w.get("stage_seconds")}
    # WATCH-1: the retry is never refused for the minutes left (the job's runner owns the job's own end)
    # WALL-tmp13: it PLANS by the job's stated minutes less the first attempt's planned minutes (never the minutes read
    # off this machine's clock), at least what a wall a quarter the size is priced at - a number from counts
    plan0 = float(budget_s or 0.0) or float(spec.get("time_budget_s") or 0.0) or (deadline - time.monotonic())
    quarter = max(1, tris // 4)
    floor_min = max(RETRY_PLAN_MIN_MINUTES, wrap_stage_minutes(quarter) + predict_minutes(quarter, 0) if tris else 0.0)
    room = max(job_minutes(plan0) - attempt_minutes(plan0, info)[0], floor_min)
    log_lines.append(f"[bodyfit] wrapped wall not meshed ({first['refused']}); once more one wrap size coarser "
                     f"(alpha {RETRY_ALPHA_FACTOR * alpha:.4g} mm), {room:.0f} minutes planned for it")
    spec["wrap"] = {**info, "alpha_min_mm": RETRY_ALPHA_FACTOR * alpha}
    if layers0 is not None:
        spec["layers"] = layers0
    got = once(60.0 * room if room > 0 else None)
    record["wrap"]["retry_coarser"] = {"rule": RULE_RETRY, "tried": True, "first": first,
                                       "alpha_mm": RETRY_ALPHA_FACTOR * alpha, "delivered": got is not None}
    if oom is not None and not MEMORY_COARSER[0]:
        record["wrap"]["retry_coarser"].update(rule=RULE_OOM, for_memory=oom)
    return got


def _run_once(ws: Path, spec: dict, record: dict, *, stage: Callable, route: Callable, keep: Callable,
              restore: Callable, prepare: Callable, bashrc: str, deadline: float, threads: int, share_by: float | None = None,
              log_lines: list, budget_s: float | None = None) -> dict | None:
    """THE WRAPPED RUN: the wrap stage, the hex core, route P and its bare rounds. Returns the chosen route P entry (its
    mesh back in constant/polyMesh), or None (the record says why: record["wrap"]["refused"], or no sound mesh).
    `budget_s`: the seconds the run plans by (runner.run_budget: the job's, never past the run's own cap)."""
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    from meshpipeline.engines.bodyfit import plan as P
    t0 = time.monotonic()
    budget = float(budget_s or 0.0) or float(spec.get("time_budget_s") or 0.0) or (deadline - t0)
    # LAD-cfd-30's clock: the attempt ends by its share of the job, the ladder's next meshers keep the rest
    info = dict(spec.get("wrap") or {})
    att_min, cap_min = attempt_minutes(budget, info)
    attempt_end = min(deadline, t0 + 60.0 * att_min)
    # WALL-tmp21: the wrap stage PLANS by a number - its share of the job's stated minutes (rounded to JOB_STEP_MIN), never
    # the time left, so the same job gives the same plan on any load (joined tree 2, 5 Dec: 673.65 s and 677.7 s read
    # off the clock, two first wrap sizes, two walls); what this run really has is its safety stop only
    # WALL-tmp31: under the progress watch the wall's plan is the fixed one (WALL_PLAN_JOB_S), never this job's minutes
    from meshpipeline.cad.alpha_wrap import wrap as WR
    plan_b = WALL_PLAN_JOB_S if WR.WATCHED[0] else budget
    info["seconds"] = wall_plan_seconds(plan_b)
    info["stop_seconds"] = round(max(60.0, min(info["seconds"], attempt_end - time.monotonic())), 1)
    # for the check after mmgs's first pass and the wall's aim, inside the wrap stage (early_check, fit_triangles)
    wall_att, wall_cap = attempt_minutes(plan_b, info)
    info["attempt_min"], info["cap_min"] = round(wall_att, 3), wall_cap
    if WR.WATCHED[0]:
        info["plan_rule"], info["plan_job_s"] = RULE_WALL_PLAN, WALL_PLAN_JOB_S
    spec["wrap"] = info
    P.write_spec(ws, spec)
    import subprocess
    oom_rec: dict | None = None
    try:
        rc, rec = stage(ws, "wrap", timeout=stage_kill_seconds(info["stop_seconds"], deadline - time.monotonic()),
                        threads=threads)
    except subprocess.TimeoutExpired as exc:
        # the memory guard or the stage's progress watch (INT-tmp48: a stall, never a clock): the wrap is refused in
        # those words, the ladder goes on
        from meshpipeline.engines.watched_step import stop_words
        memory = getattr(exc, "out_of_memory", False) or getattr(exc, "used_gib", None) is not None
        stalled = bool(getattr(exc, "stalled", False))
        if memory:
            why_s = "the wrap stage ran out of memory"
            # WALL-tmp38: the numbers, for the plan-kept end or the largest machine's coarser wall (run)
            oom_rec = {"used_gib": round(float(getattr(exc, "used_gib", 0.0) or 0.0), 2),
                       "limit_gib": round(float(getattr(exc, "limit_gib", 0.0) or 0.0), 2)}
        elif getattr(exc, "record", None) is not None:
            # INT-tmp48 / WATCH-1: its progress watch stopped it (stalled or crawling) - the watch's own plain sentence
            why_s = stop_words(exc, then="so the wrap stage was stopped")
        elif stalled:
            # WATCH-1: stopped because it made no progress (no output, no work), never for its time - said as that
            quiet = max(1, round(float(getattr(exc, "silence_s", 0.0) or 0.0) / 60.0))
            why_s = f"the wrap stage made no progress for {quiet} minute{'' if quiet == 1 else 's'}"
        else:
            why_s = f"the wrap stage did not finish within {float(exc.timeout or 0) / 60:.0f} minutes"
        rc, rec = -1, {"why": why_s, "by_clock": not memory and not stalled}
    w = dict(rec.get("wrap") or {})
    record["wrap"] = {**w, "rule": RULE, "stage_seconds": rec.get("seconds")}
    if oom_rec is not None:
        record["wrap"]["out_of_memory"] = oom_rec
    if rc != 0:
        why = w.get("refused") or rec.get("why") or f"the wrap stage stopped (exit {rc})"
        record["wrap"]["refused"] = why
        # LAD-cfd-tmp60: no wrapped wall to fill - the runner's last rung is not tried on a wall that was never made
        record["wrap"]["stage_failed"] = True
        if rec.get("by_clock") and not w.get("words"):
            from meshpipeline.cad.alpha_wrap.words import refused_words
            record["wrap"].update(by_clock=True, words=refused_words(why, by_clock=True))
        log_lines.append(f"[bodyfit] wrap refused: {why}")
        return None
    log_lines.append(f"[bodyfit] wrapped wall: {w.get('wall_triangles')} triangles, alpha {w.get('alpha_mm'):.4g} mm")
    spec["wrapped"] = True
    # CFDREQ-56: the layer count the wrapped wall's cells hold at the asked first height (the stack is then scaled
    # down only where the wall is finer than that)
    n_asked = int(spec.get("layers") or 0)
    stepped, keep_count = BM.layer_mode(spec)
    if keep_count and n_asked >= 1:
        # LAD-cfd-tmp36: no one count for the whole wall - every spot keeps the asked count, its heights scaled to fit
        # there (prism_layers.build(keep_count=True)); where none fits is told from the stack (first_cells' bare_spots)
        record["wrap"]["layers"] = {"asked": n_asked, "per_spot": True, "rule": "LAD-cfd-tmp36"}
        log_lines.append(f"[bodyfit] wrapped wall: the {n_asked} layers asked kept at every spot, thinner where the "
                         "cells are small")
    elif stepped and n_asked >= 2:
        # LAD-cfd-tmp25: no one count for the whole wall - each spot holds the whole asked layers its cells hold
        # (prism_layers.build(stepped=True)); what was built is told from the stack (first_cells' by_count)
        record["wrap"]["layers"] = {"asked": n_asked, "per_spot": True, "rule": "LAD-cfd-tmp25"}
        log_lines.append(f"[bodyfit] wrapped wall: layers counted per spot, up to the {n_asked} asked")
    else:
        try:
            Vw, Tw = BM._read_wall(ws)
            n_used = wall_layer_count(Vw, Tw, first=float(spec.get("first_m") or 0.0) * BM.MM,
                                      growth=float(spec.get("layer_growth") or 1.2), n=n_asked)
            if n_used != n_asked:
                spec["layers_asked"] = n_asked
                spec["layers"] = n_used
                record["wrap"]["layers"] = {"asked": n_asked, "used": n_used, "rule": "CFDREQ-56"}
                log_lines.append(f"[bodyfit] wrapped wall: {n_used} layers of the {n_asked} asked fit its cells")
        except (OSError, ValueError) as exc:
            log_lines.append(f"[bodyfit] layer count kept ({exc})")
    # WATCH-1 (the owner, 5 Dec 2026): no clock cuts the layers, the bare rounds or the attempt. Every wrapped wall
    # gets round 0 with all its layers and up to BARE_ROUNDS more rounds (a round runs only where the last one missed a
    # check); each round's child is stopped only stalled or crawling (runner._stage's watch), never at a share of the
    # job. The predicted minutes stay in the record as information only.
    tris = int(w.get("wall_triangles") or 0)
    rounds_allowed = BARE_ROUNDS
    cuts: list[str] = [str(c) for c in (w.get("clock_cuts") or [])]
    record["wrap"]["clock"] = {"rule": RULE_NO_CLOCK, "job_minutes": job_minutes(budget),
                               "wrap_stage_predicted_min": round(wrap_stage_minutes(tris), 1),
                               "predicted_min": round(predict_minutes(tris, 0), 1),
                               "bare_rounds_allowed": rounds_allowed,
                               "attempt_min": round(att_min, 1), "cap_min": cap_min,
                               "attempt_lifted": str(info.get("attempt_lifted") or ""),
                               "lifted": bool(info.get("budget_lifted"))}
    by_counts = counts_only()
    if by_counts:
        # WALL-tmp35 (joined 4: on joined 3's watched attempt): the layers are the plan's or the user's, lowered only by
        # the cells or the plan machine's memory (told); the predicted minutes above are information only
        record["wrap"]["clock"].update(information_only=True, rule_counts=RULE_LAYERS_COUNT)
        # the same ceiling the wall's count cap used (WALL-tmp34): the cells built without asking, or the user's
        try:
            room = BM._memory_plan_room(spec)
        except Exception:                               # noqa: BLE001 - an unknown plan machine binds nothing
            room = None
        lay = layers_by_counts(tris, int(spec.get("layers") or 0), ceiling=int(BM.wall_ceiling(spec)),
                               typed=bool(spec.get("layers_typed")), room=room,
                               plan_cells=float(spec.get("estimated_cells") or 0.0),
                               cubes=bool(spec.get("hexcore") or BM.HEXCORE[0]))
        record["wrap"]["layers_by_counts"] = lay
        if lay["stop"]:
            record["wrap"]["refused"] = lay["words"]
            record["wrap"]["ask_user"] = True
            record["wrap"]["words"] = (f"The hex core mesh was not built: {lay['words']}. Meanwhile the other "
                                       "meshers try the file as drawn.")
            log_lines.append(f"[bodyfit] wrapped wall: {lay['words']}")
            return None
        if int(lay["layers_used"]) < int(lay["layers_asked"]):
            spec.setdefault("layers_asked", int(lay["layers_asked"]))
            spec["layers"] = int(lay["layers_used"])
            record["wrap"]["layers"] = {**(record["wrap"].get("layers") or {"asked": lay["layers_asked"]}),
                                        "used": int(lay["layers_used"]), "rule": RULE_LAYERS_COUNT,
                                        "words": lay["words"]}
            log_lines.append(f"[bodyfit] wrapped wall: {lay['words']}")
    P.write_spec(ws, spec)
    prepare()
    hx = record.get("hexcore") or {}
    # LAD-cfd-tmp78: a step stopped because it was stuck is said as stuck - never as "the time limit"
    stalls: list[str] = []
    if not hx.get("ok") and "Timeout" in str(hx.get("why") or ""):
        cuts.append("the cube fill (tetrahedra filled instead)")
    elif not hx.get("ok") and "Stalled" in str(hx.get("why") or ""):
        stalls.append("the cube fill (tetrahedra filled instead)")
    ceiling = int(info.get("cell_ceiling") or CELL_CEILING_DEFAULT)
    if hx and not hx.get("ok"):
        # LAD-cfd-30: NO CUBE FILL - the plan priced cubes; the tetrahedra fill from the wall's own cells is far bigger.
        # Only its size can send it aside (past the cells built without asking); its predicted minutes are information
        # (WATCH-1: no clock refuses a step)
        m = tris / 1e6
        cells = int(TETS_CELLS_PER_WALL_TRIANGLE * tris)
        need = HEXCORE_MIN * m + 1.0 + TETS_ROUND_MIN * m + TAIL_MIN + TAIL_MIN_M * m
        record["wrap"]["clock"].update(tets_cells_predicted=cells, tets_predicted_min=round(need, 1))
        if cells > ceiling and TETS_PAST_CEILING_ASKS[0]:
            # LAD-cfd-tmp82: past the cells built without asking the product asks (never a silent step aside); the
            # other meshers try the file meanwhile, as for a typed layer count past the ceiling (WALL-tmp35)
            said = (f"the cube fill could not be built on the wrapped wall, and filling it with tetrahedra would make "
                    f"about {cells:,} cells, past the {ceiling:,} built without asking")
            record["wrap"].update(refused=said, ask_user=True, ask_rule=RULE_TETS_ASK, ask_cells=cells,
                                  words=f"The hex core mesh was not built: {said}. Say if it should be built at that "
                                        "size. Meanwhile the other meshers try the file as drawn.")
            log_lines.append(f"[bodyfit] wrapped wall: {said} - asking")
            return None
        if cells > ceiling:
            said = (f"the cube fill could not be built on the wrapped wall ({str(hx.get('why') or 'it stopped')}); "
                    f"filling with tetrahedra from the wall's cells would make about {cells:,} cells, past the "
                    f"{ceiling:,} built without asking; the other meshers take the file as drawn instead")
            record["wrap"]["refused"] = said
            log_lines.append(f"[bodyfit] wrap stepped aside after the cube fill: {said}")
            return None
        if not by_counts:
            rounds_allowed = 0
    best: dict | None = None
    best_round = -1
    bare = np.zeros((0, 3))
    rounds: list[dict] = []
    (ws / BM.BARE_FILE).unlink(missing_ok=True)
    name = "P"
    # WATCH-1: every round runs to its end unless its child stalls or crawls (no share of the job's time stops it); the
    # run's own end is the job's, which the job's runner owns
    for k in range(rounds_allowed + 1):
        r = route(ws, name, spec, bashrc=bashrc, deadline=deadline, threads=threads)
        if r.get("stopped") in ("time", "stall", "crawl"):
            (cuts if r.get("stopped") == "time" else stalls).append(f"route {name} round {k}")
        if k == 0 and "mesh_ok" not in r and not r.get("stopped") and stuck_crossing(r):
            # the fill stopped on a crossing the layers could not change: the other filler would meet the same wall
            # (lab 4 Dec: P and P1 both 4 minutes, the same point) - never the same attempt twice
            log_lines.append(f"[bodyfit] wrapped route P: {r.get('why') or 'no mesh'}; the other filler not tried "
                             "(the same crossing, nothing changed)")
        elif k == 0 and "mesh_ok" not in r and not r.get("stopped"):
            # LAD-cfd-19's P1: the same stack with gmsh's Delaunay filler when HXT gave no mesh
            record["routes"].append({kk: v for kk, v in r.items() if kk != "quality"})
            log_lines.append(f"[bodyfit] wrapped route P: {r.get('why') or 'no mesh'}; trying P1")
            name = "P1"
            r = route(ws, name, spec, bashrc=bashrc, deadline=deadline, threads=threads)
            if r.get("stopped") in ("time", "stall", "crawl"):
                (cuts if r.get("stopped") == "time" else stalls).append(f"route {name} round {k}")
        r["bare_round"] = k
        r["bare_nodes"] = int(len(bare))
        record["routes"].append({kk: v for kk, v in r.items() if kk != "quality"})
        said = "clean" if P.clean(r) else (r.get("why") or r.get("fatal") or "checks missed")
        log_lines.append(f"[bodyfit] wrapped route {name} round {k}: {said}")
        if "mesh_ok" not in r:
            break
        if int(r.get("cells") or 0) > ceiling:
            # past the cells a job builds without asking: never replaces a sound round, and never delivered as round 0
            over = {"round": k, "cells": int(r.get("cells") or 0), "ceiling": ceiling, "filler": r.get("filler"),
                    "kept_round": best_round, "kept_cells": int(best.get("cells") or 0) if best else 0}
            rounds.append({"round": k, "over_ceiling": True, **over})
            record["wrap"]["over_ceiling"] = over
            log_lines.append(f"[bodyfit] wrapped route {name} round {k}: {over['cells']:,} cells, past the "
                             f"{ceiling:,} a job builds without asking - round {best_round} stands")
            break
        better = best is None or P.clean(r) and not P.clean(best) or (not P.clean(best) and P.better(r, best))
        # a round checkMesh passes in full is the last: the bare rounds take layers off only where a check failed (a
        # face past 70 degrees with every check passed is not what baring mends - lab rocket: 3 more rounds, the same
        # 83 degrees, 12 minutes)
        passes = not r.get("fatal") and int(r.get("failed_checks") or 0) == 0
        new, why = (np.zeros((0, 3)), {}) if (P.clean(r) or passes) else _next_bare(ws, spec, ring=bare_ring(k + 1))
        rounds.append({"round": k, "clean": P.clean(r), "failed_checks": r.get("failed_checks"),
                       "fatal": bool(r.get("fatal")), "cells": r.get("cells"), "bare_nodes": int(len(bare)), **why})
        if better:
            best, best_round = r, k
            keep(ws, "P")
            np.save(ws / "_bare_best.npy", bare)
        if P.clean(r) or passes or not len(new):
            break
        bare = np.unique(np.vstack([bare, new]).round(9), axis=0)
        np.save(ws / BM.BARE_FILE, bare)
    record["wrap"]["rounds"] = rounds
    if cuts:
        record["wrap"]["clock_cuts"] = list(dict.fromkeys(cuts))
    if stalls:
        record["wrap"]["stall_stops"] = list(dict.fromkeys(stalls))
    if best is None:
        # NO SOUND ROUND: a told step aside, never a silent failure (site job 0828d46c read "engine_crashed")
        from meshpipeline.cad.alpha_wrap.words import refused_words
        last: dict = next((x for x in reversed(record.get("routes") or []) if x.get("bare_round") is not None), {})
        over = record["wrap"].get("over_ceiling")
        by_clock = bool(cuts)
        if by_clock:
            said = (f"stopped at {', '.join(dict.fromkeys(cuts))} (no sign of progress, or the job's own end) before "
                    "any round was sound")
        elif stalls:
            said = (f"{', '.join(dict.fromkeys(stalls))} stopped making progress (stuck, not out of time) before any "
                    "round was sound")
        elif over:
            said = (f"its mesh came out at {int(over['cells']):,} cells, past the {int(over['ceiling']):,} built "
                    "without asking")
        else:
            said = f"no round of its layers and fill came out sound ({last.get('why') or 'no mesh'})"
        said += "; the other meshers take the file as drawn instead"
        record["wrap"].update(refused=said, by_clock=by_clock, words=refused_words(said, by_clock=by_clock))
        log_lines.append(f"[bodyfit] wrap stepped aside: {said}")
        return None
    restore(ws, "P")
    src = ws / "_bare_best.npy"
    if src.exists():
        shutil.move(str(src), str(ws / BM.BARE_FILE))
    V, T = BM._read_wall(ws)
    pts = np.load(ws / BM.BARE_FILE) if (ws / BM.BARE_FILE).exists() else np.zeros((0, 3))
    n_spots, share = _spots(V, T, pts)
    record["wrap"].update(chosen_round=best_round, bare_spots=n_spots, bare_area_share=round(share, 6),
                          first_cells=best.get("first_cells"))
    return best


def stuck_crossing(r: dict) -> bool:
    """Whether a route's fill stopped on a crossing at a point where no column could be lowered (LAD-cfd-tmp8): the
    surface it was given crosses itself there whatever the layers do."""
    tries = list(r.get("filler_hxt_retries") or [])
    return bool(tries) and bool(tries[-1].get("points_mm")) and int(tries[-1].get("columns_lowered") or 0) == 0


def _next_bare(ws: Path, spec: dict, ring: int = BARE_RING) -> tuple[np.ndarray, dict]:
    try:
        pts, rec = bare_points(ws, spec, ring=ring)
    except (OSError, ValueError) as exc:
        return np.zeros((0, 3)), {"bare_why": f"the bad places could not be read ({exc})"}
    return pts, {"bad_places": rec.get("places"), "bad_near_wall": rec.get("near_wall"), "new_bare_nodes": rec.get("nodes"),
                 "bare_ring": rec.get("ring"), "bare_rule": rec.get("rule")}


def delivered(record: dict) -> dict:
    """The wrap's part of the quality record a delivered wrapped mesh carries (and the job record reads): the numbers
    and the sentence (WRAP-6), the first cells against the ask (CFDREQ-56)."""
    from meshpipeline.cad.alpha_wrap.words import delivered_words
    w = record.get("wrap") or {}
    d = w.get("distances") or {}
    out = {"rule": RULE, "wrapped": True, "reason": w.get("reason"), "alpha_mm": w.get("alpha_mm"),
           "sealed_gap_mm": w.get("sealed_gap_mm"), "wall_triangles": w.get("wall_triangles"),
           "bare_spots": w.get("bare_spots"), "bare_area_share": w.get("bare_area_share"),
           "rounds": len(w.get("rounds") or []), "chosen_round": w.get("chosen_round"),
           "behind_sealed_share": (w.get("wetted") or {}).get("behind_sealed_share"),
           "steps_s": w.get("steps_s"), "stage_seconds": w.get("stage_seconds"),
           **{k: d.get(k) for k in ("wall_to_file_p95_mm", "wall_to_file_max_mm", "file_to_wall_p95_mm",
                                    "file_to_wall_max_mm", "sharp_edges_p95_mm", "sharp_edges_max_mm", "spot_count")
              if d.get(k) is not None}}
    fc = w.get("first_cells")
    if isinstance(fc, dict):
        out["first_cells"] = fc
    if isinstance(w.get("layers"), dict):
        out["layers"] = w["layers"]
    words = delivered_words(w, bare_spots=w.get("bare_spots"), bare_share=w.get("bare_area_share"))
    di: dict = w["direct"] if isinstance(w.get("direct"), dict) else {}
    if di.get("used"):
        # LAD-cfd-tmp15: a clean closed triangle file was re-meshed from its own triangles - no wrap to tell of
        from meshpipeline.cad.alpha_wrap.direct import delivered_words as direct_words
        out.update(wrapped=False, direct=True, sealed_gap_mm=None)
        words = direct_words(w, bare_spots=w.get("bare_spots"), bare_share=w.get("bare_area_share"))
    elif di.get("fell_back"):
        # ...a clean one whose own re-mesh did not finish was wrapped: said, and why
        words = str(di.get("words") or "") + " " + delivered_words(
            {**w, "reason": "stl_direct"}, bare_spots=w.get("bare_spots"), bare_share=w.get("bare_area_share"))
    elif di.get("words"):
        # ...and a triangle file that was wrapped says what was found on it first
        words = str(di["words"]) + " " + words
    fc_words = str((w.get("floor_cut") or {}).get("words") or "")
    if fc_words:
        # LAD-cfd-tmp14: a body on the ground - where its wrapped wall meets the floor, said
        words += " " + fc_words
        out["floor_cut"] = {k: (w.get("floor_cut") or {}).get(k) for k in ("rule", "contact", "pockets")}
    clock: dict = w["clock"] if isinstance(w.get("clock"), dict) else {}
    lim = (w.get("remesh") or {}).get("budget_limited")
    total = round(float(clock.get("wrap_stage_predicted_min") or 0.0) + float(clock.get("predicted_min") or 0.0))
    if clock.get("lifted") and int(w.get("wall_triangles") or 0) > 0 and not lim:
        # a finer surface the user asked for: its wall is not held to the target - the time it costs is said
        words += (f" The finer surface you asked for ({int(w['wall_triangles']):,} wall triangles) makes the "
                  f"layers and the fill take about {clock.get('predicted_min')} minutes.")
    if clock.get("attempt_lifted") and clock.get("cap_min") is None and total:
        # the user said to wait (or asked for the detail): the attempt was not held to the usual cap
        words += (f" As you asked, the wrapped hex core mesh was not held to the usual "
                  f"{ATTEMPT_MAX_DEFAULT_S / 60:.0f} minutes: it was planned at about {total} minutes.")
    rc_ = w.get("retry_coarser") if isinstance(w.get("retry_coarser"), dict) else None
    if rc_ and rc_.get("delivered") and isinstance(rc_.get("for_memory"), dict):
        # WALL-tmp38: the largest machine could not hold the planned wall; one wrap size coarser, told with numbers
        from meshpipeline.cad.alpha_wrap.words import _mm
        fm = rc_["for_memory"]
        words += (f" Even the largest machine ran out of memory building the planned wall "
                  f"({_gib(fm.get('used_gib'))} GB in use), so the wrap was made one size coarser (gaps up to about "
                  f"{_mm(2.0 * float(rc_.get('alpha_mm') or 0.0))} closed) and meshed.")
    elif rc_ and rc_.get("delivered"):
        # WALL-tmp9: the first wrapped wall could not be meshed; this one is a wrap size coarser
        from meshpipeline.cad.alpha_wrap.words import _mm
        words += (" The first wrapped wall could not be meshed, so the wrap was made one size coarser (gaps up to "
                  f"about {_mm(2.0 * float(rc_.get('alpha_mm') or 0.0))} closed) and meshed.")
    osh = clock.get("over_share") if isinstance(clock.get("over_share"), dict) else None
    if osh and osh.get("go"):
        # WALL-tmp8: round 0 ran past the attempt's planned share, inside the run's own time
        words += (f" The layers and fill took more than the hex core's planned share of the time; they were fitted into "
                  f"the {float(osh.get('minutes_left') or 0):.0f} minutes this run had left")
        if int(osh.get("layers_used") or 0) < int(osh.get("layers_asked") or 0):
            words += (f", with {int(osh['layers_used'])} wall layers instead of the {int(osh['layers_asked'])} "
                      "planned")
        words += "."
        if osh.get("by_clock") and osh.get("layers_planned") is not None                 and int(osh.get("layers_used") or 0) < int(osh["layers_planned"]):
            # WALL-tmp21: the safety stop took the next planned step down - said
            words += (f" This run was slower than planned, so it built {int(osh['layers_used'])} layers instead of "
                      f"the {int(osh['layers_planned'])} its plan fitted.")
    lbc = w.get("layers_by_counts") if isinstance(w.get("layers_by_counts"), dict) else None
    if lbc and lbc.get("words") and not lbc.get("stop"):
        # WALL-tmp35: fewer layers than asked, only for the cells or the planned machine's memory - told with numbers
        words += f" {str(lbc['words'])[:1].upper()}{str(lbc['words'])[1:]}."
    over = w.get("over_ceiling") if isinstance(w.get("over_ceiling"), dict) else None
    if over and over.get("kept_cells"):
        words += (f" A later round's mesh came out at {int(over['cells']):,} cells, past the {int(over['ceiling']):,} "
                  f"built without asking, so the round before it ({int(over['kept_cells']):,} cells) was kept.")
    out["words"] = words
    out["clock"] = clock
    fw = first_cell_words(fc, w.get("layers"))
    if fw:
        out["first_cell_words"] = fw
    return out


def top_profile_words(tp, n: int) -> str:
    """LAD-cfd-tmp42: what re-spacing the lowered columns did, in plain words ('' when nothing worth saying): with the
    plan's count, where the wall holds fewer layers and how many; with a typed count, where its top layer stays thin."""
    if not isinstance(tp, dict) or n < 2:
        return ""

    def where(spots) -> str:
        if not isinstance(spots, dict):
            return ""
        cnt = int(spots.get("count") or 0)
        big = (spots.get("largest") or [{}])[0].get("at_mm")
        return ((f", in {cnt} spots" if cnt > 1 else "")
                + (f", the largest near ({big[0]:g}, {big[1]:g}, {big[2]:g}) mm" if big else ""))
    if tp.get("count_typed"):
        thin_ = tp.get("thin_top")
        thin: dict = thin_ if isinstance(thin_, dict) else {}
        share = 100.0 * float(thin.get("area_share") or 0.0)
        if share < 0.5:
            return ""
        return (f"The {n} layers you asked for are kept everywhere; on {share:.0f}% of the wall there is too little "
                f"room for them to grow to the cells above, so their top layer stays thin there" + where(thin) + ". ")
    fewer_ = tp.get("fewer")
    fewer: dict = fewer_ if isinstance(fewer_, dict) else {}
    share = 100.0 * float(fewer.get("area_share") or 0.0)
    if share < 0.5:
        return ""
    by = {int(k): 100.0 * float(v or 0.0) for k, v in (tp.get("fewer_by_count") or {}).items()}
    top2 = sorted(((v, k) for k, v in by.items() if v >= 1.0), reverse=True)[:2]
    said = ", ".join(f"{k} on {v:.0f}%" for v, k in sorted(top2, key=lambda x: -x[1]))
    return (f"Where the room is small ({share:.0f}% of the wall) the planned {n} layers are fewer and thicker, the "
            f"first layer kept, so the last one meets the cells above at a similar size"
            + (f" ({said})" if said else "") + where(fewer) + ". ")


def per_spot_words(fc) -> str:
    """LAD-cfd-tmp25: the layers built spot by spot (first_cells' by_count), in plain words ('' when not counted per
    spot): how much of the wall has every asked layer, and the most common fewer counts."""
    bc = fc.get("by_count") if isinstance(fc, dict) else None
    n = int(fc.get("layers_asked") or 0) if isinstance(fc, dict) else 0
    if not isinstance(bc, dict) or not bc or n < 2:
        return ""
    share = {int(k): 100.0 * float(v or 0.0) for k, v in bc.items()}
    full = share.get(n, 0.0)
    tp = top_profile_words(fc.get("top_profile"), n)
    if full >= 99.5:
        return f"All {n} wall layers asked are built over the whole wall. " + tp
    if fc.get("keep_count_rule"):
        # LAD-cfd-tmp36: every spot keeps the count; where none fits is said, with where the largest such spot is
        bs = fc.get("bare_spots") if isinstance(fc.get("bare_spots"), dict) else {}
        # LAD-cfd-tmp42: a re-spaced wall's fewer layers are said by top_profile_words; "none" is the bare wall alone
        none = share.get(0, 0.0) if fc.get("top_profile") else max(0.0, 100.0 - full)
        out = f"All {n} wall layers asked are built on {full:.0f}% of the wall"
        if none >= 0.5:
            spots = int(bs.get("count") or 0)
            big = (bs.get("largest") or [{}])[0].get("at_mm")
            out += (f"; {none:.0f}% of it has none, where no layer fits (narrow gaps, sharp inside corners, spots "
                    "where the layer cells came out misshapen)"
                    + (f", in {spots} spots" if spots > 1 else "")
                    + (f", the largest near ({big[0]:g}, {big[1]:g}, {big[2]:g}) mm" if big else ""))
        return out + ". " + tp
    fewer = sorted(((v, k) for k, v in share.items() if 0 < k < n and v >= 1.0), reverse=True)[:2]
    said = ", ".join(f"{k} on {v:.0f}%" for v, k in sorted(fewer, key=lambda x: -x[1]))
    lead = f"all {n} are built on {full:.0f}% of the wall" if full >= 0.5 else f"none of the wall holds all {n}"
    return (f"{n} wall layers were asked: {lead}, fewer on the rest, where the wall cells are small"
            + (f" ({said})" if said else "") + ". ")


def first_cell_words(fc, layers=None) -> str:
    """CFDREQ-56: the first-cell height reached against the one asked (and the layers the wrapped wall held against the
    count asked), in plain words."""
    if not isinstance(fc, dict) or not fc.get("asked_mm"):
        return ""
    from meshpipeline.cad.alpha_wrap.words import _mm
    count = per_spot_words(fc)
    if not count and isinstance(layers, dict) and layers.get("asked") and layers.get("used") != layers.get("asked")             and not layers.get("per_spot"):
        count = (f"{layers['asked']} wall layers were asked; the wrapped wall's cells hold {layers['used']} at the "
                 "asked first height, so that many were built. ")
    at = 100.0 * float(fc.get("area_at_ask_share") or 0.0)
    half = 100.0 * float(fc.get("area_half_ask_share") or 0.0)
    if at >= 99.0:
        return count + f"The first wall cell is {_mm(fc['asked_mm'])} tall everywhere, as asked."
    med = fc.get("first_p50_mm")
    return count + (f"The first wall cell was asked at {_mm(fc['asked_mm'])}; on the wrapped wall it reaches that on {at:.0f}% "
            f"of the wall and at least half of it on {half:.0f}%" + (f" (median {_mm(med)})" if med else "")
            + ": the layers are made thinner where the wall's cells are small, so each cell keeps a sound shape.")


def refused_output(record: dict) -> str:
    from meshpipeline.cad.alpha_wrap.words import refused_words
    w = record.get("wrap") or {}
    said = str(w.get("words") or refused_words(str(w.get("refused") or "the wrap stage stopped")))
    di: dict = w["direct"] if isinstance(w.get("direct"), dict) else {}
    # LAD-cfd-tmp15: a triangle file says first what was found on it (or why its own re-mesh did not finish)
    return (str(di["words"]) + " " + said) if di.get("words") and not di.get("used") else said


__all__ = ["BARE_RING", "BARE_ROUNDS", "REASON_FOLDED", "REASON_NOT_CLOSED", "REASON_STL", "RULE", "bare_points",
           "delivered", "first_cell_words", "per_spot_words", "top_profile_words", "reason_of", "refused_output", "run", "wanted"]
