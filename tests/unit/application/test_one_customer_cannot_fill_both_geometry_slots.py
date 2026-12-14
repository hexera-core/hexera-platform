# Responsibility: Verify a naming waiting for the scout occupies NO geometry worker slot - so one
# customer's session cannot fill both and keep the next customer's scout out - and that the chain of
# attempts it becomes holds the scout to the one deadline a single unbroken wait would have.
# Boundaries: application/geometry_check.run_geometry_naming driven over a fake two-slot pool and a
# fake ETA timer, with the object store stood in for; no broker, no celery worker, no CAD.
"""ONE CUSTOMER'S SESSION FILLED BOTH GEOMETRY SLOTS.

Both geometry tasks are routed to one queue (celery_app.py `task_routes`), which every deployment
drains at concurrency 2 (.env GEOMETRY_CHECK_WORKER_CONCURRENCY, docker-compose.yml
`worker-geometry`, deploy/gcp/worker/startup.sh). The naming's first act is to wait for the scout,
and it used to wait IN PLACE - holding one of those two slots for every second of the wait while
doing a fraction of a second of its own work. So one customer's scout took one slot, that same
customer's naming span in the other, and the next customer's scout could not start.

MEASURED on the real product, 2026-12-14, three sessions of one 15,883,539-byte STEP, read from each
session's own geometry_check/progress.json:

    bcbee941  uncontended   queued   0.016 s   scout body 210.20 s
    0774cb50  uncontended   queued   0.048 s   scout body 220.25 s
    718c42dc  CONTENDED     queued 165.771 s   scout body 215.41 s

718c42dc's scout started 0.007 s after 0774cb50's scout returned and its naming 0.001 s after
0774cb50's naming returned. Its 165.771 s of queue (picked_at 1797243047.2455587 less the pending
marker 1797242881.4747968) was 43% of that customer's 386 s from upload to ready, on a file that
needs 210-220 s when nothing is in its way. The naming it waited behind held its slot for 216.8 s
(picked_at 1797243047.904 to ended_at 1797243264.700) to do a naming step that measured 0.0505 s.

The slot count is not the thing to raise: the scout's inside-space split peaks around 1.08 GB RSS
and the geometry stage is 164.05 s of a 215.4 s scout, so two real scouts on one box is what two
slots protect against. What had to stop was a task holding a slot to do nothing.
"""
from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from meshpipeline.application import geometry_check as gc
from meshpipeline.application import geometry_progress as gp
from meshpipeline.contracts import geometry_check as seam
from meshpipeline.contracts import object_storage

#: How long the stood-in scout holds its slot. The real one measured 210-220 s on the customer's
#: file; all that matters here is that it is long beside the naming's own work.
SCOUT_S = 0.6
#: The poll interval under test, shrunk so the test runs in a second instead of four minutes.
POLL_S = 0.02
#: The customer's file, so the limits the naming derives are the ones that were measured.
SIZE_B = 15_883_539
#: An FEA part names itself: no vision model is asked (`_is_fea`, application/geometry_check), so
#: the naming's own work here is its real work minus the measurement, which is stood in for.
PURPOSE = "stress testing"


def _facts() -> dict:
    return {"input_kind": "solid-body", "flow": "external", "openings": [], "notes": [],
            "size_mm": [300.0, 20.0, 20.0], "solids": 1, "scale_to_m": 0.001, "unit_assumed": False}


class _Store:
    """The object store, in memory and under a lock: here as on the worker, the scout, the naming
    and the read path touch it from different threads."""

    def __init__(self, objects: dict[str, bytes] | None = None):
        self._lock = threading.Lock()
        self.objects = dict(objects or {})
        self.reads: list[str] = []
        self.writes: list[str] = []

    def get_bytes(self, *, object_key):
        with self._lock:
            self.reads.append(object_key)
            if object_key not in self.objects:
                raise object_storage.ObjectNotFound(object_key)
            return self.objects[object_key]

    def upload_file(self, *, local_path, object_key, **_):
        payload = local_path.read_bytes()
        with self._lock:
            self.writes.append((object_key, payload))
            self.objects[object_key] = payload

    def delete_object(self, *, object_key):
        with self._lock:
            self.objects.pop(object_key, None)

    def read(self, session_id: str, name: str) -> dict:
        return json.loads(self.get_bytes(object_key=gc.check_object_key(session_id, name)))


