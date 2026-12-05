"""INT-tmp49: a boundary face is an opening's only when it lies on the opening's own cap - never because its centre
coincides with the cap's or it lies in the cap's plane. The lab's cyclone: its outlet mouth (a 51 mm disc) lies in the
plane of its flat 247 mm lid, on the same axis, and the delivered outlet took the whole lid (24.6 times the opening).
Synthetic parts only."""
from __future__ import annotations

import json
import math

import numpy as np
import pytest


def _disc(r: float, z: float, n: int = 64, *, down: bool = False) -> np.ndarray:
    """A staged lid: a fan of n triangles on a circle of radius r at height z (metres)."""
    a = np.linspace(0.0, 2.0 * math.pi, n + 1)
    ring = np.c_[r * np.cos(a), r * np.sin(a), np.full(n + 1, z)]
    c = np.array([0.0, 0.0, z])
    tris = np.array([[c, ring[k], ring[k + 1]] for k in range(n)])
    return tris[:, ::-1] if down else tris


def _circle(r: float, z: float, n: int = 200) -> np.ndarray:
    a = np.linspace(0.0, 2.0 * math.pi, n, endpoint=False)
    return np.c_[r * np.cos(a), r * np.sin(a), np.full(n, z)]


# ------------------------------------------------------------------------------------------- the pure tests ----
def test_a_lid_round_the_mouth_with_the_same_centre_is_not_the_opening():
    from meshpipeline.engines.bodyfit.internal_mesh import MM, RULE_ON_CAP, cap_of_face
    assert RULE_ON_CAP == "INT-tmp49"
    c = [0.0, 0.0, 0.3048]
    disc = 0.00203                                                   # m2: the 51 mm mouth
    caps = [{"name": "outlet_1", "face_centroids": [c], "face_areas": [disc]}]
    at = MM * np.asarray(c)
    # the lid (a 247 mm ring round the mouth, its centre on the mouth's axis): larger than the cap's face, so wall
    assert cap_of_face(at, lambda: 0.0478 * MM * MM, caps, 0.05) is None
    assert cap_of_face(at, lambda: disc * MM * MM, caps, 0.05) == "outlet_1"
    # a piece of the cap (a split face) is still the cap's
    assert cap_of_face(at, lambda: 0.5 * disc * MM * MM, caps, 0.05) == "outlet_1"


def test_a_face_whose_rim_reaches_off_the_caps_face_is_not_the_opening():
    from meshpipeline.engines.bodyfit.internal_mesh import MM, box_within, cap_of_face
    # a ring of about the disc's own area round it (r 25.4 to 35 mm): the area cannot tell them apart, the rim can
    r, R, z = 0.0254, 0.035, 0.3048
    disc, ring = math.pi * r * r, math.pi * (R * R - r * r)
    assert ring == pytest.approx(disc, rel=0.2)
    caps = [{"name": "outlet_1", "face_centroids": [[0.0, 0.0, z]], "face_areas": [disc],
             "face_boxes": [[-r, -r, z, r, r, z]]}]
    at = MM * np.array([0.0, 0.0, z])
    ring_box = (MM * np.array([-R, -R, z, R, R, z])).tolist()
    disc_box = (MM * np.array([-r, -r, z, r, r, z])).tolist()
    assert cap_of_face(at, lambda: ring * MM * MM, caps, 0.05, box_mm=lambda: ring_box) is None
    assert cap_of_face(at, lambda: disc * MM * MM, caps, 0.05, box_mm=lambda: disc_box) == "outlet_1"
    # no box read (or none recorded): the centre and the area decide, as before
    assert cap_of_face(at, lambda: disc * MM * MM, caps, 0.05, box_mm=lambda: []) == "outlet_1"
    assert box_within([0, 0, 0, 1, 1, 1], [], 0.1)


def test_a_fluid_domains_face_is_the_openings_only_on_its_staged_lid():
    from meshpipeline.engines.bodyfit.fluid_solid import RULE_ON_LID, on_lid, rim_of
    assert RULE_ON_LID == "INT-tmp49"
    lid = _disc(0.0254, 0.3048)
    port = {"name": "outlet_1", "centroid": [0.0, 0.0, 0.3048], "normal": [0.0, 0.0, 1.0],
            "area": float(math.pi * 0.0254 ** 2), "rim": rim_of(lid).tolist(), "lid": lid.tolist()}
    assert on_lid(_circle(0.0254, 0.3048), port)                     # the mouth's own edge
    assert not on_lid(np.vstack([_circle(0.03, 0.3048), _circle(0.1234, 0.3048)]), port)   # the lid's edges
    assert not on_lid(_circle(0.0254, 0.25), port)                   # the bore's far end
    # with no lid staged: within half the opening's size of its centre, on its plane
    bare = {k: v for k, v in port.items() if k != "lid"}
    assert on_lid(_circle(0.0254, 0.3048), bare)
    assert not on_lid(_circle(0.1234, 0.3048), bare)


