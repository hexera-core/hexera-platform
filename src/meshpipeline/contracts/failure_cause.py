# Responsibility: Name what actually stopped a run, and say it to the user in plain words.
# Owns: the failure-cause vocabulary, which causes another attempt can change, and each cause's sentences.
# Boundaries: pure words and rules; it measures nothing, reads no workspace and decides no status.
"""What stopped a run, said plainly.

A failed gate used to reach the user as one sentence, whatever the gate was: "The mesh did not
meet the required quality checks." Job ac1daa3e meshed a car body for 26 minutes over two attempts
and was told exactly that - but the gate that failed was a NAMING mismatch (the boundary approved
as 'car wall' was written as 'car_wall'), knowable before any mesh ran, and no quality check had
failed at all. A user who reads "quality" goes looking for a problem in their geometry that is not
there, and a retry spends another 13 minutes hitting the same wall.

So each distinct cause has its own name here, its own sentence (what failed, with the numbers and
the limit), its own next step, and a flag for whether another attempt could change the outcome.
The gate that fails names the cause (engines/gates.py) and hands over the facts; this module only
words them.

ONE VOCABULARY, THREE LEVELS, each naming a different thing and none restating another:
* the failure CATEGORY (application/final_result.FailureCategory) - the coarse, persisted outcome
  of the whole run (gate_failed, input_rejected, worker_lost, timed_out, ...);
* the failure CLASS (errors.FailureClass) - whose problem a failure is, and the one sentence for
  the categories that class owns (a refused input, a lost worker, a provider outage);
* the failure CAUSE (here) - WHICH gate failure, when the category is gate_failed; and, when the
  review of a mesh did not conclude (internal_pipeline_failure), that it did not and why - so our
  own failure still names what failed instead of "something went wrong on our side".
Where a cause and a class describe the same thing, the class's sentence is the one said: a refused
geometry is worded by errors.DOMAIN_REJECTED, never a second time here.
"""
from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum


class FailureCause(StrEnum):
    #: A boundary the user approved is not in the mesh under that name or type. Our authoring
    #: disagreed with the approval, so it is our fault and deterministic: the same inputs write
    #: the same wrong case every time. Facts: missing, renamed {approved: written}, mistyped
    #: [{name, declared, got}], extra, missing_roles, present, before_meshing.
    CONTRACT_MISMATCH = "contract_mismatch"
    #: A boundary was in the case, but the mesher lost it: it came out with no faces (a port
    #: sealed over by cells larger than the opening). A real meshing problem. Facts: patches,
    #: detail.
    PATCH_NOT_CAPTURED = "patch_not_captured"
    #: A boundary came out with the wrong OpenFOAM type (a symmetry plane written as a plain
    #: patch). Our emission step, but it runs inside the mesher sequence, so it is not certain a
    #: new attempt repeats it. Facts: mistyped [{name, declared, want, got}].
    BOUNDARY_TYPE = "boundary_type"
    #: The cells are too badly shaped to trust (non-orthogonality, skewness, element quality,
    #: broken cells). Facts: checks [{key, label, measured, op, threshold}], fatal, unmeasured.
    MESH_QUALITY = "mesh_quality"
    #: Too few cells across the narrowest passage. Facts: cells_across, needed.
    UNDER_RESOLVED = "under_resolved"
    #: More cells than one job may build. Facts: cells, limit.
    CELL_BUDGET = "cell_budget"
    #: The far-field box around the body is not the size that was asked for. Facts: misses
    #: [{direction, requested, measured}], before_meshing.
    DOMAIN_EXTENT = "domain_extent"
    #: A trial pressure solve on the mesh did not converge.
    NOT_SOLVABLE = "not_solvable"
    #: An assembly's regions did not come out as separate meshes that meet cleanly.
    REGION_SPLIT = "region_split"
    #: The mesher stopped before it wrote a complete mesh, or the mesh's record was never
    #: written. Facts: engine.
    ENGINE_CRASHED = "engine_crashed"
    #: NO MESHER WAS STARTED in the attempt: the engine's own preparation stopped before the
    #: native run (the record of native runs says so - contracts/mesh_execution.native_runs). It
    #: used to be told as a crash (job d20ad762). Facts: engine, deterministic (the engine's
    #: build is a deterministic driver, so the same inputs stop the same way again), and one of
    #: setup / geometry_refusal / priced_out / our_input to say WHOSE the problem is - the last of
    #: those being a file the engine wrote for itself out of the CAD, which is ours and is the one
    #: arm of this cause that is not deterministic.
    NOT_BUILT = "not_built"
    #: The mesher RAN OUT OF TIME: its run did not come back within the run's time limit. Not a
    #: crash and not an outage - the mesh was too big or too slow. Facts: engine.
    ENGINE_TIMED_OUT = "engine_timed_out"
    #: The mesh run did not complete ON OUR SIDE: the service that runs the mesher failed to take
    #: or return it. Never a statement about the geometry. Facts: engine.
    RUN_INFRASTRUCTURE = "run_infrastructure"
    #: The input geometry was refused before any mesh was built. Facts: reason.
    GEOMETRY_REJECTED = "geometry_rejected"
    #: The review of the mesh stopped before it reached a verdict - our failure, never a statement
    #: about the mesh. Job 53bbce4b built a mesh that passed every gate and a trial solve, the
    #: review stalled, and the user was told only "something went wrong on our side". Facts:
    #: marker (which way the review stopped), validated (the executor validated the mesh first),
    #: reruns (how many times the review was already started again on the same mesh).
    REVIEW_INCOMPLETE = "review_incomplete"
    #: The mesh was built, passed every gate and was already `succeeded` when the handover began,
    #: and the STORE refused it - nothing reached the user. Our failure, and never a statement
    #: about the mesh: job 0ff6f9e5's 283M-cell conjugate plate meshed in 5h07m and its 10.6 GB
    #: case bundle would not fit a 32-bit size column. Not derived until terminal time, after
    #: every builder attempt is over, so the retry policy never sees it and it stays out of
    #: `_NOT_RETRYABLE` - what another attempt of the BUILD could change is not the question here.
    #: Facts: validated (the executor validated the mesh), reviewed (the review reached a PASS),
    #: review_marker (set only when the review did not conclude either).
    DELIVERY_FAILED = "delivery_failed"


#: The causes another builder attempt cannot change. A contract mismatch is authored from the
#: approval by deterministic code - the next attempt writes the same case - and a refused geometry
#: is the same file next time. Retrying either only burns another run (job ac1daa3e burned two).
_NOT_RETRYABLE = frozenset({FailureCause.CONTRACT_MISMATCH, FailureCause.GEOMETRY_REJECTED})

#: The rejection sources that are not declared gates: the engine seams the executor calls itself.
#: Declared gates name their own cause (GateSpec.cause); these are named once, here.
SEAM_CAUSES: dict[str, FailureCause] = {
    "finalize":      FailureCause.ENGINE_CRASHED,
    "domain_extent": FailureCause.DOMAIN_EXTENT,
    "solvability":   FailureCause.NOT_SOLVABLE,
    "geometry":      FailureCause.GEOMETRY_REJECTED,
}

#: Said when the retry policy skipped the remaining attempts, so the user knows the stop was a
#: decision and not a budget that ran out.
RETRY_SKIPPED_NOTE = "We did not try again: another attempt would hit the same problem."

