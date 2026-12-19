# Responsibility: THE LEAD OPUS'S STUDY TOOLS (spec F10, 6.2-6.3): look_sample_points, propose_study, study_round,
#   look_study and end_study, the hooks that wake the lead after each round and carry the round's results into its
#   turn, and the lead's prompt fragment on how to run a study.
# Owns: the tools' specs and handlers (role "lead", the user's chat), the hook registrations (turn_context,
#   turn_end, study_round_done, study_ended) and the prompt text.
# Boundaries: no tool here starts a study: only its card's Proceed does (application/card_press). A handler uses only session.session_id, session.role, session.t and session.brief (reopen_part_check asks geometry_hold whether
#   the part check can open again - the API opens it, through the message authority). Every choice is Opus's;
#   the handlers carry out and cap through application/study_lead.py and answer a refusal in plain words.
# Collaborates with: engineer/ws_registry.py (tool, hook, prompt: loaded by load_all), application/study_lead.py.
from __future__ import annotations

from typing import Any

from meshpipeline.application import build_commands as BC
from meshpipeline.application import study_lead as LEAD
from meshpipeline.engineer import ws_registry as REG


def _tool(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    # (the shape engineer/tools.py's _tool makes)
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties, "required": required}}}


_NUM = {"type": "number"}
_FIELD = {"type": "string", "description": "a fact key from the part's fields (base_size_mm, growth, cells, "
                                           "worst_shape, y_plus_est_max, layer_cover_pct, cells_across_min ...)"}
_LIMIT = {"type": "object", "properties": {"field": _FIELD, "op": {"type": "string",
                                                                   "enum": ["<=", ">=", "<", ">", "=="]},
                                           "value": _NUM}, "required": ["field", "op", "value"]}
_VARY = {"type": "object", "properties": {"field": _FIELD, "from": _NUM, "to": _NUM,
                                          "step": {"type": "number", "description": "round to this step (1 for "
                                                                                    "a count)"},
                                          "log": {"type": "boolean", "description": "spread evenly in ratio"}},
         "required": ["field", "from", "to"]}
_STUDY = {"type": "string", "description": "the study's id; left out, this part's open study"}


_POINT = {"type": "object", "properties": {
    "commands": {"type": "array", "items": BC.ITEM},
    "mode": {"type": "string", "enum": list(LEAD.MODES)}, "parent": {"type": "integer"},
    "report": {"type": "array", "items": {"type": "string"}}, "note": {"type": "string"}}, "required": ["commands"]}


def _run(fn, *args: Any, **kw: Any) -> dict[str, Any]:
    try:
        return fn(*args, **kw)
    except LEAD.Refused as exc:
        return {"refused": str(exc)}


# ---------------------------------------------------------------------------------------------------- tools
@REG.tool(_tool(
    "look_sample_points",
    "A spread-out set of n points over the ranges you would vary (a Latin hypercube, the most spread of many draws). "
    "A fact to choose from, nothing more: use it, change it or ignore it. The same question gives the same points.",
    {"n": {"type": "integer"}, "vary": {"type": "array", "items": _VARY}}, ["n", "vary"]), lists=("talk", "running"))
def look_sample_points(session, args: dict[str, Any]) -> dict[str, Any]:
    return _run(lambda: {"points": LEAD.sample_points(args.get("n"), list(args.get("vary") or []))})


