# Responsibility: THE SWARM INSIDE ONE MESH, the lead's tools (spec 6.8): plan_region_swarm (several bad regions of one
#   built mesh, each tried by its own worker on a copy of the base, at the same time, as a study of kind region_swarm)
#   and join_reworks (the kept reworks applied together by ONE joining build, in order, through today's sequential
#   rework path - after code has checked that no two areas overlap, with a one-element margin).
# Owns: the tools' specs and handlers, the trial briefs of a planned swarm, the joining brief.
# Boundaries: Opus picks the regions, the fixes, and what to do with overlapping areas (merge them into one rework, or
#   join them in separate builds one after another). Code checks the overlap and refuses a join that would put two
#   overlapping areas in one build. Overlapping areas are never joined in parallel.
# Collaborates with: engineer/region_swarm.py (the overlap check), application/study_lead.py (the study, its card,
#   its rounds and its budget), application/build_ledger.py (the base build).
from __future__ import annotations

from typing import Any

from meshpipeline.application import study_lead as LEAD
from meshpipeline.application import study_pick as PICK
from meshpipeline.engineer import region_swarm as RS
from meshpipeline.engineer import ws_registry as REG
from meshpipeline.engineer.ws_tools.study_lead import _LIMIT, _STUDY, _run, _tool

_WHERE = {"type": "object", "description": "the area, as rework_region takes it: faces, a box (mm) or a point with "
                                           "radius_mm",
          "properties": {"faces": {"type": "array", "items": {"type": "string"}},
                         "box": {"type": "array", "items": {"type": "number"}},
                         "point": {"type": "array", "items": {"type": "number"}}, "radius_mm": {"type": "number"}}}
_TOOLS = ["remesh_size", "improve_quality", "move_nodes", "smooth_sizes", "n_through_wall", "edge_band", "layers"]


def _base(session_id: str, n: Any) -> dict[str, Any]:
    try:
        number = int(str(n).lstrip("#"))
    except (TypeError, ValueError) as exc:
        raise LEAD.Refused(f"{n!r} is not a build number") from exc
    got = PICK.as_dict(LEAD.ledger().get_build(str(session_id), number))
    if not got:
        raise LEAD.Refused(f"there is no build #{number} on this part")
    if got.get("status") not in PICK.DELIVERED:
        raise LEAD.Refused(f"build #{number} has no mesh to rework ({got.get('status_words') or got.get('status')})")
    return got


def _check(session_id: str, reworks: list[dict[str, Any]], base: dict[str, Any],
           element_mm: Any) -> tuple[float, str, list[dict[str, Any]]]:
    faces = RS.faces_of(session_id, LEAD.store())
    margin, source = RS.margin_mm(reworks, base.get("facts") or {}, element_mm)
    if len(reworks) < 2:
        return margin, source, []          # (one area: nothing to keep apart)
    if margin <= 0:
        raise LEAD.Refused("the one-element margin is not known: the base build has no element size in its record "
                           "and no rework gives size_mm. Measure the element size there and give element_mm.")
    return margin, source, RS.pairs(reworks, faces, margin)


def _said(pairs: list[dict[str, Any]], reworks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"areas": [RS.label(reworks[p["a"]], p["a"]), RS.label(reworks[p["b"]], p["b"])],
             **({"gap_mm": p["gap_mm"]} if "gap_mm" in p else {}), "why": p["why"]} for p in pairs if p["overlap"]]


@REG.tool(_tool(
    "plan_region_swarm",
    "Several bad regions of ONE built mesh fixed at the same time: each region goes to its own worker Opus, which "
    "tries fixes there (rework_region) on its own copy of the base build, in parallel. Shown as a 'Start a study?' "
    "card; its Proceed starts the trials (no words do). You are woken when they are done; then join_reworks applies the kept "
    "reworks together in one build. regions: each with a short name, where (the area, as rework_region takes it), a "
    "note for its worker, and optionally a first tool and args to start from. Code says at once which areas overlap "
    "or lie within one element of each other: those cannot be joined in one build. budget: left out, one build per "
    "region plus the joining builds the overlaps need.",
    {"base": {"type": "integer"}, "name": {"type": "string"},
     "regions": {"type": "array", "items": {"type": "object", "properties": {
         "name": {"type": "string"}, "where": _WHERE, "note": {"type": "string"},
         "tool": {"type": "string", "enum": _TOOLS}, "args": {"type": "object"}}, "required": ["name", "where"]}},
     "aim": {"type": "object", "properties": {"field": {"type": "string"},
                                              "better": {"type": "string", "enum": ["high", "low"]}}},
     "limits": {"type": "array", "items": _LIMIT}, "budget": {"type": "integer"},
     "card_numbers": {"type": "array", "items": {"type": "string"}},
     "element_mm": {"type": "number", "description": "the element size round the areas, when you measured it"}},
    ["base", "regions", "card_numbers"]))
