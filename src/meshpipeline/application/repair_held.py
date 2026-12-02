# Responsibility: Keep a repair that WAITS FOR REVIEW exactly as the person reviews it, and give that same repair
#                 back when they answer - so approving delivers the reviewed part, never a fresh repair.
# Owns: the held repair's two objects (the repaired part's bytes and its record: the repair report, which carries
#       the result contract RepairResultV5 with its problems), the reference a park's items carry to them, and
#       the check that what comes back is byte for byte what was stored.
# Boundaries: object storage only, under the job's own per-generation keys (artifact_keys.held_*), which account
#             erasure derives from the job alone. No artifact row: a held part is not a deliverable until a person approves it, and is
#             then delivered as the job's repaired CAD by the ordinary terminal path. `store` never raises (a park without a held repair still parks, and
#             approving it says the repair is gone); `restore` raises HeldRepairLost and nothing else.
# Collaborates with: pipeline/repair_attempt.py (writes the held report beside the held part, restores both on the
#                    answered run), application/pipeline_run.py (stores them at the park),
#                    application/repair_review_park.py (puts the reference on the park's items),
#                    api/v1/repair_review.py (checks the reference before an approval resumes the run).
#
# WHY THIS EXISTS. The repair is not deterministic (a tournament, model entrants, the fallback search). A run that
# parked with "4 of 4 fixed, 0.921 mm" was resumed on approval by repairing the part AGAIN, and delivered whatever
# the second repair found - "2 of 4 fixed, 0.0057 mm" on slug runs of 0057_00578564. What the customer approved was
# not what they got. The approved run now restores the held repair instead of repairing.
from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: The held record's shape version.
VERSION = "held-repair/1"

#: The reference's keys, as a park's items carry it (`proposal["candidate"]`) and the answered run's directives
#: carry it on to the worker.
REF_KEYS = ("step_key", "step_sha256", "record_key", "record_sha256", "suffix")

#: What the person is told when the repair they approved can no longer be applied. Plain, and it offers the
#: re-run rather than doing one.
LOST_TEXT = ("The repaired part you reviewed is no longer stored, so we can't apply it. Your original file is "
             "unchanged. Run the repair again to get a fresh result to review.")

#: ...and when the store could not be reached, after every retry: our failure, not a missing part.
UNREACHABLE_TEXT = ("We couldn't reach the repaired part you approved just now, so nothing was applied. Your "
                    "original file is unchanged. Run the repair again to get a fresh result to review.")

#: How often a read the store failed (not "not found") is tried again, and the waits between tries: a brief
#: outage must not cost the person the repair they approved.
READ_TRIES = 5
READ_BACKOFF_S = (2.0, 4.0, 8.0, 16.0)


class HeldRepairLost(Exception):
    """The held repair is missing, expired, or not the bytes that were stored."""


class HeldRepairUnreachable(HeldRepairLost):
    """The store could not be read, every retry included. The held repair may well still be there."""


def report_path_for(held_step: Path) -> Path:
    """Where the repair node writes the held part's report, beside the held part."""
    return held_step.with_name(f"{held_step.stem}.held-report.json")


def write_report(report_dict: Mapping, held_step: Path) -> str:
    """Write the repair report next to the held part; its path, or "" when it could not be written (the park
    still happens - approving it then says the repair is gone)."""
    path = report_path_for(held_step)
    try:
        path.write_text(json.dumps(dict(report_dict), sort_keys=True, default=str))
        return str(path)
    except Exception as exc:  # noqa: BLE001 - the park matters more than its held copy
        logger.warning("repair held: the report could not be written beside the held part (%s)",
                       type(exc).__name__)
        return ""


def reference(value: Any) -> dict | None:
    """A held-repair reference, or None for anything that is not a complete one."""
    if not isinstance(value, Mapping):
        return None
    ref = {k: str(value.get(k) or "") for k in REF_KEYS}
    return ref if all(ref[k] for k in ("step_key", "step_sha256", "record_key", "record_sha256")) else None


def _sha256(path: Path) -> str:
    from meshpipeline.contracts.geometry_source import sha256_of
    return sha256_of(path)[0]


def _store_sync(*, job_id: str, generation: int, held_step: Path, report_file: Path) -> dict:
    from meshpipeline.artifact_keys import held_cad_key, held_record_key
    from meshpipeline.contracts.object_storage import get_object_store

    store = get_object_store()
    suffix = (held_step.suffix or ".step").lower()
    step_sha = _sha256(held_step)
    step_key = held_cad_key(job_id, generation)
    store.upload_file(local_path=held_step, object_key=step_key, content_type="application/octet-stream")
    record = {"version": VERSION, "step_key": step_key, "step_sha256": step_sha, "suffix": suffix,
              "report": json.loads(report_file.read_text())}
    body = json.dumps(record, sort_keys=True, default=str).encode()
    record_sha = hashlib.sha256(body).hexdigest()
    record_key = held_record_key(job_id, generation)
    fd, name = tempfile.mkstemp(prefix="held_repair_", suffix=".json")
    os.close(fd)
    scratch = Path(name)
    try:
        scratch.write_bytes(body)
        store.upload_file(local_path=scratch, object_key=record_key, content_type="application/json")
    finally:
        scratch.unlink(missing_ok=True)
    return {"step_key": step_key, "step_sha256": step_sha, "record_key": record_key,
            "record_sha256": record_sha, "suffix": suffix}


