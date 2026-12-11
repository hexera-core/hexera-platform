# Responsibility: MESH-24 - at mesh time, give every CAD edge far shorter (and every face far narrower) than the element size the plan puts beside it elements of its own length (width) there (a size field on the edge, growing at the plan's rate), so the triangles and tetrahedra pinned to its two end nodes are well shaped instead of slivers.
# Boundaries: gmsh model in, size-field specs and a record out; it never changes the CAD, never merges anything (MESH-9 does, for the far smaller edges it can mesh through) and never sizes a curve a MESH-9 compound meshes. Its added elements are bounded by a budget read from the plan's own estimate.
# Collaborates with: engines/gmsh/fea_adapter.py (size_fields builds the fields with the plan's; quality.json `fea_short_edges`), engines/gmsh/fea_tiny.local_floor (the smallest size the plan can put on each face), docs/RULES.md MESH-24.
"""MESH-24: A SHORT CAD EDGE (A NARROW FACE) GETS ELEMENTS OF ITS OWN SIZE.

Every CAD edge is a chain of mesh edges, and both of its end points are mesh nodes. Where an edge is far
shorter than the element size beside it - a fillet that runs out a few hundredths of a millimetre before a
corner, a round that stops just short of a face - its two end nodes sit that close together inside
triangles and tetrahedra the plan sized for elements ten or a hundred times longer: those elements are
slivers (C5 knuckle, demo dry run 2 Nov: 0.027 mm edges where three fillets run out, beside 0.5 mm
elements: aspect 153, dihedral angles 1.6 and 176.8 degrees). Optimisers cannot move them: the nodes are
the CAD's own vertices.

Ansys and Abaqus resolve such an edge by meshing it at its own length (a local edge sizing); here:

* An edge is SHORT when it is under SHORT_SHARE of the smallest element size the plan can put on any face
  it bounds (fea_tiny.local_floor: the plan's zones read the way MESH-6 bounds them), and MESH-9 does not
  mesh through it (a compound curve).
* A face is NARROW when its width (twice its area over its perimeter, as MESH-9 reads it) is under the same
  share of the smallest planned size on it or its neighbours: the same sliver, drawn along a strip. Where that
  box-read floor says no, the size planned ALONG the strip (planned_along: exact distances from points on its
  edges) decides - a fine zone whose box merely comes near no longer hides it (Dec 2026).
* Curves of no length (poles) and curves bounding a single face (seams) pin no two nodes together and are
  never sized.
* Each gets a gmsh Distance field on itself and a Threshold: SIZE_PER_LENGTH times its length within its own
  length of it, then growing at the plan's rate (as every zone of the plan grows) to the base size. The
  triangles at its end nodes are then about as long as they are wide, and so are the tetrahedra on them.
* A narrow face and the short edges that bound it are ONE unit: sized together or left together.
* THE BUDGET: the elements those fields add are estimated from the plan's own element density (per_h3);
  should all of them come to more than BUDGET_SHARE of the plan's estimate (and BUDGET_FLOOR elements: a part of 18,000 elements was taken to 262,000 by a floor of 200,000 on the FEA corpus, 3 Nov), the
  shortest edges against their neighbours' size are sized first, until the budget is used - the record says
  how many were left as drawn.

Nothing else moves: an edge at a normal length is untouched, and a part with no short edge has no new
field - the same mesh, to the byte.
"""
from __future__ import annotations

import math
from typing import Any

from meshpipeline.settings.env import optional_env

#: MESH-24: an edge shorter than this share of the smallest planned element beside it is short (an aspect
#: of about 1 / SHORT_SHARE pinned to its end nodes; the production limit is 20)
SHORT_SHARE = 0.1
#: ...and is sized at this many times its own length (the triangle on it then about equilateral)
SIZE_PER_LENGTH = 1.5
#: a curve shorter than this share of the base size (a tenth of the part) is a degenerate one (a pole, a zero-length
#: edge), never sized
DEGENERATE_SHARE = 1e-6
#: the added elements may come to this share of the plan's estimate...
BUDGET_SHARE = 0.25
#: ...and never fewer than this many elements in all
BUDGET_FLOOR = 25_000
#: the rule
RULE = "MESH-24"
#: a narrow face's planned size ALONG it is read at about this many points on its edges...
ALONG_POINTS = 64
#: ...and is the size at this share of them (the median: a strip that runs mostly under coarse elements is narrow,
#: though one end meets a fine zone)
ALONG_SHARE = 0.5
#: ...read no farther than this many times the size that makes the face narrow (the elements a strip's field
#: adds hardly depend on the size it grows to that far off: the density falls as the cube of the size)
ALONG_CAP = 4.0


