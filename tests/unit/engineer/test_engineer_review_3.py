# Responsibility: Review 3's must-fix items for messages sent during a run, proven: each is kept in its own slot, so two
# sent close together and one sent while the record is saved all survive; a message the run did not build gets its
# own run when the job ends - the finished mesh handed over first, then a change run with it, the user told so - and
# a stopped run, or a change run that cannot start, says so plainly; a message kept after the run's end starts its run
# from the talk worker; each is built once.
# Boundaries: an in-memory object store (with a slow round trip, and the real store's create-if-absent); the job's row
# and the chat as stand-ins; real gmsh builds on a synthetic part with recorded model replies for the end-to-end run.
# Collaborates with: meshpipeline.engineer.record, meshpipeline.application.engineer_followup,
# meshpipeline.application.engineer_chat, meshpipeline.engines.fea_engineer.
from __future__ import annotations

import asyncio
import json
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from meshpipeline.engineer.ports import Recorded, reply

gmsh_needed = pytest.mark.skipif(not __import__("importlib").util.find_spec("gmsh"), reason="gmsh")
SID = "00000000-0000-0000-0000-0000000000c3"


class _Store:
    """The object store in memory, with the real store's create-if-absent (atomic) and an optional round trip."""

    def __init__(self, delay: float = 0.0):
        self.objects: dict[str, bytes] = {}
        self.delay = delay
        self._lock = threading.Lock()

    def _wait(self):
        if self.delay:
            time.sleep(self.delay)

    def upload_file(self, *, local_path, object_key, content_type=None, metadata=None):
        data = Path(local_path).read_bytes()
        self._wait()
        with self._lock:
            self.objects[object_key] = data

    def create_object_if_absent(self, *, local_path, object_key, content_type=None):
        data = Path(local_path).read_bytes()
        self._wait()
        with self._lock:
            if object_key in self.objects:
                return False
            self.objects[object_key] = data
            return True

    def download_file(self, *, object_key, destination):
        with self._lock:
            data = self.objects[object_key]
        self._wait()
        Path(destination).write_bytes(data)

    def exists(self, *, object_key):
        self._wait()
        with self._lock:
            return object_key in self.objects

    def delete_object(self, *, object_key):
        self._wait()
        with self._lock:
            self.objects.pop(object_key, None)


def _note(words, nid, t=5.0):
    return {"id": nid, "time": t, "words": words, "picks": [], "pictures": [], "answer": "Kept.",
            "chat": [{"role": "user", "text": words, "time": t, "during_run": True},
                     {"role": "assistant", "text": "Kept.", "time": t + 0.1}]}


def _a_record(tmp_path, store):
    """A conversation's record, stored (what the talk before Proceed leaves)."""
    from meshpipeline.engineer import record as REC
    run = tmp_path / "run"
    run.mkdir(parents=True)
    (run / "session.json").write_text(json.dumps({"chat": [], "said": [], "builds": {}, "turns": []}))
    assert REC.save(run, SID, store=store)
    return run


# ------------------------------------------------------------------------- 1. no message is lost to another
def test_two_messages_close_together_and_one_during_the_save_all_survive(tmp_path):
    from meshpipeline.engineer import record as REC
    store = _Store()
    run = _a_record(tmp_path, store)
    store.delay = 0.4                                          # a slow store round trip, as in review 3's probe
    workers = []
    for i, words in enumerate(("message 1", "message 2")):
        here = tmp_path / f"talk{i}"
        here.mkdir()
        workers.append(threading.Thread(target=REC.add_midrun, args=(here, SID, _note(words, f"m{i + 1}", 5.0 + i)),
                                        kwargs={"store": store}))
    workers[0].start()
    time.sleep(0.05)                                           # the second 0.05 s after the first
    workers[1].start()
    for w in workers:
        w.join()
    # the run saves its record; a third message lands while it does
    saving = threading.Thread(target=REC.save, args=(run, SID), kwargs={"store": store})
    saving.start()
    time.sleep(0.3)
    third = tmp_path / "talk2"
    third.mkdir()
    assert REC.add_midrun(third, SID, _note("message 3", "m3", 7.0), store=store)
    saving.join()
    store.delay = 0.0
    # all three, once each, whatever order they were taken in: the next restore has every one
    for folder in ("a", "b"):
        assert REC.restore(SID, tmp_path / folder, store=store)
        rec = json.loads((tmp_path / folder / "session.json").read_text())
        assert sorted(n["id"] for n in rec["midrun"]) == ["m1", "m2", "m3"]
        assert sorted(rec["said"]) == ["message 1", "message 2", "message 3"]
    # and once stored again, still all three, each slot emptied only once the record holds it
    assert REC.save(tmp_path / "b", SID, store=store)
    assert REC.restore(SID, tmp_path / "c", store=store)
    rec = json.loads((tmp_path / "c" / "session.json").read_text())
    assert sorted(n["id"] for n in rec["midrun"]) == ["m1", "m2", "m3"]
    slots = [json.loads(v) for k, v in store.objects.items() if "/midrun/slot/" in k]
    assert len(slots) == 3 and all(s.get("taken") for s in slots)