_RUN_AGAIN = 'say "run it again" in this chat'


def as_cause(value: object) -> FailureCause | None:
    try:
        return FailureCause(str(value or ""))
    except ValueError:
        return None


def retry_can_help(cause: object, facts: Mapping | None = None) -> bool:
    """Whether another builder attempt could change this outcome. An unknown or absent cause
    answers True: when we cannot say what failed, the retry policy stays what it always was.

    One exception is carried in the facts: a contract mismatch is deterministic only where this
    system's own code writes the names from the approval (the snappy driver, the cfMesh renderer,
    and every pre-flight refusal). Where the builder model chooses them (gmsh's physical groups,
    the multi-region case's regions) or the geometry staging binds them (vmtk's openings), the
    next attempt may name them differently, so those gates mark the mismatch `retry_may_fix` and
    it keeps its retries - when in doubt, the ladder stays as it was.

    And one the other way: a mesh too coarse across its passage, whose gate worked out that even
    the cheapest rebuild reaching the floor (`rebuild_cells`, the cell count grown by the square of
    the refinement) is over the job's `cell_limit`. Another attempt can only come out too big or
    too coarse again, so it is not started."""
    c = as_cause(cause)
    if c is None:
        return True
    if (c is FailureCause.CONTRACT_MISMATCH and isinstance(facts, Mapping)
            and facts.get("retry_may_fix")):
        return True
    if c is FailureCause.UNDER_RESOLVED and rebuild_over_limit(facts):
        return False
    if isinstance(facts, Mapping) and facts.get("deterministic") and facts.get("ladder_exhausted"):
        # a deterministic driver whose own ladder ran every pass it allows builds the same mesh
        # from the same inputs (job ab20566f: a second identical 14-minute attempt)
        return False
    if c is FailureCause.NOT_BUILT:
        # a deterministic driver that stopped before its mesher stops the same way on the same
        # inputs (job d20ad762 ran the identical refusal twice); a model-led build may not
        return not (isinstance(facts, Mapping) and facts.get("deterministic"))
    return c not in _NOT_RETRYABLE


# #
# WHY AN ENGINE STOPPED - the six classes every cause belongs to
# #

class StopClass(StrEnum):
    """Why an engine stopped, in the six classes a user can act on. Each cause above belongs to
    exactly one (stop_class_of); the review and the infrastructure are named by the run itself."""
    #: the engine does not take this input or flow, by design - nothing was built
    REFUSED_BY_DESIGN = "refused_by_design"
    #: the mesher started and stopped without a complete mesh
    MESHER_CRASHED = "mesher_crashed"
    #: the run ran out of time, or the mesh came out over the cell budget
    OUT_OF_BUDGET = "out_of_budget"
    #: a mesh came out and failed one of its checks
    CHECK_FAILED = "check_failed"
    #: a mesh passed its checks and the review asked for a rebuild
    REVIEW_REBUILD = "review_rebuild"
    #: our side failed - the service that runs the mesher, or the review's own service
    INFRASTRUCTURE = "infrastructure"


_STOP_CLASS: dict[FailureCause, StopClass] = {
    FailureCause.GEOMETRY_REJECTED: StopClass.REFUSED_BY_DESIGN,
    FailureCause.NOT_BUILT: StopClass.REFUSED_BY_DESIGN,
    FailureCause.ENGINE_CRASHED: StopClass.MESHER_CRASHED,
    FailureCause.ENGINE_TIMED_OUT: StopClass.OUT_OF_BUDGET,
    FailureCause.CELL_BUDGET: StopClass.OUT_OF_BUDGET,
    FailureCause.CONTRACT_MISMATCH: StopClass.CHECK_FAILED,
    FailureCause.PATCH_NOT_CAPTURED: StopClass.CHECK_FAILED,
    FailureCause.BOUNDARY_TYPE: StopClass.CHECK_FAILED,
    FailureCause.MESH_QUALITY: StopClass.CHECK_FAILED,
    FailureCause.UNDER_RESOLVED: StopClass.CHECK_FAILED,
    FailureCause.DOMAIN_EXTENT: StopClass.CHECK_FAILED,
    FailureCause.NOT_SOLVABLE: StopClass.CHECK_FAILED,
    FailureCause.REGION_SPLIT: StopClass.CHECK_FAILED,
    FailureCause.RUN_INFRASTRUCTURE: StopClass.INFRASTRUCTURE,
    FailureCause.REVIEW_INCOMPLETE: StopClass.INFRASTRUCTURE,
    # the engine did not stop at all - it finished, and our store would not take what it built
    FailureCause.DELIVERY_FAILED: StopClass.INFRASTRUCTURE,
}

#: The words a user reads for each class - the half-sentence the attempt record carries.
STOP_CLASS_WORDS: dict[StopClass, str] = {
    StopClass.REFUSED_BY_DESIGN: "refused before building",
    StopClass.MESHER_CRASHED: "the mesher stopped without a mesh",
    StopClass.OUT_OF_BUDGET: "ran out of time or cells",
    StopClass.CHECK_FAILED: "the mesh failed a check",
    StopClass.REVIEW_REBUILD: "the review asked for a rebuild",
    StopClass.INFRASTRUCTURE: "a failure on our side",
}


def stop_class_of(cause: object, *, review: bool = False,
                  infrastructure: bool = False) -> StopClass | None:
    """The class of a recorded cause - `review` for a reviewer's rebuild request, and
    `infrastructure` for a provider or service failure the run recorded instead of a cause -
    or None when nothing says why."""
    if infrastructure:
        return StopClass.INFRASTRUCTURE
    if review:
        return StopClass.REVIEW_REBUILD
    c = as_cause(cause)
    return _STOP_CLASS.get(c) if c is not None else None


def rebuild_over_limit(facts: Mapping | None) -> bool:
    """Whether an under-resolved mesh's facts say no rebuild within the cell limit reaches the
    floor. False whenever either figure is missing - when in doubt, the retry stays."""
    if not isinstance(facts, Mapping):
        return False
    need, limit = _as_number(facts.get("rebuild_cells")), _as_number(facts.get("cell_limit"))
    if need is None or limit is None:
        return False
    return limit > 0 and need > limit


# #
# the sentences
# #

def _num(v: object) -> str:
    if isinstance(v, bool):
        return str(v).lower()
    if isinstance(v, int):
        return f"{v:,}"
    if isinstance(v, float):
        return f"{v:.3g}"
    return str(v)


def _names(names, joiner: str = "and") -> str:
    items = [f"'{n}'" for n in names]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + f" {joiner} " + items[-1]


_OP_WORDS = {"<=": "at most", ">=": "at least", "<": "under", ">": "over", "==": "exactly"}


