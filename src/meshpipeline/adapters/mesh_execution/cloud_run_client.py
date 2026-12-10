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
from typing import Any, Final

import meshpipeline.settings.providers as provcfg
from meshpipeline.adapters.mesh_execution.exchange_coordinates import (
    coordinates_for,
)
from meshpipeline.contracts.mesh_execution import (
    CANCELLED_BY_OWNER,
    EXCHANGE_GZIP_LEVEL,
    MESH_CONTRACT_ENV,
    MESH_EXCHANGE_VERSION,
    PLATFORM_UPDATING_KEY,
    PLATFORM_UPDATING_TAG,
    RC_INFRASTRUCTURE,
    RC_TIMED_OUT,
    RUN_NOT_STARTED_TAG,
    RUN_UNCOLLECTED_TAG,
    SubmissionIndeterminate,
    abandonment_reason,
    vm_holder,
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

    def remote_state(self, operation_key: str) -> str | None:
        """What became of the run under `operation_key`, read from its exchange (RUN-4, for a new
        owner deciding whether to adopt it): "result" - its result is written; "running" - its
        beacon was written within the stall window (WAIT_STALL_S); None - neither."""
        return remote_state(operation_key)

    def renew_job(self, job_id: str) -> None:
        """The job's meshing run still holds its VMs (RUN-4, gce_vm.renew_job_hold)."""
        if not (provcfg.GCP_PROJECT_ID and provcfg.GCP_MESH_BUCKET):
            return
        from meshpipeline.adapters.mesh_execution.gce_vm import renew_job_hold
        renew_job_hold(job_id)

    def release_job(self, job_id: str) -> None:
        """The job has ended: delete the VMs held for it (RUN-4, gce_vm.release_job_vms)."""
        if not (provcfg.GCP_PROJECT_ID and provcfg.GCP_MESH_BUCKET):
            return
        from meshpipeline.adapters.mesh_execution.gce_vm import release_job_vms
        release_job_vms(job_id)

    def collect(self, workspace, *, engine: str, timeout: int, operation_key: str) -> dict:
        # A PREVIOUS worker's submission was durably accepted. Its exchange objects live under
        # coordinates derived from the same operation key, so the result is read from there
        # rather than a second mesh run being started.
        return collect_mesh_remote(workspace, engine=engine, timeout=timeout,
                                   operation_key=operation_key)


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
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=EXCHANGE_GZIP_LEVEL) as tf:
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
        from meshpipeline.contracts import progress_clock
        # the remote was heard: the run is in flight on its machine, whatever this worker's own CPU
        # says (application/lease_keeper reads this as the job's sign of life)
        progress_clock.remote_heard()
        doc = json.loads(blob.download_as_bytes())
        doc = doc if isinstance(doc, dict) else {}
        moved = doc.get("progress_at")
        # PROGRESS: its output moved, or its processes are working (`alive_at`: CPU, memory - a
        # mesher filling a volume for an hour writes nothing, and that is still progress)
        working = doc.get("alive_at")
        if (moved is None or moved != seen.get("progress_at")
                or (working is not None and working != seen.get("alive_at"))):
            progress_clock.touch()
        if moved is not None:
            seen["pulses"], seen["progress_at"] = True, moved
        if working is not None:
            seen["alive_at"] = working
        seen["stage"] = str(doc.get("key") or "")
        from meshpipeline.contracts.mesh_progress import report
        steps = doc.pop("steps", None)
        if isinstance(steps, list):
            # EVERY STEP THE MESHER NOTED (a shell run's, runtime/mesh_runner), each said once by its number, a run
            # of counts inside one step as its newest; the stage beside them is the newest of them, said already
            from meshpipeline.engines.shell_progress import coalesced
            new = [s for s in steps if isinstance(s, dict) and int(s.get("seq") or 0) > int(seen.get("seq") or 0)]
            for st in coalesced(new):
                report(st)
            if new:
                seen["seq"] = max(int(s.get("seq") or 0) for s in new)
            if doc.get("tool") == "noted":
                doc = {k: v for k, v in doc.items() if k in ("partial_key", "partial_stage")}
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

