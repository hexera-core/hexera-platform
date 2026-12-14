# Responsibility: THE USER'S MESH REQUIREMENTS ON THE SOLID FEA MESH (PLAN-fea-33, 34): turn the checked set read from their notes (engines/mesh_requirements) into what the solid plan already takes - a size for the whole mesh as the sizes-per-part the plan holds (engines/fea_plan.user_sized, PLAN-fea-29) - and, on the built tetrahedra, say for every requirement what was asked and what was delivered.
# Boundaries: pure over plain data and numpy; no engine, no file, no model. Nothing here can fail a mesh. A quality limit is measured and told, never said to be met when it is not; an aspect-ratio or corner-angle limit is also aimed at by the quality pass (engines/fea_mmg.targets_of, MESH-mmg-1), which says on the row what it did (fea_mmg.tell). With no requirement every function returns its input unchanged or None.
# Collaborates with: engines/fea_driver.py (merges the whole-mesh size into the sizes per part), engines/gmsh/fea_adapter.py (measures the report into quality.json), engines/verdict_limits.py and engines/fea_results.py (the rows), engines/mixed_run.py (the solid part of a mixed mesh).
"""HOW EACH FIGURE OF A USER'S LIMIT IS MEASURED ON A TETRAHEDRON when they name no tool:

* aspect ratio: longest edge over shortest edge (the corners' straight edges).
* Jacobian: the smallest over the largest determinant of the Jacobian at the element's nodes (1 for a
  straight-sided tetrahedron; under 1 as its sides curve).
* corner angles (degrees): the corner angles of the four faces, the smallest and the largest.
* edge lengths (mm): each element's shortest and longest straight edge.
Warpage, skew and taper are measures of four-sided elements: a tetrahedron has none.
Percentages are of all the elements of the mesh.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping

import numpy as np

from meshpipeline.engines import mesh_requirements as MR

RULE_SIZES = "PLAN-fea-33"
RULE_REPORT = "PLAN-fea-34"
#: what a whole-mesh entry is called in the plan's words
WHOLE = "the whole mesh"
#: PLAN-fea-33: with a global size G and no shortest edge given, no zone is held finer than BAND_LOW x G - the size
#: typed is held everywhere (Areen, 11 Dec: "Yes, hold 5 mm" - at 0.5 the 119 wall zones of a 2 mm-walled part sat
#: at 2.5 mm and the far faces came out at 2.36 mm for the 5 mm typed). Finer only where the user's own asks are
#: (picked faces, areas sized) or where the elements would not build valid (PLAN-fea-30's valid_cap). The shell keeps
#: its own band (engines/shell_requirements.BAND).
BAND_LOW = 1.0
DEFINITIONS = ("Aspect ratio: longest edge over shortest edge. Jacobian: the smallest over the largest determinant "
               "at the element's nodes. Angles: the corner angles of the faces. Percentages are of all the "
               "elements of the mesh.")
#: requirement (measure, op) -> the figure of fea_quality.element_measures it reads, and how
FIGURES = {("aspect_ratio", "<="): "edge_ratio", ("jacobian", ">="): "jacobian",
           ("min_angle", ">="): "min_face_angle", ("max_angle", "<="): "max_face_angle"}
_CHUNK = 200_000
#: FEAREQ-new2: gmsh's size is a TARGET for the edges, not the size its tetrahedra come out at: away from the refined
#: zones the median element (the mean of its six edges) built 1.22-1.26 times the size set (cast bracket 1.25, plate
#: with holes 1.26, heavy weldment 1.22; measured 3 Dec on public parts). A size typed for the whole mesh is handed to
#: the mesher times this, so it builds at the size typed.
SET_PER_BUILT = 0.8
#: FEAREQ-new1: A TYPED LONGEST EDGE IS A HARD CAP. The longest tetrahedron edge gmsh builds is up to 2.59 times the
#: size set (the same parts and a beam, 3 Dec: 1.84-2.59, the longest in thin plates; one element in a thousand over
#: 2.28), so the size handed to the mesher is the cap over this, with a margin; a pass still over it is rebuilt.
CAP_RATIO = 2.7
#: FEAREQ-new1: a valid pass that still built an edge over the cap (the cast bracket at 3 mm with the cap over 2.4: 35
#: of 291,039 elements, the longest 3.23 mm) is built ONCE more with the cap's sizes times the cap over the longest
#: built, times this
CAP_REFIT_MARGIN = 0.95
#: NOTE-new4's rule for the solid: under this share of the elements away from the refined zones (a thin-walled part
#: whose every wall is refined), the median is over every element
AWAY_MIN_SHARE = 0.25
#: where the plan makes elements finer than the size for the whole mesh, in the user's words
REFINED_WORDS = "holes, fillets, corners and thin walls"


def whole_sizes(sizes: Mapping[str, Mapping] | None, req: Mapping | None, part_ids: Iterable[str], *,
                base_m: float) -> dict[str, dict]:
    """PLAN-fea-33: the sizes per part (PLAN-fea-29's {part id: {"min_m", "max_m"}}) with the user's size for the
    WHOLE mesh added for every part they did not size themselves: a global size G is the part's own size, no
    zone under their shortest edge (half of G when they gave none); a longest edge alone caps the rules' size; a
    shortest edge alone holds every zone over it. `base_m`: the rules' own base size. Unchanged with no size."""
    out = {k: dict(v) for k, v in (sizes or {}).items()}
    s = (req or {}).get("sizes") or {}
    G, lo, hi = (s.get(k) for k in ("global_mm", "min_edge_mm", "max_edge_mm"))
    step = (req or {}).get("whole_change") or {}
    if G is None and lo is None and hi is None and step.get("scale"):
        # VER-mark16: "finer overall" on a delivered mesh - every size the rules give scaled by the step (the plan is
        # the last run's own plan: the same rules on the same part), the part's size the base size times it
        f = float(step["scale"])
        t = float(f"{float(base_m) * f:.6g}")
        entry = {"min_m": t, "max_m": t, "set_m": t, "name": WHOLE, "whole": True, "rel_scale": f,
                 "change_of": str(step.get("change_of") or ""), "rule": "VER-mark16",
                 "asked": f"{'finer' if f < 1 else 'coarser'} overall: about {f:.2g} times the size the last mesh had"}
        for k in part_ids:
            out.setdefault(str(k), dict(entry))
        return out
    if G is None and lo is None and hi is None:
        return out
    # FEAREQ-new1: the size the mesher may set at most, so no edge comes out over the longest edge typed
    cap = cap_set_m(req)
    if G is not None:
        mid = float(G) * 1e-3
        low = (float(lo) if lo is not None else BAND_LOW * float(G)) * 1e-3
    else:
        low = float(lo) * 1e-3 if lo is not None else 0.0
        mid = max(float(base_m), low)
        if cap is not None:
            mid = max(min(mid, cap), low)
        if lo is None and mid >= float(base_m):
            return out                      # a longest edge the rules' own sizes are already under: nothing to hold
    low = min(low, mid)
    entry = {"min_m": float(f"{low:.6g}"), "max_m": float(f"{2.0 * mid - low:.6g}"), "name": WHOLE, "whole": True}
    if G is not None:
        # FEAREQ-new2: what the mesher is set to so the elements build at the size typed (SET_PER_BUILT)
        entry["set_m"] = float(f"{mid * SET_PER_BUILT:.6g}")
    if cap is not None:
        # FEAREQ-new1: every size of the plan is held at or under it (engines/fea_driver.make_plan)
        entry["cap_m"] = float(f"{cap:.6g}")
        entry["cap_mm"] = float(hi)
        if "set_m" in entry and entry["set_m"] > entry["cap_m"]:
            entry["set_m"] = entry["cap_m"]
    # the plan says what was ASKED, in the user's own numbers (engines/fea_plan.user_words) - never the band it holds
    # (NOTE-xx, 3 Dec: "2 mm elements, nothing bigger than 3 mm" was told back as "You asked for 1-3 mm elements")
    if G is None:
        entry["edges_only"] = True          # the band is the rules' size held by the edge lengths, not a size asked
    entry["asked"] = " and ".join([*([f"{float(G):g} mm elements"] if G is not None else []),
                                   *(f"a {w} edge of {float(v):g} mm" for w, v in (("shortest", lo), ("longest", hi))
                                     if v is not None)])
    if lo is not None and any(r.get("field") == "min_edge" and r.get("strictness") == "flexible"
                              for r in (req or {}).get("rows") or []):
        # NOTE-14: a shortest edge the user said is flexible is a target: the zones the accuracy rules make finer (a
        # round's elements, a thin wall's) keep their size under it; the part's own size still follows it
        entry["min_flexible"] = True
    elif lo is not None:
        # VER-19: the shortest element the user's sizes allow - a spot asked finer on a delivered mesh stops at it
        entry["floor_m"] = float(f"{float(lo) * 1e-3:.6g}")
    sized = [r for r in (req or {}).get("rows") or [] if r.get("field") in ("global", "min_edge", "max_edge")]
    if sized and all(r.get("from") == "settings" for r in sized):
        # STD-2: the size is the team's saved one, not typed in this run - said so when it holds a typed count back
        entry["from"] = "settings"
    for pid in part_ids:
        out.setdefault(str(pid), dict(entry))
    return out


def cap_set_m(req: Mapping | None) -> float | None:
    """FEAREQ-new1: the largest size the mesher may be set to (m) so no edge is built over the longest edge typed -
    that edge over CAP_RATIO; None when no longest edge was typed. A longest edge the user said is flexible is a
    target: never capped."""
    hi = ((req or {}).get("sizes") or {}).get("max_edge_mm")
    if hi is None or float(hi) <= 0:
        return None
    if any(r.get("field") == "max_edge" and r.get("strictness") == "flexible" for r in (req or {}).get("rows") or []):
        return None
    return float(hi) * 1e-3 / CAP_RATIO


def plan_cap_m(sizes: Mapping[str, Mapping] | None) -> float | None:
    """FEAREQ-new1: the cap the whole mesh's sizes carry (whole_sizes' "cap_m"); None with none."""
    caps = [float(v["cap_m"]) for v in (sizes or {}).values() if v.get("whole") and v.get("cap_m")]
    return min(caps) if caps else None


def refit_cap(sizes: Mapping[str, Mapping] | None, longest_mm: float | None) -> dict[str, dict] | None:
    """FEAREQ-new1: the sizes for the one rebuild after a pass built an edge over the cap - every whole-mesh entry's
    cap and set size times (cap / longest built) times CAP_REFIT_MARGIN; None with no cap, or nothing over it."""
    if not sizes or not longest_mm:
        return None
    out: dict[str, dict] = {}
    moved = False
    for k, v in sizes.items():
        v = dict(v)
        cap_mm = float(v.get("cap_mm") or 0.0)
        if v.get("whole") and v.get("cap_m") and cap_mm and float(longest_mm) > cap_mm:
            k_fit = cap_mm / float(longest_mm) * CAP_REFIT_MARGIN
            v["cap_m"] = float(f"{float(v['cap_m']) * k_fit:.6g}")
            if v.get("set_m"):
                v["set_m"] = min(float(v["set_m"]), v["cap_m"])
            v["refit"] = float(f"{k_fit:.4g}")
            moved = True
        out[k] = v
    return out if moved else None


def capped(zone_list: list[dict], base_m: float, cap_m: float | None) -> tuple[list[dict], float]:
    """FEAREQ-new1: every size of the plan - its base and each zone - at or under the cap (unchanged with none)."""
    if cap_m is None:
        return zone_list, base_m
    out = [z if float(z.get("size_m") or 0.0) <= cap_m else {**z, "size_m": float(f"{cap_m:.6g}"), "capped_by": "max_edge"}
           for z in zone_list]
    return out, min(float(base_m), cap_m)


def part_ids(zone_list: Iterable[Mapping]) -> list[str]:
    """The part ids a plan's zones belong to, as engines/fea_plan.user_sized keys them (a single part: Part_1)."""
    seen: list[str] = []
    for z in zone_list:
        if z.get("kind") == "part":
            key = str(z.get("part") or "")
        else:
            head, sep, _tail = str((z.get("faces") or [""])[0]).rpartition("_Face_")
            key = head if sep else "Part_1"
        if key and key not in seen:
            seen.append(key)
    return seen or ["Part_1"]


def ask_figures(X: np.ndarray) -> dict[str, np.ndarray]:
    """The figures a typed limit on tetrahedra reads (FIGURES), for coordinates X (E, 4|10, 3): the report's rows and
    the result screen's count past a typed limit (engines/fea_view_quality) read these, so they say one number."""
    from meshpipeline.engines.fea_quality import element_measures

    m = element_measures(X)
    with np.errstate(divide="ignore", invalid="ignore"):
        jac = np.where(np.isfinite(m["jac_ratio"]) & (m["jac_ratio"] > 0), 1.0 / m["jac_ratio"], 0.0)
    return {"edge_ratio": m["edge_ratio"], "jacobian": jac, "min_face_angle": m["min_face_angle"],
            "max_face_angle": m["max_face_angle"]}


def _measures(mesh) -> dict[str, np.ndarray]:
    ids = np.asarray(mesh.node_ids)
    index = np.full(int(ids.max()) + 1, -1, dtype=np.int64)
    index[ids] = np.arange(len(ids))
    xyz = np.asarray(mesh.xyz, dtype=float)
    els = index[np.asarray(mesh.elements)]
    parts: dict[str, list[np.ndarray]] = {}
    pairs = ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))
    for s in range(0, len(els), _CHUNK):
        X = xyz[els[s:s + _CHUNK]]
        m = ask_figures(X)
        edges = np.stack([np.linalg.norm(X[:, b] - X[:, a], axis=1) for a, b in pairs])
        for k, v in (*m.items(), ("min_edge", edges.min(axis=0)),
                     ("max_edge", edges.max(axis=0)), ("mean_edge", edges.mean(axis=0))):
            parts.setdefault(k, []).append(np.asarray(v, dtype=float))
    return {k: np.concatenate(v) if v else np.zeros(0) for k, v in parts.items()}


