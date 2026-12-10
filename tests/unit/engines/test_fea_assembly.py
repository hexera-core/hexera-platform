# Responsibility: Verify FEA ASSEMBLIES end to end on small parts of known geometry: which parts touch or pass into each other (cad/fea_assembly), how they are staged for each connection, and the REAL FEA driver meshing them - bonded as one conformal mesh with shared nodes, contact as separate meshes with named contact pairs - with every part its own set and every face of every part named in each solver file.
# Boundaries: parts are built in the test (tests/fea_fixtures.py) and meshed in-process by the real driver; no solver runs here (tests/unit/engines/test_fea_textbook.py solves the textbook assembly cases in CalculiX).
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("OCP.BRepPrimAPI")
gmsh = pytest.importorskip("gmsh")
pytest.importorskip("vtkmodules.vtkFiltersCore")

from tests import fea_fixtures as fx  # noqa: E402

from meshpipeline.cad import fea_assembly as A  # noqa: E402
from meshpipeline.contracts import decision_record as dr  # noqa: E402
from meshpipeline.engines import fea_driver as FD  # noqa: E402
from meshpipeline.engines import fea_writers  # noqa: E402
from meshpipeline.engines.gmsh import fea_adapter  # noqa: E402


def _stage(shape, ws: Path) -> Path:
    """Stage a part as the builder does for gmsh: the upload read in mm, written in metres, as STEP
    and as gmsh's own B-rep."""
    ws.mkdir(parents=True, exist_ok=True)
    src = fx.write_step(shape, ws / "upload.step")
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("Geometry.OCCScaling", 0.001)
        gmsh.model.occ.importShapes(str(src))
        gmsh.option.setNumber("Geometry.OCCScaling", 1.0)
        gmsh.model.occ.synchronize()
        gmsh.write(str(ws / "geometry.step"))
        gmsh.write(str(ws / "geometry.brep"))
    finally:
        gmsh.finalize()
    return ws


class _Run:
    async def fence(self, _why):
        return None

    def note_authoring(self):
        pass

    def note_native_run(self, produced_usable_mesh):
        pass

    def outcome(self, produced_deliverable, failure_marker="", exhausted=False):
        return SimpleNamespace(produced_deliverable=produced_deliverable, terminal_value=failure_marker)


def _drive(ws: Path, monkeypatch, connection: str = ""):
    from meshpipeline.engines import runtime

    monkeypatch.setattr(runtime, "get_engine", lambda _n: SimpleNamespace(
        run_cartesian_mesh=lambda w, timeout: {"rc": fea_adapter.mesh(w)}))
    state = {"purpose": "structural", **({"fea_connection": connection} if connection else {})}
    return asyncio.run(FD.drive(ws, state, job_id=f"t-{ws.name}", publish=None, run=_Run(),
                                source_path=str(ws / "upload.step")))


def _elsets(text: str) -> dict[str, set[int]]:
    """Each *ELEMENT block's elset -> the node numbers its elements use."""
    out: dict[str, set[int]] = {}
    for m in re.finditer(r"\*ELEMENT, TYPE=C3D10, ELSET=(\w+)\n((?:[^*][^\n]*\n)*)", text):
        out[m.group(1)] = {int(v) for ln in m.group(2).splitlines() for v in ln.split(",")[1:]}
    return out


# #
# what the assembly is
# #

def test_touching_parts_share_a_face_and_overlapping_parts_a_piece():
    rec = A.record(fx.touching_blocks(), mm_per_unit=1.0)
    assert [p["id"] for p in rec["parts"]] == ["Part_1", "Part_2"]
    (itf,) = rec["interfaces"]
    assert itf["kind"] == "touching" and itf["parts"] == ["Part_1", "Part_2"]
    assert itf["area_mm2"] == pytest.approx(100.0, rel=1e-6)
    assert itf["at_mm"] == pytest.approx([10.0, 5.0, 5.0], abs=1e-6)
    assert len(itf["faces"]["Part_1"]) == 1 and len(itf["faces"]["Part_2"]) == 1
    assert rec["free_parts"] == [] and rec["fused"]

    over = A.record(fx.overlapping_blocks(), mm_per_unit=1.0)
    (itf,) = over["interfaces"]
    assert itf["kind"] == "overlap" and itf["overlap_share"] == pytest.approx(0.2, rel=1e-6)
    assert any("pass into each other" in n for n in over["notes"])

    apart = A.record(fx.two_blocks(), mm_per_unit=1.0)
    assert apart["interfaces"] == [] and apart["free_parts"] == ["Part_1", "Part_2"]


def test_every_face_is_named_by_its_part_and_its_place_in_it():
    shape = fx.touching_blocks()
    names = A.global_face_names(shape)
    assert names == [f"Part_1_Face_{j}" for j in range(1, 7)] + [f"Part_2_Face_{j}" for j in range(1, 7)]
    rec = {"faces": {"Face_1": {}, "Face_7": {}}, "hot_spots": [{"faces": ["Face_8"]}],
           "thickness": {"face": "Face_2"}}
    out = A.rename_record(rec, names)
    assert set(out["faces"]) == {"Part_1_Face_1", "Part_2_Face_1"}
    assert out["hot_spots"][0]["faces"] == ["Part_2_Face_2"] and out["thickness"]["face"] == "Part_1_Face_2"


@pytest.mark.parametrize("raw, said", [("SOLID", ""), ("Part1", ""), ("3", ""), ("=>[0:1:1:2]", ""),
                                       ("Open CASCADE STEP translator 7.9 1", ""), ("Valve body", "Valve body"),
                                       ("TornilloM3", "TornilloM3")])
def test_a_generic_body_name_is_no_name(raw, said):
    assert A.readable_body_name(raw) == said


def test_bonded_staging_shares_the_touching_face_and_contact_keeps_both(tmp_path):
    bonded = A.stage(fx.touching_blocks(), A.BONDED, tmp_path / "b")
    assert bonded["mode"] == A.PAIR_BONDED and len(bonded["volumes"]) == 2
    shared = [s for s in bonded["surfaces"] if len(s["names"]) == 2]
    assert len(shared) == 1 and len(bonded["surfaces"]) == 11
    assert bonded["pairs"][0]["kind"] == A.PAIR_BONDED
    contact = A.stage(fx.touching_blocks(), A.CONTACT, tmp_path / "c")
    assert contact["mode"] == A.PAIR_CONTACT and len(contact["surfaces"]) == 12
    (pair,) = contact["pairs"]
    assert pair["kind"] == A.PAIR_CONTACT and pair["faces"] == {"1": ["Part_1_Face_2"], "2": ["Part_2_Face_1"]}
    assert (tmp_path / "c" / A.STAGED).exists() and (tmp_path / "c" / A.SIDECAR).exists()


