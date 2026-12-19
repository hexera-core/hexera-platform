# Responsibility: Verify what a study worker needs to rework a build (spec 6.8, package 05's region trials and joining
#   build): a brief with rework_of = n gives the worker build #n as its own (record entry, files, the commands that
#   made it), every "#n" becomes that build's id, and the engineer's rework_region takes it; a base that cannot be had
#   is the worker's reason, never the round's end. Also: what the worker writes to the ledger is only the ledger's own
#   fields, and the study store's tables are the 0029 revision's columns, types and nullability.
from __future__ import annotations

import json
import types
from pathlib import Path
from typing import Any

import pytest

from meshpipeline.application import study_workers as W

REPO = Path(__file__).resolve().parents[3]


def _base_folder(root: Path, bid: str = "b3") -> Path:
    """An engineer folder written on another machine: the part's record with build b3 and its files."""
    folder = root / "elsewhere" / "engineer"
    (folder / "builds" / bid).mkdir(parents=True)
    (folder / "builds" / bid / "mesh.msh").write_text("$MeshFormat\n")
    far = "/var/jobs/j1/generation_1/attempt_1/engineer"
    controls = [{"id": "C1", "op": "size", "where": ["all"], "size_mm": 4},
                {"id": "C2", "op": "growth", "rate": 1.2},
                {"id": "C3", "op": "rework", "base": "b1", "tool": "remesh_size", "where": {"box": [0, 0, 0, 1, 1, 1]}}]
    (folder / "builds" / bid / "job.json").write_text(json.dumps({
        "controls": controls, "scene": f"{far}/scene/scene.json", "out": f"{far}/builds/{bid}"}))
    (folder / "session.json").write_text(json.dumps({
        "purpose": "fea", "engine": "gmsh", "delivered": bid, "next_build": 4,
        "builds": {bid: {"ok": True, "engine": "gmsh", "controls": controls, "elements": 41000,
                         "mesh_path": f"{far}/builds/{bid}/mesh.msh"}}}))
    return folder


TRIAL = {"commands": [{"op": "rework", "base": "#14", "tool": "remesh_size",
                       "where": {"box": [0, 0, 0, 5, 5, 5]}, "args": {"size_mm": 2}}],
         "mode": "fix", "parent": 14, "rework_of": 14, "report": [], "note": "the flap root"}


def test_a_rework_brief_gives_the_worker_its_base_build_with_its_files_and_commands(tmp_path):
    here = tmp_path / "w"
    here.mkdir()
    (here / "scene").mkdir()
    (here / "scene" / "scene.json").write_text("{}")
    (here / "session.json").write_text(json.dumps({"purpose": "fea", "engine": "gmsh", "builds": {"b9": {}}}))
    W.as_worker_record(here, TRIAL, "fea", (_base_folder(tmp_path), "b3"))
    s = json.loads((here / "session.json").read_text())
    assert list(s["builds"]) == ["b3"] and s["next_build"] == 4 and s["delivered"] is None
    assert s["builds"]["b3"]["mesh_path"] == str(here / "builds" / "b3" / "mesh.msh")
    assert (here / "builds" / "b3" / "mesh.msh").exists()
    # the commands that made it from the CAD first (its own earlier rework left out), then the trial's, on b3
    assert [(c["id"], c["op"]) for c in s["controls"]] == [("C1", "size"), ("C2", "growth"), ("C3", "rework")]
    assert s["controls"][2]["base"] == "b3" and s["next_control"] == 4
    job = json.loads((here / "builds" / "b3" / "job.json").read_text())
    assert job["scene"] == str(here / "scene" / "scene.json")
    # the route's own test: no other command changed since the base
    from meshpipeline.engineer.routes.gmsh_fea import _plain
    assert _plain(job["controls"]) == _plain(s["controls"])


