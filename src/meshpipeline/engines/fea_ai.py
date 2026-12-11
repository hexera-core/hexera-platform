# Responsibility: The FEA builder's judgement calls, made by the AI and held by the rules: ask the builder model once per part which measured features matter for this analysis and the user's words (per-zone priority, small features kept or set aside, an element budget the user named, a joint suggestion, plain words), and on a failed pass which allowed lever to pull; turn each answer into exact sizes inside the rules' minimums; fall back to the rules' own plan whenever the answer is missing or wrong.
# Boundaries: the model only ever picks from declared choices on ids it was shown - it writes no mesher command and no size. Every size comes from the rules here; every minimum (through-wall, per quarter-turn, the corner cap, the limits) is re-applied after its choices. A model that is off, slow, wrong or down never fails a run: the plan is the rules' own, with a note.
# Collaborates with: engines/fea_driver.py (asks once per part, applies the decision to every plan, asks for a lever after a failed pass), engines/fea_plan.py (the zones and their rules), engines/fea_ladder.py (lever_options), contracts/model_inference (the builder route; contracts/decision_cache keys and replays every round), contracts/decision_record (source ai-lever).
"""AI GOVERNS, RULES GUARANTEE (design section 15, Areen 24 Oct).

The AI is shown the part as measured and the user's words, and answers with ONE `fea_decision`
tool call against a strict schema:

    {"analysis": "static" | "modal" | "buckling", "matters": "...",
     "zones": [{"id": "H3", "priority": "refine" | "standard" | "coarser", "reason": "..."}],
     "features": [{"id": "M2" | "H3", "action": "keep" | "set_aside", "reason": "..."}],
     "joints": [{"pair": "...", "suggest": "bonded" | "contact", "reason": "..."}],
     "target_elements": 0 | n, "target_min": 0 | n, "target_max": 0 | n, "words": ["...", ...]}

The rules turn it into sizes (AI-fea-n, docs/RULES.md):

  AI-fea-1  refine: a hot spot 10 elements per quarter-turn and 4 through the wall beside it; a wall 3
            through; a round 6 per quarter-turn (as a hot spot). Never finer than half the rule's own size. Never
            on a place the user asked "finer" with no number: PLAN-fea-36 sizes it (not applied, said).
  AI-fea-2  coarser: a hot spot keeps only its shape (4 per quarter-turn, 2 through the wall); a sharp
            corner is capped at half its wall. Walls and rounds are at their minimum already.
  AI-fea-3  set aside: a hot spot no larger than 2% of the part is meshed as coarser; a wall never.
            Keep: a micro detail at least a fiftieth of the base size gets a zone its own size.
  AI-fea-4  an element count the user named (a target, a range, a ceiling or a floor) is read here, checked
            (whole, within sane bounds, min <= max); the whole plan is scaled to it (engines/fea_plan
            PLAN-fea-27), both ways, never past the largest machine. No answer: not applied, and said.
  AI-fea-5  THE MINIMUMS HOLD after every choice: 2 through every wall, 4 per quarter-turn of every
            round, the corner cap, valid elements, the element, memory and time limits, the gates.
  AI-fea-6  no answer, a wrong answer or a busy AI: the decision saved for this same question, else the
            rules' own plan, said in one line (and in the why record).
  AI-fea-7  a joint suggestion is shown for the user to confirm, never applied.
  AI-fea-8  after a failed pass the AI may pick one lever from the ones the ladder allows there.
  AI-fea-12 a count through the wall the notes ask for ONE place is set there by the AI's choice (AI-fea-11) and
            then not on the whole mesh; nothing placed: the whole mesh, the nearest, and said.
  AI-fea-11 an edge band (a wall that thins towards an edge) and a thin run are each ONE row the AI decides:
            refine (3 through the wall along the whole of it) or a count through the wall of 2, 3 or 4; the rules
            apply it to every band of that edge. No choice: the rules' 2.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
from collections.abc import Mapping

from meshpipeline.contracts.event_stream import StaleExecutionPublish
from meshpipeline.engines import fea_plan as P
from meshpipeline.settings.env import optional_env

logger = logging.getLogger(__name__)

#: FEA_AI=off: the rules' own plan, no model asked (AI-fea-6).
FEA_AI: bool = (optional_env("FEA_AI", "on") or "on").strip().lower() not in ("off", "false", "0", "no")

STEP = "fea_ai"
TOOL_DECISION = "fea_decision"
TOOL_LEVER = "fea_lever"
#: how long the one decision may take before the rules' own plan goes ahead (AI-fea-6)
TIMEOUT_S = 240.0
#: the most zones shown to the model (the finest first); the rest stay standard
MAX_ZONES = 300
MAX_MICRO = 60

ANALYSES = ("static", "modal", "buckling")
PRIORITIES = ("refine", "standard", "coarser")
ACTIONS = ("keep", "set_aside")
JOINTS = ("bonded", "contact")

#: AI-fea-1
REFINE_PER_QUARTER = 10
REFINE_STRESS_WALL = 4
REFINE_WALL = 3
REFINE_ROUND_PER_QUARTER = 6
REFINE_FLOOR = 0.5
#: AI-fea-1 / PLAN-fea-36: where the run's record names the areas the user asked "finer" with no number
#: (fea_part_sizes.settled) - their sizes are settled by that rule in code, so a refinement of a zone lying on one is
#: not applied (the cast knuckle's fillets, 25 Nov: "User requested finer fillets." took them from 6 to 10 per
#: quarter-turn, and PLAN-fea-36 halved that again)
SETTLED_KEY = "fea_finer_settled"
#: what the model is told of them (only with the user's notes in the brief)
SETTLED_FACT = ("A place the notes ask finer with no number (\"finer at the fillets\") is sized by the rules, not by "
                "you: half the size of the mesh round it, never under what the rules already give it - a zone there "
                "is not refined for that word (such a refine is not applied). Only a number the user types goes finer.")
#: AI-fea-2
COARSER_CORNER_DIVISIONS = 2
#: AI-fea-3
SET_ASIDE_MAX = 0.02
KEEP_MIN = 1.0 / 50.0
#: AI-fea-4: the bounds of an element count anyone means for a whole mesh (a small part's whole mesh can be a few
#: thousand: the textbook groove is 8,700; past MAX_TARGET is no machine's) - outside them, not a count
MIN_TARGET = 1_000
MAX_TARGET = 10_000_000_000

_SPOTS = ("hole", "fillet", "notch")


def _f(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) and x > 0 else None


def _r(v: float) -> float:
    return float(f"{float(v):.6g}")


def _mm(v_m: float) -> float:
    return float(f"{float(v_m) * 1e3:.4g}")


# #
# what the model is shown
# #

SYSTEM = """You are the FEA meshing engineer for ONE solid part. The mesh is quadratic tetrahedra for the user's own solver.
Fixed rules already size every zone: at least 2 elements through every wall; at each hole, fillet or notch 6 elements per
quarter-turn and 3 through the wall beside it; sharp inside corners capped at a quarter of their wall (their stress never
settles); every other round keeps its shape with 4 per quarter-turn; sizes grow by at most 1.3; an element limit.

