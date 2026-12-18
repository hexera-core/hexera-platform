# Responsibility: ONE CARD, THEN WAIT (Areen, 18 Dec): which card of a part waits for the user's approval, what a new
#   card replaces, and whether this turn approves a card - for every kind: Single mesh (the engineer's plan), Mesh
#   family, Study and Version.
# Owns: the part's front card record (one small object beside the engineer's reply slot), the kind words every card's
#   title starts with, the "Replaced" push of an older card, and the approval test the start tools call.
# Boundaries: every choice is Opus's (what card to put up, whether the user's words are a clear yes); code keeps the
#   record and refuses what the record does not allow. Never raises out of a read: an unreadable record is no record
#   and the old behaviour stands. A replaced study or family is stopped through the study engine (package 04).
# Collaborates with: application/study_lead.py (studies, turn words), application/engineer_chat.py (the plan's reply),
#   engineer/ws_registry.py (emit_card), agents/intake/message.py and api/v1/chat.py (the plan's Proceed withdrawn).
"""ONE CARD WAITS.

Once the user wants meshing, Opus puts ONE card in the chat that says plainly what will run, then waits. A newer card
replaces the older one: the older shows "Replaced", greyed, with no button, and can never start. Only the card in front
can start, on its Proceed button or on words Opus judged a clear yes (passed to the start tool as `said`, and found in
the user's own message of this turn).

The front card is kept as {"kind", "ref", "title", "at", "state"}: state "waiting" until it starts, then "approved".
With no record (a part from before this rule, or the intake's first plan) the engineer's plan is the card in front.
"""
from __future__ import annotations

import json
import logging
import time
from typing import Any

logger = logging.getLogger(__name__)

#: every card's title starts with its kind's words
KIND_WORDS = {"plan": "Single mesh", "family": "Mesh family", "study": "Study", "version": "Version"}
#: the context key the card's Proceed button sends (contract 8.3); the plan's Proceed is the message authority's own
CONTEXT_KEY = {"plan": "", "family": "study", "study": "study", "version": "version"}
#: the object the front card is kept in, beside the engineer's reply slot
FRONT = "front_card.json"
#: the words a turn nobody typed carries (study_lead.WAKE_TEXT / ENDED_TEXT): never the user's approval
NOT_TYPED = "not typed by the user"
WAITING, APPROVED = "waiting", "approved"


def title(kind: str, rest: str = "") -> str:
    """A card's title: its kind first ("Study · Bracket base size"), then what it is about."""
    head = KIND_WORDS.get(kind, kind.title())
    rest = str(rest or "").strip()
    return f"{head} · {rest}" if rest else head


# ------------------------------------------------------------------------------------------------------ the record
def _key(session_id: str, name: str = FRONT) -> str:
    from meshpipeline.artifact_keys import engineer_chat_key
    return engineer_chat_key(str(session_id), name)


def _read(session_id: str, name: str) -> dict[str, Any] | None:
    try:
        from meshpipeline.contracts.object_storage import get_object_store
        got = json.loads(get_object_store().get_bytes(object_key=_key(session_id, name)))
    except Exception:  # noqa: BLE001 - no record: the old behaviour stands
        return None
    return got if isinstance(got, dict) else None


def front(session_id: str) -> dict[str, Any] | None:
    """The part's front card, None when none is recorded or the record cannot be read."""
    got = _read(session_id, FRONT)
    return got if got and got.get("kind") else None


def _write(session_id: str, row: dict[str, Any], name: str = FRONT) -> bool:
    try:
        import tempfile
        from pathlib import Path

        from meshpipeline.contracts.object_storage import get_object_store
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / name
            p.write_text(json.dumps(row), encoding="utf-8")
            get_object_store().upload_file(local_path=p, object_key=_key(session_id, name),
                                           content_type="application/json")
        return True
    except Exception:  # noqa: BLE001 - said in the log; the card itself is already in the chat
        logger.warning("card rule: the front card was not kept - session=%s", session_id, exc_info=True)
        return False


