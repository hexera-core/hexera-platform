# Responsibility: THE ENGINEER READS EVERY FILE THE UPLOAD ACCEPTS, AND A FILE NEVER KILLS THE CHAT (17 Dec): for each file family a talk turn gets an answer, the CAD and closed-surface parts build, and the engineer's size of the part agrees with the geometry check's within 0.5 %; a part that cannot be read leaves Opus answering from the check's facts, never "I couldn't answer that just now".
# Boundaries: real gmsh scene and build children on parts made in the test (format_parts); the model is recorded; the check's box is the check's own measuring (cad/scout.scout_cad, cad/scout_mesh.scout_mesh) on the check's canonical file.
# Collaborates with: meshpipeline.engineer.part_input, meshpipeline.application.engineer_part, meshpipeline.application.engineer_chat._talk, meshpipeline.engineer.gmsh_facts.load.
from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("gmsh")

from tests.unit.engineer import format_parts as FP  # noqa: E402
from tests.unit.engineer.recorded import checker_passes  # noqa: E402

from meshpipeline.engineer import part_input as PI  # noqa: E402
from meshpipeline.engineer.ports import Recorded, reply  # noqa: E402
from meshpipeline.engineer.routes.gmsh_fea import GmshFea  # noqa: E402

ANSWER = "I have read the part. For stress I would use quadratic tetrahedra, finer round the hole."
SIZE = {"id": "C1", "op": "size", "where": ["all"], "size_mm": 5.0,
        "sources": {"size_mm": {"from": "derived", "how": "test"}}}
#: every family, the reading it should get, and whether it should build (closed CAD and closed surfaces do)
CAD_KEYS = ("step", "STP", "igs", "IGES", "brep", "step_no_ext", "iges_as_step")
MESH_KEYS = ("stl", "obj", "msh", "msh_volume")


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    root = tmp_path_factory.mktemp("formats")
    out = {**FP.cad_files(root / "cad"), **FP.mesh_files(root / "mesh")}
    for key, inches in (("3dm", False), ("3dm_inch", True)):
        got = FP.rhino_file(root / "rhino", inches=inches)
        if got is not None:
            out[key] = got
    return out


def _check_facts(path: Path, work: Path) -> dict:
    """The geometry check's own reading of the file: its canonical form, its unit, and its measured box (metres)."""
    from meshpipeline.application.geometry_check import _prepared_coordinates
    from meshpipeline.cad.ingest.canonical import canonicalise
    from meshpipeline.contracts.intake_formats import GeometryKind

    canonical = canonicalise(path, work, stem="geometry")
    if canonical.kind is GeometryKind.cad:
        from meshpipeline.cad.scout import read_cad, scout_cad
        prepared, _note = _prepared_coordinates(canonical.path, None, SimpleNamespace(owner_id="u1", source_id="s1"))
        facts = scout_cad(canonical.path, prepared=prepared, shape=read_cad(canonical.path)).as_dict()
        facts["scale_to_m"] = float(prepared.interpretation.scale_to_metres)
    else:
        from meshpipeline.cad.scout_mesh import scout_mesh
        facts = scout_mesh(canonical.path, scale_to_m=0.001).as_dict()
        facts["scale_to_m"] = 0.001
    return facts


def _talk(tmp_path, monkeypatch, upload, facts, *, purpose="fea", skin=None):
    """One real talk turn (engineer_chat._talk) on `upload`, the check's facts as stored, a recorded Opus."""
    from meshpipeline.application import engineer_chat as EC
    from meshpipeline.application import engineer_part as EP
    from meshpipeline.engineer import ports
    eng = Recorded([reply(("reply", {"message": ANSWER}))])
    monkeypatch.setattr(ports, "router_engineer", lambda job_id="", user_id="": eng)
    monkeypatch.setattr(ports, "router_checker", lambda job_id="", user_id="": checker_passes())
    monkeypatch.setattr(EP, "_upload", lambda sid, src: str(upload or ""))
    monkeypatch.setattr(EP, "_stored_check", lambda sid: {"facts": facts, **({"skin_key": "k"} if skin else {})})
    monkeypatch.setattr(EP, "_understanding", lambda sid: None)
    if skin is not None:
        monkeypatch.setattr(EP, "_check_skin", lambda stored, folder: skin(folder))
    here = tmp_path / "talk"
    here.mkdir(parents=True, exist_ok=True)
    out = asyncio.run(EC._talk(here, session_id="s1", owner_id="u1", text="how should I mesh this for stress?",
                               faces=[], source={"source_id": "s1"}, purpose=purpose))
    scene = json.loads((here / "scene" / "scene.json").read_text())
    return out, scene, eng, here


