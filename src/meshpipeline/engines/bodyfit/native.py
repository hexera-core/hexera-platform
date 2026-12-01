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
from dataclasses import dataclass

from meshpipeline.engines.bodyfit.plan import Plan

#: The OpenFOAM environment a stage needs before any tool is on PATH at all.
BASHRC = "/usr/lib/openfoam/openfoam2412/etc/bashrc"


@dataclass(frozen=True)
class Stage:
    """One command, the dictionary it needs written first, and the log it writes."""

    name: str
    argv: tuple[str, ...]
    dict_name: str = ""          # key into the dicts this stage consumes, written to system/
    dict_text: str = ""
    log: str = ""

    def log_name(self) -> str:
        return self.log or f"log.{self.name}"


def stages(plan: Plan, *, solid_zone: str,
           inside_solid: tuple[float, float, float],
           surface: str = "", fluid_zone: str = "",
           zoned: tuple[tuple[str, str], ...] = (),
           depth_planes: tuple[float, ...] | None = None,
           castellate: bool = False,
           layers: int = 0) -> list[Stage]:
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
    first_zone = pairs[0][1]
    out += [
        # ONE featureEdge extraction per surface, in one dict: surfaceFeatureExtract reads every
        # entry it is given, and a surface whose corners are not extracted loses the features that
        # decide a channel's width.
        Stage("surfaceFeatureExtract", ("surfaceFeatureExtract",),
              "surfaceFeatureExtractDict",
              "".join(dicts.feature_extract(s) if i == 0 else
                      dicts.feature_extract(s).split("}\n", 1)[1]
                      for i, (s, _) in enumerate(pairs))),
        # THE LAYER ENTRY NAMES THE FACE ZONE, NOT A PATCH. `<fluid>_to_<solid>` does not exist
        # until `splitMeshRegions` makes it, and snappy runs before the split: with that name the
        # layer pass added ZERO layers, exited 0 and printed a warning nothing reads. The faceZone
        # snappy itself writes for a zoned surface carries the zone's name, and the layers dict
        # accepts a faceZone there.
        Stage("snappyHexMesh", ("snappyHexMesh", "-overwrite"), "snappyHexMeshDict",
              dicts.snappy(plan, zoned=pairs, inside_solid=inside_solid, castellate=castellate,
                           layers=layers, layer_patch=first_zone if layers else "")),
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
    # ONE PER DELIVERED REGION, by name. `-allRegions` reads constant/regionProperties, which this
    # chain does not write, so it warned once and checked the pre-split root mesh instead - see
    # the module docstring. `-region <name>` cannot fall back to anything.
    for region in [z for _, z in pairs] + [solid_zone]:
        out.append(Stage(f"checkMesh.{region}",
                         ("checkMesh", "-constant", "-region", region),
                         log=f"log.checkMesh.{region}"))
    return out


# --------------------------------------------------------------------- reading the verdicts --
_SNAPPED = re.compile(r"Snapped mesh\s*:\s*cells:(\d+)")
_LAYERED = re.compile(r"Layer mesh\s*:\s*cells:(\d+)")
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