#: How often a quiet remote stage is re-said as "Still ... · N min" on the run's live line.
BEAT_S = 120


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
    beat_at = start
    from meshpipeline.contracts import mesh_progress
    if progress_key:
        # until the remote's beacon speaks (a VM boots and pulls its image first), the user is told
        # what is happening now, not left on the last stage the worker reached
        mesh_progress.report({"key": "starting", "label": "getting the mesher ready"})
    while True:
        if blob.exists():
            if progress_key:
                # THE LAST BEACON FIRST: the steps the mesher noted since the last look (a 23-second shell run noted
                # three between two looks, dev-areen job 735f7acb, and only the first was ever said) are said, and on
                # the stream, before the mesh is said built
                _relay_progress(bucket, progress_key, seen)
                mesh_progress.settle()
            return json.loads(blob.download_as_bytes())
        if progress_key and _relay_progress(bucket, progress_key, seen):
            heard_at = time.time()
            if heard is not None:
                heard["stage"] = seen.get("stage", "")    # the last stage it said (RETURNING: keep it)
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
        if progress_key and now - beat_at >= BEAT_S:
            # THE HEARTBEAT: a long stage with no new word from the remote still moves the page
            beat_at = now
            mesh_progress.beat()
        silent = heard_at is None or now - heard_at >= stall_s
        if silent and heard_at is not None and seen.get("pulses"):
            # heard, pulsing, then nothing for stall_s: the remote is GONE (its machine went away)
            if heard is not None:
                heard["gone"] = True
            return None
        if silent and now - start >= deadline_s:
            return None
        time.sleep(10)


def remote_state(operation_key: str, *, bucket=None, now: float | None = None) -> str | None:
    """See CloudRunMeshExecutor.remote_state. Never raises: an unreadable exchange is None."""
    try:
        from meshpipeline.adapters.mesh_execution.exchange_coordinates import coordinates_for
        from meshpipeline.artifact_keys import progress_key_beside
        coords = coordinates_for(operation_key)
        if bucket is None:
            from meshpipeline.adapters.mesh_execution.gcs_exchange import storage_client
            bucket = storage_client().bucket(provcfg.GCP_MESH_BUCKET)
        if bucket.blob(coords.result_object_key).exists():
            return "result"
        beacon = bucket.get_blob(progress_key_beside(coords.output_object_key))
        updated = getattr(beacon, "updated", None) if beacon is not None else None
        if updated is not None:
            age = (time.time() if now is None else now) - updated.timestamp()
            if age <= WAIT_STALL_S:
                return "running"
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not read the exchange of operation %s (%s)", operation_key[:16],
                       type(exc).__name__)
    return None


def remote_left_running(reason: str, heard: dict | None, bucket, out_key: str) -> tuple[bool, str]:
    """Whether a remote run whose wait was given up is left to finish (RUN-4), and why: when it is
    already sending its result back, when its result is written, and whenever its job was not
    cancelled by its owner (taken over, its lease lapsed, the worker going away) - its result then
    lands in the exchange for the job's next owner. Only an owner's cancel stops it."""
    from meshpipeline.contracts.mesh_execution import CANCELLED_BY_OWNER
    if (heard or {}).get("stage") == "returning":
        return True, "it is sending its result back"
    try:
        if bucket is not None and bucket.blob(out_key).exists():
            return True, "its result is already written"
    except Exception:  # noqa: BLE001 - unknown: decided by the reason alone
        pass
    if CANCELLED_BY_OWNER in str(reason):
        return False, ""
    return True, "its job was handed on, not cancelled - whoever owns it next collects this run"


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


#: The engines whose runner can publish a mid-run frame. snappy writes a complete polyMesh per
#: phase when it is not run with `-overwrite`; nothing else in the roster writes anything usable
#: mid-run (cfMesh builds in memory, gmsh's fill is one blocking call, vmtk emits whole artifacts).
#: Used to decide whether a finished run may have left a frame behind - a question about the RUN,
#: which a setting read at collection time cannot answer.
_FRAME_ENGINES: Final = ("snappy",)


