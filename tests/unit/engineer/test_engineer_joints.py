# Responsibility: The engineer's joints on an FEA assembly (set_joints): touching parts bonded (shared nodes, Bond
# sets), tied or in contact; parts across a small gap tied; per-part sets in every solver file; the open-joint check in
# quality.json and the build's facts; the command's checks; an assembly writer failure leaves the one-mesh files.
import json
import re

import gmsh
import numpy as np
import pytest

from meshpipeline.engineer import controls as CTL
from meshpipeline.engineer import tools as TOOLS
from meshpipeline.engineer.session import EngineerSession
from meshpipeline.engines import fea_engineer_joints as J
from meshpipeline.engines.fea_engineer import write_delivery


def _two_boxes_mm(path, gap=0.0, order=2):
    """Two 10 mm boxes side by side along x, `gap` mm apart, meshed as the engineer's build does (fragmented)."""
    gmsh.initialize(["-noenv"])
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("two")
        a = gmsh.model.occ.addBox(0, 0, 0, 10, 10, 10)
        b = gmsh.model.occ.addBox(10 + gap, 0, 0, 10, 10, 10)
        gmsh.model.occ.fragment([(3, a)], [(3, b)])
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", 3.0)
        gmsh.model.mesh.generate(3)
        if order == 2:
            gmsh.model.mesh.setOrder(2)
        gmsh.option.setNumber("Mesh.SaveAll", 1)
        gmsh.write(str(path))
        n_nodes = len(gmsh.model.mesh.getNodes()[0])
    finally:
        gmsh.finalize()
    return n_nodes


def _deliver(tmp_path, controls, gap=0.0, order=2):
    n = _two_boxes_mm(tmp_path / "built_mm.msh", gap, order)
    fig = write_delivery(tmp_path, tmp_path / "built_mm.msh", controls=controls, report="")
    files = {k: (tmp_path / f"mesh.{k}").read_text() for k in ("inp", "bdf", "cdb")}
    return fig, files, n


def _inp_nodes(inp: str) -> int:
    block = inp.split("*NODE\n", 1)[1].split("*ELEMENT", 1)[0]
    return len([ln for ln in block.splitlines() if ln and ln[0].isdigit()])


def _per_part_sets(files: dict) -> None:
    inp, bdf, cdb = files["inp"], files["bdf"], files["cdb"]
    for k in (1, 2):
        assert f"*ELEMENT, TYPE=C3D10, ELSET=Part_{k}" in inp
        assert re.search(rf"\*SURFACE, NAME=Part_{k}_Face_\d+, TYPE=ELEMENT", inp)
        assert re.search(rf"^PSOLID\s+{k}\s+{k}\b", bdf, re.M)
        assert re.search(rf"^\$\s+\d+ = Part_{k}_Face_\d+", bdf, re.M)
        assert f"CMBLOCK,PART_{k},ELEM" in cdb
        assert re.search(rf"CMBLOCK,PART_{k}_FACE_\d+,NODE", cdb)


def test_touching_boxes_bonded_share_nodes_with_bond_sets(tmp_path):
    fig, files, n = _deliver(tmp_path, [{"id": "C1", "op": "joints", "how": "bonded"}])
    asm = fig["fea"]["assembly"]
    assert asm["written"] == "assembly" and asm["mode"] == "bonded"
    assert [p["id"] for p in asm["parts"]] == ["Part_1", "Part_2"]
    assert sum(p["elements"] for p in asm["parts"]) == fig["cells"]
    assert [j["kind"] for j in asm["joints"]] == ["bonded"]
    # one mesh: every node once, the joint named on each side
    assert _inp_nodes(files["inp"]) == n
    assert "*SURFACE, NAME=Bond_1_Part_1" in files["inp"] and "*SURFACE, NAME=Bond_1_Part_2" in files["inp"]
    assert "*TIE" not in files["inp"] and "*CONTACT PAIR," not in files["inp"]
    assert asm["bonded_check"] == {"checked": 0, "closed": 0} and asm["open_bonded"] == []
    _per_part_sets(files)
    # the default (no command) is the same: bonded where they touch, said as the default
    default = tmp_path / "default"
    default.mkdir()
    fig2, files2, _n = _deliver(default, [])
    assert "Bond_1_Part_1" in files2["inp"]
    assert "(the default)" in fig2["fea"]["assembly"]["pairs"][0]["why"]


