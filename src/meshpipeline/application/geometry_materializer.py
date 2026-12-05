# Responsibility: Put the right geometry bytes, at the right scale, in the workspace a run will execute in.
# Owns: source and interpretation resolution, materialisation, the workspace, and the preparation refusal.
# Boundaries: it materialises what was approved.
# Collaborates with: contracts/geometry_source.py and the object store.
from __future__ import annotations

import logging
import uuid
from pathlib import Path
from typing import NamedTuple

from meshpipeline.contracts.geometry_source import (
    GeometryInterpretationRef,
    GeometrySourceError,
    GeometrySourceRef,
    MaterializedGeometry,
    safe_suffix,
    sha256_of,
)
from meshpipeline.contracts.object_storage import ObjectNotFound, StorageError, get_object_store
from meshpipeline.errors import FailureClass

logger = logging.getLogger(__name__)

# The generated basename every attempt materialises to. The user's filename never becomes a path:
# it arrived from a client and is display-only. Only the sanitised suffix carries over, because
# parser dispatch still keys off it.
_BASENAME = "source"


async def resolve_row_ref(db, ref: GeometrySourceRef) -> GeometrySourceRef:
    import uuid as _uuid

    from meshpipeline.persistence.repositories.geometry_source_repository import (
        GeometrySourceRepository,
    )
    try:
        source_uuid = _uuid.UUID(ref.source_id)
    except (ValueError, AttributeError, TypeError) as exc:
        raise GeometrySourceError("the geometry source id is malformed",
                                  failure_class=FailureClass.INTERNAL) from exc
    row = await GeometrySourceRepository().get_for_owner(db, source_uuid, ref.owner_id)
    if row is None:
        raise GeometrySourceError("the uploaded geometry is not available for this owner",
                                  failure_class=FailureClass.NOT_AUTHORIZED)
    # RETENTION EXPIRY, checked before a single byte is fetched. This is not corruption, not a
    # storage outage and not our bug: the upload simply aged out of its retention window and the
    # bytes were deleted on purpose. Reporting it as DATA_INTEGRITY would tell the user their
    # file was damaged and send an operator hunting a fault that does not exist. The row is still
    # here - checksum, size, filename and timestamps - so the history that referenced it stays
    # readable; only a NEW run needs the file back.
    # The reason states the fact only: user_message_for(USER_INPUT, reason=...) puts it in
    # the middle of the sentence and adds the next step ("upload the file again ...") itself.
    if getattr(row, "purged_at", None) is not None:
        raise GeometrySourceError(
            "this geometry was removed after its retention period, so it is no longer available "
            "to mesh",
            failure_class=FailureClass.USER_INPUT)
    return GeometrySourceRef.from_row(row)


def materialize(ref: GeometrySourceRef, interpretation: GeometryInterpretationRef, *,
                workspace, row_ref: GeometrySourceRef | None = None,
                job_id: str = "", ecxml_form: str = "fused", air_region: bool = False) -> MaterializedGeometry:
    if row_ref is not None:
        drift = ref.disagreements_with(row_ref)
        if drift:
            raise GeometrySourceError(
                "the approved geometry no longer matches the stored source record "
                f"(differs on: {', '.join(drift)})",
                failure_class=FailureClass.DATA_INTEGRITY)

    ws = Path(workspace)
    ws.mkdir(parents=True, exist_ok=True)
    dest = ws / f"{_BASENAME}{safe_suffix(ref.suffix_hint)}"

    store = get_object_store()
    try:
        if not store.exists(object_key=ref.object_key):
            raise GeometrySourceError("the uploaded geometry is no longer in storage",
                                      failure_class=FailureClass.DATA_INTEGRITY)
        store.download_file(object_key=ref.object_key, destination=dest)
    except ObjectNotFound as exc:
        raise GeometrySourceError("the uploaded geometry is no longer in storage",
                                  failure_class=FailureClass.DATA_INTEGRITY) from exc
    except StorageError as exc:
        # A provider message can name buckets, endpoints and credential-adjacent detail. Log it;
        # hand the caller a sentence that says what happened and nothing about where.
        logger.warning("geometry materialize: retrieval failed - job_id=%s: %s", job_id, exc)
        raise GeometrySourceError("the uploaded geometry could not be retrieved",
                                  failure_class=FailureClass.DEPENDENCY_DOWN) from exc

    digest, size = sha256_of(dest)
    if size != int(ref.size_bytes) or digest != ref.sha256:
        dest.unlink(missing_ok=True)
        logger.error("geometry materialize: INTEGRITY FAILURE - job_id=%s expected %d bytes/%s, "
                     "got %d bytes/%s", job_id, ref.size_bytes, ref.sha256[:12], size, digest[:12])
        raise GeometrySourceError(
            "the retrieved geometry does not match the approved upload",
            failure_class=FailureClass.DATA_INTEGRITY)
    logger.info("geometry materialize: verified %d bytes - job_id=%s", size, job_id)
    canonical = canonical_path(dest, job_id=job_id, ecxml_form=ecxml_form)
    if air_region:
        canonical = air_body_path(canonical, job_id=job_id)
    return MaterializedGeometry(ref=ref, interpretation=interpretation, local_path=canonical)


