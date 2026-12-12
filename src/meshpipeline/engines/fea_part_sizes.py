# Responsibility: The FEA route's use of the user's words tied to parts (cad/part_words, NOTE-4): the element sizes they asked for, part by part ("3-4 mm for the frame rail, 1.5-2 mm for the bolts"), handed to the plan as checked sizes (PLAN-fea-29), with the mapping and the pictures kept in the plan for the console.
# Boundaries: asks once per run through cad/part_words and applies nothing itself; engines/fea_plan.user_sized holds the sizes. With FEA_AI off, no words, or no answer: nothing applied, said (AI-fea-6's pattern) - never a failed run.
# Collaborates with: engines/fea_driver.py (calls decide, passes per_part to every plan), cad/part_words.py (the shared reading), engines/fea_ai.py (FEA_AI).
"""SIZES PER PART FROM THE USER'S NOTES, ON THE FEA ROUTE (AI-fea-9): cad/part_words reads which parts each phrase
means and the user's own numbers; the entries that ask for a size become {part id: {"min_m", "max_m"}} for the plan."""
from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

from meshpipeline.cad import part_words as PW

RULE = "AI-fea-9"
#: VER-19: "the size the last mesh had there" is the size the last plan really held there
RULE_LAST_SIZE = "VER-19"
CONSUMER = "fea_part_sizes"
PURPOSE = "FEA: quadratic tetrahedra of a solid (structural)"

section = PW.section
part_table = PW.part_table
per_part = PW.per_part
#: NOTE-17: the faces picked on the model as areas of their own, re-checked on this run's surface
with_picks = PW.with_picks


async def decide(ws: Path, record: Mapping, surface, state: Mapping, *, job_id: str = "", run=None,
                 enabled: bool | None = None, wait_s: float = PW.TIMEOUT_S) -> dict:
    """The parts' sizes the notes ask for, read once (cad/part_words.decide on this route): never raises."""
    from meshpipeline.engines.fea_ai import FEA_AI

    return await PW.decide(ws, record, surface, state, consumer="fea_part_sizes", purpose=PURPOSE, job_id=job_id, run=run,
                           enabled=FEA_AI if enabled is None else enabled, wait_s=wait_s)


def without_unsized_marks(ps: Mapping | None, notes) -> Mapping | None:
    """VER-mark19: the parts reading with every entry that quotes the words of a mark whose own ask asks no size (better
    shapes, layers, a look) taken out - the parts reader never sizes a part or an area from them. `ps` itself when
    there is nothing to take out."""
    from meshpipeline.engines import mesh_requirements as MR

    texts = MR.unsized_mark_words(notes)
    if not texts or not isinstance(ps, Mapping) or ps.get("status") != "used":
        return ps
    entries = [e for e in ps.get("entries") or [] if not MR.quote_in(e.get("quote"), texts)]
    if len(entries) == len(ps.get("entries") or []):
        return ps
    return {**ps, "entries": entries}


#: NOTE-31: words sent with faces picked never size a whole part
RULE_PICK_NOT_PART = "NOTE-31"
NOT_ON_PICK_WORDS = "could not be placed on the faces you picked, so no size was changed for it"


def without_picked_words(ps: Mapping | None, notes, req: Mapping | None = None) -> Mapping | None:
    """NOTE-31: the parts reading with every entry that ties words sent WITH faces picked to a whole part taken out.
    Those words are for the picked faces (engines/mesh_requirements.picked_for) and the pick's own entry sizes them
    (with_picks); the reader's whole-part entry for the same words is never applied, whether or not a pick entry was
    made (dev, 11 Dec: "on everything ive sslected here, mesh at 0.5mm" with 5 faces picked sized Part_1 at 0.5 mm
    and replaced the 5 mm the user asked for the whole mesh). When no pick entry holds the words either, that is
    told. `ps` itself when there is nothing to take out."""
    from meshpipeline.contracts.user_notes import own_notes
    from meshpipeline.engines import mesh_requirements as MR

    if not isinstance(ps, Mapping) or ps.get("status") != "used":
        return ps
    own = own_notes(notes or [])
    if not any(isinstance(n, Mapping) and n.get("faces") for n in own):
        return ps
    features = set(ps.get("features") or {})
    keep, gone = [], []
    for e in ps.get("entries") or []:
        parts = [str(p) for p in e.get("parts") or []]
        whole = bool(parts) and not any(p in features for p in parts) and not e.get("picked")
        (gone if whole and MR.picked_for(e.get("quote"), own) else keep).append(e)
    if not gone:
        return ps
    held = [MR._squash(str(x.get("quote") or "")) for x in (req or {}).get("local") or []
            if isinstance(x, Mapping) and x.get("faces")]
    dropped = list(ps.get("dropped") or [])
    for e in gone:
        q = MR._squash(str(e.get("quote") or ""))
        if not any(h and (h in q or q in h) for h in held):
            dropped.append(f'"{" ".join(str(e.get("quote") or "").split())[:200]}": {NOT_ON_PICK_WORDS}')
    return {**ps, "entries": keep, "dropped": dropped}


