# Responsibility: State once the worst face non-orthogonality a flow mesh is held to.
# Boundaries: a constant only - it imports nothing, so every layer (engines, contracts, render) can read it.
"""ONE NON-ORTHOGONALITY BAR (VER-2: "one bar for every engine").

70 degrees is OpenFOAM checkMesh's own threshold: past it checkMesh reports "severe non-orthogonal faces", and the
gradient and laplacian terms need non-orthogonal correctors. The verdict's row (engines/verdict_limits), the advisory
the reviewer reads (engines/openfoam_criteria), the engine choice's record (engines/fitness), the run's live quality
line (contracts/narration) and the heatmap's red (render/volume_quality, and the viewers through openfoam_criteria)
all read this one number. They were 70 in three places and 65 in two, so one run said "Quality looks good ... 66"
beside "limit 65 / Past a limit" (dev-areen, 3 Dec).

A user's own tighter limit (CFDREQ-5) still wins where they typed one. The meshers' own build setting
(meshQualityControls maxNonOrtho 65) is a margin the build keeps under this bar, not a second bar.
"""
from __future__ import annotations

NON_ORTHO_LIMIT = 70.0

__all__ = ["NON_ORTHO_LIMIT"]
