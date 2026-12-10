# Responsibility: Say what the delivered mesh is made of, by cell kind - the counts and shares every engine's quality record already holds (hexahedra, prisms, tetrahedra, pyramids, polyhedra) - and the one plain line the result reads.
# Owns: the cell census record ({kind: {count, pct}}) and its words (CFDREQ-908), the share past which the hex core's cubes are named.
# Boundaries: pure - numbers in, words out; it reads no mesh (checkMesh counted the cells).
# Collaborates with: application/final_result.py (the result's size line and engine line), engines/bodyfit/hexcore.py (the fill sentence).
"""CFDREQ-908 (placeholder id), THE RESULT SAYS WHAT THE MESH IS MADE OF.

The hex core's result said "The air away from the body is filled with cubes, with a thin band of tetrahedra over the
layers" on meshes with 4.8% cubes (the car with wheels) and none at all (the Windsor body on the ground, the cube fill
having stopped), and the internal meshes - no cubes ever - were shown under the same engine name (lab, 3 Dec: tee 0%
hexahedra, 81% prisms, 19% tetrahedra; reducer 0 / 36 / 64; Windsor on the ground 0 / 49 / 50). The result now carries
the census by cell kind and says it in one line; the cubes are named only when they are CUBES_SHARE_MIN of the cells
or more.

LAD-cfd-tmp3 (placeholder id): a layered mesh is shown under the hex core's name only when it has a cube core - by
what a person sees in a cut through it: its cubes fill CORE_VOLUME_MIN of the mesh's volume (where the engine measured
the volume by kind), else, by count, FILL_CUBES_MIN of the cells outside the wall layers (engine_words, the one place);
otherwise by what it is. The engine line, the cells line and the fill sentence ask the one question (has_cube_core).
"""
from __future__ import annotations

from collections.abc import Mapping

RULE = "CFDREQ-908"
#: the cell kinds in the quality record (checkMesh's counts), in the order they are said
KINDS = ("hexahedra", "prisms", "tetrahedra", "pyramids", "polyhedra")
#: the plain word for each kind
WORDS = {"hexahedra": "hexahedra", "prisms": "prisms", "tetrahedra": "tetrahedra", "pyramids": "pyramids",
         "polyhedra": "polyhedra"}
#: the hex core's cubes are named (the cubes sentence, the engine line) only when they are at least this share of the
#: cells (%): under it the mesh is its layer prisms and tetrahedra, whatever volume the few large cubes fill
CUBES_SHARE_MIN = 10.0


def census(quality: Mapping | None) -> dict:
    """{kind: {"count", "pct"}} from a quality record's counts ({} when it has no cell count)."""
    q = quality if isinstance(quality, Mapping) else {}
    raw = {k: q.get(k) for k in KINDS}
    counts: dict[str, int] = {k: int(v) for k, v in raw.items()
                              if isinstance(v, (int, float)) and not isinstance(v, bool)}
    given = q.get("cells")
    total = (float(given) if isinstance(given, (int, float)) and not isinstance(given, bool) and given > 0
             else float(sum(counts.values())))
    if not counts or total <= 0:
        return {}
    return {k: {"count": v, "pct": round(100.0 * v / float(total), 1)} for k, v in counts.items()}


def pct(c: Mapping | None, kind: str) -> float:
    row = (c or {}).get(kind) or {}
    return float(row.get("pct") or 0.0)


def has_cubes(c: Mapping | None) -> bool:
    """Whether the hex core's cubes are a real share of the cells (CUBES_SHARE_MIN)."""
    return pct(c, "hexahedra") >= CUBES_SHARE_MIN


RULE_NAMING = "LAD-cfd-tmp3"
#: LAD-cfd-tmp3: A LAYERED MESH IS CALLED A HEX CORE ONLY WHEN IT HAS ONE. Its prisms are the wall's triangles times
#: the layers, whatever fills the air (the car with wheels: 15 layers on 151 thousand triangles, 78% of the cells), so the
#: cube core is judged on the cells OUTSIDE the layers - the fill: its cubes are at least this share of them. The
#: fallback fills (no core built) have none; the old one-size core with its thick band had 9-20% (lab, 4 Dec)
FILL_CUBES_MIN = 25.0
#: LAD-cfd-tmp3: A CUBE CORE IS WHAT A PERSON SEES. The wall band's cells are tiny and many, so a count hides the core:
#: a propeller wrapped with 11 layers had cubes filling 77% of its volume, 5% of its cells, and its engine line said
#: "no cube core" under a cells line saying the cubes filled 77%. Where the volume by kind is measured, the core is the
#: cubes' share of the mesh's volume: at least half of it, the air a cut through the mesh shows as cubes
CORE_VOLUME_MIN = 50.0
#: the plain words for a layered mesh with no cube core (the engine line and the plan card say what is built)
NO_CORE_WORDS = "wall-layer prisms and tetrahedra"


def fill_cubes_pct(c: Mapping | None) -> float | None:
    """The cubes' share (%) of the cells outside the wall layers (every kind but prisms); None with no census."""
    if not c:
        return None
    rows = {k: int(((c or {}).get(k) or {}).get("count") or 0) for k in KINDS}
    fill = sum(v for k, v in rows.items() if k != "prisms")
    return 100.0 * rows["hexahedra"] / fill if fill > 0 else 0.0