def test_boxes_a_small_gap_apart_are_tied_in_every_file(tmp_path):
    fig, files, n = _deliver(tmp_path, [{"id": "C1", "op": "joints", "how": "tie", "gap_mm": 0.5}], gap=0.2)
    asm = fig["fea"]["assembly"]
    assert [j["kind"] for j in asm["joints"]] == ["tie"]
    assert abs(asm["joints"][0]["reach_m"] - 0.2e-3 * 1.25) < 1e-6
    assert asm["pairs"][0]["kind"] == "gap" and abs(asm["pairs"][0]["gap_mm"][0] - 0.2) < 1e-6
    assert re.search(r"^\*TIE, NAME=Tie_1, POSITION TOLERANCE=", files["inp"], re.M)
    # Nastran: BCTABLE with the pair glued (IGLUE = 1, the 7th field of its SLAVE line)
    assert re.search(r"^BCTABLE ", files["bdf"], re.M)
    slave = re.search(r"^ {8}SLAVE.*$", files["bdf"], re.M).group(0)
    assert int(slave[56:64]) == 1
    # Ansys: CONTA174 bonded (KEYOPT(12) = 5)
    assert "ET,5,174" in files["cdb"] and "KEYOPT,5,12,5" in files["cdb"]
    assert asm["bonded_check"]["checked"] == 1 and asm["bonded_check"]["closed"] == 1 and not asm["open_bonded"]
    _per_part_sets(files)


def test_gap_left_unjoined_without_a_command_and_said(tmp_path):
    fig, files, _n = _deliver(tmp_path, [], gap=0.2)
    asm = fig["fea"]["assembly"]
    assert asm["joints"] == [] and asm["pairs"][0]["type"] == "off"
    assert "not joined" in asm["pairs"][0]["why"] and "*TIE" not in files["inp"]


def test_touching_boxes_in_contact_and_tied_get_their_own_nodes(tmp_path):
    fig, files, n = _deliver(tmp_path, [{"id": "C1", "op": "joints", "how": "contact"}])
    asm = fig["fea"]["assembly"]
    assert [j["kind"] for j in asm["joints"]] == ["contact"]
    assert re.search(r"^\*CONTACT PAIR, INTERACTION=", files["inp"], re.M)
    slave = re.search(r"^ {8}SLAVE.*$", files["bdf"], re.M).group(0)
    assert int(slave[56:64]) == 0
    assert "KEYOPT,3,12,0" in files["cdb"] and "ET,3,174" in files["cdb"]
    extra = _inp_nodes(files["inp"]) - n
    assert extra > 0                                  # the second part's own nodes on the shared face
    _per_part_sets(files)
    tie_dir = tmp_path / "tie"
    tie_dir.mkdir()
    fig_t, files_t, n_t = _deliver(tie_dir, [{"id": "C1", "op": "joints", "how": "tie"}])
    assert "*TIE, NAME=Tie_1" in files_t["inp"] and _inp_nodes(files_t["inp"]) - n_t == extra
    tied = re.search(r"; (\d+) of the slave's (\d+) nodes tied", files_t["inp"])
    assert tied and tied.group(1) == tied.group(2)    # the copies lie on the master: every one is tied
    assert fig_t["fea"]["assembly"]["bonded_check"] == {"checked": 1, "closed": 1}


