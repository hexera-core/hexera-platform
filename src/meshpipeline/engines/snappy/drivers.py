# Responsibility: Emit snappyHexMesh dictionaries from a declarative specification.
# Boundaries: the deterministic renderer: declared values become engine syntax the model never writes itself.
from __future__ import annotations

import logging
import math
from pathlib import Path
from typing import TYPE_CHECKING

import meshpipeline.engines.snappy.settings as scfg
import meshpipeline.settings.policy as polcfg
from meshpipeline.engines.cell_need import RULE_FIT as _CN_RULE_FIT
from meshpipeline.engines.cell_need import TIME_WORDS as _CN_TIME_WORDS
from meshpipeline.engines.cell_need import job_limit as _job_limit
from meshpipeline.engines.cell_need import time_fit as _time_fit
from meshpipeline.engines.cfd_requirements import guarded as _guarded
from meshpipeline.engines.gap_sizing import LIMITED, OVER_LIMIT, accepted_fewer
from meshpipeline.engines.ground_contact import describe as describe_contact
from meshpipeline.engines.ground_plane import floor_of, ground_patch_name, up_word
from meshpipeline.engines.port_binding import BindError as _PortBindError
from meshpipeline.engines.preflight import PreflightRefusal, PreflightStop, check_domain
from meshpipeline.engines.wake_region import WakeRequest
from meshpipeline.engines.workspace_facts import contract_patches, read_purpose

logger = logging.getLogger(__name__)

# The Builder's terminal contract. Imported from the Builder envelope so the two
# strategies cannot drift into two spellings of "the Builder finished with a mesh".
from meshpipeline.agents.builder.driver_run import (
    STOP_REVIEWED_CASE_REPEATS,
    BuilderDriverRun,
    review_caused_retry,
)
from meshpipeline.contracts import execution_guard as _fence
from meshpipeline.contracts.event_stream import (
    EventStreamError,
    ExecutionEventPublisher,
    StaleExecutionPublish,
)
from meshpipeline.engines.snappy.judge import (
    _judge_snappy,
)

# PipelineState is the inter-node contract (defined in graph.py). Imported under
# TYPE_CHECKING only - annotations are strings here, so this adds typing/IDE support
# without a runtime import (which would cycle: graph imports these node modules).
if TYPE_CHECKING:
    from meshpipeline.contracts.pipeline_state import PipelineState





#: Where a pass's SOUND mesh waits while a later pass tries for a cleaner one (LAD-cfd-3).
_SOUND_KEEP = ".sound_pass_mesh"


#: What a pass's mesh is, on disk: the mesh, its measurement beside it (native.py writes it, and
#: finalize, the judge and solvability read it), and the volume export the reviewer slices.
_SOUND_ITEMS = ("constant/polyMesh", "mesh_quality.json", "VTK")


def _remove(p: Path) -> None:
    import shutil
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    else:
        p.unlink(missing_ok=True)


#: G7 (LAD-cfd-3 within an attempt): the measured score a kept pass is kept with
_SOUND_SCORE = "score.json"


def _pass_score(result: dict, q: dict, wall_faces: int) -> list:
    """A sound pass's measured standing, lower is better: the production rows it misses, then its wall layers'
    coverage (more is better), then its share of skewed faces. Two passes are compared on it (G7)."""
    from meshpipeline.engines.quality_criteria import evaluate
    from meshpipeline.engines.snappy.judge import _judge_measurements
    m = _judge_measurements(result or {}, q or {}, int(wall_faces or 0))
    m = {**m, "rc": 0, "timed_out": False}            # a kept pass is a finished mesh (TIME-tmp1)
    failing = sum(1 for r in evaluate("snappy", m) if r.get("gating") and r.get("passed") is False)
    return [int(failing), -float(m.get("layer_coverage") or 0.0), float(m.get("skew_fraction") or 0.0)]


def _kept_score(workspace: Path) -> list | None:
    import json as _json
    try:
        got = _json.loads((Path(workspace) / _SOUND_KEEP / _SOUND_SCORE).read_text())
    except (OSError, ValueError):
        return None
    return got if isinstance(got, list) else None


def _keep_sound_mesh(workspace: Path, score: list | None = None) -> bool:
    """Copy the pass's sound mesh aside (_SOUND_ITEMS), replacing an older one - unless the older one measured BETTER
    (G7: `score`, _pass_score; the newer on a tie). A later pass may try for a cleaner mesh (the skew share), and if it
    comes out broken or worse the better sound one is put back instead of the run failing. Never raises; False when
    nothing is kept."""
    import json as _json
    import shutil
    ws = Path(workspace)
    dst = ws / _SOUND_KEEP
    try:
        if not (ws / "constant" / "polyMesh" / "owner").exists():
            return _sound_kept(ws)
        old = _kept_score(ws)
        if score is not None and old is not None and _sound_kept(ws) and old < list(score):
            logger.info("snappy: the sound pass kept earlier measured better (%s against %s) - it stays kept (G7)",
                        old, score)
            return True
        _remove(dst)
        dst.mkdir()
        for k, rel in enumerate(_SOUND_ITEMS):
            src = ws / rel
            if src.is_dir():
                shutil.copytree(src, dst / str(k))
            elif src.exists():
                shutil.copy2(src, dst / str(k))
        if score is not None:
            (dst / _SOUND_SCORE).write_text(_json.dumps(list(score)))
        return True
    except OSError:
        logger.warning("snappy: the sound pass's mesh could not be kept aside", exc_info=True)
        _remove(dst)
        return False


def _restore_sound_mesh(workspace: Path) -> bool:
    """Put the kept sound mesh back as the case's mesh (and drop the later pass's measurement and
    export with it). False when none was kept."""
    ws = Path(workspace)
    kept = ws / _SOUND_KEEP
    if not (kept / "0" / "owner").exists():
        return False
    try:
        for k, rel in enumerate(_SOUND_ITEMS):
            _remove(ws / rel)
            if (kept / str(k)).exists():
                (kept / str(k)).rename(ws / rel)
        return True
    except OSError:
        logger.warning("snappy: the kept sound mesh could not be put back", exc_info=True)
        return False


def _sound_kept(workspace: Path) -> bool:
    """Whether an earlier pass's sound mesh is kept aside (_keep_sound_mesh)."""
    return (Path(workspace) / _SOUND_KEEP / "0" / "owner").exists()


def _drop_sound_mesh(workspace: Path) -> None:
    import shutil
    shutil.rmtree(Path(workspace) / _SOUND_KEEP, ignore_errors=True)


def _end_passes(workspace: Path, last_valid: bool, job_id: str, score: list | None = None) -> bool:
    """The passes ran out: the BEST sound mesh of the attempt (G7) - the last pass's when it is sound and measured no
    worse (`score`, _pass_score) than the one an earlier pass kept, else the kept one (LAD-cfd-3), else none. The
    "passes exhausted - submitting the best mesh" note that follows says it to the user."""
    if not last_valid and _restore_sound_mesh(workspace):
        last_valid = True
        logger.info("the last pass came out broken - the earlier sound mesh is put back "
                    "(LAD-cfd-3) - job_id=%s", job_id)
    elif last_valid and score is not None:
        old = _kept_score(workspace)
        if old is not None and _sound_kept(workspace) and old < list(score) and _restore_sound_mesh(workspace):
            logger.info("the last pass is sound but measured worse (%s) than an earlier one (%s) - the better one "
                        "is put back (G7) - job_id=%s", score, old, job_id)
    _drop_sound_mesh(workspace)
    return last_valid


def _prev_attempt_overshoot(workspace: Path) -> tuple[float, float] | None:
    """(budget_requested, cells_produced) from the SIBLING attempt this retry follows, else None.

    Both numbers are already durable - the plan memory records what was asked, the manifest what
    came out - so the overshoot ratio costs two file reads and no model call.
    """
    import json as _json
    import re as _re

    m = _re.fullmatch(r"attempt_(\d+)", workspace.name)
    if m is None or int(m.group(1)) < 2:
        return None
    prev = workspace.parent / f"attempt_{int(m.group(1)) - 1}"
    try:
        budget = _json.loads((prev / ".last_plan.json").read_text()).get("max_cells")
        actual = _json.loads((prev / "mesh_manifest.json").read_text()).get("cell_count")
    except Exception:  # noqa: BLE001 - absent files just mean nothing to correct from
        return None
    if not (budget and actual):
        return None
    return float(budget), float(actual)


def _sibling_plan_memories(workspace: Path):
    """Plans of earlier sibling attempts, newest first. Same durable memory the overshoot
    correction reads; retries live in fresh attempt_N workspaces, so cross-attempt knowledge
    only exists in these files."""
    import json as _json
    import re as _re

    m = _re.fullmatch(r"attempt_(\d+)", workspace.name)
    if m is None:
        return
    for n in range(int(m.group(1)) - 1, 0, -1):
        try:
            yield _json.loads((workspace.parent / f"attempt_{n}" / ".last_plan.json").read_text())
        # S112 asks for logging here. An absent file is the ORDINARY case - attempt_1 has no
        # siblings, and every attempt walks the whole range - so logging each miss would be
        # noise proportional to the retry count, describing nothing that went wrong.
        except Exception:  # noqa: BLE001,S112 - a missing or corrupt memory is just not a source
            continue


def _sibling_plan_memory(workspace: Path) -> dict | None:
    for prev in _sibling_plan_memories(workspace):
        return prev
    return None


#: The plan memory's record of the budget the plan asked for, beside the `max_cells` the render raised for its own
#: boxes (the near wake, the near-body box, the gap boxes): a retry inherits this one, and the render prices the
#: boxes in once more on it - never on top of a budget that already holds them.
_PLAN_MAX_CELLS = "_plan_max_cells"


def _say_layer_reuse(result, plan: dict, *, attempt: int, minutes: float, job_id) -> None:
    """CFDREQ-33 (engines/snapped_keep): which path the relative retry's snappyHexMesh ran, in the log and the why
    record."""
    ran = dict((result.get("layer_reuse") if isinstance(result, dict) else None) or plan)
    only = ran.get("path") == "layers_only"
    words = ("the relative retry added only the layers to the first attempt's snapped mesh" if only else
             f"the relative retry rebuilt the whole mesh: {ran.get('why') or 'no kept snapped mesh'}")
    logger.info("snappy pass %d (relative retry): %s - %.1f min (job_id=%s)", attempt, words, minutes, job_id)
    try:
        from meshpipeline.contracts import decision_record as _dr
        _dr.cite(str(job_id or ""), stage="snappy_layer_reuse", decided=str(ran.get("path")),
                 value=ran.get("from"), rule="CFDREQ-33", inputs={"pass": attempt}, words=words)
    except Exception:  # noqa: BLE001 - the why record never stops a mesh
        logger.debug("CFDREQ-33 reuse not cited", exc_info=True)


#: The refusal's tag when the mesh machine could not start snappyHexMesh's parallel run (parallel_stages.launch_failure)
LAUNCH_FAILED_TAG = "[MESH_LAUNCH_FAILED]"


async def _stop_on_launch_failure(workspace: Path, result, publish: ExecutionEventPublisher, *, attempt: int,
                                  job_id) -> bool:
    """THE MESHER NEVER STARTED (engines/snappy/native, `launch_failed`): the machine could not start the parallel
    run, so nothing about the plan was tried and no re-plan can change it. The passes stop on the first one, the
    reason told as ours (RUN_INFRASTRUCTURE) - never as a boundary the mesh lost. Job c06bb745 (27 Nov) re-planned
    an unstarted run nine times over 34 minutes and ended on "the wall came out with no faces". True when it
    stopped them."""
    why = str((result or {}).get("launch_failed") or "") if isinstance(result, dict) else ""
    if not why:
        return False
    from meshpipeline.contracts import mesh_machine as _MM
    from meshpipeline.contracts.failure_cause import FailureCause
    machine = (_MM.read(workspace) or {}).get("machine") or "the standard mesh job"
    logger.error("snappy pass %d: the mesh machine (%s) could not start snappyHexMesh - %s - the passes stop "
                 "(job_id=%s)", attempt, machine, why, job_id)
    await publish.aerror(f"The mesh machine could not start the mesher - {why}. Nothing was meshed, and nothing "
                         "about your part caused it.", op_id=f"snappy:launch-failed:{attempt}")
    PreflightRefusal(
        gate="finalize", cause=FailureCause.RUN_INFRASTRUCTURE.value,
        builder_text=f"{LAUNCH_FAILED_TAG} {why}",
        facts={"engine": "snappyHexMesh", "launch_failed": why, "machine": machine, "ours": True,
               "deterministic": False, "pass": int(attempt)}).write(workspace)
    return True


#: RUN-14: what the user is told when snappyHexMesh's leak-path step failed and the pass was meshed again without
#: the sealed-space points (engines/snappy/native._leak_recovery)
LEAK_WRITER_WORDS = ("Your model has an opening into a closed space inside it. The mesher could not seal that "
                     "opening in this run, so the mesh also fills that inside space.")
LEAK_WRITER_FAILED_WORDS = ("The mesher stopped while it traced an opening into a closed space inside your model, "
                            "and the run made again without that step did not finish either.")


async def _tell_leak_writer_fault(result, publish: ExecutionEventPublisher, *, attempt: int, job_id) -> None:
    """RUN-14: the pass's leak-path writer fault, said once in plain words (never "a setup issue")."""
    fault = (result or {}).get("leak_writer_fault") if isinstance(result, dict) else None
    if not fault:
        return
    logger.warning("snappy pass %d: %s; made again without the sealed-space points: %s (job_id=%s)", attempt,
                   fault.get("words"), "meshed" if fault.get("recovered") else "still failed", job_id)
    await publish.awarn(LEAK_WRITER_WORDS if fault.get("recovered") else LEAK_WRITER_FAILED_WORDS,
                        op_id=f"snappy:leak-writer:{attempt}")


def _inherit_durable_plan_fields(strategy: dict, workspace: Path) -> dict:
    """Fields that are FACTS about the request - not per-attempt choices - must survive
    re-planning. A revised plan that omits reference_length_m silently changes the RULER the
    domain gate measures with: the heat-sink retries lost it, the gate fell back to the wrong
    axis, and two production-grade meshes were rejected over a mismeasured wake margin. The
    wake refinement is the same kind of fact once a plan has stated it: a brief that asked for
    none must not get one back because a re-plan left the field out. Walk the sibling attempts
    newest-first and take the first value each forgotten field ever had; a revision that STATES
    a value keeps its own."""
    missing = [k for k in ("reference_length_m", "max_cells", "wake") if strategy.get(k) is None]
    if not missing:
        return strategy
    out = dict(strategy)
    for prev in _sibling_plan_memories(workspace):
        for k in list(missing):
            if prev.get(k) is not None:
                # THE PLAN'S BUDGET, never the one the render raised for its own boxes (_PLAN_MAX_CELLS): the render
                # adds the near wake, the near-body box and the gap boxes on top of it again (00058385 went
                # 4,000,000 -> 4,345,373 -> 4,690,746 over two attempts)
                out[k] = (prev.get(_PLAN_MAX_CELLS) or prev[k]) if k == "max_cells" else prev[k]
                missing.remove(k)
                logger.info("revised plan omitted %s - inherited %r from a prior attempt", k,
                            prev[k])
        if not missing:
            break
    return out


#: The authored files that decide a snappy mesh: the background box, the mesher's dictionary and
#: the local layer policy (which also decides how the staged surface is split into classes). The
#: geometry itself is the same file on every attempt of a run.
_CASE_FILES = ("system/blockMeshDict", "system/snappyHexMeshDict", "layer_policy.json")


class ReviewedCaseRepeats(Exception):
    """Raised between authoring a pass and starting the mesher: this retry was caused by a review
    rejection and authored exactly the case whose mesh that review rejected."""


def _reviewed_workspace(state) -> Path | None:
    """The workspace of the mesh a review just rejected, when THIS attempt is the retry that
    rejection caused - else None. A dispute rebuild is the engineer asking for a new mesh, and is
    never stopped here."""
    st = state or {}
    if not review_caused_retry(st):
        return None
    prev = str(st.get("openfoam_workspace") or "")
    return Path(prev) if prev and Path(prev).is_dir() else None


def _repeats_reviewed_case(workspace: Path, reviewed: Path | None) -> bool:
    """True only when the case just authored is byte-identical to the reviewed one. Fail-safe:
    any file missing on either side, or unreadable, is "not the same" and the pass meshes."""
    if reviewed is None:
        return False
    try:
        if Path(reviewed).resolve() == Path(workspace).resolve():
            return False
        compared = 0
        for rel in _CASE_FILES:
            mine, theirs = Path(workspace) / rel, Path(reviewed) / rel
            if mine.exists() != theirs.exists():
                return False
            if mine.exists():
                if mine.read_bytes() != theirs.read_bytes():
                    return False
                compared += 1
        # both dictionaries must be there: an absent case is never "the same case"
        return compared >= 2 and all((Path(workspace) / r).exists() for r in _CASE_FILES[:2])
    except OSError:
        return False


def _stop_on_repeated_case(workspace: Path, reviewed: Path | None, *, job_id: str,
                           where: str) -> None:
    """Refuse to mesh a case the review already rejected. Called after the pass is authored and
    before the mesher starts; raises ReviewedCaseRepeats when the case repeats. The user is told
    why by node_builder, which owns the attempt's closing note."""
    if not _repeats_reviewed_case(workspace, reviewed):
        return
    logger.warning("review retry authored the case the review rejected (%s), byte for byte, at "
                   "%s - not meshing it again - job_id=%s", reviewed, where, job_id)
    raise ReviewedCaseRepeats(str(reviewed))


# ---- a pass this shape cannot take is never rebuilt as it was -----------------------------------
# A pass that came out broken where its layers were not the cause is a plan this shape cannot take:
# the next pass is made coarser by arithmetic (planner.coarsen_after_timeout), and - as the
# review-retry stop above does for a rejected mesh - a case byte-identical to it is never run again.
#
# A PASS THAT RAN PAST ITS GUARD CLOCK IS NOT ONE OF THEM (D3, docs/RULES.md TIME-1..3). It used
# to be: a timed-out pass made every later pass coarser (job 470c3eb9), so how coarse a mesh came
# out depended on how busy the machine was. Now each pass runs under a guard set from its planned
# cells (contracts/work_limits: 3x its planned time at snappy's slow rate), a pass the guard stops
# ends the passes as a guard trip, and the attempt is replayed as an infrastructure failure.

#: The plan of the last pass that came out BROKEN (not by its layers), kept beside the attempt's
#: plan memory so a retry attempt (a fresh attempt_N workspace) starts below it too. The name is
#: older than D3; only a record marked `_why: broken` is read.
_TIMED_OUT_PLAN = ".timed_out_plan.json"


class TimedOutCaseRepeats(Exception):
    """Raised between authoring a pass and starting the mesher: the case is byte-identical to the
    one that just came out broken, and nothing was left to make coarser."""


class PassGuardTripped(Exception):
    """The pass's native run was stopped by its guard clock (TIME-3): the passes stop, and the
    attempt ends as an infrastructure failure the graph replays."""


def pass_guard(budget_cells, *, job_id: str = "", attempt: int = 0, workspace=None):
    """The planned work and guard of one snappy pass planned to make `budget_cells` cells
    (contracts/work_limits.guard_for), cited in the run's why record (TIME-2).

    A pass runs WATCHED on its machine (RUN-5, contracts/native_time): with a workspace, its guard
    is that machine's wall - never shorter than 3 x the planned time - and inside it the run is
    stopped only when it makes no progress for the stall window. Either stop is a guard trip."""
    from meshpipeline.contracts import decision_record as dr
    from meshpipeline.contracts.work_limits import TIME_GUARD, guard_for
    if workspace is None:
        work = guard_for("snappy", cells=budget_cells)
    else:
        from meshpipeline.contracts.native_time import wall_for
        wall = float(wall_for(workspace))
        work = guard_for("snappy", cells=budget_cells, floor_s=wall, ceiling_s=wall)
    dr.cite(job_id, stage=dr.STAGE_WORK_LIMIT, decided="guard_s", value=work.guard_seconds,
            rule=TIME_GUARD, inputs=work.as_dict(),
            words=(f"snappy pass {attempt}: guard {work.guard_seconds // 60} min for "
                   f"{int(budget_cells or 0):,} planned cells"))
    return work


def _trip_pass(workspace: Path, work, attempt: int) -> None:
    """A pass its guard stopped, recorded as a guard trip. With an earlier pass's SOUND mesh kept
    aside (_keep_sound_mesh) the passes end on that mesh (_end_passes puts it back) and the trip
    does not end the attempt (TIME-8): a valid mesh is never lost to "ran out of time". With none,
    the attempt is replayed as an infrastructure failure (TIME-3)."""
    from meshpipeline.contracts.work_limits import TIME_KEEP_VALID, TIME_TRIP
    from meshpipeline.engines.determinism import note_guard_trip
    kept = _sound_kept(workspace)
    if not kept:
        # TIME-tmp1: stopped at its share of the run's one clock - the run moves to the next engine with the reason
        # said, never the replay of the same work (fb5 lab, 4 Dec: the hull's pass was replayed into a spent clock)
        from meshpipeline.contracts import run_clock
        from meshpipeline.engines.clock_stop import write_step_aside
        try:
            if run_clock.past_share(workspace):
                write_step_aside(workspace)
                return
        except Exception:  # noqa: BLE001 - a clock question leaves the guard trip as it was
            logger.debug("snappy: run clock not read", exc_info=True)
    note_guard_trip("snappy", workspace=workspace, step=f"pass {attempt}",
                    rule=(TIME_KEEP_VALID if kept else TIME_TRIP),
                    kept=("an earlier sound pass" if kept else None), **{
                        k: v for k, v in work.as_dict().items()
                        if k in ("amount", "rate", "planned_s", "guard_s")})


def _held_by_time(workspace) -> bool:
    """TIME-tmp1: the pass's plan was held at the cells its share of the run's time fits (its need record's limit is
    the time fit) - the plan line says so."""
    from meshpipeline.engines.cell_need import read_need
    need = read_need(workspace)
    return bool(need.get("held") and need.get("by_time"))


def _by_clock(workspace) -> bool:
    """TIME-tmp1: this attempt's pass was stopped at its share of the run's clock (run_clock.write_step_aside)."""
    from meshpipeline.engines.clock_stop import stepped_aside_here
    return stepped_aside_here(workspace)


def _approach_words(strategy: dict) -> str:
    """ENG-tmp6: the plan's own one-line approach as the user may read it (contracts/narration.model_note) - a
    planner's words named the mesher and its settings on screen on 4 Dec - else plain words for it."""
    from meshpipeline.contracts.narration import model_note
    said = model_note(str((strategy or {}).get("approach") or "")).replace("\n", " ")
    if len(said.split()) < 3:
        # a planner's label ("pass 2", "rules plan") says nothing to the user
        return "the plan for your part"
    return said if len(said) <= 80 else said[:80].rsplit(" ", 1)[0] + " ..."


def _release_size_brake(workspace: Path, oversize: dict, *, attempt: int, job_id: str) -> bool:
    """RUN-8: the pass after a size-brake stop authored the very case the brake stopped, so the brake
    could only stop it again and end the run with no mesh. Release it for this case (its plan record
    says so - engines/size_brake.release_brake), and record why. Returns whether it was released."""
    from meshpipeline.engines.size_brake import BRAKE_RULE, release_brake
    cells, budget = oversize.get("cells"), oversize.get("budget")
    why = (f"the re-plan after the size brake (the {oversize.get('stage') or 'mesh'} count at {cells} "
           f"cells, budget {budget}) authored the same case - nothing left to make smaller")
    if not release_brake(workspace, why):
        return False
    logger.warning("snappy pass %d: %s - meshing it with the size brake released (%s) job_id=%s",
                   attempt, why, BRAKE_RULE, job_id)
    try:
        from meshpipeline.contracts import decision_record as _dr
        _dr.cite(str(job_id or ""), stage="size_brake", decided="released", value=cells, rule=BRAKE_RULE,
                 inputs={"pass": attempt, "budget": budget, "ratio": oversize.get("ratio")}, words=why)
    except Exception:  # noqa: BLE001 - the why record never stops a mesh
        logger.debug("RUN-8 not cited", exc_info=True)
    return True


def _requirements(workspace, engine: str, strategy: dict, state, analysis: dict | None):
    """CFDREQ-1: the user's requirements for this pass (engines/cfd_requirements.Ask), with the case's reference
    length for a y+ - None when the notes ask nothing (the pass is exactly what it always was)."""
    from meshpipeline.engines import cfd_requirements as CR
    ask = CR.Ask.of(workspace, engine)
    if ask is None:
        return None
    ruler = (state or {}).get("reference_length_m") or strategy.get("reference_length_m")
    if ruler:
        ask.length_m, ask.length_from = float(ruler), "the reference length you confirmed"
    elif analysis and analysis.get("bbox_min") is not None:
        ext = [float(b) - float(a) for a, b in zip(analysis["bbox_min"], analysis["bbox_max"], strict=False)]
        if ext and max(ext) > 0:
            ask.length_m, ask.length_from = max(ext), "the body's length"
    return ask


