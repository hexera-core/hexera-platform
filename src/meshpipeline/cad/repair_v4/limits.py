# Responsibility: The one place the repair engine's shared numeric limits live, so that the op that enforces a limit,
#                 the judge that re-checks it and the benchmark injector that must stay inside it cannot drift apart.
# Boundaries: stdlib only. No kernel, no op, no OCP - importable from the hermetic tier and from devtools.
from __future__ import annotations

import math

#: A REPORTING threshold, no longer a cap: `fill_loop` used to refuse a loop whose bounding-box diagonal exceeded this
#: fraction of the part's diagonal; the owner decision of 2026-11-24 removed that gate (ops/faces.py fills any loop,
#: the det sweep proposes any loop). It is still read by verdict/faithful_kernel.py, which REPORTS `fill_too_large` in
#: layer 3 (layer 3 gates nothing), and by devtools/validation/v4_eval/inject.py, whose `face_delete` strata are
#: benchmark design. Do not retype it anywhere.
MAX_FILL_SPAN_RATIO = 0.05


#: NO RIGID MOVEMENT LIMIT (owner, 2026-11-29: "we might need to readjust a wall by a meter"). There is NO fidelity
#: bound: no deviation refuses, demotes or fails a repair anywhere - not delivery, not a candidate, not the search.
#: A state that is valid and meshable may be delivered however far it moved the part; among states at the same verdict
#: level the one that moved the part LEAST wins (`verdict.assemble.least_change`, used by the search's best-state rule,
#: v5's fallback choice and v5's tournament rank); a change past the auto-accept threshold below goes to a person's
#: review. Until this decision min(0.1 mm, 0.001 x diagonal) was "the fidelity bound", typed in nine modules
#: (body_kernel, ops/faces, ops/edges, ops/shells, faithful_kernel, conformal, crossing, facet_local, the oracle).
#:
#: What is left of that number is THE SLIP SIZE below, and it is NOT a limit. It is the size of a modelling slip:
#: two surfaces closer than it are the same surface written twice (v5's crossing kinds, the duplicate-face merge, a
#: straight edge lying on a face, layer 3's twin tests), and it is the unit op PARAMETERS are proposed in (the search's
#: re-approximation / canonical tolerances, v5's conformal tweak and fuzzy steps, facet_local's tolerances and knife
#: width, the staged healer's sew / sliver ladders, a planar fill's fit). Nothing compares a delivered result against
#: it, and nothing refuses a clean result for exceeding it. Every one of those callers reads `coincidence_tolerance`;
#: nothing retypes the numbers.
COINCIDENCE_ABS_MM = 0.1
COINCIDENCE_REL = 1e-3

#: THE PRODUCT'S AUTO-ACCEPT THRESHOLD, mm, when a run declares none: a delivered repair that moved the part further
#: than this waits on the review screen unless the run carries the bypass (a run may declare its own, up to
#: `pipeline.repair_goal.MAX_AUTO_ACCEPT_MM`). It is a REVIEW line, never a refusal. The v5 result carries the
#: threshold it used as `allowed_change_mm` ("applied without review up to this; no limit, reviewed above it").
AUTO_ACCEPT_MM = 0.1


def coincidence_tolerance(diagonal_mm: float) -> float:
    """The slip size for a part of this diagonal (mm): min(0.1 mm, 0.1% of the diagonal). Never a limit."""
    return min(COINCIDENCE_ABS_MM, COINCIDENCE_REL * diagonal_mm)


