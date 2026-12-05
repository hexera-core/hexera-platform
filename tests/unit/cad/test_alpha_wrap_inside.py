"""The inside wrap (cad/alpha_wrap/inside.py WRAP-7, words WRAP-8, inside_stage.py INS-54) on synthetic tubes. The wrap
program and mmgs are native (tests/native); here the program is a stub that returns the skin CGAL's cavity wrap gives
for these shapes (the space the seeds reach, `offset` inside its walls), and the remesh hands the skin on unchanged."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from meshpipeline.cad.alpha_wrap import inside as IW
from meshpipeline.cad.alpha_wrap import inside_stage as IS
from meshpipeline.cad.alpha_wrap import mesh_ops as O
from meshpipeline.cad.alpha_wrap import remesh as RM
from meshpipeline.cad.alpha_wrap import words as WD

N = 48


def _ring(r, z, n=N):
    a = np.linspace(0, 2 * np.pi, n, endpoint=False)
    return np.column_stack([r * np.cos(a), r * np.sin(a), np.full(n, float(z))])


def _band(ra, za, rb, zb, nz=1, n=N):
    out = []
    for k in range(nz):
        A = _ring(ra + (rb - ra) * k / nz, za + (zb - za) * k / nz, n)
        B = _ring(ra + (rb - ra) * (k + 1) / nz, za + (zb - za) * (k + 1) / nz, n)
        for i in range(n):
            j = (i + 1) % n
            out += [[A[i], A[j], B[j]], [A[i], B[j], B[i]]]
    return np.asarray(out, float)


def _disc(r, z, n=N):
    c = np.array([0.0, 0.0, float(z)])
    R = _ring(r, z, n)
    return np.asarray([[c, R[i], R[(i + 1) % n]] for i in range(n)], float)


def _orient(T, inside):
    """Each triangle turned so its normal points out of the region `inside` (a point test)."""
    T = np.asarray(T, float).copy()
    n = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    n /= np.linalg.norm(n, axis=1)[:, None]
    bad = np.array([inside(c + 0.05 * m) for c, m in zip(T.mean(axis=1), n, strict=True)])
    T[bad] = T[bad][:, ::-1]
    return T


def tube(z0=0.0, z1=100.0, ri=5.0, ro=7.0, nz=20):
    """A thick-walled tube (the metal), normals out of the metal; its bore is open at both ends."""
    T = np.concatenate([_band(ri, z0, ri, z1, nz), _band(ro, z0, ro, z1, nz), _band(ri, z0, ro, z0),
                        _band(ri, z1, ro, z1)])
    return _orient(T, lambda p: ri < np.hypot(p[0], p[1]) < ro and z0 < p[2] < z1)


def cylinder(r, z0, z1, nz=20):
    """A closed cylinder, normals out of it (the skin of the space inside a bore)."""
    T = np.concatenate([_band(r, z0, r, z1, nz), _disc(r, z0), _disc(r, z1)])
    return _orient(T, lambda p: np.hypot(p[0], p[1]) < r and z0 < p[2] < z1)


PORTS = [{"name": "inlet", "type": "inlet", "near_mm": [0, 0, 0], "diameter_mm": 10.0},
         {"name": "outlet", "type": "outlet", "near_mm": [0, 0, 100], "diameter_mm": 10.0},
         {"name": "wall", "type": "wall"}]


def stub_program(pieces_of):
    """A wrap program that writes the skin `pieces_of(offset)` returns (a list of closed triangle sets)."""
    def run(soup, seeds, out, alpha, offset, *, timeout):
        T = np.concatenate(pieces_of(offset))
        V, F = O.weld(T, tol=1e-9)
        O.write_stl(out, V, F)
        return {"ok": True, "seconds": 0.1, "faces": int(len(F))}
    return run


@pytest.fixture
def no_mmgs(monkeypatch):
    """The remesh hands the skin on as it is, its patches kept (mmgs is native)."""
    def remesh(V, F, workdir, *, hmax, hmin, thin_floor, timeout, budget=RM.TRI_BUDGET, exe=None, patch=None,
               panel_hausd_share=None):
        return V, F, {"hausdorff_mm": [hmax / 20.0], "patch_labels": np.asarray(patch), "triangles": int(len(F))}
    monkeypatch.setattr(RM, "remesh", remesh)


def test_the_openings_come_from_the_confirmed_places_and_sizes():
    ops = IW.openings_of(PORTS + [{"name": "slot", "type": "outlet", "near_mm": [1, 2, 3], "width_mm": 4.0,
                                   "height_mm": 3.0}, {"name": "lost", "type": "outlet", "diameter_mm": 3.0}])
    assert [o.name for o in ops] == ["inlet", "outlet", "slot"]
    assert ops[0].half == pytest.approx(5.0) and ops[0].size == pytest.approx(10.0)
    assert ops[2].half == pytest.approx(2.5) and ops[2].size == pytest.approx(3.0) and ops[2].area == 12.0


def test_the_plane_of_a_pipe_mouth_points_out_and_its_lid_covers_the_rim():
    T = tube()
    ops = IW.openings_of(PORTS)
    loc, _pd = IW._locator(T)
    for o, z in zip(ops, (-1.0, 1.0), strict=True):
        IW.find_plane(loc, T, o, 101.0)
        assert o.normal[2] == pytest.approx(z, abs=0.01)
        assert o.plane["rim_ok"] and o.plane["rim_cover"] >= IW.RIM_COVER
        assert o.lid_radius >= IW.LID_HALF * o.half


def test_a_counterbored_mouth_gets_a_lid_wider_than_its_counterbore():
    # the inlet is marked at the mouth of a 13 mm counterbore 6 mm deep, in front of the 10 mm bore
    T = np.concatenate([tube(), tube(-6.0, 0.0, 6.5, 9.0, nz=4)])
    ops = IW.openings_of([{**PORTS[0], "near_mm": [0, 0, -6]}, PORTS[1]])
    loc, _pd = IW._locator(T)
    IW.find_plane(loc, T, ops[0], 110.0)
    assert ops[0].normal[2] == pytest.approx(-1.0, abs=0.01)
    assert ops[0].plane["rim_ok"]
    assert ops[0].lid_radius >= 1.2 * 6.5


def test_a_straight_tube_gives_one_space_with_its_two_openings(tmp_path, no_mmgs):
    def skin(offset):
        return [cylinder(5.0 - offset, offset, 100.0 - offset)]
    w = IW.wrap_inside(tube(), IW.openings_of(PORTS), tmp_path, timeout_s=600, program=stub_program(skin),
                       log=lambda s: None)
    r = w.record
    assert r["alpha_mm"] == pytest.approx(min(1.25, r["diag_mm"] / IW.FIRST_ALPHA_DIAG), rel=1e-3)
    assert len(r["attempts"]) == 1                          # the bore (10 mm) asks no finer wrap
    for name in ("inlet", "outlet"):
        assert r["patches"][name]["faces"] > 0
        assert r["patches"][name]["area_mm2"] == pytest.approx(np.pi * 25.0, rel=0.1)
    assert O.open_and_shared(w.F) == (0, 0)
    assert r["distances"]["wall_to_file_p95_mm"] < 0.05
    assert not r["closed_off"].get("said")
    assert np.hypot(*w.interior[:2]) < 5.0 and 0.0 < w.interior[2] < 100.0


def test_a_skin_outside_the_part_is_a_leak_named_with_its_hole(tmp_path, no_mmgs):
    T = tube(nz=40)
    c = T.mean(axis=1)
    hole = (c[:, 0] > 0) & (np.abs(c[:, 1]) < 2.5) & (np.abs(c[:, 2] - 50.0) < 2.5)
    T = T[~hole]

    def skin(offset):                                       # the wrap got out and wrapped the part's outside
        return [cylinder(7.0 + offset, -offset, 100.0 + offset)]
    with pytest.raises(IW.InsideRefused) as e:
        IW.wrap_inside(T, IW.openings_of(PORTS), tmp_path, timeout_s=600, program=stub_program(skin),
                       log=lambda s: None)
    assert e.value.code == "leak" and e.value.users
    assert "not marked as an opening" in e.value.words
    at = e.value.record["refusal"]["at"]
    assert at is None or (at[0] > 4.0 and abs(at[2] - 50.0) < 6.0)     # (placed by the real wrap: tests/native)


def test_a_plug_in_the_bore_keeps_both_spaces_and_says_the_wall_between(tmp_path, no_mmgs):
    """WRAP-7 under INS-39/40: separate spaces are not refused by the wrap - each keeps its own closed wall and lids, and
    the meshers' own rules decide (left out and told, or side by side); the wrap gives the told line its facts."""
    def skin(offset):                                       # the inlet's space ends at z=45, the outlet's at z=55
        return [cylinder(5.0 - offset, offset, 45.0 - offset), cylinder(5.0 - offset, 55.0 + offset, 100.0 - offset)]
    part = np.concatenate([tube(), cylinder(5.0, 45.0, 55.0, nz=4)])          # the plug: metal across the bore
    w = IW.wrap_inside(part, IW.openings_of(PORTS), tmp_path, timeout_s=600, program=stub_program(skin),
                       log=lambda s: None)
    sa = w.record["spaces_apart"]
    assert sa["inlet"] == "inlet" and sa["apart"][0]["openings"] == ["outlet"]
    assert sa["apart"][0]["wall_mm"] == pytest.approx(10.0, abs=0.5) and not sa["apart"][0]["seam"]
    assert abs(sa["apart"][0]["at_mm"][2] - 50.0) < 1.0
    assert "a wall about 10.0 mm thick parts them" in sa["words"]
    assert w.record["patches"]["inlet"]["faces"] > 0 and w.record["patches"]["outlet"]["faces"] > 0
    assert "does not reach" in WD.inside_delivered_words(w.record)


