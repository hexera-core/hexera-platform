"""CFDREQ-60/61, LAD-cfd-25, ENG-11: the CAD-fitted route on internal flow - the pure sizing rules, the turf rows,
the layers-only dictionary, and (where gmsh is installed) the gmsh stages on a straight pipe's fluid solid."""
from __future__ import annotations

import json
import math

import numpy as np
import pytest

from meshpipeline.engines.bodyfit import internal_plan as IP


def _field(n=400, r=0.01, length=0.1):
    """A pipe wall's points and triangles with the passage radius r everywhere."""
    k, m = 20, n // 20
    t = np.linspace(0, 2 * math.pi, k, endpoint=False)
    z = np.linspace(0, length, m)
    P = np.array([[r * math.cos(a), r * math.sin(a), zz] for zz in z for a in t])
    F = []
    for j in range(m - 1):
        for i in range(k):
            a, b = j * k + i, j * k + (i + 1) % k
            F += [[a, b, a + k], [b, b + k, a + k]]
    return P, np.array(F), np.full(len(P), r)


def test_cells_across_the_passage_set_the_size():
    P, F, R = _field()
    s = IP.make_sizes(points=P, faces=F, radius=R, port_diameters=[0.02, 0.02], volume_m3=math.pi * 1e-4 * 0.1,
                      wall_area_m2=2 * math.pi * 0.01 * 0.1, layers=5, cell_limit=50_000_000)
    assert s["cells_across"] == IP.CELLS_ACROSS
    assert s["h_typ_m"] == pytest.approx(2 * 0.01 / IP.CELLS_ACROSS)
    assert s["ceiling_m"] == pytest.approx(0.02 / IP.CEILING_DIVISIONS)


def test_a_crevice_is_floored_and_one_crevice_never_sizes_a_face():
    P, F, R = _field()
    R = R.copy()
    R[:5] = 1e-6
    s = IP.make_sizes(points=P, faces=F, radius=R, port_diameters=[0.02, 0.02], volume_m3=3e-5, wall_area_m2=6e-3,
                      layers=5, cell_limit=50_000_000)
    assert s["h_min_m"] == pytest.approx(0.02 / IP.FLOOR_DIVISIONS)
    face = IP.face_size(s["sizes"])
    assert face >= IP.FACE_MEDIAN_SHARE * float(np.median(s["sizes"])) - 1e-12


def test_over_the_budget_the_smallest_cells_go_first_then_cells_across_then_everything():
    P, F, R = _field()
    R = R.copy()
    R[:12] = 0.0005                                  # a crevice under the gate's 5% of the wall: the smallest sizes
    kw = {"points": P, "faces": F, "port_diameters": [0.02, 0.02], "volume_m3": 3e-5, "wall_area_m2": 6e-3,
          "layers": 10, "cell_limit": 10 ** 12}
    base = IP.make_sizes(radius=R, **kw)
    # INT-tmp26: 0.93 (was 0.9) - the estimate no longer counts a second tetrahedron per wall triangle, so the
    # crevice's share of the count is smaller and 0.9 now needs 12.87 across as well
    held = IP.make_sizes(radius=R, soft_budget=int(0.93 * base["estimated_cells"]), **kw)
    assert held["floor_m"] > base["floor_m"]          # the crevice coarser first
    assert held["cells_across"] == IP.CELLS_ACROSS    # ...which was enough
    assert held["estimated_cells"] <= int(0.93 * base["estimated_cells"])
    assert held["notes"] and "smallest wall cells" in held["notes"][0]
    # over the budget but under the cell limit: the 12 across the resolution gate holds are kept, the count said
    tight = IP.make_sizes(radius=R, soft_budget=1000, **kw)
    assert tight["cells_across"] == IP.CELLS_ACROSS_MIN and "fewer would leave under 12" in tight["notes"][-1]
    # past the cell limit only, every size coarser, under the 12, said
    over = IP.make_sizes(radius=R, soft_budget=1000, **{**kw, "cell_limit": 1000})
    assert over["cells_across"] < IP.CELLS_ACROSS_MIN and "under the 12" in over["notes"][0]


def test_the_users_wall_size_wins():
    P, F, R = _field()
    s = IP.make_sizes(points=P, faces=F, radius=R, port_diameters=[0.02, 0.02], volume_m3=3e-5, wall_area_m2=6e-3,
                      layers=5, cell_limit=50_000_000, wall_m=0.004)
    assert np.allclose(s["sizes"], 0.004)
    # 19 Dec lab: the mesher clamps to the plan's ceiling, which held a 4 mm wall to 2.5 mm (an eighth of the 20 mm
    # opening): every pipe family level built the same mesh. The typed size lifts it, and that is said
    assert s["ceiling_m"] == pytest.approx(0.004) and s["floor_m"] <= 0.004
    assert any("4 mm as set" in n and "2.5 mm" in n for n in s["notes"])
    held = IP.make_sizes(points=P, faces=F, radius=R, port_diameters=[0.02, 0.02], volume_m3=3e-5, wall_area_m2=6e-3,
                         layers=5, cell_limit=50_000_000, wall_m=0.004, max_m=0.003)
    assert held["ceiling_m"] == pytest.approx(0.003)            # a largest cell typed still clamps
    fine = IP.make_sizes(points=P, faces=F, radius=R, port_diameters=[0.02, 0.02], volume_m3=3e-5, wall_area_m2=6e-3,
                         layers=5, cell_limit=50_000_000, wall_m=0.002)
    assert fine["ceiling_m"] == pytest.approx(0.02 / IP.CEILING_DIVISIONS) and not any("as set" in n for n in fine["notes"])


def test_size_file_round_trip(tmp_path):
    P, _F, R = _field()
    n = IP.write_sizes(tmp_path / "s.txt", P, R)
    Q, H = IP.read_sizes(tmp_path / "s.txt")
    assert n == len(P) and np.allclose(Q, P) and np.allclose(H, R)


