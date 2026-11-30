# Responsibility: Close a CAD-fitted gmsh volume on the hex core's join instead of the far-field box: the thin band of tetrahedra between the layer top (or the bare wall) and the cubes' stepped surface (LAD-cfd-20).
# Owns: the band's gmsh volume, its size field, its named surfaces (the wall, the band's side of the join) and its mesh file.
# Boundaries: runs inside the bodyfit_mesh.py stage process (gmsh already started, the wall and the layers already built by that stage); it changes no layer and decides nothing - the join surface comes from engines/bodyfit/hexcore_block.py.
# Collaborates with: engines/bodyfit/bodyfit_mesh.py (hands over after the layers), engines/bodyfit/runner.py (converts the file and joins it to the cubes).
from __future__ import annotations

import time
from pathlib import Path

import numpy as np

from meshpipeline.engines.bodyfit import hexcore as HX

MM = 1000.0


def close_on_join(gmsh, ws: Path, spec: dict, route: str, rec: dict, *, base: list, bare_tags: list[int],
                  inner: list[int], layer_vols: list[int]) -> int:
    """The band volume between `inner` (the layer top and side walls, or the bare wall) and the join surface,
    meshed and written to bodyfit_<route>.msh (metres). Returns 0, or raises (the stage's record says why)."""
    geo = gmsh.model.geo
    geo.synchronize()
    j = np.load(ws / HX.JOIN_FILE)
    xyz, tris = np.asarray(j["points"], float), np.asarray(j["tris"], np.int64)
    s_join = gmsh.model.addDiscreteEntity(2)
    off = int(gmsh.model.mesh.getMaxNodeTag()) + 1
    gmsh.model.mesh.addNodes(2, s_join, (np.arange(len(xyz)) + off).tolist(), xyz.ravel().tolist())
    gmsh.model.mesh.addElementsByType(s_join, 2, [], (tris + off).ravel().tolist())
    vband = geo.addVolume([geo.addSurfaceLoop([s_join]), geo.addSurfaceLoop(inner)])
    geo.synchronize()
    h0 = float(spec["wall_m"]) * MM
    hmin = float(spec["min_m"]) * MM
    hcube = float(j["cube_min_mm"])
    f1 = gmsh.model.mesh.field.add("Distance")
    gmsh.model.mesh.field.setNumbers(f1, "SurfacesList", inner)
    f2 = gmsh.model.mesh.field.add("MathEval")
    gmsh.model.mesh.field.setString(f2, "F", f"min({hcube:.9g}, {h0:.9g} + {float(spec['growth_rate']):.9g}*F{f1})")
    gmsh.model.mesh.field.setAsBackgroundMesh(f2)
    gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
    gmsh.option.setNumber("Mesh.MeshSizeMax", hcube)
    gmsh.option.setNumber("Mesh.MeshSizeMin", hmin)
    gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 1)
    # the join is triangles (its squares split in their plane), so HXT fills the band with no pyramid; a stepped
    # layer end (A3) has square side walls, which only the Delaunay fill closes
    gmsh.option.setNumber("Mesh.Algorithm3D", 1 if bare_tags else 10)
    gmsh.option.setNumber("Mesh.Optimize", 1)
    gmsh.model.addPhysicalGroup(2, [s[1] for s in base] + list(bare_tags), name=spec["wall_name"])
    gmsh.model.addPhysicalGroup(2, [s_join], name=HX.JOIN_BAND)
    gmsh.model.addPhysicalGroup(3, [vband, *layer_vols], name="fluid")
    rec["filler"] = HX.CUBES
    rec["join_triangles"] = int(len(tris))
    t = time.monotonic()
    gmsh.model.mesh.generate(3)
    rec["volume_s"] = round(time.monotonic() - t, 1)
    types: dict = {}
    for et, etags in zip(*gmsh.model.mesh.getElements(3)[:2], strict=True):
        types[gmsh.model.mesh.getElementProperties(int(et))[0]] = int(len(etags))
    rec["elements3d"] = types
    rec["band_cells"] = int(sum(types.values()))
    gmsh.option.setNumber("Mesh.MshFileVersion", 2.2)
    gmsh.option.setNumber("Mesh.Binary", 0)
    gmsh.option.setNumber("Mesh.SaveAll", 0)
    gmsh.option.setNumber("Mesh.ScalingFactor", 1.0 / MM)
    gmsh.write(str(ws / f"bodyfit_{route}.msh"))
    return 0


__all__ = ["close_on_join"]
