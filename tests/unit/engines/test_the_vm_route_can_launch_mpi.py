# Responsibility: Verify the big-mesh VM route hands the mesh container a TMPDIR it can actually
# write to, which is what Open MPI needs to launch a parallel mesh at all.
# Boundaries: reads the startup script this route sends as VM metadata; starts no VM and no mesher.
"""THE FIRST PARALLEL MESH ON THE VM ROUTE DIED BEFORE THE MESHER RAN A STEP.

A real customer cold plate, planned at 260,201,552 cells across two processes and sent to an
n2-highmem-32: `preparePar` wrote processor0 and processor1, and then

    A call to mkdir was unable to create the desired directory:
      Directory: /work/ompi.c0af5b6718c8.1000
      Error:     Permission denied
    ...
      orte_session_dir failed

and cartesianMesh exited 1 after 0s, 28.5 s into a VM that then deleted itself.

WHY IT HAD NEVER BEEN SEEN. `STARTUP_SCRIPT` runs as root and creates the workspace mount, then
starts the container with `-e TMPDIR=/work -v /mnt/stateful_partition/work:/work`. The container
runs as uid 1000, so the mount arrived root-owned 0755 and nothing in the container could write
to it. Python's tempfile hides exactly that: gettempdir() tests TMPDIR, finds it unwritable and
silently falls back to /tmp - so every SERIAL mesh this route has ever run looked fine, because
nothing else in the chain needs TMPDIR by name. Open MPI does not fall back. It puts its session
directory under TMPDIR and fails hard, so the defect waited for the first run that used MPI.

MEASURED BOTH WAYS on the mesh image, not reasoned about: a root-owned 0755 TMPDIR reproduces
that error exactly, and the same image with the same command on a 1777 one starts both ranks.
"""
from __future__ import annotations

import re

from meshpipeline.adapters.mesh_execution.gce_vm import STARTUP_SCRIPT

#: The directory the container is given as TMPDIR, as the docker run line sets it.
WORK = "/mnt/stateful_partition/work"


def _lines() -> list[str]:
    return [ln.strip() for ln in STARTUP_SCRIPT.splitlines() if ln.strip()
            and not ln.strip().startswith("#")]


def _index_of(pattern: str) -> int:
    for i, ln in enumerate(_lines()):
        if re.search(pattern, ln):
            return i
    raise AssertionError(f"the startup script has no line matching {pattern!r}")


def test_the_container_is_given_a_tmpdir_it_can_write_to():
    """The whole defect in one row: the mount is made writable, not left root-owned 0755."""
    assert re.search(rf"chmod\s+1777\s+{re.escape(WORK)}", STARTUP_SCRIPT), (
        "the TMPDIR mount has to be made writable by the container's user, or Open MPI cannot "
        "create its session directory and no parallel mesh can start"
    )


def test_it_is_made_writable_before_the_container_starts():
    """Order matters and a chmod after `docker run` would read as a fix while changing nothing -
    the run is in the foreground, so anything after it happens once the mesh is over."""
    assert _index_of(rf"chmod\s+1777\s+{re.escape(WORK)}") < _index_of(r"^docker run"), (
        "the chmod has to come before the container that depends on it"
    )


def test_the_directory_made_writable_is_the_one_handed_over_as_tmpdir():
    """And it is the same path on both sides. A chmod on a path the container never sees would
    pass the row above and fix nothing."""
    mount = re.search(r"-v\s+([^\s:]+):(\S+)", STARTUP_SCRIPT)
    tmpdir = re.search(r"-e\s+TMPDIR=(\S+)", STARTUP_SCRIPT)
    assert mount and tmpdir, "the run still has to mount a workspace and name it as TMPDIR"
    host_path, container_path = mount.group(1), mount.group(2)
    assert host_path == WORK, f"the mount source moved to {host_path}; this guard is stale"
    assert container_path == tmpdir.group(1), (
        f"TMPDIR is {tmpdir.group(1)} but the writable mount lands at {container_path}"
    )


def test_the_mount_is_still_created_before_it_is_made_writable():
    """The control for the row above: a chmod on a directory that does not exist yet fails, and
    `set -u` does not stop the script, so the container would start on the old broken mount."""
    assert _index_of(rf"mkdir -p .*{re.escape(WORK)}") < _index_of(
        rf"chmod\s+1777\s+{re.escape(WORK)}")