def test_turf_takes_internal_cad_and_steps_out_for_triangles_and_one_opening():
    from meshpipeline.engines.bodyfit.spec import SPEC
    from meshpipeline.engines.home_turf import row_problems, verdict
    assert row_problems(SPEC) == []
    assert verdict(SPEC, "internal", {"flow": "internal", "form": "cad", "ports": 2}).severity != "outside"
    # INT-tmp1: a triangle file is taken (its staged wall re-meshed), weak there: no CAD faces to fit
    assert verdict(SPEC, "internal", {"flow": "internal", "form": "surface", "ports": 2}).severity == "weak"
    assert verdict(SPEC, "internal", {"flow": "internal", "form": "cad", "ports": 1}).severity == "outside"
    assert verdict(SPEC, "multi-region", {"flow": "multi-region"}).severity == "outside"


def test_layers_only_dictionary_names_the_wall_and_the_inside_point():
    from meshpipeline.engines.bodyfit.internal_run import snappy_layers_dict
    d = snappy_layers_dict({"interior_point": [0.001, 0.002, 0.003], "layers": 5, "layer_growth": 1.2,
                            "first_m": 1e-4, "wall_name": "pipe_wall"})
    assert "castellatedMesh false" in d and "pipe_wall { nSurfaceLayers 5; }" in d
    assert "locationInMesh (0.001 0.002 0.003)" in d


def test_aside_words_are_plain_and_say_what_runs_instead():
    from meshpipeline.engines.bodyfit.fluid_solid import WORDS, aside_words
    for code in WORDS:
        w = aside_words(code, faces=9000, limit=6000, minutes=30, names="outlet", n=2, groups="inlet; outlet",
                        got=1.0, want=3.0, inlet="inlet", outlets="outlet", x=1.0, y=2.0, z=3.0,
                        through="a gap about 1 mm wide", offer="")
        assert w.startswith("Hex core stepped aside: ") and w.endswith("instead.")
        assert "{" not in w


def test_gmsh_stages_mesh_a_straight_pipe(tmp_path, monkeypatch):
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    pytest.importorskip("pyvista")
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    from meshpipeline.engines.bodyfit import fluid_solid as FS
    from meshpipeline.engines.bodyfit import internal_mesh as IM
    r, R, L = 0.01, 0.012, 0.06
    ax = gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1))
    part = BRepAlgoAPI_Cut(BRepPrimAPI_MakeCylinder(ax, R, L).Shape(), BRepPrimAPI_MakeCylinder(ax, r, L).Shape()).Shape()
    BRepTools.Write_s(part, str(tmp_path / "part.brep"))

    def port(name, role, z, nz):
        t = np.linspace(0, 2 * math.pi, 48, endpoint=False)
        return {"name": name, "role": role, "centroid": [0, 0, z], "normal": [0, 0, nz], "area": math.pi * r * r,
                "rim": np.c_[r * np.cos(t), r * np.sin(t), np.full(48, z)].tolist()}
    rec = FS.build({"cad": str(tmp_path / "part.brep"), "scale": 1.0, "parallel": False,
                    "ports": [port("in", "inlet", 0.0, -1), port("out", "outlet", L, 1)]}, tmp_path)
    assert rec["ok"], rec
    (tmp_path / FS.RECORD_FILE).write_text(json.dumps(rec))
    P, F, Rr = _field(n=400, r=r, length=L)
    IP.write_sizes(tmp_path / IP.SIZE_FILE, P, np.full(len(P), 0.003))
    spec = {"flow": "internal", "wall_name": "wall", "size_file": IP.SIZE_FILE, "min_m": 0.0005, "max_m": 0.004,
            "layers": 3, "first_m": 0.0003, "layer_growth": 1.2, "interior_point": [0, 0, L / 2]}
    (tmp_path / "bodyfit_spec.json").write_text(json.dumps(spec))
    for stage in ("isurface", "iB", "iA", "iP"):
        assert IM.main([str(tmp_path), stage, "2"]) == 0, json.loads((tmp_path / f"bodyfit_{stage}.json").read_text())
    a = json.loads((tmp_path / "bodyfit_iA.json").read_text())
    assert a["port_surfaces"]["in"] >= 1 and a["port_surfaces"]["out"] >= 1
    # LAD-cfd-25: the core quality pass is iP's alone - on iA and iB it made a big fill twice and never bettered a
    # worst face (122027, 164305 and 145928 hit the 100-minute wall with it)
    for st in ("iA", "iB"):
        assert "core_worst_steps" not in json.loads((tmp_path / f"bodyfit_{st}.json").read_text())
    assert a["elements3d"].get("Prism 6", 0) > 0
    text = (tmp_path / "bodyfit_iA.msh").read_text()
    assert '"in"' in text and '"out"' in text and '"wall"' in text
    # route P: our own layers, running into the openings' planes, the caps closing the fill; every boundary face on a
    # patch
    rp = json.loads((tmp_path / "bodyfit_iP.json").read_text())
    # the stack meets both flat caps in their plane: no bare rim, the caps meshed inside the ring of the tops
    assert rp["ok"] and rp["caps_met_in_plane"] == 2 and rp["rim_nodes_bare"] == 0
    assert "rim_in_plane_undone" not in rp and rp["elements3d"]["Prism 6"] > 0
    assert rp["stitch_boundary_faces_off_every_patch"] == 0 and rp["stitch_faces_shared_by_3_or_more"] == 0
    boundary = (tmp_path / "constant" / "polyMesh" / "boundary").read_text()
    for name in ("wall", "in", "out"):
        assert name in boundary
    # LAD-cfd-tmp9: a small wall's fill grows from the layer top; past the wall size the band is left off, and said
    assert rp["top_band_rule"] == IM.RULE_TOP_BAND and "top_band_skipped" not in rp
    monkeypatch.setattr(IM, "TOP_BAND_MAX_WALL_TRIANGLES", 10)
    assert IM.main([str(tmp_path), "iP", "2"]) == 0
    rp = json.loads((tmp_path / "bodyfit_iP.json").read_text())
    assert "over 10" in rp["top_band_skipped"] and "top_band_rule" not in rp


def test_a_lid_frame_points_out_of_the_fluid():
    from meshpipeline.engines.bodyfit.internal import lid_frame
    lid = np.array([[[0, 0, 1], [1, 0, 1], [0, 1, 1]], [[1, 0, 1], [1, 1, 1], [0, 1, 1]]], float)
    c, n, a = lid_frame(lid, [0.5, 0.5, 0.0])
    assert np.allclose(c, [0.5, 0.5, 1.0]) and np.allclose(n, [0, 0, 1]) and a == pytest.approx(1.0)
    _c, n2, _a = lid_frame(lid, [0.5, 0.5, 2.0])
    assert np.allclose(n2, [0, 0, -1])


