# Responsibility: Keep a running job's lease while its worker is busy in one long step that the in-process beat cannot interrupt.
# Owns: the keeper process beside a running job, when it renews on the job's behalf, and when it lets the lease lapse.
# Boundaries: it renews the lease - and moves the deadline on progress, exactly as the beat does - and nothing else, never the job's state; the claim, the fence and the beat stay persistence/lease.py's and pipeline_run's.
# Collaborates with: application/pipeline_run.py (starts it, marks the beat), persistence/lease.py (the renewal), sandbox/liveness.py.
"""A job is never lost to its own long step.

WHAT HAPPENED. dev-areen, 25 Oct, a 72-case FEA assembly run: helmholtz_coil, odri_biped,
ox_mc_laser and ender3_full stopped logging inside the builder's "preparing a metre-normalised
surface" while the worker process stayed alive. The lease beat is a task on the run's event loop,
and that step ran ON the loop: CAD import and tessellation of a big assembly, minutes of native
work that also holds the GIL. Nothing renewed the lease, it lapsed, the reaper re-ran the job, the
re-run met the same step, and the job ended as "worker lost" - or, for ender3_full, as a poison job
after five deliveries. No mesher had started.

THE KEEPER. A small process started beside every leased run. It cannot be starved: it has its own
interpreter, its own GIL and its own database connection. While the in-process beat runs, the
keeper only watches (the beat marks a file every tick). When the beat has been silent for longer
than two ticks, the keeper looks at the worker's process tree (sandbox/liveness): while it is still
burning CPU, changing its memory, or its children are, the job is working, and the keeper renews
the lease on its behalf. A worker that shows no sign of life for the stall window is stuck, and the
keeper lets the lease lapse exactly as before - so a hung worker is still taken over, and a busy one
never is. The pipeline deadline moves on progress alone (application/pipeline_budget), so a step
that never ends still meets it; the keeper moves it on the same progress the beat would have seen.

A JOB WHOSE MESH RUNS ELSEWHERE (28 Oct, the cyclone, job adf9412b): its worker waits on a VM or the
Cloud Run mesh job and is rightly idle - no CPU, no memory change. Read by its CPU alone, a 7-hour
remote mesh looked dead, and the job lost its lease minutes before its result came back. So the
worker also marks every time it hears from its remote (its beacon written again), and every sign of
progress (its output moved, or its processes worked - runtime/mesh_runner's `alive_at`): the keeper
renews while the remote is heard within the stall window and moves the deadline on its progress. A
remote that goes silent for the window (its machine gone) is still let go, as a stuck worker is.

It ends when the run ends (its stdin is closed), when the worker process is gone (stdin reaches EOF
and the parent changes), or when the lease is no longer this worker's.

A WORKER THAT DIES IS SAID AT ONCE (dev, 3 Dec: the review's renderer segfaulted, the worker process
died, and the job sat for forty minutes until its lease ran out and the reaper found it - the user
watching "Reviewing the mesh..." the whole time). The keeper is the one process that outlives its
worker AND holds the exact claim. A run that ends says so first ("stop" on the keeper's stdin, then
the close); a stdin that reaches its end without it, or a parent that changes, is a worker process
that died mid-run - a crash, the OOM killer, a hard time limit. The keeper then ends that claim and
runs the stalled-job sweep itself (runtime/lost_worker), so the job is re-run - or failed truthfully
- within seconds rather than at the end of two lease periods. Only this claim is touched (its
generation and token are compared under the row lock), so a job a newer worker already holds is left
alone; a machine that dies whole, keeper and all, is still found by the lease.
"""
from __future__ import annotations

import io
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

#: named, not __name__: the keeper runs as __main__ (python -m), and its lines must read as its own
logger = logging.getLogger("meshpipeline.application.lease_keeper")

#: Unit tests that fake the lease turn the keeper off with it (tests/unit/conftest.py).
ENABLED = True
#: How long the worker may show no sign of life before the keeper stops renewing for it - the same
#: window that marks a native run as stuck (engines/gmsh/gmsh_runner.FEA_STALL_WINDOW_S).
STALL_WINDOW_S = 900.0
#: The renewal the keeper calls, as "module:function" - overridable for its own tests.
DEFAULT_RENEW = "meshpipeline.application.lease_keeper:renew_in_database"
#: What the keeper calls when its worker died mid-run, as "module:function" - overridable for its tests.
DEFAULT_RECOVER = "meshpipeline.runtime.lost_worker:recover"
#: The line a run that ends writes before it closes the keeper's stdin: without it, the close is a death.
STOP_LINE = b"stop\n"
#: The marks the worker touches (contracts/progress_clock): its remote mesher heard from, and progress.
REMOTE_MARK = "remote"
PROGRESS_MARK = "progress"


