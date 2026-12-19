# Responsibility: Verify that the lead of a family or study sees everything its workers found
#   (application/worker_records.py, engineer/ws_tools/worker_records.py): every picture a worker drew kept under the
#   study in look order, the worker's whole record (every try, every bad spot, what it fixed and left, its reports,
#   its looks) kept and read back, the lead's round-table lines listing all of it, look_worker opening any build's
#   record and any or all of its pictures with no cap, the engineer showing a workspace tool's pictures to Opus, and a
#   real gmsh worker turn (recorded Opus replies) whose record carries its tries, numbers and pictures.
# Boundaries: an in-memory object store; no database; real gmsh only in the last test.
from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any

import pytest

from meshpipeline.application import worker_records as WR
from meshpipeline.engineer import ws_registry

# (the packages' tools registered before any test's registry snapshot: a module imported once registers once)
ws_registry.load_all()

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
STUDY = {"id": "st_1", "session_id": "s1", "name": "Best shape"}


class Store:
    def __init__(self) -> None:
        self.held: dict[str, bytes] = {}

    def upload_file(self, *, local_path, object_key, content_type):
        self.held[object_key] = Path(local_path).read_bytes()

    def get_bytes(self, *, object_key):
        return self.held[object_key]

    def download_file(self, *, object_key, destination):
        Path(destination).write_bytes(self.held[object_key])


@pytest.fixture
def store(monkeypatch):
    from meshpipeline.contracts import object_storage as OS
    s = Store()
    monkeypatch.setattr(OS, "get_object_store", lambda: s)
    return s


def _pictures(folder: Path, names: list[str]) -> None:
    (folder / "pictures").mkdir(parents=True, exist_ok=True)
    for n in names:
        (folder / "pictures" / n).write_bytes(PNG)


LOOKS = {"L1": {"tool": "look_picture", "args": {"show": "part"}},
         "L3": {"tool": "look_bad_elements", "args": {"build": "b1"}},
         "L4": {"tool": "look_views", "args": {"build": "b2", "show": ["S1", "S2"]}},
         "L10": {"tool": "look_picture", "args": {"show": "mesh", "build": "b2"}}}


# ------------------------------------------------------------------------------------------------- the pictures
def test_every_picture_the_worker_drew_is_kept_in_look_order_with_its_own_captions(tmp_path, store):
    _pictures(tmp_path, ["L10.png", "L3_2.png", "L1.png", "L3_1.png", "L4.png", "L4_1.png", "L4_2.png",
                         "user_1_picked.png", "b2_review_1.png"])
    kept = WR.keep_all_pictures(tmp_path, STUDY, 5, LOOKS, [{"look": "L3_2", "caption": "sliver at the slot end"},
                                                            {"look": "L4", "caption": "the two spots"}])
    names = [p["name"] for p in kept]
    assert names == ["L1.png", "L3_1.png", "L3_2.png", "L4.png", "L4_1.png", "L4_2.png", "L10.png",
                     "b2_review_1.png", "user_1_picked.png"]
    assert all(f"studies/st_1/b5/pictures/{n}" in store.held for n in names)
    by = {p["name"]: p for p in kept}
    assert by["L3_2.png"]["caption"] == "sliver at the slot end" and by["L3_2.png"]["chosen"]
    assert not by["L3_1.png"]["chosen"]                       # "L3_2" names one picture, not the whole look
    assert all(by[n]["chosen"] and by[n]["caption"] == "the two spots" for n in ("L4.png", "L4_1.png", "L4_2.png"))
    assert by["L3_1.png"]["tool"] == "look_bad_elements" and by["L3_1.png"]["build"] == "b1"
    assert by["b2_review_1.png"]["tool"] == "review" and by["b2_review_1.png"]["build"] == "b2"
    assert WR.caption(by["b2_review_1.png"]) == "the review's views of b2"
    assert by["L1.png"]["url"] == "/api/v1/parts/s1/studies/st_1/builds/5/pictures/L1.png"
    # the build card shows the ones the worker chose; with none chosen, its bad-spot close-ups and single views
    assert [p["caption"] for p in WR.build_pictures(kept)] == ["sliver at the slot end", "the two spots",
                                                               "the two spots", "the two spots"]
    none = WR.build_pictures([{**p, "chosen": False, "caption": ""} for p in kept])
    assert [p["url"].rsplit("/", 1)[1] for p in none] == ["L3_1.png", "L3_2.png", "L4_1.png", "L4_2.png"]
    assert none[0]["caption"] == "L3 bad-element close-up of b1"


