"""VER-mark35: a mark asked finer ALONG AN EDGE is a band along that whole edge on the whole re-mesh (it was a ball)."""
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines import fea_plan as P
from meshpipeline.engines import fea_size_field as SF
from meshpipeline.engines import mesh_requirements as MR


def _mark(words: str, **ask) -> dict:
    return {"center_m": [0.05, 0.0, 0.01], "radius_m": 0.004, "ordinal": 1,
            "ask": {"kind": "finer", "words": words, **ask}}


def test_the_marks_spot_says_when_the_ask_runs_along_the_edge():
    assert MR._spot_of(_mark("finer here")) == {"spot_m": [0.05, 0.0, 0.01, 0.004]}
    assert MR._spot_of(_mark("finer along this edge"))["spot_along"] is True
    # the model's reading stands when it read the mark
    assert MR._spot_of(_mark("make this lip crisp", along="edge", understood="finer along the lip"))["spot_along"]
    assert "spot_along" not in MR._spot_of(_mark("finer along this edge", understood="finer at the spot only"))
    assert "spot_along" not in MR._spot_of({**_mark("coarser along this edge"),
                                            "ask": {"kind": "coarser", "words": "coarser along this edge"}})
    assert MR._spot_of({**_mark("finer along this edge"), "picked": True}) == {}


def _zones(along: bool) -> list[dict]:
    sizes = {"Feature_1": {"min_m": 0.001, "max_m": 0.001, "scale": 0.5, "faces": ["Face_1", "Face_2"],
                           "spot_m": [0.05, 0.0, 0.01, 0.004], **({"spot_along": True} if along else {})}}
    return [z for z in P.user_sized([], sizes) if z.get("kind") == "mark_spot"]


def test_the_plan_marks_the_zone_and_the_size_field_groups_it_as_one_edge():
    ball, band = _zones(False), _zones(True)
    assert len(ball) == len(band) == 2 and all("along" not in z and z["rule"] == "VER-mark13" for z in ball)
    assert all(z["along"] == "edge" and z["rule"] == "VER-mark35" for z in band)
    g_ball = [g for g in SF.group_zones(ball) if g.get("balls")]
    assert len(g_ball) == 2 and not any(g.get("along") for g in SF.group_zones(ball))
    (g,) = SF.group_zones(band)
    assert g["edge"] and g["along"] == [0.05, 0.0, 0.01, 0.004] and g["faces"] == ["Face_1", "Face_2"]
    assert g["reach"] == 0.004 and g["size"] == 0.001 and g["spot_reach"] > 0 and not g.get("balls")
    # never held farther in than 10 elements of its own size (PLAN-fea-44), however big the mark
    wide = [{**z, "radius_m": 0.05} for z in band]
    assert SF.group_zones(wide)[0]["reach"] == pytest.approx(10 * 0.001)


def _box_surface():
    """A 100 x 40 x 20 mm block as the estimate's surface: two triangles a face, welded, each face its own label."""
    from types import SimpleNamespace
    xyz = np.array([[x, y, z] for z in (0, 20.0) for y in (0, 40.0) for x in (0, 100.0)])
    quads = {"Face_1": (0, 1, 3, 2), "Face_2": (4, 5, 7, 6), "Face_3": (0, 1, 5, 4), "Face_4": (2, 3, 7, 6),
             "Face_5": (0, 2, 6, 4), "Face_6": (1, 3, 7, 5)}
    tris, label = [], []
    for k, q in enumerate(quads.values()):
        tris += [[q[0], q[1], q[2]], [q[0], q[2], q[3]]]
        label += [k, k]
    return SimpleNamespace(xyz=xyz, tris=np.array(tris), label=np.array(label), names=list(quads))


