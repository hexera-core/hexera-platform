"""VER-mark21 / RUN-7: a change sent back on a big delivered mesh is judged on both meshes.

dev, 14 Dec (change 54df4b16 of a 1.58 M-element, 14-part assembly): the mesh changed as asked (two faces 0.084 -> 0.17
mm, two holes about halved), but every face row said "the size the last mesh had there is not known", Elsewhere said
"the last mesh could not be read", and the closing message said each face "was not measured on the built mesh". The last
mesh WAS read (1,580,753 elements); it was THIS run's mesh.msh (305 MB) that stayed in the exchange bucket
(engines/bucket_files, RUN-7), with only its surface-only stand-in (review_surface.msh) on the worker. Now the stand-in is
measured in its place, a side measured nowhere takes the row's own number, a row with both sizes known is judged by
them, and a "try" example is worked out from the size measured there. Small made-up meshes, built with gmsh here.
"""
from __future__ import annotations

import json

import pytest

from meshpipeline.application import mark_results as MRS
from meshpipeline.engines import mark_measure as MM
from meshpipeline.engines import mesh_requirements as MR
from meshpipeline.engines.bucket_files import REVIEW_SURFACE_FILE

gmsh = pytest.importorskip("gmsh")

JOB = "job-before"


def _two_parts(path, size: float) -> tuple[list[dict], dict[str, list[int]], int]:
    """Two boxes side by side sharing a face, surface-meshed at `size` (metres) into `path`: the sidecar's surface rows,
    the name -> tags map the adapter writes, and the triangle count."""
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
        _t, etags, _n = gmsh.model.mesh.getElements(2)
        tris = int(sum(len(x) for x in etags))
        path.parent.mkdir(parents=True, exist_ok=True)
        gmsh.write(str(path))
    finally:
        gmsh.finalize()
    return rows, tags, tris


def _lone_face(tags: dict[str, list[int]], part: int) -> str:
    """A face of `part` that is one surface no other name shares (its own outside face)."""
    return next(n for n, ts in tags.items() if n.startswith(f"Part_{part}_") and len(ts) == 1
                and sum(t in ts for v in tags.values() for t in v) == 1)


def _setup(tmp_path, *, before_m: float = 0.005, after_m: float = 0.01, cells_now: int = 4321):
    """A change run's workspace whose own mesh stayed in the bucket (only its stand-in and quality.json here), and the
    delivered mesh it was asked on, fetched into previous_mesh/<job>."""
    MM._CACHE.clear()
    ws = tmp_path / "ws"
    prev = ws / MM.PREV_DIR / JOB
    rows, tags, tris_before = _two_parts(prev / MM.MESH, before_m)
    _r, tags_now, _n = _two_parts(ws / REVIEW_SURFACE_FILE, after_m)
    (ws / "assembly.json").write_text(json.dumps({"surfaces": rows}))
    (ws / "quality.json").write_text(json.dumps({"cells": cells_now, "fea": {"assembly": {"face_tags": tags_now}}}))
    return ws, prev, tags, tris_before


def _plan(face: str, what: str) -> dict:
    return {"requirements": MR.section("used", requirements={
        "local": [{"id": "m1", "what": what, "mark": 1, "faces": [face], "factor": 2.0 if what == "coarser" else 0.5,
                   "change_of": JOB}], "rows": []}),
        "finer": [{"id": "Pick_1", "name": "the face you picked", "faces": [face], "change": True,
                   **({"coarser": True} if what == "coarser" else {})}]}


def _row(before=None, after=None, kind: str = "size") -> dict:
    return {"ordinal": 1, "kind": kind, "status": "partly", "said": "elements on the flat face are about 0.17 mm",
            "measured": [{"what": "element size at the mark", "before": before, "after": after, "unit": "mm"}]}


# (a) this run's mesh kept in the bucket is measured on its stand-in; nothing that cannot be had fails the run -------

