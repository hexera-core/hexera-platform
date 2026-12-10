# Responsibility: Run the shell mesh's clean-up steps part by part - the connected pieces of the mesh, which share no
# node (the bodies of an assembly: a shell mesh joins nothing between them, bolts come later) - on several CPU cores at
# once, with the same answer on one core or many.
# Boundaries: no meshing decision of its own: a step is the caller's function, run on one piece's elements exactly as
# it would run alone. Forked children hand their pieces back through pickled files; a child that dies or fails is never
# the run's end: its pieces are made again here, one by one.
# Collaborates with: engines/gmsh/shell_adapter.py (_mesh_once_core's clean-up chain, SHMESH-21k), engines/shell_quality
# (TICK, the clean-up's work count the shell mesh's beat reads).
"""SHMESH-21k: THE CLEAN-UP STEPS RUN PART BY PART, ON EVERY CORE.

`node_parts` labels each node with its connected piece of the mesh (elements sharing a node are one piece). `run(fn,
...)` runs `fn(xyz, quads, trias, q_face, t_face) -> (xyz, quads, trias, q_face, t_face, extra)` once per piece - always
per piece, whatever the cores, so the answer never depends on them - shared out among forked children (piece i to
child i mod W), and puts the pieces back together in piece order. A mesh of one piece runs as before, in this process,
on the arrays as given.
"""
from __future__ import annotations

import logging
import os
import pickle
import tempfile
import time
from collections.abc import Callable
from typing import Any

import numpy as np

from meshpipeline.settings.env import optional_env

logger = logging.getLogger(__name__)

#: SHMESH-21k: on (False: every step runs on the whole mesh in this process, as before)
PER_PART = True
#: the environment variable that sets the children (0 or 1: none - every piece made here, one after another)
WORKERS_ENV = "HEXERA_SHELL_WORKERS"
#: the most children at once
MAX_WORKERS = 16
#: a mesh under this many elements runs its pieces here (a fork and its files cost more than they save)
MIN_ELEMENTS = 4000
#: memory kept free for the rest of the machine, and planned per child on top of the parent's, MB
KEEP_FREE_MB = 1024.0
WORKER_MB = 300.0


