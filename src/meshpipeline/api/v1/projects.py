# Responsibility: THE PROJECTS ROUTES: the caller's projects (one row per part's conversation, its runs inside), one
#   project's name for the top bar, and a rename that persists.
# Boundaries: transport over application/projects.py; tenant-scoped through it. A part that is not the caller's and
#   a missing one answer the same 404.
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from meshpipeline.api.security import org_dep, owner_dep
from meshpipeline.api.v1.simulation import mesh_kind_of
from meshpipeline.application import projects as P
from meshpipeline.persistence.session import get_db

router = APIRouter()

NOT_FOUND = "This project was not found."


class RenameIn(BaseModel):
    #: the new name; empty puts the file's name back
    name: str = ""


@router.get("")
async def list_projects(limit: int = P.PROJECTS_MAX, owner_id: str = Depends(owner_dep),
                        organization_id: str = Depends(org_dep)) -> dict:
    async with get_db() as db:
        return await P.list_projects(db, owner_id, organization_id=organization_id, limit=limit,
                                     kind_of=mesh_kind_of)


@router.get("/{session_id}")
async def get_project(session_id: uuid.UUID, owner_id: str = Depends(owner_dep),
                      organization_id: str = Depends(org_dep)) -> dict:
    async with get_db() as db:
        got = await P.read_project(db, session_id, owner_id, organization_id=organization_id)
    if got is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return got


@router.patch("/{session_id}")
async def rename_project(session_id: uuid.UUID, body: RenameIn, owner_id: str = Depends(owner_dep),
                         organization_id: str = Depends(org_dep)) -> dict:
    async with get_db() as db:
        got = await P.rename_project(db, session_id, owner_id, body.name, organization_id=organization_id)
    if got is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return got
