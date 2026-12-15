# Responsibility: Size one big FEA part on a VM of its own (TIME-21) through the big-machine route (RUN-4: gce_vm.trigger_vm, the mesh image, the exchange bucket): the packed sizing goes up, the speed machine is asked for first and then its fallback, and the result comes back from the exchange; every VM it starts is deleted when the sizing ends, fails or is given up.
# Boundaries: moves the sizing only - what is sized, when and what is stored are application/big_sizing.py's. It never holds a VM for a job and never waits: each call is one short question.
# Collaborates with: gce_vm.py (trigger_vm, describe_vm, find_vm, delete_vm), cloud_run_client.py (the exchange archive), exchange_coordinates.py, contracts/fea_sizing_remote.py (the seam it fills), contracts/mesh_machine.py (which machines).
from __future__ import annotations

from meshpipeline.adapters.mesh_execution.vm_job import NEVER_HEARD_S, STALL_S, VmJob
from meshpipeline.contracts.fea_sizing_remote import SIZING_ENGINE, SizingNotStarted

RULE = "TIME-21"


class VmSizing(VmJob):
    """contracts/fea_sizing_remote.SizingRemote on the big-machine VM route (adapters/mesh_execution/vm_job)."""
    engine = SIZING_ENGINE
    key_prefix = "fea-sizing"
    label = "fea sizing"
    rule = RULE
    not_started = SizingNotStarted
    subject = "part"
    running = "sizing"

    def machines(self) -> list[dict]:
        return machines()


def operation_key(key: str) -> str:
    """The exchange identity of one sizing (64 hex: exchange_coordinates), from the check's own key (the session and
    the sizing's token): the same sizing derives the same coordinates and the same VM name."""
    return VmSizing().operation_key(key)


def machines() -> list[dict]:
    """The machines a sizing asks for, in order: the speed machine, then its fallback (RUN-10's two fast rungs; never
    the Cloud Run job - below them the worker sizes it)."""
    return [{**m, "why": "fea_sizing"} for m in VmJob.machines(VmSizing())]


__all__ = ["NEVER_HEARD_S", "RULE", "STALL_S", "VmSizing", "machines", "operation_key"]
