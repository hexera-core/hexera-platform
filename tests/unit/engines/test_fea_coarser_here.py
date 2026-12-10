# Responsibility: Verify VER-mark15: "coarser here" on a solid makes the asked face coarser - a zone running over that face and others gives the face up (keeping its size elsewhere), and the gmsh size field lets a face be coarser than the base, the rest of the part as it was.
# Boundaries: plan rows built here and gmsh meshes of boxes made here; no CAD file, no driver run.
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines import fea_plan as P


def test_a_zone_over_the_face_asked_coarser_gives_that_face_up():
    zones = [{"id": "W1", "kind": "wall", "faces": ["Face_1", "Face_2", "Face_3"], "size_m": 0.001, "reach_m": 0.002},
             {"id": "H1", "kind": "hole", "faces": ["Face_2", "Face_4"], "size_m": 0.0005, "radius_m": 0.002}]
    sizes = {"Pick_1": {"faces": ["Face_2"], "min_m": 0.004, "max_m": 0.004, "scale": 2.0, "change_of": "run1"}}
    out = P.user_sized(zones, sizes)
    wall = next(z for z in out if z["id"] == "W1")
    assert wall["faces"] == ["Face_1", "Face_3"] and wall["faces_given_up"] == ["Face_2"]
    assert wall["size_m"] == pytest.approx(0.001)                      # its own size on its other faces
    hole = next(z for z in out if z["id"] == "H1")
    assert "Face_2" in hole["faces"]                                   # a round keeps its face: it must build valid
    area = next(z for z in out if z.get("user") == "Pick_1" and z["kind"] == "area")
    assert area["faces"] == ["Face_2"] and area["size_m"] == pytest.approx(0.004)


def test_finer_and_whole_part_asks_give_nothing_up():
    zones = [{"id": "W1", "kind": "wall", "faces": ["Face_1", "Face_2"], "size_m": 0.001, "reach_m": 0.002}]
    finer = {"Pick_1": {"faces": ["Face_2"], "min_m": 0.0005, "max_m": 0.0005, "scale": 0.5, "change_of": "run1"}}
    assert next(z for z in P.user_sized(zones, finer) if z["id"] == "W1")["faces"] == ["Face_1", "Face_2"]
    let_go = {"Pick_1": {"faces": ["Face_2"], "min_m": 0.004, "max_m": 0.006, "min_flexible": True}}
    assert next(z for z in P.user_sized(zones, let_go) if z["id"] == "W1")["faces"] == ["Face_1", "Face_2"]


gmsh = pytest.importorskip("gmsh")


def _edge_near(g, x_lo, x_hi):
    tags, xyz, _ = g.model.mesh.getNodes()
    xyz = np.asarray(xyz).reshape(-1, 3)
    idx = np.zeros(int(tags.max()) + 1, dtype=np.int64)
    idx[tags] = np.arange(len(tags))
    _e, n = g.model.mesh.getElementsByType(4)
    p = xyz[idx[np.asarray(n).reshape(-1, 4)]]
    e = np.mean([np.linalg.norm(p[:, a] - p[:, b], axis=1) for a in range(4) for b in range(a + 1, 4)], axis=0)
    cx = p[:, :, 0].mean(1)
    return float(np.median(e[(cx >= x_lo) & (cx < x_hi)]))


@pytest.fixture()
def g():
    gmsh.initialize(interruptible=False)
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("coarser")
    yield gmsh
    gmsh.finalize()


def _box(g, coarse: bool):
    from meshpipeline.engines.gmsh import fea_adapter as FA
    g.model.occ.addBox(0, 0, 0, 0.4, 0.2, 0.2)
    g.model.occ.synchronize()
    base = 0.02
    x0 = next(t for _d, t in g.model.getEntities(2) if g.model.getBoundingBox(2, t)[3] < 1e-4)    # the x = 0 face
    x1 = next(t for _d, t in g.model.getEntities(2) if g.model.getBoundingBox(2, t)[0] > 0.4 - 1e-4)
    zones = [{"id": "F", "kind": "wall", "faces": [f"Face_{x0}"], "size_m": 0.008, "reach_m": 0.0}]
    if coarse:
        zones.append({"id": "UP1", "kind": "area", "faces": [f"Face_{x1}"], "size_m": 0.05, "reach_m": 0.0})
    g.option.setNumber("Mesh.MeshSizeMax", base)
    bg = FA.size_fields(g, {"base_size_m": base, "growth": P.GROWTH, "zones": zones},
                        {t for _d, t in g.model.getEntities(2)})
    g.model.mesh.field.setAsBackgroundMesh(bg)
    g.model.mesh.generate(3)
    return {"fine": _edge_near(g, 0, 0.02), "middle": _edge_near(g, 0.17, 0.23), "far": _edge_near(g, 0.35, 0.4)}


def test_a_face_asked_coarser_than_the_base_is_coarser_and_the_rest_is_as_it_was(g):
    before = _box(g, coarse=False)
    g.clear()
    g.model.add("again")
    after = _box(g, coarse=True)
    assert after["far"] > 1.5 * before["far"]                          # coarser at the face asked
    assert after["fine"] == pytest.approx(before["fine"], rel=0.15)     # the fine face as it was
    assert after["middle"] == pytest.approx(before["middle"], rel=0.2)  # and the middle at the base