def _can_publish_frames(engine: str) -> bool:
    """Whether `engine`'s runner could have written a mid-run frame for this run."""
    name = str(engine or "").strip().lower()
    return any(name == e or name.startswith(e + "_") for e in _FRAME_ENGINES)


def _snappy_ranks_pin() -> str:
    """The rank pin this deployment states, or "" for "not pinned, size it yourself". Read at
    dispatch like the frame switch beside it, and never allowed to fail a dispatch."""
    try:
        import meshpipeline.engines.determinism as dcfg
        return str(dcfg.MESH_SNAPPY_RANKS or "")
    except Exception:  # noqa: BLE001 - a sizing hint never stops a mesh being submitted
        return ""


def _snapshots_enabled() -> bool:
    """Whether this deployment lets a running mesh publish a frame of itself. Read at dispatch, so
    the answer is the one in force now; never allowed to fail a dispatch."""
    try:
        import meshpipeline.settings.mesh_snapshot as mscfg
        return bool(mscfg.MESH_PROGRESSIVE_SNAPSHOT_ENABLED)
    except Exception:  # noqa: BLE001 - a progress nicety never stops a mesh from being submitted
        return False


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
        # WHETHER THIS RUN MAY PUBLISH A MESH WHILE IT BUILDS. The job's own definition carries no
        # env at all, by design, so a setting the mesher reads can only arrive as a per-execution
        # override - and without this line the snapshot path is unreachable in every deployment,
        # however the environment is configured. The WORKER decides and the job obeys: the flag is
        # read here, where the dispatch is, rather than in the mesh image, so turning it off takes
        # effect on the next run instead of the next mesh deploy.
        {"name": "MESH_PROGRESSIVE_SNAPSHOT_ENABLED",
         "value": "true" if _snapshots_enabled() else "false"},
        # THE RANK PIN TRAVELS WITH IT, and must, because the two are one decision. The frame is
        # only ever read from a SERIAL snappy run, and `engines/determinism.snappy_ranks` - which
        # answers that question - runs in the mesh container, reading this name. Left behind, the
        # worker could hold both settings and the mesher would still take its 8 ranks and skip
        # every frame, which is the failure the flag's own documentation warns about. Blank is
        # sent as blank: it means "not pinned", and the mesher's own sizing decides.
        {"name": "MESH_SNAPPY_RANKS", "value": _snappy_ranks_pin()},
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


def _vm_ended(engine: str, ended: dict, machine: dict | None) -> dict:
    """RUN-4: the run's VM said how its mesh container ended when the container wrote no result (gce_vm.report_end):
    out of memory (`out_of_memory`, so the same case runs one machine up: contracts/native_time.run_off_the_wall),
    stopped at the machine's wall, or ended with an exit code - a run that RAN and stopped part way (GONE_MARKER),
    read at once instead of after WAIT_STALL_S of silence, and never told as a run that was not taken."""
    from meshpipeline.adapters.mesh_execution import gce_vm as G
    why = str(ended.get("why") or "")
    code = str(ended.get("exit_code") or "unknown")
    where = f"a {machine.get('machine')} VM" if machine and machine.get("machine") else "the mesh VM"
    if why == G.END_OUT_OF_MEMORY:
        return {**_fail(engine, f"{GONE_MARKER} {where} ran out of memory part way through the mesh"),
                "out_of_memory": True, "vm_ended": dict(ended)}
    if why == G.END_DEADLINE:
        detail = f"{where} stopped the mesher at the machine's wall while it was still working"
    else:
        detail = f"the mesher on {where} ended part way through the mesh without a result (exit code {code})"
    return {**_fail(engine, f"{GONE_MARKER} {detail}"), "vm_ended": dict(ended)}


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


