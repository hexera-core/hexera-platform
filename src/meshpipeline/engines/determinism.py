# Responsibility: Make one input give one mesh: pin what a native mesher may vary by (threads, ranks, hash order) and stamp every run with what it ran under.
# Owns: the determinism settings, the native environment they pin, the record of every guard clock that tripped (and of the clocks that still decide), and the reproducibility stamp written beside the mesh.
# Boundaries: mesh side and worker side alike; it records and pins, it never judges a mesh. Engines read their pinned values from here instead of from the host.
# Collaborates with: engines/dispatch.run_engine_local (opens a run, pins, stamps), engines/snappy/native (ranks), engines/gmsh/driver (seed), contracts/work_limits (the guards: note_guard_trip), pipeline/executor (reads a trip back: guard_trips), the CAD repair steps (note_time_limit).
"""REPEATABILITY: SAME CLEAN FILE IN, SAME RESULT OUT.

A mesher's result may depend on more than its input and its plan:

  * threads - cfMesh (OpenMP) and gmsh insert and smooth points in the order threads finish;
    a cfMesh volute gave max non-orthogonality 82.4 / 84.3 / 85.6 on three identical runs;
  * MPI ranks - snappyHexMesh in parallel cuts the domain by the rank count, and the rank count
    came from the machine (its CPU quota and memory), so a 20 GB lab slot ran 6 ranks and a 32 GB
    one 8;
  * hash order - Python's string hash is salted per process, so anything iterating a set of
    names can write patches or regions in another order on the next run;
  * the wall clock - a pass skipped "because too little time is left" depends on how loaded the
    machine was during the passes before it.

This module fixes the first three by default (MESH_DETERMINISTIC). Two gmsh steps are the exception, by the
founder's decisions (13 Nov for FEA, 1 Dec for CFD: speed wins over the same mesh twice): an FEA solid's volume is
filled by HXT on every core the job has (MESH-25), and so are the CFD-fitted (hex core) volume fills - the band,
route P's and route A's tetrahedra, the internal routes' fills (`fill_threads`). Those fills may differ slightly
from one run to the next - the cell count within a fraction of a percent, still valid, still held to every limit.
MESH_GMSH_THREADS=1 fills them on one thread, the same mesh to the byte: OUR tests and sweep tools ("the same file
twice"), never production. Every other gmsh step (the walls, staging, the surface files) stays on one thread. The
hex core's cube castellation and route B's layers run on snappy's ranks (`snappy_ranks`; MESH_SNAPPY_RANKS=1 for
one). The fourth is gone
from the mesh path (D3, contracts/work_limits): planned work decides, and a clock is only a GUARD. A guard that
trips is recorded by `note_guard_trip` - in the stamp's `guard_trips`, and in GUARD_TRIPS_FILE in
the attempt's workspace, which the executor reads - and the attempt ends as an infrastructure
failure. `note_time_limit` is left for the clocks that still decide (the CAD repair steps, TIME-6),
so a clean mesh run's `time_limited` is empty.
"""
from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import logging
import os
import platform
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from meshpipeline.settings.env import ConfigurationError, bool_env, optional_env

logger = logging.getLogger(__name__)

#: Pin threads, ranks and hash order (default). Off = the host decides, as before.
MESH_DETERMINISTIC: bool = bool_env("MESH_DETERMINISTIC", "true")

#: Threads every native tool runs with (OpenMP, BLAS, VTK). The Cloud Run mesh job's size (8 vCPU),
#: so a pinned run is no slower than an unpinned one there; never the host's core count. A container
#: given a bigger CPU QUOTA (a mesh VM: gce_vm starts it with --cpus $(nproc)) runs that many instead,
#: at most MAX_NATIVE_THREADS (machine_threads) - the same way snappy's ranks follow the machine.
MESH_THREADS: int = int(optional_env("MESH_THREADS", "8") or "8")
if MESH_THREADS < 1:
    raise ConfigurationError(f"MESH_THREADS must be at least 1, got {MESH_THREADS}")

#: cfMesh's OpenMP threads. Blank = the machine's (machine_threads). "1" = strictly serial: the only
#: setting under which cfMesh is bit-for-bit repeatable (its smoothers update points in place, in the
#: order threads reach them), at several times the run time - a measured choice, not a default.
MESH_CFMESH_THREADS: str = optional_env("MESH_CFMESH_THREADS", "")

