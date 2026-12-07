# Responsibility: Render the views a reviewer needs to judge a body-fitted (snapped-wall) mesh.
# Boundaries: it renders artifacts the review session already resolved and confined.
# Collaborates with: sandbox/render_adapter.py and sandbox/review_session.py.
"""The same backend every engine renders through, opened on this route's own evidence.

WHAT IS DIFFERENT ABOUT THIS ENGINE'S REVIEW, and it is one thing: the property under review is
only visible on a CUT. Outside the channel a snapped mesh and a staircased one deliver identical
patch areas, identical cell counts and identical checkMesh numbers; the difference is whether the
cells against the wall were cut, and that is inside the mesh. So `volume_available` is not a
convenience here and the opening frame has to be a cut rather than the outside of a box.
"""
from __future__ import annotations

from collections.abc import Mapping

from meshpipeline.contracts.review_evidence import (
    RenderContext,
    ResolvedArtifact,
    ReviewRenderSession,
)
from meshpipeline.sandbox.render_adapter import (
    BackendRenderSession,
    build_backend,
    expand_patch_targets,
    expand_region_targets,
)


class BodyfitReviewRenderer:

    def required_artifacts(self):
        from meshpipeline.engines.bodyfit._shared import _RENDER_ARTIFACTS
        return _RENDER_ARTIFACTS

    def open(self, context: RenderContext,
             artifacts: Mapping[str, ResolvedArtifact]) -> ReviewRenderSession:
        backend, inputs, regions = build_backend(context, artifacts)

        from meshpipeline.engines.bodyfit._shared import _INSPECTION_TARGETS
        declared = {t.target_id: t for t in _INSPECTION_TARGETS}
        patch_rule = declared.get("patch:*")
        region_rule = declared.get("region:*")
        patch_targets = expand_patch_targets(
            backend.patch_names(),
            required=bool(patch_rule and patch_rule.required),
            purpose=(patch_rule.purpose if patch_rule else "inspect the patch directly"),
        )
        region_targets = expand_region_targets(
            regions,
            required=bool(region_rule and region_rule.required),
            purpose=(region_rule.purpose if region_rule else "reveal internal structure"),
            volume_available=inputs.has_volume,
            # THE INTERIOR OF THIS MESH DOES NOT FIT IN A WORKER either, and for the same measured
            # reason as the cut-cell route's: the plate's coolant is 48.7M cells of a 61.5M mesh
            # and `sandbox/backend._load_volume` reads the file whole into a worker capped at
            # 16 GiB. The cut is taken where the mesh was built and the frames travel.
            cuts=inputs.cuts,
        )
        return BackendRenderSession(
            backend, inputs=inputs, regions=regions,
            patch_targets=patch_targets, region_targets=region_targets,
            # THE WHOLE POINT OF THIS ROUTE IS INVISIBLE FROM OUTSIDE, so the opening frame says
            # so rather than showing a closed metal box and leaving the reviewer to ask for a cut.
            opening_purpose="a cut across the channels, where a snapped wall and a staircased one "
                            "differ - from outside, the two meshes are identical",
        )


RENDERER = BodyfitReviewRenderer()

__all__ = ["RENDERER", "BodyfitReviewRenderer"]
