"""AIVOL-6: the local refinement's cell picking, the frozen check and checkMesh's verdict, on small hex grids."""
from __future__ import annotations

import numpy as np

from meshpipeline.engines import cfd_local_refine as LR
from meshpipeline.engines.volume_ai_mesh import VolumeMesh


def hex_grid(xs, ys, zs) -> VolumeMesh:
    """A structured hexahedral flow mesh (mm), OpenFOAM face order: internal faces (owner < neighbour, area from
    owner to neighbour) then one wall patch per side."""
    xs, ys, zs = (np.asarray(a, float) for a in (xs, ys, zs))
    nx, ny, nz = len(xs) - 1, len(ys) - 1, len(zs) - 1
    P = np.stack(np.meshgrid(xs, ys, zs, indexing="ij"), axis=-1).reshape(-1, 3)

    def p(i, j, k):
        return (i * (ny + 1) + j) * (nz + 1) + k

    def c(i, j, k):
        return (i * ny + j) * nz + k
    inner, bnd = [], {n: [] for n in ("xlo", "xhi", "ylo", "yhi", "zlo", "zhi")}
    for i in range(nx + 1):
        for j in range(ny):
            for k in range(nz):
                q = [p(i, j, k), p(i, j + 1, k), p(i, j + 1, k + 1), p(i, j, k + 1)]      # normal +x
                if 0 < i < nx:
                    inner.append((c(i - 1, j, k), c(i, j, k), q))
                elif i == 0:
                    bnd["xlo"].append((c(0, j, k), q[::-1]))
                else:
                    bnd["xhi"].append((c(nx - 1, j, k), q))
    for j in range(ny + 1):
        for k in range(nz):
            for i in range(nx):
                q = [p(i, j, k), p(i, j, k + 1), p(i + 1, j, k + 1), p(i + 1, j, k)]      # normal +y
                if 0 < j < ny:
                    inner.append((c(i, j - 1, k), c(i, j, k), q))
                elif j == 0:
                    bnd["ylo"].append((c(i, 0, k), q[::-1]))
                else:
                    bnd["yhi"].append((c(i, ny - 1, k), q))
    for k in range(nz + 1):
        for i in range(nx):
            for j in range(ny):
                q = [p(i, j, k), p(i + 1, j, k), p(i + 1, j + 1, k), p(i, j + 1, k)]      # normal +z
                if 0 < k < nz:
                    inner.append((c(i, j, k - 1), c(i, j, k), q))
                elif k == 0:
                    bnd["zlo"].append((c(i, j, 0), q[::-1]))
                else:
                    bnd["zhi"].append((c(i, j, nz - 1), q))
    inner.sort(key=lambda t: (t[0], t[1]))
    faces = [q for _o, _n, q in inner]
    owner = [o for o, _n, _q in inner]
    nei = [n for _o, n, _q in inner]
    patches = []
    for name, lst in bnd.items():
        patches.append({"name": name, "start": len(faces), "n": len(lst), "type": "wall"})
        faces += [q for _o, q in lst]
        owner += [o for o, _q in lst]
    size = np.full(len(faces), 4)
    m = {"points": P, "verts": np.asarray(faces).ravel(), "start": np.arange(len(faces)) * 4, "size": size,
         "owner": np.asarray(owner), "neighbour": np.asarray(nei), "n_cells": nx * ny * nz}
    return VolumeMesh(kind="cfd", m=m, patches=patches, source="grid")


def test_a_box_picks_its_hexes_and_keeps_off_the_layer_cells():
    v = hex_grid(np.arange(9.0), np.arange(9.0), np.arange(9.0))
    region = {"box": [[2, 2, 2], [6, 6, 6]]}
    assert len(LR.region_cells(v, region)) == 4 ** 3
    cells, why = LR.pick_cells(v, region, aspect=np.ones(v.n_cells))
    assert len(cells) == 64 and why["not_a_plain_hex"] == 0
    asp = np.ones(v.n_cells)
    asp[LR.region_cells(v, {"box": [[0, 0, 0], [8, 8, 2.6]]})] = 10.0           # a layer under the box's floor
    cells, why = LR.pick_cells(v, region, aspect=asp)
    _vol, cc = v.cell_geometry
    assert len(cells) and cc[cells, 2].min() > 3.0                                # a ring above the layer kept
    assert why["buffer_ring"] > 0


def test_near_a_patch_and_the_2to1_rule(monkeypatch):
    # a structured grid's "2 mm" cells are 2 x 1 x 1 mm (cube root 1.26 mm); an octree's are cubes
    monkeypatch.setattr(LR, "STEP_OVER", 1.2)
    xs = np.r_[np.arange(0, 4.0, 1.0), np.arange(4.0, 13.0, 2.0)]                # 1 mm cells, then 2 mm
    v = hex_grid(xs, np.arange(0, 5.0, 1.0), np.arange(0, 5.0, 1.0))
    near = LR.region_cells(v, {"patch": "xlo", "distance_mm": 1.0})
    _vol, cc = v.cell_geometry
    assert len(near) and cc[near, 0].max() < 1.0
    # a box ending at the 1 -> 2 mm step: the 2 mm neighbours would step 4:1, so they join the set
    cells, why = LR.pick_cells(v, {"box": [[0, 0, 0], [4, 4, 4]]}, aspect=np.ones(v.n_cells))
    assert why["added_for_2to1"] > 0


def test_the_frozen_check_and_checkmesh_words():
    v = hex_grid(np.arange(5.0), np.arange(5.0), np.arange(5.0))
    n_out, same, changed = LR.frozen_check(v, v, np.array([0, 1]))
    assert (n_out, same, changed) == (v.n_cells - 2, v.n_cells - 2, 0)
    w = hex_grid(np.r_[0, 1.5, 2, 3, 4], np.arange(5.0), np.arange(5.0))
    assert LR.frozen_check(v, w, np.zeros(0, np.int64))[2] > 0
    t = "    cells:            1541037\n    Mesh non-orthogonality Max: 69.6 average: 8\n ***High aspect\n" \
        "Failed 1 mesh checks.\n"
    got = LR.parse_check(t)
    assert got["failed"] == 1 and got["cells"] == 1541037 and got["non_ortho_max"] == 69.6
    assert LR.parse_check("Mesh OK.\n")["failed"] == 0


def test_the_cell_set_file(tmp_path):
    p = LR.write_cell_set(tmp_path, np.array([3, 1, 2]))
    text = p.read_text()
    assert "class cellSet;" in text and "3\n(\n3\n1\n2\n)" in text


def test_refine_never_raises(tmp_path):
    r = LR.refine(tmp_path / "missing", {"box": [[0, 0, 0], [1, 1, 1]]}, tmp_path / "out", lambda c, d: (0, ""))
    assert r.ok is False and r.note
