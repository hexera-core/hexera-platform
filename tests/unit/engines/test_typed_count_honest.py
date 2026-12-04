# Responsibility: Verify NOTE-xx: a count typed at the plan step is the count the run plans, the plan step says and the
#       result judges - "finer" with no number never locks a part against it, "finer at the edges" is sized along the
#       part's sharp edges (not the whole part), and the count line never moves away from what was asked without why.
# Boundaries: one L bracket planned for real (gmsh + OCP, skipped without them; nothing is meshed), a faked AI step that
#       refines the stress raisers as the live one does for static stress; the rest pure over data.
from __future__ import annotations

import pytest

from meshpipeline.engines import fea_driver as FD
from meshpipeline.engines import fea_part_sizes as PS
from meshpipeline.engines import fea_plan as P
from meshpipeline.engines import fea_plan_options as PO
from meshpipeline.engines import mesh_requirements as MR


def _whole(quote: str) -> dict:
    """The parts reader's answer for words it tied to the whole single part (what the live reader gave, 3 Dec)."""
    return {"status": "used", "entries": [{"ask": "refine", "parts": ["Part_1"], "quote": quote}], "features": {},
            "parts": [{"id": "Part_1"}]}


def _notes(text: str) -> dict:
    return {"user_notes": [{"id": "n1", "text": text, "source": "chat", "turn": 1}]}


@pytest.fixture(scope="module")
def bracket(tmp_path_factory):
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from tests import fea_fixtures as fx
    from tests.unit.engines.test_fea_driver import _stage

    ws = _stage(fx.audit_l_bracket(), tmp_path_factory.mktemp("typed") / "bracket")
    record, surface, diag = FD.measure_staged(ws)
    spots = [z["id"] for z in P.zones(record) if z["kind"] in ("hole", "fillet", "notch")]
    ai = {"status": "used", "decision": {"analysis": "static", "features": {}, "joints": [],
                                         "zones": {z: {"priority": "refine", "reason": "stress raiser"} for z in spots},
                                         "target_elements": 0, "target_min": 0, "target_max": 0, "target_mode": ""}}
    return record, surface, diag, ai


def _planned(bracket, text: str, part_sizes=None) -> dict:
    record, surface, diag, ai = bracket
    _rec, plan, _f = PO.requirements_plan(record, surface, diag, asked=None, part_sizes=part_sizes, ai=ai,
                                          target=FD.element_target(_notes(text), ai))
    return plan


def test_fine_around_the_edges_about_500k_plans_near_500k_not_fewer_than_before(bracket):
    """The real session, 3 Dec: "fine around all the edges, around 500k cells" planned about 30,000 against about
    57,000 before. Root cause: the words were read as "finer" on the WHOLE single part, its size band held every zone
    (the AI step's refinements raised to the band's low end, so the count FELL) and, every zone being "sized by the
    user", the count moved none of them."""
    record, surface, diag, ai = bracket
    before = FD.choose_plan(record, surface, diag, ai=ai)["estimate"]["elements"]
    plan = _planned(bracket, "I want the mesh to be fine around all the edges, around 500k cells for this",
                    _whole("fine around all the edges"))
    n = plan["estimate"]["elements"]
    assert n > before
    assert abs(n / 500_000 - 1.0) <= 0.10
    assert plan["target"]["asked"] == 500_000 and plan["target"]["hit"] and not plan["target"].get("sizes_first")
    edges = [z for z in plan["zones"] if z["kind"] == "edge"]
    assert edges and all(z.get("relative") for z in edges)


def test_a_count_under_the_edges_cost_eases_the_edges_never_the_parts_own_refinement(bracket):
    """3 Dec, a public bracket: nothing typed planned about 213k; "fine around the edges, about 500k" took every hot spot
    17% coarser to pay for the edges. A typed ask never makes the automatic refinement coarser unless the count is
    under what it alone needs: here the count sits between the plan with nothing typed and the plan with the edges."""
    record, surface, diag, ai = bracket
    nothing = FD.choose_plan(record, surface, diag, ai=ai)
    with_edges = _planned(bracket, "finer at the edges", _whole("finer at the edges"))["estimate"]["elements"]
    n0 = nothing["estimate"]["elements"]
    ask = int(round((n0 + 0.4 * (with_edges - n0)) / 1000.0)) * 1000
    plan = _planned(bracket, f"fine around all the edges, about {ask:,} elements", _whole("fine around all the edges"))
    assert abs(plan["estimate"]["elements"] / ask - 1.0) <= 0.10 and plan["target"]["hit"]
    assert plan["target"]["eased"] > 1.0 and plan["base_size_m"] == pytest.approx(nothing["base_size_m"])
    auto = {z["id"]: float(z["size_m"]) for z in nothing["zones"]}
    for z in plan["zones"]:
        if z["kind"] != "edge":
            assert float(z["size_m"]) == pytest.approx(auto[z["id"]], rel=1e-6), z["id"]     # nothing typed's size
    assert any("eased from half" in w for w in plan["words"])