You make the JUDGEMENT calls only, by calling fea_decision once. You never give sizes; the rules turn your choices into
sizes and keep every minimum, whatever you choose.
- analysis: the analysis the user's words ask for (static stress, modal = vibration, buckling). If they do not say, static.
- matters: one sentence - which measured features matter for THIS analysis and THIS user, and why.
- zones: only zones whose priority should differ from standard, by the id shown.
  refine = the stress or the behaviour there matters to this user (a feature they named, a load path they mentioned, the
  stress raisers that decide a static strength check). coarser = it does not matter for this analysis. In a modal or
  buckling run stiffness and mass decide, not local stress peaks: the 6-per-quarter-turn refinement at holes, fillets
  and notches buys nothing there, so mark those coarser unless the user named them or they sit in a thin wall that sets
  the stiffness. Be selective: refining everything costs elements and time for nothing. Leave a zone out to keep it
  standard. Walls (W, T) and rounds (R, kind round) are already at the minimum the rules allow: coarser or set_aside
  does nothing to them.
- features: small features to set_aside (cosmetic chamfers, engraved text, tiny fillets: hot spots of radius at most 2%
  of the part) or micro details (ids M..) to keep because the user cares about them. Leave out what the rules decide.
- joints: only when the part is an assembly with touching pairs: bonded (welded, glued, press-fit, one piece in effect)
  or contact (parts that can slide or separate: bolted flanges, a pin in a hole, parts that only rest on each other)
  per pair id, as a suggestion the user confirms; the user's own choice on the stage is shown. Otherwise an empty list.
- target_elements, target_min, target_max: ONLY when the user's words ask for a total element COUNT for the mesh
  (elements, cells or tetrahedra in the whole mesh), else 0 for all three. "about 1M elements" -> target_elements
  1000000. A range, "700k-1.5M elements" -> target_min 700000, target_max 1500000, target_elements 1100000 (its middle).
  "at most 300k elements" -> target_max 300000 only; "at least 2M elements" -> target_min 2000000 only. Read any
  way they write it ("1.2mil", "half a million", "2-3M", "one million cells"). A count of NODES: elements are about
  the nodes / 1.5 for this 10-node mesh - convert, and say so in words. NOT a count: lengths and sizes (2.5 m,
  3 mm fillets, "2 mm elements"), bolt and thread sizes (M8), loads (1000 N), pressures and stresses (500 MPa),
  elements per quarter-turn or through a wall. Never invent one.
- words: two to five short plain sentences for the user: what you prioritised and why. No jargon, no ids, no numbers you
  were not given.
Reasons are short and concrete (what the user said, or what the analysis needs)."""

LEVER_SYSTEM = """You are the FEA meshing engineer. A meshing pass failed. Pick the ONE next lever from the options given,
by its id, calling fea_lever once. Each option says what it changes. Prefer the one most likely to give a valid mesh for
the failure described; the first option is the fixed rules' default."""


def decision_tool(with_notes: bool = False, with_bands: bool = False) -> dict:
    """The decision tool; `with_notes` (the user left notes) adds the optional one-line remark on
    what was done with them - only then, so a run without notes asks exactly the question it always
    did and the decision cache keeps answering it. `with_bands` (the part has an edge band or a thin run,
    AI-fea-11) adds a zone's optional count through the wall, only then for the same reason."""
    reason = {"type": "string", "description": "short, concrete"}
    tool = _decision_tool(reason)
    if with_bands:
        tool["function"]["parameters"]["properties"]["zones"]["items"]["properties"]["through_wall"] = {
            "type": "integer", "enum": list(THROUGH),
            "description": "only on a row of kind edge_band or thin_run: the elements through the wall along the "
                           "whole of it. Leave out unless the user's words or the analysis give a reason."}
    if with_notes:
        from meshpipeline.contracts.user_notes import REMARK_DESCRIPTION
        tool["function"]["parameters"]["properties"]["notes_remark"] = {
            "type": "string", "description": REMARK_DESCRIPTION}
    return tool


def _decision_tool(reason: dict) -> dict:
    return {"type": "function", "function": {
        "name": TOOL_DECISION,
        "description": "The judgement calls for this part's FEA mesh. The rules turn them into sizes.",
        "parameters": {
            "type": "object", "additionalProperties": False,
            "required": ["analysis", "matters", "zones", "features", "joints", "target_elements", "target_min",
                         "target_max", "words"],
            "properties": {
                "analysis": {"type": "string", "enum": list(ANALYSES)},
                "matters": {"type": "string"},
                "zones": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False, "required": ["id", "priority", "reason"],
                    "properties": {"id": {"type": "string"}, "priority": {"type": "string", "enum": list(PRIORITIES)},
                                   "reason": reason}}},
                "features": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False, "required": ["id", "action", "reason"],
                    "properties": {"id": {"type": "string"}, "action": {"type": "string", "enum": list(ACTIONS)},
                                   "reason": reason}}},
                "joints": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False, "required": ["pair", "suggest", "reason"],
                    "properties": {"pair": {"type": "string"}, "suggest": {"type": "string", "enum": list(JOINTS)},
                                   "reason": reason}}},
                "target_elements": {"type": "integer"},
                "target_min": {"type": "integer"},
                "target_max": {"type": "integer"},
                "words": {"type": "array", "items": {"type": "string"}},
            }}}}


def lever_tool(ids: list[str]) -> dict:
    return {"type": "function", "function": {
        "name": TOOL_LEVER, "description": "The next lever, from the options given.",
        "parameters": {"type": "object", "additionalProperties": False, "required": ["lever", "reason"],
                       "properties": {"lever": {"type": "string", "enum": list(ids)},
                                      "reason": {"type": "string"}}}}}


#: AI-fea-11: a band is shown as ONE row - a whole edge (kind edge_band) or a whole thin run (kind thin_run), never
#: a row a band or a ball - and the counts through its wall the AI may choose there
BAND_KINDS = ("edge_band", "thin_run")
THROUGH = (2, 3, 4)
MAX_BANDS = 60
BANDS_KEY = "edge_bands_fea"
BANDS_FACT = (
    "Rows of kind edge_band are a wall that thins towards an edge (a blade's leading or trailing edge, a lip, a knife "
    "edge, a rim): the rules size it in bands that run along that edge, between the two faces named, each band "
    "wider and coarser than the one before (wall_mm: the thinnest and thickest wall banded, reach_mm: how far from "
    "the edge the bands hold). Rows of kind thin_run are a wall that thins with no edge along it, banded round its "
    "thinnest line (box_mm: where). One row is the whole edge or run. The rules hold 2 elements through the wall "
    "in every band. You decide each one: priority refine = 3 through the wall along the whole of it; through_wall "
    "(2, 3 or 4) sets that count yourself. Do it where the user's words name that edge or place (\"finer along the "
    "trailing edge\", \"the lip matters\", \"4 elements through the tip\") or the analysis needs the stress there; "
    "leave the row out to keep the rules' 2. A band the notes ask finer is yours to decide, not the rules'. When "
    "the words fit several rows and do not tell them apart, choose for every row that fits. Rows that share a face "
    "name are stretches of ONE edge, or its two sides (along: a stretch of the edge, at_mm and stretch_mm: where "
    "and how long): what the user says of that edge goes for every one of them alike, the thinnest too.")


