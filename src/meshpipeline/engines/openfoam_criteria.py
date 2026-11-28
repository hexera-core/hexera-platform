# Responsibility: Hold the mesh-quality facts that belong to OpenFOAM rather than to any one mesher.
# Boundaries: shared constants only - the two OpenFOAM-family engines read them so a solver limit is stated once.
from __future__ import annotations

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

MAX_NON_ORTHO = Criterion(
    key="max_non_ortho", label="Max face non-orthogonality within solver tolerance",
    op="<=", threshold=65.0, gating=False,
    rationale=(
        "65° is the standard meshQualityControls bar (maxNonOrtho 65): above it, "
        "gradient/laplacian discretisation degrades and needs non-orthogonal "
        "correctors. Advisory - the FV solvability gate is the hard check."),
    evidence_url=OF_SNAPPY_GUIDE,
)

#: THE TWO BARS THAT SIT BESIDE maxNonOrtho IN THE SAME DICTIONARY, and which no engine here
#: had ever stated although checkMesh prints both minima on every run it makes. A conditioning
#: bar is the whole reason these three keys live together in `meshQualityControls`: non-
#: orthogonality is the angle between the face normal and the line joining the two cell centres,
#: the interpolation weight is where the face sits ALONG that line, and the volume ratio is how
#: unequal the two cells either side of it are. All three degrade the same gradient
#: reconstruction and a mesh judged on one of them is judged on a third of the question.
#:
#: BOTH ADVISORY, exactly like maxNonOrtho above and for the same reason: a solver runs on a mesh
#: that misses them, with first-order accuracy locally rather than a refusal. The hard bar is
#: FATAL_TOPOLOGY, which is what a solver cannot integrate over at all.
#:
#: STATED AS THE MINIMUM AND NOT AS A COUNT, deliberately. checkMesh also prints "N faces with
#: small interpolation weight (< 0.05)", and that count says how MANY faces are under its own
#: flag and nothing about how far any of them is: a mesh one part in a thousand under the line
#: and a mesh with a folded cell in it publish the same count. The minimum is the number a bar
#: can be drawn on, and the count is published beside it as the extent.
MIN_FACE_WEIGHT = Criterion(
    key="face_weight_min", label="Face interpolation weight within solver tolerance",
    op=">=", threshold=0.02, gating=False,
    rationale=(
        "0.02 is the standard meshQualityControls bar (minFaceWeight 0.02). The weight is "
        "where a face sits along the line joining the two cell centres it separates - 0.5 is "
        "halfway, and the further it slides toward one cell the more the linear interpolation "
        "of a value onto that face is really the near cell's value, which drops the scheme to "
        "first order there. checkMesh flags faces under 0.05 and prints the minimum; this is "
        "the minimum, against OpenFOAM's own floor. Advisory - the FV solvability gate is the "
        "hard check."),
    evidence_url=OF_SNAPPY_GUIDE,
)

MIN_VOL_RATIO = Criterion(
    key="face_vol_ratio_min", label="Neighbouring cell volume ratio within solver tolerance",
    op=">=", threshold=0.01, gating=False,
    rationale=(
        "0.01 is the standard meshQualityControls bar (minVolRatio 0.01): the smaller of the "
        "two cells either side of a face, over the larger. A face between cells 100x unequal in "
        "volume puts a large cell's single value against a small cell's, and the flux across it "
        "is reconstructed from two very differently resolved fields. On a graded octree mesh it "
        "is the refinement transitions and the first layer cell against its background neighbour "
        "that reach this. Advisory."),
    evidence_url=OF_SNAPPY_GUIDE,
)

__all__ = ["FATAL_TOPOLOGY", "MAX_NON_ORTHO", "MIN_FACE_WEIGHT", "MIN_VOL_RATIO",
           "OF_MESH_VALIDITY", "OF_SNAPPY_GUIDE"]
