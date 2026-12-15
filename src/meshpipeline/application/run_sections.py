# Responsibility: What a run's terminal record says of its CAD repair and its simplification, whoever ends the run: the two job API sections, built from the run's state - the worker's own at its end, or the last state the run checkpointed when somebody else ends it (its owner cancels it, or its worker is lost).
# Owns: the two section views at a run's end, the name of a run's checkpoint thread, and the bounded read of it.
# Boundaries: views and one read. It writes nothing, never raises, and an unreadable state is no section - an ending never waits on it past READ_S and never fails for it.
# Collaborates with: pipeline/repair_result.py and pipeline/simplify_result.py (the sections' shapes), application/pipeline_run.py (a run's own end), application/job_cancel.py (the owner's), application/maintenance/cleanup.py and application/execution_fence.py (a lost worker's).
from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping

logger = logging.getLogger(__name__)

#: the most an ending waits for the run's last checkpoint (a cancel holds the job's row while it does)
READ_S = 3.0

#: the repair card's line when the part it repaired was the simplified one
SIMPLIFIED_BEFORE_REPAIR = ("This repaired STEP is your part after simplification: the small features it removed "
                            "before meshing are not in it.")


def checkpoint_thread(job_id: str, generation: int) -> str:
    """The checkpoint thread one execution of a job writes: by state schema (a redelivery under another PipelineState
    shape never resumes it) and by execution generation (a superseded worker never shares the current one's)."""
    from meshpipeline.contracts.pipeline_state import STATE_SCHEMA_VERSION
    return f"{job_id}:s{STATE_SCHEMA_VERSION}:g{int(generation or 0)}"


def repair_section(final_state: Mapping | None) -> dict:
    """The job API's `repair` section for this run (pipeline/repair_result.section). Never raises."""
    try:
        from meshpipeline.pipeline.repair_goal import choice_of
        from meshpipeline.pipeline.repair_result import section
        from meshpipeline.pipeline.simplify_promote import handback_repair_in_use
        out = section(final_state or {}, choice=choice_of(final_state or {}))
        if out and handback_repair_in_use(final_state or {}):
            # A HANDBACK REPAIRED THE SIMPLIFIED PART: the repaired STEP handed back is that part, so it is missing
            # the features simplification removed - said on the card that offers it, never left to look like the
            # customer's own part repaired
            out["flags"] = [*(out.get("flags") or []), SIMPLIFIED_BEFORE_REPAIR]
        return out
    except Exception:  # noqa: BLE001 - a view of the repair never costs the run its ending
        return {}


def simplification_section(final_state: Mapping | None, *, delivered: bool = True) -> dict:
    """The job API's `simplification` section (pipeline/simplify_result.section). Never raises."""
    try:
        from meshpipeline.pipeline.simplify_result import section
        return section(final_state or {}, delivered=delivered)
    except Exception:  # noqa: BLE001 - a view of the simplification never costs the run its ending
        return {}


def stopped_sections(state: Mapping | None) -> tuple[dict, dict]:
    """(repair, simplification) for a run ended from outside, from the last state it checkpointed: what had been done
    by then. ({}, {}) when there is no state - nothing is said of a run nothing is known of."""
    if not state:
        return {}, {}
    repair = repair_section(state)
    if repair:
        # the ending closed any review the repair waited for: there is nothing left to decide
        for key in ("needs_review", "waiting_for_review"):
            if repair.get(key):
                repair[key] = False
    return repair, simplification_section(state, delivered=False)


async def _read(thread: str) -> dict:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    import meshpipeline.settings.providers as provcfg
    dsn = provcfg.POSTGRES_DSN.replace("+asyncpg", "").replace("+psycopg", "")
    # no setup(): a read never creates the saver's tables - a deployment without them has no run to read
    async with AsyncPostgresSaver.from_conn_string(dsn) as cp:
        kept = await cp.aget_tuple({"configurable": {"thread_id": thread}})
    return dict((kept.checkpoint.get("channel_values") or {}) if kept is not None else {})


async def last_state(job_id: str, generation: int) -> dict:
    """The last state this execution of the job checkpointed, or {} when it left none or it cannot be read within
    READ_S. Never raises."""
    try:
        return await asyncio.wait_for(_read(checkpoint_thread(job_id, generation)), READ_S)
    except Exception as exc:  # noqa: BLE001 - the sections are a courtesy; the ending is the point
        logger.warning("the run's last checkpoint could not be read (%s): its record carries no repair or "
                       "simplification section", type(exc).__name__)
        return {}


async def with_stopped_sections(result, *, job_id: str, generation: int):
    """The terminal record of a run ended from outside, with what the run had done to the part by its last checkpoint:
    its repair and its simplification, as a run that ended on its own says them. Never raises."""
    from meshpipeline.application import final_result as _fr
    repair, simplification = stopped_sections(await last_state(job_id, generation))
    return _fr.with_simplification(_fr.with_repair(result, repair), simplification)


__all__ = ["READ_S", "SIMPLIFIED_BEFORE_REPAIR", "stopped_sections", "checkpoint_thread", "last_state",
           "repair_section", "simplification_section", "with_stopped_sections"]
