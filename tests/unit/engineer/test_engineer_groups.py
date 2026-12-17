# Responsibility: The engineer's named groups (set_group) in the delivered FEA files: faces as a surface and node set,
# parts as an element set, in the Abaqus/CalculiX deck, the Nastran bulk data and the Ansys file.
import re

import gmsh
import numpy as np

from meshpipeline.engineer import controls as CTL
from meshpipeline.engines.fea_engineer import named_groups, write_delivery


def _two_boxes_mm(path):
    gmsh.initialize(["-noenv"])
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("two")
        a = gmsh.model.occ.addBox(0, 0, 0, 10, 10, 10)
        b = gmsh.model.occ.addBox(10, 0, 0, 10, 10, 10)
        gmsh.model.occ.fragment([(3, a)], [(3, b)])
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", 4.0)
        gmsh.model.mesh.generate(3)
        gmsh.option.setNumber("Mesh.SaveAll", 1)
        gmsh.write(str(path))
        faces = sorted(t for _d, t in gmsh.model.getEntities(2))
        p2 = len(gmsh.model.mesh.getElements(3, 2)[1][0])
    finally:
        gmsh.finalize()
    return faces, p2


def test_named_face_and_part_groups_reach_every_solver_file(tmp_path):
    faces, n_p2 = _two_boxes_mm(tmp_path / "built_mm.msh")
    controls = [{"id": "C1", "op": "group", "name": "fixed end", "faces": [f"F{faces[0]}", f"F{faces[1]}"]},
                {"id": "C2", "op": "group", "name": "steel", "parts": ["P2"]},
                {"id": "C3", "op": "exports", "formats": ["unv"]}]
    fig = write_delivery(tmp_path, tmp_path / "built_mm.msh", controls=controls, report="")
    assert all("error" not in v for v in fig["fea"]["exports"].values())
    inp = (tmp_path / "mesh.inp").read_text()
    assert re.search(r"\*SURFACE, NAME=fixed_end", inp, re.I) and re.search(r"\*NSET, NSET=fixed_end", inp, re.I)
    # an assembly is written by fea_assembly_deck: each part is its own element set Part_k
    assert "*ELSET, ELSET=steel\nPart_2\n" in inp
    bdf = (tmp_path / "mesh.bdf").read_text()
    assert "$ group fixed_end = " in bdf and "$ group steel: its elements (SET1" in bdf
    k = int(re.search(r"SET1 (\d+)\)", bdf).group(1))
    set1 = bdf.split(f"$ group steel: its elements (SET1 {k})\n", 1)[1]
    ids = []
    for line in set1.splitlines():
        if not line.startswith(("SET1", "+", "*", " ")):
            break
        ids += [int(line[i:i + 8]) for i in range(8 if line.startswith("SET1") else 8, len(line), 8)
                if line[i:i + 8].strip()][1 if line.startswith("SET1") else 0:]
    assert len(ids) == n_p2
    unv = (tmp_path / "mesh.unv").read_text()
    assert fig["fea"]["exports"]["unv"]["file"] == "mesh.unv" and "fixed_end" in unv and "  2412" in unv
    assert "\nsteel\n" in unv                    # the part group too (a volume group added for the .unv only)
    cdb = (tmp_path / "mesh.cdb").read_text()
    assert re.search(r"CMBLOCK,FIXED_END,NODE", cdb) and re.search(rf"CMBLOCK,STEEL,ELEM,\s*{n_p2}\b", cdb)


def test_the_group_command_is_checked_and_named():
    chk = CTL.Checker(lambda r: r in ("F1", "F2", "P1"), 100.0, [], set(), {})

    def problems(c):
        return chk.review(c)[0]
    assert problems({"op": "group", "faces": ["F1"]})                      # no name
    assert problems({"op": "group", "name": "x", "faces": ["F1"], "parts": ["P1"]})
    assert problems({"op": "group", "name": "x", "faces": ["F9"]})
    assert not problems({"op": "group", "name": "load", "faces": ["F1", "F2"]})
    assert problems({"op": "exports", "formats": ["stl"]}) and not problems({"op": "exports", "formats": ["unv", "k"]})

    class M:
        element_volume = np.array([1, 1, 2])
    groups, sets = named_groups([{"op": "group", "name": "1st", "parts": ["P2"]},
                                 {"op": "group", "name": "load", "faces": ["F3"]},
                                 {"op": "group", "name": "load", "faces": ["F4"]}], M())
    assert groups == {"G_1st": {"volumes": [2]}, "load": {"faces": ["Face_4"]}} and sets == {"G_1st": ["Volume_2"]}
