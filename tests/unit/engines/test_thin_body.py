# Responsibility: Verify an external body's thin parts get cells of their own size (CFDREQ-43, CFDREQ-44): a thin plate or a wing gets a local region refined for about 4 cells across its own thickness, a chunky body gets nothing, the thickest region gives up cells first under the cell limit, a knife edge never drives the size to zero, and each engine's refinement is written from the plan.
# Boundaries: engines/thin_body.py on synthetic metre triangles; no mesher runs.
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines import thin_body as TB


def _grid(x0, x1, y0, y1, z, nx, ny, flip=False):
    xs, ys = np.linspace(x0, x1, nx + 1), np.linspace(y0, y1, ny + 1)
    out = []
    for i in range(nx):
        for j in range(ny):
            a = [xs[i], ys[j], z(xs[i], ys[j])]
            b = [xs[i + 1], ys[j], z(xs[i + 1], ys[j])]
            c = [xs[i + 1], ys[j + 1], z(xs[i + 1], ys[j + 1])]
            d = [xs[i], ys[j + 1], z(xs[i], ys[j + 1])]
            tris = [[a, b, c], [a, c, d]]
            out += [t[::-1] for t in tris] if flip else tris
    return out


def _box(lo, hi, n=8):
    """A closed box, its faces split n x n (each face's triangles, outward)."""
    import pyvista as pv
    m = pv.Box(bounds=(lo[0], hi[0], lo[1], hi[1], lo[2], hi[2]), level=n).triangulate()
    f = np.asarray(m.faces).reshape(-1, 4)[:, 1:]
    return np.asarray(m.points)[f]


def _plate(thick, *, x=(0.0, 0.3), y=(0.0, 1.0), z0=0.0):
    return _box((x[0], y[0], z0), (x[1], y[1], z0 + thick), n=10)


def _wedge(root=0.02, chord=0.3, span=1.0, nx=30, ny=10):
    """A wing that closes to a knife edge: thickness root at x=0 down to nothing at x=chord."""
    top = _grid(0, chord, 0, span, lambda x, _y: root * (1 - x / chord), nx, ny)
    bot = _grid(0, chord, 0, span, lambda _x, _y: 0.0, nx, ny, flip=True)
    le = [[[0, 0, 0], [0, 0, root], [0, span, root]], [[0, 0, 0], [0, span, root], [0, span, 0]]]
    caps = [[[0, 0, 0], [chord, 0, 0], [0, 0, root]], [[0, span, 0], [0, span, root], [chord, span, 0]]]
    return np.asarray(top + bot + le + caps, dtype=float)


def test_a_chunky_body_gets_no_thin_regions():
    # a 1 m cube at 50 mm wall cells: nothing is thinner than 4 cells (the probe finds no facing surface near)
    assert TB.plan(_box((0, 0, 0), (1, 1, 1)), wall_cell=0.05, budget_cells=1e9) is None


def test_a_thin_plate_gets_about_two_cells_across_its_own_thickness():
    p = TB.plan(_plate(0.01), wall_cell=0.036, budget_cells=1e12)
    assert p is not None and p.kept
    r = p.thinnest()
    assert r.thickness_m == pytest.approx(0.01, rel=0.05)
    # 36 mm -> 4.5 mm (3 levels): 1.1 cells across at 2 levels, 2.2 at 3
    assert {k.bump for k in p.kept} == {3}
    assert p.across_at_thinnest() >= TB.CELLS_ACROSS
    assert not p.held
    words = p.note()
    assert "thin parts of your model" in words and "about 2.2 cells across" in words


def test_a_knife_edge_never_drives_the_size_to_zero():
    p = TB.plan(_wedge(), wall_cell=0.036, budget_cells=1e12)
    assert p is not None
    assert p.knife_triangles > 0
    # every region is sized on its own faces' reading, not the edge's zero: within the bump cap and well above 0
    assert all(1 <= r.bump <= TB.MAX_LEVEL_BUMP for r in p.regions)
    assert min(r.thickness_m for r in p.regions) > 0.5e-3
    # the refined faces reach the trailing edge itself (x = 0.3)
    assert max(r.hi[0] for r in p.kept) >= 0.3 - 1e-9


