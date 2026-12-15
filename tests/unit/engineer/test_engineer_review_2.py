# Responsibility: Review 2's must-fix items for the engineer, proven: a reply with an unchecked number is never sent in
# part (the record-only reply goes instead); nothing can be set while a run is going; a message sent during a run - the
# words, a pasted picture and the engineer's answer - reaches the record when the run ends, and the next turn takes it
# up.
# Boundaries: real gmsh scenes on a synthetic part; recorded model replies; an in-memory object store.
# Collaborates with: meshpipeline.engineer.session, meshpipeline.engineer.record, meshpipeline.artifact_keys.
from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

import pytest

from meshpipeline.engineer.ports import Recorded, reply

gmsh_needed = pytest.mark.skipif(not __import__("importlib").util.find_spec("gmsh"), reason="gmsh")
SID = "00000000-0000-0000-0000-0000000000b2"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24          # bytes only: kept and handed on, never decoded here


class _Store:
    """The object store, in memory: the four calls the record makes."""

    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def upload_file(self, *, local_path, object_key, content_type=None, metadata=None):
        self.objects[object_key] = Path(local_path).read_bytes()

    def download_file(self, *, object_key, destination):
        Path(destination).write_bytes(self.objects[object_key])

    def exists(self, *, object_key):
        return object_key in self.objects

    def delete_object(self, *, object_key):
        self.objects.pop(object_key, None)


def _with_a_delivered_mesh(s):
    s.s["builds"] = {"b1": {"elements": 22398, "controls": [], "turn": 1}}
    s.s["delivered"] = "b1"
    s.s["turns"] = [{"delivered": "b1", "builds": ["b1"]}]


# ------------------------------------------------------------------------------------- 1. no partial replies
@gmsh_needed
def test_a_reply_with_an_unchecked_number_is_never_sent_in_part(tmp_path):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, session
    bad = reply(("reply", {"message": "Use 1.75 mm everywhere.\nThis is finer than the default, approx. 2.5x the "
                                      "count.\nIt should be fine."}))
    s = session(tmp_path, SP.two_blocks(tmp_path), Recorded([bad, bad, bad]), checker_passes())
    _with_a_delivered_mesh(s)
    out = asyncio.run(s.talk("what size would you use?"))
    # none of it: the reply built from the record only, whole
    assert out.messages == [s._record_reply()], out.messages
    assert "fine" not in out.messages[0] and "22,398" in out.messages[0]


@gmsh_needed
def test_a_question_with_an_unchecked_number_is_never_sent_in_part(tmp_path):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, session
    bad = reply(("ask_user", {"question": "Use 1.75 mm everywhere. It should be fine. Shall I?"}))
    s = session(tmp_path, SP.two_blocks(tmp_path), Recorded([bad, bad, bad]), checker_passes())
    out = asyncio.run(s.talk("make it good"))
    said = " ".join(out.messages)
    assert "1.75" not in said and "fine" not in said and "Shall I" not in said, said
    assert said == "Could you say a little more about what you want from the mesh?"


# ------------------------------------------------------------------------------- 2. during a run: one voice
@gmsh_needed
def test_nothing_can_be_set_while_a_run_is_going(tmp_path):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, session, user
    eng = Recorded([
        reply(("set_size", {"where": ["all"], "size_mm": 2.0, "sources": {"size_mm": user("2 mm")}})),
        reply(("reply", {"message": "The run is still going. Your 2 mm is kept for the change after it."})),
    ])
    s = session(tmp_path, SP.two_blocks(tmp_path), eng, checker_passes())
    out = asyncio.run(s.talk("also 2 mm everywhere please", running=True))
    tool = [m for m in eng.requests[1][0] if m.get("role") == "tool"][-1]
    assert "a run is going" in tool["content"] and "refused" in tool["content"]
    assert s.s["controls"] == []                                   # nothing set: nothing to throw away
    assert out.messages == ["The run is still going. Your 2 mm is kept for the change after it."]


