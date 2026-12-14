# Responsibility: NOTE-26, WHAT A TYPED REQUIREMENT COSTS, said at the plan step of an FEA solid: the count the run
#       would plan with every requirement so far (`planned` - the run's own inputs, its AI step's decision and its own
#       planning, no number of its own) against the count as it stood just before this message, kept beside the
#       checklist's reading for the count line that follows the reply.
# Boundaries: runs on the geometry worker after the checklist's reading is kept (application/part_matches.run_reading),
#       never on a request and never before the reply; it stores nothing itself and never fails the reading - what
#       cannot be costed is None.
# Collaborates with: application/part_matches.py (calls it with the reading before this one, keeps the result only
#       for the notes it read, hands the AI step's answer to the run), application/fea_check.py (the stage's sizing,
#       its kept plans, the confirmed answers), application/geometry_check.py (the upload, the unit),
#       cad/part_words.py (the reading as the run takes it), engines/fea_ai.py (the AI step), engines/fea_plan_options.py
#       and engines/fea_driver.py (staging, measuring, the run's planning inputs and planning), engines/meshing_standard
#       (the notes read with the team's standard), agents/intake/plan_talk.py (the plain line) and
#       agents/intake/plan_reply.py (count_owed: the line said after the reply).
"""WHAT A TYPED REQUIREMENT COSTS (NOTE-26).

A cast knuckle, 25 Nov: "finer at the fillets" took a plan of about 1 million elements to 10 million on the 128 GB
machine - a 96-minute run - and nothing said so before the run. Now, once the checklist's reading of the user's words
is kept, the count the run would plan with them is worked out as the run would plan it, and said as its own line
after the reply.

THE NUMBER IS THE RUN'S "Estimated before meshing" (the C5 knuckle, 26 Nov: the chat's last count about 0.4 million,
the run's estimate 857,032). Costed with the run's own steps on the run's own inputs: the notes read with the team's
saved standard (as fea_driver.read_requirements reads them, a size on a picked face with them); the parts reading AS
THE RUN TAKES IT (cad/part_words.as_run: each area with its faces - the check's own reading keeps none, and "finer
in/around the holes" was costed as parts named Feature_n that do not exist, so it changed nothing and had no line);
the AI step's decision (engines/fea_ai.decide on the run's brief - asked here, and its answer handed to the run with
the reading, so the run plans with the same one: fea_driver.plan_step_ai); the count the run aims at
(fea_driver.element_target); the size picked on the stage and the stage's kept plans - through
fea_driver.requirement_inputs and fea_driver.size_choice. When the AI step gives no decision here, the run may still
refine, so the count is said as "at least".

BEFORE IS THE COUNT AS IT STOOD JUST BEFORE THIS MESSAGE: the reading before this one's "after" when its cost landed;
else planned here from what that reading was read with (kept with it: `inputs`); with no reading before, the count
the team's standard alone makes. So the lines chain: after(1) == before(2) == ...

THE ELEMENT COUNT ONLY, NO MINUTES. The time models the product holds (fea_driver.FEA_USUAL_FILL_RATES, the lab's whole
runs) do not cover the queue, the machine starting, the quality passes the ladder repeats or the reviewer, and the
knuckle's "3 minutes" took 8.5. A number that far off is worse than none, so none is said.

NEVER BEFORE THE REPLY (the knuckle's replies took 47, 31 and 24 s while the cost was planned inside the reading): the
reading is kept first and answered; the cost lands after it and its line follows as its own message. A cost of notes
that changed meanwhile is never kept, so never said. Measured 26 Nov on a part of the knuckle's shape (11 holes in 4
sizes, about 0.24 million elements, WSL laptop, the model faked): 1.4-2.7 s a costing; the model's own answer for the
AI step comes on top of that.
"""
from __future__ import annotations

import logging
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

RULE = "NOTE-26"
#: the change is said when the element count moves by more than this share of the plan before (or the plan needs a
#: bigger machine): a quarter - smaller moves are inside what the estimate itself can be off by
WORTH_SAYING = 0.25
#: the count's bound as the run's target takes it (engines/fea_driver.element_target's modes)
_MODES = {"ceiling": "at_most", "floor": "at_least", "target": "about"}
#: a reading with nothing to cost keeps this, so the reading after it knows the plan before it was the standard's alone
NOTHING = "nothing"


def worth_saying(cost: Mapping | None) -> bool:
    """Whether a cost is worth telling the user: the element count moves by more than WORTH_SAYING, or the plan
    needs a bigger machine. Pure."""
    if not isinstance(cost, Mapping):
        return False
    b = int((cost.get("before") or {}).get("elements") or 0)
    a = int((cost.get("after") or {}).get("elements") or 0)
    if b <= 0 or a <= 0:
        return False
    return abs(a - b) > WORTH_SAYING * b or bool(cost.get("bigger_machine"))


_SIDE_KEYS = ("elements", "standard", "memory_gib", "machine", "where", "cores", "target", "plan")


def _side(r: Mapping) -> dict:
    """What is kept of a costed plan: its elements and where it runs (never its minutes - see the module text)."""
    out = {k: r.get(k) for k in _SIDE_KEYS if k in r}
    out["elements"] = int(r.get("elements") or 0)
    out["standard"] = bool(r.get("standard"))
    return out


def target_of(count_rows) -> dict | None:
    """The element count the checklist's count row states (NOTE-24), as a target, or None."""
    for r in count_rows or ():
        c = (r or {}).get("count") or {}
        n = int(c.get("value") or 0)
        if n:
            return {"elements": n, "mode": _MODES.get(str(c.get("what")), "about"), "quote": "", "source": "notes"}
    return None


def inputs(section: Mapping | None, asked: Mapping | None, user_notes) -> dict:
    """What one reading costs with, kept with it (part_matches.run_reading) so the reading after it can plan "before"
    from it even when its own costing has not landed: the parts reading, the notes read with the standard, the notes."""
    return {"section": dict(section) if isinstance(section, Mapping) else None,
            "asked": dict(asked) if isinstance(asked, Mapping) else None,
            "user_notes": [dict(n) for n in user_notes or [] if isinstance(n, Mapping)]}