#: snappyHexMesh's MPI ranks. Blank = the job's CPU quota (at most snappy/native.RANKS_MAX, 64), or
#: MESH_THREADS when the container has no quota - never the host's core count. Memory may still lower
#: it (3 GiB a rank), and the stamp then says so.
MESH_SNAPPY_RANKS: str = optional_env("MESH_SNAPPY_RANKS", "")

#: The decomposition snappy's ranks are cut by (decomposeParDict `method`).
SNAPPY_DECOMPOSITION = "scotch"
#: gmsh: one thread and a fixed seed (engines/gmsh/driver pins them; recorded here) - but for the volume fills
#: (gmsh_threads for FEA, fill_threads for CFD), which take MESH_GMSH_THREADS or the job's cores.
GMSH_THREADS = 1
#: MESH-25: the threads of an FEA solid's gmsh run (the HXT fill, the optimiser, the curving; the plan may name its
#: own). Blank = every core the job has (its CPU quota, `job_cpus`): production, where the fill may differ slightly
#: run to run. "1" = one thread, the same mesh to the byte - for our tests and sweep tools, never production.
MESH_GMSH_THREADS: str = optional_env("MESH_GMSH_THREADS", "")
#: MESH-25 / MESH-23: NEVER MORE THAN THIS MANY threads for the HXT fill and surface worker processes, on any machine
#: (a memory-picked 64-vCPU VM still uses 32). Measured 26 Nov on the owner's part on a 64-vCPU n2-highmem-64
#: (feabench_lab/BENCH.md): the fill took 180 s on 8 threads, 106 on 16, 83 on 32 - and 238 s on 64 (1.2 to 3 times
#: slower than 32 across the three cases: the threads then span both sockets and share cores).
MAX_GMSH_THREADS = 32
#: RUN-13: NEVER MORE THAN THIS MANY OpenMP/BLAS/VTK threads for cfMesh and the other native tools, on any
#: machine - the same 32 as the HXT fill above (past 32 the threads span both sockets of a 64-vCPU VM). cfMesh's own
#: scaling was not measured (cfdbench_lab/BENCH.md: it built no mesh in those runs).
MAX_NATIVE_THREADS = MAX_GMSH_THREADS
GMSH_RANDOM_SEED = 1
#: The hash seed native Python children run with (vmtk's pype, the snap-grid CLI).
PYTHON_HASH_SEED = "0"

#: The stamp beside the mesh: it travels home in the returned workspace.
STAMP_FILE = "reproducibility.json"
STAMP_VERSION = 1
#: Files of the case a mesher reads as its PLAN (dictionaries, specs) rather than its geometry.
_PLAN_SUFFIXES = (".json", ".geo", ".txt", ".dict")
_PLAN_DIRS = ("system",)
#: Never hashed: what a run writes (a later pass in the same workspace must not see an earlier
#: pass's mesh, logs, timing or stamp as a changed input).
_SKIP_PARTS = ("processor", "_rescue", "VTK", "postProcessing", "polyMesh")
_SKIP_FILES = frozenset({STAMP_FILE, "run_reproducibility.json", "mesh_quality.json", "mesh_timing.json",
                         "return_scope.json", "mesh_manifest.json", "quality.json",
                         "guard_trips.json"})
_HASH_CHUNK = 4 * 1024 * 1024


def _int_or_none(raw: str, name: str) -> int | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be a whole number, got {raw!r}") from exc
    if value < 1:
        raise ConfigurationError(f"{name} must be at least 1, got {value}")
    return value


_CFMESH_THREADS = _int_or_none(MESH_CFMESH_THREADS, "MESH_CFMESH_THREADS")
_GMSH_THREADS = _int_or_none(MESH_GMSH_THREADS, "MESH_GMSH_THREADS")
_SNAPPY_RANKS = _int_or_none(MESH_SNAPPY_RANKS, "MESH_SNAPPY_RANKS")


# ------------------------------------------------------------------ what a run is pinned to ---
def threads_for(engine: str) -> int:
    """The OpenMP/BLAS/VTK threads `engine`'s native tools run with: MESH_CFMESH_THREADS for cfMesh when it is set
    (a pin wins), else the machine's (machine_threads)."""
    if engine == "cfmesh" and _CFMESH_THREADS:
        return _CFMESH_THREADS
    return machine_threads()


