# Responsibility: Run one CFD simplification check (contracts/cfd_check_remote) on a VM of its own through the shared VM-job route: the packed cases go up, the speed machine is asked for first and then its fallback, the numbers come back, and the VM is deleted when the check ends, fails or is given up.
# Boundaries: moves the check only - what is checked, when, and what its numbers mean belong to its caller (the CFD simplification). Never holds a run's machine and never waits: each call is one short question.
# Collaborates with: adapters/mesh_execution/vm_job.py (the route), contracts/cfd_check_remote.py (the seam it fills), engines/snappy/cfd_check_job.py (what runs on the VM).
from __future__ import annotations

from meshpipeline.adapters.mesh_execution.vm_job import VmJob
from meshpipeline.contracts.cfd_check_remote import CFD_CHECK_ENGINE, CheckNotStarted


class VmCfdCheck(VmJob):
    """contracts/cfd_check_remote.CfdCheckRemote on the big-machine VM route."""
    engine = CFD_CHECK_ENGINE
    key_prefix = "cfd-check"
    label = "cfd check"
    rule = "CFD-SIMPLIFY"
    not_started = CheckNotStarted
    subject = "check"
    running = "checking"


__all__ = ["VmCfdCheck"]