@gmsh_needed
def test_a_message_sent_during_a_run_reaches_the_record_and_the_next_turn_takes_it_up(tmp_path):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, session

    from meshpipeline.artifact_keys import engineer_midrun_key
    from meshpipeline.engineer import record as REC
    cad = SP.two_blocks(tmp_path)
    store = _Store()
    # the run's own folder, with the record as the talk before Proceed left it
    run = session(tmp_path / "w_run", cad, Recorded([]), checker_passes())
    run._ensure_scene()
    run.save()
    assert REC.save(run.dir, SID, store=store)

    # ANOTHER WORKER, while the run goes: the record as it stands, one read-only turn, the message kept beside it
    mid = tmp_path / "w_mid"
    assert REC.restore(SID, mid / "run", store=store)
    answer = "The run is still going. Finer holes are kept for the change after it."
    m = session(mid, cad, Recorded([reply(("reply", {"message": answer}))]), checker_passes())
    asyncio.run(m.talk("also make the holes finer", running=True,
                       images=[{"name": "holes.png", "mime": "image/png", "data": PNG}]))
    note = m.midrun_note()
    assert note["words"] == "also make the holes finer" and note["answer"] == answer and note["pictures"]
    assert REC.add_midrun(m.dir, SID, note, store=store)
    assert store.exists(object_key=engineer_midrun_key(SID))
    shutil.rmtree(mid)

    # THE RUN ENDS: its save takes the message in, and the side object goes
    run.save()
    assert REC.save(run.dir, SID, store=store)
    assert not store.exists(object_key=engineer_midrun_key(SID))

    # THE NEXT TURN, on any worker: the chat, the words, the picture and the answer are in the record, in time order
    nxt = tmp_path / "w_next"
    assert REC.restore(SID, nxt / "run", store=store)
    rec = json.loads((nxt / "run" / "session.json").read_text(encoding="utf-8"))
    said = [(c["role"], c["text"]) for c in rec["chat"]]
    assert ("user", "also make the holes finer") in said and ("assistant", answer) in said
    assert [c.get("time") or 0 for c in rec["chat"]] == sorted(c.get("time") or 0 for c in rec["chat"])
    kept = rec["midrun"][0]
    assert kept["words"] == "also make the holes finer" and kept["answer"] == answer
    assert (nxt / "run" / "pictures" / kept["pictures"][0]).read_bytes() == PNG
    assert "also make the holes finer" in rec["said"]

    eng = Recorded([reply(("reply", {"message": "Noted: finer holes, as you asked during the run."}))])
    n = session(nxt, cad, eng, checker_passes())
    asyncio.run(n.talk("ok, what next?"))
    first = eng.requests[0][0][-1]["content"]
    text = first[0]["text"] if isinstance(first, list) else first
    assert "WHILE THE LAST RUN WAS GOING" in text and "also make the holes finer" in text and answer in text
    assert isinstance(first, list) and any(p.get("type") == "image_url" for p in first)   # their picture again
    assert n.s["midrun"][0]["taken"]
    # taken up once: the turn after does not take it up again
    eng2 = Recorded([reply(("reply", {"message": "Sure."}))])
    n.engineer = eng2
    asyncio.run(n.talk("thanks"))
    again = eng2.requests[0][0][-1]["content"]
    assert "WHILE THE LAST RUN WAS GOING" not in (again if isinstance(again, str) else again[0]["text"])


@gmsh_needed
def test_a_message_sent_after_the_runs_save_stays_beside_the_record_until_the_next_save(tmp_path):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, session

    from meshpipeline.artifact_keys import engineer_midrun_key
    from meshpipeline.engineer import record as REC
    store = _Store()
    run = session(tmp_path / "w_run", SP.two_blocks(tmp_path), Recorded([]), checker_passes())
    run._ensure_scene()
    run.save()
    assert REC.save(run.dir, SID, store=store)
    note = {"id": "m1", "time": 1.0, "words": "one more thing", "picks": [], "pictures": [], "answer": "Kept.",
            "chat": [{"role": "user", "text": "one more thing", "time": 1.0},
                     {"role": "assistant", "text": "Kept.", "time": 1.1}]}
    assert REC.add_midrun(run.dir, SID, note, store=store)
    # a restore takes it in (the record not yet stored again: the side object stays), each note once
    for folder in ("a", "b"):
        assert REC.restore(SID, tmp_path / folder, store=store)
        rec = json.loads((tmp_path / folder / "session.json").read_text(encoding="utf-8"))
        assert [n["id"] for n in rec["midrun"]] == ["m1"] and rec["said"].count("one more thing") == 1
    assert store.exists(object_key=engineer_midrun_key(SID))
    assert REC.save(tmp_path / "b", SID, store=store)
    assert not store.exists(object_key=engineer_midrun_key(SID))
    assert REC.restore(SID, tmp_path / "c", store=store)
    rec = json.loads((tmp_path / "c" / "session.json").read_text(encoding="utf-8"))
    assert [n["id"] for n in rec["midrun"]] == ["m1"]


# ------------------------------------------ 2b. nothing thrown away: a message sent during a run is applied
def _note(words, nid="m9"):
    return {"id": nid, "time": 5.0, "words": words, "picks": [], "pictures": [],
            "answer": "Kept: it goes into this mesh.",
            "chat": [{"role": "user", "text": words, "time": 5.0, "during_run": True},
                     {"role": "assistant", "text": "Kept: it goes into this mesh.", "time": 5.1}]}


def _plan_build_report(size, quote, plan):
    from tests.unit.engineer.recorded import QUALITY, decide, user
    lines = [{"id": "A1", "says": f"about {size:g} mm", "kind": "asked",
              "measure": {"what": "element_size", "where": ["all"]}, "target": size, "tolerance_pct": 40}, *QUALITY]
    return [reply(("set_size", {"where": ["all"], "size_mm": size, "sources": {"size_mm": user(quote)}}),
                  ("state_plan", {"message": plan, "acceptance": lines}), ("build", {})),
            reply(decide("deliver")), reply(("report", {"message": f"Done: {size:g} mm everywhere."}))]


