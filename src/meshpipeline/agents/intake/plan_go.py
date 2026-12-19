# Responsibility: Whether a short message at the plan step means "start the mesh" (NOTE-18): code decides the safe
#       cases, the intake's own model is asked one small question for the rest, and the phrase reading stands in when
#       the model does not answer in time.
# Owns: the one-word question to the model (go / wait / question / requirement / other), its prompt blocks, and how
#       its answer and the code's reading combine.
# Boundaries: a reading out, nothing written. The model is the intake's own (contracts/model_inference.
#       call_intake_model); the phrase reading and the requirement test are agents/intake/plan_talk's; what a GO
#       is told is the approval authority's (agents/intake/message): nothing typed starts a run.
""""GO" READ ROBUSTLY (NOTE-18).

A phrase table cannot know every way of saying "I'm done here, mesh it". So:

1. CODE DECIDES THE SAFE CASES, no model: a message that carries a face, a picture or a file, or whose words hold a
   number, a unit, a size or a mesh requirement word, is a requirement (never a go); the Proceed button's own text is
   a go; a word about the plan itself (engine, flow kind, unit) is the intake's; a message with no words is the
   consent reader's; a question about the mesh in question words ("so what would the elemnt size be roughly") is
   answered from the plan's numbers (NOTE-20).
2. THE REST (short words, no requirement in them) is asked of the intake's model, ONE small question with a strict
   answer set - go / wait / question / requirement / other - given our last line and the user's message.
3. A GO STARTS NOTHING (Areen, 18 Dec: only the card's Proceed does): it is answered with that one line. It is read as
   a go only when the model says go AND code found no requirement content, no negation ("not", "but",
   "first") and no plain "ok" to some other question. "wait" is held. A question about the mesh is answered from the
   plan's numbers, any other goes to the intake (or, for a go asked back, the press-Proceed line); a "requirement"
   whose words ask a question is answered as a question (NOTE-20). Anything else that could ask to start (a yes, a
   hedge, a go word: plan_talk.goish) is told to press Proceed, once; any other statement ("the part is cast
   aluminium") is kept as a note and answered as kept (NOTE-25). Context about the part - its material, loads,
   solver, or the plan's own analysis - is kept in code before any model is asked (plan_talk.context_statement).
4. NO ANSWER (error, or slower than `TIMEOUT_S`, or an answer outside the set): the phrase reading
   (plan_talk.reading) decides; where it is unsure the go question is asked once.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass

from meshpipeline.agents.intake import plan_talk as PT

logger = logging.getLogger(__name__)

RULE = "NOTE-18"

#: how long the one-word question may take before the phrase reading decides
TIMEOUT_S = 3.0
#: the model's whole answer set ("chat": small talk or off topic - answered as a person would, nothing kept, CHAT-llm2)
LABELS = ("go", "wait", "question", "requirement", "chat", "other")
#: CHAT-llm2: small talk, thanks, a joke or an off-topic message at the plan step - the reply writer answers it like a
#: person and steers back; nothing is kept as a requirement, nothing starts
CHAT = "chat"
#: CHAT-llm2: the rule small talk and advice questions are read by
CHAT_RULE = "CHAT-llm2"
#: how many words a plain hold ("wait", "stop", "hold on") may have to be read in code with no model
_CONTROL_WORDS = 4
#: CHAT-llm1: the unmistakable go, read in code with no model call ("ok", "sure", "yes" still go to the model: they
#: may answer something else)
_PLAIN_GO = re.compile(r"^(?:go|go go|go ahead|go on|lets go|let s go|proceed|start|start it|start the mesh|"
                       r"start meshing|mesh it|run it|do it)(?: now| please)?$")
#: how a reading was reached (logged, and printed by devtools/try_plan_talk.py; never shown)
BY_CODE, BY_MODEL, BY_FALLBACK = "code", "model", "fallback"


def _block_task() -> str:
    return ("You sort one chat message from an engineer at the last step before a mesh is generated. The plan is on "
            "screen; they can still add mesh requirements, ask questions, or say to start.\n")


def _block_labels() -> str:
    return ("Answer with exactly one word from this set and nothing else:\n"
            "go - they mean: start meshing now / I'm done with this step (\"ok I'm good to mesh\", \"yep run it\", "
            "\"that's everything\", \"looks good, start\", \"send it\").\n"
            "wait - they mean: not yet, hold on, don't start.\n"
            "question - they are asking something (\"is it good to mesh like this?\", \"what happens if I proceed?\"), "
            "above all anything they ask ABOUT the mesh: its size, element count, how fine, how long it takes, what "
            "was set, what will happen (\"so what wud the elemnt size be roughly\", \"how many elements will that "
            "be\", \"how long will it tak\", \"what did i set so far\"), with or without a question mark.\n"
            "Asking for advice is a question too, numbers and all (\"is 5 mm a sensible size for this bracket?\", "
            "\"would 2 mm be too coarse here\", \"how does a tet mesh differ from hex\", \"why did you pick that "
            "engine\", \"can you do 1 mm?\", \"what happens if I use 2 mm?\", \"would hex be better here?\").\n"
            "requirement - they ask FOR something about the mesh, a thing to set (\"go finer on the bore\", "
            "\"proceed with 2 mm\", \"1 mm on the bore please\", \"use hex\"). Asking what something will be, whether "
            "a value is a good idea, or whether we can do it, is a question, not a requirement.\n"
            "chat - small talk or anything not about this mesh: thanks, a greeting, a joke, \"lol\", \"who are "
            "you\", \"what's the weather\".\n"
            "other - anything else, or you are not sure. A plain \"ok\" or \"yes\" that answers a question we asked "
            "that was not about starting is other.\n")


def _block_rules() -> str:
    return ("Use the assistant's last line to understand short replies. Typos, missing spaces, lower case and no "
            "question mark are normal: read what they mean. If in doubt between go and anything else, answer other; "
            "if in doubt between question and requirement, answer question.\n")


#: THE GO QUESTION'S PROMPT BLOCKS (name, purpose, build), composed in this order - the only system text it gets
PLAN_GO_PROMPT_BLOCKS: tuple = (
    ("task", "what is being sorted: one message at the step before the mesh starts", _block_task),
    ("labels", "the strict answer set, one word, with everyday examples of each", _block_labels),
    ("rules", "the last line gives context; typos are normal; in doubt, other", _block_rules),
)


def compose_system() -> str:
    return "".join(build() for _name, _purpose, build in PLAN_GO_PROMPT_BLOCKS)


def messages_for(text: str, last_line: str, recent: list[dict] | None = None) -> list[dict]:
    """`recent`: the conversation's last few lines (CHAT-llm2: intent is read with the conversation in view)."""
    body = {"assistant_last_line": str(last_line or "")[-600:], "user_message": str(text or "")}
    if recent:
        body = {"conversation_before": [{"role": str(m.get("role") or ""), "said": str(m.get("content") or "")[:300]}
                                        for m in recent[-6:] if isinstance(m, dict)], **body}
    return [{"role": "system", "content": compose_system()},
            {"role": "user", "content": json.dumps(body, ensure_ascii=False)}]


