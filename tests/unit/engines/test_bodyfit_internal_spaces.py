"""INS-53 / LAD-cfd-25 / INS-54 on parts whose inside is SEVERAL SEPARATE SPACES: one opening's name lands on one space
only (the inside wrap's lids and the passage reading), the hex core's fluid keeps separate spaces that each hold an inlet
and an outlet, and its per-space plans and the passage count read them."""
from __future__ import annotations

import json
import math

import numpy as np
import pytest

from meshpipeline.cad.alpha_wrap.inside import Opening, lid_faces
from meshpipeline.cad.fluid_passages import MAX_PASSAGES, PASSAGES_FILE, passages_side_by_side, read_passages
from meshpipeline.cad.stl_io import _box_triangles, write_stl_binary


def _soup(*boxes):
    """Closed boxes (mm) as one vertex/face soup, welded per box, facing out of the box (as a wrap's skin faces out of
    the fluid)."""
    V, F = [], []
    for lo, hi in boxes:
        t = np.asarray(_box_triangles(lo, hi), float).reshape(-1, 3)
        u, inv = np.unique(t.round(9), axis=0, return_inverse=True)
        F.append(inv.reshape(-1, 3)[:, [0, 2, 1]] + sum(len(v) for v in V))
        V.append(u)
    return np.vstack(V), np.vstack(F)


def test_an_opening_whose_disc_spans_side_by_side_ducts_labels_only_its_own():
    # two ducts 4 mm wide, 0.8 mm apart, their mouths in the plane z = 10; the first opening's disc (radius 6 mm) lies
    # over both mouths - before, its name went onto both ducts
    V, F = _soup(((0, 0, 0), (4, 4, 10)), ((4.8, 0, 0), (8.8, 4, 10)))
    o1 = Opening("inlet", "inlet", np.array([2.0, 2.0, 10.0]), 2.8, 4.0, 16.0, np.array([0.0, 0.0, 1.0]), 6.0)
    o2 = Opening("inlet_1", "inlet", np.array([6.8, 2.0, 10.0]), 2.8, 4.0, 16.0, np.array([0.0, 0.0, 1.0]), 6.0)
    C = V[F].mean(axis=1)
    duct2 = C[:, 0] > 4.4
    lab = lid_faces(V, F, [o1, o2], 0.05)
    assert set(lab[~duct2 & (lab > 0)]) == {1} and set(lab[duct2 & (lab > 0)]) == {2}
    assert (lab[duct2 & np.isclose(C[:, 2], 10.0)] == 2).all()
    # the old reading (a mask only, one_piece False) still sees both lids under the first disc
    old = lid_faces(V, F, [o1], 0.05, one_piece=False)
    assert (old[duct2 & np.isclose(C[:, 2], 10.0)] == 1).all()


def test_one_openings_patch_on_two_passages_is_kept_on_the_one_with_most_of_it(tmp_path):
    # passage A has 'inlet' on its top lid; a sliver of 'inlet' also lies on passage B's top - B keeps its own outlet
    ta = _box_triangles((0, 0, 0), (1, 1, 4))
    tb = _box_triangles((3, 0, 0), (4, 1, 2))
    srcs = {}
    for name, tris in {"wall": ta[:-4] + tb[:-4] + ta[-2:] + tb[-2:], "inlet": ta[-4:-2] + tb[-4:-3],
                       "outlet_1": tb[-3:-2]}.items():
        p = tmp_path / f"{name}.stl"
        write_stl_binary(p, tris)
        srcs[name] = str(p)
    r = read_passages(srcs)
    held = sorted(sorted(p.ports) for p in r.passages)
    assert ["inlet"] in held and ["outlet_1"] in held
    assert sum("inlet" in p.ports for p in r.passages) == 1


