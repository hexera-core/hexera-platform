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
#             Batch 2 on the same rule: a typed "aspect ratio under 4" is missed on the foot by construction (its
#             elements are 8 times longer than tall), and Abaqus's edge ratio of 10 is past on the foot asked at
#             18 mm (12 times); Nastran's limits are past on neither part, so its rows are checked as met, one number
#             with the record's own Nastran count.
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


# ------------------------------------------------------------------ batch 2: typed limits, Check against ----
LIMIT = ("aspect ratio under 4", "aspect_ratio", "<=", 4.0)
JACOBIAN = ("jacobian over 0.5", "jacobian", ">=", 0.5)
#: the foot asked at this size: its elements through the 1.5 mm foot are 12 times longer than tall, past Abaqus's 10
FOOT_ABAQUS_MM = 18.0
FORCED_ASK = ("the foot part's typed 'aspect ratio under 4' is met: its 1.5 mm foot asked at 12 mm must leave elements "
              "8 times longer than tall (tests/hex_route_case.py) - give these tests a part that forces it, never a count")
FORCED_ABAQUS = ("no element of the foot part asked at 18 mm is past Abaqus's edge ratio of 10: its 1.5 mm foot must "
                 "leave elements 12 times longer than tall - give these tests a part that forces it, never a count")


@pytest.fixture(scope="module")
def foot_typed(tmp_path_factory):
    from tests.hex_route_case import FOOT_SIZE_MM, hex_result
    ws = tmp_path_factory.mktemp("foot_typed")
    rec, surf = hex_result(ws, size_mm=FOOT_SIZE_MM, part="foot", limits=(LIMIT, JACOBIAN))
    return ws, rec, surf


@pytest.fixture(scope="module")
def mixed_typed(tmp_path_factory):
    from tests.hex_route_case import hex_result
    ws = tmp_path_factory.mktemp("mixed_typed")
    rec, surf = hex_result(ws, size_mm=6.0, mm_per_unit=0.02, limits=(LIMIT,))
    return ws, rec, surf


@pytest.fixture(scope="module")
def foot18(tmp_path_factory):
    from tests.hex_route_case import hex_result
    ws = tmp_path_factory.mktemp("foot18")
    rec, surf = hex_result(ws, size_mm=FOOT_ABAQUS_MM, part="foot")
    return ws, rec, surf


def _every_aspect(ws):
    """Every solid element's longest over shortest edge, worked out here from the model the route kept."""
    from meshpipeline.engines.fea_view_quality import load_model_solid
    pairs_of = {8: [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7)],
                6: [(0, 1), (1, 2), (2, 0), (3, 4), (4, 5), (5, 3), (0, 3), (1, 4), (2, 5)],
                5: [(0, 1), (1, 2), (2, 3), (3, 0), (0, 4), (1, 4), (2, 4), (3, 4)],
                4: [(0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)]}
    ms = load_model_solid(ws)
    out = []
    for _kind, conn in ms["blocks"]:
        p = ms["x_mm"][conn]
        L = np.stack([np.linalg.norm(p[:, a] - p[:, b], axis=1) for a, b in pairs_of[conn.shape[1]]], axis=1)
        out.append(L.max(axis=1) / L.min(axis=1))
    return np.concatenate(out)


def _ask_row(ws, field):
    q = json.loads((ws / "quality.json").read_text())
    rows = [r for r in q["requirements"]["rows"] if r["field"] == field]
    assert len(rows) == 1, q["requirements"]["rows"]
    return q, rows[0]


@pytest.mark.parametrize("case", ["foot_typed", "mixed_typed"])
def test_a_typed_limit_is_one_count_of_every_element(case, request):
    from tests.hex_route_case import deck_kinds
    ws, rec, surf = request.getfixturevalue(case)
    kinds = deck_kinds(ws)
    every = _every_aspect(ws)
    n_all = sum(kinds.values())
    assert len(every) == n_all and rec["solid_quality"]["by_kind"] == kinds
    n = int((every > 4.0 * (1 + 1e-6)).sum())           # worked out here, on every element of every kind
    if case == "foot_typed":
        assert 0 < n < n_all, FORCED_ASK
    q, ask = _ask_row(ws, "limit:aspect_ratio")
    # the record: the run's row of the ask
    assert ask["outside"] == n and ask["excess"] == n and ask["applied"] is True and ask["met"] is (n == 0), ask
    asks = surf["quality_fields"].get("asks") or {}
    if not n:                                           # (the mixed model as the mesher leaves it may meet it)
        assert ask["id"] not in asks
        return
    assert f"({n:,})" in ask["delivered"] and "over 4" in ask["delivered"], ask
    # the view: the ask's places and spread, over all the elements
    a = asks[ask["id"]]
    assert a["spread"]["past"] == n and a["spread"]["n"] == n_all and a["spread"]["noun"] == "element", a["spread"]
    assert len(a["spread"]["worst"]) == min(n, 500)
    # the row: a jump with the same count, its limit the user's
    row = next(r for r in surf["fea"]["check"]["rows"] if r["key"] == f"asked_{ask['id']}")
    assert row["past_count"] == n and row["past_of"] == "yours" and row["ask"] == {"limit": 4.0, "op": "<="}, row
    assert len(row["places"]["worst"]) == min(n, 500)
    m = surf["quality_fields"]["metrics"][row["metric"]]
    if set(kinds) <= {"CHEXA", "CPENTA"}:
        # hexahedra and wedges only: the result's own edge ratio reads these same elements - coloured by it, with the
        # user's line drawn while the row is chosen (its own line is the result's)
        assert row["metric"] == "solid_aspect" and m["limit"] != 4.0 and row["spread"]["past"] == n, row
    else:
        # tetrahedra or pyramids too: the result's edge ratio reads only the hexahedra and wedges, the ask every
        # element - so the ask is a measure of its own, at the user's limit, of all of them
        assert row["metric"] == f"solid_asked_{ask['id']}" and "spread" not in row, row
        assert m["label"] == "edge ratio (your limit)" and m["limit"] == 4.0 and m["from"] == "your limit", m
        assert m["spread"]["past"] == m["n_over"] == n and m["spread"]["n"] == n_all
        assert np.count_nonzero(_values(surf, row["metric"]) > 4.0) > 0
    # the report: the ask's row, with the same count (in the product's own words for the measure)
    from meshpipeline.render.signoff_report import facts_of, signoff_html, view_facts
    facts = facts_of({"past": [], "notes": [], "verdict": "", "engine": "", "size": "", "checked": ""}, part="x",
                     when="", purpose="", requirements=q["requirements"], view=view_facts({"engine": "gmsh", "surface": surf}))
    html = signoff_html(facts)
    assert "Aspect ratio under 4: not fully met - " in html and f"of elements ({n:,}) are over 4" in html


