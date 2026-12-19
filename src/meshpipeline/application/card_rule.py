# Responsibility: ONE LIVE CARD PER PART (Areen, 18 Dec): the card that says what will be built - Single mesh, Mesh
#   family, Study, Version, a change to a delivered mesh - its id and its revision, and the one way it is approved: its
#   own Proceed button.
# Owns: the part's card record (one small object beside the engineer's reply slot), the kind words every card's title
#   starts with, the claim a press makes on one revision of it, and the push of an older card it replaced.
# Boundaries: what goes on the card is Opus's choice (or the plan step's, on the older routes); code keeps the record and
#   its revisions. It reads no approval out of words: nothing the user types starts anything. It starts nothing itself
#   (application/card_press.py does, under contracts/start_gate). Never raises out of a read: an unreadable record is
#   no card. A study or family replaced before it started is stopped through the study engine (package 04).
# Collaborates with: application/card_press.py (the press), application/study_lead.py and application/version_service.py
#   (their cards), application/engineer_chat.py (the plan's reply), application/engineer_followup.py (a change sent during
#   a run), engineer/ws_registry.py (emit_card), agents/intake/message.py and api/v1/chat.py.
"""ONE LIVE CARD, STARTED ONLY BY ITS BUTTON.

The card is kept as {"id", "revision", "kind", "ref", "title", "rows", "finger", "state", ...}. Every message that changes
the plan changes the same card: the id stays, the revision goes up by one, whatever its new kind. A message that changes
nothing leaves it as it is. Once a card was approved, the next plan is a new card.

A press carries the id and the revision the user saw. claim() takes exactly that revision, once; an older one is refused
and the current card shown.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
from typing import Any

logger = logging.getLogger(__name__)

#: every card's title starts with its kind's words
KIND_WORDS = {"plan": "Single mesh", "family": "Mesh family", "study": "Study", "version": "Version",
              "change": "Change"}
#: the object the card is kept in, beside the engineer's reply slot
FRONT = "front_card.json"
#: the words a turn nobody typed carries (study_lead.WAKE_TEXT / ENDED_TEXT): never the user's own
NOT_TYPED = "not typed by the user"
#: where a card stands: waits for its Proceed; a press is starting it; approved; taken back (the part check opened again)
WAITING, STARTING, APPROVED, WITHDRAWN = "waiting", "starting", "approved", "withdrawn"
#: how long a press may take to start its work before the card can be pressed again (its request died on the way)
STARTING_S = 120.0
#: a card's one button
BUTTON = "Proceed"
#: what Opus is told of a go said in words, on every tool and in its prompt
PRESS_ONLY = "only the Proceed button on the card starts it: say so in one short line"
#: THE CARD'S REPAIR CHOICE (Areen, 18 Dec): mesh the CAD as it is, or repair it first. Direct is always the default.
DIRECT, REPAIR = "direct", "repair"
REPAIR_CHOICES = (DIRECT, REPAIR)
#: what each choice is in the run (pipeline/repair_goal: "off" is Mesh only, "meshing" is Repair + mesh)
REPAIR_GOAL = {DIRECT: "off", REPAIR: "meshing"}
#: the kinds whose repair is shown as text only, and why
REPAIR_LOCKED = {
    "version": "A version saves a mesh that is already built.",
    "change": "A change re-meshes the delivered mesh's part as it was meshed.",
    # (a study's or family's builds read the uploaded file on the study workers: no repair runs there yet)
    "study": "Study builds mesh the file as uploaded.",
    "family": "The family's meshes are built from the file as uploaded.",
}


#: a plan card's data when the plan is a change to the delivered mesh (engineer_chat._plan_card): its press names the run
#: it changes (change_of), as a change card's does
OF_DELIVERED = "of_delivered"


def title(kind: str, rest: str = "") -> str:
    """A card's title: its kind first ("Study · Bracket base size"), then what it is about."""
    head = KIND_WORDS.get(kind, kind.title())
    rest = str(rest or "").strip()
    return f"{head} · {rest}" if rest else head