def _as_number(v: object) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _check_phrase(c: Mapping) -> str:
    key, label = str(c.get("key") or ""), str(c.get("label") or c.get("key") or "a quality bar")
    m, op, t = c.get("measured"), str(c.get("op") or ""), c.get("threshold")
    mf, tf = _as_number(m), _as_number(t)
    if key == "max_non_ortho" and mf is not None and tf is not None:
        return f"the worst non-orthogonality is {mf:.0f} degrees, and the limit is {tf:g} degrees"
    if key == "skew_fraction" and mf is not None and tf is not None:
        return (f"{mf * 100:.2g}% of the faces are badly skewed, and at most "
                f"{tf * 100:.2g}% may be")
    if key == "wall_faces":
        return "the body is missing from the mesh: its wall came out with no faces"
    if key in ("min_sicn", "min_quality") and mf is not None and tf is not None:
        what = "element quality (SICN)" if key == "min_sicn" else "tetrahedron quality"
        return f"the worst {what} is {mf:.3g}, and it must be at least {tf:g}"
    if m is None:
        return f"{label} was not measured"
    limit = f"{_OP_WORDS.get(op, op)} {_num(t)}".strip() if (op or t is not None) else ""
    return f"{label.rstrip('.')}: measured {_num(m)}" + (f", required {limit}" if limit else "")


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:] if s else s


def clean_reason(reason: object) -> str:
    # engine refusals open with a machine tag ("[GEOMETRY_UNSUITABLE] ...") written for the
    # builder; the user gets the words after it
    text = " ".join(str(reason or "").split())
    while text.startswith("[") and "]" in text:
        text = text.split("]", 1)[1].strip()
    # room for a refusal that says where the defect is and what to do about it
    return text[:600].rstrip(".")


def _contract(f: Mapping) -> tuple[str, str]:
    renamed = {str(k): str(v) for k, v in dict(f.get("renamed") or {}).items()}
    missing = [str(m) for m in (f.get("missing") or []) if str(m) not in renamed]
    mistyped = [m for m in (f.get("mistyped") or []) if isinstance(m, Mapping)]
    extra = [str(e) for e in (f.get("extra") or [])]
    roles = [str(r) for r in (f.get("missing_roles") or [])]
    present = [str(p) for p in (f.get("present") or [])]
    before = bool(f.get("before_meshing"))
    noun = str(f.get("noun") or "boundary")          # a multi-region case names regions
    parts: list[str] = []
    for typed, written in renamed.items():
        parts.append(f"the boundary you approved as '{typed}' "
                     f"{'would come' if before else 'came'} out of the mesher as '{written}'")
    if missing:
        has = f" (it has {_names(present)})" if present else ""
        parts.append(f"the mesh {'would have' if before else 'has'} no {noun} called "
                     f"{_names(missing, 'or')}{has}")
    for m in mistyped:
        parts.append(f"'{m.get('name')}' {'would come' if before else 'came'} out as type "
                     f"'{m.get('got')}' where you approved '{m.get('declared')}'")
    if extra:
        parts.append(f"the mesh {'would have' if before else 'has'} {_names(extra)}, which you "
                     "did not approve")
    for r in roles:
        parts.append(f"the mesh {'would have' if before else 'has'} no {r} boundary")
    # the patch-contract launch check (engines/case_contract.py) states its own findings in plain
    # words ("the approved patch 'freestream' (farfield) is not written - the case writes ...");
    # they are said as written, the first few of them
    parts += [str(p).strip().rstrip(".") for p in (f.get("problems") or [])[:3] if str(p).strip()]
    what = (_cap("; ".join(parts)) + ", so the mesh "
            + ("would not match" if before else "does not match") + " what you approved."
            if parts else
            "A boundary you approved did not come out of the mesher under its approved name "
            "and type.")
    what += " This is our mistake, not your geometry's."
    if before:
        what += " We caught it before meshing, so no time was spent on a mesh."
    if renamed:
        typed, written = next(iter(renamed.items()))
        nxt = (f"We will fix this on our side. To go ahead now, rename '{typed}' to '{written}' "
               f"in this chat and say \"run it again\".")
    else:
        nxt = ("We will fix this on our side. Once it is fixed, say \"run it again\" in this "
               "chat - or tell me a different boundary setup to try now.")
    return what, nxt


def not_run_kind(error: object) -> str:
    """Which of our own failures stopped a mesh before it ran (engines/fea_driver.not_run), read off the
    executor's line: permission, capacity (no machine free, a quota), never_heard (started, never began),
    gone (it began, then its machine went away), uncollected (it ran; its result never came back), or other."""
    said = str(error or "")
    if "[CLOUD_RUN_RESULT_UNCOLLECTED]" in said:
        return "uncollected"
    if "never-heard:" in said:
        return "never_heard"
    if "gone:" in said:
        return "gone"
    if any(k in said for k in ("QUOTA", "quota", "ZONE_RESOURCE_POOL_EXHAUSTED", "RESOURCE_AVAILABILITY",
                               "VM could be started")):
        return "capacity"
    if any(k in said for k in ("403", "Forbidden", "PERMISSION_DENIED", "permission")):
        return "permission"
    return "other"


def _fea_quality(f: Mapping) -> tuple[str, str]:
    """An FEA mesh whose plan's every pass left a few badly shaped elements: where they are, that
    another run builds the same mesh, and what the user can change - never flow advice."""
    if f.get("out_of_memory"):
        # LAD-fea-7: the mesher was killed by the mesh job's memory limit
        est = int(_as_number(f.get("estimate")) or 0)
        size = f" (about {est:,} elements)" if est else ""
        return (f"The FEA mesh this part needs{size} is more than the mesh job's memory can hold, so the "
                "mesher was stopped before it finished. The plan is fixed by the part, so another run would "
                "stop the same way, and I stopped rather than spend the time.",
                "This comes from walls or gaps far thinner than the part is long: every one needs elements "
                "through it. Thicken or remove the thinnest walls in your CAD, or split the part, and upload "
                "it again - then say \"run it again\".")
    defect = f.get("cad_defect") if isinstance(f.get("cad_defect"), Mapping) else None
    if defect:
        # MESH-2: the mesh failed exactly where the geometry check had flagged the CAD
        faces = [str(x) for x in defect.get("faces") or []]
        named = ", ".join(faces[:6]) + (f" and {len(faces) - 6} more" if len(faces) > 6 else "")
        kinds = {str(s.get("kind")) for s in defect.get("suspects") or [] if isinstance(s, Mapping)}
        what = ("a paper-thin fold (two faces lying on each other)" if kinds == {"fold"}
                else "faces crossing each other" if kinds == {"self_overlap"} else "a possible CAD defect")
        return (f"The part needs CAD repair: the mesh could not be built at {named}, where the geometry check "
                f"found {what}. The plan is fixed by the part, so another run would fail the same way, and I "
                "stopped rather than spend the time.",
                f"Fix {named} in your CAD and upload the part again - then say \"run it again\".")
    if f.get("built_none"):
        # NO PASS BUILT A MESH: the fill refused the surface meshes - most often two faces lying on
        # top of each other (a paper-thin sliver or fold) that no element size can separate
        return (f"The FEA mesher could not fill this part: in every pass the plan allows "
                f"({int(_as_number(f.get('passes')) or 1)}) it stopped before making any element, because the "
                "surface meshes of two faces lie on top of each other. The plan is fixed by the part, so another "
                "run would stop the same way, and I stopped rather than spend the time.",
                "This comes from a paper-thin sliver or fold in the CAD: two faces almost touching along an edge. "
                "Remove or thicken that detail in your CAD and upload the part again - then say \"run it again\".")
    n = int(_as_number(f.get("under_floor")) or 0)
    where = f.get("worst_at_mm")
    at = (f" near ({', '.join(f'{float(v):g}' for v in where)}) mm" if isinstance(where, list) and len(where) == 3
          else "")
    count = f"{n} element{'s' if n != 1 else ''}" if n else "a few elements"
    what = (f"The FEA mesh was built, but {count}{at} came out degenerate or inverted, which no solver can use, "
            f"in every pass the plan allows ({int(_as_number(f.get('passes')) or 1)}). The plan is fixed "
            "by the part, so another run would build the same mesh, and I stopped rather than spend the time.")
    nxt = ("This usually comes from one small CAD detail there: a face that meets its neighbour almost "
           "tangentially, or a sliver face. Simplify that detail in your CAD and upload the part again - "
           "then say \"run it again\".")
    return what, nxt


