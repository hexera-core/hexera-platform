# Responsibility: Verify RESULT-4 and RESULT-5 in a real browser on a REAL hex-route result (tests/hex_route_case.py:
#                 the worker's own model route, delivery and viewer hook on a made-up plate of 1,153 hexahedra) opened
#                 as the dev build opens one after its run: every solid row past a limit is in the panel with its count
#                 and takes the view to its elements (outlined, the rest dimmed, each ringed, "Esc to go back"), the
#                 card, the histogram, the problem areas and the hint say the same count of ALL the elements, Esc comes
#                 back; and the sign-off report names a solid mesh with every count past a limit filled in.
# Boundaries: nothing in the payload is written by hand; only the network is stood in for. Screenshots are saved when
#             FEATURE_SHOTS names a folder.
from __future__ import annotations

import json

import pytest
from conftest import assert_clean
from test_result_panel import _open
from test_worst_elements import _clear_of_card, _counts, _shot, _state

pytestmark = pytest.mark.ui
pytest.importorskip("gmsh")
pytest.importorskip("OCP")


@pytest.fixture(scope="module")
def hexa(tmp_path_factory):
    from tests.hex_route_case import hex_result
    ws = tmp_path_factory.mktemp("hex6")
    _rec, surf = hex_result(ws, size_mm=6.0)
    surf["is_mesh"] = True                                    # as application/viewer_payload marks a delivered mesh
    return ws, surf


@pytest.fixture(scope="module")
def mixed(tmp_path_factory):
    """The same plate squeezed to 2% of its size: it cannot sweep, and the hex route makes a mixed model of hexahedra,
    wedges, pyramids and tetrahedra (1,106 elements)."""
    from tests.hex_route_case import hex_result
    ws = tmp_path_factory.mktemp("mixed")
    rec, surf = hex_result(ws, size_mm=6.0, mm_per_unit=0.02)
    surf["is_mesh"] = True
    return rec, surf


def _past(surf):
    return [r for r in surf["fea"]["check"]["rows"] if r.get("ok") is False and not r.get("told")]


def _rows(live, job):
    return live.evaluate(f"""(() => {{ const d = document.querySelector('#viewer-{job} .rp-notes'); d.open = true;
      return [...d.querySelectorAll('.rp-kind')].map(k => ({{tag: k.tagName, key: k.dataset.row || '',
        cnt: (k.querySelector('.rp-cnt') || {{}}).textContent || ''}})); }})()""")


def test_every_row_past_a_limit_is_listed_with_its_count_and_goes_to_its_elements(live, hexa):
    _ws, surf = hexa
    past = {r["key"]: r for r in _past(surf)}
    assert set(past) == {"solid_aspect", "solid_max_angle_quad", "solid_warp_deg"}
    # opened as after its run: the run's own closing rows are the chat's, so the panel lists the quality rows only -
    # those must carry their count and the way to their elements (dev, 12 Dec: the panel listed none)
    job = "hx-real"
    _open(live, job, surf, {"metrics": {"pass": True}, "files": [], "notes": [],
                            "withNotes": [r["words"] for r in past.values()]})
    rows = {r["key"]: r for r in _rows(live, job)}
    words = lambda n: f"{n:,} element{'' if n == 1 else 's'} past the limit"  # noqa: E731
    for key, r in past.items():
        assert rows.get(key, {}).get("tag") == "BUTTON" and rows[key]["cnt"] == words(r["past_count"]), (key, rows)
    _shot(live, "v3fix_panel_row.png")

    before = _state(live, job)
    # a face's own colour under the measure, before the jump dims the rest
    live.evaluate(f"window._vdbg['{job}:heat'].set('solid_aspect')")
    dim0 = live.evaluate(f"window._vdbg['{job}:heat'].colorOf('Part_1', 0)")
    row = past["solid_aspect"]
    live.evaluate(f"document.querySelector('#viewer-{job} .rp-past[data-row=\"solid_aspect\"]').click()")
    live.wait_for(f"!window._vdbg['{job}:heat'].flying()", timeout=10, what="the glide to land")
    on = _state(live, job)
    n = row["past_count"]
    assert on["active"] == "solid_aspect" and on["pressed"] == "true", on
    # the elements past the limit: their skin faces outlined, each element ringed, the hint with the row's count
    assert on["sel"]["outlined"] > 0 and on["sel"]["points"] == n == on["rings"], on
    assert on["hint"].startswith(words(n)) and on["hint"].endswith("Esc to go back"), on
    assert on["focal"] != before["focal"] or on["dist"] != before["dist"], (before, on)
    dim = live.evaluate(f"window._vdbg['{job}:heat'].colorOf('Part_1', 0)")
    assert dim and dim0 and max(dim) < max(dim0), (dim0, dim)     # (face 0 is far from the elements past it)
    # ONE NUMBER, OF ALL 1,153 HEXAHEDRA: the card, the histogram, every problem area, the row and the hint
    said = _counts(live, job)
    assert said["line"] == said["row"] == words(n) and said["hint"].startswith(said["row"]), said
    assert sum(said["areas"]) == n, said
    assert on["words"] == f"{1153 - n:,} of 1,153 elements within the limit", on
    # RESULT-6: these eight elements sit all round the plate - framed whole, clear of the card and of every edge, on
    # this narrow canvas too (the zoom-out stop held the camera too close: part of them ran off the left edge)
    _clear_of_card(live, job)
    _shot(live, "v3fix_jump.png")
    live.press("Escape", vk=27)
    live.wait_for(f"!window._vdbg['{job}:heat'].flying()", timeout=10, what="the glide back")
    off = _state(live, job)
    assert off["sel"] is None and off["pressed"] == "false" and off["rings"] == 0, off
    # the other two rows go to theirs the same way
    for key in ("solid_max_angle_quad", "solid_warp_deg"):
        live.evaluate(f"document.querySelector('#viewer-{job} .rp-past[data-row=\"{key}\"]').click()")
        live.wait_for(f"!window._vdbg['{job}:heat'].flying()", timeout=10, what="the glide to land")
        st = _state(live, job)
        assert st["sel"]["key"] == key and st["sel"]["points"] == past[key]["past_count"] == st["rings"], st
        assert st["hint"].startswith(words(past[key]["past_count"])), st
        _clear_of_card(live, job)
        live.press("Escape", vk=27)
        assert live.evaluate(f"window._vdbg['{job}:heat'].selection()") is None
    assert_clean(live, "a real hex-route result's rows")