#: Compressed bytes a returned workspace carries per mesh cell, with margin. Measured: a 7 M-cell
#: snappy passage came back as 557 MB (80 B a cell, job 3cd77f85), and VMTK's Fluent aorta as
#: 560 MB (lab, 2026-10-04) - both past the generic 512 MiB extraction ceiling, so meshes the cell
#: budget allows were built, paid for and lost on the way back.
RESULT_BYTES_PER_CELL = 100
#: ...and per cell the RESULT DOCUMENT says the mesh has, measured on what came back: compressed,
#: the whole workspace; raw, all of it and its largest single file. A 6.7 M-cell cfMesh polyMesh is
#: 1,236 MB raw (its faces file 699 MB) and 218 MB gzipped (cf_lab tw011_v3); the volume export
#: beside it is most of the rest - the verify-7fix layered lumens came back at 566-696 MB. Each
#: with room: these bound a mesh the run has already built and paid for, not a guess.
RESULT_ARCHIVE_BYTES_PER_MEASURED_CELL = 200
RESULT_RAW_BYTES_PER_MEASURED_CELL = 800
#: AN FEA MESH comes home as a quadratic deck AND its Nastran and Ansys files AND gmsh's own mesh
#: (mesh once, export many): about 1 KB raw an element (SC8UU on dev-areen, 1.5 M elements: .inp
#: 290 MB, .bdf 405 MB, .cdb about 500 MB). Past the flow-mesh allowance above, a valid mesh of a
#: few million elements was built and then refused on the way back. When the mesher measured what
#: it sent (dispatch.returned_bytes) that measurement sizes the limits, with margin; else these.
FEA_RESULT_ARCHIVE_BYTES_PER_ELEMENT = 700
FEA_RESULT_RAW_BYTES_PER_ELEMENT = 1600
FEA_RESULT_FILE_BYTES_PER_ELEMENT = 600
#: The margin on a measured size, and the ceiling no result document can lift the limits past.
FEA_RESULT_MARGIN = 1.15
FEA_RESULT_MAX_BYTES = 48 * 1024 ** 3
#: ...the same two for every mesh the mesher measured (RUN-7): one rule, flow and FEA alike.
RESULT_MARGIN = FEA_RESULT_MARGIN
RESULT_MAX_BYTES = FEA_RESULT_MAX_BYTES
RESULT_FILE_BYTES_PER_MEASURED_CELL = 400


