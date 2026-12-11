# Responsibility: THE USER'S MESH REQUIREMENTS ON A SHELL MESH (SHMESH-24..26): turn the checked set read from their notes (engines/mesh_requirements) into what the shell mesher works with - the sizes of the plan (a global size, the shortest and longest edge, growth), the limits in force the tidy-up steps aim at (engines/shell_quality.InForce), the element kind - and, on the built mesh, say for every requirement what was asked and what was delivered: how many elements and what percent lie outside it.
# Boundaries: pure over plain data and numpy; no engine, no file, no model. Nothing here can fail a mesh: a requirement that cannot be met is aimed at, the mesh is delivered, and the row says by how much it was missed. With no requirement every function returns today's values (limits_in_force(None) is shell_quality.IN_FORCE; size_plan(rows, None) changes nothing).
# Collaborates with: engines/gmsh/shell_adapter.py (applies the sizing and the limits in force, measures the report), engines/shell_quality.py (the figures and the steps), engines/shell_run.py and engines/shell_delivery.py (the record and the result's rows), engines/mixed_run.py (the shell part of a mixed mesh).
"""HOW EACH FIGURE OF A USER'S LIMIT IS MEASURED when they name no tool - the common pre-processor definitions:

* warpage (degrees): the quad split along each diagonal, the angle between the two triangles' normals, the larger of
  the two (0 for a flat quad; a triangle has none).
* Jacobian: the smallest over the largest determinant of the Jacobian at the 2 x 2 Gauss points, in the element's
  mean plane (1 for a parallelogram; 1 for a flat 3-node triangle).
* aspect ratio: longest edge over shortest edge.
* corner angles (degrees): the interior angles at the corners, the smallest and the largest.
* skew (degrees): as a "most", 90 minus the angle between the lines joining opposite mid-sides (a triangle: a median
  and the mid-line across it) - 0 is ideal; as a "least", that angle itself (Nastran's reading, 90 is ideal).
* taper: the largest share by which a corner triangle departs from their mean.
* edge lengths (mm): each element's shortest and longest edge.
Percentages are of all the elements of the mesh.
"""
from __future__ import annotations

import math
import re
from collections.abc import Mapping

import numpy as np

from meshpipeline.engines import mesh_requirements as MR
from meshpipeline.engines import shell_quality as SQ
from meshpipeline.engines.mesh_requirements import HARD_TAIL, MEASURES, _g

RULE_SIZES = "SHMESH-24"
RULE_LIMITS = "SHMESH-25"
RULE_REPORT = "SHMESH-26"

DEFINITIONS = ("Warpage: each quad split along each diagonal, the angle between the two triangles' normals, the "
               "larger of the two. Jacobian: the smallest over the largest determinant at the 2 x 2 Gauss points, in "
               "the element's mean plane. Aspect ratio: longest edge over shortest edge. Angles: the interior corner "
               "angles. Percentages are of all the elements of the mesh.")

#: SHMESH-24: with a global size G and no shortest / longest edge given, elements are "about G": curves and narrow
#: faces may take sizes down to BAND[0] x G and stretched strips up to BAND[1] x G (the usual reading of a global
#: size, and the band the typical criteria sheet states itself)
BAND = (0.5, 1.5)
#: SHMESH-24: gmsh's edges come out round the size it is given, not at it. With NO global size, the finest size
#: any curve or face is given is the user's shortest edge times MIN_MARGIN, and the coarsest their longest edge over
#: MAX_MARGIN. With a global size every face takes that size and the margins play no part (measured: the 20 lab
#: parts at 10 mm give byte-identical meshes at 1.0, 1.3 and 1.6). The two values are working values, not tuned on
#: a corpus yet
MIN_MARGIN = 1.3
MAX_MARGIN = 1.3
#: FEAREQ-new2 (shell): gmsh divides each curve into a whole number of elements and rounds that number up, so a
#: face's elements build a little under the size it is given. A size typed for the whole shell is handed to the
#: mesher this many times over so the flat areas build at the size typed; the size said and judged stays the one
#: typed, and a longest edge typed still caps it (measured 4 Dec on 5 parts at 4-20 mm: RULES FEAREQ-new2)
SET_OVER_TYPED = 1.09
#: SHMESH-24: under the user's own sizes a curve keeps its shape, no more: a full turn (a hole's rim, a tube) gets at
#: least this many elements, whatever the shortest edge asked for - a hole is never closed to a slit; a face that
#: turns through no more than SHAPE_ONE_ACROSS radians (100 degrees: a bend) may have one element across it.
SHAPE_PER_TURN = 4
SHAPE_ONE_ACROSS = 1.75
#: SHMESH-33: a hole's rim gets at least HOLE_PER_TURN edges round it under the user's size (a hole of 4 edges is a
#: square; 8 is the common floor round a hole in pre-processors) - and no more than that size allows
HOLE_PER_TURN = 8
#: SHMESH-34: under the user's size a curved face is held to it, but never so coarse that an element's middle stands
#: more than CHORD_SHARE of that size off the CAD surface (the chordal deviation r (1 - cos(h / 2r)), told in the
#: report as measured). 0.1: an element over a 4 mm radius at a 10 mm size is held to 5.8 mm (4 a turn, as before);
#: over a 200 mm radius it is the user's 10 mm
CHORD_SHARE = 0.1
#: SHMESH-24: a mapped strip narrower than the user's size is stretched to their aspect ratio of its own width
STRIP_ASPECT = True
#: SHMESH-24: a mapped strip's elements are stretched along it to at most this share of the user's aspect target
ASPECT_SHARE = 0.9

#: requirement measure -> {shape: figure key of shell_quality.quad_measures / tria_measures (extra=True)}; a shape
#: left out has no such figure (a triangle has no warpage): it is inside the limit by nature
FIGURES: dict[tuple[str, str], dict[str, str]] = {
    ("aspect_ratio", "<="): {"quad": "aspect", "tria": "aspect"},
    ("warpage", "<="): {"quad": "warp_deg"},
    ("jacobian", ">="): {"quad": SQ.JACOBIAN},          # (VER-new1: the one shell Jacobian, the verdict's own)
    ("skew", "<="): {"quad": "skew_pre", "tria": "skew_pre"},
    ("skew", ">="): {"quad": "skew_deg", "tria": "skew_deg"},
    ("taper", "<="): {"quad": "taper"},
    ("min_angle", ">="): {"quad": "min_angle_quad", "tria": "min_angle_tria"},
    ("max_angle", "<="): {"quad": "max_angle_quad", "tria": "max_angle_tria"},
}


def _r(v: float) -> float:
    return float(f"{float(v):.6g}")