def band_of(z: Mapping) -> str | None:
    """AI-fea-11: the band a zone is one piece of - a taper's edge (PLAN-fea-42: its id without the band's own
    number) or a thin run (PLAN-fea-43) - else None."""
    if z.get("kind") == "taper":
        return str(z["id"]).rsplit("_", 1)[0]
    if z.get("run"):
        return str(z["run"])
    return None


def band_rows(zone_list: list[dict]) -> list[dict]:
    """AI-fea-11: the bands as the model is shown them, one row an edge or a run, in id order."""
    groups: dict[str, list[Mapping]] = {}
    for z in zone_list:
        g = band_of(z)
        if g:
            groups.setdefault(g, []).append(z)
    rows = []
    for gid in sorted(groups)[:MAX_BANDS]:
        zs = groups[gid]
        taper = zs[0].get("kind") == "taper"
        row: dict = {"id": gid, "kind": BAND_KINDS[0] if taper else BAND_KINDS[1],
                     "faces": [str(f) for f in zs[0].get("faces") or []][:2],
                     "bands": len({float(f"{float(z['size_m']):.6g}") for z in zs}),
                     "rule_size_mm": _mm(min(float(z["size_m"]) for z in zs))}
        t = [float(z["thickness_m"]) for z in zs if z.get("thickness_m")]
        if t:
            row["wall_mm"] = [_mm(min(t)), _mm(max(t))]
        if taper:
            row["reach_mm"] = _mm(max(float(z.get("reach_m") or 0.0) for z in zs))
            w = next((z["within_m"] for z in zs if len(z.get("within_m") or []) == 4), None)
            if w:
                # (a run along a stretch of the edge only: where that stretch is, and how long)
                row["along"] = "a stretch of the edge"
                row["at_mm"] = [_mm(v) for v in w[:3]]
                row["stretch_mm"] = _mm(2.0 * float(w[3]))
        else:
            at = [[float(v) for v in z["at_m"]] for z in zs if len(z.get("at_m") or []) == 3]
            if at:
                row["box_mm"] = [[_mm(min(a[k] for a in at)) for k in range(3)],
                                 [_mm(max(a[k] for a in at)) for k in range(3)]]
        rows.append(row)
    return rows


def _zone_row(z: Mapping, spots: Mapping[str, Mapping]) -> dict:
    row: dict = {"id": z["id"], "kind": z["kind"], "faces": list(z.get("faces") or [])[:6],
                 "rule_size_mm": _mm(z["size_m"])}
    if z.get("thickness_m"):
        row["wall_mm"] = _mm(z["thickness_m"])
    if z.get("radius_m"):
        row["radius_mm"] = _mm(z["radius_m"])
    h = spots.get(str(z.get("spot") or ""))
    if h:
        for k in ("shape", "depth_mm", "length_mm", "angle_deg"):
            if h.get(k) is not None:
                row[k] = h[k] if not isinstance(h[k], float) else float(f"{h[k]:.4g}")
        at = h.get("at_mm")
        if isinstance(at, (list, tuple)) and len(at) == 3:
            row["at_mm"] = [float(f"{float(v):.4g}") for v in at]
    if z.get("at_m"):
        row["at_mm"] = [_mm(v) for v in z["at_m"]]
    return row


#: NOTE-13: where the run hands the AI step the asks the rules apply themselves (with_rules_asks)
RULES_ASKS_KEY = "fea_notes_by_rules"


def rules_asks(sec: Mapping | None) -> list[str]:
    """Every ask of the notes' reading (the section engines/mesh_requirements returns) the rules decide and tell with
    what was built - applied, the nearest, set aside by the checks, or no setting of ours (mesh_requirements.
    decided_asks) - but an element count (the AI reads that, AI-fea-4) and a size in one named place (the parts
    reader's, AI-fea-9)."""
    from meshpipeline.engines.mesh_requirements import decided_asks
    return decided_asks(sec, skip=("cells:", "local"))


def with_rules_asks(state: Mapping, sec: Mapping | None) -> Mapping:
    """The run's state with the asks the rules decide (rules_asks), for the AI's brief; `state` itself when none."""
    asks = rules_asks(sec)
    return {**state, RULES_ASKS_KEY: asks} if asks else state


def brief(record: Mapping, state: Mapping, zone_list: list[dict], *, diag_m: float, limit: int) -> dict:
    """Everything the model is shown, as plain data with a fixed order (the decision cache keys the
    round by it: the same part and the same words give the same message)."""
    base = diag_m / P.MIN_DIVISIONS
    spots = {str(h.get("id")): h for h in record.get("hot_spots") or []}
    # AI-fea-11: a band (an edge's, a thin run's) is one row whatever it holds; every other zone is its own row
    bands = band_rows(zone_list)
    ranked = sorted((z for z in zone_list if band_of(z) is None), key=lambda z: (float(z["size_m"]), str(z["id"])))
    binding = [z for z in ranked if float(z["size_m"]) < base or z["kind"] in ("hole", "fillet", "notch", "corner")]
    shown = binding[:MAX_ZONES]
    micro = list(record.get("micro") or [])[:MAX_MICRO]
    s = state or {}
    out: dict = {
        "user_request": str(s.get("request_txt") or "").strip()[:4000],
        "user_brief_for_review": str(s.get("review_brief_txt") or "").strip()[:2000],
        "mesh_detail_preference": str(s.get("effective_mesh_fidelity") or ""),
        "part": {"diagonal_mm": _mm(diag_m), "base_size_mm": _mm(base), "faces": len(record.get("faces") or {}),
                 "bodies": record.get("bodies"),
                 "thinnest_wall_mm": (record.get("thickness") or {}).get("min_mm"),
                 "hot_spots": len(spots), "element_limit": int(limit)},
        "zones": [_zone_row(z, spots) for z in sorted(shown, key=lambda z: str(z["id"]))] + bands,
        "zones_not_shown": max(0, len(ranked) - len(shown)),
        "micro_details": [{"id": f"M{i}", "kind": m.get("kind"), "size_mm": m.get("size_mm"),
                           "faces": list(m.get("faces") or [])[:4]} for i, m in enumerate(micro, start=1)],
    }
    if bands:
        out[BANDS_KEY] = BANDS_FACT          # (only then: a part with no band is asked what it always was)
    # THE USER'S OWN NOTES, word for word (contracts/user_notes, NOTE-2): guidance for the judgement
    # calls - which zones matter, what to set aside, a budget they named. Only when there are some,
    # so a run without notes is shown exactly what it always was (the decision cache keys on it).
    from meshpipeline.contracts.user_notes import prompt_block
    from meshpipeline.engines.meshing_standard import guidance_notes  # STD-6: the team's design intent first
    notes = prompt_block(guidance_notes(s, route="fea"), consumer="fea_ai")
    if notes:
        out["user_notes"] = notes
        out["user_notes_fea"] = (
            "On this path: a feature they want removed or simplified can be set aside when it "
            "qualifies (it is meshed coarser and kept - the mesh never removes geometry); a region "
            "they care about is a zone to refine; an element count they named is target_elements (a range: target_min and target_max); supports, "
            "loads, load histories and joints between parts are theirs to set in their solver on the "
            "named faces (joints may be suggested). Say in notes_remark what you did with them. " + SETTLED_FACT)
        done = [str(a) for a in s.get(RULES_ASKS_KEY) or [] if str(a).strip()]
        if done:
            # NOTE-13: every ask the rules decide (applied, the nearest, set aside, no setting of ours), so the remark
            # never calls one "guidance", claims one the rules refused, or says it found nothing to do
            from meshpipeline.engines.mesh_requirements import DECIDED_WORDS
            out["notes_decided_by_rules"] = done[:30]
            out["user_notes_fea"] += " " + DECIDED_WORDS.format(key="notes_decided_by_rules")
    # AN ASSEMBLY (PLAN-fea-17, engines/fea_driver.prepare_assembly): its parts and where they meet,
    # for the joint suggestion (AI-fea-7) - the user's own answer on the stage is shown too
    asm = record.get("assembly_plan") or {}
    pairs = [p for p in asm.get("pair_list") or [] if isinstance(p, dict) and p.get("pair")]
    if pairs:
        out["assembly"] = {
            "connection_user_chose": asm.get("connection"),
            "parts": [{"id": p.get("id"), "name": p.get("name")} if isinstance(p, dict) else {"id": str(p)}
                      for p in asm.get("parts") or []],
            "touching_pairs": [{"pair": str(p["pair"]), "kind": p.get("kind"), "parts": list(p.get("parts") or []),
                                "area_mm2": p.get("area_mm2")} for p in pairs][:100]}
    return out