def machine_threads() -> int:
    """RUN-13: the OpenMP threads of THIS machine. The container's CPU QUOTA when it is above MESH_THREADS (a
    mesh VM's container is given every vCPU as its quota, as snappy's ranks read it), at most MAX_NATIVE_THREADS; else
    MESH_THREADS - the Cloud Run job (its quota is its 8 vCPUs), and any host with no quota. Never the host's core
    count, so the count comes from the machine's configuration and is the same on every run of that machine type (the
    stamp records it)."""
    quota = cpu_quota()
    if quota and quota > MESH_THREADS:
        return min(int(quota), MAX_NATIVE_THREADS)
    return MESH_THREADS


def gmsh_threads() -> int:
    """An FEA solid's gmsh threads (engines/gmsh/fea_adapter.mesh_threads, MESH-25): MESH_GMSH_THREADS when set
    (1 = repeatable, for our tests), else every core the job has - never the host's (Cloud Run's os.cpu_count() is
    the host's)."""
    return _GMSH_THREADS or job_cpus()


#: ONE THREAD FOR A SMALL FILL: a hex core volume fill planned under this many cells runs on one thread - its threads
#: cost more than they save. Measured 2 Dec (lab fillbench, e2-standard-16, the fill sized by gmsh's own fields as
#: the external routes size it, HXT + optimiser), seconds on 1 / 2 / 4 threads: 16 k tetrahedra 0.16 / 0.20 / 0.31,
#: 40 k 0.38 / 0.43 / 0.79, 84 k 1.98 / 1.35 / 1.37 - the threads pay from about 80 k tetrahedra
SMALL_FILL_CELLS = 100_000


def fill_threads(cells: int | None = None, *, python_sizes: bool = False) -> int:
    """The threads of a CFD-fitted (hex core) volume fill - HXT and gmsh's optimisers (the founder, 1 Dec: no need for
    the same mesh twice, use the cores): MESH_GMSH_THREADS when set (1 = the same mesh to the byte, for our tests),
    else every core the job has (job_cpus), at most MAX_GMSH_THREADS - but ONE where the threads cost more than they
    save: a fill planned under SMALL_FILL_CELLS `cells`, and every fill sized by a Python size callback
    (`python_sizes`: the internal routes' growth law, internal_mesh.size_law). gmsh's threads all wait on Python's one
    lock for every size they ask; measured 2 Dec on the same fill, 1 / 2 / 4 threads: 16 k tetrahedra 1.6 / 3.4 /
    8.8 s, 40 k 4.1 / 9.5 / 25.7 s, 90 k 10.3 / 23.7 / 64.2 s (abc 180172 on the board: its route P fill 3.5 s on one
    thread, 14.7 s on eight). The walls stay on GMSH_THREADS."""
    if _GMSH_THREADS:
        return max(1, min(int(_GMSH_THREADS), MAX_GMSH_THREADS))
    if python_sizes or (cells is not None and 0 < int(cells) < SMALL_FILL_CELLS):
        return 1
    return max(1, min(int(job_cpus()), MAX_GMSH_THREADS))


def native_environment(engine: str) -> dict[str, str]:
    """The environment a native run of `engine` is pinned to ({} when determinism is off)."""
    if not MESH_DETERMINISTIC:
        return {}
    n = str(threads_for(engine))
    return {
        "OMP_NUM_THREADS": n,
        # no runtime-chosen team sizes: the count asked is the count used
        "OMP_DYNAMIC": "FALSE",
        "OPENBLAS_NUM_THREADS": n,
        "MKL_NUM_THREADS": n,
        "VTK_SMP_MAX_THREADS": n,
        "PYTHONHASHSEED": PYTHON_HASH_SEED,
    }


def pin_process_environment(engine: str) -> dict[str, str]:
    """Pin this process's environment for a native run of `engine` (every native child inherits
    it: OpenFOAM through the scrubbed env, vmtk's pype directly). Returns what was pinned. The
    pinned values are authoritative while determinism is on: an operator's own OMP_NUM_THREADS
    does not survive into a mesh run (MESH_THREADS / MESH_CFMESH_THREADS are the settings)."""
    pinned = native_environment(engine)
    for name, value in pinned.items():
        os.environ[name] = value
    return pinned


