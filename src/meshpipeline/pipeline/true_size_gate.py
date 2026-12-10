# Responsibility: UNIT-7 over the delivered mesh - its wall is the size of the part the user confirmed, on every route.
# Boundaries: reads the mesh manifest's boxes and the run's confirmed size; writes one record (true_size.json) beside
#   the mesh. The executor decides what a wrong size means for the attempt.
# Collaborates with: contracts/true_size.py, application/true_size.py, application/final_result.py (the result line).
from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from pathlib import Path

from meshpipeline.contracts.true_size import RULE, SizeVerdict, judge, mm_words

logger = logging.getLogger(__name__)

#: the record beside the mesh: the verdict and the sentence the result says
FILE = "true_size.json"


def wall_size_mm(manifest: Mapping | None, flow_topology: str = "") -> tuple | None:
    """The delivered wall's three sides in mm, off the mesh manifest: the body's own box (every flow engine records
    the wall it meshed round), else - where the mesh IS the part (an internal flow's passage, an FEA or shell part) -
    the mesh's own bounds. None for an external mesh with no body box (its bounds are the far field)."""
    if not isinstance(manifest, Mapping) or str(manifest.get("mesh_units") or "m") != "m":
        return None
    geo = manifest.get("geometry")
    if not isinstance(geo, Mapping):
        return None
    try:
        box = geo.get("body_box")
        if isinstance(box, Mapping):
            return tuple(1000.0 * (float(box[f"{a}max"]) - float(box[f"{a}min"])) for a in "xyz")
        if flow_topology != "external":
            return tuple(1000.0 * (float(geo[f"box_{a}max"]) - float(geo[f"box_{a}min"])) for a in "xyz")
    except (KeyError, TypeError, ValueError):
        return None
    return None


def _corrected_words(state: Mapping) -> str:
    """The sentence for a run whose file was read in another unit before meshing (application/true_size.settle)."""
    from meshpipeline.application.true_size import CORRECTED
    interp = ((state or {}).get("geometry") or {}).get("interpretation") or {}
    if str(interp.get("evidence") or "") != CORRECTED:
        return ""
    from meshpipeline.contracts.geometry_units import LengthUnit
    from meshpipeline.contracts.unit_plausibility import UNIT_WORDS
    try:
        unit = UNIT_WORDS[LengthUnit(str(interp.get("unit")))]
    except (KeyError, ValueError):
        unit = str(interp.get("unit") or "")
    return f"I read the file in {unit} so the mesh is built at the size confirmed on the check."


def reason(v: SizeVerdict) -> str:
    """The stop's one sentence, naming both sizes."""
    said = (f"Your part was confirmed at {mm_words(v.confirmed_mm)}, but the mesh wall came out "
            f"{mm_words(v.measured_mm)}")
    if v.status == "unit_factor" and v.factor:
        k = v.factor if v.factor >= 1 else 1.0 / v.factor
        said += f", {k:.4g} times {'larger' if v.factor >= 1 else 'smaller'} - a unit mix-up, so it was not delivered"
    else:
        said += ", so it is not your part and was not delivered"
    return said + "."


def check(state: Mapping, workspace, manifest: Mapping | None) -> SizeVerdict:
    """UNIT-7: judge the delivered wall against the confirmed size, and write the record the result says it from.
    Never raises: a size that cannot be read is 'unmeasured' (logged), never a refusal."""
    from meshpipeline.application.true_size import confirmed_size_mm
    st = state or {}
    topo = str(st.get("flow_topology") or "")
    try:
        confirmed = confirmed_size_mm(str(st.get("session_id") or ""), str(st.get("request_txt") or ""))
        v = judge(confirmed, wall_size_mm(manifest, topo), inside=topo == "internal")
    except Exception:  # noqa: BLE001 - unmeasured, never a refusal
        logger.warning("true size (%s): not judged", RULE, exc_info=True)
        v = SizeVerdict("unmeasured")
    words = v.words()
    if v.status == "near":
        words += (f" The mesh is {v.ratio:.2g} times the size of your part: check it is the part you meant.")
    fixed = _corrected_words(st)
    if fixed:
        words = (words + " " + fixed).strip()
    try:
        (Path(workspace) / FILE).write_text(json.dumps({**v.as_dict(), "words": words,
                                                        **({"reason": reason(v)} if v.wrong else {})}))
    except (OSError, TypeError):
        logger.warning("true size (%s): record not written", RULE, exc_info=True)
    logger.info("true size (%s): %s - confirmed %s, wall %s", RULE, v.status,
                mm_words(v.confirmed_mm) if v.confirmed_mm else "-", mm_words(v.measured_mm) if v.measured_mm else "-")
    return v


def said(workspace) -> dict:
    """The record check() wrote beside the mesh ({} when none)."""
    try:
        got = json.loads((Path(workspace) / FILE).read_text())
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


__all__ = ["FILE", "check", "reason", "said", "wall_size_mm"]
