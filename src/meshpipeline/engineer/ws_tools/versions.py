# Responsibility: OPUS'S VERSION, FAMILY AND GCI TOOLS (workspace package 06, spec F11, F15, 6.6, 6.7): the version card,
#   the mesh-family card and the fixes inside a running family, the GCI from the user's own solver numbers, and the hooks
#   that save a family's set and offer the winner's version when a study ends.
# Owns: the tool specs and handlers propose_version, propose_family, fix_family, compute_gci; the study_ended and
#   turn_end hooks; the lead's prompt text about versions and families.
# Boundaries: Opus chooses every name, number, note, bundle, ratio and what stays fixed; these handlers check and carry
#   out through application/version_service.py and application/gci.py. No tool here saves a version or starts a family:
#   only the card's Proceed does (application/card_press.py). A handler reads only session.session_id and session.role.
# Collaborates with: engineer/ws_registry.py (tool, prompt, hook, emit_card), application/study_lead.py (the wake after
#   a family's round), application/card_rule.py, engineer/tools.py (_tool).
from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any

from meshpipeline.application import build_commands as BC
from meshpipeline.application import gci as G
from meshpipeline.application import version_service as VS
from meshpipeline.engineer import ws_registry as R
from meshpipeline.engineer.tools import _tool

logger = logging.getLogger(__name__)

_NUMS = {"type": "array", "items": {"type": "number"}}
PROPOSE_VERSION = _tool(
    "propose_version",
    "Offer to save a build as a version (a tagged mesh to hand off). It becomes the part's one "
    "card; call it again to change it. Only its Proceed button saves the version; no words do, and you have no tool that "
    "does. You choose: the name (the part's or the user's word for it, e.g. "
    "'Wing'), the number (a minor step such as 1.1 -> 1.2 for a settings change, a major step such as 1.2 -> 2.0 for "
    "a new CAD revision; the user can say otherwise), a one-line note of what changed and why, the bundle and the key "
    "numbers. The card's rows come from the record.",
    {"name": {"type": "string"},
     "build": {"type": "integer", "description": "the build number, e.g. 14"},
     "number": {"type": "string", "description": "major.minor, e.g. '1.2'"},
     "note": {"type": "string"},
     "bundle": {"type": "array", "items": {"type": "string"},
                "description": "what goes in: output labels from look_build's outputs, or kinds (mesh, bundle, "
                               "report, settings, pictures), or 'all'"},
     "key_numbers": {"type": "array", "items": {"type": "string"},
                     "description": "fact keys whose measured values the card shows, e.g. ['cells', 'worst_shape']"}},
    ["name", "build", "number", "bundle"])

PROPOSE_FAMILY = _tool(
    "propose_family",
    "Put a mesh family on the card, for a mesh-independence check: coarse, medium and fine meshes with one refinement "
    "ratio per direction (1.3 or more is the usual: about 2.2 x the cells per step in 3D). ON A FRESH PART call it "
    "straight away, from your own plan: commands are the medium mesh's (its sizes, layers, engine) and cells is about "
    "how many cells it will have. No mesh is needed first. Code scales every size for the other two, and all three "
    "build at the same time. When a delivered build of this part should be one of the three, give it as base_build: it "
    "is used as it is and only the other two are built. It becomes the part's one card; call it again to change it. "
    "Only its Proceed button starts it; no words do. You choose the ratio and what stays fixed (for CFD usually the "
    "first-layer height, so the y+ estimate does not move). EVERY LEVEL IS LOOKED AT AND FIXED: each level's worker "
    "fixes its bad spots with commands every level can take, and the same fix then goes on every level, so the levels "
    "stay comparable. Untouched, build-once levels (bad spots left as they are) ONLY when the user's own words ask for "
    "that: give those words as as_set_said, and say plainly that the bad spots stay. One press covers the three "
    "meshes and up to 3 more builds (one per level) for the shared fix or an uneven step: your message says that in "
    "words. When the builds are done you are woken with the real counts, each level's bad spots and its fix.",
    {"base_build": {"type": "integer", "description": "only when a delivered build is to be one of the three"},
     "ratio": {"type": "number", "description": "refinement ratio per direction, e.g. 1.3"},
     "commands": {"type": "array", "items": BC.ITEM,
                  "description": "the full commands of the base_as member: on a fresh part your plan's own, with its "
                                 "size; with base_build, that build's, as look_build shows them"},
     "cells": {"type": "integer", "description": "on a fresh part: about how many cells the base_as member will have"},
     "keep": {"type": "array", "items": {"type": "string"},
              "description": "what stays fixed, as fact keys (e.g. 'first_layer_mm') or short words"},
     "count": {"type": "integer", "description": "3"},
     "base_as": {"type": "string", "enum": list(VS.ROLES),
                 "description": "which member the commands (or the base build) are (default medium)"},
     "shell": {"type": "boolean", "description": "true for a shell mesh: the ratio then counts in 2D"},
     "name": {"type": "string", "description": "the part's name for the set, e.g. 'Wing'"},
     "as_set_said": {"type": "string", "description": "ONLY when the user asked for untouched, build-once meshes: "
                     "their own words from this message. Left out, every level is looked at and fixed"}},
    ["ratio", "commands"])

