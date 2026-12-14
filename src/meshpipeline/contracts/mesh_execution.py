# Responsibility: Declare how a mesh job is executed, wherever it runs.
# Owns: the outer executor Protocol, its process-wide binding, the error kinds a caller must tell apart, and the abandonment watch.
# Boundaries: a Protocol and its binding; the local and Cloud Run implementations live in adapters/mesh_execution/.
from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Protocol, runtime_checkable

logger = logging.getLogger(__name__)

#: The infrastructure failure the product already speaks. A run whose submission cannot be
#: resolved is not a mesh verdict and not a success - it is the same class of outcome as the
#: provider being unreachable, and the builder already knows how to report it.
#:
#: It lives HERE, with the other error kinds a caller must tell apart, because both sides of the
#: exchange need the same number: application/ returns it, and engines/ has to recognise it to
#: avoid describing an infrastructure fault as a geometry one. engines/ may not import
#: application/, so a constant only application/ owned forced that edge.
RC_INFRASTRUCTURE = -3

#: A run that WAS dispatched and did not come back within its time limit. Not an outage and not
#: a crash: the mesh was too big or too slow for the budget, and the one repair is a SMALLER mesh.
#: It always travels with timed_out=True, which every judge reads before the exit code, and it is
#: the code a local stage timeout already reports (engines/snappy/parallel_stages). It lives here
#: beside RC_INFRASTRUCTURE because the two used to be one: a remote run that outlived the
#: worker's deadline was reported as -3, "the mesh run never started", and the planner was told
#: to resubmit the same plan - which ran out of time again (job 470c3eb9, 2 x 50 minutes).
RC_TIMED_OUT = -1

#: A run REFUSED before launch because the written case does not build the patches the user
#: approved (engines/case_contract.py). Not a mesh verdict and not an outage: nothing ran.
RC_CASE_CONTRACT = -5

#: A run REFUSED before launch because an EARLIER ATTEMPT of this run already ran exactly this
#: case to a verdict (agents/builder/rerun_guard). Like RC_CASE_CONTRACT it is not a mesh verdict
#: and not an outage: nothing ran, and nothing was spent.
RC_IDENTICAL_RERUN = -6

#: The tag an RC_INFRASTRUCTURE result's log opens with when the run NEVER STARTED (the remote
#: runner could not be dispatched or polled). RC_INFRASTRUCTURE alone does not say that: a run
#: whose output could not be collected ran, and snappyHexMesh's own stage verdict reports -3 for a
#: run that ran and left no valid mesh. Only this tag, or a run that raised, is the outage; it
#: lives here because the adapter writes it and the executor's account reads it.
RUN_NOT_STARTED_TAG = "[CLOUD_RUN_FAILED]"

#: The tag an RC_INFRASTRUCTURE result's log opens with when the run FINISHED but its result could
#: not be brought back. The mesher ran; what failed is the return trip - ours, not the case's.
RUN_UNCOLLECTED_TAG = "[CLOUD_RUN_RESULT_UNCOLLECTED]"

#: THE WORKER <-> MESH JOB CONTRACT: what the worker puts in the submitted workspace and the mesh
#: job's runner reads (the plan files, INPUT_URI/OUTPUT_URI/ENGINE/TIMEOUT, the result document
#: and the returned archive). BUMP IT BY HAND when either side changes that shape. The worker sends
#: its number with every run (MESH_CONTRACT_ENV); a mesh job that speaks another does not mesh: it
#: answers with a PLATFORM_UPDATING result, and the worker waits and submits again
#: (application/platform_contract has the API <-> worker half, 25 Oct).
MESH_EXCHANGE_VERSION = 1
MESH_CONTRACT_ENV = "HEXERA_MESH_CONTRACT"

