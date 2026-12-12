"""CHAT-N3 (dev, 12 Dec, job 7208969d): "what changed on that face?" said "Before: about 1.77 mm, After: about 0.90 mm,
Delivered measured size: about 0.91 mm" - the change's row measured Face_31 by the MEAN of every triangle's edges, while
the size-here answer (engines/place_index) had said 1.8501 mm, the MEDIAN distinct edge. One face, one measure.

And the send-back note "Elsewhere: the mesh got finer, 19,005 -> 27,232 elements" came from the totals alone, while an
untouched face kept its size: "elsewhere" is said only from a measure taken away from the marks, else only the totals.
"""
from __future__ import annotations

import numpy as np

from meshpipeline.engines import mark_measure as MM
from meshpipeline.engines import place_index as PI


def _strip():
    """A face of 12 triangles whose edges are far from uniform (mean != median)."""
    xs = [0.0, 0.001, 0.002, 0.004, 0.008, 0.009, 0.010]
    P = np.array([[x, y, 0.0] for y in (0.0, 0.002) for x in xs])
    n = len(xs)
    t = []
    for i in range(n - 1):
        t += [[i, i + 1, n + i], [i + 1, n + i + 1, n + i]]
    return P, np.array(t, dtype=np.int64)


def test_the_change_and_the_size_here_answer_measure_a_face_alike(monkeypatch):
    P, t = _strip()
    monkeypatch.setattr(MM, "surface", lambda d: {"xyz": P, "faces": {"Face_31": t}, "cells": 10} if d else None)
    got = MM.size_at("ws", ["Face_31"])
    index = PI.build({"points": P.tolist(), "patches": [("Face_31", t.tolist())]}, units="m")
    assert index and abs(got - index["faces"]["Face_31"]["measured_size_mm"]) < 1e-3
    lengths = PI.edge_lengths(P, t)
    assert abs(got - float(np.median(lengths)) * 1000.0) < 1e-9
    # the old measure (every triangle's edges, shared ones twice, averaged) is not what is said
    e = np.concatenate([np.linalg.norm(P[t[:, a]] - P[t[:, b]], axis=1) for a, b in ((0, 1), (1, 2), (2, 0))])
    assert abs(got - float(e.mean()) * 1000.0) > 0.05


def _two(monkeypatch, cells, sizes):
    """Face_31 marked; Face_32 shares a node with it; Face_46 is away from it."""
    faces = {"Face_31": np.array([[0, 1, 2]]), "Face_32": np.array([[2, 3, 4]]), "Face_46": np.array([[10, 11, 12]])}
    monkeypatch.setattr(MM, "surface", lambda d: {"faces": faces, "cells": cells[0] if str(d) == "prev" else cells[1]}
                        if d else None)

    def size_at(d, fs, spot=None):
        got = [sizes[(str(d), f)] for f in fs if (str(d), f) in sizes]
        return sum(got) / len(got) if got else None
    monkeypatch.setattr(MM, "size_at", size_at)


def test_a_rise_from_the_marked_face_is_not_said_as_elsewhere(monkeypatch):
    _two(monkeypatch, (19005, 27232), {("prev", "Face_31"): 1.85, ("ws", "Face_31"): 0.9,
                                       ("prev", "Face_32"): 1.85, ("ws", "Face_32"): 1.4,      # graded next to it
                                       ("prev", "Face_46"): 1.8, ("ws", "Face_46"): 1.8})
    ew = MM.elsewhere("ws", {}, "prev", marked_faces=["Face_31"])
    assert not ew["moved"] and "got finer" not in ew["said"]
    assert ew["said"] == ("Elsewhere: no change measured - the rest of the surface kept about 1.8 mm. "
                          "The mesh went from 19,005 to 27,232 elements, from the change you asked for.")


def test_nothing_away_from_the_marks_says_only_the_totals(monkeypatch):
    _two(monkeypatch, (19005, 27232), {("prev", "Face_31"): 1.85, ("ws", "Face_31"): 0.9})
    for marked in (["Face_31", "Face_46"], []):
        ew = MM.elsewhere("ws", {}, "prev", marked_faces=marked)
        assert ew["said"] == "The mesh went from 19,005 to 27,232 elements." and not ew["moved"], marked


def test_the_rest_moving_away_from_the_marks_is_said_with_its_sizes(monkeypatch):
    _two(monkeypatch, (19005, 27232), {("prev", "Face_46"): 1.8, ("ws", "Face_46"): 1.2})
    ew = MM.elsewhere("ws", {}, "prev", marked_faces=["Face_31"])
    assert ew["moved"] and ew["said"] == ("Elsewhere: away from the marks the mesh got finer, about 1.8 mm -> 1.2 mm. "
                                          "The mesh went from 19,005 to 27,232 elements.")


def test_a_feature_next_to_the_mark_is_not_elsewhere(monkeypatch):
    _two(monkeypatch, (1000, 1000), {("prev", "Face_32"): 2.0, ("ws", "Face_32"): 1.0,
                                     ("prev", "Face_46"): 2.0, ("ws", "Face_46"): 2.0})
    plan = {"zones": [{"kind": "fillet", "faces": ["Face_32"]}]}
    ew = MM.elsewhere("ws", plan, "prev", marked_faces=["Face_31"])
    assert not ew["moved"] and "round edges" not in ew["said"]


def test_on_a_real_mesh_the_faces_away_from_the_mark_are_found_and_measured(tmp_path):
    """The real surface() carries what the rule needs (node rows shared along common edges): a box meshed twice, the
    second time finer on Face_1 only - Face_1's four neighbours are next to the mark, the opposite face is away from
    it, and the line says no change was measured there, never "the mesh got finer"."""
    import pytest
    gmsh = pytest.importorskip("gmsh")
    for name, fine in (("prev", False), ("now", True)):
        (tmp_path / name).mkdir()
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.model.add("box")
            gmsh.model.occ.addBox(0, 0, 0, 0.02, 0.01, 0.01)
            gmsh.model.occ.synchronize()
            gmsh.option.setNumber("Mesh.MeshSizeMax", 0.002)
            if fine:
                f = gmsh.model.mesh.field.add("Constant")
                gmsh.model.mesh.field.setNumbers(f, "SurfacesList", [1])
                gmsh.model.mesh.field.setNumber(f, "VIn", 0.0007)
                gmsh.model.mesh.field.setNumber(f, "VOut", 0.002)
                gmsh.model.mesh.field.setAsBackgroundMesh(f)
            gmsh.model.mesh.generate(3)
            gmsh.write(str(tmp_path / name / MM.MESH))
        finally:
            gmsh.finalize()
    s0, s1 = MM.surface(tmp_path / "prev"), MM.surface(tmp_path / "now")
    assert MM.away_faces(s0, s1, ["Face_1"]) == ["Face_2"]
    ew = MM.elsewhere(tmp_path / "now", {"zones": []}, tmp_path / "prev", ["Face_1"])
    assert ew["elements"][1] > 1.5 * ew["elements"][0]                       # the count rose with the marked face
    assert not ew["moved"] and ew["said"].startswith("Elsewhere: no change measured - the rest of the surface kept")
