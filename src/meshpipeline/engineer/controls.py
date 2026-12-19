# Responsibility: The mesher's own controls as the engineer sets them (a size anywhere, a graded or expression size, automatic refinement on/off, layers, growth, element type and order, a count target, the engine), and the checks code makes on each: the places exist, the units are sane, and every number has a source.
# Boundaries: it checks; it never decides what the user meant. A value past a physical limit is WARNED about and kept
#             (the user wins); only a value no mesher can take (zero, negative, not a number) is refused.
# Collaborates with: engineer/tools.py (the ACT tools are made from these), engineer/gmsh_sizes.py (carries them out).
"""EVERY NUMBER HAS A SOURCE.

A number comes from one of three places, and the engineer says which with each command:

    {"from": "user",     "quote": "<the user's words, copied exactly>"}
    {"from": "measured", "look": "<the id of the LOOK result it came from, e.g. L4>"}
    {"from": "derived",  "how": "<the derivation in one line, e.g. 'plate measured 0.8 mm, so the boxes get 0.8 mm'>"}

Code checks only that the quote really is in the user's words, that the LOOK result exists, and that a derivation is
written out. It no longer asks that the number itself appear in the user's words - that old rule made every relative
ask ("same size as the plate", "half the base", "2x coarser than now") impossible.
"""
from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

#: the shape passes the engineer can run (engineer/routes/gmsh_fea.OPTIMISERS, plus straight midside nodes on a
#: quadratic mesh)
OPTIMISE_METHODS = ("netgen", "relocate", "untangle", "gmsh", "straight_midsides", "mmg", "mend")
#: the region tools a rework runs (engines/gmsh/fea_region_tools.REGION_TOOLS)
REWORK_TOOLS = ("remesh_size", "improve_quality", "move_nodes", "smooth_sizes", "n_through_wall", "edge_band", "layers")
#: the volume meshers the engineer is offered (gmsh's own three). fTetWild stays out (Areen, 16 Dec); the route's
#: fTetWild path was removed (clean-out E10, 18 Dec)
VOLUME_MESHERS = ("delaunay", "hxt", "frontal")
#: physical limits the model is told and code warns on (never refuses)
GROWTH_USUAL = (1.05, 1.5)
#: the far-field box's sides a domain command can set (CFD)
#: extra solver files the engineer may ask for (set_exports); .inp, .bdf, .cdb and .msh are always written
EXPORT_FORMATS = ("unv", "k", "med", "cgns")
#: of those, the ones built today (the rest are said as not yet)
EXPORTS_BUILT = ("unv",)
#: how an assembly's parts may be joined (set_joints)
JOINT_KINDS = ("bonded", "contact", "tie")
#: a gap past this share of the part's size joins faces far apart: warned, kept (the user's number wins)
WIDE_GAP_SHARE = 0.05
#: the quality limits the engineer may set (set_quality_limits)
QUALITY_LIMITS = ("max_non_ortho", "max_skewness", "max_aspect_ratio", "min_quality", "max_growth")
DOMAIN_SIDES = ("upstream", "downstream", "sides", "top", "bottom")
AXES = ("+x", "-x", "+y", "-y", "+z", "-z")
CELLS_NEED_OK = 20_000_000


def quote_found(quote: str, said: list[str]) -> bool:
    """Provenance, not intent: is this exact quote in what the user wrote (spacing and letter case aside)?"""
    q = " ".join(str(quote or "").split()).casefold()
    return bool(q) and any(q in " ".join(str(s or "").split()).casefold() for s in said)


