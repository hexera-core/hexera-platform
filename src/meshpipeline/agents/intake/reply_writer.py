# Responsibility: THE CONVERSATIONAL REPLY WRITER (CHAT-llm1..llm6): one model call per chat turn that answers what the
#       user actually said, as a meshing and simulation expert, from the conversation, the part's facts, the plan's
#       numbers and the list of what the system really did with the message - then a narrow truth check, one
#       correction ask when a reply claims something not done, and the code's plain sentence only when the call fails.
# Owns: the turn brief (did-list, part facts, plan numbers, stage, next step), the writer's system prompt, the truth
#       guard, the retry, the fallback log and its counters, the did-list built from the plan step's checklist facts
#       and the "Your model" card's rows.
# Boundaries: it changes nothing - what was set is decided elsewhere (the checklist, the card, the approval authority)
#       and handed in as the did-list. The model is the intake's own (contracts/model_inference.call_intake_model).
#       Never raises.
"""ONE REPLY WRITER, MODEL FIRST (CHAT-llm1).

The chat used to answer a message with a sentence built in code ("I've set 5 mm elements on the whole part.",
"That doesn't set anything on the mesh, so nothing on the plan changes.") whenever a strict guard or a short clock
refused the model's. Now every turn after a user message is written by the model, the way an expert colleague
answers in chat:

- the model gets the conversation so far, the user's message (with the faces they picked, named as the screen names
  them), the part's facts (size, bodies, wall thickness, holes), the stage and route, the plan's numbers, and
  WHAT THE SYSTEM DID WITH THIS MESSAGE - the did-list: each item set / kept for the run / not placed / not possible
  / waiting for a click / nothing - plus what the user can do next;
- THE SYSTEM PROMPT (`SYSTEM_PROMPT`) says only who it is, what it can see, and to be truthful about the mesh. No
  length, tone, examples or required closing line (Areen, 11 Dec: "just make it feel like an actual LLM and
  meshing/sim expert"); nothing is appended to, swapped in or filtered out of what it writes;
- THE TRUTH CHECK (`check`) is mechanical and narrow - only claims that the app DID something: a "set / applied /
  changed" claim when the did-list set nothing, a length claimed as set that the did-list does not hold as set, and
  an element or cell count stated for this mesh that the note does not hold. Advice ("around 2 mm suits it"),
  general knowledge and textbook numbers are never checked. A miss is named to the model ONCE and its corrected
  reply is said as written (a miss still in it is logged and counted). The code's plain sentence is said only when
  the model call fails or times out - logged and counted in `STATS`.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextvars import ContextVar
from types import SimpleNamespace
from typing import Any

from meshpipeline.contracts import element_words as EW

logger = logging.getLogger(__name__)

RULE = "CHAT-llm1"
#: the first try may take this long, the retry this long (the route's own 120 s per attempt is far longer)
TIMEOUT_S = 25.0
RETRY_TIMEOUT_S = 15.0
#: how much of the conversation the writer sees (messages, and characters per message)
HISTORY = 12
HISTORY_CHARS = 2000
#: the name the call is traced under
MODEL_NAME = "ChatReply"

SOURCE_MODEL, SOURCE_RETRY, SOURCE_FALLBACK = "model", "model_retry", "fallback"
#: counted (not a source) when a corrected reply still claims something the did-list does not hold
SOURCE_MISSED = "still_missed"

# what the system did with one item of the message (the did-list's statuses)
SET = "set"                     # really set now: the plan / card carries it
KEPT = "kept_for_the_run"       # kept; the run reads it and the result says whether it was applied
NOT_PLACED = "not_placed"       # nothing set: the place could not be found - a click on the model places it
WAITING = "waiting_for_a_click"  # nothing set: several places fit - one click says which
NOT_POSSIBLE = "not_possible"   # nothing set: no setting of ours makes it (with why)
NOTHING = "nothing_to_set"      # the words set nothing (context, a question, small talk)
SET_DIFFERENTLY = "set_differently"  # set, but the nearest there is to what was asked (with why)
STATUSES = (SET, SET_DIFFERENTLY, KEPT, NOT_PLACED, WAITING, NOT_POSSIBLE, NOTHING)
#: the statuses that set something now
SETS = (SET, SET_DIFFERENTLY)

#: how often each source was used since the process started, per place (measured, never shown)
STATS: dict[str, dict[str, int]] = {}


def _count(where: str, source: str) -> None:
    STATS.setdefault(where, {}).setdefault(source, 0)
    STATS[where][source] += 1


# #
# the did-list
# #

def item(what: str, status: str, *, where: str = "", why: str = "", how: str = "") -> dict:
    """One thing the system did (or could not do) with the message."""
    out = {"what": " ".join(str(what or "").split()), "status": status if status in STATUSES else NOTHING}
    if where:
        out["where"] = " ".join(str(where).split())
    if why:
        out["why"] = " ".join(str(why).split())
    if how:
        out["how_the_place_was_found"] = how
    return out


_PLACE_HOW = {"they clicked it on the model": "they clicked it",
              "the whole model": "the whole part"}

#: engines/promises.turn_outcome's statuses, as the did-list says them
_TURN_STATUS = {"set": SET, "set_differently": SET_DIFFERENTLY, "not_placed": NOT_PLACED, "waiting": WAITING}


def did_from_turn(entries: Iterable[Mapping]) -> list[dict]:
    """CHAT-llm4: the did-list from the card's own account of one message (engines/promises.turn_outcome: one entry
    per ask read from its words - set, set differently, not placed, waiting). Pure."""
    out = []
    for e in entries or ():
        if not isinstance(e, Mapping):
            continue
        status = _TURN_STATUS.get(str(e.get("status") or ""), NOT_PLACED)
        why = str(e.get("why") or "")
        if status == NOT_PLACED and why.casefold().startswith("not possible"):
            # CHAT-llm12 / NOTE-49: the card's "not possible: about N elements; the finest we can do here is X mm" row
            # is not a place still to click: it cannot be done as asked (the whole size is unchanged)
            status = NOT_POSSIBLE
        if status == WAITING and not why:
            why = "one click on the model says where; then send it again"
        out.append(item(str(e.get("asked") or e.get("quote") or ""), status, where=str(e.get("where") or ""),
                        why=why))
    return out


def plain_of(did: Iterable[Mapping]) -> str:
    """The did-list said plainly, one short sentence per item - the fallback when the model cannot write. Pure."""
    said = []
    for i in did or ():
        what, where, why = (str(i.get(k) or "").rstrip(".") for k in ("what", "where", "why"))
        status = i.get("status")
        if not what:
            continue
        if status == SET:
            said.append(f"{what}: set{' on ' + where if where else ''}.")
        elif status == SET_DIFFERENTLY:
            said.append(f"{what}: the nearest there is{' on ' + where if where else ''}{' - ' + why if why else ''}.")
        elif status == KEPT:
            said.append(f"{what}: kept for the run; the result will say if it was applied.")
        elif status in (NOT_PLACED, WAITING):
            said.append(f"{what}: not set yet{' - ' + why if why else ''}. Click the place on the model and send "
                        "it again.")
        elif status == NOT_POSSIBLE:
            said.append(f"{what}: can't be done{' - ' + why if why else ''}.")
    return " ".join(said)


def turn_spec(session_id: str) -> dict | None:
    """The session's model spec with its card rows ("brief"), as engines/promises.turn_outcome reads it; None when
    there is none yet. Never raises."""
    try:
        from meshpipeline.application import model_spec as SPEC
        facts = SPEC._facts(str(session_id))
        if facts is None:
            return None
        return SPEC.spec_of(SPEC.load(str(session_id)), facts)
    except Exception as exc:  # noqa: BLE001 - the run's own rule for a typed size stands
        logger.info("chat reply: no model spec for the turn (%s)", type(exc).__name__)
        return None


def turn_did(note: Mapping, session_id: str) -> list[dict]:
    """What one message really set, by the card's account (engines/promises.turn_outcome); [] when it holds no ask
    from these words (the plan step's own facts then say it). Never raises."""
    try:
        from meshpipeline.engines import promises as PK
        return did_from_turn(PK.turn_outcome(note, turn_spec(session_id)))
    except Exception as exc:  # noqa: BLE001 - the plan step's facts alone
        logger.info("chat reply: no turn outcome (%s)", type(exc).__name__)
        return []


def did_from_plan_facts(f: Mapping) -> list[dict]:
    """The did-list from the plan step's checklist facts (agents/intake/plan_reply.facts): what was applied and where,
    every other ask with how it is met, what could not be placed, what waits for a click, what sets nothing. Pure."""
    out: list[dict] = []
    for a in f.get("applied") or ():
        place = str(a.get("place") or "")
        how = "your guess from their words: say it as your guess, and that a click on the model moves it" \
            if place.startswith("YOUR guess") else _PLACE_HOW.get(place, place)
        out.append(item(str(a.get("what") or ""), SET, where=str(a.get("where") or ""), how=how))
    for a in f.get("asks_in_this_message") or ():
        if a.get("will_be") == "applied as a setting":
            out.append(item(str(a.get("what") or ""), SET))
        else:
            out.append(item(str(a.get("what") or ""), NOT_POSSIBLE, why=str(a.get("why_not") or "")))
    for line in f.get("flow_lines") or ():
        out.append(item(str(line), KEPT, why="the flow mesher reads it when the run starts; the result says if it "
                                              "was applied"))
    waiting = {str(w.get("words") or "") for w in f.get("which_one") or ()}
    none = {str(n.get("words") or "") for n in f.get("none_found") or ()}
    for w in f.get("which_one") or ():
        out.append(item(str(w.get("words") or ""), WAITING,
                        why=f"the part has {w.get('how_many_there_are')} {w.get('noun') or 'places'} like that; one "
                            "click on the model says which, then send it again"))
    for n in f.get("none_found") or ():
        has = str(n.get("what_the_part_has") or "")
        out.append(item(str(n.get("words") or ""), NOT_PLACED,
                        why=f"the part has no {n.get('kind_asked_for') or 'such places'}"
                            + (f" (it has {has})" if has else "")
                            + "; a click on the face they mean places it"))
    for words in f.get("could_not_place") or ():
        if words in waiting or words in none:
            continue
        out.append(item(str(words), NOT_PLACED, why="could not tell where that is; a click on the model places it"))
    if f.get("kept_for_the_run") and not any(i["status"] in SETS for i in out):
        out.append(item(str((f.get("message") or {}).get("words") or ""), KEPT,
                        why="nothing reads it before the run on this route; the result says whether this mesher "
                            "could apply it"))
    nothing = f.get("sets_nothing")
    if isinstance(nothing, Mapping):
        out.append(item(str((f.get("message") or {}).get("words") or ""), NOTHING,
                        why=str(nothing.get("what_happens") or "")))
    if f.get("not_by_meshing"):
        out.append(item(str((f.get("message") or {}).get("words") or ""), NOT_POSSIBLE,
                        why=str(f.get("not_by_meshing"))))
    return out


def _squash(text: Any) -> str:
    return "".join(ch for ch in str(text or "").lower() if ch.isalnum())


def downgrade_by_card(did: list[dict], card_rows: Iterable[Mapping], said: str) -> list[dict]:
    """CHAT-llm4: a SET item is never said as set while the "Your model" card holds the same words as not found yet
    ("Not found yet: ...", an unplaced row) or not possible: it becomes NOT_PLACED (NOT_POSSIBLE) with the card's
    why. A row is these words' when its quote stands in them (or they in it). Pure."""
    words = _squash(said)
    if not words:
        return list(did)
    bad: list[Mapping] = []
    for r in card_rows or ():
        if not isinstance(r, Mapping):
            continue
        quote = _squash(r.get("quote") or "")
        if not quote or not (quote in words or words in quote):
            continue
        kind = str((r.get("target") or {}).get("kind") or "")
        if kind == "unplaced" or str(r.get("status") or "") == "not_possible":
            bad.append(r)
    if not bad:
        return list(did)
    r = bad[0]
    unplaced = str((r.get("target") or {}).get("kind") or "") == "unplaced"
    why = str(r.get("why") or "") or ("not found on the part yet; a click on the model places it" if unplaced
                                      else "no setting of ours makes it")
    out = []
    for i in did:
        if i.get("status") in SETS:
            i = {**i, "status": NOT_PLACED if unplaced else NOT_POSSIBLE, "why": why}
        out.append(i)
    return out


_ASKS_ADVICE = re.compile(r"^\W*(?:what|whats|what's|how|hows|how's|why|which|is|are|does|do|should|would)\b", re.I)


def their_asks(view: Mapping | None) -> dict | None:
    """CHAT-llm4: the card's list as the user's own asks: a row whose words were a question for advice ("what would
    you recommend around the bolt holes?", "is 5 mm sensible?") is not something they asked for, and is never said as
    one ("your 5 mm and finer mesh on 6 areas"). A request in question form ("can you do 1 mm on the bore?") stays.
    The view with those rows left out (None stays None). Pure."""
    if not isinstance(view, Mapping):
        return None
    rows = [r for r in view.get("rows") or () if not (isinstance(r, Mapping) and _ASKS_ADVICE.match(
        str(r.get("quote") or r.get("words") or "")))]
    return {**view, "rows": rows}


#: CHAT-llm12: the hard cap on the card's read of the newest message made for a reply (the reading's model call; past
#: it the reply goes with the card as it stands, its newest words said as still being read)
CARD_READ_CAP_S = 25.0
#: the card still reading this message when the reply is written: nothing of it is said as set
CARD_READING = ("still being read into the user's model - the 'Your model' card shows what it becomes in a moment; "
                "nothing of it is set yet")
CARD_STALE = "stale"


def card_view(session: Any) -> dict:
    """The "Your model" card as it stands (application/model_spec.view: no model call): {"status": "none"} off the FEA
    route, "stale" while the newest words are not read into it yet, "ready" with its rows. Never raises."""
    try:
        from meshpipeline.application import model_spec as SPEC
        got = SPEC.view(session)
        return dict(got) if isinstance(got, Mapping) else {"status": "none"}
    except Exception as exc:  # noqa: BLE001 - no card
        logger.info("chat reply: the card could not be read (%s)", type(exc).__name__)
        return {"status": "none"}


def read_card(session: Any) -> dict:
    """The card's read of the words as they stand, made here when nobody has made it yet - the same read the console's
    poll makes, shared with it (application/card_read: one model call per message). The reader's question is kept with
    the reading, never handed on. Blocking. Never raises."""
    try:
        from meshpipeline.application import card_read
        got = dict(card_read.read_shared(session) or {})
        got.pop("ask", None)
        if got.get("failed"):
            return {**card_view(session), "failed": True}
        return got
    except Exception as exc:  # noqa: BLE001 - the card as it stands
        logger.info("chat reply: the card was not read (%s)", type(exc).__name__)
        return card_view(session)


async def card_now(session: Any, *, cap_s: float | None = None) -> dict:
    """CHAT-llm12: THE CARD AS IT STANDS WITH THIS MESSAGE. The reply is written from the "Your model" card's rows; when
    the card has not read the newest words yet (status "stale") the reply makes that read itself (`read_card`, shared
    with the console's poll - no poll is waited for), within CARD_READ_CAP_S; a read that fails or runs past the cap
    leaves the card as it stands (stale: the newest words said as still being read). Never raises."""
    got = await asyncio.to_thread(card_view, session)
    if got.get("status") != CARD_STALE:
        return got
    try:
        got = await asyncio.wait_for(asyncio.to_thread(read_card, session),
                                     timeout=CARD_READ_CAP_S if cap_s is None else cap_s)
    except Exception as exc:  # noqa: BLE001 - past the cap: the card as it stands
        logger.info("chat reply: the card's read of the newest words did not finish in time (%s) - session=%s",
                    type(exc).__name__, getattr(session, "id", ""))
        got = await asyncio.to_thread(card_view, session)
    return got


def rows_of_card(card: Mapping | None) -> list[dict]:
    rows = (card or {}).get("rows") or ((card or {}).get("view") or {}).get("rows") or []
    return [dict(r) for r in rows if isinstance(r, Mapping)]


def card_rows_for(rows: Iterable[Mapping], said: str) -> list[dict]:
    """The card's rows read from these words (a row's quote stands in them, or they in it). Pure."""
    words = _squash(said)
    if not words:
        return []
    out = []
    for r in rows or ():
        quote = _squash(r.get("quote") or "")
        if quote and (quote in words or words in quote):
            out.append(dict(r))
    return out


_UNPLACED_WHY = "not found on the model by its name yet - a click on it on the model sets it there"


def did_from_card(rows: Iterable[Mapping], said: str) -> list[dict]:
    """CHAT-llm12: ONE STORY - what this message set, as the "Your model" card holds it: each row read from these words
    with what it is about and what became of it (applied: set; next best: set differently, with why; not possible:
    not possible, with why; a place not found on the model: not placed). [] when the card holds no row from these
    words. Pure."""
    out = []
    for r in card_rows_for(rows, said):
        target: Mapping = r["target"] if isinstance(r.get("target"), Mapping) else {}
        kind, name = str(target.get("kind") or ""), str(target.get("name") or "")
        what = str(r.get("what") or r.get("quote") or said)
        status, why = str(r.get("status") or ""), str(r.get("why") or "")
        if kind == "unplaced":
            place = name.split(":", 1)[1].strip() if ":" in name else name
            out.append(item(what, NOT_PLACED, where=place, why=why or _UNPLACED_WHY))
        elif status == "not_possible":
            out.append(item(what, NOT_POSSIBLE, where=name, why=why or "no setting of ours makes it"))
        elif status == "next_best":
            out.append(item(what, SET_DIFFERENTLY, where=name, why=why))
        elif status == "applied":
            out.append(item(what, SET, where=name, how="as the 'Your model' card shows it"))
        else:
            out.append(item(what, KEPT, where=name, why="noted on the 'Your model' card; it sets no mesh size"))
    return out


def still_reading(did: Iterable[Mapping]) -> list[dict]:
    """CHAT-llm12: the card has not read this message yet: nothing of it is said as set. Pure."""
    return [{**i, "status": WAITING, "why": CARD_READING} if i.get("status") in SETS else dict(i) for i in did or ()]


def did_by_card(did: list[dict], card: Mapping | None, said: str) -> list[dict]:
    """CHAT-llm12: the did-list as the card stands - the card's rows from these words when it holds any (they are what
    was set), every set item waiting when it is still reading them, else `did` with any item the card holds as not
    found / not possible never said as set. `did` unchanged off the card's route. Pure."""
    card = dict(card or {})
    status = str(card.get("status") or "none")
    if status == "none":
        return list(did)
    if status == CARD_STALE:
        return still_reading(did)
    rows = rows_of_card(card)
    mine = did_from_card(rows, said)
    if mine:
        return mine
    return downgrade_by_card(did, rows, said)


def card_sets_nothing(session: Any, said: str) -> bool | None:
    """CHAT-llm12: whether the card holds these words as setting nothing (every row from them not placed or not
    possible): True / False; None while it is still reading them (or off its route: False). Never raises."""
    card = card_view(session)
    if card.get("status") == CARD_STALE:
        card = read_card(session)               # the same shared read the reply makes (no poll waited for)
    if card.get("status") == CARD_STALE:
        return None
    if card.get("status") != "ready":
        return False
    did = did_from_card(rows_of_card(card), said)
    return bool(did) and not any(i.get("status") in SETS for i in did)


def card_rows(session: Any) -> list[dict]:
    """The "Your model" card's rows as they stand (application/model_spec.view: no model call); [] when there is no
    card or it cannot be read."""
    try:
        from meshpipeline.application import model_spec as SPEC
        got = SPEC.view(session) or {}
        rows = got.get("rows") or (got.get("view") or {}).get("rows") or []
        return [dict(r) for r in rows if isinstance(r, Mapping)]
    except Exception as exc:  # noqa: BLE001 - no card: nothing to downgrade by
        logger.info("chat reply: the card could not be read (%s)", type(exc).__name__)
        return []


# #
# the part's facts
# #

def part_facts(session_id: str) -> dict:
    """What the geometry check measured, trimmed for a reply: each body's size, wall thickness and thin axis, its
    holes (diameter and how many). {} when nothing is measured yet. Never raises."""
    try:
        from meshpipeline.application import model_spec as SPEC
        got = SPEC._facts(str(session_id)) or {}
    except Exception as exc:  # noqa: BLE001 - no part facts: the reply goes without them
        logger.info("chat reply: the part facts could not be read (%s)", type(exc).__name__)
        seen = part_seen_of(str(session_id))
        return {"seen": seen} if seen else {}
    extra = _check_facts(str(session_id))
    bodies = []
    for b in list(got.get("bodies") or ())[:6]:
        if not isinstance(b, Mapping):
            continue
        row: dict[str, Any] = {"name": str(b.get("name") or b.get("id") or "")}
        if b.get("size_mm"):
            row["size_mm"] = [round(float(v), 2) for v in b["size_mm"] if isinstance(v, (int, float))]
        if b.get("thickness_mm"):
            try:
                wall = round(float(b["thickness_mm"]), 3)
                # (with no wall measured the check gives the box's smallest side: that is no wall)
                if not row.get("size_mm") or wall < 0.999 * min(row["size_mm"]):
                    row["typical_wall_mm"] = wall
            except (TypeError, ValueError):
                pass
        if b.get("thin_axis"):
            row["thin_along"] = b["thin_axis"]
        holes = [{"diameter_mm": h.get("diameter_mm"), "count": h.get("count")}
                 for h in b.get("holes") or () if isinstance(h, Mapping) and h.get("diameter_mm")]
        if holes:
            row["holes"] = holes[:8]
        if b.get("bore_diameters_mm"):
            row["bores_mm"] = list(b["bore_diameters_mm"])[:8]
        bodies.append(row)
    seen = part_seen_of(str(session_id))
    if not bodies:
        # a file of surfaces has no body: what the check read of the file still reaches the chat (SURF-20)
        bare = {k: extra[k] for k in ("the_file", "mostly_loose_surfaces", "edges_and_loose_faces") if extra.get(k)}
        return {**({"seen": seen} if seen else {}), **bare}
    out: dict[str, Any] = {"bodies": bodies, "body_count": len(got.get("bodies") or ())}
    if any("typical_wall_mm" in b for b in bodies):
        # CHAT-llm12: a body's typical wall is the middle of its walls, not its thinnest (the thinnest is
        # `thinnest_wall`, measured face by face)
        out["typical_wall_is"] = "the body's typical (middle) wall thickness - not its thinnest"
    if seen:
        out["seen"] = seen
    return {**out, **extra}


def part_seen_of(session_id: str) -> dict | None:
    """CHAT-llm9: what the part looks like, from the look the app took at its pictures after the upload
    (application/part_seen) - marked as an impression from pictures. None when there is none. Never raises."""
    try:
        from meshpipeline.application import part_seen as PS
        return PS.for_chat(PS.load(str(session_id)))
    except Exception as exc:  # noqa: BLE001 - the numbers alone
        logger.info("chat reply: no understanding of the part (%s)", type(exc).__name__)
        return None


#: a message about the part itself - its shape, what it is - is answered with the part's views in sight
_ABOUT_THE_PART = re.compile(r"\b(?:what(?:'s| is)? (?:this|it|that)\b|this part|the part|shape|look(?:s|ing)? like|"
                             r"geometry|the model|the cad|feature|describe|see|"
                             # CHAT-llm12: "is this more of a CFD part or an FEA part, would you say?" is about the part
                             r"what (?:kind|type|sort) of|would you say|is (?:it|this) (?:a|an|more)\b|"
                             r"\b(?:cfd|fea)\b[^?.]{0,40}\bpart\b)", re.I)


def wants_views(words: str, conversation: Sequence[Any] = ()) -> bool:
    """Whether this turn is one where the part's pictures help: the user's first message, or one about the part's
    shape or what it is. Every other turn goes on the stored understanding alone (the context budget). Pure."""
    users = [m for m in conversation or () if isinstance(m, Mapping) and m.get("role") == "user"]
    first = len(users) <= 1
    return first or bool(_ABOUT_THE_PART.search(str(words or "")))


#: a message about how a delivered mesh came out - the turn its pictures help (CHAT-llm10)
_ABOUT_THE_RESULT = re.compile(r"\b(?:how (?:did|does|is) (?:it|the mesh|that)|came out|turn(?:ed)? out|look(?:s|ing)?|"
                               r"show|see|worst|quality|hot ?spots?|bad|ugly|good|where|picture|finer|coarser|"
                               r"changed?|differen\w*|compare|before|after|last time)\b", re.I)


def wants_mesh_views(words: str) -> bool:
    """Whether this turn after delivery is one where the delivered mesh's pictures help (a question on how it came
    out, where it is worst, what changed); every other turn goes on its numbers alone (the context budget). Pure."""
    return bool(_ABOUT_THE_RESULT.search(str(words or "")))


def chat_sees_pictures() -> bool:
    """Whether the chat role's route takes pictures."""
    try:
        from meshpipeline.agents.intake.settings import chat_route
        from meshpipeline.contracts.model_routing import Capability
        return Capability.MULTIMODAL in chat_route().required_capabilities
    except Exception:  # noqa: BLE001 - not known: no pictures
        return False


def part_views(session_id: str, words: str, conversation: Sequence[Any] = ()) -> list[str]:
    """The part's views (data URLs) for this turn, when the chat route sees pictures and the turn is one they help.
    [] otherwise. Never raises."""
    if not session_id or not chat_sees_pictures() or not wants_views(words, conversation):
        return []
    try:
        from meshpipeline.application import part_seen as PS
        return PS.view_urls(str(session_id))
    except Exception:  # noqa: BLE001 - the words alone
        return []


_FACE_ID = re.compile(r"^(?:Part_(\d+)_)?Face_(\d+)$", re.I)


def face_words(face_id: str) -> str:
    """A CAD face as the screen names it ("Face_3" -> "face 3", "Part_2_Face_7" -> "part 2, face 7"). Pure."""
    m = _FACE_ID.match(str(face_id or "").strip())
    if not m:
        return str(face_id or "").replace("_", " ")
    return f"{'part ' + m.group(1) + ', ' if m.group(1) else ''}face {m.group(2)}"


def _check_facts(session_id: str) -> dict:
    """What else the stored part check measured, for describing the shape: its features by kind (bores, fillets,
    flat faces...) with their names, whether the CAD was found clean, and the check's own one-line reading when it has
    one. {} when there is nothing more. Never raises."""
    try:
        from meshpipeline.application.geometry_check import read_check
        from meshpipeline.application.part_matches import parts_seen
        check = read_check(session_id) or {}
        out: dict[str, Any] = {}
        kinds: dict[str, int] = {}
        names: list[str] = []
        for r in (parts_seen(check) or {}).get("table") or ():
            if isinstance(r, Mapping) and r.get("feature"):
                k = str(r.get("kind") or "feature")
                kinds[k] = kinds.get(k, 0) + int(r.get("count") or 1)
                if r.get("name") and len(names) < 12:
                    names.append(str(r["name"]))
        if kinds:
            out["features_by_kind"] = kinds
            out["feature_names"] = names
        # CHAT-llm12: THE THINNEST WALL, AS THE PART PANEL SHOWS IT (cad/fea_measure: rays along the inward normal
        # from every face) - its value and its face; the bodies' typical walls are labelled typical, never smallest
        from meshpipeline.cad.fea_measure import FACT_KEY
        rec = (check.get("facts") or {}).get(FACT_KEY)
        if isinstance(rec, Mapping):
            got_t = rec.get("thickness")
            thick: Mapping = got_t if isinstance(got_t, Mapping) else {}
            if thick.get("min_mm") is not None:
                out["thinnest_wall"] = {"mm": round(float(thick["min_mm"]), 2),
                                        **({"where": face_words(str(thick["face"]))} if thick.get("face") else {}),
                                        "measured": "the part check's wall measurement, as the part panel shows it"}
            counts = {str(k): int(v) for k, v in (rec.get("counts") or {}).items() if v}
            if counts:
                from meshpipeline.application.fea_check import hot_spot_words
                out["stress_raisers_found"] = hot_spot_words(counts)
        # PLAN-fea-46: THE OFFERS TO MESH OVER SMALL FEATURES, with their measured cost - said as the stage says them
        # ("meshed at the size around them"; never removed), taken by a yes in words or the stage's button
        from meshpipeline.application.fea_check import PLAN_FACT_KEY
        from meshpipeline.engines import fea_feature_offers as FO
        nxt = FO.next_run_offers(session_id, None, check.get("facts"))      # the plan the next run will mesh
        offers = FO.chat_facts(nxt if nxt is not None else
                               ((check.get("facts") or {}).get(PLAN_FACT_KEY) or {}).get("offers"))
        if offers:
            out["offers_to_mesh_over_small_features"] = {
                "offers": offers,
                "how_to_say_them": ("Say an offer in plain words: the features, about how much of the mesh they cost, "
                                    "that they can be meshed at the size around them, and its trade_off in one short "
                                    "sentence - every time you mention an offer or take a yes to one. Never recommend "
                                    "an offer yourself: state the cost and the trade-off and let the user decide. "
                                    "Never say a feature is removed or simplified away: it keeps its shape. The user takes one by saying yes to it in "
                                    "words, or by the 'Use the coarser size' button under Mesh size; keeping them fine "
                                    "is doing nothing. One is taken when the user's notes hold its ask on its faces.")}
        # CHAT-F3: THE PLAN'S OWN THINNEST WALL - a thin spot the panel's wall rays miss (exercise_jion: 1.68 mm on
        # Face_7 under a panel's 2 mm) is the thinnest wall said, with its face, its point and the planned count there
        from meshpipeline.application import mesh_lookup
        # PLAN-fea-45: a wall the size typed holds coarser is said at that size and the count it gives (a warning)
        planned = mesh_lookup.planned_thinnest_wall(mesh_lookup.kept_plan(session_id),
                                                    held=mesh_lookup.costed_held_walls(session_id))
        if planned and mesh_lookup.notes_state(session_id) == mesh_lookup.NOTES_PENDING:
            # CHAT-N8: the notes are being read or costed (or wait for the part's sizing): where the wall is and how
            # thick, never the earlier plan's size or count on it
            planned = mesh_lookup.wall_while_pending(planned)
        rays = out.get("thinnest_wall") or {}
        if planned.get("mm") and (not rays.get("mm") or float(planned["mm"]) < float(rays["mm"]) - 0.005):
            if rays:
                out["wall_rays_thinnest"] = rays
            out["thinnest_wall"] = planned
        # SURF-20: A FILE WITH NO CLOSED SOLID - the check's own reading (the part panel's "No closed solid" line):
        # its FEA mesh can only be a shell, and that is still an FEA mesh (dev, 11 Dec, sample_hard_top.3dm)
        from meshpipeline.application import surface_check
        from meshpipeline.application.fea_check import check_live
        file_fact = surface_check.chat_fact(check.get("facts") or {}, live=check_live(check))
        if file_fact:
            out["the_file"] = file_fact
        # LOOSE-1: solids with surfaces in no solid beside them - what a solid mesh leaves out, by share of the area
        from meshpipeline.application import loose_surface
        loose = loose_surface.chat_fact(check.get("facts") or {})
        if loose:
            out["surfaces_in_no_solid"] = loose
        # LOOSE-3: a model that is mostly loose surfaces - what it is and how it is meshed, the plan card's words
        mostly = loose_surface.chat_count_fact(check.get("facts") or {})
        if mostly:
            out["mostly_loose_surfaces"] = mostly
        # VIEW-1: the part's edges and loose faces, counted as the stage's Health view shows them
        from meshpipeline.cad import edge_health
        edges = edge_health.words((check.get("facts") or {}).get(edge_health.FACT_KEY))
        if edges:
            out["edges_and_loose_faces"] = edges
        prop = check.get("proposal") or {}
        if "defect_code" in prop:
            out["cad_clean"] = not prop.get("defect_code")
        said = prop.get("understanding")
        if isinstance(said, str) and 0 < len(said) <= 300:
            out["check_reads_it_as"] = said
        return out
    except Exception as exc:  # noqa: BLE001 - the bodies alone
        logger.info("chat reply: no extra check facts (%s)", type(exc).__name__)
        return {}


# #
# CHAT-llm11: what the part check settled, and each part's treatment, as the chat is told them
# #

#: the app's internal record of a stage (application/geometry_confirmation, the console's geometry form): read by the
#: intake, never words for the user
INTERNAL_MARKS = ("GEOMETRY CHECK (confirmed by the user):", "GEOMETRY CHECK (drawing your part):")
_INTERNAL = re.compile(r"GEOMETRY CHECK \((?:confirmed by the user|drawing your part)\)|\binput_kind\b|"
                       r"\bmesh_fidelity\b|\b(?:solid|fluid|body)-(?:body|assembly|domain|surface)\b", re.I)
_TREATMENT_WORDS = {"shell": "a shell (mid-surface, plate elements)", "solid": "a solid (tetrahedra)",
                    "solid_hex": "a solid, hex asked", "leave_out": "left out of the mesh"}
_JOINED = re.compile(r"Parts connected: (bonded|contact|not joined)")
#: CHAT-llm12: how a shell-and-solid model is joined, as the run builds it (engines/shell_links SHLINK-1/2,
#: engines/body_treatment TIED_WORDS): ties, never shared nodes - a model told only "bonded" said "sharing nodes"
MIX_JOINED = ("each solid part is tied to the shells where they meet by constraint equations (CalculiX / Abaqus "
              "*EQUATION, Nastran MPC, Ansys CE) - not by shared nodes; the result counts the ties. A solid that "
              "meets no shell edge or face is not tied, and bolted or contact joins are not tied either - the result "
              "says which")
_SHELLISH, _SOLIDISH = {"shell"}, {"solid", "solid_hex"}


def is_internal(m: Any) -> bool:
    """A stored message that is the app's own record of a stage, not words anyone said. Pure."""
    return isinstance(m, Mapping) and str(m.get("content") or "").lstrip().startswith(INTERNAL_MARKS)


def leaks(text: str) -> str:
    """The app's internal record quoted in a reply ("" when none is): the stage marks, its enum words. Pure."""
    m = _INTERNAL.search(str(text or ""))
    return m.group(0) if m else ""


def without_internal(text: str) -> str:
    """`text` with any paragraph that quotes the app's internal record left out (the intake loop's answer, which reads
    that record and has no correction ask). Pure."""
    paras = re.split(r"\n\s*\n", str(text or ""))
    return "\n\n".join(p for p in paras if not leaks(p)).strip()


def parts_as_set(session_id: str) -> dict | None:
    """CHAT-llm11: each part's treatment as the user's model sets it for the run (application/model_spec.for_run, the
    "Your model" card with the user's edits) - which part is a shell, which a solid, which left out - by the part's
    name, with the joins the model holds. None when the model sets no treatment. Never raises."""
    try:
        from meshpipeline.application import model_spec as SPEC
        from meshpipeline.contracts import model_spec as MS
        spec = SPEC.for_run(str(session_id))
        said = MS.treatments(spec)
        if not said:
            return None
        facts = SPEC._facts(str(session_id)) or {}
        names = {str(b.get("id")): str(b.get("name") or "") for b in facts.get("bodies") or () if isinstance(b, Mapping)}
        rows = [{"part": names.get(bid) or bid, "meshed_as": _TREATMENT_WORDS.get(kind, kind)}
                for bid, kind in said.items()]
        others = [n or bid for bid, n in names.items() if bid not in said]
        out: dict[str, Any] = {"each_part": rows[:24],
                               "from": "the user's model for the run (the 'Your model' card, with their edits)"}
        if others:
            out["parts_with_none_said"] = others[:24]
        joins = (spec or {}).get("connections")
        if joins:
            out["joins"] = joins[:12] if isinstance(joins, list) else joins
        kinds = set(said.values())
        if kinds & _SHELLISH and kinds & _SOLIDISH:
            out["how_parts_are_joined"] = MIX_JOINED
        return out
    except Exception as exc:  # noqa: BLE001 - the part check's words alone
        logger.info("chat reply: the parts' treatments were not read (%s)", type(exc).__name__)
        return None


def part_check_of(conversation: Sequence[Any], each_part: Mapping | None = None) -> dict | None:
    """CHAT-llm11: what the part check settled, from the stage's stored record, in fields the model can say in its own
    words - never the record's text. With each part's treatment set (`each_part`), the record's one "meshed as" for
    the whole model is left out: the parts' own treatments say it. None before the part is confirmed. Pure."""
    decl = next((str(m.get("content") or "") for m in reversed(list(conversation or ()))
                 if is_internal(m) and str(m.get("content") or "").lstrip().startswith(INTERNAL_MARKS[0])), "")
    if not decl:
        return None
    body = decl.split(":", 1)[1].strip() if ":" in decl else decl
    out: dict[str, Any] = {"confirmed": True}
    if body.startswith("a solid part for structural analysis"):
        out["for"] = "structural analysis (FEA)"
    elif body.startswith("the thermal model"):
        out["for"] = "electronics cooling (thermal)"
    elif "the fluid flows through it" in body:
        out["for"] = "a flow through the part (CFD)"
    elif "the fluid flows around it" in body:
        out["for"] = "a flow around the part (CFD)"
    n = re.search(r"\b(\d+) bodies\.", body)
    if n:
        out["bodies"] = int(n.group(1))
    j = _JOINED.search(body)
    if isinstance(each_part, Mapping) and each_part.get("how_parts_are_joined"):
        # CHAT-llm12: a shell-and-solid model is joined by ties, whatever the record's one word for the parts says
        out["parts_joined"] = "as each_part.how_parts_are_joined says (ties, not shared nodes)"
    elif j:
        out["parts_joined"] = {"bonded": "bonded where they touch (shared nodes)",
                               "contact": "contact where they touch (each part meshed on its own)",
                               "not joined": "not joined - the parts do not touch"}[j.group(1)]
    size = re.search(r"Part size: ([\d.]+ x [\d.]+ x [\d.]+ mm)", body)
    if size:
        out["size"] = size.group(1)
    if each_part:
        out["meshed_as"] = "each part as the user set it (each_part)"
    elif "Meshed as: shell where thin" in body:
        out["meshed_as"] = "shell where thin, solid where thick"
    elif "Meshed as: a shell" in body:
        out["meshed_as"] = "a shell (mid-surface, plate elements)"
    elif out.get("for") == "structural analysis (FEA)":
        out["meshed_as"] = _STAGE_TETS
    clean = re.search(r"Clean check: ([^.]*)", body)
    if clean:
        out["clean_check"] = clean.group(1).strip()
    return out


#: CHAT-llm12: the plan with their newest words, before its numbers land - in the plan card's own words (NOTE-50: the
#: card's base row says "updating for what you typed" and shows no count meanwhile)
PLAN_UPDATING = "being worked out now - the plan card says it is updating for what they typed and shows no count yet"
PLAN_NOT_COSTED = "could not be worked out; the run works its count out when it starts"


def _pending_words(state: str) -> str:
    return PLAN_NOT_COSTED if state == "could not be worked out" else PLAN_UPDATING


def plan_now(view: Mapping | None, plan: Mapping | None = None, *, set_now: bool = False,
             cost: str = "current") -> dict:
    """CHAT-llm11: THE PLAN AS IT STANDS NOW, for the reply - the plan with the user's requirements so far (the cost
    the reading keeps, application/plan_cost: what the card is redrawn from), never the check's first plan once a
    requirement has moved it. When this message set something and that plan is not worked out yet, the first plan is
    given only as what it was before, with the new one said to be coming. Pure."""
    state = cost

    def _m(v: Any) -> dict:
        return dict(v) if isinstance(v, Mapping) else {}
    held = _m((view or {}).get("cost"))
    after = _m(held.get("after"))
    p = _m(after.get("plan"))
    before = _m(held.get("before"))
    if after.get("elements") or p:
        out: dict[str, Any] = {}
        if after.get("elements"):
            out["elements" if not held.get("floor") else "elements_at_least"] = int(after["elements"])
        for k, name in (("base_mm", "size_mm"), ("finest_mm", "finest_mm"), ("finest_where", "finest_where"),
                        ("edges_mm", "edges_mm"), ("element", "element"), ("from_you", "set_by_the_user"),
                        ("not_applied", "not_matched_by_any_setting"), ("sizes_mm", "sizes_mm")):
            if p.get(k) not in (None, "", [], {}):
                out[name] = p[k]
        if before.get("elements"):
            out["elements_before_this_message"] = int(before["elements"])
        if state != "current":
            # CHAT-llm12: the cost on the view is an older reading's - the plan with their newest words is not known
            # (still being worked out, or it could not be worked out), so it is never said as the plan now
            out.pop("elements_before_this_message", None)
            return {"last_worked_out_plan": out, "with_their_newest_requirement": _pending_words(state)}
        out["planned"] = "with the user's requirements so far - the plan the card shows"
        return out
    first = plan_numbers(plan)
    pending = _pending_words(state)
    if set_now and first and not first.get("not_known_yet"):
        return {"before_this_message": {k: v for k, v in first.items() if k != "planned"},
                "with_this_message": pending}
    if state != "current" and first and not first.get("not_known_yet"):
        # CHAT-llm12: their newest requirement is not in these numbers yet (a turn after it, before its cost lands)
        return {"last_worked_out_plan": {k: v for k, v in first.items() if k != "planned"},
                "with_their_newest_requirement": pending}
    return first


#: CHAT-llm13 (dev, 11 Dec, ae02afd5: "FEA, static stress, hex mesh, 4 mm on the whole part" was answered "Say go ... to
#: create the quadratic tetrahedral mesh ... 10-node (quadratic) tetrahedra" beside a card saying "Engine: hex mesh
#: (bricks where the part sweeps)"): THE PLAN THE CHAT IS TOLD IS THE CARD'S. When the user's model makes parts of
#: bricks (or shells beside solids), the plan names that engine and those elements, as the card does (the same source:
#: model_spec.plan_kinds / plan_sizes, the notes' whole-mesh ask); the tetrahedral costing's count, element and
#: default sizes are kept apart, plainly labelled as not this plan
RULE_MODEL_ENGINE = "CHAT-llm13"
TET_ONLY = ("elements", "elements_at_least", "elements_before_this_message", "element_order", "element", "time",
            "finest_mm", "finest_where", "coarsest_mm", "parts_mm")
NOT_THIS_PLAN = ("the tetrahedral costing the part check made - NOT this plan: the user's model makes these parts of "
                 "{what}, so this count, element and these default sizes do not apply; never say them as the plan")
BRICK_SIZE_LATER = "worked out from the part when the run starts (the hexahedra are not sized by the tetrahedral plan)"


def model_plan(session: Any, view: Mapping | None = None) -> dict:
    """What the user's model sets for the plan, from the card's own sources: {"kinds" (model_spec.plan_kinds), "sizes"
    (plan_sizes, mm by body), "whole_mm" (the notes' whole-mesh size ask, as the checklist reads it)}; {} when the model
    sets nothing the stage's own plan does not already say. Blocking; never raises."""
    try:
        from meshpipeline.application import model_spec as SPEC
        kinds = SPEC.plan_kinds(session)
        if not SPEC.plan_engine_words(kinds):
            # CHAT-F5: no reading held yet while the words are read for the first time (NOTE-spec30) - the plan's
            # engine is not known: never the tetrahedral default said as the plan meanwhile
            from meshpipeline.application import card_read
            return {"reading": True} if not kinds and card_read.first_read_pending(session) else {}
        out: dict[str, Any] = {"kinds": list(kinds), "sizes": dict(SPEC.plan_sizes(session))}
        if view is None:
            from meshpipeline.application import part_matches
            view = part_matches.view(session)
        for a in (view or {}).get("asks") or () if isinstance(view, Mapping) else ():
            if isinstance(a, Mapping) and a.get("field") == "global" and a.get("how") == "set":
                try:
                    mm = float(a.get("mm") or 0.0)
                except (TypeError, ValueError):
                    mm = 0.0
                if mm > 0:
                    out["whole_mm"] = mm
                    break
        return out
    except Exception as exc:  # noqa: BLE001 - the plan as the stage made it
        logger.info("chat reply: the model's plan was not read (%s)", type(exc).__name__)
        return {}


#: CHAT-N11: THE PLAN CARD AS THE USER SEES IT, in the writer's facts at the plan step - from the card's own source
#: (application/intake_brief.build_brief), so the chat can never name another engine than the card. Dev, 12 Dec (yacht,
#: "external CFD", "which mesher will you use, and why?"): the card read "Engine: hex core" and the chat answered "a
#: snapped cube mesh", its reasons general knowledge about snappyHexMesh
RULE_CARD_SAID = "CHAT-N11"
ENGINE_NOT_CHOSEN = ("not chosen yet: the app picks it from the part check once the check is done and confirmed, and "
                     "the plan card names it then - say that; never name an engine before the card does")
CARD_SAY = ("the engine is the card's: name only it, and say why from these lines (the ranking's own reasons, and what "
            "the card says it does with this part) - never another mesher, never general knowledge about one")


def ranking_reasons(session: Any, engine: str) -> list[str]:
    """CHAT-N11: why the ranking put `engine` first, in its own words - the kept recommendation's fit for it (its rule in
    words, its reason, its heads-up: engines/fitness.EngineFit, kept on the selection by agents/intake/executor); []
    when none is kept. Pure."""
    from meshpipeline.engines.fitness import RULE_WORDS
    gate = getattr(session, "intake_gate", None)
    sel = gate.get("selection") if isinstance(gate, Mapping) else None
    rec = sel.get("recommendation") if isinstance(sel, Mapping) else None
    fit = next((f for f in (rec or {}).get("fits") or () if isinstance(f, Mapping)
                and str(f.get("engine") or "") == str(engine)), None) if isinstance(rec, Mapping) else None
    if fit is None:
        return []
    out = [RULE_WORDS.get(str(fit.get("rule") or ""), ""), str(fit.get("reason") or ""),
           str(fit.get("heads_up") or "")]
    return [x.strip() for x in out if x and x.strip()]


def plan_card_said(session: Any) -> dict:
    """CHAT-N11: the plan card as it is on screen - its engine, what the card's Checked line says that engine does with
    this part, the ranking's reasons, its input and purpose - from the card's own builder; the engine said as not chosen
    yet when the card names none. Blocking (store reads); never raises."""
    try:
        from meshpipeline.application.intake_brief import build_brief
        card = build_brief(session) or {}
    except Exception as exc:  # noqa: BLE001 - said as not chosen: never a guess
        logger.info("chat reply: the plan card was not read (%s)", type(exc).__name__)
        card = {}
    if not card.get("engine") or not card.get("engine_label"):
        return {"rule": RULE_CARD_SAID, "engine": ENGINE_NOT_CHOSEN}
    out: dict[str, Any] = {"rule": RULE_CARD_SAID, "engine": str(card["engine_label"])}
    for key, said in (("purpose_label", "purpose"), ("input_kind_label", "input")):
        if card.get(key):
            out[said] = str(card[key])
    checked = next((str(c.get("label")) for c in card.get("checks") or () if isinstance(c, Mapping)
                    and c.get("id") == "engine_compatible" and c.get("status") == "pass" and c.get("label")), "")
    if checked:
        out["checked_line"] = checked
    why = ranking_reasons(session, str(card["engine"]))
    if why:
        out["why_this_engine"] = why
    out["say"] = CARD_SAY
    return out


#: CHAT-N11: the part check's state as the screen shows it (the yacht's answer said "the part check is still being
#: drawn" under a card made from the finished, confirmed check)
CHECK_DRAWN = "being drawn on screen: nothing is chosen or set yet"
CHECK_FAILED = "did not finish"
# (19 Dec: there is no OK to press - the part goes on by itself once read: viewer/geometry_stage autoGo, and the
# server's own, application/check_by_itself; Opus told users three times to press one)
CHECK_DONE = "done; shown on the part panel; it goes on by itself, there is nothing for the user to press or confirm"
CHECK_PLANNING = "done and confirmed by the user; the plan is being made now"
CHECK_PLANNED = "done and confirmed by the user; the plan card is on screen"


def check_confirmed(session_id: str, messages: Sequence[Any] = ()) -> bool:
    """Whether the user confirmed the part check: its stored confirmation, else its declaration in the conversation.
    Never raises."""
    from meshpipeline.application.geometry_confirmation import CONFIRMED_MARK
    if any(isinstance(m, Mapping) and m.get("role") == "assistant"
           and str(m.get("content") or "").startswith(CONFIRMED_MARK) for m in messages or ()):
        return True
    try:
        from meshpipeline.application.geometry_check import check_object_key
        from meshpipeline.contracts.object_storage import get_object_store
        get_object_store().get_bytes(object_key=check_object_key(str(session_id), "confirmed.json"))
        return True
    except Exception:  # noqa: BLE001 - ObjectNotFound, or no store: not confirmed
        return False


def check_state(session_id: str, messages: Sequence[Any] = (), *, planned: bool = False) -> dict:
    """CHAT-N11: the part check as it stands - {"state", "the_app_asked" (a question of the app's still waiting for an
    answer, its own words)}; {} with no check. `planned`: the plan is made (the session's request). Never raises."""
    try:
        from meshpipeline.application.geometry_check import read_check
        check = read_check(str(session_id))
    except Exception:  # noqa: BLE001 - nothing said of it
        return {}
    if not isinstance(check, Mapping):
        return {}
    status = str(check.get("status") or "")
    confirmed = check_confirmed(session_id, messages)
    state = (CHECK_PLANNED if planned else CHECK_PLANNING) if confirmed else \
        CHECK_DRAWN if status in ("pending", "scouted") else CHECK_FAILED if status == "failed" else CHECK_DONE
    out: dict[str, Any] = {"rule": RULE_CARD_SAID, "state": state}
    took = (check.get("progress") or {}).get("current") if isinstance(check.get("progress"), Mapping) else ""
    if confirmed or status not in ("pending", "scouted", "failed"):
        if isinstance(took, str) and took.startswith("Checked"):
            out["took"] = took
    if confirmed:
        said = [m for m in messages or () if isinstance(m, Mapping)]
        last = next((m for m in reversed(said) if m.get("role") == "assistant"), None)
        words = str((last or {}).get("content") or "")
        from meshpipeline.contracts.user_notes import system_written
        if words and not system_written(words) and ("?" in words or "tell me what to change" in words.lower()):
            out["the_app_asked"] = words[:400]
    return out


def with_card_engine(part: Mapping | None, card: Mapping | None) -> dict:
    """CHAT-N11: the part's facts with the loose-surface meshing told for the card's engine alone (its Checked line),
    never the other engines' way beside it once the card names one. Unchanged otherwise. Pure."""
    part = dict(part or {})
    mostly = part.get("mostly_loose_surfaces")
    engine = str((card or {}).get("engine") or "")
    if not isinstance(mostly, Mapping) or not engine or engine == ENGINE_NOT_CHOSEN:
        return part
    line = str((card or {}).get("checked_line") or "")
    how = {f"with {engine} (the plan card's engine)": line} if line else {}
    part["mostly_loose_surfaces"] = {**{k: v for k, v in mostly.items()
                                        if k != "how_it_is_meshed_for_flow_around_it"},
                                     **({"how_it_is_meshed_for_flow_around_it": how} if how else {})}
    return part


def with_model_engine(plan: Mapping | None, model: Mapping | None) -> dict:
    """CHAT-llm13: `plan` (plan_now / plan_numbers) as the card says it for a model of bricks or of shells and solids: the
    engine and elements the model makes, the size it sets (its own size on a part, else the size typed for the whole
    mesh, else the plan's size when the user typed it, else worked out at the run), and the tetrahedral costing's own
    figures under tetrahedral_costing_not_this_plan. Unchanged with no such model. Pure."""
    plan = dict(plan or {})
    kinds = set((model or {}).get("kinds") or ())
    from meshpipeline.application import model_spec as SPEC
    engine = SPEC.plan_engine_words(sorted(kinds))
    if not engine and (model or {}).get("reading"):
        return _while_read(plan)
    if not engine:
        return plan
    if "solid_hex" in kinds:
        element = SPEC.PLAN_HEX_ELEMENTS + ("; tetrahedra on the other solid parts" if "solid" in kinds else "")
        what = "hexahedra"
    else:
        element = "plate elements on the shell parts, tetrahedra on the solid parts"
        what = "shells and solids"
    sizes = sorted(float(v) for v in ((model or {}).get("sizes") or {}).values() if v)
    whole = (model or {}).get("whole_mm")

    def one(p: Mapping) -> dict:
        p = dict(p)
        tet = {k: p.pop(k) for k in TET_ONLY if k in p}
        p["engine"] = engine
        p["element"] = element
        # CHAT-F5 (dev, 11 Dec, e1289dce: "what will the mesh be?" -> "Second-order 10-node tetrahedral elements"):
        # the notes' reading matched "hex mesh" to no setting of ITS OWN (plan_now's not_matched_by_any_setting), and
        # the model took that as no bricks; the user's model makes them, so that quote is applied - by the model
        unmatched = [str(q) for q in p.get("not_matched_by_any_setting") or ()]
        mine = [q for q in unmatched if _MODEL_WORDS[what].search(q)]
        if mine:
            rest = [q for q in unmatched if q not in mine]
            if rest:
                p["not_matched_by_any_setting"] = rest
            else:
                p.pop("not_matched_by_any_setting", None)
            p["applied_by_your_model"] = {"quotes": mine, "what_this_is": APPLIED_BY_MODEL.format(what=what)}
        if "solid_hex" in kinds:
            typed = "sizes" in set(p.get("set_by_the_user") or ())
            if sizes:
                p["size_mm"] = sizes[-1]
                if sizes[0] < sizes[-1]:
                    p["finest_mm"] = sizes[0]
            elif whole:
                p["size_mm"] = float(whole)
            elif not typed:
                tet["size_mm"] = p.pop("size_mm", None)
                p["size"] = BRICK_SIZE_LATER
        tet = {k: v for k, v in tet.items() if v not in (None, "", [], {})}
        if tet:
            p["tetrahedral_costing_not_this_plan"] = {**tet, "what_this_is": NOT_THIS_PLAN.format(what=what)}
        return p
    nested = [k for k in ("last_worked_out_plan", "before_this_message") if isinstance(plan.get(k), Mapping)]
    if nested:
        for k in nested:
            plan[k] = one(plan[k])
        plan.setdefault("engine", engine)
        plan.setdefault("element", element)
        return plan
    return one(plan)


#: CHAT-F5: the words the user's model answers - a quote the notes' reading matched to no setting is applied by it
_MODEL_WORDS = {"hexahedra": EW.HEX_RX,                    # CHAT-N2: the one shared set of hex words
                "shells and solids": re.compile(r"\bshell|mid-?surface|\bplate", re.I)}
APPLIED_BY_MODEL = ("these words ARE applied: the user's model (the 'Your model' card) makes these parts {what}, which "
                    "is the plan's engine - the notes' reading matched them to no setting of its own, which does not "
                    "mean they are left out")
#: CHAT-F5: the plan while the user's words are read into their model for the first time
ENGINE_BEING_READ = ("being read from the user's words into their model now - the plan card shows the engine and the "
                     "elements in a moment; say that, and never name tetrahedra or any element as the plan meanwhile")
DEFAULT_NOT_PLAN = ("the default tetrahedral costing, made before the user's words were read into their model - it may "
                    "not be this plan (their words may ask for hexahedra or shells); never say it as the plan")


def _while_read(plan: Mapping) -> dict:
    """CHAT-F5: the plan while the words are read for the first time - its engine and elements said as being read, the
    tetrahedral costing kept apart as possibly not this plan. Pure."""
    def one(p: Mapping) -> dict:
        p = dict(p)
        tet = {k: p.pop(k) for k in TET_ONLY if k in p}
        p["engine_and_elements"] = ENGINE_BEING_READ
        if tet:
            p["tetrahedral_costing_not_this_plan"] = {**tet, "what_this_is": DEFAULT_NOT_PLAN}
        return p
    plan = dict(plan or {})
    nested = [k for k in ("last_worked_out_plan", "before_this_message") if isinstance(plan.get(k), Mapping)]
    for k in nested:
        plan[k] = one(plan[k])
    return plan if nested else one(plan)


_MM = re.compile(r"(\d+(?:\.\d+)?|\.\d+)\s*(?:mm|millimet(?:er|re)s?)\b", re.I)
#: how far a size the plan holds may be from the size asked and still be that size (a whole-part size is planned at
#: the middle of its band, plan_cost.plan_facts)
SIZE_TOLERANCE = 0.3


def _sizes_in(v: Any) -> list[float]:
    if isinstance(v, bool):
        return []
    if isinstance(v, (int, float)):
        return [float(v)]
    if isinstance(v, Mapping):
        return [x for w in v.values() for x in _sizes_in(w)]
    if isinstance(v, (list, tuple)):
        return [x for w in v for x in _sizes_in(w)]
    return []


def reader_question(session_id: str) -> str:
    """CHAT-llm12: what the model reader (application/model_spec) still needs from a click on the part - its open
    question, kept with its reading. It is never posted as a bubble of its own; it is in the writer's note, for the
    model to mention when it matters, in its own words. "" when there is none. Never raises."""
    try:
        from meshpipeline.application import model_spec as SPEC
        got = SPEC.load(str(session_id)) if session_id else {}
        q = (got.get("read") or {}).get("question") if isinstance(got, Mapping) else ""
        return " ".join(str(q or "").split())[:300]
    except Exception as exc:  # noqa: BLE001 - none said
        logger.info("chat reply: no reader question (%s)", type(exc).__name__)
        return ""


def agree_with_plan(did: Sequence[Mapping], planned: Mapping | None) -> list[dict]:
    """CHAT-llm12: THE DID-LIST AGREES WITH THE PLAN before the model speaks. Only against a plan worked out WITH the
    user's requirements so far (plan_now's "planned"): an item said set whose words the plan matched to no setting
    (its not_matched_by_any_setting quotes) is not possible as asked; one said set at a size in mm the plan holds at
    no size near (sizes, finest, edges; SIZE_TOLERANCE) is set differently, with the plan's sizes as the why. Any
    other plan (still being worked out, or none) changes nothing. Pure."""
    out = [dict(i) for i in did or ()]
    p = planned if isinstance(planned, Mapping) else {}
    if not p.get("planned"):
        return out
    unmatched = [" ".join(str(q).split()).casefold() for q in p.get("not_matched_by_any_setting") or ()]
    held = [x for k in ("size_mm", "finest_mm", "edges_mm", "sizes_mm") for x in _sizes_in(p.get(k)) if x > 0]
    for i in out:
        if i.get("status") not in SETS:
            continue
        what = " ".join(str(i.get("what") or "").split()).casefold()
        if what and any(q and (q in what or what in q) for q in unmatched):
            i["status"] = NOT_POSSIBLE
            i["why"] = "the plan matched these words to no setting, so they are not in it"
            continue
        asked = [float(m) for m in _MM.findall(what)]
        if i.get("status") == SET and len(asked) == 1 and held and asked[0] > 0 and not any(
                abs(h - asked[0]) <= SIZE_TOLERANCE * asked[0] for h in held):
            i["status"] = SET_DIFFERENTLY
            i["why"] = (f"the plan as worked out holds {', '.join(f'{h:g}' for h in sorted(set(held)))} mm, "
                        f"not {asked[0]:g} mm")
    return out


def plan_numbers(plan: Mapping | None) -> dict:
    """The plan's own numbers (application/fea_check.planned_sizes), as the reply may say them. Pure."""
    plan = dict(plan or {})
    keep = ("coarsest_mm", "parts_mm", "finest_mm", "finest_where", "elements", "time", "element_order")
    out = {k: plan[k] for k in keep if plan.get(k)}
    if out.get("element_order"):
        # CHAT-llm12: the element the plan card shows, from the plan itself (never told from elsewhere)
        from meshpipeline.application.plan_cost import _ELEMENT_WORDS
        out["element"] = _ELEMENT_WORDS.get(int(out["element_order"]), "tetrahedra")
    if out:
        out["planned"] = "by the part check, before the user's own requirements"
    elif plan.get("why"):
        out["not_known_yet"] = str(plan["why"])
    return out


# #
# the brief and the prompt
# #

#: when the message being answered reached the app (api/v1/chat sets it): how long it has waited is then a fact
MESSAGE_AT: ContextVar[float | None] = ContextVar("message_at", default=None)
PART_READ_ONCE = ("the part's file was read and measured once, after the upload. The measurements are kept and used for "
                  "every reply: a message does not read, measure or check the part again")
PART_BEING_READ = ("the part's file is being read and measured now. This happens once for an upload, not again for each "
                   "message")
NOT_KNOWN = "not known"


def about_this_app(session_id: str, *, now: float | None = None) -> dict:
    """THE TRUE FACTS ABOUT ITSELF a reply may be asked for (dev, 18 Dec, "why do u take so long to reply, what r u
    doing"): the part is read once, what the app is doing now, how long this message has waited. What is not known is
    said as not known. Never raises."""
    import time
    out: dict[str, Any] = {"this_reply": "you are writing it now, from the conversation and this note"}
    at = MESSAGE_AT.get()
    out["seconds_this_message_has_waited"] = max(0, round((now or time.time()) - at)) if at else NOT_KNOWN
    out["why_an_earlier_reply_took_long"] = NOT_KNOWN
    try:
        from meshpipeline.application.geometry_check import read_check
        check = read_check(str(session_id)) if session_id else None
        if isinstance(check, Mapping) and check.get("status"):
            working = check.get("status") in ("pending", "scouted")
            out["the_part"] = PART_BEING_READ if working else PART_READ_ONCE
            step = (check.get("progress") or {}).get("current") if isinstance(check.get("progress"), Mapping) else ""
            if working and step:
                out["happening_now"] = str(step)
    except Exception:  # noqa: BLE001 - said without it
        pass
    return out


def brief(*, words: str, stage: str, did: Sequence[Mapping] = (), faces: Sequence[Any] = (), pictures: int = 0,
          route: str = "", part: Mapping | None = None, plan: Mapping | None = None, facts: Mapping | None = None,
          next_step: str = "", open_question: str = "", plain: str = "") -> dict:
    """Everything the writer is told about this turn. On a turn where the app did nothing with the message (a
    question, a remark, small talk) the note is their message and the context only - no did-list, next step or plain
    sentence for the model to read back ("nothing changed", "press Proceed"): CHAT-llm12. Pure."""
    labels = [str(f.get("label") or f.get("id") or "") if isinstance(f, Mapping) else str(f) for f in faces or ()]
    did = [dict(i) for i in did or ()]
    acted = any(i.get("status") != NOTHING for i in did)
    out: dict[str, Any] = {
        "stage": stage, "route": route,
        "their_message": {"words": str(words or ""), **({"faces_picked": labels} if labels else {}),
                          **({"pictures": int(pictures)} if pictures else {})},
    }
    if acted:
        out["did_this_turn"] = did
        out["nothing_was_set"] = not any(i.get("status") in SETS for i in did)
    else:
        next_step = plain = ""
    if part:
        out["part"] = dict(part)
    if plan:
        out["plan"] = dict(plan)
    if facts:
        out["facts"] = dict(facts)
    if next_step:
        out["next_step"] = next_step
    if open_question:
        out["open_question"] = open_question
    if plain:
        out["plain_truth"] = plain
    return out


#: THE CHAT WRITER'S WHOLE SYSTEM PROMPT (Areen, 11 Dec: "just make it feel like an actual LLM and meshing/sim
#: expert" - who it is, what it can see, and the one thing that is not style: the truth about the mesh. No length,
#: tone, examples or closing line: the model answers as itself.)
SYSTEM_PROMPT = (
    "You are Hexera's meshing agent: an expert in FEA and CFD meshing and in the simulations those meshes are for. "
    "You are working with the user on the part they uploaded, in the chat of Hexera's console.\n\n"
    "With each of their messages you get the conversation so far and a note from the app about the newest one. The "
    "note holds: their message, with any faces they picked on the part (their_message); the part's measured facts "
    "(part), with what it looks like when the app has looked at renders of it (part.seen: an impression from "
    "pictures, not read from the CAD) - on some turns the renders themselves come with the note; what the user "
    "confirmed on the part check (part.part_check) and how each part is to be meshed, by name (part.each_part); the "
    "mesh plan as it stands now and its numbers (plan); where things stand and what the mesh is for, once known "
    "(stage, route); what the app actually did with this message, when it did something (did_this_turn - each "
    "item set, set_differently, kept_for_the_run, not_placed, waiting_for_a_click, not_possible or nothing_to_set, with where and why); other facts the app holds "
    "(facts); the same facts said plainly (plain_truth); and what the user can do next at this step (next_step). The "
    "user sees the part, the plan card and the conversation on their screen; they do not see the note.\n\n"
    "Be truthful about the mesh: say something was set, changed or meshed only when did_this_turn says so, and do not "
    "invent facts about this part, or numbers for its mesh, that the note does not hold.\n\n"
    # CHAT-llm12: what the app can act on, as a fact (asked the weather, the chat offered to check it for a postcode)
    "What you can act on: only this console's work - the part they uploaded, its mesh plan and their requirements for "
    "it, and the meshes made from it. When look_up_mesh is offered you may call it to read the mesh, or its plan, at a "
    "place (a face, a body, a kind of place such as a hole or the thinnest wall); you have no other tools and no "
    "connection to anything outside this console: you "
    "cannot look up or check anything else (the weather, the news, the time, the web, their files or accounts) and "
    "you know nothing about them beyond what the conversation says.\n\n"
    # dev, 18 Dec (session f6682737): asked "why do u take so long to reply", it said every message measured the part,
    # checked it and looked at renders again - none of it true
    "Asked about yourself or the app - what you are doing, how a reply is made, why one took long - answer from "
    "about_this_app in the note and nothing else. What it does not hold you do not know: say plainly that you don't know. "
    "Never describe steps, checks, measurements or pictures as the reason, and never guess how the app works.\n"
)


def compose_system() -> str:
    return SYSTEM_PROMPT


def _history(conversation: Sequence[Any]) -> list[dict]:
    """The conversation as the writer sees it: the last HISTORY messages before the user's latest, each trimmed; a
    turn the application sent in the user's name is said as what the user did."""
    def system_written(text: Any) -> bool:
        try:
            from meshpipeline.contracts.user_notes import system_written as said_by_the_app
        except Exception:  # noqa: BLE001 - no such reader: every turn as typed
            return False
        return bool(said_by_the_app(text))
    msgs = [m for m in conversation or () if isinstance(m, Mapping) and m.get("role") in ("user", "assistant")]
    if msgs and msgs[-1].get("role") == "user":
        msgs = msgs[:-1]
    out = []
    for m in msgs[-HISTORY:]:
        text = str(m.get("content") or "").strip()
        if not text:
            continue
        if is_internal(m):
            # CHAT-llm11: the stage's stored record is the app's, never words the writer said: what it settled is in
            # the note (part.part_check), in fields
            out.append({"role": "user", "content": "(confirmed the part on the part check - what it settled is in "
                                                   "the note: part.part_check)"
                        if text.startswith(INTERNAL_MARKS[0]) else "(the part check is drawing the part)"})
            continue
        if m.get("role") == "user" and system_written(text):
            text = "(pressed Proceed on the part check)"
        out.append({"role": m["role"], "content": text[:HISTORY_CHARS]})
    return out


def messages_for(b: Mapping, conversation: Sequence[Any] = (), views: Sequence[str] = ()) -> list[dict]:
    """What the model is sent: the system text, the conversation so far, then this turn's brief - with the part's
    renders after it when `views` (data URLs) are given (CHAT-llm9)."""
    text = "Their new message, and what the system did with it:\n" + json.dumps(b, ensure_ascii=False)
    if views:
        content: Any = [{"type": "text", "text": text + f"\n(Renders of their part follow: {len(views)} views.)"},
                        *({"type": "image_url", "image_url": {"url": u}} for u in views)]
    else:
        content = text
    return [{"role": "system", "content": compose_system()}, *_history(conversation),
            {"role": "user", "content": content}]


# #
# the truth guard
# #

_UNIT = (r"mm|millimet(?:re|er)s?|cm|µm|um|microns?|m/s|met(?:re|er)s?|m|inch(?:es)?|%|°\s*c|deg(?:rees)?|"
         r"sec(?:onds?)?|min(?:utes?)?|hours?|k|thousand|million|elements?|cells?|tets?|hexes|nodes?")
#: a number with its unit ("0.5 mm", "360k", "1.2 million elements", "20 m/s")
_WITH_UNIT = re.compile(rf"(?<![\w.])(\d+(?:[.,]\d+)?)\s*(?:x\s*\d+(?:[.,]\d+)?\s*)*({_UNIT})(?![\w/])", re.I)
_LENGTH = re.compile(r"^(?:mm|millimet|cm|µm|um|micron|m$|met|in$|inch)", re.I)
_MAGNITUDE = re.compile(r"^(?:k|thousand|million)$", re.I)
_COUNT_NOUN = re.compile(r"^(?:elements?|cells?|tets?|hexes|nodes?)$", re.I)
#: "2 elements through the wall" is talk about a wall, not a mesh size: a count is a size from here up
COUNT_FROM = 100.0


def _countish(num: str, unit: str) -> bool:
    """A number that states a mesh size: a magnitude ("360k", "1.2 million") or a count of elements from COUNT_FROM."""
    u = unit.strip()
    if _MAGNITUDE.match(u):
        return True
    try:
        return bool(_COUNT_NOUN.match(u)) and float(num) >= COUNT_FROM
    except ValueError:
        return False


#: a claim that the app DID something to this mesh (first person, or "is now set")
_CLAIM = re.compile(r"\b(?:i(?:'| ha)ve (?:set|put|applied|added|changed|made|refined|coarsened)|i set|i applied|"
                    r"i changed|i refined|(?:is|are) now (?:set|applied)|(?:is|are) (?:set|applied)(?! (?:when|once|at|"
                    r"during|by|in|later|before))|has been (?:set|applied|changed)|have been (?:set|applied|changed))\b",
                    re.I)
_NEGATED = re.compile(r"(?:n't|n’t|\bnot|\bnever|\bno|\bnothing|\bnone|\bcannot|\byet to)\b[^.;]{0,30}$", re.I)
_CONDITION = re.compile(r"(?:\bwhether|\bif|\bonce|\bwhen|\bwant me to|\bshall i|\bcould|\bwould)\b[^.;,]{0,40}$",
                        re.I)
#: a sentence about THIS mesh's size (not a textbook figure): "the plan has", "your mesh", "that comes to"
_THIS_MESH = re.compile(r"\b(?:the plan|this mesh|your mesh|the mesh will|it(?:'ll| will) (?:be|have|come)|"
                        r"that(?:'ll| will) (?:be|give|come)|comes? to|you(?:'ll| will) get|planned|we(?:'ll| will) "
                        r"get)\b", re.I)
_SENTENCE = re.compile(r"(?<=[.?!])\s+")


def _norm_num(n: str) -> str:
    n = n.replace(",", ".")
    if "." in n:
        n = n.rstrip("0").rstrip(".")
    return n or "0"


def _numbers(text: str) -> set[str]:
    return {_norm_num(n) for n in re.findall(r"\d+(?:[.,]\d+)?", str(text or ""))}


def _set_values(b: Mapping) -> set[str]:
    """The numbers really set this turn: all of a set item's; of an item set differently, only those of what was set
    instead (its why and place) - never the value asked for."""
    out: set[str] = set()
    for i in b.get("did_this_turn") or ():
        if i.get("status") == SET:
            out |= _numbers(json.dumps(i, ensure_ascii=False))
        elif i.get("status") == SET_DIFFERENTLY:
            out |= _numbers(f"{i.get('why') or ''} {i.get('where') or ''}")
    return out


def _claims(sentence: str) -> bool:
    return any(not (_NEGATED.search(sentence[:m.start()]) or _CONDITION.search(sentence[:m.start()]))
               for m in _CLAIM.finditer(sentence))


#: asking for the file again: "re-export it as a STEP", "upload a closed solid"
_ANOTHER_FILE = re.compile(r"\bre-?(?:export|upload|save)(?:ing|ed)?\b|\b(?:export|upload|send|save)(?:ing)?\s+(?:me\s+)?"
                           r"(?:it|the\s+(?:part|file|model)|this|your\s+(?:part|file|model)|a|an|another)\b[^.?!]*"
                           r"\b(?:again|step|stp|solid|watertight)\b", re.I)
#: ... said as not needed ("no need to re-export it"); "it isn't one closed solid, so re-export it" is an ask
_NOT_NEEDED = re.compile(r"\bno\s+need\b|\bneedn['\u2019]?t\b|\b(?:without|instead\s+of|rather\s+than)\b|"
                         r"(?:\b(?:not|never)|n['\u2019]t)\s+(?:need|have\s+to|necessary|required)", re.I)


def _turns_away(text: str, b: Mapping) -> str:
    """Whether the reply asks for another file when the app's own route takes this one as a solid ("" when not): dev,
    18 Dec, session f6682737 - "a solid mesh needs a STEP re-export" of a file the FEA route then planned."""
    fea = ((b.get("facts") or {}).get(ROUTES_KEY) or {}).get("FEA") or {}
    if not fea.get("goes_ahead") or fea.get("meshed_as") != "solid":
        return ""
    for sentence in _SENTENCE.split(text):
        if _ANOTHER_FILE.search(sentence) and not _NOT_NEEDED.search(sentence):
            return (f"'{sentence.strip()}' asks for another file, but FEA takes this one as it is: {fea.get('how')} "
                    f"(facts.{ROUTES_KEY})")
    return ""


def check(reply: str, b: Mapping, *, conversation: Sequence[Any] = ()) -> str:
    """THE TRUTH CHECK, and only that (CHAT-llm1): what in the reply claims the app DID something it did not, in
    words the model can act on ("" when nothing does). A claim that something was set when did_this_turn set nothing;
    a size claimed as set that did_this_turn does not hold as set; an element or cell count stated for THIS mesh that
    the note, the conversation or their words do not hold. Recommendations, general knowledge and textbook numbers are
    not claims and are never checked; nor is style, length or wording."""
    text = " ".join(str(reply or "").split())
    if not text:
        return "the reply was empty"
    leaked = leaks(text)
    if leaked:
        # CHAT-llm11: the app's internal record is never words for the user
        return (f"it quotes the app's internal record ('{leaked}'), which the user never sees - say what it means in "
                "your own words (part.part_check and part.each_part hold it)")
    did = list(b.get("did_this_turn") or ())
    set_values = _set_values(b)
    turned_away = _turns_away(text, b)
    if turned_away:
        return turned_away
    any_set = any(i.get("status") in SETS for i in did)
    held = _numbers(json.dumps(b, ensure_ascii=False))
    held |= _numbers(" ".join(str(m.get("content") or "") for m in conversation or () if isinstance(m, Mapping)))
    for sentence in _SENTENCE.split(text):
        claim = _claims(sentence)
        if claim and not any_set:
            return (f"'{sentence.strip()}' says the app set or changed something, but nothing was set by this "
                    "message (did_this_turn)")
        for m in _WITH_UNIT.finditer(sentence):
            num, unit = _norm_num(m.group(1)), m.group(2)
            if claim and _LENGTH.match(unit) and num not in set_values:
                return (f"'{m.group(0)}' is said as set, but the values set this turn are "
                        f"{sorted(set_values) or 'none'} (did_this_turn)")
            if num not in held and _countish(num, unit) and _THIS_MESH.search(sentence):
                return (f"'{m.group(0)}' is given as this mesh's count, but the note does not hold that number (the "
                        "plan's own count, if any, is in plan)")
    return ""


# #
# the call
# #

async def _ask_model(messages: list[dict], *, job_id: str, user_id: str) -> str:
    from meshpipeline.contracts import model_inference as llm_router
    # CHAT-llm7: the chat writer's own role (the intake's model unless CHAT_MODEL / CHAT_PROVIDER / CHAT_EFFORT say)
    got = await llm_router.call_chat_model(messages=messages, job_id=job_id, user_id=user_id, name=MODEL_NAME)
    if not getattr(got, "ok", True):
        raise RuntimeError(str(getattr(got, "failure_marker", "") or "no answer"))
    return str(getattr(got, "assistant_text", "") or "").strip()


#: the model call (tests replace it: no live model there)
_ask = _ask_model


#: CHAT-llm13: how many look_up_mesh calls one reply may make before it must answer from what it has
MAX_LOOKUPS = 4


async def _round_model(messages: list[dict], *, tools: list[dict] | None, job_id: str, user_id: str) -> Any:
    from meshpipeline.contracts import model_inference as llm_router
    return await llm_router.call_chat_model(messages=messages, job_id=job_id, user_id=user_id, name=MODEL_NAME,
                                            tools=tools)


#: one model round that may call a tool (tests replace it: no live model there)
_round = _round_model


def asker_with_lookup(lookup: Callable[[Mapping], Any], *, max_calls: int = MAX_LOOKUPS) -> Callable:
    """CHAT-llm13: THE WRITER'S TOOL LOOP - an `ask` (as `_ask`) whose model may call look_up_mesh: each call is
    answered by `lookup(args)` (async, a dict) and the model asked again, until it writes its words (after
    `max_calls` it is asked with no tool). The answer is the model's words alone."""
    async def ask(messages: list[dict], *, job_id: str = "", user_id: str = "") -> str:
        from meshpipeline.agents.intake.agent import LOOK_UP_MESH_TOOL
        from meshpipeline.agents.loop.provider_round import assistant_turn
        msgs, calls = list(messages), 0
        while True:
            got = await _round(msgs, tools=[LOOK_UP_MESH_TOOL] if calls < max_calls else None, job_id=job_id,
                               user_id=user_id)
            if not getattr(got, "ok", True):
                raise RuntimeError(str(getattr(got, "failure_marker", "") or "no answer"))
            asked = list(getattr(got, "tool_calls", None) or ())
            if not asked or calls >= max_calls:
                return str(getattr(got, "assistant_text", "") or "").strip()
            msgs.append(assistant_turn(got))
            for c in asked:
                calls += 1
                try:
                    args = json.loads(c.arguments or "{}") if isinstance(c.arguments, str) else dict(c.arguments)
                except (TypeError, ValueError):
                    args = {}
                if c.name != "look_up_mesh":
                    res: Any = {"not_held": f"no tool named {c.name} here: answer in words"}
                elif calls > max_calls:
                    res = {"not_held": "look_up_mesh limit reached for this reply: answer from what you have"}
                else:
                    res = await lookup(args if isinstance(args, Mapping) else {})
                logger.info("chat reply: look_up_mesh %s", sorted(args) if isinstance(args, Mapping) else "?")
                msgs.append({"role": "tool", "tool_call_id": c.id,
                             "content": json.dumps(res, ensure_ascii=False, default=str)})
    return ask


def _clean(said: str) -> str:
    return str(said or "").strip()


async def with_part_check(b: Mapping, conversation: Sequence[Any] = (), session_id: str = "") -> dict:
    """CHAT-llm11: the note with what the part check settled (part.part_check) and each part's treatment as the user's
    model sets it (part.each_part) - so a mixed model is said as the parts really are, never as the stage's one
    "meshed as". The note unchanged when neither is known. Never raises."""
    out = dict(b)
    try:
        each = await asyncio.to_thread(parts_as_set, str(session_id)) if session_id else None
        check_ = part_check_of(conversation, each)
        if not each and not check_:
            return out
        part = dict(out.get("part") or {})
        if check_:
            part["part_check"] = check_
        if each:
            part["each_part"] = each
        out["part"] = part
    except Exception as exc:  # noqa: BLE001 - the note as it was
        logger.info("chat reply: no part check in the note (%s)", type(exc).__name__)
    return out


_PART_ID = re.compile(r"\bpart[_ ](\d+)\b", re.I)


def part_names(session_id: str) -> dict[str, str]:
    """CHAT-llm12: each body's id and the name the user sees for it ({"Part_6": "Block"}); only real names (never an id
    for itself). {} when there are none. Never raises."""
    try:
        from meshpipeline.application import model_spec as SPEC
        facts = SPEC._facts(str(session_id)) or {}
        out = {}
        for b in facts.get("bodies") or ():
            if not isinstance(b, Mapping):
                continue
            bid, name = str(b.get("id") or ""), " ".join(str(b.get("name") or "").split())
            if bid and name and not _PART_ID.fullmatch(name) and name.casefold() != bid.casefold():
                out[bid] = name
        return out
    except Exception as exc:  # noqa: BLE001 - the note as it is
        logger.info("chat reply: no part names (%s)", type(exc).__name__)
        return {}


def with_part_names(b: Mapping, names: Mapping[str, str]) -> dict:
    """CHAT-llm12: every part the note names by its id ("Part_6", "part 6") named as the user sees it ("Block"), so the
    model never calls a body by a number the screen does not show. Their own words are left as they wrote them.
    Pure."""
    if not names:
        return dict(b)

    def _name(m: re.Match) -> str:
        return names.get(f"Part_{m.group(1)}", m.group(0))

    def _walk(v: Any) -> Any:
        if isinstance(v, str):
            return _PART_ID.sub(_name, v)
        if isinstance(v, Mapping):
            return {k: _walk(w) for k, w in v.items()}
        if isinstance(v, (list, tuple)):
            return [_walk(w) for w in v]
        return v
    return {k: (v if k == "their_message" else _walk(v)) for k, v in b.items()}


def _plan_element(plan: Any) -> str:
    """The element the plan as it stands holds, wherever plan_now put it ("" when it holds none). Pure."""
    if not isinstance(plan, Mapping):
        return ""
    if plan.get("element"):
        return str(plan["element"])
    for k in ("last_worked_out_plan", "before_this_message"):
        if isinstance(plan.get(k), Mapping) and plan[k].get("element"):
            return str(plan[k]["element"])
    return ""


ONE_SOLID = "a solid (its elements are the plan's: plan.element)"
#: the part check's own words for an FEA solid (part_check_of) - the stage's default, not the user's model
_STAGE_TETS = "a solid (tetrahedra)"
#: a plan element that is not all tetrahedra (bricks, or plates beside solids)
_NOT_ALL_TETS = re.compile(r"brick|\bhex|plate|shell", re.I)


def _plan_reading(plan: Any) -> bool:
    """CHAT-F5: whether the plan's engine and elements are still being read from the user's words (_while_read). Pure."""
    if not isinstance(plan, Mapping):
        return False
    return any(isinstance(p, Mapping) and p.get("engine_and_elements") == ENGINE_BEING_READ
               for p in (plan, plan.get("last_worked_out_plan"), plan.get("before_this_message")))


def one_story(b: Mapping) -> dict:
    """CHAT-llm12: THE NOTE TELLS ONE STORY OF THE ELEMENTS. The element a part is meshed with is the plan's (plan
    .element): a part's treatment never says another ("a solid, hex asked" beside a plan of tetrahedra made the chat say
    the plan was hex, then correct itself - dev, 11 Dec). A part treatment that then says no more than the plan does (one
    solid, no shells, nothing left out, no joins) is not given at all. Pure."""
    out = dict(b)
    part: dict = dict(out["part"]) if isinstance(out.get("part"), Mapping) else {}
    each = part.get("each_part")
    element = _plan_element(out.get("plan"))
    check_ = part.get("part_check")
    if isinstance(check_, Mapping) and check_.get("meshed_as") == _STAGE_TETS and (
            _plan_reading(out.get("plan")) or _NOT_ALL_TETS.search(element)):
        # CHAT-F5 (dev, 11 Dec, e1289dce): the stage's own "a solid (tetrahedra)" for an FEA part beside a plan of
        # bricks (or one whose elements are still being read) - the chat said "Second-order 10-node tetrahedral
        # elements" under a card of bricks. The part is a solid; its elements are the plan's
        part = {**part, "part_check": {**check_, "meshed_as": ONE_SOLID}}
        out["part"] = part
    if not isinstance(each, Mapping) or not element:
        return out
    rows = []
    for row in each.get("each_part") or ():
        row = dict(row)
        if row.get("meshed_as") == _TREATMENT_WORDS["solid_hex"] and not any(
                w in element.casefold() for w in ("hex", "brick")):
            row["meshed_as"] = ONE_SOLID
        rows.append(row)
    plain_solid = all(str(r.get("meshed_as") or "").startswith("a solid") for r in rows)
    if plain_solid and not each.get("joins") and not each.get("parts_with_none_said"):
        part = {k: v for k, v in part.items() if k != "each_part"}
        if isinstance(part.get("part_check"), Mapping) and str(part["part_check"].get("meshed_as") or "").startswith(
                "each part"):
            part["part_check"] = {**part["part_check"], "meshed_as": ONE_SOLID}
    else:
        part = {**part, "each_part": {**each, "each_part": rows}}
    out["part"] = part
    return out


#: CHAT-llm12: the hard cap on the look at the part's pictures taken for a turn about the part
SEEN_CAP_S = 25.0
SEEN_PENDING = ("the app could not look at the part's pictures in time for this turn - what it looks like is not "
                "known from the numbers alone")
SEEN_WITH_TURN = "the part's renders come with this turn: what it looks like is in them"


def _has_pictures(session_id: str) -> bool:
    try:
        from meshpipeline.application import part_seen as PS
        from meshpipeline.application.geometry_check import read_check
        return bool(PS.pick_views((read_check(str(session_id)) or {}).get("snapshots")))
    except Exception:  # noqa: BLE001 - not known: no look
        return False


def _look_now(session_id: str, owner_id: str) -> dict | None:
    try:
        from meshpipeline.application import part_seen as PS
        return PS.for_chat(PS.look_now(session_id, owner_id, timeout_s=SEEN_CAP_S))
    except Exception:  # noqa: BLE001 - no look
        return None


async def with_part_seen(b: Mapping, conversation: Sequence[Any], session_id: str, *, owner_id: str = "",
                         cap_s: float | None = None) -> dict:
    """CHAT-llm12: A TURN ABOUT THE PART HAS ITS LOOK. Asked 25 s after the upload, "what can you tell me about this
    part?" was answered "I don't yet have a confirmed read of its shape" (dev, 11 Dec): the scout's look comes only
    after the part is fully measured, and the chat's route takes no pictures. When the turn is about the part, the part
    has pictures and no look is stored: with a chat that sees pictures its renders go with the turn (`part_views`);
    otherwise the look is taken now, on the pictures as they stand (application/part_seen.look_now - one vision call,
    capped at SEEN_CAP_S; the scout's later look then finds it stored). Only a look that fails is said as not known.
    Never raises."""
    out = dict(b)
    try:
        part = dict(out.get("part") or {})
        words = str((out.get("their_message") or {}).get("words") or "")
        if part.get("seen") or not session_id or not wants_views(words, conversation):
            return out
        if not await asyncio.to_thread(_has_pictures, session_id):
            return out
        seen = await asyncio.to_thread(part_seen_of, session_id)
        if not seen and chat_sees_pictures():
            part["seen_with_this_turn"] = SEEN_WITH_TURN
        elif not seen:
            try:
                seen = await asyncio.wait_for(asyncio.to_thread(_look_now, session_id, owner_id),
                                              timeout=SEEN_CAP_S if cap_s is None else cap_s)
            except Exception as exc:  # noqa: BLE001 - past the cap: not known this turn
                logger.info("chat reply: the look at the part did not finish in time (%s) - session=%s",
                            type(exc).__name__, session_id)
                seen = None
            if not seen:
                part["seen_pending"] = SEEN_PENDING
        if seen:
            part["seen"] = seen
        out["part"] = part
    except Exception as exc:  # noqa: BLE001 - the note as it was
        logger.info("chat reply: the part's look was not taken (%s)", type(exc).__name__)
    return out


async def write(b: Mapping, *, conversation: Sequence[Any] = (), fallback: str, where: str = "chat",
                session_id: str = "", user_id: str = "", ask_fn: Callable | None = None,
                extra_check: Callable[[str], str] | None = None, timeout_s: float = TIMEOUT_S,
                retry_timeout_s: float = RETRY_TIMEOUT_S,
                lookup: Callable[[Mapping], Any] | None = None) -> dict[str, str]:
    """The reply to one turn: {"text", "source" (model | model_retry | fallback), "why" (a miss still standing, or
    the failure), "raw"}. The model writes it as it likes; `check` (and `extra_check`, a caller's own truth check)
    may name a false claim about what the app did, which is sent back ONCE for the model to correct - its corrected
    reply is said as written, and a miss still in it is logged and counted, not replaced. `fallback` is said only
    when the model call itself fails or times out. Logged and counted under `where`. Never raises. `lookup` (async
    args -> dict): the model may call look_up_mesh this turn, answered by it (CHAT-llm13)."""
    # the tool loop rides the live model call; a caller or a test that replaced the words-only call keeps it
    ask = ask_fn or (asker_with_lookup(lookup) if lookup is not None and _ask is _ask_model else _ask)
    b = one_story(await with_part_check(b, conversation, session_id))
    b = {**b, "about_this_app": await asyncio.to_thread(about_this_app, str(session_id or ""))}
    if session_id:
        b = with_part_names(b, await asyncio.to_thread(part_names, str(session_id)))
        b = await with_part_seen(b, conversation, str(session_id), owner_id=str(user_id or ""))
    views: list[str] = []
    if session_id:
        # CHAT-llm9: the part's renders, on the turns they help and when the chat route sees pictures
        words = str((b.get("their_message") or {}).get("words") or "")
        views = await asyncio.to_thread(part_views, str(session_id), words, conversation)
    msgs = messages_for(b, conversation, views)
    raw, why = "", ""

    def _miss(text: str) -> str:
        got = check(text, b, conversation=conversation)
        if not got and extra_check is not None:
            try:
                got = extra_check(text) or ""
            except Exception as exc:  # noqa: BLE001 - a broken extra check refuses nothing
                logger.info("chat reply: extra check failed (%s)", type(exc).__name__)
        return got

    for attempt, cap in ((1, timeout_s), (2, retry_timeout_s)):
        try:
            raw = _clean(await asyncio.wait_for(ask(msgs, job_id=f"chat-reply-{session_id}", user_id=user_id),
                                                timeout=cap))
        except Exception as exc:  # noqa: BLE001 - the model call failed or ran out of time: the plain sentence
            why = f"no answer ({type(exc).__name__})"
            break
        miss = _miss(raw)
        if not raw:
            why = miss
            continue
        if attempt == 2 and leaks(raw):
            why = miss
            break                                 # the internal record is never said: the plain sentence instead
        if not miss or attempt == 2:
            if miss:
                _count(where, SOURCE_MISSED)
                logger.warning("chat reply: the corrected reply still claims something not done (%s, %s): %s - said "
                               "as written - session=%s", RULE, where, miss, session_id)
            source = SOURCE_MODEL if attempt == 1 else SOURCE_RETRY
            _count(where, source)
            logger.info("chat reply: written by the model (%s, %s, try %d) - session=%s", RULE, where, attempt,
                        session_id)
            return {"text": raw, "source": source, "why": miss, "raw": raw}
        why = miss
        logger.info("chat reply: the model's reply claims something not done (%s, %s): %s - asked once to correct "
                    "it - session=%s", RULE, where, why, session_id)
        msgs = [*msgs, {"role": "assistant", "content": raw},
                {"role": "user", "content": f"One thing in that reply isn't true: {why}. Please write your reply "
                                            "again with that corrected."}]
    _count(where, SOURCE_FALLBACK)
    logger.warning("chat reply: FALLBACK TEXT USED (%s, %s): %s - session=%s", RULE, where, why, session_id)
    said = str(fallback or "")
    return {"text": without_internal(said) if leaks(said) else said, "source": SOURCE_FALLBACK, "why": why, "raw": raw}


# #
# the plan step's next step, and the intake loop's block
# #

PLAN_NEXT = ("add any mesh requirement in the chat (a size, a finer spot, a count), click faces on the part and say "
             "what they need, or press Proceed on the card to start the mesh")
RUNNING_NEXT = ("watch the run in the box above; once it finishes they can ask about the result or ask for a change "
                "on it")
AFTER_RUN_NEXT = "look at the result, ask about it, or ask for a change on the finished mesh"


BEFORE_ROUTE_NEXT = ("say what the mesh is for in their own words (a flow through or around the part, or its "
                     "strength, stress or vibration), or click faces on the part and say what they need")


def _part_block(part: Mapping | None) -> str:
    if not part:
        return ""
    return ("\n\n## THE PART ON SCREEN, as measured - answer questions about it from these numbers (size in mm, wall "
            "thickness, holes), never from guesses: " + json.dumps(dict(part), ensure_ascii=False) + "\n")


def intake_next_step_block(state: Mapping, part: Mapping | None = None) -> str:
    """CHAT-llm3: what the intake loop is told about where things stand - context, not steering (Areen, 11 Dec): the
    part's measured facts and, with the plan standing or before any route, what is on screen and what the user can
    do. The app adds nothing after the model's answer. `part`: part_facts."""
    from meshpipeline.agents.intake import approval as ap
    if ap.is_live((state.get("intake_gate") or {}).get("approval")):
        return (_part_block(part) + "\n\n## WHERE THINGS STAND: the mesh plan is on the card on screen, and it stays "
                f"as it is unless a tool you call changes it. The user can {PLAN_NEXT}. The app adds nothing after "
                "your reply.\n")
    try:
        from meshpipeline.application import purpose_map as pm
        settled = pm.reading_for(list(state.get("messages") or [])).settled
    except Exception:  # noqa: BLE001 - no reading: the part alone
        return _part_block(part)
    if settled:
        return _part_block(part)
    return (_part_block(part) + "\n\n## WHERE THINGS STAND: the part is on screen; no analysis is chosen yet and "
            "nothing is meshed. The app asks what the mesh is for only when they ask to start; until then they can "
            f"{BEFORE_ROUTE_NEXT}, whenever they like. The app adds nothing after your reply.\n")


#: CHAT-llm1: said when the model cannot reply to small talk or an off-topic message at the plan step
CHAT_FALLBACK = ("I can only help with this part's mesh here. Add a requirement, ask about the plan, or press Proceed on "
                 "the card to start the mesh.")
#: said to a message while a run is going, when the model cannot write the reply (no ids: CHAT-llm5)
RUNNING_FALLBACK = ("The mesh is still being made, so nothing can change in this run now. Watch it in the box above; "
                    "once it finishes, ask about the result or tell me what to change.")



def model_engine_block(model: Mapping | None) -> str:
    """CHAT-llm13: what the intake loop is told when the user's model makes bricks (or shells and solids): the plan's
    engine and elements as the card names them, over the FEA block's default tetrahedra. "" with no such model. Pure."""
    plan = with_model_engine({}, model)
    if plan.get("engine_and_elements"):
        return ("\n\n## THE PLAN'S ENGINE AND ELEMENTS: " + ENGINE_BEING_READ + ". The FEA notes' 'quadratic 10-node "
                "tetrahedra' and the request's element order are the default for an all-tetrahedral part, not "
                "necessarily this plan.\n")
    if not plan.get("engine"):
        return ""
    said = {k: v for k, v in plan.items() if k in ("engine", "element", "size_mm", "finest_mm", "size")}
    return ("\n\n## THE PLAN'S ENGINE AND ELEMENTS (the user's model, as the plan card names them): "
            + json.dumps(said, ensure_ascii=False)
            + ". This is what the plan builds: say this engine and these elements. The FEA notes' 'quadratic 10-node "
              "tetrahedra' - and the request's 'second-order 10-node elements (element_order 2)' - are the default "
              "for an all-tetrahedral part, not this plan; a tetrahedral count or element is never this plan's; a "
              "checklist line saying the hex or shell words were 'not applied' means no setting of the notes' "
              "reading matched them - the user's model applies them.\n")

def card_session_of(state: Mapping) -> Any:
    """CHAT-N11: the session as the card's builder reads it, from an intake turn's state. Pure."""
    from types import SimpleNamespace
    return SimpleNamespace(
        id=str(state.get("session_id") or ""), request_txt=state.get("request_txt"), purpose=state.get("purpose"),
        mesh_engine=state.get("engine") or state.get("mesh_engine"), input_kind=state.get("input_kind"),
        dimensionality=state.get("dimensionality"), domain=state.get("domain"), engine_params=state.get("engine_params"),
        intake_gate=state.get("intake_gate"), intake_patches=state.get("intake_patches"),
        messages=list(state.get("messages") or []), user_notes=list(state.get("user_notes") or []), job_id=None,
        intake_submitted=bool(state.get("request_txt")))


def plan_card_block(card: Mapping | None, check: Mapping | None = None) -> str:
    """CHAT-N11: what the intake loop is told at the plan step - the plan card as it is on screen and the part check's
    state, the same facts the reply writer gets. "" with no card engine and no check. Pure."""
    said = {k: v for k, v in (card or {}).items() if k != "rule"}
    if not said.get("engine") and not check:
        return ""
    st = {k: v for k, v in (check or {}).items() if k != "rule"}
    return ("\n\n## THE PLAN CARD ON SCREEN (" + RULE_CARD_SAID + "): " + json.dumps(said, ensure_ascii=False)
            + (". THE PART CHECK: " + json.dumps(st, ensure_ascii=False) if st else "")
            + ". Asked which engine or mesher, name the card's engine and give why from these lines; never another "
              "mesher, never reasons from general knowledge about one.\n")


async def plan_lead(conversation: Sequence[Any], *, session_id: str = "", user_id: str = "",
                    ask_fn: Callable | None = None, notes: Sequence[Any] = ()) -> str:
    """CHAT-llm6: the model's own words on the plan just made for an FEA part, given the plan's numbers and the part's
    facts - said before the plan's line. "" when the plan's numbers are not known yet or the model cannot write it
    (the line alone stands, as before). Never raises."""
    try:
        from meshpipeline.application import fea_check
        plan = plan_numbers(await asyncio.to_thread(fea_check.planned_sizes, str(session_id)))
        if not plan or plan.get("not_known_yet"):
            return ""
        # CHAT-llm13: the plan as the card names it when the user's model makes bricks (or shells and solids)
        made = SimpleNamespace(id=str(session_id), messages=list(conversation or ()), user_notes=list(notes or ()),
                               request_txt="")
        plan = with_model_engine(plan, await asyncio.to_thread(model_plan, made))
        from meshpipeline.application import mesh_lookup
        if notes and await asyncio.to_thread(mesh_lookup.notes_state, str(session_id), made) not in (
                mesh_lookup.NOTES_NONE, mesh_lookup.NOTES_CURRENT, mesh_lookup.NOTES_NOT_COSTED):
            # CHAT-N8: what they typed is not in these numbers yet (it is being read and costed now): the plan's
            # figures are not said as the plan - the model says the sizes are being worked out with their words
            plan = {**{k: plan[k] for k in ("engine", "element") if plan.get(k)},
                    "sizes_with_their_notes": mesh_lookup.PLAN_PENDING}
        part = await asyncio.to_thread(part_facts, str(session_id))
        msgs = [m for m in conversation or () if isinstance(m, Mapping)]
        words = next((str(m.get("content") or "") for m in reversed(msgs) if m.get("role") == "user"), "")
        b = brief(words=words, stage="the mesh plan was just made and is on the card",
                  did=[item("made the mesh plan shown on the card", SET)], part=part, plan=plan,
                  facts={"what_this_message_is": "the words that go with the plan the app just made; the app's own "
                                                 "line follows them on screen: \"Here's the plan. Tell me any mesh "
                                                 "requirements here, then press Proceed on the card.\""})
        got = await write(b, conversation=[*msgs, {"role": "user", "content": words}], fallback="",
                          where="plan_lead", session_id=session_id, user_id=user_id, ask_fn=ask_fn)
        return got["text"] if got["source"] != SOURCE_FALLBACK else ""
    except Exception as exc:  # noqa: BLE001 - the line alone stands
        logger.info("chat reply: no plan lead (%s) - session=%s", type(exc).__name__, session_id)
        return ""


REVISION_STAGE = ("a finished mesh was delivered; their newest message asks for a change to it, and the app has just "
                  "made a new mesh plan with it for another run - on the card; nothing is meshed again until they "
                  "press Proceed on the card")
REVISION_NEW_PLAN = "a new mesh plan for another run, with their newest words"


async def revision_reply(conversation: Sequence[Any], session: Any, *, job_id: str = "", user_id: str = "",
                         ask_fn: Callable | None = None) -> str:
    """CHAT-llm12: THE REPLY TO A CHANGE ASKED AFTER DELIVERY. "make it finer around the bolt holes, about half the size
    there" was answered by the app's line alone ("Changed from the last run: the written requirements."). The reply is
    the model's: what will change and where, from what - given the delivered mesh as it measured (run_context), the
    card's rows for this message (the card read for it, shared with the console's poll) and the new plan's numbers.
    "" when the model cannot write it (the app's line stands). Never raises."""
    try:
        sid = str(getattr(session, "id", "") or "")
        msgs = [m for m in conversation or () if isinstance(m, Mapping)]
        words = next((str(m.get("content") or "") for m in reversed(msgs) if m.get("role") == "user"), "")
        if not sid or not words.strip():
            return ""
        card = await card_now(session)
        did = did_from_card(rows_of_card(card), words) if card.get("status") == "ready" else []
        if card.get("status") == CARD_STALE:
            did = [item(words, WAITING, why=CARD_READING)]
        did = [item(REVISION_NEW_PLAN, SET, how="the plan card shows it"), *did]
        from meshpipeline.application import fea_check, run_context
        delivered = await run_context.for_chat(str(job_id), sid) if job_id else {}
        plan = with_model_engine(plan_numbers(await asyncio.to_thread(fea_check.planned_sizes, sid)),
                                 await asyncio.to_thread(model_plan, session))
        part = await asyncio.to_thread(part_facts, sid)
        b = brief(words=words, stage=REVISION_STAGE, did=did, part=part, plan=plan,
                  facts={**({"the_delivered_mesh": delivered} if delivered else {}),
                         "what_this_message_is": "the reply to their change; the app's own line follows it on "
                                                 "screen: \"Here's the plan. Tell me any mesh requirements here, then "
                                                 "press Proceed on the card.\""})
        got = await write(b, conversation=msgs, fallback="", where="revision", session_id=sid, user_id=user_id,
                          ask_fn=ask_fn)
        return got["text"] if got["source"] != SOURCE_FALLBACK else ""
    except Exception as exc:  # noqa: BLE001 - the app's line stands
        logger.info("chat reply: no revision reply (%s)", type(exc).__name__)
        return ""


async def while_checking(conversation: Sequence[Any], text: str, *, fallback: str, session_id: str = "",
                         user_id: str = "", ask_fn: Callable | None = None) -> str:
    """CHAT-llm5: the reply to words sent while the part check is being drawn - what they said answered first, then
    what is happening and what to do, kept as the part check's own step (it starts with the drawing mark, which the
    console holds the chat box on). `fallback`: the hold's own line. Never raises."""
    from meshpipeline.application.geometry_hold import DRAWING_MARK
    plain = str(fallback or "")
    said = plain[len(DRAWING_MARK):].strip() if plain.startswith(DRAWING_MARK) else plain
    try:
        part = await asyncio.to_thread(part_facts, str(session_id)) if session_id else {}
        # CHAT-N11: no engine is chosen while the part is drawn - said so, never a mesher guessed from the file
        facts = {"the_plan_card_on_screen": {"rule": RULE_CARD_SAID, "engine": ENGINE_NOT_CHOSEN},
                 "the_part_check": {"rule": RULE_CARD_SAID, "state": CHECK_DRAWN}}
        b = brief(words=text, stage="the part check is being drawn on screen; nothing is meshed yet",
                  did=[item(text, NOTHING, why="the part is still being checked; it goes on by itself once the "
                                               "check is done - there is nothing for the user to press or confirm")],
                  part=part, facts=facts, next_step=said, plain=said)
        got = await write(b, conversation=conversation, fallback="", where="checking", session_id=session_id,
                          user_id=user_id, ask_fn=ask_fn)
        if got["text"] and got["source"] != SOURCE_FALLBACK:
            return f"{DRAWING_MARK} {got['text']}"
    except Exception as exc:  # noqa: BLE001 - the hold's own line stands
        logger.info("chat reply: the part-check reply fell back (%s) - session=%s", type(exc).__name__, session_id)
    return plain


#: CHAT-N11: the stage of a message sent while the part was drawn, answered once the check had moved on meanwhile
MOVED_ON_STAGE = ("their message was sent while the part check was still being drawn; the check has finished since "
                  "(the_part_check says where it stands now) - answer it as things stand now")


def moved_on_plain(card: Mapping, state: Mapping) -> str:
    """CHAT-N11: the true line when the model cannot answer a message the check moved on from: where the check is and
    the card's engine (none named before the card names one). Pure."""
    s = str((state or {}).get("state") or "")
    engine = str((card or {}).get("engine") or "")
    head = "The part check is done and confirmed" if s in (CHECK_PLANNED, CHECK_PLANNING) else "The part check is done"
    if engine and engine != ENGINE_NOT_CHOSEN:
        why = str((card or {}).get("checked_line") or "").rstrip(".")
        return f"{head}. The plan on the card uses {engine}" + (f": {why[:1].lower()}{why[1:]}." if why else ".")
    return f"{head}; the plan is being made now, and the card will name the engine."


def check_moved_on(session_id: str) -> bool:
    """CHAT-N11: whether the part check is no longer being drawn (done, or confirmed) - a reply written meanwhile on
    "being drawn" is not true any more. Never raises."""
    try:
        from meshpipeline.application import geometry_hold as gh
        return gh.hold_applies(str(session_id)) not in ("wait", "queue")
    except Exception:  # noqa: BLE001 - as written
        return False


#: said only when the model cannot answer a message before a route (CHAT-llm12)
BEFORE_ROUTE_FALLBACK = ("Your part is on screen. Ask me anything about it, or tell me what the mesh is for when you "
                         "are ready.")
BEFORE_ROUTE_STAGE = ("the part is on screen and measured; no analysis is chosen yet and nothing is meshed. Their "
                      "words stay in the conversation and are read into the plan once they say what the mesh is for; "
                      "the app asks that itself when they ask to start")


#: the note's key for what each analysis will do with the file (surface_check.routes_for_chat)
ROUTES_KEY = "what_each_analysis_does_with_this_file"


def route_facts(session_id: str, messages: Sequence[Any] = ()) -> dict:
    """What each analysis will do with this session's file, from the stored check. {} when it cannot be read."""
    try:
        from meshpipeline.application import surface_check
        from meshpipeline.application.fea_check import check_live
        from meshpipeline.application.geometry_check import read_check
        check = read_check(str(session_id)) or {}
        return surface_check.routes_for_chat(check.get("facts") or {}, list(messages), live=check_live(check))
    except Exception:  # noqa: BLE001 - said without it
        return {}


#: the reply to words sent while only the file's unit holds the part check up
UNIT_STAGE = ("the part is measured; nothing is being drawn or worked out now. The app is waiting for one thing from the "
              "user: what unit the file's numbers are in")


async def unit_holds(conversation: Sequence[Any], text: str, *, question: str, session_id: str = "", user_id: str = "",
                     ask_fn: Callable | None = None) -> str:
    """Words that are no unit while the unit is all that is missing: answered by the writer, always ending on the unit
    question itself. Never raises."""
    try:
        part = await asyncio.to_thread(part_facts, str(session_id)) if session_id else {}
        b = brief(words=text, stage=UNIT_STAGE, part=part, did=[item(text, NOTHING, why="no unit was named")],
                  facts={"the_app_asks_after_your_reply": question})
        got = await write(b, conversation=conversation, fallback="", where="unit_holds", session_id=session_id,
                          user_id=user_id, ask_fn=ask_fn)
        if got["text"] and got["source"] != SOURCE_FALLBACK:
            return f"{got['text']}\n\n{question}"
    except Exception as exc:  # noqa: BLE001 - the question alone
        logger.info("chat reply: the unit reply fell back (%s) - session=%s", type(exc).__name__, session_id)
    return question


async def before_route(conversation: Sequence[Any], text: str, *, session_id: str = "", user_id: str = "",
                       faces: Sequence[Any] = (), ask_fn: Callable | None = None) -> str:
    """CHAT-llm12: the reply to words before any route is chosen that do not choose one ("lol fair enough", "thanks",
    "what's the weather", "what is this part?") - written by the writer from the conversation and the part, as a
    person would answer them. Whether and when to come back to what the mesh is for is the model's call: it sees
    the conversation, so it sees whether that was asked. Never raises."""
    try:
        part = await asyncio.to_thread(part_facts, str(session_id)) if session_id else {}
        routes = await asyncio.to_thread(route_facts, str(session_id), list(conversation or ())) if session_id else {}
        b = brief(words=text, stage=BEFORE_ROUTE_STAGE, faces=faces, part=part,
                  facts={ROUTES_KEY: routes} if routes else None,
                  did=[item(text, NOTHING, why="no analysis chosen yet")])
        got = await write(b, conversation=conversation, fallback=BEFORE_ROUTE_FALLBACK, where="before_route",
                          session_id=session_id, user_id=user_id, ask_fn=ask_fn)
        return got["text"] or BEFORE_ROUTE_FALLBACK
    except Exception as exc:  # noqa: BLE001 - the plain line
        logger.info("chat reply: the before-route reply fell back (%s) - session=%s", type(exc).__name__, session_id)
        return BEFORE_ROUTE_FALLBACK


def run_facts(job: Any, *, now: Any = None) -> dict:
    """The run's real state for a reply (the job's own row): waiting to start or being made, and for how many minutes.
    {} when there is no row. Pure; never raises."""
    if job is None:
        return {}
    from datetime import UTC, datetime
    raw = getattr(job, "status", None)
    status = str(getattr(raw, "value", raw) or "")
    started = getattr(job, "started_at", None)
    out: dict[str, Any] = {"state": "being made" if started is not None and status == "running" else "waiting to start"}
    try:
        since = started or getattr(job, "created_at", None)
        if since is not None:
            mins = ((now or datetime.now(UTC)) - since).total_seconds() / 60.0
            out["minutes_so_far"] = max(0, int(round(mins)))
    except Exception:  # noqa: BLE001 - no clock: the state alone
        pass
    if int(getattr(job, "current_attempt", 0) or 0) > 1:
        out["note"] = "this is a second try of the run (the first stopped early)"
    return out


async def while_running(conversation: Sequence[Any], text: str, *, fallback: str = "", session_id: str = "",
                        user_id: str = "", ask_fn: Callable | None = None, run: Mapping | None = None) -> str:
    """CHAT-llm5: the reply to a message sent while the run is going - what they said answered first, then where the
    run really is (`run`: run_facts), that nothing in this run can change now and what they can do. `fallback`: the
    authority's own line. Never raises."""
    plain = fallback or RUNNING_FALLBACK
    try:
        b = brief(words=text, stage="the mesh is being made now",
                  did=[item(text, NOTHING, why="the run is already going; nothing in it can change now")],
                  facts={"the_run": dict(run)} if run else None, next_step=RUNNING_NEXT, plain=RUNNING_FALLBACK)
        got = await write(b, conversation=conversation, fallback=plain, where="running", session_id=session_id,
                          user_id=user_id, ask_fn=ask_fn)
        return got["text"]
    except Exception as exc:  # noqa: BLE001 - the plain line stands
        logger.info("chat reply: the running reply fell back (%s) - session=%s", type(exc).__name__, session_id)
        return plain


__all__ = ["AFTER_RUN_NEXT", "while_running", "CHAT_FALLBACK", "KEPT", "MODEL_NAME", "NOTHING", "NOT_PLACED",
           "NOT_POSSIBLE", "PLAN_NEXT", "SYSTEM_PROMPT", "RULE", "RUNNING_FALLBACK", "RUNNING_NEXT",
           "SET", "SOURCE_FALLBACK", "SOURCE_MISSED", "SOURCE_MODEL", "SOURCE_RETRY", "STATS", "STATUSES", "WAITING", "brief",
           "card_rows", "check", "compose_system", "did_from_plan_facts", "downgrade_by_card", "intake_next_step_block",
           "item", "messages_for", "part_facts", "plan_numbers", "write"]
