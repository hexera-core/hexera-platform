# Responsibility: Verify, on REAL hex-route results the worker's own code makes end to end (tests/hex_route_case.py),
#                 that every solid row past a limit carries its count and the measure the view goes to it with; that
#                 the count is ONE number of ALL the elements - the row, the card's spread, the quality record and the
#                 builder's record - never of the skin the viewer draws; that the sign-off report names the mesh as the
#                 solid mesh it is, fills its "Past the limit" column, ends no sentence at a colon and has no build line
#                 when the build is not known; and that the closing message says each row's count.
# Boundaries: made-up parts meshed by engines/model_route; nothing in the payloads is written by hand. NO COUNT IS
#             PINNED: how many elements a part gets, and how many of them are past a limit, is the mesher's to change
#             (13 Dec: PLAN-hex28 took the plate from 1,153 hexahedra and three rows past to 1,036 and one). Every
#             number is read from the delivered deck or the run's own records and compared across the screens. Rows
#             past a limit are REQUIRED only on the "foot" part, where the geometry and the asked size force them.
from __future__ import annotations

import base64
import json
import re

import numpy as np
import pytest

pytest.importorskip("gmsh")
pytest.importorskip("OCP")

FORCED = ("the foot part has no row past a limit: its 1.5 mm foot asked at 12 mm must leave the edge-ratio row past "
          "(tests/hex_route_case.py). If the product now meshes such a foot finer than the size asked, give these "
          "tests another part whose geometry forces a row past - do not pin a count.")


@pytest.fixture(scope="module")
def plate(tmp_path_factory):
    from tests.hex_route_case import hex_result
    ws = tmp_path_factory.mktemp("plate6")
    rec, surf = hex_result(ws, size_mm=6.0)
    return ws, rec, surf


@pytest.fixture(scope="module")
def foot(tmp_path_factory):
    from tests.hex_route_case import FOOT_SIZE_MM, hex_result
    ws = tmp_path_factory.mktemp("foot")
    rec, surf = hex_result(ws, size_mm=FOOT_SIZE_MM, part="foot")
    return ws, rec, surf


@pytest.fixture(scope="module")
def mixed(tmp_path_factory):
    from tests.hex_route_case import hex_result
    ws = tmp_path_factory.mktemp("mixed")
    rec, surf = hex_result(ws, size_mm=6.0, mm_per_unit=0.02)
    return ws, rec, surf


def _past_rows(surf):
    return [r for r in surf["fea"]["check"]["rows"] if r.get("ok") is False and not r.get("told")]


def _values(surf, metric):
    return np.concatenate([np.frombuffer(base64.b64decode(p[f"{metric}_b64"]), dtype="<f4")
                           for p in surf["quality_fields"]["patches"].values()])


@pytest.mark.parametrize("case", ["plate", "foot", "mixed"])
def test_the_result_counts_the_elements_the_delivered_deck_holds(case, request):
    from tests.hex_route_case import deck_kinds
    ws, rec, surf = request.getfixturevalue(case)
    kinds = deck_kinds(ws)
    # the record and the screen count what the user is given - every solid element, never the skin the viewer draws
    assert kinds and rec["solid_quality"]["by_kind"] == kinds
    assert surf["fea"]["shell"]["solid_elements"] == sum(kinds.values())
    if set(kinds) == {"CHEXA"}:
        assert surf["fea"]["noun"] == "hexahedra"


def test_the_foot_part_has_a_row_past_its_limit_by_construction(foot):
    _ws, _rec, surf = foot
    rows = {r["key"]: r for r in _past_rows(surf)}
    assert "solid_aspect" in rows, FORCED
    # on some of its elements and not on others: the view has elements to outline and elements to dim
    assert 0 < rows["solid_aspect"]["past_count"] < rows["solid_aspect"]["past_of"], rows["solid_aspect"]


@pytest.mark.parametrize("case", ["plate", "foot", "mixed"])
def test_every_row_past_a_limit_has_its_count_and_the_measure_that_goes_to_it(case, request):
    _ws, rec, surf = request.getfixturevalue(case)
    metrics = surf["quality_fields"]["metrics"]
    rows = _past_rows(surf)
    assert rows or case != "foot", FORCED
    for r in rows:
        # the count is the row's own, and the view has the measure that reads it at the same limit
        assert isinstance(r.get("past_count"), int) and r["past_count"] == r["past"] > 0, r
        m = metrics[r["metric"]]
        assert m["limit"] == pytest.approx(r["limit"]), (r, m)
        sp = m["spread"]
        # ONE NUMBER, OF ALL THE ELEMENTS: the card's spread counts every element the figure is read on - never the
        # skin's faces ("surface face"), never a part of the mesh
        assert sp["noun"] == "element" and "measured_on" not in sp, sp
        assert sp["past"] == r["past_count"] and sp["n"] == r["past_of"], (r, sp)
        assert m["n_over"] == r["past_count"]
        # the elements to outline and ring: each past one placed (the spread keeps up to 500), skin faces coloured
        assert len(sp["worst"]) == min(r["past_count"], 500)
        lim, low = m["limit"], bool(m.get("low"))
        v = _values(surf, r["metric"])
        assert np.count_nonzero(v < lim if low else v > lim) > 0, r["key"]


