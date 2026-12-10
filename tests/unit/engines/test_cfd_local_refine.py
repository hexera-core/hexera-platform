"""AIVOL-6: the local refinement's cell picking, the frozen check and checkMesh's verdict, on small hex grids."""
from __future__ import annotations

import numpy as np
import pytest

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


def test_a_box_picks_its_hexes_and_keeps_off_the_layer_cells(monkeypatch):
    v = hex_grid(np.arange(9.0), np.arange(9.0), np.arange(9.0))
    region = {"box": [[2, 2, 2], [6, 6, 6]]}
    assert len(LR.region_cells(v, region)) == 4 ** 3
    cells, why = LR.pick_cells(v, region, aspect=np.ones(v.n_cells))
    assert len(cells) == 64 and why["hexes"] == 64 and why["other_shapes"] == 0
    asp = np.ones(v.n_cells)
    asp[LR.region_cells(v, {"box": [[0, 0, 0], [8, 8, 2.6]]})] = 10.0           # a layer under the box's floor
    cells, why = LR.pick_cells(v, region, aspect=asp)
    _vol, cc = v.cell_geometry
    assert len(cells) and cc[cells, 2].min() > 2.6 and why["layer_cells"] == 16  # never a layer cell
    monkeypatch.setattr(LR, "BUFFER_RINGS", 1)
    cells, why = LR.pick_cells(v, region, aspect=asp)
    assert len(cells) and cc[cells, 2].min() > 3.0 and why["buffer_ring"] > 0    # with a ring kept above it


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


def _as_mesh(s: LR.Split, patches_from: VolumeMesh) -> VolumeMesh:
    n = int(s.base[-1] + s.nchild[-1])
    m = {"points": s.points, "verts": s.verts, "start": np.r_[0, np.cumsum(s.size)[:-1]], "size": s.size,
         "owner": s.owner, "neighbour": s.neighbour, "n_cells": n}
    pats = [{"name": p["name"], "start": p["start"], "n": p["n"], "type": "wall"} for p in s.patches]
    return VolumeMesh(kind="cfd", m=m, patches=pats, source="split")


def _closed_and_upper(v: VolumeMesh) -> float:
    """The worst open-cell share (|sum of outward face areas| / cell surface), after checking OpenFOAM's face order."""
    own, nei = v.m["owner"], v.m["neighbour"]
    assert (own[: len(nei)] < nei).all()
    key = own[: len(nei)].astype(np.int64) * (v.n_cells + 1) + nei
    assert (np.diff(key) > 0).all()                                     # upper-triangular order, no repeated pair
    P, V, st, sz = v.m["points"], v.m["verts"], v.m["start"], v.m["size"]
    S = np.zeros((v.n_cells, 3))
    A = np.zeros(v.n_cells)
    for f in range(len(own)):
        q = P[V[st[f]: st[f] + sz[f]]]
        a = 0.5 * np.cross(q, np.roll(q, -1, axis=0)).sum(axis=0)
        S[own[f]] += a
        A[own[f]] += np.linalg.norm(a)
        if f < len(nei):
            S[nei[f]] -= a
            A[nei[f]] += np.linalg.norm(a)
    for p in v.patches:                                                 # the patches tile the boundary faces
        assert p["start"] >= len(nei)
    return float((np.linalg.norm(S, axis=1) / A).max())


def test_split_hexes_1_to_8_with_nothing_outside_moved():
    v = hex_grid(np.arange(7.0), np.arange(6.0), np.arange(5.0))
    cells, _why = LR.pick_cells(v, {"box": [[1, 1, 0], [4, 3, 2]]}, aspect=np.ones(v.n_cells))
    assert len(cells) == 3 * 2 * 2
    s = LR.split_cells(v, cells)
    w = _as_mesh(s, v)
    assert w.n_cells == v.n_cells + 7 * len(cells)
    assert _closed_and_upper(w) < 1e-12
    vol0, _ = v.cell_geometry
    vol1, _ = w.cell_geometry
    assert (vol1 > 0).all() and abs(vol1.sum() - vol0.sum()) < 1e-9
    assert np.allclose(vol1[s.base[cells][:, None] + np.arange(8)], 0.125)          # 8 equal children
    assert LR.frozen_check(v, w, cells)[2] == 0
    assert len(s.edge_ring) > 0                                         # neighbours took split faces
    assert sum(p["n"] for p in s.patches) == len(s.owner) - len(s.neighbour)
    # a whole patch face under a split cell became 4
    assert sum(p["n"] for p in w.patches) == sum(p["n"] for p in v.patches) + 3 * (3 * 2)