def plan_region_swarm(session, args: dict[str, Any]) -> dict[str, Any]:
    def go() -> dict[str, Any]:
        sid = str(session.session_id)
        base = _base(sid, args.get("base"))
        regions = [dict(r) for r in args.get("regions") or [] if isinstance(r, dict)]
        if len(regions) < 1:
            raise LEAD.Refused("give at least one region")
        names = [str(r.get("name") or "").strip() for r in regions]
        if any(not n for n in names) or len(set(names)) != len(names):
            raise LEAD.Refused("give each region its own short name")
        for r in regions:
            box, why = RS.area_box(r, {f: {"box_mm": [0, 0, 0, 0, 0, 0]} for f in RS.area_faces(r)})
            if box is None:
                raise LEAD.Refused(f"region {r['name']}: {why}")
        margin, source, pairs = _check(sid, regions, base, args.get("element_mm"))
        passes = RS.join_passes(regions, pairs)
        need = len(regions) + len(passes)
        budget = int(args.get("budget") or need)
        if budget < len(regions) + 1:
            raise LEAD.Refused(f"the budget needs one build per region and at least one joining build: "
                               f"{len(regions) + 1} or more")
        n = int(base["number"])
        out = LEAD.propose(
            sid, name=str(args.get("name") or f"Fix {len(regions)} areas of #{n}"), aim=args.get("aim") or None,
            limits=list(args.get("limits") or []), vary=[], worker_mode="fix",
            plan=(f"Try each of the {len(regions)} areas on its own copy of #{n} at once, then join the kept fixes "
                  + ("in one build" if len(passes) == 1 else f"in {len(passes)} builds, one after another")),
            budget=budget, card_numbers=list(args.get("card_numbers") or []), engine_name=base.get("engine") or None,
            kind="region_swarm", meta={"base": n, "regions": regions})
        out["margin_mm"] = round(margin, 4)
        out["margin_from"] = source
        out["overlaps"] = _said(pairs, regions)
        out["joining_builds_needed"] = len(passes)
        return out
    return _run(go)


def trial_briefs(study: dict[str, Any]) -> list[dict[str, Any]]:
    """The planned swarm's trials: one brief per region, each a rework of the base on its own copy."""
    meta = LEAD.study_meta(study["id"])
    if meta.get("trials_started"):
        raise LEAD.Refused("the trials of this swarm have started already: join the kept reworks with join_reworks")
    base = meta.get("base")
    regions = list(meta.get("regions") or [])
    if base is None or not regions:
        raise LEAD.Refused("this swarm has no planned regions; give the points")
    out = []
    for r in regions:
        commands = [RS.command(r, int(base))] if r.get("tool") else []
        out.append({"commands": commands, "mode": "fix", "report": list(study.get("card_numbers") or []),
                    "parent": int(base), "rework_of": int(base),
                    "note": (f"Region “{r['name']}” of #{base}. {r.get('note') or ''} Try fixes in this area only, "
                             f"with rework_region on base #{base} where {r.get('where')}: every element outside it "
                             "stays as it was. Report the rework that worked (tool, where, args) with its numbers and "
                             "seconds.").replace("  ", " ")})
    return out


def trials_started(study: dict[str, Any]) -> None:
    """Mark the swarm's trials as started, once their round went through (a refused round starts nothing)."""
    meta = LEAD.study_meta(study["id"])
    meta["trials_started"] = True
    LEAD._save_meta(study["id"], meta)


