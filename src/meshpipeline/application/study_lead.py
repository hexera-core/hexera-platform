# Responsibility: THE LEAD OPUS'S SIDE OF THE GOAL LOOP (spec 6.2-6.3, 6.8, F10): the "Start a study?" card with code's
#   estimate, a round of builds handed to package 04's study engine one brief per point, the lead woken with each round's
#   results, best by aim among builds that pass every check, and the study's end.
# Owns: the card's rows (filled from the study record, never typed by Opus), the budget cap before a round is started,
#   the wake after each round (a talk turn of kind "study round" in the user's own chat) and the turn input it carries
#   (the round's results and pictures, through the turn_context hook), the end of a study with its facts for the
#   closing, and the small lead state per study (which session it belongs to, which rounds woke the lead, the planned
#   regions of a region swarm).
# Boundaries: Opus decides every choice - what to build, what to vary, when to stop, which build is best, what to plot
#   and compare. Code measures, proposes defaults as facts, caps and carries out. Nothing runs before the user's Proceed
#   on the card (application/card_press: no words start it). One bad round, build or hook never ends a study: it is logged and said, and the study goes on.
#   Workers are package 04's (application/study_service.py); the chat turn is package 02's (application/engineer_chat).
# Collaborates with: engineer/ws_tools/study_lead.py and engineer/ws_tools/region_swarm.py (the lead's tools and the
#   hooks), application/study_pick.py (best by aim), engineer/region_swarm.py (the overlap check),
#   application/study_service.py (create_study, estimate, start_round, get_study, end_study, round_results),
#   engineer/ws_registry.py (emit_card), application/engineer_chat.py (ask: the wake turn).
from __future__ import annotations

import inspect
import json
import logging
import math
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from meshpipeline.application import study_pick as PICK

logger = logging.getLogger(__name__)

#: the worker modes a study may give its workers (contract 8.4 worker_mode). EVERY BUILD LOOKS AND FIXES (Areen, 19 Dec):
#: "fix" is the default; "as_set" (build once, no fix) only when the user's own words ask for untouched meshes
MODES = ("fix", "free", "as_set")
DEFAULT_MODE = "fix"
#: the most numbers a study's swarm card shows per finished build (spec 6.4: "the 2-3 numbers that matter")
MAX_CARD_NUMBERS = 4
#: the turn kind of the lead's wake after a round (spec F10: "a talk turn of kind 'study round'")
WAKE_KIND = "study round"
#: what the woken turn's message says (Opus reads it as the turn's message; the results come in the turn input)
WAKE_TEXT = ("Study round {n} of “{name}” has finished. (Started by Hexera, not typed by the user. If the results "
             "are not in this turn's input, an earlier turn took them: read them with look_study.)")
ENDED_TEXT = "The study “{name}” was stopped. (Started by Hexera, not typed by the user.)"


class Refused(Exception):
    """A lead tool call code will not carry out, with the plain reason Opus reads."""


# ------------------------------------------------------------------------------------------------------------ ports
_ports: dict[str, Any] = {}


def set_ports(**ports: Any) -> None:
    """Tests (and nothing else) swap a port: engine, ledger, registry, store, waker, busy, notifier. None restores."""
    for k, v in ports.items():
        if v is None:
            _ports.pop(k, None)
        else:
            _ports[k] = v


def engine() -> Any:
    """Package 04's study engine (application/study_service.py)."""
    if "engine" in _ports:
        return _ports["engine"]
    from meshpipeline.application import study_service
    return study_service


def ledger() -> Any:
    """Package 00's build ledger (application/build_ledger.py)."""
    if "ledger" in _ports:
        return _ports["ledger"]
    from meshpipeline.application import build_ledger
    return build_ledger


def registry() -> Any:
    if "registry" in _ports:
        return _ports["registry"]
    from meshpipeline.engineer import ws_registry
    return ws_registry


def store() -> Any:
    if "store" in _ports:
        return _ports["store"]
    from meshpipeline.contracts.object_storage import get_object_store
    return get_object_store()


# ------------------------------------------------------------------------------------------------- the lead's state
def _study_key(study_id: str) -> str:
    return f"studies/{study_id}/lead.json"


def _session_key(session_id: str) -> str:
    from meshpipeline.artifact_keys import engineer_chat_key
    return engineer_chat_key(str(session_id), "study_lead.json")


def _read(key: str) -> dict[str, Any]:
    s = store()
    try:
        if not s.exists(object_key=key):
            return {}
        got = json.loads(s.get_bytes(object_key=key))
        return got if isinstance(got, dict) else {}
    except Exception:  # noqa: BLE001 - read as empty; said in the log
        logger.warning("study lead: state %s was not read", key, exc_info=True)
        return {}


def _write(key: str, data: dict[str, Any]) -> None:
    import tempfile
    from pathlib import Path
    s = store()
    if hasattr(s, "put_json"):            # (the tests' in-memory store)
        s.put_json(key, data)
        return
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "state.json"
        p.write_text(json.dumps(data, default=str), encoding="utf-8")
        s.upload_file(local_path=p, object_key=key, content_type="application/json")


def study_meta(study_id: str) -> dict[str, Any]:
    return _read(_study_key(study_id))


def _save_meta(study_id: str, meta: dict[str, Any]) -> None:
    _write(_study_key(study_id), meta)


def session_state(session_id: str) -> dict[str, Any]:
    got = _read(_session_key(session_id))
    got.setdefault("studies", [])
    got.setdefault("pending", [])
    return got


def _save_session(session_id: str, state: dict[str, Any]) -> None:
    _write(_session_key(session_id), state)


# ------------------------------------------------------------------------------------------------------- words
#: how the card and the turn input name a field (contract 8.3 Field labels); a key not here is said from its own name
LABELS = {
    "cells": ("Cells", ""), "nodes": ("Nodes", ""), "worst_shape": ("Worst shape", ""),
    "under_floor": ("Elements under the floor", ""), "base_size_mm": ("Base size", "mm"), "growth": ("Growth", ""),
    "layers": ("Layers", ""), "first_layer_mm": ("First layer", "mm"), "size_min_mm": ("Smallest element", "mm"),
    "size_median_mm": ("Median element", "mm"), "size_max_mm": ("Largest element", "mm"),
    "layer_cover_pct": ("Layer cover", "%"), "y_plus_est_max": ("y+ estimate", ""),
    "cad_gap_max_mm": ("Distance to the CAD", "mm"), "cells_across_min": ("Cells across thin walls", ""),
}
_UNITS = (("_mm", "mm"), ("_pct", "%"), ("_s", "s"), ("_deg", "°"))
_OP_WORDS = {"<=": "≤", ">=": "≥", "<": "<", ">": ">", "==": "="}


