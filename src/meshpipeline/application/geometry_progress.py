# Responsibility: Say, step by step and in plain words, how far the geometry check has got - the
# worker records each step as it starts, and the API turns that record into the live line the
# chat shows: the step now running, the steps done with their times, a "still working" note once a
# step runs long for the size of the file, and a plain message with the way on when it fails.
# Boundaries: the worker half writes one small JSON object beside the check and never raises; the
# view is pure. Neither decides the check's outcome: the stored check and its time box
# (application/geometry_check) do that, and this only reports it.
from __future__ import annotations

import contextvars
import json
import logging
import tempfile
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

#: The steps, in order. The scout runs the first five the moment the upload lands; the naming
#: runs once the user has said what the part is.
QUEUED, READING, MEASURING, OPENINGS, PICTURES, NAMING = (
    "queued", "reading", "measuring", "openings", "pictures", "naming")
SCOUT_STEPS = (QUEUED, READING, MEASURING, OPENINGS, PICTURES)
#: What each step is called while it runs, and once it is done. A thermal model (an ECXML upload)
#: is read from its own file: no openings are searched for, and its "naming" sets up its panel.
_WORDS = {
    QUEUED: ("Starting…", "Queued"),
    READING: ("Reading your CAD…", "Read your CAD"),
    MEASURING: ("Measuring the shape…", "Measured the shape"),
    OPENINGS: ("Finding the openings…", "Found the openings"),
    PICTURES: ("Drawing the pictures…", "Drew the pictures"),
    NAMING: ("Naming what it sees…", "Named what it sees"),
}
_THERMAL_WORDS = {
    READING: ("Reading your thermal model…", "Read your thermal model"),
    MEASURING: ("Sizing the grid…", "Sized the grid"),
    PICTURES: ("Drawing the model…", "Drew the model"),
    NAMING: ("Setting up the panel…", "Set up the panel"),
}
#: AN FEA PART (the user's words sent it to stress analysis) has no openings and nothing to name: the
#: step that reads the drawn surface is said as that, and the "naming" is where its walls and hot
#: spots are measured (application/geometry_check._name). Areen's F1 car showed "Found the openings"
#: on its FEA check (21 Oct): no CFD words on the FEA path.
_FEA_WORDS = {
    OPENINGS: ("Reading the surface…", "Read the surface"),
    NAMING: ("Measuring the walls and hot spots…", "Found the walls and hot spots"),
}
#: What a failed step is said as: "Reading your CAD took too long" / "Couldn't finish reading your CAD".
_DOING = {QUEUED: "starting", READING: "reading your CAD", MEASURING: "measuring the shape",
          OPENINGS: "finding the openings", PICTURES: "drawing the pictures", NAMING: "naming what it sees"}
_FEA_DOING = {OPENINGS: "reading the surface", NAMING: "measuring the walls and hot spots"}

#: What the line says while the part is shown but still being measured, and once its full
#: reading did not finish and the quick drawing stands.
#: THE FLOW FORM IS NOT INVITED WHILE THE OPENINGS ARE STILL BEING LOOKED FOR. It used to say
#: "you can check it and press Proceed now", and pressing it declared a part with no openings that
#: the fluid flows around - which the confirm route now refuses (api/v1/geometry.PREVIEW_FIRST).
#: An FEA part keeps the invitation (PREVIEW_NOTE_FEA): its kind and flow are not the form's to
#: say, so there is nothing on that panel the quick drawing cannot answer.
PREVIEW_NOTE = ("Your part is shown beside this chat - turn it and check its size and unit while "
                "its openings and the clean check are found; the form fills in when they land.")
PREVIEW_NOTE_FEA = ("Your part is shown beside this chat - you can check its size and unit and press "
                    "Proceed now; the clean check follows when it is ready.")
KEPT_NOTE = ("The full check did not finish, so the part is shown from a quick drawing - check its size "
             "and unit and press Proceed.")