def _staircase(f: Mapping) -> tuple[str, str]:
    """A wall in the wrong PLACE, told as that - not as a badly shaped cell.

    THE SENTENCE THIS REPLACES WAS WRONG IN BOTH HALVES, and a real customer read it on
    14 December 2026. The mesh was refused because its channel walls came out flat against the
    lattice instead of following the angled surface - every cell of it a perfect hexahedron - and
    the generic quality branch below told them "its cells are too badly shaped to trust" and then
    offered "a finer mesh near sharp edges". Refinement cannot fix this: halving a cell that is
    not snapped to the surface gives two cells that are not snapped to the surface, and the
    delivered mesh had already proved it - 0.0% of the angled wall kept at 8x the cell count.

    So the advice is the only lever that exists: a mesher that snaps, or a resolution the snap can
    reach. Offering a rerun of the same engine is offering the same mesh, because this plan is
    deterministic.
    """
    mesh, cad = _as_number(f.get("offaxis_mesh_pct")), _as_number(f.get("offaxis_cad_pct"))
    tol = _as_number(f.get("axis_tol_deg"))
    kept = ""
    if mesh is not None and cad is not None and cad > 0:
        kept = (f": your part's channel walls are {cad:.1f}% angled away from the mesh's own axes"
                + (f" (measured {tol:g} degrees off axis)" if tol is not None else "")
                + f", and the mesh kept {mesh / cad * 100:.0f}% of that - "
                + ("none of it" if mesh <= 0.0 else f"{mesh:.1f}%")
                + ". The walls came out as flat steps along the grid instead of following the "
                  "surface")
    return ("The mesh was built, and its cells are sound, but its walls are in the wrong place"
            + kept + ".",
            "This is not something a finer mesh fixes - smaller steps are still steps, and the "
            "cells here are already well formed. It needs a mesher that snaps the cells onto your "
            "surface. Tell me to use a body-fitted mesh for this part and I will plan one, and I "
            "will tell you what it costs before it runs.")


def _wall_fit(f: Mapping) -> tuple[str, str]:
    """A body-fitted wall that was ASKED FOR and that this engine has no recipe to deliver.

    THE SIBLING OF `_staircase` AND THE ANSWER TO IT. `_staircase` tells a customer whose walls came
    out on the lattice to "tell me to use a body-fitted mesh for this part and I will plan one". On
    14 December a customer did exactly that, the recommendation flipped to the body-fitted engine on
    the turn they wrote the words, and the route then built a mesh its own gates refuse - and told
    them, through the branch below, that their cells were badly shaped. Saying the same thing again
    to the person who already took the advice is the one sentence that must not be reachable from
    here, so this branch says what was asked, what the recipe reaches, and what the two choices are.

    NO MESH WAS BUILT, and that is said first: it is the difference between this and every other
    MESH_QUALITY sentence, and it is the only part of it the customer is being charged nothing for.

    AND THE ALTERNATIVE IT USED TO OFFER WAS A MESH THE SAME ENGINE REFUSES, which is the 15
    December correction. The second sentence read "I can build the mesh this engine does deliver -
    walls squared onto its own grid, every cell well formed - and tell you exactly how far each wall
    face sits from your surface". Driven end to end on the customer's own plate: taking that offer
    composes the delivered 69,704,256-cell plan, which passes the pre-flight, meshes for 3.874139 h,
    and is then refused by this engine's own `wall_position` gate - 37.620% of the wall area beyond
    5.0 um against a 0.100% allowance and 0.0000% of the CAD's 17.7987% angled wall kept - whose
    advice is `_staircase`'s "tell me to use a body-fitted mesh for this part", i.e. the ask that
    was refused one hop earlier. `staircase_refused_too` is the fact that closes that loop:
    `preflight.angled_wall_undeliverable` sets it from the part's own angled-wall share, and the
    offer is not made when the engine would refuse it.

    `asked` SAYS WHOSE SENTENCE THIS IS. True when the customer required the fit - this is the
    answer to their ask. False when they said nothing about the wall and the PART decided: they are
    not being told about a recipe they asked for, they are being told their part cannot be meshed
    here at all, so the sentence may not open with "you asked for".
    """
    if f.get("asked") is False:
        return _angled_wall(f)
    kept = _as_number(f.get("kept_pct"))
    floor = _as_number(f.get("retention_floor_pct"))
    clean = _as_number(f.get("kept_clean_pct"))
    skew = [float(s) for s in (f.get("skew") or []) if isinstance(s, (int, float))]
    bar = _as_number(f.get("skew_bar"))
    said = ""
    if kept is not None and floor is not None:
        said = (f": the way it fits walls to a surface reaches {kept:.0f}% of your part's angled "
                f"wall where it has to reach {floor:.0f}%")
        if skew and bar is not None:
            said += (f", and the mesh it gets there with is one OpenFOAM's own checker refuses - "
                     f"{max(skew):.2f} skewness against a limit of {bar:g}")
        if clean is not None:
            said += (f". Settled down until that checker passes, the same recipe reaches "
                     f"{clean:.0f}%")
    what = ("No mesh was built, and nothing was spent on one. You asked for walls that follow your "
            "CAD surface, and this mesher has no setting that delivers them on a mesh it would "
            "also accept" + said + ".")
    if not f.get("staircase_refused_too"):
        return (what,
                "Two ways forward, and the choice is yours. I can build the mesh this engine does "
                "deliver - walls squared onto its own grid, every cell well formed - and tell you "
                "exactly how far each wall face sits from your surface, so you can judge whether "
                "that matters for what you are solving. Or, if the wall has to be on the surface, "
                "say so and I will come back with what a surface-fitted mesh of this part would "
                "take and what it would cost, before anything runs.")
    angled = _as_number(f.get("offaxis_cad_pct"))
    because = (f" - {angled:.1f}% of its wall area is angled, and a mesh squared onto a grid keeps "
               f"none of that" if angled is not None else "")
    return (what + " The squared-grid mesh it does build is not an alternative for this part "
                   "either: this engine's own wall check refuses it" + because + ".",
            "Nothing here will mesh your part the way you need it, and running it again would "
            "spend hours to reach the same answer. Say so and I will come back with what a "
            "surface-fitted mesh of this part would take and what it would cost, before anything "
            "runs - or, if a wall squared onto a grid is in fact good enough for what you are "
            "solving, tell me that and I will mesh it on the engine that delivers one and tell you "
            "exactly how far each wall face ends up from your surface.")