# #
# the real driver
# #

def test_a_bonded_assembly_is_one_conformal_mesh_with_every_part_and_face_named(tmp_path, monkeypatch):
    ws = _stage(fx.touching_blocks(), tmp_path / "bonded")
    ok, marker, _o = _drive(ws, monkeypatch)                  # no answer: bonded, the default
    assert ok, marker
    cited = {e["rule"] for e in dr.cited_for(f"t-{ws.name}")}
    assert "PLAN-fea-17" in cited
    plan = json.loads((ws / "fea_plan.json").read_text())
    assert plan["assembly"]["mode"] == "bonded" and plan["assembly"]["pairs"] == 1
    assert {z["id"] for z in plan["zones"] if z["kind"] == "part"} == {"P1", "P2"}
    assert any("An assembly of 2 parts" in w for w in plan["words"])
    text = (ws / "mesh.inp").read_text()
    sets = _elsets(text)
    assert set(sets) == {"Part_1", "Part_2"}
    # CONFORMAL: the two parts share their nodes on the face they touch on
    shared = sets["Part_1"] & sets["Part_2"]
    assert len(shared) > 20
    names = set(re.findall(r"\*SURFACE, NAME=(\S+), TYPE=ELEMENT", text))
    assert {f"Part_{p}_Face_{j}" for p in (1, 2) for j in range(1, 7)} <= names
    assert {"Bond_1_Part_1", "Bond_1_Part_2"} <= names and "*CONTACT PAIR" not in text
    q = json.loads((ws / "quality.json").read_text())
    asm = q["fea"]["assembly"]
    assert [p["id"] for p in asm["parts"]] == ["Part_1", "Part_2"] and asm["mode"] == "bonded"
    # the Nastran and Ansys files: a property / material per part, every face named, read back whole
    bdf = fea_writers.read_bdf(ws / "mesh.bdf")
    assert len(bdf.elements) == q["cells"]
    assert {f"Face_{k}" for k in range(1, 13)} <= set(bdf.face_nodes)
    assert "PSOLID         2       2" in (ws / "mesh.bdf").read_text()
    cdb = (ws / "mesh.cdb").read_text()
    assert "CMBLOCK,PART_1,ELEM" in cdb and "CMBLOCK,PART_2_FACE_6,NODE" in cdb
    assert len(fea_writers.read_cdb(ws / "mesh.cdb").elements) == q["cells"]
    from meshpipeline.engines.fea_results import results
    from meshpipeline.engines.fea_review import facts

    res = results(ws)
    assert res["assembly"]["parts"][1]["elements"] > 0 and len(res["faces"]) == 12
    check = facts(ws)["assembly"]
    assert check["parts"]["ok"] and check["joints"]["ok"] and check["faces"]["ok"]


def test_a_contact_assembly_is_meshed_apart_with_a_named_pair_for_every_solver(tmp_path, monkeypatch):
    ws = _stage(fx.touching_blocks(), tmp_path / "contact")
    ok, marker, _o = _drive(ws, monkeypatch, connection="contact")
    assert ok, marker
    text = (ws / "mesh.inp").read_text()
    sets = _elsets(text)
    assert not (sets["Part_1"] & sets["Part_2"])               # separate meshes: no shared node
    assert "*SURFACE INTERACTION, NAME=Contact_hard_frictionless" in text
    pair = re.search(r"\*CONTACT PAIR, INTERACTION=\w+, TYPE=SURFACE TO SURFACE\n(\S+), (\S+)\n", text)
    assert pair and {pair.group(1), pair.group(2)} == {"Contact_1_Part_1", "Contact_1_Part_2"}
    bdf = (ws / "mesh.bdf").read_text()
    assert re.search(r"^BCTABLE\s+1", bdf, re.M) and re.search(r"^BCBODY\s+2\s*3D\s+DEFORM", bdf, re.M)
    assert re.search(r"^BSURFS\s+100001", bdf, re.M) and re.search(r"^BSURFS\s+100002", bdf, re.M)
    cdb = (ws / "mesh.cdb").read_text()
    assert "ET,2,170" in cdb and "ET,3,174" in cdb and "KEYOPT,3,12,0" in cdb
    # one CONTA174 per slave element face, one TARGE170 per master element face
    rows = [ln for ln in cdb.split("EBLOCK", 1)[1].splitlines()[2:] if len(ln) >= 99]
    types = [int(ln[9:18]) for ln in rows if ln[:9].strip().isdigit()]
    assert types.count(2) > 0 and types.count(3) > 0
    q = json.loads((ws / "quality.json").read_text())
    (joint,) = q["fea"]["assembly"]["joints"]
    assert joint["kind"] == "contact" and joint["name"] == "Contact_1"


def test_parts_that_pass_into_each_other_are_fused_where_bonded_and_said(tmp_path, monkeypatch):
    ws = _stage(fx.overlapping_blocks(), tmp_path / "overlap")
    ok, marker, _o = _drive(ws, monkeypatch)
    assert ok, marker
    q = json.loads((ws / "quality.json").read_text())
    asm = q["fea"]["assembly"]
    assert any("pass into each other" in n and "one piece" in n for n in asm["notes"])
    # three solids (Part_1 alone, the shared slab, Part_2 alone): the slab counts with Part_1
    side = json.loads((ws / "assembly.json").read_text())
    assert sorted(v["parts"] for v in side["volumes"]) == [[1], [1, 2], [2]]
    assert all(p["elements"] > 0 for p in asm["parts"])


def test_parts_that_do_not_touch_are_still_meshed_and_said(tmp_path, monkeypatch):
    ws = _stage(fx.two_blocks(), tmp_path / "apart")
    ok, marker, _o = _drive(ws, monkeypatch)
    assert ok, marker
    q = json.loads((ws / "quality.json").read_text())
    assert any("touch no other part" in n for n in q["fea"]["assembly"]["notes"])


def test_the_connection_is_bonded_unless_the_user_said_contact():
    assert FD.connection_of({}) == "bonded"
    assert FD.connection_of({"fea_connection": "contact"}) == "contact"
    assert FD.connection_of({"fea_connection": "glued"}) == "bonded"


