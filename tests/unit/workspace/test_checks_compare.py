# Responsibility: Verify Opus's checks and comparisons (engineer/ws_tools/checks_compare): compare_builds lists exactly
#   the settings that changed, its card's numbers are each build's facts, its pictures share one camera; set_checks
#   stores the part's list and re-checks every build; the build-end hook writes the measured facts and the checks.
from __future__ import annotations

import asyncio
import base64
import importlib
import sys
import types

import numpy as np
import pytest

MOD = "meshpipeline.engineer.ws_tools.checks_compare"


class _Registry(types.ModuleType):
    def __init__(self):
        super().__init__("meshpipeline.engineer.ws_registry")
        self.tools, self.hooks, self.prompts, self.cards = {}, {}, [], []

    def tool(self, spec, *, lists=("talk",), roles=("lead",)):
        def deco(fn):
            self.tools[spec["function"]["name"]] = (spec, lists, roles, fn)
            return fn
        return deco

    def hook(self, name):
        def deco(fn):
            self.hooks.setdefault(name, []).append(fn)
            return fn
        return deco

    def prompt(self, text, *, roles=("lead",)):
        self.prompts.append(text)

    def emit_card(self, sid, card):
        self.cards.append((sid, card))


class _Ledger(types.ModuleType):
    def __init__(self):
        super().__init__("meshpipeline.application.build_ledger")
        self.builds: dict[int, dict] = {}
        self.part: list[dict] = []
        self.written: dict[int, list] = {}

    def get_build(self, sid, n):
        return self.builds.get(int(n))

    def list_builds(self, sid, *, study_id=None):
        return list(self.builds.values())

    def add_facts(self, sid, n, facts):
        self.builds[int(n)]["facts"].update(facts)

    def set_checks(self, sid, n, checks):
        self.written[int(n)] = [c if isinstance(c, dict) else c.model_dump() for c in checks]

    def part_checks(self, sid):
        return list(self.part)

    def set_part_checks(self, sid, checks):
        self.part = list(checks)


@pytest.fixture
def env(monkeypatch):
    reg, led = _Registry(), _Ledger()
    import meshpipeline.application as app
    import meshpipeline.engineer as eng
    monkeypatch.setitem(sys.modules, "meshpipeline.engineer.ws_registry", reg)
    monkeypatch.setattr(eng, "ws_registry", reg, raising=False)
    monkeypatch.setitem(sys.modules, "meshpipeline.application.build_ledger", led)
    monkeypatch.setattr(app, "build_ledger", led, raising=False)
    monkeypatch.delitem(sys.modules, MOD, raising=False)
    mod = importlib.import_module(MOD)
    yield types.SimpleNamespace(reg=reg, led=led, mod=mod)
    sys.modules.pop(MOD, None)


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
    spec, lists, roles, _fn = env.reg.tools["set_checks"]
    assert "running" in lists and roles == ("lead",)
    spec, lists, roles, _fn = env.reg.tools["compare_builds"]
    assert spec["function"]["parameters"]["required"] == ["numbers"]
    assert set(env.reg.hooks) == {"job_end", "after_build"}
    assert "y+ estimate" in env.reg.prompts[0]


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
    sid, card = env.reg.cards[-1]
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
    try:
        from meshpipeline.contracts.workspace import Card
    except ImportError:   # the seam's models, when this branch has them
        Card = None
    if Card is not None and "pictures" in Card.model_fields:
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
    assert env.reg.cards == []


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
    result, urls, _flag = got
    assert len(urls) == 2 and all(u.startswith("data:image/png;base64,") for u in urls)
    assert result["pictures"] == ["#2, the top view", "#4, the top view"]
    assert "size from 0.5 to 2" in result["pictures_colour"]
    # the card links each stored picture, one per build, under one name
    assert sorted(stored) == [("j2", "n2_4-size-top"), ("j4", "n2_4-size-top")]
    assert env.reg.cards[-1][1]["pictures"] == [
        {"url": "/api/v1/parts/s1/builds/2/compare/n2_4-size-top.png", "caption": "Build #2"},
        {"url": "/api/v1/parts/s1/builds/4/compare/n2_4-size-top.png", "caption": "Build #4"}]
    assert G.PICTURE_NAME.match("n2_4-size-top") and not G.PICTURE_NAME.match("../x")
    pngs, _info = env.mod.pictures([surfaces["j2"], surfaces["j2"]], camera="iso")
    assert pngs[0] == pngs[1]                                   # same surface, same camera: the same picture


def test_set_checks_stores_the_list_and_rechecks_every_build(env):
    env.led.builds = {1: {"number": 1, "engine": "hexcore", "status": "passed", "facts": {"cells": 3_000_000}},
                      2: {"number": 2, "engine": "hexcore", "status": "building", "facts": {}}}
    _spec, _l, _r, fn = env.reg.tools["set_checks"]
    got = fn(_session(), {"checks": [{"name": "Cells", "field": "cells", "op": "<=", "limit": 2_000_000},
                                     {"field": "nonsense", "op": "<=", "limit": 1}]})
    assert env.led.part == [{"name": "Cells", "field": "cells", "op": "<=", "limit": 2_000_000.0, "measure": None}]
    assert got["builds_rechecked"] == 1 and len(got["refused"]) == 1
    assert env.led.written[1][0]["result"] == "failed" and env.led.written[1][0]["value"] == 3_000_000
    got = fn(_session(), {"checks": []})
    assert env.led.part == [] and "Hexera's own limits" in got["note"]
    got = fn(_session(), {"checks": [{"field": "nonsense", "op": "<=", "limit": 1}]})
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
    # the hook itself, from code with no loop running
    env.led.written.clear()
    env.reg.hooks["job_end"][0]("jj", "s1")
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