class _Slots:
    """THE GEOMETRY QUEUE AS THE PRODUCT RUNS IT: a pool of `slots` (two in every deployment) and an
    ETA timer beside it.

    A COUNTDOWN MESSAGE GOES TO THE TIMER AND NOT TO THE POOL. celery 5.4.0's
    celery/worker/strategy.py gives a request carrying an eta `qos.increment_eventually()` and
    `call_at(eta, apply_eta_task, ...)` and returns there; only a request with no eta falls through
    to `task_reserved(req)`. So a countdown-ed task holds neither a pool slot nor the worker's one
    reservation (`worker_prefetch_multiplier=1`). Every second a task spends in a slot is recorded,
    because that is the thing under test."""

    def __init__(self, slots: int = 2):
        self._pool = ThreadPoolExecutor(max_workers=slots, thread_name_prefix="geometry")
        self._lock = threading.Lock()
        self._futures: list = []
        self._timers: list[threading.Timer] = []
        self.held: list[tuple[str, float, float]] = []
        self.t0 = time.time()

    def send(self, name: str, fn, *, after_s: float = 0.0) -> None:
        """One message on the queue. `after_s` is the countdown: the timer, never a slot."""
        if after_s:
            timer = threading.Timer(after_s, lambda: self.send(name, fn))
            timer.daemon = True
            with self._lock:
                self._timers.append(timer)
            timer.start()
            return
        with self._lock:
            self._futures.append(self._pool.submit(self._in_a_slot, name, fn))

    def _in_a_slot(self, name: str, fn):
        entered = time.time()
        try:
            return fn()
        finally:
            with self._lock:
                self.held.append((name, entered, time.time()))

    def drain(self, timeout: float = 30.0) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self._lock:
                busy = [f for f in self._futures if not f.done()]
                ticking = [t for t in self._timers if t.is_alive()]
                done = list(self._futures)
            if not busy and not ticking:
                for future in done:
                    future.result()          # re-raise whatever a task raised
                self.shutdown()
                return
            time.sleep(0.005)
        self.shutdown(wait=False)
        raise AssertionError(f"the geometry queue did not drain in {timeout} s: {self.summary()}")

    def shutdown(self, wait: bool = True) -> None:
        """Every thread this queue owns, stopped. The fixture calls it whatever the test did: a
        test that reads `runs()` without draining (a task that stands down queues nothing to
        drain) left two worker threads and any live timer behind for the rest of the session."""
        with self._lock:
            timers = list(self._timers)
        for timer in timers:
            timer.cancel()
        self._pool.shutdown(wait=wait)

    # what was measured
    def started_at(self, name: str) -> float:
        """How long after the three messages were sent this task first got a slot."""
        entered = [e for n, e, _ in self.held if n == name]
        assert entered, f"{name} never got a slot: {self.summary()}"
        return min(entered) - self.t0

    def slot_seconds(self, name: str) -> float:
        return sum(left - entered for n, entered, left in self.held if n == name)

    def runs(self, name: str) -> int:
        return sum(1 for n, _, _ in self.held if n == name)

    def summary(self) -> str:
        return ", ".join(f"{n} {e - self.t0:.3f}->{x - self.t0:.3f}s"
                         for n, e, x in sorted(self.held, key=lambda h: h[1]))


@pytest.fixture
def product(monkeypatch):
    """The naming step as the worker runs it, over a store and a queue we can watch. Returns the
    store, the queue, and a `naming(session_id, **kwargs)` that sends one naming message."""
    store = _Store()
    monkeypatch.setattr(object_storage, "get_object_store", lambda: store)
    monkeypatch.setattr(gc, "NAMING_POLL_S", POLL_S)
    monkeypatch.setattr(gc, "fea_measurements", lambda stored, facts, interp: {"measured": True, "hot_spots": []})
    monkeypatch.setattr(gc, "_name_with_vision",
                        lambda *a, **k: pytest.fail("an FEA part must ask no model"))
    queue = _Slots()

    def naming(session_id: str, **kwargs) -> None:
        queue.send("naming", lambda: gc.run_geometry_naming(
            session_id=session_id, owner_id="o1", purpose_text=PURPOSE, **kwargs))

    # the composition root's job (runtime/composition._enqueue_geometry_naming), stood in for: the
    # countdown is the QUEUE's and is taken off the kwargs; what is left is the naming's own
    seam.set_naming_enqueuer(lambda *, after_s=0.0, **kw: queue.send(
        "naming", lambda: gc.run_geometry_naming(**kw), after_s=after_s))
    try:
        yield store, queue, naming
    finally:
        seam.set_naming_enqueuer(None)
        queue.shutdown(wait=False)


