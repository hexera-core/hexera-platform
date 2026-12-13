# Responsibility: Verify, on REAL hex-route results the worker's own code makes end to end (tests/hex_route_case.py),
#                 that every solid row past a limit carries its count and the measure the view goes to it with; that
#                 the count is ONE number of ALL the elements - the row, the card's spread, the quality record and the
#                 builder's record - never of the skin the viewer draws; that the sign-off report names the mesh as the
#                 solid mesh it is, fills its "Past the limit" column, ends no sentence at a colon and has no build line
#                 when the build is not known; and that the closing message says each row's count. Batch 2 on the
#                 same results: a limit the user typed ("edge ratio under 4") counted over every solid element, one
#                 number in the record, the row, the view's jump and the report; "Check against: Nastran" counted on
#                 the model's elements (never its skin read as plates), the record's own Nastran count, and the
#                 report's table.
# Boundaries: a made-up part meshed by engines/model_route; nothing in the payloads is written by hand.
from __future__ import annotations

import base64
import json
import re

import numpy as np
import pytest

pytest.importorskip("gmsh")
pytest.importorskip("OCP")


@pytest.fixture(scope="module")
def hexa(tmp_path_factory):
    from tests.hex_route_case import hex_result
    ws = tmp_path_factory.mktemp("hex6")
    rec, surf = hex_result(ws, size_mm=6.0)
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


def test_the_hex_route_result_is_the_one_dev_read(hexa):
    _ws, rec, surf = hexa
    # a model of hexahedra only, drawn as its skin: three of its solid rows past their limits
    assert rec["solid_quality"]["by_kind"] == {"CHEXA": 1153}
    assert surf["fea"]["noun"] == "hexahedra" and surf["fea"]["shell"]["solid_elements"] == 1153
    assert {r["key"] for r in _past_rows(surf)} == {"solid_aspect", "solid_max_angle_quad", "solid_warp_deg"}


@pytest.mark.parametrize("case", ["hexa", "mixed"])
def test_every_row_past_a_limit_has_its_count_and_the_measure_that_goes_to_it(case, request):
    _ws, rec, surf = request.getfixturevalue(case)
    metrics = surf["quality_fields"]["metrics"]
    rows = _past_rows(surf)
    assert rows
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


def test_the_count_is_one_number_everywhere(hexa):
    ws, rec, surf = hexa
    q = json.loads((ws / "quality.json").read_text())
    figs = q["solid_quality"]["figures"]
    by_row = {r["key"]: r for r in surf["fea"]["check"]["rows"]}
    for key in ("aspect", "max_angle_quad", "warp_deg"):
        row = by_row[f"solid_{key}"]
        sp = surf["quality_fields"]["metrics"][row["metric"]]["spread"]
        # the quality record, the row, the card - and all of them of the 1,153 hexahedra the mesh has
        assert figs[key]["past"] == row["past_count"] == sp["past"]
        assert figs[key]["of"] == row["past_of"] == sp["n"] == surf["fea"]["shell"]["solid_elements"] == 1153
    # the builder's own record counts the elements past ANY limit, each once: the quality record's same number
    outcome = json.loads((ws / "model_spec_outcome.json").read_text())
    builder = [b["past_a_limit"] for b in _bodies(outcome) if "past_a_limit" in b]
    assert builder and builder[0] == rec["solid_quality"]["past_any"]
    assert max(r["past_count"] for r in _past_rows(surf)) <= builder[0] <= sum(r["past_count"] for r in _past_rows(surf))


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


def _report(surf, monkeypatch, *, notes_rows=True):
    from meshpipeline.engines.mesh_requirements import line
    from meshpipeline.render.signoff_report import facts_of, signoff_html, view_facts
    ask = {"id": "parts", "asked": "Part_1 as a hex solid", "met": True, "delivered": "1,153 hexahedra"}
    lines = {"past": [{"key": r["key"], "words": r["words"]} for r in _past_rows(surf)],
             # the closing message's notes line, as engines/promises records it once the parts are judged
             "notes": ["From your notes: Each part as you set it: " + line(ask)] if notes_rows else [],
             "verdict": "Verdict: delivered with concerns", "engine": "Engine: Swept hex mesh (hexahedra)",
             "size": "1,153 elements", "checked": ""}
    monkeypatch.delenv("MESH_SOURCE_TREE", raising=False)
    from meshpipeline.application.signoff_delivery import build_id
    facts = facts_of(lines, part="ch_sunk", when="12 December 2026", purpose="Structural analysis (FEA)",
                     requirements={"rows": [ask]}, view=view_facts({"engine": "gmsh", "surface": surf}), build=build_id())
    return facts, signoff_html(facts)


