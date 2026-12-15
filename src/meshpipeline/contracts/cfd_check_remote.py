# Responsibility: The contract of the CFD simplification check's remote route: the engine name the mesh image runs it under, and the start / look / collect / release interface a route implements (as the FEA sizing's, contracts/fea_sizing_remote).
# Boundaries: an interface and its binding only; no transport, no OpenFOAM. The route itself is an adapter (adapters/mesh_execution/cfd_check_vm), bound at composition.
# Collaborates with: runtime/mesh_runner.py (runs CFD_CHECK_ENGINE on the remote side: engines/snappy/cfd_check_job.run_cfd_check), runtime/composition.py (binds the route).
"""THE CFD CHECK, SENT AWAY.

The worker has no OpenFOAM; the mesh image does. A CFD simplification check - the original and each candidate meshed
with the run's own dictionaries (the cost gate), and solved in the standard test flow when asked (the flow check) - is
packed into one workspace (engines/snappy/cfd_check_job.pack) and run there under the engine name CFD_CHECK_ENGINE, as
the FEA sizing runs under its own. It is not a mesh of the run: it needs no claim, and it may run after the run has
ended (the shadow)."""
from __future__ import annotations

from pathlib import Path
from typing import Protocol

CFD_CHECK_ENGINE = "cfd_check"


class CheckNotStarted(Exception):
    """No machine could be had (no quota, none free, no permission, not configured): nothing was started."""


class CfdCheckRemote(Protocol):
    def start(self, ws: Path, *, key: str, timeout_s: int) -> dict:
        """Send the packed check in `ws` to a machine of its own and return its handle (JSON: it rides in a watch's
        arguments). Raises CheckNotStarted when none could be had; nothing is left running then."""
        ...

    def look(self, handle: dict) -> dict:
        """{"state": "running" | "done" | "lost", "why": words}. Never raises (unreadable is running)."""
        ...

    def collect(self, handle: dict, dest: Path) -> dict:
        """The check's result ({"rc", "cases": {name: {...}}}), the files it sent back unpacked into `dest`."""
        ...

    def release(self, handle: dict, *, why: str) -> None:
        """Delete its machine and its exchange objects. Never raises; safe to call more than once."""
        ...


_remote: CfdCheckRemote | None = None


def set_cfd_check_remote(remote: CfdCheckRemote | None) -> None:
    global _remote
    _remote = remote


def cfd_check_remote() -> CfdCheckRemote | None:
    """The remote route, or None when this process has none (no CFD check can run)."""
    return _remote


__all__ = ["CFD_CHECK_ENGINE", "CfdCheckRemote", "CheckNotStarted", "cfd_check_remote", "set_cfd_check_remote"]