def node_parts(n_nodes: int, quads: np.ndarray, trias: np.ndarray) -> np.ndarray:
    """Each node's piece (0, 1, ... in order of each piece's smallest node; -1 for a node no element uses)."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    a_l, b_l = [], []
    used = np.zeros(n_nodes, dtype=bool)
    for els in (np.asarray(quads, dtype=np.int64).reshape(-1, 4), np.asarray(trias, dtype=np.int64).reshape(-1, 3)):
        if not len(els):
            continue
        used[els.ravel()] = True
        for j in range(1, els.shape[1]):
            a_l.append(els[:, 0])
            b_l.append(els[:, j])
    out = np.full(n_nodes, -1, dtype=np.int64)
    if not a_l:
        return out
    a, b = np.concatenate(a_l), np.concatenate(b_l)
    g = coo_matrix((np.ones(len(a), dtype=np.int8), (a, b)), shape=(n_nodes, n_nodes))
    _n, lab = connected_components(g, directed=False)
    # (renumbered in order of each piece's smallest node: np.unique's first index of each label)
    lab_u = lab[used]
    first: dict[int, int] = {}
    for node, lb in zip(np.flatnonzero(used).tolist(), lab_u.tolist(), strict=True):
        first.setdefault(lb, node)
    order = {lb: k for k, lb in enumerate(sorted(first, key=lambda lb_: first[lb_]))}
    out[used] = np.array([order[lb] for lb in lab_u.tolist()], dtype=np.int64)
    return out


def workers(n_pieces: int, n_elements: int, worker_mb: float | None = None) -> int:
    """How many children to share `n_pieces` pieces of a mesh of `n_elements` among (1: none); `worker_mb`: the
    memory each is planned to need (WORKER_MB)."""
    import multiprocessing as mp

    if n_pieces < 2 or n_elements < MIN_ELEMENTS or "fork" not in mp.get_all_start_methods():
        return 1
    env = optional_env("HEXERA_SHELL_WORKERS", "").strip()
    if env:
        try:
            want = int(env)
        except ValueError:
            want = 0
        if want <= 1:
            return 1
    else:
        want = min(MAX_WORKERS, os.cpu_count() or 1)
    try:
        with open("/proc/meminfo") as fh:
            avail = next(float(x.split()[1]) / 1024.0 for x in fh if x.startswith("MemAvailable:"))
        by_memory = int(max(0.0, avail - KEEP_FREE_MB) // float(worker_mb or WORKER_MB))
    except (OSError, StopIteration, ValueError):
        by_memory = want
    return max(1, min(want, by_memory, n_pieces))


class _SharedTick:
    """shell_quality.TICK in a child: its count kept in a slot of memory the parent reads."""

    __slots__ = ("buf", "slot")

    def __init__(self, buf: np.ndarray, slot: int) -> None:
        self.buf, self.slot = buf, slot

    def __getitem__(self, _i: int) -> int:
        return int(self.buf[self.slot])

    def __setitem__(self, _i: int, v: int) -> None:
        self.buf[self.slot] = v


def fork_map(fn: Callable[[Any], Any], items: list, n_workers: int) -> list:
    """[fn(x) for x in items], shared among `n_workers` forked children (item i to child i mod n); a child that fails
    has its items made here. The children's clean-up work counts add to this process's TICK as they go."""
    from meshpipeline.engines import shell_quality

    if n_workers <= 1 or len(items) < 2:
        return [fn(x) for x in items]
    import mmap

    n = min(n_workers, len(items))
    mem = mmap.mmap(-1, 8 * n)
    ticks = np.frombuffer(mem, dtype=np.int64, count=n)
    base = int(shell_quality.TICK[0])
    out: list = [None] * len(items)
    done = [False] * len(items)
    pids: dict[int, int] = {}
    with tempfile.TemporaryDirectory(prefix="shell_parts_") as tmp:
        try:
            for k in range(n):
                pid = os.fork()
                if pid == 0:            # pragma: no cover - the child
                    code = 0
                    try:
                        shell_quality.TICK = _SharedTick(ticks, k)  # type: ignore[assignment]
                        got = [(i, fn(items[i])) for i in range(k, len(items), n)]
                        with open(os.path.join(tmp, f"{k}.pkl"), "wb") as fh:
                            pickle.dump(got, fh, protocol=pickle.HIGHEST_PROTOCOL)
                    except BaseException:  # noqa: BLE001 - its pieces are made again in the parent
                        code = 1
                    finally:
                        os._exit(code)
                pids[pid] = k
            left = dict(pids)
            while left:
                for pid in list(left):
                    got_pid, _status = os.waitpid(pid, os.WNOHANG)
                    if got_pid:
                        left.pop(pid)
                shell_quality.TICK[0] = base + int(ticks.sum())
                if left:
                    time.sleep(0.02)
            for k in range(n):
                try:
                    with open(os.path.join(tmp, f"{k}.pkl"), "rb") as fh:
                        for i, v in pickle.load(fh):  # noqa: S301 - our own forked children's answers
                            out[i], done[i] = v, True
                except (OSError, EOFError, pickle.UnpicklingError):
                    pass
        finally:
            for pid in list(pids):
                try:
                    os.kill(pid, 9)
                    os.waitpid(pid, 0)
                except (ProcessLookupError, ChildProcessError, OSError):
                    pass
            del ticks
            mem.close()
    again = [i for i in range(len(items)) if not done[i]]
    if again:
        logger.info("shell clean-up: %d piece(s) made again here (a child failed)", len(again))
        for i in again:
            out[i] = fn(items[i])
    return out


def run(fn: Callable, xyz: np.ndarray, quads: np.ndarray, trias: np.ndarray, q_face: list[int], t_face: list[int],
        parts: np.ndarray | None) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[int], list[int], list]:
    """`fn` once per piece of the mesh (`parts`: node_parts), on several cores; the pieces put back together in piece
    order. Returns (xyz, quads, trias, q_face, t_face, the extras of the pieces in order). One piece (or PER_PART off,
    or no parts): `fn` on the whole, here."""
    quads = np.asarray(quads, dtype=np.int64).reshape(-1, 4)
    trias = np.asarray(trias, dtype=np.int64).reshape(-1, 3)
    q_face, t_face = list(q_face), list(t_face)
    if parts is None or not PER_PART:
        x, q, t, qf, tf, extra = fn(xyz, quads, trias, q_face, t_face)
        return x, q, t, qf, tf, [extra]
    qp = parts[quads[:, 0]] if len(quads) else np.zeros(0, dtype=np.int64)
    tp = parts[trias[:, 0]] if len(trias) else np.zeros(0, dtype=np.int64)
    labels = np.unique(np.concatenate([qp, tp]))
    if len(labels) < 2:
        x, q, t, qf, tf, extra = fn(xyz, quads, trias, q_face, t_face)
        return x, q, t, qf, tf, [extra]
    qfa, tfa = np.asarray(q_face, dtype=np.int64), np.asarray(t_face, dtype=np.int64)
    pieces = []
    for lab in labels.tolist():
        qi, ti = np.flatnonzero(qp == lab), np.flatnonzero(tp == lab)
        pieces.append((quads[qi], trias[ti], qfa[qi].tolist(), tfa[ti].tolist()))

    def one(piece):
        q_, t_, qf_, tf_ = piece
        x_, q2, t2, qf2, tf2, extra_ = fn(xyz, q_, t_, qf_, tf_)
        if len(x_) != len(xyz):
            raise ValueError("a clean-up step changed the node count of a piece")
        nodes = np.unique(np.concatenate([np.asarray(q2, dtype=np.int64).ravel(),
                                          np.asarray(t2, dtype=np.int64).ravel(),
                                          q_.ravel(), t_.ravel()]))
        return (nodes, np.asarray(x_)[nodes], np.asarray(q2, dtype=np.int64).reshape(-1, 4),
                np.asarray(t2, dtype=np.int64).reshape(-1, 3), list(qf2), list(tf2), extra_)

    got = fork_map(one, pieces, workers(len(pieces), len(quads) + len(trias)))
    x = np.array(xyz, dtype=float, copy=True)
    qs, ts, qfs, tfs, extras = [], [], [], [], []
    for nodes, xn, q2, t2, qf2, tf2, extra_ in got:
        x[nodes] = xn
        qs.append(q2)
        ts.append(t2)
        qfs += qf2
        tfs += tf2
        extras.append(extra_)
    return (x, np.vstack(qs) if qs else quads[:0], np.vstack(ts) if ts else trias[:0], qfs, tfs, extras)


def summed(extras: list) -> Any:
    """The pieces' extras together: numbers added, dicts added key by key, None for none."""
    vals = [e for e in extras if e is not None]
    if not vals:
        return None
    if isinstance(vals[0], dict):
        out: dict = {}
        for e in vals:
            for k, v in e.items():
                out[k] = out.get(k, 0) + v if isinstance(v, (int, float)) else v
        return out
    return sum(vals)


__all__ = ["PER_PART", "WORKERS_ENV", "MAX_WORKERS", "MIN_ELEMENTS", "node_parts", "workers", "fork_map", "run",
           "summed"]
