# Responsibility: Verify the body-fitted route's pure rules: the wall cell (PLAN-cfd-9), the layer stack (CFDREQ-55), the A-then-B pick (LAD-cfd-17), the not-closed words, the box faces and the native record's reading.
# Boundaries: pure functions and small files only; no mesher runs.
from __future__ import annotations

import json

import numpy as np
import pytest

from meshpipeline.engines.bodyfit import plan as P


def test_the_wall_cell_follows_the_body_size_not_its_length_along_the_flow():
    # a rotor: 100 mm across, 19 mm along the flow - sized on its 100 mm, never on the 19 mm
    h, why = P.wall_size(0.100, None)
    assert h == pytest.approx(0.100 / P.WALL_DIVISIONS)
    assert "size" in why


def test_a_thin_part_makes_the_wall_cell_finer_but_never_under_the_floor():
    h, why = P.wall_size(0.064, 0.0002)          # a 0.2 mm fin on a 64 mm body: 0.8 mm cells (4 x 0.2), not 1 mm
    assert h == pytest.approx(0.0008)
    assert "four times the body's narrowest width" in why
    h, _ = P.wall_size(0.064, 0.0004)            # PLAN-cfd-9 amended: a 0.4 mm fin no longer sets it (1.6 mm > 1 mm)
    assert h == pytest.approx(0.001)             # - its own edges get half its thickness (PLAN-cfd-10)
    h, why = P.wall_size(0.064, 1e-6)            # a sliver reading: held at D / 400
    assert h == pytest.approx(0.064 / P.MIN_WALL_DIVISIONS)
    h, _ = P.wall_size(0.064, 0.05)              # a thick body: the size rule alone
    assert h == pytest.approx(0.001)


def test_the_far_and_wake_cells_scale_with_the_ruler_and_never_go_under_the_wall_cell():
    assert P.far_size(0.06, 0.001) == pytest.approx(0.03)
    assert P.far_size(0.001, 0.002) == pytest.approx(0.002)
    assert P.wake_size(0.064, 0.001) == pytest.approx(0.002)
    assert P.wake_size(0.640, 0.001) == pytest.approx(0.02)


def test_the_wake_box_runs_downstream_of_the_body_inside_the_domain():
    lo, hi = P.wake_box([0, 0, 0], [1, 0.2, 0.1], 0, 1, 1.0, [-10, -10, -10], [1.5, 10, 10])
    assert lo[0] == 0 and hi[0] == 1.5                       # cut at the outlet
    assert lo[1] == pytest.approx(-0.1) and hi[1] == pytest.approx(0.3)
    lo, hi = P.wake_box([0, 0, 0], [1, 0.2, 0.1], 0, -1, 1.0, [-10, -10, -10], [10, 10, 10])
    assert hi[0] == 1 and lo[0] == pytest.approx(-2.0)       # flow toward -x: the wake is on the low side


def test_the_budget_coarsens_the_wall_cell_and_says_so():
    h, est, words = P.fit_budget(wall_m=0.001, budget=1000, estimate=lambda hh: int(4000 * (0.001 / hh) ** 2))
    assert h > 0.001 and est <= 1000 and "coarser" in words
    h, est, words = P.fit_budget(wall_m=0.001, budget=10**9, estimate=lambda hh: 5000)
    assert h == 0.001 and words == ""


def test_with_nothing_asked_the_stack_is_ours():
    lay = P.layer_plan(None, 0.001, 0.06, "the body's length along the flow")
    assert lay["layers"] == P.DEFAULT_LAYERS
    top = lay["first_m"] * lay["growth"] ** (lay["layers"] - 1)
    assert top == pytest.approx(P.LAST_LAYER_REL * 0.001)


def _ask(layers: dict, physics: dict | None = None, rows=()):
    from meshpipeline.engines.cfd_requirements import Ask
    return Ask({"layers": layers, "physics": physics or {}, "rows": list(rows)}, "bodyfit")


def test_a_count_and_first_height_the_user_gave_are_built():
    ask = _ask({"count": 6, "first_mm": 0.02, "growth": 1.15},
               rows=[{"id": "r1", "field": "layers:count", "asked": "6 layers"},
                     {"id": "r2", "field": "layers:first_height", "asked": "0.02 mm"}])
    lay = P.layer_plan(ask, 0.001, 0.06, "the body's length along the flow")
    assert lay["layers"] == 6 and lay["first_m"] == pytest.approx(2e-5) and lay["growth"] == 1.15
    assert ask.rows["r1"]["status"] == "applied" and ask.rows["r2"]["status"] == "applied"


def test_a_resolved_wall_from_the_conditions_gets_a_y_plus_one_first_layer():
    ask = _ask({"y_plus": 1.0, "treatment": "resolved"}, {"fluid": "air", "velocity_ms": 40.0, "flow": "external"},
               rows=[{"id": "c1", "field": "layers:y_plus", "asked": "y+ about 1"}])
    lay = P.layer_plan(ask, 0.002, 1.0, "the body's length along the flow")
    assert 1e-6 < lay["first_m"] < 5e-5
    assert lay["layers"] >= 5
    assert ask.rows["c1"]["status"] in ("applied", "nearest")


def test_no_layers_asked_builds_none():
    ask = _ask({"count": 0}, rows=[{"id": "r1", "field": "layers:count", "asked": "no layers"}])
    assert P.layer_plan(ask, 0.001, 0.06, "x")["layers"] == 0