def spec_body_sizes(spec: Mapping | None, notes, *, one_part: bool) -> tuple[dict, list[str]]:
    """NOTE-34: the model spec's sizes per body the run applies - less a body size the spec's reader made from words
    sent WITH faces picked: those words are the pick's (engines/mesh_requirements.bind_picks), never the whole part's
    (finding 9 of the promise audit, 11 Dec). NOTE-43: on an assembly as on one part (F13, 11 Dec: "all of these at
    3mm" with 3 faces picked sized two whole bodies, 6.3 M elements), unless the words say the body ("this part",
    its name: engines/mesh_requirements.says_body). `one_part`: the only body is the whole mesh. Returns
    (body id -> mm, the lines to tell: only when no plain size of the pick's own note holds the words)."""
    from meshpipeline.contracts import model_spec as SPEC
    from meshpipeline.contracts.user_notes import own_notes, said
    from meshpipeline.engines import mesh_requirements as MR

    bodies = {k: float(v) for k, v in SPEC.per_body(spec, "size_mm").items()}
    if not bodies:
        return bodies, []
    # NOTE-43: on an assembly too - the faces' bodies keep the whole mesh's size unless the words say the body
    names = [str((b or {}).get("name") or "") for b in ((spec or {}).get("bodies") or {}).values()
             if isinstance(b, Mapping)]
    own = [n for n in own_notes(notes or []) if isinstance(n, Mapping) and n.get("faces")]
    if not own:
        return bodies, []
    told: list[str] = []
    for r in (spec or {}).get("brief") or []:
        if not isinstance(r, Mapping):
            continue
        quote = str(r.get("quote") or "")
        owner = None if MR.says_whole_mesh(quote) else MR.owner_note(quote, own)
        if owner is None or (not one_part and MR.says_body(quote, names)):
            continue
        for s in r.get("set") or []:
            p = str((s or {}).get("path") or "").split(".")
            if len(p) == 3 and p[0] == "bodies" and p[2] == "size_mm" and p[1] in bodies:
                bodies.pop(p[1])
                if MR.plain_size_mm(said(owner)) is None:
                    told.append(f'"{" ".join(quote.split())[:200]}": {NOT_ON_PICK_WORDS}')
    return bodies, told


def without_whole_change(scaled: Mapping[str, Mapping], req: Mapping | None) -> dict[str, dict]:
    """VER-mark20: the whole parts asked "finer" or "coarser" by the parts reader, less those it read from the words
    a whole-mesh change was made of (engines/mesh_requirements.whole_change): those words step EVERY size of the
    plan by one share (engines/fea_requirements.whole_sizes), so the reader's halving of the part's own size alone
    would only be that ask again, done worse (dev, 10 Dec: "a bit finer overall" halved the part's 13.8 mm and left
    its holes and fillets as they were - 113,963 -> 115,815 elements)."""
    from meshpipeline.engines import mesh_requirements as MR

    step = (req or {}).get(MR.WHOLE_CHANGE) or {}
    words = MR._squash(str(step.get("quote") or ""))
    if not step.get("scale") or not words:
        return {k: dict(v) for k, v in (scaled or {}).items()}
    return {k: dict(v) for k, v in (scaled or {}).items() if v.get("faces") or not MR.quote_in(v.get("quote"), [words])}