def test_the_thickest_region_gives_up_cells_first_under_the_cell_limit():
    tris = np.concatenate([_plate(0.004, x=(0.0, 0.3)), _plate(0.016, x=(1.0, 1.3))])
    full = TB.plan(tris, wall_cell=0.02, budget_cells=1e15, n_layers=3)
    thin, thick = sorted(full.regions, key=lambda r: r.thickness_m)[0], sorted(full.regions,
                                                                             key=lambda r: r.thickness_m)[-1]
    assert thin.need == TB.MAX_LEVEL_BUMP and thick.need == 2
    # a budget that holds every thin region at its need and the thick ones one level less
    budget = sum(r.cost(0.02, 3, r.need if r.thickness_m < 0.01 else r.need - 1) for r in full.regions) * 1.001
    held = TB.plan(tris, wall_cell=0.02, budget_cells=budget, n_layers=3)
    assert held.held
    assert {r.bump for r in held.regions if r.thickness_m < 0.01} == {TB.MAX_LEVEL_BUMP}
    assert {r.bump for r in held.regions if r.thickness_m > 0.01} == {1}
    words = held.note(base_cells=1e6, limit=8e6)
    assert "would need about" in words and "thickest of them gave up cells first" in words
    # nothing to spend: every region dropped, the plan says so rather than refining past the limit
    none = TB.plan(tris, wall_cell=0.02, budget_cells=0.0, n_layers=3)
    assert not none.kept and none.cells == 0


def test_each_engine_refines_a_band_round_the_thin_faces(tmp_path):
    from meshpipeline.cad.stl_io import read_stl_triangles
    p = TB.plan(_plate(0.01), wall_cell=0.036, budget_cells=1e12)
    # snappyHexMesh: the level's thin faces as a surface of their own, refined by distance (never a patch)
    geom, refine = TB.snappy_regions(p, wall_level=3, max_level=10, base_cell=0.288, tri_dir=tmp_path / "refine")
    assert 'thin_level3 { type triSurfaceMesh; file "refine/thin_level3.stl"; name thin_level3; }' in geom
    band = TB.BAND_CELLS * 0.288 / 2 ** 6
    assert f"thin_level3 {{ mode distance; levels (({band:.6g} 6)); }}" in refine
    written = read_stl_triangles(tmp_path / "refine" / "thin_level3.stl")
    assert len(written) == sum(len(r.ids) for r in p.kept)
    # cfMesh: the same faces as a surfaceMeshRefinement entry on its octree level (0.576 / 2^7 = 4.5 mm)
    text = TB.cfmesh_surfaces(p, max_cell=0.576, tri_dir=tmp_path / "tri")
    cs = 0.0045 * 1.001
    assert (f'thin_level3 {{ surfaceFile "constant/triSurface/thin_level3.stl"; cellSize {cs:.6g}; '
            f"refinementThickness {TB.BAND_CELLS * cs:.6g}; }}") in text
    # a pass that refines nothing leaves no surface of an earlier one behind
    for r in p.regions:
        r.bump = 0
    assert TB.snappy_regions(p, wall_level=3, max_level=10, base_cell=0.288, tri_dir=tmp_path / "refine") == ("", "")
    assert not list((tmp_path / "refine").glob("thin_level*.stl"))


def test_a_size_the_user_typed_wins():
    class _Ask:
        global_m = min_m = max_m = None
        wall_m = 0.03
        local: list = []
        region_levels: dict = {}
    assert TB.sizes_typed(_Ask())
    assert not TB.sizes_typed(None)


