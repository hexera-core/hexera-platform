# Responsibility: THE STUDIES ENDPOINTS (workspace contract 8.1, package 04): a part's studies, one study with its rounds
#   and workers, the Stop the chat calls while a study runs, and the pictures a study build's worker chose.
# Boundaries: transport only - application/study_service carries out and records; this file checks the part is the
#   caller's (deps.part_session) and that the study belongs to that part, and turns a refusal into a plain sentence.
#   An empty list is [] with a 200; a missing study is a 404 with a sentence, never a raw error.
# Collaborates with: api/v1/workspace/deps.py (the seam), application/study_service.py, application/study_workers.py.
from __future__ import annotations

import asyncio
import re

from fastapi import APIRouter, Depends, HTTPException, Response

from meshpipeline.api.security import owner_dep
from meshpipeline.api.v1.workspace.deps import Part, part_session

router = APIRouter(tags=["workspace"])

#: what the caller reads when the study is not on this part (or not theirs)
STUDY_NOT_FOUND = "This study was not found."
#: a picture's file name as study_workers.keep_pictures writes it
_PICTURE = re.compile(r"^[A-Za-z0-9_.\-]{1,120}\.png$")


async def _own_study(part: Part, study_id: str) -> dict:
    from meshpipeline.application import study_service as SS
    row = await asyncio.to_thread(SS.study_record, study_id)
    if row is None or str(row.get("session_id")) != str(part.session_id):
        raise HTTPException(status_code=404, detail=STUDY_NOT_FOUND)
    return row


@router.get("/parts/{sid}/studies")
async def list_studies(part: Part = Depends(part_session)) -> dict:
    """{"studies": [Study]}: every study of the part, oldest first; [] when there is none."""
    from meshpipeline.application import study_service as SS
    studies = await asyncio.to_thread(SS.list_studies, str(part.session_id))
    return {"studies": [SS.dump(s) for s in studies]}


@router.get("/parts/{sid}/studies/{study_id}")
async def get_study(study_id: str, part: Part = Depends(part_session)) -> dict:
    """The study with its rounds and workers."""
    from meshpipeline.application import study_service as SS
    await _own_study(part, study_id)
    try:
        return SS.dump(await asyncio.to_thread(SS.get_study, study_id))
    except SS.StudyNotFound as exc:
        raise HTTPException(status_code=404, detail=STUDY_NOT_FOUND) from exc


@router.post("/parts/{sid}/studies/{study_id}/stop")
async def stop_study(study_id: str, part: Part = Depends(part_session),
                     _owner: str = Depends(owner_dep)) -> dict:
    """{"ok": true}: no new build starts; builds already going finish or end at their next Opus call. Stopping a study
    that has already ended is also ok."""
    from meshpipeline.application import study_service as SS
    await _own_study(part, study_id)
    await asyncio.to_thread(SS.stop_study, study_id)
    return {"ok": True}


@router.get("/parts/{sid}/studies/{study_id}/builds/{build}/pictures/{name}")
async def study_picture(study_id: str, build: int, name: str, part: Part = Depends(part_session)) -> Response:
    """One picture a study build's worker chose for the lead (Build.pictures[].url)."""
    from meshpipeline.application.study_workers import study_key
    from meshpipeline.contracts.object_storage import get_object_store
    await _own_study(part, study_id)
    if not _PICTURE.match(name):
        raise HTTPException(status_code=404, detail="This picture was not found.")
    store = get_object_store()
    key = study_key(study_id, int(build), f"pictures/{name}")
    try:
        data = await asyncio.to_thread(store.get_bytes, object_key=key)
    except Exception as exc:  # noqa: BLE001 - not kept, or gone: said plainly
        raise HTTPException(status_code=404, detail="This picture was not found.") from exc
    return Response(content=data, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


__all__ = ["STUDY_NOT_FOUND", "router"]