def test_the_ansys_contact_faces_point_out_of_their_element():
    from meshpipeline.engines.fea_assembly_deck import _oriented

    xyz = {1: np.array([0.0, 0, 0]), 2: np.array([1.0, 0, 0]), 3: np.array([0.0, 1, 0]), 4: np.array([0.0, 0, 1])}
    conn = np.array([1, 2, 3, 4])
    for lab in range(1, 5):
        a, b, c = (xyz[n] for n in _oriented(conn, lab, lambda ids: np.array([xyz[int(i)] for i in ids])))
        other = ({1, 2, 3, 4} - set(_oriented(conn, lab, lambda ids: np.array([xyz[int(i)] for i in ids])))).pop()
        assert float(np.dot(np.cross(b - a, c - a), xyz[other] - a)) < 0


def test_the_stage_record_names_every_face_by_its_part_and_finds_the_joint(tmp_path):
    from meshpipeline.cad.fea_measure import measure_cad
    from meshpipeline.cad.scout import read_cad

    path = fx.write_step(fx.touching_blocks(), tmp_path / "blocks.step")
    shape = read_cad(path)
    out = A.measure_assembly(shape, measure_cad(shape, mm_per_unit=1.0), source=path, mm_per_unit=1.0)
    assert len(out["faces"]) == 12 and all(k.startswith("Part_") for k in out["faces"])
    assert out["face_names"] == "Part_k_Face_j"
    (itf,) = out[A.FACT_KEY]["interfaces"]
    assert itf["kind"] == "touching" and itf["area_mm2"] == pytest.approx(100.0, rel=1e-6)


def test_a_fuse_that_fails_ties_the_parts_found_pair_by_pair_never_a_stop(tmp_path, monkeypatch):
    # every fuse of more than two parts fails (PLAN-fea-35 runs each fuse in a child process, cad/assembly_join):
    # the pairs fuse, the three together do not, so no fuse joins them and every pair is tied
    from meshpipeline.cad import bounded_steps as BS

    real = BS.run

    def fails_all_at_once(module, payload, steps, budgets, **kw):
        got = real(module, payload, steps, budgets, **kw)
        for s, st in zip(got, steps, strict=True):
            if st.get("op") == "fuse" and len(st["parts"]) > 2:
                s.ok, s.why, s.value = True, BS.FINISHED, {"error": "the parts could not be fused"}
        return got

    monkeypatch.setattr(BS, "run", fails_all_at_once)
    three = fx._compound(fx._box(0, 0, 0, 10, 10, 10), fx._box(10, 0, 0, 10, 10, 10), fx._box(20, 0, 0, 10, 10, 10))
    ws = _stage(three, tmp_path / "tied")
    ok, marker, _o = _drive(ws, monkeypatch)
    assert ok, marker
    text = (ws / "mesh.inp").read_text()
    assert text.count("*TIE, NAME=") == 2 and "*CONTACT PAIR" not in text
    q = json.loads((ws / "quality.json").read_text())
    asm = q["fea"]["assembly"]
    assert asm["mode"] == "tie" and [j["kind"] for j in asm["joints"]] == ["tie", "tie"]
    assert any("could not be joined in the CAD" in n and "tied where they meet" in n for n in asm["notes"])
    cdb = (ws / "mesh.cdb").read_text()
    assert "KEYOPT,5,12,5" in cdb
    # Nastran: every pair in the contact table is glued (IGLUE, the 7th field of its SLAVE row, is 1), and
    # reaches (ERROR, the 3rd) as far as CalculiX's *TIE does
    rows = re.findall(r"^\s+SLAVE\s+\d+\s+(\S+)(?:\s+0\.){3}\s+(\d)\s+0\s*$", (ws / "mesh.bdf").read_text(), re.M)
    assert [glue for _err, glue in rows] == ["1", "1"]
    tol = [float(v) for v in re.findall(r"^\*TIE, NAME=\S+, POSITION TOLERANCE=([^,\s]+), ADJUST=NO$", text, re.M)]
    assert len(tol) == 2
    for (err, _glue), want in zip(rows, tol, strict=True):
        assert float(re.sub(r"(?<=\d)([+-])", r"E\1", err)) == pytest.approx(want, rel=1e-3)


def test_the_viewer_names_an_assemblys_faces_as_the_files_do(tmp_path, monkeypatch):
    from meshpipeline.engines.fea_results import viewer_face_names
    from meshpipeline.engines.gmsh.viewer_surface import read_msh

    ws = _stage(fx.touching_blocks(), tmp_path / "viewer")
    ok, marker, _o = _drive(ws, monkeypatch)
    assert ok, marker
    names = viewer_face_names(ws)
    mesh = read_msh(ws, by_face=True, face_names=names)
    shown = [n for n, _polys in mesh["patches"]]
    # 11 surfaces (the shared one once, under Part_1's name): every face of Part_1, five of Part_2
    assert shown == [f"Part_1_Face_{j}" for j in range(1, 7)] + [f"Part_2_Face_{j}" for j in range(2, 7)]


def test_a_body_drawn_twice_is_one_piece_when_bonded_and_said(tmp_path, monkeypatch):
    from meshpipeline.engines.fea_review import facts

    ws = _stage(fx.doubled_block(), tmp_path / "doubled")
    ok, marker, _o = _drive(ws, monkeypatch)
    assert ok, marker
    asm = json.loads((ws / "quality.json").read_text())["fea"]["assembly"]
    assert [p["id"] for p in asm["parts"]] == ["Part_1"] and asm["absorbed"] == ["Part_2"]
    assert any("Part_2 lies wholly inside Part_1" in n for n in asm["notes"])
    assert facts(ws)["assembly"]["parts"]["ok"]


def test_cad_names_reach_the_solver_files_as_plain_ascii(tmp_path, monkeypatch):
    from meshpipeline.engines.fea_assembly_deck import ascii_name

    assert ascii_name("Gehäuse") == "Gehause" and ascii_name("Bolzen Ø8") == "Bolzen 8"
    monkeypatch.setattr(A, "match_body_names", lambda _named, parts: ["Gehäuse", "Bolzen Ø8"][:len(parts)])
    ws = _stage(fx.touching_blocks(), tmp_path / "names")
    ok, marker, _o = _drive(ws, monkeypatch)
    assert ok, marker
    text = (ws / "mesh.inp").read_text(encoding="ascii")
    assert "Part_1 (Gehause)" in text and "Part_2 (Bolzen 8)" in text
    assert "Gehause" in (ws / "mesh.bdf").read_text(encoding="ascii")


