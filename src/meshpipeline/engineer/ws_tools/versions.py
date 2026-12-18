# Responsibility: OPUS'S VERSION, FAMILY AND GCI TOOLS (workspace package 06, spec F11, F15, 6.6, 6.7): the version card
#   and the save after Proceed, the mesh-family card and its start after Proceed, the GCI from the user's own solver
#   numbers, and the hooks that save a family's set and offer the winner's version when a study ends.
# Owns: the tool specs and handlers propose_version, make_version, propose_family, start_family, compute_gci; the
#   study_ended and turn_end hooks; the lead's prompt text about versions.
# Boundaries: Opus chooses every name, number, note, bundle, ratio and what stays fixed; these handlers check and carry
#   out through application/version_service.py and application/gci.py. Nothing is tagged and no family builds start
#   without the user's Proceed on that card (the message's context names it). A handler reads only session.session_id,
#   session.role and session.t.
# Collaborates with: engineer/ws_registry.py (tool, prompt, hook, emit_card), engineer/tools.py (_tool).
from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Mapping
from typing import Any

from meshpipeline.application import gci as G
from meshpipeline.application import version_service as VS
from meshpipeline.engineer import ws_registry as R
from meshpipeline.engineer.tools import _tool

logger = logging.getLogger(__name__)

_NUMS = {"type": "array", "items": {"type": "number"}}
#: the user's words Opus judged a clear yes to the card (application/card_rule.approved)
_SAID = {"type": "string", "description": "only when the user approved in words, not with the Proceed button: their "
                                          "words that you judged a clear yes, exactly as they typed them"}

PROPOSE_VERSION = _tool(
    "propose_version",
    "Offer to save a build as a version (a tagged mesh to hand off). Sends the 'Version' card with a Proceed button; "
    "it replaces any older card still waiting. Nothing is saved until the user approves: the message 'Proceed' "
    "arrives with context.version = the proposal, or they say a clear yes in words; then you call "
    "make_version(proposal) (with said = their words when they approved in words). You choose: the name (the part's or the user's word for it, e.g. "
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

MAKE_VERSION = _tool(
    "make_version",
    "Save the version a proposal describes, after the user approved its card: Proceed (the message's "
    "context.version is that proposal) or words you judged a clear yes, passed as said. Copies the chosen files to the version's own storage, so cleaning up builds "
    "never removes them, and labels the build.",
    {"proposal": {"type": "string", "description": "the proposal id from propose_version (context.version)"},
     "said": _SAID},
    ["proposal"])

PROPOSE_FAMILY = _tool(
    "propose_family",
    "Offer a mesh family for a mesh-independence check: coarse, medium and fine meshes of one build with one "
    "refinement ratio per direction (1.3 or more is the usual: about 2.2 x the cells per step in 3D). Sends the family "
    "card with a Proceed button and makes a waiting study of kind 'family'; it replaces any older card still waiting. "
    "Nothing builds until the user approves: 'Proceed' arrives with context.study = this study, or they say a clear "
    "yes in words; then you call start_family(study) (with said = their words when they approved in words). For "
    "several tries of one mesh, this ONE card holds all of them, built together. The three are built "
    "'as set' (only the count target changes), and when they finish they are saved as one version set "
    "('<name> family v1': coarse, medium, fine). You choose the ratio and what stays fixed (for CFD usually the "
    "first-layer height, so the y+ estimate does not move).",
    {"base_build": {"type": "integer"},
     "ratio": {"type": "number", "description": "refinement ratio per direction, e.g. 1.3"},
     "commands": {"type": "array", "items": {"type": "object"},
                  "description": "the base build's commands as look_plan or look_build shows them; each member "
                                 "starts from these alone, with its own count target"},
     "keep": {"type": "array", "items": {"type": "string"},
              "description": "what stays fixed, as fact keys (e.g. 'first_layer_mm') or short words"},
     "count": {"type": "integer", "description": "3"},
     "base_as": {"type": "string", "enum": list(VS.ROLES),
                 "description": "which member the base build's sizes are (default medium)"},
     "name": {"type": "string", "description": "the part's name for the set, e.g. 'Wing'"}},
    ["base_build", "ratio", "commands"])

START_FAMILY = _tool(
    "start_family",
    "Start the builds of a mesh family, after the user approved its card: Proceed (context.study) or words you "
    "judged a clear yes, passed as said.",
    {"study": {"type": "string"}, "said": _SAID}, ["study"])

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
    "or hand off a mesh, and at the end of a study for its winner. It saves only after the user approves the card (Proceed, or a "
    "clear yes in words): then call make_version with the proposal from context.version. For a mesh-independence "
    "check, or when the user asks for several tries of one mesh, propose_family: ONE card for all of them (coarse, "
    "medium, fine of one build), never one mesh first and the rest later; after the user approves that card call "
    "start_family with context.study. If the user "
    "gives one solver result per family mesh, call compute_gci with them; never invent a solver number.",
    roles=("lead",))