def _angled_wall(f: Mapping) -> tuple[str, str]:
    """The same refusal for a customer who never asked about the wall, and whose PART decided.

    `_wall_fit` above answers an ask. This answers a part: `gates.gate_angle` refuses any mesh that
    kept less than the retention floor of the angled wall the CAD has, whatever the brief said, and
    the shipped lattice keeps 0.0000% of it - so on an angled part every plan this route can build
    is a mesh its own gate refuses, and the only honest place to say that is before the mesher.

    IT IS THE SENTENCE 14 DECEMBER DID NOT HAVE. That customer said nothing about the wall, got no
    refusal before the build, paid 3.874139 h for a 69,313,632-cell mesh, and then read `_staircase`
    - which is this sentence told four hours late and with a bill attached.
    """
    angled = _as_number(f.get("offaxis_cad_pct"))
    floor = _as_number(f.get("retention_floor_pct"))
    said = ""
    if angled is not None:
        said = (f": {angled:.1f}% of your part's wall area is angled away from any flat grid "
                "direction, and the mesh this engine builds squares the wall onto its grid, so it "
                "keeps none of that")
        if floor is not None:
            said += f" where it has to keep {floor:.0f}%"
    return ("No mesh was built, and nothing was spent on one. Your part's channel walls cannot be "
            "meshed the way this engine meshes walls" + said + ".",
            # THE CLAIM IS BOUNDED TO WHAT WAS MEASURED. Ranked over the whole registry on a
            # sealed-coolant plate (15 Dec), every engine that can mesh a coolant cut out of the
            # metal declares a wall squared onto a grid; the engines that declare the fit are
            # single-region ones that cannot build the coupled case at all. So the sentence is
            # about the meshers that can take THIS kind of part, which is the true statement, not
            # about every mesher in the catalogue.
            "This is not something a finer mesh fixes - smaller steps are still steps - and it is "
            "not a fault in your file. It needs a mesher that snaps the cells onto your surface, "
            "and for a coolant that has to be cut out of the metal every mesher I can use here "
            "puts the wall on a grid instead. Tell me and I will come back with what a "
            "surface-fitted mesh of this part would take and what it would cost, before anything "
            "runs. If a wall squared onto a grid is good enough for what you are solving, say so "
            "and I will mesh it on the engine that delivers one and tell you exactly how far each "
            "wall face ends up from your surface.")


def _quality(f: Mapping) -> tuple[str, str]:
    if f.get("fea"):
        return _fea_quality(f)
    if f.get("wall_fit"):
        return _wall_fit(f)
    if f.get("staircase"):
        return _staircase(f)
    unmeasured = [str(u) for u in (f.get("unmeasured") or [])]
    if unmeasured:
        return (f"We could not measure {_names(unmeasured)} on the mesh, so we could not accept "
                "it. That is on our side, not your geometry's.",
                f"You can run it again: {_RUN_AGAIN}.")
    phrases: list[str] = []
    fatal = [str(x) for x in (f.get("fatal") or [])]
    if fatal:
        phrases.append(f"it has broken cells ({', '.join(fatal[:4])}) that a solver cannot use")
    phrases += [_check_phrase(c) for c in (f.get("checks") or []) if isinstance(c, Mapping)]
    if not phrases:
        phrases.append("its cells failed a quality bar this engine requires")
    return ("The mesh was built, but its cells are too badly shaped to trust: "
            + "; ".join(phrases) + ".",
            f"You can run it again ({_RUN_AGAIN}), or tell me what to change first - for "
            "example a finer mesh near sharp edges, or fewer boundary layers.")


def _touch_phrase(m: Mapping, d: object) -> tuple[str, bool]:
    """A box that touches the body, said plainly - and, when a symmetry plane is misplaced,
    where it is and where it has to be. The flag says a symmetry plane is the cause."""
    sp, sf, face = m.get("symmetry_patch"), m.get("symmetry_face"), m.get("face")
    if not sp:
        return f"the box touches the body on the {d} side", False
    if m.get("crosses"):
        return (f"the body crosses the symmetry plane '{sp}' on the {d} side, and a half model "
                "has to lie wholly on one side of its cut"), True
    if sf and sf == face:
        return (f"the symmetry plane '{sp}' was put across the flow, on the {d} side, but a "
                "half model is cut along the flow"), True
    return (f"the box touches the body on the {d} side ({face}), but the symmetry plane "
            f"'{sp}' is on the {sf} face - it has to be on the face the model was cut on"), True


def _domain(f: Mapping) -> tuple[str, str]:
    bits: list[str] = []
    misplaced = False
    for m in (f.get("misses") or []):
        if not isinstance(m, Mapping):
            continue
        d, req, meas = m.get("direction"), m.get("requested"), m.get("measured")
        if m.get("symmetry_patch") or (isinstance(meas, (int, float))
                                       and not isinstance(meas, bool) and meas <= 0):
            phrase, sym = _touch_phrase(m, d)
            bits.append(phrase)
            misplaced = misplaced or sym
        elif isinstance(req, (int, float)) and isinstance(meas, (int, float)):
            bits.append(f"{d} is {float(meas):.3g} reference lengths where you asked for "
                        f"{float(req):g}")
    what = ("The space around the body is not the size you asked for"
            + (": " + "; ".join(bits) if bits else "") + ".")
    if f.get("before_meshing"):
        what += " We caught it before meshing, so no time was spent on a mesh."
    if misplaced:
        # running it again rebuilds the same box: the out is where the plane goes
        return what, ("Tell me which face the model was cut on, so the symmetry plane goes "
                      "there, or mesh the whole model without a symmetry plane.")
    return what, (f"You can run it again ({_RUN_AGAIN}), or change the far-field sizes you "
                  "asked for.")


#: Why a review stopped, by the marker it ended with (agents/reviewer/loop_policy), in words.
_REVIEW_STOPPED = {
    "reviewer_stalled": "the reviewer stopped making progress before it reached a verdict",
    "reviewer_exhausted": "the reviewer used up its time before it reached a verdict",
    "reviewer_crashed": ("the review step failed with an error on our side before it reached a "
                         "verdict - nothing about the mesh was found wrong"),
    "reviewer_render_unavailable": ("the tool that draws the mesh for the reviewer was not "
                                    "available"),
    # also every pre-loop refusal: a malformed plan, a missing measurement or view or target
    "reviewer_evidence_missing": "the review did not have everything it needs to judge the mesh",
}


def review_stopped_reason(marker: object) -> str:
    """Why a review stopped without a verdict, in plain words, from the marker it ended with."""
    return _REVIEW_STOPPED.get(str(marker or "").strip(),
                               "the AI service that reviews the mesh was not available")


def _review(f: Mapping) -> tuple[str, str]:
    why = review_stopped_reason(f.get("marker"))
    reruns = f.get("reruns")
    n = int(reruns) if isinstance(reruns, int) and not isinstance(reruns, bool) else 0
    if f.get("validated"):
        what = ("Your mesh was built and passed every automatic check, but our final review of "
                f"it did not finish: {why}.")
    else:
        what = f"Our review of the mesh could not run: {why}."
    if n:
        times = {1: "once", 2: "twice"}.get(n, f"{n} times")
        what += f" We started the review again on the same mesh {times}, and it stopped again."
    what += " That is on our side, not a problem with your geometry or your request."
    return what, (f"You can run it again ({_RUN_AGAIN}) with the same request - nothing needs to "
                  "change.")


