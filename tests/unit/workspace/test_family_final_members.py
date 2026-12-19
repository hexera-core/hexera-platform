# Responsibility: Verify the two follow-ups of 19 Dec on family and study builds. (1) A family's compare shows the
#   family's own meshes - the build that stands for each member after any rebuild - not its first round: the lead's
#   closing facts name them and the finished family card's rows carry them. (2) The chat finds a family's or study's
#   build where it looks for "the mesh delivered last" or for build #n: the engineer's looks read the build's kept
#   folder (study_workers.ledger_entry), and the intake's lookups read its kept view by its place.
from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np
import pytest

from meshpipeline.application import build_mesh as BM

SID = "66666666-6666-4666-8666-666666666666"


# ================================================================================ (1) the family's own meshes
def _ledger_family(fake_ledger, n_builds: int, study: str = "st_fam") -> None:
    for _ in range(n_builds):
        fake_ledger.reserve_build(SID, parent=None, study_id=study, round=1, started_by="opus", worker_mode="as_set",
                                  engine="gmsh")


async def test_the_familys_members_are_the_builds_that_stand_for_them_after_a_rebuild(monkeypatch, fake_ledger):
    from meshpipeline.application import version_service as VS
    _ledger_family(fake_ledger, 5)
    for n, cells in ((1, 26_580), (2, 56_674), (3, 176_885), (4, 19_923), (5, 18_101)):
        fake_ledger.finish_build(SID, n, status="passed", facts={"cells": cells})
    # coarse was put right twice (#1 -> #4 -> #5), as in the live run of 19 Dec
    pay = {"plan": [{"role": "coarse", "build": 5, "earlier": [1, 4]}, {"role": "medium", "build": 2},
                    {"role": "fine", "build": 3}]}

    async def found(**kw):
        return [{"id": "p1", "session_id": SID, "status": "started", "payload": pay}]
    monkeypatch.setattr(VS, "store", lambda: type("S", (), {"find_proposals": staticmethod(found)})())
    assert await VS.family_members("st_fam") == [5, 2, 3]
    # a member whose newest build failed stands for itself by its newest delivered one
    fake_ledger.finish_build(SID, 5, status="not_delivered", facts={})
    assert await VS.family_members("st_fam") == [4, 2, 3]


async def test_no_family_no_members(monkeypatch):
    from meshpipeline.application import version_service as VS

    async def none(**kw):
        return []
    monkeypatch.setattr(VS, "store", lambda: type("S", (), {"find_proposals": staticmethod(none)})())
    assert await VS.family_members("st_none") == []


def test_the_lead_closes_a_family_by_comparing_its_own_meshes(fake_ledger, fake_session, monkeypatch):
    from meshpipeline.application import study_lead as SL
    from meshpipeline.engineer.ws_tools import study_lead as T

    from .test_study_lead_fakes import Lead, says
    lead = Lead(fake_ledger, fake_session(), monkeypatch)
    try:
        s = lead.s
        args = {"name": "Shaft family", "aim": {"field": "worst_shape", "better": "high"}, "limits": [],
                "vary": [{"field": "base_size_mm", "from": 2, "to": 6}], "worker_mode": "as_set", "plan": "three",
                "budget": 5, "card_numbers": ["cells"],
                "points": [{"commands": [{"op": "size", "base_mm": 2 + i}], "note": f"p{i}"} for i in range(3)]}
        study = T.propose_study(s, args)["study"]
        a, b, c = lead.press(study)["builds"]
        for n, cells in ((a, 26_580), (b, 56_674), (c, 176_885)):
            lead.finish(n, status="passed", facts={"cells": cells}, checks=[], summary="ok", pictures=[])
        says(s, "study round")
        lead.engine.get_study(study)["kind"] = "family"
        seen: list = []
        monkeypatch.setattr(SL, "_family_members", lambda sid: seen.append(sid) or [9, b, c])
        got = T.end_study(s, {"why": "the ratio is met"})
        assert seen == [study] and got["compare"] == [9, b, c]
        assert f"compare_builds with #9, #{b}, #{c}" in got["next"]
    finally:
        lead.close()


def test_a_finished_family_cards_rows_name_its_meshes():
    from meshpipeline.application import version_service as VS
    members = [{"role": "coarse", "build": 5, "build_obj": {"status": "passed", "facts": {"cells": 18_101}}},
               {"role": "medium", "build": 2, "build_obj": {"status": "passed", "facts": {"cells": 56_674}}},
               {"role": "fine", "build": 3, "build_obj": {"status": "passed", "facts": {"cells": 176_885}}}]
    card = VS.family_card_done("st_fam", {"set": "Shaft family v1", "name": "Shaft", "dims": 3}, members)
    rows = {r[0]: r[1] for r in card["rows"]}
    # the console's link compares the builds these rows start with (ui/js/workspace/chat/index.js familyBuilds)
    assert [rows[k].split(" ")[0] for k in ("Coarse", "Medium", "Fine")] == ["#5", "#2", "#3"]


# =========================================================================== (2) the chat finds a study build
def _kept(folder: Path, bid: str, elements: int) -> dict:
    """A worker's build folder as its base.tar.gz keeps it: the record entry points at the worker's own machine."""
    d = folder / "builds" / bid
    d.mkdir(parents=True, exist_ok=True)
    (d / "facts.json").write_text(json.dumps({"elements": elements}), encoding="utf-8")
    np.savez(d / "facts.npz", C=np.zeros((1, 3)), H=np.ones(1), O=np.zeros(1))
    entry = {"ok": True, "elements": elements, "facts_path": f"/work/worker/builds/{bid}/facts.json",
             "arrays_path": f"/work/worker/builds/{bid}/facts.npz"}
    (folder / "base.json").write_text(json.dumps({"delivered": bid, "builds": {bid: entry}}), encoding="utf-8")
    return entry


