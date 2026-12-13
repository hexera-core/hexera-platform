# Responsibility: PLAN-fea-46, OFFERS TO MESH OVER SMALL FEATURES, WITH THEIR COST - the small features the check
#       already found (holes and fillets from its hot spots, small rounds and raised or sunk detail when they carry
#       fine zones) grouped into at most MAX_OFFERS plain groups ("14 fillets under 1 mm"), each planned once more with
#       the very ask the stage's button sends (a size typed on those faces: the size around them), and kept only when
#       it saves enough.
# Owns: the groups, the size around a group, the ask's words, the extra plans' time budget and the offers' record.
# Boundaries: plans only, inside the check's sizing step (engines/fea_plan_options: the worker, never a request -
#       API-NO-CAD); it meshes nothing, removes no feature and stores nothing itself. The ask is the notes path's own
#       (a size typed with faces picked: cad/part_words.with_picks, engines/fea_part_sizes.sizes_of, NOTE-17/NOTE-55),
#       so the saving it measured is the plan that ask makes, the validity minimum (PLAN-fea-30) included.
# Collaborates with: engines/fea_plan_options.py (calls `offers` after the full plan), engines/fea_driver.make_plan,
#       application/plan_sizes.face_sizes (each face's planned size), application/fea_check.py (serves them),
#       agents/intake/reply_writer.py (the chat's facts), agents/intake/message.py (a yes in words).
"""OFFERS TO MESH OVER SMALL FEATURES, WITH THEIR COST (PLAN-fea-46).

Small fillets and holes are what make a solid mesh big: each carries a fine zone (6 elements per quarter-turn, a size
of a tenth of its radius or less) that grows back to the part's size over several element layers. An engineer reading
stiffness or far-field stress meshes over them (Ansys Mechanical's defeature size, Abaqus/CAE's remove small fillets);
one reading the peak at them keeps them fine. The check cannot know which, so it offers: "14 fillets under 1 mm cost
about 40% of the elements. Mesh them at the size around them?" - and keeping them fine is simply doing nothing.

THE OFFER IS THE USER'S OWN ASK, READY MADE: a size typed on those faces with them picked, the size the plan already
gives the faces round them. The saving said is measured by planning exactly that ask (the notes path's reading of a
pick, the run's planning), so a round whose elements would not build valid coarser keeps its validity minimum
(PLAN-fea-30) and the saving says so by being smaller. No feature is ever removed: its faces keep their shape, meshed at
the size around them.

ONLY WORTH SAYING: a group that saves at least MIN_SHARE of the elements and at least MIN_SAVED elements. At most
MAX_OFFERS. THE CHECK IS NEVER HELD FOR IT: the extra plans together get BUDGET_S; past it only the single biggest group
is planned (said in the record); a plan that takes over ONE_PLAN_S makes no offers.
"""
from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Mapping

logger = logging.getLogger(__name__)

RULE = "PLAN-fea-46"
VERSION = 1
#: the most offers kept, the least share and count of elements an offer saves
MAX_OFFERS = 3
MIN_SHARE = 0.10
MIN_SAVED = 2000
#: the extra plans' time, together; one plan longer than ONE_PLAN_S makes no offers at all
BUDGET_S = 10.0
ONE_PLAN_S = 30.0
#: a feature's own fine size must be this much finer than the size around it to cost anything worth planning
FINER_BY = 1.15
#: the size classes, in the file's own unit: 1, 2 and 5 of each power of ten ("under 1 mm", "under 0.05 in")
NICE = (1.0, 2.0, 5.0)
#: the group kinds, in the order the groups are found
HOLE, FILLET, ROUND, RELIEF = "hole", "fillet", "round", "relief"
_NOUN = {HOLE: ("hole", "holes"), FILLET: ("fillet", "fillets"), ROUND: ("small round", "small rounds"),
         RELIEF: ("raised or sunk detail", "raised or sunk details")}
#: the zone kinds a group's own faces carry and lose to the ask (its fine zones)
_OWN_KINDS = {HOLE: ("hole", "wall_spot", "round"), FILLET: ("fillet", "wall_spot", "round"),
              ROUND: ("round",), RELIEF: ("relief",)}
