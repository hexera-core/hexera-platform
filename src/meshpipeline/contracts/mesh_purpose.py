# Responsibility: THE ONE ANSWER TO "IS THIS AN FEA MESH?", read from the mesh's own quality record.
# Boundaries: pure; reads a quality mapping, imports nothing above contracts/.
# Collaborates with: engines/verdict_limits.py (gating rows, FEA rows), engines/gmsh/gmsh_runner.py (the delivery bar),
# pipeline/executor.py (the live quality line), engines/manifest.py, engines/gmsh/gates.py, engines/resolution_policy.py.
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

#: NODE-4 (clean-out, 18 Dec 2026): every rule keys off what the mesh is FOR, never off which route built it. Before
#: this, the same question was asked by route marker - `quality.fea.plan` (the plan route), `fea.made_by == "engineer"`
#: (the engineer route) - in three files, each patched on its own; an engineer FEA mesh missed the plan-keyed skip in
#: verdict_limits and a valid 664,428-element mesh was refused for 24 elements under the shape limit (job 0402ab09).
RULE = "NODE-4"


def is_fea_mesh(quality: Any) -> bool:
    """True for a mesh made for structural analysis (solid or shell), whichever route built it.

    Every FEA producer says so in its quality record: `quality_bar == "fea"` (the gmsh solid route, the FEA plan's
    adapter, the engineer, the local rework, a delivered shell) or an `fea` block. A flow mesh says
    `quality_bar == "cfd"` and is never FEA, whatever else it carries."""
    if not isinstance(quality, Mapping):
        return False
    bar = str(quality.get("quality_bar") or "")
    if bar == "cfd":
        return False
    if bar == "fea":
        return True
    fea = quality.get("fea")
    return isinstance(fea, Mapping) and bool(fea)
