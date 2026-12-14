# Responsibility: Verify the simplification check judges what the bench measured - one driver solve, local pieces cut from the original and defeatured inside, -(W_s - W_o)/W_global, the screen margin and the budget ledger - and that every way it can fail leaves a feature not verified, never accepted.
# Boundaries: no gmsh and no CalculiX - the mesher, solver and job runner are fakes; OpenCASCADE builds the geometry. tests/native/test_native_simplify_verify.py runs the real tools.
from __future__ import annotations

import dataclasses
import math
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from meshpipeline.cad.simplify import verify as V


def _est(fid, estimate, *, ok=True, cut=0.0, why=""):
    return V.FeatureEstimate(fid, ok, estimate=estimate, cut_mismatch=cut, why=why)


# THE VERDICT


def test_a_feature_is_kept_only_under_the_screen_margin():
    verdicts, spent, change = V.judge([_est("a", -0.0004), _est("b", 0.0006)], budget=0.001, margin=0.5)
    assert [(v.id, v.accepted, v.reason) for v in verdicts] == [("a", True, "accepted"),
                                                                ("b", False, "over_screen")]
    assert spent == pytest.approx(0.0004)
    assert change == pytest.approx(-0.0004)


def test_the_ledger_keeps_the_least_error_first_while_the_sum_stays_in_budget():
    # each within the 0.05% screen; together 0.11% - the largest is the one left out
    ests = [_est("big", -0.0005), _est("small", -0.0001), _est("mid", 0.00045), _est("tiny", 0.00005)]
    verdicts, spent, _ = V.judge(ests, budget=0.001, margin=0.5)
    by = {v.id: v.reason for v in verdicts}
    assert by == {"tiny": "accepted", "small": "accepted", "mid": "accepted", "big": "over_budget"}
    assert spent == pytest.approx(0.0006)


def test_an_unverified_or_ill_cut_feature_is_never_accepted():
    verdicts, _, _ = V.judge([_est("x", None, ok=False, why="timed out"), _est("y", 0.0, cut=0.5)],
                             budget=0.001, margin=0.5)
    assert [(v.id, v.accepted, v.reason) for v in verdicts] == [("x", False, "not_verified"),
                                                                ("y", False, "cut_mismatch")]
    assert verdicts[0].detail == "timed out"


# THE LOAD CASE


def test_the_load_case_trims_the_longest_axis_and_bends_along_the_second():
    lc = V.load_case((0, 0, 0, 200, 60, 10))
    assert (lc.axis, lc.bend_dir) == (0, 1)
    assert lc.lo_cut == pytest.approx(6.0) and lc.hi_cut == pytest.approx(194.0)
    assert V.LoadCase.from_dict(lc.to_dict()) == lc


def test_a_feature_in_an_end_band_or_its_own_zone_of_one_is_near_the_ends():
    lc = V.load_case((0, 0, 0, 200, 60, 10))
    assert V.near_ends((5, 25, 0, 9, 35, 10), lc, pad=1.0)          # inside the trimmed band
    assert V.near_ends((10, 25, 0, 14, 35, 10), lc, pad=8.0)        # its zone reaches the clamp face
    assert not V.near_ends((96, 25, 0, 104, 35, 10), lc, pad=8.0)


def test_the_size_is_capped_at_half_the_thinnest_wall():
    assert V.mesh_size(300.0, None) == pytest.approx(10.0)
    assert V.mesh_size(300.0, 3.0) == pytest.approx(1.5)


def test_a_piece_surface_is_named_by_the_cut_plane_or_the_trimmed_end_it_lies_on():
    lc = V.load_case((0, 0, 0, 200, 60, 10))
    region = (80, 10, -5, 120, 50, 15)
    assert V.plane_of((80, 20, 0, 80, 40, 10), region, 1e-6, lc) == "CX0"
    assert V.plane_of((90, 50, 0, 110, 50, 10), region, 1e-6, lc) == "CY1"
    assert V.plane_of((6, 0, 0, 6, 60, 10), region, 1e-6, lc) == "TRIM"
    assert V.plane_of((90, 20, 10, 110, 40, 10), region, 1e-6, lc) is None   # the part's own top


# READING CALCULIX


def test_the_dat_reader_takes_each_sets_forces_the_displacements_and_the_energy(tmp_path):
    dat = tmp_path / "job.dat"
    dat.write_text(
        "\n forces (fx,fy,fz) for set CX0 and time  0.1000000E+01\n\n"
        "         3  1.000000E+00  2.000000E+00  0.000000E+00\n"
        "         4 -5.000000E-01  0.000000E+00  1.000000E+00\n"
        "\n displacements (vx,vy,vz) for set NALL and time  0.1000000E+01\n\n"
        "         3  1.000000E-03  0.000000E+00  0.000000E+00\n"
        "\n total internal energy for set EALL and time  0.1000000E+01\n\n"
        "        4.857248E+01\n")
    blocks, energy = V.read_dat(dat)
    assert energy == pytest.approx(48.57248)
    assert sorted(blocks) == [("displacements", "NALL"), ("forces", "CX0")]
    assert blocks[("forces", "CX0")][4].tolist() == [-0.5, 0.0, 1.0]


# ONE JOB, WITH A FAKE MESHER AND SOLVER


def _mesh(sets):
    """Ten nodes on a line along x and one dummy tet; `sets` names node tags."""
    tags = np.arange(1, 11)
    xyz = np.c_[np.linspace(0.0, 9.0, 10), np.zeros(10), np.zeros(10)]
    return V.Meshed(tags, xyz, np.array([1]), np.arange(1, 11).reshape(1, 10), dict(sets), 0.1)


def _solver(seen, energy=2.0, planes=None):
    def solve(m, work, bcs, *, reaction_sets, want_field, budget_s):
        seen.append({"bcs": bcs, "reaction_sets": list(reaction_sets), "want_field": want_field})
        out = {"ok": True, "energy": energy,
               "reactions": {k: (planes or {}).get(k, [0.0, 1.0, 0.0]) for k in reaction_sets}}
        if want_field:
            out["u"] = np.c_[np.zeros(len(m.tags)), m.xyz[:, 0] * 1e-3, np.zeros(len(m.tags))]
        return out
    return solve


def test_the_driver_clamps_one_end_and_displaces_the_other_along_the_bend(tmp_path):
    lc = V.load_case((0, 0, 0, 200, 60, 10))
    seen: list = []
    out = V.run_job({"kind": V.DRIVER, "brep": "x.brep", "h": 1.0, "lc": lc.to_dict(),
                     "work": str(tmp_path / "d"), "field": str(tmp_path / "d" / "f.npz")},
                    mesher=lambda *a: _mesh({"NFIX": [1, 2], "NLOAD": [9, 10]}),
                    solver=_solver(seen))
    assert out["ok"] and out["energy"] == 2.0
    bcs = seen[0]["bcs"]
    assert [(list(n), d) for n, d, _ in bcs] == [([1, 2], 1), ([1, 2], 2), ([1, 2], 3), ([9, 10], 2)]
    assert all(np.all(v == 0) for _, d, v in bcs[:3])
    assert np.allclose(bcs[3][2], 1e-3 * (lc.hi - lc.lo))
    assert seen[0]["want_field"] and np.load(out["field"])["u"].shape == (10, 3)


def test_a_driver_whose_load_strains_nothing_is_refused_and_a_slender_one_is_not(tmp_path):
    # held and moved ends on two solids that do not touch: the moved one translates, its energy is
    # roundoff (here negative, as abc_00013845_009 read), and no relative reading means anything
    lc = V.load_case((0, 0, 0, 200, 60, 10))
    delta, span = 1e-3 * (lc.hi - lc.lo), lc.hi - lc.lo
    scale = V.E_MPA * delta * delta * span

    def run(energy, tag):
        return V.run_job({"kind": V.DRIVER, "brep": "x.brep", "h": 1.0, "lc": lc.to_dict(),
                          "work": str(tmp_path / tag), "field": str(tmp_path / tag / "f.npz")},
                         mesher=lambda *a: _mesh({"NFIX": [1, 2], "NLOAD": [9, 10]}),
                         solver=_solver([], energy=energy))
    for energy in (-1.4e-11, 0.0, 1e-15 * scale):
        out = run(energy, "x")
        assert not out["ok"] and "does not strain the part" in out["why"]
    # a square bar 300 x longer than thick, bent at its end: 3EI/L^3 * delta^2 / 2 of the scale
    assert run(3 / (12 * 300 ** 4) / 2 * scale, "slender")["ok"]

    named = V.UserLoadCase(((0, 0, 0, 0, 60, 10),), ((200, 0, 0, 200, 60, 10),), (-1.0, 0.0, 0.0), 200.0)
    out = V.run_job({"kind": V.DRIVER, "brep": "x.brep", "h": 1.0, "lc": named.to_dict(),
                     "work": str(tmp_path / "n"), "field": str(tmp_path / "n" / "f.npz")},
                    mesher=lambda *a: _mesh({"NFIX": [1, 2], "NLOAD": [9, 10]}),
                    solver=_solver([], energy=-1e-11, planes={"NLOAD": [-3.0, 0.0, 0.0]}))
    assert not out["ok"] and "does not strain the part" in out["why"]


def test_a_piece_drives_every_cut_and_trimmed_face_from_the_driver_and_reads_only_the_cuts(tmp_path):
    lc = V.load_case((0, 0, 0, 200, 60, 10))
    xs = np.linspace(-5.0, 15.0, 21)
    g = np.array([[x, y, z] for x in xs for y in (-1.0, 1.0) for z in (-1.0, 1.0)])
    np.savez(tmp_path / "drive.npz", xyz=g, u=np.c_[g[:, 0] * 2e-3, np.zeros(len(g)), np.zeros(len(g))])
    seen: list = []
    out = V.run_job({"kind": V.PIECE, "brep": "p.brep", "h": 1.0, "lc": lc.to_dict(), "region": [0] * 6,
                     "tol": 1e-6, "drive": str(tmp_path / "drive.npz"), "work": str(tmp_path / "p")},
                    mesher=lambda *a: _mesh({"CX0": [1, 2], "CX1": [9], "TRIM": [5], "OTHER": [7]}),
                    solver=_solver(seen, energy=3.0, planes={"CX0": [1.0, 0, 0], "CX1": [-1.0, 0, 0]}))
    assert out["ok"] and out["energy"] == 3.0 and out["planes"]["CX0"] == [1.0, 0, 0]
    driven, dof, ux = seen[0]["bcs"][0]
    assert list(driven) == [1, 2, 5, 9] and dof == 1
    # the driver's field reproduced at the piece's nodes (x = 0, 1, 4, 8)
    assert np.allclose(ux, [0.0, 2e-3, 8e-3, 16e-3])
    assert seen[0]["reaction_sets"] == ["CX0", "CX1"]    # the trimmed face is driven, never read


def test_a_piece_that_holds_the_whole_part_is_driven_at_its_trimmed_ends_and_one_with_no_driven_face_is_not(tmp_path):
    # a feature's region larger than its (small) solid: no cut face, only the two trimmed ends - the driver's own
    # problem, solved with and without the feature, with no cut to read
    lc = V.load_case((0, 0, 0, 200, 60, 10))
    xs = np.linspace(-5.0, 15.0, 21)
    g = np.array([[x, y, z] for x in xs for y in (-1.0, 1.0) for z in (-1.0, 1.0)])
    np.savez(tmp_path / "drive.npz", xyz=g, u=np.c_[g[:, 0] * 2e-3, np.zeros(len(g)), np.zeros(len(g))])
    seen: list = []

    def piece(sets, tag):
        return V.run_job({"kind": V.PIECE, "brep": "p.brep", "h": 1.0, "lc": lc.to_dict(), "region": [0] * 6,
                          "tol": 1e-6, "drive": str(tmp_path / "drive.npz"), "work": str(tmp_path / tag)},
                         mesher=lambda *a: _mesh(sets), solver=_solver(seen, energy=3.0))
    out = piece({"TRIM": [1, 2, 9], "OTHER": [7]}, "whole")
    assert out["ok"] and out["energy"] == 3.0 and out["planes"] == {}
    assert list(seen[0]["bcs"][0][0]) == [1, 2, 9] and seen[0]["reaction_sets"] == []
    # ...and a region with neither a cut nor a trimmed end has nothing to drive it: never solved
    out = piece({"OTHER": [7]}, "none")
    assert not out["ok"] and out["why"] == "no cut faces" and len(seen) == 1


def test_a_mesh_larger_than_the_check_solves_is_not_solved(tmp_path):
    seen: list = []
    out = V.run_job({"kind": V.DRIVER, "brep": "x.brep", "h": 1.0, "max_tets": 0,
                     "lc": V.load_case((0, 0, 0, 200, 60, 10)).to_dict(), "work": str(tmp_path)},
                    mesher=lambda *a: _mesh({"NFIX": [1], "NLOAD": [10]}), solver=_solver(seen))
    assert not out["ok"] and "tets" in out["why"] and seen == []


@pytest.fixture
def whole_part_package(monkeypatch):
    """The whole-part package check, which decides when the clusters cannot be measured (PACKAGE_BY_CLUSTERS), studied
    on its own."""
    monkeypatch.setattr(V, "PACKAGE_BY_CLUSTERS", False)

# THE PACKAGE, ON A REAL PLATE WITH A FAKE RUNNER


def _plate_with_holes():
    pytest.importorskip("OCP")
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    plate = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(200, 60, 10)).Shape()
    for x in (80.0, 120.0):
        hole = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, 30, -1), gp_Dir(0, 0, 1)), 4.0, 12.0).Shape()
        plate = BRepAlgoAPI_Cut(plate, hole).Shape()
    return plate


def _package():
    from meshpipeline.cad.simplify.recognise import recognise
    plate = _plate_with_holes()
    cands, _ = recognise(plate)
    index = V.face_sigs(plate)
    feats = [V.FeatureToVerify(c.id, c.kind.value, c.radius, c.bbox,
                               tuple(index[i - 1][0] for i in c.faces)) for c in cands]
    simplified, why = V.defeature(plate, [index[i - 1][1] for c in cands for i in c.faces])
    assert simplified is not None, why
    return plate, simplified, feats


class _Runner:
    """Answers each job from its own BREP: a piece's energy is its volume, so filling a hole raises
    W and the estimate comes out negative, as a stiffening must."""

    def __init__(self, driver=None):
        self.specs: list[dict] = []
        self.driver = driver or {}

    def __call__(self, spec, budget_s):
        if spec["kind"] == V.TRIM:
            return V.trim_job(spec)                 # the end trims: geometry before any solve, not a job counted here
        self.specs.append(dict(spec))
        if spec["kind"] in (V.CUT, V.CONTAIN, V.DEFEATURE, V.TRIM):
            # the geometry is real: made here, as the pooled child would
            return {V.CUT: V.cut_job, V.CONTAIN: V.contain_job, V.DEFEATURE: V.defeature_job,
                    V.TRIM: V.trim_job}[spec["kind"]](spec)
        if spec["kind"] == V.DRIVER:
            if self.driver:
                return dict(self.driver)
            from pathlib import Path
            Path(spec["work"]).mkdir(parents=True, exist_ok=True)
            g = np.array([[x, y, z] for x in range(0, 201, 10) for y in (0, 60) for z in (0, 10)], dtype=float)
            np.savez(spec["field"], xyz=g, u=np.zeros_like(g))
            return {"ok": True, "energy": 1.0e6, "field": spec["field"], "elements": 5000}
        return {"ok": True, "energy": V._brep_volume(spec["brep"]), "elements": 100,
                "planes": {"CX0": [1.0, 0.0, 0.0], "CX1": [-1.0, 0.0, 0.0]}}


class _TimedRunner(_Runner):
    """The default answers, with a driver that reports how long it took."""

    def __init__(self, solve_s: float):
        super().__init__()
        self.solve_s = solve_s

    def __call__(self, spec, budget_s):
        out = super().__call__(spec, budget_s)
        if spec["kind"] == V.DRIVER:
            out.update(mesh_s=0.0, solve_s=self.solve_s)
        return out


def test_the_pieces_leave_the_package_check_its_time():
    plate, simplified, feats = _package()
    slow = _TimedRunner(solve_s=60.0)              # the package check needs ~150 s and only 120 s are left
    pv = V.verify_package(plate, simplified, feats, budget=0.001, margin=0.5,
                          deadline=time.monotonic() + 120, max_tets=10 ** 6, runner=slow, jobs=1)
    # the regions are cut while the driver solves (CUT jobs, beside it in time); no piece is solved
    assert [s["kind"] for s in slow.specs if s["kind"] != V.CUT] == [V.DRIVER] and pv.accepted == ()
    fast = _TimedRunner(solve_s=1.0)
    pv = V.verify_package(plate, simplified, feats, budget=0.001, margin=0.5,
                          deadline=time.monotonic() + 120, max_tets=10 ** 6, runner=fast, jobs=1)
    assert [s["kind"] for s in fast.specs].count(V.PIECE) == 2 * len(feats)