def test_a_typed_jacobian_says_it_is_read_as_the_scaled_jacobian(foot_typed):
    ws, _rec, _surf = foot_typed
    _q, row = _ask_row(ws, "limit:jacobian")
    assert row["applied"] is True and "the Jacobian read as the scaled Jacobian at each element's corners" in \
        row["delivered"], row
    # ... and the aspect ratio, a figure the model reads as it is, says nothing of the kind
    _q, ar = _ask_row(ws, "limit:aspect_ratio")
    assert "scaled Jacobian" not in ar["delivered"] and "solid elements only" not in ar["delivered"], ar


def test_a_typed_limit_on_a_model_with_plates_says_it_counted_the_solids(foot_typed):
    from tests.hex_route_case import deck_kinds

    from meshpipeline.engines import mesh_requirements as MR
    from meshpipeline.engines import promises as PK
    ws, rec, _surf = foot_typed
    n_all = sum(deck_kinds(ws).values())
    req = MR.requirements_of(MR.read(ws))
    # the same model, as if it also had plate elements: the count is of the solids, and the row says so
    rows = {r["field"]: r for r in PK.model_limit_rows(ws, {**rec, "quads": 12, "trias": 0}, req)}
    said = rows["limit:aspect_ratio"]["delivered"]
    assert said.endswith(f"(counted on the {n_all:,} solid elements only - the 12 plate elements are not counted)"), said
    one = {r["field"]: r for r in PK.model_limit_rows(ws, {**rec, "quads": 0, "trias": 1}, req)}
    assert one["limit:aspect_ratio"]["delivered"].endswith("the 1 plate element is not counted)"), one


@pytest.mark.parametrize("case", ["foot", "foot18", "mixed"])
def test_check_against_counts_the_models_elements(case, request):
    from tests.hex_route_case import deck_kinds
    ws, rec, surf = request.getfixturevalue(case)
    by_kind = deck_kinds(ws)
    kinds = {"hexahedron": "CHEXA", "wedge": "CPENTA", "tetrahedron": "CTETRA", "pyramid": "CPYRAM"}
    solvers = {s["key"]: s for s in surf["quality_fields"]["solver_checks"]["solvers"]}
    # every check of the model's elements, each of ALL the elements of its kind - none of the skin read as plates
    for s in solvers.values():
        assert {c["element"] for c in s["checks"]} <= {w for w, k in kinds.items() if k in by_kind}, s["checks"]
        for c in s["checks"]:
            assert c["of"] == by_kind[kinds[c["element"]]], (s["key"], c)
            assert len(c["places"]["worst"]) == min(c["past"], 500), c
    nas = solvers["nastran"]
    assert {c["element"] for c in nas["checks"]} == {w for w, k in kinds.items() if k in by_kind}
    # the elements past any of Nastran's checks: the record's own count (engines/solid_shape reads the same table)
    sq = rec["solid_quality"]
    assert nas["elements_past"] == sq["nastran_elements"], (nas["elements_past"], sq["nastran_elements"])
    assert sum(c["past"] for c in nas["checks"]) == sum(sq["nastran_past"].values()), sq["nastran_past"]
    if case == "foot18":
        # the edge ratio Abaqus holds at 10, past by construction on the foot: counted, every one placed
        ab = {c["key"]: c for c in solvers["abaqus"]["checks"]}
        assert ab["hex:aspect:>10"]["past"] > 0, FORCED_ABAQUS
        n = int((_every_aspect(ws) > 10.0 * (1 + 1e-6)).sum())
        assert ab["hex:aspect:>10"]["past"] == n, (ab["hex:aspect:>10"]["past"], n)
    # the report's table: one row a check, the same counts
    from meshpipeline.render.signoff_report import facts_of, signoff_html, view_facts, with_check
    facts = facts_of({"past": [], "notes": [], "verdict": "", "engine": "", "size": "", "checked": ""}, part="x",
                     when="", purpose="", requirements=None, view=view_facts({"engine": "gmsh", "surface": surf}))
    for key, s in solvers.items():
        html = with_check(signoff_html(facts), key, s["name"])
        sec = html.split(f'<section class="pre on" id="check-{key}">', 1)[1].split("</section>", 1)[0]
        assert sec.count("<tr><td>") == len(s["checks"]), key
        for c in s["checks"]:
            said = f"{c['past']:,} of {c['of']:,} {c['elements']}" if c["past"] else "none"
            assert f"<td class=\"n\">{said}</td>" in sec, (c, sec)
