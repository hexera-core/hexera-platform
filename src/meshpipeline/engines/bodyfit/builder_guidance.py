# Responsibility: Brief a body-fitted attempt - the staged geometry, who plans it and who names the patches.
# Boundaries: briefing prose; the deterministic driver, not this text, decides what runs.
from __future__ import annotations

from meshpipeline.engines.base import Briefing

BRIEFING = Briefing(
    geometry_line=("The CAD body has been staged beside the case (bodyfit_input.*, with its metre factor in "
                   "bodyfit_cad.json), and its surface as input.stl in metres."),
    workflow=("The body-fitted route is driven by its deterministic plan (engines/bodyfit/plan.py): wall cells "
              "from the body's size, thin parts and curves, the far-field box every external engine builds, the "
              "prism layers the request and the flow conditions ask for, then route A and, when its mesh misses a "
              "check, route B. No model authors this case."),
    contract_title="Patch contract (user-confirmed) - the mesh will expose these",
    contract_guidance=("The body is the wall patch under its approved name and the box is the far field (or an "
                       "inlet, an outlet and the far field when those were approved). You do not name patches "
                       "yourself."),
    domain_default="external CFD",
)