def _through_row(req: Mapping, got: dict, measured: float) -> dict:
    """NOTE-13: elements through the walls, asked against delivered - the fewest measured through any planned wall
    (engines/fea_checks, read to within its 10%) against the count asked: met or not met, never "applied as a
    setting" when the mesh says which (hinge e0f6a98b measured 3.0 for 3 asked and was told "0 met")."""
    from meshpipeline.engines.fea_checks import TOLERANCE
    n = ((req.get("controls") or {}).get("wall_elements") or {}).get("value")
    if not n or got.get("applied") is False:
        return got
    met = measured >= float(n) * TOLERANCE
    said = f"{MR._g(round(measured, 2))} elements through the thinnest wall"
    return {"applied": True, "met": met, "measured": float(f"{measured:.4g}"),
            "delivered": said if met else f"{said}, not {int(n)}"}


def _placed(row: Mapping, req: Mapping, places: Mapping) -> bool:
    """Whether the parts reader (cad/part_words, the plan's "part_sizes") tied this size-in-a-place row's words to a
    part or an area: an entry whose quote is the row's own (either holds the other) with parts it names."""
    def squash(t: str) -> str:
        return "".join(ch for ch in str(t or "").lower() if ch.isalnum())

    if places.get("status") != "used":
        return False
    quote = next((str(e.get("quote") or "") for e in req.get("local") or [] if e.get("id") == row["id"]), "")
    q = squash(quote or str(row.get("quote") or ""))
    for e in places.get("entries") or []:
        eq = squash(str(e.get("quote") or ""))
        if q and eq and (q in eq or eq in q) and (e.get("parts") or e.get("rest_parts")):
            return True
    return False


