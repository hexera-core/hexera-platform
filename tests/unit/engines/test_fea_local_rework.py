"""VER-mark24 behind FEA_LOCAL_REWORK: a change at marks made on the delivered mesh, every other element as it was."""
import json

import numpy as np
import pytest

gmsh = pytest.importorskip("gmsh")

from meshpipeline.engines import fea_local_rework as FLR  # noqa: E402
from meshpipeline.engines import mark_measure as MM  # noqa: E402


def _note(kind, *, job="parent1", ordinal=1, faces=(), picked=False, center=(0.006, 0.006, 0.006), radius=0.004,
          **ask):
    return {"text": f"{kind} here", "change_of": job, "faces": [{"id": f"Face_{f}"} for f in faces],
            "mark": {"ordinal": ordinal, "center_m": list(center), "radius_m": radius, "picked": picked,
                     "ask": {"kind": kind, **ask}}}


def test_setting_is_on_unless_off(monkeypatch):
    # D20: on by default; "off" turns it off, and a value that is not on | off is off
    monkeypatch.delenv(FLR.SETTING, raising=False)
    assert FLR.enabled()
    monkeypatch.setenv(FLR.SETTING, "off")
    assert not FLR.enabled()
    monkeypatch.setenv(FLR.SETTING, "on")
    assert FLR.enabled()
    monkeypatch.setenv(FLR.SETTING, "yes")
    assert not FLR.enabled()


def test_only_marks_asking_a_local_change_are_local():
    assert FLR.local_asks({"user_notes": [{"text": "a note"}]}) is None                   # not a change
    asks = FLR.local_asks({"user_notes": [_note("finer", factor=0.5), _note("quality", ordinal=2, faces=[3])]})
    assert [a["kind"] for a in asks] == ["finer", "quality"] and asks[1]["faces"] == [3]
    whole = {"text": "finer overall", "change_of": "parent1"}
    assert FLR.local_asks({"user_notes": [_note("finer"), whole]}) is None               # the whole part: rebuild
    assert FLR.local_asks({"user_notes": [_note("layers", layers=3)]}) is None            # not a local ask
    assert FLR.local_asks({"user_notes": [_note("finer", also=[{"kind": "quality"}])]}) is None
    # a change of a change: only the latest change's notes count
    older = _note("layers", job="grandparent", layers=3)
    assert [a["kind"] for a in FLR.local_asks({"user_notes": [older, _note("coarser", factor=2.0)]})] == ["coarser"]


