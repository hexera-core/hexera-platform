# Responsibility: Verify the delivered mesh's context for the chat (CHAT-llm10): the block holds what the run measured,
# the asks and what each became, the reviewer's notes and a revision's before / after, each part with where it came
# from, within its budget; the session's earlier runs are summarised on the next run's turn ("last time 117k, now
# 242k"); a job that cannot be read gives nothing and never raises; the reviewer's pictures are kept at delivery with
# captions and read back; the intake turn after a run and a mark + words reply both carry it.
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from meshpipeline.application import chat_views as CV
from meshpipeline.application import run_context as RC
from meshpipeline.contracts import object_storage as OS


class DictStore:
    def __init__(self):
        self.blobs: dict[str, bytes] = {}

    def upload_file(self, *, local_path, object_key, content_type=None, metadata=None):
        self.blobs[object_key] = Path(local_path).read_bytes()

    def get_bytes(self, *, object_key):
        if object_key not in self.blobs:
            raise OS.ObjectNotFound(object_key)
        return self.blobs[object_key]


@pytest.fixture
def store():
    s = DictStore()
    OS.set_object_store(s)
    yield s
    OS.set_object_store(None)


VIEWER = {
    "quality": {"cell_count": 117000, "mesh_units": "m"},
    "surface": {
        "quality": {"tetra10": 117000},
        "fea": {"check": {"rows": [{"label": "scaled Jacobian", "measured": 0.21, "limit": 0.1, "ok": True}]},
                "through_wall": {"short": [{"face": "Face 12", "thickness_mm": 1.5, "elements": 1}]},
                "hot_spots": [{"id": 1, "shape": "sliver", "faces": ["Face 31"], "at_m": [0.01, 0.02, 0.0]}],
                "target": {"whole_mm": 2.0}},
        # (as engines/fea_view_quality builds them: each measure under "metrics", the worst elements under "hotspots")
        "quality_fields": {"basis": "element_behind", "noun": "element",
                           "metrics": {"aspect": {"label": "Aspect ratio", "unit": "", "limit": 5.0, "max": 9.1,
                                                  "n_over": 4, "n_faces": 900, "from": "result"}},
                           "patches": {"free": {"aspect_b64": "AAAA" * 200, "count": 900}},
                           "hotspots": [{"metric": "aspect", "value": 9.1, "x": 0.0121, "y": -0.004, "z": 0.03,
                                         "patch": None}]},
    },
    "asked": {"rows": [{"asked": "2 mm on the whole part", "delivered": "2 mm", "met": True},
                       {"asked": "finer at the bolt holes", "delivered": "1.1 mm", "met": None, "flexible": True}]},
    "review": {"verdict": "PASS", "reasoning": "Clean tets; the thin flange wall has one element across."},
}
FINAL = {"engine": "gmsh", "mark_results": [{"ordinal": 1, "kind": "finer", "status": "done",
                                              "measured": [{"what": "size", "before": 2.0, "after": 1.0, "unit": "mm"}]}]}


def _reader(viewer, final, status="succeeded"):
    async def read(_job):
        return SimpleNamespace(status=SimpleNamespace(value=status), final_result=final, completed_at=None,
                               updated_at="2026-12-11T10:00:00"), viewer
    return read


def test_the_block_holds_the_measured_mesh_the_asks_the_reviewer_and_the_revision(store):
    got = asyncio.run(RC.for_chat("job-1", reader=_reader(VIEWER, FINAL)))
    m = got["measured"]
    assert m["elements_or_cells"] == 117000 and m["element_types"] == {"tetra10": 117000}
    assert m["through_the_wall"]["short"][0]["face"] == "Face 12" and m["hot_spots"][0]["faces"] == ["Face 31"]
    assert m["worst_by_measure"] == {"aspect": {"label": "Aspect ratio", "limit": 5.0, "max": 9.1,
                                                "n_over": 4, "n_faces": 900, "from": "result"}}   # no per-face arrays
    # CHAT-llm12: the worst element and where it is, in mm
    assert m["worst_elements"] == [{"measure": "aspect", "value": 9.1, "at_mm": [12.1, -4.0, 30.0]}]
    assert [a["met"] for a in got["asks"]] == [True, None]
    assert got["reviewer"]["verdict"] == "PASS" and "one element across" in got["reviewer"]["reasoning"]
    assert got["revision_before_after"][0]["measured"][0] == {"what": "size", "before": 2.0, "after": 1.0,
                                                               "unit": "mm"}
    src = got["where_each_part_came_from"]
    assert src["measured"] == RC.FROM_MEASURED and src["reviewer"] == RC.FROM_REVIEWER
    assert src["revision_before_after"] == RC.FROM_REVISION
    assert "job-1" not in json.dumps(got)                                             # no ids for the chat