def air_body_path(canonical: Path, *, job_id: str = "") -> Path:
    """AIR-tmp4: the part inside a file the user kept as the air round it (cad/air_region.extract_body) - the same
    measured reading the check made, on the same verified bytes - written beside it in the file's own unit, so every
    engine stages the part and never the enclosure. A file the reading does not find so is meshed as uploaded."""
    if canonical.suffix.lower() not in (".step", ".stp", ".iges", ".igs"):
        return canonical
    from meshpipeline.cad.air_region import extract_body
    rec = extract_body(canonical, canonical.with_name(f"{_BASENAME}.body.step"))
    if rec.get("found") and rec.get("path"):
        reading = rec.get("reading")
        logger.info("geometry materialize: the part inside the air region is meshed (%s) - job_id=%s",
                    getattr(reading, "kind", ""), job_id)
        return Path(rec["path"])
    logger.warning("geometry materialize: the air region was kept but no part was found in it (%s) - job_id=%s",
                   rec.get("words"), job_id)
    return canonical


# #
# THE INTAKE'S COPY of a session's upload. The intake measures the file the user sent (the engine
# ranking, what kind of file it is, the parts it names), and it used to read it "where the upload
# route staged it" - JOBS_DIR/<session>/. The upload route deletes that staging file the moment
# the object is stored, a direct (large) upload never stages there, and a hosted API runs as many
# instances with no shared disk. So the intake read nothing on every real upload: no measured
# engine recommendation, no part names for the per-part checks, a faceted STEP taken for CAD.
# The bytes are fetched back from the session's own stored source, verified against its digest,
# and kept beside the session for later turns, within a size bound and a total bound: a hosted
# API's disk is memory.
# #

#: The largest upload the intake fetches back to measure. Bigger files are measured on the worker.
INTAKE_COPY_MAX_BYTES = 256 * 1024 * 1024
#: The most the intake's copies may hold on this host at once; the least recently used go first.
INTAKE_COPY_TOTAL_BYTES = 1024 * 1024 * 1024
_INTAKE_COPY_BASENAME = "intake_copy"


def _staged_beside(root: Path) -> Path | None:
    from meshpipeline.contracts.intake_formats import format_for_suffix
    try:
        staged = sorted(p for p in root.iterdir()
                        if p.is_file() and format_for_suffix(p.suffix.lower()))
    except OSError:
        return None
    return staged[0] if staged else None


def _evict_intake_copies(jobs_dir: Path, keep: Path, incoming: int) -> None:
    copies = []
    for p in jobs_dir.glob(f"*/{_INTAKE_COPY_BASENAME}.*"):
        try:
            st = p.stat()
        except OSError:
            continue
        if p != keep:
            copies.append((st.st_mtime, st.st_size, p))
    total = sum(size for _t, size, _p in copies) + incoming
    for _t, size, p in sorted(copies):
        if total <= INTAKE_COPY_TOTAL_BYTES:
            break
        p.unlink(missing_ok=True)
        total -= size