#: THE SUBMITTING SIDE'S CELL BUDGET, carried to the mesher as one more per-run container
#: override, beside INPUT_URI / OUTPUT_URI / ENGINE / TIMEOUT / MESH_CONTRACT_ENV.
#:
#: WHY ANYTHING IS CARRIED AT ALL. `engines/return_scope` decides, on the MESHER's side, what to
#: leave out of the workspace so the archive fits the ceiling the CALLER will extract it under.
#: That ceiling is `sandbox/result_limits.result_extraction_limits`, which is CELL_HARD_LIMIT
#: cells at a rate - and CELL_HARD_LIMIT is `optional_env("CELL_HARD_LIMIT", "8000000")` read from
#: the SUBMITTING side's settings, which the mesh VM is never passed. So the VM ran the whole
#: calculation off the 8,000,000 default while the side that would really do the extracting ran
#: off whatever the operator had set.
#:
#: MEASURED, job 0ff6f9e5, 2026-11-16, on a 283,410,955-cell plate:
#:
#:     max(536870912, 8e6 x 100, min(283410955, 16e6) x 200) = 3,200,000,000   on the VM
#:     283410955 x 200                                       = 56,682,191,000  at home
#:
#: 17.7 times larger. The VM gave up the 10,366,611,525-byte fluid interior to get under a ceiling
#: that was never the real one, its own record says "fits": false because the prune did not even
#: work, and the 11.4 GB archive was then sent and accepted anyway. The interior was deleted for
#: nothing, and with it the only artifact the conjugate review can reach a verdict from.
#:
#: WHAT IS CARRIED IS THE BUDGET, NOT A FINISHED CEILING. The real number also depends on how many
#: cells the mesh HAS, which only the mesher knows once it is done; a ceiling computed here, before
#: the mesh exists, is the 800 MB floor and nothing more. Given the budget the mesher runs the SAME
#: function with the one input it was missing, so there is no second copy of the formula to drift.
#:
#: WHY ON THE INVOCATION CHANNEL AND NOT IN THE WORKSPACE. It was first carried as a file written
#: into the submission tar at archive time. That tar is the case plus the declared facts and
#: nothing else: `submission_payload_files` enumerates it, and
#: `application/native_submission.workspace_digest` hashes exactly what that enumerator returns,
#: so the uploaded bytes and the submission's identity are one set BY CONSTRUCTION
#: (tests/unit/platform/test_submission_payload_scope). A synthesised member broke that in both
#: directions - bytes in the archive the identity never saw, and an identity that would have had
#: to change whenever an operator changed a setting the case knows nothing about. This is the
#: submitting side's CONFIGURATION, so it rides where this side's other configuration already
#: rides: one more container override, like TIMEOUT.
#:
#: NON-FATAL EITHER WAY. Without it the mesher computes its own ceiling exactly as it did before,
#: which is the behaviour this improves on - so a dispatcher that cannot work the number out sends
#: the run anyway rather than losing it.
RETURN_BUDGET_ENV = "HEXERA_RETURN_CELL_BUDGET"  # noqa: S105 - an env var name, not a credential

#: THE TWO LAYER KNOBS RIDE THE SAME SEAM, and their names live here for the same reason
#: RETURN_BUDGET_ENV does: the submitting side writes each as one more `-e` and one more
#: instance-metadata key, the mesher reads it, and one spelling has to be shared by both sides
#: without either adapter importing the engine. `engines/cfmesh_conjugate/layers` re-exports them
#: so a reader of that module still finds the name beside the knob it configures.
#:
#: THE PARSE IS NOT HERE, and that is the one place these differ from the cell budget.
#: `parse_cell_budget` is a pure "positive whole number" parse with nothing engine-specific in it.
#: These two are not: an angle is valid on 0..180 because that is what OpenFOAM reads as an angle
#: between two face normals, and an iteration count must be STRICTLY ABOVE `nRelaxedIter` or
#: snappyLayerDriver's `iteration < nRelaxedIter ? motionDict : motionDict.subDict("relaxed")`
#: never selects the relaxed sub-dictionary and the relaxed block becomes dead text. Both of those
#: are engine knowledge, and `contracts/` must not import an engine to hold it - so the validation
#: stays in `layers` with the measured tables that justify each bound, and only the READ moves,
#: to `runtime.mesh_invocation`. See `mesh_invocation.carried_layer_feature_angle`.
LAYER_FEATURE_ANGLE_ENV = "HEXERA_LAYER_FEATURE_ANGLE"  # noqa: S105 - an env var name
LAYER_ITER_ENV = "HEXERA_LAYER_ITER"  # noqa: S105 - an env var name

