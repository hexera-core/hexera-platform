# Responsibility: Declare what a body-fitted mesh is judged on - the machine-checkable bars and the qualitative axes a reviewer walks.
# Boundaries: declaration only. Every bar here cites the module that set it; none is invented here.
# Collaborates with: engines/review_types.py for the shape, engines/bodyfit/gates.py for the bars, engines/openfoam_criteria.py for the shared OpenFOAM ones.
"""What this route is judged on, and the bars it deliberately does NOT declare.

TWO SURFACES, and they are not the same question. `CRITERIA_ROWS` are numbers compared against
thresholds, and a GATING one that is missing from the quality report refuses the mesh
(`quality_criteria.gate_declared_criteria`), so only a figure this route always measures may be
gating. `REVIEW_AXES` are what a reviewer is asked to look at and why, each one grounded in a
typed requirement so a vision model is never asked to judge a property from a picture alone.

THE BARS THAT LIVE IN `gates.py` AND NOT HERE, because a `Criterion` cannot express them:

    the wall position bar is A FRACTION OF THE DELIVERED CELL (`gates.POSITION_MEAN_CELL_FRAC`,
    0.25 of the across-channel cell), so the threshold is different for every mesh. `Criterion`
    holds one fixed value. The gate chain runs `gates.gate_position`, which has the cell.

    the across-channel count has a FLOOR AND A CEILING (12 and 15) and a tolerance tied to the
    grid (`gates.ACROSS_TOL`), and the ceiling is not a quality bar at all - it is "you paid for
    cells you did not need". The floor is declared below because a mesh under it cannot resolve
    the flow; the ceiling stays in the gate.

THE p99 IS ADVISORY ON PURPOSE, and this is the one choice here worth stating. Measured on the
real plate, this route moves the MEDIAN wall error from 1.86 um to 0.0023 um and makes the TAIL
about twice as bad: faces stranded where a diagonal feature steps across the lattice never snap,
and the worst of them sits half a streamwise cell out. That is a real property of the mesh and a
reviewer should see it, but it is not a reason to refuse a mesh whose area-weighted wall is three
orders of magnitude closer to the CAD than the alternative. `gate_position` already fails a mesh
whose TAIL SHARE past `POSITION_TAIL_BAR_M` exceeds `POSITION_TAIL_SHARE`, which is the bounded
version of the same concern.
"""
from __future__ import annotations

from meshpipeline.contracts.review_evidence import (
    HardGateRequirement,
    MetricRequirement,
    RenderTargetRequirement,
    TargetKind,
)
from meshpipeline.engines.bodyfit.gates import (
    ACROSS_FLOOR,
    POSITION_TAIL_BAR_M,
    WIDTH_CV_BAR,
)
from meshpipeline.engines.review_types import Criterion, ReviewAxis

#: Why a channel needs the cells it needs. Tuckerman and Pease is the microchannel cold plate's
#: founding measurement and the reference the conjugate route already cites.
_TUCKERMAN = "https://doi.org/10.1109/EDL.1981.25367"
#: snappyHexMesh's own documentation, for what a snap is and what it leaves behind.
_OF_SNAPPY = "https://doc.cfd.direct/openfoam/user-guide-v12/snappyhexmesh"
#: OpenFOAM's mesh description, for what makes a polyMesh valid at all.
_OF_MESH = "https://doc.cfd.direct/openfoam/user-guide-v12/mesh-description"

