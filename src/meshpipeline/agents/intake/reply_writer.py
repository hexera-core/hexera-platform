# Responsibility: THE CONVERSATIONAL REPLY WRITER (CHAT-llm1..llm6): one model call per chat turn that answers what the
#       user actually said, as a meshing and simulation expert, from the conversation, the part's facts, the plan's
#       numbers and the list of what the system really did with the message - then a truth guard, one retry with the
#       miss named, and only then the code's plain sentence.
# Owns: the turn brief (did-list, part facts, plan numbers, stage, next step), the writer's prompt blocks, the truth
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
- it answers the user first, in their terms (a real answer to "is 5 mm sensible here?" from the wall thickness and
  hole sizes), says only what the did-list holds as done, says plainly what could not be done and the way on, and
  steers back to the next step for this part;
- THE TRUTH GUARD (`check`) is mechanical and narrow: every length in a sentence that claims something was set must
  be a value the did-list holds as set; a "set / applied / done" claim needs a set item at all; an element or cell
  count must be one the facts hold; any other number with a unit must be in the facts, the conversation or their
  words, or stand in a sentence that offers it as advice ("I'd go about 1.5 mm"). A miss is named to the model and it
  writes the reply once more; only a second miss, a failure or a timeout falls back to the code's plain sentence -
  logged (never shown) and counted in `STATS`, so how often it happens can be measured.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

logger = logging.getLogger(__name__)

RULE = "CHAT-llm1"
#: the first try may take this long, the retry this long (the route's own 120 s per attempt is far longer)
TIMEOUT_S = 9.0
RETRY_TIMEOUT_S = 6.0
#: the longest reply, in characters
MAX_CHARS = 700
#: how much of the conversation the writer sees (messages, and characters per message)
HISTORY = 12
HISTORY_CHARS = 700
#: the name the call is traced under
MODEL_NAME = "ChatReply"

SOURCE_MODEL, SOURCE_RETRY, SOURCE_FALLBACK = "model", "model_retry", "fallback"

# what the system did with one item of the message (the did-list's statuses)
SET = "set"                     # really set now: the plan / card carries it
KEPT = "kept_for_the_run"       # kept; the run reads it and the result says whether it was applied
NOT_PLACED = "not_placed"       # nothing set: the place could not be found - a click on the model places it
WAITING = "waiting_for_a_click"  # nothing set: several places fit - one click says which
NOT_POSSIBLE = "not_possible"   # nothing set: no setting of ours makes it (with why)
NOTHING = "nothing_to_set"      # the words set nothing (context, a question, small talk)
STATUSES = (SET, KEPT, NOT_PLACED, WAITING, NOT_POSSIBLE, NOTHING)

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
    if f.get("kept_for_the_run") and not any(i["status"] == SET for i in out):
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
        if i.get("status") == SET:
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
        return view  # type: ignore[return-value]
    rows = [r for r in view.get("rows") or () if not (isinstance(r, Mapping) and _ASKS_ADVICE.match(
        str(r.get("quote") or r.get("words") or "")))]
    return {**view, "rows": rows}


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
        return {}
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
    if not bodies:
        return {}
    walls = [b["typical_wall_mm"] for b in bodies if isinstance(b.get("typical_wall_mm"), float)]
    out: dict[str, Any] = {"bodies": bodies, "body_count": len(got.get("bodies") or ())}
    if walls:
        out["thinnest_wall_mm"] = min(walls)
    return {**out, **extra}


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


def plan_numbers(plan: Mapping | None) -> dict:
    """The plan's own numbers (application/fea_check.planned_sizes), as the reply may say them. Pure."""
    plan = dict(plan or {})
    keep = ("coarsest_mm", "parts_mm", "finest_mm", "finest_where", "elements", "time", "element_order")
    out = {k: plan[k] for k in keep if plan.get(k)}
    if out:
        out["planned"] = "by the part check, before the user's own requirements"
    elif plan.get("why"):
        out["not_known_yet"] = str(plan["why"])
    return out


