# Responsibility: Verify Opus's checks and comparisons (engineer/ws_tools/checks_compare): compare_builds lists exactly
#   the settings that changed, its card's numbers are each build's facts, its pictures share one camera; set_checks
#   stores the part's list and re-checks every build; the build-end hook writes the measured facts and the checks.
from __future__ import annotations

import asyncio
import base64
import importlib
import types

import numpy as np
import pytest

from meshpipeline.contracts.workspace import Card

MOD = "meshpipeline.engineer.ws_tools.checks_compare"


class _Ledger:
    """The seam's in-memory ledger (conftest.fake_ledger) as these tests write it: builds by number, the part's check
    list, and each build's checks as they were written."""

    def __init__(self, ledger, sid="s1"):
        self.l, self.sid, self.written = ledger, sid, {}
        put = ledger.set_checks

        def record(session_id, number, checks):
            put(session_id, number, checks)
            self.written[int(number)] = ledger.rows[session_id][int(number)]["checks"]
        ledger.set_checks = record

    @property
    def builds(self):
        return _Rows(self)

    @builds.setter
    def builds(self, rows):
        self.l.rows.pop(self.sid, None)
        self.l.top.pop(self.sid, None)
        _Rows(self).update(rows)

    @property
    def part(self):
        return self.l.part_checks(self.sid)

    @part.setter
    def part(self, checks):
        self.l.set_part_checks(self.sid, checks)

    def put(self, n, row):
        while self.l.top.get(self.sid, 0) < n:       # the numbers between are reserved and left building
            self.l.reserve_build(self.sid, parent=None, study_id=None, round=None, started_by="user",
                                 worker_mode=None, engine=None)
        self.l.finish_build(self.sid, n, **{k: ("" if k == "job_id" and v is None else v)
                                            for k, v in row.items() if k != "number"})


class _Rows(dict):
    def __init__(self, view):
        super().__init__(view.l.rows.get(view.sid) or {})
        self.v = view

    def __setitem__(self, n, row):
        self.v.put(int(n), row)
        super().__setitem__(n, self.v.l.rows[self.v.sid][int(n)])

    def update(self, rows):
        for n, row in dict(rows).items():
            self[n] = row


@pytest.fixture
def env(fake_ledger, registry_snapshot, monkeypatch):
    R = registry_snapshot
    mod = importlib.reload(importlib.import_module(MOD))     # registers itself in this test's registry
    cards: list = []

    def emit_card(sid, card):
        Card.model_validate(card)                             # every card sent is the contract's shape
        cards.append((sid, card))
    monkeypatch.setattr(R, "emit_card", emit_card)
    return types.SimpleNamespace(R=R, cards=cards, led=_Ledger(fake_ledger), mod=mod)


def _session(sid="s1"):
    return types.SimpleNamespace(session_id=sid, role="lead", t={}, brief=None)


def _square(z_shift=0.0, value=0.5):
    """A tiny payload: one unit square of two triangles (mm), with a size measure."""
    P = np.array([[0, 0, z_shift], [1, 0, z_shift], [1, 1, z_shift], [0, 1, z_shift]], "<f4")
    recs = np.array([3, 0, 1, 2, 3, 0, 2, 3], "<u4")
    return {"kind": "polymesh", "mesh_units": "mm",
            "patches": [{"name": "wall", "type": "wall", "face_count": 2,
                         "points_b64": base64.b64encode(P.tobytes()).decode(),
                         "polys_b64": base64.b64encode(recs.tobytes()).decode()}],
            "quality_fields": {"metrics": {"size": {"family": "size", "unit": "mm"}},
                               "patches": {"wall": {"count": 2, "size_b64": base64.b64encode(
                                   np.full(2, value, "<f4").tobytes()).decode()}}}}


def test_the_tools_register_with_their_lists_and_the_hooks_are_there(env):
    got = env.R.registered("set_checks")
    assert "running" in got.lists and got.roles == frozenset({"lead"})
    got = env.R.registered("compare_builds")
    assert got.spec["function"]["parameters"]["required"] == ["numbers"]
    for point in ("job_end", "after_build"):
        assert MOD in {fn.__module__ for fn in env.R._ordered(point)}
    assert "y+ estimate" in env.R.prompt_text("lead")