def _picked_entry(row: Mapping, req: Mapping, places: Mapping | None) -> Mapping | None:
    """NOTE-17: the parts reader's entry that sized the faces picked for this row (cad/part_words.with_picks)."""
    def squash(t: str) -> str:
        return "".join(ch for ch in str(t or "").lower() if ch.isalnum())

    quote = next((str(e.get("quote") or "") for e in req.get("local") or [] if e.get("id") == row["id"]), "")
    q = squash(quote or str(row.get("quote") or ""))
    for e in (places or {}).get("entries") or []:
        if e.get("rule") == "NOTE-17" and e.get("picked") and q and squash(str(e.get("quote") or "")) == q:
            return e
    return None


def _not_picked(row: Mapping, req: Mapping, places: Mapping | None, where: str) -> str:
    """NOTE-17: why nothing was set on the faces picked for this row, in the parts reader's own words."""
    quote = next((str(e.get("quote") or "") for e in req.get("local") or [] if e.get("id") == row["id"]), "")
    why = next((str(d).split(": ", 1)[-1] for d in (places or {}).get("dropped") or []
                if quote and str(d).startswith(f'"{" ".join(quote.split())[:300]}"')), "")
    return (f"not applied - {why}" if why else
            f"not applied - {where or 'the face you picked'} is not on the model as meshed, so nothing was set there "
            "(no other face was guessed)")


def _place_entry(row: Mapping, req: Mapping, places: Mapping | None) -> Mapping | None:
    """NOTE-33: the parts reader's entry that placed this size-in-a-place row (the match _placed makes), or None."""
    def squash(t: str) -> str:
        return "".join(ch for ch in str(t or "").lower() if ch.isalnum())

    if not places or places.get("status") != "used":
        return None
    quote = next((str(e.get("quote") or "") for e in req.get("local") or [] if e.get("id") == row["id"]), "")
    q = squash(quote or str(row.get("quote") or ""))
    for e in places.get("entries") or []:
        eq = squash(str(e.get("quote") or ""))
        if q and eq and (q in eq or eq in q) and (e.get("parts") or e.get("rest_parts")):
            return e
    return None


def _one_part(places: Mapping | None, plan: Mapping | None) -> bool:
    """Whether the model is one part (its whole part is then the whole mesh)."""
    table = [r for r in (places or {}).get("parts") or [] if isinstance(r, Mapping) and not r.get("feature")]
    if table:
        return len(table) == 1
    return len(part_ids((plan or {}).get("zones") or [])) <= 1


def _band_met(asked: float, got: float) -> bool:
    """NOTE-17's band for a size in a place: built within half to one and a half times the size asked."""
    return 0.5 * asked <= got <= 1.5 * asked


#: NOTE-33: a size asked in one place that the whole part took (the model's only part): next best, said - never met
WHOLE_PART_WORDS = "set on the whole part (it is the only part), not only there"


def _place_row(row: Mapping, req: Mapping, entry: Mapping, mesh, m: Mapping, *, places: Mapping, face_tags,
               mm_per_unit: float, plan: Mapping | None) -> dict:
    """NOTE-33: a size the parts reader placed for a size-in-a-place row, ASKED AGAINST BUILT where it was placed - an
    area (its faces measured), a part of an assembly (its faces measured), or the model's only part (then the whole mesh
    took a size asked for one place: met differently, said so, never met). Where nothing can be measured it is "set,
    not measured" - met differently. It was "applied as a setting" with nothing measured, a pass (dev, 11 Dec)."""
    local: Mapping = next((e for e in req.get("local") or [] if e.get("id") == row["id"]), {})
    asked = local.get("mm")
    if asked is None and entry.get("min_mm") is not None and entry.get("min_mm") == entry.get("max_mm"):
        asked = entry.get("min_mm")
    features = dict(places.get("features") or {})
    names = {str(r.get("id")): str(r.get("name") or "") for r in places.get("parts") or [] if isinstance(r, Mapping)}
    parts = [str(p) for p in [*(entry.get("parts") or []), *(entry.get("rest_parts") or [])]]
    area = [str(f) for p in parts if p in features for f in features[p]]
    whole = [p for p in parts if p not in features]
    where = str(local.get("where") or "") or ", ".join(n for n in (names.get(p) for p in parts) if n) or "there"
    if whole and _one_part(places, plan):
        typical, _away = _typical(mesh, m, None, face_tags, mm_per_unit)
        said = f"{WHOLE_PART_WORDS}: elements are about {MR._g(round(typical, 2))} mm everywhere"
        return {"applied": True, "met": None, "differently": True, "measured": float(f"{typical:.4g}"),
                "delivered": said, "placed": "whole_part"}
    faces = area
    if whole and face_tags:
        faces = [*faces, *[str(f) for f in face_tags if any(str(f).startswith(f"{p}_Face_") for p in whole)]]
    got = face_size_mm(mesh, faces, face_tags=face_tags, mm_per_unit=mm_per_unit) if faces else None
    if got is None or asked is None:
        return {"applied": True, "met": None, "differently": True,
                "delivered": f"set at {where}; not measured on the built mesh"}
    met = _band_met(float(asked), got)
    said = f"elements at {where} are about {MR._g(round(got, 2))} mm"
    G = (req.get("sizes") or {}).get("global_mm")
    if met and G and not _band_met(float(asked), float(G)):
        # ...and only there: the whole mesh did not take the size asked for one place
        typical, _away = _typical(mesh, m, plan, face_tags, mm_per_unit)
        if typical > 0 and _band_met(float(asked), typical):
            return {"applied": True, "met": False, "measured": float(f"{got:.4g}"), "target_mm": float(asked),
                    "delivered": f"{said}, but the whole mesh took it too (about {MR._g(round(typical, 2))} mm "
                                 f"everywhere, not the {MR._g(float(G))} mm asked for it)"}
    return {"applied": True, "met": met, "measured": float(f"{got:.4g}"), "target_mm": float(asked),
            "delivered": said}


