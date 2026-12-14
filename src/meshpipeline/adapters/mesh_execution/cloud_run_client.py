# Responsibility: Run a mesh job on Cloud Run and bring its workspace back.
# Owns: job dispatch, the configuration check, the returned Operation reference, cancelling a run nobody will collect, and fail-closed archive extraction.
# Boundaries: it moves work and results; whether a submission may happen at all is decided above it.
# Collaborates with: exchange_coordinates.py to name its objects; native_submission.py alone may submit through it.
from __future__ import annotations

import io
import json
import logging
import re
import tarfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import meshpipeline.settings.providers as provcfg
from meshpipeline.adapters.mesh_execution.exchange_coordinates import (
    coordinates_for,
)
from meshpipeline.contracts.mesh_execution import (
    MESH_CONTRACT_ENV,
    MESH_EXCHANGE_VERSION,
    PLATFORM_UPDATING_KEY,
    PLATFORM_UPDATING_TAG,
    RC_INFRASTRUCTURE,
    RC_TIMED_OUT,
    RETURN_BUDGET_ENV,
    RUN_NOT_STARTED_TAG,
    RUN_UNCOLLECTED_TAG,
    SubmissionIndeterminate,
    abandonment_reason,
    submitting_cell_budget,
)
from meshpipeline.sandbox.result_limits import (  # noqa: F401 - re-exported, see below
    FEA_RESULT_ARCHIVE_BYTES_PER_ELEMENT,
    FEA_RESULT_FILE_BYTES_PER_ELEMENT,
    FEA_RESULT_MARGIN,
    FEA_RESULT_MAX_BYTES,
    FEA_RESULT_RAW_BYTES_PER_ELEMENT,
    RESULT_ARCHIVE_BYTES_PER_MEASURED_CELL,
    RESULT_BYTES_PER_CELL,
    RESULT_FILE_BYTES_PER_MEASURED_CELL,
    RESULT_RAW_BYTES_PER_MEASURED_CELL,
    result_extraction_limits,
)
from meshpipeline.settings.env import ConfigurationError

logger = logging.getLogger(__name__)


class CloudRunMeshExecutor:
    # The PROVIDER executor. It no longer satisfies `MeshExecutor` directly: its `run` requires
    # the operation identity, because the exchange must land in a namespace a replacement worker
    # can re-derive. `ClaimingMeshExecutor` is what satisfies the outer port, and it is the only
    # thing that may call this one.

    def run(self, workspace, *, engine: str, timeout: int, operation_key: str) -> dict:
        from meshpipeline.application.mesh_execution_shadow import run_with_shadow_profile
        return run_with_shadow_profile(
            workspace, engine,
            lambda: run_mesh_remote(workspace, engine=engine, timeout=timeout,
                                    operation_key=operation_key))

    def collect(self, workspace, *, engine: str, timeout: int, operation_key: str) -> dict:
        # A PREVIOUS worker's submission was durably accepted. Its exchange objects live under
        # coordinates derived from the same operation key, so the result is read from there
        # rather than a second mesh run being started.
        return collect_mesh_remote(workspace, engine=engine, timeout=timeout,
                                   operation_key=operation_key)

    def finished_mesh_waiting(self, operation_key: str) -> bool:
        # Whether an EARLIER GENERATION's coordinates still hold a mesh worth collecting, so the
        # authority can read it instead of meshing the same payload a second time. See the module
        # function for what it requires and why it can only answer from the exchange.
        return finished_mesh_waiting(operation_key)


def require_cloudrun_config() -> None:
    # WHERE the job runs, WHERE the exchange lives, and WHICH job - the three facts a dispatch
    # cannot proceed without. The credential is deliberately not one of them: _access_token()
    # resolves it through google.auth.default(), which reads a mounted key file under compose and
    # the instance's own identity on a GCE worker, where no key file exists by design. Demanding
    # GOOGLE_APPLICATION_CREDENTIALS here refused every dispatch from the worker fleet - the check
    # failed a configuration the token path would have accepted.
    missing = [name for name, val in (
        ("GCP_PROJECT_ID", provcfg.GCP_PROJECT_ID),
        ("GCP_MESH_BUCKET", provcfg.GCP_MESH_BUCKET),
        ("CLOUDRUN_JOB", provcfg.CLOUDRUN_JOB),
    ) if not val]
    if missing:
        raise ConfigurationError(
            "Cloud Run compute is required for meshing but is not configured - missing: "
            + ", ".join(missing)
        )


def _tar_dir(path: Path) -> bytes:
    # The workspace's CHILDREN, never the directory itself. arcname="." emits a member literally
    # named "." alongside "./case" and friends, and safe_extract._safe_member_path rejects "." as
    # an empty name - so the archive this produced could never be opened by the extractor on the
    # other side. Adding the children yields "case", "case/geom.stl" with no root entry, which is
    # the same content the extractor already expects to see once it has stripped a leading "./".
    #
    # When the workspace DECLARES its submission payload (contracts.mesh_execution's
    # NATIVE_PAYLOAD_FACT), the archive carries exactly the files that declaration resolves to.
    # A retry pass shares its attempt's workspace with the pass before it, whose collected
    # outputs (polyMesh, VTK, feature-edge meshes, logs) live right beside the revised case -
    # tarring every child shipped a built mesh back to the mesher and ballooned the upload past
    # what the transport survives. The same enumerator scopes the claim's payload digest, so
    # what is hashed and what is uploaded stay one set by construction. No declaration means
    # every child, exactly as before.
    from meshpipeline.contracts.mesh_execution import submission_payload_files
    root = Path(path)
    payload = submission_payload_files(root)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        if payload is None:
            from meshpipeline.contracts.mesh_execution import NATIVE_LOGS_DIR
            for child in sorted(root.iterdir()):
                if child.name == NATIVE_LOGS_DIR:
                    continue                # earlier runs' kept logs: never part of a submission
                tf.add(str(child), arcname=child.name)
        else:
            for f in payload:
                tf.add(str(f), arcname=f.relative_to(root).as_posix())
    return buf.getvalue()


def return_budget_overrides() -> list[dict]:
    """The container override that tells the mesher THIS side's cell budget, or [].

    WHY THE MESHER HAS TO BE TOLD, and what it cost not to, is written out once in
    `contracts/mesh_execution.RETURN_BUDGET_ENV` - in short, `engines/return_scope` prices the
    archive it is about to send against `result_extraction_limits`, that number is CELL_HARD_LIMIT
    cells at a rate, and CELL_HARD_LIMIT is read from the SUBMITTING side's settings. Job
    0ff6f9e5's VM therefore priced a 283 M-cell plate at 3,200,000,000 against a real
    56,682,191,000 and destroyed its 10.4 GB fluid interior to fit a ceiling that never existed.

    IT RIDES HERE AND NOT IN THE ARCHIVE. It was first written into the submission tar as
    `return_ceiling.json`. The tar is the case plus the facts the workspace declares - the same
    enumerator scopes it and the claim's payload digest, so what is uploaded and what identifies
    the submission are one set by construction (`contracts.mesh_execution.submission_payload_files`,
    tests/unit/platform/test_submission_payload_scope). A synthesised member put bytes in the
    upload that the identity never saw. This is this side's CONFIGURATION rather than the case, so
    it goes where this side's other per-run configuration already goes.

    BOTH ROUTES CARRY IT: the Cloud Run job through `containerOverrides`, a GCE VM through its
    instance metadata and the same `-e` (adapters/mesh_execution/gce_vm).

    NON-FATAL. A budget this cannot work out is simply not carried, and the mesher computes its
    own ceiling exactly as it did before - never a submission lost over a setting.
    """
    budget = submitting_cell_budget()
    return [] if budget is None else [{"name": RETURN_BUDGET_ENV, "value": str(budget)}]