def test_on_a_wide_canvas_the_jump_frames_every_element_clear_of_the_card(live, hexa):
    _ws, surf = hexa
    past = {r["key"]: r for r in _past(surf)}
    live._send("Emulation.setDeviceMetricsOverride", {"width": 1920, "height": 1080, "deviceScaleFactor": 1,
                                                       "mobile": False})
    try:
        job = "hx-wide"
        _open(live, job, surf, {"metrics": {"pass": True}, "files": [], "notes": [],
                                "withNotes": [r["words"] for r in past.values()]})
        _rows(live, job)
        w = live.evaluate(f"document.getElementById('v-canvas-{job}').clientWidth")
        assert w > 900, w
        for key, r in past.items():
            live.evaluate(f"document.querySelector('#viewer-{job} .rp-past[data-row=\"{key}\"]').click()")
            live.wait_for(f"!window._vdbg['{job}:heat'].flying()", timeout=10, what="the glide to land")
            st = _state(live, job)
            assert st["sel"]["key"] == key and st["sel"]["points"] == r["past_count"] == st["rings"], st
            _clear_of_card(live, job)
            if key == "solid_aspect":
                _shot(live, "v3fix_jump_wide.png")
            live.press("Escape", vk=27)
            live.wait_for(f"!window._vdbg['{job}:heat'].flying()", timeout=10, what="the glide back")
            assert live.evaluate(f"window._vdbg['{job}:heat'].selection()") is None
    finally:
        live._send("Emulation.clearDeviceMetricsOverride", {})
    assert_clean(live, "the jump on a wide canvas")