def test_three_bodies_on_one_place_give_every_pair_its_interface():
    tripled = fx._compound(fx._box(0, 0, 0, 10, 10, 10), fx._box(0, 0, 0, 10, 10, 10), fx._box(0, 0, 0, 10, 10, 10))
    rec = A.record(tripled, mm_per_unit=1.0)
    assert sorted(tuple(i["parts"]) for i in rec["interfaces"]) == [
        ("Part_1", "Part_2"), ("Part_1", "Part_3"), ("Part_2", "Part_3")]
    assert rec["free_parts"] == []


def test_parts_meshed_apart_never_share_a_face_the_file_already_shared(tmp_path):
    shared = A.fuse(A.solids(fx.touching_blocks())).shape          # two solids sharing their face
    assert len(A.global_face_names(shared)) == 11
    side = A.stage(shared, A.CONTACT, tmp_path / "c")
    assert len(side["surfaces"]) == 12 and all(len(s["names"]) == 1 for s in side["surfaces"])
    (pair,) = side["pairs"]
    assert pair["faces"]["1"] and pair["faces"]["2"]


def test_a_bonded_assembly_no_pass_can_mesh_as_one_is_tied_never_stopped(tmp_path, monkeypatch):
    from meshpipeline.engines import runtime

    def mesher(w, timeout):
        plan = json.loads((Path(w) / "fea_plan.json").read_text())
        if plan["assembly"]["mode"] == "bonded":
            return {"rc": 1}                       # the fused parts could not be filled
        return {"rc": fea_adapter.mesh(w)}

    ws = _stage(fx.touching_blocks(), tmp_path / "fallback")
    monkeypatch.setattr(runtime, "get_engine", lambda _n: SimpleNamespace(run_cartesian_mesh=mesher))
    ok, marker, _o = asyncio.run(FD.drive(ws, {"purpose": "structural"}, job_id=f"t-{ws.name}", publish=None,
                                          run=_Run(), source_path=str(ws / "upload.step")))
    assert ok, marker
    text = (ws / "mesh.inp").read_text()
    assert text.count("*TIE, NAME=") == 1
    asm = json.loads((ws / "quality.json").read_text())["fea"]["assembly"]
    assert asm["mode"] == "tie" and any("could not be meshed as one" in n for n in asm["notes"])
    passes = json.loads((ws / "fea_passes.json").read_text())
    assert passes["delivered"] > 2


def test_a_part_wholly_inside_another_is_said_when_no_pair_can_join_them(tmp_path):
    # a 4 mm block strictly inside a 10 mm one: they meet only inside the big one's material
    inner = fx._compound(fx._box(0, 0, 0, 10, 10, 10), fx._box(3, 3, 3, 4, 4, 4))
    side = A.stage(inner, A.CONTACT, tmp_path / "c")
    assert side["pairs"] == [] and side["unpaired"] == [{"inner": "Part_2", "outer": "Part_1"}]
    assert any("Part_2 lies wholly inside Part_1" in n and "not joined by a contact pair" in n
               for n in side["notes"])


def test_a_memory_kill_ends_a_bonded_attempt_with_no_tied_retry(tmp_path, monkeypatch):
    from meshpipeline.engines import runtime

    modes = []

    def mesher(w, timeout):
        modes.append(json.loads((Path(w) / "fea_plan.json").read_text())["assembly"]["mode"])
        return {"rc": -9, "signal": "SIGKILL"}

    ws = _stage(fx.touching_blocks(), tmp_path / "oom")
    monkeypatch.setattr(runtime, "get_engine", lambda _n: SimpleNamespace(run_cartesian_mesh=mesher))
    ok, _marker, _o = asyncio.run(FD.drive(ws, {"purpose": "structural"}, job_id=f"t-{ws.name}", publish=None,
                                           run=_Run(), source_path=str(ws / "upload.step")))
    from meshpipeline.contracts.mesh_machine import MACHINES

    # RUN-3: the same plan on every machine up to the largest - never re-planned, never tied
    assert not ok and modes == ["bonded"] * (1 + len(MACHINES))


def test_each_parts_base_holds_through_its_whole_volume(tmp_path, monkeypatch):
    """A 10 mm block beside a 100 mm block: the small block is sized as itself all through, not only on
    its faces (its centre is 5 mm from every face, where a face-only size would have grown)."""
    from meshpipeline.engines.fea_plan import MIN_DIVISIONS

    shape = fx._compound(fx._box(0, 0, 0, 100, 100, 100), fx._box(100, 0, 0, 10, 10, 10))
    ws = _stage(shape, tmp_path / "ceiling")
    ok, marker, _o = _drive(ws, monkeypatch)
    assert ok, marker
    plan = json.loads((ws / "fea_plan.json").read_text())
    small = next(z for z in plan["zones"] if z["kind"] == "part" and z["part"] == "Part_2")
    size = small["size_m"]
    assert size == pytest.approx(10 * 3 ** 0.5 / MIN_DIVISIONS * 1e-3, rel=1e-3)
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(str(ws / "mesh.msh"))
        _t, tags, nodes = gmsh.model.mesh.getElements(3)
        conn = np.asarray(nodes[0]).reshape(len(tags[0]), -1)[:, :4]
        ntag, xyz, _p = gmsh.model.mesh.getNodes()
        at = dict(zip(ntag.tolist(), np.asarray(xyz).reshape(-1, 3), strict=True))
        pts = np.array([[at[int(n)] for n in row] for row in conn])
    finally:
        gmsh.finalize()
    centre = pts.mean(axis=1)
    inside = (centre[:, 0] > 0.1005) & (centre[:, 0] < 0.1095) & (centre[:, 1] < 0.0095) & (centre[:, 2] < 0.0095) \
        & (centre[:, 1] > 0.0005) & (centre[:, 2] > 0.0005)
    edges = np.max([np.linalg.norm(pts[inside][:, a] - pts[inside][:, b], axis=1)
                    for a, b in ((0, 1), (0, 2), (0, 3), (1, 2), (1, 3), (2, 3))], axis=0)
    assert inside.sum() > 50 and float(np.median(edges)) < 1.6 * size


