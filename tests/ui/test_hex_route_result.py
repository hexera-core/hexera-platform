# Responsibility: Verify RESULT-4 and RESULT-5 in a real browser on a REAL hex-route result (tests/hex_route_case.py:
#                 the worker's own model route, delivery and viewer hook on the made-up "foot" part, whose thin foot
#                 leaves a row past its limit whatever the mesher does) opened
#                 as the dev build opens one after its run: every solid row past a limit is in the panel with its count
#                 and takes the view to its elements (outlined, the rest dimmed, each ringed, "Esc to go back"), the
#                 card, the histogram, the problem areas and the hint say the same count of ALL the elements, Esc comes
#                 back; and the sign-off report names a solid mesh with every count past a limit filled in. RESULT-6:
#                 the elements are framed whole, clear of the card and of every edge, on a narrow and a wide canvas;
#                 rings only while they help find them (RINGS_MAX at most). A mixed model's rows count the kinds they
#                 are read on.
# Boundaries: nothing in the payload is written by hand; only the network is stood in for. NO COUNT IS PINNED: every
#             number is read from the run's own rows and the delivered deck (the mesher is free to change them).
#             Screenshots are saved when FEATURE_SHOTS names a folder.
from __future__ import annotations

import base64
import json

import numpy as np
import pytest
from conftest import assert_clean
from test_result_panel import _open
from test_worst_elements import _clear_of_card, _counts, _shot, _state

pytestmark = pytest.mark.ui
pytest.importorskip("gmsh")
pytest.importorskip("OCP")


@pytest.fixture(scope="module")
def hexa(tmp_path_factory):
    from tests.hex_route_case import FOOT_SIZE_MM, hex_result
    ws = tmp_path_factory.mktemp("foot")
    _rec, surf = hex_result(ws, size_mm=FOOT_SIZE_MM, part="foot")
    surf["is_mesh"] = True                                    # as application/viewer_payload marks a delivered mesh
    return ws, surf


#: the most elements ringed one by one (ui/js/viewer/viewer.js RINGS_MAX): past it the outlines carry them
RINGS_MAX = 24


def _rings(n: int, outlined: int = 1) -> int:
    """The rings a jump to `n` elements draws: one each up to RINGS_MAX; past it none while faces of theirs are
    outlined, else the RINGS_MAX worst (the rings are then the only mark)."""
    return n if n <= RINGS_MAX else 0 if outlined else RINGS_MAX


@pytest.fixture(scope="module")
def plate(tmp_path_factory):
    from tests.hex_route_case import hex_result
    ws = tmp_path_factory.mktemp("plate")
    rec, surf = hex_result(ws, size_mm=6.0)
    surf["is_mesh"] = True
    return ws, rec, surf


@pytest.fixture(scope="module")
def mixed(tmp_path_factory):
    from tests.hex_route_case import hex_result
    ws = tmp_path_factory.mktemp("mixed")
    rec, surf = hex_result(ws, size_mm=6.0, mm_per_unit=0.02)
    surf["is_mesh"] = True
    return ws, rec, surf


def _past(surf):
    return [r for r in surf["fea"]["check"]["rows"] if r.get("ok") is False and not r.get("told")]


def _a_face_within(surf, row):
    """(patch, index) of a drawn face whose element is within the row's limit: one the jump must dim."""
    m = surf["quality_fields"]["metrics"][row["metric"]]
    for name, p in surf["quality_fields"]["patches"].items():
        v = np.frombuffer(base64.b64decode(p[f"{row['metric']}_b64"]), dtype="<f4")
        ok = np.flatnonzero(v >= m["limit"] if m.get("low") else v <= m["limit"])
        if len(ok):
            return name, int(ok[0])
    raise AssertionError("every drawn face is past the limit: nothing to dim")


def _rows(live, job):
    return live.evaluate(f"""(() => {{ const d = document.querySelector('#viewer-{job} .rp-notes'); d.open = true;
      return [...d.querySelectorAll('.rp-kind')].map(k => ({{tag: k.tagName, key: k.dataset.row || '',
        cnt: (k.querySelector('.rp-cnt') || {{}}).textContent || ''}})); }})()""")


