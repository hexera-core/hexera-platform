# Responsibility: LOOSE-1 - a CAD file of solids AND surfaces that belong to no solid (a yacht's 28 fittings beside its
# hull, decks and superstructure as loose faces): measure what share of the model a solid mesh leaves out, make the
# check's own measures match what the solid route meshes, and say it - at the check, in the chat, and on the result,
# where leaving out more than a small share of the model is never a pass.
# Owns: the loose-surface fact on the FEA measurement, its plain words, the chat's fact, the run's left-out note and
#       the threshold above which a delivery is not passed (LEFT_OUT_SHARE).
# Boundaries: reads the shape and the labelled surface the check already holds; writes only into the measurement
#       record it is given; never changes the CAD, never meshes. Meshing the loose faces as shells beside the solids
#       is the shell lane's, not built here.
# Collaborates with: cad/fea_assembly.loose_face_indices (which faces), application/geometry_check._fea_measure_cad
#       (the caller), application/fea_check (the stage), agents/intake/reply_writer (the chat), application/pipeline_run
#       and application/final_result (the result), application/run_context (the chat after the run).
from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

RULE = "LOOSE-1"
#: where the fact sits on the FEA measurement record (cad/fea_measure FACT_KEY)
KEY = "loose_surface"
#: THE SHARE OF THE MODEL'S SURFACE AREA A DELIVERED SOLID MESH MAY LEAVE OUT AND STILL PASS. Above it the result is
#: "delivered with concerns", never "passed"; at or under it the left-out faces are a note beside the mesh. Measured
#: 11 Dec on 406 files (the IGES and assembly corpora, 246 of ABC and the messy CAD share): 6 held solids and faces in
#: no solid, every such face off the solids (0.6 to 250 mm away - real surface a solid mesh misses, never a copy of a
#: solid's face). The one stray case, 7 small faces beside 36 solids, was 1.9% of the area; the others 13.4%, 36%, 41%,
#: 43% and 73%; the yacht 98.8%. 8% sits between them, and is the product's own bar for CAD area a mesh misses
#: (engines/cad_fidelity CAD_MISSED_REBUILD: past it a mesh "is not the part")
LEFT_OUT_SHARE = 0.08
#: what the user can do, in plain words (the shell lane, which would mesh the surfaces beside the solids, is not built)
WAY_OUT = ("To mesh the whole model, close those surfaces into solids in your CAD, or send the surfaces as a file of "
           "their own: a file of surfaces only is meshed as a shell.")


def _pct(share: float) -> str:
    v = 100.0 * float(share)
    return f"{v:.1f}%" if v < 99.95 else "100%"


def measure(shape: Any, record: dict, surface: Any) -> dict | None:
    """LOOSE-1 at the check: for a shape with solids and faces in no solid, the fact (how many solids and faces, how
    many loose, their share of the surface area), written into `record` under KEY - and the record's own measures made
    the solid route's: the thinnest wall and the hot spots taken from the solids' faces only, the loose ones kept
    apart and counted. None (and the record untouched) for a shape with no solid or no loose face. Never raises."""
    try:
        from meshpipeline.cad.fea_assembly import loose_face_indices

        n_solids, loose = loose_face_indices(shape)
        if not n_solids or not loose:
            return None
        names = list(getattr(surface, "names", None) or [])
        tris = np.asarray(surface.tris)
        xyz = np.asarray(surface.xyz)
        label = np.asarray(surface.label)
        a = xyz[tris]
        area = 0.5 * np.linalg.norm(np.cross(a[:, 1] - a[:, 0], a[:, 2] - a[:, 0]), axis=1)
        per = np.bincount(label, weights=area, minlength=len(names))
        whole = float(per.sum())
        loose_idx = [k for k in loose if 0 <= k < len(per)]
        share = float(per[loose_idx].sum()) / whole if whole > 0 else 0.0
        loose_names = {names[k] for k in loose_idx if k < len(names)}
        fact: dict = {"rule": RULE, "solids": int(n_solids), "faces": int(len(names) or len(per)),
                      "loose_faces": int(len(loose)), "area_share": round(share, 4)}
        _solid_measures(record, loose_names, fact)
        record[KEY] = fact
        notes = record.setdefault("notes", [])
        if isinstance(notes, list):
            notes.append(words(fact))
        return fact
    except Exception as exc:  # noqa: BLE001 - the measurement stands as it was
        logger.warning("loose surface: not measured (%s: %s)", type(exc).__name__, str(exc)[:200])
        return None


