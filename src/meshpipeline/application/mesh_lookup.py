"""CHAT-llm13: WHAT THE MESH IS AT A PLACE, for the chat - looked up in the delivered mesh's place index.

The index is built once where the mesh is (engines/place_index) and comes home inside the viewer payload the chat
already reads (application/run_context). A lookup is a dictionary read: it answers in no time on any mesh size.

- `built_at(index, picks)`: the faces the user picked (their chips: Face_k, Part_k_Face_j, or a body Part_k), each
  with its measured numbers; a pick the index does not hold is said as not held, with the nearest face it does hold.
- `overview(index)`: with no pick, the places a question about the mesh usually means - the thinnest walls with their
  counts through them, and the worst faces by each quality measure.
- `planned_at(plan, picks, rows)`: before a run, what the plan holds for the picked faces (the check's plan, made
  before the user's requirements, and the card's rows that name those faces) - said as PLANNED, never as built.

Every number is the index's own (no rounding beyond it, nothing estimated): the chat's number for a place is the
lookup's. Pure functions over plain dicts; never raise.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

RULE = "CHAT-llm13"
#: picks looked up at most per turn, and places listed in an overview
MAX_PICKS = 12
OVERVIEW_N = 3

#: what each part of a lookup means, as the chat is told it (the model reads the numbers with these)
MEANS = {
    "edge_mm": "element edge lengths on that face's surface: [smallest, median, largest] in mm - the median is "
               "the element size there, as the FEA checks measure a face",
    "behind_mm": "edge lengths of the volume elements right behind that face: [smallest, median, largest] in mm",
    "tris": "surface elements on that face", "behind": "volume elements touching that face",
    "quality": "each quality measure over the elements at that face: worst and typical (median), the limit the "
               "result holds it to, low=true when smaller is worse, past_limit = how many elements there are past it "
               "(a CFD wall region: the cell behind each wall face; boundary_limit = checkMesh's own skewness bar on "
               "the boundary, beside the engine's limit inside)",
    "measured_size_mm": "the element size there AS BUILT (the median surface edge, measured on the delivered mesh) - "
                        "the size to say for the place",
    "planned": "what the plan aimed for on that face BEFORE the run and by which rule (planned_size_mm, rule, why) - a "
               "target, not the delivered size; say it as planned only beside the measured size",
    "through_wall": "elements through the wall under that face, the checks' own count (the wall's thickness over the "
                    "median size of the wall's faces together, wall_faces)",
    "per_quarter_turn": "elements per quarter turn round that hole, fillet or notch (radius_mm), the checks' own count "
                        "(a quarter turn of the radius over the measured size); elements_around = a full turn by the "
                        "same rule",
    "rim_edges": "element edges counted round each rim of that hole, fillet or notch on the delivered mesh",
    "walls": "each wall the plan measured: its faces together (the wall lies between them), thickness, measured size, "
             "elements through it (the checks' count), and where",
    "walls_short": "the result's own through-the-wall rows on that face that fell short of their count",
    "bands": "bands of the face where its wall thins towards an edge (edge_with, from_edge_mm): thickness, the "
             "element size there and the elements through it",
    "thin_spots": "thin spots of the wall under that face: where (at_mm), how thick, the element size there and the "
                  "elements through it",
    "next_to": "the faces sharing an edge with it and their median element size in mm",
    "centre_mm": "where the face is (area-weighted middle, mm in the delivered mesh's frame)",
    # STAGE 3: shells and bricks, indexed by smooth region of the drawn surface (engines/place_index_polys)
    "elements": "elements of the drawn surface in that region (quads and trias: plate elements on a shell, hexahedron "
                "faces on a solid of hexahedra)",
    "bricks": "the result's own hexahedron rows for the hexahedra carrying that region's faces: per measure the worst, the "
              "limit and its direction (op), past_limit = hexahedra past it (bricks_measured: how many)",
    "thickness_mm": "the shell's plate thickness on that mid-face (the midsurface's own measure)",
    "matched": "a pick on a shell or hex mesh: the region where the picked face is",
    # STAGE 3b: a CFD mesh's walls, indexed by region (engines/place_index_cfd)
    "face_width_mm": "a CFD wall region: the surface faces' width there (square root of each face's area), "
                     "[smallest, median, largest] in mm - the median is the surface cell size there",
    "first_cell_mm": "a CFD wall region: the height of the wall's first cell, layer or not, [p10, median, p90] in mm "
                     "over its faces (measured on the delivered mesh)",
    "first_layer_mm": "a CFD wall region: the first layer's height where the wall has a layer (area median, mm)",
    "layers": "a CFD wall region: the layers counted on the delivered mesh there - asked (the run's count), mean_found, "
              "the share of the area with all asked (area_with_all_asked) and with any (area_with_any), and "
              "area_by_count {layers: share of the area}",
    "y_plus": "a CFD wall region: y+ at the first cell from the run's own viscous length - the share of the area "
              "resolved / buffer / band / over and the median; there is none when the run recorded no viscous length",
    "wall_faces": "a CFD wall region: the mesh's wall faces in it", "patch": "the wall patch the region is on",
}
#: what a pick the index does not hold is said as
NOT_HELD = "the delivered mesh's place index holds no numbers for this pick"
PLANNED_NOTE = ("the run has not made the mesh yet: these are the PLANNED sizes for the picked faces - say them as "
                "planned, never as built. planned_size_mm is THE size at that face - say this one size, with its "
                "reason in a few words (set_by); other_zones_here only counts the coarser zones that also reach the "
                "face and do not set its size - name them only when the user asks what else sizes it; plan_made says "
                "whether the plan holds the user's notes; a requirement of theirs on that face "
                "(your_requirements_here) is what the run will use there when its status is applied")
BUILT_NOTE = ("measured on the delivered mesh at the faces the user picked - these are the numbers for that place; "
              "a number said for it must be one of these")
#: a turn after a run whose message carries no pick and no mark
NO_PLACE = ("no face, body or mark came with this message: nothing on the model was picked with it, so the app does "
            "not know which place words like 'here' or 'this face' mean; a whole-mesh figure is not the number for "
            "a place")


def index_of(viewer: Mapping | None) -> dict | None:
    """The place index a viewer payload carries (application/viewer_payload: inside its `surface`, as the engine's
    viewer hook put it), or None (a run before CHAT-llm13, a shell, a flow mesh, an index that failed)."""
    if not isinstance(viewer, Mapping):
        return None
    surface = viewer.get("surface")
    got = surface.get("place_index") if isinstance(surface, Mapping) else None
    if got is None:
        got = viewer.get("place_index")
    if not (isinstance(got, Mapping) and isinstance(got.get("faces"), Mapping)):
        return None
    out = dict(got)
    # CHAT-N6: the walls the user's typed size held under 2 through (the result's own record, engines/fea_results
    # through_wall.held) - so the wall figures are said as their size held, never as a target missed
    fea = surface.get("fea") if isinstance(surface, Mapping) else None
    tw = fea.get("through_wall") if isinstance(fea, Mapping) else None
    held = tw.get("held") if isinstance(tw, Mapping) else None
    if isinstance(held, Mapping) and held.get("size_mm") and "through_wall_held" not in out:
        out["through_wall_held"] = dict(held)
    return out


def pick_ids(picks: Iterable[Any] | None) -> list[str]:
    """The ids of the picks a message carries ({"id", "label"} chips or bare ids), in order, once each."""
    out: list[str] = []
    for p in picks or ():
        pid = str(p.get("id") or "") if isinstance(p, Mapping) else str(p or "")
        if pid and pid not in out:
            out.append(pid)
    return out[:MAX_PICKS]


def _label(picks: Iterable[Any] | None) -> dict[str, str]:
    return {str(p.get("id")): str(p.get("label") or "") for p in picks or ()
            if isinstance(p, Mapping) and p.get("id") and p.get("label")}


def picked_named(picks: Iterable[Any] | None) -> list[dict]:
    """The picks a message carries as [{"face", "label"?}] - which place was picked, said when no numbers are held."""
    labels = _label(picks)
    return [{"face": pid, **({"label": labels[pid]} if labels.get(pid) else {})} for pid in pick_ids(picks)]


_NUM = re.compile(r"(\d+)$")


def _nearest_name(faces: Mapping, pid: str) -> str:
    """The face the index holds whose name is nearest the pick's (same part, nearest face number), or ""."""
    head, _, tail = pid.rpartition("_")
    m = _NUM.search(tail)
    if not m:
        return ""
    want = int(m.group(1))
    same = [str(n) for n in faces if str(n).rpartition("_")[0] == head and _NUM.search(str(n))]
    if not same:
        return ""
    return min(same, key=lambda n: abs(int(_NUM.search(n).group(1)) - want))  # type: ignore[union-attr]