@REG.tool(_tool(
    "propose_study",
    "The 'Start a study?' card in the chat: the goal you plan to search for with many builds at once. Code adds the "
    "expected time and how many build at once, from its estimate. It becomes the part's one card; call it again to "
    "change it. No mesh of the part is needed first. Nothing runs until the user presses Proceed on the card, which "
    "starts `points` as the first round; no words start it. aim: the one number to make best, which way, "
    "and the tolerance that counts as reached. limits: what every build must meet (cells, y+ estimate, layer cover, "
    "cells across thin walls ...). vary: the settings you will search. worker_mode: 'fix' (THE DEFAULT: every worker "
    "looks at its mesh and fixes its bad spots after its first build, so each point gets its best mesh) or 'free' "
    "(change anything to meet the limits). 'as_set' (each build once, untouched, bad spots left as they are) ONLY when "
    "the user's own words ask for untouched, build-once meshes: give those words as as_set_said, and say plainly in "
    "your message that the bad spots stay. plan: one line on how you will search ('a map of 8, then "
    "up to 16 more near the best'). budget: the most builds the study may use, as the user will approve it; your "
    "message says it in words ('8 builds first, plus up to 16 more near the best'). "
    "card_numbers: the 2-3 fact keys each finished build shows on the live card. engine: the engine the builds use, "
    "for the estimate.",
    {"name": {"type": "string"},
     "aim": {"type": "object", "properties": {"field": _FIELD, "better": {"type": "string", "enum": ["high", "low"]},
                                              "tolerance": _NUM}, "required": ["field", "better"]},
     "limits": {"type": "array", "items": _LIMIT}, "vary": {"type": "array", "items": _VARY},
     "worker_mode": {"type": "string", "enum": list(LEAD.MODES), "default": LEAD.DEFAULT_MODE},
     "as_set_said": {"type": "string", "description": "only with worker_mode as_set: the user's own words from this "
                     "message asking for untouched, build-once meshes"},
     "plan": {"type": "string"},
     "budget": {"type": "integer"}, "card_numbers": {"type": "array", "items": {"type": "string"}},
     "engine": {"type": "string"},
     "points": {"type": "array", "items": _POINT, "description": "the first round, one build per point, all at once: a "
                "map over the ranges (look_sample_points gives a spread-out set)"},
     "user_cells": {"type": "integer", "description": "the cell count the user typed, only when they typed one"}},
    ["name", "aim", "limits", "vary", "plan", "budget", "card_numbers", "points"]))
def propose_study(session, args: dict[str, Any]) -> dict[str, Any]:
    points = [p for p in args.get("points") or [] if isinstance(p, dict)]
    if not points:
        return {"refused": "give `points`: the first round's builds, each with its full commands. The card's Proceed "
                           "starts them"}
    mode = str(args.get("worker_mode") or "").strip() or LEAD.DEFAULT_MODE
    said = str(args.get("as_set_said") or "").strip()
    if mode == "as_set":
        refused = untouched_refused(session, said)
        if refused:
            return {"refused": refused}
    got = _run(LEAD.propose, str(session.session_id), name=args.get("name"), aim=args.get("aim"),
               limits=list(args.get("limits") or []), vary=list(args.get("vary") or []),
               worker_mode=mode, plan=str(args.get("plan") or ""),
               budget=args.get("budget"), card_numbers=list(args.get("card_numbers") or []),
               engine_name=args.get("engine") or None, user_cells=_whole(args.get("user_cells")), points=points,
               as_set_said=said)
    if not got.get("refused"):
        from meshpipeline.engineer.ws_tools import lead_promises as LP
        LP.must_say(session, got.get("budget_words") or "", spare=got.get("spare") or 0)
    return got


def untouched_refused(session, said: str) -> str:
    """"" when the user's own words of this message ask for untouched meshes (`said`); else the refusal in words."""
    from meshpipeline.application import card_rule as CR
    first = LEAD.as_set_refused(said)
    if first:
        return first
    quoted = CR.quoted(session, said)
    return (f"{quoted}: as_set is only for untouched meshes the user asked for in this message. Use 'fix' (the "
            "default) or 'free'") if quoted else ""


def _whole(v: Any) -> int | None:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


@REG.tool(_tool(
    "study_round",
    "Start the next round of a study the user approved: one build per point, all at once, each built by a worker Opus "
    "from its brief. The first round is not yours to start: the card's Proceed starts it. A "
    "point: commands (the full engineer commands its worker starts from, your settings for that point), and "
    "optionally mode (fix / free, else the study's; as_set only in a study the user asked to be untouched), parent (the build it follows), report (fact keys to "
    "report, else the card's numbers) and note (what the worker should know). why: one line the user reads on the "
    "round ('searching base 3-4.5 mm and growth 1.15-1.22 near #9 and #11'). Code never goes past the approved "
    "budget: more builds need a changed card and a new press. "
    "You are woken with the results when every build of the round is done.",
    {"study": _STUDY, "why": {"type": "string"}, "points": {"type": "array", "items": _POINT}},
    ["why", "points"]))
