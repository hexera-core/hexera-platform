"""LAD-cfd-tmp96: one area of a built mesh redone, every cell outside it kept (engines/bodyfit/local_rework.py)."""
from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import pytest

gmsh = pytest.importorskip("gmsh")

from meshpipeline.engines import cfd_cell_measures as CM  # noqa: E402
from meshpipeline.engines.bodyfit import band_mend as BM  # noqa: E402
from meshpipeline.engines.bodyfit import local_rework as LR  # noqa: E402

_BODY = "\n        type {t};\n        nFaces 0;\n        startFace 0;\n    "


def _patches(names_types: list[tuple[str, str]], counts: list[int]) -> list[dict]:
    out, s = [], None
    for (name, t), n in zip(names_types, counts, strict=True):
        out.append({"name": name, "type": t, "body": _BODY.format(t=t), "nFaces": n, "startFace": s})
    return out


def _hex_grid(case: Path, n: int = 8, h_mm: float = 10.0) -> None:
    """n^3 cubes of h_mm (a polyMesh in metres): patch "wall" on z = 0, "far" elsewhere."""
    idx = np.arange((n + 1) ** 3).reshape(n + 1, n + 1, n + 1)        # [i, j, k] -> point
    P = np.stack(np.meshgrid(*(np.arange(n + 1) * h_mm / 1000.0,) * 3, indexing="ij"), axis=-1).reshape(-1, 3)
    cell = np.arange(n ** 3).reshape(n, n, n)
    inner, wall, far = [], [], []
    for i in range(n):
        for j in range(n):
            for k in range(n):
                c = cell[i, j, k]
                # the +x, +y, +z faces of the cube, wound so they point that way
                quads = {(1, 0, 0): [idx[i + 1, j, k], idx[i + 1, j + 1, k], idx[i + 1, j + 1, k + 1], idx[i + 1, j, k + 1]],
                         (0, 1, 0): [idx[i, j + 1, k], idx[i, j + 1, k + 1], idx[i + 1, j + 1, k + 1], idx[i + 1, j + 1, k]],
                         (0, 0, 1): [idx[i, j, k + 1], idx[i + 1, j, k + 1], idx[i + 1, j + 1, k + 1], idx[i, j + 1, k + 1]]}
                for (di, dj, dk), q in quads.items():
                    a, b, cc = i + di, j + dj, k + dk
                    if a < n and b < n and cc < n:
                        inner.append((c, cell[a, b, cc], q))
                    else:
                        far.append((c, q))
                # the -x, -y, -z faces on the domain's edge (pointing out)
                if i == 0:
                    far.append((c, [idx[0, j, k], idx[0, j, k + 1], idx[0, j + 1, k + 1], idx[0, j + 1, k]]))
                if j == 0:
                    far.append((c, [idx[i, 0, k], idx[i + 1, 0, k], idx[i + 1, 0, k + 1], idx[i, 0, k + 1]]))
                if k == 0:
                    wall.append((c, [idx[i, j, 0], idx[i, j + 1, 0], idx[i + 1, j + 1, 0], idx[i + 1, j, 0]]))
    inner.sort(key=lambda r: (r[0], r[1]))
    faces = [r[2] for r in inner] + [r[1] for r in wall] + [r[1] for r in far]
    owner = [r[0] for r in inner] + [r[0] for r in wall] + [r[0] for r in far]
    nb = [r[1] for r in inner]
    pats = _patches([("wall", "wall"), ("far", "patch")], [len(wall), len(far)])
    pats[0]["startFace"], pats[1]["startFace"] = len(inner), len(inner) + len(wall)
    sz = np.full(len(faces), 4)
    M = {"points": P, "verts": np.asarray(faces, np.int64).ravel(), "start": np.arange(len(faces)) * 4, "size": sz,
         "owner": np.asarray(owner), "neighbour": np.asarray(nb), "patches": pats, "n_cells": n ** 3,
         "n_internal": len(nb)}
    pm = case / "constant" / "polyMesh"
    pm.mkdir(parents=True)
    LR.write(pm, M)


