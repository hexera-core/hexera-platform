# Responsibility: Say what a running mesher is doing now, in plain words, from the logs it is
# writing in its workspace - snappyHexMesh's phases, cfMesh's steps and the OpenFOAM tools around
# them - so a run's live line can say "adding wall layers" instead of only a clock.
# Boundaries: reads the workspace and nothing else. Pure apart from that read; never raises. It
# judges nothing about the mesh: a stage it cannot name is None, and the line keeps its clock.
from __future__ import annotations

import re
from pathlib import Path

#: How much of a log's end is read: a phase header is always near the end while it runs.
_TAIL_BYTES = 96 * 1024
#: Which log is which tool's, and what that tool is doing while it writes it.
_TOOLS: dict[str, tuple[str, str]] = {
    "blockMesh": ("background", "building the background mesh"),
    "surfaceFeatureExtract": ("features", "finding the sharp edges"),
    "surfaceFeatureEdges": ("features", "finding the sharp edges"),
    "decomposePar": ("splitting", "splitting the work across processors"),
    "reconstructParMesh": ("joining", "joining the pieces back together"),
    "mergeMeshes": ("joining", "joining the pieces back together"),
    "createPatch": ("patches", "naming the boundaries"),
    "improveMeshQuality": ("improving", "improving cell quality"),
    "checkMesh": ("checking", "checking the cells"),
    # THE BODY-FITTED CHAIN'S OWN STAGES, which until now left the live line with nothing but a
    # clock for most of the run. MEASURED on the delivered 69,313,632-cell run by mapping each of
    # its 31 logs onto report["seconds"] (the keys differ from the log names: `log.split` is
    # `splitMeshRegions`, `log.refineMesh.8.fine.z` is `refine8`, `log.topoSet.zones` is `zones`):
    #
    #     splitMeshRegions   903.6 s      refine1..8      1,247.0 s
    #     zones (topoSet)    598.2 s      topoSet1..8       133.1 s
    #     redistributePar    492.4 s
    #
    # 3,374.3 s of the 7,625.5 s those stages account for - 44.3% of it, 56 minutes - was a stage
    # this module returned None for, so the customer watching a run that was working normally was
    # shown a clock and no words. The comment on read_stage used to say `log.split` and
    # `log.topoSet.zones` "stay unknown, which is a clock and not a wrong line"; that is true of
    # one pulse and wrong as a share of the run.
    "refineMesh": ("refining", "refining the cells around the passages"),
    "topoSet": ("selecting", "selecting the cells to work on"),
    "split": ("regions", "separating the metal from the coolant"),
    "splitMeshRegions": ("regions", "separating the metal from the coolant"),
    "redistributePar": ("balancing", "spreading the mesh across the processors"),
    "foamToVTK": ("exporting", "exporting the mesh for the viewer"),
    # AND THE PASS AFTER IT, which used to be read as the one before. `engines/bodyfit/review_aids`
    # cuts the review slab in a CHILD process now (SLAB_CLIP_LOG) precisely so this file is written
    # while it works; before that the clip wrote nothing, so `read_stage` kept answering
    # "exporting the mesh for the viewer" off a foamToVTK log that had already finished - job
    # 743e489f, 2026-12-14, 2,273.7 s of it (37.9 min) under a label that was both stale and
    # wrong, on an upload-to-viewer target of about an hour. A clip is not an export and says so.
    # THIS DOES NOT MAKE THE CLIP SHORTER - those 2,273.7 s are still spent, and a name on them is
    # all this line buys. What removes them is the cellSet route (`review_aids._slab_direct`),
    # after which this stage simply does not appear.
    "reviewSlabClip": ("slab", "cutting a slab of the coolant for the viewer"),
    # ...and the post-mesh work, which is the last thing between a finished mesh and the viewer.
    # Named off `<tool>.log` rather than `log.<stage>`, so the tool is the stem's first field.
    "bodyfit": ("measuring", "measuring the mesh"),
    "boundary": ("indexing", "indexing the surfaces for the viewer"),
    "review": ("surface", "building the surface the viewer draws"),
    "return": ("returning", "sending the mesh back"),
}
#: snappyHexMesh's phases, by the headers it prints - the LAST one in the log is the one running.
_SNAPPY = [
    (re.compile(r"^Refinement phase", re.M), "castellating", "refining and cutting the cells (castellating)"),
    (re.compile(r"^(Morphing phase|Snapping phase|Morph iteration)", re.M), "snapping",
     "snapping the cells to the surface"),
    (re.compile(r"^(Shrinking and layer addition phase|Layer addition phase|Layer addition iteration|"
                r"Adding layers|Shrinking and layer addition)", re.M | re.I), "layers", "adding wall layers"),
    (re.compile(r"^Doing final balancing", re.M), "balancing", "finishing up"),
]
#: cfMesh's cartesianMesh, by the lines it prints for each step.
_CFMESH = [
    (re.compile(r"^(Creating octree|Refining boundary|Refining the octree)", re.M | re.I), "octree",
     "building the octree"),
    (re.compile(r"^(Creating polyMesh from octree|Generating mesh|Adding new cells)", re.M | re.I), "cells",
     "making the cells"),
    (re.compile(r"^(Mapping vertices|Mapping mesh|Smoothing mesh surface)", re.M | re.I), "surface",
     "fitting the cells to the surface"),
    (re.compile(r"^(Adding boundary layers|Generating boundary layers|Extruding)", re.M | re.I), "layers",
     "adding wall layers"),
    (re.compile(r"^(Optimising|Optimizing|Improving mesh quality|Untangling)", re.M | re.I), "improving",
     "improving cell quality"),
]