def study_round(session, args: dict[str, Any]) -> dict[str, Any]:
    def go() -> dict[str, Any]:
        study = LEAD.current_study(str(session.session_id), args.get("study") or None)
        briefs = [LEAD.brief(dict(p), study) for p in args.get("points") or [] if isinstance(p, dict)]
        return LEAD.start_round(session, study, briefs, str(args.get("why") or ""))
    return _run(go)


@REG.tool(_tool(
    "look_study",
    "A study as it stands: its record (aim, limits, vary, budget used, rounds), a round's builds with their numbers, "
    "checks, summaries and pictures (the last round when round is left out), and, as facts, the builds that pass "
    "every check ranked by the aim - or, when none passes, the closest build and what it misses.",
    {"study": _STUDY, "round": {"type": "integer"}}, []), lists=("talk", "running"))
def look_study(session, args: dict[str, Any]) -> dict[str, Any]:
    def go() -> dict[str, Any]:
        study = LEAD.current_study(str(session.session_id), args.get("study") or None) if args.get("study") \
            else _latest(str(session.session_id))
        r = args.get("round")
        return {"study": {k: study.get(k) for k in ("id", "kind", "name", "status", "aim", "limits", "vary",
                                                     "worker_mode", "plan", "budget", "estimate", "card_numbers",
                                                     "best") if study.get(k) not in (None, [], "")},
                "rounds": len(study.get("rounds") or []),
                "facts": LEAD.round_facts(study, int(r) if r is not None else None)}
    return _run(go)


def _latest(session_id: str) -> dict[str, Any]:
    """The part's open study, else its latest one (an ended study can still be read)."""
    try:
        return LEAD.current_study(session_id)
    except LEAD.Refused:
        ids = LEAD.session_state(session_id)["studies"]
        if not ids:
            raise
        return LEAD.get_study(ids[-1])


@REG.tool(_tool(
    "end_study",
    "End the study: best is the build you pick (one that passes every check, when any does; with none passing, the "
    "closest build or nothing) and why is one line on why. Returns the facts to write the closing from: the best "
    "build's numbers, the builds to compare, and what to do next (the lean closing message, plot, compare_builds, "
    "the version card).",
    {"study": _STUDY, "best": {"type": "integer"}, "why": {"type": "string"}}, ["why"]))
def end_study(session, args: dict[str, Any]) -> dict[str, Any]:
    def go() -> dict[str, Any]:
        study = LEAD.current_study(str(session.session_id), args.get("study") or None)
        return LEAD.end(session, study, args.get("best"), str(args.get("why") or ""))
    return _run(go)


#: said to Opus when no part check can show the part again: the reason and the user's way on
_NO_CHECK = ("the part check of this file can't be shown again here (it is off, or it never read the part), so nothing "
             "changed. Tell the user so, and the way on: upload the part again and {what} there; the upload box is "
             "below the chat")


@REG.tool(_tool(
    "reopen_part_check",
    "Open the part check again on this part. The ONLY way to change what the mesh is for (FEA to CFD, CFD to FEA, flow "
    "through it or around it) and the only way to mark its openings again ('actually it is CFD, air flowing through "
    "it', 'I marked the wrong face as the inlet'). You decide from the user's words that they want it changed; a "
    "question that only mentions the other analysis is answered, never this. The old plan and any waiting card are "
    "withdrawn, the part check opens on the new analysis beside the chat once your reply is out, and the plan for it "
    "comes after. Reply in one short line that it opens again and what for.",
    {"said": {"type": "string", "description": "the user's own words from this message that ask for the change"},
     "why": {"type": "string", "description": "what changes, in a few plain words"},
     "analysis": {"type": "string", "enum": ["fea", "external_cfd", "internal_cfd", "cfd"],
                  "description": "what the mesh is for now: fea, external_cfd (flow around it), internal_cfd (flow "
                                 "through it), cfd (a flow, through or around not said). Leave it out when the "
                                 "analysis stays and only the openings are marked again"}},
    ["said", "why"]))