def test_two_spaces_that_touch_are_a_seam_not_a_wall(tmp_path, no_mmgs):
    def skin(offset):
        return [cylinder(5.0 - offset, offset, 50.0 - offset), cylinder(5.0 - offset, 50.0 + offset, 100.0 - offset)]
    part = np.concatenate([tube(), _disc(5.0, 50.0), _disc(5.0, 50.0)[:, ::-1]])  # a sheet across the bore
    w = IW.wrap_inside(part, IW.openings_of(PORTS), tmp_path, timeout_s=600, program=stub_program(skin),
                       log=lambda s: None)
    sa = w.record["spaces_apart"]
    assert sa["apart"][0]["seam"] and "seam" in sa["words"] and "touch" in sa["words"]


def test_one_opening_alone_is_refused_before_any_wrap(tmp_path):
    with pytest.raises(IW.InsideRefused) as e:
        IW.wrap_inside(tube(), IW.openings_of(PORTS[:1]), tmp_path, timeout_s=60, program=None)
    assert e.value.code == "too_few_openings"


def test_the_delivered_words_carry_the_parts_own_numbers_and_a_closed_branch():
    rec = {"distances": {"wall_to_file_p95_mm": 0.02, "wall_to_file_max_mm": 0.4, "sharp_edges_p95_mm": 0.3,
                         "sharp_edges_max_mm": 0.6}, "sealed_gap_mm": 1.2,
           "closed_off": {"said": True, "lost_share": 0.031, "spots": [{"centre_mm": [1, 2, 3], "size_mm": 14.0}]}}
    s = WD.inside_delivered_words(rec, "the fluid could not be closed from your CAD as drawn")
    for bit in ("wrapping its inside", "0.02 mm", "0.4 mm", "rounded by up to 0.3 mm", "1.2 mm",
                "(1.0, 2.0, 3.0)", "3.1%"):
        assert bit in s


