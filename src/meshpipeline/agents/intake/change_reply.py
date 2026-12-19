# Responsibility: Write the answer to "Request a change" on a delivered mesh - by the intake's own model, under the plan step's guard, with a code fallback.
# Boundaries: it decides nothing about the run; it says what application/change_request already did, from those facts alone.
# Collaborates with: agents/intake/plan_reply (the voice, the model call and the guard it reuses), application/change_request (the facts and the plain sentence).
"""VER-12: THE REPLY TO A CHANGE REQUEST IS WRITTEN BY THE MODEL, UNDER THE PLAN STEP'S GUARD.

The same path as a requirement's reply at the plan step (NOTE-19): the intake's own model (`plan_reply._ask`,
`call_intake_model`), the same voice and language blocks, the same guard (`plan_reply.check`: no number the
facts do not hold, a place named when something is applied, no rule id, no exclamation, at most 300
characters) - plus what a change request must say: that the change is on the card for its Proceed (or, when nothing could be tied
to the part, that nothing started and where to mark), the marks that were left out, and never a verdict on the
old mesh ("meets your brief"). Refused, failed or slower than the plan step's 6 s: the plain sentence.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Mapping
from typing import Any

from meshpipeline.agents.intake import plan_reply as PR

logger = logging.getLogger(__name__)

RULE = "VER-12"
SOURCE_MODEL = PR.SOURCE_MODEL
SOURCE_FALLBACK = PR.SOURCE_FALLBACK

_PLAN_BLOCKS = {name: build for name, _purpose, build in PR.PLAN_REPLY_PROMPT_BLOCKS}


def _block_task() -> str:
    return ("This time the engineer is looking at a FINISHED mesh. They marked spots on it and typed a change, and a "
            "change is now on the card: NOTHING HAS STARTED, and only the card's Proceed button starts it. The press makes a new "
            "run of the same part with that change as a requirement on the faces they marked. The "
            "whole part is meshed again, so the rest of the mesh can move a little: never promise it stays exactly "
            "as it was. Say, in one or two short sentences: what you understood they want, where (the "
            "faces, in their natural short form), that the rest should stay as it is and the result will say if it moved (rest_of_mesh), and that it starts when they press Proceed on the card; if "
            "last_run_took_minutes is there, add how long the last run took ('the last one took 29 min'). If "
            "size_change_there is there, say it in those few words (for example 'about half the size the last "
            "mesh had there'). Speak of "
            "what you'll do in the new run, never of a mesh already made. Never say the mesh meets their brief, "
            "passed or is fine: this is a change, not a review. "
            "If local_only is there, the change is made on the finished mesh at their marks only and every other "
            "element is kept: then, and only then, say plainly that only the marked area is re-meshed and the rest "
            "stays as it is.\n")


def _block_exceptions() -> str:
    return ("If no_marks is there, no spot was marked: say you've kept it for the new run and that the result "
            "will say what came of it; never say it is set or applied. "
            "If marks_not_on_the_part is there, say plainly that those marks are not on the part, so you left them "
            "out. If marks_not_used is there, say plainly that their marks were not used because the part's list "
            "of faces is no longer kept, so the change goes from their words alone. "
            "If one_place_words_several_spots is there, they named one place but marked several separate "
            "spots: say it goes on every spot they marked. If flow_limit is there, say in a few words that this "
            "flow mesher can't size one face on its own and the result will say what it did there. If "
            "what_happens says nothing starts, no new run starts: say you couldn't find the part under their marks "
            "and ask them to mark the spot on the part itself and send it again - unless cannot_at_a_spot is there "
            "with nothing_starts: then say in one plain line that this kind of mesh can't make what they asked "
            "(its what) at one spot, so nothing has started and their mesh stays as it is. If cannot_at_a_spot is "
            "there without nothing_starts, add one plain line that this kind of mesh can't make that at one spot, "
            "so the new run won't do it; never promise it. "
            "If second_look is there, they asked for a SECOND LOOK, not a change: say you'll take a second look at "
            "the spot they marked (where), and that then you'll rebuild - with a finer mesh at that spot if nothing "
            "there is past a limit - keeping everything else they asked for; never say what the second look will "
            "find, and never say the mesh is fine.\n")


def _block_examples() -> str:
    return ("Examples (the facts differ each time; never copy their numbers):\n"
            "They: 'make the edges around this hole finer, nowhere else' (Face 12 · round Ø15 mm marked; last run "
            "29 min) -> 'Finer mesh on the edges of that hole only (Face 12); the rest should stay as it is, and I'll tell you if it moved. "
            "It's on the card: press Proceed to start it; the last run took 29 min.'\n"
            "They: '2 mm here' (2 faces marked, one mark off the part) -> '2 mm on Face 4 and Face 9 and "
            "the rest should stay as it is. One mark wasn't on the part, so I left it out. Press Proceed on the card to start it.'\n")


#: THE CHANGE REPLY'S PROMPT BLOCKS (name, purpose, build), composed in this order - the only system text it gets
CHANGE_REPLY_PROMPT_BLOCKS: tuple = (
    ("voice", "the plan step's own voice (plan_reply)", _PLAN_BLOCKS["voice"]),
    ("task", "a finished mesh, a change asked on marked faces: what, where, the rest measured after, the card's "
             "Proceed, the last run's time; never a verdict", _block_task),
    ("exceptions", "marks off the part, one place but several spots, a flow mesher that cannot size a face, nothing "
                   "started", _block_exceptions),
    ("examples", "two example exchanges in that voice", _block_examples),
    ("language", "the plan step's own language block (plan_reply)", _PLAN_BLOCKS["language"]),
)


def compose_system() -> str:
    return "".join(build() for _name, _purpose, build in CHANGE_REPLY_PROMPT_BLOCKS)


def messages_for(facts: Mapping) -> list[dict]:
    return [{"role": "system", "content": compose_system()},
            {"role": "user", "content": "Write the reply to this request.\n"
                                        + json.dumps({"facts": dict(facts)}, ensure_ascii=False)}]


_NEW_RUN = re.compile(r"\b(?:new run|re-?run|rebuild\w*|re-?mesh\w*|start(?:ing|ed|s)?\b[^.]{0,30}\b(?:run|mesh))",
                      re.I)
_VERDICT = re.compile(r"\b(?:meets? your brief|passed|looks? (?:fine|good)|is fine|no change (?:is )?needed)\b",
                      re.I)
_NOT_ON = re.compile(r"\b(?:not on|off|isn'?t on|wasn'?t on|weren'?t on|aren'?t on|outside|missed)\b", re.I)
_SECOND_LOOK = re.compile(r"\b(?:second look|look again|another look|re-?check|re-?inspect\w*|look (?:closely|"
                          r"carefully) at)\b", re.I)
_MARKS_UNUSED = re.compile(r"\b(?:couldn'?t|could not|can'?t|cannot|didn'?t|did not|wasn'?t able to) "
                           r"(?:use|read|tie|place|find)\b[^.]{0,30}\bmarks?\b|\bmarks?\b[^.]{0,30}\b(?:weren'?t|were "
                           r"not|aren'?t|are not|isn'?t|is not|wasn'?t|was not|not) (?:used|tied|kept)", re.I)
_MARK_AGAIN = re.compile(r"\b(?:mark|click|pick|select)\w*\b", re.I)
#: VER-mark24: a promise that the rest of the mesh stays as it is (a hedge - "should stay" - is no promise)
_REST_KEPT = re.compile(r"\b(?:the rest|everything else|all else|every other element)\b(?:(?!\bshould\b)[^.;]){0,25}?"
                        r"\b(?:stays|will stay|remains|is kept|won'?t (?:change|move)|is unchanged|stays unchanged)\b"
                        r"|\bnothing else (?:will )?(?:change|move)s?\b", re.I)
_CANNOT = re.compile(r"\b(?:can'?t|cannot|can not|isn'?t able|is not able|not possible|won'?t)\b", re.I)
_NOTHING_STARTED = re.compile(r"\b(?:nothing (?:has )?start|haven'?t started|didn'?t start|not started|no (?:new )?run)",
                              re.I)


#: A CHANGE STARTS ONLY BY ITS CARD'S PROCEED (Areen, 18 Dec): a reply that speaks of the run names the button
_BUTTON = re.compile(r"\bproceed\b", re.I)


def _says_started(text: str, facts: Mapping) -> bool:
    """The reply says the change's run starts by itself, while it waits on the card."""
    return "has not started" in str(facts.get("what_happens") or "") and bool(_NEW_RUN.search(text)) \
        and not _BUTTON.search(text) and not _NOTHING_STARTED.search(text)