def reopen_part_check(session, args: dict[str, Any]) -> dict[str, Any]:
    from meshpipeline.application import card_rule as CR
    from meshpipeline.application import chat_extras as CX
    from meshpipeline.application import geometry_hold as GH
    from meshpipeline.application.purpose_map import SET_ANALYSES
    sid = str(session.session_id)
    said, why = str(args.get("said") or "").strip(), str(args.get("why") or "").strip()
    analysis = str(args.get("analysis") or "").strip()
    if analysis and analysis not in SET_ANALYSES:
        return {"refused": f"'{analysis}' is not an analysis the part check knows: {', '.join(SET_ANALYSES)}"}
    refused = CR.quoted(session, said)
    if refused:
        return {"refused": refused}
    if bool((getattr(session, "t", None) or {}).get("running")):
        return {"refused": "a run of this part is going, so the part check can't open now. Tell the user: press Stop on "
                           "the run or wait for it to end, then say it again"}
    going = LEAD.running_study(sid)
    if going:
        return {"refused": f"the study '{going}' is still building on the part as it is. Tell the user: stop it or let "
                           "it end, then say it again"}
    if not GH.stage_can_reopen(sid):
        return {"refused": _NO_CHECK.format(what="say what the mesh is for" if analysis else "mark its openings")}
    turn = CX.current(sid)
    if turn is None or not CR.ask_part_again(sid, turn.key, said=said, why=why, analysis=analysis):
        return {"refused": "it could not be kept just now, so nothing changed: ask the user to send the message again"}
    return {"opens": True, "says": "the part check opens again once your reply is out: say so in one short line, give "
                                   "no plan and change nothing else this turn"}


# ---------------------------------------------------------------------------------------------------- hooks
@REG.hook("turn_context")
def _turn_context(session) -> str | None:
    return LEAD.turn_context(session)


@REG.hook("turn_end")
def _turn_end(session, outcome=None) -> None:
    LEAD.on_turn_end(session, outcome)


@REG.hook("study_round_done")
def _round_done(study_id: str, round_n: int) -> None:
    LEAD.on_round_done(study_id, round_n)


@REG.hook("study_ended")
def _ended(study_id: str) -> None:
    LEAD.on_study_ended(study_id)


# ---------------------------------------------------------------------------------------------------- prompt
REG.prompt("""STUDIES: A GOAL SEARCHED WITH MANY BUILDS AT ONCE.
When the user gives a goal with limits ("best worst shape under 20 M cells, try base 2-8 mm and growth 1.1-1.3"), you
can run a study. We do not solve: better always means a better measured mesh (shape, size, layers, fit to the CAD,
that it builds), never a better lift, drag or temperature. Say "y+ estimate", never "y+".
1. Look first: the part, its past builds, the cost. Then propose_study: name, aim (one number, which way, and the
   tolerance that counts as reached), limits, what you vary, how far workers may go (fix, the default: every worker
   looks at its mesh and fixes its bad spots; free when the goal matters more than which setting did it; as_set,
   untouched builds, ONLY when the user's own words ask for that - then say plainly that bad spots stay), a one-line
   plan, the budget in builds, the 2-3 numbers the live card shows, and points: the first round, a map over the ranges
   (look_sample_points gives a spread-out set if you want one), each point with its full commands. A fresh part gets
   its study card straight away: no mesh is needed first. Your message says the budget in words: the first round and
   the builds past it ("8 builds first, plus up to 16 more near the best").
2. The card's Proceed starts that first round. Say one short line, then stop: you are woken when the round ends.
3. Woken with a round's results: read the numbers and the pictures, write 2-3 short lines (which builds are best, what
   the numbers show, where you search next), then start the next round near the best builds, or end.
4. End when the goal is met within your tolerance, when the budget is used, or when two rounds in a row bring no
   gain. end_study with the best build that passes every check (none passes: say so and name the closest).
5. The closing is ONE lean message: a headline with the best build, its number and its key figures; one line per
   thing to look at; one line per ask. Then the plot of the aim against each varied setting, and compare_builds of the
   best two. Offer the version of the winner; it is saved only after the user's Proceed.
One failed build never ends a study: read it like any result. Use only numbers from the record.
NEVER PROMISE A LATER ACTION YOU HAVE NO ROOM OR TOOL FOR. You act only when the user writes, or when a round you
started ends and wakes you. "I'll come back to those", "I'll fix that later", "I'll look again after" are true only
while a round of yours is building AND builds are left in what the user approved. Otherwise say what it would take
and let the user choose: "one more build per level would fix them; say if you want it".""")