def test_one_driver_solve_then_two_pieces_per_feature_cut_from_the_original():
    plate, simplified, feats = _package()
    runner = _Runner()
    pv = V.verify_package(plate, simplified, feats, budget=0.001, margin=0.5,
                          deadline=time.monotonic() + 120, max_tets=10 ** 6, runner=runner, jobs=1)
    kinds = [s["kind"] for s in runner.specs]
    assert [k for k in kinds if k != V.CUT] == [V.DRIVER] + [V.PIECE] * (2 * len(feats))
    assert kinds.count(V.CUT) == len(feats)          # each region cut once, in its child, beside the driver
    assert len(feats) == 2 and not pv.abstained
    for e in pv.estimates:
        # the defeatured piece holds exactly one filled hole more than the original piece
        assert e.ok and e.estimate == pytest.approx(-(np.pi * 16 * 10) / 1.0e6, rel=1e-3)
        assert e.cut_mismatch == 0.0
    # a filled 8 mm hole reads 0.0503% here: just over the 0.05% screen, so neither is kept
    assert {v.reason for v in pv.verdicts} == {"over_screen"}
    pv = V.verify_package(plate, simplified, feats, budget=0.002, margin=0.5,
                          deadline=time.monotonic() + 120, max_tets=10 ** 6, runner=_Runner(), jobs=1)
    assert sorted(pv.accepted) == sorted(f.id for f in feats)


class _DelaunayFails(_Runner):
    """Pieces of the features in `fail` that gmsh's Delaunay (Algorithm3D 1) rejects as self-intersecting, as
    nist_ftc_06's did (13 Dec); `why` replaces the reason (a failure meshing another way cannot change)."""

    def __init__(self, fail, why="Exception: PLC Error:  A segment and a facet intersect at point"):
        super().__init__()
        self.fail, self.why = set(fail), why

    def __call__(self, spec, budget_s):
        if spec["kind"] == V.PIECE and Path(spec["brep"]).parent.name in self.fail and spec["alg3d"] == 1:
            self.specs.append(dict(spec))
            return {"ok": False, "why": self.why}
        return super().__call__(spec, budget_s)


def _piece_modes(runner, fid):
    return [(s["ho"], s["alg3d"]) for s in runner.specs if s["kind"] == V.PIECE and Path(s["brep"]).parent.name == fid]


def test_a_pair_the_mesher_failed_is_meshed_again_both_pieces_in_the_next_mode():
    plate, simplified, feats = _package()
    fid, other = feats[0].id, feats[1].id
    runner = _DelaunayFails({fid})
    pv = V.verify_package(plate, simplified, feats, budget=0.002, margin=0.5,
                          deadline=time.monotonic() + 120, max_tets=10 ** 6, runner=runner, jobs=1)
    # both pieces in one mode, never the original one way and its defeatured twin another; a Delaunay failure goes
    # straight to the other algorithm, not to straight-sided Delaunay first
    assert _piece_modes(runner, fid) == [(1, 1), (1, 1), (1, 4), (1, 4)]
    assert _piece_modes(runner, other) == [(1, 1), (1, 1)]                       # a pair that meshed: once
    assert sorted(pv.accepted) == sorted(f.id for f in feats)
    assert pv.driver["piece_modes"] == {fid: [1, 4]}


def test_a_pair_whose_elements_folded_tries_straight_sided_elements_first():
    plate, simplified, feats = _package()
    fid = feats[0].id

    class _Folds(_Runner):
        def __call__(self, spec, budget_s):
            if spec["kind"] == V.PIECE and Path(spec["brep"]).parent.name == fid and spec["ho"] == 1:
                self.specs.append(dict(spec))
                return {"ok": False, "why": "ccx failed: nonpositive jacobian determinant in element 14607"}
            return super().__call__(spec, budget_s)
    runner = _Folds()
    pv = V.verify_package(plate, simplified, feats, budget=0.002, margin=0.5,
                          deadline=time.monotonic() + 120, max_tets=10 ** 6, runner=runner, jobs=1)
    assert _piece_modes(runner, fid) == [(1, 1), (1, 1), (0, 1), (0, 1)] and fid in pv.accepted
    assert pv.driver["piece_modes"] == {fid: [0, 1]}


def test_a_pair_no_mode_meshes_is_tried_in_each_once_and_not_measured():
    plate, simplified, feats = _package()
    fid = feats[0].id

    class _Never(_Runner):
        def __call__(self, spec, budget_s):
            if spec["kind"] == V.PIECE and Path(spec["brep"]).parent.name == fid:
                self.specs.append(dict(spec))
                return {"ok": False, "why": "Exception: Invalid boundary mesh (overlapping facets) on surface 67"}
            return super().__call__(spec, budget_s)
    runner = _Never()
    pv = V.verify_package(plate, simplified, feats, budget=0.002, margin=0.5,
                          deadline=time.monotonic() + 120, max_tets=10 ** 6, runner=runner, jobs=1)
    assert sorted(set(_piece_modes(runner, fid))) == sorted(V.MESH_MODES) and len(_piece_modes(runner, fid)) == 6
    assert fid not in pv.accepted


def test_a_piece_too_large_or_out_of_time_is_not_meshed_again():
    plate, simplified, feats = _package()
    for why in (f"900000 {V.TOO_MANY_TETS}", "out of time"):
        runner = _DelaunayFails({feats[0].id}, why=why)
        pv = V.verify_package(plate, simplified, feats, budget=0.002, margin=0.5,
                              deadline=time.monotonic() + 120, max_tets=10 ** 6, runner=runner, jobs=1)
        assert _piece_modes(runner, feats[0].id) == [(1, 1), (1, 1)], why
        assert feats[0].id not in pv.accepted


def _tet10(corners, bulge=0.0):
    """One 10-node tet: its mid-nodes on its edges, the 1-2 edge's pushed `bulge` out along z."""
    c = np.asarray(corners, dtype=float)
    mids = [(c[a] + c[b]) / 2 for a, b in ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))]
    mids[0] = mids[0] + np.array([0.0, 0.0, -bulge])
    xyz = np.vstack([c, mids])
    tags = np.arange(1, 11)
    return V.Meshed(tags, xyz, np.array([1]), tags.reshape(1, 10), {}, 0.0)


def test_a_mesh_is_measured_as_the_solver_has_it_curved_mid_nodes_counted():
    corners = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1)]
    assert V.mesh_volume(_tet10(corners)) == pytest.approx(1 / 6, rel=1e-12)     # straight: as its corners
    # a mid-node pushed d out of a face of area A adds its quadratic bulge, the integral of 4 L1 L2 times d: A d / 3
    assert V.mesh_volume(_tet10(corners, bulge=0.3)) == pytest.approx(1 / 6 + 0.5 * 0.3 / 3, rel=1e-9)


def test_a_coarse_curved_mesh_holds_the_cad_volume_its_corners_alone_do_not(tmp_path):
    pytest.importorskip("gmsh")
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    brep = tmp_path / "boss.brep"
    V.write_brep(BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)), 16.0, 30.0).Shape(), brep)
    m = V.mesh_brep(str(brep), 4.3, lambda b: None)          # nist_ftc_06's hole pieces: 1.1% short by corners
    assert not isinstance(m, str), m
    p = m.xyz[V._row_index(m.tags)[m.conn[:, :4]]]
    corners = float(np.abs(np.einsum("ij,ij->i", np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]),
                                     p[:, 3] - p[:, 0])).sum() / 6.0)
    cad = np.pi * 16.0 ** 2 * 30.0
    assert corners < (1 - V.MESH_VOLUME_TOLERANCE) * cad < V.mesh_volume(m)
    assert V.mesh_volume(m) == pytest.approx(cad, rel=1e-3)


def test_a_solid_far_past_the_check_is_too_large_before_its_trim_one_near_it_is_not():
    pytest.importorskip("OCP")
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    slab = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(200, 60, 2)).Shape()      # a 2 mm wall: h = 1
    lc = V.load_case(V.bbox_of(slab))
    trimmed = V.prepare(slab, lc)
    est = V.estimated_tets(V.volume(trimmed.trimmed), trimmed.h)
    # far past what the check solves: known without the trim, in the words of the trimmed gate
    why = V.too_large_untrimmed(slab, lc, int(est / (2 * V.UNTRIMMED_MARGIN)))
    assert why.startswith("the part needs at least") and "more than this check solves" in why
    # past it, but within the margin: only the trim can tell
    assert V.too_large_untrimmed(slab, lc, int(est / 1.5)) == ""
    assert V.too_large_untrimmed(slab, V.UserLoadCase.__new__(V.UserLoadCase), 1) == ""   # named faces: never



def test_the_size_screen_before_the_trim_leaves_the_solid_as_it_was():
    # its wall rays triangulate what they cast on; the trim and the check after it must make their own
    pytest.importorskip("OCP")
    from OCP.BRep import BRep_Tool
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS

    def triangulated(s):
        n, ex = 0, TopExp_Explorer(s, TopAbs_FACE)
        while ex.More():
            n += BRep_Tool.Triangulation_s(TopoDS.Face_s(ex.Current()), TopLoc_Location()) is not None
            ex.Next()
        return n
    rod = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(1, 0, 0)), 5.0, 120.0).Shape()
    V.too_large_untrimmed(rod, V.load_case(V.bbox_of(rod)), 10 ** 9)
    assert triangulated(rod) == 0


def test_a_part_too_large_to_verify_abstains_without_solving():
    plate, simplified, feats = _package()
    runner = _Runner()
    pv = V.verify_package(plate, simplified, feats, budget=0.001, margin=0.5,
                          deadline=time.monotonic() + 120, max_tets=10, runner=runner)
    assert runner.specs == []
    assert "tets" in pv.abstained and pv.accepted == ()
    assert all(v.reason == "not_verified" for v in pv.verdicts)


def test_a_failed_driver_is_retried_in_each_mesher_mode_then_abstains():
    plate, simplified, feats = _package()
    runner = _Runner(driver={"ok": False, "why": "worker died"})
    pv = V.verify_package(plate, simplified, feats, budget=0.001, margin=0.5,
                          deadline=time.monotonic() + 120, max_tets=10 ** 6, runner=runner)
    # the driver's modes only: a region may be cut beside the first attempt before it fails (the cuts run meanwhile)
    assert [(s["ho"], s["alg3d"]) for s in runner.specs if s["kind"] == V.DRIVER] == list(V.MESH_MODES)
    assert "driver solve failed" in pv.abstained and pv.accepted == ()


def test_a_driver_too_large_or_out_of_time_is_not_retried():
    plate, simplified, feats = _package()
    for answer in ({"ok": False, "why": "600000 tets is more than this check solves"},
                   {"ok": False, "why": "timed out", "timed_out": True}):
        runner = _Runner(driver=answer)
        V.verify_package(plate, simplified, feats, budget=0.001, margin=0.5,
                         deadline=time.monotonic() + 120, max_tets=10 ** 6, runner=runner)
        assert [s["kind"] for s in runner.specs].count(V.DRIVER) == 1


def test_without_calculix_the_check_is_unavailable_not_failed(monkeypatch):
    plate, simplified, feats = _package()
    monkeypatch.setattr(V.shutil, "which", lambda name: None)
    with pytest.raises(V.VerifyUnavailable, match="CalculiX"):
        V.verify_package(plate, simplified, feats, budget=0.001, margin=0.5,
                         deadline=time.monotonic() + 120, max_tets=10 ** 6)


def test_a_feature_is_found_again_by_what_its_faces_are():
    plate, simplified, feats = _package()
    assert V.find_faces(plate, feats[0].faces, 1e-6) is not None
    # filled: its wall is gone from the simplified part
    assert V.find_faces(simplified, feats[0].faces, 1e-6) is None


def test_a_defeaturing_that_changes_nothing_is_refused():
    pytest.importorskip("OCP")
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    box = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(10, 10, 10)).Shape()
    out, why = V.defeature(box, [])
    assert out is None and why


# THE PACKAGE DECIDES: the accepted features are measured removed TOGETHER before anything is kept


class _PackageRunner(_Runner):
    """A driver whose energy follows its part: the trimmed original answers `w_original`, the fully
    simplified part `w_all`, a part with only some features removed `w_some`."""

    def __init__(self, *, w_original=1.0e6, w_all=1.0e6, w_some=1.0e6, fail_original=False, plc_modes=()):
        super().__init__()
        self.w = {"package_original": w_original, "driver": w_all, "package": w_some}
        self.fail_original = fail_original
        self.plc_modes = set(plc_modes)          # (ho, alg3d) in which the trimmed original does not mesh
        self.volumes: dict[str, float] = {}

    def __call__(self, spec, budget_s):
        out = super().__call__(spec, budget_s)
        if spec["kind"] != V.DRIVER:
            return out
        from pathlib import Path
        name = Path(spec.get("brep", "")).stem
        self.volumes[name] = V._brep_volume(spec["brep"])     # read now: the check's directory goes with it
        if name == "package_original" and self.fail_original:
            return {"ok": False, "why": "worker died"}
        if name == "package_original" and (spec["ho"], spec["alg3d"]) in self.plc_modes:
            return {"ok": False, "why": "Exception: PLC Error:  A segment and a facet intersect at point"}
        return {**out, "energy": self.w[name]}


def _verify(runner, *, budget=0.002, margin=0.5):
    plate, simplified, feats = _package()
    return feats, V.verify_package(plate, simplified, feats, budget=budget, margin=margin,
                                   deadline=time.monotonic() + 120, max_tets=10 ** 6, runner=runner, jobs=1)


@pytest.mark.usefixtures("whole_part_package")
def test_every_feature_kept_reuses_the_driver_and_reports_the_measured_change():
    runner = _PackageRunner(w_original=1.0e6, w_all=1.0e6 * (1 + 0.0009))
    feats, pv = _verify(runner)
    names = [Path(s["brep"]).stem for s in runner.specs if s["kind"] == V.DRIVER]
    assert names == ["driver", "package_original"]          # one extra solve: the original
    assert sorted(pv.accepted) == sorted(f.id for f in feats)
    assert pv.package["ok"] and pv.package["reused_driver"] is True
    assert pv.estimated_change == pytest.approx(-0.0009)
    assert pv.to_dict()["package"]["change"] == pytest.approx(-0.0009)


@pytest.mark.usefixtures("whole_part_package")
def test_an_original_that_does_not_mesh_is_solved_with_its_package_in_the_next_mesher_mode():
    # every feature kept, but the trimmed original meshes only frontally: the driver's answer, meshed the
    # default way, is not compared with it - the simplified part is solved again in the original's mode
    runner = _PackageRunner(w_original=1.0e6, w_all=1.0e6 * (1 + 0.0009), plc_modes=V.MESH_MODES[:2])
    feats, pv = _verify(runner)
    solved = [(Path(s["brep"]).stem, s["ho"], s["alg3d"]) for s in runner.specs if s["kind"] == V.DRIVER]
    assert solved == [("driver", 1, 1), ("package_original", 1, 1), ("package_original", 0, 1),
                      ("package_original", 1, 4), ("package", 1, 4)]
    assert runner.volumes["package"] == pytest.approx(runner.volumes["driver"])
    assert pv.package["ok"] and pv.package["reused_driver"] is False and pv.package["alg3d"] == 4
    assert sorted(pv.accepted) == sorted(f.id for f in feats)


@pytest.mark.usefixtures("whole_part_package")
def test_a_package_that_measures_over_budget_keeps_nothing():
    feats, pv = _verify(_PackageRunner(w_original=1.0e6, w_all=1.0e6 * (1 + 0.005)))
    assert pv.accepted == ()
    assert {v.reason for v in pv.verdicts} == {"package_over_budget"}
    assert "over the 0.20% budget" in pv.verdicts[0].detail
    assert pv.spent == 0.0 and pv.estimated_change == 0.0


@pytest.mark.usefixtures("whole_part_package")
def test_a_package_that_cannot_be_measured_keeps_nothing():
    feats, pv = _verify(_PackageRunner(fail_original=True))
    assert pv.accepted == ()
    assert {v.reason for v in pv.verdicts} == {"package_not_verified"}
    assert "the original did not solve" in pv.verdicts[0].detail


@pytest.mark.usefixtures("whole_part_package")
def test_a_partial_package_is_solved_with_only_the_kept_features_removed():
    # margin 1.0 and a budget between one hole's 0.0503% and two: the ledger keeps exactly one
    runner = _PackageRunner(w_original=1.0e6, w_some=1.0e6 * (1 + 0.0005))
    feats, pv = _verify(runner, budget=0.0008, margin=1.0)
    assert len(pv.accepted) == 1
    specs = {Path(s["brep"]).stem: s for s in runner.specs if s["kind"] == V.DRIVER}
    assert set(specs) == {"driver", "package_original", "package"}
    # the package part is the original with ONE hole filled: between the original and the full simplification
    v_orig, v_pkg = runner.volumes["package_original"], runner.volumes["package"]
    assert v_pkg - v_orig == pytest.approx(np.pi * 16 * 10, rel=1e-3)
    assert runner.volumes["driver"] - v_pkg == pytest.approx(np.pi * 16 * 10, rel=1e-3)
    assert pv.package["reused_driver"] is False
    assert pv.estimated_change == pytest.approx(-0.0005)


def test_the_package_check_can_be_studied_off():
    import meshpipeline.cad.simplify.verify as mod
    runner = _PackageRunner(w_all=1.0e6 * (1 + 0.005))
    old = mod.PACKAGE_CHECK
    mod.PACKAGE_CHECK = False
    try:
        feats, pv = _verify(runner)
    finally:
        mod.PACKAGE_CHECK = old
    assert sorted(pv.accepted) == sorted(f.id for f in feats) and pv.package == {}


