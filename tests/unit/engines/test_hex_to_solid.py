# Responsibility: Pin NOTE-spec21 (11 Dec): a part asked as hex that cannot be made of bricks is meshed by the standard
# solid route with the user's whole plan (the size typed for the whole part is the size built and judged), told in one
# plain sentence with no mesher error text; the model route itself builds at the whole-part size the notes set.
# Boundaries: generated shapes only (tests/fea_fixtures); the driver test runs the real route end to end with the AI
# reader stubbed (tests/unit/engines/test_fea_requirements._drive).
from __future__ import annotations

import json

import numpy as np
import pytest

from meshpipeline.engines import model_route as MRT

HEX = {"bodies": {"Part_1": {"treatment": "solid_hex"}}}
#: words of a mesher's own error: never the user's
RAW = ("Exception", "periodic", "surface 1", "Traceback", "ValueError", "RuntimeError")


def _plate():
    from tests import fea_fixtures as fx

    s = fx._box(0, 0, 0, 120, 80, 12)
    for x, y in ((25, 20), (95, 20), (25, 60), (95, 60)):
        s = fx._cut(s, fx._cyl(x, y, 0, 5.0, 12.0))
    return s


def _counts(m) -> dict:
    out: dict = {}
    for bl in m.blocks:
        out[bl.kind] = out.get(bl.kind, 0) + len(bl.conn)
    return out


def test_a_shape_no_brick_can_be_made_of_is_handed_over_before_any_tetrahedron(tmp_path):
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from tests import fea_fixtures as fx

    from meshpipeline.engines import model_build as MB

    m, rec = MB.build(None, tmp_path / "a", names=["Part_1"], spec_raw=HEX, solids=[fx.bent_tube_with_flanges()],
                      whole_size_mm=2.0, hand_over=True)
    assert rec["handed"] is True and _counts(m) == {}          # nothing meshed here: the solid route's to make
    lines = MRT.to_solid(rec)
    # NOTE-spec25: one sentence, and a part the file does not name is "Your part" - never the id
    assert lines == [f"Your part could not be meshed with hexahedra, so it is meshed with tetrahedra instead: "
                     f"{MRT.NO_SWEEP}."]
    assert not any(w in lines[0] for w in RAW)
    assert rec["bodies"]["Part_1"]["fallback"]                 # the mesher's own words: kept for us


def test_a_model_that_stays_builds_at_the_size_the_notes_set_and_says_why_in_plain_words(tmp_path):
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from tests import fea_fixtures as fx

    from meshpipeline.engines import model_build as MB

    # (hand_over off: a model with bolts, supports or loads stays on the model route)
    m, rec = MB.build(None, tmp_path / "a", names=["Part_1"], spec_raw=HEX, solids=[fx.bent_tube_with_flanges()],
                      whole_size_mm=4.0, hand_over=False)
    b = rec["bodies"]["Part_1"]
    assert not rec.get("handed") and set(_counts(m)) == {"CTETRA"}
    assert (b["size_mm"], b["size_from"]) == (4.0, "your notes")
    coarse = _counts(MB.build(None, tmp_path / "b", names=["Part_1"], spec_raw=HEX,
                              solids=[fx.bent_tube_with_flanges()], whole_size_mm=8.0, hand_over=False)[0])
    assert coarse["CTETRA"] < 0.6 * _counts(m)["CTETRA"]       # the typed size is the size built
    _result, told = MRT.outcome(HEX, rec)
    assert len(told) == 1 and "could not be meshed with hexahedra" in told[0]
    assert not any(w in told[0] for w in RAW)