def test_a_mesh_kept_in_the_bucket_is_measured_on_its_surface_stand_in(tmp_path):
    ws, _prev, tags, _n = _setup(tmp_path)
    assert not (ws / MM.MESH).exists()
    path, stand_in = MM.mesh_file(ws)
    assert stand_in and path.name == REVIEW_SURFACE_FILE
    s = MM.surface(ws)
    assert s is not None and s["stand_in"] is True
    # the count is the run's own (the stand-in holds the surface only), never its triangles
    assert s["cells"] == 4321
    after = MM.size_at(ws, [_lone_face(tags, 2)])
    assert after is not None and 7.0 < after < 13.0


def test_a_full_mesh_beside_its_stand_in_is_the_one_measured(tmp_path):
    ws, prev, _tags, tris = _setup(tmp_path)
    (ws / MM.MESH).write_bytes((prev / MM.MESH).read_bytes())
    path, stand_in = MM.mesh_file(ws)
    assert path.name == MM.MESH and not stand_in
    assert MM.surface(ws)["cells"] == tris


def test_a_previous_mesh_that_cannot_be_had_is_none_and_never_raises(tmp_path, monkeypatch):
    from meshpipeline.contracts import object_storage
    def no_store():
        raise object_storage.StorageError("no object store configured")

    monkeypatch.setattr(object_storage, "get_object_store", no_store)
    assert MM.previous_mesh(tmp_path, "job-nowhere") is None
    # one already in the workspace is used as it is, with no store at all
    _rows, _tags, _n = _two_parts(tmp_path / MM.PREV_DIR / JOB / MM.MESH, 0.01)
    assert MM.previous_mesh(tmp_path, JOB) == tmp_path / MM.PREV_DIR / JOB


def test_a_mesh_that_cannot_be_read_is_not_measured_and_the_row_keeps_its_own_numbers(tmp_path):
    ws, prev, tags, _n = _setup(tmp_path)
    (ws / REVIEW_SURFACE_FILE).write_text("not a mesh")
    MM._CACHE.clear()
    assert MM.surface(ws) is None
    face = _lone_face(tags, 2)
    # this run's side not measured here: the row's own number for it (the mesher's check) stands
    (row,) = MM.mark_rows(ws, [_row(after=10.0, kind="coarser")], _plan(face, "coarser"), prev)
    assert row["status"] == "done" and row["measured"][0]["after"] == 10.0
    assert 4.0 < row["measured"][0]["before"] < 6.0


# (b) a face made twice as coarse, both sizes known: done, with both numbers ------------------------------------

def test_a_face_made_twice_as_coarse_reads_done_with_both_numbers(tmp_path):
    ws, prev, tags, _n = _setup(tmp_path, before_m=0.005, after_m=0.01)
    face = _lone_face(tags, 2)
    (row,) = MM.mark_rows(ws, [_row(kind="coarser")], _plan(face, "coarser"), prev)
    assert row["status"] == "done", row
    m = row["measured"][0]
    # (a 10 mm mesh on this small face has some diagonal edges: its median distinct edge is about 7 mm)
    assert 4.0 < m["before"] < 6.0 and 6.5 < m["after"] < 12.0 and m["after"] / m["before"] >= 1.3
    assert row["said"].startswith("The face you picked went from about ") and " mm to about " in row["said"]


def test_a_row_with_the_last_size_known_is_judged_not_said_unknown():
    """The rows' own judge (no size aimed at): 0.084 -> 0.164 mm asked coarser is done, in those words."""
    rep = {"rows": [{"id": "r1", "mark": 1, "applied": True, "met": None, "measured": 0.164, "before_mm": 0.084,
                     "mark_ask": "coarser", "delivered": "elements on the flat face, 5 × 4.25 mm are about 0.16 mm"}]}
    (row,) = MR.mark_rows(rep)
    assert row["status"] == "done"
    assert row["said"] == "elements on the flat face, 5 × 4.25 mm went from about 0.084 mm to about 0.16 mm"
    assert "not known" not in row["said"]
    assert row["measured"] == [{"what": "element size at the mark", "before": 0.084, "after": 0.164, "unit": "mm"}]
    # with no way asked known, it is not judged (nothing guessed)
    rep["rows"][0].pop("mark_ask")
    (row,) = MR.mark_rows(rep)
    assert row["status"] == "partly" and "not known" in row["said"]