def before_of(previous: Mapping | None) -> tuple[str, Any]:
    """Where "before" comes from, given the reading before this one: ("chained", its after) when its costing landed;
    ("planned", its inputs) when it did not, or had nothing to cost - planned here from what it was read with;
    ("base", None) when there was none (the plan the team's standard alone makes); a reading kept without its inputs is
    planned from its parts reading with the standard alone. Never "not known": the first count line always has its
    "before". Pure."""
    if not isinstance(previous, Mapping) or previous.get("status") != "done":
        return "base", None
    cost = previous.get("cost")
    if isinstance(cost, Mapping) and int((cost.get("after") or {}).get("elements") or 0) > 0:
        return "chained", dict(cost["after"])
    if isinstance(previous.get("fea_inputs"), Mapping):
        return "planned", dict(previous["fea_inputs"])
    if isinstance(cost, Mapping) and cost.get("status") == NOTHING:
        return "base", None
    # a reading kept without what it was read with (made before every FEA reading kept it, or its notes could not be
    # read): planned from its parts reading with the team's standard alone - the C5 knuckle, 27 Nov: this answered
    # "not known", so the first requirement's count line had no "before" and was never said
    return "planned", inputs(previous.get("section"), None, [])


def nothing_typed(before: tuple[str, Any]) -> bool:
    """Whether the plan before this message (before_of's answer) is the plan with nothing typed: no reading before, or
    one whose words set nothing to cost (`wanted`: no size, no area, no count, no requirement the notes' reading
    holds). Pure."""
    how, got = before
    if how == "base":
        return True
    if how != "planned" or not isinstance(got, Mapping):
        return False
    return not wanted(got.get("section"), _counts(got.get("user_notes")), got.get("asked"))


def _ai(record: dict, diag_m: float, asked: Mapping | None, ai_state: Mapping, *, job_id: str) -> tuple[dict, str]:
    """THE RUN'S AI STEP, asked now (engines/fea_ai.decide, AI-fea-1..9: its refinements, what it sets aside, the count
    it reads from the words) on the brief the run builds - (its section, its answer as given: handed to the run with
    the reading, so the run plans with this same decision). The rules' own plan when it is off or gives none."""
    import asyncio

    from meshpipeline.engines import fea_ai as FA
    from meshpipeline.engines import fea_driver as FD
    from meshpipeline.engines import fea_plan as P

    told: dict = {}
    ai = asyncio.run(FA.decide(record, FA.with_rules_asks(dict(ai_state), asked), P.zones(record), diag_m=diag_m,
                               limit=FD.element_limit(record)[0], job_id=job_id, told=told))
    return ai, (str(told.get("args") or "") if ai.get("status") == "used" else "")


def planned(record: dict, surface, diag_m: float, *, section: Mapping | None, asked: Mapping | None, user_notes,
            ai_state: Mapping, state: Mapping, kept: dict | None, key: str, job_id: str = "",
            offers_unit_mm: float | None = None) -> dict:
    """THE COUNT THE RUN WOULD PLAN for one set of requirements - the run's own steps with the run's own inputs, and
    nothing else: the reading as the run takes it (cad/part_words.as_run: each area with its faces), the notes read
    with the team's standard (`asked`), the AI step's decision on the run's brief (`_ai`), the count the run aims at
    (fea_driver.element_target, with that decision), and the run's own first planning (fea_plan_options
    .requirements_plan: fea_driver.requirement_inputs + size_choice). The number is the one the run's report prints as
    "Estimated before meshing" (engines/fea_plan: its plan's estimate). Returns {"side": the costed row, "ai_args",
    "ai_used"}."""
    from meshpipeline.cad import part_words as PW
    from meshpipeline.engines import fea_driver as FD
    from meshpipeline.engines import fea_plan_options as PO
    from meshpipeline.engines import mesh_requirements as MR

    asked = dict(asked) if isinstance(asked, Mapping) else MR.section("none")
    used = (PW.as_run(section, record, surface)
            if isinstance(section, Mapping) and section.get("status") == "used" else None)
    st = {**dict(ai_state), "user_notes": [dict(n) for n in user_notes or [] if isinstance(n, Mapping)]}
    ai, args = _ai(record, diag_m, asked, st, job_id=job_id)
    # NOTE-36: the run's state carries the notes (with their picks): the cost plans with them as the run does
    rec, plan, _finer = PO.requirements_plan(record, surface, diag_m, asked=asked, part_sizes=used, ai=ai,
                                             target=FD.element_target(st, ai, asked),
                                             state={**dict(state), "user_notes": st["user_notes"]}, kept=kept, key=key)
    row = PO._costed(rec, plan, "plan")
    side = _side(row)
    said = target_said(plan)
    if said:
        side["target"] = said
    side["plan"] = plan_facts(plan, asked)
    zones = zones_kept(plan)
    if offers_unit_mm and zones.get("zones"):
        # PLAN-fea-46: THE OFFERS OF THIS PLAN - each group planned once more with its ask added to these very
        # requirements (the run's own steps, as above), so "with" and "without" are of the plan the run will mesh: a
        # size typed for the whole part first, an offer that no longer saves enough under it is not made
        from meshpipeline.engines import fea_feature_offers as FO
        tgt = FD.element_target(st, ai, asked)

        def replan(ask: str, faces: list, size_mm: float) -> dict | None:
            more = FO.with_ask(used, ask, faces, size_mm, surface)
            return PO.requirements_plan(record, surface, diag_m, asked=asked, part_sizes=more, ai=ai, target=tgt,
                                        state={**dict(state), "user_notes": st["user_notes"]}, kept=kept, key=key)[1]
        zones["offers"] = FO.offers(rec, surface, diag_m, plan, unit_mm=float(offers_unit_mm), ai=ai, replan=replan)
    return {"side": side, "row": row, "ai_args": args, "ai_used": ai.get("status") == "used",
            "zones": zones, "offers_planned": bool(offers_unit_mm)}


# CHAT-F4: the plan the run would make with the user's notes, kept beside the check for the plan step's lookups
# (application/mesh_lookup.NOTES_PLAN_FILE)
#: at most this many zones are kept (the finest first)
NOTES_PLAN_ZONES = 800
_ZONE_KEYS = ("id", "kind", "size_m", "thickness_m", "radius_m", "at_m", "rule", "valid_held", "part",
              # PLAN-fea-45: a zone the user's typed size holds coarser keeps its marks (said as held at the plan step)
              "rule_size_m", "crossed", "user", "count_wins", "wall_elements")


def zones_kept(plan: Mapping) -> dict:
    """CHAT-F4: the plan's zones (its sizes face by face, as the run would set them with the user's notes) and its base
    and whole-part size, compact. Pure."""
    zs = sorted((z for z in plan.get("zones") or () if isinstance(z, Mapping) and float(z.get("size_m") or 0) > 0),
                key=lambda z: float(z["size_m"]))[:NOTES_PLAN_ZONES]
    whole = next((v for v in (plan.get("user_sizes") or {}).values() if isinstance(v, Mapping) and v.get("whole")),
                 None)
    return {"base_size_m": plan.get("base_size_m"),
            "zones": [{**{k: z[k] for k in _ZONE_KEYS if z.get(k) not in (None, "", [], {})},
                       "faces": [str(f) for f in (z.get("faces") or ())][:60]} for z in zs],
            **({"whole_mm": [round(float(whole["min_m"]) * 1e3, 4), round(float(whole["max_m"]) * 1e3, 4)]}
               if whole and whole.get("min_m") is not None and whole.get("max_m") is not None else {})}