CRITERIA_ROWS: tuple[Criterion, ...] = (
    Criterion(
        key="fatal", label="No fatal mesh defects",
        op="empty", threshold=None, gating=True,
        rationale="A mesh with a fatal topology defect in any region is not a mesh a solver can "
                  "open. Each region is checked by name with `checkMesh -region`, which cannot "
                  "fall back to the pre-split block the way `-allRegions` does.",
        evidence_url=_OF_MESH,
    ),
    Criterion(
        key="checkmesh_regions_failed", label="Every region passed OpenFOAM's mesh checker",
        op="==", threshold=0, gating=True,
        rationale="Both halves of a conjugate case have to be valid meshes on their own. A case "
                  "where one region passes and the other does not is not deliverable, and a "
                  "merged-block check cannot tell the two apart.",
        evidence_url=_OF_MESH,
    ),
    Criterion(
        key="cells_across", label="Cells across the narrowest channel",
        op=">=", threshold=float(ACROSS_FLOOR), gating=True,
        rationale=f"Below {ACROSS_FLOOR} cells across a channel the velocity profile across it is "
                  f"not resolved, so the wall shear and the heat transfer coefficient the solve "
                  f"reports are the mesh's and not the part's. Counted by scanning the delivered "
                  f"mesh's own wall face rows, never by dividing a width by a mean edge length - "
                  f"on an anisotropic wall the latter reports under 1 for a true 13.",
        evidence_url=_TUCKERMAN,
    ),
    Criterion(
        key="wall_position_mean_m", label="Wetted wall distance from the CAD (area-weighted mean)",
        op="<=", threshold=float(POSITION_TAIL_BAR_M), gating=False,
        rationale="How far the delivered channel wall sits from the part, area-weighted, as an "
                  "exact point-to-triangle distance. This is the measurement that distinguishes "
                  "this route from the cut-cell one, where the same part comes out at 2.0951 um "
                  "by construction. The gating decision is a fraction of the delivered cell "
                  "(engines/bodyfit/gates.gate_position), which a fixed threshold cannot express.",
        evidence_url=_OF_SNAPPY,
    ),
    Criterion(
        key="wall_position_p99_m", label="Wetted wall distance from the CAD (99th percentile)",
        op="<=", threshold=float(POSITION_TAIL_BAR_M), gating=False,
        rationale="The tail of the same distribution, reported because a snap does not reach "
                  "every face: a face stranded where a diagonal feature steps across the lattice "
                  "stays about half a streamwise cell out. Advisory - see this module's header "
                  "for why, and gate_position's tail-share bar for the bounded form of it.",
        evidence_url=_OF_SNAPPY,
    ),
    Criterion(
        key="channel_width_cv", label="Channel width consistency",
        op="<=", threshold=float(WIDTH_CV_BAR), gating=False,
        rationale="How much the delivered channel widths vary. A grid-quantised mesh has a CV of "
                  "exactly zero because every channel is a whole number of cells; the part's own "
                  "pitch varies about 1%, so a CV between those is the snap following the CAD. "
                  "Advisory, because both ends of that range are correct meshes.",
        evidence_url=_TUCKERMAN,
    ),
)

