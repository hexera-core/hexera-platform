# Responsibility: The literal stage sequence a body-fitted build runs, and what counts as each stage having worked.
# Owns: the chain blockMesh -> topoSet -> refineMesh (per axis) -> snappyHexMesh -> topoSet -> splitMeshRegions, and its verdict reading.
# Boundaries: the sequence and its evidence. Sizing is plan.py, dict text is dicts.py, running a process is the caller's.
"""The chain, and the one line in each log that is actually a verdict.

EVERY STAGE OF THIS HAS RUN ON THE SHIPPED IMAGE on the real Corintis coolant surface:

    blockMesh                            coarse ANISOTROPIC background
    topoSet   -dict fine_box             a box around the fine field
    refineMesh -dict refine_<axis>  x N  ONE axis at a time: measured aspect 1 -> 2 -> 4 -> 8
    surfaceFeatureExtract                the channel corners, at includedAngle 150
    snappyHexMesh -overwrite             the snap
    topoSet   -dict complement           the second material, as a set operation
    splitMeshRegions -cellZonesOnly      two regions, conformal by construction
    checkMesh -constant -region <name>   the verdict, ONE PER DELIVERED REGION

WHY THE VERDICT READING IS ITS OWN MODULE-LEVEL CONCERN. Three of the four failures measured on
this part exited 0 and printed no error:

  - a 30.96 um plan "Finished meshing with 25 illegal faces" at exit code 0, and the string
    "Detected 0 illegal faces" appears EARLIER IN THAT SAME LOG, at line 780 of 3136. A gate
    asserting on that string passes the known-bad run.
  - a pre-split layer pass reported "Layers added in = 0.61 s" and "Finished meshing without any
    errors" while the cell count went 281,216 -> 281,216. Zero cells added, exit 0.
  - the `cellZones` file's `names 2 ( coolant metal )` header is present and correct while BOTH
    zones are empty. Only the per-zone `cellLabels List<label> N` counts say anything.

So: assert on the FINAL `Finished meshing ...` line and on counts that must strictly increase,
never on an exit code and never on the absence of an error.

AND THE FOURTH ONE, WHICH WAS THIS MODULE'S OWN. The verdict stage ran
`checkMesh -constant -allRegions`, and `-allRegions` means "every region named in
constant/regionProperties" - a file nothing in this chain ever wrote. So OpenFOAM printed
`Warning: No regionProperties, assume default region` once and checked the UNSPLIT root mesh that
`splitMeshRegions -overwrite` leaves on disk. Every `Mesh OK` this chain has ever reported was a
check of the mesh BEFORE the split. Measured on the probe case: the chain read
`Number of regions: 1 (OK)` and `Mesh OK` over 8,232 cells, while the fluid region it actually
delivers reads `Number of regions: 4 - the mesh has multiple regions which are not connected by
any face`, aspect ratio 88.3 and 94 severely non-orthogonal faces. The repo documents this exact
trap for the cfMesh engine at `cfmesh_conjugate/conjugate.py:1101-1111`; this was the one engine
that did not act on it. It is now one `checkMesh -region <name>` per delivered region, which needs
no `regionProperties` and cannot silently fall back to anything.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace

from meshpipeline.engines.bodyfit.plan import Plan

#: The OpenFOAM environment a stage needs before any tool is on PATH at all.
BASHRC = "/usr/lib/openfoam/openfoam2412/etc/bashrc"

#: The files a COMPLETE OpenFOAM polyMesh has. A reconstruction that was interrupted exits 0 and
#: leaves some of them missing, and the next stage is `splitMeshRegions`, which would then build
#: the delivered regions out of a partial mesh. The sibling snappy route keeps the same list for
#: the same reason (`engines/snappy/parallel_stages.REQUIRED_POLYMESH`); it is a fact about
#: OpenFOAM rather than about either engine.
REQUIRED_POLYMESH = ("points", "faces", "owner", "neighbour", "boundary")


def mesh_ranks() -> tuple[int, str]:
    """How many MPI ranks the refinement and the snap get, and in words what set it.

    THE SAME RULE THE SIBLING SNAPPY ROUTE ALREADY USES, deliberately, because that one is
    measured: `determinism.snappy_ranks` takes a PINNED value first, else the job's CPU quota
    capped at `determinism.SNAPPY_HARD_MAX_RANKS` (12, and the comment there says why that 12 is
    a guess), else MESH_THREADS - and then lets memory LOWER it at about 3 GiB a rank,
    saying so when it does. Both halves matter here.

    Never the host's core count. This engine reports `deterministic: True`, and a rank count read
    from the machine would make the delivered mesh a property of whichever VM the run landed on.
    The quota is what the job was CONFIGURED with, so it is the same on every run of that job.

    And memory, not CPU, is the real bound: every snappyHexMesh rank carries its own copy of the
    surface and of its mesh partition. The plan for the real plate already asks for 131 GiB of a
    256 GiB machine, so a rank count chosen off 32 cores alone would spend the rest of the box on
    copies of the surface and be OOM-killed in the snap - which is exactly how the sibling route
    learned this.
    """
    from meshpipeline.engines import determinism as det
    ranks, basis = det.snappy_ranks(det.job_cpu_quota(0) or None, det.job_memory_bytes())
    det.note_setting("bodyfit_ranks", ranks, basis)
    det.note_setting("bodyfit_decomposition",
                     det.SNAPPY_DECOMPOSITION if ranks >= 2 else "serial")
    return ranks, basis


@dataclass(frozen=True)
class Stage:
    """One command, the dictionary it needs written first, and the log it writes."""

    name: str
    argv: tuple[str, ...]
    dict_name: str = ""          # key into the dicts this stage consumes, written to system/
    dict_text: str = ""
    log: str = ""
    ranks: int = 0               # 0 = one core; >0 = under mpirun, -parallel

    def log_name(self) -> str:
        return self.log or f"log.{self.name}"


def stages(plan: Plan, *, solid_zone: str,
           inside_solid: tuple[float, float, float],
           surface: str = "", fluid_zone: str = "",
           zoned: tuple[tuple[str, str], ...] = (),
           depth_planes: tuple[float, ...] | None = None,
           castellate: bool | None = None,
           layers: int = 0,
           layer_zones: tuple[str, ...] = (),
           layer_final_fraction: float | None = None,
           layer_min_fraction: float | None = None,
           ranks: int = 0) -> list[Stage]:
    """The whole chain for one plan, in order, with every dictionary already rendered.

    `zoned` is a sequence of (surface file, zone name) pairs, one per material that is NOT the
    containing one; `surface` and `fluid_zone` are the one-surface shorthand. `solid_zone` names the
    material that CONTAINS the others and is therefore made by complement, never zoned directly -
    see `dicts.snappy` for why, and `dicts`' trap 5 for the measurement of what a surface that
    contains another costs. There is NO check of that rule on this path and none is needed: the
    product's `zoned` is `driver.drive`'s one-element literal, so one surface cannot contain
    another. The citation that used to stand here named `plan.zones_are_separable`, which had no
    caller in `src/` at all and is deleted.

    The three-region deliverable passes two pairs, which emits one `surfaceFeatureExtract` per
    surface and one `complement` over both zones.

    `depth_planes` names the measured planes the background must land on - the chip interface, the
    coolant floor, its ceiling - and `dicts.block_mesh` then writes one block per band. A single
    block that left the coolant floor 88.5 NANOMETRES off still produced 3.1 um of wall error,
    because the snap drags the misalignment sideways into the adjacent sidewall faces. It DEFAULTS
    TO THE PLAN'S OWN `depth_planes`, because a stack is a different mesh from a uniform
    background - 28.1% more cells on the real plate - and a plan has to price the mesh it becomes.

    `castellate` DEFAULTS TO THE PLAN'S OWN ANSWER (`Plan.castellated`), AND THE STAIRCASE
    DIRECTION IS A ValueError. It used to default to a literal False beside a
    `plan.surface_levels` that could say the opposite, and nothing downstream could reconcile the
    two: `dicts.snappy` would then write `refinementSurfaces { level (n n); }` into a dict whose
    `castellatedMesh` is false, which is the exact dictionary that delivered a staircase and called
    it body-fitted. A plan with a level on its surfaces IS the castellated recipe, so
    `castellate=False` against one is refused here and again in `dicts.snappy`, where the text is
    written.

    AND SO IS THE OTHER DIRECTION, NOW. `castellate=True` on a plan that carries a `refineMesh`
    ladder is the measured hexRef8 abort through `danglingCellRefine` - transition cells in front of
    snappy's own refiner - so it is the same kind of dictionary as the staircase: one that cannot
    run. Both are refused here.

    THE REASON THIS GUARD USED TO GIVE FOR STAYING ONE-SIDED WAS FALSE. It said refusing
    `castellate=True` on a ladder plan "would take that branch out of reach of any test", the branch
    being the one below that takes the zones from `dicts.complement_zone` when castellation ran and
    from `dicts.surface_to_cell_zones` when it did not. It would not: a CASTELLATED plan reaches the
    castellated side with no kwarg at all, because `castellate` then defaults to `Plan.castellated`
    and that is True - a level-3 render on the default path emits `zoneToCell` with `zones (fluid)`
    and `action invert`, where a level-0 one emits the `surfaceToCell` dict. The three tests that
    passed `castellate=True` on a ladder plan were reaching the branch the long way round, and they
    now pass a castellated plan and no kwarg, which is also what the product does.

    Nothing on the product path could reach either refused shape anyway: `runner` passes
    `plan.castellated` and refuses a payload that says otherwise.

    THE NOTE THAT USED TO STAND HERE WAS WRONG. It said the default was
    "a measured necessity" because snappy aborts in hexRef8 via `danglingCellRefine` on
    a mesh `refineMesh` has left transition cells in. The abort is real and so is its trigger, but
    the reasoning was CIRCULAR: `refineMesh` is the only local refiner on this route only BECAUSE
    castellation is off, and castellation is off only BECAUSE `refineMesh` leaves the cells it
    aborts on. Switch the local refinement to snappy's OWN castellation and there is no `refineMesh`
    pass at all, hence no transition cells, hence nothing to abort on. Nobody had run that
    combination on this part, and the cost of not running it was a delivered "body-fitted" plate
    whose wall is 100.0000% axis-aligned - a staircase.

    MEASURED, 14 Dec 2026, on a 3.869 x 11.836 x 3.200 mm window of the REAL customer coolant
    surface (`corintis_fitted/fluid.stl`, md5 6eeda216...), eight background cells of the delivered
    run's own lattice, every dictionary rendered by this module and `dicts`, OpenFOAM 2412 in the
    delivered mesh image (sha 1:bd444ec2fa19):

        arm   recipe                                     cells    snap     wall off-axis   wall vs CAD
        A     SHIPPED: refineMesh (6,0,2) + level (0 0)  229,376   19.8 s    0.0000%        10.903 um
        B4    castellation level (4 4), NO refineMesh    313,131  127.9 s   16.3004%         0.227 um
        D4    as B4, background at the DELIVERED aspect  108,312  110.2 s   17.5014%        36.118 um

    Arm A reproduces the delivered plate exactly - `total master points :0 of which attracted to`
    on all 15 morph iterations, `Repatched 0 faces`, 229,376 cells in and 229,376 out, and
    `measure.cell_from_patch_areas` reads its wall at 7.5571 x 845.4286 x 99.9997 um, the plan's
    own figures to five digits. NO CASTELLATED ARM ABORTED and all six split into two regions -
    `Number of regions:2` and `splitMeshRegions rc=0` in every one. The off-axis share is the
    product's own instrument (`measure.offaxis_share`) against the same CAD clipped to the same
    box, which reads 18.4205% at 10 degrees: arm A keeps 0.0% of the angled wall and D4 keeps 95.0%.

    WHAT "ATTRACTED" MEANS IN THAT LOG, because this note used to read it off the wrong half of the
    line. `Feature analysis : total master points :N of which attracted to :` makes N the total
    CONSIDERED, and the four lines under it are how they split. B4's last morph block is 71,456
    considered - feature point 140, feature edge 4,894, nearest surface 0, rest 66,422 - so 5,034
    went to a feature and 66,422 are the `rest`. `nearest surface` is 0 in EVERY arm, A included.
    "B4 attracted 71,456 master points" was wrong twice: 71,456 is what the snap looked at.

    AND THE CASTELLATED MESHES ARE NOT CLEAN, which this note used to say they were.
    `checkMesh -constant -region <r>` on each arm's own split, both regions:

        arm   fluid                                                           solid
        A     Mesh OK.    non-ortho 0,       skew 8.33e-13                    Mesh OK.
        B4    Mesh OK.    non-ortho 56.51,   skew 3.089                       Mesh OK.
        B6    Failed 2.   non-ortho 151.72 (an ERROR, past 90 deg),            Mesh OK.
              skew 4.427 with 20 highly skew
        D3    Failed 1.   non-ortho 88.26, 3,749 severe, skew 10.007          Failed 1.
        D4    Failed 1.   non-ortho 88.26, 3,787 severe, skew  9.992          Failed 1.
        E4    Failed 1.   non-ortho 88.05, 5,465 severe, skew  9.530          Failed 1.

    ONLY A AND B4 READ `Mesh OK` ON BOTH REGIONS. B6's fluid max non-orthogonality is
    151.717682399 degrees, which checkMesh counts as an error and not a warning; D3, D4 and E4 each
    fail a skewness check on both regions, at 9.4 to 10.0 against the shipped bar. The staircase
    (arm A) is perfect by both measures - non-orthogonality exactly 0 - because it never cut a cell.

    AND THE KNOB THAT BUYS THE PASS IS `minVol`, WHICH THIS NOTE SAID NOTHING MEASURED. Every arm
    above except E4 and H5 was built BEFORE `Plan.wall_cell_m` divided by `2 ** surface_levels`, so
    its dict carries a `minVol` built from the BACKGROUND cell - B4 and B6 both 2.73e-15, which is
    4096x and 262144x `dicts.min_vol_for`'s own figure at HEAD. Rebuilt at HEAD with that ONE line
    different and the mesh identical cell for cell (6,836,109 in and out on B6/B6h):

        arm   minVol     snap       illegal     fluid                     solid
        B4    2.73e-15     127.9 s        0     Mesh OK, skew 3.089       Mesh OK, skew 3.956
        B4h   6.66e-19      89.1 s      235     Failed 1, skew 4.203      Failed 1, skew 4.686
        B6    2.73e-15   1,791.7 s 20,991,697   Failed 2, skew 4.427      Mesh OK, skew 3.886
        B6h   1.04e-20   3,195.9 s      393     Mesh OK, skew 3.873       Failed 1, skew 4.886
        C4h   1.04e-20   2,664.1 s      383     Mesh OK, skew 3.776       Mesh OK, skew 3.779

    The snap column is snappy's own `Finished meshing in`, ONE clock for all five rows. The
    wrapper's wall clock around the same stage reads 128.4 / 87.5 / 1,795.6 / 3,810.2 / 3,873.1 s,
    and the B6h and C4h rows used to quote that one, which mixed two clocks in one column.

    SO B4's `Mesh OK` WAS BOUGHT BY A BRAKE AND NOT BY THE RECIPE. A floor 4096x too high stops the
    motion solver early: correct it and B4h's wall improves 3.68x (0.2272 to 0.0618 um) and its
    skewness goes OVER the bar. And B6's 20,991,697 illegal faces are that artefact at the other
    end - its floor sits 26x ABOVE its own face pyramids, which is trap 2 in `dicts` exactly, so the
    count is the dict's and not the mesh's. Against a correct floor the same mesh reports 393.

    C4h IS THE ARM THAT PASSES, and it is `plan_castellated`'s own shape - `levels=4` on a
    near-isotropic wall cell (7.5571 x 13.2098 x 6.2500 um), background 120.9135 x 211.3571 x
    99.9997 um, 6,876,457 cells. `Mesh OK` on both regions, 0 of 1,137,095 interface faces over
    `gates.INTERFACE_SKEW_BAR`, 0.0027 um area-weighted from the CAD with 0.000% of the area beyond
    5.0 um, 13.0 cells across the 98.2422 um passage THE PLAN DECLARES - the gate's own chord scan
    on this mesh reads a 105.7412 um median and 13.9922 cells - and 82.8743% of the CAD's angled
    wall. It clears `gate_angle`, `gate_check_mesh` and `gate_interface_skew` outright, and
    `gate_position` ONLY with a per-axis cell supplied: `measure.cell_from_patch_areas` refuses on
    this patch, so as SHIPPED `gate_position` comes back passed=False for want of a bar to judge
    the per-axis error against. B6h is the same wall cell one level up and misses only on ONE solid
    interface face at 4.88638927077.

    WHAT REFUSES C4h IS THE PRICE. Its wall cell is near-isotropic where the ladder's is 845.4286 um
    deep, and on the real plate that recipe prices at 9,382,891,093 cells - 134.6100x the delivered
    PLAN's 69,704,256, 135.3686x the 69,313,632 cells that run's snap actually delivered, and
    13.3807x the int32 delivery ceiling of 701,226,715, which is a figure from outside this tree:
    nothing in src/, tests/ or docs/ defines it, and the only octree ceiling here is
    `cfmesh_conjugate.budget.octree_ceiling_cells`, 178,956,970 serially. `preflight.refuse_for_wall_fit` carries the
    depth-cell sweep that locates the ceiling. The arms that fit under it are the D4 family, whose
    wall is 36.1180 um off the CAD.

    SO THE DEFAULT STAYS FALSE FOR A DIFFERENT AND SMALLER REASON: what castellation costs, not
    whether it runs. hexRef8 halves ALL THREE axes at every level, so the cell at the wall is the
    background's own aspect ratio - which is why arm D sizes the background at
    `delivered_cell * 2 ** levels` and lands on 13.0000 cells across the 98.2422 um passage with no
    ladder at all (`plan.plan_castellated`).

    THE PLATE PRICE IS ARITHMETIC, NOT A MEASUREMENT, AND THE FIGURES THAT STOOD HERE WERE NEITHER.
    They said 205,076,034 cells, 2.96x the delivered 69,313,632 and "4.9x CHEAPER" than the
    1,000,276,353 - and no level and no factor in this code produces 205,076,034 (it is reachable
    only from an un-banded cut at an earlier shell factor of 7.6113, i.e. from a version of the
    estimator that no longer exists). THE TABLE THAT REPLACED THEM WAS NOT REPRODUCIBLE EITHER: it
    priced every row "vs delivered 69,313,632", which is not this plate - the delivered plan is
    69,704,256 - so it came off a domain this code no longer builds, and its levels 3, 4 and 5 miss
    the product's own path by 1,540,691, 301,850 and 3,745,639 cells.

    `plan.CASTELLATED_PLATE_PRICE` is now the one table this tree quotes, with its derivation named
    on the constant and re-derived row by row in
    `tests/unit/engines/test_the_castellated_plate_price_is_one_table.py`:

        level   total cells    vs the delivered 69,704,256   vs the 1,000,276,353   peak at 1,610 B
          2     292,218,807            4.192x                       0.292x            470.5 GB
          3     289,315,193            4.151x                       0.289x            465.8 GB
          4     345,840,914            4.961x                       0.346x            556.8 GB
          5     462,301,518            6.632x                       0.462x            744.3 GB

    Level 3 is the cheapest this recipe gets on this part: 4.151x the delivered staircase, and
    0.289x - 3.5x cheaper than - the fine lattice the shipped ladder would need to put the same wall
    on. Both comparisons still point the way the old note said; it was the absolute figure that was
    wrong, and wrong in the UNDER-pricing direction against EVERY row and not against some of it:
    1.4249x at level 2, 1.4108x at level 3, 1.6864x at level 4 and 2.2543x at level 5, so the range
    is 1.4108x to 2.2543x. The "1.40x to 1.69x" this note used to give covers the first three rows
    and stops a row short of the one where the retired figure was furthest off.
    GB and not GiB, because `refuse_for_memory` and the preflight facts both divide by 1e9.

    WHICH MACHINES REFUSE WHICH LEVELS, exercised through `plan.refuse_for_memory` itself against
    `contracts/mesh_machine.MACHINES` rather than asserted. The need is `total_cells * 1,610 B` with
    `plan.MEMORY_MARGIN` 1.25 on top, and a machine's share is `mesh_machine.USABLE_SHARE` 0.9 of
    its memory:

        machine             usable          level 2     level 3     level 4     level 5
                                            588.1 GB    582.2 GB    696.0 GB    930.4 GB
        Cloud Run job        30.9 GB        refused     refused     refused     refused
        n2-highmem-8         61.8 GB        refused     refused     refused     refused
        n2-highmem-16       123.7 GB        refused     refused     refused     refused
        n2-highmem-32       247.4 GB        refused     refused     refused     refused
        n2-highmem-64       494.8 GB        refused     refused     refused     refused
        m1-ultramem-40      928.7 GB        ALLOWED     ALLOWED     ALLOWED     refused

    AND LEVEL 5 IS REFUSED EVEN THERE, at 930.4 GB against 928.7 - which this table used to put at
    922.8 GB and call ALLOWED, off the old unreproducible cell count. `driver`'s own machine table
    already said "refused (930.4 needed)" for that row, so the two tables in this tree disagreed
    about whether the largest machine can build level 5. It cannot, by 1.7 GB.

    So "every level is refused for memory on any machine this route can get", which stood here, is
    FALSE. Every level is refused on the Cloud Run mesh job and on all four n2-highmem machines, and
    levels 2, 3 and 4 are ALLOWED on m1-ultramem-40 - which is not an exotic choice but the ceiling
    `mesh_machine.choose` falls through to, and the machine it returns for those three levels with
    `over_ceiling` False. Level 5 is the one that does not fit anywhere.

    AND THE GATE COMPARES LIKE WITH LIKE, which is worth saying because the margin between the two
    units is bigger than the margin between the plan and the machine. `refuse_for_memory` compares
    `Plan.peak_bytes() * margin` in BYTES against `driver.available_bytes`, which is
    `mesh_machine.usable_gib(machine) * 1024 ** 3` - also bytes. The refusal text and the preflight
    facts both divide by 1e9, so they quote GB consistently and a GB figure is never read against a
    GiB limit.

    4.151x the delivered cell count is over the one-hour mesh budget on every measured snap rate, and
    the cheapest level needs the largest machine in the table, so this is a plan the route can now
    BUILD and price and not yet one it should pick by default: see `driver` and
    `plan.refuse_for_memory`.

    The refinements are emitted one axis at a time and in DESCENDING halving count, so the axis
    that needs the most work is done first. The cellSet is recreated before every refinement
    because refineMesh renumbers the cells it splits, which invalidates the set it was built from -
    a set reused across two refinements refines the wrong cells and nothing says so.
    """
    from meshpipeline.engines.bodyfit import dicts

    pairs = tuple(zoned) if zoned else ((surface, fluid_zone),)
    if not all(s and z for s, z in pairs):
        raise ValueError("stages needs at least one (surface, zone) pair")
    if castellate is None:
        castellate = plan.castellated
    elif bool(castellate) != bool(plan.castellated):
        # BOTH DIRECTIONS, because both are dictionaries that cannot run - see this function's
        # docstring for the false reason the True direction used to be let through on.
        raise ValueError(
            f"castellate={bool(castellate)} contradicts this plan, which asks for surface level "
            f"{plan.surface_levels} with halvings {tuple(a.halvings for a in plan.axes)}. "
            + ("The dict would carry `refinementSurfaces { level (n n); }` under `castellatedMesh "
               "false` and refine nothing - the shape that delivered a staircase and called it "
               "body-fitted" if plan.castellated else
               "snappy would run its own refiner over a mesh a `refineMesh` ladder has left "
               "transition cells in, which is the measured abort in hexRef8 via "
               "`danglingCellRefine`")
            + ". Leave it unset and the plan decides")
    # WHICH REGIONS GET LAYERS HAS TO BE SAID, because not every zoned region wants them. The
    # three-region deliverable zones the coolant AND the chip, and the chip is a die: a conduction
    # problem through silicon, with no boundary layer to resolve and nothing gained by extruding
    # its interface. Defaulting to every zoned region would have put four layers on it.
    #
    # The default is the FIRST pair, which is the convention this chain already carried in the
    # name `first_zone`, and every name is checked against the pairs so a typo is a refusal rather
    # than a region that silently gets none.
    want_layers = tuple(layer_zones) if layer_zones else ((pairs[0][1],) if layers else ())
    known = {z for _, z in pairs}
    unknown = [z for z in want_layers if z not in known]
    if unknown:
        raise ValueError(f"layer_zones names {unknown}, which {'is' if len(unknown) == 1 else 'are'}"
                         f" not zoned here. The zoned regions are {sorted(known)}")
    if layer_zones and not layers:
        raise ValueError(f"layer_zones names {sorted(layer_zones)} but layers is 0, so nothing "
                         f"would be extruded. Say how many layers, or name no zones")

    out: list[Stage] = [
        Stage("blockMesh", ("blockMesh",), "blockMeshDict",
              dicts.block_mesh(plan, depth_planes=depth_planes)),
    ]
    # ONE LADDER PER REFINED BOX, not just the fine one. A plan used to carry a single box, so on
    # the three-region deliverable the chip got no refinement at all: built end to end, every
    # stage exited 0, the split reported 3 regions, and the chip region was ONE CELL - six faces,
    # no internal faces - with the only trace anywhere being `cellSet chipCells now size 1` in a
    # log nothing reads. `plan.Refined` carries the extra boxes and their own per-axis counts.
    step = 0
    ladders = [("fine", plan.fine, tuple(a.halvings for a in plan.axes))]
    ladders += [(r.box.name, r.box, tuple(r.halvings)) for r in plan.extra]
    for set_name, box, halvings in ladders:
        order = sorted(range(3), key=lambda i: -halvings[i])
        for i in order:
            for _ in range(halvings[i]):
                step += 1
                out.append(Stage(
                    f"topoSet{step}",
                    ("topoSet", "-dict", f"system/topoSetDict.{set_name}"),
                    f"topoSetDict.{set_name}", dicts.box_to_cell_set(box, name=set_name),
                    log=f"log.topoSet.{step}"))
                out.append(Stage(
                    f"refine{step}",
                    ("refineMesh", "-dict",
                     f"system/refineMeshDict.{set_name}.{plan.axes[i].name}", "-overwrite"),
                    f"refineMeshDict.{set_name}.{plan.axes[i].name}",
                    dicts.refine_one_axis(i, cell_set=set_name),
                    log=f"log.refineMesh.{step}.{set_name}.{plan.axes[i].name}"))
    out += [
        # ONE featureEdge extraction per surface, in one dict: surfaceFeatureExtract reads every
        # entry it is given, and a surface whose corners are not extracted loses the features that
        # decide a channel's width.
        Stage("surfaceFeatureExtract", ("surfaceFeatureExtract",),
              "surfaceFeatureExtractDict",
              "".join(dicts.feature_extract(s) if i == 0 else
                      dicts.feature_extract(s).split("}\n", 1)[1]
                      for i, (s, _) in enumerate(pairs))),
    ]
    # THE FACEZONE GOES IN BEFORE THE SNAP, AND THAT IS THE WHOLE BAFFLE RECIPE. `dicts.snappy`
    # has always written `faceZone <zone>` under `refinementSurfaces`, so the zone's NAME was in
    # the delivered mesh and nothing was ever in it - `faceLabels List<label> 0()`. snappy's
    # `createZoneBaffles` had 0 faces to convert, the snap had 0 of 0 points to attract on all 15
    # morph iterations, and the cells, faces and points came out bit-identical: the delivered
    # "body-fitted" plate. Fill the zone here and the same snap, on the same lattice, with no
    # extra cell anywhere, pulls the interface onto the CAD.
    #
    # It goes AFTER `surfaceFeatureExtract` and BEFORE the snap because it reads the mesh and the
    # surface and writes zones; the extraction reads only the STL, so the order between those two
    # is free and this is the order the arms were built in.
    #
    # The post-snap `zones` stage below STILL RUNS and still re-reads the surface: the cell centres
    # have moved by then, so the classification this stage makes is not the one the split may use.
    # The two dictionaries carry the same cellZone algebra on purpose and only this one goes on to
    # build the faceZone - see `dicts.pre_snap_face_zones`.
    if plan.baffled:
        out.append(Stage(
            PRE_SNAP_STAGE, ("topoSet", "-dict", f"system/{dicts.PRE_SNAP_DICT}"),
            dicts.PRE_SNAP_DICT,
            dicts.pre_snap_face_zones(pairs, inside_solid, want=solid_zone),
            log="log.topoSet.pre"))
    out += [
        # NO LAYERS IN THIS PASS, AND THAT IS NOT A CHOICE. `layerParameters` matches PATCH and
        # group names only. Asked for `<fluid>_to_<solid>` it found nothing, because the split has
        # not run; asked for the faceZone `fluid` it printed `Cannot find any patch or group names
        # matching fluid` / `Layer specification for fluid does not match any patch`, then `No
        # layers to generate ...`, then exited 0 with 211,328 cells in and 211,328 out.
        #
        # Measured on that run, which is why there is no third name to try: the pre-split root
        # mesh carries exactly ONE patch, `domain_box` with 30,168 faces, and both faceZones are
        # EMPTY - `names 2 ( fluid chip )` in the header and `faceLabels List<label> 0()` in each,
        # which is the same header-versus-contents trap `cell_zones` warns about. The patch the
        # layers belong on, `fluid_to_solid` with 25,916 faces, does not exist until
        # `splitMeshRegions` makes it. So the layers go in a POST-SPLIT pass of their own, below.
        Stage("snappyHexMesh", ("snappyHexMesh", "-overwrite"), "snappyHexMeshDict",
              dicts.snappy(plan, zoned=pairs, inside_solid=inside_solid, castellate=castellate)),
        # WHERE THE ZONES COME FROM depends on whether castellation ran. Castellation marks them
        # as it cuts; without it the surfaces have to be asked directly. Either way the containing
        # material is the COMPLEMENT and never a zoned surface.
        Stage("zones", ("topoSet", "-dict", "system/topoSetDict.zones"),
              "topoSetDict.zones",
              dicts.complement_zone([z for _, z in pairs], solid_zone) if castellate
              else dicts.surface_to_cell_zones(pairs, inside_solid, want=solid_zone),
              log="log.topoSet.zones"),
        # -cellZonesOnly, NOT -cellZones. Measured: -cellZones also splits on connectivity and
        # then abandons the zone names, giving 11 regions called domain0..domain10 where
        # -cellZonesOnly gives exactly the Physical Volumes, under their own names.
        Stage("splitMeshRegions", ("splitMeshRegions", "-cellZonesOnly", "-overwrite"),
              log="log.split"),
    ]
    # THE LAYERS, ONE PASS PER FLUID REGION, AFTER THE SPLIT. `castellatedMesh false; snap
    # false; addLayers true;` on a mesh that is already built, so the pass does nothing but
    # extrude the region's own interface patch - which `splitMeshRegions` names
    # `<region>_to_<containing material>`. This is the route the sweep measured working: 4 graded
    # layers, 100% extrusion, all-hex, Mesh OK, interface area unchanged to 2.5e-7%.
    #
    # The containing material gets no layers. Layers belong on the fluid side of a conjugate
    # interface, and extruding both sides of a conformal pair is how a conformal pair stops being
    # one.
    for zone in want_layers:
        # `system/<region>/snappyHexMeshDict`, AND NO `-dict`. Measured: with `-region fluid` and
        # `-dict system/snappyHexMeshDict.layers.fluid` OpenFOAM resolved the path under the
        # REGION's own system directory and died on `cannot find file
        # "/case/system/fluid/snappyHexMeshDict.layers.fluid"`. A region's dicts live in
        # `system/<region>/`, so putting it there needs no flag at all.
        out.append(Stage(
            f"addLayers.{zone}",
            ("snappyHexMesh", "-overwrite", "-region", zone),
            f"{zone}/snappyHexMeshDict",
            dicts.add_layers_only(plan, patch=f"{zone}_to_{solid_zone}", layers=layers,
                                  region=zone,
                                  **({} if layer_final_fraction is None
                                     else {"final_fraction": layer_final_fraction}),
                                  **({} if layer_min_fraction is None
                                     else {"min_fraction": layer_min_fraction})),
            log=f"log.addLayers.{zone}"))
    # ONE PER DELIVERED REGION, by name. `-allRegions` reads constant/regionProperties, which this
    # chain does not write, so it warned once and checked the pre-split root mesh instead - see
    # the module docstring. `-region <name>` cannot fall back to anything.
    for region in [z for _, z in pairs] + [solid_zone]:
        out.append(Stage(f"checkMesh.{region}",
                         ("checkMesh", "-constant", "-region", region),
                         log=f"log.checkMesh.{region}"))
    # EVERY ZONE THE PRE-SNAP STAGE BUILDS AND NOT ONE PER MATERIAL. A multi-zone plan also gets a
    # faceZone per PAIR of zoned materials (`dicts.pre_snap_zone_names`), and a zone this constraint
    # does not name FOAM-FATALs the snap at `meshRefinementBaffles.C:937` as soon as one of its
    # faces lands on a processor boundary. The two lists came from two expressions and this is the
    # one function that answers it.
    return _parallelise(out, ranks,
                       face_zones=(dicts.pre_snap_zone_names(pairs, solid_zone)
                                   if plan.baffled else ()))



#: The stage that puts the mesh back together on one core, and the name the runner watches for so
#: it can drop the decomposed copy before the export stages need the disk.
RECONSTRUCT_STAGE = "reconstructParMesh"

#: The two stages that can be the LAST one to touch the faceZones before the snap opens them: the
#: stage that fills the zone, and the redistribution that then moves its faces between ranks. The
#: runner reads the zone sizes after each, because what the snap was asked to baffle is whatever the
#: later of the two left behind - and measured, THE REDISTRIBUTION IS WHAT CHANGES THE COUNT. At 8
#: ranks on the one-zone arm the decomposed files hold 37,215 after the zone stage (the same figure
#: topoSet prints) and 35,541 after `redistributePar`, which is what snappy baffles: the
#: `preserveFaceZones` constraint puts owner and neighbour of every zone face on one rank, so the
#: faces that were counted once per processor side stop being double-counted. `redistributePar`
#: prints no zone size, so that 35,541 exists in no log - see `face_zones`.
PRE_SNAP_STAGE = "preSnapZones"
REDISTRIBUTE_STAGE = "redistributePar"

#: The SECOND decomposition dictionary, the one `redistributePar` reads on a baffled plan. Separate
#: from `decomposeParDict` because `decomposePar` runs before the faceZone exists and must not
#: carry a constraint naming a zone that is not there yet - see `_parallelise`.
PRESERVE_ZONES_DICT = "decomposeParDict.pfz"

#: The split's own stage name. The runner watches for it because of WHAT THE PARALLEL SPLIT LEAVES
#: BEHIND: `splitMeshRegions` writes each region's `system/<region>` dictionaries beside the mesh it
#: split, so run decomposed they land in `processor0/system/<region>` and NOT at the case root. The
#: merged case then has `constant/fluid/polyMesh` and no `system/fluid/fvSchemes`, and the next
#: command to open that region dies on the missing file. Measured in the mesh image, both arms on
#: one geometry: `checkMesh -constant -region fluid` and `foamToVTK -constant -noZero
#: -noFaceZones -allRegions` (the review's own argv) each exit 1 with
#: `cannot find file "<case>/system/fluid/fvSchemes"`, leaving VTK/fluid and VTK/solid empty, while
#: the SAME export on the SAME geometry exits 0 with a serial split. `reconstructParMesh -region`
#: does not create them: it exits 0 without ever needing them.
#:
#: The sibling cfmesh_conjugate route hit this first and fixes it the same way, with a stage of its
#: own (`conjugate.REGION_DICTS`, "cp -rn processor0/system/. system/"). Here the runner does the
#: copy in Python, this engine's stages being argv and not shell, and it NEVER CLOBBERS - the root
#: copy wins, exactly as that `-n` does.
SPLIT_STAGE = "splitMeshRegions"


def _region_of(st: Stage) -> str:
    """The region a `-region <name>` stage names, or "". """
    a = list(st.argv)
    for i, tok in enumerate(a[:-1]):
        if tok == "-region":
            return str(a[i + 1])
    return ""


def _parallelise(chain: list[Stage], ranks: int, *,
                 face_zones: tuple[str, ...] = ()) -> list[Stage]:
    """WHAT RUNS WIDE. Everything from blockMesh to the last `checkMesh` runs under mpirun, and the
    mesh is put back together LAST, once per delivered region.

    Job e98d484a built the plate on 8 of a 32-core VM's cores for 5.0 h. Corintis require the mesh
    in under an hour, two hours absolute.

    MEASURED, on a shrunken copy of this chain from the real plan, in the mesh image, 8 ranks
    against the same case serially:

        snappyHexMesh                 991 s -> 158 s
        zones (topoSet)                39 s ->   9 s
        splitMeshRegions               62 s ->  10 s
        checkMesh, both regions        51 s ->  10 s  (5 s + 5 s)
        the merge                      60 s ->  65 s  (two regions, 32 s + 33 s)
                                     -------    -----
        everything after the snap     212 s ->  94 s   2.26x

    and the mesh is the SAME MESH: 1,095,701 fluid and 1,032,003 solid cells either way, 852 fluid
    regions either way, and - the check that actually matters - an interface of exactly 419,897
    faces on BOTH sides in BOTH arms.

    THE TAIL USED TO BE SERIAL HERE AND THAT WAS MY MISTAKE, not a measured constraint. An earlier
    arm had `checkMesh` exit 1 on both regions after a parallel zones+split and I read that as the
    split breaking the mesh. Re-run from the real decomposed state it exits 0, Mesh OK on the
    fluid; the earlier failure was that harness's own per-region reconstruct leaving a partial
    polyMesh, which is what `REQUIRED_POLYMESH` in `runner` now refuses.

    So `splitMeshRegions -cellZonesOnly` run decomposed writes the regions into the processor dirs
    with `fluid_to_solid`/`solid_to_fluid` as `mappedWall` and the rank boundaries as ordinary
    `processor` patches, and `reconstructParMesh -constant -region <name>` then merges one region
    at a time, leaving ZERO processor patches and the interface intact.

    WHAT IS NOT PARALLELISED AND WHY. `blockMesh` builds the background before there is anything to
    decompose. `surfaceFeatureExtract` reads an STL and writes edges; it never opens the mesh.
    `redistributePar` goes immediately BEFORE the snap because the refinement is local to the
    plan's fine box, so whatever balance the first decomposition had is gone by the last halving -
    measured at `unbalance:1.94`, against 0.010 with it.

    THAT 1.94 IS WORSE THAN THIS USED TO SAY. The line here read "caps an 8-rank speedup near 4.1x",
    which is 8/1.94 and reads OpenFOAM's `unbalance` as max/average. It is not: it is the largest
    |1 - nCells/average| over the ranks. Verified to ten decimals on the delivered run, which
    happens to be decided by its MINIMUM rank rather than its maximum -
    `log.redistributePar:143` gives `Max number of cells = 8749210 (0.981117249779% above average
    8664204)`, a deviation of 0.0098111725, while processor 3 at `log.redistributePar:92` holds
    8,577,562 for a deviation of 0.0099999954, and `log.snappyHexMesh:79` prints
    `unbalance:0.0099999953833`. The larger of the two, to every digit printed.

    So an unbalance of 1.94 means the worst rank carries 2.94x the average, and the cap on an
    8-rank speedup is 8/2.94 = 2.72x, not 4.1x. The arithmetic matters because it is the figure any
    second `redistributePar` in the ladder would be justified by, and it was understating the
    imbalance by half a rank. `reconstructParMesh` stays serial because it beats the parallel alternative: 60 s against
    `redistributePar -reconstruct`'s 78 s on the same decomposed mesh.

    TWO ARRANGEMENTS, AND WHEN THE OTHER ONE IS TAKEN. A plan that asks for layers puts
    `addLayers.<region>` stages after the split, and those run snappyHexMesh on ONE SPLIT REGION
    with a dictionary written for a whole mesh; nothing here has measured them decomposed. The
    same goes for a chain this cannot find the delivered region names in. In either case the mesh
    is merged BEFORE the tail and the tail runs on one core exactly as it did, which is slower and
    is known to work.

    `ranks` below 2 returns the chain untouched, so the serial route stays byte-identical.
    """
    from meshpipeline.engines.bodyfit import dicts  # local, as `stages` imports it

    if int(ranks) < 2:
        return chain
    snap_at = next((i for i, s in enumerate(chain) if s.name == "snappyHexMesh"), -1)
    if snap_at < 1 or chain[0].name != "blockMesh":
        # a chain shaped differently from the one this was written against is not one to guess at
        return chain

    out: list[Stage] = [chain[0]]
    out.append(Stage("decomposePar", ("decomposePar", "-force"),
                     "decomposeParDict", dicts.decompose_par(ranks),
                     log="log.decomposePar"))
    for st in chain[1:snap_at + 1]:
        tool = st.argv[0] if st.argv else ""
        if st.name == "snappyHexMesh":
            # A BAFFLED PLAN REDISTRIBUTES WITH `preserveFaceZones` OR THE ROUTE IS DEAD AT 8
            # RANKS. A faceZone face that straddles a processor boundary cannot be baffled, and
            # snappy does not warn - it FOAM-FATALs at `meshRefinementBaffles.C:937`, "Had 2815
            # baffles to create but encountered 2667 slave faces originating from patcheable
            # faces", measured on this part. The constraint goes on THIS stage and not on
            # `decomposePar` above, because the zone does not exist yet when that one runs: the
            # ladder is decomposed first, `preSnapZones` builds the zone decomposed, and this is
            # the first decomposition that has anything to preserve. With it the log prints
            # `Selecting decompositionConstraint preserveFaceZones` and snappy prints the SERIAL
            # baffle count, exactly.
            #
            # `-decomposeParDict` and a file of its own, rather than overwriting the one
            # `decomposePar` read: a stage owns one dictionary here, and the two decompositions
            # genuinely differ.
            if face_zones:
                out.append(Stage(
                    REDISTRIBUTE_STAGE,
                    ("redistributePar", "-overwrite",
                     "-decomposeParDict", f"system/{PRESERVE_ZONES_DICT}"),
                    PRESERVE_ZONES_DICT,
                    dicts.decompose_par(ranks, preserve_face_zones=face_zones),
                    log="log.redistributePar", ranks=ranks))
            else:
                out.append(Stage(REDISTRIBUTE_STAGE, ("redistributePar", "-overwrite"),
                                 log="log.redistributePar", ranks=ranks))
            out.append(replace(st, ranks=ranks))
        elif tool in ("topoSet", "refineMesh"):
            out.append(replace(st, ranks=ranks))
        else:
            out.append(st)

    tail = list(chain[snap_at + 1:])
    regions = [r for r in (_region_of(s) for s in tail if s.argv and s.argv[0] == "checkMesh") if r]
    # A TAIL THIS DOES NOT RECOGNISE GETS THE ARRANGEMENT THAT IS KNOWN TO WORK. Only these three
    # tools have been measured in the decomposed tail, and only their order is reasoned about
    # below; a stage this has never seen might need the merged mesh, and the old arrangement gives
    # it one.
    known = all(st.argv and st.argv[0] in ("topoSet", "splitMeshRegions", "checkMesh")
                for st in tail)
    if not regions or not known or any(s.name.startswith("addLayers") for s in tail):
        out.append(Stage(RECONSTRUCT_STAGE, ("reconstructParMesh", "-constant"),
                         log="log.reconstructParMesh"))
        return out + tail

    for st in tail:
        if st.argv[0] in ("topoSet", "splitMeshRegions"):
            out.append(replace(st, ranks=ranks))
    # ONE MERGE PER DELIVERED REGION. Each leaves no processor patch behind, and the runner proves
    # it against REQUIRED_POLYMESH before dropping the decomposed copy, which is the only way back.
    for r in regions:
        out.append(Stage(f"{RECONSTRUCT_STAGE}.{r}",
                         ("reconstructParMesh", "-constant", "-region", r),
                         log=f"log.reconstructParMesh.{r}"))
    # AND THE CHECK GOES AFTER THE MERGE, ON ONE CORE, BECAUSE IT HAS TO READ THE FILES THAT ARE
    # DELIVERED. Running it decomposed before the merge is faster and was my first arrangement, and
    # it is wrong: it reads `processor*/constant/<r>/polyMesh` and the merge then WRITES
    # `constant/<r>/polyMesh`, so every `Mesh OK` on record would describe a mesh that a different
    # tool subsequently rebuilt. Nothing downstream would catch it - the runner's post-merge test is
    # five FILE NAMES, its serial re-check only fires when the chain left no log, and the two
    # measurements that do run read the interface patch and the fin band, not cell volumes or face
    # pyramids anywhere else. A merge that stitched one rank boundary wrongly would be published
    # `checkmesh_ok`. This costs the tail's cheapest stage its speedup and buys an instrument on
    # the artifact; the old arrangement paid the same serial check.
    for st in tail:
        if st.argv[0] == "checkMesh":
            out.append(st)
    return out


# --------------------------------------------------------------------- reading the verdicts --
#: `Created N baffles in = T s`, which is the one line that says the pre-snap faceZone was not
#: empty. A baffled run that prints `Created 0 baffles` is the delivered staircase again, and
#: nothing else in this log would say so: the snap still exits 0 and still reports the same cell
#: count in and out, because that is what a no-op looks like.
_BAFFLES = re.compile(r"Created (\d+) baffles")

#: `Moving mesh using displacement scaling`, printed once per MESH-WIDE MOTION PASS. The pass count
#: is the scaling law the body-fitted price rests on - 288 passes on every baffled arm that was
#: built against 18 on the control, invariant over two baffle counts and three rank counts
#: (`plan.BAFFLED_SNAP_MOTION_PASSES`) - and a pass costs per-CELL time, not per-baffle time. It is
#: counted here so `gates.gate_snap` can hold a real run against the measurement the projection
#: used, rather than leaving that projection unfalsifiable until someone re-runs the whole pair.
_MOTION_PASS = re.compile(r"Moving mesh using displacement scaling")

#: The parallel failure this route dies on without `preserveFaceZones`, read so a refusal can name
#: its own cause instead of a line number. From `meshRefinementBaffles.C:937`.
_BAFFLE_SPLIT = re.compile(
    r"Had (\d+) baffles to create but encountered (\d+) slave faces")

_SNAPPED = re.compile(r"Snapped mesh\s*:\s*cells:(\d+)")
_LAYERED = re.compile(r"Layer mesh\s*:\s*cells:(\d+)")
#: Always written, by a snap pass and by a layers-only pass alike, which is why the layers-only
#: verdict compares against this rather than against `Snapped mesh`.
_CELLS_IN = re.compile(r"Initial mesh\s*:\s*cells:(\d+)")
_FINISHED = re.compile(r"Finished meshing (without any errors|with (\d+) illegal faces)")
_ZONE = re.compile(r"([A-Za-z_]\w*)\s*\{[^}]*?cellLabels\s+List<label>\s*(\d+)", re.S)
#: The same shape for a `faceZones` file, which is what says how many baffles were ASKED for.
_FACE_ZONE = re.compile(r"([A-Za-z_]\w*)\s*\{[^}]*?faceLabels\s+List<label>\s*(\d+)", re.S)
_REGIONS = re.compile(r"Number of regions:(\d+)")
#: checkMesh's OWN region count, which is a different question and a different spelling from the
#: one above: `   *Number of regions: 3`, flagged with an asterisk and separated by a space, which
#: `_REGIONS` (log.split's `Number of regions:2`) cannot match. See `mesh_pieces`.
_CHECK_REGIONS = re.compile(r"^\s*\*?Number of regions:\s*(\d+)", re.M)
#: The size of each of those pieces, written by checkMesh directly under the count whenever there
#: is more than one: `  <<Writing region 0 with 35244229 cells to cellSet region0`.
_PIECE_ROW = re.compile(r"^\s*<<Writing region (\d+) with (\d+) cells", re.M)
#: The region's own cell total out of checkMesh's `Mesh stats` block, which the per-piece counts
#: have to sum to for this reader to have seen all of them.
_CHECK_CELLS = re.compile(r"^\s*cells:\s*(\d+)", re.M)
#: The count snappy prints for the mesh it was HANDED, before a single point moves. Measured on
#: job 743e489f: `Detected 4381369 illegal faces` at line 148, the same figure the final line
#: carries at line 1307, so on that run the snap neither created nor removed one of them.
_DETECTED = re.compile(r"Detected (\d+) illegal faces")
#: The head of snappy's own per-check breakdown, printed for the initial mesh, after every mesh
#: move, and for the final mesh - 20 times on job 743e489f. The LAST one describes the mesh that
#: was written, which is why every reader here takes the last and not the first.
_ERROR_HEAD = "Checking faces in error :"
#: One row of that block: an indented label, a colon, a count. The block ends at the first line
#: that does not match, which is `Finished meshing ...`, `Detected ...` or `Successfully moved
#: mesh` depending on which of the 20 blocks it is.
_ERROR_ROW = re.compile(r"^[ \t]+(\S.*?)\s*:\s*(\d+)\s*$")

#: snappy's prose for each check, and the key this module reports it under. The printed label
#: carries the THRESHOLD, which varies with the mesh (`face pyramid volume < 1.06e-17` on job
#: 743e489f, `< 1e-15` on bf2), so the match is on the part of the label that does not move.
#:
#: NAMES, NOT A CAPTION. `Finished meshing with N illegal faces (concave, zero area or negative
#: cell pyramid volume)` is hard-coded text that names three of these nine checks whatever fired:
#: on job 743e489f those three account for 0 of 4,381,369 faces. The block above it is the
#: diagnosis and this table is how it is read.
FACES_IN_ERROR_CHECKS: tuple[tuple[str, str], ...] = (
    ("non-orthogonality", "non_orthogonality"),
    ("face pyramid volume", "face_pyramid_volume"),
    ("face-decomposition tet quality", "tet_quality"),
    ("concavity", "concavity"),
    ("skewness", "skewness"),
    ("interpolation weights", "interpolation_weights"),
    ("volume ratio of neighbour cells", "volume_ratio"),
    ("face twist", "face_twist"),
    ("determinant", "determinant"),
)


def faces_in_error(log: str) -> dict:
    """snappyHexMesh's own per-check breakdown of its illegal-face total, off the LAST block.

    THE BLOCK IS PRINTED MORE THAN ONCE AND THE FIRST ONE IS A DIFFERENT MESH. Job 743e489f prints
    it 20 times: once for the initial mesh (line 138), once after each mesh move, and once for the
    final mesh (line 1296). Taking the first would describe the mesh handed TO snappy - which on
    that run is the same arithmetic, and on a run where the snap broke something would be the one
    block that cannot see it.

    Returns `counts` keyed by `FACES_IN_ERROR_CHECKS`, `unnamed` for any row whose label this
    table does not know, and `total` as the SUM of every row of the block, named and unnamed. The
    caller compares that sum against the caption's own total: a block parsed wrong is worse than a
    block not parsed, so the sum is evidence that this reader saw what snappy printed and not a
    subset of it. `counts` is None when the log has no such block at all, with `why` saying so.
    """
    cut = log.rfind(_ERROR_HEAD)
    if cut < 0:
        return {"counts": None, "unnamed": {}, "total": None,
                "why": "the log carries no 'Checking faces in error :' block, so snappy printed "
                       "no per-check breakdown to read"}
    counts: dict[str, int] = {}
    unnamed: dict[str, int] = {}
    for line in log[cut:].splitlines()[1:]:
        m = _ERROR_ROW.match(line)
        if not m:
            break
        label, n = m.group(1), int(m.group(2))
        key = next((k for needle, k in FACES_IN_ERROR_CHECKS if needle in label), None)
        if key is None:
            unnamed[label] = unnamed.get(label, 0) + n
        else:
            counts[key] = counts.get(key, 0) + n
    if not counts and not unnamed:
        return {"counts": None, "unnamed": {}, "total": None,
                "why": "the log's 'Checking faces in error :' block carries no readable row, so "
                       "there is no breakdown to judge the caption's total against"}
    return {"counts": counts, "unnamed": unnamed,
            "total": sum(counts.values()) + sum(unnamed.values()), "why": ""}


def snappy_verdict(log: str) -> dict:
    """What the snap actually did, off the FINAL `Finished meshing ...` line and nothing else.

    `illegal` is None when the log carries no final line at all, which is a stage that died rather
    than one that passed. That distinction is the point: a missing verdict is not a clean verdict.

    `illegal` IS UNCHANGED AND STAYS UNCHANGED - it is the caption's total, read exactly as it was
    before, because `sandbox/result_limits`, `finalize` and three devtools engines read this dict.
    What is new beside it is the per-check breakdown the caption is a lossy summary OF
    (`faces_in_error`, `faces_in_error_unnamed`, `faces_in_error_sum`, `faces_in_error_why`) and
    the count snappy reported for the mesh it was HANDED (`illegal_before_snap`). `gates.gate_snap`
    is what judges them; nothing here decides anything.
    """
    finals = _FINISHED.findall(log)
    snapped = _SNAPPED.findall(log)
    layered = _LAYERED.findall(log)
    block = faces_in_error(log)
    detected = _DETECTED.search(log)
    baf = _BAFFLES.findall(log)
    split_fatal = _BAFFLE_SPLIT.search(log)
    breakdown = {
        # HOW MANY FACES THE SNAP HAD TO ATTRACT, which on this route is the difference between a
        # body-fitted wall and the staircase that was delivered as one. None when the line is
        # absent (every run before the pre-snap faceZone existed); 0 when the zone was there and
        # empty, which is the no-op the delivered plate was.
        "baffles": int(baf[-1]) if baf else None,
        # THE PARALLEL FAILURE, NAMED. Without `preserveFaceZones` on the redistribution an
        # interface face lands on a processor boundary and snappy FOAM-FATALs at
        # `meshRefinementBaffles.C:937`. The pair is (baffles wanted, slave faces met).
        "baffle_split": (int(split_fatal.group(1)), int(split_fatal.group(2)))
                        if split_fatal else None,
        # HOW MANY MESH-WIDE MOTION PASSES THIS SNAP TOOK. None when the log carries no such line
        # at all - a stage that died before the morph loop - and 0 is not a shape this snap writes.
        "motion_passes": len(_MOTION_PASS.findall(log)) or None,
        "faces_in_error": block["counts"],
        "faces_in_error_unnamed": block["unnamed"],
        "faces_in_error_sum": block["total"],
        "faces_in_error_why": block["why"],
        # THE FIRST ONE, deliberately: `Detected N illegal faces` is printed for the initial mesh,
        # so this is the count that was already there before the snap moved anything.
        "illegal_before_snap": int(detected.group(1)) if detected else None,
    }
    if not finals:
        why = ("the log carries no final 'Finished meshing ...' line, so this stage did not reach "
               "a verdict. A missing verdict is not a clean one.")
        if split_fatal:
            why += (f" It died baffling the interface: {split_fatal.group(1)} baffles wanted and "
                    f"{split_fatal.group(2)} slave faces met, which is a faceZone face sitting on "
                    f"a processor boundary. The redistribution needs the `preserveFaceZones` "
                    f"constraint - see `native.PRESERVE_ZONES_DICT`.")
        return {"finished": False, "illegal": None, "snapped_cells": None, "layer_cells": None,
                **breakdown, "why": why}
    kind, count = finals[-1]
    return {
        "finished": True,
        "illegal": 0 if kind == "without any errors" else int(count),
        "snapped_cells": int(snapped[-1]) if snapped else None,
        "layer_cells": int(layered[-1]) if layered else None,
        **breakdown,
        "why": "",
    }


def layers_were_added(log: str) -> tuple[bool, str]:
    """Did the layer pass add any cells at all.

    Measured on this geometry: a pre-split layer pass on the faceZone reported
    `Layers added in = 0.61 s` and `Finished meshing without any errors` while the cell count went
    281,216 -> 281,216. Zero cells added, exit code 0, no error anywhere. So the only honest test
    is that `Layer mesh : cells:` is STRICTLY GREATER than `Snapped mesh : cells:`.
    """
    v = snappy_verdict(log)
    snapped, layered = v["snapped_cells"], v["layer_cells"]
    if layered is None:
        return False, "the log has no 'Layer mesh : cells:' line, so no layer pass ran"
    if snapped is None:
        return False, "the log has no 'Snapped mesh : cells:' line to compare against"
    if layered <= snapped:
        return False, (f"the layer pass added {layered - snapped} cells "
                       f"({snapped:,} -> {layered:,}), so it did nothing. This exits 0 and prints "
                       f"no error on this geometry, which is why the count is the test")
    return True, ""


def layers_only_verdict(log: str) -> tuple[bool, str]:
    """Did a POST-SPLIT layers-only pass add any cells. Its log has no snap to compare against.

    `layers_were_added` reads `Snapped mesh : cells:` against `Layer mesh : cells:`, and a pass
    with `snap false` never writes the first. The line that is always there is `Initial mesh :
    cells:N`, read out of the snap log of this very case, so that is what the layer count is
    compared against.

    A missing `Layer mesh` line is NOT a pass. Measured on the first run of this path: the stage
    died on a dict path and the whole chain still exited 0, so the only thing that distinguishes
    "added no layers" from "never ran" is reading the log.
    """
    if "FOAM FATAL" in log:
        bad = [ln.strip() for ln in log.splitlines() if ln.strip()][-6:]
        for i, ln in enumerate(log.splitlines()):
            if "FOAM FATAL" in ln:
                bad = [x.strip() for x in log.splitlines()[i + 1:i + 3] if x.strip()]
                break
        return False, "the layer pass died: " + " ".join(bad)[:200]
    before = _CELLS_IN.findall(log)
    after = _LAYERED.findall(log)
    if not after:
        return False, ("the log has no 'Layer mesh : cells:' line, so the layer pass did not "
                       "reach the end of the shrink-and-add phase")
    if not before:
        return False, ("the log has no cell count to compare against, so whether the pass added "
                       "anything cannot be read")
    a, b = int(before[0]), int(after[-1])
    if b <= a:
        return False, (f"the layer pass added {b - a} cells ({a:,} -> {b:,}), so it did nothing. "
                       f"This exits 0 and prints no error, which is why the count is the test")
    return True, f"{a:,} -> {b:,} cells (+{b - a:,})"


def cell_zones(text: str) -> dict[str, int]:
    """Per-zone cell counts out of a `cellZones` file.

    Read the `cellLabels List<label> N` counts and NEVER the `names 2 ( a b )` header: the header
    is present and correct while both zones are empty, and that cost one wrong read.
    """
    return {m.group(1): int(m.group(2)) for m in _ZONE.finditer(text)}


def face_zones(text: str) -> dict[str, int]:
    """Per-zone FACE counts out of a `faceZones` file - the number the snap was ASKED to baffle.

    Same file-not-log rule and same header trap as `cell_zones`: the delivered plate's own
    `faceZones` carried `names 2 ( fluid chip )` in its header with `faceLabels List<label> 0()` in
    both, which is the no-op that was billed as a body-fitted wall.

    AND THE SECOND REASON USED TO BE WRONG, so it is stated as measured. It said reading the log
    instead of the file "would have made a healthy run look 1,674 faces short of itself", because
    `log.topoSet.pre` prints 37,215 on the one-zone arm where the snap went on to create 35,541
    baffles. THE FILE SAYS 37,215 TOO. Measured at 8 ranks on that arm's own chain, snapshotting
    `processor*/constant/polyMesh/faceZones` on both sides of the redistribution
    (/home/rehaan/cust/rbz/fz6):

        after `topoSet -dict topoSetDict.pre`     files sum to 37,215   log prints 37,215
        after `redistributePar` (preserveFaceZones) files sum to 35,541
        then `snappyHexMesh`                        Created 35541 baffles

    So the 1,674 is removed by the REDISTRIBUTION and not by the choice of file over log. Both
    readings count a zone face that straddles a processor boundary once per side; `preserveFaceZones`
    then re-decomposes so owner and neighbour of every zone face land on one rank, the double count
    disappears, and 35,541 is what the snap is handed. Reading the file is still right - for the
    header trap above, and because `redistributePar` prints no zone size at all, so the 35,541 the
    snap actually gets exists in NO log. That is the honest reason: the file is the only place the
    post-redistribution count is written, which is why `runner` reads it after the LATER of the two
    stages (`PRE_SNAP_STAGE`, `REDISTRIBUTE_STAGE`).
    """
    return {m.group(1): int(m.group(2)) for m in _FACE_ZONE.finditer(text)}


def baffles_expected(verdict: dict, zone_faces: dict, asked_for=()) -> dict:
    """`verdict` with what the snap was ASKED to baffle beside what it reported doing.

    WHY THIS EXISTS. `Created 27603 baffles` was recorded with NOTHING TO COMPARE IT AGAINST, so an
    under-filled faceZone was indistinguishable from a healthy run - the same shape as the defect
    the baffle recipe was written to fix, where the snap reported attracting `0 of 0 points` and
    exited 0.

    TWO THINGS ARE CARRIED, because the face count alone does NOT catch the defect that prompted
    this. On the under-baffled two-zone arm the snap created 27,603 baffles and the faceZones file
    holds exactly 27,603: the count agreed with itself while 11,697 faces of the fluid's interface
    were in no zone at all. So `asked_for` is the list of zone NAMES
    (`dicts.pre_snap_zone_names`, one per interface between two materials, the same list that goes
    to `preserveFaceZones`) and a name that is not in the mesh is reported as missing. The face
    count then catches the other half: every face of every faceZone becomes a baffle, measured to
    the face on both arms (35,541 zone faces and `Created 35541 baffles` on the one-zone arm,
    27,603 and `Created 27603 baffles` on the two-zone one).

    `baffles_expected` is None when no `faceZones` was read at all, which is evidence that is
    missing rather than a verdict - `gates.gate_snap` says so in those words. Zone counts of zero
    are NOT missing: that is the declared-and-empty zone, which is both the delivered staircase's
    own shape and the legitimate shape of a pair zone between two materials that do not touch, so
    it has to reach the gate as a 0 and be judged there.
    """
    out = dict(verdict)
    rows = {str(k): int(n) for k, n in dict(zone_faces or {}).items()
            if not isinstance(n, bool) and str(k) != "why"}
    out["baffle_zone_faces"] = rows
    out["baffles_expected"] = sum(rows.values()) if rows else None
    out["baffle_zones_missing"] = [str(z) for z in asked_for if str(z) not in rows]
    # THE NAMES THAT WERE ASKED FOR, AND NOT ONLY THE ONES THAT WENT MISSING. Empty on a plan that
    # is not baffled, non-empty on one that is, and that is the ONLY thing on this verdict that
    # tells the two apart - which `gates._baffle_shortfall` needs, because the shape that cost this
    # project a 2,103.73 s no-op snap is zones that are all PRESENT and all EMPTY. Judged on
    # `missing` alone that shape is invisible: nothing is missing, 0 baffles were created, 0 were
    # asked for, and 0 == 0 passed.
    out["baffle_zones_asked"] = [str(z) for z in asked_for]
    return out


def mesh_pieces(log: str) -> dict:
    """How many SEPARATE, face-disconnected pieces one delivered region came out in, off its own
    `checkMesh -region <name>` log, with each piece's cell count.

    NOT THE SAME COUNT AS `split_verdict`'S, and that is the whole reason this reader exists.
    `splitMeshRegions` counts cellZONES (`Number of regions:2` on job 743e489f, which is what the
    deliverable asked for and what `gate_split` judges); checkMesh counts FACE CONNECTIVITY inside
    one of those regions and prints a different number for the same mesh. On job 743e489f:

        log.checkMesh.fluid:62   *Number of regions: 3
        log.checkMesh.solid:68   *Number of regions: 2
        log.split:44              Number of regions:2

    AND THE REGEX IS A DIFFERENT ONE TOO. `_REGIONS` above requires a digit immediately after the
    colon, which is log.split's spelling (`Number of regions:2`); checkMesh writes
    `   *Number of regions: 3` with a leading asterisk and a space, which that pattern does not
    match at all. One reader for both would have returned None here and been read as "no count".

    THE PER-PIECE CELL COUNTS ARE THE EVIDENCE, not the count on its own: checkMesh writes them
    immediately underneath, and on job 743e489f they are what say WHICH pieces these are -
    35,244,229 + 9,159 + 1 for the fluid, where the 9,159 are coarse background cells of
    1.6356e-10 m3 each (= 1,498.0 mm3, the CAD's own 1,496.8 mm3 outlet bore to 0.08%) and the
    third piece is a SINGLE cell. `cells_sum` against `region_cells` is the parse check, exactly as
    `faces_in_error`'s sum is against the caption: both regions of that job sum to their own
    `cells:` line exactly (35,253,389 and 34,060,243).

    Everything here is None/empty with a `why` when the log does not carry it; a count that cannot
    be read is evidence that is missing, never a verdict.
    """
    m = _CHECK_REGIONS.search(log)
    rows = [(int(a), int(b)) for a, b in _PIECE_ROW.findall(log)]
    tot = _CHECK_CELLS.search(log)
    cells = [n for _i, n in sorted(rows)]
    pieces = int(m.group(1)) if m else None
    why = ""
    if pieces is None:
        why = ("the checkMesh log carries no 'Number of regions:' line, so how many separate "
               "pieces this region came out in was not reported")
    elif pieces > 1 and not cells:
        why = ("checkMesh reported the piece count but none of its '<<Writing region N with M "
               "cells' lines, so how big each piece is was not reported")
    return {"pieces": pieces, "cells": cells, "why": why,
            "cells_sum": sum(cells) if cells else None,
            "region_cells": int(tot.group(1)) if tot else None}


def split_verdict(log: str) -> dict:
    """How many regions the split produced, and whether it refused."""
    m = _REGIONS.search(log)
    if "Only one region" in log:
        return {"regions": 1, "why": "splitMeshRegions found one region and did nothing, so the "
                                     "zones were not formed"}
    if not m:
        return {"regions": None, "why": "the split log carries no 'Number of regions:' line"}
    return {"regions": int(m.group(1)), "why": ""}