def replaced_global(plan: Mapping | None, global_mm: float | None = None) -> dict | None:
    """NOTE-33: the size that replaced the user's size for the whole mesh on EVERY part - {"mm", "quote"} - or None
    while the size for the whole mesh is in force somewhere (an assembly part the user sized on its own keeps its size,
    the rest take the whole mesh's). A size the whole mesh did not get must never be told "finer than asked: its walls,
    holes and curves need smaller elements" (dev, 11 Dec: a size typed for 5 faces sized the only part)."""
    us = (plan or {}).get("user_sizes") if isinstance(plan, Mapping) else None
    if not isinstance(us, Mapping):
        return None
    parts = [v for v in us.values() if isinstance(v, Mapping) and not v.get("faces")]
    # NOTE-41: the parts reader's "the rest" is the size for the whole mesh read again (on a one-part file it is the
    # part): the same ask, never what replaced it (F01, 11 Dec: "5 mm ... replaced on the part by 5 mm")
    if not parts or any(v.get("whole") or v.get("rest") for v in parts):
        return None
    v = parts[0]
    try:
        mm = 0.5 * (float(v["min_m"]) + float(v["max_m"])) * 1000.0
    except (KeyError, TypeError, ValueError):
        return None
    if global_mm and abs(mm - float(global_mm)) <= 1e-3 * float(global_mm):
        return None                           # the same size: one ask, one row
    return {"mm": float(f"{mm:.4g}"), "quote": " ".join(str(v.get("quote") or "").split())[:200]}


def unchecked(req: Mapping | None, why: str = "") -> dict | None:
    """NOTE-33: the report of a run whose asks could not be measured on the built mesh (the report itself failed): each
    typed ask NOT MET, said as not checked - never a clean pass. None with no requirement."""
    if not req or not req.get("rows"):
        return None
    words = MR.UNCHECKED_WORDS + (f" ({why})" if why else "")
    rows = [{"id": r.get("id"), "field": str(r.get("field") or ""), "asked": r.get("asked"), "met": None,
             "applied": None, "unchecked": True, "delivered": words, "excess": 0,
             **({"from": r["from"]} if r.get("from") else {}), **({"proposed": True} if r.get("proposed") else {}),
             **MR.carried(r)} for r in req["rows"] if isinstance(r, Mapping)]
    return {"rows": rows, "met": 0, "missed": len(rows), "definitions": DEFINITIONS, "unchecked": True}


def face_size_mm(mesh, faces: Iterable[str], *, face_tags: Mapping[str, Iterable[int]] | None = None,
                 mm_per_unit: float = 1000.0) -> float | None:
    """The typical element size ON the named CAD faces of a built solid (the median edge of the boundary triangles
    meshed on them, corner nodes), in mm; None when none of them holds a triangle. A single part's Face_k is CAD tag k
    (the mesh is keyed by the CAD's own tags); an assembly's names need `face_tags`."""
    tags: list[int] = []
    for f in faces:
        if face_tags and f in face_tags:
            tags.extend(int(t) for t in face_tags[f])
        elif str(f).startswith("Face_") and str(f)[5:].isdigit():
            tags.append(int(str(f)[5:]))
    tris = [np.asarray(mesh.faces[t])[:, :3] for t in tags if t in (mesh.faces or {}) and len(mesh.faces[t])]
    if not tris:
        return None
    ids = np.asarray(mesh.node_ids)
    index = np.full(int(ids.max()) + 1, -1, dtype=np.int64)
    index[ids] = np.arange(len(ids))
    t = index[np.concatenate(tris).astype(np.int64)]
    xyz = np.asarray(mesh.xyz, dtype=float)
    edges = np.concatenate([np.linalg.norm(xyz[t[:, b]] - xyz[t[:, a]], axis=1) for a, b in ((0, 1), (1, 2), (2, 0))])
    return float(np.median(edges)) * mm_per_unit


def _picked_row(row: Mapping, req: Mapping, entry: Mapping, mesh, *, places: Mapping, face_tags,
                mm_per_unit: float) -> dict:
    """NOTE-17: a size on the faces picked on the model, asked against what was built on them (named by the faces
    still on the model; one no longer there is told by the parts reader's own line)."""
    from meshpipeline.cad.part_words import PICK

    local: Mapping = next((e for e in req.get("local") or [] if e.get("id") == row["id"]), {})
    part = next((p for p in entry.get("parts") or [] if str(p).startswith(PICK)), "")
    where = next((str(r.get("name") or "") for r in places.get("parts") or [] if r.get("id") == part), "")
    where = where or str(local.get("where") or "the face you picked")
    # VER-mark13: a size at a spot marked by a click is held, and measured, inside the spot only
    spot = local.get("spot_m") or entry.get("spot_m")
    at_spot = bool(spot) and local.get("what") != "coarser"
    got = (spot_mm(mesh, entry.get("picked") or [], spot, face_tags=face_tags, mm_per_unit=mm_per_unit) if at_spot
           else face_size_mm(mesh, entry.get("picked") or [], face_tags=face_tags, mm_per_unit=mm_per_unit))
    if at_spot:
        where = spot_words(mesh, spot, bool(local.get("spot_along") or entry.get("spot_along")),
                           mm_per_unit=mm_per_unit)
    if got is None:
        return {"applied": True, "met": None, "delivered": f"set on {where}; not measured on the built mesh",
                **({"area": part} if part else {}), **({"at_spot": True} if at_spot else {})}
    asked = local.get("mm")
    met = None if asked is None else bool(0.5 * float(asked) <= got <= 1.5 * float(asked))
    return {"applied": True, "met": met, "measured": float(f"{got:.4g}"),
            "delivered": f"elements on {where} are about {MR._g(round(got, 2))} mm", **({"area": part} if part else {}),
            **({"target_mm": float(asked)} if asked else {}), **({"at_spot": True} if at_spot else {}),
            # VER-mark21: the way a mark asked it, so its row is judged against the last mesh's size when that is known
            **({"mark_ask": str(local["what"])} if local.get("what") in ("finer", "coarser") else {})}


def spot_words(mesh, spot, along: bool, *, mm_per_unit: float = 1000.0) -> str:
    """Where a size at a marked spot was made, in the user's words. VER-mark35: asked along the edge - "along the edge
    through the spot you marked" when an edge of the part runs through the spot on the built mesh (two CAD faces
    inside it), else the spot, with why."""
    if not along:
        return "the spot you marked"
    from meshpipeline.engines.fea_checks import faces_at
    k = 1000.0 / float(mm_per_unit)
    try:
        two = len(faces_at(mesh, [float(c) * k for c in spot[:3]], float(spot[3]) * k)) >= 2
    except Exception:  # noqa: BLE001 - not measured: the spot, as before
        return "the spot you marked"
    return ("the edge through the spot you marked (a band along the whole edge)" if two
            else "the spot you marked (no edge of the part runs through it, so it was not made along one)")


