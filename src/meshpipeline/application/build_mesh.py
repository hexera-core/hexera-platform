# Responsibility: WHERE A BUILD'S MESH IS (18 Dec, Areen's "Shaft family v1": its 3D view, its Compare grid and its
#   outputs said "could not be loaded"): the one map from a build to its stored mesh, however it was made. A build of the
#   chat runs in a pipeline job, and its mesh lives under the job (jobs/<job>/...). A study or family build is made by a
#   worker Opus with no job at all, and its mesh lives under the study (studies/<study>/b<n>/...). Every per-build read
#   goes through mesh_of, never through build.job_id: the 3D view, the Compare grid, a comparison's pictures, the
#   spreads, the downloads and Opus's own reads.
# Owns: BuildMesh and mesh_of; reading a build's viewer payload and its light grid wherever they are kept; and the
#   remake of a study build's 3D view that was never kept (builds made before 19 Dec). The remake is asked for once, on
#   a worker that has the meshers (the task installed by adapters/pipeline_execution/celery.py), and waited for here.
# Boundaries: reads and asks; it measures and draws nothing (the payload is application/viewer_payload's, the grid
#   render/grid_payload's, the remake application/study_workers.remake_view's). A build with no mesh (building, not
#   delivered, stopped) has none: mesh_of returns None and the caller says why in its own words.
# Collaborates with: application/build_ledger.py (the build), render/grid_payload.py (payloads by place),
#   application/study_workers.py (what a study build keeps), api/v1/workspace/surface.py, api/v1/workspace/builds.py,
#   engineer/ws_tools/checks_compare.py, application/version_service.py.
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

#: the builds that delivered a mesh
WITH_MESH = ("passed", "notes")
#: a study build's viewer payload, beside its other files (studies/<study>/b<n>/), the same shape as a job's
VIEW_FILE = "viewer_data.json"
#: the mark of a remake asked for, holding its time: another ask within REMAKE_AGAIN_S does not ask again
REMAKE_MARK = "viewer_data.asked.json"
REMAKE_AGAIN_S = 15 * 60
#: how long a read waits for a remake before it says to try again (a remake takes a few seconds to a minute)
REMAKE_WAIT_S = 150.0
REMAKE_POLL_S = 2.0


class ViewBeingMade(Exception):
    """A study build's 3D view is being made from its kept mesh and was not ready in time; the caller says so."""


class ViewNotMade(Exception):
    """A study build's 3D view could not be made from its kept mesh; the message is the reason in plain words."""


@dataclass(frozen=True)
class BuildMesh:
    """Where one build's mesh is kept: job_id for a pipeline job's build, study_id for a study's."""
    number: int
    job_id: str = ""
    study_id: str = ""
    status: str = ""

    @property
    def kind(self) -> str:
        return "job" if self.job_id else "study"

    @property
    def prefix(self) -> str:
        """The object-store folder its files are kept in (no trailing slash)."""
        if self.job_id:
            return f"jobs/{self.job_id}"
        return f"studies/{self.study_id}/b{int(self.number)}"

    def key(self, name: str) -> str:
        return f"{self.prefix}/{name}"

    @property
    def label(self) -> str:
        """For logs: the job id, or study:<id>:b<n>."""
        return self.job_id or f"study:{self.study_id}:b{int(self.number)}"


def _get(obj: Any, key: str, default: Any = None) -> Any:
    return obj.get(key, default) if isinstance(obj, Mapping) else getattr(obj, key, default)


def mesh_of(build: Any) -> BuildMesh | None:
    """Where this build's mesh is: under its job when it ran in one, else under its study when a worker delivered it.
    None when it has none to read (still building, not delivered, stopped, or a build of neither kind)."""
    if build is None:
        return None
    n = int(_get(build, "number"))
    status = str(_get(build, "status") or "")
    job = str(_get(build, "job_id") or "")
    if job:
        return BuildMesh(number=n, job_id=job, status=status)
    study = str(_get(build, "study_id") or "")
    if study and status in WITH_MESH:
        return BuildMesh(number=n, study_id=study, status=status)
    return None


async def abuild_mesh(session_id: str, number: int) -> tuple[Any, BuildMesh | None]:
    """(the build, where its mesh is) for build #number of the part; (None, None) when the part has no such build."""
    from meshpipeline.application import build_ledger as L
    b = await L.aget_build(str(session_id), int(number))
    return b, mesh_of(b)