def test_the_wall_as_meshed_counts_its_layers_and_a_tetrahedron_per_triangle():
    from meshpipeline.engines.bodyfit.internal_mesh import wall_cells
    spec = {"wall_m": 0.01, "volume_m3": 0.0, "layers": 10}
    assert wall_cells(spec, 1000) == 11_000
    assert wall_cells({**spec, "volume_m3": 1e-3}, 0) == int(IP.TETS_PER_H3 * 1e-3 / 1e-6)


def test_the_fill_grows_away_from_the_wall_at_the_plans_rate():
    # CFDREQ-61's growth law: a narrow passage's fine size reaches only as far as its growth carries it
    law = IP.SizeLaw(np.array([[0.0, 0, 0], [100.0, 0, 0]]), np.array([1.0, 10.0]), h_max=8.0, growth=1.2)
    assert law(0.0, 0.0, 0.0) == pytest.approx(1.0)
    assert law(10.0, 0.0, 0.0) == pytest.approx(3.0)            # 1 + 0.2 x 10
    assert law(100.0, 0.0, 0.0) == pytest.approx(8.0)           # the wide wall's 10 held to the region's 8
    assert np.allclose(law.many([[0, 0, 0], [10, 0, 0]]), [1.0, 3.0])


def test_the_estimate_counts_the_fill_held_across_each_passage():
    a = np.full(100, 1e-4)
    h = np.full(100, 1e-3)
    uniform = IP.FILL_MADE_PER_LAW * IP.TETS_PER_H3 * 1e-4 / 1e-9
    assert IP.volume_cells(1e-4, a, h, np.full(100, 1e-6), h_max=1e-2) == pytest.approx(uniform, rel=1e-3)
    # the law holds a size across its own passage: a deep column stays at its size (it grew inside it before)
    assert IP.volume_cells(1e-4, a, h, np.full(100, 0.05), h_max=1e-2) == pytest.approx(uniform, rel=1e-3)
    # half the wall twice as fine across a passage as deep: the volume they span counts at their size
    h2 = h.copy()
    h2[:50] = 0.5e-3
    mixed = IP.volume_cells(1e-4, a, h2, np.full(100, 0.01), h_max=1e-2)
    assert mixed == pytest.approx(uniform * (8 + 1) / 2, rel=1e-3)


def test_a_fine_passage_reaches_the_wall_points_near_it():
    P = np.array([[0.0, 0, 0], [1.0, 0, 0], [30.0, 0, 0]])
    nbr = IP.wall_neighbours(P)
    h = IP.law_at_wall(nbr, np.array([0.5, 4.0, 4.0]), np.array([2.0, 2.0, 2.0]), h_max=10.0)
    assert np.allclose(h, [0.5, 0.5, 4.0])          # 1 away, inside the 0.5's passage: held; 30 away: its own


def test_the_estimate_matches_the_meshes_the_lab_made():
    # CFDREQ-61's calibration, measured on tree 0681eacdd (lab 2026-11-30): (law's wall triangles, made) and (held
    # columns' tetrahedra, made) on 123852 and 131564: the triangles within a tenth, the fill never much under what
    # gmsh made (the cell limit is a hard line) and at most about twice over it
    for law_tris, made in ((351_345, 385_534), (283_946, 302_192)):
        assert made / (IP.TRI_MADE_PER_LAW * law_tris) == pytest.approx(1.0, abs=0.1)
    for law_tets, made in ((2_171_732, 2_208_480), (3_227_578, 1_557_194)):
        assert 0.45 <= made / (IP.FILL_MADE_PER_LAW * law_tets) <= 1.05


def test_over_the_budget_the_passage_the_gate_judges_keeps_its_cells_across():
    # a tenth of the wall in 6 mm passages behind 50 mm openings, a budget the plan is over but the limit it is under:
    # the 6 mm passages (the gate's 5th percentile) keep 12.5 across - only past the limit do they give first
    P, F, R = _field()
    R = R.copy()
    R[: len(R) // 10] = 0.003
    kw = {"points": P, "faces": F, "port_diameters": [0.05, 0.05], "volume_m3": 3e-5, "wall_area_m2": 6e-3,
          "layers": 10}
    free = IP.make_sizes(radius=R, cell_limit=10 ** 12, **kw)
    held = IP.make_sizes(radius=R, soft_budget=int(0.5 * free["estimated_cells"]), cell_limit=10 ** 12, **kw)
    assert held["estimated_cells"] > held["budget"]
    assert 2 * 0.003 / held["h_min_m"] >= IP.CELLS_ACROSS_MIN - 1e-6


def test_the_wall_as_meshed_is_held_to_the_cell_limit():
    from meshpipeline.engines.bodyfit.internal_mesh import wall_allowed
    assert wall_allowed({"estimated_cells": 5_000_000, "budget": 4_000_000, "cell_limit": 8_000_000}) == 8_000_000
    assert wall_allowed({"estimated_cells": 5_000_000, "budget": 4_000_000}) == 5_000_000


def test_only_the_wetted_wall_is_planned(tmp_path):
    # a hollow part's staged wall is its whole metal skin: the points outside the fluid solid are not planned
    pytest.importorskip("OCP")
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    from meshpipeline.engines.bodyfit import internal as BI
    BRepTools.Write_s(BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)), 0.010, 0.1).Shape(),
                      str(tmp_path / "bodyfit_fluid.brep"))
    t = np.linspace(0, 2 * math.pi, 12, endpoint=False)
    inner = np.c_[0.010 * np.cos(t), 0.010 * np.sin(t), np.full(12, 0.05)]
    outer = np.c_[0.012 * np.cos(t), 0.012 * np.sin(t), np.full(12, 0.05)]
    wet = BI.wetted(tmp_path, np.vstack([inner, outer]))
    assert wet is not None and wet[:12].all() and not wet[12:].any()


