# Responsibility: The blocking gates a body-fitted mesh must pass before review.
# Boundaries: the route delivers an OpenFOAM polyMesh measured exactly as cfMesh's is, so its gate set is the external flow-engine one (engines/bodyfit/flow_gates.py, the engine-local copy, with the shared CAD-fidelity gate last), judging the route's own declared criteria.
from __future__ import annotations

from meshpipeline.engines.bodyfit.flow_gates import FLOW_GATES
from meshpipeline.engines.gates import GateSpec

BODYFIT_GATES: tuple[GateSpec, ...] = FLOW_GATES