def label(field: str) -> tuple[str, str]:
    """(label, unit) of a fact key."""
    if field in LABELS:
        return LABELS[field]
    unit, name = "", str(field)
    for suffix, u in _UNITS:
        if name.endswith(suffix):
            unit, name = u, name[: -len(suffix)]
            break
    words = name.replace("_", " ").strip()
    return (words[:1].upper() + words[1:]) if words else str(field), unit


def number(v: Any) -> str:
    """A number as the card shows it: 3.4 M, 12,400, 0.23, 1.2."""
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(float(v)):
        return str(v)
    x = float(v)
    if abs(x) >= 1e6:
        return f"{x / 1e6:.3g} M"
    if abs(x) >= 1e4:
        return f"{x:,.0f}"
    if x == int(x):
        return str(int(x))
    return f"{x:.3g}"


def value_words(field: str, v: Any) -> str:
    unit = label(field)[1]
    n = number(v)
    return f"{n} {unit}" if unit else n


def aim_words(aim: dict[str, Any] | None) -> str:
    if not aim:
        return ""
    name = label(str(aim.get("field") or ""))[0]
    how = "as high as possible" if str(aim.get("better") or "high") == "high" else "as low as possible"
    tol = aim.get("tolerance")
    return f"{name}, {how}" + (f" (within {number(tol)})" if tol not in (None, "") else "")


def limit_words(limits: list[dict[str, Any]]) -> str:
    out = []
    for lim in limits or []:
        f = str(lim.get("field") or "")
        out.append(f"{label(f)[0]} {_OP_WORDS.get(str(lim.get('op')), str(lim.get('op')))} "
                   f"{value_words(f, lim.get('value'))}")
    return " · ".join(out)


def vary_words(vary: list[dict[str, Any]]) -> str:
    out = []
    for v in vary or []:
        f = str(v.get("field") or "")
        name, unit = label(f)
        lo, hi = number(v.get("from")), number(v.get("to"))
        out.append(f"{name} {lo} – {hi}" + (f" {unit}" if unit else ""))
    return " · ".join(out)


MODE_WORDS = {"fix": "Each build is looked at and its bad spots fixed",
              "free": "Free: change anything to meet the limits, bad spots fixed",
              "as_set": "As you asked: each build once, untouched; bad spots stay as they are"}


def as_set_refused(said: Any) -> str:
    """"" when an as_set study may be made: the user's own words asking for untouched meshes are given (the tool
    checks they are this message's); else the refusal in words."""
    if not str(said or "").strip():
        return ("as_set needs `as_set_said`: the user's own words asking for untouched, build-once meshes. Without "
                "them every build looks at its mesh and fixes its bad spots: use 'fix' (the default) or 'free'")
    return ""


def budget_said(first: int, budget: int, what: str = "builds") -> str:
    """THE BUDGET IN WORDS for Opus's message (Areen, 19 Dec: a budget of 5 was never said): the first round, and the
    builds past it when there are any."""
    spare = int(budget) - int(first)
    head = f"{int(first)} {what}" if what != "builds" else f"{int(first)} build{'' if first == 1 else 's'} first"
    if spare <= 0:
        return head
    return f"{head}, plus up to {spare} more build{'' if spare == 1 else 's'}"


def time_words(seconds: Any) -> str:
    try:
        s = float(seconds)
    except (TypeError, ValueError):
        return ""
    if not math.isfinite(s) or s <= 0:
        return ""
    if s < 60:
        return "under a minute"
    m = int(round(s / 60.0))
    if m < 60:
        return f"about {m} min"
    h, m = divmod(m, 60)
    return f"about {h} h" + (f" {m} min" if m else "")


def budget_words(budget: int, estimate: dict[str, Any] | None) -> str:
    out = f"{budget} build" + ("" if budget == 1 else "s")
    est = estimate or {}
    t = time_words(est.get("seconds"))
    if t:
        out += f" · {t}"
        if est.get("at_once"):
            out += f" ({int(est['at_once'])} at once)"
    return out


def study_card(study: dict[str, Any]) -> dict[str, Any]:
    """THE "START A STUDY?" CARD (F10), every row from the study record."""
    rows = [["Name", str(study.get("name") or "")]]
    if study.get("aim"):
        rows.append(["Aim", aim_words(study["aim"])])
    if study.get("limits"):
        rows.append(["Limits", limit_words(study["limits"])])
    if study.get("vary"):
        rows.append(["Vary", vary_words(study["vary"])])
    rows.append(["Workers", MODE_WORDS.get(str(study.get("worker_mode")), str(study.get("worker_mode")))])
    budget = study.get("budget") or {}
    rows.append(["Budget", budget_words(int(budget.get("builds") or 0), study.get("estimate"))])
    if study.get("plan"):
        rows.append(["First", str(study["plan"])])
    from meshpipeline.application import card_rule as CR
    return {"kind": "study", "ref": study.get("id"), "title": CR.title("study", str(study.get("name") or "")),
            "rows": [r for r in rows if r[1]], "more": 0, "buttons": ["proceed"]}


# ---------------------------------------------------------------------------------------------------- reading
def _dict(x: Any) -> dict[str, Any]:
    return PICK.as_dict(x)


def running_study(session_id: str) -> str:
    """The name of a study or family of this part that is building now; "" when none is (one that only waits for its
    Proceed is a card, not work going). An engine that cannot be read is logged and taken as none."""
    try:
        rows = [_dict(s) for s in engine().list_studies(str(session_id)) or []]
    except Exception:  # noqa: BLE001 - said in the log
        logger.warning("study lead: the part's studies were not read - session=%s", session_id, exc_info=True)
        return ""
    going = [s for s in rows if s.get("status") == "running"]
    return str(going[-1].get("name") or going[-1].get("id")) if going else ""


def get_study(study_id: str) -> dict[str, Any]:
    try:
        got = engine().get_study(str(study_id))
    except Exception as exc:  # noqa: BLE001 - said plainly
        raise Refused(f"there is no study {study_id!r} on this part") from exc
    if got is None:
        raise Refused(f"there is no study {study_id!r} on this part")
    return _dict(got)


