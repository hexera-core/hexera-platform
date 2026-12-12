# Responsibility: Verify RESULT-tmp4 in a real browser - a quality row past its limit says how many elements and takes the view to them (coloured by that measure, outlined, the rest dimmed, the camera on them), a second click or Esc comes back; the histogram under the colour scale (its bars, the limit line, one line of words) and a bar that chooses its elements; a model's solid-element row placed by the worker's own places.
# Boundaries: the surface is the backend's own (three unit hexes, the last one sheared past the non-orthogonality limit) with the spread the worker stores; only the network is stood in for. It asserts what the page holds; one screenshot is saved when FEATURE_SHOTS names a folder.
from __future__ import annotations

import base64
import os

import pytest
from conftest import assert_clean
from test_heatmap import _payload
from test_result_panel import _open

pytestmark = pytest.mark.ui

SHOTS = os.environ.get("FEATURE_SHOTS", "")


def _shot(live, name: str) -> None:
    if not SHOTS:
        return
    os.makedirs(SHOTS, exist_ok=True)
    data = live._send("Page.captureScreenshot", {"format": "png"})["data"]
    with open(os.path.join(SHOTS, name), "wb") as fh:
        fh.write(base64.b64decode(data))


def _past(tmp_path) -> dict:
    """The sheared row measured against a 65-degree limit, as a run that asked for 65 ships it: its one internal face
    at 68.2 degrees is past the limit."""
    from meshpipeline.render.face_quality import quality_fields
    surf = _payload(tmp_path)
    surf["quality_fields"] = quality_fields(tmp_path / "constant" / "polyMesh", non_ortho_limit=65.0)
    return surf


def _state(live, job: str) -> dict:
    return live.evaluate(f"""(() => {{ const h = window._vdbg['{job}:heat'];
      const v = document.getElementById('viewer-{job}');
      const row = v.querySelector('.rp-past');
      return {{active: h.active(), sel: h.selection(), flying: h.flying(), focal: h.focal(), dist: h.dist(),
               pressed: row ? row.getAttribute('aria-pressed') : null,
               hint: document.getElementById('v-hint-{job}').textContent,
               hist: [...v.querySelectorAll('.v-legend .v-hist .hb')].length,
               limit: !!v.querySelector('.v-legend .v-hist .hl'),
               words: (v.querySelector('.v-legend .v-hist .hw') || {{}}).textContent || '',
               rings: v.querySelectorAll('.v-selpts circle').length}}; }})()""")


def test_a_row_past_its_limit_counts_and_goes_to_its_elements(live, tmp_path):
    surf = _past(tmp_path)                          # the sheared row: one internal face 68.2 degrees, past 65
    spread = surf["quality_fields"]["metrics"]["non_ortho"]["spread"]
    assert spread["past"] == 1 and len(spread["worst"]) == 1
    _open(live, "we-cfd", surf, {"metrics": {"pass": True}, "files": [], "notes": []})
    job = "we-cfd"
    row = live.evaluate("""(() => { const d = document.querySelector('#viewer-we-cfd .rp-notes'); d.open = true;
      const b = d.querySelector('.rp-past');
      return b ? {tag: b.tagName, title: b.querySelector('b').textContent, cnt: b.querySelector('.rp-cnt').textContent} : null; })()""")
    assert row == {"tag": "BUTTON", "title": "Worst non-orthogonality (degrees)", "cnt": "1 face past the limit"}, row
    before = _state(live, job)
    assert before["active"] is None and before["sel"] is None, before

    live.evaluate("document.querySelector('#viewer-we-cfd .rp-past').click()")
    live.wait_for("!window._vdbg['we-cfd:heat'].flying()", timeout=10, what="the glide to land")
    on = _state(live, job)
    assert on["active"] == "non_ortho" and on["pressed"] == "true", on
    # the drawn faces of the two cells that touch the face are outlined, the face itself (inside) is a ring
    assert on["sel"]["outlined"] > 0 and on["sel"]["points"] == 1 and on["rings"] == 1, on
    assert on["hint"].startswith("1 face past the limit") and "Esc" in on["hint"], on
    assert on["focal"] != before["focal"] or on["dist"] != before["dist"], (before, on)
    # the rest of the mesh is dimmed: a face of cell 0 (inlet) is darker than its own colour
    dim = live.evaluate("window._vdbg['we-cfd:heat'].colorOf('inlet', 0)")
    assert dim and max(dim) < 100, dim
    # the histogram under the scale: bars, the limit as one line, and one line of words
    assert 10 <= on["hist"] <= 20 and on["limit"], on
    assert on["words"] == "1 of 2 faces within the limit", on
    _shot(live, "feature1_worst_elements.png")

    # Esc comes back: no choice, the colouring as it was, the camera where the user had it
    live.press("Escape", vk=27)
    live.wait_for("!window._vdbg['we-cfd:heat'].flying()", timeout=10, what="the glide back")
    off = _state(live, job)
    assert off["sel"] is None and off["active"] is None and off["pressed"] == "false" and off["rings"] == 0, off
    assert [round(x, 6) for x in off["focal"]] == [round(x, 6) for x in before["focal"]], (before, off)

    # a second click on the same row comes back too
    live.evaluate("document.querySelector('#viewer-we-cfd .rp-past').click()")
    assert live.evaluate("!!window._vdbg['we-cfd:heat'].selection()")
    live.evaluate("document.querySelector('#viewer-we-cfd .rp-past').click()")
    assert live.evaluate("window._vdbg['we-cfd:heat'].selection()") is None
    assert_clean(live, "the jump to the worst elements")