#: the words the stage, the chat and the note say for what the ask does - never "removed"
AROUND_WORDS = "meshed at the size around them"
#: WHAT THE USER GIVES UP, said with every offer (the stage's line, the chat's facts): coarser elements at a hole or
#: fillet read its stress less exactly - often the very place an FEA user reads
TRADE_OFF = "Stress at them will read less exact."
TRADE_OFF_CHAT = ("Coarser elements at these features make the stress read there less exact (often the peak an "
                  "engineer reads), and the elements' worst shape can get a little worse; the rest of the part is "
                  "unchanged.")
WHY_NOT_TIME = "not planned: one plan of this part takes {s:.0f} s, over the {limit:.0f} s an offer may take"
ONLY_BIGGEST = "only the biggest group was planned: planning all {n} would take past the {limit:.0f} s allowed"


def _length(v_mm: float) -> str:
    from meshpipeline.application.plan_sizes import length
    return length(v_mm)


def class_edge(size_mm: float, unit_mm: float = 1.0) -> float:
    """The smallest size class above `size_mm`: 1, 2 or 5 of a power of ten in the file's own unit (`unit_mm`: one
    unit in mm), returned in mm. Pure."""
    v = max(float(size_mm), 1e-12) / float(unit_mm or 1.0)
    p = math.floor(math.log10(v))
    for k in (p, p + 1):
        for n in NICE:
            edge = n * 10.0 ** k
            if edge > v * (1 + 1e-9):
                return round(edge * float(unit_mm or 1.0), 9)
    return round(10.0 ** (p + 2) * float(unit_mm or 1.0), 9)


def nice_mm(v_mm: float) -> float:
    """A size said in an ask: two significant figures, never coarser than `v_mm` (it is the size around them). Pure."""
    v = float(v_mm)
    if v <= 0 or not math.isfinite(v):
        return 0.0
    q = 10.0 ** (math.floor(math.log10(v)) - 1)
    return round(math.floor(v / q + 1e-9) * q, 9)


def _adjacent(surface) -> dict[str, set[str]]:
    """Each face's neighbours by name (the B-rep's own adjacency; a triangle file's welded edges when it has none)."""
    names = [str(n) for n in surface.names]
    pairs = list(getattr(surface, "adjacency", None) or ())
    if not pairs:
        import numpy as np
        tris = np.asarray(surface.tris).reshape(-1, 3)
        lab = np.asarray(surface.label).reshape(-1)
        owner: dict[int, set[int]] = {}
        for t, row in enumerate(tris):
            for v in row:
                owner.setdefault(int(v), set()).add(int(lab[t]))
        seen = set()
        for labs in owner.values():
            for a in labs:
                for b in labs:
                    if a < b:
                        seen.add((a, b))
        pairs = sorted(seen)
    out: dict[str, set[str]] = {n: set() for n in names}
    for a, b in pairs:
        if 0 <= int(a) < len(names) and 0 <= int(b) < len(names):
            out[names[int(a)]].add(names[int(b)])
            out[names[int(b)]].add(names[int(a)])
    return out


def _finest(plan: Mapping, faces) -> float | None:
    """The finest planned size (mm) on these faces, from the plan's zones (application/plan_sizes.face_sizes)."""
    from meshpipeline.application.plan_sizes import face_sizes
    got = face_sizes(plan, faces)
    sizes = [float(v["size_mm"]) for v in got.values() if v.get("size_mm")]
    return min(sizes) if sizes else None


def _members(record: Mapping, plan: Mapping) -> list[dict]:
    """Every small feature that may be offered: {kind, id, faces, size_mm (a hole's diameter, a fillet's or round's
    radius; none for relief)}. Holes and fillets from the check's hot spots; rounds and relief from the plan's own
    fine zones (they are zones, not hot spots)."""
    out: list[dict] = []
    for h in record.get("hot_spots") or ():
        kind = str((h or {}).get("type") or "")
        if kind not in (HOLE, FILLET) or not h.get("faces") or not h.get("radius_mm"):
            continue
        r = float(h["radius_mm"])
        out.append({"kind": kind, "id": str(h.get("id") or ""), "faces": [str(f) for f in h["faces"]],
                    "size_mm": 2.0 * r if kind == HOLE else r})
    taken = {f for m in out for f in m["faces"]}
    for z in plan.get("zones") or ():
        kind = str((z or {}).get("kind") or "")
        if kind not in (ROUND, RELIEF) or not z.get("faces"):
            continue
        faces = [str(f) for f in z["faces"] if str(f) not in taken]
        if not faces:
            continue
        r = float(z["radius_m"]) * 1e3 if z.get("radius_m") else None
        out.append({"kind": kind, "id": str(z.get("id") or ""), "faces": faces, "size_mm": r})
    return out


