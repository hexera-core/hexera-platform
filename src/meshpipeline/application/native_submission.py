# Responsibility: Let at most one worker submit a native mesh run, and say honestly what became of it.
# Owns: the ownership precondition, the claim decision, and the disposition recorded for its outcome.
# Boundaries: it decides and records; the provider call itself belongs to the executor it wraps.
# Collaborates with: execution_fence.py for the ownership a claim needs, and native_submission_repository.py to hold it.
from __future__ import annotations

import hashlib
import logging
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from meshpipeline.contracts.mesh_execution import RC_INFRASTRUCTURE, abandonment_watch

logger = logging.getLogger(__name__)

#: How often a run waiting on its remote mesh asks the database whether the job is still its own.
#: A cancel is noticed within this plus one 10-second poll; one primary-key read per half minute
#: per running mesh is nothing beside the execution it can stop.
OWNERSHIP_RECHECK_SECONDS = 30.0



@runtime_checkable
class ProviderMeshExecutor(Protocol):
    # The INNER contract: the same call, plus the operation identity, because the provider
    # exchange must land in a namespace a replacement worker can re-derive.
    def run(self, workspace: Any, *, engine: str, timeout: int,
            operation_key: str) -> dict: ...


def workspace_digest(workspace: Any) -> str:
    # THE BUNDLE, not the path: sorted relative names and their content hashes. Stored with the
    # claim so a replay that would upload different content is refused as an identity conflict
    # rather than quietly overwriting the accepted operation's input.
    #
    # "The bundle" is what is UPLOADED, so when the workspace declares its submission payload
    # (contracts.mesh_execution.NATIVE_PAYLOAD_FACT) the digest covers exactly the files the
    # executor's archive carries - resolved by the same enumerator, so the two scopes cannot
    # drift. That is also what makes a replayed pass deterministic: hashing every file in the
    # attempt's shared workspace made the digest depend on the PREVIOUS pass's collected
    # outputs and on anything written after dispatch, content the submission never uploads -
    # an honest replay would have been refused as an identity conflict over bytes the provider
    # never saw. No declaration means every file, exactly the old behaviour.
    from meshpipeline.contracts.mesh_execution import submission_payload_files
    root = Path(workspace)
    payload = submission_payload_files(root)
    from meshpipeline.contracts.mesh_execution import NATIVE_LOGS_DIR
    # the kept logs of earlier runs are never part of what is submitted (contracts/mesh_execution)
    files = payload if payload is not None else sorted(
        p for p in root.rglob("*") if p.is_file() and NATIVE_LOGS_DIR not in p.relative_to(root).parts)
    parts = [
        f"{path.relative_to(root)}:{hashlib.sha256(path.read_bytes()).hexdigest()}"
        for path in files
    ]
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def abandonment_watch_for(own: Any, *, recheck_seconds: float = OWNERSHIP_RECHECK_SECONDS,
                          clock: Callable[[], float] = time.monotonic) -> Callable[[], str | None]:
    """The question the provider's poll loop asks between polls: should this run stop waiting?

    Yes when the worker is shutting down (its job is handed back and runs again elsewhere, so this
    run's result would never be read), and yes when the job is no longer this worker's: the
    owner's cancel clears the worker token (persistence/lease.evict_owner), a takeover rotates it,
    and the reaper ends the status. The cancel itself never waits on any of this - it is already
    durable when the worker notices.

    The drain mark is in memory and read every time; ownership is a database read, taken at most
    every `recheck_seconds`. A read that fails is "keep waiting", never "stop": it is logged, the
    next one may answer, and the fence still refuses the result of a run that truly lost its job.
    """
    from meshpipeline.contracts.worker_drain import drain_requested
    from meshpipeline.persistence.repositories import native_submission_repository as claims

    checked_at: float | None = None

    def reason() -> str | None:
        nonlocal checked_at
        if drain_requested():
            return "the worker is shutting down; the job is being handed back to run elsewhere"
        now = clock()
        if checked_at is not None and now - checked_at < recheck_seconds:
            return None
        checked_at = now
        try:
            owned = claims.still_owned(job_id=own.job_id,
                                       execution_generation=own.execution_generation,
                                       worker_token=own.worker_token)
        except Exception as exc:  # noqa: BLE001 - see the docstring: unanswered means keep waiting
            logger.warning("could not check whether job %s is still this worker's (%s) - still "
                           "waiting on its mesh", own.job_id, type(exc).__name__)
            return None
        return None if owned else "the job was cancelled, or is no longer this worker's to run"

    return reason