def keep_notes_plan(session_id: str, zones: Mapping | None) -> None:
    """CHAT-F4: keep the plan with the notes beside the check (application/mesh_lookup.kept_plan reads it while the
    reading it was costed for is the latest). Never raises."""
    if not session_id or not isinstance(zones, Mapping) or not zones.get("zones"):
        return
    try:
        from meshpipeline.application.geometry_check import _store_json, check_object_key
        from meshpipeline.application.mesh_lookup import NOTES_PLAN_FILE
        _store_json(check_object_key(session_id, NOTES_PLAN_FILE), {"rule": "CHAT-F4", "at": time.time(), **zones})
    except Exception as exc:  # noqa: BLE001 - the lookups read the check's own plan
        logger.info("plan cost: the plan with the notes was not kept (%s) - session=%s", type(exc).__name__,
                    session_id)


#: NOTE-xx: the element as the plan hands it to the mesher, in plain words
_ELEMENT_WORDS = {1: "4-node (linear) tetrahedra", 2: "10-node (quadratic) tetrahedra"}


def plan_facts(plan: Mapping, asked: Mapping | None = None) -> dict:
    """NOTE-xx: THE PLAN AS IT WOULD BE HANDED TO THE MESHER, in plain fields - what the plan step's count line says
    and the plan card shows before Proceed: {"elements" (planned), "element" (words, from the plan's own order),
    "base_mm", "finest_mm", "finest_where", "edges_mm" (the size set at the edges, when asked), "from_you" (which of
    these the user's words set: "count", "sizes", "edges", "element" - the rest are our defaults), "not_applied"
    (the user's words no setting of ours matches, quoted: said before Proceed, never "kept in mind"), "thin_walls_held"
    and "thin_walls" (PLAN-fea-45: the walls a size typed holds under 2 through, and the warning)}. Pure."""
    from meshpipeline.engines import fea_plan as P

    zs = [z for z in plan.get("zones") or [] if float(z.get("size_m") or 0.0) > 0.0]
    base = setting = float(plan.get("base_size_m") or 0.0)
    for v in (plan.get("user_sizes") or {}).values():
        # FEAREQ-new2: a size typed for the whole part is set finer so the elements BUILD at it - the card shows the
        # size typed (the middle of its band), never the setting under it
        if v.get("whole") and v.get("set_m") and base and abs(base - float(v["set_m"])) <= 1e-6 * base:
            base = (float(v["min_m"]) + float(v["max_m"])) / 2.0
    own = [z for z in zs if z.get("kind") != "edge"]          # the edges asked finer are said on their own
    finest = min(own, key=lambda z: float(z["size_m"])) if own else None
    order = int((plan.get("element") or {}).get("order") or 2)
    edges = [float(z["size_m"]) for z in zs if z.get("kind") == "edge"]
    t = plan.get("target") or {}
    rows = (list((asked.get("requirements") or {}).get("rows") or [])
            if isinstance(asked, Mapping) and asked.get("status") == "used" else [])
    kind_asked = next((str(r["field"]) for r in rows if str(r.get("field") or "") in ("linear", "quadratic")
                       and r.get("from", "notes") == "notes"), "")
    from_you = [k for k, on in (("count", bool(t.get("asked"))),
                                ("sizes", any(not P.relative(v) for v in (plan.get("user_sizes") or {}).values())),
                                ("edges", bool(edges)),
                                ("element", bool(kind_asked) and {"linear": 1, "quadratic": 2}[kind_asked] == order))
                if on]
    out: dict[str, Any] = {"elements": int((plan.get("estimate") or {}).get("elements") or 0),
                           "element": _ELEMENT_WORDS.get(order, f"order-{order} tetrahedra"),
                           "base_mm": float(f"{base * 1e3:.3g}") if base else None,
                           "from_you": from_you}
    if finest is not None and float(finest["size_m"]) < setting * (1 - 1e-6):
        out["finest_mm"] = float(f"{float(finest['size_m']) * 1e3:.3g}")
        out["finest_where"] = P.KIND_WORDS.get(str(finest.get("kind")), str(finest.get("kind") or ""))
    if kind_asked and "element" not in from_you:
        # the user asked for another element than the plan holds: said before Proceed, never "applied"
        out["element_asked"] = kind_asked
    if edges:
        out["edges_mm"] = [float(f"{min(edges) * 1e3:.3g}"), float(f"{max(edges) * 1e3:.3g}")]
    if isinstance(asked, Mapping) and asked.get("status") == "used":
        out["not_applied"] = [str(q) for q in asked.get("not_applied") or [] if str(q or "").strip()]
    held = P.held_walls(zs)
    if held:
        # PLAN-fea-45: the walls the size typed holds under 2 through - said on the card and to the chat before the
        # run, as a warning with the way back ("2 elements through the thin walls")
        out["thin_walls_held"] = held
        out["thin_walls"] = P.held_walls_words(held)
        out["thin_walls_card"] = P.held_walls_card(held)          # the card's one short row
    return out


def target_said(plan: Mapping) -> dict | None:
    """NOTE-xx: what the plan made of a typed count, for the count line said after the reply (plan_talk
    .target_cost_line): the count and its bound, whether the plan meets it and, when not, why - the lowest the part
    can go, the most the machine holds, or the sizes that came first (theirs, or their saved settings', with the
    band in mm). None with no count. Pure."""
    from meshpipeline.engines import fea_plan as P
    t = plan.get("target") or {}
    if not t.get("asked"):
        return None
    out: dict[str, Any] = {k: t[k] for k in ("asked", "mode", "low", "high", "hit", "lowest", "machine", "sizes_first",
                                             "from_settings", "count_sets_how_fine") if t.get(k) not in (None, "")}
    if t.get("sizes_first"):
        fixed = [v for v in (plan.get("user_sizes") or {}).values() if not P.relative(v) and "min_m" in v]
        if fixed:
            v = fixed[0]
            out["sizes_mm"] = [float(f"{float(v['min_m']) * 1e3:.3g}"), float(f"{float(v['max_m']) * 1e3:.3g}")]
            if v.get("asked"):
                out["sizes_words"] = str(v["asked"])     # sized by edge lengths: said as asked (PLAN-fea-33)
    return out