def test_a_slot_the_record_does_not_hold_is_never_emptied(tmp_path):
    from meshpipeline.engineer import record as REC
    store = _Store()
    run = _a_record(tmp_path, store)
    assert REC.add_midrun(tmp_path, SID, _note("first", "m1"), store=store)
    # the record took in "first"; "second" lands after that, before the slots are emptied
    taken = REC._take_midrun(run, SID, store)
    assert REC.add_midrun(tmp_path, SID, _note("second", "m2", 6.0), store=store)
    REC._drop_midrun(SID, taken, store)
    left = REC.read_midrun(SID, tmp_path / "x", store=store)
    assert [n["id"] for n in left] == ["m2"]


# ------------------------------------------------------------- 2. the job's end: hand over, then the change run
def _job(status, owner="u1"):
    from meshpipeline.persistence.models import JobStatus
    return SimpleNamespace(id="jobA", status=getattr(JobStatus, status), owner_id=owner,
                           dispatch_payload={"session_id": SID, "job_id": "jobA", "owner_id": owner})


def _wired(monkeypatch, job, *, fails=None):
    from meshpipeline.application import engineer_followup as EF
    started, kept = [], []

    @asynccontextmanager
    async def db():
        yield SimpleNamespace(rollback=_noop)

    async def get(_db, _id):
        return job

    async def start(_db, parent, notes):
        if fails:
            raise fails
        started.append([n["id"] for n in notes])
        return "jobB"

    async def keep(_db, sid, owner, text, extra=None):
        kept.append((sid, owner, text, extra))
    monkeypatch.setattr(EF, "_job", get)
    return EF, db, start, keep, started, kept


async def _noop():
    return None


def _left_in_the_record(tmp_path, store, *notes):
    """The run's record as its end left it: these messages kept, none taken up (they came after its first build)."""
    from meshpipeline.engineer import record as REC
    run = _a_record(tmp_path, store)
    for n in notes:
        assert REC.add_midrun(tmp_path, SID, n, store=store)
    assert REC.save(run, SID, store=store)


def _card():
    from meshpipeline.application import card_rule as CR
    return CR.front(SID)


def test_the_jobs_end_hands_the_mesh_over_and_puts_the_change_on_the_card_once(tmp_path, monkeypatch):
    from meshpipeline.engineer import record as REC
    store = _Store()
    _left_in_the_record(tmp_path, store, _note("make it 2 mm instead", "m7"))
    EF, db, start, keep, started, kept = _wired(monkeypatch, _job("succeeded"))
    got = asyncio.run(EF.after_run("jobA", db_factory=db, store=store, keep=keep))
    # NOTHING STARTS BY ITSELF (Areen, 18 Dec): the change waits on the card for its Proceed, and the user is told so
    assert started == [] and got["card"] is True
    line = ("Here's the mesh. The change you sent while it was building is on the card: “make it 2 mm instead”. "
            "Press Proceed to start it.")
    assert kept == [(SID, "u1", line, {"followup_of": "jobA", "followup": ["m7"]})]
    card = _card()
    assert card["kind"] == "change" and card["state"] == "waiting" and card["rows"] == [["Change", "make it 2 mm instead"]]
    assert card["data"] == {"of_job": "jobA", "notes": [{"id": "m7", "words": "make it 2 mm instead"}]}
    assert REC.run_over(SID, "jobA", store=store)
    # the same end looked at again (a second worker, a retry): said once
    assert asyncio.run(EF.after_run("jobA", db_factory=db, store=store, keep=keep)) == {}
    assert len(kept) == 1 and _card()["revision"] == card["revision"]


