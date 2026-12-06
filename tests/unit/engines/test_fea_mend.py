# Responsibility: Verify LAD-fea-19 (engines/fea_mend.py): a mesh valid but for a few flat or inside-out tetrahedra is mended where they are - its surface untouched, every element valid after - and a mesh with them everywhere is left for a new pass; the ladder's pass record says what was mended and why a pass was retried.
# Boundaries: gmsh meshes of small boxes made here; no CAD file, no fTetWild binary, no driver run.
from __future__ import annotations

import numpy as np
import pytest

gmsh = pytest.importorskip("gmsh")

from meshpipeline.engines import fea_ladder as L  # noqa: E402
from meshpipeline.engines import fea_mend as M  # noqa: E402


@pytest.fixture()
def model():
    gmsh.initialize(interruptible=False)
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("mend_test")
    occ = gmsh.model.occ
    skin = occ.addBox(0, 0, 0, 0.03, 0.03, 0.004)
    ribs = [occ.addBox(0.01 * i - 0.001, 0, 0.004, 0.002, 0.03, 0.006) for i in (1, 2)]
    occ.fuse([(3, skin)], [(3, r) for r in ribs])
    occ.synchronize()
    gmsh.option.setNumber("Mesh.MeshSizeMax", 0.001)
    gmsh.model.mesh.generate(3)
    yield gmsh
    gmsh.finalize()


def _arrays(g):
    tags, xyz, _ = g.model.mesh.getNodes()
    xyz = np.asarray(xyz).reshape(-1, 3)
    idx = np.zeros(int(tags.max()) + 1, dtype=np.int64)
    idx[tags] = np.arange(len(tags))
    etags, nodes = g.model.mesh.getElementsByType(4)
    return xyz, idx[np.asarray(nodes).reshape(-1, 4)], etags


def _flatten(xyz, tets, k, seed=0):
    """`k` inside nodes moved onto (or past) the plane of a face of one of their elements: flat and inside-out ones."""
    rng = np.random.default_rng(seed)
    bnd = np.zeros(len(xyz), bool)
    bnd[np.unique(M._boundary_faces(tets))] = True
    ptr, owner = M._node_tets(tets, len(xyz))
    xyz = xyz.copy()
    for v in rng.choice(np.flatnonzero(~bnd), k, replace=False):
        t = tets[owner[ptr[v]]]
        f = t[M._FACES[int(np.flatnonzero(t == v)[0])]]
        a, b, c = xyz[f]
        n = np.cross(b - a, c - a)
        n /= np.linalg.norm(n)
        xyz[v] -= n * float(np.dot(xyz[v] - a, n)) * (1.0 + rng.choice([0.0, 0.2]))
    return xyz, bnd


def test_the_measure_is_gmshs_own_sicn(model):
    xyz, tets, etags = _arrays(model)
    gq = np.asarray(model.model.mesh.getElementQualities(list(etags), "minSICN"))
    assert np.abs(M.sicn(xyz, tets) - gq).max() < 1e-9


@pytest.mark.parametrize("locked", [False, True])
def test_a_few_flat_elements_are_mended_in_place_and_the_surface_is_untouched(model, locked):
    xyz, tets, _ = _arrays(model)
    bad_xyz, bnd = _flatten(xyz, tets, 12)
    assert (M.sicn(bad_xyz, tets) <= M.FLOOR).sum() > 12
    # locked everywhere: no node may move, so only the local re-mesh can mend
    x2, t2, rec = M.mend(bad_xyz, tets, gmsh=model, locked=np.ones(len(xyz), bool) if locked else None)
    assert rec["mended"] == rec["elements"] and rec["left"] == 0 and not rec.get("widespread")
    assert M.sicn(x2, t2).min() > M.FLOOR
    # the part's surface: the same triangles on the same nodes, at the same places
    before = np.unique(np.sort(M._boundary_faces(tets), axis=1), axis=0)
    after = np.unique(np.sort(M._boundary_faces(t2), axis=1), axis=0)
    assert np.array_equal(before, after) and np.allclose(x2[:len(xyz)][bnd], bad_xyz[bnd])
    # the material kept, and every place named
    assert M._volumes(x2, t2).sum() == pytest.approx(M._volumes(xyz, tets).sum(), rel=1e-9)
    assert rec["places"] and all(len(p["at_mm"]) == 3 for p in rec["places"])
    assert "mended where they were" in M.words(rec)
    # the same input, the same mend (deterministic)
    x3, t3, _ = M.mend(bad_xyz, tets, gmsh=model, locked=np.ones(len(xyz), bool) if locked else None)
    assert np.array_equal(t2, t3) and np.array_equal(x2, x3)


def test_flat_elements_everywhere_are_left_for_a_new_pass(model, monkeypatch):
    xyz, tets, _ = _arrays(model)
    bad_xyz, _ = _flatten(xyz, tets, 12)
    monkeypatch.setattr(M, "MEND_MAX_SHARE", 1e-5)
    x2, t2, rec = M.mend(bad_xyz, tets, gmsh=model)
    assert rec["widespread"] and rec["mended"] == 0 and np.array_equal(t2, tets)
    assert "too many to mend" in L.retry_reason(0, {"cells": 1}, [rec])


def test_gmshs_own_volume_is_mended_and_written_back(model):
    xyz, tets, _ = _arrays(model)
    bad_xyz, bnd = _flatten(xyz, tets, 6, seed=3)
    tags, _c, _p = model.model.mesh.getNodes()
    for t, p in zip(tags.tolist(), bad_xyz, strict=True):
        model.model.mesh.setNode(int(t), p.tolist(), [])
    (vol,) = [t for _d, t in model.model.getEntities(3)]
    recs = M.mend_model(model, [vol], names_of=lambda pts: ["Face_1"] * len(pts))
    assert recs and recs[0]["mended"] == recs[0]["elements"] and recs[0]["places"][0]["face"] == "Face_1"
    etags, _n = model.model.mesh.getElementsByType(4, vol)
    assert min(model.model.mesh.getElementQualities(list(etags), "minSICN")) > M.FLOOR
    # no node left without an element
    used = set(np.asarray(_n).tolist())
    inner, _c, _p = model.model.mesh.getNodes(3, vol, includeBoundary=False)
    assert set(np.asarray(inner).tolist()) <= used


def test_the_pass_record_says_what_was_mended_and_why_a_pass_was_retried():
    q = {"cells": 1000, "min_sicn": 0.2, "fatal": [],
         "fea_mended": [{"mended": 3, "left": 0, "places": [{"at_mm": [1, 2, 3], "elements": 3, "face": "Face_4"}]}]}
    facts = L.pass_facts(1, 0, q, {"estimate": {"elements": 1000}})
    assert facts["valid"] and facts["mended"]["elements"] == 3 and facts["mended"]["places"][0]["face"] == "Face_4"
    assert "retry_reason" not in facts
    bad = L.pass_facts(2, 0, {"cells": 1000, "min_sicn": 0.0, "fatal": ["degenerate elements (SICN <= 0)"]}, {})
    assert not bad["valid"] and bad["retry_reason"] == "degenerate elements (SICN <= 0)"
    assert L.pass_facts(3, 1, {}, {})["retry_reason"].startswith("no mesh came back")