def _cube_surface(cubes):
    """A labelled triangle surface (mm) of axis-aligned cubes, outward facing, faces Part_k_Face_j."""
    from meshpipeline.cad.fea_features import Surface

    quads = [((0, 2, 3, 1), 0), ((4, 5, 7, 6), 0), ((0, 1, 5, 4), 0), ((2, 6, 7, 3), 0), ((0, 4, 6, 2), 0),
             ((1, 3, 7, 5), 0)]
    xyz, tris, label, names = [], [], [], []
    for k, (x, y, z, d) in enumerate(cubes, start=1):
        base = len(xyz)
        xyz += [(x + d * i, y + d * j, z + d * m) for i in (0, 1) for j in (0, 1) for m in (0, 1)]
        for j, ((q0, q1, q2, q3), _u) in enumerate(quads, start=1):
            names.append(f"Part_{k}_Face_{j}")
            tris += [(base + q0, base + q2, base + q1), (base + q0, base + q3, base + q2)]
            label += [len(names) - 1] * 2
    return Surface(np.asarray(xyz, float), np.asarray(tris), np.asarray(label), names)


def test_the_estimate_holds_a_parts_base_at_its_centre():
    from meshpipeline.engines.fea_size_field import SizeField

    surf = _cube_surface([(0, 0, 0, 100), (100, 0, 0, 10)])
    signed = SizeField(surf, [], growth=1.3).signed(np.array([[50.0e-3, 50e-3, 50e-3]]))
    assert signed[0] < 0                                                    # the cubes face outward
    faces = [f"Part_2_Face_{j}" for j in range(1, 7)]
    zone = {"id": "P2", "kind": "part", "faces": faces, "size_m": 1.0e-3, "reach_m": 0.0, "part": "Part_2"}
    field = SizeField(surf, [zone], growth=1.3)
    h = field.zone_size(np.array([[105e-3, 5e-3, 5e-3], [130e-3, 5e-3, 5e-3]]))
    assert h[0] == pytest.approx(1.0e-3)                                   # the centre: the part's own size
    assert h[1] == pytest.approx(1.0e-3 + 0.3 * 20e-3)                     # outside: grows from its faces


def test_overlapping_parts_tied_are_said_to_count_the_shared_piece_twice(tmp_path):
    side = A.stage(fx.overlapping_blocks(), A.BONDED, tmp_path / "t", tie=True)
    assert side["mode"] == "tie"
    assert any("counted in both parts" in n for n in side["notes"])
    assert not any("ADJUST" in n for n in side["notes"])


def test_the_pruned_size_field_equals_measuring_every_zone_everywhere():
    """sizes() skips a zone where its box proves it cannot be finer: the answer must be the one measuring
    every zone at every point gives."""
    from meshpipeline.engines.fea_size_field import SizeField

    surf = _cube_surface([(0, 0, 0, 40), (40, 0, 0, 10), (0, 40, 0, 20)])
    zones = [{"id": f"F{k}", "kind": "hole", "faces": [f], "size_m": s, "reach_m": 0.5e-3}
             for k, (f, s) in enumerate([("Part_1_Face_2", 0.4e-3), ("Part_2_Face_3", 0.8e-3),
                                         ("Part_3_Face_1", 0.5e-3), ("Part_1_Face_5", 2e-3)])]
    zones += [{"id": f"P{k}", "kind": "part", "faces": [f"Part_{k}_Face_{j}" for j in range(1, 7)],
               "size_m": s, "reach_m": 0.0, "part": f"Part_{k}"} for k, s in ((1, 6.9e-3), (2, 1.7e-3), (3, 3.5e-3))]
    field = SizeField(surf, zones, growth=1.3)
    rng = np.random.default_rng(0)
    pts = rng.uniform([-5e-3, -5e-3, -5e-3], [55e-3, 65e-3, 45e-3], size=(4000, 3))
    got = field.zone_size(pts)
    want = np.full(len(pts), np.inf)
    for g in field.groups:
        if g.inside:
            continue
        d = np.abs(g.faces(pts))
        want = np.minimum(want, g.size + 0.3 * np.maximum(0.0, d - g.reach))
    inside = [g for g in field.groups if g.inside]
    for g in inside:
        box = np.linalg.norm(np.maximum(0.0, np.maximum(g.lo - pts, pts - g.hi)), axis=1)
        sd = box.copy()
        sd[box <= 0] = g.faces(pts[box <= 0])
        want = np.minimum(want, g.size + 0.3 * np.maximum(0.0, sd))
    assert np.allclose(got, want, rtol=1e-12, atol=0)


def _self_crossing_solid():
    """ONE solid whose two outer shells pass through each other (a CAD defect: the body overlaps itself)."""
    from OCP.BRep import BRep_Builder
    from OCP.TopAbs import TopAbs_SHELL
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS, TopoDS_Solid

    b = BRep_Builder()
    solid = TopoDS_Solid()
    b.MakeSolid(solid)
    for box in (fx._box(0, 0, 0, 10, 10, 10), fx._box(5, 5, 5, 10, 10, 10)):
        ex = TopExp_Explorer(box, TopAbs_SHELL)
        b.Add(solid, TopoDS.Shell_s(ex.Current()))
    return solid


def _stage_facts(shape, names=None):
    """What the FEA stage reads for a file: its bodies, the clean check, the assembly measured."""
    from meshpipeline.cad import suspect_defects as SD
    from meshpipeline.cad.fea_measure import FACT_KEY
    from meshpipeline.cad.validity_brep import check_shape

    rec = A.record(shape, mm_per_unit=1.0, names=names)
    validity = check_shape(shape).as_dict()
    many = len(A.solids(shape)) > 1
    measured = {A.FACT_KEY: rec, **({"face_names": "Part_k_Face_j"} if many else {})}
    measured["suspects"] = SD.find(shape, measured, validity=validity)
    return {"solids": len(A.solids(shape)), "source_format": "step", "validity": validity, FACT_KEY: measured}


