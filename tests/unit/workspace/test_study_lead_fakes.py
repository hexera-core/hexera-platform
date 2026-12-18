# Responsibility: The fakes package 05's tests run on: an in-memory study engine shaped as package 04's study_service
#   (spec 5.3), an in-memory ledger, store and registry, and a lead session - so the lead's tools, hooks and the region
#   swarm are tested with no network, no mesher and no Opus.
from __future__ import annotations

import importlib
import json
import sys
import types
from typing import Any


# ------------------------------------------------------------------------------------------------ the registry
def _install_registry() -> types.ModuleType:
    """The real engineer/ws_registry when package 00's seam has landed, else a stand-in with its names."""
    try:
        return importlib.import_module("meshpipeline.engineer.ws_registry")
    except ImportError:
        pass
    mod = types.ModuleType("meshpipeline.engineer.ws_registry")
    mod.tools, mod.hooks, mod.prompts, mod.cards = {}, {}, [], []

    def tool(spec, *, lists=("talk",), roles=("lead",)):
        def deco(fn):
            mod.tools[spec["function"]["name"]] = (spec, fn, lists, roles)
            return fn
        return deco

    def hook(name):
        def deco(fn):
            mod.hooks.setdefault(name, []).append(fn)
            return fn
        return deco

    mod.tool, mod.hook = tool, hook
    mod.prompt = lambda text, *, roles=("lead",): mod.prompts.append(text)
    mod.emit_card = lambda sid, card: mod.cards.append((sid, card))
    mod.emit_view = lambda sid, show: None
    mod.run_hooks = lambda name, *a: [fn(*a) for fn in mod.hooks.get(name, [])]
    mod.load_all = lambda: None
    sys.modules[mod.__name__] = mod
    import meshpipeline.engineer as pkg
    pkg.ws_registry = mod
    return mod


REGISTRY = _install_registry()


class FakeRegistry:
    def __init__(self):
        self.cards: list[tuple[str, dict]] = []

    def emit_card(self, session_id, card):
        self.cards.append((session_id, card))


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
    """Package 04's study_service as spec 5.3 names it, in memory. `results` decides each reserved build's record."""

    def __init__(self, ledger: FakeLedger, *, at_once: int = 8, seconds_per_build: float = 300.0):
        self.ledger = ledger
        self.studies: dict[str, dict[str, Any]] = {}
        self.briefs: dict[str, list[list[dict]]] = {}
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
                             "started_at": f"2026-12-17T13:{50 + self._n:02d}:00Z", "ended_at": None,
                             "_session": session_id}
        self.briefs[sid] = []
        return dict(self.studies[sid])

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
            number = self.ledger.reserve(st["_session"], study_id, n, b)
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
        return [b for b in self.ledger.builds.values() if b.get("study_id") == study_id and b.get("round") == round_n]


WORDS = {"passed": "Passed", "notes": "Passed with notes", "not_delivered": "Not delivered",
         "building": "Building", "stopped": "Stopped"}


class FakeLedger:
    def __init__(self):
        self.builds: dict[int, dict[str, Any]] = {}
        self.next = 1

    def add(self, number=None, **fields):
        number = number or self.next
        self.next = max(self.next, number + 1)
        self.builds[number] = {"number": number, "id": f"b{number}", "job_id": f"j{number}", "status": "passed",
                               "status_words": "Passed", "facts": {}, "checks": [], "summary": "", "pictures": [],
                               **fields}
        if "status" in fields and "status_words" not in fields:
            self.builds[number]["status_words"] = WORDS.get(fields["status"], fields["status"])
        return number

    def reserve(self, session_id, study_id, round_n, brief):
        n = self.add(status="building", status_words="Building", study_id=study_id, round=round_n,
                     parent=brief.get("parent"), _brief=brief)
        return n

    def finish(self, number, *, status="passed", facts=None, checks=None, summary="", pictures=None):
        words = WORDS[status]
        self.builds[number].update(status=status, status_words=words, facts=dict(facts or {}),
                                   checks=list(checks or []), summary=summary, pictures=list(pictures or []))

    def get_build(self, session_id, number):
        b = self.builds.get(int(number))
        return None if b is None else {k: v for k, v in b.items() if not k.startswith("_")}


def check(name, field, op, limit, value):
    from meshpipeline.application.study_pick import meets
    if value is None:
        return {"name": name, "field": field, "op": op, "limit": limit, "value": None, "result": "not_measured",
                "measure": None}
    return {"name": name, "field": field, "op": op, "limit": limit, "value": value,
            "result": "passed" if meets(value, op, limit) else "failed", "measure": None}


class Session:
    def __init__(self, session_id="s1", text="", context=None, role="lead"):
        self.session_id, self.role, self.brief = session_id, role, None
        self.t = {"text": text, "context": context or {}}

    def says(self, text, context=None):
        self.t = {"text": text, "context": context or {}}
        return self


class Lead:
    """Everything a test drives: the ports bound, the wake turns and notices seen."""

    def __init__(self):
        from meshpipeline.application import study_lead as LEAD
        self.LEAD = LEAD
        self.ledger = FakeLedger()
        self.engine = FakeEngine(self.ledger)
        self.registry = FakeRegistry()
        self.store = FakeStore()
        self.woken: list[tuple[str, str]] = []
        self.notices: list[tuple[str, str]] = []
        self.busy = False
        LEAD.set_ports(engine=self.engine, ledger=self.ledger, registry=self.registry, store=self.store,
                       waker=lambda sid, text: self.woken.append((sid, text)) or True,
                       busy=lambda sid: self.busy, notifier=lambda sid, words: self.notices.append((sid, words)))

    def close(self):
        self.LEAD.set_ports(engine=None, ledger=None, registry=None, store=None, waker=None, busy=None,
                            notifier=None)