def test_the_picture_names_match_the_picture_route():
    from meshpipeline.api.v1.workspace.studies import _PICTURE
    for n in ("L1.png", "L3_12.png", "user_1_picked.png"):
        assert _PICTURE.match(n)


# ------------------------------------------------------------------------------------------------- the record
class _Worker:
    """What record_of reads of a worker engineer after its turn."""

    def __init__(self) -> None:
        self.s = {"engine": "gmsh", "looks": LOOKS, "controls": [{"op": "size", "where": "all", "size_mm": 4}],
                  "builds": {
                      "b1": {"ok": True, "engine": "gmsh", "note": "first build",
                             "numbers": {"elements": 41000, "quality": {"min": 0.04}, "under_floor": 12},
                             "final_check": [{"what": "worst shape at least 0.1", "measured": 0.04}],
                             "controls": [{"op": "size", "where": "all", "size_mm": 4}]},
                      "b2": {"ok": True, "engine": "gmsh", "note": "smoothed the slot end",
                             "numbers": {"elements": 42500, "quality": {"min": 0.21}, "under_floor": 0,
                                         "size_mm": {"min": 0.3, "median": 3.9, "max": 4.4}},
                             "measured": {"Q2": 0.21},
                             "controls": [{"op": "size", "where": "all", "size_mm": 4},
                                          {"id": "C2", "op": "rework", "base": "b1", "tool": "improve_quality",
                                           "where": {"faces": ["F15"]}}]}}}
        self.t = {"builds": ["b1", "b2"], "report": "Delivered b2: worst shape 0.21.",
                  "checks": [{"build": "b2", "verdicts": [{"id": "Q2", "pass": True}], "summary": "all met"}],
                  "lines": [{"id": "Q2", "says": "worst element shape at least 0.1"}]}

    def bad_spots(self, bid):
        assert bid == "b2"
        return {"spots": [{"id": "S1", "kind": "worst element", "why": "worst shape 0.21", "at_mm": [10.0, 2.5, 0.0],
                           "label": ["F15", "E40"]},
                          {"id": "S2", "kind": "size jump", "why": "growth 1.9", "at_mm": [40.0, 0.0, 5.0],
                           "label": ["F3"]}],
                "clusters": [{"spot": 1, "count": 3, "worst_shape": 0.21, "touches": ["F15"],
                              "at_mm": [10.0, 2.5, 0.0]}],
                "floor": 0.1, "under_floor": 0}


def _record(tmp_path, store) -> dict[str, Any]:
    _pictures(tmp_path, ["L1.png", "L3_1.png", "L4.png", "L4_1.png", "L10.png"])
    report = {"summary": "Built at 4 mm, worst shape 0.04 -> 0.21 after one local fix.",
              "found": ["sliver at the slot end F15: worst shape 0.04, 12 elements under 0.1"],
              "fixed": ["F15: improve_quality, worst shape 0.04 -> 0.21"],
              "left": ["a size jump at F3, growth 1.9: inside the limits"],
              "pictures": [{"look": "L3_1", "caption": "the sliver before"}]}
    rec = WR.record_of(_Worker(), "b2", STUDY, 5, report)
    rec["pictures"] = WR.keep_all_pictures(tmp_path, STUDY, 5, LOOKS, report["pictures"])
    assert WR.keep_record({**rec, "status": "passed", "facts": {"cells": 42500, "cad_gap_max_mm": 0.02}},
                          STUDY, 5) == "studies/st_1/b5/record.json"
    return rec