@pytest.mark.parametrize("key", [*CAD_KEYS, *MESH_KEYS, "3dm", "3dm_inch"])
def test_every_file_gets_a_talk_answer_a_build_and_the_checks_size(key, files, tmp_path, monkeypatch):
    if key not in files:
        pytest.skip("rhino3dm is not installed here")
    facts = _check_facts(files[key], tmp_path / "check")
    (reply_text, _plan, _note, _proceed), scene, eng, here = _talk(tmp_path, monkeypatch, files[key], facts)
    # a talk answer, from Opus, on the part
    assert reply_text == ANSWER and eng.requests
    loaded = scene["loaded"]
    want = PI.SURFACE if key in MESH_KEYS else PI.CAD
    assert loaded["read_as"] == want, loaded
    assert scene["faces"], "the engineer saw the part's faces"
    # one solid, as the run reads it: an IGES of faces only is sewn into the solid its faces close (MESH-1)
    assert len(scene["parts"]) == 1, scene["parts"]
    if "solid_from_faces" in loaded:
        assert "faces only" in json.dumps(eng.requests[0][0][1])
    # the sizes agree with the check's within 0.5 %
    assert loaded["check"]["agrees"], loaded["check"]
    assert loaded["check"]["worst_pct"] <= PI.AGREE_PCT
    if key != "3dm_inch":
        size = [scene["box_mm"][i + 3] - scene["box_mm"][i] for i in range(3)]
        true = (100.0, 40.0, 10.0)
        assert all(abs(a - b) <= 0.005 * 100.0 for a, b in zip(size, true, strict=True)), size
    else:
        size = [scene["box_mm"][i + 3] - scene["box_mm"][i] for i in range(3)]
        assert all(abs(a - b) <= 0.5 for a, b in zip(size, (100.0, 40.0, 10.0), strict=True)), size
    # a surface part says plainly what it cannot do; an exact CAD part says nothing extra
    header = json.dumps(eng.requests[0][0][1])
    if want == PI.SURFACE:
        assert "no exact CAD faces" in header
    else:
        assert "reading" not in header
    # the closed parts build (every family here is closed)
    route = _route_of(here, files[key], facts)
    res = route.build(here, "b1", [SIZE])
    assert res.ok, res.error
    assert res.elements > 0


def _route_of(here: Path, upload, facts):
    part = PI.from_upload(upload, here / "build_in", facts)
    route = GmshFea(part.path, part.unit_to_mm, threads=1)
    route.part = part.job()
    return route


def test_the_engineer_reads_the_unit_the_check_reads(files, tmp_path):
    """A part whose check was confirmed in another unit than the file says: the engineer's sizes follow the check."""
    facts = _check_facts(files["step"], tmp_path / "check")
    assert PI.cad_unit_to_mm(files["step"], facts) == pytest.approx(1.0)
    # the user said inches for a file that says mm: OpenCascade's mm reading x 25.4
    assert PI.cad_unit_to_mm(files["step"], {**facts, "scale_to_m": 0.0254}) == pytest.approx(25.4)
    assert PI.surface_unit_to_mm({"scale_to_m": 0.001}) == pytest.approx(1.0)
    assert PI.surface_unit_to_mm({"scale_to_m": 1.0}) == pytest.approx(1000.0)
    assert PI.surface_unit_to_mm(None) == 1.0