def test_the_sign_off_report_of_a_real_hex_result(live, hexa, monkeypatch):
    _ws, surf = hexa
    from meshpipeline.application.signoff_delivery import build_id
    from meshpipeline.engines.mesh_requirements import line
    from meshpipeline.render.signoff_report import facts_of, signoff_html, view_facts
    monkeypatch.delenv("MESH_SOURCE_TREE", raising=False)
    ask = {"id": "parts", "asked": "Part_1 as a hex solid", "met": True, "delivered": "1,153 hexahedra"}
    lines = {"past": [{"key": r["key"], "words": r["words"]} for r in _past(surf)],
             "notes": ["From your notes: Each part as you set it: " + line(ask)],
             "verdict": "Verdict: delivered with concerns", "engine": "Engine: Swept hex mesh (hexahedra)",
             "size": "1,153 elements", "checked": ""}
    html = signoff_html(facts_of(lines, part="ch_sunk", when="12 December 2026", purpose="Structural analysis (FEA)",
                                 requirements={"rows": [ask]}, view=view_facts({"engine": "gmsh", "surface": surf}), build=build_id()))
    live.evaluate("""(() => { const f = document.createElement('iframe'); f.id = 'hx-report';
      f.style.cssText = 'position:fixed;inset:0;width:100vw;height:100vh;border:0;background:#fff;z-index:99999';
      f.srcdoc = __H__; document.body.appendChild(f); })()""".replace("__H__", json.dumps(html)))
    live.wait_for("(() => { const f = document.getElementById('hx-report'); return f && f.contentDocument"
                  " && f.contentDocument.querySelector('table'); })()", timeout=10, what="the report")
    got = live.evaluate("""(() => { const d = document.getElementById('hx-report').contentDocument;
      const dl = {}; d.querySelectorAll('dl dt').forEach(t => { dl[t.textContent] = t.nextElementSibling.textContent; });
      const q = [...d.querySelectorAll('section')].find(s => s.querySelector('h2').textContent.startsWith('Quality'));
      return {mesh: dl['Mesh'], past: [...q.querySelectorAll('tr')].slice(1).map(tr => tr.cells[3].textContent),
              text: d.body.innerText, footer: (d.querySelector('footer') || {}).textContent || ''}; })()""")
    assert got["mesh"] == "Solid mesh (hexahedra)", got["mesh"]
    assert "-" not in got["past"] and "8 of 1,153 elements" in got["past"], got["past"]
    assert not any(ln.rstrip().endswith(":") for ln in got["text"].splitlines()), got["text"]
    assert "Build" not in got["footer"] and "unknown" not in got["text"], got["footer"]
    _shot(live, "v3fix_report.png")
    live.evaluate("document.getElementById('hx-report').remove()")
    assert_clean(live, "the sign-off report")


def test_a_mixed_models_rows_count_the_kinds_they_apply_to_and_go_to_them(live, mixed):
    rec, surf = mixed
    by_kind = rec["solid_quality"]["by_kind"]
    assert set(by_kind) == {"CHEXA", "CPENTA", "CTETRA", "CPYRAM"}
    past = {r["key"]: r for r in _past(surf)}
    assert len(past) >= 5, sorted(past)
    job = "hx-mixed"
    _open(live, job, surf, {"metrics": {"pass": True}, "files": [], "notes": [],
                            "withNotes": [r["words"] for r in past.values()]})
    rows = {r["key"]: r for r in _rows(live, job)}
    words = lambda n: f"{n:,} element{'' if n == 1 else 's'} past the limit"  # noqa: E731
    # what each count is OF: the kinds its measure is read on (an edge ratio of the hexahedra and wedges, the
    # tetrahedra's scaled Jacobian of the tetrahedra and pyramids, a corner angle of the elements with such faces)
    of = {"solid_aspect": by_kind["CHEXA"] + by_kind["CPENTA"], "fea_min_scaled_jacobian": by_kind["CHEXA"] + by_kind["CPENTA"],
          "solid_scaled_jacobian_tet": by_kind["CTETRA"] + by_kind["CPYRAM"],
          "solid_min_angle_quad": by_kind["CHEXA"] + by_kind["CPENTA"] + by_kind["CPYRAM"],
          "solid_max_angle_quad": by_kind["CHEXA"] + by_kind["CPENTA"] + by_kind["CPYRAM"],
          "solid_min_angle_tria": by_kind["CPENTA"] + by_kind["CTETRA"] + by_kind["CPYRAM"],
          "solid_max_angle_tria": by_kind["CPENTA"] + by_kind["CTETRA"] + by_kind["CPYRAM"]}
    for key, r in past.items():
        n = r["past_count"]
        assert rows.get(key, {}).get("tag") == "BUTTON" and rows[key]["cnt"] == words(n), (key, rows)
        assert r["past_of"] == of[key], (key, r["past_of"], of[key])
        live.evaluate(f"document.querySelector('#viewer-{job} .rp-past[data-row=\"{key}\"]').click()")
        live.wait_for(f"!window._vdbg['{job}:heat'].flying()", timeout=10, what="the glide to land")
        st = _state(live, job)
        assert st["sel"]["key"] == key and st["sel"]["points"] == n == st["rings"], (key, st)
        assert st["hint"].startswith(words(n)) and st["hint"].endswith("Esc to go back"), st
        # the histogram says the same count, of the kinds the measure is read on
        assert st["words"] == f"{of[key] - n:,} of {of[key]:,} elements within the limit", (key, st["words"])
        said = _counts(live, job)
        assert said["line"] == words(n) and sum(said["areas"]) <= n, (key, said)
        _clear_of_card(live, job)
        if key == "solid_scaled_jacobian_tet":
            _shot(live, "v3fix_mixed_jump.png")
        live.press("Escape", vk=27)
        live.wait_for(f"!window._vdbg['{job}:heat'].flying()", timeout=10, what="the glide back")
        assert live.evaluate(f"window._vdbg['{job}:heat'].selection()") is None
    from meshpipeline.render.signoff_report import facts_of, view_facts
    facts = facts_of({"past": [], "notes": [], "verdict": "", "engine": "", "size": "", "checked": ""}, part="x",
                     when="", purpose="", requirements=None, view=view_facts({"engine": "gmsh", "surface": surf}))
    # the report names what the mesh holds, in the result's own kind words
    assert facts["route"] == "Solid mesh (hexahedra, wedges, tetrahedra, pyramids)", facts["route"]
    assert_clean(live, "a mixed model's rows")