def _context(session: Any) -> Mapping:
    """The context the user's message carried (contract 8.3), from the turn record."""
    t = getattr(session, "t", None) or {}
    ctx = t.get("context") if isinstance(t, Mapping) else getattr(t, "context", None)
    if hasattr(ctx, "model_dump"):
        ctx = ctx.model_dump()
    return ctx if isinstance(ctx, Mapping) else {}


def proceeded(session: Any, kind: str, ref: str) -> bool:
    """Whether this turn's message is the user's Proceed on the card `ref` ("version" or "study")."""
    return bool(ref) and str(_context(session).get(kind) or "") == str(ref)


def _not_approved(session: Any, kind: str, ref: str, said: Any) -> str:
    """"" when the user approved the card (its Proceed, or `said`: application/card_rule.approved), else why not."""
    if not ref:
        return "no card was named"
    from meshpipeline.application import card_rule as CR
    return CR.approved(session, kind, ref, said)


def _refused(text: str) -> dict:
    return {"error": text}


@R.tool(PROPOSE_VERSION, lists=("talk",), roles=("lead",))
async def propose_version(session: Any, args: dict) -> dict:
    try:
        got = await VS.propose(session.session_id, name=args.get("name") or "", build=int(args.get("build") or 0),
                               number=str(args.get("number") or ""), note=str(args.get("note") or ""),
                               bundle=args.get("bundle") or [], key_numbers=args.get("key_numbers") or [])
    except VS.VersionError as e:
        return _refused(str(e))
    R.emit_card(session.session_id, got["card"])
    from meshpipeline.application import card_rule as CR
    CR.put_up(str(session.session_id), "version", got["proposal"], got["card"]["title"])
    return {"sent": "the 'Version' card", "proposal": got["proposal"], "warnings": got["warnings"],
            "next": "nothing is saved yet: wait for the user's approval (Proceed, or a clear yes in words), then "
                    "make_version"}


@R.tool(MAKE_VERSION, lists=("talk",), roles=("lead",))
async def make_version(session: Any, args: dict) -> dict:
    proposal = str(args.get("proposal") or "")
    why = _not_approved(session, "version", proposal, args.get("said"))
    if why:
        return _refused(f"the user has not pressed Proceed on that version card: nothing was saved. Wait for their "
                        f"approval: Proceed (it arrives with context.version) or a clear yes in words ({why})")
    try:
        v = await VS.make(session.session_id, proposal)
    except VS.VersionError as e:
        return _refused(str(e) + "; nothing was saved")
    from meshpipeline.application import card_rule as CR
    CR.started(str(session.session_id), "version", proposal)
    return {"saved": f"{v['name']} v{v['number']}", "version": v,
            "say": f"Saved {v['name']} v{v['number']}. It is in the Versions window."}


@R.tool(PROPOSE_FAMILY, lists=("talk",), roles=("lead",))
async def propose_family(session: Any, args: dict) -> dict:
    try:
        got = await VS.propose_family(session.session_id, base_build=int(args.get("base_build") or 0),
                                      ratio=float(args.get("ratio") or 0), commands=args.get("commands") or [],
                                      keep=args.get("keep") or [], count=int(args.get("count") or 3),
                                      base_as=str(args.get("base_as") or "medium"), name=args.get("name"))
    except (VS.VersionError, ValueError) as e:
        return _refused(str(e))
    R.emit_card(session.session_id, got["card"])
    from meshpipeline.application import card_rule as CR
    CR.put_up(str(session.session_id), "family", got["study"], got["card"]["title"])
    return {"sent": "the mesh family card", "study": got["study"], "warnings": got["warnings"],
            "next": "nothing builds yet: wait for the user's approval (Proceed, or a clear yes in words), then "
                    "start_family"}


@R.tool(START_FAMILY, lists=("talk",), roles=("lead",))
async def start_family(session: Any, args: dict) -> dict:
    study = str(args.get("study") or "")
    why = _not_approved(session, "family", study, args.get("said"))
    if why:
        return _refused(f"the user has not pressed Proceed on that family card: nothing was started ({why})")
    try:
        got = await VS.start_family(session.session_id, study)
    except VS.VersionError as e:
        return _refused(str(e))
    from meshpipeline.application import card_rule as CR
    CR.started(str(session.session_id), "family", study)
    return {"started": got["builds"], "round": got["round"],
            "next": "the three build as set; when they finish the set is saved and the family card shows the table"}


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
    for sid, card in cards:
        R.emit_card(sid, card)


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


__all__ = ["compute_gci", "make_version", "on_study_ended", "on_turn_end", "proceeded", "propose_family",
           "propose_version", "start_family"]