# THE BOUND: under displacement control W only grows with material, so the two one-signed groups bound every subset


def _ribbed_plate():
    """A plate with two holes (removing them adds material) and a rib whose two inner corners are filleted
    (removing them takes it away)."""
    pytest.importorskip("OCP")
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    part = BRepAlgoAPI_Fuse(BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(200, 60, 10)).Shape(),
                            BRepPrimAPI_MakeBox(gp_Pnt(90, 0, 10), gp_Pnt(110, 60, 30)).Shape()).Shape()
    fillet = BRepFilletAPI_MakeFillet(part)
    ex = TopExp_Explorer(part, TopAbs_EDGE)
    while ex.More():
        c = BRepAdaptor_Curve(TopoDS.Edge_s(ex.Current()))
        a, b = c.Value(c.FirstParameter()), c.Value(c.LastParameter())
        if all(abs(q.Z() - 10) < 1e-6 for q in (a, b)) and abs(a.X() - b.X()) < 1e-6 and min(
                abs(a.X() - 90), abs(a.X() - 110)) < 1e-6:
            fillet.Add(3.0, TopoDS.Edge_s(ex.Current()))
        ex.Next()
    part = fillet.Shape()
    for x in (40.0, 160.0):
        part = BRepAlgoAPI_Cut(part, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, 30, -1), gp_Dir(0, 0, 1)),
                                                              4.0, 12.0).Shape()).Shape()
    return part


def _features(part, *, adds=None):
    from meshpipeline.cad.simplify.recognise import recognise
    from meshpipeline.cad.simplify.simplify import adds_material
    cands, _ = recognise(part)
    index = V.face_sigs(part)
    feats = [V.FeatureToVerify(c.id, c.kind.value, c.radius, c.bbox, tuple(index[i - 1][0] for i in c.faces),
                               adds=(adds or {}).get(c.id, adds_material(c))) for c in cands]
    simplified, why = V.defeature(part, [index[i - 1][1] for c in cands for i in c.faces])
    assert simplified is not None, why
    return simplified, feats


class _VolumeRunner(_Runner):
    """Every whole-part solve answers its part's volume: an energy that, like the real one under displacement
    control, only grows with material. Pieces answer as _Runner's do."""

    def __init__(self):
        super().__init__()
        self.volumes: dict[str, float] = {}

    def __call__(self, spec, budget_s):
        out = super().__call__(spec, budget_s)
        if spec["kind"] != V.DRIVER:
            return out
        name = Path(spec.get("brep", "")).stem
        self.volumes[name] = V._brep_volume(spec["brep"])
        return {**out, "energy": self.volumes[name]}

    def solved(self):
        names = [Path(s["brep"]).stem for s in self.specs if s["kind"] == V.DRIVER]
        # the driver and the original solve side by side: which of the two reaches the runner first is not fixed
        return sorted(names[:2], key=lambda n: n != "driver") + names[2:]


class _MeetingRunner(_VolumeRunner):
    """The driver's solve waits (up to 10 s) for the original's to start: it sees it only if the two run at once."""

    def __init__(self):
        super().__init__()
        self.original_started = threading.Event()
        self.met: bool | None = None

    def __call__(self, spec, budget_s):
        name = Path(spec.get("brep", "")).stem
        if spec["kind"] == V.DRIVER and name == "package_original":
            self.original_started.set()
        elif spec["kind"] == V.DRIVER and name == "driver":
            self.met = self.original_started.wait(timeout=10)
        return super().__call__(spec, budget_s)


def _bound_verify(part, simplified, feats, runner, *, budget, margin=0.5):
    return V.verify_package(part, simplified, feats, budget=budget, margin=margin,
                            deadline=time.monotonic() + 120, max_tets=10 ** 6, runner=runner, jobs=1)


def test_removals_that_all_add_material_are_bounded_by_the_package_itself_and_need_no_piece():
    plate = _plate_with_holes()
    simplified, feats = _features(plate)
    assert all(f.adds for f in feats)
    runner = _VolumeRunner()
    pv = _bound_verify(plate, simplified, feats, runner, budget=0.02)
    assert runner.solved() == ["driver", "package_original"]          # two global solves, no piece
    v_o, v_s = runner.volumes["package_original"], runner.volumes["driver"]
    assert sorted(pv.accepted) == sorted(f.id for f in feats)
    assert pv.package["method"] == "bound" and pv.estimated_change == pytest.approx(-(v_s - v_o) / v_o)
    assert pv.spent == pytest.approx(abs(pv.estimated_change))
    assert all("bound" in v.detail and v.estimate is None for v in pv.verdicts)


def test_the_original_solves_beside_the_driver_and_the_bound_reuses_it():
    plate = _plate_with_holes()
    simplified, feats = _features(plate)
    runner = _MeetingRunner()
    pv = _bound_verify(plate, simplified, feats, runner, budget=0.02)
    assert runner.met is True                                          # both were solving at once
    assert runner.solved() == ["driver", "package_original"]          # and the bound solved nothing again
    assert pv.package["method"] == "bound" and pv.package["reused_driver"] is True


def test_side_by_side_the_driver_and_the_original_each_get_half_the_solver_threads(monkeypatch):
    plate = _plate_with_holes()
    simplified, feats = _features(plate)
    runner = _MeetingRunner()
    pv = _bound_verify(plate, simplified, feats, runner, budget=0.02)
    whole = {Path(s["brep"]).stem: s.get("threads") for s in runner.specs if s["kind"] == V.DRIVER}
    assert whole == {"driver": V.WHOLE_THREADS // 2, "package_original": V.WHOLE_THREADS // 2}
    assert pv.driver["original"]["side_by_side"] is True and pv.driver["original"]["threads"] == V.WHOLE_THREADS // 2
    # one after the other, each has them all (the spec carries none: the child's default, WHOLE_THREADS)
    monkeypatch.setattr(V, "estimated_tets", lambda volume, h: 600)
    monkeypatch.setattr(V, "mesh_tets", lambda shape, h: 600)
    alone = _VolumeRunner()
    pv = V.verify_package(plate, simplified, feats, budget=0.02, margin=0.5, deadline=time.monotonic() + 120,
                          max_tets=1000, runner=alone, jobs=1)
    assert all(s.get("threads") is None for s in alone.specs if s["kind"] == V.DRIVER)
    assert pv.driver["original"]["side_by_side"] is False


def test_the_original_waits_for_the_driver_when_the_two_would_not_fit_the_memory_together(monkeypatch):
    plate = _plate_with_holes()
    simplified, feats = _features(plate)
    est = V.estimated_tets(V.volume(V.trim(simplified, V.load_case(V.bbox_of(plate)), 1.0)), 1.0)
    runner = _MeetingRunner()
    # each one fits the cap, the two together do not
    monkeypatch.setattr(V, "estimated_tets", lambda volume, h: 600)
    monkeypatch.setattr(V, "mesh_tets", lambda shape, h: 600)
    pv = V.verify_package(plate, simplified, feats, budget=0.02, margin=0.5, deadline=time.monotonic() + 120,
                          max_tets=1000, runner=runner, jobs=1)
    assert est > 0 and runner.met is False
    assert [Path(s["brep"]).stem for s in runner.specs if s["kind"] == V.DRIVER] == ["driver", "package_original"]
    assert pv.package["method"] == "bound"


def test_removals_that_both_add_and_take_material_are_bounded_by_each_group_alone():
    part = _ribbed_plate()
    simplified, feats = _features(part)
    assert {f.adds for f in feats} == {True, False}
    runner = _VolumeRunner()
    pv = _bound_verify(part, simplified, feats, runner, budget=0.02)
    assert runner.solved() == ["driver", "package_original", "bound_adds", "bound_removes"]
    v = runner.volumes
    # the holes filled: two 8 mm holes 10 deep more; the fillets cut away: two corners of (1 - pi/4) r^2 x 60 less
    assert v["bound_adds"] - v["package_original"] == pytest.approx(2 * np.pi * 16 * 10, rel=1e-3)
    assert v["package_original"] - v["bound_removes"] == pytest.approx(2 * (1 - np.pi / 4) * 9 * 60, rel=1e-3)
    assert pv.package["bound"] == pytest.approx((v["bound_adds"] - v["package_original"]) / v["package_original"])
    assert sorted(pv.accepted) == sorted(f.id for f in feats)
    # the whole package lies between the two groups, as every subset must
    assert pv.package["removes"] >= pv.package["change"] >= pv.package["adds"]


def test_a_group_that_is_not_one_signed_is_not_bounded_and_the_pieces_decide_its_features():
    plate = _plate_with_holes()
    simplified, feats = _features(plate, adds={"hole1": False})      # a filled hole said to take material away
    runner = _VolumeRunner()
    pv = _bound_verify(plate, simplified, feats, runner, budget=0.02)
    assert not pv.driver["bound"]["ok"] and "the removes group: removing them adds" in pv.driver["bound"]["why"]
    assert "bound_removes" not in runner.solved()
    # hole0's group (removing it adds material, as said) was measured before: kept on that, with no piece
    assert [Path(s["brep"]).parent.name for s in runner.specs if s["kind"] == V.PIECE] == ["hole1", "hole1"]
    by_id = {v.id: v for v in pv.verdicts}
    assert by_id["hole0"].accepted and "its group" in by_id["hole0"].detail
    # hole1's piece measured what filling a hole does, against its label: one of the two is wrong, so it is not kept
    assert not by_id["hole1"].accepted and "cannot make" in by_id["hole1"].detail
    assert pv.package["ok"] and pv.package.get("method") != "bound"


@pytest.mark.usefixtures("whole_part_package")
def test_a_one_signed_package_is_bounded_only_when_the_booleans_agree_with_its_labels():
    plate = _plate_with_holes()
    simplified, feats = _features(plate, adds={"hole0": False, "hole1": False})   # filled holes said to take material
    runner = _VolumeRunner()
    pv = _bound_verify(plate, simplified, feats, runner, budget=0.02)
    assert not pv.driver["bound"]["ok"] and "the package: removing them adds" in pv.driver["bound"]["why"]
    assert [s["kind"] for s in runner.specs].count(V.PIECE) == 2 * len(feats)     # the pieces decide
    assert pv.package.get("method") != "bound"


@pytest.mark.usefixtures("whole_part_package")
def test_a_bound_over_the_budget_hands_the_original_s_solve_to_the_package_check():
    # each hole's piece reads about 0.42%, both together 0.84%: over a 0.6% budget, so the bound fails and the
    # ledger keeps one - and the package check reuses the original the bound already solved
    plate = _plate_with_holes()
    simplified, feats = _features(plate)
    runner = _VolumeRunner()
    pv = _bound_verify(plate, simplified, feats, runner, budget=0.006, margin=1.0)
    assert pv.driver["bound"]["ok"] is True and pv.driver["bound"]["bound"] > 0.006
    assert len(pv.accepted) == 1
    assert runner.solved() == ["driver", "package_original", "package"]


class _SlowOriginalRunner(_VolumeRunner):
    """_VolumeRunner's answers, the driver solving in 10 s and the original in 40 s."""

    def __call__(self, spec, budget_s):
        out = super().__call__(spec, budget_s)
        if spec["kind"] == V.DRIVER:
            out.update(mesh_s=0.0, solve_s=40.0 if Path(spec.get("brep", "")).stem == "package_original" else 10.0)
        return out


def test_once_the_original_is_solved_the_package_check_is_reserved_its_size():
    # a package of a few accepted features is nearly the original: 45 s left would cover a reserve sized on the
    # driver (1.5 x 10 s) but not one sized on the original (1.5 x 40 s, solved beside the driver: / 1.25 = 48 s),
    # so no piece starts and nothing is lost
    plate = _plate_with_holes()
    simplified, feats = _features(plate)
    runner = _SlowOriginalRunner()
    pv = V.verify_package(plate, simplified, feats, budget=0.006, margin=1.0, deadline=time.monotonic() + 45,
                          max_tets=10 ** 6, runner=runner, jobs=1)
    assert runner.solved() == ["driver", "package_original"]
    assert [s["kind"] for s in runner.specs].count(V.PIECE) == 0 and pv.accepted == ()
    roomy = _SlowOriginalRunner()
    pv = V.verify_package(plate, simplified, feats, budget=0.006, margin=1.0, deadline=time.monotonic() + 120,
                          max_tets=10 ** 6, runner=roomy, jobs=1)
    assert [s["kind"] for s in roomy.specs].count(V.PIECE) == 2 * len(feats) and len(pv.accepted) == 1


def test_an_original_solved_beside_the_driver_is_reserved_its_time_alone(monkeypatch):
    # 56 s: an original that took 40 s beside the driver takes ~32 s alone, so the reserve is 1.5 x 32 = 48 s and the
    # pieces start; the same 40 s solved alone is reserved 60 s, and they do not
    plate = _plate_with_holes()
    simplified, feats = _features(plate)
    beside = _SlowOriginalRunner()
    V.verify_package(plate, simplified, feats, budget=0.006, margin=1.0, deadline=time.monotonic() + 56,
                     max_tets=10 ** 6, runner=beside, jobs=1)
    assert [s["kind"] for s in beside.specs].count(V.PIECE) == 2 * len(feats)
    monkeypatch.setattr(V, "estimated_tets", lambda volume, h: 600)       # the two do not fit side by side
    monkeypatch.setattr(V, "mesh_tets", lambda shape, h: 600)
    alone = _SlowOriginalRunner()
    V.verify_package(plate, simplified, feats, budget=0.006, margin=1.0, deadline=time.monotonic() + 56,
                     max_tets=1000, runner=alone, jobs=1)
    assert [s["kind"] for s in alone.specs].count(V.PIECE) == 0


def test_a_group_inside_the_budget_alone_is_kept_and_only_the_other_group_gets_pieces():
    # the two fillets cut away 0.16% of this part's W, the two holes filled add 0.70%: over a 0.3% budget the
    # fillets are kept on their group's own measurement, and only the holes are solved piece by piece
    part = _ribbed_plate()
    simplified, feats = _features(part)
    runner = _VolumeRunner()
    pv = _bound_verify(part, simplified, feats, runner, budget=0.003)
    fillets = {f.id for f in feats if f.adds is False}
    assert runner.solved() == ["driver", "package_original", "bound_adds", "bound_removes"]   # no extra package solve
    assert sorted(Path(s["brep"]).parent.name for s in runner.specs if s["kind"] == V.PIECE) == sorted(
        2 * [f.id for f in feats if f.adds])
    assert set(pv.accepted) == fillets                    # each hole's piece reads ~0.35%, over the 0.15% screen
    assert pv.package["method"] == "bound_group" and pv.estimated_change == pytest.approx(pv.driver["bound"]["removes"])


def test_the_ledger_leaves_headroom_for_a_package_that_measures_above_its_sum():
    # nist_ctc_05: a ledger filled to the edge kept 13 features or none, on whether its package read 0.067% or 0.102%
    assert 0.0 < V.LEDGER_FILL < 1.0
    ests = [_est("a", -0.0004), _est("b", -0.00035), _est("c", 0.0002)]
    verdicts, spent, _ = V.judge(ests, budget=0.001, margin=1.0)
    assert [v.reason for v in verdicts] == ["over_budget", "accepted", "accepted"]
    assert spent == pytest.approx(0.00055) and spent <= V.LEDGER_FILL * 0.001


@pytest.mark.usefixtures("whole_part_package")
def test_the_ledger_adds_to_a_kept_group_from_what_that_group_spent_and_the_package_decides(monkeypatch):
    monkeypatch.setattr(V, "LEDGER_FILL", 1.0)        # this part's arithmetic is set against the whole budget
    part = _ribbed_plate()
    simplified, feats = _features(part)
    runner = _VolumeRunner()
    pv = _bound_verify(part, simplified, feats, runner, budget=0.006, margin=1.0)
    holes = [v for v in pv.verdicts if v.id.startswith("hole")]
    # fillets 0.16% + one hole ~0.35% fit 0.6%, the second hole does not
    assert sorted(v.reason for v in holes) == ["accepted", "over_budget"]
    assert {f.id for f in feats if f.adds is False} < set(pv.accepted) and len(pv.accepted) == 3
    # the original was solved once, by the bound; the package check solved only the kept set
    assert runner.solved() == ["driver", "package_original", "bound_adds", "bound_removes", "package"]
    v = runner.volumes
    assert pv.estimated_change == pytest.approx(-(v["package"] - v["package_original"]) / v["package_original"])


# SUPPORTS AND LOADS THE CUSTOMER NAMED ON FACES


def _face_at(shape, axis: int, value: float) -> int:
    """The 1-based index of the planar face of `shape` lying on the plane `axis` = `value`."""
    from meshpipeline.cad.simplify.recognise import _faces
    for i, f in enumerate(_faces(shape)[0], start=1):
        b = V.bbox_of(f)
        if abs(b[axis] - value) < 1e-6 and abs(b[axis + 3] - value) < 1e-6:
            return i
    raise AssertionError("no such face")


def _bore(shape, x: float) -> int:
    from meshpipeline.cad.simplify.recognise import _faces
    for i, f in enumerate(_faces(shape)[0], start=1):
        b = V.bbox_of(f)
        if abs((b[0] + b[3]) / 2 - x) < 0.5 and b[5] - b[2] > 5 and b[3] - b[0] < 10:
            return i
    raise AssertionError("no such bore")


def test_named_faces_make_a_load_case_that_pushes_the_loaded_face_into_the_part():
    plate = _plate_with_holes()
    held, loaded = _face_at(plate, 0, 0.0), _face_at(plate, 0, 200.0)
    lc = V.user_load_case(plate, [held], [loaded])
    assert np.allclose(lc.direction, (-1.0, 0.0, 0.0), atol=1e-6)
    assert lc.fixed[0][0] == pytest.approx(0.0, abs=1e-6) and lc.loaded[0][3] == pytest.approx(200.0, abs=1e-6)
    again = V.load_case_from_dict(lc.to_dict())
    assert isinstance(again, V.UserLoadCase) and again == lc
    assert isinstance(V.load_case_from_dict(V.load_case((0, 0, 0, 200, 60, 10)).to_dict()), V.LoadCase)


def test_a_loaded_bore_has_no_direction_of_its_own_so_it_is_pushed_across_the_part():
    plate = _plate_with_holes()
    lc = V.user_load_case(plate, [_face_at(plate, 0, 0.0)], [_bore(plate, 120.0)])
    assert np.allclose(lc.direction, (0.0, 1.0, 0.0), atol=1e-6)     # the plate's second-longest axis


def test_faces_that_are_not_this_parts_are_refused():
    plate = _plate_with_holes()
    with pytest.raises(ValueError):
        V.user_load_case(plate, [1], [])
    with pytest.raises(ValueError):
        V.user_load_case(plate, [1], [1])
    with pytest.raises(ValueError):
        V.user_load_case(plate, [1], [10_000])


def test_a_feature_on_or_next_to_a_named_face_is_near_the_boundary_and_one_far_from_it_is_not():
    plate = _plate_with_holes()
    lc = V.user_load_case(plate, [_face_at(plate, 0, 0.0)], [_bore(plate, 80.0)])
    near = (76.0, 26.0, 0.0, 84.0, 34.0, 10.0)                    # the loaded bore itself
    far = (116.0, 26.0, 0.0, 124.0, 34.0, 10.0)
    assert V.near_ends(near, lc, V.zone_pad(4.0, 200.0)) and not V.near_ends(far, lc, V.zone_pad(4.0, 200.0))
    assert V.trim(plate, lc, 200.0) is plate                      # nothing is cut off a named case


def test_the_driver_under_named_faces_clamps_them_and_moves_the_loaded_ones_as_one(tmp_path):
    lc = V.UserLoadCase(((0, 0, 0, 0, 60, 10),), ((200, 0, 0, 200, 60, 10),), (-1.0, 0.0, 0.0), 200.0)
    seen: list = []
    out = V.run_job({"kind": V.DRIVER, "brep": "x.brep", "h": 1.0, "lc": lc.to_dict(),
                     "work": str(tmp_path / "d"), "field": str(tmp_path / "d" / "f.npz")},
                    mesher=lambda *a: _mesh({"NFIX": [1, 2], "NLOAD": [2, 9, 10]}),
                    solver=_solver(seen, planes={"NLOAD": [-3.0, 0.0, 0.0]}))
    assert out["ok"]
    bcs = seen[0]["bcs"]
    assert [(list(n), d) for n, d, _ in bcs] == [([1, 2], 1), ([1, 2], 2), ([1, 2], 3),
                                                 ([9, 10], 1), ([9, 10], 2), ([9, 10], 3)]   # node 2 stays held
    assert np.allclose(bcs[3][2], -0.2) and np.allclose(bcs[4][2], 0.0) and np.allclose(bcs[5][2], 0.0)
    nothing = V.run_job({"kind": V.DRIVER, "brep": "x.brep", "h": 1.0, "lc": lc.to_dict(),
                         "work": str(tmp_path / "e"), "field": str(tmp_path / "e" / "f.npz")},
                        mesher=lambda *a: _mesh({"NFIX": [1, 2]}), solver=_solver([]))
    assert not nothing["ok"] and "named faces" in nothing["why"]


def test_the_driver_names_mesh_surfaces_by_the_named_faces_boxes_and_a_piece_drives_them():
    lc = V.UserLoadCase(((0, 0, 0, 0, 60, 10),), ((200, 0, 0, 200, 60, 10),), (-1.0, 0.0, 0.0), 200.0)
    pick = V._driver_pick(lc)
    assert pick((0, 0, 0, 0, 60, 10)) == "NFIX" and pick((200, 0, 0, 200, 60.05, 10)) == "NLOAD"
    assert pick((0, 0, 0, 200, 60, 0)) is None
    region = (150.0, -5.0, -5.0, 260.0, 65.0, 15.0)
    assert V.plane_of((150, 0, 0, 150, 60, 10), region, 1e-6, lc) == "CX0"
    assert V.plane_of((200, 10, 2, 200, 50, 8), region, 1e-6, lc) == "TRIM"     # part of the loaded face
    assert V.plane_of((160, 0, 10, 200, 60, 10), region, 1e-6, lc) is None


def test_a_piece_child_solves_on_one_thread_and_a_whole_part_child_on_several(tmp_path, monkeypatch):
    import json
    import subprocess

    seen: list = []

    class _Proc:
        returncode = 0

        def __init__(self, cmd, **kw):
            spec = json.loads(Path(cmd[-1]).read_text())
            assert cmd[0] == "env" and "env" not in kw
            pins = dict(a.split("=", 1) for a in cmd[1:] if "=" in a and not a.startswith("/"))
            seen.append((spec["kind"], spec["threads"], {k: pins.get(k) for k in V.CHILD_ENV}))
            Path(spec["answer"]).write_text(json.dumps({"ok": True}))

        def communicate(self, timeout=None):
            return "", ""

        def poll(self):
            return 0

    monkeypatch.setattr(subprocess, "Popen", _Proc)
    for kind in (V.PIECE, V.DRIVER):
        assert V.run_job_in_child({"kind": kind, "work": str(tmp_path / kind)}, 10.0) == {"ok": True}
    one = {"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}
    assert seen == [(V.PIECE, V.PIECE_THREADS, one), (V.DRIVER, V.WHOLE_THREADS, one)]
    assert (V.PIECE_THREADS, V.PIECE_JOBS) == (1, 4)


def test_the_pieces_at_once_never_hold_more_than_one_whole_part_solve_of_tets():
    budget = V.TetBudget(500)
    held, peak, lock = [0], [0], threading.Lock()

    def piece(tets):
        with budget.hold(tets):
            with lock:
                held[0] += tets
                peak[0] = max(peak[0], held[0])
            time.sleep(0.02)
            with lock:
                held[0] -= tets

    sizes = [100] * 4 + [400, 400] + [900]       # four small ones together; the large ones two at most; 900 alone
    threads = [threading.Thread(target=piece, args=(n,)) for n in sizes]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    assert not any(t.is_alive() for t in threads)
    assert peak[0] <= 900 and budget.used == 0
    # never two 400s together, and the 900 never beside anything
    big = V.TetBudget(500)
    with big.hold(400):
        ok = threading.Event()
        t = threading.Thread(target=lambda: (big.hold(400).__enter__(), ok.set()))
        t.start()
        assert not ok.wait(0.1)
    assert ok.wait(1.0)


def test_each_piece_says_how_large_it_is_expected_to_be():
    plate, simplified, feats = _package()
    runner = _Runner()
    V.verify_package(plate, simplified, feats, budget=0.001, margin=0.5, deadline=time.monotonic() + 120,
                     max_tets=10 ** 6, runner=runner, jobs=4)
    pieces = [s for s in runner.specs if s["kind"] == V.PIECE]
    assert pieces and all(int(s["est_tets"]) > 0 for s in pieces)


def _bad_piece(tmp_path, name: str) -> dict:
    """A piece whose BREP does not exist: the child fails it at once, which is all the pool needs to be watched."""
    lc = V.load_case((0, 0, 0, 100, 20, 10)).to_dict()
    return {"kind": V.PIECE, "brep": str(tmp_path / "missing.brep"), "h": 1.0, "lc": lc, "region": [0] * 6,
            "tol": 1e-6, "drive": str(tmp_path / "missing.npz"), "work": str(tmp_path / name)}


def test_a_pooled_child_answers_one_piece_after_another_in_the_same_process(tmp_path):
    pool = V.ChildPool()
    try:
        first = pool.run(_bad_piece(tmp_path, "a"), 60.0)
        (child,) = pool._idle
        second = pool.run(_bad_piece(tmp_path, "b"), 60.0)
        assert pool._idle == [child]                      # the same child, put back after each clean answer
    finally:
        pool.close()
    for answer in (first, second):
        assert answer["ok"] is False and "died" not in answer["why"] and "timed out" not in answer["why"]
    assert child.poll() is not None and not pool._idle    # closed: nothing left running


def test_a_pooled_child_that_died_idle_is_replaced_never_handed_a_piece(tmp_path):
    # killed while it waited (the OOM killer): the next piece gets a fresh child and a real answer
    import os
    import signal
    pool = V.ChildPool()
    try:
        pool.run(_bad_piece(tmp_path, "a"), 60.0)
        (child,) = pool._idle
        os.killpg(child.pid, signal.SIGKILL)
        child.wait()
        answer = pool.run(_bad_piece(tmp_path, "b"), 60.0)
        assert "the solver process died" not in answer["why"] and child not in pool._all
        assert pool._idle and pool._idle[0] is not child
    finally:
        pool.close()


def test_a_pooled_child_out_of_time_is_killed_and_never_reused(tmp_path):
    pool = V.ChildPool()
    try:
        answer = pool.run(_bad_piece(tmp_path, "a"), 0.0)
        assert answer == {"ok": False, "why": "timed out", "timed_out": True}
        assert not pool._idle and not pool._all
    finally:
        pool.close()


def _plate_with_hole():
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    plate = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(100, 40, 8)).Shape()
    hole = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(50, 20, -1), gp_Dir(0, 0, 1)), 3.0, 10.0).Shape()
    shape = BRepAlgoAPI_Cut(plate, hole).Shape()
    wall = [s for s, _ in V.face_sigs(shape) if s.kind == "cyl"]
    assert wall
    return shape, wall


