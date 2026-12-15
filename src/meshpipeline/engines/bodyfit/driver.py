# Responsibility: Build a body-fitted mesh for one Builder attempt with no model in the loop: stage the part, read the coolant, compose the plan, run the mesher, report the outcome.
# Boundaries: deterministic. It authors nothing a model could get wrong, and it publishes nothing itself - what the user reads comes through finalize's output and the manifest.
# Collaborates with: agents/builder/invoke.py (calls drive through spec.build_driver), engines/bodyfit/geometry.py and runner.py.
"""One attempt, start to finish, with every number read off the part.

THE ORDER MATTERS AND EACH STEP CAN REFUSE.

  1. find the CAD. The coolant is the space INSIDE the part, so there has to be a solid to cut it
     out of; `input.stl` is a preview of the outside skin and the coolant is not in it.
  2. cut the coolant out, measured: its volume, how many connected passages it is, its narrowest
     width and its scale split. Nothing here is declared by the user.
  3. compose the plan (`geometry.compose`), which is where the across axis, the depth axis, the
     along pitch and the depth bands are read off the surface. A part whose own geometry does not
     say which way its passages run is REFUSED here rather than meshed across their length.
  4. price it against the machine (`preflight.check_plan`). Under about 6.5 cells across a passage
     the snap stops working - measured, at 3.23 across the run reported `Finished meshing with 25
     illegal faces` AND EXITED 0 - so a plan that coarse is refused instead of run.
  5. run the chain where OpenFOAM is, off the WALL of the machine it is on rather than a guessed
     time limit (`contracts/native_time.run_off_the_wall`).

A RETRY A REVIEW ASKED FOR IS MESHED FINER. The build is deterministic, so the same inputs rebuild
exactly the mesh the review just rejected. This route's lever is the across-channel count, which is
the number the whole plan is sized from.
"""
from __future__ import annotations

import asyncio
import logging
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from meshpipeline.engines.bodyfit import plan as PLAN

if TYPE_CHECKING:
    from meshpipeline.agents.builder.driver_run import BuilderDriverRun
    from meshpipeline.contracts.event_stream import ExecutionEventPublisher

logger = logging.getLogger(__name__)

#: Failure markers this driver ends an attempt with (the run record carries them).
NO_SOURCE = "bodyfit_source_missing"
NO_COOLANT = "bodyfit_no_coolant"
GEOMETRY_UNREADABLE = "bodyfit_geometry_unreadable"
PLAN_REFUSED = "bodyfit_plan_refused"
BUILD_FAILED = "bodyfit_build_failed"

#: The coolant surface, under the name `dicts` and `native.stages` expect beside the case.
FLUID_STL = "fluid.stl"
DOMAIN_STL = "domain.stl"
SURFACE_DIR = "constant/triSurface"

#: How many cells across the channel each mesh fidelity asks for, and the ladder a review-caused
#: retry climbs.
#:
#: EVERY RUNG IS A PLAN CONSTANT AND NOT A NUMBER TYPED HERE, and that is the whole point of the
#: table. `gates.ACROSS_FLOOR` refuses a DELIVERED mesh under 12 cells across, so a fidelity that
#: asked for fewer would build for hours and then be refused by this engine's own gate for doing
#: exactly what it was told - which is the failure this route has already paid for twice, once on
#: a cell budget and once on a patch name. The rungs are therefore the floor, the target and the
#: ceiling the plan module itself declares. `plan.SNAP_FLOOR_CELLS_ACROSS` (6.5) is lower still
#: and is NOT a rung: it is where the snap stops working at all, measured, and nothing should be
#: asked for between it and the gate's floor.
FIDELITY_ACROSS: dict[str, int] = {"draft": int(PLAN.FLOOR_CELLS_ACROSS),
                                   "standard": int(PLAN.TARGET_CELLS_ACROSS),
                                   "max": int(PLAN.CEILING_CELLS_ACROSS)}
FIDELITY_ORDER: tuple[str, ...] = ("draft", "standard", "max")
DEFAULT_FIDELITY = "standard"


def _finer(fidelity: str) -> str:
    """The next fidelity up, or "" when there is none left to climb to."""
    try:
        i = FIDELITY_ORDER.index(fidelity)
    except ValueError:
        return DEFAULT_FIDELITY
    return FIDELITY_ORDER[i + 1] if i + 1 < len(FIDELITY_ORDER) else ""