def spot_mm(mesh, faces: Iterable[str], spot, *, face_tags: Mapping[str, Iterable[int]] | None = None,
            mm_per_unit: float = 1000.0) -> float | None:
    """VER-mark13: the typical element size (mm) on the named faces INSIDE a marked spot (`spot`: [x, y, z, radius] in
    metres); None when no triangle of them is inside it."""
    from meshpipeline.engines.fea_checks import spot_size
    tags: list[int] = []
    for f in faces:
        if face_tags and f in face_tags:
            tags.extend(int(t) for t in face_tags[f])
        elif str(f).startswith("Face_") and str(f)[5:].isdigit():
            tags.append(int(str(f)[5:]))
    if not tags or not spot:
        return None
    k = 1000.0 / float(mm_per_unit)                # metres -> the mesh's units
    got = spot_size(mesh, tags, [float(c) * k for c in spot[:3]], float(spot[3]) * k)
    return None if got is None else float(got) * float(mm_per_unit)


def _finer_row(row: Mapping, req: Mapping, finer: list, mesh, *, face_tags, mm_per_unit: float) -> dict | None:
    """PLAN-fea-36: a place asked "finer" with no number, asked against built - what the plan did (half the mesh
    round it, or kept at the rules' sizes, already finer than that) and the size measured on its faces. None when
    the row is no such ask."""
    def squash(t: str) -> str:
        return "".join(ch for ch in str(t or "").lower() if ch.isalnum())

    quote = next((str(e.get("quote") or "") for e in req.get("local") or [] if e.get("id") == row["id"]), "")
    q = squash(quote or str(row.get("quote") or ""))
    hit = next((r for r in finer if q and squash(str(r.get("quote") or ""))
                and (q in squash(str(r["quote"])) or squash(str(r["quote"])) in q)), None)
    if hit is None:
        return None
    around = (f"your {float(hit['around_mm']):.3g} mm" if hit.get("yours")
              else f"the part's {float(hit['around_mm']):.3g} mm")
    # VER-mark13: a spot marked by a click and asked finer is sized, and measured, inside the spot only
    at_spot = bool(hit.get("spot_m")) and not hit.get("coarser")
    built = (spot_mm(mesh, hit.get("faces") or [], hit["spot_m"], face_tags=face_tags, mm_per_unit=mm_per_unit)
             if at_spot else face_size_mm(mesh, hit.get("faces") or [], face_tags=face_tags, mm_per_unit=mm_per_unit))
    there = f"; built about {MR._g(round(built, 3))} mm there" if built else ""
    mark = {"target_mm": float(hit["target_mm"]), "before_mm": float(hit["there_mm"]),
            **({"coarser": True} if hit.get("coarser") else {}), **({"at_spot": True} if at_spot else {})}
    if hit.get("change"):
        # VER-9: against the delivered mesh the change was asked on
        at = spot_words(mesh, hit["spot_m"], bool(hit.get("spot_along")), mm_per_unit=mm_per_unit) if at_spot else ""
        at = ("along " if at.startswith("the edge") else "at ") + at if at_spot else "there"
        said = (f"made about {MR._g(float(hit['target_mm']))} mm {at}, "
                f"{'twice' if hit.get('coarser') else 'half'} "
                f"the {MR._g(float(hit['there_mm']))} mm the last mesh had there{there}")
        return {"applied": True, "met": None, "delivered": said,
                **({"measured": float(f"{built:.4g}")} if built else {}), "area": hit.get("id"), **mark}
    elif hit.get("changed"):
        said = f"made about {MR._g(float(hit['target_mm']))} mm there, half of {around}{there}"
    else:
        # NOTE-xx: NOTHING CHANGED THERE - said so, with ONE size (the built one when measured), never "applied" (3 Dec:
        # "applied (a setting) - kept at the 0.3927 mm ...; built about 0.251 mm" beside "already about 0.11-0.39 mm")
        size = MR._g(round(built, 3)) if built else MR._g(float(hit["there_mm"]))
        return {"applied": False, "already_finer": True, "met": None,
                "delivered": (f"already finer - nothing changed: the mesh there is about {size} mm, finer than half "
                              f"of {around}; give a size to go finer"),
                **({"measured": float(f"{built:.4g}")} if built else {}), "area": hit.get("id")}
    return {"applied": True, "met": None, "delivered": said,
            **({"measured": float(f"{built:.4g}")} if built else {}), "area": hit.get("id")}


def typical_size(mesh, *, mm_per_unit: float = 1000.0, measures: Mapping | None = None,
                 plan: Mapping | None = None, face_tags: Mapping[str, Iterable[int]] | None = None) -> float:
    """NOTE-new5: THE SOLID MESH'S ELEMENT SIZE (mm) - the one number the global-size row is judged on and the result
    shows ("about 2.5 mm"), so the two never disagree: the median over the surface's triangles of each one's mean
    corner edge (NOTE-41: what the user measures; the elements' recorded edges only for a mesh with no tetrahedra).
    FEAREQ-new2: with the plan, only the elements AWAY FROM ITS REFINED ZONES count (`away_from_refined`): holes,
    fillets, corners and thin walls are finer by design, and they are many small elements - over every element a 2 mm
    ask read 1.6 mm with 2 mm flats. 0.0 for an empty mesh. `measures`: _measures(mesh), when already read."""
    return _typical(mesh, measures if measures is not None else _measures(mesh), plan, face_tags, mm_per_unit)[0]


def _typical(mesh, m: Mapping, plan: Mapping | None, face_tags, mm_per_unit: float) -> tuple[float, bool]:
    """(typical_size, whether it was read away from the refined zones). Too few elements away from them (a
    thin-walled part, every wall a zone): the median away from the user's OWN finer places at least (the faces they
    picked, the areas they sized, and the distance their sizes grow back over) - never dragged down by their own
    0.5 mm faces (dev, 11 Dec: "about 0.7459 mm" told for the 5 mm typed)."""
    # NOTE-41: on the part's surface - the edge the user sees and measures; the tetrahedra inside grow past it by
    # design (F01, 11 Dec: a 5 mm surface, 4.95 mm measured, was told "about 6.52 mm" from the inner tetrahedra)
    surf = _surface_size(mesh)
    size, centre = surf if surf is not None else (_element_size(m), None)
    if not len(size):
        return 0.0, False
    at = {"centre": centre} if centre is not None else {}
    away = away_from_refined(mesh, plan, face_tags=face_tags, **at) if plan else None
    used = bool(away is not None and len(away) == len(size) and int(away.sum()) >= AWAY_MIN_SHARE * len(size)
                and int(away.sum()) < len(size))
    if used:
        size = size[away]
    elif plan and _own_zones(plan):
        own = away_from_refined(mesh, {**plan, "zones": _own_zones(plan)}, face_tags=face_tags, **at)
        if own is not None and len(own) == len(size) and 0 < int(own.sum()) < len(size):
            size = size[own]
    return float(np.median(size)) * float(mm_per_unit), used


#: NOTE-41 (11 Dec, F01): A SIZE FOR THE WHOLE MESH IS JUDGED ON WHAT THE USER MEASURES - the edges of the elements
#: on the part's surface (each boundary triangle's corners), away from the user's finer places and the rules' refined
#: ones. The tetrahedra inside a quadratic mesh grow past the size by design and are no measure of it.
RULE_SURFACE_SIZE = "NOTE-41"