def test_the_floor_never_starves_the_passage_the_gate_judges():
    # a 12 mm passage behind 55 mm openings: the openings' /40 floor (1.4 mm) would hold it to 9 across
    P, F, R = _field()
    R = np.full(len(R), 0.006)
    s = IP.make_sizes(points=P, faces=F, radius=R, port_diameters=[0.055, 0.055], volume_m3=3e-5, wall_area_m2=6e-3,
                      layers=5, cell_limit=10 ** 12)
    assert s["h_min_m"] == pytest.approx(0.012 / IP.CELLS_ACROSS)


def test_past_the_cell_limit_the_narrowest_passages_give_first():
    P, F, R = _field()
    R = R.copy()
    R[: len(R) // 10] = 0.003                       # a few narrow passages behind wide openings
    kw = {"points": P, "faces": F, "port_diameters": [0.05, 0.05], "volume_m3": 3e-5, "wall_area_m2": 6e-3,
          "layers": 10}
    free = IP.make_sizes(radius=R, cell_limit=10 ** 12, **kw)
    held = IP.make_sizes(radius=R, soft_budget=10, cell_limit=int(0.8 * free["estimated_cells"]), **kw)
    assert held["floor_m"] > free["floor_m"]                       # the narrow passages coarser...
    # ...the wide ones only at the cells-across floor (12.5), never coarsened together
    assert held["h_max_m"] == pytest.approx(free["h_max_m"] * IP.CELLS_ACROSS / IP.CELLS_ACROSS_MIN)


def test_a_size_holds_across_its_own_passage_before_it_grows(tmp_path):
    law = IP.SizeLaw(np.array([[0.0, 0, 0]]), np.array([1.0]), h_max=50.0, growth=1.2, hold=np.array([5.0]))
    assert law(4.0, 0.0, 0.0) == pytest.approx(1.0)              # inside the passage: its own size
    assert law(15.0, 0.0, 0.0) == pytest.approx(3.0)             # 10 past it: 1 + 0.2 x 10
    n = IP.write_sizes(tmp_path / "s.txt", np.zeros((2, 3)), np.ones(2), np.array([0.5, 0.7]))
    assert n == 2 and np.allclose(IP.read_hold(tmp_path / "s.txt"), [0.5, 0.7])


def test_the_plan_reads_its_passages_on_the_fluid_solid(tmp_path, monkeypatch):
    # CFDREQ-61: the fluid solid's own faces, wound out of the fluid, the caps at the openings left out: a 20 mm bore
    # reads its 10 mm radius (the staged wall read 123852's 12.2 mm side tubes as its 70 mm outlet)
    pytest.importorskip("OCP")
    pytest.importorskip("pyvista")
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    from meshpipeline.engines.bodyfit import internal as BI
    r, L = 0.01, 0.1
    from meshpipeline.engines import passage as PA
    monkeypatch.setattr(PA, "FIELD_EDGE_FRACTION", 1.0 / 40.0)     # a coarse read: seconds, not minutes
    monkeypatch.setattr(PA, "FIELD_MAX_POINTS", 3000)
    BRepTools.Write_s(BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)), r, L).Shape(),
                      str(tmp_path / "bodyfit_fluid.brep"))
    (tmp_path / "bodyfit_fluid.json").write_text(json.dumps({
        "bbox_m": [-r, -r, 0.0, r, r, L],
        "caps": [{"name": "in", "role": "inlet", "face_centroids": [[0.0, 0.0, 0.0]]},
                 {"name": "out", "role": "outlet", "face_centroids": [[0.0, 0.0, L]]}]}))
    field = BI.solid_passage_field(tmp_path)
    assert field is not None
    pts, rr = field
    assert np.all(np.abs(np.hypot(pts[:, 0], pts[:, 1]) - r) < 1e-3)          # the bore only, no cap points
    assert float(np.median(rr)) == pytest.approx(r, rel=0.1)
    # the plan sizes from it at its own points; without it, from the staged wall
    probe = np.array([[r, 0.0, L / 2]])
    got, which = BI.plan_field(probe, np.array([0.035]), field)
    assert which == "fluid solid" and got[0] == pytest.approx(r, rel=0.1)
    assert BI.plan_field(probe, np.array([0.035]), None)[1] == "staged wall"


def _internal_case(tmp_path, monkeypatch, recs: dict, probe: dict | None = None, **spec):
    """LAD-cfd-21 on the internal ladder: internal_run.run with each route's result faked (`recs`: name -> record,
    an exception to raise, or a callable); returns (module, the routes started in order)."""
    from meshpipeline.engines import passage as PA
    from meshpipeline.engines.bodyfit import internal_run as IR
    from meshpipeline.engines.bodyfit import runner as R
    monkeypatch.setattr(IR, "_stage", lambda ws, stage, **kw: (0, {"seconds": 1.0}))
    monkeypatch.setattr(IR, "fill_probe", lambda ws, **kw: dict(probe or {"ok": True, "hxt": True, "seconds": 1.0}))
    started: list[str] = []

    def once(ws, name, spec_, **kw):
        started.append(name)
        r = recs[name]
        if isinstance(r, BaseException):
            raise r
        if callable(r):
            r = r()
        if "mesh_ok" in r:
            (ws / "constant" / "polyMesh").mkdir(parents=True, exist_ok=True)
            (ws / "constant" / "polyMesh" / "owner").write_text(name)
        return {**r, "route": name}
    monkeypatch.setattr(IR, "_route_once", once)
    monkeypatch.setattr(R, "_census", lambda *a, **kw: {})
    monkeypatch.setattr(R, "export_volume_vtk", lambda *a, **kw: None)
    monkeypatch.setattr(PA, "passage_of_polymesh", lambda *a, **kw: {})
    full = {"wall_name": "wall", "layers": 5, "first_m": 1e-4, "layer_growth": 1.2, "interior_point": [0, 0, 0], **spec}
    return IR, started, full


def _ok(failed=0, full=95.0):
    return {"mesh_ok": not failed, "fatal": [], "failed_checks": failed, "severe_non_ortho_faces": 0,
            "faces": 1_000_000, "layer_area_full_pct": full}