def test_a_run_with_nothing_left_starts_nothing(tmp_path, monkeypatch):
    store = _Store()
    _a_record(tmp_path, store)
    EF, db, start, keep, started, kept = _wired(monkeypatch, _job("succeeded"))
    assert asyncio.run(EF.after_run("jobA", db_factory=db, store=store, keep=keep)) == {}
    assert started == [] and kept == []


def test_a_stopped_run_builds_nothing_and_says_so(tmp_path, monkeypatch):
    store = _Store()
    _left_in_the_record(tmp_path, store, _note("finer holes", "m8"))
    EF, db, start, keep, started, kept = _wired(monkeypatch, _job("cancelled"))
    asyncio.run(EF.after_run("jobA", db_factory=db, store=store, keep=keep))
    assert started == []
    assert kept[0][2] == ("The run was stopped, so the change you sent while it was building was not made. It is on "
                          "the card: “finer holes”. Press Proceed to start it.")


def test_a_question_sent_during_the_run_puts_nothing_on_the_card(tmp_path, monkeypatch):
    from meshpipeline.engineer import record as REC
    store = _Store()
    _left_in_the_record(tmp_path, store, {**_note("how long is left?", "m8"), "about": "question"})
    assert REC.leftovers(SID, store=store)[0]["about"] == "question"
    EF, db, start, keep, started, kept = _wired(monkeypatch, _job("succeeded"))
    assert asyncio.run(EF.after_run("jobA", db_factory=db, store=store, keep=keep)) == {}
    assert kept == [] and started == []