def test_the_stage_writes_one_staging_record_and_refusals_stand_for_the_next_engine(tmp_path, monkeypatch, no_mmgs):
    from meshpipeline.cad.internal_surface import InternalSurfaceError
    ws = tmp_path / "ws"
    ws.mkdir()
    T = tube() / 1000.0
    V, F = O.weld(T, tol=1e-12)
    O.write_stl(ws / "input.stl", V, F)

    def skin(offset):
        return [cylinder(5.0 - offset, offset, 100.0 - offset)]
    real = IW.wrap_inside
    monkeypatch.setattr(IW, "wrap_inside", lambda *a, **k: real(*a, **{**k, "program": stub_program(skin)}))
    rec = IS.stage_by_inside_wrap(ws, ws / "_internal_stls", intake_patches=PORTS, why="test")
    assert rec["source"] == "inside_wrap" and rec["wall_bounds_fluid"]
    assert set(rec["stls"]) == {"wall", "inlet", "outlet"} and set(rec["openings"]) == {"inlet", "outlet"}
    assert rec["openings"]["inlet"]["normal"][2] == pytest.approx(-1.0, abs=0.01)
    assert np.hypot(*rec["interior_point"][:2]) < 0.005
    text = Path(rec["fluid_boundary"]).read_text()
    assert "solid inlet" in text and "solid outlet" in text and "solid wall" in text
    q = IS.delivered_quality(ws)
    assert q["wrap"]["inside"] and "wrapping its inside" in q["wrap"]["words"]
    # another engine's staging folder gets the same record, copied, without wrapping again
    monkeypatch.setattr(IW, "wrap_inside", lambda *a, **k: pytest.fail("wrapped twice"))
    rec2 = IS.stage_by_inside_wrap(ws, ws / "_other", intake_patches=PORTS, why="test")
    assert Path(rec2["stls"]["wall"]).parent == ws / "_other"
    # a refusal the user has to settle stands, in its words, for every engine
    ws2 = tmp_path / "ws2"
    ws2.mkdir()
    O.write_stl(ws2 / "input.stl", V, F)

    def refused(*a, **k):
        raise IW.InsideRefused("leak", "The fluid inside your part gets out through a hole.", {}, users=True)
    monkeypatch.setattr(IW, "wrap_inside", refused)
    for _ in range(2):
        with pytest.raises(InternalSurfaceError, match="gets out through a hole"):
            IS.stage_by_inside_wrap(ws2, ws2 / "_internal_stls", intake_patches=PORTS, why="test")


