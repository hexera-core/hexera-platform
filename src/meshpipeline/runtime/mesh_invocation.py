# Responsibility: Parse the per-run inputs the Cloud Run mesh job is invoked with, and refuse an incomplete one.
# Owns: MeshJobInvocation - the container's own argument contract, not developer configuration.
# Boundaries: one job's inputs; nothing here is a root .env setting and nothing here is a product mode.
from __future__ import annotations

import os
from dataclasses import dataclass

from meshpipeline.contracts.mesh_execution import MESH_CONTRACT_ENV
from meshpipeline.settings.env import ConfigurationError

DEFAULT_ENGINE = "cfmesh"
DEFAULT_TIMEOUT_SECONDS = 1800


@dataclass(frozen=True)
class MeshJobInvocation:
    input_uri: str
    output_uri: str
    engine: str
    timeout_seconds: int
    #: the worker<->mesh job exchange contract the worker speaks (contracts/mesh_execution
    #: MESH_CONTRACT_ENV); "" from a worker that predates it
    contract: str = ""


def from_environment(env: dict[str, str] | None = None) -> MeshJobInvocation:
    # The dispatcher sets these per execution as container overrides. They are arguments to ONE
    # run, so a missing one is a broken dispatch, not a configuration the operator can fix in .env.
    src = os.environ if env is None else env
    missing = [n for n in ("INPUT_URI", "OUTPUT_URI") if not (src.get(n) or "").strip()]
    if missing:
        raise ConfigurationError(
            f"the mesh job was invoked without {', '.join(missing)}. These are per-run container "
            "overrides set by the dispatcher, not settings - the execution cannot be repaired here.")
    raw_timeout = (src.get("TIMEOUT") or "").strip() or str(DEFAULT_TIMEOUT_SECONDS)
    try:
        timeout = int(raw_timeout)
    except ValueError:
        raise ConfigurationError(
            f"the mesh job was invoked with TIMEOUT={raw_timeout!r}, which is not a whole number "
            "of seconds.") from None
    if timeout <= 0:
        raise ConfigurationError(
            f"the mesh job was invoked with TIMEOUT={timeout}; a run needs a positive budget.")
    return MeshJobInvocation(
        input_uri=src["INPUT_URI"].strip(),
        output_uri=src["OUTPUT_URI"].strip(),
        engine=(src.get("ENGINE") or "").strip() or DEFAULT_ENGINE,
        timeout_seconds=timeout,
        contract=(src.get(MESH_CONTRACT_ENV) or "").strip(),
    )


def carried_layer_feature_angle(env: dict[str, str] | None = None) -> str:
    """The layer feature angle as it reached this process, raw and stripped; "" when unset.

    HERE FOR THE REASON THIS MODULE EXISTS, the same one `carried_cell_budget` below gives: the
    angle arrives as a per-run container argument - one `-e` on the GCE route and one
    `layer-feature-angle` instance-metadata key - so the module that may reach for it is the one
    that owns per-run container arguments. `engines/cfmesh_conjugate/layers._feature_angle` read
    `os.environ` directly, which is a production module taking a setting straight from the
    environment, and `tests/unit/settings/test_product_mode_authority` refuses that by design.

    RAW, NOT PARSED, which is where this differs from `carried_cell_budget`. What counts as a
    usable angle is engine knowledge - 0..180, because that is what OpenFOAM reads as an angle
    between two face normals - and it is documented in `layers` beside the measured table that
    chose the shipped 120. This function moves the READ and nothing else: every bound, every
    default and every rejection stays where its evidence is, so the knob behaves to the byte as
    it did before.

    ONE ROUTE CARRIES IT, NOT TWO, and that asymmetry with `carried_cell_budget` below is
    load-bearing for anyone reading this to find out whether a run honoured the angle they set.
    Grepped across src/, deploy/ and docker-compose.yml on 2026-11-29, the only writer of the
    value is `adapters/mesh_execution/gce_vm.instance_body` (the `layer-feature-angle` instance
    metadata key) plus the `-e` its `STARTUP_SCRIPT` turns that into. The Cloud Run route's
    `containerOverrides` (`adapters/mesh_execution/cloud_run_client._trigger_job`) carries
    INPUT_URI, OUTPUT_URI, ENGINE, TIMEOUT, the exchange contract and `return_budget_overrides()`
    - and nothing for the angle - and `deploy/gcp/scripts/create-mesh-tier.sh` bakes no env var
    into the job either. So a mesh dispatched to Cloud Run reads "" here however the submitting
    side is configured, and `layers.FEATURE_ANGLE_DEFAULT` 120 stands. Only a mesh big enough to
    be routed to a VM can be asked the question at all.

    AND IT IS PER WORKER, NOT PER JOB. The submitting half
    (`contracts/mesh_execution.submitting_layer_feature_angle`) reads the DISPATCHING PROCESS's
    own environment through the settings loader, so one value is carried by every job that worker
    submits and by all five attempts of each - a run cannot be retried out of an angle, which is
    what a set 150 cost. Nothing on this side can tell the two apart, which is why the VM writes
    the angle it actually used beside the result (`gce_vm.STARTUP_SCRIPT`, layer_knobs.txt).
    """
    from meshpipeline.contracts.mesh_execution import LAYER_FEATURE_ANGLE_ENV
    src = os.environ if env is None else env
    return (src.get(LAYER_FEATURE_ANGLE_ENV) or "").strip()


def carried_layer_iter(env: dict[str, str] | None = None) -> str:
    """How many layer-addition iterations the mesher may run, raw and stripped; "" when unset.

    The same seam and the same division as `carried_layer_feature_angle` above: the read is here
    because this is a per-run argument, and the validation is in `layers` because it is engine
    knowledge - the count must be STRICTLY above `nRelaxedIter` or snappyLayerDriver never selects
    its relaxed sub-dictionary and the relaxed block is written to disk and never read.
    """
    from meshpipeline.contracts.mesh_execution import LAYER_ITER_ENV
    src = os.environ if env is None else env
    return (src.get(LAYER_ITER_ENV) or "").strip()


def carried_cell_budget(env: dict[str, str] | None = None) -> int | None:
    """The submitting side's cell budget as it reached this process, or None.

    HERE RATHER THAN IN THE CONTRACT because this is a per-run container argument, which is what
    this module is for and why the settings authority lists it among the approved loaders. The
    submitting side writes it as one more container override beside the timeout (Cloud Run) or one
    more `-e` and instance-metadata key (GCE); the mesher reads it to price the archive it is about
    to send home, instead of computing a ceiling the caller does not use. The parse, and the name
    of the variable, stay in `contracts.mesh_execution` with the rest of that seam.
    """
    from meshpipeline.contracts.mesh_execution import RETURN_BUDGET_ENV, parse_cell_budget
    src = os.environ if env is None else env
    return parse_cell_budget(src.get(RETURN_BUDGET_ENV))