#: After this long with no worker on the scout, the line says it is waiting to start; after the
#: second, why. Production always has a worker on the queue; a dev stack may not.
WAITING_AFTER_S, WAITING_NOTE_AFTER_S = 10.0, 60.0
#: WHY A STEP HAS NO WORKER YET, in the two cases that are not the same thing. Nothing has taken it
#: up at all - the queue is busy, or a dev stack has no worker on it - OR a worker looked a moment
#: ago and handed its slot back while it waits for the step before it (`looking`,
#: geometry_check._hand_the_naming_back), which is not "no worker is free" and said so: the naming
#: reaches that line only once the scout's full reading is stored, so the next look names it.
NO_WORKER_NOTE = "No worker is free yet. This can take a few minutes when it's busy."
#: IT MAY NOT PROMISE A MOMENT. This note replaces NO_WORKER_NOTE in exactly the case where
#: the queue is saturated, which is when "in a moment" is least true: the gap to the next
#: look was measured at 9.19 s live and 19.08 s on a loaded probe, and once the ETA fires
#: the look still waits for a slot. What is certainly true is the half that matters - the
#: part IS measured, so the way on is open - and that is all it now says.
QUEUED_LOOK_NOTE = "Your part is measured - naming is on the queue and starts when a worker is free."
#: A step past its soft limit gets a "still working" note; past this many soft limits, a note that
#: it is far slower than it should be and when it stops by itself.
VERY_SLOW_FACTOR = 3.0
#: Notes say "big file" from this size up.
BIG_FILE_MB = 20.0
#: THE WORKER'S HEARTBEAT: how often a running step says it is still there, and how long without a
#: word before the step is taken for dead (its worker killed, or its VM gone). Liveness, not a
#: budget: a step that beats is never stopped for taking long (geometry_check.time_boxed).
BEAT_EVERY_S, BEAT_STALE_S = 30.0, 300.0


def progress_key(session_id: str) -> str:
    """Where the record lives: beside the check's scout.json (application/geometry_check)."""
    return f"sessions/{session_id}/geometry_check/progress.json"