def _without(plan: Mapping, faces: set[str], kind: str) -> dict:
    """The plan with the group's own fine zones taken off (every zone of its kinds lying only on its faces)."""
    own = _OWN_KINDS[kind]
    keep = [z for z in plan.get("zones") or () if not (
        str(z.get("kind") or "") in own and z.get("faces") and all(str(f) in faces for f in z["faces"]))]
    return {**plan, "zones": keep}


def around_mm(plan: Mapping, faces, adjacent: Mapping[str, set[str]], kind: str) -> float | None:
    """THE SIZE AROUND A GROUP: the finest size the plan gives the faces next to it, its own fine zones left out, never
    above the part's own size - the size the user would type to mesh it like its surroundings. Pure."""
    group = {str(f) for f in faces}
    near = sorted({n for f in group for n in adjacent.get(f, ()) if n not in group})
    base = float(plan["base_size_m"]) * 1e3 if plan.get("base_size_m") else None
    if not near:
        return base
    got = _finest(_without(plan, group, kind), near)
    return min(got, base) if got and base else (got or base)


def groups(record: Mapping, plan: Mapping, surface, *, unit_mm: float = 1.0) -> list[dict]:
    """The groups worth planning, biggest first: {kind, ids, faces, count, edge_mm (the class they are under, or None:
    "the N smallest"), around_mm, finest_mm, weight (their faces' area over their fine size squared: the surface
    elements they hold)}. A kind's group is every feature of that kind under the largest size class whose features
    all cost (their fine size at least FINER_BY under the size around them) - so "14 fillets under 1 mm" is every
    fillet under 1 mm. Pure."""
    adjacent = _adjacent(surface)
    area = {str(k): float((v or {}).get("area_mm2") or 0.0) for k, v in (record.get("faces") or {}).items()}
    out: list[dict] = []
    members = _members(record, plan)
    for kind in (HOLE, FILLET, ROUND, RELIEF):
        mine = [m for m in members if m["kind"] == kind]
        if not mine:
            continue
        for m in mine:
            m["finest_mm"] = _finest(plan, m["faces"])
            m["around_mm"] = around_mm(plan, m["faces"], adjacent, kind)
            m["costs"] = bool(m["finest_mm"] and m["around_mm"] and m["around_mm"] > FINER_BY * m["finest_mm"])
        if kind == RELIEF:
            chosen = [m for m in mine if m["costs"]]
            edge = None
        else:
            # the largest class every feature under which costs: "every fillet under 1 mm" is the group
            ranked = sorted(mine, key=lambda m: float(m["size_mm"] or 0.0))
            chosen, edge = [], None
            for e in sorted({class_edge(float(m["size_mm"] or 1e-9), unit_mm) for m in ranked}):
                under = [m for m in ranked if float(m["size_mm"] or 0.0) < e]
                if not under or not all(m["costs"] for m in under):
                    break
                chosen, edge = under, e
        if not chosen:
            continue
        faces = sorted({f for m in chosen for f in m["faces"]}, key=_face_order)
        around = min(float(m["around_mm"]) for m in chosen)
        finest = min(float(m["finest_mm"]) for m in chosen)
        weight = sum(area.get(f, 0.0) for f in faces) / max(finest, 1e-9) ** 2
        out.append({"kind": kind, "ids": [m["id"] for m in chosen], "faces": faces, "count": len(chosen),
                    "edge_mm": edge, "around_mm": around, "finest_mm": finest, "weight": weight})
    return sorted(out, key=lambda g: -g["weight"])


def _face_order(name: str) -> tuple:
    parts = str(name).split("_")
    return tuple(int(p) if p.isdigit() else p for p in parts)


def words(g: Mapping) -> str:
    """"14 fillets under {mm:1}", "6 holes under {mm:2}", "3 raised or sunk details" (lengths as stage tokens)."""
    one, many = _NOUN[g["kind"]]
    n = int(g["count"])
    noun = one if n == 1 else many
    return f"{n} {noun} under {_length(g['edge_mm'])}" if g.get("edge_mm") else f"{n} {noun}"


def short(g: Mapping) -> str:
    """The line after pressing names the group: "Fillets under {mm:1}", "Raised or sunk details"."""
    noun = _NOUN[g["kind"]][1]
    return (f"{noun[:1].upper()}{noun[1:]} under {_length(g['edge_mm'])}" if g.get("edge_mm")
            else f"{noun[:1].upper()}{noun[1:]}")