@pytest.mark.parametrize("case", ["plate", "foot"])
def test_the_count_is_one_number_everywhere(case, request):
    from tests.hex_route_case import deck_kinds
    ws, rec, surf = request.getfixturevalue(case)
    kinds = deck_kinds(ws)
    total = sum(kinds.values())
    q = json.loads((ws / "quality.json").read_text())
    figs = q["solid_quality"]["figures"]
    rows = _past_rows(surf)
    assert rows or case != "foot", FORCED
    for row in rows:
        if not row["key"].startswith("solid_"):
            continue
        fig = figs[row["key"][len("solid_"):]]
        sp = surf["quality_fields"]["metrics"][row["metric"]]["spread"]
        # the quality record, the row, the card - and all of them of the elements the measure is read on
        assert fig["past"] == row["past_count"] == sp["past"]
        assert fig["of"] == row["past_of"] == sp["n"] <= total
        if set(kinds) == {"CHEXA"}:
            # a mesh of hexahedra only: every one of these measures is read on every element the deck holds
            assert fig["of"] == total == surf["fea"]["shell"]["solid_elements"]
    # the builder's own record counts the elements past ANY limit, each once: the quality record's same number
    outcome = json.loads((ws / "model_spec_outcome.json").read_text())
    builder = [b["past_a_limit"] for b in _bodies(outcome) if "past_a_limit" in b]
    if builder:                    # (a part laid out in straight rows has no such record: nothing to compare)
        assert builder[0] == rec["solid_quality"]["past_any"]
        if rows:
            assert max(r["past_count"] for r in rows) <= builder[0] <= sum(r["past_count"] for r in rows)


def _bodies(outcome):
    """Every record in the model's outcome that carries the builder's count (the hex builder's own record)."""
    out = []

    def walk(x):
        if isinstance(x, dict):
            if "past_a_limit" in x and "why" in x:
                out.append(x)
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(outcome)
    return out


def _report(ws, surf, monkeypatch, *, notes_rows=True):
    from tests.hex_route_case import deck_kinds

    from meshpipeline.engines.mesh_requirements import line
    from meshpipeline.render.signoff_report import facts_of, signoff_html, view_facts
    n = sum(deck_kinds(ws).values())
    ask = {"id": "parts", "asked": "Part_1 as a hex solid", "met": True, "delivered": f"{n:,} hexahedra"}
    lines = {"past": [{"key": r["key"], "words": r["words"]} for r in _past_rows(surf)],
             # the closing message's notes line, as engines/promises records it once the parts are judged
             "notes": ["From your notes: Each part as you set it: " + line(ask)] if notes_rows else [],
             "verdict": "Verdict: delivered with concerns", "engine": "Engine: Swept hex mesh (hexahedra)",
             "size": f"{n:,} elements", "checked": ""}
    monkeypatch.delenv("MESH_SOURCE_TREE", raising=False)
    from meshpipeline.application.signoff_delivery import build_id
    facts = facts_of(lines, part="made_up", when="12 December 2026", purpose="Structural analysis (FEA)",
                     requirements={"rows": [ask]}, view=view_facts({"engine": "gmsh", "surface": surf}), build=build_id())
    return facts, signoff_html(facts)


@pytest.mark.parametrize("case", ["plate", "foot"])
def test_the_report_names_a_solid_mesh_and_fills_every_past_count(case, request, monkeypatch):
    from tests.hex_route_case import deck_kinds
    ws, _rec, surf = request.getfixturevalue(case)
    facts, html = _report(ws, surf, monkeypatch)
    assert facts["route"].startswith("Solid mesh") and "Shell mesh" not in html, facts["route"]
    if set(deck_kinds(ws)) == {"CHEXA"}:
        assert facts["route"] == "Solid mesh (hexahedra)"
    by = {q["key"]: q for q in facts["quality"]}
    rows = _past_rows(surf)
    assert rows or case != "foot", FORCED
    for r in rows:
        q = by[r["key"]]
        assert q["past"] == r["past_count"] and q["of"] == r["past_of"], q
        assert f"<td class=\"n\">{r['past_count']:,} of {r['past_of']:,} elements</td>" in html, r["key"]
        # a worst figure past its limit never reads as the limit itself
        assert q["worst"] != q["limit"].split()[-1], q
    # no row past its limit says "-" in the "Past the limit" column
    cells = re.findall(r"<tr><td>[^<]*</td><td class=\"n\">[^<]*</td><td class=\"n\">[^<]*</td><td class=\"n\">([^<]*)</td>",
                       html)
    assert cells and "-" not in cells, cells


def test_a_worst_figure_just_past_its_limit_is_not_printed_as_the_limit():
    # dev, 12 Dec: a largest corner angle of 135.4 against "at most 135" read "135" - the figure itself, no mesher
    from meshpipeline.render.signoff_report import _worst_num
    assert _worst_num(135.4, 135) == "135.4"
    assert _worst_num(16.0, 5) == "16"


