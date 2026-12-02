# Responsibility: Verify the body-fitted route's ground plane on synthetic bodies: the floor laid by the product's own rules (seated at the lowest point, raised into a grazing body), the wall cut where it meets the floor, route P's stack ending on the floor, and a closed mesh with the ground as a wall patch - a block on the ground, a wheel touching it, a car-like body with a gap under it.
# Boundaries: gmsh in process (the mesh image's stages called directly); checkMesh only where OpenFOAM 11 is installed.
from __future__ import annotations

import json
import subprocess
from collections import Counter
from pathlib import Path

import numpy as np
import pytest

from meshpipeline.engines.bodyfit import plan as P
from meshpipeline.engines.bodyfit import prism_layers as PL
from meshpipeline.engines.bodyfit.driver import GroundUnusable, ground_of, plan_case

_PATCHES = [{"name": "body", "type": "wall"}, {"name": "farfield", "type": "farfield"},
            {"name": "ground", "type": "wall"}]
_OF = Path("/opt/openfoam11/etc/bashrc")


def _body(kind: str, ws: Path) -> None:
    """A synthetic CAD body in metres (B-rep + its tessellation), and the staging records the route reads."""
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        occ = gmsh.model.occ
        if kind == "block":                       # a box standing on its flat underside: seated
            occ.addBox(0, 0, 0, 0.4, 0.2, 0.15)
        elif kind == "wheel":                     # a cylinder lying on its side: it meets the floor along a line
            occ.addCylinder(0, 0, 0.1, 0, 0.08, 0, 0.1)
        elif kind == "float":                     # a box 5 cm over the floor: no contact at all
            occ.addBox(0, 0, 0.05, 0.4, 0.2, 0.15)
        elif kind == "cup":                       # an upturned cup on its rim: the air inside is closed off
            outer = occ.addBox(0, 0, 0, 0.3, 0.2, 0.15)
            inner = occ.addBox(0.05, 0.05, -0.01, 0.2, 0.1, 0.11)
            occ.cut([(3, outer)], [(3, inner)])
        else:                                     # a block on four wheels, a gap under it
            b = occ.addBox(0, 0, 0.06, 0.6, 0.25, 0.14)
            wheels = [occ.addCylinder(x, y, 0.05, 0, 0.04, 0, 0.05) for x in (0.1, 0.5) for y in (-0.01, 0.22)]
            occ.fuse([(3, b)], [(3, w) for w in wheels])
        occ.synchronize()
        gmsh.write(str(ws / "bodyfit_input.brep"))
        gmsh.option.setNumber("Mesh.MeshSizeMax", 0.01)
        gmsh.model.mesh.generate(2)
        gmsh.option.setNumber("Mesh.Binary", 1)
        gmsh.write(str(ws / "input.stl"))
    finally:
        gmsh.finalize()
    (ws / "bodyfit_cad.json").write_text(json.dumps({"file": "bodyfit_input.brep", "to_metres": 1.0}))
    (ws / "far_field_request.json").write_text(json.dumps({"flow_axis": "+x"}))


def _case(tmp_path: Path, kind: str) -> tuple[Path, dict]:
    """A planned grounded case, its box and cells made small so the test runs in seconds."""
    ws = tmp_path / kind
    ws.mkdir()
    _body(kind, ws)
    spec = plan_case(ws, {"intake_patches": _PATCHES, "up_axis": "+z"})
    if kind == "float":
        spec["ground"].update(at_m=0.0, contact="gap")
    ext = float(spec["extent_m"])
    bmin, bmax = np.array(spec["body_min"]), np.array(spec["body_max"])
    dmin, dmax = list(bmin - ext), list(bmax + [2 * ext, ext, ext])
    dmin[2] = spec["ground"]["at_m"]
    spec.update(domain_min=dmin, domain_max=dmax, wake_min=None, wake_max=None, wall_m=ext / 25, min_m=ext / 400,
                far_m=ext / 4, layers=3, first_m=ext / 1000, layer_growth=1.2)
    return ws, P.write_spec(ws, spec)