def test_every_row_past_a_limit_is_listed_with_its_count_and_goes_to_its_elements(live, hexa):
    _ws, surf = hexa
    past = {r["key"]: r for r in _past(surf)}
    assert "solid_aspect" in past, "the foot part must leave the edge-ratio row past (tests/hex_route_case.py)"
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
    row = past["solid_aspect"]
    patch, face = _a_face_within(surf, row)
    dim0 = live.evaluate(f"window._vdbg['{job}:heat'].colorOf('{patch}', {face})")
    live.evaluate(f"document.querySelector('#viewer-{job} .rp-past[data-row=\"solid_aspect\"]').click()")
    live.wait_for(f"!window._vdbg['{job}:heat'].flying()", timeout=10, what="the glide to land")
    on = _state(live, job)
    n = row["past_count"]
    assert on["active"] == "solid_aspect" and on["pressed"] == "true", on
    # the elements past the limit: their skin faces outlined, each element ringed, the hint with the row's count
    assert on["sel"]["outlined"] > 0 and on["sel"]["points"] == n and on["rings"] == _rings(n, on["sel"]["outlined"]), on
    assert on["hint"].startswith(words(n)) and on["hint"].endswith("Esc to go back"), on
    assert on["focal"] != before["focal"] or on["dist"] != before["dist"], (before, on)
    dim = live.evaluate(f"window._vdbg['{job}:heat'].colorOf('{patch}', {face})")
    assert dim and dim0 and max(dim) < max(dim0), (dim0, dim)     # (a face of an element within the limit)
    # ONE NUMBER, OF ALL THE ELEMENTS: the card, the histogram, every problem area, the row and the hint
    said = _counts(live, job)
    assert said["line"] == said["row"] == words(n) and said["hint"].startswith(said["row"]), said
    assert sum(said["areas"]) == n, said
    of = row["past_of"]
    assert on["words"] == f"{of - n:,} of {of:,} elements within the limit", on
    # RESULT-6: framed whole, clear of the card and of every edge, on this narrow canvas too
    _clear_of_card(live, job)
    _shot(live, "v3fix_jump.png")
    live.press("Escape", vk=27)
    live.wait_for(f"!window._vdbg['{job}:heat'].flying()", timeout=10, what="the glide back")
    off = _state(live, job)
    assert off["sel"] is None and off["pressed"] == "false" and off["rings"] == 0, off
    # any other row past its limit goes to its elements the same way
    for key in [k for k in past if k != "solid_aspect"]:
        live.evaluate(f"document.querySelector('#viewer-{job} .rp-past[data-row=\"{key}\"]').click()")
        live.wait_for(f"!window._vdbg['{job}:heat'].flying()", timeout=10, what="the glide to land")
        st = _state(live, job)
        n = past[key]["past_count"]
        assert st["sel"]["key"] == key and st["sel"]["points"] == n and st["rings"] == _rings(n, st["sel"]["outlined"]), st
        assert st["hint"].startswith(words(n)), st
        _clear_of_card(live, job)
        live.press("Escape", vk=27)
        assert live.evaluate(f"window._vdbg['{job}:heat'].selection()") is None
    assert_clean(live, "a real hex-route result's rows")