def fresh_window(interval_s: float) -> float:
    """How old the in-process beat's mark may be while the beat still counts as running: two ticks
    and a margin, so one slow tick (a database blip) never sends the keeper in."""
    return 2.0 * float(interval_s) + 15.0


def decide(*, beat_age_s: float | None, life_age_s: float, fresh_s: float, stall_s: float,
           remote_age_s: float | None = None) -> str:
    """What the keeper does at one look:
    * "watch" - the in-process beat is running; nothing to do;
    * "renew" - the beat is silent but the job is working: the worker shows a sign of life within
      the window, or the remote mesher it waits on was heard from within it (RUN-4: a worker waiting
      on a VM or the Cloud Run mesh job is rightly idle - its CPU says nothing about the job);
    * "hold"  - the beat is silent, the worker has shown no life and no remote has been heard for the
      window: it is stuck (or its remote is gone), and the lease is left to lapse."""
    if beat_age_s is not None and beat_age_s <= fresh_s:
        return "watch"
    if life_age_s <= stall_s:
        return "renew"
    if remote_age_s is not None and remote_age_s <= stall_s:
        return "renew"
    return "hold"


@dataclass
class Keeper:
    """The parent's handle on a running keeper."""
    proc: subprocess.Popen
    beat_path: Path
    workdir: Path

    def mark_alive(self) -> None:
        """The in-process beat ran just now."""
        try:
            self.beat_path.touch()
        except OSError:
            pass

    def stop(self, *, wait_s: float = 5.0) -> None:
        from meshpipeline.contracts import progress_clock
        progress_clock.set_marks(remote=None, progress=None)
        # the run ended: said first, so the close that follows is never read as the worker dying
        try:
            if self.proc.stdin is not None:
                self.proc.stdin.write(STOP_LINE)
                self.proc.stdin.flush()
        except OSError:
            pass
        try:
            if self.proc.stdin is not None:
                self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=wait_s)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            try:
                self.proc.wait(timeout=wait_s)
            except subprocess.TimeoutExpired:
                pass
        for p in (self.beat_path, self.workdir / REMOTE_MARK, self.workdir / PROGRESS_MARK):
            try:
                p.unlink()
            except OSError:
                pass
        try:
            self.workdir.rmdir()
        except OSError:
            pass


def _ownership_dict(ownership) -> dict:
    deadline = getattr(ownership, "pipeline_deadline_at", None)
    return {"job_id": str(ownership.job_id),
            "execution_generation": int(ownership.execution_generation),
            "worker_token": str(ownership.worker_token),
            "backend": str(getattr(ownership, "backend", "") or ""),
            "pipeline_deadline_at": deadline.isoformat() if deadline is not None else None,
            "claim_epoch": int(getattr(ownership, "claim_epoch", 0) or 0),
            "fence_ttl_seconds": int(getattr(ownership, "fence_ttl_seconds", 0) or 0)}


def start(ownership, *, interval_s: float, stall_s: float = STALL_WINDOW_S,
          fresh_s: float | None = None, renew: str = DEFAULT_RENEW, recover: str = DEFAULT_RECOVER,
          env: Mapping[str, str] | None = None) -> Keeper | None:
    """Start the keeper beside the running job. Never raises: without a keeper the in-process beat
    still renews the lease as it always did, and the failure is logged."""
    if not ENABLED or ownership is None:
        return None
    try:
        workdir = Path(tempfile.mkdtemp(prefix="lease-keeper-"))
        beat = workdir / "beat"
        beat.touch()
        remote, progress = workdir / REMOTE_MARK, workdir / PROGRESS_MARK
        remote.touch()
        progress.touch()
        cfg = {"ownership": _ownership_dict(ownership), "watch_pid": os.getpid(),
               "interval_s": float(interval_s), "stall_s": float(stall_s),
               "fresh_s": float(fresh_s if fresh_s is not None else fresh_window(interval_s)),
               "beat_path": str(beat), "remote_path": str(remote), "progress_path": str(progress),
               "renew": renew, "recover": recover}
        # the worker token travels on stdin, never on the command line where `ps` would show it
        proc = subprocess.Popen([sys.executable, "-m", "meshpipeline.application.lease_keeper"],
                                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                env=dict(env) if env is not None else None, close_fds=True)
        if proc.stdin is None:
            raise RuntimeError("the keeper's stdin did not open")
        proc.stdin.write((json.dumps(cfg) + "\n").encode())
        proc.stdin.flush()
        # the remote's beacon and the job's progress, seen in this process, reach the keeper here
        from meshpipeline.contracts import progress_clock
        progress_clock.set_marks(remote=str(remote), progress=str(progress))
        return Keeper(proc=proc, beat_path=beat, workdir=workdir)
    except Exception as exc:  # noqa: BLE001 - the in-process beat still holds the lease
        logger.warning("lease keeper could not start for job %s (%s) - the in-process beat alone "
                       "renews the lease", getattr(ownership, "job_id", "?"), exc)
        return None


