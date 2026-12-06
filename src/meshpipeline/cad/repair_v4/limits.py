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


#: CONTACT REPAIR option b (2026-11-30), `open_gap`: the clearance a close pair is opened to is the facet sag of both
#: faces at the check's element size times this margin (a mesher's chords cannot bridge it), and never less than this
#: many times the measured gap (a flat pair has no sag). Data, not a limit: the tournament's least change still wins
#: and every opening goes to review.
OPEN_GAP_SAG_MARGIN = 1.25
OPEN_GAP_MIN_GAPS = 2.0
#: owner 2026-12-04, `thicken_wall`: a material wall too thin for the check's facets is grown to at least this many
#: times its measured thickness (and to the opening clearance where its faces' sag needs more)
THICKEN_WALL_MIN_GAPS = 5.0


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
#: raised by owner rule 2026-12-02 (was 900.0)
CHECKER_CALL_TIMEOUT_S = 1800.0
#: CRS v5 DELIVERY RESERVE (hard phase limits, 2026-11-30): the slice of the (size-scaled) FILE wall that no earlier
#: phase may spend, kept for the delivered part's loss check and full panel. The class loop is fitted inside what is
#: left (`repair_v5.loop.fit_loop_wall`), the fallback's window ends at it, and both phases are hard-bounded
#: (`verdict.wall.phase`), so the delivery always starts with at least this much. It is the larger of
#: DELIVER_RESERVE_FACTOR x the input's own full-verdict seconds and DELIVER_RESERVE_MIN_S x the part's budget scale.
#: The floor is measured: the input verdict's seconds alone under-read the delivery (its panel is often a cache hit),
#: and on #575's paired subset runs (88 v5 deliveries) the delivery phase took up to 226 s (median ~65 s) while the
#: input verdict took 3-168 s; 4ef8e443ffa2 lost its row with 48.7 s left (a full panel cannot even start under
#: 3 x 20 s + 10 s, and its own layer-1 check took 76 s). Tune here, never in code.
DELIVER_RESERVE_FACTOR = 1.25
#: raised by owner rule 2026-12-02 (was 240.0)
DELIVER_RESERVE_MIN_S = 600.0
#: THE PRODUCT PASS'S OWN BUDGET (owner decision 2026-12-05, product target; standing eval 202612061804-3d9f): the
#: seconds Hexera's FEA mesh pass (`verdict.product_member`) gets on the input and on the delivered output, x the
#: part's budget scale. It replaces the gmsh members' 900 s x scale for this one member: on that eval the product pass
#: on a broken input burned 870-2196 s (the whole 900 x scale) before the search could start, while the passes that
#: did succeed took 10-918 s (clean controls 10-46 s). A pass that does not finish inside it is "did not mesh with
#: Hexera yet" - a conclusive answer, never an inconclusive one. Tune here, never in code.
PRODUCT_TIMEOUT_S = 600.0
#: the product pass's mesher threads (the plan's `mesh.threads`). Production gives the FEA mesher every core the job
#: has; inside CRS the pass shares the machine with the panel members, the search's candidates and, on an eval VM,
#: other files, and an every-core HXT fill there measured slower than its budget on parts of 7-90 faces.
PRODUCT_MESH_THREADS = 8


def deliver_reserve_s(input_verdict_s: float | None, scale: float = 1.0) -> float:
    """Seconds of the file wall kept for the delivery: max(factor x the input verdict's seconds, the floor x scale)."""
    return max(DELIVER_RESERVE_FACTOR * float(input_verdict_s or 0.0), DELIVER_RESERVE_MIN_S * max(1.0, scale))


