# Responsibility: Verify RUN-17: the per-cell measures give the same figures a block of faces at a time as all at once, hold their memory under a bound that scales to the one-job limit, read cfMesh's padded neighbour list, and refuse - in words, never by crashing - a mesh whose working set would pass the share of the machine they may use.
# Boundaries: engines/cfd_cell_measures on generated ascii polyMeshes (a sheared, jittered hex grid); no OpenFOAM.
from __future__ import annotations

import tracemalloc
from pathlib import Path

import numpy as np
import pytest

from meshpipeline.engines import cfd_cell_measures as CM


def _grid(case: Path, n: tuple[int, int, int], *, jitter: float = 0.0, pad_neighbour: bool = False,
          note: bool = True) -> int:
    """A hex grid of n cells as an ascii polyMesh (internal faces in owner order, then the boundary), the points
    sheared and jittered so every figure is non-trivial. Returns the cell count."""
    nx, ny, nz = n
    pm = case / "constant" / "polyMesh"
    pm.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(1)
    I, J, K = np.meshgrid(np.arange(nx + 1), np.arange(ny + 1), np.arange(nz + 1), indexing="ij")
    pid = lambda i, j, k: (i * (ny + 1) + j) * (nz + 1) + k  # noqa: E731
    P = np.stack([I + 0.3 * J, J, K + 0.1 * I], -1).reshape(-1, 3).astype(float)
    P += jitter * rng.uniform(-1, 1, P.shape)
    cid = lambda i, j, k: (i * ny + j) * nz + k  # noqa: E731
    faces, owner, nei = [], [], []
    ii, jj, kk = np.meshgrid(np.arange(nx), np.arange(ny), np.arange(nz), indexing="ij")
    ii, jj, kk = ii.ravel(), jj.ravel(), kk.ravel()
    # internal faces: +x, +y, +z neighbours
    blocks = []
    for (di, dj, dk), quad in (((1, 0, 0), lambda i, j, k: [pid(i + 1, j, k), pid(i + 1, j + 1, k), pid(i + 1, j + 1, k + 1), pid(i + 1, j, k + 1)]),
                               ((0, 1, 0), lambda i, j, k: [pid(i, j + 1, k), pid(i, j + 1, k + 1), pid(i + 1, j + 1, k + 1), pid(i + 1, j + 1, k)]),
                               ((0, 0, 1), lambda i, j, k: [pid(i, j, k + 1), pid(i + 1, j, k + 1), pid(i + 1, j + 1, k + 1), pid(i, j + 1, k + 1)])):
        m = (ii + di < nx) & (jj + dj < ny) & (kk + dk < nz)
        i, j, k = ii[m], jj[m], kk[m]
        blocks.append((cid(i, j, k), cid(i + di, j + dj, k + dk), np.stack(quad(i, j, k), 1)))
    o = np.concatenate([b[0] for b in blocks])
    nb = np.concatenate([b[1] for b in blocks])
    f = np.concatenate([b[2] for b in blocks])
    order = np.lexsort((nb, o))
    o, nb, f = o[order], nb[order], f[order]
    bo, bf = [], []
    for axis, hi, quad_lo, quad_hi in (
            (0, nx, lambda i, j, k: [pid(i, j, k), pid(i, j, k + 1), pid(i, j + 1, k + 1), pid(i, j + 1, k)],
             lambda i, j, k: [pid(i + 1, j, k), pid(i + 1, j + 1, k), pid(i + 1, j + 1, k + 1), pid(i + 1, j, k + 1)]),
            (1, ny, lambda i, j, k: [pid(i, j, k), pid(i + 1, j, k), pid(i + 1, j, k + 1), pid(i, j, k + 1)],
             lambda i, j, k: [pid(i, j + 1, k), pid(i, j + 1, k + 1), pid(i + 1, j + 1, k + 1), pid(i + 1, j + 1, k)]),
            (2, nz, lambda i, j, k: [pid(i, j, k), pid(i, j + 1, k), pid(i + 1, j + 1, k), pid(i + 1, j, k)],
             lambda i, j, k: [pid(i, j, k + 1), pid(i + 1, j, k + 1), pid(i + 1, j + 1, k + 1), pid(i, j + 1, k + 1)])):
        c = (ii, jj, kk)[axis]
        lo, up = c == 0, c == hi - 1
        bo += [cid(ii[lo], jj[lo], kk[lo]), cid(ii[up], jj[up], kk[up])]
        bf += [np.stack(quad_lo(ii[lo], jj[lo], kk[lo]), 1), np.stack(quad_hi(ii[up], jj[up], kk[up]), 1)]
    own = np.r_[o, np.concatenate(bo)]
    F = np.r_[f, np.concatenate(bf)]
    ncell = nx * ny * nz
    head = "FoamFile\n{{ version 2.0; format ascii; class {c}; {note}object {o}; }}\n"
    nt = (f'note "nPoints:{len(P)}  nCells:{ncell}  nFaces:{len(F)}  nInternalFaces:{len(nb)}"; ' if note else "")

    def write(name, cls, rows):
        with open(pm / name, "w") as fh:
            fh.write(head.format(c=cls, o=name, note=nt if name == "owner" else "") + f"\n{len(rows)}\n(\n")
            fh.write("\n".join(rows) + "\n)\n")
    write("points", "vectorField", [f"({x:.12g} {y:.12g} {z:.12g})" for x, y, z in P])
    write("faces", "faceList", [f"4({a} {b} {c} {d})" for a, b, c, d in F])
    write("owner", "labelList", [str(x) for x in own])
    nbs = list(map(str, nb)) + (["-1"] * (len(F) - len(nb)) if pad_neighbour else [])
    write("neighbour", "labelList", nbs)
    return ncell


