# Responsibility: Run the geometry check for an uploaded part in two steps - the scout, which
# fetches the file, measures it, pictures it with numbered stickers and stores the skin the moment
# the upload lands; and the naming, which runs once the user has said what the part is, hands the
# pictures and their words to a vision model, and stores the proposal the user confirms.
# Boundaries: orchestration. The geometry is cad/scout (exact CAD) and cad/scout_mesh (triangle
# files), the pictures render/scout_snapshots, the model call goes through the router. This module
# sequences them and never decides for the user: whatever it stores is a proposal until the confirm
# endpoint records what the user said.
from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

#: pending -> scouted (measured, pictured, code names) -> ready (named with the user's words);
#: failed and unsupported are terminal and say why.
STATUS_PENDING, STATUS_SCOUTED, STATUS_READY = "pending", "scouted", "ready"
STATUS_FAILED, STATUS_UNSUPPORTED = "failed", "unsupported"
#: THE WORKER'S LIMITS for the two steps, in seconds, FOR A SMALL FILE. Past the soft one the task
#: is told to stop and stores what it has itself; past the hard one it is killed and stores
#: nothing - and a worker whose VM is deleted mid-task stores nothing either.
#: NO GUESSED CLOCK BLOCKS A CLEAN FILE (jubilee_frame, a 46 MB printer frame of 145 solids, was
#: failed at 22 min by these numbers while the worker was still working on it): the limits a check
#: runs under grow with the file (`step_limits`), are passed to the task when it is queued and
#: written on the pending marker, so the time box the API reads the check through (`time_boxed`)
#: holds the check to its own numbers - and while the worker's heartbeat is fresh a check is never
#: called stuck at all. These numbers are only the backstop for a call that never returns.
SCOUT_SOFT_LIMIT_S, SCOUT_HARD_LIMIT_S = 900, 1200
#: What each megabyte of upload adds to the scout's limits (reading, tessellating and measuring a
#: STEP grow with its size: about 1 s/MB to read, minutes for an assembly of hundreds of solids).
SCOUT_S_PER_MB = 60.0
#: THE NAMING'S OWN WORK, for a small file and per megabyte: the pictures fetched, the vision model
#: asked, an FEA part's walls and hot spots measured. NOT what the naming step is allowed in all -
#: its first act is to WAIT for the scout (`_scout_for_naming`), and a step that waits for another
#: has to be allowed to outlive it. `step_limits` adds the two together.
NAMING_WORK_S, NAMING_WORK_PER_MB = 600, 30.0
#: How far past its soft limit a step runs before the worker kills it outright.
SCOUT_MARGIN_S, NAMING_MARGIN_S = SCOUT_HARD_LIMIT_S - SCOUT_SOFT_LIMIT_S, 300
#: The backstop's ceiling, whatever the size: a step past it is a call that will never return.
LIMIT_CEILING_S = 6 * 3600
#: How long past its hard limit a step is still believed to be running: queue time on a busy
#: fleet, and clock skew between the API and the worker.
STALE_MARGIN_S = 120.0
#: Which step a retry runs again - needed by `step_limits` below, which sizes one from the other.
RETRY_SCOUT, RETRY_NAMING = "scout", "naming"


def step_limits(step: str, size_bytes: float | int | None) -> tuple[int, int]:
    """(soft, hard) seconds for a scout or naming step on a file this big: the small-file limits
    plus the per-megabyte rate for every megabyte, hard a fixed margin past soft, under
    LIMIT_CEILING_S. A file whose size is unknown gets the small-file limits.

    THE NAMING'S LIMIT IS DERIVED FROM THE SCOUT'S, never picked beside it. The naming's first act
    is to wait for the scout's full reading, so what it needs is "however long the scout may still
    take" plus "its own work": the scout's hard limit, the margin the read path allows a worker
    past it (`time_boxed`), and NAMING_WORK_S on top.

    TWO INDEPENDENTLY PICKED NUMBERS WAS THE WHOLE DEFECT, and it was arithmetic, not bad luck on
    one file. The naming waited `NAMING_SOFT_LIMIT_S - 60` = 540 + 30/MB seconds while the scout's
    own allowance was 900 + 60/MB, so the naming gave up on EVERY file whose scout spent more than
    58% of its own allowance - by a margin that GROWS with the file (360 + 30/MB). On the first
    customer assembly (ColdPlateAssembly_CLEAN.step, 15,883,539 bytes) the naming's wait was
    1,016 s against a scout allowed 1,853 s and needing about 1,042 s, so it lost by ~26 s on
    every run, named the preview, and published a proposal with no openings and no confidence in
    the part's kind. Worse, winning that race by a second would not have helped: the wait took all
    but 60 s of the naming's own limit, so the vision call had a minute before the worker killed
    it. Both halves come from the same mistake - sizing the waiter's clock without the waited-on.

    WHERE THE DERIVATION STOPS HOLDING, and what the ask-to-upload lag has to be for it to hold
    there. The naming may wait until `requested_at + naming_soft - NAMING_LANDING_S` and the scout
    may land until `queued_at + scout_hard + STALE_MARGIN_S`, so with `d = requested_at - queued_at`
    (the user answers the purpose question some time after the upload) the naming outlives the scout
    exactly while `d >= Q`, where Q is the two offsets' difference:

        file     scout hard  naming soft  Q = the ask lag the naming needs
        0 MB          1,200        1,920  -540       the scout's clock binds, as intended
        15.9 MB       2,153        3,349  -1,016     the customer's file, with 17 min to spare
        215.3 MB     14,120       21,300  -7,000     the naming's limit hits LIMIT_CEILING_S here
        300 MB       19,200       21,300  -1,920     capped, and the margin shrinking with size
        332 MB       21,120       21,300  0          the two deadlines meet
        340 MB+      21,600       21,300  +480       the scout's limit caps too; Q stops growing

    Past 332 MB the naming's capped limit is the binder again and the 2026-10-30 defect above comes
    back: a user who answers in under Q seconds gets the PREVIEW named, with `openings: []` and
    `confidence {"input_kind": 0.0}`. Nothing in the product refuses a 332 MB upload, so this is a
    known hole and not a theoretical one - but it is the CEILING's hole, not this derivation's.

    AND THE ATTEMPT CHAIN MEASURES Q FROM THE ASK, which is `d` seconds stricter than measuring it
    from the attempt. A naming that hands its worker slot back and asks for itself again
    (`_hand_the_naming_back`) holds the scout to one absolute deadline off `requested_at`
    (`naming_origin`), where the single in-place wait it replaced started its clock when the task
    was PICKED UP - after its queue time, 165.771 s of it on the contended run of 2026-12-14. So the
    chain gives up on the scout up to that much earlier, and needs `d >= Q` where the old wait
    needed `d >= Q - 165.771`. On every file under 332 MB both are met with hours to spare; from
    332 MB up it is the difference between naming the part and naming the preview. The alternative
    is worse and is the reason this stands: a per-attempt origin would push the deadline out by one
    poll on every attempt, so a chain would outlive the wait it replaced without bound, and the
    `time_boxed` box - which measures the naming from this same `requested_at` - would be the only
    thing left holding it.
    """
    try:
        mb = max(0.0, float(size_bytes or 0) / 1e6)
    except (TypeError, ValueError):
        mb = 0.0
    if step == RETRY_NAMING:
        # the scout's whole allowance for the same file, and then the naming's own work
        margin = NAMING_MARGIN_S
        soft0 = SCOUT_HARD_LIMIT_S + STALE_MARGIN_S + NAMING_WORK_S
        per_mb = SCOUT_S_PER_MB + NAMING_WORK_PER_MB
    else:
        margin, soft0, per_mb = SCOUT_MARGIN_S, SCOUT_SOFT_LIMIT_S, SCOUT_S_PER_MB
    soft = int(min(soft0 + per_mb * mb, LIMIT_CEILING_S - margin))
    return soft, soft + margin


#: The naming's limits for a small file, as `step_limits` derives them: the names the task
#: decorator (adapters/pipeline_execution/celery) and the time box read.
NAMING_SOFT_LIMIT_S, NAMING_HARD_LIMIT_S = step_limits(RETRY_NAMING, None)
#: What one megabyte of upload adds to them.
NAMING_S_PER_MB = SCOUT_S_PER_MB + NAMING_WORK_PER_MB


def limits_of(stored: dict | None, step: str = "scout") -> tuple[float, float]:
    """The (soft, hard) limits a stored check runs under: the ones written on its marker when it
    was queued, else the small-file limits (a marker written before the limits grew with the file)."""
    s = stored or {}
    soft0, hard0 = step_limits(step, None)
    prefix = "naming_" if step == RETRY_NAMING else ""
    try:
        soft = float(s.get(f"{prefix}soft_limit_s") or soft0)
        hard = float(s.get(f"{prefix}hard_limit_s") or hard0)
    except (TypeError, ValueError):
        soft, hard = float(soft0), float(hard0)
    return soft, hard


def scout_deadline(stored: dict | None) -> float:
    """WHEN THE SCOUT CAN NO LONGER LAND ANYTHING, as one absolute time: it was queued at
    `queued_at` (written on the pending marker and carried on to the preview), it is allowed its
    own hard limit - sized to its file - and STALE_MARGIN_S past that for queue time on a busy
    fleet and clock skew. One expression, so the naming that waits for the scout and the read path
    that reports it cannot disagree about when the scout is over.

    `written_at` STANDS IN for a record written before `queued_at` existed, which is what the read
    path always used. On a PREVIEW that is the moment the quick drawing was stored, not the moment
    the scout began - so a scout that took four minutes to draw was given four extra minutes to
    finish, which it does not have. Never raises: an unreadable record is over now."""
    s = stored or {}
    since = s.get("queued_at")
    if since is None:
        since = s.get("written_at")
    try:
        return float(since or 0.0) + limits_of(s)[1] + STALE_MARGIN_S
    except (TypeError, ValueError):
        return 0.0
#: How long the naming keeps back, once it stops waiting, to name what is stored and land it. The
#: wait never eats into it: `_scout_for_naming` gives the scout every second its OWN limits allow and
#: stops this much short of the naming's own limit whatever the scout's say. For every file under
#: LIMIT_CEILING_S the scout's deadline is the one that binds, which is the point (`step_limits`).
NAMING_LANDING_S = 60.0
#: HOW LONG A NAMING THAT FOUND THE SCOUT STILL WORKING WAITS BEFORE IT LOOKS AGAIN - and it holds
#: NO worker slot over that interval: the task returns and is published again with this much
#: countdown (`_hand_the_naming_back`), which Celery hands to the consumer's ETA timer rather than
#: to the pool (celery 5.4.0, celery/worker/strategy.py: an ETA message takes
#: `qos.increment_eventually()` and `call_at`, and never reaches `task_reserved`).
#:
#: SHORT ON PURPOSE, AND NOT FOR THE LOSS WINDOW - an earlier note here priced that backwards and
#: it is worth saying why, because the correction is what the queued marker exists for. The message
#: IS acked on receipt (adapters/pipeline_execution/celery_app.py sets `task_acks_late=False` for
#: every task but the pipeline's), so a worker that restarts loses whatever sits in its ETA timer
#: and nothing redelivers it. But this interval is NOT the width of that window: the chain
#: republishes at once, so the message is in somebody's timer for ~99.8% of the wait (3 ms of work
#: per 2,000 ms), and a worker rolled at any moment of the wait loses it whatever this number is. A
#: shorter interval buys no safety at all - it buys only republishes. Nor is the loss new: at HEAD
#: the naming sat in a worker for the whole wait and a worker killed under it lost the task just the
#: same. What this interval really is, is the delay the naming adds to its own start, measured at
#: 1.997 s on the contended run of 2026-12-14 (session 718c42dc - the scout's record written
#: 10:14:22.652, the poll that saw it 10:14:24.649). THAT is what keeps it short.
#:
#: WHAT BOUNDS THE LOSS IS THE RECORD, NOT THE INTERVAL. Every attempt leaves a queued marker
#: (`geometry_progress.Tracker.queued_until`, written by `_hand_the_naming_back`), so a chain that
#: stops is read as NAMING_STOPPED - the plain sentence and a Try again - once the look it promised
#: is BEAT_STALE_S past due, which is the same 300 s a worker that stopped beating gets. Without
#: that marker the identical loss read as "no record" and waited out
#: `limits_of(requested, naming)[1] + STALE_MARGIN_S` = 3,769 s = 62.8 min on the measured 15.9 MB
#: file, with no way on at all.
#:
#: ...AND ON THE HOSTED FLEET THE WAIT IS ALSO A WINDOW A VM CAN RETIRE IN. `celery_worker.
#: neighbour_holding` asks the geometry worker beside a simulation worker for `inspect().active()`,
#: and a message in the ETA timer is not active - so a naming whose scout is running on ANOTHER
#: VM's worker no longer keeps its own VM alive (runtime/idle_retire), which it did while it waited
#: in place. One lost that way is read exactly as above, and the stage stands open on the scout's
#: part with the openings for the user to name by hand, which is the way on a naming that never
#: answered has always left.
NAMING_POLL_S = 2.0
#: What a naming attempt returns when it gave its slot back and will look again, and when the words
#: it carries are no longer the ones owed. Neither is a check status: nothing reads a geometry
#: task's result (there is no AsyncResult in src at all), and the console reads the STORE.
NAMING_WAITING, NAMING_WITHDRAWN = "waiting", "withdrawn"
#: What one look at the scout tells the naming (`_scout_for_naming`): name what is stored, come
#: back for it, or it is never coming and what is stored is all there will be.
_SCOUT_READY, _SCOUT_LATER, _SCOUT_OVER = "ready", "later", "over"
#: The plain reasons a time-boxed check reports, and the step a retry runs again.
SCOUT_TOO_LONG = "the drawing took too long"
NAMING_TOO_LONG = "the naming step did not answer"
#: ...and when the worker stopped beating mid-step (killed, or its VM went away).
SCOUT_STOPPED = "the worker drawing your part stopped"
NAMING_STOPPED = "the worker naming your part stopped"
#: What write_status stamps on every record; what a re-store of a record leaves out.
_STAMPED_KEYS = ("status", "written_at", "seconds", "session_id")
#: What a failure adds to a record; what a retry takes off it again.
_FAILURE_KEYS = ("reason", "retry", "step", "timed_out")


def check_object_key(session_id: str, name: str) -> str:
    """Where a session's geometry check lives in the object store: one folder per session,
    `scout.json` beside the pictures and the skin, `naming.json` once the user's words were
    handed to the model, `confirmed.json` once the user has answered."""
    return f"sessions/{session_id}/geometry_check/{name}"


def jsonable(value):
    """The payload with every numpy scalar and array turned into the plain Python it stands for.
    The mesh scout measures with numpy, and one stray numpy bool in a face record made the store
    refuse the whole check - and because the status write failed too, the stage waited forever."""
    try:
        import numpy as np
    except ImportError:  # pragma: no cover - numpy is a hard dependency of the scout
        np = None
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if np is not None:
        if isinstance(value, np.bool_):
            return bool(value)
        if isinstance(value, np.integer):
            return int(value)
        if isinstance(value, np.floating):
            return float(value)
        if isinstance(value, np.ndarray):
            return jsonable(value.tolist())
    return value


def _store_json(object_key: str, payload: dict) -> None:
    from meshpipeline.contracts.object_storage import get_object_store

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
        json.dump(jsonable(payload), fh)
        tmp = Path(fh.name)
    try:
        get_object_store().upload_file(local_path=tmp, object_key=object_key)
    finally:
        tmp.unlink(missing_ok=True)


def read_check(session_id: str) -> dict | None:
    """The stored check as it stands, or None before the scout was queued."""
    from meshpipeline.contracts.object_storage import ObjectNotFound, get_object_store

    try:
        return json.loads(get_object_store().get_bytes(object_key=check_object_key(session_id, "scout.json")))
    except ObjectNotFound:
        return None


def write_status(session_id: str, status: str, **fields) -> None:
    """A small JSON marker so the API can tell 'not started' from 'still running'."""
    _store_json(check_object_key(session_id, "scout.json"),
                {"status": status, "session_id": session_id, "written_at": time.time(), **fields})


def _failed_record(reason: str, step: str, current: dict | None) -> dict:
    """What a failed step stores: the reason, the step, and which step a retry runs - and, for a
    naming that failed, everything the scout had stored, so the stage keeps the part and its
    labels for the user to fix by hand and a retry has facts to name."""
    record = {"reason": reason, "named": False, "step": step,
              "retry": RETRY_NAMING if step == RETRY_NAMING else RETRY_SCOUT}
    if step == RETRY_NAMING and current is not None and current.get("status") == STATUS_SCOUTED:
        record = {**{k: v for k, v in current.items() if k not in _STAMPED_KEYS + _FAILURE_KEYS}, **record}
    return record


def store_status(session_id: str, status: str, task_step: str, **fields) -> dict:
    """`write_status` for the end of a task. A write that breaks is itself stored, as a failed
    check with the exception's class and one plain sentence, so no task ends on the status it
    started with: one stray numpy bool in a face record once made the store refuse the scouted
    result, and because nothing caught that the stage waited forever on `pending`. Returns the
    record that was stored - the failed one when the write broke - and raises nothing; when even
    the minimal record cannot be stored, the read-side time box is what tells the user."""
    try:
        write_status(session_id, status, **fields)
        return {"status": status, **fields}
    except Exception as exc:  # noqa: BLE001 - said and stored, never raised out of the task
        logger.exception("geometry check: could not store the %s result - session=%s", status, session_id)
        reason = f"{type(exc).__name__}: the {task_step} result could not be stored"
        try:
            write_status(session_id, STATUS_FAILED, **_failed_record(reason, task_step, read_check(session_id)))
        except Exception:  # noqa: BLE001 - the store itself is what broke
            logger.warning("geometry check: could not store the failure either - session=%s", session_id)
        return {"status": STATUS_FAILED, "reason": reason, "named": False, "step": task_step}


def naming_pending(requested: dict | None) -> bool:
    """Whether a naming is on its way: asked for, and not withdrawn."""
    return requested is not None and not requested.get("withdrawn")


def mark_naming_withdrawn(session_id: str) -> None:
    """The naming gave up waiting for the scout. The marker stays, marked withdrawn, so the chat
    asks again once the part is measured - and never holds again for a scout that is still not
    there. (`clear_naming_request` is the other withdrawal: a turn that was never stored.)"""
    current = naming_requested(session_id) or {"session_id": session_id}
    _store_json(check_object_key(session_id, "naming.json"),
                {**current, "withdrawn": True, "withdrawn_at": time.time()})


def time_boxed(stored: dict | None, requested: dict | None, now: float | None = None,
               progress: dict | None = None) -> dict | None:
    """THE CHECK AS IT SHOULD BE REPORTED NOW. A scout still `pending` whose worker has stopped
    beating (geometry_progress: the worker's heartbeat) was killed, or lost its VM: nothing will
    ever write its result, so it is reported `failed` with a plain reason and the step a retry
    runs. A `scouted` check whose naming's worker stopped the same way is reported failed too,
    with the scout's proposal and skin still on it so the user can fill the names in by hand - and
    so is one whose naming is on the QUEUE with its next look long past due, which is the same loss
    with no worker to stop (`geometry_progress.looking`).

    PROGRESS, NOT A CLOCK: while the worker's heartbeat is fresh the check is working, however
    long a big file takes - its own limits (written on its marker, sized to the file) end it if a
    call never returns, and the beat stops then. Without a heartbeat (no worker has picked it up,
    or a worker from before the heartbeat) the check is held to its own hard limit plus the margin.
    Pure, and the one rule every reader applies; it stores nothing, so a worker that was merely
    slow still lands its result and the next read serves it."""
    from meshpipeline.application import geometry_progress as gp

    if stored is None:
        return None
    at = time.time() if now is None else now
    status = stored.get("status")
    rec = progress if isinstance(progress, dict) else {}
    if status == STATUS_PENDING:
        since = float(stored.get("written_at") or 0.0)
        scout = rec.get("scout") if isinstance(rec.get("scout"), dict) else None
        beating = gp.beating(scout, at, marker=since) if scout is not None else None
        if beating is False:
            return {**stored, "status": STATUS_FAILED, "reason": SCOUT_STOPPED, "named": False,
                    "step": RETRY_SCOUT, "retry": RETRY_SCOUT}
        if beating is None and at > scout_deadline(stored):
            return {**stored, "status": STATUS_FAILED, "reason": SCOUT_TOO_LONG, "named": False,
                    "step": RETRY_SCOUT, "retry": RETRY_SCOUT, "timed_out": True}
    elif status == STATUS_SCOUTED and is_preview(stored):
        # A PREVIEW WHOSE SCOUT STOPPED (killed past its limit, or its VM went away) is the
        # check's result: the quick drawing stands, said so, and the user goes on with it
        scout = rec.get("scout") if isinstance(rec.get("scout"), dict) else None
        beating = gp.beating(scout, at) if scout is not None else None
        if beating is False:
            return kept_preview(stored, SCOUT_STOPPED)
        # measured from when the scout was QUEUED, not from when this preview was stored: the
        # drawing's own minutes are the scout's, and were being handed back to it (scout_deadline)
        if beating is None and at > scout_deadline(stored):
            return kept_preview(stored, SCOUT_TOO_LONG)
        # AND THE NAMING IS TESTED HERE TOO, because this was an `elif` chain and a preview took
        # the branch. MEASURED: one roll of the geometry worker kills the scout mid-step AND the
        # queued naming together, so `scout.json` keeps `preview: "running"` for good; this branch
        # then found a scout that is neither beating nor past its deadline (there is no record to
        # read either way), fell to `return stored`, and the naming test below was never reached.
        # `progress_view` read the overdue marker as still queued on the strength of this
        # function having failed the check first, and told the customer "Your part is measured -
        # naming is on the queue" with no Try again until the scout's own deadline, which for a
        # file big enough to get a preview is the whole story the contention fix is about.
        lost = _naming_loss(stored, requested, rec, at)
        if lost is not None:
            return lost
    elif status == STATUS_SCOUTED and naming_pending(requested):
        lost = _naming_loss(stored, requested, rec, at)
        if lost is not None:
            return lost
    return stored


def _naming_loss(stored: dict, requested: dict | None, rec: dict, at: float) -> dict | None:
    """The naming as a LOSS, or None while it is still working. Called from both of `time_boxed`'s
    scouted branches, because a kept preview is still a check whose naming can be lost.

    A WORKER THAT STOPPED AND A LOOK THAT NEVER CAME ARE THE SAME LOSS. The naming holds no worker
    while it waits for the scout - it hands the slot back and asks for itself again every
    NAMING_POLL_S - so the record that stands for its life is the promise of the next look
    (`geometry_progress.looking`) and not a heartbeat. A worker rolled or preempted in that window
    loses the message for good (acked on receipt, nothing redelivers it), and this is what tells
    the user so instead of leaving the console spinning to the naming's whole hard limit. Exactly
    one of `beating` and `looking` speaks for any record."""
    from meshpipeline.application import geometry_progress as gp

    if not naming_pending(requested):
        return None
    asked = float((requested or {}).get("requested_at") or 0.0)
    naming = gp.naming_attempt(rec.get("naming"), requested)
    beating = gp.beating(naming, at) if naming is not None else None
    if beating is False or gp.looking(naming, at) is False:
        return {**stored, "status": STATUS_FAILED, "reason": NAMING_STOPPED, "named": False,
                "step": RETRY_NAMING, "retry": RETRY_NAMING}
    if beating is None and at - asked > limits_of(requested, RETRY_NAMING)[1] + STALE_MARGIN_S:
        return {**stored, "status": STATUS_FAILED, "reason": NAMING_TOO_LONG, "named": False,
                "step": RETRY_NAMING, "retry": RETRY_NAMING, "timed_out": True}
    return None


