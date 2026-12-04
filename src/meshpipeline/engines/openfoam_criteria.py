# Responsibility: Hold the mesh-quality facts that belong to OpenFOAM rather than to any one mesher.
# Boundaries: shared constants only - the two OpenFOAM-family engines read them so a solver limit is stated once.
from __future__ import annotations

from meshpipeline.contracts.mesh_limits import NON_ORTHO_LIMIT as _NON_ORTHO_LIMIT
from meshpipeline.engines.review_types import Criterion

#: Verified citations, curated by hand.
OF_MESH_VALIDITY = "https://doc.cfd.direct/openfoam/user-guide-v12/mesh-description"
OF_SNAPPY_GUIDE = "https://doc.cfd.direct/openfoam/user-guide-v12/snappyhexmesh"

FATAL_TOPOLOGY = Criterion(
    key="fatal", label="No fatal topology defects", op="empty", threshold=None, gating=True,
    rationale=(
        "checkMesh's fatal classes - negative-volume cells, open cells, incorrectly "
        "oriented faces - violate the mesh validity constraints every OpenFOAM mesh "
        "must satisfy (cells geometrically and topologically closed, face area "
        "vectors pointing outward). No solver or scheme can integrate over them."),
    evidence_url=OF_MESH_VALIDITY,
)

#: ONE NON-ORTHOGONALITY BAR (VER-2 already says "one bar for every engine"): the advisory the reviewer reads and the viewer paints is VER-2's verdict
#: limit, never a second number. It was 65 here while the verdict held the mesh to 70, so one run said "limit at most
#: 70" in its message and "limit 65°" in its result panel, and the reviewer cited "the stated 65° advisory"
#: (dev-areen windsor, 3 Dec). The meshers' own meshQualityControls (maxNonOrtho 65) are a build setting that keeps
#: a margin under the bar, and stay as they are.
#: VER-2's limit is stated once, in contracts/mesh_limits (imported above as _NON_ORTHO_LIMIT)
MAX_NON_ORTHO = Criterion(
    key="max_non_ortho", label="Max face non-orthogonality within solver tolerance",
    op="<=", threshold=_NON_ORTHO_LIMIT, gating=False,
    rationale=(
        f"{_NON_ORTHO_LIMIT:.0f}° is the verdict's non-orthogonality limit (VER-2, checkMesh's severe "
        "non-orthogonality): above it, gradient/laplacian discretisation degrades and needs "
        "non-orthogonal correctors. Advisory - the FV solvability gate is the hard check."),
    evidence_url=OF_SNAPPY_GUIDE,
)

__all__ = ["FATAL_TOPOLOGY", "MAX_NON_ORTHO", "OF_MESH_VALIDITY", "OF_SNAPPY_GUIDE"]