def _surface_size(mesh) -> tuple[np.ndarray, np.ndarray] | None:
    """NOTE-41: (each surface triangle's mean corner edge, its centre), in the mesh's units - the surface read off the
    tetrahedra themselves (the corner faces used by one element only), so it never depends on which faces were named;
    None when the mesh holds no tetrahedra (their recorded edges are measured instead)."""
    els = np.asarray(getattr(mesh, "elements", None) if getattr(mesh, "elements", None) is not None else [])
    if els.ndim != 2 or els.shape[1] < 4 or not len(els):
        return None
    ids = np.asarray(mesh.node_ids)
    index = np.full(int(ids.max()) + 1, -1, dtype=np.int64)
    index[ids] = np.arange(len(ids))
    c = els[:, :4].astype(np.int64)
    if c.max() >= len(index) or c.min() < 0:
        return None
    c = index[c]
    if (c < 0).any():
        return None
    f = np.concatenate([c[:, [0, 1, 2]], c[:, [0, 1, 3]], c[:, [0, 2, 3]], c[:, [1, 2, 3]]])
    key = np.sort(f, axis=1)
    n = len(ids)
    if n < 2_000_000:
        _, inv, cnt = np.unique((key[:, 0] * n + key[:, 1]) * n + key[:, 2], return_inverse=True, return_counts=True)
    else:
        _, inv, cnt = np.unique(key, axis=0, return_inverse=True, return_counts=True)
    t = f[cnt[np.ravel(inv)] == 1]
    if not len(t):
        return None
    X = np.asarray(mesh.xyz, dtype=float)[t]
    edges = np.stack([np.linalg.norm(X[:, b] - X[:, a], axis=1) for a, b in ((0, 1), (1, 2), (2, 0))])
    return edges.mean(axis=0), X.mean(axis=1)


def _own_zones(plan: Mapping) -> list[dict]:
    """The plan's zones that are the user's own finer places: an area they sized or picked (PLAN-fea-32, NOTE-17), a
    spot they marked (VER-mark13), and every rules' zone lying on such an area."""
    areas = {str(k) for k, v in (plan.get("user_sizes") or {}).items() if isinstance(v, Mapping) and v.get("faces")}
    return [z for z in plan.get("zones") or [] if z.get("kind") != "part"
            and (z.get("kind") in ("area", "mark_spot") or str(z.get("user") or "") in areas)]


def _refined(z: Mapping, base: float) -> bool:
    """FEAREQ-new2 / PLAN-fea-33: whether a zone is a place the plan holds finer than the size set - by its size, or
    because its RULE wanted it finer (a wall thinner than the size, a hole) whatever size the user's ask left it at,
    or held at what builds valid (PLAN-fea-30). A size typed for the whole mesh raises the rules' zones to it, and the
    geometry still keeps a thin plate's or a hole's elements small: those are no measure of the size asked."""
    if z.get("kind") == "part":
        return False
    size = float(z.get("size_m") or 0.0)
    rule = float(z.get("rule_size_m") or size or 0.0)
    return bool(z.get("valid_held")) or 0.0 < min(size, rule) < base * (1.0 - 1e-6)


def finer_why(plan: Mapping | None, asked_mm: float) -> str:
    """PLAN-fea-33: why a size typed for the whole mesh came out finer on this part, in the user's words: its walls are
    thinner than the size (the thinnest, in mm), its curves keep 3 elements per quarter-turn to build valid; "" when
    the plan cannot say."""
    zones = [z for z in (plan or {}).get("zones") or [] if z.get("kind") != "part"]
    walls = [float(z["thickness_m"]) * 1e3 for z in zones if str(z.get("kind") or "").startswith("wall")
             and z.get("thickness_m") and float(z["thickness_m"]) * 1e3 < asked_mm]
    curves = any(z.get("valid_held") == "curve" for z in zones)
    why = []
    if walls:
        why.append(f"its walls are thinner than the {MR._g(asked_mm)} mm asked (the thinnest is "
                   f"{MR._g(round(min(walls), 2))} mm)")
    if curves:
        why.append("its curves keep 3 elements per quarter-turn so the elements build valid")
    return ", and ".join(why)


def _element_size(m: Mapping) -> np.ndarray:
    """Each element's size: the mean of its six edges (the mean of its shortest and longest where only those were
    read)."""
    if m.get("mean_edge") is not None:
        return np.asarray(m["mean_edge"], dtype=float)
    lo, hi = np.asarray(m["min_edge"], dtype=float), np.asarray(m["max_edge"], dtype=float)
    return 0.5 * (lo + hi)


def away_from_refined(mesh, plan: Mapping | None, *, face_tags: Mapping[str, Iterable[int]] | None = None,
                      centre: np.ndarray | None = None):
    """FEAREQ-new2: per element, whether it sits where the plan asks for its base size - its centre farther from every
    zone the plan made finer than the base than that zone's size field reaches (the zone's reach, then grown back to
    the base at the plan's growth: engines/gmsh/fea_adapter.size_fields' DistMax). `centre`: the points to judge
    instead of the elements' centres (NOTE-41: the surface triangles'). None when the plan or the mesh's faces cannot
    say."""
    if not plan or getattr(mesh, "faces", None) is None:
        return None
    try:
        base = float(plan["base_size_m"])
    except (KeyError, TypeError, ValueError):
        return None
    g1 = max(float(plan.get("growth") or 1.3) - 1.0, 1e-6)
    ids = np.asarray(mesh.node_ids)
    index = np.full(int(ids.max()) + 1, -1, dtype=np.int64)
    index[ids] = np.arange(len(ids))
    xyz = np.asarray(mesh.xyz, dtype=float)
    if centre is None:
        els = index[np.asarray(mesh.elements)[:, :4]]
        centre = xyz[els].mean(axis=1)
    faces = mesh.faces or {}

    def tags_of(name: str) -> list[int]:
        if face_tags and name in face_tags:
            return [int(t) for t in face_tags[name]]
        return [int(name[5:])] if name.startswith("Face_") and name[5:].isdigit() else []

    def nodes_of(name: str) -> set[int]:
        return {int(n) for t in tags_of(name) if t in faces for n in np.asarray(faces[t])[:, :3].ravel()}

    # one search per reach, the reaches rounded up to steps of 1.25 (a coarser step only sets more elements aside)
    by_reach: dict[float, list[np.ndarray]] = {}
    for z in plan.get("zones") or []:
        size = float(z.get("size_m") or 0.0)
        if not _refined(z, base) or size <= 0.0:
            continue
        grow = max(base - size, 0.0) / g1
        if z.get("kind") in ("wall_spot", "mark_spot") and z.get("at_m") is not None:
            # a wall thin only in places: refined inside its ball (size_fields' Ball), round its centre
            pts, reach = np.asarray([z["at_m"]], dtype=float), float(z.get("radius_m") or 0.0) + grow
        else:
            names = [str(f) for f in z.get("faces") or []]
            # a capped corner is held along the edge its two faces share (fea_size_field.group_zones' "edges")
            got = (nodes_of(names[0]) & nodes_of(names[1]) if z.get("kind") in ("corner", "junction", "taper") and len(names) >= 2
                   else set().union(*(nodes_of(n) for n in names)) if names else set())
            if not got:
                continue
            pts, reach = xyz[index[np.fromiter(got, dtype=np.int64)]], float(z.get("reach_m") or 0.0) + grow
            if z.get("within_m"):
                # PLAN-fea-42: a taper along a stretch of the edge - only the edge's nodes inside its ball
                w = np.asarray(z["within_m"], dtype=float)
                pts = pts[np.linalg.norm(pts - w[:3], axis=1) <= w[3]]
                if not len(pts):
                    continue
        step = 1.25 ** np.ceil(np.log(max(reach, 1e-12) / base) / np.log(1.25)) * base
        by_reach.setdefault(float(step), []).append(pts)
    away = np.ones(len(centre), dtype=bool)
    if not by_reach:
        return away
    from scipy.spatial import cKDTree

    for reach, pts in by_reach.items():
        d, _i = cKDTree(np.concatenate(pts)).query(centre, k=1, distance_upper_bound=reach)
        away &= ~np.isfinite(d)
    return away