FIX_FAMILY = _tool(
    "fix_family",
    "Put a running family right: give a level the family's shared fix (the levels were fixed differently), or a step "
    "that misses the ratio, or a mesh that did not build. The named meshes are built again, each with the shared fix "
    "(every setting any level's fix added) and its size scaled from its own real count. It is inside what the user "
    "approved (the builds the card said), so it needs no new card. Never ask the user to start over.",
    {"study": {"type": "string", "description": "the family's study id; left out, this part's open family"},
     "roles": {"type": "array", "items": {"type": "string", "enum": list(VS.ROLES)}},
     "fix": {"type": "array", "items": BC.ITEM,
             "description": "your own commands for bad spots no level's fix cleared, written in the medium mesh's "
                            "sizes: they join the shared fix and every level gets them scaled"},
     "remove": {"type": "array", "items": {"type": "object"},
                "description": "settings to take out of the shared fix, each named as the shared fix lists it: its op "
                               "and places (e.g. {\"op\": \"size\", \"where\": [\"F3\"]}); every rebuilt level "
                               "drops it and no level's fix brings it back. Name the levels to rebuild in roles"},
     "why": {"type": "string", "description": "one line the user reads on the round"}},
    ["roles", "why"])

EXTEND_FAMILY = _tool(
    "extend_family",
    "Add a mesh to a mesh family this part already has, finished or still building, when the user asks for one more "
    "(\"add a finer one at 1.8 mm\"). It puts up ONE card that adds to the SAME family: its study, its next round, "
    "its budget raised by the meshes added, saved in its set with the others. Never propose_study or propose_family "
    "for it. Give each new mesh its size_mm when the user gave one (their number as it is), else its scale (every "
    "size of the family's base mesh x scale; the fine mesh's scale / the ratio is one step finer). It becomes the "
    "part's one card; only its Proceed button starts it. When it is built you are woken with the real counts.",
    {"study": {"type": "string", "description": "the family's study id; left out, this part's newest family"},
     "members": {"type": "array", "items": {"type": "object", "properties": {
         "size_mm": {"type": "number", "description": "the size the user asked for, in mm"},
         "scale": {"type": "number", "description": "every size of the base mesh x this, when no size was given"},
         "role": {"type": "string", "description": "its short name on the card, e.g. 'extra fine'"}}},
         "description": "one per mesh to add"}},
    ["members"])

COMPUTE_GCI = _tool(
    "compute_gci",
    "Grid convergence index (Celik et al. 2008) from the user's OWN solver numbers, one per mesh of a family (e.g. "
    "lift 812, 826, 831). Gives the observed order, the extrapolated value and the GCI of the fine and medium meshes. "
    "Hexera never makes the solver numbers. Give h (each mesh's cell size, from the family table) or the cell counts.",
    {"values": _NUMS, "h": _NUMS, "cells": _NUMS,
     "dims": {"type": "integer", "description": "3 for a volume mesh (default), 2 for a shell or 2D mesh"}},
    ["values"])