def messages_for(b: Mapping) -> list[dict]:
    return [{"role": "system", "content": SYSTEM},
            {"role": "user", "content": json.dumps(b, sort_keys=True, separators=(",", ":"))}]


# #
# the answer, checked
# #

def _count(raw: Mapping, key: str, notes: list[str]) -> int:
    """One count field of the answer: a whole number within [MIN_TARGET, MAX_TARGET], else 0 (said)."""
    v = raw.get(key)
    if v in (None, 0, "", False):
        return 0
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(float(v)):
        notes.append(f"{key} {v!r} is not a count: ignored")
        return 0
    n = int(round(float(v)))
    if not (MIN_TARGET <= n <= MAX_TARGET):
        notes.append(f"{key} {n} is not an element count anyone means for a mesh: ignored")
        return 0
    return n


def _target(raw: Mapping, notes: list[str]) -> dict:
    """AI-fea-4: the element count the user named, checked: {"target_elements", "target_min", "target_max",
    "target_mode": "about" | "range" | "at_most" | "at_least" | ""}. A range whose min is over its max is
    refused; a target outside its range is replaced by the range's middle. An answer saved before 5 Nov names
    the count budget_elements, read as target_elements."""
    t = _count(raw, "target_elements", notes) or _count(raw, "budget_elements", notes)
    lo, hi = _count(raw, "target_min", notes), _count(raw, "target_max", notes)
    if lo and hi and lo > hi:
        notes.append(f"the range {lo}-{hi} has its minimum over its maximum: ignored")
        lo = hi = 0
    if lo and hi:
        mid = int(round((lo + hi) / 2.0))
        if t and not (lo <= t <= hi):
            notes.append(f"target_elements {t} is outside its own range {lo}-{hi}: the middle {mid} is used")
            t = 0
        return {"target_elements": t or mid, "target_min": lo, "target_max": hi, "target_mode": "range"}
    if hi and not t:
        return {"target_elements": hi, "target_min": 0, "target_max": hi, "target_mode": "at_most"}
    if lo and not t:
        return {"target_elements": lo, "target_min": lo, "target_max": 0, "target_mode": "at_least"}
    return {"target_elements": t, "target_min": 0, "target_max": 0, "target_mode": "about" if t else ""}


def validate(arguments: str, b: Mapping) -> tuple[dict | None, list[str]]:
    """(the decision, what was dropped from it) - None when the answer is not a decision at all.
    Never raises: an answer of any other shape is refused (AI-fea-6)."""
    try:
        return _validate(arguments, b)
    except Exception as exc:  # noqa: BLE001 - a malformed answer is the model's, never the run's
        return None, [f"the answer did not fit the schema ({type(exc).__name__})"]


def _list_of_objects(raw: Mapping, key: str) -> list[dict]:
    v = raw.get(key)
    if v is None:
        return []
    if not isinstance(v, list) or not all(isinstance(x, dict) for x in v):
        raise TypeError(f"{key} is not a list of objects")
    return v


def _validate(arguments: str, b: Mapping) -> tuple[dict | None, list[str]]:
    try:
        raw = json.loads(arguments or "")
    except ValueError:
        return None, ["the answer was not JSON"]
    if not isinstance(raw, dict):
        return None, ["the answer was not an object"]
    notes: list[str] = []
    analysis = str(raw.get("analysis") or "")
    if analysis not in ANALYSES:
        return None, [f"the analysis {analysis!r} is not one of {ANALYSES}"]
    known_zones = {str(z["id"]) for z in b.get("zones") or []}
    known_features = known_zones | {str(m["id"]) for m in b.get("micro_details") or []}
    band_ids = {str(z["id"]) for z in b.get("zones") or [] if z.get("kind") in BAND_KINDS}
    zones: dict[str, dict] = {}
    for z in _list_of_objects(raw, "zones"):
        zid, pr = str(z.get("id") or ""), str(z.get("priority") or "")
        if zid not in known_zones:
            notes.append(f"zone {zid!r} was not shown: ignored")
            continue
        if pr not in PRIORITIES:
            notes.append(f"zone {zid}: priority {pr!r} is not a choice: ignored")
            continue
        row: dict = {"priority": pr, "reason": str(z.get("reason") or "")[:300]}
        n = z.get("through_wall")
        if n is not None:
            # AI-fea-11: a count through the wall, on a band row only and from the declared counts only
            if zid not in band_ids or isinstance(n, bool) or n not in THROUGH:
                notes.append(f"zone {zid}: through_wall {n!r} is not a choice there: ignored")
            elif int(n) > P.WALL_ELEMENTS:
                row.update({"priority": "refine", "through": int(n)})
            elif pr == "refine":
                row["priority"] = "standard"            # (the rules' own count, asked by number)
        zones[zid] = row
    features: dict[str, dict] = {}
    for f in _list_of_objects(raw, "features"):
        fid, act = str(f.get("id") or ""), str(f.get("action") or "")
        if fid not in known_features or act not in ACTIONS:
            notes.append(f"feature {fid!r} ({act!r}) is not a choice: ignored")
            continue
        features[fid] = {"action": act, "reason": str(f.get("reason") or "")[:300]}
    joints = []
    shown_pairs = {str(p.get("pair")) for p in (b.get("assembly") or {}).get("touching_pairs") or []
                   if isinstance(p, dict)}
    for j in _list_of_objects(raw, "joints"):
        if str(j.get("pair")) in shown_pairs and j.get("suggest") in JOINTS:
            joints.append({"pair": str(j["pair"]), "suggest": str(j["suggest"]), "reason": str(j.get("reason") or "")[:300]})
    target = _target(raw, notes)
    said = raw.get("words") or []
    if not isinstance(said, list):
        raise TypeError("words is not a list")
    words = [" ".join(str(w).split())[:400] for w in said if str(w).strip()][:5]
    out = {"analysis": analysis, "matters": " ".join(str(raw.get("matters") or "").split())[:500],
           "zones": zones, "features": features, "joints": joints, **target,
           "words": words}
    # what was done with the user's notes, one plain line for the result - never checked
    remark = " ".join(str(raw.get("notes_remark") or "").split())[:400] if b.get("user_notes") else ""
    if remark:
        out["notes_remark"] = remark
    return out, notes