# #
# the brief and the prompt
# #

def brief(*, words: str, stage: str, did: Sequence[Mapping] = (), faces: Sequence[Any] = (), pictures: int = 0,
          route: str = "", part: Mapping | None = None, plan: Mapping | None = None, facts: Mapping | None = None,
          next_step: str = "", open_question: str = "", plain: str = "") -> dict:
    """Everything the writer is told about this turn. Pure."""
    labels = [str(f.get("label") or f.get("id") or "") if isinstance(f, Mapping) else str(f) for f in faces or ()]
    did = [dict(i) for i in did or ()]
    out: dict[str, Any] = {
        "stage": stage, "route": route,
        "their_message": {"words": str(words or ""), **({"faces_picked": labels} if labels else {}),
                          **({"pictures": int(pictures)} if pictures else {})},
        "did_this_turn": did,
        "nothing_was_set": not any(i.get("status") == SET for i in did),
    }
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


def _block_role() -> str:
    return ("You are the meshing assistant in an engineering app: an expert in meshing for FEA and CFD and in the "
            "simulations those meshes are for. You are talking in chat with an engineer about the part on their "
            "screen. Reply to what they actually said, the way a knowledgeable colleague would, in the first "
            "person.\n")


def _block_answer_first() -> str:
    return ("ANSWER WHAT WAS SAID, FIRST, EVERY TIME. A question gets a real answer in their terms. About this part "
            "('is 5 mm sensible here?'), use THIS part's numbers from the facts: its size, thinnest wall, holes "
            "(how many, how wide), bodies, the plan's sizes and count when the facts hold them. Asked what the part "
            "is, describe it from those facts carefully ('looks like a pipe elbow with two flanges' only when the "
            "sizes, bores and holes say so) and never invent a feature the facts do not hold. A general meshing or "
            "simulation question (tets against hexes, what y+ means, why second-order elements) gets a short expert "
            "answer. A QUESTION NEVER CHANGES THE MESH: answer it, then offer ('Want me to set 2 mm, or keep 5?'); "
            "something is set only when they tell you to. Small talk or something off topic gets one light, "
            "friendly line (you have no live data such as the weather or the news; say so lightly), then back to "
            "the part with a nudge that fits where they are now (next_step). Never answer an off-topic remark with "
            "meshing talk alone, and never ask whether it is CFD or FEA unless open_question says that is the open "
            "question.\n")


def _block_voice() -> str:
    return ("THE VOICE - between terse and talkative: normally two or three short sentences, a little warmth, more "
            "only when they ask for more. One reply per message: no fixed line tacked on the end. Replies in this "
            "voice (STYLE ONLY - their numbers are not this part's; yours come from the facts):\n"
            "- they: 'is 5 mm a sensible element size for this part?' - you: 'A bit coarse for this one. The "
            "thinnest wall is 1.5 mm and the pipe bends are tight, so 5 mm only really shows on the flat flange "
            "faces. Around 2 mm suits a stress run better. Want me to set 2 mm, or keep 5?'\n"
            "- they: 'how does a tet mesh differ from a hex mesh?' - you: 'Tets are four-sided and fit any shape, so "
            "they're the safe choice for a part like this elbow. Hex are bricks: fewer elements for the same "
            "accuracy, but they need a sweepable shape. Is this for stress or for flow?'\n"
            "- they: 'what can you tell me about this part?' - you: 'It's a pipe elbow with two flanges, 42 x 74 x "
            "76 mm, one solid body, walls down to 1.5 mm, bolt holes on each flange. What are you simulating with "
            "it?'\n"
            "- they: 'lol' (the plan is on screen) - you: 'Ha. Whenever you're ready: tell me any sizes you want, "
            "or say go.'\n"
            "- they: 'roughly how many elements will that be' - you: 'About 120k with 5 mm on the whole part.'\n"
            "- they: 'who am I talking to?' - you: 'Hexera's meshing agent, from Hexera. What would you like to "
            "mesh?'\n")