def label_of(answer: str) -> str:
    """The one label in the model's answer, or "" when it is not exactly one of the set."""
    words = re.findall(r"[a-z]+", str(answer or "").casefold())
    return words[0] if len(words) == 1 and words[0] in LABELS else ""


async def _ask(messages: list[dict], *, job_id: str, user_id: str) -> str:
    from meshpipeline.contracts import model_inference as llm_router
    got = await llm_router.call_intake_model(messages=messages, job_id=job_id, user_id=user_id, name="PlanGo")
    if not getattr(got, "ok", True):
        raise RuntimeError(str(getattr(got, "failure_marker", "") or "no answer"))
    return str(getattr(got, "assistant_text", "") or "").strip()


@dataclass(frozen=True)
class Read:
    reading: str        # plan_talk's GO / ASK / HOLD / NOTE / BOTH / INTAKE
    by: str             # BY_CODE / BY_MODEL / BY_FALLBACK
    raw: str = ""       # the model's answer as given ("" when not asked or failed)
    why: str = ""       # what decided it, in a few words (logged)


def _safe_go(text: str, last_line: str) -> bool:
    """No question mark ("is it good to mesh like this?"), no negation or condition, and not a plain "ok" to some
    other question of ours."""
    return "?" not in str(text or "") and not PT.never_go(text) and not PT.answers_another_question(text, last_line)


