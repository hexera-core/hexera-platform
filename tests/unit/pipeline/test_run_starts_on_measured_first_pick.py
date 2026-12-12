# Responsibility: Verify CHAT-N7 part 2 - the net at the run (dev, 12 Dec, job d36ce66f, the yacht as external CFD: the
#       plan suggested the snapped cube mesh, Proceed pinned it as suggested_confirmed, and the run's own measured
#       ranking put hex core first by ENG-13 - the run stayed on the suggestion). Before the first attempt the system's
#       own suggestion moves to a measured first pick by a declared first-pick rule (ENG-12/13/16) and says so in one
#       plain line, on the run's line and in the result; a typed engine (ENG-6) is never moved; a ranking by score
#       (ENG-2/3/4), an unmeasured ranking, an engine that does not admit the request, or a wrap switched off move
#       nothing.
# Boundaries: the publishing, the able engines and the wrap switch stubbed; the ranking is engines/fitness's.
from __future__ import annotations

import asyncio

import pytest

from meshpipeline.contracts import decision_record as dr

LADDER = {"order": ["bodyfit", "snappy", "cfmesh", "gmsh"], "order_recommended": "bodyfit", "order_rule": "ENG-13",
          "order_source": "measured", "approved": "snappy",
          "order_reasons": {"bodyfit": "first as the pick for a file that is not one clean closed solid"}}


def _state(source: str, **ladder) -> dict:
    return {"job_id": "j-n7", "purpose": "external_cfd", "engine": "snappy", "engine_source": source,
            "engine_ladder": {**LADDER, **ladder}}


@pytest.fixture
def ES(monkeypatch):
    from meshpipeline.application import loose_surface as LS
    from meshpipeline.pipeline import engine_fallback as lad
    from meshpipeline.pipeline import engine_select as es
    said: list[str] = []

    async def _pub(_job, text, _op):
        said.append(text)
    monkeypatch.setattr(es, "_publish", _pub)
    monkeypatch.setattr(lad, "able_engines", lambda *_a, **_k: ["bodyfit", "snappy", "cfmesh", "gmsh"])
    monkeypatch.setattr(LS, "wrap_on", lambda: True)
    es.said = said
    return es


def test_the_systems_suggestion_moves_to_the_measured_first_pick_and_says_so(ES):
    up = asyncio.run(ES.engine_first_pick(_state("suggested_confirmed"), "snappy"))
    assert up["engine"] == "bodyfit" and up["engine_params"] is not None
    moved = up["engine_ladder"]["first_pick"]
    assert moved["from"] == "snappy" and moved["to"] == "bodyfit" and moved["rule"] == "ENG-13"
    assert up["engine_ladder"]["order"] == LADDER["order"] and up["engine_ladder"]["approved"] == "snappy"
    words = moved["words"]
    assert words == ("Hex core first, not the snapped cube mesh the plan named: the file is not one closed solid, so "
                     "it is wrapped into one clean wall and meshed on it."), words
    assert "ENG-" not in words and ES.said == [words]                    # the run's line, no rule id on screen
    entry = [e for e in dr.cited_for("j-n7") if e["stage"] == dr.STAGE_FIRST_PICK][-1]
    assert entry["value"] == "bodyfit" and entry["rule"] == "ENG-13" and dr.replay([entry]) == []
    # ...and the result says the same line
    from types import SimpleNamespace

    from meshpipeline.application.final_result import first_pick_line
    assert first_pick_line(SimpleNamespace(engine_ladder=up["engine_ladder"])) == words
    assert first_pick_line(SimpleNamespace(engine_ladder=LADDER)) == ""


def test_a_typed_engine_is_never_moved(ES):
    assert asyncio.run(ES.engine_first_pick(_state("user_direct"), "snappy")) == {}
    assert dr.first_pick({"engine_source": "user_direct", "pinned": "snappy", "recommended": "bodyfit",
                          "recommended_rule": "ENG-13", "measured": True, "able": True, "wrap_on": True}) == \
        ("snappy", "ENG-6")
    assert asyncio.run(ES.engine_first_pick({**_state("suggested_confirmed"), "user_dispute": True}, "snappy")) == {}


@pytest.mark.parametrize("ladder", [
    {"order_rule": "ENG-4"},                      # ranked on its record: a score, not a declared first pick
    {"order_rule": "ENG-2"},
    {"order_source": "flow"},                     # nothing measured
    {"order_recommended": "snappy"},              # the suggestion is the first pick
    {"order_recommended": "netgen"},              # not among the engines that admit the request
])
def test_nothing_moves_without_a_measured_first_pick_by_a_declared_rule(ES, ladder):
    assert asyncio.run(ES.engine_first_pick(_state("suggested_confirmed", **ladder), "snappy")) == {}


def test_a_wrap_first_pick_waits_for_the_wrap_to_be_on(ES, monkeypatch):
    from meshpipeline.application import loose_surface as LS
    monkeypatch.setattr(LS, "wrap_on", lambda: False)
    assert asyncio.run(ES.engine_first_pick(_state("suggested_confirmed"), "snappy")) == {}
    # a clean CAD solid's first pick (ENG-12) does not wrap: it moves with the wrap off too
    up = asyncio.run(ES.engine_first_pick(_state("suggested_confirmed", order_rule="ENG-12"), "snappy"))
    assert up["engine"] == "bodyfit" and "one closed CAD solid" in up["engine_ladder"]["first_pick"]["words"]


def test_the_pinned_run_starts_on_the_first_pick_before_the_asks_are_read(ES, monkeypatch):
    seen: list[str] = []

    async def _seed(state, engine):
        return {}

    async def _asks(state, engine):
        seen.append(engine)
        return {}
    monkeypatch.setattr(ES, "_measured_ladder", _seed)
    monkeypatch.setattr(ES, "engine_for_asks", _asks)
    monkeypatch.setattr(ES, "_log_selection", lambda *_a, **_k: None)
    up = asyncio.run(ES.node_engine_select(_state("suggested_confirmed")))
    assert up["engine"] == "bodyfit" and up["engine_ladder"]["first_pick"]["to"] == "bodyfit" and seen == ["bodyfit"]
    seen.clear()
    assert asyncio.run(ES.node_engine_select(_state("user_direct"))) == {} and seen == ["snappy"]