#: THE PINNED SNAPPY RANK COUNT RIDES THE SAME SEAM, and THIS BRANCH is what had to be fixed.
#: `engines/determinism.MESH_SNAPPY_RANKS` is read inside the mesh container, and until the commit
#: named under SNAPPY_HARD_MAX_RANKS nothing ON THIS BRANCH put it there: `gce_vm.instance_body`
#: wrote no such metadata key and the startup script's `docker run` passed no such `-e`.
#:
#: THAT WAS A FORK GAP, NOT A PRODUCT GAP, and the earlier wording here said otherwise. `origin/main`
#: has carried the knob on the GCE VM route since df21f8c15 (2026-11-05, PR #409), which wrote the
#: `mesh-snappy-ranks` metadata key and the matching `-e`; 28a8f34c1 (2026-11-19, PR #487) repacked
#: it into main's single `mesh-run` attribute and it has shipped that way since. This branch forked
#: on 2026-10-26, before either, and never picked the carrier up - so the comment under
#: SNAPPY_HARD_MAX_RANKS calling its own experiment "runnable today with no code change because a
#: pinned MESH_SNAPPY_RANKS is not capped" was TRUE of main all along, and false only here.
#:
#: ONE SPELLING, SO THE MERGE RESOLVES TO ONE KEY. The branch first called the attribute
#: `snappy-ranks`; it is `mesh-snappy-ranks` now, which is main's name. Two spellings of one
#: variable - two metadata keys and two `-e` flags for one knob - is the exact defect this seam
#: exists to prevent, and the merge is where it would have landed. `gce_vm` writes the key only
#: when a pin exists while main writes it unconditionally (empty string when nothing is pinned);
#: both shapes work - main has written the empty-value one since 2026-11-05 - and either way the
#: merge is one key.
#:
#: THE VARIABLE IS SPELLED THE SAME ON BOTH SIDES OF THE WIRE, unlike the three above, and that is
#: deliberate: the mesher-side reader is `determinism`'s own module-level `optional_env`, which
#: spells `MESH_SNAPPY_RANKS` and is a declared entry of `settings/inventory.py`. A HEXERA_-prefixed
#: carrier would be a second spelling of one variable. This constant is the seam's written record of
#: that one name, and the only thing that reads it is the test which asserts it equal to BOTH
#: determinism's own module-level literal and the `-e` in the startup script
#: (tests/unit/platform/test_a_pinned_snappy_rank_count_reaches_the_vm) - a three-way agreement that
#: no production reader of its own could give it, because each side must spell the name literally
#: for `devtools/quality/config_inventory.py` to resolve it from the syntax tree.
#:
#: NO PARSE HERE, for the reason the two layer knobs give: the bound is engine knowledge
#: (`determinism._int_or_none` takes a whole number at or above 1 and raises ConfigurationError
#: otherwise) and `contracts/` must not import an engine to hold it. A value this side cannot
#: parse is therefore one the container refuses at import - the same refusal an operator would
#: have got setting it locally, and never a quiet fallback to an unpinned run. Main carries a
#: malformed pin to the VM verbatim as well, so refusing one at submit would be a divergence
#: across the merge for the sake of one wasted VM boot; it is not worth that.
SNAPPY_RANKS_ENV = "MESH_SNAPPY_RANKS"  # noqa: S105 - an env var name


def submitting_cell_budget() -> int | None:
    """This process's own cell budget, as the value to carry to a mesher - or None when it cannot
    be read, in which case nothing is carried and the mesher computes its own ceiling as before.

    The two routes that dispatch a mesh (adapters/mesh_execution/cloud_run_client and .../gce_vm)
    both carry it, one through `containerOverrides` and one through instance metadata, and both
    take the number from here so there is one spelling of what "the budget" is. The settings
    import is inside the function: `contracts/` keeps its module-level imports neutral, and the
    two adapters that call this must not have to import each other to agree on a number.
    """
    try:
        import meshpipeline.settings.policy as polcfg
        budget = int(polcfg.CELL_HARD_LIMIT)
    except Exception:                     # noqa: BLE001 - a setting we cannot read is not carried
        logger.warning("could not read the cell budget to carry to the mesher; it will compute "
                       "its own return ceiling", exc_info=True)
        return None
    return budget if budget > 0 else None