def session_upload_path(session_id: str, ref: GeometrySourceRef | None) -> str:
    """The session's upload as a local file the intake can read, or '' when there is none.

    The file staged beside the session when there is one; else the session's stored source,
    fetched back once and verified. Never raises: no file simply leaves the intake to answer
    from the names it has, as before."""
    import meshpipeline.settings.runtime as rtcfg
    if not session_id:
        return ""
    jobs_dir = Path(rtcfg.JOBS_DIR)
    root = jobs_dir / str(session_id)
    staged = _staged_beside(root) if root.is_dir() else None
    if staged is not None:
        return str(staged)
    if ref is None or int(getattr(ref, "size_bytes", 0) or 0) > INTAKE_COPY_MAX_BYTES:
        return ""
    dest = root / f"{_INTAKE_COPY_BASENAME}{safe_suffix(ref.suffix_hint)}"
    part = dest.with_name(dest.name + ".part")
    try:
        root.mkdir(parents=True, exist_ok=True)
        _evict_intake_copies(jobs_dir, dest, int(ref.size_bytes))
        get_object_store().download_file(object_key=ref.object_key, destination=part)
        digest, size = sha256_of(part)
        if size != int(ref.size_bytes) or digest != ref.sha256:
            logger.warning("intake copy: the stored bytes do not match the source record - "
                           "session_id=%s", session_id)
            part.unlink(missing_ok=True)
            return ""
        part.replace(dest)
    except Exception as exc:  # noqa: BLE001 - no copy leaves the intake answering from names
        logger.info("intake copy: the upload could not be fetched (%s) - session_id=%s",
                    type(exc).__name__, session_id)
        part.unlink(missing_ok=True)
        return ""
    return str(dest)


def ecxml_form_for(engine: str) -> str:
    """How an ECXML upload is made canonical for `engine`: "placed" (the parts where the file puts
    them, nothing joined) for an engine that reads the ECXML itself (EngineSpec.reads_source_formats:
    the snap-grid mesher), "fused" (one STEP of conformal solids) for every other. Joining
    thousands of parts the run will never read is the cost the placed form exists to avoid."""
    try:
        from meshpipeline.engines.registry import get_spec

        return "placed" if "ecxml" in get_spec(engine).reads_source_formats else "fused"
    except Exception:  # noqa: BLE001 - an unknown engine is refused later, by engine selection
        return "fused"


def canonical_path(verified: Path, *, job_id: str = "", ecxml_form: str = "fused") -> Path:
    """The verified upload in its canonical form (cad/ingest): the bytes themselves for STEP,
    IGES, VTP and a well-formed STL - so every engine reads exactly what it read before - and a
    STEP or STL converted beside them for every other accepted format. Everything downstream
    reads this path, so a format is supported everywhere the moment it converts."""
    from meshpipeline.cad.ingest import IngestError, canonicalise

    try:
        canonical = canonicalise(verified, verified.parent, stem=_BASENAME,
                                 ecxml_form=ecxml_form)
    except IngestError as exc:
        # the file was accepted for its name and its first bytes; what is inside cannot be read
        logger.warning("geometry materialize: not readable as geometry - job_id=%s: %s", job_id, exc)
        raise GeometrySourceError(str(exc), failure_class=FailureClass.USER_INPUT) from exc
    if canonical.converted:
        logger.info("geometry materialize: %s converted to %s (%s) - job_id=%s",
                    canonical.source_format, canonical.path.name, canonical.kind.value, job_id)
    return canonical.path