def _polymesh(d: Path):
    def body(name):
        txt = (d / name).read_text()
        return txt[txt.index("\n(\n") + 3: txt.rindex("\n)")].split("\n")
    pts = np.array([[float(x) for x in r.strip("()").split()] for r in body("points")])
    faces = [[int(x) for x in r[r.index("(") + 1: -1].split()] for r in body("faces")]
    own = np.array([int(r) for r in body("owner")])
    nei = np.array([int(r) for r in body("neighbour")])
    import re
    bnd = {m.group(1): (m.group(2), int(m.group(3)), int(m.group(4))) for m in re.finditer(
        r"(\w+)\s*\{\s*type\s+(\w+);\s*nFaces\s+(\d+);\s*startFace\s+(\d+);", (d / "boundary").read_text())}
    return pts, faces, own, nei, bnd


def test_the_ground_is_laid_by_the_products_floor_rules(tmp_path):
    from meshpipeline.engines.bodyfit.staging import body_triangles
    from meshpipeline.engines.ground_contact import MAX_PENETRATION_SHARE
    for kind in ("block", "wheel"):
        ws = tmp_path / kind
        ws.mkdir()
        _body(kind, ws)
        tris = body_triangles(ws)
        g = ground_of(tris, {"intake_patches": _PATCHES, "up_axis": "+z"}, 0)
        assert g["name"] == "ground" and g["axis"] == 2 and g["side"] == "min"
        if kind == "block":                       # seated: the floor at the lowest point
            assert g["contact"] == "seated" and g["at_m"] == pytest.approx(0.0, abs=1e-9)
        else:                                     # grazing: raised into it, never past the product's cap
            assert g["contact"] == "grazing" and 0.0 < g["at_m"] <= MAX_PENETRATION_SHARE * 0.2 + 1e-6
    assert ground_of(tris, {"intake_patches": _PATCHES[:2]}, 0) is None
    with pytest.raises(GroundUnusable, match="into the ground"):
        ground_of(tris, {"intake_patches": _PATCHES, "up_axis": "+z"}, 2)
    g = ground_of(tris, {"intake_patches": _PATCHES, "up_axis": "-y"}, 0)
    assert g["axis"] == 1 and g["side"] == "max"


def test_route_p_ends_its_stack_on_the_floor_and_the_floor_stops_the_columns():
    # a box open at its foot (z = 0): the foot nodes get no layers, the stack tapers to them, and a column leaning
    # down towards the floor is cut by the gap rule
    from tests.unit.engines.test_bodyfit_prism_layers import _box
    V, T = _box([0, 0, 0], [4, 2, 2], n=6)
    T = T[~(V[T][:, :, 2] < 1e-9).all(axis=1)]           # the foot face removed: the wall meets the floor there
    st = PL.build(V, T, first=0.02, growth=1.2, n=5, floor=(2, 0.0, 1))
    foot = np.abs(V[:, 2]) < 1e-9
    assert foot.any() and (st.s[foot] == 0).all() and st.record["nodes_on_ground"] == int(foot.sum())
    ring = np.unique(T[(foot[T]).any(axis=1)].ravel())
    ring = ring[~foot[ring]]
    assert (st.s[ring] <= PL.STEP_FOOT + 1e-12).all()   # the taper beside the floor
    assert (st.points()[:, 2] >= -1e-9).all()            # no layer point under the floor
    gap = PL._floor_gap(np.array([[0, 0, 1.0], [0, 0, 1.0]]), np.array([[0, 0, -1.0], [1.0, 0, 0]]), (2, 0.0, 1))
    assert gap[0] == pytest.approx(1.0) and np.isinf(gap[1])
    assert PL.build(V, T, first=0.02, growth=1.2, n=5).record.get("nodes_on_ground") is None   # default unchanged


