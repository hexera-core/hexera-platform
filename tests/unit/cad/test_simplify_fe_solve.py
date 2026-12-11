# Responsibility: Verify the simplification check's iterative solver: CalculiX's C3D10 element (rigid motions cost nothing, linear fields are reproduced exactly), the same answer as a direct sparse solve, reactions that are the unmodified stiffness's, a deadline that is kept, and verify.solve choosing between it and CalculiX.
# Boundaries: numpy meshes built here (a box of 10-node tets), no gmsh and no CalculiX - verify.solve_ccx is stood in for where the dispatch is tested.
from __future__ import annotations

import time

import numpy as np
import pytest

from meshpipeline.cad.simplify import fe_solve as F
from meshpipeline.cad.simplify import verify as V

#: the six tets of a hex cell (corner indices 0..7 of the unit cube, x fastest), all positively oriented
_HEX_TETS = [(0, 1, 3, 7), (0, 1, 7, 5), (0, 5, 7, 4), (0, 3, 2, 7), (0, 2, 6, 7), (0, 6, 4, 7)]


def _box(nx: int, ny: int, nz: int, size=(4.0, 1.0, 1.0)) -> tuple[np.ndarray, np.ndarray]:
    """A box of C3D10 tets: corner nodes on a grid, one midside node per edge (shared), conn in CalculiX order."""
    gx, gy, gz = (np.linspace(0, s, k + 1) for s, k in zip(size, (nx, ny, nz), strict=True))
    xyz = [(x, y, z) for z in gz for y in gy for x in gx]
    nid = lambda i, j, k: i + (nx + 1) * (j + (ny + 1) * k)  # noqa: E731
    tets = []
    for k in range(nz):
        for j in range(ny):
            for i in range(nx):
                c = [nid(i + a, j + b, k + d) for d in (0, 1) for b in (0, 1) for a in (0, 1)]
                tets += [[c[t] for t in tet] for tet in _HEX_TETS]
    xyz = np.asarray(xyz, dtype=float)
    mids: dict[tuple[int, int], int] = {}
    pts = list(xyz)
    conn = []
    for t in tets:
        row = list(t)
        for a, b in F.EDGES:
            key = (min(t[a], t[b]), max(t[a], t[b]))
            if key not in mids:
                mids[key] = len(pts)
                pts.append((xyz[t[a]] + xyz[t[b]]) / 2.0)
            row.append(mids[key])
        conn.append(row)
    return np.asarray(pts), np.asarray(conn, dtype=np.int64)


def _direct(xyz, conn, fixed, values):
    """The same eliminated system solved by sparse LU: the reference the iterative answer must meet."""
    import scipy.sparse.linalg as sla
    n = len(xyz)
    data, pat, _ = F.assemble(xyz, conn, *F.lame())
    k = F._bsr(data, pat, n).tocsr()
    up = np.where(fixed, values, 0.0).ravel()
    free = ~fixed.ravel()
    u = up.copy()
    u[free] = sla.spsolve(k[free][:, free].tocsc(), -(k @ up)[free])
    f = k @ u
    return u.reshape(n, 3), f.reshape(n, 3), 0.5 * float(u @ f)


def test_the_element_is_calculix_c3d10_rigid_motions_cost_nothing():
    xyz, conn = _box(1, 1, 1)
    ke, bad = F.element_stiffness(xyz[conn], *F.lame())
    assert bad == 0
    k = ke.reshape(len(conn), 30, 30)
    assert np.abs(k - k.transpose(0, 2, 1)).max() < 1e-9 * np.abs(k).max()
    rbm = F.rigid_body_modes(xyz)
    for e, c in enumerate(conn):
        modes = rbm.reshape(-1, 3, 6)[c].reshape(30, 6)
        assert np.abs(k[e] @ modes).max() < 1e-8 * np.abs(k[e]).max()


def test_an_inverted_element_is_counted():
    xyz, conn = _box(1, 1, 1)
    flipped = conn.copy()
    flipped[0, [1, 2]] = flipped[0, [2, 1]]
    flipped[0, [4, 5, 6, 7, 8, 9]] = flipped[0, [4, 6, 5, 7, 9, 8]]
    assert F.element_stiffness(xyz[flipped], *F.lame())[1] == 1