def _edge_points(gmsh, f: int, n: int = ALONG_POINTS):
    """About `n` points on face `f`'s edges, spread by length (an untrimmed surface's parameter box can lie far
    outside the face; its edges never do)."""
    import numpy as np

    curves = sorted({abs(int(t)) for _d, t in gmsh.model.getBoundary([(2, int(f))], oriented=False,
                                                                       combined=False)})
    lens = [_length(gmsh, c) for c in curves]
    total = sum(lens)
    pts = []
    for c, length in zip(curves, lens):
        if total <= 0 or length <= 0:
            continue
        try:
            lo, hi = gmsh.model.getParametrizationBounds(1, c)
            us = np.linspace(float(lo[0]), float(hi[0]), max(2, int(round(n * length / total))))
            pts.append(np.asarray(gmsh.model.getValue(1, c, us.tolist()), dtype=float).reshape(-1, 3))
        except Exception:  # noqa: BLE001,S112 - a curve gmsh cannot evaluate adds no points
            continue
    return np.concatenate(pts) if pts else np.zeros((0, 3))


def runs_to_cusp(gmsh, f: int, cusps: list[list[float]], extent: float) -> bool:
    """Whether one of the plan's cusps (PLAN-fea-10, model units) lies on narrow face `f` - within the spacing of
    the points read on its edges. A strip that runs out to a point is spoiled there whatever its size: elements
    of its own width only spoil more of them (abc_00014702_015's Face_156, a lab piece: 38 elements past the
    limits as drawn, 83 sized). It stays as the box floor reads it, its spoiled elements set aside at the cusp."""
    import numpy as np

    if not cusps:
        return False
    pts = _edge_points(gmsh, f)
    if not len(pts):
        return False
    tol = 2.0 * float(extent) / ALONG_POINTS
    c = np.asarray(cusps, dtype=float).reshape(-1, 3)
    return bool((np.linalg.norm(c[:, None, :] - pts[None, :, :], axis=2).min(axis=1) <= tol).any())


def along_sources(gmsh, plan: dict, tags_of) -> list[dict]:
    """The plan's zone groups finer than the base as size_fields builds them - size, reach, the entities they are
    held to (faces; an edge group's shared curves) and those entities' boxes - read once for every strip."""
    from meshpipeline.engines.fea_size_field import group_zones
    from meshpipeline.engines.gmsh.fea_adapter import _boxes, _shared_curves

    base = float(plan["base_size_m"])
    out = []
    for g in group_zones(plan.get("zones") or []):
        size = float(g["size"])
        if size >= base:
            continue
        tags = sorted({t for fn in g.get("faces") or [] for t in tags_of(fn)})
        if g.get("part"):
            out.append({"size": size, "part": set(tags)})
            continue
        if g.get("along"):
            # VER-mark35: a mark asked along the edge through it - that edge's curves; none there: its faces (a ball)
            from meshpipeline.engines.gmsh.fea_adapter import edge_at
            src = edge_at(gmsh, tags, [float(v) for v in g["along"]]) if tags else []
            dim, src = (1, src) if src else (2, tags)
        elif g.get("edge"):
            dim, src = 1, sorted({c for a, b in (fs for fs in g.get("edges") or [] if len(fs) == 2)
                                  for ta in tags_of(a) for tb in tags_of(b) for c in _shared_curves(gmsh, ta, tb)})
        else:
            dim, src = 2, tags
        if src:
            out.append({"size": size, "reach": float(g.get("reach") or 0.0), "dim": dim, "tags": src,
                        "boxes": _boxes(gmsh, [(dim, t) for t in src], 0.0)})
    # the finest first: a strip under a fine zone is known to be no strip at the first entities read
    return sorted(out, key=lambda g: (float(g["size"]), "part" in g, g.get("dim", 0), g.get("tags", [0])[:1]))