#: Upload transport for the submission archive. Without an explicit chunk size the storage SDK
#: sends the whole archive as ONE resumable request whose sockets carry its default 60-second
#: timeout - a deadline on the entire payload, which a legitimately large case on a slow uplink
#: cannot meet ("The write operation timed out", killing every big submission at the same
#: moment). A chunked resumable upload turns that into a deadline PER CHUNK, so the permitted
#: time scales with the payload instead of racing it, and a transient stall costs one chunk,
#: not the upload. 16 MiB is a multiple of the SDK's required 256 KiB granule; 300s/chunk
#: clears a sub-1 Mbps uplink with margin.
_UPLOAD_CHUNK_BYTES = 16 * 1024 * 1024
_UPLOAD_TIMEOUT_S = 300

#: COMING BACK DOWN, ONE STREAM IS THE WRONG SHAPE TOO. `download_to_filename` opens a single
#: ranged GET and reads it end to end. MEASURED on job f55ef23e, whose deliverable is
#: 23,109,660,219 bytes: the GCS->worker hop took 422.61 s, which is 54.7 MB/s, inside a run whose
#: whole envelope was 139.2 minutes and which spent 22.4 of those minutes moving this one file
#: three times. A single TCP stream to GCS does not reach the link's capacity on its own, and the
#: fix is the SDK's own: `transfer_manager.download_chunks_concurrently` issues the ranges
#: together and writes them into one file.
#:
#: THE SMALL CASE KEEPS THE SINGLE STREAM. The workspace archive beside this is tens of MB and the
#: parallel path would only add thread setup; the threshold buys the machinery where it has been
#: measured to matter, which is the deliverable bundle.
_PARALLEL_DOWNLOAD_FLOOR_BYTES = 2 * 1024 * 1024 * 1024
_PARALLEL_DOWNLOAD_PART_BYTES = 160 * 1024 * 1024

#: ...AND THE RANGES MUST BE FETCHED BY THREADS, WHICH IS WHY THE CALL SAYS SO EXPLICITLY.
#: `download_chunks_concurrently` defaults to `worker_type=PROCESS` - read off the installed SDK,
#: google-cloud-storage 2.18.2: `worker_type='process'` in its signature - and this collection runs
#: inside a Celery prefork child, which billiard starts with daemon=True. A daemonic process may
#: not have children: `ProcessPoolExecutor.submit` reaches `multiprocessing.BaseProcess.start`,
#: whose first statement is `assert not _current_process._config.get('daemon'), 'daemonic processes
#: are not allowed to have children'`. So the parallel path raised there on EVERY real collection
#: and the fallback below quietly carried the whole 22 GB in one stream - seen live as "the parallel
#: download of jobs/.../bundle.tar.gz did not take (AssertionError: daemonic processes are not
#: allowed to have children); fetching it in one stream instead". The optimisation had never once
#: run in production. Reproduced in process by setting that one flag:
#: tests/unit/application/test_a_daemonic_worker_still_fetches_in_parallel.
#:
#: THREADS ARE THE RIGHT TOOL HERE, not merely the permitted one. The SDK prefers processes because
#: the per-chunk crc32c is CPU work that contends on the GIL. Measured on a dev box, not on the
#: worker, so take the ratio and not the absolute: `google_crc32c` resolves to implementation "c"
#: and checksums at about 9.6 GB/s on one core (8 x 64 MiB in 0.053 s), and the same work on 8
#: threads measured 0.88x - so the checksum does NOT overlap, and at 23.1 GB it is about 2.4 s of
#: GIL-held CPU against a hop measured at 422.61 s on the worker itself.
#: That is 0.6%, so the checksum stays on: it is what proves 22 GB arrived whole. What the threads
#: DO overlap is the socket and TLS reads, which release the GIL, and that is where the 422 s went.
#:
#: EIGHT WORKERS, AND EIGHT IS A CEILING THE CLIENT SETS. Thread workers pickle nothing
#: (`transfer_manager._get_pool_class_and_requirements(THREAD)` returns needs_pickling False), so
#: all eight ranges share the storage client's single `AuthorizedSession`, whose own adapters are
#: left at requests' defaults - measured pool_maxsize 10. Eight in flight fits inside that with
#: room for a token refresh and the size reload; more would have urllib3 discarding connections to
#: the same host, which is not a measured gain.
_PARALLEL_DOWNLOAD_WORKERS = 8


def _report_transfer(label: str, size: int, seconds: float, how: str) -> None:
    """What a big fetch cost, and by which path - so the NEXT handover reports its own rate.

    The 422.61 s / 54.7 MB/s baseline above had to be reconstructed from workspace mtimes after
    the run, which is exactly why it took a whole delivery to notice that the parallel path had
    never once executed. A fetch over the floor now says which path it took and how fast it was.

    IT CAN NEVER THROW: this is the success path of a 22 GB transfer, and a zero-length interval
    must not turn a collected mesh into an exception. A rate that cannot be computed is SAID to be
    uncomputed rather than logged as 0.0 MB/s, which would read as a measurement.
    """
    if seconds > 0:
        # SIGNIFICANT DIGITS, NOT DECIMAL PLACES, on the interval: a fixed %.2f renders a short
        # hop as "0.00 s" beside a rate of millions, and the rate is only meaningful alongside
        # the interval it was divided by. %.6g shows 422.61 as 422.61 and 0.0026 as 0.0026.
        logger.info("collected %s (%.2f GiB) in %s: %.6g s, %.1f MB/s",
                    label, size / 2 ** 30, how, seconds, size / seconds / 1e6)
    else:
        logger.info("collected %s (%.2f GiB) in %s: too fast to time",
                    label, size / 2 ** 30, how)