def test_the_closing_line_says_the_rows_numbers_when_this_mesh_cannot_be_read(tmp_path):
    ws, prev, tags, _n = _setup(tmp_path)
    (ws / REVIEW_SURFACE_FILE).unlink()
    MM._CACHE.clear()
    face = _lone_face(tags, 2)
    plan = _plan(face, "coarser")
    (ws / "mark_results.json").write_text(json.dumps([_row(before=5.0, after=10.0, kind="coarser")]))
    known = MM.known_pairs(ws, plan)
    ((key, words),) = MM.finer_lines(ws, plan, prev, known)
    assert key == "fea_finer:Pick_1"
    assert "this one has about 10 mm" in words and "not measured" not in words and "could not" not in words


# (c) a face that did not move: not done, with both numbers ------------------------------------------------------

def test_a_face_that_did_not_move_reads_not_done_with_both_numbers(tmp_path):
    ws, prev, tags, _n = _setup(tmp_path, before_m=0.008, after_m=0.008)
    face = _lone_face(tags, 2)
    (row,) = MM.mark_rows(ws, [_row(kind="coarser")], _plan(face, "coarser"), prev)
    assert row["status"] == "not_done", row
    assert "kept its size: about " in row["said"] and " mm before, about " in row["said"]
    rep = {"rows": [{"id": "r1", "mark": 1, "applied": True, "met": None, "measured": 0.12, "before_mm": 0.121,
                     "mark_ask": "finer", "delivered": "elements on the round face, Ø2 mm are about 0.12 mm"}]}
    (row,) = MR.mark_rows(rep)
    assert row["status"] == "not_done"
    assert row["said"] == "elements on the round face, Ø2 mm kept their size: about 0.12 mm before, about 0.12 mm now"


# (d) the "try" example is a size near the one there, in mm ----------------------------------------------------

def test_the_try_example_is_worked_out_from_the_size_measured_there():
    coarse = {"status": "partly", "asked": {"kind": "coarser"}, "measured": _row(0.084, 0.1667)["measured"]}
    assert MRS.try_words("coarser", coarse) == 'You can try typing a size here, for example "0.33 mm on this face".'
    fine = {"status": "partly", "asked": {"kind": "finer"}, "measured": _row(0.22, 0.12)["measured"]}
    assert MRS.try_words("finer", fine) == 'You can try typing a size here, for example "0.06 mm here".'
    # nothing measured there: no made-up number
    bare = {"status": "partly", "asked": {"kind": "coarser"}, "measured": []}
    assert MRS.try_words("coarser", bare) == MRS.TRY["coarser"] and not any(c.isdigit() for c in MRS.TRY["coarser"])
    # through the row's tidy: a partly row gets the worked-out tip, a done row none
    assert MRS._tidy(dict(coarse, said="x"))["try"].endswith('"0.33 mm on this face".')
    assert "try" not in MRS._tidy(dict(coarse, status="done", said="x"))


# (e) Elsewhere is measured when the previous mesh is there (this one on its stand-in) ----------------------------

def test_elsewhere_is_measured_with_this_mesh_on_its_stand_in(tmp_path):
    ws, prev, tags, tris_before = _setup(tmp_path, before_m=0.005, after_m=0.005, cells_now=999)
    ew = MM.elsewhere(ws, {}, prev, [_lone_face(tags, 2)])
    assert ew["measured"] is True and ew["elements"] == [tris_before, 999]
    assert "could not be read" not in ew["said"]


def test_elsewhere_names_the_mesh_that_could_not_be_read(tmp_path):
    ws, prev, tags, _n = _setup(tmp_path)
    (ws / REVIEW_SURFACE_FILE).unlink()
    MM._CACHE.clear()
    ew = MM.elsewhere(ws, {}, prev, [_lone_face(tags, 2)])
    assert ew["measured"] is False and "this mesh could not be read" in ew["said"]
    ew = MM.elsewhere(ws, {}, None, [])
    assert "neither mesh could be read" in ew["said"]
