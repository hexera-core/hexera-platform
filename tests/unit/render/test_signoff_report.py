# Responsibility: Verify RESULT-5 - the sign-off report prints every ask and every limit past of a delivered result
#                 exactly once, in the very words and numbers the result screen's closing message says them, with the
#                 quality table's counts from the worker's spread; one self-contained page, nothing for a failed run.
# Boundaries: a made-up result built through the terminal assembly the worker uses; pure page and facts, plus the
#             workspace read of application/signoff_delivery.report_html on a hand-made workspace.
from __future__ import annotations

import json
from html import escape

from meshpipeline.application import final_result as FR
from meshpipeline.application.terminal_finalize import TerminalAssembly, build_terminal_result
from meshpipeline.engines import mesh_requirements as MR
from meshpipeline.persistence.models import FailedReason, JobStatus
from meshpipeline.render.signoff_report import STATUS_WORDS, VIEW_FILE, asks_of, facts_of, signoff_html, view_facts

REP = {"rows": [
    {"id": "size", "asked": "largest element 3 mm", "met": True, "delivered": "largest element 2.9 mm"},
    {"id": "aspect", "asked": "aspect ratio under 5", "met": False,
     "delivered": "0.206% of elements (4) are over 5"},
    {"id": "holes", "asked": "two rows around every hole", "met": None, "applied": True,
     "delivered": "applied as a setting, not measured on the built mesh"},
    {"id": "layers", "asked": "inlet velocity 2 m/s", "met": None, "proposed": True}]}

MISSED = [
    {"key": "asked_aspect", "label": "You asked: aspect ratio under 5", "measured": 5.6, "op": "<=", "limit": 5,
     "words": "You asked: aspect ratio under 5 - measured 5.6, limit at most 5"},
    {"key": "fea_min_scaled_jacobian", "label": "Worst scaled Jacobian", "measured": 0.08, "op": ">=", "limit": 0.1,
     "words": "Worst scaled Jacobian: measured 0.08, limit at least 0.1"}]

VIEW = {"engine": "gmsh", "fea": {
    "summary": "1,944 tetrahedra, a solid mesh", "elements": 1944, "noun": "tetrahedra",
    "rows": [
        {"key": "fea_max_aspect_ratio", "label": "Worst aspect ratio", "op": "<=", "limit": 10, "measured": 4.2,
         "ok": True, "metric": "aspect_ratio", "past_count": 0},
        {"key": "fea_min_scaled_jacobian", "label": "Worst scaled Jacobian", "op": ">=", "limit": 0.1,
         "measured": 0.08, "ok": False, "metric": "scaled_jacobian", "past_count": 4},
        {"key": "asked_aspect", "label": "You asked: aspect ratio under 5", "op": "<=", "limit": 5, "measured": 5.6,
         "ok": False}]},
    "metrics": {"scaled_jacobian": {"label": "scaled Jacobian", "limit": 0.1, "low": True,
                                    "spread": {"noun": "element", "n": 1944, "past": 4}},
                "aspect_ratio": {"label": "aspect ratio", "limit": 10,
                                 "spread": {"noun": "element", "n": 1944, "past": 0}}}}


def _result(status=JobStatus.succeeded, **kw):
    measured = {"kind": FR.MEASURED_VERDICT, "outcome": "concerns", "rule": "VER-2", "rules_version": 1,
                "missed": MISSED, "asks": MR.asks_tally(REP)}
    base = {"job_id": "11111111-2222-4333-8444-555555555555", "owner_id": "o", "status": status,
            "failed_reason": None, "engine": "gmsh", "purpose": "structural", "dimensionality": "3D",
            "approved_snapshot_id": "s", "executor_success": True, "reviewer_verdict": "PASS", "attempts": 1,
            "attempts_max": 4, "requirement_caveats": [measured],
            "notes_remarks": [MR.closing(MR.summary(REP), REP)],
            "mesh_size": {"cells": 1944, "noun": "elements"}}
    base.update(kw)
    return build_terminal_result(TerminalAssembly(**base), delivered_types=["mesh_bundle", "viewer_data"])


