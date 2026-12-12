"""VER-mark24: a local change on a finished solid FEA mesh changes the mesh there and nowhere else."""
import numpy as np
import pytest

gmsh = pytest.importorskip("gmsh")

from meshpipeline.engines.gmsh import fea_region_tools as RT  # noqa: E402


@pytest.fixture(scope="module")
def run_dir(tmp_path_factory):
    """A 40 x 20 x 6 mm plate with a 6 mm hole (in metres), meshed as the route does: 10-node tets, faces by tag."""
    ws = tmp_path_factory.mktemp("plate")
    gmsh.initialize(["-noenv"], readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("plate")
        box = gmsh.model.occ.addBox(0, 0, 0, 0.04, 0.02, 0.006)
        hole = gmsh.model.occ.addCylinder(0.02, 0.01, -0.001, 0, 0, 0.008, 0.003)
        gmsh.model.occ.cut([(3, box)], [(3, hole)])
        gmsh.model.occ.synchronize()
        gmsh.write(str(ws / "geometry.step"))
        gmsh.model.addPhysicalGroup(3, [t for _d, t in gmsh.model.getEntities(3)], name="solid")
        gmsh.model.addPhysicalGroup(2, [t for _d, t in gmsh.model.getEntities(2)], name="free")
        gmsh.option.setNumber("Mesh.MeshSizeMax", 0.003)
        gmsh.model.mesh.generate(3)
        gmsh.model.mesh.setOrder(2)
        gmsh.write(str(ws / "mesh.msh"))
    finally:
        gmsh.finalize()
    return ws


@pytest.fixture(scope="module")
def loaded(run_dir):
    return RT.load_run(run_dir)


def _kept_identical(m0, m1, res):
    nk = len(m1.elements) - len(res.touched)
    e0 = {tuple(r) for r in np.asarray(m0.elements).tolist()}
    e1 = np.asarray(m1.elements)[:nk]
    assert all(tuple(r) in e0 for r in e1.tolist())
    i0, i1 = RT._Ix(m0), RT._Ix(m1)
    ids = np.unique(e1.ravel())
    assert np.array_equal(i0.X[i0.row[ids]], i1.X[i1.row[ids]])


def test_finer_at_a_spot_changes_only_the_area(loaded):
    mesh, cad = loaded
    spot = np.array([0.006, 0.006, 0.006])
    core = RT.region_from_ball(mesh, spot, 0.004)
    reg = RT.with_room(mesh, core, 0.001)
    before = mesh.elements.copy()
    res = RT.apply_tool(mesh, cad, "remesh_size", {"region": reg, "core": core, "size_mm": 1.0})
    assert np.array_equal(mesh.elements, before)                    # the mesh given is never changed
    assert res.ok and res.frozen_ok, res.note
    assert res.limits_after["inverted"] == 0
    assert res.limits_after["past"] <= res.limits_before["past"]
    assert res.measured["size_mm"][1] < 0.75 * res.measured["size_mm"][0]
    _kept_identical(mesh, res.mesh, res)
    assert len(res.mesh.elements) - len(res.touched) == len(mesh.elements) - res.measured["elements"][0]


def test_better_shapes_at_the_worst_cluster(loaded):
    mesh, cad = loaded
    res = RT.apply_tool(mesh, cad, "improve_quality", {})
    if res.ok:
        ws0, ws1 = res.measured["worst_shape"]
        assert ws1 > ws0
        _kept_identical(mesh, res.mesh, res)
    else:
        assert res.mesh is mesh and res.note


def test_wall_thickness_is_measured_through_the_solid(loaded):
    mesh, _cad = loaded
    reg = RT.region_from_ball(mesh, np.array([0.006, 0.006, 0.006]), 0.004)
    assert RT.wall_thickness(mesh, reg) == pytest.approx(0.006, rel=0.05)


def test_never_raises_and_says_why(loaded):
    mesh, cad = loaded
    assert not RT.apply_tool(mesh, cad, "no_such_tool", {}).ok
    assert "empty" in RT.apply_tool(mesh, cad, "remesh_size", {"region": RT.Region(frozenset())}).note
    bad = RT.apply_tool(mesh, cad, "remesh_size", {"region": "not a region", "size_mm": "x"})
    assert not bad.ok and bad.mesh is mesh
    whole = RT.apply_tool(mesh, cad, "remesh_size", {"region": RT.Region(frozenset(range(len(mesh.elements)))),
                                                     "size_mm": 1.0})
    assert not whole.ok and "whole part" in whole.note


def test_written_mesh_reads_back(loaded, tmp_path):
    mesh, cad = loaded
    RT.write_msh(mesh, cad, tmp_path / "out.msh")
    import shutil
    shutil.copy(tmp_path / "out.msh", tmp_path / "mesh.msh")
    from meshpipeline.engines.gmsh.fea_region_tools import Cad  # noqa: F401
    gmsh.initialize(["-noenv"], readConfigFiles=False) if not gmsh.isInitialized() else None
    gmsh.model.add("readback")
    gmsh.merge(str(tmp_path / "mesh.msh"))
    from meshpipeline.engines.gmsh.abaqus_deck import from_gmsh
    back = from_gmsh(gmsh, [t for _d, t in gmsh.model.getEntities(3)], by_tag=True)
    gmsh.model.remove()
    assert len(back.elements) == len(mesh.elements)
    assert sorted(back.faces) == sorted(mesh.faces)


# ---------------------------------------------------------------------------------------------- VER-mark26
def test_an_unreadable_step_falls_back_never_raises(run_dir, tmp_path):
    """A STEP gmsh cannot read: the run's .brep is read instead, else no CAD - said in plain words, never a raise."""
    import shutil
    ws = tmp_path / "bad"
    ws.mkdir()
    shutil.copy(run_dir / "mesh.msh", ws / "mesh.msh")
    (ws / "geometry.step").write_text("ISO-10303-21;\nnot a solid\n")
    was_on = gmsh.isInitialized()
    models = gmsh.model.list() if was_on else []
    mesh, cad = RT.load_run(ws)
    assert cad is None and len(mesh.elements) > 100
    assert "could not be read" in RT.load_run_note(mesh)
    assert gmsh.isInitialized() == was_on                # no gmsh state left behind
    assert (gmsh.model.list() if was_on else []) == models
    # with the run's .brep beside it, that is read
    good = RT.Cad(run_dir / "geometry.step")
    try:
        prev = good._at()
        gmsh.write(str(ws / "geometry.brep"))
        good._back(prev)
    finally:
        good.close()
    mesh, cad = RT.load_run(ws)
    try:
        assert cad is not None and "STEP could not be read" in RT.load_run_note(mesh)
        res = RT.apply_tool(mesh, cad, "improve_quality", {})
        assert isinstance(res, RT.ToolResult)
    finally:
        cad.close()


def test_smoothing_moves_only_the_inside_points_and_never_worsens():
    """A fill's inside point pushed off centre: smoothing moves it back, the boundary points stay bit for bit."""
    import numpy as np

    from meshpipeline.engines.fea_quality import element_measures
    X = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], [1, 1, 1], [0.9, 0.85, 0.8]], float) * 1e-3
    C = np.array([[0, 1, 2, 5], [0, 1, 5, 3], [0, 5, 2, 3], [1, 2, 5, 4], [1, 5, 3, 4], [5, 2, 3, 4]], np.int64)
    vol = np.einsum("ij,ij->i", np.cross(X[C[:, 1]] - X[C[:, 0]], X[C[:, 2]] - X[C[:, 0]]), X[C[:, 3]] - X[C[:, 0]])
    C[vol < 0] = C[vol < 0][:, [0, 2, 1, 3]]
    Y = RT._smooth_new(X, C, 5)
    assert np.array_equal(Y[:5], X[:5])
    before = element_measures(X[C])["scaled_jacobian"].min()
    after = element_measures(Y[C])["scaled_jacobian"].min()
    assert after >= before
    assert RT._limits(Y[C], 1)["past"] <= RT._limits(X[C], 1)["past"]
    assert np.array_equal(RT._smooth_new(X, C, len(X)), X)   # nothing inside: as it was


