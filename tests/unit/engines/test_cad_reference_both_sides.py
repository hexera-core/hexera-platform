"""VER-14: the CAD check holds an internal mesh to the fluid's own boundary, never to the part's whole
surface with the lids on (cfMesh's geom.stl on a pipe holds the outside of the wall too).

Batch 7 (cfMesh, abc 00188110 / 00189603): "49% / 27% of your CAD surface is not reached" on meshes that
miss 0.0% of the fluid's boundary - the reference was 199 / 349 cm2 round 100 / 174 cm2 of fluid wall."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from meshpipeline.engines import cad_fidelity as F

A, B, L = 0.01, 0.02, 0.1          # bore radius, outer radius, length (m)
N_AROUND, N_ALONG = 48, 40


def _pipe():
    """(points, {piece: triangles}) of a thick-walled pipe along x, every piece sharing its rims' points."""
    th = 2 * np.pi * np.arange(N_AROUND) / N_AROUND
    xs = np.linspace(0.0, L, N_ALONG + 1)
    pts: list = []

    def ring(x, r):
        i0 = len(pts)
        pts.extend((x, r * np.cos(t), r * np.sin(t)) for t in th)
        return list(range(i0, i0 + N_AROUND))

    bore = [ring(x, A) for x in xs]
    outer = [ring(x, B) for x in xs]
    centre = []
    for x in (0.0, L):
        centre.append(len(pts))
        pts.append((x, 0.0, 0.0))
    nxt = [(i + 1) % N_AROUND for i in range(N_AROUND)]

    def band(r0, r1):
        out = []
        for i in range(N_AROUND):
            j = nxt[i]
            out += [(r0[i], r0[j], r1[j]), (r0[i], r1[j], r1[i])]
        return out

    pieces = {
        "bore": [t for k in range(N_ALONG) for t in band(bore[k], bore[k + 1])],
        "outer": [t for k in range(N_ALONG) for t in band(outer[k], outer[k + 1])],
        "ends": band(bore[0], outer[0]) + band(bore[-1], outer[-1]),
        "lids": [(centre[e], r[i], r[nxt[i]]) for e, r in ((0, bore[0]), (1, bore[-1])) for i in range(N_AROUND)],
    }
    return np.asarray(pts, dtype=float), pieces


def _surface(*names, upto: float | None = None) -> F.Surface:
    pts, pieces = _pipe()
    tris = np.asarray([t for n in names for t in pieces[n]], dtype=np.int64)
    if upto is not None:
        tris = tris[pts[tris].mean(axis=1)[:, 0] <= upto]
    s = F.Surface(pts, tris)
    s.cell_size = np.sqrt(s.areas())
    return s


def _write_stl(path: Path, s: F.Surface) -> Path:
    with path.open("w") as fh:
        fh.write("solid wall\n")
        for t in s.corners():
            fh.write("facet normal 0 0 0\nouter loop\n")
            for v in t:
                fh.write(f"vertex {v[0]:.9g} {v[1]:.9g} {v[2]:.9g}\n")
            fh.write("endloop\nendfacet\n")
        fh.write("endsolid wall\n")
    return path


def test_the_part_surface_with_lids_holds_both_sides_and_the_fluid_boundary_does_not():
    assert F.both_sides(_surface("bore", "outer", "ends", "lids"))
    assert not F.both_sides(_surface("bore", "lids"))
    assert not F.both_sides(F._empty())


def test_a_both_sided_staged_surface_is_replaced_by_the_fluid_boundary(tmp_path, monkeypatch):
    _write_stl(tmp_path / "geom.stl", _surface("bore", "outer", "ends", "lids"))
    fluid = _surface("bore", "lids")
    monkeypatch.setattr(F, "_restaged", lambda ws, intake: fluid)
    cad, source, fluid_side = F.cad_reference(tmp_path, "internal", [{"name": "inlet", "type": "inlet"}])
    assert (source, fluid_side) == ("fluid boundary staged from your file", True)
    assert cad.areas().sum() == pytest.approx(fluid.areas().sum())


def test_with_no_fluid_boundary_staged_it_bounds_the_metal_too(tmp_path, monkeypatch):
    _write_stl(tmp_path / "geom.stl", _surface("bore", "outer", "ends", "lids"))
    monkeypatch.setattr(F, "_restaged", lambda ws, intake: None)
    _, source, fluid_side = F.cad_reference(tmp_path, "internal", None)
    assert (source, fluid_side) == ("staged part surface and lids", False)