@_guarded(lambda ask, budget, prev: int(budget))
def _ask_budget(ask, budget: int, prev) -> int:
    """CFDREQ-3: the user's count as the pass's budget, held to the largest machine (RUN-9: past the standard
    machine's cells the pass runs on a bigger one, _route_big) - and still corrected when the last pass overshot it."""
    from meshpipeline.contracts import mesh_machine as MM
    out = ask.budget(int(budget), hard=MM.ceiling_cells())
    if prev is not None and ask.user_budget():
        from meshpipeline.engines.snappy.planner import overshoot_corrected_budget
        # against what the machine for this count carries (the standard machine's 8 M for a count within it)
        corr = overshoot_corrected_budget(prev[0], prev[1], ceiling=MM.cells_carried(MM.for_cells(out)))
        if corr is not None and corr < out:
            out = int(corr)
    return out


def _plan_limit(ask) -> int | None:
    """CFDREQ-3: the most cells this pass's plan may grow to when the user set a count (their own count - our gap
    boxes never raise it past theirs), else None (RUN-18: the size built without asking, cell_need.job_limit)."""
    if ask is None or not (ask.user_budget() or ask.floor is not None):
        return None
    from meshpipeline.contracts import mesh_machine as MM
    return min(int(ask.cell_limit(_job_limit())), MM.ceiling_cells())


def _route_big(workspace: Path, budget: int, *, job_id: str = "", attempt: int = 0) -> dict | None:
    """RUN-9 (contracts/mesh_machine.route_cells): a pass planned to more cells than the standard machine is sized for
    - only ever the user's own count - runs on a VM that carries them, decided before it meshes, with no question.
    RUN-13: a pass planned to at least mesh_machine.SPEED_CELLS cells (its budget) runs on the speed machine, even
    when it fits the standard one. The decision is written into the workspace the mesh executor ships; None when the
    pass fits the standard machine and is under the speed threshold."""
    from meshpipeline.contracts import mesh_machine as MM
    moved = MM.route_cells(workspace, int(budget), why="the cell count asked for")
    if moved and moved.get("where") == "gce":
        rule = "RUN-13" if moved.get("why") in MM.FAST_WHYS else "RUN-9"
        logger.warning("snappy pass %d: %s (%s) - job_id=%s", attempt, moved.get("words"), rule, job_id)
        try:
            from meshpipeline.contracts import decision_record as _dr
            _dr.cite(str(job_id or ""), stage="snappy_machine",
                     decided="faster machine" if rule == "RUN-13" else "big machine", value=moved.get("machine"),
                     rule=rule, inputs={"pass": attempt, "cells": int(budget), "cpus": MM.cpus_of(moved)},
                     words=str(moved.get("words") or ""))
        except Exception:  # noqa: BLE001 - the why record never stops a mesh
            logger.debug("%s not cited", rule, exc_info=True)
    return moved


@_guarded(lambda ask, strategy, budget: dict(strategy))
def _ask_strategy(ask, strategy: dict, budget: int) -> dict:
    """The plan with the user's layer count in it (the planner's 3-5 is ours; theirs wins), and the budget they set
    as the plan's own (the size brake measures against it)."""
    out = dict(strategy)
    if ask.n_layers is not None:
        out["n_layers"] = int(ask.n_layers)
        ask.done("layers:count", "no boundary layers" if int(ask.n_layers) == 0 else
                 f"{int(ask.n_layers)} layers on every wall (fewer only where a thin edge cannot hold them)")
    if ask.user_budget():
        out["_plan_cells"] = int(budget)
    return out


#: CFDREQ-38: the openings stay open before the wall-function first layer gets room (docs/RULES.md)
OPENINGS_KEEP_RULE = "CFDREQ-38"
#: CFDREQ-38: every opening a pass of THIS attempt sealed, kept for the attempt's later passes even after a pass opened it
#: again (`.sealed_ports.json` is cleared by the first pass with every port open). Not carried to the next attempt
#: (agents/builder/attempt's carry list), so it never reaches another attempt or engine.
SEALED_EVER_FILE = ".sealed_ever.json"


def _sealed_or_missed(workspace: Path) -> set[str]:
    """The openings an earlier pass or attempt of this run came back with no faces on (castellation sealed them, or
    the manifest / port-area gate named them): `.sealed_ports.json` and the gate facts carried beside the case."""
    import json as _json
    out: set[str] = set()
    for name in (".sealed_ports.json", SEALED_EVER_FILE):
        try:
            out |= {str(x) for x in _json.loads((Path(workspace) / name).read_text())}
        except Exception:  # noqa: BLE001 - absent on a clean first pass
            pass
    try:
        from meshpipeline.engines.gate_facts import missed_ports
        out |= set(missed_ports(workspace))
    except Exception:  # noqa: BLE001 - an unreadable record names nothing
        pass
    return out


def _note_sealed_ever(workspace: Path, sealed) -> None:
    """Add `sealed` to the attempt's SEALED_EVER_FILE (CFDREQ-38). Never raises."""
    import json as _json
    path = Path(workspace) / SEALED_EVER_FILE
    try:
        before = set(_json.loads(path.read_text()))
    except Exception:  # noqa: BLE001 - absent until the attempt first seals one
        before = set()
    try:
        path.write_text(_json.dumps(sorted(before | {str(x) for x in sealed})))
    except OSError:
        logger.debug("CFDREQ-38: the sealed-openings record was not written", exc_info=True)


def openings_keep_cells(workspace: Path, *, planned: int, coarser: int, passage_read: bool,
                        bore_D: float) -> tuple[int, str]:
    """CFDREQ-38, THE OPENINGS STAY OPEN FIRST: CFDREQ-18 lowers an internal flow's cells across the bore (`planned`
    -> `coarser`) so a wall-function first layer fits under the wall cells, trusting the gap plan to keep the narrow
    passages fine. It may do so only while that holds: with no reading of the passage the gap plan refines
    (`passage_read` False: the staged passage field unread, or not vouched for by the ports), or once an opening of
    this run came back with no faces, the plan's own cells across stand. Returns (cells across, the plain words, ''
    when nothing was held back)."""
    if int(coarser) >= int(planned):
        return int(coarser), ""
    sealed = _sealed_or_missed(workspace)
    if passage_read and not sealed:
        return int(coarser), ""
    why = (f"{', '.join(sorted(sealed))} came out closed when the cells were coarser" if sealed else
           "the passage behind the openings could not be measured for local refinement")
    wall = float(bore_D) / int(planned) if planned else 0.0
    return int(planned), (f"the wall cells stay at {wall * 1000:.2g} mm ({int(planned)} across the bore, not "
                          f"{int(coarser)}) so every opening stays open - {why} - so the wall-function first layer "
                          "may not fit under them")


#: PLAN-cfd-new1: the internal flow's sizes by rule (the drivers' defaults, on the measured bore)
INTERNAL_CELLS_ACROSS, INTERNAL_SURFACE_LEVEL, INTERNAL_LAYERS, INTERNAL_LAST_LAYER_REL = 24, 2, 3, 0.3


def _internal_by_rules(cells_across: int, surface_level: int, n_layers: int, last_rel: float, ask,
                       attempt: int) -> bool:
    """Whether this pass's internal sizes are the rules' own, untouched by the notes or a retry."""
    return (attempt == 1 and ask is None and int(cells_across) == INTERNAL_CELLS_ACROSS
            and int(surface_level) == INTERNAL_SURFACE_LEVEL and int(n_layers) == INTERNAL_LAYERS
            and abs(float(last_rel) - INTERNAL_LAST_LAYER_REL) < 1e-9)


def internal_sizes_words(*, bore_D: float, cells_across: int, n_layers: int, last_rel: float, ruled: bool) -> str:
    """PLAN-cfd-new1: the internal flow's sizes, said once in plain words."""
    wall_mm = float(bore_D) / max(1, int(cells_across)) * 1000.0
    layers = (f"{int(n_layers)} boundary layers, the last {float(last_rel):g} of the wall cell thick"
              if int(n_layers) > 0 else "no boundary layers")
    return (f"Wall cells {wall_mm:.3g} mm: {int(cells_across)} across the {float(bore_D) * 1000.0:.3g} mm bore; "
            f"{layers}" + (" - our rules for an internal flow." if ruled else "."))


def _cite_internal_sizes(job_id: str, *, bore_D: float, cells_across: int, surface_level: int, n_layers: int,
                         last_rel: float, ruled: bool) -> None:
    try:
        from meshpipeline.contracts import decision_record as _dr
        from meshpipeline.engines.snappy.planner import RULE_INTERNAL_NUMBERS
        _dr.cite(str(job_id or ""), stage="plan", decided="internal flow sizes", value=int(cells_across),
                 rule=RULE_INTERNAL_NUMBERS,
                 inputs={"bore_m": round(float(bore_D), 6), "cells_across": int(cells_across),
                         "surface_level": int(surface_level), "n_layers": int(n_layers),
                         "last_layer_rel": float(last_rel), "rules": bool(ruled)},
                 words=internal_sizes_words(bore_D=bore_D, cells_across=cells_across, n_layers=n_layers,
                                            last_rel=last_rel, ruled=ruled))
    except Exception:  # noqa: BLE001 - the record is the operator's; a pass is never lost to it
        logger.debug("internal sizes not cited - job_id=%s", job_id, exc_info=True)


#: CFDREQ-new4: the cells snappyHexMesh builds on an internal flow against the product's own cost models (the fill at
#: the wall cell, gap_sizing.fill_cells; the near-wall band, snappy_runner.near_band_cost; the layers on the wall
#: faces): 0.81-0.90 of them on the lab elbow's three VM builds (53 k, 161 k and 573 k cells at 16, 24 and 40 across)
SNAPPY_INTERNAL_MADE = 0.85
#: CFDREQ-new4: the cells across the bore a typed count may set (fewer is no mesh of a passage: _ask_internal_sizes)
COUNT_ACROSS = (8, 400)


def internal_cells(areas, radius, *, wall_cell: float, n_layers: int, band_m: float) -> float:
    """CFDREQ-new4: the cells an internal snappyHexMesh case of this wall cell, layers and near-wall band builds
    (SNAPPY_INTERNAL_MADE times the cost models) on the wall's areas and passage half-widths."""
    import numpy as np

    from meshpipeline.engines import gap_sizing as GS
    from meshpipeline.engines.snappy import snappy_runner as R
    a = float(np.asarray(areas, dtype=float).sum())
    w = float(wall_cell)
    base = GS.fill_cells(areas, radius, w) + max(0, int(n_layers)) * a / w ** 2
    band = R.near_band_cost(float(band_m), wall_cell=w, areas=areas, radius=radius, n_layers=n_layers)
    return SNAPPY_INTERNAL_MADE * (base + band)


def count_cells_across(ask, *, bore_D: float, cells_across: int, n_layers: int, field, wall_stl: Path,
                       t: dict) -> int:
    """CFDREQ-new4: the cells across the bore that bring an internal case to the user's "about N" cells (their target;
    nothing else changes it), on internal_cells with the near-wall band the pass would plan for that count - the rules'
    `cells_across` when no count is typed, the user typed a wall size (theirs wins), or the wall cannot be read. The
    plan's estimate and why it stops short go on the count rows (Ask.count_planned)."""
    aim = ask.count_aim() if ask is not None else None
    if not aim or ask.wall_m is not None:
        return int(cells_across)
    try:
        return _count_cells_across(ask, aim, bore_D=bore_D, cells_across=cells_across, n_layers=n_layers,
                                   field=field, wall_stl=wall_stl, t=t)
    except Exception:  # noqa: BLE001 - the count's sizing never fails a mesh: the rules' cells across stand
        logger.warning("CFDREQ-new4: the count was not sized - the rules' cells across stand", exc_info=True)
        return int(cells_across)


def _count_cells_across(ask, aim: int, *, bore_D: float, cells_across: int, n_layers: int, field,
                        wall_stl: Path, t: dict) -> int:
    inputs = _band_inputs(field, wall_stl, bore_D)
    if inputs is None:
        return int(cells_across)
    from meshpipeline.engines.snappy import snappy_runner as R
    areas, radius = inputs

    def est(n: float) -> float:
        w = float(bore_D) / float(n)
        default = R.default_near_band_depth(w, t["bbox_min"], t["bbox_max"])
        depth, _note = R.plan_near_band(wall_cell=w, default_depth=default, budget_cells=float(aim), areas=areas,
                                        radius=radius, n_layers=n_layers, hard_cells=_job_limit())
        return internal_cells(areas, radius, wall_cell=w, n_layers=n_layers, band_m=depth)

    lo, hi = COUNT_ACROSS
    why = ""
    if est(lo) >= aim:
        n, why = lo, f"{lo} cells across the bore is the fewest a passage is meshed with"
    elif est(hi) <= aim:
        n, why = hi, f"{hi} cells across the bore is the most a typed count sets here"
    else:
        a_, b_ = float(lo), float(hi)
        for _ in range(24):
            mid = math.sqrt(a_ * b_)
            a_, b_ = (mid, b_) if est(mid) < aim else (a_, mid)
        n = int(round(math.sqrt(a_ * b_)))
    got = int(est(n))
    from meshpipeline.engines.mesh_requirements import count_met
    ask.count_planned(got, why if not count_met(got, aim) else "")
    logger.info("CFDREQ-new4: %d cells across the bore for the %d cells asked (about %d planned)", n, aim, got)
    return int(n)


@_guarded(lambda ask, **k: (k["cells_across"], k["surface_level"], k["feature_level"]))
def _ask_internal_sizes(ask, *, bore_D: float, cells_across: int, surface_level: int,
                        feature_level: int) -> tuple[int, int, int]:
    """CFDREQ-2 on an internal flow: (cells across the bore, the wall's level, the feature level) for the user's
    size at the walls (the wall cell is bore / cells across), their global or largest cell (the fill's cell, base =
    wall cell x 2^level) and their smallest cell. Fewer than 8 cells across the bore is no mesh of a passage: the
    nearest, said (validity)."""
    from meshpipeline.engines import cfd_requirements as CR
    wall = bore_D / cells_across
    if ask.wall_m is not None:
        n = int(round(bore_D / ask.wall_m))
        if n < 8:
            cells_across = 8
            ask.nearest("near_wall", f"cells of {CR._mm(bore_D / 8)} at the walls: 8 across the bore is the fewest a "
                                     "passage is meshed with", built_m=bore_D / 8)
        else:
            cells_across = n
            ask.done("near_wall", f"cells of {CR._mm(bore_D / n)} at the walls ({n} across the bore)",
                     built_m=bore_D / n)
        wall = bore_D / cells_across
    if ask.min_m is not None and wall < ask.min_m:
        n = max(8, int(math.floor(bore_D / ask.min_m)))
        cells_across, wall = n, bore_D / n
        if bore_D / n < ask.min_m * 0.999:
            ask.nearest("min_edge", f"cells of {CR._mm(wall)} at the walls: 8 across the bore is the fewest a "
                                    "passage is meshed with", built_m=wall)
        else:
            ask.done("min_edge", f"cells of {CR._mm(wall)} at the walls, none finer planned (narrow spots may still "
                                 "get finer boxes)", built_m=wall)
    elif ask.min_m is not None:
        ask.done("min_edge", f"the wall cells are {CR._mm(wall)}, over it", built_m=wall)
    fill = ask.global_m or ask.max_m
    if fill is not None:
        lv = max(0, int(round(math.log2(max(fill, wall) / wall))))
        if ask.max_m is not None and wall * 2 ** lv > ask.max_m * 1.0001:
            lv = max(0, lv - 1)
        surface_level, feature_level = lv, max(lv, min(feature_level, lv + 1))
        field = "global" if ask.global_m is not None else "max_edge"
        built = wall * 2 ** lv
        if abs(built - fill) / fill > 0.25 and fill > wall:
            ask.nearest(field, f"cells of {CR._mm(built)} away from the walls (the wall cell {CR._mm(wall)} doubled "
                               "to the nearest size)", built_m=built)
        elif fill < wall:
            ask.nearest(field, f"cells of {CR._mm(wall)} everywhere: the wall cells set the finest size",
                        built_m=wall)
        else:
            ask.done(field, f"cells of {CR._mm(built)} away from the walls, {CR._mm(wall)} at them", built_m=built)
        if field == "global" and ask.max_m is not None:
            ask.done("max_edge", f"the largest cells are {CR._mm(built)}")
    return int(cells_across), int(surface_level), int(feature_level)


async def _say_requirements(publish, lines: list, *, job_id: str) -> None:
    """What this mesher does with the notes, said once before it meshes (CFDREQ-2..5)."""
    from meshpipeline.engines import cfd_requirements as CR
    try:
        await CR.say(publish, lines)
    except StaleExecutionPublish:
        raise
    except Exception:  # noqa: BLE001 - the words never stop a mesh
        logger.debug("CFDREQ lines not said", exc_info=True)


async def _part_sizes(workspace, state, *, job_id: str, run=None) -> dict | None:
    """PLAN-cfd-4: the notes read on the staged surface's named parts (engines/snappy/part_levels), with the parts'
    triangles kept for their own refinement surfaces; None when there is nothing to read. Never fails a run."""
    try:
        from meshpipeline.engines.snappy import part_levels as PL
        stl = Path(workspace) / "input.stl"
        if not stl.exists():
            return None
        from meshpipeline.cad.stl_io import drop_degenerate, read_stl_solids
        solids = {n: drop_degenerate(v) for n, v in read_stl_solids(stl).items()}
        got = await PL.decide(Path(workspace), solids, state or {}, job_id=job_id, run=run)
        if (got.get("reading") or {}).get("status") in (None, "none"):
            return None
        return {**got, "solids": solids}
    except StaleExecutionPublish:
        raise
    except Exception as exc:  # noqa: BLE001 - the parts keep the surface's levels
        logger.warning("snappy part levels: not read (%s) - job_id=%s", type(exc).__name__, job_id)
        return None


def _write_part_surfaces(workspace, got: dict | None, regions: list) -> None:
    """Each part the notes sized that is NOT its own region in the staged surface, written as its own surface
    (constant/triSurface/partref_<name>.stl) for a distance refinement on it alone. Never raises."""
    if not got or (got.get("reading") or {}).get("status") != "used":
        return
    try:
        from meshpipeline.cad.stl_io import _write_solid
        from meshpipeline.engines.snappy import part_levels as PL
        own = {PL.safe(r) for r in regions or []}
        by_id = got.get("by_id") or {}
        named = {by_id[p] for e in got["reading"].get("entries") or []
                 for p in [*e.get("parts", []), *e.get("rest_parts", [])] if p in by_id}
        tri = Path(workspace) / "constant" / "triSurface"
        tri.mkdir(parents=True, exist_ok=True)
        for name in named:
            if PL.safe(name) in own or not (got.get("solids") or {}).get(name):
                continue
            with (tri / f"partref_{PL.safe(name)}.stl").open("w") as fh:
                _write_solid(fh, f"partref_{PL.safe(name)}", got["solids"][name])
    except Exception as exc:  # noqa: BLE001 - that part keeps the surface's level
        logger.warning("snappy part levels: a part's own surface was not written (%s)", type(exc).__name__)


async def _say_part_levels(workspace, publish, got: dict, levels: dict | None, *, job_id: str) -> None:
    """The notes about parts, said once per run: in the run's words, the "From your notes" line, the why record."""
    from meshpipeline.engines.snappy import part_levels as PL
    lines = PL.words(got, levels)
    try:
        for d in PL.decisions(got, levels):
            from meshpipeline.contracts import decision_record as _dr
            _dr.cite(job_id, stage=str(d.get("stage")), decided=str(d.get("decided")), value=d.get("value"),
                     rule=str(d.get("rule")), inputs=d.get("inputs") or {},
                     source=str(d.get("source") or _dr.SOURCE_RULE), words=str(d.get("words") or ""))
        if lines:
            from meshpipeline.contracts.user_notes import record_remark
            record_remark(Path(workspace), lines[0], by=PL.CONSUMER)
            await publish.anote("From your notes: " + " ".join(lines[:4]), op_id="internal:part-levels-notes")
    except StaleExecutionPublish:
        raise
    except Exception:  # noqa: BLE001 - the words never stop a mesh
        logger.debug("PLAN-cfd-4 not said", exc_info=True)


def _write_timed_out_plan(workspace: Path, strategy: dict) -> None:
    import json as _json

    try:
        (Path(workspace) / _TIMED_OUT_PLAN).write_text(_json.dumps(strategy, default=str))
    except Exception:  # noqa: BLE001 - durable memory is best-effort; the in-run one still holds
        logger.warning("could not record the timed-out plan in %s", workspace, exc_info=True)


def _sibling_timed_out_plan(workspace: Path) -> dict | None:
    """The newest EARLIER attempt's broken-pass or size-brake plan, else None. Siblings only: this workspace's
    own record belongs to a pass of this very attempt, which the running driver holds in memory,
    and a re-executed node must re-derive its passes exactly as before. A record of a pass that
    ran out of time (written before D3, no `_why`) is not read: a clock never makes a pass coarser."""
    import json as _json
    import re as _re

    m = _re.fullmatch(r"attempt_(\d+)", Path(workspace).name)
    if m is None:
        return None
    for n in range(int(m.group(1)) - 1, 0, -1):
        try:
            plan = _json.loads(
                (Path(workspace).parent / f"attempt_{n}" / _TIMED_OUT_PLAN).read_text())
        # an absent record is the ordinary case (no pass of that attempt came out broken)
        except Exception:  # noqa: BLE001,S112
            continue
        # a broken pass and a pass the SIZE BRAKE stopped are both measured (the mesher's own count
        # or its checks), never a clock - the next attempt starts from that lesson (main's size
        # brake, merged after D3: without this the next attempt repeated the same over-budget
        # passes and failed - epa_daycab in the full benchmark)
        if isinstance(plan, dict) and plan.get("_why") in ("broken", "oversize"):
            return plan
    return None


def _case_snapshot(workspace: Path) -> dict[str, bytes] | None:
    """The authored files that decide the mesh, byte for byte. None when the case is incomplete
    or unreadable - which is never "the same case"."""
    snap: dict[str, bytes] = {}
    try:
        for rel in _CASE_FILES:
            p = Path(workspace) / rel
            if p.exists():
                snap[rel] = p.read_bytes()
    except OSError:
        return None
    return snap if all(r in snap for r in _CASE_FILES[:2]) else None


def _repeats_timed_out_case(workspace: Path, timed_out_case: dict[str, bytes] | None) -> bool:
    if timed_out_case is None:
        return False
    now = _case_snapshot(workspace)
    return now is not None and now == timed_out_case


def _coarsen_after_timeout(timed_out: dict | None, strategy: dict, *,
                           internal: bool) -> tuple[dict, str]:
    """The strategy for a pass that follows a timeout, and the plain-words list of what was cut
    ('' when nothing was: no timeout, or the re-plan was already coarser)."""
    if timed_out is None:
        return strategy, ""
    from meshpipeline.engines.snappy.planner import coarsen_after_timeout
    out, cuts = coarsen_after_timeout(timed_out, strategy, ceiling=polcfg.CELL_HARD_LIMIT,
                                      internal=internal)
    if cuts:
        why = "the size brake" if timed_out.get("_why") == "oversize" else "a timeout"
        logger.info("pass after %s: the re-plan was not coarser - %s", why, "; ".join(cuts))
    return out, "; ".join(cuts)


def _under_resolved_facts(state) -> dict | None:
    """The resolution floor's facts when the last attempt's mesh fell short of it - a failed gate
    (an older record) or the note on a sound mesh (engines/resolution_policy) - else None."""
    from meshpipeline.engines.resolution_policy import under_resolved_facts
    return under_resolved_facts(state)


def _refine_after_under_resolved(gated: dict | None, facts: dict | None,
                                 strategy: dict) -> tuple[dict, str]:
    """The strategy for a pass that follows a mesh too coarse across its passage, and the
    plain-words list of what was raised ('' when nothing was: no such failure, or the re-plan
    already asked for enough)."""
    if not gated or not facts:
        return strategy, ""
    from meshpipeline.engines.snappy.planner import refine_after_under_resolved
    out, raised = refine_after_under_resolved(
        gated, strategy, measured=facts.get("cells_across"), needed=facts.get("needed"),
        cells=facts.get("cells"), ceiling=polcfg.CELL_HARD_LIMIT)
    if raised:
        logger.info("pass after an under-resolved mesh: the re-plan was not fine enough - %s",
                    "; ".join(raised))
    return out, "; ".join(raised)


def _mm(metres: float) -> str:
    """A length for a person: never "0.0 mm" for something real and small."""
    v = float(metres) * 1000.0
    return f"{v:.1f} mm" if v >= 1.0 else f"{v:.2g} mm"


