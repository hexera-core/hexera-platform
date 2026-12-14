# Responsibility: Small synthetic CAD parts for the engineer's tests (no customer CAD): a plate with boxes on top, a wing with a thin trailing edge, two blocks side by side, a bracket with holes, the dev trial's plate with five holes.
# Boundaries: test data only; each maker writes a .brep in mm and returns its path.
# Collaborates with: tests/unit/engineer/*.
from __future__ import annotations

import math
from pathlib import Path


def _write(gmsh, path: Path) -> Path:
    gmsh.model.occ.synchronize()
    gmsh.write(str(path))
    gmsh.finalize()
    return path


def _start(name: str):
    import gmsh

    if not gmsh.isInitialized():
        gmsh.initialize(["-noenv"])
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.clear()
    gmsh.model.add(name)
    return gmsh


def plate_with_boxes(folder: Path) -> Path:
    """A 100 x 60 x 6 mm plate with two 10 x 10 x 15 mm boxes standing on it (bonded): the plate is P1."""
    gmsh = _start("plate")
    gmsh.model.occ.addBox(0, 0, 0, 100, 60, 6)
    gmsh.model.occ.addBox(20, 20, 6, 10, 10, 15)
    gmsh.model.occ.addBox(70, 30, 6, 10, 10, 15)
    return _write(gmsh, folder / "plate_with_boxes.brep")


def two_blocks(folder: Path) -> Path:
    """Two separate 20 mm blocks, one on the left (x 0-20) and one on the right (x 40-60)."""
    gmsh = _start("blocks")
    gmsh.model.occ.addBox(0, 0, 0, 20, 20, 20)
    gmsh.model.occ.addBox(40, 0, 0, 20, 20, 20)
    return _write(gmsh, folder / "two_blocks.brep")


def bracket_with_holes(folder: Path) -> Path:
    """A 80 x 40 x 10 mm block with two 8 mm holes through it and a 20 mm boss."""
    gmsh = _start("bracket")
    b = gmsh.model.occ.addBox(0, 0, 0, 80, 40, 10)
    h1 = gmsh.model.occ.addCylinder(15, 20, -1, 0, 0, 12, 4)
    h2 = gmsh.model.occ.addCylinder(65, 20, -1, 0, 0, 12, 4)
    gmsh.model.occ.cut([(3, b)], [(3, h1), (3, h2)])
    return _write(gmsh, folder / "bracket.brep")


#: the plate of the 14 Dec dev trial: 60 x 4 x 60 mm (x, y, z) with five 5.5 mm holes through its 4 mm thickness
PLATE_HOLES_XZ = ((15.0, 15.0), (45.0, 15.0), (30.0, 30.0), (15.0, 45.0), (45.0, 45.0))


def plate_with_holes(folder: Path) -> Path:
    """A 60 x 4 x 60 mm plate (thin along y) with five 5.5 mm holes through it (PLATE_HOLES_XZ)."""
    gmsh = _start("plate_holes")
    b = gmsh.model.occ.addBox(0, 0, 0, 60, 4, 60)
    holes = [(3, gmsh.model.occ.addCylinder(x, -1, z, 0, 6, 0, 2.75)) for x, z in PLATE_HOLES_XZ]
    gmsh.model.occ.cut([(3, b)], holes)
    return _write(gmsh, folder / "plate_holes.brep")


def wing(folder: Path, chord: float = 100.0, span: float = 200.0, te_mm: float = 0.6) -> Path:
    """A straight wing: a 12 % thick symmetric section with a blunt trailing edge te_mm thick, extruded along y."""
    gmsh = _start("wing")
    n = 40
    t = 0.12
    upper, lower = [], []
    for i in range(n + 1):
        x = 0.5 * (1 - math.cos(math.pi * i / n))
        yt = 5 * t * (0.2969 * math.sqrt(x) - 0.1260 * x - 0.3516 * x ** 2 + 0.2843 * x ** 3 - 0.1036 * x ** 4)
        yt = max(yt, te_mm / 2 / chord * x)       # keep the blunt trailing edge at te_mm
        upper.append((x * chord, yt * chord))
        lower.append((x * chord, -yt * chord))
    up = [gmsh.model.occ.addPoint(x, 0, z) for x, z in upper]
    lo = [up[0]] + [gmsh.model.occ.addPoint(x, 0, z) for x, z in lower[1:]]
    s_up = gmsh.model.occ.addBSpline(up)
    s_lo = gmsh.model.occ.addBSpline(lo)
    te = gmsh.model.occ.addLine(up[-1], lo[-1])
    loop = gmsh.model.occ.addCurveLoop([s_up, te, -s_lo])
    face = gmsh.model.occ.addPlaneSurface([loop])
    gmsh.model.occ.extrude([(2, face)], 0, span, 0)
    return _write(gmsh, folder / "wing.brep")