def retry_step(reported: dict | None) -> str | None:
    """Which step a retry runs for a check as reported: the scout for one that never measured the
    part, the naming for one that did; None when there is nothing to run again."""
    if not reported:
        return None
    status = reported.get("status")
    if status == STATUS_PENDING:
        return RETRY_SCOUT
    if status == STATUS_SCOUTED:
        # A KEPT PREVIEW IS SCOUTED WITHOUT HAVING BEEN MEASURED, so the step to run again is the
        # SCOUT and not the naming. `kept_preview` leaves the status alone - a kept preview is the
        # check's standing result, not a failure - so this is the one scouted record whose facts are
        # the quick drawing's: `openings: []` and `confidence.input_kind: 0.0` by construction
        # (`preview_facts`). Naming those facts again would re-run the vision model over a part
        # nobody has measured, which is how the cold plate got "no openings" twice instead of once.
        if preview_was_kept(reported):
            return RETRY_SCOUT
        return RETRY_NAMING
    if status == STATUS_FAILED:
        if reported.get("retry") in (RETRY_SCOUT, RETRY_NAMING):
            return str(reported["retry"])
        return RETRY_NAMING if reported.get("step") == RETRY_NAMING or reported.get("facts") else RETRY_SCOUT
    return None


def start_scout(session_id: str, owner_id: str, *, source: dict, interpretation: dict | None,
                where: str = "upload") -> bool:
    """Queue the scout and leave the `pending` marker - the marker BEFORE the task is published,
    so a worker that finishes first is never overwritten by a "pending" nothing would replace.
    A scout nobody will run is marked failed, never left pending. True when it was queued;
    never raises, because the upload (or the retry) stands whatever the queue does."""
    from meshpipeline.contracts.geometry_check import enqueue_scout

    marked = False
    try:
        # the limits this check runs under, sized to the file: the task is queued with the same
        # numbers (runtime/composition), and the time box reads them back from this marker
        size = (source or {}).get("size_bytes")
        soft, hard = step_limits(RETRY_SCOUT, size)
        # WHEN THE SCOUT BEGAN, kept apart from `written_at`, which every later write restamps:
        # it is the one point the scout's own deadline is measured from (`scout_deadline`)
        write_status(session_id, STATUS_PENDING, soft_limit_s=soft, hard_limit_s=hard,
                     size_bytes=size, queued_at=time.time())
        marked = True
        if not enqueue_scout(session_id=session_id, owner_id=owner_id, source=source,
                             interpretation=interpretation):
            raise RuntimeError("no worker is configured to run the geometry check")
        logger.info("geometry check queued from the %s - session_id=%s", where, session_id)
        return True
    except Exception as exc:  # noqa: BLE001 - the upload stands; the intake will ask instead
        logger.warning("geometry check could not be queued from the %s (%s: %s) - session_id=%s",
                       where, type(exc).__name__, exc, session_id)
        if marked:
            # a "pending" nobody will finish would keep the console waiting; say so instead
            try:
                write_status(session_id, STATUS_FAILED, named=False, step=RETRY_SCOUT, retry=RETRY_SCOUT,
                             reason="the geometry check could not be started; the intake will ask instead")
            except Exception:  # noqa: BLE001
                logger.warning("geometry check: could not mark the check failed - session_id=%s", session_id)
        return False


def restart_naming(session_id: str, owner_id: str, *, purpose_text: str,
                   interpretation: dict | None) -> bool:
    """Run the naming again over the scout's facts. A failed naming's record goes back to
    `scouted` (its facts, proposal and skin are still on it), the request marker is stamped
    afresh so the time box starts again, and the naming is queued. False when the record has no
    facts to name, or nothing is configured to run it."""
    from meshpipeline.contracts.geometry_check import enqueue_naming

    stored = read_check(session_id)
    if stored is None or not stored.get("facts"):
        return False
    was_failed = stored.get("status") != STATUS_SCOUTED
    if was_failed:
        # back to scouted BEFORE the task is published: a worker that starts at once must find
        # a check it names, not one it skips as failed
        write_status(session_id, STATUS_SCOUTED,
                     **{k: v for k, v in stored.items() if k not in _STAMPED_KEYS + _FAILURE_KEYS})
    try:
        queued = enqueue_naming(session_id=session_id, owner_id=owner_id, purpose_text=purpose_text,
                                interpretation=interpretation)
    except Exception as exc:  # noqa: BLE001 - the broker's weather; the check must not be left half-way
        logger.warning("geometry naming could not be queued again (%s: %s) - session_id=%s",
                       type(exc).__name__, exc, session_id)
        queued = False
    if not queued:
        if was_failed:
            # the failure goes back as it was, so the read keeps reporting it with its way on,
            # instead of a check waiting for a naming nobody queued
            write_status(session_id, str(stored["status"]),
                         **{k: v for k, v in stored.items() if k not in _STAMPED_KEYS})
        return False
    mark_naming_requested(session_id, purpose_text)
    logger.info("geometry naming queued again - session_id=%s", session_id)
    return True


def naming_requested(session_id: str) -> dict | None:
    """The marker the API leaves when it hands the user's first answer to the naming step, so a
    second message never queues a second naming. None until then."""
    from meshpipeline.contracts.object_storage import ObjectNotFound, get_object_store

    try:
        return json.loads(get_object_store().get_bytes(object_key=check_object_key(session_id, "naming.json")))
    except ObjectNotFound:
        return None


def mark_naming_requested(session_id: str, purpose_text: str) -> None:
    soft, hard = naming_limits_for(session_id)
    _store_json(check_object_key(session_id, "naming.json"),
                {"session_id": session_id, "purpose_text": purpose_text[:2000], "requested_at": time.time(),
                 "naming_soft_limit_s": soft, "naming_hard_limit_s": hard})


def checked_size_bytes(stored: dict | None) -> int | None:
    """How big the checked upload is, as its record says: the pending marker's size, else the
    scouted record's source. None when it does not say."""
    s = stored or {}
    size = s.get("size_bytes") or (s.get("source") or {}).get("size_bytes")
    try:
        return int(size) if size is not None else None
    except (TypeError, ValueError):
        return None


def naming_limits_for(session_id: str) -> tuple[int, int]:
    """The naming's (soft, hard) limits for this session's upload, sized to its file. Never
    raises: a record that cannot be read gets the small-file limits."""
    try:
        size = checked_size_bytes(read_check(session_id))
    except Exception:  # noqa: BLE001 - the limits are a backstop; the small-file ones stand in
        size = None
    return step_limits(RETRY_NAMING, size)


def clear_naming_request(session_id: str) -> None:
    """Withdraw the marker, so a naming that could not run leaves the next chat turn free to
    ask again instead of a session that waits for a stage that never comes."""
    from meshpipeline.contracts.object_storage import ObjectNotFound, get_object_store

    try:
        get_object_store().delete_object(object_key=check_object_key(session_id, "naming.json"))
    except ObjectNotFound:
        pass
    except Exception as exc:  # noqa: BLE001 - said, not raised: the naming's own outcome matters more
        logger.warning("geometry naming: could not clear the request marker for %s (%s)", session_id, exc)


def skin_payload(skin_stl: Path) -> dict:
    """The part's skin as a CAD viewer draws it: shared vertices, smooth normals that break at
    sharp corners, and the sharp edges as lines - in the shape the mesh viewer reads (its polyMesh
    form, plus normals), so the console draws the part with the renderer it draws a delivered
    mesh with. It is marked as the input skin, never as a mesh."""
    import numpy as np

    from meshpipeline.cad.stl_io import read_stl_triangles
    from meshpipeline.render.skin_mesh import edges_block, prepare_skin, simplified, skin_patch

    tris = np.asarray(read_stl_triangles(Path(skin_stl)), dtype=float).reshape(-1, 3, 3)
    if len(tris) == 0:
        raise RuntimeError("the part's skin has no triangles to draw")
    # A BIG SKIN IS DRAWN SIMPLIFIED (a scanned car of millions of triangles): the stage turns it
    # smoothly and it is ready in seconds; the measuring reads the full skin
    drawn = simplified(tris)
    prepared = prepare_skin(drawn)
    payload = {"kind": "skin", "mesh_units": "m", "is_mesh": False, "cell_count": 0,
               "patches": [skin_patch(prepared)], "edges": edges_block(prepared)}
    if len(drawn) < len(tris):
        payload["simplified_from"] = int(len(tris))
    return payload


# ------------------------------------------------------------------------------ the scout ----
def run_geometry_check(*, session_id: str, owner_id: str, source: dict,
                       interpretation: dict | None = None, purpose_text: str = "") -> dict:
    """The scout task body: measure, picture, store. Returns the stored result; every failure is
    stored too, as a status the console can show, because a check that silently never arrives is
    worse than one that says it could not read the part. `purpose_text` is accepted for the
    older single-step callers and ignored: naming has its own step now."""

    started = time.time()
    # THE LIVE LINE: each step is recorded as it starts, so the chat says what is happening now -
    # and the worker's heartbeat beside it, so a long check on a big file is never taken for a
    # dead one (time_boxed)
    tracker = _scout_tracker(session_id, source)
    tracker.start_heartbeat()
    try:
        return _run_scout(session_id, owner_id, source, interpretation, tracker, started)
    finally:
        tracker.stop_heartbeat()          # whatever happened, the beat stops with the task


def _run_scout(session_id: str, owner_id: str, source: dict, interpretation: dict | None,
               tracker, started: float) -> dict:
    from meshpipeline.application import geometry_progress as gp

    token = gp.track(tracker)
    preview = _Preview(session_id)
    try:
        result = _scout(session_id=session_id, owner_id=owner_id, source=source,
                        interpretation=interpretation, preview=preview)
    except _Unsupported as exc:
        result = {"status": STATUS_UNSUPPORTED, "reason": str(exc), "named": False}
    except Exception as exc:  # noqa: BLE001 - the user is told, in one sentence, and the intake carries on
        logger.exception("geometry scout failed - session=%s", session_id)
        reason = SCOUT_TOO_LONG if _out_of_time(exc) else f"{type(exc).__name__}: {str(exc)[:200]}"
        if preview.record is not None:
            # THE PART WAS ALREADY SHOWN: what failed was the full reading, never the user's way
            # on. The quick drawing stays, scouted, with the reason said, and the user confirms
            # the size and unit on it and goes on to the mesh.
            result = preview.kept(reason)
        else:
            result = {"status": STATUS_FAILED, "reason": reason,
                      "named": False, "step": RETRY_SCOUT, "retry": RETRY_SCOUT}
            if _out_of_time(exc):
                # the worker's soft limit: said as the time box says it, not as the exception's name
                result["timed_out"] = True
    finally:
        gp.untrack(token)
    result["seconds"] = round(time.time() - started, 1)
    if preview.record is not None and result.get("status") == STATUS_SCOUTED:
        moved_on = preview.moved_on()
        if moved_on is not None and built_on_preview(moved_on):
            # A RECORD STANDING ON THE QUICK DRAWING where this measured reading belongs. The
            # naming landed on the preview before the reading did (`named_on_preview`), or it
            # failed over the preview's facts and the stage is offering a retry on them. Either way
            # the measured part goes UNDERNEATH it rather than being dropped: the record's status,
            # its reason and its way on are left exactly as they are, because that is what the user
            # is acting on, and only the facts and the proposal are replaced.
            #
            # THIS USED TO ASK FOR `ready` AND `named_on_preview` TOGETHER, and the two other ways
            # a preview record gets there both dropped the reading for good. One is the lost update
            # this very branch exists to repair, read the other way round: the scout reads the
            # store (still the preview, so `moved_on` is None), writes its reading, and the naming
            # - which decided on the preview a moment earlier - writes `ready` over it and exits.
            # The other is a naming that FAILED while the scout was still working, whose record
            # carries the preview's facts for the retry to name: the retry then named the quick
            # drawing again, over and over, with the measured reading already thrown away.
            full = {**result, "status": STATUS_SCOUTED}
            merged = merged_onto_full({k: v for k, v in moved_on.items() if k not in _STAMPED_KEYS},
                                      {"facts": (preview.record or {}).get("facts") or {}}, full)
            merged.update({k: moved_on[k] for k in _FAILURE_KEYS if k in moved_on})
            stored = store_status(session_id, str(moved_on.get("status")), RETRY_NAMING, **merged)
            tracker.finish(ok=True)
            logger.info("geometry scout: the full reading merged under the %s record - session=%s "
                        "in %.1fs", moved_on.get("status"), session_id, result["seconds"])
            return stored
        if moved_on is not None:
            # something else moved the check on, and it did so on the MEASURED part (a naming that
            # read the full reading): it is not replaced under them
            tracker.finish(ok=True)
            logger.info("geometry scout: the full reading landed after the naming - kept the %s record, "
                        "session=%s in %.1fs", moved_on.get("status"), session_id, result["seconds"])
            return moved_on
    # THE WRITE IS PART OF THE TASK: a result that cannot be stored is stored as a failure, so the
    # stage never waits on a `pending` nothing will replace
    stored = store_status(session_id, result.pop("status"), RETRY_SCOUT, **result)
    tracker.finish(ok=stored.get("status") == STATUS_SCOUTED)
    logger.info("geometry scout %s - session=%s in %.1fs", stored.get("reason") or stored["status"],
                session_id, result["seconds"])
    return stored


#: A PREVIEW is the part as first drawn, stored before it is measured: "running" while the scout
#: is still measuring it, "kept" when the full reading never came and the preview stands.
PREVIEW_RUNNING, PREVIEW_KEPT = "running", "kept"


def is_preview(stored: dict | None) -> bool:
    """Whether the stored check is a preview the scout is still measuring."""
    return bool(stored) and (stored or {}).get("preview") == PREVIEW_RUNNING


def built_on_preview(stored: dict | None) -> bool:
    """Whether a stored record's facts are the PREVIEW's - the quick drawing, with `openings: []`
    and `confidence.input_kind: 0.0` by construction (`preview_facts`) - rather than the scout's
    full reading. True for the preview itself, for a `ready` record the naming landed on one
    (`named_on_preview`), and for a naming that FAILED over one, whose facts the record keeps so
    the stage can offer a retry. Pure.

    THE QUESTION EVERY READER HAS TO BE ABLE TO ASK. A record built on the preview was
    indistinguishable from a measured one to its callers, so the scout dropped its own full reading
    rather than land it under one, and the confirm endpoint recorded a declaration drawn from it as
    the user's own words."""
    s = stored or {}
    return (is_preview(s) or bool(s.get("named_on_preview"))
            or bool((s.get("facts") or {}).get("preview")))


def preview_was_kept(stored: dict | None) -> bool:
    """Whether this record is a preview the scout never finished measuring - the quick drawing left
    standing as the check's answer because the full reading died or ran out of time (`kept_preview`).

    The positive form of the test `reading_still_to_land` makes negatively. `preview_reason` is the
    key that survives the naming's write, so it is what tells a kept preview from a live one once
    `preview` itself has been popped off (`_land_named`)."""
    s = stored or {}
    return s.get("preview") == PREVIEW_KEPT or bool(s.get("preview_reason"))


def reading_still_to_land(stored: dict | None) -> bool:
    """Whether a record is built on the preview AND the full reading is still coming - so nothing
    on it may be confirmed, because the part has not been measured yet.

    A KEPT PREVIEW IS NOT THIS CASE and must not be refused. There the full reading is not coming
    at all (the scout failed or ran out of time) and the quick drawing IS the check's answer, said
    so in the notes, with "Check its size and unit and press Proceed" (`kept_preview`) - the
    deliberate way on. `preview_reason` is the key that survives the naming's write, so it is what
    tells the two apart once `preview` itself has been popped off (`_land_named`)."""
    s = stored or {}
    if preview_was_kept(s):
        return False
    return built_on_preview(s)


class _Preview:
    """THE PART, SHOWN BEFORE IT IS MEASURED. The scout's full reading of a big assembly - the
    openings probed face by face, the clean check, the fluid inside, the pictures - takes minutes
    (jubilee_frame, 145 solids: ten minutes for the probes alone), and nothing about confirming a
    part's size and unit needs it. So the moment the part is read and its skin drawn, the skin and
    a provisional check - its size, unit, bodies and name, nothing guessed past that - are stored
    as `scouted`, marked a preview: the stage opens on it and the user can proceed. The full
    reading replaces it when it lands; a full reading that fails or runs out of time leaves the
    preview standing (`kept`), with the reason said, instead of a failed check."""

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.record: dict | None = None
        self.skin_key: str | None = None

    def publish(self, *, skin: Path, seed: dict, ref, fetched: Path, canonical, placed: bool) -> None:
        """Store the skin and the provisional check. Never raises: a preview that cannot be made
        leaves the scout exactly as it was without one."""
        try:
            from meshpipeline.cad.part_name import part_name

            facts = preview_facts(skin, seed)
            facts.update(canonical.facts())
            facts["notes"].extend(n for n in canonical.notes if n not in facts["notes"])
            facts["part_name"] = part_name(fetched, ref.original_filename)
            skin_key = check_object_key(self.session_id, "skin.json")
            _store_json(skin_key, _placed_skin_payload(fetched) if placed else skin_payload(skin))
            self.skin_key = skin_key
            record = {"named": False, "facts": facts, "proposal": _proposal(facts, None), "snapshots": [],
                      "skin_key": skin_key, "source": ref.to_payload(), "preview": PREVIEW_RUNNING}
            current = read_check(self.session_id)
            if current is not None and current.get("status") != STATUS_PENDING:
                return                    # the check moved on meanwhile; the preview is not needed
            # the limits the check was queued under stay on it, and WHEN it was queued with them:
            # the time box reads both, and a preview restamps `written_at` (`scout_deadline`)
            record.update({k: current[k] for k in ("soft_limit_s", "hard_limit_s", "size_bytes",
                                                   "queued_at")
                           if current is not None and current.get(k) is not None})
            write_status(self.session_id, STATUS_SCOUTED, **record)
            self.record = record
            logger.info("geometry check: preview stored (%s mm) - session=%s",
                        facts.get("size_mm"), self.session_id)
        except Exception as exc:  # noqa: BLE001 - the full reading still lands as it always did
            logger.warning("geometry check: no preview (%s: %s) - session=%s", type(exc).__name__,
                           str(exc)[:200], self.session_id)

    def kept(self, reason: str) -> dict:
        """The preview as the check's result, the full reading having failed for `reason`."""
        return kept_preview({**(self.record or {}), "status": STATUS_SCOUTED}, reason)

    def moved_on(self) -> dict | None:
        """The stored record when something other than the scout has moved the check on since the
        preview (a naming landed on it), else None."""
        try:
            current = read_check(self.session_id)
        except Exception:  # noqa: BLE001 - unreadable: the scout's result is written as usual
            return None
        if current is None or current.get("status") in (STATUS_PENDING, STATUS_SCOUTED):
            return None
        return current


def kept_preview(record: dict, reason: str) -> dict:
    """A preview record as the check's standing result: the full reading did not come (`reason`),
    so the quick drawing is what the user confirms - said on the facts and the proposal, the clean
    check said to run again at the mesh. Pure: a copy, the record given is not touched."""
    out = json.loads(json.dumps(jsonable(record)))
    said = (f"The full check did not finish ({_plain(reason)}): the part is shown from its quick "
            "drawing. Check its size and unit and press Proceed - it is measured again when it is meshed.")
    for holder in (out.setdefault("facts", {}), out.setdefault("proposal", {})):
        notes = holder.setdefault("notes", [])
        if said not in notes:
            notes.append(said)
    validity = out["facts"].get("validity")
    if isinstance(validity, dict) and validity.get("kind") == "unchecked":
        validity["summary"] = "The clean check did not finish on this file; it runs again when the part is meshed."
    out.update(status=STATUS_SCOUTED, preview=PREVIEW_KEPT, preview_reason=str(reason)[:240])
    return out


def _plain(reason: str) -> str:
    text = str(reason or "").strip()
    head, sep, rest = text.partition(": ")
    if sep and " " not in head and head[:1].isupper():
        text = rest
    return text.rstrip(" .") or "it stopped"


def preview_facts(skin: Path, seed: dict) -> dict:
    """The provisional check's facts, from the skin alone (metres) and what reading the file said
    (`seed`: the unit and its note, how it was read, how many solids): the part's real box and
    size, and nothing the full reading has not measured - no openings, no flat faces, the clean
    check still to come. Read as a solid body until the user or the full reading says otherwise,
    with no confidence in that."""
    import numpy as np

    from meshpipeline.cad.scout import length_decimals
    from meshpipeline.cad.stl_io import read_stl_triangles

    tris = np.asarray(read_stl_triangles(Path(skin)), dtype=float).reshape(-1, 3)
    if len(tris) == 0:
        raise RuntimeError("the part's skin has no triangles to measure")
    lo, hi = tris.min(axis=0), tris.max(axis=0)
    size = [float(v) for v in hi - lo]
    d = length_decimals(size)
    notes = list(seed.get("notes") or [])
    notes.append("the part is still being measured: its openings and the clean check follow")
    return {
        "body_kind": "unknown", "input_kind": "solid-body", "flow": "external",
        "solids": seed.get("solids"), "planar_faces": None,
        "bbox_min_m": [round(float(v), d + 4) for v in lo], "bbox_max_m": [round(float(v), d + 4) for v in hi],
        "size_mm": [round(v * 1000.0, d) for v in size],
        "openings": [], "seed_point_m": None, "seed_point_mm": None,
        "confidence": {"input_kind": 0.0, "openings": 0.0},
        "notes": notes, "faces": [], "holes": [],
        "read_as": seed.get("read_as") or "cad",
        "unit_assumed": bool(seed.get("unit_assumed")),
        "scale_to_m": float(seed.get("scale_to_m") or 0.001),
        "validity": {"clean": None, "kind": "unchecked", "complete": False, "reasons": [],
                     "summary": "The clean check is still running on this file."},
        "preview": True,
    }


class _Unsupported(RuntimeError):
    pass


def _out_of_time(exc: BaseException) -> bool:
    """Whether the worker's soft time limit ended the step (Celery's SoftTimeLimitExceeded, known
    by name: the application does not import the queue)."""
    return type(exc).__name__ == "SoftTimeLimitExceeded"


def _scout_tracker(session_id: str, source: dict):
    """The scout's progress record, begun: which pending marker it runs for, what kind of check
    it is, and how big the file is - so the line can say "big file (180 MB)"."""
    from meshpipeline.application import geometry_progress as gp
    from meshpipeline.contracts.intake_formats import format_for_suffix

    suffix = str((source or {}).get("suffix_hint") or "").lower()
    marker = None
    try:
        stored = read_check(session_id)
        if stored is not None and stored.get("status") == STATUS_PENDING:
            marker = stored.get("written_at")
    except Exception:  # noqa: BLE001 - without the marker the record is matched by its time
        marker = None
    fmt = format_for_suffix(suffix)
    tracker = gp.Tracker(session_id, "scout")
    tracker.begin(marker=marker, mode=str(getattr(fmt, "check_mode", "") or "") or "generic",
                  work={"size_bytes": (source or {}).get("size_bytes"), "suffix": suffix})
    return tracker


def _fetch(ref, work: Path) -> Path:
    """The uploaded bytes, brought to the worker and checked against what the upload recorded.
    The same integrity rule the job materializer applies; this needs no confirmed unit."""
    from meshpipeline.contracts.geometry_source import safe_suffix, sha256_of
    from meshpipeline.contracts.object_storage import get_object_store

    dest = work / f"geometry{safe_suffix(ref.suffix_hint)}"
    get_object_store().download_file(object_key=ref.object_key, destination=dest)
    digest, size = sha256_of(dest)
    if size != int(ref.size_bytes) or digest != ref.sha256:
        dest.unlink(missing_ok=True)
        raise RuntimeError("the retrieved geometry does not match the upload")
    return dest


