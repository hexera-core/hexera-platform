# Responsibility: Let simplified geometry become the geometry a run meshes - but only once it has
#                 provably staged for the chosen engine, and never without recording what it replaced.
# Owns: the simplification lineage record and the refusal.
# Boundaries: it promotes bytes cad/simplify/simplify.py wrote and the simulation check accepted. It
#             simplifies nothing, uploads nothing, and decides no job's status. The twin of
#             pipeline/repair_promote.py, whose staging proof, interpretation carry-over and
#             PromotionRefused it reuses rather than copies.
# Collaborates with: pipeline/repair_promote.py (the proof), contracts/geometry_source.py (the handles).
from __future__ import annotations

import logging

from meshpipeline.pipeline.repair_promote import PromotionRefused, derived_interpretation, stages_for

logger = logging.getLogger(__name__)

__all__ = ["PromotionRefused", "ProofOutOfTime", "derived_interpretation", "promote", "stages_for"]

#: how the staging ladder says its last rung ran out of time (engines/gmsh/gmsh_runner: "it ran past N s")
_OUT_OF_TIME = "ran past"


class ProofOutOfTime(PromotionRefused):
    """The staging proof never finished asking: a rung of its ladder ran out of the time it was given (the last, or an
    earlier one whose way a later crash did not settle - gmsh's `full` is not `occ`'s path). Our clock decided, not the
    part - recorded as not proved (inconclusive), never as the simplified part refused."""


def promote(state, *, simplified, engine: str = "", attempt: int = 0,
            features: tuple[str, ...] = (), estimated_change: float | None = None,
            budget_s: float | None = None) -> dict:
    """Make `simplified` the run's geometry, or refuse. Returns the state update.

    ONE GEOMETRY, as repair_promote.promote: `geometry` is replaced, and what it REPLACED is recorded
    beside it as `simplify_lineage`. When the run had already been repaired, the geometry replaced
    here is the repaired part, `repair_lineage` is left exactly as it was, and the run carries both:
    upload -> repaired -> simplified, each step with the identity of what it replaced.

    Refused, the run staying on the geometry it had, on the cases repair promotion refuses: no
    geometry, nothing offered, byte-identical bytes, a different unit, or a file that will not stage.

    `budget_s`: what is left of the attempt's clock for the staging proof (the caller waits no longer), divided across
    the staging ladder by `stages_for`; the whole CAD_SIMPLIFY_TIMEOUT_S when not given.
    """
    import meshpipeline.settings.cad_simplify as scfg
    from meshpipeline.pipeline.geometry_state import materialized as _materialized

    original = _materialized(state)
    if original is None:
        raise PromotionRefused(
            "this run carries no geometry, so there is nothing for a simplification to replace")
    if simplified is None:
        raise PromotionRefused("no simplified geometry was offered")

    # THE SAME BYTES ARE NOT A SIMPLIFICATION: a lineage step that removed nothing.
    if simplified.ref.sha256 == original.ref.sha256:
        raise PromotionRefused(
            "the simplified geometry is byte-identical to the original - nothing was removed")

    # THE UNIT MAY NOT MOVE. Defeaturing fills holes; it never decides a millimetre part was metres. This compares the
    # INTERPRETATIONS: the attempt derives the simplified one from the original's (simplify_attempt._derived_source), so
    # it guards a caller that hands in another. The BYTES keep the unit by construction - the simplified STEP is written
    # in the unit its source was read in (cad/simplify simplify_step_file: _write_step(unit=parser_applied_unit(src))),
    # never read back here: that would read the whole file again on every promotion
    if (simplified.interpretation.unit != original.interpretation.unit
            or float(simplified.interpretation.scale_to_metres)
            != float(original.interpretation.scale_to_metres)):
        raise PromotionRefused(
            f"the simplified geometry claims {simplified.interpretation.unit!r} where the approved "
            f"unit is {original.interpretation.unit!r}; simplification does not reinterpret scale")

    # EACH RUNG ITS SHARE of what is left of the attempt's clock, with no floor (repair_promote.stages_for: 0.9 x the
    # budget over the rungs): the repair's 60 s floor would spend the ~90 s reserve on two rungs and never reach the
    # third, and any floor past the share outlives the wait - the abandoned proof then staging on beside the builder's
    # own meshing. A rung that runs out of its share is `not_proved` (ProofOutOfTime)
    budget = float(scfg.CAD_SIMPLIFY_TIMEOUT_S if budget_s is None else budget_s)
    if budget <= 0:
        # NO TIME AT ALL: stages_for caps its rungs only for a positive budget - never a proof staged without a bound
        raise ProofOutOfTime("no time was given for the staging proof")
    staged, why = stages_for(simplified, engine=engine, budget_s=budget, min_attempt_s=0.0, say_clock=True)
    if not staged and _OUT_OF_TIME in why:
        raise ProofOutOfTime(f"the staging proof ran out of time: {why}")
    if not staged:
        raise PromotionRefused(
            f"the simplified geometry does not stage for {engine or 'the chosen engine'}: {why}")

    logger.info("simplify_promote: simplified geometry promoted for engine=%s "
                "(original sha256=%s -> simplified sha256=%s) - job_id=%s",
                engine, original.ref.sha256[:12], simplified.ref.sha256[:12],
                state.get("job_id", "unknown"))

    return {
        "geometry": simplified.to_state(),
        # WHAT THIS RUN IS NO LONGER MESHING, which features left it, and the error the
        # simulation check estimated they spend. Never touches `repair_lineage`.
        "simplify_lineage": {
            "original": original.ref.identity(),
            "simplified": simplified.ref.identity(),
            "interpretation_id": original.interpretation.interpretation_id,
            "engine_staged_for": engine,
            "attempt": int(attempt),
            "features": list(features),
            "estimated_change": None if estimated_change is None else float(estimated_change),
            # THE GEOMETRY IT REPLACED, materialised: after a repair that is the repaired file, which
            # is still delivered as the repaired CAD (application/pipeline_run.py) - `geometry`
            # now names the simplified bytes and must not be delivered under that name.
            "replaced_geometry": original.to_state(),
            # ...and THE SIMPLIFIED GEOMETRY itself, so its delivery (`simplified_cad`) names these
            # bytes whatever a later step does to `geometry`
            "simplified_geometry": simplified.to_state(),
        },
    }