def _shortfall(shape: str, reason: str, *, timed_out: bool, minutes: float,
               repeat: bool, last: bool = False, kept_sound: bool = False, by_clock: bool = False,
               kept_pass: int = 0) -> str:
    """The rest of "Pass N ..." for a pass that did not produce a production-grade mesh, in
    plain words. A run its guard clock stopped says so - it is not "no cells, 0 faces", and it
    is not a reason to plan a coarser mesh (TIME-3). With an earlier pass's sound mesh in hand,
    that mesh is the one kept (TIME-8). A run stopped by its time after its snapped mesh was
    written keeps that mesh (`kept_pass`: its cells, TIME-tmp1)."""
    if kept_pass:
        return (f"ran out of its share of this run's time while adding the wall layers after {minutes:.0f} min; "
                f"the mesh it had built before them is kept ({shape}) - it has no wall layers")
    if timed_out and kept_sound:
        return (f"stopped by its guard clock after {minutes:.0f} min - an infrastructure stop, "
                "not a result about the shape; the earlier pass's valid mesh is kept")
    if timed_out and by_clock:
        # (whether another engine gets the time left is the run's to say - with none left, none does)
        return f"stopped after {minutes:.0f} min, at its share of this run's time, without a finished mesh"
    if timed_out:
        return (f"stopped by its guard clock after {minutes:.0f} min - an infrastructure stop, "
                "not a result about the shape; this attempt is run again as it was")
    if repeat:
        return ("not run - it would rebuild, unchanged, a mesh that just came out broken, and "
                "nothing is left to make coarser; stopping the meshing passes here")
    return f"fell short - {shape}; re-planning ({reason[:60]})"


def _write_plan_memory(workspace: Path, strategy: dict) -> None:
    import json as _json
    import os as _os
    tmp = workspace / ".last_plan.json.tmp"
    try:
        tmp.write_text(_json.dumps(strategy))
        _os.replace(tmp, workspace / ".last_plan.json")
    except Exception:  # noqa: BLE001 - planner memory is best-effort, never fatal
        try:
            tmp.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass


def _native_payload_members(workspace) -> list[str]:
    """What THIS engine's remote run consumes: the case dicts, the staged triSurface STLs and
    the one feature file the driver authors itself (a raised floor's contact line).

    Everything else in the attempt's workspace is either local-only (input.stl feeds the
    planner here, gate facts feed the judge here) or a PRIOR pass's collected
    output - the built polyMesh, extendedFeatureEdgeMesh, VTK exports, converted meshes and
    logs that a completed pass writes back into this same directory. Shipping those to the
    mesher is what ballooned a retry pass's submission from tens of MB to most of a GB and
    timed the upload out before the run ever started. The remote regenerates every derived
    surface artifact itself (surfaceFeatureExtract rebuilds the eMesh from the STL), so the
    STLs under constant/triSurface - which only this driver writes - plus system/ are the
    whole case. Declared HERE because only the driver knows which workspace entries are its
    case; the executor seam just reads the fact.
    """
    ws = Path(workspace)
    members = ["system"]
    members += sorted(p.relative_to(ws).as_posix()
                      for p in (ws / "constant" / "triSurface").glob("*.stl"))
    # the one feature file this driver AUTHORS rather than the remote deriving it: the line where
    # a raised floor cuts a body standing on the ground (snappy_runner.render_snappy_case)
    from meshpipeline.engines.snappy.snappy_runner import CONTACT_LINE_FILE
    _line = ws / "constant" / "triSurface" / CONTACT_LINE_FILE
    if _line.is_file():
        members.append(_line.relative_to(ws).as_posix())
    # the narrow spots' refinement surfaces (_narrow_surfaces) - read by the mesher, never patches
    members += sorted(p.relative_to(ws).as_posix()
                      for p in (ws / "constant" / "triSurface" / "refine").glob("*.stl"))
    # The shadow capacity observer reads only declared payload files and bounds this JSON read.
    # The record carries the pass's cell budget and layer count; the remote mesher ignores it.
    if (ws / ".last_plan.json").is_file():
        members.append(".last_plan.json")
    # THE FACTS THE REMOTE READS. native.py measures the passage beside the mesh when the
    # workspace says the flow is internal - and it reads that from the `flow_topology` file.
    # Left out of this list, the file never reached the mesher: every Cloud Run execution logged
    # a FileNotFoundError traceback after meshing, and no internal-flow snappy mesh built there
    # was ever measured, so the resolution floor that reads the measure judged nothing.
    members += [f for f in REMOTE_WORKSPACE_FACTS if (ws / f).is_file()]
    # VER-mark26: the marks' asks - native.py meets them beside the mesh (mark_rework), where OpenFOAM is
    from meshpipeline.engines.mark_rework import payload as mark_payload
    members += [f for f in mark_payload(ws) if f not in members]
    # CFDREQ-33 (engines/snapped_keep): the relative retry's kept snapped mesh, which its layers-only run starts from
    from meshpipeline.engines.snapped_keep import KEEP_DIR, LAYERS_ONLY_FILE, REUSE_FILE
    if (ws / LAYERS_ONLY_FILE).is_file() and (ws / KEEP_DIR).is_dir():
        members += [LAYERS_ONLY_FILE, KEEP_DIR, *([REUSE_FILE] if (ws / REUSE_FILE).is_file() else [])]
    return members


#: Workspace fact files the REMOTE side of a native snappy run reads (engines/snappy/native.py).
#: Each must travel in the submission payload, or the remote reads a workspace without it.
#: port_declaration.json and request.txt: the confirmed boundaries and the flow conditions, which the Fluent export
#: types its zones from (engines/cfd_exports.fluent_types)
#: RUN-19: the requirements plan, the patch list and the thin-body plan - what the first-cell census beside the mesh
#: reads (cfd_requirements.measure_first_cells: the wall-function row, the body's walls, the plain wall cell)
REMOTE_WORKSPACE_FACTS: tuple[str, ...] = ("flow_topology", "port_declaration.json", "request.txt",
                                           "cfd_requirements_plan.json", "patches_contract.txt", "thin_regions.json")


def plan_refinements(*, surface_level=None, wake: bool = False, boxes: int = 0,
                     cells_across=None, near_wall: bool = False) -> list[str]:
    """Where the plan puts finer cells, in a few plain words each, for the run's live line."""
    out: list[str] = []
    if cells_across:
        out.append(f"about {int(cells_across)} cells across the bore")
    if surface_level is not None:
        out.append(f"surface refinement level {surface_level}")
    if wake:
        out.append("finer cells in the wake")
    if near_wall:
        out.append("a finer band near the wall")
    if boxes:
        out.append(f"{int(boxes)} refinement box{'es' if int(boxes) != 1 else ''}")
    return out


def _cell_sizes(summary: dict | None) -> tuple[float | None, float | None]:
    """(base cell, finest wall cell) in metres, from the authored case's own numbers: the background
    box over its divisions, halved once per surface refinement level. (None, None) when the case
    does not carry them - the plan is then said without its sizes, never with guessed ones."""
    s = summary or {}
    lo, hi, div, level = s.get("domain_min"), s.get("domain_max"), s.get("divisions"), s.get("surface_level")
    if not (isinstance(lo, (list, tuple)) and isinstance(hi, (list, tuple)) and isinstance(div, (list, tuple))):
        return None, None
    try:
        base = max((float(h) - float(lo_)) / float(d) for lo_, h, d in zip(lo, hi, div, strict=True) if float(d) > 0)
        top = max(int(v) for v in level) if isinstance(level, (list, tuple)) else int(str(level))
    except (TypeError, ValueError, ZeroDivisionError):
        return None, None
    if not (base > 0):
        return None, None
    return base, base / (2 ** max(0, top))


def _sizes_words(summary: dict | None) -> str:
    """The plan's cell sizes for its run note, in millimetres: "base cells about 160 mm, down to
    about 5 mm at the walls, " - or nothing when the case does not carry them."""
    from meshpipeline.contracts.narration import length_words

    base, wall = _cell_sizes(summary)
    if base is None:
        return ""
    finer = f", down to about {length_words(wall)} at the walls" if wall and wall < base else ""
    return f"base cells about {length_words(base)}{finer}, "


async def _run_snappy_timed(R, workspace, cap, publish: ExecutionEventPublisher,
                            engine, purpose, *, run,
                            native_attempt: int = 1):
    import time as _t
    # FENCE FIRST. The trace opens only where ownership permits: a superseded
    # generation must not tell a reader it started a mesh it does not own.
    await run.fence("start native mesh")
    # THE PASS IS PART OF THE SUBMISSION IDENTITY. Recorded in the workspace because the
    # workspace is all that crosses the executor seam: the submission authority reads it back
    # (native_submission.attempt_scoped_operation), so pass 2's revised case claims a native
    # run of its own instead of being refused as a conflicting replay of pass 1's claim -
    # which is what left every pass after the first stillborn ("the mesh run never started").
    from meshpipeline.contracts.mesh_execution import note_native_pass, note_native_payload
    note_native_pass(workspace, native_attempt)
    # WHAT the submission carries, declared beside WHICH pass it is. The attempt's workspace
    # holds the previous pass's collected outputs too; without this fact the executor tars
    # them all into the upload (see _native_payload_members).
    note_native_payload(workspace, _native_payload_members(workspace))
    _op = await _op_begin(publish, "run_native_mesher", run, native_attempt)
    try:
        # RUN-13: THE MACHINE IT RUNS ON, said as FEA says it ("Meshing on a faster machine (16 cores)")
        from meshpipeline.contracts import mesh_machine as _MM
        from meshpipeline.contracts import narration as _N
        await _N.astep(publish, "machine", _N.machine_words(_MM.read(workspace)),
                       op_id=f"{engine}:machine:{native_attempt}")
    except EventStreamError:
        raise
    except Exception:  # noqa: BLE001 - a line not said never stops a mesh
        logger.debug("machine line not said", exc_info=True)
    try:
        from meshpipeline.engines.mesh_history import estimate as _est
        await publish.ameshing(engine, cap, history=_est(engine, purpose))
    except StaleExecutionPublish:
        raise
    except Exception:  # noqa: BLE001
        pass
    _start = _t.monotonic()
    import asyncio as _a

    from meshpipeline.contracts import mesh_progress as _mp
    from meshpipeline.engines.live_estimate import planned_live_count as _planned_live
    # THE MESHER'S OWN STAGE ("adding wall layers"), relayed to the live line while it runs -
    # counted against THIS case's own planned cells where it recorded them (the plan record
    # render_snappy_case wrote beside it), in this engine's own word for one of them.
    _of, _unit = _planned_live(engine, workspace)
    with _mp.relaying(_mp.publishing_sink(publish, _a.get_running_loop(),
                                          op_prefix=_mp.stage_op_prefix(workspace, native_attempt),
                                          of=_of, unit=_unit)):
        result = await _a.to_thread(R.run_snappy, workspace, timeout=cap)
    # BEFORE the result is judged, published, recorded or delivered. If ownership was
    # lost here, this raises and NO success result is published for the run above.
    await run.fence("accept native mesh output")
    await _op_end(publish, _op, "run_native_mesher",
            {"exit_code": result.get("rc")}, result.get("rc") == 0)
    _chk = await _op_begin(publish, "inspect_native_output", run, native_attempt)
    await _op_end(publish, _chk, "inspect_native_output",
            {"exit_code": result.get("rc")}, result.get("rc") == 0)
    if result.get("rc") == 0:
        # THE AUTHORITATIVE GATE: the mesher exited clean AND the acceptance fence
        # above granted this generation the right to accept it. Only here.
        try:
            from meshpipeline.contracts import rationale as _R
            await _R.abuilder_mesh_ready(publish, cells=result.get("cells"))
        except StaleExecutionPublish:
            raise
        except Exception:  # noqa: BLE001
            pass
        try:
            from meshpipeline.engines.mesh_history import record as _rec
            _rec(engine, purpose, _t.monotonic() - _start)
        except Exception:  # noqa: BLE001
            pass
    return result


async def _run_snappy_on_its_machine(R, workspace, publish: ExecutionEventPublisher, engine, purpose,
                                     *, run, native_attempt: int = 1):
    """ONE PASS, ON THE MACHINE IT NEEDS, WITH NO GUESSED TIME LIMIT (contracts/native_time).

    The run's cap is the WALL of the machine it is on - the Cloud Run job's, or a VM's - and the run
    is watched for progress inside (engines/snappy/native: stopped only after the stall window with
    no new output). It was a fixed 2,400 s, and a snappy still refining, snapping or adding layers
    was cut and its pass re-planned smaller.

    RUN-5 FOR snappy: a pass stopped at the Cloud Run wall STILL WORKING (not stalled) runs again,
    the same case, on a VM, which has no such wall - nothing coarsened. What reaches the caller as
    timed out is then only a STUCK run (stalled) or one that met even a VM's wall, and only those
    pull the re-plan-smaller lever."""
    import time as _time

    from meshpipeline.contracts import mesh_machine as MM
    from meshpipeline.contracts.native_time import wall_for
    while True:
        _t0 = _time.monotonic()
        result = await _run_snappy_timed(R, workspace, wall_for(workspace), publish, engine, purpose,
                                         run=run, native_attempt=native_attempt)
        # THE WAY HOME, TIMED: the pass's whole wait against what the mesher and its exports took
        # where it ran (engines/dispatch post_mesh_s) - the rest is the workspace packed, sent and
        # unpacked (5.3 of 13 minutes on a resolved-wall car on the CFD board, 21 Nov)
        _stamps = result.get("post_mesh_s") if isinstance(result, dict) else None
        if isinstance(_stamps, dict):
            _whole = _time.monotonic() - _t0
            _there = sum(float(v) for v in _stamps.values() if isinstance(v, (int, float)))
            logger.info("snappy pass %d: %.0f s in all - %.0f s where it ran (%s), %.0f s on the way home",
                        native_attempt, _whole, _there, _stamps, max(0.0, _whole - _there))
        if result.get("out_of_memory"):
            # RUN-3: stopped before the machine ran out of memory (sandbox/safe_exec.MemoryExpired) -
            # the same case one machine up that also holds what it used
            peak = result.get("used_gib")
            moved = MM.step_up(MM.read(workspace), measured_gib=float(peak) / 0.9 if peak else None)
            rule, decided, why = "RUN-3", "step up", "out of memory"
        elif not result.get("timed_out") or result.get("stalled"):
            return result
        else:
            moved = MM.off_the_wall(MM.read(workspace))
            rule, decided, why = "RUN-5", "off the wall", "still working at the Cloud Run wall"
        if moved is None:
            return result
        MM.write(workspace, moved)
        logger.warning("snappy pass %d: %s - the same case runs again on a %s VM (%s)",
                       native_attempt, why, moved.get("machine"), rule)
        try:
            from meshpipeline.contracts import decision_record as _dr
            _dr.cite(str(getattr(run, "job_id", "") or ""), stage="snappy_machine", decided=decided,
                     value=moved.get("machine"), rule=rule, inputs={"pass": native_attempt},
                     words=str(moved.get("words") or ""))
        except Exception:  # noqa: BLE001 - the why record never stops a mesh
            logger.debug("%s not cited", rule, exc_info=True)


#: the approved request's typed directions -> snappy's domain_margin keys
_CONFIRMED_KEYS = {"upstream": "up", "downstream": "down", "lateral": "side", "vertical": "vert"}


def confirmed_margins(strategy: dict, requested: dict | None, ruler_m: float | None) -> dict:
    """The strategy with every far-field direction the user confirmed set to the confirmed
    number. Only with a stated reference length - the unit those numbers are in, and the unit
    domain_from_strategy sizes in when it has one; without it the typed numbers have no unit and
    the planner's margins stand. 'lateral' also sets the vertical room when no vertical number
    was stated, the way the extent gate reads 'above/below' as lateral."""
    if not (requested and ruler_m):
        return strategy
    margin = dict((strategy or {}).get("domain_margin") or {})
    stated = {}
    for key, mk in _CONFIRMED_KEYS.items():
        v = requested.get(key)
        try:
            if v is not None and float(v) > 0.0:
                stated[mk] = float(v)
        except (TypeError, ValueError):
            continue
    if "side" in stated and "vert" not in stated:
        stated["vert"] = stated["side"]
    if not stated:
        return strategy
    changed = {k: (margin.get(k), v) for k, v in stated.items() if margin.get(k) != v}
    if changed:
        logger.info("far field: the confirmed margins replace the planner's %s",
                    ", ".join(f"{k} {old}->{new}" for k, (old, new) in changed.items()))
    margin.update(stated)
    return {**(strategy or {}), "domain_margin": margin}


#: PLAN-cfd-6: the record of a far field widened for blockage, beside the case
BLOCKAGE_FILE = "far_field_blockage.json"


def _say_blockage(workspace, rec: dict) -> None:
    """PLAN-cfd-6: a far field widened for blockage is said (the run log) and kept beside the case; a box left as
    planned removes a stale record."""
    import json as _json

    from meshpipeline.engines.far_field import blockage_words
    p = Path(workspace) / BLOCKAGE_FILE
    try:
        if rec:
            words = blockage_words(rec)
            logger.warning("far field: %s", words)
            p.write_text(_json.dumps({**rec, "words": words}, indent=1))
        elif p.exists():
            p.unlink()
    except OSError:
        logger.debug("blockage record not kept", exc_info=True)


def _domain_preflight(state, analysis: dict, dmin, dmax, *,
                      grounded: bool, symmetry_faces: list | None = None
                      ) -> PreflightRefusal | None:
    """The box about to be meshed, judged as the executor's typed extent gate will judge it -
    same switch, same approved request and ruler, same strictness reading, and the same faces
    that lie on the body by design (the floor, the symmetry planes the manifest will record)."""
    requested, ruler = state.get("requested_extents"), state.get("reference_length_m")
    if not (polcfg.DOMAIN_EXTENT_GATE_ENABLED and requested and ruler):
        return None                  # the typed gate judges nothing either: no request, no ruler
    if analysis.get("bbox_min") is None or analysis.get("bbox_max") is None:
        return None
    return check_domain(
        requested=requested, reference_length_m=ruler,
        # the executor reads an absent flag as lenient; so does this
        strict=bool(state.get("requirements_strict")),
        flow_axis=state.get("flow_axis"),
        body_min=analysis["bbox_min"], body_max=analysis["bbox_max"],
        domain_min=dmin, domain_max=dmax, grounded=grounded, symmetry_faces=symmetry_faces,
        floor=floor_of(state.get("up_axis")))


async def _preflight_stopped(publish: ExecutionEventPublisher, workspace: Path,
                             refusal: PreflightRefusal) -> None:
    """Every pass was refused before meshing: record the refusal for the executor (which reports
    it as the gate it stands in for), and tell the user now, in the words the final message will
    use."""
    from meshpipeline.contracts.failure_cause import describe
    refusal.write(workspace)
    what, _next = describe(refusal.cause, refusal.facts, engine="snappyHexMesh")
    await publish.aerror(what or "Stopped before meshing: the planned mesh could not meet what "
                                 "was approved.",
                         op_id=f"snappy:preflight-refused:{refusal.gate}")


def _box_patch_names(patches: list) -> frozenset[str]:
    """The external box's own patches: the far field (under its DECLARED name - the box writes it
    under that name), a declared ground plane and declared symmetry planes. Everything else in the
    boundary is the body - its wall and any regions it was split into - so this is what a count of
    the body's faces leaves out."""
    from meshpipeline.engines.declared_boundary import farfield_name, symmetry_names
    names = {farfield_name(patches)}
    names.update(symmetry_names(patches))
    ground = ground_patch_name(patches)
    if ground:
        names.add(ground)
    return frozenset(names)


def _body_gap_field(surface):
    """(points, half-gap, area per point) of the gaps between the staged body's separate parts
    (cad/shape_traits.body_gap_field), or None - one body, or a reading that failed. A
    measurement is an optimisation, never fatal."""
    try:
        from meshpipeline.cad.shape_traits import body_gap_field
        from meshpipeline.cad.thin_features import staged_triangles
        return body_gap_field(staged_triangles(surface.path))
    except Exception:  # noqa: BLE001
        logger.warning("external build: the body-gap field could not be read - no gap "
                       "refinement", exc_info=True)
        return None


def _plan_surface(state, workspace):
    from meshpipeline.cad.staging import staged_surface
    from meshpipeline.pipeline.geometry_state import materialized as _materialized
    return staged_surface(_materialized(state), Path(workspace) / "input.stl")


async def _sealed_cavities(cache: dict, surface, rec: dict, strategy: dict):
    """The external body's sealed-space reading at this plan's wall cell (engines/sealed_cavities),
    measured once per cell size per build and off the event loop. None when switched off or not
    measurable - the case is then authored exactly as before."""
    if not scfg.SNAPPY_SEAL_CAVITIES:
        return None
    try:
        from meshpipeline.engines.snappy.layer_policy import intended_surface_cell
        key = round(float(intended_surface_cell(rec, strategy)), 12)
    except (TypeError, ValueError, KeyError, IndexError):
        return None
    if not (key > 0.0) or getattr(surface, "path", None) is None:
        return None
    if key not in cache:
        import asyncio as _asyncio

        from meshpipeline.cad.thin_features import staged_triangles
        from meshpipeline.engines.sealed_cavities import read_cavities

        def _read():
            try:
                # the staged triangles, one for one: wet_sides indexes them for the layer policy
                return read_cavities(staged_triangles(surface.path), cell_m=key)
            except Exception:  # noqa: BLE001 - a reading is an improvement, never a prerequisite
                logger.warning("sealed-cavity reading failed; meshing without it", exc_info=True)
                return None
        cache[key] = await _asyncio.to_thread(_read)
    return cache[key]


async def _wetted_field(cache: dict, surface, reading, fallback):
    """The thin-feature field to classify: re-measured with the reading's wetted sides when there
    is a reading (the faces only a sealed space touches drop out, and the thin class is read
    across the fluid), else the build's own field unchanged."""
    if reading is None or fallback is None:
        return fallback
    key = id(reading)
    if key not in cache:
        import asyncio as _asyncio

        from meshpipeline.engines.snappy import layer_policy as LP
        field = await _asyncio.to_thread(LP.measure_field, surface, reading.wet_sides)
        cache[key] = field if field is not None else fallback
    return cache[key]


def _sealed_note(reading) -> str:
    """The carving note's tail when spaces inside the body are kept out of the mesh."""
    if reading is None or not reading.cavities:
        return ""
    n = len(reading.cavities)
    vol = sum(c.volume_m3 for c in reading.cavities)
    return (f"; {n} enclosed space{'s' if n > 1 else ''} inside the body ({vol * 1e6:.3g} cm³) "
            f"reach{'' if n > 1 else 'es'} the outside only through gaps narrower than "
            f"{reading.seal_gap_m * 1e3:.2g} mm - too narrow to mesh flow through - so "
            f"{'they are' if n > 1 else 'it is'} kept out of the mesh and the gaps are closed")


def _pass_shape(q: dict, wall_faces: int) -> str:
    _cells = f"{int(q['cells']):,}" if q.get("cells") else "no"
    _skew = int(q.get("skew_faces") or 0)
    return (f"{_cells} cells, {wall_faces:,} faces on the body"
            + (f", {_skew:,} skewed" if _skew else ", none skewed"))


def _repair_after_fold(workspace: Path, q: dict, *, production: bool, repairable: bool,
                       surface, rec: dict | None, strategy: dict, job_id: str,
                       not_layers: list | None = None) -> str | None:
    """After a pass whose prism layers folded into invalid cells, record a LOCAL repair for the
    next pass and say so in the engineer's words; None when there is nothing to repair here - a
    clean pass, a wall the repair may not split, no located spot on the wall, or every repair
    stage spent. The spots come from checkMesh (foam_exec.fatal_points); a spot off the wall is
    no prism fold and is left to the planner. When every spot lies where the layers were already
    taken out, `not_layers` (if given) gets True: the layers did not cause this fold."""
    from meshpipeline.cad.thin_features import staged_triangles
    from meshpipeline.engines.snappy import layer_policy as LP
    if production or not repairable or rec is None or not LP.is_layer_fatal(q):
        return None
    pts = q.get("fatal_points") or []
    if not pts:
        return None
    try:
        tris = staged_triangles(surface.path)
        surf_cell = LP.intended_surface_cell(rec, strategy)
        on_wall = LP.points_on_wall(pts, tris, LP.repair_radius_m(surf_cell, LP.MAX_REPAIR_STAGE))
    except Exception:  # noqa: BLE001 - a repair is an improvement, never a prerequisite
        logger.warning("layer repair: the folded spots could not be placed on the wall - "
                       "job_id=%s", job_id, exc_info=True)
        return None
    if not on_wall:
        return None
    prev = LP.read_repair(workspace)
    if prev:
        # a spot inside the area the last repair already stripped of layers is no layer fold:
        # cutting more layers cannot fix it (the Camaro's snapped cells folded at the very same
        # spot with no layer within 100 mm), so it goes to the planner instead
        done = LP.repair_mask([[p, p, p] for p in on_wall], prev["points"],
                              LP.repair_radius_m(surf_cell, prev["stage"]))
        on_wall = [p for p, inside in zip(on_wall, done) if not inside]
        if not on_wall:
            logger.info("layer-fatal pass: every folded spot lies inside the area already "
                        "repaired - not a prism-layer fold; no further layer repair - job_id=%s",
                        job_id)
            if not_layers is not None:
                not_layers.append(True)
            return None
    rep = LP.escalate_repair(workspace, on_wall)
    if rep is None:
        return None
    radius = LP.repair_radius_m(surf_cell, rep["stage"])
    logger.info("layer-fatal pass: %d folded spot(s) on the wall - local layer repair stage %d, "
                "%d spot(s), radius %.4g m (same plan) - job_id=%s", len(on_wall), rep["stage"],
                len(rep["points"]), radius, job_id)
    n = len(rep["points"])
    return (f"its prism layers folded into invalid cells at {n} spot{'s' if n != 1 else ''} on "
            f"the body, so the next pass leaves the layers out within {_mm(radius)} of "
            f"{'those spots' if n != 1 else 'that spot'} and keeps the full layer count "
            "everywhere else")