def test_a_part_that_overlaps_itself_is_a_warning_named_and_the_mesh_is_tried():
    """MESH-1 (Areen, 24 Oct): a readable solid is never stopped by our broken-CAD checks - the stage
    warns with the part and faces named, and the user goes on."""
    from meshpipeline.application import fea_check

    shape = fx._compound(_self_crossing_solid(), fx._box(30, 0, 0, 10, 10, 10))
    facts = _stage_facts(shape, names=["Housing", "Cover"])
    hit = next(r for r in facts["validity"]["reasons"] if r["code"] == "self_intersection")
    assert hit["details"]["bodies"] == [1]
    assert fea_check.blocker(facts) == ("", "", "")
    view = fea_check.fea_view(facts)
    assert view["can_proceed"] is True and view["single_part_only"] == ""
    # a crossing two measures confirm is said on the stage (fea_check._suspects) - the repair's inspection names
    # none here, so nothing says it twice
    said = " ".join(view["warnings"])
    assert "Part Housing (Part_1) may have faces crossing each other at Part_1_Face_" in said
    assert fea_check.TRY_ANYWAY in said and fea_check.TRY_ANYWAY in view["clean_summary"]


def test_a_single_part_that_overlaps_itself_is_a_warning_too():
    from meshpipeline.application import fea_check

    facts = _stage_facts(_self_crossing_solid())
    assert fea_check.blocker(facts) == ("", "", "")
    said = fea_check.warnings(facts)
    assert said and said[0].startswith("The part may have faces crossing each other at Face_")


def test_parts_that_pass_into_each_other_are_no_stop_and_nothing_is_healed():
    from meshpipeline.application import fea_check
    from meshpipeline.cad.fea_measure import FACT_KEY

    shape = fx.overlapping_blocks()
    facts = _stage_facts(shape)
    assert any(r["code"] == "bodies_overlap" for r in facts["validity"]["reasons"])
    assert fea_check.blocker(facts) == ("", "", "")
    assert fea_check.fea_view(facts)["can_proceed"] is True
    rec = facts[FACT_KEY][A.FACT_KEY]
    assert [i["kind"] for i in rec["interfaces"]] == ["overlap"]



def test_an_assembly_solver_file_that_fails_is_left_out_not_the_deck(tmp_path, monkeypatch):
    from meshpipeline.engines import fea_assembly_deck as AD

    monkeypatch.setattr(AD, "write_inp", lambda path, prep, **k: (Path(path).write_text("INP"), {"file": "mesh.inp"})[1])
    monkeypatch.setattr(AD, "write_bdf", lambda path, prep, **k: (Path(path).write_text("BDF"), {"file": "mesh.bdf"})[1])

    def broken(path, prep, **k):
        Path(path).write_text("half")
        raise MemoryError("cdb")

    monkeypatch.setattr(AD, "write_cdb", broken)
    out = AD.write_all(tmp_path, prep=None)
    assert out["deck"] == {"file": "mesh.inp"} and out["nastran"] == {"file": "mesh.bdf"}
    assert "MemoryError" in out["ansys"]["error"] and not (tmp_path / "mesh.cdb").exists()


def test_the_histogram_on_every_core_is_the_one_on_one_core(monkeypatch):
    """Planning measures the octree in worker processes (the caldera took 25 minutes on one core):
    every cube is its own, so the histogram must be the same to the bit."""
    from meshpipeline.engines import fea_size_field as SF

    surf = _cube_surface([(0, 0, 0, 40), (40, 0, 0, 10), (0, 40, 0, 20)])
    zones = [{"id": "F0", "kind": "hole", "faces": ["Part_1_Face_2"], "size_m": 0.6e-3, "reach_m": 0.5e-3}]
    zones += [{"id": f"P{k}", "kind": "part", "faces": [f"Part_{k}_Face_{j}" for j in range(1, 7)],
               "size_m": s, "reach_m": 0.0, "part": f"Part_{k}"} for k, s in ((1, 6.9e-3), (2, 1.7e-3), (3, 3.5e-3))]
    field = SF.SizeField(surf, zones, growth=1.3)
    monkeypatch.setattr(SF, "PARALLEL_MIN_POINTS", 50)
    one = field.histogram(coarsest=8e-3, per_h3=6.0, workers=1)
    many = field.histogram(coarsest=8e-3, per_h3=6.0, workers=3)
    assert one.cubes == many.cubes and one.cubes > 1000 and one.rows == many.rows


def test_the_planning_workers_never_run_the_callers_script_again(tmp_path):
    """The histogram workers are plain child processes: a calling script with no main guard (a lab
    harness) is not re-run in them, as multiprocessing spawn would (24 Oct, the watchdog lab run)."""
    import subprocess
    import sys

    script = tmp_path / "no_guard.py"
    script.write_text(
        "import numpy as np\n"
        "from tests.unit.engines.test_fea_assembly import _cube_surface\n"
        "from meshpipeline.engines import fea_size_field as SF\n"
        "SF.PARALLEL_MIN_POINTS = 50\n"
        "f = SF.SizeField(_cube_surface([(0, 0, 0, 40)]), [], growth=1.3)\n"
        "h = f.histogram(coarsest=8e-3, per_h3=6.0, workers=2)\n"
        "print(\"RAN\", h.cubes)\n")
    import os
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(Path(__file__).resolve().parents[3]), *sys.path])}
    out = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=300, env=env)
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.count("RAN") == 1


def test_a_volume_the_fill_left_empty_is_found():
    """fc_computer_desk (24 Oct): gmsh warned "No elements in volume 5" and carried on; the part's faces
    then crashed the deck writer. An empty volume is now a failed fill, named."""
    from meshpipeline.engines.gmsh.fea_adapter import empty_volumes

    class _Mesh:
        @staticmethod
        def getElements(dim, tag):
            return ([4], [[1, 2, 3]] if tag != 5 else [[]], [[]])

    gm = SimpleNamespace(model=SimpleNamespace(mesh=_Mesh()))
    assert empty_volumes(gm, [1, 5, 7]) == [5]


def test_a_bonded_assembly_with_an_empty_volume_is_tied_at_once(tmp_path, monkeypatch):
    """PLAN-fea-17 at once: no other 3D algorithm fills the fused slivers, so the next pass is the tie."""
    from meshpipeline.engines import runtime
    from meshpipeline.engines.gmsh.fea_adapter import EMPTY_VOLUMES

    modes = []

    def mesher(w, timeout):
        mode = json.loads((Path(w) / "fea_plan.json").read_text())["assembly"]["mode"]
        modes.append(mode)
        if mode == "bonded":
            return {"rc": 1, "log_tail": f"{EMPTY_VOLUMES} 5\nRuntimeError: {EMPTY_VOLUMES} volume(s) [5] empty"}
        return {"rc": 1, "log_tail": "some other failure"}

    ws = _stage(fx.touching_blocks(), tmp_path / "hollow")
    monkeypatch.setattr(runtime, "get_engine", lambda _n: SimpleNamespace(run_cartesian_mesh=mesher))
    asyncio.run(FD.drive(ws, {"purpose": "structural"}, job_id=f"t-{ws.name}", publish=None,
                         run=_Run(), source_path=str(ws / "upload.step")))
    assert modes[0] == "bonded" and modes[1] == "tie"