def test_named_groups_and_pairs_on_an_assembly(tmp_path):
    controls = [{"id": "C1", "op": "joints", "how": "contact", "pairs": [["P1", "P2"]]},
                {"id": "C2", "op": "group", "name": "load", "faces": ["F1"]},
                {"id": "C3", "op": "group", "name": "steel", "parts": ["P2"]},
                {"id": "C4", "op": "exports", "formats": ["unv"]}]
    fig, files, _n = _deliver(tmp_path, controls)
    assert re.search(r"^\*SURFACE, NAME=load, TYPE=ELEMENT", files["inp"], re.M)
    assert "*ELSET, ELSET=steel\nPart_2\n" in files["inp"]
    assert "$ group load = Part_1_Face_1" in files["bdf"] and re.search(r"\$ group steel: its elements \(SET1 \d+\)",
                                                                         files["bdf"])
    n2 = next(p["elements"] for p in fig["fea"]["assembly"]["parts"] if p["id"] == "Part_2")
    assert "CMBLOCK,LOAD,NODE" in files["cdb"] and re.search(rf"CMBLOCK,STEEL,ELEM,\s*{n2}\b", files["cdb"])
    assert fig["deck"]["groups"] == ["load", "steel"]
    assert (tmp_path / "mesh.unv").is_file() and fig["fea"]["exports"]["unv"]["file"] == "mesh.unv"


def test_an_assembly_writer_failure_leaves_the_one_mesh_files(tmp_path, monkeypatch):
    def broken(*_a, **_k):
        raise RuntimeError("no assembly today")
    monkeypatch.setattr(J, "write", broken)
    fig, files, n = _deliver(tmp_path, [{"id": "C1", "op": "joints", "how": "tie"}])
    asm = fig["fea"]["assembly"]
    assert asm["written"] == "one mesh" and "no assembly today" in asm["error"] and "one-mesh" in asm["words"]
    assert _inp_nodes(files["inp"]) == n and "*TIE" not in files["inp"]
    assert files["bdf"] and files["cdb"] and not list(tmp_path.glob(".assembly_*"))


def test_an_open_tie_is_named_and_one_bad_face_never_ends_the_plan(tmp_path):
    import dataclasses

    from meshpipeline.engines.gmsh.abaqus_deck import from_gmsh
    _two_boxes_mm(tmp_path / "m.msh", gap=0.2, order=1)
    gmsh.initialize(["-noenv"])
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.merge(str(tmp_path / "m.msh"))
        mesh = from_gmsh(gmsh, [t for _d, t in gmsh.model.getEntities(3)], by_tag=True)
    finally:
        gmsh.finalize()
    controls = [{"id": "C1", "op": "joints", "how": "tie", "gap_mm": 0.5}]
    pl = J.plan(mesh, controls, mm_per_unit=1.0)
    prep, _sc = J.prepared(mesh, pl)
    # the reach cut to a tenth of the gap: no node is within it, the tie is OPEN and named
    prep.joints[0] = dataclasses.replace(prep.joints[0], tolerance=0.02)
    checked = J.open_check(prep)
    assert checked["checked"] == 1 and checked["closed"] == 0 and checked["open"]
    words = J.open_words(checked["open"][0], 1.0)
    assert "OPEN" in words and "gap_mm of at least" in words and "P1" in words
    # the build's facts on the same mesh: the tie closed, its joint listed
    got = J.facts(mesh, controls, mm_per_unit=1.0)
    assert got["open_check"]["checked"] == 1 and got["open"] == [] and got["joints"][0]["kind"] == "tie"
    # a face whose triangles are no element's face (a broken read) is said; the plan still stands
    bad = dict(mesh.faces)
    el2 = np.asarray(mesh.elements)[np.asarray(mesh.element_volume) == 2]
    bad[999] = np.array([[el2[0][0], el2[1][1], el2[2][2]]] * 3)
    mesh.faces = bad
    pl2 = J.plan(mesh, [{"id": "C1", "op": "joints", "how": "bonded"}], mm_per_unit=1.0)
    assert pl2.vols == [1, 2] and any("P2" in n and "could not be read" in n for n in pl2.notes)