def test_the_joining_build_puts_every_rework_on_the_same_base_in_order(tmp_path):
    here = tmp_path / "w"
    here.mkdir()
    joining = {"commands": [dict(TRIAL["commands"][0], where={"box": [0, 0, 0, 1, 1, 1]}),
                            dict(TRIAL["commands"][0], tool="improve_quality", where={"box": [5, 5, 5, 6, 6, 6]})],
               "mode": "as_set", "parent": 14, "rework_of": 14}
    W.as_worker_record(here, joining, "fea", (_base_folder(tmp_path), "b3"))
    s = json.loads((here / "session.json").read_text())
    reworks = [c for c in s["controls"] if c["op"] == "rework"]
    assert [(c["tool"], c["base"]) for c in reworks] == [("remesh_size", "b3"), ("improve_quality", "b3")]


def test_the_base_number_comes_from_rework_of_or_from_the_one_number_the_reworks_name():
    assert W.rework_base(TRIAL) == 14
    assert W.rework_base({**TRIAL, "rework_of": None}) == 14
    assert W.rework_base({"commands": [{"op": "size"}]}) is None
    assert W.rework_base({"commands": [{"op": "rework", "base": "#1"}, {"op": "rework", "base": "#2"}]}) is None


@pytest.mark.parametrize("n", [3])
def test_a_worker_with_rework_of_sees_the_build_and_rework_region_accepts_it(tmp_path, n):
    pytest.importorskip("gmsh")
    from tests.unit.engineer import synthetic_parts as SP

    from meshpipeline.engineer.routes.gmsh_fea import GmshFea
    from meshpipeline.engineer.session import EngineerSession

    cad = SP.bracket_with_holes(tmp_path)
    here = tmp_path / "w"
    here.mkdir()
    brief = {**TRIAL, "commands": [dict(TRIAL["commands"][0], base=f"#{n}")], "rework_of": n}
    W.as_worker_record(here, brief, "fea", (_base_folder(tmp_path, "b7"), "b7"))
    s = EngineerSession(here, purpose="fea", routes={"gmsh": GmshFea(cad)}, engineer=None, checker=None,
                        role="worker", brief=brief)
    s.t = {"warnings": []}
    assert "b7" in s.s["builds"]
    got = s._t_rework_region({"base": "b7", "tool": "remesh_size", "where": {"box": [0, 0, 0, 5, 5, 5]},
                              "args": {"size_mm": 2}}, None)
    assert "set" in got, got
    no = s._t_rework_region({"base": f"#{n}", "tool": "remesh_size", "where": {"box": [0, 0, 0, 5, 5, 5]}}, None)
    assert "refused" in no


def test_a_base_that_cannot_be_had_is_the_worker_s_reason_and_the_round_goes_on(tmp_path, monkeypatch):
    from meshpipeline.application import study_service as SS
    from meshpipeline.engineer import record as REC

    def missing(sid, n, dest):
        raise W.BaseMissing(f"the files of build #{n} are not on this machine or in its seed")
    old = W.use_base_fetch(missing)
    monkeypatch.setattr(W, "_session_info", lambda sid: (None, "fea", [], {}))
    monkeypatch.setattr(REC, "restore", lambda sid, dest: False)
    monkeypatch.setattr(W, "worker_dir", lambda *a: tmp_path / "w")
    seen: list[str] = []
    try:
        out = W.engineer_runner(study={"id": "st_1", "session_id": "s1", "owner_id": "o"}, build=20, round_n=1,
                                brief=dict(TRIAL), doing=lambda words, **k: seen.append(words))
    finally:
        W.use_base_fetch(old)
    assert out["status"] == "not_delivered"
    assert out["reason"] == ("Its base, build #14, could not be read here: the files of build #14 are not on this "
                             "machine or in its seed.")
    assert "Reading build #14" in seen
    assert SS is not None