def planned_along(gmsh, plan: dict, f: int, tags_of, *, cap: float | None = None, need: float | None = None,
                  sources: list[dict] | None = None) -> float:
    """MESH-24 (Dec 2026): the element size the plan puts ALONG face `f` - at points on its edges, the lowest size
    of every zone group by its exact distance to the group's entities - at ALONG_SHARE of the points. Read only
    up to `cap` (a group whose law cannot come under it there is not measured; the answer is at most `cap`): the
    question is whether the strip is far narrower than its elements, never the size a long way off. `need`: the
    reading stops as soon as the answer is known to be under it (the finest groups and nearest entities first)."""
    import numpy as np

    from meshpipeline.engines.gmsh.fea_adapter import _box_gap, _threshold_low

    base = float(plan["base_size_m"])
    top = min(base, float(cap)) if cap else base
    g1 = max(float(plan.get("growth") or 1.3) - 1.0, 1e-6)
    pts = _edge_points(gmsh, f)
    if not len(pts):
        return top
    flat = pts.reshape(-1).tolist()
    box = np.concatenate([pts.min(axis=0), pts.max(axis=0)])
    low = np.full(len(pts), top)

    def answer() -> float:
        return float(min(top, np.quantile(low, ALONG_SHARE)))

    for g in sources if sources is not None else along_sources(gmsh, plan, tags_of):
        size = float(g["size"])
        if size >= top:
            continue
        if "part" in g:
            if int(f) in g["part"]:
                low = np.minimum(low, size)
            continue
        reach = float(g["reach"])
        dmax = reach + (base - size) / g1
        gaps = _box_gap(g["boxes"], box)
        for k in sorted(range(len(gaps)), key=lambda i: (gaps[i], i)):
            # where this group's law comes to the coarsest size still read: nothing it holds farther off matters
            if gaps[k] >= reach + (float(low.max()) - size) / g1:
                break
            try:
                xyz = np.asarray(gmsh.model.getClosestPoint(g["dim"], g["tags"][k], flat)[0],
                                 dtype=float).reshape(-1, 3)
            except Exception:  # noqa: BLE001 - an entity gmsh cannot project onto is read by its box
                xyz = None
            # gmsh projects onto the UNTRIMMED surface (curve): a plane's projection can be zero a long way from
            # the face. The distance to the entity's box is a floor too; the larger of the two is read
            b = g["boxes"][k]
            dist = np.linalg.norm(np.maximum(0.0, np.maximum(b[:3] - pts, pts - b[3:])), axis=1)
            if xyz is not None and len(xyz) == len(pts):
                dist = np.maximum(dist, np.linalg.norm(xyz - pts, axis=1))
            low = np.minimum(low, _threshold_low(dist, size, base, reach, dmax))
            if need is not None and answer() < need:
                return answer()
    return answer()


def _length(gmsh, c: int) -> float:
    try:
        return float(gmsh.model.occ.getMass(1, int(c)))
    except Exception:  # noqa: BLE001 - a curve OpenCASCADE cannot measure is not sized here
        return 0.0


def added_elements(size: float, base: float, growth: float, per_h3: float, length: float,
                   extent: float = 0.0) -> float:
    """Roughly how many elements one MESH-24 field adds: size `size` within `length` of its edge (or face),
    then growing at `growth` - 1 per unit distance to `base`, at the plan's density `per_h3` elements per cube
    of the local size, less what the base size would have put there. An edge's field is a graded ball; a
    narrow face's (`extent`: its length) a graded tube along it."""
    g1 = max(float(growth) - 1.0, 1e-6)
    reach = float(length) + (float(base) - float(size)) / g1
    n, steps = 0.0, 64
    for k in range(steps):
        r0, r1 = reach * k / steps, reach * (k + 1) / steps
        r = 0.5 * (r0 + r1)
        h = float(size) if r <= length else min(float(base), float(size) + (r - float(length)) * g1)
        shell = (2.0 * math.pi * r * float(extent) if extent > 0 else 4.0 * math.pi * r * r) * (r1 - r0)
        n += shell * float(per_h3) * (1.0 / h ** 3 - 1.0 / float(base) ** 3)
    return max(n, 0.0)


def _width(gmsh, s: int) -> tuple[float, float]:
    """A face's width (twice its area over its perimeter, as MESH-9 reads it) and its length (half the
    perimeter)."""
    try:
        area = float(gmsh.model.occ.getMass(2, int(s)))
    except Exception:  # noqa: BLE001 - a face OpenCASCADE cannot measure is not sized here
        return 0.0, 0.0
    per = sum(_length(gmsh, abs(int(t))) for _d, t in gmsh.model.getBoundary([(2, int(s))], oriented=False,
                                                                          combined=False))
    return (2.0 * area / per, 0.5 * per) if per > 0 else (0.0, 0.0)


