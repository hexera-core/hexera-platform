"""VER-mark36: a face picked on an assembly is named Part_k_Face_j; the mesh's surfaces are gmsh's tags. Every mark on
a 14-part assembly measured nothing before or after (dev, 14 Dec), so a "twice the size" ask was applied to the rules'
plan size instead of the size the mesh really had there. Now the names are read: from the run's own quality.json, or -
for a delivered mesh fetched for a change, which has none beside it - by tying the sidecar's faces to the mesh's own
surfaces by area and centre. A small made-up two-part mesh, built with gmsh here.
"""
from __future__ import annotations

import json

import pytest

from meshpipeline.engines import mark_measure as MM

gmsh = pytest.importorskip("gmsh")


def _two_parts(path, size: float) -> tuple[list[dict], dict[str, list[int]]]:
    """Two boxes side by side, fragmented so they share a face, surface-meshed at `size` (metres) into `path`. The
    sidecar's surface rows ({names, area_m2, centroid_m}) and the name -> tags map the adapter writes."""
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("two_parts")
        a = gmsh.model.occ.addBox(0.0, 0.0, 0.0, 0.1, 0.05, 0.02)
        b = gmsh.model.occ.addBox(0.1, 0.0, 0.0, 0.08, 0.05, 0.03)
        gmsh.model.occ.fragment([(3, a)], [(3, b)])
        gmsh.model.occ.synchronize()
        rows, tags, count = [], {}, {}
        for _d, t in gmsh.model.getEntities(2):
            up, _down = gmsh.model.getAdjacencies(2, t)
            names = []
            for v in sorted(int(x) for x in up):
                count[v] = count.get(v, 0) + 1
                names.append(f"Part_{v}_Face_{count[v]}")
            for nm in names:
                tags.setdefault(nm, []).append(int(t))
            rows.append({"names": names, "area_m2": float(gmsh.model.occ.getMass(2, t)),
                         "centroid_m": [float(x) for x in gmsh.model.occ.getCenterOfMass(2, t)]})
        gmsh.option.setNumber("Mesh.MeshSizeMax", size)
        gmsh.option.setNumber("Mesh.MeshSizeMin", size)
        gmsh.model.mesh.generate(2)
        path.parent.mkdir(parents=True, exist_ok=True)
        gmsh.write(str(path))
    finally:
        gmsh.finalize()
    return rows, tags


def _setup(tmp_path):
    ws = tmp_path / "ws"
    prev = ws / MM.PREV_DIR / "job-before"
    rows, tags = _two_parts(prev / MM.MESH, 0.005)
    _rows, tags_now = _two_parts(ws / MM.MESH, 0.02)
    (ws / "assembly.json").write_text(json.dumps({"surfaces": rows}))
    (ws / "quality.json").write_text(json.dumps({"fea": {"assembly": {"face_tags": tags_now}}}))
    return ws, prev, rows, tags


def test_a_face_named_part_k_face_j_is_measured_before_and_after(tmp_path):
    ws, prev, _rows, tags = _setup(tmp_path)
    # a face of part 2 that touches nothing (its own flat face): measured on the delivered mesh fetched for the
    # change (no quality.json beside it - the sidecar tied to its surfaces) and on this run's mesh (its own map)
    face = next(n for n, ts in tags.items() if n.startswith("Part_2_") and len(ts) == 1
                and sum(t in ts for v in tags.values() for t in v) == 1)
    before, after = MM.size_at(prev, [face]), MM.size_at(ws, [face])
    assert before is not None and after is not None
    assert 2.5 < before < 6.0 and after > 1.5 * before
    assert MM.judge(before, after, "coarser") == "changed"
    # the name stands for the very surface its run named
    s = MM.surface(prev)
    assert MM.keys_of(s, [face]) == [f"Face_{tags[face][0]}"]
    # a face's tag name still reads as it did (a single part's faces)
    assert MM.keys_of(s, [f"Face_{tags[face][0]}"]) == [f"Face_{tags[face][0]}"]


def test_the_sidecar_out_of_order_is_tied_by_area_and_centre(tmp_path):
    ws, prev, rows, tags = _setup(tmp_path)
    (ws / "assembly.json").write_text(json.dumps({"surfaces": list(reversed(rows))}))
    MM._CACHE.clear()
    s = MM.surface(prev)
    for name, ts in tags.items():
        assert sorted(MM.keys_of(s, [name])) == sorted(f"Face_{t}" for t in ts), name


def test_a_face_no_surface_matches_is_not_measured_never_guessed(tmp_path):
    ws, prev, rows, _tags = _setup(tmp_path)
    bad = [dict(r) for r in rows] + [{"names": ["Part_9_Face_1"], "area_m2": 4.0, "centroid_m": [5.0, 5.0, 5.0]}]
    (ws / "assembly.json").write_text(json.dumps({"surfaces": bad}))
    MM._CACHE.clear()
    assert MM.size_at(prev, ["Part_9_Face_1"]) is None
    assert MM.size_at(prev, ["Part_1_Face_1"]) is not None


def test_the_marks_rows_are_measured_on_an_assembly(tmp_path):
    ws, prev, _rows, tags = _setup(tmp_path)
    face = next(n for n in tags if n.startswith("Part_1_"))
    plan = {"requirements": {"status": "used", "requirements": {
        "local": [{"id": "m1", "what": "coarser", "mark": 1, "faces": [face], "factor": 2.0, "change_of": "job-before"}],
        "rows": []}}}
    from meshpipeline.engines import mesh_requirements as MR
    plan["requirements"] = MR.section("used", requirements=plan["requirements"]["requirements"])
    rows = [{"ordinal": 1, "kind": "coarser", "status": "partly", "said": "x",
             "measured": [{"what": "element size at the mark", "before": None, "after": None, "unit": "mm"}]}]
    (row,) = MM.mark_rows(ws, rows, plan, prev)
    assert row["status"] == "done" and row["measured"][0]["before"] and row["measured"][0]["after"]