def test_the_sign_off_report_of_a_real_hex_result(live, hexa, monkeypatch):
    _ws, surf = hexa
    from meshpipeline.application.signoff_delivery import build_id
    from meshpipeline.engines.mesh_requirements import line
    from meshpipeline.render.signoff_report import facts_of, signoff_html, view_facts
    monkeypatch.delenv("MESH_SOURCE_TREE", raising=False)
    from tests.hex_route_case import deck_kinds
    kinds = deck_kinds(_ws)
    total = sum(kinds.values())
    ask = {"id": "parts", "asked": "Part_1 as a hex solid", "met": True, "delivered": f"{total:,} hexahedra"}
    lines = {"past": [{"key": r["key"], "words": r["words"]} for r in _past(surf)],
             "notes": ["From your notes: Each part as you set it: " + line(ask)],
             "verdict": "Verdict: delivered with concerns", "engine": "Engine: Swept hex mesh (hexahedra)",
             "size": f"{total:,} elements", "checked": ""}
    html = signoff_html(facts_of(lines, part="made_up", when="12 December 2026", purpose="Structural analysis (FEA)",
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
    assert got["mesh"].startswith("Solid mesh"), got["mesh"]
    if set(kinds) == {"CHEXA"}:
        assert got["mesh"] == "Solid mesh (hexahedra)", got["mesh"]
    rows = _past(surf)
    assert rows and "-" not in got["past"], got["past"]
    for r in rows:
        assert f"{r['past_count']:,} of {r['past_of']:,} elements" in got["past"], (r["key"], got["past"])
    assert not any(ln.rstrip().endswith(":") for ln in got["text"].splitlines()), got["text"]
    assert "Build" not in got["footer"] and "unknown" not in got["text"], got["footer"]
    _shot(live, "v3fix_report.png")
    live.evaluate("document.getElementById('hx-report').remove()")
    assert_clean(live, "the sign-off report")


def _jumps_on_a_wide_canvas(live, job, surf, shot=None):
    """Every row past a limit, chosen on a 1920 x 1080 canvas: framed clear of the card, rings by the rule."""
    past = {r["key"]: r for r in _past(surf)}
    live._send("Emulation.setDeviceMetricsOverride", {"width": 1920, "height": 1080, "deviceScaleFactor": 1,
                                                       "mobile": False})
    try:
        _open(live, job, surf, {"metrics": {"pass": True}, "files": [], "notes": [],
                                "withNotes": [r["words"] for r in past.values()]})
        _rows(live, job)
        w = live.evaluate(f"document.getElementById('v-canvas-{job}').clientWidth")
        assert w > 900, w
        for key, r in past.items():
            live.evaluate(f"document.querySelector('#viewer-{job} .rp-past[data-row=\"{key}\"]').click()")
            live.wait_for(f"!window._vdbg['{job}:heat'].flying()", timeout=10, what="the glide to land")
            st = _state(live, job)
            n = r["past_count"]
            assert st["sel"]["key"] == key and st["sel"]["points"] == n and st["rings"] == _rings(n, st["sel"]["outlined"]), st
            assert st["hint"].startswith(f"{n:,} element"), st
            _clear_of_card(live, job)
            if shot and key == "solid_aspect":
                _shot(live, shot)
            live.press("Escape", vk=27)
            live.wait_for(f"!window._vdbg['{job}:heat'].flying()", timeout=10, what="the glide back")
            assert live.evaluate(f"window._vdbg['{job}:heat'].selection()") is None
    finally:
        live._send("Emulation.clearDeviceMetricsOverride", {})
    return past


def test_on_a_wide_canvas_the_jump_frames_the_foot_parts_elements_clear_of_the_card(live, hexa):
    _ws, surf = hexa
    past = _jumps_on_a_wide_canvas(live, "hx-wide", surf, shot="v3fix_foot_jump_wide.png")
    assert "solid_aspect" in past, "the foot part must leave the edge-ratio row past (tests/hex_route_case.py)"
    assert_clean(live, "the jump on a wide canvas")


def test_on_a_wide_canvas_the_plates_rows_frame_clear_of_the_card(live, plate):
    # the plate's rows are whatever the mesher leaves (none required): each one there frames the same way
    _ws, _rec, surf = plate
    _jumps_on_a_wide_canvas(live, "hx-plate-wide", surf, shot="v3fix_jump_wide.png")
    assert_clean(live, "the plate's rows on a wide canvas")


def test_a_mixed_models_rows_count_the_kinds_they_apply_to_and_go_to_them(live, mixed):
    from tests.hex_route_case import deck_kinds
    ws, rec, surf = mixed
    by = deck_kinds(ws)
    # which kinds, and how many, is the mesher's: only "more than one kind" is needed (see the unit test)
    assert len(by) >= 2 and rec["solid_quality"]["by_kind"] == by, by
    of_kinds = lambda *k: sum(by.get(x, 0) for x in k)  # noqa: E731
    # what each count is OF: the kinds its measure is read on (an edge ratio of the hexahedra and wedges, the
    # tetrahedra's scaled Jacobian of the tetrahedra and pyramids, a corner angle of the elements with such faces)
    quads, trias = ("CHEXA", "CPENTA", "CPYRAM"), ("CPENTA", "CTETRA", "CPYRAM")
    of = {"solid_aspect": of_kinds("CHEXA", "CPENTA"), "fea_min_scaled_jacobian": of_kinds("CHEXA", "CPENTA"),
          "solid_scaled_jacobian_tet": of_kinds("CTETRA", "CPYRAM"),
          "solid_min_angle_quad": of_kinds(*quads), "solid_max_angle_quad": of_kinds(*quads),
          "solid_warp_deg": of_kinds(*quads),
          "solid_min_angle_tria": of_kinds(*trias), "solid_max_angle_tria": of_kinds(*trias)}
    past = {r["key"]: r for r in _past(surf) if r["key"] in of}
    job = "hx-mixed"
    _open(live, job, surf, {"metrics": {"pass": True}, "files": [], "notes": [],
                            "withNotes": [r["words"] for r in past.values()]})
    rows = {r["key"]: r for r in _rows(live, job)}
    words = lambda n: f"{n:,} element{'' if n == 1 else 's'} past the limit"  # noqa: E731
    shot = "solid_scaled_jacobian_tet" if "solid_scaled_jacobian_tet" in past else next(iter(past), None)
    for key, r in past.items():
        n = r["past_count"]
        assert rows.get(key, {}).get("tag") == "BUTTON" and rows[key]["cnt"] == words(n), (key, rows)
        assert r["past_of"] == of[key], (key, r["past_of"], of[key])
        live.evaluate(f"document.querySelector('#viewer-{job} .rp-past[data-row=\"{key}\"]').click()")
        live.wait_for(f"!window._vdbg['{job}:heat'].flying()", timeout=10, what="the glide to land")
        st = _state(live, job)
        assert st["sel"]["key"] == key and st["sel"]["points"] == n and st["rings"] == _rings(n, st["sel"]["outlined"]), (key, st)
        assert st["hint"].startswith(words(n)) and st["hint"].endswith("Esc to go back"), st
        # the histogram says the same count, of the kinds the measure is read on
        assert st["words"] == f"{of[key] - n:,} of {of[key]:,} elements within the limit", (key, st["words"])
        said = _counts(live, job)
        assert said["line"] == words(n) and sum(said["areas"]) <= n, (key, said)
        _clear_of_card(live, job)
        if key == shot:
            _shot(live, "v3fix_mixed_jump.png")
        live.press("Escape", vk=27)
        live.wait_for(f"!window._vdbg['{job}:heat'].flying()", timeout=10, what="the glide back")
        assert live.evaluate(f"window._vdbg['{job}:heat'].selection()") is None
    from meshpipeline.render.signoff_report import facts_of, view_facts
    facts = facts_of({"past": [], "notes": [], "verdict": "", "engine": "", "size": "", "checked": ""}, part="x",
                     when="", purpose="", requirements=None, view=view_facts({"engine": "gmsh", "surface": surf}))
    # the report names what the mesh holds, in the result's own kind words
    kind = {"CHEXA": "hexahedra", "CPENTA": "wedges", "CTETRA": "tetrahedra", "CPYRAM": "pyramids"}
    assert set(facts["route"][len("Solid mesh ("):-1].split(", ")) == {kind[k] for k in by}, facts["route"]
    assert_clean(live, "a mixed model's rows")