def submitting_layer_feature_angle() -> str:
    """This process's own layer feature angle, as the value to carry to a mesher - "" when nothing
    is configured, in which case nothing is carried and the mesher keeps its shipped 120.

    THE SUBMITTING HALF of `runtime.mesh_invocation.carried_layer_feature_angle`, and the same
    division `submitting_cell_budget` above draws: this side reads THIS side configuration and
    writes it onto the machine, the mesher side reads what was written. Two reasons it cannot
    stay in the adapter that writes it: `adapters/` may not import `runtime/`
    (tests/unit/hygiene/test_architecture_boundaries.test_adapters_never_import_runtime), and no
    production module may take a developer setting straight from the environment
    (tests/unit/settings/test_product_mode_authority). So the read goes through the settings
    loader, from the module where the name already lives. The settings import is inside the
    function for the reason `submitting_cell_budget` gives: `contracts/` keeps its module-level
    imports neutral.

    THE NAME IS SPELLED OUT AS A LITERAL rather than passed as `LAYER_FEATURE_ANGLE_ENV`, and
    that is forced, not careless: `devtools/quality/config_inventory.py` resolves every read from
    the syntax tree, so a name handed to the loader as a variable is an UNRESOLVED DYNAMIC
    CONSUMER and fails the full configuration certification. The literal is also what makes the
    name DECLARABLE - it is `HEXERA_LAYER_FEATURE_ANGLE` in `settings/inventory.py`, which is
    what the certifier demands of every read it can see. The two spellings cannot drift apart
    unnoticed: `tests/unit/settings/test_a_per_run_knob_is_read_where_per_run_knobs_are_read`
    sets `LAYER_FEATURE_ANGLE_ENV` and asserts the value reaches the instance metadata.

    READ AT SUBMIT TIME, not at import: an operator who changes the variable between two runs of
    one process gets the value they set, which is the behaviour this had when the adapter read
    `os.environ` itself.

    STRIPPED AND OTHERWISE RAW, exactly as the mesher-side reader returns it. The engine owns the
    bound (0..180 is what OpenFOAM reads as an angle between two face normals) and the default
    (120), and judging either here would put it in two places. An empty answer therefore means
    "carry nothing": a metadata key present with an empty value is a different thing, and it is
    the one shape the mesher must not be sent.
    """
    from meshpipeline.settings.env import optional_env
    return optional_env("HEXERA_LAYER_FEATURE_ANGLE", "").strip()


def submitting_snappy_ranks() -> str:
    """This process's own pinned snappy rank count, as the value to carry to a mesher - "" when
    nothing is pinned, in which case nothing is carried and the mesher sizes its ranks from the
    job's CPU quota exactly as before.

    THE SAME SHAPE AS `submitting_layer_feature_angle` ABOVE, and for the same three reasons: an
    adapter may not import `runtime/`, no production module may take a developer setting straight
    from the environment, and the name is spelled out as a LITERAL because
    `devtools/quality/config_inventory.py` resolves every read from the syntax tree and a name
    handed to the loader as a variable is an unresolved dynamic consumer. The literal is the
    declared entry `MESH_SNAPPY_RANKS` of `settings/inventory.py`, which is also what the mesher
    side reads, so the two sides cannot drift apart.

    MAIN DOES NOT GO THROUGH A HELPER: `origin/main`'s `gce_vm.run_metadata` reads
    `determinism.MESH_SNAPPY_RANKS` directly, inside a try/except, and that works. This function
    is kept anyway, and the difference is not style. An attribute read of an engine's
    already-resolved value is invisible to `config_inventory`, which only counts reads it can
    resolve through an APPROVED_READERS call (`optional_env`, `bool_env`) with a literal name, and
    to `tests/unit/settings/test_product_mode_authority`, which polices where settings may be read
    at all; a declared catalogue entry whose only submit-side consumer is an attribute read has no
    visible reader on that side. Going through the loader here keeps the submitting read on the
    certified path, in the module that already owns the other three carried names.

    READ AT SUBMIT TIME, not at import, which is the second difference from main and from the
    mesher's own reader: `determinism` resolves `MESH_SNAPPY_RANKS` once at import, so an operator
    who sets it after the worker started gets it carried to the next VM while the worker's own
    local meshes stay unpinned. That is the right way round - the pin is for the machine the mesh
    is built on - and it is what lets ONE worker process dispatch a rank sweep at several values.
    It is not a claim that the sweep needs no restart: a containerised worker takes its
    environment at container start (docker-compose.yml forwards `.env` into this service and
    interpolates `MESH_SNAPPY_RANKS` on top of it), so changing the value there is still that
    worker's restart.

    STRIPPED AND OTHERWISE RAW. "" means carry nothing. An absent metadata key and a key present
    with an empty value both end as an empty variable in the container, which
    `determinism._int_or_none` reads as no pin - main ships the empty-value shape on every
    unpinned dispatch - so this is a choice about which bytes an unpinned run submits, not a
    correctness bound: `gce_vm` omits the key, which leaves an unpinned body byte-identical to
    what this branch submitted before the pin existed.
    """
    from meshpipeline.settings.env import optional_env
    return optional_env("MESH_SNAPPY_RANKS", "").strip()


def parse_cell_budget(raw: object) -> int | None:
    """One carried cell budget, parsed. `None` when nothing usable was carried.

    FAIL CLOSED, and that is the whole of the error handling: anything that is not a positive
    whole number reads as "nothing was carried", and the mesher computes its own ceiling as
    before. A budget read as 0 would price the ceiling at its floor and give up every optional
    file in the workspace, which is the exact damage this exists to stop.

    THE READ ITSELF IS NOT HERE, and that is deliberate. This value arrives as a per-run
    container argument, so the module that may reach for it is the one that owns per-run
    container arguments - `runtime.mesh_invocation`, which is named in the settings authority's
    approved loaders for exactly that reason. A contract that read `os.environ` would be a
    production module taking a developer setting straight from the environment, which
    `tests/unit/settings/test_product_mode_authority` refuses by design. So the parse lives here
    beside the variable's name and the read lives there; see `mesh_invocation.carried_cell_budget`.
    """
    try:
        n = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