def test_a_study_build_is_kept_whole_and_read_back_as_a_base(tmp_path, monkeypatch):
    here = tmp_path / "w"
    folder = _base_folder(tmp_path, "b2")
    __import__("shutil").copytree(folder, here)
    kept: dict[str, Path] = {}

    class Store:
        def upload_file(self, *, local_path, object_key, content_type):
            dest = tmp_path / "store" / object_key
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(Path(local_path).read_bytes())
            kept[object_key] = dest

        def download_file(self, *, object_key, destination):
            Path(destination).write_bytes(kept[object_key].read_bytes())
    monkeypatch.setattr(W, "_store", lambda: Store())
    key = W.keep_base(here, "b2", {"id": "st_1"}, 5)
    assert key == "studies/st_1/b5/base.tar.gz"

    class Ledger:
        def get_build(self, sid, n):
            return types.SimpleNamespace(study_id="st_1", job_id="")
    from meshpipeline.application import study_service as SS
    monkeypatch.setattr(SS, "_ledger", lambda: Ledger())
    got_folder, bid = W.base_folder("s1", 5, tmp_path / "fetched")
    assert bid == "b2" and (got_folder / "builds" / "b2" / "mesh.msh").exists()
    there = tmp_path / "w2"
    there.mkdir()
    W.as_worker_record(there, {**TRIAL, "rework_of": 5, "commands": [dict(TRIAL["commands"][0], base="#5")]},
                       "fea", (got_folder, bid))
    s = json.loads((there / "session.json").read_text())
    assert "b2" in s["builds"] and s["controls"][-1]["base"] == "b2"


# ------------------------------------------------------------------------------------------------------ the ledger
def test_a_worker_writes_only_the_ledger_s_own_fields(monkeypatch):
    from meshpipeline.application import study_service as SS
    from meshpipeline.application.build_ledger_db import _FINISH
    finished: list[dict[str, Any]] = []

    class Ledger:
        def finish_build(self, sid, n, **fields):
            finished.append(fields)
    monkeypatch.setattr(SS, "_ledger", lambda: Ledger())
    monkeypatch.setattr(SS, "worker_brief", lambda sid, b: {
        "state": "waiting", "round": 1, "brief": {"commands": []}, "study": {"session_id": "s1", "id": sid}})
    monkeypatch.setattr(SS, "worker_started", lambda sid, b: True)
    monkeypatch.setattr(SS, "worker_doing", lambda *a, **k: None)
    monkeypatch.setattr(SS, "worker_report_of", lambda *a: {})
    monkeypatch.setattr(SS, "worker_finished", lambda *a, **k: None)
    monkeypatch.setattr(SS, "cell_ceiling", lambda st: 20_000_000)
    old = W.use_runner(lambda **k: {"status": "passed", "facts": {"cells": 120000}, "steps": [
        {"name": "Building the mesh", "seconds": 3.0, "reused": False}], "engine": "gmsh"})
    try:
        W.run_worker("st_1", 4)
    finally:
        W.use_runner(old)
    assert finished and set(finished[0]) <= _FINISH, set(finished[0]) - _FINISH
    assert finished[0]["facts"]["cells"] == 120000 and "seconds" in finished[0]["facts"]


# ------------------------------------------------------------------------------------------------- store vs 0029
def _revision_tables() -> dict[str, Any]:
    """The 0029 revision's create_table calls, run against a recording op (no database)."""
    import importlib.util

    import sqlalchemy as sa
    made: dict[str, sa.Table] = {}
    meta = sa.MetaData()

    class Op:
        def create_table(self, name, *items, **kw):
            made[name] = sa.Table(name, meta, *[i for i in items if isinstance(i, sa.Column)])

        def __getattr__(self, _name):
            return lambda *a, **k: None
    spec = importlib.util.spec_from_file_location("rev0029", REPO / "alembic" / "versions" / "0029_studies.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.op = Op()
    mod.upgrade()
    return made


def test_the_store_s_tables_are_the_revision_s_columns_types_and_nullability():
    from meshpipeline.application.study_store import _tables
    made = _revision_tables()
    for table in _tables():
        rev = made[table.name]
        assert {c.name for c in table.columns} == {c.name for c in rev.columns}, table.name
        for c in table.columns:
            r = rev.columns[c.name]
            assert type(c.type).__name__ == type(r.type).__name__ or \
                {type(c.type).__name__, type(r.type).__name__} <= {"JSONB", "JSON"}, (table.name, c.name, c.type, r.type)
            assert bool(c.primary_key) == bool(r.primary_key), (table.name, c.name)
            assert bool(c.nullable) == bool(r.nullable), (table.name, c.name, c.nullable, r.nullable)
