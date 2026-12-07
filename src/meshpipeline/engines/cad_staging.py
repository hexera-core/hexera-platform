# Responsibility: Answer what the staging left in one workspace - which uploaded file is the part, what makes its coordinates metres, and how big its skin is.
# Boundaries: it reads a workspace and a CAD path. It meshes nothing, chooses no resolution, and judges no part.
# Collaborates with: engines/cfmesh_conjugate/driver.py and engines/bodyfit/driver.py (both stage a part the same way) and cad/fluid_volume.surface_bounded (which is handed the scale).
"""The CAD staging both conjugate routes share, beside the engine bundles rather than inside one.

WHY IT IS A PEER. These three answer "which uploaded file is the part", "what makes its
coordinates metres" and "how big is its skin". Not one of them is about how the part is then
meshed: `find_source` probes a staging convention three bundles already write, `skin_bounds` takes
the min and max of a triangle file, and `cad_scale` states a fact about OpenCASCADE's transfer
that is true whatever runs next. They lived in `engines/cfmesh_conjugate/driver.py` and
`engines/bodyfit/driver.py` imported them from there, which is a bundle reaching into another
bundle - the edge `tests/unit/architecture/test_engine_contract_layers.py` forbids. The code did
not need changing to be shared; only its address did.

`cad_scale` IS THE LOAD-BEARING ONE and it is why this module is worth having once rather than
twice: OpenCASCADE hands back millimetres whatever the file declared, and a route that forgot it
asked for micron cells across a 170 mm plate and burned 250 of 251 GiB before being killed. A
second copy of that is a second place for it to be forgotten.

A NAME THAT IS NOT UNIQUE, said here so the next reader does not merge the two.
`engines/snapgrid/runner.find_source` answers a DIFFERENT question on a different format - it
finds the uploaded ECXML, takes no workspace, and `tests/unit/engines/test_snapgrid_engine.py:95`
asserts it REFUSES a `.step`, which is the exact inverse of this one's contract. They share a
name and not one line of body.
"""
from __future__ import annotations

from pathlib import Path

#: The CAD extensions the coolant can be cut out of. A triangle file cannot: the extraction needs
#: the solid's own faces to find which of them bound the space inside it.
_CAD = (".step", ".stp", ".iges", ".igs", ".brep")

#: The skin the staging wrote, in metres - where the block's own bounds come from.
_SKIN = "input.stl"


def find_source(workspace, source_path: str = "") -> Path | None:
    """The part's CAD, as the staging left it in the workspace.

    THE B-REP AND NOT THE SKIN. `cad/fluid_volume` cuts the coolant out of the solid by finding
    which of its faces bound the space inside it, and a triangle file has no faces to ask.
    """
    ws = Path(workspace)
    for suffix in _CAD:
        staged = ws / f"geometry{suffix}"
        if staged.is_file():
            return staged
    p = Path(source_path) if source_path else None
    return p if p is not None and p.is_file() and p.suffix.lower() in _CAD else None


def skin_bounds(workspace) -> tuple[list[float], list[float]] | None:
    """The part's own bounds in metres, from the staged skin."""
    from meshpipeline.cad.stl_io import read_stl_solids

    stl = Path(workspace) / _SKIN
    if not stl.is_file():
        return None
    pts = [v for tris in read_stl_solids(stl).values() for t in tris for v in t]
    if not pts:
        return None
    return ([min(p[i] for p in pts) for i in range(3)],
            [max(p[i] for p in pts) for i in range(3)])


def cad_scale(source) -> float:
    """What an OpenCASCADE transfer's own coordinates must be multiplied by to be metres.

    THE ONE SLIP THIS FILE COULD CARRY IS A UNIT, and it carried it: the extraction was called with
    scale=1.0 on a STEP that declares millimetres, so the manifold plate's coolant came back as
    4.56 m3 of fluid in a 100 mm channel. Every number downstream was off by a thousand - the cell
    size, the background cell, the cell estimate - and nothing in the chain had any way to notice,
    because every one of them was consistently wrong.

    IT IS 1e-3, FOR EVERY FILE, AND THAT IS THE WHOLE POINT. OpenCASCADE transfers into its own
    system unit, so a shape it hands back is in MILLIMETRES whatever the file declared - it has
    already applied the file's unit on our behalf. The contract says so
    (contracts/coordinate_state.OCC_OUTPUT_UNIT) and the same conversion is what the staging path
    applies through `PreparedCoordinates.to_metres`, which collapses to exactly 1e-3 whenever the
    interpretation agrees with what the parser applied.

    Returning the DECLARED unit's scale, as this did, is right ONLY for a millimetre file, which is
    every file the corpus happens to be made of. Measured on this plate by rewriting one entity of
    its STEP and reading each variant back through the same reader:

        declares        raw extent OCC returns      declared scale      what that gives
        millimetre            177.5085                   1e-3            0.177509 m   right
        metre              177500.0158                   1.0        177500.015811 m   1000x out
        centimetre           1775.0853                   1e-2           17.750853 m     10x out

    So the correct factor is the one that undoes OCC's own normalisation, and nothing else. The
    declared unit is deliberately not consulted: it would only reintroduce the bug, and reading it
    also inherits `parser_applied_unit`'s five fallbacks to metre, each of which silently became a
    no-op conversion under the old formula.

    `source` is kept in the signature because this is the seam every caller already passes a path
    to, and because a user OVERRIDE of the unit - the one case where the file's own declaration
    matters - belongs here when there is one to thread through.
    """
    from meshpipeline.contracts.coordinate_state import OCC_OUTPUT_UNIT
    from meshpipeline.contracts.geometry_units import scale_to_metres

    _ = Path(source)
    return float(scale_to_metres(OCC_OUTPUT_UNIT))


__all__ = ["cad_scale", "find_source", "skin_bounds"]