def finger(*what: Any) -> str:
    """A short mark of what a card says, so the same plan told twice is the same revision."""
    return hashlib.sha256(json.dumps(what, sort_keys=True, default=str).encode()).hexdigest()[:20]


# ------------------------------------------------------------------------------------------------------ the record
def _key(session_id: str, name: str = FRONT) -> str:
    from meshpipeline.artifact_keys import engineer_chat_key
    return engineer_chat_key(str(session_id), name)


def _read(session_id: str, name: str) -> dict[str, Any] | None:
    try:
        from meshpipeline.contracts.object_storage import get_object_store
        got = json.loads(get_object_store().get_bytes(object_key=_key(session_id, name)))
    except Exception:  # noqa: BLE001 - no record
        return None
    return got if isinstance(got, dict) else None


def front(session_id: str) -> dict[str, Any] | None:
    """The part's card record, None when there is none or it cannot be read."""
    got = _read(session_id, FRONT)
    if not got or not got.get("kind"):
        return None
    if not got.get("id"):
        # (a card put up before cards had an id, 18 Dec: it is this part's first one)
        got = {"id": "c_" + finger(session_id, got.get("kind"), got.get("ref"), got.get("at"))[:12], "revision": 1,
               "rows": [], **got}
    return got


def _write(session_id: str, row: dict[str, Any], name: str = FRONT) -> bool:
    try:
        import tempfile
        from pathlib import Path

        from meshpipeline.contracts.object_storage import get_object_store
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / name
            p.write_text(json.dumps(row, default=str), encoding="utf-8")
            get_object_store().upload_file(local_path=p, object_key=_key(session_id, name),
                                           content_type="application/json")
        return True
    except Exception:  # noqa: BLE001 - said in the log
        logger.warning("card rule: %s was not kept - session=%s", name, session_id, exc_info=True)
        return False


def _same(row: dict[str, Any] | None, kind: str, ref: Any) -> bool:
    return bool(row) and row.get("kind") == kind and str(row.get("ref") or "") == str(ref or "")


def waiting(session_id: str, kind: str | None = None, ref: Any = None) -> bool:
    """Whether a card waits for its Proceed (this one, when `kind` is given)."""
    row = front(session_id)
    return row is not None and row.get("state") in (WAITING, STARTING) and (kind is None or _same(row, kind, ref))


# --------------------------------------------------------------------------------------------------- a card goes up
def repair_of(row: dict[str, Any] | None) -> dict[str, Any]:
    """The card's repair choice as kept: {"choice": "direct" | "repair", "why", "by"}. Direct when none was made."""
    got = dict((row or {}).get("repair") or {})
    return {"choice": got.get("choice") if got.get("choice") in REPAIR_CHOICES else DIRECT,
            "why": str(got.get("why") or ""), "by": str(got.get("by") or "")}