def test_a_size_that_differs_from_the_checks_is_said_in_the_facts():
    agree = PI.agreement([0, 0, 0, 100, 40, 10], [0, 0, 0, 100.2, 40, 10])
    assert agree["agrees"] and agree["worst_pct"] == pytest.approx(0.2)
    off = PI.agreement([0, 0, 0, 100, 40, 10], [0, 0, 0, 102, 40, 10])
    assert not off["agrees"] and "differs from the geometry check's" in off["says"]
    assert PI.agreement(None, [0, 0, 0, 1, 1, 1]) is None


def test_a_reader_that_throws_still_gets_opus_answering_from_the_checks_facts(files, tmp_path, monkeypatch):
    """FORCED FAILURE: gmsh cannot read the part at all (every load throws) and there is no skin either - the turn
    still runs, Opus answers, and the scene carries the check's numbers and the plain line."""
    facts = _check_facts(files["igs"], tmp_path / "check")
    monkeypatch.setattr(GmshFea, "scene", lambda self, run_dir: (_ for _ in ()).throw(
        RuntimeError("the part could not be read: Could not set OpenCASCADE target unit 'MM'")))
    monkeypatch.setattr(PI, "skin_of", lambda part, work: (_ for _ in ()).throw(RuntimeError("no surface")))
    (reply_text, _p, _n, _pr), scene, eng, _here = _talk(tmp_path, monkeypatch, files["igs"], facts)
    from meshpipeline.application.engineer_chat import NO_ANSWER
    assert reply_text == ANSWER and reply_text != NO_ANSWER
    loaded = scene["loaded"]
    assert loaded["read_as"] == PI.FACTS
    assert "sizes come from the geometry check's measurements" in loaded["reading"]
    assert loaded["check_facts"]["size_mm"] == pytest.approx([100.0, 40.0, 10.0], abs=0.05)
    header = json.dumps(eng.requests[0][0][1])
    assert "geometry check's measurements" in header and "check_measured" in header


def test_no_file_at_all_still_answers_from_the_check(tmp_path, monkeypatch):
    """The upload never reached the engineer (too big to copy, or the store failed): still an answer."""
    facts = {"bbox_min_m": [0, 0, 0], "bbox_max_m": [0.1, 0.04, 0.01], "scale_to_m": 0.001, "solids": 1}
    (reply_text, _p, _n, _pr), scene, _eng, _here = _talk(tmp_path, monkeypatch, "", facts)
    assert reply_text == ANSWER
    assert scene["loaded"]["read_as"] == PI.FACTS and "no upload file" in scene["loaded"]["why"]


def test_an_unreadable_cad_falls_to_its_own_surface_then_the_checks_skin(files, tmp_path, monkeypatch):
    """gmsh cannot read the exact faces: the CAD part's own triangle surface is read (said); and when that fails
    too, the check's stored skin."""
    facts = _check_facts(files["igs"], tmp_path / "check")
    # the scene child is its own process: the exact reading is made to fail by handing it a file that is not there
    monkeypatch.setattr(PI, "from_upload", lambda upload, work, f=None: PI.PartInput(
        str(tmp_path / "missing.igs"), PI.CAD, 1.0, "iges", PI.check_box_mm(f)))
    real_skin = PI.skin_of
    monkeypatch.setattr(PI, "skin_of", lambda part, work: real_skin(replace(part, path=str(files["igs"])), work))
    (reply_text, *_r), scene, eng, _here = _talk(tmp_path, monkeypatch, files["igs"], facts)
    assert reply_text == ANSWER
    assert scene["loaded"]["read_as"] == PI.SKIN and scene["faces"]
    assert scene["loaded"]["check"]["agrees"], scene["loaded"]["check"]
    assert "couldn't open the exact surfaces" in json.dumps(eng.requests[0][0][1])

    # ...and the CAD's own surface cannot be read either: the check's stored skin (metres)
    def skin(folder):
        import numpy as np

        from meshpipeline.cad.stl_io import read_stl_triangles, write_stl_binary
        out = Path(folder) / "check_skin.stl"
        write_stl_binary(out, np.asarray(read_stl_triangles(files["stl"]), dtype=float) * 0.001)
        return out
    monkeypatch.setattr(PI, "skin_of", lambda part, work: (_ for _ in ()).throw(RuntimeError("no surface")))
    (reply_text, *_r), scene, eng, _here = _talk(tmp_path / "again", monkeypatch, files["igs"], facts, skin=skin)
    assert reply_text == ANSWER
    assert scene["loaded"]["read_as"] == PI.CHECK_SKIN and scene["faces"]
    assert scene["loaded"]["check"]["agrees"], scene["loaded"]["check"]