def test_the_workers_whole_record_is_kept_and_read_back(tmp_path, store):
    _record(tmp_path, store)
    rec = WR.read_record("st_1", 5)
    assert rec["delivered"] == "b2" and rec["status"] == "passed" and rec["facts"]["cad_gap_max_mm"] == 0.02
    assert [t["id"] for t in rec["tries"]] == ["b1", "b2"] and rec["tries"][1]["kept"]
    assert rec["tries"][0]["product_check_misses"][0]["measured"] == 0.04
    assert rec["tries"][1]["reworks"] == [{"id": "C2", "tool": "improve_quality", "where": {"faces": ["F15"]},
                                           "base": "b1"}]
    assert rec["numbers"]["size_mm"]["median"] == 3.9 and rec["measured"] == {"Q2": 0.21}
    assert [s["id"] for s in rec["bad_spots"]["spots"]] == ["S1", "S2"]
    assert any("improve_quality" in f for f in rec["fixed"])
    assert "elements under the quality floor: 12 on b1 -> 0 on b2" in rec["fixed"]
    assert "worst shape: 0.04 on b1 -> 0.21 on b2" in rec["fixed"]
    assert rec["left"] == []
    assert rec["report_to_user"].startswith("Delivered b2") and rec["reviews"][0]["summary"] == "all met"
    assert rec["report_to_lead"]["found"] and rec["report_to_lead"]["left"]
    assert set(rec["looks"]) == set(LOOKS) and len(rec["pictures"]) == 5
    assert WR.read_record("st_1", 6) is None


def test_what_is_left_comes_from_the_kept_build():
    tries = [{"id": "b1", "ok": True, "kept": True, "under_floor": 3,
              "product_check_misses": [{"what": "worst shape at least 0.1", "measured": 0.05}]}]
    fixed, left = WR.fixed_and_left(tries)
    assert fixed == [] and left[0].startswith("product check: ") and left[1] == "3 elements under the quality floor"
    assert WR.fixed_and_left([{"id": "b1", "ok": False}]) == ([], ["no build was delivered"])
    assert WR.fixed_and_left([]) == ([], ["nothing was built"])


def test_the_round_table_lists_every_spot_try_fix_and_picture(tmp_path, store):
    _record(tmp_path, store)
    lines = WR.listing("st_1", 5)
    text = "\n".join(lines)
    assert "the worker says it found: sliver at the slot end F15" in text
    assert "the worker says it fixed: F15: improve_quality, worst shape 0.04 -> 0.21" in text
    assert "the worker says it left: a size jump at F3" in text
    assert "bad spots on b2: 2 listed, 0 elements under the floor 0.1" in text
    assert "S1 · worst element · worst shape 0.21 · at F15, E40 · @ 10, 2.5, 0 mm" in text
    assert "S2 · size jump · growth 1.9 · at F3" in text
    assert "bad elements in 1 cluster(s)" in text
    assert "tries: b1 elements 41000, worst shape 0.04, under floor 12 -> b2 (kept) elements 42500" in text
    assert "fixed: local rework C2 (improve_quality)" in text
    assert ("5 pictures: L1.png (L1 picture), L3_1.png (the sliver before), L4.png … L4_1.png (2: L4 views of b2), "
            "L10.png (L10 picture of b2)") in text
    assert text.endswith("look_worker(build=5) opens it and any or all of its pictures")
    # a build whose worker kept no record says so
    assert WR.listing("st_1", 7, {"pictures": [{"url": "u"}]}) == [
        "no full record was kept for #7; its 1 picture(s) open with look_worker(build=7)"]