def _scout(*, session_id: str, owner_id: str, source: dict, interpretation: dict | None,
           preview: _Preview | None = None) -> dict:
    from meshpipeline.application import geometry_progress as gp
    from meshpipeline.cad.ingest import IngestError, canonicalise
    from meshpipeline.contracts.geometry_source import GeometryInterpretationRef, GeometrySourceRef
    from meshpipeline.contracts.intake_formats import (
        THERMAL_CHECK,
        GeometryKind,
        check_mode_of,
        format_for_suffix,
    )
    from meshpipeline.contracts.object_storage import get_object_store
    from meshpipeline.render.scout_snapshots import render_snapshots

    ref = GeometrySourceRef.from_payload(source)
    suffix = (ref.suffix_hint or "").lower()
    if format_for_suffix(suffix) is None:
        raise _Unsupported("the geometry check reads the accepted geometry formats; this upload "
                           f"is a {suffix or 'nameless'} file, so the intake will ask about its openings")
    interp_ref = GeometryInterpretationRef.from_payload(interpretation) if interpretation else None

    # The workspace lives exactly as long as the check. The worker runs for weeks; every upload,
    # skin and picture left behind in /tmp would stay there until the disk was full.
    with tempfile.TemporaryDirectory(prefix=f"geometry_check_{session_id[:8]}_") as tmp:
        work = Path(tmp)
        # the same canonical form the job materialiser hands the engines (cad/ingest) - except a
        # thermal model, which the check reads as its PLACED parts: each part where the file puts
        # it, under its own name and colour, in milliseconds and without joining anything (the
        # joined form, when an engine needs it, is built for the run)
        gp.mark(gp.READING)
        fetched = _fetch(ref, work)
        try:
            canonical = canonicalise(fetched, work, stem="geometry", ecxml_form="placed")
        except IngestError as exc:
            raise _Unsupported(str(exc)) from exc
        local_path = canonical.path
        # A WHOLE THERMAL MODEL (ECXML) IS SHOWN AS ONE: the file names every part, its material
        # and power, the fans, the vents and the room air, so nothing is pictured, named, turned
        # upright, measured from triangles or given an opening role - the thermal view is built
        # from the file instead
        thermal_sidecar = _thermal_sidecar(canonical.path)
        if thermal_sidecar is not None and check_mode_of(canonical.source_format) == THERMAL_CHECK:
            return _scout_thermal(session_id, ref, fetched, canonical, thermal_sidecar)
        placed = bool(canonical.physics.get("placed_parts"))

        def drawn(skin: Path, seed: dict) -> None:
            # THE PREVIEW, the moment the skin exists: the stage can open on it while the rest of
            # the reading runs (_Preview)
            if preview is not None:
                preview.publish(skin=skin, seed=seed, ref=ref, fetched=fetched, canonical=canonical,
                                placed=placed)

        if canonical.kind is GeometryKind.cad:
            facts, skin = _scout_exact(local_path, work, interp_ref, ref, on_skin=drawn)
        else:
            # placed parts are written in millimetres, the unit ECXML geometry is read in
            facts, skin = _scout_triangles(local_path, work, interp_ref, ref,
                                           file_scale=0.001 if placed else None, on_skin=drawn)
        # what kind of geometry this is and what it came from, for whoever decides what to offer
        facts.update(canonical.facts())
        facts.setdefault("notes", []).extend(n for n in canonical.notes if n not in facts["notes"])
        # whether the upload is CLEAN (cad/validity): the contract a mesh is promised on
        facts["validity"] = clean_verdict(fetched, canonical)
        # THE PART'S NAME FROM THE FILE (cad/part_name): a STEP's own product name, else the upload's
        # file name - what every stage shows when no model names the part (an FEA part never asks one)
        from meshpipeline.cad.part_name import part_name

        facts["part_name"] = part_name(fetched, ref.original_filename)
        if facts["validity"].get("clean") is not True and facts["validity"].get("kind") != "unchecked":
            facts["notes"].append(facts["validity"]["summary"])
        # a thermal model's physics (ECXML: materials, powers, fans, vents...), kept whole beside
        # the session's check so a later solver step - or the user - has all of it
        thermal = thermal_sidecar
        if thermal is not None:
            thermal_key = check_object_key(session_id, "thermal_model.json")
            _store_json(thermal_key, thermal)
            facts.setdefault("thermal_model", {})["object_key"] = thermal_key
            # the file names its parts and which one is the air: an assembly of regions whose air
            # fills the domain box, not a body to guess about
            facts["input_kind"] = "solid-assembly"
            facts["flow"] = "internal"
            if isinstance(facts.get("confidence"), dict):
                facts["confidence"]["input_kind"] = 0.95
            declared_openings(facts, thermal)

        gp.mark(gp.PICTURES, triangles=gp.skin_triangles(skin))
        # THE SKIN THE STAGE TURNS THE PART IN, stored under the session's one skin key.
        # THE FILE'S OWN SOLIDS WHERE IT HAS SEVERAL. A thermal model has always been drawn
        # this way (_placed_skin_payload); a STEP assembly was drawn as one welded lump, so a
        # customer checking that we read their six-part package could not see whether we had
        # found their parts at all. The payload is the same one either way, so nothing in the
        # console changes.
        drawn_parts = None if placed else _parts_skin(work)
        # THE FILE'S OWN WORDS FOR ITS PARTS, carried into the facts so the step that proposes the
        # openings' ROLES can read them. They are already read from the STEP (cad/fea_assembly.
        # read_body_names, through cad/solid_parts.part_skins) and already drawn on the stage, and
        # the naming step is a vision model looking at pictures: its prompt says "the numbers are
        # the only names you may use", and nothing in its context has ever carried the assembly's.
        #
        # MEASURED on ColdPlateAssembly_CLEAN.step, job ca246a07, 2026-11-13. The file names its
        # six solids Microfluidics_Core, Top_Lid, Outlet, Splits, Board_cooling, Inlet. Sticker 2
        # sits on Inlet's +x end face and sticker 3 on Outlet's. The naming step proposed inlet,
        # outlet, outlet - putting the inlet on sticker 1, an 11.8 mm junction sealed inside the
        # assembly that reaches no boundary at all, and calling both real mouths outlets.
        #
        # Taken BEFORE the `drawn_parts = None` below, which is about a drawing that is missing a
        # solid: the names are no less true for a part that could not be tessellated.
        if drawn_parts:
            # `Part_k` is what cad/solid_parts gives a solid the file does NOT name, so it carries
            # no information and must not be offered as though it did.
            _named = [n for n in (str(q.get("name") or "").strip()
                                  for q in (drawn_parts.get("patches") or []))
                      if n and not (n.startswith("Part_") and n[5:].isdigit())]
            if _named:
                facts["part_names"] = _named[:32]
                # SAID OUT LOUD, because a celery result repr truncates the facts dict long before
                # this key and there was no other way to tell whether the names had been collected.
                logger.info("geometry check: the file names its solids: %s - session=%s",
                            ", ".join(facts["part_names"]), session_id)
        # A DRAWING MISSING A SOLID IS NOT SERVED. cad/solid_parts.parts_payload leaves out any
        # solid it could not triangulate and names it in `parts_not_drawn` (solid_parts.py:148),
        # while the welded skin draw_view wrote covers every solid in the file. Replacing one with
        # the other showed a six-solid plate as five, under a camera framed on six-solid bounds
        # (setSkin does not resetCamera) and stickers placed from six-solid centroids. Five of six
        # is a worse answer to "did you read my package" than one of one, so the whole part stands
        # and the note names what could not be drawn apart.
        if drawn_parts and drawn_parts.get("parts_not_drawn"):
            facts.setdefault("notes", []).append(
                "the file holds "
                f"{drawn_parts['part_count']} solids and "
                f"{len(drawn_parts['parts_not_drawn'])} of them could not be drawn separately, so "
                "the part is drawn whole: " + ", ".join(drawn_parts["parts_not_drawn"]))
            drawn_parts = None
        skin_key = preview.skin_key if preview is not None and preview.skin_key else None
        # THE PREVIEW'S SKIN IS REPLACED WHEN THE FULL READING HAS MORE TO SHOW. This used to be
        # `if skin_key is None:` around the whole block, and on the real path `preview` is always
        # a _Preview (_run_scout) whose publish() sets skin_key for every CAD file - so the block
        # was always skipped, `_parts_skin` (whose only call site is here) was never called at all,
        # and skin.json kept the preview's welded grey lump for the whole session. Measured
        # 2026-11-12 on the Corintis cold plate, 6 solids: one patch served where six were drawn.
        # The replacement goes to the SAME key, and the console re-fetches the skin when the poll
        # says the preview is over (ui/js/viewer/geometry_stage.js). A file of one solid draws no
        # parts and is left exactly as the preview stored it, so nothing is uploaded twice for it.
        if skin_key is None or drawn_parts is not None:
            first = skin_key is None
            skin_key = skin_key or check_object_key(session_id, "skin.json")
            # A SKIN THE NAMING ALREADY RE-READ IN ANOTHER UNIT (a file that states none, whose
            # unit the user settled in the chat: _rescale_skin) must not be replaced by one in the
            # unit the scout assumed - the stage places its pins at the corrected centroids on it.
            # The factor travels with the skin, so the replacement is put through the same one.
            #
            # IT IS READ OFF THE STORED SKIN, AND ONLY WHERE THERE CAN BE ONE. `_rescale_skin` has
            # exactly one caller, `_name` below, which runs it only under `facts["unit_assumed"]` -
            # so a file that declares its unit can never have had its skin re-read, and asking is
            # pure cost. It used to ask on every multi-solid CAD scout: ColdPlateAssembly_CLEAN.step
            # is 15,883,539 bytes and 9,226 faces, and its stored skin came down whole, base64
            # float32 and all, to be parsed for one float that is 1.0 for every file that states
            # its own unit. Measured 2026-11-12: zero skin reads on that scout now, one on a file
            # that states no unit, where the carry is what keeps the drawing on its own pins.
            carried = _skin_rescaled_by(skin_key) if not first and facts.get("unit_assumed") else 1.0
            _store_json(skin_key,
                        _placed_skin_payload(fetched) if placed
                        else drawn_parts or skin_payload(skin))
            if abs(carried - 1.0) > 1e-9:
                _rescale_skin(session_id, carried)
        if drawn_parts:
            facts["parts_drawn"] = [
                {k: pt.get(k) for k in ("name", "part_id", "triangles", "size_mm",
                                        "volume_mm3")}
                for pt in drawn_parts["patches"]]
        # which way the part stands up, as far as its shape says: the code's half of the up
        # proposal, weighed against the pictures once the model has seen them
        facts["up_evidence"] = read_up_evidence(skin)
        store = get_object_store()
        snapshots = []
        # THE PICTURES ARE FOR THE MODEL AND THE CARD, never the user's way on: a part they cannot
        # be drawn for is still checked, on the stage, with the reason said
        try:
            shots = render_snapshots(skin, stickered(facts), work / "pictures")
            for s in shots:
                key = check_object_key(session_id, f"{s.name}.png")
                store.upload_file(local_path=s.path, object_key=key)
                # the camera goes with the picture: "the nose is at the left of the top picture"
                # is read through it
                snapshots.append({"name": s.name, "object_key": key, "facing": list(s.facing),
                                  "direction": list(s.direction), "up": list(s.up)})
        except Exception as exc:  # noqa: BLE001 - the stage draws the skin itself
            if _out_of_time(exc):
                raise
            logger.warning("geometry check: the pictures could not be drawn (%s: %s) - session=%s",
                           type(exc).__name__, str(exc)[:200], session_id)
            facts.setdefault("notes", []).append(
                "the pictures could not be drawn, so nothing was named from them; the part is on the stage")
        upright = _store_upright_sheet(session_id, skin, work, store)
    result = {"status": STATUS_SCOUTED, "named": False, "facts": facts, "proposal": _proposal(facts, None),
              "snapshots": snapshots, "skin_key": skin_key, "source": ref.to_payload()}
    if upright is not None:
        result["upright_sheet"] = upright
    return result


def clean_verdict(uploaded: Path, canonical) -> dict:
    """THE CLEAN CONTRACT on the upload (cad/validity): clean yes or no, and every reason with
    where on the part it is. A file this calls clean is one the product promises to mesh, so a
    clean file that then fails is a product bug, never the user's. It informs and never refuses:
    a file that is not clean still goes on, with the reasons said. Never fails the scout."""
    try:
        from meshpipeline.cad.validity import check_canonical

        return dict(check_canonical(uploaded, canonical).as_dict())
    except Exception as exc:  # noqa: BLE001 - the check is evidence; the scout must still land
        logger.warning("geometry check: the clean check could not run (%s: %s)", type(exc).__name__,
                       str(exc)[:200])
        return {"clean": None, "kind": "check_failed", "complete": False, "reasons": [],
                "summary": f"the clean check could not run ({type(exc).__name__})"}


def stickered(facts: dict) -> list[dict]:
    """The openings the pictures carry stickers for: the scout's, when it reads the fluid as flowing
    through the part. A part it reads as a body in a flow still keeps the openings it would have if
    the fluid flowed through it - so a user who says so has openings to confirm - but they are not
    drawn: the pictures (and the model naming them) see the body as before.

    A MOUTH THE SPLIT MEASURED IS NEVER HIDDEN, whatever the flow was read as. The openings that
    branch is about are a body's own flat FACES - a shaft's two ends, a capped lumen's lids - which
    are openings only if the fluid turns out to flow through the part, and drawing stickers on them
    would tell the naming model there are passages where there are none. `openings_from ==
    "fluid_volume"` is the other thing entirely: those openings are the caps where a fluid volume
    the split actually cut out of this part meets the outside (cad/fluid_volume_check), so an
    external reading beside them is a contradiction inside one set of facts, and the reading is the
    half that is in doubt.

    MEASURED on ColdPlateAssembly_CLEAN.step, session eb22296d, 2026-11-13. 52.1 ml of coolant,
    three mouths, `flow: external` - so six pictures with no sticker and no close-up, and the
    naming model said so itself: "Two external hose/port mouths are visible on the side, but
    neither has a numbered sticker, so they cannot be assigned inlet/outlet names here."
    `fluid_volume_check.fold` no longer leaves that reading on a bonded plate; this is the same
    thing said where the pictures are drawn, so no future reading can hide a measured mouth.
    """
    if facts.get("flow") != "external" or facts.get("openings_from") == "fluid_volume":
        return list(facts.get("openings") or [])
    return []


def _scout_thermal(session_id: str, ref, fetched: Path, canonical, sidecar: dict) -> dict:
    """The check of a whole thermal model (a format whose check_mode is "thermal"): its placed
    parts as the stage draws them, its physics kept whole beside the check, and the thermal view -
    the parts tree, totals, room air, air box, fans, vents, sources, probes, warnings and detail
    levels - built from the file (application/thermal_view). Nothing else is asked of it: no
    pictures, no picture naming, no up question, no triangle measuring, and no openings - the air
    box's sides are the file's, described in the view, never given a role."""
    from meshpipeline.application import geometry_progress as gp
    from meshpipeline.application.thermal_view import detail_levels_bounded, thermal_view
    from meshpipeline.cad.ingest.ecxml import read_ecxml
    from meshpipeline.cad.ingest.ecxml_place import place, placed_skin
    from meshpipeline.contracts.intake_formats import THERMAL_CHECK

    placement = place(read_ecxml(fetched))
    thermal_key = check_object_key(session_id, "thermal_model.json")
    _store_json(thermal_key, sidecar)
    gp.mark(gp.MEASURING)
    # the grid laid out for each detail level, in a child stopped at its time budget: a level
    # it could not size in time shows its limits, and is sized when the mesh runs
    view = thermal_view(sidecar, placement, detail=detail_levels_bounded(fetched))
    gp.mark(gp.PICTURES)
    skin_key = check_object_key(session_id, "skin.json")
    _store_json(skin_key, placed_skin(placement))
    facts = thermal_facts(view, canonical)
    facts.setdefault("thermal_model", {})["object_key"] = thermal_key
    return {"status": STATUS_SCOUTED, "named": False, "facts": facts, "proposal": _proposal(facts, None),
            "snapshots": [], "skin_key": skin_key, "source": ref.to_payload(),
            "check_mode": THERMAL_CHECK, "thermal": view}


def thermal_facts(view: dict, canonical) -> dict:
    """What the check records of a thermal model, in the shape every reader of the facts takes:
    an assembly of regions (each part, and the air), with no openings - and the file's title, the
    air box's size, and the view's warnings as the notes the form shows until the thermal panel
    replaces it."""
    from meshpipeline.contracts.intake_formats import THERMAL_CHECK

    facts: dict = {
        "check_mode": THERMAL_CHECK, "read_as": "thermal model", "body_kind": "assembly",
        "input_kind": "solid-assembly", "flow": "internal", "confidence": {"input_kind": 0.95},
        "openings": [], "faces": [], "holes": [], "seed_point_mm": None,
        "size_mm": list((view.get("domain") or {}).get("size_mm") or [0.0, 0.0, 0.0]),
        # the placed parts are written in millimetres, the unit the ECXML geometry is read in
        "scale_to_m": 0.001, "unit_assumed": False,
        "title": str(view.get("title") or ""),
        # THE READER'S OWN NOTES FIRST, then the view's warnings. Seeding these from the
        # view alone made every note cad/ingest/ecxml writes dead on this path, and they are
        # written for exactly the files the reader was not shown: an unlisted producer, a
        # material defined twice, a material used and never defined - and
        # "the heatsink lists no <parts>, so it has no blocks to build and is left out",
        # which REMOVES A PART FROM THE MESH. MEASURED 2026-11-25: with <producer>6SigmaET
        # </producer> the note was on model.notes and on placement.notes and the user saw
        # neither. Every other format already does this (the `canonical.notes` extend on the
        # CAD path); the thermal path returns before reaching it.
        "notes": list(getattr(canonical, "notes", None) or [])
                 + [w["text"] for w in view.get("warnings") or []
                    if w.get("level") == "warn"
                    and w["text"] not in (getattr(canonical, "notes", None) or [])],
    }
    facts.update(canonical.facts())
    return facts


def _placed_skin_payload(source: Path) -> dict:
    """A thermal model's placed parts as the stage draws them: one block per part, its own name
    and colour (cad/ingest/ecxml_place.placed_skin)."""
    from meshpipeline.cad.ingest.ecxml import read_ecxml
    from meshpipeline.cad.ingest.ecxml_place import place, placed_skin

    return placed_skin(place(read_ecxml(source)))


def _thermal_sidecar(canonical_path: Path) -> dict | None:
    """The physics a thermal-model upload carried, as cad/ingest wrote it beside the canonical
    geometry; None for every other file."""
    from meshpipeline.cad.ingest.ecxml_build import read_ecxml_sidecar

    return read_ecxml_sidecar(canonical_path)


#: A side counts as walled off when its wall plates cover this much of it.
_WALLED = 0.99
_OPENING_ROLES = ("fan", "vent")


def declared_openings(facts: dict, thermal: dict) -> None:
    """A thermal model SAYS what each side of its solution domain is - a fan, a vent, a wall, or
    open air - so its openings are the file's, not a guess from the shape of the air box (which
    is a plain box, and reads as six openings, or none for an external flow):

    * each fan and each vent on a side is an opening, at its own rectangle, under its own name;
      a fan blowing in is an inlet, one blowing out an outlet, and a vent takes the other role;
    * a side with neither, not walled off, is an opening the size of the side, named for it;
    * a side the file's plates wall off offers nothing.

    Positions are metres: the thermal model states them in SI (JEP181A 4.1), whatever unit its
    solids are built in."""
    from meshpipeline.contracts.patch_names import mesh_safe

    patches = [p for p in thermal.get("patches") or [] if p.get("domain_face")]
    if not patches:
        return
    scale = 1.0
    fans_in = sum(1 for p in patches if p["role"] == "fan" and p.get("suggested_type") == "inlet")
    fans_out = sum(1 for p in patches if p["role"] == "fan" and p.get("suggested_type") == "outlet")
    vent_role = "inlet" if fans_out and not fans_in else "outlet"
    box = (thermal.get("domain") or {}).get("box_m") or {}
    openings, walled = [], []
    open_sides: list[str] = []          # sides the file leaves open (all or in part)
    declared_devices: list[dict] = []   # fans and vents the file puts on its domain sides
    for axis in range(3):
        for sign in ("-", "+"):
            face = sign + "xyz"[axis]
            on_face = [p for p in patches if p["domain_face"] == face]
            side = next((p for p in on_face if p["role"] == "domain_boundary"), None)
            side_area = _side_area(box, axis)
            walls = sum(float(p.get("area_m2") or 0.0) for p in on_face if p["role"] == "wall")
            devices = [p for p in on_face if p["role"] in _OPENING_ROLES]
            if devices:
                for p in devices:
                    role = p.get("suggested_type") if p["role"] == "fan" else vent_role
                    opening = _declared_opening(p, face, role, scale, mesh_safe)
                    openings.append(opening)
                    # named as the stage shows it (mesh-safe), not as the file spells it
                    declared_devices.append({"name": str(opening.get("name") or face),
                                             "role": p["role"], "flow": p.get("suggested_type") or role})
            elif side is not None and not (side_area > 0 and walls >= _WALLED * side_area):
                plates = [p for p in on_face if p["role"] in ("wall", "heat_flux")]
                if len(plates) > _MAX_SIDE_PLATES:
                    facts.setdefault("notes", []).append(
                        f"the domain's {face} side carries {len(plates)} plates, too many to read "
                        "its open part from; add its opening on the stage")
                    continue
                parts = _open_rects(side, plates) if plates else [side]
                if not parts:
                    walled.append(face)
                    continue
                open_sides.append(str(side.get("name") or face))
                if len(parts) > _MAX_SIDE_OPENINGS:
                    facts.setdefault("notes", []).append(
                        f"the plates on the domain's {face} side leave {len(parts)} separate gaps; "
                        f"the {_MAX_SIDE_OPENINGS} largest are offered - add any other on the stage")
                    parts = parts[:_MAX_SIDE_OPENINGS]
                for k, part in enumerate(parts, 1):
                    if len(parts) > 1:
                        part = {**part, "name": f"{side['name']}_{k}"}
                    opening = _declared_opening(part, face, vent_role, scale, mesh_safe)
                    opening["confidence"] = 0.6   # open air: which way it flows is the user's
                    if plates:
                        opening["notes"] = [
                            "an open part of the side: "
                            f"{', '.join(p['name'] for p in plates[:6])} close(s) the rest"]
                    openings.append(opening)
            else:
                walled.append(face)
    for i, o in enumerate(openings, 1):
        o["id"] = i
    facts["openings"] = openings
    reason = declared_openings_reason(open_sides, declared_devices, walled)
    if reason:
        facts["openings_reason"] = reason
    if walled:
        facts.setdefault("notes", []).append(
            "the thermal model closes the domain's " + ", ".join(walled)
            + " side(s) with walls, so they are not offered as openings")


def declared_openings_reason(open_sides: list[str], devices: list[dict], walled: list[str]) -> str:
    """WHY the openings are what they are, in the file's own terms - for a converter that declares
    its boundary roles (here: a thermal model's domain sides, fans and vents). Shown on the form,
    said in the declaration and carried into the brief, so the roles read as the file's and not
    as a guess: a set-top box whose six domain sides all came up "outlet" was corrected three
    times by a user who knew it had a vent and a fan inside (dev-areen, 2026-10-11) - the file
    declares every side of its solution domain open, and the stage never said so. '' when the
    file declares nothing about its sides."""
    if open_sides and not devices and not walled and len(open_sides) == 6:
        return "the file declares every side of its solution domain open"
    said: list[str] = []
    if open_sides:
        said.append(f"its solution domain open at {', '.join(open_sides)}")
    for d in devices:
        if d["role"] == "fan":
            said.append(f"{d['name']}, a fan blowing {'in' if d['flow'] == 'inlet' else 'out'}")
        else:
            said.append(f"{d['name']}, a vent")
    if walled:
        said.append(f"its {', '.join(walled)} side{'s' if len(walled) > 1 else ''} walled")
    return ("the file declares " + "; ".join(said)) if said else ""


#: Plates on one domain side the open-part reading takes (each adds two grid lines per axis).
_MAX_SIDE_PLATES = 256
#: Open rectangles offered for one side; the largest are kept, and a note says how many more.
_MAX_SIDE_OPENINGS = 8