def sizes_of(ps: Mapping | None) -> dict[str, dict]:
    """The plan's sizes from a reading: part id -> {"min_m", "max_m"}; an area inside a part (NOTE-6, PLAN-fea-32)
    also carries its faces and its plain name. A whole part asked "finer" or "coarser" with no number carries
    {"scale", "quote"} instead (PLAN-fea-36), turned into sizes by `resolve_scales` once the plan's own sizes are
    known. {} when nothing was read."""
    if not ps or ps.get("status") != "used":
        return {}
    entries = list(ps.get("entries") or [])
    out = per_part(entries, ps.get("features") or {})
    names = {str(r.get("id")): str(r.get("name") or "") for r in ps.get("parts") or [] if r.get("feature")}
    for k, v in out.items():
        if v.get("faces") and names.get(k):
            v["name"] = names[k]
    features = set(ps.get("features") or {})
    for e in entries:
        scale = SCALES.get(str(e.get("ask") or ""))
        if scale is None or _edges_entry(e, features) or _placed_entry(e, features):
            continue                    # (NOTE-xx: "finer at the edges" is sized along the edges - edge_asks)
        for p in [*e.get("parts", []), *e.get("rest_parts", [])]:
            if p in features:
                # an area asked "finer" or "coarser" ("make the mesh finer at the fillets"): its own faces' size
                # halved or doubled (resolve_scales), held on its faces as a sized area is (PLAN-fea-32, -36)
                out.setdefault(p, {"scale": scale, "quote": e.get("quote") or "", "rest": False,
                                   "faces": list((ps.get("features") or {})[p]), "name": names.get(p) or p,
                                   # VER-9: asked on a delivered mesh ("Request a change"): against that mesh
                                   **({"change_of": str(e["change_of"])} if e.get("change_of") else {}),
                                   # VER-18: a spot marked for a second look, and what that look found there
                                   **({k: e[k] for k in _MARKED if k in e} if e.get("marked") else {}),
                                   # NOTE-54: the holes our reading took for "the bolt holes", said with the result
                                   **({"chosen": str(e["chosen"])} if e.get("chosen") else {}),
                                   **({"left": str(e["left"])} if e.get("left") else {})})
            else:
                out.setdefault(p, {"scale": scale, "quote": e.get("quote") or "", "rest": p in e.get("rest_parts", [])})
    for e in entries:
        # VER-mark13: a spot marked by a click - its area is sized in the spot's ball, not on the whole face
        if e.get("spot_m"):
            for p in e.get("parts", []):
                if p in features and p in out:
                    out[p]["spot_m"] = [float(x) for x in e["spot_m"]]
                    if e.get("spot_along"):
                        out[p]["spot_along"] = True               # VER-mark35: along the edge through the spot
    return out


def _spot(v: Mapping) -> dict:
    """VER-mark13 / VER-mark35: the spot an area is sized in, and whether its ask runs along the edge through it."""
    if not v.get("spot_m"):
        return {}
    return {"spot_m": v["spot_m"], **({"spot_along": True} if v.get("spot_along") else {})}


#: NOTE-xx: "finer at/around/near the edges" - the EDGES of the part (every sharp edge), not the whole part: words that
#: name edges with no other place, never an edge length ("min edge 2 mm", "element edge length") or one named edge
#: ("the leading edge", "the trailing edges": a place the parts reader ties)
_EDGES = re.compile(r"\bedges?\b(?!\s*(?:-\s*)?(?:lengths?|sizes?|breaks?|ratio))", re.I)
_NOT_EDGES = re.compile(r"\b(?:leading|trailing|cutting|knife|min(?:imum)?|max(?:imum)?|shortest|longest|element|"
                        r"cell|mesh)\s+edges?\b", re.I)


def names_edges(text: str) -> bool:
    """NOTE-xx: whether the words ask about the part's edges as a kind of place ("fine around all the edges", "refine
    the sharp edges", "finer at the edges please"). Pure."""
    t = str(text or "")
    return bool(_EDGES.search(t)) and not _NOT_EDGES.search(t)