def test_the_estimates_size_field_counts_the_band_the_mesher_builds():
    """The plan's count is of the run's mesh: the same edge, held along its whole length (it was a ball there too)."""
    surf = _box_surface()

    def field(along, at=(0.033, 0.0, 0.02)):
        sizes = {"Feature_1": {"min_m": 0.001, "max_m": 0.001, "scale": 0.5, "faces": ["Face_2", "Face_3"],
                               "spot_m": [*at, 0.004], **({"spot_along": True} if along else {})}}
        return SF.SizeField(surf, P.user_sized([], sizes), growth=1.3)

    far = np.array([[0.09, 0.0, 0.02], [0.09, 0.003, 0.02], [0.09, 0.0, 0.017]])     # the edge's far end, 3 mm in
    assert np.allclose(field(True).zone_size(far), 0.001)
    assert np.all(field(False).zone_size(far) > 0.004)                                # a ball: nothing held there
    off = np.array([[0.09, 0.03, 0.02]])                                              # 30 mm from the edge
    assert field(True).zone_size(off)[0] > 0.004
    a, b = field(True)._edge_along(["Face_2", "Face_3"], [0.033, 0.0, 0.02, 0.004])
    assert len(a) == 1 and np.linalg.norm(b - a) == pytest.approx(0.1)                # one edge, corner to corner
    # no edge through the mark (the middle of the top): the ball, as the mesher makes it
    mid = field(True, at=(0.05, 0.02, 0.02))
    assert mid.zone_size(np.array([[0.05, 0.02, 0.02]]))[0] == pytest.approx(0.001)
    assert mid.zone_size(far)[0] > 0.004


@pytest.fixture
def block():
    """A 100 x 40 x 20 block with one long edge rounded off: its top's other long edge is one straight CAD edge."""
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("b")
    gmsh.model.occ.addBox(0, 0, 0, 0.1, 0.04, 0.02)
    gmsh.model.occ.synchronize()
    yield gmsh
    gmsh.finalize()


def _edge_len(gmsh, curves) -> float:
    return float(sum(gmsh.model.occ.getMass(1, c) for c in curves))


def test_the_edge_through_a_mark_is_found_and_ends_at_the_parts_corners(block):
    from meshpipeline.engines.gmsh import fea_adapter as A
    faces = [t for _d, t in block.model.getEntities(2)]
    # a mark on the top's long edge at y = 0, a third of the way along it
    got = A.edge_at(block, faces, [0.033, 0.0, 0.02, 0.004])
    assert len(got) == 1 and _edge_len(block, got) == pytest.approx(0.1)
    x0, y0, z0, x1, y1, z1 = block.model.getBoundingBox(1, got[0])
    assert abs(y0) < 1e-6 and abs(y1) < 1e-6 and z0 == pytest.approx(0.02, abs=1e-6)
    # a mark in the middle of the top: no edge inside its radius
    assert A.edge_at(block, faces, [0.05, 0.02, 0.02, 0.004]) == []


def test_a_rim_is_followed_all_the_way_round_and_a_seam_is_no_edge():
    gmsh = pytest.importorskip("gmsh")
    from meshpipeline.engines.gmsh import fea_adapter as A
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("c")
        box = gmsh.model.occ.addBox(0, 0, 0, 0.1, 0.06, 0.02)
        # a slot: its rim is two lines and two half circles, four CAD curves, every joint smooth
        a = gmsh.model.occ.addCylinder(0.03, 0.03, 0, 0, 0, 0.02, 0.01)
        b = gmsh.model.occ.addCylinder(0.07, 0.03, 0, 0, 0, 0.02, 0.01)
        m = gmsh.model.occ.addBox(0.03, 0.02, 0, 0.04, 0.02, 0.02)
        gmsh.model.occ.cut([(3, box)], [(3, a), (3, b), (3, m)])
        gmsh.model.occ.synchronize()
        faces = [t for _d, t in gmsh.model.getEntities(2)]
        got = A.edge_at(gmsh, faces, [0.05, 0.02, 0.02, 0.003])               # on the slot's top rim, on a straight
        want = 2 * 0.04 + 2 * np.pi * 0.01
        assert len(got) >= 4 and _edge_len(gmsh, got) == pytest.approx(want, rel=1e-3)
        assert all(gmsh.model.getBoundingBox(1, c)[2] == pytest.approx(0.02, abs=1e-6) for c in got)   # top rim only
        # half way down the slot's round end, on its seam if it has one: no edge there
        assert A.edge_at(gmsh, faces, [0.02, 0.03, 0.01, 0.003]) == []
    finally:
        gmsh.finalize()