def plan_short(gmsh, plan: dict, *, face_tags: dict[str, list[int]] | None = None,
               skip: set[int] | None = None, skip_faces: set[int] | None = None) -> dict:
    """MESH-24's decisions on the current (synchronised, not yet meshed) model at the plan's sizes as the
    model reads them: {"edges": [{"dim": 1 | 2, "tag", "feature_m" (an edge's length, a face's width),
    "local_m", "size_m", "added"}...] (sized), "left": n (left as drawn by the budget), "budget": elements,
    "added": elements}. `skip`: curves a MESH-9 compound meshes through; `skip_faces`: faces it merged."""
    from meshpipeline.engines.gmsh.fea_tiny import local_floor

    base = float(plan["base_size_m"])
    growth = float(plan.get("growth") or 1.3)
    per_h3 = float(plan.get("per_h3") or 4.5)
    skip = {int(c) for c in skip or ()}
    skip_faces = {int(f) for f in skip_faces or ()}
    floor_len = DEGENERATE_SHARE * base

    def tags_of(name: str) -> list[int]:
        if face_tags is not None:
            return [int(t) for t in face_tags.get(str(name)) or []]
        try:
            return [int(str(name).rsplit("_", 1)[-1])]
        except ValueError:
            return []

    # candidates by the base size first (the local size is never above it): (dim, tag) -> (feature, extent,
    # the faces whose planned size it is held against)
    cand: dict[tuple[int, int], tuple[float, float, list[int]]] = {}
    for _d, c in gmsh.model.getEntities(1):
        c = int(c)
        if c in skip:
            continue
        length = _length(gmsh, c)
        if not floor_len < length < SHORT_SHARE * base:
            continue
        faces = sorted({int(s) for s in gmsh.model.getAdjacencies(1, c)[0]})
        # a curve of no length (a pole), or one bounding a single face (a seam), pins no two nodes together
        if len(faces) >= 2:
            cand[(1, c)] = (length, 0.0, faces)
    for _d, f in gmsh.model.getEntities(2):
        f = int(f)
        if f in skip_faces:
            continue
        width, extent = _width(gmsh, f)
        if not 0.0 < width < SHORT_SHARE * base:
            continue
        near = {int(n) for _dd, c in gmsh.model.getBoundary([(2, f)], oriented=False, combined=False)
                for n in gmsh.model.getAdjacencies(1, abs(int(c)))[0]}
        cand[(2, f)] = (width, extent, sorted(near | {f}))
    empty = {"edges": [], "left": 0, "budget": 0, "added": 0}
    if not cand:
        return empty
    floor = local_floor(gmsh, plan, sorted({(2, f) for _w, _e, fs in cand.values() for f in fs}), tags_of)
    rows: list[dict[str, Any]] = []
    sources = None
    cusps = [[float(v) for v in c["at_m"]] for c in plan.get("cusps") or [] if c.get("at_m") is not None]
    for (d, t), (feature, extent, faces) in sorted(cand.items()):
        local = min(floor.get((2, f), base) for f in faces)
        if (feature >= SHORT_SHARE * local and d == 2 and (optional_env("FEA_SHORT_ALONG", "on") or "on") != "off"
                and not runs_to_cusp(gmsh, t, cusps, extent)):
            # the box floor is the finest zone whose BOX comes near: along a long strip that is often a fine zone
            # millimetres away. Held instead against the size planned ALONG the strip itself (Dec 2026), read out
            # to ALONG_CAP times the size that would make it narrow
            if sources is None:
                sources = along_sources(gmsh, plan, tags_of)
            local = max(local, planned_along(gmsh, plan, t, tags_of, cap=ALONG_CAP * feature / SHORT_SHARE,
                                             need=feature / SHORT_SHARE, sources=sources))
        if feature >= SHORT_SHARE * local:
            continue
        size = SIZE_PER_LENGTH * feature
        rows.append({"dim": d, "tag": t, "feature_m": feature, "local_m": local, "size_m": size,
                     "added": added_elements(size, local, growth, per_h3, feature, extent)})
    if not rows:
        return empty
    est = float((plan.get("estimate") or {}).get("elements") or 0.0)
    budget = max(BUDGET_FLOOR, BUDGET_SHARE * est)
    # ONE UNIT a narrow face and the short edges that bound it: sized together or left together (an end edge
    # sized without its strip grades the strip's own slivers into worse ones: the runout block, 2 Nov)
    narrow = {int(r["tag"]) for r in rows if r["dim"] == 2}
    unit_of: dict[tuple[int, int], int] = {}
    for r in rows:
        if r["dim"] == 1:
            owners = sorted(f for f in narrow if r["tag"] in {abs(int(t)) for _d, t in gmsh.model.getBoundary(
                [(2, f)], oriented=False, combined=False)})
            if owners:
                unit_of[(1, int(r["tag"]))] = owners[0]
    units: dict[tuple[int, int], list[dict]] = {}
    for r in rows:
        dt = (int(r["dim"]), int(r["tag"]))
        key = (2, unit_of[dt]) if dt in unit_of else dt
        units.setdefault(key, []).append(r)
    kept, used = [], 0.0
    # the smallest against their neighbours' size first (the worst slivers), then by entity
    for _key, rs in sorted(units.items(), key=lambda kv: (min(r["feature_m"] / r["local_m"] for r in kv[1]), kv[0])):
        cost = sum(r["added"] for r in rs)
        if used + cost > budget:
            continue
        kept += rs
        used += cost
    kept.sort(key=lambda r: (r["dim"], r["tag"]))
    return {"edges": kept, "left": len(rows) - len(kept), "budget": int(budget), "added": int(used)}