def _open_rects(side: dict, plates: list[dict]) -> list[dict]:
    """What is left open of a domain side its plates partly close, as rectangles that tile the
    open area exactly - one for a strip, two for an L - largest first; [] when nothing is left.
    The side is cut on every plate edge into a grid; covered cells are marked plate by plate
    (one array slice each), and the open cells are merged row by row into rectangles."""
    import numpy as np

    def rect(p):
        c, s = p["centre_m"], p["size_m"]
        axes = ["xyz".index(a) for a in p["size_axes"]]
        return [(c[axes[k]] - s[k] / 2, c[axes[k]] + s[k] / 2) for k in range(2)], axes

    (su, sv), axes = rect(side)
    covers = []
    for p in plates:
        (pu, pv), paxes = rect(p)
        if paxes == axes:
            covers.append(((max(pu[0], su[0]), min(pu[1], su[1])),
                           (max(pv[0], sv[0]), min(pv[1], sv[1]))))
    us = sorted({su[0], su[1], *(v for c in covers for v in c[0] if su[0] < v < su[1])})
    vs = sorted({sv[0], sv[1], *(v for c in covers for v in c[1] if sv[0] < v < sv[1])})
    iu, iv = {v: i for i, v in enumerate(us)}, {v: j for j, v in enumerate(vs)}
    covered = np.zeros((len(vs) - 1, len(us) - 1), dtype=bool)
    for (cu0, cu1), (cv0, cv1) in covers:
        if cu1 > cu0 and cv1 > cv0:
            covered[iv[cv0]:iv[cv1], iu[cu0]:iu[cu1]] = True
    rects: list[tuple[int, int, int, int]] = []          # (i0, i1, j0, j1) in grid indices
    active: dict[tuple[int, int], int] = {}
    for j in range(covered.shape[0] + 1):
        runs: list[tuple[int, int]] = []
        if j < covered.shape[0]:
            open_row = ~covered[j]
            i = 0
            while i < len(open_row):
                if open_row[i]:
                    start = i
                    while i < len(open_row) and open_row[i]:
                        i += 1
                    runs.append((start, i))
                else:
                    i += 1
        nxt = {run: active.pop(run, j) for run in runs}
        rects += [(r[0], r[1], j0, j) for r, j0 in active.items()]
        active = nxt
    side_area = (su[1] - su[0]) * (sv[1] - sv[0])
    out = []
    for i0, i1, j0, j1 in rects:
        u0, u1, v0, v1 = us[i0], us[i1], vs[j0], vs[j1]
        if (u1 - u0) * (v1 - v0) <= 1e-6 * side_area:
            continue
        centre = list(side["centre_m"])
        centre[axes[0]], centre[axes[1]] = (u0 + u1) / 2, (v0 + v1) / 2
        out.append({**side, "centre_m": centre, "size_m": [u1 - u0, v1 - v0]})
    out.sort(key=lambda p: -p["size_m"][0] * p["size_m"][1])
    return out


def _side_area(box: dict, axis: int) -> float:
    try:
        lo, hi = box["min"], box["max"]
        a, b = (hi[i] - lo[i] for i in range(3) if i != axis)
        return float(a * b)
    except (KeyError, TypeError, ValueError):
        return 0.0


def _declared_opening(patch: dict, face: str, role, scale: float, mesh_safe) -> dict:
    """An opening as the geometry stage draws it, from a patch the thermal model declares."""
    import math

    axis = "xyz".index(face[1])
    normal = [0.0, 0.0, 0.0]
    normal[axis] = 1.0 if face[0] == "+" else -1.0         # out of the air, like every opening
    centre = [float(v) * scale for v in patch["centre_m"]]
    w, h = (float(v) * scale for v in patch["size_m"])
    area = w * h
    return {"id": 0, "face": None, "name": mesh_safe(patch["name"], fallback=f"side_{face[1]}"),
            "role": role if role in ("inlet", "outlet") else "outlet", "kind": "disc",
            "shape": "rectangle", "confidence": 0.95, "centroid_m": centre,
            "centroid_mm": [c * 1000.0 for c in centre], "normal": normal, "area_m2": area,
            "area_mm2": area * 1e6, "on_extremity": True, "clear_ahead": True,
            "width_mm": w * 1000.0, "height_mm": h * 1000.0,
            "diameter_mm": math.sqrt(4.0 * area / math.pi) * 1000.0,
            "declared_by": {"object": patch.get("object"), "role": patch.get("role"),
                            "name": patch.get("name")}}


def _store_upright_sheet(session_id: str, skin: Path, work: Path, store) -> dict | None:
    """The six-way picture the naming asks which way is up from, stored beside the others but not
    among them: it is for that one question, never for the card or the naming. None when it could
    not be drawn - the shape's reading and the file as drawn still stand."""
    from meshpipeline.render.scout_snapshots import render_upright_sheet

    try:
        sheet = render_upright_sheet(skin, work / "pictures" / "upright.png")
        key = check_object_key(session_id, "upright.png")
        store.upload_file(local_path=sheet.path, object_key=key)
    except Exception as exc:  # noqa: BLE001 - one question fewer, never a failed scout
        logger.warning("geometry check: the six-way picture could not be drawn (%s: %s)",
                       type(exc).__name__, str(exc)[:200])
        return None
    return {"object_key": key, "order": list(sheet.order)}


#: What `_draw_parts` leaves beside the skin when the file holds several solids: the stage's skin
#: payload with one named patch per part, which the console already draws for a thermal model
#: (cad/ingest/ecxml_place.placed_skin). A file of one solid leaves none and is drawn as before.
PARTS_SKIN = "parts_skin.json"


def _draw_parts(meshed, local_path: Path, work: Path) -> None:
    """Draw the file's solids as separate named parts, into `work/PARTS_SKIN`.

    NEVER FAILS THE CHECK. It is a drawing: a file whose solids cannot be drawn separately is
    still measured, still confirmed and still meshed, from the welded skin it always used.
    """
    from meshpipeline.cad.solid_parts import parts_payload

    try:
        payload = parts_payload(meshed, path=local_path)
    except Exception:                     # noqa: BLE001
        logger.warning("geometry check: the file's solids could not be drawn separately",
                       exc_info=True)
        return
    if not payload:
        return
    try:
        Path(work, PARTS_SKIN).write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        logger.warning("geometry check: %s could not be written", PARTS_SKIN, exc_info=True)


def _parts_skin(work: Path) -> dict | None:
    """What `_draw_parts` left, or None."""
    f = Path(work, PARTS_SKIN)
    if not f.is_file():
        return None
    try:
        got = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("geometry check: %s is unreadable", PARTS_SKIN, exc_info=True)
        return None
    return got if isinstance(got, dict) and got.get("patches") else None


def _scout_exact(local_path: Path, work: Path, interp_ref, ref, on_skin=None) -> tuple[dict, Path]:
    """A STEP or IGES file: OpenCASCADE reads real faces, so the openings come out exact.
    `on_skin(skin, seed)` is told the moment the part's skin is drawn - before it is measured -
    with what reading the file already said (the unit, the solids)."""
    from meshpipeline.application import geometry_progress as gp
    from meshpipeline.cad.fluid_volume_check import read_fluid_volume, wants_fluid_volume
    from meshpipeline.cad.normalise import occ_scale_transform
    from meshpipeline.cad.scout import count_solids, draw_view, read_cad, scout_cad

    prepared, unit_note = _prepared_coordinates(local_path, interp_ref, ref)
    # read once: the scout and the view skin each work on their own scaled copy of it
    shape = read_cad(local_path)
    gp.mark(gp.MEASURING)
    interp = getattr(prepared, "interpretation", None)
    scale_to_m = float(interp.scale_to_metres) if interp is not None else 0.001
    # THE SKIN FIRST, sized to the part (cad/scout.view_deflection): the stage can show the part
    # while the rest of it is measured, and a skin is all a preview needs
    # MESHED ONCE, DRAWN TWICE. The welded skin is what the stage turns and what the vision
    # model is shown; the file's own solids, drawn separately and named, are what tells a customer
    # we read their assembly correctly. Both are the same triangles - a big STEP takes 10-25 s to
    # tessellate and doing it twice would double the slowest step of the check for nothing.
    skin, meshed = draw_view(local_path, work / "skin.stl", prepared=prepared, shape=shape)
    _draw_parts(meshed, local_path, work)
    gp.note_work(triangles=gp.skin_triangles(skin))
    if on_skin is not None:
        try:
            solids: int | None = count_solids(shape)
        except Exception:  # noqa: BLE001 - the preview says nothing of bodies it cannot count
            solids = None
        on_skin(skin, {"read_as": "cad", "unit_assumed": bool(unit_note), "scale_to_m": scale_to_m,
                       "notes": [unit_note] if unit_note else [], "solids": solids})
    # a thermal model states its openings (declared_openings, below); its many solids are not
    # searched for them
    declared = {"declared_openings": True} if _thermal_sidecar(local_path) is not None else {}
    facts = scout_cad(local_path, prepared=prepared, shape=shape, **declared).as_dict()
    facts["read_as"] = "cad"
    facts["unit_assumed"] = bool(unit_note)
    facts["scale_to_m"] = scale_to_m
    if unit_note:
        facts["notes"].append(unit_note)
        # the unit most of a mixed file's parts state: the unit proposal's first reading
        if interp_ref is None and (mostly := _stated_mostly(local_path)) is not None:
            facts["unit_stated_mostly"] = mostly.unit.value
    gp.mark(gp.OPENINGS, triangles=gp.skin_triangles(skin))
    facts["holes"] = skin_holes(skin, facts)
    if not declared:
        map_openings(facts)
        # AN ASSEMBLY'S FLUID is the space inside its parts, closed off where it meets the outside
        # (cad/fluid_volume_check): its openings are what the user confirms, not every flat face
        if wants_fluid_volume(facts):
            read_fluid_volume(facts, local_path, work=work, kind="cad",
                              scale=occ_scale_transform(prepared).ScaleFactor())
        # ...and a mouth of that fluid with the part itself straight ahead of it is not a port
        vet_by_reach(facts)
        read_whole_shape(facts, skin)
    return facts, skin


def read_whole_shape(facts: dict, skin: Path) -> None:
    """What the WHOLE skin says, folded into the scout's facts (cad/flow_reading): a body in a
    flow the face-by-face reading took for a passage (blades round a hub, a straight bar, a file of
    surfaces with nowhere for a fluid to go), an annular fluid body taken for a pipe wall, the
    inlet a diffuser names, and the shape's own reading of which way the flow goes past a body -
    each with its reason in the notes. A thermal model's file states all of that itself and is
    not read. Never fails the scout: a skin it cannot read leaves the facts as they were."""
    from meshpipeline.cad.flow_reading import MAX_TRIANGLES, apply_reading, read_flow, skin_triangles

    try:
        # THE BOUND, before a byte is read (read_up_evidence's): 84 bytes and 50 per triangle
        if (Path(skin).stat().st_size - 84) // 50 > MAX_TRIANGLES:
            facts["reading"] = {"read": False, "reason": "too many triangles to read quickly"}
            return
        apply_reading(facts, read_flow(skin_triangles(skin), facts))
    except Exception as exc:  # noqa: BLE001 - the face-by-face reading still stands
        logger.warning("geometry check: the whole shape could not be read (%s: %s)",
                       type(exc).__name__, str(exc)[:200])
        facts["reading"] = {"read": False, "reason": f"the shape could not be read ({type(exc).__name__})"}


def vet_openings(facts: dict, skin: Path) -> None:
    """THE PROPOSAL HELD TO THE STAGING THE MESHER WILL USE (cad/fluid_passages.stranded_openings):
    an opening the scout found that opens into no passage - a bolt hole through a flange, a slot
    through a plate, a dimple closed into a pocket - would come back from the mesher as a patch
    with no faces. It is proposed as not an opening, with the reason in the notes; the user can
    still make it one. A proposal left without an inlet takes its largest remaining opening. Run
    for every reading: a body in a flow keeps its openings for a flip to internal flow too. A CAD
    file is staged on its B-rep, not on this skin, so only a triangle file is vetted this way."""
    from meshpipeline.application.geometry_confirmation import body_of, patches_from
    from meshpipeline.cad.fluid_passages import stranded_openings

    ops = [o for o in facts.get("openings") or [] if o.get("role") in ("inlet", "outlet")]
    if len(ops) < 2:
        return
    try:
        patches = patches_from(body_of({"flow": "internal", "input_kind": facts.get("input_kind") or "",
                                        "openings": [dict(o) for o in ops]}))
    except Exception:  # noqa: BLE001 - openings the declaration cannot be made from are not vetted
        return
    stranded = stranded_openings(skin, patches)
    if not stranded or len(stranded) >= len(ops) - 1:
        return                   # at least two openings must stay: a vetting cannot empty a part
    for o in ops:
        if o.get("name") in stranded:
            o["role"] = "not_an_opening"
            facts.setdefault("notes", []).append(
                f"opening {o.get('id')} ({o.get('name')}) is proposed as not an opening: {stranded[o['name']]}")
    kept = [o for o in ops if o.get("role") != "not_an_opening"]
    if kept and not any(o.get("role") == "inlet" for o in kept):
        max(kept, key=lambda o: float(o.get("area_mm2") or 0.0))["role"] = "inlet"


#: A mouth the measurement puts metal in front of scores this, and the pictures may not raise it:
#: `cad/fluid_volume_check` has scored a non-reaching mouth 0.5 since the plate was first read, and
#: the vision step was overwriting that with its own 0.98.
BLIND_MOUTH_CONFIDENCE = 0.5


def vet_by_reach(facts: dict) -> None:
    """A MOUTH WITH THE PART ITSELF STRAIGHT AHEAD OF IT IS NOT OFFERED AS A PORT. The same shape
    as `vet_openings` and `vet_by_map` above, on the third thing that makes a proposed mouth
    undeliverable: not that it opens into no passage, nor that it is a step inside one, but that
    the fluid has nowhere to go when it gets there.

    MEASURED, TWICE, AT THE END OF A MESH. ColdPlateAssembly_CLEAN.step has three mouths: two
    8 mm hose mouths that reach the outside and an 11.8 mm lid port that opens into 0.500 mm of
    flat metal under a tube it never joins. The card offered that third one as a port anyway, and
    a port cut there comes back with no faces at all, so createPatch deletes it and the finished
    mesh is refused for a boundary it does not carry:

      job 6ddb58aa  the engine named it `coolant_in`   283,410,955 cells, 11,217.3 s
      job e8256476  the USER declared it `outlet_2`     14,910.8 s, a second 64-core machine

    `engines/cfmesh_conjugate/mouths.sealed_rows` now refuses such a declaration before the
    mesher, which is the backstop. This is the layer above it: the customer is never asked to
    confirm a port that is going to be refused. Session dff9eb3b, 2026-11-16, is the card this was
    written against - sticker 3, `reaches_outside: false`, offered as `outlet_2` at confidence
    0.98.

    IT READS `reaches_outside`, NEVER `clear_ahead`. `clear_ahead` does not mean the same thing at
    its three producers (`cad/scout._name_openings` carries that argument in full), and None is
    "nobody measured it", which must neither promote a mouth nor demote one. Only a mouth MEASURED
    not to reach the outside is held back.

    AND ONE SIGNAL DEMOTES A PROPOSAL, WHICH IT MAY NOT DO TO A RUN. The engine's refusal takes
    TWO - `mouths.Stub.is_sealed` is `not ahead_is_clear AND sealed_rim` - because a single ray
    down a mouth's normal reads False for a mouth that opens to real air with a bracket beyond it,
    and that mouth meshes and delivers. The second signal is a surface-tessellation fact that does
    not exist yet at intake. The costs are not symmetric, which is what makes one signal enough
    HERE and not there: withholding a proposal wrongly costs the user one click on a card they are
    already reading, and offering one wrongly costs a four-hour mesh and a refused job.

    NEVER BELOW TWO, for the reason `vet_openings` gives: a vetting cannot empty a part. Where
    this would leave fewer than two mouths still reaching the outside there is no better pair to
    offer, so nothing is held back and the reading the part had stands.
    """
    ops = [o for o in facts.get("openings") or [] if o.get("role") in ("inlet", "outlet")]
    blind = [o for o in ops if o.get("reaches_outside") is False]
    if not blind or len(ops) - len(blind) < MIN_ASSEMBLY_OPENINGS:
        return
    for o in blind:
        o["role"] = "not_an_opening"
        o["confidence"] = min(float(o.get("confidence") or 0.0), BLIND_MOUTH_CONFIDENCE)
        facts.setdefault("notes", []).append(
            f"opening {o.get('id')} ({o.get('name')}) is proposed as not an opening: the part "
            "itself is straight ahead of it, inside the part's own box, so the fluid has no way "
            "out there - make it an opening again if you know better")
    kept = [o for o in ops if o.get("role") != "not_an_opening"]
    if kept and not any(o.get("role") == "inlet" for o in kept):
        max(kept, key=lambda o: float(o.get("area_mm2") or 0.0))["role"] = "inlet"


def vet_by_map(facts: dict, imap) -> None:
    """A CAD PART'S OPENINGS HELD TO ITS MAP (INS-2): an opening the faces read whose outside - a
    few cubes out along the way the fluid would leave by it - is the part's own inside, not the
    open air, is a step inside the passage (a counterbore's floor, a socket's shoulder), not a
    mouth: proposed as not an opening, with the reason in the notes. One the map's grid is too
    coarse to see is left as it is."""
    import numpy as np

    from meshpipeline.cad.inside_space import MIN_ACROSS
    if not imap.passages():
        return
    for o in facts.get("openings") or []:
        if o.get("role") not in ("inlet", "outlet"):
            continue
        c, n = o.get("centroid_m"), o.get("normal")
        d = float(o.get("diameter_mm") or 0.0) / 1000.0
        if not c or not n or d < MIN_ACROSS * imap.h:
            continue
        c, n = np.asarray(c, dtype=float), np.asarray(n, dtype=float)
        ahead = imap.where([c + k * imap.h * n for k in (2.0, 3.0, 4.5)])
        if "out" not in ahead and "pocket" in ahead:
            o["role"] = "not_an_opening"
            facts.setdefault("notes", []).append(
                f"opening {o.get('id')} ({o.get('name')}) is proposed as not an opening: it is a step inside the "
                "passage, and the space beyond it is the part's own inside, not the outside")
    kept = [o for o in facts.get("openings") or [] if o.get("role") in ("inlet", "outlet")]
    if kept and not any(o.get("role") == "inlet" for o in kept):
        max(kept, key=lambda o: float(o.get("area_mm2") or 0.0))["role"] = "inlet"


#: How far a face-read opening may be from a mapped mouth and still be the same opening, as a
#: multiple of the mouth's own width. Generous on purpose: the two are measured differently - the
#: faces off the B-rep exactly, the mouths off the drawn skin - so they do not agree to the micron.
SAME_OPENING = 2.0


def _at_a_mouth(port: dict, mouths: list) -> bool:
    """Whether a face-read opening sits at one of the mapped passage's mouths."""
    c = port.get("centroid_m") or []
    if len(c) != 3:
        return False
    for h in mouths:
        q = h.get("centroid_m") or []
        if len(q) != 3:
            continue
        width = max(float(h.get("diameter_mm") or 0.0), 1e-3) / 1000.0
        if sum((float(c[k]) - float(q[k])) ** 2 for k in range(3)) <= (SAME_OPENING * width) ** 2:
            return True
    return False


def map_openings(facts: dict) -> None:
    """A CAD PART'S OPENINGS FROM ITS MAP (INS-2): the mouths the inside-space map read on its skin
    (`facts["holes"]`, marked `passage`), proposed as the openings - the largest the inlet - with a
    side pocket's mouths as not openings. Never fails the scout.

    THE FACES WIN WHEN THEY ARE THE SAME OPENINGS, and that is a geometric test rather than a
    count. It used to be a count - "the faces' exact openings always win when there are two or
    more of them" - and the count is what got the coupon plate wrong. Measured end to end on
    2026-10-29: an 8 x 6 x 2 mm plate with two 0.8 mm bores through its lid produced the brief

        the `inlet` patch, which is 7.82 mm across and located near (4, 3, 0) mm, and exits
        through the `outlet` patch, which is 7.71 mm across and located near (4, 3, 2) mm

    7.82 and 7.71 mm are the equal-area diameters of the plate's two largest FLAT FACES, top and
    bottom: both rim-free, both on an extremity, so both read as openings, so the count reached two
    and the bores were never looked at. The full 24 x 16 x 3 mm plate got this right only because
    its faces happened to give NONE.

    A face that is not at a mouth of the part's own passage is not where the coolant leaves, and
    the map is the thing that knows where the mouths are. So when the map found a passage with two
    or more mouths, a face reading that does not line up with them is replaced.
    """
    ports = [o for o in facts.get("openings") or [] if o.get("role") in ("inlet", "outlet")]
    mouths = [h for h in facts.get("holes") or [] if h.get("passage", True)]
    if len(mouths) < 2 or not (facts.get("inside") or {}).get("has_inside"):
        return
    if len(ports) >= 2 and all(_at_a_mouth(o, mouths) for o in ports):
        return                 # the faces ARE the mouths, measured exactly: keep them
    if len(ports) >= 2:
        facts.setdefault("notes", []).append(
            f"the part's faces gave {len(ports)} opening(s) that are not at the mouths of its "
            "inside passage, so the map's mouths are proposed instead")
    side = [h for h in facts.get("holes") or [] if not h.get("passage", True)]
    mouths = sorted(mouths, key=lambda h: -float(h.get("area_mm2") or 0.0))
    out: list[dict] = []
    for k, h in enumerate([*mouths, *side], start=1):
        is_side = k > len(mouths)
        name = ("inlet" if k == 1 else "outlet" if len(mouths) == 2 else f"outlet_{k - 1}") if not is_side \
            else f"side_{k - len(mouths)}"
        o = {"id": k, "face": -1, "name": name, "role": "not_an_opening" if is_side else ("inlet" if k == 1 else "outlet"),
             "kind": "rim" if h.get("kind") == "rim" else "ring", "shape": h.get("shape") or "other",
             "confidence": float(h.get("confidence") or 0.6),
             "centroid_m": list(h.get("centroid_m") or []), "centroid_mm": list(h.get("centroid_mm") or []),
             "normal": list(h.get("normal") or []),
             "area_m2": round(float(h.get("area_mm2") or 0.0) * 1e-6, 9), "area_mm2": float(h.get("area_mm2") or 0.0),
             "diameter_mm": h.get("diameter_mm"), "on_extremity": True, "clear_ahead": True, "from_map": True}
        for key in ("width_mm", "height_mm", "inner_diameter_mm", "flow_area_mm2"):
            if h.get(key) is not None:
                o[key] = h[key]
        out.append(o)
    facts["openings"] = out
    facts.setdefault("notes", []).append(
        f"the part's faces gave {len(ports)} opening(s); its inside-space map found {len(mouths)} mouth(s) of its "
        "passages, proposed as the openings (measured on the drawn skin: close, not exact)")


def skin_holes(skin: Path, facts: dict | None = None) -> list[dict]:
    """The holes of the skin the stage draws, by the one definition the triangle scout uses
    (cad/open_ends: the mouths of the part's inside-space map) - what "Add an opening" snaps to.
    A STEP file's openings are measured exactly from its faces; these are for the click, on the
    same triangles the user clicks. The map's reading of the part's inside goes into `facts`
    (`inside`, INS-1), which the stage's flow question reads (INS-3). Never fails the scout: a
    skin it cannot read has no holes to snap to, and the click falls back."""
    import numpy as np

    from meshpipeline.cad.open_ends import find_holes, inside_map, surface
    from meshpipeline.cad.stl_io import read_stl_triangles

    try:
        tris = np.asarray(read_stl_triangles(Path(skin)), dtype=float).reshape(-1, 3, 3)
        mesh = surface(tris)
        found = find_holes(mesh=mesh) if mesh is not None else []
        holes = [h.as_dict() for h in found]
        if facts is not None:
            imap = inside_map(mesh) if mesh is not None else None
            facts["inside"] = imap.facts() if imap is not None else {"rule": "INS-1", "mapped": False}
            if mesh is not None:
                from meshpipeline.cad.scout_mesh import surface_health
                health = surface_health(mesh, found)
                if int(facts.get("solids") or 0) >= 1:
                    # a CAD solid is closed by its B-rep: the skin's open edges are where its
                    # tessellation's faces meet unwelded, not gaps in the part
                    health["open_edges_not_openings"] = 0
                    health["from"] = "cad solids"
                facts["surface"] = health
            if imap is not None:
                vet_by_map(facts, imap)
        return holes
    except Exception as exc:  # noqa: BLE001 - a click aid, never a reason to fail the check
        logger.warning("geometry check: the skin's holes could not be read (%s: %s)", type(exc).__name__, exc)
        return []