def repair_followed_simplification(state) -> bool:
    """Whether a repair was promoted AFTER the simplification (a mesher handback repaired the simplified part): its
    lineage's original is then the simplified file. A repair before it is what the simplification replaced."""
    simp, rep = state.get("simplify_lineage") or {}, state.get("repair_lineage") or {}
    return bool(simp) and bool(rep) and rep.get("original") == simp.get("simplified")


def repair_in_use(state) -> bool:
    """Whether a promoted repair (before the simplification, or a handback's after it) is what the run meshes: its
    `repaired` file is the run's geometry - not after a resume fetched the upload again. With no geometry or identity to
    compare, the lineage decides."""
    rep = (state or {}).get("repair_lineage") or {}
    if not rep:
        return False
    repaired = rep.get("repaired")
    if not repaired or not (state or {}).get("geometry"):
        return True
    meshed = _meshed_identity(state)
    if meshed is None:
        return True
    if meshed == repaired:
        return True
    # the simplified part a repair came before is the repaired part simplified: the repair is still what it was made of -
    # only when the simplification replaced the REPAIRED file (a resume between the two simplified the upload instead)
    simp = (state or {}).get("simplify_lineage") or {}
    return (simplified_cad_is_meshed(state) and not repair_followed_simplification(state)
            and simp.get("original") == repaired)


def handback_repair_in_use(state) -> bool:
    """Whether a handback's repair of the simplified part (repair_followed_simplification) is still the geometry being
    meshed: not after a resume fetched the upload again (application/fenced_checkpointer), whose lineages still say the
    repair happened. With no geometry or identity to compare, the lineage decides."""
    if not repair_followed_simplification(state):
        return False
    repaired = (state.get("repair_lineage") or {}).get("repaired")
    if not repaired or not state.get("geometry"):
        return True
    return _meshed_identity(state) == repaired


def _meshed_identity(state) -> dict | None:
    """The run's geometry's identity, or None when it cannot be read."""
    from meshpipeline.contracts.geometry_source import MaterializedGeometry
    try:
        meshed = MaterializedGeometry.from_state(state.get("geometry"))
    except Exception:  # noqa: BLE001 - a geometry that cannot be read is not shown to be any one file
        return None
    return None if meshed is None else meshed.ref.identity()


def simplified_part_in_use(state) -> bool:
    """Whether the run's geometry is still the simplified part (or a handback's repair of it), so what reads the
    lineage - the reviewer's note, the AI-fea-10 carry, the plan's words - is about the part being meshed. False with
    no promoted simplification, and when a resume fetched the upload again (application/fenced_checkpointer: the
    simplified file stayed on the worker that made it). With no geometry or identity to compare, the lineage decides."""
    simp = (state or {}).get("simplify_lineage") or {}
    if not simp:
        return False
    if not simp.get("simplified") or not (state or {}).get("geometry") or _meshed_identity(state) is None:
        return True                     # nothing to compare (no geometry, or one that cannot be read): the lineage decides
    return simplified_cad_is_meshed(state) or handback_repair_in_use(state)


def revert_wanted(state) -> tuple[bool, str]:
    """Whether a run about to end on a failed attempt should have ONE more on the geometry the simplification replaced
    (pipeline/simplify_revert.py): the simplified part (or a handback's repair of it) is what it meshes, the replaced
    geometry is recorded, it has not reverted before, and it is not a dispute's rebuild. (ok, why not)."""
    simp = (state or {}).get("simplify_lineage") or {}
    if not simp.get("simplified"):
        return False, "no simplification was promoted"
    if simp.get("reverted"):
        return False, "the run already went back to the geometry the simplification replaced"
    if not simp.get("replaced_geometry"):
        return False, "the replaced geometry is not recorded"
    if (state or {}).get("user_dispute"):
        return False, "a dispute's rebuild"
    if not simplified_part_in_use(state):
        return False, "the run is not meshing the simplified part"
    return True, ""


