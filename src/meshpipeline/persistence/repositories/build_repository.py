# Responsibility: Read and write the build ledger's rows (part_builds) and a part's check list (part_check_lists), and find
#   a part's jobs by the session id their dispatch payload carries.
# Boundaries: rows only; numbering, facts and status are application/build_ledger*.py's. A request's read proves the part
#             is the caller's first (api/v1/workspace/deps.part_session); the per-part advisory lock serialises two
#             writers of one part, so a number is given once.
from __future__ import annotations

import uuid
import zlib

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from meshpipeline.persistence.models import ChatSession, PartBuild, PartCheckList, SimulationJob


def _lock_key(session_id: uuid.UUID) -> int:
    """A stable 31-bit advisory lock key for one part (the ledger's own namespace)."""
    return zlib.crc32(b"part_builds:" + str(session_id).encode()) & 0x7FFFFFFF


class BuildRepository:
    def new(self, db: AsyncSession, *, session_id: uuid.UUID, owner_id: str, organization_id: uuid.UUID | None,
            number: int, job_id: uuid.UUID | None = None) -> PartBuild:
        """A new row for a build, added to the caller's unit of work (written at its flush)."""
        row = PartBuild(id=uuid.uuid4(), session_id=session_id, owner_id=owner_id, organization_id=organization_id,
                        number=int(number), job_id=job_id, status="building", engine="", started_by="user",
                        facts={}, checks=[], steps=[], tries=[], pictures=[], summary="", final=False)
        db.add(row)
        return row

    async def lock_session(self, db: AsyncSession, session_id: uuid.UUID) -> None:
        """Hold this part's ledger until the transaction ends: two writers never give one number twice."""
        await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _lock_key(session_id)})

    async def part(self, db: AsyncSession, session_id: uuid.UUID) -> ChatSession | None:
        return await db.get(ChatSession, session_id)

    async def list_for_session(self, db: AsyncSession, session_id: uuid.UUID) -> list[PartBuild]:
        """Every row of one part, in number order. The caller has already proved the part is the caller's."""
        res = await db.execute(select(PartBuild).where(PartBuild.session_id == session_id)
                               .order_by(PartBuild.number))
        return list(res.scalars().all())

    async def top_number(self, db: AsyncSession, session_id: uuid.UUID) -> int:
        got = await db.execute(select(func.max(PartBuild.number)).where(PartBuild.session_id == session_id))
        return int(got.scalar() or 0)

    async def get_number(self, db: AsyncSession, session_id: uuid.UUID, number: int) -> PartBuild | None:
        res = await db.execute(select(PartBuild).where(PartBuild.session_id == session_id,
                                                       PartBuild.number == int(number)))
        return res.scalar_one_or_none()

    async def get_by_job(self, db: AsyncSession, job_id: uuid.UUID) -> PartBuild | None:
        res = await db.execute(select(PartBuild).where(PartBuild.job_id == job_id))
        return res.scalar_one_or_none()

    async def jobs_of_session(self, db: AsyncSession, session_id: uuid.UUID, owner_id: str) -> list[SimulationJob]:
        """The part's jobs: those of the part's owner whose dispatch payload names this session (the expression index
        of 0028), by start."""
        res = await db.execute(select(SimulationJob).where(
            SimulationJob.dispatch_payload["session_id"].astext == str(session_id),
            SimulationJob.owner_id == str(owner_id))
            .order_by(SimulationJob.created_at, SimulationJob.id))
        return list(res.scalars().all())

    async def check_list(self, db: AsyncSession, session_id: uuid.UUID) -> PartCheckList | None:
        return await db.get(PartCheckList, session_id)

    def new_check_list(self, db: AsyncSession, *, session_id: uuid.UUID, owner_id: str,
                       organization_id: uuid.UUID | None) -> PartCheckList:
        row = PartCheckList(session_id=session_id, owner_id=owner_id, organization_id=organization_id, checks=[])
        db.add(row)
        return row