@pytest.mark.parametrize("kind", ["block", "wheel", "car", "float"])
def test_a_body_on_the_ground_meshes_closed_with_a_ground_wall(tmp_path, kind):
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    ws, spec = _case(tmp_path, kind)
    floor = float(spec["ground"]["at_m"])
    assert BM.main([str(ws), "surface"]) == 0
    srec = json.loads((ws / "bodyfit_surface.json").read_text())
    assert srec["open_edges"] == 0 and srec["ground_triangles"] > 0
    assert (srec["contact_nodes"] > 0) == (kind != "float") and "contact_recut" not in srec
    # LAD-cfd-27: the floor as meshed is the box's floor less the footprint (the block's 0.08 m2, none floating)
    fl = srec["floor"]
    assert fl["area_mm2"] + fl["footprint_mm2"] == pytest.approx(fl["box_floor_mm2"], rel=1e-7)
    if kind == "block":
        assert fl["footprint_mm2"] == pytest.approx(0.4 * 0.2 * 1e6, rel=1e-6)
    if kind == "float":
        assert fl["footprint_mm2"] == pytest.approx(0.0, abs=1e-6 * fl["box_floor_mm2"])
    assert BM.main([str(ws), "A"]) != 0                    # gmsh's own layers are not run on the ground
    assert BM.main([str(ws), "P"]) == 0
    pts, faces, own, nei, bnd = _polymesh(ws / "constant" / "polyMesh")
    assert bnd["ground"][0] == "wall" and bnd["ground"][1] > 0 and bnd["body"][0] == "wall"
    tol = 1e-6 * float(np.ptp(pts, axis=0).max())
    _t, n, start = bnd["ground"]
    assert all(np.allclose(pts[faces[i]][:, 2], floor, atol=tol) for i in range(start, start + n))
    _t, n, start = bnd["body"]
    wall_z = np.concatenate([pts[faces[i]][:, 2] for i in range(start, start + n)])
    assert wall_z.min() >= floor - tol                    # nothing of the wall under the floor
    # every cell closed: its face area vectors sum to nothing and each of its edges is used twice
    ncell = int(max(own.max(), nei.max())) + 1
    area = np.zeros((ncell, 3))
    edges: list[Counter] = [Counter() for _ in range(ncell)]
    for i, f in enumerate(faces):
        a = sum(np.cross(pts[f[k]], pts[f[(k + 1) % len(f)]]) for k in range(len(f))) / 2
        for c, sg in [(own[i], 1.0)] + ([(nei[i], -1.0)] if i < len(nei) else []):
            area[c] += sg * a
            for k in range(len(f)):
                edges[c][tuple(sorted((f[k], f[(k + 1) % len(f)])))] += 1
    assert np.abs(area).max() < 1e-9 and all(set(e.values()) == {2} for e in edges)
    _t, n, start = bnd["ground"]
    gc = np.array([pts[faces[i]].mean(axis=0) for i in range(start, start + n)])
    under = (gc[:, 0] > 0.2) & (gc[:, 0] < 0.4) & (gc[:, 1] > 0.05) & (gc[:, 1] < 0.15)
    if kind in ("car", "float"):
        assert under.any()                                # the fluid runs under the body: the floor is there
    if kind == "block":
        assert not under.any()                            # the block stands on it: its footprint is no floor
    rec = json.loads((ws / "bodyfit_P.json").read_text())
    assert (rec["nodes_on_ground"] > 0) == (kind != "float") and rec["stitch_faces_shared_by_3_or_more"] == 0
    if _OF.exists():
        from meshpipeline.engines.bodyfit.case_scaffold import write_case_skeleton
        write_case_skeleton(ws)
        out = subprocess.run(["bash", "-lc", f"source {_OF} >/dev/null 2>&1 && cd {ws} && checkMesh"],
                             capture_output=True, text=True).stdout
        assert "Mesh OK." in out
    assert BM.main([str(ws), "B"]) == 0
    msh = (ws / "bodyfit_B.msh").read_text()
    assert '"ground"' in msh and '"body"' in msh and '"farfield"' in msh


