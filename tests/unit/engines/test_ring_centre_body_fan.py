# Responsibility: Verify INT-tmp47 - a ring opening's centre body is not its opening, and the fluid's own point is never
# in the part's metal. A fan-like part (a solid hub of radius 11 mm in a 19 mm bore, a 1 mm frame, three struts on the
# inlet side, all one solid) declared as two rings stages the annulus, seeds in the air, builds the annulus as its CAD
# fluid and reads its main passage at about 4 mm; the inside wrap's seed and outline for that ring keep off the hub; a
# point in the hub is stopped on with the click back to the openings. A plain disc-port pipe stages as before.
# Boundaries: real OpenCASCADE solids written to STEP; the hex core's own staging (engines/bodyfit/internal.stage), its
# CAD fluid (fluid_solid.build), the passage field and the inside wrap's seed and outline helpers. No mesher.
from __future__ import annotations

import json
import math
import shutil
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("OCP.STEPControl")
pytest.importorskip("pyvista")

from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse  # noqa: E402
from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform  # noqa: E402
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder  # noqa: E402
from OCP.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf  # noqa: E402

from tests.unit.cad.test_flat_holes import _write  # noqa: E402
from tests.unit.cad.test_scout import _prepared  # noqa: E402

HUB, BORE, FRAME, DEPTH = 11.0, 19.0, 20.0, 10.0
RINGS = [{"name": "inlet", "type": "inlet", "near_mm": [0.0, 0.0, 0.0], "diameter_mm": 2 * BORE,
          "inner_diameter_mm": 2 * HUB},
         {"name": "outlet", "type": "outlet", "near_mm": [0.0, 0.0, DEPTH], "diameter_mm": 2 * BORE,
          "inner_diameter_mm": 2 * HUB},
         {"name": "wall", "type": "wall"}]


def _cyl(r: float, z0: float, h: float):
    return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, 0, z0), gp_Dir(0, 0, 1)), r, h).Shape()


def _fan():
    """A 40 x 40 x 10 mm frame with a 38 mm bore (1 mm of frame at its sides), a solid 22 mm hub on the axis, joined
    to the frame by three 2 mm struts 2 mm deep at the inlet face: one solid."""
    frame = BRepAlgoAPI_Cut(BRepPrimAPI_MakeBox(gp_Pnt(-FRAME, -FRAME, 0), 2 * FRAME, 2 * FRAME, DEPTH).Shape(),
                            _cyl(BORE, -1.0, DEPTH + 2.0)).Shape()
    part = BRepAlgoAPI_Fuse(frame, _cyl(HUB, 0.0, DEPTH)).Shape()
    for k in range(3):
        strut = BRepPrimAPI_MakeBox(gp_Pnt(HUB - 0.5, -1.0, 0.0), BORE - HUB + 1.0, 2.0, 2.0).Shape()
        t = gp_Trsf()
        t.SetRotation(gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)), 2 * math.pi * k / 3)
        part = BRepAlgoAPI_Fuse(part, BRepBuilderAPI_Transform(strut, t, True).Shape()).Shape()
    return part


def _pipe():
    """A plain 60 mm pipe, 16 mm bore, 20 mm outside: disc ports at its two flat ends."""
    return BRepAlgoAPI_Cut(_cyl(10.0, 0.0, 60.0), _cyl(8.0, -1.0, 62.0)).Shape()


DISCS = [{"name": "inlet", "type": "inlet", "near_mm": [0.0, 0.0, 0.0], "diameter_mm": 16.0},
         {"name": "outlet", "type": "outlet", "near_mm": [0.0, 0.0, 60.0], "diameter_mm": 16.0},
         {"name": "wall", "type": "wall"}]