def volume_cubes_pct(volume: Mapping | None) -> float | None:
    """The cubes' share (%) of the mesh's volume, as the engine measured it ({kind: %}); None when not measured."""
    if not isinstance(volume, Mapping) or not volume:
        return None
    v = volume.get("hexahedra")
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def has_cube_core(c: Mapping | None, volume: Mapping | None = None) -> bool:
    """LAD-cfd-tmp3: whether a layered mesh has a cube core - its cubes fill CORE_VOLUME_MIN of the mesh's volume where
    that was measured (`volume`), else FILL_CUBES_MIN of its fill by count. No cubes counted is never a core."""
    if c and pct(c, "hexahedra") <= 0:
        return False
    by_volume = volume_cubes_pct(volume)
    if by_volume is not None:
        return by_volume >= CORE_VOLUME_MIN
    s = fill_cubes_pct(c)
    return s is not None and s >= FILL_CUBES_MIN


def engine_words(name: str, c: Mapping | None, *, layered: bool, volume: Mapping | None = None) -> str:
    """LAD-cfd-tmp3, THE ONE PLACE for the name a delivered mesh is shown under: the engine's name, except a layered mesh
    (the hex core) with no cube core (has_cube_core, by volume where measured), which is named by what it is -
    "wall-layer prisms and tetrahedra (no cube core in this mesh)". With no census the name stands."""
    if not layered or not c or has_cube_core(c, volume):
        return name
    return f"{NO_CORE_WORDS} (no cube core in this mesh)"


def plan_lead(cubes_planned: bool, *, inside: bool = False) -> str:
    """LAD-cfd-tmp3: the plan card's opening - "Hex core plan" only when the plan builds a cube core (external flow
    with the cubes chosen by LAD-cfd-24); otherwise the plan says what it builds ("Plan (inside), wall-layer prisms and
    tetrahedra")."""
    where = " (inside)" if inside else ""
    return f"Hex core plan{where}" if cubes_planned else f"Plan{where}, {NO_CORE_WORDS}"


#: LAD-cfd-tmp3: the flows the CAD-fitted mesher builds no cube core for (its internal routes fill with tetrahedra)
NO_CORE_PURPOSES = ("internal_cfd",)


def planned_engine_words(engine: str, purpose: str, label: str) -> str:
    """LAD-cfd-tmp3: the engine's name on the plan card (`label`, its display name), except the CAD-fitted mesher on a
    flow it builds no cube core for, which is named by what it builds ("wall-layer prisms and tetrahedra")."""
    if str(engine) == "bodyfit" and str(purpose) in NO_CORE_PURPOSES:
        return NO_CORE_WORDS
    return label


def _pc(v: float) -> str:
    return f"{v:.0f}%" if v >= 1.0 else ("under 1%" if v > 0 else "0%")


def line(c: Mapping | None, *, layered: bool = False, volume: Mapping | None = None, lead: bool = True) -> str:
    """The one plain line. `layered`: a mesher whose prisms are its wall layers and whose other cells fill the rest (the
    hex core): "Wall layers: 49% of cells are prisms. Fill: 50% tetrahedra, no cubes." Otherwise the shares by kind:
    "Cells: 93% hexahedra, 6% polyhedra." "" when there is no census. `volume` ({kind: % of the mesh's volume}): on a
    layered mesh with cubes, the cubes' share of the volume is said first (LAD-cfd-tmp23)."""
    if not c:
        return ""
    if (lead and layered and isinstance(volume, Mapping) and float(volume.get("hexahedra") or 0.0) > 0
            and pct(c, "hexahedra") > 0):
        return (f"Cubes fill {_pc(float(volume['hexahedra']))} of the mesh's volume ({_pc(pct(c, 'hexahedra'))} of its "
                "cells). " + line(c, layered=True, volume=volume, lead=False))
    if layered:
        # the fill's kinds under 1% (the stitch's few polyhedra) are left out of the one line: the census holds them
        fill = [f"{_pc(pct(c, k))} {WORDS[k]}" for k in ("tetrahedra", "pyramids", "polyhedra") if pct(c, k) >= 1.0]
        hexa = pct(c, "hexahedra")
        cubes = (f"{_pc(hexa)} cubes" if has_cube_core(c, volume)
                 else ("no cubes" if hexa <= 0 else f"only {_pc(hexa)} cubes"))
        head = f"Wall layers: {_pc(pct(c, 'prisms'))} of cells are prisms." if pct(c, "prisms") > 0 else "No wall layers."
        return f"{head} Fill: " + ", ".join([*fill, cubes]) + "."
    parts = [f"{_pc(pct(c, k))} {WORDS[k]}" for k in KINDS if pct(c, k) > 0]
    return "Cells: " + ", ".join(parts) + "." if parts else ""


RULE_NO_CORE = "LAD-cfd-tmp23"


def no_core_reason(filler: Mapping) -> str:
    """LAD-cfd-tmp23: why a hex core run ended with no cubes, in plain words (the filler record's own words, else what
    its reason says)."""
    said = str(filler.get("words") or "").strip().removesuffix(", so plain tetrahedra fill the air").rstrip(".")
    if said:
        return said
    if str(filler.get("why") or "") == "tets_better_than_cubes":
        return "the mesh with cubes missed a check and the same mesh with tetrahedra came out clearly better"
    return "the cube fill could not be built for this part"


__all__ = ["CORE_VOLUME_MIN", "volume_cubes_pct", "RULE_NO_CORE", "no_core_reason", "CUBES_SHARE_MIN", "FILL_CUBES_MIN", "KINDS", "NO_CORE_WORDS", "RULE", "RULE_NAMING", "census", "engine_words",
           "fill_cubes_pct", "has_cube_core", "has_cubes", "line", "pct", "plan_lead", "planned_engine_words",
           "NO_CORE_PURPOSES"]