def check(reply: str, facts: Mapping) -> str:
    """Why a model-written reply may not be said ("" when it may): the plan step's guard first, then a change
    request's own checks."""
    why = PR.check(reply, facts)
    if why:
        return why
    return _legacy_check(reply, facts)


def _legacy_check(reply: str, facts: Mapping) -> str:
    """The older path's checks (a caller's own `ask_fn` only - the routes use the reply writer and `own_check`): a new
    run said only when one starts, never a verdict, the marks left out said."""
    text = " ".join(str(reply or "").split())
    if _VERDICT.search(text):
        return "a verdict on the old mesh"
    cannot = dict(facts["cannot_at_a_spot"]) if isinstance(facts.get("cannot_at_a_spot"), Mapping) else {}
    if cannot and not _CANNOT.search(text):
        return "what this mesh cannot make at a spot, not said"
    if cannot.get("nothing_starts"):
        if _NEW_RUN.search(text) and not _NOTHING_STARTED.search(text):
            return "says a run starts when none does"
        return ""
    if "nothing starts" in str(facts.get("what_happens") or ""):
        if not _MARK_AGAIN.search(text):
            return "nothing tied, and no mark asked for"
        if _NEW_RUN.search(text) and not _NOTHING_STARTED.search(text):
            return "says a run starts when none does"
        return ""
    if not _BUTTON.search(text):
        return "the card's Proceed not said"
    if not facts.get("local_only") and _REST_KEPT.search(text):
        return "promises the rest stays as it is when the whole part is meshed again"
    if facts.get("second_look") and not _SECOND_LOOK.search(text):
        return "a second look asked, not said"
    if facts.get("marks_not_on_the_part") and not _NOT_ON.search(text):
        return "a mark not on the part, not said"
    if facts.get("marks_not_used") and not _MARKS_UNUSED.search(text):
        return "marks that could not be used, not said"
    return ""