# ------------------------------------------------------------------------- the worker half ----
class Tracker:
    """One task's record: which step runs now and when each began. Every write is best effort -
    a store that refuses it costs the user the live line, never the check - and after a few
    refusals it stops trying, so a broken store does not slow the check down."""

    _MAX_FAILURES = 3

    def __init__(self, session_id: str, phase: str):
        self.session_id, self.phase = session_id, phase      # phase: "scout" or "naming"
        self._record: dict = {}
        self._failures = 0
        self._lock = threading.RLock()
        self._stop: threading.Event | None = None
        # the first write of a scout starts the record afresh; every other write keeps the other
        # phase as the store holds it NOW - the scout and the naming run side by side, and a writer
        # that put back its own old copy of the other's part would make a live step look dead
        self._fresh = False

    def begin(self, *, work: dict | None = None, **fields) -> None:
        """The worker picked the task up. A scout starts the whole record again; a naming keeps
        the scout's steps beside its own."""
        with self._lock:
            now = time.time()
            self._record = {self.phase: {"picked_at": now, "steps": {}, "current": None, **fields,
                                         "work": {k: v for k, v in (work or {}).items() if v is not None}}}
            self._fresh = self.phase == "scout"
            self._write()

    def queued_until(self, in_s: float, *, stored: dict | None = None) -> None:
        """THE TASK IS ON THE QUEUE AND NO WORKER HOLDS IT: this attempt looked at what it waits
        for, handed its worker slot back, and asked for itself again `in_s` from now
        (geometry_check._hand_the_naming_back). `looking` is what reads it.

        NOT `begin`, AND NOTHING THAT BEATS. A record with `picked_at` is a worker's, and one with
        `ended_at` reads as a worker that STOPPED - `beating` returns False, which the time box
        turns into "The worker naming your part stopped" with a Try again beside it - so either
        would tell every waiting customer their worker had died, on every attempt, while the task
        was only sitting on the queue. This record says the two things that are true of it and can
        be read as neither: a look happened, and the next one is due.

        `stored` is the record as the same attempt's own read found it. One that already says this
        chain looked within BEAT_EVERY_S stands for this look too and is left alone: a queued
        attempt tells the store it is still looking exactly as often as a running one tells it it
        is still there, whatever the poll interval is, and `looking` reads it against the same
        BEAT_STALE_S.

        MEASURED, because a write per look is what this avoids and it is on the hot path. Against
        the deployment's own MinIO, 60 round trips of a 617-byte progress.json from the api
        container (2026-12-14, with a customer mesh running): GET median 1.074 ms / p95 1.280 ms,
        PUT median 4.366 ms / p95 5.260 ms / one 98.8 ms outlier. A 215.4 s wait is ~108 looks, so
        written every look the marker would cost 108 PUTs - one write every 2 s to ONE object, and
        0.59 s of store time; written at this rate it is 8 PUTs and 43 ms. The looks themselves
        cost 4 GETs each (scout.json twice, naming.json, progress.json - counted, not reckoned),
        432 against the 216 that one in-place wait made of the same 215.4 s: 0.46 s of store time
        against 0.23 s, which is 0.2% of the wait either way."""
        with self._lock:
            now = time.time()
            if beating(stored, now) is True:
                # A WORKER IS ON IT, AND THIS LOOK SAYS NOTHING ABOUT THAT. Two chains over one
                # measurement are allowed (a retry's, beside one still queued - geometry_hold.
                # withdraw_naming: both write the same `ready`), and a queued marker put over a
                # beating worker's record would show the customer a step waiting to start while it
                # was running, until the next beat put it back.
                return
            looked = (stored or {}).get("looked_at") if isinstance(stored, dict) else None
            try:
                if looked is not None and 0.0 <= now - float(looked) < BEAT_EVERY_S:
                    return
            except (TypeError, ValueError):
                pass                      # a stamp that cannot be read stands for nothing: write
            self._record = {self.phase: {"looked_at": now, "due_at": now + float(in_s)}}
            self._write()

    # THE HEARTBEAT. A step on a big file can run for many minutes with nothing new to say; the
    # beat says the worker is still there, so the check is held to its progress, never to a clock
    # (geometry_check.time_boxed). It stops with the task - and when the worker is killed or its VM
    # goes away, with it - and a beat that stops is how a dead check is told from a slow one.
    def start_heartbeat(self, every_s: float | None = None) -> None:
        if self._stop is not None:
            return
        stop = threading.Event()
        self._stop = stop
        period = float(every_s if every_s is not None else BEAT_EVERY_S)
        self.beat()

        def run() -> None:
            while not stop.wait(period):
                self.beat()

        threading.Thread(target=run, name=f"geometry-beat-{self.session_id[:8]}", daemon=True).start()

    def stop_heartbeat(self) -> None:
        if self._stop is not None:
            self._stop.set()
            self._stop = None

    def beat(self) -> None:
        with self._lock:
            part = self._record.get(self.phase)
            if part is None or part.get("ended_at") is not None:
                return
            part["beat_at"] = time.time()
            # the beat is how a live worker is told from a dead one: it is tried whatever earlier
            # writes did, and a store that answers again brings the live line back with it
            self._write(force=True)

    def work(self, **fields) -> None:
        """How big the job is, as soon as it is known: the file's size, the skin's triangles."""
        part = self._record.get(self.phase)
        if part is None:
            return
        part.setdefault("work", {}).update({k: v for k, v in fields.items() if v is not None})

    def step(self, key: str, **work) -> None:
        """A step starts; the one before it ends now."""
        with self._lock:
            part = self._record.get(self.phase)
            if part is None:
                return
            if work:
                self.work(**work)
            now = time.time()
            was = part.get("current")
            if was and was in part["steps"]:
                part["steps"][was].setdefault("end", now)
            part["steps"][key] = {"at": now}
            part["current"] = key
            part["beat_at"] = now
            self._write()

    def finish(self, ok: bool) -> None:
        """The task ended. A failure keeps the step it failed in as `current`."""
        with self._lock:
            part = self._record.get(self.phase)
            if part is None:
                return
            now = time.time()
            part["ended_at"] = now
            part["ok"] = bool(ok)
            was = part.get("current")
            if ok and was and was in part["steps"]:
                part["steps"][was].setdefault("end", now)
            self._write()

    def _write(self, force: bool = False) -> None:
        if self._failures >= self._MAX_FAILURES and not force:
            return
        try:
            from meshpipeline.contracts.object_storage import get_object_store

            if self._fresh:
                record = dict(self._record)
                self._fresh = False
            else:
                stored = read_progress(self.session_id) or {}
                record = {**{k: v for k, v in stored.items() if k != self.phase}, **self._record}
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
                json.dump(record, fh)
                tmp = Path(fh.name)
            try:
                get_object_store().upload_file(local_path=tmp, object_key=progress_key(self.session_id))
            finally:
                tmp.unlink(missing_ok=True)
            self._failures = 0                      # the store answers again: so does the line
        except Exception as exc:  # noqa: BLE001 - the live line is a courtesy; the check goes on
            self._failures += 1
            logger.info("geometry progress: could not record the step (%s) - session=%s",
                        type(exc).__name__, self.session_id)


_ACTIVE: contextvars.ContextVar[Tracker | None] = contextvars.ContextVar("geometry_progress", default=None)


def track(tracker: Tracker | None):
    """Make `tracker` the one `mark` writes to, for the task running in this context."""
    return _ACTIVE.set(tracker)