def costed(record: dict, surface, diag_m: float, *, before: tuple[str, Any], section: Mapping | None,
           asked: Mapping | None, user_notes, base_asked: Mapping | None, ai_state: Mapping, state: Mapping,
           kept: dict | None = None, key: str = "", job_id: str = "", offers_unit_mm: float | None = None) -> dict:
    """The cost kept with the reading: {"rule", "before" (None when not known), "after", "factor", "bigger_machine",
    "ai_args" (the AI step's answer, for the run), "floor" (the AI step gave no decision now: the run may still
    refine, so the count is said as "at least"), "seconds"}. `before`: before_of's answer. Raises what the planner
    raises."""
    from meshpipeline.engines import mesh_requirements as MR
    from meshpipeline.engines.fea_ai import FEA_AI

    t0 = time.time()
    common: dict[str, Any] = {"ai_state": ai_state, "state": state, "kept": kept, "key": key, "job_id": job_id}
    after = planned(record, surface, diag_m, section=section, asked=asked, user_notes=user_notes,
                    offers_unit_mm=offers_unit_mm, **common)
    how, got = before
    b: dict | None = None
    if how == "chained":
        b = dict(got)
    elif how == "planned":
        prior = got.get("asked") if isinstance(got.get("asked"), Mapping) else base_asked
        b = planned(record, surface, diag_m, section=got.get("section"), asked=prior,
                    user_notes=got.get("user_notes"), **common)["side"]
    base: dict | None = None
    if how == "base":
        # PLAN-fea-46: the card's count is kept from this plan (keep_stand) - its offers with it, so the stage never
        # offers against a plan the run will not mesh
        base = planned(record, surface, diag_m, section=None,
                       asked=base_asked if base_asked is not None else MR.section("none"), user_notes=[],
                       offers_unit_mm=offers_unit_mm, **common)
        b = base["side"]
    a = after["side"]
    factor = a["elements"] / b["elements"] if b and b.get("elements") else None
    bigger = bool(b) and (float(a.get("memory_gib") or 0.0) > float((b or {}).get("memory_gib") or 0.0)
                          or (bool((b or {}).get("standard")) and not a.get("standard")))
    return {"rule": RULE, "before": b, "after": a, "factor": round(factor, 2) if factor else None,
            "bigger_machine": bool(bigger), "ai_args": after["ai_args"],
            "floor": bool(FEA_AI) and not after["ai_used"], "seconds": round(time.time() - t0, 2),
            **({"base": base} if base is not None else {}),
            **({"_notes_plan": after["zones"]} if after.get("zones") else {})}


#: NOTE-xx: a shell's elements in the plan step's words (engines/shell_writers: linear plates, a few triangles)
SHELL_ELEMENT_WORDS = "4-node quads, a few 3-node triangles"


def shell_planned(session_id: str, requirements: Mapping | None = None, target: Mapping | None = None) -> dict | None:
    """NOTE-xx: THE SHELL PLAN'S COUNT, by the one function the shell mesh plans with and the part check's card
    shows (engines/gmsh/shell_adapter.planned_elements on the inputs the check kept, application/shell_check
    .plan_inputs_of) - so the check card, the plan card and the plan step can never say three numbers. {"elements",
    "size_mm" (a size typed for the whole part), "user_size"} or None: the inputs are not kept, or this build has no
    such function (said as no count, never the solid's). Never raises."""
    try:
        from meshpipeline.application import shell_check as SC
        from meshpipeline.engines.gmsh import shell_adapter as SA
        inputs_of, count = getattr(SC, "plan_inputs_of", None), getattr(SA, "planned_elements", None)
        inputs = inputs_of(session_id) if callable(inputs_of) and callable(count) else None
        got = count(inputs, requirements=dict(requirements) if requirements else None,
                    target=dict(target) if target else None) if inputs and callable(count) else None
        return dict(got) if isinstance(got, Mapping) and int(got.get("elements") or 0) > 0 else None
    except Exception as exc:  # noqa: BLE001 - no shell count said
        logger.warning("plan cost: no shell count (%s) - session=%s", type(exc).__name__, session_id)
        return None


def shell_facts(planned: Mapping | None, asked: Mapping | None = None) -> dict:
    """The plan facts (plan_facts' fields) of a shell plan: its count, its plates, the size typed for the whole part
    and whether the user's words set it; the phrases no setting matches. Pure."""
    out: dict[str, Any] = {"shell": True, "element": SHELL_ELEMENT_WORDS}
    if planned:
        out["elements"] = int(planned.get("elements") or 0)
        if planned.get("size_mm"):
            out["base_mm"] = float(f"{float(planned['size_mm']):.3g}")
        out["from_you"] = (["sizes"] if planned.get("size_mm") else ["count"]) if planned.get("user_size") else []
    if isinstance(asked, Mapping) and asked.get("status") == "used":
        out["not_applied"] = [str(q) for q in asked.get("not_applied") or [] if str(q or "").strip()]
    return out


def shell_side(got: dict, session_id: str, *, asked: Mapping | None, user_notes) -> dict:
    """NOTE-xx: the cost of a shell run's reading - the shell plan's count with nothing typed (`before`) against its
    count with what the user typed, sizes and a count (`after`) - never the solid planner's (a shell bracket: 548
    elements at the default size, 2,114 at 3 mm; the plan step said 132,103). With no shell count held, no count is
    said - only what cannot be held. Never raises."""
    from meshpipeline.engines import mesh_requirements as MR
    target = None
    try:
        from meshpipeline.engines import fea_driver as FD
        target = FD.element_target({"user_notes": list(user_notes or [])}, {}, dict(asked) if asked else None)
    except Exception:  # noqa: BLE001 - no count read: the sizes alone
        target = None
    target = target if isinstance(target, Mapping) and target.get("elements") else None
    req = MR.requirements_of(dict(asked)) if isinstance(asked, Mapping) else None
    before, after = shell_planned(session_id), shell_planned(session_id, req, target)
    n0, n1 = int((before or {}).get("elements") or 0), int((after or {}).get("elements") or 0)
    return {**{k: v for k, v in got.items() if k not in ("before", "after", "factor", "bigger_machine", "floor")},
            "before": {"elements": n0} if n0 else None, "after": {"elements": n1, "plan": shell_facts(after, asked)},
            "factor": round(n1 / n0, 2) if n0 and n1 else None, "bigger_machine": False, "floor": False}


#: NOTE-57: a model that shells some bodies and keeps others solid is costed as the run builds that mix
RULE_MIX = "NOTE-57"
#: NOTE-57: a mix's elements in the plan step's words (engines/body_treatment: plates on the shells, tetrahedra on the
#: solids, quadratic as the solid path makes them)
MIX_ELEMENT_WORDS = f"{SHELL_ELEMENT_WORDS} on the shell parts; 10-node (quadratic) tetrahedra on the solid parts"


