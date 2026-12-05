# Responsibility: Serve the job operations the API exposes: read a job, terminalize it, seed a dispute.
# Owns: the job read model and dispute seeding; post_terminal owns what a finished run records.
# Boundaries: it coordinates persistence and storage for the API; it runs no pipeline.
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

import meshpipeline.settings.providers as provcfg
import meshpipeline.settings.runtime as rtcfg
from meshpipeline.contracts.pipeline_state import PipelineState
from meshpipeline.errors import SystemFailure as _SystemFailure
from meshpipeline.persistence.repositories.artifact_repository import ArtifactRepository
from meshpipeline.persistence.repositories.job_repository import JobRepository
from meshpipeline.settings import plans

logger = logging.getLogger(__name__)

job_repo      = JobRepository()
artifact_repo = ArtifactRepository()

#: storage key -> (signed url, monotonic time until which it may be handed out again)
_signed_url_cache: OrderedDict[str, tuple[str, float]] = OrderedDict()
_SIGNED_URL_CACHE_MAX = 2048 #: bound the per-process cache

# HOW LONG A DOWNLOAD LINK LIVES. A signed URL is checked when a request STARTS, and again on every
# resumed request: a browser that loses the connection half-way through a 900 MB FEA deck resumes
# with a Range request on the SAME url. A flat 15 minutes was shorter than the download itself on a
# slow line, so the resume came back 403. The life therefore scales with the file: long enough to
# fetch it at a slow connection's speed, never shorter than the configured floor
# (MINIO_SIGNED_URL_TTL) and never longer than the ceiling. A small file keeps the short life.
#: the slow connection a link must survive: 1 Mbit/s, in bytes per second
DOWNLOAD_LINK_SLOW_BYTES_PER_S = 125_000
#: no link outlives this, however large the file
DOWNLOAD_LINK_MAX_TTL_S = 12 * 3600