def _page(view=VIEW, rep=REP):
    out = _result()
    lines = FR.signoff_lines(out.result)
    facts = facts_of(lines, part="bracket", when="12 December 2026", purpose="Structural analysis (FEA)",
                     requirements=rep, view=view, pictures=[{"src": "data:image/png;base64,AAAA", "caption": "Front"}],
                     build="0.1 (abc123)")
    return out, lines, facts, signoff_html(facts)


def test_every_ask_is_printed_once_in_the_screens_own_words_with_its_outcome():
    out, _lines, facts, page = _page()
    closing = out.closing_message
    typed = [r for r in REP["rows"] if not r.get("proposed")]
    assert [a["words"] for a in facts["asks"]] == [MR.ask_said(r) for r in typed]
    assert [a["status"] for a in facts["asks"]] == ["met", "not_met", "met_differently"]
    for r in typed:
        words = MR.ask_said(r)
        assert words in closing, (words, closing)                       # the result screen says it so
        assert page.count(escape(words)) == 1, words                     # the report says it once
        status = STATUS_WORDS[MR.bucket(r)]
        assert f'<td class="st">{escape(status)}</td><td>{escape(words)}</td>' in page
    # our own default is no ask of theirs: never a row of the table
    assert "inlet velocity 2 m/s" not in "".join(a["words"] for a in facts["asks"])
    # the notes line keeps its count, the asks taken out (each is in the table)
    summary = MR.summary(REP)
    assert summary in closing and page.count(escape(summary)) == 1


def test_every_limit_past_is_printed_once_as_the_closing_message_lists_it_with_its_count():
    out, lines, facts, page = _page()
    closing = out.closing_message
    said = [p["words"] for p in lines["past"]]
    assert said and all(f"  - {w}" in closing for w in said), (said, closing)
    own = [p for p in lines["past"] if not p["key"].startswith("asked_")]
    for p in own:
        assert page.count(escape(p["words"])) == 1, p["words"]
    # the ask past its limit is the ask's own row, marked not met - not said a second time under "Limits past"
    asked = next(p for p in lines["past"] if p["key"] == "asked_aspect")
    assert escape(asked["words"]) not in page
    assert [p["key"] for p in facts["past"]] == ["fea_min_scaled_jacobian"]
    # the count from the worker's spread, as the result panel says it
    assert page.count("4 elements past the limit") == 1
    assert "4 of 1,944 elements" in page                                # the quality table
    assert "at least 0.1" in page and "at most 10" in page


def test_the_page_stands_alone_and_says_the_rest_in_order():
    _out, lines, _facts, page = _page()
    assert "<script" not in page and "http://" not in page.replace('lang="en"', "") and "https://" not in page
    assert page.count("Hexera") == 1                                     # the product's name once, at the top
    order = ["bracket", "12 December 2026", "Structural analysis (FEA)", "What you asked for",
             "Mesh size and element kinds", "1,944 tetrahedra", "Quality against its limits", "Limits past",
             "Pictures from the review", "0.1 (abc123)"]
    at = [page.index(x) for x in order]
    assert at == sorted(at), list(zip(order, at))
    assert lines["engine"] and escape(lines["engine"]) in page
    assert "@media print" in page and "bricks" not in page.lower()


def test_an_ask_not_met_is_never_said_as_no_limit_past():
    # dev 14 Dec (bracket, "aspect ratio under 2.7" not met, every limit of the table within): "Limits past" said "No
    # limit was past." under the ask marked not met
    view = {**VIEW, "fea": {**VIEW["fea"], "rows": [r for r in VIEW["fea"]["rows"]
                                                    if r["key"] != "fea_min_scaled_jacobian"]}}
    out = _result(requirement_caveats=[{"kind": FR.MEASURED_VERDICT, "outcome": "concerns", "rule": "VER-2",
                                        "rules_version": 1, "missed": MISSED[:1], "asks": MR.asks_tally(REP)}])
    lines = FR.signoff_lines(out.result)
    facts = facts_of(lines, part="bracket", when="14 December 2026", purpose="Structural analysis (FEA)",
                     requirements=REP, view=view)
    page = signoff_html(facts)
    assert facts["past"] == [] and "No limit was past." not in page
    assert "None of the limits in the table was past. The thing you asked for that was not met is listed above." in page
    # nothing asked and nothing past: as before
    assert "No limit was past." in signoff_html({**facts, "asks": []})


