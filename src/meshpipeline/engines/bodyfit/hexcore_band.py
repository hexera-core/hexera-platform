# Responsibility: Close a CAD-fitted gmsh volume on the hex core's join instead of the far-field box: the thin band of tetrahedra between the layer top (or the bare wall) and the cubes' stepped surface (LAD-cfd-21).
# Owns: the band's gmsh volume, its size field, its named surfaces (the wall, the band's side of the join) and its mesh file.
# Boundaries: runs inside the bodyfit_mesh.py stage process (gmsh already started, the wall and the layers already built by that stage); it changes no layer and decides nothing - the join surface comes from engines/bodyfit/hexcore_block.py.
# Collaborates with: engines/bodyfit/bodyfit_mesh.py (hands over after the layers), engines/bodyfit/runner.py (converts the file and joins it to the cubes).
from __future__ import annotations

import time
from pathlib import Path

import numpy as np

from meshpipeline.engines.bodyfit import hexcore as HX

MM = 1000.0


def close_on_join(gmsh, ws: Path, spec: dict, route: str, rec: dict, *, base: list, inner: list[int],
                  layer_vols: list[int], bare_tags: list[int] | tuple = (), stack=None) -> int:
    """The band volume between `inner` (the layer top and side walls, or the bare wall; route P: its layer stack's
    filler surface) and the join surface, meshed and written to bodyfit_<route>.msh (metres) - or, with route P's
    `stack`, stitched with its prisms into constant/polyMesh. Returns 0, or raises (the stage's record says why)."""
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
    # LAD-cfd-21: the band's cells on the layer top (the wall cell, finer under a thin last layer)
    h0 = HX.top_size(float(spec["wall_m"]), HX.last_layer(spec)) * MM
    rec["band_top_mm"] = round(h0, 6)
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
    if stack is not None:
        _write_layered(gmsh, ws, spec, stack, xyz, rec)
        return 0
    gmsh.option.setNumber("Mesh.MshFileVersion", 2.2)
    gmsh.option.setNumber("Mesh.Binary", 0)
    gmsh.option.setNumber("Mesh.SaveAll", 0)
    gmsh.option.setNumber("Mesh.ScalingFactor", 1.0 / MM)
    gmsh.write(str(ws / f"bodyfit_{route}.msh"))
    return 0


def _write_layered(gmsh, ws: Path, spec: dict, stack, join_xyz: np.ndarray, rec: dict) -> None:
    """Route P with the cubes: the stack's prisms and the band's tetrahedra stitched into constant/polyMesh
    (engines/bodyfit/prism_layers.write_polymesh), the wall and the band's side of the join as its patches. gmsh's
    nodes are matched back to the stack's points by position, as the tetrahedral fill does."""
    import shutil

    from scipy.spatial import cKDTree

    from meshpipeline.engines.bodyfit import prism_layers as PL
    P = stack.points()
    tags, xyz, _p = gmsh.model.mesh.getNodes()
    xyz = xyz.reshape(-1, 3)
    tags = tags.astype(np.int64)
    span = float(np.ptp(np.vstack([P, join_xyz]), axis=0).max()) or 1.0
    dist, near = cKDTree(P).query(xyz, k=1)
    extra = dist > 1e-9 * span
    gidx = np.full(int(tags.max()) + 1, -1, dtype=np.int64)
    gidx[tags[~extra]] = near[~extra]
    gidx[tags[extra]] = len(P) + np.arange(int(extra.sum()))
    Pall = np.vstack([P, xyz[extra]])
    et, _e, en = gmsh.model.mesh.getElements(3)
    tets = np.zeros((0, 4), dtype=np.int64)
    for k, conn in zip(et, en, strict=True):
        if int(k) == 4:
            tets = gidx[conn.astype(np.int64).reshape(-1, 4)]
    jd, jn = cKDTree(Pall).query(join_xyz, k=1)
    on_join = np.zeros(len(Pall), bool)
    on_join[jn[jd <= 1e-9 * span]] = True
    nv = len(stack.V)

    def patch_of(rows):
        rows = np.asarray(rows)
        F = np.where(rows < 0, rows[:, :1], rows)
        out = np.full(len(rows), -1)
        out[on_join[F].all(axis=1)] = 1
        out[(F < nv).all(axis=1)] = 0
        return out
    pm = ws / "constant" / "polyMesh"
    shutil.rmtree(pm, ignore_errors=True)
    res = PL.write_polymesh(pm, Pall, tets, stack.prisms(), stack.split_sides(), patch_of,
                            [spec["wall_name"], HX.JOIN_BAND], ["wall", "patch"], cells=stack.step_cells())
    rec.update({f"stitch_{k}": v for k, v in res.items()})
    rec["cells"] = res["cells"]
    rec["elements3d"] = {"Tetrahedron 4": res["tets"], "Prism 6": res["prisms"],
                         "layer cells (step bands merged)": res.get("layer_cells")}


__all__ = ["close_on_join"]
