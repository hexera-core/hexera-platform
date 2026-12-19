# Responsibility: The acceptance list - each thing the user asked for with its tolerance, plus the quality limits - locked BEFORE the build, measured on every build, and the rule that keeps the best mesh so far.
# Boundaries: code measures each line the way the engineer wrote it and says whether the number is inside the
#             tolerance; the checker (another model) gives the pass/fail. Nobody changes a locked list after seeing a result.
# Collaborates with: engineer/tools.py (state_plan writes it), engineer/mesh_facts.py (the numbers), engineer/checker.py, engineer/session.py.
"""HOW A LINE IS MEASURED (the engineer picks one per line; these are what code can measure, not kinds of request):

    element_size   {"where": [places], "stat": "median|mean|min|max|p10|p90"}  -> mm
    size_ratio     {"where": [places], "to": [places], "stat": ...}             -> where / to
    size_at        {"point": [x, y, z]}                                          -> mm near that point
    spread         {"where": [places]}                                           -> p90 / p10 of the sizes there
    element_count  {}                                                            -> elements
    layer_count    {"where": [places]}                                           -> layers on that wall
    layer_coverage {"where": [faces]}                                            -> % of their area with a layer (CFD)
    min_quality    {"kind": optional "tetrahedra|hexahedra|prisms|pyramids"}    -> the facts' shape figure, worst element
                   (of that kind): FEA the corner scaled Jacobian (#1130; minSICN on non-tets), CFD gmsh minSICN
    inverted       {}                                                            -> inverted elements
    max_non_ortho  {}                                                            -> OpenFOAM checkMesh, degrees (CFD)
    max_skewness   {}                                                            -> OpenFOAM checkMesh (CFD)
    kind_share     {"kind": "hexahedra|tetrahedra|prisms|pyramids"}              -> % of the elements
    growth         {"stat": "max|p99"}                                           -> size ratio of two neighbours
    volume_off     {}                                                            -> % the mesh's volume is off the CAD's
    gap_to_cad     {"stat": "max|p95"}                                           -> mm the boundary sits off the CAD
    engine         {}                                                            -> the engine that built it
    by_eye         {"look_for": "..."}                                           -> no number: the checker looks

A line's bar is one of: target with tolerance_pct (or tolerance_abs); at_most; at_least; equals.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

MEASURES = ("element_size", "size_ratio", "size_at", "spread", "element_count", "layer_count", "layer_coverage",
            "min_quality",
            "inverted", "max_non_ortho", "max_skewness", "kind_share", "element_order", "engine", "growth",
            "volume_off", "gap_to_cad", "by_eye", "max_aspect", "max_jacobian_ratio", "min_dihedral", "max_dihedral",
            "through_wall")

#: THE KIND AS ASKED, read as the mesh's own kind names (gmsh_facts._KIND) and, when the name says it, an order (live
#: run 4, 16 Dec: a "tet10" line read 0% of a quadratic tet mesh and its miss reached the user as a checker bug)
_KIND_WORDS = {"tet": "tetrahedra", "tets": "tetrahedra", "tetra": "tetrahedra", "tetrahedron": "tetrahedra",
               "tetrahedral": "tetrahedra", "hex": "hexahedra", "hexes": "hexahedra", "hexahedron": "hexahedra",
               "hexahedral": "hexahedra", "brick": "hexahedra", "bricks": "hexahedra", "prism": "prisms",
               "wedge": "prisms", "wedges": "prisms", "pyramid": "pyramids"}
_ORDER_WORDS = {"tet4": ("tetrahedra", 1), "tet10": ("tetrahedra", 2), "c3d4": ("tetrahedra", 1),
                "c3d10": ("tetrahedra", 2), "hex8": ("hexahedra", 1), "hex20": ("hexahedra", 2),
                "c3d8": ("hexahedra", 1), "c3d20": ("hexahedra", 2), "hex27": ("hexahedra", 2)}


def kind_asked(kind: Any) -> tuple[str, int | None]:
    """(the mesh's kind name, the order the name asks or None) for a kind as the engineer wrote it: "tet10",
    "C3D10", "quadratic tetrahedra", "linear tets", "tetrahedra"."""
    words = str(kind or "").strip().lower().replace("-", " ").replace("_", " ").split()
    order = None
    rest = []
    for w in words:
        if w in ("quadratic", "second", "order", "2nd", "10", "10node", "parabolic"):
            order = 2 if w != "order" else order
        elif w in ("linear", "first", "1st", "4", "4node"):
            order = 1
        elif w in ("node", "noded", "element", "elements"):
            continue
        else:
            rest.append(w)
    name = " ".join(rest)
    if name.replace(" ", "") in _ORDER_WORDS:
        k, o = _ORDER_WORDS[name.replace(" ", "")]
        return k, o
    return _KIND_WORDS.get(name, name), order


def check_line(line: dict[str, Any], exists) -> str:
    m = line.get("measure") or {}
    what = m.get("what")
    if what not in MEASURES:
        return f"{line.get('id')}: measure.what is one of {', '.join(MEASURES)}"
    if what in ("element_size", "size_ratio", "spread") and not m.get("where"):
        return f"{line.get('id')}: measure.where names no place; name the parts, faces, edges or regions"
    if what == "size_ratio" and not m.get("to"):
        return f"{line.get('id')}: measure.to names no place to compare with"
    if what == "size_at" and not isinstance(m.get("point"), list):
        return f"{line.get('id')}: measure.point is [x, y, z] in mm"
    for key in ("where", "to"):
        for r in m.get(key) or []:
            if not isinstance(r, dict) and not exists(str(r)):
                return f"{line.get('id')}: {r!r} is not in this model"
    if what == "by_eye":
        return "" if str(m.get("look_for") or "").strip() else f"{line.get('id')}: say what to look for"
    bars = [k for k in ("target", "at_most", "at_least", "equals") if line.get(k) is not None]
    if len(bars) != 1:
        return f"{line.get('id')}: give exactly one of target (+ tolerance), at_most, at_least, equals"
    if line.get("target") is not None and line.get("tolerance_pct") is None and line.get("tolerance_abs") is None:
        return f"{line.get('id')}: a target needs tolerance_pct or tolerance_abs (sizes are about +-10-20%)"
    if not str(line.get("says") or "").strip():
        return f"{line.get('id')}: write the line in plain words in 'says'"
    return ""


def digest(lines: list[dict[str, Any]]) -> str:
    return hashlib.sha256(json.dumps(lines, sort_keys=True).encode()).hexdigest()[:16]


def measure(line: dict[str, Any], mesh, engine: str) -> Any:
    """The number this line is judged by, on one built mesh (None when it cannot be measured there)."""
    m = line.get("measure") or {}
    what = m.get("what")
    stat = m.get("stat") or "median"

    def size(places: list[Any]) -> float | None:
        vals = []
        weights = []
        for r in places or []:
            got = mesh.size_of(r)
            if got.get("count"):
                vals.append(float(got.get(stat, got.get("median"))))
                weights.append(float(got["count"]))
        if not vals:
            return None
        if stat == "min":
            return min(vals)
        if stat == "max":
            return max(vals)
        return sum(v * w for v, w in zip(vals, weights, strict=True)) / sum(weights)

    if what == "element_size":
        return size(m.get("where") or [])
    if what == "size_ratio":
        a, b = size(m.get("where") or []), size(m.get("to") or [])
        return a / b if a and b else None
    if what == "size_at":
        got = mesh.at_points([m.get("point")])
        return got[0].get("size_mm") if got else None
    if what == "spread":
        vals = [mesh.size_of(r) for r in m.get("where") or ["all"]]
        p10 = min((v["p10"] for v in vals if v.get("count")), default=None)
        p90 = max((v["p90"] for v in vals if v.get("count")), default=None)
        return p90 / p10 if p10 and p90 else None
    if what == "element_count":
        return mesh.facts.get("elements")
    if what == "layer_count":
        layers = mesh.facts.get("layers") or {}
        got = [layers.get(str(r)) for r in m.get("where") or ["all"]]
        got = [g for g in got if g is not None]
        return min(got) if got else layers.get("all")
    if what == "layer_coverage":
        cover = mesh.facts.get("layer_cover") or {}
        got = [cover.get(str(r)) for r in m.get("where") or []]
        got = [g for g in got if g is not None]
        return min(got) if got else None
    if what == "min_quality":
        quality = mesh.facts.get("quality") or {}
        if m.get("kind"):
            return (quality.get("min_by_kind") or {}).get(str(m["kind"]))
        return quality.get("min")
    if what == "inverted":
        return (mesh.facts.get("quality") or {}).get("inverted")
    if what in ("max_non_ortho", "max_skewness"):
        return (mesh.facts.get("quality") or {}).get(what)
    if what in ("max_aspect", "max_jacobian_ratio", "min_dihedral", "max_dihedral"):
        # the solvers' own shape measures on the tetrahedra (gmsh_facts.shape_measures)
        return (mesh.facts.get("shape") or {}).get(what)
    if what == "through_wall":
        # about how many elements lie through each thin wall: the thinnest count over the faces named (or all)
        walls = mesh.facts.get("through_wall") or {}
        got = [walls[str(r)] for r in m.get("where") or walls if str(r) in walls]
        return min(got) if got else None
    if what == "kind_share":
        kinds = mesh.facts.get("kinds") or {}
        total = sum(kinds.values()) or 1
        kind, order = kind_asked(m.get("kind"))
        if order is not None and mesh.facts.get("order") is not None and int(mesh.facts["order"]) != order:
            return 0.0             # (quadratic tets asked of a linear mesh: none of its elements are those)
        return round(100.0 * kinds.get(kind, 0) / total, 2)
    if what == "element_order":
        # 1 linear (tet4), 2 quadratic (tet10): the order the mesh was built at
        order = mesh.facts.get("order")
        return int(order) if order is not None else None
    if what == "engine":
        return engine
    if what == "growth":
        # how fast the size changes between neighbours (elements sharing a face): a messy transition reads here
        g = mesh.facts.get("growth") or {}
        return g.get("p99" if m.get("stat") == "p99" else "max")
    if what == "volume_off":
        # how far the mesh's volume is off the CAD part's, either way: a thin section or an edge not followed
        off = (mesh.facts.get("volume") or {}).get("off_pct")
        return abs(float(off)) if off is not None else None
    if what == "gap_to_cad":
        # how far the boundary sits off the CAD surface, mm (engineer/cad_gap): the largest, or 95% of its area within
        gap = mesh.facts.get("gap_to_cad") or {}
        return gap.get("p95_mm" if m.get("stat") == "p95" else "max_mm")
    return None


def gap_tolerance(lines: list[dict[str, Any]]) -> tuple[float, str] | None:
    """The gap to the CAD a checklist line allows (mm, its id), when one holds the gap's largest to a bar: its
    at_most, or target plus its tolerance. The user's own tolerance is then the bar for the gap's bad spots, never
    the share of the element size (engineer/cad_gap)."""
    for ln in lines or []:
        m = ln.get("measure") or {}
        if m.get("what") != "gap_to_cad" or m.get("stat") == "p95":
            continue
        try:
            if ln.get("at_most") is not None:
                return float(ln["at_most"]), str(ln.get("id"))
            if ln.get("target") is not None:
                t = float(ln["target"])
                tol = float(ln.get("tolerance_abs") if ln.get("tolerance_abs") is not None
                            else t * float(ln.get("tolerance_pct") or 0.0) / 100.0)
                return t + tol, str(ln.get("id"))
        except (TypeError, ValueError):
            continue
    return None


def within(line: dict[str, Any], value: Any) -> bool | None:
    """Is the measured number inside the line's bar? None when there is no number to judge."""
    if (line.get("measure") or {}).get("what") == "by_eye" or value is None:
        return None
    if line.get("equals") is not None:
        # a count measured as 5.0 meets "equals 5": numbers are compared as numbers, a word (an engine) as a word
        try:
            return abs(float(value) - float(line["equals"])) <= 1e-9 * max(1.0, abs(float(line["equals"])))
        except (TypeError, ValueError):
            return str(value) == str(line["equals"])
    v = float(value)
    if line.get("at_most") is not None:
        return v <= float(line["at_most"])
    if line.get("at_least") is not None:
        return v >= float(line["at_least"])
    t = float(line["target"])
    tol = abs(t) * float(line["tolerance_pct"]) / 100.0 if line.get("tolerance_pct") is not None \
        else float(line.get("tolerance_abs") or 0.0)
    return abs(v - t) <= tol


def miss(line: dict[str, Any], value: Any) -> float:
    """How far outside its bar a line is, as a share (0 = inside). A line with no number counts 0 here; the checker's
    verdict carries it."""
    ok = within(line, value)
    if ok is None or ok:
        return 0.0
    if line.get("equals") is not None:
        return 1.0
    v = float(value)
    for key, worse in (("at_most", v - float(line.get("at_most") or 0)), ("at_least", float(line.get("at_least") or 0) - v)):
        if line.get(key) is not None:
            return max(0.0, worse) / max(abs(float(line[key])), 1e-12)
    t = float(line["target"])
    tol = abs(t) * float(line["tolerance_pct"]) / 100.0 if line.get("tolerance_pct") is not None \
        else float(line.get("tolerance_abs") or 0.0)
    return max(0.0, abs(v - t) - tol) / max(abs(t), 1e-12)


def scores(lines: list[dict[str, Any]], measured: dict[str, Any], verdicts: dict[str, bool] | None) -> dict[str, float]:
    """Per line: how far off (0 = met). A checker fail on a line with no number counts as 1."""
    out = {}
    for ln in lines:
        lid = ln["id"]
        out[lid] = miss(ln, measured.get(lid))
        if verdicts and verdicts.get(lid) is False and out[lid] == 0.0 and within(ln, measured.get(lid)) is None:
            out[lid] = 1.0
    return out


def nearer_the_ask(lines: list[dict[str, Any]], new: dict[str, Any], best: dict[str, Any],
                   margin: float = 0.02) -> bool:
    """Between two builds that both meet every line: is the new one nearer what the user ASKED (the summed share
    each asked line with a target is off its target, by more than `margin`)? Live run 3, 15 Dec: the approved plan
    was 2x coarser; the first build came out 1.5x, inside a wide bar; the rebuild made for the plan came out 2x - and
    the first stayed "best" because neither failed a line, so the user got the mesh that broke the plan."""
    def off(measured: dict[str, Any]) -> float | None:
        total, n = 0.0, 0
        for ln in lines:
            if ln.get("kind") != "asked" or ln.get("target") is None:
                continue
            v = measured.get(ln["id"])
            if not isinstance(v, (int, float)):
                return None
            total += abs(float(v) - float(ln["target"])) / max(abs(float(ln["target"])), 1e-12)
            n += 1
        return total if n else None
    a, b = off(new), off(best)
    return a is not None and b is not None and a < b - margin


def better(new: dict[str, float], best: dict[str, float], eps: float = 0.02) -> bool:
    """The rebuild replaces the best mesh only if it is better on a line the best one failed and no worse anywhere."""
    failed = [k for k, v in best.items() if v > 0]
    gains = any(new.get(k, 0.0) < best[k] - 1e-9 for k in failed)
    worse = any(new.get(k, 0.0) > best.get(k, 0.0) + eps for k in new)
    return gains and not worse