def _same(row: dict[str, Any] | None, kind: str, ref: Any) -> bool:
    return bool(row) and row.get("kind") == kind and str(row.get("ref") or "") == str(ref or "")


# --------------------------------------------------------------------------------------------------- a card goes up
def put_up(session_id: str, kind: str, ref: Any, card_title: str) -> list[dict[str, Any]]:
    """A NEW CARD WAITS; every older one is replaced. The older card in front (or, with no record, the engineer's
    plan when it gave one) is pushed as Replaced; a study or family still waiting for its Proceed is stopped. Returns
    the replaced cards."""
    sid = str(session_id)
    prev = front(sid)
    replaced: list[dict[str, Any]] = []
    if prev is not None:
        if prev.get("state") == WAITING and not _same(prev, kind, ref):
            replaced.append(prev)
    elif kind != "plan" and _plan_given(sid):
        replaced.append({"kind": "plan", "ref": None, "title": title("plan")})
    for st in _waiting_studies(sid):
        k = "family" if st.get("kind") == "family" else "study"
        if _same({"kind": k, "ref": st.get("id")}, kind, ref):
            continue
        _retire(st)
        if not any(_same(r, k, st.get("id")) for r in replaced):
            replaced.append({"kind": k, "ref": st.get("id"), "title": title(k, st.get("name") or "")})
    _write(sid, {"kind": kind, "ref": ref, "title": card_title, "at": time.time(), "state": WAITING})
    for r in replaced:
        _push_replaced(sid, r)
    if replaced:
        logger.info("card rule: %s card up, replaced %s - session=%s", kind,
                    [f"{r.get('kind')}:{r.get('ref')}" for r in replaced], sid)
    return replaced


def started(session_id: str, kind: str, ref: Any) -> None:
    """The front card was approved and started: nothing waits now."""
    row = front(session_id)
    if _same(row, kind, ref) and row.get("state") != APPROVED:
        _write(session_id, {**row, "state": APPROVED, "approved_at": time.time()})


def _plan_given(session_id: str) -> bool:
    try:
        from meshpipeline.application import engineer_chat as EC
        return bool(EC.plan_of(session_id)) or bool(EC.proceed_offered(session_id))
    except Exception:  # noqa: BLE001
        return False


def _waiting_studies(session_id: str) -> list[dict[str, Any]]:
    try:
        from meshpipeline.application import study_lead as LEAD
        rows = [LEAD.PICK.as_dict(s) for s in LEAD.engine().list_studies(session_id) or []]
    except Exception:  # noqa: BLE001 - said in the log; nothing is stopped
        logger.warning("card rule: the part's studies were not read - session=%s", session_id, exc_info=True)
        return []
    return [s for s in rows if s.get("status") == "waiting_proceed"]


def _retire(study: dict[str, Any]) -> None:
    """A study or family replaced before it started: stopped, with no wake and no phone notice."""
    from meshpipeline.application import study_lead as LEAD
    try:
        LEAD.retire(str(study.get("id")))
    except Exception:  # noqa: BLE001 - one card never ends a turn; it can still never start (not in front)
        logger.warning("card rule: study %s was not stopped", study.get("id"), exc_info=True)


def _push_replaced(session_id: str, card: dict[str, Any]) -> None:
    try:
        from meshpipeline.engineer import ws_registry as WR
        WR.emit_card(session_id, {"kind": card.get("kind"), "ref": card.get("ref"),
                                  "title": str(card.get("title") or title(str(card.get("kind")))),
                                  "rows": [], "more": 0, "buttons": [], "state": "replaced"})
    except Exception:  # noqa: BLE001 - the record already says it is replaced: it can never start
        logger.warning("card rule: the Replaced push failed - session=%s", session_id, exc_info=True)