def test_the_size_field_holds_the_size_along_the_whole_edge_not_in_a_ball(block):
    from meshpipeline.engines.gmsh import fea_adapter as A
    surfaces = {t for _d, t in block.model.getEntities(2)}
    top = next(t for t in surfaces if block.model.getBoundingBox(2, t)[2] == pytest.approx(0.02, abs=1e-6))
    side = next(t for t in surfaces if block.model.getBoundingBox(2, t)[4] == pytest.approx(0.0, abs=1e-6))
    sizes = {"Feature_1": {"min_m": 0.001, "max_m": 0.001, "scale": 0.5, "faces": [f"Face_{top}", f"Face_{side}"],
                           "spot_m": [0.033, 0.0, 0.02, 0.004], "spot_along": True}}

    def at(points, along):
        """The built surface mesh's element size (median edge of the top's triangles) near each point."""
        s = {k: {kk: vv for kk, vv in v.items() if along or kk != "spot_along"} for k, v in sizes.items()}
        plan = {"base_size_m": 0.008, "growth": 1.3, "zones": P.user_sized([], s)}
        block.model.mesh.clear()
        for f in block.model.mesh.field.list():
            block.model.mesh.field.remove(f)
        bg = A.size_fields(block, plan, surfaces)
        made = [dict(m) for m in A._MARK_EDGES]
        block.model.mesh.field.setAsBackgroundMesh(bg)
        for k in ("MeshSizeExtendFromBoundary", "MeshSizeFromPoints", "MeshSizeFromCurvature"):
            block.option.setNumber(f"Mesh.{k}", 0)
        block.option.setNumber("Mesh.MeshSizeMax", 0.008)
        block.model.mesh.generate(2)
        tags, xyz, _u = block.model.mesh.getNodes()
        X = dict(zip((int(t) for t in tags), np.asarray(xyz).reshape(-1, 3), strict=True))
        tri = np.asarray(block.model.mesh.getElements(2, top)[2][0], dtype=int).reshape(-1, 3)
        P3 = np.array([[X[int(n)] for n in row] for row in tri])
        mid = P3.mean(axis=1)
        size = np.linalg.norm(P3 - np.roll(P3, 1, axis=1), axis=2).mean(axis=1)
        return [float(np.median(size[np.linalg.norm(mid - np.asarray(p), axis=1) < 0.003])) for p in points], made

    pts = [(0.033, 0.002, 0.02), (0.09, 0.002, 0.02), (0.06, 0.002, 0.02), (0.09, 0.03, 0.02)]
    band, made = at(pts, True)
    assert made and made[0]["made"] == "edge" and made[0]["curves"] == 1
    assert max(band[:3]) < 0.0016 and band[3] > 0.004              # 1 mm all along the edge, coarse away from it
    ball, none = at(pts, False)
    assert not none and ball[0] < 0.0016 and ball[1] > 0.004       # was: a ball - the far end of the edge untouched


def test_no_edge_through_the_mark_is_the_ball_and_told(block):
    from meshpipeline.engines.gmsh import fea_adapter as A
    surfaces = {t for _d, t in block.model.getEntities(2)}
    top = next(t for t in surfaces if block.model.getBoundingBox(2, t)[2] == pytest.approx(0.02, abs=1e-6))
    sizes = {"Feature_1": {"min_m": 0.001, "max_m": 0.001, "scale": 0.5, "faces": [f"Face_{top}"],
                           "spot_m": [0.05, 0.02, 0.02, 0.004], "spot_along": True}}
    plan = {"base_size_m": 0.008, "growth": 1.3, "zones": P.user_sized([], sizes)}
    assert A.size_fields(block, plan, surfaces) is not None
    assert A._MARK_EDGES and A._MARK_EDGES[0]["made"] == "ball" and A._MARK_EDGES[0]["curves"] == 0


def test_the_reply_says_along_the_edge_only_when_an_edge_runs_through_the_spot():
    from types import SimpleNamespace

    from meshpipeline.engines import fea_requirements as FR
    xyz = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1.0]]) * 1e-3
    mesh = SimpleNamespace(node_ids=np.array([1, 2, 3, 4]), xyz=xyz,
                           faces={1: np.array([[1, 2, 3]]), 2: np.array([[1, 2, 4]])})
    spot = [0.0003, 0.0002, 0.0002, 0.001]
    assert FR.spot_words(mesh, spot, False, mm_per_unit=1.0) == "the spot you marked"
    assert FR.spot_words(mesh, spot, True, mm_per_unit=1000.0).startswith("the edge through the spot you marked")
    one = SimpleNamespace(node_ids=mesh.node_ids, xyz=xyz, faces={1: mesh.faces[1]})
    assert "no edge of the part runs through it" in FR.spot_words(one, spot, True, mm_per_unit=1000.0)