def test_the_report_names_a_solid_mesh_and_fills_every_past_count(hexa, monkeypatch):
    _ws, _rec, surf = hexa
    facts, html = _report(surf, monkeypatch)
    assert facts["route"] == "Solid mesh (hexahedra)" and "Shell mesh" not in html
    by = {q["key"]: q for q in facts["quality"]}
    for r in _past_rows(surf):
        q = by[r["key"]]
        assert q["past"] == r["past_count"] and q["of"] == 1153, q
        assert f"<td class=\"n\">{r['past_count']:,} of 1,153 elements</td>" in html, r["key"]
    # a worst figure past its limit never reads as the limit itself ("135" beside "at most 135")
    assert by["solid_max_angle_quad"]["worst"] == "135.4", by["solid_max_angle_quad"]
    # no row past its limit says "-" in the "Past the limit" column
    cells = re.findall(r"<tr><td>[^<]*</td><td class=\"n\">[^<]*</td><td class=\"n\">[^<]*</td><td class=\"n\">([^<]*)</td>",
                       html)
    assert cells and "-" not in cells, cells


def test_no_sentence_of_the_report_ends_at_a_colon(hexa, monkeypatch):
    _ws, _rec, surf = hexa
    facts, html = _report(surf, monkeypatch)
    # the ask is listed once, in the table; its lead in the notes, with nothing left to lead, goes too
    assert not any(n.rstrip().endswith(":") for n in facts["notes"]), facts["notes"]
    assert not re.search(r":\s*</(p|li|td|dd)>", html), re.findall(r"[^>]{0,60}:\s*</(?:p|li|td|dd)>", html)
    from meshpipeline.render.signoff_report import no_empty_leads
    assert no_empty_leads("From your notes: Each part as you set it:") == ""
    assert no_empty_leads("From your notes: Each part as you set it: Part 1 meshed. Sizes:") == \
        "From your notes: Each part as you set it: Part 1 meshed."


def test_a_build_nobody_passed_has_no_build_line(hexa, monkeypatch):
    _ws, _rec, surf = hexa
    from meshpipeline.application.signoff_delivery import build_id
    for unknown in (None, "", "unknown"):
        if unknown is None:
            monkeypatch.delenv("MESH_SOURCE_TREE", raising=False)
        else:
            monkeypatch.setenv("MESH_SOURCE_TREE", unknown)
        assert build_id() == "", unknown
    _facts, html = _report(surf, monkeypatch)
    assert "Build" not in html and "unknown" not in html
    # the day a build passes its tree, the line is there by itself
    monkeypatch.setenv("MESH_SOURCE_TREE", "260bff7bb0123456789")
    assert build_id().endswith("(260bff7bb012)")


@pytest.mark.parametrize("case", ["hexa", "mixed"])
def test_the_closing_message_says_each_rows_count(case, request):
    from meshpipeline.application.final_result import _unrepeated, past_of_said
    _ws, _rec, surf = request.getfixturevalue(case)
    for r in _past_rows(surf):
        said = past_of_said(r)
        assert said == f" ({r['past_count']:,} of {r['past_of']:,} elements past the limit)", said
        # a notes line that repeats the row is still found under its count (RESULT-1: said once)
        assert _unrepeated(f"From your notes: {r['words']}.", f"  - {r['words']}{said}\n") == ""
    assert past_of_said({"past": 0, "past_of": 9}) == "" and past_of_said({"words": "x"}) == ""