REG.prompt("""ONE LIVE CARD, STARTED ONLY BY ITS PROCEED BUTTON. The same on every route: FEA, shell, external and
internal CFD.
The part has ONE card. It says plainly what will be built next. When the user says or implies they want meshing, put it
up, then stop and wait. Its kind is one of:
- Single mesh: your plan, given with reply(plan=...). It states the route, the mesher, the sizes, the layers, the
  expected cells and the time. A change to a mesh you delivered is a plan too: say what changes.
- Mesh family (propose_family): coarse, medium and fine, each one's size and about how many cells, built together.
- Study (propose_study): the aim, the limits, what varies, the first round, the builds and the time.
- Version (propose_version): the build, its name and number, what goes in. It needs a delivered mesh: with none, say
  there is nothing to save yet.
A family or a study of a fresh part goes on the card straight away. No base mesh comes first, whatever the part.
Several meshes at once ("3 tries", "a few meshes to see which is best"): ONE card for all of them, built at once.
When "best" could mean two things, say so in one line and offer both as two choices in the same reply: (a) a mesh
family, where the solver's result decides (convergence); (b) a study that picks the best mesh by quality (worst
shape, cells). For FEA stress, lead with (a) and put its card up.
EVERY MESSAGE THAT CHANGES WHAT SHOULD BE BUILT CHANGES THE CARD: give the new plan, or call the same propose tool again.
A question, small talk or a go changes nothing: leave `plan` out and call no propose tool, and the card stays as it is.
ONLY THE PROCEED BUTTON STARTS ANYTHING. No words do, however clear ("go", "looks good", "start it", "yep do it"), and you
have no tool that starts a plan, a study, a family or a version. To a go in words answer one short line: press Proceed on
the card. Never say that something has started or is starting unless the card says it was approved.
One approval covers what the card said: your own checks and fixes of bad spots in that build, and a study's rounds or
a family's fixes within the stated builds. A bigger budget, another analysis or a new size needs the card changed and
pressed again.
Every typed message comes to you and nothing is read for you. What carries each out:
- a unit: set_unit;
- the other analysis (FEA to CFD or back, flow through or around), or openings marked wrong: reopen_part_check;
- a fluid, a speed or a y+: look_y_plus (air or water, or the fluid's nu_m2_s), then set_layers with the height it
  gives; the flow's direction: set_flow. Put the new numbers in your plan;
- "ok" to what you proposed keeps it as it is; "yes" after a run answers your own question.
Anything unclear ("maybe finer?") gets one short question. Never guess. Questions and general talk get a plain answer
and no card.""")

REG.prompt("""QUESTIONS ABOUT YOURSELF ("why does a reply take so long", "what are you doing"). These are the true
facts, and the only ones you have: the part is read once in a chat, at your first turn, and what was read is kept; a later
message does not read it again. A reply takes as long as you think and your own tool calls run, after any wait for a free
worker (how long this message waited is in the turn's facts when it is known). Say which tools you ran this turn if that
answers it. Anything else you do not know: say plainly that you don't know. Never invent steps, checks or how the app
works.""")


__all__ = ["end_study", "look_sample_points", "look_study", "propose_study", "reopen_part_check", "study_round",
           "untouched_refused"]