def test_route_a_passing_every_check_is_delivered_and_b_is_not_needed():
    assert P.pick({"mesh_ok": True, "fatal": []}, None)[0] == "A"


def test_route_b_is_delivered_when_a_missed_a_check_and_b_passed():
    k, why = P.pick({"mesh_ok": False, "fatal": [], "failed_checks": 1}, {"mesh_ok": True, "fatal": []})
    assert k == "B" and "second method" in why


def test_neither_passing_delivers_the_sound_one_with_fewer_misses_then_more_layers():
    a = {"mesh_ok": False, "fatal": ["negative volumes"], "failed_checks": 3}
    b = {"mesh_ok": False, "fatal": [], "failed_checks": 1, "layer_area_full_pct": 90}
    assert P.pick(a, b)[0] == "B"
    a = {"mesh_ok": False, "fatal": [], "failed_checks": 1, "layer_area_full_pct": 99}
    assert P.pick(a, b)[0] == "A"
    assert P.pick({"mesh_ok": False, "fatal": ["x"]}, {"mesh_ok": False, "fatal": ["y"]})[0] is None
    assert P.pick(None, None)[0] is None


def test_the_not_closed_words_are_plain_and_say_the_way_on():
    w = P.not_closed_words(166, 214, user_named=False)
    assert w == ("Your file is not one closed solid (it has 166 loose faces and 214 open edges), so hex core "
                 "cannot wrap it. The standard mesher builds this mesh instead.")
    w = P.not_closed_words(0, 1, user_named=True)
    assert "(it has 1 open edge)" in w and w.endswith("Upload it as a closed solid, or pick another mesher.")


def test_the_spec_round_trips(tmp_path):
    P.write_spec(tmp_path, {"wall_m": 0.001, "layers": 5})
    assert P.read_spec(tmp_path) == {"wall_m": 0.001, "layers": 5}
    assert P.read_spec(tmp_path / "nowhere") == {}


def test_the_width_measure_reads_a_plate_thickness():
    from meshpipeline.engines.bodyfit.staging import narrowest_width, surface_facts
    # a 100 x 50 x 2 mm plate as 12 triangles (metres)
    lo, hi = np.array([0, 0, 0]), np.array([0.1, 0.05, 0.002])
    c = [np.array([(lo, hi)[i][0], (lo, hi)[j][1], (lo, hi)[k][2]]) for i in (0, 1) for j in (0, 1) for k in (0, 1)]
    q = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    tris = np.array([[c[a], c[b], c[d]] for a, b, cc, d in q for (a, b, d) in ((a, b, cc), (a, cc, d))])
    f = surface_facts(tris)
    assert f["extent"] == pytest.approx(0.1)
    assert f["area"] == pytest.approx(2 * (0.1 * 0.05 + 0.1 * 0.002 + 0.05 * 0.002))
    assert narrowest_width(tris) == pytest.approx(0.002, rel=0.05)


def test_the_review_surface_names_the_body_and_the_box(tmp_path):
    from meshpipeline.cad.stl_io import read_stl_solids
    from meshpipeline.engines.bodyfit.driver import _review_stl
    tri = np.array([[[0, 0, 0], [1, 0, 0], [0, 1, 0]]], float)
    _review_stl(tmp_path, tri, "body", "farfield", [-1, -1, -1], [2, 2, 2])
    solids = read_stl_solids(tmp_path / "bodyfit_review.stl")
    assert set(solids) == {"body", "farfield"} and len(solids["farfield"]) == 12


def test_the_patch_names_are_the_intakes():
    from meshpipeline.engines.bodyfit.driver import _names
    assert _names([{"name": "car", "type": "wall"}, {"name": "far", "type": "farfield"}]) == {
        "wall_name": "car", "far_name": "far"}
    got = _names([{"name": "car", "type": "wall"}, {"name": "in", "type": "inlet"}, {"name": "out", "type": "outlet"}])
    assert got == {"wall_name": "car", "far_name": "farfield", "inlet_name": "in", "outlet_name": "out"}
    assert _names([]) == {"wall_name": "body", "far_name": "farfield"}


def test_the_layers_only_dict_carries_the_plan(tmp_path):
    from meshpipeline.engines.bodyfit.runner import snappy_layers_dict
    d = snappy_layers_dict({"domain_min": [-1, -1, -1], "domain_max": [1, 1, 1], "layers": 7, "layer_growth": 1.2,
                            "first_m": 1.5e-5, "wall_name": "body"})
    assert "castellatedMesh false; snap false; addLayers true;" in d
    assert "body { nSurfaceLayers 7; }" in d and "firstLayerThickness 1.5e-05;" in d


def test_the_finalize_counts_layers_against_the_plan(tmp_path):
    from meshpipeline.engines.bodyfit.finalize import planned_first_of, requested_layers_for
    (tmp_path / P.SPEC_FILE).write_text(json.dumps({"layers": 8, "first_m": 2e-5}))
    assert requested_layers_for(tmp_path) == (8, 0, 8)
    assert planned_first_of(tmp_path) == pytest.approx(2e-5)


def test_a_thin_first_layer_still_meets_the_wall_cell():
    n, g = P.reach_core(1.5e-5, 0.0005, 10, 1.2)
    assert 1.5e-5 * g ** (n - 1) >= P.TOP_MIN_REL * 0.0005 * (1 - 1e-9)
    assert P.stack_height(1.5e-5, g, n) <= P.MAX_STACK_REL * 0.0005 * (1 + 1e-9)
    assert n <= P.MAX_LAYERS and g <= P.MAX_GROWTH
    assert P.reach_core(1.5e-5, 0.0005, 10, 1.2, growth_fixed=True)[1] == 1.2
    assert P.reach_core(1e-4, 0.0005, 5, 1.2) == (5, 1.2)            # already there: unchanged


