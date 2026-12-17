# Responsibility: One small part written in every file family the upload accepts (the engineer reads every file, 17 Dec): STEP, IGES, BREP, Rhino 3DM, STL, OBJ, gmsh .msh (surface and volume), a STEP with no extension and an IGES named .step - all made here, no customer CAD.
# Boundaries: test data only; each maker writes into the folder it is given and returns the path and the part's true size in mm.
# Collaborates with: tests/unit/engineer/test_engineer_reads_every_file.py, the reader lab (reader_lab).
from __future__ import annotations

import shutil
from pathlib import Path

#: the part: a 80 x 40 x 10 mm plate with a round end (radius 20 about x = 80, so it reaches x = 100 on a curved face)
#: and a 10 mm hole through it at x = 30
SIZE_MM = (100.0, 40.0, 10.0)


def _gmsh():
    import gmsh

    if not gmsh.isInitialized():
        gmsh.initialize(["-noenv"])
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.clear()
    return gmsh


def _model(gmsh) -> None:
    gmsh.model.add("rounded_plate")
    occ = gmsh.model.occ
    plate = occ.addBox(0, 0, 0, 80, 40, 10)
    end = occ.addCylinder(80, 20, 0, 0, 0, 10, 20)
    body, _m = occ.fuse([(3, plate)], [(3, end)])
    hole = occ.addCylinder(30, 20, -1, 0, 0, 12, 5)
    occ.cut(body, [(3, hole)])
    occ.synchronize()


def cad_files(folder: Path) -> dict[str, Path]:
    """The part as STEP, IGES and BREP (gmsh's own writers), plus the same bytes under other names: .STP, .IGES, a
    STEP with no extension and an IGES named .step."""
    folder.mkdir(parents=True, exist_ok=True)
    gmsh = _gmsh()
    try:
        _model(gmsh)
        out = {}
        for key, name in (("step", "part.step"), ("igs", "part.igs"), ("brep", "part.brep")):
            gmsh.write(str(folder / name))
            out[key] = folder / name
    finally:
        gmsh.finalize()
    out["STP"] = shutil.copy2(out["step"], folder / "PART_UPPER.STP")
    out["IGES"] = shutil.copy2(out["igs"], folder / "PART_UPPER.IGES")
    out["step_no_ext"] = shutil.copy2(out["step"], folder / "part_no_extension")
    out["iges_as_step"] = shutil.copy2(out["igs"], folder / "really_iges.step")
    return {k: Path(v) for k, v in out.items()}


def mesh_files(folder: Path) -> dict[str, Path]:
    """The part as triangles: STL (binary), OBJ, a gmsh surface .msh and a gmsh volume .msh."""
    import numpy as np

    folder.mkdir(parents=True, exist_ok=True)
    gmsh = _gmsh()
    out: dict[str, Path] = {}
    try:
        _model(gmsh)
        gmsh.option.setNumber("Mesh.MeshSizeMax", 4.0)
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 24)
        gmsh.model.mesh.generate(2)
        gmsh.write(str(folder / "part.stl"))
        out["stl"] = folder / "part.stl"
        gmsh.option.setNumber("Mesh.MshFileVersion", 4.1)
        gmsh.write(str(folder / "part_surface.msh"))
        out["msh"] = folder / "part_surface.msh"
        tags, xyz, _ = gmsh.model.mesh.getNodes()
        index = {int(t): i for i, t in enumerate(tags)}
        _t, nodes = gmsh.model.mesh.getElementsByType(2)
        tris = np.asarray([index[int(n)] for n in nodes]).reshape(-1, 3)
        X = np.asarray(xyz).reshape(-1, 3)
        with open(folder / "part.obj", "w", encoding="ascii") as fh:
            fh.write("o rounded_plate\n")
            for p in X:
                fh.write(f"v {p[0]:.9g} {p[1]:.9g} {p[2]:.9g}\n")
            for t in tris:
                fh.write(f"f {t[0] + 1} {t[1] + 1} {t[2] + 1}\n")
        out["obj"] = folder / "part.obj"
        gmsh.model.mesh.generate(3)
        gmsh.write(str(folder / "part_volume.msh"))
        out["msh_volume"] = folder / "part_volume.msh"
    finally:
        gmsh.finalize()
    return out


def rhino_file(folder: Path, *, inches: bool = False) -> Path | None:
    """A Rhino .3dm of a 100 x 40 x 10 mm box (in inches when `inches`: the same numbers divided by 25.4, the file
    saying inches). None when rhino3dm is not installed."""
    try:
        import rhino3dm as r3
    except ImportError:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    s = 1.0 / 25.4 if inches else 1.0
    model = r3.File3dm()
    model.Settings.ModelUnitSystem = r3.UnitSystem.Inches if inches else r3.UnitSystem.Millimeters
    model.Objects.AddBrep(r3.Brep.CreateFromBoundingBox(
        r3.BoundingBox(r3.Point3d(0, 0, 0), r3.Point3d(100 * s, 40 * s, 10 * s))))
    path = folder / ("part_inch.3dm" if inches else "part.3dm")
    model.Write(str(path), 7)
    return path