def test_elements_past_a_limit_are_found_one_by_one():
    from types import SimpleNamespace

    import numpy as np
    X = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0.3, 0.3, 1], [0.5, 0.5, 0.001]], float)
    m = SimpleNamespace(node_ids=np.arange(1, 6), xyz=X, elements=np.array([[1, 2, 3, 4], [1, 2, 3, 5]]),
                        faces={}, element_volume=np.ones(2, int), element_tags=np.arange(2), by_tag=True)
    bad = RT._past_rows(m, np.arange(2), 1)
    assert bad.tolist() == [1]                           # the flat one, not the good one


def test_mending_never_raises():
    assert RT._mend_past(None, None, None, {}, {}, None, None) is None
    assert RT._grow_past(None, None, [], None, {}, {}, target_m=None, mode="same", core_rows=None, surface=False,
                         optimise=False) is None
    assert RT._edge_out(None, [], RT.ToolResult(False, None), 0.3, lambda rr: None) is None


def test_graded_reach_is_whole_layers_at_the_route_growth():
    """VER-mark27: from 1 to 2 mm at 1.3x a layer is 3 layers, 1 x (1.3^3 - 1) / 0.3 = 3.99 mm, either way."""
    import numpy as np
    assert float(RT.graded_reach(1.0, 1.0)) == 0.0
    assert np.isclose(float(RT.graded_reach(1.0, 2.0)), (1.3 ** 3 - 1) / 0.3)
    assert np.isclose(float(RT.graded_reach(2.0, 1.0)), (1.3 ** 3 - 1) / 0.3)
    assert np.allclose(RT.graded_reach(1.0, np.array([1.3, 1.69])), [1.0, 2.3])