async def _build_snappy_deterministic(workspace: Path, state: PipelineState, *, job_id: str,
                                      publish: ExecutionEventPublisher,
                                      initial_plan: dict | None,
                                      run: BuilderDriverRun) -> bool:
    import json as _json
    import time as _time

    from meshpipeline.cad.analysis import analyze_surface, recommend_refinement

    # The staged surface is metres; this states which conversion produced it so the domain
    # bounds, refinement sizes and cell targets derived below are physical.
    from meshpipeline.cad.staging import staged_surface
    from meshpipeline.engines.snappy import layer_policy as LP
    from meshpipeline.engines.snappy import snappy_runner as R
    from meshpipeline.engines.snappy.planner import clamp_cell_budget, plan_with_accounting
    from meshpipeline.engines.workspace_facts import contract_wall_patch as _contract_wall_patch
    from meshpipeline.pipeline.geometry_state import materialized as _materialized
    _surface = staged_surface(_materialized(state), workspace / "input.stl")
    analysis = analyze_surface(_surface)
    # THIN-FEATURE FIELD - measured once per build (the geometry is fixed across passes; only
    # the strategy changes). None disables the local layer policy for this whole build.
    _thin_field = LP.measure_field(_surface)
    # THE GAPS BETWEEN THE BODY'S PARTS - measured once per build too: each pass boxes the ones
    # its wall cell leaves under 13 across (snappy_runner.render_snappy_case, engines/gap_sizing)
    _gap_field = _body_gap_field(_surface)
    # the escalation ladder's durable stage: 0 on a fresh geometry, advanced by layer-fatal
    # passes below, carried across pipeline retries via the sibling attempt's fact
    _esc_stage = LP.read_escalation(workspace)
    # sealed-space readings, one per wall-cell size this build plans (engines/sealed_cavities),
    # and the thin-feature field re-read with each reading's wetted sides
    _cavity_cache: dict = {}
    _part_cache: dict = {}
    _field_cache: dict = {}
    _frontal_cache: dict = {}

    # SYMMETRY (3D external) comes in two shapes, told apart by how many patches were declared:
    # ONE is a half-model, cut on a plane, meshed on one side; TWO is a 2.5D slab - an extruded
    # section whose both end caps are symmetry planes. Either way, resolve it HERE and fail fast
    # if the geometry cannot carry what was declared, rather than build a mesh that dies on the
    # patch contract with "zero faces" and burns every retry after the mesh is already paid for.
    symmetry = None
    # EVERY declared symmetry patch, not just the first. Taking only the first silently dropped
    # the second one: blockMesh never created that face, the manifest contract still expected it,
    # and the run died on "zero faces" AFTER a production-grade mesh had already been built and
    # paid for. Two declared patches is the 2.5D slab case and needs both ends emitted.
    _sym_names = [p.get("name") for p in (state.get("intake_patches") or [])
                  if (p.get("type") or "").strip() == "symmetry" and p.get("name")]
    # GROUND PLANE - a body standing on the ground. The declared ground wall is the box's floor,
    # laid at the body's lowest z by the domain (snappy_runner.domain_from_strategy), not a region
    # of the geometry. Like symmetry it claims a box face, so it shares this module's one refusal
    # and one note: every publication here is a certified user-facing message.
    _ground = ground_patch_name(state.get("intake_patches") or [])
    _refusal, _refusal_op = "", ""
    _slab = len(_sym_names) >= 2
    if _sym_names and (state.get("dimensionality") or "3D").upper() == "3D":
        # ONE declared patch is a half-model; TWO is a swept slab. Same decision, same two
        # outcomes, so they share this module's refusal and its note rather than adding sites:
        # every publication here is a certified user-facing message, and two ways of saying
        # "symmetry could not be placed" is one more than the reader needs.
        symmetry = (R.detect_slab_symmetry(analysis, _sym_names[0], _sym_names[1]) if _slab
                    else R.detect_symmetry_plane(analysis, _sym_names[0],
                                                 flow_axis=state.get("flow_axis")))
        if symmetry is None:
            _refusal_op = "snappy:symmetry-unusable"
            _refusal = (
                (f"Two symmetry boundaries were declared ('{_sym_names[0]}', '{_sym_names[1]}'), "
                 "which describes an extruded section meshed as a slab - but this geometry has "
                 "no pair of flat end caps to place them on."
                 if _slab else
                 f"The symmetry boundary '{_sym_names[0]}' was declared, but the geometry is not "
                 "a half-model - it has no coplanar cut face to place a symmetry plane on (a "
                 "full-span body straddles the centreline).")
                + " Mesh the full domain without symmetry, or supply a half-model.")
    # THE FLOOR FOLLOWS THE UP AXIS the user confirmed on the stage (INS-9): z-min on a +z-up
    # file, y-min on a +y-up one. A hard-coded z refused flow along z over a Y-up file's floor.
    _floor = floor_of(state.get("up_axis"))
    _up_letter = "xyz"[int(_floor[0])]
    if _ground and not _refusal:
        _axis = str(state.get("flow_axis") or "").strip().lower()
        if _axis[-1:] == _up_letter:
            _refusal_op = "snappy:ground-unusable"
            _flat = [("+" + a, "-" + a) for a in "xyz" if a != _up_letter]
            _refusal = (f"The ground '{_ground}' lies under the body, across {_up_letter} (up is "
                        f"{up_word(_floor)}), but the flow was declared along {_axis} - into the "
                        "ground. Say which way along the ground the flow travels ("
                        + ", ".join(x for pair in _flat for x in pair)
                        + f"), or say which way is up in the file, or drop '{_ground}' if the body "
                        "is free in the flow.")
        elif symmetry and int(symmetry["axis"]) == int(_floor[0]) and (
                symmetry.get("slab") or symmetry.get("side") == _floor[1]):
            _refusal_op = "snappy:ground-unusable"
            _refusal = (f"The ground '{_ground}' and the symmetry plane both fall on the bottom "
                        "face of the domain, and one face can be only one boundary. Drop the "
                        f"symmetry to mesh the whole body on the ground, or drop '{_ground}'.")
    if _refusal:
        await publish.aerror(_refusal, op_id=_refusal_op)
        # RECORDED for the executor, not only said on the live line: without the record the run
        # ended as "stopped while preparing the mesh - the notes above say what it stopped on"
        # (job dce77409: a symmetry plane approved through a whole body), and the reason never
        # reached the closing message. It is the approved SETUP the box cannot carry, not the file.
        from meshpipeline.contracts.failure_cause import FailureCause
        PreflightRefusal(
            gate="finalize", cause=FailureCause.NOT_BUILT.value,
            builder_text=f"[SETUP_UNUSABLE] {_refusal}",
            facts={"engine": "snappyHexMesh", "reason": _refusal, "setup": True,
                   "before_meshing": True, "deterministic": True,
                   "meshers_started": 0}).write(workspace)
        return False
    # WHERE THE FLOOR GOES, measured once per build from the body itself (the geometry is fixed
    # across passes). A body resting on a flat face keeps the floor at its lowest point; one that
    # meets it at points or lines - wheels, a nose curling down onto the floor - gets the floor
    # raised a few millimetres into it, so the contact is a flat patch and not a wedge of fluid
    # that closes to nothing (engines/ground_contact.py). A body that cannot be measured keeps
    # the floor at its lowest point, which is how every grounded case was built before.
    _contact = None
    if _ground:
        try:
            _contact = R.measure_ground_contact(workspace, floor=_floor)
        except Exception:  # noqa: BLE001 - a measurement, never a reason to stop the build
            logger.warning("ground contact not measured - the floor goes at the body's lowest "
                           "point (job_id=%s)", job_id, exc_info=True)
    _layout: list[str] = []
    if symmetry is not None:
        # `axis` is the INDEX every other consumer indexes with (snappy_runner's _BOX_FACES and
        # domain bounds); the reader is told which axis that is, not the number.
        _layout.append(
            f"Extruded slab detected - symmetry on both {'XYZ'[int(symmetry['axis'])]} end faces "
            f"('{symmetry['lo_name']}', '{symmetry['hi_name']}'); the domain is not padded along "
            "that axis."
            if _slab else
            f"Half-model detected - mirroring on the {'XYZ'[int(symmetry['axis'])]} cut face "
            f"and meshing one side only (boundary '{symmetry['name']}')")
    if _ground:
        _layout.append(
            "The body stands on the ground - "
            + (describe_contact(_contact) if _contact is not None else
               f"the floor of the domain sits at its lowest point along {up_word(_floor)}")
            + f". The floor is the wall '{_ground}'; the other box faces stay far field.")
    if _layout:
        await publish.anote(
            ("; ".join(_layout)),
            op_id="snappy:symmetry-detected" if symmetry is not None else "snappy:ground-plane")
    # the patches blockMesh makes from the BOX, not the body: none of their faces is the body's
    _box_patches = _box_patch_names(state.get("intake_patches") or [])
    # the box faces the symmetry claims - they lie on the body by design, so the extent gate owes
    # them no margin: judged here before meshing, and recorded for the manifest after it
    _sym_faces = R.symmetry_box_faces(symmetry)
    # the names the approved declaration gives the far field and the body's walls - the box and
    # the staged surface are written under exactly these (engines/declared_boundary.py)
    from meshpipeline.engines.declared_boundary import body_walls as _declared_body_walls
    from meshpipeline.engines.declared_boundary import farfield_name as _farfield_name
    _farfield = _farfield_name(state.get("intake_patches") or [])
    _body_walls = _declared_body_walls(state.get("intake_patches") or [])

    plan = initial_plan
    # retry mode arrives with a prior failure but no pre-made plan → seed the first re-plan with it
    feedback = (state.get("classifier_result", {}) or {}).get("summary", "") \
        or state.get("reviewer_feedback", "")
    # PLANNER MEMORY: the plan the last attempt used, so the planner REVISES it (a delta) instead of
    # re-deriving the same numbers. Seed from the pre-made plan, or a plan carried from a prior
    # (across-node) attempt via .last_plan.json.
    previous_plan = initial_plan
    if previous_plan is None and (workspace / ".last_plan.json").exists():
        try:
            previous_plan = _json.loads((workspace / ".last_plan.json").read_text())
        except Exception:  # noqa: BLE001
            previous_plan = None
    if previous_plan is None:
        # a fresh retry workspace has no memory of its own - revise the SIBLING attempt's plan
        # rather than re-deriving from nothing (re-derivation is how plan fields get lost)
        previous_plan = _sibling_plan_memory(workspace)
    max_attempts = int(scfg.MAX_SNAPPY_ATTEMPTS)
    _reviewed_ws = _reviewed_workspace(state)   # the mesh a review just rejected, on its retry
    last_valid = False   # last attempt produced a VALID (body-fitted, no fatal) mesh, if not clean
    _meshed_any = False                                # did any pass reach the mesher at all
    _domain_refusal: PreflightRefusal | None = None    # the last box the pre-flight refused
    # the plan (and authored case) of the last pass that RAN OUT OF TIME - see the internal build
    _timeout_ref: dict | None = _sibling_timed_out_plan(workspace)
    _timeout_case: dict[str, bytes] | None = None
    rec: dict | None = None                            # the recommendation the pass planned with
    _brake_released = False                            # RUN-8: released at most once a build

    for attempt in range(1, max_attempts + 1):
        _timed_out_now, _repeat_stop, _mesh_minutes = False, False, 0.0
        _kept_cells = 0                                  # TIME-tmp1: a kept pass's snapped cells
        _score = None                                    # G7: this pass's measured standing (_pass_score)
        _braked_now = False
        if plan is None:   # repair: re-plan WITH the previous plan + critique (iterate with memory)
            _po = await plan_with_accounting(
                surface=_plan_surface(state, workspace),
                reference_length_m=state.get("reference_length_m"),
                workspace=workspace, job_id=job_id,
                request_txt=state.get("request_txt", ""),
                mesh_fidelity=state.get("effective_mesh_fidelity", ""),
                prior_feedback=feedback, previous_plan=previous_plan,
                # a real model round deserves the same public lifecycle
                publish=publish, attempt=_attempt_of(state),
                # WHICH re-plan this is. Each meshing pass plans against its own failure, so the
                # pass number is what makes these separate operations rather than one operation
                # arriving three times with three different payloads.
                native_attempt=attempt, plan_call=run.plan_call_index)
            plan = _po.plan
            run.note_plan_round(_po.round)
        strategy = _inherit_durable_plan_fields(plan or {}, workspace)
        # ... and within this attempt: a re-plan that leaves the wake out keeps the last one
        _carried = previous_plan.get("wake") if isinstance(previous_plan, dict) else None
        if strategy.get("wake") is None and _carried is not None:
            strategy = {**strategy, "wake": _carried}
        # after a timeout the next mesh is SMALLER (here the lever is the cell budget, which sets
        # the refinement levels), whatever the re-plan proposed
        # THE PLAN'S BUDGET, as the planner first asked for it: the size brake measures every pass
        # against it (engines/size_brake), however far a re-plan has cut the castellation budget
        _plan_cells = int((_timeout_ref or {}).get("_plan_cells") or strategy.get("max_cells") or 0)
        strategy, _coarsened = _coarsen_after_timeout(_timeout_ref, strategy, internal=False)
        if _plan_cells:
            strategy = {**strategy, "_plan_cells": _plan_cells}
        _learned_k = (_timeout_ref or {}).get("_wall_face_factor")
        if _learned_k:
            # RUN-8: priced on the wall the stopped pass measured (size_brake.learned_face_factor)
            strategy = {**strategy, "_wall_face_factor": float(_learned_k)}
        if strategy.get(_PLAN_MAX_CELLS):
            # a plan carried whole (the same plan again) holds the budget the render raised: the pass starts from the
            # plan's own, and the render prices its boxes in on that once
            _own = {k: v for k, v in strategy.items() if k != _PLAN_MAX_CELLS}
            strategy = {**_own, "max_cells": int(strategy[_PLAN_MAX_CELLS])} if not _coarsened else _own
        previous_plan = strategy                       # remember for the next repair
        _policy = None                                 # this pass's local layer policy, if any
        _repairable = False                            # may a repair split this pass's wall?
        await run.fence("write plan memory")
        _mem = await _op_begin(publish, "author_configuration", run, attempt)
        _write_plan_memory(workspace, strategy)
        _why_coarser = {"broken": "came out broken where its layers were not the cause",
                        "oversize": ("was headed for "
                                     f"{float(((_timeout_ref or {}).get('_oversize') or {}).get('ratio') or 0):.1f} "
                                     "times its cell budget")}.get(str((_timeout_ref or {}).get("_why") or ""),
                                                                  "made no progress")
        await publish.anote(f"Meshing pass {attempt} of {max_attempts} - "
                        f"{_approach_words(strategy)}"
                        + (f" - made coarser because the last pass {_why_coarser}: "
                           f"{_coarsened}" if _coarsened else ""),
                op_id=f"snappy:pass-open:{attempt}")
        if attempt > 1:
            # a new attempt in the run box ("Attempt 2 of 4"), with why and what this pass does differently
            from meshpipeline.contracts import narration as _NT
            await _NT.atry(publish, ("The last pass " + _why_coarser + " · trying again with coarser cells")
                            if _coarsened else "The last pass did not pass every check · trying again a different way",
                            n=attempt, of=max_attempts, op_id=f"snappy:try:{attempt}")
        try:
            # CONFIGURE (deterministic)
            # Clamp the planner's budget to the compute ceiling (safety net - the planner is told
            # the ceiling, but this guarantees the mesh can't exceed what Cloud Run can build or what
            # the executor accepts, so an over-ambitious budget never wastes a run).
            _budget = clamp_cell_budget(strategy.get("max_cells"), ceiling=polcfg.CELL_HARD_LIMIT)
            # If the LAST attempt measurably overshot the ceiling, the inflation ratio is
            # known - correct by arithmetic rather than by hoping the model's next guess is
            # braver. Under a forced 2M ceiling the model's guesses decayed (43%, 7%, 7%) and
            # five attempts died, the last 6% over; this lands the next one 15% UNDER the cap.
            _prev = _prev_attempt_overshoot(workspace)
            if _prev is not None:
                from meshpipeline.engines.snappy.planner import overshoot_corrected_budget
                _corr = overshoot_corrected_budget(_prev[0], _prev[1],
                                                   ceiling=polcfg.CELL_HARD_LIMIT)
                if _corr is not None and _corr < _budget:
                    logger.info("budget overshoot correction: prev asked %.0f got %.0f (x%.2f) - "
                                "requesting %d against ceiling %d",
                                _prev[0], _prev[1], _prev[1] / _prev[0], _corr,
                                polcfg.CELL_HARD_LIMIT)
                    _budget = _corr
            # CFDREQ-1: THE USER'S REQUIREMENTS from their notes (engines/cfd_requirements) - the one seam. Their
            # count beats the plan's budget (an overshoot of it is still corrected), their layer count the plan's
            _ask = _requirements(workspace, "snappy", strategy, state, analysis)
            if _ask is not None:
                _budget = _ask_budget(_ask, _budget, _prev)
                strategy = _ask_strategy(_ask, strategy, _budget)
                # CFDREQ-3: the gaps between the body's parts are sized within the user's own count
                _lim = _plan_limit(_ask)
                if _lim is not None:
                    strategy = {**strategy, "_cell_limit": int(_lim)}
            # TIME-tmp1: THE PASS PLANS TO FIT WHAT IS LEFT OF ITS SHARE of the run's time (engines/cell_need.time_fit)
            # - fewer refinement levels and coarser thin parts, said in the plan line - never a plan its share cannot
            # build (fb8 lab: 13.8 M cells planned into a 39-minute share; no mesh)
            _fit = _time_fit()
            _time_held = _fit is not None and _budget > _fit
            if _time_held:
                logger.info("snappy pass %d: budget %d -> %d cells to fit this attempt's share of the run's time "
                            "(%s) - job_id=%s", attempt, _budget, _fit, _CN_RULE_FIT, job_id)
                _budget = int(_fit) if _fit is not None else _budget
            strategy = {**strategy, "max_cells": _budget}
            if not strategy.get("_plan_cells"):
                # RUN-8: THE PLAN'S BUDGET IS THE FIRST PASS'S. A plan that names no budget (the rules
                # plan: max_cells None) left _plan_cells unset, so each re-plan's record carried the
                # budget the last trip had just cut, and the brake measured every pass against a
                # smaller one: RM5 read 2.9x of 4 M, then 5.2x of 2 M, 4.5x of 1 M - a spiral
                strategy = {**strategy, "_plan_cells": int(_budget)}
            # RUN-9: a count past the standard machine runs on a bigger one, decided before it meshes
            _route_big(workspace, max(_budget, int(strategy.get("_cell_limit") or 0)), job_id=job_id,
                       attempt=attempt)
            rec = recommend_refinement(analysis, max_cells=_budget)
            # THE USER'S CONFIRMED MARGINS WIN. The planner writes domain_margin itself, and a
            # brief cannot bind a model: an F1 front wing confirmed at 10 reference lengths
            # downstream (flow -z) was planned at 5, the reviewer sent it back three times and it
            # shipped with concerns. Each direction the user stated is the number the box gets -
            # in the reference length, the unit the extent gate judges it in; unstated directions
            # keep the planner's sizing.
            strategy = confirmed_margins(strategy, state.get("requested_extents"),
                                         state.get("reference_length_m"))
            # the approved ruler travels with the box it sizes - the same length the extent
            # gate will judge the delivered box in (see domain_from_strategy)
            # PLAN-cfd-6: the cross-section widened for blockage, from the body's own frontal area (read once)
            if "areas" not in _frontal_cache:
                from meshpipeline.engines.far_field import projected_areas_of
                _frontal_cache["areas"] = projected_areas_of(workspace / "input.stl")
            _blockage: dict = {}
            dmin, dmax = R.domain_from_strategy(analysis, strategy, symmetry,
                                                flow_axis=state.get("flow_axis"),
                                                ruler_m=state.get("reference_length_m"),
                                                ground=bool(_ground), contact=_contact, floor=_floor,
                                                frontal_m2=_frontal_cache["areas"], blockage=_blockage)
            _say_blockage(workspace, _blockage)
            # DOMAIN PRE-FLIGHT, before the box is written: the post-mesh extent gate measures
            # exactly this prepared box, so a box it would block is known now. Re-plan instead of
            # meshing it (nothing is written yet, so the previous pass's files stay as they were).
            _dom = _domain_preflight(state, analysis, dmin, dmax, grounded=bool(_ground),
                                     symmetry_faces=_sym_faces)
            if _dom is not None:
                raise PreflightStop(_dom)
            wall = _contract_wall_patch(workspace) or "body"
            # SEALED SPACES: a hollow body's inside, reached by the far field only through gaps
            # too narrow to mesh, is kept out of the mesh (engines/sealed_cavities.py) - and the
            # faces only it touches are no part of the wall the layer policy judges
            _cavities = await _sealed_cavities(_cavity_cache, _surface, rec, strategy)
            _field = await _wetted_field(_field_cache, _surface, _cavities, _thin_field)
            # LOCAL LAYER POLICY - classification against THIS plan's wall-cell scale. None
            # (no thin features, policy off, no layers requested) authors the historical case
            # exactly; otherwise razor/thin regions get locally fewer, thinner layers instead
            # of one global count that folds at the sharp features or collapses everywhere.
            _policy = LP.plan_layer_policy(_field, rec=rec, strategy=strategy,
                                           wall_name=wall, stage=_esc_stage)
            # LOCAL REPAIR: once a pass's layers folded, the spots checkMesh named lose their
            # layers on this pass - and only they; every other face keeps the full request
            _repair = LP.read_repair(workspace)
            _repair_policy = LP.plan_repair_policy(_policy, rec=rec, strategy=strategy,
                                                   wall_name=wall, repair=_repair)
            if _repair_policy is not None:
                _policy = _repair_policy
            prep = R.prepare_surface(
                workspace, geometry_file="input.stl", domain_min=dmin, domain_max=dmax,
                wall_patch=wall, farfield_patch=_farfield, feature_angle=150,
                reference_length_m=strategy.get("reference_length_m"),
                region_labeler=LP.make_region_labeler(_policy, wall) if _policy else None,
                body_walls=_body_walls or None, symmetry_faces=_sym_faces)
            _policy = LP.reconcile_policy(_policy, prep.get("surface_regions") or [], wall)
            # a repair needs a wall it may split: the user's own named parts are never split
            _repairable = LP.can_split(prep.get("surface_regions") or [], wall)
            await _op_end(publish, _mem, "author_configuration", {"stage": "plan"}, True)
            await run.fence("author mesh specification")
            _spec = await _op_begin(publish, "validate_configuration", run, attempt)
            # regions reach the dict whenever the staged surface carries them: the policy's own
            # synthetic split, or the several walls the user declared on a multi-part surface.
            # Left out, snappyHexMesh names each part <surface>_<part> and no approved name has
            # faces. Only the policy's split is folded back after meshing.
            _split = _policy is not None and _policy.mode == "split"
            _dict_regions = prep.get("surface_regions") or None
            # PLAN-cfd-4: THE SIZES THE NOTES ASK FOR ON PARTICULAR PARTS (engines/snappy/part_levels), read once
            # per run (the reading the user checked before approval first); each pass writes them on its own cell
            if "got" not in _part_cache:
                _part_cache["got"] = await _part_sizes(workspace, state, job_id=str(job_id or ""), run=run)
            _part_got = _part_cache["got"]
            _write_part_surfaces(workspace, _part_got, prep.get("surface_regions") or [])
            summary = R.render_snappy_case(
                workspace, surface_name=prep["surface_name"], feature_file=prep["feature_file"],
                analysis=analysis, recommendation=rec, domain_min=dmin, domain_max=dmax,
                strategy=strategy, dimensionality=state.get("dimensionality", "3D"),
                symmetry=symmetry, surface_regions=_dict_regions,
                layer_counts=LP.layer_counts_for(_policy),
                layer_overrides=LP.overrides_for(_policy), ground=_ground,
                farfield=_farfield, class_regions=_split,
                outside_points=[c.point for c in _cavities.cavities] if _cavities else None,
                # the wake behind the body, along the declared flow, in the approved ruler
                wake=WakeRequest(knobs=strategy.get("wake"), flow_axis=state.get("flow_axis"),
                                 ruler_m=state.get("reference_length_m")
                                 or strategy.get("reference_length_m")),
                contact=_contact,
                # the gaps between the body's parts, 13 cells across (engines/gap_sizing)
                gap_field=_gap_field,
                part_sizes=_part_got, ground_floor=_floor,
                requirements=_ask)
            if summary.get("requirements_lines") and not _part_cache.get("req_said"):
                _part_cache["req_said"] = True
                await _say_requirements(publish, summary["requirements_lines"], job_id=str(job_id or ""))
            if _part_got and not _part_cache.get("said"):
                _part_cache["said"] = True
                await _say_part_levels(workspace, publish, _part_got, summary.get("part_levels"),
                                       job_id=str(job_id or ""))
            if int(summary.get("max_cells") or 0) > int(strategy.get("max_cells") or 0):
                # the gap boxes raised snappy's cell ceiling: the plan memory carries the budget
                # the pass really used, so an overshoot correction reads it right - and the plan's own budget beside
                # it (_PLAN_MAX_CELLS), which a retry inherits so the boxes are priced in once
                strategy = {**strategy, "max_cells": int(summary["max_cells"]),
                            _PLAN_MAX_CELLS: int(strategy.get(_PLAN_MAX_CELLS) or strategy.get("max_cells") or 0)}
                _write_plan_memory(workspace, strategy)
                # RUN-18 x RUN-9: the plan grew to what the part needs (its thin parts, gaps, the body at its floor) -
                # the machine is picked again on the cells it now plans, before it meshes
                _route_big(workspace, int(summary["max_cells"]), job_id=job_id, attempt=attempt)
            # the honest record travels with the case: the manifest reports the per-region
            # layer decisions this pass actually authored (stale records are removed)
            LP.write_layer_policy(workspace, _policy)
            # The case is authored, so the operation this pass opened is CLOSED. Without this the
            # reader was left with a validation that started every pass and never finished.
            await _op_end(publish, _spec, "validate_configuration",
                    {"surface_level": summary.get("surface_level")}, True)
            run.note_authoring()
            # A retry the review caused that wrote the very case the review rejected would only
            # rebuild the rejected mesh: stop here, before the mesher is paid for again.
            _stop_on_repeated_case(workspace, _reviewed_ws, job_id=job_id,
                                   where=f"external pass {attempt}")
            # ... and the same for a case that just ran out of time
            if _repeats_timed_out_case(workspace, _timeout_case):
                if (_timeout_ref or {}).get("_why") != "oversize" or _brake_released:
                    raise TimedOutCaseRepeats(f"external pass {attempt}")
                # ... but a case the SIZE BRAKE stopped is no clock's: when its re-plan can make it
                # no smaller, stopping it again only ends the run with no mesh (RUN-8) - it runs once
                # more, the brake released, and its size is said
                _brake_released = _release_size_brake(
                    workspace, (_timeout_ref or {}).get("_oversize") or {}, attempt=attempt, job_id=job_id)
                if not _brake_released:
                    raise TimedOutCaseRepeats(f"external pass {attempt}")
                await publish.anote(f"Meshing pass {attempt}: the last pass was stopped as bigger than "
                                    "its plan, and no re-plan makes it smaller - meshing it at the size "
                                    "it needs", op_id=f"snappy:brake-released:{attempt}")
            _thin_said = str(summary.get("thin_note") or "")
            _time_held = _time_held or _held_by_time(workspace)
            await publish.anote("Shaping the cells around your part - "
                            + (f"{_CN_TIME_WORDS}: " if _time_held and _CN_TIME_WORDS not in _thin_said else "")
                            + _sizes_words(summary)
                            + f"{summary['n_layers']} wall layers"
                            + _sealed_note(_cavities)
                            + (f"; {summary['wake_note']}" if summary.get("wake_note") else "")
                            + (f"; {summary['gap_note']}" if summary.get("gap_note") else "")
                            + (f"; {summary['size_note']}" if summary.get("size_note") else "")
                            + (f"; {summary['thin_note']}" if summary.get("thin_note") else ""),
                    op_id=f"snappy:carving:{attempt}")
            # THE PLAN, as the run's live line shows it: how big, how many wall layers, where finer
            await publish.aplan(cells=strategy.get("max_cells"), layers=summary.get("n_layers"),
                                refinements=plan_refinements(
                                    surface_level=summary.get("surface_level"),
                                    wake=bool(summary.get("wake_note")),
                                    boxes=len(strategy.get("local_boxes") or [])),
                                op_id=f"snappy:plan:{attempt}")
            if attempt == 1:
                from meshpipeline.contracts import narration as _N
                _base_m, _wall_m = _cell_sizes(summary)
                for _i, _line in enumerate(_N.cfd_plan_lines(
                        internal=False, cells=strategy.get("max_cells"), layers=summary.get("n_layers"),
                        wake=bool(summary.get("wake_note")), boxes=len(strategy.get("local_boxes") or []),
                        base_m=_base_m, wall_m=_wall_m)):
                    await _N.asay(publish, _line, op_id=f"snappy:say:{attempt}:{_i}")
            # THE WHOLE DESIGN as one receipt, as every route says it (contracts/mesh_design)
            from meshpipeline.contracts import mesh_design as _MD
            # (its size is in its own plan lines above, so the receipt does not say it twice)
            await _MD.apublish(publish, job_id=job_id, workspace=workspace, attempt=attempt)
            # RUN (deterministic; Cloud Run Job / local) + user-facing instrumentation, under the
            # GUARD its planned cells give it (TIME-2) - the only clock, and it decides nothing
            _guard = pass_guard(_budget, job_id=job_id, attempt=attempt, workspace=workspace)
            # CFDREQ-33 amended (rulebook 116): THE RELATIVE RETRY ADDS ONLY THE LAYERS to the previous attempt's
            # kept snapped mesh when its castellation and snapping are this case's (engines/snapped_keep)
            from meshpipeline.engines import snapped_keep as _SK
            _reuse_plan = _SK.adopt(workspace)
            _t_mesh = _time.monotonic()
            result = await _run_snappy_on_its_machine(
                R, workspace, publish, state.get("engine", "snappy"),
                read_purpose(workspace), run=run, native_attempt=attempt)
            _mesh_minutes = (_time.monotonic() - _t_mesh) / 60.0
            if _reuse_plan is not None:
                _say_layer_reuse(result, _reuse_plan, attempt=attempt, minutes=_mesh_minutes, job_id=job_id)
            if result.get("case_contract_mismatch"):
                # the pre-flight refused the case before snappyHexMesh started: the renderer
                # did not write the approved patches, and a re-plan renders the same names. Stop
                # - the executor ends the job on the recorded refusal.
                logger.error("snappy pass %d: case refused by the patch-contract pre-flight - "
                             "job_id=%s: %s", attempt, job_id, result.get("log_tail"))
                return False
            if await _stop_on_launch_failure(workspace, result, publish, attempt=attempt, job_id=job_id):
                return False
            await _tell_leak_writer_fault(result, publish, attempt=attempt, job_id=job_id)
            _meshed_any = True
            if result.get("timed_out") and not result.get("kept_pass"):
                # THE GUARD STOPPED THE PASS (TIME-3): no coarser re-plan - the passes stop, and
                # the attempt is replayed as an infrastructure failure
                _trip_pass(workspace, _guard, attempt)
                raise PassGuardTripped(f"external pass {attempt}")
            elif result.get("oversize"):
                # THE SIZE BRAKE stopped it (engines/size_brake): snappyHexMesh's own count -
                # castellated, or with its layers before they were added - read far past the budget.
                # The next pass is planned with the budget cut by how far over it was headed, and
                # this case is never run again - a deterministic re-plan, no clock involved.
                from meshpipeline.engines.size_brake import scaled_budget_factor
                _braked_now = True
                _over = dict(result["oversize"])
                logger.warning("snappy pass %d: stopped by the size brake - %s cells %s, %.1fx the "
                               "budget of %s - re-planning smaller (job_id=%s)", attempt,
                               _over.get("stage"), _over.get("cells"), float(_over.get("ratio") or 0),
                               _over.get("budget"), job_id)
                _timeout_ref = {**strategy, "_why": "oversize", "_oversize": _over,
                                "_budget_factor": scaled_budget_factor(_over)}
                # RUN-8: what the stopped pass's wall really held, against what its plan priced - the
                # re-plan's estimate (and the body-at-its-floor pricing) works from that, never again
                # from a count three times under what snappyHexMesh builds
                from meshpipeline.engines.size_brake import learned_face_factor, plan_record
                _k = learned_face_factor(_over, plan_record(workspace))
                if _k is not None:
                    _k = max(_k, float(strategy.get("_wall_face_factor") or 1.0))
                    _timeout_ref["_wall_face_factor"] = _k
                    logger.warning("snappy pass %d: the wall holds %.1f times the faces its plan priced "
                                   "(%s castellated, %s with its layers) - the re-plan is priced on that "
                                   "(job_id=%s)", attempt, _k, _over.get("castellated"), _over.get("cells"), job_id)
                _timeout_case = _case_snapshot(workspace)
                _write_timed_out_plan(workspace, _timeout_ref)
            # --- JUDGE (deterministic bar) --- past the post-native fence, so this generation
            # still owns the job and may accept, publish and record the result.
            q = R.check_mesh(workspace)
            await publish.ameshed(q.get("cells"))
            fc = R._patch_face_counts(workspace)
            # faces on the BODY: every box face - far field, ground, symmetry - has faces of its
            # own, and counting one would call a carve that lost the body a captured one
            wall_faces = sum(c for p, c in fc.items() if p not in _box_patches)
            production, reason = _judge_snappy(result, q, wall_faces)
            _score = _pass_score(result, q, wall_faces)
            last_valid = bool(result.get("rc") == 0 and wall_faces > 0 and not q.get("fatal"))
            if result.get("kept_pass"):
                # TIME-tmp1, THE KEPT PASS: stopped by its time with its snapped mesh written whole - that mesh is
                # this pass's (no layers, said), judged like any other, and the passes stop: the time is spent
                last_valid = bool(wall_faces > 0 and not q.get("fatal"))
                production, _kept_cells, _repeat_stop = False, int(result["kept_pass"].get("cells") or 0), True
            run.note_native_run(produced_usable_mesh=last_valid)
        except (_fence.StaleWorkerFenced, StaleExecutionPublish, ReviewedCaseRepeats):
            # NOT a failed attempt. A newer generation owns this job; re-planning against a
            # "failure" that is really supersession would keep a zombie worker meshing. A
            # refused publication says the same thing at the other boundary. A repeated
            # reviewed case is a stop the driver's caller ends the run on, not a pass to re-plan.
            raise
        except PreflightStop as stop:
            # The planned box would fail the extent gate. A re-plan CAN fix that, and costs a
            # planner round rather than a mesh.
            _domain_refusal = stop.refusal
            await _op_end(publish, _mem, "author_configuration", {"stage": "preflight"}, False)
            await publish.anote(f"Pass {attempt} not meshed - the planned far-field box is not "
                                "the size you asked for; re-planning it first",
                                op_id=f"snappy:preflight-replan:{attempt}")
            feedback, plan = stop.refusal.builder_text, None
            continue
        except TimedOutCaseRepeats:
            # nothing was left to make coarser: not run, and the passes stop here
            logger.warning("snappy pass %d authored the case that just came out broken, byte for "
                           "byte - not meshing it again - job_id=%s", attempt, job_id)
            production, reason, q, wall_faces = False, "", {}, 0
            _repeat_stop = True
        except PassGuardTripped:
            logger.warning("snappy pass %d stopped by its guard clock - the passes stop: an earlier "
                           "sound pass is kept (TIME-8), else the attempt ends as an "
                           "infrastructure failure - job_id=%s", attempt, job_id)
            production, reason, q, wall_faces = False, "", {}, 0
            _timed_out_now = _repeat_stop = True
            last_valid = False
        except Exception as exc:  # noqa: BLE001 - a config/run error is just a failed attempt
            logger.exception("snappy attempt %d errored - job_id=%s", attempt, job_id)
            production, reason, q, wall_faces = False, f"attempt errored: {type(exc).__name__}", {}, 0
            last_valid = False

        from meshpipeline.engines.gates import rss_words as _rss
        logger.info("snappy attempt %d - cells=%s wall_faces=%s skew_faces=%s, %s -> %s (job_id=%s)",
                    attempt, q.get("cells"), wall_faces, q.get("skew_faces"), _rss(),
                    "PRODUCTION-GRADE" if production else
                    ("stopped by the size brake (no mesh kept)" if _braked_now else reason[:50]),
                    job_id)
        # A LAYER-FATAL PASS (negative-volume / mis-oriented cells - folding prisms) is repaired
        # where it folded: checkMesh located the invalid cells, and the next pass - the SAME plan -
        # leaves layers out only round those spots (_repair_after_fold). Only when the spots are
        # unknown (no location came back) does the older ladder cut the thin-feature classifier's
        # whole classes: fewer layers at thin regions, then thinner, then none at razor regions.
        # The planner's freeform re-plan stays the answer for every other failure, and for this
        # one once the repair or the ladder is spent.
        _esc_note = ""
        _not_layers: list = []
        _repair_note = _repair_after_fold(workspace, q, production=production,
                                          repairable=_repairable, surface=_surface,
                                          rec=rec, strategy=strategy, job_id=job_id,
                                          not_layers=_not_layers)
        if _not_layers and not production and not _timed_out_now:
            # A FOLD THE LAYERS DID NOT CAUSE IS THIS PLAN'S, NOT THE LAYERS'. The same plan builds
            # the same broken mesh: the enodise splitter plate (an open, non-manifold plate) came
            # back at 2,741,541 cells with the same 705 skewed faces and a face pointing the wrong
            # way on four identical passes, 25-40 minutes each, and the run failed; on the sweep
            # before, the pass that followed a time-out was cut to half the budget and came out
            # production-grade at 1.13 M cells (baseline-main / verify-5fix, 2026-10-17/18). So the
            # plan is recorded as one this shape cannot take, like a plan that ran out of time:
            # the next pass - in this attempt or the next - is made coarser by the same arithmetic,
            # and an identical case is never meshed again.
            _timeout_ref = {**strategy, "_why": "broken"}
            _timeout_case = _case_snapshot(workspace)
            _write_timed_out_plan(workspace, _timeout_ref)
            logger.info("layer-fatal pass not caused by the layers - the next pass is made "
                        "coarser, and this case is not meshed again - job_id=%s", job_id)
        if _repair_note is not None:
            # a repair is in play: the class ladder below never cuts the classifier's classes
            # on top of it (the spots are KNOWN; whole classes are a guess)
            _esc_note = _repair_note
        elif not production and _policy is not None and LP.is_layer_fatal(q) \
                and LP.read_repair(workspace) is None:
            _nxt = LP.escalate(_esc_stage)
            if _nxt is not None:
                _esc_stage = _nxt
                LP.write_escalation(workspace, _nxt)
                _esc_note = (f"escalating the thin-feature layer policy to stage {_nxt} "
                             "(locally fewer/thinner layers at the thin and razor regions)")
                logger.info("layer-fatal pass with a thin-feature policy - escalation stage %d "
                            "(same plan) - job_id=%s", _nxt, job_id)
        # the JUDGEMENT, in the engineer's language. `reason` is the driver's own re-plan
        # note (not another agent's private feedback), so it may be shown.
        _shape = _pass_shape(q, wall_faces)
        if production:
            await publish.anote(f"Pass {attempt} produced a production-grade mesh - {_shape}",
                    op_id=f"snappy:pass-outcome:{attempt}")
        else:
            await publish.anote(f"Pass {attempt} "
                    + (f"fell short - {_shape}; {_esc_note}" if _esc_note else
                       _shortfall(_shape, reason, timed_out=_timed_out_now,
                                  kept_sound=_sound_kept(workspace),
                                  minutes=_mesh_minutes, repeat=_repeat_stop,
                                  last=attempt == max_attempts,
                                  by_clock=_by_clock(workspace), kept_pass=_kept_cells)),
                    op_id=f"snappy:pass-outcome:{attempt}")
        if production:
            _drop_sound_mesh(workspace)
            return True                    # valid mesh is in the workspace; executor takes over
        if last_valid and attempt < max_attempts and not _repeat_stop:
            # sound but not as clean as we aim for: kept aside while the next pass tries
            _keep_sound_mesh(workspace, _score)
        if _repeat_stop:
            break
        if _esc_note:
            feedback, plan = reason, strategy   # deterministic retry: same plan, escalated policy
        else:
            feedback, plan = reason, None  # re-plan against the concrete failure next attempt

    # Exhausted the attempts. Hand a best-effort VALID mesh to the executor/reviewer (they make the
    # final delivery call); only a genuinely invalid last mesh (no body captured) is a hard fail.
    # A broken last pass gives way to the newest sound mesh an earlier pass kept (LAD-cfd-3).
    last_valid = _end_passes(workspace, last_valid, job_id, _score if last_valid else None)
    logger.warning("snappy build exhausted %d attempts - job_id=%s (last_valid=%s)",
                   max_attempts, job_id, last_valid)
    if last_valid:
        await publish.anote("Meshing passes exhausted - submitting the best mesh built "
                     "(valid, but not as clean as we aim for)",
                op_id="snappy:passes-exhausted")
    elif not _meshed_any and _domain_refusal is not None:
        # Every pass was refused before meshing: say so, rather than let the executor find an
        # empty workspace and report a mesher that "did not finish".
        await _preflight_stopped(publish, workspace, _domain_refusal)
    return last_valid