def report(mesh, req: Mapping | None, *, mm_per_unit: float = 1000.0, order: int = 2,
           applied: Mapping | None = None, through_wall: float | None = None,
           places: Mapping | None = None, face_tags: Mapping[str, Iterable[int]] | None = None,
           finer: Iterable[Mapping] | None = None, plan: Mapping | None = None,
           promises: Mapping | None = None) -> dict | None:
    """PLAN-fea-34: for every requirement read from the notes, what was asked and what the built solid mesh
    delivers (the shape of engines/shell_requirements.report). None with no requirement. `mm_per_unit`: the
    mesh's coordinates in millimetres each (the solid is meshed in metres). `applied`: what the plan's seam did with
    each control (the plan's "controls", NOTE-13), when the caller has the plan. `through_wall`: the fewest
    elements measured through a wall of the plan (engines/fea_checks), which the count through the walls is held to.
    `finer`: the plan's places asked "finer" with no number (PLAN-fea-36, fea_part_sizes.finer_outcomes). `plan`: the
    plan meshed, whose refined zones the size for the whole mesh is measured away from (typical_size), and whose count
    target says why a missed count was missed (NOTE-new6, fea_plan.count_why)."""
    finer = list(finer or [])
    if not req or not req.get("rows"):
        return None
    m = _measures(mesh)
    n = int(len(m.get("edge_ratio", ())))
    lo, hi = m["min_edge"] * mm_per_unit, m["max_edge"] * mm_per_unit
    limits = {lim["id"]: lim for lim in req.get("limits") or []}
    s = req.get("sizes") or {}
    rows = []
    why = ""
    if plan:
        from meshpipeline.engines.fea_plan import count_why
        why = count_why(plan.get("target"), int((plan.get("estimate") or {}).get("elements") or 0), n)
    for row in req["rows"]:
        field = str(row["field"])
        flow = (MR.elements_row(field, req, n, "solid", why=why) if field in MR.FLOW_FIELDS else
                MR.unplaced_row(field))
        picked = field == "local" and any(e.get("faces") for e in req.get("local") or [] if e.get("id") == row["id"])
        sized = _picked_entry(row, req, places) if picked else None
        if sized is not None and places is not None:
            # NOTE-17: the faces picked on the model were sized as their own area: asked against built on them
            flow = _picked_row(row, req, sized, mesh, places=places, face_tags=face_tags, mm_per_unit=mm_per_unit)
        elif picked or (field == "local" and places is not None and not _placed(row, req, places)):
            # NOTE-6: a size in one named place the parts reader tied to no part or area of this one: nothing was set
            # there, so never "applied as a setting" ("make the mesh finer at the fillets", fea0254, round 4: J)
            where = next((str(e.get("where") or "") for e in req.get("local") or [] if e.get("id") == row["id"]), "")
            flow = {"applied": False, "met": None,
                    # NOTE-17: no face picked for it is on the model as meshed, or the size did not hold there (the
                    # parts reader's own line says which): never another face
                    "delivered": _not_picked(row, req, places, where)
                    if picked else
                    (f"not applied - no such place was found on the part{f' ({where})' if where else ''}"
                                  if (places or {}).get("status") == "used" else
                                  "not applied - the notes about parts were not read this run, so no place was sized")}
        if flow is not None and field == "local" and sized is None and not picked and places is not None:
            # NOTE-33: a size the parts reader placed - asked against built there, never "applied as a setting"
            placed = _place_entry(row, req, places)
            local = next((e for e in req.get("local") or [] if e.get("id") == row["id"]), {})
            if placed is not None and local.get("what", "size") == "size":
                flow = _place_row(row, req, placed, mesh, m, places=places, face_tags=face_tags,
                                  mm_per_unit=mm_per_unit, plan=plan)
        told = (_finer_row(row, req, finer, mesh, face_tags=face_tags, mm_per_unit=mm_per_unit)
                if field == "local" and finer and sized is None and not picked else None)
        if told is not None:
            got = told
        elif flow is not None:
            got = flow
        elif field.startswith("limit:"):
            got = _limit_row(limits[row["id"]], m, n)
        elif field == "global":
            typical, away = _typical(mesh, m, plan, face_tags, mm_per_unit)
            G = float(s["global_mm"])
            got = {"applied": True, "measured": float(f"{typical:.6g}"),
                   "met": bool(n) and MR.global_met(G, typical),
                   "delivered": f"elements are about {MR._g(round(typical, 2))} mm"
                                + (f" away from {REFINED_WORDS}" if away else ""),
                   **({"measured_on": "away from the refined zones"} if away else {})}
            # the cap the plan was built with (a rebuild after an edge over it sets it lower), else the one typed
            cap = (plan_cap_m((plan or {}).get("user_sizes")) if cap_set_m(req) is not None else None) or cap_set_m(req)
            gone = replaced_global(plan, G)
            if gone is not None and not got["met"]:
                # NOTE-33: the size for the whole mesh held on no part - what replaced it, said, and not met
                by = f" from your words \"{gone['quote']}\"" if gone["quote"] else ""
                got.update(met=False, replaced_mm=gone["mm"],
                           delivered=f"elements are about {MR._g(round(typical, 2))} mm: the {MR._g(G)} mm for the "
                                     f"whole mesh was replaced on the part by {MR._g(gone['mm'])} mm{by}")
            elif cap is not None and G * 1e-3 * SET_PER_BUILT > cap * (1 + 1e-9) and not got["met"] and typical < G:
                # FEAREQ-new1: the longest edge typed wins over the size typed - the next best, told with both numbers
                got.update(met=None, nearest=True,
                           delivered=f"{got['delivered']}, finer than the {MR._g(G)} mm asked so that no edge is over "
                                     f"{MR._g(float(s['max_edge_mm']))} mm")
            else:
                xyz = np.asarray(getattr(mesh, "xyz", ()), dtype=float).reshape(-1, 3)
                # NOTE-14: built far finer than asked - the same true thing the plan says, with why (finer_global)
                fin = MR.finer_global(row, G, typical,
                                      float(np.max(np.ptp(xyz, axis=0))) * mm_per_unit if len(xyz) else 0.0)
                why_finer = finer_why(plan, G) if not away else ""
                if fin is None and plan and not away and not got["met"] and typical < G:
                    # FEAREQ-new2: hardly an element is away from the plan's refined zones (a thin-walled part: every
                    # wall gets 2 elements through it) - finer than asked, and why
                    fin = {"met": None if MR.strictness(row) != "hard" else False, "finer_than_asked": True,
                           "delivered": f"elements are about {MR._g(round(typical, 2))} mm, finer than the {MR._g(G)} "
                                        "mm asked: nearly every element is at a hole, fillet, corner or thin wall, "
                                        "which need smaller elements"}
                    if fin["met"] is False:
                        fin.pop("finer_than_asked")
                if fin is not None and why_finer:
                    # PLAN-fea-33: the true reason, from the plan - and never "not met" for what no mesher can build
                    fin = {"met": None, "finer_than_asked": True,
                           "delivered": f"elements are about {MR._g(round(typical, 2))} mm, finer than the "
                                        f"{MR._g(G)} mm asked: {why_finer}"}
                if fin is not None:
                    got.update(fin)
        elif field == "max_edge":
            # FEAREQ-new1: a typed longest edge is a hard cap: met only with no element over it, else not met - how
            # many and the longest, never a target
            limit = float(s["max_edge_mm"])
            over = int((hi > limit * (1 + 1e-9)).sum())
            worst = float(hi.max()) if n else 0.0
            got = {"applied": True, "outside": over, "outside_pct": MR.pct(over, n), "worst": float(f"{worst:.6g}"),
                   "met": bool(n) and over == 0,
                   "delivered": (f"the longest edge is {MR._g(round(worst, 2))} mm" if not over else
                                 f"{over:,} of {n:,} elements have an edge over {MR._g(limit)} mm; the longest is "
                                 f"{MR._g(round(worst, 2))} mm")}
        elif field == "min_edge":
            limit = float(s[f"{field}_mm"])
            v = lo if field == "min_edge" else hi
            outside = int((v < limit).sum() if field == "min_edge" else (v > limit).sum())
            worst = float(v.min() if field == "min_edge" else v.max()) if n else 0.0
            got = {"applied": True, "outside": outside, "outside_pct": MR.pct(outside, n), "target": True,
                   "worst": float(f"{worst:.6g}"), "met": True if outside == 0 else None,
                   "delivered": "every element is inside it" if not outside else
                   MR.edge_words(field, outside, n, limit, worst)}
        elif field == "quadratic":
            got = ({"applied": True, "met": True, "delivered": "the solid elements are quadratic tetrahedra (10-node)"}
                   if order == 2 else
                   {"applied": False, "met": None, "delivered": "not applied - this mesh is linear tetrahedra"})
        elif field == "linear":
            got = _linear_row(mesh, order)
        elif field == "growth" or field.startswith("control:"):
            # NOTE-13: a control's row from the registry (the growth rate is one since the plan's seam applies it)
            from meshpipeline.engines import control_appliers as CA
            got = CA.report_row("fea_solid", field.split(":", 1)[-1], applied)
            if field == "control:wall_elements" and through_wall is not None:
                got = _through_row(req, got, float(through_wall))
        else:  # thickness; free_mesh, no_washers, structured; quads_only, triangles_only, max_triangle_percent
            got = {"applied": False, "met": None,
                   "delivered": f"not applied - {never_here(row, req) or 'a solid is meshed with tetrahedra'}"}
        rows.append({"id": row["id"], "field": field, "asked": row["asked"], **got,
                     **({"from": row["from"]} if row.get("from") else {}), **MR.carried(row)})
    if promises:
        # NOTE-36: each promise checked before meshing settles its row (not met / met differently), and one with no row
        # of its own gets one - every promise ends in one of three
        from meshpipeline.engines.promises import settle
        rows = settle(rows, promises)
    return MR.finish_report(rows, n, DEFINITIONS)