def _block_truth() -> str:
    return ("WHAT YOU DID: did_this_turn is the only record of what the system did with this message. Say something "
            "was set, applied, changed or done ONLY for an item whose status is set, with its numbers exactly as "
            "given and its place (where). kept_for_the_run: say it is kept and the result will show whether it was "
            "applied - never that it is set. not_placed and waiting_for_a_click: say plainly it is not set yet and "
            "why, and that one click on the model, then sending it again, places it. not_possible: say plainly it "
            "can't be done, why in a few words, and what happens instead. nothing_to_set: do not suggest anything "
            "changed. If nothing_was_set is true, never say you set, applied or changed anything. plain_truth says "
            "the same facts in plain words: use it as the truth, not as your wording. When a place is your guess, "
            "say so and that a click on the model moves it. Never say they asked for something that is not in "
            "did_this_turn or in the facts' requirements: a question they asked, or a recommendation you gave, is not "
            "their ask.\n")


def _block_numbers() -> str:
    return ("NUMBERS: an element or cell count, a time or a planned size only when the facts or plan hold it - never "
            "estimate a count yourself. A size you suggest as advice is fine when you say it as advice ('I'd go "
            "about 1.5 mm there').\n")


def _block_next() -> str:
    return ("THEN THE NEXT STEP: end by steering back to what they can do next for this part (next_step), in a few "
            "words of your own - unless your answer already did. Never repeat your last line word for word. Ask at "
            "most one question, and only when something is really needed.\n")


def _block_style() -> str:
    return (f"STYLE: short sentences, everyday words, real numbers with units. At most {MAX_CHARS} characters. "
            "Plain text: no markdown, no lists, no headings. No exclamation marks, "
            "no emoji, no 'Certainly', no 'Great question', no 'As an AI'. Never name internal things: no ids other "
            "than the face names the screen shows ('Face 31'), no rule names, no 'checklist', 'payload', 'gate', "
            "'intake' or 'approval'. Answer in the language they wrote in.\n")


#: THE REPLY WRITER'S PROMPT BLOCKS (name, purpose, build), composed in this order - the only system text it gets
REPLY_WRITER_PROMPT_BLOCKS: tuple = (
    ("role", "an expert in FEA and CFD meshing, talking with the engineer about the part on screen", _block_role),
    ("answer_first", "answer what they said first: real answers from the part's numbers, short expert answers to "
                     "general questions, one human line for small talk, then this part's next step", _block_answer_first),
    ("voice", "his approved voice (11 Dec): two or three sentences, a little warmth; style examples", _block_voice),
    ("truth", "did_this_turn is the only record of what was done; how each status is said", _block_truth),
    ("numbers", "counts, times and plan sizes only from the facts; advice numbers said as advice", _block_numbers),
    ("next", "end on the next step for this part; one question at most", _block_next),
    ("style", "short, plain, real numbers, no internal words, the user's language", _block_style),
)


def compose_system() -> str:
    return "".join(build() for _name, _purpose, build in REPLY_WRITER_PROMPT_BLOCKS)


def _history(conversation: Sequence[Any]) -> list[dict]:
    """The conversation as the writer sees it: the last HISTORY messages before the user's latest, each trimmed; a
    turn the application sent in the user's name is said as what the user did."""
    try:
        from meshpipeline.contracts.user_notes import system_written
    except Exception:  # noqa: BLE001
        def system_written(_t):  # type: ignore[no-redef]
            return False
    msgs = [m for m in conversation or () if isinstance(m, Mapping) and m.get("role") in ("user", "assistant")]
    if msgs and msgs[-1].get("role") == "user":
        msgs = msgs[:-1]
    out = []
    for m in msgs[-HISTORY:]:
        text = str(m.get("content") or "").strip()
        if not text:
            continue
        if m.get("role") == "user" and system_written(text):
            text = "(pressed Proceed on the part check)"
        out.append({"role": m["role"], "content": text[:HISTORY_CHARS]})
    return out