def of_label(ref: str) -> BuildMesh | None:
    """A study build's place back from its label ("study:<id>:b<n>"); None for anything else (a job id)."""
    parts = str(ref or "").split(":")
    if len(parts) != 3 or parts[0] != "study" or not parts[1] or not parts[2][1:].isdigit():
        return None
    return BuildMesh(number=int(parts[2][1:]), study_id=parts[1], status=WITH_MESH[0])


def newest_delivered(builds: list[Any]) -> Any:
    """The part's newest build with a mesh (the highest number delivered), or None."""
    done = [b for b in builds or [] if str(_get(b, "status") or "") in WITH_MESH and _get(b, "number") is not None]
    return max(done, key=lambda b: int(_get(b, "number"))) if done else None


async def adelivered_ref(session_id: str, job_id: str = "") -> str:
    """THE MESH DELIVERED LAST, AS A CHAT LOOKUP NAMES IT (19 Dec): the job id the chat holds - unless the part's newest
    delivered build is a family's or study's (no job), whose label (study:<id>:b<n>) is then given; run_context._read
    and mesh_lookup.delivered_index read either. The job id as it was when the builds cannot be read."""
    from meshpipeline.application import build_ledger as L
    try:
        top = newest_delivered(list(await L.alist_builds(str(session_id)) or []))
    except Exception:  # noqa: BLE001 - the chat's own job stands
        logger.info("build mesh: the builds of %s were not read", session_id, exc_info=True)
        return str(job_id or "")
    m = mesh_of(top)
    if m is not None and not m.job_id:
        return m.label
    return str(job_id or "")


# ===================================================================================================== the store
def _store() -> Any:
    from meshpipeline.contracts.object_storage import get_object_store
    return get_object_store()


def _read_json(key: str) -> dict | None:
    store = _store()
    if not store.exists(object_key=key):
        return None
    got = json.loads(store.get_bytes(object_key=key))
    return got if isinstance(got, dict) else None


# ================================================================================================== the payloads
async def aviewer_payload(m: BuildMesh, *, wait_s: float | None = None) -> dict | None:
    """The build's viewer payload ({engine, surface, quality, ...}), or None when it has none. A study build whose view
    was never kept has it remade (asked for once) and waited for up to `wait_s` seconds; past that, ViewBeingMade.
    Raises on a store that cannot be read (the caller says so)."""
    if m.job_id:
        from meshpipeline.render.grid_payload import viewer_payload
        return await viewer_payload(m.job_id)
    got = await asyncio.to_thread(_read_json, m.key(VIEW_FILE))
    if got is not None:
        _KNOWN.add(m.label)
        return got
    if m.status not in WITH_MESH or not await asyncio.to_thread(ask_remake, m):
        return None
    deadline = time.monotonic() + (REMAKE_WAIT_S if wait_s is None else float(wait_s))
    while True:
        failed = await asyncio.to_thread(_failed, m)
        if failed is not None:
            raise ViewNotMade(failed)
        if time.monotonic() >= deadline:
            raise ViewBeingMade(m.label)
        await asyncio.sleep(REMAKE_POLL_S)
        got = await asyncio.to_thread(_read_json, m.key(VIEW_FILE))
        if got is not None:
            _KNOWN.add(m.label)
            return got


async def asurface(m: BuildMesh, **kw: Any) -> dict | None:
    """The payload's surface, or None."""
    data = await aviewer_payload(m, **kw)
    surface = (data or {}).get("surface") if data else None
    return surface or None


async def astored_grid(m: BuildMesh, *, surface: Mapping | None = None, **kw: Any) -> dict | None:
    """The build's light grid (render/grid_payload), cached beside its payload. None when it has no surface."""
    from meshpipeline.render import grid_payload as G
    if m.job_id:
        return await G.stored_grid(m.job_id, surface=surface)

    async def load() -> Mapping | None:
        return surface if surface is not None else await asurface(m, **kw)
    return await G.stored_grid_at(m.prefix, load, label=m.label)