def test_a_fluid_domain_upload_or_missing_places_are_not_wrapped(tmp_path):
    assert not IS.applies(PORTS, "fluid-domain")
    assert not IS.applies([{"name": "inlet", "type": "inlet", "diameter_mm": 5.0}, PORTS[1]], "solid-body")
    assert IS.stage_by_inside_wrap(tmp_path, tmp_path / "x", intake_patches=PORTS, input_kind="fluid-domain") is None


def test_the_surface_staging_hands_a_stop_to_the_inside_wrap(tmp_path, monkeypatch):
    from meshpipeline.cad import internal_surface as ISF
    from meshpipeline.cad.internal_surface import InternalSurfaceError

    def stop(*a, **k):
        raise InternalSurfaceError("the surface passes through itself")
    monkeypatch.setattr(ISF, "_stage_internal_surface", stop)
    seen = {}

    def wrapped(ws, out, **k):
        seen.update(k)
        return {"source": "inside_wrap"}
    monkeypatch.setattr(IS, "stage_by_inside_wrap", wrapped)
    out = ISF.stage_internal_surface(tmp_path / "input.stl", tmp_path / "_internal_stls", intake_patches=PORTS)
    assert out == {"source": "inside_wrap"} and "passes through itself" in seen["why"]
    with pytest.raises(InternalSurfaceError):
        ISF.stage_internal_surface(tmp_path / "input.stl", tmp_path / "_internal_stls", intake_patches=PORTS,
                                   inside_wrap=False)
    monkeypatch.setattr(IS, "stage_by_inside_wrap", lambda *a, **k: None)   # ours failed: the stop stands
    with pytest.raises(InternalSurfaceError, match="passes through itself"):
        ISF.stage_internal_surface(tmp_path / "input.stl", tmp_path / "_internal_stls", intake_patches=PORTS)