def untrack(token) -> None:
    _ACTIVE.reset(token)


def mark(key: str, **work) -> None:
    """The step `key` starts, in whichever task is running here; nothing when none is tracked
    (a test, a caller outside the worker)."""
    tracker = _ACTIVE.get()
    if tracker is not None:
        tracker.step(key, **work)


def note_work(**work) -> None:
    tracker = _ACTIVE.get()
    if tracker is not None:
        tracker.work(**work)


def beating(part: dict | None, now: float, *, marker: float | None = None) -> bool | None:
    """Whether a phase's worker is still there: True while its heartbeat is fresh, False once it
    has gone quiet for BEAT_STALE_S (or the task ended without storing its result), None when the
    record cannot say - no record, one from an earlier attempt (`marker`: the pending marker it
    must name), or a worker from before the heartbeat."""
    if not isinstance(part, dict):
        return None
    if marker is not None and not _this_attempt(part, marker):
        return None
    if part.get("ended_at") is not None:
        return False
    beat = part.get("beat_at")
    if beat is None:
        return None
    try:
        return now - float(beat) <= BEAT_STALE_S
    except (TypeError, ValueError):
        return None


def looking(part: dict | None, now: float) -> bool | None:
    """Whether a task that holds NO WORKER is still coming back: True while the look it promised
    is due or no more than BEAT_STALE_S past due, False once nothing came back for it and nothing
    will. None when the record is not a queued attempt's at all - no record, or one a worker picked
    up, which `beating` speaks for. The two are exclusive: exactly one of them answers a record.

    THE HEARTBEAT'S TEST, FOR A TASK IN THE QUEUE INSTEAD OF IN A WORKER. An attempt that hands its
    slot back leaves `looked_at` and `due_at` (`Tracker.queued_until`) and refreshes them as often
    as a running step beats, so a look BEAT_STALE_S past due means the chain is broken and not that
    it is slow: a geometry message is acked on receipt (adapters/pipeline_execution/celery_app.py
    `task_acks_late=False`), so a worker rolled, killed or preempted while the message sat in its
    ETA timer lost it, and nothing redelivers it. Without this the identical loss reads as "no
    record" and waits out the naming's whole hard limit - 3,769 s on the measured 15.9 MB file -
    with no way on, where a worker that died a second after starting gives a Try again in 300 s.

    WHAT BEAT_STALE_S COSTS HERE, said plainly: once the ETA elapses the message is an ordinary
    queued one, so the look it promised cannot happen until a geometry slot frees. A slot held by
    another customer's scout for longer than BEAT_STALE_S therefore reads as a chain that died -
    and a scout body measured 210-220 s on a 15.9 MB file, so two concurrent uploads around 22 MB
    and up can reach it. That reading is wrong but it is not harmful and it does not stick: the
    check keeps the scout's facts, the line it shows is "name the openings yourself and press
    Proceed, or try again" - which is true and is the faster way on while the fleet is saturated -
    the box stores nothing, so the look that eventually lands writes `ready` over it, and a Try
    again pressed meanwhile merely runs a second chain that writes the same `ready`
    (geometry_hold.withdraw_naming). The failure it replaces - 62.8 minutes of blank spinner with
    no way on at all - is neither recoverable nor true."""
    if not isinstance(part, dict) or part.get("picked_at") is not None:
        return None
    due = part.get("due_at")
    if due is None:
        return None
    try:
        return now - float(due) <= BEAT_STALE_S
    except (TypeError, ValueError):
        return None


def naming_attempt(part, requested: dict | None) -> dict | None:
    """THE NAMING RECORD OF THE REQUEST IN HAND, or None: nothing recorded, nothing asked, or a
    record from before the ask - an earlier chain's, which says nothing about this one. A record
    counts as this request's when the attempt that wrote it took the naming up (`picked_at`), or
    last looked for the scout (`looked_at`), no more than 30 s before the marker was stamped: the
    task is published a moment BEFORE the marker (geometry_hold.queue_naming - 29 ms measured on
    session 718c42dc), so an attempt's own stamp can land either side of it.

    ONE FUNCTION, because the time box and the live line must not disagree about whose record they
    are reading: they held the same expression as two copies, and a copy that knew only `picked_at`
    read a queued attempt's record as an earlier chain's and threw away the one field that says the
    naming is still coming (`looking`)."""
    if not isinstance(part, dict) or not requested:
        return None
    try:
        asked = float(requested.get("requested_at") or 0.0)
    except (TypeError, ValueError):
        asked = 0.0
    at = part.get("picked_at")
    if at is None:
        at = part.get("looked_at")
    try:
        return part if float(at or 0.0) >= asked - 30.0 else None
    except (TypeError, ValueError):
        return None