# #
# the keeper process
# #

def _resolve(target: str) -> Callable[[Mapping], bool]:
    import importlib
    mod, _, fn = target.partition(":")
    return getattr(importlib.import_module(mod), fn)


def renew_in_database(cfg: Mapping) -> bool:
    """Renew the lease once, as its owner (persistence/lease.heartbeat), on a connection of the
    keeper's own. False when the lease is refused: the job is over, a newer worker owns it, or
    its pipeline deadline has passed (the beat's own rules - nothing is extended here)."""
    import asyncio
    return asyncio.run(_renew_in_database(cfg))


def ownership_from(cfg: Mapping):
    """The claim the keeper was started for, as persistence/lease's ExecutionOwnership."""
    import uuid
    from datetime import datetime

    from meshpipeline.persistence.lease import ExecutionOwnership
    o = cfg["ownership"]
    return ExecutionOwnership(
        job_id=uuid.UUID(o["job_id"]), execution_generation=int(o["execution_generation"]),
        worker_token=uuid.UUID(o["worker_token"]), backend=str(o.get("backend") or ""),
        pipeline_deadline_at=(datetime.fromisoformat(o["pipeline_deadline_at"])
                              if o.get("pipeline_deadline_at") else None),
        claim_epoch=int(o.get("claim_epoch") or 0),
        fence_ttl_seconds=int(o.get("fence_ttl_seconds") or 0))


async def _renew_in_database(cfg: Mapping) -> bool:
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.pool import NullPool

    import meshpipeline.settings.providers as provcfg
    from meshpipeline.persistence.lease import LeaseRepository
    own = ownership_from(cfg)
    extend = None
    if cfg.get("extend_to") is not None:
        from datetime import UTC
        extend = datetime.fromtimestamp(float(cfg["extend_to"]), tz=UTC)
    engine = create_async_engine(provcfg.POSTGRES_DSN, poolclass=NullPool)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            ok = await LeaseRepository().heartbeat(db, own, extend_deadline_to=extend)
            await db.commit()
        return bool(ok)
    finally:
        await engine.dispose()


