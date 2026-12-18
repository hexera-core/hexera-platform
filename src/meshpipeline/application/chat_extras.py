# Responsibility: Keep what an Opus reply carries beside its words in the chat history (workspace-v1 8.8): the step
#   lines of its turn, the cards it showed, the question it asked and the answer it got; and the context a message
#   was sent with (8.3), the stop asked for a running talk turn, and the cards that land outside any turn.
# Owns: the extras objects under the session's engineer folder (one per turn, one per answer, the contexts, the loose
#   cards, the stop), the turn now running in this process, and the history's decoration with them.
# Boundaries: no transport (api/v1/chat.py serves it), no model call, no word reading: the step lines are the tools'
#   own status words, the cards come from emit_card already filled from the record, the answer is the user's words.
# Collaborates with: application/engineer_chat.py (begins and ends a turn, adds its steps), engineer/ws_tools/
#   chat_screen.py (the hooks: turn_context, between_calls, card_emitted, turn_end), api/v1/chat.py (history, stop).
"""THE CHAT KEEPS ITS STEPS, CARDS AND ANSWERS (spec F2, 17 Dec).

Today a talk turn's step lines are only pushed live (`thinking {doing}`) and vanish on reload. Now each turn keeps:
  - steps: the tools it ran, in its status line's own words, said past tense ("Looked at the part");
  - cards: every card emitted while it ran (build, step, plot ... - any package's, through the card_emitted hook);
  - asked: the question it ended on (ask_user) and the readings it offered as choices;
and the history hands them back on the Opus message that carries the turn's `reply_key`, with `answered` once the
user's next message came. A card emitted outside any turn (a study round, a version) is kept loose, anchored to the
turn that was last owed when it came, so a reload draws it where it began: never lower, never higher.

Each turn's object is written only by the worker running that turn; an answer only by the next message's request.
The loose cards and the contexts are one object each, written read-modify-write (rare, and a lost card is logged).
"""
from __future__ import annotations

import json
import logging
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: the folder under the session's engineer key where the extras live
FOLDER = "extras"
#: the most step lines one turn keeps (a turn of 60 rounds says much the same thing many times)
MAX_STEPS = 40
#: the most cards one turn or the loose list keeps
MAX_CARDS = 60
MAX_LOOSE = 400
#: the context fields a message may carry (8.3), and the longest text one holds
CONTEXT_FIELDS = ("build", "step", "input", "version", "study")
CONTEXT_CHARS = 120
#: the card fields kept (8.7); anything else a package sends is dropped
#: a card's fields the history always carries; "pictures" (a compare card's) and "round" (a swarm card's) only when set
CARD_FIELDS = ("kind", "ref", "title", "rows", "more", "buttons")
CARD_KINDS = ("build", "step", "compare", "version", "study", "plot", "family")
#: the status words of tools that ARE the answer (the reply, the question): not a step the user needs to read
NOT_STEPS = frozenset({"reply", "ask_user", "report"})

#: the status line of each engineer tool, said once it is done (engineer/session.DOING says it while it runs)
PAST = {"look_parts": "Looked at the part", "look_faces_edges": "Looked at the faces and edges",
        "look_picture": "Looked at a picture", "look_record": "Read what was built so far",
        "look_plan": "Read the plan", "look_engines": "Weighed the engines",
        "look_mesh_sizes": "Measured the element sizes", "look_bad_elements": "Looked at the worst elements",
        "state_plan": "Wrote the plan", "decide": "Checked the mesh against your request"}
#: status lines that are not one tool's (engineer/session.doing_words), said done
SAID_DONE = {"Setting up the mesh…": "Set up the mesh", "Reading your message…": "Read your message"}


# --------------------------------------------------------------------------------------------------------- store
def _key(session_id: str, name: str) -> str:
    from meshpipeline.artifact_keys import engineer_chat_key
    return engineer_chat_key(str(session_id), f"{FOLDER}/{name}")


def _read(session_id: str, name: str) -> Any:
    from meshpipeline.contracts.object_storage import get_object_store
    try:
        return json.loads(get_object_store().get_bytes(object_key=_key(session_id, name)))
    except Exception:  # noqa: BLE001 - nothing kept yet
        return None


def _write(session_id: str, name: str, value: Any) -> None:
    from meshpipeline.contracts.object_storage import get_object_store
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "x.json"
        p.write_text(json.dumps(value, default=str), encoding="utf-8")
        get_object_store().upload_file(local_path=p, object_key=_key(session_id, name),
                                       content_type="application/json")