def put_compare_picture(m: BuildMesh, name: str, png: bytes) -> None:
    """A comparison's picture of the build, kept in its folder (a job's as before)."""
    from meshpipeline.render import grid_payload as G
    if m.job_id:
        G.put_compare_picture(m.job_id, name, png)
    else:
        G.put_compare_picture_at(m.prefix, name, png)


def get_compare_picture(m: BuildMesh, name: str) -> bytes | None:
    from meshpipeline.render import grid_payload as G
    if m.job_id:
        return G.get_compare_picture(m.job_id, name)
    return G.get_compare_picture_at(m.prefix, name)


# ===================================================================================== the remake of an old view
Remaker = Callable[..., Any]
"""remaker(*, study_id, build) -> queues the remake (a worker with the meshers runs study_workers.remake_view)."""

_remaker: Remaker | None = None


def use_remaker(remaker: Remaker | None) -> Remaker | None:
    """Install how a remake is asked for (celery.py: the study_build_view task; tests: a fake). Returns the old one."""
    global _remaker
    old, _remaker = _remaker, remaker
    return old


def has_view(m: BuildMesh) -> bool:
    """The build's view is kept (a job's always answers through its own artifact row)."""
    return bool(m.job_id) or bool(_store().exists(object_key=m.key(VIEW_FILE)))


def _mark(m: BuildMesh) -> dict:
    try:
        return _read_json(m.key(REMAKE_MARK)) or {}
    except Exception:  # noqa: BLE001 - an unreadable mark is no mark
        logger.info("build mesh: the remake mark of %s was not read", m.label, exc_info=True)
        return {}


def _failed(m: BuildMesh) -> str | None:
    """The reason a recent remake of this build's view failed, or None."""
    mark = _mark(m)
    if "failed" in mark and time.time() - float(mark.get("at") or 0) < REMAKE_AGAIN_S:
        return str(mark.get("failed") or "it could not be drawn")
    return None


def ask_remake(m: BuildMesh) -> bool:
    """Ask once for this study build's view to be made from its kept mesh. True when it was asked (now, or within the
    last REMAKE_AGAIN_S); False when nothing can make it (no remaker installed, or a job's build)."""
    if m.job_id or _remaker is None:
        return False
    if time.time() - float(_mark(m).get("at") or 0) < REMAKE_AGAIN_S:
        return True
    from meshpipeline.render.grid_payload import put_json_at
    put_json_at(m.key(REMAKE_MARK), {"at": time.time()})
    _remaker(study_id=m.study_id, build=int(m.number))
    logger.info("build mesh: the 3D view of %s was asked to be made from its kept mesh", m.label)
    return True


#: the study builds seen with their view kept, in this process: a list read checks each one once
_KNOWN: set[str] = set()
#: where a list read's backfill runs, apart from the request (a few store reads per old build)
_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="build-mesh-backfill")


def prefetch(builds: list[Any]) -> int:
    """THE BACKFILL ON READ: every delivered study build in the list whose 3D view was never kept is asked to be made
    now, so it is there by the time it is opened. Never raises; returns how many were asked."""
    asked = 0
    for b in builds or []:
        m = mesh_of(b)
        if m is None or m.job_id or m.label in _KNOWN:
            continue
        try:
            if has_view(m):
                _KNOWN.add(m.label)
            elif ask_remake(m):
                asked += 1
        except Exception:  # noqa: BLE001 - a list read never fails on this
            logger.info("build mesh: the view of %s was not checked", m.label, exc_info=True)
    return asked


def prefetch_soon(builds: list[Any]) -> Future | None:
    """prefetch on the backfill's own threads, when the list holds a study build not yet seen with its view; the
    caller does not wait."""
    todo = [b for b in builds or [] if (m := mesh_of(b)) is not None and not m.job_id and m.label not in _KNOWN]
    return _POOL.submit(prefetch, todo) if todo else None


__all__ = ["REMAKE_WAIT_S", "VIEW_FILE", "WITH_MESH", "BuildMesh", "ViewBeingMade", "ViewNotMade", "abuild_mesh",
           "adelivered_ref", "ask_remake", "astored_grid", "asurface", "aviewer_payload", "get_compare_picture",
           "has_view", "mesh_of", "newest_delivered", "of_label", "prefetch", "prefetch_soon", "put_compare_picture",
           "use_remaker"]
