# Responsibility: Declare the per-job RUN LOG - one ordered, structured stream per job that says what the worker,
#                 the graph's nodes, the mesh launches and the CRS agents did, so one run can be followed end to end
#                 (after it finished, or live while it runs) from the admin console.
# Owns: the record shape (`entry`), the store Protocol and its binding, `record` / `record_many` (never raise) and
#       `read`, and `CrsRelay` (CRS v5 engine events -> this log, batched off the repair's thread).
# Boundaries: stores nothing itself (adapters/run_log/redis.py does). Diagnostics only: nothing here may fail or
#             slow a run - an unbound store, a dead Redis or a bad field is a dropped line, never an exception.
# Collaborates with: adapters/pipeline_execution/celery.py (job lifecycle), pipeline/graph.py (node timings),
#                    pipeline/repair_attempt.py (the CRS relay), api/v1/admin_ops.py (the admin read).
"""The per-job run log.

A RECORD is a flat JSON object: `ts` (ISO UTC), `job_id`, `source` (`job` | `node` | `mesh` | `crs`), `event`,
`severity`, `host`/`pid` (which machine said it: a fleet VM's hostname is its instance name), then the event's own fields. The store adds `seq` (per job,
monotonic) so a live reader asks for "everything after seq N". CRS records carry the engine's own fields as they
are (`phase`, `round`, `defect_*`, `op`, `file_sha256`, `file_name`, timings, memory, `exc_type`/`traceback`).
Each record is also written to the process log (JSON in the cloud: Cloud Logging) with `job_id` and `event`, so the
same run can be followed with `gcloud logging read 'jsonPayload.job_id="<id>"'`.
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
import os
import socket
import threading
import traceback
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Protocol, runtime_checkable

logger = logging.getLogger("meshpipeline.run_log")

SOURCES = ("job", "node", "mesh", "crs")
#: a string field is kept to this many characters (head and tail: an error's end is the useful part)
MAX_STR = 4000
#: a whole record is kept under this many characters; the largest fields are replaced by a marker until it fits
MAX_RECORD = 16_000
TRACEBACK_LINES = 25
#: CRS events that are only noise in a timeline are not stored (the engine's own log keeps them)
CRS_SKIP = frozenset({"diagnosed_keys"})


@runtime_checkable
class RunLogStore(Protocol):
    def append(self, job_id: str, records: list[dict[str, Any]]) -> None:
        """Append `records` (in order) to the job's log, giving each a `seq`."""
        ...

    def read(self, job_id: str, *, after: int = 0, limit: int = 1000) -> list[dict[str, Any]]:
        """The job's records with `seq` > `after`, oldest first, at most `limit`."""
        ...


_store: RunLogStore | None = None


def set_run_log_store(store: RunLogStore | None) -> None:
    global _store
    _store = store


def run_log_store() -> RunLogStore | None:
    return _store


# --------------------------------------------------------------------------- values


def _clip(text: str, limit: int = MAX_STR) -> str:
    if len(text) <= limit:
        return text
    head = limit // 3
    return f"{text[:head]} ...[{len(text) - limit} chars cut]... {text[-(limit - head):]}"