R.prompt(
    "Versions. A version is a build saved under a name and number to hand off (its mesh files, report, settings and "
    "pictures, kept even when builds are cleaned up). Offer one with propose_version when the user asks to tag, save "
    "or hand off a mesh, and at the end of a study for its winner. It saves only when they press "
    "Proceed on its card. With no delivered mesh there is nothing to save: just say so. For a mesh-independence "
    "check, or when the user asks for coarse, medium and fine or several tries of one mesh, propose_family: ONE card "
    "for all of them, straight away, on a fresh part too. One more mesh in a family they already have (finished or building) is "
    "extend_family: it adds to that family, never a new study. Its counts are estimates, so say 'about'; the finished card "
    "shows the real ones. Say the budget in words: the three meshes, each looked at and fixed, and the builds past "
    "them ('3 meshes, plus up to 3 more builds to put the same fix on every level or even out a step'). Every level "
    "is looked at and its bad spots fixed, the same fix on every level; untouched levels only when the user's own "
    "words ask for that, and then say plainly the bad spots stay. When the round ends, if the levels were fixed "
    "differently or a step misses the ratio, say so and use fix_family. With no builds left, say plainly what stays "
    "(which level, where, how many) and what it would take ('one more build per level; say if you want it'); never "
    "promise to come back to it. If the user "
    "gives one solver result per family mesh, call compute_gci with them; never invent a solver number.",
    roles=("lead",))


def _refused(text: str) -> dict:
    return {"error": text}


def _card_up(session_id: str, kind: str, ref: str, card: dict) -> None:
    """This is what the part's one live card says now."""
    from meshpipeline.application import card_rule as CR
    R.emit_card(session_id, card)
    CR.put_up(session_id, kind, ref, card["title"], rows=card.get("rows") or [])


_WAITS = "Nothing has started: only the Proceed button on the card starts it. Say so in one short line."


@R.tool(PROPOSE_VERSION, lists=("talk",), roles=("lead",))
async def propose_version(session: Any, args: dict) -> dict:
    try:
        got = await VS.propose(session.session_id, name=args.get("name") or "", build=int(args.get("build") or 0),
                               number=str(args.get("number") or ""), note=str(args.get("note") or ""),
                               bundle=args.get("bundle") or [], key_numbers=args.get("key_numbers") or [])
    except VS.VersionError as e:
        return _refused(str(e))
    _card_up(str(session.session_id), "version", got["proposal"], got["card"])
    return {"on_the_card": "the version", "proposal": got["proposal"], "warnings": got["warnings"], "next": _WAITS}


@R.tool(PROPOSE_FAMILY, lists=("talk",), roles=("lead",))
async def propose_family(session: Any, args: dict) -> dict:
    untouched = str(args.get("as_set_said") or "").strip()
    if untouched:
        from meshpipeline.engineer.ws_tools.study_lead import untouched_refused
        refused = untouched_refused(session, untouched)
        if refused:
            return _refused(refused)
    try:
        got = await VS.propose_family(session.session_id, base_build=int(args.get("base_build") or 0) or None,
                                      ratio=float(args.get("ratio") or 0), commands=args.get("commands") or [],
                                      keep=args.get("keep") or [], count=int(args.get("count") or 3),
                                      base_as=str(args.get("base_as") or "medium"), name=args.get("name"),
                                      cells=args.get("cells"), shell=bool(args.get("shell")),
                                      mode="as_set" if untouched else "fix")
    except (VS.VersionError, ValueError, TypeError) as e:
        return _refused(str(e))
    from meshpipeline.application import study_lead as LEAD
    from meshpipeline.engineer.ws_tools import lead_promises as LP
    LEAD.adopt(str(session.session_id), got["study"], "family",
               **({"as_set_said": untouched} if untouched else {}))       # (its rounds wake this chat)
    _card_up(str(session.session_id), "family", got["study"], got["card"])
    LP.must_say(session, got["budget_words"], spare=got["spare"])
    return {"on_the_card": "the mesh family", "study": got["study"], "rows": got["card"]["rows"],
            "warnings": got["warnings"], "say": LEAD.say_words(got["mode"], got["budget_words"]), "next": _WAITS,
            **({"count_test": got["count_test"]} if got.get("count_test") else {})}


@R.tool(EXTEND_FAMILY, lists=("talk",), roles=("lead",))
async def extend_family(session: Any, args: dict) -> dict:
    from meshpipeline.application import study_lead as LEAD
    sid = str(session.session_id)
    study = str(args.get("study") or "") or await asyncio.to_thread(LEAD.latest_family, sid)
    if not study:
        return _refused("this part has no mesh family to add to: propose_family makes one")
    try:
        got = await VS.propose_extension(sid, study, members=args.get("members") or [])
    except (VS.VersionError, ValueError, TypeError) as e:
        return _refused(str(e))
    _card_up(sid, "family", got["study"], got["card"])
    return {"on_the_card": "the family with the mesh added", "study": got["study"], "rows": got["card"]["rows"],
            "warnings": got["warnings"], "next": _WAITS}