def test_a_hex_core_talk_reads_an_iges_body(files, tmp_path, monkeypatch):
    """External CFD: the hex core talk reads the IGES body the same way."""
    facts = _check_facts(files["igs"], tmp_path / "check")
    (reply_text, *_r), scene, _eng, _here = _talk(tmp_path, monkeypatch, files["igs"], facts, purpose="cfd")
    assert reply_text == ANSWER and scene["loaded"]["read_as"] == PI.CAD and scene["loaded"]["check"]["agrees"]


def test_an_iges_of_faces_only_is_read_as_the_solid_its_faces_close(files):
    """MESH-1 in the engineer's reader and the hex core's import: gmsh's IGES writer writes trimmed faces only (no
    solid); the faces are sewn into the solid they bound, and faces that do not close stay as they are."""
    import gmsh

    from meshpipeline.engineer import gmsh_facts as GF
    gmsh.initialize(["-noenv"])
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        loaded = GF.load(gmsh, str(files["igs"]), 1.0)
        assert loaded["volumes"] == 1 and loaded["solid_from_faces"] == 1
        mass = gmsh.model.occ.getMass(3, gmsh.model.getEntities(3)[0][1])
        assert mass == pytest.approx(gmsh_volume_of(files["step"]), rel=1e-3)
        # one face alone does not close: read as it is, the model still holding it
        gmsh.model.remove()
        gmsh.model.add("open")
        gmsh.model.occ.addRectangle(0, 0, 0, 10, 10)
        gmsh.model.occ.synchronize()
        assert GF.close_faces(gmsh, lambda: gmsh.model.occ.addRectangle(0, 0, 0, 10, 10), "open") == 0
        assert len(gmsh.model.getEntities(2)) == 1 and not gmsh.model.getEntities(3)
    finally:
        gmsh.finalize()


def gmsh_volume_of(step) -> float:
    import gmsh
    gmsh.model.add("ref")
    gmsh.model.occ.importShapes(str(step))
    gmsh.model.occ.synchronize()
    v = sum(gmsh.model.occ.getMass(3, t) for _d, t in gmsh.model.getEntities(3))
    gmsh.model.remove()
    gmsh.model.setCurrent("part")
    return v


def test_a_part_read_from_triangles_meets_a_count_target(files, tmp_path):
    """The count target's tries mesh a triangle part again from a fresh reading: clearing its mesh wiped the
    triangles its faces stand on, and gmsh looped for ever on a solid read from a volume .msh."""
    facts = _check_facts(files["msh_volume"], tmp_path / "check")
    route = _route_of(tmp_path, files["msh_volume"], facts)
    route.scene(tmp_path)
    res = route.build(tmp_path, "b1", [SIZE, {"id": "C2", "op": "count_target", "elements": 20000}], stall_s=60)
    assert res.ok, res.error
    assert abs(res.elements / 20000 - 1.0) < 0.15, res.elements


def test_an_open_surface_is_read_with_no_volume_and_said(tmp_path):
    """A triangle surface that does not close: faces, no volume, said - never a crash."""
    import numpy as np

    from meshpipeline.cad.stl_io import write_stl_binary
    tris = np.array([[[0, 0, 0], [10, 0, 0], [0, 10, 0]], [[10, 0, 0], [10, 10, 0], [0, 10, 0]]], float)
    write_stl_binary(tmp_path / "open.stl", tris)
    route = GmshFea(str(tmp_path / "open.stl"), 1.0, threads=1)
    route.scene(tmp_path)
    scene = json.loads((tmp_path / "scene" / "scene.json").read_text())
    assert scene["loaded"]["surface"] and not scene["loaded"]["closed"] and scene["loaded"]["volumes"] == 0
    assert "does not close" in scene["loaded"]["volume_note"]
    assert scene["faces"] and scene["box_mm"] == pytest.approx([0, 0, 0, 10, 10, 0])


