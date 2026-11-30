# Responsibility: Size a body-fitted mesh - the background cell, the per-axis refinement ladder, the cell budget and the memory it needs.
# Owns: every number the bodyfit chain is built from, and the refusal when a plan does not fit the machine.
# Boundaries: arithmetic only. No I/O, no OpenFOAM, no dict rendering (engines/bodyfit/dicts.py), no stage running (native.py).
"""How many cells a body-fitted mesh of this part needs, and whether the box can hold them.

WHY THIS IS NOT `cfmesh_conjugate/budget.py`. That module is octree arithmetic: one cubic cell
halved uniformly, so a level is a factor of eight and the only lever is where the levels go. This
route is the opposite shape. Its cell is ANISOTROPIC by design and each axis refines on its own, so
a plan is three independent ladders and the levers are per-axis. Its `PEAK_BYTES_PER_CELL = 748.1`
is cfMesh's measured figure and does not transfer either.

THE THREE FACTS THE SIZING TURNS ON, all measured on the real Corintis plate on 2026-11-30.

  1. A channel needs 12 to 15 cells ACROSS it and nothing much along it or through its depth. The
     channel is 100.63 um wide, 1.4998 mm deep and millimetres long, so resolving it isotropically
     at 7.74 um is 193x more cells than resolving it across only. Isotropic at 12.95 across is
     10.0e9 cells for the fin band alone; anisotropic is 51.9M.

  2. The plate is 177.5 mm wide and the fine cell is 7.74 um, so a background fine in x
     EVERYWHERE is 9.0e9 cells. The fine cell has to be LOCAL.

  3. snappy's own refinement cannot make it local, because a level halves all three axes at once:
     taking a coarse background to 7.74 um in x also takes it to 12.58 um in y and z, which is
     case 1's isotropic disaster again. `refineMesh` with `directions ( tan1 )` doubles ONE axis
     inside a named cellSet, measured on the shipped image taking a block's aspect ratio 1 -> 2 ->
     4 -> 8 with checkMesh OK at every step.

So: the ANISOTROPY comes from blockMesh and the LOCALITY comes from refineMesh, one axis at a time.
A plan is a coarse anisotropic background plus a per-axis refinement count for each named box.

AND THE BACKGROUND IS CHOSEN FROM THE TARGET, NOT THE OTHER WAY ROUND. Each axis's background cell
is the target cell times a power of two, so the target is reached exactly. Pick the background
first and the fine cell is whatever falls out, which is how a customer comes to be told a number
the mesh does not have.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

#: The region directories a body-fitted deliverable writes, under ONE case root. Not `plate/` plus
#: `chip/`: `manifest._patch_face_counts`, `bundled_delivery.cells_in_archive` and
#: `cfmesh_conjugate.gates.meshed_regions` all glob `constant/*/polyMesh` at the workspace root and
#: every one of them answers EMPTY, without raising, on any other layout. Held by
#: tests/unit/engines/test_three_regions_live_under_one_case_root.py.
CASE_LAYOUT = "constant/<region>/polyMesh"

#: Cells across a passage. The customer's own range is 12 to 15 and the product's own rule,
#: `engines/passage.py: PASSAGE_CELLS_ACROSS`, is 13, which sits inside it. 13 is the target here
#: for that reason and not by preference.
TARGET_CELLS_ACROSS = 13
FLOOR_CELLS_ACROSS = 12
CEILING_CELLS_ACROSS = 15

#: Where the snap stops working, measured on the real coolant surface at a 4-pitch window:
#:
#:   3.23 across  (30.96 um)  ->  "Finished meshing with 25 illegal faces"
#:   6.46 across  (15.48 um)  ->  clean
#:  12.95 across  ( 7.74 um)  ->  clean, average non-orthogonality 0.66
#:
#: So the snap degrades below about 4 across and is clean at and above about 6.5. A plan under this
#: is refused rather than run, because the failure is 25 illegal faces at EXIT CODE 0.
SNAP_FLOOR_CELLS_ACROSS = 6.5

#: Cells through a channel's depth. The depth is a millimetre-scale gradient direction, so this
#: buys accuracy nowhere near as fast as the across-channel count; 14 over 1.4998 mm is 107.13 um.
DEPTH_CELLS = 14

#: Cells along a channel. One per channel width keeps the cell from being needlessly long without
#: paying for resolution the flow does not need.
ALONG_CELLS_PER_WIDTH = 1.0

#: Peak resident bytes per output cell. Everything about whether a plan is runnable comes off this
#: one number, so it is named once and re-measured on each new box rather than carried over - see
#: `refuse_for_memory`.
#:
#: MEASURED ON THIS CHAIN, 2026-11-30, by reading the container's own cgroup `memory.peak` after
#: every stage of three runs on the real coolant surface:
#:
#:     window     cells    peak      bytes/cell   peak held by
#:     0.805 mm   10,752    58.6 MB      5,448    snappy / split
#:     1.610 mm   23,296    74.0 MB      3,176    snappy / split
#:     3.220 mm   46,592   107.5 MB      2,306    snappy / split
#:
#: The per-cell figure falls because about 48 MB of it is fixed - OpenFOAM's startup, the 2.6 MB
#: surface and its feature mesh - so the number that extrapolates is the MARGINAL one: 15.4 MB for
#: 12,544 more cells is 1,228 B/cell, and 33.5 MB for 23,296 more is 1,438.
#:
#: SO 1,610 STAYS, and deliberately. It is above the measured marginal slope, the slope itself is
#: an extrapolation across three orders of magnitude, and a constant that decides a refusal errs
#: toward refusing. At 1,438 the plate plan is 97 GB rather than 109, which changes no decision:
#: either way it does not fit a 13 GB laptop and needs a box that does not exist yet.
PEAK_BYTES_PER_CELL = 1610.0

#: `gmshToFoam`'s own figure, measured at 970 B/cell on an 8,028,776-cell mesh in 52.22 s, serial.
#: It does NOT apply to this route, which writes polyMesh directly. It is here so nobody reaches
#: for the wrong constant when the Gmsh route comes back as v2.
GMSH_TO_FOAM_BYTES_PER_CELL = 970.0


@dataclass(frozen=True)
class Axis:
    """One axis of the plan: where the cell starts coarse and how many halvings reach the target."""

    name: str                 # "x", "y" or "z"
    target_m: float           # the cell the fine box must end up with
    halvings: int             # how many times refineMesh doubles this axis inside the box

    @property
    def background_m(self) -> float:
        return self.target_m * (2 ** self.halvings)

    def __post_init__(self) -> None:
        if self.target_m <= 0:
            raise ValueError(f"{self.name}: target cell must be positive, got {self.target_m}")
        if not 0 <= self.halvings <= 12:
            raise ValueError(f"{self.name}: {self.halvings} halvings is outside 0..12")


@dataclass(frozen=True)
class Box:
    """A named region of the domain that gets refined, in metres."""

    name: str
    lo: tuple[float, float, float]
    hi: tuple[float, float, float]

    def extent(self) -> tuple[float, float, float]:
        return tuple(self.hi[i] - self.lo[i] for i in range(3))     # type: ignore[return-value]

    def volume(self) -> float:
        return math.prod(max(0.0, self.hi[i] - self.lo[i]) for i in range(3))


@dataclass(frozen=True)
class Plan:
    """A sized body-fitted plan: the background, the boxes, and what it costs."""

    domain: Box
    axes: tuple[Axis, Axis, Axis]
    fine: Box
    #: Isotropic snappy levels on a named surface, for passages wide enough not to need anisotropy.
    #: The broad serpentine measures 2.112 mm, where the background already gives 4.26 across, so
    #: two isotropic levels bring it to 17.1 - and a 2.1 mm passage does not want a 7.74 um cell.
    surface_levels: int = 0
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def background_m(self) -> tuple[float, float, float]:
        return tuple(a.background_m for a in self.axes)             # type: ignore[return-value]

    @property
    def target_m(self) -> tuple[float, float, float]:
        return tuple(a.target_m for a in self.axes)                 # type: ignore[return-value]

    def divisions(self) -> tuple[int, int, int]:
        """blockMesh divisions for the background, over the whole domain."""
        ext = self.domain.extent()
        return tuple(max(1, round(ext[i] / self.axes[i].background_m))
                     for i in range(3))                             # type: ignore[return-value]

    def background_cells(self) -> int:
        d = self.divisions()
        return d[0] * d[1] * d[2]

    def fine_box_divisions(self) -> tuple[int, int, int]:
        """How many BACKGROUND cells the fine box spans.

        AN OVER-COUNT WHEN THE BOX IS NOT GRID-ALIGNED, and that is on purpose. `boxToCell` selects
        cells whose CENTRE falls inside the box, so the two agree only when the box lands on the
        background grid. Measured: a box 1.6 background cells wide was predicted at 2 and selected
        1, a 2x over-count at that scale. On the real plate's fine box - 116.5 cells wide - the
        error is at most one cell per axis, about 1%.

        Over-counting is the SAFE direction, because this feeds `refuse_for_memory`: predicting
        more cells than there turn out to be refuses a plan that would have fitted, where
        under-counting runs one that will not.
        """
        ext = self.fine.extent()
        return tuple(max(1, round(ext[i] / self.axes[i].background_m))
                     for i in range(3))                             # type: ignore[return-value]

    def fine_cells(self) -> int:
        """Cells inside the fine box after every per-axis refinement."""
        d = self.fine_box_divisions()
        gain = 2 ** sum(a.halvings for a in self.axes)
        return d[0] * d[1] * d[2] * gain

    def total_cells(self) -> int:
        """The background, with the fine box's coarse cells replaced by its refined ones.

        An ESTIMATE, and deliberately a slight under-count: refineMesh leaves polyhedral transition
        cells at the boundary of the refined set, measured at 2.2% of a small probe's cells. The
        estimate is used to refuse plans that cannot fit, so under-counting is the unsafe direction
        and `refuse_for_memory` carries a margin for it.
        """
        d = self.fine_box_divisions()
        return self.background_cells() - d[0] * d[1] * d[2] + self.fine_cells()

    def cells_across(self, passage_m: float) -> float:
        """Cells across a passage of this width, at the FINE cell on the across axis.

        The across axis is the one with the smallest target cell, which is what "fine only across
        the channel" means. This is an arithmetic prediction; what the mesh DELIVERS is measured by
        a chord scan on the mesh itself and never by dividing a width by a mean edge length.
        """
        return passage_m / min(self.target_m)

    def peak_bytes(self) -> float:
        return self.total_cells() * PEAK_BYTES_PER_CELL

    def describe(self) -> list[str]:
        d, fd = self.divisions(), self.fine_box_divisions()
        bg = self.background_m
        tg = self.target_m
        out = [
            "domain      {:.3f} x {:.3f} x {:.3f} mm".format(*tuple(v * 1e3 for v in self.domain.extent())),
            "background  %.2f x %.2f x %.2f um  (%d x %d x %d = %s cells)"
            % (bg[0] * 1e6, bg[1] * 1e6, bg[2] * 1e6, d[0], d[1], d[2],
               f"{self.background_cells():,}"),
            "target      %.4f x %.4f x %.4f um  (halvings %d / %d / %d)"
            % (tg[0] * 1e6, tg[1] * 1e6, tg[2] * 1e6, *[a.halvings for a in self.axes]),
            "fine box    %-12s %.2f x %.2f x %.2f mm  (%d x %d x %d coarse -> %s cells)"
            % (self.fine.name, *[v * 1e3 for v in self.fine.extent()], fd[0], fd[1], fd[2],
               f"{self.fine_cells():,}"),
            "total       {} cells, peak {:.1f} GB at {:.0f} B/cell".format(f"{self.total_cells():,}", self.peak_bytes() / 1e9, PEAK_BYTES_PER_CELL),
        ]
        if self.surface_levels:
            out.append("surface     %d isotropic level(s) on the named surface, for broad passages"
                       % self.surface_levels)
        out += list(self.notes)
        return out


#: The cell the surrounding metal needs, which sets how coarse the background may be. A plate
#: conducts heat over millimetres, so this is a conduction scale and not a geometry scale.
METAL_CELL_M = 400e-6


def plan_for_passages(domain: Box, fine: Box, across_passage_m: float, depth_m: float,
                      *, across_axis: int = 0, depth_axis: int = 1,
                      cells_across: int = TARGET_CELLS_ACROSS,
                      depth_cells: int = DEPTH_CELLS,
                      metal_cell_m: float = METAL_CELL_M,
                      surface_levels: int = 0) -> Plan:
    """Size a plan from the passage the customer cares about, not from a background cell.

    `across_axis` is the axis a passage is narrow along, and `depth_axis` the one it is swept along.
    The third axis runs along the passage and gets one cell per passage width.

    The halvings per axis are chosen so the background is a power of two above the target: that way
    the fine box reaches the target EXACTLY. Choosing the background first and letting the fine cell
    fall out is how a mesh comes to have a cell nobody asked for.
    """
    if cells_across < SNAP_FLOOR_CELLS_ACROSS:
        raise ValueError(
            f"{cells_across} cells across is below the measured snap floor of "
            f"{SNAP_FLOOR_CELLS_ACROSS}: at 3.23 across the snap reported 25 illegal faces at exit "
            f"code 0, so a plan this coarse is refused rather than run")
    along_axis = 3 - across_axis - depth_axis
    if sorted((across_axis, depth_axis, along_axis)) != [0, 1, 2]:
        raise ValueError(f"across_axis {across_axis} and depth_axis {depth_axis} must differ and "
                         f"be in 0..2")

    target = [0.0, 0.0, 0.0]
    target[across_axis] = across_passage_m / cells_across
    target[depth_axis] = depth_m / depth_cells
    target[along_axis] = across_passage_m * ALONG_CELLS_PER_WIDTH

    # One halving per factor of two between the target and the cell the surrounding metal needs.
    # The metal's own scale is the COARSE end: a plate conducts heat over millimetres, so anything
    # finer than a few hundred microns out there is paid for and unused.
    #
    # ROUNDED UP, and the direction matters by a factor of two in the total. Rounding down puts
    # the background BELOW the metal's scale, which buys nothing and costs cells everywhere: on
    # this plate it is 121.6M cells against 67.7M for the same fine box and the same 13.00 across.
    # Rounded up, the broad serpentine then gets 4.26 cells across at the background, which two
    # isotropic snappy levels on its surface carry to 17.1 - and that is paid for only near the
    # surface rather than through the whole slab.
    names = ("x", "y", "z")
    axes = []
    for i in range(3):
        halvings = max(0, math.ceil(math.log2(metal_cell_m / target[i])))
        axes.append(Axis(names[i], target[i], halvings))

    notes = (
        "the across axis is %s at %.4f um, %d cells across a %.2f um passage"
        % (names[across_axis], target[across_axis] * 1e6, cells_across, across_passage_m * 1e6),
        "a COARSE axis must land on a real geometric plane. Measured: a single block that left "
        "the coolant floor 88.5 NANOMETRES off still cost 3.1 um of wall error, because the snap "
        "drags the misalignment sideways into the adjacent sidewall faces rather than keeping it "
        "on the misaligned axis. Name the planes and let block_mesh write one block per band",
    )
    return Plan(domain=domain, axes=tuple(axes), fine=fine,          # type: ignore[arg-type]
                surface_levels=surface_levels, notes=notes)



def zones_are_separable(boxes: dict[str, Box], *, tol: float = 0.0) -> str:
    """Why these surfaces cannot each carry a cellZone, or "" when they can.

    THE RULE IS: NO ZONED SURFACE MAY CONTAIN ANOTHER. Two nested closed surfaces each carrying
    `cellZoneInside inside` make every cell of the inner one a member of both zones, the later dict
    entry wins, and OpenFOAM floods `findCellZoneInsideWalk ... but already marked as being in zone
    <name>` once per cell. The last entry silently takes everything.

    Disjoint surfaces are fine, and that is measured rather than assumed: coolant and chip on this
    part are disjoint - coolant from y 21.610 up, chip from 20.130 down - and a two-zone run
    produced three regions with the flood line appearing ZERO times.

    So the material that CONTAINS the others is never a zoned surface. It is the complement, which
    `dicts.complement_zone` makes with `zoneToCell` over every zone that was.

    Checked on bounding boxes, which is conservative in the right direction: two boxes that do not
    overlap cannot nest, and two that do overlap might not actually nest, so this can refuse a
    layout that would have worked. It refuses before a six-hour run rather than after.
    """
    names = sorted(boxes)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            A, B = boxes[a], boxes[b]
            a_in_b = all(A.lo[k] >= B.lo[k] - tol and A.hi[k] <= B.hi[k] + tol for k in range(3))
            b_in_a = all(B.lo[k] >= A.lo[k] - tol and B.hi[k] <= A.hi[k] + tol for k in range(3))
            if a_in_b or b_in_a:
                inner, outer = (a, b) if a_in_b else (b, a)
                return (f"{outer!r} contains {inner!r}, so they cannot each carry a cellZone: "
                        f"every cell of {inner!r} would be a member of both and the later dict "
                        f"entry would silently take all of them. Make {outer!r} the COMPLEMENT "
                        f"instead")
    return ""

def refuse_for_memory(plan: Plan, available_bytes: float, *, margin: float = 1.25) -> str:
    """Why this plan cannot run on this machine, or "" when it can.

    The margin covers two measured things the cell estimate leaves out: refineMesh's polyhedral
    transition cells at the boundary of each refined set (2.2% on a small probe) and the snap's own
    point and face growth. A refusal is cheap and a run that dies at 80% is not.

    THIS IS THE CEILING OF THE WHOLE ROUTE. Not the mesher's time and not the 2^31 face-label
    limit: memory, in one process, because the measured parallel path aborts in
    `fvMeshDistribute::findNonEmptyPatch` on a region whose only patches are mapped or coupled -
    which is exactly an enclosed chip region.
    """
    need = plan.peak_bytes() * margin
    if need <= available_bytes:
        return ""
    return (f"this plan is {plan.total_cells():,} cells, which needs about "
            f"{need / 1e9:.1f} GB at {PEAK_BYTES_PER_CELL:.0f} B/cell with a {margin:.2f}x margin, "
            f"against {available_bytes / 1e9:.1f} GB available. The ceiling is memory in ONE "
            f"process: the measured parallel path aborts on a mapped-only region. Either mesh on a "
            f"box with the memory, or cut the fine box.")


def refuse_for_resolution(plan: Plan, passage_m: float) -> str:
    """Why this plan does not resolve the passage it was built for, or "" when it does."""
    got = plan.cells_across(passage_m)
    if got < SNAP_FLOOR_CELLS_ACROSS:
        return (f"{got:.2f} cells across a {passage_m * 1e6:.2f} um passage is below the measured "
                f"snap floor of {SNAP_FLOOR_CELLS_ACROSS}: at 3.23 across snappy reported 25 "
                f"illegal faces and still exited 0, so this is refused before it runs")
    if got < FLOOR_CELLS_ACROSS:
        return (f"{got:.2f} cells across a {passage_m * 1e6:.2f} um passage is under the declared "
                f"floor of {FLOOR_CELLS_ACROSS}")
    return ""