def test_the_next_run_knows_the_last_one(store):
    asyncio.run(RC.for_chat("job-1", "s-1", reader=_reader(VIEWER, FINAL)))
    second = {**VIEWER, "quality": {"cell_count": 242000}}
    got = asyncio.run(RC.for_chat("job-2", "s-1", reader=_reader(second, FINAL)))
    assert got["measured"]["elements_or_cells"] == 242000
    last = got["earlier_runs"][0]
    assert (last["elements_or_cells"], last["asks_met"], last["sizes_aimed_at"]) == (117000, "1 of 2", {"whole_mm": 2.0})
    assert "job_id" not in last
    # the same run read again is not logged twice
    again = asyncio.run(RC.for_chat("job-2", "s-1", reader=_reader(second, FINAL)))
    assert len(again["earlier_runs"]) == 1


def test_the_budget_holds():
    big = {"rows": [{"label": "x" * 1000, "n": i} for i in range(50)]}
    got = RC.compact(big)
    assert len(got["rows"]) == RC.LIST_MAX + 1 and got["rows"][-1] == f"(and {50 - RC.LIST_MAX} more)"
    assert len(got["rows"][0]["label"]) == RC.TEXT_MAX


def test_a_job_that_cannot_be_read_gives_nothing():
    async def broken(_job):
        raise RuntimeError("db down")
    assert asyncio.run(RC.for_chat("job-1", reader=broken)) == {}
    assert asyncio.run(RC.for_chat("", reader=broken)) == {}
    assert RC.block_text({}) == ""
    # a run with no viewer payload still says its status
    got = asyncio.run(RC.for_chat("job-1", reader=_reader(None, {})))
    assert got["status"] == "succeeded" and "measured" not in got


def test_the_reviewers_pictures_are_kept_with_captions_and_read_back(tmp_path, store, monkeypatch):
    # (whether a picture shows mesh lines is tests/unit/application/test_chat_views.py's: these bytes are stand-ins)
    monkeypatch.setattr(CV, "shows_lines", lambda _p: True)
    review = tmp_path / "review_1"
    (review / "cad_compare").mkdir(parents=True)
    (review / "cad_compare" / "cad_compare_thin.png").write_bytes(b"thin")
    for i in (1, 2, 3):
        (review / f"{i:03d}.png").write_bytes(f"shot{i}".encode())
    scratch: list[Path] = []
    planned = CV.planned("job-1", tmp_path, scratch)
    assert [p[0] for p in planned] == ["chat_view_0", "chat_view_1", "chat_view_2", "chat_view_3",
                                       "chat_views_index"]
    for _logical, key, _ctype, path in planned:
        store.blobs[key] = Path(path).read_bytes()
    got = CV.view_urls("job-1")
    assert [c for c, _u in got] == ["the delivered mesh at its thinnest place, against the CAD",
                                    "the reviewer's first view of the delivered mesh",
                                    "the reviewer's last view of the delivered mesh (where it looked last)",
                                    "another of the reviewer's views of the delivered mesh"]
    assert all(u.startswith("data:image/png;base64,") for _c, u in got)
    assert CV.planned("job-2", tmp_path / "none", []) == [] and CV.view_urls("job-2") == []