async def resolve_row_interpretation(db, snapshot: GeometryInterpretationRef,
                                     owner_id: str) -> GeometryInterpretationRef:
    import uuid as _uuid

    from meshpipeline.persistence.repositories.geometry_interpretation_repository import (
        GeometryInterpretationRepository,
    )
    try:
        interpretation_id = _uuid.UUID(snapshot.interpretation_id)
    except (TypeError, ValueError) as exc:
        raise GeometrySourceError("the approved geometry interpretation id is malformed",
                                  failure_class=FailureClass.INTERNAL) from exc
    row = await GeometryInterpretationRepository().get_for_owner(db, interpretation_id, owner_id)
    if row is None:
        # Absent and foreign are the same answer here, because the lookup is tenant-scoped.
        raise GeometrySourceError(
            "the approved geometry interpretation is no longer available",
            failure_class=FailureClass.DATA_INTEGRITY)
    row_ref = GeometryInterpretationRef.from_domain(row)
    drift = snapshot.disagreements_with(row_ref)
    if drift:
        raise GeometrySourceError(
            "the approved geometry interpretation no longer matches the stored record "
            f"(differs on: {', '.join(drift)})",
            failure_class=FailureClass.DATA_INTEGRITY)
    return row_ref


async def materialize_for_job(db, ref: GeometrySourceRef,
                              interpretation: GeometryInterpretationRef, *, workspace,
                              job_id: str = "", ecxml_form: str = "fused",
                              air_region: bool = False) -> MaterializedGeometry:
    row_ref = await resolve_row_ref(db, ref)
    verified = await resolve_row_interpretation(db, interpretation, ref.owner_id)
    # BOTH halves are individually valid and owned by this tenant at this point - and that is not
    # enough. An interpretation records the scale of ONE source; pairing it with different bytes
    # meshes this file at another file's size, and every check above still passes because nothing
    # asks whether the two describe the same thing. A tenant with two uploads is one payload edit
    # away from it, so the pairing is verified rather than assumed.
    if verified.geometry_source_id != ref.source_id:
        raise GeometrySourceError(
            "the approved geometry interpretation belongs to a different geometry source, so it "
            "does not describe the size of these bytes",
            failure_class=FailureClass.DATA_INTEGRITY)
    return materialize(ref, verified, workspace=workspace, row_ref=row_ref, job_id=job_id,
                       ecxml_form=ecxml_form, air_region=air_region)


async def source_ref_for_session(db, session, owner_id: str) -> GeometrySourceRef | None:
    from meshpipeline.persistence.repositories.geometry_source_repository import (
        GeometrySourceRepository,
    )
    source_id = getattr(session, "geometry_source_id", None)
    if not source_id:
        return None
    row = await GeometrySourceRepository().get_for_owner(db, source_id, owner_id)
    if row is None:
        raise GeometrySourceError("the uploaded geometry is not available for this owner",
                                  failure_class=FailureClass.NOT_AUTHORIZED)
    return GeometrySourceRef.from_row(row)


async def interpretation_ref_for_session(db, session, owner_id: str):
    from meshpipeline.contracts.geometry_source import GeometryInterpretationRef
    from meshpipeline.persistence.repositories.geometry_interpretation_repository import (
        GeometryInterpretationRepository,
    )
    interpretation_id = getattr(session, "geometry_interpretation_id", None)
    if not interpretation_id:
        return None
    domain = await GeometryInterpretationRepository().get_for_owner(db, interpretation_id, owner_id)
    if domain is None:
        raise GeometrySourceError("the geometry's confirmed unit is not available for this owner",
                                  failure_class=FailureClass.NOT_AUTHORIZED)
    return GeometryInterpretationRef.from_domain(domain)


def execution_workspace(job_id: str):
    import meshpipeline.settings.runtime as rtcfg
    return Path(rtcfg.WORKSPACE_BASE) / str(job_id) / "geometry"


async def prepare_execution_geometry(ref: GeometrySourceRef | None,
                                     interpretation: GeometryInterpretationRef | None = None,
                                     *, job_id: str, engine: str = "", air_region: bool = False):
    if ref is None:
        return None
    if interpretation is None:
        # Bytes whose physical scale is unknown cannot be meshed: the run would have to assume
        # one, which is exactly the silent failure this contract removes.
        raise GeometrySourceError(
            "this geometry has no confirmed unit, so its physical size is unknown",
            failure_class=FailureClass.USER_INPUT)
    from meshpipeline.persistence.session import get_db
    async with get_db() as db:
        return await materialize_for_job(db, ref, interpretation,
                                         workspace=execution_workspace(job_id), job_id=job_id,
                                         ecxml_form=ecxml_form_for(engine), air_region=air_region)