def test_the_pictures_are_listed_by_the_look_that_drew_them():
    pics = [{"name": "L2.png", "look": "L2", "tool": "look_views", "caption": "both holes"},
            {"name": "L2_1.png", "look": "L2", "tool": "look_views", "caption": "both holes"},
            {"name": "L2_2.png", "look": "L2", "tool": "look_views", "caption": "both holes"},
            {"name": "L3.png", "look": "L3", "tool": "look_picture", "build": "b2"},
            {"name": "b1_review_1.png", "look": "", "tool": "review", "build": "b1"},
            {"name": "b1_review_1_1.png", "look": "", "tool": "review", "build": "b1"}]
    assert WR.picture_groups(pics) == ["L2.png … L2_2.png (3: both holes)", "L3.png (L3 picture of b2)",
                                       "b1_review_1.png … b1_review_1_1.png (2: the review's views of b1)"]


# ------------------------------------------------------------------------------------------------- look_worker
@pytest.fixture
def tool(registry_snapshot, monkeypatch):
    R = registry_snapshot
    R.load_all()
    from meshpipeline.application import study_lead as LEAD
    from meshpipeline.engineer.ws_tools import worker_records as T
    monkeypatch.setattr(LEAD, "current_study", lambda sid, study_id=None, **k: dict(STUDY))
    monkeypatch.setattr(LEAD, "study_builds", lambda st: [{"number": 5}, {"number": 6}])
    return T, R


class _Lead:
    session_id, role, t, brief = "s1", "lead", {}, None


def test_look_worker_is_the_leads_any_time_tool(tool):
    _T, R = tool
    entry = R.registered("look_worker")
    assert entry is not None and entry.roles == frozenset({"lead"}) and {"talk", "running"} <= set(entry.lists)
    assert "look_worker" in [t["function"]["name"] for t in R.tools("lead")]
    assert "look_worker" not in [t["function"]["name"] for t in R.tools("worker")]
    assert "WORKERS' RECORDS" in R.prompt_text("lead")
    assert R.allowed(entry, role="lead", mode="talk", running=True) == ""


def test_look_worker_opens_the_whole_record_and_every_picture_with_no_cap(tool, tmp_path, store):
    T, _R = tool
    _record(tmp_path, store)
    got, urls = T.look_worker(_Lead(), {"builds": [5, "#6", 9]})
    five = got["builds"]["#5"]
    assert five["delivered"] == "b2" and [s["id"] for s in five["bad_spots"]["spots"]] == ["S1", "S2"]
    assert five["report_to_lead"]["fixed"] and len(five["tries"]) == 2
    assert len(urls) == 5 and all(u.startswith("data:image/png;base64,") for u in urls)
    assert got["pictures_shown_in_order"][1] == "#5 L3_1.png (the sliver before)"
    assert "no record was kept" in got["builds"]["#6"]["not_kept"]
    assert "is not a build of the study" in got["builds"]["#9"]["not_found"]
    # just some pictures, by name or look; or the pictures alone
    got, urls = T.look_worker(_Lead(), {"builds": [5], "show": "pictures", "pictures": ["L4", "L10.png"]})
    assert len(urls) == 3 and "tries" not in got["builds"]["#5"]
    assert [x.split()[1] for x in got["pictures_shown_in_order"]] == ["L4.png", "L4_1.png", "L10.png"]
    got, urls = T.look_worker(_Lead(), {"builds": [5], "show": "record"})
    assert urls == [] and got["builds"]["#5"]["fixed"]
    assert "refused" in T.look_worker(_Lead(), {"builds": []})


def test_the_engineer_shows_a_workspace_tools_pictures_to_opus(registry_snapshot):
    from meshpipeline.engineer.session import EngineerSession
    R = registry_snapshot
    url = "data:image/png;base64," + base64.b64encode(PNG).decode()

    @R.tool({"type": "function", "function": {"name": "zz_test_pictures", "parameters": {"type": "object"}}},
            lists=("talk",), roles=("lead",))
    def shows(session, args):
        return {"look": "workers #5"}, [url, "not a picture"]
    s = EngineerSession.__new__(EngineerSession)
    s.t, s.role, s.on_tool = {"phase": "talk", "mode": "talk"}, "lead", None
    got, pics, ended = asyncio.run(s._call_registered(R.registered("zz_test_pictures"), {}))
    assert got == {"look": "workers #5"} and pics == [url] and ended is False