def _edges_entry(e: Mapping, features: set[str]) -> bool:
    """NOTE-xx: a "finer" / "coarser" entry of the parts reading whose words name the edges and that the reader tied
    to whole parts (no area found inside them): it is sized along the part's sharp edges, never as the whole part."""
    parts = [*e.get("parts", []), *e.get("rest_parts", [])]
    # (finer only: "coarser at the edges" has no edge size coarser than the part's own to hold - read as before)
    return (str(e.get("ask") or "") == "refine" and names_edges(str(e.get("quote") or "")) and bool(parts)
            and not any(p in features for p in parts))


def _placed_entry(e: Mapping, features: set[str]) -> bool:
    """NOTE-30: a "finer" entry whose words name a place by its shape ("the trailing edges", "the blade roots") and that
    the reader tied to whole parts: the place is found by geometry (engines/fea_place_words), never the whole part
    made finer (a 3-blade part asked "fine at the roots" was 14 M elements)."""
    from meshpipeline.engines.fea_place_words import places_in
    parts = [*e.get("parts", []), *e.get("rest_parts", [])]
    return (str(e.get("ask") or "") == "refine" and bool(places_in(str(e.get("quote") or ""))) and bool(parts)
            and not any(p in features for p in parts))


def edge_asks(ps: Mapping | None) -> list[dict]:
    """NOTE-xx: the parts reading's asks for finer (or coarser) EDGES - [{"parts", "scale", "quote"}], [] with none."""
    if not ps or ps.get("status") != "used":
        return []
    features = set(ps.get("features") or {})
    return [{"parts": [*e.get("parts", []), *e.get("rest_parts", [])], "scale": SCALES[str(e["ask"])],
             "quote": str(e.get("quote") or "")}
            for e in ps.get("entries") or [] if _edges_entry(e, features)]


#: PLAN-fea-36: "finer" or "coarser" on a whole part with no number - the part's own size halved or doubled, the
#: same one step the flow route's part levels take (engines/snappy/part_levels: one octree level)
SCALES = {"refine": 0.5, "coarsen": 2.0}
#: VER-18: what a marked spot's ask carries from the second look to the result's line (engines/marked_spots)
_MARKED = ("marked", "finding", "marked_where")


def _zone_key(z: Mapping) -> str:
    """The part a zone of the plan belongs to, keyed as engines/fea_plan.user_sized keys it."""
    if z.get("kind") == "part":
        return str(z.get("part") or "")
    head, sep, _tail = str((z.get("faces") or [""])[0]).rpartition("_Face_")
    return head if sep else "Part_1"


def part_of_faces(faces) -> str:
    """The part an area's faces lie in, keyed as the plan's sizes are (Part_1 for a single part)."""
    return _zone_key({"faces": sorted(str(f) for f in faces)[:1]})