#: The result-document key, and the log tag, of a run the mesh job refused for that reason.
PLATFORM_UPDATING_KEY = "platform_updating"
PLATFORM_UPDATING_TAG = "[PLATFORM_UPDATING]"


#: The workspace fact naming WHICH planned meshing pass of the current attempt the next native
#: submission belongs to. An engine driver runs several plan->mesh->judge passes inside one
#: attempt, all in the attempt's one workspace, and the submission authority sees nothing but
#: that workspace - so the pass index crosses the seam the same way the attempt does: recorded
#: in the workspace, read back where the operation identity is composed. It lives HERE for the
#: same reason RC_INFRASTRUCTURE does: engines/ writes it and application/ reads it, engines/
#: may not import application/, and two spellings of one file name is how the two sides stop
#: describing the same pass.
NATIVE_PASS_FACT = ".native_pass"  # noqa: S105 - a workspace file name, not a credential

#: HOW MANY NATIVE RUNS this process has sent from each workspace (run_mesh, below). Only an
#: engine DRIVER numbers its passes (NATIVE_PASS_FACT); an engine meshed by the shared builder tool
#: loop - cfMesh, gmsh, the multi-region engine - records none, yet its builder is told to change
#: the case and call run_mesh again inside the same attempt. Without a number of its own, that
#: second run carried the first run's identity with a different payload, and the submission
#: authority refused it as an identity conflict: every in-attempt retry of those engines died as
#: "[CLOUD_RUN_FAILED] ... the same identity cannot describe two different runs".
#:
#: Counted by the seam every engine passes, so no engine has to remember to keep it, and kept in
#: the process rather than the workspace: the workspace's bytes are the submission's identity, so
#: a count written there would change the digest of the very run it numbers. It is never reset by
#: a new attempt record (open_native_record): an infrastructure replay of the same attempt is a new
#: run and gets the next number. A new process starts again at 1, and a new process is a new
#: execution generation, whose identities are its own anyway.
_NATIVE_RUN_COUNTS: dict[str, int] = {}


def note_native_run(workspace: Any) -> int:
    """Count one more native run sent from this workspace and return its number (1-based)."""
    key = _key(workspace)
    n = _NATIVE_RUN_COUNTS.pop(key, 0) + 1
    _NATIVE_RUN_COUNTS[key] = n
    while len(_NATIVE_RUN_COUNTS) > _NATIVE_RUNS_KEPT:
        _NATIVE_RUN_COUNTS.pop(next(iter(_NATIVE_RUN_COUNTS)))
    return n


def read_native_run(workspace: Any) -> int | None:
    """The number of the native run being sent from `workspace` now; None before the first."""
    return _NATIVE_RUN_COUNTS.get(_key(workspace))


def note_native_pass(workspace: Any, pass_index: int) -> None:
    # Recorded BEFORE dispatch, overwritten per pass. The driver numbers its passes from its own
    # control flow, so a re-executed node re-derives the same number for the same pass - which is
    # exactly what lets a replay deduplicate while a revised pass claims a run of its own.
    from pathlib import Path
    Path(workspace, NATIVE_PASS_FACT).write_text(str(int(pass_index)), encoding="utf-8")


def read_native_pass(workspace: Any) -> int | None:
    # Fail closed: an absent or unreadable fact means "no pass recorded", never a guessed one -
    # the caller then keeps the identity it composed without it, exactly the old behaviour.
    from pathlib import Path
    try:
        text = Path(workspace, NATIVE_PASS_FACT).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return int(text) if text.isascii() and text.isdigit() else None


#: The workspace fact naming WHAT the next native submission carries: the workspace-relative
#: paths (files or directories) that are the remote case's INPUT. A retry pass shares its
#: attempt's one workspace with the pass before it, and that pass's COLLECTED outputs - the
#: built polyMesh, feature-edge meshes, VTK exports, converted meshes, logs - land right back
#: in it. Tarring "the workspace" then ships a prior mesh to the mesher: the payload balloons
#: from tens of MB to most of a GB and the upload dies in transport, which is how every retry
#: pass of a real job burned its attempt on "the mesh run never started". The fact crosses the
#: executor seam the same way the pass fact does - engines/ writes it (only the driver knows
#: which entries are its case and which are a returned result), application/ and adapters/
#: read it - and it lives HERE for the same reason NATIVE_PASS_FACT does.
NATIVE_PAYLOAD_FACT = ".native_payload"  # noqa: S105 - a workspace file name, not a credential