# ------------------------------------------------------------------ batch 2: typed limits, Check against ----
LIMIT = ("edge ratio under 4", "aspect_ratio", "<=", 4.0)


@pytest.fixture(scope="module")
def typed(tmp_path_factory):
    """The 6 mm hex plate and the mixed model, each with "edge ratio under 4" in the notes."""
    from tests.hex_route_case import hex_result
    out = {}
    for name, mpu in (("hexa", 1.0), ("mixed", 0.02)):
        ws = tmp_path_factory.mktemp(f"typed_{name}")
        rec, surf = hex_result(ws, size_mm=6.0, mm_per_unit=mpu, limits=(LIMIT,))
        surf["is_mesh"] = True
        out[name] = (ws, rec, surf)
    return out


def _typed_state(live, job: str) -> dict:
    return live.evaluate(f"""(() => {{ const v = document.getElementById('viewer-{job}'), h = window._vdbg['{job}:heat'];
      return {{sel: h.selection(), active: h.active(), hint: document.getElementById('v-hint-{job}').textContent,
               line: !!v.querySelector('.v-legend .v-hist .hl'),
               lim: (v.querySelector('.v-legend .lim') || {{}}).textContent || '',
               words: (v.querySelector('.v-legend .v-hist .hw') || {{}}).textContent || '',
               over: (v.querySelector('.v-legend .over') || {{}}).textContent || '',
               rings: v.querySelectorAll('.v-selpts circle').length}}; }})()""")


@pytest.mark.parametrize("case", ["hexa", "mixed"])
def test_a_typed_limit_on_a_hex_result_goes_to_every_element_past_it(live, typed, case):
    import json
    ws, rec, surf = typed[case]
    ask = next(r for r in json.loads((ws / "quality.json").read_text())["requirements"]["rows"]
               if r["field"] == "limit:aspect_ratio")
    n, key = ask["outside"], f"asked_{ask['id']}"
    total = sum(rec["solid_quality"]["by_kind"].values())
    assert 0 < n < total
    job = f"hx-typed-{case}"
    _open(live, job, surf, {"metrics": {"pass": True}, "files": [], "notes": [], "outcome": "asks_not_met",
                            "asks": {"missed": 1, "total": 1}})
    rows = {r["key"]: r for r in _rows(live, job)}
    cnt = f"{n:,} element{'' if n == 1 else 's'} past your limit"
    assert rows.get(key, {}).get("tag") == "BUTTON" and rows[key]["cnt"] == cnt, rows
    heat = f"window._vdbg['{job}:heat']"
    live.evaluate(f"document.querySelector('#viewer-{job} .rp-past[data-row=\"{key}\"]').click()")
    live.wait_for(f"{heat}.selection() && !{heat}.flying()", timeout=10, what="the glide to the typed limit")
    on = _typed_state(live, job)
    metric = "solid_aspect" if case == "hexa" else f"solid_asked_{ask['id']}"
    # every element past the user's 4 ringed, framed and counted - the record's count, of every element
    assert on["active"] == metric and on["sel"]["key"] == key and on["sel"]["points"] == n == on["rings"], on
    assert on["hint"] == f"{cnt} · Esc to go back" and on["over"] == cnt, on
    # the scale and the histogram's line are the user's 4 while the row is chosen (the result's own line is 5)
    assert on["line"] and on["lim"].startswith("4") and on["lim"].endswith("limit"), on
    assert on["words"] == f"{total - n:,} of {total:,} elements within your limit", on
    assert live.evaluate(f"{heat}.spread('{metric}').past") == n
    _clear_of_card(live, job)
    _shot(live, f"batch2_typed_limit_{case}.png")
    live.press("Escape", vk=27)
    live.wait_for(f"!{heat}.selection() && !{heat}.flying()", timeout=10, what="back")
    if case == "hexa":
        # back: the result's own edge ratio, its own line and count again
        own = surf["quality_fields"]["metrics"]["solid_aspect"]["spread"]["past"]
        assert live.evaluate(f"{heat}.spread('solid_aspect').past") == own
    assert_clean(live, f"a typed limit on a hex-route result ({case})")