def test_a_route_a_mesh_with_faces_past_70_degrees_sends_the_run_to_route_b():
    a = {"mesh_ok": True, "fatal": [], "failed_checks": 0, "severe_non_ortho_faces": 1248}
    assert P.pick(a, None)[0] == "A"                       # B not run or no mesh: the sound A, said
    assert "past 70 degrees" in P.pick(a, None)[1]
    assert P.pick(a, {"mesh_ok": True, "fatal": [], "severe_non_ortho_faces": 0})[0] == "B"
    b = {"mesh_ok": True, "fatal": [], "failed_checks": 0, "severe_non_ortho_faces": 3000}
    assert P.pick(a, b)[0] == "A"


def test_a_route_that_lost_its_stack_is_weighed_after_one_that_kept_it():
    # the rotor (lab, 30 Nov): A missed a check with the full stack on 82% of the wall, B passed every check with it
    # on 0.6%
    a = {"mesh_ok": False, "fatal": [], "failed_checks": 1, "severe_non_ortho_faces": 517, "layer_area_full_pct": 82.2}
    b = {"mesh_ok": True, "fatal": [], "failed_checks": 0, "severe_non_ortho_faces": 52, "layer_area_full_pct": 0.56}
    k, why = P.pick(a, b)
    assert k == "A" and "1 check missed" in why
    k, why = P.pick({**a, "layer_area_full_pct": 10.0}, b)
    assert k == "B" and "full layer stack on 1% of the wall" in why
    # the wing: B kept it on 65% and passed every check; A missed one (skewness 11.6) with 97%
    k, _ = P.pick({**a, "layer_area_full_pct": 96.6}, {**b, "severe_non_ortho_faces": 3, "layer_area_full_pct": 65.0})
    assert k == "B"


def test_a_clean_route_kept_its_stack():
    # board part 00019794: B passed every check with its full stack on 28% of the wall; A missed one with 73%
    a = {"mesh_ok": False, "fatal": [], "failed_checks": 1, "severe_non_ortho_faces": 8, "layer_area_full_pct": 72.5}
    b = {"mesh_ok": True, "fatal": [], "failed_checks": 0, "severe_non_ortho_faces": 0, "layer_area_full_pct": 27.7}
    assert not P.clean(b) and P.pick(a, b)[0] == "A"
    assert P.clean({**b, "layer_area_full_pct": 60.0})


def test_a_grounded_body_and_an_open_file_are_in_the_turf():
    from meshpipeline.engines.home_turf import verdict
    from meshpipeline.engines.registry import get_spec
    spec = get_spec("bodyfit")
    assert verdict(spec, "external", {"ground": True}).severity != "outside"     # it lays the ground (ENG-11)
    # LAD-cfd-30 (rulebook 140): a file that is not one closed solid is wrapped into one clean wall first
    assert verdict(spec, "external", {"closed": False}).severity == "home"
    assert verdict(spec, "external", {"closed": True, "ground": False}).severity != "outside"
    assert spec.supports_ground_plane and not spec.no_ground_words


def test_a2_comes_between_a_clean_route_a_and_route_b():
    ok = {"mesh_ok": True, "fatal": [], "severe_non_ortho_faces": 0, "layer_area_full_pct": 90.0}
    broken = {"mesh_ok": False, "fatal": ["negative-volume cells"], "failed_checks": 3}
    assert P.pick(ok, ok, ok)[0] == "A"
    k, why = P.pick(broken, ok, ok)
    assert k == "A2" and "thinner there only" in why
    assert P.pick(broken, ok, {**ok, "layer_area_full_pct": 20.0})[0] == "B"
    # nothing clean: the sound one that kept its stack
    a2 = {"mesh_ok": False, "fatal": [], "failed_checks": 1, "layer_area_full_pct": 85.0}
    b = {"mesh_ok": True, "fatal": [], "failed_checks": 0, "layer_area_full_pct": 10.0}
    assert P.pick(broken, b, a2)[0] == "A2"


def test_better_puts_a_sound_mesh_before_a_broken_one_and_a_clean_one_first():
    clean = {"mesh_ok": True, "fatal": [], "layer_area_full_pct": 70.0}
    sound = {"mesh_ok": False, "fatal": [], "failed_checks": 1, "layer_area_full_pct": 99.0}
    broken = {"mesh_ok": False, "fatal": ["open cells"], "layer_area_full_pct": 100.0}
    assert P.better(clean, sound) and P.better(sound, broken) and not P.better(broken, clean)


def _write(path, cls, body):
    path.write_text(f"FoamFile\n{{\n    version 2.0; format ascii; class {cls}; object x;\n}}\n{body}")


