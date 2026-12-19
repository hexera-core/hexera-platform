# Responsibility: The expected element count of a tetrahedral build, from the part's measured volume and face areas and
#   the size commands (live walk, 19 Dec: Opus's own guesses undershot - planned 40-80k, built 32,138; planned 60-110k,
#   built 46,605): the count the sizes ask for, calibrated by a build of this part already measured.
# Boundaries: pure arithmetic over the scene's facts (engineer/gmsh_facts: parts with volume_mm3, faces with area_mm2,
#   radius_mm, thickness_mm) and the command list (engineer/controls). It models the size field the way
#   engineer/gmsh_sizes builds it - a size per part, finer faces and edges growing back at the growth rate, ramps,
#   automatic refinement - in closed form, not exactly; a measured build of the same part sets its scale. Never raises.
# Collaborates with: engineer/session (each set_* result and the plan's card read it), engineer/gmsh_sizes (the defaults).
from __future__ import annotations

import math
from typing import Any

from meshpipeline.engineer.gmsh_sizes import AUTO_FLOOR_SHARE, DEFAULT_GROWTH, POINTS_PER_CIRCLE, THROUGH_THICKNESS

#: tetrahedra per (size)^3 of volume a Delaunay mesh at that size makes (a regular tetrahedron of edge h fills
#: h^3 / (6 sqrt 2); a real mesh's are less regular): the scale with no build of this part measured yet
TETS_PER_CUBE = 6.0
#: the range said round the estimate: wide before any build of the part was measured, narrower once one sets the scale
RANGE_UNCALIBRATED = (0.75, 1.35)
RANGE_CALIBRATED = (0.85, 1.2)
#: the scale a measured build may set, against TETS_PER_CUBE (a build of another kind - shells, hexahedra - is not one)
SCALE_LIMITS = (0.3, 3.0)


def _f(v: Any) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return 0.0
    return x if math.isfinite(x) and x > 0 else 0.0


def _face_excess(area: float, h: float, big: float, a: float, depth: float) -> float:
    """How much more 1/h^3 a face of `area` adds than its part's size would there: the size `h` at the face growing at
    slope `a` back to `big`, through at most `depth` of material."""
    if h >= big or a <= 0:
        return 0.0
    reach = min((big - h) / a, depth) if depth > 0 else (big - h) / a
    top = h + a * reach
    return area * ((1.0 / (2 * a)) * (1.0 / h ** 2 - 1.0 / top ** 2) - reach / big ** 3)


def _edge_excess(length: float, h: float, big: float, a: float) -> float:
    """The same for an edge sized `h`: a tube round the line growing back to `big`."""
    if h >= big or a <= 0:
        return 0.0
    r = (big - h) / a
    inner = (2 * math.pi / a ** 2) * (1.0 / (2 * h) - 1.0 / big + h / (2 * big ** 2))
    return length * (inner - math.pi * r * r / big ** 3)


def _faces_of(part: str, faces: dict[str, dict[str, Any]]) -> list[str]:
    return [fid for fid, f in faces.items() if part in (f.get("parts") or [])]


def _places(where: Any, groups: dict[str, list[str]]) -> list[str]:
    out: list[str] = []
    for w in where if isinstance(where, (list, tuple)) else [where] if where else []:
        if isinstance(w, str):
            out += groups.get(w, [w])
    return out