def check_source(src: Any, *, said: list[str], looks: set[str]) -> str:
    """'' when the source is good, else what is wrong with it (the model reads this and fixes it)."""
    if not isinstance(src, dict):
        return "give a source: from user (quote), from measured (look id) or from derived (how)"
    kind = src.get("from")
    if kind == "user":
        if not quote_found(str(src.get("quote") or ""), said):
            return (f"the quote {src.get('quote')!r} is not in the user's words; copy their words exactly, or say "
                    "how you derived the number")
        return ""
    if kind == "measured":
        if str(src.get("look") or "") not in looks:
            return f"no LOOK result {src.get('look')!r} in this job; name the look id the number came from"
        return ""
    if kind == "derived":
        if len(str(src.get("how") or "").strip()) < 8:
            return "write the derivation out in one line (which measurement or words, and the arithmetic)"
        return ""
    return "a source is from user, from measured or from derived"


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _region_problem(r: dict[str, Any]) -> str:
    if "box" in r:
        return "" if isinstance(r["box"], list) and len(r["box"]) == 6 and all(_num(v) is not None for v in r["box"]) \
            else "a box is [xmin, ymin, zmin, xmax, ymax, zmax] in mm"
    if "sphere" in r:
        ok = isinstance(r["sphere"], list) and len(r["sphere"]) == 4 and all(_num(v) is not None for v in r["sphere"])
        return "" if ok and float(r["sphere"][3]) > 0 else "a sphere is [x, y, z, radius] in mm"
    if "point" in r:
        ok = isinstance(r["point"], list) and len(r["point"]) == 3 and all(_num(v) is not None for v in r["point"])
        return "" if ok and (_num(r.get("radius_mm")) or 0) > 0 else "a point needs [x, y, z] and radius_mm"
    if "cylinder" in r:
        ok = isinstance(r["cylinder"], list) and len(r["cylinder"]) == 7 and all(_num(v) is not None
                                                                                for v in r["cylinder"])
        return "" if ok and float(r["cylinder"][6]) > 0 else "a cylinder is [x1, y1, z1, x2, y2, z2, radius] in mm"
    if "cone" in r:
        c = r["cone"]
        ok = isinstance(c, list) and len(c) == 8 and all(_num(v) is not None for v in c)
        ok = ok and min(float(c[6]), float(c[7])) >= 0 and max(float(c[6]), float(c[7])) > 0 \
            and any(float(c[i]) != float(c[i + 3]) for i in range(3))
        return "" if ok else ("a cone is [x1, y1, z1, x2, y2, z2, radius1, radius2] in mm: two different end points, "
                              "a radius at each end (0 at a tip), not both 0")
    return "a place is a part (P3), a face (F12), an edge (E7), 'all', or a region {box|sphere|cylinder|cone|point}"


