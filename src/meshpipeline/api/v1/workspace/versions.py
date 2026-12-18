# Responsibility: THE VERSIONS ENDPOINTS (workspace contract 8.1, package 06): a part's versions, one version, the diff
#   between two, a fresh signed bundle link, and the soft delete.
# Boundaries: transport only - the caller's tenant is checked here (the part, or the version's part, must be theirs,
#   else a 404 with a plain sentence), and everything else is application/version_service.py's.
# Collaborates with: api/v1/workspace/__init__.py (mounts `router` under /api/v1 with no prefix), api/security
#   (owner_dep, org_dep), persistence SessionRepository (the tenant-scoped read).
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query

from meshpipeline.api.security import org_dep, owner_dep
from meshpipeline.application import version_service as VS
from meshpipeline.persistence.repositories.session_repository import SessionRepository
from meshpipeline.persistence.session import get_db

router = APIRouter(tags=["workspace"])

_NO_PART = "That part was not found."


async def _owned(session_id: object, owner_id: str, organization_id: str) -> None:
    """The part must be the caller's (the chat endpoints' tenant rule); anything else is a 404."""
    try:
        sid = uuid.UUID(str(session_id))
    except ValueError:
        raise HTTPException(404, _NO_PART) from None
    async with get_db() as db:
        held = await SessionRepository().get_for_owner(db, sid, owner_id, organization_id=organization_id)
    if held is None:
        raise HTTPException(404, _NO_PART)


async def _version(version_id: str, owner_id: str, organization_id: str) -> dict:
    """The live version's record, when its part is the caller's; a 404 with one sentence otherwise (the same sentence
    whether it never existed or is someone else's)."""
    try:
        row = await VS.get_record(version_id)
    except VS.NotFound as e:
        raise HTTPException(404, str(e)) from None
    try:
        await _owned(row["session_id"], owner_id, organization_id)
    except HTTPException:
        raise HTTPException(404, "That version is not there. It may have been deleted.") from None
    return row


@router.get("/parts/{sid}/versions")
async def part_versions(sid: uuid.UUID, owner_id: str = Depends(owner_dep),
                        organization_id: str = Depends(org_dep)) -> dict:
    await _owned(sid, owner_id, organization_id)
    return {"versions": await VS.list_versions(str(sid))}


@router.get("/versions/{version_id}")
async def version(version_id: str, owner_id: str = Depends(owner_dep),
                  organization_id: str = Depends(org_dep)) -> dict:
    row = await _version(version_id, owner_id, organization_id)
    return await VS.get_version(row["id"])


@router.get("/versions/{version_id}/diff")
async def version_diff(version_id: str, from_: str | None = Query(None, alias="from"),
                       owner_id: str = Depends(owner_dep), organization_id: str = Depends(org_dep)) -> dict:
    row = await _version(version_id, owner_id, organization_id)
    try:
        return await VS.diff(row["id"], from_)
    except VS.NotFound as e:
        raise HTTPException(404, str(e)) from None


@router.get("/versions/{version_id}/bundle")
async def version_bundle(version_id: str, owner_id: str = Depends(owner_dep),
                         organization_id: str = Depends(org_dep)) -> dict:
    row = await _version(version_id, owner_id, organization_id)
    try:
        return await VS.bundle_link(row["id"])
    except VS.NotFound as e:
        raise HTTPException(404, str(e)) from None
    except Exception:  # noqa: BLE001 - the store's own words are not the user's
        raise HTTPException(503, "The download link could not be made just now. Try again in a minute.") from None


@router.delete("/versions/{version_id}")
async def version_delete(version_id: str, owner_id: str = Depends(owner_dep),
                         organization_id: str = Depends(org_dep)) -> dict:
    row = await _version(version_id, owner_id, organization_id)
    await VS.delete(row["id"])
    return {"ok": True}