def _bind_declared_ports(t: dict, intake_patches: list, *, bore: bool = True
                         ) -> tuple[dict, str, str]:
    """Engine-shared binding seam - see port_binding.bind_intake (one implementation, so a
    combiner binds identically whichever engine meshes it)."""
    # INS-54: openings measured elsewhere than the confirmed ones -> the inside wrap from the confirmed ones
    from meshpipeline.cad.alpha_wrap.inside_stage import bind_or_wrap
    return bind_or_wrap(t, intake_patches, bore=bore)


def _lid_hydraulic_diameters(srcs: dict, wall_key: str) -> dict:
    """{port: hydraulic diameter of its staged lid} (engines/passage); {} when none reads."""
    from meshpipeline.engines.passage import lid_hydraulic_diameters
    try:
        return lid_hydraulic_diameters(srcs, wall_key)
    except Exception:  # noqa: BLE001 - a measurement is an optimisation, never fatal
        logger.exception("lid hydraulic diameters failed - sizing from the port areas")
        return {}


def _port_hydraulic_diameters(srcs: dict, wall_key: str, intake_patches: list) -> dict:
    """{port: hydraulic diameter}: the smaller of the staged lid's (4 x area / perimeter) and the
    declared size's (a bore, an annulus's D - d, a rectangle's 2wh / (w + h))."""
    from meshpipeline.engines.passage import declared_hydraulic_diameters
    out = dict(_lid_hydraulic_diameters(srcs, wall_key))
    for name, v in declared_hydraulic_diameters(intake_patches).items():
        out[name] = min(float(out.get(name) or float("inf")), float(v))
    return out


def _bore_port_name(t: dict) -> str:
    """The port _bore_area_m2 sizes from: the largest declared inlet (any port without one)."""
    def _opening(p: dict) -> float:
        v = p.get("opening_area_m2")
        return float(v) if v is not None else float(p.get("area_m2") or 0.0)
    ports = (t.get("binding") or {}).get("ports") or []
    if ports:
        pool = [p for p in ports if p.get("role") == "inlet"] or list(ports)
        return str(max(pool, key=_opening).get("name"))
    return "inlet"


def _reading_vouched(t: dict, raw, ports: dict, what: str) -> bool:
    """Whether the ports vouch for a passage reading `raw` (points, faces, radius) of the wall `t` describes."""
    from meshpipeline.engines.passage import (
        FLUID_BOUNDARY_LOW,
        field_radius_stats,
        typical_passage_vouched,
        vouched_by_ports,
    )
    # every port's size vouches (#156); a fluid domain's whole wall may read down to
    # FLUID_BOUNDARY_LOW of the smallest port (#166)
    _chord = field_radius_stats(*raw)
    _low = FLUID_BOUNDARY_LOW if t.get("wall_bounds_fluid") else 0.3
    # CFDREQ-39: a hollow part's reading is also vouched for by its typical passage (its narrow spots are the gap
    # plan's to refine, not a reason to refuse the whole reading)
    if ports and not vouched_by_ports(_chord, ports, low=_low) and (
            t.get("wall_bounds_fluid") or not typical_passage_vouched(_chord, ports)):
        logger.info("narrow passages: %s is not the passage the ports describe - no local refinement (read p05 %s "
                    "m, median %s m; ports %s-%s m; band %.2f-1.5; fluid boundary %s)", what, _chord.get("p05"),
                    _chord.get("median"), ports.get("min"), ports.get("max"), _low,
                    bool(t.get("wall_bounds_fluid")))
        return False
    return True


def _staged_passage_field(t: dict, srcs: dict, wall_key: str, intake_patches: list, named: list | None = None):
    """(points, radius, wall area per point) of the staged cavity wall, held near each declared
    port to its half flow-width (engines/passage.staged_passage_field); None when unreadable,
    or when the ports do not vouch for the reading (a hollow part's outer skin read instead of
    its bore: the boxes would be placed by a passage that is not there).

    CFDREQ-58: the reading the plan uses is the FLUID's - read from the staging's proven seed, so faces no fluid
    touches (a sealed bolt hole, the outer skin) are not read and every chord runs into the fluid; on the wrap rung, on
    the part's own faces as drawn (cad/surface_wrap.DRAWN_KEY), never on the wrap's terraced skin. It only ever
    REMOVES readings: the ports judge the reading as it always was, and a reading they refuse stays refused - then a
    fluid reading they would accept is handed to `named` (the gap plan names it, not resolved)."""
    from meshpipeline.engines.passage import point_areas, port_radius_stats, staged_passage_field
    seed = t.get("interior_point")
    _t_read, _srcs_read = t, srcs
    _drawn = t.get("drawn_stls") if isinstance(t.get("drawn_stls"), dict) else None
    if _drawn and wall_key in _drawn and all(Path(str(p)).exists() for p in _drawn.values()):
        # the wrap rung: both readings are the part's as drawn - the ports judge it as they judged the drawn surface
        _t_read = {**t, "wall_bounds_fluid": bool(t.get("drawn_wall_bounds_fluid"))}
        _srcs_read = {k: Path(str(v)) for k, v in _drawn.items()}
        logger.info("narrow passages (CFDREQ-58): a wrapped wall - its passages are read on the part's own faces")
    plain = staged_passage_field(_t_read, _srcs_read, wall_key, intake_patches, corrected=False)
    raw = (staged_passage_field(_t_read, _srcs_read, wall_key, intake_patches, corrected=False, fluid_seed=seed)
           if seed is not None else plain)
    if raw is None:
        return None
    ports = port_radius_stats(t.get("openings"),
                              _port_hydraulic_diameters(_srcs_read, wall_key, intake_patches))
    plain_ok = plain is not None and _reading_vouched(_t_read, plain, ports, "the staged wall's reading")
    fluid_ok = raw is plain and plain_ok or raw is not plain and _reading_vouched(
        _t_read, raw, ports, "the fluid's reading (CFDREQ-58)")
    if not (plain_ok and fluid_ok):
        if fluid_ok and named is not None:
            pts, faces, r = staged_passage_field(t, srcs, wall_key, intake_patches, field=raw)
            named.append((pts, r, point_areas(pts, faces), faces))
        return None
    pts, faces, r = staged_passage_field(t, srcs, wall_key, intake_patches, field=raw)
    # the faces travel too: a narrow spot's own wall is what its refinement is measured from
    # (_narrow_surfaces), so the cells refined are the passage's, not a box round it
    return pts, r, point_areas(pts, faces), faces


#: The cells across a narrow passage its local refinement aims at (engines/passage).
_PASSAGE_TARGET = 13.0


def _narrow_passage_boxes(field, *, wall_cell: float, budget_cells: float | None,
                          target: float = _PASSAGE_TARGET, detect: float | None = None) -> list:
    """Refinement boxes, in render_internal_case's thin-region form ({min, max, level_bump} over
    the level whose cell is `wall_cell`), for every passage that cell puts under `detect` cells
    across (default `target`), each refined to `target` across (engines/passage.
    narrow_passage_regions); [] without a field. Detected AT the target, not half a cell under
    it: a snapped wall reads ~15% under its nominal cells across at the gate's 5th percentile, so
    a passage a hair under 13 nominal is one the floor refuses."""
    if field is None:
        return []
    from meshpipeline.engines.passage import narrow_passage_regions
    try:
        return narrow_passage_regions(field[0], field[1], cell_m=wall_cell, areas=field[2],
                                      target=float(target),
                                      detect=float(target if detect is None else detect),
                                      budget_cells=budget_cells)
    except Exception:  # noqa: BLE001 - a measurement is an optimisation, never fatal
        logger.exception("narrow-passage regions failed - continuing without them")
        return []


#: How far past the middle of a narrow passage its distance refinement reaches (a share of the
#: widest radius read there): the cells AT the middle must be inside it too.
_REACH_MARGIN = 1.25


def _reach(box: dict) -> float:
    """How far from a narrow spot's wall its refinement reaches: to the middle of the passage
    (its widest reading) and a little past it, so walls on both sides fill the whole width."""
    return _REACH_MARGIN * float(box.get("radius_max_m") or box.get("radius_m") or 0.0)