def _panel(live, job: str) -> dict:
    return live.evaluate(f"""(() => {{ const v = document.getElementById('viewer-{job}');
      const sel = v.querySelector('.rp-checksel'), d = v.querySelector('.rp-notes'); if (d) d.open = true;
      return {{options: sel ? [...sel.options].map(o => o.value) : null,
               note: (v.querySelector('.rp-checknote') || {{}}).textContent || '',
               rows: d ? [...d.querySelectorAll('.rp-kind')].map(k => ({{tag: k.tagName, key: k.dataset.row || '',
                 title: (k.querySelector('b') || {{}}).textContent || '',
                 cnt: (k.querySelector('.rp-cnt') || {{}}).textContent || ''}})) : []}}; }})()""")


@pytest.mark.parametrize("case,solver", [("hexa", "nastran"), ("mixed", "nastran"), ("mixed", "abaqus")])
def test_check_against_a_solver_on_a_hex_result_counts_and_jumps_over_every_element(live, typed, case, solver):
    # (no element of these two real models is past Nastran's limits - its rows say so; the mixed model has elements
    # past Abaqus's, so the jumps are driven there)
    _ws, rec, surf = typed[case]
    nas = next(s for s in surf["quality_fields"]["solver_checks"]["solvers"] if s["key"] == solver)
    if solver == "nastran":
        assert nas["elements_past"] == rec["solid_quality"]["nastran_elements"]
    job = f"hx-{solver}-{case}"
    _open(live, job, surf, {"metrics": {"pass": True}, "files": [], "notes": []})
    assert solver in (_panel(live, job)["options"] or []), _panel(live, job)
    live.evaluate(f"""(() => {{ const s = document.querySelector('#viewer-{job} .rp-checksel'); s.value = '{solver}';
      s.dispatchEvent(new Event('change')); }})()""")
    on = _panel(live, job)
    assert on["note"] == "The result stays judged on the run's own limits.", on
    rows = {r["key"]: r for r in on["rows"] if r["key"]}
    past = [c for c in nas["checks"] if c["past"]]
    # each Nastran check past its limit is a jump with its true count, of the model's elements (never skin faces)
    assert {f"check:{solver}:{c['key']}" for c in past} == set(rows), (rows, past)
    heat = f"window._vdbg['{job}:heat']"
    for c in past:
        k = f"check:{solver}:{c['key']}"
        noun = c["elements"] if c["past"] != 1 else c["element"]
        assert rows[k]["tag"] == "BUTTON" and rows[k]["cnt"] == f"{c['past']:,} {noun} past {nas['name']}'s limit", rows[k]
        live.evaluate(f"document.querySelector('#viewer-{job} .rp-past[data-row=\"{k}\"]').click()")
        live.wait_for(f"{heat}.selection() && !{heat}.flying()", timeout=10, what="the glide to Nastran's elements")
        sel = live.evaluate(f"{heat}.selection()")
        assert sel["points"] == min(c["past"], 500), (k, sel)
        _clear_of_card(live, job)
        if c is past[0]:
            _shot(live, f"batch2_{solver}_{case}.png")
        live.press("Escape", vk=27)
        live.wait_for(f"!{heat}.selection() && !{heat}.flying()", timeout=10, what="back")
    # the checks met are said as met, in one line - none hidden
    met = [r for r in on["rows"] if not r["key"]]
    if not past:
        assert [r["title"] for r in met] == [f"Every {nas['name']} check we measure is met ({len(nas['checks'])})"], on
    else:
        assert len(past) == len(nas["checks"]) or (met and met[-1]["title"].startswith("The other ")), on
    assert_clean(live, f"check against {solver} on a hex-route result ({case})")