def test_the_bricks_are_built_at_the_whole_size_the_notes_set(tmp_path):
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from meshpipeline.engines import model_build as MB

    m, rec = MB.build(None, tmp_path / "a", names=["Part_1"], spec_raw=HEX, solids=[_plate()], whole_size_mm=3.0,
                      hand_over=True)
    b = rec["bodies"]["Part_1"]
    assert not rec.get("handed") and b["mesh"] == "swept hexahedra"
    assert (b["size_mm"], b["size_from"]) == (3.0, "your notes")
    x = np.asarray(m.xyz, dtype=float)
    hexa = np.vstack([bl.conn for bl in m.blocks if bl.kind == "CHEXA"])
    edge = np.linalg.norm(x[hexa[:, 1] - 1] - x[hexa[:, 0] - 1], axis=1)       # (node ids count from 1)
    assert 2.6 <= float(np.median(edge)) <= 3.4
    # the model's own size on a body stands before the notes' whole-part size
    own = {"bodies": {"Part_1": {"treatment": "solid_hex", "size_mm": 5.0}}}
    _m, rec = MB.build(None, tmp_path / "b", names=["Part_1"], spec_raw=own, solids=[_plate()], whole_size_mm=3.0)
    assert (rec["bodies"]["Part_1"]["size_mm"], rec["bodies"]["Part_1"]["size_from"]) == (5.0, "your model")
    # and with nothing said: ours, said ours
    _m, rec = MB.build(None, tmp_path / "c", names=["Part_1"], spec_raw=HEX, solids=[_plate()])
    assert rec["bodies"]["Part_1"]["size_from"] == "our default"


def test_the_route_choice_follows_the_hand_over():
    from meshpipeline.engines import fea_driver as FD

    assert FD.mesh_as_of({"model_spec": HEX}) == "shell"       # (the model is built in the shell run's process)
    assert FD.mesh_as_of({"model_spec": HEX, MRT.TO_SOLID_KEY: True}) == "solid"
    assert FD.mesh_as_of({"model_spec": HEX, MRT.TO_SOLID_KEY: True, "fea_mesh_as": "shell"}) == "shell"


def test_a_hex_ask_no_brick_could_be_made_of_is_a_solid_run_with_the_typed_size(tmp_path, monkeypatch):
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from tests import fea_fixtures as fx
    from tests.unit.engines.test_fea_driver import _stage
    from tests.unit.engines.test_fea_requirements import _drive, _ToolRouter

    from meshpipeline.contracts.model_inference import ModelRoundResult, ToolCallRequest
    from meshpipeline.contracts.user_notes import read_remarks
    from meshpipeline.engines import mesh_requirements as MR
    from meshpipeline.engines.fea_results import results

    notes = "Global mesh size = 5 mm"
    answer = {"stated_unit": "none", "element_kind": [], "other": [], "limits": [],
              "sizes": [{"what": "global", "value": 5, "unit": "mm", "quote": notes}]}
    router = _ToolRouter(ModelRoundResult(tool_calls=(ToolCallRequest(
        id="call_abcdef123", name=MR.TOOL, arguments=json.dumps(answer)),)))
    ws = _stage(fx.bent_tube_with_flanges(), tmp_path / "tube")
    state = {"purpose": "structural", "user_notes": [{"text": notes, "source": "console"}], "user_id": "u1",
             "model_spec": HEX}
    ok, marker, cited, said = _drive(ws, monkeypatch, state, router)
    assert ok, marker
    q = json.loads((ws / "quality.json").read_text())
    # a solid run: tetrahedra, no shell words
    assert not (q.get("fea") or {}).get("shell")
    # the size the user typed is planned, and judged on the delivered mesh
    plan = json.loads((ws / "fea_plan.json").read_text())
    assert any("5 mm" in w for w in plan["words"])
    rows = {r["field"]: r for r in q["requirements"]["rows"]}
    g = rows["global"]
    assert (g["met"] is True and 4.5 <= g["measured"] <= 5.5) or (g["met"] is None and g["finer_than_asked"])
    # one plain sentence on why bricks were not made, where the result's words are read from
    every = " ".join([*(str(r) for r in read_remarks(ws)), *(line for _k, line, _o in said),
                      *(str(w) for w in plan["words"]), json.dumps(results(ws))])
    assert "could not be meshed with hexahedra" in every
    # NOTE-spec25: said once, as the result's first line - with no "No shell mesh was made" round it (nobody asked
    # for a shell) and not again among the notes' lines
    lead = results(ws)["lead"]
    assert lead == f"Your part could not be meshed with hexahedra, so it is meshed with tetrahedra instead: {MRT.NO_SWEEP}."
    assert not [r for r in read_remarks(ws) if MRT.NO_SWEEP in str(r)]
    assert "No shell mesh" not in every and "Part_1" not in lead
    # the hex ask has its own row: met differently, never "not done - say shell"
    hexrow = rows["promise:treatment"]
    assert hexrow["met"] is None and "meshed with tetrahedra" in hexrow["delivered"]
    # the same mesh the words alone would have made (38,739 against 38,741 at 2 mm, 11 Dec)
    assert q["fea"]["typical_size_mm"] == pytest.approx(g["measured"], rel=1e-3)
    assert not any(w in every for w in RAW), [w for w in RAW if w in every]
    assert "shell elements" not in every
    assert any(c.get("rule") == MRT.RULE_TO_SOLID for c in cited)


