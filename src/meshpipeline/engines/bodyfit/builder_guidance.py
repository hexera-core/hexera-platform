# Responsibility: Brief the body-fitted builder - the staged part, the coolant cut out of it, and what the snap buys.
# Boundaries: briefing prose; the driver, not this text, decides what is built.
from __future__ import annotations

from meshpipeline.engines.base import Briefing

BRIEFING = Briefing(
    geometry_line=("The part is staged as its own CAD (geometry.step or the format it arrived in) "
                   "- mesh THAT. input.stl is a preview of the part's outside skin; the coolant is "
                   "not in it, because the coolant is the space inside the part and is cut out of "
                   "the CAD by the build."),
    workflow=("The build is deterministic: run_mesh measures the coolant, sizes an anisotropic "
              "background from the narrowest passage, writes one block per measured depth band, "
              "refines one axis at a time, snaps the channel walls onto the CAD surface with "
              "snappyHexMesh, tags the regions and splits, then MEASURES the delivered wall "
              "position and the cells across the channel -> submit_mesh."),
    contract_title="Region + patch contract - the regions, and the names you approved",
    contract_guidance=("The coolant region is called fluid and the metal solid; a die, where the "
                       "part has one, is chip. The interface between regions is written by the "
                       "split, never authored. The declared inlet and outlet name the openings "
                       "the coolant actually reaches; which ones those are is measured from the "
                       "passage, not chosen."),
    # NOT "body-fitted channel walls": the wall this route delivers is on the cell lattice
    # (0.0000% of the delivered plate's angled wall kept). See `spec.delivered_mesh`.
    domain_default="conjugate heat transfer with wall-resolved channels",
)

__all__ = ["BRIEFING"]
