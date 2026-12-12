# Responsibility: Run independent pieces of the mid-surface extraction (one wall pair, one body) on several CPU cores at
# once - forked children, each handed a share of the pieces - and hand back exactly what one process would have made.
# Boundaries: no geometry decision of its own; a piece's work is the caller's function, run as it is. OpenCASCADE shapes
# come back through binary BRep files (every number exact). A child that dies or fails a piece is never the run's end:
# its pieces are made again here, one by one, as before (and said in the log).
# Collaborates with: cad/midsurface.py (the pairs' readings, the mid-faces, the bodies' joins).
"""FORK MAP: the same answers, on several cores.

`fork_map(fn, items)` returns `[fn(x) for x in items]`. Where the system can fork and the pieces are worth it, the items
are shared out (item i to child i mod W) among W forked children, W set by the cores and the memory free (`workers`);
each child writes its answers to a file - plain values pickled, OpenCASCADE shapes as one binary BRep compound - and the
parent reads them back in item order. A forked child sees the parent's memory as it was (copy on write), so `fn` may
read anything the parent built. It must not rely on changing it: a child's changes stay in the child.

THE MACHINE AS A CONTAINER SEES IT (`limits`): the CPUs and memory come from the process's cgroup (v2 cpu.max /
memory.max less memory.current; v1 the cfs quota / limit_in_bytes less usage_in_bytes) and its CPU affinity, never from
/proc/meminfo or the cpu count alone - inside a container those can be the host's. Where no limit can be read and none
is stated (MEMORY_ENV), no pool is made. A child killed from outside turns the pool off for the rest of the process.

SHELL-61: OpenCASCADE's thread pool is held to its calling thread while the extraction runs, so a fork copies no
worker thread's locks; numpy's BLAS pools run on one thread in the extraction's process (child_environment).
"""
from __future__ import annotations

import logging
import os
import pickle
import tempfile
from collections.abc import Callable
from typing import Any

from meshpipeline.settings.env import optional_env

logger = logging.getLogger(__name__)

#: the most children at once. Measured (Dec 2026, 19 parts at 1-32 workers, same answer at every count): the time
#: stops falling at 8-16 children; 32 helps only 20-body assemblies a little (51 -> 48 s)
MAX_WORKERS = 16
#: the least memory each child is planned to need on top of the parent's, MB. A child is planned at the PARENT'S OWN
#: SIZE when that is more: it is forked from a parent holding the whole model, and the copy-on-write pages it touches
#: become its own. Measured on satbox.step (6 plates; the whole process tree's PSS, sampled every 0.1 s): parent 0.3 GB;
#: tree peak 0.41 / 0.46 / 0.51 / 0.53 GB at 1 / 2 / 4 / 8 workers - about 20 MB more per child. The largest child seen
#: on the benchmark (a 4,000-face plate, parent 1.2 GB) reached 1.24 GB resident - its parent's size
WORKER_MB = 400.0
#: memory kept free for the parent's own growth (under 0.1 GB over its size on satbox) and the machine, MB
KEEP_FREE_MB = 2048.0
#: fewer pieces than this are made here (a fork and its files cost more than a few pieces)
MIN_ITEMS = 24
#: the environment variable that sets the children (0 or 1: none, everything here, as before)
WORKERS_ENV = "HEXERA_SHELL_WORKERS"
#: the environment variable that states the memory this run may use, MB - for a machine whose own files cannot say it
#: (a sandbox with no readable cgroup). The children are planned in it, less what this process already holds
MEMORY_ENV = "HEXERA_SHELL_MEMORY_MB"
#: the children when no limit can be read (no cgroup file, no MEMORY_ENV): none - every piece made here, as this route
#: did before the pool. A container's /proc/meminfo and cpu count can be the HOST's, so they alone never size a pool
UNKNOWN_LIMIT_WORKERS = 1
#: where the cgroup files are
CGROUP_ROOT = "/sys/fs/cgroup"
#: a cgroup v1 "no limit" reads as a number near 2**63
_V1_NO_LIMIT = 1 << 60
#: set when a child was killed from outside (SIGKILL: the memory killer, most likely): from then on this process makes
#: its pieces here - a second attempt never forks again
_POOL_OFF = {"off": False}


class _Shape:
    """A placeholder for the n-th shape of a child's answers."""

    __slots__ = ("n",)

    def __init__(self, n: int) -> None:
        self.n = n


def _available_mb() -> float:
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return float(line.split()[1]) / 1024.0
    except OSError:
        pass
    return 0.0


def _read(path: str) -> str | None:
    try:
        with open(path) as fh:
            return fh.read().strip()
    except OSError:
        return None