def test_a_linear_field_is_reproduced_exactly_and_its_energy_is_the_continuum_one():
    xyz, conn = _box(6, 2, 2)
    eps = 1e-3
    exact = np.c_[eps * xyz[:, 0], -F.NU * eps * xyz[:, 1], -F.NU * eps * xyz[:, 2]]
    on_skin = ((np.isclose(xyz, 0.0) | np.isclose(xyz, [4.0, 1.0, 1.0])).any(axis=1))
    fixed = np.repeat(on_skin[:, None], 3, axis=1)
    s = F.solve(xyz, conn, fixed, exact)
    assert np.abs(s.u - exact).max() < 1e-7 * eps * 4.0
    assert s.energy == pytest.approx(0.5 * F.E_MPA * eps ** 2 * 4.0, rel=1e-7)
    # the reaction on the x = 4 face is the uniaxial force E eps A
    assert s.f[np.isclose(xyz[:, 0], 4.0), 0].sum() == pytest.approx(F.E_MPA * eps * 1.0, rel=1e-6)


def test_the_iterative_answer_is_the_direct_one_under_a_bending_load():
    xyz, conn = _box(12, 3, 3)
    fixed = np.zeros((len(xyz), 3), dtype=bool)
    values = np.zeros((len(xyz), 3))
    lo, hi = np.isclose(xyz[:, 0], 0.0), np.isclose(xyz[:, 0], 4.0)
    fixed[lo] = True
    fixed[hi, 1] = True
    values[hi, 1] = 4e-3
    # the discretisation itself, solved tight: the shipped RTOL is pinned against this below
    s = F.solve(xyz, conn, fixed, values, rtol=1e-9)
    u, f, energy = _direct(xyz, conn, fixed, values)
    assert s.residual <= 10 * 1e-9 and s.iterations < 100
    assert np.abs(s.u - u).max() < 1e-6 * np.abs(u).max()
    assert s.energy == pytest.approx(energy, rel=1e-8)
    # reactions from the unmodified stiffness: the constrained rows read the internal force, the free ones ~0
    assert np.abs(s.f[hi, 1].sum() - f[hi, 1].sum()) < 1e-6 * abs(f[hi, 1].sum())
    assert np.abs(s.f[~(lo | hi)]).max() < 1e-5 * np.abs(f[hi]).max()


def test_a_deadline_already_past_is_kept():
    xyz, conn = _box(12, 3, 3)
    fixed = np.zeros((len(xyz), 3), dtype=bool)
    fixed[np.isclose(xyz[:, 0], 0.0)] = True
    fixed[np.isclose(xyz[:, 0], 4.0), 1] = True
    values = np.where(fixed, 1e-3, 0.0) * np.isclose(xyz[:, :1], 4.0)
    with pytest.raises(F.OutOfTime):
        F.solve(xyz, conn, fixed, values, deadline=time.monotonic() - 1.0)


def _meshed(xyz, conn, sets):
    tags = np.arange(1, len(xyz) + 1) * 3          # tags are not rows
    return V.Meshed(tags, xyz, np.arange(1, len(conn) + 1), tags[conn], {k: sorted(tags[v]) for k, v in sets.items()})


def test_solve_meshed_keeps_solve_ccx_s_contract():
    xyz, conn = _box(8, 2, 2)
    lo, hi = np.flatnonzero(np.isclose(xyz[:, 0], 0.0)), np.flatnonzero(np.isclose(xyz[:, 0], 4.0))
    m = _meshed(xyz, conn, {"NFIX": lo, "NLOAD": hi})
    fix, load = np.asarray(m.sets["NFIX"]), np.asarray(m.sets["NLOAD"])
    bcs = [(fix, k, np.zeros(len(fix))) for k in (1, 2, 3)] + [(load, 3, np.full(len(load), 2e-3))]
    r = F.solve_meshed(m, bcs, reaction_sets=["NLOAD", "NFIX"], want_field=True, budget_s=60)
    assert r["ok"] and r["solver"] == "cg" and r["energy"] > 0
    assert r["u"].shape == (len(xyz), 3) and np.allclose(r["u"][hi, 2], 2e-3)
    # equilibrium: what the loaded end takes, the clamped end gives back - to the residual the solve stops at (RTOL
    # 1e-7 leaves 1.7e-5 of the force here; the check reads reactions only as non-zero and as a cut mismatch over 10%)
    assert np.allclose(np.add(r["reactions"]["NLOAD"], r["reactions"]["NFIX"]), 0.0, atol=1e-4 * abs(r["reactions"]["NLOAD"][2]))
    # displacement control: twice the work is the reaction times the displacement
    assert 2 * r["energy"] == pytest.approx(r["reactions"]["NLOAD"][2] * 2e-3, rel=1e-5)
    assert "u" not in F.solve_meshed(m, bcs, reaction_sets=["NLOAD"], want_field=False, budget_s=60)