def resolve_scales(sizes: Mapping[str, Mapping], zones, *, base_m: float,
                   whole: Mapping[str, Mapping] | None = None) -> dict[str, dict]:
    """PLAN-fea-36: each part asked "finer" or "coarser" with no number as a size band the plan holds
    (engines/fea_plan.user_sized): the part's own size - the whole mesh's size when the notes gave one (`whole`, the
    PLAN-fea-33 entry for that part), else the rules' size for that part - times the scale, and nothing in the part
    raised: what the rules make finer there (walls, rounds, hot spots) stays as fine, so "coarser" never coarsens past
    the accuracy minimums and "finer" never coarsens a feature. Unchanged with no scale."""
    out = {k: dict(v) for k, v in (sizes or {}).items()}
    zs = list(zones or [])
    # VER-19: an area asked finer on the DELIVERED mesh is sized last, against the plan's size there after every other
    # ask (areas asked finer, picked faces, parts' sizes) - the size the last mesh really had there
    changes = [k for k, v in out.items() if v.get("scale") is not None and v.get("faces") and v.get("change_of")]
    for k, v in list(out.items()):
        scale = v.get("scale")
        if scale is None or k in changes:
            continue
        faces = {str(f) for f in v.get("faces") or []}
        if faces:
            # an area (NOTE-6): its own size is the size the plan gives its faces - the finest zone on them (a round's,
            # a hole's), else its part's - halved or doubled; nothing on it raised for "finer"
            own = [z for z in zs if z.get("kind") != "part" and faces & {str(f) for f in z.get("faces") or []}]
            in_part = _zone_key({"faces": sorted(faces)[:1]})
            part = next((float(z["size_m"]) for z in zs if z.get("kind") == "part" and _zone_key(z) == in_part), None)
            given = (whole or {}).get(in_part)
            whole_m = (0.5 * (float(given["min_m"]) + float(given["max_m"])) if given and "min_m" in given
                       else float(part if part is not None else base_m))
            if float(scale) < 1.0:
                # "finer" at an area (Areen, 25 Nov, reading A): finer than the mesh AROUND it - half the size the
                # plan has round the area - never under what the accuracy rules already give it
                out[k] = _finer_area(v, faces, own, around_m=whole_m, scale=float(scale),
                                     yours=bool(given and "min_m" in given))
                continue
            base = min([float(z["size_m"]) for z in own] or [whole_m])
        else:
            own = [z for z in zs if _zone_key(z) == k]
            part = next((float(z["size_m"]) for z in own if z.get("kind") == "part"), None)
            given = (whole or {}).get(k)
            base = (0.5 * (float(given["min_m"]) + float(given["max_m"])) if given and "min_m" in given
                    else float(part if part is not None else base_m))
        target = base * float(scale)
        finest = min([float(z["size_m"]) for z in own] + [target])
        low = min(finest, target)
        out[k] = {"min_m": float(f"{low:.6g}"), "max_m": float(f"{2.0 * target - low:.6g}"), "scale": float(scale),
                  "rule_m": float(f"{base:.6g}"), "quote": v.get("quote") or "", "rest": bool(v.get("rest")),
                  **({"faces": sorted(faces), "name": v.get("name") or k} if faces else {}),
                  **_spot(v)}
    if changes:
        # every other size as the plan holds it: the user's sizes for parts and the whole mesh, and the asks just
        # resolved (an area asked finer at its half, a kept area at the rules' sizes)
        others = {**(whole or {}), **{k: v for k, v in out.items() if k not in changes and "min_m" in v}}
        for k in changes:
            v = out[k]
            faces = {str(f) for f in v.get("faces") or []}
            in_part = _zone_key({"faces": sorted(faces)[:1]})
            part = next((float(z["size_m"]) for z in zs if z.get("kind") == "part" and _zone_key(z) == in_part), None)
            given = (whole or {}).get(in_part)
            whole_m = (0.5 * (float(given["min_m"]) + float(given["max_m"])) if given and "min_m" in given
                       else float(part if part is not None else base_m))
            # VER-9: asked on the DELIVERED mesh ("Request a change"): finer or coarser than what that mesh had at the
            # marked faces - never the mesh round them (reading A is the plan step's)
            out[k] = _changed_area(v, faces, zs, others, in_part=in_part, whole_m=whole_m, scale=float(v["scale"]),
                                   yours=bool(given and "min_m" in given),
                                   floor_m=float((given or {}).get("floor_m") or 0.0))
    return out


def _finer_area(v: Mapping, faces: set[str], own: list, *, around_m: float, scale: float, yours: bool) -> dict:
    """PLAN-fea-36, "finer" at an area with no number (reading A, Areen 25 Nov: "finer than the mesh around it"): the
    target is `scale` (half) times the size round the area (`around_m`: the user's own size for that part or the whole
    mesh, else the plan's size for the part). The size already there is, face by face, the finest the accuracy rules
    put on it (a hot spot's, a round's, a wall's), else the size round it. Every face of the area already at or under
    the target: the area KEEPS the rules' sizes (`kept`) - nothing is refined, by this rule or by the AI
    (fea_ai.apply_zones) - and the user is told so. Else the area gets the target, and what is already finer on it
    keeps its size (engines/fea_plan.user_sized). Only a number the user types goes under the rules' sizes."""
    target = around_m * scale
    per_face = [min([float(z["size_m"]) for z in own if f in {str(x) for x in z.get("faces") or []}] + [around_m])
                for f in sorted(faces)]
    there, there_low = max(per_face), min(per_face)
    kept = there <= target * (1 + 1e-6)
    low = min([float(z["size_m"]) for z in own] + [target])
    return {"min_m": float(f"{low:.6g}"), "max_m": float(f"{(target if kept else 2.0 * target - low):.6g}"),
            "scale": scale, "rule_m": float(f"{there:.6g}"), "target_m": float(f"{target:.6g}"),
            "there_m": float(f"{there:.6g}"), "there_low_m": float(f"{there_low:.6g}"),
            "around_m": float(f"{around_m:.6g}"), "yours": yours, "kept": kept,
            "quote": v.get("quote") or "", "rest": bool(v.get("rest")), "faces": sorted(faces),
            "name": v.get("name") or "", **_chosen(v), **_spot(v)}