def test_the_turn_after_a_run_and_a_mark_reply_carry_it(monkeypatch, store):
    from meshpipeline.agents.intake import change_reply as CR
    from meshpipeline.agents.intake import reply_writer as RW

    async def fake(job_id, session_id="", **_kw):
        return {"status": "succeeded", "measured": {"elements_or_cells": 117000}}
    monkeypatch.setattr(RC, "for_chat", fake)
    sent = []

    async def ask(messages, **_kw):
        sent.append(messages)
        return "Finer at the bolt holes in a new run; the last one had 117k elements."
    monkeypatch.setattr(RW, "_ask", ask)
    facts = {"message": {"words": "finer here", "faces_picked": ["Face 4"]},
             "what_happens": "a new run of the same part starts now, with their words as a requirement",
             "applied": [{"what": "finer", "where": "Face 4"}], "plain_version_that_is_exactly_right": "PLAIN"}
    got = asyncio.run(CR.written(facts, session_id="s-1", job_id="job-1"))
    assert got["source"] == CR.SOURCE_MODEL
    body = json.loads(sent[0][-1]["content"].split("\n", 1)[1])
    assert body["facts"]["the_mesh_they_marked"]["measured"]["elements_or_cells"] == 117000
    # the turn after a run: wants the pictures on a question about how it came out, not on every line
    assert RW.wants_mesh_views("how did it come out?") and RW.wants_mesh_views("where is it worst")
    assert not RW.wants_mesh_views("thanks")


def test_the_asks_typed_before_the_run_are_beside_the_runs_own_asks():
    # CHAT-llm12: "2 mm on the whole part" was said set, then read after the run had started - the chat sees it plainly
    notes = [{"text": "use 2 mm on the whole part", "at": "2026-12-11T09:58:00"},
             {"text": "make it finer around the bolt holes", "at": "2026-12-11T10:30:00"}]
    assert RC.asked_before(notes, "2026-12-11 10:00:00+00:00") == ["use 2 mm on the whole part"]
    assert RC.asked_before(notes, None) == ["use 2 mm on the whole part", "make it finer around the bolt holes"]

    async def read(_job):
        return SimpleNamespace(status=SimpleNamespace(value="succeeded"), final_result={}, completed_at=None,
                               updated_at=None, created_at="2026-12-11T10:00:00"), {"asked": {"rows": []}}
    got = asyncio.run(RC.for_chat("job-1", reader=read, notes=notes))
    assert got["asked_before_the_run"] == ["use 2 mm on the whole part"]
    assert "was not in this run" in got["where_each_part_came_from"]["asked_before_the_run"]


def _b64(values):
    import array
    import base64
    return base64.b64encode(array.array("f", values).tobytes()).decode()


def test_where_each_measure_is_worst_by_face_when_no_element_is_past_its_limit():
    # dev job 4bf3e81c, 11 Dec: no hot spots (nothing past a limit), so "where is the mesh worst?" had no place
    fields = {"metrics": {"scaled_jacobian": {"label": "scaled Jacobian", "limit": 0.01, "low": True, "min": 0.1314,
                                              "n_over": 0},
                          "aspect_ratio": {"label": "aspect ratio", "limit": 20.0, "max": 6.06, "n_over": 0}},
              "patches": {"Face_5": {"scaled_jacobian_b64": _b64([0.9, 0.1314]), "aspect_ratio_b64": _b64([2.0, 3.0]),
                                     "count": 2},
                          "Face_10": {"scaled_jacobian_b64": _b64([0.1335, 0.7]), "aspect_ratio_b64": _b64([6.06, 1.1]),
                                      "count": 2},
                          "Face_63": {"scaled_jacobian_b64": _b64([0.5]), "aspect_ratio_b64": _b64([5.2]), "count": 1}},
              "hotspots": []}
    got = {r["measure"]: r for r in RC.worst_faces(fields)}
    assert got["scaled Jacobian"]["worst_on_faces"][:2] == ["Face 5: 0.1314", "Face 10: 0.1335"]
    assert got["aspect ratio"]["worst_on_faces"][0] == "Face 10: 6.06" and got["aspect ratio"]["past_the_limit"] == 0
    m = RC.measured_of({"surface": {"quality_fields": fields, "mesh_units": "m"}})
    assert m["worst_by_face"][0]["worst_on_faces"] and "worst_elements" not in m


def test_the_chat_has_the_wall_layers_as_the_result_panel_says_them():
    """RESULT-9: the run's figure in the run box's words, and the wall faces with none and with fewer out of the
    wall faces counted - the result panel's row, number for number."""
    lay = {"asked": 8, "faces": {"none": 171, "fewer": 1632, "all": 47906},
           "coverage_words": "98% of the wall-layer cells asked were built", "patches": {"wall": {}}}
    m = RC.measured_of({"surface": {"quality_fields": {"layers": lay}}})
    assert m["wall_layers"] == {"said": "98% of the wall-layer cells asked were built", "asked": 8,
                                "wall_faces": 49709, "with_none": 171, "with_fewer": 1632}