def test_a_flow_mesh_prints_its_measures_with_the_faces_past_the_limit():
    view = {"engine": "snappy", "metrics": {
        "non_ortho": {"label": "non-orthogonality", "unit": "°", "limit": 70, "max": 74.2,
                      "spread": {"noun": "face", "n": 50000, "past": 12}},
        "skewness": {"label": "skewness", "unit": "", "limit": 4, "max": 2.1,
                     "spread": {"noun": "face", "n": 52000, "past": 0}}}}
    lines = {"past": [{"key": "max_non_ortho", "words": "Worst non-orthogonality: measured 74.2, limit at most 70"}],
             "notes": [], "verdict": "Verdict: passed, with notes", "engine": "Engine: Cube mesh (snappyHexMesh)",
             "size": "Size: 51,000 cells.", "checked": ""}
    facts = facts_of(lines, part="duct", when="1 May 2026", purpose="Flow analysis (CFD)", requirements=None,
                     view=view)
    page = signoff_html(facts)
    assert "at most 70°" in page and "12 of 50,000 faces" in page and "none" in page
    assert page.count("(12 faces past the limit)") == 1
    assert facts["route"] == "Cube mesh (snappyHexMesh)"
    assert "What you asked for" not in page                             # nothing typed: no empty section


def test_a_run_that_delivered_nothing_has_no_report(tmp_path):
    from meshpipeline.application.signoff_delivery import report_html
    failed = _result(status=JobStatus.failed, failed_reason=FailedReason.unhandled).result
    assert report_html(failed, workspace=tmp_path) == ""
    assert FR.signoff_lines(failed)["past"] == []


def test_the_worker_reads_the_report_from_the_workspace(tmp_path):
    from meshpipeline.application.signoff_delivery import report_html
    (tmp_path / "mesh_manifest.json").write_text(json.dumps({"quality": {"requirements": REP}}))
    (tmp_path / VIEW_FILE).write_text(json.dumps(VIEW))
    page = report_html(_result().result, workspace=tmp_path, geometry_name="uploads/bracket_v3.step")
    assert "<dd>bracket_v3</dd>" in page
    for a in asks_of(REP):
        assert page.count(escape(a["words"])) == 1
    assert "4 of 1,944 elements" in page


def test_the_kept_view_is_small():
    payload = {"engine": "gmsh", "quality": {"cell_count": 10}, "surface": {
        "fea": {"summary": "10 tetrahedra", "check": {"outcome": "pass", "rows": [
            {"key": "k", "ok": True, "places": {"worst": [[0, 0, 0, 1]]}}]}},
        "quality_fields": {"metrics": {"aspect_ratio": {"label": "a", "limit": 5, "spread": {
            "n": 10, "past": 0, "noun": "element", "worst": [[0, 0, 0, 1]], "counts": [10]}}},
            "patches": {"wall": {"aspect_ratio_b64": "AAAA"}}}}}
    v = view_facts(payload)
    assert v["fea"]["rows"] == [{"key": "k", "ok": True}]
    assert v["metrics"]["aspect_ratio"]["spread"] == {"n": 10, "past": 0, "noun": "element"}
    assert "patches" not in json.dumps(v) and v["cells"] == 10


def test_the_download_menu_names_it():
    from meshpipeline.api.v1.simulation import _artifact_label
    from meshpipeline.application.delivery_manifest import _CUSTOMER_VISIBLE
    from meshpipeline.persistence.models import ArtifactType
    assert _artifact_label(ArtifactType.signoff_report, "gmsh") == "Sign-off report (.html)"
    assert "signoff_report" in _CUSTOMER_VISIBLE
