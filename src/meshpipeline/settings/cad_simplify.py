# Responsibility: Declare CAD simplification's switches - whether geometry may be DEFEATURED at all, the error budget a kept simplification must stay inside, and the clocks that bound inspection and the attempt.
# Boundaries: settings only; nothing here inspects, defeatures or solves anything. Whether a particular simplification is acceptable is decided by cad/simplify/simplify.py and cad/simplify/verify.py measuring their own result against these.
# Collaborates with: pipeline/simplify_inspect.py and pipeline/simplify_attempt.py (read these), settings/inventory.py (declares them), settings/cad_repair.py (the pattern these mirror).
from __future__ import annotations

from meshpipeline.settings.env import bool_env, optional_env

#: Seconds inspection may spend on one file before the run goes on without it. The kernel has no
#: interruption point, so on expiry the work is abandoned in its thread, as CAD repair's is.
CAD_SIMPLIFY_INSPECT_TIMEOUT_S: float = float(optional_env("CAD_SIMPLIFY_INSPECT_TIMEOUT_S", "60"))

#: Files larger than this are not inspected, and the report says so rather than calling them clean.
CAD_SIMPLIFY_INSPECT_MAX_BYTES: int = int(optional_env("CAD_SIMPLIFY_INSPECT_MAX_BYTES", str(128 * 1024 * 1024)))

#: OFF unless a deployment turns it on, and the ONE switch that separates looking from changing -
#: the twin of CAD_REPAIR_ENABLED. Inspection runs only with this on AND the run's box ticked
#: (pipeline/simplify_inspect.py: the only run that uses it); this says whether a simplification may
#: write new geometry at all. A kill switch, not a tuning knob:
#: with it off, an attempt is refused before any kernel call (cad/simplify/simplify.py) and again
#: in the node (pipeline/simplify_attempt.py), so a deployment that has not opted in cannot
#: defeature a customer's CAD by any path.
CAD_SIMPLIFY_ENABLED: bool = bool_env("CAD_SIMPLIFY_ENABLED", "false")

#: THE ERROR BUDGET: the largest relative change of the canonical load case's compliance a kept
#: simplification may spend, summed over the features it removes. 0.001 is 0.1%. For FEA the sum
#: of member errors was measured to bound the package's own error conservatively
#: (docs/simplification/DEVLOG.md), which is why the budget is a ledger and not a per-feature test.
CAD_SIMPLIFY_BUDGET: float = float(optional_env("CAD_SIMPLIFY_BUDGET", "0.001"))

#: THE SCREEN MARGIN: a feature is kept only when its one-driver local estimate reads within this
#: fraction of the budget. Measured on nist_ftc_09 with one shared driver solve: 0.5 made no false
#: accept where 0.8 made one; a borderline feature is rejected rather than given its own driver.
CAD_SIMPLIFY_SCREEN_MARGIN: float = float(optional_env("CAD_SIMPLIFY_SCREEN_MARGIN", "0.5"))

#: Seconds the run will WAIT for a simplification - defeaturing, the driver solve, every local
#: check and the staging proof of the simplified file, all on one clock - before going on with the
#: geometry it already had. As CAD_REPAIR_TIMEOUT_S: the kernel
#: cannot be interrupted, so its thread is abandoned; the solver children are bounded by the same
#: deadline and killed with it.
#: 750 s since 14 Dec, with the check's clock: the same 300 s beside the standard check (240 s beside the marked one)
#: for the removal, the trims and the staging proof.
CAD_SIMPLIFY_TIMEOUT_S: float = float(optional_env("CAD_SIMPLIFY_TIMEOUT_S", "750"))