def current_study(session_id: str, study_id: str | None = None, *, kind: str | None = None) -> dict[str, Any]:
    """The study a lead tool means: the one named, else this part's latest open study (of `kind` when given)."""
    if study_id:
        st = get_study(study_id)
        meta = study_meta(st["id"])
        if meta.get("session_id") and meta["session_id"] != str(session_id):
            raise Refused(f"study {study_id!r} belongs to another part")
        return st
    try:
        studies = [_dict(s) for s in engine().list_studies(str(session_id)) or []]
    except Exception:  # noqa: BLE001 - from the lead's own list
        logger.info("study lead: list_studies failed - session=%s", session_id, exc_info=True)
        studies = [get_study(s) for s in reversed(session_state(session_id)["studies"][-5:])]
    open_ = [s for s in studies if s.get("status") in ("waiting_proceed", "running")
             and (kind is None or s.get("kind") == kind)]
    if not open_:
        raise Refused("this part has no open study" + (f" of kind {kind}" if kind else "")
                      + ": propose one first")
    return max(open_, key=lambda s: str(s.get("started_at") or ""))


def study_builds(study: dict[str, Any]) -> list[dict[str, Any]]:
    """Every build of the study's rounds, from the study engine's round results."""
    out: list[dict[str, Any]] = []
    for r in study.get("rounds") or []:
        n = _dict(r).get("n")
        try:
            out.extend(_dict(b) for b in engine().round_results(study["id"], int(n)) or [])
        except Exception:  # noqa: BLE001 - a round that cannot be read is said
            logger.warning("study lead: round %s of %s was not read", n, study.get("id"), exc_info=True)
    return out


# ------------------------------------------------------------------------------------------------ propose
#: the keys package 04's Study contract takes (extra keys are refused there): `step` and `log` of a vary item are the
#: sampler's hints only (look_sample_points), never sent to the engine
AIM_KEYS = ("field", "better", "tolerance")
LIMIT_KEYS = ("field", "op", "value")
VARY_KEYS = ("field", "from", "to")


def contract_rows(rows: Any, keys: tuple[str, ...]) -> list[dict[str, Any]]:
    """Each row with only the contract's keys (a row that is not a mapping is dropped)."""
    return [{k: r[k] for k in keys if k in r} for r in (rows or []) if isinstance(r, dict)]


@contextmanager
def engine_says() -> Iterator[None]:
    """The study engine's own refusal (StudyError) or a shape it does not take (a validation error) said to Opus in
    plain words as a refusal, never raised out of the tool."""
    try:
        yield
    except Refused:
        raise
    except Exception as exc:  # noqa: BLE001 - sorted below; anything else is raised as it is
        if type(exc).__name__ in ("StudyError", "StudyNotFound"):
            raise Refused(str(exc)) from exc
        errors = getattr(exc, "errors", None)
        if callable(errors):
            try:
                parts = [".".join(str(x) for x in e.get("loc", ())) + ": " + str(e.get("msg", "")) for e in errors()]
            except Exception:  # noqa: BLE001
                parts = []
            raise Refused("the study engine did not take this: " + "; ".join(parts[:3] or [str(exc)[:200]])) \
                from exc
        raise