def _tet_box(n=4, seed=0):
    """A 6 mm cube of n^3 cubes, each cut into 6 tetrahedra along its main diagonal (Kuhn), inner points jittered."""
    from itertools import permutations
    g = np.stack(np.meshgrid(*(np.linspace(0, 6, n + 1),) * 3, indexing="ij"), axis=-1).reshape(-1, 3)
    rng = np.random.default_rng(seed)
    inner = np.all((g > 0) & (g < 6), axis=1)
    g[inner] += rng.uniform(-0.2, 0.2, (int(inner.sum()), 3))

    def pid(i, j, k):
        return (i * (n + 1) + j) * (n + 1) + k
    tets = []
    for i in range(n):
        for j in range(n):
            for k in range(n):
                for perm in permutations(range(3)):
                    c = [i, j, k]
                    q = [pid(*c)]
                    for ax in perm:
                        c[ax] += 1
                        q.append(pid(*c))
                    tets.append(q)
    from meshpipeline.engines.volume_ai_mesh import from_tets
    v = from_tets(g, np.array(tets))
    v.kind = "cfd"
    return v


@pytest.mark.parametrize("conforming", [False, True])
def test_split_tets_1_to_8_with_nothing_outside_moved(conforming):
    v = _tet_box()
    region = {"box": [[1.5, 1.5, 1.5], [4.5, 4.5, 4.5]]}
    cells, why = LR.pick_cells(v, region, aspect=np.ones(v.n_cells))
    assert len(cells) and why["tets_prisms"] == why["in_region"]
    s = LR.split_cells(v, cells, conforming=conforming)
    w = _as_mesh(s, v)
    assert w.n_cells == int(s.nchild.sum())
    assert _closed_and_upper(w) < 1e-9
    vol0, _ = v.cell_geometry
    vol1, _ = w.cell_geometry
    assert (vol1 > 0).all() and abs(vol1.sum() - vol0.sum()) < 1e-8 * vol0.sum()
    kids = vol1[s.base[s.red][:, None] + np.arange(8)]
    assert np.allclose(kids.sum(axis=1), vol0[s.red])                   # the children fill the parent
    assert set(cells.tolist()) <= set(s.red.tolist())
    moved = np.r_[s.red, s.green]
    assert LR.changed_elsewhere(v, w, moved, s.edge_ring, s.base, np.zeros(v.n_cells, bool))[:2] == (0, 0)
    if conforming:
        assert len(s.green) and len(s.red) == len(cells) and LR.tet_cells(w).all()
        # an off-centre box: some neighbours get two split edges that share no face - cut as a star
        c2, _ = LR.pick_cells(v, {"box": [[0, 0, 0], [2.6, 3.1, 2.2]]}, aspect=np.ones(v.n_cells))
        s2 = LR.split_cells(v, c2, conforming=True)
        w3 = _as_mesh(s2, v)
        assert len(s2.star) and LR.tet_cells(w3).all() and _closed_and_upper(w3) < 1e-9
        assert LR.green_fill(v, w3, s2.green, s2.base, s2.nchild) < 1e-9                   # no hanging face: every cell a tetrahedron
        assert LR.green_fill(v, w, s.green, s.base, s.nchild) < 1e-9
    else:
        assert not len(s.green) and len(s.red) == len(cells) and not LR.tet_cells(w).all()
    # refining the whole box (wall faces split too) still closes
    allc = np.arange(v.n_cells)
    w2 = _as_mesh(LR.split_cells(v, allc, conforming=conforming), v)
    assert _closed_and_upper(w2) < 1e-9 and w2.n_cells == 8 * v.n_cells


def assemble(P, cells) -> VolumeMesh:
    """An OpenFOAM-ordered mesh from cells given as outward faces (point-id lists); unmatched faces -> patch "wall"."""
    seen: dict = {}
    for c, faces in enumerate(cells):
        for f in faces:
            seen.setdefault(tuple(sorted(f)), []).append((c, list(f)))
    inner, bnd = [], []
    for lst in seen.values():
        if len(lst) == 2:
            (a, fa), (b, _fb) = sorted(lst)
            inner.append((a, b, fa))
        else:
            bnd.append((lst[0][0], lst[0][1]))
    inner.sort(key=lambda t: (t[0], t[1]))
    bnd.sort()
    faces = [f for _a, _b, f in inner] + [f for _c, f in bnd]
    size = np.array([len(f) for f in faces])
    m = {"points": np.asarray(P, float), "verts": np.array([x for f in faces for x in f]),
         "start": np.r_[0, np.cumsum(size)[:-1]], "size": size,
         "owner": np.array([a for a, _b, _f in inner] + [c for c, _f in bnd]),
         "neighbour": np.array([b for _a, b, _f in inner]), "n_cells": len(cells)}
    return VolumeMesh(kind="cfd", m=m, patches=[{"name": "wall", "start": len(inner), "n": len(bnd), "type": "wall"}],
                      source="assembled")