@pytest.mark.parametrize("stop", ["memory", "stall"])
def test_an_internal_route_stopped_by_memory_or_a_stall_ends_only_that_route(tmp_path, monkeypatch, stop):
    import subprocess

    from meshpipeline.sandbox.safe_exec import MemoryExpired
    exc = MemoryExpired(["iP"], 60, used_gib=19.5, limit_gib=20.0) if stop == "memory" else \
        subprocess.TimeoutExpired(["iP"], 60)
    IR, started, spec = _internal_case(tmp_path, monkeypatch, {"iP": exc, "iP1": exc, "iA": _ok(failed=1),
                                                               "iB": _ok(failed=2)})
    out = IR.run(tmp_path, spec, bashrc="")
    # INT-tmp11: iB (the probe's fill) before iA; INT-tmp48: a stopped route is followed by the next planned one
    assert started == ["iP", "iP1", "iB", "iA"]
    routes = {r["route"]: r for r in out["bodyfit"]["routes"]}
    assert routes["iP"]["stopped"] == stop and out["bodyfit"]["pick"]["route"] == "iA"
    assert (tmp_path / "constant" / "polyMesh" / "owner").read_text() == "iA" and not out.get("out_of_memory")


def test_nothing_built_internally_and_out_of_memory_says_so(tmp_path, monkeypatch):
    from meshpipeline.sandbox.safe_exec import MemoryExpired
    mem = MemoryExpired(["iP"], 60, used_gib=19.5, limit_gib=20.0)
    IR, started, spec = _internal_case(tmp_path, monkeypatch, {"iP": mem, "iP1": mem, "iA": {"why": "gmsh stopped"},
                                                               "iB": {"why": "gmsh stopped"}})
    out = IR.run(tmp_path, spec, bashrc="")
    assert out["rc"] != 0 and out["out_of_memory"] and out["used_gib"] == pytest.approx(19.5)


def test_an_internal_wall_hxt_cannot_fill_skips_ip_and_keeps_ip1(tmp_path, monkeypatch):
    IR, started, spec = _internal_case(tmp_path, monkeypatch, {"iP": _ok(), "iP1": _ok(), "iA": _ok(), "iB": _ok()},
                                       probe={"ok": True, "hxt": False, "why": None, "seconds": 3.0})
    out = IR.run(tmp_path, spec, bashrc="")
    assert started == ["iP1"] and out["bodyfit"]["pick"]["route"] == "iP1"
    assert "fill probe" in {r["route"]: r for r in out["bodyfit"]["routes"]}["iP"]["why"]


def test_with_no_mesh_from_any_planned_route_the_internal_routes_step_aside(tmp_path, monkeypatch):
    import time as _t

    def slow():
        _t.sleep(0.3)
        return {"why": "the layer stack or its fill stopped"}

    def none():
        return {"why": "gmsh stopped"}
    # INT-tmp48: every planned route runs to its end (slow or not) and gives nothing: the hex core steps aside
    IR, started, spec = _internal_case(tmp_path, monkeypatch, {"iP": slow, "iP1": none, "iA": none, "iB": none})
    out = IR.run(tmp_path, spec, bashrc="")
    assert started == ["iP", "iP1", "iB", "iA"] and out["rc"] != 0
    assert out["bodyfit"]["ladder"]["stepped_aside"]


def test_with_a_sound_internal_mesh_ib_still_runs_however_long_ip_took(tmp_path, monkeypatch):
    import time as _t

    def slow_missed():
        _t.sleep(0.3)
        return _ok(failed=1)
    IR, started, spec = _internal_case(tmp_path, monkeypatch, {"iP": slow_missed, "iP1": _ok(), "iA": _ok(),
                                                               "iB": _ok()},
                                       probe={"ok": True, "hxt": True, "seconds": 0.01})
    out = IR.run(tmp_path, spec, bashrc="")
    # INT-tmp11: after a sound layer route, iB (its fill already built) - iA is not run on a sound iP
    assert started == ["iP", "iB"] and out["bodyfit"]["pick"]["route"] == "iB"
    assert not out["bodyfit"]["ladder"].get("stepped_aside")


def test_a_clean_internal_mesh_ends_the_ladder_at_once(tmp_path, monkeypatch):
    IR, started, spec = _internal_case(tmp_path, monkeypatch, {"iP": _ok(), "iP1": _ok(), "iA": _ok(), "iB": _ok()})
    out = IR.run(tmp_path, spec, bashrc="")
    assert started == ["iP"] and out["bodyfit"]["pick"]["route"] == "iP"


def test_a_cap_the_rim_layers_would_push_out_of_the_part_is_measured_before_route_ia_builds_it():
    # LAD-cfd-25: 131564's inlet met its wall tangentially; the stack leant out and the cap bulged 1.12 mm out
    from meshpipeline.engines.bodyfit import internal_mesh as IM
    X = np.array([[0.0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]])
    T = np.array([[0, 1, 2], [1, 3, 2]])                      # the stack grows along +z
    sc = np.ones(4)
    out = IM.cap_bulge(X, T, sc, 0.5, [("in", np.array([0, 1]), np.array([0.0, 0.0, 1.0]), 2.0)])
    assert out[0][0] == "in" and out[0][1] == pytest.approx(0.5) and out[0][2] == pytest.approx(1.0)
    beside = IM.cap_bulge(X, T, sc, 0.5, [("in", np.array([0, 1]), np.array([1.0, 0.0, 0.0]), 2.0)])
    assert beside[0][1] == pytest.approx(0.0)                   # the stack runs along the opening's plane: no bulge


def test_the_meshed_wall_is_read_by_the_gates_own_ruler():
    # CFDREQ-61 (GATE_FLOOR): a 20 mm bore wound out of the fluid reads its width over its mean wall edge
    pytest.importorskip("vtk")
    from meshpipeline.engines import passage as PA
    from meshpipeline.engines.bodyfit import internal_mesh as IM
    P, F, _R = _field(n=400, r=0.01, length=0.1)
    across = IM.gate_reading(P, F)
    mid = (P[:, 2] > 0.02) & (P[:, 2] < 0.08)              # away from the open ends
    expect = 0.02 / PA.mean_edge(P, PA.triangle_edges(F))
    assert np.allclose(across[mid], expect[mid], rtol=0.15)