def _safe(value: Any, depth: int = 0) -> Any:
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if value == value and value not in (float("inf"), float("-inf")) else str(value)
    if isinstance(value, str):
        return _clip(value)
    if depth > 6:
        return _clip(repr(value), 400)
    if isinstance(value, dict):
        return {str(k): _safe(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        seq = list(value)
        out = [_safe(v, depth + 1) for v in seq[:100]]
        if len(seq) > 100:
            out.append(f"...[{len(seq) - 100} more]")
        return out
    return _clip(repr(value), 1000)


def _fit(rec: dict[str, Any]) -> dict[str, Any]:
    """`rec`, with its largest fields replaced by a marker until its JSON is under MAX_RECORD."""
    size = len(json.dumps(rec, default=str))
    if size <= MAX_RECORD:
        return rec
    keep = ("ts", "job_id", "source", "event", "severity", "seq", "exc_type", "exc_message")
    for key in sorted((k for k in rec if k not in keep), key=lambda k: -len(json.dumps(rec[k], default=str))):
        rec[key] = f"<dropped: {len(json.dumps(rec[key], default=str))} chars>"
        if len(json.dumps(rec, default=str)) <= MAX_RECORD:
            break
    return rec


def _now_iso() -> str:
    return _dt.datetime.now(_dt.UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _where() -> dict[str, Any]:
    return {"host": socket.gethostname(), "pid": os.getpid()}


def exception_fields(exc: BaseException) -> dict[str, Any]:
    """The exception's type, message and the tail of its traceback."""
    lines = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)).rstrip().splitlines()
    return {"exc_type": type(exc).__name__, "exc_message": _clip(str(exc), 2000),
            "traceback": "\n".join(lines[-TRACEBACK_LINES:])}


def entry(job_id: str, source: str, event: str, /, *, severity: str = "INFO", **fields: Any) -> dict[str, Any]:
    """One record, ready to store. A field named like a core key is kept as `x_<key>`."""
    rec: dict[str, Any] = {"ts": _now_iso(), "job_id": str(job_id), "source": source, "event": event,
                           "severity": severity, **_where()}
    for k, v in fields.items():
        rec[f"x_{k}" if k in ("ts", "job_id", "source", "event", "severity", "seq") else k] = _safe(v)
    return _fit(rec)


# --------------------------------------------------------------------------- writing


def _mirror(rec: dict[str, Any]) -> None:
    """The record on the process log too (Cloud Logging in the cloud). CRS chatter goes at DEBUG."""
    sev = str(rec.get("severity") or "INFO").upper()
    level = getattr(logging, "CRITICAL" if sev == "CRITICAL" else sev, logging.INFO)
    if rec.get("source") == "crs" and level < logging.WARNING:
        level = logging.DEBUG
    if not logger.isEnabledFor(level):
        return
    logger.log(level, "run_log %s/%s", rec.get("source"), rec.get("event"),
               extra={"job_id": rec.get("job_id"), "event": rec.get("event"), "run_log": rec})


#: records waiting for the writer thread, per job, in order; past this many the oldest are dropped (and counted)
QUEUE_MAX = 50_000
_q_lock = threading.Condition()
_queue: list[tuple[str, dict[str, Any]]] = []
_writer: dict[str, Any] = {"thread": None, "pid": None, "dropped": 0, "busy": False}
#: tests set this to write on the caller's thread
_inline = False


def _ensure_writer() -> None:
    if _writer["thread"] is not None and _writer["pid"] == os.getpid() and _writer["thread"].is_alive():
        return
    th = threading.Thread(target=_write_loop, name="run-log-writer", daemon=True)
    _writer.update(thread=th, pid=os.getpid())
    th.start()


def _drain_once() -> None:
    with _q_lock:
        batch, _queue[:] = list(_queue), []
        _writer["busy"] = bool(batch)
    try:
        by_job: dict[str, list[dict[str, Any]]] = {}
        for job_id, rec in batch:
            by_job.setdefault(job_id, []).append(rec)
        store = _store
        for job_id, recs in by_job.items():
            if store is None:
                break
            try:
                store.append(job_id, recs)
            except Exception:  # noqa: BLE001 - the run log never costs a run
                logger.debug("run log: append failed for job_id=%s", job_id, exc_info=True)
    finally:
        with _q_lock:
            _writer["busy"] = False
            _q_lock.notify_all()


def _write_loop() -> None:
    while True:
        with _q_lock:
            while not _queue:
                _q_lock.wait()
        _drain_once()


def flush(timeout_s: float = 5.0) -> bool:
    """Wait (at most `timeout_s`) until every queued record has been handed to the store. True when it was."""
    import time

    if _inline:
        return True
    end = time.monotonic() + timeout_s
    with _q_lock:
        while _queue or _writer["busy"]:
            left = end - time.monotonic()
            if left <= 0:
                return False
            _q_lock.wait(min(left, 0.1))
    return True


def record_many(job_id: str, records: list[dict[str, Any]]) -> None:
    """Queue `records` (built by `entry`) for `job_id`. Never raises and never waits on the store: a writer thread
    hands them over, so a slow or hung Redis never holds a graph node or the event loop."""
    if not records or not job_id:
        return
    try:
        for rec in records:
            _mirror(rec)
        if _store is None:
            return
        if _inline:
            _store.append(str(job_id), records)
            return
        with _q_lock:
            _queue.extend((str(job_id), rec) for rec in records)
            if len(_queue) > QUEUE_MAX:
                _writer["dropped"] += len(_queue) - QUEUE_MAX
                del _queue[: len(_queue) - QUEUE_MAX]
            _q_lock.notify_all()
        _ensure_writer()
    except Exception:  # noqa: BLE001 - the run log never costs a run
        logger.debug("run log: queueing failed for job_id=%s", job_id, exc_info=True)


def record(job_id: str | None, source: str, event: str, /, *, severity: str = "INFO", **fields: Any) -> None:
    """One record for `job_id` (no-op without one). Never raises."""
    if not job_id:
        return
    try:
        rec = entry(str(job_id), source, event, severity=severity, **fields)
    except Exception:  # noqa: BLE001
        return
    record_many(str(job_id), [rec])


def read(job_id: str, *, after: int = 0, limit: int = 1000) -> list[dict[str, Any]]:
    if _store is None:
        return []
    return _store.read(str(job_id), after=max(0, int(after)), limit=max(1, min(int(limit), 5000)))


# --------------------------------------------------------------------------- the job in hand

#: the job the code running in this context works for (set around each graph node; `asyncio.to_thread` carries it)
_job: ContextVar[str] = ContextVar("run_log_job", default="")


@contextmanager
def bound(job_id: str | None) -> Iterator[None]:
    """Inside the block, `current_job()` is `job_id` (for call sites that are not handed the job, e.g. a mesh)."""
    token = _job.set(str(job_id or ""))
    try:
        yield
    finally:
        _job.reset(token)


def current_job() -> str:
    return _job.get()


# --------------------------------------------------------------------------- mesh runs

#: exit codes a kernel OOM kill leaves (SIGKILL as 128+9, or a negative signal from subprocess)
_OOM_RCS = (137, -9)
_OOM_WORDS = ("out of memory", "oom-kill", "oomkilled", "memory limit", "killed process")


def mesh_launched(*, engine: str, timeout: int, run_no: int | None) -> None:
    record(current_job(), "mesh", "mesh_launch", engine=engine, timeout_s=timeout, run_no=run_no)


def mesh_ended(result: Any, *, engine: str, wall_s: float, error: BaseException | None = None) -> None:
    """A native mesh run's end: exit code, time-out, where it ran, a suspected OOM, and the log's tail."""
    job_id = current_job()
    if not job_id:
        return
    if error is not None:
        record(job_id, "mesh", "mesh_error", severity="ERROR", engine=engine, wall_s=round(wall_s, 2),
               **exception_fields(error))
        return
    r = result if isinstance(result, dict) else {}
    tail = str(r.get("log_tail") or "")
    rc = r.get("rc")
    oom = rc in _OOM_RCS or any(w in tail.lower() for w in _OOM_WORDS)
    facts = {k: v for k, v in r.items() if k not in ("log_tail", "rc") and isinstance(v, (str, int, float, bool))}
    bad = bool(r.get("timed_out")) or oom or (isinstance(rc, int) and rc != 0)
    record(job_id, "mesh", "mesh_end", severity="WARNING" if bad else "INFO", engine=engine, rc=rc,
           wall_s=round(wall_s, 2), suspected_oom=oom, log_tail=tail[-1500:], **facts)


# --------------------------------------------------------------------------- the CRS relay


class CrsRelay:
    """CRS v5 engine events (`repair_v5.events` listener records) into the job's run log, batched.

    `push` is called on the repair's thread for every engine event; it only appends to a list. A daemon thread
    flushes the list every `every_s` seconds (and `stop` flushes the rest), so a slow Redis never slows a repair
    and a live reader sees the agents' steps within a couple of seconds."""

    def __init__(self, job_id: str, *, every_s: float = 2.0) -> None:
        self.job_id = str(job_id)
        self.every_s = every_s
        self._buf: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.count = 0

    def start(self) -> CrsRelay:
        self._thread = threading.Thread(target=self._loop, name="crs-run-log", daemon=True)
        self._thread.start()
        return self

    def push(self, rec: dict[str, Any]) -> None:
        try:
            event = str(rec.get("event") or "")
            if event in CRS_SKIP:
                return
            fields = {k: v for k, v in rec.items() if k not in ("event", "severity", "ts")}
            fields["crs_ts"] = rec.get("ts")
            out = entry(self.job_id, "crs", event or "crs_event", severity=str(rec.get("severity") or "INFO"),
                        **fields)
            with self._lock:
                self._buf.append(out)
                self.count += 1
        except Exception:  # noqa: BLE001 - a listener never breaks the run
            pass

    def flush(self) -> None:
        with self._lock:
            batch, self._buf = self._buf, []
        if batch:
            record_many(self.job_id, batch)

    def _loop(self) -> None:
        while not self._stop.wait(self.every_s):
            self.flush()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
        self.flush()


def summary(records: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Counts a reader shows above the timeline: records per source, errors, and the files the CRS saw."""
    by_source: dict[str, int] = {}
    errors = 0
    files: dict[str, str] = {}
    for rec in records:
        by_source[str(rec.get("source"))] = by_source.get(str(rec.get("source")), 0) + 1
        if str(rec.get("severity")) in ("ERROR", "CRITICAL"):
            errors += 1
        sha = rec.get("file_sha256")
        if isinstance(sha, str) and sha:
            files.setdefault(sha, str(rec.get("file_name") or ""))
    return {"by_source": by_source, "errors": errors, "files": [{"sha256": k, "name": v} for k, v in files.items()]}


__all__ = ["CRS_SKIP", "SOURCES", "CrsRelay", "RunLogStore", "bound", "current_job", "entry", "exception_fields", "flush",
           "mesh_ended", "mesh_launched", "read", "record", "record_many", "run_log_store", "set_run_log_store",
           "summary"]
