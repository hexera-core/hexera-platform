# Responsibility: Verify SHMESH-21k - the shell mesh's clean-up steps run piece by piece (an assembly's bodies share no
# node) on several cores give the same mesh on one core or many, and a mesh of one piece runs as before.
# Boundaries: shell_by_part on small hand-made meshes; one gmsh run of a three-body assembly, meshed twice.
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines.gmsh import shell_by_part as BP


def _strip(x0: float, n: int, base: int) -> tuple[np.ndarray, np.ndarray]:
    """A row of n unit squares cut into triangles, starting at x0, its nodes numbered from `base`."""
    pts, tris = [], []
    for i in range(n + 1):
        pts += [(x0 + i, 0.0, 0.0), (x0 + i, 1.0, 0.0)]
    for i in range(n):
        a, b, c, d = base + 2 * i, base + 2 * i + 2, base + 2 * i + 3, base + 2 * i + 1
        tris += [(a, b, c), (a, c, d)]
    return np.array(pts), np.array(tris, dtype=np.int64)


def test_the_pieces_are_the_connected_parts_in_order_of_their_smallest_node():
    q = np.array([[10, 11, 12, 13]], dtype=np.int64)
    t = np.array([[0, 1, 2], [2, 3, 4], [20, 21, 22]], dtype=np.int64)
    parts = BP.node_parts(25, q, t)
    assert parts[[0, 1, 2, 3, 4]].tolist() == [0] * 5 and parts[[10, 13]].tolist() == [1, 1]
    assert parts[[20, 22]].tolist() == [2, 2] and parts[5] == -1