# #
# the rules applied to it
# #

def _floor_size(z: Mapping) -> float | None:
    """AI-fea-5: the coarsest size the rules allow this zone, whatever the AI chose (2 through the
    wall, 4 per quarter-turn of a round, the corner cap at half its wall)."""
    sizes = []
    if z["kind"] == "corner":
        if z.get("thickness_m"):
            sizes.append(float(z["thickness_m"]) / COARSER_CORNER_DIVISIONS)
    elif z.get("thickness_m"):
        sizes.append(float(z["thickness_m"]) / P.WALL_ELEMENTS)
    if z["kind"] in (*_SPOTS, "round") and z.get("radius_m"):
        sizes.append(P.QUARTER * float(z["radius_m"]) / P.ROUND_PER_QUARTER)
    return min(sizes) if sizes else None


def _targets(z: Mapping, size: float, through: int = 0) -> dict:
    """What a refined zone's own size gives, as the measured checks read it (engines/fea_checks):
    elements per quarter-turn of a hot spot, elements through a wall."""
    out: dict = {}
    t, r = _f(z.get("thickness_m")), _f(z.get("radius_m"))
    if z["kind"] in _SPOTS and r:
        out["per_quarter"] = float(f"{min(REFINE_PER_QUARTER, P.QUARTER * r / size):.3g}")
        if t:
            out["wall_elements"] = float(f"{min(REFINE_STRESS_WALL, t / size):.3g}")
    elif z["kind"] in ("wall", "wall_spot", "taper") and t:
        out["wall_elements"] = float(f"{min(through if through in THROUGH else REFINE_WALL, t / size):.3g}")
    return out


def _refined(z: Mapping, through: int = 0) -> tuple[float, str] | None:
    k, size = z["kind"], float(z["size_m"])
    t, r = _f(z.get("thickness_m")), _f(z.get("radius_m"))
    if k in _SPOTS and r:
        new = P.QUARTER * r / REFINE_PER_QUARTER
        if t:
            new = min(new, t / REFINE_STRESS_WALL)
        how = f"{REFINE_PER_QUARTER} elements per quarter-turn" + (f" and {REFINE_STRESS_WALL} through the wall" if t else "")
    elif k in ("wall", "wall_spot", "taper") and t:
        n = through if through in THROUGH else REFINE_WALL        # (AI-fea-11: the count the AI chose for a band)
        new, how = t / n, f"{n} elements through the wall"
    elif k == "round" and r:
        new, how = P.QUARTER * r / REFINE_ROUND_PER_QUARTER, f"{REFINE_ROUND_PER_QUARTER} elements per quarter-turn"
    else:
        return None
    return max(new, REFINE_FLOOR * size), how


def _coarser(z: Mapping) -> tuple[dict, str] | None:
    k, t, r = z["kind"], _f(z.get("thickness_m")), _f(z.get("radius_m"))
    if k in _SPOTS and r:
        size = P.QUARTER * r / P.ROUND_PER_QUARTER
        if t:
            size = min(size, t / P.WALL_ELEMENTS)
        out = {**z, "kind": "round", "rule": "PLAN-fea-7", "size_m": max(size, float(z["size_m"])),
               "was_kind": k, "reach_m": float(z.get("reach_m") or 0.0)}
        out.pop("wall_elements", None)
        return out, f"keeps only its shape: {P.ROUND_PER_QUARTER} elements per quarter-turn"
    if k == "corner" and t:
        return ({**z, "size_m": max(float(z["size_m"]), t / COARSER_CORNER_DIVISIONS)},
                f"capped at 1/{COARSER_CORNER_DIVISIONS} of its wall")
    return None


def apply_zones(zone_list: list[dict], decision: Mapping | None, record: Mapping, *,
                diag_m: float) -> tuple[list[dict], list[dict]]:
    """(the zones with the AI's choices made exact by the rules, one row per choice saying what the
    rules did with it). Every zone ends at or under its floor (AI-fea-5)."""
    if not decision:
        return [dict(z) for z in zone_list], []
    base = diag_m / P.MIN_DIVISIONS
    pri = dict(decision.get("zones") or {})
    feats = dict(decision.get("features") or {})
    applied: list[dict] = []
    out: list[dict] = []
    told_bands: set[str] = set()         # AI-fea-11: a band's choice is said once, not once a band or a ball
    # PLAN-fea-36: the areas asked "finer" with no number - sized by that rule, never refined here
    settled = {str(f): a for a in (record.get(SETTLED_KEY) or {}).values() for f in a.get("faces") or []}
    for z in zone_list:
        z = dict(z)
        zid = str(z["id"])
        before = float(z["size_m"])
        choice, why = None, ""
        zf = [str(f) for f in z.get("faces") or []]
        area = settled.get(zf[0]) if zf and all(f in settled for f in zf) else None
        if area is not None and area.get("change"):
            # VER-mark32: a place asked finer or coarser on a delivered mesh is sized by its own zone over what that
            # mesh had there - the AI's refinement of a zone there (a hole it refined) stays, as the mesh was built
            area = None
        gid = band_of(z)                  # AI-fea-11: a band's zone takes the choice made for its whole edge / run
        p0 = pri.get(zid) or (pri.get(gid) if gid else None)
        if area is not None and p0 and p0["priority"] == "refine" and not (feats.get(zid) or {}).get("action") == "set_aside":
            applied.append({"id": zid, "choice": "refine", "done": False, "reason": p0["reason"], "rule": "AI-fea-1",
                            "settled_by": "PLAN-fea-36",
                            "words": f"{zid}: not refined - your notes ask finer there, and the rules size that place "
                                     + ("(it is already finer than half the mesh round it, so it keeps its size)"
                                        if area.get("kept") else "(half the size of the mesh round it)")})
            out.append(z)
            continue
        f = feats.get(zid)
        if f and f["action"] == "set_aside":
            r = _f(z.get("radius_m"))
            if z["kind"] in _SPOTS and r and r <= SET_ASIDE_MAX * diag_m:
                choice, why = "set_aside", f["reason"]
            else:
                applied.append({"id": zid, "choice": "set_aside", "done": False, "reason": f["reason"],
                                "rule": "AI-fea-3", "words": f"{zid} is not a small detail (or is a wall): kept as the rules size it"})
        p = p0
        if choice is None and p and p["priority"] != "standard":
            choice, why = p["priority"], p["reason"]
        if choice == "refine":
            n_ai = int((p or {}).get("through") or 0)
            got = _refined(z, n_ai)
            if got is None:
                applied.append({"id": zid, "choice": "refine", "done": False, "reason": why, "rule": "AI-fea-1",
                                "words": (f"{zid}: a sharp corner's stress never settles, so refining it would only add elements"
                                          if z["kind"] == "corner" else f"{zid}: nothing to refine")})
            else:
                z["size_m"], how = _r(min(before, got[0])), got[1]
                z["ai"] = "refine"
                z.update(_targets(z, float(z["size_m"]), n_ai))
                if gid is None:
                    applied.append({"id": zid, "choice": "refine", "done": True, "reason": why, "rule": "AI-fea-1",
                                    "before_m": before, "after_m": z["size_m"], "words": f"{zid}: refined to {how}"})
                elif gid not in told_bands:
                    told_bands.add(gid)
                    applied.append({"id": gid, "choice": "refine", "done": True, "reason": why, "rule": "AI-fea-11",
                                    "before_m": before, "after_m": z["size_m"],
                                    "through": n_ai if n_ai in THROUGH else REFINE_WALL,
                                    "words": f"{gid}: refined to {how} in every band along it"})
        elif choice in ("coarser", "set_aside"):
            got2 = _coarser(z)
            if got2 is None:
                applied.append({"id": zid, "choice": choice, "done": False, "reason": why, "rule": "AI-fea-2",
                                "words": f"{zid}: already at the rules' minimum, unchanged"})
            else:
                z, how = got2
                z["size_m"] = _r(z["size_m"])
                z["ai"] = choice
                applied.append({"id": zid, "choice": choice, "done": True, "reason": why,
                                "rule": "AI-fea-3" if choice == "set_aside" else "AI-fea-2",
                                "before_m": before, "after_m": z["size_m"], "words": f"{zid}: {how}"})
        floor = _floor_size(z) if z.get("ai") else None    # a zone the AI did not touch is the rules' own
        if floor is not None and float(z["size_m"]) > floor * (1 + 1e-9):
            z["size_m"] = float(floor)               # AI-fea-5: never past the rules' minimum (unrounded: never over it)
        out.append(z)
    micro = list(record.get("micro") or [])[:MAX_MICRO]
    for i, m in enumerate(micro, start=1):
        f = feats.get(f"M{i}")
        if not f or f["action"] != "keep":
            continue
        size = _f(m.get("size_mm"))
        faces = [str(x) for x in m.get("faces") or []]
        if not size or not faces or size * 1e-3 < KEEP_MIN * base:
            applied.append({"id": f"M{i}", "choice": "keep", "done": False, "reason": f["reason"], "rule": "AI-fea-3",
                            "words": f"M{i}: too small for any mesh to follow ({size} mm): still set aside"})
            continue
        out.append({"id": f"K{i}", "kind": "detail", "faces": faces, "size_m": _r(size * 1e-3),
                    "reach_m": _r(size * 1e-3), "rule": "AI-fea-3", "capped": False, "ai": "keep",
                    "why": f"a {size:.3g} mm detail the user cares about: kept, with elements its own size"})
        applied.append({"id": f"M{i}", "choice": "keep", "done": True, "reason": f["reason"], "rule": "AI-fea-3",
                        "after_m": _r(size * 1e-3), "words": f"M{i}: kept, elements its own size"})
    return out, applied


