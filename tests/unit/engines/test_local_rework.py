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
    # the 3 x 3 x 3 cubes whose centres are inside, each cut into eight (2:1 to the cubes round them, which take a
    # point in the middle of the sides they share and keep their shape), no tetrahedra
    assert rec["cubes"]["cut"] == 27
    o = rec["outside"]
    assert o["cells_changed_outside"] == 0 and o["kept_points_identical"] and o["kept_with_a_side_point"] > 0
    kind = CM.kind_of_cells(CM.read(tmp_path))
    assert int((kind == LR.TET).sum()) == 0 and after["cells"] == 512 + 7 * 27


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

    from meshpipeline.engines.bodyfit import cube_split as CS
    monkeypatch.setattr(LR, "fill", broken)
    monkeypatch.setattr(CS, "split", broken)
    rec = LR.rework(tmp_path, {"box": [15, 15, 15, 45, 45, 45]}, "remesh_size", {"size_mm": 5.0})
    assert not rec["ok"] and not rec["changed"] and "fill stopped" in rec["why"]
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


# ---------------------------------------------------------------------------------------------------------------
# the layers redone in the area (part 2)
# ---------------------------------------------------------------------------------------------------------------
def _stack_at(case: Path, x_mm: float, y_mm: float) -> tuple[int, float, float]:
    """(layers, first height mm, total mm) of the wall face nearest (x, y) on the floor."""
    from meshpipeline.engines.bodyfit.hexcore_block import read_boundary
    m = CM.read(case)
    wall = next(p for p in read_boundary(case / "constant" / "polyMesh") if p["name"] == "wall")
    wf = np.arange(wall["startFace"], wall["startFace"] + wall["nFaces"])
    P = m["points"] * 1000.0
    fc = np.array([P[LR._face(m, f)].mean(axis=0) for f in wf])
    f = int(wf[np.argmin(np.linalg.norm(fc[:, :2] - [x_mm, y_mm], axis=1))])
    C = LR.columns(m, CM.kind_of_cells(m), np.array([f]))
    v = int(LR._face(m, f)[0])
    h = [float(np.linalg.norm(P[p] - P[v])) for p in C["points"][v]]
    return len(C["cells"][f]), h[1], h[-1]


@pytest.mark.parametrize("args, layers", [({"n": 3, "first_mm": 0.1, "growth": 1.6}, 3),
                                          ({"n": 5}, 5),
                                          ({"n": 2, "first_mm": 0.6}, 2)])
def test_tmp96_layers_redone_in_the_area_keep_every_cell_outside(tmp_path, args, layers):
    _layered_box(tmp_path)
    assert _stack_at(tmp_path, 20, 20)[0] == 3
    rec = LR.rework_layers(tmp_path, {"point": [20, 20, 1], "radius_mm": 16}, args)
    assert rec["ok"] and rec["changed"], rec.get("why")
    assert rec["outside"]["cells_changed_outside"] == 0 and rec["outside"]["kept_points_identical"]
    assert rec["area"]["layer_cells_redone"] > 0
    v = _valid(tmp_path)
    assert all(v[k] for k in ("positive", "closed", "pointing", "upper", "unique_faces")), v
    assert v["volume"] == pytest.approx(40 * 40 * 20 * 1e-9, rel=1e-9)
    n, first, total = _stack_at(tmp_path, 20, 20)
    assert n == layers
    if "first_mm" in args:
        assert first == pytest.approx(args["first_mm"], rel=1e-6)
    else:                                       # the count changed at the stack's own height
        assert total == pytest.approx(3.0, rel=1e-6)
    # far from the area the stack is the old one, point for point
    assert _stack_at(tmp_path, 3, 3) == pytest.approx((3, 0.6, 3.0))
    # never worse inside the area than it was, past the limit
    assert rec["after"]["area_worst_non_ortho"] <= max(rec["before"]["area_worst_non_ortho"], 65.0)