def mix_of(session_id: str) -> dict[str, list[str]] | None:
    """NOTE-57: the bodies' treatments (engines/body_treatment.plan: {"shell", "solid", "out"}) when the model spec
    the run obeys shells some bodies and keeps at least one solid ("I want this to be solid, everything else a shell":
    the card says "Shell: 5 parts; solid: Block"); None otherwise. Never raises."""
    try:
        from meshpipeline.application import model_spec as AMS
        from meshpipeline.contracts import model_spec as MSC
        from meshpipeline.engines import body_treatment as BT

        spec = AMS.for_run(session_id)
        if MSC.mesh_as(spec) != "shell":
            return None
        ids = AMS.body_ids(session_id)
        p = BT.plan(spec, ids) if len(ids) > 1 else None
        return p if p and p["shell"] and p["solid"] else None
    except Exception as exc:  # noqa: BLE001 - not known: costed as before
        logger.info("plan cost: the bodies' treatments not read (%s) - session=%s", type(exc).__name__, session_id)
        return None


def mix_counts(cad: Path, mm_per_unit: float, mix: Mapping, work: Path, *, requirements: Mapping | None = None,
               target: Mapping | None = None) -> dict:
    """NOTE-57: THE COUNT OF A MIX BY THE RUN'S OWN STEPS (engines/body_treatment.run), with nothing typed ("before")
    and with what the user typed ("after"): the shell bodies mid-surfaced (cad/midsurface.extract_file) and counted
    by the shell plan's own function (shell_adapter.plan_inputs + planned_elements), the solid bodies staged and
    planned by the solid path the run meshes them with (engines/mixed_run.stage_region + region_plan). Each side:
    {"shell", "solid", "elements", "shell_size_mm", "solid_plan"}. Bodies left out count nothing. Raises what those
    steps raise."""
    import copy

    from meshpipeline.cad import midsurface as ms
    from meshpipeline.engines import body_treatment as BT
    from meshpipeline.engines import mixed_run as MXR
    from meshpipeline.engines.gmsh import shell_adapter as SA

    solids = BT.solids_of(cad, mm_per_unit)
    ids = [f"Part_{k + 1}" for k in range(len(solids))]

    def shapes(which: str) -> list:
        return [solids[ids.index(str(i))] for i in mix.get(which) or () if str(i) in ids]

    sides: dict[str, dict] = {"before": {"shell": 0, "solid": 0}, "after": {"shell": 0, "solid": 0}}
    asks = {"before": (None, None), "after": (requirements, target)}
    shell = shapes("shell")
    if shell:
        out = work / "shell"
        out.mkdir(parents=True, exist_ok=True)
        record = ms.extract_file(BT._write(shell, work / "shell_bodies.brep"), out, mm_per_unit=mm_per_unit)
        inputs = (SA.plan_inputs(out / ms.SURFACE_FILE, record, mm_per_unit=mm_per_unit)
                  if record.get("surface_faces") else None)
        for side, (req, tgt) in asks.items():
            got = SA.planned_elements(inputs, requirements=dict(req) if req else None,
                                      target=dict(tgt) if tgt else None) if inputs else None
            sides[side]["shell"] = int((got or {}).get("elements") or 0)
            sides[side]["shell_size_mm"] = (got or {}).get("size_mm")
    solid = shapes("solid")
    if solid:
        rec, surface, diag_m = MXR.stage_region(ms._compound(BT._scaled(solid, mm_per_unit)), work / "solid")
        for side, (req, _tgt) in asks.items():
            plan = MXR.region_plan(copy.deepcopy(rec), surface, diag_m, dict(req) if req else None)
            sides[side]["solid"] = int((plan.get("estimate") or {}).get("elements") or 0)
            sides[side]["solid_plan"] = plan
    for s in sides.values():
        s["elements"] = int(s["shell"]) + int(s["solid"])
    return sides


def _upload_cad(stored: Mapping, work: Path) -> tuple[Path, float]:
    """The upload as a CAD file and its millimetres per unit, as the run reads it (the check's unit)."""
    from meshpipeline.application.geometry_check import _fetch
    from meshpipeline.cad.ingest import canonicalise
    from meshpipeline.contracts.geometry_source import GeometrySourceRef
    from meshpipeline.contracts.intake_formats import GeometryKind

    ref = GeometrySourceRef.from_payload(stored["source"])
    canonical = canonicalise(_fetch(ref, work), work, stem="geometry", ecxml_form="placed")
    if canonical.kind is not GeometryKind.cad:
        raise ValueError("not a CAD solid")
    return canonical.path, 1000.0 * float((stored.get("facts") or {}).get("scale_to_m") or 0.001)


def mix_side(session_id: str, mix: Mapping, *, asked: Mapping | None, user_notes) -> dict | None:
    """NOTE-57: the cost of a reading on a model that shells some bodies and keeps others solid - the mix with
    nothing typed (`before`, as shell_side's) against the mix with what the user typed (`after`), each the count of
    what the run builds (mix_counts) - never the all-solid plan (panels.step, dev 11 Dec: 5 sheets as shells and the
    Block solid were still said as "at least 8.3 million elements, about 65 minutes, refinement down to about 1 mm
    at the thin walls"). None when it cannot be counted. Never raises."""
    from meshpipeline.engines import mesh_requirements as MR

    t0 = time.time()
    try:
        from meshpipeline.application.geometry_check import read_check
        stored = read_check(session_id) or {}
        target = None
        try:
            from meshpipeline.engines import fea_driver as FD
            target = FD.element_target({"user_notes": list(user_notes or [])}, {}, dict(asked) if asked else None)
        except Exception:  # noqa: BLE001 - no count read: the sizes alone
            target = None
        target = target if isinstance(target, Mapping) and target.get("elements") else None
        req = MR.requirements_of(dict(asked)) if isinstance(asked, Mapping) else None
        with tempfile.TemporaryDirectory(prefix="plan_cost_mix_") as tmp:
            cad, mm = _upload_cad(stored, Path(tmp))
            sides = mix_counts(cad, mm, mix, Path(tmp) / "mix", requirements=req, target=target)
        b, a = sides["before"], sides["after"]
        if not a["elements"]:
            return None
        plan: dict[str, Any] = {"mix": True, "elements": a["elements"], "shell_elements": a["shell"],
                                "solid_elements": a["solid"], "element": MIX_ELEMENT_WORDS,
                                "from_you": ["sizes"] if req or target else []}
        if a.get("shell_size_mm"):
            plan["base_mm"] = float(f"{float(a['shell_size_mm']):.3g}")
        if isinstance(asked, Mapping) and asked.get("status") == "used":
            plan["not_applied"] = [str(q) for q in asked.get("not_applied") or [] if str(q or "").strip()]
        got = {"rule": RULE_MIX, "before": {"elements": b["elements"]} if b["elements"] else None,
               "after": {"elements": a["elements"], "plan": plan},
               "factor": round(a["elements"] / b["elements"], 2) if b["elements"] else None,
               "bigger_machine": False, "floor": False, "ai_args": "", "seconds": round(time.time() - t0, 2)}
        logger.info("plan cost: mix %d shell + %d solid elements in %.1fs (%s) - session=%s", a["shell"], a["solid"],
                    got["seconds"], RULE_MIX, session_id)
        return got
    except Exception as exc:  # noqa: BLE001 - no cost said; the run plans and tells it
        logger.warning("plan cost: the mix not costed (%s: %s) - session=%s", type(exc).__name__, str(exc)[:200],
                       session_id)
        return None