def _mark(path: Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def run(cfg: Mapping, stop: threading.Event, *, clock: Callable[[], float] = time.monotonic) -> str:
    """The keeper's loop; returns why it ended ("stopped", "parent_gone", "lost")."""
    from meshpipeline.sandbox.liveness import LivenessWatch
    job = str(cfg["ownership"]["job_id"])
    watch_pid = int(cfg["watch_pid"])
    interval, stall, fresh = float(cfg["interval_s"]), float(cfg["stall_s"]), float(cfg["fresh_s"])
    beat = Path(cfg["beat_path"])
    renew = _resolve(str(cfg.get("renew") or DEFAULT_RENEW))
    watch = LivenessWatch(watch_pid, (), exclude=(os.getpid(),))
    last_life = last_beat = clock()
    # the beat's age is measured on this process's monotonic clock, from when its mark last
    # CHANGED - never wall time against a file time, which a clock step (a VM's, WSL's) would skew
    seen_mark = _mark(beat)
    # the remote mesher heard from, and the job's progress (contracts/progress_clock), the same way
    remote_path = Path(cfg["remote_path"]) if cfg.get("remote_path") else None
    progress_path = Path(cfg["progress_path"]) if cfg.get("progress_path") else None
    seen_remote = _mark(remote_path) if remote_path else None
    seen_progress = _mark(progress_path) if progress_path else None
    last_remote: float | None = None
    last_progress: float | None = None
    from meshpipeline.application.pipeline_budget import PROGRESS_GRACE_S
    said = ""
    while not stop.wait(interval):
        if os.getppid() != watch_pid:
            return "parent_gone"
        now = clock()
        if watch.poll() is not None:
            last_life = now
        mark = _mark(beat)
        if mark is not None and mark != seen_mark:
            seen_mark, last_beat = mark, now
        if remote_path is not None:
            m = _mark(remote_path)
            if m is not None and m != seen_remote:
                seen_remote, last_remote = m, now
        if progress_path is not None:
            m = _mark(progress_path)
            if m is not None and m != seen_progress:
                seen_progress, last_progress = m, now
        action = decide(beat_age_s=now - last_beat, life_age_s=now - last_life, fresh_s=fresh,
                        stall_s=stall, remote_age_s=None if last_remote is None else now - last_remote)
        if action == "renew":
            # PROGRESS MOVES THE DEADLINE ON, as the in-process beat does it (pipeline_budget): a
            # job whose remote mesh is working for hours is not out of time
            ask = dict(cfg)
            if last_progress is not None and now - last_progress <= PROGRESS_GRACE_S:
                ask["extend_to"] = time.time() - (now - last_progress) + PROGRESS_GRACE_S
            try:
                owned = renew(ask)
            except Exception as exc:  # noqa: BLE001 - a blip is tried again next look
                logger.warning("lease keeper: renewal for job %s failed (%s) - trying again", job, exc)
                continue
            if not owned:
                logger.error("lease keeper: the lease of job %s was refused (the job is over, a newer "
                             "worker owns it, or its pipeline deadline has passed) - stopping", job)
                return "lost"
            if said != "renew":
                if now - last_life > stall and last_remote is not None:
                    logger.warning("lease keeper: job %s - the worker waits on its remote mesh (its "
                                   "own beat silent for %.0f s, the remote heard %.0f s ago): renewing "
                                   "its lease for it", job, now - last_beat, now - last_remote)
                else:
                    logger.warning("lease keeper: job %s - the worker is busy in one long step (its "
                                   "own beat silent for %.0f s, its processes still working): renewing "
                                   "its lease for it", job, now - last_beat)
        elif action == "hold" and said != "hold":
            logger.error("lease keeper: job %s - no sign of life from the worker for %.0f s (no CPU, "
                         "no memory change), no remote mesh heard from %s, and its beat is silent: the "
                         "lease is left to lapse", job, now - last_life,
                         "since it started" if last_remote is None else f"for {now - last_remote:.0f} s")
        said = action
    return "stopped"


def worker_died(why: str, told_to_stop: bool) -> bool:
    """Whether the keeper ended because its worker process died mid-run: its parent changed, or its
    stdin closed without the run saying it ended. A refused lease ("lost") is not a death - the job is
    over or a newer worker owns it."""
    return why == "parent_gone" or (why == "stopped" and not told_to_stop)


def recover_lost_run(cfg: Mapping) -> None:
    """Hand the dead worker's claim to the recovery (cfg["recover"]). Never raises: without it the
    lease still runs out and the reaper finds the job, as before."""
    job = str(cfg["ownership"]["job_id"])
    logger.error("lease keeper: the worker process running job %s died mid-run - ending its claim "
                 "now so the job is picked up again at once", job)
    try:
        out = _resolve(str(cfg.get("recover") or DEFAULT_RECOVER))(cfg)
        logger.warning("lease keeper: job %s after its worker died: %s", job, out)
    except Exception as exc:  # noqa: BLE001 - the lease and the reaper are still there
        logger.error("lease keeper: could not recover job %s at once (%s: %s) - its lease runs out "
                     "and the reaper takes it, as before", job, type(exc).__name__, exc)


def main() -> int:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    line = sys.stdin.buffer.readline()
    if not line:
        return 0
    cfg = json.loads(line)
    stop = threading.Event()
    told_to_stop = threading.Event()

    def _until_eof() -> None:
        # the parent says "stop" and closes stdin when its run ends; a parent that dies closes it
        # without a word
        # read1: what has arrived, without waiting for a full block (stdin is a BufferedReader)
        stdin = cast(io.BufferedReader, sys.stdin.buffer)
        try:
            while chunk := stdin.read1(4096):
                if STOP_LINE.strip() in chunk:
                    told_to_stop.set()
        except OSError:
            pass
        stop.set()

    reader = threading.Thread(target=_until_eof, name="lease-keeper-stdin", daemon=True)
    reader.start()
    why = run(cfg, stop)
    if why == "stopped":
        reader.join(timeout=1.0)          # the reader set `stop`: its last chunk is already read
    if worker_died(why, told_to_stop.is_set()):
        recover_lost_run(cfg)
    logging.shutdown()
    # at once, not through interpreter shutdown: the stdin reader may still be blocked in its read,
    # holding stdin's lock, and a normal exit would wait on it
    os._exit(0 if why in ("stopped", "parent_gone", "lost") else 1)


__all__ = ["DEFAULT_RECOVER", "DEFAULT_RENEW", "ENABLED", "STALL_WINDOW_S", "STOP_LINE", "Keeper",
           "decide", "fresh_window", "recover_lost_run", "renew_in_database", "run", "start",
           "worker_died"]


if __name__ == "__main__":
    raise SystemExit(main())
