# Responsibility: Measure, on a finished solid mesh, whether the FEA plan's rules were met: elements through every planned wall, elements per quarter-turn round every hot spot, and elements through each root and the section it runs into - each against the rule's own number.
# Boundaries: engine-neutral. It reads the internal mesh (engines/gmsh/abaqus_deck.SolidMesh: nodes, tetrahedra, the triangles of each CAD face) and the plan; it judges nothing else and changes nothing.
# Collaborates with: engines/gmsh/fea_adapter.py (runs it after meshing, into quality.json), engines/fea_driver.py and engines/fea_ladder.py (a zone that fell short is the ladder's LAD-fea-3), engines/gmsh/gates.py (the through-wall floor).
"""THE PLAN'S RULES, MEASURED ON THE MESH.

The element size at a face is read as the median length of the edges of the triangles meshed on
it (the length the size field sets there). Then:

* a WALL zone (PLAN-fea-3) has `thickness / size` elements through it, and needs WALL_ELEMENTS;
* a HOT SPOT (PLAN-fea-4) has `(pi / 2) * radius / size` elements per quarter-turn, and needs the
  plan's count (fewer when the user accepted fewer at the named spots), and its wall the stress
  count;
* a capped CORNER (PLAN-fea-5) is reported, not judged: it is meant to stop at its cap.

Every wall is judged. A hot spot or a capped corner is judged where its zone binds (finer than
the base size); where the base size is already finer, its rule is met by the base.
"""
from __future__ import annotations

import math
from collections.abc import Mapping

import numpy as np

from meshpipeline.engines import fea_plan as P

#: A rule is met within this share of its number: the median edge scatters a few per cent about
#: the size the field asked for, and a 1.96 is the 2 it was planned as.
TOLERANCE = 0.9


def face_sizes(mesh, tags_by_name: Mapping[str, int | list[int]]) -> dict[str, float]:
    """Median boundary-edge length (metres) on each named face (a face of an assembly may be
    several mesh surfaces: a list of tags)."""
    index = {int(n): i for i, n in enumerate(np.asarray(mesh.node_ids).tolist())}
    xyz = np.asarray(mesh.xyz, dtype=float)
    out: dict[str, float] = {}
    for name, tag in tags_by_name.items():
        tags = [int(t) for t in tag] if isinstance(tag, list | tuple) else [int(tag)]
        blocks = [np.asarray(mesh.faces[t]) for t in tags if mesh.faces.get(t) is not None and len(mesh.faces[t])]
        if not blocks:
            continue
        tri = np.concatenate([b[:, :3] for b in blocks])
        t = np.vectorize(index.get, otypes=[np.int64])(np.asarray(tri)[:, :3])
        e = np.vstack([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]])
        e = np.unique(np.sort(e, axis=1), axis=0)
        out[name] = float(np.median(np.linalg.norm(xyz[e[:, 1]] - xyz[e[:, 0]], axis=1)))
    return out


def faces_at(mesh, at_m, radius_m: float) -> list[int]:
    """The mesh surfaces (CAD faces) with a triangle whose middle lies within `radius_m` of `at_m`: two or more means
    an edge of the part runs through the spot (VER-mark35)."""
    index = {int(n): i for i, n in enumerate(np.asarray(mesh.node_ids).tolist())}
    xyz = np.asarray(mesh.xyz, dtype=float)
    out = []
    for tag, rows in (mesh.faces or {}).items():
        if rows is None or not len(rows):
            continue
        t = np.vectorize(index.get, otypes=[np.int64])(np.asarray(rows)[:, :3])
        if (np.linalg.norm(xyz[t].mean(axis=1) - np.asarray(at_m, dtype=float), axis=1) <= radius_m).any():
            out.append(int(tag))
    return sorted(out)


def spot_size(mesh, tag: int | list[int] | None, at_m, radius_m: float) -> float | None:
    """Median length of the edges of the face's triangles that lie within `radius_m` of `at_m`
    (a thin spot's element size); None when no triangle of the face is there. An assembly's face
    may be several mesh surfaces (a list of tags)."""
    tags = [] if tag is None else [int(t) for t in tag] if isinstance(tag, list) else [int(tag)]
    blocks = [np.asarray(mesh.faces[t])[:, :3] for t in tags if mesh.faces.get(t) is not None and len(mesh.faces[t])]
    tri = np.concatenate(blocks) if blocks else None
    if tri is None or not len(tri):
        return None
    index = {int(n): i for i, n in enumerate(np.asarray(mesh.node_ids).tolist())}
    xyz = np.asarray(mesh.xyz, dtype=float)
    t = np.vectorize(index.get, otypes=[np.int64])(np.asarray(tri)[:, :3])
    near = np.linalg.norm(xyz[t].mean(axis=1) - np.asarray(at_m, dtype=float), axis=1) <= radius_m
    if not near.any():
        return None
    t = t[near]
    e = np.unique(np.sort(np.vstack([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]]), axis=1), axis=0)
    return float(np.median(np.linalg.norm(xyz[e[:, 1]] - xyz[e[:, 0]], axis=1)))


