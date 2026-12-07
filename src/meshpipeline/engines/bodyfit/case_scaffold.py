# Responsibility: Lay out the OpenFOAM case directory a body-fitted run meshes into.
# Boundaries: structure only. The run writes blockMeshDict, the refinement dicts, snappyHexMeshDict and each region's polyMesh.
from __future__ import annotations

from pathlib import Path


def write_case_skeleton(workspace) -> None:
    """The system/ dictionaries every OpenFOAM utility in this chain reads before doing anything.

    blockMesh, topoSet, refineMesh, surfaceFeatureExtract, snappyHexMesh, splitMeshRegions and
    checkMesh are all OpenFOAM applications and every one of them opens controlDict first. A
    body-fitted run is seven of those in a row, so the case needs this before the first one starts.

    THE TEXT IS engines/bodyfit/dicts.case_skeleton() AND NOT A SECOND COPY OF IT. The scaffold
    this route needs is not the generic one: `writePrecision` has to be 12, because this part sits
    at x ~ 20 mm with a 7.74 um cell and at OpenFOAM's default 6 digits snappy derives a merge
    distance of 1.97e-11 m and REFUSES TO START. A scaffold written here would be a second answer
    to that, and the one that is wrong fails a 28-hour run at its last stage.
    """
    from meshpipeline.engines.bodyfit.dicts import case_skeleton

    system = Path(workspace) / "system"
    system.mkdir(parents=True, exist_ok=True)
    for name, text in case_skeleton().items():
        (system / name).write_text(text)


__all__ = ["write_case_skeleton"]