def skin_triangles(skin: Path) -> int | None:
    """A binary STL's triangle count from its size alone (84 bytes, then 50 per triangle)."""
    try:
        return max(0, (Path(skin).stat().st_size - 84) // 50)
    except OSError:
        return None


def read_progress(session_id: str) -> dict | None:
    """The record as it stands; None when there is none or it cannot be read."""
    try:
        from meshpipeline.contracts.object_storage import ObjectNotFound, get_object_store

        try:
            value = json.loads(get_object_store().get_bytes(object_key=progress_key(session_id)))
        except ObjectNotFound:
            return None
        return value if isinstance(value, dict) else None
    except Exception as exc:  # noqa: BLE001 - a line without the steps is still a true line
        logger.info("geometry progress: unreadable (%s) - session=%s", type(exc).__name__, session_id)
        return None


# ------------------------------------------------------------------------------- the view ----
def soft_limit_s(key: str, work: dict | None) -> float:
    """How long a step may take for this much work before the line says it is still working.
    Scaled by what the step reads: the file's size for reading and measuring, the skin's
    triangles for finding the openings and drawing. Generous on purpose - the corpus sweep saw a
    0.2 MB STEP take twelve minutes - so the note means "longer than most", never "stuck"."""
    w = work or {}
    mb = max(0.0, float(w.get("size_bytes") or 0) / 1e6)
    ktris = max(0.0, float(w.get("triangles") or 0) / 1000.0)
    if key == QUEUED:
        return WAITING_NOTE_AFTER_S
    if key == READING:
        return 20.0 + 2.0 * mb
    if key == MEASURING:
        return 30.0 + 4.0 * mb
    if key == OPENINGS:
        return 20.0 + 0.2 * ktris
    if key == PICTURES:
        return 30.0 + 0.1 * ktris
    if key == NAMING:
        return 60.0
    return 60.0


def _words(key: str, thermal: bool, fea: bool = False) -> tuple[str, str]:
    return ((_THERMAL_WORDS.get(key) if thermal else None) or (_FEA_WORDS.get(key) if fea else None)
            or _WORDS[key])


def is_fea(stored: dict | None, requested: dict | None) -> bool:
    """Whether the check is an FEA part's: its measurement is stored, or the words it was named
    with (the request's, else the stored check's) send it to stress analysis."""
    facts = (stored or {}).get("facts")
    if isinstance(facts, dict):
        from meshpipeline.cad.fea_measure import FACT_KEY

        if FACT_KEY in facts:
            return True
    text = str((requested or {}).get("purpose_text") or (stored or {}).get("purpose_text") or "")
    if not text.strip():
        return False
    from meshpipeline.application.geometry_check import is_fea_purpose

    return is_fea_purpose(text)


def _size_words(work: dict) -> str:
    mb = float(work.get("size_bytes") or 0) / 1e6
    if mb <= 0:
        return ""
    return f"{mb:.0f} MB" if mb >= 10 else f"{mb:.1f} MB"


def _slow_note(key: str, work: dict, thermal: bool, fea: bool = False) -> str:
    """What the line adds once a step runs past its soft limit."""
    if fea and key == NAMING:
        return "Still measuring - a part with many faces takes longer"
    if fea and key == OPENINGS:
        return "Still reading - a part with many faces takes longer"
    size = _size_words(work)
    big = float(work.get("size_bytes") or 0) / 1e6 >= BIG_FILE_MB
    if key == READING:
        return (f"Still reading - big file ({size}), this can take a few minutes" if big
                else "Still reading - this file takes longer than most")
    if key == MEASURING:
        if thermal:
            return "Still sizing - a model with many parts takes longer"
        return (f"Still measuring - big file ({size}), this can take a few minutes" if big
                else "Still measuring - a detailed part takes longer")
    if key == OPENINGS:
        return "Still looking - a part with many faces takes longer"
    if key == PICTURES:
        return "Still drawing - a big part takes longer to draw"
    if key == NAMING:
        return "Still naming - the model is slow right now"
    return ""


def _advice(step: str, suffix: str, timed_out: bool, can_retry: bool, fea: bool = False) -> str:
    """What to do about a failed step, in one or two short sentences."""
    s = (suffix or "").lower()
    if step == NAMING and fea:
        return ("The part is drawn: check its size and unit and press Proceed - the walls and hot spots "
                "are measured again when it is meshed" + (", or try again." if can_retry else "."))
    if step == NAMING:
        return ("The picture is ready: name the openings on it yourself and press Proceed"
                + (", or try again." if can_retry else "."))
    if not can_retry:
        return "Carry on in the chat - I'll ask about the part there."
    if s in (".igs", ".iges") and step in (READING, MEASURING):
        return "Try again. IGES files often trip it up - export the part as STEP and upload that instead."
    if timed_out:
        return "Try again. A smaller or simpler file is quicker - or carry on in the chat."
    if s in (".step", ".stp") and step in (READING, MEASURING):
        return "Try again. If it fails again, export a fresh STEP from your CAD tool, or carry on in the chat."
    if s in (".stl", ".obj", ".vtp"):
        return "Try again. If it fails again, check the surface is closed (no holes or gaps), or carry on in the chat."
    return "Try again, or carry on in the chat."


def _plain_reason(reason: str) -> str:
    """The stored reason as a sentence, without the exception's class name in front of it."""
    text = str(reason or "").strip()
    head, sep, rest = text.partition(": ")
    if sep and head.replace("_", "").isalnum() and head[:1].isupper() and " " not in head:
        text = rest.strip()
    text = text[:240].rstrip(" .")
    return f"{text[:1].upper()}{text[1:]}." if text else ""


def _seconds(step: dict | None, now: float) -> float | None:
    if not isinstance(step, dict) or step.get("at") is None:
        return None
    end = step.get("end")
    return max(0.0, float(end if end is not None else now) - float(step["at"]))


def _round(v: float | None) -> float | None:
    return None if v is None else round(v, 1)


def duration_words(seconds: float) -> str:
    """14 s, 2 min 5 s, 12 min."""
    s = max(0, int(round(seconds)))
    if s < 60:
        return f"{s} s"
    m, r = divmod(s, 60)
    return f"{m} min {r} s" if r and m < 10 else f"{m} min"


def progress_view(stored: dict | None, requested: dict | None, progress: dict | None,
                  now: float | None = None, *, scout_limit_s: float, naming_limit_s: float,
                  confirmed: bool = False, fea: bool | None = None) -> dict | None:
    """THE LIVE LINE, as the chat shows it, from the check as reported (through its time box), the
    naming request and the worker's record. Pure. `state` is one of queued, running, waiting (on
    the user's answer), done, failed or unsupported; `live` says whether the mark animates - never
    on a check that waits on the user, is done or failed, so nothing spins forever. Every step
    carries its seconds; `note` is the "still working" line, and a failure carries `message`
    (as `current`), `reason` and `advice`. `scout_limit_s` / `naming_limit_s` are the worker's own
    limits, after which a step stops by itself. A check the user has `confirmed` is done whatever
    the naming did: the user went on without it. `fea` says the part is on the FEA path (its steps
    are said in FEA words); None works it out from the check. None when there is no check, or it
    is off."""
    if not stored:
        return None
    at = time.time() if now is None else now
    status = str(stored.get("status") or "")
    rec = progress if isinstance(progress, dict) else {}
    scout = rec.get("scout") if isinstance(rec.get("scout"), dict) else None
    naming = rec.get("naming") if isinstance(rec.get("naming"), dict) else None
    written_at = float(stored.get("written_at") or 0.0)
    if status == "pending" and scout is not None and not _this_attempt(scout, written_at):
        # a record from an earlier attempt: no worker has picked this one up yet
        scout, naming = None, None
    asked_at = float((requested or {}).get("requested_at") or 0.0)
    naming = naming_attempt(naming, requested)   # None: an earlier chain's record, or none asked
    thermal = stored.get("check_mode") == "thermal" or (scout or {}).get("mode") == "thermal"
    # an FEA part's steps are said in its own words: the route the API settled from the user's
    # words (`fea`), else what the stored check and the naming request say
    fea = not thermal and (fea if fea is not None else is_fea(stored, requested))
    work = dict((scout or {}).get("work") or {})
    suffix = str(work.get("suffix") or (stored.get("source") or {}).get("suffix_hint") or "")
    scout_steps = (scout or {}).get("steps") or {}
    naming_steps = (naming or {}).get("steps") or {}

    steps: list[dict] = []
    for key in [k for k in SCOUT_STEPS if not (thermal and k == OPENINGS)] + [NAMING]:
        doing, done = _words(key, thermal, fea)
        seconds = _seconds((naming_steps if key == NAMING else scout_steps).get(key), at)
        steps.append({"key": key, "label": done, "doing": doing, "state": "todo", "seconds": _round(seconds)})
    by_key = {s["key"]: s for s in steps}
    if scout is not None and scout.get("marker"):
        by_key[QUEUED]["seconds"] = _round(max(0.0, float(scout["picked_at"]) - float(scout["marker"])))
    view: dict = {"steps": steps, "thermal": thermal, "fea": fea, "note": "", "live": False}

    if status == "unsupported":
        view.update(state="unsupported", current="This file can't be checked here",
                    reason=_plain_reason(str(stored.get("reason") or "")),
                    advice="Carry on in the chat - I'll ask about the part there.", can_retry=False)
        return view
    if status == "pending":
        return _scouting(view, by_key, scout, scout_steps, work, thermal, at, written_at, scout_limit_s, fea)
    if status == "failed" and stored.get("step") != "naming":
        return _scout_failed(view, stored, by_key, scout, scout_steps, suffix, fea)
    if status not in ("scouted", "ready", "failed"):
        return None
    if status == "scouted" and stored.get("preview") == "running" and not confirmed:
        # THE PART IS SHOWN, STILL BEING MEASURED (geometry_check._Preview): the line follows the
        # scout's steps as before, and says the user need not wait for them
        view = _scouting(view, by_key, scout, scout_steps, work, thermal, at, written_at, scout_limit_s, fea)
        view["preview"] = True
        view["note"] = PREVIEW_NOTE_FEA if fea else PREVIEW_NOTE
        return view

    # the part is measured and drawn: every scout step is done, the naming is what is left
    for s in steps:
        if s["key"] != NAMING:
            s["state"] = "done"
    if scout is None and stored.get("seconds") is not None:
        # a check stored before the steps were recorded: its whole scout time, on the first step
        by_key[READING]["seconds"] = _round(float(stored["seconds"]))
    nm = by_key[NAMING]
    if confirmed and status != "ready":
        nm.update(state="skipped", seconds=None)    # the user proceeded on the measuring step's names
    if status == "ready" or confirmed:
        if status == "ready":
            nm["state"] = "done"
        if nm["state"] == "done" and nm["seconds"] is None and stored.get("naming_seconds") is not None:
            nm["seconds"] = _round(float(stored["naming_seconds"]))
        total = sum(float(s["seconds"] or 0.0) for s in steps if s["key"] != QUEUED)
        view.update(state="done", current=f"Checked in {duration_words(total)}", total_s=_round(total))
        if stored.get("preview") == "kept":
            view["note"] = KEPT_NOTE
        return view
    if status == "failed":
        return _failed(view, stored, NAMING, nm, suffix, fea)
    if stored.get("preview") == "kept":
        view["note"] = KEPT_NOTE
    if not requested or requested.get("withdrawn"):
        nm["state"] = "waiting"
        view.update(state="waiting", current=("Model ready - answer in the chat and I'll set up the panel" if thermal
                                              else "Picture ready - answer in the chat and I'll name what I see"))
        return view
    nm["state"] = "active"
    # NO WORKER HOLDS IT: none has taken it up at all (no record), or one looked and handed its
    # slot back and the next look is due (`looking` - a record this reads as waiting, never as a
    # step that is running or a worker that stopped). An overdue look is a failed check by the time
    # it reaches here (geometry_check.time_boxed), so this branch is always the honest wait.
    queued = looking(naming, at) is not None
    if naming is None or queued:
        waited = max(0.0, at - asked_at) if asked_at else 0.0
        nm["seconds"] = _round(waited)
        view.update(state="running", live=True, elapsed_s=_round(waited),
                    current=nm["doing"] if waited < WAITING_AFTER_S else "Waiting to start naming…")
        if waited >= WAITING_NOTE_AFTER_S:
            view["note"] = QUEUED_LOOK_NOTE if queued else NO_WORKER_NOTE
        return view
    picked = float(naming.get("picked_at") or at)
    started = (naming_steps.get(NAMING) or {}).get("at")
    elapsed = max(0.0, at - float(started if started is not None else picked))
    nm["seconds"] = _round(elapsed)
    view.update(state="running", live=True, current=nm["doing"], elapsed_s=_round(elapsed))
    _add_slow_note(view, NAMING, elapsed, work, thermal, remaining=picked + naming_limit_s - at, fea=fea)
    return view


def _this_attempt(scout: dict, written_at: float) -> bool:
    """Whether the worker's record belongs to the pending scout as stored: it names the marker it
    started from, or - when it could not read one - began after the marker was written."""
    marker = scout.get("marker")
    if marker is not None:
        return abs(float(marker) - written_at) < 1e-3
    return float(scout.get("picked_at") or 0.0) >= written_at - 1.0


def _scouting(view, by_key, scout, scout_steps, work, thermal, at, written_at, scout_limit_s, fea=False) -> dict:
    """The scout is still running - or no worker has picked it up yet."""
    queued = by_key[QUEUED]
    if scout is None:
        waited = max(0.0, at - written_at) if written_at else 0.0
        queued.update(state="active", seconds=_round(waited))
        view.update(state="queued", live=True, elapsed_s=_round(waited),
                    current="Waiting to start…" if waited >= WAITING_AFTER_S else queued["doing"])
        if waited >= WAITING_NOTE_AFTER_S:
            view["note"] = NO_WORKER_NOTE
        return view
    queued["state"] = "done"
    active = scout.get("current") if scout.get("current") in by_key else READING
    reached = False
    for s in by_key.values():
        if s["key"] in (QUEUED, NAMING):
            continue
        if s["key"] == active:
            s["state"], reached = "active", True
        elif not reached:
            s["state"] = "done" if s["key"] in scout_steps else "skipped"
    act = by_key[active]
    if act["seconds"] is None:
        act["seconds"] = _round(max(0.0, at - float(scout.get("picked_at") or at)))
    elapsed = float(act["seconds"] or 0.0)
    view.update(state="running", live=True, current=act["doing"], elapsed_s=_round(elapsed))
    _add_slow_note(view, active, elapsed, work, thermal,
                   remaining=float(scout.get("picked_at") or at) + scout_limit_s - at, fea=fea)
    return view


def _scout_failed(view, stored, by_key, scout, scout_steps, suffix, fea=False) -> dict:
    """The scout failed: in the step its worker was in, else before any worker started it."""
    current = (scout or {}).get("current")
    failed_key = str(current) if current in by_key and current != NAMING else (READING if scout else QUEUED)
    for s in by_key.values():
        if s["key"] == failed_key:
            break
        if s["key"] == QUEUED or s["key"] in scout_steps:
            s["state"] = "done"
    return _failed(view, stored, failed_key, by_key[failed_key], suffix, fea)


def _add_slow_note(view: dict, key: str, elapsed: float, work: dict, thermal: bool, *, remaining: float,
                   fea: bool = False) -> None:
    limit = soft_limit_s(key, work)
    if elapsed < limit:
        return
    if elapsed >= VERY_SLOW_FACTOR * limit:
        when = (f"it will stop by itself within {int(remaining // 60) + 1} min" if remaining > 60
                else "it will stop by itself any moment now")
        view["note"] = f"This is taking much longer than usual. If it's stuck, {when}. You can carry on in the chat meanwhile."
        view["slow"] = "very"
    else:
        view["note"] = _slow_note(key, work, thermal, fea)
        view["slow"] = "yes"


def _failed(view: dict, stored: dict, key: str, step: dict, suffix: str, fea: bool = False) -> dict:
    timed_out = bool(stored.get("timed_out"))
    can_retry = bool(stored.get("retry"))
    step["state"] = "failed"
    if key == QUEUED:
        message = "No worker picked it up in time." if timed_out else "Couldn't start the check."
    else:
        doing = (_FEA_DOING.get(key) if fea else None) or _DOING.get(key, "the check")
        message = f"{doing[:1].upper()}{doing[1:]} took too long." if timed_out else f"Couldn't finish {doing}."
    view.update(state="failed", current=message,
                reason="" if timed_out else _plain_reason(str(stored.get("reason") or "")),
                advice=_advice(key, suffix, timed_out, can_retry, fea), can_retry=can_retry)
    return view


__all__ = ["BEAT_EVERY_S", "BEAT_STALE_S", "MEASURING", "NAMING", "NO_WORKER_NOTE", "OPENINGS", "PICTURES", "QUEUED",
           "QUEUED_LOOK_NOTE", "READING", "SCOUT_STEPS", "Tracker",
           "beating", "duration_words", "is_fea", "looking", "mark", "naming_attempt", "note_work", "progress_key",
           "progress_view", "read_progress", "skin_triangles", "soft_limit_s", "track", "untrack"]