def test_where_the_gate_would_read_under_its_floor_the_plans_size_shrinks_by_reading_over_aim():
    # the 12 board parts that read under 12 (8.0-11.6 at the 5th percentile) on tree 24743d7a: each spot's size is
    # scaled by its reading / 13, so the same inflation gives 13 back; a spot reading 12.5 or more is left alone
    from meshpipeline.engines.bodyfit import internal_mesh as IM
    readings = np.array([8.0, 8.5, 9.1, 10.5, 11.6, 12.5, 16.1])
    pts = np.c_[np.arange(len(readings)) * 10.0, np.zeros(len(readings)), np.zeros(len(readings))]
    sizes = np.full(len(readings), 2.0)
    new, n = IM.gate_scaled_sizes(pts, sizes, pts, readings, aim=13.0)
    assert n == 5
    assert np.allclose(new[:5], 2.0 * readings[:5] / 13.0) and np.allclose(new[5:], 2.0)
    assert np.all(readings[:5] * (sizes[:5] / new[:5]) == pytest.approx(13.0))


def test_the_fluid_side_of_the_openings_is_kept_from_a_fluid_solid_in_two_volumes(tmp_path):
    # INS-50 (161951, 171119): a second volume beyond the inlet turned its cap into an inner face and the opening
    # vanished ("no CAD face found for the opening inlet"); the volumes beyond an opening are dropped
    from meshpipeline.engines.bodyfit import internal_mesh as IM
    assert IM.fluid_side([1, 2], {7: [1, 2]}, {7}, 1) == {1}            # across the inlet's cap: dropped
    assert IM.fluid_side([1, 2], {8: [1, 2]}, {7}, 1) == {1, 2}         # across an inner face: one fluid
    assert IM.fluid_side([1, 2], {7: [1, 2]}, {7}, None) == {1, 2}      # no seed: as before
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    from OCP.BRep import BRep_Builder
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Pnt
    from OCP.TopoDS import TopoDS_Compound
    comp = TopoDS_Compound()
    b = BRep_Builder()
    b.MakeCompound(comp)
    b.Add(comp, BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 0.1, 0.05, 0.05).Shape())         # the fluid
    b.Add(comp, BRepPrimAPI_MakeBox(gp_Pnt(0.1, 0, 0), 0.02, 0.05, 0.05).Shape())      # beyond the inlet
    BRepTools.Write_s(comp, str(tmp_path / "bodyfit_fluid.brep"))
    (tmp_path / "bodyfit_fluid.json").write_text(json.dumps({"caps": [
        {"name": "inlet", "role": "inlet", "face_centroids": [[0.1, 0.025, 0.025]]},
        {"name": "outlet", "role": "outlet", "face_centroids": [[0.0, 0.025, 0.025]]}]}))
    P = np.array([[0.05, 0.0, 0.025], [0.05, 0.05, 0.025], [0.05, 0.025, 0.0], [0.05, 0.025, 0.05]])
    IP.write_sizes(tmp_path / IP.SIZE_FILE, P, np.full(len(P), 0.01))
    spec = {"wall_name": "wall", "size_file": IP.SIZE_FILE, "min_m": 0.005, "max_m": 0.02, "layers": 0,
            "interior_point": [0.05, 0.025, 0.025]}
    rec: dict = {}
    assert IM.surface(tmp_path, spec, rec) == 0, rec
    assert rec["volumes_beyond_openings_dropped"] == 1 and rec["surfaces"]["inlet"] == 1


def test_a_gate_refined_wall_no_filler_fills_goes_back_to_the_plans_sizes(tmp_path, monkeypatch):
    # 147264: HXT, Delaunay and the frontal filler all stopped on the wall the gate pass made finer
    from meshpipeline.engines.bodyfit import internal_mesh as IM
    from meshpipeline.engines.bodyfit import internal_run as IR
    (tmp_path / IM.SIZE_PLAN_FILE).write_text("planned")
    (tmp_path / "bodyfit_size.txt").write_text("refined")
    spec = {"size_file": "bodyfit_size.txt", "wall_name": "wall"}
    staged = []
    monkeypatch.setattr(IR, "fill_probe", lambda ws, **kw: {"ok": False, "why": "every 3D algorithm failed"})
    monkeypatch.setattr(IR, "_stage", lambda ws, stage, **kw: (staged.append(stage), (0, {"triangles": 10}))[1])
    record: dict = {}
    rc, surf = IR._undo_gate_if_unfillable(tmp_path, spec, {"gate_points_scaled": 5}, record, threads=1)
    assert rc == 0 and staged == ["isurface"] and record["gate_undone_unfillable"]
    assert (tmp_path / "bodyfit_size.txt").read_text() == "planned"
    assert json.loads((tmp_path / "bodyfit_spec.json").read_text())["gate_passes"] == 0
    # a refined wall that fills is kept
    monkeypatch.setattr(IR, "fill_probe", lambda ws, **kw: {"ok": True})
    rc, surf = IR._undo_gate_if_unfillable(tmp_path, spec, {"gate_points_scaled": 5}, {}, threads=1)
    assert rc == 0 and surf == {"gate_points_scaled": 5}


def test_the_core_quality_pass_moves_only_the_fills_inside_nodes(tmp_path):
    # LAD-cfd-25 (CORE_OPTIMISERS): route iP's fill optimised by gmsh's own and Netgen's optimisers still
    # stitches to the prisms - every boundary face on a patch, none shared by three cells
    pytest.importorskip("OCP")
    pytest.importorskip("gmsh")
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    from meshpipeline.engines.bodyfit import fluid_solid as FS
    from meshpipeline.engines.bodyfit import internal_mesh as IM
    r, R, L = 0.01, 0.012, 0.06
    ax = gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1))
    part = BRepAlgoAPI_Cut(BRepPrimAPI_MakeCylinder(ax, R, L).Shape(), BRepPrimAPI_MakeCylinder(ax, r, L).Shape()).Shape()
    BRepTools.Write_s(part, str(tmp_path / "part.brep"))

    def port(name, role, z, nz):
        t = np.linspace(0, 2 * math.pi, 48, endpoint=False)
        return {"name": name, "role": role, "centroid": [0, 0, z], "normal": [0, 0, nz], "area": math.pi * r * r,
                "rim": np.c_[r * np.cos(t), r * np.sin(t), np.full(48, z)].tolist()}
    rec = FS.build({"cad": str(tmp_path / "part.brep"), "scale": 1.0, "parallel": False,
                    "ports": [port("in", "inlet", 0.0, -1), port("out", "outlet", L, 1)]}, tmp_path)
    (tmp_path / FS.RECORD_FILE).write_text(json.dumps(rec))
    P, F, _Rr = _field(n=400, r=r, length=L)
    IP.write_sizes(tmp_path / IP.SIZE_FILE, P, np.full(len(P), 0.003))
    spec = {"flow": "internal", "wall_name": "wall", "size_file": IP.SIZE_FILE, "min_m": 0.0005, "max_m": 0.004,
            "layers": 3, "first_m": 0.0003, "layer_growth": 1.2, "interior_point": [0, 0, L / 2],
            "core_optimisers": ["", "Netgen"], "gate_passes": 0}
    (tmp_path / "bodyfit_spec.json").write_text(json.dumps(spec))
    for stage in ("isurface", "iP"):
        assert IM.main([str(tmp_path), stage, "1"]) == 0, json.loads((tmp_path / f"bodyfit_{stage}.json").read_text())
    rp = json.loads((tmp_path / "bodyfit_iP.json").read_text())
    assert rp["core_optimisers"] == ["", "Netgen"] and rp["ok"]
    assert rp["stitch_boundary_faces_off_every_patch"] == 0 and rp["stitch_faces_shared_by_3_or_more"] == 0