def test_a_step_run_piece_by_piece_gives_the_same_mesh_on_one_core_or_many(monkeypatch):
    from meshpipeline.engines import shell_quality

    xs, ts, base = [], [], 0
    for k in range(5):
        x, t = _strip(10.0 * k, 3 + k, base)
        xs.append(x)
        ts.append(t)
        base += len(x)
    xyz, T = np.vstack(xs), np.vstack(ts)
    Q = np.zeros((0, 4), dtype=np.int64)
    t_face = [int(i // 4) for i in range(len(T))]
    parts = BP.node_parts(len(xyz), Q, T)
    assert parts.max() == 4

    def pair(x, q, t, qf, tf):
        new_q, kept, came = shell_quality.pair_trias(x, q, t, tf)
        tfa = np.array(tf, dtype=np.int64)
        return x, np.vstack([q, new_q]), t[kept], list(qf) + tfa[came].tolist(), tfa[kept].tolist(), len(new_q)

    monkeypatch.setattr(BP, "MIN_ELEMENTS", 0)
    got = {}
    for w in ("1", "3"):
        monkeypatch.setenv(BP.WORKERS_ENV, w)
        got[w] = BP.run(pair, xyz, Q, T, [], t_face, parts)
    one, many = got["1"], got["3"]
    assert np.array_equal(one[1], many[1]) and np.array_equal(one[2], many[2]) and one[3:5] == many[3:5]
    assert sum(one[5]) == sum(many[5]) > 0 and len(one[1]) == sum(one[5])
    # one piece: the step on the whole, here, as before
    whole = BP.run(pair, xs[0], Q, ts[0], [], [0] * len(ts[0]), BP.node_parts(len(xs[0]), Q, ts[0]))
    assert np.array_equal(whole[1], pair(xs[0], Q, ts[0], [], [0] * len(ts[0]))[1])


def test_a_failed_child_has_its_pieces_made_here(monkeypatch):
    import os

    parent = os.getpid()

    def fn(x):
        if os.getpid() != parent and x == 2:
            raise RuntimeError("child failed")
        return x * x

    assert BP.fork_map(fn, [1, 2, 3, 4], 2) == [1, 4, 9, 16]


def test_a_three_body_assembly_meshes_the_same_on_one_core_or_many(tmp_path, monkeypatch):
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from tests import shell_fixtures as sf
    from tests.fea_fixtures import _compound

    from meshpipeline.cad import midsurface as ms
    from meshpipeline.engines.gmsh import shell_adapter as sa

    shape = _compound(sf._box(0, 0, 0, 120, 80, 3), sf._box(0, 0, 20, 100, 50, 3), sf._box(0, 0, 40, 60, 60, 2))
    out = tmp_path / "x"
    ms.extract_file(sf.write_step(shape, tmp_path / "a.step"), out, mm_per_unit=1.0)
    monkeypatch.setattr(BP, "MIN_ELEMENTS", 0)
    meshes = {}
    for w in ("1", "4"):
        monkeypatch.setenv(BP.WORKERS_ENV, w)
        mesh, applied = sa.mesh_run(out, mm_per_unit=1.0, requirements={
            "sizes": {"global_mm": 6.0}, "limits": [], "rows": [], "kind": {"shell": "triangles"}})
        meshes[w] = (mesh, applied)
    (m1, a1), (m4, a4) = meshes["1"], meshes["4"]
    assert len(np.unique(BP.node_parts(len(m1.xyz), m1.quads, m1.trias)[np.unique(m1.trias)])) == 3
    assert np.array_equal(m1.xyz, m4.xyz) and np.array_equal(m1.quads, m4.quads)
    assert np.array_equal(m1.trias, m4.trias)
    # SHMESH-21k: meshed body by body, told; the figures measured on the mesh put together
    from meshpipeline.engines import shell_quality

    bodies = a4["quality"]["bodies"]
    assert bodies["rule"] == "SHMESH-21k" and bodies["bodies"] == 3 and sum(bodies["elements"]) == m4.n_elements
    assert a4["quality"]["elements"] == m4.n_elements
    assert a4["quality"]["figures"] == shell_quality.measure(m4)["figures"]
    assert sorted(set(m4.part)) == ["Part_1", "Part_2", "Part_3"] and len(m4.wall) == m4.n_elements
    # whole, as before, when it is off: the same kind of mesh
    from meshpipeline.engines.gmsh import shell_bodies as BB

    monkeypatch.setattr(BB, "BY_BODY", False)
    whole, aw = sa.mesh_run(out, mm_per_unit=1.0, requirements={
        "sizes": {"global_mm": 6.0}, "limits": [], "rows": [], "kind": {"shell": "triangles"}})
    assert "bodies" not in aw["quality"] and abs(whole.n_elements - m4.n_elements) <= 0.2 * whole.n_elements


def test_bodies_put_together_keep_their_elements_order_and_values():
    from meshpipeline.engines.gmsh import shell_bodies as BB
    from meshpipeline.engines.shell_mesh import ShellMesh

    a = ShellMesh(xyz=np.zeros((4, 3)), quads=np.array([[0, 1, 2, 3]]), trias=np.array([[0, 1, 2]]),
                  wall=np.array([2.0, 3.0]), mid=["Mid_1", "Mid_2"], part=["Part_1", "Part_1"],
                  groups={"g": np.array([1])}, notes=["x"])
    b = ShellMesh(xyz=np.ones((3, 3)), quads=np.zeros((0, 4), dtype=np.int64), trias=np.array([[0, 1, 2]]),
                  wall=np.array([5.0]), mid=["Mid_3"], part=["Part_2"], groups={"g": np.array([0])},
                  notes=["x", "y"])
    m = BB.merge_meshes([a, b])
    assert m.quads.tolist() == [[0, 1, 2, 3]] and m.trias.tolist() == [[0, 1, 2], [4, 5, 6]]
    assert m.wall.tolist() == [2.0, 3.0, 5.0] and m.part == ["Part_1", "Part_1", "Part_2"]
    assert m.groups["g"].tolist() == [1, 2] and m.notes == ["x", "y"]
    assert BB.merge_values([{"n": 1, "l": [1], "d": {"k": 2}}, {"n": 2, "l": [3], "d": {"k": 1, "j": "s"}}]) == {
        "n": 3, "l": [1, 3], "d": {"k": 3, "j": "s"}}


def test_the_bodies_share_the_whole_mesh_limit_by_their_faces_and_cores(monkeypatch):
    """SHMESH-21k: a body's limit is its share of the whole's (faces x cores), between the floor and the whole's."""
    from meshpipeline.engines.gmsh import shell_adapter as sa
    from meshpipeline.engines.gmsh import shell_bodies as BB

    monkeypatch.setattr(sa, "MESH_DEADLINE_S", 900.0)
    monkeypatch.delenv("HEXERA_SHELL_RUN_END", raising=False)
    got = BB.time_shares([500, 250, 250, 1000], 2)
    assert got == [450.0, 225.0, 225.0, 900.0]
    # 10 bodies on 4 cores: the whole's limit spread over its 2.5 rounds; a tiny body still has the floor
    got = BB.time_shares([233] * 9 + [3], 4)
    assert max(got) < 900.0 and got[-1] == BB.BODY_FLOOR_S
    # one core runs them one after another: together about the whole's
    assert sum(BB.time_shares([100] * 5, 1)) == pytest.approx(900.0)
    monkeypatch.setattr(sa, "MESH_DEADLINE_S", 0.0)
    assert BB.time_shares([1, 2], 2) == [None, None]