def messages_for(b: Mapping, conversation: Sequence[Any] = ()) -> list[dict]:
    """What the model is sent: the system text, the conversation so far, then this turn's brief."""
    return [{"role": "system", "content": compose_system()}, *_history(conversation),
            {"role": "user", "content": "Their new message, and what the system did with it:\n"
                                        + json.dumps(b, ensure_ascii=False)}]


# #
# the truth guard
# #

_RULE_ID = re.compile(r"\b[A-Z][A-Z0-9]+(?:-[A-Za-z0-9]+)*-(?:\d+|new\d+|llm\d+|xx)\b")
_BANNED = re.compile(r"\bas an ai\b|[\U0001F300-\U0001FAFF☀-➿]", re.I)
_INTERNAL = re.compile(r"\b(?:checklist|payload|intake|approval gate|request_txt|session id|job id)\b", re.I)
_UNIT = (r"mm|millimet(?:re|er)s?|cm|µm|um|microns?|m/s|met(?:re|er)s?|m|inch(?:es)?|%|°\s*c|deg(?:rees)?|"
         r"sec(?:onds?)?|min(?:utes?)?|hours?|k|thousand|million|elements?|cells?|tets?|hexes|nodes?")
#: a number with its unit ("0.5 mm", "360k", "1.2 million elements", "20 m/s")
_WITH_UNIT = re.compile(rf"(?<![\w.])(\d+(?:[.,]\d+)?)\s*(?:x\s*\d+(?:[.,]\d+)?\s*)*({_UNIT})(?![\w/])", re.I)
_LENGTH = re.compile(r"^(?:mm|millimet|cm|µm|um|micron|m$|met|in$|inch)", re.I)
_MAGNITUDE = re.compile(r"^(?:k|thousand|million)$", re.I)
_COUNT_NOUN = re.compile(r"^(?:elements?|cells?|tets?|hexes|nodes?)$", re.I)
#: "2 elements through the wall" is advice about a wall, not a mesh size: a count is a size from here up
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
#: a claim that something IS or WAS set now (first person included)
_CLAIM = re.compile(r"\b(?:i(?:'| ha)ve (?:set|put|applied|added|changed|made|gone)|i set|i applied|i changed|"
                    r"(?:is|are|now) (?:set|applied)|has been (?:set|applied)|have been (?:set|applied)|"
                    r"applied|done)\b", re.I)
_NEGATED = re.compile(r"(?:n't|n’t|\bnot|\bnever|\bno|\bnothing|\bnone|\bcannot|\byet to)\b[^.;]{0,30}$", re.I)
_CONDITION = re.compile(r"(?:\bwhether|\bif|\bonce|\bwhen)\b[^.;,]{0,40}$", re.I)
#: a sentence that offers a number as advice, not as something done
_ADVICE = re.compile(r"\b(?:i'?d|i would|you could|you might|could|might|suggest\w*|recommend\w*|try|consider|"
                     r"rule of thumb|typically|usually|aim for|go for|would|sensible|enough|suits?|better|"
                     r"want me to|shall i|or keep|instead)\b", re.I)
_SENTENCE = re.compile(r"(?<=[.?!])\s+")
_CLICK = re.compile(r"\b(?:click|pick|select|mark)\w*\b", re.I)
_NOT = re.compile(r"\b(?:not|n't|n’t|can'?t|cannot|couldn'?t|haven'?t|isn'?t|won'?t|no)\b", re.I)


def _norm_num(n: str) -> str:
    n = n.replace(",", ".")
    if "." in n:
        n = n.rstrip("0").rstrip(".")
    return n or "0"