#: Seconds the SIMULATION CHECK itself may spend (the driver solve, the bound, the per-feature pieces and the
#: package check), inside CAD_SIMPLIFY_TIMEOUT_S. The check is only worth its time when it costs less than the
#: smaller mesh saves: live on 1 Dec, nist_ctc_05's 20 features took 6 min of checking against 42 s saved meshing,
#: while SK08's took 18 s and made the whole run 31% faster. A feature not reached in time is not verified and stays
#: in the part, so the clock bounds what the check costs and never what it accepts.
#: 300 s since 11 Dec: the 55 bench parts the 120 s clock stopped or nearly stopped, run with 600 s, kept features on
#: 20 against 6, every one judged exactly as before. The clock decides how many are judged, never how strictly. By
#: when each finished: 4 by 120 s, 8 by 180, 10 by 240, 13 by 300, 20 by 600. The large ones come by 300: nist_ctc_05
#: keeps 14 features at 201 s against 4, its CFD refinement 9 levels down to 7 and the check's mesh 37% smaller;
#: abc_00016879_000 (28% smaller) at 273 s. Past 300 s the parts kept save little, and the 35 refused at 600 s waited
#: a median 279 s for no answer. A refusal now costs up to 300 s; against a 350M-cell CFD run that is small.
#: 450 s since 14 Dec (owner): the live worker (e2-standard-4) solves at about half the bench's pace, and on assemblies
#: of many solids the 300 s ran out where the bench finished - live low_cost_robot_follower kept 1 against the bench's
#: 3, humblebee_3in_drone 0 against 1, each with 8-10 features unsolved.
CAD_SIMPLIFY_CHECK_S: float = float(optional_env("CAD_SIMPLIFY_CHECK_S", "450"))

#: ...and when the customer marked where the part is held and loaded. A small loaded face concentrates the energy
#: where two meshes of the part differ most, so the whole-part bound often reads as noise and every feature is solved
#: on its own, then the package in clusters: live on the heat sink (6 Dec) that took 104-118 s on every run against
#: 120, and once ran out - nothing removed - where the standard load takes 27-37 s. Inside CAD_SIMPLIFY_TIMEOUT_S, and
#: kept above CAD_SIMPLIFY_CHECK_S (360 s since that became 300; 510 s since it became 450).
CAD_SIMPLIFY_CHECK_MARKED_S: float = float(optional_env("CAD_SIMPLIFY_CHECK_MARKED_S", "510"))

#: Seconds the FEATURE REMOVAL may start new kernel calls for, before the check. One call removes every feature on
#: most parts; when it fails, each feature is removed alone, a kernel call on the whole part each - nist_ftc_07 spent
#: 168 s there (16 calls of ~10 s) before its check began. A call cannot be stopped, so one may finish past this; a
#: feature not tried stays in the part.
CAD_SIMPLIFY_REMOVE_S: float = float(optional_env("CAD_SIMPLIFY_REMOVE_S", "60"))

#: THE CFD SIMPLIFICATION (application/cfd_simplify_shadow): `off`, or `shadow` - after an external CFD run ends, its
#: part and its candidates (the B-rep package, the mesh relaxed one and two feature levels) are checked on a machine of
#: their own, the cells each saves and its flow change recorded beside the run, nothing of it reaching the run or its
#: customer (owner, 14 Dec: shadow first, the gate and the flow check, built general). Off unless a deployment asks.
CAD_SIMPLIFY_CFD: str = optional_env("CAD_SIMPLIFY_CFD", "off")
#: the fewest cells each case of the check is planned at, and more where the run's own plan is finer on the part than
#: that (cfd_check_case.run_level_cells) - the product's own refinement at this budget: a 2M pair read the
#: 8M saving to within a point on seven parts, a 0.5M pair its sign and ranking (CFD-NOTES, 14 Dec). Not below 1M: ctc04's
#: one-level relaxation was kept at 0.5M and refused at 1M as at 2M (15 Dec)
CAD_SIMPLIFY_CFD_CHECK_CELLS: int = int(optional_env("CAD_SIMPLIFY_CFD_CHECK_CELLS", "1000000"))
#: the most a flow quantity may move for a candidate to be kept (owner, 12 Dec: 0.5% on every flow quantity)
CAD_SIMPLIFY_CFD_BUDGET: float = float(optional_env("CAD_SIMPLIFY_CFD_BUDGET", "0.005"))
#: THE CHECK'S OWN NOISE: one standard deviation of a candidate's change from one placement of the background grid to
#: another, as a fraction of the drag. Measured at the 1M plan on ctc05, KP08, the heat sink and ctc04, one and two
#: levels relaxed, three placements each: lift 0.13%, drag 0.11%, side force 0.05% (CFD-NOTES, 16 Dec). On one placement
#: five of those eight candidates were kept or refused by where the cells fell. Not every part's: SK08's was 0.6%, so a
#: part's own placements are believed where they show more, and nothing is kept on one (flow_check.verdict)
CAD_SIMPLIFY_CFD_NOISE: float = float(optional_env("CAD_SIMPLIFY_CFD_NOISE", "0.0013"))
#: ...and where the run's flow is turbulent, so solved as one: the drag of the heat sink and the Ahmed body, one level
#: relaxed, three placements each (CFD-NOTES, 16 Dec: 0.66% and 0.65%)
CAD_SIMPLIFY_CFD_TURBULENT_NOISE: float = float(optional_env("CAD_SIMPLIFY_CFD_TURBULENT_NOISE", "0.0065"))
#: ...so a candidate not yet decided is measured again on another placement, beside the original on the same one, up to
#: this many in all; their mean is judged (1: every verdict on one placement)
CAD_SIMPLIFY_CFD_PLACEMENTS: int = int(optional_env("CAD_SIMPLIFY_CFD_PLACEMENTS", "3"))
#: the mesh-level candidates: how many feature levels below the recommended one (one level halved the cells inside the
#: budget on three parts; two saved three quarters and moved one part's drag 1.06% - CFD-NOTES, 14 Dec)
CAD_SIMPLIFY_CFD_RELAX: str = optional_env("CAD_SIMPLIFY_CFD_RELAX", "1,2")
#: the wall of the check's machine, every case meshed and solved inside it: a laminar check took 18 to 72 minutes (16
#: Dec), and a turbulent solve runs every one of its iterations where a laminar one converges in some 300
CAD_SIMPLIFY_CFD_CHECK_S: int = int(optional_env("CAD_SIMPLIFY_CFD_CHECK_S", "14400"))