# a hex core's own make-up: layers, a thin band of tetrahedra and pyramids, cubes above (lab missile rw_4)
_FACES = {4: ((0, 2, 1), (0, 1, 3), (0, 3, 2), (1, 2, 3)),
          5: ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)),
          6: ((0, 2, 1), (3, 4, 5), (0, 1, 4, 3), (1, 2, 5, 4), (2, 0, 3, 5)),
          7: ((0, 3, 2, 1), (0, 1, 4), (1, 2, 4), (2, 3, 4), (3, 0, 4))}


def _cells_to_polymesh(case: Path, P_mm: np.ndarray, cells: list[np.ndarray], wall_z: float = 0.0) -> None:
    """Mixed cells (gmsh node order: 4 tet, 5 hex, 6 prism, 7 pyramid, as (type, nodes)) written as a polyMesh in
    metres: every face wound out of its owner, internal faces upper-triangular, z = wall_z "wall", the rest "far"."""
    seen: dict[tuple, list] = {}
    for c, (t, v) in enumerate(cells):
        x0 = P_mm[v].mean(axis=0)
        for loc in _FACES[t]:
            f = v[list(loc)]
            x = P_mm[f]
            nrm = np.cross(x - x[0], np.roll(x, -1, axis=0) - x[0]).sum(axis=0)
            if np.dot(nrm, x.mean(axis=0) - x0) < 0:
                f = f[::-1]
            k = tuple(sorted(f.tolist()))
            if k in seen:
                seen[k].append(c)
            else:
                seen[k] = [f, c]
    inner, wall, far = [], [], []
    for f, *cs in seen.values():
        if len(cs) == 2:
            a, b = cs
            inner.append((a, b, f) if a < b else (b, a, f[::-1]))
        elif np.all(np.abs(P_mm[f, 2] - wall_z) < 1e-9):
            wall.append((cs[0], f))
        else:
            far.append((cs[0], f))
    inner.sort(key=lambda r: (r[0], r[1]))
    faces = [r[2] for r in inner] + [r[1] for r in wall] + [r[1] for r in far]
    sz = np.array([len(f) for f in faces])
    pats = _patches([("wall", "wall"), ("far", "patch")], [len(wall), len(far)])
    pats[0]["startFace"], pats[1]["startFace"] = len(inner), len(inner) + len(wall)
    M = {"points": P_mm / 1000.0, "verts": np.concatenate(faces).astype(np.int64),
         "start": np.r_[0, np.cumsum(sz)[:-1]], "size": sz,
         "owner": np.asarray([r[0] for r in inner] + [r[0] for r in wall] + [r[0] for r in far]),
         "neighbour": np.asarray([r[1] for r in inner]), "patches": pats, "n_cells": len(cells),
         "n_internal": len(inner)}
    pm = case / "constant" / "polyMesh"
    pm.mkdir(parents=True)
    LR.write(pm, M)