def stage_sized(session_id: str) -> bool:
    """Whether the stage sized this session's FEA part (PLAN-fea-22) - only then is anything costed. Never raises."""
    try:
        from meshpipeline.application import fea_check as FC
        from meshpipeline.application.geometry_check import read_check
        stored = read_check(session_id) or {}
        got = (stored.get("facts") or {}).get(FC.PLAN_FACT_KEY)
        return bool(stored.get("source")) and isinstance(got, Mapping) and bool(got.get("sized"))
    except Exception:  # noqa: BLE001 - not known: not costed
        return False


def sizing_under_way(session_id: str, now: float | None = None) -> bool:
    """CHAT-N8: whether the stage's sizing of this session's FEA part is still running - its marker on the check
    ("sizing", PLAN-fea-22) and that marker's own clock not past (TIME-11). A reading costed meanwhile is costed again
    once it lands (part_matches.cost_when_sized). Never raises."""
    try:
        from meshpipeline.application import fea_check as FC
        from meshpipeline.application.geometry_check import read_check
        mark = ((read_check(session_id) or {}).get("facts") or {}).get(FC.PLAN_FACT_KEY)
        if not isinstance(mark, Mapping) or not mark.get("sizing"):
            return False
        until = float(mark.get("until") or 0.0)
        return not until or (time.time() if now is None else float(now)) <= until
    except Exception:  # noqa: BLE001 - not known: not under way
        return False


def _notes_asked(asked: Mapping | None) -> bool:
    """Whether the notes' reading (merged with the standard) holds anything the user typed."""
    from meshpipeline.engines import mesh_requirements as MR
    req = MR.requirements_of(dict(asked)) if isinstance(asked, Mapping) else None
    if not req:
        return False
    return any(r.get("from", "notes") == "notes" for r in req.get("rows") or [])


def _counts(user_notes) -> list[dict]:
    """The count the checklist shows (NOTE-24: the newest note that states one) - the run's own (NOTE-xx,
    fea_driver.typed_count)."""
    from meshpipeline.agents.intake import plan_talk as PT
    from meshpipeline.contracts.user_notes import own_notes
    for n in reversed(own_notes(user_notes)):
        rows = PT.count_rows(n, flow=False, note_id=str(n.get("id") or ""))
        if rows:
            return rows
    return []


def wanted(section: Mapping | None, count_rows, asked: Mapping | None = None) -> bool:
    """Whether there is anything to cost: a size or a finer/coarser the parts reading set, a count, or a requirement
    the notes' own reading holds (a size, a growth rate, a size on a picked face)."""
    if count_rows or _notes_asked(asked):
        return True
    return bool(isinstance(section, Mapping) and section.get("status") == "used" and section.get("entries"))


def for_reading(session_id: str, section: Mapping | None, user_notes, *, asked: Mapping | None = None,
                base_asked: Mapping | None = None, previous: Mapping | None = None,
                ai_state: Mapping | None = None) -> dict | None:
    """THE WORKER'S STEP, after the reading is kept (the reply never waits for it): the cost of this reading for the
    session's FEA part - every requirement so far against the plan as it stood before this message (`previous`: the
    reading before this one, see before_of) - or {"status": NOTHING} (nothing to cost), or None (not an FEA part the
    stage sized, or it could not be costed). `asked`, `base_asked`: the notes read with the team's standard, and the
    standard alone (meshing_standard.decide_and_base, then fea_driver.requirements_section). `ai_state`: what the
    run's AI step is shown besides the notes (the request, the owner, the standard). Never raises."""
    try:
        mix = mix_of(session_id)
        if mix is not None:
            # NOTE-57: some bodies shells, the others solid - costed as that mix is built, never as all solid (the
            # treatments themselves change the count, so it is costed with nothing typed too)
            return mix_side(session_id, mix, asked=asked, user_notes=user_notes)
        if not wanted(section, _counts(user_notes), asked):
            return {"rule": RULE, "status": NOTHING}
        if not stage_sized(session_id):
            return None
        from meshpipeline.application import fea_check as FC
        from meshpipeline.application.geometry_check import read_check
        stored = read_check(session_id) or {}
        before = before_of(previous)
        standard = (ai_state or {}).get("meshing_standard")
        if nothing_typed(before):
            # THE STAGE CARD'S COUNT (stand): what the card shows for "go now" is the first line's "from" - one number.
            # Read whenever the plan before this message had nothing typed - no reading before it, or one of words that
            # set nothing (the knuckle, 27 Nov: a reading made before the stage was sized came before the first
            # message, so "before" was planned again - its AI step asked anew, on a request that by then held the
            # typed words - and said "from about 1.1 million" under a card showing 866,295)
            held = stand_for(session_id, stored.get("facts"), standard)
            if held is not None:
                before = ("chained", dict(held["side"]))
        state = {"fea_plan_choice": FC.confirmed_plan_choice(session_id)}
        with tempfile.TemporaryDirectory(prefix="plan_cost_") as tmp:
            record, surface, diag_m, key = _measured(session_id, stored, Path(tmp))
            facts = stored.get("facts") or {}
            got = costed(record, surface, diag_m, before=before, section=section, asked=asked, user_notes=user_notes,
                         base_asked=base_asked, ai_state=dict(ai_state or {}), state=state,
                         kept=FC._kept_plans(session_id), key=key, job_id=f"cost-{session_id}",
                         offers_unit_mm=1000.0 * float(facts.get("scale_to_m") or 0.001))
        try:
            from meshpipeline.application.shell_check import wants_shell
            shell = wants_shell(stored.get("facts"))
        except Exception:  # noqa: BLE001 - not known: said as the solid plan's
            shell = False
        if shell:
            # NOTE-xx: a shell run's mesh is not this solid plan - its count is the shell plan's own (shell_side)
            got = shell_side(got, session_id, asked=asked, user_notes=user_notes)
        notes_plan = got.pop("_notes_plan", None)
        if isinstance(notes_plan, dict) and "offers" in notes_plan:
            # PLAN-fea-46: an offer the notes took was planned into this plan, which offers nothing there: kept
            from meshpipeline.application.fea_check import PLAN_FACT_KEY
            from meshpipeline.application.mesh_lookup import notes_plan_raw
            from meshpipeline.engines import fea_feature_offers as FO
            notes_plan["offers"] = FO.with_taken(notes_plan["offers"], [
                notes_plan_raw(session_id).get("offers"),
                ((stored.get("facts") or {}).get(PLAN_FACT_KEY) or {}).get("offers")], user_notes)
        if not shell:
            keep_notes_plan(session_id, notes_plan)
        base = got.pop("base", None)
        if base is not None:
            # planned here first: the card shows it too from now on (and a run started with nothing typed uses its AI
            # step's decision)
            keep_stand(session_id, stored.get("facts"), standard, base)
        logger.info("plan cost: %s -> %d elements in %.1fs (%s, before %s) - session=%s",
                    (got["before"] or {}).get("elements"), got["after"]["elements"], got["seconds"], RULE, before[0],
                    session_id)
        return got
    except Exception as exc:  # noqa: BLE001 - no cost said; the run plans and tells it
        logger.warning("plan cost: not costed (%s: %s) - session=%s", type(exc).__name__, str(exc)[:200], session_id)
        return None