def test_the_room_lets_the_size_reach_the_kept_size_before_the_seam(loaded):
    """VER-mark27: every kept element round the area is at least the graded reach (plus half itself) from the area
    asked, and after a finer change the new elements at the seam are about the size of the kept ones they meet."""
    import numpy as np
    from scipy.spatial import cKDTree
    mesh, cad = loaded
    core = RT.region_from_ball(mesh, np.array([0.008, 0.006, 0.006]), 0.004)
    reg = RT.with_room(mesh, core, 0.001)
    assert core.elements < reg.elements
    ix = RT._Ix(mesh)
    sel = np.zeros(len(ix.C), bool)
    sel[sorted(reg.elements)] = True
    on = np.zeros(len(ix.X), bool)
    on[ix.C[sel].ravel()] = True
    ring = np.flatnonzero(on[ix.C].any(axis=1) & ~sel)
    h_k = RT._edge_len(ix.X, ix.C[ring]).mean(axis=1)
    d = cKDTree(ix.X[np.unique(ix.C[sorted(core.elements)].ravel())]).query(ix.X[ix.C[ring]].mean(axis=1))[0]
    assert (d >= RT.graded_reach(0.001, h_k) + 0.5 * h_k - 1e-12).all()
    res = RT.apply_tool(mesh, cad, "remesh_size", {"region": reg, "core": core, "size_mm": 1.0})
    assert res.ok and res.frozen_ok, res.note
    m = RT._Ix(res.mesh)
    nk = len(m.C) - len(res.touched)
    L = RT._edge_len(m.X, m.C)
    kept_at, new_at = np.zeros(len(m.X)), np.zeros(len(m.X))
    for j, (a, b) in enumerate(RT.EDGES):
        for s in (a, b):
            np.maximum.at(kept_at, m.C[:nk, s], L[:nk, j])
            np.maximum.at(new_at, m.C[nk:, s], L[nk:, j])
    seam = (kept_at > 0) & (new_at > 0)
    assert np.median(kept_at[seam] / new_at[seam]) < 1.3


