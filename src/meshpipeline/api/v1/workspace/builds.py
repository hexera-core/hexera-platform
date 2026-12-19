# Responsibility: Serve a part's builds over HTTP (workspace A1, contract workspace-v1 8.1): the builds list and one build,
#   a build's downloads, the facts plots can use, a plot's points, and how one mesh's elements are spread.
# Boundaries: transport only. Every read is the caller's own part (deps.part_session first). The ledger is
#   application/build_ledger's (its read runs the backfill, so every job of the part is a numbered build); the plot data
#   is application/build_ledger_data's. An empty part is {"builds": []} with a 200; a missing build is a 404 in words.
# Collaborates with: api/v1/workspace/deps.py, application/build_ledger.py, application/build_ledger_data.py,
#   api/v1/simulation.py (a job's artifacts and its viewer data), application/job_service.py (signed links).
from __future__ import annotations

import asyncio
import logging
import uuid

from fastapi import APIRouter, Body, Depends, HTTPException, Query

from meshpipeline.api.security import owner_dep
from meshpipeline.api.v1.workspace.deps import Part, part_session
from meshpipeline.persistence.session import get_db

logger = logging.getLogger(__name__)
router = APIRouter()

#: the fields the list leaves out (contract 8.2)
_FULL_ONLY = ("steps", "tries", "pictures")


async def _builds(part: Part) -> list[dict]:
    from meshpipeline.application import build_ledger as BL
    got = await BL.alist_builds(str(part.session_id))
    return [b.model_dump(mode="json", by_alias=True) for b in got]


async def _build(part: Part, n: int) -> dict:
    found = next((b for b in await _builds(part) if b["number"] == int(n)), None)
    if found is None:
        raise HTTPException(404, f"This part has no build #{int(n)}.")
    return found


def _job_id(build: dict) -> uuid.UUID:
    if not build.get("job_id"):
        raise HTTPException(404, f"Build #{build['number']} has no mesh yet.")
    return uuid.UUID(build["job_id"])


def _prefetch(builds: list[dict]) -> None:
    """THE BACKFILL ON READ (19 Dec): a family or study build delivered before its worker kept its 3D view has it made
    from its kept mesh now, in the background, so it is there when it is opened (application/build_mesh)."""
    from meshpipeline.application.build_mesh import prefetch_soon
    try:
        prefetch_soon(builds)
    except Exception:  # noqa: BLE001 - the list is the answer; the backfill is asked again on the next read
        logger.info("builds list: the backfill was not started", exc_info=True)


@router.get("/parts/{sid}/builds")
async def list_builds(part: Part = Depends(part_session)):
    """The part's builds in number order, without steps, tries and pictures."""
    builds = await _builds(part)
    _prefetch(builds)
    return {"builds": [{k: v for k, v in b.items() if k not in _FULL_ONLY} for b in builds]}


@router.get("/parts/{sid}/builds/{n}")
async def get_build(n: int, part: Part = Depends(part_session)):
    return await _build(part, n)


@router.get("/parts/{sid}/builds/{n}/outputs")
async def build_outputs(n: int, part: Part = Depends(part_session)):
    """This build's downloads: the mesh files, the bundle, the reports, each with a fresh signed link."""
    from meshpipeline.api.v1 import simulation as SIM
    from meshpipeline.application.job_service import JobService

    build = await _build(part, n)
    svc = JobService()
    if not build.get("job_id"):
        if not build.get("study_id"):
            return {"outputs": []}
        # a study build's downloads, kept by its worker as a job's (application/study_workers.keep_outputs)
        from meshpipeline.application.study_workers import study_outputs
        engine, rows = await asyncio.to_thread(study_outputs, str(build["study_id"]), int(n))
        return {"outputs": await _outputs(svc, engine, rows)}
    async with get_db() as db:
        job = await svc.get_job(db, _job_id(build), part.owner_id, organization_id=part.organization_id)
        if job is None or SIM._is_cancelled(job):
            return {"outputs": []}
        engine = str(((job.final_result or {}) if isinstance(job.final_result, dict) else {}).get("engine") or "")
        rows = [(a.artifact_type, str(getattr(a, "logical_key", "") or ""), a.storage_key, a.size_bytes)
                for a in sorted(job.artifacts or [], key=SIM._menu_rank)]
    return {"outputs": await _outputs(svc, engine, rows)}