#: THE PART AS MEASURED, kept on the worker between costings of the same upload (a big part takes tens of seconds to
#: stage and measure; the knuckle's first count line came 74 s after its reply): (session, source, unit, answers) ->
#: (when, record, surface, diag, key); a few parts, for a while
_MEASURED: dict[str, tuple] = {}
MEASURED_KEEP_S = 1800.0
MEASURED_MAX = 4


def _measured(session_id: str, stored: Mapping, work: Path) -> tuple[dict, Any, float, str]:
    """The uploaded part staged and measured as the run stages it (_measure), kept on the worker for the next costing
    of the same upload with the same answers (the record is handed out as a copy: planning never changes the kept
    one)."""
    import copy
    import json

    from meshpipeline.application import fea_check as FC
    k = json.dumps([session_id, stored.get("source"), (stored.get("facts") or {}).get("scale_to_m"),
                    FC.confirmed_connection(session_id), FC.confirmed_gap_joins(session_id)], sort_keys=True,
                   default=str)
    now = time.time()
    for old in [x for x, v in _MEASURED.items() if now - v[0] > MEASURED_KEEP_S]:
        _MEASURED.pop(old, None)
    if k not in _MEASURED:
        while len(_MEASURED) >= MEASURED_MAX:
            _MEASURED.pop(min(_MEASURED, key=lambda x: _MEASURED[x][0]))
        _MEASURED[k] = (now, *_measure(session_id, stored, work))
    _at, record, surface, diag_m, key = _MEASURED[k]
    return copy.deepcopy(record), surface, diag_m, key


def _measure(session_id: str, stored: Mapping, work: Path) -> tuple[dict, Any, float, str]:
    """The uploaded part staged and measured as the run stages it (fea_plan_options.plan_staged: read at the check's
    unit, closed shells as solids, an assembly prepared with the user's answers), and the key the stage's kept plans
    must have been made for (fea_plan_options.plans_key, as fea_driver.drive reads it before anything restages)."""
    from meshpipeline.application import fea_check as FC
    from meshpipeline.application.geometry_check import _fetch
    from meshpipeline.cad.ingest import canonicalise
    from meshpipeline.contracts.geometry_source import GeometrySourceRef
    from meshpipeline.contracts.intake_formats import GeometryKind
    from meshpipeline.engines import fea_driver as FD
    from meshpipeline.engines import fea_plan_options as PO

    ref = GeometrySourceRef.from_payload(stored["source"])
    canonical = canonicalise(_fetch(ref, work), work, stem="geometry", ecxml_form="placed")
    if canonical.kind is not GeometryKind.cad:
        raise ValueError("not a CAD solid")
    ws = work / "staged"
    ws.mkdir()
    PO.stage_file(canonical.path, ws, to_metres=float((stored.get("facts") or {}).get("scale_to_m") or 0.001))
    connection = FD.connection_of({"fea_connection": FC.confirmed_connection(session_id)})
    gap_joins = FC.confirmed_gap_joins(session_id)
    try:
        key = PO.plans_key(ws, connection=connection, gap_joins=gap_joins)
    except Exception:  # noqa: BLE001 - no key: the stage's plans are not reused, as in the run
        key = ""
    FD.solids_from_shells(ws)
    record, surface, diag_m = FD.measure_staged(ws)
    if int(record.get("bodies") or 1) > 1:
        record = FD.prepare_assembly(ws, record, surface, connection=connection,
                                     source_path=str(canonical.path), gap_joins=gap_joins)
    return record, surface, diag_m, key


# #
# THE STAGE CARD'S COUNT: the plan a run started now would make, nothing typed (NOTE-26)
# #
#: where it is kept, beside the stage's kept plans (the run finds it there: fea_driver.plan_step_ai)
from meshpipeline.engines.fea_plan_options import STAND_FILE  # noqa: E402

#: a planning of it asked for and not landed is asked again after this long
STAND_PENDING_S = 900.0


def standard_key(standard: Mapping | None) -> str:
    """Which team standard a count was made with ("" for none: engines/meshing_standard.snapshot_key)."""
    from meshpipeline.engines.meshing_standard import snapshot_key
    return snapshot_key(standard)


def sizing_key(facts: Mapping | None) -> str:
    """Which sizing of the stage a count belongs to (a new check, a new unit: a new sizing); "" when not sized."""
    import hashlib
    import json

    from meshpipeline.application import fea_check as FC
    got = (facts or {}).get(FC.PLAN_FACT_KEY)
    if not isinstance(got, Mapping) or not got.get("sized"):
        return ""
    return hashlib.sha256(json.dumps({k: v for k, v in got.items() if k != "stand"}, sort_keys=True,
                                     default=str).encode()).hexdigest()[:16]


def _stand_key(session_id: str, name: str = STAND_FILE) -> str:
    from meshpipeline.application.geometry_check import check_object_key
    return check_object_key(session_id, name)


def _read_json(key: str) -> dict | None:
    import json

    from meshpipeline.contracts.object_storage import get_object_store
    try:
        got = json.loads(get_object_store().get_bytes(object_key=key))
    except Exception:  # noqa: BLE001 - none kept
        return None
    return got if isinstance(got, dict) else None


def stand_for(session_id: str, facts: Mapping | None, standard: Mapping | None) -> dict | None:
    """The count kept for the card when it was made for this sizing and this team standard, else None. Never
    raises."""
    try:
        got = _read_json(_stand_key(session_id))
        sk = sizing_key(facts)
        if not got or not sk or got.get("sizing") != sk or got.get("standard") != standard_key(standard):
            return None
        return got if isinstance(got.get("side"), Mapping) and int(got["side"].get("elements") or 0) > 0 else None
    except Exception:  # noqa: BLE001 - the card shows the sizing's own count
        return None