def _shapes(lim: Mapping) -> tuple[str, ...]:
    shape = str(lim.get("shape") or "any")
    return ("quad", "tria") if shape == "any" else ((shape,) if shape in ("quad", "tria") else ())


def figures_of(lim: Mapping) -> dict[str, str]:
    """{shape: figure key} a limit reads on a shell mesh; {} when it is not a measure of shell elements."""
    table = FIGURES.get((str(lim.get("measure")), str(lim.get("op"))), {})
    return {s: table[s] for s in _shapes(lim) if s in table}


def limits_in_force(req: Mapping | None) -> SQ.InForce:
    """SHMESH-25: the limits the tidy-up steps hold and aim at. The solver's own stay as they are; each limit of the
    user's becomes an aim (its target, its outer limit, its allowed share). No requirement: shell_quality.IN_FORCE,
    today's constants exactly."""
    aims = []
    for lim in (req or {}).get("limits") or []:
        for shape, key in sorted(figures_of(lim).items()):
            outer = lim.get("outer")
            aims.append((shape, key, str(lim["op"]), float(lim["target"]),
                         float(outer) if outer is not None else None, float(lim.get("share") or 0.0)))
    # SHMESH-87c: quads are a preference unless held strictly - a triangle may take a quad's place for the user's aims
    return SQ.InForce(aims=tuple(aims), tria_free=kind_of(req) is None) if aims else SQ.IN_FORCE


#: SHMESH-87c: the words that hold a "quads only" strictly - "no triangles at all", "quads only, no exceptions",
#: "strictly quads", "must be all quads", "100% quads". Without one, "quads only" / "no triangles" is the preference
#: the Quads choice is: quads as much as possible, a triangle where it fits better
STRICT_KIND = re.compile(r"\b(?:at\s+all|no\s+exceptions?|without\s+(?:any\s+)?exceptions?|strict(?:ly)?|must|never|"
                         r"absolutely|mandatory|required|exclusively|pure(?:ly)?|(?:zero|0)\s+tri\w*)\b|100\s*%",
                         re.I)


def quads_strict(req: Mapping | None) -> bool:
    """SHMESH-87c: the user held their mesh to quads in strict words (STRICT_KIND in their own "quads only" line, or
    NOTE-14's "hard" said of every limit), or asked for a share of triangles at most (their number holds)."""
    r = req or {}
    k = r.get("kind") or {}
    if k.get("tria_percent_max") is not None:
        return True
    rows = [x for x in r.get("rows") or [] if x.get("field") == "quads_only"]
    if any(STRICT_KIND.search(str(x.get("quote") or "")) for x in rows):
        return True
    return any(str(e.get("strictness")) == "hard" and str(e.get("target")) == "all" for e in r.get("strictness") or [])


def kind_of(req: Mapping | None) -> str | None:
    """"triangles" (no quads are made), "quads" (no quad is cut to meet a user limit) or None (quads preferred: the
    rules' quad-dominant mesh, and with the user's aims a triangle where it fits better). SHMESH-87c: a "quads only"
    is "quads" only when held strictly (quads_strict); else None."""
    k = (req or {}).get("kind") or {}
    if k.get("shell") == "triangles":
        return "triangles"
    if k.get("shell") == "quads" or k.get("tria_percent_max") is not None:
        return "quads" if (quads_strict(req) or not QUADS_PREFERRED) else None
    return None


#: SHMESH-87c: a "quads only" without strict words is the Quads preference (off: every "quads only" strict, as before)
QUADS_PREFERRED = True


#: SHMESH-149: DETAIL AT FEATURES - a feature's (a fillet's, a bend's, a hole's) smallest element as a share of the
#: global size. strict keeps every element inside the usual 0.5 x / 1.5 x band; the others let features go finer.
FEATURE_FRACTION = {"strict": 0.5, "low": 0.4, "medium": 0.3, "high": 0.2}
#: ... the level when the notes name none: strict when they type a shortest or longest edge (their band holds),
#: else medium
FEATURE_DEFAULT_TYPED = "strict"
FEATURE_DEFAULT = "medium"
#: ... a size or "finer" asked in a named place that is a feature class ("finer at the holes", "refine the fillets")
#: reads as medium when no level is said
_FEATURE_PLACE = re.compile(r"\b(holes?|slots?|fillets?|bends?|radii|radius|edges?|features?|flanges?|beads?|"
                            r"cut-?outs?|openings?)\b", re.I)


#: SHMESH-149: a requirements set carrying this key is meshed exactly as before (no level, no feature step): the
#: shell's fallback and the guard's mesh
FEATURES_OFF = "_features_off"


def plain(req: Mapping | None) -> dict | None:
    """SHMESH-149: the same requirements, read exactly as before the detail-at-features level existed."""
    return None if req is None else {**dict(req), FEATURES_OFF: True}


def feature_detail(req: Mapping | None) -> dict | None:
    """SHMESH-149: the detail at features in force with a global size: {"level", "fraction", "said"} - the level
    the notes name (one slot), else one read from a "finer" asked at a feature class, else the default (strict
    when a shortest or longest edge is typed, else medium). None with no global size (our own rules size it)."""
    s = (req or {}).get("sizes") or {}
    if s.get("global_mm") is None or (req or {}).get(FEATURES_OFF):
        return None
    lv = ((req or {}).get("kind") or {}).get("feature_detail")
    said = "said" if lv else None
    if lv is None:
        for loc in (req or {}).get("local") or []:
            if loc.get("what") in ("finer", "size") and _FEATURE_PLACE.search(str(loc.get("where") or "")):
                lv, said = "medium", "from a finer size asked at a feature"
                break
    if lv is None:
        typed = s.get("min_edge_mm") is not None or s.get("max_edge_mm") is not None
        lv, said = (FEATURE_DEFAULT_TYPED if typed else FEATURE_DEFAULT), "default"
    return {"level": lv, "fraction": FEATURE_FRACTION[lv], "said": said}


def structure_of(req: Mapping | None) -> str | None:
    """SHMESH-43: the user's word on the mesh's pattern (NOTE-7's element kind): "free" (a free mesh: no washers, no
    mapped faces), "no_washers", "structured" (asked for what is done anyway), or None (not said: structured)."""
    return ((req or {}).get("kind") or {}).get("structure")


def chord_size(radius: float, deviation: float) -> float:
    """SHMESH-34: the longest element (mm) on an arc of `radius` whose middle stands at most `deviation` off it."""
    if radius <= 0 or deviation >= radius:
        return math.inf
    return 2.0 * radius * math.acos(1.0 - deviation / radius)


