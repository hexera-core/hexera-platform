# Responsibility: v5's SURFACE CROSSING detectors (step 9): what kind of crossing a surface_crossing defect is -
#                 DUPLICATE faces, NEAR-COINCIDENT faces, or a TRUE crossing - from one kernel measurement of the
#                 faces at the defect, and the cause that picks the rule seed and aims the class menu.
# Owns: `crossing_kind` (the pure rule per measured pair), `attach_crossing` (pure: the kind, pairs and aim on the
#       defects), `measure_crossings` (the driver diagnose calls), the thresholds.
# Boundaries: the measurement is `crossing_kernel.v5_crossing_facts`; the class itself is `diagnose.classify_site`'s
#             (this only refines a surface_crossing defect's CAUSE). The menus per kind are `loop.CLASS_REPAIRS`.
"""Surface-crossing kinds (spec "Defect classes" 2 / owner's horizontal-coverage list: edge through face, true face-face
crossing, duplicate faces):

- `duplicate_faces`: two faces of the same surface type, the same area (within `DUPLICATE_AREA_REL`) and the same box
  (within the coincidence tolerance, `tolerance_mm`), touching - one face written twice, usually once per body. Rule: remove_duplicate_faces
  (the pair becomes one shared face).
- `true_crossing`: the two faces' section runs through the interior of at least one of them (an edge through a face,
  or two faces passing through each other). Rule: imprint_crossing (split both along the intersection curve).
- `near_coincident`: parallel faces (normal angle <= `PARALLEL_DEG`) within the coincidence tolerance that are not
  duplicates (a partial overlap of two coplanar faces). Rule: unify_same_domain on the pair, then a fragment.

A defect whose faces show none of these keeps its class and the class's general row (`surface_crossing`)."""

from __future__ import annotations

import dataclasses
from typing import Any

from meshpipeline.cad.repair_v4.limits import COINCIDENCE_ABS_MM, coincidence_tolerance
from meshpipeline.cad.repair_v4.local_verify import Defect

CLASS = "surface_crossing"
#: two faces are the same face written twice when their areas agree to this share of the larger
DUPLICATE_AREA_REL = 1e-3
#: parallel surfaces, orientation-free (= conformal_kernel.PARALLEL_DEG)
PARALLEL_DEG = 1.0
#: kinds in the order a defect showing several is repaired by (the most decisive repair first)
KIND_ORDER = ("duplicate_faces", "true_crossing", "near_coincident")
#: at most this many measured pairs ride on a cause (the trace stays readable)
MAX_CAUSE_PAIRS = 6
#: a crossing between TWO bodies names no face for defeature (`op_targets`, read by `seq.params_for`/`aim_reason`):
#: removing one body's feature where the other body sits grows it into that body - on the wave snap-nrm-202611290944
#: defeature at cfe077313b04's crossing made "body_overlap on B1/B4, B1/B5" both times it ran, and elsewhere it ran
#: 42-177 s to a timeout. The two bodies are conformalise's and imprint_crossing's.
ACROSS_BODIES_TARGETS: dict[str, list[str]] = {"defeature": []}


def tolerance_mm(diag: float | None) -> float:
    """What two faces may differ by and still be one: the slip size `limits.coincidence_tolerance`."""
    return coincidence_tolerance(float(diag)) if diag else COINCIDENCE_ABS_MM


def crossing_kind(row: dict, tol: float) -> str | None:
    """The crossing kind of one measured pair (a `v5_crossing_facts` row), or None for a mere touch. Pure."""
    gap = row.get("gap_mm")
    if gap is None or gap > tol:
        return None
    area_a, area_b = float(row.get("area_a_mm2") or 0.0), float(row.get("area_b_mm2") or 0.0)
    if (row.get("surface_a") == row.get("surface_b") and max(area_a, area_b) > 0
            and abs(area_a - area_b) <= DUPLICATE_AREA_REL * max(area_a, area_b)
            and float(row.get("box_dev_mm") if row.get("box_dev_mm") is not None else 1e300) <= tol):  # type: ignore[arg-type]
        return "duplicate_faces"
    if (row.get("section_mm") or 0.0) > 0.0:
        return "true_crossing"
    angle = row.get("normal_angle_deg")
    if angle is not None and angle <= PARALLEL_DEG:
        return "near_coincident"
    return None


def _across(pair: dict) -> dict:
    """The cause's body facts for a pair across TWO bodies (`body_a`/`body_b`, and no defeature target:
    `ACROSS_BODIES_TARGETS`); nothing for a pair within one body. Pure."""
    if not (pair.get("body_a") and pair.get("body_b") and pair["body_a"] != pair["body_b"]):
        return {}
    return {"body_a": pair["body_a"], "body_b": pair["body_b"],
            "op_targets": {op: list(faces) for op, faces in ACROSS_BODIES_TARGETS.items()}}


def at_points(defect: Defect, point_pairs: list[dict]) -> Defect:
    """`defect` aimed at the face pairs nearest the points its mesher printed (fix 5), when no crossing kind was
    measured: the class menu's face ops then act on the two faces at the failure, not on every face within h of it,
    and the body ops on their two bodies. Unchanged without a pair. Pure."""
    if not point_pairs:
        return defect
    first = point_pairs[0]
    aim = list(dict.fromkeys(f for p in point_pairs for f in (p["a"], p["b"])))
    cause = {**(defect.cause or {}), "aim": aim, "point_pairs": point_pairs[:MAX_CAUSE_PAIRS]}
    cause.update(_across(first))
    return dataclasses.replace(defect, cause=cause, rule=f"{defect.rule}; at the mesher's point: {first['a']} and "
                                                         f"{first['b']} ({len(point_pairs)} point(s))")