def snappy_ranks(cpu_quota: int | None, memory_bytes: int, *, hard_max: int = 12,
                 gib_per_rank: float = 3.0, host_cpus: int | None = None) -> tuple[int, str]:
    """snappy's MPI rank count and, in words, what set it.

    Pinned (MESH_SNAPPY_RANKS) wins; else the job's CPU quota (what the job was configured
    with, the same on every run of that job), capped at `hard_max`; else MESH_THREADS. With
    determinism off, a host without a quota falls back to its core count, as before. Memory can
    only LOWER the count (every rank holds its own copy of the surface), and then says so."""
    if _SNAPPY_RANKS:
        ranks, basis = _SNAPPY_RANKS, f"pinned by MESH_SNAPPY_RANKS={_SNAPPY_RANKS}"
    elif cpu_quota:
        ranks = min(int(cpu_quota), hard_max)
        basis = f"the job's CPU quota ({cpu_quota}), at most {hard_max}"
    elif MESH_DETERMINISTIC or not host_cpus:
        ranks, basis = min(MESH_THREADS, hard_max), f"MESH_THREADS ({MESH_THREADS}): no CPU quota"
    else:
        ranks, basis = min(int(host_cpus), hard_max), f"the host's {host_cpus} cores (determinism off)"
    if memory_bytes:
        by_mem = max(1, int(memory_bytes / (gib_per_rank * (1 << 30))))
        if by_mem < ranks:
            basis += (f"; lowered from {ranks} to {by_mem} by memory "
                      f"({memory_bytes / (1 << 30):.0f} GiB at {gib_per_rank:g} GiB a rank)")
            ranks = by_mem
    return max(1, ranks), basis


# ------------------------------------------------------------- what a run actually did --------
class _RunRecord:
    def __init__(self) -> None:
        self.time_limited: list[dict[str, Any]] = []
        self.guard_trips: list[dict[str, Any]] = []
        self.settings: dict[str, Any] = {}
        self.lock = threading.Lock()


_CURRENT: contextvars.ContextVar[_RunRecord | None] = contextvars.ContextVar(
    "meshpipeline_determinism_run", default=None)
#: Notes made outside an open run (worker-side planning): drained by `drain_process_notes`.
_PROCESS = _RunRecord()
_PROCESS_MAX = 200


def _record() -> _RunRecord:
    return _CURRENT.get() or _PROCESS


@contextlib.contextmanager
def recording() -> Iterator[_RunRecord]:
    """One run's record: every note_time_limit / note_guard_trip / note_setting inside the block
    lands in it (an inner block takes the notes made inside it)."""
    rec = _RunRecord()
    token = _CURRENT.set(rec)
    try:
        yield rec
    finally:
        _CURRENT.reset(token)


def note_time_limit(where: str, decision: str, **facts: Any) -> None:
    """A wall-clock limit changed what this run did. Only the clocks that still DECIDE call this:
    the CAD inspection and repair steps (docs/RULES.md TIME-6, left for the repair work, #201).
    Every other clock is a guard (note_guard_trip). Facts are numbers or short words (budget_s,
    left_s, ...)."""
    from meshpipeline.contracts.work_limits import TIME_REPAIR_CLOCK
    rec = _record()
    entry = {"where": str(where), "decision": str(decision), "rule": TIME_REPAIR_CLOCK,
             **{k: (round(v, 1) if isinstance(v, float) else v) for k, v in facts.items()}}
    with rec.lock:
        if rec is _PROCESS and len(rec.time_limited) >= _PROCESS_MAX:
            rec.time_limited.pop(0)
        rec.time_limited.append(entry)
    logger.info("time limit changed a decision: %s", entry)


#: Beside the attempt's case: every guard that tripped while it was built or checked. The executor
#: reads it (guard_trips) and the attempt ends as an infrastructure failure (TIME-3).
GUARD_TRIPS_FILE = "guard_trips.json"


def note_guard_trip(where: str, *, workspace: Any = None, rule: str = "", **facts: Any) -> dict:
    """A GUARD CLOCK TRIPPED (contracts/work_limits, TIME-3): a step ran past the guard its planned
    work gave it. Recorded in the open run's record (the stamp's `guard_trips`) and, with
    `workspace`, in GUARD_TRIPS_FILE there. Nothing is decided here: the caller ends its step and
    the executor ends the attempt on the trip. Returns the entry."""
    from meshpipeline.contracts.work_limits import TIME_TRIP
    entry = {"where": str(where), "rule": str(rule or TIME_TRIP),
             **{k: (round(v, 1) if isinstance(v, float) else v) for k, v in facts.items()
                if v is not None}}
    rec = _record()
    with rec.lock:
        if rec is _PROCESS and len(rec.guard_trips) >= _PROCESS_MAX:
            rec.guard_trips.pop(0)
        rec.guard_trips.append(entry)
    if workspace:
        write_guard_trips(workspace, [entry])
    logger.warning("guard clock tripped (an infrastructure event, never a decision): %s", entry)
    return entry


