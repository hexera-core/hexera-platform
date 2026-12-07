# Responsibility: Declare the evidence a body-fitted review needs: the artifacts that must render and the targets to walk.
# Boundaries: requirements only - the spec publishes them and the review renderer enforces them.
from __future__ import annotations

from meshpipeline.contracts.review_evidence import (
    ArtifactFormat,
    InspectionTarget,
    RenderArtifactRequirement,
    TargetKind,
)

_RENDER_ARTIFACTS = (
    RenderArtifactRequirement(
        artifact_key="mesh_paths.surface",
        allowed_formats=(ArtifactFormat.GMSH_MSH,),
        purpose="each delivered region's boundary under its own name - the plate metal, the wetted "
                "channel wall, and the die if the part has one",
        required=True,
    ),
    RenderArtifactRequirement(
        artifact_key="mesh_paths.volume",
        allowed_formats=(ArtifactFormat.VTK_VTU, ArtifactFormat.VTK_VTP),
        purpose="the coolant region's cells. A body-fitted wall and a staircased one print the "
                "same patch areas and the same cell count; the two differ in whether the cells "
                "next to the wall were cut, and only a cut through the channel shows that",
        # OPTIONAL AS AN ARTIFACT, REQUIRED AS EVIDENCE - the same split cfmesh_conjugate makes,
        # and for the same measured reason: this engine's coolant is 48.7M cells of a 61.5M mesh
        # and `sandbox/backend._load_volume` reads the file whole into a 16 GiB worker. The cut is
        # taken where the mesh was built and the frames travel. `review_requires_the_interior`
        # (spec.py) is what keeps the region obligation standing when neither arrives.
        required=False,
    ),
)

_INSPECTION_TARGETS = (
    InspectionTarget(target_id="patch:*", kind=TargetKind.PATCH,
                     label="every renderable boundary patch",
                     purpose="the wetted wall has to be the channel wall the CAD draws, and the "
                             "ports have to be the openings the part actually has",
                     required=True),
    InspectionTarget(target_id="region:*", kind=TargetKind.REGION,
                     label="every declared internal inspection slice",
                     purpose="a cut across the channel is the one place a body-fitted wall and a "
                             "staircase look different; outside, they are identical",
                     required=True),
)