def _infrastructure_failure(engine: str, detail: str) -> dict:
    logger.error("native submission unresolved for %s: %s", engine, detail)
    return {"rc": RC_INFRASTRUCTURE, "timed_out": False,
            "log_tail": f"[CLOUD_RUN_FAILED] {engine}: {detail}"}


def attempt_scoped_operation(workspace: Any) -> str:
    """The semantic operation for THIS planned attempt - and THIS meshing pass of it, when the
    workspace records one.

    The identity used to be job + generation alone, which encodes "one native submission per
    generation". The builder, meanwhile, re-plans within a generation: a failed gate produces a
    new plan in a new attempt_N workspace, whose digest no longer matches the claim from attempt
    one, and the claim answers identity_conflict. Every retry therefore died before dispatch -
    the whole retry ladder was dead by construction, and it turned each recoverable rejection
    into a terminal job.

    The attempt index is part of the operation's identity in the same sense the generation is:
    attempt 2 is attempt 2 on every replay, because the builder numbers attempts itself and a
    replacement worker never resumes another's - it acquires a new generation. So scoping the
    identity per attempt keeps every guarantee, per attempt: the same attempt still cannot submit
    twice (same key, digest compared), a stale worker is still refused by the ownership predicate,
    and total spend stays bounded by the attempt cap the graph already enforces.

    The SAME collapse then re-appeared one level down. The deterministic snappy driver runs
    several planned meshing passes inside one attempt - plan, mesh, judge, re-plan - all in the
    attempt's single workspace, so the attempt-scoped identity made pass 2's revised case a
    "different payload" for pass 1's claim: every pass after the first was refused before
    dispatch as an identity conflict, and the driver's whole repair ladder was dead by
    construction again. The pass index therefore joins the identity by the same argument the
    attempt did: the driver numbers passes from its own control flow, so a re-executed node
    re-derives the same number for the same pass - a replay of pass 2 is pass 2 and
    deduplicates, while a revised plan is pass 3 and claims a run of its own, still bounded by
    the pass cap the driver already enforces. The driver records the pass in the workspace
    (contracts.mesh_execution.note_native_pass) because the workspace is the only thing that
    crosses this seam.

    An engine with no driver records no pass, and the same collapse hit it a third time: the
    shared builder tool loop (cfMesh, gmsh, the multi-region engine) is told to change the case
    and run_mesh again within the attempt, and that second run was refused as a conflicting replay
    of the first. For such a workspace the run number the run_mesh seam counts
    (contracts.mesh_execution.NATIVE_RUN_FACT) joins the identity from the SECOND run on. The
    first run keeps the attempt-scoped identity unchanged, so a claim made before this rule still
    names the same operation.

    A workspace that names no attempt and records no pass keeps the generation-scoped identity -
    exactly the old behaviour, fail closed.
    """
    from meshpipeline.contracts.mesh_execution import read_native_pass, read_native_run
    from meshpipeline.persistence.repositories.native_submission_repository import (
        NATIVE_MESH_SUBMISSION,
    )

    m = re.fullmatch(r"attempt_(\d+)", Path(workspace).name)
    operation = (NATIVE_MESH_SUBMISSION if m is None
                 else f"{NATIVE_MESH_SUBMISSION}:attempt_{int(m.group(1))}")
    pass_index = read_native_pass(workspace)
    if pass_index is not None:
        operation = f"{operation}:pass_{pass_index}"
    else:
        run_index = read_native_run(workspace)
        if run_index is not None and run_index > 1:
            operation = f"{operation}:run_{run_index}"
    # THE MACHINE joins the identity when the run is sent to a VM (contracts/mesh_machine): the SAME
    # pass run again one machine up (RUN-3, out of memory) or off the Cloud Run wall (RUN-5) is a
    # run of its own, never a replay of the run that ran out of memory or time - a replay would
    # collect that run's result again instead of meshing. A Cloud Run run keeps its old identity.
    from meshpipeline.contracts import mesh_machine
    machine = mesh_machine.read(workspace) or {}
    if machine.get("where") == "gce" and machine.get("machine"):
        operation = f"{operation}:on_{machine['machine']}"
    return operation