def _scout_triangles(local_path: Path, work: Path, interp_ref, ref,
                     file_scale: float | None = None, on_skin=None) -> tuple[dict, Path]:
    """An STL, OBJ or VTP file: triangles only, so the openings are read from loops and flat
    rings in the mesh - close, not exact - and the unit is whatever the user confirms
    (`file_scale`: the scale a converted file was written at, when its source fixes the unit).
    `on_skin(skin, seed)` is told the moment the skin is written, before the part is measured."""
    from meshpipeline.application import geometry_progress as gp
    from meshpipeline.cad.scout_mesh import scout_mesh, write_mesh_skin
    from meshpipeline.contracts.geometry_units import LengthUnit, scale_to_metres

    if interp_ref is not None:
        scale, note = float(interp_ref.scale_to_metres), ""
    elif file_scale:
        scale, note = float(file_scale), ""
    else:
        scale = scale_to_metres(LengthUnit.millimetre)
        note = "a triangle file carries no unit; sizes assume millimetres until the intake confirms"
    gp.mark(gp.MEASURING)
    # THE SKIN FIRST: the stage can show the part while it is measured (the same file either way)
    skin = write_mesh_skin(local_path, work / "skin.stl", scale_to_m=scale)
    gp.note_work(triangles=gp.skin_triangles(skin))
    if on_skin is not None:
        on_skin(skin, {"read_as": "mesh", "unit_assumed": bool(note), "scale_to_m": scale,
                       "notes": [note] if note else [], "solids": None})
    result = scout_mesh(local_path, scale_to_m=scale)
    facts = result.as_dict()
    facts.update(getattr(result, "extra", {}) or {})
    facts["read_as"] = "mesh"
    facts["unit_assumed"] = bool(note)
    facts["scale_to_m"] = scale
    if note:
        facts["notes"].append(note)
    gp.mark(gp.OPENINGS, triangles=gp.skin_triangles(skin))
    if not file_scale:
        # a thermal model's placed parts (file_scale) state their regions and openings themselves
        from meshpipeline.cad.fluid_volume_check import read_fluid_volume
        # several closed parts in one triangle file: the fluid is the space inside them, as for a
        # CAD assembly (the skin is in metres)
        read_fluid_volume(facts, skin, work=work, scale=1.0, kind="triangles")
        vet_by_reach(facts)
        read_whole_shape(facts, skin)
        if facts.get("openings_from") != "fluid_volume":
            # the extracted openings bound the fluid by construction; the skin's own passages
            # (several parts' skins together) say nothing about them
            facts = keep_a_stageable_proposal(facts, local_path, skin, scale)
            vet_openings(facts, skin)
    return facts, skin


def _ports_of(facts: dict) -> list[dict]:
    return [o for o in facts.get("openings") or [] if o.get("role") in ("inlet", "outlet")]


def _stages(skin: Path, facts: dict) -> bool | None:
    """Whether the staging closes the fluid in with these openings (True / False), or None when it
    cannot be told (fewer than two openings, a skin too big to stage in the check's time)."""
    from meshpipeline.application.geometry_confirmation import body_of, patches_from
    from meshpipeline.cad.fluid_passages import VET_MAX_OPENINGS, VET_MAX_TRIANGLES
    from meshpipeline.cad.internal_surface import InternalSurfaceError, stage_triangles
    from meshpipeline.cad.scout_mesh import read_triangles
    from meshpipeline.engines.port_binding import BindError

    ports = _ports_of(facts)
    if len(ports) < 2 or len(ports) > VET_MAX_OPENINGS:
        return None
    try:
        if (Path(skin).stat().st_size - 84) // 50 > VET_MAX_TRIANGLES:
            return None
        patches = patches_from(body_of({"flow": "internal", "input_kind": facts.get("input_kind") or "",
                                        "openings": [dict(o) for o in ports]}))
        stage_triangles(read_triangles(Path(skin)), intake_patches=patches, surface_path=Path(skin),
                        input_kind=str(facts.get("input_kind") or ""), leak_check=False)
        return True
    except (InternalSurfaceError, BindError):
        return False
    except Exception:  # noqa: BLE001 - a staging that errors tells nothing either way
        return None


def keep_a_stageable_proposal(facts: dict, local_path: Path, skin: Path, scale: float) -> dict:
    """THE MAP'S OPENINGS, HELD TO THE STAGING (INS-2): when the inside-space map proposes other
    openings than the hole finder's shape rules alone, and the staging cannot close the fluid in
    with the map's while it can with the shape rules' (the map read wrong where shells overlap, or
    took a chip's inlet well for the mouth), the shape rules' reading is proposed, with the note.
    The map's reading of the part's inside (`inside`) is kept either way."""
    from meshpipeline.cad.scout_mesh import scout_mesh

    size = [float(v) for v in facts.get("size_mm") or [1.0, 1.0, 1.0]]
    step = max(1e-3 * math.sqrt(sum(v * v for v in size)), 1e-9)       # a thousandth of the part

    def key(f: dict) -> list:
        return sorted((o.get("role"), tuple(round(float(v) / step) for v in o.get("centroid_mm") or []))
                      for o in _ports_of(f))
    try:
        old = scout_mesh(local_path, scale_to_m=scale, mapped=False)
        plain = old.as_dict()
        plain.update(getattr(old, "extra", {}) or {})
    except Exception:  # noqa: BLE001 - the map's reading stands
        return facts
    if key(plain) == key(facts) or len(_ports_of(plain)) < 2:
        return facts
    if _stages(skin, facts) is not False:
        return facts
    if _stages(skin, plain) is not True:
        return facts
    kept = {k: facts[k] for k in ("inside", "surface", "read_as", "unit_assumed", "scale_to_m") if k in facts}
    out = dict(facts)
    for k in ("openings", "seed_point_m", "seed_point_mm", "body_kind", "input_kind", "flow", "confidence", "faces",
              "holes"):
        if k in plain:
            out[k] = plain[k]
    out.update(kept)
    out["notes"] = list(facts.get("notes") or []) + [
        "the openings the inside map read could not close the fluid in; the hole finder's own openings can, "
        "so they are proposed"]
    out["openings_by"] = "shape_rules"
    return out


def _prepared_coordinates(path: Path, interp_ref, ref):
    """The coordinate state the scout reads in: the confirmed unit when the upload recorded one,
    else what the file declares, else millimetres with a note - the check must not stall on a
    question the intake can still ask."""
    from meshpipeline.cad.unit_evidence import parser_applied_unit, read_declared_unit
    from meshpipeline.contracts.coordinate_state import from_occ_transfer
    from meshpipeline.contracts.geometry_units import (
        GeometryInterpretation,
        LengthUnit,
        ResolutionBasis,
        scale_to_metres,
    )

    note = ""
    if interp_ref is not None:
        interp = GeometryInterpretation(
            interpretation_id=interp_ref.interpretation_id, owner_id=ref.owner_id,
            geometry_source_id=interp_ref.geometry_source_id, unit=LengthUnit(interp_ref.unit),
            scale_to_metres=float(interp_ref.scale_to_metres), basis=ResolutionBasis(interp_ref.basis),
            evidence=interp_ref.evidence)
    else:
        unit = None
        try:
            evidence = read_declared_unit(path)
            if evidence is not None and evidence.resolved and evidence.unit is not None:
                unit = evidence.unit
        except Exception as exc:  # noqa: BLE001 - a unit we cannot read is a note, not a failure
            logger.info("geometry check: declared unit unreadable (%s)", exc)
        if unit is None:
            # A FILE THAT MIXES UNITS reads first in the one most of its parts state (an Inventor
            # assembly: six parts in inches, one in millimetres), so the sizes shown are its real
            # ones; it is still asked, like a file that states none
            mostly = _stated_mostly(path)
            if mostly is not None:
                unit = mostly.unit
                note = f"{mostly.detail}; sizes are read as the file states them until the intake confirms"
            else:
                unit = LengthUnit.millimetre
                note = "the file does not say its unit; sizes assume millimetres until the intake confirms"
        interp = GeometryInterpretation(
            interpretation_id="unconfirmed", owner_id=ref.owner_id, geometry_source_id=ref.source_id,
            unit=unit, scale_to_metres=scale_to_metres(unit), basis=ResolutionBasis.file_declared,
            evidence="geometry check")
    return from_occ_transfer(interp, parser_applied_unit(path)), note


#: The words every assumed-unit note ends with: what a confirmed unit removes from the notes.
UNIT_ASSUMED_NOTE_END = "until the intake confirms"


def _stated_mostly(path: Path):
    """The unit most of a mixed STEP file's parts state (cad/unit_evidence.stated_mostly), or
    None; a file it cannot read is simply a file that states none."""
    from meshpipeline.cad.unit_evidence import stated_mostly

    try:
        return stated_mostly(path)
    except Exception as exc:  # noqa: BLE001 - evidence only; the check goes on without it
        logger.info("geometry check: mixed units unreadable (%s)", exc)
        return None