def test_a_size_asked_on_an_area_alone_is_given_room(loaded):
    """VER-mark27: remesh_size given no core takes the area as the core and adds the room round it."""
    import numpy as np
    mesh, cad = loaded
    area = RT.region_from_ball(mesh, np.array([0.008, 0.006, 0.006]), 0.004)
    res = RT.apply_tool(mesh, cad, "remesh_size", {"region": area, "size_mm": 1.0})
    assert res.ok, res.note
    assert res.measured["elements"][0] > len(area.elements)


def test_moving_the_area_edge_out_keeps_the_first_result_that_holds_the_shape(loaded):
    """The worst new elements under the shape to keep: the change is made again over a larger area, round them only,
    and that result is taken only when it holds the shape (the run's own hard checks apply to it)."""
    import numpy as np
    mesh, cad = loaded
    rows = np.array(sorted(RT.region_from_ball(mesh, [0.02, 0.01, 0.003], 0.012).elements))
    first = RT.apply_tool(mesh, cad, "improve_quality", {"region": RT.Region(frozenset(rows.tolist()))})
    assert first.ok
    asked = []

    def run(rr):
        asked.append(len(rr))
        return first
    worst = RT._new_worst(first)
    # already holding: nothing is redone
    assert RT._edge_out(mesh, rows, first, worst - 0.1, run) is None and not asked
    # a shape it cannot hold: redone over larger areas each time, then given up (None: the caller keeps its result)
    assert RT._edge_out(mesh, rows, first, worst + 0.5, run) is None
    assert 1 <= len(asked) <= RT.MEND_PAST_GROW and asked == sorted(asked) and asked[0] >= len(rows)
    assert max(asked) <= (1 + RT.EDGE_OUT_MAX) * len(rows)     # never past twice the area asked


def test_a_fill_that_misses_the_kept_faces_is_made_again_on_an_even_edge(loaded, monkeypatch):
    """VER-mark28: the evened area holds the area asked, leaves no kept element in a notch (two or more faces on the
    area), and a first fill that does not meet the kept mesh face to face is made again on it - and said."""
    mesh, cad = loaded
    core = RT.region_from_ball(mesh, np.array([0.006, 0.006, 0.006]), 0.004)
    reg = RT.with_room(mesh, core, 0.001)
    rows = np.array(sorted(reg.elements))
    for k in (0, 1):
        ev = RT._evened_rows(mesh, rows, k)
        assert set(rows.tolist()) <= set(ev.tolist())
        ix = RT._Ix(mesh)
        sel = np.zeros(len(ix.C), bool)
        sel[ev] = True
        nb = RT._neighbours(ix.C, len(ix.X))
        inside = np.where(nb >= 0, sel[np.maximum(nb, 0)], False).sum(axis=1)
        assert not (~sel & (inside >= 2)).any()
    real, calls = RT._rebuild, []

    def flaky(m, c, rr, **kw):
        calls.append(len(rr))
        if len(calls) == 1:
            return "the new elements do not meet the kept ones face to face (3 of 900 boundary triangles ...)"
        return real(m, c, rr, **kw)
    monkeypatch.setattr(RT, "_rebuild", flaky)
    monkeypatch.setattr(RT, "_hold_at", lambda *a, **k: -1.0)               # the note of the retried fill itself
    res = RT.apply_tool(mesh, cad, "remesh_size", {"region": reg, "core": core, "size_mm": 1.0})
    assert len(calls) >= 2 and calls[1] >= calls[0]
    assert res.ok and res.frozen_ok, res.note
    assert "filled again" in res.note
    _kept_identical(mesh, res.mesh, res)