def test_the_mixed_model_route_is_every_solid_kind(mixed):
    _ws, rec, surf = mixed
    assert set(rec["solid_quality"]["by_kind"]) == {"CHEXA", "CPENTA", "CTETRA", "CPYRAM"}
    # each measure is read on the kinds it belongs to, so its count is of those: the edge ratio of the hexahedra and
    # wedges, the tetrahedra's scaled Jacobian of the tetrahedra and pyramids
    by = rec["solid_quality"]["by_kind"]
    m = surf["quality_fields"]["metrics"]
    assert m["solid_aspect"]["spread"]["n"] == by["CHEXA"] + by["CPENTA"]
    assert m["solid_scaled_jacobian_tet"]["spread"]["n"] == by["CTETRA"] + by["CPYRAM"]
    assert m["solid_aspect"]["label"] == "edge ratio"
    # the report's mesh line names the kinds it holds, never a bare "Solid mesh"
    from meshpipeline.render.signoff_report import facts_of, view_facts
    facts = facts_of({"past": [], "notes": [], "verdict": "", "engine": "", "size": "", "checked": ""}, part="x",
                     when="", purpose="", requirements=None, view=view_facts({"engine": "gmsh", "surface": surf}))
    assert facts["route"] == "Solid mesh (hexahedra, wedges, tetrahedra, pyramids)", facts["route"]
    assert m["solid_min_angle_quad"]["label"] == "smallest corner angle (four-sided faces)"


# ------------------------------------------------------------------ batch 2: typed limits, Check against ----
LIMIT = ("edge ratio under 4", "aspect_ratio", "<=", 4.0)


@pytest.fixture(scope="module")
def hexa_typed(tmp_path_factory):
    from tests.hex_route_case import hex_result
    ws = tmp_path_factory.mktemp("hex6_typed")
    rec, surf = hex_result(ws, size_mm=6.0, limits=(LIMIT,))
    return ws, rec, surf


@pytest.fixture(scope="module")
def mixed_typed(tmp_path_factory):
    from tests.hex_route_case import hex_result
    ws = tmp_path_factory.mktemp("mixed_typed")
    rec, surf = hex_result(ws, size_mm=6.0, mm_per_unit=0.02, limits=(LIMIT,))
    return ws, rec, surf


def _every_aspect(ws):
    """Every solid element's longest over shortest edge, worked out here from the model the route kept."""
    from meshpipeline.engines.fea_view_quality import load_model_solid
    ms = load_model_solid(ws)
    out = []
    for _kind, conn in ms["blocks"]:
        p = ms["x_mm"][conn]
        e = np.linalg.norm(p[:, :, None, :] - p[:, None, :, :], axis=-1)
        k = conn.shape[1]
        if k == 8:                                       # a hexahedron's 12 edges
            pairs = [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7)]
        elif k == 6:                                     # a wedge's 9
            pairs = [(0, 1), (1, 2), (2, 0), (3, 4), (4, 5), (5, 3), (0, 3), (1, 4), (2, 5)]
        elif k == 5:                                     # a pyramid's 8
            pairs = [(0, 1), (1, 2), (2, 3), (3, 0), (0, 4), (1, 4), (2, 4), (3, 4)]
        else:                                            # a tetrahedron's 6
            pairs = [(0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)]
        L = np.stack([e[:, a, b] for a, b in pairs], axis=1)
        out.append(L.max(axis=1) / L.min(axis=1))
    return np.concatenate(out)


