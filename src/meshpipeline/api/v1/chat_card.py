# Responsibility: Serve the part's one live card over HTTP: read it at any moment, set its repair choice, and press its
#   Proceed.
# Boundaries: transport only; what the card says, what it lacks and what a press starts are application/card_press.py's.
#   The press is the only request of the chat that starts a mesh, a study, a family or a version.
from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from meshpipeline.api.security import org_dep, owner_dep, plan_dep
from meshpipeline.contracts.workspace import LiveCard
from meshpipeline.persistence.session import get_db

router = APIRouter()


class PartReading(BaseModel):
    """Where the part's reading stands: it begins at the upload. Proceed stays off until it is done."""
    state: Literal["running", "done", "failed"]
    why: str = ""
    seconds: float | None = None   # since it began while it runs; how long it took once done
    # the engineer_reply key of Opus's turn the reading's end woke: given with the first done/failed, kept after
    reply_key: str | None = None


class CardOut(BaseModel):
    card: LiveCard | None = None
    part_reading: PartReading | None = None


async def _out(session_id: uuid.UUID, card: Any) -> CardOut:
    import asyncio

    from meshpipeline.application import card_press as CP
    return CardOut(card=card, part_reading=await asyncio.to_thread(CP.part_reading, str(session_id)))


class PressIn(BaseModel):
    """The card the user saw when they pressed: its id and its revision."""
    id: str = Field(min_length=1, max_length=64)
    revision: int = Field(ge=1)


class RepairIn(BaseModel):
    """The card's repair choice, on the card and revision the user saw."""
    id: str = Field(min_length=1, max_length=64)
    revision: int = Field(ge=1)
    choice: Literal["direct", "repair"]


class PressOut(BaseModel):
    card: LiveCard | None = None
    reply: str = ""
    job_id: uuid.UUID | None = None
    study_id: str | None = None
    #: the finished run a change was started on, for the page to hold that mesh as "being changed"
    change_of: uuid.UUID | None = None


async def _pressed_change(job_id: uuid.UUID, body: dict[str, Any], **who: Any) -> Any:
    from meshpipeline.api.schemas.job import DisputeIn
    from meshpipeline.api.v1 import simulation as SIM
    return await SIM.send_change(job_id, DisputeIn.model_validate(body), pressed=True, **who)


@router.get("/card/{session_id}", response_model=CardOut,
            description="The part's one live card: what will be built, its revision, whether it can be approved now "
                        "and, if not, the one thing missing. null with no card.")
async def read_card(session_id: uuid.UUID, owner_id: str = Depends(owner_dep),
                    organization_id: str = Depends(org_dep)) -> CardOut:
    from meshpipeline.application import card_press as CP
    from meshpipeline.persistence.repositories.session_repository import SessionRepository
    async with get_db() as db:
        session = await SessionRepository().get_for_owner(db, session_id, owner_id, organization_id=organization_id)
    if session is None:
        raise HTTPException(404, "Session not found")
    return await _out(session_id, await CP.current(session, db_factory=get_db))


@router.post("/card/{session_id}/approve", response_model=PressOut,
             description="The card's Proceed, with the id and revision the user saw. Starts exactly what the card says, "
                         "once. 409 with the reason and the card as it is now when nothing was started.")
async def approve_card(session_id: uuid.UUID, body: PressIn, owner_id: str = Depends(owner_dep),
                       organization_id: str = Depends(org_dep), plan: str = Depends(plan_dep)) -> PressOut:
    from meshpipeline.application import card_press as CP
    from meshpipeline.persistence.repositories.session_repository import SessionRepository
    got = await CP.press(session_id, owner_id, body.id, body.revision, organization_id=organization_id,
                         plan=plan if isinstance(plan, str) else "", session_repo=SessionRepository(),
                         db_factory=get_db, send_change=_pressed_change)
    if not got.found:
        raise HTTPException(404, "Session not found")
    if not got.ok:
        raise HTTPException(409, {"message": got.reply, "card": got.card})
    return PressOut(card=got.card, reply=got.reply, job_id=got.job_id, study_id=got.study_id, change_of=got.change_of)


@router.post("/card/{session_id}/repair", response_model=CardOut,
             description="The card's repair choice: mesh the CAD as it is (direct) or repair it first. Taken at once as "
                         "the card's next revision; its Proceed sends it. 409 with the reason and the card as it is "
                         "now when it was not taken.")
async def choose_repair(session_id: uuid.UUID, body: RepairIn, owner_id: str = Depends(owner_dep),
                        organization_id: str = Depends(org_dep)) -> CardOut:
    from meshpipeline.application import card_press as CP
    from meshpipeline.persistence.repositories.session_repository import SessionRepository
    got = await CP.choose_repair(session_id, owner_id, body.id, body.revision, body.choice,
                                 organization_id=organization_id, session_repo=SessionRepository(), db_factory=get_db)
    if not got.found:
        raise HTTPException(404, "Session not found")
    if not got.ok:
        raise HTTPException(409, {"message": got.reply, "card": got.card})
    return await _out(session_id, got.card)