def test_compare_lists_exactly_the_settings_that_changed_and_the_card_reads_the_facts(env, monkeypatch):
    env.led.builds = {
        2: {"number": 2, "engine": "hexcore", "job_id": None,
            "facts": {"base_size_mm": 5.0, "growth": 1.2, "layers": 8, "cells": 4_200_000, "worst_shape": 0.19}},
        4: {"number": 4, "engine": "hexcore", "job_id": None,
            "facts": {"base_size_mm": 4.0, "growth": 1.2, "layers": 8, "cells": 3_400_000, "worst_shape": 0.23,
                      "y_plus_est_max": 0.9}}}
    got = asyncio.run(env.mod.compare_builds(_session(), {"numbers": [2, 4]}))
    assert [s["field"] for s in got["settings"]] == ["base_size_mm"]
    assert got["settings"][0]["values"] == [5.0, 4.0]
    assert {n["field"] for n in got["numbers"]} == {"cells", "worst_shape", "y_plus_est_max"}
    assert next(n for n in got["numbers"] if n["field"] == "y_plus_est_max")["values"] == [None, 0.9]
    sid, card = env.cards[-1]
    assert sid == "s1" and card["kind"] == "compare" and card["ref"] == [2, 4]
    assert card["title"] == "Build #2 vs #4"
    rows = {r[0]: r[1:] for r in card["rows"]}
    assert rows["Base size"] == ["5 mm", "4 mm"]
    assert rows["Cells"] == ["4.2 M", "3.4 M"]
    assert rows["Worst shape"] == ["0.19", "0.23"]
    assert rows["Highest y+ estimate"] == ["not measured", "0.9"]
    assert card["buttons"] == ["show_in_viewer"] and "pictures" not in card
    assert got["pictures_missing"]


def test_the_card_is_the_contracts_compare_card(env):
    card = env.mod.card_of([12, 14], [{"field": "cells", "label": "Cells", "values": [2_900_000, 3_400_000]}], [],
                           [{"url": "/api/v1/parts/s/builds/12/compare/x.png", "caption": "Build #12"}])
    Card.model_validate(card)
    assert card["rows"] == [["Cells", "2.9 M", "3.4 M"]] and card["pictures"][0]["caption"] == "Build #12"
    three = env.mod.card_of([2, 4, 6], [], [])
    assert three["title"] == "Builds #2, #4 and #6" and three["rows"] == [["Settings and numbers"] + ["the same"] * 3]


def test_compare_refuses_plainly(env):
    env.led.builds = {1: {"number": 1, "facts": {}}}
    got = asyncio.run(env.mod.compare_builds(_session(), {"numbers": [1]}))
    assert got["refused"].startswith("compare takes 2 to 6")
    got = asyncio.run(env.mod.compare_builds(_session(), {"numbers": [1, 7]}))
    assert got == {"refused": "no build #7 on this part"}
    assert env.cards == []


def test_the_pictures_share_one_camera_and_one_range(env, monkeypatch):
    import meshpipeline.render.grid_payload as G
    surfaces = {"j2": _square(0.0, 0.5), "j4": _square(0.0, 2.0)}

    async def grid(job, **_k):
        return surfaces[job]
    monkeypatch.setattr(G, "stored_grid", grid)
    stored: dict = {}
    monkeypatch.setattr(G, "put_compare_picture", lambda job, name, png: stored.__setitem__((job, name), png))
    env.led.builds = {2: {"number": 2, "job_id": "j2", "facts": {"growth": 1.2}},
                      4: {"number": 4, "job_id": "j4", "facts": {"growth": 1.3}}}
    got = asyncio.run(env.mod.compare_builds(_session(), {"numbers": [2, 4], "measure": "size", "camera": "top"}))
    result = got                                                # a registered tool's result is a dict
    assert result["pictures"] == ["#2, the top view", "#4, the top view"]
    assert "size from 0.5 to 2" in result["pictures_colour"]
    # the card links each stored picture, one per build, under one name
    assert sorted(stored) == [("j2", "n2_4-size-top"), ("j4", "n2_4-size-top")]
    assert env.cards[-1][1]["pictures"] == [
        {"url": "/api/v1/parts/s1/builds/2/compare/n2_4-size-top.png", "caption": "Build #2"},
        {"url": "/api/v1/parts/s1/builds/4/compare/n2_4-size-top.png", "caption": "Build #4"}]
    assert G.PICTURE_NAME.match("n2_4-size-top") and not G.PICTURE_NAME.match("../x")
    pngs, _info = env.mod.pictures([surfaces["j2"], surfaces["j2"]], camera="iso")
    assert pngs[0] == pngs[1]                                   # same surface, same camera: the same picture