def _chosen(v: Mapping) -> dict:
    """NOTE-54: the holes our reading took for "the bolt holes", carried to the result's words."""
    if not v.get("chosen"):
        return {}
    return {"chosen": str(v["chosen"]), **({"left": str(v["left"])} if v.get("left") else {})}


def _changed_area(v: Mapping, faces: set[str], zones: list, whole: Mapping[str, Mapping], *, in_part: str,
                  whole_m: float, scale: float, yours: bool, floor_m: float = 0.0) -> dict:
    """PLAN-fea-36 ON A CHANGE REQUEST (VER-9): the person is looking at the delivered mesh and asks for it finer (or
    coarser) THERE, so the reference is the size the finished run had at the marked faces - its plan there, rebuilt
    from the same payload: the rules' zones held to the user's other sizes as that run held them
    (engines/fea_plan.user_sized), face by face the finest zone on it, else its part's size. The target is that size
    times `scale` (half for "finer", twice for "coarser") at the coarsest marked face; a zone on the area finer than
    the target keeps its size. Nothing else in the plan changes. The accuracy rules set no finer bound of their own;
    the plan's element limit (PLAN-fea-8) is the only one, and the result says what was built there.
    VER-19: `whole` is every OTHER size the plan holds (the parts' and the whole mesh's, and the other areas' asks -
    "finer at the holes" at its half, a picked face's 2 mm), so "the size the last mesh had there" is the size it
    really had (dev, 26 Nov: a 12 mm hole meshed at 1.5 mm by "finer in/around the holes" was read as 3 mm, and the
    "finer" change built 1.5 mm again). `floor_m`: the shortest element the user's sizes allow (their shortest edge);
    a target under it is built at it, and said."""
    from meshpipeline.engines import fea_plan as P

    planned = P.user_sized([dict(z) for z in zones], whole) if whole else [dict(z) for z in zones]
    part_m = next((float(z["size_m"]) for z in planned if z.get("kind") == "part" and _zone_key(z) == in_part),
                  whole_m)
    per_face = [min([float(z["size_m"]) for z in planned
                     if z.get("kind") != "part" and f in {str(x) for x in z.get("faces") or []}] + [part_m])
                for f in sorted(faces)]
    last, last_low = max(per_face), min(per_face)
    target = last * scale
    measured = float(v.get("last_m") or 0.0)
    if measured > 0:
        # VER-mark23: the size the delivered mesh REALLY had there (with_measured), not the rules' plan rebuilt - an AI
        # refinement or a neighbour's size it had is not in the rules. "Finer" is finer than both (half what it had,
        # and never over the rules' own half); "coarser" is the asked step of what it had
        target = min(target, measured * scale) if scale < 1.0 else measured * scale
        last = last_low = measured
    floored = scale < 1.0 and floor_m > 0 and target < floor_m * (1 - 1e-9)
    if floored:
        # never coarser than it was: a spot already at or under the floor keeps its size
        target = min(floor_m, last)
    t = float(f"{target:.6g}")
    return {"min_m": t, "max_m": t, "scale": scale, "change_of": str(v.get("change_of") or ""),
            **({"floor_m": float(f"{floor_m:.6g}")} if floored else {}),
            "rule_m": float(f"{last:.6g}"), "target_m": t, "there_m": float(f"{last:.6g}"),
            "there_low_m": float(f"{last_low:.6g}"), "around_m": float(f"{whole_m:.6g}"), "yours": yours,
            "kept": False, "quote": v.get("quote") or "", "rest": bool(v.get("rest")), "faces": sorted(faces),
            "name": v.get("name") or "", **{k: v[k] for k in _MARKED if k in v},
            **({"last_measured": True} if measured > 0 else {}),
            **_chosen(v), **_spot(v)}


#: VER-mark23
RULE_MEASURED_LAST = "VER-mark23"