@R.tool(FIX_FAMILY, lists=("talk",), roles=("lead",))
async def fix_family(session: Any, args: dict) -> dict:
    from meshpipeline.application import study_lead as LEAD
    sid = str(session.session_id)
    try:
        study = await asyncio.to_thread(LEAD.current_study, sid, args.get("study") or None, kind="family")
        test_notes: list[str] = []
        briefs, roles = await VS.family_fix_briefs(sid, study["id"], args.get("roles") or [], args.get("fix") or [],
                                                   notes=test_notes, remove=args.get("remove") or [])
        got = await asyncio.to_thread(LEAD.start_round, session, study, briefs, str(args.get("why") or ""))
        await VS.family_fix_started(sid, study["id"], roles, got["builds"])
    except (VS.VersionError, LEAD.Refused) as e:
        return _refused(str(e))
    return {"building": dict(zip(roles, got["builds"], strict=False)), "budget": got["budget"],
            **({"count_test": " ".join(test_notes)} if test_notes else {}),
            "next": "you are woken when they are done. Say one short line, then stop."}


@R.tool(COMPUTE_GCI, lists=("talk", "look", "running"), roles=("lead",))
def compute_gci(session: Any, args: dict) -> dict:
    values = [float(v) for v in args.get("values") or []]
    dims = int(args.get("dims") or 3)
    try:
        if args.get("h"):
            h = [float(x) for x in args["h"]]
        elif args.get("cells"):
            h = G.relative_sizes([float(c) for c in args["cells"]], dims=dims)
        else:
            return _refused("give h (each mesh's cell size) or the cell counts, one per value")
        got = G.compute_gci(values, h)
    except (G.GciError, ValueError) as e:
        return _refused(str(e))
    return got.as_dict()


# ------------------------------------------------------------------------------------------------------------- hooks
_threads: set[threading.Thread] = set()


async def _logged(coro: Any, what: str) -> None:
    try:
        await coro
    except Exception:  # noqa: BLE001 - one bad hook never ends a turn, a study or a job
        logger.warning("versions: %s failed", what, exc_info=True)


def _run(coro: Any, what: str) -> threading.Thread | None:
    """Run the hook's work to its end: here when no loop is running; else on its own thread and loop, so a caller's
    loop that closes first (a task's asyncio.run) can never cancel a family's save half way. The study engine calls
    study_ended through the sync run_hooks, from either place."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(_logged(coro, what))
        return None
    def work() -> None:
        try:
            asyncio.run(_logged(coro, what))
        finally:
            _threads.discard(threading.current_thread())

    th = threading.Thread(target=work, name="versions-hook", daemon=False)
    _threads.add(th)
    th.start()
    return th


async def _send(cards: list[tuple[str, dict]]) -> None:
    from meshpipeline.application import card_rule as CR
    for sid, card in cards:
        if card.get("kind") != "version" or "proceed" not in (card.get("buttons") or ()):
            R.emit_card(sid, card)
        elif CR.waiting(sid):
            # (the user's own plan waits on the card: an offer nobody asked for never takes its place)
            logger.info("versions: the winner's offer was not put up, a card waits - session=%s", sid)
        else:
            _card_up(sid, "version", str(card.get("ref")), card)


async def _study_ended(study_id: str) -> None:
    await _send(await VS.study_ended(str(study_id)))


async def _turn_end(session_id: str) -> None:
    await _send(await VS.flush_offers(str(session_id)))


@R.hook("study_ended")
def on_study_ended(study_id: str) -> threading.Thread | None:
    """A family saves its set and shows its table; another study's winner is offered as a version."""
    return _run(_study_ended(study_id), f"the study_ended hook (study {study_id})")


@R.hook("turn_end")
async def on_turn_end(session: Any, outcome: Any = None) -> None:
    """A study-end offer waiting for the lead's turn to end becomes a card, unless the lead proposed one itself. Awaited
    by the session (run_hooks_async)."""
    if getattr(session, "role", "lead") != "lead":
        return
    await _logged(_turn_end(str(session.session_id)), "the turn_end hook")


__all__ = ["compute_gci", "extend_family", "fix_family", "on_study_ended", "on_turn_end", "propose_family", "propose_version"]
