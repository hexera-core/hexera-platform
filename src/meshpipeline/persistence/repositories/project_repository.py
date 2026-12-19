# Responsibility: Read the rows the Projects list is built from, in two lean queries, and write a project's name.
# Owns: which columns those reads select - small ones and a few keys of the two big JSON columns, never the columns
#       whole (the run list loaded every job's full dispatch payload and final record to show five words a row).
# Boundaries: rows only; grouping, titles and wording are application/projects.py's. Every read is tenant-scoped.
from __future__ import annotations

import uuid

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from meshpipeline.persistence.models import ChatSession, GeometrySource, PartBuild, SimulationJob
from meshpipeline.persistence.repositories import tenant_scope

#: The keys of a job's final record the list's words are read from (final_result.review_outcome_of and
#: api/v1/simulation.mesh_kind_of). Only these leave the database.
FINAL_KEYS = ("status", "reviewer_verdict", "requirement_caveats", "failure_category", "purpose", "mesh_size")


def _final_slim():
    fr = SimulationJob.final_result
    pairs = []
    for key in FINAL_KEYS:
        pairs += [key, fr[key]]
    return func.jsonb_build_object(*pairs)


def _session_of_run():
    """The chat session a run belongs to: the one its dispatch payload names (the expression index of 0028)."""
    return SimulationJob.dispatch_payload["session_id"].astext


class ProjectRepository:
    async def runs(self, db: AsyncSession, owner_id: str, *, organization_id: str = "", limit: int) -> list:
        """The tenant's newest runs, one lean row each: what a run's line in the list says, and its part."""
        label = func.coalesce(ChatSession.domain,
                              func.nullif(SimulationJob.dispatch_payload["domain"].astext, ""))
        statement = (
            select(SimulationJob.id, SimulationJob.status, SimulationJob.created_at, SimulationJob.ended_at,
                   SimulationJob.current_attempt, SimulationJob.failed_reason,
                   SimulationJob.dispute_operation_key.is_not(None).label("is_rerun"),
                   _session_of_run().label("session_id"),
                   SimulationJob.dispatch_payload["purpose"].astext.label("purpose"),
                   _final_slim().label("final"),
                   GeometrySource.original_filename.label("file"),
                   label.label("label"),
                   PartBuild.number.label("build_number"))
            .outerjoin(GeometrySource, GeometrySource.id == SimulationJob.geometry_source_id)
            .outerjoin(ChatSession, ChatSession.job_id == SimulationJob.id)
            .outerjoin(PartBuild, PartBuild.job_id == SimulationJob.id)
            .where(tenant_scope.scope(SimulationJob, owner_id=owner_id, organization_id=organization_id))
            .order_by(SimulationJob.created_at.desc(), SimulationJob.id.desc())
            .limit(limit))
        return list((await db.execute(statement)).all())

    async def parts(self, db: AsyncSession, owner_id: str, *, organization_id: str = "", limit: int) -> list:
        """The tenant's parts (a conversation with a part in it, or one the user named), newest activity first."""
        statement = (
            select(ChatSession.id, ChatSession.name, ChatSession.domain, ChatSession.created_at,
                   ChatSession.updated_at, GeometrySource.original_filename.label("file"))
            .outerjoin(GeometrySource, GeometrySource.id == ChatSession.geometry_source_id)
            .where(tenant_scope.scope(ChatSession, owner_id=owner_id, organization_id=organization_id),
                   or_(ChatSession.geometry_source_id.is_not(None), ChatSession.name.is_not(None)))
            .order_by(ChatSession.updated_at.desc(), ChatSession.id.desc())
            .limit(limit))
        return list((await db.execute(statement)).all())

    async def part(self, db: AsyncSession, session_id: uuid.UUID, owner_id: str, *,
                   organization_id: str = ""):
        """One part's row, as `parts` reads it, when it is the caller's; else None."""
        statement = (
            select(ChatSession.id, ChatSession.name, ChatSession.domain, ChatSession.created_at,
                   ChatSession.updated_at, GeometrySource.original_filename.label("file"))
            .outerjoin(GeometrySource, GeometrySource.id == ChatSession.geometry_source_id)
            .where(ChatSession.id == session_id,
                   tenant_scope.scope(ChatSession, owner_id=owner_id, organization_id=organization_id)))
        return (await db.execute(statement)).first()

    async def rename(self, db: AsyncSession, session_id: uuid.UUID, owner_id: str, *, organization_id: str = "",
                     name: str | None) -> bool:
        """Set the part's name (None = called after its file again). False when the part is not the caller's.
        The part keeps its place in the list: a rename is not activity (updated_at is written back as it was)."""
        result = await db.execute(
            update(ChatSession)
            .where(ChatSession.id == session_id,
                   tenant_scope.scope(ChatSession, owner_id=owner_id, organization_id=organization_id))
            .values(name=name, updated_at=ChatSession.updated_at)
            .execution_options(synchronize_session=False))
        return bool(result.rowcount)


__all__ = ["FINAL_KEYS", "ProjectRepository"]