def simplify_reverted(state) -> bool:
    """Whether the run went back to the geometry the simplification replaced after the simplified part failed."""
    return bool(((state or {}).get("simplify_lineage") or {}).get("reverted", {}).get("done"))


def repaired_cad_state(state) -> dict | None:
    """The geometry to hand back as the REPAIRED CAD (application/pipeline_run.py), as state: the file a simplification
    replaced when the repair came first (`geometry` names the simplified bytes then), else the run's geometry - the
    repaired part, including a simplified one a handback repaired, which is what was meshed."""
    simp = state.get("simplify_lineage") or {}
    if simp and not repair_followed_simplification(state) and simplified_part_in_use(state):
        return simp.get("replaced_geometry")
    # ...and the run's own geometry otherwise - including after a resume, which fetched the upload again (the replaced
    # file stayed on the worker that simplified), whatever a later repair then made of it
    return state.get("geometry")


def native_copy_path(state) -> str:
    """The repaired CAD in the customer's own format (pipeline/repair_attempt `native_copy`), handed back beside
    `repaired_cad_state` when the upload was not a STEP; "" when there is none, and after a handback repaired the
    simplified part - the copy is of the repair before the simplification, and would hand back what it removed."""
    if repair_followed_simplification(state) or (state.get("simplify_lineage") and not simplified_part_in_use(state)):
        return ""
    return str(((state.get("repair_attempt") or {}).get("native_copy") or {}).get("path") or "")


def _inherited_record(state) -> dict:
    """A dispute run that delivered the disputed mesh again (no rebuild: `retry_count` 0, the graph's own test) delivered
    a mesh another job simplified: its record names what that job removed, so a dispute OF this run is told it too
    (application/job_service.parent_simplify_lineage). `inherited_from`, never `meshed`: this run promoted nothing, and
    the delivery manifest's own claims are about this run's geometry. {} for any other run."""
    dispute = state.get("user_dispute") if isinstance(state.get("user_dispute"), dict) else {}
    parent = dispute.get("parent_simplify_lineage") if dispute else None
    if not isinstance(parent, dict) or not parent or int(state.get("retry_count", 0) or 0) != 0:
        return {}
    feats = parent.get("features")       # a malformed record (no list) names none
    return {"features": [str(f) for f in feats] if isinstance(feats, (list, tuple)) else [],
            "estimated_change": parent.get("estimated_change"),
            **{k: dict(parent[k]) for k in ("original", "simplified", "upload")
               if isinstance(parent.get(k), dict) and parent[k]},
            # the job that simplified it, through any number of disputes that delivered the same mesh again
            "inherited_from": str(parent.get("inherited_from") or dispute.get("of_job_id") or "")}


def simplify_lineage_record(state, *, delivered: bool = True) -> dict:
    """What the terminal record keeps of a promoted simplification (application/final_result `simplify_lineage`):
    which geometry it replaced, the simplified bytes, what left and its estimated change, and whether the mesh was
    built from the simplified bytes (`meshed`: not after a handback repaired them; `repaired_after` says that). Identities only - never a local
    path, which means nothing once the run is gone. {} on a run that promoted none. `delivered`: whether the run
    ended delivering its mesh - a dispute run that did not (it failed before any rebuild) delivered no mesh of its
    parent's either, so it inherits no record."""
    simp = state.get("simplify_lineage") or {}
    if not simp.get("simplified"):
        return _inherited_record(state) if delivered else {}
    rep = state.get("repair_lineage") or {}
    return {"original": dict(simp.get("original") or {}), "simplified": dict(simp.get("simplified") or {}),
            # THE CUSTOMER'S UPLOAD, which `original` is not after a repair came first (it is the repaired part then):
            # a repair's lineage names it (repair_promote `upload`), else the geometry the simplification replaced is it.
            # A dispute that delivers this mesh again names it as its manifest's source (delivery_manifest)
            # (a handback's repair lineage, `original` the simplified part, gives only its `upload`)
            "upload": dict(rep.get("upload")
                           or (rep.get("original") if not repair_followed_simplification(state) else None)
                           or simp.get("original") or {}),
            "engine_staged_for": str(simp.get("engine_staged_for") or ""),
            "features": list(simp.get("features") or []), "estimated_change": simp.get("estimated_change"),
            "meshed": simplified_cad_is_meshed(state),
            # a handback repaired the simplified part: the mesh is still built from simplified geometry, handed back
            # as the repaired CAD - not after a resume fetched the upload again (meshed, it has every feature)
            "repaired_after": handback_repair_in_use(state),
            # the simplified part failed and the run went back to the geometry it replaced (pipeline/simplify_revert)
            "reverted": simplify_reverted(state)}


def simplified_cad_is_meshed(state) -> bool:
    """Whether the simplified file is still the geometry the mesh is built from, so it may be handed back as "the part
    the mesh was built from": not when a later step (a handback repair) replaced it."""
    simp = state.get("simplify_lineage") or {}
    if not simp.get("simplified_geometry") or repair_followed_simplification(state):
        return False
    meshed = _meshed_identity(state)
    return meshed is not None and meshed == simp.get("simplified")