def test_report_to_lead_still_runs_while_the_worker_must_write_its_report(registry_snapshot, monkeypatch):
    from meshpipeline.application import study_service as SS
    from meshpipeline.engineer.session import EngineerSession
    registry_snapshot.load_all()
    kept: dict[str, Any] = {}
    monkeypatch.setattr(SS, "worker_report", lambda sid, b, summary, pics, **more: kept.update(summary=summary))
    s = EngineerSession.__new__(EngineerSession)
    s.t, s.role, s.on_tool = {"phase": "must_report", "mode": "build"}, "worker", None
    s.brief = {"study_id": "st_1", "build": 5}
    assert s._lead_waits_for_report()                                       # not sent yet: asked once
    got, _, _ = asyncio.run(s._call_registered(registry_snapshot.registered("report_to_lead"), {"summary": "ok"}))
    assert got["kept"] and kept["summary"] == "ok" and s.t["reported_to_lead"]
    assert not s._lead_waits_for_report()
    s.t = {"phase": "must_report", "mode": "build", "lead_report_asked": True}
    assert not s._lead_waits_for_report()                                   # asked once only, never blocked
    s.t, s.brief, s.role = {"phase": "must_report", "mode": "build"}, None, "lead"
    assert not s._lead_waits_for_report()                                   # the user's chat is never asked


# ------------------------------------------------------------------------------------------------- a real worker
gmsh_needed = pytest.mark.skipif(not __import__("importlib").util.find_spec("gmsh"), reason="gmsh")


@gmsh_needed
def test_a_real_worker_turn_keeps_its_tries_numbers_spots_and_every_picture(tmp_path, store, registry_snapshot,
                                                                            monkeypatch):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, decide, derived

    from meshpipeline.application import study_service as SS
    from meshpipeline.engineer.ports import Recorded, reply
    from meshpipeline.engineer.routes.gmsh_fea import GmshFea
    from meshpipeline.engineer.session import EngineerSession
    registry_snapshot.load_all()
    kept: dict[str, Any] = {}
    monkeypatch.setattr(SS, "worker_report", lambda sid, b, summary, pics, **more: kept.update(
        summary=summary, pictures=pics, **more))
    monkeypatch.setattr(SS, "stopping", lambda sid: False)
    cad = SP.bracket_with_holes(tmp_path)
    line = {"id": "A1", "says": "about 6 mm", "kind": "asked", "measure": {"what": "element_size", "where": ["all"]},
            "target": 6.0, "tolerance_pct": 60}
    eng = Recorded([
        reply(("set_size", {"where": ["all"], "size_mm": 6.0, "sources": {"size_mm": derived("the brief's 6 mm")}}),
              ("state_plan", {"message": "6 mm.", "acceptance": [line]}), ("build", {})),
        reply(("look_bad_elements", {"build": "latest", "closeups": 2}), ("look_views", {"show": ["iso"]}),
              ("look_picture", {"show": "mesh"})),
        reply(("report_to_lead", {"summary": "Built at 6 mm.", "found": ["the worst elements at the holes"],
                                  "left": ["nothing"], "pictures": [{"look": "L2", "caption": "worst elements"}]}),
              decide("deliver")),
    ], when_empty=reply(("report", {"message": "Delivered b1."})))
    s = EngineerSession(tmp_path / "w", purpose="fea", routes={"gmsh": GmshFea(cad)}, engineer=eng,
                        checker=checker_passes(), role="worker",
                        brief={"study_id": "st_1", "build": 5, "round": 1, "session_id": "s1"})
    out = asyncio.run(s.turn("[You are a worker engineer of the study \"Best shape\": build #5 of round 1.]"))
    assert out.delivered == "b1"
    said = [m.get("content") for r in eng.requests for m in r[0] if m.get("role") == "tool"]
    assert kept.get("found") == ["the worst elements at the holes"] and kept["left"] == ["nothing"], said
    rec = WR.record_of(s, out.delivered, STUDY, 5, kept)
    rec["pictures"] = WR.keep_all_pictures(s.dir, STUDY, 5, s.s["looks"], kept["pictures"])
    drawn = sorted(p.name for p in (s.dir / "pictures").glob("*.png"))
    assert drawn and sorted(p["name"] for p in rec["pictures"]) == drawn     # every picture it drew, kept
    assert all(f"studies/st_1/b5/pictures/{n}" in store.held for n in drawn)
    assert [t["id"] for t in rec["tries"]] == ["b1"] and rec["tries"][0]["kept"]
    assert rec["numbers"]["elements"] > 0 and "A1" in rec["measured"]
    assert set(rec["bad_spots"]) >= {"spots", "clusters", "floor", "under_floor"}
    assert rec["report_to_user"] == s.t["report"] and rec["report_to_user"], rec["report_to_user"]
    assert rec["report_to_lead"]["summary"] == "Built at 6 mm."
    assert {v["tool"] for v in rec["looks"].values()} >= {"look_bad_elements", "look_views", "look_picture"}
    json.dumps(rec, default=str)                                             # it is kept as JSON