#: the rule a control asked with a place is set by (a count at the place, never the whole mesh)
RULE_PLACED = "AI-fea-12"


def placed_controls(applied: list[dict] | None, asked: Mapping | None) -> dict[str, str]:
    """AI-fea-12: the controls the AI's choices already applied AT THE PLACE the user named, key -> what was built,
    in plain words - so the plan seam (engines/control_appliers.apply) does not also set them on the whole mesh.
    Today: elements through the wall (`wall_elements`) asked for one place, when the AI set that same count on at
    least one edge band or thin run (AI-fea-11). `asked`: control_appliers.asked's entries. Nothing placed: {} and
    the seam does what it always did (the whole mesh, the nearest, said)."""
    e = (asked or {}).get("wall_elements") or {}
    place = str(e.get("place") or "").strip()
    v = e.get("value")
    if not place or isinstance(v, bool) or not isinstance(v, (int, float)) or int(v) != v:
        return {}
    k = sum(1 for a in applied or [] if a.get("rule") == "AI-fea-11" and a.get("done") and a.get("through") == int(v))
    if not k:
        return {}
    return {"wall_elements": f"{int(v)} elements through the wall along {k} thin edge{'s' if k != 1 else ''} "
                             f"(the place you named: {place}), in bands along {'them' if k != 1 else 'it'} - "
                             "the other walls keep their own count"}


def refines(decision: Mapping | None) -> bool:
    """Whether the decision asks for any refinement (AI-fea-1) or keeps a micro detail (AI-fea-3)."""
    d = decision or {}
    return (any(z.get("priority") == "refine" for z in (d.get("zones") or {}).values())
            or any(f.get("action") == "keep" for f in (d.get("features") or {}).values()))


def without_refines(ai: Mapping) -> dict:
    """AI-fea-5: the `ai` section with its refinements (and kept micro details) left out - its
    other choices stand - and the words saying why."""
    d = dict(ai.get("decision") or {})
    dropped = sorted([i for i, z in (d.get("zones") or {}).items() if z.get("priority") == "refine"]
                     + [i for i, f in (d.get("features") or {}).items() if f.get("action") == "keep"])
    d["zones"] = {i: z for i, z in (d.get("zones") or {}).items() if z.get("priority") != "refine"}
    d["features"] = {i: f for i, f in (d.get("features") or {}).items() if f.get("action") != "keep"}
    return {**ai, "decision": d, "refines_dropped": dropped}


#: AI-fea-10 (docs/RULES.md): a change on a delivered mesh keeps the AI's choices that mesh was built with (`carried`)
CARRIED_RULE = "AI-fea-10"


def carried(ai: Mapping, previous: Mapping | None, *, zone_ids: set[str] | None = None,
            feature_ids: set[str] | None = None) -> dict:
    """AI-fea-10: a CHANGE on a delivered mesh keeps the AI's choices that mesh was built with. The change run's brief
    carries the new words, so the cache key differs and the model is asked again; it answered for the marked spot alone
    and left the part's holes at the rules' size (1.12 -> 1.87 mm, 135,709 -> 52,036 planned elements, dev 10 Dec).
    Here every zone and feature choice of the previous run's `ai` section (`previous`: its fea_plan.json "ai") is kept
    over this run's answer for the same zone - what the person asked is applied by the rules on top (their sizes win
    over a zone's, fea_plan.user_sized) - and this run's answer adds only what the previous one did not choose. With
    no usable answer now, the previous one is the run's. `zone_ids` / `feature_ids`: the ids this part has (a choice
    for any other is dropped). Never raises; `ai` unchanged when there is nothing to carry."""
    try:
        prev = dict((previous or {}).get("decision") or {}) if (previous or {}).get("status") == "used" else {}
        if not prev:
            return dict(ai)

        def mine(choices, ids):
            return {str(k): dict(v) for k, v in (choices or {}).items()
                    if isinstance(v, Mapping) and (ids is None or str(k) in ids)}

        pz, pf = mine(prev.get("zones"), zone_ids), mine(prev.get("features"), feature_ids)
        if not pz and not pf and ai.get("status") == "used":
            return dict(ai)
        if ai.get("status") != "used":
            d = {**prev, "zones": pz, "features": pf}
            d.pop("notes_remark", None)
            out = section(d, [], status="used", key=str(ai.get("key") or ""),
                          note="The AI's choices of the mesh this change was asked on were kept.")
            out["source"] = "previous run"
            out["carried"] = sorted(pz) + sorted(pf)
            return out
        d = dict(ai.get("decision") or {})
        now_z, now_f = dict(d.get("zones") or {}), dict(d.get("features") or {})
        kept = sorted(k for k in pz if now_z.get(k) != pz[k]) + sorted(k for k in pf if now_f.get(k) != pf[k])
        d["zones"], d["features"] = {**now_z, **pz}, {**now_f, **pf}
        return {**ai, "decision": d, "carried": kept}
    except Exception:  # noqa: BLE001 - nothing carried: this run's own answer stands
        logger.info("fea ai: the previous run's choices could not be carried", exc_info=True)
        return dict(ai)