async def _outputs(svc, engine: str, rows) -> list[dict]:
    """The offered downloads among stored files, each with its label and a fresh signed link."""
    from meshpipeline.api.v1 import simulation as SIM
    from meshpipeline.application import build_ledger_data as WD
    outputs = []
    for t, key, storage_key, size in rows:
        kind = WD.output_kind(getattr(t, "value", str(t)), key)
        if kind is None:
            continue
        outputs.append({"kind": kind, "label": SIM._artifact_label(t, engine, key),
                        "bytes": int(size) if size is not None else None,
                        "url": await svc.signed_url(storage_key, size)})
    return outputs


@router.get("/parts/{sid}/fields")
async def part_fields(part: Part = Depends(part_session)):
    """The facts plots can use on this part: every key at least one build has."""
    from meshpipeline.application import build_ledger_data as WD
    return {"fields": WD.fields_of(await _builds(part))}


@router.post("/parts/{sid}/series")
async def part_series(spec: dict = Body(...), part: Part = Depends(part_session),
                      _owner: str = Depends(owner_dep)):
    """One plot's points (body: PlotSpec), from the builds' facts and checks. `_owner`: part_session checks the
    owner already (FastAPI runs owner_dep once per request); named here so every POST route states its auth."""
    from pydantic import ValidationError

    from meshpipeline.application import build_ledger_data as WD
    from meshpipeline.contracts.workspace import PlotSpec

    try:
        plot = PlotSpec.model_validate(spec).model_dump()
    except ValidationError as exc:
        raise HTTPException(422, "This is not a plot the workspace can draw: "
                            + "; ".join(str(e.get("msg", "")) for e in exc.errors()[:3])) from exc
    return WD.series_of(plot, await _builds(part))


async def _spreads(build: dict) -> dict:
    from meshpipeline.application.build_spreads import spreads_for
    try:
        return await spreads_for(build)
    except Exception as exc:  # noqa: BLE001 - the store is a dependency, never the caller's fault
        logger.warning("spreads unreadable for build %s: %s", build.get("number"), type(exc).__name__)
        raise HTTPException(503, "The mesh's numbers are not reachable right now. Try again in a moment.") from exc


@router.get("/parts/{sid}/builds/{n}/spreads")
async def build_spreads(n: int, part: Part = Depends(part_session)):
    """How this build's elements are spread over every number measured on them: counts only, however big the mesh."""
    return await _spreads(await _build(part, n))


@router.get("/parts/{sid}/builds/{n}/histogram")
async def build_histogram(n: int, measure: str = Query("scaled_jacobian", max_length=64),
                          part: Part = Depends(part_session)):
    """One measure's histogram from the delivered mesh's stored spread (the bars the viewer draws)."""
    from meshpipeline.api.v1 import simulation as SIM
    from meshpipeline.application import build_ledger_data as WD
    from meshpipeline.application import build_mesh as BM

    build = await _build(part, n)
    m = BM.mesh_of(build)
    kept = None if m is not None and m.job_id else await _spreads(build)
    data: dict = {}
    try:
        if m is not None and m.job_id:
            data = await SIM._viewer_data(_job_id(build), part.owner_id, organization_id=part.organization_id)
        elif m is not None:
            # a study build's own view, when kept; never waited for here (its kept spread answers meanwhile)
            data = await BM.aviewer_payload(m, wait_s=0) or {}
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
    except Exception:  # noqa: BLE001 - a study build's view not there or not readable: its kept spread answers
        logger.info("histogram: the view of build #%s was not read", int(n), exc_info=True)
    got = await asyncio.to_thread(WD.histogram_of, (data or {}).get("surface") or {}, measure)
    if got is None:
        # a number with no limit has no bars in the viewer, and a study build no viewer mesh: its own spread
        kept = kept or await _spreads(build)
        got = next((m for m in kept["measures"] if m["measure"] == measure), None)
    if got is None:
        raise HTTPException(404, f"Build #{int(n)} has no measured spread of {measure.replace('_', ' ')}.")
    return got
