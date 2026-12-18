# Responsibility: The workspace routes' shared dependency: the part (chat session) named in the path, read as the caller's
#   own - the same tenant rule as the chat endpoints (SessionRepository.get_for_owner with the caller's owner and
#   organisation) - else a 404 with a plain sentence.
# Boundaries: a lookup only; nothing is changed. Every workspace route that reads a part takes part_session first.
# Collaborates with: api/security.py (owner_dep, org_dep), persistence/repositories/session_repository.py.
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from fastapi import Depends, HTTPException

from meshpipeline.api.security import org_dep, owner_dep
from meshpipeline.persistence.session import get_db

#: what the caller reads when the part is not theirs or does not exist (the same words either way)
NOT_FOUND = "This part was not found."


@dataclass(frozen=True)
class Part:
    """The caller's part: its session id, the session row (read in its own short transaction) and who asked."""

    session_id: uuid.UUID
    session: Any
    owner_id: str
    organization_id: str


async def part_session(sid: uuid.UUID, owner_id: str = Depends(owner_dep),
                       organization_id: str = Depends(org_dep)) -> Part:
    """The part named by `{sid}` in the path, when it is the caller's; else 404 "This part was not found."."""
    from meshpipeline.persistence.repositories.session_repository import SessionRepository

    async with get_db() as db:
        session = await SessionRepository().get_for_owner(db, sid, owner_id, organization_id=organization_id)
    if session is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return Part(session_id=sid, session=session, owner_id=owner_id, organization_id=organization_id)


__all__ = ["NOT_FOUND", "Part", "part_session"]