def with_measured(scaled: Mapping[str, Mapping], measure) -> dict:
    """VER-mark23: each place asked finer or coarser on a delivered mesh (`change_of`, with faces) given the size that
    mesh really had there - `measure(job, faces, spot)` in mm (engines/mark_measure.size_at on the job's delivered
    mesh; the spot's ball for a spot asked finer), kept as `last_m`. A place not measured keeps the rules' rebuilt
    size (_changed_area). Changes nothing it is given."""
    out = {}
    for k, v in (scaled or {}).items():
        v = dict(v)
        if measure is not None and v.get("change_of") and v.get("faces") and v.get("scale") is not None:
            spot = v.get("spot_m") if v.get("spot_m") and float(v["scale"]) < 1.0 else None
            try:
                mm = measure(str(v["change_of"]), [str(f) for f in v["faces"]], spot)
            except Exception:  # noqa: BLE001 - not measured: the rules' size, as before
                mm = None
            if mm and float(mm) > 0:
                v["last_m"] = float(mm) / 1000.0
        out[k] = v
    return out


def floor_words(row: Mapping) -> str:
    """VER-19: a spot asked finer held at the user's shortest element size, in a few words ("" when it was not)."""
    if not row.get("floor_mm"):
        return ""
    floor = f"{float(row['floor_mm']):.3g}"
    if float(row["target_mm"]) >= float(row["there_mm"]) * (1 - 1e-6):
        return f", because it is already at your smallest element size of {floor} mm"
    return f", held at your smallest element size of {floor} mm"


def _mm(v_m: float, digits: int = 2) -> str:
    return f"{float(v_m) * 1e3:.{digits}g}"


def finer_outcomes(scaled: Mapping[str, Mapping] | None) -> list[dict]:
    """PLAN-fea-36: what came of each area asked "finer" with no number, from resolve_scales' entries - one row per
    ask: {"id", "name", "quote", "faces", "target_mm" (half the size round it), "there_mm" (the size the accuracy
    rules already give it; "there_low_mm" its finest), "around_mm", "yours" (the size round it is the user's own),
    "changed" (False: it keeps the rules' sizes), "words"}. For the plan's words, the "From your notes" line, the
    asked-against-built row and the plan step's chat. [] with none."""
    out = []
    for k, v in sorted((scaled or {}).items()):
        if not (v.get("faces") and "target_m" in v):
            continue
        row = {"id": k, "name": str(v.get("name") or k), "quote": str(v.get("quote") or ""),
               "faces": list(v.get("faces") or []), "target_mm": float(f"{float(v['target_m']) * 1e3:.4g}"),
               "there_mm": float(f"{float(v['there_m']) * 1e3:.4g}"),
               "there_low_mm": float(f"{float(v['there_low_m']) * 1e3:.4g}"),
               "around_mm": float(f"{float(v['around_m']) * 1e3:.4g}"), "yours": bool(v.get("yours")),
               "changed": not v.get("kept"), "change": bool(v.get("change_of")),
               "coarser": float(v.get("scale") or 0.5) > 1.0,
               **({"marked": int(v["marked"]), "finding": str(v.get("finding") or ""),
                   "where": str(v.get("marked_where") or "")} if v.get("marked") else {}),
               **({"floor_mm": float(f"{float(v['floor_m']) * 1e3:.4g}")} if v.get("floor_m") else {}),
               **({"spot_m": list(v["spot_m"])} if v.get("spot_m") else {}),
               **({"spot_along": True} if v.get("spot_m") and v.get("spot_along") else {}),
               **_chosen(v)}
        row["words"] = finer_words(row)
        out.append(row)
    return out


def finer_words(row: Mapping) -> str:
    """One area's "finer" outcome in plain words (finer_outcomes' row). NOTE-54: holes our reading took for "the
    bolt holes" say so, and that the user may name others."""
    said = _finer_words(row)
    if row.get("chosen") and not row.get("marked"):
        said += (f" We took {row['chosen']} as the holes a bolt would use"
                 + (f"; {row['left']} are as they were" if row.get("left") else "")
                 + " - say if you meant other holes.")
    return said