# ------------------------------------------------------------------------------------------- read at upload
@pytest.fixture
def upload_read(files, tmp_path, monkeypatch):
    """The check has finished on the IGES part: its facts stored, a store in memory, the worker's queue recorded."""
    from tests.object_store_double import InMemoryObjectStore

    import meshpipeline.settings.runtime as rtcfg
    from meshpipeline.application import engineer_part as EP
    from meshpipeline.contracts import geometry_check as CGK
    from meshpipeline.contracts import object_storage

    store = InMemoryObjectStore()
    object_storage.set_object_store(store)
    monkeypatch.setattr(rtcfg, "JOBS_DIR", str(tmp_path / "jobs"))
    facts = _check_facts(files["igs"], tmp_path / "check")
    monkeypatch.setattr(EP, "_sha", lambda source: "a" * 64 if source else "")
    monkeypatch.setattr(EP, "_upload", lambda sid, src: str(files["igs"]))
    monkeypatch.setattr(EP, "_stored_check", lambda sid: {"facts": facts})
    monkeypatch.setattr(EP, "_understanding", lambda sid: None)
    queued: list[dict] = []
    monkeypatch.setattr(CGK, "_engineer_preread_enqueuer", lambda **kw: queued.append(kw))
    yield SimpleNamespace(store=store, facts=facts, queued=queued, EP=EP)
    object_storage.set_object_store(None)


def test_the_part_read_when_the_check_finishes_answers_the_first_question(upload_read, tmp_path, monkeypatch):
    """The check queues the engineer's reading; the reading keeps the scene beside the record; the first question
    takes it and the part is not read again (a second reading would fail here)."""
    from meshpipeline.application import engineer_chat as EC
    from meshpipeline.engineer import ports

    EP = upload_read.EP
    assert EP.queue_preread("s1", "u1", {"source_id": "s1"})
    assert upload_read.queued and EP._marker(upload_read.store, "s1")["state"] == "queued"
    assert EP.preread(**upload_read.queued[0]) == {"state": "done"}
    assert EP._marker(upload_read.store, "s1")["state"] == "done"

    monkeypatch.setattr(PI, "_scene", lambda *a, **k: (_ for _ in ()).throw(AssertionError("read again")))
    eng = Recorded([reply(("reply", {"message": ANSWER}))])
    monkeypatch.setattr(ports, "router_engineer", lambda job_id="", user_id="": eng)
    monkeypatch.setattr(ports, "router_checker", lambda job_id="", user_id="": checker_passes())
    said: list[str] = []
    here = tmp_path / "talk"
    here.mkdir()
    reply_text, *_r = asyncio.run(EC._talk(here, session_id="s1", owner_id="u1", text="how should I mesh this?",
                                           faces=[], source={"source_id": "s1"}, on_tool=said.append))
    assert reply_text == ANSWER
    scene = json.loads((here / "scene" / "scene.json").read_text())
    assert scene["loaded"]["read_as"] == PI.CAD and scene["faces"] and len(scene["parts"]) == 1
    assert EP.LOOKING not in said, "nothing to wait for: the part was read already"


def test_a_question_asked_while_the_part_is_read_waits_saying_so(upload_read, tmp_path, monkeypatch):
    import threading

    EP = upload_read.EP
    monkeypatch.setattr(EP, "PREREAD_POLL_S", 0.05)
    EP._put_marker(upload_read.store, "s1", {"sha": "a" * 64, "state": "reading", "since": __import__("time").time()})
    worker = threading.Timer(0.3, lambda: EP.preread(session_id="s1", owner_id="u1", source={"source_id": "s1"}))
    worker.start()
    said: list[str] = []
    here = tmp_path / "talk"
    here.mkdir()
    try:
        assert EP.take_preread(here, "s1", {"source_id": "s1"}, said.append)
    finally:
        worker.join()
    assert said == [EP.LOOKING]
    assert json.loads((here / "scene" / "scene.json").read_text())["faces"]