#: FEAW-new1: the one plain warning said with 4-node tetrahedra the user asked for
LINEAR_WARNING = "4-node tets are stiff in bending; stresses can be well off unless the mesh is fine"


def _linear_row(mesh, order: int) -> dict:
    """FEAW-new1: linear elements asked, against the delivered mesh: met when every element of it has 4 nodes (read
    off the mesh itself, not the plan), named by the element each file carries, with LINEAR_WARNING. A mesh still of
    10-node elements (a path that kept the quadratic order) is told so, never said met."""
    from meshpipeline.engines.fea_writers import LINEAR_WORDS
    els = np.asarray(mesh.elements)
    per = int(els.shape[1]) if els.ndim == 2 and len(els) else 0
    if per == 4 and int(order) == 1:
        return {"applied": True, "met": True, "warning": LINEAR_WARNING,
                "delivered": f"{LINEAR_WORDS}. {LINEAR_WARNING}"}
    return {"applied": False, "met": None,
            "delivered": "not applied - this mesh was built with 10-node tets (C3D10, CTETRA, SOLID187)"}


def _limit_row(lim: Mapping, m: Mapping[str, np.ndarray], n: int) -> dict:
    why = _limit_not_here(lim)
    if why:
        return {"applied": False, "met": None, "delivered": f"not applied - {why}"}
    return MR.limit_row(lim, m[FIGURES[(str(lim["measure"]), str(lim["op"]))]], n)


def _limit_not_here(lim: Mapping) -> str:
    _d, _range, _unit, name = MR.MEASURES[str(lim["measure"])]
    key = FIGURES.get((str(lim["measure"]), str(lim["op"])))
    if key is None or str(lim.get("shape") or "any") not in ("tet", "any"):
        return f"{name} of this kind is not a measure of tetrahedra"
    return ""


#: NOTE-new1: the asks a solid mesh never takes, and why - the one reason, said before meshing and with the result
_NEVER_HERE = {
    # FEAW-new1: linear elements are built (4-node tets), so they are no longer here
    "thickness": "a solid keeps the thickness of your CAD",
    **dict.fromkeys(("free_mesh", "no_washers", "structured"),
                    "washers and mapped quads are a shell mesh's; a solid is meshed with tetrahedra"),
    **dict.fromkeys(("quads_only", "triangles_only", "max_triangle_percent"), "a solid is meshed with tetrahedra"),
}


def never_here(row: Mapping, req: Mapping | None) -> str:
    """NOTE-new1: why a solid mesh never takes this row - the same reason its result row gives - else "" (it is
    built, or measured against what was built)."""
    field = str(row.get("field") or "")
    if field.startswith("limit:"):
        lim = next((x for x in (req or {}).get("limits") or [] if x.get("id") == row.get("id")), None)
        return _limit_not_here(lim) if lim and str(lim.get("measure")) in MR.MEASURES else ""
    return _NEVER_HERE.get(field, "")


def summary(rep: Mapping | None, not_applied: int | list = 0) -> str:
    return MR.summary(rep, kind="solid", not_applied=not_applied)


__all__ = ["typical_size", "AWAY_MIN_SHARE", "BAND_LOW", "CAP_RATIO", "CAP_REFIT_MARGIN", "DEFINITIONS", "FIGURES",
           "LINEAR_WARNING", "REFINED_WORDS", "RULE_REPORT", "RULE_SIZES", "SET_PER_BUILT", "WHOLE", "away_from_refined",
           "cap_set_m", "capped", "never_here", "part_ids", "plan_cap_m", "refit_cap", "report", "summary",
           "whole_sizes"]