#: the index kinds grouped by region rather than CAD face (engines/place_index_polys)
POLY_KINDS = ("shell", "brick", "polymesh")
#: a pick is on a region when the region's box is within this share of the mesh's size of where the picked face is
SIG_REACH = 0.05
MATCHED = ("the delivered mesh groups its surface by region, not by CAD face: this is the region where the picked face "
           "is (matched by its centre and area)")


def _sig_mm(pick: Any) -> tuple[list[float], float] | None:
    """Where a picked face is (its centre, mm) and its area (mm2), from the signature the pick carries (metres)."""
    sig = pick.get("sig") if isinstance(pick, Mapping) else None
    try:
        c = [float(v) * 1e3 for v in sig["centroid_m"]][:3]  # type: ignore[index]
        a = float(sig.get("area_m2") or 0.0) * 1e6  # type: ignore[union-attr]
        return (c, a) if len(c) == 3 else None
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _at_sig(index: Mapping, pick: Any) -> tuple[str, bool]:
    """The region of a shell or brick index (engines/place_index_polys) where a picked CAD face is: (name, on it).
    A shell's mid-face named by the picked face (shell.json's pairs) is it exactly; else the region whose box holds the
    picked face's centre, the nearest centre and the closest area winning. ("", False) with nothing to match by."""
    faces = index.get("faces") or {}
    pid = str(pick.get("id") or "") if isinstance(pick, Mapping) else str(pick or "")
    for mid, row in (index.get("mid_faces") or {}).items():
        if pid in (row.get("faces") or ()) and mid in faces:
            return str(mid), True
    got = _sig_mm(pick)
    if not got or not faces:
        return "", False
    c, area = got
    boxes = [f.get("box_mm") for f in faces.values() if len(f.get("box_mm") or ()) == 2]
    if not boxes:
        return "", False
    lo = [min(b[0][i] for b in boxes) for i in range(3)]
    hi = [max(b[1][i] for b in boxes) for i in range(3)]
    diag = max(math.dist(lo, hi), 1e-9)
    best, best_score, best_gap = "", math.inf, math.inf
    for name, f in faces.items():
        gap = _box_gap(f, c)
        cen = f.get("centre_mm") or c
        score = math.dist(cen, c) / diag + gap / diag
        if area > 0 and float(f.get("area_mm2") or 0) > 0:
            score += 0.5 * abs(math.log(float(f["area_mm2"]) / area))
        if score < best_score:
            best, best_score, best_gap = str(name), score, gap
    return best, best_gap <= SIG_REACH * diag


