# Responsibility: THE SWARM INSIDE ONE MESH (spec 6.8): "think in parallel, apply in order". Several bad regions of one
#   built mesh are tried on copies of the base at the same time; the kept reworks are then applied together by ONE
#   joining build through today's sequential rework path. This module is the code's half of the safety rule: before a
#   join, no two areas may overlap or share elements, with a one-element margin between them.
# Owns: the extent of a rework's area (faces, a box, or a point with a radius, plus the rework's reach), the gap between
#   two areas, the overlap verdict with its reason, and the split of a list of reworks into joining passes in which no
#   two areas overlap (order kept).
# Boundaries: facts and refusals only. Opus chooses the regions, the fixes, whether overlapping areas are merged into
#   one rework or run in separate builds. Nothing here builds a mesh: the joining build is a normal rework build
#   (engineer/session._t_rework_region -> engineer/routes/gmsh_fea.py, engineer/routes/hexcore.py), which runs its
#   reworks one after another on the result of the one before, as today.
#   Two areas whose extent is not known are treated as overlapping (the safe side), and the reason says so.
# Collaborates with: engineer/ws_tools/region_swarm.py (the lead's tools), application/study_lead.py (the study of kind
#   region_swarm that runs the trials and the joining build), application/engineer_part.py (the part's scene read
#   when the check finished: each face's box and neighbours).
from __future__ import annotations

import io
import json
import logging
import math
import tarfile
from typing import Any

logger = logging.getLogger(__name__)

Box = tuple[tuple[float, float, float], tuple[float, float, float]]


def _floats(v: Any, n: int) -> list[float] | None:
    try:
        got = [float(x) for x in v]
    except (TypeError, ValueError):
        return None
    return got if len(got) == n and all(math.isfinite(x) for x in got) else None


def _face_box(face: dict[str, Any]) -> Box | None:
    b = _floats(face.get("box_mm"), 6)
    if b is None:
        return None
    return (min(b[0], b[3]), min(b[1], b[4]), min(b[2], b[5])), (max(b[0], b[3]), max(b[1], b[4]), max(b[2], b[5]))


def _union(a: Box | None, b: Box | None) -> Box | None:
    if a is None:
        return b
    if b is None:
        return a
    return (tuple(min(x, y) for x, y in zip(a[0], b[0], strict=True)),       # type: ignore[return-value]
            tuple(max(x, y) for x, y in zip(a[1], b[1], strict=True)))


def _grow(b: Box, by: float) -> Box:
    return (tuple(x - by for x in b[0]), tuple(x + by for x in b[1]))              # type: ignore[return-value]


def area_faces(rework: dict[str, Any]) -> list[str]:
    where = rework.get("where") or {}
    return [str(f) for f in where.get("faces") or []]


def reach_mm(rework: dict[str, Any]) -> float:
    """How far off its faces a rework's area goes (its args.reach_mm), 0 when not set."""
    try:
        return max(0.0, float((rework.get("args") or {}).get("reach_mm") or 0.0))
    except (TypeError, ValueError):
        return 0.0


def area_box(rework: dict[str, Any], faces: dict[str, dict[str, Any]]) -> tuple[Box | None, str]:
    """The box (mm) a rework's area lies in: its faces' boxes, its box, or its point and radius, grown by its reach.
    (None, why) when its extent is not known."""
    where = rework.get("where") or {}
    box: Box | None = None
    if where.get("box") is not None:
        b = _floats(where.get("box"), 6)
        if b is None:
            return None, "its box is not six numbers"
        box = _face_box({"box_mm": b})
    if where.get("point") is not None:
        p = _floats(where.get("point"), 3)
        try:
            r = float(where.get("radius_mm"))
        except (TypeError, ValueError):
            r = float("nan")
        if p is None or not math.isfinite(r) or r < 0:
            return None, "its point needs three numbers and a radius_mm"
        box = _union(box, ((p[0] - r, p[1] - r, p[2] - r), (p[0] + r, p[1] + r, p[2] + r)))
    for f in area_faces(rework):
        row = faces.get(f)
        fb = _face_box(row) if row else None
        if fb is None:
            return None, f"the extent of face {f} is not known (no box for it in the part's reading)"
        box = _union(box, fb)
    if box is None:
        return None, "it names no faces, box or point"
    return _grow(box, reach_mm(rework)), ""


def box_gap_mm(a: Box, b: Box) -> float:
    """The distance (mm) between two boxes; 0 when they touch or overlap."""
    d2 = 0.0
    for i in range(3):
        d = max(a[0][i] - b[1][i], b[0][i] - a[1][i], 0.0)
        d2 += d * d
    return math.sqrt(d2)


def label(rework: dict[str, Any], i: int) -> str:
    return str(rework.get("region") or rework.get("name") or f"rework {i + 1}")