#: THE CFD PACKAGE (cad/simplify/cfd_package): how long its removal may start kernel calls - a CFD mesh at a customer's
#: scale takes hours, so minutes of removal are cheap beside it, where the FEA attempt's 60 s cannot remove an
#: assembly's hundreds (pedal_driven_pump: 899 candidates, none removed in 60 s) - and the most features it removes,
#: the smallest first (snappy's feature level follows the smallest feature).
CAD_SIMPLIFY_CFD_REMOVE_S: float = float(optional_env("CAD_SIMPLIFY_CFD_REMOVE_S", "300"))
CAD_SIMPLIFY_CFD_MAX_FEATURES: int = int(optional_env("CAD_SIMPLIFY_CFD_MAX_FEATURES", "200"))
#: ...and the most seconds one of its removal kernel calls may take, plus a quarter second for each face it removes
#: (simplify.CALL_CAP_PER_FACE_S): a good removal takes milliseconds (a chamfer 0.03 s), and pedal_driven_pump's slow ones
#: failed after a minute (its 0.19 mm rounds, 52-64 s each); a joint call of many features needs its share of time
CAD_SIMPLIFY_CFD_CALL_S: float = float(optional_env("CAD_SIMPLIFY_CFD_CALL_S", "3"))

#: The most features one attempt removes and verifies, the costliest first (the inspection's
#: estimated surface cells). Each costs two small local solves.
CAD_SIMPLIFY_MAX_FEATURES: int = int(optional_env("CAD_SIMPLIFY_MAX_FEATURES", "24"))

#: THE VOLUME CEILING (T0), as a fraction of the part's volume. Filling holes adds material; a
#: package that moved more than this is refused before anything is solved, because a change that
#: large is a different part, whatever a stiffness reading says.
CAD_SIMPLIFY_MAX_VOLUME_CHANGE: float = float(optional_env("CAD_SIMPLIFY_MAX_VOLUME_CHANGE", "0.05"))

#: The largest mesh, in 10-node tets, the verification solves - the driver or any local piece.
#: Above verify.CCX_MAX_TETS (200k) only the iterative solver runs (cad/simplify/fe_solve.py:
#: CalculiX's discretisation, conjugate gradients under a P2 -> P1 multigrid), whose memory goes as
#: the matrix: 6.5 GB peak and 62 s at 629k tets on 4 vCPUs, where CalculiX's direct solver on one
#: thread needed 29.6 GB at 460k. 500k covers every part of the corpus screen that the old 200k cap
#: turned away short of a million tets, with room left on a 16 GB worker. A part whose driver would
#: be larger is not verified, so nothing is removed from it.
CAD_SIMPLIFY_MAX_SOLVE_TETS: int = int(optional_env("CAD_SIMPLIFY_MAX_SOLVE_TETS", "500000"))