def write_guard_trips(workspace: Any, trips: list[dict[str, Any]]) -> None:
    """Add `trips` to the workspace's GUARD_TRIPS_FILE (never raises)."""
    if not trips:
        return
    path = Path(workspace) / GUARD_TRIPS_FILE
    try:
        have = json.loads(path.read_text()) if path.exists() else []
        have = have if isinstance(have, list) else []
        path.write_text(json.dumps([*have, *trips], default=str))
    except (OSError, ValueError):
        logger.warning("could not record a guard trip in %s", workspace, exc_info=True)


def guard_trips(workspace: Any) -> list[dict[str, Any]]:
    """Every guard trip recorded for the case in `workspace`: GUARD_TRIPS_FILE (worker side) and
    the last native run's stamp (mesh side). [] when there is none."""
    ws = Path(workspace)
    out: list[dict[str, Any]] = []
    try:
        data = json.loads((ws / GUARD_TRIPS_FILE).read_text())
    except (OSError, ValueError):
        data = []
    if isinstance(data, list):
        out.extend(d for d in data if isinstance(d, dict))
    seen = {json.dumps(d, sort_keys=True, default=str) for d in out}
    for d in ((read_stamp(ws) or {}).get("guard_trips") or []):
        if isinstance(d, dict) and json.dumps(d, sort_keys=True, default=str) not in seen:
            out.append(d)
    return out


def clear_guard_trips(workspace: Any) -> None:
    """Forget the trips of the case in `workspace`, so the replay of the attempt starts clean: the
    trips file and the stamp that carried them. Never raises."""
    for name in (GUARD_TRIPS_FILE, STAMP_FILE):
        with contextlib.suppress(OSError):
            (Path(workspace) / name).unlink(missing_ok=True)


def _start_copy(workspace: Any) -> Path:
    """Where an attempt's workspace is kept as it was when the attempt started: beside it, never
    inside it (nothing in it may reach a mesher's payload or the case's hash)."""
    ws = Path(workspace)
    return ws.parent / f".{ws.name}.start"


def mark_attempt_start(workspace: Any) -> None:
    """Keep a copy of `workspace` as the attempt starts, so a guard replay starts the attempt from
    exactly there (TIME-3: "the same attempt, as it was") - and so decides the same way. Once: a
    replay keeps the copy of the attempt it replays. Never raises."""
    import shutil
    ws, copy = Path(workspace), _start_copy(workspace)
    if copy.exists() or not ws.is_dir():
        return
    try:
        shutil.copytree(ws, copy, symlinks=True)
    except OSError:
        logger.warning("could not keep the attempt's start in %s", copy, exc_info=True)
        shutil.rmtree(copy, ignore_errors=True)


def restore_attempt_start(workspace: Any) -> bool:
    """Put `workspace` back as the attempt found it (its start copy): everything the attempt wrote
    - plan memories, meshes, logs, a reshuffled surface - is gone, so its replay starts where the
    attempt did. False when there is no copy (the workspace is left as it is). Never raises."""
    import shutil
    ws, copy = Path(workspace), _start_copy(workspace)
    if not copy.is_dir():
        return False
    try:
        for child in list(ws.iterdir()) if ws.is_dir() else []:
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink()
        shutil.copytree(copy, ws, symlinks=True, dirs_exist_ok=True)
        return True
    except OSError:
        logger.warning("could not restore the attempt's start in %s", workspace, exc_info=True)
        return False


def drop_attempt_start(workspace: Any) -> None:
    """The attempt was judged without a guard trip: its start copy is no longer needed."""
    import shutil
    shutil.rmtree(_start_copy(workspace), ignore_errors=True)


def note_setting(name: str, value: Any, basis: str = "") -> None:
    """A setting this run was actually run with (ranks, threads, a seed) and what set it."""
    rec = _record()
    with rec.lock:
        rec.settings[str(name)] = {"value": value, **({"basis": basis} if basis else {})}


def drain_process_notes() -> list[dict[str, Any]]:
    """The time-limit notes made outside any open run since the last drain (worker side)."""
    with _PROCESS.lock:
        out, _PROCESS.time_limited = _PROCESS.time_limited, []
    return out