def test_ver25_before_meshing_swaps_a_staged_wall_that_is_not_the_parts_fluid(tmp_path, monkeypatch):
    from meshpipeline.engines import cad_fluid_check as C
    from meshpipeline.engines.workspace_facts import CAD_FLUID_RECORD
    t = {"source": "surface", "stls": {}}
    rec = {"ok": True, "volume_m3": 5.88e-7, "staged_volume_m3": 7.57e-7}
    (tmp_path / CAD_FLUID_RECORD).write_text(json.dumps(rec))
    monkeypatch.setattr(C, "check_now", lambda *a, **k: dict(rec))
    (tmp_path / IS.REPORT_FILE).write_text(json.dumps({"built": True, "volume_mm3": 590.0}))
    monkeypatch.setattr(IS, "stage_by_inside_wrap", lambda ws, out, **k: {"source": "inside_wrap", "why": k["why"]})
    out = C.hold(tmp_path, t, cad_path="x.step", to_metres=1e-3, intake_patches=PORTS)
    assert out["source"] == "inside_wrap" and "29% larger" in out["why"]
    assert json.loads((tmp_path / CAD_FLUID_RECORD).read_text())["staged_volume_m3"] == pytest.approx(5.9e-7)
    # within VER-25's band, or no CAD fluid in time: the staged wall stands
    monkeypatch.setattr(C, "check_now", lambda *a, **k: {"ok": True, "volume_m3": 1.0, "staged_volume_m3": 1.02})
    assert C.hold(tmp_path, t, cad_path="x.step", to_metres=1e-3) is t
    monkeypatch.setattr(C, "check_now", lambda *a, **k: None)
    assert C.hold(tmp_path, t, cad_path="x.step", to_metres=1e-3) is t


def test_a_wrapped_walls_passages_are_read_on_the_parts_own_faces(tmp_path):
    """CFDREQ-57: the bore's own faces (wound out of the fluid) read the bore's radius at every wall point, whatever
    the wrap's skin would read at its rounded corners."""
    from meshpipeline.engines import passage as PA
    bore = _orient(_band(5.0, 0.0, 5.0, 100.0, nz=40), lambda p: np.hypot(p[0], p[1]) > 5.0)[:, ::-1]
    path = tmp_path / "passage_wall.stl"
    V, F = O.weld(bore / 1000.0, tol=1e-12)
    O.write_stl(path, V, F)
    pts = np.array([[0.0, 4.9e-3, 0.05], [0.0, -4.8e-3, 0.001], [4.9e-3, 0.0, 0.099]])
    r = PA.wrapped_wall_radius(pts, np.full(3, 1e-4), str(path))
    assert np.all(np.abs(r - 5e-3) < 0.6e-3)
    # a record that says it is wrapped is read there; any other as before
    t = {"openings": {}, "passage_wall": str(path)}
    out = PA.staged_passage_field(t, {}, "wall", [], corrected=False, field=(pts, np.zeros((0, 3), int), np.full(3, 1e-4)))
    assert np.all(np.abs(out[2] - 5e-3) < 0.6e-3)
    out = PA.staged_passage_field({"openings": {}}, {}, "wall", [], corrected=False,
                                  field=(pts, np.zeros((0, 3), int), np.full(3, 1e-4)))
    assert np.allclose(out[2], 1e-4)


def test_the_hex_core_surface_of_a_wrapped_wall_keeps_its_patches(tmp_path, monkeypatch):
    """INS-54 on the hex core: the inside wrap's named wall (fluid_boundary.stl) becomes the named surface its routes
    read, remeshed to the plan's own sizes (mmgs stubbed: the wall as it is), each opening its own group."""
    import gmsh

    from meshpipeline.cad.stl_io import _write_solid
    from meshpipeline.engines.bodyfit import internal_mesh as IM
    from meshpipeline.engines.bodyfit import internal_plan as IP

    def remesh(V, F, workdir, *, hmax, hmin, thin_floor, timeout, budget=RM.TRI_BUDGET, exe=None, patch=None,
               sizes=None, panel_hausd_share=None, ridge_deg=None):
        assert sizes is not None and len(sizes) == len(V)
        return V, F, {"hausdorff_mm": [hmax / 20.0], "patch_labels": np.asarray(patch), "triangles": int(len(F))}
    monkeypatch.setattr(RM, "remesh", remesh)
    skin = cylinder(4.9, 0.1, 99.9)
    c = skin.mean(axis=1)
    lab = np.where(np.abs(c[:, 2] - 0.1) < 1e-6, 1, np.where(np.abs(c[:, 2] - 99.9) < 1e-6, 2, 0))
    with open(tmp_path / "fluid_boundary.stl", "w") as fh:
        for k, n in enumerate(("wall", "inlet", "outlet")):
            _write_solid(fh, n, [tuple(map(tuple, t)) for t in (skin[lab == k] / 1000.0).tolist()])
    pts = skin.reshape(-1, 3)[:50] / 1000.0
    IP.write_sizes(tmp_path / "bodyfit_size.txt", pts, np.full(len(pts), 2e-3), np.full(len(pts), 5e-3))
    spec = {"wall_name": "wall", "ports": [{"name": "inlet"}, {"name": "outlet"}], "min_m": 5e-4, "max_m": 4e-3,
            "size_file": "bodyfit_size.txt", "wall_m": 2e-3, "volume_m3": 7.5e-6, "layers": 3,
            "inside_wrap": {"rule": "INS-54"}}
    rec: dict = {}
    assert IM.surface(tmp_path, spec, rec) == 0
    assert rec["surfaces"]["inlet"] > 0 and rec["surfaces"]["outlet"] > 0 and rec["wall_from"].startswith("inside")
    gmsh.initialize()
    try:
        X, patches = IM._load_patches(gmsh, tmp_path, spec)
    finally:
        gmsh.finalize()
    assert set(patches) == {"wall", "inlet", "outlet"} and len(patches["inlet"]) == int((lab == 1).sum())