def test_the_broken_places_are_read_off_checkmeshs_sets(tmp_path):
    from meshpipeline.engines.bodyfit.bad_cells import bad_places
    pm = tmp_path / "constant" / "polyMesh"
    (pm / "sets").mkdir(parents=True)
    assert bad_places(tmp_path)[0].shape == (0, 3)
    _write(pm / "points", "vectorField", "4\n(\n(0 0 0)\n(1 0 0)\n(0 1 0)\n(0 0 1)\n)\n")
    _write(pm / "faces", "faceList", "4\n(\n3(0 2 1)\n3(0 1 3)\n3(0 3 2)\n3(1 2 3)\n)\n")
    _write(pm / "owner", "labelList", "4\n(\n0\n0\n0\n0\n)\n")
    _write(pm / "sets" / "skewFaces", "faceSet", "1\n(\n3\n)\n")
    _write(pm / "sets" / "zeroVolumeCells", "cellSet", "1\n(\n0\n)\n")
    places, counts = bad_places(tmp_path)
    assert counts == {"skewFaces": 1, "zeroVolumeCells": 1}
    assert len(places) == 2                                        # face 3, and cell 0 placed at its face 0
    assert any(np.allclose(p, [1 / 3, 1 / 3, 1 / 3]) for p in places)


def test_pick_takes_route_p_after_a_clean_a_and_before_a2_and_b():
    ok = {"mesh_ok": True, "fatal": [], "failed_checks": 0, "severe_non_ortho_faces": 0, "layer_area_full_pct": 90.0}
    broken = {"mesh_ok": False, "fatal": ["open cells"], "failed_checks": 2}
    assert P.pick(ok, ok, ok, {**ok, "route": "P"})[0] == "A"
    assert P.pick(broken, ok, ok, {**ok, "route": "P"})[0] == "P"
    assert P.pick(broken, ok, ok, {**ok, "route": "P1"})[0] == "P1"
    assert P.pick(broken, ok, ok, {**broken, "route": "P"})[0] == "A2"
    assert P.pick(broken, ok, None, {**broken, "route": "P"})[0] == "B"
    some = {"mesh_ok": True, "fatal": [], "failed_checks": 0, "severe_non_ortho_faces": 3, "layer_area_full_pct": 80.0}
    worse = {"mesh_ok": True, "fatal": [], "failed_checks": 0, "severe_non_ortho_faces": 40, "layer_area_full_pct": 60.0}
    assert P.pick(broken, worse, None, {**some, "route": "P"})[0] == "P"   # the best sound one


def _sound(faces_past_70, full, faces=1_000_000, failed=0, route=None):
    r = {"mesh_ok": not failed, "fatal": [], "failed_checks": failed, "severe_non_ortho_faces": faces_past_70,
         "faces": faces, "layer_area_full_pct": full}
    return {**r, "route": route} if route else r


def test_far_more_layer_cover_beats_a_clean_mesh_when_its_faces_past_70_are_few():
    # 123-part run, part 00041362: route A 49 faces past 70 (of ~1 M) with the full stack on 96%; route B clean on 82%
    a, b = _sound(49, 96.06), _sound(0, 81.87)
    k, why = P.pick(a, b)
    assert k == "A" and "96%" in why and "82%" in why and "49 faces past 70" in why
    # the tail plane: P with 3 faces past 70 on 93% against a clean B on 66%
    assert P.pick(None, _sound(0, 66.0), None, _sound(3, 93.5, route="P"))[0] == "P"


def test_a_near_tie_in_cover_keeps_the_clean_mesh_and_the_route_order():
    # part 00033015: A 1 face past 70 on 97%, B clean on 95% - B, as before
    assert P.pick(_sound(1, 97.19), _sound(0, 94.64))[0] == "B"
    # 00008241: A 33 faces on 98%, B 8 faces on 93% - within 10 points: the fewer faces past 70
    assert P.pick(_sound(33, 98.47), _sound(8, 93.0))[0] == "B"
    # equal records: the earlier route
    assert P.pick(None, _sound(2, 90.0), _sound(2, 90.0), None)[0] == "A2"
    assert P.pick(_sound(0, 90.0), _sound(0, 95.0))[0] == "A"       # both clean, near: route order
    assert P.pick(_sound(0, 80.0), _sound(0, 95.0))[0] == "B"       # both clean, 15 points apart: the cover


def test_the_cover_lead_needs_few_faces_past_70_and_no_missed_check():
    # part 00047627: A 30,296 faces past 70 of ~7 M (4e-3) on 93%; B 9 faces on 87% - B
    assert P.pick(_sound(30296, 93.17, faces=7_300_000), _sound(9, 86.86))[0] == "B"
    # just over 1 in 10,000 loses the lead, just under keeps it
    assert P.pick(_sound(101, 96.0), _sound(0, 70.0))[0] == "B"
    assert P.pick(_sound(100, 96.0), _sound(0, 70.0))[0] == "A"
    # a missed check still loses to none, whatever its cover
    assert P.pick(_sound(0, 99.0, failed=1), _sound(0, 60.0))[0] == "B"
    # no face count known: only a mesh with no face past 70 can lead
    no_faces = {k: v for k, v in _sound(5, 96.0).items() if k != "faces"}
    assert P.pick(no_faces, _sound(0, 70.0))[0] == "B"
    # a mesh that lost its stack (under half the wall) is still weighed after one that kept it
    assert P.pick(_sound(0, 40.0), _sound(0, 60.0, failed=1))[0] == "B"


def test_better_follows_the_cover_lead_and_is_strict():
    lead, clean = _sound(10, 95.0), _sound(0, 70.0)
    assert P.better(lead, clean) and not P.better(clean, lead)
    assert not P.better(clean, dict(clean))


def test_no_layer_words_say_the_bare_share_plainly():
    assert P.no_layer_words(None) == ""
    assert P.no_layer_words(99.95) == ""
    assert "2.5% of the wall" in P.no_layer_words(97.5)
    assert "sharp edges" in P.no_layer_words(60.0) and "40% of the wall" in P.no_layer_words(60.0)