def _narrow_surfaces(workspace: Path, regions: list, field) -> tuple[list, list]:
    """(distance regions, boxes left) for the narrow spots of a pass. Each octree level's spots
    become ONE refinement surface - the staged wall's own triangles there, written under
    constant/triSurface/refine (never a patch: it is referenced only as a refinement region,
    and the review reads only the top-level surfaces) - refined to that level within a passage
    width of it. A spot with no triangles of its own keeps its box."""
    import numpy as np

    from meshpipeline.cad.stl_io import write_stl_binary
    if field is None or len(field) < 4 or field[3] is None or not regions:
        return [], list(regions)
    pts = np.asarray(field[0], dtype=float)
    faces = np.asarray(field[3], dtype=np.int64)
    by_level: dict[int, list] = {}
    for b in regions:
        by_level.setdefault(int(b.get("level_bump", 1)), []).append(b)
    out_dir = Path(workspace) / "constant" / "triSurface" / "refine"
    if out_dir.exists():
        for old in out_dir.glob("*.stl"):
            old.unlink()
    surfaces, boxes = [], []
    for level, group in sorted(by_level.items()):
        ids = [np.asarray(b.get("point_ids"), dtype=np.int64) for b in group
               if b.get("point_ids") is not None and len(b.get("point_ids"))]
        if not ids:
            boxes += group
            continue
        mark = np.zeros(len(pts), dtype=bool)
        mark[np.concatenate(ids)] = True
        tris = faces[mark[faces].any(axis=1)]
        if not len(tris):
            boxes += group
            continue
        out_dir.mkdir(parents=True, exist_ok=True)
        name = f"narrowGap{level}"
        write_stl_binary(out_dir / f"{name}.stl", pts[tris])
        surfaces.append({"name": name, "file": f"refine/{name}.stl", "level_bump": level,
                         "distance_m": max(_reach(b) for b in group)})
    return surfaces, boxes


#: Cells of each octree level snappy keeps before grading to the next (nCellsBetweenLevels 3,
#: render_internal_case), plus one: the wall's own cell fills about this many cells deep.
_WALL_SHELL_CELLS = 4.0


def _layer_cells(wall_m2: float, cell_m: float, n_layers: int) -> float:
    """The wall-layer cells snappyHexMesh adds on `wall_m2` of wall cut at `cell_m`: one per wall
    face per layer (the lab's logs: 5 x 1.23 M wall faces = 5.9 M of a 13.0 M-cell mesh)."""
    if n_layers <= 0 or cell_m <= 0.0 or not wall_m2 > 0.0:
        return 0.0
    return float(n_layers) * float(wall_m2) / float(cell_m) ** 2


def _gap_plan(field, *, wall_cell: float, target: float, budget: int, band_m: float,
              near_cell: float, surface_cell: float, base_cell: float, accept_fewer: bool,
              n_layers: int = 0, limit: int | None = None):
    """The pass's gap plan (engines/gap_sizing.plan_gaps): the narrow spots of the staged wall
    (`field`), boxed at `target` cells across from `wall_cell` (the cell at the wall), costed and
    checked against the pass's `budget` and the compute limit (`limit`, RUN-18's job_limit unless
    the pass is held lower) BEFORE meshing. The mesh without the boxes is costed on the same field
    - the fluid at the background cell (`base_cell`), the wall's own cell (`surface_cell`) a few
    cells deep, the near-wall band (`band_m` deep, at `near_cell`) - and never under the plan's own
    share (gap_sizing.PLAN_BOX_SHARE): the budget is snappy's maxGlobalCells, a ceiling it stops
    refining at, so it errs high. THE WALL LAYERS ARE PRICED TOO: snappy adds `n_layers` cells on
    every wall face AFTER refinement, under no ceiling - one wall face per `wall_cell` squared of
    the measured wall (the shell-side heat exchanger: 715 k priced, 684 k made), and a narrow
    spot's finer wall carries its own (_layer_cells). A failed reading plans nothing."""
    from meshpipeline.engines import gap_sizing as GS
    limit = int(_job_limit() if limit is None else limit)
    empty = GS.GapPlan(GS.NO_NARROW, budget_in=int(budget), budget=int(budget), limit=limit)
    if field is None:
        return empty
    try:
        import numpy as np
        base = (1.0 - GS.PLAN_BOX_SHARE) * float(budget)
        after = 0.0
        a, r = field[2], field[1]
        if a is not None:
            base = max(base, GS.fill_cells(a, r, base_cell)
                       + GS.fill_cells(a, r, surface_cell, depth=_WALL_SHELL_CELLS * surface_cell)
                       + (GS.fill_cells(a, r, near_cell, depth=band_m) if band_m > 0.0 else 0.0))
            after = _layer_cells(float(np.nansum(np.asarray(a, dtype=float))), wall_cell,
                                 n_layers)

        def at(t: float) -> list:
            boxes = list(_narrow_passage_boxes(field, wall_cell=wall_cell, budget_cells=None,
                                               target=t, detect=float(target)) or [])
            if len(field) > 3 and field[3] is not None:
                # refined BY DISTANCE from the spot's own wall (_narrow_surfaces): the cells
                # within a passage width of it, on both sides - not the whole box round it
                for b in boxes:
                    ids = b.get("point_ids")
                    if ids is not None and len(ids):
                        wall = float(np.asarray(a)[ids].sum())
                        b["refine_m3"] = 2.0 * wall * _reach(b)
                        cell = float(wall_cell) / (2 ** int(b.get("level_bump", 1)))
                        b["layer_cells"] = (_layer_cells(wall, cell, n_layers)
                                            - _layer_cells(wall, wall_cell, n_layers))
            return boxes
        return GS.plan_gaps(at, cell_m=wall_cell, budget=int(budget), limit=limit,
                            base_cells=base, target=float(target), accept_fewer=accept_fewer,
                            whole_box=True, base_after=after)
    except Exception:  # noqa: BLE001 - a plan we cannot make leaves the pass as planned
        logger.exception("gap plan failed - meshing the pass as planned")
        return empty


def _over_band(boxes: list, offset: int) -> list:
    """Local refinement boxes measured against the cell AT the wall, re-based onto the wall's
    surface level (render_internal_case adds level_bump to it): inside the near-wall band that
    cell is one level finer than the surface level, so every box is `offset` levels further."""
    for b in boxes or []:
        b["level_bump"] = int(b.get("level_bump", 1)) + int(offset)
    return boxes


def _band_inputs(field, wall_stl: Path, bore_D: float):
    """(wall area per point, local passage half-width per point) the near-wall band is costed on:
    the staged passage field when it reads (engines/passage.staged_passage_field), else the
    staged wall's whole area at half the bore."""
    import numpy as np
    if field is not None:
        return np.asarray(field[2], dtype=float), np.asarray(field[1], dtype=float)
    try:
        from meshpipeline.cad.stl_io import read_stl_triangles
        tri = np.asarray(read_stl_triangles(Path(wall_stl)), dtype=float).reshape(-1, 3, 3)
        area = 0.5 * float(np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0],
                                                   tri[:, 2] - tri[:, 0]), axis=1).sum())
    except Exception:  # noqa: BLE001 - nothing to cost the band on: it stays as it always was
        logger.warning("near-wall band: the staged wall could not be read - default band",
                       exc_info=True)
        return None
    return np.asarray([area]), np.asarray([0.5 * float(bore_D)])


def _near_band(gated: dict | None, R, *, wall_cell: float, budget_cells: float, n_layers: int,
               field, wall_stl: Path, bore_D: float, t: dict) -> tuple[float, str, bool]:
    """(depth in metres, note, set) of this pass's near-wall band. `set` is False when the band
    is the default one, which render_internal_case sizes itself from its own wall cell (the case
    is then written as it always was). After a LOCAL retry (`gated`, the plan it follows) the
    band of that plan is kept, so the retry raises only the narrow passages."""
    default = R.default_near_band_depth(wall_cell, t["bbox_min"], t["bbox_max"])
    if gated and gated.get("near_band_m") is not None:
        held = max(0.0, float(gated["near_band_m"]))
        return held, ("" if held > 0.0 else "no near-wall band, as on the mesh before"), True
    inputs = _band_inputs(field, wall_stl, bore_D)
    if inputs is None:
        return default, "", False
    depth, note = R.plan_near_band(wall_cell=wall_cell, default_depth=default,
                                   budget_cells=budget_cells, areas=inputs[0], radius=inputs[1],
                                   n_layers=n_layers, hard_cells=_job_limit())
    return (depth, note, True) if note else (default, "", False)


#: The thickest wall-function first layer, as a share of the cell it grows into, that leaves the cell
#: behind it no thinner than the layer itself. snappyHexMesh makes room for a layer by pushing the
#: snapped wall into its first cell, so a layer of share s leaves that cell (1 - s): on the CFD board's
#: tube bank a 1.48 mm layer in 2.47 mm band cells (0.6) left the next cell 0.96 mm at the median and
#: 0.36 mm at the 5th percentile - thinner than the layer on 49% of the wall (20 Nov).
WALL_FUNCTION_BAND_SHARE = 0.4


def _wall_function_band_off(ask, *, wall_cell: float, bore_D: float) -> str:
    """Why this pass has no near-wall band, or "" to keep it (rulebook 75). A wall-function first
    layer (CFDREQ-13's, its height as that rule works it out - from the conditions' y+, or the
    user's own) more than WALL_FUNCTION_BAND_SHARE of the band's cells (half the wall cell) grows
    into the wall cell instead: the band is a cells-across tool, and the narrow passages that need
    finer cells get them from the gap plan, sized at the cell the wall then has."""
    if ask is None or getattr(ask, "treatment", None) != "functions" or wall_cell <= 0.0:
        return ""
    try:
        h = ask.first_m
        if h is None and ask.y_plus is not None:
            from meshpipeline.engines.cfd_requirements import y_plus_height
            h, _missing, how = y_plus_height(float(ask.y_plus), ask.req.get("physics"),
                                             length_m=bore_D, length_from="the bore")
            if how.get("laminar"):
                return ""
        if h is None or float(h) <= WALL_FUNCTION_BAND_SHARE * 0.5 * wall_cell:
            return ""
    except Exception:  # noqa: BLE001 - a band we cannot judge stays as planned
        logger.warning("near-wall band: the wall-function first layer was not read", exc_info=True)
        return ""
    return (f"no near-wall band: a wall-function first layer about {_mm(float(h))} high would squash "
            f"the {_mm(0.5 * wall_cell)} band cells it grows into, so it grows into the "
            f"{_mm(wall_cell)} wall cells; narrow passages keep their own refinement")


#: A mesh whose wall is under the floor on more than this share of its points is coarse as a
#: whole: the retry refines the part, not boxes round most of it.
LOCAL_RETRY_MAX_SHARE = 0.5


def _sibling_under_floor(workspace: Path) -> dict | None:
    """Where the newest EARLIER attempt's mesh fell under the floor, as the measure beside it
    recorded (engines/passage.under_floor_regions, in its mesh_quality.json); None without."""
    import json as _json
    import re as _re

    m = _re.fullmatch(r"attempt_(\d+)", Path(workspace).name)
    if m is None:
        return None
    for n in range(int(m.group(1)) - 1, 0, -1):
        try:
            q = _json.loads((Path(workspace).parent / f"attempt_{n}"
                             / "mesh_quality.json").read_text())
        # an attempt that built no mesh measured nothing: look further back
        except Exception:  # noqa: BLE001,S112
            continue
        uf = q.get("passage_under_floor") if isinstance(q, dict) else None
        return uf if isinstance(uf, dict) and uf.get("regions") else None
    return None


def _gate_boxes(under: dict | None, *, wall_cell: float, target: float) -> tuple[list, float, float]:
    """(boxes, their estimated cost in cells, the share of the wall they cover) for the regions
    a mesh fell under the floor (_sibling_under_floor), in render_internal_case's thin-region
    form over the wall's surface level: each refined from the cell measured at its wall (edge_m)
    by as many levels as put `target` cells across where it read `cells`."""
    import math
    if not under or not under.get("regions") or wall_cell <= 0.0:
        return [], 0.0, 0.0
    boxes, cost, pts = [], 0.0, 0
    for g in under["regions"]:
        try:
            e, c, r = float(g["edge_m"]), float(g["cells"]), float(g["radius_m"])
            lo, hi = [float(v) for v in g["min"]], [float(v) for v in g["max"]]
            n = int(g["points"])
        except (KeyError, TypeError, ValueError):
            continue
        if e <= 0.0 or c <= 0.0 or r <= 0.0:
            continue
        extra = max(1, math.ceil(math.log2(max(float(target) / c, 1.0)) - 1e-9))
        at_wall = max(0, round(math.log2(max(wall_cell / e, 1e-12))))
        cell = e / 2 ** extra
        volume = min(math.prod(max(0.0, b - a) for a, b in zip(lo, hi)), n * e * e * r)
        boxes.append({"min": lo, "max": hi, "level_bump": int(at_wall + extra),
                      "radius_m": r, "extra": int(extra), "cost": volume / cell ** 3})
        cost += volume / cell ** 3
        pts += n
    share = pts / float(under.get("points") or max(pts, 1))
    return boxes, cost, share


def _narrow_retry(gated: dict | None, facts: dict | None, field, bore_D: float, *,
                  ceiling: int, under: dict | None = None) -> tuple[dict, str] | None:
    """The plan changes for an attempt after a mesh too coarse across its narrowest passage, when
    that shortfall is LOCAL: (strategy fields, plain words), or None when it is not - nothing
    measured where it fell short, most of the wall short, or the narrow passages already raised
    locally and the mesh still short - and then the whole part is refined
    (planner.refine_after_under_resolved).

    THE NARROW PASSAGES FIRST. The floor is measured where the passage is narrowest; refining the
    whole part to reach it multiplies every cell of the trunk with the branch's. The Fluent aorta's
    retry raised its cells across the bore from 24 to 44 and its count from 1.3 to 6.5 M, and its
    smallest branch still read 10 across. So the bore keeps its cell, and the passages get what
    they lacked, from two readings:
    - WHERE THE MESH FELL SHORT (`under`, the measure beside the last mesh -
      passage.under_floor_regions): each region is refined from the cell measured at its wall by
      as many levels as put (needed + 1) across where it read. That is the gate's own reading,
      so it includes what no reading of the staged wall sees: the measure floors every wall
      point to the narrowest passage within its reach, and on the Fluent aorta 43% of the wall
      under the floor was trunk wall round a branch's mouth (and blind stubs the staged reading
      missed), where the staged field read the trunk.
    - The staged wall's narrow passages (`field`): they get the levels the last budget held
      their narrowest box back by; when nothing was measured, the target also rises by the
      shortfall those levels do not explain (cells across x (needed + 1) / measured, at most
      the top of industry practice).
    The budget rises by what their boxes cost, up to `ceiling`."""
    import math

    from meshpipeline.engines.passage import (
        PASSAGE_CEILING_CELLS,
        PASSAGE_CELLS_ACROSS,
        narrow_passage_regions,
    )
    if not gated or not facts or gated.get("narrow_retry") or (field is None and not under):
        return None

    def _num(v: object) -> float | None:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return None
        return float(v) if math.isfinite(float(v)) else None

    m, n, cells = _num(facts.get("cells_across")), _num(facts.get("needed")), _num(facts.get("cells"))
    if m is None or n is None or m <= 0.0 or m >= n:
        return None
    try:
        ca = max(8, int(gated.get("cells_across_diameter", 24)))
    except (TypeError, ValueError):
        return None
    prev = _num(gated.get("narrow_target")) or float(PASSAGE_CELLS_ACROSS)
    band = _num(gated.get("near_band_m"))
    wall_cell = float(bore_D) / ca
    near = wall_cell / 2.0 if band is None or band > 0.0 else wall_cell
    prev_budget = _clamp_budget_of(gated, ceiling)
    prev_boxes = _num(gated.get("narrow_budget")) or max(50_000.0, 0.5 * prev_budget)
    # where the last mesh measured short - unless that is most of its wall: then it is coarse
    gate, gate_cost, share = _gate_boxes(under, wall_cell=wall_cell, target=n + 1.0)
    if gate and share > LOCAL_RETRY_MAX_SHARE:
        return None

    def _regions(t_: float, budget_: float | None):
        return narrow_passage_regions(field[0], field[1], cell_m=near, areas=field[2],
                                      target=t_, detect=t_, budget_cells=budget_)
    boxes: list = []
    target = prev
    if field is not None:
        try:
            # WHAT THE LAST MESH'S NARROWEST PASSAGE WAS DENIED: the levels its budget took off.
            # A passage held two levels short reads a quarter of its cells across, and giving
            # it those levels is the repair; only the shortfall they do not explain - when the
            # mesh's own reading does not say where it is - raises the target.
            full, held = _regions(prev, None), _regions(prev, prev_boxes)
            lost = 0
            if full:
                key = min(full, key=lambda b: float(b["radius_m"]))
                kept = [b for b in held if b["min"] == key["min"] and b["max"] == key["max"]]
                lost = int(key["level_bump"]) - (int(kept[0]["level_bump"]) if kept else 0)
            m_eff = m * 2.0 ** max(0, lost)
            if not gate and m_eff < n + 1.0:
                target = min(float(PASSAGE_CEILING_CELLS), prev * (n + 1.0) / m_eff)
            boxes = _regions(target, None)
        except Exception:  # noqa: BLE001 - no reading: the measured regions alone, if any
            logger.warning("narrow retry: the passage field could not be read", exc_info=True)
            boxes = []
    if not boxes and not gate:
        return None
    cost = gate_cost + sum(float(b["volume_m3"]) / float(b["cell_m"]) ** 3 for b in boxes)
    used = cells if cells is not None else float(prev_budget)
    room = max(0.0, float(ceiling) - used)
    if gate and cost > room:
        # within the hard limit: the measured regions' extra levels come off the costliest first
        gate, gate_cost = _hold_gate(gate, room - (cost - gate_cost))
        cost = gate_cost + sum(float(b["volume_m3"]) / float(b["cell_m"]) ** 3 for b in boxes)
    # a little over their estimate: the boxes are costed again in the pass, against this figure
    box_budget = int(math.ceil(max(0.5 * prev_budget, min(1.05 * cost, room))))
    budget = int(min(float(ceiling), max(float(prev_budget), used + box_budget)))
    narrowest = 2.0 * min(float(b["radius_m"]) for b in [*boxes, *gate])
    words = []
    if gate:
        words.append(f"the {len(gate)} region(s) where the last mesh measured under the floor, "
                     f"refined from their own wall cell to {n + 1:.3g} cells across")
    if boxes:
        words.append(f"the {len(boxes)} narrow passage region(s) of the staged wall, refined "
                     f"locally to {target:.3g} cells across")
    # the thin-feature boxes keep the share of the mesh before: the retry is for the passages
    return ({"cells_across_diameter": ca, "narrow_target": round(target, 2), "narrow_retry": True,
             "narrow_budget": box_budget, "max_cells": budget,
             "thin_budget": int(max(50_000, 0.5 * prev_budget)),
             "local_boxes": [{k: b[k] for k in ("min", "max", "level_bump", "radius_m")}
                             for b in gate]},
            " and ".join(words) + f" - narrowest {_mm(narrowest)} - the bore kept at {ca} "
            "across")


def _hold_gate(boxes: list, room: float) -> tuple[list, float]:
    """The measured regions' boxes (_gate_boxes) held within `room` cells: the deepest extra
    level comes off first, all boxes at it together (never below one level past their wall);
    then, if still over, the costliest boxes are left out."""
    out = [dict(b) for b in boxes]

    def _cost(bs: list) -> float:
        return sum(float(b["cost"]) for b in bs)
    while _cost(out) > room and max(int(b["extra"]) for b in out) > 1:
        top = max(int(b["extra"]) for b in out)
        for b in out:
            if int(b["extra"]) == top:
                b["extra"] -= 1
                b["level_bump"] -= 1
                b["cost"] = float(b["cost"]) / 8.0
    out.sort(key=lambda b: float(b["cost"]))
    kept, spent = [], 0.0
    for b in out:
        if spent + float(b["cost"]) <= room:
            kept.append(b)
            spent += float(b["cost"])
    return kept, spent


def _clamp_budget_of(plan: dict, ceiling: int) -> int:
    from meshpipeline.engines.snappy.planner import clamp_cell_budget
    return int(clamp_cell_budget(plan.get("max_cells"), ceiling=ceiling))


def _bore_area_m2(t: dict) -> float:
    """The resolution yardstick's area. With a binding: the largest DECLARED-inlet opening -
    never the engine's largest-opening guess, which is backwards on combiners. A ring
    (annular) port face sizes by what its inner wire encloses (opening_area_m2: the true
    bore), never by the ring's own metal area - on a thin-walled duct the metal ring is
    ~100x smaller than the bore, and sizing from it re-runs the mesh ~10x over-refined
    into the cell budget. Rows without an opening (solid-disc ports) size by area_m2
    exactly as before. Without a binding: the engine-canonical inlet, as today."""
    def _opening(p: dict) -> float:
        v = p.get("opening_area_m2")
        return float(v) if v is not None else float(p["area_m2"])
    binding = t.get("binding")
    if binding:
        inlet = [_opening(p) for p in binding["ports"] if p["role"] == "inlet"]
        pool = inlet or [_opening(p) for p in binding["ports"]]
        return max(pool)
    return float(t["openings"]["inlet"]["area"])


async def _separate_fluid(R, workspace: Path, state, source_path: str, *, job_id: str, publish=None) -> dict:
    """The fluid's closed boundary, named patch by patch, and a point inside it - the one
    internal-flow staging every engine reads (cad/internal_surface). A CAD solid is separated on
    its B-rep (tessellate_internal); any other upload is the staged metre surface (input.stl) with
    the openings the user confirmed on it. When the B-rep path cannot separate a solid (an opening
    that is not a flat face), the solid's own staged surface is tried the surface way before
    anything is refused. A declaration the geometry disagrees with is never retried."""
    import asyncio as _asyncio

    from meshpipeline.cad.internal_surface import is_cad
    from meshpipeline.engines.port_binding import declaration_targets
    from meshpipeline.engines.workspace_facts import fluid_solid_of

    patches = state.get("intake_patches") or []
    kind = str(state.get("input_kind") or "").strip()
    surface = Path(workspace) / "input.stl"

    def _surface_way() -> dict:
        return R.stage_internal_surface(surface, Path(workspace) / "_internal_stls",
                                        intake_patches=patches, input_kind=kind)

    if not is_cad(source_path):
        return await _asyncio.to_thread(_surface_way)
    # The coordinate state staging would have supplied. This path tessellates the CAD itself
    # instead of going through prepare_surface, and cad_tessellate refuses outright without it -
    # rightly, since the conversion to metres would otherwise be a guess. Omitting it killed
    # every internal-flow job in 8 seconds, before the mesher was ever reached: the external
    # path gets the same state from _plan_surface, so take it from there rather than
    # reconstructing a second opinion about the scale.
    _prepared = _plan_surface(state, workspace).consumed
    from meshpipeline.engines import cad_fluid_check as _check

    async def _cross_check(t: dict) -> dict:
        # VER-25 before meshing (INS-54): the fluid from the part's own faces holds the staged wall to them; a staged
        # wall that is not the part's fluid is replaced by the inside wrap's. Said while it runs (up to its cap).
        if t.get("source") == "inside_wrap":
            return t
        if publish is not None:
            from meshpipeline.contracts import narration as _N
            await _N.asay(publish, _check.CHECKING_WORDS, op_id="internal:cad-fluid-check")
        return await _asyncio.to_thread(
            _check.hold, workspace, t, cad_path=source_path, to_metres=getattr(_prepared, "to_metres", None),
            fluid_domain=kind == "fluid-domain", intake_patches=patches, input_kind=kind,
            out_dir=Path(workspace) / "_internal_stls")
    try:
        return await _cross_check(await _asyncio.to_thread(
            R.tessellate_internal, source_path, Path(workspace) / "_internal_stls",
            fluid_solid=fluid_solid_of(kind), prepared=_prepared,
            declared_ports=declaration_targets(patches)))
    except (_fence.StaleWorkerFenced, StaleExecutionPublish, _PortBindError):
        raise
    except Exception as exc:  # noqa: BLE001 - the surface way is tried, else this is raised
        if not surface.exists():
            raise
        logger.warning("internal build: the B-rep could not be separated (%s: %s) - staging its "
                       "surface with the confirmed openings instead - job_id=%s",
                       type(exc).__name__, exc, job_id)
        t = await _asyncio.to_thread(_surface_way)
        t.setdefault("facts", {})["cad_path_failed"] = f"{type(exc).__name__}: {exc}"[:300]
        return await _cross_check(t)


def _meshes_them(n: int) -> str:
    """'Mesh it with <the engines declared to mesh n separate passages in one job>, which take
    separate passages side by side, or ' - read from their declarations; 'Or ' when none does."""
    from meshpipeline.engines.capability import engine_words, engines_covering, ladder_order
    takers = engines_covering(ladder_order("internal"), "internal", n)
    if not takers:
        return "Or "
    names = [engine_words(e) for e in takers]
    joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]
    return (f"Mesh it with {joined}, which {'takes' if len(names) == 1 else 'take'} separate "
            "passages side by side, or ")