def _split(T, times):
    """Each triangle cut in four by its edge midpoints, `times` times (the same closed surface, finer)."""
    for _ in range(times):
        a, b, c = T[:, 0], T[:, 1], T[:, 2]
        ab, bc, ca = (a + b) / 2, (b + c) / 2, (c + a) / 2
        T = np.concatenate([np.stack(x, axis=1) for x in ((a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca))])
    return T


def _box(c, h):
    """A closed axis box of half-size h round c, normals out."""
    lo, hi = np.asarray(c, float) - h, np.asarray(c, float) + h
    P = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
    quads = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    T = np.asarray([[P[a], P[b], P[c_]] for a, b, c_, d in quads for (a, b, c_) in ((a, b, c_), (a, c_, d))])
    return _orient(T, lambda q: bool(np.all(q > lo) and np.all(q < hi)))


def test_a_side_bore_marked_not_an_opening_is_closed_only_when_the_wrap_gets_out_by_it(tmp_path, no_mmgs,
                                                                                         monkeypatch):
    """INS-54 / WRAP-7: holes marked not an opening are not lidded up front (a ring-sized lid on an outside O-ring groove
    cut a venturi's bore in two). The wrap runs without them; when it gets out, every marked hole on the part's outside
    is lidded as wall, and only the lids the fluid then reaches stay (a bolt hole's is never touched from inside); the
    result says which hole was closed."""
    from meshpipeline.cad.alpha_wrap import mesh_ops as MO
    T = tube(nz=40)
    c = T.mean(axis=1)
    T = T[~((c[:, 0] > 0) & (np.abs(c[:, 1]) < 2.0) & (np.abs(c[:, 2] - 50.0) < 2.0))]
    monkeypatch.setattr(IW, "FAR_P95_SHARE", 10.0)       # the stub's box skin is not the part's shape
    marked = [{"name": "stem", "near_mm": [7.0, 0.0, 50.0], "diameter_mm": 4.0},
              {"name": "bolt", "near_mm": [0.0, 7.0, 90.0], "diameter_mm": 2.0}]
    closed = IW.closed_of(marked)
    sizes = []

    def program(soup, seeds, out, alpha, offset, *, timeout):
        n = len(MO.read_stl(soup))
        sizes.append(n)
        if n == sizes[0]:                                # no marked hole lidded: it gets out by the stem bore
            pieces = [cylinder(7.0 + offset, -offset, 100.0 + offset)]
        else:                                            # lidded: the fluid fills the bore and the stem bore to its lid
            pieces = [_split(_box([1.0, 0.0, 50.0], np.array([5.9, 4.0, 50.0]) - offset), 5)]
        V, F = O.weld(np.concatenate(pieces), tol=1e-9)
        O.write_stl(out, V, F)
        return {"ok": True, "seconds": 0.1, "faces": int(len(F))}
    w = IW.wrap_inside(T, IW.openings_of(PORTS), tmp_path, timeout_s=600, program=program, log=lambda s: None,
                       closed=closed)
    r = w.record
    assert r["sealed_marked"] == ["stem"]                # the bolt hole's lid was taken off again
    assert any(a.get("marked_holes_reached") == ["stem"] for a in r["attempts"])
    assert r["sealed_holes"][0]["name"] == "stem" and r["sealed_holes"][0]["reached"]
    assert set(np.unique(w.labels).tolist()) <= {0, 1, 2}           # the stem's lid is wall
    words = WD.inside_delivered_words(r)
    assert "was closed, as you marked it not an opening" in words and "(7.0, 0.0, 50.0)" in words
    leak = WD.inside_refused_words("leak", at=[1, 2, 3], width_mm=4.0)
    assert "as an opening, or as not an opening to close it" in leak


