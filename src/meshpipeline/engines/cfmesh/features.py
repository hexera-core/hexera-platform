# Responsibility: Make sure cfMesh's sharp-edge step runs where OpenFOAM is - on the mesh machine when the worker that
# prepares the case has none - and say plainly when it did not run and what that does to the mesh.
# Owns: the record of the step beside the case (FEATURES_FILE), the step itself on the mesh machine under its budget,
# the switch of the case's surface to the edge file it wrote, and the told line when it failed.
# Boundaries: runs surfaceFeatureEdges once, on the case's own geom.stl; edits only the meshDict's surfaceFile line.
"""THE SHARP EDGES ARE FOUND WHERE OPENFOAM IS (LAD-cfd-33).

cfMesh keeps a part's sharp edges (a wing's trailing edge, a car's creases) only when it meshes from the edge file
surfaceFeatureEdges writes. The case is prepared on the worker, and the worker's image carries no OpenFOAM (meshing runs
off the box): there the step could never start, it failed every time, and every console cfMesh run meshed off the raw
surface with nothing said - the wing of 4 Dec among them ("surfaceFeatureEdges failed (rc=1); meshing off raw STL").
Now a worker with no OpenFOAM records the step as owed, and the mesh machine runs it before the mesher, under its own
budget (engines/cfmesh/budgets.FEATURES_BUDGET_S), with a log. When it still fails, the mesh is built off the plain
surface and the user is told what that means.
"""
from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)

#: LAD-cfd-33: the sharp-edge step runs where OpenFOAM is, and a mesh built without it says so.
FEATURES_RULE = "LAD-cfd-33"
#: The step's record beside the case: {"angle", "state": "owed" | "done" | "failed", "rc", "words"}.
FEATURES_FILE = "feature_edges.json"
#: The step's log on the mesh machine.
FEATURES_LOG = "surfaceFeatureEdges.log"
#: What the user reads when the mesh was built without its sharp edges.
FAILED_WORDS = ("The step that finds the part's sharp edges did not finish, so the mesh follows the surface without "
                "them: sharp corners and thin trailing edges may come out slightly rounded.")

_SURFACE_LINE = 'surfaceFile "geom.stl";'


def write(workspace, **facts) -> None:
    try:
        (Path(workspace) / FEATURES_FILE).write_text(json.dumps({**facts, "rule": FEATURES_RULE}))
    except OSError:
        logger.debug("feature-edge record not written", exc_info=True)


def read(workspace) -> dict:
    try:
        got = json.loads((Path(workspace) / FEATURES_FILE).read_text())
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def owed_here(bashrc: str) -> bool:
    """Whether this machine cannot run the step (no OpenFOAM to source): it is then owed to the mesh machine."""
    return not Path(str(bashrc)).exists()


def told(workspace) -> str:
    """The line the user reads when the mesh was built without its sharp edges; '' otherwise."""
    return FAILED_WORDS if read(workspace).get("state") == "failed" else ""


def features_on_the_mesher(workspace, *, bashrc: str) -> dict | None:
    """Run the owed sharp-edge step in `workspace` (on the mesh machine) and point the meshDict at the edge file it wrote.
    The record after it, or None when no step was owed."""
    from meshpipeline.engines.cfmesh import native as N  # its runner: one seam for every tool of the native run
    from meshpipeline.engines.cfmesh.budgets import features as budget
    from meshpipeline.engines.cfmesh.foam_exec import _foam_env
    run_guarded = N.run_guarded
    ws = Path(workspace)
    rec = read(ws)
    if rec.get("state") != "owed":
        return None
    angle = float(rec.get("angle") or 30.0)
    cmd = f"source {bashrc} >/dev/null 2>&1 && surfaceFeatureEdges -angle {angle:g} geom.stl geom.fms"
    try:
        with (ws / FEATURES_LOG).open("w") as fh:
            rc = run_guarded(["bash", "-lc", cmd], cwd=str(ws), env=_foam_env(), stdout=fh,
                             stderr=subprocess.STDOUT, timeout=float(budget().budget_s)).returncode
    except subprocess.TimeoutExpired:
        rc = -1
    except OSError:
        rc = -2
    md = ws / "system" / "meshDict"
    if rc == 0 and (ws / "geom.fms").exists() and md.exists() and _SURFACE_LINE in md.read_text():
        md.write_text(md.read_text().replace(_SURFACE_LINE, 'surfaceFile "geom.fms";', 1))
        write(ws, angle=angle, state="done", rc=0)
    else:
        logger.warning("cfMesh: the sharp-edge step failed on the mesh machine too (rc=%s) - meshing off the plain "
                       "surface, told (%s)", rc, FEATURES_RULE)
        write(ws, angle=angle, state="failed", rc=rc, words=FAILED_WORDS)
    return read(ws)


__all__ = ["FAILED_WORDS", "FEATURES_FILE", "FEATURES_LOG", "FEATURES_RULE", "features_on_the_mesher", "owed_here",
           "read", "told", "write"]
