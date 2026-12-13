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
           castellate: bool = False,
           layers: int = 0,
           layer_zones: tuple[str, ...] = (),
           layer_final_fraction: float | None = None,
           layer_min_fraction: float | None = None,
           ranks: int = 0) -> list[Stage]:
    """The whole chain for one plan, in order, with every dictionary already rendered.

    `zoned` is a sequence of (surface file, zone name) pairs, one per material that is NOT the
    containing one; `surface` and `fluid_zone` are the one-surface shorthand. `solid_zone` names the
    material that CONTAINS the others and is therefore made by complement, never zoned directly -
    see `dicts.snappy` for why, and `plan.zones_are_separable` for the check.

    The three-region deliverable passes two pairs, which emits one `surfaceFeatureExtract` per
    surface and one `complement` over both zones.

    `depth_planes` names the measured planes the background must land on - the chip interface, the
    coolant floor, its ceiling - and `dicts.block_mesh` then writes one block per band. A single
    block that left the coolant floor 88.5 NANOMETRES off still produced 3.1 um of wall error,
    because the snap drags the misalignment sideways into the adjacent sidewall faces. It DEFAULTS
    TO THE PLAN'S OWN `depth_planes`, because a stack is a different mesh from a uniform
    background - 28.1% more cells on the real plate - and a plan has to price the mesh it becomes.

    `castellate` DEFAULTS TO FALSE, and that is a measured necessity rather than a preference.
    snappy aborts in hexRef8 on a mesh `refineMesh` has left transition cells in, and the trigger -
    `danglingCellRefine` - has no dict control. `refineMesh` is the only source of LOCAL refinement
    here, and every structured alternative costs the tensor product (about 557M cells on this plate
    against 67.8M), so castellation has to go. With it off the zones come from
    `dicts.surface_to_cell_zones` instead of from castellation, and the measured mesh is better in
    every way except one: max non-orthogonality 30.42 against 74.99, average 3.00 against 10.35, a
    wall p99 of 0.958 um that PASSES where the castellated 3.109 fails - and a width CV of exactly
    zero, because it is grid-quantised, where the castellated mesh follows the CAD's own 0.89%.

    The refinements are emitted one axis at a time and in DESCENDING halving count, so the axis
    that needs the most work is done first. The cellSet is recreated before every refinement
    because refineMesh renumbers the cells it splits, which invalidates the set it was built from -
    a set reused across two refinements refines the wrong cells and nothing says so.
    """
    from meshpipeline.engines.bodyfit import dicts

    pairs = tuple(zoned) if zoned else ((surface, fluid_zone),)
    if not all(s and z for s, z in pairs):
        raise ValueError("stages needs at least one (surface, zone) pair")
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
    return _parallelise(out, ranks)



#: The stage that puts the mesh back together on one core, and the name the runner watches for so
#: it can drop the decomposed copy before the export stages need the disk.
RECONSTRUCT_STAGE = "reconstructParMesh"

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


def _parallelise(chain: list[Stage], ranks: int) -> list[Stage]:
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
            out.append(Stage("redistributePar", ("redistributePar", "-overwrite"),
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
_SNAPPED = re.compile(r"Snapped mesh\s*:\s*cells:(\d+)")
_LAYERED = re.compile(r"Layer mesh\s*:\s*cells:(\d+)")
#: Always written, by a snap pass and by a layers-only pass alike, which is why the layers-only
#: verdict compares against this rather than against `Snapped mesh`.
_CELLS_IN = re.compile(r"Initial mesh\s*:\s*cells:(\d+)")
_FINISHED = re.compile(r"Finished meshing (without any errors|with (\d+) illegal faces)")
_ZONE = re.compile(r"([A-Za-z_]\w*)\s*\{[^}]*?cellLabels\s+List<label>\s*(\d+)", re.S)
_REGIONS = re.compile(r"Number of regions:(\d+)")


def snappy_verdict(log: str) -> dict:
    """What the snap actually did, off the FINAL `Finished meshing ...` line and nothing else.

    `illegal` is None when the log carries no final line at all, which is a stage that died rather
    than one that passed. That distinction is the point: a missing verdict is not a clean verdict.
    """
    finals = _FINISHED.findall(log)
    snapped = _SNAPPED.findall(log)
    layered = _LAYERED.findall(log)
    if not finals:
        return {"finished": False, "illegal": None, "snapped_cells": None, "layer_cells": None,
                "why": "the log carries no final 'Finished meshing ...' line, so this stage did "
                       "not reach a verdict. A missing verdict is not a clean one."}
    kind, count = finals[-1]
    return {
        "finished": True,
        "illegal": 0 if kind == "without any errors" else int(count),
        "snapped_cells": int(snapped[-1]) if snapped else None,
        "layer_cells": int(layered[-1]) if layered else None,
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


def split_verdict(log: str) -> dict:
    """How many regions the split produced, and whether it refused."""
    m = _REGIONS.search(log)
    if "Only one region" in log:
        return {"regions": 1, "why": "splitMeshRegions found one region and did nothing, so the "
                                     "zones were not formed"}
    if not m:
        return {"regions": None, "why": "the split log carries no 'Number of regions:' line"}
    return {"regions": int(m.group(1)), "why": ""}