def read_up_evidence(skin: Path) -> dict:
    """The code's reading of which way the part stands up (cad/up_axis), from the skin the
    pictures are drawn from. A shape it cannot read says so; it never fails the scout."""
    try:
        import numpy as np

        from meshpipeline.cad.stl_io import read_stl_triangles
        from meshpipeline.cad.up_axis import read_up, too_many

        # THE BOUND, before a byte is read: a binary STL is 84 bytes and 50 per triangle (a text
        # one more), so its size caps the count - a huge skin is never loaded just to be skipped
        over = too_many((Path(skin).stat().st_size - 84) // 50)
        if over is not None:
            return over.as_dict()
        return read_up(np.asarray(read_stl_triangles(Path(skin)), dtype=float)).as_dict()
    except Exception as exc:  # noqa: BLE001 - the pictures and the user still settle it
        logger.warning("geometry check: which way is up could not be read from the shape (%s: %s)",
                       type(exc).__name__, str(exc)[:200])
        return {"axis": None, "confidence": 0.0, "reason": f"the shape could not be read ({type(exc).__name__})"}


# ----------------------------------------------------------------------------- the naming ----
@dataclass(frozen=True)
class _Shot:
    name: str
    path: Path
    facing: list
    direction: tuple | None = None      # where the camera looked, and which way was up on the
    up: tuple | None = None             # picture: what "left" and "top" of it mean in the part


def _shot_of(record: dict, path: Path) -> _Shot:
    """A stored picture, with the camera it was drawn with. A picture stored before its camera
    was recorded beside it is one of the named views, whose cameras are fixed; a close-up from
    then has none, and nothing is read through it."""
    from meshpipeline.render.scout_snapshots import global_view

    direction, up = record.get("direction"), record.get("up")
    if not (direction and up):
        direction, up = global_view(str(record.get("name"))) or (None, None)
    return _Shot(name=record["name"], path=path, facing=list(record.get("facing") or []),
                 direction=tuple(direction) if direction else None, up=tuple(up) if up else None)


def run_geometry_naming(*, session_id: str, owner_id: str, purpose_text: str,
                        interpretation: dict | None = None, asked_at: float | None = None) -> dict:
    """The naming task body, run once the user has said what the part is. Brings the pictures back,
    asks the model with the user's words, and stores the proposal as `ready`. A scout that failed
    stays failed; the naming never invents a check that was not made. A naming that breaks is stored
    as `failed` where it can be, so the conversation stops waiting for a stage that will not come.

    WAITING FOR THE SCOUT COSTS NO WORKER SLOT. The naming's first act is still to need the scout's
    full reading, but it takes ONE look (`_scout_for_naming`) before it claims anything, and while
    the reading may still land it hands the slot back and asks for itself again in NAMING_POLL_S
    (`_hand_the_naming_back` - the whole measurement of why is there). `asked_at` is what those
    attempts carry: the moment the user asked (`naming_origin`), so the deadline the chain holds the
    scout to is one absolute time rather than one per attempt.

    AND THE CONSOLE MUST NOT CALL A QUEUED NAMING A DEAD ONE - NOR A LOST ONE A LIVE ONE. The
    heartbeat begins BELOW this, with the work, because a record that BEGAN and ENDED between
    attempts reads as `beating is False`, which `time_boxed` turns into NAMING_STOPPED - "The worker
    naming your part stopped" with a Try again beside it - for a naming that is merely queued. What
    the hand-back leaves instead is a QUEUED marker (`Tracker.queued_until`: when this attempt
    looked, and when the next look is due), which is neither a worker's record nor an ended one:
    the read path reports it as waiting ("Waiting to start naming...") while the look is due, and as
    NAMING_STOPPED with its Try again once the look is BEAT_STALE_S past due, which is the only sign
    there is that a worker rolled while the message sat in its ETA timer and took it with it. NO
    record at all is the third shape, and still the right one: nothing has taken the naming up yet.

    THE THREE SHAPES, as the readers tell them apart - `geometry_progress.beating` speaks for a
    record with `picked_at`, `geometry_progress.looking` for one with `due_at`, and neither for none:

        no record                   nothing has taken it up yet          waiting
        looked_at + due_at          queued, no worker holds it          waiting, then NAMING_STOPPED
        picked_at + beat_at         a worker is naming it               running, then NAMING_STOPPED
    """
    from meshpipeline.application import geometry_progress as gp

    asked, stored, deadline, whose, naming = time.time(), None, 0.0, "", None
    verdict, broke = _SCOUT_READY, None
    try:
        requested = naming_requested(session_id)
        asked = naming_origin(requested, asked_at)
        # the naming's own limit for this file, less the time it needs to name what is stored and
        # land it - from the moment the user asked, so every attempt reads the same absolute bound
        own = asked + float(naming_limits_for(session_id)[0]) - NAMING_LANDING_S
        verdict, stored, deadline, whose, naming = _scout_for_naming(session_id, own=own)
    except Exception as exc:  # noqa: BLE001 - the store is what broke; recorded below as it always was
        broke = exc
    else:
        if asked_at is not None and _superseded(stored, requested, asked_at=asked):
            logger.info("geometry naming: the part is being measured again or the words were "
                        "withdrawn - this attempt stands down, session=%s", session_id)
            return {"status": NAMING_WITHDRAWN, "named": False}
        if verdict == _SCOUT_LATER and _hand_the_naming_back(
                session_id=session_id, owner_id=owner_id, purpose_text=purpose_text,
                interpretation=interpretation, asked_at=asked, naming=naming):
            return {"status": NAMING_WAITING, "named": False, "look_again_in_s": NAMING_POLL_S}

    tracker = gp.Tracker(session_id, "naming")
    tracker.begin()
    # the naming's heartbeat: an FEA measurement of a big assembly runs for minutes with nothing
    # new to say, and must not be taken for a dead worker (time_boxed)
    tracker.start_heartbeat()
    token = gp.track(tracker)
    try:
        if broke is not None:
            raise broke
        if verdict == _SCOUT_LATER:
            # nothing took the wait back: held in place, as it was before (`_wait_for_scout`)
            stored = _wait_for_scout(session_id, asked_at=asked)
        elif verdict == _SCOUT_OVER:
            _note_giving_up(stored, began=asked, deadline=deadline, whose=whose)
        landed = _name(session_id=session_id, owner_id=owner_id, purpose_text=purpose_text,
                       interpretation=interpretation, stored=stored)
        tracker.finish(ok=landed.get("status") == STATUS_READY)
        return landed
    except Exception as exc:  # noqa: BLE001 - the user is told, in one sentence, and the intake carries on
        logger.exception("geometry naming failed - session=%s", session_id)
        tracker.finish(ok=False)
        reason = NAMING_TOO_LONG if _out_of_time(exc) else f"{type(exc).__name__}: {str(exc)[:200]}"
        try:
            # a duplicate attempt may already have named the check: a late failure never
            # replaces a result the user can act on
            current = read_check(session_id)
            if current is not None and current.get("status") == STATUS_READY and current.get("named"):
                logger.info("geometry naming: a failed attempt left the ready check alone - session=%s", session_id)
                return {"status": STATUS_READY, "named": True, "superseded_failure": reason}
            # the scout's facts, proposal and skin stay on the failed record: the stage keeps
            # the part for the user to name by hand, and a retry has something to name
            write_status(session_id, STATUS_FAILED, **_failed_record(reason, RETRY_NAMING, current),
                         **({"timed_out": True} if reason == NAMING_TOO_LONG else {}))
        except Exception:  # noqa: BLE001 - the store itself may be what broke
            logger.warning("geometry naming: could not record the failure for %s", session_id)
        return {"status": STATUS_FAILED, "named": False, "reason": reason, "step": RETRY_NAMING,
                "retry": RETRY_NAMING}
    finally:
        tracker.stop_heartbeat()
        gp.untrack(token)


def _name(*, session_id: str, owner_id: str, purpose_text: str, interpretation: dict | None,
          stored: dict | None) -> dict:
    """The naming's own work over `stored`, the scout's record as its caller found it
    (`run_geometry_naming`, which looks for it before it claims a worker slot). `started` measures
    this work alone: the wait, when there was one, is the queue's and is reported as the queue's."""
    from meshpipeline.application import geometry_progress as gp
    from meshpipeline.contracts.geometry_source import GeometryInterpretationRef
    from meshpipeline.contracts.object_storage import get_object_store

    started = time.time()
    if stored is None or stored.get("status") not in (STATUS_SCOUTED, STATUS_READY):
        status = (stored or {}).get("status") or "missing"
        if status in (STATUS_PENDING, "missing"):
            # the scout never finished in time: the request is marked withdrawn, so the chat
            # asks again once the part is measured - and not before, so a scout that never
            # comes cannot trap the conversation a second time
            mark_naming_withdrawn(session_id)
        logger.info("geometry naming skipped - session=%s scout status=%s", session_id, status)
        return {"status": status, "named": False}

    facts = dict(stored["facts"])
    # THE UNIT THE USER CONFIRMED, when the scout had to assume one: every millimetre in the facts
    # is re-read in the confirmed unit before the model or the user sees it.
    if facts.get("unit_assumed") and interpretation:
        interp_ref = GeometryInterpretationRef.from_payload(interpretation)
        k = float(interp_ref.scale_to_metres) / float(facts.get("scale_to_m") or 1.0)
        if abs(k - 1.0) > 1e-9:
            facts = _rescaled(facts, k)
            facts["unit_assumed"] = False
            facts["scale_to_m"] = float(interp_ref.scale_to_metres)
            facts["notes"] = [n for n in facts.get("notes", []) if UNIT_ASSUMED_NOTE_END not in n]
            # THE SKIN FOLLOWS THE FACTS: the stage places the pins at the corrected centroids on
            # the stored skin, so the skin is re-read in the same unit. The pictures show shape
            # only and stay as they are.
            _rescale_skin(session_id, k)

    gp.mark(gp.NAMING)
    if _is_thermal(facts):
        # the file names every part and says which way is up: nothing is asked of a model
        proposal = _proposal(facts, {})
        result = {k: v for k, v in stored.items() if k not in _STAMPED_KEYS + _FAILURE_KEYS}
        result.update(named=True, facts=facts, vision={}, proposal=proposal,
                      purpose_text=purpose_text[:2000], naming_seconds=round(time.time() - started, 1))
        landed = _land_named(session_id, result, stored)
        logger.info("geometry naming %s - session=%s (a thermal model names itself)", landed["status"], session_id)
        return landed
    if _is_fea(purpose_text):
        # AN FEA PART has no openings, no flow and no far field to name: the stage shows the part,
        # its size and unit, its bodies and the clean check, all measured. No model is asked.
        # What the FEA plan sizes from is measured here, in the unit just settled: the walls and
        # the stress hot spots (FEA build step 3)
        from meshpipeline.cad.fea_measure import FACT_KEY

        facts[FACT_KEY] = fea_measurements(stored, facts, interpretation)
        proposal = _proposal(facts, {})
        result = {k: v for k, v in stored.items() if k not in _STAMPED_KEYS + _FAILURE_KEYS}
        result.update(named=True, facts=facts, vision={}, proposal=proposal,
                      purpose_text=purpose_text[:2000], naming_seconds=round(time.time() - started, 1))
        landed = _land_named(session_id, result, stored)
        logger.info("geometry naming %s - session=%s (an FEA part: nothing to name)", landed["status"], session_id)
        return landed

    with tempfile.TemporaryDirectory(prefix=f"geometry_naming_{session_id[:8]}_") as tmp:
        store = get_object_store()
        shots: list[_Shot] = []
        for s in stored.get("snapshots") or []:
            dest = Path(tmp) / f"{s['name']}.png"
            try:
                store.download_file(object_key=s["object_key"], destination=dest)
            except Exception as exc:  # noqa: BLE001 - a missing picture costs one view, not the naming
                logger.warning("geometry naming: picture %s unavailable (%s)", s["name"], exc)
                continue
            shots.append(_shot_of(s, dest))
        vision = _name_with_vision(facts, shots, purpose_text=purpose_text, session_id=session_id,
                                   owner_id=owner_id)
        # WHICH WAY IS UP, by the pictures: asked only of a body the fluid flows around, once the
        # model has said what it is - the name is what lets it place a car it cannot place cold
        if "error" not in vision and _proposal(facts, vision)["flow"] == "external":
            seen = _upright_by_pictures(stored, tmp, part=str(vision.get("part") or ""),
                                        purpose_text=purpose_text, session_id=session_id, owner_id=owner_id)
            # a question that failed is its own failure, never the naming's: under "error" it
            # would make the whole answer read as unavailable
            if "error" in seen:
                seen = {"up_error": seen["error"]}
            vision.update(seen)
    proposal = _proposal(facts, vision)
    # what the scout stored, minus the fields write_status writes itself: the status, the clock,
    # and the session id - which it also takes as its first argument
    result = {k: v for k, v in stored.items() if k not in _STAMPED_KEYS + _FAILURE_KEYS}
    result.update(named=True, facts=facts, vision=vision, proposal=proposal,
                  purpose_text=purpose_text[:2000], naming_seconds=round(time.time() - started, 1))
    # the write is part of the step: a result the store refuses is stored as a failure over the
    # scout's record, so the stage stops waiting and keeps the part
    landed = _land_named(session_id, result, stored)
    logger.info("geometry naming %s - session=%s in %.1fs (model %s)", landed["status"], session_id,
                result["naming_seconds"], "answered" if "error" not in vision else "unavailable")
    return landed


def _land_named(session_id: str, result: dict, named_from: dict) -> dict:
    """Store the naming's `ready` record. A naming made on a PREVIEW (it waited for the full reading
    as long as its limit allowed) is merged onto the full reading when that has landed meanwhile -
    its facts (read in the naming's unit), its openings and pictures, with what the naming added -
    so the measured part is never lost under a ready record built from the quick drawing. When the
    full reading has not landed, the record says it was named on the preview, and the scout merges
    its full reading in when it lands (run_geometry_check)."""
    result = dict(result)
    on_preview = result.pop("preview", None) == PREVIEW_RUNNING or bool(result.get("named_on_preview"))
    if on_preview:
        try:
            full = read_check(session_id)
        except Exception:  # noqa: BLE001 - unreadable: the naming's record stands as it is
            full = None
        if full is not None and full.get("status") == STATUS_SCOUTED and not is_preview(full) and full.get("facts"):
            result = merged_onto_full(result, named_from, full)
        else:
            result["named_on_preview"] = True
    return store_status(session_id, STATUS_READY, RETRY_NAMING, **result)


def merged_onto_full(named: dict, named_from: dict, full: dict) -> dict:
    """A ready record the naming built on the preview `named_from`, re-made on the scout's `full`
    reading: the full facts in the unit the naming settled (`scale_to_m`), plus every fact the naming
    added (an FEA part's measurement), the proposal drawn again from them with the model's answer,
    and the full reading's pictures and openings. Pure."""
    named_facts = dict(named.get("facts") or {})
    base_facts = (named_from or {}).get("facts") or {}
    facts = dict(full.get("facts") or {})
    try:
        k = float(named_facts.get("scale_to_m") or 0.0) / float(facts.get("scale_to_m") or 0.0)
    except (TypeError, ValueError, ZeroDivisionError):
        k = 1.0
    if k > 0 and abs(k - 1.0) > 1e-9:
        facts = _rescaled(facts, k)
        facts["scale_to_m"] = named_facts.get("scale_to_m")
        facts["unit_assumed"] = named_facts.get("unit_assumed", False)
        facts["notes"] = [n for n in facts.get("notes", []) if "assume millimetres" not in n]
    facts.update({key: v for key, v in named_facts.items() if key not in base_facts})
    vision = named.get("vision")
    out = {key: v for key, v in full.items() if key not in _STAMPED_KEYS + _FAILURE_KEYS + ("preview",)}
    out.update({key: named[key] for key in ("named", "vision", "purpose_text", "naming_seconds") if key in named})
    out.update(facts=facts, proposal=_proposal(facts, vision))
    out.pop("named_on_preview", None)
    return out


#: An upload larger than this is not measured for FEA in the naming step (the record says so; the
#: plan then sizes from the part's size alone). Version 1's parts are single parts, far smaller.
FEA_MEASURE_MAX_MB = 80.0


class _TooBig(ValueError):
    """A file past FEA_MEASURE_MAX_MB."""


def fea_measurements(stored: dict, facts: dict, interpretation: dict | None) -> dict:
    """THE FEA MEASUREMENT of the stored check's upload (cad/fea_measure): bodies, the wall under
    every face and the hot spots, in millimetres under the facts' unit (`scale_to_m` says which;
    application/fea_check.in_unit re-reads it in another). A CAD file is read on its faces, in the
    coordinates the scout read it in; a triangle file on its triangles. Never fails the naming: a
    part it cannot measure says why, and the plan sizes from what the check has."""
    from meshpipeline.cad.fea_measure import VERSION, measure_cad, measure_triangles

    scale = float(facts.get("scale_to_m") or 0.001)
    started = time.time()
    try:
        from meshpipeline.cad.ingest import canonicalise
        from meshpipeline.cad.normalise import occ_scale_transform
        from meshpipeline.cad.scout import read_cad
        from meshpipeline.cad.scout_mesh import read_triangles
        from meshpipeline.contracts.geometry_source import GeometryInterpretationRef, GeometrySourceRef
        from meshpipeline.contracts.intake_formats import GeometryKind

        ref = GeometrySourceRef.from_payload(stored["source"])
        interp_ref = GeometryInterpretationRef.from_payload(interpretation) if interpretation else None
        with tempfile.TemporaryDirectory(prefix="fea_measure_") as tmp:
            work = Path(tmp)
            fetched = _fetch(ref, work)
            size_mb = fetched.stat().st_size / 1e6
            if size_mb > FEA_MEASURE_MAX_MB:
                raise _TooBig(f"the file is {size_mb:.0f} MB, over the {FEA_MEASURE_MAX_MB:.0f} MB measured "
                              "for a single part")
            canonical = canonicalise(fetched, work, stem="geometry", ecxml_form="placed")
            if canonical.kind is GeometryKind.cad:
                # the scout's own reading: the confirmed unit when there is one, else the file's
                prepared, _note = _prepared_coordinates(canonical.path, interp_ref, ref)
                mm_per_unit = 1000.0 * float(occ_scale_transform(prepared).ScaleFactor())
                shape = read_cad(canonical.path)
                record = measure_cad(shape, mm_per_unit=mm_per_unit)
                if int(record.get("bodies") or 0) > 1:
                    # AN ASSEMBLY: its parts, where they touch or pass into each other, and every
                    # face named Part_k_Face_j - the names the delivered files use
                    from meshpipeline.cad.fea_assembly import measure_assembly
                    record = measure_assembly(shape, record, source=canonical.path, mm_per_unit=mm_per_unit)
                # MESH-1: WHERE THE CAD MAY BE BROKEN, for the stage to WARN about (never a stop): the
                # folds the measurement found and the crossings the clean check found, each confirmed
                # only when a second, independent measure agrees (cad/suspect_defects)
                try:
                    from meshpipeline.cad import suspect_defects as SD
                    record["suspects"] = SD.find(shape, record, validity=facts.get("validity"))
                except Exception as exc:  # noqa: BLE001 - no suspects measured is no warning
                    logger.warning("geometry check: suspected defects not measured (%s)", type(exc).__name__)
            else:
                record = measure_triangles(read_triangles(canonical.path) * scale * 1000.0)
        record.update(measured=True, scale_to_m=scale)
    except Exception as exc:  # noqa: BLE001 - the measurement informs the plan; the check still lands
        logger.warning("geometry check: the FEA measurement did not run (%s: %s)", type(exc).__name__,
                       str(exc)[:200])
        reason = str(exc) if isinstance(exc, _TooBig) else f"the part could not be measured ({type(exc).__name__})"
        record = {"version": VERSION, "measured": False, "reason": reason, "scale_to_m": scale,
                  "seconds": round(time.time() - started, 2)}
    logger.info("geometry check: FEA measurement %s in %.1fs - %d hot spot(s)",
                "done" if record.get("measured") else "skipped", time.time() - started,
                len(record.get("hot_spots") or []))
    return record


def naming_origin(requested: dict | None, fallback: float | None = None) -> float:
    """WHEN THE USER ASKED, as the marker records it (`mark_naming_requested`): the one origin every
    attempt of one request shares. A naming that gives its slot back and is published again must
    measure its wait from here and not from the attempt it happens to be on - measured from the
    attempt, the deadline it holds the scout to would be pushed further out by every attempt, and
    the read path's box (`time_boxed`, which measures the naming from this same `requested_at`)
    would be the only thing left bounding it. Falls back to `fallback`, else now, for the 29 ms in
    which the task can be picked up before the marker lands (geometry_hold.queue_naming publishes
    first and marks second; measured at 29 ms on session 718c42dc, 2026-12-14)."""
    try:
        asked = float((requested or {}).get("requested_at") or 0.0)
    except (TypeError, ValueError):
        asked = 0.0
    return asked or float(fallback if fallback is not None else time.time())


def _superseded(stored: dict | None, requested: dict | None, *, asked_at: float) -> bool:
    """Whether the words an attempt carries are no longer the ones owed: the request was withdrawn,
    or THE PART IS BEING MEASURED AGAIN since it was asked.

    The retry route clears the marker and queues a fresh scout in one breath (api/v1/geometry:
    `clear_naming_request`, then `start_scout`, which stamps a new `queued_at`). Clearing the marker
    stops the read path reporting the naming, but it cannot cancel an attempt already published, so
    a chain belonging to the OLD measurement would wait out the new scout and land a `ready` record
    over a check somebody deliberately restarted. The fresh `queued_at` is the durable sign of that,
    and it needs no marker to read. A naming RETRY (`restart_naming`) re-stamps the marker and
    leaves `queued_at` alone, and two chains over one measurement are harmless - both write the
    same `ready`, as geometry_hold.withdraw_naming already says.

    ONLY A REPUBLISHED ATTEMPT ASKS THIS, and the gate at the call site is load-bearing, not
    caution: an attempt carries `asked_at` only when a previous one handed the slot back, and that
    carried value is the ONLY thing that survives a cleared marker. The first attempt has none, so
    `naming_origin` falls back to NOW - and against "now" both tests here are blind by
    construction: a `queued_at` stamped before this instant never looks fresher than it, and a
    marker that was cleared reads as "not asked" rather than as withdrawn. The window this guards
    is the one a CHAIN opens and a single attempt cannot: the minutes between the ask and some
    later attempt, with the original ask still in hand to measure them from."""
    if requested is not None and requested.get("withdrawn"):
        return True
    try:
        return float((stored or {}).get("queued_at") or 0.0) > float(asked_at) + 1e-6
    except (TypeError, ValueError):
        return False


def _hand_the_naming_back(*, session_id: str, owner_id: str, purpose_text: str,
                          interpretation: dict | None, asked_at: float,
                          naming: dict | None = None) -> bool:
    """GIVE THE WORKER SLOT BACK and ask for this naming again in NAMING_POLL_S. True when the queue
    took it; False when nothing is composed to run the naming, or the broker refused - and then the
    caller waits in place instead, because holding a slot is a smaller harm than losing the naming.

    IT LEAVES THE RECORD THAT SAYS SO, BEFORE IT PUBLISHES (`Tracker.queued_until`, written over
    `naming` - the naming's part of the worker's record as this attempt's own look already read it,
    so no second read is needed). Before the marker there was NOTHING in progress.json for the
    naming between attempts, and ~99.8% of the wait is between attempts (3 ms of work per 2,000 ms),
    so a worker rolled in that window - a deploy, a `docker compose up`, a preemption, a hard kill -
    left the identical loss reading as "no record": the slow branch of `time_boxed`, which is
    `naming_hard_limit_s` + STALE_MARGIN_S = 3,769 s = 62.8 min on the measured 15.9 MB file, with
    no Try again, for a message that is never coming back. The same loss at HEAD was a worker that
    stopped beating: NAMING_STOPPED and a Try again in 300 s. The marker puts that back.

    THE MARKER FIRST, THE MESSAGE SECOND, for the same reason `start_scout` marks before it
    publishes: the republished attempt can be picked up while this one is still returning, and a
    marker written after that would put a queued record over a live worker's.

    WHY THE SLOT MATTERS. The geometry queue runs at concurrency 2 (.env
    GEOMETRY_CHECK_WORKER_CONCURRENCY, docker-compose.yml `worker-geometry`, and
    deploy/gcp/worker/startup.sh, which runs `--concurrency 2` on the fleet too), and BOTH geometry
    tasks are routed to it (adapters/pipeline_execution/celery_app.py `task_routes`). A naming that
    waited in place held one of those two slots for every second of the wait while doing a fraction
    of a second of its own work, so ONE customer's session could fill both - its scout in one slot
    and its naming spinning in the other - and the next customer's scout could not start.

    MEASURED on the real product, 2026-12-14, three sessions of one 15,883,539-byte STEP, read from
    each session's own geometry_check/progress.json:

        bcbee941  uncontended   queued   0.016 s   scout body 210.20 s
        0774cb50  uncontended   queued   0.048 s   scout body 220.25 s
        718c42dc  CONTENDED     queued 165.771 s   scout body 215.41 s

    718c42dc's scout started 0.007 s after 0774cb50's scout returned and its naming 0.001 s after
    0774cb50's naming returned; its 165.771 s of queue was 43% of that customer's 386 s from upload
    to ready, on a file that takes 210-220 s uncontended. The naming it waited behind held its slot
    for 216.8 s (picked_at 1797243047.904 to ended_at 1797243264.700) to do a naming step that
    measured 0.0505 s - 5.294 s on a cold cache.

    WHY THIS AND NOT THE OTHER THREE WAYS.
    - THE SCOUT PUBLISHING THE NAMING WHEN IT FINISHES would need no wait at all, and it loses on
      two things it cannot get. The naming's `interpretation` is read from the database at the
      moment the user answered (geometry_hold.interpretation_payload, which needs db, session,
      owner_id AND organization_id); the scout task carries none of those, and the interpretation it
      was handed at upload is the one from BEFORE the unit question - which is the whole
      `unit_assumed` correction in `_name`. And the scout publishes only on paths it reaches: a
      scout that is killed or loses its VM reaches none, so the preview the naming names when the
      scout runs out of time (`_note_giving_up`, and the 2026-10-30 customer run in `step_limits`)
      would never be named at all.
    - A QUEUE OF ITS OWN FOR THE WAITER moves the contention instead of removing it: a waiter that
      still holds its slot blocks the next customer's NAMING, and the first customer's own naming
      is what the second customer's naming then waits behind. It also costs celery_app.py,
      docker-compose.yml, deploy/gcp/worker/startup.sh, the queue-depth publisher and
      tests/unit/deploy/test_geometry_check_queue.py, which pins the routed-queue set exactly.
    - `self.retry(countdown=)` IS THIS MECHANIC with more to go wrong: `name_geometry` is declared
      `bind=False, max_retries=0` (adapters/pipeline_execution/celery.py), Celery's `Retry` derives
      from `Exception` so the body's own `except Exception` would store it as a failed check, and
      `application/` would have to know what a Celery task is. It knows only this seam."""
    from meshpipeline.application import geometry_progress as gp
    from meshpipeline.contracts.geometry_check import enqueue_naming

    if NAMING_POLL_S <= 0:
        # A HAND-BACK WITH NO COUNTDOWN IS THE DEFECT AMPLIFIED, not a faster poll: the republish
        # is immediate, so the chain holds a slot continuously AND floods the broker. Wait in
        # place instead - one slot held once is what this route exists to avoid, but it is bounded.
        logger.warning("geometry naming: NAMING_POLL_S is %s - the wait is held in place instead of "
                       "republished without a countdown, session=%s", NAMING_POLL_S, session_id)
        return False
    gp.Tracker(session_id, "naming").queued_until(NAMING_POLL_S, stored=naming)
    try:
        return bool(enqueue_naming(session_id=session_id, owner_id=owner_id, purpose_text=purpose_text,
                                   interpretation=interpretation, asked_at=asked_at,
                                   after_s=NAMING_POLL_S))
    except Exception as exc:  # noqa: BLE001 - the broker's weather; the slot is held instead
        logger.warning("geometry naming: the queue would not take the wait back (%s: %s) - session=%s",
                       type(exc).__name__, exc, session_id)
        return False


def _scout_for_naming(session_id: str, *, own: float) -> tuple[str, dict | None, float, str, dict | None]:
    """ONE LOOK AT THE SCOUT, for the naming that needs its full reading: the verdict (_SCOUT_READY:
    name what is stored; _SCOUT_LATER: it may still land a reading; _SCOUT_OVER: it never will), the
    record as stored, the deadline the verdict was read against, whose clock that was, and the
    NAMING's own part of the worker's record as this same read found it - which is what the
    hand-back leaves its queued marker over (`Tracker.queued_until`), so the look and the marker
    cost one read between them and not two. None when this look did not have to read that record at
    all, which is the _SCOUT_READY case, where nothing is handed back.

    IT WAITS ON THE SCOUT, NOT ON A CLOCK OF ITS OWN. What ends the wait is what ends the scout:
    its heartbeat stopping (`geometry_progress.beating` - killed, or its VM went away), or its own
    deadline passing (`scout_deadline`: the limits it was queued under, sized to its file, plus the
    margin the read path allows it). Those are the same two tests `time_boxed` applies, so the
    naming and the console cannot disagree about whether the part is still being measured.

    THE CLOCK IT USED INSTEAD WAS ITS OWN SOFT LIMIT, which has nothing to do with how long the
    scout takes, and lost to it by arithmetic on every file big enough to matter - see
    `step_limits` for the numbers and the measured customer run. The naming's own limit is now
    derived from the scout's, so the only wait it cuts short is one past LIMIT_CEILING_S.

    `own` IS AN ABSOLUTE TIME, computed once from `naming_origin` and therefore the same on every
    attempt of one request: the verdict a chain of attempts reaches is the verdict one unbroken wait
    would have reached, which is how `step_limits`' derivation stays true across the WHOLE sequence
    of attempts rather than only inside each one."""
    from meshpipeline.application import geometry_progress as gp

    stored = read_check(session_id)
    # A PREVIEW is not the measured part: the scout is still at work on it, so the naming waits
    # for the full reading - and names the preview only if that does not come in time
    if stored is not None and stored.get("status") != STATUS_PENDING and not is_preview(stored):
        return _SCOUT_READY, stored, own, "", None
    at = time.time()
    record = gp.read_progress(session_id) or {}
    naming = record.get("naming") if isinstance(record.get("naming"), dict) else None
    scout = record.get("scout")
    scout = scout if isinstance(scout, dict) else None
    # the same two reads `time_boxed` makes: a still-queued scout's record has to name the
    # marker it started from, or it is an earlier attempt's and says nothing about this one
    beating = (gp.beating(scout, at, marker=float(stored.get("written_at") or 0.0))
               if stored is not None and stored.get("status") == STATUS_PENDING
               else gp.beating(scout, at))
    deadline = min(scout_deadline(stored), own) if stored is not None else own
    if beating is False or at >= deadline:
        # WHOSE CLOCK ENDED IT, said in the record: the scout stopping is no clock at all, and
        # the naming's own limit binding means the file is past LIMIT_CEILING_S
        whose = ("the scout stopped beating" if beating is False
                 else "the naming's own limit" if deadline >= own else "the scout's own limit")
        return _SCOUT_OVER, stored, deadline, whose, naming
    return _SCOUT_LATER, stored, deadline, "", naming


def _note_giving_up(stored: dict | None, *, began: float, deadline: float, whose: str) -> None:
    """The determinism record for a naming that stopped waiting for the scout. `began` is
    `naming_origin`, so `waited_s` is the wait the USER saw - across every attempt of the request -
    and not the length of whichever attempt happened to be the one that gave up."""
    from meshpipeline.engines.determinism import note_time_limit

    at = time.time()
    if stored is None or stored.get("status") == STATUS_PENDING:
        note_time_limit("geometry_check.naming", "the naming stopped waiting for the scout",
                        budget_s=max(0.0, deadline - began), waited_s=round(at - began, 1),
                        ended_by=whose)
    else:
        # GIVING UP ON A PREVIEW WAS THE ONE CASE THAT SAID NOTHING, and it is the case
        # that reaches a customer. `determinism` exists to record "every time a wall clock
        # changed a decision"; this clock changes which facts the whole naming is built
        # from, and the record went out with no sign of it.
        #
        # MEASURED on the first customer assembly, 2026-10-30 (ColdPlateAssembly_CLEAN.step,
        # 15,883,539 bytes, 6 solids, 9,226 faces), session fb5e5589:
        #
        #     naming waited      1,016 s (its own soft limit 1,076 less a minute)
        #     the scout needed   1,303.9 s (reading 34.6, measuring 711.1, then openings)
        #     so the naming      named the PREVIEW and stored it as ready at 1,022.2 s
        #     the customer saw   a finished check, 0 openings, no reason, for 5 min 16 s
        #
        # The preview's facts carry `confidence: {"input_kind": 0.0}` and `openings: []` by
        # construction (preview_facts), so the proposal that went out said solid-body with
        # no mouths, and `_kinds_on_offer` could not offer solid-assembly. The scout's full
        # reading - 3 openings, 52,144.56 mm3 of coolant - landed afterwards and
        # `merged_onto_full` put it under the naming, which is why the record is right now
        # and was wrong then. None of that was recoverable from the stored record: the only
        # trace was the stale note preview_facts leaves behind.
        note_time_limit(
            "geometry_check.naming",
            "the naming stopped waiting and named the preview: the proposal is built from "
            "the quick drawing, with no openings and no confidence in its kind",
            budget_s=max(0.0, deadline - began), waited_s=round(at - began, 1),
            ended_by=whose)


def _wait_for_scout(session_id: str, *, asked_at: float | None = None) -> dict | None:
    """The stored scout, once it is no longer pending, WAITED FOR IN PLACE - holding the worker slot
    for every second of it.

    THE ORDINARY PATH NO LONGER COMES THROUGH HERE. `run_geometry_naming` takes ONE look
    (`_scout_for_naming`) and, while the scout may still land a reading, hands its slot back and
    asks for itself again (`_hand_the_naming_back`, which carries the measurement that forced it).
    This is the fallback for when the queue will not take the wait back - nothing composed to run
    the naming, or a broker that refused - where holding the slot is a smaller harm than losing the
    naming altogether.

    `asked_at` is `naming_origin`: the moment the user asked, which every attempt of one request
    shares. None measures from now, for a single call that will not be published again."""
    began = naming_origin(None, asked_at)
    # the naming's own limit for this file, less the time it needs to name what is stored and land
    # it. The derivation in `step_limits` puts this beyond the scout's deadline for every file
    # under the ceiling, so this bound exists for the one case that is past it.
    own = began + float(naming_limits_for(session_id)[0]) - NAMING_LANDING_S
    while True:
        verdict, stored, deadline, whose, _naming = _scout_for_naming(session_id, own=own)
        if verdict == _SCOUT_OVER:
            _note_giving_up(stored, began=began, deadline=deadline, whose=whose)
        if verdict != _SCOUT_LATER:
            return stored
        # the floor is for a NAMING_POLL_S of zero, which `_hand_the_naming_back` refuses to
        # republish on: this loop is where such a setting lands, and it must not spin the store
        time.sleep(max(0.25, NAMING_POLL_S))


def rescaled_lengths(value, k: float):
    """Every length in a facts dict re-read by factor k: `*_mm` and `*_m` scale by k, areas by k
    squared, nested lists and dicts alike. Keys that carry no unit are left alone. The naming
    re-reads the scout's facts with it; the confirm re-reads the user's answers the same way."""
    if isinstance(value, dict):
        out = {}
        for key, v in value.items():
            if key.endswith("_mm2") or key.endswith("_m2"):
                out[key] = _scale_numbers(v, k * k)
            elif key.endswith("_mm") or key.endswith("_m") or key in ("bbox_min_m", "bbox_max_m"):
                out[key] = _scale_numbers(v, k)
            else:
                out[key] = rescaled_lengths(v, k)
        return out
    if isinstance(value, list):
        return [rescaled_lengths(v, k) for v in value]
    return value


_rescaled = rescaled_lengths


def _skin_rescaled_by(skin_key: str) -> float:
    """What the stored skin says it was already scaled by (`rescaled_by`, written by _rescale_skin),
    else 1.0. Read before a skin is REPLACED by a fuller drawing of the same part: the naming may
    have re-read the file in the unit the user settled, and the replacement has to follow it or the
    stage would draw the part a thousand times the size of its own pins. Never raises."""
    from meshpipeline.contracts.object_storage import get_object_store

    try:
        return float(json.loads(get_object_store().get_bytes(object_key=skin_key)).get("rescaled_by") or 1.0)
    except Exception:  # noqa: BLE001 - no skin, or one that says nothing: it was never rescaled
        return 1.0


def _rescale_skin(session_id: str, k: float) -> None:
    from meshpipeline.contracts.object_storage import ObjectNotFound, get_object_store

    key = check_object_key(session_id, "skin.json")
    try:
        skin = json.loads(get_object_store().get_bytes(object_key=key))
    except ObjectNotFound:
        return
    import numpy as np

    blocks = list(skin.get("patches") or [])
    if isinstance(skin.get("edges"), dict):
        blocks.append(skin["edges"])                 # the sharp edges ride on their own points
    for p in blocks:
        for name in ("positions_b64", "points_b64"):
            if p.get(name):
                arr = np.frombuffer(base64.b64decode(p[name]), dtype=np.float32) * float(k)
                p[name] = base64.b64encode(arr.astype(np.float32).tobytes()).decode("ascii")
    # A PART'S OWN SIZE AND VOLUME TRAVEL WITH ITS POINTS. cad/solid_parts.parts_payload puts
    # `size_mm` and `volume_mm3` on every patch, because "is this my part?" is the question the
    # stage exists to answer and a name alone does not answer it. They are read off the same
    # triangles, so a re-read that multiplies the points by 1000 and leaves these alone leaves the
    # drawing saying 10.0 mm about a part its own points now put 10 m across. Nothing renders them
    # yet (partsLegend draws name and colour), which is the only reason the stale number was
    # harmless, and not a reason to leave it.
    for p in skin.get("patches") or []:
        if isinstance(p.get("size_mm"), list):
            p["size_mm"] = [round(float(v) * float(k), 4) for v in p["size_mm"]]
        if isinstance(p.get("volume_mm3"), (int, float)) and not isinstance(p["volume_mm3"], bool):
            p["volume_mm3"] = round(float(p["volume_mm3"]) * float(k) ** 3, 4)
    # THE FACTOR TRAVELS WITH THE SKIN: anything placed on it from the kernel's own millimetres (a
    # repair review's cameras) reads it, as the stage reads scale_to_m. Cumulative across rescales.
    skin["rescaled_by"] = float(skin.get("rescaled_by") or 1.0) * float(k)
    _store_json(key, skin)


def _scale_numbers(v, k: float):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return round(v * k, 6)
    if isinstance(v, list):
        return [_scale_numbers(x, k) for x in v]
    return v


# ------------------------------------------------------------------ naming the stickers ----
NAME_TOOL = {
    "type": "function",
    "function": {
        "name": "name_geometry",
        "description": ("Say what the pictured part is and what each numbered sticker marks. Use "
                        "only the sticker numbers you were given; never invent one."),
        "parameters": {
            "type": "object",
            "properties": {
                "part": {"type": "string", "description": "What the part is, in a few words (a pipe elbow, a manifold, a car body, a city block)."},
                "flow": {"type": "string", "enum": ["internal", "external"],
                         "description": "internal: fluid flows THROUGH the part. external: fluid flows AROUND it."},
                "input_kind": {"type": "string",
                               "enum": ["body-surface", "fluid-domain", "solid-body", "solid-assembly"],
                               "description": "body-surface: the part's wall, with a hollow inside for the fluid. "
                                              "fluid-domain: the fluid volume itself. solid-body: a body the fluid flows around. "
                                              "solid-assembly: a solid block with coolant passages bored through it (a cold "
                                              "plate, a chip package, a heat-exchanger core) - the metal AND the coolant are "
                                              "both meshed, as coupled regions."},
                "openings": {
                    "type": "array",
                    "items": {"type": "object", "properties": {
                        "id": {"type": "integer", "description": "The sticker number."},
                        "name": {"type": "string", "description": "A short patch name, e.g. inlet, outlet, outlet_2."},
                        "role": {"type": "string", "enum": ["inlet", "outlet", "not_an_opening"],
                                 "description": "inlet or outlet; not_an_opening for a sticker on a bolt hole, a mounting face or anything the fluid does not pass through."},
                        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                    }, "required": ["id", "name", "role", "confidence"]},
                },
                "nose_view": {"type": "string", "enum": ["overview", "iso", "top", "front", "side", "end", "unknown"],
                              "description": "EXTERNAL flow only: the picture in which the part's NOSE (the end that meets "
                                             "the oncoming fluid) is clearest. Prefer top, front, side or end over iso."},
                "nose_side": {"type": "string", "enum": ["left", "right", "top", "bottom", "unknown"],
                              "description": "EXTERNAL flow only: where the nose sits in that picture - at its left, right, "
                                             "top or bottom edge."},
                "nose_axis": {"type": "string", "enum": ["+x", "-x", "+y", "-y", "+z", "-z", "unknown"],
                              "description": "EXTERNAL flow only: the direction from the part's middle to its NOSE - the end "
                                             "that meets the oncoming fluid (a car's nose, a wing's leading edge, a nacelle's "
                                             "intake, an aircraft's nose) - read against the axis marker in the pictures. "
                                             "unknown when no end is plainly the nose."},
                "flow_axis": {"type": "string", "enum": ["+x", "-x", "+y", "-y", "+z", "-z", "unknown"],
                              "description": "EXTERNAL flow only: ONLY what the user's own words say about the direction "
                                             "the fluid travels (\"flow along +y\"). unknown when the user did not say. "
                                             "Never read it off the pictures: the nose fields do that."},
                "real_length_m": {"type": "number", "minimum": 0,
                                  "description": "How long a real one of what this part is usually is, in METRES, "
                                                 "judged from what the part is and the user's words - NOT from the "
                                                 "sizes you were given, which are read in a unit that may be wrong "
                                                 "(a wind turbine blade: about 60-120; a car: about 4.5; a pipe "
                                                 "elbow: about 0.1-1). Leave it out when you cannot tell."},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1,
                               "description": "How sure you are about the part and the flow direction overall."},
                "notes": {"type": "string", "description": "Anything the user should check, in one or two plain sentences. Say if you see an opening that has no sticker."},
            },
            "required": ["part", "flow", "input_kind", "openings", "confidence"],
        },
    },
}