def test_holes_marked_not_an_opening_are_left_alone_when_the_wrap_stays_in(tmp_path, no_mmgs):
    closed = IW.closed_of([{"name": "groove", "near_mm": [0.0, 0.0, 30.0], "diameter_mm": 14.0}])

    def skin(offset):
        return [cylinder(5.0 - offset, offset, 100.0 - offset)]
    w = IW.wrap_inside(tube(), IW.openings_of(PORTS), tmp_path, timeout_s=600, program=stub_program(skin),
                       log=lambda s: None, closed=closed)
    assert w.record["sealed_marked"] == [] and "sealed_holes" not in w.record


def test_openings_measured_elsewhere_than_the_confirmed_ones_go_to_the_inside_wrap(tmp_path, monkeypatch):
    """INS-54 at the binding: a staging whose openings are not where the user confirmed them (a BindError) hands the
    fluid to the inside wrap built from the confirmed openings; the wrap's record is bound instead. With no wrap (ours
    failed) the binding's own refusal stands."""
    from meshpipeline.engines import port_binding as PB
    (tmp_path / "_internal_stls").mkdir()
    t = {"stls": {"wall": str(tmp_path / "_internal_stls" / "wall.stl")}, "openings": {}, "source": "brep"}
    seen = []

    def bind(rec, patches, *, bore=True):
        seen.append(rec.get("source"))
        if rec.get("source") != "inside_wrap":
            raise PB.BindError("port 'outlet_1' states a location but the nearest detected opening is 41 mm away")
        return rec, "wall", "bound"
    monkeypatch.setattr(PB, "bind_intake", bind)
    monkeypatch.setattr(IS, "stage_by_inside_wrap", lambda ws, out, **k: {"source": "inside_wrap", "why": k["why"]})
    out, wall, _note = IS.bind_or_wrap(t, PORTS)
    assert out["source"] == "inside_wrap" and "not where you marked them" in out["why"] and seen == ["brep", "inside_wrap"]
    monkeypatch.setattr(IS, "stage_by_inside_wrap", lambda ws, out, **k: None)
    with pytest.raises(PB.BindError):
        IS.bind_or_wrap(t, PORTS)


def test_a_wrapped_wall_far_from_the_part_is_handed_on_with_the_distance_told(tmp_path, no_mmgs):
    # INT-tmp18 (was: refused too_far): the wall is handed on and its record says how far and where
    def skin(offset):                                   # a skin 1.5 mm inside the bore everywhere
        return [cylinder(3.5, offset, 100.0 - offset)]
    wall = IW.wrap_inside(tube(), IW.openings_of(PORTS), tmp_path, timeout_s=600, program=stub_program(skin),
                          log=lambda s: None)
    far = wall.record["far"]
    assert far["rule"] == "INT-tmp18" and far["p95_mm"] > far["limit_mm"] and len(far["worst_at_mm"]) == 3
    assert "follows the wrap" in WD.inside_delivered_words(wall.record, "test")


def test_a_wrapped_record_binds_by_name_and_says_a_typed_size_the_mouth_disagrees_with():
    """INS-54: the inside wrap's openings ARE the confirmed ones (laid where the user marked them, on the mouth's own
    outline): bound by name; a typed size the mouth disagrees with (a flange recess typed for a 22 mm bore) is said."""
    t = {"source": "inside_wrap", "stls": {"wall": "w.stl", "inlet": "i.stl", "outlet": "o.stl"},
         "openings": {"inlet": {"area": 378.6e-6, "centroid": [0, 0, -0.062]},
                      "outlet": {"area": 78.5e-6, "centroid": [0, 0, 0.1]}}}
    patches = [{"name": "inlet", "type": "inlet", "near_mm": [0, 0, -62], "diameter_mm": 43.96},
               {"name": "outlet", "type": "outlet", "near_mm": [0, 0, 100], "diameter_mm": 10.0},
               {"name": "wall", "type": "wall"}]
    out, wall, note = IS.bind_by_name(t, patches)
    assert wall == "wall" and set(out["stls"]) == {"wall", "inlet", "outlet"} and set(out["openings"]) == {"inlet", "outlet"}
    assert "inlet measures 379 mm2 at the place you marked (you gave 1518 mm2)" in note and "outlet" not in note.split("Sizes:")[1]