def drain_process_guard_trips() -> list[dict[str, Any]]:
    """The guard trips noted outside any open run since the last drain (worker side)."""
    with _PROCESS.lock:
        out, _PROCESS.guard_trips = _PROCESS.guard_trips, []
    return out


# ------------------------------------------------------------------------ the stamp -----------
def _sha256_file(path: Path, h: Any) -> None:
    with path.open("rb") as fh:
        while chunk := fh.read(_HASH_CHUNK):
            h.update(chunk)


def workspace_hashes(workspace) -> dict[str, Any]:
    """Content hashes of the case as handed to the mesher: `payload` over every file (path and
    bytes, in sorted order), `plan` over the files that are its plan (system/ and the specs)."""
    ws = Path(workspace)
    payload, plan = hashlib.sha256(), hashlib.sha256()
    files = 0
    for p in sorted(ws.rglob("*")):
        rel = p.relative_to(ws).as_posix()
        if (not p.is_file() or any(part.startswith(_SKIP_PARTS) for part in Path(rel).parts)
                or p.name in _SKIP_FILES or p.suffix == ".log" or p.name.startswith("log.")):
            continue
        files += 1
        for h in (payload,) + ((plan,) if _is_plan(rel) else ()):
            h.update(rel.encode() + b"\0")
            _sha256_file(p, h)
            h.update(b"\0")
    return {"payload_sha256": payload.hexdigest(), "plan_sha256": plan.hexdigest(), "files": files}


def _is_plan(rel: str) -> bool:
    parts = rel.split("/")
    if parts[0] in _PLAN_DIRS:
        return True
    return len(parts) == 1 and Path(rel).suffix in _PLAN_SUFFIXES


def _version(module: str) -> str | None:
    try:
        from importlib.metadata import version
        return version(module)
    except Exception:  # noqa: BLE001 - a version is context, never a requirement
        return None


def tool_versions(engine: str, *, foam_version: str = "") -> dict[str, Any]:
    """The versions that can change a mesh: the package, the native tool, numpy, the CPU."""
    out: dict[str, Any] = {"meshpipeline": _meshpipeline_version(), "python": platform.python_version(),
                           "numpy": _version("numpy"), "machine": platform.machine(),
                           "cpu": _cpu_model()}
    if foam_version:
        out["openfoam"] = foam_version
    if engine == "gmsh":
        out["gmsh"] = _version("gmsh")
    if engine == "vmtk":
        out["vtk"] = _version("vtk")
    if engine == "netgen":
        out["netgen"] = _netgen_version()
    return {k: v for k, v in out.items() if v}


def _netgen_version() -> str | None:
    """Netgen's version, read from its own interpreter (engines/netgen/runner.py): it is not in ours."""
    try:
        import subprocess

        from meshpipeline.engines.netgen.runner import available, netgen_python
        if not available():
            return None
        p = subprocess.run([netgen_python(), "-c", "from netgen import config; print(config.version)"],
                           capture_output=True, text=True, timeout=60)
        return p.stdout.strip() or None
    except Exception:  # noqa: BLE001 - a version is context, never a requirement
        return None


def _meshpipeline_version() -> str | None:
    try:
        import meshpipeline
        return str(getattr(meshpipeline, "__version__", "") or "") or None
    except Exception:  # noqa: BLE001
        return None


