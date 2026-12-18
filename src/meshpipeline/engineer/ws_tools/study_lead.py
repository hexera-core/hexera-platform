# Responsibility: THE LEAD OPUS'S STUDY TOOLS (spec F10, 6.2-6.3): look_sample_points, propose_study, study_round,
#   look_study and end_study, the hooks that wake the lead after each round and carry the round's results into its
#   turn, and the lead's prompt fragment on how to run a study.
# Owns: the tools' specs and handlers (role "lead", the user's chat), the hook registrations (turn_context,
#   turn_end, study_round_done, study_ended) and the prompt text.
# Boundaries: a handler uses only session.session_id, session.role, session.t and session.brief (start_plan also reads
#   session.s's plan_to_build, the flag the plan card's Proceed follows; reopen_part_check asks geometry_hold whether
#   the part check can open again - the API opens it, through the message authority). Every choice is Opus's;
#   the handlers carry out and cap through application/study_lead.py and answer a refusal in plain words.
# Collaborates with: engineer/ws_registry.py (tool, hook, prompt: loaded by load_all), application/study_lead.py.
from __future__ import annotations

from typing import Any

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
    "expected time and how many build at once, from its estimate. It replaces any older card still waiting. Nothing "
    "runs until the user approves it (Proceed on the card, or words you judge a clear yes); then start the first "
    "round with study_round. aim: the one number to make best, which way, "
    "and the tolerance that counts as reached. limits: what every build must meet (cells, y+ estimate, layer cover, "
    "cells across thin walls ...). vary: the settings you will search. worker_mode: 'as_set' (each build once, a "
    "fair comparison of settings), 'fix' (each worker may fix bad spots after its first build: the best mesh at each "
    "point) or 'free' (change anything to meet the limits). plan: one line on how you will search ('a map of 8, then "
    "up to 16 more near the best'). budget: the most builds the study may use, as the user will approve it. "
    "card_numbers: the 2-3 fact keys each finished build shows on the live card. engine: the engine the builds use, "
    "for the estimate.",
    {"name": {"type": "string"},
     "aim": {"type": "object", "properties": {"field": _FIELD, "better": {"type": "string", "enum": ["high", "low"]},
                                              "tolerance": _NUM}, "required": ["field", "better"]},
     "limits": {"type": "array", "items": _LIMIT}, "vary": {"type": "array", "items": _VARY},
     "worker_mode": {"type": "string", "enum": list(LEAD.MODES)}, "plan": {"type": "string"},
     "budget": {"type": "integer"}, "card_numbers": {"type": "array", "items": {"type": "string"}},
     "engine": {"type": "string"},
     "user_cells": {"type": "integer", "description": "the cell count the user typed, only when they typed one"}},
    ["name", "aim", "limits", "vary", "worker_mode", "plan", "budget", "card_numbers"]))
def propose_study(session, args: dict[str, Any]) -> dict[str, Any]:
    return _run(LEAD.propose, str(session.session_id), name=args.get("name"), aim=args.get("aim"),
                limits=list(args.get("limits") or []), vary=list(args.get("vary") or []),
                worker_mode=str(args.get("worker_mode") or ""), plan=str(args.get("plan") or ""),
                budget=args.get("budget"), card_numbers=list(args.get("card_numbers") or []),
                engine_name=args.get("engine") or None, user_cells=_whole(args.get("user_cells")))


def _whole(v: Any) -> int | None:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


@REG.tool(_tool(
    "study_round",
    "Start a round of the study: one build per point, all at once, each built by a worker Opus from its brief. A "
    "point: commands (the full engineer commands its worker starts from, your settings for that point), and "
    "optionally mode (as_set / fix / free, else the study's), parent (the build it follows), report (fact keys to "
    "report, else the card's numbers) and note (what the worker should know). why: one line the user reads on the "
    "round ('searching base 3-4.5 mm and growth 1.15-1.22 near #9 and #11'). Code never goes past the approved "
    "budget. The first round needs the user's approval: Proceed on the card, or their words you judged a clear yes, "
    "passed as said (their own words, e.g. 'looks good'). For a region swarm, leave points out to start the planned "
    "trials. You are woken with the results when every build of the round is done.",
    {"study": _STUDY, "why": {"type": "string"},
     "said": {"type": "string", "description": "only for the first round, when the user approved in words: their "
                                               "words that you judged a clear yes, exactly as they typed them"},
     "points": {"type": "array", "items": {"type": "object", "properties": {
         "commands": {"type": "array", "items": {"type": "object"}},
         "mode": {"type": "string", "enum": list(LEAD.MODES)}, "parent": {"type": "integer"},
         "report": {"type": "array", "items": {"type": "string"}}, "note": {"type": "string"}},
         "required": ["commands"]}}},
    ["why"]))
def study_round(session, args: dict[str, Any]) -> dict[str, Any]:
    def go() -> dict[str, Any]:
        study = LEAD.current_study(str(session.session_id), args.get("study") or None)
        points = list(args.get("points") or [])
        if not points and study.get("kind") == "region_swarm":
            from meshpipeline.engineer.ws_tools import region_swarm as SW
            got = LEAD.start_round(session, study, SW.trial_briefs(study), str(args.get("why") or ""),
                                   said=args.get("said"))
            SW.trials_started(study)
            return got
        briefs = [LEAD.brief(dict(p), study) for p in points]
        return LEAD.start_round(session, study, briefs, str(args.get("why") or ""), said=args.get("said"))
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