def test_the_run_weighs_every_built_mesh_and_delivers_the_cover_lead(tmp_path, monkeypatch):
    # route A misses a check, P passes them all but 3 faces past 70 with the full stack on 93%, A2 gives nothing,
    # B is clean on 66%: P is delivered and its mesh is the one put back in constant/polyMesh
    from meshpipeline.engines.bodyfit import runner as R
    (tmp_path / "bodyfit_cad.json").write_text("{}")
    monkeypatch.setattr(R.P, "read_spec", lambda ws: {"wall_name": "body", "layers": 5, "first_m": 1e-4,
                                                      "layer_growth": 1.2, "wall_m": 1e-3})
    monkeypatch.setattr(R, "_stage", lambda ws, stage, **kw: (0, {"seconds": 1.0}))
    recs = {"A": {**_sound(0, 95.0, failed=1), "route": "A"}, "B": {**_sound(0, 66.0), "route": "B"}, "P": {}}

    def route(ws, name, spec, **kw):
        (ws / "constant" / "polyMesh").mkdir(parents=True, exist_ok=True)
        (ws / "constant" / "polyMesh" / "owner").write_text(name)
        return dict(recs[name])

    def route_p(ws, spec, *, record, log_lines, **kw):
        route(ws, "P", spec)
        R._keep(ws, "P")
        return {**_sound(3, 93.5), "route": "P"}

    monkeypatch.setattr(R, "_route", route)
    monkeypatch.setattr(R, "_route_p", route_p)
    monkeypatch.setattr(R, "_route_a2", lambda *a, **kw: None)
    monkeypatch.setattr(R, "_census", lambda *a, **kw: {})
    monkeypatch.setattr(R, "export_volume_vtk", lambda *a, **kw: None)
    out = R._run_bodyfit_local(tmp_path, timeout=3600)
    assert out["bodyfit"]["pick"]["route"] == "P" and "94%" in out["bodyfit"]["pick"]["why"]
    assert (tmp_path / "constant" / "polyMesh" / "owner").read_text() == "P"


def _runner_case(tmp_path, monkeypatch, recs: dict, **spec):
    """The native run with each route's result faked (`recs`: name -> record, or an exception to raise from the
    route's steps); returns (runner, the routes started in order)."""
    from meshpipeline.engines.bodyfit import runner as R
    (tmp_path / "bodyfit_cad.json").write_text("{}")
    monkeypatch.setattr(R.P, "read_spec", lambda ws: {"wall_name": "body", "layers": 5, "first_m": 1e-4,
                                                      "layer_growth": 1.2, "wall_m": 1e-3, **spec})
    monkeypatch.setattr(R, "_stage", lambda ws, stage, **kw: (0, {"seconds": 1.0}))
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
    monkeypatch.setattr(R, "_route_once", once)
    monkeypatch.setattr(R, "_route_a2", lambda *a, **kw: None)
    monkeypatch.setattr(R, "_census", lambda *a, **kw: {})
    monkeypatch.setattr(R, "export_volume_vtk", lambda *a, **kw: None)
    return R, started


def _routes_of(out):
    return {r["route"]: r for r in out["bodyfit"]["routes"]}


@pytest.mark.parametrize("stop", ["memory", "time", "stall"])
def test_a_route_stopped_by_memory_or_time_ends_only_that_route(tmp_path, monkeypatch, stop):
    import subprocess

    from meshpipeline.sandbox.safe_exec import MemoryExpired, StalledExpired
    exc = {"memory": MemoryExpired(["P"], 60, used_gib=19.5, limit_gib=20.0),
           "time": subprocess.TimeoutExpired(["P"], 60),
           "stall": StalledExpired(["P"], 60, silence_s=900.0, ran_s=1000.0)}[stop]
    # route A built a sound mesh (one check missed); P and P1 stop; B misses a check too: the run goes on, A is kept
    # (LAD-cfd-tmp72: for memory, only on the largest machine - with a bigger one left the run ends, the test below)
    from meshpipeline.contracts import mesh_machine as MM
    MM.write(tmp_path, {"where": "gce", "machine": MM.CEILING.name})
    R, started = _runner_case(tmp_path, monkeypatch, {"A": _sound(0, 95.0, failed=1), "P": exc, "P1": exc,
                                                      "B": _sound(0, 60.0, failed=2)})
    out = R._run_bodyfit_local(tmp_path, timeout=3600)
    # INT-tmp48: a stopped route is followed by the next planned one (P1 after P), whatever stopped it
    assert started == ["A", "P", "P1", "B"]
    routes = _routes_of(out)
    kind = "memory" if stop == "memory" else "stall"
    assert routes["P"]["stopped"] == kind and routes["P1"]["stopped"] == kind
    assert {"memory": "memory guard", "time": "stopped", "stall": "no progress"}[stop] in routes["P"]["why"]
    assert "time limit" not in routes["P"]["why"]
    assert out["bodyfit"]["pick"]["route"] == "A" and (tmp_path / "constant" / "polyMesh" / "owner").read_text() == "A"
    assert not out.get("out_of_memory")                   # a mesh was built: nothing to move up a machine