def _hexcore_box(case: Path) -> None:
    """A 40 x 40 x 22 mm box as a hex core has it: three prism layers (3 mm) on the floor, a 4 mm band of tetrahedra
    with pyramids under the cubes, then three rows of 5 mm cubes (from z = 7 mm)."""
    gmsh.initialize(["-noenv"], interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        geo = gmsh.model.geo
        p = [geo.addPoint(x, y, 0, 2.5) for x, y in ((0, 0), (40, 0), (40, 40), (0, 40))]
        s = geo.addPlaneSurface([geo.addCurveLoop([geo.addLine(p[i], p[(i + 1) % 4]) for i in range(4)])])
        lay = geo.extrude([(2, s)], 0, 0, 3, numElements=[1, 1, 1], heights=[0.2, 0.5, 1.0], recombine=True)
        top = geo.extrude([(2, lay[0][1])], 0, 0, 4)[0][1]
        geo.synchronize()
        for _d, c in gmsh.model.getBoundary([(2, top)], oriented=False):
            geo.mesh.setTransfiniteCurve(abs(c), 9)
        geo.mesh.setTransfiniteSurface(top)
        geo.mesh.setRecombine(2, top)
        geo.extrude([(2, top)], 0, 0, 15, numElements=[3], recombine=True)
        geo.synchronize()
        gmsh.model.mesh.generate(3)
        tag, xyz, _ = gmsh.model.mesh.getNodes()
        P = np.asarray(xyz, float).reshape(-1, 3)
        num = np.full(int(np.max(tag)) + 1, -1, np.int64)
        num[np.asarray(tag, np.int64)] = np.arange(len(tag))
        cells = []
        for t, k in ((6, 6), (4, 4), (7, 5), (5, 8)):
            rows = num[np.asarray(gmsh.model.mesh.getElementsByType(t)[1], np.int64)].reshape(-1, k)
            cells += [(t, r) for r in rows]
    finally:
        gmsh.finalize()
    used = np.unique(np.concatenate([v for _t, v in cells]))
    new = np.full(len(P), -1, np.int64)
    new[used] = np.arange(len(used))
    _cells_to_polymesh(case, P[used], [(t, new[v]) for t, v in cells])


def _cube_ids(case: Path, triangles: bool = False) -> set[tuple]:
    """Each cube of the mesh as its box (mm, rounded): the same cube before and after a rework. `triangles`: a box
    whose square side was cut in two in its plane (a fill against it) counts too."""
    from meshpipeline.engines.bodyfit import cube_split as CS
    m = CM.read(case)
    B = CS.boxes(m, np.arange(m["n_cells"]), triangles=triangles)
    return {tuple(np.round(np.r_[lo, hi] * 1000.0, 6).tolist()) for lo, hi in zip(B["lo"][B["ok"]], B["hi"][B["ok"]],
                                                                                 strict=True)}


@pytest.mark.parametrize("args", [{"n": 5, "first_mm": 0.1}, {"n": 4, "first_mm": 0.3, "growth": 1.0}])
def test_tmp96_layers_redone_keep_every_cube_and_fill_only_the_band(tmp_path, args):
    _hexcore_box(tmp_path)
    cubes0 = _cube_ids(tmp_path)
    assert len(cubes0) == 192
    rec = LR.rework_layers(tmp_path, {"point": [20, 20, 1], "radius_mm": 16}, args)
    assert rec["ok"] and rec["changed"], rec.get("why")
    assert rec["outside"]["cells_changed_outside"] == 0 and rec["outside"]["kept_points_identical"]
    v = _valid(tmp_path)
    assert all(v[k] for k in ("positive", "closed", "pointing", "upper", "unique_faces")), v
    assert v["volume"] == pytest.approx(40 * 40 * 22 * 1e-9, rel=1e-9)
    # the new stack is no taller than the old: the band's 4 mm is room enough, every cube stays (the old area
    # took every cube within reach and filled their space with tetrahedra)
    assert rec["area"]["cubes_taken"] == 0 and rec["area"]["room"] == "band"
    assert _cube_ids(tmp_path) == cubes0
    assert _stack_at(tmp_path, 20, 20)[0] == args["n"]


def test_tmp96_a_taller_stack_takes_only_the_cubes_it_needs_room_from(tmp_path):
    _hexcore_box(tmp_path)
    cubes0 = _cube_ids(tmp_path)
    # 5 layers from 0.6 mm, growth 1.25: about 4.9 mm, through the band's 4 mm to within a band cell of the cubes
    rec = LR.rework_layers(tmp_path, {"point": [20, 20, 1], "radius_mm": 16},
                           {"n": 5, "first_mm": 0.6, "growth": 1.25})
    assert rec["ok"] and rec["changed"], rec.get("why")
    assert rec["outside"]["cells_changed_outside"] == 0
    taken = rec["area"]["cubes_taken"]
    assert rec["area"]["room"] == "band" and 0 < taken <= 64     # the first row at most
    after = _cube_ids(tmp_path, triangles=True)
    assert len(cubes0 - after) == taken                          # every other cube keeps its box
    assert {c for c in cubes0 if c[2] >= 12.0 - 1e-6} <= after   # never a row above the first


def test_tmp96_a_bad_spot_takes_the_kept_cells_round_it_never_a_layer_cell(tmp_path):
    _hexcore_box(tmp_path)
    m = CM.read(tmp_path)
    vol, cc = CM.volumes_and_centres(m)
    kind = CM.kind_of_cells(m)
    ni = len(m["neighbour"])
    # a face between two band cells in the middle of the box
    band = np.flatnonzero((kind[m["owner"][:ni]] == LR.TET) & (kind[m["neighbour"]] == LR.TET))
    fc = np.array([m["points"][LR._face(m, f)].mean(axis=0) for f in band.tolist()])
    f = int(band[np.argmin(np.linalg.norm(fc - [0.02, 0.02, 0.005], axis=1))])
    area = np.zeros(m["n_cells"], bool)
    got = LR._round_spots(m, kind, area, cc, m, vol, np.array([f]))
    assert got.any() and not (got & (kind == LR.PRISM)).any()
    assert got[m["owner"][f]] and got[m["neighbour"][f]]
    # every cell taken is near the spot: within SPOT_REACH of its own cells' edge
    h = 2.0 * float(np.cbrt(max(vol[m["owner"][f]], vol[m["neighbour"][f]])))
    assert np.linalg.norm(cc[got] - fc[np.flatnonzero(band == f)[0]], axis=1).max() <= LR.SPOT_REACH * h + 1e-12
    # cells already in the area are not taken again; no face, nothing taken
    assert not (LR._round_spots(m, kind, got, cc, m, vol, np.array([f])) & got).any()
    assert not LR._round_spots(m, kind, area, cc, m, vol, np.zeros(0, np.int64)).any()


def test_tmp96_a_count_change_nests_the_new_levels_in_the_old_at_the_border():
    pat = LR.level_pattern(np.array([0.0, 0.2, 0.7, 1.7]), 5)
    assert pat["kind"] == "split" and sum(pat["split"]) == 5 and pat["split"][2] == 3   # the thickest split most
    assert pat["new_pos"] == [0, 1, 2, 5]
    first_row = LR.eased_heights(np.array([0.0, 0.2, 0.7, 1.7]), LR.ladder(5, 0.2, 1.2), 1, pat)
    assert first_row[[0, 1, 2, 5]] == pytest.approx([0.0, 0.2, 0.7, 1.7])       # every old level still there
    down = LR.level_pattern(np.array([0.0, 0.2, 0.7, 1.7]), 2)
    assert down["kind"] == "keep" and down["keep"] == [0, 2, 3]                    # the thinnest pair merged


def test_tmp96_layers_where_the_area_holds_no_wall_are_said(tmp_path):
    _layered_box(tmp_path)
    before = _hash(tmp_path)
    rec = LR.rework_layers(tmp_path, {"point": [20, 20, 16], "radius_mm": 2}, {"n": 4})
    assert not rec["ok"] and not rec["changed"] and "no wall" in rec["why"]
    assert _hash(tmp_path) == before


# ---------------------------------------------------------------------------------------------------------------
# a build's reworks in a row, where the mesh is checked (run_reworks; checkMesh stood in for)
# ---------------------------------------------------------------------------------------------------------------
def _spec_case(case: Path, reworks: list[dict]) -> None:
    import json
    _layered_box(case)
    (case / LR.REWORK_FILE).write_text(json.dumps({"base": "b1", "reworks": reworks, "limit_deg": 65}))
    (case / "mesh_quality.json").write_text(json.dumps({"mesh_ok": True, "fatal": [], "failed_checks": 0,
                                                        "cells": 1777}))


def _fake_check(monkeypatch, verdicts: list[dict]):
    import meshpipeline.engines.bodyfit.foam_exec as FE
    import meshpipeline.engines.bodyfit.runner as RN
    calls = []

    def check(ws, **_k):
        calls.append(ws)
        return dict(verdicts[min(len(calls), len(verdicts)) - 1])
    monkeypatch.setattr(FE, "check_mesh", check)
    monkeypatch.setattr(RN, "export_volume_vtk", lambda *a, **k: None)
    monkeypatch.setattr(RN, "_census", lambda *a, **k: {"layers_mean": 3.0})
    return calls


def test_tmp96_a_builds_reworks_run_in_a_row_and_say_each_with_its_numbers(tmp_path, monkeypatch):
    import json
    _spec_case(tmp_path, [{"id": "c7", "tool": "layers", "where": {"point": [20, 20, 1], "radius_mm": 16},
                           "args": {"n": 5}},
                          {"id": "c8", "tool": "move_nodes", "where": {"box": [0, 0, 0, 5, 5, 5]}}])
    calls = _fake_check(monkeypatch, [{"mesh_ok": True, "fatal": [], "failed_checks": 0, "max_non_ortho": 60.0,
                                       "cells": 1777}])
    out = LR.run_reworks(tmp_path, bashrc="/none")
    assert out["rc"] == 0 and out["quality"]["bodyfit"]["reworked"]["base"] == "b1"
    got = json.loads((tmp_path / LR.RESULTS_FILE).read_text())
    rows = {r["id"]: r for r in got["rows"]}
    assert rows["c7"]["done"] and "5 layers" in rows["c7"]["note"] and "exactly as they were" in rows["c7"]["note"]
    assert not rows["c8"]["done"] and "not a hex core rework tool" in rows["c8"]["note"]
    assert "that area is as it was in b1" in rows["c8"]["note"]
    # the whole area, two edges, and where the new stack meets the kept ones (a few stack heights across)
    assert {v["rework"] for v in got["views"]} == {"c7"} and len(got["views"]) == 4
    assert "kept ones" in got["views"][3]["what"] and got["views"][3]["radius_mm"] < got["views"][0]["radius_mm"]
    assert np.load(tmp_path / LR.MADE_FILE).max() == 1                    # the cells c7 made, for the edge picture
    tm = json.loads((tmp_path / "mesh_timing.json").read_text())                  # this build's own clock
    assert set(tm["rework_s"]) == {"c7", "c8"} and tm["total_s"] >= tm["rework_s"]["c7"]
    assert len(calls) == 2                       # the base (on a copy), after the rework that changed the mesh
    q = json.loads((tmp_path / "mesh_quality.json").read_text())
    assert q["bodyfit"]["reworked"]["base"] == "b1" and q["layers_mean"] == 3.0
    assert _stack_at(tmp_path, 20, 20)[0] == 5


def test_tmp96_a_rework_checkmesh_fails_is_undone_and_said(tmp_path, monkeypatch):
    import json
    _spec_case(tmp_path, [{"id": "c7", "tool": "layers", "where": {"point": [20, 20, 1], "radius_mm": 16},
                           "args": {"n": 5}}])
    before = _hash(tmp_path)
    ok = {"mesh_ok": True, "fatal": [], "failed_checks": 0, "cells": 1777}
    _fake_check(monkeypatch, [ok, {"mesh_ok": False, "fatal": ["negative volume cells"], "failed_checks": 1,
                                   "failed_check_names": ["negative volume cells"], "cells": 1800}, ok])
    LR.run_reworks(tmp_path, bashrc="/none")
    row = json.loads((tmp_path / LR.RESULTS_FILE).read_text())["rows"][0]
    assert not row["done"] and "undone" in row["note"] and "negative volume" in row["note"]
    assert _hash(tmp_path) == before


def test_tmp96_where_checkmesh_cannot_run_no_rework_is_tried_and_that_is_said(tmp_path, monkeypatch):
    import json
    _spec_case(tmp_path, [{"id": "c7", "tool": "layers", "where": {"point": [20, 20, 1], "radius_mm": 16},
                           "args": {"n": 5}}])
    before = _hash(tmp_path)
    calls = _fake_check(monkeypatch, [{"mesh_ok": False, "fatal": [], "failed_checks": 0}])   # an empty log
    out = LR.run_reworks(tmp_path, bashrc="/none")
    row = json.loads((tmp_path / LR.RESULTS_FILE).read_text())["rows"][0]
    assert not row["done"] and "checkMesh could not run" in row["note"] and "as it was in b1" in row["note"]
    assert _hash(tmp_path) == before and len(calls) == 1 and out["rc"] == 0
    assert json.loads((tmp_path / "mesh_quality.json").read_text())["cells"] == 1777       # the base's record


def test_tmp96_a_hole_in_two_parts_is_filled_part_by_part():
    """Two closed boxes side by side (a ball reaching both sides of a thin wing) and a box with a box inside it (an
    area round a whole small body): each region gets its own volume, the inner box a cavity."""
    def box(lo, hi, flip=False):
        x0, y0, z0 = lo
        x1, y1, z1 = hi
        P = np.array([[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
                      [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]], float)
        quads = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
        T = np.array([t for a, b, c, d in quads for t in ((a, b, c), (a, c, d))])
        return P, (T[:, ::-1] if flip else T)
    P1, T1 = box((0, 0, 0), (10, 10, 2))
    P2, T2 = box((0, 0, 5), (10, 10, 7), flip=True)          # one shell turned the other way: orientation is not used
    P = np.vstack([P1, P2]) / 1000.0
    T = np.vstack([T1, T2 + 8])
    regions = LR.regions_of(P * 1000.0, T)
    assert len(regions) == 2 and all(not cav for _o, cav in regions)
    F = LR.fill(P, T, lambda x: np.full(len(x), 2.0))
    vol = np.abs(LR._tet_volume(np.vstack([P * 1000.0, F["points_mm"]]), F["tets"])).sum()
    assert vol == pytest.approx(2 * 10 * 10 * 2, rel=1e-6)
    Pi, Ti = box((3, 3, 0.5), (7, 7, 1.5))
    P = np.vstack([P1, Pi]) / 1000.0
    T = np.vstack([T1, Ti + 8])
    (outer, cav), = LR.regions_of(P * 1000.0, T)
    assert len(cav) == 1
    F = LR.fill(P, T, lambda x: np.full(len(x), 2.0))
    vol = np.abs(LR._tet_volume(np.vstack([P * 1000.0, F["points_mm"]]), F["tets"])).sum()
    assert vol == pytest.approx(10 * 10 * 2 - 4 * 4 * 1, rel=1e-6)


def test_tmp96_a_size_factor_halves_each_spot_and_keeps_the_grading():
    """factor 0.5 on an area whose cells were 1 mm by the wall and 4 mm out: 0.5 mm and 2 mm, not one size for all."""
    L = 200.0
    P = np.array([[-L, -L, -L], [L, -L, -L], [L, L, -L], [-L, L, -L],
                  [-L, -L, L], [L, -L, L], [L, L, L], [-L, L, L]]) / 1000.0
    quads = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    T = np.array([t for a, b, c, d in quads for t in ((a, b, c), (a, c, d))])
    inner = np.array([[0.0, 0.0, 0.0], [20.0, 0.0, 0.0]])
    size_at = LR.graded_size(T, P, None, inner, np.array([1.0, 4.0]) * 0.5)
    assert size_at(inner) == pytest.approx([0.5, 2.0], rel=1e-6)
    words = LR.rework_words({"tool": "remesh_size", "where": {"point": [0, 0, 0], "radius_mm": 9},
                             "args": {"factor": 0.5}},
                            {"changed": False, "ok": True, "why": "nothing to change", "factor": 0.5,
                             "median_mm": {"had": 2.0, "asked": 1.0}}, "b1")
    assert words.startswith("cells 0.5x the size they had (middle size 2 -> 1 mm)")


def test_a_fill_that_never_finishes_is_stopped_and_fails_like_any_other(monkeypatch):
    # r3 missile_obj: gmsh looped in one fill of a layer rework for 2 h 49 min and the run never ended. The fill runs
    # in a child under a stall limit; past it the fill fails with the reason, and the caller tries the next fill
    import time as _time
    P = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]], float) / 1000.0
    T = np.array([[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]])
    monkeypatch.setattr(LR, "_fill_here", lambda *a, **k: _time.sleep(60))
    t0 = _time.monotonic()
    with pytest.raises(RuntimeError, match="did not finish the fill within 2 s"):
        LR.fill(P, T, lambda x: np.full(len(x), 1.0), limit_s=2.0)
    assert _time.monotonic() - t0 < 20
    monkeypatch.setattr(LR, "_fill_here", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("the fill made no cells")))
    with pytest.raises(RuntimeError, match="the fill made no cells"):
        LR.fill(P, T, lambda x: np.full(len(x), 1.0), limit_s=30.0)