def fields(gmsh, short: dict, base: float, growth: float) -> tuple[list[int], list[dict]]:
    """The gmsh fields of MESH-24's sized edges and faces, and their MESH-6 bounds rows
    (fea_adapter.reach_restricted)."""
    from meshpipeline.engines.gmsh.fea_adapter import _sampling

    g1 = max(float(growth) - 1.0, 1e-6)
    ids, bounds = [], []
    for r in short.get("edges") or []:
        size, feature, d, t = float(r["size_m"]), float(r["feature_m"]), int(r["dim"]), int(r["tag"])
        dist = gmsh.model.mesh.field.add("Distance")
        n = 20 if d == 1 else _sampling(gmsh, [t], size)
        gmsh.model.mesh.field.setNumbers(dist, "CurvesList" if d == 1 else "SurfacesList", [t])
        gmsh.model.mesh.field.setNumber(dist, "Sampling", n)
        th = gmsh.model.mesh.field.add("Threshold")
        dist_max = feature + (float(base) - size) / g1
        for key, val in (("InField", dist), ("SizeMin", size), ("SizeMax", float(base)), ("DistMin", feature),
                         ("DistMax", dist_max)):
            gmsh.model.mesh.field.setNumber(th, key, float(val))
        ids.append(th)
        bounds.append({"field": th, "dim": d, "tags": [t], "size": size, "reach": feature,
                       "dist_max": dist_max, "sampling": int(n)})
    return ids, bounds


def record(short: dict, scale: float = 1.0, face_name=None) -> dict:
    """quality.json's `fea_short_edges`: how many edges were sized, the shortest (mm), how many the budget
    left as drawn."""
    rows = short.get("edges") or []
    mm = 1000.0 / float(scale or 1.0)
    edges = [r for r in rows if int(r["dim"]) == 1]
    faces = [r for r in rows if int(r["dim"]) == 2]
    # the narrow faces by name, their width and the size planned beside them (`face_name`: tag -> CAD name)
    named = ({"narrow_faces": [{"face": face_name(int(r["tag"])), "width_mm": round(float(r["feature_m"]) * mm, 4),
                                "beside_mm": round(float(r["local_m"]) * mm, 3)} for r in faces]}
             if face_name is not None and faces else {})
    return {"rule": RULE, "edges": len(edges), "faces": len(faces), "left": int(short.get("left") or 0), **named,
            "shortest_mm": round(min(float(r["feature_m"]) for r in edges) * mm, 6) if edges else None,
            "narrowest_mm": round(min(float(r["feature_m"]) for r in faces) * mm, 6) if faces else None,
            "added_estimate": int(short.get("added") or 0)}


def words(rec: dict) -> str:
    """The review's line on the narrow faces given elements of their own width ('' when none was)."""
    faces = [r for r in rec.get("narrow_faces") or [] if isinstance(r, dict)]
    if not faces or rec.get("kept") == "as drawn":
        return ""
    shown = ", ".join(f"{r['face']} ({r['width_mm']:g} mm wide, {r['beside_mm']:g} mm elements beside it)"
                      for r in faces[:6])
    more = f" and {len(faces) - 6} more" if len(faces) > 6 else ""
    return (f"{len(faces)} CAD face(s) far narrower than the elements beside them got elements of their own width, "
            f"so no element is built across them: {shown}{more}.")


__all__ = ["ALONG_CAP", "ALONG_POINTS", "ALONG_SHARE", "BUDGET_FLOOR", "BUDGET_SHARE", "RULE", "SHORT_SHARE",
           "SIZE_PER_LENGTH", "added_elements", "along_sources", "fields", "planned_along", "plan_short", "record",
           "words"]
