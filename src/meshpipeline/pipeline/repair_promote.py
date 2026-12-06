# Responsibility: Let repaired geometry become the geometry a run meshes - but only once it has
#                 provably staged for the chosen engine, and never without recording what it replaced.
# Owns: the staging proof, the lineage record, and the refusal.
# Boundaries: it promotes bytes somebody else repaired and stored. It runs no repair, uploads
#             nothing, and decides no job's status.
# Collaborates with: cad/staging.py (the proof), contracts/geometry_source.py (the handles).
from __future__ import annotations

import logging
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)


class PromotionRefused(RuntimeError):
    """The repaired geometry may not become the run's geometry.

    The run continues on the ORIGINAL, which is the honest outcome: we have not made the file
    better in any way the mesher can use, so pretending otherwise would hide a failed repair
    behind a mesh attempt that was always going to fail the same way.
    """


def derived_interpretation(original, *, source_id: str):
    """The original's physical meaning, carried onto the repaired source.

    REPAIR MUST NEVER REINTERPRET SCALE. A conservative repair closes gaps; it does not decide
    that a part drawn in millimetres was metres all along. So the unit, its factor and the basis
    on which they were resolved are carried across unchanged, and only the source the
    interpretation belongs to differs - which it must, because MaterializedGeometry refuses an
    interpretation that names another upload.
    """
    from meshpipeline.contracts.geometry_source import GeometryInterpretationRef

    return GeometryInterpretationRef(
        interpretation_id=original.interpretation.interpretation_id,
        geometry_source_id=str(source_id),
        unit=original.interpretation.unit,
        scale_to_metres=original.interpretation.scale_to_metres,
        basis=original.interpretation.basis,
        evidence=original.interpretation.evidence,
    )


def _clock_stopped(exc: BaseException) -> bool:
    """Whether a rung's own clock, not the part, stopped the staging: gmsh's ladder says so (`clock_cut`), and
    another engine's staging child stopped by its timeout raises subprocess's TimeoutExpired (the exception or one it
    was raised from). Never a plain TimeoutError - a socket's or a store's is a failure, not the proof's clock."""
    import subprocess
    seen: BaseException | None = exc
    for _ in range(8):
        if seen is None:
            return False
        if getattr(seen, "clock_cut", False) or isinstance(seen, subprocess.TimeoutExpired):
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def stages_for(geometry, *, engine: str, budget_s: float | None = None,
               min_attempt_s: float = 60.0, say_clock: bool = False) -> tuple[bool, str]:
    """Whether `geometry` can be staged for `engine`. The one proof promotion rests on.

    Staged into a throwaway directory and thrown away: this asks a question, it does not prepare
    the run. The builder stages again for real, from the geometry this call decided on.

    THE PROOF RUNS INSIDE SOMEBODY ELSE'S CLOCK. The caller allows promotion `budget_s` in total,
    and a staging ladder that degrades across several attempts has to fit the whole ladder inside
    it: with a per-attempt bound larger than the budget, the caller's timeout fires during the
    FIRST attempt and the run never reaches the degraded attempt that would have staged. That is
    not a slow part being refused, it is a good repair being thrown away for want of arithmetic.
    So the budget is divided across the rungs and handed down - each rung given at least `min_attempt_s` (the
    repair's 60 s; a caller with less than three times that left passes less, or its ladder never reaches the last rung).
    `say_clock`: a ladder a rung of which its clock stopped says so in `why` ("ran past", gmsh_runner's
    StagingCrashed.clock_cut), for a caller that tells its clock from the part (simplify_promote) - the repair's `why`
    is as it was.
    """
    from meshpipeline.cad.staging import prepare_surface
    from meshpipeline.engines.gmsh.gmsh_runner import STAGE_MODES

    per_attempt = None
    if budget_s and budget_s > 0:
        # A margin, so the ladder finishes inside the budget rather than exactly on it.
        per_attempt = max(float(min_attempt_s), (float(budget_s) * 0.9) / max(1, len(STAGE_MODES)))

    with tempfile.TemporaryDirectory(prefix="repair-stage-") as td:
        try:
            prepare_surface(geometry, Path(td) / "input.stl", engine=engine,
                            stage_timeout_s=per_attempt)
        except Exception as exc:  # noqa: BLE001 - every failure here is "it did not stage"
            why = f"{type(exc).__name__}: {exc}"
            if say_clock and "ran past" not in why and _clock_stopped(exc):
                why += " (a way staged before it ran past its time)" if getattr(exc, "clock_cut", False) \
                    else " (it ran past its time)"
            return False, why
    return True, ""