def _fetch(blob, dest: str) -> None:
    """One GCS object onto local disk, in parallel ranges once it is big enough to be worth it.

    NON-FATAL IN THE PARALLEL DIRECTION ONLY, like the upload side: a failure inside the
    concurrent path falls back to the single stream, because the mesh is the deliverable and is
    never lost over the way its bytes travel. `download_chunks_concurrently` needs the blob's
    size, so the metadata is reloaded first; a blob whose size cannot be read takes the plain
    path, which does not need it.
    """
    # THE NAME IS READ DEFENSIVELY, ONCE, BECAUSE AN EXCEPT HANDLER MUST NOT BE ABLE TO THROW.
    # Every reference below is a LOGGING argument, and logging arguments are evaluated eagerly -
    # they are positional, not lazily formatted - so `blob.name` is read whether or not that level
    # is enabled. The sizing handler two lines down exists precisely to make the size optional,
    # and it referenced `blob.name`: an object without that attribute raised INSIDE the handler, a
    # second exception escaped `_fetch`, and the collection came back RC_INFRASTRUCTURE. So the
    # one line whose job was "never fail the fetch over sizing" was the line that failed it.
    # Measured: seven tests across tests/unit/platform asserted rc 0 or 1 and got -3.
    label = getattr(blob, "name", None) or dest
    size = 0
    try:
        blob.reload()
        size = int(blob.size or 0)
    except Exception as exc:                     # noqa: BLE001 - size is an optimisation only
        logger.debug("could not size %s before downloading (%s)", label, type(exc).__name__)
    if size >= _PARALLEL_DOWNLOAD_FLOOR_BYTES:
        begun = time.monotonic()
        try:
            from google.cloud.storage import transfer_manager

            transfer_manager.download_chunks_concurrently(
                blob, dest,
                chunk_size=_PARALLEL_DOWNLOAD_PART_BYTES,
                max_workers=_PARALLEL_DOWNLOAD_WORKERS,
                # NEVER the SDK's default of PROCESS: see _PARALLEL_DOWNLOAD_WORKERS above - this
                # runs in a daemonic Celery child, where a process pool cannot start at all, and
                # the whole parallel path died on that assertion on every real collection.
                worker_type=transfer_manager.THREAD)
            _report_transfer(label, size, time.monotonic() - begun,
                             f"parallel ranges of {_PARALLEL_DOWNLOAD_PART_BYTES // 2 ** 20} MiB "
                             f"on {_PARALLEL_DOWNLOAD_WORKERS} threads")
            return
        except Exception as exc:                 # noqa: BLE001
            logger.warning("the parallel download of %s did not take (%s: %s); "
                           "fetching it in one stream instead",
                           label, type(exc).__name__, exc)
    begun = time.monotonic()
    blob.download_to_filename(dest)
    if size >= _PARALLEL_DOWNLOAD_FLOOR_BYTES:
        # Only the big one is reported, and only here: the workspace archive beside it is tens of
        # MB and a line per small fetch would bury the number this exists to surface.
        _report_transfer(label, size, time.monotonic() - begun, "one stream")


class _Abandoned(Exception):
    """The run stopped waiting before the remote finished; the message says why."""


def _relay_progress(bucket, progress_key: str, seen: dict) -> bool:
    """The stage the remote mesher last said it was at (runtime/mesh_runner's beacon), handed
    to whoever started this mesh (contracts/mesh_progress) when it has moved on. True when the beacon
    was written again since the last look: the remote is still there. When the mesher's output MOVED
    since the last beacon (its `progress_at`; a beacon without one is a stage change, which is
    progress), that is noted as the job's progress (contracts/progress_clock). `seen["pulses"]` says
    the remote pulses (a runner that writes the beacon every minute while it lives). Never raises."""
    alive = False
    try:
        blob = bucket.get_blob(progress_key)
        if blob is None or blob.generation == seen.get("generation"):
            return False
        seen["generation"] = blob.generation
        alive = True
        doc = json.loads(blob.download_as_bytes())
        doc = doc if isinstance(doc, dict) else {}
        moved = doc.get("progress_at")
        if moved is None or moved != seen.get("progress_at"):
            from meshpipeline.contracts import progress_clock
            progress_clock.touch()
        if moved is not None:
            seen["pulses"], seen["progress_at"] = True, moved
        from meshpipeline.contracts.mesh_progress import report
        report(doc)
    except Exception as exc:  # noqa: BLE001 - the live line is a courtesy, never the run's
        logger.debug("mesh progress: unreadable (%s)", type(exc).__name__)
    return alive


#: THE WAIT ENDS WHEN THE REMOTE IS GONE, NOT ON A CLOCK. A remote that pulses its beacon
#: (runtime/mesh_runner.BEACON_PULSE_S, every minute while it lives - meshing or sending the result
#: back) and then says nothing for this long is gone (a VM deleted under it): the wait ends, whatever
#: the deadline. Past the deadline the worker keeps waiting for a remote still heard from - it is
#: still working, and its own limits (the stall watch, its TIMEOUT) end it with a result. A remote
#: never heard from (booting, or a runner that writes no beacon) is waited for to the deadline, as before.
WAIT_STALL_S = 900 + 300


def _poll_gcs_json(bucket, key: str, deadline_s: float, progress_key: str | None = None,
                   stall_s: float = WAIT_STALL_S, start_s: float | None = None,
                   heard: dict | None = None) -> dict | None:
    """The result document, or None once the wait is over (see WAIT_STALL_S). `start_s`: a remote
    NEVER HEARD FROM this long after it was started never started meshing (its machine did not boot,
    or could not pull its image): the wait ends there, and `heard["never"]` says why (NEVER_HEARD)."""
    blob = bucket.blob(key)
    start = time.time()
    seen: dict = {}
    heard_at: float | None = None
    while True:
        if blob.exists():
            return json.loads(blob.download_as_bytes())
        if progress_key and _relay_progress(bucket, progress_key, seen):
            heard_at = time.time()
        if start_s is not None and heard_at is None and time.time() - start >= start_s:
            if heard is not None:
                heard["never"] = True
            return None
        # Asked between polls, AFTER the result check: a result that has already landed is
        # collected, never thrown away over a cancel that came a moment too late.
        reason = abandonment_reason()
        if reason:
            raise _Abandoned(reason)
        now = time.time()
        silent = heard_at is None or now - heard_at >= stall_s
        if silent and heard_at is not None and seen.get("pulses"):
            # heard, pulsing, then nothing for stall_s: the remote is GONE (its machine went away)
            if heard is not None:
                heard["gone"] = True
            return None
        if silent and now - start >= deadline_s:
            return None
        time.sleep(10)


def _access_token() -> str:
    import google.auth
    from google.auth.transport.requests import Request as GRequest
    creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    creds.refresh(GRequest())
    return creds.token


#: The `:run` endpoint returns a long-running OPERATION, not the finished execution. Named for
#: what it is: calling it an execution id would invite a later caller to look up a resource that
#: does not exist yet.
_OPERATION_NAME = re.compile(
    r"\Aprojects/[^/]+/locations/[^/]+/operations/[A-Za-z0-9._~-]+\Z")
_EXECUTION_NAME = re.compile(
    r"\Aprojects/[^/]+/locations/[^/]+/jobs/[^/]+/executions/[A-Za-z0-9._~-]+\Z")


@dataclass(frozen=True)
class CloudRunOperationReference:

    #: `projects/{p}/locations/{l}/operations/{id}` - the only thing a later reconciliation has
    operation_name: str
    #: `projects/{p}/locations/{l}/jobs/{j}/executions/{e}` - what a cancel names, or "" when the
    #: acceptance did not say. RunJob's operation metadata IS the Execution, so the run request's
    #: own answer carries it; reading it there keeps the cancel to `run.executions.cancel`, which
    #: the narrowest invoker role (roles/run.jobsExecutorWithOverrides, apply-iam.sh) holds -
    #: looking the operation up later would need `run.operations.get`, which that role does not.
    #: Kept in memory only: provider_reference stays the operation name.
    execution_name: str = ""

    @property
    def location(self) -> str:
        return self.operation_name.split("/")[3]

    @property
    def execution_id(self) -> str:
        # the short name an operator types: `gcloud run jobs executions describe <this>`
        return self.execution_name.rsplit("/", 1)[-1] if self.execution_name else ""