def _fake_ccx(calls):
    def fake(m, work, bcs, **kw):
        calls.append(len(m.conn))
        return {"ok": True, "energy": 1.0, "reactions": {k: [0.0, 0.0, 1.0] for k in kw["reaction_sets"]}}
    return fake


def test_small_meshes_go_to_calculix_and_larger_ones_to_the_iterative_solver(monkeypatch, tmp_path):
    xyz, conn = _box(8, 2, 2)
    m = _meshed(xyz, conn, {"NLOAD": np.flatnonzero(np.isclose(xyz[:, 0], 4.0))})
    fix = np.asarray(sorted(m.tags[np.isclose(xyz[:, 0], 0.0)]))
    bcs = [(fix, k, np.zeros(len(fix))) for k in (1, 2, 3)]
    bcs += [(np.asarray(m.sets["NLOAD"]), 2, np.full(len(m.sets["NLOAD"]), 1e-3))]
    calls: list[int] = []
    monkeypatch.setattr(V, "solve_ccx", _fake_ccx(calls))
    kw: dict = {"reaction_sets": ["NLOAD"], "want_field": False, "budget_s": 60}
    assert V.solve(m, tmp_path, bcs, **kw)["solver"] == "ccx" and calls == [len(conn)]
    monkeypatch.setattr(V, "ITERATIVE_MIN_TETS", 10)
    r = V.solve(m, tmp_path, bcs, **kw)
    assert r["solver"] == "cg" and r["energy"] > 0 and calls == [len(conn)]


def test_an_iterative_failure_falls_back_to_calculix_only_where_calculix_can_hold_the_mesh(monkeypatch, tmp_path):
    xyz, conn = _box(4, 1, 1)
    m = _meshed(xyz, conn, {"NLOAD": [0]})
    calls: list[int] = []
    monkeypatch.setattr(V, "solve_ccx", _fake_ccx(calls))
    monkeypatch.setattr(V, "ITERATIVE_MIN_TETS", 1)
    monkeypatch.setattr(F, "solve_meshed", lambda *a, **k: {"ok": False, "why": "the iterative solve failed: x"})
    kw: dict = {"reaction_sets": ["NLOAD"], "want_field": False, "budget_s": 60}
    r = V._solve_connected(m, tmp_path, [], **kw)
    assert r["ok"] and r["solver"] == "ccx" and r["iterative_failed"].endswith("x") and len(calls) == 1
    monkeypatch.setattr(V, "CCX_MAX_TETS", 2)
    assert V._solve_connected(m, tmp_path, [], **kw)["ok"] is False and len(calls) == 1
    monkeypatch.setattr(F, "solve_meshed", lambda *a, **k: {"ok": False, "why": "the solve ran past its time"})
    monkeypatch.setattr(V, "CCX_MAX_TETS", 10 ** 6)
    assert V._solve_connected(m, tmp_path, [], **kw)["ok"] is False and len(calls) == 1    # no time left for a second try


def test_without_the_iterative_solver_a_mesh_too_large_for_calculix_is_refused(monkeypatch, tmp_path):
    import importlib.util
    xyz, conn = _box(4, 1, 1)
    m = _meshed(xyz, conn, {"NLOAD": [0]})
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a: None if name == "pyamg" else real(name, *a))
    monkeypatch.setattr(V, "CCX_MAX_TETS", 2)
    monkeypatch.setattr(V, "ITERATIVE_MIN_TETS", 1)
    r = V._solve_connected(m, tmp_path, [], reaction_sets=["NLOAD"], want_field=False, budget_s=60)
    assert r["ok"] is False and "not installed" in r["why"]


