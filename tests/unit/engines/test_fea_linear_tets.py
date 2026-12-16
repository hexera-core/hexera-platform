# Responsibility: Verify FEAW-new1 - linear tets typed or saved on a solid run are 4-node in every file: the plan's order, C3D4 in the deck, CTETRA with 4 grids in the Nastran file, SOLID285 in the Ansys file, the quality figures and per-solver checks on 4-node elements, and the result's words.
# Boundaries: a two-tetrahedron mesh built by hand for the files and words (fast); one small fixture part meshed by gmsh at order 1 for the real path (skipped without the CAD stack).
from __future__ import annotations

import json
import re

import numpy as np
import pytest

from meshpipeline.engines import fea_plan as P
from meshpipeline.engines import fea_solvers as FS
from meshpipeline.engines import fea_writers as FW
from meshpipeline.engines.gmsh.abaqus_deck import SolidMesh, write_inp


def _two_tets() -> SolidMesh:
    """Two straight 4-node tetrahedra sharing a face, each outer side a CAD face of its own."""
    xyz = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], [0, 0, -1]], dtype=float) * 1e-3
    els = np.array([[1, 2, 3, 4], [1, 3, 2, 5]], dtype=np.int64)
    faces = {1: np.array([[1, 2, 4]]), 2: np.array([[2, 3, 4]]), 3: np.array([[1, 3, 4]]),
             4: np.array([[1, 2, 5], [2, 3, 5], [1, 3, 5]])}
    return SolidMesh(node_ids=np.arange(1, 6, dtype=np.int64), xyz=xyz, elements=els,
                     element_volume=np.ones(2, dtype=np.int64), faces=faces, by_tag=True)


def _inp_elements(text: str) -> tuple[str, dict[int, tuple[int, ...]]]:
    m = re.search(r"\*ELEMENT, TYPE=(\w+), ELSET=\w+\n((?:[^*][^\n]*\n)*)", text)
    assert m, text[:400]
    els = {}
    for ln in m.group(2).strip().splitlines():
        p = [int(v) for v in ln.split(",")]
        els[p[0]] = tuple(p[1:])
    return m.group(1), els


# #
# every file carries 4-node tetrahedra
# #

def test_every_file_writes_four_node_tets(tmp_path):
    mesh = _two_tets()
    deck = write_inp(tmp_path / "mesh.inp", mesh)
    written = FW.write_all(tmp_path, mesh)
    assert deck["element_type"] == "C3D4"
    assert all("error" not in v for v in written.values()), written
    etype, inp = _inp_elements((tmp_path / "mesh.inp").read_text())
    assert etype == "C3D4" and all(len(c) == 4 for c in inp.values())
    bdf = FW.read_bdf(tmp_path / "mesh.bdf")
    assert bdf.elements == inp                                         # CTETRA with 4 grids, the same numbers
    assert "2 4-node CTETRA" in (tmp_path / "mesh.bdf").read_text()
    cdb_text = (tmp_path / "mesh.cdb").read_text().splitlines()
    assert cdb_text[cdb_text.index("/PREP7") + 1] == "ET,1,285"          # SOLID285, Ansys's 4-node tetrahedron
    cdb = FW.read_cdb(tmp_path / "mesh.cdb")
    assert cdb.elements == inp
    eblock = cdb_text.index("(19i9)") + 1
    assert int(cdb_text[eblock][72:81]) == 4                           # the EBLOCK's node count per element
    assert cdb.face_nodes == bdf.face_nodes and len(bdf.face_nodes) == 4


def test_ten_node_files_unchanged():
    assert FW.solvers(2) is FW.SOLVERS and FW.solvers(None) is FW.SOLVERS
    assert [e for *_x, e, _t in FW.SOLVERS] == ["C3D10", "C3D10", "CTETRA (10-node)", "SOLID187"]


