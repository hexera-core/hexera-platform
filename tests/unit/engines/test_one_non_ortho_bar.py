# Responsibility: Verify one non-orthogonality bar is told everywhere (VER-2): the verdict's row, the reviewer's
# advisory, the engine choice's record, the live quality line and the heatmap all read contracts/mesh_limits.
# Boundaries: constants only.
from __future__ import annotations

from meshpipeline.contracts import mesh_limits, narration
from meshpipeline.engines import fitness, openfoam_criteria, verdict_limits
from meshpipeline.render import volume_quality


def test_every_reader_holds_the_mesh_to_the_one_non_orthogonality_limit():
    # dev-areen, 3 Dec: the message said "limit at most 70", the result panel "65.9° limit 65° / Past a limit" beside
    # "Quality looks good ... 66°"
    bar = mesh_limits.NON_ORTHO_LIMIT
    assert bar == 70.0, "OpenFOAM checkMesh's own severe non-orthogonality threshold"
    assert verdict_limits.NON_ORTHO_LIMIT == bar
    assert openfoam_criteria.MAX_NON_ORTHO.threshold == bar
    assert fitness.NON_ORTHO_LIMIT == bar
    assert narration.NON_ORTHO_LIMIT == bar
    assert volume_quality.NON_ORTHO_LIMIT == bar
    assert "65" not in openfoam_criteria.MAX_NON_ORTHO.rationale


def test_the_live_line_calls_a_face_inside_the_bar_no_steep_cell():
    line = narration.quality_line({"max_non_ortho": 66.0}, past_limits=[])
    assert line and "steep" not in line
