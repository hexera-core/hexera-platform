# Responsibility: THE BUILD LEDGER'S BACKFILL (workspace A1): put every existing part's jobs into the ledger, numbered by
#   start time, with their parents - the same sync the builds list runs on every read, done for every part at once.
# Owns: walking the parts that have jobs; nothing else (numbering and facts are application/build_ledger_db's).
# Boundaries: idempotent - running it twice gives the same numbers; a part that fails is logged and the walk goes on.
#   Run by hand: `python -m meshpipeline.application.build_ledger_backfill [--dry-run]`.
from __future__ import annotations

import argparse
import asyncio
import logging
import uuid

from sqlalchemy import select

logger = logging.getLogger(__name__)


async def parts_with_jobs(db) -> list[uuid.UUID]:
    """Every chat session that has a job naming it in its dispatch payload."""
    from meshpipeline.persistence.models import ChatSession, SimulationJob

    sids = (await db.execute(select(SimulationJob.dispatch_payload["session_id"].astext).distinct())).scalars().all()
    out: list[uuid.UUID] = []
    for s in sids:
        try:
            out.append(uuid.UUID(str(s)))
        except (TypeError, ValueError):
            continue
    if not out:
        return []
    have = (await db.execute(select(ChatSession.id).where(ChatSession.id.in_(out)))).scalars().all()
    return sorted(set(have), key=str)


async def backfill(session_factory, *, dry_run: bool = False) -> dict:
    """Sync every part; {parts, builds, failed}."""
    from meshpipeline.application.build_ledger_db import sync

    done = {"parts": 0, "builds": 0, "failed": 0}
    async with session_factory() as db:
        sids = await parts_with_jobs(db)
    for sid in sids:
        try:
            async with session_factory() as db:
                rows = await sync(db, sid)
                if dry_run:
                    await db.rollback()
                else:
                    await db.commit()
                done["parts"] += 1
                done["builds"] += len(rows)
        except Exception:  # noqa: BLE001 - one part never stops the walk
            done["failed"] += 1
            logger.warning("ledger backfill: part %s was not synced", sid, exc_info=True)
    return done


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Put every part's jobs into the build ledger.")
    ap.add_argument("--dry-run", action="store_true", help="sync and roll back: count only")
    args = ap.parse_args(argv)
    from meshpipeline.persistence.session import AsyncSessionLocal

    got = asyncio.run(backfill(AsyncSessionLocal, dry_run=args.dry_run))
    print(got)
    return 1 if got["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