def ask_text(g: Mapping, size_mm: float) -> str:
    """THE ASK, word for word as a user would type it with the faces picked: one number, in mm (the notes path reads
    "these" as the picked faces and the number as their size - NOTE-17, NOTE-34)."""
    one, many = _NOUN[g["kind"]]
    n = int(g["count"])
    what, it = (f"this {one}", "it") if n == 1 else (f"these {n} {many}", "them")
    return f"Mesh {what} at {size_mm:g} mm, the size around {it}"


def with_ask(ps: Mapping | None, ask: str, faces, size_mm: float, surface) -> dict:
    """The parts reading `ps` (None: none) with the ask added as the run reads a size typed with faces picked
    (cad/part_words.with_picks on the run's own surface: a Pick area, NOTE-17). Pure but for the surface's face map."""
    from meshpipeline.cad import face_map as FM
    from meshpipeline.cad import part_words as PW
    fm = FM.from_surface(surface, scale_to_m=1.0)
    ids = [str(f) for f in faces]
    sigs = [FM.signature(fm, fm.names.index(f)) if f in fm.names else None for f in ids]
    req = {"local": [{"id": "r1", "what": "size", "mm": float(size_mm), "quote": ask, "faces": ids, "sigs": sigs,
                      "labels": [""] * len(ids)}]}
    return PW.with_picks(ps, req, surface)


def sizes_for(ask: str, faces, size_mm: float, surface) -> dict:
    """The plan's sizes for the ask, read the way the run reads a size typed with faces picked (with_ask,
    engines/fea_part_sizes.sizes_of) - so the saving is the ask's own plan. {} when the notes path would not apply
    it."""
    from meshpipeline.engines import fea_part_sizes as PS
    return PS.sizes_of(with_ask(None, ask, faces, size_mm, surface))


def held_mm(plan: Mapping | None, faces, size_mm: float) -> float:
    """The size the offer's faces really get in the plan with its ask: the ask's size, or finer where the elements
    would not build valid coarser (PLAN-fea-30: the tee's fillets asked 5 mm get 2.62 mm). Pure."""
    from meshpipeline.application.plan_sizes import face_sizes
    got = [float(v["size_mm"]) for v in face_sizes(plan, [str(f) for f in faces]).values() if v.get("size_mm")]
    held = min([float(size_mm), *got])
    return float(f"{held:.3g}")