def test_no_sentence_of_the_report_ends_at_a_colon(foot, monkeypatch):
    ws, _rec, surf = foot
    facts, html = _report(ws, surf, monkeypatch)
    # the ask is listed once, in the table; its lead in the notes, with nothing left to lead, goes too
    assert not any(n.rstrip().endswith(":") for n in facts["notes"]), facts["notes"]
    assert not re.search(r":\s*</(p|li|td|dd)>", html), re.findall(r"[^>]{0,60}:\s*</(?:p|li|td|dd)>", html)
    from meshpipeline.render.signoff_report import no_empty_leads
    assert no_empty_leads("From your notes: Each part as you set it:") == ""
    assert no_empty_leads("From your notes: Each part as you set it: Part 1 meshed. Sizes:") == \
        "From your notes: Each part as you set it: Part 1 meshed."


def test_a_build_nobody_passed_has_no_build_line(foot, monkeypatch):
    ws, _rec, surf = foot
    from meshpipeline.application.signoff_delivery import build_id
    for unknown in (None, "", "unknown"):
        if unknown is None:
            monkeypatch.delenv("MESH_SOURCE_TREE", raising=False)
        else:
            monkeypatch.setenv("MESH_SOURCE_TREE", unknown)
        assert build_id() == "", unknown
    _facts, html = _report(ws, surf, monkeypatch)
    assert "Build" not in html and "unknown" not in html
    # the day a build passes its tree, the line is there by itself
    monkeypatch.setenv("MESH_SOURCE_TREE", "260bff7bb0123456789")
    assert build_id().endswith("(260bff7bb012)")


@pytest.mark.parametrize("case", ["plate", "foot", "mixed"])
def test_the_closing_message_says_each_rows_count(case, request):
    from meshpipeline.application.final_result import _unrepeated, past_of_said
    _ws, _rec, surf = request.getfixturevalue(case)
    rows = _past_rows(surf)
    assert rows or case != "foot", FORCED
    for r in rows:
        said = past_of_said(r)
        assert said == f" ({r['past_count']:,} of {r['past_of']:,} elements past the limit)", said
        # a notes line that repeats the row is still found under its count (RESULT-1: said once)
        assert _unrepeated(f"From your notes: {r['words']}.", f"  - {r['words']}{said}\n") == ""
    assert past_of_said({"past": 0, "past_of": 9}) == "" and past_of_said({"words": "x"}) == ""


def test_a_mixed_models_measures_count_the_kinds_they_are_read_on(mixed):
    _ws, rec, surf = mixed
    by = rec["solid_quality"]["by_kind"]
    # the squeezed plate cannot sweep, so the route mixes element kinds. WHICH kinds, and how many, is the mesher's:
    # only "more than one kind, one of them a tetrahedron or a pyramid" is needed here. If the squeezed plate one day
    # sweeps clean, give this test another part that cannot - do not pin its counts.
    assert len(by) >= 2 and set(by) & {"CTETRA", "CPYRAM"}, by
    # each measure is read on the kinds it belongs to, so its count is of those: the edge ratio of the hexahedra and
    # wedges, the tetrahedra's scaled Jacobian of the tetrahedra and pyramids
    of = lambda *kinds: sum(by.get(k, 0) for k in kinds)  # noqa: E731
    m = surf["quality_fields"]["metrics"]
    if of("CHEXA", "CPENTA"):
        assert m["solid_aspect"]["spread"]["n"] == of("CHEXA", "CPENTA")
        assert m["solid_aspect"]["label"] == "edge ratio"
        assert m["solid_min_angle_quad"]["label"] == "smallest corner angle (four-sided faces)"
    assert m["solid_scaled_jacobian_tet"]["spread"]["n"] == of("CTETRA", "CPYRAM")


@pytest.mark.parametrize("case", ["plate", "foot", "mixed"])
def test_the_reports_mesh_line_names_the_kinds_the_deck_holds(case, request):
    from tests.hex_route_case import deck_kinds

    from meshpipeline.render.signoff_report import facts_of, view_facts
    ws, _rec, surf = request.getfixturevalue(case)
    facts = facts_of({"past": [], "notes": [], "verdict": "", "engine": "", "size": "", "checked": ""}, part="x",
                     when="", purpose="", requirements=None, view=view_facts({"engine": "gmsh", "surface": surf}))
    # "Solid mesh (<the kinds it holds>)" in the product's own kind words, never a bare "Solid mesh" - whichever kinds
    # the mesher left (read from the delivered deck)
    said = facts["route"]
    assert said.startswith("Solid mesh (") and said.endswith(")"), said
    words = {"CHEXA": "hexahedra", "CPENTA": "wedges", "CTETRA": "tetrahedra", "CPYRAM": "pyramids"}
    assert set(said[len("Solid mesh ("):-1].split(", ")) == {words[k] for k in deck_kinds(ws)}, said