@pytest.fixture
def kept_fetch(tmp_path):
    from meshpipeline.application import study_workers as SW
    kept = tmp_path / "kept"
    _kept(kept, "b1", 18_101)
    calls: list = []

    def fetch(sid, n, dest):
        calls.append(int(n))
        if int(n) != 5:
            raise SW.BaseMissing(f"build #{n} kept no mesh to rework")
        shutil.copytree(kept, dest, dirs_exist_ok=True)
        return dest, "b1"
    old = SW.use_base_fetch(fetch)
    yield calls
    SW.use_base_fetch(old)


def test_a_study_build_is_read_by_the_chat_from_what_its_worker_kept(tmp_path, kept_fetch):
    from meshpipeline.application import study_workers as SW
    root = tmp_path / "part_builds"
    got = SW.ledger_entry(SID, 5, root)
    assert got["facts_path"] == str(root / "b5" / "builds" / "b1" / "facts.json")
    assert Path(got["arrays_path"]).exists() and got["part_build"] == 5
    assert SW.ledger_entry(SID, 5, root) == got and kept_fetch == [5]      # fetched once
    assert SW.ledger_entry(SID, 7, root) is None                            # kept nothing: said as none


def _engineer(tmp_path, rows, kept_root=None):
    from meshpipeline.application import study_workers as SW
    from meshpipeline.engineer.session import EngineerSession
    s = EngineerSession(tmp_path / "chat", purpose="fea", routes={}, engineer=None, checker=None, session_id=SID)
    s.builds_of = lambda: rows
    s.ledger_build = lambda n: SW.ledger_entry(SID, n, kept_root or tmp_path / "chat" / "part_builds")
    return s


def test_the_chats_looks_read_build_n_of_the_part_and_its_newest_family_mesh(tmp_path, kept_fetch):
    rows = [{"number": 2, "status": "passed", "job_id": "j2", "study_id": None},
            {"number": 5, "status": "passed", "job_id": None, "study_id": "st_fam"}]
    s = _engineer(tmp_path, rows)
    bid, mesh = s._mesh("#5")
    assert bid == "#5" and mesh is not None and mesh.facts["elements"] == 18_101
    # "the mesh delivered last", as the engineer asks it, is the family's newest mesh...
    bid, mesh = s._mesh("delivered", asked=True)
    assert bid == "#5" and mesh is not None
    bid, _mesh = s._mesh(None, asked=True)
    assert bid == "#5"
    # ...but the chat's own steps keep the chat's own delivered mesh (none here)
    assert s._mesh("delivered") == (None, None)


def test_a_newer_chat_build_stays_the_delivered_mesh(tmp_path, kept_fetch):
    rows = [{"number": 5, "status": "passed", "job_id": None, "study_id": "st_fam"},
            {"number": 6, "status": "passed", "job_id": "j6", "study_id": None},
            {"number": 7, "status": "building", "job_id": None, "study_id": "st_fam"}]
    s = _engineer(tmp_path, rows)
    assert s._newer_part_build() is None
    assert s._mesh("delivered", asked=True)[0] is None          # this record's own (none in this test)
    s.ledger_build = None
    assert s._mesh("#5") == ("#5", None)                         # outside a workspace: no part builds


def test_a_build_the_part_cannot_read_is_said_as_no_mesh(tmp_path, kept_fetch):
    s = _engineer(tmp_path, [{"number": 7, "status": "passed", "job_id": None, "study_id": "st_fam"}])
    assert s._mesh("#7", asked=True) == ("#7", None)
    assert s._mesh("b7") == ("b7", None)


async def test_the_intakes_delivered_mesh_is_the_newest_family_build(fake_ledger):
    for study in (None, "st_fam", None):
        fake_ledger.reserve_build(SID, parent=None, study_id=study, round=None, started_by="opus", worker_mode=None,
                                  engine="gmsh")
    fake_ledger.attach_job(SID, 1, "j1")
    fake_ledger.finish_build(SID, 1, status="passed", facts={})
    fake_ledger.finish_build(SID, 2, status="notes", facts={})
    assert await BM.adelivered_ref(SID, "j1") == "study:st_fam:b2"
    m = BM.of_label("study:st_fam:b2")
    assert (m.study_id, m.number, m.prefix) == ("st_fam", 2, "studies/st_fam/b2")
    assert BM.of_label("j1") is None and BM.of_label("study:x:bz") is None
    fake_ledger.attach_job(SID, 3, "j3")
    fake_ledger.finish_build(SID, 3, status="passed", facts={})
    assert await BM.adelivered_ref(SID, "j3") == "j3"           # a newer chat build is the delivered one again


async def test_the_intakes_lookup_reads_a_study_builds_kept_view(monkeypatch):
    from meshpipeline.application import mesh_lookup, run_context
    seen: list = []

    async def payload(m, **kw):
        seen.append(m.prefix)
        return {"surface": {"points": []}, "place_index": {"faces": {}}}
    monkeypatch.setattr(BM, "aviewer_payload", payload)
    job, viewer = await run_context._read("study:st_fam:b2")
    assert job is None and viewer["surface"] == {"points": []} and seen == ["studies/st_fam/b2"]
    # delivered_index reads through the same reader: no job, no database
    await mesh_lookup.delivered_index("study:st_fam:b2")
    assert seen == ["studies/st_fam/b2"] * 2