def test_a_bonded_assembly_whose_fused_boundary_crosses_itself_is_tied_at_once(tmp_path, monkeypatch):
    """fc_folding_chair (24 Oct): the fused slats left a boundary gmsh could not recover ("PLC Error: A
    segment and a facet intersect") - 67 minutes of passes that could only fail the same way. Tied now."""
    from meshpipeline.engines import runtime

    modes = []

    def mesher(w, timeout):
        mode = json.loads((Path(w) / "fea_plan.json").read_text())["assembly"]["mode"]
        modes.append(mode)
        return {"rc": 1, "log_tail": "Error   : PLC Error:  A segment and a facet intersect at point\n"}

    ws = _stage(fx.touching_blocks(), tmp_path / "plc")
    monkeypatch.setattr(runtime, "get_engine", lambda _n: SimpleNamespace(run_cartesian_mesh=mesher))
    asyncio.run(FD.drive(ws, {"purpose": "structural"}, job_id=f"t-{ws.name}", publish=None,
                         run=_Run(), source_path=str(ws / "upload.step")))
    assert modes[:2] == ["bonded", "tie"]


def test_suspected_defects_are_renamed_with_the_assembly():
    """MESH-2 holds the faces the mesher failed on (Part_k_Face_j) against the flagged ones: they must be
    named alike (fw_hinge_r, 24 Oct: Face_77 against Part_1_Face_77 never matched)."""
    rec = {"suspects": [{"kind": "fold", "faces": ["Face_2", "Face_3"]}]}
    out = A.rename_record(rec, ["Part_1_Face_1", "Part_1_Face_2", "Part_2_Face_1"])
    assert out["suspects"][0]["faces"] == ["Part_1_Face_2", "Part_2_Face_1"]


def _invalid_mesher(modes, interface):
    def mesher(w, timeout):
        w = Path(w)
        mode = json.loads((w / "fea_plan.json").read_text())["assembly"]["mode"]
        modes.append(mode)
        (w / "mesh.inp").write_text("*NODE\n")
        (w / "quality.json").write_text(json.dumps({
            "cells": 100, "min_sicn": -0.22, "fatal": ["degenerate elements (SICN <= 0)"],
            "fea_bad_surfaces": [3, 4, 5, 6], "fea_bad_interface": interface, "fea": {"rules": {}}}))
        return {"rc": 4, "log_tail": ""}
    return mesher


def test_an_invalid_fused_pass_with_bad_elements_on_the_joints_is_tied_at_once(tmp_path, monkeypatch):
    """kart_roll_cage (24 Oct): two fused passes (1,495 s, then an AI-lever retry of 3,700 s), both with
    inverted elements on the fused interfaces, before the tie passed in 2.4 min. Tied after the first."""
    from meshpipeline.engines import runtime

    modes: list = []
    ws = _stage(fx.touching_blocks(), tmp_path / "joints")
    monkeypatch.setattr(runtime, "get_engine", lambda _n: SimpleNamespace(
        run_cartesian_mesh=_invalid_mesher(modes, [3, 4, 5])))
    asyncio.run(FD.drive(ws, {"purpose": "structural"}, job_id=f"t-{ws.name}", publish=None,
                         run=_Run(), source_path=str(ws / "upload.step")))
    assert modes[:2] == ["bonded", "tie"]
    assert (ws / FD.PASS_FOLDER.format(n=1)).is_dir()


def test_an_invalid_fused_pass_elsewhere_keeps_the_ladder(tmp_path, monkeypatch):
    """Bad elements inside a part (not on the joints): the ladder's own next pass, still fused."""
    from meshpipeline.engines import runtime

    modes: list = []
    ws = _stage(fx.touching_blocks(), tmp_path / "inside")
    monkeypatch.setattr(runtime, "get_engine", lambda _n: SimpleNamespace(
        run_cartesian_mesh=_invalid_mesher(modes, [3])))
    asyncio.run(FD.drive(ws, {"purpose": "structural"}, job_id=f"t-{ws.name}", publish=None,
                         run=_Run(), source_path=str(ws / "upload.step")))
    assert modes[:2] == ["bonded", "bonded"]