def test_make_it_fine_about_300k_is_one_ask_the_count(bracket):
    plan = _planned(bracket, "make the mesh fine, like aim for about 300k cells", _whole("make the mesh fine"))
    assert abs(plan["estimate"]["elements"] / 300_000 - 1.0) <= 0.10
    assert plan["target"]["count_sets_how_fine"] == ["make the mesh fine"]


def test_finer_on_the_whole_part_never_lowers_the_count(bracket):
    record, surface, diag, ai = bracket
    before = FD.choose_plan(record, surface, diag, ai=ai)["estimate"]["elements"]
    # before the fix: 49,156 -> 23,485 (the AI step's refinements raised to the band's low end). The estimate of a plan
    # whose base moved may differ by an element or two of noise, never by a share
    assert _planned(bracket, "make the mesh finer", _whole("make the mesh finer"))["estimate"]["elements"] >= 0.999 * before


def test_finer_at_the_edges_alone_is_finer_along_the_sharp_edges_only(bracket):
    record, surface, diag, ai = bracket
    before = FD.choose_plan(record, surface, diag, ai=ai)
    plan = _planned(bracket, "finer at the edges", _whole("finer at the edges"))
    assert plan["base_size_m"] == pytest.approx(before["base_size_m"])        # the whole part is not changed
    assert plan["estimate"]["elements"] > before["estimate"]["elements"]
    on = {}
    for z in before["zones"]:
        for f in z.get("faces") or ():
            on[f] = min(on.get(f, 1.0), float(z["size_m"]))
    for z in (z for z in plan["zones"] if z["kind"] == "edge"):
        there = min([before["base_size_m"], *(on.get(f, 1.0) for f in z["faces"])])
        assert float(z["size_m"]) == pytest.approx(0.5 * there, rel=1e-4)        # half the mesh there
    # the plan shows the size it set at the edges
    (said,) = [w for w in plan["words"] if w.startswith("You asked for finer elements at the edges: the ")]
    finest = min(float(z["size_m"]) for z in plan["zones"] if z["kind"] == "edge") * 1e3
    assert f"meshed at {finest:.3g}" in said and "the rest of the part is unchanged" in said


def test_a_typed_size_still_comes_first_and_is_said():
    sizes = {"Part_1": {"min_m": 0.0025, "max_m": 0.0125, "whole": True, "from": "settings"}}
    kept, gone = P.relative_whole(sizes)
    assert kept == sizes and gone == []
    rel = {"Part_1": {"min_m": 0.001, "max_m": 0.01, "scale": 0.5, "quote": "finer"}}
    assert P.relative_whole(rel) == ({}, ["finer"])


@pytest.mark.parametrize("text,edges", [
    ("fine around all the edges", True), ("finer at the edges please", True), ("refine the sharp edges", True),
    ("make the edges finer", True), ("min edge length 2 mm", False), ("element edge 3 mm", False),
    ("finer at the leading edge", False), ("refine the trailing edges", False), ("finer at the holes", False),
])
def test_edges_are_read_as_a_kind_of_place(text, edges):
    assert PS.names_edges(text) is edges


def test_the_edges_entry_is_never_the_whole_part():
    sec = _whole("fine around all the edges")
    assert PS.sizes_of(sec) == {}
    assert PS.edge_asks(sec) == [{"parts": ["Part_1"], "scale": 0.5, "quote": "fine around all the edges"}]
    # an area found inside the part ("the edges of the holes": the holes) stays the area's ask
    area = {"status": "used", "entries": [{"ask": "refine", "parts": ["Feature_1"], "quote": "the edges of the holes"}],
            "features": {"Feature_1": ["Face_3"]}, "parts": [{"id": "Feature_1", "feature": True}]}
    assert PS.edge_asks(area) == [] and "Feature_1" in PS.sizes_of(area)


@pytest.mark.parametrize("text,value,mode", [
    ("around 500k cells for this", 500_000, "about"), ("500,000 elements", 500_000, "about"),
    ("half a million cells", 500_000, "about"), ("a quarter of a million elements", 250_000, "about"),
    ("keep it under 2 million cells", 2_000_000, "at_most"), ("at least 1.5M elements", 1_500_000, "at_least"),
])
def test_the_run_plans_the_count_the_chat_read(text, value, mode):
    got = FD.element_target(_notes(text), None)
    assert got["elements"] == value and got["mode"] == mode and got["source"] == "notes"
    # ...even when the AI step read another number, or none
    other = {"status": "used", "decision": {"target_elements": 30_000, "target_mode": "about"}}
    assert FD.element_target(_notes(text), other)["elements"] == value