def test_assembly_contact_on_four_node_faces_is_conta173(tmp_path):
    """Two 4-node parts in contact: SOLID285 bodies, their contact faces CONTA173 triangles (K = L)."""
    from meshpipeline.engines import fea_assembly_deck as AD
    from meshpipeline.engines.gmsh.abaqus_deck import FaceSet

    xyz = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1],
                    [0, 0, 0], [0, 1, 0], [1, 0, 0], [0, 0, -1]], dtype=float) * 1e-3
    side = (FaceSet("Part_1_Face_1", 1, np.array([1]), np.array([1]), np.array([1, 2, 3])),
            FaceSet("Part_2_Face_1", 2, np.array([2]), np.array([1]), np.array([5, 6, 7])))
    prep = AD.Prepared(node_ids=np.arange(1, 9), xyz=xyz, elements=np.array([[1, 2, 3, 4], [5, 6, 7, 8]]),
                       element_part=np.array([1, 2]),
                       parts=[{"n": 1, "id": "Part_1", "name": "", "first": 1, "last": 1},
                              {"n": 2, "id": "Part_2", "name": "", "first": 2, "last": 2}],
                       faces=list(side), joints=[AD.Joint("C1", "contact", (1, 2), side)])
    AD.write_cdb(tmp_path / "mesh.cdb", prep)
    lines = (tmp_path / "mesh.cdb").read_text().splitlines()
    assert "ET,1,285" in lines and "ET,3,173" in lines and "ET,3,174" not in lines
    rows = lines[lines.index("(19i9)") + 1:lines.index(f"{-1:>9d}")]
    heads = [[int(r[k:k + 9]) for k in range(0, len(r), 9)] for r in rows]
    assert [h[8] for h in heads] == [4, 4, 3, 4]               # two tets, a TARGE170 triangle, a CONTA173 (K = L)
    conta = heads[3][11:]
    assert conta[2] == conta[3] and set(conta) == {1, 2, 3}


# #
# quality and the per-solver checks read 4-node elements
# #

def test_quality_and_solver_checks_on_four_node_tets():
    from meshpipeline.engines import fea_quality as FQ

    figs = FQ.measure(_two_tets())
    assert figs["fea_inverted"] == 0 and "fea_max_midside_offset" not in figs
    # one shape limit for 4- and 10-node tets alike (contracts/quality_limits.FEA_SCALED_JACOBIAN_LIMIT, #1130)
    assert next(lim for lim in figs["limits"] if lim["key"] == "fea_min_scaled_jacobian")["limit"] == 0.1
    lines = {ln["solver"]: ln for ln in FS.judge({**figs, "element_order": 1})}
    assert {k: ln["element"] for k, ln in lines.items()} == FW.LINEAR_ELEMENTS
    # no midside check on a 4-node element: Nastran is judged on what it reads, never "not measured"
    assert lines["nastran"]["outcome"] != FS.UNMEASURED
    assert not any(r["key"] in FS.MIDSIDE for r in lines["nastran"]["rows"])
    # no 4-node file has been through a real solver: each says so
    assert all(ln["tested_words"] == FW.NOT_TESTED for ln in lines.values())
    ten = {ln["solver"]: ln for ln in FS.judge({**figs, "element_order": 2})}
    assert ten["calculix"]["element"] == "C3D10" and ten["nastran"]["outcome"] == FS.UNMEASURED


# #
# the plan's order: set only by a linear ask
# #

def test_plan_order_set_only_by_a_linear_ask():
    assert P.asked_order({"kind": {"order": "linear"}}) == 1
    assert P.asked_order({"kind": {"order": "quadratic"}}) is None
    assert P.asked_order(None) is None
    plan = {"element": {"family": "tetrahedra", "order": 2, "solid_only": True}}
    before = json.dumps(plan, sort_keys=True)
    assert P.with_order(plan, None) is plan and json.dumps(plan, sort_keys=True) == before
    assert P.with_order(plan, {"kind": {"order": "quadratic"}})["element"]["order"] == 2
    got = P.with_order(plan, {"kind": {"order": "linear"}})
    assert got["element"] == {"family": "tetrahedra", "order": 1, "solid_only": True}
    assert P.linear(got)


# #
# the words: the report row, the result and the reviewer's facts
# #

def test_report_row_names_the_elements_and_warns_once():
    from meshpipeline.engines import fea_requirements as FR

    req = {"rows": [{"id": "r1", "field": "linear", "asked": "linear tets"}], "limits": [], "sizes": {}}
    row = FR.report(_two_tets(), req, order=1)["rows"][0]
    assert row["applied"] is True and row["met"] is True
    assert row["delivered"] == ("4-node tets (C3D4, CTETRA, SOLID285). 4-node tets are stiff in bending; stresses can "
                                "be well off unless the mesh is fine")
    assert row["delivered"].count("stiff") == 1
    # a mesh still of 10-node elements is never told met
    ten = FR._linear_row(SolidMesh(np.arange(1, 11), np.zeros((10, 3)), np.arange(1, 11)[None, :], np.ones(1)), 2)
    assert ten["applied"] is False and ten["met"] is None and "10-node" in ten["delivered"]
    assert FR.never_here({"field": "linear"}, req) == ""


def _workspace(tmp_path, order: int):
    (tmp_path / "fea_plan.json").write_text(json.dumps({"zones": []}))
    (tmp_path / "quality.json").write_text(json.dumps({"cells": 2, "element_order": order, "fea": {"plan": True}}))
    for f in ("mesh.inp", "mesh.bdf", "mesh.cdb"):
        (tmp_path / f).write_text("x")