def test_the_gate_pass_may_lower_the_plans_floor_but_never_a_typed_one_or_a_wall_function_floor():
    # 184527 on the board: every plan size sat at the floor (0.54 mm) and the gate pass's scaling was clamped back to
    # it - the reading stayed 8.0; 168427's 4.3 mm floor is the wall-function stack's own (CFDREQ-18) and stands
    from meshpipeline.engines.bodyfit import internal_mesh as IM
    assert IM.gate_may_lower_floor({"layer_treatment": "resolved"})
    assert not IM.gate_may_lower_floor({"layer_treatment": "resolved", "min_typed": True})
    assert not IM.gate_may_lower_floor({"layer_treatment": "functions"})


def test_the_fills_worst_angle_is_read_on_the_faces_two_tets_share():
    # LAD-cfd-25: the optimised core fill is kept only when this reading got better
    from meshpipeline.engines.bodyfit import internal_mesh as IM
    xyz = np.array([[0, 0, 1.0], [1, 0, 0], [0, 1, 0], [-1, -1, 0], [0, 0, -1.0]])
    tets = np.array([[0, 1, 2, 3], [1, 2, 3, 4]])
    assert IM.fill_worst_angle(xyz, tets) < 1e-6
    xyz[4] = [1.0, 1.0, -1.0]
    assert abs(IM.fill_worst_angle(xyz, tets) - math.degrees(math.atan2(math.sqrt(2), 2))) < 1e-6
    assert IM.fill_worst_angle(xyz, tets[:1]) == 0.0


def test_route_ib_layer_ranks_come_from_the_job_not_the_machine(monkeypatch):
    # repeatable on any machine: iB's snappy layers ran on as many ranks as the machine had cores
    from meshpipeline.engines import determinism as det
    from meshpipeline.engines.bodyfit import internal_run as IR
    monkeypatch.setattr(det, "cpu_quota", lambda: 6)
    monkeypatch.setattr(det, "_SNAPPY_RANKS", None, raising=False)
    import os
    if hasattr(os, "sched_getaffinity"):
        monkeypatch.setattr(os, "sched_getaffinity", lambda _pid: set(range(64)))
    # (LAD-cfd-tmp73: from the plan's machine - the standard machine's vCPUs with no plan - never the box's cores)
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    assert IR.ib_layer_ranks() == det.snappy_ranks(BM.tier_cpus({}), 0)[0]
    monkeypatch.setattr(det, "cpu_quota", lambda: 3)
    assert IR.ib_layer_ranks() == det.snappy_ranks(BM.tier_cpus({}), 0)[0]


def test_the_gate_pass_adds_its_own_size_points_where_the_plans_are_too_far_to_reach():
    # CFDREQ-61: a wall node reading 8 across where the law has grown from a size point far off gets a point of its own
    # asking the size that puts the aim across its passage, held across it - and the size file keeps it whole
    from meshpipeline.engines.bodyfit import internal_mesh as IM
    law = IP.SizeLaw(np.array([[0.0, 0.0, 0.0]]), np.array([1.0]), 2.0)
    nodes = np.array([[5.0, 0.0, 0.0], [5.1, 0.0, 0.0], [0.0, 0.0, 0.0]])
    pts, sizes, holds = IM.gate_added_points(law, nodes, np.array([8.0, 8.0, 20.0]), 12.5)
    assert len(pts) == 1 and sizes[0] == pytest.approx(2.0 * 8.0 / 12.5) and holds[0] == pytest.approx(8.0)
    law2 = IP.SizeLaw(np.vstack([[[0.0, 0.0, 0.0]], pts]), np.r_[1.0, sizes], 2.0, hold=np.r_[0.0, holds])
    assert law2.many(nodes[:2]).max() == pytest.approx(1.28)


def test_the_gate_passs_size_file_is_written_whole(tmp_path):
    n = IP.SIZE_POINTS_MAX + 10
    P = np.c_[np.arange(n, dtype=float), np.zeros(n), np.zeros(n)]
    assert IP.write_sizes(tmp_path / "a.txt", P, np.ones(n)) == IP.SIZE_POINTS_MAX
    assert IP.write_sizes(tmp_path / "b.txt", P, np.ones(n), cap=False) == n


def test_the_gate_pass_predicts_the_wall_it_would_make_before_meshing_it():
    # CFDREQ-61: 170318 meshed a wall past the cell limit for 52 minutes and undid it; the count is predicted first
    from meshpipeline.engines.bodyfit import internal_mesh as IM
    a = np.array([1.0, 1.0, 2.0])
    h = np.array([1.0, 1.0, 1.0])
    assert IM.wall_triangles_predicted(1000, a, h, h) == 1000
    assert IM.wall_triangles_predicted(1000, a, h, h / math.sqrt(2.0)) == 2000
    assert IM.wall_triangles_predicted(1000, a, h, np.array([0.5, 1.0, 1.0])) == 1750


