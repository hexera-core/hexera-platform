# Responsibility: Verify Opus's screen tools (spec F2, F8): "show me the worst build" gives exactly one build card whose
#   rows equal the ledger's facts and one view command; a card never carries a number missing from the record; show
#   and plot refuse what the record does not hold; the numbers are said in the chat's words.
# Boundaries: the real seam with the in-memory ledger (test_chat_fakes); no model, no store beyond the in-memory one.
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest
from tests.unit.workspace.test_chat_fakes import B6, B14, BUILDS, Session, install


@pytest.fixture
def screen(monkeypatch):
    return install(monkeypatch)


def _call(reg, name, args, session=None):
    got = reg.tools[name]["fn"](session or Session(), args)
    return asyncio.run(got) if asyncio.iscoroutine(got) else got


def _opus(reg, calls, session=None):
    """A fake Opus: the tool calls it makes, in order, through the registered handlers; their results."""
    return [_call(reg, n, a, session) for n, a in calls]


def test_show_me_the_worst_build_gives_one_build_card_from_the_record_and_one_view(screen):
    reg, led, mod = screen
    from meshpipeline.application import chat_extras as CX
    CX.begin_turn("S1", "k1")
    # Opus read the builds (look_builds, package 00) and picked #6, the lowest worst shape: its choice, not code's
    got = _opus(reg, [("show_card", {"kind": "build", "ref": 6, "rows": ["worst_shape", "cells", "layer_cover_pct",
                                                                           "seconds"]}),
                      ("show", {"window": "viewer", "builds": [6], "colour_by": "scaled_jacobian"})])
    CX.end_turn("S1", "k1")
    assert len(reg.cards) == 1 and len(reg.views) == 1
    card = reg.cards[0][1]
    assert card["kind"] == "build" and card["ref"] == 6 and card["title"] == "Build #6 · Notes"
    assert card["rows"] == [["Worst shape", "0.08 (limit 0.10)", "failed"], ["Cells", "8.1 M"], ["Time", "11 min"]]
    assert got[0]["not_in_record"] == ["layer_cover_pct"]            # never measured: left out, said back to Opus
    assert card["more"] == 2                                         # base size and growth, not shown
    assert reg.views[0] == ("S1", {"window": "viewer", "builds": [6], "colour_by": "scaled_jacobian", "range": None,
                                   "parts": None, "camera": None, "step": None})
    # the card is in the turn's history
    assert CX.for_reply("S1", "k1")["cards"] == [card]


def _numbers(text):
    return [float(x) for x in re.findall(r"\d+(?:\.\d+)?", text)]


@pytest.mark.parametrize("build", BUILDS, ids=lambda b: f"#{b['number']}")
def test_a_card_never_carries_a_number_missing_from_the_record(screen, build):
    reg, _, mod = screen
    every = list(mod.LABELS) + ["made_up_number", "y_plus_est"]
    got = _call(reg, "show_card", {"kind": "build", "ref": build["number"], "rows": every})
    if build["status"] == "building":
        assert "refused" in got and not reg.cards
        return
    card = reg.cards[-1][1]
    held = dict(build["facts"])
    held.update(seconds=build["seconds"], fails=build["fails"], engine=build["engine"])
    for label_, value, *rest in card["rows"]:
        key = next(k for k in every if mod.label(k) == label_)
        assert key in held, f"{label_} is not in the record of #{build['number']}"
        limits = [c["limit"] for c in build["checks"] if c["field"] == key]
        # every number on the row is the record's value or its check's limit, as formatted from them
        allowed = {mod.fmt(key, held[key])} | {mod.fmt(key, x) for x in limits}
        for part in re.split(r" \(limit |\)", value):
            if part:
                assert part in allowed, (label_, value)
    assert "made_up_number" in got["not_in_record"]
    assert not any(r[1] in ("", "-", "0 ") for r in card["rows"])