def test_air_the_body_and_the_floor_close_off_is_left_out_and_said(tmp_path):
    # LAD-cfd-28: an upturned cup on the floor - the box less the cup is two volumes, the flow and the air under the
    # cup; the flow is kept (it reaches the far field), the pocket left out with its size and place in the record
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    ws, spec = _case(tmp_path, "cup")
    assert spec["ground"]["at_m"] == pytest.approx(0.0, abs=1e-9)
    assert BM.main([str(ws), "surface"]) == 0
    srec = json.loads((ws / "bodyfit_surface.json").read_text())
    pk = srec["closed_pockets"]
    assert srec["fluid_volumes"] == 1 and pk["rule"] == BM.RULE_POCKET and len(pk["pockets"]) == 1
    assert pk["pockets"][0]["volume_mm3"] == pytest.approx(0.2 * 0.1 * 0.1 * 1e9, rel=1e-6)
    assert pk["pockets"][0]["at_mm"] == pytest.approx([150.0, 100.0, 50.0], abs=1e-3)
    assert pk["words"].startswith("a pocket of air under the part is closed off from the flow and was left out: "
                                  "2,000,000 mm3 at (150.0, 100.0, 50.0)")
    # the wall is the cup's outside only (none of the pocket's faces), and the floor is the box's floor less the
    # cup's whole outline (rim and pocket alike)
    raw = (ws / "bodyfit_surface.stl").read_bytes()
    n = int(np.frombuffer(raw[80:84], dtype="<u4")[0])
    tri = np.frombuffer(raw[84:84 + 50 * n], dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]))["v"]
    c = tri.mean(axis=1)
    inside = (c[:, 0] > 50.5) & (c[:, 0] < 249.5) & (c[:, 1] > 50.5) & (c[:, 1] < 149.5) & (c[:, 2] < 99.5)
    assert n > 0 and not inside.any()
    fl = srec["floor"]
    assert fl["footprint_mm2"] == pytest.approx(0.3 * 0.2 * 1e6, rel=1e-6)
    assert fl["area_mm2"] + fl["footprint_mm2"] == pytest.approx(fl["box_floor_mm2"], rel=1e-7)
    assert BM.main([str(ws), "P"]) == 0
    assert BM.pocket_words([]) == ""


def test_the_run_skips_gmsh_layers_on_the_ground_and_weighs_p_and_b(tmp_path, monkeypatch):
    from meshpipeline.engines.bodyfit import runner as R
    (tmp_path / "bodyfit_cad.json").write_text("{}")
    monkeypatch.setattr(R.P, "read_spec", lambda ws: {"wall_name": "body", "layers": 3, "first_m": 1e-4,
                                                      "layer_growth": 1.2, "wall_m": 1e-3,
                                                      "ground": {"name": "ground", "axis": 2, "side": "min"}})
    monkeypatch.setattr(R, "_stage", lambda ws, stage, **kw: (0, {"seconds": 1.0}))
    ran: list[str] = []

    def route(ws, name, spec, **kw):
        ran.append(name)
        return {"route": name, "mesh_ok": True, "fatal": [], "failed_checks": 0, "severe_non_ortho_faces": 0,
                "faces": 1000, "layer_area_full_pct": 60.0}

    def route_p(ws, spec, *, record, log_lines, **kw):
        ran.append("P")
        return {"route": "P", "mesh_ok": True, "fatal": [], "failed_checks": 0, "severe_non_ortho_faces": 9,
                "faces": 1000, "layer_area_full_pct": 90.0}

    monkeypatch.setattr(R, "_route", route)
    monkeypatch.setattr(R, "_route_p", route_p)
    monkeypatch.setattr(R, "_census", lambda *a, **kw: {})
    monkeypatch.setattr(R, "export_volume_vtk", lambda *a, **kw: None)
    # with A not run, the fill probe (LAD-cfd-21) runs first: here the bare wall fills
    monkeypatch.setattr(R, "fill_probe", lambda ws, **kw: {"ok": True, "why": None, "seconds": 1.0})
    out = R._run_bodyfit_local(tmp_path, timeout=3600)
    assert "A" not in ran and ran == ["P", "B"]
    first = out["bodyfit"]["routes"][0]
    assert first["route"] == "A" and "ground" in first["why"]
    # P: 9 faces past 70 of 1,000 is over 1 in 10,000 - the clean B is delivered, and the line says nothing of A
    assert out["bodyfit"]["pick"]["route"] == "B" and "did not pass" not in out["bodyfit"]["pick"]["why"]