def _cgroup_dirs(controller: str) -> list[str]:
    """This process's cgroup folders for `controller` (v2: the unified tree, controller ""), its own first, then each
    parent up to the root - the folders that exist. [] when /proc/self/cgroup cannot be read."""
    text = _read("/proc/self/cgroup")
    if text is None:
        return []
    dirs: list[str] = []
    for line in text.splitlines():
        parts = line.split(":", 2)
        if len(parts) != 3:
            continue
        hid, ctrls, path = parts
        if controller == "" and not (hid == "0" and ctrls == ""):
            continue
        if controller and controller not in ctrls.split(","):
            continue
        base = CGROUP_ROOT if controller == "" else os.path.join(CGROUP_ROOT, ctrls)
        if controller and not os.path.isdir(base):
            base = os.path.join(CGROUP_ROOT, controller)
        rel = path.strip("/")
        while True:
            d = os.path.join(base, rel) if rel else base
            if os.path.isdir(d) and d not in dirs:
                dirs.append(d)
            if not rel:
                break
            rel = os.path.dirname(rel)
    return dirs


def _cgroup_memory_mb() -> float | None:
    """The memory this process's cgroups still allow, MB (limit less use, the tightest level); inf when the cgroup is
    readable and sets no limit; None when no cgroup memory file can be read (unknown)."""
    free, known = float("inf"), False
    for d in _cgroup_dirs(""):                                           # v2
        cap, used = _read(os.path.join(d, "memory.max")), _read(os.path.join(d, "memory.current"))
        if cap is None and used is None:
            continue
        known = True
        if cap and cap != "max" and used is not None:
            try:
                free = min(free, (float(cap) - float(used)) / 2**20)
            except ValueError:
                pass
    for d in _cgroup_dirs("memory"):                                     # v1
        cap, used = _read(os.path.join(d, "memory.limit_in_bytes")), _read(os.path.join(d, "memory.usage_in_bytes"))
        if cap is None:
            continue
        known = True
        try:
            if float(cap) < _V1_NO_LIMIT and used is not None:
                free = min(free, (float(cap) - float(used)) / 2**20)
        except ValueError:
            pass
    return max(0.0, free) if known else None


def _cgroup_cpus() -> float | None:
    """The CPUs this process's cgroups allow (quota / period, the tightest level); inf when readable with no quota;
    None when no cgroup CPU file can be read."""
    cpus, known = float("inf"), False
    for d in _cgroup_dirs(""):                                           # v2: "max 100000" or "200000 100000"
        text = _read(os.path.join(d, "cpu.max"))
        if text is None:
            continue
        known = True
        q = text.split()
        if len(q) == 2 and q[0] != "max":
            try:
                cpus = min(cpus, float(q[0]) / float(q[1]))
            except (ValueError, ZeroDivisionError):
                pass
    for d in _cgroup_dirs("cpu"):                                        # v1
        quota, period = _read(os.path.join(d, "cpu.cfs_quota_us")), _read(os.path.join(d, "cpu.cfs_period_us"))
        if quota is None:
            continue
        known = True
        try:
            if float(quota) > 0 and period:
                cpus = min(cpus, float(quota) / float(period))
        except (ValueError, ZeroDivisionError):
            pass
    return cpus if known else None


def _own_mb() -> float:
    """This process's resident memory, MB."""
    for line in (_read("/proc/self/status") or "").splitlines():
        if line.startswith("VmRSS:"):
            return float(line.split()[1]) / 1024.0
    return 0.0


def _cores() -> int:
    try:
        n = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        n = os.cpu_count() or 1
    return max(1, n)


def limits() -> dict:
    """What this machine lets the pool use, read as a container sees it: `cpus` (the CPUs this process may run on, cut
    to the cgroup's quota), `free_mb` (MemAvailable, cut to the cgroup's limit less its use and to MEMORY_ENV less this
    process), and `known` - False when neither a cgroup file nor MEMORY_ENV says a limit (a sandbox: /proc/meminfo and
    the cpu count may be the host's)."""
    cpus: float = float(_cores())
    quota = _cgroup_cpus()
    if quota is not None:
        cpus = min(cpus, max(1.0, quota))
    free = _available_mb() or float("inf")
    cg = _cgroup_memory_mb()
    if cg is not None:
        free = min(free, cg)
    env = optional_env("HEXERA_SHELL_MEMORY_MB", "").strip()
    stated = None
    if env:
        try:
            stated = float(env)
        except ValueError:
            stated = None
    if stated is not None and stated > 0:
        free = min(free, max(0.0, stated - _own_mb()))
    return {"cpus": max(1, int(cpus)), "free_mb": free,
            "known": cg is not None or quota is not None or (stated is not None and stated > 0)}


def pool_off() -> bool:
    """True once a child of this process was killed from outside: the pieces are made here from then on."""
    return _POOL_OFF["off"]