class Checker:
    """Checks one command at a time against the scene, the user's words and the LOOK log."""

    def __init__(self, exists: Callable[[str], bool], diag_mm: float, said: list[str], looks: set[str],
                 engines: dict[str, dict[str, Any]]):
        self.exists = exists
        self.diag = float(diag_mm or 1.0)
        self.said = said
        self.looks = looks
        self.engines = engines

    def places(self, refs: Any, what: str) -> str:
        if not isinstance(refs, list) or not refs:
            return f"{what}: name at least one place"
        for r in refs:
            if isinstance(r, dict):
                p = _region_problem(r)
                if p:
                    return f"{what}: {p}"
            elif not self.exists(str(r)):
                return f"{what}: {r!r} is not a part, face or edge of this model (LOOK to find the right number)"
        return ""

    def length(self, c: dict[str, Any], key: str, warnings: list[str]) -> str:
        v = _num(c.get(key))
        if v is None or v <= 0:
            return f"{key} must be a length above 0 mm"
        if v < self.diag * 1e-5:
            warnings.append(f"{key} {v:g} mm is under 1/100000 of the part's {self.diag:g} mm size: expect a huge "
                            "mesh or a mesher failure; tell the user")
        if v > self.diag * 2:
            warnings.append(f"{key} {v:g} mm is bigger than the whole part ({self.diag:g} mm)")
        return self.source(c, key)

    def source(self, c: dict[str, Any], key: str) -> str:
        src = (c.get("sources") or {}).get(key)
        why = check_source(src, said=self.said, looks=self.looks)
        return f"{key}: {why}" if why else ""

    def review(self, c: dict[str, Any]) -> tuple[list[str], list[str]]:
        """(problems that refuse the command, warnings that keep it)."""
        op = c.get("op")
        p: list[str] = []
        w: list[str] = []

        def add(msg: str) -> None:
            if msg:
                p.append(msg)

        if op == "size":
            add(self.places(c.get("where"), "where"))
            add(self.length(c, "size_mm", w))
        elif op == "graded_size":
            add(self.places(c.get("from"), "from"))
            if c.get("within"):
                add(self.places(c.get("within"), "within"))
            for key in ("near_mm", "far_mm", "over_mm"):
                add(self.length(c, key, w))
            near, far, over = (_num(c.get(k)) or 0 for k in ("near_mm", "far_mm", "over_mm"))
            if near and far and over and far > near:
                rate = (far - near) / over
                if rate > 0.5:
                    w.append(f"growing from {near:g} to {far:g} mm over {over:g} mm is a jump of more than about "
                             "1.5x per element; the mesher will smooth it")
        elif op == "quality_limits":
            given = [k for k in QUALITY_LIMITS if c.get(k) is not None]
            if not given:
                add("quality_limits: give at least one limit (" + ", ".join(QUALITY_LIMITS) + ")")
            for k in given:
                try:
                    v = float(c[k])
                except (TypeError, ValueError):
                    add(f"{k}: a number")
                    continue
                if v <= 0 or (k == "min_quality" and v > 1) or (k == "max_non_ortho" and v >= 90) or \
                        (k == "max_growth" and v <= 1):
                    add(f"{k}: {v:g} is not a limit a mesh can keep")
        elif op == "expression_size":
            if not str(c.get("expression") or "").strip():
                add("expression: write the size in mm as a gmsh expression of x, y, z (mm)")
            if c.get("within"):
                add(self.places(c.get("within"), "within"))
            add(self.source(c, "expression"))
        elif op == "auto_refinement":
            if not isinstance(c.get("on"), bool):
                add("on: true or false")
            if c.get("where"):
                add(self.places(c.get("where"), "where"))
            for key in ("points_per_circle", "elements_through_thickness"):
                if c.get(key) is not None:
                    v = _num(c.get(key))
                    if v is None or v < 1:
                        add(f"{key} must be 1 or more")
                    else:
                        add(self.source(c, key))
            if c.get("level_scale") is not None and not ((_num(c.get("level_scale")) or 0) > 0):
                add("level_scale: a mesh family level's size scale, above 0")
        elif op == "layers":
            add(self.places(c.get("where"), "where"))
            n = _num(c.get("count"))
            if n is None or n < 0 or n != int(n):
                add("count: a whole number of layers (0 removes them)")
            elif n:
                add(self.source(c, "count"))
                for key in ("first_mm", "total_mm"):
                    if c.get(key) is not None:
                        add(self.length(c, key, w))
                if c.get("growth") is not None:
                    g = _num(c.get("growth"))
                    if g is None or g <= 1.0:
                        add("growth must be above 1")
                    else:
                        add(self.source(c, "growth"))
                        if not GROWTH_USUAL[0] <= g <= GROWTH_USUAL[1]:
                            w.append(f"layer growth {g:g} is outside the usual {GROWTH_USUAL[0]}-{GROWTH_USUAL[1]}")
        elif op == "growth":
            g = _num(c.get("rate"))
            if g is None or g <= 1.0:
                add("rate must be above 1 (sizes grow about 1.2-1.5x per element)")
            else:
                add(self.source(c, "rate"))
                if not GROWTH_USUAL[0] <= g <= GROWTH_USUAL[1]:
                    w.append(f"growth {g:g} is outside the usual {GROWTH_USUAL[0]}-{GROWTH_USUAL[1]} per element")
        elif op == "elements":
            if not str(c.get("kind") or "").strip():
                add("kind: the element shape to make")
            if c.get("order") is not None and _num(c.get("order")) not in (1, 2):
                add("order is 1 (linear) or 2 (quadratic)")
        elif op == "flow":
            if str(c.get("direction") or "") not in ("+x", "-x", "+y", "-y", "+z", "-z"):
                add("direction: one of +x -x +y -y +z -z")
            else:
                add(self.source(c, "direction"))
        elif op == "count_target":
            n = _num(c.get("elements"))
            if n is None or n < 1:
                add("elements: a count above 0")
            else:
                add(self.source(c, "elements"))
                if n > CELLS_NEED_OK and (c.get("sources") or {}).get("elements", {}).get("from") != "user":
                    add(f"{int(n):,} elements is above about {CELLS_NEED_OK:,}: that needs the user's OK - ask them")
                w.append("counts are approximate: the mesher scales every size together to get near it")
        elif op == "optimise":
            if str(c.get("method") or "") not in OPTIMISE_METHODS:
                add("method: one of " + ", ".join(OPTIMISE_METHODS))
            if c.get("passes") is not None and (_num(c.get("passes")) or 0) < 1:
                add("passes: 1 or more")
        elif op == "rework":
            if str(c.get("tool") or "") not in REWORK_TOOLS:
                add("tool: one of " + ", ".join(REWORK_TOOLS))
            if not str(c.get("base") or "").startswith("b"):
                add("base: the build whose mesh is reworked (b3...)")
            w_ = c.get("where") or {}
            if not (w_.get("faces") or w_.get("box") or (w_.get("point") and w_.get("radius_mm"))):
                add("where: faces [F12...], a box [x0,y0,z0,x1,y1,z1] mm, or a point [x,y,z] with radius_mm")
            elif w_.get("faces"):
                add(self.places(list(w_["faces"]), "where.faces"))
        elif op == "small_features":
            if not isinstance(c.get("merge", True), bool) or not isinstance(c.get("size", True), bool):
                add("merge and size are true or false")
        elif op == "structured":
            places = [str(p) for p in (c.get("faces") or []) + (c.get("parts") or [])]
            if not places:
                add("faces (F12...) or parts (P1...) to mesh structured")
            else:
                add(self.places(places, "faces" if c.get("faces") else "parts"))
        elif op == "exports":
            got = [str(f).lower() for f in c.get("formats") or []]
            if not got or any(f not in EXPORT_FORMATS for f in got):
                add("formats: one or more of " + ", ".join(EXPORT_FORMATS))
        elif op == "group":
            if not str(c.get("name") or "").strip():
                add("name: what the group is called in the solver files (fixed, load_face, bolts...)")
            places = [str(p) for p in (c.get("faces") or []) + (c.get("parts") or [])]
            if not places or (c.get("faces") and c.get("parts")):
                add("faces (F12...) or parts (P1...), one or the other")
            else:
                add(self.places(places, "faces" if c.get("faces") else "parts"))
        elif op == "joints":
            if str(c.get("how") or "") not in JOINT_KINDS:
                add("how: one of " + ", ".join(JOINT_KINDS))
            pairs = c.get("pairs")
            if pairs is not None:
                if not isinstance(pairs, list) or not pairs:
                    add("pairs: a list of part pairs [['P1', 'P2'], ...], or leave it out for every pair that meets")
                else:
                    for pr in pairs:
                        if not isinstance(pr, list) or len(pr) != 2 or not all(str(r).startswith("P") for r in pr) \
                                or str(pr[0]) == str(pr[1]):
                            add(f"pairs: {pr!r} is not two different parts like ['P1', 'P2']")
                            break
                        bad = self.places([str(r) for r in pr], "pairs")
                        if bad:
                            add(bad)
                            break
            if c.get("gap_mm") is not None:
                add(self.length(c, "gap_mm", w))
                g = _num(c.get("gap_mm"))
                if g is not None and g > WIDE_GAP_SHARE * self.diag:
                    w.append(f"gap_mm {g:g} mm is over {WIDE_GAP_SHARE:.0%} of the part's {self.diag:g} mm size: faces "
                             "that far apart get joined; kept as set - tell the user")
        elif op == "volume_mesher":
            if str(c.get("algorithm") or "") not in VOLUME_MESHERS:
                add("algorithm: one of " + ", ".join(VOLUME_MESHERS))
        elif op == "mesh_faces_as_one":
            faces = c.get("faces")
            if not isinstance(faces, list) or len(faces) < 2 or not all(str(f).startswith("F") for f in faces):
                add("faces: two or more faces (F12, F13...) that touch")
            else:
                add(self.places(faces, "faces"))
        elif op == "domain":
            if str(c.get("unit") or "mm") not in ("mm", "lengths"):
                add("unit: mm, or lengths (the body's length along the flow)")
            keys = [k for k in DOMAIN_SIDES if c.get(k) is not None]
            for k in keys:
                v = _num(c.get(k))
                if v is None or v <= 0:
                    add(f"{k} must be above 0")
                else:
                    add(self.source(c, k))
            if c.get("far_cell_mm") is not None:
                add(self.length(c, "far_cell_mm", w))
            if not keys and c.get("far_cell_mm") is None and c.get("split_box") is None:
                add("give at least one of " + ", ".join(DOMAIN_SIDES) + ", far_cell_mm or split_box")
        elif op == "ground":
            if c.get("on", True):
                if str(c.get("up") or "") not in AXES:
                    add("up: which way is up in the file (+z, -y ...): the ground lies under the body")
                else:
                    add(self.source(c, "up"))
        elif op == "engine":
            name = str(c.get("name") or "")
            if name not in self.engines:
                add(f"engine: one of {', '.join(sorted(self.engines))}")
        else:
            add(f"unknown command {op!r}")
        return p, w