def own_check(reply: str, facts: Mapping) -> str:
    """A change request's own truth check, run beside the reply writer's (CHAT-llm1): only claims about what the app
    does - a new run said to start when none does, or the rest of the mesh promised kept when the whole part is meshed
    again. What a reply leaves unsaid is the model's call (Areen, 11 Dec). "" when nothing false is claimed."""
    text = " ".join(str(reply or "").split())
    cannot = dict(facts["cannot_at_a_spot"]) if isinstance(facts.get("cannot_at_a_spot"), Mapping) else {}
    if cannot.get("nothing_starts") or "nothing starts" in str(facts.get("what_happens") or ""):
        if _NEW_RUN.search(text) and not _NOTHING_STARTED.search(text):
            return "it says a new run starts, but none does (did_this_turn)"
        return ""
    if _says_started(text, facts):
        return "it says the run starts, but only Proceed on the card starts it (did_this_turn)"
    if not facts.get("local_only") and _REST_KEPT.search(text):
        return "it promises the rest of the mesh stays as it is, but the whole part is meshed again"
    return ""


def did_of(facts: Mapping) -> list[dict]:
    """CHAT-llm1: what the system did with a change request, as the reply writer's did-list: the change on the card
    (or nothing, and why), each ask aimed at its marks for that run, a mark left out. Pure."""
    from meshpipeline.agents.intake import reply_writer as RW
    happens = str(facts.get("what_happens") or "")
    out: list[dict] = []
    if happens.startswith("nothing starts"):
        cannot = isinstance(facts.get("cannot_at_a_spot"), Mapping)
        out.append(RW.item("no new run", RW.NOT_POSSIBLE if cannot else RW.NOT_PLACED, why=happens))
    else:
        out.append(RW.item("put the change on the card (nothing has started: its Proceed starts it)"
                           if "new run" in happens else "put a second look at the marked spots on the card (nothing has "
                           "started: its Proceed starts it)", RW.SET, why=happens))
    for a in facts.get("applied") or ():
        if isinstance(a, Mapping):
            out.append(RW.item(str(a.get("what") or ""), RW.KEPT, where=str(a.get("where") or ""),
                               why="asked of the new run at their marks; the result says what came of it"))
    for key in ("marks_not_on_the_part", "marks_not_used", "flow_limit"):
        if facts.get(key):
            out.append(RW.item(key.replace("_", " "), RW.NOT_POSSIBLE, why=str(facts.get(key))))
    return out