_ADVICE_LEAD = re.compile(r"^(?:is|are|would|will|should|does|do|can|could|how|what|why|whats|hows)\b")
#: words that ask whether something is good, not for it to be done
_EVALUATES = re.compile(r"^(?:is|are|would|should|does|do|how|what|why|whats|hows|which)\b")
#: CHAT-llm2: a question with a number in it waits this long for the model (the price of a wrong guess is a setting
#: nobody asked for, so it gets longer than a plain message's TIMEOUT_S; a go never waits at all)
ADVICE_TIMEOUT_S = 5.0


def asks_advice(text: str) -> bool:
    """CHAT-llm2: the words read as a question - a question mark, question words anywhere, or a question opening -
    so a number in them may be the subject of the question ("is 5 mm sensible here?"), not a setting. The model says
    which; with no answer the old reading stands."""
    raw = str(text or "")
    return "?" in raw or PT.asks(raw) or bool(_ADVICE_LEAD.match(PT.words_of(raw)))


async def read(text: str, *, carries: bool = False, asked: bool = False, consent: str = "", engine: str = "",
               last_line: str = "", user_id: str = "", session_id: str = "", ask_fn=None,
               timeout_s: float = TIMEOUT_S, analysis: str = "", recent: list[dict] | None = None) -> Read:
    """What one message at the plan step means (the module's docstring). `analysis`: the plan's FEA analysis key
    ("" when none is known); `recent`: the conversation's last lines, for the model. Never raises."""
    code = PT.reading(text, carries=carries, asked=asked, consent=consent, engine=engine)
    n_words = len(PT.words_of(text).split())
    if code == PT.GO and _PLAIN_GO.match(PT.words_of(text)) and _safe_go(text, last_line):
        # CHAT-llm1: an unmistakable go ("go", "go ahead", "start it") is read in code: no model, no wait
        return Read(PT.GO, BY_CODE, why="a plain go")
    if code == PT.HOLD and n_words <= _CONTROL_WORDS:
        return Read(PT.HOLD, BY_CODE, why="a plain hold")
    if code == PT.QUESTION:
        # NOTE-20: a question about the mesh, in question words (typos and no question mark included): ours to answer
        return Read(code, BY_CODE, why="a question about the mesh")
    # CHAT-llm2: a question with a number or a plan word in it is the model's to tell apart from a request
    advice = not carries and asks_advice(text)
    requirement = PT.requirement_content(text, carries=carries)
    if requirement and not (advice and code == PT.NOTE):
        # (only words that would be SET as a requirement are asked of the model: a question the intake answers
        # already, "what element type will it use?", sets nothing)
        return Read(code, BY_CODE, why="requirement content")
    if PT.exact_go(text):
        return Read(PT.GO, BY_CODE, why="the button's text")
    if not requirement and PT.context_statement(text, analysis=analysis):
        # "the part is cast aluminium", "we'll run this in Abaqus", "it's for a stress analysis" (the plan's own
        # analysis): kept and answered as kept (NOTE-25) - never a go, never the press-Proceed line, never a re-plan
        return Read(PT.NOTE, BY_CODE, why="context about the part")
    plan_word = PT.plan_change(text)
    if not PT.words_of(text) or (plan_word and not advice):
        return Read(code, BY_CODE, why="no words" if not PT.words_of(text) else "a plan word")
    raw = ""
    try:
        raw = await asyncio.wait_for((ask_fn or _ask)(messages_for(text, last_line, recent),
                                                      job_id=f"plan-go-{session_id}", user_id=user_id),
                                     timeout=max(timeout_s, ADVICE_TIMEOUT_S) if requirement and timeout_s == TIMEOUT_S
                                     else timeout_s)
        label = label_of(raw)
    except Exception as exc:  # noqa: BLE001 - a slow or failed model: the phrase reading decides (NOTE-18)
        label = ""
        logger.info("plan go: the model did not answer (%s, %s) - session=%s", RULE, type(exc).__name__, session_id)
    if requirement:
        # CHAT-llm2: "is 5 mm a sensible size here?" is a question about 5 mm, answered and never kept as a setting;
        # anything else with a number or a mesh word stays the requirement it was read as
        if code != PT.NOTE:
            # already read as a question for the intake ("what element type will it use?"): nothing would be set
            return Read(code, BY_MODEL if label else BY_FALLBACK, raw=raw, why="requirement content")
        if label == "question":
            return Read(PT.QUESTION, BY_MODEL, raw=raw, why="a question with a number in it")
        if not label and _EVALUATES.match(PT.words_of(text)):
            # no answer from the model, and the words ask whether something is good ("is / would / should / what"):
            # answered, never set - a request in question form ("can you do 1 mm on the bore?") stays a requirement
            return Read(PT.QUESTION, BY_FALLBACK, raw=raw, why="asks whether a value is good")
        return Read(code, BY_MODEL if label else BY_FALLBACK, raw=raw, why="requirement content")
    if plan_word:
        # "why did you pick that engine": the intake answers; a question never withdraws the plan (message._settle)
        return Read(code, BY_MODEL if label else BY_FALLBACK, raw=raw,
                    why="a question about the plan" if label == "question" else "a plan word")
    if label == CHAT and code != PT.HOLD:
        return Read(CHAT, BY_MODEL, raw=raw, why="small talk or off topic")
    if PT.answers_another_question(text, last_line):
        # "ok" to a question of ours that was not the press-Proceed line: the intake takes it as that answer
        other = PT.INTAKE
    elif code == PT.INTAKE:
        other = PT.INTAKE
    elif not PT.goish(text, consent=consent):
        # NOTE-18: the press-Proceed line only for words that could ask to start; a statement that is neither a
        # requirement, a question, a hold nor a go is kept as a note and answered as kept (NOTE-25)
        other = PT.NOTE
    else:
        other = PT.INTAKE if asked else PT.ASK
    if not label:
        # the phrase reading decides; where it is unsure of a go-ish message the go question is asked, once (asked
        # already, or an answer to another question: the intake answers); a plain statement is kept (NOTE-25)
        got = other if code == PT.NOTE else code
        if got == PT.GO and not _safe_go(text, last_line):
            got = other
        return Read(got, BY_FALLBACK, raw=raw, why="the phrase reading")
    if label == "go":
        if code == PT.HOLD:
            return Read(PT.HOLD, BY_MODEL, raw=raw, why="go, but the words say not yet")
        if not _safe_go(text, last_line):
            return Read(other, BY_MODEL, raw=raw, why="go, but a negation or another question's answer")
        return Read(PT.GO, BY_MODEL, raw=raw, why="go")
    if label == "wait":
        return Read(PT.HOLD, BY_MODEL, raw=raw, why="wait")
    if label == "question":
        if code == PT.ASK:
            return Read(PT.ASK, BY_MODEL, raw=raw, why="question: a go asked back")
        # NOTE-20: a question about the mesh (its count, its time, what is set) is answered from the plan's numbers;
        # any other question is the intake's
        return Read(PT.QUESTION if PT.about_the_mesh(text) else PT.INTAKE, BY_MODEL, raw=raw, why="question")
    if label == "requirement":
        if PT.asks(text):
            # NOTE-20: the words are a question - answered as one, never "I couldn't find a mesh setting in that"
            return Read(PT.QUESTION, BY_MODEL, raw=raw, why="requirement, but the words ask a question")
        return Read(PT.NOTE, BY_MODEL, raw=raw, why="requirement")
    # other: never a start; the go question once, else the intake answers
    return Read(other, BY_MODEL, raw=raw, why="other")


__all__ = ["BY_CODE", "BY_FALLBACK", "BY_MODEL", "LABELS", "PLAN_GO_PROMPT_BLOCKS", "RULE", "Read", "TIMEOUT_S",
           "compose_system", "label_of", "messages_for", "read"]
