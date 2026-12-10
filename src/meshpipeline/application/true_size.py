# Responsibility: UNIT-7 - the size the user confirmed, and the run's geometry held to it before anything is meshed.
# Boundaries: reads the session's stored check (scout.json, confirmed.json) and the request text; it meshes nothing and
#   never changes a stored record - a correction lives on the run's own geometry handle.
# Collaborates with: contracts/true_size.py (the judgement), application/pipeline_run.py (before meshing),
#   pipeline/executor.py (the delivered mesh's wall).
from __future__ import annotations

import dataclasses
import json
import logging
import re

from meshpipeline.contracts.true_size import RULE, SizeVerdict, judge, mm_words

logger = logging.getLogger(__name__)

#: the confirmed part's size as the run's request states it (agents/intake/flow._SIZE reads the same sentence)
_PART_SIZE = re.compile(r"Part size: ([\d.,]+) x ([\d.,]+) x ([\d.,]+) mm")
#: the evidence a corrected interpretation carries, so the executor and the result can say it
CORRECTED = f"{RULE}: rescaled to the size confirmed on the check"


def _stored(session_id: str, name: str) -> dict:
    if not session_id:
        return {}
    try:
        from meshpipeline.application.geometry_check import check_object_key
        from meshpipeline.contracts.object_storage import get_object_store
        got = json.loads(get_object_store().get_bytes(object_key=check_object_key(session_id, name)))
        return got if isinstance(got, dict) else {}
    except Exception:  # noqa: BLE001 - nothing stored, or unreadable: nothing to judge by
        return {}


def _three(v) -> list[float] | None:
    try:
        s = [float(x) for x in v]
    except (TypeError, ValueError):
        return None
    return s if len(s) == 3 and max(abs(x) for x in s) > 0 else None


def size_from_text(text: str) -> list[float] | None:
    """The 'Part size: A x B x C mm.' the run's request states, or None."""
    m = _PART_SIZE.search(str(text or ""))
    return _three(g.replace(",", "") for g in m.groups()) if m else None


def confirmed_size_mm(session_id: str, request_txt: str = "") -> list[float] | None:
    """The part's size as the user confirmed it on the check - the size the stage showed, as stored with the
    confirmation (never re-scaled: it is what the user saw and agreed to) - else as the request states it."""
    rec = _stored(session_id, "confirmed.json")
    return _three(rec.get("size_mm") or ()) or size_from_text(request_txt)


def run_size_mm(session_id: str, scale_to_metres: float) -> list[float] | None:
    """The part's size as this run will stage it: the scout's measurement, read at `scale_to_metres`."""
    facts = (_stored(session_id, "scout.json").get("facts") or {})
    size, scale = _three(facts.get("size_mm") or ()), facts.get("scale_to_m")
    try:
        k = float(scale_to_metres) / float(scale)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return [v * k for v in size] if size else None


def _unit_for(scale: float):
    from meshpipeline.contracts.geometry_units import SCALE_TO_METRES
    for unit, s in SCALE_TO_METRES.items():
        if abs(s / scale - 1.0) <= 1e-6:
            return unit, s
    return None, None


def settle(materialized, *, session_id: str, request_txt: str = "", inside: bool = False):
    """(geometry, said, verdict): the run's geometry held to the size the user confirmed, BEFORE it is meshed.

    The stage size is the size that gets meshed. When the run would stage the part a plain unit factor away from the
    size confirmed on the check (25.4, 1000 ...) and that factor lands on a unit the platform names, the run's
    geometry is read in that unit instead - a correction on this run's handle only, said in one sentence. Anything
    else is left to the delivered-mesh check (pipeline/executor), which measures the mesh itself."""
    interp = getattr(materialized, "interpretation", None)
    if interp is None:
        return materialized, "", SizeVerdict("unmeasured")
    confirmed = confirmed_size_mm(session_id, request_txt)
    run = run_size_mm(session_id, float(interp.scale_to_metres))
    v = judge(confirmed, run, inside=inside)
    if v.status != "unit_factor" or not v.factor:
        return materialized, "", v
    unit, scale = _unit_for(float(interp.scale_to_metres) / float(v.factor))
    if unit is None:
        logger.warning("true size (%s): the run reads the part at %s, %g times the confirmed %s, and no unit the "
                       "platform names fixes it - left to the delivered-mesh check", RULE, mm_words(run), v.ratio,
                       mm_words(confirmed))
        return materialized, "", v
    from meshpipeline.contracts.unit_plausibility import UNIT_WORDS
    fixed = dataclasses.replace(interp, unit=unit.value, scale_to_metres=float(scale), evidence=CORRECTED)
    said = (f"Your part was confirmed at {mm_words(confirmed)}, but its file read in {interp.unit} makes it "
            f"{mm_words(run)}; I read the file in {UNIT_WORDS.get(unit, unit.value)} so the mesh is built at the "
            f"confirmed size.")
    logger.warning("true size (%s): %s", RULE, said)
    return dataclasses.replace(materialized, interpretation=fixed), said, v


__all__ = ["CORRECTED", "confirmed_size_mm", "run_size_mm", "settle", "size_from_text"]