def keep_stand(session_id: str, facts: Mapping | None, standard: Mapping | None, base: Mapping) -> None:
    """Keep `planned`'s answer for nothing typed as the card's count. Best effort."""
    from meshpipeline.application.geometry_check import _store_json
    try:
        _store_json(_stand_key(session_id), {"rule": RULE, "sizing": sizing_key(facts),
                                             "standard": standard_key(standard), "side": dict(base["side"]),
                                             "row": {k: v for k, v in dict(base.get("row") or {}).items()
                                                     if not isinstance(v, (dict, list)) or k == "short_kinds"},
                                             "ai_args": str(base.get("ai_args") or ""), "at": time.time(),
                                             # PLAN-fea-46: the offers of this very plan (none found: an empty list)
                                             **({"offers": dict((base.get("zones") or {}).get("offers")
                                                                or {"rule": "PLAN-fea-46", "offers": []})}
                                                if base.get("offers_planned") else {}),
                                             # VIEW-2: its sizes face by face, for the Sizes view (stand_plan)
                                             **({"zones": {k: v for k, v in dict(base["zones"]).items()
                                                           if k != "offers"}}
                                                if isinstance(base.get("zones"), Mapping)
                                                and base["zones"].get("zones") else {})})
    except Exception as exc:  # noqa: BLE001 - the card keeps the sizing's own count
        logger.warning("plan cost: the card's count was not kept (%s) - session=%s", type(exc).__name__, session_id)


def stand_offers(session_id: str, facts: Mapping | None) -> dict | None:
    """PLAN-fea-46: the offers kept with the card's count for this sizing (keep_stand: of the plan a run started with
    nothing typed meshes - the team's standard and the AI step's decision with it), else None (none kept, kept for
    another sizing, or kept before offers were planned with it). Never raises."""
    try:
        got = _read_json(_stand_key(session_id))
        sk = sizing_key(facts)
        if not got or not sk or got.get("sizing") != sk or not isinstance(got.get("offers"), Mapping):
            return None
        return dict(got["offers"])
    except Exception:  # noqa: BLE001 - the check's own
        return None


def stand_plan(session_id: str, facts: Mapping | None) -> dict | None:
    """VIEW-2: the sizes face by face of the plan the card counts (keep_stand: a run started with nothing typed meshes
    it - the team's standard and the AI step's decision with it), as zones_kept gives them; None when none is kept for
    this sizing. The Sizes view paints it, not the check's own sizing (dev 14 Dec, bracket: the legend said up to
    13 mm, the run "Base size 11.2 mm"). Never raises."""
    try:
        got = _read_json(_stand_key(session_id))
        sk = sizing_key(facts)
        if not got or not sk or got.get("sizing") != sk or not isinstance(got.get("zones"), Mapping):
            return None
        return dict(got["zones"]) if got["zones"].get("zones") else None
    except Exception:  # noqa: BLE001 - the check's own
        return None


def stand_wanted(session_id: str, facts: Mapping | None, standard: Mapping | None) -> bool:
    """Whether the card's count for nothing typed should be planned now: the stage sized the part, none is kept for
    this sizing and standard, and none was asked for a moment ago (it is marked asked). Never raises."""
    from meshpipeline.application.geometry_check import _store_json
    try:
        sk = sizing_key(facts)
        if not sk or stand_for(session_id, facts, standard) is not None:
            return False
        mark = _read_json(_stand_key(session_id, "fea_stand_asked.json")) or {}
        want = f"{sk}:{standard_key(standard)}"
        if mark.get("for") == want and time.time() - float(mark.get("at") or 0) < STAND_PENDING_S:
            return False
        _store_json(_stand_key(session_id, "fea_stand_asked.json"), {"for": want, "at": time.time()})
        return True
    except Exception:  # noqa: BLE001 - not asked: the card shows the sizing's own count
        return False


def stand(session_id: str, *, standard: Mapping | None = None, owner_id: str = "", request_txt: str = "") -> dict | None:
    """THE WORKER'S STEP for the card: the count a run started now would plan with nothing typed - `planned` with the
    team's standard alone and the AI step's decision on the run's brief (the same function, the same inputs as the
    first count line's "from" and as the run) - kept (keep_stand) for the card, the first line and the run. None when
    not sized or not planned. Never raises."""
    try:
        from meshpipeline.application import fea_check as FC
        from meshpipeline.application.geometry_check import read_check
        from meshpipeline.engines import fea_driver as FD
        from meshpipeline.engines import meshing_standard as MS
        from meshpipeline.engines.fea_ai import FEA_AI

        stored = read_check(session_id) or {}
        if not stage_sized(session_id) or stand_for(session_id, stored.get("facts"), standard) is not None:
            return None
        import asyncio
        state = {"user_notes": [], "user_id": owner_id, "request_txt": request_txt,
                 **({MS.STATE_KEY: dict(standard)} if isinstance(standard, Mapping) else {})}
        _read, base_read = asyncio.run(MS.decide_and_base(state, route="fea", job_id=f"stand-{session_id}",
                                                          enabled=FEA_AI))
        base_asked = FD.requirements_section(base_read, state)
        ai_state = {k: v for k, v in state.items() if k != "user_notes"}
        with tempfile.TemporaryDirectory(prefix="plan_stand_") as tmp:
            record, surface, diag_m, key = _measured(session_id, stored, Path(tmp))
            got = planned(record, surface, diag_m, section=None, asked=base_asked, user_notes=[], ai_state=ai_state,
                          state={"fea_plan_choice": FC.confirmed_plan_choice(session_id)},
                          kept=FC._kept_plans(session_id), key=key, job_id=f"stand-{session_id}",
                          # PLAN-fea-46: the offers of the plan the card counts (and a run started now meshes)
                          offers_unit_mm=1000.0 * float((stored.get("facts") or {}).get("scale_to_m") or 0.001))
        keep_stand(session_id, stored.get("facts"), standard, got)
        logger.info("plan cost: the card's count %d elements (%s) - session=%s", got["side"]["elements"], RULE,
                    session_id)
        return got
    except Exception as exc:  # noqa: BLE001 - the card shows the sizing's own count
        logger.warning("plan cost: the card's count not planned (%s: %s) - session=%s", type(exc).__name__,
                       str(exc)[:200], session_id)
        return None


__all__ = ["NOTHING", "RULE", "STAND_FILE", "WORTH_SAYING", "before_of", "costed", "for_reading",
           "inputs", "keep_stand", "nothing_typed", "planned", "sizing_key", "sizing_under_way", "stage_sized", "stand", "stand_for",
           "stand_offers", "stand_plan", "stand_wanted", "standard_key", "target_of", "wanted", "worth_saying"]
