# Responsibility: Give a run that is about to end on a failure of the SIMPLIFIED part one more mesh, on the geometry the simplification replaced - so a simplification never costs a customer a run the part as uploaded would have meshed.
# Boundaries: no geometry work and no judging; it puts back the geometry the promotion recorded (pipeline/simplify_promote `replaced_geometry`) and clears the failed attempt's verdict, as the mesher's handback does for a repair. Which failures reach it is pipeline/graph.py's `_sound_or_end`.
# Collaborates with: pipeline/simplify_promote.py (the lineage it reads and marks), pipeline/graph.py (routes here, then on to geometry admission), pipeline/simplify_result.py (what the customer is told), pipeline/repair_handback.py (the same shape: one change, then one re-mesh through admission).
"""ONE MESH ON THE PART AS IT WAS BEFORE THE SIMPLIFICATION.

The promotion proves only that the simplified part STAGES (pipeline/simplify_promote: tessellation for the engine). A
part that stages can still fail later - in admission, in the volume mesh, in the solve - on a sliver or a small face
the removal left, where the part as uploaded would have meshed. Without this, nothing put the original back: the run
ended failed on a part the customer never uploaded.

So a run that is about to end on a failed attempt (no earlier sound mesh to deliver) while the simplified part is what
it meshes gets ONE more attempt on the geometry the simplification replaced - the upload, or the repaired part when a
repair came first. Latched by `simplify_lineage.reverted`, so a job reverts at most once and a failure of the original
ends the run as it always did. The simplified file is not delivered: the mesh is not built from it.
"""
from __future__ import annotations

import logging

from meshpipeline.contracts.pipeline_state import PipelineState
from meshpipeline.pipeline.simplify_promote import revert_wanted

logger = logging.getLogger(__name__)


async def node_simplify_revert(state: PipelineState) -> dict:
    """The geometry the simplification replaced, back as the run's geometry, and the failed attempt's verdict cleared:
    the run goes back through admission, which re-measures it, to one more build and mesh."""
    job_id = str(state.get("job_id", "unknown"))
    ok, why = revert_wanted(state)
    lineage = dict(state.get("simplify_lineage") or {})
    if not ok:
        # the route asked first: a state that changed under it ends the run as it would have - but latched, so it is
        # never asked again
        logger.info("node_simplify_revert: declined (%s) - job_id=%s", why, job_id)
        return {"simplify_lineage": {**lineage, "reverted": {"done": False, "why": why}}} if lineage else {}
    failed = {"gate": str(state.get("executor_failed_gate") or ""),
              "cause": str(state.get("executor_failure_cause") or ""),
              "unsuitable": str(state.get("geometry_unsuitable_reason") or ""),
              "attempt": int(state.get("retry_count", 0) or 0)}
    logger.warning("node_simplify_revert: the simplified part failed (%s) - one more mesh on the geometry the "
                   "simplification replaced - job_id=%s",
                   failed["gate"] or failed["cause"] or failed["unsuitable"] or "no mesh", job_id)
    return {"geometry": lineage["replaced_geometry"],
            "simplify_lineage": {**lineage, "reverted": {"done": True, **failed}},
            # the verdict was about bytes nobody is meshing any more (pipeline/repair_handback says why it is cleared)
            "executor_success": False,
            "executor_failed_gate": "",
            "executor_failure_cause": "",
            "executor_failure_facts": {},
            "geometry_unsuitable_reason": ""}