def _operation_reference(response, *, engine: str) -> CloudRunOperationReference:
    # A 2xx with an unreadable body is NOT success: Cloud Run may well have accepted the run, and
    # saying "not submitted" here is the one answer that could duplicate the work.
    try:
        body = response.json()
    except Exception as exc:  # noqa: BLE001 - the body's content never reaches a log or an error
        raise SubmissionIndeterminate(
            f"{engine}: the run request returned {response.status_code} with an unreadable body; "
            "the provider may have accepted it") from exc
    name = str((body or {}).get("name", "") or "").strip()
    if not name:
        raise SubmissionIndeterminate(
            f"{engine}: the run request returned {response.status_code} with no operation name; "
            "the provider may have accepted it")
    if not _OPERATION_NAME.match(name):
        raise SubmissionIndeterminate(
            f"{engine}: the run request returned an operation name that is not a Cloud Run "
            "long-running operation resource; the provider may have accepted it")
    expected_location = str(provcfg.GCP_REGION or "").strip()
    # Optional, never a reason to doubt the acceptance: the operation name alone proves it, so a
    # missing or unrecognised metadata block only means this run cannot be cancelled by name.
    meta = body.get("metadata") if isinstance(body, dict) else None
    execution = str(meta.get("name", "") or "").strip() if isinstance(meta, dict) else ""
    reference = CloudRunOperationReference(
        name, execution if _EXECUTION_NAME.match(execution) else "")
    # The project segment is deliberately NOT compared: the API may canonicalise a project id to
    # its numeric project number, so an equality check there would reject valid acceptances.
    if expected_location and reference.location != expected_location:
        raise SubmissionIndeterminate(
            f"{engine}: the run was accepted in {reference.location}, not the configured region; "
            "the provider may have accepted it")
    return reference


def _trigger_job(*, input_uri: str, output_uri: str, engine: str,
                 timeout: int) -> CloudRunOperationReference:
    import requests as _rq
    name = f"projects/{provcfg.GCP_PROJECT_ID}/locations/{provcfg.GCP_REGION}/jobs/{provcfg.CLOUDRUN_JOB}"
    body = {"overrides": {"containerOverrides": [{"env": [
        {"name": "INPUT_URI", "value": input_uri},
        {"name": "OUTPUT_URI", "value": output_uri},
        {"name": "ENGINE", "value": engine},
        {"name": "TIMEOUT", "value": str(timeout)},
        # the exchange contract this worker speaks: a mesh job on another answers "platform
        # updating" instead of misreading the workspace (contracts/mesh_execution)
        {"name": MESH_CONTRACT_ENV, "value": str(MESH_EXCHANGE_VERSION)},
        # ...and this side's cell budget, which is the one input the mesher needs to price the
        # archive it sends home against the ceiling this side will open it under
        *return_budget_overrides(),
    ]}]}}
    try:
        resp = _rq.post(f"https://run.googleapis.com/v2/{name}:run",
                        json=body, headers={"Authorization": f"Bearer {_access_token()}"},
                        timeout=60)
    except _rq.exceptions.RequestException as exc:
        # The request left this process and no answer came back. Whether Cloud Run accepted it is
        # unknowable from here, and guessing "no" is what duplicates a 25-minute job.
        raise SubmissionIndeterminate(
            f"{engine}: the run request failed in transport ({type(exc).__name__}); the provider "
            "may have accepted it") from None
    resp.raise_for_status()
    return _operation_reference(resp, engine=engine)


def cancel_execution(operation: CloudRunOperationReference, *, engine: str, why: str) -> bool:
    """Stop a Cloud Run execution whose result nobody will collect. True when Cloud Run took the
    cancel.

    BEST EFFORT, and it never raises: by the time this is called the run has already been given
    up (cancelled by its owner, handed back, or past its deadline), and failing that over a cancel
    that did not land would only lose the reason it was given up. A cancel that does not land
    leaves the execution to finish on its own, which is what happened before this existed - so it
    is logged loudly enough to find, never escalated. The provider's message is never logged; the
    status code and the execution's short name are what an operator acts on.

    An acceptance that did not name its execution is not looked up: that needs run.operations.get,
    which the narrowest invoker role does not have, and RunJob always names it."""
    import requests as _rq
    short = operation.execution_id
    if not short:
        logger.warning("Cloud Run execution for %s NOT cancelled (%s): the run's acceptance did "
                       "not name its execution; it finishes on its own", engine, why)
        return False
    try:
        resp = _rq.post(f"https://run.googleapis.com/v2/{operation.execution_name}:cancel",
                        json={}, headers={"Authorization": f"Bearer {_access_token()}"},
                        timeout=30)
    except Exception as exc:  # noqa: BLE001 - see the docstring: best effort, never raised
        logger.warning("Cloud Run execution %s for %s NOT cancelled (%s): %s; it finishes on its "
                       "own", short, engine, why, type(exc).__name__)
        return False
    if 200 <= resp.status_code < 300:
        logger.warning("Cloud Run execution %s for %s cancelled: %s", short, engine, why)
        return True
    logger.warning("Cloud Run execution %s for %s NOT cancelled (%s): HTTP %s; it finishes on its "
                   "own", short, engine, why, resp.status_code)
    return False


def _fail(engine: str, detail: str) -> dict:
    logger.error("Cloud Run mesh FAILED for %s: %s", engine, detail)
    return {"rc": -3, "timed_out": False,
            "log_tail": f"{RUN_NOT_STARTED_TAG} {engine}: {detail}"}


RESULT_TIMEOUT_MARKER = "[CLOUD_RUN_TIMEOUT]"
#: What a run started but never heard from says, inside its RUN_NOT_STARTED_TAG line (NEVER_HEARD_*_S).
NEVER_HEARD_MARKER = "never-heard:"
#: ...and a run heard from, then silent past WAIT_STALL_S (its machine went away).
GONE_MARKER = "gone:"


def _timed_out(engine: str, deadline_s: float, operation) -> dict:
    """The run was DISPATCHED - this worker's submission was accepted, or a previous worker's was
    and this one is collecting it - and no result came back by the deadline. That is a run that
    ran out of time, not one that never started: job 470c3eb9's snappyHexMesh ran the full 50
    minutes twice, each time reported as "INFRASTRUCTURE failure - the mesh run never started",
    and the planner, told to resubmit the plan unchanged, did exactly that.

    TIMED OUT, so every judge reads it before the exit code and asks for a smaller mesh. The
    operation reference travels back so the claim records the submission as accepted: a
    replacement worker then collects this run's late result instead of starting another."""
    minutes = max(0, int(round(float(deadline_s) / 60.0)))
    logger.warning("Cloud Run mesh TIMED OUT for %s: no result within %ss", engine, deadline_s)
    return {"rc": RC_TIMED_OUT, "timed_out": True,
            "provider_reference": operation.operation_name if operation else "",
            "log_tail": (f"{RESULT_TIMEOUT_MARKER} {engine}: the mesh run ran out of time - no "
                         f"result after {minutes} min. It was dispatched and did not finish in "
                         "time; the mesh is too big or too slow for the budget.")}