def curved_size(radius: float, width: float, *, floor: float, rule: float, per_turn: int = SHAPE_PER_TURN,
                chord: float | None = None) -> float:
    """SHMESH-24: the element size on a face (or round an arc) of `radius` under the user's sizes (mm): the rules'
    own size `rule` (CURVE_PER_QUARTER a quarter-turn) but no finer than `floor` (the user's shortest edge, with
    its margin) - and never so coarse that the shape is lost: `per_turn` elements a full turn, or one element
    across a face that turns through no more than SHAPE_ONE_ACROSS (a bend, `width` its narrow way). SHMESH-34:
    `chord` (mm) also holds the element to at most that chordal deviation (chord_size)."""
    held = chord_size(radius, chord) if chord else math.inf
    if 0 < width <= SHAPE_ONE_ACROSS * radius:
        return min(max(rule, floor), held)   # a bend: narrower than the size, it gets one element across by itself
    return min(max(rule, floor), 2.0 * math.pi * radius / per_turn, held)


def size_plan(rows: list[dict], req: Mapping | None, areas_mm2: list[float], *, planned_max: float,
              curved: list[tuple[float | None, float]] | None = None) -> dict | None:
    """SHMESH-24: the plan's rows sized in place to the user's sizes; None (rows untouched) when the notes ask for no
    size and no aspect ratio. Returns {"global_mm", "low_mm", "high_mm", "floor_mm" (the finest size any curve is
    given), "growth", "stretch" (the most a mapped strip stretches), "planned", "rules_planned", "held" (the size
    asked for was over what a shell mesh is made of in the time allowed: stepped to the nearest that is),
    "coarser" / "finer" (than our accuracy rules; under half a wall)}. `curved`: per face, (its own radius of
    curvature or None, its narrow width), mm - a curved face keeps its shape (curved_size).

    The user's size beats our minimums - finer than half the wall, coarser than the rules - and is said; only what
    cannot be built (a plan past `planned_max` elements) is stepped to the nearest size that can."""
    s = (req or {}).get("sizes") or {}
    G, lo, hi, growth = (s.get(k) for k in ("global_mm", "min_edge_mm", "max_edge_mm", "growth"))
    lo_typed = lo is not None      # (SHMESH-101: a typed shortest edge holds; our own default may give way)
    aspect = min([float(lim["target"]) for lim in (req or {}).get("limits") or []
                  if lim.get("measure") == "aspect_ratio" and "quad" in _shapes(lim)], default=None)
    if G is None and lo is None and hi is None and growth is None and aspect is None:
        return None
    # FEAREQ-new1: a longest edge typed (not said flexible) is a hard cap, with a global size too: no face is given a
    # size its edges could come out over it at (gmsh's edges come out round the size given, MAX_MARGIN)
    flexible_hi = any(r.get("field") == "max_edge" and r.get("strictness") == "flexible"
                      for r in (req or {}).get("rows") or [])
    hi_cap = float(hi) / MAX_MARGIN if hi is not None and G is not None and not flexible_hi else None
    if G is not None:
        lo = BAND[0] * G if lo is None else lo
        hi = BAND[1] * G if hi is None else hi
    fd = feature_detail(req)
    if fd is not None and G is not None and fd["fraction"] * G < lo * (1 - 1e-9):
        # SHMESH-149: features may go finer than the band's shortest edge, down to the level's share of G
        lo = fd["fraction"] * G
    floor = MIN_MARGIN * lo if lo is not None else None
    if floor is not None and G is not None:
        floor = min(floor, G)
    rules_planned = sum(a / r["size_mm"] ** 2 for a, r in zip(areas_mm2, rows, strict=True))
    out: dict = {"global_mm": G, "low_mm": lo, "high_mm": hi, "floor_mm": _r(floor) if floor is not None else None,
                 "growth": growth, "stretch": ASPECT_SHARE * aspect if aspect is not None else None,
                 "rules_planned": int(round(rules_planned)), "held": False, "low_typed": lo_typed,
                 **({"feature_detail": fd} if fd is not None else {})}
    if G is None and lo is None and hi is None:
        out["planned"] = out["rules_planned"]
        return out

    def sized(scale: float) -> tuple[float, bool, bool]:
        planned, coarser, finer = 0.0, False, False
        for k, (a, r) in enumerate(zip(areas_mm2, rows, strict=True)):
            rule = float(r["_rule_size"])
            # FEAREQ-new2 (shell): a size typed is handed over SET_OVER_TYPED times, so the flats build at it
            size = G * SET_OVER_TYPED if G is not None else rule
            if G is None and hi is not None:
                size = min(size, hi / MAX_MARGIN)
            if hi_cap is not None:
                size = min(size, hi_cap)
            if G is None and floor is not None:
                size = max(size, floor)
            bend, width = curved[k] if curved else (None, 0.0)
            if bend is not None and bend > 0 and floor is not None:
                # with a global size the face takes it (the user's size beats our 6 a quarter-turn); without
                # one the rules' own size stands, held over the user's shortest edge. Either way the shape is kept
                size = min(size, curved_size(float(bend), float(width), floor=floor,
                                             rule=size if G is not None else min(rule, size),
                                             chord=CHORD_SHARE * G if G is not None else None))
            size *= scale
            r["size_mm"] = _r(size)
            curve = r.get("_rule_curve")
            r.pop("curve_mm", None)
            if curve is not None:
                c = min(max(float(curve), floor * scale) if floor is not None else float(curve), size)
                if c < size:
                    r["curve_mm"] = _r(c)
            r["floored"] = False
            coarser = coarser or size / (SET_OVER_TYPED if G is not None else 1.0) > rule * (1 + 1e-6)
            finer = finer or min(size, r.get("curve_mm", size)) < 0.5 * r["wall_mm"] * (1 - 1e-6)
            planned += a / size ** 2
        return planned, coarser, finer

    for r in rows:
        r["_rule_size"], r["_rule_curve"] = r["size_mm"], r.get("curve_mm")
    planned, coarser, finer = sized(1.0)
    if planned > planned_max:
        # the nearest size that can be built in the time allowed: every size up by one factor, and said
        scale = math.sqrt(planned / (0.95 * planned_max))
        planned, coarser, finer = sized(scale)
        out.update(held=True, scale=round(scale, 4))
        if floor is not None:
            out["floor_mm"] = _r(floor * scale)
    for r in rows:
        del r["_rule_size"], r["_rule_curve"]
        r["rule"] = f"{r['rule']}+{RULE_SIZES}"
    out.update(planned=int(round(planned)), coarser=coarser, finer=finer)
    return out


# #
# asked against delivered (SHMESH-26)
# #