def _engine_extras(fn: Any, **kw: Any) -> dict[str, Any]:
    """The optional arguments `fn` takes, set ones only (04's create_study takes engine and user_cells)."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return {}
    return {k: v for k, v in kw.items() if v is not None and k in params}


def propose(session_id: str, *, name: str, aim: dict[str, Any] | None, limits: list[dict[str, Any]],
            vary: list[dict[str, Any]], worker_mode: str, plan: str, budget: int, card_numbers: list[str],
            engine_name: str | None = None, kind: str = "study", meta: dict[str, Any] | None = None,
            user_cells: int | None = None, points: list[dict[str, Any]] | None = None,
            as_set_said: str = "") -> dict[str, Any]:
    """create_study, code's estimate added, the card put up. Nothing runs before the card's Proceed, which starts
    `points` as the first round (start_first_round). `user_cells`: the cell count
    the user typed, only when they typed one (04's cell ceiling lets builds past its own limit only then).
    `worker_mode` left empty is "fix"; "as_set" needs `as_set_said` (the user's own words, checked by the tool)."""
    worker_mode = str(worker_mode or "").strip() or DEFAULT_MODE
    if worker_mode not in MODES:
        raise Refused(f"worker_mode must be one of {', '.join(MODES)}")
    if worker_mode == "as_set" and as_set_refused(as_set_said):
        raise Refused(as_set_refused(as_set_said))
    try:
        budget = int(budget)
    except (TypeError, ValueError) as exc:
        raise Refused("budget is the number of builds the study may use, a whole number") from exc
    if budget < 1:
        raise Refused("budget must be at least 1 build")
    if not str(name or "").strip():
        raise Refused("give the study a short name the user will recognise")
    if aim and not aim.get("field"):
        raise Refused("aim needs the field it aims at")
    nums = [str(k) for k in card_numbers or []][:MAX_CARD_NUMBERS]
    first = [brief(dict(p), {"worker_mode": worker_mode, "card_numbers": nums}) for p in points or []]
    if len(first) > budget:
        raise Refused(f"the first round has {len(first)} builds, more than the budget of {budget}")
    eng = engine()
    aim_row = contract_rows([aim], AIM_KEYS)[0] if isinstance(aim, dict) and aim else None
    with engine_says():
        study = _dict(eng.create_study(str(session_id), kind=kind, name=str(name).strip(), aim=aim_row,
                                       limits=contract_rows(limits, LIMIT_KEYS), vary=contract_rows(vary, VARY_KEYS),
                                       worker_mode=worker_mode, plan=str(plan or ""), budget_builds=budget,
                                       card_numbers=nums,
                                       **_engine_extras(eng.create_study, engine=engine_name, user_cells=user_cells)))
    est: dict[str, Any] | None = None
    try:
        est = dict(eng.estimate(str(session_id), builds=budget, engine=engine_name) or {})
    except Exception:  # noqa: BLE001 - the card goes without a time, said so
        logger.warning("study lead: no estimate - session=%s", session_id, exc_info=True)
    if est and not study.get("estimate"):
        study["estimate"] = {k: est[k] for k in ("seconds", "at_once") if k in est}
    card = study_card(study)
    if first:
        card["rows"].append(["First round", f"{len(first)} build{'' if len(first) == 1 else 's'} at once"])
    adopt(str(session_id), study["id"], kind, first_round=first,
          **({"as_set_said": str(as_set_said).strip()} if worker_mode == "as_set" else {}), **(meta or {}))
    try:
        registry().emit_card(str(session_id), card)
    except Exception:  # noqa: BLE001 - the study stands; the card is in the result for Opus to say
        logger.warning("study lead: the study card was not sent - session=%s", session_id, exc_info=True)
    # ONE LIVE CARD (Areen, 18 Dec): it says this now; what it said before is replaced
    from meshpipeline.application import card_rule as CR
    replaced = CR.put_up(str(session_id), "study", study["id"], card["title"], rows=card["rows"], what=CR.finger(first))
    return {"study": study["id"], "status": study.get("status") or "waiting_proceed", "card": card,
            **({"estimate": study["estimate"]} if study.get("estimate") else {"estimate": "not measured"}),
            **({"replaced": [r.get("title") for r in replaced]} if replaced else {}),
            "budget_words": budget_said(len(first), budget), "spare": max(0, budget - len(first)),
            "say": say_words(worker_mode, budget_said(len(first), budget)),
            "next": f"Nothing has started: {CR.PRESS_ONLY}. The press starts the first round; you are woken when it "
                    "ends."}


def say_words(mode: str, budget: str) -> str:
    """What Opus's message must say about a study or family it just put on the card: the budget in words, and, when
    the user asked for untouched meshes, that bad spots stay."""
    out = f"Say the budget in words in your message: \"{budget}\"."
    if mode == "as_set":
        out += " Say plainly that, as they asked, each mesh is built once and its bad spots stay as they are."
    else:
        out += " Each build is looked at and its bad spots fixed; you may say so."
    return out


def adopt(session_id: str, study_id: str, kind: str, **meta: Any) -> None:
    """The lead's own state for a study or family it has put on the card: which chat its rounds wake, what its press
    starts."""
    _save_meta(study_id, {"session_id": str(session_id), "kind": kind, "woken": [], "closed": False,
                          "created": time.time(), **meta})
    state = session_state(session_id)
    state["studies"] = [*[s for s in state["studies"] if s != study_id], study_id][-50:]
    _save_session(session_id, state)


def reopened(session_id: str, study_id: str) -> None:
    """A FAMILY OR STUDY THE LEAD HAD ENDED TAKES MORE BUILDS (its card's press, application/version_service): its next
    round wakes this chat again, as any open study's does, and its end is the lead's once more."""
    meta = study_meta(study_id) or {"session_id": str(session_id), "woken": []}
    meta = {**meta, "session_id": str(session_id), "closed": False, "replaced": False}
    meta.pop("stopped_by_user", None)
    _save_meta(study_id, meta)
    state = session_state(session_id)
    state["studies"] = [*[s for s in state["studies"] if s != study_id], study_id][-50:]
    _save_session(session_id, state)


def latest_family(session_id: str) -> str | None:
    """This part's newest family the lead put on the card, open or finished: the one "add one more to the family"
    means."""
    for sid in reversed(session_state(session_id)["studies"]):
        if (study_meta(sid) or {}).get("kind") == "family":
            return sid
    return None


# ------------------------------------------------------------------------------------------------ the user's words
def turn_words(session: Any) -> tuple[str, dict[str, Any]]:
    """This turn's message and its context (contract 8.3 Context), from the turn record."""
    t = getattr(session, "t", None)
    if t is None:
        return "", {}

    def get(k: str) -> Any:
        return t.get(k) if isinstance(t, dict) else getattr(t, k, None)
    text = get("text") or get("message") or get("words") or ""
    ctx = get("context") or {}
    try:
        ctx = _dict(ctx)
    except Exception:  # noqa: BLE001
        ctx = {}
    return str(text or ""), ctx


# ------------------------------------------------------------------------------------------------------ rounds
def brief(point: dict[str, Any], study: dict[str, Any]) -> dict[str, Any]:
    """One worker's brief (study_service.WorkerBrief) from the lead's point. A point builds untouched (as_set) only in
    a study the user asked to be untouched."""
    mode = str(point.get("mode") or study.get("worker_mode") or DEFAULT_MODE)
    if mode not in MODES:
        raise Refused(f"a point's mode must be one of {', '.join(MODES)}")
    if mode == "as_set" and study.get("worker_mode") != "as_set":
        raise Refused("as_set is only for a study the user asked to be untouched; every other build looks at its mesh "
                      "and fixes its bad spots: give 'fix' or 'free', or leave mode out")
    commands = point.get("commands")
    if not isinstance(commands, list):
        raise Refused("each point needs `commands`: the full engineer commands its worker starts from")
    from meshpipeline.application import build_commands as BC
    # (a command written as a tool call is read as the command that tool adds; one that can't be read is refused,
    # never built at the engine's defaults - lab study run 19 Dec, "not carried out (op None)")
    commands, bad = BC.as_commands(commands)
    if bad:
        raise Refused(BC.not_read(bad))
    out = {"commands": commands, "mode": mode,
           "report": list(point.get("report") or study.get("card_numbers") or []),
           "parent": _int(point.get("parent")), "rework_of": _int(point.get("rework_of")),
           "note": str(point.get("note") or "")}
    return out


def _int(v: Any) -> int | None:
    if v in (None, ""):
        return None
    try:
        return int(str(v).lstrip("#"))
    except (TypeError, ValueError) as exc:
        raise Refused(f"{v!r} is not a build number") from exc


def start_round(session: Any, study: dict[str, Any], briefs: list[dict[str, Any]], why: str) -> dict[str, Any]:
    """The next round of a study the user approved: one brief per point, never past the approved budget. The first
    round is not Opus's to start: the card's Proceed starts it (start_first_round)."""
    from meshpipeline.application import card_rule as CR
    if study.get("status") == "waiting_proceed":
        raise Refused(f"the study has not started: {CR.PRESS_ONLY}. To change it, call propose_study again")
    return _round(str(session.session_id), study, briefs, why)


def start_first_round(session_id: str, study_id: str) -> dict[str, Any]:
    """THE STUDY CARD'S PROCEED WAS PRESSED (application/card_press, under its grant): the first round exactly as it was
    put on the card - a region swarm's, its planned trials."""
    study = get_study(study_id)
    meta = study_meta(study["id"])
    if study.get("status") != "waiting_proceed" or str(meta.get("session_id") or session_id) != str(session_id):
        raise Refused(f"the study is {str(study.get('status') or 'gone').replace('_', ' ')}; ask for it again")
    if study.get("kind") == "region_swarm":
        from meshpipeline.engineer.ws_tools import region_swarm as SW
        got = _round(str(session_id), study, SW.trial_briefs(study), str(study.get("plan") or ""))
        SW.trials_started(study)
        return got
    return _round(str(session_id), study, list(meta.get("first_round") or []), str(study.get("plan") or ""))


def _round(sid: str, study: dict[str, Any], briefs: list[dict[str, Any]], why: str) -> dict[str, Any]:
    if study.get("status") not in ("waiting_proceed", "running"):
        if study_meta(study["id"]).get("replaced"):
            raise Refused("this study's card was replaced by a newer card before it started; it can never start. "
                          "Only the card in front can start")
        raise Refused(f"the study has {study.get('status')}; propose a new one to build more")
    if not briefs:
        raise Refused("a round needs at least one point")
    budget = _dict(study.get("budget") or {})
    left = int(budget.get("builds") or 0) - int(budget.get("used") or 0)
    if len(briefs) > left:
        raise Refused(f"{len(briefs)} builds would pass the approved budget: {left} of "
                      f"{int(budget.get('builds') or 0)} left. Pick fewer points, or end the study.")
    with engine_says():
        rnd = _dict(engine().start_round(study["id"], why=str(why or ""), briefs=briefs))
    numbers = [w.get("build") for w in (_dict(x) for x in rnd.get("workers") or []) if w.get("build") is not None]
    meta = study_meta(study["id"])
    if not meta:
        meta = {"session_id": sid, "kind": study.get("kind"), "woken": [], "closed": False}
    meta.setdefault("rounds", []).append(int(rnd.get("n") or 0))
    _save_meta(study["id"], meta)
    round_card(sid, study, int(rnd.get("n") or 0), len(briefs))
    return {"study": study["id"], "round": rnd.get("n"), "builds": numbers,
            "budget": {"builds": int(budget.get("builds") or 0), "used": int(budget.get("used") or 0) + len(briefs)},
            "next": "The workers build now. You are woken with the results when every build of the round is done. "
                    "Say nothing more this turn beyond one short line."}


def round_card(session_id: str, study: dict[str, Any], n: int, workers: int) -> bool:
    """THE SWARM CARD'S PLACE IN THE CHAT (spec 6.4, strict time order): a `study` card with the round's number, sent
    the moment the round starts, so the chat (live and on reload) draws each round's card where its round began. The
    card's live rows come from the study and worker pushes. Sent only when the contract's Card carries `round`
    (asked of package 00); False when it was not sent."""
    from meshpipeline.contracts import workspace as W
    if "round" not in W.Card.model_fields:
        logger.info("study lead: the round card waits for Card.round in the contract - study=%s round=%s",
                    study.get("id"), n)
        return False
    from meshpipeline.application import card_rule as CR
    title = (CR.title("family" if study.get("kind") == "family" else "study", str(study.get("name") or ""))
             + f" · round {n} · {workers} worker" + ("" if workers == 1 else "s"))
    try:
        registry().emit_card(str(session_id), {"kind": "study", "ref": study.get("id"), "round": n, "title": title})
        return True
    except Exception:  # noqa: BLE001 - the round runs; the card is drawn from the study read
        logger.warning("study lead: the round card was not sent - study=%s", study.get("id"), exc_info=True)
        return False


# ------------------------------------------------------------------------------------------ the round's facts
def _miss_words(j: dict[str, Any], limits: list[dict[str, Any]]) -> str:
    """What a delivered build misses, in words: a study limit named with its bar (the build itself may have passed its
    own checks), a check of the build's own by name, a number not measured."""
    by_field = {str(lim.get("field")): lim for lim in limits or []}
    said = [f"misses the study's limit {limit_words([by_field[n]])}" if n in by_field else f"fails its check {n}"
            for n in j["failed"]]
    said += [f"{label(n)[0].lower() if n in LABELS else n} not measured" for n in j["not_measured"]]
    return ", ".join(said)


def _build_line(b: dict[str, Any], keys: list[str], j: dict[str, Any],
                limits: list[dict[str, Any]] | None = None) -> str:
    facts = b.get("facts") or {}
    head = f"#{b.get('number')} {b.get('status_words') or b.get('status') or ''}".strip()
    nums = [f"{label(k)[0].lower()} {value_words(k, facts[k])}" for k in keys if k in facts]
    parts = [head, *nums]
    if j["delivered"]:
        parts.append("passes every check" if j["passes"] else _miss_words(j, list(limits or [])))
    line = " · ".join(p for p in parts if p)
    if b.get("summary"):
        line += f"\n    {b['summary']}"
    if b.get("study_id") and b.get("number") is not None:
        # EVERYTHING ITS WORKER FOUND (18 Dec): what it said it found, fixed and left, every bad spot, every try,
        # every picture by name, and look_worker to open any of it (application/worker_records)
        from meshpipeline.application import worker_records as WR
        line += "".join(f"\n    {x}" for x in WR.listing(str(b["study_id"]), int(b["number"]), b))
    return line


def same_mesh_words(builds: list[dict[str, Any]]) -> list[str]:
    """BUILDS THAT CAME OUT THE SAME MESH though their base sizes differ (19 Dec, a 5 mm plate study at 6, 9 and 12 mm:
    one 2,064-cell mesh three times - the gmsh route's automatic refinement put half the wall, 2.5 mm, on the faces
    that are nearly the whole plate, finer than every size asked). Said to the lead with the usual reason and the way
    to vary it; the lead decides."""
    groups: dict[tuple[Any, Any], list[dict[str, Any]]] = {}
    for b in builds:
        f = b.get("facts") or {}
        if f.get("cells") is not None and f.get("size_median_mm") is not None and f.get("base_size_mm") is not None:
            key = (int(f["cells"]) // 10, round(float(f["size_median_mm"]), 2))
            groups.setdefault(key, []).append(b)
    out = []
    for same in groups.values():
        sizes = sorted({float(b["facts"]["base_size_mm"]) for b in same})
        if len(sizes) < 2:
            continue
        f = same[0]["facts"]
        out.append(
            f"Builds {', '.join('#' + str(b.get('number')) for b in same)}"
            f" came out as the same mesh ({int(f['cells']):,} cells, median size {float(f['size_median_mm']):g} mm) "
            f"though their base sizes differ ({', '.join(f'{x:g}' for x in sizes)} mm): something finer than every "
            "base size sets the size there. Usually it is the mesher's automatic refinement (curved faces and half "
            "the wall of a thin part, said in each record's applied notes - look_worker). To vary the size, switch it "
            "off on those points (an auto_refinement command with on false) or vary the size it sets; say this to "
            "the user rather than counting these as different points.")
    return out


def round_facts(study: dict[str, Any], round_n: int | None = None) -> str:
    """THE LEAD'S TURN INPUT after a round: a table of the round's builds with the study's numbers, whether each passes
    every check, its summary and everything its worker found (worker_records.listing); then best so far by aim, the
    budget, and the closest build when none passes. Numbers only from the record."""
    sid = study.get("id")
    rounds = [_dict(r) for r in study.get("rounds") or []]
    n = round_n if round_n is not None else (rounds[-1].get("n") if rounds else None)
    rnd = next((r for r in rounds if r.get("n") == n), {})
    builds = []
    if n is not None:
        try:
            builds = [_dict(b) for b in engine().round_results(sid, int(n)) or []]
        except Exception:  # noqa: BLE001 - said
            logger.warning("study lead: round %s of %s not read", n, sid, exc_info=True)
    keys = list(study.get("card_numbers") or [])
    aim = study.get("aim")
    limits = list(study.get("limits") or [])
    lines = [f"STUDY “{study.get('name')}” · round {n}" + (f" · {rnd['why']}" if rnd.get("why") else "")]
    if not builds:
        lines.append("No build of this round could be read.")
    for b in sorted(builds, key=lambda x: x.get("number") or 0):
        lines.append("  " + _build_line(b, keys, PICK.judge(b, limits), limits))
    lines.extend(same_mesh_words(builds))
    every = study_builds(study)
    best = PICK.best_by_aim(every, aim, limits, keys)
    lines.append("")
    if study.get("kind") != "family":
        lines.append(_best_words(best, aim))
    budget = _dict(study.get("budget") or {})
    lines.append(f"Budget: {int(budget.get('used') or 0)} of {int(budget.get('builds') or 0)} builds used.")
    if study.get("kind") == "family":
        return "\n".join([*lines, *_family_words(str(sid))])
    lines.append("Read every worker's results (look_worker opens any build's whole record and every picture, as "
                 "often as you want), then either start the next round with study_round (searching "
                 "near the best builds) or end the study with end_study: when the goal is met within your "
                 "tolerance, when the budget is used, or when two rounds in a row bring no gain.")
    return "\n".join(lines)


def _family_words(study_id: str) -> list[str]:
    """The family's real cell counts and ratios against the wanted one, and what to do about them."""
    from meshpipeline.application import version_service as VS
    from meshpipeline.application.engineer_part import _in_own_loop
    try:
        got = _in_own_loop(lambda: VS.family_facts(study_id))
    except Exception:  # noqa: BLE001 - said; the builds' own numbers are above
        logger.warning("study lead: the family's ratios were not read - study=%s", study_id, exc_info=True)
        got = ""
    return [got or "The family's ratios could not be read: compare the cell counts above yourself."]


def _family_members(study_id: str) -> list[int]:
    """The builds that stand for the family's members now, coarse to fine (version_service.family_members). [] when
    they cannot be read: the closing then names none."""
    from meshpipeline.application import version_service as VS
    from meshpipeline.application.engineer_part import _in_own_loop
    try:
        return list(_in_own_loop(lambda: VS.family_members(study_id)) or [])
    except Exception:  # noqa: BLE001 - said: no compare is named
        logger.warning("study lead: the family's members were not read - study=%s", study_id, exc_info=True)
        return []


def _best_words(best: dict[str, Any], aim: dict[str, Any] | None) -> str:
    aim = _dict(aim) if aim else {}
    field = str(aim.get("field") or "")
    if best["ranked"]:
        top = best["ranked"][:3]
        words = ", ".join(f"#{r['build']}" + (f" {value_words(field, r['value'])}" if "value" in r else "")
                          for r in top)
        out = f"Best so far by {label(field)[0].lower() if field else 'aim'}, among builds that pass every check: {words}."
        if best["near_best"]:
            out += " Within your tolerance of the best: " + ", ".join(f"#{b}" for b in best["near_best"]) + "."
    elif best["closest"]:
        c = best["closest"]
        out = (f"No build passes every check yet. Closest: #{c['build']}, which fails "
               + ", ".join(c["failed"] + [f"{x} not measured" for x in c["not_measured"]]) + ".")
    else:
        out = "No build has delivered a mesh yet."
    if best["not_delivered"]:
        out += " Not delivered: " + "; ".join(
            f"#{r['build']}" + (f" ({r['why']})" if r.get("why") else "") for r in best["not_delivered"]) + "."
    return out


# ------------------------------------------------------------------------------------------------- the wake
def _busy(session_id: str) -> bool:
    """Whether a talk turn is going in this chat now (a wake then waits for its end: turn_end)."""
    if "busy" in _ports:
        return bool(_ports["busy"](session_id))
    try:
        from meshpipeline.application.engineer_chat import owed
        return str((owed(str(session_id)) or {}).get("status") or "") == "thinking"
    except Exception:  # noqa: BLE001 - not known: wake now
        return False


def _ask(session_id: str, text: str) -> bool:
    """Start one talk turn of kind "study round" in the user's own chat (the existing engineer_talk task)."""
    if "waker" in _ports:
        return bool(_ports["waker"](session_id, text))
    from meshpipeline.application import engineer_chat as EC
    from meshpipeline.application.engineer_part import _in_own_loop

    async def load():
        import uuid

        from meshpipeline.application.engineer_followup import _own_db
        from meshpipeline.persistence.repositories.session_repository import SessionRepository
        async with _own_db() as db:
            return await SessionRepository().get_internal(db, uuid.UUID(str(session_id)))
    row = _in_own_loop(load)
    if row is None:
        logger.warning("study lead: no chat session %s to wake", session_id)
        return False
    kw: dict[str, Any] = {}
    if "kind" in inspect.signature(EC.ask).parameters:
        kw["kind"] = WAKE_KIND
    return bool(EC.ask(row, owner_id=str(row.owner_id), text=text, **kw))


def _wake_now(session_id: str) -> bool:
    """Start the wake turn for the oldest pending wake not yet started. False when none waits or a turn is going."""
    state = session_state(session_id)
    waiting = [p for p in state["pending"] if not p.get("started")]
    if not waiting or _busy(session_id):
        return False
    first = waiting[0]
    text = (ENDED_TEXT if first.get("ended") else WAKE_TEXT).format(n=first.get("round"), name=first.get("name"))
    for p in state["pending"]:
        if not p.get("started"):
            p["started"] = time.time()
    _save_session(session_id, state)
    try:
        ok = _ask(session_id, text)
    except Exception:  # noqa: BLE001 - kept pending: the next turn carries it
        logger.warning("study lead: the wake turn was not started - session=%s", session_id, exc_info=True)
        ok = False
    if not ok:
        state = session_state(session_id)
        for p in state["pending"]:
            p.pop("started", None)
        _save_session(session_id, state)
    return ok


def on_round_done(study_id: str, round_n: int) -> None:
    """Hook study_round_done (package 04): the lead is woken once per round with the round's results."""
    meta = study_meta(study_id)
    sid = meta.get("session_id")
    if not sid:
        logger.warning("study lead: round %s of study %s ended but its part is not known", round_n, study_id)
        return
    if int(round_n) in [int(x) for x in meta.get("woken") or []] or meta.get("closed"):
        return
    try:
        study = get_study(study_id)
    except Refused:
        logger.warning("study lead: study %s not read after its round %s", study_id, round_n)
        return
    if study.get("status") not in ("running", "waiting_proceed"):
        return          # stopped or ended: study_ended says it
    meta.setdefault("woken", []).append(int(round_n))
    _save_meta(study_id, meta)
    state = session_state(sid)
    state["pending"].append({"study": study_id, "round": int(round_n), "name": study.get("name"), "at": time.time()})
    _save_session(sid, state)
    _wake_now(sid)


def retire(study_id: str) -> None:
    """A STUDY REPLACED BY A NEWER CARD before it started (application/card_rule): stopped through the engine, marked
    so its end wakes nobody and sends no notice."""
    meta = study_meta(study_id)
    _save_meta(study_id, {**meta, "closed": True, "replaced": True})
    with engine_says():
        engine().stop_study(str(study_id))


def on_study_ended(study_id: str) -> None:
    """Hook study_ended (package 04): a study the lead did not end itself (the user's Stop) wakes the lead once for
    its closing; every end sends the phone notice. A study replaced before it started (retire) does neither."""
    meta = study_meta(study_id)
    sid = meta.get("session_id")
    if not sid or meta.get("replaced"):
        return
    try:
        study = get_study(study_id)
    except Refused:
        study = {"id": study_id, "name": ""}
    if not meta.get("closed"):
        meta["closed"] = True
        meta["stopped_by_user"] = True
        _save_meta(study_id, meta)
        state = session_state(sid)
        state["pending"].append({"study": study_id, "round": None, "ended": True, "name": study.get("name"),
                                 "at": time.time()})
        _save_session(sid, state)
        _wake_now(sid)
    notice(sid, study)


def on_turn_end(session: Any, outcome: Any = None) -> None:
    """Hook turn_end: a wake that came while a turn was going starts now."""
    if getattr(session, "role", "lead") != "lead":
        return
    _wake_now(str(session.session_id))


def _this_message(sid: str, session: Any) -> list[str]:
    """The true facts of this message for Opus: how long it has waited, and whether it was sent before
    the last answer was seen."""
    from meshpipeline.application import card_rule as CR
    from meshpipeline.application import engineer_chat as EC
    try:
        row = EC.owed(sid) or {}
        if row.get("status") != "thinking" or CR.NOT_TYPED in turn_words(session)[0]:
            return []
        waited = EC.waited_for_answer(sid, str(row.get("key") or ""))
        # (one that waited for your answer before it was sent when it was kept, not when it was handed over)
        sent = (EC.waiting(sid) or {}).get("at") if waited else row.get("since")
        out = [f"This message reached you {max(0, round(time.time() - float(sent)))} s after the user sent it."] if sent else []
        if waited:
            out.append("They sent it while you were still writing your last answer, before they had seen it.")
        return out
    except Exception:  # noqa: BLE001 - the turn goes on without it
        return []


def turn_context(session: Any) -> str | None:
    """Hook turn_context: the results of every round that ended since the lead last read one (taken once), this
    message's own facts, and the card in front."""
    if getattr(session, "role", "lead") != "lead":
        return None
    sid = str(session.session_id)
    state = session_state(sid)
    out: list[str] = []
    if state["pending"]:
        taken, state["pending"] = state["pending"], []
        _save_session(sid, state)
        for p in taken:
            try:
                study = get_study(p["study"])
            except Refused:
                out.append(f"A study round ended, but study {p.get('name') or ''} could not be read now.")
                continue
            if p.get("ended"):
                out.append(f"STUDY “{study.get('name')}” WAS STOPPED by the user. Write the closing now: "
                           "end_study with the best build (or none), then the lean closing message.\n"
                           + round_facts(study))
            else:
                out.append(round_facts(study, p.get("round")))
    out += _this_message(sid, session)
    from meshpipeline.application import card_rule as CR
    out += [x for x in [CR.said_to_opus(sid)] if x]
    return "\n\n".join(out) or None


# -------------------------------------------------------------------------------------------------------- end
def end(session: Any, study: dict[str, Any], best: Any, why: str) -> dict[str, Any]:
    """END THE STUDY with Opus's pick. The pick must be one of the builds that pass every check when any does (the
    facts list them); with none passing, the closest build or none. Returns the facts the closing is written from."""
    sid = str(session.session_id)
    if study.get("status") in ("ended",):
        raise Refused("the study has ended already")
    aim = _dict(study.get("aim")) if study.get("aim") else None
    keys = list(study.get("card_numbers") or [])
    builds = study_builds(study)
    picks = PICK.best_by_aim(builds, aim, list(study.get("limits") or []), keys)
    by_n = {b.get("number"): b for b in builds}
    n = _int(best) if best not in (None, "", 0) else None
    ranked = [r["build"] for r in picks["ranked"]]
    if n is not None and n not in by_n:
        raise Refused(f"#{n} is not a build of this study (its builds: "
                      + ", ".join(f"#{b}" for b in sorted(x for x in by_n if x is not None)) + ")")
    if n is not None and ranked and n not in ranked:
        raise Refused(f"#{n} does not pass every check. Builds that pass, best first: "
                      + ", ".join(f"#{b}" for b in ranked[:5]))
    if n is not None and not ranked and picks["closest"] and n != picks["closest"]["build"]:
        closest = picks["closest"]["build"]
        raise Refused(f"no build passes every check; the closest is #{closest}. Name it, or end with no best.")
    value = None
    if n is not None and aim:
        v = (by_n[n].get("facts") or {}).get(aim.get("field"))
        value = v if isinstance(v, int | float) and not isinstance(v, bool) else None
    best_row = {"build": n, "value": value, "why": str(why or "")} if n is not None else None
    # closed BEFORE the engine ends it: 04's end_study runs hook study_ended at once when no worker is still out, and
    # a study the lead ends itself must not wake the lead again
    meta = study_meta(study["id"]) or {"session_id": sid}
    was = bool(meta.get("closed"))
    meta["closed"] = True
    _save_meta(study["id"], meta)
    try:
        with engine_says():
            ended = _dict(engine().end_study(study["id"], best=best_row, status="ended"))
    except Exception:
        meta = study_meta(study["id"]) or meta
        meta["closed"] = was
        _save_meta(study["id"], meta)
        raise
    facts: dict[str, Any] = {"study": study["id"], "status": ended.get("status") or "ended",
                             "builds_used": len([b for b in builds if b.get("status") != "building"])}
    if n is not None:
        b = by_n[n]
        facts["best"] = {"build": n, **({"value": value} if value is not None else {}),
                         "numbers": {k: (b.get("facts") or {})[k] for k in keys if k in (b.get("facts") or {})},
                         "passes_every_check": n in ranked}
    if not ranked:
        facts["none_passed"] = True
        if picks["closest"]:
            facts["closest"] = picks["closest"]
    # the best two for the comparison card: the pick and the next passing build (else the closest one)
    second = [r for r in ranked if r != n] or (
        [picks["closest"]["build"]] if picks["closest"] and picks["closest"]["build"] != n else [])
    pair = [x for x in [n, *second[:1]] if x is not None]
    facts["compare"] = pair
    facts["ranked"] = picks["ranked"][:5]
    if picks["not_delivered"]:
        facts["not_delivered"] = picks["not_delivered"]
    varied = [str(_dict(v).get("field")) for v in study.get("vary") or []]
    if study.get("kind") == "family":
        # THE FAMILY'S OWN MESHES are compared, after any rebuild - not the best two by aim, and not the first round's
        # (live run 19 Dec: the closing named coarse #5, the grid showed #1, #2, #3)
        members = _family_members(str(study["id"]))
        facts["compare"] = members
        facts["next"] = ("The three meshes are saved together and the family card shows the real cells, sizes and "
                         "ratios. Write ONE lean closing message from these numbers, and offer the convergence check "
                         "(compute_gci) once the user has one solver result per mesh."
                         + (" Then call compare_builds with " + ", ".join(f"#{x}" for x in members)
                            + " - the family's own meshes, coarse to fine - never builds it replaced."
                            if len(members) >= 2 else ""))
        return facts
    facts["next"] = (
        "Now write ONE lean closing message: a headline with the best build, its number and its key figures from "
        "these facts (or, when none passed, say so and name the closest build and what it misses); then one line "
        "per thing for the user to look at; then one line per ask. Then call plot (the aim against "
        + (", ".join(varied) if varied else "the settings you varied")
        + ", the study's builds, checks drawn) and compare_builds with " + (
            " and ".join(f"#{x}" for x in pair) if len(pair) >= 2 else "the best two builds")
        + ". Offer the version of the winner with propose_version; it is saved only after the user's Proceed.")
    return facts


# ------------------------------------------------------------------------------------------------ the sample
#: the most points one sample gives (a study's round is bounded by its budget; this only bounds the fact's size)
MAX_SAMPLE = 64


def sample_points(n: int, vary: list[dict[str, Any]], *, tries: int = 200) -> list[dict[str, float]]:
    """A SPREAD-OUT SAMPLE (Latin hypercube, the most spread of `tries` draws): `n` points over the ranges in `vary`
    ({field, from, to, step?, log?}). The same question gives the same points. A fact only: Opus decides whether to
    use it. `step` rounds a field to its step (1 for a layer count); `log` spreads it evenly in ratio."""
    import random
    n = int(n)
    if n < 1 or n > MAX_SAMPLE:
        raise Refused(f"n must be 1 to {MAX_SAMPLE}")
    rows = []
    for v in vary or []:
        v = _dict(v)
        try:
            lo, hi = float(v.get("from")), float(v.get("to"))
        except (TypeError, ValueError) as exc:
            raise Refused("each vary row needs a field with numbers from and to") from exc
        if not v.get("field") or not (math.isfinite(lo) and math.isfinite(hi)):
            raise Refused("each vary row needs a field with numbers from and to")
        log = bool(v.get("log"))
        if log and (lo <= 0 or hi <= 0):
            raise Refused(f"{v['field']}: a log spread needs both ends above 0")
        rows.append((str(v["field"]), lo, hi, float(v["step"]) if v.get("step") else None, log))
    if not rows:
        raise Refused("vary needs at least one field to spread")
    rng = random.Random(json.dumps([n, rows], sort_keys=True))
    d = len(rows)
    best, best_score = None, -1.0
    for _ in range(max(1, tries)):
        cols = []
        for _k in range(d):
            perm = list(range(n))
            rng.shuffle(perm)
            cols.append([(perm[i] + rng.random()) / n for i in range(n)])
        pts = [[cols[k][i] for k in range(d)] for i in range(n)]
        score = min((math.dist(pts[i], pts[j]) for i in range(n) for j in range(i + 1, n)), default=1.0)
        if score > best_score:
            best, best_score = pts, score
    out = []
    for p in best or []:
        row: dict[str, float] = {}
        for (field, lo, hi, step, log), u in zip(rows, p, strict=True):
            x = math.exp(math.log(lo) + u * (math.log(hi) - math.log(lo))) if log else lo + u * (hi - lo)
            if step:
                x = round(round(x / step) * step, 10)
                x = min(max(x, min(lo, hi)), max(lo, hi))
            row[field] = round(x, 6)
        out.append(row)
    return out


# ------------------------------------------------------------------------------------------------- the notice
def notice_words(study: dict[str, Any]) -> str:
    best = _dict(study.get("best")) if study.get("best") else {}
    if best.get("build") is not None:
        return f"Study “{study.get('name')}” has ended. Best: #{best['build']}."
    return f"Study “{study.get('name')}” has ended."


def notice(session_id: str, study: dict[str, Any]) -> None:
    """The phone notice when a study ends (spec F10). Sent through the bound notifier; with none bound it is logged,
    and the page still gets the study's end through the chat push."""
    fn = _ports.get("notifier")
    words = notice_words(study)
    if fn is None:
        logger.info("study lead: no phone route bound; notice not sent - session=%s: %s", session_id, words)
        return
    try:
        fn(str(session_id), words)
    except Exception:  # noqa: BLE001 - a notice never stops anything
        logger.warning("study lead: the phone notice failed - session=%s", session_id, exc_info=True)


__all__ = ["DEFAULT_MODE", "MODES", "Refused", "as_set_refused", "budget_said", "say_words", "same_mesh_words", "WAKE_KIND", "current_study", "retire", "end", "get_study", "notice", "on_round_done",
           "on_study_ended", "on_turn_end", "adopt", "propose", "start_first_round", "round_facts", "start_round", "study_card",
           "study_meta", "turn_context"]