async def store(*, job_id: str, state: Mapping, generation: int = 0) -> dict | None:
    """Store the held repair a parking run leaves (`repair_attempt.held_path` and its report), and return the
    reference its review items carry - or None when there is nothing held, or it could not be stored. NEVER
    RAISES: a park without its held repair still parks; approving it then says plainly the repair is gone."""
    import asyncio

    attempt = state.get("repair_attempt") if isinstance(state, Mapping) else None
    attempt = attempt if isinstance(attempt, Mapping) else {}
    held, report = str(attempt.get("held_path") or ""), str(attempt.get("held_report_path") or "")
    if not held or not report or not Path(held).is_file() or not Path(report).is_file():
        if state.get("repair_review_wait"):
            logger.warning("repair held: a waiting repair left no held part to store - job_id=%s", job_id)
        return None
    try:
        ref = await asyncio.to_thread(_store_sync, job_id=str(job_id), generation=int(generation),
                                      held_step=Path(held),
                                      report_file=Path(report))
    except Exception as exc:  # noqa: BLE001 - see the docstring
        logger.warning("repair held: the held repair could not be stored (%s) - job_id=%s",
                       type(exc).__name__, job_id)
        return None
    logger.info("repair held: stored the repair waiting for review step=%s record=%s - job_id=%s",
                ref["step_key"], ref["record_key"], job_id)
    return ref


def present(ref: Mapping | None) -> bool:
    """Whether both held objects are still in the store. Raises only what the store raises when it cannot be
    asked (the caller says "try again", never "gone")."""
    held = reference(ref)
    if held is None:
        return False
    from meshpipeline.contracts.object_storage import get_object_store
    store_ = get_object_store()
    return store_.exists(object_key=held["record_key"]) and store_.exists(object_key=held["step_key"])


def _read(fetch, what: str, *, sleep=None):
    """`fetch()`, tried again while the store FAILS (READ_TRIES, READ_BACKOFF_S). An object that is not there
    is HeldRepairLost at once - retrying cannot bring it back; a store still failing after every try is
    HeldRepairUnreachable."""
    import time

    from meshpipeline.contracts.object_storage import ObjectNotFound

    wait = sleep or time.sleep
    for attempt in range(READ_TRIES):
        try:
            return fetch()
        except ObjectNotFound as exc:
            raise HeldRepairLost(f"the held {what} is no longer stored") from exc
        except Exception as exc:  # noqa: BLE001 - any other failure is the store's, and may pass
            if attempt + 1 >= READ_TRIES:
                raise HeldRepairUnreachable(
                    f"the held {what} could not be read ({type(exc).__name__})") from exc
            logger.warning("repair held: reading the held %s failed (%s) - trying again", what,
                           type(exc).__name__)
            wait(READ_BACKOFF_S[min(attempt, len(READ_BACKOFF_S) - 1)])
    raise HeldRepairUnreachable(f"the held {what} could not be read")


def restore(ref: Mapping | None, destination: Path, *, with_step: bool = True):
    """The held repair's report (a `RepairReport`), and - `with_step` - its repaired part written to
    `destination`, each checked against the digest stored with the park. Raises HeldRepairLost when either is
    missing, expired or not the stored bytes, and HeldRepairUnreachable when the store still fails after its
    retries; never repairs anything."""
    from meshpipeline.cad.repair.contracts import RepairReport
    from meshpipeline.contracts.object_storage import get_object_store

    held = reference(ref)
    if held is None:
        raise HeldRepairLost("no held repair is referenced")
    store_ = get_object_store()
    body = _read(lambda: store_.get_bytes(object_key=held["record_key"]), "record")
    if hashlib.sha256(body).hexdigest() != held["record_sha256"]:
        raise HeldRepairLost("the held record is not the one stored with the review")
    try:
        record = json.loads(body)
        report = RepairReport.from_dict(record["report"])
    except Exception as exc:  # noqa: BLE001
        raise HeldRepairLost(f"the held record could not be read ({type(exc).__name__})") from exc
    if not with_step:
        return report
    destination = Path(destination)
    destination.unlink(missing_ok=True)
    _read(lambda: store_.download_file(object_key=held["step_key"], destination=destination), "part")
    if not destination.is_file() or _sha256(destination) != held["step_sha256"]:
        destination.unlink(missing_ok=True)
        raise HeldRepairLost("the held part is not the one stored with the review")
    return report


__all__ = ["LOST_TEXT", "READ_TRIES", "REF_KEYS", "UNREACHABLE_TEXT", "VERSION", "HeldRepairLost",
           "HeldRepairUnreachable", "present", "reference", "report_path_for", "restore", "store", "write_report"]