def _layered_box(case: Path) -> None:
    """A 40 x 40 x 20 mm box: three prism layers (3 mm) on the floor (patch "wall"), tetrahedra above."""
    from meshpipeline.engines.bodyfit import prism_layers as PL
    gmsh.initialize(["-noenv"], interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        geo = gmsh.model.geo
        p = [geo.addPoint(x, y, 0, 5.0) for x, y in ((0, 0), (40, 0), (40, 40), (0, 40))]
        lines = [geo.addLine(p[i], p[(i + 1) % 4]) for i in range(4)]
        s = geo.addPlaneSurface([geo.addCurveLoop(lines)])
        lay = geo.extrude([(2, s)], 0, 0, 3, numElements=[1, 1, 1], heights=[0.2, 0.5, 1.0], recombine=True)
        geo.extrude([(2, lay[0][1])], 0, 0, 17)
        geo.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", 5.0)
        gmsh.model.mesh.generate(3)
        tag, xyz, _ = gmsh.model.mesh.getNodes()
        P = np.asarray(xyz, float).reshape(-1, 3)
        num = np.full(int(np.max(tag)) + 1, -1, np.int64)
        num[np.asarray(tag, np.int64)] = np.arange(len(tag))
        tets = num[np.asarray(gmsh.model.mesh.getElementsByType(4)[1], np.int64)].reshape(-1, 4)
        prisms = num[np.asarray(gmsh.model.mesh.getElementsByType(6)[1], np.int64)].reshape(-1, 6)
    finally:
        gmsh.finalize()
    pm = case / "constant" / "polyMesh"
    PL.write_polymesh(pm, P, tets, prisms, np.zeros((len(prisms), 3), bool),
                      lambda rows: np.where(np.all(np.abs(P[rows[:, :3], 2]) < 1e-9, axis=1), 0, 1),
                      ["wall", "far"], ["wall", "patch"], scale=1e-3)


def _valid(case: Path) -> dict:
    """The checks checkMesh makes that matter here: every cell closed and positive, every internal face pointing from
    its owner to its neighbour, internal faces in upper-triangular order, no face shared by more than two cells."""
    m = CM.read(case)
    own, nei, P = m["owner"], m["neighbour"], m["points"]
    ni = len(nei)
    vol, cc = CM.volumes_and_centres(m)
    area = np.zeros((len(own), 3))
    for f in range(len(own)):
        v = m["verts"][m["start"][f]:m["start"][f] + m["size"][f]]
        x = P[v]
        area[f] = 0.5 * np.cross(x - x[0], np.roll(x, -1, axis=0) - x[0]).sum(axis=0)
    closed = np.zeros((m["n_cells"], 3))
    np.add.at(closed, own, area)
    np.add.at(closed, nei, -area[:ni])
    scale = np.abs(area).max()
    d = np.einsum("ij,ij->i", area[:ni], cc[nei] - cc[own[:ni]])
    order = np.lexsort((nei, own[:ni]))
    keys = {}
    for f in range(len(own)):
        k = tuple(sorted(m["verts"][m["start"][f]:m["start"][f] + m["size"][f]].tolist()))
        keys[k] = keys.get(k, 0) + 1
    return {"positive": bool(np.all(vol > 0)), "closed": float(np.abs(closed).max()) < 1e-9 * scale,
            "pointing": bool(np.all(d > 0)), "upper": bool(np.all(own[:ni] < nei)) and bool(np.all(order == np.arange(ni))),
            "unique_faces": max(keys.values()) == 1, "volume": float(vol.sum()), "cells": int(m["n_cells"])}


def _hash(case: Path) -> str:
    h = hashlib.sha256()
    for name in ("points", "faces", "owner", "neighbour", "boundary"):
        h.update((case / "constant" / "polyMesh" / name).read_bytes())
    return h.hexdigest()


def test_tmp96_a_box_of_cubes_redone_finer_keeps_every_cube_outside(tmp_path):
    _hex_grid(tmp_path)
    before = _valid(tmp_path)
    rec = LR.rework(tmp_path, {"box": [20, 20, 20, 50, 50, 50]}, "remesh_size", {"size_mm": 5.0})
    assert rec["ok"] and rec["changed"], rec.get("why")
    after = _valid(tmp_path)
    assert all(after[k] for k in ("positive", "closed", "pointing", "upper", "unique_faces")), after
    assert after["volume"] == pytest.approx(before["volume"], rel=1e-9)
    assert rec["area"]["cells_redone"] == 27                       # the 3 x 3 x 3 cubes whose centres are inside
    o = rec["outside"]
    assert o["cells_changed_outside"] == 0 and o["kept_points_identical"] and o["kept_cells_after"] == 512 - 27
    assert rec["after"]["area_cells"] > 27 * 5                     # 5 mm tetrahedra in 10 mm cubes
    m = CM.read(tmp_path)
    kind = CM.kind_of_cells(m)
    # the cubes round the hole are polyhedra now (their square face on the hole split in two), the rest still cubes
    assert int((kind == LR.POLY).sum()) > 0 and int((kind == LR.HEX).sum()) + int((kind == LR.POLY).sum()) == 485


def test_tmp96_the_layers_stay_when_the_fill_round_them_is_redone(tmp_path):
    _layered_box(tmp_path)
    m0 = CM.read(tmp_path)
    k0 = CM.kind_of_cells(m0)
    before = _valid(tmp_path)
    rec = LR.rework(tmp_path, {"point": [20, 20, 4], "radius_mm": 9}, "remesh_size", {"factor": 0.6})
    assert rec["ok"], rec.get("why")
    assert rec["area"]["layer_cells_kept"] > 0 and rec["outside"]["cells_changed_outside"] == 0
    after = _valid(tmp_path)
    assert all(after[k] for k in ("positive", "closed", "pointing", "upper", "unique_faces")), after
    assert after["volume"] == pytest.approx(before["volume"], rel=1e-9)
    k1 = CM.kind_of_cells(CM.read(tmp_path))
    assert int((k1 == LR.PRISM).sum()) == int((k0 == LR.PRISM).sum())   # every layer cell is still there


def test_tmp96_better_shapes_at_the_size_it_has_never_leaves_the_area_worse(tmp_path):
    _layered_box(tmp_path)
    m = CM.read(tmp_path)
    _v, cc = CM.volumes_and_centres(m)
    no = BM.face_non_ortho(m, m["points"], cc)
    rec = LR.rework(tmp_path, {"point": [20, 20, 12], "radius_mm": 8}, "improve_quality", {}, limit_deg=30.0)
    assert rec["ok"] or rec.get("why")
    if rec["changed"]:
        assert rec["after"]["area_worst_non_ortho"] <= max(rec["before"]["area_worst_non_ortho"], 30.0) + 1e-6
        assert rec["outside"]["cells_changed_outside"] == 0
        assert all(_valid(tmp_path)[k] for k in ("positive", "closed", "pointing", "upper", "unique_faces"))
    assert float(no.max()) > 0


def test_tmp96_a_rework_that_cannot_finish_leaves_the_mesh_as_it_was(tmp_path, monkeypatch):
    _hex_grid(tmp_path, n=6)
    h0 = _hash(tmp_path)

    def broken(*a, **k):
        raise RuntimeError("the fill stopped")

    monkeypatch.setattr(LR, "fill", broken)
    rec = LR.rework(tmp_path, {"box": [15, 15, 15, 45, 45, 45]}, "remesh_size", {"size_mm": 5.0})
    assert not rec["ok"] and not rec["changed"] and "fill" in rec["why"]
    assert _hash(tmp_path) == h0


def test_tmp96_an_area_that_touches_itself_is_made_regular(tmp_path):
    _hex_grid(tmp_path, n=6)
    m = CM.read(tmp_path)
    from meshpipeline.engines.bodyfit.hexcore_block import read_boundary
    pats = read_boundary(tmp_path / "constant" / "polyMesh")
    _v, cc = CM.volumes_and_centres(m)
    # two cubes meeting only along an edge: the hole pinches there
    a = LR.area_cells(m, {"box": [10, 10, 10, 20, 20, 60]}, cc=cc) | LR.area_cells(m, {"box": [20, 20, 10, 30, 30, 60]},
                                                                                   cc=cc)
    assert len(LR.pinched_points(LR.hole(m, a, pats)["tris"]))
    a2, reg = LR.regular_area(m, a, np.zeros(len(a), bool), pats)
    assert reg["cells_added"] > 0 and not len(LR.pinched_points(LR.hole(m, a2, pats)["tris"]))
    rec = LR.rework(tmp_path, {"box": [10, 10, 10, 30, 30, 60]}, "remesh_size", {"size_mm": 6.0})
    assert rec["ok"], rec.get("why")


def test_tmp96_an_unknown_tool_or_an_empty_area_is_said(tmp_path):
    _hex_grid(tmp_path, n=4)
    assert "not a hex core rework tool" in LR.rework(tmp_path, {"box": [0, 0, 0, 20, 20, 20]}, "twist", {})["why"]
    assert "no cell" in LR.rework(tmp_path, {"box": [500, 500, 500, 600, 600, 600]}, "remesh_size",
                                  {"size_mm": 1.0})["why"]