# THE RETURN POLICY LIVES IN sandbox/result_limits NOW, imported at the top of this module and
# re-exported under the names it has always had here. It is the ceiling the SUBMITTING side opens
# a returned workspace under, and `engines/return_scope` and `engines/cfmesh_conjugate/driver`
# have to price against the same number - an engine importing this concrete adapter to get it is
# the layering violation tests/unit/hygiene/test_architecture_boundaries names. See that module's
# own text for the measurement that put it there.


#: one spelling, owned by the contract the executor's account reads it through
RESULT_UNCOLLECTED_MARKER = RUN_UNCOLLECTED_TAG
ABANDONED_MARKER = "[CLOUD_RUN_ABANDONED]"


def _uncollected(engine: str, result: dict, exc: BaseException) -> dict:
    """The remote run FINISHED and wrote its result document, but its output could not be
    brought back (download or bounded extraction failed). Still RC_INFRASTRUCTURE - the plan did
    not fail and the claim semantics are unchanged - but the text says what happened and carries
    the remote's own summary, so a reader can tell "too big to return" from "never dispatched".
    A 7 M-cell blade-row passage (job 3cd77f85) came back as 557 MB, tripped the 512 MiB
    extraction cap, and was reported as 'the mesh run never started' - the one repair that
    applied (a smaller mesh) was the one the wording forbade."""
    q = result.get("quality") or {}
    summary = (f"remote rc={result.get('rc')} cells={q.get('cells')} "
               f"faces={q.get('faces')} timed_out={result.get('timed_out')}")
    detail = f"{type(exc).__name__}: {exc}"
    logger.error("Cloud Run mesh result NOT COLLECTED for %s (%s): %s", engine, summary, detail)
    return {"rc": -3, "timed_out": False,
            "remote_quality": dict(q),
            "log_tail": (f"{RESULT_UNCOLLECTED_MARKER} {engine}: the mesh ran ({summary}) but "
                         f"its result could not be collected - {detail}")}


#: The share of a worker's free disk one result may use (the rest is the job's own and the OS's).
WORKER_DISK_SHARE = 0.85
#: How many times a result's archive the collection writes besides its extracted files: the archive
#: itself while it is extracted, and the delivery bundle built from the extracted files afterwards.
COLLECTION_ARCHIVE_COPIES = 2
TOO_BIG_MARKER = "[CLOUD_RUN_RESULT_TOO_BIG_FOR_WORKER]"


def _is_fea_result(result: dict | None) -> bool:
    measured = (result or {}).get("returned_bytes") if isinstance(result, dict) else None
    q = (result or {}).get("quality") if isinstance(result, dict) else None
    return (isinstance(measured, dict) and bool(measured.get("fea"))) or (
        isinstance(q, dict) and (str(q.get("quality_bar") or "") == "fea" or isinstance(q.get("fea"), dict)))


def collection_need(archive_bytes: int, result: dict | None) -> int:
    """The disk a result's collection needs on the worker: its archive twice (downloaded, then the
    delivery bundle) and its files extracted - as the mesher measured them, else three times the
    archive (text meshes compress about that much)."""
    measured = (result or {}).get("returned_bytes") if isinstance(result, dict) else None
    try:
        raw = int((measured or {}).get("raw") or 0)
    except (TypeError, ValueError):
        raw = 0
    return int(COLLECTION_ARCHIVE_COPIES * archive_bytes + (raw or 3 * archive_bytes))


def worker_room(bucket, out_key: str, result: dict | None, where) -> dict | None:
    """None when this worker has room to collect the result (or it is not an FEA result); else the
    refusal - RC_INFRASTRUCTURE, the exchange objects kept for a worker with room - with the numbers
    the user is told (gigabytes needed and free)."""
    import shutil

    if not _is_fea_result(result):
        return None
    try:
        blob = bucket.blob(out_key)
        blob.reload()
        size = int(blob.size or 0)
        free = int(shutil.disk_usage(str(where)).free)
    except Exception:  # noqa: BLE001 - a size we cannot read is collected as before
        return None
    need = collection_need(size, result)
    if need <= WORKER_DISK_SHARE * free:
        return None
    facts = {"need_bytes": need, "free_bytes": free, "archive_bytes": size}
    logger.error("Cloud Run mesh result too big for this worker: needs %.1f GB, %.1f GB free (%s)",
                 need / 1e9, free / 1e9, out_key)
    return {"rc": RC_INFRASTRUCTURE, "timed_out": False, "too_big_for_worker": facts,
            "remote_quality": dict((result or {}).get("quality") or {}),
            "log_tail": (f"{TOO_BIG_MARKER} the mesh was built, but collecting it needs about "
                         f"{need / 1e9:.1f} GB of disk and this worker has {free / 1e9:.1f} GB free; the "
                         "result is kept for a worker with room")}


#: A VM boots and pulls the mesh image before it meshes: the wait for its result is this much longer.
VM_START_S = 1800
#: NEVER HEARD FROM (RUN-4): a run this worker started whose runner has not written its beacon this long
#: after it was started never started meshing - the VM did not boot, the image could not be pulled, the
#: job's execution never ran. Ours, never the mesh's size: the run is stopped and told as not started
#: (contracts/mesh_execution.RUN_NOT_STARTED_TAG), not waited on to its deadline - a VM's is past 20
#: hours - and then told as a mesh too big for its time. The runner writes its beacon once the workspace
#: is down (runtime/mesh_runner), minutes after it starts.
NEVER_HEARD_VM_S = VM_START_S
NEVER_HEARD_JOB_S = 1800

#: THE PLATFORM IS MID-UPDATE (the mesh job speaks another exchange contract than this worker, 25 Oct):
#: the run is submitted again after this wait, for up to UPDATING_TOTAL_S - then it is given up as
#: the infrastructure it is, in words that say so.
UPDATING_RETRY_S = 60
UPDATING_TOTAL_S = 3600


def _platform_updating(result) -> bool:
    return isinstance(result, dict) and bool(result.get(PLATFORM_UPDATING_KEY))


def _still_updating(engine: str, result: dict) -> dict:
    seen = result.get(PLATFORM_UPDATING_KEY) or {}
    logger.error("mesh job for %s still on another exchange contract after %ss (%s) - giving up",
                 engine, UPDATING_TOTAL_S, seen)
    return {"rc": RC_INFRASTRUCTURE, "timed_out": False, PLATFORM_UPDATING_KEY: dict(seen),
            "log_tail": (f"{PLATFORM_UPDATING_TAG} {engine}: the platform is updating - the mesh job "
                         f"and this worker were on different versions for over {UPDATING_TOTAL_S // 60} "
                         "minutes, so the mesh was not run. Nothing is wrong with the part.")}


def _stop(operation, *, engine: str, why: str) -> None:
    """Stop a run nobody will collect: cancel the Cloud Run execution, or delete the VM."""
    from meshpipeline.adapters.mesh_execution.gce_vm import VmReference, delete_vm
    if isinstance(operation, VmReference):
        delete_vm(operation, why=why)
    elif operation is not None:
        cancel_execution(operation, engine=engine, why=why)