def _finer_words(row: Mapping) -> str:
    if row.get("change"):
        # VER-9: against the delivered mesh the person was looking at
        hi, lo = float(row["there_mm"]), float(row["there_low_mm"])
        last = f"{_mm(lo * 1e-3)}-{_mm(hi * 1e-3)}" if lo < 0.9 * hi and _mm(lo * 1e-3) != _mm(hi * 1e-3) \
            else _mm(hi * 1e-3)
        if row.get("marked"):
            # VER-18: a spot marked for a second look - what the look found there, and the size before and now
            from meshpipeline.engines.marked_spots import changed_words
            return changed_words(row, last, _mm(float(row["target_mm"]) * 1e-3))
        return (f"You asked for {'coarser' if row.get('coarser') else 'finer'} elements at {row['name']}: the last "
                f"mesh had about {last} mm there; this one has about {_mm(float(row['target_mm']) * 1e-3)} mm"
                + floor_words(row) + ".")
    around = (f"your {float(row['around_mm']):.3g} mm" if row.get("yours")
              else f"the part's {float(row['around_mm']):.3g} mm")
    if row.get("changed"):
        return (f"You asked for finer elements at {row['name']}: the mesh there is now about "
                f"{_mm(float(row['target_mm']) * 1e-3)} mm, half of {around}; what was already finer there keeps its "
                "size.")
    hi, lo = float(row["there_mm"]), float(row["there_low_mm"])
    there = f"{_mm(lo * 1e-3)}-{_mm(hi * 1e-3)}" if lo < 0.9 * hi and _mm(lo * 1e-3) != _mm(hi * 1e-3) else _mm(hi * 1e-3)
    return (f"You asked for finer elements at {row['name']}: the mesh there is already about {there} mm, finer than "
            f"half of {around}, so it keeps that size. Give a size if you want it finer still.")


def settled(scaled: Mapping[str, Mapping] | None) -> dict[str, dict]:
    """AI-fea-1's guard (fea_ai.apply_zones, under fea_ai.SETTLED_KEY in the record): the areas asked "finer" with no
    number, whose sizes this rule settles in code - area id -> {"faces", "words"}. {} with none."""
    return {r["id"]: {"faces": r["faces"], "kept": not r["changed"], "words": r["words"],
                      # VER-mark32: asked on a delivered mesh - the AI's refinements there stay as that mesh had them
                      **({"change": True} if r.get("change") else {})}
            for r in finer_outcomes(scaled)}


def words(ps: Mapping | None) -> list[str]:
    return PW.words(ps)


def told(ps: Mapping | None, req: Mapping | None = None) -> list[str]:
    """What the reading has to tell the user: its words when it tied a phrase to a part, set one aside or was
    unsure of one (or could not be read), or when the notes ask a size in one named place (`req`'s local rows, whose
    row points to these lines) - [] when it read the notes and found no part named in them. Its own words then only
    explain why there was nothing for it, beside the rules' line on the asks they applied ("I found only an
    instruction for 5 elements through the thickness, ..." next to "1 met", fea0162 round 3)."""
    local = any(str(r.get("field") or "") == "local" for r in (req or {}).get("rows") or [] if isinstance(r, Mapping))
    if (ps and ps.get("status") == "used" and not local
            and not (ps.get("entries") or ps.get("dropped") or ps.get("unsure"))):
        return []
    return words(ps)


def decisions(ps: Mapping | None) -> list[dict]:
    """The why-record entries: the shared reading (NOTE-4) and, when sizes came of it, this route's use (AI-fea-9)."""
    out = PW.decisions(ps, stage="fea_ai")
    sized = per_part(list((ps or {}).get("entries") or []))
    if sized:
        out.append({"stage": "fea_ai", "decided": "sizes per part", "value": len(sized), "rule": RULE,
                    "inputs": {"parts": {k: {"min_m": v["min_m"], "max_m": v["max_m"]} for k, v in sized.items()}},
                    "words": "The element sizes the user asked for, part by part; the plan holds every size in those "
                             "parts inside them (PLAN-fea-29)."})
    return out


__all__ = ["CONSUMER", "RULE", "SCALES", "decide", "decisions", "edge_asks", "finer_outcomes", "finer_words", "names_edges",
           "part_of_faces", "part_table",
           "per_part", "resolve_scales", "section", "settled", "sizes_of", "told", "with_measured", "with_picks", "words"]