_lock = threading.Lock()


# ------------------------------------------------------------------------------------------------------- shapes
def clean_context(raw: Any) -> dict[str, Any] | None:
    """The context a message carries (8.3), as kept: only its own fields, plain values; None when it carries none."""
    if not isinstance(raw, dict):
        return None
    out: dict[str, Any] = {}
    b = raw.get("build")
    if isinstance(b, int) and not isinstance(b, bool) and b > 0:
        out["build"] = b
    for f in CONTEXT_FIELDS[1:]:
        v = raw.get(f)
        if isinstance(v, str) and v.strip():
            out[f] = " ".join(v.split())[:CONTEXT_CHARS]
    return out or None


def context_text(ctx: dict[str, Any] | None) -> str | None:
    """The context said to Opus as a fact at the start of its turn (the turn_context hook), None with none."""
    ctx = clean_context(ctx)
    if not ctx:
        return None
    bits = []
    if "build" in ctx:
        bits.append(f"build #{ctx['build']}")
    if "step" in ctx:
        bits.append(f"its step \"{ctx['step']}\"")
    if "input" in ctx:
        bits.append(f"the input \"{ctx['input']}\"")
    if "version" in ctx:
        bits.append(f"the version \"{ctx['version']}\"")
    if "study" in ctx:
        bits.append(f"the study \"{ctx['study']}\"")
    return ("The user sent this message from the workspace about " + ", ".join(bits)
            + ". Read their words with that in mind.")


def clean_card(card: Any) -> dict[str, Any] | None:
    """A card as the history keeps it: the contract's shape (contracts/workspace.Card, 8.7), every field it sets kept.
    None when it is not a card."""
    if not isinstance(card, dict) or card.get("kind") not in CARD_KINDS or not str(card.get("title") or "").strip():
        return None
    from meshpipeline.contracts.workspace import Card
    try:
        # a field the contract does not have is dropped, not a reason to lose the card
        shaped = Card.model_validate({k: v for k, v in card.items() if k in Card.model_fields}).model_dump(mode="json")
    except Exception:  # noqa: BLE001 - not the contract's card: not kept
        logger.warning("chat history: a card that is not the contract's shape was not kept")
        return None
    out = {k: shaped[k] for k in CARD_FIELDS}
    out["ref"] = shaped.get("ref")
    if shaped.get("pictures"):
        out["pictures"] = shaped["pictures"]
    if shaped.get("round") is not None:
        out["round"] = shaped["round"]
    return out


def step_words(doing: str, tool: str = "") -> str:
    """A status line as a kept step: the tool's own words said done ("Looking at the part…" -> "Looked at the part");
    a line the table does not know keeps its words, without the running dots."""
    if tool in NOT_STEPS:
        return ""
    if tool in PAST:
        return PAST[tool]
    if doing in SAID_DONE:
        return SAID_DONE[doing]
    try:
        from meshpipeline.engineer.session import DOING
        for name, words in DOING.items():
            if words == doing:
                return "" if name in NOT_STEPS else PAST.get(name, "")
    except Exception:  # noqa: BLE001 - the words as they came
        pass
    return str(doing or "").strip().rstrip("…").rstrip(".").strip()


# ------------------------------------------------------------------------------------------------- the turn now
@dataclass
class Turn:
    session_id: str
    key: str
    context: dict[str, Any] | None = None
    steps: list[str] = field(default_factory=list)
    cards: list[dict[str, Any]] = field(default_factory=list)
    views: list[dict[str, Any]] = field(default_factory=list)
    asked: dict[str, Any] | None = None
    stopped: bool = False

    def record(self) -> dict[str, Any]:
        return {"key": self.key, "steps": self.steps, "cards": self.cards,
                **({"views": self.views} if self.views else {}),
                **({"asked": self.asked} if self.asked else {}),
                **({"context": self.context} if self.context else {}),
                **({"stopped": True} if self.stopped else {})}


#: the talk turn running in this process, by session (a worker runs one turn of a session at a time)
_turns: dict[str, Turn] = {}


def begin_turn(session_id: str, key: str, context: Any = None) -> Turn:
    t = Turn(str(session_id), str(key), clean_context(context))
    with _lock:
        _turns[str(session_id)] = t
    return t


