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


#: How many cells or elements the mesher says it has made so far, by the lines the meshers really print
#: (tests/unit/engines/fixtures/mesher_logs, taken from real runs): snappyHexMesh's mesh summaries
#: ("Mesh with layers : cells:2679296  faces:..." - but never "Ideal layer addition : cells:3.08262e+06", an
#: estimate written as a float), gmsh's "- 185067 tetrahedra created in 21.1 sec.", cfMesh's "101392 cells" under
#: "Mesh has :" and its "New cells size 101386". The LAST one in the log is the count now. A log with none
#: gives no count, never a guess.
_COUNTS = [re.compile(r"\bcells:(\d+)(?![\d.eE+])"),
           re.compile(r"\b(\d+) tetrahedra created\b"),
           re.compile(r"^(\d+) cells\s*$", re.M),
           re.compile(r"^New cells size (\d+)\s*$", re.M)]


def _count_of(text: str) -> int | None:
    best, at = None, -1
    for rx in _COUNTS:
        for m in rx.finditer(text):
            if m.start() > at:
                best, at = int(m.group(1)), m.start()
    return best


def _last_of(text: str, patterns) -> tuple[str, str] | None:
    best, at = None, -1
    for rx, key, label in patterns:
        for m in rx.finditer(text):
            if m.start() > at:
                best, at = (key, label), m.start()
    return best


#: THE STEP A MESHER NOTES ITSELF, when its logs say nothing this module can read (hex core: its stages are Python
#: steps whose output is its own): {"key", "label"}, written at each step's start (`note`). When it is newer than every
#: log it is the stage now.
STAGE_FILE = "mesh_stage.json"


def note(workspace, key: str, label: str = "") -> None:
    """The mesher starts step `key` (a key of contracts/narration.STAGES, so the user reads its plain words). One small
    write; never raises - a step nobody hears of is a line with only its clock."""
    import json
    import time
    try:
        (Path(workspace) / STAGE_FILE).write_text(json.dumps({"key": str(key), "label": str(label or key),
                                                              "at": round(time.time(), 1)}))
    except OSError:
        pass


def read_stage(workspace) -> dict | None:
    """The stage the mesher in `workspace` is at now: {"key", "label", "tool"}, from the log
    written most recently (or the step file a mesher notes itself, `note`, when that is newer);
    None when there is no log yet, or none this knows."""
    try:
        ws = Path(workspace)
        logs = [p for p in [*ws.glob("*.log"), *ws.glob("*/*.log")] if p.is_file()]
        noted = ws / STAGE_FILE
        if noted.is_file() and (not logs or noted.stat().st_mtime >= max(p.stat().st_mtime for p in logs)):
            import json
            step = json.loads(noted.read_text())
            if step.get("key"):
                return {"key": str(step["key"]), "label": str(step.get("label") or step["key"]), "tool": "noted"}
        if not logs:
            return None
        newest = max(logs, key=lambda p: p.stat().st_mtime)
        tool = newest.stem.split("_")[0]
        tail = _tail(newest)
        if tool == "snappyHexMesh":
            found = _last_of(tail, _SNAPPY)
            key, label = found or ("snappy", "starting snappyHexMesh")
        elif tool == "cartesianMesh":
            found = _last_of(tail, _CFMESH)
            key, label = found or ("cfmesh", "starting cartesianMesh")
        elif tool == "gmshfea":
            # the FEA mesher notes its step itself (engines/gmsh/fea_adapter.STAGE_FILE)
            import json
            step = json.loads((ws / "fea_stage.json").read_text()) if (ws / "fea_stage.json").exists() else {}
            key, label = str(step.get("key") or "fea"), str(step.get("label") or "starting the FEA mesher")
            if step.get("n") is not None:
                # the FEA mesher's own count within its step (LAD-fea-18: fTetWild's rounds, of its cap)
                return {"key": key, "label": label, "tool": tool, "n": int(step["n"]),
                        **({"of": int(step["of"])} if step.get("of") else {}),
                        **({"unit": str(step["unit"])} if step.get("unit") else {})}
        elif tool in _TOOLS:
            key, label = _TOOLS[tool]
        else:
            return None
        out: dict = {"key": key, "label": label, "tool": tool}
        n = _count_of(tail)
        if n:
            out["n"] = n
        return out
    except Exception:  # noqa: BLE001 - a stage we cannot read is a line with only its clock
        return None


__all__ = ["STAGE_FILE", "note", "read_stage"]
