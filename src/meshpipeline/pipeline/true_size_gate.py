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


#: the boundary roles that are the part's own wall (the manifest's patch_types)
WALL_ROLES = ("wall",)


def wall_patch_box_mm(workspace, manifest: Mapping | None) -> tuple | None:
    """The delivered mesh's wall patches' box in mm, measured on the mesh itself (engines/cad_fidelity.mesh_patches:
    the boundary as foamToVTK wrote it, else Gmsh's or VMTK's file). The wall patches are those the manifest types as
    walls; None when there are none or nothing can be read."""
    roles = (manifest or {}).get("patch_types") if isinstance(manifest, Mapping) else None
    walls = {str(n) for n, r in (roles or {}).items() if str(r).lower() in WALL_ROLES} if isinstance(roles, Mapping) \
        else set()
    if not walls or workspace is None:
        return None
    import numpy as np

    from meshpipeline.engines.cad_fidelity import mesh_patches
    pts = [np.asarray(sf.points, dtype=float)[np.unique(np.asarray(sf.tris).ravel())]
           for name, sf in mesh_patches(workspace).items() if name in walls and sf.n]
    if not pts:
        return None
    allp = np.vstack(pts)
    return tuple(float(v) * 1000.0 for v in (allp.max(axis=0) - allp.min(axis=0)))


def wall_size_mm(manifest: Mapping | None, flow_topology: str = "", workspace=None) -> tuple | None:
    """The delivered wall's three sides in mm, off the mesh manifest: the body's own box (every flow engine records
    the wall it meshed round), else - where the mesh IS the part (an internal flow's passage, an FEA or shell part) -
    the mesh's own bounds; an external mesh with no body box (its bounds are the far field) is measured on its own
    wall patches (wall_patch_box_mm). None when nothing can be read."""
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
    try:
        return wall_patch_box_mm(workspace, manifest)
    except Exception:  # noqa: BLE001 - unmeasured, never a refusal
        logger.warning("true size (%s): the wall patches could not be measured", RULE, exc_info=True)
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


def _unit_that_fits(v: SizeVerdict, state: Mapping | None) -> str:
    """The unit the file would have to be read in for the mesh to come out at the confirmed size ("" when none the
    platform names): the run's unit, divided by the factor the mesh is off by."""
    interp = (((state or {}).get("geometry") or {}).get("interpretation") or {})
    try:
        want = float(interp.get("scale_to_metres")) / float(v.factor)
    except (TypeError, ValueError, ZeroDivisionError):
        return ""
    from meshpipeline.contracts.geometry_units import SCALE_TO_METRES
    from meshpipeline.contracts.unit_plausibility import UNIT_WORDS
    for unit, scale in SCALE_TO_METRES.items():
        if abs(scale / want - 1.0) <= 1e-6:
            return UNIT_WORDS.get(unit, unit.value)
    return ""


def reason(v: SizeVerdict, state: Mapping | None = None) -> str:
    """The stop's words: both sizes, and the way on - the unit that fits (say it and run it again), else check the
    size on the part check and run it again. Never a dead end."""
    said = (f"Your part was confirmed at {mm_words(v.confirmed_mm)}, but the mesh wall came out "
            f"{mm_words(v.measured_mm)}")
    if v.status == "unit_factor" and v.factor:
        k = v.factor if v.factor >= 1 else 1.0 / v.factor
        said += f", {k:.4g} times {'larger' if v.factor >= 1 else 'smaller'} - a unit mix-up, so I did not deliver it."
        fits = _unit_that_fits(v, state)
        if fits:
            return said + (f" Read in {fits}, the file is your part's size: say \"the file is in {fits}\" and run it "
                           "again, and it is built at that size.")
        return said + " Check the unit beside the size on the part check, then run it again."
    return (said + ", so it is not your part and I did not deliver it. Check the size on the part check (it is the "
            "size that gets meshed), then run it again.")


def check(state: Mapping, workspace, manifest: Mapping | None) -> SizeVerdict:
    """UNIT-7: judge the delivered wall against the confirmed size, and write the record the result says it from.
    Never raises: a size that cannot be read is 'unmeasured' (logged), never a refusal."""
    from meshpipeline.application.true_size import confirmed_size_mm
    st = state or {}
    topo = str(st.get("flow_topology") or "")
    try:
        confirmed = confirmed_size_mm(str(st.get("session_id") or ""), str(st.get("request_txt") or ""))
        v = judge(confirmed, wall_size_mm(manifest, topo, workspace), inside=topo == "internal")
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
                                                        **({"reason": reason(v, st)} if v.wrong else {})}))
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


__all__ = ["FILE", "WALL_ROLES", "check", "reason", "said", "wall_patch_box_mm", "wall_size_mm"]