def test_the_figures_are_the_same_a_block_at_a_time_as_all_at_once(tmp_path, monkeypatch):
    _grid(tmp_path, (9, 7, 5), jitter=0.12)
    whole = CM.measure(tmp_path)
    monkeypatch.setattr(CM, "FACE_BLOCK", 37)          # many blocks, one straddling the internal/boundary seam
    blocks = CM.measure(tmp_path)
    assert whole is not None and blocks is not None and whole["n_cells"] == blocks["n_cells"] == 315
    for k in ("non_orthogonality", "skewness", "aspect_ratio", "determinant", "min_volume", "orthogonal_quality"):
        assert np.allclose(whole[k], blocks[k], rtol=1e-10, atol=1e-12), k
    assert CM.worst_of(whole)["non_orthogonality"] > 10.0     # the shear and jitter are measured, not zero


def test_cfmesh_s_padded_neighbour_list_is_read(tmp_path):
    _grid(tmp_path / "a", (6, 5, 4), jitter=0.1)
    _grid(tmp_path / "b", (6, 5, 4), jitter=0.1, pad_neighbour=True)
    fa, fb = CM.measure(tmp_path / "a"), CM.measure(tmp_path / "b")
    assert fb is not None, "a neighbour list with -1 for the boundary faces was silently not measured"
    assert np.allclose(fa["skewness"], fb["skewness"]) and np.allclose(fa["non_orthogonality"], fb["non_orthogonality"])


def test_the_working_set_stays_under_its_bound_and_scales_to_the_job_limit(tmp_path):
    n = _grid(tmp_path, (100, 100, 100), jitter=0.05)
    c = CM.counts(tmp_path)
    assert c == {"points": 101 ** 3, "cells": n, "faces": c["faces"], "internal": c["internal"]}
    tracemalloc.start()
    f = CM.measure(tmp_path)
    _cur, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert f is not None and f["n_cells"] == n
    est = CM.working_set(points=c["points"], cells=n, faces=c["faces"], face_verts=4 * c["faces"])
    assert peak <= est, f"peak {peak / 2**20:.0f} MiB over the estimate {est / 2**20:.0f} MiB"
    per_cell = (peak - CM.BLOCK_BYTES) / n
    assert per_cell < 300, f"{per_cell:.0f} bytes a cell"
    # at the 8 M one-job limit (hex-dominant: about 3 faces and 1.1 points a cell) the estimate is under 2.5 GB
    assert CM.working_set(points=8_800_000, cells=8_000_000, faces=24_000_000, face_verts=96_000_000) < 2.5 * 2**30


def test_a_mesh_past_the_memory_it_may_use_is_said_not_measured(tmp_path, monkeypatch, caplog):
    _grid(tmp_path, (6, 5, 4))
    monkeypatch.setattr(CM, "_limit_bytes", lambda: 64 << 20)       # a 64 MB machine
    ok, why = CM.fits(tmp_path)
    assert not ok and "not measured cell by cell" in why and "RUN-17" in why
    import logging
    with caplog.at_level(logging.WARNING):
        assert CM.measure(tmp_path) is None
    assert "not measured cell by cell" in caplog.text
    monkeypatch.setattr(CM, "_limit_bytes", lambda: 16 << 30)
    assert CM.measure(tmp_path) is not None


def test_a_mesh_with_no_note_is_judged_on_its_lists_own_counts(tmp_path, monkeypatch):
    # cfMesh writes no note in the owner file: the faces and points are counted from the lists' heads, the cells
    # taken high (faces / 2.5), so the estimate errs on the side of not measuring
    _grid(tmp_path, (4, 4, 4), note=False)
    c = CM.counts(tmp_path)
    assert c["estimated"] and c["points"] == 125 and c["faces"] == 240 and c["cells"] == 96
    assert CM.fits(tmp_path) == (True, "") and CM.measure(tmp_path)["n_cells"] == 64
    monkeypatch.setattr(CM, "_limit_bytes", lambda: 1 << 20)
    assert CM.measure(tmp_path) is None


def test_the_layer_census_does_not_walk_a_mesh_past_its_share_of_memory(tmp_path, monkeypatch):
    from meshpipeline.engines import layer_census as LC
    _grid(tmp_path, (4, 4, 4))
    (tmp_path / "constant" / "polyMesh" / "boundary").write_text(
        "FoamFile\n{ version 2.0; format ascii; class polyBoundaryMesh; object boundary; }\n1\n(\n"
        "body { type wall; nFaces 96; startFace 144; }\n)\n")
    monkeypatch.setattr(CM, "_limit_bytes", lambda: 64 << 10)
    mesh, why = LC._read_mesh(tmp_path / "constant" / "polyMesh")
    assert mesh is None and why.startswith("not walked") and "RUN-17" in why


@pytest.mark.parametrize("cells", [6_500_000])
def test_a_mesh_past_max_cells_is_not_read(tmp_path, cells, monkeypatch):
    _grid(tmp_path, (3, 3, 3))
    monkeypatch.setattr(CM, "counts", lambda case, region=None: {"points": 1, "cells": cells, "faces": 1, "internal": 0})
    monkeypatch.setattr(CM, "MAX_CELLS", 6_000_000)
    monkeypatch.setattr(CM, "read", lambda *a, **k: pytest.fail("read past MAX_CELLS"))
    assert CM.measure(tmp_path) is None
