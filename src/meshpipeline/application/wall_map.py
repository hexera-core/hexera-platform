# Responsibility: VIEW-thick1 - the wall thickness the check measured under every CAD face, for the stage's
# "Thickness" view before the run: the face map's triangles with their face, each face's wall (or "not measured"),
# the range, and the part's thin spots as marks.
# Owns: the per-face reading of the stored FEA measurement for the screen, its words and the payload.
# Boundaries: one reading, never a second measure - a face's wall is the one the FEA plan sizes by
# (engines/fea_plan._face_wall: the wall of the face away from its thin spots, else its thinnest reading), read from
# the measurement the check stored (cad/fea_measure, facts["fea_measure"]); the faces are the face map the check kept
# (application/face_pick.current). A face the check has no wall for is said as not measured, never given a value.
# Nothing about the CAD is measured here: this serves stored facts (API-NO-CAD).
from __future__ import annotations

import base64
import math
from collections.abc import Mapping

import numpy as np

RULE = "VIEW-thick1"
VERSION = 1
#: the most thin spots marked (the record keeps the part's thinnest already: cad/fea_features.MAX_THIN_SPOTS_PART)
MAX_MARKS = 12


def _f(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) and x > 0 else None


def face_wall(row: Mapping | None) -> float | None:
    """The wall under a face in mm, as the FEA plan reads it, or None when the check measured none there. Pure."""
    from meshpipeline.engines.fea_plan import _face_wall
    if not isinstance(row, Mapping) or row.get("relief"):
        return None
    return _f(_face_wall(row))


def _mm(v: float) -> str:
    v = float(v)
    digits = max(0, 2 - int(math.floor(math.log10(v)))) if v > 0 else 0
    return f"{round(v, digits):.{digits}f}".rstrip("0").rstrip(".") if digits else str(int(round(v)))


def face_line(row: Mapping | None) -> str:
    """The one line the stage shows for a face: "3 mm wall", "3 mm wall, 1.52 mm at its thinnest spot", or
    "Wall not measured here". Pure."""
    t = face_wall(row)
    if t is None:
        return "Wall not measured here"
    spots = [s for s in (_f(sp.get("thickness_mm")) for sp in (row or {}).get("thin_spots") or ()
                         if isinstance(sp, Mapping)) if s is not None and s < t]
    return f"{_mm(t)} mm wall" + (f", {_mm(min(spots))} mm at its thinnest spot" if spots else "")


def _b64(a: np.ndarray) -> str:
    return base64.b64encode(np.ascontiguousarray(a).tobytes()).decode("ascii")


def build(record: Mapping | None, fm, scale: float = 1.0) -> dict | None:
    """The Thickness payload for a stored FEA measurement and a face map (cad/face_map.FaceMap, `scale` its unit to
    the skin's): None when the record measured no wall under any face of the map (a sheet, walls not measured, no
    measurement). Lengths in mm as the record holds them; places in the skin's metres. Pure."""
    if not isinstance(record, Mapping) or fm is None or not len(fm.tris):
        return None
    rows = record.get("faces") if isinstance(record.get("faces"), Mapping) else {}
    walls = {name: face_wall(rows.get(name)) for name in fm.names}
    measured = [t for t in walls.values() if t is not None]
    if not measured:
        return None
    from meshpipeline.application.plan_sizes import merged

    label = np.asarray(fm.label, dtype=np.int64)
    pts, tris, lab = merged(np.asarray(fm.xyz, dtype=np.float64) * float(scale), np.asarray(fm.tris), label)
    used, local = np.unique(tris.ravel(), return_inverse=True)
    faces = [{"id": name, **({"wall_mm": round(walls[name], 4)} if walls[name] is not None else {}),
              "line": face_line(rows.get(name))} for name in fm.names]
    marks = []
    for row in rows.values():
        if not isinstance(row, Mapping) or row.get("relief"):
            continue
        for sp in row.get("thin_spots") or ():
            t, at = _f((sp or {}).get("thickness_mm")), (sp or {}).get("at_mm")
            if t is None or not isinstance(at, (list, tuple)) or len(at) != 3:
                continue
            marks.append({"at_m": [round(float(v) * 1e-3, 9) for v in at], "words": f"{_mm(t)} mm thin spot",
                          "mm": round(t, 4)})
    thick = record.get("thickness") if isinstance(record.get("thickness"), Mapping) else {}
    at, t = thick.get("at_mm"), _f(thick.get("min_mm"))
    if t is not None and isinstance(at, (list, tuple)) and len(at) == 3 and not any(
            abs(m["mm"] - t) <= 1e-9 * max(t, 1.0) for m in marks):
        marks.append({"at_m": [round(float(v) * 1e-3, 9) for v in at], "words": f"{_mm(t)} mm, the thinnest wall",
                      "mm": round(t, 4)})
    marks = sorted(marks, key=lambda m: m["mm"])[:MAX_MARKS]
    unmeasured = sum(1 for t in walls.values() if t is None)
    return {"version": VERSION, "rule": RULE, "units": "m",
            "points_b64": _b64(pts[used].astype(np.float32)), "tris_b64": _b64(local.reshape(-1, 3).astype(np.uint32)),
            "face_b64": _b64(lab.astype(np.uint32)), "triangles": int(len(lab)), "faces": faces,
            "min_mm": round(min(measured), 4), "max_mm": round(max(measured), 4),
            "measured_faces": len(measured), "unmeasured_faces": unmeasured, "marks": marks}


def payload(session_id: str) -> dict | None:
    """The stage's Thickness view for a session: the FEA measurement the check stored (in the unit the check now reads
    the part in) on the face map it kept - None when either is missing or no wall was measured. Never raises."""
    try:
        from meshpipeline.application import face_pick
        from meshpipeline.application.fea_check import in_unit
        from meshpipeline.application.geometry_check import read_check
        from meshpipeline.cad.fea_measure import FACT_KEY

        facts = (read_check(str(session_id)) or {}).get("facts") or {}
        record = facts.get(FACT_KEY)
        if not isinstance(record, dict) or not record.get("faces"):
            return None
        record = in_unit(record, facts.get("scale_to_m"))
        fm, scale = face_pick.current(str(session_id))
        return build(record, fm, scale)
    except Exception:  # noqa: BLE001 - no Thickness view for this part
        return None
