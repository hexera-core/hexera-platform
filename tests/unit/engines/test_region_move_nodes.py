# Responsibility: Verify VER-any9 - an area's nodes moved for better shapes with its elements kept as they are joined
# (nothing outside it and nothing on the part's surface moves without a CAD), the smooth / even fallbacks to it, and the
# plain row words that say what changed with numbers.
# Boundaries: a small synthetic tetrahedral cube (no CAD, no gmsh fill); stand-in tools for the fallbacks.
from __future__ import annotations

from types import SimpleNamespace

import numpy as np

from meshpipeline.engines import fea_local_rework as FLR
from meshpipeline.engines.gmsh import fea_region_tools as RT
from meshpipeline.engines.gmsh.abaqus_deck import SolidMesh


def _vol(P: np.ndarray, T: np.ndarray) -> np.ndarray:
    return np.einsum("ij,ij->i", np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]]), P[T[:, 3]] - P[T[:, 0]])


def _cube(shift=(0.3, 0.25, 0.2), n: int = 3):
    """An n x n x n lattice of 1 mm cells in tets (six to a cell, along one diagonal), one inside node pushed off its
    place (a poor spot)."""
    m = n + 1

    def at(i, j, k):
        return (i * m + j) * m + k

    P = np.array([(i, j, k) for i in range(m) for j in range(m) for k in range(m)], float) * 0.001
    tets = []
    for i in range(n):
        for j in range(n):
            for k in range(n):
                for perm in ((0, 1, 2), (0, 2, 1), (1, 0, 2), (1, 2, 0), (2, 0, 1), (2, 1, 0)):
                    c, path = [i, j, k], [at(i, j, k)]
                    for ax in perm:
                        c[ax] += 1
                        path.append(at(*c))
                    tets.append(path)
    T = np.array(tets, np.int64)
    neg = _vol(P, T) < 0
    T[neg] = T[neg][:, [0, 2, 1, 3]]
    inside = at(1, 1, 1)
    P[inside] += np.asarray(shift) * 0.001
    assert (_vol(P, T) > 0).all()
    F = np.sort(T[:, list(RT.TET_FACES)].reshape(-1, 3), axis=1)
    u, c = np.unique(F, axis=0, return_counts=True)
    ids = np.arange(1, len(P) + 1)
    return SolidMesh(node_ids=ids, xyz=P, elements=ids[T], element_volume=np.ones(len(T), np.int64),
                     faces={1: ids[u[c == 1]]}, element_tags=np.arange(1, len(T) + 1)), inside


def test_moving_nodes_betters_the_worst_shape_and_moves_nothing_outside():
    mesh, inside = _cube()
    ix = RT._Ix(mesh)
    rows = np.flatnonzero((ix.C == inside).any(axis=1))
    rows = np.array(sorted(RT.grow(mesh, RT.Region(frozenset(rows.tolist())), 1).elements), np.int64)
    res = RT._relocate(mesh, None, rows, what="better shapes", asked_words="the nodes moved for better shapes")
    assert res.ok and res.status == "done"
    w0, w1 = res.measured["worst_shape"]
    assert w1 > w0 + 0.05
    assert "node(s) of the area moved" in res.note and f"{w0:.3g} -> {w1:.3g}" in res.note
    # no surface node moved (no CAD to slide on), and every element outside the area is as it was
    X0, X1 = np.asarray(mesh.xyz), np.asarray(res.mesh.xyz)
    surf = np.unique(ix.T.ravel())
    assert np.array_equal(X0[surf], X1[surf])
    outside = np.setdiff1d(np.arange(len(mesh.elements)), rows)
    assert np.array_equal(X0[ix.C[outside]], X1[RT._Ix(res.mesh).C[: len(outside)]])
    # the same elements, joined as they were; the area's last (the ones touched)
    assert sorted(map(tuple, np.sort(res.mesh.elements, axis=1))) == sorted(map(tuple, np.sort(mesh.elements, axis=1)))
    assert res.touched == list(range(len(outside), len(mesh.elements)))


def test_a_good_area_is_left_as_it_was():
    mesh, _inside = _cube(shift=(0.0, 0.0, 0.0))
    rows = np.arange(len(mesh.elements))
    res = RT._relocate(mesh, None, rows, what="better shapes", asked_words="x")
    assert not res.ok and res.mesh is mesh


def test_move_nodes_is_on_the_tool_menu():
    mesh, _inside = _cube()
    res = RT.apply_tool(mesh, None, "move_nodes", {"region": RT.Region(frozenset(range(len(mesh.elements))))})
    assert res.ok and "move_nodes" in RT.REGION_TOOLS


