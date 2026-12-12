# Responsibility: Verify the geometry check's CAD check is the CAD repair's own inspection (application/intake_cad_check):
#                 the same status the build's repair step records for the same file, said in the repair's own problem
#                 words with count and where, and read by the FEA stage's clean line in place of the old suspects.
from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

import pytest

from meshpipeline.application import fea_check as FC
from meshpipeline.application import intake_cad_check as ICC


def _box_faces():
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer

    box = BRepPrimAPI_MakeBox(10.0, 20.0, 30.0).Shape()
    faces, ex = [], TopExp_Explorer(box, TopAbs_FACE)
    while ex.More():
        faces.append(ex.Current())
        ex.Next()
    return box, faces


def _write_step(shape, path: Path) -> Path:
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    w = STEPControl_Writer()
    w.Transfer(shape, STEPControl_AsIs)
    w.Write(str(path))
    return path


def _closed_box(tmp: Path) -> Path:
    return _write_step(_box_faces()[0], tmp / "box.step")


def _open_box(tmp: Path) -> Path:
    """A box with its lid missing: five faces sewn into one open shell."""
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Shell

    _, faces = _box_faces()
    b, shell = BRep_Builder(), TopoDS_Shell()
    b.MakeShell(shell)
    for f in faces[:5]:
        b.Add(shell, f)
    return _write_step(shell, tmp / "open_box.step")


def _task(path: Path) -> dict:
    from meshpipeline.contracts.geometry_source import GeometrySourceRef

    data = path.read_bytes()
    ref = GeometrySourceRef(source_id="src-1", owner_id="owner-1", object_key="k", sha256=hashlib.sha256(data).hexdigest(),
                            size_bytes=len(data), original_filename=path.name, suffix_hint=path.suffix)
    return ICC.task_for(ref, path, None)


def _repair_step_status(path: Path, monkeypatch) -> str:
    """What the build's repair step records for the same file (pipeline/repair_inspect.node_repair_inspect); its
    run-box line is not under test here."""
    from meshpipeline.pipeline import repair_words
    from meshpipeline.pipeline.repair_inspect import node_repair_inspect

    async def _quiet(*_a, **_k):
        return None

    monkeypatch.setattr(repair_words, "aopen", _quiet)
    mg = ICC._materialized(_task(path))
    state = {"job_id": "t-intake-cad-check", "engine": "",
             "geometry": {"ref": mg.ref.to_payload(), "interpretation": mg.interpretation.to_payload(),
                          "local_path": str(path)}}
    return str(asyncio.run(node_repair_inspect(state)).get("repair_status"))


@pytest.mark.parametrize("make, status", [(_closed_box, "clean"), (_open_box, "repairable")])
def test_intake_says_what_the_repair_step_says(tmp_path, monkeypatch, make, status):
    pytest.importorskip("OCP")
    path = make(tmp_path)
    said = ICC.run(_task(path))
    assert said["status"] == status
    assert _repair_step_status(path, monkeypatch) == said["status"]


def test_the_child_beside_the_scout_gives_the_same_answer(tmp_path):
    pytest.importorskip("OCP")
    task = _task(_open_box(tmp_path))
    beside = ICC.collect(ICC.start(task, tmp_path / "work"), task)
    here = ICC.run(task)
    assert {k: v for k, v in beside.items() if k != "seconds"} == {k: v for k, v in here.items() if k != "seconds"}


def test_problems_in_the_repairs_words_with_count_and_where():
    said = ICC.view({"status": "repairable", "defects": [
        {"code": "open_shell", "severity": "error", "count": 3, "entities": ["shell:1", "shell:2", "shell:4"]},
        {"code": "invalid_brep", "severity": "error", "count": 1, "entities": ["face:7"]},
        {"code": "small_edge", "severity": "warning", "count": 9, "entities": []}]})
    assert said["clean"] is False and said["count"] == 4
    assert said["line"] == "4 problems: hole or open surface (3), damaged geometry"
    assert [p["where"] for p in said["problems"]] == ["shells 1, 2 and 4", "face 7"]
    assert ICC.problem_lines({ICC.FACT_KEY: said}) == ["3 x hole or open surface at shells 1, 2 and 4.",
                                                       "Damaged geometry at face 7."]


def test_only_small_details_is_nothing_to_fix_in_the_repair_steps_words():
    said = ICC.view({"status": "clean", "defects": [
        {"code": "small_face", "severity": "warning", "count": 4, "entities": []}]})
    assert said["clean"] is True and said["count"] == 0
    assert said["line"] == "nothing to fix; 4 sliver faces, meshed as they are"
    assert said["summary"] == ICC.CLEAN_SUMMARY


@pytest.mark.parametrize("answer", [None, {"status": "inconclusive", "defects": []}, {"error": "boom"}])
def test_a_check_that_could_not_say_is_not_checked(answer):
    said = ICC.view(answer)
    assert said["clean"] is None and said["line"] == "not checked"
    assert FC.clean_words({ICC.FACT_KEY: said})[0] is None


def test_unrepairable_says_the_repair_cannot_fix_it():
    said = ICC.view({"status": "unrepairable", "defects": [
        {"code": "invalid_brep", "severity": "fatal", "count": 1, "entities": []}]})
    assert said["clean"] is False and "cannot fix this file automatically" in said["summary"]


def test_fea_clean_line_reads_the_repairs_verdict_not_the_old_suspects():
    from meshpipeline.cad.fea_measure import FACT_KEY

    said = ICC.view({"status": "repairable", "defects": [
        {"code": "self_intersection", "severity": "error", "count": 2, "entities": ["face:3", "face:9"]}]})
    facts = {ICC.FACT_KEY: said, "validity": {"clean": True, "summary": "The geometry is clean."},
             # an old self-overlap suspect no longer decides the line
             FACT_KEY: {"suspects": [{"kind": "self_overlap", "body": 1, "faces": ["Face_1"]}]}}
    clean, _ = FC.clean_words(facts)
    assert clean is False
    assert FC.clean_line(facts, clean, "", ["x"]) == "2 problems - we'll still try"
    clean_facts = {ICC.FACT_KEY: ICC.view({"status": "clean", "defects": []}),
                   FACT_KEY: {"suspects": [{"kind": "self_overlap", "body": 1, "faces": ["Face_1"]}]}}
    assert FC.clean_line(clean_facts, True, "", []) == "Clean"