async def written(facts: Mapping, *, session_id: str = "", user_id: str = "", ask_fn=None,
                  timeout_s: float = PR.TIMEOUT_S, job_id: str = "") -> dict[str, Any]:
    """{"text": what is said, "source": model | fallback, "why": the guard's refusal or the failure}. `job_id`: the
    delivered job they marked. Never raises."""
    plain = str(facts.get("plain_version_that_is_exactly_right") or "")
    if ask_fn is None:
        # CHAT-llm1: the one reply writer, with this request's own truth checks beside its guard
        from meshpipeline.agents.intake import reply_writer as RW
        from meshpipeline.application import run_context
        # CHAT-llm10: the mesh they marked, as it was delivered (measured, the asks, the reviewer's notes, the runs
        # before it), so the reply says what will change and why from what it saw
        delivered = await run_context.for_chat(job_id, session_id) if job_id else {}
        told = {k: v for k, v in facts.items() if k not in ("message", "plain_version_that_is_exactly_right")}
        if delivered:
            told["the_mesh_they_marked"] = delivered
        b = RW.brief(words=str((facts.get("message") or {}).get("words") or ""), stage="a finished mesh: they asked "
                     "for a change on it", did=did_of(facts), faces=list((facts.get("message") or {}).get(
                         "faces_picked") or ()), facts=told, next_step=RW.AFTER_RUN_NEXT, plain=plain)
        got = await RW.write(b, fallback=plain, where="change_request", session_id=session_id, user_id=user_id,
                             extra_check=lambda t: own_check(t, facts))
        return {"text": got["text"], "source": SOURCE_FALLBACK if got["source"] == RW.SOURCE_FALLBACK
                else SOURCE_MODEL, "why": got["why"]}
    try:
        said = await asyncio.wait_for((ask_fn or PR._ask)(messages_for(facts), job_id=f"change-reply-{session_id}",
                                                          user_id=user_id), timeout=timeout_s)
    except Exception as exc:  # noqa: BLE001 - a slow or failed model: the plain sentence (VER-12)
        logger.info("change reply: the plain sentence (%s, %s) - session=%s", RULE, type(exc).__name__, session_id)
        return {"text": plain, "source": SOURCE_FALLBACK, "why": f"no answer ({type(exc).__name__})"}
    said = " ".join(str(said or "").strip().strip('"“”').split())
    why = check(said, facts)
    if why:
        logger.info("change reply: the model's reply refused by the check '%s' (%s) - session=%s", why, RULE,
                    session_id)
        return {"text": plain, "source": SOURCE_FALLBACK, "why": why}
    logger.info("change reply: written by the model (%s) - session=%s", RULE, session_id)
    return {"text": said, "source": SOURCE_MODEL, "why": ""}


__all__ = ["CHANGE_REPLY_PROMPT_BLOCKS", "RULE", "SOURCE_FALLBACK", "SOURCE_MODEL", "check", "compose_system",
           "messages_for", "written"]