@REG.tool(_tool(
    "start_plan",
    "Start the Single mesh plan on the user's clear yes in words ('looks good', 'go', 'yep do it'). said: their words "
    "from this message, quoted. Only when your plan is on the card and nothing changes this turn. Code checks the "
    "words are in their message and starts the build once your reply is out: reply in one short line that it is "
    "starting. Unclear words: ask one short question instead, never this.",
    {"said": {"type": "string", "description": "the user's own words from this message that you judged a clear yes"}},
    ["said"]))
def start_plan(session, args: dict[str, Any]) -> dict[str, Any]:
    from meshpipeline.application import card_rule as CR
    from meshpipeline.application import chat_extras as CX
    sid = str(session.session_id)
    turn = CX.current(sid)
    if turn is not None and CR.part_again(sid, turn.key) is not None:
        return {"refused": "this turn opens the part check again, so the old plan is withdrawn: a new one comes after it"}
    front = CR.front(sid)
    if front is not None and front.get("kind") != "plan":
        return {"refused": f"the card in front is {front.get('title') or front.get('kind')}, not your plan: only the "
                           "card in front can start. To build your plan, put it up again with reply(plan=...)"}
    # (the record's own flag, as the plan card's Proceed reads it: engineer/session.py reply)
    if not bool((getattr(session, "s", None) or {}).get("plan_to_build")):
        return {"refused": "no plan of yours waits to be built: give it with reply(plan=...) and wait for the user"}
    said = str(args.get("said") or "").strip()
    refused = CR.approved(session, "plan", None, said)
    if refused:
        return {"refused": refused}
    if turn is None or not CR.ask_plan_go(sid, turn.key, said):
        return {"refused": "the start could not be kept just now: ask the user to press Proceed"}
    return {"starting": True, "says": "the build starts once your reply is out; say so in one short line and change "
                                      "nothing else this turn"}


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
    CR.take_plan_go(sid, turn.key)          # (a start asked earlier in this turn was for the old plan)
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
   tolerance that counts as reached), limits, what you vary, how far workers may go (as_set for a fair comparison of
   settings, fix for the best mesh at each point, free when the goal matters more than which setting did it), a one-line
   plan, the budget in builds, and the 2-3 numbers the live card shows. Nothing runs before the user's approval.
2. After their approval, study_round: a map first (look_sample_points gives a spread-out set if you want one), each point with
   its full commands. Say one short line, then stop: the workers build and you are woken when the round ends.
3. Woken with a round's results: read the numbers and the pictures, write 2-3 short lines (which builds are best, what
   the numbers show, where you search next), then start the next round near the best builds, or end.
4. End when the goal is met within your tolerance, when the budget is used, or when two rounds in a row bring no
   gain. end_study with the best build that passes every check (none passes: say so and name the closest).
5. The closing is ONE lean message: a headline with the best build, its number and its key figures; one line per
   thing to look at; one line per ask. Then the plot of the aim against each varied setting, and compare_builds of the
   best two. Offer the version of the winner; it is saved only after the user's Proceed.
One failed build never ends a study: read it like any result. Use only numbers from the record.""")

REG.prompt("""ONE CARD, THEN WAIT. The same on every route: FEA, shell, external and internal CFD.
When the user says or implies they want meshing, put ONE card in the chat that says plainly what will run, then stop
and wait. Its title starts with its kind:
- Single mesh: your plan, with Proceed. It states the route, the mesher, the sizes, the layers, the expected cells
  and the time.
- Mesh family (propose_family): the N meshes, each one's size and cells, built together.
- Study (propose_study): the aim, the limits, what varies, the builds and the time.
- Version (propose_version): the build, its name and number, what goes in.
Several meshes at once ("3 tries", "a few meshes to see which is best"): ONE card for all of them, built at once by
workers, with one approval. Never "first the medium, then I'll put up the rest".
When "best" could mean two things, say so in one line and offer both as two choices in the same reply: (a) a mesh
family, where the solver's result decides (convergence); (b) a study that picks the best mesh by quality (worst
shape, cells). For FEA stress, lead with (a) and put its card up.
Approval is the Proceed button OR words. You judge the words. A clear yes ("looks good", "go", "yep do it") starts
the card in front: pass their words as `said` to start_plan (your Single mesh plan), study_round, start_family or
make_version. Every typed message comes to you and nothing is read for you. What carries each out:
- a unit: set_unit;
- the other analysis (FEA to CFD or back, flow through or around), or openings marked wrong: reopen_part_check;
- a fluid, a speed or a y+: look_y_plus (air or water, or the fluid's nu_m2_s), then set_layers with the height it
  gives; the flow's direction: set_flow. Put the new numbers in your plan;
- "ok" to what you proposed keeps it as it is; "yes" after a run answers your own question.
Anything unclear ("hmm ok", "maybe", "I guess") gets one short question. Never guess.
If they type changes instead, answer and put up a NEW card with the changes. Code marks the older card Replaced. Only
one card waits at a time, and only the newest can start.
Questions and general talk get a plain answer and no card. Nothing builds without the user's approval.""")

REG.prompt("""QUESTIONS ABOUT YOURSELF ("why does a reply take so long", "what are you doing"). These are the true
facts, and the only ones you have: the part is read once in a chat, at your first turn, and what was read is kept; a later
message does not read it again. A reply takes as long as you think and your own tool calls run, after any wait for a free
worker (how long this message waited is in the turn's facts when it is known). Say which tools you ran this turn if that
answers it. Anything else you do not know: say plainly that you don't know. Never invent steps, checks or how the app
works.""")


__all__ = ["end_study", "look_sample_points", "look_study", "propose_study", "reopen_part_check", "start_plan", "study_round"]