def note_native_payload(workspace: Any, members: Any) -> None:
    # Recorded BEFORE dispatch, overwritten per pass, exactly like the pass fact. Members are
    # workspace-relative POSIX paths; a directory means "every file under it". Sorted and
    # de-duplicated so the fact's bytes - which travel in the payload and its digest - are a
    # deterministic function of what was declared, not of declaration order.
    import json
    from pathlib import Path
    rels = sorted({str(m).replace("\\", "/").strip("/") for m in members if str(m).strip("/")})
    Path(workspace, NATIVE_PAYLOAD_FACT).write_text(json.dumps(rels), encoding="utf-8")


def read_native_payload(workspace: Any) -> tuple[str, ...] | None:
    # Fail closed: absent, unreadable or malformed means "no payload declared" - the caller
    # then treats the WHOLE workspace as the payload, exactly the old behaviour.
    import json
    from pathlib import Path
    try:
        raw = Path(workspace, NATIVE_PAYLOAD_FACT).read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if (not isinstance(data, list) or not data
            or not all(isinstance(x, str) and x.strip("/").strip() for x in data)):
        return None
    return tuple(data)


def submission_payload_files(workspace: Any) -> list | None:
    """THE ONE ENUMERATION of a declared submission payload's files - None when none is declared.

    Both readers of the fact resolve it through here: the archive the executor uploads
    (adapters/mesh_execution/cloud_run_client) and the digest the claim pins the payload with
    (application/native_submission.workspace_digest). One enumerator is what keeps those two
    scopes the same set of bytes by construction - a digest over files the tar does not carry,
    or a tar of files the digest never saw, is how a replay gets refused for content that never
    differed, or accepted for content that did.

    The pass and payload facts themselves are always members: the pass index is part of the
    submission's identity and must stay pinned in the digest, and the declared scope is part of
    what makes two payloads "the same payload". A declared member that is MISSING is a loud
    error, never a silently smaller upload - the driver just staged the case, so a missing
    member is a mis-declaration, and the remote failing on an absent surface hours later is the
    expensive way to learn that.
    """
    from pathlib import Path
    root = Path(workspace)
    members = read_native_payload(root)
    if members is None:
        return None
    files: dict[str, Path] = {}
    for name in members:
        parts = [seg for seg in name.replace("\\", "/").split("/") if seg not in ("", ".")]
        if not parts or ".." in parts:
            raise ValueError(f"submission payload member escapes the workspace: {name!r}")
        member = root.joinpath(*parts)
        if member.is_dir():
            for f in (q for q in member.rglob("*") if q.is_file()):
                files.setdefault(f.relative_to(root).as_posix(), f)
        elif member.is_file():
            files.setdefault(member.relative_to(root).as_posix(), member)
        else:
            raise ValueError(f"submission payload member is missing from the workspace: {name!r}")
    for fact in (NATIVE_PASS_FACT, NATIVE_PAYLOAD_FACT):
        fp = root / fact
        if fp.is_file():
            files.setdefault(fact, fp)
    return [files[k] for k in sorted(files)]


class MeshExecutionError(RuntimeError):
    pass


class SubmissionIndeterminate(MeshExecutionError):
    # The provider MAY have accepted the run and its acknowledgement did not reach us. A distinct
    # class because it demands the opposite response to a definitive refusal: one may be retried,
    # the other must never be.
    pass


@runtime_checkable
class MeshExecutor(Protocol):

    def run(self, workspace: Any, *, engine: str, timeout: int) -> dict: ...


_executor: MeshExecutor | None = None

#: THE LAST CHECK BEFORE A MESHER STARTS: (workspace, engine) -> None to launch, or a refusal
#: result shaped like a native one (rc RC_CASE_CONTRACT). Every engine's native run reaches the
#: executor through run_mesh below, so a check here cannot be skipped by one engine forgetting
#: it. Installed by the composition root beside the executor (engines/ may not be imported here).
_launch_check: Callable[[Any, str], dict | None] | None = None


def set_mesh_executor(executor: MeshExecutor | None) -> None:
    global _executor
    _executor = executor


def set_launch_check(check: Callable[[Any, str], dict | None] | None) -> None:
    global _launch_check
    _launch_check = check