def test_a_node_no_element_uses_is_left_out_of_the_solve_and_the_answer_is_unchanged():
    # gmsh's frontal mesher left 80 such nodes on nist_stc_06; the solve once failed on a shape mismatch
    xyz, conn = _box(8, 2, 2)
    lo, hi = np.flatnonzero(np.isclose(xyz[:, 0], 0.0)), np.flatnonzero(np.isclose(xyz[:, 0], 4.0))

    def run(points, sets):
        m = _meshed(points, conn, sets)
        fix, load = np.asarray(m.sets["NFIX"]), np.asarray(m.sets["NLOAD"])
        bcs = [(fix, k, np.zeros(len(fix))) for k in (1, 2, 3)] + [(load, 2, np.full(len(load), 1e-3))]
        return F.solve_meshed(m, bcs, reaction_sets=["NLOAD"], want_field=True, budget_s=60)

    clean = run(xyz, {"NFIX": lo, "NLOAD": hi})
    orphan = len(xyz)
    stray = run(np.vstack([xyz, [[4.0, 0.5, 0.5]]]), {"NFIX": lo, "NLOAD": np.append(hi, orphan)})
    assert stray["ok"] and stray["energy"] == pytest.approx(clean["energy"], rel=1e-10)
    assert np.allclose(stray["reactions"]["NLOAD"], clean["reactions"]["NLOAD"], rtol=1e-9)
    assert np.isnan(stray["u"][orphan]).all() and np.allclose(stray["u"][:orphan], clean["u"])


def test_a_folded_mesh_is_refused_before_any_solve_so_another_mesh_can_be_tried():
    # an indefinite stiffness could keep CG to the deadline, told as a time-out - and a time-out is never retried
    xyz, conn = _box(2, 1, 1)
    conn = conn.copy()
    conn[0, [1, 2]] = conn[0, [2, 1]]
    conn[0, [4, 5, 6, 7, 8, 9]] = conn[0, [4, 6, 5, 7, 9, 8]]
    fixed = np.zeros(xyz.shape, dtype=bool)
    fixed[np.isclose(xyz[:, 0], 0.0)] = True
    with pytest.raises(F.Inverted) as caught:
        F.solve(xyz, conn, fixed, np.zeros(xyz.shape))
    assert caught.value.count >= 1 and "nonpositive jacobian" in str(caught.value)


def test_a_solve_past_its_deadline_stops_before_its_setup():
    # assembly and the preconditioner's setup are long on a large mesh: the clock is read before and after them,
    # never only inside the CG
    import time
    xyz, conn = _box(2, 1, 1)
    fixed = np.zeros(xyz.shape, dtype=bool)
    fixed[np.isclose(xyz[:, 0], 0.0)] = True
    with pytest.raises(F.OutOfTime):
        F.solve(xyz, conn, fixed, np.zeros(xyz.shape), deadline=time.monotonic() - 1.0)


def test_a_calculix_solve_with_no_time_left_is_not_started(monkeypatch, tmp_path):
    # a 1 s floor ran each such solve past the check's deadline, into the staging proof's reserve
    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("ccx started with no time left"))
    for left in (0.0, -3.0, V.SOLVE_MIN_S / 2):
        out = V.solve_ccx(None, tmp_path, [], reaction_sets=[], want_field=False, budget_s=left)
        assert out == {"ok": False, "why": "the solve ran past its time", "timed_out": True}


def test_the_shipped_tolerance_moves_the_energy_far_less_than_the_check_reads():
    # the check reads relative energy changes near 1e-4 (a 0.1% budget): RTOL stops where the energy is still the
    # tight solve's to well under that, in fewer iterations (fe_solve.RTOL: 4.6e-9 and 4.7e-9 on two corpus originals)
    xyz, conn = _box(12, 3, 3)
    fixed = np.zeros((len(xyz), 3), dtype=bool)
    values = np.zeros((len(xyz), 3))
    lo, hi = np.isclose(xyz[:, 0], 0.0), np.isclose(xyz[:, 0], 4.0)
    fixed[lo] = True
    fixed[hi, 1] = True
    values[hi, 1] = 4e-3
    tight = F.solve(xyz, conn, fixed, values, rtol=1e-9)
    shipped = F.solve(xyz, conn, fixed, values)
    assert F.RTOL <= 1e-7 and shipped.residual <= 10 * F.RTOL
    assert shipped.iterations < tight.iterations
    assert shipped.energy == pytest.approx(tight.energy, rel=1e-7)


def _solids(*offsets):
    """Separate boxes (no shared node), each _box(8, 2, 2) moved by its offset: (xyz, conn, rows of each box)."""
    xyz0, conn0 = _box(8, 2, 2)
    xs, cs, rows = [], [], []
    for k, off in enumerate(offsets):
        xs.append(xyz0 + np.asarray(off, dtype=float))
        cs.append(conn0 + k * len(xyz0))
        rows.append(np.arange(len(xyz0)) + k * len(xyz0))
    return np.vstack(xs), np.vstack(cs), rows