def test_a_range_is_still_the_ai_steps():
    ai = {"status": "used", "decision": {"target_elements": 1_100_000, "target_mode": "range", "target_min": 700_000,
                                         "target_max": 1_500_000}}
    assert FD.element_target(_notes("700k-1.5M elements"), ai)["mode"] == "range"


def test_the_result_says_not_met_for_a_count_far_off():
    req = {"cells": {"target": 500_000}}
    far = MR.elements_row("cells:target", req, 28_180, "solid")
    # NOTE-new6: the one count rule words a far-off count as "N of the M asked"
    assert far["met"] is False and far["delivered"] == "28,180 elements of the 500,000 asked"
    assert MR.elements_row("cells:target", req, 470_000, "solid")["met"] is True
    assert "not fully met" in MR.line({"asked": "about 500,000 elements", **far})


def test_one_band_judges_a_count_reached_everywhere():
    """Lab, 3 Dec: 451,905 built for about 500k - the re-aim (within 10% either way) called it reached, the old plan
    line and result row (500k / 1.1 = 454,545) called it missed. One band now: within 15% either way (NOTE-new6)."""
    from meshpipeline.agents.intake import plan_talk as PT
    t = {"asked": 500_000, "mode": "about"}
    assert FD.reaim_factor({"target": t, "estimate": {"elements": 488_798}}, {"cells": 451_905, "valid": True}) is None
    assert P.count_line(t, 488_798, 451_905).endswith("built 451,905.")
    assert MR.elements_row("cells:target", {"cells": {"target": 500_000}}, 451_905, "solid")["met"] is True
    assert PT.count_reached(t, 451_905)
    # NOTE-new6: the band is 15%, so 449,000 is reached now; 420,000 is not
    assert PT.count_reached(t, 449_000) and not PT.count_reached(t, 420_000)
    assert "not reached" in P.count_line(t, 488_798, 420_000)


def test_a_shell_count_missed_is_said_not_met_with_its_own_tolerance():
    from meshpipeline.engines import shell_plan as SP
    far = SP.count_words({"asked": 500_000, "mode": "about", "built": 28_180, "held": True, "scale": 0.4})
    # NOTE-new6: one count band (15%) on every route
    assert far.startswith("Not met: you asked for about 500,000 elements and the mesh has 28,180 (within 15% counts "
                          "as met).") and "Sized to" not in far
    assert SP.count_words({"asked": 50_000, "mode": "about", "built": 48_200}).startswith("Sized to the 50,000")
    # NOTE-new6: shell and solid share the one band, so the two lines never disagree
    req = {"cells": {"target": 100_000}}
    assert MR.elements_row("cells:target", req, 80_000, "shell")["met"] is False
    assert MR.elements_row("cells:target", req, 80_000, "solid")["met"] is False
    assert MR.elements_row("cells:target", req, 86_000, "shell")["met"] is True
    assert MR.elements_row("cells:target", req, 86_000, "solid")["met"] is True


def test_a_cfd_count_missed_says_how_far_counts_as_met():
    from meshpipeline.engines import cfd_requirements as CR
    req = {"cells": {"target": 2_000_000}}
    far = CR._count_row("cells:target", req, 600_000, {"status": "applied"})
    # NOTE-new6: the one count rule words a far-off count as "N of the M asked"
    assert far["met"] is False and far["delivered"] == "600,000 cells of the 2,000,000 asked"
    assert CR._count_row("cells:target", req, 1_900_000, {"status": "applied"})["delivered"] == "the mesh has 1,900,000 cells"


def test_the_count_the_chat_said_is_the_reading_every_route_takes():
    sec = MR.with_typed_count(MR.section("none"), _notes("around 2 million cells please"))
    req = MR.requirements_of(sec)
    assert req["cells"] == {"target": 2_000_000, "ceiling": None, "floor": None}
    assert [r["field"] for r in req["rows"]] == ["cells:target"] and req["rows"][0]["from"] == "notes"
    # the model read another number, or the team's settings hold one: the typed count replaces it
    old = {**MR.empty(), "cells": {"target": None, "ceiling": 8_000_000, "floor": None},
           "rows": [{"id": "s1", "field": "cells:ceiling", "from": "settings", "asked": "at most 8 million cells"}]}
    got = MR.requirements_of(MR.with_typed_count(MR.section("used", requirements=old), _notes("about 2M cells")))
    assert got["cells"]["ceiling"] is None and got["cells"]["target"] == 2_000_000
    # nothing typed: the section as it was
    none = MR.section("none")
    assert MR.with_typed_count(none, _notes("finer at the wing")) == none


@pytest.mark.parametrize("quote,nothing", [
    ("I want the mesh to be", True), ("for this mesh", True), ("I want the mesh to be fine", False),
    ("make the mesh finer", False), ("more elements", False), ("the mesh at 2 mm", False),
])
def test_a_sentence_opening_is_never_told_as_a_request_not_applied(quote, nothing):
    assert MR.asks_nothing(quote) is nothing