def current(session_id: str | None = None) -> Turn | None:
    """The turn now running for this session in this process; with no session named, the only one running."""
    with _lock:
        if session_id:
            return _turns.get(str(session_id))
        return next(iter(_turns.values())) if len(_turns) == 1 else None


def save_turn(t: Turn) -> None:
    try:
        _write(t.session_id, f"turn-{t.key}.json", t.record())
    except Exception:  # noqa: BLE001 - the reply still comes; the history then lacks this turn's extras
        logger.warning("chat extras: turn %s not kept - session=%s", t.key, t.session_id, exc_info=True)


def end_turn(session_id: str, key: str) -> None:
    with _lock:
        t = _turns.get(str(session_id))
        if t is None or t.key != str(key):
            return
        del _turns[str(session_id)]
    save_turn(t)


def add_step(session_id: str, key: str, doing: str, tool: str = "") -> None:
    t = current(session_id)
    if t is None or t.key != str(key):
        return
    words = step_words(doing, tool)
    if not words or (t.steps and t.steps[-1] == words) or len(t.steps) >= MAX_STEPS:
        return
    t.steps.append(words)


def set_asked(session_id: str, question: str, choices: Any = None) -> None:
    t = current(session_id)
    q = " ".join(str(question or "").split())
    if t is None or not q:
        return
    t.asked = {"question": q, "choices": [str(c) for c in choices or [] if str(c).strip()][:6]}


# ------------------------------------------------------------------------------------------------------- cards
def keep_card(session_id: str, card: Any) -> None:
    """THE CARD STORE (the card_emitted hook): a card shown during this process's turn joins that turn; any other
    lands loose, anchored to the turn owed when it came (running: before its reply; done: after it)."""
    got = clean_card(card)
    if got is None:
        logger.info("chat extras: not a card, not kept - session=%s", session_id)
        return
    t = current(session_id)
    if t is not None and len(t.cards) < MAX_CARDS:
        t.cards.append(got)
        save_turn(t)           # (kept at once: a turn that dies still has its cards)
        return
    from meshpipeline.application.engineer_chat import owed
    o = owed(str(session_id)) or {}
    anchor = {"key": str(o.get("key") or ""), "running": str(o.get("status") or "") == "thinking"}
    with _lock:
        loose = _read(session_id, "loose.json")
        loose = loose if isinstance(loose, list) else []
        loose.append({"card": got, "anchor": anchor, "at": round(time.time(), 3)})
        try:
            _write(session_id, "loose.json", loose[-MAX_LOOSE:])
        except Exception:  # noqa: BLE001 - a card not kept is said in the log; the page showed it live
            logger.warning("chat extras: a loose card was not kept - session=%s", session_id, exc_info=True)


# ------------------------------------------------------------------------------------------------------- views
def clean_view(view: Any) -> dict[str, Any] | None:
    """A "show it" command as the history keeps it: the contract's ViewShow (8.7), only the fields it sets. None when it
    is not one."""
    if not isinstance(view, dict):
        return None
    from meshpipeline.contracts.workspace import ViewShow
    try:
        shaped = ViewShow.model_validate({k: v for k, v in view.items() if k in ViewShow.model_fields})
    except Exception:  # noqa: BLE001 - not the contract's view: not kept
        logger.warning("chat history: a view that is not the contract's shape was not kept")
        return None
    return shaped.model_dump(mode="json", exclude_none=True)


def keep_view(session_id: str, view: Any) -> None:
    """THE VIEW STORE (the view_emitted hook): what Opus showed during this process's turn joins that turn, so the page
    draws its viewer card in the same place after a reload. One shown outside a turn is not kept."""
    got = clean_view(view)
    t = current(session_id)
    if got is None or t is None:
        logger.info("chat extras: a view not kept (%s) - session=%s", "no turn" if got else "not a view", session_id)
        return
    if len(t.views) < MAX_CARDS:
        t.views.append(got)
        save_turn(t)


# ----------------------------------------------------------------------------------------- contexts and answers
def keep_context(session_id: str, user_ordinal: int, context: Any) -> None:
    """The context the session's `user_ordinal`-th user message (from 1, counted over the stored messages) was sent
    with."""
    ctx = clean_context(context)
    if not ctx or user_ordinal < 1:
        return
    with _lock:
        got = _read(session_id, "contexts.json")
        got = got if isinstance(got, dict) else {}
        got[str(int(user_ordinal))] = ctx
        try:
            _write(session_id, "contexts.json", got)
        except Exception:  # noqa: BLE001 - the message still goes; the history then lacks its context
            logger.warning("chat extras: a context was not kept - session=%s", session_id, exc_info=True)