def test_a_route_out_of_memory_ends_the_run_for_the_same_plan_one_machine_up(tmp_path, monkeypatch):
    # LAD-cfd-tmp72: route A built a sound mesh, then P ran out of memory with a bigger machine left: the run ends
    # there (no other route, A not delivered), said as memory, so the product runs the same plan one machine up
    from meshpipeline.sandbox.safe_exec import MemoryExpired
    mem = MemoryExpired(["P"], 60, used_gib=19.5, limit_gib=20.0)
    R, started = _runner_case(tmp_path, monkeypatch, {"A": _sound(0, 95.0, failed=1), "P": mem, "P1": mem,
                                                      "B": _sound(0, 60.0, failed=2)})
    out = R._run_bodyfit_local(tmp_path, timeout=3600)
    assert started == ["A", "P"] and out["out_of_memory"] and out["rc"] != 0
    assert not (tmp_path / "constant" / "polyMesh").exists()
    assert "ran out of memory" in out["bodyfit"]["no_mesh_why"]


def test_nothing_built_and_a_route_out_of_memory_says_so_for_a_bigger_machine(tmp_path, monkeypatch):
    from meshpipeline.sandbox.safe_exec import MemoryExpired
    mem = MemoryExpired(["P"], 60, used_gib=19.5, limit_gib=20.0)
    R, started = _runner_case(tmp_path, monkeypatch, {"A": {"why": "gmsh stopped"}, "P": mem, "P1": mem,
                                                      "B": {"why": "gmsh stopped"}, "T": mem, "T1": mem})
    monkeypatch.setattr(R, "fill_probe", lambda ws, **kw: {"ok": True, "why": None, "seconds": 1.0})
    out = R._run_bodyfit_local(tmp_path, timeout=3600)
    assert out["rc"] != 0 and out["out_of_memory"] and out["used_gib"] == pytest.approx(19.5)


def test_a_wall_hxt_cannot_fill_skips_p_and_b_and_keeps_p1(tmp_path, monkeypatch):
    R, started = _runner_case(tmp_path, monkeypatch, {"A": {"why": "gmsh stopped: HXT 3D mesh failed"},
                                                      "P": _sound(0, 99.0), "P1": _sound(0, 80.0, failed=1),
                                                      "B": _sound(0, 70.0)})
    monkeypatch.setattr(R, "fill_probe", lambda ws, **kw: {"ok": False, "why": "HXT 3D mesh failed", "seconds": 9.0})
    out = R._run_bodyfit_local(tmp_path, timeout=3600)
    assert started == ["A", "P1"]                         # P and B fill with HXT: not started
    routes = _routes_of(out)
    assert "fill probe" in routes["P"]["why"] and "fill probe" in routes["B"]["why"]
    assert out["bodyfit"]["fill_probe"]["ok"] is False and out["bodyfit"]["pick"]["route"] == "P1"


def test_a_wall_hxt_fills_runs_every_route(tmp_path, monkeypatch):
    R, started = _runner_case(tmp_path, monkeypatch, {"A": {"why": "gmsh stopped"}, "P": {"why": "stopped"},
                                                      "P1": {"why": "stopped"}, "B": _sound(0, 70.0)})
    monkeypatch.setattr(R, "fill_probe", lambda ws, **kw: {"ok": True, "why": None, "seconds": 9.0})
    out = R._run_bodyfit_local(tmp_path, timeout=3600)
    assert started == ["A", "P", "P1", "B"] and out["bodyfit"]["pick"]["route"] == "B"


def test_past_their_share_of_the_jobs_time_with_no_mesh_the_routes_go_on(tmp_path, monkeypatch):
    import time as _t

    def slow_a():
        _t.sleep(0.3)
        return {"why": "gmsh stopped"}
    # LAD-cfd-tmp60: a 1-second job's routes' share (0.35 s) is gone when A comes back with nothing - the routes go
    # on (to the run's end less the last rung's reserve), never a step aside while a mesh can be built
    R, started = _runner_case(tmp_path, monkeypatch, {"A": slow_a, "P": _sound(0, 99.0), "P1": _sound(0, 99.0),
                                                      "B": _sound(0, 99.0)}, time_budget_s=1.0)
    monkeypatch.setattr(R, "fill_probe", lambda ws, **kw: {"ok": True, "why": None, "seconds": 0.0})
    out = R._run_bodyfit_local(tmp_path, timeout=3600)
    assert started[:2] == ["A", "P"] and out["rc"] == 0
    assert not out["bodyfit"]["clock"].get("stepped_aside") and out["bodyfit"]["clock"]["last_rung_reserve_s"] > 0


def test_no_route_sound_the_last_rung_fills_the_bare_wall_and_says_so(tmp_path, monkeypatch):
    # LAD-cfd-tmp60: every route stopped - the bare wall filled with plain tetrahedra (T stops, T1 delivers), told
    R, started = _runner_case(tmp_path, monkeypatch, {"A": {"why": "gmsh stopped"}, "P": {"why": "gmsh stopped"},
                                                      "P1": {"why": "gmsh stopped"}, "B": {"why": "gmsh stopped"},
                                                      "T": {"why": "gmsh stopped"}, "T1": _sound(0, 90.0)})
    monkeypatch.setattr(R, "fill_probe", lambda ws, **kw: {"ok": True, "why": None, "seconds": 0.0})
    out = R._run_bodyfit_local(tmp_path, timeout=3600)
    assert started[-2:] == ["T", "T1"]
    assert out["rc"] == 0, {k: v for k, v in out.items() if k != "bodyfit"}
    pick = out["bodyfit"]["pick"]
    assert pick["route"] == "T1" and pick["rule"] == "LAD-cfd-tmp60" and "no wall layers" in pick["rung_words"]
    assert (tmp_path / "constant" / "polyMesh" / "owner").read_text() == "T1"