def _res(ok=True, note="", measured=None):
    return SimpleNamespace(ok=ok, note=note, measured=measured or {}, status="done" if ok else "not_done",
                           limits_before={}, mesh="m")


class _Tools:
    """Stand-in region tools: each name's result in turn, the calls kept."""

    def __init__(self, out: dict):
        self.out, self.calls = out, []

    def apply_tool(self, mesh, cad, name, args):
        self.calls.append(name)
        return self.out[name]

    def grow(self, mesh, core, layers):
        return core


def test_smooth_without_gentler_sizes_makes_the_shapes_better_and_says_so():
    moved = _res(note="better shapes: ... node(s) of the area moved ...",
                 measured={"worst_shape": [0.31, 0.37], "shape_low_n": [38, 7]})
    tools = _Tools({"smooth_sizes": _res(False, "smoother sizes: refused", {"jump": [1.57, 1.67]}),
                    "move_nodes": moved})
    got = FLR._one(tools, "mesh", None, {"kind": "smooth"}, {"smooth": True, "region": "r", "core": "c"})
    assert got is moved and tools.calls == ["smooth_sizes", "move_nodes"]
    assert "no gentler sizes could be made here (the largest size step there is 1.57x)" in got.note
    row = {"kind": "smooth", "said": got.note, "measured": [{"what": "worst_shape", "before": 0.31, "after": 0.37},
                                                            {"what": "shape_low_n", "before": 38, "after": 7}]}
    words = FLR._made_words(row)
    assert words.startswith("The sizes here could not change more gently (the largest size step there is 1.57x)")
    assert "worst shape 0.31 -> 0.37 (1 is perfect); elements under 0.4 there 38 -> 7" in words


def test_even_at_the_size_round_it_is_not_kept_when_it_spreads_the_sizes():
    relay = _res(note="re-mesh to a size: ...", measured={"size_spread": [5.13, 6.58], "shape_low_n": [65, 450]})
    moved = _res(note="better shapes: ... node(s) of the area moved ...",
                 measured={"worst_shape": [0.313, 0.383], "shape_low_n": [26, 5]})
    tools = _Tools({"remesh_size": relay, "improve_quality": moved})
    p = {"target_m": 0.00197, "even": True, "region": "r", "core": "c"}
    got = FLR._one(tools, "mesh", None, {"kind": "size", "intent": "even"}, p)
    assert got is moved
    assert "the size round it (2 mm) was not kept: it left the sizes there less even (spread 5.13x -> 6.58x" in got.note
    assert "450 elements under 0.4 (there were 65)" in got.note
    row = {"kind": "size", "intent": "even", "said": got.note, "around_mm": 1.97,
           "measured": [{"what": "worst_shape", "before": 0.313, "after": 0.383},
                        {"what": "shape_low_n", "before": 26, "after": 5}]}
    words = FLR._made_words(row)
    assert words.startswith("Re-laying at the size round it (2 mm) left the sizes there less even")
    assert "evened out instead: worst shape 0.31 -> 0.38" in words


def test_even_at_the_size_round_it_is_kept_when_the_sizes_grow_more_alike():
    relay = _res(note="re-mesh to a size: ...", measured={"size_spread": [5.1, 3.0]})
    tools = _Tools({"remesh_size": relay})
    got = FLR._one(tools, "mesh", None, {"kind": "size", "intent": "even"},
                   {"target_m": 0.002, "even": True, "region": "r", "core": "c"})
    assert got is relay and tools.calls == ["remesh_size"]


def test_a_plain_size_ask_is_never_judged_on_evenness():
    relay = _res(note="re-mesh to a size: ...", measured={"size_spread": [2.0, 4.0]})
    tools = _Tools({"remesh_size": relay})
    assert FLR._one(tools, "mesh", None, {"kind": "finer"}, {"target_m": 0.001, "region": "r", "core": "c"}) is relay


def test_quality_by_moved_nodes_says_so_with_numbers():
    row = {"kind": "quality", "said": "better shapes: the nodes moved for better shapes - 239 node(s) of the area "
                                      "moved (133 of them along the part's surface, kept on the CAD) ...",
           "measured": [{"what": "worst_shape", "before": 0.313, "after": 0.383},
                        {"what": "shape_low_n", "before": 26, "after": 5}]}
    assert FLR._made_words(row) == ("Nodes moved there for better shapes, the elements kept as they are joined: "
                                    "worst shape 0.31 -> 0.38 (1 is perfect); elements under 0.4 there 26 -> 5.")