def turn_record(session_id: str, key: str) -> dict[str, Any]:
    got = _read(session_id, f"turn-{key}.json") if key else None
    return got if isinstance(got, dict) else {}


def keep_answer(session_id: str, asked_key: str, answer: str) -> bool:
    """The user's next words answer the question turn `asked_key` ended on (once: a later message does not)."""
    if not asked_key or not str(answer or "").strip():
        return False
    rec = turn_record(session_id, asked_key)
    if not rec.get("asked") or isinstance(_read(session_id, f"answer-{asked_key}.json"), dict):
        return False
    try:
        _write(session_id, f"answer-{asked_key}.json", {"answer": " ".join(str(answer).split())[:400]})
    except Exception:  # noqa: BLE001 - the history then shows the question without its answer
        logger.warning("chat extras: an answer was not kept - session=%s", session_id, exc_info=True)
        return False
    return True


def answered(session_id: str, key: str, rec: dict[str, Any] | None = None) -> dict[str, Any] | None:
    rec = rec if rec is not None else turn_record(session_id, key)
    asked = rec.get("asked")
    if not isinstance(asked, dict) or not asked.get("question"):
        return None
    ans = _read(session_id, f"answer-{key}.json")
    return {"question": str(asked["question"]), "choices": list(asked.get("choices") or []),
            "answer": str(ans["answer"]) if isinstance(ans, dict) and ans.get("answer") else None}


def for_reply(session_id: str, key: str) -> dict[str, Any]:
    """What one Opus reply carries beside its words (8.8): {steps, cards, answered}; empty lists and None when its
    turn kept nothing."""
    rec = turn_record(session_id, key)
    about = clean_context(rec.get("context"))
    views = [v for v in (clean_view(v) for v in rec.get("views") or []) if v]
    return {"steps": [str(s) for s in rec.get("steps") or []],
            "cards": [c for c in (clean_card(c) for c in rec.get("cards") or []) if c],
            "answered": answered(session_id, key, rec),
            # (what Opus showed in a window during the turn: its viewer card, only when there is one)
            **({"views": views} if views else {}),
            # (what the message it answers was about: the page marks that message with it)
            **({"about": about} if about else {})}


# ----------------------------------------------------------------------------------------- turns nobody typed
#: the most turns nobody typed one session remembers (a long study wakes its lead once a round)
MAX_UNASKED = 200


def mark_unasked(session_id: str, key: str, kind: str, *, context: dict | None = None) -> None:
    """A turn nobody typed (package 05: the lead woken after a study round), before it is queued: its own slot."""
    _write(session_id, f"unasked-{key}.json", {"kind": str(kind)[:40], "at": round(time.time(), 3),
                                               **({"context": context} if context else {})})
    with _lock:
        keys = _read(session_id, "unasked.json")
        keys = keys if isinstance(keys, list) else []
        keys.append(str(key))
        _write(session_id, "unasked.json", keys[-MAX_UNASKED:])


def unasked(session_id: str, key: str) -> dict[str, Any] | None:
    """The slot of turn `key` when nobody typed it, else None. It carries `reply` and `status` once it ended."""
    got = _read(session_id, f"unasked-{key}.json") if key else None
    return got if isinstance(got, dict) else None


def unasked_said(session_id: str, key: str, row: dict[str, Any]) -> None:
    """The turn's end: its reply in its own slot."""
    got = unasked(session_id, key) or {}
    _write(session_id, f"unasked-{key}.json", {**got, "status": str(row.get("status") or "failed"),
                                               "reply": str(row.get("reply") or ""), "ended": round(time.time(), 3)})


def _unasked_rows(session_id: str) -> list[dict[str, Any]]:
    keys = _read(session_id, "unasked.json")
    rows = []
    for k in keys if isinstance(keys, list) else []:
        got = unasked(session_id, str(k))
        if got is not None:
            rows.append({**got, "key": str(k)})
    return rows


def unasked_done(session_id: str) -> list[dict[str, Any]]:
    """Every turn nobody typed that has ended, in the order they ended."""
    return sorted((r for r in _unasked_rows(session_id) if r.get("reply")), key=lambda r: float(r.get("ended") or 0))


