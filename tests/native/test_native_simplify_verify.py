# Responsibility: Verify the simplification check against the real gmsh and CalculiX: on a plate with holes, each feature's one-driver local estimate agrees with the global answer it stands in for, and simplify_step_file keeps the harmless hole while refusing the one that moves the answer.
# Boundaries: the native tier; skipped where gmsh, OCP or CalculiX (`ccx`) is missing. The verdict logic is unit-tested in tests/unit/cad/test_simplify_verify.py with a fake runner.
from __future__ import annotations

import shutil
import time
from pathlib import Path

import pytest

pytest.importorskip("gmsh", reason="gmsh is a native-tier dependency")
pytest.importorskip("OCP.BRepTools", reason="the CAD kernel is a native-tier dependency")
pytest.importorskip("scipy", reason="the driver field is interpolated with scipy")
if shutil.which("ccx") is None:
    pytest.skip("CalculiX (ccx) is not installed", allow_module_level=True)

import meshpipeline.settings.cad_simplify as scfg  # noqa: E402
from meshpipeline.cad.simplify import verify as V  # noqa: E402
from meshpipeline.cad.simplify.contracts import FeatureKind  # noqa: E402
from meshpipeline.cad.simplify.recognise import recognise  # noqa: E402
from meshpipeline.cad.simplify.simplify import simplify_step_file  # noqa: E402