def test_the_build_says_the_joints_in_its_row_and_facts(tmp_path):
    from meshpipeline.engineer.routes.gmsh_fea import GmshFea
    step = tmp_path / "two.step"
    gmsh.initialize(["-noenv"])
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.addBox(0, 0, 0, 20, 10, 10)
        gmsh.model.occ.addBox(20, 0, 0, 10, 10, 10)
        gmsh.model.occ.synchronize()
        gmsh.write(str(step))
    finally:
        gmsh.finalize()
    route = GmshFea(step, 1.0)
    route.scene(tmp_path)
    res = route.build(tmp_path, "b1", [{"id": "C1", "op": "joints", "how": "tie"}])
    assert res.ok, res.error
    row = next(a for a in res.applied if a.get("op") == "joints")
    assert row["done"] and "tied" in row["note"] and "P1 and P2" in row["note"]
    facts = json.loads(open(res.facts_path, encoding="utf-8").read())
    assert facts["joints"]["parts"] == 2 and facts["joints"]["open_check"] == {"checked": 1, "closed": 1}
    assert facts["joints"]["joints"][0]["kind"] == "tie"
    res2 = route.build(tmp_path, "b2", [])
    assert any("bonded" in n and "(the default)" in n for n in res2.notes)


def test_the_joints_command_is_checked_and_offered():
    chk = CTL.Checker(lambda r: r in ("P1", "P2", "P3", "F1"), 100.0, ["tie gaps up to 0.5 mm"], set(), {})

    def review(c):
        return chk.review(c)
    assert review({"op": "joints", "how": "glued"})[0]
    assert review({"op": "joints", "how": "tie", "pairs": [["P1"]]})[0]
    assert review({"op": "joints", "how": "tie", "pairs": [["P1", "P1"]]})[0]
    assert review({"op": "joints", "how": "tie", "pairs": [["P1", "P9"]]})[0]
    assert review({"op": "joints", "how": "tie", "pairs": [["P1", "F1"]]})[0]
    assert not review({"op": "joints", "how": "contact", "pairs": [["P1", "P2"], ["P2", "P3"]]})[0]
    assert not review({"op": "joints", "how": "bonded"})[0]
    assert review({"op": "joints", "how": "tie", "gap_mm": 0.5})[0]                    # a number needs its source
    src = {"gap_mm": {"from": "user", "quote": "0.5 mm"}}
    assert not review({"op": "joints", "how": "tie", "gap_mm": 0.5, "sources": src})[0]
    assert review({"op": "joints", "how": "tie", "gap_mm": -1, "sources": src})[0]
    p, w = review({"op": "joints", "how": "tie", "gap_mm": 8, "sources": {"gap_mm": {"from": "derived",
                                                                                     "how": "the user said 8 mm"}}})
    assert not p and any("kept as set" in x for x in w)                                # a wide gap: warned, kept
    tool = next(t for t in TOOLS.ACT if t["function"]["name"] == "set_joints")
    assert tool["function"]["parameters"]["properties"]["how"]["enum"] == ["bonded", "contact", "tie"]
    assert callable(getattr(EngineerSession, "_t_set_joints", None))


@pytest.mark.parametrize("pairs,expect", [(None, "tie"), ([["P1", "P2"]], "tie"), ([["P2", "P3"]], "bonded")])
def test_a_pair_takes_the_last_command_that_names_it(pairs, expect):
    cmds = [{"id": "C1", "op": "joints", "how": "tie", **({"pairs": pairs} if pairs else {})}]
    assert J.kind_of(cmds, 1, 2, True)[0] == expect
    how, by = J.kind_of(cmds + [{"id": "C2", "op": "joints", "how": "contact"}], 2, 1, True)
    assert how == "contact" and by["id"] == "C2"
    assert J.kind_of([], 1, 2, True)[0] == "bonded" and J.kind_of([], 1, 2, False)[0] == "off"
