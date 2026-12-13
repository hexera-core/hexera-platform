# Responsibility: Verify CHAT-N13 (dev, 12 Dec, session b5719080, exercise_jion): "FEA please, static stress, 2 mm on
# the whole part" was typed before the check was confirmed; the confirm's turn kept it as a note while the check was
# still measuring the part (no parts to tie the words to yet: the card's checklist "waiting"), so no reading started -
# and none started when the measurement landed: the card's poll saw the notes unread ("ready") and stopped, and the
# check's own poll had stopped at the confirm. The plan card had no size rows for 165 s, until the user's next message
# read them. Now notes the plan holds are read by themselves: kept while the part is measured, they are read the moment
# it lands; kept notes the card's own poll finds unread are read there and then.
# Boundaries: the object store is the unit tier's in-memory double; the worker queue is a recorder (no model call, no
# planning, no CAD); the database reads of the routes are replaced by the session itself.
from __future__ import annotations

import asyncio
import time
import uuid
from types import SimpleNamespace

import pytest

from meshpipeline.application import fea_check as FC
from meshpipeline.application import geometry_check as GC
from meshpipeline.application import meshing_standard_service as MSS
from meshpipeline.application import part_matches as PM
from meshpipeline.cad.fea_measure import FACT_KEY as MEASURE_KEY
from meshpipeline.contracts import geometry_check as CGC
from meshpipeline.contracts import user_notes as UN

WORDS = "FEA please, static stress, 2 mm on the whole part"
TABLE = [{"id": "Part_1", "n": "1", "name": ""}]


def _session(*, kept: bool = True, job_id=None):
    """The session after the confirm's turn: the typed words kept as note n1 and the plan made (`kept`)."""
    notes = UN.clean([UN.make(WORDS, source=UN.SOURCE_CHAT, turn=1)]) if kept else []
    return SimpleNamespace(id=str(uuid.uuid4()), user_notes=notes, request_txt="FEA static stress" if kept else None,
                           job_id=job_id, owner_id="u1", purpose="structural",
                           messages=[{"role": "user", "content": WORDS}])


def _measuring(sid):
    """The check while the FEA part is still measured: the scout kept (reused), the naming running - no parts yet."""
    GC._store_json(GC.check_object_key(sid, "scout.json"),
                   {"status": GC.STATUS_SCOUTED, "session_id": sid, "written_at": time.time(),
                    "source": {"sha256": "x"}, "facts": {"scale_to_m": 0.001}})


def _landing(sid) -> dict:
    """The naming's result: the part measured (its parts kept for the checklist) and the stage's sizing under way."""
    return {"source": {"sha256": "x"}, "named": True,
            "facts": {"scale_to_m": 0.001, MEASURE_KEY: {"measured": True, "basis": "cad",
                                                         PM.PARTS_KEY: {"table": TABLE, "route": PM.ROUTE_FEA}},
                      FC.PLAN_FACT_KEY: {"sizing": True, "token": "t1", "until": time.time() + 600}}}


def _key(s):
    return PM.key_of(PM.notes_of(s.user_notes, s.request_txt), TABLE)


@pytest.fixture()
def queued(monkeypatch):
    got: list[dict] = []
    monkeypatch.setattr(CGC, "enqueue_part_words", lambda **kw: got.append(kw) or True)

    async def _no_standard(*a, **k):
        return None
    monkeypatch.setattr(MSS, "for_reading", _no_standard)
    return got


def _confirm_turn(s):
    """The confirm's turn ends with the kept-notes read (api/v1/chat._read_kept_notes)."""
    from meshpipeline.api.v1 import chat as CHAT
    asyncio.run(CHAT._read_kept_notes(s, "u1", None))


# 1. the session's own order: typed, confirmed while the part is measured, measured - read with no message

def test_notes_kept_while_the_part_is_measured_are_read_the_moment_it_lands(queued):
    s = _session()
    _measuring(s.id)
    _confirm_turn(s)
    assert PM.view(s)["status"] == "waiting" and not queued     # nothing to tie the words to yet: nothing read
    # the naming lands (the part measured, its sizing under way) - no message from the user
    landed = GC._land_named(s.id, _landing(s.id), {})
    assert landed["status"] == GC.STATUS_READY
    assert len(queued) == 1, queued                             # was: nothing until the user's next message
    assert queued[0]["key"] == _key(s) and queued[0]["owner_id"] == "u1" and queued[0]["session_id"] == s.id
    assert [n["text"] for n in queued[0]["user_notes"]] == [WORDS]
    # the card's checklist is being read: the console's poll keeps asking (and the sizing re-cost, N8, follows)
    assert PM.view(s)["status"] == "reading"
    # read once: a later landing (the full reading merged, a re-sizing) reads nothing again
    GC._land_named(s.id, _landing(s.id), {})
    assert len(queued) == 1


def test_the_cards_own_poll_reads_kept_notes_it_finds_unread(queued, monkeypatch):
    """The part was measured after the confirm's turn kept the notes, and nothing was kept to read them then (the race
    of b5719080 the other way round): the card's own poll starts the reading - the poll goes on while it is read."""
    from meshpipeline.api.v1 import geometry as G
    s = _session()
    GC.write_status(s.id, GC.STATUS_READY, **_landing(s.id))
    assert PM.view(s)["status"] == "ready" and not queued      # unread: was where the card's poll stopped

    async def _owned(*a, **k):
        return s
    monkeypatch.setattr(G, "_owned_session", _owned)
    got = asyncio.run(G.get_check_parts(uuid.UUID(s.id), owner_id="u1", organization_id="o1"))
    assert got["status"] == "reading", got
    assert len(queued) == 1 and queued[0]["key"] == _key(s)


def test_a_part_measured_while_the_notes_were_being_kept_is_read_at_once(queued):
    """The card said "waiting" a moment before the naming landed: the notes kept after it are read there and then."""
    s = _session()
    _measuring(s.id)
    shown = PM.view(s)
    assert shown["status"] == "waiting"
    GC.write_status(s.id, GC.STATUS_READY, **_landing(s.id))
    got = PM.read_kept(s, owner_id="u1", shown=shown)
    assert got["status"] == "reading" and len(queued) == 1


# 2. nothing read that is not the plan's to read

@pytest.mark.parametrize("session", [_session(kept=False), _session(job_id="job-1")],
                         ids=["typed before the plan is made", "a run dispatched"])
def test_words_the_plan_does_not_hold_are_never_read_by_themselves(queued, session):
    _measuring(session.id)
    assert PM.read_kept(session, owner_id="u1") in ({"status": "waiting"}, None)
    assert PM._read(session.id, PM.OWED) is None
    GC._land_named(session.id, _landing(session.id), {})
    assert not queued


def test_a_landing_with_nothing_owed_reads_nothing(queued):
    s = _session()
    _measuring(s.id)
    GC._land_named(s.id, _landing(s.id), {})
    assert not queued and not PM.read_owed(s.id)


def test_the_owed_notes_are_in_the_privacy_sweep():
    from pathlib import Path

    from meshpipeline.application import privacy_service
    assert "_pm.OWED" in Path(privacy_service.__file__).read_text(encoding="utf-8")