_SYSTEM = (
    "You are looking at pictures of one CAD part. Yellow stickers with numbers mark the openings a "
    "measuring step found; the numbers are the only names you may use. Say what the part is, "
    "whether fluid flows through it or around it, and for every sticker which opening it is and "
    "whether fluid enters (inlet) or leaves (outlet) there - or that it is not an opening at all "
    "(a bolt hole, a mounting face). The stickers and the measuring step's guess of the kind are a "
    "machine's first reading, not facts, with ONE exception: where a sticker is said to have the "
    "part itself straight ahead of it, that was measured by a ray and the pictures cannot see it "
    "- a capped bore and an open one are the same dark circle - so answer not_an_opening for that "
    "sticker whatever it looks like. Otherwise: a closed solid with flat ends may be the water inside a "
    "pipe, or a wing, a car body, a rotor with flat hub faces. The user's own description decides "
    "what the part is and which way the fluid goes; when they say the fluid flows AROUND the part, "
    "or the part is plainly a body, answer external / solid-body and mark every sticker "
    "not_an_opening. A solid block with coolant passages bored THROUGH it - a cold plate, a chip "
    "package, a heat-exchanger core - is solid-assembly rather than solid-body: the coolant runs "
    "through the passages and both the metal and the coolant get meshed, so name the passage "
    "mouths inlet and outlet. Say solid-assembly only when you can see passage mouths on the "
    "part; a car body, a wing or a hull is solid-body however many bolt holes it has. "
    "Every picture carries an axis marker in its corner: red is +X, green +Y, "
    "blue +Z, and each picture says which way its camera looks. For a body the fluid flows "
    "AROUND, first find its NOSE - the end that meets the oncoming fluid: a car's rounded front, a "
    "wing's rounded leading edge, a nacelle's intake, an aircraft's nose. Say which picture shows "
    "it best (nose_view) and at which edge of that picture it sits (nose_side: left, right, top or "
    "bottom); the code turns that into the part's axes. Give nose_axis too, read against the marker, "
    "when you can. The fluid then travels the opposite way. Say how long a real one of what this part "
    "is usually is (real_length_m, in metres) from what it is, never from the sizes: those are read in "
    "a unit that may be wrong. If the pictures do not settle something, say so with a low "
    "confidence rather than guessing confidently. Answer by calling name_geometry."
)