def _staged(tmp_path: Path, shape, patches, monkeypatch):
    """The hex core's own staging of a part (engines/bodyfit/internal.stage), with its CAD record beside it."""
    from meshpipeline.cad.cad_tessellate import tessellate_to_stl
    from meshpipeline.engines.bodyfit import internal as I
    step = _write(shape, tmp_path / "part.step")
    ws = tmp_path / "ws"
    ws.mkdir()
    shutil.copyfile(step, ws / "bodyfit_input.step")
    (ws / "bodyfit_cad.json").write_text(json.dumps({"file": "bodyfit_input.step", "to_metres": 0.001}))
    tessellate_to_stl(step, ws / "input.stl", prepared=_prepared(step))
    monkeypatch.setattr(I, "_prepared", lambda state, ws_: _prepared(step))
    state = {"intake_patches": patches, "input_kind": "body"}
    return ws, state, I.stage(ws, state, str(step))


@pytest.fixture(scope="module")
def fan(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    try:
        yield _staged(tmp_path_factory.mktemp("fan"), _fan(), RINGS, mp)
    finally:
        mp.undo()


def test_the_ring_stages_the_annulus_and_seeds_in_the_air(fan):
    from meshpipeline.engines.bodyfit import internal as I
    ws, state, rec = fan
    assert set(rec["openings"]) == {"inlet", "outlet"}
    for o in rec["openings"].values():
        # the opening is the ring face's bore, the hub's end standing in it - never the hub's own end disc
        assert o["opening"]["area"] * 1e6 == pytest.approx(math.pi * BORE ** 2, rel=0.02)
        assert o["opening"]["filled"] > 0.0
    annulus = math.pi * (BORE ** 2 - HUB ** 2)
    assert rec["openings"]["outlet"]["flow_area"] * 1e6 == pytest.approx(annulus, rel=0.03)
    # the inlet's ring less the three struts' ends
    assert rec["openings"]["inlet"]["flow_area"] * 1e6 == pytest.approx(annulus - 3 * 2.0 * (BORE - HUB), rel=0.05)
    assert sorted(I.centre_body_openings(rec)) == ["inlet", "outlet"]
    p = np.asarray(rec["interior_point"]) * 1000.0
    assert HUB < math.hypot(p[0], p[1]) < BORE and 0.0 < p[2] < DEPTH, p
    assert not rec["wall_bounds_fluid"]
    assert I.seed_in_metal(ws, rec, state) is None


def test_the_cad_fluid_is_the_annulus_and_its_main_passage_reads_about_4_mm(fan):
    from meshpipeline.engines import passage as PA
    from meshpipeline.engines.bodyfit import fluid_solid as FS
    from meshpipeline.engines.bodyfit import internal as I
    ws, state, rec = fan
    job = I.fluid_job(ws, rec)
    assert all(p.get("centre_body") for p in job["ports"])
    fl = FS.build({**job, "parallel": False}, ws)
    assert fl["ok"], fl
    (ws / FS.RECORD_FILE).write_text(json.dumps(fl, default=float))
    struts = 3 * 2.0 * 2.0 * (BORE - HUB)
    assert fl["volume_m3"] * 1e9 == pytest.approx(math.pi * (BORE ** 2 - HUB ** 2) * DEPTH - struts, rel=0.03)
    gap = BORE - HUB                                    # 8 mm across: a passage radius of 4 mm
    srcs = {k: str(I._abs(ws, v)) for k, v in rec["stls"].items()}
    # the staged wall, turned by the staging's point in the flow (the port centres lie in the hub)
    pts, faces, r = PA.staged_passage_field(rec, srcs, "wall", state["intake_patches"], read_sharp_edges=True,
                                            fluid_seed=rec["interior_point"])
    a = PA.point_areas(pts, faces)
    assert 1e3 * PA.weighted_percentile(r, a * r, 50) == pytest.approx(gap / 2, rel=0.15)
    # the plan's field, read on the CAD fluid itself
    solid = I.solid_passage_field(ws)
    assert solid is not None
    rp, _of = I.plan_field(pts, r, solid)
    assert 1e3 * PA.weighted_percentile(rp, a * rp, 50) == pytest.approx(gap / 2, rel=0.15)


def test_the_inside_wraps_ring_seed_and_outline_keep_off_the_hub(fan):
    from meshpipeline.cad.alpha_wrap import inside as W
    from meshpipeline.cad.stl_io import read_stl_triangles
    from meshpipeline.cad.surface_wrap import SurfaceDistance
    ws, _state, _rec = fan
    T = np.asarray(read_stl_triangles(ws / "input.stl"), float).reshape(-1, 3, 3) * 1000.0
    diag = float(np.linalg.norm(np.ptp(T.reshape(-1, 3), axis=0)))
    loc, _pd = W._locator(T)
    in_metal = W.material_test(T)
    assert in_metal(np.array([[0.0, 0.0, 5.0]]))[0] and not in_metal(np.array([[15.0, 0.0, 5.0]]))[0]
    sd = SurfaceDistance(T, diag / 300.0)
    for o in W.openings_of(RINGS):
        assert o.inner == pytest.approx(HUB)
        W.find_plane(loc, T, o, diag)
        assert abs(float(o.normal[2])) > 0.99
        assert o.lid_radius >= BORE                     # the lid spans the outer rim
        seed = W.place_seed(sd, o, 0.05, in_metal)
        assert HUB < math.hypot(seed[0], seed[1]) < BORE and not in_metal(seed[None])[0], seed
    # each ring's mouth is the annulus (less the struts at the inlet), not the hub's end disc
    mouths = W.mouth_areas(T, RINGS)
    annulus = math.pi * (BORE ** 2 - HUB ** 2)
    assert set(mouths) == {"inlet", "outlet"}
    assert all(0.7 * annulus < a < 1.05 * annulus for a in mouths.values()), mouths


def test_a_fluid_point_in_the_metal_stops_with_the_click_back_to_the_openings(fan):
    from meshpipeline.contracts import one_click as OC
    from meshpipeline.engines.bodyfit import internal as I
    ws, state, rec = fan
    at = I.seed_in_metal(ws, {**rec, "interior_point": [0.0, 0.0, 0.005]}, state)
    assert at == pytest.approx([0.0, 0.0, 5.0])
    # a fluid domain is the fluid itself: never judged
    assert I.seed_in_metal(ws, {**rec, "interior_point": [0.0, 0.0, 0.005]}, {"input_kind": "fluid-domain"}) is None
    way = OC.way_of(I.STOP_WAYS["seed_in_metal"])
    assert way is not None and way["choices"][0]["send"] == OC.REMARK_SEND
    assert I.SEED_METAL_WORDS.count(".") == 1 and "metal" in I.SEED_METAL_WORDS


def test_a_plain_disc_port_pipe_stages_as_before(tmp_path, monkeypatch):
    from meshpipeline.cad.alpha_wrap import inside as W
    from meshpipeline.engines.bodyfit import fluid_solid as FS
    from meshpipeline.engines.bodyfit import internal as I
    ws, state, rec = _staged(tmp_path, _pipe(), DISCS, monkeypatch)
    assert set(rec["openings"]) == {"inlet", "outlet"}
    for o in rec["openings"].values():
        assert "filled" not in (o.get("opening") or {})
    assert I.centre_body_openings(rec) == []
    p = np.asarray(rec["interior_point"]) * 1000.0
    assert math.hypot(p[0], p[1]) < 8.0 and 0.0 < p[2] < 60.0
    job = I.fluid_job(ws, rec)
    assert not any(p.get("centre_body") for p in job["ports"])
    fl = FS.build({**job, "parallel": False}, ws)
    assert fl["ok"] and fl["caps_loop"] >= 2, fl
    assert fl["volume_m3"] * 1e9 == pytest.approx(math.pi * 64.0 * 60.0, rel=0.02)
    # a plain opening's seed is still its centre moved in along the axis
    o = W.openings_of(DISCS)[0]
    assert o.inner == 0.0 and o.area == pytest.approx(math.pi * 64.0)
    o.normal = np.array([0.0, 0.0, -1.0])

    class _Far:
        def query(self, P):
            return np.full(len(np.asarray(P).reshape(-1, 3)), 10.0), None
    assert np.allclose(W.place_seed(_Far(), o, 0.05), [0.0, 0.0, 2.0])
    assert np.allclose(W.place_seed(_Far(), o, 0.05, lambda P: np.zeros(len(P), bool)), [0.0, 0.0, 2.0])