def _edge_stats(mesh) -> tuple[np.ndarray, np.ndarray]:
    """(each element's shortest edge, its longest), quads then triangles, mm."""
    q = SQ.quad_measures(mesh.xyz, mesh.quads, extra=True) if len(mesh.quads) else {}
    t = SQ.tria_measures(mesh.xyz, mesh.trias, extra=True) if len(mesh.trias) else {}
    lo = np.concatenate([d["min_edge"] for d in (q, t) if d]) if (q or t) else np.zeros(0)
    hi = np.concatenate([d["max_edge"] for d in (q, t) if d]) if (q or t) else np.zeros(0)
    return lo, hi


_pct = MR.pct
_n = MR.share_words

#: NOTE-new4: A SIZE FOR THE WHOLE SHELL IS JUDGED ON ITS FLAT AREAS. Bends and round holes are finer by design (rows
#: round a bend, rings round a hole), so the median over every element read 3.2 mm for a 5 mm ask whose flats were
#: 5 mm - and "met" beside 3.2 read as a lie. An element is on the flats when no edge of it is free (a hole's or the
#: outline's) and every neighbour across an edge turns by under FLAT_DEG; one ring more is set aside next to those.
#: Under FLAT_MIN_SHARE of the elements on flats (a tube, a cup), every element is the measure, as before.
FLAT_DEG = 5.0
FLAT_MIN_SHARE = 0.25


def flat_elements(mesh) -> np.ndarray:
    """NOTE-new4: per element (quads then triangles), whether it sits on a flat area away from bends and holes."""
    els = [*np.asarray(mesh.quads, dtype=np.int64).reshape(-1, 4).tolist(),
           *np.asarray(mesh.trias, dtype=np.int64).reshape(-1, 3).tolist()]
    if not els:
        return np.zeros(0, dtype=bool)
    xyz = np.asarray(mesh.xyz, dtype=float)
    nrm = np.zeros((len(els), 3))
    users: dict[tuple[int, int], list[int]] = {}
    for i, e in enumerate(els):
        p = xyz[e]
        v = np.cross(p[2] - p[0], p[3] - p[1]) if len(e) == 4 else np.cross(p[1] - p[0], p[2] - p[0])
        ln = float(np.linalg.norm(v))
        nrm[i] = v / ln if ln > 0 else v
        for j in range(len(e)):
            a, b = e[j], e[(j + 1) % len(e)]
            users.setdefault((min(a, b), max(a, b)), []).append(i)
    ok = np.ones(len(els), dtype=bool)
    nb: list[list[int]] = [[] for _ in els]
    turn = math.cos(math.radians(FLAT_DEG))
    for u in users.values():
        if len(u) != 2:
            ok[u] = False                      # a free edge (a hole, the outline) or a junction of walls
            continue
        a, b = u
        nb[a].append(b)
        nb[b].append(a)
        if abs(float(nrm[a] @ nrm[b])) < turn:
            ok[a] = ok[b] = False
    keep = ok.copy()
    for i in np.flatnonzero(ok):
        if not all(ok[j] for j in nb[i]):
            keep[i] = False
    return keep