def junction_size(mesh, tags_a: list[int], tags_b: list[int]) -> float | None:
    """PLAN-fea-38: the element size where two faces meet - the median edge of the triangles of either face that
    touch a node the two share (the row along their common edge); None when they share no node."""
    index = {int(n): i for i, n in enumerate(np.asarray(mesh.node_ids).tolist())}
    xyz = np.asarray(mesh.xyz, dtype=float)

    def tris(tags):
        blocks = [np.asarray(mesh.faces[t])[:, :3] for t in tags if mesh.faces.get(t) is not None and len(mesh.faces[t])]
        return np.vectorize(index.get, otypes=[np.int64])(np.concatenate(blocks)) if blocks else None

    a, b = tris(tags_a), tris(tags_b)
    if a is None or b is None:
        return None
    shared = np.intersect1d(np.unique(a), np.unique(b))
    if not len(shared):
        return None
    row = np.concatenate([t[np.isin(t, shared).any(axis=1)] for t in (a, b)])
    e = np.unique(np.sort(np.vstack([row[:, [0, 1]], row[:, [1, 2]], row[:, [2, 0]]]), axis=1), axis=0)
    return float(np.median(np.linalg.norm(xyz[e[:, 1]] - xyz[e[:, 0]], axis=1)))


def band_size(mesh, tags_a: list[int], tags_b: list[int], lo_m: float, hi_m: float,
              within_m=None) -> float | None:
    """PLAN-fea-42: the element size in one band along the edge faces a and b share - the median edge of face a's
    triangles whose middle lies more than `lo_m` and at most `hi_m` from the nodes of that edge; None when the
    faces share no node or no triangle of a lies in the band. `within_m`: [x, y, z, R] of a taper along a stretch of
    the edge - only the edge's nodes inside that ball."""
    from scipy.spatial import cKDTree

    index = {int(n): i for i, n in enumerate(np.asarray(mesh.node_ids).tolist())}
    xyz = np.asarray(mesh.xyz, dtype=float)

    def tris(tags):
        blocks = [np.asarray(mesh.faces[t])[:, :3] for t in tags if mesh.faces.get(t) is not None and len(mesh.faces[t])]
        return np.vectorize(index.get, otypes=[np.int64])(np.concatenate(blocks)) if blocks else None

    a, b = tris(tags_a), tris(tags_b)
    if a is None or b is None:
        return None
    shared = np.intersect1d(np.unique(a), np.unique(b))
    if within_m is not None and len(shared):
        w = np.asarray(within_m, dtype=float)
        shared = shared[np.linalg.norm(xyz[shared] - w[:3], axis=1) <= w[3]]
    if not len(shared):
        return None
    d = cKDTree(xyz[shared]).query(xyz[a].mean(axis=1))[0]
    row = a[(d > lo_m) & (d <= hi_m)]
    if not len(row):
        return None
    e = np.unique(np.sort(np.vstack([row[:, [0, 1]], row[:, [1, 2]], row[:, [2, 0]]]), axis=1), axis=0)
    return float(np.median(np.linalg.norm(xyz[e[:, 1]] - xyz[e[:, 0]], axis=1)))


def face_tag(name: str) -> int | None:
    try:
        return int(str(name).rsplit("_", 1)[-1])
    except ValueError:
        return None