def _ask(session_id: str, *, queued_at: float | None = None) -> None:
    """An upload whose scout is queued and a customer who has answered: the pending marker the
    scout's deadline is read from, then the words on the naming marker."""
    soft, hard = gc.step_limits(gc.RETRY_SCOUT, SIZE_B)
    gc.write_status(session_id, gc.STATUS_PENDING, size_bytes=SIZE_B, soft_limit_s=soft, hard_limit_s=hard,
                    queued_at=time.time() if queued_at is None else queued_at)
    gc.mark_naming_requested(session_id, PURPOSE)


def _scout_body(session_id: str, seconds: float):
    """The scout, stood in for: it holds its slot for `seconds` and stores the measured reading.
    What it measures is not under test here; that it OCCUPIES A SLOT while it does is."""
    def run() -> None:
        time.sleep(seconds)
        gc.write_status(session_id, gc.STATUS_SCOUTED, named=False, facts=_facts(), proposal={},
                        snapshots=[], source={"size_bytes": SIZE_B})
    return run


# ------------------------------------------------------------------- the headline ----
def test_one_customers_naming_does_not_keep_the_next_customers_scout_out_of_a_slot(product):
    """THE DEFECT, AS SLOT SECONDS. Three messages on a two-slot queue: one customer's scout, that
    same customer's naming - which needs the scout's reading - and the NEXT customer's scout. The
    naming must not be what the second customer waits behind."""
    store, queue, naming = product
    mine, theirs = "aaaa1111-0001", "bbbb2222-0002"
    _ask(mine)
    gc.write_status(theirs, gc.STATUS_PENDING, size_bytes=SIZE_B, queued_at=time.time())

    queue.send("my-scout", _scout_body(mine, SCOUT_S))
    naming(mine)
    queue.send("their-scout", _scout_body(theirs, SCOUT_S))
    queue.drain()

    waited = queue.started_at("their-scout")
    assert waited < SCOUT_S / 2, (
        f"the next customer's scout waited {waited:.3f} s for a slot while the first customer's "
        f"naming sat in one: {queue.summary()}")
    held = queue.slot_seconds("naming")
    assert held < SCOUT_S / 4, (
        f"the naming held a worker slot for {held:.3f} s of a {SCOUT_S} s wait: {queue.summary()}")
    assert queue.runs("naming") >= 2, "the naming never came back for the scout it needs"
    # and it did its work when the reading landed: the check is named, not abandoned
    named = store.read(mine, "scout.json")
    assert named["status"] == gc.STATUS_READY and named["named"] is True
    from meshpipeline.cad.fea_measure import FACT_KEY
    assert named["facts"][FACT_KEY]["measured"] is True


def test_the_naming_gives_its_slot_back_rather_than_sitting_in_one(product):
    """The same thing with nothing else on the queue, so every attempt is visible: a wait many
    times its own work, spent almost entirely OUT of a slot."""
    store, queue, naming = product
    sid = "aaaa1111-0003"
    _ask(sid)
    queue.send("my-scout", _scout_body(sid, SCOUT_S))
    naming(sid)
    queue.drain()

    held = queue.slot_seconds("naming")
    assert queue.runs("naming") >= 5, f"the naming did not come back for the scout: {queue.summary()}"
    assert held < SCOUT_S / 4, f"the naming held a slot for {held:.3f} s of {SCOUT_S} s"
    assert store.read(sid, "scout.json")["status"] == gc.STATUS_READY


