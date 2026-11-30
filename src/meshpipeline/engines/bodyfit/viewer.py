# Responsibility: Turn the body-fitted polyMesh boundary into a viewer payload, or nothing when no mesh was written.
# Boundaries: it locates the case directory; the surface reader and the viewer packer do the work.
# ENGINE-LOCAL copy of engines/netgen/viewer.py (each OpenFOAM-family bundle owns its stack; divergence allowed).
# The body-fitted route hands over a finished polyMesh (gmshToFoam), so the delivery, quality and solvability
# machinery is the OpenFOAM family's; comments that tell another engine's history are kept as they were.

# duplication: each OpenFOAM-family bundle owns its stack; divergence allowed).
from __future__ import annotations

from pathlib import Path


def polymesh_viewer(workspace, *, roles: dict, units: str,
                    skip_names: tuple[str, ...] = ()) -> dict | None:
    pm = Path(workspace) / "constant" / "polyMesh"
    if not (pm / "boundary").exists():
        return None
    from meshpipeline.engines.bodyfit.polymesh_surface import boundary_surface
    from meshpipeline.render.viewer_pack import polymesh_response
    raw, cell_stats = boundary_surface(pm, skip_names=skip_names)
    resp = polymesh_response(raw, cell_stats, roles, units)
    if resp:
        # The heatmap the viewer colours the boundary with. The bar it paints red is THIS
        # engine's own non-orthogonality criterion, so the picture and the gate agree.
        from meshpipeline.engines.openfoam_criteria import MAX_NON_ORTHO
        from meshpipeline.render.face_quality import attach_quality_fields
        _bar = MAX_NON_ORTHO.threshold
        if isinstance(_bar, (int, float)):        # no numeric bar, no line to paint
            attach_quality_fields(resp, pm, non_ortho_limit=float(_bar))
    return resp
