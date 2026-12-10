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


def test_an_area_asked_coarser_is_marked_so_and_keeps_its_own_group():
    """VER-mark29: the plan marks the area asked coarser; the size groups never merge it with a rules' zone."""
    from meshpipeline.engines.fea_size_field import group_zones
    sizes = {"Pick_1": {"faces": ["Face_2"], "min_m": 0.016, "max_m": 0.016, "scale": 2.0, "change_of": "run1"}}
    area = next(z for z in P.user_sized([], sizes) if z.get("user") == "Pick_1")
    assert area["coarser"] is True
    finer = {"Pick_1": {**sizes["Pick_1"], "min_m": 0.004, "max_m": 0.004, "scale": 0.5}}
    assert "coarser" not in next(z for z in P.user_sized([], finer) if z.get("user") == "Pick_1")
    rule = {"id": "W1", "kind": "wall", "faces": ["Face_1"], "size_m": 0.016, "reach_m": 0.0}
    groups = group_zones([rule, area])
    assert [g.get("coarser", False) for g in groups] == [False, True]
    assert groups[1]["faces"] == ["Face_2"]


def _side(g, mode: str, *, size: float = 0.04, coarser: bool = False) -> dict:
    """VER-mark22: a 30 mm tall side face asked coarser between a top and a bottom face whose wall sizes (5 mm,
    reaching 10 mm) cover all of it - the c3 part's Face 2 (dev, 10 Dec)."""
    from meshpipeline.engines.gmsh import fea_adapter as FA
    g.model.occ.addBox(0, 0, 0, 0.1, 0.1, 0.03)
    g.model.occ.synchronize()
    box = {t: g.model.getBoundingBox(2, t) for _d, t in g.model.getEntities(2)}
    side = next(t for t, b in box.items() if b[3] < 1e-4)                       # x = 0
    top = next(t for t, b in box.items() if b[2] > 0.03 - 1e-4)
    bottom = next(t for t, b in box.items() if b[5] < 1e-4)
    zones = [{"id": "W1", "kind": "wall", "faces": [f"Face_{top}"], "size_m": 0.005, "reach_m": 0.01},
             {"id": "W2", "kind": "wall", "faces": [f"Face_{bottom}"], "size_m": 0.005, "reach_m": 0.01},
             {"id": "UP1", "kind": "area", "faces": [f"Face_{side}"], "size_m": size, "reach_m": 0.0,
              "user": "Pick_1", **({"coarser": True} if coarser else {})}]
    was = FA.COARSE_WINS_ON_ITS_FACE
    FA.COARSE_WINS_ON_ITS_FACE = mode
    try:
        g.option.setNumber("Mesh.MeshSizeMax", 0.02)
        bg = FA.size_fields(g, {"base_size_m": 0.02, "growth": P.GROWTH, "zones": zones},
                            {t for _d, t in g.model.getEntities(2)})
        g.model.mesh.field.setAsBackgroundMesh(bg)
        g.model.mesh.generate(2)
    finally:
        FA.COARSE_WINS_ON_ITS_FACE = was
    tags, xyz, _ = g.model.mesh.getNodes()
    xyz = np.asarray(xyz).reshape(-1, 3)
    idx = np.zeros(int(tags.max()) + 1, dtype=np.int64)
    idx[tags] = np.arange(len(tags))

    def mean_edge(t):
        _e, n = g.model.mesh.getElementsByType(2, t)
        p = xyz[idx[np.asarray(n).reshape(-1, 3)]]
        return float(np.mean([np.linalg.norm(p[:, a] - p[:, b], axis=1) for a, b in ((0, 1), (1, 2), (2, 0))]))
    return {"side": mean_edge(side), "top": mean_edge(top)}


def test_a_face_asked_coarser_is_not_held_by_the_wall_sizes_of_the_faces_beside_it(g):
    held = _side(g, "")
    g.clear()
    g.model.add("again")
    freed = _side(g, "all")
    assert held["side"] < 0.009                                  # before: the walls' 5 mm held it
    assert freed["side"] > 1.5 * held["side"]                    # now: coarser, as asked
    assert freed["top"] == pytest.approx(held["top"], rel=0.2)   # the faces beside it keep their size


def test_a_face_asked_coarser_to_a_size_still_under_the_base_gets_it(g):
    """VER-mark29 (c1, dev 10 Dec): the side face held at the walls' 5 mm, asked coarser to 12 mm under a 20 mm base,
    was a finer-than-base zone under the Min and kept its size; asked coarser, it is held at the ask."""
    plain = _side(g, "all", size=0.012)
    g.clear()
    g.model.add("again")
    asked = _side(g, "all", size=0.012, coarser=True)
    assert plain["side"] < 0.009                                 # the old reading: no change
    assert 0.009 < asked["side"] < 0.016                         # about the 12 mm asked
    assert asked["top"] == pytest.approx(plain["top"], rel=0.2)  # the faces beside it keep their size


def test_a_rules_zone_above_the_base_takes_nothing_off_its_face(g):
    """Only the user's coarser places: a rules' wall zone over the base (no `user`) leaves the Min as it was."""
    from meshpipeline.engines.gmsh import fea_adapter as FA
    g.model.occ.addBox(0, 0, 0, 0.1, 0.1, 0.03)
    g.model.occ.synchronize()
    zones = [{"id": "W7", "kind": "wall", "faces": ["Face_1"], "size_m": 0.05, "reach_m": 0.0}]
    assert FA._off_coarse(g, [1, 2], zones, 0.02, lambda n: [int(str(n).split("_")[1])]) == [1, 2]