def section(decision: Mapping | None, applied: list[dict], *, status: str, note: str = "",
            key: str = "", problems: list[str] | None = None) -> dict:
    """The `ai` section of fea_plan.json: what was asked, what came back, what the rules did."""
    return {"status": status, "note": note, "key": key, "decision": dict(decision or {}),
            "applied": list(applied), "dropped": list(problems or [])}


def words(ai: Mapping | None, plan: Mapping | None = None) -> list[str]:
    """The AI's part of the plan's words (design 3.8), the rules' own numbers stay in the rules' lines.
    `plan`: the final plan, so the words say the limit it holds and whether it had to coarsen."""
    if not ai:
        return []
    if ai.get("status") != "used":
        return [str(ai.get("note") or "")] if ai.get("note") else []
    d = ai.get("decision") or {}
    out = [f"What mattered for this {d.get('analysis', 'static')} analysis: {d.get('matters')}".strip()]
    out += [str(w) for w in d.get("words") or []]
    done = [a for a in ai.get("applied") or [] if a.get("done")]
    if done:
        by: dict[str, int] = {}
        for a in done:
            by[a["choice"]] = by.get(a["choice"], 0) + 1
        said = {"refine": "refined", "coarser": "kept at their shape only", "set_aside": "set aside as small details",
                "keep": "small details kept"}
        coarsened = bool((plan or {}).get("coarsened"))
        out.append("From those choices the rules made " + ", ".join(f"{n} zone(s) {said[c]}" for c, n in by.items())
                   + ("; no choice went below 2 elements through a wall or 4 per quarter-turn of a round, and the "
                      "element limit then made the finest zones coarser, as it does for any plan (named below)."
                      if coarsened else
                      "; every wall still has at least 2 elements through it and every round at least 4 per quarter-turn."))
    held = [a for a in ai.get("applied") or [] if a.get("settled_by")]
    if held:
        # PLAN-fea-36: the places the notes ask finer with no number are the rules' to size
        out.append(f"{len(held)} refinement(s) the AI asked for where your notes ask finer were not applied: the "
                   "rules size those places (said in the line about them).")
    if ai.get("refines_dropped"):
        out.append(f"The {len(ai['refines_dropped'])} refinement(s) asked for would take the mesh over its element "
                   "limit, so they were left out: the limit never costs the rules' own minimums for an extra.")
    # an element count the user named is said with the plan's own words (fea_plan.target_words, PLAN-fea-27)
    for j in d.get("joints") or []:
        out.append(f"Suggested for {j['pair']}: {j['suggest']} ({j['reason']}). Please confirm.")
    return [w for w in out if w]


def decisions(ai: Mapping | None) -> list[dict]:
    """The why-record entries (contracts/decision_record.cite shape, source ai-lever)."""
    if not ai:
        return []
    from meshpipeline.contracts.decision_record import SOURCE_AI_LEVER

    if ai.get("status") != "used":
        return [{"stage": "fea_ai", "decided": "rules only", "value": ai.get("status"), "rule": "AI-fea-6",
                 "inputs": {"note": ai.get("note"), "dropped": ai.get("dropped") or [],
                            "saved": ai.get("source") or ""},
                 "words": str(ai.get("note") or "The rules' own plan.")}]
    d = ai.get("decision") or {}
    out = [{"stage": "fea_ai", "decided": "analysis", "value": d.get("analysis"), "rule": "AI-fea-1",
            "source": SOURCE_AI_LEVER, "inputs": {"key": ai.get("key"), "matters": d.get("matters"),
                                                 "dropped": ai.get("dropped") or [],
                                                 "from": ai.get("source") or "model"},
            "words": str(d.get("matters") or "")}]
    for a in ai.get("applied") or []:
        out.append({"stage": "fea_ai", "decided": f"{a['choice']} {a['id']}", "value": bool(a.get("done")),
                    "rule": a.get("rule") or "AI-fea-5", "source": SOURCE_AI_LEVER,
                    "inputs": {k: a.get(k) for k in ("reason", "before_m", "after_m", "settled_by")
                               if a.get(k) is not None},
                    "words": str(a.get("words") or "")})
    if ai.get("refines_dropped"):
        out.append({"stage": "fea_ai", "decided": "refinements left out", "value": len(ai["refines_dropped"]),
                    "rule": "AI-fea-5", "source": SOURCE_AI_LEVER, "inputs": {"zones": ai["refines_dropped"]},
                    "words": "The refinements would take the plan over the element limit: left out."})
    if int(d.get("target_elements") or 0):
        out.append({"stage": "fea_ai", "decided": "element count", "value": int(d["target_elements"]),
                    "rule": "AI-fea-4", "source": SOURCE_AI_LEVER,
                    "inputs": {k: d.get(k) for k in ("target_min", "target_max", "target_mode")},
                    "words": "The element count the AI read in the user's words; the whole plan is scaled to it "
                             "(PLAN-fea-27)."})
    for j in d.get("joints") or []:
        out.append({"stage": "fea_ai", "decided": f"joint {j['pair']}", "value": j["suggest"], "rule": "AI-fea-7",
                    "source": SOURCE_AI_LEVER, "inputs": {"reason": j["reason"]},
                    "words": "A suggestion for the user to confirm; not applied."})
    return out


# #
# asking
# #

def _args_of(round_result, tool: str) -> str | None:
    for c in getattr(round_result, "tool_calls", ()) or ():
        if getattr(c, "name", "") == tool:
            return str(getattr(c, "arguments", "") or "")
    return None


#: the least time worth asking the model in; with less left, the rules' own choice at once
MIN_WAIT_S = 20.0


def _choice(tool: dict) -> dict:
    return {"type": "function", "function": {"name": tool["function"]["name"]}}


async def _ask(messages: list[dict], tool: dict, *, job_id: str, user_id: str, wait_s: float = TIMEOUT_S):
    from meshpipeline.contracts import model_inference as llm_router

    return await asyncio.wait_for(llm_router.call_builder_model(
        messages, tools=[tool], tool_choice=_choice(tool),
        job_id=job_id, user_id=user_id), timeout=min(TIMEOUT_S, float(wait_s)))


def _saved(messages: list[dict], tool: dict, *, job_id: str, user_id: str):
    """AI-fea-6: the decision saved for this same question (the AI decision cache, keyed by what the
    model is shown and the owner), so a busy, slow or failed AI gives the same plan as an available
    one. None when nothing is saved."""
    from meshpipeline.contracts.decision_cache import recorded_answer
    return recorded_answer("builder", messages=messages, tools=[tool], tool_choice=_choice(tool),
                           job_id=job_id, user_id=user_id)