def test_a_stale_or_other_uploads_reading_is_not_waited_on(upload_read, tmp_path):
    import time

    EP = upload_read.EP
    here = tmp_path / "talk"
    here.mkdir()
    # still "reading" long past the wait (its worker died): the turn reads the part itself, at once
    EP._put_marker(upload_read.store, "s1", {"sha": "a" * 64, "state": "reading",
                                             "since": time.time() - EP.PREREAD_WAIT_S - 5})
    t0 = time.time()
    assert not EP.take_preread(here, "s1", {"source_id": "s1"}, lambda w: None)
    assert time.time() - t0 < 1.0
    # another upload's reading
    EP._put_marker(upload_read.store, "s1", {"sha": "b" * 64, "state": "done", "since": time.time()})
    assert not EP.take_preread(here, "s1", {"source_id": "s1"})
    # nothing configured to run it: not queued, and marked off so no turn waits on it
    from meshpipeline.contracts import geometry_check as CGK
    CGK.set_engineer_preread_enqueuer(None)
    assert not EP.queue_preread("s1", "u1", {"source_id": "s1"})
    assert EP._marker(upload_read.store, "s1")["state"] == "off"


# ------------------------------------------------------------------------------------------- a file with no unit
def _box_stl(path: Path, size) -> Path:
    import numpy as np

    from meshpipeline.cad.stl_io import write_stl_binary
    x, y, z = size
    v = np.array([[0, 0, 0], [x, 0, 0], [x, y, 0], [0, y, 0], [0, 0, z], [x, 0, z], [x, y, z], [0, y, z]], float)
    quads = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    tris = [[v[a], v[b], v[c]] for q in quads for a, b, c in ((q[0], q[1], q[2]), (q[0], q[2], q[3]))]
    write_stl_binary(path, np.asarray(tris))
    return path


def test_a_file_with_no_unit_has_the_checks_guess_said_and_the_users_unit_applied(tmp_path, monkeypatch):
    """An STL drawn in inches (a 100 x 40 x 10 mm plate, written as 3.94 x 1.57 x 0.39): the check's unit guess and
    the other reading reach Opus with the line to say; once the user's unit is set (the check's scale, as
    application/unit_change sets it), every size is read x 25.4 and nothing is asked again."""
    from meshpipeline.contracts.unit_plausibility import infer_unit

    stl = _box_stl(tmp_path / "plate_inches.stl", (100 / 25.4, 40 / 25.4, 10 / 25.4))
    facts = {**_check_facts(stl, tmp_path / "check"), "unit_assumed": True}
    guess = infer_unit(100 / 25.4)
    assert guess is not None
    facts["unit_inference"] = guess.as_dict()
    (reply_text, *_r), scene, eng, _here = _talk(tmp_path / "mm", monkeypatch, stl, facts)
    assert reply_text == ANSWER
    unit = scene["loaded"]["unit"]
    # the check reads it in millimetres until told (3.94 mm long) and guesses another unit: both said, to be asked
    assert unit["guess"] == guess.unit.value and unit["in_effect"] == "mm"
    assert "say this in your first reply" in unit["say"] and "ask them to tell you the unit" in unit["say"]
    assert "say this in your first reply" in json.dumps(eng.requests[0][0][1])
    longest = max(scene["box_mm"][i + 3] - scene["box_mm"][i] for i in range(3))

    # the user says inches: the check's unit is set to inches, and the engineer reads the sizes x 25.4
    inch = {**facts, "scale_to_m": 0.0254}
    (reply_text, *_r), scene, eng, here = _talk(tmp_path / "in", monkeypatch, stl, inch)
    unit = scene["loaded"]["unit"]
    assert unit["in_effect"] == "in"
    size = [scene["box_mm"][i + 3] - scene["box_mm"][i] for i in range(3)]
    assert size == pytest.approx([100.0, 40.0, 10.0], abs=0.05)
    assert max(size) == pytest.approx(longest * 25.4, rel=1e-3)      # the first reading was the check's mm
    # ...and builds with it: elements of about 5 mm on a 100 mm plate, not on a 3.94 mm one
    route = _route_of(here, stl, inch)
    res = route.build(here, "b1", [SIZE])
    assert res.ok, res.error
    assert 200 < res.elements < 20000, res.elements