def _start(on_vm: bool, bucket_name: str, in_key: str, out_key: str, *, engine: str, timeout: int,
           operation_key: str, machine: dict | None):
    """Start the run: a VM sized to fit (RUN-4), or the Cloud Run mesh job."""
    if on_vm:
        from meshpipeline.adapters.mesh_execution.gce_vm import trigger_vm
        return trigger_vm(
            input_uri=f"gs://{bucket_name}/{in_key}", output_uri=f"gs://{bucket_name}/{out_key}",
            engine=engine, timeout=timeout, operation_key=operation_key, decision=machine or {})
    return _trigger_job(input_uri=f"gs://{bucket_name}/{in_key}",
                        output_uri=f"gs://{bucket_name}/{out_key}", engine=engine, timeout=timeout)


def run_mesh_remote(workspace, *, engine: str, timeout: int, operation_key: str) -> dict:
    return _exchange(workspace, engine=engine, timeout=timeout, operation_key=operation_key,
                     submit=True)


def finished_mesh_waiting(operation_key: str) -> bool:
    """True when this operation's exchange still holds a FINISHED, SUCCESSFUL mesh to collect.

    WHY THE EXCHANGE AND NOT THE CLAIM. The claims table records what a worker was asked to do.
    The worker that would have recorded the outcome is the one that died, so job 93e92d71's
    generation-1 row still reads `claimed` with an empty provider_reference while its mesh - rc 0,
    5.05 GiB, checkMesh-clean on both regions - sits in the bucket under that same key. Only the
    objects can say what came back, so only the objects are asked.

    BOTH OBJECTS, NOT ONE. The mesh job uploads the output tar and THEN the result document
    (adapters/mesh_execution/gcs_exchange.upload_result), so a result ordinarily implies a
    collectable output - but this decides whether to SKIP two and a half hours of meshing, and an
    output deleted by a half-finished cleanup would turn that saving into a lost run. The pair is
    checked.

    AND rc 0, WHICH `_exchange`'s cleanup invariant deliberately does NOT key on. The two want
    different things and the difference is written down in both places: cleanup asks "was this
    exchange fully read", where a failing mesh's workspace and logs are just as much the answer
    as a passing one's; this asks "may a replacement skip re-meshing", where only a mesh worth
    delivering earns the skip. A previous generation that failed is re-meshed exactly as before.

    NEVER RAISES. A storage error, an unreadable document, a missing object: all of them mean
    "no", and the caller submits as it always did. This is an optimisation over a correct path,
    and it must never be the reason a run does not happen.
    """
    try:
        from meshpipeline.adapters.mesh_execution.gcs_exchange import storage_client
        coords = coordinates_for(operation_key)
        bucket = storage_client().bucket(provcfg.GCP_MESH_BUCKET)
        out = bucket.blob(coords.output_object_key)
        if not out.exists():
            return False
        doc = bucket.blob(coords.result_object_key)
        if not doc.exists():
            return False
        result = json.loads(doc.download_as_bytes())
    except Exception as exc:                     # noqa: BLE001 - never a reason not to mesh
        logger.info("could not tell whether operation %s has a finished mesh waiting (%s); "
                    "submitting as usual", operation_key[:12], type(exc).__name__)
        return False
    # `or 1` HERE WOULD READ EVERY SUCCESS AS A FAILURE: rc 0 is falsy, so the idiom this file
    # uses for strings turns the one value worth collecting into the one value refused. The first
    # run of this against job 93e92d71's real exchange returned False on an rc-0 mesh.
    rc = result.get("rc") if isinstance(result, dict) else None
    if not isinstance(rc, int) or isinstance(rc, bool) or rc != 0:
        return False
    logger.info("operation %s already holds a finished mesh (rc 0, %s): it will be collected "
                "instead of meshed again", operation_key[:12],
                (result.get("returned_bytes") or {}).get("raw", "size unknown"))
    return True


def collect_mesh_remote(workspace, *, engine: str, timeout: int, operation_key: str) -> dict:
    return _exchange(workspace, engine=engine, timeout=timeout, operation_key=operation_key,
                     submit=False)


