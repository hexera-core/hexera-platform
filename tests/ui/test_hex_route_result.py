# Responsibility: Verify RESULT-4 and RESULT-5 in a real browser on a REAL hex-route result (tests/hex_route_case.py:
#                 the worker's own model route, delivery and viewer hook on the made-up "foot" part, whose thin foot
#                 leaves a row past its limit whatever the mesher does) opened
#                 as the dev build opens one after its run: every solid row past a limit is in the panel with its count
#                 and takes the view to its elements (outlined, the rest dimmed, each ringed, "Esc to go back"), the
#                 card, the histogram, the problem areas and the hint say the same count of ALL the elements, Esc comes
#                 back; and the sign-off report names a solid mesh with every count past a limit filled in.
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
from test_worst_elements import _counts, _shot, _state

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
    assert on["sel"]["outlined"] > 0 and on["sel"]["points"] == n == on["rings"], on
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
        assert st["sel"]["key"] == key and st["sel"]["points"] == past[key]["past_count"] == st["rings"], st
        assert st["hint"].startswith(words(past[key]["past_count"])), st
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