def test_a_size_set_in_one_place_on_a_brick_body_is_told_not_applied(tmp_path):
    from meshpipeline.engines import shell_places as SP

    assert MRT.local_sizes(tmp_path, HEX) == ""
    spec = {**HEX, "faces": {"Face_3": {"size_mm": 1.0}, "Face_9": {"size_mm": 1.0}}}
    assert MRT.local_sizes(tmp_path, spec) == "on 2 picked faces"
    SP.write(tmp_path, {"places": [{"id": "p1", "name": "the bolt holes", "min_mm": 1.0, "max_mm": 1.0}]})
    where = MRT.local_sizes(tmp_path, spec)
    assert where == "on 2 picked faces and at the bolt holes"
    line = MRT.BRICK_LOCAL.format(where=where)
    assert line.startswith("The size you set on 2 picked faces and at the bolt holes is not applied: ")
    assert "Face_3" not in line


# ---------------------------------------------------------------------------------------------------------------------
# NOTE-spec25: the real path (dev, 11 Dec, job f7e474b9, exercise_jion.igs, "FEA, static stress, hex mesh, 2 mm on the
# whole part"). The mesh was right; the words were not: the result opened "No shell mesh was made: Part_1: ...", and
# ended "Of the 1 thing you asked for: 1 met. 1 other thing your notes say about the mesh could not be applied: "hex
# mesh"". The lab run meshed in the driver's own folder, with a reading that listed no "hex mesh"; on dev the mesh is
# made on another machine from the payload alone, and the notes' reader does list it.
# ---------------------------------------------------------------------------------------------------------------------

def _drive_on_a_mesh_machine(ws, monkeypatch, state, router):
    """tests/unit/engines/test_fea_requirements._drive with BOTH runs made as dev makes them - on another machine:
    the folder there holds only what the exchange uploads (the declared payload, else every file: adapters/
    mesh_execution/cloud_run_client._tar_dir), the shell / model process is started from its job file as the mesh
    machine starts it (engines/shell_machine.run_job), and the whole folder comes home (gcs_exchange.upload_result)."""
    import asyncio
    import shutil
    from pathlib import Path
    from types import SimpleNamespace

    from tests.unit.engines import test_fea_requirements as TR

    from meshpipeline.contracts import decision_cache
    from meshpipeline.contracts.mesh_execution import submission_payload_files
    from meshpipeline.engines import fea_driver as FD
    from meshpipeline.engines import runtime
    from meshpipeline.engines import shell_machine as SMACH
    from meshpipeline.engines.gmsh import fea_adapter

    trips: list[str] = []

    def far_mesh(w, timeout):
        w = Path(w)
        far = w.parent / f"{w.name}_machine_{len(trips)}"
        shutil.rmtree(far, ignore_errors=True)
        far.mkdir()
        declared = submission_payload_files(w)
        if declared is None:
            for child in w.iterdir():
                (shutil.copytree if child.is_dir() else shutil.copy2)(child, far / child.name)
        else:
            for p in declared:
                (far / p.relative_to(w)).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, far / p.relative_to(w))
        if SMACH.is_job(far):
            trips.append("shell")
            out = SMACH.run_job(far, timeout=int(timeout))
        else:
            trips.append("solid")
            out = {"rc": fea_adapter.mesh(far)}
        for child in far.iterdir():
            if child.is_dir():
                shutil.copytree(child, w / child.name, dirs_exist_ok=True)
            else:
                shutil.copy2(child, w / child.name)
        return out

    monkeypatch.setattr(decision_cache, "recorded_answer", lambda *a, **k: None)
    monkeypatch.setattr(TR.llm, "_router", router)
    monkeypatch.setattr(runtime, "get_engine", lambda _n: SimpleNamespace(run_cartesian_mesh=far_mesh))
    monkeypatch.setattr(SMACH, "_mesh_machine_ready", lambda: True)
    monkeypatch.setattr(FD, "_cite", lambda job_id, entries: None)
    publish = TR._Publish()
    ok, marker, _o = asyncio.run(FD.drive(ws, state, job_id=f"t-{ws.name}", publish=publish, run=TR._DriveRun()))
    return ok, marker, publish.said, trips