def test_numbers_are_said_in_the_chats_words(screen):
    _, _, mod = screen
    assert mod.fmt("cells", 3400000) == "3.4 M"
    assert mod.fmt("cells", 41200) == "41.2 k"
    assert mod.fmt("cells", 812) == "812"
    assert mod.fmt("worst_shape", 0.23) == "0.23" and mod.fmt("worst_shape", 0.1) == "0.10"
    assert mod.fmt("base_size_mm", 4.0) == "4 mm" and mod.fmt("first_layer_mm", 0.012) == "0.012 mm"
    assert mod.fmt("layer_cover_pct", 97.2) == "97.2 %"
    assert mod.fmt("seconds", 689) == "11 min" and mod.fmt("seconds", 48) == "48 s"
    assert mod.fmt("seconds", 4200) == "1 h 10 min"
    assert mod.fmt("growth", 1.2) == "1.2"
    assert mod.fmt("cells", None) is None and mod.fmt("cells", True) is None
    # "y+ estimate", never "y+" alone, for the value from the flow speed
    assert "y+ estimate" in mod.label("y_plus_est_max") and "y+ estimate" in mod.label("y_plus_est")


def test_a_step_card_carries_the_steps_own_time_then_the_rows_picked(screen):
    reg, _, _ = screen
    _call(reg, "show_card", {"kind": "step", "ref": 14, "step": "boundary layers",
                             "rows": ["layers", "first_layer_mm", "layer_cover_pct"]})
    card = reg.cards[-1][1]
    assert card["kind"] == "step" and card["ref"] == 14 and card["title"] == "Build #14 · Boundary layers"
    assert card["rows"] == [["Time", "4 min"], ["Layers", "8"], ["First layer", "0.012 mm"],
                            ["Layer cover", "97.2 %"]]
    got = _call(reg, "show_card", {"kind": "step", "ref": 14, "step": "Polishing", "rows": ["cells"]})
    assert got["refused"] and "Boundary layers" in got["steps"]


def test_show_card_refuses_a_build_not_in_the_record_and_rows_none_of_which_it_holds(screen):
    reg, _, _ = screen
    assert "no build #99" in _call(reg, "show_card", {"kind": "build", "ref": 99, "rows": ["cells"]})["refused"]
    got = _call(reg, "show_card", {"kind": "build", "ref": 6, "rows": ["layer_cover_pct"]})
    assert got["refused"] and got["measured"] == sorted(B6["facts"])
    assert not reg.cards


def test_a_passed_build_offers_outputs_and_the_viewer(screen):
    reg, _, _ = screen
    _call(reg, "show_card", {"kind": "build", "ref": 14, "rows": ["cells", "worst_shape"]})
    card = reg.cards[-1][1]
    assert card["buttons"] == ["open_outputs", "show_in_viewer"]
    assert card["rows"] == [["Cells", "3.4 M (limit 20 M)"], ["Worst shape", "0.23 (limit 0.10)"]]
    assert card["more"] == len(B14["facts"]) - 2


def test_show_refuses_what_the_record_does_not_hold(screen):
    reg, _, _ = screen
    assert "#99" in _call(reg, "show", {"window": "viewer", "builds": [99]})["refused"]
    assert _call(reg, "show", {"window": "compare", "builds": [6]})["refused"]
    assert _call(reg, "show", {"window": "viewer", "builds": [6], "range": [1.5, 0]})["refused"]
    assert _call(reg, "show", {"window": "elsewhere"})["refused"]
    assert not reg.views
    got = _call(reg, "show", {"window": "compare", "builds": [6, 14], "colour_by": "y_plus_est", "range": [0, 1.5],
                              "parts": ["Wing"]})
    assert got["shown"] == reg.views[-1][1] == {"window": "compare", "builds": [6, 14], "colour_by": "y_plus_est",
                                                "range": [0.0, 1.5], "parts": ["Wing"], "camera": None, "step": None}


def test_plot_opens_the_plot_window_on_its_spec_with_a_card_from_the_record(screen):
    reg, _, _ = screen
    got = _call(reg, "plot", {"kind": "scatter", "x": "base_size_mm", "y": "worst_shape", "colour_by": "growth"})
    spec = {"kind": "scatter", "x": "base_size_mm", "y": "worst_shape", "colour_by": "growth", "lines_by": None,
            "builds": [], "checks": True}
    assert got["shown"] == spec
    assert reg.views[-1][1]["window"] == "plot" and reg.views[-1][1]["plot"] == spec
    card = reg.cards[-1][1]
    assert card == {"kind": "plot", "ref": None, "title": "Worst shape against Base size",
                    "rows": [["Builds", str(len(BUILDS))], ["Colour", "Growth"]], "more": 0, "buttons": []}
    assert "not measured" in _call(reg, "plot", {"kind": "scatter", "x": "base_size_mm", "y": "lift"})["refused"]
    assert "needs x and y" in _call(reg, "plot", {"kind": "scatter", "y": "worst_shape"})["refused"]