# #
# EXECUTION PREPARATION - resolve the checkpoint disposition and materialize the geometry.
# Extracted from application/pipeline_run._run_async. Two failures with one shape lived inline as
# ~49 lines: a checkpoint that cannot be read, and geometry that cannot be materialized. Both are
# terminal BEFORE execution, and both surface as a classified GeometrySourceError.
# WHOSE FAULT IT IS comes from the raise site, which is the only place that knows: a tenant miss is
# a refusal, a snapshot/row disagreement or a bad checksum is our data integrity, an unreachable
# store is infrastructure, a malformed snapshot is our own reconstruction defect. Defaulting to
# INTERNAL keeps an unclassified raise from being reported as the user's mistake.
# #


class ExecutionPreparation(NamedTuple):

    materialized: MaterializedGeometry | None
    refusal: dict | None
    #: The checkpoint disposition this preparation read. The graph-input step needs it to decide
    #: between a fresh state, a resume from the durable position, and a completed-thread replay.
    disposition: str = ""

    @property
    def prepared(self) -> bool:
        return self.refusal is None


async def prepare_for_execution(session_factory, *, job_id: str, geometry_source,
                                geometry_interpretation, classify_checkpoint,
                                checkpoint_thread: str, job_repo, jlog,
                                publish, engine: str = "", air_region: bool = False) -> ExecutionPreparation:
    from meshpipeline.errors import (
        FailureClass,
        record_dead_letter,
        user_message_for,
    )

    try:
        disposition = await classify_checkpoint(checkpoint_thread)
        jlog.info("Checkpoint disposition for job %s: %s", job_id, disposition)
        materialized = None
        if disposition != "complete":
            # AIR-tmp4: the part inside an air region only when the user kept that reading (the seam as before else)
            extra = {"air_region": True} if air_region else {}
            materialized = await prepare_execution_geometry(
                geometry_source, geometry_interpretation, job_id=job_id, engine=engine, **extra)
        return ExecutionPreparation(materialized, None, disposition)
    except GeometrySourceError as exc:
        jlog.error("Execution preparation REJECT - %s (job_id=%s)", exc, job_id)
        fc = getattr(exc, "failure_class", None) or FailureClass.INTERNAL
        dep = getattr(exc, "dependency", "geometry_source")
        # DURABLE refusal: the job row is transitioned to failed with the classified reason. A
        # refusal that only returned a dict left the row `running`, so a resumed run that could
        # not verify its approved bytes reported failure to the caller while the durable record
        # still claimed it was in flight.
        await _fail_job_row(session_factory, job_id, fc, job_repo=job_repo, jlog=jlog)
        record_dead_letter(job_id, fc, dep, str(exc))
        try:
            # The raise site's own sentence rides along as the reason. user_message_for folds it
            # in for the DOMAIN classes only (an expired upload, a missing unit) and ignores it
            # for every system class, so a storage error can never carry a bucket name here.
            publish(user_message_for(fc, reason=str(exc)))
        except Exception:                          # noqa: BLE001
            pass
        reason = "geometry_unavailable" if dep == "geometry_source" else "checkpoint_unreadable"
        return ExecutionPreparation(
            None, {"job_id": job_id, "status": "failed", "reason": reason}, "")


async def _fail_job_row(session_factory, job_id: str, failure_class, *, job_repo, jlog) -> None:
    from meshpipeline.errors import failed_reason_for
    from meshpipeline.persistence.job_state import TransitionResult
    from meshpipeline.persistence.models import FailedReason, JobStatus

    try:
        async with session_factory() as db:
            applied = await job_repo.transition(db, uuid.UUID(job_id), JobStatus.failed)
            if applied == TransitionResult.applied:
                row = await job_repo.get_internal(db, uuid.UUID(job_id))
                if row:
                    try:
                        row.failed_reason = FailedReason(failed_reason_for(failure_class))
                    except (ValueError, AttributeError):
                        row.failed_reason = FailedReason.unhandled
            await db.commit()
    except Exception as exc:                       # noqa: BLE001 - the refusal must still stand
        jlog.warning("execution preparation: could not mark job failed: %s", exc)