def density(facts: dict[str, Any], controls: list[dict[str, Any]]) -> float:
    """The integral of 1 / size^3 over the part, mm^-3 * mm^3 (a count before the mesh's own scale). 0 when the facts
    give no volume."""
    parts = [p for p in facts.get("parts") or [] if isinstance(p, dict)]
    faces = {str(f.get("id")): f for f in facts.get("faces") or [] if isinstance(f, dict)}
    edges = {str(e.get("id")): e for e in facts.get("edges") or [] if isinstance(e, dict)}
    if not parts or not sum(_f(p.get("volume_mm3")) for p in parts):
        return 0.0
    controls = [c for c in controls or [] if isinstance(c, dict)]
    groups: dict[str, list[str]] = {}
    for c in controls:
        if c.get("op") == "group" and c.get("name"):
            groups[str(c["name"])] = [str(x) for x in [*(c.get("faces") or []), *(c.get("parts") or [])]]
    growth = DEFAULT_GROWTH
    ppc, through = POINTS_PER_CIRCLE, THROUGH_THICKNESS
    for c in controls:
        if c.get("op") == "growth" and _f(c.get("rate")) > 1:
            growth = _f(c["rate"])
        if c.get("op") == "auto_refinement":
            ppc = int(_f(c.get("points_per_circle")) or ppc)
            through = int(_f(c.get("elements_through_thickness")) or through)
    a = growth - 1.0
    # (the part's diagonal: a part with no size of its own is sized a tenth of it, as gmsh_sizes falls back to)
    diag = _f(facts.get("diag_mm")) or 1.7 * sum(_f(p.get("volume_mm3")) for p in parts) ** (1 / 3)
    base = {str(p.get("id")): diag / 10 for p in parts}
    for c in controls:                              # (later commands on the same part win, as gmsh_sizes reads them)
        if c.get("op") != "size" or not _f(c.get("size_mm")):
            continue
        for r in _places(c.get("where"), groups):
            if r == "all":
                base = dict.fromkeys(base, _f(c["size_mm"]))
            elif r in base:
                base[r] = _f(c["size_mm"])
    total = sum(_f(p.get("volume_mm3")) / base[str(p.get("id"))] ** 3 for p in parts)

    def under(ids: list[str]) -> float:
        sizes = [base[i] for i in ids if i in base]
        return max(sizes) if sizes else max(base.values())

    face_size: dict[str, tuple[float, float]] = {}      # face -> (size, slope)
    auto = dict.fromkeys(faces, True)
    for c in controls:
        if c.get("op") == "auto_refinement":
            for r in _places(c.get("where") or ["all"], groups):
                ids = list(faces) if r == "all" else _faces_of(r, faces) if r in base else [r]
                for fid in ids:
                    if fid in auto:
                        auto[fid] = bool(c.get("on"))

    def finer(fid: str, h: float, slope: float) -> None:
        if fid in faces and h > 0 and (fid not in face_size or h < face_size[fid][0]):
            face_size[fid] = (h, slope)
    for fid, f in faces.items():
        if not auto.get(fid):
            continue
        want = []
        if _f(f.get("radius_mm")) and f.get("kind") != "Plane":
            want.append(2 * math.pi * _f(f["radius_mm"]) / ppc)
        if _f(f.get("thickness_mm")):
            want.append(_f(f["thickness_mm"]) / through)
        big = under([str(x) for x in f.get("parts") or []])
        if want and max(min(want), big * AUTO_FLOOR_SHARE) < big * 0.95:
            finer(fid, max(min(want), big * AUTO_FLOOR_SHARE), a)
    edge_size: dict[str, float] = {}
    for c in controls:
        op = c.get("op")
        if op == "size" and _f(c.get("size_mm")):
            for r in _places(c.get("where"), groups):
                if r in faces:
                    finer(r, _f(c["size_mm"]), a)
                elif r in edges:
                    edge_size[r] = min(edge_size.get(r, math.inf), _f(c["size_mm"]))
        elif op == "graded_size" and _f(c.get("near_mm")):
            near, far, over = _f(c.get("near_mm")), _f(c.get("far_mm")), _f(c.get("over_mm"))
            slope = (far - near) / over if far > near and over else a
            for r in _places(c.get("from"), groups):
                if r in faces:
                    finer(r, near, max(min(slope, a), 1e-3))
                elif r in edges:
                    edge_size[r] = min(edge_size.get(r, math.inf), near)
                elif r in base:
                    for fid in _faces_of(r, faces):
                        finer(fid, near, max(min(slope, a), 1e-3))
    for fid, (h, slope) in face_size.items():
        f = faces[fid]
        big = under([str(x) for x in f.get("parts") or []])
        total += _face_excess(_f(f.get("area_mm2")), h, big, slope, _f(f.get("thickness_mm")))
    for eid, h in edge_size.items():
        e = edges[eid]
        total += _edge_excess(_f(e.get("length_mm")), h, under([str(x) for x in e.get("parts") or []]), a)
    return max(total, 0.0)


def expected(facts: dict[str, Any], controls: list[dict[str, Any]],
             measured: list[tuple[int, list[dict[str, Any]]]] = ()) -> list[int] | None:
    """[low, high] elements the commands ask for on this part, or None when the facts cannot say. `measured`: builds of
    this part already made ((elements, the commands they were built with)) - the newest that fits sets the scale."""
    try:
        here = density(facts, controls)
        if here <= 0:
            return None
        scale, span = TETS_PER_CUBE, RANGE_UNCALIBRATED
        for n, built in reversed(list(measured or ())):
            then = density(facts, built)
            got = float(n or 0) / then if then > 0 else 0.0
            if SCALE_LIMITS[0] * TETS_PER_CUBE <= got <= SCALE_LIMITS[1] * TETS_PER_CUBE:
                scale, span = got, RANGE_CALIBRATED
                break
        mid = scale * here
        return [_round(mid * span[0]), _round(mid * span[1])]
    except Exception:  # noqa: BLE001 - no estimate: the engineer's own stands
        return None


def _round(n: float) -> int:
    """A count as a person says it: two figures (32,138 -> 32,000), at least 1."""
    if n < 100:
        return max(1, int(round(n)))
    step = 10 ** (int(math.log10(n)) - 1)
    return int(round(n / step) * step)


__all__ = ["RANGE_CALIBRATED", "RANGE_UNCALIBRATED", "TETS_PER_CUBE", "density", "expected"]