def _one_passage(workspace: Path, srcs: dict, wall_key: str, declaration: list) -> dict:
    """THE PASSAGE THE SEED FILLS, read before the run (cad/fluid_passages): snappyHexMesh keeps the
    one region its seed is in, so a declared opening on any other passage came back with no faces.
    A declared opening into nothing meshable, or openings on several passages that do not connect,
    are said now in the user's words (InternalSurfaceError); closed pieces no opening touches are
    left out of the surface. The staged surfaces, unchanged when there is nothing to change."""
    from meshpipeline.cad.fluid_passages import passage_surfaces, plan_staged, write_passage
    from meshpipeline.cad.internal_surface import InternalSurfaceError

    plan = plan_staged(workspace, srcs, wall_key, declaration)
    if plan is None or not plan.reading.read or not plan.meshed:
        return srcs
    why = plan.refusal()
    if not why and plan.several:
        # (the declaration says the same: FlowSupport.max_passages is 1 for this engine, so the
        # recommender and the fallback ladder never send it a case of several)
        why = (f"the confirmed openings lie on {len(plan.meshed)} separate passages that do not connect ("
               + "; ".join(f"passage {k + 1}: {', '.join(p.ports)}" for k, p in enumerate(plan.meshed))
               + "), and this mesher fills the one passage its seed point is in - the openings on the others "
               f"would come back empty. {_meshes_them(len(plan.meshed))}"
               "mesh each passage as a file of its own.")
    if why:
        raise InternalSurfaceError(why)
    if not plan.left_out and not plan.no_inlet:
        return srcs
    # INS-40: a passage no inlet opens into is off the staged surface too (told in the plan's notes)
    logger.info("internal build: %s", "; ".join(plan.notes()))
    return write_passage(passage_surfaces(plan)[0], Path(workspace) / "_passages" / "p0")


async def _build_internal_deterministic(workspace: Path, state: PipelineState, *, job_id: str,
                                        publish: ExecutionEventPublisher, source_path: str,
                                        initial_plan: dict | None,
                                        run: BuilderDriverRun) -> bool:
    import json as _json
    import math as _math
    import time as _time

    from meshpipeline.cad.internal_surface import InternalSurfaceError, is_cad
    from meshpipeline.engines.snappy import snappy_runner as R
    from meshpipeline.engines.snappy.planner import clamp_cell_budget, plan_with_accounting

    # separate the fluid ONCE (geometry is fixed across attempts; only strategy changes)
    if not (source_path and Path(source_path).exists()):
        logger.error("internal build: no geometry file to stage - job_id=%s", job_id)
        return False
    try:
        if not is_cad(source_path) and not (workspace / "input.stl").exists():
            raise InternalSurfaceError("the uploaded surface was not staged for meshing (input.stl is "
                                       "missing), so nothing was meshed")
        t = await _separate_fluid(R, workspace, state, source_path, job_id=job_id, publish=publish)
        # the fluid is the solid itself only for a fluid domain (tessellate_internal's
        # fluid_solid, above); anything else is a body whose fluid is the bore it closes
        _bore = str(state.get("input_kind") or "").strip() != "fluid-domain"
        t, _wall_key, _bound_note = _bind_declared_ports(
            t, state.get("intake_patches") or [], bore=_bore)
        from meshpipeline.cad.internal_surface import bound_patches
        from meshpipeline.engines.region_check import record_port_openings, trusted_declaration
        # INT-tmp28: the declaration less any opening left as wall (at the staging or the binding)
        _bound_decl = bound_patches(workspace, state.get("intake_patches") or [])
        # the declaration the mesh is SIZED from: a typed size the measured opening disagrees with
        # gives way to the measurement (said in the binding note), as the port gate judges it
        _sizing_decl = trusted_declaration(
            _bound_decl,
            record_port_openings(workspace, t.get("openings"), bore=_bore,
                                 intake_patches=_bound_decl))
        _srcs = dict(t["stls"])
        if t.get("folded_stls"):
            # blind plugs are wall, physically: their triangles join the wall surface
            _srcs[_wall_key] = [_srcs[_wall_key], *t["folded_stls"].values()]
        _srcs = _one_passage(workspace, _srcs, _wall_key, _bound_decl)
        prep = R.prepare_surface_internal(workspace, surfaces_src=_srcs)
    except (_fence.StaleWorkerFenced, StaleExecutionPublish):
        raise
    except _PortBindError as exc:
        # a refusal, not a failure: the declaration and the measured geometry disagree, and
        # only the user can settle it - say exactly what was found and what to state
        logger.error("internal build: port binding refused - job_id=%s: %s", job_id, exc)
        await publish.aerror(f"Your declared ports could not be matched to the openings "
                      f"measured on the geometry. {exc}",
                op_id="internal:port-binding-refused")
        # INS-44: the closing message says it too, not only this line
        from meshpipeline.cad.internal_surface import record_staging_stop
        record_staging_stop(workspace, "snappyHexMesh", f"your openings could not be matched to the ones "
                                                        f"measured on the part: {exc}")
        return False
    except Exception as exc:  # noqa: BLE001
        logger.exception("internal build: tessellation/prep failed - job_id=%s", job_id)
        # a surface whose confirmed openings do not close a fluid region: the staging says why in
        # the user's terms and what to change on the picture; anything else is the solid's case
        await publish.aerror(f"The fluid could not be closed off from this surface: {exc}"
                             if isinstance(exc, InternalSurfaceError) else
                             "The fluid volume could not be separated from the solid - the "
                             "geometry has no clean inlet/outlet openings to close off",
                op_id="internal:volume-unseparable")
        if isinstance(exc, InternalSurfaceError):
            # INS-44: the closing message says what the staging stopped on
            from meshpipeline.cad.internal_surface import record_staging_stop
            record_staging_stop(workspace, "snappyHexMesh", str(exc))
        return False

    # bore diameter from the inlet port area - the resolution yardstick (D_h), no per-part
    # constant. With a binding it is the DECLARED inlet's area (the guess is dead there).
    _inlet_area = _bore_area_m2(t) or 1e-9
    bore_D = 2.0 * _math.sqrt(_inlet_area / _math.pi)
    # ... read as the inlet lid's HYDRAULIC diameter (4 x area / perimeter) where the lid reads:
    # the bore of a round pipe, unchanged; twice the gap of an annulus, where the area-equivalent
    # bore put 3 cells across annular_001's 13.2 mm gap (2026-10-04); the width of a slot.
    _dh = _port_hydraulic_diameters(_srcs, _wall_key, _sizing_decl)
    _bore_name = _bore_port_name(t)
    if _dh.get(_bore_name):
        bore_D = min(bore_D, float(_dh[_bore_name]))
    # EVERY port's own diameter, for per-port refinement: the base cell is sized from the
    # inlet bore, and a much smaller side port seals over at that size (the corpus's
    # biggest failure cluster). Ring ports size by their inner opening, not the metal - and
    # every lid by its hydraulic diameter where it reads.
    _port_sizes: dict = {}
    for _nm, _rec in (t.get("openings") or {}).items():
        _a = float((_rec.get("opening") or {}).get("area") or _rec.get("area") or 0.0)
        if _a > 0:
            _port_sizes[_nm] = min(2.0 * _math.sqrt(_a / _math.pi),
                                   float(_dh.get(_nm) or float("inf")))
    # WHICH opening became the inlet is a GUESS - cad_tessellate takes the largest planar opening,
    # and that is wrong for every diffusing or combining part, where the feed is not the widest
    # port. The geometry alone often cannot settle it: a wye is a wye whether flow splits or joins.
    # Until the brief's declared roles are bound to the ports, say the assumption out loud with the
    # evidence behind it, so a reversed inlet is something the user can see rather than discover in
    # a solver run.
    _ports = t["openings"]
    if _bound_note:
        # bound: every name below is the USER'S, matched to measured openings - no guess left
        _msg = (f"Fluid volume identified - {len(_ports)} openings {_bound_note}. "
                f"Bore Ø{bore_D * 1000:.1f} mm (from the declared inlet)")
    else:
        _detail = "; ".join(
            f"{_nm} at ({', '.join(f'{v:.3f}' for v in _info['centroid'])}) m, "
            f"{float(_info['area']) * 1e6:.0f} mm²"
            for _nm, _info in _ports.items())
        _caveat = ("" if len(_ports) <= 2 else
                   " - the inlet was taken as the LARGEST opening; on a diffuser or a combiner that is "
                   "the wrong end, so check it before running")
        _msg = (f"Fluid volume identified - {len(_ports)} openings separated from the wall: "
                f"{_detail}. Bore Ø{bore_D * 1000:.1f} mm{_caveat}")
    await publish.anote(_msg, op_id="internal:volume-identified")
    # THE PASSAGE, POINT BY POINT. The wall cell below is sized from the inlet bore, and every
    # passage narrower than that cell carries at the floor came in under it: the Fluent aorta's
    # 5.6-7.5 mm branches (3 mm at their narrowest) behind a 20 mm inlet read 6 cells across, and
    # 11.2 after the whole part was refined to 6.7 M cells (2026-10-04). The staged wall's
    # radius field is read once here (the geometry is fixed across passes); each pass refines
    # locally where it is narrow (_narrow_passage_boxes). A failed reading refines nothing.
    from asyncio import to_thread as _to_thread
    _named_fields: list = []          # CFDREQ-58: a fluid reading the ports' check refused - named, not planned
    try:
        _passage_field = await _to_thread(_staged_passage_field, t, _srcs, _wall_key,
                                          _sizing_decl, _named_fields)
    except Exception:  # noqa: BLE001 - a measurement is an optimisation, never fatal
        logger.exception("internal build: passage field failed - continuing without local "
                         "narrow-passage refinement - job_id=%s", job_id)
        _passage_field = None

    plan = initial_plan
    feedback = (state.get("classifier_result", {}) or {}).get("summary", "") \
        or state.get("reviewer_feedback", "")
    previous_plan = initial_plan
    if previous_plan is None and (workspace / ".last_plan.json").exists():
        try:
            previous_plan = _json.loads((workspace / ".last_plan.json").read_text())
        except Exception:  # noqa: BLE001
            previous_plan = None
    if previous_plan is None:
        # a fresh retry workspace has no memory of its own - revise the SIBLING attempt's plan
        # rather than re-deriving from nothing (re-derivation is how plan fields get lost)
        previous_plan = _sibling_plan_memory(workspace)
    max_attempts = int(scfg.MAX_SNAPPY_ATTEMPTS)
    _reviewed_ws = _reviewed_workspace(state)   # the mesh a review just rejected, on its retry
    last_valid = False
    # the plan (and authored case) of the last pass that came out BROKEN: every later pass is
    # held below it, and never rebuilds it byte for byte. Seeded from an earlier attempt's record.
    _timeout_ref: dict | None = _sibling_timed_out_plan(workspace)
    _timeout_case: dict[str, bytes] | None = None
    from meshpipeline.engines.resolution_policy import factor_of as _factor_of
    _ladder_factor = _factor_of(workspace)
    # the plan whose mesh fell short of the resolution floor, and the gate's figures for it: every
    # pass of this attempt puts the floor across that passage (_refine_after_under_resolved)
    _under = _under_resolved_facts(state)
    _gated_plan = _sibling_plan_memory(workspace) if _under else None
    # ... and WHERE it fell short, as the measure beside that mesh recorded it
    _measured_short = _sibling_under_floor(workspace) if _under else None
    # THE GAP PLAN HELD TO THE PLAN'S OWN BUDGET (engines/gap_sizing) only after a timeout (below).
    # A sound mesh that came out OVER the standard machine's cells is never re-meshed smaller
    # (Areen, 14 Nov: "if they say 7 M but we produce a mesh over 8 M, just move it onto the big
    # machine"): it is delivered as it is (LAD-cfd-4), and a mesher that runs out of memory on the
    # standard machine runs the same case again on a bigger one (RUN-3, _run_snappy_on_its_machine)
    _hold_gaps: int | None = None

    for attempt in range(1, max_attempts + 1):
        _timed_out_now, _repeat_stop, _mesh_minutes = False, False, 0.0
        _kept_cells = 0                                  # TIME-tmp1: a kept pass's snapped cells
        _score = None                                    # G7: this pass's measured standing (_pass_score)
        if plan is None:
            _po = await plan_with_accounting(
                surface=_plan_surface(state, workspace),
                reference_length_m=state.get("reference_length_m"),
                workspace=workspace, job_id=job_id,
                request_txt=state.get("request_txt", ""),
                mesh_fidelity=state.get("effective_mesh_fidelity", ""),
                prior_feedback=feedback, previous_plan=previous_plan,
                flow_regime="internal",
                publish=publish, attempt=_attempt_of(state),
                native_attempt=attempt, plan_call=run.plan_call_index)
            plan = _po.plan
            run.note_plan_round(_po.round)
        strategy = _inherit_durable_plan_fields(plan or {}, workspace)
        # after a mesh too coarse across its passage the next one is FINER where it counts,
        # whatever the re-plan proposed - and a timeout below still makes it smaller. Where it
        # counts FIRST: when the staged wall shows passages narrower than the rest, those are
        # raised locally and the bore keeps its cell (_narrow_retry); only a mesh short of the
        # floor with no such passage - or still short after that - is refined as a whole.
        _local = _narrow_retry(_gated_plan, _under, _passage_field, bore_D,
                               ceiling=polcfg.CELL_HARD_LIMIT, under=_measured_short)
        if _local is not None:
            strategy, _refined = {**strategy, **_local[0]}, _local[1]
            logger.info("pass after an under-resolved mesh: %s", _refined)
        else:
            # a local retry's boxes and budgets belong to the attempt that made them, never to a
            # re-plan that echoes them back
            strategy = {k: v for k, v in strategy.items()
                        if k not in ("local_boxes", "narrow_budget", "thin_budget")}
            strategy, _refined = _refine_after_under_resolved(_gated_plan, _under, strategy)
            if _under and _gated_plan and _gated_plan.get("narrow_retry"):
                # the narrow passages were raised locally and the mesh is still short: the whole
                # part is refined now, and the narrow passages keep the target they were raised to
                strategy = {**strategy, "narrow_retry": True,
                            "narrow_target": _gated_plan.get("narrow_target")}
        # after a pass this shape could not take (an earlier attempt's broken pass) the next mesh
        # is SMALLER, whatever the re-plan proposed - never after a clock (TIME-1)
        strategy, _coarsened = _coarsen_after_timeout(_timeout_ref, strategy, internal=True)

        # strategy → concrete numbers (internal knobs; tolerant of external-style keys)
        _budget = clamp_cell_budget(strategy.get("max_cells"), ceiling=polcfg.CELL_HARD_LIMIT)
        # If the LAST attempt measurably overshot the ceiling, the inflation ratio is
        # known - correct by arithmetic rather than by hoping the model's next guess is
        # braver. Under a forced 2M ceiling the model's guesses decayed (43%, 7%, 7%) and
        # five attempts died, the last 6% over; this lands the next one 15% UNDER the cap.
        _prev = _prev_attempt_overshoot(workspace)
        if _prev is not None:
            from meshpipeline.engines.snappy.planner import overshoot_corrected_budget
            _corr = overshoot_corrected_budget(_prev[0], _prev[1],
                                   ceiling=polcfg.CELL_HARD_LIMIT)
            if _corr is not None and _corr < _budget:
                logger.info("budget overshoot correction: prev asked %.0f got %.0f (x%.2f) - "
                        "requesting %d against ceiling %d",
                        _prev[0], _prev[1], _prev[1] / _prev[0], _corr,
                        polcfg.CELL_HARD_LIMIT)
                _budget = _corr
        # each knob read so a value that is not a usable number keeps its rules default - the
        # planner's answer is guarded already (planner.validate_plan), and a pass is never lost
        # to one bad knob that reached here some other way
        from meshpipeline.engines.snappy.planner import plan_float, plan_int
        surface_level = max(0, plan_int(strategy, "surface_level", INTERNAL_SURFACE_LEVEL))
        cells_across = max(8, plan_int(strategy, "cells_across_diameter", INTERNAL_CELLS_ACROSS))
        n_layers = max(0, plan_int(strategy, "n_layers", INTERNAL_LAYERS))
        last_rel = plan_float(strategy, "last_layer_rel", INTERNAL_LAST_LAYER_REL)
        if last_rel <= 0.0:
            last_rel = INTERNAL_LAST_LAYER_REL
        quality = strategy.get("quality", "balanced")
        if quality not in ("balanced", "strict"):
            quality = "balanced"
        feature_level = max(0, plan_int(strategy, "feature_level", surface_level + 1))
        # CFDREQ-1: THE USER'S REQUIREMENTS from their notes (engines/cfd_requirements) - the one seam: their count
        # beats the plan's budget, their layer count the plan's, their sizes set the wall cell and the fill
        _ask = _requirements(workspace, "snappy", strategy, state, None)
        _user_limit = _plan_limit(_ask)          # CFDREQ-3: the user's own count holds the gap plan too
        if _ask is not None:
            _ask.length_m, _ask.length_from = (_ask.length_m or float(bore_D)), (_ask.length_from or "the bore")
            _budget = _ask_budget(_ask, _budget, _prev)
            strategy = _ask_strategy(_ask, strategy, _budget)
            n_layers = max(0, plan_int(strategy, "n_layers", 3))
        # TIME-tmp1: the pass fits what is left of its share of the run's time (engines/cell_need.time_fit)
        _fit = _time_fit()
        if _fit is not None and _budget > _fit:
            logger.info("snappy internal pass %d: budget %d -> %d cells to fit this attempt's share of the run's "
                        "time (%s) - job_id=%s", attempt, _budget, _fit, _CN_RULE_FIT, job_id)
            _budget = int(_fit)
        if _ask is not None:
            cells_across, surface_level, feature_level = _ask_internal_sizes(
                _ask, bore_D=float(bore_D), cells_across=cells_across, surface_level=surface_level,
                feature_level=feature_level)
            # CFDREQ-new4: the user's "about N" cells sets the cells across the bore (over PLAN-cfd-new1's 24) - a
            # pass made smaller after a broken one stays no finer than it, one refined after a coarse mesh no coarser
            _counted = count_cells_across(_ask, bore_D=float(bore_D), cells_across=cells_across,
                                          n_layers=n_layers, field=_passage_field, wall_stl=(
                                              Path(workspace) / "constant" / "triSurface"
                                              / f"{prep['names'][_wall_key]}.stl"), t=t)
            cells_across = (min(_counted, cells_across) if _coarsened
                            else max(_counted, cells_across) if (_refined or _local is not None) else _counted)
            # CFDREQ-18: in wall-function mode the wall cell is chosen with the first layer the y+ gives
            from meshpipeline.engines import cfd_requirements as _CRb
            _planned_across = int(cells_across)
            cells_across = _CRb.wall_function_bore_cells(_ask, bore_D=float(bore_D), cells_across=cells_across)
            # CFDREQ-38: never coarser than keeps every opening open - with no passage reading for the gap plan, or
            # once an opening came back closed, the plan's own cells across stand (abc 00136432: 24 -> 13 across
            # sealed both ports at castellation on every pass)
            cells_across, _kept = openings_keep_cells(workspace, planned=_planned_across, coarser=cells_across,
                                                      passage_read=_passage_field is not None,
                                                      bore_D=float(bore_D))
            if _kept:
                _ask.wall_level_note = _kept
                logger.info("internal pass %d: %s (%s) - job_id=%s", attempt, _kept, OPENINGS_KEEP_RULE, job_id)
            # NOTE-13: the controls the user's words set (cells across the bore, the wall's level) - one loop
            _knobs = _ask.controls({"internal": True, "cells_across": cells_across, "surface_level": surface_level,
                                    "feature_level": feature_level})
            cells_across, surface_level, feature_level = (int(_knobs["cells_across"]), int(_knobs["surface_level"]),
                                                          int(_knobs["feature_level"]))
        # base cell sized so the wall cell (base / 2^level) resolves the bore into `cells_across`
        base_cell = (bore_D / cells_across) * (2 ** surface_level)
        # PLAN-cfd-new1: the sizes this pass meshes with, in the plan (a revision reads them) and said once
        strategy = {**strategy, "cells_across_diameter": int(cells_across), "surface_level": int(surface_level),
                    "feature_level": int(feature_level), "n_layers": int(n_layers), "last_layer_rel": float(last_rel)}
        _cite_internal_sizes(job_id, bore_D=float(bore_D), cells_across=int(cells_across),
                             surface_level=int(surface_level), n_layers=int(n_layers), last_rel=float(last_rel),
                             ruled=_internal_by_rules(cells_across, surface_level, n_layers, last_rel, _ask, attempt))
        # THIN FEATURES. The wall cell above is sized from the BORE, so a feature thinner
        # than it is never captured by castellation - an orifice plate (3-9 mm) inside a
        # 106-290 mm pipe vanishes, its faces never become patches, and the run dies at the
        # manifest gate (every kind=orifice shape failed at baseline; every kind=venturi,
        # which carries no plate, passed). Measure the STAGED wall - the exact file the
        # mesher reads - and refine locally where it is too thin: a global refinement fine
        # enough to reach 3 mm would detonate the budget across a 400 mm pipe. Any
        # measurement failure degrades to "no thin features", never to a guess.
        _wall_cell = base_cell / (2 ** surface_level)
        _wall_stl = (Path(workspace) / "constant" / "triSurface"
                     / f"{prep['names'][_wall_key]}.stl")
        # THE NEAR-WALL BAND, sized for the passage and the budget (snappy_runner.plan_near_band):
        # every cell within its depth of the wall is one level finer, so the cells AT the wall
        # are half the wall cell wherever there is a band - the cell the local refinements below
        # start from. A pass after a local retry keeps the band of the pass it follows, so the
        # retry stays local.
        _band_m, _band_note, _band_set = _near_band(
            _gated_plan if _local is not None else None, R, wall_cell=_wall_cell,
            budget_cells=_budget, n_layers=n_layers, field=_passage_field, wall_stl=_wall_stl,
            bore_D=bore_D, t=t)
        if _band_m > 0.0 and not (_local is not None and _gated_plan):
            # ...unless a WALL-FUNCTION first layer would squash the band's cells (rulebook 75): it
            # grows into the wall's own cells instead, and the narrow passages keep their cells
            # across by their own refinement (the gap plan below is sized at that cell)
            _off = _wall_function_band_off(_ask, wall_cell=_wall_cell, bore_D=float(bore_D))
            if _off:
                _band_m, _band_note, _band_set = 0.0, _off, True
        if _band_note:
            logger.info("internal pass %d: %s - job_id=%s", attempt, _band_note, job_id)
        _near_cell = _wall_cell / 2.0 if _band_m > 0.0 else _wall_cell
        _near_offset = 1 if _band_m > 0.0 else 0
        # SIZED FROM THE MEASURED NARROWEST GAP (engines/gap_sizing): every narrow spot of the
        # staged wall gets its box at the rule's count (13 across, more after a local retry), and
        # the cell budget is checked against what that costs BEFORE meshing - raised to it within
        # the compute limit, never met by dropping spots (the boxes used to be held to half the
        # plan's budget and the rest dropped: 15 of the 17 round-4 dev meshes refused for too few
        # cells across their narrowest passage had been planned that way). The wall layers snappy
        # adds after refinement are priced in, and the ceiling leaves room for them under the
        # limit (GapPlan.ceiling). Over the limit the pass is meshed as planned - never stopped.
        if strategy.get("gap_budget_in"):
            _budget = min(_budget, int(strategy["gap_budget_in"]))
        if _timeout_ref is not None and _hold_gaps is None:
            # AFTER A TIMEOUT the narrow spots get no raise either: a pass that ran out of time is
            # made smaller (_coarsen_after_timeout), and a gap plan raising the ceiling back to what
            # just timed out authored that case byte for byte, so the pass was not run at all (a
            # valve cage adapter on a loaded lab VM, 2026-10-21)
            _hold_gaps = int(_budget)
        if _hold_gaps is not None:
            _budget = min(_budget, int(_hold_gaps))
        _planned_budget = _budget
        _narrow_target = float(strategy.get("narrow_target") or _PASSAGE_TARGET)
        # THE RESOLUTION LADDER'S RUNG (engines/resolution_policy, LAD-cfd-1): never under the
        # rung's own target, whatever the re-plan or the narrow retry asked
        _narrow_target = max(_narrow_target, float(_PASSAGE_TARGET) * _ladder_factor)
        _gap = _gap_plan(_passage_field, wall_cell=_near_cell, target=_narrow_target,
                         budget=_budget, band_m=_band_m, near_cell=_near_cell,
                         surface_cell=_wall_cell, base_cell=base_cell,
                         accept_fewer=accepted_fewer(state.get("engine_params")),
                         n_layers=n_layers, limit=_hold_gaps if _hold_gaps is not None else _user_limit)
        _gap.write(workspace)
        # CFDREQ-58: a real gap of the fluid the ports' check leaves unplanned is NAMED, not resolved - priced by the same
        # plan, said once on the pass and carried to the delivery (engines/gap_sizing.write_named)
        from meshpipeline.engines import gap_sizing as _GSn
        _named_words = _GSn.write_named(workspace, _gap_plan(
            _named_fields[0], wall_cell=_near_cell, target=_narrow_target, budget=_budget, band_m=_band_m,
            near_cell=_near_cell, surface_cell=_wall_cell, base_cell=base_cell, accept_fewer=False,
            n_layers=n_layers, limit=_hold_gaps if _hold_gaps is not None else _user_limit)
            if _named_fields and _passage_field is None else None)
        if _named_words:
            logger.info("internal pass %d: %s (CFDREQ-58) - job_id=%s", attempt, _named_words, job_id)
            await publish.anote(_named_words, op_id=f"internal:fluid-gap-named:{attempt}")
        _narrow_regions = _over_band(list(_gap.regions), _near_offset)
        _narrow_surfaces_, _narrow_regions = _narrow_surfaces(workspace, _narrow_regions,
                                                              _passage_field)
        if _gap.status == OVER_LIMIT:
            # not even the fewest cells across fit beside the rest of the mesh: the narrow spots
            # get what the plan's own share of its budget holds, exactly as before gap sizing
            _narrow_regions = _over_band(_narrow_passage_boxes(
                _passage_field, wall_cell=_near_cell, target=_narrow_target,
                budget_cells=max(50_000, int(strategy.get("narrow_budget") or 0.5 * _budget))),
                _near_offset)
        if _gap.ceiling() > _budget:
            _budget = int(_gap.ceiling())
        # RUN-9: a count past the standard machine runs on a bigger one, decided before it meshes
        _route_big(workspace, max(_budget, int(_user_limit or 0)), job_id=job_id, attempt=attempt)
        # the raised ceiling is this pass's alone: the plan's own budget travels beside it, so a
        # later pass or attempt re-plans the narrow spots from the plan's budget, never on top of
        # a raise (gap_budget_in, read back above)
        strategy = {**strategy, "near_band_m": round(_band_m, 6),
                    **({"max_cells": _budget, "gap_budget_in": int(_planned_budget)}
                       if _budget != _planned_budget else {})}
        previous_plan = strategy
        await run.fence("write plan memory")
        _mem = await _op_begin(publish, "author_configuration", run, attempt)
        _write_plan_memory(workspace, strategy)
        _thin_regions: list = []
        try:
            from meshpipeline.cad.stl_io import read_stl_triangles as _read_tris
            from meshpipeline.cad.thin_features import thin_refinement_boxes as _thin_boxes
            if _wall_stl.exists():
                # CFDREQ-24: in wall-function mode the thin spots' cells are held where the first
                # layer stands on them without a jump, as far as capturing the feature allows
                from meshpipeline.engines import cfd_requirements as _CRt
                _keep = _CRt.wall_function_keep_cell(_ask, bore_D=float(bore_D), wall_cell_m=_wall_cell)
                # the extra levels may spend at most half the run's cell budget: a thin feature
                # is captured locally, never by re-meshing the whole part at the finest level
                _thin_regions = _thin_boxes(
                    _read_tris(_wall_stl), cell_m=_wall_cell,
                    budget_cells=max(50_000, int(strategy.get("thin_budget")
                                                 or 0.5 * _planned_budget)),
                    keep_cell_m=_keep)
                if _layer_note := str(getattr(_thin_regions, "layer_note", "") or ""):
                    logger.info("internal pass %d: %s - job_id=%s", attempt, _layer_note, job_id)
        except Exception:  # noqa: BLE001 - a measurement is an optimisation, never fatal
            logger.exception("internal build: thin-feature probe failed - continuing without "
                             "local thin refinement - job_id=%s", job_id)
            _thin_regions = []
        # what the probe left out to keep the budget (cad/thin_features.ThinRegions); a plain
        # list carries none
        _thin_note = str(getattr(_thin_regions, "note", "") or "")
        # CFDREQ-29: thin spots left unrefined for the wall-function layer are told too (layer_note)
        if _thin_regions or _thin_note or str(getattr(_thin_regions, "layer_note", "") or ""):
            # the thinnest REAL reading among the regions refined (or found, when none could be):
            # faces lying on each other are filtered out by the probe and never reach this text
            _t_min = (min(float(r.get("thinnest_m") or 0.0) for r in _thin_regions)
                      if _thin_regions else float(getattr(_thin_regions, "thinnest_m", 0) or 0))
            await publish.anote(
                f"Thin feature detected - {_mm(_t_min)} across, finer than the "
                f"{_wall_cell * 1000:.1f} mm wall cell; "
                + ("not refined locally" if not _thin_regions
                   else "refining locally so it is captured" if not _thin_note
                   else "refining locally as far as the cell budget allows")
                + (f" ({_thin_note})" if _thin_note else "")
                + (f"; {_ln}" if (_ln := str(getattr(_thin_regions, "layer_note", "") or "")) else ""),
                op_id=f"internal:thin-feature:{attempt}")
        # NARROW PASSAGES, against the cell at the wall too (the gap plan above): what is refined
        # where, and what the budget became - or, over the limit, how far the limit lets them be
        # refined and what the user can choose instead (resolution_short in the gap record)
        if _gap.regions or _gap.status == OVER_LIMIT:
            await publish.anote(
                _gap.words(_near_cell)
                + ("" if _gap.status not in (OVER_LIMIT, LIMITED) else
                   ". Options: " + " ".join(f"({i}) {o}" for i, o in
                                            enumerate(_gap.options(), 1))),
                op_id=f"internal:narrow-passage:{attempt}")
        if _gap.resolution_short:
            logger.info("internal pass %d: resolution short of the rule - %s - job_id=%s",
                        attempt, _gap.words(), job_id)

        await publish.anote(f"Meshing pass {attempt} of {max_attempts} - "
                     f"{_approach_words(strategy)}"
                     + (f" - made finer because the last mesh had too few cells across its "
                        f"narrowest passage: {_refined}" if _refined and not _coarsened else "")
                     + (f" - made coarser because the last pass ran out of time: {_coarsened}"
                        if _coarsened else ""),
                op_id=f"internal:pass-open:{attempt}")
        if attempt > 1:
            # a new attempt in the run box ("Attempt 2 of 4"), with why and what this pass does differently
            from meshpipeline.contracts import narration as _NT
            await _NT.atry(publish, "The last pass ran out of time · trying again with coarser cells" if _coarsened
                            else "The last pass had too few cells across the narrowest passage · trying again finer"
                            if _refined else "The last pass did not pass every check · trying again a different way",
                            n=attempt, of=max_attempts, op_id=f"internal:try:{attempt}")
        try:
            await _op_end(publish, _mem, "author_configuration", {"stage": "plan"}, True)
            await run.fence("author mesh specification")
            _spec = await _op_begin(publish, "validate_configuration", run)
            try:
                _sealed_before = set(_json.loads(
                    (workspace / ".sealed_ports.json").read_text()))
            except Exception:  # noqa: BLE001 - absent on a clean first attempt
                _sealed_before = set()
            # LAD-cfd-8: an opening the port-area gate refused on the attempt before (its facts,
            # carried) is refined one level finer, as a sealed one is - the lever its retry answers with
            from meshpipeline.engines.gate_facts import missed_ports
            _missed = missed_ports(workspace)
            _sealed_before |= {k for k, n in prep["names"].items() if k in _missed or n in _missed}
            summary = R.render_internal_case(
                workspace, names=prep["names"], features=prep["features"],
                wall_key=_wall_key,
                interior_point=t["interior_point"], bbox_min=t["bbox_min"],
                bbox_max=t["bbox_max"], base_cell=base_cell, surface_level=surface_level,
                feature_level=feature_level, n_layers=n_layers, last_layer_rel=last_rel,
                max_cells=_budget, quality=quality,
                port_sizes=_port_sizes, sealed_before=_sealed_before,
                thin_regions=[*_thin_regions, *_narrow_regions,
                              *(strategy.get("local_boxes") or [])],
                near_band_depth=_band_m if _band_set else None,
                distance_regions=_narrow_surfaces_, requirements=_ask)
            if int(summary.get("max_cells") or 0) > int(_budget or 0):
                # RUN-18 x RUN-9: the plan grew to what the part needs - the machine is picked on what it now plans
                _route_big(workspace, int(summary["max_cells"]), job_id=job_id, attempt=attempt)
            if _ask is not None and attempt == 1:
                await _say_requirements(publish, _ask.lines(), job_id=str(job_id or ""))
            _stop_on_repeated_case(workspace, _reviewed_ws, job_id=job_id,
                                   where=f"internal pass {attempt}")
            if _repeats_timed_out_case(workspace, _timeout_case):
                raise TimedOutCaseRepeats(f"internal pass {attempt}")
            await publish.anote(f"Filling the cavity - about {cells_across} cells across the bore, "
                         + _sizes_words(summary) + f"{n_layers} wall layers"
                         + (f"; {_band_note}" if _band_note else ""),
                    op_id=f"internal:filling:{attempt}")
            await publish.aplan(cells=_budget, layers=n_layers,
                                refinements=plan_refinements(
                                    surface_level=summary.get("surface_level"),
                                    cells_across=cells_across, near_wall=bool(_band_note),
                                    boxes=len(strategy.get("local_boxes") or [])),
                                op_id=f"internal:plan:{attempt}")
            if attempt == 1:
                from meshpipeline.contracts import narration as _N
                _base_m, _wall_m = _cell_sizes(summary)
                for _i, _line in enumerate(_N.cfd_plan_lines(
                        internal=True, cells=_budget, layers=n_layers, cells_across=cells_across,
                        boxes=len(strategy.get("local_boxes") or []), base_m=_base_m, wall_m=_wall_m)):
                    await _N.asay(publish, _line, op_id=f"internal:say:{attempt}:{_i}")
            # THE WHOLE DESIGN as one receipt, as every route says it (contracts/mesh_design)
            from meshpipeline.contracts import mesh_design as _MD
            # (its size is in its own plan lines above, so the receipt does not say it twice)
            await _MD.apublish(publish, job_id=job_id, workspace=workspace, attempt=attempt)
            run.note_authoring()
            # the pass's GUARD, from its planned cells (TIME-2) - the only clock
            _guard = pass_guard(_budget, job_id=job_id, attempt=attempt, workspace=workspace)
            _t_mesh = _time.monotonic()
            result = await _run_snappy_on_its_machine(
                R, workspace, publish, state.get("engine", "snappy"),
                read_purpose(workspace), run=run, native_attempt=attempt)
            _mesh_minutes = (_time.monotonic() - _t_mesh) / 60.0
            if result.get("case_contract_mismatch"):
                logger.error("internal pass %d: case refused by the patch-contract pre-flight - "
                             "job_id=%s: %s", attempt, job_id, result.get("log_tail"))
                return False
            if await _stop_on_launch_failure(workspace, result, publish, attempt=attempt, job_id=job_id):
                return False
            await _tell_leak_writer_fault(result, publish, attempt=attempt, job_id=job_id)
            if result.get("timed_out") and not result.get("kept_pass"):
                # THE GUARD STOPPED THE PASS (TIME-3): no coarser re-plan - the passes stop, and
                # the attempt is replayed as an infrastructure failure
                _trip_pass(workspace, _guard, attempt)
                raise PassGuardTripped(f"internal pass {attempt}")
            q = R.check_mesh(workspace)
            await publish.ameshed(q.get("cells"))
            fc = R._patch_face_counts(workspace)
            wall_faces = int(fc.get(prep["names"][_wall_key], 0))
            production, reason = _judge_snappy(result, q, wall_faces)
            _score = _pass_score(result, q, wall_faces)
            last_valid = bool(result.get("rc") == 0 and wall_faces > 0 and not q.get("fatal"))
            if result.get("kept_pass"):
                # TIME-tmp1, THE KEPT PASS: stopped by its time with its snapped mesh written whole - that mesh is
                # this pass's (no layers, said), judged like any other, and the passes stop: the time is spent
                last_valid = bool(wall_faces > 0 and not q.get("fatal"))
                production, _kept_cells, _repeat_stop = False, int(result["kept_pass"].get("cells") or 0), True
            # A mesh that carved over a declared port is NOT usable - it dies later at the
            # manifest gate ("zero faces") after burning review budget, and it must never be
            # the exhausted-path submission. Judge it HERE, name the port, and record it so
            # the next pass raises that port's local refinement. Only judged when a mesh
            # actually exists - on a crashed run every count is zero and says nothing.
            if result.get("rc") == 0 and (q.get("cells") or 0) > 0:
                _sealed_now = [p for p in prep["names"] if p != _wall_key
                               and int(fc.get(prep["names"][p], 0)) == 0]
                if _sealed_now:
                    try:
                        _prev_sealed = set(_json.loads(
                            (workspace / ".sealed_ports.json").read_text()))
                    except Exception:  # noqa: BLE001
                        _prev_sealed = set()
                    (workspace / ".sealed_ports.json").write_text(
                        _json.dumps(sorted(_prev_sealed | set(_sealed_now))))
                    _note_sealed_ever(workspace, _sealed_now)
                    _dias = ", ".join(
                        f"{p} (Ø{_port_sizes.get(p, 0.0) * 1000:.1f} mm)"
                        for p in _sealed_now)
                    production = False
                    last_valid = False
                    reason = (f"port(s) sealed over during castellation - zero faces on "
                              f"{_dias}. The opening is smaller than the local cells; "
                              f"its refinement is raised for the next pass")
                else:
                    (workspace / ".sealed_ports.json").unlink(missing_ok=True)
            # OVER THE STANDARD MACHINE'S CELLS ON A CEILING THE GAP PLAN RAISED: the narrow spots
            # cost more than priced. It is no longer thrown away and re-meshed smaller (a shell-side
            # heat exchanger 13.0 M and a valve cage adapter 9.4 M were cut back to 6.5 M and 2.7 M,
            # lab 2026-10-21, when the cell limit still failed the run): a sound mesh over it is
            # delivered as it is, with the note (LAD-cfd-4), and the mesh the rules asked for is
            # the one the user gets (Areen, 14 Nov).
            run.note_native_run(produced_usable_mesh=last_valid)
        except (_fence.StaleWorkerFenced, StaleExecutionPublish, ReviewedCaseRepeats):
            raise                      # supersession stops the invocation; see the external build
        except TimedOutCaseRepeats:
            # nothing was left to make coarser: the pass would rebuild, byte for byte, the case
            # that just came out broken. Not run - the passes stop here instead of burning another.
            logger.warning("internal pass %d authored the case that just came out broken, byte "
                           "for byte - not meshing it again - job_id=%s", attempt, job_id)
            production, reason, q, wall_faces = False, "", {}, 0
            _repeat_stop = True
        except PassGuardTripped:
            logger.warning("internal pass %d stopped by its guard clock - the passes stop: an earlier "
                           "sound pass is kept (TIME-8), else the attempt ends as an "
                           "infrastructure failure - job_id=%s", attempt, job_id)
            production, reason, q, wall_faces = False, "", {}, 0
            _timed_out_now = _repeat_stop = True
            last_valid = False
        except Exception as exc:  # noqa: BLE001
            logger.exception("internal attempt %d errored - job_id=%s", attempt, job_id)
            production, reason, q, wall_faces = False, f"attempt errored: {type(exc).__name__}", {}, 0
            last_valid = False

        logger.info("internal attempt %d - cells=%s wall_faces=%s skew_faces=%s -> %s (job_id=%s)",
                    attempt, q.get("cells"), wall_faces, q.get("skew_faces"),
                    "PRODUCTION-GRADE" if production else reason[:50], job_id)
        _shape = _pass_shape(q, wall_faces)
        if production:
            await publish.anote(f"Pass {attempt} produced a production-grade mesh - {_shape}",
                    op_id=f"internal:pass-outcome:{attempt}")
        else:
            await publish.anote(f"Pass {attempt} "
                                + _shortfall(_shape, reason, timed_out=_timed_out_now,
                                             kept_sound=_sound_kept(workspace),
                                             minutes=_mesh_minutes, repeat=_repeat_stop,
                                             last=attempt == max_attempts,
                                             by_clock=_by_clock(workspace), kept_pass=_kept_cells),
                    op_id=f"internal:pass-outcome:{attempt}")
        if production:
            _drop_sound_mesh(workspace)
            return True
        if last_valid and attempt < max_attempts and not _repeat_stop:
            # sound but not as clean as we aim for: kept aside while the next pass tries
            _keep_sound_mesh(workspace, _score)
        if _repeat_stop:
            break
        feedback, plan = reason, None

    # a broken last pass gives way to the newest sound mesh an earlier pass kept (LAD-cfd-3)
    last_valid = _end_passes(workspace, last_valid, job_id, _score if last_valid else None)
    logger.warning("internal build exhausted %d attempts - job_id=%s (last_valid=%s)",
                   max_attempts, job_id, last_valid)
    if last_valid:
        await publish.anote("Meshing passes exhausted - submitting the best mesh built "
                     "(valid, but not as clean as we aim for)",
                op_id="internal:passes-exhausted")
    return last_valid