@pytest.fixture
def spreads(monkeypatch):
    """The builds' spreads: #6 and #14 measured (the contract's example), #9 a mesh with none."""
    from meshpipeline.application import build_spreads as BS
    one = json.loads((Path(__file__).parents[2] / "fixtures" / "workspace" / "spreads.json").read_text())

    async def of(build):
        n = build["number"]
        if n == 9:
            return {"build": 9, "default": None, "measures": [], "note": "Build #9 has no mesh to plot."}
        got = {**one, "build": n}
        if n == 6:                     # an older mesh: its shape, with two elements past the limit, and no size step
            got["measures"] = [{**m, "past": 2} if m["measure"] == "scaled_jacobian" else m for m in one["measures"]
                               if m["measure"] != "size_step"]
        return got
    monkeypatch.setattr(BS, "spreads_for", of)
    return one


def test_one_mesh_is_plotted_by_words_with_its_counts_on_the_card(screen, spreads):
    reg, _, _ = screen
    got = _call(reg, "plot", {"kind": "histogram", "builds": [14]})
    assert got["shown"]["measure"] == "scaled_jacobian" and got["shown"]["builds"] == [14]
    assert reg.views[-1][1]["plot"] == got["shown"] and reg.views[-1][1]["window"] == "plot"
    card = reg.cards[-1][1]
    assert card["title"] == "Element shape \u00b7 build #14" and card["ref"] == [14]
    assert card["rows"] == [["#14", "6,785 elements, none past limit 0.10"]]
    assert got["measures"]["size_step"] == "Growth between neighbours"        # what it may change to, by its name
    # "show me the element size instead": no limit on it, so none is said
    got = _call(reg, "plot", {"kind": "histogram", "measure": "size", "builds": [14]})
    assert reg.cards[-1][1]["title"] == "Element size \u00b7 build #14"
    assert reg.cards[-1][1]["rows"] == [["#14", "6,785 elements"]]


def test_two_meshes_lie_over_each_other_and_none_named_means_the_newest(screen, spreads):
    reg, _, _ = screen
    _call(reg, "plot", {"kind": "histogram", "builds": [14, 6]})
    card = reg.cards[-1][1]
    assert card["title"] == "Element shape \u00b7 builds #6 and #14"
    assert card["rows"][0] == ["#6", "6,785 elements, 2 past limit 0.10"]
    # the newest two are #9 and #14 (#15 still builds): the one with nothing measured is said back to Opus
    got = _call(reg, "plot", {"kind": "histogram"})
    assert got["shown"]["builds"] == [] and got["not_measured_on"] == ["#9"] and reg.cards[-1][1]["ref"] == [14]
    # a measure one of them never had
    assert _call(reg, "plot", {"kind": "histogram", "measure": "size_step", "builds": [6, 14]})["not_measured_on"] == ["#6"]


def test_a_number_the_mesh_does_not_have_is_refused_with_the_ones_it_has(screen, spreads):
    reg, _, _ = screen
    n = len(reg.cards)
    got = _call(reg, "plot", {"kind": "histogram", "measure": "skewness", "builds": [14]})
    assert got["refused"] == "skewness was not measured on #14" and got["measures"]["max_dihedral"] == "Largest angle"
    assert _call(reg, "plot", {"kind": "histogram", "builds": [9]})["refused"] == "Build #9 has no mesh to plot."
    assert len(reg.cards) == n


def test_an_unreachable_store_is_said_and_never_ends_the_turn(screen, monkeypatch):
    from meshpipeline.application import build_spreads as BS
    reg, _, _ = screen

    async def down(build):
        raise ConnectionError("store")
    monkeypatch.setattr(BS, "spreads_for", down)
    assert "not reachable" in _call(reg, "plot", {"kind": "histogram", "builds": [14]})["refused"]


def test_the_three_tools_are_the_leads_and_allowed_while_a_run_goes(screen):
    reg, _, _ = screen
    assert set(reg.tools) == {"show", "show_card", "plot"}
    for t in reg.tools.values():
        assert t["roles"] == frozenset({"lead"}) and "running" in t["lists"] and "talk" in t["lists"]
    assert reg.prompts and reg.prompts[0].startswith("SHOWING THINGS")
    assert {"turn_context", "between_calls", "card_emitted", "turn_end"} <= set(reg.hooks)