def _coarser(fidelity: str) -> str:
    """The next fidelity DOWN, or "" when there is none left to give up.

    `_finer` has always existed, for a review that asks for more. Nothing could say what there was
    less of, which is why a size refusal could only offer a rung by name and offered the wrong
    one.
    """
    try:
        i = FIDELITY_ORDER.index(fidelity or DEFAULT_FIDELITY)
    except ValueError:
        return ""
    return FIDELITY_ORDER[i - 1] if i > 0 else ""


def cells_across_for(fidelity: str) -> int:
    return FIDELITY_ACROSS.get(fidelity or DEFAULT_FIDELITY, FIDELITY_ACROSS[DEFAULT_FIDELITY])


def available_bytes(workspace) -> float:
    """The memory the plan is priced against: what one run may use of the machine THIS JOB got.

    NOT THIS PROCESS'S MEMORY. The plan composes on whatever host the builder runs on and the mesh
    is built somewhere else, so pricing against the composer's RAM prices the wrong machine in both
    directions: it admits a plan a 32 GiB Cloud Run job would be killed for, and it refuses one a
    961 GiB VM would hold. `contracts/mesh_machine` is the record of which machine the job was
    given, and `usable_gib` is its own answer for what a run may use of it - the OS, the container
    runtime and the runner keep the rest, which is a 10% share this module does not get to restate.

    No record means Cloud Run, which is what `usable_gib(None)` already answers.
    """
    from meshpipeline.contracts import mesh_machine as MM

    decision = MM.read(workspace) or {}
    machine = MM._by_name(str(decision.get("machine") or "")) if decision else None
    return float(MM.usable_gib(machine)) * (1024.0 ** 3)


def _refuse_geometry(workspace, why: str) -> None:
    """Write the refusal record the executor reads, so a geometry the route cannot read is
    reported as that and not as a mesher that crashed.

    `ladder_exhausted` RIDES WITH IT, and it has to. This is a statement about the FILE: the same
    part read again says the same thing, so a second attempt earns the identical refusal and there
    is no rung left to climb. Without it `retry_can_help` keeps the run retrying a measurement that
    cannot change.
    """
    from meshpipeline.contracts.failure_cause import FailureCause
    from meshpipeline.engines.preflight import PreflightRefusal

    PreflightRefusal(
        gate="bodyfit_geometry", cause=FailureCause.GEOMETRY_REJECTED.value,
        builder_text=f"[BODYFIT_GEOMETRY] {why}",
        facts={"reason": why, "deterministic": True, "ladder_exhausted": True},
    ).write(workspace)