@gmsh_needed
def test_a_message_sent_before_the_first_build_goes_into_this_mesh(tmp_path):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, session
    eng = Recorded(_plan_build_report(8.0, "8 mm", "8 mm everywhere. Engine: gmsh."))
    s = session(tmp_path, SP.two_blocks(tmp_path), eng, checker_passes())
    s.s["said"] = ["Mesh it at 4 mm everywhere."]
    box = [[_note("make it 8 mm instead")]]
    calls = []

    def inbox():
        calls.append(1)
        return box.pop() if box else []
    s.inbox = inbox
    told = []

    async def on_say(line):
        told.append(line)
    s.on_say = on_say
    out = asyncio.run(s.turn("Mesh it at 4 mm everywhere."))
    # the engineer had the message before it set anything, and built what it asks
    first = eng.requests[0][0][-1]["content"]
    assert "THE USER WROTE DURING THIS RUN" in first and "make it 8 mm instead" in first
    assert s.s["builds"][out.delivered]["controls"][0]["size_mm"] == 8.0
    # the user was told it goes into this mesh, before the plan line
    assert told[0] == "Your message is going into this mesh: “make it 8 mm instead”."
    # in the record: their words, the chat in time order, the note marked as applied to this build
    kept = s.s["midrun"][0]
    assert kept["id"] == "m9" and kept["applied"] == "this build" and kept["taken"]
    assert "make it 8 mm instead" in s.s["said"] and "m9" in s.s["midrun_merged"]
    assert ("user", "make it 8 mm instead") in [(c["role"], c["text"]) for c in s.s["chat"]]
    # read only while the plan could still change: not once the first build locked it
    assert len(calls) == 1


@gmsh_needed
def test_a_message_that_comes_after_the_build_started_gets_its_own_build_straight_away(tmp_path, monkeypatch):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes
    from tests.unit.engineer.test_engineer_live import _Run, _stage

    from meshpipeline.contracts import narration
    from meshpipeline.engineer import ports
    from meshpipeline.engineer import record as REC
    from meshpipeline.engines import fea_engineer as FE
    said = []

    async def asay(publish, text, *, op_id="", quoted=()):
        said.append(text)
        return True
    monkeypatch.setattr(narration, "asay", asay)
    eng = Recorded(_plan_build_report(4.0, "4 mm", "4 mm everywhere. Engine: gmsh.")
                   + _plan_build_report(2.0, "2 mm", "Now 2 mm everywhere. Engine: gmsh."))
    monkeypatch.setattr(ports, "router_engineer", lambda job_id="", user_id="": eng)
    monkeypatch.setattr(ports, "router_checker", lambda job_id="", user_id="": checker_passes())
    monkeypatch.setattr(REC, "restore", lambda *a, **k: False)
    saved = []
    monkeypatch.setattr(REC, "save", lambda folder, sid, **k: saved.append(sid) or True)
    late = [_note("make it 2 mm instead", "m7")]

    def read_midrun(sid, folder, skip=(), **k):
        # it comes once the first build is under way (the plan already locked)
        if (Path(folder) / "builds" / "b1").exists() and late and late[0]["id"] not in set(skip):
            return [late.pop()]
        return []
    monkeypatch.setattr(REC, "read_midrun", read_midrun)
    ws = tmp_path / "ws"
    _stage(SP.bracket_with_holes(tmp_path), ws)
    state = {"purpose": "structural", "session_id": SID,
             "user_notes": [{"text": "Mesh it at 4 mm everywhere.", "source": "chat", "turn": 1}]}
    ok, _marker, _outcome = asyncio.run(FE.drive(ws, state, job_id="j7", publish=None, run=_Run()))
    assert ok and saved == [SID]
    # told, in order: the first mesh's report, then that a new build starts with their message, then its report
    i = said.index("Your message came after this mesh's build had started, so a new build starts with it now: "
                   "“make it 2 mm instead”.")
    assert "Done: 4 mm everywhere." in said[:i] and said[-1] == "Done: 2 mm everywhere."
    # the second build used their words, and it is the mesh delivered
    s = json.loads((ws / FE.ENGINEER_DIR / "session.json").read_text())
    assert len(s["turns"]) == 2 and s["delivered"] == "b2"
    assert [c["size_mm"] for c in s["builds"]["b2"]["controls"] if c["op"] == "size"][-1] == 2.0
    second = eng.requests[3][0]
    assert any("THE USER WROTE THESE DURING THE LAST RUN" in json.dumps(m) for m in second)
    assert s["midrun"][0]["applied"] == "next build" and "make it 2 mm instead" in s["said"]
    assert json.loads((ws / "fea_passes.json").read_text())["build"] == s["delivered"]