def _planner_posture() -> str:
    """The planner posture, FAILING CLOSED: anything but exactly shadow or live reads as off."""
    raw = optional_env("CAD_SIMPLIFY_LLM_PLANNER", "off").strip().lower()
    return raw if raw in ("shadow", "live") else "off"


#: THE MODEL'S SEAT IN CHOOSING WHAT TO SIMPLIFY, as CAD_REPAIR_LLM_PLANNER is in repair (agents/simplify_plan):
#: "off" makes no model call - the candidates go in the rule order, the costliest first. "shadow" asks the model which
#: features to try first and records its plan beside what the rules did, without acting on it - so its choices can be
#: measured against the check's own verdicts before it is trusted. "live" lets that order decide which features the
#: removal and the check reach first. Either way the model only ORDERS candidates the rules already found removable;
#: the simulation check still decides every removal, and an unknown value reads as "off".
CAD_SIMPLIFY_LLM_PLANNER: str = _planner_posture()

#: The most planner model calls one simplification may make. A hard ceiling on spend.
CAD_SIMPLIFY_LLM_PLANNER_CALLS_MAX: int = int(optional_env("CAD_SIMPLIFY_LLM_PLANNER_CALLS_MAX", "2"))

#: Seconds one planner model call may take before the rule order stands. Spent before the attempt's own clock starts.
CAD_SIMPLIFY_LLM_PLANNER_TIMEOUT_S: float = float(optional_env("CAD_SIMPLIFY_LLM_PLANNER_TIMEOUT_S", "20.0"))

#: Confidence below which a proposed feature is not moved ahead of the rule order.
CAD_SIMPLIFY_LLM_PLANNER_MIN_CONFIDENCE: float = float(optional_env("CAD_SIMPLIFY_LLM_PLANNER_MIN_CONFIDENCE", "0.3"))


def _reviewer_posture() -> str:
    """The reviewer posture, FAILING CLOSED: anything but exactly shadow or live reads as off."""
    raw = optional_env("CAD_SIMPLIFY_REVIEWER", "off").strip().lower()
    return raw if raw in ("shadow", "live") else "off"


#: THE VISION REVIEW OF THE CANDIDATES (agents/simplify_review): an external model shown each candidate drawn on the
#: part (cad/simplify/views) says what it really is - cosmetic, functional, a fastener's seat, a passage, misread - and
#: which to keep. "off" draws and asks nothing. "shadow" asks and records beside the attempt, never acting - so its
#: calls can be read against the check's verdicts and docs/simplification/RECOGNISER-REVIEW.md's labels first. "live"
#: keeps in the part what it keeps. It only ever KEEPS features: a removal is still decided by the simulation check.
CAD_SIMPLIFY_REVIEWER: str = _reviewer_posture()

#: The most reviewer model calls (one per sheet of eight candidates) one simplification may make.
CAD_SIMPLIFY_REVIEWER_CALLS_MAX: int = int(optional_env("CAD_SIMPLIFY_REVIEWER_CALLS_MAX", "3"))

#: Seconds one reviewer model call may take before its sheet is left unreviewed.
CAD_SIMPLIFY_REVIEWER_TIMEOUT_S: float = float(optional_env("CAD_SIMPLIFY_REVIEWER_TIMEOUT_S", "90"))

#: Seconds the reviewer's pictures may take to draw (in a child) before the review is skipped.
CAD_SIMPLIFY_REVIEWER_RENDER_S: float = float(optional_env("CAD_SIMPLIFY_REVIEWER_RENDER_S", "90"))

#: Confidence below which a reviewer's `keep` is recorded but not acted on.
CAD_SIMPLIFY_REVIEWER_MIN_CONFIDENCE: float = float(optional_env("CAD_SIMPLIFY_REVIEWER_MIN_CONFIDENCE", "0.6"))