@pytest.fixture(scope="module")
def parent(tmp_path_factory):
    d = tmp_path_factory.mktemp("parent")
    gmsh.initialize(["-noenv"], readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("plate")
        box = gmsh.model.occ.addBox(0, 0, 0, 0.04, 0.02, 0.006)
        hole = gmsh.model.occ.addCylinder(0.02, 0.01, -0.001, 0, 0, 0.008, 0.003)
        gmsh.model.occ.cut([(3, box)], [(3, hole)])
        gmsh.model.occ.synchronize()
        gmsh.write(str(d / "geometry.step"))
        gmsh.model.addPhysicalGroup(3, [t for _d, t in gmsh.model.getEntities(3)], name="solid")
        gmsh.model.addPhysicalGroup(2, [t for _d, t in gmsh.model.getEntities(2)], name="free")
        gmsh.option.setNumber("Mesh.MeshSizeMax", 0.003)
        gmsh.model.mesh.generate(3)
        gmsh.model.mesh.setOrder(2)
        gmsh.write(str(d / "mesh.msh"))
    finally:
        gmsh.finalize()
    return d


def test_rework_changes_the_mark_only_and_writes_the_routes_files(parent, tmp_path, monkeypatch):
    import shutil

    from meshpipeline.engines.gmsh import fea_region_tools as RT
    ws = tmp_path / "ws"
    ws.mkdir()
    shutil.copy(parent / "geometry.step", ws / "geometry.step")
    monkeypatch.setattr(MM, "previous_mesh", lambda _ws, job: parent if job == "parent1" else None)
    state = {"user_notes": [_note("finer", factor=0.5)]}
    done = FLR.rework(ws, state, {})
    assert done and done["rows"][0]["status"] in ("done", "partly"), done
    for name in ("mesh.msh", "mesh.inp", "quality.json"):
        assert (ws / name).is_file(), name
    q = json.loads((ws / "quality.json").read_text())
    assert q["fea_local_rework"]["marks"][0]["frozen_ok"] is True
    assert q["cells"] == done["elements"] and q["min_sicn"] > 0
    # every element away from the mark is the parent's, node for node
    m0, _c = RT.load_run(parent)
    m1, _c = RT.load_run(ws)
    far = RT.region_from_box(m0, (0.025, -1, -1), (1, 1, 1))
    e1 = {tuple(r) for r in np.asarray(m1.elements).tolist()}
    assert all(tuple(r) in e1 for r in np.asarray(m0.elements)[sorted(far.elements)].tolist())
    assert len(m1.elements) > len(m0.elements)


def test_an_area_that_is_most_of_the_part_re_meshes_the_whole_part_and_says_so(parent, tmp_path, monkeypatch):
    """VER-mark27: the area asked, with the room its size needs to blend in, replacing more than half the part is
    not a local change - None (the run re-meshes the whole part), the plain sentence left for the run to say, and
    no "as it was" in it."""
    import shutil
    ws = tmp_path / "ws"
    ws.mkdir()
    shutil.copy(parent / "geometry.step", ws / "geometry.step")
    monkeypatch.setattr(MM, "previous_mesh", lambda _ws, job: parent if job == "parent1" else None)
    state = {"user_notes": [_note("finer", factor=0.3, center=(0.02, 0.01, 0.003), radius=0.012)]}
    assert FLR.rework(ws, state, {}) is None
    said = FLR.whole_said(ws)
    assert said and "whole part was re-meshed" in said and "most of it" in said and "as it was" not in said
    assert not (ws / "mesh.msh").exists()
    # a later local change clears the sentence
    state = {"user_notes": [_note("finer", factor=0.7, radius=0.002)]}
    FLR.rework(ws, state, {})
    assert FLR.whole_said(ws) is None


def test_the_share_counts_the_areas_once(parent):
    from meshpipeline.engines.gmsh import fea_region_tools as RT
    mesh, cad = RT.load_run(parent)
    a = RT.region_from_ball(mesh, np.array([0.006, 0.006, 0.003]), 0.004)
    one = FLR.whole_share(RT, mesh, [{"region": a}])
    assert 0 < one < 1 and FLR.whole_share(RT, mesh, [{"region": a}, {"region": a}, None]) == one
    if cad is not None:
        cad.close()


def test_only_a_size_the_user_typed_is_passed_on_as_typed(parent, monkeypatch):
    """VER-mark30: a mark's typed size reaches the tool as typed (met as typed); finer / coarser are our own sizes."""
    from meshpipeline.engines.gmsh import fea_region_tools as RT
    mesh, cad = RT.load_run(parent)
    core = RT.region_from_ball(mesh, np.array([0.006, 0.006, 0.003]), 0.004)
    seen = []
    monkeypatch.setattr(RT, "apply_tool", lambda m, c, name, args: seen.append(args.get("typed")))
    for ask, want in (({"kind": "size", "size_mm": 1.0}, True), ({"kind": "finer", "factor": 0.5}, False),
                      ({"kind": "coarser", "factor": 2.0}, False)):
        FLR._one(RT, mesh, cad, ask, FLR.plan_core(RT, mesh, core, ask))
        assert seen[-1] is want, ask
    if cad is not None:
        cad.close()


def test_rework_leaves_the_rebuild_when_nothing_can_be_made(parent, tmp_path, monkeypatch):
    monkeypatch.setattr(MM, "previous_mesh", lambda _ws, job: None)
    assert FLR.rework(tmp_path, {"user_notes": [_note("finer", factor=0.5)]}, {}) is None
    assert FLR.rework(tmp_path, {"user_notes": [{"text": "finer overall", "change_of": "p"}]}, {}) is None