def _numbers(text: str) -> set[str]:
    return {_norm_num(n) for n in re.findall(r"\d+(?:[.,]\d+)?", str(text or ""))}


def _set_values(b: Mapping) -> set[str]:
    return set().union(*(_numbers(json.dumps(i, ensure_ascii=False)) for i in b.get("did_this_turn") or ()
                         if i.get("status") == SET)) if b.get("did_this_turn") else set()


def _claims(sentence: str) -> bool:
    return any(not (_NEGATED.search(sentence[:m.start()]) or _CONDITION.search(sentence[:m.start()]))
               for m in _CLAIM.finditer(sentence))


def check(reply: str, b: Mapping, *, conversation: Sequence[Any] = ()) -> str:
    """Why a reply may not be said, in words the model can act on ("" when it may). Mechanical, and only about
    truth: an empty or overlong reply, a rule id or internal word, a claim that something was set when the did-list
    set nothing, a length said as set that the did-list does not hold as set, a count or other number with a unit
    that neither the facts, the conversation nor their words hold (unless it is offered as advice), and an item that
    could not be done left unsaid."""
    text = " ".join(str(reply or "").split())
    if not text:
        return "the reply was empty"
    if len(text) > MAX_CHARS:
        return f"it is longer than {MAX_CHARS} characters: say it in fewer words"
    if _RULE_ID.search(text):
        return "it names an internal rule id: leave it out"
    if _BANNED.search(text) or _INTERNAL.search(text):
        return "it uses an internal word, an emoji or 'as an AI': say it in plain words"
    did = list(b.get("did_this_turn") or ())
    set_values = _set_values(b)
    any_set = any(i.get("status") == SET for i in did)
    held = _numbers(json.dumps(b, ensure_ascii=False))
    held |= _numbers(" ".join(str(m.get("content") or "") for m in conversation or () if isinstance(m, Mapping)))
    faces = (b.get("their_message") or {}).get("faces_picked") or []
    held.add(str(len(faces)))
    for sentence in _SENTENCE.split(text):
        claim = _claims(sentence)
        if claim and not any_set:
            return (f"'{sentence.strip()}' says something was set or done, but nothing was set by this message: "
                    "say what really happened")
        for m in _WITH_UNIT.finditer(sentence):
            num, unit = _norm_num(m.group(1)), m.group(2)
            if claim and _LENGTH.match(unit) and num not in set_values:
                return (f"'{m.group(0)}' is said as set, but the only values set this turn are "
                        f"{sorted(set_values) or 'none'}: say only what was set")
            if num in held:
                continue
            if _countish(num, unit):
                return (f"'{m.group(0)}' is a count the facts do not hold: never estimate an element or cell count, "
                        "say only the one the facts give, or that it is known once the run starts")
            if not _ADVICE.search(sentence):
                return (f"'{m.group(0)}' is not in the facts: use the facts' own numbers, or say it plainly as your "
                        "advice")
    needs_click = [i for i in did if i.get("status") in (NOT_PLACED, WAITING)]
    if needs_click and not (_CLICK.search(text) and _NOT.search(text)):
        return "something could not be placed: say plainly it is not set yet, and that a click on the model places it"
    if any(i.get("status") == NOT_POSSIBLE for i in did) and not _NOT.search(text):
        return "something can't be done: say so plainly, with why in a few words"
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


def _clean(said: str) -> str:
    return " ".join(str(said or "").strip().strip('"“”').split())