def test_the_case_contract_reads_the_ground_the_plan_lays(tmp_path):
    # board 30 Nov: every grounded part stopped at the case contract ("the approved patch 'ground' (wall) is not
    # written - the case writes body, farfield") before any mesh was made
    from meshpipeline.engines.case_contract import _bodyfit_boundary
    spec = {"wall_name": "body", "far_name": "farfield"}
    (tmp_path / "bodyfit_spec.json").write_text(json.dumps(spec))
    assert _bodyfit_boundary(tmp_path).patches == {"body": "wall", "farfield": "farfield"}
    spec["ground"] = {"name": "Ground", "axis": 2, "side": "min", "at_m": 0.0}
    (tmp_path / "bodyfit_spec.json").write_text(json.dumps(spec))
    assert _bodyfit_boundary(tmp_path).patches == {"body": "wall", "farfield": "farfield", "Ground": "wall"}


def test_a_floor_left_whole_under_the_body_is_cut_again_or_steps_aside(tmp_path, monkeypatch):
    # LAD-cfd-27: the CAD kernel's box cut kept the body's own face lying in the floor AND the whole floor under it on
    # two board bodies (00061861, 00062024: the floor faces covered 291.6 / 170.0 mm2 more than the box's floor, and the
    # fill made flat cells between the two sheets). Such a cut is made again with a fuzzy tolerance; a floor that
    # still covers more than the box steps aside with the plain reason
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize(interruptible=False)
    try:
        occ = gmsh.model.occ
        occ.addBox(0, 0, 0, 10, 10, 5)
        occ.addRectangle(2, 2, 0, 3, 3)                   # a face lying in the floor, as the kept body face did
        occ.synchronize()
        spec = {"ground": {"axis": 2, "side": "min"}, "flow_axis": 0}
        floor = [s for _, s in gmsh.model.getEntities(2) if abs(gmsh.model.getBoundingBox(2, s)[5]) < 1e-6]
        assert len(floor) == 2
        faces = dict.fromkeys(floor, (2, 0))
        assert BM._floor_overlap(gmsh, faces, spec, [0, 0, 0], [10, 10, 5]) == pytest.approx(9.0, abs=1e-3)
        whole = next(s for s in floor if occ.getMass(2, s) > 50)
        assert BM._floor_overlap(gmsh, {whole: (2, 0)}, spec, [0, 0, 0], [10, 10, 5]) == 0.0
    finally:
        gmsh.finalize()
    calls = []
    real = BM._floor_overlap

    def first_overlaps(*a, **k):                         # the first cut reads as the board's two did
        calls.append(1)
        return 291.6 if len(calls) == 1 else real(*a, **k)
    monkeypatch.setattr(BM, "_floor_overlap", first_overlaps)
    ws, _spec = _case(tmp_path, "block")
    assert BM.main([str(ws), "surface"]) == 0
    srec = json.loads((ws / "bodyfit_surface.json").read_text())
    assert srec["contact_recut"] == {"floor_overlap_mm2": 291.6, "floor_overlap_after_mm2": 0.0}
    assert srec["open_edges"] == 0 and srec["fluid_volumes"] == 1
    fl = srec["floor"]
    assert fl["area_mm2"] + fl["footprint_mm2"] == pytest.approx(fl["box_floor_mm2"], rel=1e-7)
    monkeypatch.setattr(BM, "_floor_overlap", lambda *a, **k: 291.6)
    ws2 = tmp_path / "again"
    ws2.mkdir()
    for f in ws.iterdir():
        if f.is_file():
            (ws2 / f.name).write_bytes(f.read_bytes())
    assert BM.main([str(ws2), "surface"]) == BM.FAILED
    assert json.loads((ws2 / "bodyfit_surface.json").read_text())["why"] == BM.CONTACT_WORDS


