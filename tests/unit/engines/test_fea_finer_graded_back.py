# Responsibility: Verify VER-mark30 (c08, dev 10 Dec): a place asked finer on a delivered solid mesh grades back to the
# size the mesh had there within a few element layers - it is never graded out to the part's base, which made a 14 mm
# hole wall asked finer (1.12 -> 0.56 mm) take the part from 117,146 to 917,244 elements. The face itself still gets
# the size asked; far from it every size is the one it was.
# Boundaries: plan rows built here and gmsh meshes of a box made here; no CAD file, no driver run.
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines import fea_plan as P
from meshpipeline.engines.fea_size_field import group_zones


def _finer(**kw):
    return {"Pick_1": {"faces": ["Face_11"], "min_m": 0.00056, "max_m": 0.00056, "scale": 0.5, "change_of": "run1",
                       "there_m": 0.00112, **kw}}


def test_a_finer_change_grades_back_to_the_size_it_had_there():
    area = next(z for z in P.user_sized([], _finer()) if z.get("user") == "Pick_1")
    assert area["graded_to_m"] == pytest.approx(0.00112)
    (g,) = group_zones([area])
    assert g["graded_to"] == pytest.approx(0.00112) and g["faces"] == ["Face_11"]


@pytest.mark.parametrize("kw", [{"change_of": ""}, {"scale": 2.0}, {"there_m": None}, {"there_m": 0.0005}])
def test_nothing_else_is_graded_back(kw):
    sizes = _finer(**kw)
    if kw.get("scale") == 2.0:
        sizes["Pick_1"].update(min_m=0.00224, max_m=0.00224)
    area = next(z for z in P.user_sized([], sizes) if z.get("user") == "Pick_1")
    assert "graded_to_m" not in area


gmsh = pytest.importorskip("gmsh")


def _mesh(graded: bool) -> dict:
    """A 100 x 100 x 30 mm box, base 10 mm, its x = 0 face asked finer: 2 mm (it had 4 mm there)."""
    from meshpipeline.engines.gmsh import fea_adapter as FA
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("graded")
        gmsh.model.occ.addBox(0, 0, 0, 0.1, 0.1, 0.03)
        gmsh.model.occ.synchronize()
        side = next(t for _d, t in gmsh.model.getEntities(2) if gmsh.model.getBoundingBox(2, t)[3] < 1e-4)
        zone = {"id": "UP1", "kind": "area", "faces": [f"Face_{side}"], "size_m": 0.002, "reach_m": 0.0,
                "user": "Pick_1", **({"graded_to_m": 0.004} if graded else {})}
        gmsh.option.setNumber("Mesh.MeshSizeMax", 0.01)
        bg = FA.size_fields(gmsh, {"base_size_m": 0.01, "growth": P.GROWTH, "zones": [zone]},
                            {t for _d, t in gmsh.model.getEntities(2)})
        gmsh.model.mesh.field.setAsBackgroundMesh(bg)
        gmsh.model.mesh.generate(3)
        tags, xyz, _ = gmsh.model.mesh.getNodes()
        xyz = np.asarray(xyz).reshape(-1, 3)
        idx = np.zeros(int(tags.max()) + 1, dtype=np.int64)
        idx[tags] = np.arange(len(tags))
        _e, n = gmsh.model.mesh.getElementsByType(2)            # the surface: the faces beside the one asked
        p = xyz[idx[np.asarray(n).reshape(-1, 3)]]
        e = np.mean([np.linalg.norm(p[:, a] - p[:, b], axis=1) for a, b in ((0, 1), (1, 2), (2, 0))], axis=0)
        cx = p[:, :, 0].mean(1)
        _t, nt = gmsh.model.mesh.getElementsByType(4)
        beside = (cx > 0.012) & (cx < 0.022)
        return {"n": len(nt) // 4, "at": float(np.median(e[cx < 0.001])), "mid": float(np.median(e[beside]))}
    finally:
        gmsh.finalize()


def test_the_face_gets_the_size_and_the_neighbours_return_to_their_own_size_within_a_few_layers():
    """c08: the faces beside the one asked finer no longer carry its fine edge across them (measured 10 Dec: 12-22 mm
    from it 4.6 mm before, 8.9 mm now; tetrahedra 11,495 -> 7,841)."""
    out_to_base = _mesh(graded=False)
    graded = _mesh(graded=True)
    assert graded["at"] < 0.0035                                    # the face asked finer is finer
    assert graded["mid"] > 1.5 * out_to_base["mid"]                 # 12-22 mm off it: no longer held by the ask
    assert graded["n"] < 0.8 * out_to_base["n"]                     # far fewer elements