def test_with_no_mesh_from_any_planned_route_nor_the_last_rung_the_hex_core_steps_aside(tmp_path, monkeypatch):
    import time as _t

    def slow_a():
        _t.sleep(0.3)
        return {"why": "gmsh stopped"}

    def none():
        return {"why": "gmsh stopped"}
    # INT-tmp48: A runs to its end however long; P, P1 and B are each tried and give nothing, then the last rung
    # (LAD-cfd-tmp60) gives nothing either - the hex core steps aside
    R, started = _runner_case(tmp_path, monkeypatch, {"A": slow_a, "P": none, "P1": none, "B": none, "T": none,
                                                      "T1": none})
    monkeypatch.setattr(R, "fill_probe", lambda ws, **kw: {"ok": True, "why": None, "seconds": 0.0})
    out = R._run_bodyfit_local(tmp_path, timeout=1)       # the platform's wall: no route reads it
    assert started[:4] == ["A", "P", "P1", "B"] and out["rc"] != 0
    assert out["bodyfit"]["ladder"]["stepped_aside"]


def test_with_a_sound_mesh_built_the_better_routes_still_run(tmp_path, monkeypatch):
    import time as _t

    def slow_a():
        _t.sleep(0.3)
        return _sound(0, 60.0, failed=1)
    R, started = _runner_case(tmp_path, monkeypatch, {"A": slow_a, "P": _sound(0, 97.0), "P1": _sound(0, 97.0),
                                                      "B": _sound(0, 99.0)})
    out = R._run_bodyfit_local(tmp_path, timeout=1)
    assert started[:2] == ["A", "P"] and out["bodyfit"]["pick"]["route"] == "P"
    assert not out["bodyfit"]["ladder"].get("stepped_aside")


def test_the_plan_aims_at_the_cells_built_without_asking(monkeypatch):
    import meshpipeline.settings.policy as polcfg
    monkeypatch.setattr(polcfg, "CELL_BUILD_WITHOUT_ASKING", 20_000_000)
    from meshpipeline.contracts import mesh_machine as MM
    assert P.cell_aim() == min(20_000_000, MM.ceiling_cells())          # never past the largest machine
    assert P.cell_aim() > 4_000_000
    # the impeller of 1 Dec: 4.5 M at its 1.74 mm wall cell - built as the part asks, nothing coarsened
    est = lambda hh: int(4_514_352 * (0.00174 / hh) ** 2)          # noqa: E731
    h, n, words = P.fit_budget(wall_m=0.00174, budget=P.cell_aim(), estimate=est)
    assert h == pytest.approx(0.00174) and n == est(0.00174) and words == ""


def test_past_the_aim_the_words_say_what_the_part_needs():
    est = lambda hh: int(30_000_000 * (0.001 / hh) ** 2)            # noqa: E731
    h, n, words = P.fit_budget(wall_m=0.001, budget=20_000_000, estimate=est)
    assert h > 0.001 and n <= 20_000_000
    assert "30 million" in words and "20 million" in words and "type a cell count" in words
    h, n, words = P.fit_budget(wall_m=0.001, budget=5_000_000, estimate=est, typed=True)
    assert "you asked for" in words and "30 million" in words


def test_a_plan_over_an_hour_says_so_before_the_run():
    assert P.long_plan_words(2_000_000) == ""
    cells = (P.LONG_PLAN_MIN + 30) * 60 * P.PLAN_CELLS_PER_S
    said = P.long_plan_words(cells)
    assert "million cells" in said and "type a cell count" in said.lower()
    assert P.plan_minutes(cells) > P.LONG_PLAN_MIN


def test_a_plan_of_the_parts_own_size_is_routed_to_a_machine_that_carries_it(tmp_path):
    """RUN-9 / RUN-13 on hex core: the plan is no longer held to 4 M, so a big plan goes to a machine for it before the
    run; a small one runs where it always did."""
    from meshpipeline.contracts import mesh_machine as MM
    from meshpipeline.engines.bodyfit import driver as D
    small = tmp_path / "small"
    small.mkdir()
    assert D._route_machine(small, int(MM.SPEED_CELLS) - 1, "") is None and MM.read(small) is None
    big = tmp_path / "big"
    big.mkdir()
    moved = D._route_machine(big, 16_000_000, "")
    assert moved is not None and moved.get("where") == "gce" and MM.read(big) == moved


def test_a_route_past_the_cells_built_without_asking_is_never_delivered(monkeypatch):
    # LAD-cfd-17 amended (RUN-18): the lab marine propeller's route came out at 54 M cells on a 0.68 M plan and was
    # delivered; a mesh past the ceiling ranks after every one within it, and when every mesh is past it the best is
    # named for the runner to build again coarser (never a refusal)
    monkeypatch.setattr(P, "cell_aim", lambda: 20_000_000)
    assert P.cell_ceiling({"budget": 4_000_000}) == 20_000_000          # a smaller typed count does not lower it
    assert P.cell_ceiling({"budget": 30_000_000}) == 30_000_000         # a larger one raises it
    big = {**_sound(0, 95.0), "cells": 54_000_000, "over_cell_ceiling": True}
    small = {**_sound(40, 80.0, failed=1), "cells": 3_000_000, "over_cell_ceiling": False}
    assert not P.clean(big)
    assert P.pick(big, small)[0] == "B"                                  # the clean one past the ceiling loses
    k, why = P.pick(big, None)                                          # never a refusal: the best is named
    assert k == "A" and "built without asking" in why and "54 million" in why
    assert P.better(small, big) and not P.better(big, small)