def _image_part(path: Path) -> dict:
    data = base64.b64encode(path.read_bytes()).decode()
    return {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{data}"}}


def _facts_text(facts: dict, shots, purpose_text: str) -> str:
    from meshpipeline.contracts.intake_formats import THERMAL_CHECK
    from meshpipeline.render.scout_snapshots import camera_words

    # `single_solid` IS NOT SAID OF A FILE THAT HOLDS SIX. The scout gives the whole upload one
    # body_kind and never branches on how many solids it read - `cad/scout` reports
    # `solids=len(solids)` and no decision consults it - so a six-solid assembly reached this step
    # as "solid-body (single_solid), flow external". That is the one sentence in the model's
    # context which contradicts the part names listed a few lines below it, and the prompt tells
    # the model the measuring step's reading is worth weighing. What the file holds is said
    # instead; a part the scout read as a wall or a surface still says so, with the count beside it.
    _solids = int(facts.get("solids") or 0)
    _read_as = str(facts.get("body_kind") or "")
    if _solids >= MIN_ASSEMBLY_SOLIDS:
        _count = f"{_solids} solids"
        _read_as = _count if _read_as in ("single_solid", "unknown", "") else f"{_read_as}, {_count}"
    lines = [f"Part size: {facts['size_mm'][0]:.0f} x {facts['size_mm'][1]:.0f} x {facts['size_mm'][2]:.0f} mm.",
             f"Measuring step's guess: {facts['input_kind']} ({_read_as}), flow {facts['flow']}."]
    lines.append("These sizes are read in the unit the file declares (or millimetres when it declares "
                 "none), which is sometimes wrong by a factor of 1000: judge real_length_m from what "
                 "the part is, not from them.")
    if facts.get("read_as") == "mesh":
        lines.append("The file is a triangle mesh, so the measurements are close, not exact.")
    if facts.get("part_names"):
        # THE WORDS THE PERSON WHO DREW IT USED. Offered as evidence and not as an instruction:
        # a name can be generic, stale or simply wrong, and the pictures are what is being read.
        # But on an assembly they are often the whole answer, and this step had never seen them.
        lines.append(
            "The file names its own solids: " + ", ".join(facts["part_names"]) + ". Those are the "
            "words the person who drew the part used. On an assembly they often say which sticker "
            "is which - a sticker on the end face of a solid called Inlet is the inlet - so weigh "
            "them, but they can be generic, stale or wrong, and the pictures decide.")
    # WHO SAYS SO IS THE POINT OF THIS SENTENCE, and `solid-assembly` alone does not say it. The
    # kind reaches these facts two ways. An ECXML thermal model DECLARES its regions, its air and
    # its openings, and for that file "settled by the file" is exactly right. A cold plate gets
    # the same kind from `cad/fluid_volume_check` because a split found coolant inside it - the
    # file declares nothing, there is no air around anything, and telling the model its stickers
    # are settled is telling it not to look. (Reaching the plate is new; the one-solid branch of
    # that module has set this kind, with `source_regions` empty, since 2026-10-29.)
    # ...AND `source_regions` DOES NOT SAY THE FILE DECLARED ANY OF IT. `CanonicalGeometry.regions`
    # is "named groups/bodies the source carried, as written", which a named multi-solid ASCII STL
    # carries too (cad/ingest/canonical: _ascii_solid_names, the tidied STL, every converted
    # surface format with named groups), and `facts.update(canonical.facts())` puts them in these
    # same facts. So the plate this sentence was fixed FOR - uploaded as a two-solid named STL
    # instead of a STEP - had `source_regions` set, took this branch, and was told its stickers
    # were settled by a file that declares no openings at all. What tells the two apart is where
    # the openings came from: a split that cut them is not the file stating them.
    _from_split = facts.get("openings_from") == "fluid_volume"
    _declared = (bool(facts.get("source_regions")) or facts.get("check_mode") == THERMAL_CHECK) \
        and not _from_split
    if facts.get("input_kind") == "solid-assembly" and _declared:
        regions = facts.get("source_regions") or []
        lines.append("The file itself declares this: an assembly of "
                     + (f"{len(regions)} regions (its parts and the air around them)" if regions
                        else "solid parts and the air around them")
                     + ", with its openings stated in the file. The kind, the flow and the stickers "
                     "are settled by the file; say what the part is.")
    elif facts.get("openings_from") == "fluid_volume":
        # ...and the true thing to say instead, which is stronger evidence than anything the
        # outside of the part shows: the stickers are not read off its faces at all.
        lines.append("The stickers are not read off the part's outside. A split of the space "
                     "inside it cut a fluid volume out of the part, and they are the caps where "
                     "that fluid meets the outside - so there IS a passage through this part "
                     "however solid it looks. What is open is which mouth is which.")
    if purpose_text:
        lines.append(f"The user said: {purpose_text.strip()[:600]}")
    if stickered(facts):
        lines.append("Stickers:")
        for o in stickered(facts):
            size = f"{o['diameter_mm']:.0f} mm across" if o["shape"] == "circle" \
                else f"{o.get('width_mm', 0):.0f} x {o.get('height_mm', 0):.0f} mm"
            # WHAT THE PICTURES CANNOT ANSWER IS SAID IN WORDS. The measuring step rays each
            # mouth along its own normal, and the one thing that reading settles - is there metal
            # of this same part immediately in front of this mouth - is invisible in a render: a
            # capped bore and an open one are the same dark circle. The model was being asked for
            # it anyway, and on the customer cold plate it answered `outlet` at 0.98 on a mouth
            # this same record had measured blind and scored 0.5.
            shut = "; the part itself is straight ahead of this one" \
                if o.get("reaches_outside") is False else ""
            lines.append(f"  {o['id']}: {o['shape']} opening, {size}, at ({o['centroid_mm'][0]:.0f}, "
                         f"{o['centroid_mm'][1]:.0f}, {o['centroid_mm'][2]:.0f}) mm; guessed "
                         f"{o['role']}{shut}")
    elif facts.get("flow") == "external":
        lines.append("The measuring step reads this as a body in a flow, so no stickers are drawn.")
    else:
        lines.append("The measuring step found no openings.")
    if facts.get("flow") == "external":
        from meshpipeline.contracts.geometry_fields import axis_from_reading
        shaped, reading = axis_from_reading(facts.get("flow_axis_reading"))
        if shaped:
            lines.append(f"Measuring step's reading of the flow direction: along {shaped[1]} ({reading.get('reason')}); "
                         "the sign is yours to decide from how the part faces.")
        elif facts.get("flow_axis_guess"):
            lines.append(f"Measuring step's guess for the flow direction: along {facts['flow_axis_guess']} "
                         "(its longest horizontal side); the sign is yours to decide from how the part faces.")
    lines.append("Axis marker in every picture: red +X, green +Y, blue +Z.")
    lines.append("Pictures, in order: " + "; ".join(
        f"{s.name} (stickers facing the camera: {', '.join(map(str, s.facing)) or 'none'})"
        + (f", camera looks along {camera_words(s.direction)}" if getattr(s, "direction", None) else "")
        for s in shots))
    return "\n".join(lines)


_AXES = ("+x", "-x", "+y", "-y", "+z", "-z")


def _flow_from_nose(answer: dict, shots=()) -> dict:
    """The fluid travels away from the nose: a nose at the -X end means flow along +x. The model
    finds a nose far more reliably than it reads an axis marker, so the surest answer is "in the top
    picture the nose is on the left": the camera of that picture says what "left" is in the part's
    axes. That settles nose_axis and flow_axis; the model's own nose_axis is the fallback."""
    from meshpipeline.render.scout_snapshots import screen_axes, signed_axis

    view = str(answer.get("nose_view") or "").lower()
    side = str(answer.get("nose_side") or "").lower()
    shot = next((s for s in shots if s.name == view), None)
    if shot is not None and side in ("left", "right", "top", "bottom") and getattr(shot, "up", None):
        right, up = screen_axes(shot.direction, shot.up)
        v = {"right": right, "left": tuple(-c for c in right), "top": up, "bottom": tuple(-c for c in up)}[side]
        answer["nose_axis"] = signed_axis(v)
        answer["nose_from"] = f"{side} of the {view} picture"
    nose = str(answer.get("nose_axis") or "").lower()
    said = str(answer.get("flow_axis") or "").lower()
    if said in _AXES:
        answer["flow_from"] = "the user's words"       # the user's word decides; the nose only fills a silence
    elif nose in _AXES:
        answer["flow_axis"] = ("-" if nose[0] == "+" else "+") + nose[1]
        answer["flow_from"] = "the nose"
    return answer


# ----------------------------------------------------------------------- which way is up ----
#: THE ONE QUESTION the model is asked about which way is up, over one picture: the part six
#: times, each panel turned so a different axis points up, the way the console's Up control turns
#: the camera (render/scout_snapshots.render_upright_sheet). Asked only of a body in a flow, and
#: only for things with an obvious top: asked of a wing on its own or a nacelle, the model picked
#: a panel with 0.9 confidence anyway.
UP_PANELS = ("A", "B", "C", "D", "E", "F")
UP_TOOL = {
    "type": "function",
    "function": {
        "name": "pick_upright",
        "description": "Say which panel shows the part the right way up, or none.",
        "parameters": {
            "type": "object",
            "properties": {
                "panel": {"type": "string", "enum": [*UP_PANELS, "none"],
                          "description": "The panel that shows the part the right way up; none when it has no "
                                         "right way up or you cannot tell."},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "why": {"type": "string", "description": "One plain sentence: what shows it."},
            },
            "required": ["panel", "confidence"],
        },
    },
}

_UP_SYSTEM = (
    "The picture shows one CAD part six times, in panels A to F, each turned a different way up. "
    "Only if the part is a thing with an obvious top and bottom - a car, truck, bus, train, motorbike, "
    "a whole aircraft with its fuselage, a ship, a building or a group of buildings - say which panel "
    "shows it the right way up: its top (roof, canopy, tail fin, deck) towards the top of the panel, "
    "and what it rests on (wheels, mounting struts or stilts, landing gear, a base) at the bottom. For "
    "anything else - a wing on its own, a nacelle or pod, a pipe or fitting, a duct, a rotor or "
    "propeller, a plain block, a teardrop, a nose cone - answer none: it has no right way up. If you "
    "cannot tell, answer none. Answer by calling pick_upright."
)


def _up_words(part: str, purpose_text: str) -> str:
    """What the model is told beside the six-way picture: what the part was named from its other
    pictures, and what the user said. Asked cold, the model called the SAE car body "a CAD part"
    and would not place it; told it is a car body, it picked the right panel."""
    lines = []
    if part:
        lines.append(f"The part was named from its other pictures: {part.strip()[:80]}.")
    if purpose_text:
        lines.append(f"The user said: {purpose_text.strip()[:600]}")
    lines.append("Which panel shows it the right way up?")
    return "\n".join(lines)


def _upright_answer(answer: dict, order) -> dict:
    """The model's panel as an up axis - {up_axis, up_confidence, up_from} - or {} for none."""
    from meshpipeline.contracts.geometry_fields import UP_AXES

    panel = str(answer.get("panel") or "").strip().upper()
    if panel not in UP_PANELS or UP_PANELS.index(panel) >= len(order):
        return {}
    axis = str(order[UP_PANELS.index(panel)])
    if axis not in UP_AXES:
        return {}
    try:
        conf = max(0.0, min(1.0, float(answer.get("confidence") or 0.0)))
    except (TypeError, ValueError):
        conf = 0.0
    return {"up_axis": axis, "up_confidence": round(conf, 2), "up_panel": panel,
            "up_from": f"in the pictures it looks the right way up with {axis} up"}


def _up_with_vision(sheet: Path, order, *, part: str, purpose_text: str, session_id: str,
                    owner_id: str) -> dict:
    """The model's reading of which way is up from the six-way picture - {up_axis, up_confidence,
    up_from}, {} when it says the part has none, or {error} - never raised: the shape's reading
    and the file as drawn are always there underneath."""
    from meshpipeline.settings.geometry_check import GEOMETRY_CHECK_VISION_TIMEOUT_S

    async def _ask():
        from meshpipeline.contracts import model_inference as llm_router

        content = [{"type": "text", "text": _up_words(part, purpose_text)}, _image_part(sheet)]
        messages = [{"role": "system", "content": _UP_SYSTEM}, {"role": "user", "content": content}]
        result = await llm_router.call_reviewer_with_tools(messages, [UP_TOOL], job_id=session_id,
                                                           user_id=owner_id)
        for call in result.tool_calls:
            if call.name == "pick_upright":
                return _upright_answer(json.loads(call.arguments), order)
        return {"error": "the model answered without picking a panel"}

    try:
        answer = asyncio.run(asyncio.wait_for(_ask(), timeout=GEOMETRY_CHECK_VISION_TIMEOUT_S))
    except Exception as exc:  # noqa: BLE001 - provider weather; the shape still says what it can
        logger.warning("geometry check: which way is up unavailable from the pictures (%s: %s)",
                       type(exc).__name__, str(exc)[:200])
        _note_vision_timeout(exc, "the up axis was not read from the pictures")
        return {"error": f"{type(exc).__name__}"}
    return answer if isinstance(answer, dict) else {"error": "malformed answer"}


def _upright_by_pictures(stored: dict, tmp, *, part: str, purpose_text: str, session_id: str,
                         owner_id: str) -> dict:
    """Bring the scout's six-way picture back and ask it; {} when the scout drew none."""
    from meshpipeline.contracts.object_storage import get_object_store

    sheet = stored.get("upright_sheet") or {}
    if not sheet.get("object_key"):
        return {}
    dest = Path(tmp) / "upright.png"
    try:
        get_object_store().download_file(object_key=sheet["object_key"], destination=dest)
    except Exception as exc:  # noqa: BLE001 - one picture fewer, never a failed naming
        logger.warning("geometry naming: the six-way picture is unavailable (%s)", exc)
        return {}
    return _up_with_vision(dest, sheet.get("order") or [], part=part, purpose_text=purpose_text,
                           session_id=session_id, owner_id=owner_id)


#: How sure a reading must be to turn a part. The shape's are 0.75 (a scene) and 0.8 (feet). The
#: model, asked about a body the shape says nothing about, must be surer: it names a panel with
#: confidence where a person would hesitate.
CODE_TURNS_AT, MODEL_TURNS_AT = 0.6, 0.8


def decide_up(flow: str, code: dict | None, vision: dict | None) -> dict:
    """WHICH WAY IS UP, decided by the code from both readings: the shape's (cad/up_axis) and the
    pictures' (_up_with_vision). They agree: that, surer. The shape found feet or a scene: that -
    a measured contact outranks a picture read (the shape's reading was never wrong on 89 corpus
    parts turned all six ways; the model took the Ahmed body's stilts for a roof rack). The shape is
    silent and the model is sure: the model. Anything else: +z, the file as drawn - never a guess.
    A part the fluid flows through keeps +z: which way is up changes nothing about its mesh."""
    from meshpipeline.contracts.geometry_fields import DEFAULT_UP, UP_AXES

    def said(axis, conf, words):
        return {"up_axis": axis, "up_axis_confidence": round(float(conf), 2), "up_axis_from": words}

    if flow != "external":
        return said(DEFAULT_UP, 0.0, "as drawn: the fluid flows through the part")
    code, vision = code or {}, vision or {}
    c_axis = code.get("axis") if code.get("axis") in UP_AXES else None
    v_axis = vision.get("up_axis") if vision.get("up_axis") in UP_AXES else None
    try:
        c_conf = float(code.get("confidence") or 0.0)
        v_conf = float(vision.get("up_confidence") or 0.0)
    except (TypeError, ValueError):
        c_conf = v_conf = 0.0
    shape = str(code.get("reason") or "")
    if c_axis and v_axis == c_axis:
        return said(c_axis, 1.0 - (1.0 - c_conf) * (1.0 - v_conf), f"{shape}, and the pictures agree")
    if c_axis and c_conf >= CODE_TURNS_AT:
        if v_axis:
            return said(c_axis, 0.75 * c_conf, f"{shape} (in the pictures it looked {v_axis} up)")
        return said(c_axis, c_conf, shape)
    if v_axis and v_conf >= MODEL_TURNS_AT:
        return said(v_axis, v_conf, str(vision.get("up_from") or f"it looks the right way up with {v_axis} up"))
    return said(DEFAULT_UP, 0.0, "as drawn: nothing says otherwise")


def _name_with_vision(facts: dict, shots, *, purpose_text: str, session_id: str, owner_id: str) -> dict:
    """The vision model's naming, or an empty dict with a note when it could not be had. The
    check never fails on this step: the code's own names are always there underneath."""
    from meshpipeline.settings.geometry_check import GEOMETRY_CHECK_VISION_TIMEOUT_S

    async def _ask():
        # the neutral contract the agents call through; the runtime injects the real router
        from meshpipeline.contracts import model_inference as llm_router

        content = [{"type": "text", "text": _facts_text(facts, shots, purpose_text)}]
        content += [_image_part(s.path) for s in shots]
        messages = [{"role": "system", "content": _SYSTEM}, {"role": "user", "content": content}]
        result = await llm_router.call_reviewer_with_tools(messages, [NAME_TOOL], job_id=session_id,
                                                           user_id=owner_id)
        for call in result.tool_calls:
            if call.name == "name_geometry":
                return _flow_from_nose(json.loads(call.arguments), shots)
        return {"error": "the model answered without naming the stickers"}

    try:
        answer = asyncio.run(asyncio.wait_for(_ask(), timeout=GEOMETRY_CHECK_VISION_TIMEOUT_S))
    except Exception as exc:  # noqa: BLE001 - provider weather; the check still ships
        logger.warning("geometry check: vision naming unavailable (%s: %s)", type(exc).__name__, str(exc)[:200])
        _note_vision_timeout(exc, "the openings were not named from the pictures")
        return {"error": f"{type(exc).__name__}"}
    return answer if isinstance(answer, dict) else {"error": "malformed answer"}


def _note_vision_timeout(exc: BaseException, what: str) -> None:
    if isinstance(exc, TimeoutError):
        from meshpipeline.engines.determinism import note_time_limit
        from meshpipeline.settings.geometry_check import GEOMETRY_CHECK_VISION_TIMEOUT_S
        note_time_limit("geometry_check.vision", f"{what}: the model ran past its time limit",
                        budget_s=float(GEOMETRY_CHECK_VISION_TIMEOUT_S))


def _proposal(facts: dict, vision: dict | None) -> dict:
    """What the user is shown: the code's positions and sizes, the model's names and roles where
    it gave them for a sticker that exists, and the kind and flow from whichever is surer. With
    no vision answer yet (the scout alone) the names are the code's and nothing says otherwise."""
    if _is_thermal(facts):
        return _thermal_proposal(facts, vision)
    proposal = {
        "part": (vision or {}).get("part") or str(facts.get("part_name") or ""),
        "input_kind": facts["input_kind"], "flow": facts["flow"],
        "openings": [dict(o) for o in facts["openings"]],
        "seed_point_mm": facts.get("seed_point_mm"),
        "size_mm": facts["size_mm"],
        "notes": list(facts.get("notes") or []),
        # why the openings are what they are, when the file itself declares them (declared_openings)
        "openings_reason": str(facts.get("openings_reason") or ""),
        "read_as": facts.get("read_as", "cad"),
        "faces": list(facts.get("faces") or []),      # every flat face measured: what "add an opening" snaps to
        "holes": list(facts.get("holes") or []),      # every hole in the skin: what a click into one snaps to
        "named": vision is not None,
        "vision_available": bool(vision) and "error" not in (vision or {}),
    }
    # THE PART'S INSIDE (INS-1) and the stage's question when "through it" cannot be meshed as
    # proposed (INS-3): asked only if the user says the fluid flows through it
    if isinstance(facts.get("inside"), dict):
        from meshpipeline.application.geometry_confirmation import flow_question
        proposal["inside"] = dict(facts["inside"])
        if isinstance(facts.get("surface"), dict):
            proposal["surface"] = dict(facts["surface"])
        proposal["flow_question"] = flow_question(facts["inside"], proposal["openings"], facts.get("surface"))
    if vision is None:
        return _upright(proposal, facts, None, None)
    if "error" in vision:
        proposal["notes"].append("the picture-naming step was unavailable; names are the measuring step's own")
        return _upright(proposal, facts, None, None)
    # WHAT THE FILE ITSELF DECLARES IS NOT THE PICTURES' TO OVERRULE. A thermal model (ECXML) names
    # its parts and says which one is the air, and which sides of its domain are open, fans or
    # vents: the scout read that as an assembly of regions with its openings. The model, shown a
    # box, called the set-top box "a solid body the fluid flows around" and marked its six open
    # sides "not an opening", and the chat then refused the multi-region mesher the file is for.
    # The model still names the part; the kind, the flow and the declared openings stay the file's.
    declared_kind = facts.get("input_kind") == "solid-assembly"
    by_id = {o["id"]: o for o in proposal["openings"]}
    for named in vision.get("openings") or []:
        o = by_id.get(int(named.get("id", -1)))
        if o is None or o.get("declared_by"):
            continue
        # THE NAME IS HELD WITH THE ROLE, or the card reads "inlet" on a mouth typed `opening`.
        # Functionally the role is what travels - `plan.ports_from` keys off it and would carry no
        # port pair either way - but a mouth called inlet that is not one is the card contradicting
        # itself again, which is the defect this whole guard exists to stop.
        if named.get("name") and not o.get("severed_from_pair"):
            o["name"] = str(named["name"]).strip()[:40]
        # A RAY OUTRANKS A RENDER ON THE ONE QUESTION A RENDER CANNOT ANSWER. `vet_by_reach`
        # has already taken the port role off a mouth measured with the part itself in front of
        # it; without this the model hands it straight back, which is what the card did on
        # session dff9eb3b - `outlet_2` at 0.98 on the mouth the same card measured blind and
        # scored 0.5. Only a mouth the measurement demoted is protected: where the vetting left
        # the role alone there is nothing here to undo.
        held = o.get("reaches_outside") is False and o.get("role") == "not_an_opening"
        # ...AND A CONNECTIVITY READING OUTRANKS A RENDER FOR THE SAME REASON. No picture of a
        # bonded plate shows that two of its mouths open into coolant spaces 0.580 mm apart with no
        # face joining them; the split measured it (`fluid_volume_check._unname_a_severed_pair`,
        # which unnames the pair and marks it). Measured on session d2aa5820: without this the
        # scout demoted all three mouths and said so in the notes, and the card still offered
        # `inlet` and `outlet` at 0.65 - a pair the engine then refuses to mesh, which is the whole
        # thing that unnaming them exists to prevent.
        held = held or bool(o.get("severed_from_pair"))
        if named.get("role") in ("inlet", "outlet", "not_an_opening") and not held:
            o["role"] = named["role"]
        said = round(float(named.get("confidence", o.get("confidence", 0.5))), 2)
        o["confidence"] = min(said, BLIND_MOUTH_CONFIDENCE) if held else said
    try:
        # how long a real one is, by the model's knowledge of what it is: what the stage checks
        # the unit against (unit_suggestion), never a size applied to anything
        real = float(vision.get("real_length_m") or 0.0)
        if real > 0:
            proposal["real_length_m"] = round(real, 6)
    except (TypeError, ValueError):
        pass
    model_conf = float(vision.get("confidence", 0.0) or 0.0)
    scout_conf = float(facts.get("confidence", {}).get("input_kind", 0.0))
    on_offer = _kinds_on_offer(facts, proposal, vision)
    # MEASURED COOLANT IS NOT A CONFIDENCE, and it was losing to one. `_kinds_on_offer` already
    # holds the principle - "COOLANT ACTUALLY FOUND INSIDE THE PART OUTRANKS THE FLOW THE
    # MEASURING STEP GUESSED ... a split that closed the space off and measured a volume is far
    # better evidence than a guess made off flat faces" - but it only decides what MAY be named.
    # The comparison above decides whether the naming is consulted at all, and the scout's number
    # there is its own flat-face reading: scout.py sets 0.7 for a body it calls box_like, before
    # any split has run.
    #
    # MEASURED END TO END on the first customer assembly, 2026-10-29
    # (ColdPlateAssembly_CLEAN.step, 6 solids, 177.5 x 41.84 x 101.0 mm):
    #
    #     split      found 52,144.56 mm3 of coolant, 3 openings, 379.5 s
    #     scout      body_kind single_solid, solid-body, external, confidence 0.70 (box_like)
    #     naming     "cold plate with internal coolant passages", solid-assembly, internal, 0.62
    #     proposal   solid-body, external
    #
    # 0.62 against 0.70, so the block was skipped and the kind AND the flow were both the
    # flat-face guess - on a part whose coolant had just been cut out and measured. `patches_from`
    # then returns no openings for external flow, and the intake correctly refuses a conjugate
    # case on a geometry with no coolant in it.
    #
    # solid-assembly is on offer ONLY when the split found coolant and there are two or more
    # mouths (MIN_ASSEMBLY_OPENINGS), so naming it is already evidence-gated; this says that where
    # that evidence exists it is not then overruled by a guess made before it was gathered. Every
    # other kind still has to clear the scout's confidence, and a kind the user declared is
    # untouched either way.
    coolant_found = bool((facts.get("fluid_volume") or {}).get("found"))
    measured = (coolant_found and vision.get("input_kind") == "solid-assembly"
                and "solid-assembly" in on_offer)
    if not declared_kind and (model_conf >= scout_conf or measured):
        if vision.get("input_kind") in on_offer:
            proposal["input_kind"] = vision["input_kind"]
        if vision.get("flow") in ("internal", "external"):
            proposal["flow"] = vision["flow"]
    if vision.get("notes") and not declared_kind:
        proposal["notes"].append(str(vision["notes"])[:300])
    return _upright(proposal, facts, vision, vision.get("flow_axis"))


#: How many passage mouths the measuring step has to have found before a part may be read as a
#: cooled solid. One is a bore or a bolt hole; coolant needs a way in and a way out.
MIN_ASSEMBLY_OPENINGS = 2
#: How many closed solids a file has to hold before it may be read as an assembly of solid parts
#: on the file's own evidence, with nothing measured yet. `solid-assembly` is "an assembly of solid
#: parts, each its own region" (contracts/geometry_fields), so two is the whole of the claim.
MIN_ASSEMBLY_SOLIDS = 2
#: The kinds the pictures may name on their own. solid-assembly is NOT among them by default: a
#: cold plate and a car body are both closed solids in a picture, and a car read as a cold plate
#: would be sent to a mesher that waits for a coolant inlet it will never have. The measuring
#: step having found two or more openings is the evidence that there are passages at all.
_PICTURED_KINDS = ("body-surface", "fluid-domain", "solid-body")


def _kinds_on_offer(facts: dict, proposal: dict, vision: dict | None = None) -> tuple[str, ...]:
    """Which input kinds the picture-naming step is allowed to settle for this part.

    COOLANT ACTUALLY FOUND INSIDE THE PART OUTRANKS THE FLOW THE MEASURING STEP GUESSED. Refusing
    on an external guess alone withheld the right kind from a third of the parts whose coolant
    does extract: the branching plate and the 200-channel embedded-silicon array both read as
    external flow and both give up their coolant cleanly, so the stage could not propose what they
    plainly are and the user had to pick it by hand. A split that closed the space off and
    measured a volume is far better evidence than a guess made off flat faces.

    AND A PART NOBODY HAS MEASURED YET HAS NOT BEEN FOUND TO HAVE NO MOUTHS (_unmeasured_assembly).
    """
    if _unmeasured_assembly(facts, vision):
        return (*_PICTURED_KINDS, "solid-assembly")
    openings = len(proposal.get("openings") or [])
    if openings < MIN_ASSEMBLY_OPENINGS:
        return _PICTURED_KINDS
    found = bool((facts.get("fluid_volume") or {}).get("found"))
    if found or str(facts.get("flow") or "") != "external":
        return (*_PICTURED_KINDS, "solid-assembly")
    return _PICTURED_KINDS


def _unmeasured_assembly(facts: dict, vision: dict | None) -> bool:
    """Whether a part the scout has NOT measured yet may be read as an assembly of solid parts.

    A PREVIEW HAS NO MOUTHS BECAUSE NONE HAVE BEEN LOOKED FOR, and the gate above read that as
    "fewer than two were found". It is the same conflation `cad/fluid_volume_check.fold` had to
    undo for a split that ran out of time - "one of those two is the geometry's answer and the
    other is ours; they are not the same sentence and must not read as one".

    MEASURED END TO END on ColdPlateAssembly_CLEAN.step, session 7831769b, 2026-11-14 17:56. The
    naming spent its whole wait on the scout (_wait_for_scout), gave up and named the PREVIEW,
    whose facts carry `openings: []` and `confidence {"input_kind": 0.0}` by construction
    (preview_facts). The model had the part right - `solid-assembly`, `internal`, 0.72, "this is a
    solid assembly rather than an external-flow body" - and `solid-assembly` was not on offer, so
    its KIND was dropped and its FLOW kept, and the card served was:

        input_kind  solid-body        the preview's placeholder
        flow        internal          the model's reading
        openings    none

    `solid-body` is "a solid body the fluid flows around", so that card contradicts itself - and
    `conjugate_heat_transfer + solid-body` admits no multi-region engine at all (cfmesh_conjugate
    declares one capability and it is `solid-assembly`), so confirming what was shown ends the
    case. The full reading never landed for that session, so nothing replaced it: `merged_onto_full`
    is what made the companion session 3b3027a5 right, four hours later, on the same file.

    WHAT A PREVIEW DOES KNOW IS WHAT THE FILE HOLDS. The reading step counts the solids before
    anything is measured and `preview_facts` carries the count, and `solid-assembly` is defined as
    "an assembly of solid parts, each its own region": a file of two or more closed solids is one.

    THE GUARD THAT STAYS IS THE MODEL'S OWN READING OF THE FLOW. `_PICTURED_KINDS` leaves
    solid-assembly out because "a car read as a cold plate would be sent to a mesher that waits
    for a coolant inlet it will never have", and on a preview the measured mouths that normally
    answer that are not there. What is left is that a car is a body the fluid flows AROUND and the
    model says so: the prompt tells it in as many words that "a car body, a wing or a hull is
    solid-body however many bolt holes it has". So a multi-solid file may be read as an assembly
    only while the pictures say the fluid runs THROUGH the part - and only until the full reading
    lands, which re-makes the proposal from what was actually measured.
    """
    if not facts.get("preview") or not isinstance(vision, dict) or "error" in vision:
        return False
    return (int(facts.get("solids") or 0) >= MIN_ASSEMBLY_SOLIDS
            and vision.get("flow") == "internal")


def _upright(proposal: dict, facts: dict, vision: dict | None, flow_axis) -> dict:
    """The proposal with which way is up decided (decide_up), and the external-flow facts read
    across it: the flow's direction - the user's words, else the shape's own reading or the nose
    the pictures show (weigh_flow_axis), else the longest horizontal side - and the ground only
    where the measuring step looked for it. A part drawn another way up says so in the notes, and
    a body in a flow says where its direction came from and how sure that is."""
    from meshpipeline.contracts.geometry_fields import DEFAULT_UP, external_defaults

    up = decide_up(proposal["flow"], facts.get("up_evidence"), vision)
    proposal.update(up)
    flow_axis, overruled = weigh_flow_axis(facts, vision, flow_axis, up["up_axis"])
    proposal.update(external_defaults(facts, flow_axis, up["up_axis"]))
    from_nose = proposal.get("flow_axis_guessed") is False and (vision or {}).get("flow_from") != "the user's words"
    if from_nose:
        proposal.update(nose_sureness(facts, proposal["flow_axis"], up["up_axis"]))
    if overruled:
        proposal["flow_axis_guessed"] = True
    if up["up_axis"] != DEFAULT_UP:
        proposal["notes"].append(f"Up is {up['up_axis'].upper()}: {up['up_axis_from']}.")
    if proposal["flow"] == "external" and (proposal.get("flow_axis_guessed") or from_nose):
        proposal["notes"].append(direction_note(proposal, overruled))
    if facts.get("unit_assumed"):
        # A FILE THAT STATES NO UNIT gets a proposed one, read from what the part is (its shape
        # and flow, and the naming's estimate once there is one) - shown with how sure it is and
        # the other reading, for the user to confirm. Never applied: the sizes stay as measured.
        inferred = unit_inference(proposal, facts)
        if inferred is not None:
            proposal["unit_inference"] = inferred
    return proposal


#: How sure a nose read off the pictures is as the flow direction on its own.
NOSE_CONFIDENCE = 0.6


def nose_sureness(facts: dict, axis: str, up_axis: str) -> dict:
    """Where a direction from the pictures' nose came from and how sure it is: surer when the
    shape's own reading runs along the same axis (the nose then only gives the sign)."""
    from meshpipeline.contracts.geometry_fields import axis_from_reading

    shaped, reading = axis_from_reading(facts.get("flow_axis_reading"), up_axis)
    if shaped and shaped[1] == axis[1]:
        sure = max(NOSE_CONFIDENCE, float(reading.get("confidence") or 0.0))
        return {"flow_axis_confidence": round(sure, 2),
                "flow_axis_from": f"the nose in the pictures, along the shape's own axis ({reading.get('reason')})"}
    return {"flow_axis_confidence": NOSE_CONFIDENCE, "flow_axis_from": "the nose in the pictures"}


#: How sure the shape's reading of the flow direction must be to stand against the nose the
#: pictures show (a rotor's axis, a body of revolution's, a mirror plane are; a cut face, a
#: straight bar's span and the longest side are not - there the nose speaks).
SHAPE_OUTRANKS_NOSE = 0.7
#: Below this, the direction is said to be a guess the user should check on the picture.
DIRECTION_SURE = 0.6


def weigh_flow_axis(facts: dict, vision: dict | None, flow_axis, up_axis: str) -> tuple[str | None, str]:
    """THE FLOW DIRECTION, weighed: the user's own words decide. A nose read off the pictures
    gives the sign along the shape's axis, but where the shape is sure of another axis - blades
    round a hub turn the flow along their axis, whichever end the model took for a nose - the
    shape's axis stands. Returns the axis to propose (None: the shape's or the longest side's) and
    what was overruled, if anything."""
    from meshpipeline.contracts.geometry_fields import AXES, axis_from_reading

    if flow_axis not in AXES or (vision or {}).get("flow_from") == "the user's words":
        return flow_axis, ""
    shaped, reading = axis_from_reading(facts.get("flow_axis_reading"), up_axis)
    if shaped and float(reading.get("confidence") or 0.0) >= SHAPE_OUTRANKS_NOSE and shaped[1] != flow_axis[1]:
        return None, f"the pictures' nose said {flow_axis}"
    return flow_axis, ""


def direction_note(proposal: dict, overruled: str = "") -> str:
    """The flow direction as the user reads it on the form: where it came from and how sure."""
    axis = proposal.get("flow_axis")
    why = str(proposal.get("flow_axis_from") or "")
    sure = float(proposal.get("flow_axis_confidence") or 0.0)
    words = f"The flow is proposed along {axis}: {why}"
    if overruled:
        words += f" ({overruled}; the shape's axis is surer)"
    return words + (". Please confirm it on the picture." if sure < DIRECTION_SURE else ".")



def unit_inference(proposal: dict, facts: dict | None = None, words: str = "") -> dict | None:
    """The unit a file that states none most likely is in (contracts/unit_plausibility.infer_unit),
    as a dict, or None when the part has no measured size. What the part is comes, best first,
    from the naming model's estimate of a real one's length, then the words for it (its name, the
    user's own words), then the measured shape and the flow. The file's numbers are read back
    through the scale the proposal was measured under."""
    from meshpipeline.contracts.geometry_units import LengthUnit
    from meshpipeline.contracts.unit_plausibility import (
        FORMAT_UNIT,
        expected_from_estimate,
        expected_from_words,
        infer_unit,
        shape_kind,
    )

    size, scale = proposal.get("size_mm"), proposal.get("scale_to_m") or (facts or {}).get("scale_to_m")
    try:
        if not size or len(size) != 3:
            return None
        longest_file = max(float(v) for v in size) * 0.001 / float(scale or 0.001)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    part = str(proposal.get("part") or "")
    expected = (expected_from_estimate(part, proposal.get("real_length_m"))
                or expected_from_words(f"{part}\n{words or ''}"))
    # an FEA part (its measurement is in the facts) has no flow: it reads as a part, never as "a
    # body in an external flow"
    flow = "" if (facts or {}).get("fea_measure") else str(proposal.get("flow") or "")
    shape = shape_kind(flow, size, grounded=bool(proposal.get("grounded")), up_axis=proposal.get("up_axis"))
    fmt = str((facts or {}).get("source_format") or "").lower().lstrip(".")
    try:
        stated = LengthUnit((facts or {}).get("unit_stated_mostly") or "")
    except ValueError:
        stated = None
    inferred = infer_unit(longest_file, expected=expected, shape=shape, format_unit=FORMAT_UNIT.get(fmt),
                          stated=stated)
    return inferred.as_dict() if inferred is not None else None


def is_fea_purpose(purpose_text: str) -> bool:
    """Whether the user's words send the part down the FEA path (the progress line's words follow)."""
    return _is_fea(purpose_text)


def _is_fea(purpose_text: str) -> bool:
    """Whether the user's words send the part down the FEA path (application/purpose_map). The
    latest answer speaks first when it settles the purpose alone - it may be the answer to the
    purpose question - else everything said, read together, as the stage reads it."""
    from meshpipeline.application.purpose_map import ROUTE_FEA, read_purpose

    lines = [ln for ln in str(purpose_text or "").splitlines() if ln.strip()]
    last = read_purpose(lines[-1]) if lines else None
    reading = last if last is not None and last.settled else read_purpose(purpose_text)
    return reading.route == ROUTE_FEA


def _is_thermal(facts: dict | None) -> bool:
    from meshpipeline.contracts.intake_formats import THERMAL_CHECK

    return (facts or {}).get("check_mode") == THERMAL_CHECK


def _thermal_proposal(facts: dict, vision: dict | None) -> dict:
    """A thermal model's proposal: the file's title, an assembly of regions, no openings, and
    the file's own up (+z, which every thermal tool takes) - what the form shows until the
    thermal panel replaces it. Nothing in it is a guess for the user to correct."""
    from meshpipeline.contracts.geometry_fields import DEFAULT_UP, external_defaults
    from meshpipeline.contracts.intake_formats import THERMAL_CHECK

    proposal = {
        "part": str(facts.get("title") or ""), "input_kind": "solid-assembly", "flow": "internal",
        "openings": [], "seed_point_mm": None, "size_mm": facts["size_mm"],
        "notes": list(facts.get("notes") or []), "openings_reason": "",
        "read_as": facts.get("read_as", "thermal model"), "faces": [], "holes": [],
        "named": vision is not None, "vision_available": False, "check_mode": THERMAL_CHECK,
        "up_axis": DEFAULT_UP, "up_axis_confidence": 1.0, "up_axis_from": "as the file draws it",
    }
    proposal.update(external_defaults(facts, None, DEFAULT_UP))
    return proposal


# kept for callers and tests that knew the check by its first name
_merge = _proposal


def stored_up_axis(session_id: str, *, confirmed: bool = True) -> str | None:
    """Which way is up for a session's part, for the views that draw it: what the user confirmed
    on the geometry check, else what the check proposed (only that, with `confirmed=False`); None
    when neither says. Display only - it turns the camera, never the file or the mesh."""
    from meshpipeline.contracts.geometry_fields import UP_AXES
    from meshpipeline.contracts.object_storage import ObjectNotFound, get_object_store

    store = get_object_store()
    for name in ("confirmed.json", "scout.json") if confirmed else ("scout.json",):
        try:
            stored = json.loads(store.get_bytes(object_key=check_object_key(session_id, name)))
        except ObjectNotFound:
            continue
        if not isinstance(stored, dict):
            continue
        axis = stored.get("up_axis") if name == "confirmed.json" else (stored.get("proposal") or {}).get("up_axis")
        if axis in UP_AXES:
            return str(axis)
    return None


def unit_suggestion(proposal: dict, interpretation: dict | None, words: str = "") -> dict | None:
    """The other unit to show beside the part's size on the stage, or None when the part is
    believable in the unit in effect - or the user has already named the unit, which settles it.

    The part's longest side in the file's own numbers comes from the proposal's size, read back
    through the scale it was measured under. What the part is comes, best first, from the naming
    model's estimate of how long a real one is, else from the words for it (the model's name for
    the part, the user's own words). A declared unit is only doubted on those words or on a wild
    size; a unit nothing declared (a triangle file) is only a reading, and yields to either."""
    from meshpipeline.contracts.geometry_units import LengthUnit
    from meshpipeline.contracts.unit_plausibility import (
        EXTERNAL_BODY,
        expected_from_estimate,
        expected_from_words,
        shape_kind,
        suggest,
    )

    if interpretation and str(interpretation.get("basis")) == "user_confirmed":
        return None
    size, scale = proposal.get("size_mm"), proposal.get("scale_to_m")
    try:
        if not size or len(size) != 3 or not scale:
            return None
        longest_file = max(float(v) for v in size) * 0.001 / float(scale)
        in_effect = LengthUnit(str(interpretation["unit"])) if interpretation else LengthUnit.millimetre
    except (TypeError, ValueError, KeyError):
        return None
    part = str(proposal.get("part") or "")
    expected = (expected_from_estimate(part, proposal.get("real_length_m"))
                or expected_from_words(f"{part}\n{words or ''}"))
    if expected is None and interpretation is None:
        # nothing names the part and the file states no unit: what its SHAPE and FLOW say it is
        # (a car-like body on the ground, a flat wing-like body, a passage) - a 4.7-unit car is
        # 4.7 m, not 4.7 mm. A declared unit is not doubted on the shape alone.
        shape = shape_kind(str(proposal.get("flow") or ""), size,
                           grounded=bool(proposal.get("grounded")), up_axis=proposal.get("up_axis"))
        expected = shape if shape is not EXTERNAL_BODY else None
    s = suggest(longest_file, in_effect, declared=interpretation is not None, expected=expected)
    return s.as_dict() if s is not None else None