def overlap(a: dict[str, Any], b: dict[str, Any], faces: dict[str, dict[str, Any]], margin_mm: float,
            names: tuple[str, str] = ("the first area", "the second area")) -> dict[str, Any]:
    """Whether two rework areas may NOT go into one joining build: {overlap, gap_mm (when known), why}. They may not
    when they change a face in common, change two faces that share an edge, lie closer than the one-element margin,
    or when either's extent is not known."""
    fa, fb = set(area_faces(a)), set(area_faces(b))
    common = sorted(fa & fb)
    if common:
        return {"overlap": True, "why": f"{names[0]} and {names[1]} both change {', '.join(common)}"}
    for f in sorted(fa):
        nb = {str(x) for x in (faces.get(f) or {}).get("neighbours") or []}
        touch = sorted(nb & fb)
        if touch:
            return {"overlap": True,
                    "why": f"{names[0]} ({f}) and {names[1]} ({touch[0]}) are faces that share an edge"}
    box_a, why_a = area_box(a, faces)
    box_b, why_b = area_box(b, faces)
    if box_a is None or box_b is None:
        whose, why = (names[0], why_a) if box_a is None else (names[1], why_b)
        return {"overlap": True, "why": f"the extent of {whose} is not known ({why}), so it is kept apart"}
    gap = box_gap_mm(box_a, box_b)
    if gap <= margin_mm:
        return {"overlap": True, "gap_mm": round(gap, 3),
                "why": (f"{names[0]} and {names[1]} are {gap:.3g} mm apart, inside the one-element margin of "
                        f"{margin_mm:.3g} mm")}
    return {"overlap": False, "gap_mm": round(gap, 3), "why": f"{gap:.3g} mm apart (margin {margin_mm:.3g} mm)"}


def margin_mm(reworks: list[dict[str, Any]], base_facts: dict[str, Any] | None = None,
              element_mm: float | None = None) -> tuple[float, str]:
    """THE ONE-ELEMENT MARGIN (mm) and where it came from: the largest element size the areas may have - each
    rework's own size_mm, the base build's median size (else its base size), and the element size Opus measured and
    gave. A larger margin only keeps more areas apart, which is the safe side."""
    got: list[tuple[float, str]] = []
    for i, r in enumerate(reworks):
        try:
            s = float((r.get("args") or {}).get("size_mm"))
            if math.isfinite(s) and s > 0:
                got.append((s, f"{label(r, i)}'s size_mm"))
        except (TypeError, ValueError):
            pass
    facts = base_facts or {}
    for key, words in (("size_median_mm", "the base build's median element size"),
                       ("base_size_mm", "the base build's base size")):
        try:
            s = float(facts.get(key))
        except (TypeError, ValueError):
            continue
        if math.isfinite(s) and s > 0:
            got.append((s, words))
            break
    if element_mm is not None:
        try:
            s = float(element_mm)
            if math.isfinite(s) and s > 0:
                got.append((s, "the element size you gave"))
        except (TypeError, ValueError):
            pass
    if not got:
        return 0.0, ""
    return max(got, key=lambda t: t[0])


def pairs(reworks: list[dict[str, Any]], faces: dict[str, dict[str, Any]], margin: float) -> list[dict[str, Any]]:
    """Every pair of areas: {a, b, overlap, gap_mm?, why} with a and b the 0-based positions."""
    out = []
    for i in range(len(reworks)):
        for j in range(i + 1, len(reworks)):
            got = overlap(reworks[i], reworks[j], faces, margin, (label(reworks[i], i), label(reworks[j], j)))
            out.append({"a": i, "b": j, **got})
    return out


def join_passes(reworks: list[dict[str, Any]], found: list[dict[str, Any]]) -> list[list[int]]:
    """The reworks split into joining builds, each with no two overlapping areas, the given order kept inside each
    and between them: a rework goes into the first pass after every pass that holds an area it overlaps."""
    clash = {(p["a"], p["b"]) for p in found if p["overlap"]}
    passes: list[list[int]] = []
    for i in range(len(reworks)):
        last = -1
        for k, members in enumerate(passes):
            if any((min(i, j), max(i, j)) in clash for j in members):
                last = k
        if last + 1 < len(passes):
            passes[last + 1].append(i)
        else:
            passes.append([i])
    return passes


def command(rework: dict[str, Any], base: int) -> dict[str, Any]:
    """The rework as the engineer's command (engineer/session._t_rework_region), its base named by the ledger's build
    number ("#<n>"; the worker maps it to its own build id for that base)."""
    c: dict[str, Any] = {"op": "rework", "base": f"#{int(base)}", "tool": rework.get("tool"),
                         "where": dict(rework.get("where") or {})}
    if rework.get("args"):
        c["args"] = dict(rework["args"])
    return c


# ---------------------------------------------------------------------------------------------- the part's faces
def faces_of(session_id: str, store: Any = None) -> dict[str, dict[str, Any]]:
    """Each face's box and neighbours ({"F3": {"box_mm": [...], "neighbours": [...]}}) from the part's reading kept
    when the check finished (application/engineer_part.preread). {} when there is none or it cannot be read (logged):
    areas named by faces are then kept apart, as their extent is not known."""
    try:
        from meshpipeline.artifact_keys import engineer_chat_key
        if store is None:
            from meshpipeline.contracts.object_storage import get_object_store
            store = get_object_store()
        key = engineer_chat_key(str(session_id), "preread.tar.gz")
        if not store.exists(object_key=key):
            return {}
        with tarfile.open(fileobj=io.BytesIO(store.get_bytes(object_key=key)), mode="r:gz") as tar:
            member = tar.extractfile("scene/scene.json")
            if member is None:
                return {}
            facts = json.loads(member.read().decode("utf-8"))
        return {str(f["id"]): {k: f[k] for k in ("box_mm", "neighbours") if f.get(k) is not None}
                for f in facts.get("faces") or [] if isinstance(f, dict) and f.get("id")}
    except Exception:  # noqa: BLE001 - areas named by faces are kept apart
        logger.info("region swarm: the part's faces were not read - session=%s", session_id, exc_info=True)
        return {}


__all__ = ["area_box", "area_faces", "box_gap_mm", "command", "faces_of", "join_passes", "label", "margin_mm",
           "overlap", "pairs", "reach_mm"]