def test_a_bar_of_the_spread_chooses_its_elements(live, tmp_path):
    surf = _past(tmp_path)
    _open(live, "we-bar", surf, {"metrics": {"pass": True}, "files": [], "notes": []})
    live.evaluate("window._vdbg['we-bar:heat'].set('non_ortho')")
    s = live.evaluate("window._vdbg['we-bar:heat'].spread('non_ortho')")
    last = max(i for i, c in enumerate(s["counts"]) if c)          # the worst bar: the face past the limit
    live.evaluate(f"document.querySelector('#viewer-we-bar .v-hist .hb[data-i=\"{last}\"]').click()")
    got = _state(live, "we-bar")
    assert got["sel"]["key"] == f"bar:non_ortho:{last}" and got["sel"]["points"] == 1, got
    assert got["words"].startswith("1 face from "), got
    pressed = live.evaluate("[...document.querySelectorAll('#viewer-we-bar .v-hist .hb')].filter(b => "
                            "b.getAttribute('aria-pressed') === 'true').length")
    assert pressed == 1
    # an empty bar cannot be chosen
    disabled = live.evaluate("[...document.querySelectorAll('#viewer-we-bar .v-hist .hb')].map(b => b.disabled)")
    assert disabled == [c == 0 for c in s["counts"]], (disabled, s["counts"])
    # the same bar again: back, and the words are the whole spread's again
    live.evaluate(f"document.querySelector('#viewer-we-bar .v-hist .hb[data-i=\"{last}\"]').click()")
    back = _state(live, "we-bar")
    assert back["sel"] is None and back["active"] == "non_ortho" and back["words"] == "1 of 2 faces within the limit", back
    assert_clean(live, "the histogram")


def test_a_models_solid_row_goes_to_the_places_the_worker_measured(live, tmp_path):
    # a model of hexahedra: its rows are the solid elements' own (engines/solid_shape), not a skin measure - the
    # worker placed the ones past the limit (solid_shape.places) and the row carries them
    surf = _payload(tmp_path, shear=0.0)
    surf["fea"] = {"elements": 3, "noun": "hexahedra", "summary": "3 hexahedra",
                   "check": {"outcome": "concerns", "rows": [
                       {"key": "solid_aspect", "label": "Hexahedron or wedge, longest edge over shortest edge",
                        "op": "<=", "limit": 5.0, "measured": 8.0, "ok": False, "past_count": 2,
                        "words": "Hexahedron or wedge, longest edge over shortest edge: measured 8, limit at most 5",
                        "places": {"worst": [[2.5, 0.5, 0.5, 8.0], [1.5, 0.5, 0.5, 6.0]], "unit": "mm"}},
                       {"key": "fea_cusps", "label": "2 element(s) at a cusp in the CAD", "op": "empty", "limit": [],
                        "measured": ["(1, 2, 3) mm"], "ok": False}]},
                   "through_wall": {}, "hot_spots": []}
    _open(live, "we-hex", surf, {"metrics": {"pass": True}, "files": [], "notes": []})
    rows = live.evaluate("""(() => { const d = document.querySelector('#viewer-we-hex .rp-notes'); d.open = true;
      return [...d.querySelectorAll('.rp-kind')].map(k => [k.tagName, (k.querySelector('.rp-cnt') || {}).textContent || '']); })()""")
    # the placed row is a button with its count; a row with nothing to go to stays words
    assert rows == [["BUTTON", "2 elements past the limit"], ["DIV", ""]], rows
    live.evaluate("document.querySelector('#viewer-we-hex .rp-past').click()")
    got = _state(live, "we-hex")
    assert got["sel"]["points"] == 2 and got["sel"]["metric"] is None and got["rings"] == 2, got
    live.press("Escape", vk=27)
    assert live.evaluate("window._vdbg['we-hex:heat'].selection()") is None
    assert_clean(live, "a model's solid row")