def _exchange(workspace, *, engine: str, timeout: int, operation_key: str,
              submit: bool) -> dict:
    require_cloudrun_config()
    # DETERMINISTIC coordinates, derived from the operation identity. A replacement worker
    # re-derives exactly these, which is what lets it read an earlier submission's result
    # instead of starting a second one.
    coords = coordinates_for(operation_key)
    in_key = coords.input_object_key
    out_key = coords.output_object_key
    res_key = coords.result_object_key
    bucket_name = provcfg.GCP_MESH_BUCKET
    bucket = None
    operation: Any = None           # a Cloud Run operation, or a VM (gce_vm.VmReference)
    # THE CLEANUP INVARIANT. The exchange objects are this run's ONLY recovery path: a replacement
    # worker re-derives these exact coordinates and collects the result a previous worker already
    # paid for, instead of submitting a second mesh. So they may be released only once every local
    # step that could still fail has succeeded - the result read, the OUTPUT downloaded, the archive
    # safely extracted, and the returned value built.
    #
    # This used to be `result_is_final(result)`, which asked only whether a result dict had been
    # parsed. That is true the instant the result JSON is read, several fallible steps too early:
    # a corrupt output tar, a tripped safe_extract limit or a local OSError would fail the run AND
    # delete the objects, turning a recoverable 25-minute mesh into an unrecoverable one - and the
    # replacement would then burn the whole (timeout + 600s) deadline before failing too.
    #
    # It is deliberately NOT keyed on the remote's rc. The mesh job uploads the output tar and THEN
    # the result JSON (adapters/mesh_execution/gcs_exchange.upload_result), so a result document
    # implies a collectable workspace, and a failing remote run returns its workspace and logs the
    # same way a successful one does. rc is the mesh's verdict, not evidence about the exchange.
    collection_complete = False
    result = None                     # set once the remote's result document has been read
    # WHERE IT RUNS (contracts/mesh_machine): the Cloud Run mesh job, or a VM sized to fit the plan -
    # decided by the driver before meshing and written in the workspace; none means Cloud Run
    from meshpipeline.contracts import mesh_machine
    machine = mesh_machine.read(workspace)
    on_vm = bool(machine and machine.get("where") == "gce")
    ran_on = machine or {"where": "cloud_run", "machine": None,
                         "memory_gib": mesh_machine.CLOUD_RUN_GIB}
    wait_s = timeout + 600 + (VM_START_S if on_vm else 0)
    try:
        from meshpipeline.adapters.mesh_execution.gcs_exchange import storage_client
        ws = Path(workspace)
        bucket = storage_client().bucket(bucket_name)
        if submit:
            in_blob = bucket.blob(in_key, chunk_size=_UPLOAD_CHUNK_BYTES)
            in_blob.upload_from_string(_tar_dir(ws), content_type="application/gzip",
                                       timeout=_UPLOAD_TIMEOUT_S)
            # A large upload takes minutes; a run given up meanwhile starts nothing.
            reason = abandonment_reason()
            if reason:
                raise _Abandoned(reason)
            operation = _start(on_vm, bucket_name, in_key, out_key, engine=engine, timeout=timeout,
                               operation_key=operation_key, machine=machine)
            # a run handed to its machine is the job moving on (contracts/progress_clock); from here
            # the remote's beacon says whether it still is
            from meshpipeline.contracts import progress_clock
            progress_clock.touch()

        from meshpipeline.artifact_keys import progress_key_beside
        # a run THIS worker started is held to the never-heard window; one a previous worker started
        # (collected here) may have been heard by it, and is waited for as before
        start_s = (NEVER_HEARD_VM_S if on_vm else NEVER_HEARD_JOB_S) if submit else None
        heard: dict = {}
        #: When the wait began, so a poll RESUMED after a quiet spell gets what is LEFT of the
        #: deadline rather than a fresh one. Without it a box that goes quiet repeatedly could be
        #: waited on for ever.
        waiting_since = time.time()
        result = _poll_gcs_json(bucket, res_key, deadline_s=wait_s,
                                progress_key=progress_key_beside(out_key), start_s=start_s, heard=heard)
        # THE MESH JOB IS ON ANOTHER EXCHANGE CONTRACT (the platform is mid-update): nothing was
        # meshed. Its answer is cleared and the same input submitted again until the two agree.
        waited = 0
        while submit and _platform_updating(result):
            if waited >= UPDATING_TOTAL_S:
                return _still_updating(engine, result or {})
            logger.warning("mesh job for %s speaks another exchange contract (%s) - the platform is "
                           "updating; submitting again in %ss", engine,
                           (result or {}).get(PLATFORM_UPDATING_KEY), UPDATING_RETRY_S)
            for _k in (res_key, out_key):
                try:
                    bucket.blob(_k).delete()
                except Exception:  # noqa: BLE001 - a missing object is the state wanted here
                    pass
            if on_vm:
                _stop(operation, engine=engine, why="the platform is updating")
            time.sleep(UPDATING_RETRY_S)
            waited += UPDATING_RETRY_S
            reason = abandonment_reason()
            if reason:
                raise _Abandoned(reason)
            operation = _start(on_vm, bucket_name, in_key, out_key, engine=engine, timeout=timeout,
                               operation_key=operation_key, machine=machine)
            result = _poll_gcs_json(bucket, res_key, deadline_s=wait_s,
                                    progress_key=progress_key_beside(out_key), start_s=start_s, heard=heard)
        if _platform_updating(result):
            # collecting a previous worker's run that the mesh job refused: nothing to collect
            return _still_updating(engine, result or {})
        if result is None and heard.get("never"):
            # NEVER HEARD FROM: the run was accepted but its runner never started (NEVER_HEARD_*_S) - ours
            where = f"a {machine.get('machine')} VM" if on_vm and machine else "the mesh job"
            _stop(operation, engine=engine, why="its runner never reported")
            return _fail(engine, f"{NEVER_HEARD_MARKER} {where} was started but its mesher never reported in "
                                 f"{int(start_s or 0) // 60} minutes (it did not boot, or could not pull its image)")
        if result is None and heard.get("gone"):
            # GONE: it was meshing, pulsing every minute, then fell silent. The comment that stood
            # here said that meant "its machine went away under it", and THAT WAS MEASURED FALSE:
            # commit 468ccbeb made the review step hold the interpreter inside one VTK clip_box,
            # the beacon thread could not pulse, and three FINISHED 279-million-cell meshes were
            # deleted off machines that were alive and still writing. One wrote its log 46 minutes
            # after its last pulse and survived only because deletion-protection made the delete
            # return HTTP 400.
            #
            # So the beacon is asked for a second opinion before anything is destroyed. A VM that
            # answers RUNNING has not gone away, and the silence is a blocked process - a thing to
            # wait out, not a thing to delete a mesh over. An UNANSWERABLE question is not a death
            # certificate either: `vm_state` returns None for an auth failure or a 500 and that is
            # treated as "do not destroy", because acting destructively on absent information is
            # the whole defect.
            where = f"a {machine.get('machine')} VM" if on_vm and machine else "the mesh job"
            # `operation` IS the VmReference on the VM route - that is how _stop tells the two
            # routes apart - so it is what gets asked. There is no "ref" on the machine dict:
            # `mesh_machine.read` does not produce one, and reading a field with no producer is
            # the same class of fault as the one above.
            from meshpipeline.adapters.mesh_execution.gce_vm import VmReference as _VmRef
            from meshpipeline.adapters.mesh_execution.gce_vm import vm_state as _vm_state
            alive = _vm_state(operation) if isinstance(operation, _VmRef) else None
            if alive in ("running", None):
                why = ("is still RUNNING" if alive == "running"
                       else "could not be asked whether it is still there")
                logger.warning(
                    "mesh %s went quiet for %d min but the machine %s - NOT deleting it; it has "
                    "its own lifetime limit and removes itself when it finishes",
                    engine, WAIT_STALL_S // 60, why)
                # AND THE TIMEOUT BRANCH BELOW MUST NOT STOP IT EITHER. The first version of this
                # guard only reached the `gone` delete, so a live box fell through to
                # `_stop(... "no result within the deadline")` and was deleted anyway - the reason
                # changed and the outcome did not.
                heard["quiet_not_gone"] = why
                # ...AND WAITING IT OUT MEANS GOING BACK TO POLLING, which is the half of this
                # that was missing. The guard above stopped the live box being DELETED; the run
                # was still GIVEN UP ON, and the pipeline answered that by starting the whole mesh
                # again on a new machine while the first one was still meshing.
                #
                # MEASURED, job 64c5ef27 on 2026-12-10. A 69.7M-cell plate meshed for 2h40m, got
                # as far as "bodyfit review: the surface carries 962,431 triangles of 12,240,857
                # delivered faces", and its beacon thread then stopped writing at 16:23:44 while
                # the process worked on - the same held interpreter as 468ccbeb, whose VTK clip
                # could not let the beacon pulse. 20 minutes later this worker declared
                # "[CLOUD_RUN_TIMEOUT] no result after 1240 min" - 1240 being the BUDGET, of which
                # 3.2 h had been used - failed the attempt, and dispatched attempt 2 on a second
                # n2-highmem-32 at 16:57 while the first was alive and an hour into its review.
                # Five attempts were allowed. The first machine's work could never be collected
                # again: its result goes to attempt 1's output key and nothing reads that any more.
                #
                # So a confirmed-alive machine inside its deadline is waited for: the silence is a
                # blocked process, exactly as the comment above says, and a thing to wait out. The
                # deadline is unchanged and still ends the wait - this gives the run the budget it
                # was always promised, no more.
                while True:
                    left = wait_s - (time.time() - waiting_since)
                    if left <= 0:
                        break                      # the promised budget really is spent
                    heard.pop("gone", None)
                    logger.warning(
                        "mesh %s: waiting out the silence - %d min of its %d min budget left",
                        engine, int(left) // 60, int(wait_s) // 60)
                    result = _poll_gcs_json(
                        bucket, res_key, deadline_s=left,
                        progress_key=progress_key_beside(out_key),
                        # NOT start_s: never-heard-from is about a run that never began, and this
                        # one has been heard from. Passing it would end the wait all over again.
                        start_s=None, heard=heard)
                    if result is not None:
                        break                      # it finished after all, which is the point
                    if not heard.get("gone"):
                        break                      # the deadline ran out inside the poller
                    alive = _vm_state(operation) if isinstance(operation, _VmRef) else None
                    if alive not in ("running", None):
                        # quiet AND now really absent: this is the GONE case after all
                        _stop(operation, engine=engine, why="it stopped answering")
                        return _fail(engine,
                                     f"{GONE_MARKER} {where} stopped answering part way through "
                                     f"the mesh (no word for {WAIT_STALL_S // 60} minutes)")
            else:
                _stop(operation, engine=engine, why="it stopped answering")
                return _fail(engine, f"{GONE_MARKER} {where} stopped answering part way through "
                                     f"the mesh (no word for {WAIT_STALL_S // 60} minutes)")
        if result is None:
            # Reached only once the run is dispatched (a refused or ambiguous submission raised
            # above), so this is a run out of time, never one that did not start.
            #
            # THIS WORKER'S deadline, not the execution's: the job's own task timeout is set at
            # deploy and runs well past it. The execution already had its whole mesh budget plus
            # ten minutes, and the driver answers a timeout with a SMALLER mesh, not by waiting
            # longer - so it is stopped rather than left running unread. The reference still
            # travels back (the claim records the run as accepted, exactly as before); the one
            # price is that a same-identity replay collecting it waits out its own deadline for a
            # late result that will not come, and then reads the same timeout.
            # NOT STOPPED IF THE MACHINE WAS CONFIRMED ALIVE (or could not be asked). See the
            # `gone` branch above: a beacon that stopped is not a machine that went away, and
            # three finished 279-million-cell meshes were deleted off live boxes on that
            # inference. A VM left alone here is not stranded - `gce_vm.trigger_vm` gives it a
            # lifetime limit and its startup script deletes the instance when it finishes.
            if not heard.get("quiet_not_gone"):
                _stop(operation, engine=engine, why=f"no result within the {wait_s}s deadline")
            else:
                logger.warning("mesh %s not stopped: the machine %s", engine,
                               heard["quiet_not_gone"])
            return {**_timed_out(engine, wait_s, operation), "ran_on": ran_on}
        # A recognised mesh result, checked rather than assumed. Anything else - a JSON scalar, a
        # list, a document without the verdict - is an exchange we do not understand, and the one
        # safe reading of that is "not collected", so the objects stay for someone who can.
        if not isinstance(result, dict) or "rc" not in result:
            return _fail(engine, "the result document is not a recognised mesh result")

        # bounded, fail-closed extraction of the returned workspace tar (size/entry/ratio/type
        # limits) - never unbounded extractall, even for our own tar. Streamed to a file beside
        # the workspace, not held in memory: the archive of a mesh at the cell budget is most of
        # a gigabyte, and holding it (twice, as bytes and as a buffer) was the worker's peak.
        # ws holds the staged inputs, the plan and the builder's records, so a refused archive
        # must leave it untouched: safe_extract stages the members beside it and moves them over
        # only after the whole archive extracted, and an uncollected result keeps the workspace.
        import tempfile

        from meshpipeline.sandbox.safe_extract import safe_extract_tar
        # ROOM ON THIS WORKER, measured before a byte is written (an FEA result only: its limits are
        # sized by what was built, up to FEA_RESULT_MAX_BYTES, and a worker's disk is finite). A result
        # that cannot fit is refused in words and KEPT in the exchange - never half-written, never lost
        _room = worker_room(bucket, out_key, result, ws.parent)
        if _room is not None:
            return {**_room, "ran_on": ran_on}
        with tempfile.TemporaryDirectory(prefix="mesh_result_", dir=str(ws.parent)) as _tmp:
            _archive = Path(_tmp) / "result.tar.gz"
            _fetch(bucket.blob(out_key), str(_archive))
            safe_extract_tar(path=_archive, dest=str(ws), limits=result_extraction_limits(result))
        # THE DELIVERABLE, WHEN IT TRAVELLED ON ITS OWN. It is already a verified gzip archive, so
        # it is not put through the workspace tar: see `gcs_exchange._bundle_beside`. It lands at
        # the name the record gives it, which is where every reader of the bundle already looks -
        # `engines/bundled_delivery.bundle_record` then checks its size, as it does on the mesher.
        #
        # AFTER THE EXTRACTION AND NEVER BEFORE: safe_extract moves the members over the workspace
        # only once the whole archive has extracted, so a bundle written first would be collateral
        # of a refused archive.
        _beside = result.get("bundle_beside")
        if isinstance(_beside, dict):
            _name, _key = str(_beside.get("bundle") or ""), str(_beside.get("key") or "")
            if not _name or "/" in _name or _name in (".", "..") or not _key:
                return _fail(engine, "the result promises a bundle beside it under a name that "
                                     "cannot be a file in the workspace")
            _fetch(bucket.blob(_key), str(ws / _name))
            logger.info("collected the bundle beside the archive: %s -> %s", _key, _name)
        # Built BEFORE the exchange is released: this is the last thing that can raise, so the
        # objects must still exist while it happens.
        # The reference travels back so the submission authority can record what was accepted.
        collected = {**result,
                     "provider_reference": operation.operation_name if operation else "",
                     # WHERE IT RAN, and why (the why record reads it)
                     "ran_on": ran_on}
        logger.info("%s ran on %s - rc=%s timed_out=%s", engine,
                    f"a {machine.get('machine')} VM" if on_vm and machine else "Cloud Run Job",
                    result.get("rc"), result.get("timed_out"))
        collection_complete = True
        return collected
    except (ConfigurationError, SubmissionIndeterminate):
        # An ambiguous submission is NOT a mesh failure: only the caller holding the claim may
        # decide what to record, and it must never read this as "nothing was submitted".
        raise
    except _Abandoned as stop:
        # GIVEN UP, not failed: the job was cancelled or moved, or the worker is going away. Not
        # a mesh verdict, so the infrastructure code - and the execution it was waiting on is
        # stopped, because nobody will collect it. The exchange objects stay, like any run that
        # was not collected; a submission given up before its trigger has no execution to stop.
        logger.warning("Cloud Run mesh for %s given up before it finished: %s", engine, stop)
        _stop(operation, engine=engine, why=str(stop))
        return {"rc": RC_INFRASTRUCTURE, "timed_out": False,
                "log_tail": f"{ABANDONED_MARKER} {engine}: {stop}"}
    except Exception as exc:  # noqa: BLE001 - any failure is a LOUD mesh failure, not a local run
        if isinstance(result, dict) and "rc" in result:
            return {**_uncollected(engine, result, exc), "ran_on": ran_on}
        return _fail(engine, f"{type(exc).__name__}: {exc}")
    finally:
        if on_vm and collection_complete:
            # THE VM IS DONE once its result is collected: deleted now, not left to its own self-delete
            # or its lifetime limit (an idle big VM is billed by the hour)
            _stop(operation, engine=engine, why="its result was collected")
        if bucket is not None and collection_complete:
            # EXACTLY the three keys this operation owns, each deleted by name. Never a prefix
            # delete: the coordinates are derived per operation key, and a prefix sweep here could
            # take another job's or another generation's exchange with it.
            for _k in (in_key, out_key, res_key):
                try:
                    bucket.blob(_k).delete()
                except Exception as _exc:  # noqa: BLE001 - best-effort; the run already succeeded
                    # Never downgrade a collected result because tidying failed, and never log the
                    # object path or the provider's message - the failure TYPE is what an operator
                    # acts on. A leftover object is reclaimable; a lost result is not.
                    logger.warning("exchange cleanup failed for %s after a complete collection "
                                   "(%s) - the object remains and can be reclaimed",
                                   engine, type(_exc).__name__)