def _solid_measures(record: dict, loose_names: set[str], fact: dict) -> None:
    """The record's thinnest wall and hot spots as the solid route meshes the part: from the solids' faces. What was
    on a loose face is kept apart (thickness.loose_surface, fact.hot_spots_left_out) - never shown as the part's."""
    thick = record.get("thickness")
    if isinstance(thick, dict) and thick.get("face") in loose_names:
        fact["thinnest_left_out"] = {"mm": thick.get("min_mm"), "face": thick.get("face")}
        best = None
        for name, row in (record.get("faces") or {}).items():
            if name in loose_names or not isinstance(row, Mapping):
                continue
            t = row.get("thickness_min_mm")
            if isinstance(t, (int, float)) and t > 0 and (best is None or t < best[0]):
                best = (float(t), name, row.get("centroid_mm"))
        for k in ("min_mm", "face", "at_mm"):
            thick.pop(k, None)
        if best is not None:
            thick.update(min_mm=best[0], face=best[1], **({"at_mm": best[2]} if best[2] is not None else {}))
    spots = record.get("hot_spots")
    if isinstance(spots, list):
        kept, out = [], []
        for h in spots:
            faces = [str(f) for f in (h or {}).get("faces") or []] if isinstance(h, Mapping) else []
            (out if faces and all(f in loose_names for f in faces) else kept).append(h)
        if out:
            record["hot_spots"] = kept
            counts = record.get("counts")
            if isinstance(counts, dict):
                record["counts_with_loose"] = dict(counts)
                for h in out:
                    t = str(h.get("type") or "")
                    if t in counts:
                        counts[t] = max(0, int(counts[t]) - 1)
                record["counts"] = {k: v for k, v in counts.items() if v}
            fact["hot_spots_left_out"] = len(out)


def of_facts(facts: Mapping | None) -> dict | None:
    """The fact as the check stored it, or None."""
    from meshpipeline.cad.fea_measure import FACT_KEY

    rec = (facts or {}).get(FACT_KEY) if isinstance(facts, Mapping) else None
    got = rec.get(KEY) if isinstance(rec, Mapping) else None
    return dict(got) if isinstance(got, Mapping) and got.get("loose_faces") else None


def words(fact: Mapping) -> str:
    """'20,437 of the 20,641 faces (98.8% of the model's surface area) belong to no solid: a solid mesh fills only the
    28 solids and leaves those surfaces out.'"""
    n, total, s = int(fact.get("loose_faces") or 0), int(fact.get("faces") or 0), int(fact.get("solids") or 0)
    share = float(fact.get("area_share") or 0.0)
    return (f"{n:,} of the {total:,} faces ({_pct(share)} of the model's surface area) belong to no solid: a solid "
            f"mesh fills only the {s:,} solid{'s' if s != 1 else ''} and leaves those surfaces out.")


def stage_warning(facts: Mapping | None) -> str:
    """The stage's line for a file with loose surfaces beside its solids: the words and, when it matters, the way
    out; '' for any other file."""
    fact = of_facts(facts)
    if not fact:
        return ""
    w = words(fact)
    return f"{w} {WAY_OUT}" if float(fact.get("area_share") or 0.0) > LEFT_OUT_SHARE else w


def chat_fact(facts: Mapping | None) -> dict | None:
    """LOOSE-1 for the chat's writers: the numbers and what they mean, from the check's own measure. None for a file
    with no loose face."""
    fact = of_facts(facts)
    if not fact:
        return None
    out = {"rule": RULE, "solids": fact.get("solids"), "faces": fact.get("faces"),
           "faces_in_no_solid": fact.get("loose_faces"), "share_of_surface_area": _pct(fact.get("area_share") or 0),
           "what_that_means": ("a solid mesh fills only the solids; the faces in no solid are loose surfaces a solid "
                               "mesh cannot fill, so they are left out of it - say so plainly and never promise to "
                               "mesh, refine or keep anything on them"),
           "way_out": WAY_OUT}
    if fact.get("thinnest_left_out"):
        out["thinnest_wall_on_a_loose_surface"] = fact["thinnest_left_out"]
    if fact.get("hot_spots_left_out"):
        out["hot_spots_on_loose_surfaces"] = fact["hot_spots_left_out"]
    return out


