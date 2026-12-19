# Responsibility: What package 05's tests add to package 00's fakes (tests/unit/workspace/conftest.py: fake_session,
#   fake_ledger): an in-memory study engine shaped as package 04's study_service (README 5.3; 04 has not landed), an
#   in-memory object store, and a Lead harness that binds them and catches every card push - so the lead's tools, hooks
#   and the region swarm are tested with no network, no mesher and no Opus. The registry is the real one.
from __future__ import annotations

import json
from typing import Any


# ------------------------------------------------------------------------------------------------ the store
class FakeStore:
    def __init__(self):
        self.data: dict[str, bytes] = {}

    def exists(self, *, object_key):
        return object_key in self.data

    def get_bytes(self, *, object_key):
        return self.data[object_key]

    def put_json(self, key, data):
        self.data[key] = json.dumps(data).encode()


# ------------------------------------------------------------------------------------------------ the engine
class FakeEngine:
    """Package 04's study_service as README 5.3 names it, in memory, on package 00's in-memory ledger."""

    def __init__(self, ledger: Any, *, at_once: int = 8, seconds_per_build: float = 300.0):
        self.ledger = ledger
        self.studies: dict[str, dict[str, Any]] = {}
        self.briefs: dict[str, list[list[dict]]] = {}
        self.brief_of: dict[int, dict] = {}
        self.calls: list[tuple] = []
        self.at_once, self.per = at_once, seconds_per_build
        self._n = 0

    def create_study(self, session_id, *, kind, name, aim, limits, vary, worker_mode, plan, budget_builds,
                     card_numbers):
        self._n += 1
        sid = f"st_{self._n}"
        self.calls.append(("create_study", budget_builds))
        self.studies[sid] = {"id": sid, "kind": kind, "name": name, "status": "waiting_proceed", "aim": aim,
                             "limits": list(limits), "vary": list(vary), "worker_mode": worker_mode, "plan": plan,
                             "budget": {"builds": budget_builds, "used": 0}, "estimate": None,
                             "card_numbers": list(card_numbers), "best": None, "rounds": [],
                             "started_at": f"2026-12-17T13:{10 + self._n:02d}:00Z", "ended_at": None,
                             "_session": session_id}
        self.briefs[sid] = []
        return dict(self.get_study(sid))

    def estimate(self, session_id, *, builds, engine):
        waves = -(-builds // self.at_once)
        return {"seconds": waves * self.per, "at_once": self.at_once}

    def start_round(self, study_id, *, why, briefs):
        st = self.studies[study_id]
        if st["budget"]["used"] + len(briefs) > st["budget"]["builds"]:
            raise AssertionError("the engine was asked past the budget")
        st["status"] = "running"
        n = len(st["rounds"]) + 1
        workers = []
        for b in briefs:
            number = self.ledger.reserve_build(st["_session"], parent=b.get("parent"), study_id=study_id, round=n,
                                               started_by="opus", worker_mode=b.get("mode"), engine="gmsh")
            self.brief_of[number] = b
            workers.append({"build": number, "state": "working", "doing": "", "step": None, "of": None,
                            "status": None, "numbers": {}, "since": None})
        st["budget"]["used"] += len(briefs)
        st["rounds"].append({"n": n, "why": why, "workers": workers})
        self.briefs[study_id].append(list(briefs))
        return {"n": n, "why": why, "workers": workers}

    def get_study(self, study_id):
        st = self.studies.get(study_id)
        return None if st is None else {k: v for k, v in st.items() if not k.startswith("_")}

    def list_studies(self, session_id):
        return [self.get_study(k) for k, v in self.studies.items() if v["_session"] == session_id]

    def end_study(self, study_id, *, best, status="ended"):
        st = self.studies[study_id]
        st["status"], st["best"], st["ended_at"] = status, best, "2026-12-17T15:00:00Z"
        return self.get_study(study_id)

    def stop_study(self, study_id):
        self.studies[study_id]["status"] = "stopped"

    def round_results(self, study_id, round_n):
        sid = self.studies[study_id]["_session"]
        return [b for b in self.ledger.list_builds(sid, study_id=study_id) if b.round == round_n]


def check(name, field, op, limit, value):
    from meshpipeline.application.study_pick import meets
    if value is None:
        return {"name": name, "field": field, "op": op, "limit": limit, "value": None, "result": "not_measured",
                "measure": None}
    return {"name": name, "field": field, "op": op, "limit": limit, "value": value,
            "result": "passed" if meets(value, op, limit) else "failed", "measure": None}


def says(session, words, context=None):
    """The turn as engineer/session.py keeps it: the message's words and its Context (integration decision 4)."""
    session.t = {"mode": "talk", "running": False, "phase": "talk", "words": words, "context": dict(context or {})}
    return session


class Lead:
    """Everything a test drives: package 05's ports bound to the fakes, the cards pushed, the wakes and notices seen."""

    def __init__(self, ledger, session, monkeypatch):
        from meshpipeline.application import study_lead as LEAD
        from meshpipeline.contracts import chat_push
        self.LEAD = LEAD
        self.ledger = ledger
        self.s = session
        self.sid = session.session_id
        self.engine = FakeEngine(ledger)
        self.store = FakeStore()
        self.pushed: list[tuple[str, str, dict]] = []
        self.woken: list[tuple[str, str]] = []
        self.notices: list[tuple[str, str]] = []
        self.busy = False
        monkeypatch.setattr(chat_push, "publish_event",
                            lambda sid, status, body: self.pushed.append((sid, status, body)))
        LEAD.set_ports(engine=self.engine, store=self.store,
                       waker=lambda sid, text: self.woken.append((sid, text)) or True,
                       busy=lambda sid: self.busy, notifier=lambda sid, words: self.notices.append((sid, words)))

    @property
    def cards(self) -> list[dict]:
        return [body["card"] for _sid, status, body in self.pushed if status == "card"]

    def finish(self, number, *, status="passed", facts=None, checks=None, summary="", pictures=None):
        self.ledger.finish_build(self.sid, number, status=status, facts=dict(facts or {}), checks=list(checks or []),
                                 summary=summary, pictures=list(pictures or []))

    def add(self, *, facts=None, checks=None, status="passed", engine="gmsh"):
        n = self.ledger.reserve_build(self.sid, parent=None, study_id=None, round=None, started_by="user",
                                      worker_mode=None, engine=engine)
        self.finish(n, status=status, facts=facts, checks=checks)
        return n

    def press(self, study_id: str) -> dict:
        """The study card's Proceed (application/card_press._start_study): its first round, under the press's grant."""
        from meshpipeline.application import card_rule as CR
        from meshpipeline.contracts import start_gate
        row = CR.front(str(self.sid)) or {}
        # (a second press of an approved card claims nothing: the study itself refuses to start twice)
        on_card = str(row.get("ref") or "") == str(study_id) and row.get("state") == CR.WAITING
        if on_card:
            assert CR.claim(str(self.sid), row["id"], row["revision"])[0] == CR.OK
        with start_gate.pressed(start_gate.CARD, session_id=str(self.sid), card_id="c_1", revision=1, kind="study",
                                ref=str(study_id)):
            got = self.LEAD.start_first_round(str(self.sid), str(study_id))
        if on_card:
            CR.started(str(self.sid), row["id"], {"study_id": str(study_id)})
        return got

    def facts(self, number) -> dict:
        return dict(self.ledger.get_build(self.sid, number).facts)

    def close(self):
        self.LEAD.set_ports(engine=None, store=None, waker=None, busy=None, notifier=None)