def _delivery(f: Mapping) -> tuple[str, str]:
    """A run that failed at the HANDOVER, said as that. Every word here is about the store, not
    about the mesh: the mesh exists, it passed every gate, and on job 0ff6f9e5 it was reviewed
    inconclusively as well - none of which is the reason the run failed.

    The next step is the half that cost that user most. "Run it again, nothing needs to change"
    is the right sentence for a review that stopped, and the wrong one here: the mesh is rebuilt
    from scratch (5h07m, on 64 cores) only to end at the same store call that has just refused
    it. So it names the storing step, and says the re-run is not worth starting until we have
    fixed our side - which is also the only part of this the user cannot do anything about."""
    built = ("Your mesh was built and reviewed, and it passed every automatic check"
             if f.get("reviewed") else
             "Your mesh was built and passed every automatic check")
    what = (f"{built}, but it could not be stored for download, so nothing was delivered. "
            "This is our fault, not your geometry's or your request's.")
    marker = str(f.get("review_marker") or "").strip()
    if marker:
        # the inconclusive review SURVIVES the downgrade instead of replacing it: it is still
        # true that no verdict was reached, and it is still not why the run failed
        what += (" Our final review of it did not finish either "
                 f"({review_stopped_reason(marker)}), so no review verdict was reached on this "
                 "mesh - but that is not what failed this run.")
    return what, ("Running it again rebuilds the whole mesh and ends at the same storing step, "
                  "which has just failed on our side, so it is not worth starting until we have "
                  "fixed that. Tell me here if you want it re-run once it is.")


#: Said after a verdict the builder carried from its last attempt when it stopped without building
#: again (agents/builder/attempt.carry_last_verdict): why there was no further attempt.
_STOPPED_WORDS = {
    "time_spent": "The run's time was used up after that, so it was not tried again.",
    "no_progress": "It failed the same way twice in a row, so it was not tried again.",
}


#: The causes whose recorded account ASSERTS THAT NO MESH EXISTS. Their `what` half is true of
#: the run it was written for and false beside a stored mesh, so a message whose subject is a
#: delivered mesh must not repeat it: NOT_BUILT opens "No mesh was built:" and
#: GEOMETRY_REJECTED ends "Fix the geometry and upload it again." Measured over all 16 causes,
#: these are the only two. DELIVERY_FAILED also says "nothing was delivered" and is deliberately
#: NOT here: the renderer tells that one again in its own words, in the past tense it earned.
#:
#: This lives beside the causes rather than in the renderer because it is a fact about what the
#: SENTENCE SAYS, so it has to move when the sentence does. A test sweeps every cause's text
#: and fails if this set and the prose ever disagree, which is what stops a seventeenth cause
#: being added with a denial in it and nobody noticing.
ACCOUNTS_DENY_A_MESH = frozenset({
    FailureCause.NOT_BUILT,
    FailureCause.GEOMETRY_REJECTED,
})


def describe(cause: object, facts: Mapping | None = None, *,
             engine: str = "") -> tuple[str, str]:
    """(what failed, what the user can do next) - each one or two plain sentences. An unknown
    cause returns two empty strings, and the caller keeps its generic headline."""
    what, nxt = _describe(cause, facts, engine=engine)
    f: Mapping = facts if isinstance(facts, Mapping) else {}
    said = _STOPPED_WORDS.get(str(f.get("builder_stopped") or ""))
    if what and said and f.get("carried_from_attempt") is not None:
        what = f"{what} {said}"
    return what, nxt