def test_set_checks_stores_the_list_and_rechecks_every_build(env):
    env.led.builds = {1: {"number": 1, "engine": "hexcore", "status": "passed", "facts": {"cells": 3_000_000}},
                      2: {"number": 2, "engine": "hexcore", "status": "building", "facts": {}}}
    fn = env.R.registered("set_checks").handler
    got = asyncio.run(fn(_session(), {"checks": [{"name": "Cells", "field": "cells", "op": "<=", "limit": 2_000_000},
                                     {"field": "nonsense", "op": "<=", "limit": 1}]}))
    assert env.led.part == [{"name": "Cells", "field": "cells", "op": "<=", "limit": 2_000_000.0, "measure": None}]
    assert got["builds_rechecked"] == 1 and len(got["refused"]) == 1
    assert env.led.written[1][0]["result"] == "failed" and env.led.written[1][0]["value"] == 3_000_000
    got = asyncio.run(fn(_session(), {"checks": []}))
    assert env.led.part == [] and "Hexera's own limits" in got["note"]
    got = asyncio.run(fn(_session(), {"checks": [{"field": "nonsense", "op": "<=", "limit": 1}]}))
    assert got["refused"] and env.led.part == []


def test_the_build_end_hook_writes_the_measured_facts_and_the_checks(env, monkeypatch):
    import meshpipeline.render.grid_payload as G
    env.led.builds = {5: {"number": 5, "engine": "hexcore", "status": "passed", "job_id": "jj",
                          "facts": {"cells": 900_000}}}
    env.led.part = [{"name": "y+", "field": "y_plus_est_max", "op": "<=", "limit": 1.0},
                    {"name": "Gap", "field": "cad_gap_max_mm", "op": "<=", "limit": 0.05}]
    surface = {"quality_fields": {"summary": {"y_plus_est_max": 0.8, "size_min_mm": 0.4}}}
    made = []

    async def payload(job, db=None):
        return {"surface": surface} if job == "jj" else None

    async def grid(job, *, surface=None, db=None):
        made.append(job)
        return {}
    monkeypatch.setattr(G, "viewer_payload", payload)
    monkeypatch.setattr(G, "stored_grid", grid)
    got = asyncio.run(env.mod.measure_build("s1", "jj"))
    assert got["build"] == 5 and got["facts"] == {"y_plus_est_max": 0.8, "size_min_mm": 0.4}
    assert env.led.builds[5]["facts"] == {"cells": 900_000, "y_plus_est_max": 0.8, "size_min_mm": 0.4}
    assert [c["result"] for c in env.led.written[5]] == ["passed", "not_measured"]
    assert made == ["jj"]
    assert asyncio.run(env.mod.measure_build("s1", "other")) == {}
    # the hook through the registry, from code with no loop running: the async hook runs to its end
    env.led.written.clear()
    env.R.run_hooks("job_end", "jj", "s1")
    assert 5 in env.led.written


def test_numbers_read_as_a_user_reads_them(env):
    f = env.mod.fmt
    assert f("cells", 3_400_000) == "3.4 M"
    assert f("cells", 20_000_000) == "20 M"
    assert f("layer_cover_pct", 97.2) == "97.2 %"
    assert f("first_layer_mm", 0.012) == "0.012 mm"
    assert f("layers", 8) == "8"
    assert f("engine", "hexcore") == "hexcore"
    assert f("cells", None) == "not measured"