#: the result's caveat kind for a delivery that left loose surfaces out (pipeline/engine_fallback GATE_CONCERN reads
#: "a check did not pass"; this is told the same way, with its own gate name)
GATE = "loose_surface"


def left_out_caveat(fact: Mapping | None, *, delivered: bool) -> dict | None:
    """LOOSE-1 on the result: a delivered solid mesh of a file whose loose surfaces it left out. Above LEFT_OUT_SHARE
    it is a check that did not pass (never "passed", with notes or without); at or under it, a note beside the mesh.
    None when nothing was left out or nothing was delivered."""
    if not delivered or not isinstance(fact, Mapping) or not fact.get("loose_faces"):
        return None
    from meshpipeline.pipeline.engine_fallback import GATE_CONCERN

    share = float(fact.get("area_share") or 0.0)
    n = int(fact.get("loose_faces") or 0)
    said = (f"The mesh left out {_pct(share)} of the model's surface area: {n:,} face{'s' if n != 1 else ''} that "
            f"{'are' if n != 1 else 'is'} in no solid. Only the {int(fact.get('solids') or 0):,} solid"
            f"{'s' if int(fact.get('solids') or 0) != 1 else ''} were meshed.")
    if share > LEFT_OUT_SHARE:
        return {"kind": GATE_CONCERN, "gate": GATE, "rule": RULE, "area_share": round(share, 4),
                "loose_faces": n, "solids": fact.get("solids"), "words": f"{said} {WAY_OUT}"}
    return {"kind": "loose_surface_note", "rule": RULE, "area_share": round(share, 4), "loose_faces": n,
            "solids": fact.get("solids"), "words": said}


def for_run(session_id: str) -> dict | None:
    """The fact the session's part check stored, for the run that meshes it (pipeline_run's initial state). None when
    there is no check or no loose face. Never raises."""
    if not session_id:
        return None
    try:
        from meshpipeline.application.geometry_check import read_check

        return of_facts((read_check(str(session_id)) or {}).get("facts") or {})
    except Exception as exc:  # noqa: BLE001 - the run goes on without it
        logger.info("loose surface: the check was not read for the run (%s)", type(exc).__name__)
        return None


def size_words(fact: Mapping | None) -> str:
    """UNIT-7 beside LOOSE-1: why a solid mesh is smaller than the part when most of the model was left out - never
    "check it is the part you meant" then."""
    if not most_missing(fact):
        return ""
    return (f"It holds only the {int(fact.get('solids') or 0):,} solid{'s' if int(fact.get('solids') or 0) != 1 else ''}"
            f": {_pct(fact.get('area_share') or 0)} of the model's surface area is loose surfaces it left out.")


def most_missing(fact: Mapping | None) -> bool:
    """Whether the delivered solid mesh leaves out more of the model than it may (the size check reads this: a mesh
    smaller than the part is no "near" size then - most of the model is not in it)."""
    return isinstance(fact, Mapping) and float(fact.get("area_share") or 0.0) > LEFT_OUT_SHARE


__all__ = ["GATE", "KEY", "LEFT_OUT_SHARE", "RULE", "WAY_OUT", "chat_fact", "for_run", "left_out_caveat", "measure",
           "most_missing", "of_facts", "size_words", "stage_warning", "words"]


# ------------------------------------------------- LOOSE-3: the plan card and the chat say it on every route ----
#: LOOSE-3 (dev, 11 Dec, the yacht as external CFD, 20,437 of 20,641 faces in no solid): the plan card said "Input:
#: Solid body" and "Hex core can mesh this part for External CFD". A wrapped mesh is never silent: on a model that is
#: mostly loose surfaces (the check's LOOSE-2 count) the card's Input row says so, and for flow around it the Checked
#: line says how it will be meshed - the same words in the chat's facts.
RULE_CARD = "LOOSE-3"
#: the share of faces in no solid past which the model is "loose surfaces" (geometry_check.MOSTLY_LOOSE, the File row)
MOSTLY_LOOSE = 0.5
#: the check's LOOSE-2 count on its facts (geometry_check.LOOSE_FACES_KEY)
COUNT_KEY = "loose_faces"
HEX_CORE = "bodyfit"