# ----------------------------------------------------------------------- the build and the mesh's surface ----
def _cyclone_like(path):
    """A fluid domain: a 100 mm drum, 100 mm tall, whose flat top is split into the 20 mm outlet mouth and the lid
    round it (one plane, one axis); written as a brep (metres). The number of faces, for the test to check."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    from meshpipeline.engines.bodyfit.fluid_solid import _explore
    drum = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)), 0.05, 0.1).Shape()
    bore = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, 0, 0.06), gp_Dir(0, 0, 1)), 0.01, 0.04).Shape()
    shape = BRepAlgoAPI_Fuse(drum, bore).Shape()
    BRepTools.Write_s(shape, str(path))
    return len(_explore(shape, "face"))


def _port(name: str, role: str, lid: np.ndarray, normal) -> dict:
    from meshpipeline.engines.bodyfit.fluid_solid import rim_of
    from meshpipeline.engines.bodyfit.internal import lid_frame
    c, _n, a = lid_frame(lid, None)
    return {"name": name, "role": role, "centroid": c, "normal": list(normal), "area": a,
            "rim": rim_of(lid).tolist(), "lid": lid.tolist()}


def _patch_areas_mm2(msh) -> dict[str, float]:
    import gmsh
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(str(msh))
        tags, xyz, _p = gmsh.model.mesh.getNodes()
        X = np.zeros((int(tags.max()) + 1, 3))
        X[tags.astype(int)] = xyz.reshape(-1, 3)
        out = {}
        for dim, pg in gmsh.model.getPhysicalGroups(2):
            name = gmsh.model.getPhysicalName(dim, pg)
            total = 0.0
            for ent in gmsh.model.getEntitiesForPhysicalGroup(dim, pg):
                _types, _el, nodes = gmsh.model.mesh.getElements(2, ent)
                for nd in nodes:
                    T = X[np.asarray(nd, int).reshape(-1, 3)]
                    total += 0.5 * float(np.linalg.norm(np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]), axis=1).sum())
            out[name] = total
        return out
    finally:
        gmsh.finalize()


def test_a_mouth_in_the_lids_plane_is_meshed_as_the_mouth_and_the_lid_stays_wall(tmp_path):
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    from meshpipeline.engines.bodyfit import fluid_solid as FS
    from meshpipeline.engines.bodyfit import internal as BI
    from meshpipeline.engines.bodyfit import internal_mesh as IM
    from meshpipeline.engines.bodyfit import internal_plan as IP
    assert _cyclone_like(tmp_path / "part.brep") == 4                # bottom, side, the lid's ring, the mouth
    R, r, H = 0.05, 0.01, 0.1
    inlet = _port("inlet", "inlet", _disc(R, 0.0, down=True), (0.0, 0.0, -1.0))
    outlet = _port("outlet_1", "outlet", _disc(r, H), (0.0, 0.0, 1.0))
    job = {"cad": str(tmp_path / "part.brep"), "scale": 1.0, "ports": [inlet, outlet], "fluid_domain": True,
           "interior_point": [0.0, 0.0, 0.05], "staged_volume_m3": None, "max_faces": 6000, "parallel": False}
    rec = FS.build(job, tmp_path)
    assert rec["ok"], rec
    caps = {c["name"]: c for c in rec["caps"]}
    mouth = math.pi * r * r
    # the CAD kernel's side: the outlet is the mouth alone (before, the lid round it too: 25 times the mouth)
    assert caps["outlet_1"]["faces"] == 1
    assert caps["outlet_1"]["area_m2"] == pytest.approx(mouth, rel=0.01)
    assert caps["inlet"]["area_m2"] == pytest.approx(math.pi * R * R, rel=0.01)
    (tmp_path / FS.RECORD_FILE).write_text(json.dumps(rec, default=float))
    # the boundary the run is checked against and the wall's area hold the lid as wall too
    assert BI.write_solid_boundary(tmp_path, "wall")
    from meshpipeline.cad.stl_io import read_stl_solids
    solids = read_stl_solids(tmp_path / BI.FLUID_BOUNDARY)
    T = np.asarray(solids["outlet_1"], float).reshape(-1, 3, 3)
    got = 0.5 * float(np.linalg.norm(np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]), axis=1).sum())
    assert got == pytest.approx(mouth, rel=0.02)
    wall = 2 * math.pi * R * H + math.pi * (R * R - r * r)
    assert BI.solid_wall_area(tmp_path) == pytest.approx(wall, rel=0.01)
    # the mesh's surface step: the patch named for the outlet is the mouth's size, the lid is wall
    P = _circle(R, 0.05, 8)
    IP.write_sizes(tmp_path / IP.SIZE_FILE, P, np.full(len(P), 0.006))
    spec = {"wall_name": "wall", "size_file": IP.SIZE_FILE, "min_m": 0.002, "max_m": 0.008, "layers": 0,
            "interior_point": [0.0, 0.0, 0.05], "gate_passes": 0}
    srec: dict = {}
    assert IM.surface(tmp_path, spec, srec) == 0, srec
    assert srec["surfaces"] == {"wall": 3, "inlet": 1, "outlet_1": 1}
    areas = _patch_areas_mm2(tmp_path / IM.SURFACE_MSH)
    assert areas["outlet_1"] == pytest.approx(mouth * 1e6, rel=0.03)
    assert areas["wall"] == pytest.approx(wall * 1e6, rel=0.03)


def test_gmsh_reads_a_faces_rim_box_as_the_cad_kernel_records_it(tmp_path):
    pytest.importorskip("OCP")
    gmsh = pytest.importorskip("gmsh")
    from OCP.BRep import BRep_Builder
    from OCP.BRepTools import BRepTools
    from OCP.TopoDS import TopoDS_Shape

    from meshpipeline.engines.bodyfit import fluid_solid as FS
    from meshpipeline.engines.bodyfit.internal_mesh import MM, face_rim_box
    _cyclone_like(tmp_path / "part.brep")
    shape = TopoDS_Shape()
    assert BRepTools.Read_s(shape, str(tmp_path / "part.brep"), BRep_Builder())
    kernel = sorted(tuple(round(MM * v, 3) for v in FS.rim_box(FS.face_rim(f))) for f in FS._explore(shape, "face"))
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("Geometry.OCCScaling", MM)
        gmsh.model.occ.importShapes(str(tmp_path / "part.brep"))
        gmsh.model.occ.synchronize()
        got = sorted(tuple(round(v, 3) for v in face_rim_box(gmsh, s)) for _d, s in gmsh.model.getEntities(2))
    finally:
        gmsh.finalize()
    assert len(got) == len(kernel) == 4
    assert np.allclose(np.asarray(got), np.asarray(kernel), atol=0.05)
    assert (-10.0, -10.0, 100.0, 10.0, 10.0, 100.0) in got                    # the mouth (mm)


def test_the_meshs_surface_step_leaves_the_lid_wall_on_a_record_written_before(tmp_path):
    # a record with no rim boxes (written before INT-tmp49): the lid's centre is the mouth's, its area alone keeps it
    # wall
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    from meshpipeline.engines.bodyfit import internal_mesh as IM
    from meshpipeline.engines.bodyfit import internal_plan as IP
    _cyclone_like(tmp_path / "bodyfit_fluid.brep")
    R, r, H = 0.05, 0.01, 0.1
    (tmp_path / "bodyfit_fluid.json").write_text(json.dumps({"caps": [
        {"name": "inlet", "role": "inlet", "face_centroids": [[0.0, 0.0, 0.0]], "face_areas": [math.pi * R * R]},
        {"name": "outlet_1", "role": "outlet", "face_centroids": [[0.0, 0.0, H]],
         "face_areas": [math.pi * r * r]}]}))
    P = _circle(R, 0.05, 8)
    IP.write_sizes(tmp_path / IP.SIZE_FILE, P, np.full(len(P), 0.006))
    spec = {"wall_name": "wall", "size_file": IP.SIZE_FILE, "min_m": 0.002, "max_m": 0.008, "layers": 0,
            "interior_point": [0.0, 0.0, 0.05], "gate_passes": 0}
    srec: dict = {}
    assert IM.surface(tmp_path, spec, srec) == 0, srec
    assert srec["surfaces"] == {"wall": 3, "inlet": 1, "outlet_1": 1}
