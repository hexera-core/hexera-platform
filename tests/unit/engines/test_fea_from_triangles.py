# Responsibility: Pin FEA from a triangle file (18 Dec, the live grid: the bracket as STL, OBJ, GLB and a mesh 3DM was
# refused before a job started, "export a STEP or IGES"): the intake's scripted turn submits the plan for an STL as
# for a STEP, the run stages a closed triangle file as its solid (one per body, cavities kept, the same volume), makes
# a file that does not close close (holes filled, else wrapped, said), and the engineer reads the triangles.
# Boundaries: real admission, real intake executor, real OpenCASCADE and gmsh; no model, no store, no worker.
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from meshpipeline.cad import triangle_solid as TS
from meshpipeline.cad.stl_io import write_stl_binary


# ------------------------------------------------------------------------------------------------- parts ----
def _box(lo, hi, *, inward: bool = False) -> np.ndarray:
    (x0, y0, z0), (x1, y1, z1) = lo, hi
    v = np.array([[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
                  [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]], dtype=float)
    quads = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    t = np.array([tri for a, b, c, d in quads for tri in ((a, b, c), (a, c, d))])
    return v[t[:, [0, 2, 1]] if inward else t]


@pytest.fixture(scope="module")
def bracket(tmp_path_factory) -> dict:
    """The live grid's kind of part: an L bracket (base 120 x 60 x 10 mm, upright 10 x 60 x 38 mm) with two bolt
    holes of 5 mm radius through the base and a 6 mm fillet in its inside corner, drawn in OpenCASCADE and written as
    a fine STL in metres - with the CAD's own volume."""
    import gmsh

    out = tmp_path_factory.mktemp("bracket")
    mine = not gmsh.isInitialized()
    if mine:
        gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("bracket")
        occ = gmsh.model.occ
        base, up = occ.addBox(0, 0, 0, 120, 60, 10), occ.addBox(0, 0, 0, 10, 60, 38)
        part, _ = occ.fuse([(3, base)], [(3, up)])
        holes = [(3, occ.addCylinder(x, 30, -1, 0, 0, 12, 5)) for x in (55, 95)]
        part, _ = occ.cut(part, holes)
        occ.synchronize()
        corner = [c for _d, c in gmsh.model.getEntitiesInBoundingBox(9.9, -0.1, 9.9, 10.1, 60.1, 10.1, 1)]
        part = occ.fillet([t for _d, t in part], corner, [6.0])
        occ.synchronize()
        vol_mm3 = sum(occ.getMass(3, t) for _d, t in gmsh.model.getEntities(3))
        gmsh.write(str(out / "bracket.brep"))
        gmsh.model.remove()
    finally:
        if mine:
            gmsh.finalize()
    # tessellated as CAD programs export STL: strips along the holes and the fillet, fans on the flats
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.StlAPI import StlAPI_Writer

    from meshpipeline.cad.scout import read_cad

    shape = read_cad(out / "bracket.brep")
    BRepMesh_IncrementalMesh(shape, 0.01, False, 0.05, True)
    mm = out / "bracket_mm.stl"
    w = StlAPI_Writer()
    w.ASCIIMode = False
    assert w.Write(shape, str(mm))
    tris = TS.read_triangles(mm)
    return {"tris_m": tris / 1000.0, "cad_m3": vol_mm3 * 1e-9}


def _ws(tmp_path: Path, tris_m: np.ndarray, name: str = "ws") -> Path:
    ws = tmp_path / name
    ws.mkdir()
    write_stl_binary(ws / TS.SURFACE_FILE, tris_m)
    return ws


# ------------------------------------------------------------------------------------- the staged solid ----
def test_a_closed_stl_bracket_stages_as_one_solid_of_the_same_volume(tmp_path, bracket):
    from meshpipeline.cad.scout import read_cad

    ws = _ws(tmp_path, bracket["tris_m"])
    rec = TS.stage(ws)
    assert rec["closed"] and rec["bodies"] == 1 and rec["cavities"] == 0
    assert rec["mended"] is None and rec["wrapped"] is None and rec["words"] == []
    solid = rec["solid"]
    assert solid["bodies"] == 1
    # the staged solid: the triangles' own volume, and the CAD's within 0.1 %
    assert solid["volume_m3"] == pytest.approx(rec["volume_m3"], rel=1e-6)
    assert solid["volume_m3"] == pytest.approx(bracket["cad_m3"], rel=1e-3)
    assert (ws / TS.SOLID_FILE).exists() and json.loads((ws / TS.RECORD_FILE).read_text())["closed"]
    # flat triangles merged into the faces they lie on (the flats, each strip of a hole or the fillet): far fewer
    # faces than triangles
    assert solid["faces"] < rec["triangles"] / 3
    # the FEA path reads it as its staged solid (engines/fea_plan.STAGED_SOLIDS), one solid
    from OCP.TopAbs import TopAbs_SOLID

    from meshpipeline.engines import fea_driver as FD
    assert FD.staged_solid(ws) == ws / TS.SOLID_FILE
    assert TS._count(read_cad(ws / TS.SOLID_FILE), TopAbs_SOLID) == 1
    # staged again (a replay of the attempt): the record as it was, nothing rebuilt
    assert TS.stage(ws) == rec


def test_two_bodies_and_a_sealed_cavity_are_kept_as_they_are(tmp_path):
    two = np.concatenate([_box((0, 0, 0), (0.1, 0.1, 0.1)), _box((0.2, 0, 0), (0.3, 0.1, 0.05))])
    rec = TS.stage(_ws(tmp_path, two, "two"))
    assert rec["bodies"] == 2 and rec["solid"]["bodies"] == 2
    assert rec["solid"]["volume_m3"] == pytest.approx(1e-3 + 5e-4, rel=1e-6)
    hollow = np.concatenate([_box((0, 0, 0), (0.1, 0.1, 0.1)), _box((0.03, 0.03, 0.03), (0.07, 0.07, 0.07),
                                                                     inward=True)])
    rec = TS.stage(_ws(tmp_path, hollow, "hollow"))
    assert rec["bodies"] == 1 and rec["cavities"] == 1 and rec["solid"]["cavities"] == 1
    assert rec["solid"]["volume_m3"] == pytest.approx(1e-3 - 0.04 ** 3, rel=1e-6)


def test_a_cad_part_is_never_touched(tmp_path, bracket):
    ws = _ws(tmp_path, bracket["tris_m"])
    (ws / "geometry.step").write_text("ISO-10303-21;")
    assert TS.stage(ws) is None
    assert not (ws / TS.RECORD_FILE).exists() and not (ws / TS.SOLID_FILE).exists()
    assert TS.stage(tmp_path / "nothing_staged") is None


# ------------------------------------------------------------------------------- a file that does not close ----
def test_a_missing_face_is_filled_flat_and_said(tmp_path, bracket):
    xyz, f = TS.weld(bracket["tris_m"])
    # the biggest flat triangle gone: a hole far wider than a small one
    area = np.linalg.norm(np.cross(xyz[f[:, 1]] - xyz[f[:, 0]], xyz[f[:, 2]] - xyz[f[:, 0]]), axis=1)
    ws = _ws(tmp_path, xyz[np.delete(f, int(area.argmax()), axis=0)])
    rec = TS.stage(ws)
    assert rec["as_uploaded"]["open_edges"] == 3
    assert rec["closed"] and rec["mended"]["holes"] == 1 and rec["mended"]["flat"] == 1 and rec["wrapped"] is None
    assert rec["solid"]["volume_m3"] == pytest.approx(TS.enclosed_volume(*TS.weld(bracket["tris_m"]))[0], rel=1e-6)
    assert "filled" in rec["words"][0] and "mm across" in rec["words"][0]
    # the upload's own surface kept beside the closed one the run meshes
    assert (ws / TS.UPLOADED_STL).exists()
    assert TS.edge_use(TS.weld(TS.read_triangles(ws / TS.SURFACE_FILE))[1]) == (0, 0)


def _grid_box(size: float, n: int) -> np.ndarray:
    """A cube of side `size` from the origin, each face n x n squares of two triangles, wound outward."""
    g = np.linspace(0.0, size, n + 1)
    tris = []
    for axis in range(3):
        for side in (0.0, size):
            for i in range(n):
                for j in range(n):
                    quad = []
                    for u, v in ((g[i], g[j]), (g[i + 1], g[j]), (g[i + 1], g[j + 1]), (g[i], g[j + 1])):
                        p = [0.0, 0.0, 0.0]
                        p[axis], p[(axis + 1) % 3], p[(axis + 2) % 3] = side, u, v
                        quad.append(p)
                    a, b, c, d = quad
                    t = [(a, b, c), (a, c, d)] if side else [(a, c, b), (a, d, c)]
                    tris.extend(t)
    return np.asarray(tris, dtype=float)


def test_a_surface_too_open_to_fill_is_wrapped_and_said_never_refused(tmp_path):
    box = _grid_box(0.1, 10)
    xyz, f = TS.weld(box)
    # one triangle off each of the three faces at a corner: an open rim that is not flat
    corner = int(np.argmin(np.linalg.norm(xyz, axis=1)))
    near = [i for i, t in enumerate(f) if corner in t]
    ws = _ws(tmp_path, xyz[np.delete(f, near, axis=0)])
    rec = TS.stage(ws)
    assert rec["mended"] is None and rec["wrapped"]["offset_mm"] > 0
    assert rec["closed"] and rec["volume_m3"] >= TS.WRAP_HOLDS * 1e-3
    assert "wrapped" in rec["words"][0] and "upload a closed file" in rec["words"][0]
    assert TS.reads_triangles(ws)


# --------------------------------------------------------------------------------------- the engineer ----
def test_the_engineer_reads_the_triangles_and_cfd_is_untouched(tmp_path, bracket):
    from meshpipeline.engines import cfd_engineer as CE
    from meshpipeline.engines import fea_engineer as FE

    ws = _ws(tmp_path, bracket["tris_m"])
    job = FE.EngineerJob()
    rec = job.stage(ws)
    assert rec["closed"]
    assert job.staged(ws) == ws / TS.SURFACE_FILE      # the triangles, as the chat read them
    assert job.prepare(ws) == {}
    box, diag = FE.staged_box(ws / TS.SURFACE_FILE)
    assert diag == pytest.approx(np.linalg.norm([0.12, 0.06, 0.038]), rel=1e-3)
    part = FE.triangle_part(rec)
    assert part["read_as"] == "surface" and part["bodies"] == 1 and "closed_here" not in part
    # a CFD job's workspace is never given a solid from its triangles
    cfd_ws = _ws(tmp_path, bracket["tris_m"], "cfd")
    assert CE.CfdJob().stage(cfd_ws) is None and not (cfd_ws / TS.SOLID_FILE).exists()


@pytest.mark.parametrize("bodies,cavity", [(2, False), (1, True)])
def test_the_engineers_surface_reading_gives_each_body_its_volume(tmp_path, bodies, cavity):
    import gmsh

    from meshpipeline.engineer import gmsh_facts as GF

    parts = [_box((0, 0, 0), (100, 100, 100))]
    if bodies == 2:
        parts.append(_box((200, 0, 0), (300, 100, 50)))
    if cavity:
        parts.append(_box((30, 30, 30), (70, 70, 70), inward=True))
    stl = tmp_path / "part.stl"
    write_stl_binary(stl, np.concatenate(parts))
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        loaded = GF.load(gmsh, str(stl), 1.0)
        vols = gmsh.model.getEntities(3)
        assert loaded["closed"] and len(vols) == bodies
        if cavity:
            assert loaded["sealed_cavities"] == 1
            # the cavity's walls bound the one volume too
            walls = gmsh.model.getBoundary(vols, oriented=False)
            inner = [t for _d, t in walls if gmsh.model.getBoundingBox(2, abs(t))[3] < 80]
            assert inner and len(walls) > len(inner)
        gmsh.model.mesh.generate(3)
        q = GF.mesh_volume(*_nodes_blocks(gmsh))
        want = 1e6 + (5e5 if bodies == 2 else 0) - (4e4 * 1.6 if cavity else 0)
        assert q["mesh_mm3"] == pytest.approx(want, rel=1e-6)
    finally:
        gmsh.finalize()


def _nodes_blocks(gmsh):
    tags, coords, _ = gmsh.model.mesh.getNodes()
    X = np.zeros((int(tags.max()) + 1, 3))
    X[tags.astype(int)] = np.asarray(coords).reshape(-1, 3)
    blocks = []
    for _d, v in gmsh.model.getEntities(3):
        for t, _tags, nodes in zip(*gmsh.model.mesh.getElements(3, v), strict=True):
            assert int(t) == 4
            blocks.append({"kind": "tetrahedra", "v": v, "conn": np.asarray(nodes, dtype=np.int64).reshape(-1, 4)})
    return X, blocks


# ----------------------------------------------------------------------------------- the intake's turn ----
def _scripted_turn(suffix: str):
    from meshpipeline.agents.intake import flow
    from meshpipeline.agents.intake.executor import IntakeExecutionState, IntakeToolExecutor
    from meshpipeline.application import geometry_confirmation as gcf
    from meshpipeline.engines.registry import engine_names

    body = SimpleNamespace(check_mode="fea", part="bracket", bodies=1, clean_summary="The geometry is clean.",
                           size_mm=[120.0, 60.0, 38.0], unit="mm", unit_fixed=False)
    decl = {"role": "assistant", "content": gcf.confirmation_message(body)}
    said = "Tet mesh for FEA structural analysis. Units are mm. Fine cells at the bolt holes and the fillet."
    msgs = [{"role": "user", "content": said}, decl,
            {"role": "user", "content": "I confirmed the geometry check. Go on."}]
    assert flow.turn_mode(msgs, approval_live=False, plan_was_shown=False) == flow.MODE_PLAN
    ref = SimpleNamespace(suffix_hint=suffix, original_filename="fea_bracket" + suffix,
                          identity=lambda: {"source_id": "g1", "interpretation_id": "i1"})
    st = IntakeExecutionState(session_id="s", owner_id="o", revision="r1", user_msg_count=2,
                              latest_user_msg=msgs[-1]["content"],
                              user_texts=tuple(m["content"] for m in msgs if m["role"] == "user"),
                              declared_case=gcf.declared_case([decl]), conversation=tuple(msgs), source_ref=ref)
    ex = IntakeToolExecutor(state=st, job_id="j", implemented_engines=engine_names(), search_tool=None)
    turn = flow.ScriptedPlanTurn(exec_state=st, messages=msgs, model=None, mode=flow.MODE_PLAN)
    return turn, ex, st


@pytest.mark.parametrize("suffix", [".stl", ".obj", ".glb", ".step"])
def test_the_scripted_fea_turn_submits_the_plan_for_a_triangle_file_as_for_a_step(suffix):
    # the grid's bracket.stl: "I can't mesh this file for FEA ... export the bracket ... as a STEP or IGES solid", on
    # every turn. The application's own rounds now reach submit_requirements, with gmsh, as for the STEP
    turn, ex, st = _scripted_turn(suffix)
    assert ex._geometry_form() == ("cad" if suffix == ".step" else "surface")
    assert asyncio.run(turn.run_plan(ex)) is True
    assert turn.used == ["propose_engine_selection", "preview_selected_admission", "submit_requirements"]
    assert st.submit_args["mesh_engine"] == "gmsh"


def test_structural_from_a_surface_is_admitted_by_the_engines_own_declaration():
    from meshpipeline.engines import capability as cap
    from meshpipeline.engines.admission import AdmissionEvidence
    from meshpipeline.engines.purposes import PURPOSES
    from meshpipeline.engines.registry import get_spec

    purpose = next(k for k, p in PURPOSES.items() if p.flow_kind == "structural")
    codes = {r.code for r in get_spec("gmsh").admit(AdmissionEvidence(
        engine="gmsh", purpose=purpose, input_kind="solid-body", geometry_form="surface"))}
    assert "geometry_form_unsupported" not in codes
    assert cap.engines_for("structural", "surface") == ["gmsh"]