def test_the_plan_carries_the_wrapped_attempts_cap_and_who_lifted_it(tmp_path):
    # LAD-cfd-30: the setting's cap reaches the run; a finer detail preference or words asking to wait lift it
    import meshpipeline.settings.policy as polcfg
    out = {}
    for name, extra in (("plain", {}), ("fine", {"effective_mesh_fidelity": "fine"}),
                        ("wait", {"request_txt": "Hex core mesh please, even if it takes longer."})):
        ws = tmp_path / name
        ws.mkdir()
        _body("block", ws)
        out[name] = plan_case(ws, {"intake_patches": _PATCHES[:2], **extra})["wrap"]
    assert out["plain"]["attempt_max_s"] == polcfg.BODYFIT_WRAPPED_ATTEMPT_MAX_S
    assert out["plain"]["attempt_lifted"] == "" and not out["plain"]["budget_lifted"]
    assert out["fine"]["attempt_lifted"] == "your finer mesh request" and out["fine"]["budget_lifted"]
    assert out["wait"]["attempt_lifted"] == 'your words "takes longer"' and not out["wait"]["budget_lifted"]


def test_route_p_keeps_a_quality_pass_on_its_tetrahedra_only_when_it_is_better(tmp_path, monkeypatch):
    # LAD-cfd-19 (bodyfit_mesh.kept_fill): each optimiser judged on flat tetrahedra, faces past 85, past 70 and the
    # worst - kept only when no count is worse and something is better (fill_better); the fill's boundary never moves
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    ws, _spec = _case(tmp_path, "block")
    assert BM.main([str(ws), "surface"]) == 0
    assert BM.main([str(ws), "P"]) == 0
    rec = json.loads((ws / "bodyfit_P.json").read_text())
    passes = rec["fill_quality_pass"]
    made = passes[0]["made"]
    assert [p["method"] for p in passes[1:]] == ["gmsh", "Netgen"]
    best = made
    for p in passes[1:]:
        if "skipped" in p:
            # Netgen only on a small fill with a face past 70 left (NETGEN_MAX_TETS)
            assert p["method"] == "Netgen" and best[2] == 0
            continue
        assert p["kept"] == BM.fill_better(p["score"], best)
        if p["kept"]:
            best = p["score"]
    # no optimiser: the fill as gmsh made it, judged once
    monkeypatch.setattr(BM, "FILL_OPTIMISERS", ())
    assert BM.main([str(ws), "P"]) == 0
    assert json.loads((ws / "bodyfit_P.json").read_text())["fill_quality_pass"] == [{"made": made}]


def test_netgen_is_not_run_on_a_big_fill_or_one_with_nothing_past_70_left(tmp_path, monkeypatch):
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    ws, _spec = _case(tmp_path, "block")
    assert BM.main([str(ws), "surface"]) == 0
    monkeypatch.setattr(BM, "NETGEN_MAX_TETS", 10)
    assert BM.main([str(ws), "P"]) == 0
    passes = json.loads((ws / "bodyfit_P.json").read_text())["fill_quality_pass"]
    assert passes[-1]["method"] == "Netgen" and "over 10" in passes[-1]["skipped"]


def test_the_fill_judge_lets_the_worst_face_rise_under_85_when_a_count_falls():
    # LAD-cfd-19 amended (kp505, 2 Dec): counts not worse and one better is kept even when the worst face rises,
    # while it stays under FILL_WORST_OK; a worse count, or a worst face rising to 85 or past it, is never kept
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    assert BM.fill_better((0, 0, 68, 77.7), (0, 0, 89, 76.9))
    assert not BM.fill_better((0, 0, 68, 85.2), (0, 0, 89, 76.9))
    assert not BM.fill_better((0, 1, 10, 70.0), (0, 0, 89, 76.9))
    assert BM.fill_better((0, 0, 89, 75.0), (0, 0, 89, 76.9))
    assert not BM.fill_better((0, 0, 89, 76.9), (0, 0, 89, 76.9))
    assert not BM.fill_better((0, 0, 89, 77.0), (0, 0, 89, 76.9))