async def drive(workspace, state, *, job_id: str, publish: ExecutionEventPublisher,
                run: BuilderDriverRun, source_path: str = ""):
    from meshpipeline.agents.builder.driver_run import (
        STOP_IDENTICAL_RERUN,
        STOP_REVIEWED_CASE_REPEATS,
        review_caused_retry,
    )
    from meshpipeline.cad.fluid_volume import surface_bounded
    from meshpipeline.contracts.mesh_execution import (
        note_native_pass,
        note_native_payload,
        refused_identical_rerun,
    )
    from meshpipeline.contracts.native_time import run_off_the_wall
    from meshpipeline.engines.bodyfit import geometry as GEO
    from meshpipeline.engines.bodyfit import preflight as PF
    from meshpipeline.engines.bodyfit import runner as R
    # THE CAD STAGING IS A PEER AND IS NOT CLONED. `find_source`, `cad_scale` and `skin_bounds`
    # answer "which uploaded file is the part", "what makes its coordinates metres" and "how big
    # is its skin" - none of which has anything to do with how the part is then meshed, which is
    # why they sit at `engines/cad_staging.py` beside the bundles instead of inside the cut-cell
    # one. `cad_scale` in particular is load-bearing and easy to get wrong: OpenCASCADE hands back
    # millimetres whatever the file declared, and a route that forgot it asked for micron cells
    # across a 170 mm plate and burned 250 of 251 GiB before being killed.
    from meshpipeline.engines.cad_staging import cad_scale, find_source, skin_bounds

    ws = Path(workspace)
    src = find_source(ws, source_path)
    if src is None:
        logger.warning("bodyfit: no CAD solid beside %s - job_id=%s", source_path, job_id)
        await run.fence("deliver builder outcome")
        return False, NO_SOURCE, run.outcome(produced_deliverable=False, exhausted=True,
                                             failure_marker=NO_SOURCE)

    sdir = ws / SURFACE_DIR
    sdir.mkdir(parents=True, exist_ok=True)
    fluid_stl = sdir / FLUID_STL
    rec = await asyncio.to_thread(surface_bounded, src, fluid_stl, scale=cad_scale(src),
                                  kind="cad", domain_path=sdir / DOMAIN_STL,
                                  domain_patch="domain_box")
    if not rec:
        logger.warning("bodyfit: no coolant found in %s - job_id=%s", src.name, job_id)
        await run.fence("deliver builder outcome")
        return False, NO_COOLANT, run.outcome(produced_deliverable=False, exhausted=True,
                                              failure_marker=NO_COOLANT)

    fidelity = str(state.get("effective_mesh_fidelity", "") or "") or DEFAULT_FIDELITY
    if review_caused_retry(state):
        fidelity = _finer(fidelity)
        if not fidelity:
            await run.fence("deliver builder outcome")
            return False, STOP_REVIEWED_CASE_REPEATS, run.outcome(
                produced_deliverable=False, failure_marker=STOP_REVIEWED_CASE_REPEATS)

    try:
        composed = await asyncio.to_thread(
            GEO.compose, rec, fluid_stl,
            cells_across=cells_across_for(fidelity),
            skin_bounds=skin_bounds(ws))
    except GEO.GeometryUnreadable as exc:
        # THE PART'S OWN GEOMETRY DID NOT SAY WHICH WAY ITS PASSAGES RUN. Refused here, before any
        # mesher starts, with the measurement that disagreed in the message - see geometry.py's
        # header for the two readings and why a guess is worse than a refusal.
        logger.warning("bodyfit: %s - job_id=%s", exc, job_id)
        _refuse_geometry(ws, str(exc))
        await run.fence("deliver builder outcome")
        return False, GEOMETRY_UNREADABLE, run.outcome(
            produced_deliverable=False, exhausted=True, failure_marker=GEOMETRY_UNREADABLE)

    # WHERE IT RUNS (RUN-1, contracts/mesh_machine): a bigger machine replaces shrinking a mesh
    # to fit. `available_bytes` above READS this decision and nothing was writing one for this
    # engine, so every body-fitted plan was priced against the Cloud Run job's 28.8 GiB share.
    # Measured on the first run of the real cold plate through the product: 69,704,256 cells,
    # "needs about 140.3 GB ... against 30.9 GB available" - the plan was the right answer and the
    # machine was the wrong question. The decision travels in the workspace and the executor reads
    # it at dispatch; this runs in the pre-flight, which is before that.
    from meshpipeline.contracts import mesh_machine as MM

    machine = MM.choose(
        process_gib=composed.plan.peak_bytes() * PLAN.MEMORY_MARGIN / (1024.0 ** 3),
        workspace_gib=composed.plan.total_cells() * PLAN.WRITTEN_BYTES_PER_CELL / (1024.0 ** 3),
        why=f"body-fitted plan at {cells_across_for(fidelity)} cells across the passage")
    MM.write(ws, machine)
    if machine.get("where") == "gce":
        logger.info("bodyfit: %s - job_id=%s", machine.get("words"), job_id)

    refusal = PF.check_plan(composed.plan, passage_m=composed.across_passage_m,
                            available_bytes=available_bytes(ws), workspace=ws,
                            fidelity=fidelity, coarser_fidelity=_coarser(fidelity))
    if refusal is not None:
        logger.warning("bodyfit: the plan was refused before meshing - %s - job_id=%s",
                       refusal.facts.get("reason"), job_id)
        await run.fence("deliver builder outcome")
        return False, PLAN_REFUSED, run.outcome(produced_deliverable=False, exhausted=True,
                                                failure_marker=PLAN_REFUSED)

    payload = R.plan_to_dict(composed)
    # WHICH SURFACE CARRIES WHICH ZONE, and which material is the one that CONTAINS the others and
    # is therefore made by complement. The coolant is zoned from its own surface; the metal is
    # never a zoned surface, because a surface that contains another cannot carry its own zone -
    # two nested closed surfaces each claiming `cellZoneInside inside` make every cell of the inner
    # one a member of both, and OpenFOAM floods `already marked as being in zone` once per cell.
    payload["zoned"] = [[FLUID_STL, R.FLUID_REGION]]
    payload["solid_zone"] = R.SOLID_REGION
    # NOT A LITERAL FALSE ANY MORE. It was one, under a note in `native.stages` calling the value
    # "a measured necessity", and that note was wrong: the hexRef8 abort it cited happens because
    # `refineMesh` left transition cells, and `refineMesh` only runs because castellation is off.
    # Measured on the real customer surface 14 Dec 2026 - castellation with no ladder does not
    # abort, and it is the only recipe on this route that has ever moved a wall point off an axis.
    # The value now comes from the plan, which is the only thing that knows whether it has a ladder.
    payload["castellate"] = composed.plan.castellated
    payload["fidelity"] = fidelity
    # NO LAYER PASS IS ASKED FOR, AND THAT IS A DECISION WITH A MEASUREMENT BEHIND IT rather than
    # a key nobody set. `runner` reads `layers` off this payload and the layers gate answers N/A
    # when it is zero, so the absence used to be indistinguishable from an oversight - and it was
    # read as one.
    #
    # What a layer pass buys here was measured and came back far smaller than it was claimed to
    # be: the research sweep's "6 points of Nusselt" was refuted at 1.27. What it costs is real -
    # it is a second serial snappyHexMesh pass per zone, post-split (it cannot run in the snap
    # pass: one patch and empty faceZones), on a route whose build already does not fit in one
    # job. So this path does not request one. The stages, the reader and the gate all work and
    # are exercised; set this key to turn them on for a run that wants them.
    payload["layers"] = 0
    payload["layer_zones"] = []
    R.write_plan(ws, payload)
    run.note_authoring()
    note_native_pass(ws, 1)
    note_native_payload(ws, [R.PLAN_NAME, f"{SURFACE_DIR}/{FLUID_STL}"])

    logger.info("bodyfit: %s cells planned, %.2f cells across a %.4f um passage, cell "
                "(%.4f, %.4f, %.4f) um, axes across=%s depth=%s along=%s - job_id=%s",
                format(composed.plan.total_cells(), ","),
                composed.facts.get("cells_across") or 0.0,
                composed.across_passage_m * 1e6,
                *[v * 1e6 for v in composed.plan.delivered_m],
                *composed.axis_names, job_id)

    await run.fence("start native mesh")
    from meshpipeline.engines.runtime import get_engine
    engine = get_engine("bodyfit")
    result = await asyncio.to_thread(
        run_off_the_wall, ws, lambda cap: engine.run_cartesian_mesh(ws, timeout=cap),
        engine="bodyfit", job_id=job_id)
    await run.fence("accept native mesh output")
    if refused_identical_rerun(result):
        logger.error("bodyfit: %s", result.get("guidance")
                     or "an earlier attempt of this run already ran this exact case")
        run.note_native_run(produced_usable_mesh=False)
        await run.fence("deliver builder outcome")
        return False, STOP_IDENTICAL_RERUN, run.outcome(
            produced_deliverable=False, failure_marker=STOP_IDENTICAL_RERUN)
    ok = result.get("rc") == 0
    run.note_native_run(produced_usable_mesh=ok)
    if not ok:
        logger.warning("bodyfit: the mesher failed - job_id=%s rc=%s: %s", job_id,
                       result.get("rc"),
                       str(result.get("log_tail") or "").strip().splitlines()[-1:] or "")
    await run.fence("deliver builder outcome")
    outcome = run.outcome(produced_deliverable=ok, exhausted=not ok,
                          failure_marker="" if ok else BUILD_FAILED)
    return outcome.produced_deliverable, (outcome.terminal_value or BUILD_FAILED), outcome


__all__ = ["BUILD_FAILED", "DEFAULT_FIDELITY", "FIDELITY_ACROSS", "FIDELITY_ORDER",
           "GEOMETRY_UNREADABLE", "NO_COOLANT", "NO_SOURCE", "PLAN_REFUSED",
           "available_bytes", "cells_across_for", "drive"]