def _snappy_case(tmp_path, tris_box, n=10, max_cells=None, plan_cells=None):
    import pyvista as pv

    from meshpipeline.engines.snappy import snappy_runner as R
    ws = tmp_path / "case"
    (ws / "system").mkdir(parents=True)
    (ws / "constant" / "triSurface").mkdir(parents=True)
    lo, hi = tris_box
    pv.Box(bounds=(lo[0], hi[0], lo[1], hi[1], lo[2], hi[2]), level=n).triangulate().save(
        str(ws / "constant" / "triSurface" / "body.stl"))
    ext = [h - l for l, h in zip(lo, hi, strict=True)]
    analysis = {"bbox_min": list(lo), "bbox_max": list(hi), "L": max(ext), "extent": ext,
                "surface_area": 2.0 * (ext[0] * ext[1] + ext[1] * ext[2] + ext[0] * ext[2])}
    rec = {"base_cell": 0.02, "surface_level": [3, 3], "feature_level": 4, "afford_level": 5,
           "distance_bands": [(0.04, 3), (0.12, 2)], "resolve_feature_angle": 30.0}
    summary = R.render_snappy_case(ws, surface_name="body", feature_file="body.eMesh", analysis=analysis,
                                   recommendation=rec, domain_min=[-1.0, -2.0, -2.0], domain_max=[2.0, 2.0, 2.0],
                                   strategy={"n_layers": 3, **({"max_cells": max_cells} if max_cells else {}),
                                             **({"_plan_cells": plan_cells} if plan_cells else {})})
    return ws, summary, (ws / "system" / "snappyHexMeshDict").read_text()


def test_snappy_refines_an_external_plate_where_it_is_thin(tmp_path):
    # 2.5 mm wall cells (0.02 / 2^3) on a 3 mm plate: 1.2 across; one level more gives 2.4
    ws, summary, shm = _snappy_case(tmp_path, ((0.0, -0.3, 0.0), (0.1, 0.3, 0.003)))
    import json
    rec = json.loads((ws / TB.FILE).read_text())
    assert rec["wall_cell_m"] == pytest.approx(0.0025) and rec["levels"] == [1] and rec["kept"] == rec["regions"]
    assert 'thin_level1 { type triSurfaceMesh; file "refine/thin_level1.stl"; name thin_level1; }' in shm
    assert "thin_level1 { mode distance; levels ((" in shm and f" {rec['wall_level'] + 1})); }}" in shm
    assert (ws / "constant" / "triSurface" / "refine" / "thin_level1.stl").exists()
    assert "about 2.4 cells across the thinnest" in summary["thin_note"]


def test_snappy_writes_a_chunky_body_as_before(tmp_path):
    ws, summary, shm = _snappy_case(tmp_path, ((0.0, -0.3, -0.3), (0.1, 0.3, 0.3)))
    assert "thin_level" not in shm and "thin_note" not in summary
    assert not (ws / TB.FILE).exists()


def test_the_thin_parts_add_a_quarter_of_the_job_or_the_plan_again_never_half_the_job():
    # a quarter of the one-job limit, or the plan again when more; within what the pass leaves and half the limit
    assert TB.thin_budget(3e6, 8e6, 8e6) == 3e6
    assert TB.thin_budget(1e6, 8e6, 8e6) == 2e6
    assert TB.thin_budget(6e6, 8e6, 8e6) == 2e6
    assert TB.thin_budget(5e6, 16e6, 16e6) == 5e6
    assert TB.thin_budget(9e6, 40e6, 16e6) == 8e6
    assert TB.thin_budget(5e6, 4e6, 8e6) == 0.0


def test_a_tiny_plan_does_not_starve_an_affordable_full_rule():
    # the site's cfMesh aircraft: an 8964-cell builder plan, its thin parts' full rule 1.19 M cells, 8 M one-job limit
    budget = TB.thin_budget(8964, 8e6, 8e6)
    assert budget == 2e6 and budget >= 1_194_391, "the full rule fits a quarter of the job and is applied in full"
    # a big plan stays capped as before: the plan again, never half the job
    assert TB.thin_budget(4e6, 16e6, 8e6) == 4e6
    assert TB.thin_budget(7e6, 30e6, 8e6) == 4e6
    # a pass's own small budget still holds it (a coarser retry)
    assert TB.thin_budget(8964, 200_000, 8e6) == 200_000 - 8964