def test_a_size_that_cannot_hold_the_shape_is_refused_after_the_nearest_step(loaded, monkeypatch):
    """VER-mark28: when the size asked would leave a worse worst element, the smallest step back is tried first; if
    even it does not hold the shape the ask is refused there (two tries, not one per step); if it holds, the
    coarsest step that holds is given."""
    mesh, cad = loaded
    core = RT.region_from_ball(mesh, np.array([0.006, 0.006, 0.006]), 0.004)
    reg = RT.with_room(mesh, core, 0.003)
    asked = []

    def fake(worst_at):
        def run(m, c, rr, *, target_m, **kw):
            asked.append(target_m)
            return RT.ToolResult(True, m, status="done", note="made", measured={"worst_shape": [0.3, worst_at(target_m)]},
                                 limits_before={"past": 0, "inverted": 0}, limits_after={"past": 0, "inverted": 0})
        return run
    monkeypatch.setattr(RT, "_mend", lambda m, c, r, hold: r)
    monkeypatch.setattr(RT, "_edge_out", lambda *a, **k: None)
    monkeypatch.setattr(RT, "_hold_at", lambda *a, **k: 0.2)
    monkeypatch.setattr(RT, "_run", fake(lambda t: 0.1))                      # nothing holds
    res = RT.apply_tool(mesh, cad, "remesh_size", {"region": reg, "core": core, "size_mm": 3.0})
    assert not res.ok and "refused" in res.note and len(asked) == 2
    asked.clear()
    h0 = None

    def holds_near(t):                                                         # only sizes near the mesh's own hold
        return 0.3 if abs(t - h0) < 0.3 * abs(0.003 - h0) else 0.1
    ix = RT._Ix(mesh)
    h0 = float(np.median(RT._edge_len(ix.X, ix.C[np.array(sorted(core.elements))])))
    monkeypatch.setattr(RT, "_run", fake(holds_near))
    res = RT.apply_tool(mesh, cad, "remesh_size", {"region": reg, "core": core, "size_mm": 3.0})
    assert res.ok and res.status == "partly" and "stopped at" in res.note
    assert abs(asked[1] - h0) == min(abs(t - h0) for t in asked[1:]) and len(asked) == 1 + len(RT.STEP_BACK)


def test_a_coarser_ask_keeps_the_meshs_worst_shape_not_the_areas(loaded):
    """VER-mark28: finer or coarser, the shape a change must keep is the whole mesh's worst (never the area's own,
    which refused coarser sizes on thin walls although the mesh's worst and its limits held)."""
    mesh, _cad = loaded
    rows = np.array(sorted(RT.region_from_ball(mesh, np.array([0.006, 0.006, 0.006]), 0.004).elements))
    whole = float(RT._sj(mesh, np.arange(len(mesh.elements))).min())
    assert RT._hold_at(mesh, rows, "coarser") == RT._hold_at(mesh, rows, "finer") == whole + RT.SHAPE_SLACK


def test_a_finer_size_is_never_coarser_than_any_old_node_round_it(loaded):
    """VER-mark28: the finer cap is the finest old node round a point, not their average (which let a small curved
    face beside a large flat one get coarser elements, and the surface leave the CAD further)."""
    mesh, _cad = loaded
    ix = RT._Ix(mesh)
    rows = np.array(sorted(RT.region_from_ball(mesh, np.array([0.006, 0.006, 0.006]), 0.006).elements))
    sel = np.zeros(len(ix.C), bool)
    sel[rows] = True
    from meshpipeline.engines.fea_grading import node_sizes
    hs, _e = node_sizes(ix.X, ix.C)
    nodes = np.unique(ix.C[rows].ravel())
    size = RT._sizing(ix, sel, 1.0, None, "finer")                     # a target far above every old size
    capped = RT._surface_capped(ix, hs)
    assert (capped <= hs).all()
    on_surf = np.intersect1d(nodes, np.unique(ix.T.ravel()))
    assert len(on_surf) and (capped[on_surf] < hs[on_surf]).any()       # surface nodes: their surface edges' size
    assert (size(ix.X[nodes]) <= capped[nodes] * (1 + 1e-9)).all()