def _prism_slab(n=4, nz=3):
    """An n x n square of right triangles (each square cut in 2), extruded nz layers of 1 mm; inner points jittered."""
    rng = np.random.default_rng(1)
    xy = np.stack(np.meshgrid(np.arange(n + 1.0), np.arange(n + 1.0), indexing="ij"), -1).reshape(-1, 2)
    inner = np.all((xy > 0) & (xy < n), axis=1)
    xy[inner] += rng.uniform(-0.15, 0.15, (int(inner.sum()), 2))
    P = np.vstack([np.c_[xy, np.full(len(xy), float(k))] for k in range(nz + 1)])
    npl = len(xy)
    tris = []
    for i in range(n):
        for j in range(n):
            a, b, c, d = i * (n + 1) + j, (i + 1) * (n + 1) + j, (i + 1) * (n + 1) + j + 1, i * (n + 1) + j + 1
            tris += [(a, b, c), (a, c, d)]                                         # counter-clockwise seen from +z
    cells = []
    for k in range(nz):
        for a, b, c in tris:
            lo = [a + k * npl, b + k * npl, c + k * npl]
            hi = [x + npl for x in lo]
            faces = [lo[::-1], hi] + [[lo[t], lo[(t + 1) % 3], hi[(t + 1) % 3], hi[t]] for t in range(3)]
            cells.append(faces)
    return assemble(P, cells)


def test_split_prisms_1_to_8_and_a_prism_next_to_split_tets():
    v = _prism_slab()
    assert LR.prism_cells(v).all()
    assert _closed_and_upper(v) < 1e-12
    cells, why = LR.pick_cells(v, {"box": [[0.9, 0.9, 0.9], [3.1, 3.1, 2.1]]}, aspect=np.ones(v.n_cells))
    assert len(cells) and why["tets_prisms"] == why["in_region"]
    s = LR.split_cells(v, cells)
    w = _as_mesh(s, v)
    assert w.n_cells == v.n_cells + 7 * len(cells) and _closed_and_upper(w) < 1e-9
    vol0, _ = v.cell_geometry
    vol1, _ = w.cell_geometry
    assert (vol1 > 0).all() and abs(vol1.sum() - vol0.sum()) < 1e-9 * vol0.sum()
    kids = vol1[s.base[cells][:, None] + np.arange(8)]
    assert np.allclose(kids.sum(axis=1), vol0[cells])
    none = np.zeros(v.n_cells, bool)
    elsewhere, ring_changed, _same, _shift = LR.changed_elsewhere(v, w, cells, s.edge_ring, s.base, none)
    assert elsewhere == 0 and ring_changed == 0 and len(s.edge_ring)
    # everything at once, wall faces too
    w2 = _as_mesh(LR.split_cells(v, np.arange(v.n_cells)), v)
    assert _closed_and_upper(w2) < 1e-9 and w2.n_cells == 8 * v.n_cells


def test_changed_elsewhere_counts_a_moved_far_cell_but_not_the_ring():
    v = _tet_box()
    cells, _why = LR.pick_cells(v, {"box": [[2.5, 2.5, 2.5], [3.5, 3.5, 3.5]]}, aspect=np.ones(v.n_cells))
    s = LR.split_cells(v, cells)
    w = _as_mesh(s, v)
    none = np.zeros(v.n_cells, bool)
    cells = np.r_[s.red, s.green]
    assert LR.changed_elsewhere(v, w, cells, s.edge_ring, s.base, none)[:2] == (0, 0)
    corner = int(np.argmin(np.linalg.norm(w.points, axis=1)))                # the (0,0,0) corner: far from the box
    w.m["points"] = w.points.copy()
    w.m["points"][corner] += 0.05
    w.__dict__.pop("cell_geometry", None)
    far, ring_changed, _same, _shift = LR.changed_elsewhere(v, w, cells, s.edge_ring, s.base, none)
    assert far > 0 and ring_changed == 0


def test_checkmesh_with_an_error_gives_no_verdict():
    got = LR.parse_check("Create time\n\n--> FOAM FATAL IO ERROR: \ncannot find file \"system/fvSchemes\"\nfile: x\n", 1)
    assert got["failed"] is None and "FOAM FATAL" in got["error"] and got["error"].startswith("exit 1")