@REG.tool(_tool(
    "join_reworks",
    "Apply the reworks the trials kept, together, in ONE build on base (today's safe path: they run one after another "
    "on the result of the one before, each kept only when the check finds no new error). Before that build code "
    "checks that no two areas overlap, share elements or lie within one element of each other. When some do, it "
    "refuses and names them: merge those areas into one rework, or say in_order: true to join them in separate "
    "builds one after another (this call starts the first; the result lists the rest for the next call, on the "
    "joining build). reworks: each with region (its name), build (the trial build that kept it), tool, where and "
    "args as the trial used them. The whole mesh is checked after the join, as every build is.",
    {"study": _STUDY, "base": {"type": "integer"},
     "reworks": {"type": "array", "items": {"type": "object", "properties": {
         "region": {"type": "string"}, "build": {"type": "integer"}, "tool": {"type": "string", "enum": _TOOLS},
         "where": _WHERE, "args": {"type": "object"}}, "required": ["tool", "where"]}},
     "in_order": {"type": "boolean"}, "element_mm": {"type": "number"}, "why": {"type": "string"}},
    ["base", "reworks"]))
def join_reworks(session, args: dict[str, Any]) -> dict[str, Any]:
    def go() -> dict[str, Any]:
        sid = str(session.session_id)
        study = LEAD.current_study(sid, args.get("study") or None, kind=None if args.get("study") else "region_swarm")
        if study.get("kind") != "region_swarm":
            raise LEAD.Refused("join_reworks belongs to a region swarm: plan one with plan_region_swarm")
        base = _base(sid, args.get("base"))
        reworks = [dict(r) for r in args.get("reworks") or [] if isinstance(r, dict)]
        if not reworks:
            raise LEAD.Refused("give the reworks to join")
        for i, r in enumerate(reworks):
            if not r.get("tool") or not r.get("where"):
                raise LEAD.Refused(f"{RS.label(r, i)} needs its tool and where, as its trial used them")
        margin, source, pairs = _check(sid, reworks, base, args.get("element_mm"))
        clashes = _said(pairs, reworks)
        if clashes and not args.get("in_order"):
            return {"refused": "these areas overlap, share elements or lie within one element of each other, so "
                               "they cannot go into one joining build. Merge each pair into one rework, or call "
                               "again with in_order: true to join them in separate builds one after another.",
                    "overlaps": clashes, "margin_mm": round(margin, 4), "margin_from": source}
        passes = RS.join_passes(reworks, pairs)
        n = int(base["number"])
        first = [reworks[i] for i in passes[0]]
        brief = {"commands": [RS.command(r, n) for r in first], "mode": "fix",
                 "report": list(study.get("card_numbers") or []), "parent": n, "rework_of": n,
                 "note": ("Joining build: apply these reworks one after another on #" + str(n) + " ("
                          + ", ".join(RS.label(r, i) for i, r in zip(passes[0], first, strict=True))
                          + "), each kept only when the check finds no new error, then look at the whole mesh "
                          "and fix any bad spot still left where it is (every build looks and fixes). Change "
                          "nothing else.")}
        why = str(args.get("why") or ("Joining " + ", ".join(RS.label(r, i) for i, r in zip(passes[0], first,
                                                                                              strict=True))
                                      + f" on #{n}"))
        out = LEAD.start_round(session, study, [brief], why)
        out["joined"] = [RS.label(r, i) for i, r in zip(passes[0], first, strict=True)]
        out["margin_mm"] = round(margin, 4)
        out["margin_from"] = source
        if len(passes) > 1:
            out["then"] = [[{**{k: reworks[i][k] for k in ("region", "build", "tool", "where", "args")
                                if reworks[i].get(k) is not None}} for i in p] for p in passes[1:]]
            out["next"] = ("When this joining build is done, call join_reworks again with base = its number and the "
                           "reworks in `then`, one list per build.")
        if clashes:
            out["overlaps"] = clashes
        return out
    return _run(go)


REG.prompt("""THE SWARM INSIDE ONE MESH: several bad regions of one built mesh fixed at the same time.
Find the bad regions first (look_bad_elements, look_views). plan_region_swarm gives each region to its own worker, which
tries fixes there on its own copy of the base build, all at once. The card's Proceed starts
the trials. When they are done, take the rework that worked in each region and join_reworks them on the base:
one build applies them one after another, the safe path. Code first checks that no two areas overlap or lie within one
element of each other; when some do, merge them into one rework, or join them in separate builds (in_order). Never
join overlapping areas in one build. The joined mesh is checked whole, as every build is.""")


__all__ = ["join_reworks", "plan_region_swarm", "trial_briefs", "trials_started"]