def test_the_passage_count_reads_the_hex_cores_spaces(tmp_path):
    assert passages_side_by_side(tmp_path) == 1
    (tmp_path / PASSAGES_FILE).write_text(json.dumps({"runs": [], "spaces": 3, "by": "bodyfit"}))
    assert passages_side_by_side(tmp_path) == 3
    from meshpipeline.engines.bodyfit.solvability import _passages_meshed
    assert _passages_meshed(tmp_path) == 3


def test_hex_core_declares_it_meshes_separate_passages():
    from meshpipeline.engines.bodyfit.spec import SPEC
    assert SPEC.max_passages_for("internal") == MAX_PASSAGES


def test_each_spaces_plan_holds_its_own_openings_point_and_share(tmp_path):
    from meshpipeline.engines.bodyfit import internal_run as IR
    spec = {"wall_name": "wall", "ports": [{"name": "inlet", "role": "inlet"}, {"name": "outlet", "role": "outlet"},
                                           {"name": "inlet_1", "role": "inlet"}, {"name": "outlet_1", "role": "outlet"}],
            "interior_point": [0, 0, 0], "estimated_cells": 1000, "volume_cells": 800, "size_file": "sizes.txt",
            "spaces": [{"brep": "s1.brep", "openings": ["inlet", "outlet"], "point": [1, 2, 3], "volume_m3": 3e-6},
                       {"brep": "s2.brep", "openings": ["inlet_1", "outlet_1"], "point": [4, 5, 6],
                        "volume_m3": 1e-6}]}
    sub = IR.space_spec(spec, spec["spaces"][1], 0.25)
    assert [p["name"] for p in sub["ports"]] == ["inlet_1", "outlet_1"]
    assert sub["interior_point"] == [4.0, 5.0, 6.0] and sub["volume_m3"] == 1e-6
    assert sub["estimated_cells"] == 250 and sub["volume_cells"] == 200 and "spaces" not in sub
    # staged: the space's solid as the case's, its caps alone, the size file
    ws = tmp_path / "case"
    ws.mkdir()
    (ws / "s2.brep").write_text("solid")
    (ws / "sizes.txt").write_text("1 2 3")
    (ws / "bodyfit_fluid.json").write_text(json.dumps({"ok": True, "spaces": spec["spaces"], "caps": [
        {"name": n} for n in ("inlet", "outlet", "inlet_1", "outlet_1")]}))
    got = IR.stage_space(ws, ws / IR.SPACES_DIR / "s2", spec, spec["spaces"][1], 0.25)
    sub_ws = ws / IR.SPACES_DIR / "s2"
    assert (sub_ws / "bodyfit_fluid.brep").read_text() == "solid" and (sub_ws / "sizes.txt").exists()
    fl = json.loads((sub_ws / "bodyfit_fluid.json").read_text())
    assert [c["name"] for c in fl["caps"]] == ["inlet_1", "outlet_1"] and "spaces" not in fl
    assert json.loads((sub_ws / "bodyfit_spec.json").read_text())["ports"] == got["ports"]


R_IN, R_OUT, L = 0.004, 0.006, 0.040


def _occ():
    pytest.importorskip("OCP")
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    return BRepAlgoAPI_Cut, BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder, BRepTools, gp_Ax2, gp_Dir, gp_Pnt


def _block_with_two_bores(tmp_path):
    """A block 30 x 16 x 40 mm with two straight bores along z, 14 mm apart: two separate spaces."""
    Cut, Box, Cyl, BRepTools, Ax2, Dir, Pnt = _occ()
    shape = Box(Pnt(-0.015, -0.008, 0.0), 0.030, 0.016, L).Shape()
    for x in (-0.007, 0.007):
        shape = Cut(shape, Cyl(Ax2(Pnt(x, 0, 0), Dir(0, 0, 1)), R_IN, L).Shape()).Shape()
    p = tmp_path / "block.brep"
    BRepTools.Write_s(shape, str(p))
    return p