def put_up(session_id: str, kind: str, ref: Any, card_title: str, *, rows: Any = (), what: str = "",
           data: dict[str, Any] | None = None, turn: str = "",
           repair: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """WHAT WILL BE BUILT IS NOW THIS. The card that waits is changed in place: same id, the next revision; with none
    waiting (none yet, or the last was approved) a new card goes up. The same content again changes nothing. `what`: the
    mark of its content (finger), when its rows do not say all of it; `data`: what its press needs to start exactly
    this; `turn`: the reply that put it up; `repair`: the repair choice it carries (else the card's own as it was, and
    direct on a new card). Returns the older studies, families or versions it replaced."""
    sid = str(session_id)
    rows = [[str(x) for x in r] for r in rows or () if isinstance(r, list | tuple) and len(r) == 2]
    mark = finger(kind, ref, card_title, rows, what)
    prev = front(sid)
    live = prev is not None and prev.get("state") in (WAITING, WITHDRAWN)
    same_repair = repair is None or prev is None or repair_of(prev)["choice"] == repair_of({"repair": repair})["choice"]
    if prev is not None and prev.get("state") == WAITING and prev.get("finger") == mark and same_repair:
        if turn and prev.get("turn") != turn or data is not None and prev.get("data") != data:
            _write(sid, {**prev, "turn": turn or prev.get("turn"), **({"data": data} if data is not None else {})})
        return []
    replaced = [prev] if prev is not None and prev.get("state") == WAITING and not _same(prev, kind, ref) \
        and prev.get("kind") != "plan" else []
    for st in _waiting_studies(sid):
        k = "family" if st.get("kind") == "family" else "study"
        if _same({"kind": k, "ref": st.get("id")}, kind, ref):
            continue
        _retire(st)
        if not any(_same(r, k, st.get("id")) for r in replaced):
            replaced.append({"kind": k, "ref": st.get("id"), "title": title(k, st.get("name") or "")})
    now = time.time()
    row = {"id": prev["id"] if live else f"c_{uuid.uuid4().hex[:12]}",
           "revision": int(prev.get("revision") or 1) + 1 if live else 1,
           "kind": kind, "ref": ref, "title": card_title, "rows": rows, "finger": mark, "state": WAITING, "at": now,
           "turn": turn, "data": dict(data or {}),
           "repair": repair_of({"repair": repair}) if repair is not None else repair_of(prev if live else None),
           # (the last plan of Opus's that was on the card: the same plan still kept in its record is not a new one)
           "last_plan": what if kind == "plan" else (prev or {}).get("last_plan") or ""}
    _write(sid, row)
    for r in replaced:
        _push_replaced(sid, r)
    push_changed(sid)
    logger.info("card rule: card %s revision %s is %s, in place of %s - session=%s", row["id"], row["revision"], kind,
                [f"{r.get('kind')}:{r.get('ref')}" for r in replaced] or "nothing", sid)
    return replaced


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
    except Exception:  # noqa: BLE001 - it can still never start: only the card in front is pressed
        logger.warning("card rule: study %s was not stopped", study.get("id"), exc_info=True)


def _push_replaced(session_id: str, card: dict[str, Any]) -> None:
    try:
        from meshpipeline.engineer import ws_registry as WR
        WR.emit_card(session_id, {"kind": card.get("kind"), "ref": card.get("ref"),
                                  "title": str(card.get("title") or title(str(card.get("kind")))),
                                  "rows": [], "more": 0, "buttons": [], "state": "replaced"})
    except Exception:  # noqa: BLE001 - the record already says which card is in front
        logger.warning("card rule: the Replaced push failed - session=%s", session_id, exc_info=True)


def push_changed(session_id: str) -> None:
    """The page watching this part is told its card changed: it reads the card again (GET /chat/card)."""
    try:
        from meshpipeline.contracts import chat_push
        row = front(session_id) or {}
        chat_push.publish_event(str(session_id), chat_push.LIVE_CARD, {"live_card": {
            "id": row.get("id"), "revision": row.get("revision"), "state": row.get("state")}})
    except Exception:  # noqa: BLE001 - the page reads the card with every answer and on load
        logger.info("card rule: the card's push failed - session=%s", session_id, exc_info=True)


def withdraw(session_id: str) -> None:
    """THE PART CHECK OPENED AGAIN, or the plan was taken back: what the card said is for the part as it was. Nothing can
    be pressed until a new plan is on it; a waiting study is stopped."""
    sid = str(session_id)
    row = front(sid)
    for st in _waiting_studies(sid):
        _retire(st)
        _push_replaced(sid, {"kind": "family" if st.get("kind") == "family" else "study", "ref": st.get("id"),
                             "title": title("family" if st.get("kind") == "family" else "study", st.get("name") or "")})
    if row is not None and row.get("state") in (WAITING, STARTING):
        _write(sid, {**row, "state": WITHDRAWN})
        push_changed(sid)


# ------------------------------------------------------------------------------------------------------ the press
#: what claim() found
OK, AGAIN, OLD, BUSY, NONE = "ok", "again", "old", "busy", "none"
#: what set_repair() found besides those: the card's repair is shown as text only
LOCKED = "locked"


def set_repair(session_id: str, card_id: str | None, revision: int | None, choice: str, *, why: str = "",
               by: str = "page") -> tuple[str, dict[str, Any] | None]:
    """THE CARD'S REPAIR CHOICE CHANGED (its own control on the page, or the user's words through Opus): the card waiting
    now takes it as its next revision, at once - no Opus turn. `card_id`/`revision` None: the card in front, whatever
    its revision (Opus's set_repair). The same choice again changes nothing. OK, OLD, NONE, BUSY or LOCKED, with the
    card as it stands."""
    if choice not in REPAIR_CHOICES:
        raise ValueError(f"the repair choice is {' or '.join(REPAIR_CHOICES)}, not {choice!r}")
    row = front(session_id)
    if row is None or row.get("state") == WITHDRAWN:
        return NONE, None
    if card_id is not None and (str(row.get("id")) != str(card_id) or int(row.get("revision") or 0) != int(revision or 0)):
        return OLD, row
    if row.get("state") == STARTING:
        return BUSY, row
    if row.get("state") != WAITING:
        return OLD, row
    if row.get("kind") in REPAIR_LOCKED:
        return LOCKED, row
    if repair_of(row)["choice"] == choice:
        return OK, row
    row = {**row, "revision": int(row.get("revision") or 1) + 1, "at": time.time(),
           "repair": {"choice": choice, "why": str(why or ""), "by": str(by or "")}}
    if not _write(session_id, row):
        return BUSY, front(session_id)
    push_changed(session_id)
    logger.info("card rule: card %s revision %s repair is %s (%s) - session=%s", row["id"], row["revision"], choice, by,
                session_id)
    return OK, row


def repair_again(session_id: str, why: str, *, job_id: str = "") -> dict[str, Any] | None:
    """A DIRECT RUN WHOSE CAD COULD NOT BE MESHED: its card comes back waiting, the same card as its next revision, with
    "repair" chosen and why. Nothing starts: its Proceed does. None when the card in front is no longer that run's."""
    row = front(session_id)
    if row is None or row.get("state") != APPROVED or row.get("kind") in REPAIR_LOCKED \
            or repair_of(row)["choice"] != DIRECT \
            or (job_id and str((row.get("started") or {}).get("job_id") or "") != str(job_id)):
        return None
    row = {**{k: v for k, v in row.items() if k not in ("started", "approved_at", "pressed_at")}, "state": WAITING,
           "revision": int(row.get("revision") or 1) + 1, "at": time.time(),
           "repair": {"choice": REPAIR, "why": str(why or ""), "by": "run"}}
    if not _write(session_id, row):
        return None
    push_changed(session_id)
    logger.info("card rule: card %s is back as revision %s with repair chosen (%s) - session=%s", row["id"],
                row["revision"], why, session_id)
    return row


def claim(session_id: str, card_id: str, revision: int) -> tuple[str, dict[str, Any] | None]:
    """ONE PRESS TAKES ONE REVISION, ONCE (the caller holds the session's row lock): OK - it is the card in front and
    is marked starting; AGAIN - this very revision was approved already (a second click, a lost answer); BUSY - a press is
    starting it now; OLD - the card has changed since; NONE - no card waits. With the card as it stands."""
    row = front(session_id)
    if row is None or row.get("state") == WITHDRAWN:
        return NONE, None
    mine = str(row.get("id")) == str(card_id) and int(row.get("revision") or 0) == int(revision or 0)
    if row.get("state") == APPROVED:
        return (AGAIN if mine else OLD), row
    if not mine:
        return OLD, row
    if row.get("state") == STARTING and time.time() - float(row.get("pressed_at") or 0.0) < STARTING_S:
        return BUSY, row
    row = {**row, "state": STARTING, "pressed_at": time.time()}
    return (OK, row) if _write(session_id, row) else (BUSY, row)


def started(session_id: str, card_id: str, what: dict[str, Any]) -> dict[str, Any] | None:
    """The pressed card's work has started: it is approved, with what it started ({"job_id"} or {"study_id"} ...)."""
    row = front(session_id)
    if row is None or str(row.get("id")) != str(card_id):
        return row
    row = {**row, "state": APPROVED, "approved_at": time.time(), "started": dict(what or {})}
    _write(session_id, row)
    push_changed(session_id)
    return row


def not_started(session_id: str, card_id: str) -> None:
    """The press started nothing (refused, or it failed): the card waits again, as it was."""
    row = front(session_id)
    if row is not None and str(row.get("id")) == str(card_id) and row.get("state") == STARTING:
        _write(session_id, {**{k: v for k, v in row.items() if k != "pressed_at"}, "state": WAITING})


def shown(row: dict[str, Any] | None, *, missing: str = "",
          suggest: tuple[bool, str] = (False, "")) -> dict[str, Any] | None:
    """The card as the page draws it (contracts/workspace.LiveCard). None when there is none to show. `suggest`: whether
    the part check's findings suggest repairing first, and why."""
    if row is None or row.get("state") == WITHDRAWN:
        return None
    approved = row.get("state") == APPROVED
    kept = repair_of(row)
    locked = REPAIR_LOCKED.get(str(row.get("kind")), "")
    suggested = bool(suggest[0]) and not locked
    repair = {"choice": DIRECT if locked else kept["choice"], "suggested": suggested,
              "why": locked or kept["why"] or (str(suggest[1]) if suggested else ""), "locked": bool(locked) or approved}
    return {"id": str(row.get("id")), "revision": int(row.get("revision") or 1), "kind": row.get("kind"),
            "ref": row.get("ref"), "title": str(row.get("title") or title(str(row.get("kind")))),
            "rows": list(row.get("rows") or []), "state": APPROVED if approved else WAITING,
            "can_approve": not approved and not missing, "missing": "" if approved else missing, "button": BUTTON,
            "started": {"job_id": (row.get("started") or {}).get("job_id"),
                        "study_id": (row.get("started") or {}).get("study_id")} if approved else None,
            "repair": repair}


def said_to_opus(session_id: str) -> str:
    """THE CARD AS OPUS IS TOLD OF IT in every turn: what is on it, whether it waits, and that only its button starts
    it. "" with no card."""
    row = front(session_id)
    if row is None or row.get("state") == WITHDRAWN:
        return ""
    name = f"“{row.get('title')}” (revision {row.get('revision')})"
    if row.get("state") == APPROVED:
        return f"THE CARD: {name} was approved with its Proceed button and has started. The next plan is a new card."
    rows = "; ".join(f"{a}: {b}" for a, b in row.get("rows") or [])
    kept = repair_of(row)
    repair = "" if row.get("kind") in REPAIR_LOCKED else (
        " Repair: " + ("the CAD is repaired first" if kept["choice"] == REPAIR else "direct, the CAD is meshed as it is")
        + (f" ({kept['why']})" if kept["why"] else "") + "; the user changes it on the card, or in words through "
        "set_repair.")
    return (f"THE CARD IN FRONT, not started: {name}{'. ' + rows if rows else ''}.{repair} It starts only when the user "
            "presses Proceed on it. If this message says go in words, change nothing and answer in one short line that "
            "Proceed on the card starts it. If it changes what should be built, change the card, and keep in the new "
            "plan everything on it that the user has not taken back.")


# --------------------------------------------------------------------------------------- the user's own words
def _norm(text: Any) -> str:
    """The words as typed, for the quote check only: lower case, curly quotes made straight, runs of spaces made one.
    No word list and no pattern: Opus reads the meaning (the engineer rules' audit of 16 Dec)."""
    t = str(text or "").lower().replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return " ".join(t.split()).strip(".!?,;:\"' ")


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


__all__ = ["AGAIN", "APPROVED", "BUSY", "BUTTON", "DIRECT", "FRONT", "KIND_WORDS", "LOCKED", "NONE", "NOT_TYPED", "OK",
           "OLD", "PRESS_ONLY", "REPAIR", "REPAIR_CHOICES", "REPAIR_GOAL", "REPAIR_LOCKED", "STARTING", "WAITING",
           "WITHDRAWN", "ask_part_again", "claim", "finger", "front", "not_started", "part_again", "part_again_settled",
           "part_reopened", "push_changed", "put_up", "quoted", "repair_again", "repair_of", "said_to_opus", "set_repair",
           "shown", "started", "title", "waiting", "withdraw"]