def test_a_tiny_plan_gets_its_thin_parts_full_rule():
    # a 4 mm plate at 36 mm wall cells: its full rule costs far more than a 9 k-cell plan, and fits a quarter of 8 M
    tris = _plate(0.004)
    base = 9_000.0
    p = TB.plan(tris, wall_cell=0.036, budget_cells=TB.thin_budget(base, 8e6, 8e6))
    assert p is not None and p.full_cells > base
    assert not p.held and p.cells == pytest.approx(p.full_cells)
    old = TB.plan(tris, wall_cell=0.036, budget_cells=base)
    assert old is not None and old.held, "held to the plan again, the fix was strangled"


def test_a_pass_replanned_smaller_gets_a_smaller_thin_plan(tmp_path):
    # a 1 mm plate at 2.5 mm wall cells; the second pass's budget is cut (a coarser retry) to just over the plan
    import json
    big = (0.0, -0.3, 0.0), (0.4, 0.3, 0.001)
    ws1, _, _ = _snappy_case(tmp_path / "a", big)
    first = json.loads((ws1 / TB.FILE).read_text())
    # (RUN-18: a re-plan carries the plan's first budget, _plan_cells, above the pass's own)
    ws2, _, _ = _snappy_case(tmp_path / "b", big, max_cells=int(first["budget"] * 0.2) + 200_000,
                             plan_cells=10 ** 8)
    second = json.loads((ws2 / TB.FILE).read_text())
    assert second["budget"] < first["budget"]
    assert second["cells"] < first["cells"] or second["cells"] == 0


def _noisy_slab(w, spacing, jitter, seed=3):
    """Two facing sheets `spacing` apart (a slab whose thickness sits near a level's cut-off), their points moved
    up and down by up to `jitter` - a triangulated skin's noise - with no part of it really thinner than another."""
    rng = np.random.default_rng(seed)
    n, L = 20, 30.0 * w
    noise = {}

    def z(base):
        def f(x, y):
            k = (round(x / L * n), round(y / L * n), base)
            if k not in noise:
                noise[k] = rng.uniform(-jitter, jitter)
            return base + noise[k]
        return f
    lower = _grid(0.0, L, 0.0, L, z(0.0), n, n, flip=True)
    upper = _grid(0.0, L, 0.0, L, z(spacing), n, n)
    return np.asarray(lower + upper, dtype=float)


def test_a_smooth_panel_carries_one_level_whatever_its_facet_noise():
    """CFDREQ-tmp21 (hull of 4 Dec: scattered blotches one level finer over smooth panels): a slab whose thickness
    sits by the cut-off, its points jittered, is thin over all of it at one level - never a salt-and-pepper of thin
    and not thin, or of two levels - once each reading is the median over a wall cell."""
    w = 0.004
    tris = _noisy_slab(w, spacing=1.94 * w, jitter=0.12 * w)
    t, _sharp = TB._probe(tris, None)
    raw_thin = float(np.mean(np.isfinite(t) & (t < TB.CELLS_ACROSS * w)))
    assert 0.05 < raw_thin < 0.95, raw_thin                    # the raw readings straddle the cut-off
    p = TB.plan(tris, wall_cell=w, budget_cells=1e12)
    assert p is not None
    ids = np.concatenate([r.ids for r in p.regions])
    area = 0.5 * np.linalg.norm(np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0]), axis=1)
    assert area[ids].sum() >= 0.98 * area.sum()
    assert len({r.need for r in p.regions}) == 1


def test_smoothing_leaves_a_clean_reading_as_it_was():
    t = np.full(40, 0.01)
    t[:20] = np.inf
    tris = np.zeros((40, 3, 3))
    tris[:, :, 0] = np.repeat(np.arange(40)[:, None], 3, axis=1) * 1.0          # far apart: no neighbours
    assert np.array_equal(TB.smoothed_reading(tris, t, np.ones(40), 0.1), t)