#: CRS v5 PRE-ROUND BUDGET: the conformal pass at the top of every class-loop round, in shares of the class loop's
#: wall (`repair_v5.loop`), so the tournaments keep the rest. The pass's measurements and steps stop at the first
#: share; no loss guard and no keep-rule full check is STARTED after the pass has run the second (the pass is
#: reverted, unchecked, and the class loop's tournaments take its defects). Measured on wave snap-nrm-202611290944 and
#: the overlap-throughput branch (d6edae84d): 9d0d49a626e9 spent 789 s in the pass (steps 153 s, guard 279 s, full
#: check 358 s) and 0 s on repairs; 4be89ef716e4 (80 faces, loop wall 300 s) spent 587 s (steps 76 s, guard 139 s,
#: full check 372 s on a reverted state) and reached its defects on the file's wall. A full check STARTED in time is
#: still clipped: its kernel calls end at the third share, and a check that reaches it reverts the pass unchecked
#: (bff959ced3a0, 6003fc927: a check started at 150 s of a 474 s loop wall ran 438 s on one 421 s check_valid).
PRE_ROUND_STEPS_SHARE = 0.25
PRE_ROUND_CHECK_BY_SHARE = 0.5
PRE_ROUND_END_SHARE = 0.75


#: CRS v5 DIAGNOSIS WINDOW: locating and diagnosing a round's defects, as a share of the class loop's wall. 0.25 until
#: per-body diagnosis (owner 2026-11-30); RAISED by exactly the per-body share below, so every measurement that had
#: the window before keeps the seconds it had. Measured on jig (f9501251fb30, the shaft part, 7 bodies, 3 failing
#: members): the per-body step took 80 s cold; at a 300 s class loop 0.3 gives it 90 s (0.15 would have cut it).
PER_BODY_SHARE = 0.3
DIAGNOSIS_SHARE = 0.25 + PER_BODY_SHARE
#: PER-BODY DIAGNOSIS (owner 2026-11-30, `repair_v5.per_body`): when the whole part fails a mesher, each body is meshed
#: ALONE with the failing member(s), cheapest first, inside `PER_BODY_SHARE` of the class loop's wall (scaled with the
#: part like every member timeout). PR #582 measured it by hand on 32 contact files: the bodies that fail ALONE are
#: what blocks a file, and the whole-part failure often names a confusing place (a coaxial pair, when the shaft body
#: fails by itself). One member on one body gets at most this long; at most this many bodies are meshed, the bodies
#: the whole-part failure named first, then the smallest. Contact PAIRS (bodies within one element size) are meshed
#: alone only when every body passes alone, at most this many, closest first.
#: raised 3x by owner rule 2026-12-02 (was 90.0)
PER_BODY_MEMBER_TIMEOUT_S = 270.0
#: raised 3x by owner rule 2026-12-02 (was 64)
PER_BODY_MAX_BODIES = 192
#: raised 3x by owner rule 2026-12-02 (was 12)
PER_BODY_MAX_PAIRS = 36
#: no body or pair is started with less than this left of the per-body share
PER_BODY_MIN_START_S = 5.0
#: a member on one body gets at least this long, however many bodies are still to come (a fair slot of the share
#: otherwise: `per_body._timeout`); under it a mesher barely reads a small body
PER_BODY_MIN_MEMBER_S = 15.0
#: SINGLE-BODY parts: the same idea per REGION - the body inside a box round each whole-part failure, grown by this
#: many element sizes, meshed alone with the member that failed there; at most this many regions per round
PER_REGION_GROW_H = 1.0
PER_REGION_MAX = 4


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


#: CRS v5 CLASS LOOP / FALLBACK SPLIT (`repair_v5.loop`). OWNER DECISION ("TIME SPLIT B", 2026-11-30): the class loop
#: may use this share of the (size-scaled) search wall, ON TOP of it, and the fallback search then gets the whole
#: search wall, unchanged (only the file wall bounds it). Was 0.5. Measured on wave snap-nrm-202611290944 (7c00602ed,
#: 109 broken conclusive dev files): on the 74 unrepaired files the fallback took 53% of their wall and cleaned none,
#: 126 defects were never attempted and a median 871 s of file wall was left unused; on the 35 repaired files the
#: fallback produced 13, each within 61-506 s of its own start. At 1.0 the loop + the whole fallback fit the file wall
#: on 60 of the 74 and all 35. Where they do not, the loop is shortened so the fallback still gets MIN_FALLBACK_S: a
#: fallback with less than that left is not started. Tune here, never in code.
CLASS_LOOP_SHARE = 1.0
MIN_FALLBACK_S = 60.0