def flat_width(mesh) -> float:
    """FEAREQ-new2 (shell): how wide the part's flat areas are (mm) - each flat patch (elements joined across edges
    that turn under FLAT_DEG) is 2 x its area over its outline, and the patches' widths are read at the median of the
    area. 0.0 with no element."""
    els = [*np.asarray(mesh.quads, dtype=np.int64).reshape(-1, 4).tolist(),
           *np.asarray(mesh.trias, dtype=np.int64).reshape(-1, 3).tolist()]
    if not els:
        return 0.0
    xyz = np.asarray(mesh.xyz, dtype=float)
    area = np.zeros(len(els))
    nrm = np.zeros((len(els), 3))
    users: dict[tuple[int, int], list[int]] = {}
    for i, e in enumerate(els):
        p = xyz[e]
        v = np.cross(p[2] - p[0], p[3] - p[1]) if len(e) == 4 else np.cross(p[1] - p[0], p[2] - p[0])
        ln = float(np.linalg.norm(v))
        area[i] = 0.5 * ln
        nrm[i] = v / ln if ln > 0 else v
        for j in range(len(e)):
            a, b = e[j], e[(j + 1) % len(e)]
            users.setdefault((min(a, b), max(a, b)), []).append(i)
    parent = list(range(len(els)))

    def root(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    turn = math.cos(math.radians(FLAT_DEG))
    for u in users.values():
        if len(u) == 2 and abs(float(nrm[u[0]] @ nrm[u[1]])) >= turn:
            ra, rb = root(u[0]), root(u[1])
            if ra != rb:
                parent[rb] = ra
    patch_area: dict[int, float] = {}
    patch_rim: dict[int, float] = {}
    for i in range(len(els)):
        r = root(i)
        patch_area[r] = patch_area.get(r, 0.0) + float(area[i])
    for (a, b), u in users.items():
        if len(u) == 2 and root(u[0]) == root(u[1]):
            continue                                   # an edge inside one patch
        ln = float(np.linalg.norm(xyz[a] - xyz[b]))
        for r in {root(i) for i in u}:
            patch_rim[r] = patch_rim.get(r, 0.0) + ln
    widths = sorted((2.0 * patch_area[r] / patch_rim[r], patch_area[r]) for r in patch_area if patch_rim.get(r))
    if not widths:
        return 0.0
    half, acc = 0.5 * sum(a for _w, a in widths), 0.0
    for w, a in widths:
        acc += a
        if acc >= half:
            return float(w)
    return float(widths[-1][0])


#: FEAREQ-new2 (shell): flat areas narrower than this many times the size typed take a whole number of elements
#: across them, and that number rounds up: their elements come out finer than asked for a reason of the part's own
#: (told "finer than asked" with the width), never "not met"
FLAT_NARROW = 4.0


def flat_size(mesh, lo: np.ndarray | None = None, hi: np.ndarray | None = None) -> tuple[float, float, bool]:
    """NOTE-new4: the mesh's element size where the size is the size - (median on the flat areas, median in the bends
    and round the holes, whether the flats were the measure). Under FLAT_MIN_SHARE on flats: every element, (m, 0, False).
    `lo`, `hi`: each element's shortest and longest edge (_edge_stats), when already read."""
    if lo is None or hi is None:
        lo, hi = _edge_stats(mesh)
    size = 0.5 * (np.asarray(lo, dtype=float) + np.asarray(hi, dtype=float))
    n = len(size)
    if not n:
        return 0.0, 0.0, False
    flat = flat_elements(mesh)
    if len(flat) != n or int(flat.sum()) < FLAT_MIN_SHARE * n:
        return float(np.median(size)), 0.0, False
    rest = float(np.median(size[~flat])) if int((~flat).sum()) else 0.0
    return float(np.median(size[flat])), rest, True


#: SHMESH-85: a figure within this share of a line is AT the line (inside it), as the delivered deck reads it: the
#: deck writes each node to 10 significant digits, so an edge made exactly 5 mm long reads 4.9999999999 here and
#: 5.0000000001 from the deck - a part of 251 elements was told 100% under the user's 5 mm where its deck held 89%
AT_LIMIT = 1e-6


def _at(values: np.ndarray, *lines) -> np.ndarray:
    """SHMESH-85: the figures, each within AT_LIMIT of one of the lines put on that line."""
    out = np.asarray(values, dtype=float).copy()
    for v in lines:
        if v is None:
            continue
        v = float(v)
        out[np.abs(out - v) <= AT_LIMIT * max(abs(v), 1.0)] = v
    return out


def _size_row(row: Mapping, field: str, mesh, sizing: Mapping | None, req: Mapping) -> dict:
    s = req.get("sizes") or {}
    sizing = sizing or {}
    n = mesh.n_elements
    lo, hi = _edge_stats(mesh)
    out: dict = {"applied": True}
    if field == "global":
        typical, rest, on_flats = flat_size(mesh, lo, hi)
        if on_flats:
            out["measured_on"] = "flat areas"
        out.update(measured=_r(typical), met=bool(n) and MR.global_met(float(s["global_mm"]), typical))
        said = f"elements are about {_g(typical)} mm" + (" on the flat areas" if on_flats else "")
        if on_flats and 0.0 < rest < typical / 1.2:
            said += f"; finer by design in the bends and round the holes (about {_g(rest)} mm)"
        if sizing.get("held"):
            out["met"] = False
            said += (f"; {_g(s['global_mm'])} mm would make more elements than a shell mesh is made of in the time "
                     f"allowed, so the nearest size that builds was used ({_g(s['global_mm'] * sizing['scale'])} mm)")
        elif sizing.get("coarser") and typical >= BAND[0] * s["global_mm"]:
            # (only when the built elements are near the size asked: built far finer, they are not coarser than ours)
            # WORD-tmp8 (S-06): a sentence of its own after the figure, so "met" and the warning do not read as one claim
            said += ". On some faces our accuracy rules would pick smaller elements, so results there may be less exact"
        if sizing.get("finer"):
            said += "; some elements are smaller than half the wall, finer than a shell usually needs"
        out["delivered"] = said
        hi_typed = s.get("max_edge_mm")
        if (hi_typed is not None and float(hi_typed) / MAX_MARGIN < float(s["global_mm"]) and not out["met"]
                and not sizing.get("held") and typical < float(s["global_mm"])
                and not any(r.get("field") == "max_edge" and r.get("strictness") == "flexible"
                            for r in req.get("rows") or [])):
            # FEAREQ-new1: the longest edge typed wins over the size typed - the next best, told with both numbers
            out.update(met=None, nearest=True,
                       delivered=f"{said}, finer than the {_g(s['global_mm'])} mm asked so that no edge is over "
                                 f"{_g(float(hi_typed))} mm")
        elif not sizing.get("held") and len(mesh.xyz):
            # NOTE-14: built far finer than asked - the same true thing the plan says, with why (finer_global)
            ext = float(np.max(np.ptp(np.asarray(mesh.xyz, dtype=float), axis=0)))
            got = MR.finer_global(row, float(s["global_mm"]), typical, ext)
            if got is None and out["met"] is False and 0.0 < typical < float(s["global_mm"]):
                got = _narrow_flats(row, float(s["global_mm"]), typical, mesh, on_flats)
            if got is not None:
                out.update(got)
    elif field in ("min_edge", "max_edge"):
        limit = float(s[f"{field}_mm"])
        v = _at(lo if field == "min_edge" else hi, limit)
        outside = int((v < limit).sum() if field == "min_edge" else (v > limit).sum())
        worst = float(v.min() if field == "min_edge" else v.max()) if n else 0.0
        if field == "max_edge":
            # FEAREQ-new1: a typed longest edge is a hard cap: met only with no element over it, else not met - how
            # many and the longest (said flexible, NOTE-14 makes it a target again)
            out.update(outside=outside, outside_pct=_pct(outside, n), worst=_r(worst), met=bool(n) and outside == 0)
            out["delivered"] = (f"the longest edge is {_g(round(worst, 2))} mm" if not outside else
                                f"{outside:,} of {n:,} elements have an edge over {_g(limit)} mm; the longest is "
                                f"{_g(round(worst, 2))} mm")
        else:
            # A SHORTEST EDGE IS A TARGET, reported with the percent outside: met when every element is inside it,
            # otherwise told - never a missed limit (CAD edges and strips shorter than the size are the part's own)
            out.update(outside=outside, outside_pct=_pct(outside, n), worst=_r(worst),
                       met=True if outside == 0 else None, target=True)
            if outside:
                out["delivered"] = MR.edge_words(field, outside, n, limit, worst)
            else:
                out["delivered"] = "every element is inside it"
    elif field == "growth":
        g = float(s["growth"])
        over, pairs = _growth(mesh, g)
        out.update(outside=over, outside_pct=_pct(over, pairs), met=None)
        out["delivered"] = (f"the sizes were graded at {_g(g)}; {_pct(over, pairs):g}% of neighbouring elements differ "
                            "by more" if pairs else f"the sizes were graded at {_g(g)}")
    else:  # thickness
        walls = sorted({round(float(w), 3) for w in mesh.wall}) if n else []
        shown = (f"{_g(walls[0])} mm" if len(walls) == 1 else f"{_g(min(walls))} to {_g(max(walls))} mm") if walls else ""
        out.update(applied=False, met=None,
                   delivered=f"not applied - {_NEVER_HERE['thickness']} ({shown})" if shown
                   else f"not applied - {_NEVER_HERE['thickness']}")
    return out


def _narrow_flats(row: Mapping, asked_mm: float, typical_mm: float, mesh, on_flats: bool = True) -> dict | None:
    """FEAREQ-new2 (shell): a size built finer than the band for a reason of the part's own - its flat areas are
    narrow (under FLAT_NARROW times the size, measured: flat_width), or so few elements sit on flats that every
    element was the measure (NOTE-new4: bends, holes and edges are finer by design) - told finer than asked with the
    reason, never "not met" (said hard, not met with the same why). None otherwise: the miss is ours."""
    w = flat_width(mesh)
    if 0.0 < w < FLAT_NARROW * asked_mm:
        why = (f"the flat areas are only about {_g(round(w, 1))} mm across, and a whole number of elements has to fit "
               "across each")
    elif not on_flats and w > 0.0:
        why = ("most elements sit next to a bend, a hole or an edge, where they are finer by design, and too few sit "
               "on flat areas to build the size on")
    else:
        return None
    said = f"elements are about {_g(typical_mm)} mm, finer than the {_g(asked_mm)} mm asked: {why}"
    if MR.strictness(row) == "hard":
        return {"met": False, "delivered": said, "flat_width_mm": _r(w)}
    return {"met": None, "finer_than_asked": True, "delivered": said, "flat_width_mm": _r(w)}


#: NOTE-new1: the asks a shell mesh never takes, and why - the one reason, said before meshing and with the result
_NEVER_HERE = {"thickness": "each wall's thickness is measured from your CAD"}


def never_here(row: Mapping, req: Mapping | None = None) -> str:
    """NOTE-new1: why a shell mesh never takes this row - the same reason its result row gives - else ""."""
    return _NEVER_HERE.get(str(row.get("field") or ""), "")


def _growth(mesh, g: float) -> tuple[int, int]:
    """(pairs of elements across an edge whose sizes differ by more than `g` times, with gmsh's own scatter set
    aside at 1.25 times it; all pairs). An element's size is the mean of its edges."""
    sizes: list[float] = []
    users: dict[tuple[int, int], list[int]] = {}
    for e, conn in enumerate(mesh.elements()):
        p = mesh.xyz[np.asarray(conn)]
        k = len(conn)
        sizes.append(float(np.mean(np.linalg.norm(p[[(i + 1) % k for i in range(k)]] - p, axis=1))))
        for i in range(k):
            a, b = int(conn[i]), int(conn[(i + 1) % k])
            users.setdefault((min(a, b), max(a, b)), []).append(e)
    over = pairs = 0
    for u in users.values():
        if len(u) == 2:
            pairs += 1
            one, other = sizes[u[0]], sizes[u[1]]
            over += int(max(one, other) > 1.25 * g * min(one, other))
    return over, pairs


def _limit_row(lim: Mapping, mesh, q: Mapping, t: Mapping) -> dict:
    figs = figures_of(lim)
    if not figs:
        name = MEASURES[str(lim["measure"])][3]
        return {"applied": False, "met": None, "delivered": f"not applied - {name} of this kind is not a measure of "
                                                             "shell elements"}
    vals = [d[figs[k]] for k, d in (("quad", q), ("tria", t)) if k in figs and d]
    v_all = _at(np.concatenate(vals) if vals else np.zeros(0), lim.get("target"), lim.get("outer"))
    got = MR.limit_row(lim, v_all, mesh.n_elements)
    # SHMESH-51o33: the base of the share said in words, and the share of the elements the line reads (a line of
    # triangles' angles: 4 triangles of 63 are 0.007% of a 54,000-element mesh but 6.3% of its triangles)
    shapes = [k for k in ("quad", "tria") if k in figs]
    n_read = int(sum(len(v) for v in vals))
    got["share_base"] = "all elements"
    if n_read and n_read != mesh.n_elements:
        got["read_elements"] = n_read
        got["outside_pct_of_read"] = MR.pct(int(got.get("outside") or 0), n_read)
        what = "triangles" if shapes == ["tria"] else "quads" if shapes == ["quad"] else "elements it reads"
        if got.get("outside") and not AIM_WORDS:
            got["delivered"] = (f"{got['delivered']} (the share is of all {mesh.n_elements:,} elements; of the "
                                f"{n_read:,} {what} it is {got['outside_pct_of_read']:g}%)")
    if AIM_WORDS:
        # (element numbers over quads then triangles, from the measures themselves: a caller may pass a stand-in mesh
        # that knows only its element count - the per-plate checks of the structured steps)
        nq = len(next(iter(q.values()))) if q else 0
        ids = np.concatenate([np.arange(len(d[figs[k]])) + (0 if k == "quad" else nq)
                              for k, d in (("quad", q), ("tria", t)) if k in figs and d]) if vals else np.zeros(0, int)
        _aim(got, lim, v_all, ids.astype(np.int64), mesh.n_elements)
    return got


def missed(r: Mapping) -> bool:
    """A row the mesh is still short of, for the steps that choose between meshes: a judged row not met, or an aim
    (NOTE-14 amended: told, never "not met") with elements past what the user allowed."""
    return (r.get("met") is False or bool(r.get("aim_not_reached"))
            or bool(r.get("aim") and int(r.get("excess_aim") or 0) > 0))


#: SHELL-new1: ON A SHELL, WHAT THE USER ASKS OF THE ELEMENTS IS AN AIM, NEVER PASS/FAIL - a longest edge, a shortest
#: edge or a quality limit the mesh misses is "aim not reached": told with how many elements and the worst, counted
#: in the "what you asked" list as not reached, and never on its own a missed limit of the verdict (only a broken mesh
#: - invalid, faces lost, not covering the part - makes a shell's verdict "concerns"). How strict the user said it is
#: does not move it. A solid keeps the hard rule (engines/fea_requirements). Off: the rows as each measure gives them
ASKS_ARE_AIMS = True
_AIM_FIELDS = ("min_edge", "max_edge")


def _as_aims(out: dict) -> None:
    """SHELL-new1: the report's element asks missed, as aims not reached - in place, with the counts redone."""
    for r in out["rows"]:
        f = str(r.get("field") or "")
        if not (f in _AIM_FIELDS or f.startswith("limit:")):
            continue
        short = (r.get("met") is False
                 or (r.get("met") is None and r.get("target") and not r.get("flexible")
                     and (int(r.get("excess_aim") or 0) > 0 if "excess_aim" in r else int(r.get("outside") or 0) > 0)))
        if not short:
            continue
        r.update(met=None, target=True, aim_not_reached=True, excess=0)
        r.pop("hard", None)
        if "excess_aim" in r:
            r["aim"] = True                 # a quality limit said hard is an aim too, told with its shares
            if r.get("aim_status") == "Met":
                r["aim_status"] = "Aimed at"
        said = str(r.get("delivered") or "")
        if f in _AIM_FIELDS and not said.startswith(AIM_NOT_REACHED):
            # (a quality aim's words already lead with how far: "nearly all - ...")
            r["delivered"] = f"{AIM_NOT_REACHED} - {said.removesuffix(HARD_TAIL)}"
    out["met"] = sum(1 for r in out["rows"] if r["met"] is True)
    out["missed"] = sum(1 for r in out["rows"] if r["met"] is False)


#: the words an edge-length aim not reached leads with
AIM_NOT_REACHED = "aim not reached"


#: NOTE-14 (amended) / SHMESH-26: a shell's quality limit is told as an aim - the share of all elements inside the
#: target, in the band the user allowed (with the share they allowed), and past it - and is never "not met" unless they
#: said it is hard. Off: the words as before
AIM_WORDS = True
#: an aim past what was allowed on at most this share of all elements is met on "nearly all" elements; on at most
#: AIM_MOST "most"; past that it is told as aimed at, with the share inside
AIM_NEARLY = 0.01
AIM_MOST = 0.1


def share_of(k: int, n: int) -> str:
    """k of n as a percent that never reads 0% or 100% unless it is: 99.96%, not 100%; 0.004%, not 0%."""
    if n <= 0 or k <= 0:
        return "0%"
    if k >= n:
        return "100%"
    p = 100.0 * k / n
    for d in (3, 4, 5, 6, 8):
        s = f"{float(f'{p:.{d}g}'):g}"
        if 0.0 < float(s) < 100.0:
            return f"{s}%"
    return f"{p:g}%"


def _aim(got: dict, lim: Mapping, v: np.ndarray, ids: np.ndarray, n: int) -> None:
    """NOTE-14 (amended): the row of one quality limit as an aim, in place - its shares (inside the target, in the band,
    beyond it), the elements past what was allowed (`excess`), its status, its plain words, and the elements past the
    outer limit (or past the target when there is none: `_past`, for the places)."""
    unit, least = MEASURES[str(lim["measure"])][2], lim["op"] == ">="
    target, outer, share = float(lim["target"]), lim.get("outer"), float(lim.get("share") or 0.0)
    outside, beyond = int(got.get("outside") or 0), int(got.get("beyond") or 0)
    allowed = int(math.floor(share * n + 1e-9))
    band = outside - beyond
    excess = beyond + max(0, band - allowed) if outer is not None else max(0, outside - allowed)
    past = (v < (outer if outer is not None else target)) if least else (v > (outer if outer is not None else target))
    side_in, side_out = ("over", "under") if least else ("under", "over")
    T = f"{_g(target)}{unit}"
    words = [f"{share_of(n - outside, n)} {side_in} {T}"]
    allow = f" ({_g(100.0 * share)}% allowed)" if share > 0 else ""
    if outer is not None:
        O = f"{_g(float(outer))}{unit}"
        words.append(f"{share_of(band, n)} between {T} and {O}{allow}")
        words.append(f"none {side_out} {O}" if not beyond else f"{share_of(beyond, n)} ({beyond:,}) {side_out} {O}")
    elif outside:
        words.append(f"{share_of(outside, n)} ({outside:,}) {side_out} it{allow}")
    if outside and got.get("worst") is not None:
        words.append(f"the worst {_g(float(got['worst']))}{unit}")
    status = ("Nearly all" if excess <= AIM_NEARLY * n else "Most" if excess <= AIM_MOST * n else "Aimed at")
    got.update(aim=True, within=n - outside, band=band, allowed=allowed, excess_aim=excess,
               within_pct=MR.pct(n - outside, n), band_pct=MR.pct(band, n), beyond_pct=MR.pct(beyond, n),
               aim_status=status if excess else "Met", aim_shown=f"{share_of(excess, n)} past what you allowed",
               _past=ids[np.flatnonzero(past)] if len(ids) == len(v) else np.zeros(0, dtype=np.int64))
    if not outside:
        got["delivered"] = "every element is inside it"
        return
    said = ", ".join(words)
    lead = {"Nearly all": "nearly all - ", "Most": "most - ", "Aimed at": "aimed at - "}
    got["delivered"] = f"{lead[status]}{said}" if excess else said


def places_of(mesh, idx) -> int:
    """How many separate places the elements `idx` (numbers over quads then triangles) sit in: elements that share a
    node are one place."""
    idx = np.unique(np.asarray(idx, dtype=np.int64))
    if not len(idx):
        return 0
    parent = list(range(len(idx)))

    def root(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    seen: dict[int, int] = {}
    for k, e in enumerate(idx.tolist()):
        for v in mesh.element_nodes(int(e)).tolist():
            j = seen.setdefault(int(v), k)
            if j != k:
                ra, rb = root(j), root(k)
                if ra != rb:
                    parent[rb] = ra
    return len({root(k) for k in range(len(idx))})


def criteria_words(rep: Mapping | None) -> str:
    """NOTE-14 (amended): the one line that says how the mesh stands against the user's quality aims: "Meets your
    criteria." when every share is within what they allowed; else "Meets your criteria on nearly all elements" (or
    "most elements") with how many elements, in how many places, on which lines. "" with no quality aim."""
    rows = [r for r in (rep or {}).get("rows") or [] if "excess_aim" in r]
    if not rows:
        return ""
    over = [r for r in rows if int(r.get("excess_aim") or 0) > 0]
    if not over:
        return "Meets your criteria."
    how = "most" if any(r.get("aim_status") != "Nearly all" for r in over) else "nearly all"
    each = "; ".join(f"{_short_ask(r)}: {int(r['excess_aim']):,} element{'' if int(r['excess_aim']) == 1 else 's'}"
                     for r in over)
    spots = int((rep or {}).get("aim_places") or 0)
    where = f", in {spots} place{'' if spots == 1 else 's'}" if spots else ""
    return f"Meets your criteria on {how} elements. Past what you allowed: {each}{where}."


def _short_ask(r: Mapping) -> str:
    """An ask as a short name: its words up to an allowance in brackets ("Warpage < 15°")."""
    a = str(r.get("asked") or "").split(" (")[0].strip()
    return a[:1].upper() + a[1:]


def report(mesh, req: Mapping | None, sizing: Mapping | None = None, *, places: Mapping | None = None) -> dict | None:
    """SHMESH-26: for every requirement read from the notes, what was asked and what the built mesh delivers:
    {"rows": [{"id", "field", "asked", "delivered", "met": True | False | None, "applied", "outside", "outside_pct",
    "beyond", "worst"}], "met", "missed", "definitions"}. None with no requirement. `met` None: applied as a
    setting, or not applied, with nothing to measure it against - never told as met. `places`: what the mesher did
    with each size asked in one named place (SHMESH-52, engines/shell_places.plan) - each such row measured on the
    elements there; without it, the row says it was not applied."""
    if not req or not req.get("rows"):
        return None
    q = SQ.quad_measures(mesh.xyz, mesh.quads, extra=True) if len(mesh.quads) else {}
    t = SQ.tria_measures(mesh.xyz, mesh.trias, extra=True) if len(mesh.trias) else {}
    limits = {lim["id"]: lim for lim in req.get("limits") or []}
    n, nq, nt = mesh.n_elements, len(mesh.quads), len(mesh.trias)
    rows = []
    past_all: list[np.ndarray] = []
    for row in req["rows"]:
        field = str(row["field"])
        placed = None
        if field == "local" and places is not None:
            from meshpipeline.engines import shell_places as SP
            placed = SP.row(row["id"], places, mesh)
        flow = (MR.elements_row(field, req, n, "shell") if field in MR.FLOW_FIELDS and placed is None else
                MR.unplaced_row(field))
        if placed is not None:
            got = placed
        elif flow is not None:
            got = flow
        elif field.startswith("control:"):
            # NOTE-13: a control's row from the registry (what the shell does with it, or why not)
            from meshpipeline.engines import control_appliers as CA
            got = CA.report_row("shell", field.split(":", 1)[1])
        elif field.startswith("limit:"):
            got = _limit_row(limits[row["id"]], mesh, q, t)
        elif field in ("global", "min_edge", "max_edge", "growth", "thickness"):
            got = _size_row(row, field, mesh, sizing, req)
        elif field == "quads_only" and kind_of(req) is None:
            # SHMESH-87c: "quads only" without strict words is the Quads preference - a setting applied, told
            got = {"applied": True, "outside": nt, "outside_pct": _pct(nt, n), "met": True if not nt else None,
                   "preferred": True,
                   "delivered": "every element is a quad" if not nt else
                   f"quads, with {nt:,} triangle{'' if nt == 1 else 's'} ({share_of(nt, n)}) where "
                   f"{'it fits' if nt == 1 else 'they fit'} better"}
        elif field == "quads_only":
            got = {"applied": True, "outside": nt, "outside_pct": _pct(nt, n), "met": nt == 0,
                   "delivered": "every element is a quad" if not nt else
                   f"{_n(nt, n)} are triangles: where four-sided elements cannot fill a face inside the solver's own "
                   "limits, a triangle closes it"}
            cost = _quads_cost(mesh, req, q)
            if cost:
                # SHMESH-87c: held strictly, and it cost the user's aims something: said plainly
                got["delivered"] += (f"; held to quads as you asked - {cost:,} quad{'' if cost == 1 else 's'} outside "
                                     f"your limits could each have been two triangles inside them")
                got["quads_cost"] = cost
        elif field == "triangles_only":
            got = {"applied": True, "outside": nq, "outside_pct": _pct(nq, n), "met": nq == 0,
                   "delivered": "every element is a triangle" if not nq else f"{_n(nq, n)} are quads"}
        elif field == "max_triangle_percent":
            most = float((req.get("kind") or {}).get("tria_percent_max") or 0.0)
            got = {"applied": True, "outside": nt, "outside_pct": _pct(nt, n), "met": _pct(nt, n) <= most + 1e-9,
                   "delivered": f"{_pct(nt, n):g}% of elements ({nt:,}) are triangles"}
        elif field == "linear":
            got = {"applied": True, "met": True, "delivered": "shell elements are 4-node quads and 3-node triangles"}
        elif field in ("free_mesh", "no_washers", "structured"):
            # SHMESH-43: the pattern is a setting of the mesher, applied as asked
            got = {"applied": True, "met": True, "delivered": {
                "free_mesh": "a free mesh: no washers, no mapped faces",
                "no_washers": "no washers round holes; faces with four sides are still mapped",
                "structured": "washers round the round holes and mapped quads on faces that allow them"}[field]}
        elif field in MR.FEATURE_LEVELS:
            # SHMESH-149: the detail at features is a setting of the mesher, applied as asked
            lv = MR.FEATURE_LEVELS[field]
            got = {"applied": True, "met": None,
                   "delivered": f"elements at fillets, bends and holes kept at or over {_g(FEATURE_FRACTION[lv])} x "
                                "the global size, the rows and rings laid along them"}
        else:  # quadratic
            got = {"applied": False, "met": None, "delivered": "not applied - shell elements are made as 4-node quads "
                                                               "and 3-node triangles"}
        past = got.pop("_past", None)
        if past is not None and len(past):
            past_all.append(past)
        rows.append({"id": row["id"], "field": field, "asked": row["asked"], **got,
                     **({"from": row["from"]} if row.get("from") else {}), **MR.carried(row)})
    out = MR.finish_report(rows, n, DEFINITIONS)
    if ASKS_ARE_AIMS:
        _as_aims(out)
    if any(int(r.get("excess_aim") or 0) for r in out["rows"]) and past_all:
        # NOTE-14 (amended): where the elements past an outer limit sit - how many separate places
        out["aim_places"] = places_of(mesh, np.concatenate(past_all))
    if any("excess_aim" in r for r in out["rows"]):
        out["criteria"] = criteria_words(out)
    return out


def _quads_cost(mesh, req: Mapping, q: dict) -> int:
    """SHMESH-87c: on a mesh held to quads strictly, the quads outside one of the user's targets that two triangles
    inside every target and every solver limit could have taken the place of (0 with no aim)."""
    lim = limits_in_force(req)
    if not lim.aims or not len(mesh.quads) or not q:
        return 0
    bad = np.flatnonzero(SQ.aim_score(q, "quad", lim, len(mesh.quads)) > 0)
    return int(SQ.clean_cut(mesh.xyz, mesh.quads[bad], lim).sum()) if len(bad) else 0


def line(row: Mapping) -> str:
    """One requirement as the user reads it after the mesh: what was asked, then what was delivered."""
    return MR.line(row)


def words(rep: Mapping | None) -> list[str]:
    """The report in plain words, one line per requirement ([] with none)."""
    return MR.report_words(rep)


def summary(rep: Mapping | None, not_applied: int | list = 0) -> str:
    """The one line the closing message carries ("From your notes: ..."); with quality aims, led by how the mesh
    stands against them (criteria_words)."""
    said = MR.summary(rep, kind="shell", not_applied=not_applied)
    lead = criteria_words(rep)
    return f"{lead} {said}".strip() if lead else said


__all__ = ["BAND", "DEFINITIONS", "FIGURES", "MIN_MARGIN", "RULE_LIMITS", "RULE_REPORT", "RULE_SIZES",
           "CHORD_SHARE", "HOLE_PER_TURN", "SHAPE_PER_TURN", "chord_size", "curved_size", "figures_of",
           "criteria_words", "kind_of", "limits_in_force", "line", "missed", "places_of", "quads_strict", "report", "share_of",
           "size_plan", "summary", "words"]
