# Responsibility: THE ONE LIMIT OF EACH FLOW-MESH QUALITY FIGURE THE USER SEES (VER-new2): the verdict's production row,
# the narrated quality line, the heatmap's red bar, the engines' advisory criteria, the report table and the candidate
# ranking all import these numbers, so no two places can tell the user different limits for the same figure.
# Boundaries: constants only; no imports. Every layer may read it (render/ imports no engine, so the numbers live here).
# Collaborates with: engines/verdict_limits.py (VER-2's rows), contracts/narration.py (the quality line),
# engines/openfoam_criteria.py (the engines' advisory row), render/face_quality.py and render/volume_quality.py (the
# heatmap), engines/fitness.py, engines/gmsh/face_quality.py.
from __future__ import annotations

#: the worst face non-orthogonality a flow mesh is held to (degrees): checkMesh's own bar - it counts faces past 70 as
#: "severely non-orthogonal" (https://doc.cfd.direct/openfoam/user-guide-v12/mesh-description). VER-2's row; before
#: VER-new2 the heatmap, the panel and the engines' advisory row read 65 (snappyHexMesh's maxNonOrtho default) and a
#: mesh at 65.9 read "Quality looks good ... passed every measured limit" beside "65.9, limit 65, past a limit"
NON_ORTHO_LIMIT = 70.0
#: past this a solver's non-orthogonal correction no longer holds the solution (degrees): the hard bar the gates,
#: the fallbacks and the rescue read
NON_ORTHO_SOLVER_CEILING = 85.0
#: the worst cell skewness a flow mesh is held to: checkMesh's "Max skewness" bar (it flags past 4)
SKEWNESS_LIMIT = 4.0