def test_hex_typed_in_the_notes_and_handed_to_tetrahedra_is_told_right_on_the_real_path(tmp_path, monkeypatch):
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from tests import fea_fixtures as fx
    from tests.unit.engines.test_fea_driver import _stage
    from tests.unit.engines.test_fea_requirements import _ToolRouter

    from meshpipeline.application.pipeline_run import _asked_not_made
    from meshpipeline.contracts.model_inference import ModelRoundResult, ToolCallRequest
    from meshpipeline.contracts.user_notes import read_remarks
    from meshpipeline.engines import fea_driver as FD
    from meshpipeline.engines import mesh_requirements as MR
    from meshpipeline.engines import promises as PK
    from meshpipeline.engines.fea_results import results

    notes = "FEA, static stress, hex mesh, 5 mm on the whole part"
    # the notes' reader as it answers on dev: the size placed, "hex mesh" listed as words about the mesh it holds no
    # setting for
    answer = {"stated_unit": "none", "element_kind": [], "limits": [],
              "other": [{"quote": "hex mesh", "kind": "mesh"}],
              "sizes": [{"what": "global", "value": 5, "unit": "mm", "quote": "5 mm on the whole part"}]}
    router = _ToolRouter(ModelRoundResult(tool_calls=(ToolCallRequest(
        id="call_abcdef123", name=MR.TOOL, arguments=json.dumps(answer)),)))
    ws = _stage(fx.bent_tube_with_flanges(), tmp_path / "tube")
    state = {"purpose": "structural", "user_notes": [{"text": notes, "source": "console"}], "user_id": "u1",
             "model_spec": HEX}
    ok, marker, said, trips = _drive_on_a_mesh_machine(ws, monkeypatch, state, router)
    assert ok, marker
    assert trips == ["shell", "solid"]                            # the brick try, then the hand-over: both far away
    q = json.loads((ws / "quality.json").read_text())
    rows = {r["field"]: r for r in q["requirements"]["rows"]}
    # the hex ask has its own row, met differently - on the machine that only had the payload
    hexrow = rows["promise:treatment"]
    assert MR.bucket(hexrow) == MR.DIFFERENTLY
    # NOTE-spec26: the files of the user's bundle hold no word of the mesher's own; ours are kept apart
    from meshpipeline.engines.body_treatment import OUTCOME_FILE
    from meshpipeline.engines.shell_run import RECORD

    assert "detail" not in json.loads((ws / RECORD).read_text())
    for name in (RECORD, OUTCOME_FILE):
        assert not any(w in (ws / name).read_text() for w in RAW), name
    assert MRT.raw_detail(ws)["handed"] is True
    assert MR.line(hexrow) == ("Solid hex on the part: it could not be meshed with hexahedra, so it is meshed with "
                               "tetrahedra, with the sizes you set.")
    assert MR.bucket(rows["global"]) in (MR.MET, MR.DIFFERENTLY)
    remarks = [str(r) for r in read_remarks(ws)]
    every = " ".join([*remarks, *(line for _k, line, _o in said), json.dumps(results(ws))])
    tally = next(r for r in remarks if "things you asked for" in r)
    assert tally.startswith("Of the 2 things you asked for:") and "met differently" in tally
    # "hex mesh" is the model's ask, told by that row: never "could not be applied"
    assert "could not be applied" not in every and "no mesh setting of ours matches" not in every
    # the first line of the result: the one sentence, no shell words, no id
    lead = f"Your part could not be meshed with hexahedra, so it is meshed with tetrahedra instead: {MRT.NO_SWEEP}."
    assert results(ws)["lead"] == lead
    assert _asked_not_made({"openfoam_workspace": str(ws)}, delivered=True) == [lead]
    assert "No shell mesh" not in every and "Part_1" not in every and every.count(MRT.NO_SWEEP) == 1
    assert not any(w in every for w in RAW), [w for w in RAW if w in every]
    assert PK.FILE in FD.PAYLOAD                                  # the promises ride to the mesh machine