def test_every_pass_keeps_its_own_gmsh_log(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    for n in (1, 2):
        (ws / "gmshfea.log").write_text(f"pass {n}")
        FD._keep_pass_log(ws, n)
    assert [(ws / FD.PASS_FOLDER.format(n=n) / "gmshfea.log").read_text() for n in (1, 2)] == ["pass 1", "pass 2"]


def test_fused_faces_whose_edges_do_not_close_are_tied_at_once(tmp_path, monkeypatch):
    """kart_chassis (25 Oct): the fused tubes left face loops gmsh could not close, twice, before the tie."""
    from meshpipeline.engines import runtime

    modes = []

    def mesher(w, timeout):
        modes.append(json.loads((Path(w) / "fea_plan.json").read_text())["assembly"]["mode"])
        return {"rc": 1, "log_tail": "Exception: The 1D mesh seems not to be forming a closed loop\n"}

    ws = _stage(fx.touching_blocks(), tmp_path / "loops")
    monkeypatch.setattr(runtime, "get_engine", lambda _n: SimpleNamespace(run_cartesian_mesh=mesher))
    asyncio.run(FD.drive(ws, {"purpose": "structural"}, job_id=f"t-{ws.name}", publish=None,
                         run=_Run(), source_path=str(ws / "upload.step")))
    assert modes[:2] == ["bonded", "tie"]


def test_an_assembly_failing_where_parts_pass_into_each_other_is_never_a_cad_repair():
    """fc_glass_frames (25 Oct): two frame members passing into each other is the tie's job; only one
    part confirmed broken by two measures is told as the CAD's."""
    passes = [{"bad_faces": ["Face_3", "Face_9"]}]
    asm = {"assembly_plan": {"mode": "tie"}}
    overlap = {"kind": "self_overlap", "body": 0, "faces": ["Face_3"], "confirmed": False}
    one_check = {"kind": "self_overlap", "body": 2, "faces": ["Face_9"], "confirmed": False}
    assert FD.defect_at_failure({**asm, "suspects": [overlap, one_check]}, passes) is None
    broken = {"kind": "self_overlap", "body": 2, "faces": ["Face_9"], "confirmed": True}
    got = FD.defect_at_failure({**asm, "suspects": [overlap, broken]}, passes)
    assert got["faces"] == ["Face_9"] and got["suspects"] == [broken]
    # a single part keeps #299's rule (one measure at the failing faces)
    assert FD.defect_at_failure({"suspects": [one_check]}, passes)["faces"] == ["Face_9"]


def test_a_bonded_assembly_with_many_parts_passing_into_each_other_is_tied_from_the_start(tmp_path):
    """lp_lptl_support (25 Oct): welded tubes passing into each other in 26 pieces; its fused mesh ran
    past the 230-minute wall. That many pieces is staged apart and tied before any pass."""
    n = A.TIE_FIRST_PIECES
    many = A.stage(fx.overlapping_chain(n + 1), A.BONDED, tmp_path / "many")      # n pieces
    assert many["mode"] == A.PAIR_TIE
    assert many["tie_first"] == {"overlap_pieces": n, "overlap_pairs": n, "at": n}
    assert any("too many to mesh as one piece" in t for t in many["notes"])
    few = A.stage(fx.overlapping_chain(n), A.BONDED, tmp_path / "few")
    assert few["mode"] == A.PAIR_BONDED and few["tie_first"] is None
    # contact is staged apart anyway: nothing to decide
    assert A.stage(fx.overlapping_chain(n + 1), A.CONTACT,
                   tmp_path / "contact")["tie_first"] is None


def test_a_fused_fill_that_fails_on_one_parts_own_faces_keeps_the_ladder(tmp_path, monkeypatch):
    """libredrive_pulley_housing (25 Oct): the fill named two tangent faces of the housing only - its own
    surface mesh, not the joint - so the ladder's next pass comes first, still fused."""
    from meshpipeline.engines import runtime

    modes = []

    def mesher(w, timeout):
        w = Path(w)
        modes.append(json.loads((w / "fea_plan.json").read_text())["assembly"]["mode"])
        (w / "fea_failure.json").write_text(json.dumps({
            "bad_surfaces": [24, 29], "bad_faces": ["Part_1_Face_21", "Part_1_Face_26"],
            "error": "Invalid boundary mesh (overlapping facets) on surface 24 surface 29"}))
        return {"rc": 1, "log_tail": "Error   : Invalid boundary mesh (overlapping facets) on surface 24 surface 29\n"}

    ws = _stage(fx.touching_blocks(), tmp_path / "own")
    monkeypatch.setattr(runtime, "get_engine", lambda _n: SimpleNamespace(run_cartesian_mesh=mesher))
    asyncio.run(FD.drive(ws, {"purpose": "structural"}, job_id=f"t-{ws.name}", publish=None,
                         run=_Run(), source_path=str(ws / "upload.step")))
    assert modes[:2] == ["bonded", "bonded"] and "tie" in modes


class _Said:
    def __init__(self):
        self.lines = []

    async def anarrate(self, kind, line, n=None, of=None, unit="", op_id=""):
        self.lines.append((kind, line))


def test_the_run_says_the_defect_checks_and_the_join_as_their_own_steps(tmp_path, monkeypatch):
    """PLAN-fea-35 / MESH-1 (17 Nov): a turbocharger sat on "Measuring your part" for forty minutes while a fuse
    nobody named ran - the join and the defect checks are each their own line."""
    class _Reached(Exception):
        pass

    async def stop(*_a, **_k):
        raise _Reached

    ws = _stage(fx.touching_blocks(), tmp_path / "said")
    from meshpipeline.cad import fea_measure_cache as MC

    monkeypatch.setattr(MC, "load", lambda _key: None)         # measured here, not read back from another test
    monkeypatch.setattr(FD.FA, "decide", stop)                 # the step right after the assembly is staged
    said = _Said()
    with pytest.raises(_Reached):
        asyncio.run(FD.drive(ws, {"purpose": "structural"}, job_id="t-said", publish=said, run=_Run(),
                             source_path=str(ws / "upload.step")))
    steps = [ln for ln in said.lines if ln[0] != "say"]
    assert steps == [("measure", "Measuring your part"), ("check", "Checking for defects"),
                     ("measure", "Joining the parts")]
    cited = [e for e in dr.cited_for("t-said") if e["rule"] == "PLAN-fea-35"]
    assert len(cited) == 1 and cited[0]["inputs"]["groups"][0]["parts"] == [1, 2]
    assert cited[0]["inputs"]["groups"][0]["outcome"] == "fused" and cited[0]["inputs"]["unfused"] == []


def test_a_pair_no_fuse_joined_is_tied_in_the_shared_mesh_of_the_rest(tmp_path, monkeypatch):
    """PLAN-fea-35: a fuse past its limit never fails the run - Part_2 and Part_3 share their nodes, and the pair
    no fuse joined (Part_1 with Part_2) is meshed apart in the same mesh and tied where it touches."""
    from meshpipeline.cad import bounded_steps as BS

    real = BS.run

    def one_pair_past_its_limit(module, payload, steps, budgets, **kw):
        got = real(module, payload, steps, budgets, **kw)
        for s, st in zip(got, steps, strict=True):
            if st.get("op") == "fuse" and {0, 1} <= set(st["parts"]):
                s.ok, s.why, s.value = False, BS.TIME, None
        return got

    monkeypatch.setattr(BS, "run", one_pair_past_its_limit)
    three = fx._compound(fx._box(0, 0, 0, 10, 10, 10), fx._box(10, 0, 0, 10, 10, 10), fx._box(20, 0, 0, 10, 10, 10))
    ws = _stage(three, tmp_path / "mixed")
    ok, marker, _o = _drive(ws, monkeypatch)
    assert ok, marker
    text = (ws / "mesh.inp").read_text()
    sets = _elsets(text)
    assert len(sets["Part_2"] & sets["Part_3"]) > 20           # shared nodes where the fuse joined them
    assert not sets["Part_1"] & sets["Part_2"]                 # apart where it did not ...
    assert text.count("*TIE, NAME=") == 1                      # ... and tied there
    q = json.loads((ws / "quality.json").read_text())
    asm = q["fea"]["assembly"]
    assert asm["mode"] == "bonded"
    assert any("could not be joined in the CAD" in n for n in asm["notes"])