# -------------------------------------------------------------------------------------------------------- stop
def request_stop(session_id: str) -> bool:
    """Stop the talk turn running now (POST /chat/engineer/{sid}/stop) - the user's own, and any nobody typed: Opus
    is stopped before its next call. True when a turn was running to stop."""
    from meshpipeline.application.engineer_chat import owed
    o = owed(str(session_id)) or {}
    keys = [str(o["key"])] if str(o.get("status") or "") == "thinking" and o.get("key") else []
    keys += [r["key"] for r in _unasked_rows(session_id)[-10:] if not r.get("reply")]
    if not keys:
        return False
    _write(session_id, "stop.json", {"keys": keys, "at": round(time.time(), 3)})
    return True


def stop_asked(session_id: str | None) -> bool:
    """Whether a stop was asked for the turn running here (the between_calls hook)."""
    t = current(session_id)
    if t is None:
        return False
    if t.stopped:
        return True
    got = _read(t.session_id, "stop.json")
    if isinstance(got, dict) and t.key in [str(k) for k in got.get("keys") or []]:
        t.stopped = True
        save_turn(t)
        return True
    return False


# ------------------------------------------------------------------------------------------------------ history
def decorate(session_id: str, messages: list[Any]) -> list[Any]:
    """The stored conversation as the history serves it (8.8): each Opus message with its steps, cards and answered;
    each user message with the context it was sent with; the loose cards placed where they began. Same order, nothing
    dropped; a message the extras cannot be read for is served as stored."""
    msgs = list(messages or [])
    try:
        contexts = _read(session_id, "contexts.json")
        contexts = contexts if isinstance(contexts, dict) else {}
        loose = _read(session_id, "loose.json")
        loose = loose if isinstance(loose, list) else []
    except Exception:  # noqa: BLE001
        contexts, loose = {}, []
    by_key: dict[str, list[dict]] = {}
    tail: list[dict] = []
    for row in loose:
        card = clean_card((row or {}).get("card"))
        if card is None:
            continue
        a = (row or {}).get("anchor") or {}
        k = str(a.get("key") or "")
        (by_key.setdefault(f"{'before' if a.get('running') else 'after'}:{k}", []) if k else tail).append(card)
    keys = {str(m.get("reply_key")) for m in msgs if isinstance(m, dict) and m.get("reply_key")}
    # (each turn's object read at once, a few at a time: a long conversation is one wait, not one per reply)
    from concurrent.futures import ThreadPoolExecutor

    def read(k: str) -> tuple[str, dict]:
        try:
            return k, for_reply(session_id, k)
        except Exception:  # noqa: BLE001 - that reply is served without its extras
            logger.info("chat extras: turn %s not read - session=%s", k, session_id, exc_info=True)
            return k, {"steps": [], "cards": [], "answered": None}
    with ThreadPoolExecutor(max_workers=8) as pool:
        extras_of = dict(pool.map(read, sorted(keys))) if keys else {}
    for slot in list(by_key):             # an anchor whose reply never came: the cards go last, in their order
        if slot.split(":", 1)[1] not in keys:
            tail += by_key.pop(slot)

    def loose_msg(card: dict) -> dict:
        return {"role": "assistant", "content": "", "by": "card", "steps": [], "cards": [card], "answered": None}

    out: list[Any] = []
    users = 0
    about: dict | None = None
    for m in msgs:
        if not isinstance(m, dict):
            out.append(m)
            continue
        role = m.get("role")
        if role == "user":
            users += 1
            ctx = contexts.get(str(users))
            about = ctx or None
            out.append({**m, "context": ctx} if ctx else m)
            continue
        if role != "assistant":
            out.append(m)
            continue
        k = str(m.get("reply_key") or "")
        out += [loose_msg(c) for c in by_key.get(f"before:{k}", [])] if k else []
        extra = extras_of.get(k) or {"steps": [], "cards": [], "answered": None}
        if about and "about" not in extra:
            extra = {**extra, "about": about}
        about = None
        out.append({**m, **extra})
        out += [loose_msg(c) for c in by_key.get(f"after:{k}", [])] if k else []
    return out + [loose_msg(c) for c in tail]


__all__ = ["PAST", "Turn", "add_step", "answered", "begin_turn", "clean_card", "clean_context", "context_text",
           "clean_view", "current", "decorate", "end_turn", "for_reply", "keep_answer", "keep_card", "keep_context",
           "keep_view", "mark_unasked",
           "request_stop", "save_turn", "set_asked", "step_words", "stop_asked", "turn_record", "unasked", "unasked_done",
           "unasked_said"]