def test_what_to_mesh_a_part_as_is_the_models_ask_never_not_applied():
    from meshpipeline.engines import notes_acted as NA

    def left(quotes, spec, notes="hex mesh, 2 mm"):
        sec = {"status": "used", "not_applied": list(quotes), "requirements": {"rows": []}}
        return NA.apply(sec, notes, NA.facts_of({"purpose": "structural", "model_spec": spec}))["not_applied"]

    assert left(["hex mesh"], HEX) == []
    assert left(["all hexahedral elements", "8-node bricks", "swept hex mesh"], HEX) == []
    # words that ask something else too stay the notes' reader's
    assert left(["hex mesh with pink elements"], HEX) == ["hex mesh with pink elements"]
    # ...unless the model's own reader set the treatment from those very words
    said = {**HEX, "brief": [{"quote": "make it hex where you can", "status": "applied",
                              "set": [{"path": "bodies.Part_1.treatment", "value": "solid_hex"}]}]}
    assert left(["make it hex where you can"], said) == []
    # no hex in the model: the words are still told as they were
    assert left(["hex mesh"], None) == ["hex mesh"]
    assert left(["hex mesh"], {"bodies": {"Part_1": {"treatment": "solid"}}}) == ["hex mesh"]


def test_a_part_is_named_by_its_own_name_or_not_by_an_id():
    assert MRT.said_name({"Part_1": "Part_1"}, "Part_1", 1) == "Your part"
    assert MRT.said_name({}, "Part_1", 1) == "Your part"
    assert MRT.said_name({"Part_2": "Part_2"}, "Part_2", 3) == "Part 2"
    assert MRT.said_name({"Part_2": "Bracket"}, "Part_2", 3) == "Bracket"


def test_a_shell_asked_and_not_made_still_says_so_and_a_handed_hex_model_does_not(tmp_path):
    from meshpipeline.engines import shell_run as SR

    a = tmp_path / "a"
    a.mkdir()
    (a / SR.RECORD).write_text(json.dumps({"made": False, "why": "its walls are too thick"}))
    assert SR.asked_not_made(a) == "No shell mesh was made: its walls are too thick. A solid mesh is delivered instead."
    b = tmp_path / "b"
    b.mkdir()
    (b / SR.RECORD).write_text(json.dumps({"made": False, "why": "Your part could not be meshed with hexahedra.",
                                           MRT.TO_SOLID_KEY: True}))
    assert SR.asked_not_made(b) == "Your part could not be meshed with hexahedra."