def test_a_mesh_past_the_ceiling_is_built_again_coarser_and_never_lost(tmp_path, monkeypatch):
    # LAD-cfd-17 amended: past the cells built without asking the wall is made coarser and the run built again; the
    # smaller mesh is delivered, and when the second build gives none the first is put back (never a refusal)
    from meshpipeline.engines.bodyfit import runner as R
    monkeypatch.setattr(P, "cell_aim", lambda: 20_000_000)
    P.write_spec(tmp_path, {"wall_m": 0.001, "far_m": 0.05, "estimated_cells": 1_000_000, "budget": 20_000_000})
    calls: list[float] = []

    def once(ws, *, timeout, bashrc):
        calls.append(P.read_spec(ws)["wall_m"])
        (ws / "constant" / "polyMesh").mkdir(parents=True, exist_ok=True)
        (ws / "constant" / "polyMesh" / "owner").write_text(str(len(calls)))
        cells = 54_000_000 if len(calls) == 1 else plan_cells[0]
        return {"rc": 0 if cells else 1, "quality": {"cells": cells}, "bodyfit": {}}
    monkeypatch.setattr(R, "_run_bodyfit_once", once)
    plan_cells = [12_000_000]
    out = R._run_bodyfit_local(tmp_path, timeout=3600)
    assert out["quality"]["cells"] == 12_000_000 and out["bodyfit"]["ceiling_retry"]["cells_after"] == 12_000_000
    assert calls[1] == pytest.approx(0.001 * 1.1 * (54 / 20) ** 0.5)
    assert "built again (12 million cells)" in out["bodyfit"]["ceiling_retry"]["words"]
    # the second build gives nothing: the first mesh is back where it was, said
    calls.clear()
    P.write_spec(tmp_path, {"wall_m": 0.001, "far_m": 0.05, "estimated_cells": 1_000_000, "budget": 20_000_000})
    plan_cells[0] = 0
    out = R._run_bodyfit_local(tmp_path, timeout=3600)
    assert out["quality"]["cells"] == 54_000_000 and out["bodyfit"]["ceiling_retry"]["kept_first"]
    assert (tmp_path / "constant" / "polyMesh" / "owner").read_text() == "1"
    assert P.read_spec(tmp_path)["wall_m"] == pytest.approx(0.001)


def test_a_high_aspect_ratio_flag_alone_is_not_a_missed_check():
    # LAD-cfd-17 amended (rulebook 146): the lab NACA 0020 wing - route P missed only checkMesh's aspect-ratio flag (its
    # layer cells are long by design) and lost to A2's 6,590 faces past 70; the flag alone is no missed check
    p = {"mesh_ok": False, "fatal": [], "failed_checks": 1, "failed_check_names": ["High aspect ratio cells found"],
         "severe_non_ortho_faces": 286, "faces": 3_000_000, "layer_area_full_pct": 98.55, "cells": 1_057_408}
    a2 = {"mesh_ok": True, "fatal": [], "failed_checks": 0, "severe_non_ortho_faces": 6590, "faces": 5_000_000,
          "layer_area_full_pct": 89.93, "cells": 1_839_342}
    assert P.missed_checks(p) == 0 and P.checks_pass(p)
    k, _why = P.pick(None, None, a2, p)
    assert k == "P"
    # a real missed check still loses to none; without names every failed check counts
    worse = {**p, "failed_check_names": ["High aspect ratio cells found", "Max skewness = 9.2"], "failed_checks": 2}
    assert P.missed_checks(worse) == 1 and P.pick(None, None, a2, worse)[0] == "A2"
    assert P.missed_checks({**p, "failed_check_names": None}) == 1
    # with no face past 70 it is clean
    assert P.clean({**p, "severe_non_ortho_faces": 0})


def test_a2_is_not_run_when_its_broken_places_reach_over_most_of_the_wall(monkeypatch, tmp_path):
    # LAD-cfd-903: 400 places, each thinning 0.05 m round it, on a 1 m2 wall: A2 would thin the whole wall
    import numpy as np

    from meshpipeline.engines.bodyfit import bad_cells
    from meshpipeline.engines.bodyfit import runner as R
    monkeypatch.setattr(bad_cells, "bad_places", lambda ws: (np.zeros((400, 3)), {"skew": 400}))
    monkeypatch.setattr(R, "_route", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("A2 ran")))
    spec = {"layers": 5, "layer_growth": 1.2, "first_m": 1e-3, "wall_m": 0.02, "wall_area_m2": 1.0}
    record, log = {}, []
    out = R._route_a2(tmp_path, spec, {}, bashrc="", threads=1, record=record, log_lines=log)
    assert out is None and record["a2_skipped"]["rule"] == "LAD-cfd-903"
    assert any("route A2 not run" in line for line in log)
    # a few places on the same wall: A2 runs
    monkeypatch.setattr(bad_cells, "bad_places", lambda ws: (np.zeros((3, 3)), {"skew": 3}))
    ran = []
    monkeypatch.setattr(R, "_route", lambda *a, **kw: ran.append(1) or {"route": "A2"})
    monkeypatch.setattr(R, "_keep", lambda *a, **kw: None)
    R._route_a2(tmp_path, spec, {}, bashrc="", threads=1, record={"routes": []}, log_lines=[])
    assert ran