def test_a_staged_fluid_boundary_is_still_used_as_it_is(tmp_path, monkeypatch):
    _write_stl(tmp_path / "geom.stl", _surface("bore", "lids"))
    monkeypatch.setattr(F, "_restaged", lambda ws, intake: pytest.fail("not re-staged"))
    _, source, fluid_side = F.cad_reference(tmp_path, "internal", None)
    assert (source, fluid_side) == ("staged fluid boundary", True)


def _with_seal_spot(s: F.Surface) -> F.Surface:
    """The surface with a small fin on the bore half way along: one ring edge there shared by three triangles (two
    of the fluid's faces touching along a line - a bolt hole closing on the bore, a rotor lobe on its casing)."""
    pts, _ = _pipe()
    k, i = N_ALONG // 2, 0
    a, b = k * N_AROUND + i, k * N_AROUND + i + 1          # bore ring k's first edge
    tip = len(pts)
    x = float(pts[a][0])
    pts = np.vstack([pts, [(x, 0.5 * A, 0.0)]])
    tris = np.vstack([s.tris, [(a, b, tip)]])
    out = F.Surface(pts, tris)
    out.cell_size = np.sqrt(out.areas())
    return out


def _lids(upto: float | None = None) -> list[F.Surface]:
    pts, pieces = _pipe()
    t = np.asarray(pieces["lids"], dtype=np.int64)
    first = pts[t].mean(axis=1)[:, 0] < L / 2
    return [F.Surface(pts, t[first]), F.Surface(pts, t[~first])]


def test_edges_three_triangles_share_away_from_the_lids_rims_are_not_both_sides():
    # INT-tmp39: read at the rims, a seal spot in the fluid's own boundary no longer reads as the wall's both sides
    rims = F.lid_rims(_lids())
    assert len(rims) == 2 * N_AROUND
    fluid_with_spot = _with_seal_spot(_surface("bore", "lids"))
    assert F.both_sides(fluid_with_spot)                    # VER-14 alone: any such edge
    assert not F.both_sides(fluid_with_spot, rims)
    # the part's whole surface with the lids on still holds both sides at its rims, spot or not
    assert F.both_sides(_surface("bore", "outer", "ends", "lids"), rims)
    assert F.both_sides(_with_seal_spot(_surface("bore", "outer", "ends", "lids")), rims)
    # lids that are not this surface's own (their rims are not its edges): read as before
    moved = [F.Surface(lid.points + np.array([0.0, 0.0, 0.3 * A]), lid.tris) for lid in _lids()]
    assert F.both_sides(fluid_with_spot, F.lid_rims(moved))


def test_a_fluid_boundary_with_a_seal_spot_is_held_as_staged(tmp_path, monkeypatch):
    # INT-tmp39: the staged fluid boundary with its lids on disk is the reference as it is - not the voxel reading of
    # its fluid's side (which dropped whole stretches of the fluid's own wall: 15% of a perfect mesh read off)
    stls = tmp_path / "_internal_stls"
    stls.mkdir()
    fluid = _with_seal_spot(_surface("bore", "lids"))
    _write_stl(stls / "fluid_boundary.stl", fluid)
    _write_stl(stls / "wall.stl", _surface("bore"))
    for name, lid in zip(("inlet", "outlet"), _lids(), strict=True):
        _write_stl(stls / f"{name}.stl", lid)
    monkeypatch.setattr(F, "wetted_side", lambda *a, **k: pytest.fail("not read through the voxels"))
    monkeypatch.setattr(F, "_restaged", lambda ws, intake: pytest.fail("not re-staged"))
    intake = [{"name": "inlet", "type": "inlet"}, {"name": "outlet", "type": "outlet"}, {"name": "wall", "type": "wall"}]
    cad, source, fluid_side = F.cad_reference(tmp_path, "internal", intake, cell=L / N_ALONG)
    assert (source, fluid_side) == ("staged fluid boundary", True)
    assert cad.areas().sum() == pytest.approx(fluid.areas().sum(), rel=1e-6)


def test_the_bar_does_not_move_a_mesh_missing_half_the_passage_is_still_refused():
    both, fluid = _surface("bore", "outer", "ends", "lids"), _surface("bore", "lids")
    whole_mesh, half_mesh = _surface("bore", "lids"), _surface("bore", "lids", upto=L / 2)
    miss = lambda mesh, ref: F.surface_distance(mesh, mesh, ref)["cad_to_mesh"]["cad_missed_share"]  # noqa: E731
    assert miss(whole_mesh, both) > 0.3                    # the old reference: the outside of the wall "missed"
    assert miss(whole_mesh, fluid) <= F.CAD_MISSED_CONCERN  # the fluid's own boundary: nothing missed
    assert miss(half_mesh, fluid) > F.CAD_MISSED_REBUILD    # half the passage left out: still a rebuild