REVIEW_AXES: tuple[ReviewAxis, ...] = (
    ReviewAxis(
        name="walls_on_the_body", validation_axis="conformance",
        guidance=("Cut across the channels and look at the cells against the channel wall. On "
                  "this route the wall should follow the CAD surface: the cells next to it are "
                  "CUT, so they are visibly smaller and differently shaped than the lattice "
                  "cells behind them, and the wall is a line rather than a staircase. A wall "
                  "that steps cell by cell means the snap did not reach it, and that is the one "
                  "thing this route delivers that the cut-cell route does not. The distance "
                  "itself is measured (wall_position_mean_m); this is whether the mesh LOOKS "
                  "snapped where the number says it is."),
        concern="The channel walls are still on the cell lattice rather than on your part",
        failure_signals=("a channel wall that steps one cell at a time",
                         "every cell against the wall the same size and shape as the lattice",
                         "a wall that cuts a corner the CAD rounds or chamfers"),
        evidence=("inspect_region", "render", "quality_metrics"),
        requires=(HardGateRequirement("wall_position"),
                  MetricRequirement("wall_position_mean_m"),
                  RenderTargetRequirement(TargetKind.REGION, "region:*")),
        evidence_url=_OF_SNAPPY,
    ),
    ReviewAxis(
        name="cells_across_the_channel", validation_axis="solvability",
        guidance=("On the same cut, count the cells spanning the channel from wall to wall and "
                  "check the count is the same channel to channel. The number is measured "
                  "(cells_across); what looking adds is whether it is EVENLY spread - a channel "
                  "with twelve cells bunched against one wall and a gap at the other resolves "
                  "nothing, and so does one where alternate channels get a different count "
                  "because the lattice does not line up with the part's pitch."),
        concern="There are not enough cells across your channels, or not the same number in each",
        failure_signals=("adjacent channels with visibly different cell counts across them",
                         "cells bunched against one wall of a channel",
                         "a channel spanned by one or two cells where its neighbour has twelve"),
        evidence=("inspect_region", "render", "quality_metrics"),
        requires=(HardGateRequirement("cells_across"),
                  MetricRequirement("cells_across"),
                  RenderTargetRequirement(TargetKind.REGION, "region:*")),
        evidence_url=_TUCKERMAN,
    ),
    ReviewAxis(
        name="coolant_capture", validation_axis="conformance",
        guidance=("Look at the coolant region on its own and check it is the part's passages and "
                  "nothing else: every channel present over its whole length, the manifolds and "
                  "slots that join them open, no passage pinched shut and no pocket of metal "
                  "taken in as coolant. A mesh that tagged the wrong cells is a perfectly valid "
                  "mesh of a part nobody sent."),
        concern="The meshed coolant is not the shape of the part's passages",
        failure_signals=("a channel that stops short of the manifold",
                         "a passage pinched closed where the part has it open",
                         "a blob of coolant where the part is solid metal"),
        evidence=("inspect_region", "render", "quality_metrics"),
        requires=(HardGateRequirement("regions_split"),
                  RenderTargetRequirement(TargetKind.REGION, "region:*")),
        evidence_url=_TUCKERMAN,
    ),
    ReviewAxis(
        name="metal_between_passages", validation_axis="quality",
        guidance=("Check the metal between and around the passages: the webs between adjacent "
                  "channels are there at their real thickness with cells through them, and the "
                  "lid and base carry cells through theirs. The temperature drop through the "
                  "metal is what a cold plate is for, and a web with no cell through it cannot "
                  "carry one. On this route the metal is the COMPLEMENT of the coolant, so a web "
                  "meshed away is a web the coolant's own surface claimed."),
        concern="The metal between passages is missing, thinned or unresolved",
        failure_signals=("two adjacent channels joined through a web the part keeps solid",
                         "a web or a lid with no cell through its thickness",
                         "metal cells so coarse that the web is one cell wide"),
        evidence=("inspect_region", "render", "quality_metrics"),
        requires=(RenderTargetRequirement(TargetKind.REGION, "region:*"),),
        evidence_url=_TUCKERMAN,
    ),
    ReviewAxis(
        name="interface_continuity", validation_axis="quality",
        guidance=("Check the surface between the coolant and the metal is continuous over every "
                  "wetted wall and appears nowhere else. That the two sides carry the same faces "
                  "is measured by the interface gate - by count, by area and by position; this "
                  "is whether the interface is in the right PLACES, wrapping every passage and "
                  "not cutting across solid metal or across an open port."),
        concern="The coupling surface is broken, missing or in the wrong place",
        failure_signals=("a stretch of passage wall with no interface on it",
                         "an interface running through solid metal",
                         "an interface across an inlet or outlet, which is open to the outside"),
        evidence=("inspect_region", "render", "quality_metrics"),
        requires=(HardGateRequirement("interface"),
                  RenderTargetRequirement(TargetKind.REGION, "region:*")),
        evidence_url=_OF_MESH,
    ),
    ReviewAxis(
        name="snap_damage", validation_axis="integrity",
        guidance=("A snap moves points, and where it has to move them a long way it leaves bad "
                  "cells behind: slivers against the wall, cells wrapped around a feature edge, "
                  "a face folded back on itself. checkMesh's verdict per region is the bar; what "
                  "looking adds is WHERE the damage is. Damage in the middle of a channel wall "
                  "is a resolution problem; damage only at a feature edge or a corner is what a "
                  "snap does and is usually fine."),
        concern="The snap left damaged cells behind it",
        failure_signals=("sliver cells against a channel wall",
                         "a visibly folded or self-intersecting face",
                         "a band of distorted cells along a straight stretch of wall"),
        evidence=("inspect_region", "render", "quality_metrics"),
        requires=(HardGateRequirement("checkmesh"),
                  RenderTargetRequirement(TargetKind.REGION, "region:*")),
        evidence_url=_OF_SNAPPY,
    ),
    ReviewAxis(
        name="ports_are_the_openings", validation_axis="conformance",
        guidance=("Look at the patches the case delivers for the inlet and the outlet and check "
                  "each one sits on a real opening of the part, facing the way the coolant "
                  "actually leaves. Which faces those are is measured from the passage rather "
                  "than chosen, so the failure to look for is a port on a face the coolant never "
                  "reaches - a patch with faces behind it that are solid metal on the far side."),
        concern="An inlet or outlet is not on an opening the coolant reaches",
        failure_signals=("a port patch on a face the coolant does not touch",
                         "a port whose faces are inside the metal",
                         "a port on the wrong end of a passage"),
        evidence=("render", "groups", "quality_metrics"),
        requires=(HardGateRequirement("named_patches"),
                  RenderTargetRequirement(TargetKind.PATCH, "patch:*")),
        evidence_url=_OF_MESH,
    ),
)

__all__ = ["CRITERIA_ROWS", "REVIEW_AXES"]