def test_the_wall_is_measured_where_it_was_marked(loaded, monkeypatch):
    """VER-mark28: n through a wall measures the wall at the core asked, not across the room round it."""
    mesh, cad = loaded
    core = RT.region_from_ball(mesh, np.array([0.006, 0.006, 0.006]), 0.003)
    reg = RT.with_room(mesh, core, 0.001)
    seen = []
    monkeypatch.setattr(RT, "wall_layers", lambda m, r: seen.append(r) or None)
    res = RT.apply_tool(mesh, cad, "n_through_wall", {"region": reg, "core": core, "n": 4})
    assert not res.ok and seen[0] == core and seen[-1] == reg            # the core first; the area only when none


def _layer_slab(k: int, h: float = 1.0):
    """A slab k element layers thick (each layer a unit cube cut into 6 tets, 3 x 3 cubes across): (X, C)."""
    from itertools import product
    n = 4
    idx = {}
    X = []
    for i, j, m in product(range(n), range(n), range(k + 1)):
        idx[i, j, m] = len(X)
        X.append((i * h, j * h, m * h))
    C = []
    cube = ((0, 1, 3, 7), (0, 1, 5, 7), (0, 2, 3, 7), (0, 2, 6, 7), (0, 4, 5, 7), (0, 4, 6, 7))
    for i, j, m in product(range(n - 1), range(n - 1), range(k)):
        v = [idx[i + a, j + b, m + c] for c in (0, 1) for b in (0, 1) for a in (0, 1)]
        C += [[v[q] for q in t] for t in cube]
    return np.asarray(X, float), np.asarray(C, np.int64)


@pytest.mark.parametrize("k", [1, 2, 3])
def test_layers_through_a_wall_are_counted_as_by_hand(k):
    """VER-mark29: a line across a slab k element layers thick reads k layers (one layer cut into 6 tets still reads
    1), the wall's thickness exactly, and counts as across a wall."""
    X, C = _layer_slab(k)
    mid = X[C].mean(axis=1)
    start = int(np.flatnonzero((mid[:, 2] < 1.0) & (np.abs(mid[:, 0] - 1.5) < 0.5)
                               & (np.abs(mid[:, 1] - 1.5) < 0.5))[0])
    o = np.array([[1.37, 1.61, 0.0]])
    th, ly, across = RT.through_layers(X, C, [start], o, np.array([[0.0, 0.0, 1.0]]))
    assert th[0] == pytest.approx(k) and ly[0] == pytest.approx(k, rel=0.02) and across[0]


def test_the_thin_end_of_the_wall_is_what_n_through_reads(loaded):
    """VER-mark29: the plate's 6 mm wall at the area: thickness at the thin end, layers counted on lines across it."""
    mesh, _cad = loaded
    reg = RT.region_from_ball(mesh, np.array([0.006, 0.006, 0.006]), 0.004)
    w = RT.wall_layers(mesh, reg)
    assert w and w["wall_m"] == pytest.approx(0.006, rel=0.05)
    assert 1.0 <= w["lowest"] <= w["layers"] <= w["median"] <= 6.0


def test_n_through_says_the_layers_before_and_after_from_one_measure(loaded):
    """VER-mark29: the tool's result carries the through-wall layers it read before and after on the same lines'
    measure, so a caller judges the made change on the tool's own figure; an ask already met changes nothing."""
    mesh, cad = loaded
    core = RT.region_from_ball(mesh, np.array([0.006, 0.006, 0.003]), 0.004)
    w = RT.wall_layers(mesh, core)
    n = int(np.ceil(w["layers"])) + 2
    res = RT.apply_tool(mesh, cad, "n_through_wall", {"region": RT.grow(mesh, core, 1), "core": core, "n": n})
    assert res.ok and res.touched and res.frozen_ok, res.note
    before, after = res.measured["layers"]
    assert before == pytest.approx(w["layers"]) and after >= n - 0.5, res.note           # set again when short
    done = RT.apply_tool(mesh, cad, "n_through_wall", {"region": core, "n": max(1, int(w["layers"]))})
    assert not done.ok and done.status == "done" and done.mesh is mesh