def test_a_removal_kernel_call_runs_in_a_pooled_child_and_comes_back_as_a_shape(tmp_path):
    shape, wall = _plate_with_hole()
    pool = V.ChildPool()
    try:
        out, why, stopped = V.defeature_in_child(shape, wall, 1e-4, budget_s=120.0, runner=pool.run,
                                                 work=tmp_path / "c1")
        assert len(pool._idle) == 1                       # pooled, as a piece is: the start is paid once
        again, _, _ = V.defeature_in_child(shape, wall, 1e-4, budget_s=120.0, runner=pool.run, work=tmp_path / "c2")
    finally:
        pool.close()
    assert why == "" and stopped is False and out is not None and again is not None
    assert not [s for s, _ in V.face_sigs(out) if s.kind == "cyl"]       # the hole is gone
    assert V.volume(out) == pytest.approx(100 * 40 * 8, rel=1e-6)
    assert not list((tmp_path / "c1").glob("*.brep"))                         # the part's copies are not left behind


def test_a_removal_kernel_call_the_clock_stopped_says_so(tmp_path):
    shape, wall = _plate_with_hole()
    seen = []
    out, why, stopped = V.defeature_in_child(
        shape, wall, 1e-4, budget_s=7.5, work=tmp_path / "c",
        runner=lambda spec, budget_s: seen.append((spec["kind"], budget_s)) or {"ok": False, "why": "timed out",
                                                                                  "timed_out": True})
    assert (out, stopped) == (None, True) and V.out_of_time(why) and seen == [(V.DEFEATURE, 7.5)]


def test_a_removal_kernel_call_whose_faces_are_not_in_the_part_fails_with_why(tmp_path):
    shape, wall = _plate_with_hole()
    elsewhere = [V.FaceSig("cyl", wall[0].area, (999.0, 999.0, 999.0))]
    V.write_brep(shape, tmp_path / "p.brep")
    answer = V.defeature_job({"brep": str(tmp_path / "p.brep"), "out": str(tmp_path / "o.brep"), "tol": 1e-4,
                              "sigs": [s.to_dict() for s in elsewhere]})
    assert answer == {"ok": False, "why": "its faces were not found in the part"}
    assert not (tmp_path / "o.brep").exists()


def test_a_whole_part_solve_never_goes_to_a_pooled_child(tmp_path, monkeypatch):
    fresh: list = []
    monkeypatch.setattr(V, "run_job_in_child", lambda spec, budget_s: fresh.append(spec["kind"]) or {"ok": True})
    pool = V.ChildPool()
    try:
        assert pool.run({"kind": V.DRIVER, "work": str(tmp_path / "d")}, 10.0) == {"ok": True}
        assert fresh == [V.DRIVER] and not pool._all
    finally:
        pool.close()


def test_a_closed_pool_starts_no_child_of_any_kind(tmp_path, monkeypatch):
    # a piece or a whole-part solve reaching a closed pool (a path an abandoned attempt left): a fresh child would be
    # out of close()'s and kill_whole()'s reach, left to run out its budget beside the run's own meshing
    fresh: list = []
    monkeypatch.setattr(V, "run_job_in_child", lambda spec, budget_s: fresh.append(spec["kind"]) or {"ok": True})
    pool = V.ChildPool()
    pool.close()
    assert pool.run(_bad_piece(tmp_path, "a"), 60.0) == {"ok": False, "why": "the check was stopped"}
    assert pool.run({"kind": V.DRIVER, "work": str(tmp_path / "d")}, 10.0)["ok"] is False
    assert fresh == [] and not pool._all


def test_the_regions_stop_being_cut_once_told_and_the_rest_are_out_of_time(tmp_path):
    plate = _plate_with_holes()
    _, feats = _features(plate)
    assert len(feats) >= 2
    bb = V.bbox_of(plate)
    asked: list[int] = []

    def go_on():
        asked.append(1)
        return len(asked) == 1                      # the first feature only

    cuts, failed = V._cut_pieces(plate, feats, bb=bb, diag=1.0, h=2.0, max_tets=10 ** 6, tol=1e-4, root=tmp_path,
                                 go_on=go_on)
    assert [c[0].id for c in cuts] == [feats[0].id]
    assert set(failed) == {f.id for f in feats[1:]}
    assert all(e.why == "out of time before its region was cut" for e in failed.values())
    assert all(any(w in e.why for w in ("out of time", "timed out")) for e in failed.values())   # counted as the clock


def test_a_one_signed_package_measured_the_impossible_way_is_not_measured():
    def feats(*adds):
        return [V.FeatureToVerify(f"f{i}", "hole", 1.0, (0, 0, 0, 1, 1, 1), (), adds=a) for i, a in enumerate(adds)]
    pkg = {"ok": True, "change": +0.001076}            # nist_ctc_05's two holes: filled, W fell
    out = V._against_its_sign(pkg, feats(True, True), 0.001)
    assert out["ok"] is False and out["noise"] is True and "cannot make" in out["why"]
    assert out["change"] == pkg["change"]
    assert V._against_its_sign({"ok": True, "change": -0.0005}, feats(True, True), 0.001)["ok"] is True
    assert V._against_its_sign({"ok": True, "change": +0.00005}, feats(True), 0.001)["ok"] is True   # inside the tol
    assert V._against_its_sign({"ok": True, "change": -0.0011}, feats(False, False), 0.001)["noise"] is True
    assert V._against_its_sign({"ok": True, "change": +0.0011}, feats(True, False), 0.001)["ok"] is True  # mixed
    assert V._against_its_sign({"ok": True, "change": +0.0011}, feats(None), 0.001)["ok"] is True       # unknown


# A PACKAGE READ AGAINST ITS SIGN IS MEASURED AGAIN AT TWO OTHER MESH SIZES


class _NoisyRunner(_Runner):
    """The original answers 1e8 at every size; the fully simplified part (the driver's) answers the change
    `changes[scale]` at each multiple of the driver's mesh size - a filled hole lowering W reads the impossible way.
    Pieces answer as _Runner's do (their estimates, against 1e8, are tiny)."""

    def __init__(self, changes, *, solve_s=0.0):
        super().__init__()
        self.changes = changes
        self.solve_s = solve_s
        self.h0: float | None = None
        self.scales: list[tuple[str, float]] = []

    def __call__(self, spec, budget_s):
        out = super().__call__(spec, budget_s)
        if spec["kind"] != V.DRIVER:
            return out
        self.h0 = self.h0 or spec["h"]
        scale = round(spec["h"] / self.h0, 4)
        name = Path(spec.get("brep", "")).stem
        self.scales.append((name, scale))
        w = 1.0e8 if name == "package_original" else 1.0e8 * (1.0 - self.changes[scale])
        return {**out, "energy": w, "mesh_s": 0.0, "solve_s": self.solve_s}


def _noisy(runner, budget=0.001):
    plate = _plate_with_holes()
    simplified, feats = _features(plate)
    assert all(f.adds for f in feats)
    return feats, _bound_verify(plate, simplified, feats, runner, budget=budget)