def test_a_brick_run_made_on_the_mesh_machine_brings_home_everything_the_result_reads(tmp_path, monkeypatch):
    """NOTE-spec25, the way back: the model route runs in the shell run's process ON THE MESH MACHINE (engines/
    shell_machine). What the result reads after it - the record with each body's bricks, the size measured on them and
    their shape, the decks, the mesh - is written there and must be home; and what it reads there (the typed size) must
    have gone out."""
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from tests.fea_fixtures import _box, _cut, _cyl, _fuse
    from tests.unit.engines.test_fea_driver import _stage
    from tests.unit.engines.test_fea_requirements import _ToolRouter

    from meshpipeline.contracts.model_inference import ModelRoundResult, ToolCallRequest
    from meshpipeline.contracts.user_notes import read_remarks
    from meshpipeline.engines import mesh_requirements as MR
    from meshpipeline.engines import promises as PK
    from meshpipeline.engines import shell_run as SR

    shape = _fuse(_box(0, 0, 0, 80, 50, 10), _box(0, 0, 10, 10, 50, 50))       # an L-bracket drilled in both legs
    for y in (15, 35):
        shape = _cut(shape, _cyl(50, y, 0, 4.0, 10.0))
        shape = _cut(shape, _cyl(0, y, 40, 4.0, 10.0, axis=(1, 0, 0)))
    notes = "FEA, static stress, hex mesh, 2 mm on the whole part"
    answer = {"stated_unit": "none", "element_kind": [], "limits": [],
              "other": [{"quote": "hex mesh", "kind": "mesh"}],
              "sizes": [{"what": "global", "value": 2, "unit": "mm", "quote": "2 mm on the whole part"}]}
    router = _ToolRouter(ModelRoundResult(tool_calls=(ToolCallRequest(
        id="call_abcdef123", name=MR.TOOL, arguments=json.dumps(answer)),)))
    ws = _stage(shape, tmp_path / "bracket")
    state = {"purpose": "structural", "user_notes": [{"text": notes, "source": "console"}], "user_id": "u1",
             "model_spec": HEX}
    ok, marker, said, trips = _drive_on_a_mesh_machine(ws, monkeypatch, state, router)
    assert ok, marker
    assert trips == ["shell"]                                     # one trip: the bricks, no solid pass after it
    rec = SR.read(ws)
    made = rec["bodies_made"]["Part_1"]
    assert rec["made"] and made["mesh"] == "swept hexahedra" and made["hexa"] == 7775
    # the typed size went out (built at 2 mm, from the notes) and the size measured on the bricks came home
    assert (made["size_mm"], made["size_from"]) == (2.0, "your notes")
    assert MR.global_met(2.0, made["built_mm"]["across"])
    assert rec["solid_quality"]["past_any"] == 0 and rec["solid_quality"]["invalid"] == 0
    for name in ("shell.bdf", "shell.inp", "shell_abaqus.inp", SR.MSH):
        assert (ws / name).is_file() and (ws / name).stat().st_size > 0, name
    q = json.loads((ws / "quality.json").read_text())
    rows = {r["field"]: r for r in q["requirements"]["rows"]}
    assert rows["treatment"]["met"] is True and rows["global"]["met"] is True
    assert rows["global"]["delivered"].startswith("hexahedra are about 2")
    kept = {r["kind"]: r["outcome"] for r in PK.read(ws)["results"]}
    assert kept == {"treatment": PK.MET, "size": PK.MET}
    every = " ".join([*(str(r) for r in read_remarks(ws)), *(line for _k, line, _o in said)])
    assert "Of the 2 things you asked for: 2 met" in every
    assert "could not be applied" not in every and "No shell mesh" not in every


def test_the_meshers_own_error_text_never_reaches_a_file_the_user_downloads(tmp_path, monkeypatch):
    """NOTE-spec26 (dev job f7e474b9): shell_run.json in the user's bundle held "Exception: No corresponding point 788
    for periodic connection of surface 553 to 555". What the record, the rows and the lines say of a body is the plain
    half of the sentence; the mesher's words are kept whole in the worker's own file."""
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from meshpipeline.engines import model_build as MB

    said = "No corresponding point 788 for periodic connection of surface 553 to 555"
    for text, want in (
            (f"the bricks-and-tetrahedra mesh could not be made (Exception: {said})",
             "the bricks-and-tetrahedra mesh could not be made"),
            (f"solid_hex failed (RuntimeError: {said}): tetrahedra", MRT.NOT_THAT_WAY),
            (f"the mid-surface was not built; ValueError: {said}", "the mid-surface was not built"),
            ("two steps of the section stand nearer than half an element",
             "two steps of the section stand nearer than half an element"),
            ("", "")):
        assert MRT.plain(text) == want

    def broken(*_a, **_k):
        raise RuntimeError(said)

    monkeypatch.setattr(MB, "_mesh_body", broken)
    for hand_over in (True, False):                               # handed to the solid route / kept and meshed here
        ws = tmp_path / f"ws_{hand_over}"
        ws.mkdir()
        _m, rec = MB.build(None, ws / "build", names=["Part_1"], spec_raw=HEX, solids=[_plate()], whole_size_mm=6.0,
                           hand_over=hand_over)
        assert bool(rec.get("handed")) is hand_over
        assert said in rec["bodies"]["Part_1"]["fallback"]        # as the builder wrote it
        raw = MRT.keep_raw(ws, rec, handed=hand_over)
        assert said in raw["Part_1"]["fallback"]
        assert said in MRT.raw_detail(ws)["bodies"]["Part_1"]["fallback"]         # whole, in our own file
        result, told = MRT.outcome(HEX, rec)
        for words in (json.dumps(rec["bodies"]), json.dumps(result), " ".join(told), " ".join(MRT.to_solid(rec))):
            assert not any(w in words for w in RAW), words
        assert result["bodies"]["Part_1"]["why"] == f"meshed with tetrahedra: {MRT.NOT_THAT_WAY}"
    assert MRT.raw_detail(tmp_path / "nowhere") == {}