@gmsh_needed
def test_a_worker_that_goes_straight_to_report_is_asked_once_for_its_lead_report(tmp_path, store, registry_snapshot,
                                                                                monkeypatch):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, decide, derived

    from meshpipeline.application import study_service as SS
    from meshpipeline.engineer.ports import Recorded, reply
    from meshpipeline.engineer.routes.gmsh_fea import GmshFea
    from meshpipeline.engineer.session import EngineerSession
    registry_snapshot.load_all()
    kept: dict[str, Any] = {}
    monkeypatch.setattr(SS, "worker_report", lambda sid, b, summary, pics, **more: kept.update(
        summary=summary, pictures=pics, **more))
    monkeypatch.setattr(SS, "stopping", lambda sid: False)
    cad = SP.bracket_with_holes(tmp_path)
    line = {"id": "A1", "says": "about 6 mm", "kind": "asked", "measure": {"what": "element_size", "where": ["all"]},
            "target": 6.0, "tolerance_pct": 60}
    eng = Recorded([
        reply(("set_size", {"where": ["all"], "size_mm": 6.0, "sources": {"size_mm": derived("the brief's 6 mm")}}),
              ("state_plan", {"message": "6 mm.", "acceptance": [line]}), ("build", {})),
        reply(("look_bad_elements", {"build": "latest", "closeups": 2}), ("look_views", {"show": ["iso"]}),
              ("look_picture", {"show": "mesh"})),
        reply(decide("deliver")),
        reply(("report", {"message": "Delivered b1."})),
        reply(("report_to_lead", {"summary": "Built at 6 mm.", "found": ["the worst elements at the holes"],
                                  "fixed": [], "left": ["the holes' worst elements"], "pictures": ["L1"]})),
    ], when_empty=reply(("report", {"message": "Delivered b1."})))
    s = EngineerSession(tmp_path / "w", purpose="fea", routes={"gmsh": GmshFea(cad)}, engineer=eng,
                        checker=checker_passes(), role="worker",
                        brief={"study_id": "st_1", "build": 5, "round": 1, "session_id": "s1"})
    out = asyncio.run(s.turn("[You are a worker engineer of the study \"Best shape\": build #5 of round 1.]"))
    said = [m.get("content") for m in eng.requests[-1][0] if m.get("role") == "tool"]      # the whole turn, once
    assert out.delivered == "b1" and s.t["report"], said
    assert sum("reports to its lead first" in str(x) for x in said) == 1, said        # asked once
    assert kept.get("summary") == "Built at 6 mm." and kept["left"] == ["the holes' worst elements"], said
