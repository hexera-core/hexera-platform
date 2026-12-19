# Responsibility: Verify that a study or family worker keeps the faces the user named with a role, as a single run does
#   (Areen, 19 Dec: every route works the same in single, family and study): the worker is told them, its final check
#   holds each as a group in the solver files, and the delivered quality.json carries their roles.
from __future__ import annotations

import json
import types
from pathlib import Path

from meshpipeline.application import study_workers as W
from meshpipeline.engines import fea_engineer as FE

NAMED = [{"name": "fixed_base", "role": "support"}, {"name": "motor_face", "role": "load"}]
GROUPS = [{"op": "group", "name": "fixed_base", "faces": ["F3"]}, {"op": "group", "name": "motor_face", "faces": ["F9"]}]


def test_the_named_check_is_the_check_itself_when_nothing_is_named():
    def check(rec, facts):
        return [{"what": "x"}]
    assert FE.with_named_check(check, []) is check
    got = FE.with_named_check(check, NAMED)({"controls": GROUPS[:1]}, {})
    assert [m["what"] for m in got][0] == "x" and len(got) == 2 and "motor_face" in got[1]["what"]
    assert FE.with_named_check(None, NAMED)({"controls": GROUPS}, {}) == []


def _run(tmp_path, monkeypatch, info, record=None):
    """engineer_runner with every port faked: what the worker's session is given is returned."""
    from meshpipeline.application import engineer_part as EP
    from meshpipeline.engineer import ports as P
    from meshpipeline.engineer import record as REC
    from meshpipeline.engineer import session as ES

    here = tmp_path / "w"
    seen: dict = {}

    def restore(sid, dest):
        if record is not None:
            Path(dest).mkdir(parents=True, exist_ok=True)
            (Path(dest) / "session.json").write_text(json.dumps(record))
        return record is not None

    class Session:
        def __init__(self, folder, **k):
            seen["final_check"] = k["final_check"]
            self.s = json.loads((Path(folder) / "session.json").read_text())
            self.t = {}

        async def turn(self, words):
            seen["words"] = words
            return types.SimpleNamespace(delivered=None, mesh_path=None)

        def save(self):
            seen["told"] = self.s.get("named_told")

    monkeypatch.setattr(W, "_session_info", lambda sid: tuple(info) + ([], {})[len(info) - 2:])
    monkeypatch.setattr(W, "worker_dir", lambda *a: here)
    monkeypatch.setattr(REC, "restore", restore)
    monkeypatch.setattr(REC, "save", lambda *a: None)
    monkeypatch.setattr(EP, "talk_part", lambda *a, **k: types.SimpleNamespace(name="gmsh", route=None, check=None))
    monkeypatch.setattr(P, "router_engineer", lambda *a: None)
    monkeypatch.setattr(P, "router_checker", lambda *a: None)
    monkeypatch.setattr(ES, "EngineerSession", Session)
    monkeypatch.setattr(W.SS, "worker_report_of", lambda *a: {})
    monkeypatch.setattr(W.SS, "stopping", lambda *a: False)
    monkeypatch.setattr(W.WR, "keep_all_pictures", lambda *a: [])
    monkeypatch.setattr(W.WR, "build_pictures", lambda *a: [])
    monkeypatch.setattr(W.WR, "record_of", lambda *a: {})
    monkeypatch.setattr(W.WR, "keep_record", lambda *a: None)
    W.engineer_runner(study={"id": "st_1", "session_id": "s1", "owner_id": "o", "name": "Bracket family"}, build=2,
                      round_n=1, brief={"commands": [{"op": "size", "where": ["all"], "size_mm": 2}], "mode": "fix"},
                      doing=lambda *a, **k: None)
    return seen


def test_a_family_worker_is_told_the_named_faces_and_its_check_holds_each_as_a_group(tmp_path, monkeypatch):
    seen = _run(tmp_path, monkeypatch, (None, "fea", NAMED))
    assert "fixed_base" in seen["words"] and "motor_face" in seen["words"] and "support" in seen["words"]
    assert seen["told"] == NAMED
    misses = seen["final_check"]({"controls": GROUPS[:1], "applied": []}, {})
    assert [m["what"] for m in misses] == [FE.named_misses(NAMED, GROUPS[:1])[0]["what"]]
    assert seen["final_check"]({"controls": GROUPS, "applied": []}, {}) == []


def test_without_the_session_row_the_worker_takes_the_names_the_part_s_conversation_told_opus(tmp_path, monkeypatch):
    seen = _run(tmp_path, monkeypatch, (None, "fea"), record={"purpose": "fea", "named_told": NAMED})
    assert "motor_face" in seen["words"] and seen["told"] == NAMED


def test_a_worker_on_a_part_with_no_named_faces_is_told_nothing_more(tmp_path, monkeypatch):
    seen = _run(tmp_path, monkeypatch, (None, "fea", []))
    assert "support" not in seen["words"] and seen["told"] is None and seen["final_check"] is None


def test_the_delivered_quality_json_of_a_study_build_carries_the_named_roles(tmp_path, monkeypatch):
    calls = {}

    class Job:
        named: list = []

        def deliver(self, ws, mesh, **k):
            calls["named"] = list(self.named)
    monkeypatch.setattr(FE, "EngineerJob", Job)
    monkeypatch.setattr(W, "_stage_brep", lambda *a: None)
    monkeypatch.setattr(W, "finalize_like_a_job", lambda *a: True)
    from meshpipeline.engines import registry as R
    monkeypatch.setattr(R, "get_spec", lambda name: types.SimpleNamespace(viewer_surface=None))
    W._fea_surface(tmp_path, tmp_path / "m.msh", {}, "b1", None, named=NAMED)
    assert calls["named"] == NAMED