def _upload_identity(state, original) -> dict:
    """The upload's identity: an earlier repair's (it knows it), else the geometry a simplification replaced, else
    the geometry this repair replaces."""
    before = state.get("repair_lineage") or {}
    known = before.get("upload") or before.get("original")
    if isinstance(known, dict) and known:
        return dict(known)
    simp = state.get("simplify_lineage") or {}
    if simp.get("original"):
        return dict(simp["original"])
    return original.ref.identity()


def promote(state, *, repaired, engine: str = "", attempt: int = 0) -> dict:
    """Make `repaired` the run's geometry, or refuse. Returns the state update.

    WHY THIS REPLACES `geometry` RATHER THAN ADDING A SECOND FIELD. Every consumer in the pipeline
    reads one handle through `geometry_state.materialized()` - the admission gate, the staging
    boundary, the builder, the executor. A parallel `effective_geometry` would mean each of those
    choosing which one it meant, and the first reader to choose wrong would mesh different bytes
    than the gate inspected. So there is one geometry, it is the approved one, and what it
    REPLACED is recorded beside it as lineage rather than as a second candidate.

    The original is not lost: `repair_lineage` keeps its identity - source id, digest, size - and
    the upload it names is immutable and still in the catalogue, so the customer's bytes remain
    retrievable and provable after the run has moved on.
    """
    import meshpipeline.settings.cad_repair as rcfg
    from meshpipeline.pipeline.geometry_state import materialized as _materialized

    original = _materialized(state)
    if original is None:
        raise PromotionRefused(
            "this run carries no geometry, so there is nothing for a repair to replace")
    if repaired is None:
        raise PromotionRefused("no repaired geometry was offered")

    # THE SAME BYTES ARE NOT A REPAIR. A repair that produced an identical digest changed nothing,
    # and promoting it would record a lineage step that did no work.
    if repaired.ref.sha256 == original.ref.sha256:
        raise PromotionRefused(
            "the repaired geometry is byte-identical to the original - nothing was repaired")

    # THE UNIT MAY NOT MOVE. Promotion carries the original's interpretation across, so a repaired
    # handle arriving with a different scale means somebody re-resolved the unit on the way - and
    # a part silently rescaled by a factor of a thousand is the worst failure this pipeline has.
    if (repaired.interpretation.unit != original.interpretation.unit
            or float(repaired.interpretation.scale_to_metres)
            != float(original.interpretation.scale_to_metres)):
        raise PromotionRefused(
            f"the repaired geometry claims {repaired.interpretation.unit!r} where the approved "
            f"unit is {original.interpretation.unit!r}; repair does not reinterpret scale")

    staged, why = stages_for(repaired, engine=engine,
                             budget_s=rcfg.CAD_REPAIR_TIMEOUT_S)
    if not staged:
        # It did not stage, so it is not an improvement the mesher can use. The run stays on the
        # original and an operator decides what to do with the repair.
        raise PromotionRefused(
            f"the repaired geometry does not stage for {engine or 'the chosen engine'}: {why}")

    logger.info("repair_promote: repaired geometry promoted for engine=%s "
                "(original sha256=%s -> repaired sha256=%s) - job_id=%s",
                engine, original.ref.sha256[:12], repaired.ref.sha256[:12],
                state.get("job_id", "unknown"))

    return {
        "geometry": repaired.to_state(),
        # WHAT THIS RUN IS NO LONGER MESHING, and the proof it was replaced deliberately. Read by
        # the final result so a delivered mesh can say which bytes it was built from, and by the
        # operator console so a reviewer can fetch the original and compare.
        "repair_lineage": {
            "original": original.ref.identity(),
            "repaired": repaired.ref.identity(),
            # THE CUSTOMER'S OWN UPLOAD, whatever this repair replaced: a handback that repairs a simplified (or an
            # already repaired) part replaces an intermediate the customer never saw, and the delivery must still
            # name the file they gave us (application/delivery_manifest `source_identity`)
            "upload": _upload_identity(state, original),
            "interpretation_id": original.interpretation.interpretation_id,
            "engine_staged_for": engine,
            "attempt": int(attempt),
        },
    }