#: THE CHECKER'S PER-CALL WALL, seconds: the limit on ONE kernel call of the verdict's layer 1 / layer 3
#: (`check_valid`, `read_step_xcaf`, `valid_extent`, the layer-3 comparison). A call that overruns it kills its
#: worker and the file becomes `CheckerUnavailable` - EXCLUDED from the counts, never a finding about the CAD.
#: Read by verdict/valid.py (`CALL_TIMEOUT_S`, re-exported to verdict/faithful.py) and verdict/memo.py
#: (`READ_TIMEOUT_S`). Do not retype it anywhere; the per-FILE wall that bounds the SUM of a file's calls is
#: devtools/validation/v4_eval/evalspec.py's DEFAULT_FILE_TIMEOUT_S and must stay larger than this.
#:
#: 300.0 until 2026-11-23 (task 55). RAISED to 900.0 on the measured timeout distribution of the re-probe
#: corpus, because at 300 s the kills alone excluded more of the pool than collect.py's 2% limit allows:
#:   - Lane D, 59 diagonal-stratified files at commit 5eefb130 (corpora/v4/measure_lane_d_20261123/files.jsonl):
#:     2 of 59 files (pool-weighted by file size: 2.7%) were excluded by THIS wall, both with a whole-file wall
#:     of 620 s and 662 s, so ~320-360 s of each file was spent outside check_valid.
#:   - Task 43, an independent 86-file sample: 3 of 86 excluded by this wall, same shape.
#:   - The whole-file wall distribution projected over the 10,887-file pool (project_reprobe.py's size model,
#:     log wall = -1.263 + 0.360 log bytes, residuals resampled) has p50 30 s, p90 309 s, p95 604 s, p98 1602 s.
#: 900 s is above the p95 of a WHOLE file's wall: one layer-1 call may now take as long as 95% of complete files
#: do. It is not a round number chosen for generosity - it is the largest value that still leaves the per-file
#: wall (1800 s, itself set by the VM's 8 h --max-run-duration) room for the 362 s of measured non-check_valid
#: work plus a second long call. The measurement is right-censored AT the old wall (a killed call reports ">300 s",
#: never its true length), so what fraction this still excludes is a projection, not a measurement: ~0.9%
#: pool-weighted on the lognormal tail, 0% if every victim was merely slow. The real wave measures it.
CHECKER_CALL_TIMEOUT_S = 900.0


def fill_span_allowed(span: float, diagonal: float) -> bool:
    """True when a loop spanning `span` (same unit as `diagonal`) is within the fill cap. The op's refusal is the
    negation of this, so `span > MAX_FILL_SPAN_RATIO * diagonal` is written exactly once."""
    return span <= MAX_FILL_SPAN_RATIO * diagonal


#: CRS v5 step 4 (owner decision 2026-11-24, "large parts get more time"): THE size-scaled budget rule. One factor,
#: applied by the caller to the file wall, the search wall and the per-mesher timeout alike (`budget_scale`).
#: CALIBRATED on the step-1 paired baseline (run v4-202611250141, search_ai at 32f7f6f47, 150 dev files, max 4,887
#: faces): one full check's median wall is 4.5 s under 100 faces, 24 s at 100-1k and 189 s at 1k-10k; search_ai's
#: timeout rate is 12% / 12% / 60% and the 1k-10k bucket cleaned 0 of 15. So the scale starts at 300 faces (the
#: 100-1k bucket's median wall, 697 s, already exceeds the 600 s search wall) and reaches the 3x cap at 3,000 faces,
#: where one full check costs about 3 min. Log-linear between, clamped to [1.0, BUDGET_SCALE_MAX]; the only place
#: to change it. Re-fit once a v5 wave records `part_faces` / `finish` per row.
BUDGET_SCALE_FLOOR_FACES = 300
BUDGET_SCALE_CEIL_FACES = 3_000
BUDGET_SCALE_MAX = 3.0


def budget_scale(faces: int | None, solids: int | None = None) -> float:
    """The budget multiplier for a part of `faces` B-rep faces, in [1.0, BUDGET_SCALE_MAX], non-decreasing in
    `faces`. An unknown size (None, or not a positive count) gets 1.0: a part is never given extra time it was not
    measured to need. `solids` is accepted and recorded by callers but does not move the provisional rule (the
    face count already grows with the solid count; the baseline wave decides whether it earns its own term)."""
    del solids
    if faces is None or not faces > BUDGET_SCALE_FLOOR_FACES:
        return 1.0
    span = math.log(BUDGET_SCALE_CEIL_FACES / BUDGET_SCALE_FLOOR_FACES)
    frac = math.log(faces / BUDGET_SCALE_FLOOR_FACES) / span
    return round(min(BUDGET_SCALE_MAX, 1.0 + (BUDGET_SCALE_MAX - 1.0) * frac), 4)