def test_a_solid_joined_to_neither_end_or_to_one_is_left_out_and_the_answer_is_the_joined_solid_s(monkeypatch):
    # abc_00016029_003: six solids, one joined to both ends; conjugate gradients stalled on the rigid motions of the
    # others (residual 1e-1 to 1e-4 after 2000 iterations on eleven such parts) and CalculiX took 170-870 s instead
    monkeypatch.setattr(V, "ITERATIVE_MIN_TETS", 1)
    xyz, conn, (a, b, c, d) = _solids((0, 0, 0), (0, 3, 0), (0, 6, 0), (0, 9, 0))
    x = xyz[:, 0]
    held = np.concatenate([r[np.isclose(x[r], 0.0)] for r in (a, c)])          # a and c held
    moved = np.concatenate([r[np.isclose(x[r], 4.0)] for r in (a, d)])         # a and d moved; b nothing
    m = _meshed(xyz, conn, {"NFIX": held, "NLOAD": moved})
    fix, load = np.asarray(m.sets["NFIX"]), np.asarray(m.sets["NLOAD"])
    bcs = [(fix, k, np.zeros(len(fix))) for k in (1, 2, 3)] + [(load, 3, np.full(len(load), 2e-3))]
    rigid = V.rigid_pieces(m, bcs)
    assert not rigid[a].any() and rigid[b].all() and rigid[c].all() and rigid[d].all()
    r = V.solve(m, None, bcs, reaction_sets=["NLOAD", "NFIX"], want_field=True, budget_s=60)
    # a alone, as the only solid
    xa, ca = _box(8, 2, 2)
    ma = _meshed(xa, ca, {"NFIX": np.flatnonzero(np.isclose(xa[:, 0], 0.0)),
                          "NLOAD": np.flatnonzero(np.isclose(xa[:, 0], 4.0))})
    fa, la = np.asarray(ma.sets["NFIX"]), np.asarray(ma.sets["NLOAD"])
    alone = V.solve(ma, None, [(fa, k, np.zeros(len(fa))) for k in (1, 2, 3)] + [(la, 3, np.full(len(la), 2e-3))],
                    reaction_sets=["NLOAD"], want_field=False, budget_s=60)
    assert r["ok"] and r["solver"] == "cg" and r["energy"] == pytest.approx(alone["energy"], rel=1e-9)
    assert r["reactions"]["NLOAD"][2] == pytest.approx(alone["reactions"]["NLOAD"][2], rel=1e-9)
    assert np.isfinite(r["u"][a]).all() and np.isnan(r["u"][np.concatenate([b, c, d])]).all()
    assert sorted(r["unsolved"]) == sorted(m.tags[np.concatenate([b, c, d])])


def test_a_mesh_a_rigid_shift_solves_whole_reads_no_energy_and_no_reaction_without_a_solve(monkeypatch):
    xyz, conn, (a, b) = _solids((0, 0, 0), (0, 3, 0))
    m = _meshed(xyz, conn, {"NFIX": a[np.isclose(xyz[a, 0], 0.0)], "NLOAD": b[np.isclose(xyz[b, 0], 4.0)]})
    fix, load = np.asarray(m.sets["NFIX"]), np.asarray(m.sets["NLOAD"])
    bcs = [(fix, k, np.zeros(len(fix))) for k in (1, 2, 3)] + [(load, 3, np.full(len(load), 2e-3))]
    monkeypatch.setattr(V, "_solve_connected", lambda *a, **k: pytest.fail("nothing here strains"))
    r = V.solve(m, None, bcs, reaction_sets=["NLOAD"], want_field=True, budget_s=60)
    assert r["ok"] and r["energy"] == 0.0 and r["reactions"]["NLOAD"] == [0.0, 0.0, 0.0] and np.isnan(r["u"]).all()
    assert not V.joined_through_material(m, "NFIX", "NLOAD")


def test_a_piece_whose_prescribed_values_vary_is_solved_however_few_directions_they_name():
    # a local piece is driven on its cut faces by the driver's field: values that vary strain it, in any direction
    xyz, conn = _box(8, 2, 2)
    m = _meshed(xyz, conn, {})
    ends = m.tags[np.isclose(xyz[:, 0], 0.0) | np.isclose(xyz[:, 0], 4.0)]
    x = xyz[V._row_index(m.tags)[ends], 0]
    assert not V.rigid_pieces(m, [(ends, 1, 1e-3 * x)]).any()
    assert V.rigid_pieces(m, [(ends, 1, np.full(len(ends), 1e-3))]).all()
    assert V.joined_through_material(_meshed(xyz, conn, {"A": [0], "B": [len(xyz) - 1]}), "A", "B")