# ------------------------------------------------------------------------------------------------ the plan's Proceed
def holds_plan(session_id: str) -> str:
    """WHY THE OLD MESH PLAN'S PROCEED IS WITHDRAWN, "" when it is not: another kind of card is in front (waiting, or
    started after it replaced the plan), or a study of the part runs. Then every "Proceed" or "go" is Opus's to read."""
    row = front(session_id)
    if row is not None and row.get("kind") != "plan":
        return f"{row.get('kind')} card {row.get('ref')}"
    try:
        from meshpipeline.application import study_lead as LEAD
        held = LEAD.card_waits(session_id)
    except Exception:  # noqa: BLE001
        held = None
    return f"study {held} open" if held else ""


def plan_replaced(session_id: str) -> bool:
    """The plan card was replaced by another kind of card and has not been put up again."""
    row = front(session_id)
    return row is not None and row.get("kind") != "plan"


def plan_after_turn(session_id: str, turn_started: float | None) -> bool:
    """OPUS'S NEW PLAN REPLACES AN OLDER CARD: its reply left a plan to build (a Single mesh card) and the card in
    front went up before this turn began. True when the plan is now in front (the caller offers it again). A card that
    went up during this turn is the newer one: the plan's flag is then not taken."""
    row = front(session_id)
    if row is None or row.get("kind") == "plan":
        return False
    if turn_started is not None and float(row.get("at") or 0.0) >= float(turn_started):
        return False
    put_up(session_id, "plan", None, title("plan"))
    return True


# --------------------------------------------------------------------------------------------------- the approval
def _norm(text: Any) -> str:
    """The words as typed, for the quote check only: lower case, curly quotes made straight, runs of spaces made one.
    No word list and no pattern: Opus reads the meaning (the engineer rules' audit of 16 Dec)."""
    t = str(text or "").lower().replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return " ".join(t.split()).strip(".!?,;:\"' ")


#: why words sent before the card was up start nothing, for Opus
BEFORE_CARD = ("the user sent this before your card was up, so they have not seen what would run: it approves nothing. "
               "Say the card is ready and that Proceed starts it")


def _before_card(session: Any) -> bool:
    """Whether the message of this turn was sent before the card in front was up (engineer_chat.sent_before_card)."""
    try:
        from meshpipeline.application import engineer_chat as EC
        return EC.sent_before_card(str(getattr(session, "session_id", "") or ""))
    except Exception:  # noqa: BLE001 - unknown: the other checks decide
        return False


def approved(session: Any, kind: str, ref: Any, said: Any = None) -> str:
    """"" WHEN THIS TURN APPROVES THE CARD, else the refusal in words for Opus. Approved: the card's own Proceed (its
    context names it), the typed word "Proceed", or `said` - the user's words Opus judged a clear yes - found in the
    user's own message of this turn. Never: a card that is not in front (replaced), a message answering another card,
    or a turn nobody typed."""
    from meshpipeline.application import study_lead as LEAD
    text, ctx = LEAD.turn_words(session)
    row = front(str(getattr(session, "session_id", "") or ""))
    if row is not None and row.get("state") == WAITING and not _same(row, kind, ref):
        return (f"that card was replaced by a newer one ({row.get('title') or row.get('kind')}); only the card in "
                f"front can start")
    key = CONTEXT_KEY.get(kind) or ""
    if key and str(ctx.get(key) or "") == str(ref or ""):
        return ""
    if any(str(ctx.get(k) or "").strip() for k in ("study", "version")):
        return "this message answers another card"
    if NOT_TYPED in str(text) or not _norm(text):
        return "this turn was not typed by the user: wait for their Proceed or their words"
    if _before_card(session):
        return BEFORE_CARD
    if _norm(text) == "proceed":
        return ""
    s = _norm(said)
    if not s:
        return ("the user has not approved it: no Proceed on this card. If their words are a clear yes, pass them as "
                "`said`; if they are unclear, ask one short question")
    if s not in _norm(text):
        return "`said` must be the user's own words from this message"
    return ""