def _account(run, round_result) -> None:
    """The round counted against the builder run, when the run counts rounds."""
    note = getattr(run, "note_plan_round", None)
    if callable(note):
        note(round_result)


def _key(messages: list[dict], tool: dict) -> str:
    import hashlib

    return hashlib.sha256(json.dumps({"m": messages, "t": tool}, sort_keys=True).encode()).hexdigest()[:16]


async def decide(record: Mapping, state: Mapping, zone_list: list[dict], *, diag_m: float, limit: int,
                 job_id: str = "", run=None, enabled: bool | None = None, wait_s: float = TIMEOUT_S,
                 kept: str | None = None, told: dict | None = None) -> dict:
    """The `ai` section for this part: the checked decision ("used"), or why the rules' own plan
    goes ahead ("off", "no_time", "failed", "invalid") - never an exception (AI-fea-6). `wait_s`:
    the most the attempt can give the model, after the meshing it still has to do.
    `kept`: the answer the AI gave when the plan step costed these same words (NOTE-26, application/plan_cost) -
    checked against THIS part's brief by the same rules and used when it holds, so the count told before the run is
    the run's own; no model is asked then. `told`: receives {"args": the answer as given} when one is used."""
    if not (FEA_AI if enabled is None else enabled):
        return section(None, [], status="off", note="")
    b = brief(record, state, zone_list, diag_m=diag_m, limit=limit)
    msgs = messages_for(b)
    tool = decision_tool(with_notes="user_notes" in b, with_bands=BANDS_KEY in b)
    key = _key(msgs, tool)
    user_id = str((state or {}).get("user_id") or "")
    if kept:
        held, held_problems = validate(str(kept), b)
        if held is not None:
            logger.info("fea ai: the decision made when the plan was costed is used (NOTE-26) - job_id=%s", job_id)
            if told is not None:
                told["args"] = str(kept)
            out = section(held, [], status="used", key=key, problems=held_problems)
            out["source"] = "plan step"
            return out
        logger.info("fea ai: the plan step's decision does not hold on this part - asked again - job_id=%s", job_id)

    def _without_the_model(status: str, why: str, problems: list[str] | None = None) -> dict:
        """AI-fea-6: the AI did not give a usable decision just now - its SAVED decision for this
        same question when there is one (the result never depends on the AI being available), else
        the rules' own plan; either way the plan says which."""
        rr_saved = _saved(msgs, tool, job_id=job_id, user_id=user_id)
        args_saved = _args_of(rr_saved, TOOL_DECISION) if rr_saved is not None else None
        if args_saved is not None:
            saved, saved_problems = validate(args_saved, b)
            if saved is not None:
                if told is not None:
                    told["args"] = args_saved
                logger.info("fea ai: %s - the saved decision for this part is used - job_id=%s", why, job_id)
                out = section(saved, [], status="used", key=key, problems=saved_problems,
                              note=f"The AI was not available just now ({why}); its saved decision for this "
                                   "same part and these same words was used.")
                out["source"] = "saved"
                return out
        logger.warning("fea ai: no decision (%s) and none saved - the rules' own plan - job_id=%s", why, job_id)
        out = section(None, [], status=status, key=key, problems=problems,
                      note=f"The AI's choices were not used ({why}); nothing was saved for this part, so this "
                           "is the rules' own mesh.")
        out["source"] = "rules (nothing saved)"
        return out

    if wait_s < MIN_WAIT_S:
        return _without_the_model("no_time", "the attempt had no time to spare")
    from meshpipeline.contracts import execution_guard as _fence

    # FENCE: a fenced worker must not spend provider budget on a part a newer generation owns
    await _fence.assert_still_owner("fea ai decision")
    try:
        rr = await _ask(msgs, tool, job_id=job_id, user_id=user_id, wait_s=wait_s)
    except StaleExecutionPublish:
        raise
    except Exception as exc:  # noqa: BLE001 - AI-fea-6: the AI never fails a run
        return _without_the_model("failed", type(exc).__name__)
    _account(run, rr)
    if getattr(rr, "failure_marker", ""):
        return _without_the_model("failed", str(rr.failure_marker))
    args = _args_of(rr, TOOL_DECISION)
    if args is None:
        return _without_the_model("invalid", "it gave no decision")
    decision, problems = validate(args, b)
    if decision is None:
        return _without_the_model("invalid", problems[0], problems)
    if told is not None:
        told["args"] = args
    return section(decision, [], status="used", key=key, problems=problems)


async def choose_lever(options: list[dict], facts: Mapping, *, ai: Mapping | None, state: Mapping,
                       job_id: str = "", run=None, wait_s: float = TIMEOUT_S) -> tuple[dict | None, dict]:
    """AI-fea-8: (the lever to pull, the record of the choice) - the rules' first option when there is
    one choice only, the AI is not in use, or its answer is not one of the options."""
    if not options:
        return None, {}
    default = options[0]
    if len(options) == 1 or not ai or ai.get("status") != "used" or wait_s < MIN_WAIT_S:
        return default, {}
    ids = [o["lever"] for o in options]
    shown = {"failure": {k: facts.get(k) for k in ("pass", "built", "valid", "min_sicn", "cells", "bad_surfaces", "rc")},
             "options": [{"id": o["lever"], "what": o.get("words")} for o in options],
             "analysis": (ai.get("decision") or {}).get("analysis")}
    msgs = [{"role": "system", "content": LEVER_SYSTEM},
            {"role": "user", "content": json.dumps(shown, sort_keys=True, separators=(",", ":"), default=str)}]
    tool = lever_tool(ids)
    user_id = str((state or {}).get("user_id") or "")
    try:
        rr = await _ask(msgs, tool, job_id=job_id, user_id=user_id, wait_s=wait_s)
    except StaleExecutionPublish:
        raise
    except Exception as exc:  # noqa: BLE001 - AI-fea-6
        rr = _saved(msgs, tool, job_id=job_id, user_id=user_id)
        if rr is None:
            return default, {"status": "failed", "note": type(exc).__name__, "picked": default["lever"],
                             "source": "rules (nothing saved)"}
    if getattr(rr, "failure_marker", ""):
        rr = _saved(msgs, tool, job_id=job_id, user_id=user_id) or rr
    _account(run, rr)
    try:
        raw = json.loads(_args_of(rr, TOOL_LEVER) or "")
        pick = str(raw.get("lever") or "")
        reason = str(raw.get("reason") or "")[:300]
    except (ValueError, AttributeError):
        pick, reason = "", ""
    chosen = next((o for o in options if o["lever"] == pick), None)
    if chosen is None:
        return default, {"status": "invalid", "note": f"{pick!r} is not an option", "picked": default["lever"]}
    return chosen, {"status": "used", "picked": pick, "reason": reason, "options": ids}


__all__ = ["placed_controls", "ANALYSES", "FEA_AI", "KEEP_MIN", "REFINE_FLOOR", "SETTLED_FACT", "SETTLED_KEY", "SET_ASIDE_MAX", "apply_zones", "brief",
           "refines", "without_refines", "choose_lever", "decide", "decision_tool", "decisions", "lever_tool", "messages_for",
           "section", "validate", "words"]