@pytest.mark.parametrize("case", ["hexa_typed", "mixed_typed"])
def test_a_typed_limit_is_one_count_of_every_element(case, request):
    ws, rec, surf = request.getfixturevalue(case)
    every = _every_aspect(ws)
    n_all = sum(rec["solid_quality"]["by_kind"].values())
    assert len(every) == n_all
    n = int((every > 4.0 * (1 + 1e-6)).sum())           # worked out here, on every element of every kind
    assert 0 < n < n_all
    # the record: the run's row of the ask
    q = json.loads((ws / "quality.json").read_text())
    rows = [r for r in q["requirements"]["rows"] if r["field"] == "limit:aspect_ratio"]
    assert len(rows) == 1, q["requirements"]["rows"]
    ask = rows[0]
    assert ask["outside"] == n and ask["excess"] == n and ask["met"] is False and ask["applied"] is True, ask
    assert f"({n:,})" in ask["delivered"] and "over 4" in ask["delivered"], ask
    # the view: the ask's places and spread, over all the elements
    a = surf["quality_fields"]["asks"][ask["id"]]
    assert a["spread"]["past"] == n and a["spread"]["n"] == n_all and a["spread"]["noun"] == "element", a["spread"]
    assert len(a["spread"]["worst"]) == min(n, 500)
    # the row: a jump with the same count, its limit the user's
    row = next(r for r in surf["fea"]["check"]["rows"] if r["key"] == f"asked_{ask['id']}")
    assert row["past_count"] == n and row["past_of"] == "yours" and row["ask"] == {"limit": 4.0, "op": "<="}, row
    assert len(row["places"]["worst"]) == min(n, 500)
    m = surf["quality_fields"]["metrics"][row["metric"]]
    if case == "hexa_typed":
        # a model of hexahedra: the result's own edge ratio reads these same elements - coloured by it, with the
        # user's line drawn while the row is chosen (its own line is the result's 5)
        assert row["metric"] == "solid_aspect" and m["limit"] == 5.0 and row["spread"]["past"] == n, row
    else:
        # a mixed model: the result's edge ratio reads its hexahedra and wedges only, the ask every element - so the
        # ask is a measure of its own, at the user's limit, of all of them
        assert row["metric"] == f"solid_asked_{ask['id']}" and "spread" not in row, row
        assert m["label"] == "edge ratio (your limit)" and m["limit"] == 4.0 and m["from"] == "your limit", m
        assert m["spread"]["past"] == m["n_over"] == n and m["spread"]["n"] == n_all
        v = _values(surf, row["metric"])
        assert np.count_nonzero(v > 4.0) > 0
    # the report: the ask's row, with the same count
    from meshpipeline.render.signoff_report import facts_of, signoff_html, view_facts
    facts = facts_of({"past": [], "notes": [], "verdict": "", "engine": "", "size": "", "checked": ""}, part="x",
                     when="", purpose="", requirements=q["requirements"], view=view_facts({"engine": "gmsh", "surface": surf}))
    html = signoff_html(facts)
    # (the ask in the product's own words for the measure: "Aspect ratio under 4")
    assert "Aspect ratio under 4: not fully met - " in html and f"of elements ({n:,}) are over 4" in html


@pytest.mark.parametrize("case", ["hexa", "mixed"])
def test_check_against_nastran_counts_the_models_elements(case, request):
    from meshpipeline.contracts.solver_limits import checks_for
    _ws, rec, surf = request.getfixturevalue(case)
    by_kind = rec["solid_quality"]["by_kind"]
    kinds = {"hexahedron": "CHEXA", "wedge": "CPENTA", "tetrahedron": "CTETRA", "pyramid": "CPYRAM"}
    solvers = {s["key"]: s for s in surf["quality_fields"]["solver_checks"]["solvers"]}
    nas = solvers["nastran"]
    # every check of the model's elements, each of ALL the elements of its kind - none of the skin read as plates
    assert {c["element"] for c in nas["checks"]} == {w for w, k in kinds.items() if k in by_kind}, nas["checks"]
    for s in solvers.values():
        for c in s["checks"]:
            assert c["of"] == by_kind[kinds[c["element"]]], (s["key"], c)
    expect = [r for r in checks_for("nastran") if r[0] in {"hex": "CHEXA", "wedge": "CPENTA", "tet": "CTETRA",
                                                           "pyr": "CPYRAM"} and
              {"hex": "CHEXA", "wedge": "CPENTA", "tet": "CTETRA", "pyr": "CPYRAM"}[r[0]] in by_kind]
    assert len(nas["checks"]) == len(expect)
    # the elements past any of Nastran's checks: the record's own count (engines/solid_shape reads the same table)
    sq = rec["solid_quality"]
    assert nas["elements_past"] == sq["nastran_elements"], (nas["elements_past"], sq["nastran_elements"])
    assert sum(c["past"] for c in nas["checks"]) == sum(sq["nastran_past"].values()), sq["nastran_past"]
    # the report's table: one row a check, the same counts
    from meshpipeline.render.signoff_report import facts_of, signoff_html, view_facts, with_check
    facts = facts_of({"past": [], "notes": [], "verdict": "", "engine": "", "size": "", "checked": ""}, part="x",
                     when="", purpose="", requirements=None, view=view_facts({"engine": "gmsh", "surface": surf}))
    html = with_check(signoff_html(facts), "nastran", "Nastran")
    sec = html.split('<section class="pre on" id="check-nastran">', 1)[1].split("</section>", 1)[0]
    assert sec.count("<tr><td>") == len(nas["checks"])
    for c in nas["checks"]:
        said = f"{c['past']:,} of {c['of']:,} {c['elements']}" if c["past"] else "none"
        assert f"<td class=\"n\">{said}</td>" in sec, (c, sec)

