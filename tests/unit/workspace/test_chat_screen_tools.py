# Responsibility: Verify Opus's screen tools (spec F2, F8): "show me the worst build" gives exactly one build card whose
#   rows equal the ledger's facts and one view command; a card never carries a number missing from the record; show
#   and plot refuse what the record does not hold; the numbers are said in the chat's words.
# Boundaries: the real seam with the in-memory ledger (test_chat_fakes); no model, no store beyond the in-memory one.
from __future__ import annotations

import re

import pytest
from tests.unit.workspace.test_chat_fakes import B6, B14, BUILDS, Session, install


@pytest.fixture
def screen(monkeypatch):
    return install(monkeypatch)


def _call(reg, name, args, session=None):
    return reg.tools[name]["fn"](session or Session(), args)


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
    assert _call(reg, "plot", {"kind": "histogram", "x": "scaled_jacobian", "builds": [6, 14]})["refused"]
    assert _call(reg, "plot", {"kind": "histogram", "x": "scaled_jacobian", "builds": [14]})["shown"]


def test_the_three_tools_are_the_leads_and_allowed_while_a_run_goes(screen):
    reg, _, _ = screen
    assert set(reg.tools) == {"show", "show_card", "plot"}
    for t in reg.tools.values():
        assert t["roles"] == frozenset({"lead"}) and "running" in t["lists"] and "talk" in t["lists"]
    assert reg.prompts and reg.prompts[0].startswith("SHOWING THINGS")
    assert {"turn_context", "between_calls", "card_emitted", "turn_end"} <= set(reg.hooks)
