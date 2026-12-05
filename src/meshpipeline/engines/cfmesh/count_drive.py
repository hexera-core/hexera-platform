# Responsibility: Bring the cells cfMesh builds to the number the plan asked for, read off the mesher's own first count,
# and say plainly, with both numbers, when the built mesh still lands outside the band around the plan.
# Owns: the prediction of the finished count from the octree's cells and the wall faces, the one rescale of the cell
# sizes that brings it to the plan, the watch that reads it while the mesher runs, and the sentence a miss is told in.
# Boundaries: reads the mesher's log and the case's meshDict; rewrites only the meshDict's cell sizes (through
# native.finer_mesh_dict). It never runs a tool: engines/cfmesh/native stops the mesher and runs it again.
"""THE PLAN'S CELLS ARE THE CELLS BUILT (PLAN-cfd-11).

cfMesh never builds the count the run plan priced: the plan's own estimate of the octree is a pricing figure, and
cfMesh splits its one wall layer only when two or more are asked (fewer: "boundary layers disabled for this patch"). On the lab's parts of 4 Dec 2026 the notchback was
planned at 4.09 M cells and built 2.24 M (0.55 of plan), the elbow 0.30 M for 0.36 M. The finished count is fixed early,
though, and is read off the mesher's own log long before its slow steps: the cells it makes from its octree
("1636863 cells") and the wall faces it then finds ("Found 596974 boundary faces") give

    built = octree cells + wall faces x (1 + layers)        (layers = 0 when fewer than 2 were asked: not split)

    part              octree   wall faces  layers   predicted    built
    notchback          1.64 M     0.593 M    1 (0)     2.23 M    2.24 M
    car with wheels    2.10 M     0.790 M    3         5.26 M    5.24 M
    silencer           163 k      30.1 k     8         434 k     409 k
    pipe                85 k      20.9 k     1 (0)     106 k     107 k

So when the prediction lands outside the band around the plan (mesh_requirements.COUNT_BAND), the mesher is stopped
there (a few per cent of its run), every cell size is scaled by (predicted / planned) ^ (1 / SIZE_EXPONENT) - an
external flow's cells sit on its walls and in its wake, a count that goes with the size squared - and it runs ONCE more.
Only an external flow whose sizes the user did not type is driven: a typed size is applied as typed, and an internal
flow's sizes are held by its passages (a finer gap is a measured need, not a count). Whatever is built, a mesh outside
the band says so with both numbers - never a silent miss.
"""
from __future__ import annotations

import re
from pathlib import Path

#: PLAN-cfd-11: cfMesh is driven to the plan's cells (one rescale), and a built count outside the band is told.
COUNT_RULE = "PLAN-cfd-11"
#: How the count of an external flow goes with the cell size: cells ~ size ^ -SIZE_EXPONENT.
SIZE_EXPONENT = 2.0
#: The most one rescale moves the sizes (a factor outside this is a plan the octree cannot read right).
FACTOR_MIN, FACTOR_MAX = 0.5, 2.0
#: cfMesh splits its one wall layer only when at least this many are asked.
CFMESH_MIN_LAYERS = 2

_OCTREE_CELLS = re.compile(r"^(\d+) cells\s*$", re.M)
_WALL_FACES = re.compile(r"^Found (\d+) boundary faces", re.M)
_N_LAYERS = re.compile(r"\bnLayers\s+(\d+)\s*;")


def band() -> float:
    from meshpipeline.engines.mesh_requirements import COUNT_BAND
    return float(COUNT_BAND)


def layers_built(meshdict_text: str) -> int:
    """The layers cfMesh splits its wall layer into for the case's meshDict: its largest nLayers, 0 below CFMESH_MIN_LAYERS."""
    got = [int(m.group(1)) for m in _N_LAYERS.finditer(str(meshdict_text or ""))]
    n = max(got) if got else 0
    return n if n >= CFMESH_MIN_LAYERS else 0


def predict(log_text: str, meshdict_text: str) -> dict | None:
    """{"octree", "wall_faces", "layers", "predicted"} once the mesher has printed its octree's cells and the wall faces
    after them; None before."""
    text = str(log_text or "")
    m = _OCTREE_CELLS.search(text)
    if not m:
        return None
    w = _WALL_FACES.search(text, m.end())
    if not w:
        return None
    octree, faces = int(m.group(1)), int(w.group(1))
    layers = layers_built(meshdict_text)
    return {"octree": octree, "wall_faces": faces, "layers": layers, "predicted": octree + faces * (1 + layers)}


def outside(cells: float | None, plan: float | None) -> bool:
    """Whether `cells` lies outside the band around `plan`."""
    if not cells or not plan or plan <= 0:
        return False
    return abs(float(cells) / float(plan) - 1.0) > band()


def factor(predicted: float, plan: float) -> float:
    """The scale on every cell size that brings `predicted` cells to `plan`."""
    f = (float(predicted) / float(plan)) ** (1.0 / SIZE_EXPONENT)
    return max(FACTOR_MIN, min(FACTOR_MAX, f))