@pytest.mark.usefixtures("whole_part_package")
def test_a_package_read_against_its_sign_is_decided_on_two_readings_at_other_sizes_that_agree():
    runner = _NoisyRunner({1.0: +0.001076, 1.02: -0.000070, 0.98: -0.000041})     # nist_ctc_05's three readings
    feats, pv = _noisy(runner)
    assert sorted(pv.accepted) == sorted(f.id for f in feats)
    assert pv.package["change"] == pytest.approx(-0.000070)                      # the larger of the two
    assert pv.package["first_change"] == pytest.approx(+0.001076)
    assert [r["scale"] for r in pv.package["remeasured"]] == [1.02, 0.98]
    assert "noise" not in pv.package and pv.estimated_change == pytest.approx(-0.000070)
    again = sorted(s for s in runner.scales if s[1] != 1.0)
    assert again == [("driver", 0.98), ("driver", 1.02), ("package_original", 0.98), ("package_original", 1.02)]


@pytest.mark.usefixtures("whole_part_package")
def test_readings_at_other_sizes_that_disagree_keep_the_package_not_measured():
    _, pv = _noisy(_NoisyRunner({1.0: +0.001076, 1.02: -0.000010, 0.98: -0.000900}))
    assert pv.accepted == () and pv.package["noise"] is True
    assert "disagree" in pv.package["why"] and len(pv.package["remeasured"]) == 2
    assert {v.reason for v in pv.verdicts} == {"package_not_verified"}


@pytest.mark.usefixtures("whole_part_package")
def test_a_reading_against_its_sign_again_ends_the_re_measurement():
    runner = _NoisyRunner({1.0: +0.001076, 1.02: +0.000500, 0.98: -0.000041})
    _, pv = _noisy(runner)
    assert pv.accepted == () and pv.package["noise"] is True and "against its sign again" in pv.package["why"]
    assert not any(s == 0.98 for _, s in runner.scales)                          # the finer pair never solved


@pytest.mark.usefixtures("whole_part_package")
def test_readings_that_agree_but_measure_over_the_budget_keep_nothing():
    _, pv = _noisy(_NoisyRunner({1.0: +0.001076, 1.02: -0.001100, 0.98: -0.001050}))
    assert pv.accepted == () and pv.package["ok"] is True and pv.package["change"] == pytest.approx(-0.0011)
    assert {v.reason for v in pv.verdicts} == {"package_over_budget"}


@pytest.mark.usefixtures("whole_part_package")
def test_no_re_measurement_starts_when_the_clock_cannot_hold_both_pairs():
    # the driver and the original took 60 s side by side: each pair ~66 s, 132 s for both, under 120 s left
    runner = _NoisyRunner({1.0: +0.001076, 1.02: -0.000070, 0.98: -0.000041}, solve_s=60.0)
    _, pv = _noisy(runner)
    assert all(s == 1.0 for _, s in runner.scales)
    assert pv.accepted == () and "out of time" in pv.package["why"] and pv.package["remeasured"] == []


@pytest.mark.usefixtures("whole_part_package")
def test_a_package_read_its_own_way_is_not_measured_again_even_over_the_budget():
    runner = _NoisyRunner({1.0: -0.001500, 1.02: -0.000070, 0.98: -0.000041})
    _, pv = _noisy(runner)
    assert all(s == 1.0 for _, s in runner.scales) and "remeasured" not in pv.package
    assert {v.reason for v in pv.verdicts} == {"package_over_budget"}


# THE LOAD CASE IS PLACED ON THE PART'S GEOMETRY, NOT ITS CURVES' CONTROL POINTS


def _bspline_disc():
    pytest.importorskip("OCP")
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire
    from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
    from OCP.Geom import Geom_Circle
    from OCP.GeomConvert import GeomConvert
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt, gp_Vec
    # a round flange whose edge is a B-spline, as DN15_Stamped_Flange's is: the quick box reaches its control points
    edge = BRepBuilderAPI_MakeEdge(GeomConvert.CurveToBSplineCurve_s(
        Geom_Circle(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 1, 0)), 47.5))).Edge()
    face = BRepBuilderAPI_MakeFace(BRepBuilderAPI_MakeWire(edge).Wire()).Face()
    return BRepPrimAPI_MakePrism(face, gp_Vec(0, 11.5, 0)).Shape()


def test_the_end_trim_is_placed_on_the_tight_box_so_a_round_flange_has_ends_to_load():
    disc = _bspline_disc()
    loose, tight = V.bbox_of(disc), V.tight_bbox_of(disc)
    assert loose[3] > 50.0 and tight[3] == pytest.approx(47.5, abs=1e-3)
    diag = math.dist(loose[:3], loose[3:])
    on_loose, on_tight = V.load_case(loose), V.load_case(tight)
    assert not V._has_end_faces(V.trim(disc, on_loose, diag), on_loose)       # the cuts miss the part
    assert V._has_end_faces(V.trim(disc, on_tight, diag), on_tight)


def test_a_part_with_no_faces_at_its_trimmed_ends_abstains_before_any_mesh():
    disc = _bspline_disc()
    runner = _Runner()
    pv = V.verify_package(disc, disc, [], budget=0.001, margin=0.5, deadline=time.monotonic() + 120,
                          max_tets=10 ** 6, runner=runner, load=V.load_case(V.bbox_of(disc)))
    assert runner.specs == [] and "no faces at its trimmed ends" in pv.abstained
    pv = V.verify_package(disc, disc, [], budget=0.001, margin=0.5, deadline=time.monotonic() + 120,
                          max_tets=10 ** 6, runner=_Runner())
    assert not pv.abstained or "trimmed ends" not in pv.abstained                # placed on the tight box


def test_a_driver_with_no_trimmed_end_faces_is_not_retried_in_other_mesher_modes():
    assert not V._retry_mesh({"ok": False, "why": "no trimmed end faces to load"})
    assert V._retry_mesh({"ok": False, "why": "worker died"})


# THE MESH'S SIZE INCLUDES WHAT CURVATURE REFINES


def test_a_flat_part_is_estimated_by_its_volume_and_a_curved_one_by_its_curvature_too():
    pytest.importorskip("OCP")
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    box = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(200, 60, 10)).Shape()
    h = 5.0
    assert V.refined_triangles(box, h) == 0.0
    assert V.mesh_tets(box, h) == int(V.TETS_PER_VOLUME_TET * V.estimated_tets(V.volume(box), h))
    plate = _plate_with_holes()                    # two 4 mm holes: 12 a turn is 2.1 mm, under h
    extra = V.refined_triangles(plate, h)
    hole_wall = 2 * (2 * np.pi * 4.0 * 10.0)
    size = 2 * np.pi * 4.0 / V.CURVATURE_ELEMENTS
    assert extra == pytest.approx(hole_wall / (np.sqrt(3) / 4) * (1 / size ** 2 - 1 / h ** 2), rel=1e-6)
    assert V.mesh_tets(plate, h) > V.TETS_PER_VOLUME_TET * V.estimated_tets(V.volume(plate), h) + 1000
    assert V.refined_triangles(plate, 1.0) == 0.0  # holes coarser than h are not refined


def test_a_part_whose_curvature_would_make_too_large_a_mesh_abstains_before_meshing():
    pytest.importorskip("OCP")
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    plate = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(200, 60, 10)).Shape()
    for x in range(40, 170, 10):                   # thirteen 1 mm holes: 0.52 mm a side on their walls
        hole = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(float(x), 30, -1), gp_Dir(0, 0, 1)), 1.0, 12.0).Shape()
        plate = BRepAlgoAPI_Cut(plate, hole).Shape()
    lc = V.load_case(V.tight_bbox_of(plate))
    bb = V.bbox_of(plate)
    diag = math.dist(bb[:3], bb[3:])
    t = V.trim(plate, lc, diag)
    h = V.mesh_size(diag, V.wall_thickness(t, diag))
    by_volume, by_mesh = V.estimated_tets(V.volume(t), h), V.mesh_tets(t, h)
    limit = int(by_mesh / V.MESH_TETS_LIMIT_FACTOR) - 1      # the volume fits, the curvature-refined mesh does not
    assert by_volume <= limit
    runner = _Runner()
    pv = V.verify_package(plate, plate, [], budget=0.001, margin=0.5, deadline=time.monotonic() + 120,
                          max_tets=limit, runner=runner)
    assert runner.specs == [] and "finer on its curved faces" in pv.abstained
    assert pv.driver["mesh_tets"] == by_mesh
    # the holes filled, the simplified part is a box that fits: the original, which every kept removal solves, does not
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    box = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(200, 60, 10)).Shape()
    pv = V.verify_package(plate, box, [], budget=0.001, margin=0.5, deadline=time.monotonic() + 120,
                          max_tets=limit, runner=runner, load=lc)
    assert runner.specs == [] and pv.driver["mesh_tets"] <= limit < pv.driver["original_mesh_tets"]
    assert "finer on its curved faces" in pv.abstained


# THE PACKAGE, LOCALLY: overlapping features measured together in one piece


def _plate_with_holes_at(*xs):
    pytest.importorskip("OCP")
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    plate = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(200, 60, 10)).Shape()
    for x in xs:
        hole = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(float(x), 30, -1), gp_Dir(0, 0, 1)), 4.0, 12.0).Shape()
        plate = BRepAlgoAPI_Cut(plate, hole).Shape()
    return plate


def _unlabelled(plate):
    """Every recognised feature, its direction unknown (no bound is tried), and the part with all of them removed."""
    from meshpipeline.cad.simplify.recognise import recognise
    cands, _ = recognise(plate)
    index = V.face_sigs(plate)
    feats = [V.FeatureToVerify(c.id, c.kind.value, c.radius, c.bbox, tuple(index[i - 1][0] for i in c.faces))
             for c in cands]
    simplified, why = V.defeature(plate, [index[i - 1][1] for c in cands for i in c.faces])
    assert simplified is not None, why
    return simplified, feats


def test_features_are_clustered_by_overlapping_regions_transitively():
    def f(i):
        return V.FeatureToVerify(f"f{i}", "hole", 1.0, (0, 0, 0, 1, 1, 1), ())
    regions = {"f0": (0, 0, 0, 2, 2, 2), "f1": (1, 1, 1, 3, 3, 3), "f2": (2.5, 2.5, 2.5, 4, 4, 4),
               "f3": (10, 10, 10, 11, 11, 11)}
    groups = V._clusters([f(i) for i in range(4)], regions)
    assert [[x.id for x in g] for g in groups] == [["f0", "f1", "f2"], ["f3"]]
    joint = V._cluster_feature(0, [V.FeatureToVerify("a", "hole", 2.0, (0, 0, 0, 1, 1, 1), (), adds=True),
                                   V.FeatureToVerify("b", "hole", 3.0, (5, -1, 0, 6, 1, 2), (), adds=True)])
    assert joint.bbox == (0, -1, 0, 6, 1, 2) and joint.radius == 3.0 and joint.adds is True


def test_overlapping_features_are_measured_together_in_one_piece_beside_the_whole_part():
    plate = _plate_with_holes_at(95.0, 105.0)
    simplified, feats = _unlabelled(plate)
    runner = _Runner()
    pv = V.verify_package(plate, simplified, feats, budget=0.002, margin=0.5, deadline=time.monotonic() + 120,
                          max_tets=10 ** 6, runner=runner, jobs=1)
    assert sorted(pv.accepted) == sorted(f.id for f in feats)
    assert pv.package["method"] == "clusters+whole" and len(pv.package["clusters"]) == 1
    cluster = pv.package["clusters"][0]
    assert sorted(cluster["members"]) == sorted(f.id for f in feats)
    both = -(2 * np.pi * 16 * 10) / 1.0e6                       # the cluster's piece holds both holes filled
    assert cluster["estimate"] == pytest.approx(both, rel=1e-3)
    # the whole part (this runner: no change) and the clusters' (both / CLUSTER_READS): the larger is the package's
    assert pv.package["whole"]["change"] == pytest.approx(0.0)
    assert pv.package["change"] == pytest.approx(both / V.CLUSTER_READS, rel=1e-3)
    assert pv.estimated_change == pytest.approx(pv.package["change"])
    assert sum("/clusters/" in s["work"] and s["kind"] != V.CUT for s in runner.specs) == 2   # its two pieces
    assert sum("/clusters/" in s["work"] and s["kind"] == V.CUT for s in runner.specs) == 1   # cut once, in a child


def test_lone_features_are_summed_without_a_cluster_piece():
    plate = _plate_with_holes_at(40.0, 160.0)
    simplified, feats = _unlabelled(plate)
    runner = _Runner()
    pv = V.verify_package(plate, simplified, feats, budget=0.002, margin=0.5, deadline=time.monotonic() + 120,
                          max_tets=10 ** 6, runner=runner, jobs=1)
    assert pv.package["method"] == "clusters+whole" and pv.package["clusters"] == [] and pv.package["alone"] == 2
    assert pv.package["local_sum"] == pytest.approx(sum(e.estimate for e in pv.estimates))
    assert not any("/clusters/" in s["work"] for s in runner.specs)


def test_a_whole_part_reading_inside_the_budget_is_kept_only_when_the_clusters_agree(monkeypatch):
    monkeypatch.setattr(V, "LEDGER_FILL", 1.0)        # both holes must enter the ledger for the clusters to refuse them
    plate = _plate_with_holes_at(95.0, 105.0)
    simplified, feats = _unlabelled(plate)
    # the two holes each read 0.05%, under the 0.1% screen at a 0.2% budget; together 0.11% after CLUSTER_READS:
    # over a budget of 0.105% that each, and their sum, are inside
    pv = V.verify_package(plate, simplified, feats, budget=0.00105, margin=1.0, deadline=time.monotonic() + 120,
                          max_tets=10 ** 6, runner=_Runner(), jobs=1)
    assert pv.package["whole"]["change"] == pytest.approx(0.0) and abs(pv.package["change"]) > 0.00105
    assert pv.accepted == () and {v.reason for v in pv.verdicts} == {"package_over_budget"}


def test_a_whole_part_reading_over_the_budget_refuses_whatever_the_clusters_read():
    runner = _NoisyRunner({1.0: -0.0015})
    plate = _plate_with_holes()
    simplified, feats = _features(plate)
    pv = _bound_verify(plate, simplified, feats, runner, budget=0.001)
    assert pv.accepted == () and "clusters" not in pv.package and pv.package["change"] == pytest.approx(-0.0015)
    assert {v.reason for v in pv.verdicts} == {"package_over_budget"}
    # every feature kept and the original already solved: the whole part's reading was free, so it came first and
    # the clusters were never cut
    assert not any("/clusters/" in s.get("work", "") for s in runner.specs)


