# Responsibility: Verify the swarm's overlap check (spec 6.8): areas that change a face in common, change faces that
#   share an edge, lie within the one-element margin, or whose extent is not known are never put in one joining
#   build; areas far apart are; the joining passes keep the given order.
from __future__ import annotations

from meshpipeline.engineer import region_swarm as RS

FACES = {
    "F1": {"box_mm": [0, 0, 0, 10, 10, 0], "neighbours": ["F2"]},
    "F2": {"box_mm": [10, 0, 0, 20, 10, 0], "neighbours": ["F1", "F3"]},
    "F3": {"box_mm": [20, 0, 0, 30, 10, 0], "neighbours": ["F2"]},
    "F9": {"box_mm": [200, 0, 0, 210, 10, 0], "neighbours": []},
}


def rw(name, **where):
    return {"region": name, "tool": "improve_quality", "where": where}


def test_a_shared_face_overlaps():
    got = RS.overlap(rw("a", faces=["F1", "F2"]), rw("b", faces=["F2"]), FACES, 1.0)
    assert got["overlap"] and "F2" in got["why"]


def test_faces_that_share_an_edge_overlap():
    got = RS.overlap(rw("a", faces=["F1"]), rw("b", faces=["F2"]), FACES, 0.1)
    assert got["overlap"] and "share an edge" in got["why"]


def test_the_one_element_margin():
    a, b = rw("a", faces=["F1"]), rw("b", faces=["F3"])     # 10 mm apart, not neighbours
    assert not RS.overlap(a, b, FACES, 4.0)["overlap"]
    near = RS.overlap(a, b, FACES, 12.0)
    assert near["overlap"] and near["gap_mm"] == 10.0 and "margin" in near["why"]


def test_reach_grows_an_area():
    a = {"region": "a", "tool": "layers", "where": {"faces": ["F1"]}, "args": {"reach_mm": 8}}
    assert RS.overlap(a, rw("b", faces=["F3"]), FACES, 4.0)["overlap"]


def test_points_and_boxes():
    a = rw("a", point=[0, 0, 0], radius_mm=5)
    b = rw("b", box=[20, 0, 0, 30, 10, 10])
    got = RS.overlap(a, b, FACES, 2.0)
    assert not got["overlap"] and got["gap_mm"] == 15.0
    assert RS.overlap(a, rw("c", box=[6, -1, -1, 9, 1, 1]), FACES, 2.0)["overlap"]


def test_an_unknown_extent_is_kept_apart():
    got = RS.overlap(rw("a", faces=["F77"]), rw("b", faces=["F9"]), FACES, 1.0)
    assert got["overlap"] and "not known" in got["why"]
    assert RS.overlap(rw("a", faces=["F1"]), rw("b", faces=["F9"]), {}, 1.0)["overlap"]


def test_the_margin_is_the_largest_element_size_known():
    reworks = [{"tool": "remesh_size", "where": {"faces": ["F1"]}, "args": {"size_mm": 2.5}}, rw("b", faces=["F3"])]
    assert RS.margin_mm(reworks, {"size_median_mm": 3.1, "base_size_mm": 4.0}) == (3.1, "the base build's median "
                                                                                       "element size")
    assert RS.margin_mm(reworks, {}) == (2.5, "rework 1's size_mm")
    assert RS.margin_mm(reworks, {"base_size_mm": 4.0}, element_mm=6)[0] == 6.0
    assert RS.margin_mm([rw("a", faces=["F1"])], {}) == (0.0, "")


def test_join_passes_keep_order_and_split_only_what_overlaps():
    reworks = [rw("a", faces=["F1"]), rw("b", faces=["F9"]), rw("c", faces=["F2"]), rw("d", faces=["F3"])]
    found = RS.pairs(reworks, FACES, 1.0)
    clash = {(p["a"], p["b"]) for p in found if p["overlap"]}
    assert clash == {(0, 2), (2, 3)}
    # d overlaps c, so it comes after c's build even though it is clear of a and b
    assert RS.join_passes(reworks, found) == [[0, 1], [2], [3]]
    far = [rw("a", faces=["F1"]), rw("b", faces=["F9"])]
    assert RS.join_passes(far, RS.pairs(far, FACES, 1.0)) == [[0, 1]]


def test_the_command_names_the_base_by_its_number():
    c = RS.command({"tool": "remesh_size", "where": {"faces": ["F1"]}, "args": {"size_mm": 2}}, 14)
    assert c == {"op": "rework", "base": "#14", "tool": "remesh_size", "where": {"faces": ["F1"]},
                 "args": {"size_mm": 2}}


def test_faces_of_reads_the_parts_reading(tmp_path):
    import io
    import json
    import tarfile

    from meshpipeline.artifact_keys import engineer_chat_key
    buf = io.BytesIO()
    data = json.dumps({"faces": [{"id": "F1", "box_mm": [0, 0, 0, 1, 1, 1], "neighbours": ["F2"], "area_mm2": 1}]})
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo("scene/scene.json")
        info.size = len(data.encode())
        tar.addfile(info, io.BytesIO(data.encode()))

    class Store:
        def exists(self, *, object_key):
            return object_key == engineer_chat_key("s1", "preread.tar.gz")

        def get_bytes(self, *, object_key):
            return buf.getvalue()
    assert RS.faces_of("s1", Store()) == {"F1": {"box_mm": [0, 0, 0, 1, 1, 1], "neighbours": ["F2"]}}
    assert RS.faces_of("s2", Store()) == {}