def _plate(holes):
    """200 x 60 x 10 plate: the load case clamps x = 6 and bends x = 194 along y."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    plate = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(200, 60, 10)).Shape()
    for x, y, r in holes:
        plate = BRepAlgoAPI_Cut(plate, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, y, -1), gp_Dir(0, 0, 1)),
                                                                 r, 12.0).Shape()).Shape()
    return plate


def _compliance(shape, lc, diag, h, work: Path) -> float:
    """T3: the global compliance of the trimmed part, from one driver-style solve."""
    V.write_brep(V.trim(shape, lc, diag), work.with_suffix(".brep"))
    r = V.run_job_in_child({"kind": V.DRIVER, "brep": str(work.with_suffix(".brep")), "h": h, "ho": 1,
                            "lc": lc.to_dict(), "max_tets": 10 ** 6, "work": str(work),
                            "field": str(work / "field.npz")}, 300)
    assert r["ok"], r
    return 1e-3 * (lc.hi - lc.lo) / r["reaction"][lc.bend_dir]


def test_each_local_estimate_agrees_with_the_global_answer(tmp_path):
    plate = _plate([(100.0, 30.0, 4.0), (60.0, 15.0, 2.5)])
    cands, diag = recognise(plate)
    index = V.face_sigs(plate)
    feats = [V.FeatureToVerify(c.id, c.kind.value, c.radius, c.bbox, tuple(index[i - 1][0] for i in c.faces))
             for c in cands]
    simplified, why = V.defeature(plate, [index[i - 1][1] for c in cands for i in c.faces])
    assert simplified is not None, why

    pv = V.verify_package(plate, simplified, feats, budget=0.001, margin=0.5,
                          deadline=time.monotonic() + 300, max_tets=200_000)
    assert not pv.abstained, pv.abstained

    lc = V.load_case(V.bbox_of(plate))
    h = pv.driver["h"]
    c0 = _compliance(plate, lc, diag, h, tmp_path / "orig")
    for c, e in zip(cands, pv.estimates, strict=True):
        alone, _ = V.defeature(plate, [index[i - 1][1] for i in c.faces])
        t3 = (_compliance(alone, lc, diag, h, tmp_path / c.id) - c0) / c0
        assert e.ok, e.why
        # filling a hole stiffens: both read negative, and the local reading is within a quarter
        # of the global one (measured: -0.568% vs -0.586%, -0.181% vs -0.200%)
        assert t3 < 0 and e.estimate < 0
        assert e.estimate == pytest.approx(t3, rel=0.25)
    # both are far past the 0.05% screen, so neither is kept
    assert pv.accepted == ()


def test_the_harmless_hole_is_removed_and_the_one_that_matters_is_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", True)
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    src = tmp_path / "plate.step"
    from OCP.Interface import Interface_Static
    w = STEPControl_Writer()
    # write.step.unit is PROCESS-GLOBAL (cad/repair/conservative._write_step): another test may
    # have left it at inches, so it is stated here, after the writer registers it
    Interface_Static.SetCVal_s("write.step.unit", "MM")
    w.Transfer(_plate([(100.0, 30.0, 4.0), (60.0, 30.0, 1.0)]), STEPControl_AsIs)
    w.Write(str(src))

    report = simplify_step_file(src, tmp_path / "plate-simplified.step")

    from meshpipeline.cad.repair.brep import _read_shape
    left = [c.radius for c in recognise(_read_shape(tmp_path / "plate-simplified.step"))[0]
            if c.kind is FeatureKind.hole]
    assert left == [pytest.approx(4.0)]
    rows = {round(op["radius"], 3): op for op in report.operations if op.get("radius")}
    assert rows[1.0]["status"] == "kept" and abs(rows[1.0]["estimate"]) <= 0.0005
    assert rows[4.0]["status"] == "rejected" and rows[4.0]["reason"] == "over_screen"


def test_the_iterative_solver_gives_calculix_s_answer_on_a_real_mesh(tmp_path):
    """The same gmsh mesh solved both ways: energy, reaction and field agree to solver precision, not to
    discretisation error, so a check may switch solver with the mesh size without moving its estimate."""
    import numpy as np

    from meshpipeline.cad.simplify import fe_solve
    plate = _plate([(100.0, 30.0, 4.0), (60.0, 15.0, 2.5)])
    bb = V.bbox_of(plate)
    lc = V.load_case(bb)
    diag = ((bb[3] - bb[0]) ** 2 + (bb[4] - bb[1]) ** 2 + (bb[5] - bb[2]) ** 2) ** 0.5
    V.write_brep(V.trim(plate, lc, diag), tmp_path / "plate.brep")
    m = V.mesh_brep(str(tmp_path / "plate.brep"), 4.0, V._driver_pick(lc))
    assert not isinstance(m, str), m
    fix, load = np.asarray(m.sets["NFIX"]), np.asarray(m.sets["NLOAD"])
    bcs = [(fix, k, np.zeros(len(fix))) for k in (1, 2, 3)]
    bcs += [(load, lc.bend_dir + 1, np.full(len(load), 1e-3 * (lc.hi - lc.lo)))]
    kw: dict = {"reaction_sets": ["NLOAD"], "want_field": True, "budget_s": 300}
    ccx = V.solve_ccx(m, tmp_path / "ccx", bcs, **kw)
    cg = fe_solve.solve_meshed(m, bcs, **kw)
    assert ccx["ok"] and cg["ok"], (ccx.get("why"), cg.get("why"))
    assert cg["energy"] == pytest.approx(ccx["energy"], rel=1e-6)
    r_ccx, r_cg = ccx["reactions"]["NLOAD"][lc.bend_dir], cg["reactions"]["NLOAD"][lc.bend_dir]
    assert r_cg == pytest.approx(r_ccx, rel=1e-5)
    assert np.abs(cg["u"] - ccx["u"]).max() < 1e-5 * np.abs(ccx["u"]).max()


def test_two_close_holes_are_measured_together_and_agree_with_the_whole_part(tmp_path, monkeypatch):
    """Two 1 mm holes 10 mm apart: their regions overlap, so the package is also read from one cluster piece with both
    filled. On this plate the whole-part reading is precise, and the two must agree to a tenth of the budget."""
    from meshpipeline.cad.simplify.simplify import adds_material
    plate = _plate([(95.0, 30.0, 1.0), (105.0, 30.0, 1.0)])
    cands, _ = recognise(plate)
    index = V.face_sigs(plate)
    feats = [V.FeatureToVerify(c.id, c.kind.value, c.radius, c.bbox, tuple(index[i - 1][0] for i in c.faces),
                               adds=adds_material(c)) for c in cands if c.kind is FeatureKind.hole]
    assert len(feats) == 2
    simplified, why = V.defeature(plate, [index[i - 1][1] for c in cands if c.kind is FeatureKind.hole
                                          for i in c.faces])
    assert simplified is not None, why
    monkeypatch.setattr(V, "BOUND_FIRST", False)      # the pieces, not the bound, so the package check runs
    pv = V.verify_package(plate, simplified, feats, budget=0.001, margin=0.5, deadline=time.monotonic() + 600,
                          max_tets=10 ** 6)
    assert sorted(pv.accepted) == sorted(f.id for f in feats), pv.verdicts
    assert pv.package["method"] == "clusters+whole" and len(pv.package["clusters"]) == 1
    whole, local = pv.package["whole"]["change"], pv.package["local_sum"]
    assert abs(whole - local) <= 0.1 * 0.001, (whole, local)


def test_the_driver_and_the_original_on_one_shared_mesh_read_what_two_meshes_read(tmp_path):
    """The PAIR job meshes the original and the simplified part together and solves both: on a plain plate, where two
    separate meshes are already precise, the two ways agree."""
    plate = _plate([(95.0, 30.0, 4.0), (105.0, 30.0, 4.0)])
    cands, diag = recognise(plate)
    index = V.face_sigs(plate)
    simplified, why = V.defeature(plate, [index[i - 1][1] for c in cands if c.kind is FeatureKind.hole
                                          for i in c.faces])
    assert simplified is not None, why
    lc = V.load_case(V.tight_bbox_of(plate))
    t_o, t_s = V.trim(plate, lc, diag), V.trim(simplified, lc, diag)
    h = V.mesh_size(diag, V.wall_thickness(t_o, diag))
    V.write_brep(t_o, tmp_path / "o.brep")
    V.write_brep(t_s, tmp_path / "s.brep")
    base = {"h": h, "ho": 1, "alg3d": 1, "lc": lc.to_dict(), "max_tets": 10 ** 6}
    pair = V.run_job_in_child({**base, "kind": V.PAIR, "brep": str(tmp_path / "s.brep"),
                               "brep_original": str(tmp_path / "o.brep"), "bool_tol": V.SHARED_BOOL_TOL * diag,
                               "work": str(tmp_path / "pair"), "field": str(tmp_path / "pair.npz")}, 600)
    assert pair["ok"], pair
    assert pair["pieces"] == {"core": 1, "orig": 0, "simp": 2} and Path(pair["field"]).exists()
    apart = {}
    for name in ("o", "s"):
        r = V.run_job_in_child({**base, "kind": V.DRIVER, "brep": str(tmp_path / f"{name}.brep"),
                                "work": str(tmp_path / name), "field": str(tmp_path / f"{name}.npz")}, 600)
        assert r["ok"], r
        apart[name] = r["energy"]
    shared = -(pair["energy"] - pair["original"]["energy"]) / pair["original"]["energy"]
    separate = -(apart["s"] - apart["o"]) / apart["o"]
    assert shared < 0 and abs(shared - separate) <= 0.02 * abs(separate), (shared, separate)


def test_a_saved_shared_mesh_solves_any_choice_of_its_pieces(tmp_path):
    """The PIECES job on the PAIR job's saved mesh: with every filled piece it is the driver, with none the original,
    and with one hole filled it lies between - all on the same mesh."""
    plate = _plate([(60.0, 30.0, 4.0), (140.0, 30.0, 4.0)])
    cands, diag = recognise(plate)
    index = V.face_sigs(plate)
    simplified, why = V.defeature(plate, [index[i - 1][1] for c in cands if c.kind is FeatureKind.hole
                                          for i in c.faces])
    assert simplified is not None, why
    lc = V.load_case(V.tight_bbox_of(plate))
    t_o, t_s = V.trim(plate, lc, diag), V.trim(simplified, lc, diag)
    h = V.mesh_size(diag, V.wall_thickness(t_o, diag))
    V.write_brep(t_o, tmp_path / "o.brep")
    V.write_brep(t_s, tmp_path / "s.brep")
    base = {"h": h, "ho": 1, "alg3d": 1, "lc": lc.to_dict(), "max_tets": 10 ** 6}
    pair = V.run_job_in_child({**base, "kind": V.PAIR, "brep": str(tmp_path / "s.brep"),
                               "brep_original": str(tmp_path / "o.brep"), "bool_tol": V.SHARED_BOOL_TOL * diag,
                               "work": str(tmp_path / "pair"), "field": str(tmp_path / "pair.npz"),
                               "mesh": str(tmp_path / "shared.npz")}, 600)
    assert pair["ok"], pair
    kinds = pair["kinds"]

    def solve(pieces):
        r = V.run_job_in_child({**base, "kind": V.PIECES, "mesh": str(tmp_path / "shared.npz"), "pieces": pieces,
                                "work": str(tmp_path / f"p{len(pieces)}")}, 600)
        assert r["ok"], r
        return r["energy"]
    core = [i for i, k in enumerate(kinds) if k == "core"]
    fills = [i for i, k in enumerate(kinds) if k == "simp"]
    assert len(fills) == 2
    assert solve(core + fills) == pytest.approx(pair["energy"], rel=1e-9)
    assert solve(core) == pytest.approx(pair["original"]["energy"], rel=1e-9)
    one = solve(core + fills[:1])
    assert pair["original"]["energy"] < one < pair["energy"]