def test_the_clusters_solve_beside_the_whole_part_package_on_half_its_threads():
    plate = _plate_with_holes_at(95.0, 105.0)
    simplified, feats = _unlabelled(plate)

    class Meeting(_Runner):
        def __init__(self):
            super().__init__()
            self.cluster_started = threading.Event()
            self.met: bool | None = None

        def __call__(self, spec, budget_s):
            if "/clusters/" in str(spec.get("work", "")):
                self.cluster_started.set()
            elif spec["kind"] == V.DRIVER and Path(spec.get("brep", "")).stem == "package_original":
                self.met = self.cluster_started.wait(timeout=10)
            return super().__call__(spec, budget_s)
    runner = Meeting()
    pv = V.verify_package(plate, simplified, feats, budget=0.002, margin=0.5, deadline=time.monotonic() + 120,
                          max_tets=10 ** 6, runner=runner, jobs=2)
    assert runner.met is True and pv.package["method"] == "clusters+whole"
    whole = [s for s in runner.specs if s["kind"] == V.DRIVER and Path(s["brep"]).stem == "package_original"]
    assert [s.get("threads") for s in whole] == [V.WHOLE_THREADS // 2]


def _noisy_pair(monkeypatch, changes):
    """Two holes whose regions meet, their cluster unmeasurable, the whole part read against its sign."""
    plate = _plate_with_holes_at(95.0, 105.0)
    simplified, feats = _features(plate)
    real = V._cluster_feature
    monkeypatch.setattr(V, "_cluster_feature",
                        lambda n, members: dataclasses.replace(real(n, members), radius=1000.0))
    runner = _NoisyRunner(changes)
    return feats, runner, _bound_verify(plate, simplified, feats, runner, budget=0.001)


def test_a_reading_against_its_sign_with_an_unmeasurable_cluster_is_measured_again_first(monkeypatch):
    # the re-measure at two other sizes decides first, as it did before clusters could hold members back: it agrees,
    # so both holes are kept on it
    feats, runner, pv = _noisy_pair(monkeypatch, {1.0: +0.001076, 1.02: -0.000070, 0.98: -0.000041})
    assert sorted(pv.accepted) == sorted(f.id for f in feats)
    assert [r["scale"] for r in pv.package["remeasured"]] == [1.02, 0.98] and "dropped" not in pv.package


def test_a_re_measure_that_leaves_no_reading_falls_to_the_clusters_that_could_be_measured(monkeypatch):
    # the two other sizes disagree: no whole-part reading, so the clusters decide alone - one hole of the pair kept
    feats, runner, pv = _noisy_pair(monkeypatch, {1.0: +0.001076, 1.02: -0.000010, 0.98: -0.000900})
    assert len(pv.accepted) == 1 and pv.package["method"] == "clusters"
    assert pv.package["whole"]["noise"] is True and len(pv.package["dropped"]) == 1


def test_a_whole_part_reading_against_its_sign_is_replaced_by_the_clusters():
    runner = _NoisyRunner({1.0: +0.001076})                    # nist_ctc_05's two holes, read the impossible way
    plate = _plate_with_holes()
    simplified, feats = _features(plate)
    pv = _bound_verify(plate, simplified, feats, runner, budget=0.001)
    assert sorted(pv.accepted) == sorted(f.id for f in feats)
    assert pv.package["method"] == "clusters" and pv.package["whole"]["noise"] is True
    assert abs(pv.package["change"]) < 0.0001 and not any(s == 1.02 for _, s in runner.scales)   # not re-measured


class _OriginalTooLarge(_Runner):
    """The whole part's original meshes larger than the check solves (run_job's own refusal)."""
    def __call__(self, spec, budget_s):
        if spec["kind"] == V.DRIVER and Path(spec.get("brep", "")).stem == "package_original":
            self.specs.append(spec)
            return {"ok": False, "why": f"627000 {V.TOO_MANY_TETS}"}
        return super().__call__(spec, budget_s)


def test_a_whole_part_too_large_to_solve_is_unread_and_the_clusters_decide_alone(monkeypatch):
    # abc_00015612_004: every feature measured, then the original meshed at 627k tets where its estimate read 410k
    plate = _plate_with_holes_at(95.0, 105.0)
    simplified, feats = _unlabelled(plate)
    pv = V.verify_package(plate, simplified, feats, budget=0.002, margin=0.5, deadline=time.monotonic() + 120,
                          max_tets=10 ** 6, runner=_OriginalTooLarge(), jobs=1)
    assert sorted(pv.accepted) == sorted(f.id for f in feats)
    assert pv.package["method"] == "clusters" and pv.package["whole"]["unread"] is True
    both = -(2 * np.pi * 16 * 10) / 1.0e6
    assert pv.package["change"] == pytest.approx(both / V.CLUSTER_READS, rel=1e-3)
    # ...and over the budget by the clusters, it keeps nothing (both holes in the ledger, as the clusters' test has
    # them); a whole part refused for another reason is not unread
    monkeypatch.setattr(V, "LEDGER_FILL", 1.0)
    over = V.verify_package(plate, simplified, feats, budget=0.00105, margin=1.0, deadline=time.monotonic() + 120,
                            max_tets=10 ** 6, runner=_OriginalTooLarge(), jobs=1)
    assert over.accepted == ()
    assert V._unread_whole({"ok": False, "why": "the original did not solve: timed out"}).get("unread") is None


def test_a_whole_part_too_large_to_solve_with_no_cluster_reading_keeps_one_of_the_pair_alone(monkeypatch):
    # the two holes' regions meet and their cluster cannot be measured: one of them alone is its own piece's reading,
    # the other is held back
    plate = _plate_with_holes_at(95.0, 105.0)
    simplified, feats = _unlabelled(plate)
    real = V._cluster_feature
    monkeypatch.setattr(V, "_cluster_feature",
                        lambda n, members: dataclasses.replace(real(n, members), radius=1000.0))
    pv = V.verify_package(plate, simplified, feats, budget=0.002, margin=0.5, deadline=time.monotonic() + 120,
                          max_tets=10 ** 6, runner=_OriginalTooLarge(), jobs=1)
    assert len(pv.accepted) == 1
    held = [v for v in pv.verdicts if not v.accepted]
    assert len(held) == 1 and held[0].reason == "package_not_verified"
    assert pv.package["method"] == "clusters" and V.TOO_MANY_TETS in pv.package["whole"]["why"]
    assert list(pv.package["dropped"]) == [held[0].id]


class _BoundOriginalTooLarge(_VolumeRunner):
    """The bound's runner, its driver taking `solve_s`, and the original meshing larger than the check solves."""

    def __init__(self, solve_s: float):
        super().__init__()
        self.solve_s = solve_s

    def __call__(self, spec, budget_s):
        if spec["kind"] == V.DRIVER and Path(spec.get("brep", "")).stem == "package_original":
            self.specs.append(dict(spec))
            return {"ok": False, "why": f"627000 {V.TOO_MANY_TETS}", "elements": 627000, "mesh_s": 1.0}
        out = super().__call__(spec, budget_s)
        if spec["kind"] == V.PIECE:
            time.sleep(0.05)                          # a piece takes time the clusters' reserve is sized on
        return {**out, "mesh_s": 0.0, "solve_s": self.solve_s} if spec["kind"] == V.DRIVER else out


@pytest.mark.parametrize(("xs", "overlap"), [((40.0, 160.0), False), ((95.0, 105.0), True)])
def test_an_original_the_bound_meshed_too_large_reserves_only_the_clusters_and_is_not_meshed_again(xs, overlap):
    # nist_ftc_06_e2 live: the bound's original meshed 567k tets, and no piece started under the 2.5 driver solves
    # kept for two whole-part solves that could not be made
    plate = _plate_with_holes_at(*xs)
    simplified, feats = _features(plate)
    assert all(f.adds for f in feats) and len(feats) == 2
    runner = _BoundOriginalTooLarge(solve_s=60.0)     # 2.5 driver solves (150 s) would leave the pieces nothing
    pv = _bound_verify(plate, simplified, feats, runner, budget=0.02)
    # the clusters' own time when the two regions overlap - their pieces' and cuts', far under a driver solve - else none
    assert (0.0 < pv.driver["reserve_s"] < 10.0) if overlap else pv.driver["reserve_s"] == 0.0
    whole = [Path(s["brep"]).stem for s in runner.specs if s["kind"] == V.DRIVER]
    assert sorted(whole) == ["driver", "package_original"]      # meshed once, beside the driver; no package solve
    assert [s["kind"] for s in runner.specs].count(V.PIECE) >= 2 * len(feats)
    assert sorted(pv.accepted) == sorted(f.id for f in feats)
    assert pv.package["method"] == "clusters" and pv.package["whole"]["unread"] is True
    assert V.TOO_MANY_TETS in pv.package["whole"]["why"]


def test_the_clusters_reserve_is_only_for_features_that_have_passed():
    # abc_00012380_006 live: 22 features whose regions meet, a cluster reserve for all of them, and no piece started.
    # Here the two holes overlap but neither passes the screen: nothing is kept back, and every piece is solved
    plate = _plate_with_holes_at(95.0, 105.0)
    simplified, feats = _features(plate)
    runner = _BoundOriginalTooLarge(solve_s=60.0)
    pv = _bound_verify(plate, simplified, feats, runner, budget=0.0001)
    assert pv.driver["reserve_s"] == 0.0
    assert [s["kind"] for s in runner.specs].count(V.PIECE) == 2 * len(feats)
    assert {v.reason for v in pv.verdicts} == {"over_screen"} and pv.accepted == ()


def test_a_cluster_that_cannot_be_measured_holds_back_only_its_members_where_the_clusters_decide_alone(monkeypatch):
    # nist_ftc_06_e2 live (12 Dec): every piece measured and 5 holes accepted, the whole part too large to solve, and
    # one cluster's pieces not measured - which kept none of the 5
    plate = _plate_with_holes_at(30.0, 95.0, 105.0)
    simplified, feats = _unlabelled(plate)
    assert len(feats) == 3
    real = V._cluster_feature
    monkeypatch.setattr(V, "_cluster_feature",
                        lambda n, members: dataclasses.replace(real(n, members), radius=1000.0))
    pv = V.verify_package(plate, simplified, feats, budget=0.003, margin=0.5, deadline=time.monotonic() + 120,
                          max_tets=10 ** 6, runner=_OriginalTooLarge(), jobs=1)
    # the lone hole, and one of the pair alone (its region meets the other's only); the other is held back
    lone = min(feats, key=lambda f: f.bbox[0])
    assert lone.id in pv.accepted and len(pv.accepted) == 2
    held = [v for v in pv.verdicts if not v.accepted]
    assert len(held) == 1 and held[0].reason == "package_not_verified"
    assert "removed with the features beside it" in held[0].detail
    assert pv.package["method"] == "clusters" and pv.package["whole"]["unread"] is True
    assert list(pv.package["dropped"]) == [held[0].id]
    kept = [e.estimate for e in pv.estimates if e.id in pv.accepted]
    assert pv.estimated_change == pytest.approx(sum(kept) / V.CLUSTER_READS)
    assert pv.spent == pytest.approx(sum(abs(k) for k in kept))


def test_a_cluster_that_cannot_be_cut_leaves_the_package_to_the_whole_part_solve(monkeypatch):
    plate = _plate_with_holes_at(95.0, 105.0)
    simplified, feats = _unlabelled(plate)
    real = V._cluster_feature
    # a cluster whose region would hold the whole part
    monkeypatch.setattr(V, "_cluster_feature",
                        lambda n, members: dataclasses.replace(real(n, members), radius=1000.0))
    runner = _Runner()
    pv = V.verify_package(plate, simplified, feats, budget=0.002, margin=0.5, deadline=time.monotonic() + 120,
                          max_tets=10 ** 6, runner=runner, jobs=1)
    assert pv.package.get("method") != "clusters" and pv.package["reused_driver"] is True
    assert "package_original" in [Path(s["brep"]).stem for s in runner.specs if s["kind"] == V.DRIVER]


def test_a_cluster_the_clock_stops_keeps_nothing():
    plate = _plate_with_holes_at(95.0, 105.0)
    simplified, feats = _unlabelled(plate)

    class Late(_Runner):
        def __call__(self, spec, budget_s):
            if "/clusters/" in str(spec.get("work", "")):
                return {"ok": False, "why": "timed out", "timed_out": True}
            return super().__call__(spec, budget_s)
    pv = V.verify_package(plate, simplified, feats, budget=0.002, margin=0.5, deadline=time.monotonic() + 120,
                          max_tets=10 ** 6, runner=Late(), jobs=1)
    assert pv.accepted == () and pv.package["method"] == "clusters" and not pv.package["ok"]
    assert {v.reason for v in pv.verdicts} == {"package_not_verified"}


def test_a_piece_holds_the_memory_of_its_curvature_refined_mesh(tmp_path):
    plate = _plate_with_holes()
    _, feats = _features(plate)
    bb = V.bbox_of(plate)
    h = 20.0                                       # pieces at 10 mm: the 4 mm holes' walls mesh at 2.1 mm
    cuts, failed = V._cut_pieces(plate, feats, bb=bb, diag=math.dist(bb[:3], bb[3:]), h=h, max_tets=10 ** 6,
                                 tol=1e-4, root=tmp_path)
    assert not failed and cuts
    from OCP.BRep import BRep_Builder
    from OCP.BRepTools import BRepTools
    from OCP.TopoDS import TopoDS_Shape
    for _, _, wd, est in cuts:
        piece = TopoDS_Shape()
        BRepTools.Read_s(piece, str(wd / "orig.brep"), BRep_Builder())
        by_volume = V.estimated_tets(V.volume(piece), h / V.REFINE)
        assert est == max(by_volume, V.mesh_tets(piece, h / V.REFINE)) > by_volume     # the holes' walls count


def test_a_piece_read_the_impossible_way_leaves_its_feature_not_verified():
    est = V.FeatureEstimate("blend4", True, estimate=+0.00099)     # KFL08's fillet: filled, its piece read W lower
    out = V._piece_against_its_sign(est, True, 0.001)
    assert out.ok is False and "cannot make" in out.why and out.estimate == est.estimate
    assert V._piece_against_its_sign(est, None, 0.001) is est                          # direction unknown
    assert V._piece_against_its_sign(V.FeatureEstimate("h", True, estimate=+0.00005), True, 0.001).ok  # inside tol
    assert V._piece_against_its_sign(V.FeatureEstimate("f", True, estimate=-0.0005), False, 0.001).ok is False
    assert V._piece_against_its_sign(V.FeatureEstimate("h", True, estimate=-0.0005), True, 0.001).ok


def test_a_feature_whose_piece_reads_the_impossible_way_is_never_accepted():
    plate = _plate_with_holes()
    simplified, feats = _features(plate)                 # holes: filling them can only raise W

    class Backwards(_VolumeRunner):
        def __call__(self, spec, budget_s):
            out = super().__call__(spec, budget_s)
            if spec["kind"] == V.PIECE and Path(spec.get("brep", "")).stem == "simp":
                out = {**out, "energy": out["energy"] - 2 * 502.65}   # the filled piece reads LESS than the original
            return out
    # a bound over the budget sends the holes to their pieces
    pv = _bound_verify(plate, simplified, feats, Backwards(), budget=0.00001, margin=1.0)
    assert pv.accepted == ()
    assert all(not e.ok and "cannot make" in e.why for e in pv.estimates)


@pytest.mark.parametrize("answer", [
    {"ok": False, "why": "the solve ran past its time", "timed_out": True},
    {"ok": False, "why": "the solve ran past its time"},
    {"ok": False, "why": "timed out"},
    {"ok": False, "why": "out of time before its region was cut"},
    "Face_3: the solve ran past its time",
])
def test_every_clock_word_is_read_as_out_of_time(answer):
    assert V.out_of_time(answer)


@pytest.mark.parametrize("answer", [{"ok": True}, {"ok": False, "why": "the mesh has 9 tets is more than 5"}, "", None])
def test_a_real_failure_is_not_read_as_out_of_time(answer):
    assert not V.out_of_time(answer)


def test_both_solvers_say_their_timeout_in_the_clock_s_words():
    import inspect

    from meshpipeline.cad.simplify import fe_solve
    for src in (inspect.getsource(V.solve_ccx), inspect.getsource(fe_solve.solve_meshed)):
        at = src.index("ran past its time")
        assert '"timed_out": True' in src[at:at + 80]


def test_the_check_trims_copies_never_the_parts_it_was_handed(monkeypatch):
    # a Boolean may widen its arguments' tolerances: the caller writes `simplified` as the delivered STEP and rebuilds
    # and T0-checks on `original`, so the trim (and, under a marked load, the removals on the trim) is made on copies
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    original = BRepPrimAPI_MakeBox(10.0, 2.0, 1.0).Shape()
    simplified = BRepPrimAPI_MakeBox(10.0, 2.0, 1.0).Shape()
    handed: list = []

    class _Stop(Exception):
        pass

    def trim(shape, lc, diag):
        handed.append(shape)
        if len(handed) == 2:
            raise _Stop
        return shape
    monkeypatch.setattr(V, "trim", trim)
    with pytest.raises(_Stop):
        V.verify_package(original, simplified, [], budget=0.001, margin=0.5, deadline=time.monotonic() + 60,
                         max_tets=10_000, runner=lambda spec, budget_s: V.trim_job(spec) if spec["kind"] == V.TRIM
                         else {})
    assert len(handed) == 2                         # each trimmed in its child, from a copy written for it
    assert not handed[0].IsSame(original) and not handed[1].IsSame(simplified)
    assert V.volume(handed[0]) == pytest.approx(V.volume(original))


def _bound_reads(monkeypatch, **sides):
    """_bound_package as measured, with the sides given put in its place (a reading the meshes made, not the part)."""
    real = V._bound_package

    def fake(*a, **k):
        out = real(*a, **k)
        out = {**out, **sides}
        out["bound"] = max(abs(c) for c in (out.get("adds"), out.get("removes")) if c is not None)
        return out
    monkeypatch.setattr(V, "_bound_package", fake)


@pytest.mark.usefixtures("whole_part_package")
def test_a_bound_read_the_impossible_way_is_no_bound(monkeypatch):
    # two filled holes can only lower the compliance: a package reading +0.05% is the two whole-part meshes
    # disagreeing, and accepting every feature on it would take a package that may cost more than the budget
    plate = _plate_with_holes()
    simplified, feats = _features(plate)
    _bound_reads(monkeypatch, adds=0.0005, change=0.0005)
    runner = _VolumeRunner()
    pv = _bound_verify(plate, simplified, feats, runner, budget=0.001)
    assert pv.driver["bound"]["noise"] == ["adds"]
    assert pv.package.get("method") != "bound"
    assert [s["kind"] for s in runner.specs].count(V.PIECE) > 0              # the pieces decide


def test_a_group_read_the_impossible_way_is_not_kept_on_it(monkeypatch):
    # the fillets cut away can only raise the compliance: their group reading -0.10% is no measurement of them
    part = _ribbed_plate()
    simplified, feats = _features(part)
    _bound_reads(monkeypatch, removes=-0.001)
    pv = _bound_verify(part, simplified, feats, _VolumeRunner(), budget=0.003)
    assert pv.driver["bound"]["noise"] == ["removes"]
    assert pv.package.get("method") != "bound_group"
    assert not any("its group" in (v.detail or "") for v in pv.verdicts)


def test_a_bounded_group_s_change_is_not_read_up_as_a_local_estimate(monkeypatch):
    # the fillets' group was measured whole by the bound (+0.16%); only the pieces' local estimates read low
    # (CLUSTER_READS), so only they are divided
    monkeypatch.setattr(V, "LEDGER_FILL", 1.0)
    part = _ribbed_plate()
    simplified, feats = _features(part)
    _bound_reads(monkeypatch, adds=-0.0070, removes=0.0016)
    pv = _bound_verify(part, simplified, feats, _VolumeRunner(), budget=0.006, margin=1.0)
    assert pv.package["method"] == "clusters+whole" and pv.package["group_change"] == pytest.approx(0.0016)
    g, local = pv.package["group_change"], pv.package["local_sum"]
    assert pv.package["change"] == pytest.approx(g + (local - g) / V.CLUSTER_READS)


def test_no_whole_part_geometry_is_started_past_the_clock(tmp_path):
    # the bound's group Booleans are uninterruptible kernel calls on the whole part: none is started once the
    # check's clock is spent (the original's answer given, so only the groups remain)
    part = _ribbed_plate()
    simplified, feats = _features(part)
    out = V._bound_package(part, simplified, feats, w_all=1.0, runner=_VolumeRunner(), root=tmp_path, h=5.0, mode=0,
                           lc=None, max_tets=10 ** 6, tol=1e-6, left=lambda: 0.0,
                           original=({"ok": True, "energy": 1.0}, 0))
    assert out["ok"] is False and V.out_of_time(out["why"])
    assert not list(tmp_path.glob("bound_*.brep"))


def test_a_work_directory_solved_in_again_never_hands_back_the_first_answer(tmp_path):
    # the bound's package and the accepted subset are both solved in package{m}: a child that dies before writing
    # must be read as dead, never as the first solve's answer
    work = tmp_path / "package0"
    work.mkdir()
    (work / "answer.json").write_text('{"ok": true, "energy": 1.0}')
    (work / "field.npz").write_bytes(b"old")
    spec_path, answer = V._write_spec({"kind": V.DRIVER, "work": str(work), "field": str(work / "field.npz")}, 10.0)
    assert not answer.exists() and not (work / "field.npz").exists()
    assert V._read_answer(answer, "Killed", -9)["ok"] is False


def test_a_solver_child_dies_with_its_parent(tmp_path):
    # a worker killed (OOM, a task's hard timeout) leaves no child meshing in its own session: the child sees it is
    # orphaned and kills its own process group
    import subprocess
    import sys
    pid_file = tmp_path / "child.pid"
    child = ("import os, time; from meshpipeline.cad.simplify import verify as V; V.PARENT_POLL_S = 0.1; "
             f"V._die_with_parent(); open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(60)")
    parent = ("import subprocess, sys, time; "
              f"subprocess.Popen([sys.executable, '-c', {child!r}], start_new_session=True); time.sleep(60)")
    p = subprocess.Popen([sys.executable, "-c", parent])
    try:
        deadline = time.monotonic() + 60
        while not pid_file.exists() or not pid_file.read_text():
            assert time.monotonic() < deadline, "the child never started"
            time.sleep(0.1)
        pid = int(pid_file.read_text())
        p.kill()
        p.wait()
        deadline = time.monotonic() + 10
        while Path(f"/proc/{pid}").exists() and "Z" not in Path(f"/proc/{pid}/stat").read_text().split()[2]:
            assert time.monotonic() < deadline, "the orphaned child is still running"
            time.sleep(0.1)
    finally:
        if p.poll() is None:
            p.kill()


class _DriverFailsPool(V.ChildPool):
    """A pool whose driver fails at once in every mode while the original's solve beside it would run on: the solve
    ends only when the pool kills it."""

    def __init__(self):
        super().__init__()
        self.killed = threading.Event()

    def run(self, spec, budget_s):
        if spec["kind"] == V.TRIM:
            return V.trim_job(spec)
        if Path(spec.get("brep", "")).stem == "package_original":
            self.killed.wait(timeout=30)
            return {"ok": False, "why": "the solver process died: killed"}
        return {"ok": False, "why": "the mesher failed"}

    def kill_whole(self):
        self.killed.set()


def test_a_failed_driver_stops_the_original_s_solve_beside_it():
    # the original's answer is no longer wanted: waiting for it would hold the abstain - and the run's meshing - for
    # the rest of the check's clock
    plate = _plate_with_holes()
    simplified, feats = _features(plate)
    pool = _DriverFailsPool()
    t0 = time.monotonic()
    pv = V.verify_package(plate, simplified, feats, budget=0.02, margin=0.5, deadline=time.monotonic() + 120,
                          max_tets=10 ** 6, runner=pool.run, jobs=1)
    assert pool.killed.is_set() and time.monotonic() - t0 < 20
    assert pv.accepted == () and "the driver solve failed" in pv.abstained


def test_the_pool_kills_its_whole_part_children_on_demand():
    import subprocess
    pool = V.ChildPool()
    proc = subprocess.Popen(["sleep", "30"], start_new_session=True)
    with pool._lock:
        pool._whole.add(proc)
    pool.kill_whole()
    assert proc.wait(timeout=5) != 0
    pool.close()


def test_a_whole_part_solve_run_by_the_pool_can_be_killed(tmp_path, monkeypatch):
    # the real path: ChildPool.run -> run_job_in_child tells the pool its child, and kill_whole ends it at once
    monkeypatch.setattr(V, "_child_cmd", lambda *a: ["sleep", "60"])
    pool = V.ChildPool()
    out: dict = {}
    t = threading.Thread(target=lambda: out.update(pool.run({"kind": V.DRIVER, "work": str(tmp_path / "d")}, 60.0)))
    t0 = time.monotonic()
    t.start()
    while not pool._whole:
        assert time.monotonic() - t0 < 10, "the pool was never told its child"
        time.sleep(0.05)
    pool.kill_whole()
    t.join(timeout=10)
    assert not t.is_alive() and out["ok"] is False and time.monotonic() - t0 < 15
    assert not pool._whole                                   # forgotten once it answered
    pool.close()


def test_a_whole_part_solve_starting_as_the_pool_kills_is_killed_too(tmp_path, monkeypatch):
    # the original's solve was between Popen and telling the pool when the driver failed: killed as it registers, and
    # none starts after - never left to run out its budget while the attempt waits on it
    pool = V.ChildPool()
    real_popen = V.subprocess.Popen

    def popen_then_kill(*a, **k):
        proc = real_popen(["sleep", "60"], **{x: y for x, y in k.items() if x != "text"}, text=True)
        pool.kill_whole()                                     # lands after Popen, before the pool is told
        return proc
    monkeypatch.setattr(V.subprocess, "Popen", popen_then_kill)
    t0 = time.monotonic()
    out = pool.run({"kind": V.DRIVER, "work": str(tmp_path / "d")}, 60.0)
    assert out["ok"] is False and time.monotonic() - t0 < 15
    monkeypatch.setattr(V.subprocess, "Popen", real_popen)
    after = pool.run({"kind": V.DRIVER, "work": str(tmp_path / "e")}, 60.0)
    assert after == {"ok": False, "why": "the whole-part solve was no longer wanted"}
    pool.close()


# THE REGION CUTS IN CHILDREN (CUT): the clock can stop them

def test_a_pooled_child_cuts_the_same_piece_as_this_process(tmp_path):
    plate = _plate_with_holes()
    _, feats = _features(plate)
    bb = V.bbox_of(plate)
    diag = math.dist(bb[:3], bb[3:])
    here, _ = V._cut_pieces(plate, feats, bb=bb, diag=diag, h=20.0, max_tets=10 ** 6, tol=1e-4, root=tmp_path / "a")
    pool = V.ChildPool()
    try:
        there, failed = V._cut_pieces(plate, feats, bb=bb, diag=diag, h=20.0, max_tets=10 ** 6, tol=1e-4,
                                      root=tmp_path / "b", runner=pool.run, left=lambda: 60.0)
    finally:
        pool.close()
    assert not failed and [c[0].id for c in there] == [c[0].id for c in here]
    for (_, r1, wd1, t1), (_, r2, wd2, t2) in zip(here, there, strict=True):
        assert r1 == r2 and t1 == t2
        for name in ("orig.brep", "simp.brep"):
            assert V._brep_volume(str(wd2 / name)) == pytest.approx(V._brep_volume(str(wd1 / name)), rel=1e-9)
    assert not (tmp_path / "b" / "cut_source.brep").exists()          # the part sent to the child is not left


def test_a_cut_the_clock_stops_is_out_of_time_and_the_part_is_written_once(tmp_path):
    plate = _plate_with_holes()
    _, feats = _features(plate)
    assert len(feats) >= 2
    bb = V.bbox_of(plate)
    seen: list = []

    def hung(spec, budget_s):
        seen.append((spec["kind"], spec["brep"], budget_s))
        return {"ok": False, "why": "timed out", "timed_out": True}     # what ChildPool.run says of a killed child

    cuts, failed = V._cut_pieces(plate, feats, bb=bb, diag=1.0, h=2.0, max_tets=10 ** 6, tol=1e-4, root=tmp_path,
                                 runner=hung, left=lambda: 42.0)
    assert cuts == [] and set(failed) == {f.id for f in feats}
    assert all(e.why == "out of time while its region was cut" and V.out_of_time(e.why) for e in failed.values())
    assert {k for k, _, _ in seen} == {V.CUT} and len({b for _, b, _ in seen}) == 1   # one copy of the part
    assert all(b == 42.0 for _, _, b in seen)                       # each given what is left of the clock

    def wrote_nothing(spec, budget_s):
        return {"ok": True, "tets": 10}
    cuts, failed = V._cut_pieces(plate, feats[:1], bb=bb, diag=1.0, h=2.0, max_tets=10 ** 6, tol=1e-4,
                                 root=tmp_path / "n", runner=wrote_nothing, left=lambda: 42.0)
    assert cuts == [] and failed[feats[0].id].why == "the region cut wrote no piece"


# THE BOUND'S AND THE PACKAGE'S WHOLE-PART BOOLEANS IN CHILDREN (CONTAIN, DEFEATURE): the clock can stop them

def test_a_pooled_child_says_what_this_process_says_of_containment(tmp_path):
    plate, simplified, _ = _package()                  # the holes filled: the package holds the original
    pool = V.ChildPool()
    try:
        for shape, adds in ((simplified, True), (simplified, False), (plate, True)):
            here = V._contained(plate, shape, adds)
            there = V._contained(plate, shape, adds, runner=pool.run, left=lambda: 60.0, work=tmp_path / "c")
            assert there == here
    finally:
        pool.close()
    assert V._contained(plate, simplified, True) == "" and "takes away" not in V._contained(plate, simplified, True)
    assert V._contained(plate, simplified, False) != ""                 # filled holes do not lie inside it
    assert not list((tmp_path / "c").glob("*.brep"))                    # the copies sent to the child are not left


def test_a_whole_part_boolean_the_clock_stops_is_out_of_time(tmp_path):
    plate, simplified, feats = _package()
    seen: list = []

    def hung(spec, budget_s):
        seen.append((spec["kind"], budget_s))
        return {"ok": False, "why": "timed out", "timed_out": True}     # what ChildPool.run says of a killed child

    why = V._contained(plate, simplified, True, runner=hung, left=lambda: 7.0, work=tmp_path / "c")
    assert V.out_of_time(why) and seen == [(V.CONTAIN, 7.0)]
    seen.clear()
    assert V._write_package(plate, feats[:1], every=False, root=tmp_path / "p", tol=1e-4, runner=hung,
                            left=lambda: 5.0) == "out of time"
    assert seen == [(V.DEFEATURE, 5.0)] and not (tmp_path / "p" / "package.brep").exists()


def test_a_prepared_original_is_neither_trimmed_nor_measured_again_and_reads_the_same(monkeypatch):
    # prepare (before any removal) trims the original and casts its wall rays; the check reads those instead of making
    # them again on its own clock - the same part, the same verdict, one trim child (the simplified part's) fewer
    plate, simplified, feats = _package()
    lc = V.load_case(V.tight_bbox_of(plate))
    prepared = V.prepare(plate, lc)
    assert V.volume(prepared.trimmed) < V.volume(plate) and prepared.h == V.mesh_size(prepared.diag, prepared.wall)
    trims: list[str] = []

    class _Counting(_Runner):
        def __call__(self, spec, budget_s):
            if spec["kind"] == V.TRIM:
                trims.append(Path(spec["brep"]).stem)
            return super().__call__(spec, budget_s)
    alone = V.verify_package(plate, simplified, feats, budget=0.002, margin=0.5, deadline=time.monotonic() + 120,
                             max_tets=10 ** 6, runner=_Counting(), jobs=1)
    assert len(trims) == 2
    trims.clear()

    def no_rays(*a, **k):
        raise AssertionError("the wall was measured again")
    monkeypatch.setattr(V, "wall_thickness", no_rays)
    reused = V.verify_package(plate, simplified, feats, budget=0.002, margin=0.5, deadline=time.monotonic() + 120,
                              max_tets=10 ** 6, runner=_Counting(), jobs=1, prepared=prepared)
    assert len(trims) == 1 and reused.driver["prepared"] and not alone.driver["prepared"]
    assert reused.driver["h"] == alone.driver["h"] and reused.driver["wall"] == alone.driver["wall"]
    assert sorted(reused.accepted) == sorted(alone.accepted) == sorted(f.id for f in feats)
    assert [e.estimate for e in reused.estimates] == pytest.approx([e.estimate for e in alone.estimates], rel=1e-9)


def test_too_large_to_check_reads_a_prepared_original_without_measuring_it_again(monkeypatch):
    plate = _plate_with_holes()
    lc = V.load_case(V.tight_bbox_of(plate))
    prepared = V.prepare(plate, lc)
    monkeypatch.setattr(V, "wall_thickness", lambda *a, **k: pytest.fail("measured again"))
    assert V.too_large_to_check(plate, lc, 10 ** 6, prepared=prepared) == ""
    assert "more than this check solves (10)" in V.too_large_to_check(plate, lc, 10, prepared=prepared)
    assert prepared.original_mesh_tets() == V.mesh_tets(prepared.trimmed, prepared.h)


# THE TEST LOAD REACHES ONLY WHAT IS JOINED TO BOTH ITS ENDS


def _two_solids(sets):
    """Twenty nodes, two tets that share none: two solids in one mesh."""
    tags = np.arange(1, 21)
    xyz = np.c_[np.linspace(0.0, 19.0, 20), np.zeros(20), np.zeros(20)]
    return V.Meshed(tags, xyz, np.array([1, 2]), tags.reshape(2, 10), dict(sets), 0.1)


def test_a_driver_whose_held_and_moved_ends_are_on_different_solids_is_refused_before_any_solve(tmp_path):
    lc = V.load_case((0, 0, 0, 200, 60, 10))
    seen: list = []
    out = V.run_job({"kind": V.DRIVER, "brep": "x.brep", "h": 1.0, "lc": lc.to_dict(),
                     "work": str(tmp_path / "d"), "field": str(tmp_path / "d" / "f.npz")},
                    mesher=lambda *a: _two_solids({"NFIX": [1, 2], "NLOAD": [19, 20]}), solver=_solver(seen))
    assert not out["ok"] and out["why"] == V.NOT_JOINED and seen == []
    assert not V._retry_mesh(out)                          # another mesher mode joins nothing
    out = V.run_job({"kind": V.DRIVER, "brep": "x.brep", "h": 1.0, "lc": lc.to_dict(),
                     "work": str(tmp_path / "e"), "field": str(tmp_path / "e" / "f.npz")},
                    mesher=lambda *a: _two_solids({"NFIX": [1, 2], "NLOAD": [9, 10]}), solver=_solver(seen))
    assert out["ok"] and len(seen) == 1


def test_the_driver_s_field_names_where_the_load_does_not_reach(tmp_path):
    lc = V.load_case((0, 0, 0, 200, 60, 10))

    def solve(m, work, bcs, *, reaction_sets, want_field, budget_s):
        u = np.c_[np.zeros(20), m.xyz[:, 0] * 1e-3, np.zeros(20)]
        u[10:] = np.nan
        return {"ok": True, "energy": 2.0, "reactions": {k: [0.0, 1.0, 0.0] for k in reaction_sets}, "u": u,
                "unsolved": m.tags[10:]}
    out = V.run_job({"kind": V.DRIVER, "brep": "x.brep", "h": 1.0, "lc": lc.to_dict(),
                     "work": str(tmp_path / "d"), "field": str(tmp_path / "d" / "f.npz")},
                    mesher=lambda *a: _two_solids({"NFIX": [1, 2], "NLOAD": [9, 10]}), solver=solve)
    with np.load(out["field"]) as f:
        assert f["xyz"].shape == (10, 3) and np.allclose(f["unsolved"][:, 0], np.arange(10.0, 20.0))


def _unreaching(base, points):
    """`base`'s runner whose driver also reports `points` as nodes it did not solve (on a solid the load misses)."""
    class R(base):
        def __call__(self, spec, budget_s):
            out = super().__call__(spec, budget_s)
            if spec["kind"] == V.DRIVER and Path(spec.get("brep", "")).stem == "driver" and out.get("field"):
                with np.load(out["field"]) as f:
                    xyz, u = f["xyz"], f["u"]
                np.savez(out["field"], xyz=xyz, u=u, unsolved=np.asarray(points, dtype=float).reshape(-1, 3))
            return out
    return R()


def _centre(f):
    b = np.asarray(f.bbox, dtype=float)
    return (b[:3] + b[3:]) / 2


def test_a_feature_the_test_load_does_not_reach_is_never_accepted_by_the_bound():
    # abc_00016029_003: four holes accepted on four solids the driver never strained
    plate = _plate_with_holes()
    simplified, feats = _features(plate)
    runner = _unreaching(_VolumeRunner, [_centre(feats[0])])
    pv = _bound_verify(plate, simplified, feats, runner, budget=0.02)
    by = {v.id: v for v in pv.verdicts}
    assert not by[feats[0].id].accepted and by[feats[0].id].reason == "not_verified"
    assert by[feats[0].id].detail == V.UNREACHED
    assert sorted(pv.accepted) == sorted(f.id for f in feats[1:]) and pv.package["method"] == "bound"
    assert pv.driver["unreached"] == [feats[0].id]


def test_a_feature_the_test_load_does_not_reach_gets_no_piece_and_is_not_verified():
    plate, simplified, feats = _package()
    runner = _unreaching(_Runner, [_centre(feats[0])])
    pv = V.verify_package(plate, simplified, feats, budget=0.002, margin=0.5,
                          deadline=time.monotonic() + 120, max_tets=10 ** 6, runner=runner, jobs=1)
    assert [s["kind"] for s in runner.specs].count(V.PIECE) == 2 * (len(feats) - 1)
    assert sorted(pv.accepted) == sorted(f.id for f in feats[1:])
    v = {v.id: v for v in pv.verdicts}[feats[0].id]
    assert v.reason == "not_verified" and v.detail == V.UNREACHED


def test_when_the_load_reaches_no_feature_the_check_abstains_without_a_piece():
    plate, simplified, feats = _package()
    runner = _unreaching(_Runner, [_centre(f) for f in feats])
    pv = V.verify_package(plate, simplified, feats, budget=0.002, margin=0.5,
                          deadline=time.monotonic() + 120, max_tets=10 ** 6, runner=runner, jobs=1)
    assert V.PIECE not in [s["kind"] for s in runner.specs] and pv.accepted == ()
    assert pv.abstained == V.UNREACHED


# AN ASSEMBLY: each solid its own part


def _boxes(*corners):
    """A compound of boxes, one solid each, from (x0, y0, z0, x1, y1, z1) corners."""
    pytest.importorskip("OCP")
    from OCP.BRep import BRep_Builder
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    from OCP.TopoDS import TopoDS_Compound
    comp, b = TopoDS_Compound(), BRep_Builder()
    b.MakeCompound(comp)
    for c in corners:
        b.Add(comp, BRepPrimAPI_MakeBox(gp_Pnt(*c[:3]), gp_Pnt(*c[3:])).Shape())
    return comp


_ALONG_X = (0, 0, 0, 200, 60, 10)
_ALONG_Y = (300, 0, 0, 360, 150, 10)


def test_a_part_of_one_solid_is_checked_whole_and_each_solid_of_an_assembly_under_its_own_load():
    assert V.solid_parts(_boxes(_ALONG_X)) is None
    parts = V.solid_parts(_boxes(_ALONG_X, _ALONG_Y))
    assert [p.index for p in parts] == [0, 1]
    # each solid is held and moved along ITS OWN longest axis, trimmed 3% of its own length
    assert (parts[0].lc.axis, parts[0].lc.lo, parts[0].lc.hi, parts[0].lc.bend_dir) == (0, 0.0, 200.0, 1)
    assert (parts[1].lc.axis, parts[1].lc.lo, parts[1].lc.hi, parts[1].lc.bend_dir) == (1, 0.0, 150.0, 0)
    assert parts[1].lc.band == pytest.approx(0.03 * 150.0)
    assert parts[1].diag == pytest.approx(math.dist(_ALONG_Y[:3], _ALONG_Y[3:]))


def test_each_face_of_an_assembly_is_on_its_own_solid_in_the_order_features_number_them():
    comp = _boxes(_ALONG_X, _ALONG_Y)
    parts = V.solid_parts(comp)
    on = V.face_solids(comp, [p.solid for p in parts])
    sigs = [s for s, _ in V.face_sigs(comp)]
    assert len(on) == len(sigs) == 12
    assert all(k == (0 if s.centroid[0] < 250 else 1) for k, s in zip(on, sigs, strict=True))


def test_each_solid_is_found_again_after_the_removal_and_a_changed_count_finds_none():
    comp = _boxes(_ALONG_X, _ALONG_Y)
    parts = V.solid_parts(comp)
    sigs = [s for s, _ in V.face_sigs(comp)]
    on = V.face_solids(comp, [p.solid for p in parts])
    untouched = {p.index: [s for s, k in zip(sigs, on, strict=True) if k == p.index] for p in parts}
    # the simplified part lists its solids the other way round, and one is a little shorter (a removal moved a face)
    after = _boxes((300, 0, 0, 360, 149, 10), _ALONG_X)
    got = V.match_solids(parts, after, untouched, 1e-3)
    assert V.bbox_of(got[0]) == pytest.approx(V.bbox_of(parts[0].solid), abs=1e-6)
    assert V.bbox_of(got[1])[4] == pytest.approx(149.0, abs=1e-6)
    assert V.match_solids(parts, _boxes(_ALONG_X), untouched, 1e-3) is None
    # two solids that would both take one: never checked against a stand-in
    assert V.match_solids(parts, _boxes(_ALONG_X, (0, 0, 20, 200, 60, 30)), {0: untouched[0], 1: untouched[0]},
                          1e-3) is None


def _by_solid_verifier(seen, *, estimate=-1e-4, abstain=()):
    """verify_package's stand-in: records each call; accepts every feature at `estimate`, or abstains for a solid
    whose load runs along an axis in `abstain`."""
    def verify(original, simplified, features, *, budget, margin, deadline, max_tets, load=None, prepared=None):
        seen.append({"features": [f.id for f in features], "axis": load.axis, "budget": budget,
                     "seconds": deadline - time.monotonic(), "prepared": prepared,
                     "box": V.bbox_of(original), "after": V.bbox_of(simplified)})
        if load.axis in abstain:
            return V._abstain(features, "the part needs about 9 tets", budget=budget, margin=margin)
        est = tuple(V.FeatureEstimate(f.id, True, estimate=estimate, cut_mismatch=0.0) for f in features)
        verdicts, spent, change = V.judge(est, budget=budget, margin=margin)
        return V.PackageVerdict(verdicts, est, budget, margin, spent=spent, estimated_change=change,
                                driver={"elements": 100, "mesh_s": 1.0, "solve_s": 2.0},
                                package={"ok": True, "change": change})
    return verify


def _assembly(weights=(1, 1)):
    comp = _boxes(_ALONG_X, _ALONG_Y)
    parts = V.solid_parts(comp)
    for p, w in zip(parts, weights, strict=True):
        p.prepared = V.Prepared(p.solid, p.diag, None, 1.0, _mesh_tets=w)
    sigs = [s for s, _ in V.face_sigs(comp)]
    on = V.face_solids(comp, [p.solid for p in parts])
    untouched = {p.index: [s for s, k in zip(sigs, on, strict=True) if k == p.index] for p in parts}
    feats = [V.FeatureToVerify(fid, "hole", 1.0, (0, 0, 0, 1, 1, 1), ()) for fid in ("a1", "b1", "a2")]
    return comp, parts, untouched, feats, {"a1": 0, "a2": 0, "b1": 1}


def test_an_assembly_is_judged_solid_by_solid_each_under_its_own_load_and_its_own_budget():
    comp, parts, untouched, feats, solid_of = _assembly()
    seen: list = []
    v = V.verify_by_solid(parts, comp, feats, solid_of=solid_of, untouched=untouched, budget=0.001, margin=0.5,
                          deadline=time.monotonic() + 100, max_tets=10 ** 6, verifier=_by_solid_verifier(seen))
    assert [(s["features"], s["axis"], s["budget"]) for s in seen] == [(["a1", "a2"], 0, 0.001), (["b1"], 1, 0.001)]
    # each solid's own prepared copy and its own counterpart after the removal
    assert [s["prepared"] for s in seen] == [p.prepared for p in parts]
    assert [s["after"] for s in seen] == pytest.approx([s["box"] for s in seen])
    # the verdicts in the order the features came; the budget figures are the solid that spent most of its own
    assert [x.id for x in v.verdicts] == ["a1", "b1", "a2"] and v.accepted == ("a1", "b1", "a2")
    assert v.spent == pytest.approx(2e-4) and v.estimated_change == pytest.approx(-2e-4)
    assert v.abstained == "" and v.driver["by_solid"] and len(v.driver["solids"]) == 2
    assert v.driver["solve_s"] == pytest.approx(4.0) and v.driver["elements"] == 200
    assert v.package == {"ok": True, "change": pytest.approx(-2e-4)}


def test_an_assembly_reports_the_package_of_the_solid_that_refused_not_one_that_held_a_member_back():
    comp, parts, untouched, feats, solid_of = _assembly()

    def verify(original, simplified, features, *, budget, margin, deadline, max_tets, load=None, prepared=None):
        ids = [f.id for f in features]
        if load.axis == 0:      # solid 0 keeps a1 and holds a2 back: its package passed
            verdicts = (V.FeatureVerdict("a1", True, "accepted", -1e-4),
                        V.FeatureVerdict("a2", False, "package_not_verified", -1e-4, "removed with the features"))
            package = {"ok": True, "change": -1e-4, "dropped": {"a2": "PLC Error"}}
        else:                   # solid 1 refused its package: out of time
            verdicts = tuple(V.FeatureVerdict(i, False, "package_not_verified", -1e-4, "out of time") for i in ids)
            package = {"ok": False, "why": "out of time"}
        est = tuple(V.FeatureEstimate(i, True, estimate=-1e-4, cut_mismatch=0.0) for i in ids)
        return V.PackageVerdict(verdicts, est, budget, margin, spent=1e-4, estimated_change=-1e-4,
                                driver={"elements": 100, "mesh_s": 1.0, "solve_s": 2.0}, package=package)
    v = V.verify_by_solid(parts, comp, feats, solid_of=solid_of, untouched=untouched, budget=0.001, margin=0.5,
                          deadline=time.monotonic() + 100, max_tets=10 ** 6, verifier=verify)
    assert v.accepted == ("a1",) and v.package == {"ok": False, "why": "out of time"}


def test_a_feature_too_costly_for_its_own_small_solid_is_refused_however_stiff_its_neighbour():
    # 0.06% of its own solid's answer is past the 0.05% screen: judged against its solid alone, never diluted by the
    # energy of another solid that the one load never strained
    comp, parts, untouched, feats, solid_of = _assembly()
    v = V.verify_by_solid(parts, comp, feats, solid_of=solid_of, untouched=untouched, budget=0.001, margin=0.5,
                          deadline=time.monotonic() + 100, max_tets=10 ** 6,
                          verifier=_by_solid_verifier([], estimate=-6e-4))
    assert v.accepted == () and {x.reason for x in v.verdicts} == {"over_screen"}


def test_each_solid_gets_a_share_of_the_clock_by_its_mesh_or_its_features_and_an_abstaining_one_keeps_only_its_own():
    comp, parts, untouched, feats, solid_of = _assembly(weights=(1, 3))
    seen: list = []
    v = V.verify_by_solid(parts, comp, feats, solid_of=solid_of, untouched=untouched, budget=0.001, margin=0.5,
                          deadline=time.monotonic() + 100, max_tets=10 ** 6,
                          verifier=_by_solid_verifier(seen, abstain=(0,)))
    # a quarter of the mesh but two of the three features: the features ask more (humblebee, 14 Dec)
    assert seen[0]["seconds"] == pytest.approx(200.0 / 3, abs=1.0)
    assert seen[1]["seconds"] == pytest.approx(100.0, abs=1.0)        # the first finished at once: the rest rolls on
    assert v.accepted == ("b1",) and v.abstained == ""
    assert {x.id: x.detail for x in v.verdicts if not x.accepted} == {"a1": "the part needs about 9 tets",
                                                                       "a2": "the part needs about 9 tets"}
    every = V.verify_by_solid(parts, comp, feats, solid_of=solid_of, untouched=untouched, budget=0.001, margin=0.5,
                              deadline=time.monotonic() + 100, max_tets=10 ** 6,
                              verifier=_by_solid_verifier([], abstain=(0, 1)))
    assert every.accepted == () and every.abstained == "the part needs about 9 tets"


def test_a_solid_whose_mesh_asks_more_than_its_features_gets_the_mesh_share():
    comp, parts, untouched, feats, solid_of = _assembly(weights=(9, 1))
    seen: list = []
    V.verify_by_solid(parts, comp, feats, solid_of=solid_of, untouched=untouched, budget=0.001, margin=0.5,
                      deadline=time.monotonic() + 100, max_tets=10 ** 6, verifier=_by_solid_verifier(seen))
    assert seen[0]["seconds"] == pytest.approx(90.0, abs=1.0)            # nine tenths of the mesh, two thirds of features


def test_an_assembly_whose_solids_cannot_be_found_again_is_not_judged_and_a_feature_on_no_solid_never_is():
    comp, parts, untouched, feats, solid_of = _assembly()
    seen: list = []
    v = V.verify_by_solid(parts, _boxes(_ALONG_X), feats, solid_of=solid_of, untouched=untouched, budget=0.001,
                          margin=0.5, deadline=time.monotonic() + 100, max_tets=10 ** 6,
                          verifier=_by_solid_verifier(seen))
    assert seen == [] and v.accepted == () and v.abstained == V.SOLIDS_CHANGED
    v = V.verify_by_solid(parts, comp, feats, solid_of={"a1": 0, "a2": 0, "b1": -1}, untouched=untouched,
                          budget=0.001, margin=0.5, deadline=time.monotonic() + 100, max_tets=10 ** 6,
                          verifier=_by_solid_verifier(seen))
    assert v.accepted == ("a1", "a2") and {x.id: x.reason for x in v.verdicts}["b1"] == "not_verified"


def test_a_solid_that_is_another_moved_is_checked_once_and_a_turned_or_differently_cut_one_is_checked_itself():
    # four solids: A; A moved 100 along y; A turned (its long side along y); A moved again, with its feature elsewhere
    turned = (300, 0, 0, 360, 200, 10)
    comp = _boxes(_ALONG_X, (0, 100, 0, 200, 160, 10), turned, (0, 200, 0, 200, 260, 10))
    parts = V.solid_parts(comp)
    for p in parts:
        p.prepared = V.Prepared(p.solid, p.diag, None, 1.0, _mesh_tets=1)
    sigs = [s for s, _ in V.face_sigs(comp)]
    on = V.face_solids(comp, [p.solid for p in parts])
    untouched = {p.index: [s for s, k in zip(sigs, on, strict=True) if k == p.index] for p in parts}

    def hole(fid, x, y):
        return V.FeatureToVerify(fid, "hole", 2.0, (x - 2, y - 2, 0, x + 2, y + 2, 10), ())
    feats = [hole("a", 50, 30), hole("a_moved", 50, 130), hole("a_turned", 330, 50), hole("a_elsewhere", 120, 230)]
    solid_of = {"a": 0, "a_moved": 1, "a_turned": 2, "a_elsewhere": 3}
    seen: list = []
    v = V.verify_by_solid(parts, comp, feats, solid_of=solid_of, untouched=untouched, budget=0.001, margin=0.5,
                          deadline=time.monotonic() + 100, max_tets=10 ** 6, verifier=_by_solid_verifier(seen))
    assert [s["features"] for s in seen] == [["a"], ["a_turned"], ["a_elsewhere"]]
    # the moved copy takes its original's verdict under its own feature's name
    assert v.accepted == ("a", "a_moved", "a_turned", "a_elsewhere")
    assert [e.id for e in v.estimates] == ["a", "a_moved", "a_turned", "a_elsewhere"]
    by = {s["solid"]: s for s in v.driver["solids"]}
    assert by[1]["driver"] == {"copy_of": 0} and by[1]["features"] == ["a_moved"]
    assert v.driver["elements"] == 300                        # the copy solved nothing


def test_each_feature_s_descriptors_are_recorded_before_its_pieces_and_decide_nothing():
    # the data a learned ordering of the pieces is fitted on: the driver's local strain, the feature's size and place
    plate, simplified, feats = _package()
    pv = V.verify_package(plate, simplified, feats, budget=0.001, margin=0.5, deadline=time.monotonic() + 120,
                          max_tets=10 ** 6, runner=_Runner(), jobs=1)
    d = pv.driver["descriptors"]
    assert sorted(d) == sorted(f.id for f in feats)
    for row in d.values():
        assert {"kind", "radius_rel", "region_rel", "est_tets", "n_nodes", "strain2", "energy_share",
                "end_dist"} <= set(row)
        assert row["strain2"] == pytest.approx(0.0) and 0.0 <= row["end_dist"] <= 0.5     # _Runner's field is still
    # a field that strains: the gradient read back
    xyz = np.array([[x, y, z] for x in (0, 1) for y in (0, 1) for z in (0, 1)], float)
    u = np.c_[0.01 * xyz[:, 0], np.zeros(8), np.zeros(8)]                               # 1% stretch along x
    row = V.feature_descriptors(feats[0], (0, 0, 0, 1, 1, 1), xyz, u, lc=None, diag=10.0, w_global=1.0,
                                est_tets=100)
    assert row["strain2"] == pytest.approx(1e-4) and "end_dist" not in row