def test_the_queued_marker_is_written_as_often_as_a_heartbeat_and_not_as_often_as_a_look(product):
    """WHAT THE CHAIN COSTS THE STORE. Every attempt must leave the record that says the naming is
    queued (`Tracker.queued_until`, without which a lost chain reads as "nobody has picked it up"
    for 62.8 minutes) - but a PUT per look is a write every NAMING_POLL_S on one object, 15x the
    rate at which a running step beats. An attempt whose own look already found a fresh marker
    leaves it alone, so the write rate is the heartbeat's whatever the poll interval is: here a
    0.6 s wait of 30 looks, which is inside one BEAT_EVERY_S, writes the marker exactly once."""
    store, queue, naming = product
    sid = "aaaa1111-0007"
    _ask(sid)
    queue.send("my-scout", _scout_body(sid, SCOUT_S))
    naming(sid)
    queue.drain()

    looks, key = queue.runs("naming"), gp.progress_key(sid)
    # the queued marker's own writes, apart from the ones the naming's WORK makes when it finally
    # runs (`begin`, the step, the beat and `finish` - a running step's records, not a queued one's)
    marks = [json.loads(payload)["naming"] for written, payload in store.writes
             if written == key and "looked_at" in json.loads(payload).get("naming", {})]
    assert looks >= 5 and SCOUT_S < gp.BEAT_EVERY_S, f"{looks} looks in {SCOUT_S} s"
    assert len(marks) == 1, (
        f"the chain wrote the queued marker {len(marks)} times over {looks} looks in {SCOUT_S} s: "
        f"one write per look, not one per BEAT_EVERY_S")
    # and the one write says what it has to: a look happened, the next is due, no worker holds it
    assert set(marks[0]) == {"looked_at", "due_at"}, marks[0]
    assert marks[0]["due_at"] == pytest.approx(marks[0]["looked_at"] + POLL_S, abs=1e-6)


# ------------------------------------------------------ the deadline across attempts ----
def test_every_attempt_of_one_request_holds_the_scout_to_the_same_deadline(product, monkeypatch):
    """THE INVARIANT `step_limits` EXISTS FOR, ACROSS THE WHOLE SEQUENCE and not per attempt: "the
    naming may wait however long the scout may still take, plus its own work". Measured from the
    attempt it is on, each attempt would push that deadline further out and the chain would
    outlive the single wait it replaced; measured from `naming_origin` - the moment the user asked,
    which the marker records and `time_boxed` measures the same naming from - every attempt reads
    one absolute time."""
    store, queue, naming = product
    sid = "aaaa1111-0004"
    _ask(sid)
    seen: list[float] = []
    real = gc._scout_for_naming

    def watched(session_id, *, own):
        looked = real(session_id, own=own)
        seen.append(own)
        return looked
    monkeypatch.setattr(gc, "_scout_for_naming", watched)

    queue.send("my-scout", _scout_body(sid, SCOUT_S))
    naming(sid)
    queue.drain()

    assert len(seen) >= 5, f"the chain made {len(seen)} attempt(s); nothing is pinned by one"
    assert max(seen) - min(seen) < 1e-6, (
        f"the attempts held the scout to {len(set(seen))} different deadlines, spread "
        f"{max(seen) - min(seen):.3f} s: a chain that outlives the wait it replaced")
    # ...and that one deadline is the one the derivation puts beyond the scout's own
    asked = float(store.read(sid, "naming.json")["requested_at"])
    expected = asked + gc.step_limits(gc.RETRY_NAMING, SIZE_B)[0] - gc.NAMING_LANDING_S
    assert seen[0] == pytest.approx(expected, abs=1e-6)
    assert expected >= gc.scout_deadline(store.read(sid, "scout.json"))


def test_the_naming_may_still_wait_however_long_the_scout_may_take_for_every_size(product):
    """The arithmetic the chain must not break, restated against the ONE origin every attempt now
    uses: for every file the upload takes, the deadline derived from `requested_at` is past the
    scout's own - so the scout's clock is what ends the wait, whatever attempt it ends on."""
    store, _queue, _naming = product
    for mb in (0, 0.2, 15.883539, 45.857044, 215):
        size = int(mb * 1e6)
        sid = f"aaaa1111-{int(mb * 1000):04d}"
        asked = 2_000_000.0
        gc.write_status(sid, gc.STATUS_PENDING, size_bytes=size, queued_at=asked,
                        soft_limit_s=gc.step_limits(gc.RETRY_SCOUT, size)[0],
                        hard_limit_s=gc.step_limits(gc.RETRY_SCOUT, size)[1])
        own = gc.naming_origin({"requested_at": asked}) + gc.naming_limits_for(sid)[0] - gc.NAMING_LANDING_S
        assert own >= gc.scout_deadline(store.read(sid, "scout.json")), f"{mb} MB"