def _tail(path: Path) -> str:
    with path.open("rb") as fh:
        size = fh.seek(0, 2)
        fh.seek(max(0, size - _TAIL_BYTES))
        return fh.read().decode("utf-8", errors="replace")


def _last_of(text: str, patterns) -> tuple[str, str] | None:
    best, at = None, -1
    for rx, key, label in patterns:
        for m in rx.finditer(text):
            if m.start() > at:
                best, at = (key, label), m.start()
    return best


def read_stage(workspace) -> dict | None:
    """The stage the mesher in `workspace` is at now: {"key", "label", "tool"}, from the log
    written most recently; None when there is no log yet, or none this knows."""
    try:
        ws = Path(workspace)
        logs = [p for p in [*ws.glob("*.log"), *ws.glob("*/*.log"),
                            *ws.glob("log.*"), *ws.glob("*/log.*")] if p.is_file()]
        if not logs:
            return None
        newest = max(logs, key=lambda p: p.stat().st_mtime)
        # TWO CONVENTIONS, because engines/bodyfit writes OpenFOAM's own `log.<stage>`
        # (bodyfit/native.Stage.log_name) and not this repository's `<tool>.log`. There the tool
        # is the first dotted field AFTER "log" and never the stem: `Path("log.snappyHexMesh")`
        # has stem "log" and suffix ".snappyHexMesh", so the stem names nothing. Read that way,
        # `log.snappyHexMesh` is snappyHexMesh and `log.checkMesh.fluid` is checkMesh.
        # `log.split`, `log.topoSet.zones` and `log.refineMesh.8.fine.z` USED to fall through here
        # and return None; between them they are 44.3% of that chain's stage time, so they are in
        # `_TOOLS` now with the measurement beside them. A tool still missing from the table is a
        # clock and not a wrong line, which is why the fall-through stays.
        named = newest.name.split(".", 2)[1] if newest.name.startswith("log.") else newest.stem
        tool = named.split("_")[0]
        if tool == "snappyHexMesh":
            found = _last_of(_tail(newest), _SNAPPY)
            key, label = found or ("snappy", "starting snappyHexMesh")
        elif tool == "cartesianMesh":
            found = _last_of(_tail(newest), _CFMESH)
            key, label = found or ("cfmesh", "starting cartesianMesh")
        elif tool == "gmshfea":
            # the FEA mesher notes its step itself (engines/gmsh/fea_adapter.STAGE_FILE)
            import json
            step = json.loads((ws / "fea_stage.json").read_text()) if (ws / "fea_stage.json").exists() else {}
            key, label = str(step.get("key") or "fea"), str(step.get("label") or "starting the FEA mesher")
        elif tool in _TOOLS:
            key, label = _TOOLS[tool]
        else:
            return None
        return {"key": key, "label": label, "tool": tool}
    except Exception:  # noqa: BLE001 - a stage we cannot read is a line with only its clock
        return None


__all__ = ["read_stage"]