def attach_crossing(defect: Defect, rows: list[dict], tol: float, point_pairs: list[dict] | None = None) -> Defect:
    """`defect` with its crossing kind, the measured pairs, the duplicate pairs (across bodies: what
    remove_duplicate_faces can merge) and the AIM (the faces of the pairs of that kind, those at a mesher's point
    first). Rows carry stable ids (`a`/`b` faces, `body_a`/`body_b`). With no row a crossing, aimed at the point
    pairs (`at_points`), else unchanged. Pure."""
    kinds = {k: [r for r in rows if crossing_kind(r, tol) == k] for k in KIND_ORDER}
    kind = next((k for k in KIND_ORDER if kinds[k]), None)
    if kind is None:
        return at_points(defect, point_pairs or [])
    at = {frozenset((p["a"], p["b"])) for p in point_pairs or []}
    picked = sorted(kinds[kind], key=lambda r: frozenset((r["a"], r["b"])) not in at)
    aim = list(dict.fromkeys(f for r in picked for f in (r["a"], r["b"])))
    dups = [[r["a"], r["b"]] for r in kinds["duplicate_faces"]
            if r.get("body_a") and r.get("body_b") and r["body_a"] != r["body_b"]]
    first = picked[0]
    cause = {**(defect.cause or {}), "kind": kind, "aim": aim, "tol_mm": tol,
             "crossing": [{k: r.get(k) for k in ("a", "b", "body_a", "body_b", "surface_a", "surface_b", "gap_mm",
                                                 "normal_angle_deg", "section_mm", "box_dev_mm")}
                          for r in picked[:MAX_CAUSE_PAIRS]],
             "duplicate_pairs": dups[:MAX_CAUSE_PAIRS]}
    cause.update(_across(first))
    what = {"duplicate_faces": "duplicate of", "true_crossing": "crosses", "near_coincident": "lies on"}[kind]
    rule = (f"{defect.rule}; measured {kind}: {first['a']} {what} {first['b']}"
            + (f" ({len(picked)} pairs)" if len(picked) > 1 else ""))
    return dataclasses.replace(defect, cause=cause, rule=rule)


def _faces_of(defect: Defect) -> list[str]:
    cause = defect.cause or {}
    named = [e for e in defect.entities if str(e)[:1] == "F"]
    contacts = [f for p in cause.get("pairs") or [] if isinstance(p, dict) for f in (p.get("a"), p.get("b"))]
    return list(dict.fromkeys(f for f in (*named, *contacts) if isinstance(f, str) and f[:1] == "F"))


def measure_crossings(pool: Any, ws: Any, defects: list[Defect], *, h_mm: float | None = None) -> list[Defect]:
    """`defects` with every surface_crossing defect's crossing measured (`v5_crossing_facts`, one call per distinct
    face set) and attached. A failed measurement leaves the defect as diagnosed."""
    from meshpipeline.cad.repair_v4.sites import _call, _reverse

    reverse = _reverse(ws)
    tol = tolerance_mm(getattr(ws, "part_diag_mm", None))
    answers: dict[tuple, tuple[list[dict], list[dict]]] = {}
    out: list[Defect] = []
    for d in defects:
        faces = [f for f in _faces_of(d) if f in ws.indices] if d.cls == CLASS else []
        points = points_of(d) if d.cls == CLASS else []
        if not faces and not points:
            out.append(d)
            continue
        key = (tuple(sorted(faces)), tuple(tuple(p) for p in points))
        if key not in answers:
            got = _call(pool, "v5_crossing_facts", {"brep_path": ws.brep_path, "tol_mm": tol,
                                                    "part_diag_mm": getattr(ws, "part_diag_mm", None),
                                                    "faces": [ws.indices[f] for f in faces], "points": points,
                                                    "point_reach_mm": point_reach_mm(h_mm, tol)})
            answers[key] = (translate((got or {}).get("pairs") or [], reverse),
                            translate((got or {}).get("point_pairs") or [], reverse))
        rows, at = answers[key]
        out.append(attach_crossing(d, rows, tol, at))
    return out


def points_of(defect: Defect) -> list[list[float]]:
    """The points a mesher located at this defect (printed first), mm, each once."""
    cause = defect.cause or {}
    got = [p.get("xyz") for p in [*(cause.get("printed_points") or []), *(cause.get("located_points") or [])]]
    return [list(map(float, p)) for p in dict.fromkeys(tuple(p) for p in got if p and len(p) == 3)][:4]


#: a mesher's point (a crossing triangle's centroid) lies within about one element of the faces that cross: the
#: faces paired with it are searched within this share of h, never under a millimetre
POINT_REACH_OF_H = 0.5


def point_reach_mm(h_mm: float | None, tol: float) -> float:
    return max(1.0, 10.0 * tol, POINT_REACH_OF_H * float(h_mm or 0.0))


def translate(raw: list[dict], reverse: dict) -> list[dict]:
    """Kernel rows -> stable ids (`a`/`b` faces, `body_a`/`body_b`); a row whose face has no live id is dropped."""
    out = []
    for p in raw:
        a, b = reverse.get(("F", int(p["a"]))), reverse.get(("F", int(p["b"])))
        if a is None or b is None:
            continue
        out.append({**p, "a": a, "b": b,
                    "body_a": reverse.get(("B", int(p["solid_a"]))) if p.get("solid_a") else None,
                    "body_b": reverse.get(("B", int(p["solid_b"]))) if p.get("solid_b") else None})
    return out