def offers(record: dict, surface, diag_m: float, full_plan: Mapping, *, unit_mm: float = 1.0, ai: dict | None = None,
           full_s: float | None = None, plan: Callable[..., dict] | None = None, clock: Callable[[], float] = time.time,
           replan: Callable[[str, list, float], dict | None] | None = None) -> dict:
    """THE OFFERS for a part just sized (see the module text): {"rule", "version", "offers": [{id, kind, count,
    words, short, ask, faces, features, size_mm, elements_with, elements_without, saving_pct, seconds}], "groups"
    (found), "planned", "seconds" (the extra plans' time), "said" (why fewer were planned, or none)}. `full_plan`: the
    plan the stage shows (its count is "with"); `full_s`: how long one plan of this part took (none past ONE_PLAN_S);
    `plan`: the planner (fea_driver.make_plan; a stand-in in tests). `replan(ask, faces, size_mm)`: the plan with the
    ask added to what `full_plan` was planned with (the plan with the user's notes: application/plan_cost) - by
    default the ask alone with the planner. Never raises: what fails offers nothing."""
    out: dict = {"rule": RULE, "version": VERSION, "offers": [], "groups": 0, "planned": 0, "seconds": 0.0}
    try:
        if plan is None:
            from meshpipeline.engines.fea_driver import make_plan as plan
        with_n = int(((full_plan or {}).get("estimate") or {}).get("elements") or 0)
        if with_n <= 0:
            return out
        found = groups(record, full_plan, surface, unit_mm=unit_mm)
        out["groups"] = len(found)
        if not found:
            return out
        if full_s is not None and float(full_s) > ONE_PLAN_S:
            # one plan of this part is already past ONE_PLAN_S: an offer's plan would be too
            out["said"] = WHY_NOT_TIME.format(s=float(full_s), limit=ONE_PLAN_S)
            return out
        started = clock()
        rows: list[dict] = []
        for i, g in enumerate(found):
            size = nice_mm(g["around_mm"])
            ask = ask_text(g, size)
            t0 = clock()
            if replan is not None:
                got = replan(ask, list(g["faces"]), size)
            else:
                sizes = sizes_for(ask, g["faces"], size, surface)
                if not sizes:
                    continue
                got = plan(record, surface, diag_m, levers=list((full_plan or {}).get("levers") or []), ai=ai,
                           sizes=sizes)
            took = clock() - t0
            if not got:
                continue
            out["planned"] += 1
            if took > ONE_PLAN_S:
                out.update(offers=[], said=WHY_NOT_TIME.format(s=took, limit=ONE_PLAN_S),
                           seconds=round(clock() - started, 2))
                return out
            without_n = int(((got or {}).get("estimate") or {}).get("elements") or 0)
            saved = with_n - without_n
            if without_n > 0 and saved >= MIN_SAVED and saved >= MIN_SHARE * with_n:
                rows.append({"id": "", "kind": g["kind"], "count": g["count"], "words": words(g), "short": short(g),
                             "ask": ask, "faces": list(g["faces"]), "features": list(g["ids"]), "size_mm": size,
                             "held_mm": held_mm(got, g["faces"], size),
                             "elements_with": with_n, "elements_without": without_n,
                             "saving_pct": round(100.0 * saved / with_n), "seconds": round(took, 2)})
            left = len(found) - 1 - i
            if i == 0 and left and (clock() - started) + took * left > BUDGET_S:
                # THE BUDGET: the rest would take the sizing past BUDGET_S - only the biggest is planned, and said
                out["said"] = ONLY_BIGGEST.format(n=len(found), limit=BUDGET_S)
                break
            if clock() - started >= BUDGET_S:
                break
        rows.sort(key=lambda r: -(r["elements_with"] - r["elements_without"]))
        out["offers"] = [{**r, "id": f"o{k}"} for k, r in enumerate(rows[:MAX_OFFERS], start=1)]
        out["seconds"] = round(clock() - started, 2)
    except Exception as exc:  # noqa: BLE001 - no offers; the sizing stands
        logger.warning("feature offers: none made (%s: %s)", type(exc).__name__, str(exc)[:200])
        out = {"rule": RULE, "version": VERSION, "offers": [], "groups": out.get("groups", 0),
               "planned": out.get("planned", 0), "seconds": out.get("seconds", 0.0), "said": "not planned: it failed"}
    return out


# #
# what is served and said
# #

def taken_note(offer: Mapping, notes) -> str:
    """The id of the user's note that took this offer (its ask's words, on exactly its faces - pressed on the stage,
    or a yes in the chat whose note carries them: NOTE-22's `answers`), or ""."""
    from meshpipeline.contracts.user_notes import clean, said
    want = {str(f) for f in offer.get("faces") or ()}
    ask = " ".join(str(offer.get("ask") or "").split()).lower()
    if not want or not ask:
        return ""
    for n in clean(notes):
        faces = {str(f.get("id")) for f in n.get("faces") or ()}
        if faces == want and ask in " ".join(said(n).split()).lower():
            return str(n["id"])
    return ""


def view(record: Mapping | None, notes=None) -> list[dict]:
    """The offers as the stage shows them: [{id, words, short, ask, faces, saving_pct, elements_with,
    elements_without, size_mm, taken (the note's id, "" when not taken)}], biggest first. Pure."""
    rows = list((record or {}).get("offers") or ()) if isinstance(record, Mapping) else []
    keys = ("id", "kind", "count", "words", "short", "ask", "faces", "saving_pct", "elements_with",
            "elements_without", "size_mm", "held_mm")
    return [{**{k: r[k] for k in keys if k in r}, "taken": taken_note(r, notes)} for r in rows if isinstance(r, Mapping)]


def chat_facts(record: Mapping | None, notes=None) -> list[dict]:
    """What the chat says of the offers (the stage's own words, plain): each group, the elements with and without,
    the saving measured with the validity minimum, the size, whether it is taken, and how it is taken. Pure."""
    from meshpipeline.application.plan_sizes import plain_lengths
    out = []
    for r in view(record, notes):
        out.append({"offer": r["id"], "features": plain_lengths(r.get("words") or ""),
                    "elements_now": r.get("elements_with"), "elements_if_taken": r.get("elements_without"),
                    "saving_percent": r.get("saving_pct"), "size_mm": r.get("size_mm"),
                    "size_its_faces_get_mm": r.get("held_mm") or r.get("size_mm"),
                    "what_it_does": f"those faces are {AROUND_WORDS} ({r.get('size_mm')} mm); nothing is removed - "
                                    "every face keeps its shape, and a curve too tight for that size keeps the "
                                    "smallest size its elements can be built at.",
                    # FIX B (12 Dec): what the user gives up, said whenever the offer is - the user decides
                    "trade_off": TRADE_OFF_CHAT,
                    # without the notes at hand, nothing is said of taken: the chat reads the user's notes itself
                    **({"taken": bool(r.get("taken"))} if notes is not None else {})})
    return out