def _port(name, role, c, n):
    t = np.linspace(0, 2 * math.pi, 48, endpoint=False)
    rim = [[c[0] + R_IN * math.cos(a), c[1] + R_IN * math.sin(a), c[2]] for a in t]
    return {"name": name, "role": role, "centroid": list(c), "normal": list(n), "area": math.pi * R_IN ** 2,
            "rim": rim}


def test_separate_spaces_each_with_an_inlet_and_an_outlet_are_kept_as_spaces(tmp_path):
    from meshpipeline.engines.bodyfit import fluid_solid as FS
    cad = _block_with_two_bores(tmp_path)
    ports = [_port("inlet", "inlet", (-0.007, 0, 0), (0, 0, -1)), _port("outlet", "outlet", (-0.007, 0, L), (0, 0, 1)),
             _port("inlet_1", "inlet", (0.007, 0, 0), (0, 0, -1)),
             _port("outlet_1", "outlet", (0.007, 0, L), (0, 0, 1))]
    rec = FS.build({"cad": str(cad), "scale": 1.0, "ports": ports, "parallel": False}, tmp_path)
    assert rec["ok"], rec.get("words")
    sp = rec["spaces"]
    assert sorted(sorted(s["openings"]) for s in sp) == [["inlet", "outlet"], ["inlet_1", "outlet_1"]]
    bore = math.pi * R_IN ** 2 * L
    for s in sp:
        assert (tmp_path / s["brep"]).exists() and s["volume_m3"] == pytest.approx(bore, rel=0.02)
        x = -0.007 if "inlet" in s["openings"] else 0.007
        assert abs(s["point"][0] - x) < R_IN
    assert rec["volume_m3"] == pytest.approx(2 * bore, rel=0.02)


def test_a_separate_space_without_an_inlet_is_told_and_the_fed_space_meshed(tmp_path):
    # INT-tmp16 (was: the whole run stepped aside on two_fluids)
    from meshpipeline.engines.bodyfit import fluid_solid as FS
    cad = _block_with_two_bores(tmp_path)
    ports = [_port("inlet", "inlet", (-0.007, 0, 0), (0, 0, -1)), _port("outlet", "outlet", (-0.007, 0, L), (0, 0, 1)),
             _port("outlet_1", "outlet", (0.007, 0, 0), (0, 0, -1)),
             _port("outlet_2", "outlet", (0.007, 0, L), (0, 0, 1))]
    rec = FS.build({"cad": str(cad), "scale": 1.0, "ports": ports, "parallel": False}, tmp_path)
    assert rec["ok"], rec.get("words")
    assert "spaces" not in rec and sorted(c["name"] for c in rec["caps"]) == ["inlet", "outlet"]
    bore = math.pi * R_IN ** 2 * L
    assert rec["volume_m3"] == pytest.approx(bore, rel=0.02)
    (left,) = rec["spaces_left_out"]
    assert left["openings"] == ["outlet_1", "outlet_2"] and left["rule"] == "INT-tmp16"
    assert abs(left["at_mm"][0] - 7.0) < 1.0 and "holds only outlet_1 and outlet_2" in left["words"]
    assert abs(rec["interior_point"][0] + 0.007) < R_IN          # a point in the space meshed


def test_separate_spaces_none_with_an_inlet_and_an_outlet_still_step_aside(tmp_path):
    from meshpipeline.engines.bodyfit import fluid_solid as FS
    cad = _block_with_two_bores(tmp_path)
    ports = [_port("inlet", "inlet", (-0.007, 0, 0), (0, 0, -1)), _port("inlet_2", "inlet", (-0.007, 0, L), (0, 0, 1)),
             _port("outlet_1", "outlet", (0.007, 0, 0), (0, 0, -1)),
             _port("outlet_2", "outlet", (0.007, 0, L), (0, 0, 1))]
    rec = FS.build({"cad": str(cad), "scale": 1.0, "ports": ports, "parallel": False}, tmp_path)
    assert not rec["ok"] and rec["code"] == "two_fluids"