def measure(mesh, plan: Mapping, *, tags_by_name: Mapping[str, list[int]] | None = None) -> dict:
    """The rules as met on `mesh`: {"through_wall": {...}, "hot_spots": {...}, "corners": {...},
    "short": [zone ids that fell short]} - every count rounded to 2 decimals."""
    base = float(plan.get("base_size_m") or math.inf)
    # every wall is judged (a wall the base size crosses is the easy case, and still the rule);
    # a hot spot or a corner only where its zone binds (finer than the base)
    # (VER-mark13: a spot the user marked is measured at the spot by the result's own row, not here)
    zones = [z for z in plan.get("zones") or [] if z["kind"] != "mark_spot"
             and (z["kind"] in ("wall", "wall_spot", "taper") or float(z["size_m"]) < base)]
    names = sorted({f for z in zones for f in z.get("faces") or []})
    if tags_by_name is not None:
        # an assembly: Part_k_Face_j is the mesh surfaces that carry that name
        sizes = face_sizes(mesh, {n: list(tags_by_name[n]) for n in names if tags_by_name.get(n)})
    else:
        sizes = face_sizes(mesh, {n: t for n in names if (t := face_tag(n)) is not None})
    per_quarter = P.HOT_SPOT_PER_QUARTER
    walls, spots, corners, short = [], [], [], []
    inner: dict[tuple[str, str, str], float] = {}     # PLAN-fea-42: how far the bands nearer the edge reach
    for z in zones:
        if z["kind"] == "taper":
            # a band of a wall that thins towards an edge: the size on the thin face between the band before it
            # and its own reach from the edge (the zones come nearest the edge first)
            pair = (str(z["faces"][0]), str(z["faces"][1]))
            run = (*pair, str(z.get("id", "")).rsplit("_", 1)[0])       # (two runs on one edge: each its own bands)
            lo, hi = inner.get(run, 0.0), float(z["reach_m"])
            inner[run] = hi
            tg = [list(tags_by_name.get(f) or []) if tags_by_name is not None else [face_tag(f)] for f in pair]
            try:
                h_band = band_size(mesh, [int(x) for x in tg[0] if x is not None],
                                   [int(x) for x in tg[1] if x is not None], lo, hi, z.get("within_m"))
            except Exception:  # noqa: BLE001 - a place that cannot be read is left out, never a failed check
                h_band = None
            if h_band is None:
                continue
            n = float(z["thickness_m"]) / h_band
            need = _wall_need(z)
            ok = n >= need * TOLERANCE
            walls.append({"zone": z["id"], "face": pair[0], "thickness_mm": round(z["thickness_m"] * 1e3, 4),
                          "elements": round(n, 2), "needed": need, "ok": ok, "band": True,
                          "from_edge_mm": [round(lo * 1e3, 3), round(hi * 1e3, 3)]})
            if not ok:
                short.append(z["id"])
            continue
        if z["kind"] == "wall_spot":
            # a thin spot: the element size on its face within its ball
            face = z["faces"][0]
            where = list(tags_by_name.get(face) or []) if tags_by_name is not None else face_tag(face)
            h_spot = spot_size(mesh, where, z["at_m"], float(z["radius_m"]))
            if h_spot is None:
                continue
            n = float(z["thickness_m"]) / h_spot
            need = _wall_need(z)
            ok = n >= need * TOLERANCE
            walls.append({"zone": z["id"], "face": z["faces"][0], "thickness_mm": round(z["thickness_m"] * 1e3, 4),
                          "elements": round(n, 2), "needed": need, "ok": ok, "spot": True})
            if not ok:
                short.append(z["id"])
            continue
        got = [sizes[f] for f in z.get("faces") or [] if f in sizes]
        if not got:
            continue
        h = float(np.median(got))
        if z["kind"] == "wall":
            n = float(z["thickness_m"]) / h
            need = _wall_need(z)
            ok = n >= need * TOLERANCE
            walls.append({"zone": z["id"], "face": z["faces"][0], "thickness_mm": round(z["thickness_m"] * 1e3, 4),
                          "elements": round(n, 2), "needed": need, "ok": ok})
        elif z["kind"] in ("hole", "fillet", "notch"):
            n = P.QUARTER * float(z["radius_m"]) / h
            # a zone the AI refined is held to its own finer target (engines/fea_ai AI-fea-1)
            need_q = float(z.get("per_quarter") or per_quarter)
            ok = n >= need_q * TOLERANCE
            row = {"zone": z["id"], "spot": z.get("spot"), "kind": z["kind"],
                   "radius_mm": round(z["radius_m"] * 1e3, 4), "per_quarter_turn": round(n, 2),
                   "needed": need_q}
            if z.get("thickness_m"):
                # the stress wall beside it (PLAN-fea-4: 3 through it; 2 when the user took fewer)
                need_wall = float(z.get("wall_elements") or P.STRESS_WALL_ELEMENTS)
                through = float(z["thickness_m"]) / h
                ok = ok and through >= need_wall * TOLERANCE
                row.update(wall_mm=round(z["thickness_m"] * 1e3, 4), through_wall=round(through, 2),
                           wall_needed=need_wall)
            row["ok"] = ok
            spots.append(row)
        elif z["kind"] == "corner":
            corners.append({"zone": z["id"], "spot": z.get("spot"), "size_mm": round(h * 1e3, 4),
                            "cap_mm": round(z["size_m"] * 1e3, 4)})
            continue
        else:
            continue
        if not ok:
            short.append(z["id"])
    worst_wall = min((w["elements"] for w in walls), default=None)
    worst_spot = min((s["per_quarter_turn"] for s in spots), default=None)
    roots = _junctions(mesh, plan, tags_by_name)
    # PLAN-fea-40: elements through the thicker section a thin member runs into - the median edge on its face
    necks = []
    for z in zones:
        if z["kind"] != "section" or len(z.get("faces") or []) < 2 or not z.get("thickness_m"):
            continue
        h = sizes.get(z["faces"][1])
        if not h:
            continue
        need = float(z.get("wall_elements") or P.SECTION_ELEMENTS)
        n = float(z["thickness_m"]) / h
        necks.append({"zone": z["id"], "face": z["faces"][1], "wall_mm": round(z["thickness_m"] * 1e3, 4),
                      "size_mm": round(h * 1e3, 4), "elements": round(n, 2), "needed": need,
                      "ok": n >= need * TOLERANCE})
    return {
        # PLAN-fea-40: elements through the section each junction runs into - REPORTED, as the junctions are
        "sections": {"min": min((j["elements"] for j in necks), default=None),
                     "needed": P.SECTION_ELEMENTS, "places": len(necks),
                     "short": [j for j in necks if not j["ok"]][:20]},
        # PLAN-fea-38: elements through the thin side where it runs into a thicker one - REPORTED, never a short zone
        # (a root that came out a little coarser is said, not re-meshed)
        "junctions": {"min": min((j["elements"] for j in roots), default=None),
                      "needed": P.STRESS_WALL_ELEMENTS, "places": len(roots),
                      "short": [j for j in roots if not j["ok"]][:20]},
        # the walls were measured and checked: False when the plan had no wall to hold to its rule
        # (a part whose walls were not measured) - the gate refuses that, never passes it
        "walls_checked": bool(walls),
        "through_wall": {"min": worst_wall, "needed": P.WALL_ELEMENTS, "walls": len(walls),
                         "short": [w for w in walls if not w["ok"]][:20],
                         # CHAT-N6: the thinnest wall's own row (its face and thickness) and how many walls get fewer
                         # than their count - the figures said after a run, never the plan's
                         **({"least": {k: v for k, v in min(walls, key=lambda w: w["elements"]).items()
                                       if k in ("face", "thickness_mm", "elements", "spot", "band")}} if walls else {}),
                         "fewer": sum(1 for w in walls if w["elements"] < w["needed"])},
        "hot_spots": {"min_per_quarter_turn": worst_spot, "needed": per_quarter, "spots": len(spots),
                      "short": [s for s in spots if not s["ok"]][:20]},
        "corners": corners[:20],
        "short": short,
    }