class ClaimingMeshExecutor:
    # THE SUBMISSION AUTHORITY, wrapped around whichever provider executor is composed. It holds
    # the one rule the crash window needs: a worker may contact the provider only if it created
    # the claim. A replacement that finds an existing claim never submits again - it reuses what
    # is durably known, or says plainly that the outcome is not known.

    def __init__(self, inner: ProviderMeshExecutor) -> None:
        self._inner = inner

    def run(self, workspace: Any, *, engine: str, timeout: int) -> dict:
        from meshpipeline.application import execution_fence as fence
        from meshpipeline.persistence.repositories import (
            native_submission_repository as claims,
        )

        own = fence.current_ownership()
        if own is None:
            # FAIL CLOSED. Without ownership there is no operation identity, so there is no claim
            # to make this submission at-most-once and no namespace of its own to exchange
            # through - every unowned run would share one set of object keys and overwrite the
            # next. The composition root installs this authority around the Cloud Run executor and
            # nothing else, so reaching here means a caller escaped the ownership binding, which
            # is a fault to report rather than a mesh to launch.
            return _infrastructure_failure(
                engine, "no execution ownership is bound, so this run cannot claim an operation "
                        "identity; it will not be submitted")

        digest = workspace_digest(workspace)
        operation = attempt_scoped_operation(workspace)
        outcome = claims.claim(job_id=own.job_id, execution_generation=own.execution_generation,
                               worker_token=own.worker_token, engine=engine,
                               payload_digest=digest, semantic_operation=operation)

        if outcome.result is claims.ClaimResult.existing_accepted:
            # ALREADY SUBMITTED, durably. The provider is working under the same deterministic
            # coordinates, so continue reading from them rather than starting a second run.
            logger.info("native submission already accepted for job %s generation %s - reusing "
                        "operation %s", own.job_id, own.execution_generation,
                        outcome.provider_reference)
            collect = getattr(self._inner, "collect", None)
            if collect is None:
                return _infrastructure_failure(
                    engine, "a previous worker's submission was accepted and this executor "
                            "cannot collect its result without submitting again")
            with abandonment_watch(abandonment_watch_for(own)):
                return collect(workspace, engine=engine, timeout=timeout,
                               operation_key=outcome.operation_key)

        if outcome.result is claims.ClaimResult.existing_failed:
            return _infrastructure_failure(
                engine, f"a previous worker's submission failed definitively "
                        f"({outcome.failure_class})")

        if outcome.result is not claims.ClaimResult.acquired:
            # `claimed`, `indeterminate`, an identity conflict, or a superseded worker. None of
            # them may submit, and none of them may report success: the honest answer is that the
            # outcome is not known here.
            return _infrastructure_failure(engine, outcome.detail or str(outcome.result))

        # A FINISHED MESH FROM AN EARLIER GENERATION IS COLLECTED, NOT MESHED AGAIN.
        #
        # The branch above catches the case the operation key was designed for: the SAME
        # generation claimed twice, where the coordinates are identical and the result is simply
        # read. It cannot catch the case that actually happens. `persistence/lease.claim_execution`
        # raises the generation whenever a DIFFERENT execution takes over, and a worker whose
        # child died is always a different execution - so the replacement arrives here with a
        # fresh generation, a fresh key, an empty namespace, and no way to see the finished mesh
        # waiting under its predecessor's.
        #
        # MEASURED, JOB 93e92d71 (2026-12-13). Generation 1 meshed the customer's cold plate on a
        # n2-highmem-32 for 2 h 32 min, uploaded a 5.05 GiB output with rc 0 - both regions
        # checkMesh-clean, the interface conformal to 6.6e-16 - and the worker collecting it died
        # on a SIGSEGV. Generation 2 then meshed the same `payload_digest` on a second VM for
        # another 2 h 32 min and was thrown away the same way. The customer was told "the machine
        # running this job stopped before it finished", which no machine did. Five hours of
        # meshing, two finished meshes, nothing delivered.
        #
        # THE IDENTITY IS THE WHOLE GUARD. `prior_identical_operations` matches on job, semantic
        # operation (which carries attempt, pass and machine class), engine AND payload digest, so
        # a reused result is one that was asked for with the same bytes, the same engine and the
        # same intent. `finished_mesh_waiting` then requires BOTH exchange objects to be present
        # and the stored rc to be 0. A predecessor that failed, was half-cleaned, or meshed
        # anything else is not reused and this submits exactly as it did before.
        #
        # WHAT THE IDENTITY DOES NOT COVER, said plainly rather than left to be discovered: the
        # mesh IMAGE and the engine settings carried as container environment. Deploy a new image
        # between a job's first attempt and its replacement and the replacement delivers the mesh
        # the OLD image built. That is accepted rather than guarded, for one reason - the
        # delivered record is not silent about it. The result document being collected is the
        # predecessor's own, and it carries `reproducibility.image`, so the artifact says which
        # build made it whatever this code does. The reuse is logged with that build named, so an
        # operator reading either end sees the same answer. Guarding it instead would mean asking
        # the provider for the job's current image on every submission, which is a network call
        # on the path that must not fail.
        #
        # THE CLAIM ROW STAYS `claimed` ON THIS PATH, and that is a known leak, not an oversight.
        # The four dispositions the schema admits are claimed, accepted, indeterminate and failed
        # (models.py check constraint); `accepted` means a provider took a submission and is
        # additionally required to carry a unique provider_reference, and `indeterminate` means a
        # submission may have reached a provider. Nothing was submitted here, so both would be
        # untrue, and inventing a reference to satisfy the constraint would put a value no
        # provider issued into a uniquely-indexed column every reader treats as the provider's.
        # Recording this honestly needs a fifth disposition and a migration; until then the row
        # is left as it is and the warning below is the record.
        #
        # IT IS NEVER A REASON NOT TO MESH. Every step degrades to submitting: no `collect` on the
        # executor, no predecessors, a storage error, an unreadable document.
        _collect = getattr(self._inner, "collect", None)
        _waiting = getattr(self._inner, "finished_mesh_waiting", None)
        if _collect is not None and _waiting is not None and own.execution_generation > 1:
            try:
                _priors = claims.prior_identical_operations(
                    job_id=own.job_id, execution_generation=own.execution_generation,
                    engine=engine, payload_digest=digest, semantic_operation=operation)
            except Exception as exc:  # noqa: BLE001 - an optimisation, never a blocked run
                logger.info("could not look for an earlier finished mesh for job %s (%s); "
                            "submitting as usual", own.job_id, type(exc).__name__)
                _priors = []
            for _key, _prior_gen in _priors:
                if not _waiting(_key):
                    continue
                logger.warning(
                    "job %s generation %s was about to mesh a payload generation %s already "
                    "holds a finished mesh for; collecting that instead of meshing it again "
                    "(operation %s - the mesh it returns is the one THAT generation built, and "
                    "its own result document names the image)",
                    own.job_id, own.execution_generation, _prior_gen, _key[:12])
                with abandonment_watch(abandonment_watch_for(own)):
                    return _collect(workspace, engine=engine, timeout=timeout,
                                    operation_key=_key)

        try:
            # THE WATCH the provider waits under: a run whose job was cancelled, moved or ended
            # stops waiting and stops its execution, instead of paying for a mesh nobody reads.
            with abandonment_watch(abandonment_watch_for(own)):
                result = self._inner.run(workspace, engine=engine, timeout=timeout,
                                         operation_key=outcome.operation_key)
        except Exception as exc:  # noqa: BLE001 - classified below, never swallowed
            if _is_indeterminate(exc):
                # The request may have reached the provider. Recording that is the whole point:
                # a replacement must not decide for itself that nothing was submitted.
                claims.mark_indeterminate(
                    job_id=own.job_id, execution_generation=own.execution_generation,
                    worker_token=own.worker_token, failure_class=type(exc).__name__,
                    semantic_operation=operation)
                return _infrastructure_failure(
                    engine, "the submission may have been accepted and its acknowledgement was "
                            "lost; it will not be resubmitted automatically")
            claims.mark_failed(job_id=own.job_id,
                               execution_generation=own.execution_generation,
                               worker_token=own.worker_token,
                               failure_class=type(exc).__name__,
                               semantic_operation=operation)
            raise
        else:
            reference = str(result.get("provider_reference", "") or "")
            if reference:
                claims.mark_accepted(
                    job_id=own.job_id, execution_generation=own.execution_generation,
                    worker_token=own.worker_token, provider_reference=reference,
                    semantic_operation=operation)
            else:
                # The executor completed without naming an operation - a local runner, or a
                # provider whose reference we could not read. Neither may be recorded as accepted.
                claims.mark_indeterminate(
                    job_id=own.job_id, execution_generation=own.execution_generation,
                    worker_token=own.worker_token, failure_class="no_provider_reference",
                    semantic_operation=operation)
            return result


def _is_indeterminate(exc: BaseException) -> bool:
    from meshpipeline.contracts.mesh_execution import SubmissionIndeterminate
    return isinstance(exc, SubmissionIndeterminate)