#: WHAT A FINISHED NATIVE RUN LEAVES BEHIND: (workspace, engine, result) -> None, called once a
#: run has come back, whatever it came back as. It is the other half of `_launch_check`: a check
#: that refuses a case an earlier attempt already ran has to be told what those runs came to, and
#: this is the one seam every engine's run returns through. It may not raise - a recorder that
#: fails must never turn a finished mesh into a failed one.
_run_recorder: Callable[[Any, str, dict], None] | None = None


def set_run_recorder(record: Callable[[Any, str, dict], None] | None) -> None:
    global _run_recorder
    _run_recorder = record


#: THE ABANDONMENT WATCH: () -> why the run should stop waiting on its remote mesh, or None to
#: keep waiting. A worker waiting on a Cloud Run execution sits in a poll loop for up to its whole
#: deadline, and that loop used to ask nothing: on shared dev, 2026-10-01, job 470c3eb9 was
#: cancelled at 08:56 UTC and its execution dev-mesh-796ll ran on for another 54 minutes, paid
#: for, with nobody left to read its result. The submission authority (application/
#: native_submission) binds a watch around its provider call; the provider's poll loop reads it.
#: A ContextVar, like the execution guard's owner check, so it follows the run into the thread
#: the mesher is waited on from.
_abandon_watch: ContextVar[Callable[[], str | None] | None] = ContextVar(
    "mesh_abandon_watch", default=None)


@contextmanager
def abandonment_watch(check: Callable[[], str | None] | None) -> Iterator[None]:
    token = _abandon_watch.set(check)
    try:
        yield
    finally:
        _abandon_watch.reset(token)


def abandonment_reason() -> str | None:
    """Why the run waiting on a remote mesh should give it up now - None to keep waiting.

    Never raises. A watch that cannot answer reads as "keep waiting": a wrong "keep waiting" costs
    what it always did (the run waits out its deadline and the fence refuses the result), while a
    wrong "stop" kills a paid mesh its owner was about to collect."""
    check = _abandon_watch.get()
    if check is None:
        return None
    try:
        reason = check()
    except Exception as exc:  # noqa: BLE001 - see the docstring: an unanswerable watch is a no
        logger.warning("the mesh abandonment watch failed (%s) - still waiting on the run",
                       type(exc).__name__)
        return None
    return str(reason) if reason else None


#: EVERY NATIVE RUN'S LOGS, KEPT (every engine: snappy, cfMesh, gmsh, VMTK, the FEA driver): a retry
#: overwrites the mesher's logs in the workspace, so each run's are copied here as it comes back -
#: <workspace>/_native_logs/run_<n>/ - and the first run's failure can still be read after the last
#: (kart_roll_cage, 24 Oct: only the last pass's log survived). Never part of a submission: the
#: archive and the payload digest leave this folder out.
NATIVE_LOGS_DIR = "_native_logs"
#: The logs a run leaves, as the live stage line reads them (engines/mesher_stage) and OpenFOAM writes them.
_LOG_GLOBS = ("*.log", "log.*", "*/*.log", "*/log.*")
#: The most of any one log kept (its end, where a failure is).
_LOG_KEEP_BYTES = 8 * 1024 * 1024


def keep_native_logs(workspace: Any, run_no: int | None) -> None:
    """Copy the logs the native run just left into NATIVE_LOGS_DIR/run_<n>. Never raises."""
    from pathlib import Path
    try:
        root = Path(workspace)
        dest = root / NATIVE_LOGS_DIR / f"run_{int(run_no or 0)}"
        seen: set = set()
        for pattern in _LOG_GLOBS:
            for f in root.glob(pattern):
                if not f.is_file() or NATIVE_LOGS_DIR in f.parts or f in seen:
                    continue
                seen.add(f)
                out = dest / f.relative_to(root)
                out.parent.mkdir(parents=True, exist_ok=True)
                size = f.stat().st_size
                with f.open("rb") as src:
                    src.seek(max(0, size - _LOG_KEEP_BYTES))
                    out.write_bytes(src.read())
    except Exception:  # noqa: BLE001 - a log not kept is never the run's failure
        return