def _together(rows: Sequence[Mapping]) -> dict:
    """Several faces as one place (a body, or several picks): counts summed, the extremes of their sizes and quality."""
    out: dict[str, Any] = {"faces": len(rows),
                           "tris": sum(int(r.get("tris") or r.get("elements") or 0) for r in rows)}
    edges = [r["edge_mm"] for r in rows if len(r.get("edge_mm") or ()) == 3]
    if edges:
        out["edge_mm_range"] = [min(e[0] for e in edges), max(e[2] for e in edges)]
        out["median_edge_mm_by_face"] = sorted(e[1] for e in edges)[:: max(1, len(edges) // 8)][:8]
    worst: dict[str, dict] = {}
    for r in rows:
        for k, q in (r.get("quality") or {}).items():
            low = bool(q.get("low"))
            have = worst.get(k)
            if have is None or (q["worst"] < have["worst"] if low else q["worst"] > have["worst"]):
                worst[k] = {**q, "past_limit": 0}
        for k, q in (r.get("quality") or {}).items():
            worst[k]["past_limit"] = int(worst[k].get("past_limit", 0)) + int(q.get("past_limit") or 0)
    for q in worst.values():
        q.pop("typical", None)
    if worst:
        out["worst_quality"] = worst
    tw = [r["through_wall"] for r in rows if r.get("through_wall") is not None]
    if tw:
        out["thinnest_through_wall"] = min(tw)
    return out


def built_at(index: Mapping | None, picks: Iterable[Any] | None) -> dict:
    """The delivered mesh at the picked places: {"faces": {id: numbers}, "bodies": {id: together}, "not_held": [...]}.
    {} when nothing was picked or there is no index."""
    ids = pick_ids(picks)
    if not ids or not index:
        return {}
    faces = index.get("faces") or {}
    labels = _label(picks)
    out: dict[str, Any] = {"what_this_is": BUILT_NOTE}
    got: dict[str, dict] = {}
    bodies: dict[str, dict] = {}
    missing: list[dict] = []
    for pid in ids:
        if pid in faces:
            got[pid] = {**({"label": labels[pid]} if pid in labels else {}), **dict(faces[pid])}
            continue
        mine = [dict(faces[n]) for n in faces if str(n).startswith(pid + "_")]
        if mine:
            bodies[pid] = {**({"label": labels[pid]} if pid in labels else {}), **_together(mine)}
            continue
        pick = next((p for p in picks or () if isinstance(p, Mapping) and str(p.get("id") or "") == pid), pid)
        region, on = _at_sig(index, pick) if index.get("kind") in POLY_KINDS else ("", False)
        if region and on:
            # STAGE 3: a shell or brick mesh is indexed by region - the region where the picked face is
            got[pid] = {**({"label": labels[pid]} if pid in labels else {}), **dict(faces[region]),
                        "matched": {"region": region, "how": MATCHED}}
            continue
        near = region or _nearest_name(faces, pid)
        missing.append({"pick": labels.get(pid) or pid, "why": NOT_HELD,
                        **({"nearest_held": near, "nearest_numbers": dict(faces[near])} if near else {})})
    if got:
        out["faces"] = got
        if len(got) > 1:
            out["picked_faces_together"] = _together(list(got.values()))
    if bodies:
        out["bodies"] = bodies
    if missing:
        out["not_held"] = missing
    out["means"] = MEANS
    return out


#: said with the whole mesh's through-the-wall figure when no row of the index is that wall
WALL_NOT_PLACED = ("place not held: no wall in this index carries this figure - say the figure and say plainly that "
                   "where that wall is is not known here (\"place not held\"); never name a face or a place for it")

def _wall_words(faces: Sequence[Any]) -> str:
    """A wall of the index said by its faces: between two or more, under one."""
    names = [str(f) for f in faces]
    if len(names) >= 2:
        return "the wall between " + " and ".join(names)
    return f"the wall under {names[0]}" if names else "a wall"


#: CHAT-N6: how a wall the user's typed size held is told after the run
WALL_HELD_BUILT_NOTE = ("the user typed this size and it was HELD on the thin walls as they asked (their size, not "
                        "ours): fewer than 2 elements through them is what their size gives, not a target this run "
                        "missed. Say their size was held and the measured count it gives there; never call 2 a target, "
                        "the aim or a miss. planned_through_wall is the plan's figure at the plan's thinnest spot - say "
                        "it only as planned. To refine them they can say: ")


def held_said(held: Mapping) -> dict:
    """CHAT-N6: the walls the user's typed size held, as the chat is told them after the run. Pure."""
    from meshpipeline.engines import fea_plan as FR
    out = {"your_size_mm": held.get("size_mm"), "walls_held": held.get("walls"),
           **({"planned_through_wall": held["through"], "planned_at_wall_mm": held.get("thickness_mm")}
              if held.get("through") else {}),
           "what_this_is": WALL_HELD_BUILT_NOTE + f'"{FR.WALL_ELEMENTS} elements through the thin walls"'}
    return {k: v for k, v in out.items() if v not in (None, "", [])}


def overview(index: Mapping | None, n: int = OVERVIEW_N) -> dict:
    """With no pick: the thinnest walls (count through them, where) and the worst faces by each quality measure.
    {} with no index."""
    if not index:
        return {}
    faces = index.get("faces") or {}
    if index.get("walls"):
        # the checks' own walls: the wall lies between its faces, said together with its count (one row, one place)
        walls = [{"faces": w.get("faces"), "through_wall": w["through_wall"], "wall_mm": w.get("thickness_mm"),
                  "size_mm": w.get("measured_size_mm"), "at_mm": w.get("at_mm"),
                  "where": _wall_words(w.get("faces") or ())}
                 for w in index["walls"]]
    else:
        walls = [{"face": str(k), "through_wall": v["through_wall"], "wall_mm": v.get("wall_mm"),
                  "size_mm": (v.get("edge_mm") or [None, None])[1], "at_mm": v.get("centre_mm"),
                  "where": f"the wall under {k}"}
                 for k, v in faces.items() if v.get("through_wall") is not None]
    walls += [{"face": str(k), "through_wall": s["through_wall"], "wall_mm": s.get("thickness_mm"),
               "size_mm": s.get("size_mm"), "at_mm": s.get("at_mm"), "where": f"a thin spot on {k}"}
              for k, v in faces.items() for s in v.get("thin_spots") or ()]
    walls += [{"face": str(k), "through_wall": b["through_wall"], "wall_mm": b.get("thickness_mm"),
               "size_mm": b.get("size_mm"), "at_mm": b.get("at_mm"),
               "where": f"a band of {k} along its edge with {b.get('edge_with')}, "
                        f"{(b.get('from_edge_mm') or [0, 0])[0]}-{(b.get('from_edge_mm') or [0, 0])[1]} mm from it"}
              for k, v in faces.items() for b in v.get("bands") or ()]
    walls.sort(key=lambda w: w["through_wall"])
    out: dict[str, Any] = {}
    if walls:
        out["thinnest_walls"] = walls[:n]
    short = [{"face": str(k), **w} for k, v in faces.items() for w in v.get("walls_short") or ()]
    if short:
        out["walls_short_of_their_count"] = sorted(short, key=lambda w: w.get("elements") or 0)[:n]
    if index.get("through_wall"):
        whole = dict(index["through_wall"])
        least = whole.get("min")
        # CHAT-llm13 (dev, 11 Dec, db73348c: "0.86 elements through the wall" said with no place): the checks' OWN row
        # for the figure - it is that number, on its face (a thin spot, a band) - else the index's wall between its
        # faces, else the checks' wall row on its face
        own = [w for w in short if isinstance(least, (int, float)) and isinstance(w.get("elements"), (int, float))
               and abs(float(w["elements"]) - least) <= 0.015]
        there = [w for w in walls if isinstance(least, (int, float)) and abs(float(w["through_wall"]) - least) <= 0.015]
        if own and (own[0].get("spot") or own[0].get("band") or not there):
            # a thin spot or a band is the checks' own place; a wall the index also holds is said between its faces
            w = own[0]
            kind = ("a thin spot on " if w.get("spot") else
                    "a band along an edge of " if w.get("band") else "the wall at ")
            whole["where"] = f"{kind}{w['face']}" + (
                f", {w['from_edge_mm'][0]}-{w['from_edge_mm'][1]} mm from the edge" if w.get("from_edge_mm") else "")
            whole["face"] = w["face"]
            whole["wall_mm"] = w.get("thickness_mm")
            whole["at_mm"] = (faces.get(w["face"]) or {}).get("centre_mm")
        elif there:
            # the result's figure WITH its place, in the same row: where in words with the face named, the wall's own
            # thickness and the size there (dev, 11 Dec, 61b1cb74: "a thin spot on the face" with no face was said as
            # "the thinnest wall", no place)
            w = there[0]
            whole["where"] = w["where"]
            for key, val in (("face", w.get("face")), ("faces", w.get("faces")), ("wall_mm", w.get("wall_mm")),
                             ("size_mm", w.get("size_mm")), ("at_mm", w.get("at_mm"))):
                if val not in (None, "", [], ()):
                    whole[key] = val
        else:
            whole["where"] = WALL_NOT_PLACED
        held = index.get("through_wall_held")
        if isinstance(held, Mapping) and held.get("size_mm"):
            # CHAT-N6: the user's own size held on the walls - the rule's 2 is not this run's target
            whole.pop("needed", None)
            whole["your_size_held"] = held_said(held)
        out["through_wall_whole_mesh"] = whole
    held = index.get("through_wall_held")
    if isinstance(held, Mapping) and held.get("size_mm") and out.get("walls_short_of_their_count"):
        # the walls under 2 through ARE the walls their size held: never listed as short of a count this run aimed at
        out["walls_under_2_at_your_size"] = [{k: v for k, v in w.items() if k not in ("needed", "ok")}
                                             for w in out.pop("walls_short_of_their_count")]
    worst: dict[str, list[dict]] = {}
    keys = {k for v in faces.values() for k in (v.get("quality") or {})}
    for key in sorted(keys):
        rows = [(str(f), v["quality"][key]) for f, v in faces.items() if key in (v.get("quality") or {})]
        low = bool(rows[0][1].get("low")) if rows else False
        rows.sort(key=lambda fq: fq[1]["worst"], reverse=not low)
        worst[key] = [{"face": f, "worst": q["worst"], "typical": q["typical"], "limit": q["limit"],
                       "past_limit": q["past_limit"]} for f, q in rows[:n]]
    if worst:
        out["worst_faces_by_measure"] = worst
    if index.get("bricks"):
        # STAGE 3: the result's own brick rows for the whole mesh, and the regions holding each worst brick
        out["bricks_whole_mesh"] = dict(index["bricks"])
        by: dict[str, list[dict]] = {}
        for key, whole in index["bricks"].items():
            rows = [(str(f), v["bricks"][key]) for f, v in faces.items() if key in (v.get("bricks") or {})]
            rows.sort(key=lambda fq: fq[1]["worst"], reverse=whole.get("op") != ">=")
            by[key] = [{"region": f, "worst": q["worst"], "past_limit": q["past_limit"]} for f, q in rows[:n]]
        out["worst_regions_by_brick_measure"] = by
    if index.get("kind") == "polymesh":
        # STAGE 3b: a CFD mesh's wall regions - where the layers are fewest and the first cell tallest
        regs = [(str(k), v) for k, v in faces.items() if isinstance(v, Mapping)]
        lay = [(k, v) for k, v in regs if isinstance((v.get("layers") or {}).get("mean_found"), (int, float))]
        if lay:
            lay.sort(key=lambda kv: kv[1]["layers"]["mean_found"])
            out["fewest_layers"] = [{"region": k, "centre_mm": v.get("centre_mm"), **v["layers"]} for k, v in lay[:n]]
        tall = [(k, v) for k, v in regs if len(v.get("first_cell_mm") or ()) == 3]
        if tall:
            tall.sort(key=lambda kv: kv[1]["first_cell_mm"][1], reverse=True)
            out["tallest_first_cell"] = [{"region": k, "centre_mm": v.get("centre_mm"),
                                          "first_cell_mm": v["first_cell_mm"]} for k, v in tall[:n]]
            meds = sorted(v["first_cell_mm"][1] for _k, v in tall)
            out["first_cell_over_the_wall_mm"] = [meds[0], meds[len(meds) // 2], meds[-1]]
        for key in ("layers_asked", "layers_not_measured", "y_plus_not_held", "y_plus_from"):
            if index.get(key) not in (None, ""):
                out[key] = index[key]
    if index.get("mid_faces"):
        out["plate_thickness_by_mid_face"] = {k: v.get("thickness_mm") for k, v in index["mid_faces"].items()}
    if out:
        out["what_this_is"] = ("measured on the delivered mesh, place by place (no face was picked): the thinnest "
                               "walls and the worst faces; a pick gives any face's own numbers")
    return out


def _zone_size(z: Mapping) -> float | None:
    try:
        return float(z["size_m"]) * 1e3 if z.get("size_m") else None
    except (TypeError, ValueError):
        return None


def planned_at(plan: Mapping | None, picks: Iterable[Any] | None, rows: Iterable[Mapping] = (), *,
               all_zones: bool = False) -> dict:
    """Before a run: per picked face, what the plan for the next run puts there - ONE size, the one the mesh will have
    (the finest zone reaching the face, else the base size), and what sets it (CHAT-N5: "0.4418 mm ... Other planned
    sizing checks there are: Hole curvature 0.589 mm, Junction 0.9159 mm, Section 1.0723 mm, Wall 3.2167 mm" - every
    zone said for a one-size question); the other zones reaching it are listed only with `all_zones` (asked for) -
    and the card's rows naming that face (the user's requirement, its status). {} with no pick."""
    ids = pick_ids(picks)
    if not ids:
        return {}
    labels = _label(picks)
    plan = plan if isinstance(plan, Mapping) else {}
    base = float(plan["base_size_m"]) * 1e3 if plan.get("base_size_m") else None
    zones = [z for z in plan.get("zones") or () if isinstance(z, Mapping)]
    req = [r for r in rows or () if isinstance(r, Mapping)]
    out: dict[str, Any] = {}
    for pid in ids:
        here = [z for z in zones if pid in [str(f) for f in z.get("faces") or ()]
                or any(str(f).startswith(pid + "_") for f in z.get("faces") or ())]
        here.sort(key=lambda z: _zone_size(z) or float("inf"))
        sized = [s for s in (_zone_size(z) for z in here) if s]
        row: dict[str, Any] = {**({"label": labels[pid]} if pid in labels else {})}
        if here:
            # CHAT-F4: the zones reaching the face, finest first - the FIRST is the one the mesher holds there;
            # CHAT-N5: that one is said (its count through a wall or round it too); the rest only when asked
            first = _zone_row(here[0])
            row["set_by"] = {k: first[k] for k in ("kind", "rule", "why", "wall_mm", "planned_through_wall", "radius_mm",
                                                   "planned_per_quarter_turn") if k in first}
            if all_zones:
                row["plan_zones"] = [{"kind": str(z.get("kind") or ""),
                                      **({"size_mm": round(s, 4)} if (s := _zone_size(z)) else {}),
                                      **({"rule": str(z["rule"])} if z.get("rule") else {}),
                                      **({"why": str(z["why"])[:200]} if z.get("why") else {})} for z in here[:6]]
            elif len(here) > 1:
                row["other_zones_here"] = len(here) - 1
        if sized:
            row["planned_size_mm"] = round(min(sized), 4)
            row["planned_size_is"] = (f"the size at this face: the finest zone reaching it ({here[0].get('kind')}) - "
                                      "the mesher holds the finest size over a face; the coarser zones listed "
                                      "do not apply on it")
        elif base:
            row["planned_size_mm"] = round(base, 4)
            row["planned_from"] = "the plan's overall size (no zone of the plan is on this face)"
        if row.get("planned_size_mm"):
            # CHAT-N8: the size and why, in the size map's own words for this face (application/plan_sizes.line) - the
            # chat, the Sizes view and the card say one size and one reason
            from meshpipeline.application import plan_sizes
            row["size_and_why"] = plan_sizes.line(row["planned_size_mm"], here[0] if sized else None, plan)
        mine = [r for r in req if pid in [str(i) for i in ((r.get("target") or {}).get("ids") or ())]]
        if mine:
            row["your_requirements_here"] = [{k: r[k] for k in ("what", "status", "why") if r.get(k)} for r in mine[:4]]
        if len(row) > (1 if pid in labels else 0):
            out[pid] = row
    if not out:
        return {}
    return {"what_this_is": PLANNED_NOTE, "faces": out, **_plan_basis(plan)}


#: CHAT-F4: what the plan's sizes were made with, said beside them
WITH_NOTES = ("this plan is the one the run would make with the user's notes as they stand (their sizes applied: "
              "every size held to the size they typed for the whole part, a curve or a hole finer only where it must "
              "be to build valid)")
BEFORE_NOTES = ("this plan is the check's own sizing, made BEFORE the user's notes were costed: a size they typed for "
                "the whole part is not in these numbers yet - the run holds every size to it (a curve or a hole finer "
                "only where it must be to build valid); say the planned sizes as the check's, and that their size "
                "will hold them")


#: CHAT-N5: the check's plan when the user typed nothing for it to hold
NO_NOTES = "this plan is the part check's own: the user has typed nothing that changes its sizes"


def _plan_basis(plan: Mapping) -> dict:
    """CHAT-F4: the plan's basis for the words - with the notes (and their whole-part size), or before them. Pure."""
    if plan.get("no_notes"):
        return {"plan_made": NO_NOTES}
    if plan.get("with_your_notes"):
        whole = plan.get("whole_mm")
        return {"plan_made": WITH_NOTES,
                **({"your_whole_part_size_mm": whole} if isinstance(whole, (list, tuple)) and whole else {})}
    return {"plan_made": BEFORE_NOTES}


#: CHAT-F4: the plan with the user's notes, kept beside the check by the worker's costing (application/plan_cost)
NOTES_PLAN_FILE = "fea_plan_with_notes.json"


def notes_plan(session_id: str) -> dict:
    """CHAT-F4: the plan the run would make with the user's notes as they stand (application/plan_cost, kept when the
    latest reading of the notes was costed), marked `with_your_notes`; {} when none is kept for the latest reading
    (a newer reading not costed yet, or none). Never raises."""
    try:
        import json

        from meshpipeline.application import part_matches as PM
        from meshpipeline.application.geometry_check import check_object_key
        from meshpipeline.contracts.object_storage import get_object_store
        got = json.loads(get_object_store().get_bytes(object_key=check_object_key(session_id, NOTES_PLAN_FILE)))
        reading = PM._read(session_id, PM.MATCHES) or {}
        if (not isinstance(got, dict) or not got.get("zones") or reading.get("status") != "done"
                or not reading.get("cost") or float(got.get("at") or 0) < float(reading.get("at") or 0)):
            return {}
        return {**got, "with_your_notes": True}
    except Exception:  # noqa: BLE001 - none kept
        return {}


def notes_plan_raw(session_id: str) -> dict:
    """The plan last kept with the user's notes, whatever reading it was costed for ({} with none) - for what it
    carries beyond the plan (PLAN-fea-46: the offers the notes took); never the plan the next run meshes. Never
    raises."""
    try:
        import json

        from meshpipeline.application.geometry_check import check_object_key
        from meshpipeline.contracts.object_storage import get_object_store
        got = json.loads(get_object_store().get_bytes(object_key=check_object_key(session_id, NOTES_PLAN_FILE)))
        return got if isinstance(got, dict) else {}
    except Exception:  # noqa: BLE001 - none kept
        return {}


def kept_plan(session_id: str) -> dict:
    """The plan for the next run: the one made with the user's notes (CHAT-F4, `notes_plan`) when the latest reading
    of them is costed, else the check's sizing's (made before the notes), of the size choice the run will take
    (application/fea_check): {} when none is kept. Never raises."""
    with_notes = notes_plan(str(session_id))
    if with_notes:
        return with_notes
    try:
        from meshpipeline.application import fea_check as FC
        got = FC._kept_plans(session_id)
        if not got:
            return {}
        pick = FC.confirmed_plan_choice(session_id) or FC.PLAN_FULL
        plan = got.get(pick) or got.get(FC.PLAN_FULL) or {}
        return dict(plan) if isinstance(plan, Mapping) else {}
    except Exception:  # noqa: BLE001 - nothing planned is said as nothing held
        return {}


#: CHAT-N5 (dev, 12 Dec, exercise_jion, "2 mm on the whole part": "what will the size be here?" at Face 13 got
#: 0.4418 mm "set by the curved blend zone" and four more zones - the check's sizing BEFORE the typed 2 mm, read because
#: the plan with the notes had not landed yet (the check took 6 s, the question came straight after); the mesh holds
#: the typed 2 mm and goes finer only where it must to build valid, 1.18 mm there). EVERY PLAN-STEP LOOKUP BY PLACE
#: READS THE PLAN AS IT WILL BE MESHED WITH THE USER'S NOTES: waited for while their reading or its costing is under
#: way, then said plainly as not worked out yet - never the check's earlier numbers as the plan.
RULE_NEXT_PLAN = "CHAT-N5"
#: how long a lookup waits for the plan with the notes, and how often it looks
PLAN_WAIT_S = 20.0
PLAN_POLL_S = 1.0
#: notes no reading is under way for are waited for this long only (for a reading to start), never PLAN_WAIT_S
UNREAD_GRACE_S = 3.0
#: the notes' state for the plan (notes_state)
NOTES_NONE, NOTES_CURRENT, NOTES_PENDING, NOTES_UNREAD, NOTES_NOT_COSTED, NOTES_UNKNOWN = (
    "none", "current", "pending", "unread", "not_costed", "unknown")
#: CHAT-N8: words typed before the plan was made (before the part check is confirmed) that ask something of the mesh
#: - not taken into any plan yet: they are taken when the check is confirmed
NOTES_TYPED = "typed"
PLAN_PENDING = ("the plan with the user's notes (the sizes they typed) is still being worked out, so no planned size is "
                "held for this place yet: say that plainly - it shows on the plan card in a moment, and they can ask "
                "again - and never give the part check's earlier sizes (made before their notes) as the plan, nor the "
                "size they typed as the size at this place (the plan goes finer where a hole, a curve or a thin wall "
                "needs it to build valid, so the size here is not known until it is worked out)")


def notes_state(session_id: str, session: Any = None) -> str:
    """CHAT-N5: where the plan with the user's notes stands. With `session`: NOTES_NONE (no notes: the check's plan is
    the plan), NOTES_UNREAD (notes the latest reading is not of - a reading is started for them), NOTES_PENDING (being
    read, or costed), NOTES_CURRENT (the reading of the notes as they stand is costed), NOTES_NOT_COSTED (read, and no
    cost could be worked out). Without one, the same from the latest reading alone (NOTES_UNKNOWN with none). Never
    raises (NOTES_UNKNOWN)."""
    try:
        from meshpipeline.application import part_matches as PM
        sid = str(session_id)
        stored = PM._read(sid, PM.MATCHES) or {}
        if session is not None:
            notes = PM.notes_of(getattr(session, "user_notes", None), getattr(session, "request_txt", None))
            if not notes.strip():
                # CHAT-N8: words typed before the plan was made are not notes yet - they are not in any plan's sizes
                return NOTES_TYPED if typed_not_taken(session) else NOTES_NONE
            from meshpipeline.application.geometry_check import read_check
            seen = PM.parts_seen(read_check(sid)) or PM.NOTES_ONLY
            if stored.get("key") != PM.key_of(notes, seen["table"]):
                return NOTES_UNREAD
        elif not stored:
            return NOTES_UNKNOWN
        status = str(stored.get("status") or "")
        if status == "reading":
            return NOTES_PENDING
        if status != "done":
            return NOTES_UNREAD
        if stored.get("cost"):
            return NOTES_CURRENT
        # CHAT-N8: read while the part was still being sized - costed again when the sizing lands, never "not costed"
        return NOTES_PENDING if stored.get("cost_pending") or PM.waits_for_sizing(stored, sid) else NOTES_NOT_COSTED
    except Exception:  # noqa: BLE001 - not known: the kept plan as before
        return NOTES_UNKNOWN


def typed_not_taken(session: Any) -> bool:
    """CHAT-N8: whether the user typed words that ask something of the mesh (a size, a count, finer here...) on a part
    whose check is stored, before the intake made the plan from them - the request not submitted yet (and no run
    dispatched), so none of them is a note the plan holds. A plan shown now is the check's own, made without them.
    CHAT-N10: that holds from the upload until the intake submits - confirming the check writes no notes
    (application/geometry_confirmation): the intake's turn after it keeps them, so between the confirm and that
    turn the words are still only typed. Never raises."""
    try:
        if getattr(session, "request_txt", None) or getattr(session, "job_id", None) is not None:
            return False
        from meshpipeline.application.geometry_check import read_check
        if not isinstance(read_check(str(getattr(session, "id", "") or "")), Mapping):
            return False
        from meshpipeline.agents.intake.flow import route_answer_asks_more
        from meshpipeline.contracts.user_notes import _ASKS_SIZE, system_written
        for m in getattr(session, "messages", None) or ():
            if not isinstance(m, Mapping) or m.get("role") != "user" or m.get("_synthetic"):
                continue
            text = str(m.get("content") or "")
            if system_written(text):
                continue
            if _ASKS_SIZE.search(text) or route_answer_asks_more(text):
                return True
        return False
    except Exception:  # noqa: BLE001 - not known: nothing typed
        return False


async def next_run_plan(session_id: str, *, session: Any = None, wait_s: float | None = None) -> dict:
    """CHAT-N5: THE PLAN AS THE NEXT RUN WILL MESH IT. The plan with the user's notes when it is there; the check's own
    when they typed nothing (marked `no_notes`), or when their reading has no cost (said as made before the notes,
    as kept_plan marks it); while the notes are being read or costed, waited for up to `wait_s` (PLAN_WAIT_S) and then
    {"pending": NOTES_PENDING} - never the check's earlier plan said as this one. Never raises."""
    import asyncio
    import time
    wait = PLAN_WAIT_S if wait_s is None else float(wait_s)
    t0 = time.monotonic()
    under_way = False
    while True:
        state = await asyncio.to_thread(notes_state, session_id, session)
        under_way = under_way or state == NOTES_PENDING
        if state == NOTES_TYPED:
            # CHAT-N8: nothing works them out until the check is confirmed: never waited for
            return {"pending": NOTES_TYPED}
        if state == NOTES_NONE:
            plan = await asyncio.to_thread(kept_plan, session_id)
            return {**plan, "no_notes": True} if plan else {}
        if state in (NOTES_NOT_COSTED, NOTES_UNKNOWN):
            return await asyncio.to_thread(kept_plan, session_id)
        if state == NOTES_CURRENT:
            # the costing keeps the plan with the notes BEFORE it marks the reading costed (application/plan_cost): a
            # costed reading with none kept has none to come (a shell's count) - the kept plan, marked as before them
            plan = await asyncio.to_thread(notes_plan, session_id)
            return plan or await asyncio.to_thread(kept_plan, session_id)
        if time.monotonic() - t0 >= (wait if under_way else min(wait, UNREAD_GRACE_S)):
            return {"pending": state}
        await asyncio.sleep(PLAN_POLL_S)


#: the plan's own numbers on the thinnest wall (planned_thinnest_wall) - not said while the plan is worked out
_WALL_PLAN_KEYS = ("planned_size_mm", "planned_through_wall", "needed", "held_by_your_size", "rules_size_mm", "warning")


def wall_while_pending(wall: Mapping | None) -> dict:
    """CHAT-N5: the thinnest wall while the plan with the notes is worked out: where it is and how thick (the part's
    own measure, true whatever the plan) - the plan's numbers on it dropped, and said as not held yet. Pure."""
    if not isinstance(wall, Mapping):
        return {}
    if not any(k in wall for k in _WALL_PLAN_KEYS):
        return dict(wall)
    out = {k: v for k, v in wall.items() if k not in _WALL_PLAN_KEYS and k != "what_this_is"}
    return {**out, "planned": PLAN_PENDING}


async def delivered_index(job_id: str, *, reader=None) -> dict | None:
    """The place index of a job's delivered mesh, or None. `reader` (tests): async job_id -> (job, viewer payload).
    Never raises."""
    if not job_id:
        return None
    try:
        if reader is None:
            from meshpipeline.application.run_context import _read as reader
        _job, viewer = await reader(str(job_id))
        return index_of(viewer)
    except Exception:  # noqa: BLE001 - no index: nothing built is said
        return None


async def at_plan_step(session_id: str, picks: Iterable[Any] | None, rows: Iterable[Mapping] = (), *,
                       job_id: str = "", reader=None, session: Any = None, plan: Mapping | None = None) -> dict:
    """The facts for a pick at the plan step: what is PLANNED there and, when a run has delivered a mesh already, what
    that mesh IS there. `session` (CHAT-N5): the plan is the one with the user's notes as they stand, waited for while
    it is worked out (next_run_plan); `plan`: that plan, already had. {} with no pick. Never raises."""
    if not pick_ids(picks):
        return {}
    import asyncio
    out: dict[str, Any] = {}
    if plan is None and session_id:
        plan = (await next_run_plan(session_id, session=session) if session is not None
                else await asyncio.to_thread(kept_plan, session_id))
    if isinstance(plan, Mapping) and plan.get("pending"):
        planned: dict = {"not_held": PLAN_PENDING, "picked": picked_named(picks)}
    else:
        planned = planned_at(plan, picks, rows) if plan else {}
    if planned:
        out["planned_for_the_next_run"] = planned
    built = built_at(await delivered_index(job_id, reader=reader), picks) if job_id else {}
    if built:
        out["in_the_mesh_delivered_last"] = built
    return out


def _box_gap(row: Mapping, at: Sequence[float]) -> float:
    """How far a point is from a face's box (0 inside it), in mm; inf with no box."""
    box = row.get("box_mm")
    if not box or len(box) != 2:
        return float("inf")
    d = [max(lo - x, 0.0, x - hi) for x, lo, hi in zip(at, box[0], box[1], strict=False)]
    return sum(v * v for v in d) ** 0.5


def near_point(index: Mapping | None, at_mm: Sequence[float], radius_mm: float, n: int = 4) -> dict:
    """The faces at a point (a mark, a hot spot, a place the user named by where it is): every face whose extent comes
    within `radius_mm` of it, nearest first, with its numbers, and the thin spots and bands within reach. {} with no
    index; said as not held when nothing is there, with the nearest face."""
    if not index or not at_mm or len(at_mm) < 3:
        return {}
    faces = index.get("faces") or {}
    at = [float(v) for v in at_mm[:3]]
    r = max(float(radius_mm or 0.0), 0.0)

    def centre_gap(row: Mapping) -> float:
        c = row.get("centre_mm") or [float("inf")] * 3
        return sum((float(a) - float(b)) ** 2 for a, b in zip(at, c, strict=False)) ** 0.5

    ranked = sorted(((str(k), v) for k, v in faces.items()), key=lambda kv: (_box_gap(kv[1], at), centre_gap(kv[1])))
    there = [(k, v) for k, v in ranked if _box_gap(v, at) <= r]
    out: dict[str, Any] = {"at_mm": [round(v, 3) for v in at], "radius_mm": round(r, 3)}
    if not there:
        if ranked:
            k, v = ranked[0]
            out.update(not_held="no face of the delivered mesh comes within that distance of the point",
                       nearest_held=k, nearest_gap_mm=round(_box_gap(v, at), 3), nearest_numbers=dict(v))
        return out
    out["faces_there"] = {k: dict(v) for k, v in there[:n]}
    if len(there) > n:
        out["more_faces_there"] = len(there) - n
    walls = [{"face": k, **w} for k, v in there for w in (*(v.get("thin_spots") or ()), *(v.get("bands") or ()))
             if w.get("at_mm") and sum((float(a) - float(b)) ** 2 for a, b in zip(at, w["at_mm"], strict=False))
             ** 0.5 <= max(r, 1e-9) * 3]
    if walls:
        out["thin_walls_there"] = sorted(walls, key=lambda w: w["through_wall"])[:n]
    out["what_this_is"] = ("measured on the delivered mesh at that point: the faces there (each face's own numbers, "
                           "not the point's alone)")
    return out


#: the kinds of place the plan names (engines/fea_plan zones) a lookup can be asked for by word
KINDS = ("hole", "fillet", "notch", "wall", "wall_spot", "taper", "corner", "round", "relief", "junction", "section",
         "blend", "edge", "area", "mark_spot", "part")


def by_kind(index: Mapping | None, kind: str, n: int = 6) -> dict:
    """The faces the plan made a `kind` of place (the holes, the fillets, the thin walls...), with their numbers -
    smallest median size first. {} when the index holds none of that kind."""
    kind = str(kind or "").strip().lower().rstrip("s")
    kind = {"thin_wall": "wall", "thin_spot": "wall_spot", "spot": "wall_spot", "band": "taper", "hole_wall": "hole",
            "flange": "part"}.get(kind, kind)
    faces = (index.get("faces") or {}) if index else {}
    rounds = [r for r in (index or {}).get("round_places") or () if r.get("kind") == kind]
    if rounds:
        # the checks' own round places: each hole with its faces together, measured size, counts and rim edges
        rounds = sorted(rounds, key=lambda r: r.get("per_quarter_turn") or 0)
        return {"kind": kind, "places": rounds[:n], "how_many": len(rounds),
                "what_this_is": f"measured on the delivered mesh: each {kind} the plan made, its faces together "
                                f"(measured_size_mm is as built; planned_size_mm is the plan's target before the run)"}
    got = [(str(k), v) for k, v in faces.items() if any(z.get("kind") == kind for z in v.get("planned") or ())]
    if not got and index and index.get("kind") in POLY_KINDS and kind in ("hole", "bore", "fillet", "round"):
        # STAGE 3: a shell or brick mesh has no plan zones by face - its round regions are its bores and fillets
        got = [(str(k), v) for k, v in faces.items() if v.get("radius_mm")]
    if not got:
        return {}
    got.sort(key=lambda kv: (kv[1].get("edge_mm") or [0, 0])[1])
    return {"kind": kind, "faces": {k: dict(v) for k, v in got[:n]}, "how_many": len(got),
            "what_this_is": f"measured on the delivered mesh: the faces the plan made a {kind} of place"}


def worst_by(index: Mapping | None, measure: str, n: int = 3) -> dict:
    """The `n` worst faces by one quality measure (or every measure when it is not one the index holds)."""
    seen = overview(index, n=n).get("worst_faces_by_measure") or {}
    key = str(measure or "").strip().lower().replace(" ", "_")
    if key in seen:
        return {"measure": key, "worst_faces": seen[key]}
    return {"worst_faces_by_measure": seen} if seen else {}


def look(index: Mapping | None, where: Mapping | None) -> dict:
    """ONE LOOKUP, as the chat model asks it (the look_up_mesh tool): `where` holds any of faces (ids such as Face_12,
    Part_3_Face_2, or a body Part_3), point_mm + radius_mm, kind (hole, fillet, wall, thin spot...), worst_by (a
    quality measure), or nothing (the overview). Every answer is the index's own numbers. Never raises."""
    try:
        w = dict(where or {})
        if not index:
            return {"not_held": NO_INDEX}
        n = max(1, min(int(w.get("n") or OVERVIEW_N), 12))
        out: dict[str, Any] = {}
        faces = [str(f).strip().replace(" ", "_") for f in (w.get("faces") or ()) if str(f).strip()]
        if faces:
            out["at_faces"] = built_at(index, faces)
        if w.get("point_mm"):
            out["at_point"] = near_point(index, list(w["point_mm"]), float(w.get("radius_mm") or 2.0), n=n)
        if w.get("kind"):
            out["by_kind"] = by_kind(index, str(w["kind"]), n=n) or {
                "not_held": f"the plan made no {w['kind']} of place on this part"}
        if w.get("worst_by"):
            out["worst"] = worst_by(index, str(w["worst_by"]), n=n)
        if not out:
            out["overview"] = overview(index, n=n)
        return out
    except Exception as exc:  # noqa: BLE001 - a lookup that fails is said, never a guess
        return {"not_held": f"the lookup failed ({type(exc).__name__})"}


#: CHAT-llm13: what a lookup at the plan step is told (before any run: the plan's own numbers, never measured ones)
PLANNED_LOOK_NOTE = ("the run has not made the mesh yet: these are the PLANNED numbers at that place, from the check's "
                     "plan for the next run - say them as planned, never as built. planned_size_mm: the element size "
                     "planned there; planned_through_wall: the wall's thickness over that size (the plan's rule asks "
                     "at least `needed`); planned_per_quarter_turn: a round place's radius over that size, a quarter "
                     "of the way round")
#: said when the plan holds nothing for the place asked
NO_PLAN = ("no plan is held for this part yet (the part check has not sized it): there are no planned numbers to look up "
           "- say so")


def _zone_row(z: Mapping) -> dict:
    """One plan zone in the chat's words: kind, faces, planned size and, for a wall or a round place, the count the
    plan gives it there."""
    from meshpipeline.engines import fea_plan as FR
    row: dict[str, Any] = {"kind": str(z.get("kind") or ""), "faces": [str(f) for f in z.get("faces") or ()][:6]}
    size = _zone_size(z)
    if size:
        row["planned_size_mm"] = round(size, 4)
    if z.get("thickness_m"):
        t = float(z["thickness_m"]) * 1e3
        row["wall_mm"] = round(t, 4)
        if size:
            row["planned_through_wall"] = round(t / size, 2)
            row["needed"] = float(z.get("wall_elements") or FR.WALL_ELEMENTS)
    if z.get("radius_m"):
        r = float(z["radius_m"]) * 1e3
        row["radius_mm"] = round(r, 4)
        if size:
            row["planned_per_quarter_turn"] = round(FR.QUARTER * r / size, 2)
            row["needed_per_quarter"] = float(z.get("per_quarter") or FR.HOT_SPOT_PER_QUARTER)
    if isinstance(z.get("at_m"), (list, tuple)) and len(z["at_m"]) == 3:
        row["at_mm"] = [round(float(v) * 1e3, 2) for v in z["at_m"]]
    if z.get("rule"):
        row["rule"] = str(z["rule"])
    if z.get("why"):
        row["why"] = str(z["why"])[:200]
    return row


#: CHAT-F3: how the plan's thinnest wall is told at the plan step
PLAN_WALL_NOTE = ("the thinnest wall the plan holds, from the check's own measure of the part at that spot (rays across "
                  "the wall there - finer than the part panel's wall rays): its face, its thickness and the planned "
                  "count through it. Say this place when asked about the thinnest wall, as planned, never as built")


#: PLAN-fea-45: how a wall the user's typed size holds is told at the plan step
PLAN_WALL_HELD_NOTE = ("the size you typed holds on this wall too (it is your size, not ours): the elements there are "
                       "that size, so fewer than our 2 go through it. Say it as a warning before the run, with the way "
                       "to get the finer size there; never say the rules' finer size as what will be built")


def planned_thinnest_wall(plan: Mapping | None, held: Mapping | None = None) -> dict:
    """CHAT-F3 (dev, 11 Dec, exercise_jion at 2 mm): the plan step said "the 2 mm thinnest wall would have about 1
    element" - the part panel's wall rays (2 mm) - while the plan holds a 1.68 mm thin spot on Face_7. The plan's
    thinnest wall (wall, thin spot or taper zone, by thickness): {"mm", "where", "face", "at_mm", "planned_size_mm",
    "planned_through_wall", "needed", "what_this_is"}; {} when the plan holds none.
    PLAN-fea-45 (dev, 12 Dec: "2 mm on the whole part" - the chat said 0.7603 mm and 2 through at Face_7, the mesh was
    built at 2 mm): a wall the user's typed size holds coarser - marked so in the plan (`crossed`, engines/fea_plan.
    user_sized), or `held` (fea_plan.held_walls of the plan the notes were costed with) when this plan was made
    before the notes - is said at the size held and the count it gives, with "held_by_your_size", "rules_size_mm" and
    the warning. Pure."""
    try:
        zones = [z for z in (plan or {}).get("zones") or () if isinstance(z, Mapping)
                 and str(z.get("kind") or "") in ("wall", "wall_spot", "taper") and z.get("thickness_m")]
        if not zones:
            return {}
        z = min(zones, key=lambda q: float(q["thickness_m"]))
        row = _zone_row(z)
        faces = row.get("faces") or []
        what = {"wall_spot": "a thin spot on ", "taper": "a band of "}.get(str(z.get("kind")), "the wall under ")
        out = {"mm": row.get("wall_mm"), "where": what + (" and ".join(faces[:2]) or "the part"),
               **({"face": faces[0]} if faces else {}),
               **{k: row[k] for k in ("at_mm", "planned_size_mm", "planned_through_wall", "needed") if k in row},
               "what_this_is": PLAN_WALL_NOTE}
        from meshpipeline.engines import fea_plan as FR
        mine = FR.held_walls([z])
        if mine is not None:
            mine["walls"] = int((FR.held_walls(zones) or mine)["walls"])     # every wall held, said with it
        if mine is None and isinstance(held, Mapping) and held.get("size_mm") and not (plan or {}).get("with_your_notes"):
            # a plan made before the notes: the size the notes hold the walls at, from the plan they were costed with
            size = float(held["size_mm"])
            if row.get("planned_size_mm") and float(row["planned_size_mm"]) < size * (1 - 1e-6) and row.get("wall_mm"):
                t = float(row["wall_mm"])
                mine = {**dict(held), "thickness_mm": t, "size_mm": size, "through": round(t / size, 2),
                        "rules_size_mm": row["planned_size_mm"], **({"faces": faces[:4]} if faces else {})}
        if mine:
            out.update(planned_size_mm=round(float(mine["size_mm"]), 4),
                       planned_through_wall=round(float(mine["through"]), 2), held_by_your_size=True,
                       needed=float(FR.WALL_ELEMENTS),          # (the rule's count; the held one is planned_through_wall)
                       **({"rules_size_mm": round(float(mine["rules_size_mm"]), 4)} if mine.get("rules_size_mm") else {}),
                       warning=FR.held_walls_words(mine), what_this_is=f"{PLAN_WALL_NOTE}. {PLAN_WALL_HELD_NOTE}")
        return out
    except Exception:  # noqa: BLE001 - no place said
        return {}


def costed_held_walls(session_id: str) -> dict | None:
    """PLAN-fea-45: the walls the latest costed reading of the notes holds under 2 through (the plan facts' own
    `thin_walls_held`, application/plan_cost.plan_facts); None with none. Never raises."""
    try:
        from meshpipeline.application import part_matches as PM
        reading = PM._read(str(session_id), PM.MATCHES) or {}
        plan = ((reading.get("cost") or {}).get("after") or {}).get("plan") or {}
        got = plan.get("thin_walls_held")
        return dict(got) if isinstance(got, Mapping) and got.get("size_mm") else None
    except Exception:  # noqa: BLE001 - none said
        return None


def _kind_word(kind: str) -> str:
    kind = str(kind or "").strip().lower().replace(" ", "_").rstrip("s")
    return {"thin_wall": "wall", "thin_spot": "wall_spot", "spot": "wall_spot", "band": "taper", "hole_wall": "hole",
            "flange": "part", "thinnest_wall": "wall"}.get(kind, kind)


def planned_look(plan: Mapping | None, where: Mapping | None, *, rows: Iterable[Mapping] = (),
                 names: Mapping[str, str] | None = None, face_at_mm: Any = None) -> dict:
    """ONE LOOKUP AT THE PLAN STEP (look_up_mesh before a run): the same places as `look` - faces or a body (its id or
    the name the user sees, `names` {id: name}), a point in mm (`face_at_mm(point) -> face id or None`, the part's
    face map), a kind of place, or nothing (the thinnest planned walls and the tightest round places) - answered
    from the check's plan for the next run. Pure but for `face_at_mm`; never raises."""
    try:
        w = dict(where or {})
        if not isinstance(plan, Mapping) or not plan:
            return {"not_held": NO_PLAN}
        n = max(1, min(int(w.get("n") or OVERVIEW_N), 12))
        zones = [z for z in plan.get("zones") or () if isinstance(z, Mapping)]
        base = float(plan["base_size_m"]) * 1e3 if plan.get("base_size_m") else None
        out: dict[str, Any] = {"what_this_is": PLANNED_LOOK_NOTE, **_plan_basis(plan)}
        if base:
            out["planned_base_size_mm"] = round(base, 4)
        ids = [str(f).strip().replace(" ", "_") for f in (w.get("faces") or ()) if str(f).strip()]
        body = str(w.get("body") or "").strip()
        if body:
            by_name = {str(v).casefold(): k for k, v in (names or {}).items()}
            ids.append(by_name.get(body.casefold(), body.replace(" ", "_")))
        if w.get("point_mm") and face_at_mm is not None:
            hit = face_at_mm([float(v) for v in list(w["point_mm"])[:3]])
            out["at_point"] = ({"face": hit} if hit else
                               {"not_held": "no face of the part is at that point"})
            if hit:
                ids.append(str(hit))
        if ids:
            got = planned_at(plan, [{"id": i} for i in ids], rows, all_zones=bool(w.get("all_zones")))
            out["at_faces"] = got.get("faces") if got else {
                "not_held": "the plan names none of these faces or bodies: " + ", ".join(ids[:6])}
            mine = [z for z in zones if any(str(f) in ids or any(str(f).startswith(i + "_") for i in ids)
                                            for f in z.get("faces") or ())]
            # CHAT-N5: the governing zone's count is on the face's own row (set_by); every zone's only when asked
            counted = [_zone_row(z) for z in mine if (z.get("thickness_m") or z.get("radius_m"))
                       and w.get("all_zones")]
            if counted:
                out["counts_there"] = counted[:n]
        if w.get("kind"):
            kind = _kind_word(str(w["kind"]))
            mine = [_zone_row(z) for z in zones if str(z.get("kind") or "") == kind]
            if kind == "wall":
                mine += [_zone_row(z) for z in zones if str(z.get("kind") or "") in ("wall_spot", "taper")]
            if kind in ("wall", "wall_spot", "taper"):
                # CHAT-F3: a wall is asked for as "the thinnest": by its thickness first (every thin spot is planned at
                # the same 2 through it, so the count alone put the 1.68 mm spot behind 2 mm walls)
                mine.sort(key=lambda r: (r.get("wall_mm") is None, r.get("wall_mm") or 0.0,
                                         r.get("planned_through_wall") or 0.0))
            else:
                mine.sort(key=lambda r: (r.get("planned_per_quarter_turn") is None,
                                         r.get("planned_per_quarter_turn") or 0.0, r.get("planned_size_mm") or 0.0))
            out["by_kind"] = ({"kind": kind, "places": mine[:n], "how_many": len(mine)} if mine else
                              {"not_held": f"the plan made no {w['kind']} of place on this part"})
        if not ids and not w.get("kind") and not w.get("point_mm"):
            walls = sorted((_zone_row(z) for z in zones if z.get("thickness_m")),
                           key=lambda r: (r.get("wall_mm") or 0.0, r.get("planned_through_wall") or 0.0))
            rounds = sorted((_zone_row(z) for z in zones if z.get("radius_m")),
                            key=lambda r: r.get("planned_per_quarter_turn") or 0.0)
            sizes = sorted(s for s in (_zone_size(z) for z in zones) if s)
            out["overview"] = {**({"thinnest_walls": walls[:n]} if walls else {}),
                               **({"tightest_round_places": rounds[:n]} if rounds else {}),
                               **({"finest_planned_size_mm": round(sizes[0], 4)} if sizes else {})}
        return out
    except Exception as exc:  # noqa: BLE001 - a lookup that fails is said, never a guess
        return {"not_held": f"the lookup failed ({type(exc).__name__})"}



async def plan_step_look(session_id: str, where: Mapping | None, *, rows: Iterable[Mapping] = (),
                         names: Mapping[str, str] | None = None, session: Any = None) -> dict:
    """`planned_look` on the plan for the next run - with the user's notes as they stand (CHAT-N5, next_run_plan:
    waited for while it is worked out, said as not held yet after that) - a point placed by the part's own face map.
    Never raises."""
    import asyncio

    def face_at_mm(at: Sequence[float]) -> str | None:
        from meshpipeline.application import face_pick
        got = face_pick.face_at(str(session_id), [v / 1e3 for v in at])
        return str(got["id"]) if isinstance(got, Mapping) and got.get("id") else None
    try:
        plan = await next_run_plan(str(session_id), session=session) if session_id else {}
        if plan.get("pending"):
            return {"not_held": PLAN_PENDING}
        return await asyncio.to_thread(planned_look, plan, where, rows=rows, names=names, face_at_mm=face_at_mm)
    except Exception as exc:  # noqa: BLE001 - a lookup that fails is said, never a guess
        return {"not_held": f"the lookup failed ({type(exc).__name__})"}

#: what a lookup on a mesh with no place index is told
NO_INDEX = ("this delivered mesh carries no place-by-place numbers (its run came before them, its index could not be "
            "built, or its kind is not indexed yet): only the whole-mesh figures are held - say so, and give the "
            "nearest figure held")


def at_mark(index: Mapping | None, mark: Mapping | None) -> dict:
    """A mark on the delivered mesh (contracts/user_notes VER-mark1: centre and radius in the mesh's metres): the faces
    there with their numbers. {} with no mark or index."""
    if not isinstance(mark, Mapping) or not mark.get("center_m"):
        return {}
    try:
        at = [float(v) * 1e3 for v in list(mark["center_m"])[:3]]
        got = near_point(index, at, max(float(mark.get("radius_m") or 0.0) * 1e3, 0.5))
    except (TypeError, ValueError):
        return {}
    if got and mark.get("ordinal"):
        got["mark"] = int(mark["ordinal"])
    return got


__all__ = ["BUILT_NOTE", "MAX_PICKS", "MEANS", "NOT_HELD", "PLANNED_NOTE", "RULE", "built_at", "index_of",
           "overview", "pick_ids", "planned_at", "kept_plan", "delivered_index", "at_plan_step", "KINDS", "NO_INDEX",
           "at_mark", "by_kind", "look", "near_point", "worst_by", "NO_PLACE", "picked_named", "planned_look", "plan_step_look",
           "PLANNED_LOOK_NOTE", "NO_PLAN"]