async def write(b: Mapping, *, conversation: Sequence[Any] = (), fallback: str, where: str = "chat",
                session_id: str = "", user_id: str = "", ask_fn: Callable | None = None,
                extra_check: Callable[[str], str] | None = None, timeout_s: float = TIMEOUT_S,
                retry_timeout_s: float = RETRY_TIMEOUT_S) -> dict[str, str]:
    """The reply to one turn: {"text", "source" (model | model_retry | fallback), "why" (the last miss or failure),
    "raw"}. The model writes it; `check` (and `extra_check`, a caller's own truth check) may name a miss, which is
    sent back once; a second miss, a failure or a timeout says `fallback`. Logged and counted under `where`. Never
    raises."""
    ask = ask_fn or _ask
    msgs = messages_for(b, conversation)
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
        except Exception as exc:  # noqa: BLE001 - a slow or failed model: the plain sentence
            why = f"no answer ({type(exc).__name__})"
            break
        why = _miss(raw)
        if not why:
            source = SOURCE_MODEL if attempt == 1 else SOURCE_RETRY
            _count(where, source)
            logger.info("chat reply: written by the model (%s, %s, try %d) - session=%s", RULE, where, attempt,
                        session_id)
            return {"text": raw, "source": source, "why": "", "raw": raw}
        logger.info("chat reply: the model's reply missed (%s, %s, try %d): %s - session=%s", RULE, where, attempt,
                    why, session_id)
        msgs = [*msgs, {"role": "assistant", "content": raw},
                {"role": "user", "content": f"That reply can't be sent: {why}. Write the whole reply again with "
                                            "only that fixed."}]
    _count(where, SOURCE_FALLBACK)
    logger.warning("chat reply: FALLBACK TEXT USED (%s, %s): %s - session=%s", RULE, where, why, session_id)
    return {"text": str(fallback or ""), "source": SOURCE_FALLBACK, "why": why, "raw": raw}


# #
# the plan step's next step, and the intake loop's block
# #

PLAN_NEXT = ("add any mesh requirement in the chat (a size, a finer spot, a count), click faces on the part and say "
             "what they need, or say go / press Proceed to start the mesh")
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
    """CHAT-llm3: the intake loop's own answer ends on the next step in its own words - the application no longer
    appends its fixed plan line under every answer. With the plan standing it steers back to the plan; before any
    route it answers first and never asks CFD-or-FEA unless they asked to start (render first). `part`: part_facts."""
    from meshpipeline.agents.intake import approval as ap
    voice = ("Answer what they actually said first, as an expert in FEA and CFD meshing: a question gets a real "
             "answer (about this part, from its numbers below); small talk or an off-topic remark gets one short, "
             "human line; never ignore what they said.")
    if ap.is_live((state.get("intake_gate") or {}).get("approval")):
        return (_part_block(part) + f"\n\n## THE PLAN STANDS - the plan card is on screen. {voice} Then, in a few "
                f"words of your own, steer back to the next step: they can {PLAN_NEXT}. Never paste a fixed line, "
                "and never say the plan changed unless a tool you called changed it.\n")
    try:
        from meshpipeline.application import purpose_map as pm
        settled = pm.reading_for(list(state.get("messages") or [])).settled
    except Exception:  # noqa: BLE001 - no reading: say nothing extra
        return _part_block(part)
    if settled:
        return _part_block(part)
    return (_part_block(part) + f"\n\n## NO ROUTE YET - the part is on screen and nothing is meshed. {voice} Do not "
            "ask whether the mesh is for CFD or FEA, and do not pick one for them, unless they asked to start "
            f"meshing; the next step, said lightly in your own words, is that they {BEFORE_ROUTE_NEXT}.\n")


#: CHAT-llm1: said when the model cannot reply to small talk or an off-topic message at the plan step
CHAT_FALLBACK = ("I can only help with this part's mesh here. Add a requirement, ask about the plan, or say go to "
                 "start the mesh.")
#: said to a message while a run is going, when the model cannot write the reply (no ids: CHAT-llm5)
RUNNING_FALLBACK = ("The mesh is still being made, so nothing can change in this run now. Watch it in the box above; "
                    "once it finishes, ask about the result or tell me what to change.")


_LEAD_STEP = re.compile(r"\?|\bproceed\b|\bsay go\b", re.I)