def _describe(cause: object, facts: Mapping | None = None, *,
              engine: str = "") -> tuple[str, str]:
    c = as_cause(cause)
    f: Mapping = facts if isinstance(facts, Mapping) else {}
    if c is None:
        return "", ""
    if c is FailureCause.CONTRACT_MISMATCH:
        return _contract(f)
    if c is FailureCause.PATCH_NOT_CAPTURED:
        patches = [str(p) for p in (f.get("patches") or [])]
        detail = clean_reason(f.get("detail"))
        what = (f"The mesher lost the boundary {_names(patches)}: it came out with no faces, "
                "usually because it is smaller than the cells around it."
                if patches else
                (f"A boundary did not come out of the mesher: {detail}." if detail else
                 "A boundary you declared came out of the mesher with no faces."))
        return what, (f"You can run it again ({_RUN_AGAIN}), or ask for finer cells near that "
                      "boundary.")
    if c is FailureCause.BOUNDARY_TYPE:
        bits = [f"'{m.get('name')}' came out as type '{m.get('got')}', but a {m.get('declared')} "
                f"boundary must be type '{m.get('want')}'"
                for m in (f.get("mistyped") or []) if isinstance(m, Mapping)]
        what = (_cap("; ".join(bits)) if bits else
                "A boundary came out with the wrong type for the solver")
        return (what + ". This is our mistake, not your geometry's.",
                f"You can run it again ({_RUN_AGAIN}); if it happens again, we will fix it on "
                "our side.")
    if c is FailureCause.MESH_QUALITY:
        return _quality(f)
    if c is FailureCause.UNDER_RESOLVED:
        x, n = _as_number(f.get("cells_across")), f.get("needed")
        if f.get("scope") == "main":
            # the side passages the flow can go round were set aside; the main way itself fell short
            what = ("The mesh is too coarse in the passages the flow must go through"
                    + (f": about {_num(x)} cells across them at the narrowest, and they "
                       f"need at least {_num(n)}" if x is not None and n is not None else "")
                    + ".")
        else:
            what = ("The mesh is too coarse where the passage is narrowest"
                    + (f": about {_num(x)} cells across it, and it needs at least {_num(n)}"
                       if x is not None and n is not None else "") + ".")
        if rebuild_over_limit(f):
            rebuild = _as_number(f.get("rebuild_cells")) or 0.0
            allowed = _as_number(f.get("cell_limit")) or 0.0
            what += (f" A mesh fine enough would need at least about {rebuild / 1e6:.2g} million "
                     f"cells, more than the {allowed / 1e6:.2g} million one job may build.")
            return what, ("You can try another mesher, or mesh a smaller part of the geometry "
                          "where the passage is narrowest.")
        return what, f"You can run it again ({_RUN_AGAIN}), or ask for a finer mesh."
    if c is FailureCause.CELL_BUDGET:
        cells, limit = f.get("cells"), f.get("limit")
        what = ("The mesh came out too big for one job"
                + (f": {_num(int(cells))} cells, over the {_num(int(limit))}-cell limit"
                   if isinstance(cells, (int, float)) and isinstance(limit, (int, float))
                   else "") + ".")
        # ONLY A RUNG BELOW THE ONE IN FORCE. Measured on the first run of the real cold plate
        # through the product, 9 December: this said "'standard' instead of 'max'" to a run that
        # WAS standard, so the only action offered changed nothing and the sentence read as though
        # the customer had asked for 'max'. The rung names come from the engine, which owns its
        # own ladder - this layer cannot import one - and with none the advice stays general
        # rather than naming a setting that may not exist.
        now, down = str(f.get("fidelity") or ""), str(f.get("coarser_fidelity") or "")
        if now and down:
            return what, (f"You can run it again ({_RUN_AGAIN}), or ask for less detail: "
                          f"'{down}' instead of '{now}'.")
        if now:
            return what, (f"You can run it again ({_RUN_AGAIN}). It already ran at the least "
                          f"detail we offer ('{now}'), so there is nothing to turn down: a part "
                          "this size needs more memory than one job is given.")
        return what, f"You can run it again ({_RUN_AGAIN}), or ask for less detail."
    if c is FailureCause.DOMAIN_EXTENT:
        return _domain(f)
    if c is FailureCause.NOT_SOLVABLE:
        return ("A trial solve on the mesh did not converge, so a flow solver would not run on "
                "it.", f"You can run it again: {_RUN_AGAIN}.")
    if c is FailureCause.REGION_SPLIT:
        return ("The parts of the assembly did not come out as separate meshes that meet "
                "cleanly.",
                f"You can run it again ({_RUN_AGAIN}); if it repeats, check that the solids in "
                "the file actually touch where they should.")
    if c is FailureCause.ENGINE_CRASHED:
        who = f" ({f.get('engine') or engine})" if (f.get("engine") or engine) else ""
        return (f"The mesher{who} stopped before it finished writing the mesh, so there was no "
                "complete mesh to check. This is usually on our side, not your geometry's.",
                f"You can run it again: {_RUN_AGAIN}.")
    if c is FailureCause.NOT_BUILT:
        who = str(f.get("engine") or engine or "The engine")
        reason = clean_reason(f.get("reason"))
        if f.get("setup") and reason:
            # the APPROVED SETUP is what the engine cannot build (a symmetry plane with no cut
            # face to sit on, a floor along the flow) - never "your file", which is sound
            return (f"No mesh was built: {who} cannot build the setup you approved. {reason}. "
                    "No mesher was started, and your geometry was not the problem.",
                    "Running it again would stop the same way. Tell me what to change in this "
                    "chat - the boundaries or the engine.")
        if f.get("our_input") and reason:
            # A FILE OF OURS, NOT THEIRS. The engines cut their own input out of the customer's CAD
            # - `bodyfit` writes `fluid.stl` into the attempt's own workspace - and when a reader
            # cannot read THAT back, nothing about the upload has been judged. Measured on bodyfit,
            # 16 Dec 2026: a zero-triangle extraction came back to the customer as "the problem is
            # in the geometry file, not our systems: /tmp/<our workspace>/constant/triSurface/
            # fluid.stl carries no triangles. Fix the geometry and upload it again", with the retry
            # suppressed - a temp path of ours, a fix to a file that is not at fault, and no second
            # attempt. The default wording below is wrong here for the same reason `priced_out`'s
            # is: it says "from your file".
            #
            # AND THE RETRY IS THE POINT. This is the one NOT_BUILT arm that is NOT deterministic:
            # the extraction runs again from the CAD, so a write that ran short can come good.
            return (f"No mesh was built: {who} could not read back a file it writes for itself out "
                    f"of your CAD ({reason}), so no mesher was started. That file is ours and your "
                    "geometry has not been judged - nothing about it needs changing.",
                    f"You can run it again ({_RUN_AGAIN}): a second attempt rebuilds that file from "
                    "scratch. If it fails the same way, the fault is on our side and we will fix "
                    "it there.")
        if f.get("geometry_refusal") and reason:
            # THE SHAPE, NOT A LIMIT. The engine read the part, found something no mesh of it
            # could fix, and stopped before any mesher started. The priced-out wording below is
            # false in every clause here - it was not priced, it is not a limit of ours, and a
            # coarser mesh cannot help - and it reached a real customer that way on job ca246a07
            # (2026-11-13), where the part's inlet and outlet were half a millimetre of metal
            # apart. The reason itself carries the measurement and what to change.
            #
            # AND THE "WHAT NEXT" FOLLOWS THE REFUSAL, because one sentence cannot serve both
            # shapes of it. "Change the file so it is one connected passage" is right for a
            # SEVERED coolant, whose two ends are real and do not meet - and it is the wrong lever
            # for a SEALED port, where one of the ends is not an end and the customer can move the
            # role at intake without touching the CAD. The engines split those into their own
            # markers for exactly that reason (cfmesh_conjugate/driver: SEVERED_COOLANT against
            # SEALED_PORT) and the sentence had still been sending both customers after the same
            # file change. An absent key keeps the connected-passage wording, so nothing that does
            # not set it changes.
            nxt = ("Running it again would stop the same way, and so would a coarser mesh or "
                   "another engine: this one is about the shape. ")
            if str(f.get("geometry_fix") or "") == "roles":
                nxt += ("Tell me here which openings should carry the inlet and the outlet - the "
                        "reason above names the ones that are open - or open the metal ahead of "
                        "the one that is capped, and we will run it again.")
            else:
                nxt += ("Change the file so it is one connected passage, or tell me here if the "
                        "openings should have different roles, and we will run it again.")
            return (f"No mesh was built: {who} read your part and stopped before any mesher "
                    f"started. {_cap(reason)}. Nothing was spent on a mesh.", nxt)
        if f.get("priced_out") and reason:
            # NEITHER THE FILE NOR THE APPROVED SETUP. The part is sound, what the user approved is
            # sound, and the engine priced the mesh it would have to build against a limit of OURS
            # and declined. The sentence below this one says "could not prepare its input from your
            # file", which sends a customer to hunt for a fault in a file that has none - measured
            # on the first real cold plate, where the file was perfect and the limit was a 32-bit
            # label in our own build of OpenFOAM. The driver's own comment sets this standard:
            # "the reason names the setting rather than blaming the part".
            return (f"No mesh was built: {who} priced the mesh this part would need and declined "
                    f"it before starting. {_cap(reason)}. Your file is sound and so is the setup you "
                    "approved - this is a limit on our side, and no mesher was started, so no "
                    "time was spent on a mesh.",
                    "Running it again would stop the same way. Tell me if a coarser mesh would "
                    "do, or ask about the other engines - or say so and we will look at raising "
                    "the limit for a part like this.")
        what = (f"No mesh was built: {who} could not prepare its input from your file ({reason}), "
                "so no mesher was started." if reason else
                f"No mesh was built: {who} stopped while preparing the mesh, before the mesher "
                "started, so there was nothing to check. The notes above say what it stopped on.")
        if f.get("deterministic"):
            return (what, "Running it again would stop the same way. Tell me what to change in "
                          "this chat - the file, the boundaries or the engine.")
        return what, f"You can run it again ({_RUN_AGAIN}), or tell me what to change first."
    if c is FailureCause.ENGINE_TIMED_OUT:
        who = f" ({f.get('engine') or engine})" if (f.get("engine") or engine) else ""
        return (f"The mesher{who} ran out of time: its run did not finish within the time one "
                "run may take, so no complete mesh came back.",
                f"Ask for less detail (for example 'standard' instead of 'max') and {_RUN_AGAIN}.")
    if c is FailureCause.RUN_INFRASTRUCTURE:
        big = f.get("too_big_for_worker")
        if isinstance(big, Mapping):
            need = _as_number(big.get("need_bytes")) or 0.0
            free = _as_number(big.get("free_bytes")) or 0.0
            return (f"The mesh was built and is valid, but it is too big for the computer that collects it: "
                    f"bringing it back needs about {need / 1e9:.0f} GB of disk and that worker had "
                    f"{free / 1e9:.0f} GB free. Nothing about your part was wrong, and the mesh is kept.",
                    f"You can run it again ({_RUN_AGAIN}) to collect it on a worker with room. If it happens "
                    "again, tell us: the workers need a bigger disk for meshes this size.")
        trip = f.get("guard_trip")
        if isinstance(trip, Mapping):
            # THE MESHER'S TIME GUARD, said as what it is (dev-areen 24 Oct: a 114-part boiler read
            # "the service failed to take the job or to return its result" after its mesher simply
            # ran out of time): the mesher was working, and our time estimate for it was short
            amount = _as_number(trip.get("amount"))
            size = f" (about {amount / 1e6:.1f} million elements)" if amount else ""
            raw_seen = trip.get("watchdog")
            seen: Mapping = raw_seen if isinstance(raw_seen, Mapping) else {}
            if trip.get("stalled"):
                # THE STALL WATCH stopped it (PLAN-fea-13): said as that, with the quiet it saw - never as
                # a time limit the mesher was not given
                quiet = (_as_number(seen.get("silence_at_stop_s")) or _as_number(trip.get("stall_window_s"))
                         or 0.0)
                ran = _as_number(seen.get("seconds")) or 0.0
                # quiet means ALL of it: no output, no new step and no CPU in use (sandbox/liveness)
                return (f"The mesher stopped making progress while building the mesh{size}: no new output "
                        f"and no CPU work for {quiet / 60:.0f} minutes after {ran / 60:.0f} minutes of work, so it was stopped and "
                        "no mesh came back. Nothing about your part was found wrong. That is ours to look into.",
                        f"You can run it again ({_RUN_AGAIN}); if it stops the same way, tell us.")
            # THE HARD LIMIT: the trip record carries it as ceiling_s (engines/fea_driver.planned_work, #295);
            # guard_s is the name records written before #295 used. Read both - a missing one is not 0
            guard = _as_number(trip.get("ceiling_s")) or _as_number(trip.get("guard_s"))
            limit = f"its time limit of {guard / 60:.0f} minutes" if guard else "its time limit"
            return (f"The mesher was still building the mesh{size} when {limit} ran out, so no mesh came "
                    "back. It was not stuck and nothing is wrong with your part: it takes longer to mesh than "
                    "we planned for. That is ours to fix.",
                    f"You can run it again ({_RUN_AGAIN}); if it stops the same way, tell us - meshes like this "
                    "need a longer time limit on our side.")
        unrun = f.get("not_run")
        if isinstance(unrun, Mapping):
            # RUN-4: OUR SIDE NEVER RAN THE MESHER (engines/fea_driver.not_run): its machine could not be
            # started or its result never came back - said as that, never as the part's geometry (job
            # bf863215, 26 Oct: a refused permission on the big-machine route was told as "two faces lie
            # on top of each other... thicken that detail in your CAD")
            kind = not_run_kind(unrun.get("error"))
            where = ("the larger machine this mesh needs" if unrun.get("where") == "gce"
                     else "the service that runs the mesher")
            if kind == "uncollected":
                return ("The mesher ran, but its result could not be brought back from the machine that ran it, "
                        "so there was no mesh to check. That is our failure, not your geometry's.",
                        f"You can run it again with nothing changed: {_RUN_AGAIN}.")
            why = {"permission": " (it was refused permission)",
                   "capacity": " (no machine of that size was free, or our quota for them was used up)",
                   "never_heard": " (it was started but never began: it did not boot, or could not load the mesher)",
                   "gone": " (the machine stopped answering part way through)",
                   }.get(kind, "")
            return (f"No mesh was built: {where} could not be started on our side{why}, so the mesher never ran. "
                    "Nothing about your part was found wrong. That is our failure, not your geometry's.",
                    (f"You can run it again with nothing changed once we have fixed it: {_RUN_AGAIN}."
                     if kind == "permission" else
                     f"You can run it again with nothing changed: {_RUN_AGAIN}; if it stops the same way, tell us."))
        if f.get("result_uncollected"):
            # the mesher RAN: the return trip failed. A result too large to bring back fails the
            # same way, so the second remedy is said too
            return ("The mesher ran, but its result could not be brought back from the service "
                    "that runs it, so there was no mesh to check. That is our failure, not your "
                    "geometry's.",
                    f"You can run it again ({_RUN_AGAIN}). If it happens again, ask for less "
                    "detail - a very large mesh can be too big to bring back.")
        if f.get("run_record_unknown"):
            # pipeline/executor._no_mesh_cause: no record of a mesher run in this attempt (it was
            # resumed on another worker) - so no crash is claimed
            return ("No complete mesh came back from this attempt, and the worker that checked it "
                    "has no record of its mesher run (the run moved to another worker part way), so "
                    "nothing is known to have gone wrong with the mesher or your geometry. That is "
                    "on our side.",
                    f"You can run it again with nothing changed: {_RUN_AGAIN}.")
        if f.get("time_spent_before_meshing"):
            # agents/builder/attempt.carry_last_verdict with nothing to carry: the run's time ran out
            # before this attempt started a mesher - never a mesher that crashed
            return ("No mesh was built: the run used up its time before a mesher could start, so "
                    "there was nothing to check. Nothing about your part was found wrong - that is "
                    "ours to look into.",
                    f"You can run it again with nothing changed: {_RUN_AGAIN}.")
        if f.get("stage") == "staging":
            # agents/builder/attempt._record_staging_failure(ours=True): no mesher was started
            who = str(f.get("engine") or engine or "The engine")
            reason = clean_reason(f.get("reason"))
            return (f"No mesh was built: preparing {who}'s input failed on our side"
                    f"{f' ({reason})' if reason else ''}, so no mesher was started. That is our "
                    "failure, not your geometry's.",
                    f"You can run it again with nothing changed: {_RUN_AGAIN}.")
        return ("The mesh run did not complete on our side: the service that runs the mesher "
                "failed to take the job or to return its result. That is our failure, not your "
                "geometry's or your settings'.",
                f"You can run it again with nothing changed: {_RUN_AGAIN}.")
    if c is FailureCause.REVIEW_INCOMPLETE:
        return _review(f)
    if c is FailureCause.DELIVERY_FAILED:
        return _delivery(f)
    if c is FailureCause.GEOMETRY_REJECTED:
        # ONE sentence for a refused input, and errors.py owns it (FailureClass.DOMAIN_REJECTED,
        # the class the input_rejected category renders): lead, the reason, the next step.
        from meshpipeline.errors import FailureClass, user_message_for
        return (user_message_for(FailureClass.DOMAIN_REJECTED,
                                 reason=clean_reason(f.get("reason"))), "")
    return "", ""


__all__ = ["not_run_kind", "RETRY_SKIPPED_NOTE", "SEAM_CAUSES", "STOP_CLASS_WORDS", "FailureCause", "StopClass",
           "as_cause", "clean_reason", "describe", "rebuild_over_limit", "retry_can_help",
           "review_stopped_reason", "stop_class_of"]