def test_the_finer_walls_fill_is_probed_only_when_the_gate_pass_kept_it():
    from meshpipeline.engines.bodyfit import internal_run as IR
    assert IR.gate_changed_wall({"gate_points_scaled": 5})
    assert not IR.gate_changed_wall({"gate_points_scaled": 0})
    for k in ("gate_skipped_at_limit", "gate_undone_at_limit", "gate_undone_after_error"):
        assert not IR.gate_changed_wall({"gate_points_scaled": 5, k: True})


def test_the_layer_top_is_cut_where_it_would_cross_an_opening_cap():
    # LAD-cfd-25 (prism_layers.build closing): 157383 / 157702 - the layer top lifted through a cap, no filler filled it
    from meshpipeline.engines.bodyfit import prism_layers as PL
    k = 12
    g = np.linspace(0.0, 11.0, k)
    xx, yy = np.meshgrid(g, g)
    V = np.c_[xx.ravel(), yy.ravel(), np.zeros(k * k)]
    T = []
    for i in range(k - 1):
        for j in range(k - 1):
            a, b, c, d = i * k + j, i * k + j + 1, (i + 1) * k + j, (i + 1) * k + j + 1
            T += [(a, b, d), (a, d, c)]
    T = np.array(T)
    first, growth, n = 0.2, 1.2, 3
    total = float(PL.stack_heights(first, growth, n)[-1])
    # a cap standing across the middle (the plane x = 5.5), from under the layer top to well over it: the top
    # passes through it, as at a rim the wall meets almost along the opening
    cap_p = np.array([[5.5, 3.0, 0.3 * total], [5.5, 8.0, 0.3 * total], [5.5, 5.5, 3.0 * total]])
    closing = (cap_p, np.array([[len(V), len(V) + 1, len(V) + 2]]))
    rec: dict = {}
    stack = PL.build(V, T, first=first, growth=growth, n=n, rec=rec, closing=closing)
    assert rec["filler_crossings_pass_0"] > 0
    Pf, F = stack.filler_surface()
    Fc = np.vstack([F, np.array([[len(Pf), len(Pf) + 1, len(Pf) + 2]])])
    left = PL.crossing_triangles(np.vstack([Pf, cap_p]), Fc)
    assert not len(left[left < len(F)])


def test_closed_faces_are_split_before_gmsh_and_a_part_without_any_is_left_as_it_is(tmp_path):
    # LAD-cfd-25 (split_closed_faces): 145189 / 147264 - gmsh's "Impossible to mesh periodic surface" on closed faces
    pytest.importorskip("OCP")
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    from meshpipeline.engines.bodyfit import internal_mesh as IM
    cyl, box = tmp_path / "cyl.brep", tmp_path / "box.brep"
    BRepTools.Write_s(BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)), 0.01, 0.05).Shape(), str(cyl))
    BRepTools.Write_s(BRepPrimAPI_MakeBox(0.01, 0.02, 0.03).Shape(), str(box))
    rec: dict = {}
    assert IM.split_closed_faces(cyl, tmp_path / "s.brep", rec) == tmp_path / "s.brep"
    assert rec["closed_faces_split"][1] > rec["closed_faces_split"][0] == 3
    rec2: dict = {}
    assert IM.split_closed_faces(box, tmp_path / "b.brep", rec2) == box and not rec2


def test_a_split_that_breaks_a_valid_solid_is_not_kept(tmp_path, monkeypatch):
    # 12_y_manifold: the split solid failed OpenCASCADE's check, gmsh's wall crossed itself and no 3D algorithm meshed
    # it; the solid as built meshed. A split that breaks a valid solid is refused and the solid meshes as built
    pytest.importorskip("OCP")
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    from meshpipeline.engines.bodyfit import internal_mesh as IM
    cyl = tmp_path / "cyl.brep"
    BRepTools.Write_s(BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)), 0.01, 0.05).Shape(), str(cyl))
    seen: list = []

    def valid(shape):                       # the solid as built passes, its split does not
        seen.append(shape)
        return len(seen) == 1
    monkeypatch.setattr(IM, "solid_valid", valid)
    rec: dict = {}
    assert IM.split_closed_faces(cyl, tmp_path / "s.brep", rec) == cyl
    assert rec == {"closed_faces_split_refused": [3, rec["closed_faces_split_refused"][1]]}
    assert rec["closed_faces_split_refused"][1] > 3 and not (tmp_path / "s.brep").exists()


def test_the_internal_fill_grows_from_the_layer_top_as_the_hex_core_band_does():
    # LAD-cfd-tmp9: a thin last layer (0.1 mm under a 4 mm wall cell) asks the band's finest cell, half the wall cell;
    # it grows linearly to the wall cell over 1.5 wall cells; past that the plan's own law stands
    import numpy as np

    from meshpipeline.engines.bodyfit import internal_mesh as IM
    rec: dict = {}
    cb = IM.top_band_law(lambda *a: 10.0, np.array([[0.0, 0.0, 0.0], [100.0, 0.0, 0.0]]), np.array([4.0, 4.0]),
                         np.array([0.1, 1.0]), rec)
    assert cb(3, 1, 0.0, 0.0, 0.0, 1e22) == 2.0                      # thin last layer: half the wall cell
    assert abs(cb(3, 1, 0.0, 3.0, 0.0, 1e22) - 3.0) < 1e-9          # halfway up the band
    assert cb(3, 1, 0.0, 7.0, 0.0, 1e22) == 10.0                     # past the band: the plan's law
    assert cb(3, 1, 100.0, 0.0, 0.0, 1e22) == 4.0                    # a thick last layer: the wall cell
    assert rec["top_band_rule"] == IM.RULE_TOP_BAND and rec["top_band_finer_share"] == 0.5


def test_a_route_that_stages_its_own_cad_gives_the_fluid_staging_its_scale(tmp_path):
    """A family or study worker has no run geometry: the internal staging reads the CAD's scale from the route's own
    staged record (19 Dec lab: every pipe level failed with "CAD tessellation needs the OCC-output coordinate state")."""
    from meshpipeline.engines.bodyfit import internal as I
    from meshpipeline.engines.bodyfit.staging import CAD_RECORD
    (tmp_path / CAD_RECORD).write_text(json.dumps({"file": "bodyfit_input.step", "to_metres": 0.0254}))
    got = I._prepared({}, tmp_path)
    assert got is not None and got.already_normalised and math.isclose(got.to_metres, 0.0254)
    assert I._prepared({}, tmp_path / "none") is None