#: CRS v5 CLASS LOOP / FALLBACK SPLIT (`repair_v5.loop`). OWNER DECISION, values unchanged by moving them here: the
#: class loop may use this share of the (size-scaled) search wall, ON TOP of it, and the fallback search then gets the
#: whole search wall (only the file wall bounds it); a fallback with less than the minimum left is not started.
#: Measured on wave snap-nrm-202611290944 (7c00602ed, 109 broken conclusive dev files): on the 74 unrepaired files the
#: fallback took 53% of all their wall (64,639 s, median 769 s per file) and cleaned none of them; on the 35 repaired it
#: produced 13, each within 61-506 s of its own start. Tune here, never in code.
CLASS_LOOP_SHARE = 0.5
MIN_FALLBACK_S = 60.0

#: CRS v5 DIAGNOSIS BUDGET, per class-loop round. The window for locating sites and measuring causes is the larger of
#: a share of the class loop's wall and a floor in seconds (never past the loop's own end). Inside it, the EXPENSIVE
#: measurements (below, each with its own per-call cap in seconds) are clipped so that they end
#: `DIAGNOSIS_CHEAP_RESERVE_S` before the window closes: the cheap measurements that follow them (B-rep facts, local
#: crossings, shells, quality, narrow regions, overlap and crossing kinds; 1-11 s at the median) always start. A
#: capped call is handed the seconds as its `budget_s` and returns what it measured so far (`truncated`), not a kill.
#: Measured on wave snap-nrm-202611290944: 38 of the 74 unrepaired files had a diagnosis measurement not started
#: (window 75 s on a 300 s loop); 50 defects in 14 files were classed by error code alone because of it, and all 8
#: surface_crossing files lost their crossing measurement. The time went to the expensive calls: sites_proximity
#: (102 calls, p50 32 s, p90 60 s), v5_pair_facts (91 calls, one per site, p50 13 s, p90 60 s), sites_distance
#: (p50 14 s, p90 60 s), v5_close_scan (p50 12 s, p90 60 s), v5_facet_cross (p50 7 s, p90 18 s).
DIAGNOSIS_SHARE = 0.25
DIAGNOSIS_MIN_S = 120.0
DIAGNOSIS_CHEAP_RESERVE_S = 20.0
#: an expensive call with less than this to run is not started (it could not measure anything useful)
DIAGNOSIS_EXPENSIVE_MIN_S = 5.0
#: THE PER-SITE PAIR MEASUREMENT's cap (`v5_pair_facts`, one call per site): its p50 is 13 s, but one site's 60 s
#: call used to spend the window before a 0.6 s local check could run
DIAGNOSIS_PAIR_SITE_S = 15.0
DIAGNOSIS_CALL_CAP_S: dict[str, float] = {
    "sites_proximity": 45.0,
    "sites_distance": 20.0,
    "v5_pair_facts": DIAGNOSIS_PAIR_SITE_S,
    "v5_close_scan": 20.0,
    "v5_facet_cross": 20.0,
}


def diagnosis_window_s(loop_wall_s: float) -> float:
    """Seconds of one round's diagnosis window for a class loop of `loop_wall_s`: max(share, floor), never more than
    the loop's wall itself."""
    return min(loop_wall_s, max(DIAGNOSIS_SHARE * loop_wall_s, DIAGNOSIS_MIN_S))


def diagnosis_call_s(fn_name: str, left_s: float) -> float | None:
    """Seconds an expensive diagnosis call `fn_name` may run with `left_s` left in the window, 0.0 when it must not
    start (the reserve for the cheap measurements would be eaten), or None for a cheap call (no cap of its own)."""
    cap = DIAGNOSIS_CALL_CAP_S.get(fn_name)
    if cap is None:
        return None
    allowed = min(cap, left_s - DIAGNOSIS_CHEAP_RESERVE_S)
    return allowed if allowed >= DIAGNOSIS_EXPENSIVE_MIN_S else 0.0