# ------------------------------------------------------------------------------------- the plan started on words
#: the object Opus's "start the plan" waits in until the API starts it, after the turn's record is saved
PLAN_GO = "plan_go.json"


def ask_plan_go(session_id: str, key: str, said: str) -> bool:
    """OPUS JUDGED THIS MESSAGE A CLEAR YES TO THE SINGLE MESH PLAN (its start_plan, once approved() passed): kept for
    the turn `key`. The API starts the plan through the approval authority when it collects that turn's reply, and
    never for a later message's turn."""
    return _write(session_id, {"key": str(key), "said": str(said), "at": time.time()}, PLAN_GO)


def take_plan_go(session_id: str, key: str) -> str:
    """The words Opus judged a yes in turn `key`, taken once (the record is cleared). "" when that turn asked for no
    start."""
    row = _read(session_id, PLAN_GO)
    if not row or not row.get("key") or str(row.get("key")) != str(key):
        return ""
    _write(session_id, {"key": "", "taken": str(key), "at": time.time()}, PLAN_GO)
    return str(row.get("said") or "")


# --------------------------------------------------------------------------------------- the part check opened again
#: the object Opus's "open the part check again" waits in until the API does it, after the turn's record is saved
PART_AGAIN = "part_again.json"
ASKED, DONE, FAILED = "asked", "done", "failed"


def quoted(session: Any, said: Any) -> str:
    """"" WHEN `said` IS IN THE USER'S OWN MESSAGE OF THIS TURN, else the refusal in words for Opus."""
    from meshpipeline.application import study_lead as LEAD
    text, _ctx = LEAD.turn_words(session)
    if NOT_TYPED in str(text) or not _norm(text):
        return "this turn was not typed by the user"
    s = _norm(said)
    if not s or s not in _norm(text):
        return "`said` must be the user's own words from this message"
    return ""


def ask_part_again(session_id: str, key: str, *, said: str, why: str, analysis: str) -> bool:
    """OPUS READ THAT THE PART CHECK MUST OPEN AGAIN (its reopen_part_check, once quoted() passed): kept for the turn
    `key`; the API opens it through the message authority when it collects that turn's reply."""
    return _write(session_id, {"key": str(key), "said": str(said), "why": str(why), "analysis": str(analysis),
                               "state": ASKED, "at": time.time()}, PART_AGAIN)


def part_again(session_id: str, key: str | None = None) -> dict[str, Any] | None:
    """The part's last "open the part check again" (of turn `key` when given), None when there is none."""
    row = _read(session_id, PART_AGAIN)
    if not row or not row.get("key") or (key is not None and str(row.get("key")) != str(key)):
        return None
    return row


def part_again_settled(session_id: str, row: dict[str, Any], state: str, reply: str = "") -> None:
    _write(session_id, {**row, "state": state, "reply": reply, "settled_at": time.time()}, PART_AGAIN)


def part_reopened(session_id: str, key: str) -> bool:
    """Whether the part check was opened again by turn `key`."""
    return (part_again(session_id, key) or {}).get("state") == DONE


def withdraw(session_id: str) -> None:
    """THE PART CHECK OPENED AGAIN: every card up so far is for the part as it was. Each waiting one shows Replaced and
    can never start (the plan's too); the next plan is the card in front."""
    given = _plan_given(session_id) and not plan_replaced(session_id)
    put_up(session_id, "plan", None, title("plan"))
    if given:
        _push_replaced(session_id, {"kind": "plan", "ref": None, "title": title("plan")})


__all__ = ["APPROVED", "CONTEXT_KEY", "FRONT", "KIND_WORDS", "NOT_TYPED", "PLAN_GO", "WAITING", "approved",
           "ask_part_again", "ask_plan_go", "front", "holds_plan", "part_again", "part_again_settled", "part_reopened",
           "plan_after_turn", "plan_replaced", "put_up", "quoted", "started", "take_plan_go", "title", "withdraw"]