def download_link_ttl(size_bytes: int | None) -> int:
    """Seconds a download link for a file of `size_bytes` stays valid.

    MINIO_SIGNED_URL_TTL for a small file and for an unknown size; for a large one, the time it
    takes at DOWNLOAD_LINK_SLOW_BYTES_PER_S (a 900 MB deck: 2 h), capped at DOWNLOAD_LINK_MAX_TTL_S.
    """
    floor = max(1, int(provcfg.MINIO_SIGNED_URL_TTL))
    try:
        size = max(0, int(size_bytes or 0))
    except (TypeError, ValueError):
        size = 0
    needed = -(-size // DOWNLOAD_LINK_SLOW_BYTES_PER_S)   # ceiling division
    return int(min(max(floor, needed), max(floor, DOWNLOAD_LINK_MAX_TTL_S)))


def download_name(storage_key: str) -> str:
    """The file name a browser saves a download under: the stored object's own name."""
    return str(storage_key or "").rstrip("/").rsplit("/", 1)[-1] or "download"


def final_attempt_workspace(job_id: str):
    from pathlib import Path
    root = Path(rtcfg.WORKSPACE_BASE) / str(job_id)
    if not root.is_dir():
        return None

    def _trailing_int(name: str, default: int = -1) -> int:
        tail = name.rsplit("_", 1)[-1]
        return int(tail) if tail.isdigit() else default

    def _rank(d):
        return (_trailing_int(d.parent.name), _trailing_int(d.name))

    cands = [d for d in root.glob("generation_*/attempt_*")
             if (d / "mesh_manifest.json").exists()]
    return sorted(cands, key=_rank)[-1] if cands else None


class JobService:

    async def check_quotas(self, db: AsyncSession, owner_id: str, *, plan: str = "") -> None:
        # Serialize the count-then-create per owner. Without this, two
        # concurrent submissions both pass the count and exceed the quota (the
        # count and the subsequent job/session insert happen in this same
        # transaction in every caller). A transaction-scoped Postgres advisory
        # lock keyed on the owner forces concurrent submitters to queue, so the
        # second one sees the first one's row. No-op on non-Postgres (tests).
        try:
            if db.bind and db.bind.dialect.name == "postgresql":
                from sqlalchemy import text
                await db.execute(
                    text("SELECT pg_advisory_xact_lock(hashtext(:o))"),
                    {"o": owner_id or ""},
                )
        except Exception as _exc:
            logger.warning("check_quotas: advisory lock unavailable (%s) - proceeding", _exc)

        # The plan is the caller's, carried from the credential that proved them. Absent - which is
        # every caller today - settings/plans.py answers with this deployment's configured values,
        # so the numbers enforced here are exactly the ones enforced before plans existed. Read
        # INSIDE the lock, so a limit change cannot land between the count and the decision.
        limits = plans.limits_for(plan)

        user_active = await job_repo.count_active_for_owner(db, owner_id)
        if user_active >= limits.max_jobs_per_owner:
            raise ValueError(
                f"You already have {user_active} active job(s). "
                f"Wait for one to complete before submitting a new one "
                f"(limit: {limits.max_jobs_per_owner} per user)."
            )
        total_active = await job_repo.count_total_active(db)
        if total_active >= limits.max_concurrent_jobs:
            raise ValueError(
                f"The system is at capacity ({total_active} active jobs). "
                f"Please try again in a few minutes."
            )

    async def create_session(self, db: AsyncSession, owner_id: str, *,
                             organization_id: str = "") -> uuid.UUID:
        from meshpipeline.persistence.repositories.session_repository import SessionRepository
        session_repo = SessionRepository()
        session = await session_repo.create(db, owner_id, organization_id=organization_id)
        await db.flush()
        return session.id

    async def get_job(self, db: AsyncSession, job_id: uuid.UUID, owner_id: str, *,
                      organization_id: str = ""):
        # Scoped in SQL: a foreign job id and a missing one are indistinguishable here, and no
        # other tenant's row is ever materialised inside this service.
        job = await job_repo.get_for_owner(db, job_id, owner_id, organization_id=organization_id)
        if not job:
            return None
        return job

    async def list_runs(self, db: AsyncSession, owner_id: str, *,
                        organization_id: str = "", limit: int = 25,
                        before: tuple[datetime, uuid.UUID] | None = None
                        ) -> list[tuple]:
        """One page of this tenant's runs, newest first, each with its session's task label.

        A pass-through by design. The query - the tenant predicate, the (created_at, id) sort and
        its matching keyset predicate, and the OUTER join that carries the label - belongs to
        `JobRepository.list_for_owner` and is written out there. What this method adds is the
        SEAM: `GET /api/v1/simulation` is transport over this service, exactly as
        `GET /api/v1/simulation/{job_id}` is transport over `get_job`, so no route has to reach
        for a repository to render a list.
        """
        return await job_repo.list_for_owner(db, owner_id, organization_id=organization_id,
                                             limit=limit, before=before)

    async def list_conversations(self, db: AsyncSession, owner_id: str, *,
                                 organization_id: str = "", limit: int = 25,
                                 before: tuple[datetime, uuid.UUID] | None = None
                                 ) -> list:
        """One page of this tenant's conversations, newest first.

        The session repository is constructed here rather than held at module scope, the same way
        `create_session` above does it: this service's durable collaborator is the JOB repository,
        and a conversation is something it reads on the API's behalf, not something it owns.
        """
        from meshpipeline.persistence.repositories.session_repository import SessionRepository
        session_repo = SessionRepository()
        return await session_repo.list_for_owner(db, owner_id, organization_id=organization_id,
                                                 limit=limit, before=before)


    async def signed_url(self, storage_key: str, size_bytes: int | None = None) -> str:
        """A download link for one stored artifact, as the job read lists it.

        Reused from the per-process cache only while at least HALF its life remains: a job read
        is polled, and the link it hands out must still have most of its life ahead of it when
        the user gets round to clicking (the old cache served a link with one minute left). A
        click does not rely on this link: it asks `fresh_download_link` for a new one.
        """
        now = time.monotonic()
        cached_url, reuse_until = _signed_url_cache.get(storage_key, ("", 0.0))
        if cached_url and now < reuse_until:
            return cached_url

        ttl_s = download_link_ttl(size_bytes)
        url = await self._sign(storage_key, ttl_s)
        _signed_url_cache[storage_key] = (url, now + ttl_s / 2)
        _signed_url_cache.move_to_end(storage_key)
        while len(_signed_url_cache) > _SIGNED_URL_CACHE_MAX:
            _signed_url_cache.popitem(last=False)  # evict oldest
        return url

    async def fresh_download_link(self, storage_key: str, size_bytes: int | None = None
                                  ) -> tuple[str, int]:
        """A NEWLY signed link and its life in seconds: what a Download click is handed.

        Never cached, so the link's whole life lies ahead of the download. The life scales with
        the file (`download_link_ttl`); a row whose size was never recorded is measured in the
        store, so a large file is not given a small file's life.
        """
        if not size_bytes:
            size_bytes = await self._stored_size(storage_key)
        ttl_s = download_link_ttl(size_bytes)
        return await self._sign(storage_key, ttl_s), ttl_s

    @staticmethod
    async def _sign(storage_key: str, ttl_s: int) -> str:
        from meshpipeline.contracts.object_storage import get_object_store
        store = get_object_store()
        # Signed as an ATTACHMENT under the object's own name, so the browser saves it rather than
        # rendering it (a text report or a .vtk would otherwise open in the tab), and so the
        # console can tell a refused link - which renders an error page - from a download.
        return await asyncio.to_thread(
            lambda: store.create_download_url(object_key=storage_key,
                                              expires_in=timedelta(seconds=ttl_s),
                                              download_name=download_name(storage_key)))

    @staticmethod
    async def _stored_size(storage_key: str) -> int:
        from meshpipeline.contracts.object_storage import get_object_store
        try:
            stored = await asyncio.to_thread(
                lambda: get_object_store().stat_object(object_key=storage_key))
            return int(stored.size_bytes or 0)
        except Exception as exc:  # noqa: BLE001 - an unmeasured file still gets a link
            logger.warning("download link: could not measure %s (%s)", storage_key, exc)
            return 0


# #
# DISPUTE SEEDING - start a dispute run from the mesh the user actually flagged.
# This resolves the PARENT run's final attempt, reads its manifest and seeds the dispute run's
# state from it. It lives beside `final_attempt_workspace`, the parent-resolution it depends on.
# Nothing is COPIED or staged: `openfoam_workspace` is pointed at the parent's final attempt
# directory and two files are read from it. So there is no partial-copy state to clean up, and a
# failure raises before any state key is written, which is the property the tests below pin.
# WHY THE PARENT'S ENGINE WINS: a dispute rebuild must use the mesher the delivered mesh came from.
# The user-selected pin is applied BEFORE this, so this overwrite is deliberate and ordered.
# #


@dataclass(frozen=True)
class DisputeSeed:

    parent_job_id: str
    parent_workspace: Path
    parent_manifest: dict
    parent_engine: str
    flags: int

    def apply_to(self, state: PipelineState) -> None:
        from meshpipeline.engines.registry import resolve_engine_params

        state["openfoam_workspace"] = str(self.parent_workspace)
        state["mesh_manifest"] = self.parent_manifest
        state["engine"] = self.parent_engine
        state["executor_success"] = True
        state["engine_params"] = resolve_engine_params(
            self.parent_engine, self.parent_manifest.get("engine_params") or {})
        state["flow_topology"] = str(
            self.parent_manifest.get("flow_topology") or "").strip().lower()
        if not state.get("request_txt"):
            request = self.parent_workspace / "request.txt"
            if request.exists():
                state["request_txt"] = request.read_text(errors="replace")


#: What the person is told when the mesh they asked about is no longer kept anywhere (VER-17).
DISPUTE_MESH_GONE = ("I can't look at that mesh again: it is no longer kept, so there is nothing to check. "
                     "Tell me what you want changed there (for example \"finer here\" or \"2 mm on this hole\") "
                     "and send it, and I'll start a new run with it.")


class DisputeMaterialGone(_SystemFailure):
    """The mesh a second look was asked on is on no disk and not in the object store: a told outcome."""

    user_message = DISPUTE_MESH_GONE


def _restore_parent(parent_id: str, *, jlog):
    """The parent's delivered attempt on this machine, brought back from its review seed when this worker
    never had it (VER-17). None when there is no seed; a store that cannot be reached is ours, said so."""
    from meshpipeline.application import review_seed
    from meshpipeline.contracts.object_storage import StorageError, get_object_store
    from meshpipeline.errors import classify_exception

    try:
        store = get_object_store()
    except StorageError as exc:
        jlog.warning("dispute of job %s: no object store to restore the mesh from (%s)", parent_id, exc)
        return None
    try:
        return review_seed.restore(parent_id, store=store, jlog=jlog)
    except Exception as exc:  # noqa: BLE001 - classified: an outage is retryable, a bad seed is ours
        raise classify_exception(exc, "dispute_workspace") from exc


def resolve_dispute_seed(user_dispute: Mapping, *, jlog) -> DisputeSeed:
    from meshpipeline.errors import FailureClass, SystemFailure

    # DEFENCE IN DEPTH. The wire schema refuses accept-with-flags, but a payload committed before
    # that rule, or one constructed by hand, reaches the graph through dispatch_payload rather than
    # through the schema. Entering the review graph with both would compose the human-flag axis and
    # promise a rebuild that accept mode never performs, so it is refused here too - classified,
    # not silently repaired, because neither dropping the flags nor forcing a rebuild is what the
    # engineer asked for.
    if str(user_dispute.get("mode", "")) == "accept" and (user_dispute.get("flags") or []):
        raise SystemFailure(
            "dispute_mode", FailureClass.INTERNAL,
            "dispute payload carries mode=accept with flagged regions; accept never rebuilds, "
            "so the two cannot be honoured together")

    parent_id = str(user_dispute.get("of_job_id", "")).strip()
    workspace = final_attempt_workspace(parent_id) if parent_id else None
    if workspace is None:
        # Not on this machine and not restored from the object store (seed_dispute_run tries that
        # first): the mesh is gone. Told, never "something went wrong on our side" (VER-17).
        raise DisputeMaterialGone(
            "dispute_workspace", FailureClass.USER_INPUT,
            f"dispute of job {parent_id}: no reviewable workspace found "
            f"(purged or never delivered)")
    try:
        manifest = json.loads((workspace / "mesh_manifest.json").read_text())
    except Exception as exc:
        raise SystemFailure(
            "dispute_workspace", FailureClass.INTERNAL,
            f"dispute of job {parent_id}: manifest unreadable: {exc}") from exc
    engine = str(manifest.get("mesh_mode", "") or "")
    if not manifest.get("engine_params"):
        jlog.warning("dispute parent manifest has no engine_params - rebuild uses %s spec defaults",
                     engine)
    return DisputeSeed(parent_id, workspace, manifest, engine,
                       len(user_dispute.get("flags", []) or []))


def capture_dispute_context(job_id: str, seed: DisputeSeed, user_dispute: Mapping, *, jlog) -> None:
    try:
        from meshpipeline.capture.logger import TrainingLogger

        TrainingLogger(job_id).log("dispute_context", op_id="dispute-context", payload={
            "of_job_id": seed.parent_job_id,
            "n_flags": seed.flags,
            "comment": str(user_dispute.get("comment", ""))[:2000],
            "parent_engine": seed.parent_engine,
        })
    except Exception as exc:                       # noqa: BLE001 - capture never fails a run
        jlog.warning("dispute_context training event failed: %s", exc)


async def refuse_dispute(session_factory, job_id: str, gone: DisputeMaterialGone, *, job_repo, jlog,
                         publish) -> dict:
    """End a second look whose mesh is kept nowhere (VER-17): the job row failed with the told class, and the
    person told what happened and what to do - as the geometry refusal before it is (geometry_materializer)."""
    from meshpipeline.application.geometry_materializer import _fail_job_row

    jlog.warning("Dispute REJECT - %s (job_id=%s)", gone, job_id)
    await _fail_job_row(session_factory, job_id, gone.failure_class, job_repo=job_repo, jlog=jlog)
    try:
        publish(gone.user_message)
    except Exception:  # noqa: BLE001 - the refusal stands whether or not the line went out
        pass
    return {"job_id": job_id, "status": "failed", "reason": "dispute_mesh_gone"}


async def parent_simplify_lineage(session_factory, parent_id: str, *, jlog) -> dict:
    """The disputed job's simplification, from its terminal record (final_result `simplify_lineage`): what it removed on
    purpose and the estimated change, so a re-review never takes a filled hole for a lost one. {} when it was not
    simplified or cannot be read - the re-review then goes on without the note, never fails for it."""
    import uuid

    try:
        parent = uuid.UUID(str(parent_id).strip())
    except ValueError:
        return {}  # no job named: nothing to read, and nothing to warn about
    try:
        async with session_factory() as db:
            record = await job_repo.get_final_result(db, parent)
    except Exception as exc:  # noqa: BLE001 - a missing note is a weaker brief, not a failed run
        jlog.warning("dispute of job %s: its simplification could not be read (%s)", parent_id, type(exc).__name__)
        return {}
    lineage = (record or {}).get("simplify_lineage") if isinstance(record, Mapping) else None
    # its own simplification, or (a dispute that delivered the mesh it was asked about again) the one it inherited
    if not isinstance(lineage, Mapping) or not (lineage.get("meshed") or lineage.get("repaired_after")
                                                or lineage.get("inherited_from")):
        return {}
    # a malformed record (features that are no list) is read as none: a missing note, never a dispute that cannot start
    feats = lineage.get("features")
    out = {"features": [str(f) for f in feats] if isinstance(feats, (list, tuple)) else [],
           "estimated_change": lineage.get("estimated_change")}
    # ...and which geometry it replaced and the simplified bytes, so a dispute that delivers that mesh again can name
    # them in its own delivery manifest
    for key in ("original", "simplified", "upload"):
        if isinstance(lineage.get(key), Mapping) and lineage.get(key):
            out[key] = dict(lineage[key])
    if lineage.get("inherited_from"):
        out["inherited_from"] = str(lineage["inherited_from"])
    return out


async def seed_dispute_run(state: PipelineState, user_dispute: Mapping, *,
                           job_id: str, jlog,
                           publish: Callable[[int], Awaitable[None]]) -> DisputeSeed:
    parent_id = str(user_dispute.get("of_job_id", "")).strip()
    if parent_id and final_attempt_workspace(parent_id) is None:
        # ANOTHER WORKER delivered it (the pool has several; a big mesh is sent home to whichever
        # collected it, RUN-10): the delivery kept a seed of it in the object store (VER-17)
        await asyncio.to_thread(_restore_parent, parent_id, jlog=jlog)
    seed = resolve_dispute_seed(user_dispute, jlog=jlog)
    capture_dispute_context(job_id, seed, user_dispute, jlog=jlog)
    state["user_dispute"] = dict(user_dispute)
    seed.apply_to(state)
    jlog.info("Dispute run: parent=%s workspace=%s engine=%s flags=%d",
              seed.parent_job_id, seed.parent_workspace.name, seed.parent_engine, seed.flags)
    await publish(seed.flags)
    return seed