def result_extraction_limits(result: dict | None = None):
    """The extraction limits for a RETURNED mesh workspace: the generic limits, with the archive
    ceiling sized from the cell budget - CELL_HARD_LIMIT cells at RESULT_BYTES_PER_CELL (800 MB
    at the default 8 M) - and, when the remote's result document says how many cells the mesh
    has, from that count too (the archive, the expanded total and the largest file each at their
    RESULT_*_PER_MEASURED_CELL). Never below the generic limits; entries, depth, ratio and member
    types are unchanged."""
    from dataclasses import replace

    import meshpipeline.settings.policy as polcfg
    from meshpipeline.sandbox.safe_extract import default_limits
    base = default_limits()
    by_budget = int(polcfg.CELL_HARD_LIMIT) * RESULT_BYTES_PER_CELL
    q = (result or {}).get("quality") if isinstance(result, dict) else None
    try:
        cells = max(0, int((q or {}).get("cells") or 0)) if isinstance(q, dict) else 0
    except (TypeError, ValueError):
        cells = 0
    # the count is the remote's word: bounded, so no document can lift the limits without end - by
    # the most the largest machine carries (RUN-9: a count the user asked for past the standard
    # machine is meshed on a bigger one, and its mesh must come home too)
    from meshpipeline.contracts.mesh_machine import ceiling_cells
    cells = min(cells, max(2 * int(polcfg.CELL_HARD_LIMIT), ceiling_cells()))
    archive = max(base.max_archive_bytes, by_budget, cells * RESULT_ARCHIVE_BYTES_PER_MEASURED_CELL)
    raw = max(base.max_total_uncompressed_bytes, cells * RESULT_RAW_BYTES_PER_MEASURED_CELL)
    largest = max(base.max_file_bytes, cells * RESULT_FILE_BYTES_PER_MEASURED_CELL)
    measured = (result or {}).get("returned_bytes") if isinstance(result, dict) else None
    fea = (isinstance(measured, dict) and bool(measured.get("fea"))) or (
        isinstance(q, dict) and (str(q.get("quality_bar") or "") == "fea" or isinstance(q.get("fea"), dict)))
    if fea:
        # AN FEA MESH IS NEVER LOST TO SIZE (Areen: only a broken mesh fails): its own allowance
        archive = max(archive, cells * FEA_RESULT_ARCHIVE_BYTES_PER_ELEMENT)
        raw = max(raw, cells * FEA_RESULT_RAW_BYTES_PER_ELEMENT)
        largest = max(largest, cells * FEA_RESULT_FILE_BYTES_PER_ELEMENT)
    if isinstance(measured, dict):
        # WHAT THE MESHER MEASURED IT SENT, ANY MESH (RUN-7): a 107 M-cell cfMesh mesh came back as
        # 3.4 GB packed, 22 GB raw - past the flow allowance above, whose cell count is capped at
        # twice the cell limit - and was built, paid for and lost on the way back. The measurement,
        # with margin, sizes the limits; bounded, so no document can lift them without end
        try:
            m_raw, m_big = int(measured.get("raw") or 0), int(measured.get("largest") or 0)
        except (TypeError, ValueError):
            m_raw = m_big = 0
        raw = max(raw, int(m_raw * RESULT_MARGIN))
        archive = max(archive, int(m_raw * RESULT_MARGIN))      # gzip never grows text much
        largest = max(largest, int(m_big * RESULT_MARGIN))
    if fea or isinstance(measured, dict) or cells > 2 * int(polcfg.CELL_HARD_LIMIT):
        archive, raw, largest = (min(v, RESULT_MAX_BYTES) for v in (archive, raw, largest))
    return replace(base, max_archive_bytes=archive, max_total_uncompressed_bytes=raw,
                   max_file_bytes=largest)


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
    """None when this worker has room to collect the result; else the refusal - RC_INFRASTRUCTURE,
    the exchange objects kept for a worker with room - with the numbers the user is told
    (gigabytes needed and free). Every mesh (RUN-7): a flow mesh's limits are sized by what was
    built now too, and a worker's disk is finite for it as well."""
    import shutil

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
            engine=engine, timeout=timeout, operation_key=operation_key, decision=machine or {},
            holder=vm_holder())
    return _trigger_job(input_uri=f"gs://{bucket_name}/{in_key}",
                        output_uri=f"gs://{bucket_name}/{out_key}", engine=engine, timeout=timeout)


def _start_or_fall_back(on_vm: bool, bucket_name: str, in_key: str, out_key: str, *, engine: str, timeout: int,
                        operation_key: str, machine: dict | None):
    """_start, and RUN-10's fallback: a VM chosen for SPEED (or time) for a plan that fits the Cloud Run mesh job
    (contracts/mesh_machine.fallback) that cannot be started - no CPU quota, no such machine free in any zone, no
    permission - runs on the job instead, said on the live line: never a failed run because a bigger machine was not
    there. A request whose answer never came (SubmissionIndeterminate: the VM may exist) is never fallen back from.
    The speed machine has one rung more first (mesh_machine.fallback): the next fast VM, then the job.
    Returns (the operation, the decision it fell back to or None, the timeout it was started with)."""
    from meshpipeline.contracts import mesh_machine, mesh_progress
    fell: dict | None = None
    while True:
        try:
            return _start(on_vm, bucket_name, in_key, out_key, engine=engine, timeout=timeout,
                          operation_key=operation_key, machine=machine), fell, timeout
        except SubmissionIndeterminate:
            raise
        except Exception as exc:  # noqa: BLE001 - only a VM with a rung below falls back; anything else is raised
            nxt = mesh_machine.fallback(machine) if on_vm else None
            if nxt is None:
                raise
            on_vm = nxt.get("where") == "gce"
            logger.warning("mesh for %s: the %s VM could not be started (%s: %s) - it runs on %s instead (RUN-10)",
                           engine, (machine or {}).get("machine"), type(exc).__name__, str(exc)[:300],
                           f"a {nxt.get('machine')} VM" if on_vm else "the Cloud Run mesh job")
            mesh_progress.report({"key": "machine_fallback_vm" if on_vm else "machine_fallback",
                                  "label": nxt["words"]})
            if not on_vm:
                from meshpipeline.contracts.native_time import CLOUD_RUN_WALL_S
                timeout = int(min(int(timeout), CLOUD_RUN_WALL_S))
            machine = fell = nxt


