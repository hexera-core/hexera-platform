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

logger = logging.getLogger(__name__)

#: the most children at once. Measured (Dec 2026, 19 parts at 1-32 workers, same answer at every count): the time
#: stops falling at 8-16 children; 32 helps only 20-body assemblies a little (51 -> 48 s)
MAX_WORKERS = 16
#: the memory each child is planned to need on top of the parent's, MB: the largest child measured (a 4,000-face
#: plate) peaked at 1.24 GB, most at 0.2-0.7 GB. With KEEP_FREE_MB a 16 GB machine gets about 8 children, 32 GB 16
WORKER_MB = 1300.0
#: memory kept free for the parent (peaks at ~1.2 GB) and the rest of the machine, MB
KEEP_FREE_MB = 2048.0
#: fewer pieces than this are made here (a fork and its files cost more than a few pieces)
MIN_ITEMS = 24
#: the environment variable that sets the children (0 or 1: none, everything here, as before)
WORKERS_ENV = "HEXERA_SHELL_WORKERS"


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


def workers(n_items: int, min_items: int = MIN_ITEMS, worker_mb: float = WORKER_MB) -> int:
    """How many children to share `n_items` pieces among: the cores, the memory free (WORKER_MB each, KEEP_FREE_MB
    kept), MAX_WORKERS and the pieces themselves; WORKERS_ENV overrides the cores and MAX_WORKERS. 1: no child."""
    import multiprocessing as mp

    if n_items < max(2, min_items) or "fork" not in mp.get_all_start_methods():
        return 1
    env = os.environ.get(WORKERS_ENV, "").strip()
    if env:
        try:
            want = int(env)
        except ValueError:
            want = 0
        if want <= 1:
            return 1
    else:
        want = min(MAX_WORKERS, os.cpu_count() or 1)
    by_memory = int(max(0.0, _available_mb() - KEEP_FREE_MB) // max(worker_mb, 1.0))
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
        for p in procs:
            p.join(None if deadline is None else max(0.0, deadline - time.monotonic()))
            if p.is_alive():
                late = True
                _stop(p)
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