def test_the_mouth_behind_a_shallow_recess_is_the_bore():
    """INS-54 for the port gate: an opening confirmed at a 1 mm deep 20 mm recess in front of a 10 mm bore has the
    bore as its mouth (the narrowest outline read at the mouth and deeper in)."""
    part = np.concatenate([tube(0.0, 100.0, 5.0, 12.0), tube(-1.0, 0.0, 10.0, 12.0, nz=2)])
    got = IW.mouth_areas(part, [{"name": "inlet", "type": "inlet", "near_mm": [0, 0, -1], "diameter_mm": 20.0},
                                {"name": "outlet", "type": "outlet", "near_mm": [0, 0, 100], "diameter_mm": 10.0}])
    assert got["inlet"] == pytest.approx(np.pi * 25.0, rel=0.1)
    assert got["outlet"] == pytest.approx(np.pi * 25.0, rel=0.1)


def test_the_port_gate_takes_a_patch_on_the_mouth_behind_a_confirmed_recess(tmp_path):
    from meshpipeline.engines import region_check as RC
    part = np.concatenate([tube(0.0, 100.0, 5.0, 12.0), tube(-1.0, 0.0, 10.0, 12.0, nz=2)]) / 1000.0
    V, F = O.weld(part, tol=1e-12)
    O.write_stl(tmp_path / "input.stl", V, F)
    patches = [{"name": "inlet", "type": "inlet", "near_mm": [0, 0, -1], "diameter_mm": 20.0},
               {"name": "outlet", "type": "outlet", "near_mm": [0, 0, 100], "diameter_mm": 10.0},
               {"name": "wall", "type": "wall"}]

    class Ctx:
        workspace = str(tmp_path)
        intake_patches = patches
        manifest = {"quality": {"patch_areas_m2": {"inlet": 78.5e-6, "outlet": 78.5e-6},
                                "port_openings_m2": {"inlet": 314.2e-6, "outlet": 78.5e-6}}}

        def manifest_or_load(self):
            return self.manifest
    ok, _why = RC.gate_port_areas(Ctx())
    assert ok


def test_a_gap_small_against_the_openings_is_closed_by_a_coarser_wrap_and_said(tmp_path, no_mmgs):
    """WRAP-7: the wrap got out by an unmarked gap; the coarser wrap that stays in is at most a quarter of the smallest
    opening (so the gap is under half of it): that wrap is the fluid, and the result says the gap was closed."""
    T = tube(nz=40)
    c = T.mean(axis=1)
    T = T[~((c[:, 0] > 0) & (np.abs(c[:, 1]) < 0.6) & (np.abs(c[:, 2] - 50.0) < 0.6))]
    alphas = []

    def program(soup, seeds, out, alpha, offset, *, timeout):
        alphas.append(alpha)
        if alpha < 1.0:                                  # fine: it gets out by the gap and wraps the outside
            pieces = [cylinder(7.0 + offset, -offset, 100.0 + offset)]
        else:                                            # coarse enough to bridge it: the bore
            pieces = [cylinder(5.0 - offset, offset, 100.0 - offset)]
        V, F = O.weld(np.concatenate(pieces), tol=1e-9)
        O.write_stl(out, V, F)
        return {"ok": True, "seconds": 0.1, "faces": int(len(F))}
    w = IW.wrap_inside(T, IW.openings_of(PORTS), tmp_path, timeout_s=600, program=program, log=lambda s: None)
    r = w.record
    assert r["small_gap_closed"]["alpha_mm"] == pytest.approx(r["alpha_mm"])
    assert alphas[0] < 1.0 <= r["alpha_mm"] <= IW.ESCALATE_PER_OPENING * 10.0
    assert O.open_and_shared(w.F) == (0, 0)
    words = WD.inside_delivered_words(r)
    assert "narrow against your openings" in words and "If it is an opening, mark it" in words