def run_mesh_remote(workspace, *, engine: str, timeout: int, operation_key: str) -> dict:
    return _exchange(workspace, engine=engine, timeout=timeout, operation_key=operation_key,
                     submit=True)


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
    heard: dict = {}                  # what the wait heard from the remote (its last stage, ...)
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
            from meshpipeline.contracts import mesh_progress
            mesh_progress.report({"key": "uploading", "label": "sending the part to the mesh machine"})
            in_blob = bucket.blob(in_key, chunk_size=_UPLOAD_CHUNK_BYTES)
            in_blob.upload_from_string(_tar_dir(ws), content_type="application/gzip",
                                       timeout=_UPLOAD_TIMEOUT_S)
            # A large upload takes minutes; a run given up meanwhile starts nothing.
            reason = abandonment_reason()
            if reason:
                raise _Abandoned(reason)
            operation, fell, timeout = _start_or_fall_back(on_vm, bucket_name, in_key, out_key, engine=engine,
                                                           timeout=timeout, operation_key=operation_key,
                                                           machine=machine)
            if fell is not None:
                # RUN-10: on a rung below after all (the next fast VM, or the Cloud Run job) - waited for, stopped
                # and told as a run there
                on_vm, machine, ran_on = fell.get("where") == "gce", fell, fell
                wait_s = timeout + 600 + (VM_START_S if on_vm else 0)
            # a run handed to its machine is the job moving on (contracts/progress_clock); from here
            # the remote's beacon says whether it still is
            from meshpipeline.contracts import progress_clock
            progress_clock.touch()

        from meshpipeline.artifact_keys import progress_key_beside
        # a run THIS worker started is held to the never-heard window; one a previous worker started
        # (collected here) may have been heard by it, and is waited for as before
        start_s = (NEVER_HEARD_VM_S if on_vm else NEVER_HEARD_JOB_S) if submit else None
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
            # GONE: it was meshing, pulsing every minute, then fell silent - its machine went away under
            # it (a VM preempted or deleted, a task killed). Ours, never the mesh's size
            where = f"a {machine.get('machine')} VM" if on_vm and machine else "the mesh job"
            _stop(operation, engine=engine, why="it stopped answering")
            return _fail(engine, f"{GONE_MARKER} {where} stopped answering part way through the mesh "
                                 f"(no word for {WAIT_STALL_S // 60} minutes)")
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
            _stop(operation, engine=engine, why=f"no result within the {wait_s}s deadline")
            return {**_timed_out(engine, wait_s, operation), "ran_on": ran_on}
        # A recognised mesh result, checked rather than assumed. Anything else - a JSON scalar, a
        # list, a document without the verdict - is an exchange we do not understand, and the one
        # safe reading of that is "not collected", so the objects stay for someone who can.
        if not isinstance(result, dict) or "rc" not in result:
            return _fail(engine, "the result document is not a recognised mesh result")
        if isinstance(result.get("vm_ended"), dict):
            # RUN-4: the VM's container ended with no result of its own, and the VM said how: nothing to collect
            return {**_vm_ended(engine, result["vm_ended"], machine if on_vm else None), "ran_on": ran_on}

        # bounded, fail-closed extraction of the returned workspace tar (size/entry/ratio/type
        # limits) - never unbounded extractall, even for our own tar. Streamed to a file beside
        # the workspace, not held in memory: the archive of a mesh at the cell budget is most of
        # a gigabyte, and holding it (twice, as bytes and as a buffer) was the worker's peak.
        # ws holds the staged inputs, the plan and the builder's records, so a refused archive
        # must leave it untouched: safe_extract stages the members beside it and moves them over
        # only after the whole archive extracted, and an uncollected result keeps the workspace.
        import tempfile

        from meshpipeline.sandbox.safe_extract import safe_extract_tar
        # ROOM ON THIS WORKER, measured before a byte is written (every mesh: its limits are sized by
        # what was built, up to RESULT_MAX_BYTES, and a worker's disk is finite). A result that
        # cannot fit is refused in words and KEPT in the exchange - never half-written, never lost
        _room = worker_room(bucket, out_key, result, ws.parent)
        if _room is not None:
            return {**_room, "ran_on": ran_on}
        from meshpipeline.engines import bucket_files as BF
        # the files a previous result kept in the bucket, and its stand-ins, are not this result's
        BF.clear(ws)
        import time as _time
        with tempfile.TemporaryDirectory(prefix="mesh_result_", dir=str(ws.parent)) as _tmp:
            _archive = Path(_tmp) / "result.tar.gz"
            _t0 = _time.monotonic()
            bucket.blob(out_key).download_to_filename(str(_archive))
            _t1 = _time.monotonic()
            safe_extract_tar(path=_archive, dest=str(ws), limits=result_extraction_limits(result))
            # the way home's last steps, timed beside the remote's own (exchange_s, post_mesh_s)
            logger.info("%s: result home - download %.1f s, extract %.1f s, %.0f MB; remote after the "
                        "mesher %s, packing %s", engine, _t1 - _t0, _time.monotonic() - _t1,
                        _archive.stat().st_size / 1e6, result.get("post_mesh_s"), result.get("exchange_s"))
        # BIG FILES KEPT IN THE BUCKET (RUN-7): the record is the remote's word, so every object it
        # names must be one of THIS run's - else nothing it names is ever read (refused: uncollected)
        try:
            _kept = BF.read_record(ws, bucket=bucket_name, prefix=out_key)
        except BF.KeptFileError:
            BF.clear(ws)
            raise
        if _kept:
            from meshpipeline.adapters.mesh_execution.gcs_exchange import kept_reader
            # the big files this worker's own checks read come home now, unpacked to their place
            _got = BF.fetch(ws, kept_reader)
            logger.info("%s: %d big file(s) sent on their own - %.1f GB fetched, %.1f GB kept in the "
                        "bucket: %s", engine, len(_kept), _got / 1e9,
                        sum(k.bytes for k in _kept.values() if not k.fetch) / 1e9, ", ".join(sorted(_kept)))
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
        keep, why_kept = remote_left_running(str(stop), heard, bucket, out_key)
        if keep:
            # NEVER THROWN AWAY (RUN-4, 28 Oct): the cyclone's VM was deleted while it was sending
            # back 7 hours of meshing. A remote whose job was handed on - another worker owns it now,
            # or will - or that is already sending its result back, finishes: its result lands in the
            # exchange, where the job's owner collects it (application/native_submission adopts it).
            logger.warning("the remote mesh for %s is left to finish: %s", engine, why_kept)
        else:
            _stop(operation, engine=engine, why=str(stop))
        return {"rc": RC_INFRASTRUCTURE, "timed_out": False,
                "log_tail": f"{ABANDONED_MARKER} {engine}: {stop}"}
    except Exception as exc:  # noqa: BLE001 - any failure is a LOUD mesh failure, not a local run
        if isinstance(result, dict) and "rc" in result:
            return {**_uncollected(engine, result, exc), "ran_on": ran_on}
        from meshpipeline.adapters.mesh_execution.gce_vm import RULE_REFUSED, MachineRefused
        if isinstance(exc, MachineRefused):
            # RUN-16: Compute Engine refused the machine this plan needs, and no rung below it holds the plan
            # (mesh_machine.fallback): said in seconds, as never started - the engine's passes stop on it
            # (snappy drivers._stop_on_launch_failure) instead of waiting VM_START_S on each
            return {**_fail(engine, f"{type(exc).__name__}: {exc}"), "machine_refused": RULE_REFUSED,
                    "launch_failed": ("the larger machine this mesh needs is not available right now "
                                      f"({str(exc)[:200]})")}
        return _fail(engine, f"{type(exc).__name__}: {exc}")
    finally:
        if on_vm and vm_holder() and (collection_complete or isinstance(result, dict)):
            # HELD FOR ITS JOB (RUN-4): the VM's run is done, the VM is not - it waits for the job's next
            # run (a remesh takes it at once, no boot, no image pull), and the job's end releases it
            # (release_job); one whose hold goes stale (gce_vm.HOLD_STALE_S) ends itself, and the sweep deletes it.
            logger.info("mesh VM for %s kept for its job's next run (%s)", engine,
                        "its result was collected" if collection_complete else "its result was written")
        elif on_vm and (collection_complete or isinstance(result, dict)):
            # THE VM IS DONE once its result document is written - collected here or not (job 6cb2d606, 28 Oct:
            # a 107M-cell result too big to bring back was "not collected", and its 16-core VM was left billing
            # for hours): the result and its output stay in the exchange, the machine has nothing left to do.
            # A run another worker started is found by the name both derive (gce_vm.instance_name).
            done = operation
            if done is None and machine and machine.get("machine"):
                from meshpipeline.adapters.mesh_execution.gce_vm import find_vm, instance_name
                done = find_vm(instance_name(operation_key, str(machine["machine"])))
            _stop(done, engine=engine,
                  why="its result was collected" if collection_complete else "its result was written")
        handed_on = False
        if bucket is not None and collection_complete:
            # A JOB HANDED ON while its result was being collected (RUN-4): the result may be the
            # next owner's to collect (application/native_submission adopts it), so the exchange is
            # left for it - the bucket's lifecycle tidies it - and this worker's own fence refuses
            # its copy
            try:
                _why = abandonment_reason() or ""
                handed_on = bool(_why) and CANCELLED_BY_OWNER not in _why
            except Exception:  # noqa: BLE001
                handed_on = False
            if handed_on:
                logger.warning("the job was handed on while its result was collected: its exchange "
                               "is left for the job's next owner")
        if bucket is not None and collection_complete and not handed_on:
            # EXACTLY the keys this operation owns, each deleted by name. Never a prefix delete:
            # the coordinates are derived per operation key, and a prefix sweep here could take
            # another job's or another generation's exchange with it.
            #
            # The mid-run frames go with them, ON A DEPLOYMENT THAT PUBLISHES THEM. The bucket's
            # lifecycle rule would reclaim them in two days, but that rule is only applied to a
            # bucket this tooling CREATED: a reused exchange bucket has no lifecycle at all, and a
            # frame per run would accumulate there for ever. They are also worthless the moment
            # the real mesh is collected.
            #
            # GATED ON THE RUN, NOT ON THIS PROCESS'S CONFIG. It used to read the switch here,
            # which is wrong in a way that only shows up later: the worker that COLLECTS a result
            # need not be the one that dispatched it, and a flag turned off in between - or a
            # replacement worker on an older revision - would skip deleting a frame an earlier
            # worker had already published. The object then outlives the run, and on a supplied
            # exchange bucket (no lifecycle rule) it outlives everything.
            #
            # The engine is the stable property: only the snappy family can publish a frame at
            # all, it is fixed for the life of the run, and it travels with the result rather than
            # with whoever picks it up. So every snappy run pays one tolerated NotFound delete and
            # no other engine pays anything.
            if _can_publish_frames(engine):
                from google.api_core.exceptions import NotFound as _NotFound

                from meshpipeline.artifact_keys import PARTIAL_STAGES, partial_key_beside
                for _k in (partial_key_beside(out_key, _s) for _s in PARTIAL_STAGES):
                    try:
                        bucket.blob(_k).delete()
                    except _NotFound:
                        pass
                    except Exception as _exc:  # noqa: BLE001 - best-effort; the run succeeded
                        logger.warning("exchange cleanup failed for a mid-run frame of %s (%s) - "
                                       "the object remains and the bucket lifecycle reclaims it",
                                       engine, type(_exc).__name__)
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