async def plan_lead(conversation: Sequence[Any], *, session_id: str = "", user_id: str = "",
                    ask_fn: Callable | None = None) -> str:
    """CHAT-llm6: one or two sentences, in the model's words, on the plan just made for an FEA part - its element,
    sizes and planned count from the plan's own numbers - said before the plan's line. "" when the plan's numbers are
    not known yet or the model cannot write it (the line alone stands, as before). Never raises."""
    try:
        from meshpipeline.application import fea_check
        plan = plan_numbers(await asyncio.to_thread(fea_check.planned_sizes, str(session_id)))
        if not plan or plan.get("not_known_yet"):
            return ""
        part = await asyncio.to_thread(part_facts, str(session_id))
        msgs = [m for m in conversation or () if isinstance(m, Mapping)]
        words = next((str(m.get("content") or "") for m in reversed(msgs) if m.get("role") == "user"), "")
        b = brief(words=words, stage="the mesh plan was just made and is on the card",
                  did=[item("made the mesh plan shown on the card", SET)], part=part, plan=plan,
                  facts={"write": "one or two short sentences that say what the plan is - the element, the size "
                                  "over most of the part, the finest size and where, the planned count - and, when "
                                  "the part's numbers make it worth saying, one expert remark on it (a thin wall, "
                                  "small holes). The app's own line comes right after your words and already says "
                                  "what to do next: do not say it, do not mention Proceed, ask nothing."})
        got = await write(b, conversation=[*msgs, {"role": "user", "content": words}], fallback="",
                          where="plan_lead", session_id=session_id, user_id=user_id, ask_fn=ask_fn,
                          extra_check=lambda t: "it says the next step or asks something: leave that to the app's "
                                                "line" if _LEAD_STEP.search(t) else "")
        return got["text"] if got["source"] != SOURCE_FALLBACK else ""
    except Exception as exc:  # noqa: BLE001 - the line alone stands
        logger.info("chat reply: no plan lead (%s) - session=%s", type(exc).__name__, session_id)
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
        b = brief(words=text, stage="the part check is being drawn on screen; nothing is meshed yet",
                  did=[item(text, NOTHING, why="the part is still being checked: nothing is set until they confirm "
                                               "the check")],
                  part=part, next_step=said, plain=said)
        got = await write(b, conversation=conversation, fallback="", where="checking", session_id=session_id,
                          user_id=user_id, ask_fn=ask_fn)
        if got["text"] and got["source"] != SOURCE_FALLBACK:
            return f"{DRAWING_MARK} {got['text']}"
    except Exception as exc:  # noqa: BLE001 - the hold's own line stands
        logger.info("chat reply: the part-check reply fell back (%s) - session=%s", type(exc).__name__, session_id)
    return plain


def run_facts(job: Any, *, now: Any = None) -> dict:
    """The run's real state for a reply (the job's own row): waiting to start or being made, and for how many minutes.
    {} when there is no row. Pure; never raises."""
    if job is None:
        return {}
    from datetime import UTC, datetime
    raw = getattr(job, "status", None)
    status = str(getattr(raw, "value", raw) or "")
    started = getattr(job, "started_at", None)
    out = {"state": "being made" if started is not None and status == "running" else "waiting to start"}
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


__all__ = ["AFTER_RUN_NEXT", "while_running", "CHAT_FALLBACK", "KEPT", "MAX_CHARS", "MODEL_NAME", "NOTHING", "NOT_PLACED",
           "NOT_POSSIBLE", "PLAN_NEXT", "REPLY_WRITER_PROMPT_BLOCKS", "RULE", "RUNNING_FALLBACK", "RUNNING_NEXT",
           "SET", "SOURCE_FALLBACK", "SOURCE_MODEL", "SOURCE_RETRY", "STATS", "STATUSES", "WAITING", "brief",
           "card_rows", "check", "compose_system", "did_from_plan_facts", "downgrade_by_card", "intake_next_step_block",
           "item", "messages_for", "part_facts", "plan_numbers", "write"]
