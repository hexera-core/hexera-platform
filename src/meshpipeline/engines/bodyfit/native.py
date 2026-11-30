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
    checkMesh -constant -allRegions      the verdict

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


def stages(plan: Plan, *, surface: str, fluid_zone: str, solid_zone: str,
           inside_solid: tuple[float, float, float], layers: int = 0) -> list[Stage]:
    """The whole chain for one plan, in order, with every dictionary already rendered.

    The refinements are emitted one axis at a time and in DESCENDING halving count, so the axis
    that needs the most work is done first. The cellSet is recreated before every refinement
    because refineMesh renumbers the cells it splits, which invalidates the set it was built from -
    a set reused across two refinements refines the wrong cells and nothing says so.
    """
    from meshpipeline.engines.bodyfit import dicts

    out: list[Stage] = [
        Stage("blockMesh", ("blockMesh",), "blockMeshDict", dicts.block_mesh(plan)),
    ]
    order = sorted(range(3), key=lambda i: -plan.axes[i].halvings)
    step = 0
    for i in order:
        for _ in range(plan.axes[i].halvings):
            step += 1
            out.append(Stage(f"topoSet{step}", ("topoSet", "-dict", "system/topoSetDict.fine"),
                             "topoSetDict.fine", dicts.box_to_cell_set(plan.fine, name="fine"),
                             log=f"log.topoSet.{step}"))
            out.append(Stage(
                f"refine{step}",
                ("refineMesh", "-dict", f"system/refineMeshDict.{plan.axes[i].name}", "-overwrite"),
                f"refineMeshDict.{plan.axes[i].name}",
                dicts.refine_one_axis(i, cell_set="fine"),
                log=f"log.refineMesh.{step}.{plan.axes[i].name}"))
    out += [
        Stage("surfaceFeatureExtract", ("surfaceFeatureExtract",),
              "surfaceFeatureExtractDict", dicts.feature_extract(surface)),
        Stage("snappyHexMesh", ("snappyHexMesh", "-overwrite"), "snappyHexMeshDict",
              dicts.snappy(plan, surface=surface, zone=fluid_zone, inside_solid=inside_solid,
                           layers=layers,
                           layer_patch=f"{fluid_zone}_to_{solid_zone}" if layers else "")),
        Stage("complement", ("topoSet", "-dict", "system/topoSetDict.complement"),
              "topoSetDict.complement", dicts.complement_zone(fluid_zone, solid_zone),
              log="log.topoSet.complement"),
        # -cellZonesOnly, NOT -cellZones. Measured: -cellZones also splits on connectivity and
        # then abandons the zone names, giving 11 regions called domain0..domain10 where
        # -cellZonesOnly gives exactly the Physical Volumes, under their own names.
        Stage("splitMeshRegions", ("splitMeshRegions", "-cellZonesOnly", "-overwrite"),
              log="log.split"),
        Stage("checkMesh", ("checkMesh", "-constant", "-allRegions")),
    ]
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