def drivable(workspace) -> bool:
    """Whether this case's count may be driven: an external flow, one case (no further passages), 3D, not a wrapped skin,
    and no size the user typed (typed_size)."""
    ws = Path(workspace)
    try:
        from meshpipeline.engines.workspace_facts import read_flow_topology
        if read_flow_topology(ws) != "external":
            return False
    except Exception:  # noqa: BLE001 - an unread flow is not driven
        return False
    from meshpipeline.cad.fluid_passages import PASSAGES_FILE
    from meshpipeline.engines.cfmesh.cfmesh_runner import wrapped_skin
    from meshpipeline.engines.cfmesh.native import TWO_D_MARKER
    return (not any((ws / f).exists() for f in (TWO_D_MARKER, PASSAGES_FILE)) and not wrapped_skin(ws)
            and not typed_size(ws))


def typed_size(workspace) -> bool:
    """Whether the user typed a cell size anywhere (engines/mesh_requirements' reading beside the case: a size, or a size
    in a place). A reading that only carries flow conditions (a y+, a speed) or a count types none. An unreadable
    reading holds the sizes."""
    import json

    from meshpipeline.engines.mesh_requirements import FILE as REQUIREMENTS
    path = Path(workspace) / REQUIREMENTS
    if not path.exists():
        return False
    try:
        req = (json.loads(path.read_text(encoding="utf-8")) or {}).get("requirements") or {}
        sizes = req.get("sizes") or {}
        return any(v is not None for v in sizes.values()) or bool(req.get("local"))
    except (OSError, ValueError, AttributeError):
        return True


def typed_count(workspace) -> int | None:
    """The cell count the user typed as a target ("about 2 million cells": the reading's cells.target), else None.
    A typed count is the number to build: the run plan's own estimate is only a pricing figure (on the lab's wing of
    4 Dec 2026 the plan said "the cell budget is set to 2 million" and priced 4.77 M)."""
    import json

    from meshpipeline.engines.mesh_requirements import FILE as REQUIREMENTS
    path = Path(workspace) / REQUIREMENTS
    try:
        req = (json.loads(path.read_text(encoding="utf-8")) or {}).get("requirements") or {}
        target = (req.get("cells") or {}).get("target")
    except (OSError, ValueError, AttributeError):
        return None
    if isinstance(target, bool) or not isinstance(target, (int, float)) or target <= 0:
        return None
    return int(target)


def goal(workspace, plan_cells: float | None) -> tuple[int | None, bool]:
    """(the count to drive to and tell against, whether the user typed it): the typed target, else the plan's cells."""
    typed = typed_count(workspace)
    if typed:
        return typed, True
    return (int(plan_cells) if plan_cells else None), False


class CountWatch:
    """PLAN-cfd-11 as a run watch: once the mesher's log gives the finished count and it lands outside the band around
    the plan, it says stop (once) and holds the prediction and the scale to run again with."""

    def __init__(self, log: Path, meshdict: Path, plan: float | None):
        self.log, self.meshdict, self.plan = Path(log), Path(meshdict), plan
        self.tripped: dict | None = None
        self.read: dict | None = None

    def __call__(self) -> str | None:
        if self.tripped:
            return self.tripped["why"]
        if self.read is not None or not self.plan:
            return None
        try:
            got = predict(self.log.read_text(errors="replace"), self.meshdict.read_text(errors="replace"))
        except OSError:
            return None
        if got is None:
            return None
        self.read = got
        if not outside(got["predicted"], self.plan):
            return None
        f = factor(got["predicted"], self.plan)
        self.tripped = {**got, "planned": int(self.plan), "factor": round(f, 4), "rule": COUNT_RULE,
                        "why": (f"the mesh would come out at about {got['predicted']:,} cells against the "
                                f"{int(self.plan):,} planned - every cell size times {f:.3f}, once")}
        return self.tripped["why"]


def told_line(built: float, plan: float, typed: bool = False) -> str:
    """'This mesh has 2.2 million cells; the plan was 4.1 million (46% fewer).' ('you asked for about 2 million' when
    the user typed the count) - '' inside the band."""
    if not outside(built, plan):
        return ""
    from meshpipeline.engines.cfmesh.budgets import cells_words
    share = abs(float(built) / float(plan) - 1.0) * 100.0
    more = "more" if built > plan else "fewer"
    asked = "you asked for about" if typed else "the plan was"
    want = cells_words(plan).removeprefix("about ").removesuffix(" cells").replace(".0 million", " million")
    return (f"This mesh has {cells_words(built).removeprefix('about ')}; {asked} {want} ({share:.0f}% {more}).")


__all__ = ["CFMESH_MIN_LAYERS", "COUNT_RULE", "CountWatch", "FACTOR_MAX", "FACTOR_MIN", "SIZE_EXPONENT", "band",
           "drivable", "factor", "goal", "layers_built", "outside", "predict", "told_line", "typed_count"]