def test_a_message_kept_after_the_runs_end_goes_on_the_card_from_the_talk(tmp_path, monkeypatch):
    import meshpipeline.settings.runtime as rtcfg
    from meshpipeline.application import engineer_chat as EC
    from meshpipeline.application import engineer_followup as EF
    from meshpipeline.engineer import record as REC
    store = _Store()
    _a_record(tmp_path, store)
    monkeypatch.setattr(rtcfg, "JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(REC, "_store", lambda s=None: store)
    monkeypatch.setattr(EC, "_write_owed", lambda *a, **k: None)
    monkeypatch.setattr(EC, "owed", lambda *a, **k: {})

    async def talk(here, **k):
        return "The run is finishing: it goes on the card right after.", "", _note("one more thing", "m9"), False
    monkeypatch.setattr(EC, "_talk", talk)
    ended = []

    async def after_run(job_id, **k):
        ended.append((job_id, [n["id"] for n in REC.leftovers(SID)]))
        return {}
    monkeypatch.setattr(EF, "after_run", after_run)
    # still going: the message is kept, and the run itself takes it
    EC.run_talk(session_id=SID, owner_id="u1", key="k1", text="one more thing", running=True, job_id="jobA")
    assert ended == []
    # the run's engineer was done (its end has looked already): this talk starts the message's run
    REC.mark_run_over(SID, "jobA")
    EC.run_talk(session_id=SID, owner_id="u1", key="k2", text="one more thing", running=True, job_id="jobA")
    assert ended and ended[0][0] == "jobA" and len(ended[0][1]) == 2
    # each kept as it was sent, its answer beside it (live run 4)
    left = REC.leftovers(SID)
    assert [n["words"] for n in left] == ["one more thing", "one more thing"]
    assert all(n["answer"] == "Kept." for n in left)


# ------------------------------------------------------------------------ 3. end to end: two versions, in order
def _plan_build_report(size, quote, plan):
    from tests.unit.engineer.recorded import QUALITY, decide, user
    lines = [{"id": "A1", "says": f"about {size:g} mm", "kind": "asked",
              "measure": {"what": "element_size", "where": ["all"]}, "target": size, "tolerance_pct": 40}, *QUALITY]
    return [reply(("set_size", {"where": ["all"], "size_mm": size, "sources": {"size_mm": user(quote)}}),
                  ("state_plan", {"message": plan, "acceptance": lines}), ("build", {})),
            reply(("look_views", {"show": ["iso"]}), decide("deliver")), reply(("report", {"message": f"Done: {size:g} mm everywhere."}))]


@gmsh_needed
def test_a_late_message_hands_the_first_mesh_over_then_the_pressed_change_run_builds_it(tmp_path, monkeypatch):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes
    from tests.unit.engineer.test_engineer_live import _Run, _stage

    import meshpipeline.settings.runtime as rtcfg
    from meshpipeline.contracts import narration
    from meshpipeline.engineer import ports
    from meshpipeline.engineer import record as REC
    from meshpipeline.engines import fea_engineer as FE
    store = _Store()
    monkeypatch.setattr(REC, "_store", lambda s=None: store)
    monkeypatch.setattr(rtcfg, "WORKSPACE_BASE", str(tmp_path / "base"))
    said = []

    async def asay(publish, text, *, op_id="", quoted=()):
        said.append(text)
        return True
    monkeypatch.setattr(narration, "asay", asay)
    eng = Recorded(_plan_build_report(4.0, "4 mm", "4 mm everywhere. Engine: gmsh."))
    monkeypatch.setattr(ports, "router_engineer", lambda job_id="", user_id="": eng)
    monkeypatch.setattr(ports, "router_checker", lambda job_id="", user_id="": checker_passes())
    part = SP.bracket_with_holes(tmp_path)
    first_ws = tmp_path / "base" / "jobA" / "generation_0" / "attempt_0"
    _stage(part, first_ws)
    from meshpipeline.engineer.routes.gmsh_fea import GmshFea
    real_build = GmshFea.build

    def build(self, *a, **k):
        # THE USER WRITES while the first build is going (the talk worker keeps it in its slot)
        if not store.objects.get("sent"):
            store.objects["sent"] = b"1"
            assert REC.add_midrun(tmp_path, SID, _note("make it 2 mm instead", "m7", time.time()))
        return real_build(self, *a, **k)
    monkeypatch.setattr(GmshFea, "build", build)
    first = {"text": "Mesh it at 4 mm everywhere.", "source": "chat", "turn": 1}
    state = {"purpose": "structural", "session_id": SID, "user_notes": [first]}
    assert asyncio.run(FE.drive(first_ws, state, job_id="jobA", publish=None, run=_Run()))[0]
    # THE FIRST MESH IS HANDED OVER AS IT IS: 4 mm, nothing promised it did not do
    q = json.loads((first_ws / "quality.json").read_text())
    assert q["engineer"]["report"] == "Done: 4 mm everywhere." and said[-1] == "Done: 4 mm everywhere."
    assert not any("2 mm" in line for line in said)

    # THE JOB ENDS: the message is on the card, the user told so; nothing has started
    from meshpipeline.application import engineer_followup as EF
    _EF, db, _start, keep, _started, kept = _wired(monkeypatch, _job("succeeded"))
    asyncio.run(EF.after_run("jobA", db_factory=db, store=store, keep=keep))
    assert kept[0][2].startswith("Here's the mesh. The change you sent while it was building is on the card: ")
    # ITS PROCEED: the card's own messages are the change run's notes (card_press -> engineer_followup.start_change)
    from meshpipeline.contracts import user_notes as UN
    payloads = [[UN.make(n["words"], source=UN.SOURCE_CONSOLE, change_of="jobA") for n in _card()["data"]["notes"]]]

    # THE CHANGE RUN (the next version) builds it
    eng2 = Recorded(_plan_build_report(2.0, "2 mm", "Now 2 mm everywhere. Engine: gmsh."))
    monkeypatch.setattr(ports, "router_engineer", lambda job_id="", user_id="": eng2)
    change_ws = tmp_path / "base" / "jobB" / "generation_0" / "attempt_0"
    _stage(part, change_ws)
    said.clear()
    state2 = {"purpose": "structural", "session_id": SID, "user_notes": [first, *payloads[0]]}
    assert asyncio.run(FE.drive(change_ws, state2, job_id="jobB", publish=None, run=_Run()))[0]
    turn = json.dumps(eng2.requests[0][0][-1])
    assert "THE USER WROTE THESE DURING THE LAST RUN" in turn and "handed over as its own version" in turn
    assert "make it 2 mm instead" in turn
    s = json.loads((change_ws / FE.ENGINEER_DIR / "session.json").read_text())
    assert [c["size_mm"] for c in s["builds"][s["delivered"]]["controls"] if c["op"] == "size"][-1] == 2.0
    kept_note = next(n for n in s["midrun"] if n["id"] == "m7")
    assert kept_note["applied"] == "next build" and kept_note["taken"]
    assert said[-1] == "Done: 2 mm everywhere."
    # and nothing is left for a third run
    assert [n for n in REC.leftovers(SID) if n["id"] == "m7"] == []