# builder-tool hooks (spec._load_run_enricher / _load_build_driver)

def _snappy_guidance(ok: bool, fatal: list, res: dict, q: dict, wall_faces: int) -> str:
    if res["rc"] != 0:
        return ("snappyHexMesh failed - see log_tail. Common causes: locationInMesh not in "
                "the fluid, a missing eMesh feature file, or a malformed dict block.")
    if wall_faces == 0:
        return ("CARVE LEAKED: no wall-patch faces - the body was not captured. locationInMesh "
                "is not in the fluid region, or the surface refinement is too coarse to SEAL the "
                "body. Fix the point / raise the surface level, then run_mesh again.")
    if fatal:
        return f"Fatal defects {fatal}: retighten meshQualityControls or add local refinement, then run_mesh."
    cov = res.get("layer_coverage")
    skew = q.get("max_skewness")
    skew_frac = q.get("skew_fraction", 0.0) or 0.0
    n_skew = q.get("skew_faces", 0) or 0
    cov_s = f"{cov:.0f}%" if cov is not None else "n/a"
    msgs = []
    if cov is not None and cov < 70:
        msgs.append(f"layer coverage only {cov:.0f}% - raise nRelaxedIter, loosen the relaxed{{}} "
                    "quality block, or reduce nSurfaceLayers / thin the first layer at sharp regions "
                    "to keep layers. Keep layers PRESENT.")
    # Skewness judged by LOCALIZATION, not the single worst value. A few skewed faces at the
    # wing-body junction (an inherent limit of octree-hex+prism meshers - a structured C/H-block is
    # the only real fix, which snappy can't build) is PRODUCTION-GRADE and fully solvable with
    # skewness-corrected schemes. Only WIDESPREAD skew warrants a re-mesh; chasing checkMesh's
    # `max < 4` forces endless futile re-meshing of a mesh that is already good.
    if skew is not None and skew_frac > 5e-4:
        msgs.append(f"skewness is WIDESPREAD: {n_skew:,} faces ({skew_frac * 100:.3f}%) exceed the "
                    f"threshold (worst {skew:.1f}) - not just the junction. Add local refinement or "
                    "tighten the quality block, then run_mesh.")
    if not msgs:
        loc = (f"skew localized to {n_skew} junction face(s) ({skew_frac * 100:.4f}% of faces, worst "
               f"{skew:.1f}) - normal + solvable for external aero" if n_skew else "no skew flags")
        return (f"Body-fitted, layers {cov_s}, {loc}. This is PRODUCTION-GRADE - call submit_mesh now.")
    return " ".join(msgs)


def run_enricher(R, workspace, res: dict, q: dict, out: dict) -> None:
    fatal = out.get("fatal_defects", [])
    ok = bool(out.get("success"))
    # body-fitted engine - surface the production evidence cfMesh can't give.
    # Reach the shared patch-count helper THROUGH the engine seam (the adapter
    # forwards it) so builder_tools stays engine-agnostic.
    fc = R._patch_face_counts(workspace)
    _box = _box_patch_names(contract_patches(workspace))
    wall_faces = sum(c for p, c in fc.items() if p not in _box)
    out["layer_coverage_pct"] = res.get("layer_coverage")
    out["per_patch_layers"] = res.get("per_patch_layers")
    out["wall_faces"] = wall_faces
    # Report a PRODUCTION-GRADE signal, NOT checkMesh's raw mesh_ok=False - which a handful of
    # localized junction skewed faces trip on every hex+prism external-aero mesh. The model was
    # re-meshing a good mesh because it read the raw mesh_ok=False (+ a high single max_skewness)
    # as failure despite the guidance saying submit. The bar comes from the per-engine criteria
    # registry (engines.quality_criteria - same thresholds the judge and manifest use), so the
    # signal and the guidance agree and the verdict is user-citable.
    from meshpipeline.engines.quality_criteria import production_grade
    _pg, _ = production_grade("snappy", {
        "fatal": fatal, "wall_faces": wall_faces,
        "skew_fraction": q.get("skew_fraction", 0.0) or 0.0,
    })
    out["mesh_ok"] = bool(_pg)
    out["skew_faces"] = q.get("skew_faces", 0)
    out["skew_pct"] = round((q.get("skew_fraction", 0.0) or 0.0) * 100, 4)
    ok = ok and wall_faces > 0
    out["success"] = ok
    # Mark a production-grade mesh so configure_mesh can steer the model to SUBMIT it - GLM
    # tends to keep re-configuring the strategy after a good mesh instead of committing.
    if out["mesh_ok"] and ok:
        (workspace / ".mesh_ok").write_text("production-grade")
    out["guidance"] = _snappy_guidance(ok, fatal, res, q, wall_faces)


async def drive(workspace, state, *, job_id: str, publish: ExecutionEventPublisher,
                run: BuilderDriverRun,
                source_path: str = ""):
    from meshpipeline.engines.snappy.planner import plan_with_accounting
    plan = None
    if state.get("builder_mode", "initial") in ("initial", "rebuild"):
        prior_fb = (state.get("classifier_result", {}) or {}).get("summary", "") \
            or state.get("reviewer_feedback", "")
        _po = await plan_with_accounting(
            surface=_plan_surface(state, workspace),
            reference_length_m=state.get("reference_length_m"),
            workspace=workspace, job_id=job_id,
            request_txt=state.get("request_txt", ""),
            mesh_fidelity=state.get("effective_mesh_fidelity", ""), prior_feedback=prior_fb,
            flow_regime="internal" if state.get("flow_topology") == "internal" else "external",
            # the first plan is a real model round too, and omitting the publisher traces
            # nothing: the plan still succeeds, so the only symptom is a silent card
            publish=publish, attempt=_attempt_of(state), plan_call=run.plan_call_index)
        plan = _po.plan
        run.note_plan_round(_po.round)
    try:
        if state.get("flow_topology") == "internal":
            ok = await _build_internal_deterministic(
                workspace, state, job_id=job_id, publish=publish,
                source_path=source_path, initial_plan=plan, run=run)
            note = "internal build exhausted attempts - delivering best-effort mesh"
        else:
            ok = await _build_snappy_deterministic(
                workspace, state, job_id=job_id, publish=publish, initial_plan=plan, run=run)
            note = "snappy build exhausted attempts - delivering best-effort mesh"
    except ReviewedCaseRepeats:
        # Nothing was built and nothing failed: the retry would rebuild the mesh the review just
        # rejected. The caller ends the run on that review (agents/builder/agent.py).
        await run.fence("deliver builder outcome")
        outcome = run.outcome(produced_deliverable=False,
                              failure_marker=STOP_REVIEWED_CASE_REPEATS)
        return False, STOP_REVIEWED_CASE_REPEATS, outcome
    # The LAST fence: a superseded worker must not return Builder success, however much work it
    # completed. Past this point the outcome is this generation's to deliver.
    await run.fence("deliver builder outcome")
    outcome = run.outcome(produced_deliverable=ok, exhausted=True, failure_marker=note)
    return outcome.produced_deliverable, (outcome.terminal_value or note), outcome


def _attempt_of(state) -> int:
    # The 1-based pipeline attempt, numbered exactly as the attempt_N workspace is
    # (agents/builder/attempt.prepare: retry_count + 1). This used to read `current_attempt`,
    # a key PipelineState never carries, so EVERY builder invocation reported attempt 1 - and a
    # retried invocation then replayed the previous one's capture op_ids (planner:1:N:N) with
    # revised payloads, which the durable authority rightly quarantined as a CONFLICTING replay.
    # The attempt is part of the identity only when it is the real attempt.
    raw = (state or {}).get("retry_count")
    try:
        return int(raw) + 1 if isinstance(raw, (int, str)) else 1
    except (TypeError, ValueError):
        return 1

async def _op_begin(publish: ExecutionEventPublisher, op: str, run,
                    native_attempt: int = 1) -> str:
    if publish is None:
        return ""
    try:
        # The MESHING PASS is part of the identity. Every pass authors its own configuration and
        # runs its own mesher, so without it three separate operations arrive under one event id
        # and a reader keyed by that id sees one operation changing its mind. The run object
        # carries the pipeline attempt as `pipeline_attempt` - the old spelling read `attempt`,
        # an attribute BuilderDriverRun never had, so every invocation stamped 0 here.
        cid = (f"op:{getattr(run, 'job_id', '') or 'job'}:{getattr(run, 'pipeline_attempt', 0)}"
               f":{int(native_attempt)}:{op}")
        await publish.atool_call(cid, op, None, "started", op_id=cid)
        return cid
    except StaleExecutionPublish:
        raise
    except Exception:      # observability never costs a mesh
        return ""


async def _op_end(publish: ExecutionEventPublisher, cid: str, op: str,
                  result: dict | None, ok: bool) -> None:
    if not cid or publish is None:
        return
    try:
        await publish.atool_result(f"{cid}:r", cid, op, result,
                                   "success" if ok else "failure", op_id=f"{cid}:r")
    except StaleExecutionPublish:
        raise
    except Exception:
        pass