def test_write_split_and_read_back(tmp_path):
    from meshpipeline.engines.volume_ai_mesh import from_polymesh
    v = hex_grid(np.arange(4.0), np.arange(4.0), np.arange(4.0))
    src = tmp_path / "src"
    (src / "constant" / "polyMesh").mkdir(parents=True)
    blocks = "".join(f"    {p['name']}\n    {{\n        type            wall;\n        inGroups        List<word> 1(wall);"
                     f"\n        nFaces          {p['n']};\n        startFace       {p['start']};\n    }}\n"
                     for p in v.patches)
    (src / "constant" / "polyMesh" / "boundary").write_text(
        "FoamFile\n{\n    version 2.0;\n    format ascii;\n    class polyBoundaryMesh;\n    object boundary;\n}\n\n"
        f"{len(v.patches)}\n(\n{blocks})\n")
    (src / "constant" / "polyMesh" / "layerCells.json").write_text('{"first": 20, "count": 7, "samples": {"21": [0]}}')
    cells = np.array([0, 13])
    s = LR.split_cells(v, cells)
    LR.write_split(src, tmp_path / "out", s, unit_mm=1000.0)
    w = from_polymesh(tmp_path / "out", unit_mm=1000.0)
    assert w is not None and w.n_cells == v.n_cells + 14
    assert [p["n"] for p in w.patches] == [p["n"] for p in s.patches]
    assert np.allclose(w.points, s.points)
    import json
    rec = json.loads((tmp_path / "out" / "constant" / "polyMesh" / "layerCells.json").read_text())
    assert rec["first"] == 34 and "35" in rec["samples"]


def test_refine_never_raises(tmp_path):
    r = LR.refine(tmp_path / "missing", {"box": [[0, 0, 0], [1, 1, 1]]}, tmp_path / "out", lambda c, d: (0, ""))
    assert r.ok is False and r.note


def test_the_keep_rule():
    ok = {"failed": 0, "severe_non_ortho_faces": 0, "non_ortho_max": 61.9, "skewness_max": 2.2}
    assert LR.keep_verdict(ok, dict(ok, non_ortho_max=69.2), changed_beyond=0, measure_before=3, measure_after=5)[0]
    keep, why = LR.keep_verdict(ok, dict(ok, non_ortho_max=73.6, severe_non_ortho_faces=4), changed_beyond=0)
    assert not keep and len(why) == 2                                   # more faces over 70, and past 70
    hot = dict(ok, non_ortho_max=75.7, severe_non_ortho_faces=3)
    assert not LR.keep_verdict(hot, dict(hot, non_ortho_max=78.3), changed_beyond=0)[0]
    assert not LR.keep_verdict(ok, dict(ok, skewness_max=4.5), changed_beyond=0)[0]
    assert not LR.keep_verdict(ok, ok, changed_beyond=2)[0]
    assert not LR.keep_verdict(ok, ok, changed_beyond=0, measure_before=3, measure_after=3)[0]
    assert not LR.keep_verdict({"failed": None}, ok, changed_beyond=0)[0]
    t = "*Number of severely non-orthogonal (> 70 degrees) faces: 12.\n    Mesh non-orthogonality Max: 74.1 average: 9\n"
    got = LR.parse_check(t + "Mesh OK.\n")
    assert got["severe_non_ortho_faces"] == 12 and got["failed"] == 0


def test_refill_a_tet_box_finer_with_nothing_outside_touched():
    from meshpipeline.engines import cfd_local_refill as RF
    v = _tet_box(n=8)
    region = {"box": [[1.1, 1.1, 1.1], [4.9, 4.9, 4.9]]}
    cut, why = RF.pick_cut(v, region, np.zeros(v.n_cells, bool))
    assert len(cut) and why["tidy_ok"]
    got = RF.refill_mesh(v, cut, factor=0.5)
    assert got is not None
    s, new = got
    w = _as_mesh_n(s)
    assert _closed_and_upper(w) < 1e-9 and LR.tet_cells(w).all()
    vol0, _ = v.cell_geometry
    vol1, _ = w.cell_geometry
    assert (vol1 > 0).all() and abs(vol1.sum() - vol0.sum()) < 1e-9 * vol0.sum()
    assert len(new) > 3 * len(cut)                                       # finer
    assert np.median(vol1[new]) < 0.3 * np.median(vol0[cut])
    kept = np.flatnonzero(s.base >= 0)
    assert np.allclose(vol1[s.base[kept]], vol0[kept], rtol=1e-12)        # every cell outside exactly as it was
    assert sum(p["n"] for p in s.patches) == sum(p["n"] for p in v.patches)  # the wall faces kept


def _as_mesh_n(s: LR.Split) -> VolumeMesh:
    m = {"points": s.points, "verts": s.verts, "start": np.r_[0, np.cumsum(s.size)[:-1]], "size": s.size,
         "owner": s.owner, "neighbour": s.neighbour, "n_cells": s.n_cells}
    pats = [{"name": p["name"], "start": p["start"], "n": p["n"], "type": "wall"} for p in s.patches]
    return VolumeMesh(kind="cfd", m=m, patches=pats, source="refill")