def cpu_quota() -> int | None:
    """The container's cgroup CPU QUOTA (v2 cpu.max, else v1 cfs quota) in whole CPUs; None when none is set."""
    from pathlib import Path as _P

    def read(path: str) -> str:
        try:
            return _P(path).read_text().strip()
        except OSError:
            return ""

    parts = read("/sys/fs/cgroup/cpu.max").split()
    if len(parts) == 2 and parts[0] != "max":
        try:
            return max(1, int(float(parts[0]) / float(parts[1])))
        except (ValueError, ZeroDivisionError):
            pass
    try:
        q, per = int(read("/sys/fs/cgroup/cpu/cpu.cfs_quota_us")), int(read("/sys/fs/cgroup/cpu/cpu.cfs_period_us"))
        if q > 0 and per > 0:
            return max(1, q // per)
    except ValueError:
        pass
    return None


def job_cpus() -> int:
    """The CPUs THE JOB may use - its cgroup quota (cpu_quota), never the host's
    core count (Cloud Run hands the process a wide mask and os.cpu_count() reports the host); the
    affinity mask, then os.cpu_count(), only when no quota is set."""
    quota = cpu_quota()
    if quota:
        return quota
    import os
    affinity = getattr(os, "sched_getaffinity", None)
    if affinity is not None:
        try:
            return max(1, len(affinity(0)))
        except OSError:
            pass
    return max(1, os.cpu_count() or 1)


def _cpu_model() -> str | None:
    """The CPU model: numpy and the native tools pick vector code paths by it, so two machines
    can round the same sums differently."""
    try:
        for line in Path("/proc/cpuinfo").read_text(errors="replace").splitlines():
            if line.lower().startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or None


def stamp(engine: str, *, record: _RunRecord | None = None, hashes: dict | None = None,
          foam_version: str = "", started: float | None = None,
          ) -> dict[str, Any]:
    """The reproducibility stamp of one native run: what went in (hashes), what it ran with
    (engine, versions, image, threads, ranks, seeds), every guard clock that tripped, and every
    time a clock still changed a decision."""
    rec = record or _record()
    env = native_environment(engine)
    out: dict[str, Any] = {
        "version": STAMP_VERSION,
        "engine": engine,
        "deterministic": MESH_DETERMINISTIC,
        "inputs": hashes or {},
        "image": {k: v for k, v in {
            "source_tree": optional_env("MESH_SOURCE_TREE", ""),
            "execution": optional_env("CLOUD_RUN_EXECUTION", ""),
        }.items() if v},
        "tools": tool_versions(engine, foam_version=foam_version),
        "threads": {"engine": threads_for(engine), "gmsh": GMSH_THREADS},
        "python_hash_seed": {"children": env.get("PYTHONHASHSEED"),
                             "this_process_salted": sys.flags.hash_randomization == 1},
        "pinned": env,
        "settings": dict(rec.settings),
        "time_limited": list(rec.time_limited),
        "guard_trips": list(rec.guard_trips),
    }
    if engine in ("snappy",):
        out["decomposition"] = SNAPPY_DECOMPOSITION
    if engine == "gmsh":
        out["seeds"] = {"Mesh.RandomSeed": GMSH_RANDOM_SEED, "General.NumThreads": GMSH_THREADS}
    if started is not None:
        out["seconds"] = round(time.monotonic() - started, 1)
    return out


def write_stamp(workspace, data: dict) -> None:
    try:
        (Path(workspace) / STAMP_FILE).write_text(json.dumps(data, indent=1, default=str))
    except OSError:
        logger.warning("could not write %s beside the mesh", STAMP_FILE, exc_info=True)


def read_stamp(workspace) -> dict | None:
    try:
        data = json.loads((Path(workspace) / STAMP_FILE).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def comparable(a: dict, b: dict) -> list[str]:
    """What differs between two stamps that should make their meshes differ (inputs, tools,
    threads, ranks) - [] when two runs were set up the same and any difference is the mesher's."""
    diffs = []
    for key in ("engine", "deterministic", "inputs", "tools", "threads", "pinned"):
        if (a.get(key) or {}) != (b.get(key) or {}):
            diffs.append(key)
    sa = {k: (v or {}).get("value") for k, v in (a.get("settings") or {}).items()}
    sb = {k: (v or {}).get("value") for k, v in (b.get("settings") or {}).items()}
    if sa != sb:
        diffs.append("settings")
    return diffs


__all__ = [
    "GMSH_RANDOM_SEED", "GMSH_THREADS", "GUARD_TRIPS_FILE", "MAX_GMSH_THREADS", "MAX_NATIVE_THREADS",
    "MESH_CFMESH_THREADS", "MESH_GMSH_THREADS", "cpu_quota", "machine_threads",
    "MESH_DETERMINISTIC", "MESH_SNAPPY_RANKS", "MESH_THREADS", "SMALL_FILL_CELLS", "SNAPPY_DECOMPOSITION", "STAMP_FILE",
    "clear_guard_trips", "comparable", "drain_process_guard_trips", "drain_process_notes", "drop_attempt_start", "guard_trips", "mark_attempt_start",
    "native_environment",
    "note_guard_trip", "note_setting", "note_time_limit", "restore_attempt_start",
    "write_guard_trips",
    "gmsh_threads", "pin_process_environment", "read_stamp", "recording", "snappy_ranks", "stamp", "threads_for",
    "tool_versions", "workspace_hashes", "write_stamp",
]
