# Responsibility: A build's viewer payloads for the workspace (contract workspace-v1, 8.1): `GET /parts/{sid}/builds/{n}
#   /surface` (today's payload plus 8.6: the size-type measures and `regions`) and `.../grid-surface` (the same shape
#   thinned to about 300 k faces for the Compare grid, made once and cached).
# Owns: those two routes and their plain-word failures.
# Boundaries: it reads the build's stored viewer payload wherever its mesh is kept (application/build_mesh: under its
#   job, or under its study for a family or study build, which has no job); it measures nothing (the measures were
#   taken on the worker, render/surface_extras; the grid is render/grid_payload's). The caller's part is checked by
#   api/v1/workspace/deps.part_session, the same tenant rule as the chat.
# Collaborates with: application/build_mesh (the build and where its mesh is), render/grid_payload (stored payloads and
#   the grid), render/surface_extras (regions).
from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException

from meshpipeline.api.v1.workspace.deps import part_session

logger = logging.getLogger(__name__)

router = APIRouter(tags=["workspace"])

NO_BUILD = "There is no build #{n} on this part."
BUILDING = "Build #{n} is still building: its mesh is shown when it ends."
NO_MESH = "Build #{n} delivered no mesh to show."
STORE_DOWN = "The mesh view is not reachable right now. Try again in a moment."
TOO_BIG = "The 3D view of build #{n} is too big to show here; its downloads have the full mesh."
BEING_MADE = "The 3D view of build #{n} is being made from its mesh. Try again in a minute."
NOT_MADE = "The 3D view of build #{n} could not be made: {why}. Its downloads have the full mesh."


def _get(obj, key, default=None):
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def _sid_of(part) -> str:
    """The session id the dependency resolved (a session row, or its id)."""
    for key in ("session_id", "id"):
        v = _get(part, key)
        if v:
            return str(v)
    return str(part)


async def _mesh_of(sid: str, n: int):
    """Where build #n's mesh is (application/build_mesh), or the plain-word 404 of why it has none."""
    from meshpipeline.application.build_mesh import abuild_mesh
    b, m = await abuild_mesh(sid, int(n))
    if b is None:
        raise HTTPException(404, NO_BUILD.format(n=n))
    if m is None:
        if _get(b, "status") == "building":
            raise HTTPException(404, BUILDING.format(n=n))
        raise HTTPException(404, NO_MESH.format(n=n))
    return m


async def _surface_of(m, n: int) -> dict:
    from meshpipeline.application.build_mesh import ViewBeingMade, ViewNotMade, asurface
    try:
        surface = await asurface(m)
    except ViewBeingMade as exc:
        raise HTTPException(503, BEING_MADE.format(n=n)) from exc
    except ViewNotMade as exc:
        raise HTTPException(404, NOT_MADE.format(n=n, why=str(exc))) from exc
    except MemoryError as exc:
        raise HTTPException(503, TOO_BIG.format(n=n)) from exc
    except Exception as exc:  # noqa: BLE001 - the store is a dependency, never the caller's fault
        logger.warning("workspace surface unreadable for %s: %s", m.label, type(exc).__name__)
        raise HTTPException(503, STORE_DOWN) from exc
    if not surface:
        raise HTTPException(404, NO_MESH.format(n=n))
    return surface


@router.get("/parts/{sid}/builds/{n}/surface")
async def build_surface(n: int, part=Depends(part_session)):
    """Today's viewer payload of the build's job, plus the size-type measures it was measured with and `regions`."""
    from meshpipeline.render.surface_extras import with_regions
    sid = _sid_of(part)
    m = await _mesh_of(sid, n)
    surface = await _surface_of(m, n)
    out = {"job_id": m.job_id, "build": int(n),
           **{k: v for k, v in surface.items() if k != "place_index"}}   # the place index is the chat's own
    up = await _up_axis(sid)
    if up:
        out["up_axis"] = up
    return with_regions(out)


async def _up_axis(sid: str) -> str | None:
    """Which way is up for the part, as today's /surface says it (the geometry check's). None when not known."""
    try:
        from meshpipeline.application.geometry_check import stored_up_axis
        return await asyncio.to_thread(stored_up_axis, sid)
    except Exception as exc:  # noqa: BLE001 - a view preference never costs the user their mesh
        logger.info("workspace surface: which way is up unavailable (%s)", type(exc).__name__)
        return None


@router.get("/parts/{sid}/builds/{n}/grid-surface")
async def build_grid_surface(n: int, part=Depends(part_session)):
    """The same shape thinned to at most about 300 k faces, every measure carried (worst kept in sight)."""
    from meshpipeline.application.build_mesh import ViewBeingMade, ViewNotMade, astored_grid
    from meshpipeline.render.surface_extras import with_regions
    sid = _sid_of(part)
    m = await _mesh_of(sid, n)
    try:
        grid = await astored_grid(m)
    except ViewBeingMade as exc:
        raise HTTPException(503, BEING_MADE.format(n=n)) from exc
    except ViewNotMade as exc:
        raise HTTPException(404, NOT_MADE.format(n=n, why=str(exc))) from exc
    except MemoryError as exc:
        raise HTTPException(503, TOO_BIG.format(n=n)) from exc
    except Exception as exc:  # noqa: BLE001
        logger.warning("workspace grid unreadable for %s: %s", m.label, type(exc).__name__)
        raise HTTPException(503, STORE_DOWN) from exc
    if not grid:
        raise HTTPException(404, NO_MESH.format(n=n))
    out = {"job_id": m.job_id, "build": int(n), **{k: v for k, v in grid.items() if k != "place_index"}}
    return with_regions(out)


NO_PICTURE = "That comparison picture of build #{n} is not there any more. Ask Opus to compare again."


@router.get("/parts/{sid}/builds/{n}/compare/{name}.png")
async def build_compare_picture(n: int, name: str, part=Depends(part_session)):
    """A comparison's same-camera picture of the build (engineer/ws_tools/checks_compare), as its card links it."""
    from fastapi import Response

    from meshpipeline.application.build_mesh import get_compare_picture
    sid = _sid_of(part)
    m = await _mesh_of(sid, n)
    try:
        png = await asyncio.to_thread(get_compare_picture, m, name)
    except Exception as exc:  # noqa: BLE001
        logger.warning("compare picture unreadable for %s: %s", m.label, type(exc).__name__)
        raise HTTPException(503, STORE_DOWN) from exc
    if not png:
        raise HTTPException(404, NO_PICTURE.format(n=n))
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=86400"})


__all__ = ["router"]