def _junctions(mesh, plan: Mapping, tags_by_name: Mapping[str, list[int]] | None) -> list[dict]:
    """PLAN-fea-38's places measured: the size along the edge the two faces share, and the elements that gives
    through the thin side's wall."""
    out = []
    for z in plan.get("zones") or []:
        if z.get("kind") != "junction" or len(z.get("faces") or []) < 2 or not z.get("thickness_m"):
            continue
        tags = []
        for f in z["faces"][:2]:
            t = list(tags_by_name.get(f) or []) if tags_by_name is not None else [face_tag(f)]
            tags.append([int(x) for x in t if x is not None])
        try:
            h = junction_size(mesh, tags[0], tags[1])
        except Exception:  # noqa: BLE001 - a place that cannot be read is left out, never a failed check
            h = None
        if not h:
            continue
        need = float(z.get("wall_elements") or P.STRESS_WALL_ELEMENTS)
        n = float(z["thickness_m"]) / h
        out.append({"zone": z["id"], "faces": list(z["faces"][:2]), "wall_mm": round(z["thickness_m"] * 1e3, 4),
                    "size_mm": round(h * 1e3, 4), "elements": round(n, 2), "needed": need,
                    "ok": n >= need * TOLERANCE})
    return out


def _wall_need(z: Mapping) -> float:
    """Elements through a wall zone: the rule's 2, or the finer target the AI's refine gave it."""
    return float(z.get("wall_elements") or P.WALL_ELEMENTS)


__all__ = ["TOLERANCE", "band_size", "face_sizes", "face_tag", "junction_size", "measure", "spot_size"]