def mostly_loose(facts: Mapping | None) -> dict | None:
    """The check's LOOSE-2 count ({"faces", "loose", "solids"}) when most of the model's faces are in no solid, else
    None. Pure."""
    got = (facts or {}).get(COUNT_KEY) if isinstance(facts, Mapping) else None
    if not isinstance(got, Mapping):
        return None
    try:
        faces, loose = int(got.get("faces") or 0), int(got.get("loose") or 0)
    except (TypeError, ValueError):
        return None
    if faces <= 0 or loose / faces <= MOSTLY_LOOSE:
        return None
    return {"faces": faces, "loose": loose, "solids": int(got.get("solids") or 0)}


def of_session(session_id: str) -> dict | None:
    """mostly_loose of the session's stored part check. Never raises."""
    try:
        from meshpipeline.application.geometry_check import read_check
        return mostly_loose((read_check(str(session_id)) or {}).get("facts")) if session_id else None
    except Exception as exc:  # noqa: BLE001 - the card as before
        logger.info("loose surface: the check's count was not read (%s)", type(exc).__name__)
        return None


def input_words(count: Mapping) -> str:
    """The card's Input row: 'Loose surfaces (20,437 of 20,641 faces are in no solid)'."""
    return f"Loose surfaces ({int(count['loose']):,} of {int(count['faces']):,} faces are in no solid)"


def wrap_on() -> bool:
    """Whether the run may wrap a flow model (settings.policy.CFD_WRAP_ENABLED: hex core's wrap and the CFD ladder's
    wrap rung read the same switch). Never raises."""
    try:
        import meshpipeline.settings.policy as polcfg
        return bool(polcfg.CFD_WRAP_ENABLED)
    except Exception:  # noqa: BLE001 - said as not wrapped
        return False


def meshed_words(engine: str, *, wrapping: bool | None = None) -> str:
    """How a model of loose surfaces is meshed for flow around it, in plain words, by the engine the plan names
    (engines/bodyfit: the CAD wall stops "not closed" and the wrap runs, engines/bodyfit/wrapped_run.wanted; the other
    flow engines mesh the surfaces as drawn, and the CFD ladder's last rung wraps them when that fails,
    pipeline/cfd_wrap). Pure but for the policy switch."""
    from meshpipeline.engines.registry import engine_label
    on = wrap_on() if wrapping is None else bool(wrapping)
    name = engine_label(str(engine or ""), start=True) if engine else "The mesher"
    if str(engine) == HEX_CORE:
        if on:
            return (f"{name} wraps the loose surfaces into one closed wall first, then meshes the flow around that "
                    "wall")
        return (f"{name} cannot mesh loose surfaces without wrapping them, and the wrap is off here: the standard "
                "mesher meshes the surfaces as drawn instead")
    if on:
        return (f"{name} meshes the flow around the loose surfaces as drawn; if gaps between them stop it, they are "
                "wrapped into one closed wall and meshed again, and you are told")
    return f"{name} meshes the flow around the loose surfaces as drawn; gaps between them can stop it"


def chat_count_fact(facts: Mapping | None) -> dict | None:
    """LOOSE-3 for the chat's writers: what the model is, and how it is meshed for flow around it with hex core or
    with another flow engine - the card's own words. None unless most of the model is loose surfaces."""
    count = mostly_loose(facts)
    if not count:
        return None
    return {"rule": RULE_CARD, "the_model_is": input_words(count),
            "how_it_is_meshed_for_flow_around_it": {"with hex core": meshed_words(HEX_CORE),
                                                    "with snappyHexMesh or cfMesh": meshed_words("snappy")},
            "say": "a wrapped mesh is never silent: say the surfaces are wrapped when the engine wraps them"}