# #
# the offers of the plan the next run will mesh
# #

def _taken_only(records, notes) -> list[dict]:
    """The offers of `records` a note of the user's has taken (each once, by its faces). Pure."""
    out, seen = [], set()
    for rec in records:
        for o in (rec or {}).get("offers") or () if isinstance(rec, Mapping) else ():
            key = tuple(sorted(str(f) for f in o.get("faces") or ()))
            if isinstance(o, Mapping) and key not in seen and taken_note(o, notes):
                seen.add(key)
                out.append(dict(o))
    return out


def with_taken(record: Mapping | None, earlier, notes) -> dict:
    """`record` with the offers taken in `earlier` records kept (an offer taken is planned into the plan after it, so
    that plan finds nothing to offer there - its line must still say it is taken, with its Undo). Pure."""
    rec = dict(record) if isinstance(record, Mapping) else {"rule": RULE, "version": VERSION, "offers": []}
    have = {tuple(sorted(str(f) for f in o.get("faces") or ())) for o in rec.get("offers") or ()}
    carried = [o for o in _taken_only(earlier, notes) if tuple(sorted(str(f) for f in o.get("faces") or ())) not in have]
    rows = list(rec.get("offers") or ()) + carried
    rec["offers"] = [{**o, "id": f"o{k}"} for k, o in enumerate(rows, start=1)]
    return rec


def next_run(state: str, check_record: Mapping | None, notes_record: Mapping | None, notes) -> dict | None:
    """THE OFFERS OF THE PLAN THE NEXT RUN WILL MESH (CHAT-N5), from where the plan with the user's notes stands
    (application/mesh_lookup.notes_state): no notes, or notes with nothing to cost - None (the check's own offers are
    the plan's); the notes' plan costed - its own offers (planned against it by application/plan_cost), with those
    the notes took kept; being read or costed - only the offers already taken (nothing from before the notes is
    offered as if it were the plan). Pure."""
    from meshpipeline.application import mesh_lookup as ML
    if state in (ML.NOTES_NONE, ML.NOTES_NOT_COSTED, ML.NOTES_UNKNOWN):
        return None
    if state == ML.NOTES_CURRENT and isinstance(notes_record, Mapping) and "offers" in notes_record:
        return with_taken(notes_record.get("offers"), [check_record], notes)
    return with_taken(None, [(notes_record or {}).get("offers") if isinstance(notes_record, Mapping) else None,
                             check_record], notes)


def next_run_offers(session_id: str, session, facts: Mapping | None) -> dict | None:
    """next_run for a session: the stored readings only (the notes' state, the plan kept with them) - nothing
    measured. None (the check's own) when it cannot be read. Never raises."""
    try:
        from meshpipeline.application import mesh_lookup as ML
        from meshpipeline.application.fea_check import PLAN_FACT_KEY
        state = ML.notes_state(str(session_id), session)
        check_record = ((facts or {}).get(PLAN_FACT_KEY) or {}).get("offers")
        if state in (ML.NOTES_NONE, ML.NOTES_NOT_COSTED, ML.NOTES_UNKNOWN):
            # nothing typed that changes the plan: the offers of the plan the card counts and a run started now
            # meshes (application/plan_cost.stand: the team's standard and the AI step's decision with it) - the
            # check's own sizing came before both (the bracket on dev, 13 Dec: card about 98,866, offers "of" 31,214)
            from meshpipeline.application.plan_cost import stand_offers
            held = stand_offers(str(session_id), facts)
            return with_taken(held, [check_record], getattr(session, "user_notes", None)) if held is not None else None
        # costed: the plan kept for the notes as they stand; else the last one kept, for the offers it took
        kept = ML.notes_plan(str(session_id)) if state == ML.NOTES_CURRENT else ML.notes_plan_raw(str(session_id))
        return next_run(state, check_record, kept, getattr(session, "user_notes", None))
    except Exception as exc:  # noqa: BLE001 - the check's own offers
        logger.info("feature offers: the next run's not read (%s)", type(exc).__name__)
        return None