def test_a_coarser_ask_keeps_the_size_of_finer_faces_its_room_reaches(loaded):
    """VER-mark28: faces the mesh holds finer than the marked one (a bolt hole beside the plate marked) keep their
    own size under a coarser ask; plain faces as coarse as the marked one are not held."""
    from meshpipeline.engines.fea_grading import node_sizes
    mesh, _cad = loaded
    ix = RT._Ix(mesh)
    rows = np.array(sorted(RT.region_from_ball(mesh, np.array([0.006, 0.006, 0.006]), 0.008).elements))
    core_rows = np.array(sorted(RT.region_from_ball(mesh, np.array([0.006, 0.006, 0.006]), 0.003).elements))
    on_r = np.zeros(len(ix.X), bool)
    on_r[ix.C[rows].ravel()] = True
    core_pts = ix.X[np.unique(ix.C[core_rows].ravel())]
    hs, _e = node_sizes(ix.X, ix.C)
    tp, _hp = RT._kept_faces(ix, on_r, core_pts, hs)
    assert tp is None                                     # the fixture's faces are all alike: none held
    in_r = on_r[ix.T].all(axis=1)
    core_set = {tuple(p) for p in np.round(core_pts, 12).tolist()}
    touched = {int(t) for t, tri in zip(ix.tag[in_r].tolist(), ix.T[in_r].tolist())
               if any(tuple(np.round(ix.X[n], 12).tolist()) in core_set for n in tri)}
    other = [t for t in np.unique(ix.tag[in_r]).tolist() if t not in touched]
    assert other, "the test needs a face in the room that was not marked"
    hs2 = hs.copy()
    fine = np.unique(ix.T[in_r & (ix.tag == other[0])].ravel())
    hs2[fine] /= 3.0                                      # that face now held finer, as a feature would be
    tp, hp = RT._kept_faces(ix, on_r, core_pts, hs2)
    assert tp is not None and len(hp) and float(hp.max()) <= float(hs2[fine].max()) + 1e-12


def test_a_typed_size_is_met_as_typed_not_a_step_under(loaded):
    """VER-mark30: a size the user typed comes out at that size (within REACHED), not the step under it the tool takes
    for a size of its own on a mild finer ask (0.85 x: about 20% finer than typed); when the surface cannot reach it,
    the size reached is said and the change is only partly done."""
    mesh, cad = loaded
    core = RT.region_from_ball(mesh, np.array([0.02, 0.003, 0.006]), 0.005)
    ix = RT._Ix(mesh)
    cn = np.zeros(len(ix.X), bool)
    cn[ix.C[sorted(core.elements)].ravel()] = True
    h_old = RT._surface_size(ix.X, ix.T, cn[ix.T].all(axis=1)) * 1e3
    size = round(h_old / 1.3, 2)                          # a mild finer ask: the case the step under is for
    reg = RT.with_room(mesh, core, size * 1e-3)
    ours = RT.apply_tool(mesh, cad, "remesh_size", {"region": reg, "core": core, "size_mm": size})
    typed = RT.apply_tool(mesh, cad, "remesh_size", {"region": reg, "core": core, "size_mm": size, "typed": True})
    assert ours.ok and typed.ok, (ours.note, typed.note)
    a, a_ours = typed.measured["size_mm"][1], ours.measured["size_mm"][1]
    assert abs(a / size - 1.0) <= RT.REACHED or (typed.status == "partly" and "typed" in typed.note), typed.note
    assert a > a_ours                                     # never the step under on purpose
    assert typed.limits_after["inverted"] == 0
    _kept_identical(mesh, typed.mesh, typed)