def run_mesh(workspace: Any, *, engine: str, timeout: int) -> dict:
    if _executor is None:
        raise MeshExecutionError(
            "no MeshExecutor configured - the runtime composition root must call "
            "set_mesh_executor() before meshing")
    if _launch_check is not None:
        refusal = _launch_check(workspace, engine)
        if refusal is not None:
            _note_native_run(workspace, refusal, refused=True)
            return refusal
    # numbered before the executor composes the run's identity from the workspace
    note_native_run(workspace)
    try:
        # NATIVE TIME, not model time: the builder loops' budgets stand still while this runs
        from meshpipeline.contracts import progress_clock
        with progress_clock.native_run():
            result = _executor.run(workspace, engine=engine, timeout=timeout)
    except BaseException:
        # the run did not come back with a verdict: told as the infrastructure it is, never a
        # mesher that crashed
        _note_native_run(workspace, {"rc": RC_INFRASTRUCTURE, "timed_out": False}, raised=True)
        raise
    _note_native_run(workspace, result)
    if _run_recorder is not None:
        try:
            _run_recorder(workspace, engine, result)
        except Exception:    # noqa: BLE001 - bookkeeping must not fail a mesh that was built
            logger.warning("the run recorder raised on %s (%s) - the result stands",
                           workspace, engine, exc_info=True)
    keep_native_logs(workspace, read_native_run(workspace))
    return result


# #
# WHAT HAPPENED NATIVELY IN AN ATTEMPT - the record a failure is classified from
# #
# An attempt that ends with no mesh used to be told, whatever happened, as "the mesher stopped
# before it finished writing the mesh... usually on our side" (job d20ad762: a mesher that never
# started, refused by design). WHY there is no mesh is decided here, where every native run of
# every engine passes: no run at all, a run that ran out of time, a run whose infrastructure
# failed, or a mesher that really crashed. The builder opens the record when its attempt starts
# (open_native_record), so an empty record is POSITIVE evidence that no mesher was started in
# that attempt; a workspace this process never opened answers None - unknown - and nothing is
# claimed from it. In-process by design: the record must never enter the workspace, whose bytes
# are the submission's identity (submission_payload_files), and the builder and the executor
# that reads it run in the same process one after the other.

_NATIVE_RUNS: dict[str, list[dict]] = {}
#: how many attempt records a long-lived worker keeps (oldest dropped first)
_NATIVE_RUNS_KEPT = 512


def _key(workspace: Any) -> str:
    from pathlib import Path
    try:
        return str(Path(workspace).resolve())
    except (OSError, RuntimeError, TypeError):
        return str(workspace)


def open_native_record(workspace: Any) -> None:
    """The attempt in `workspace` starts: from now on, every native run in it is recorded."""
    key = _key(workspace)
    _NATIVE_RUNS.pop(key, None)
    _NATIVE_RUNS[key] = []
    while len(_NATIVE_RUNS) > _NATIVE_RUNS_KEPT:
        _NATIVE_RUNS.pop(next(iter(_NATIVE_RUNS)))


def _note_native_run(workspace: Any, result: Any, *, refused: bool = False,
                     raised: bool = False) -> None:
    runs = _NATIVE_RUNS.get(_key(workspace))
    if runs is None:
        return
    r = result if isinstance(result, dict) else {}
    tail = str(r.get("log_tail") or "").lstrip()
    infra = r.get("rc") == RC_INFRASTRUCTURE
    runs.append({"rc": r.get("rc"), "timed_out": bool(r.get("timed_out")),
                 "refused_before_launch": refused, "raised": raised,
                 # the outage, positively: never inferred from the exit code alone
                 "never_started": raised or (infra and tail.startswith(RUN_NOT_STARTED_TAG)),
                 # ran, but the result never came back
                 "uncollected": infra and tail.startswith(RUN_UNCOLLECTED_TAG)})


def native_runs(workspace: Any) -> list[dict] | None:
    """Every native run of the attempt in `workspace`, in order - [] when none was started -
    or None when this process never opened that attempt's record (then nothing is known)."""
    runs = _NATIVE_RUNS.get(_key(workspace))
    return None if runs is None else [dict(r) for r in runs]


def meshers_started(runs: list[dict] | None) -> int | None:
    """How many of those runs actually launched a mesher (a launch the last check refused did
    not), or None when unknown."""
    if runs is None:
        return None
    return sum(1 for r in runs if not r.get("refused_before_launch"))


def refused_identical_rerun(result: Any) -> bool:
    """Is this result the rerun guard's refusal - the one where NOTHING was launched?

    Every driver that judges a run by its exit code has to ask this BEFORE it reads `rc`, because
    RC_IDENTICAL_RERUN is not a mesh verdict but the absence of one, and `rc != 0` alone reads it
    as a mesher that failed. It lives here beside the constant, for the same reason the constant
    does: engines/ may not import agents/, and the refusal is authored in agents/builder."""
    if not isinstance(result, dict):
        return False
    return bool(result.get("identical_rerun")) or result.get("rc") == RC_IDENTICAL_RERUN