def workers(n_items: int, min_items: int = MIN_ITEMS, worker_mb: float = WORKER_MB) -> int:
    """How many children to share `n_items` pieces among: the CPUs and the memory this process may use as a container
    sees them (`limits`: each child planned at `worker_mb` or this process's own size, the larger; KEEP_FREE_MB kept),
    MAX_WORKERS and the pieces themselves; WORKERS_ENV overrides the CPUs and MAX_WORKERS, never the memory. No limit readable (no cgroup, no MEMORY_ENV): UNKNOWN_LIMIT_
    WORKERS unless WORKERS_ENV says. After a child was killed (pool_off): 1. 1: no child."""
    import multiprocessing as mp

    if n_items < max(2, min_items) or "fork" not in mp.get_all_start_methods() or pool_off():
        return 1
    lim = limits()
    env = optional_env("HEXERA_SHELL_WORKERS", "").strip()
    if env:
        try:
            want = int(env)
        except ValueError:
            want = 0
        if want <= 1:
            return 1
    elif not lim["known"]:
        want = min(UNKNOWN_LIMIT_WORKERS, lim["cpus"])
    else:
        want = min(MAX_WORKERS, lim["cpus"])
    free = lim["free_mb"]
    plan = max(worker_mb, _own_mb(), 1.0)          # a child may come to hold what its parent holds
    by_memory = MAX_WORKERS if free == float("inf") else int(max(0.0, free - KEEP_FREE_MB) // plan)
    return max(1, min(want, by_memory, n_items))


def _pack(value: Any, shapes: list) -> Any:
    from OCP.TopoDS import TopoDS_Shape

    if isinstance(value, TopoDS_Shape):
        shapes.append(value)
        return _Shape(len(shapes) - 1)
    if isinstance(value, list):
        return [_pack(v, shapes) for v in value]
    if isinstance(value, tuple):
        return tuple(_pack(v, shapes) for v in value)
    if isinstance(value, dict):
        return {k: _pack(v, shapes) for k, v in value.items()}
    return value


def _unpack(value: Any, shapes: list) -> Any:
    if isinstance(value, _Shape):
        return shapes[value.n]
    if isinstance(value, list):
        return [_unpack(v, shapes) for v in value]
    if isinstance(value, tuple):
        return tuple(_unpack(v, shapes) for v in value)
    if isinstance(value, dict):
        return {k: _unpack(v, shapes) for k, v in value.items()}
    return value


def _write_shapes(shapes: list, path: str) -> None:
    from OCP.BinTools import BinTools
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    comp = TopoDS_Compound()
    b = BRep_Builder()
    b.MakeCompound(comp)
    for s in shapes:
        b.Add(comp, s)
    BinTools.Write_s(comp, path)


def _read_shapes(path: str) -> list:
    from OCP.BinTools import BinTools
    from OCP.TopoDS import TopoDS_Iterator, TopoDS_Shape

    comp = TopoDS_Shape()
    if not BinTools.Read_s(comp, path):
        raise ValueError("a child's shapes could not be read back")
    from OCP.TopAbs import TopAbs_ShapeEnum as K
    from OCP.TopoDS import TopoDS

    cast = {K.TopAbs_FACE: TopoDS.Face_s, K.TopAbs_EDGE: TopoDS.Edge_s, K.TopAbs_VERTEX: TopoDS.Vertex_s,
            K.TopAbs_WIRE: TopoDS.Wire_s, K.TopAbs_SHELL: TopoDS.Shell_s, K.TopAbs_SOLID: TopoDS.Solid_s,
            K.TopAbs_COMPOUND: TopoDS.Compound_s, K.TopAbs_COMPSOLID: TopoDS.CompSolid_s}
    out = []
    it = TopoDS_Iterator(comp, True, True)
    while it.More():
        s = it.Value()
        out.append(cast[s.ShapeType()](s))      # each as the type it was written as (a face as a face)
        it.Next()
    return out


def _handed_back(v: Any, path: str) -> Any:
    # a piece made here, handed back exactly as a child hands it back: its shapes through one binary BRep file. Reading
    # a shape back renormalises its directions (the last bit of a few numbers moves), so without this a piece made
    # here and one made in a child would differ in their last bits - and the answer with the cores and the memory free
    shapes: list = []
    packed = _pack(v, shapes)
    if not shapes:
        return v
    _write_shapes(shapes, path)
    return _unpack(packed, _read_shapes(path))


def _here(fn: Callable, items: list, idx: list[int], out: list, tmp: str) -> None:
    for i in idx:
        out[i] = _handed_back(fn(items[i]), os.path.join(tmp, f"here_{i}.brep"))


_FAILED = object()
#: what fork_map gives for a piece its deadline passed before (the piece is not made here: there is no time left)
LATE = object()


def _child(fn: Callable, items: list, nxt, base: str) -> None:
    # takes the next piece not yet taken (a long piece holds up no other) and writes each answer as it is made
    while True:
        with nxt.get_lock():
            i = nxt.value
            nxt.value += 1
        if i >= len(items):
            return
        try:
            ok, v = True, fn(items[i])
        except Exception as exc:  # noqa: BLE001 - made again in the parent, as before
            ok, v = False, f"{type(exc).__name__}: {exc}"
        shapes: list = []
        packed = _pack(v, shapes) if ok else v
        _write_shapes(shapes, f"{base}_{i}.brep")
        with open(f"{base}_{i}.part", "wb") as fh:
            pickle.dump((ok, packed), fh, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(f"{base}_{i}.part", f"{base}_{i}.pkl")


def _stop(p) -> None:
    # the worker and every process it started (a general join's own child): one process group
    import signal

    try:
        os.killpg(p.pid, signal.SIGKILL)
    except OSError:
        p.kill()
    p.join(5)


def fork_map(fn: Callable[[Any], Any], items: list, *, n_workers: int | None = None, what: str = "pieces",
             min_items: int = MIN_ITEMS, worker_mb: float = WORKER_MB, deadline: float | None = None) -> list:
    """[fn(x) for x in items], the items shared among forked children (see the module). `n_workers`: the children
    (default `workers`); 1 makes everything here, as before (each piece's shapes as they were made), and so do
    fewer pieces than `min_items` (on every machine alike). Pieces made here for the machine's sake (one core, little
    memory free, a child that failed) are handed back through the same files as a child's, so the answer never
    depends on the cores or the memory free. `deadline` (time.monotonic()): the pieces still unmade then are given as
    LATE - the pieces made by then are kept - and the workers are stopped; with a deadline the pieces are made in at
    least one child (so it can be stopped) wherever the system can fork."""
    import multiprocessing as mp
    import time

    items = list(items)
    w = workers(len(items), min_items, worker_mb) if n_workers is None else max(1, min(int(n_workers), len(items)))
    if pool_off():
        w = 1                                       # a child was killed here before: no pool again
    forkable = "fork" in mp.get_all_start_methods()
    pinned = n_workers is not None and int(n_workers) <= 1
    few = n_workers is None and len(items) < max(2, min_items)
    if (pinned or few) and deadline is None:
        return [fn(x) for x in items]
    if w <= 1 and not (deadline is not None and forkable and items):
        here: list = [None] * len(items)
        with tempfile.TemporaryDirectory(prefix="shell_here_") as tmp:
            _here(fn, items, list(range(len(items))), here, tmp)
        return here
    ctx = mp.get_context("fork")
    out: list = [_FAILED] * len(items)
    late = False
    with tempfile.TemporaryDirectory(prefix="shell_fork_") as tmp:
        nxt = ctx.Value("l", 0)
        procs = []
        for k in range(w):
            base = os.path.join(tmp, f"w{k}")

            def run(base=base) -> None:
                try:
                    os.setpgid(0, 0)
                    _child(fn, items, nxt, base)
                finally:
                    os._exit(0)

            p = ctx.Process(target=run, daemon=False)      # (a body's worker forks its general join)
            p.start()
            procs.append(p)
        killed = 0
        for p in procs:
            p.join(None if deadline is None else max(0.0, deadline - time.monotonic()))
            if p.is_alive():
                late = True
                _stop(p)
            elif (p.exitcode or 0) < 0:
                killed += 1                         # killed from outside (SIGKILL: the memory killer, most likely)
        if killed:
            _POOL_OFF["off"] = True
            logger.warning("shell: %d of %d workers making the %s were killed (memory, most likely); their pieces are "
                           "made here, and this run uses no more workers", killed, w, what)
        for k in range(w):
            base = os.path.join(tmp, f"w{k}")
            for i in range(len(items)):
                if out[i] is not _FAILED or not os.path.exists(f"{base}_{i}.pkl"):
                    continue
                try:
                    shapes = _read_shapes(f"{base}_{i}.brep")
                    with open(f"{base}_{i}.pkl", "rb") as fh:
                        ok, v = pickle.load(fh)  # noqa: S301 - written by our own forked child, just now
                except Exception as exc:  # noqa: BLE001 - made here
                    logger.warning("shell: one of the %s could not be read back from its worker (%s); it is made "
                                   "here", what, type(exc).__name__)
                    continue
                if ok:
                    out[i] = _unpack(v, shapes)
                else:
                    logger.info("shell: one of the %s failed in a worker (%s); it is made here", what, v)
    redo = [i for i, v in enumerate(out) if v is _FAILED]
    if redo and late:
        for i in redo:
            out[i] = LATE
    elif redo:
        with tempfile.TemporaryDirectory(prefix="shell_here_") as tmp:
            _here(fn, items, redo, out, tmp)
    if late:
        logger.warning("shell: %d of the %s were not made by their deadline", sum(1 for v in out if v is LATE), what)
    return out
