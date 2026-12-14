# Responsibility: Verify what a customer is shown at each moment of a naming that gives its worker
# slot back between looks - through the real read path, GET /check, the confirm and the retry - at
# all four readings: queued and on time, queued and overdue, running, and begun then died.
# Boundaries: api/v1/geometry.get_check, confirm_check and retry_check with the session, the store
# and the queue seam stood in for, over the records the real naming task writes; no db, no broker.
"""A NAMING THAT IS MERELY QUEUED MUST NOT READ AS A DEAD ONE - NOR A LOST ONE AS A LIVE ONE.

`geometry_progress.beating` returns False the moment a phase's record carries `ended_at`, which
`Tracker.finish` writes on every exit path. `time_boxed` turns that into
`status: failed, reason: NAMING_STOPPED`, and `progress_view._failed` turns THAT into "Couldn't
finish naming what it sees", "The worker naming your part stopped" and a Try again button
(apps/console/public/static/js/render/check_progress.js). So the obvious way to hand a worker slot
back - finish the record and return - would tell every waiting customer their worker had died, on
every attempt, while the naming was only sitting on the queue. That is the control at the bottom of
this file, driven through the same read path, so what this file pins is a difference and no opinion.

NEITHER IS NO RECORD AT ALL THE RIGHT SHAPE, which is what the hand-back left first. The message is
acked on receipt (celery_app.py `task_acks_late=False`) and sits in a worker's ETA timer for ~99.8%
of the wait, so a worker rolled, killed or preempted in that window takes the naming with it and
nothing redelivers it - and with no record the identical loss reads as "no worker has picked it up
yet" and waits out `naming_hard_limit_s + STALE_MARGIN_S`: 3,769 s, 62.8 minutes, with no Try again,
measured off session 718c42dc's own marker. A worker that died a second after STARTING gives the
same customer a plain sentence and a Try again in 300 s.

So the attempt leaves a QUEUED marker - when it looked, and when the next look is due
(`Tracker.queued_until`) - which is neither a worker's record (`picked_at`) nor an ended one
(`ended_at`), and the two readers tell all three shapes apart: `beating` speaks for a worker's
record, `looking` for a queued one, neither for none. The four readings each have their own test
below, and every one of them is driven through the real route.
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import meshpipeline.settings.geometry_check as gcfg
from meshpipeline.api.v1 import geometry as route
from meshpipeline.application import geometry_check as gc
from meshpipeline.application import geometry_hold as gh
from meshpipeline.application import geometry_progress as gp
from meshpipeline.contracts import geometry_check as seam
from meshpipeline.contracts import object_storage

pytestmark = pytest.mark.asyncio

SID = uuid.UUID("cccc3333-4444-4444-b444-cccccccccccc")
SOURCE = {"source_id": "s1", "owner_id": "alice", "object_key": "uploads/s1/part.step", "sha256": "0" * 64,
          "size_bytes": 15_883_539, "original_filename": "part.step", "suffix_hint": ".step"}
PURPOSE = "stress testing"


def _key(name: str) -> str:
    return f"sessions/{SID}/geometry_check/{name}"


def _facts() -> dict:
    return {"input_kind": "solid-body", "flow": "external", "openings": [], "notes": [],
            "size_mm": [300.0, 20.0, 20.0], "solids": 1, "scale_to_m": 0.001, "unit_assumed": False}


class _Store:
    def __init__(self, objects: dict):
        self.objects = dict(objects)
        self.deleted: list[str] = []

    def get_bytes(self, *, object_key):
        if object_key not in self.objects:
            raise object_storage.ObjectNotFound(object_key)
        return self.objects[object_key]

    def upload_file(self, *, local_path, object_key, **_):
        self.objects[object_key] = local_path.read_bytes()

    def delete_object(self, *, object_key):
        self.objects.pop(object_key, None)
        self.deleted.append(object_key)

    def create_download_url(self, *, object_key, expires_in):
        return f"https://pictures/{object_key}"

    def read(self, name: str) -> dict:
        return json.loads(self.get_bytes(object_key=_key(name)))


@pytest.fixture
def console(monkeypatch):
    """The routes as the console calls them, over a store we write the worker's records into.
    Yields (store, queued) where `queued` collects what the naming asks for itself again."""
    monkeypatch.setattr(gcfg, "GEOMETRY_CHECK_ENABLED", True)
    monkeypatch.setattr(gc, "NAMING_POLL_S", 0.02)
    monkeypatch.setattr(gc, "fea_measurements", lambda stored, facts, interp: {"measured": True, "hot_spots": []})
    monkeypatch.setattr(gc, "_name_with_vision", lambda *a, **k: pytest.fail("an FEA part asks no model"))
    session = SimpleNamespace(id=SID, job_id=None, geometry_source_id=uuid.uuid4(),
                              geometry_interpretation_id=uuid.uuid4(), input_kind=None, patches=None,
                              messages=[{"role": "user", "content": PURPOSE}])

    async def _owned(session_id, owner_id, organization_id):
        return session
    monkeypatch.setattr(route, "_owned_session", _owned)

    @asynccontextmanager
    async def _db():
        yield SimpleNamespace(commit=AsyncMock())
    from meshpipeline.persistence import session as dbmod
    from meshpipeline.persistence.repositories import session_repository as srmod
    monkeypatch.setattr(dbmod, "get_db", _db)

    class _Sessions:
        async def get_for_owner(self, db, session_id, owner_id, organization_id=""):
            return session
    monkeypatch.setattr(srmod, "SessionRepository", _Sessions)

    async def _interp(db, sess, owner_id, organization_id):
        return {"interpretation_id": "i1", "geometry_source_id": "s1", "unit": "mm",
                "scale_to_metres": 0.001, "basis": "file_declared", "evidence": "SI_UNIT"}
    monkeypatch.setattr(gh, "interpretation_payload", _interp)

    async def _record(db, sess, owner_id, organization_id, unit):
        return None
    monkeypatch.setattr(gh, "record_unit", _record)

    async def _source(db, sess, owner_id, organization_id):
        return SOURCE
    monkeypatch.setattr(route, "_source_payload", _source)

    from meshpipeline.api.v1 import chat as chatmod

    async def _turn(body, owner_id, organization_id):
        return SimpleNamespace(model_dump=lambda mode="json": {"reply": "next"})
    monkeypatch.setattr(chatmod, "chat_message", _turn)

    store = _Store({})
    monkeypatch.setattr(object_storage, "get_object_store", lambda: store)
    queued: list[dict] = []
    seam.set_naming_enqueuer(lambda *, after_s=0.0, **kw: queued.append({**kw, "after_s": after_s}))
    try:
        yield store, queued
    finally:
        seam.set_naming_enqueuer(None)


def _attempt(**kwargs) -> dict:
    """One naming attempt, held to RETURNING rather than occupying the worker. A naming that waits
    in place does not come back inside this, which is the defect said as a timeout."""
    kwargs.setdefault("owner_id", "alice")
    kwargs.setdefault("purpose_text", PURPOSE)
    out: list[dict] = []
    thread = threading.Thread(target=lambda: out.append(gc.run_geometry_naming(**kwargs)), daemon=True)
    thread.start()
    thread.join(timeout=1.0)
    assert not thread.is_alive(), "the naming attempt did not return: it is sitting in a worker slot"
    return out[0]


def _asked_long_ago(store, *, ago: float | None = None) -> float:
    """The part measured and the words asked `ago` seconds back - past WAITING_NOTE_AFTER_S by
    default, which the 165.771 s of contention measured on 2026-12-14 was. Returns the ask."""
    asked = time.time() - (gp.WAITING_NOTE_AFTER_S + 5 if ago is None else ago)
    gc.write_status(str(SID), gc.STATUS_SCOUTED, named=False, facts=_facts(), proposal={},
                    snapshots=[], skin_key=_key("skin.json"), source=SOURCE)
    gc._store_json(_key("naming.json"), {"session_id": str(SID), "purpose_text": PURPOSE,
                                         "requested_at": asked, "naming_soft_limit_s": 3349,
                                         "naming_hard_limit_s": 3649})
    return asked


async def test_the_customer_is_told_the_part_is_being_measured_then_named_never_that_it_stopped(console):
    """THE WHOLE SEQUENCE, read the way the console reads it, over the records the real task left."""
    store, queued = console
    asked = time.time()
    gc.write_status(str(SID), gc.STATUS_PENDING, size_bytes=SOURCE["size_bytes"], queued_at=asked,
                    soft_limit_s=1853, hard_limit_s=2153)
    gc.mark_naming_requested(str(SID), PURPOSE)

    # 1. THE FIRST ATTEMPT, while the scout is still measuring: it hands the slot back
    first = _attempt(session_id=str(SID))
    assert first == {"status": gc.NAMING_WAITING, "named": False, "look_again_in_s": gc.NAMING_POLL_S}
    assert len(queued) == 1 and queued[0]["after_s"] == gc.NAMING_POLL_S

    # ...and the customer is shown the part being measured, with the naming claimed as QUEUED and
    # nothing in the line saying a worker died
    served = await route.get_check(SID, "alice", "org-1")
    assert served["status"] == gc.STATUS_PENDING and "retry" not in served
    # "queued" because no worker has picked the stood-in scout up here and it writes no record
    assert served["progress"]["state"] == "queued" and served["naming_requested"] is True
    assert gc.NAMING_STOPPED not in json.dumps(served["progress"])
    # THE MARKER'S WHOLE SHAPE. A look happened and the next one is due: no `picked_at`, which
    # would make it a worker's record, and above all no `ended_at` - ended, it reads as a dead
    # worker (the control at the bottom of this file drives exactly that).
    marked = store.read("progress.json")["naming"]
    assert set(marked) == {"looked_at", "due_at"}, marked
    assert marked["due_at"] == pytest.approx(marked["looked_at"] + gc.NAMING_POLL_S, abs=1e-6)
    assert marked["looked_at"] >= asked and gp.looking(marked, time.time()) is True

    # 2. THE READING LANDS while the attempt is between looks
    gc.write_status(str(SID), gc.STATUS_SCOUTED, named=False, facts=_facts(), proposal={},
                    snapshots=[], skin_key=_key("skin.json"), source=SOURCE)
    served = await route.get_check(SID, "alice", "org-1")
    line = served["progress"]
    assert served["status"] == gc.STATUS_SCOUTED, f"served as {served.get('reason')!r}"
    assert served.get("reason") is None and "retry" not in served
    assert line["state"] == "running" and line["live"] is True
    assert line.get("can_retry") is None, "a queued naming was offered a Try again"
    assert gc.NAMING_STOPPED not in json.dumps(line), f"the console was told the worker stopped: {line}"
    # the step itself is the naming, said as this part's own step and not as broken. ONE string,
    # not either of two: accepting both is where "No worker is free yet" hid while a worker was
    # free (the note cases below), and `waited` here is a moment, so this is the step's own words.
    naming_step = next(s for s in line["steps"] if s["key"] == gp.NAMING)
    assert naming_step["state"] == "active" and line["current"] == naming_step["doing"]
    assert line["note"] == ""

    # ...and the way on is OPEN: the user may name the openings themselves and press Proceed
    out = await route.confirm_check(SID, route.ConfirmIn(input_kind="body-surface", flow="internal",
                                                         size_mm=[300.0, 20.0, 20.0], openings=[],
                                                         scale_to_m=0.001, unit="mm"), "alice", "org-1")
    assert out["patches"] == [] and "Part size: 300 x 20 x 20 mm" in out["message"]
    store.delete_object(object_key=_key("confirmed.json"))      # back to the moment, unconfirmed

    # 3. THE NEXT ATTEMPT names it, and only now is there a naming phase
    landed = _attempt(**{k: v for k, v in queued[0].items() if k != "after_s"})
    assert landed["status"] == gc.STATUS_READY and landed["named"] is True
    assert store.read("progress.json")["naming"]["ended_at"] is not None
    served = await route.get_check(SID, "alice", "org-1")
    assert served["status"] == gc.STATUS_READY and served["named"] is True
    assert served["progress"]["state"] == "done" and served["progress"].get("reason") is None


async def test_the_wait_note_says_no_worker_only_while_none_has_taken_the_naming_up(console):
    """Past WAITING_NOTE_AFTER_S the console says a worker is not free yet, which is true of a
    naming nothing has picked up - the 165.771 s this contention cost on 2026-12-14, before the
    first attempt ran at all."""
    store, queued = console
    _asked_long_ago(store)
    served = await route.get_check(SID, "alice", "org-1")
    line = served["progress"]
    assert served["status"] == gc.STATUS_SCOUTED
    assert line["current"] == "Waiting to start naming…"
    assert line["note"] == gp.NO_WORKER_NOTE
    assert not queued, "nothing was asked for again: this is the read path alone"


async def test_the_wait_note_does_not_say_no_worker_is_free_when_one_looked_a_moment_ago(console):
    """THE LINE THAT WAS FALSE. `waited` is measured from the ask, so for the whole 2 s between the
    scout's reading landing and the next look it is already past WAITING_NOTE_AFTER_S - and the
    console said "No worker is free yet" of a naming a worker had looked at a moment earlier and is
    coming straight back to. The queued marker is what tells those two apart, and the part IS
    measured by the time this line is reached: the next look names it."""
    store, queued = console
    asked = _asked_long_ago(store)
    gc._store_json(_key("progress.json"),
                   {"naming": {"looked_at": asked + 1.0, "due_at": time.time() + gc.NAMING_POLL_S}})
    line = (await route.get_check(SID, "alice", "org-1"))["progress"]
    assert line["current"] == "Waiting to start naming…"
    assert line["note"] == gp.QUEUED_LOOK_NOTE != gp.NO_WORKER_NOTE
    assert line["state"] == "running" and line["live"] is True and line.get("can_retry") is None
    assert not queued


async def test_a_queued_naming_whose_look_never_came_is_reported_stopped_with_its_way_on(console):
    """READING 2, AND THE BLOCKER ITSELF. The marker the real task leaves, aged by the staleness a
    heartbeat is allowed: the worker was rolled while the message sat in its ETA timer, so no look
    ever came and none ever will. The customer must be told, in the same words and with the same
    Try again a worker that stopped beating gets - and the retry route, which refuses anything the
    check does not report as failed, must take it."""
    store, queued = console
    # the words asked a while back, the scout still measuring: one real attempt, which leaves the
    # marker, and then the look it promised never comes
    asked = time.time() - 400.0
    gc.write_status(str(SID), gc.STATUS_PENDING, size_bytes=SOURCE["size_bytes"], queued_at=asked,
                    soft_limit_s=1853, hard_limit_s=2153)
    gc._store_json(_key("naming.json"), {"session_id": str(SID), "purpose_text": PURPOSE,
                                         "requested_at": asked, "naming_soft_limit_s": 3349,
                                         "naming_hard_limit_s": 3649})
    assert _attempt(session_id=str(SID))["status"] == gc.NAMING_WAITING
    # the scout's reading lands, and the attempt's own record is aged by the staleness a heartbeat
    # is allowed: the same record, BEAT_STALE_S later, which is the one way a dead chain differs
    # from a live one
    gc.write_status(str(SID), gc.STATUS_SCOUTED, named=False, facts=_facts(), proposal={},
                    snapshots=[], skin_key=_key("skin.json"), source=SOURCE)
    record = store.read("progress.json")
    assert gc.NAMING_POLL_S < gp.BEAT_STALE_S                  # the marker is a promise, not a limit
    for key in ("looked_at", "due_at"):
        record["naming"][key] -= gp.BEAT_STALE_S + 1.0
    gc._store_json(_key("progress.json"), record)
    assert record["naming"]["looked_at"] > asked, "the look must still be this request's own"

    served = await route.get_check(SID, "alice", "org-1")
    assert served["status"] == gc.STATUS_FAILED and served["reason"] == gc.NAMING_STOPPED
    assert served["retry"] == gc.RETRY_NAMING and served["named"] is False
    line = served["progress"]
    assert line["reason"] == "The worker naming your part stopped." and line["can_retry"] is True
    assert line["current"].startswith("Couldn't finish")
    # ...and the part is still on the stage, with its measurement: the way on by hand is open
    assert served["skin"] is True and served["fea"]["can_proceed"] is True
    assert "measured again when it is meshed" in line["advice"]
    out = await route.confirm_check(SID, route.ConfirmIn(input_kind="body-surface", flow="internal",
                                                         size_mm=[300.0, 20.0, 20.0], openings=[],
                                                         scale_to_m=0.001, unit="mm"), "alice", "org-1")
    assert "Part size: 300 x 20 x 20 mm" in out["message"]
    store.delete_object(object_key=_key("confirmed.json"))      # back to the moment, unconfirmed
    out = await route.retry_check(SID, route.RetryIn(step="naming"), "alice", "org-1")
    assert out["status"] == gc.STATUS_SCOUTED and len(queued) == 2, (
        "the retry route would not run the naming again: it refuses anything the check does not "
        "report as failed, which is what the 62.8-minute blank spinner also cost")


async def test_a_naming_a_worker_is_running_is_the_step_running_and_offers_no_retry(console):
    """READING 3. A worker holds the task and beats: `beating` speaks, `looking` says nothing, and
    the line is the step at work - no Try again on a naming that is naming."""
    store, _queued = console
    asked = _asked_long_ago(store)
    at = time.time()
    gc._store_json(_key("progress.json"), {"naming": {"picked_at": at - 5.0, "current": gp.NAMING,
                                                      "beat_at": at - 1.0, "work": {},
                                                      "steps": {gp.NAMING: {"at": at - 5.0}}}})
    assert gp.beating(store.read("progress.json")["naming"], at) is True
    assert gp.looking(store.read("progress.json")["naming"], at) is None, (
        "a worker's record must not be read as a queued one: only one of the two may speak")
    served = await route.get_check(SID, "alice", "org-1")
    line = served["progress"]
    assert served["status"] == gc.STATUS_SCOUTED and "retry" not in served
    assert line["state"] == "running" and line["live"] is True and line.get("can_retry") is None
    assert line["current"] == "Measuring the walls and hot spots…"     # this part's own words
    assert line["elapsed_s"] == pytest.approx(5.0, abs=0.5) and asked < at


async def test_a_naming_whose_worker_stopped_beating_mid_step_is_still_reported_stopped(console):
    """READING 4, THE HALF THAT MUST NOT CHANGE. A worker killed mid-step writes no `ended_at` - it
    simply stops beating - and BEAT_STALE_S later the check is failed with its Try again. The
    queued marker is read against the same staleness so that both losses cost the same 300 s."""
    store, _queued = console
    at = time.time()
    _asked_long_ago(store, ago=gp.BEAT_STALE_S + 60.0)     # asked, picked up, then killed mid-step
    gc._store_json(_key("progress.json"),
                   {"naming": {"picked_at": at - gp.BEAT_STALE_S - 30.0, "current": gp.NAMING, "work": {},
                               "beat_at": at - gp.BEAT_STALE_S - 1.0,
                               "steps": {gp.NAMING: {"at": at - gp.BEAT_STALE_S - 30.0}}}})
    served = await route.get_check(SID, "alice", "org-1")
    assert served["status"] == gc.STATUS_FAILED and served["reason"] == gc.NAMING_STOPPED
    assert served["progress"]["can_retry"] is True


async def test_a_naming_that_ended_its_record_between_looks_would_be_called_a_dead_worker(console):
    """THE CONTROL. The record a `tracker.finish` on the hand-back path would leave, read through
    the same route: this is what the customer would be shown on every attempt, and it is why the
    tracker begins with the work instead of with the task."""
    store, _queued = console
    asked = time.time()
    gc.write_status(str(SID), gc.STATUS_SCOUTED, named=False, facts=_facts(), proposal={},
                    snapshots=[], skin_key=_key("skin.json"), source=SOURCE)
    gc.mark_naming_requested(str(SID), PURPOSE)
    gc._store_json(_key("progress.json"), {"naming": {"picked_at": asked, "steps": {}, "work": {},
                                                      "beat_at": asked, "ended_at": asked, "ok": True}})
    served = await route.get_check(SID, "alice", "org-1")
    assert served["status"] == gc.STATUS_FAILED and served["reason"] == gc.NAMING_STOPPED
    assert served["retry"] == gc.RETRY_NAMING
    line = served["progress"]
    assert line["reason"] == "The worker naming your part stopped." and line["can_retry"] is True
    # ...the step said in this part's own words (an FEA part measures walls and hot spots)
    assert line["current"].startswith("Couldn't finish")


async def test_a_dead_naming_on_a_KEPT_PREVIEW_is_a_stopped_one_too(console):
    """THE FIFTH READING, and the one the other four hid.

    `time_boxed` was an `elif` chain: a `scouted` check that is still a PREVIEW took the preview
    branch, and when its scout was neither beating nor past its deadline that branch fell straight
    to `return stored` - the naming test sat in the next `elif` and was never reached. ONE ROLL OF
    THE GEOMETRY WORKER KILLS THE SCOUT MID-STEP AND THE QUEUED NAMING TOGETHER, so `scout.json`
    keeps `preview: "running"` for good and this is exactly the state it leaves behind.

    `progress_view` then read the overdue marker as still queued - on the strength of `time_boxed`
    having failed the check first, which it had not - and told the customer their part was measured
    and the naming was on the queue, with no Try again, for as long as the scout's own deadline
    allowed. For a file big enough to get a preview, which is every file the slot contention is
    about, that is the whole wait.
    """
    store, _queued = console
    # ASKED LONG BEFORE THE LAST LOOK, which is the only shape the reader accepts: `naming_attempt`
    # drops a marker older than the ask as an earlier chain's, so a test that writes the ask after
    # the marker proves nothing about this branch.
    asked = _asked_long_ago(store, ago=900.0)
    gc.write_status(str(SID), gc.STATUS_SCOUTED, named=False, preview="running",
                    facts=_facts(), proposal={}, snapshots=[], skin_key=_key("skin.json"),
                    source=SOURCE)
    # one look landed 400 s ago and promised the next 2 s later; it never came, which is further
    # past due than a worker that stops beating is given (BEAT_STALE_S)
    looked = asked + 500.0
    gc._store_json(_key("progress.json"),
                   {"naming": {"looked_at": looked, "due_at": looked + gc.NAMING_POLL_S}})
    assert time.time() - (looked + gc.NAMING_POLL_S) > gp.BEAT_STALE_S, "the look must be past due"

    served = await route.get_check(SID, "alice", "org-1")
    assert served["status"] == gc.STATUS_FAILED, (
        "a preview whose queued naming is long overdue is the same loss as a worker that stopped, "
        f"and it was reported as {served['status']!r}")
    assert served["reason"] == gc.NAMING_STOPPED, served.get("reason")
    assert served["retry"] == gc.RETRY_NAMING, served.get("retry")
    line = served["progress"]
    assert line["can_retry"] is True, f"the customer needs the way out, not a spinner: {line}"
    assert "on the queue" not in str(line.get("note") or ""), (
        f"it may not still claim the naming is coming: {line}")