# ------------------------------------------------------------- the orphaned chain ----
def test_an_attempt_whose_part_is_being_measured_again_stands_down(product):
    """A SCOUT RETRY CLEARS THE MARKER AND QUEUES A FRESH SCOUT (api/v1/geometry.retry_check), and
    it cannot cancel an attempt already on the queue. Waiting in place, that window was one attempt
    wide; a chain would widen it to the whole scout allowance, and the woken attempt would wait out
    the NEW scout and land a `ready` record over a check somebody deliberately restarted. The fresh
    `queued_at` is what says so, and it needs no marker to read."""
    store, queue, _naming = product
    sid = "aaaa1111-0005"
    asked = time.time() - 30.0
    gc.write_status(sid, gc.STATUS_PENDING, size_bytes=SIZE_B, queued_at=time.time(),
                    soft_limit_s=1853, hard_limit_s=2153)          # queued again AFTER the words
    out = gc.run_geometry_naming(session_id=sid, owner_id="o1", purpose_text=PURPOSE, asked_at=asked)

    assert out == {"status": gc.NAMING_WITHDRAWN, "named": False}
    assert queue.runs("naming") == 0, "it asked for itself again over a measurement it does not own"
    assert gc.check_object_key(sid, "progress.json") not in store.objects, (
        "it marked a naming phase on a check it stood down from")
    assert store.read(sid, "scout.json")["status"] == gc.STATUS_PENDING   # the new scout is untouched


def test_a_withdrawn_request_stops_the_chain_it_was_asked_by(product):
    """The other withdrawal: the naming gave up on a scout that never came
    (`mark_naming_withdrawn`), so the chat asks again once the part is measured. An attempt still
    on the queue from before must not answer for the request that was withdrawn."""
    store, queue, _naming = product
    sid = "aaaa1111-0006"
    _ask(sid)
    asked = float(store.read(sid, "naming.json")["requested_at"])
    gc.mark_naming_withdrawn(sid)
    out = gc.run_geometry_naming(session_id=sid, owner_id="o1", purpose_text=PURPOSE, asked_at=asked)
    assert out == {"status": gc.NAMING_WITHDRAWN, "named": False}
    assert queue.runs("naming") == 0


# ------------------------------------------------------------ the countdown itself ----
def test_the_countdown_is_the_queues_wait_and_never_the_namings_own_argument(monkeypatch):
    """What the composition root does with it: `after_s` becomes `apply_async(countdown=)`, which is
    the mechanic that frees the slot, and it is taken OFF the kwargs - the rest are splatted into
    `run_geometry_naming` by the task, which would raise on an argument it does not take."""
    from meshpipeline.adapters.pipeline_execution import celery as tasks
    from meshpipeline.runtime import composition

    sent: list[dict] = []
    monkeypatch.setattr(tasks.name_geometry, "apply_async", lambda **kw: sent.append(kw), raising=False)
    composition._enqueue_geometry_naming(session_id="s-1", owner_id="o1", purpose_text="a pipe",
                                        interpretation=None, asked_at=12.0, after_s=gc.NAMING_POLL_S)
    composition._enqueue_geometry_naming(session_id="s-1", owner_id="o1", purpose_text="a pipe",
                                        interpretation=None)
    held_back, at_once = sent
    assert held_back["countdown"] == gc.NAMING_POLL_S
    assert "after_s" not in held_back["kwargs"]
    assert held_back["kwargs"]["asked_at"] == 12.0
    assert set(held_back["kwargs"]) == {"session_id", "owner_id", "purpose_text", "interpretation",
                                        "asked_at"}
    # the first publication is not held back at all: `countdown=None` is how celery says "now"
    assert at_once["countdown"] is None and "asked_at" not in at_once["kwargs"]
    # and both carry the limits the time box reads the naming through, unchanged
    for message in sent:
        assert (message["soft_time_limit"], message["time_limit"]) == gc.step_limits(gc.RETRY_NAMING, None)