def test_result_says_four_node_never_ten_node(tmp_path):
    from meshpipeline.engines import fea_results as FRS

    _workspace(tmp_path, 1)
    got = FRS.results(tmp_path)
    assert got["summary"].startswith("2 4-node tetrahedra (linear), a solid mesh"), got["summary"]
    assert got["element_words"] == "4-node tets"
    said = json.dumps({k: got[k] for k in ("summary", "download", "solvers")})
    assert "10-node" not in said and "C3D10" not in said and "SOLID187" not in said
    words = [c["words"] for c in got["download"]["contains"]]
    assert "C3D4" in words[0] and "4-node CTETRA" in words[1] and "SOLID285" in words[2]
    assert [s["element"] for s in got["solvers"]] == ["C3D4", "C3D4", "CTETRA (4-node)", "SOLID285"]
    _workspace(tmp_path, 2)
    got = FRS.results(tmp_path)
    assert got["summary"].startswith("2 quadratic tetrahedra (10-node)") and got["element_words"] == "10-node tets"
    assert [c["words"] for c in got["download"]["contains"]][:3] == [w for _f, w in FRS.CONTAINS[:3]]


def test_reviewer_facts_say_linear(tmp_path):
    from meshpipeline.engines import fea_review as FV

    _workspace(tmp_path, 1)
    text = FV.facts_text(tmp_path)
    assert "linear 4-node tetrahedra (element order 1, as the user asked)" in text
    assert "mesh.inp (CalculiX / Abaqus, C3D4)" in text and "SOLID285" in text and "C3D10" not in text
    _workspace(tmp_path, 2)
    assert "quadratic tetrahedra (element order 2)" in FV.facts_text(tmp_path)


def test_plan_words_and_receipt_say_the_element():
    plan = {"zones": [], "estimate": {"elements": 1000}, "base_size_m": 0.01, "limit": {"elements": 10 ** 7},
            "growth": 1.3, "element": {"order": 1}}
    assert "4-node tetrahedra (linear), as you asked, a solid mesh; every CAD face is a named group." in P.words({}, plan)
    said = P.decisions({}, plan)
    assert said[0]["decided"] == "element" and said[0]["words"] == "4-node tetrahedra, as you asked."
    assert not any(d["decided"] == "curving" for d in said)               # 4-node elements are never curved
    plan["element"]["order"] = 2
    assert "Quadratic tetrahedra (10-node), a solid mesh; every CAD face is a named group." in P.words({}, plan)
    assert P.decisions({}, plan)[0]["rule"] == "PLAN-fea-1"


# #
# the real path: a small part meshed by gmsh at order 1
# #

@pytest.fixture(scope="module")
def plate_linear(tmp_path_factory):
    pytest.importorskip("OCP.BRepPrimAPI")
    gmsh = pytest.importorskip("gmsh")
    pytest.importorskip("vtkmodules.vtkFiltersCore")
    from tests import fea_fixtures as fx

    from meshpipeline.engines import fea_driver as FD
    from meshpipeline.engines.gmsh import fea_adapter

    ws = tmp_path_factory.mktemp("fea_linear")
    src = fx.write_step(fx.plate_with_hole(), ws / "upload.step")
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("Geometry.OCCScaling", 0.001)
        gmsh.model.occ.importShapes(str(src))
        gmsh.option.setNumber("Geometry.OCCScaling", 1.0)
        gmsh.model.occ.synchronize()
        gmsh.write(str(ws / "geometry.step"))
    finally:
        gmsh.finalize()
    record, surface, diag = FD.measure_staged(ws)
    FD.write_plan(ws, P.with_order(FD.make_plan(record, surface, diag), {"kind": {"order": "linear"}}))
    assert fea_adapter.mesh(ws) == 0
    return ws


def test_gmsh_order_one_is_four_node_in_every_file(plate_linear):
    ws = plate_linear
    q = json.loads((ws / "quality.json").read_text())
    assert q["element_order"] == 1 and q["fea_inverted"] == 0 and not q["fatal"]
    etype, inp = _inp_elements((ws / "mesh.inp").read_text())
    assert etype == "C3D4" and inp and all(len(c) == 4 for c in inp.values())
    assert FW.read_bdf(ws / "mesh.bdf").elements == inp
    assert FW.read_cdb(ws / "mesh.cdb").elements == inp
    assert "ET,1,285" in (ws / "mesh.cdb").read_text()
    from meshpipeline.engines.fea_results import results

    got = results(ws)
    assert got["element_words"] == "4-node tets" and "10-node" not in got["summary"]
    assert all(s["outcome"] != FS.UNMEASURED for s in got["solvers"]), got["solvers"]