#: Docker gives every container this much /dev/shm unless it is told otherwise, whatever the host
#: has. It is the number the measurement below is against.
DOCKER_DEFAULT_SHM = 64 * (1 << 20)

#: What a flag has to beat to be a real answer rather than a cosmetic one. Deliberately NOT the 32g
#: the script asks for: pinning the exact value would make this a copy of the script instead of a
#: check on it, and the next person to re-measure the size would have to edit a test to land it.
SHM_FLOOR = 1 << 30

_UNIT = {"b": 1, "k": 1 << 10, "m": 1 << 20, "g": 1 << 30}


def _run_line() -> str:
    """The line docker itself parses, which is where the script puts its own flags."""
    return next(ln for ln in STARTUP_SCRIPT.splitlines() if ln.startswith("docker run"))


def _shm_bytes(flag: str) -> int:
    v = flag.split("=", 1)[1].strip().lower()
    return int(float(v[:-1]) * _UNIT[v[-1]]) if v and v[-1] in _UNIT else int(v)


def test_the_container_is_given_more_than_dockers_64_mb_of_shared_memory():
    """MEASURED ON THIS IMAGE, not reasoned about: a 16-rank chtMultiRegionSimpleFoam run under
    Docker on the default 64 MB wrote 3.4 GB of log in ELEVEN iterations - 62 million lines of
    `Read -1, expected 65536, errno = 1` - because Open MPI 4.1.2's sm/vader transport drops into
    a retry loop instead of failing when /dev/shm runs out. The same run with --shm-size=32g
    wrote none of them.

    IT IS THE DISK THIS PROTECTS, not the clock: those iterations took 877-967 s before and 919 s
    after, so it is a log-volume fault and never a speedup. This route sizes the boot disk for the
    workspace and tees the container's output to it, so a flood on that scale fills the disk of a
    box that is holding a finished mesh it has not uploaded yet.

    And it is reachable here because the chain IS parallel now - `native._parallelise` puts the
    refinement and the snap under mpirun - so it is the same transport in the same image."""
    flag = next((f for f in _run_line().split() if f.startswith("--shm-size")), None)
    assert flag, (
        "the mesh container has no --shm-size, so it gets Docker's 64 MB and Open MPI can flood "
        "the VM's disk with retry lines instead of meshing"
    )
    got = _shm_bytes(flag)
    assert got > DOCKER_DEFAULT_SHM, f"{flag} is not more than the default it is meant to replace"
    assert got >= SHM_FLOOR, f"{flag} beats the default but is too small to be the measured fix"


def test_the_single_copy_path_is_allowed():
    """SYS_PTRACE is what lets vader use `process_vm_readv` for its single-copy path. Without it
    the transport still works and takes the two-copy path, so this is the weaker of the two rows
    and is named on its own instead of being folded into the one above."""
    assert "--cap-add=SYS_PTRACE" in _run_line(), (
        "vader cannot use process_vm_readv without SYS_PTRACE"
    )


def test_the_memory_flags_reach_docker_and_not_the_mesher():
    """THE TRAP THAT WOULD READ AS A FIX AND CHANGE NOTHING, which is the same shape as the chmod
    ordering above. `docker run` stops accepting its own options at the image name: everything
    after it is argv for the command inside. So these two flags placed one line lower, after
    `"$IMG"`, would satisfy a grep of this file and would in fact be handed to
    `python -m meshpipeline.runtime.mesh_runner` as arguments."""
    at_image = STARTUP_SCRIPT.index('"$IMG" python -m')
    for flag in ("--shm-size", "--cap-add=SYS_PTRACE"):
        where = STARTUP_SCRIPT.find(flag)
        # `.find` and not `.index`: against a script with no flag at all this row would otherwise
        # raise ValueError, which fails the run for a reason that says nothing about position.
        assert where != -1, f"{flag} is not in the startup script at all"
        assert where < at_image, (
            f"{flag} sits after the image name, so docker never sees it and the mesher is given "
            f"it as an argument"
        )
