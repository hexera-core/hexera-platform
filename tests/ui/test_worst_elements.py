# Responsibility: Verify RESULT-4 in a real browser - a quality row past its limit says how many elements and takes the view to them (coloured by that measure, outlined, the rest dimmed, the camera on them), a second click or Esc comes back; the histogram under the colour scale (its bars, the limit line, one line of words) and a bar that chooses its elements; a model's solid-element row placed by the worker's own places.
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


def _clear_of_card(live, job: str) -> dict:
    """The chosen elements' box on screen and the measure card's (host px): they must not overlap."""
    got = live.evaluate(f"(() => {{ const h = window._vdbg['{job}:heat']; return {{sel: h.selBox(), card: h.cardBox()}}; }})()")
    s, c = got["sel"], got["card"]
    assert s is not None, got
    assert -1 <= s["x0"] and s["x1"] <= s["W"] + 1 and -1 <= s["y0"] and s["y1"] <= s["H"] + 1, got   # all on screen
    if c:
        apart = s["x1"] <= c["x0"] or s["x0"] >= c["x1"] or s["y1"] <= c["y0"] or s["y0"] >= c["y1"]
        assert apart, got
    return got


def _counts(live, job: str) -> dict:
    """Every count the card and the panel show for the measure on screen."""
    return live.evaluate(f"""(() => {{ const v = document.getElementById('viewer-{job}'), h = window._vdbg['{job}:heat'];
      const t = s => (v.querySelector(s) || {{}}).textContent || '';
      return {{line: t('.rp-card .rc-over') || t('.rp-card .rc-none'), areas: h.areas().map(a => a.over),
               areaWords: [...v.querySelectorAll('.rp-card .v-area')].map(x => x.title.split(': ').slice(1).join(': ')),
               row: t('.rp-past .rp-cnt'), hint: document.getElementById('v-hint-{job}').textContent}}; }})()""")


def _state(live, job: str) -> dict:
    return live.evaluate(f"""(() => {{ const h = window._vdbg['{job}:heat'];
      const v = document.getElementById('viewer-{job}');
      const row = v.querySelector('.rp-past');
      return {{active: h.active(), sel: h.selection(), flying: h.flying(), focal: h.focal(), dist: h.dist(),
               pressed: row ? row.getAttribute('aria-pressed') : null,
               hint: document.getElementById('v-hint-{job}').textContent,
               hist: [...v.querySelectorAll('.rp-card .v-hist .hb')].length,
               limit: !!v.querySelector('.rp-card .v-hist .hl'),
               words: (v.querySelector('.rp-card .v-hist .hw') || {{}}).textContent || '',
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
    assert on["words"] == "", on                    # (the card says the count; the words are a pressed bar's)
    # ONE NUMBER: the line under the scale, every problem area, the Notes row, the hint and the chat all say the
    # stored spread's count, in the same words (the areas once counted the drawn faces the bad cells colour: "9")
    from meshpipeline.render.quality_spread import counts_for_chat
    told = counts_for_chat(surf["quality_fields"])["non-orthogonality"]["past_the_limit"]
    n = live.evaluate("window._vdbg['we-cfd:heat'].spread('non_ortho').past")
    said = _counts(live, job)
    assert n == told == 1 and sum(said["areas"]) == n, (n, told, said)
    # the card in the mock's words ("over the limit"), the row and the hint in theirs ("past"): one count
    assert said["line"].replace(" under ", " past ").replace(" over ", " past ") == said["row"] == "1 face past the limit" and said["hint"].startswith(said["row"]), said
    assert said["areaWords"] == ["1 face past the limit"], said
    # the jump frames them clear of the card
    _clear_of_card(live, job)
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
    live.wait_for("!window._vdbg['we-bar:heat'].flying()", timeout=10, what="the glide to land")
    _clear_of_card(live, "we-bar")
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
    assert back["sel"] is None and back["active"] == "non_ortho" and back["words"] == "", back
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


def _model(mixed: bool = False) -> tuple[dict, dict]:
    """An analysis model as the dev build delivers one, through the worker's own code: 1,944 hexahedra in an 18 x 12 x 9
    block of 1 mm cells (with `mixed`, the half past x = 9 is tetrahedra, six to a cube), two top corners lifted so the
    elements under them are warped far past 10 degrees - drawn as its skin (render/viewer_pack.polygon_response), its
    heatmap the skin's (engines/fea_view_quality.shell_fields, skin=True), its rows engines/solid_shape's judged as the
    check judges them (engines/verdict_limits.words), linked to their places by engines/gmsh/spec._link_rows."""
    from types import SimpleNamespace

    import numpy as np

    from meshpipeline.engines import solid_shape as SS
    from meshpipeline.engines.fea_view_quality import shell_fields
    from meshpipeline.engines.gmsh.spec import _link_rows
    from meshpipeline.engines.verdict_limits import words
    from meshpipeline.render.viewer_pack import polygon_response
    nx, ny, nz = 18, 12, 9
    at = lambda i, j, k: (k * (ny + 1) + j) * (nx + 1) + i  # noqa: E731
    g = np.stack(np.meshgrid(np.arange(nx + 1), np.arange(ny + 1), np.arange(nz + 1), indexing="ij"), -1)
    pts = np.zeros(((nx + 1) * (ny + 1) * (nz + 1), 3))
    for i in range(nx + 1):
        for j in range(ny + 1):
            for k in range(nz + 1):
                pts[at(i, j, k)] = g[i, j, k]
    for i, j in ((4, 5), (13, 7)):
        pts[at(i, j, nz), 2] += 0.9                   # a lifted corner: the faces round it warp past 45 degrees
    hexes, tets = [], []
    for k in range(nz):
        for j in range(ny):
            for i in range(nx):
                c = [at(i, j, k), at(i + 1, j, k), at(i + 1, j + 1, k), at(i, j + 1, k),
                     at(i, j, k + 1), at(i + 1, j, k + 1), at(i + 1, j + 1, k + 1), at(i, j + 1, k + 1)]
                if mixed and i >= nx // 2:
                    tets += [[c[0], c[1], c[3], c[4]], [c[1], c[2], c[3], c[6]], [c[1], c[4], c[5], c[6]],
                             [c[3], c[4], c[6], c[7]], [c[1], c[3], c[4], c[6]]]
                else:
                    hexes.append(c)
    skin = {f"Face_{n + 1}": [] for n in range(6)}

    def quad(name, q, tri):
        skin[name] += [[q[0], q[1], q[2]], [q[0], q[2], q[3]]] if tri else [q]
    for j in range(ny):
        for i in range(nx):
            tri = mixed and i >= nx // 2
            quad("Face_1", [at(i, j, 0), at(i, j + 1, 0), at(i + 1, j + 1, 0), at(i + 1, j, 0)], tri)
            quad("Face_2", [at(i, j, nz), at(i + 1, j, nz), at(i + 1, j + 1, nz), at(i, j + 1, nz)], tri)
    for k in range(nz):
        for i in range(nx):
            tri = mixed and i >= nx // 2
            quad("Face_3", [at(i, 0, k), at(i + 1, 0, k), at(i + 1, 0, k + 1), at(i, 0, k + 1)], tri)
            quad("Face_4", [at(i, ny, k), at(i, ny, k + 1), at(i + 1, ny, k + 1), at(i + 1, ny, k)], tri)
        for j in range(ny):
            quad("Face_5", [at(0, j, k), at(0, j, k + 1), at(0, j + 1, k + 1), at(0, j + 1, k)], False)
            quad("Face_6", [at(nx, j, k), at(nx, j + 1, k), at(nx, j + 1, k + 1), at(nx, j, k + 1)], mixed)
    cells = [np.asarray(hexes)] + ([np.asarray(tets)] if tets else [])
    mesh = {"points": pts, "cells": cells, "patches": list(skin.items())}
    surf = polygon_response(mesh, {}, "mm")
    surf["is_mesh"] = True                                    # as application/viewer_payload marks a delivered mesh
    surf["quality_fields"] = shell_fields(pts, mesh["patches"], {}, skin=True)
    # RESULT-7: the solver checks, as engines/fea_view_quality.attach adds them
    from meshpipeline.render.solver_checks import attach_fea
    attach_fea(surf["quality_fields"], mesh, shell=True)  # noqa: S604 - a shell mesh, not a subprocess
    model = SimpleNamespace(nodes=pts, blocks=[SimpleNamespace(kind="CHEXA", body="b", conn=cells[0] + 1)]
                            + ([SimpleNamespace(kind="CTETRA", body="b", conn=cells[1] + 1)] if tets else []))
    sq = SS.measure(model)
    rows = SS.rows(sq)
    past = {"<=": lambda m, lim: m > lim, ">=": lambda m, lim: m < lim, "==": lambda m, lim: m != lim}
    for r in rows:
        r["ok"] = not past[r["op"]](r["measured"], r["limit"])
        r["words"] = words(r)
    n = len(hexes) + len(tets)
    noun = "elements" if tets else "hexahedra"
    surf["fea"] = {"elements": n, "noun": noun, "summary": f"{n:,} {noun}", "check": {"outcome": "concerns", "rows": rows},
                   "through_wall": {}, "hot_spots": []}
    _link_rows(surf, mesh)
    return surf, {r["key"]: r for r in rows}


def _model_rows(live, job: str) -> list:
    return live.evaluate(f"""(() => {{ const d = document.querySelector('#viewer-{job} .rp-notes'); d.open = true;
      return [...d.querySelectorAll('.rp-kind')].map(k => ({{tag: k.tagName, key: k.dataset.row || '',
        title: (k.querySelector('b') || {{}}).textContent || '', cnt: (k.querySelector('.rp-cnt') || {{}}).textContent || ''}})); }})()""")


@pytest.mark.parametrize("mixed", [False, True], ids=["hexahedra", "hex_and_tet"])
def test_a_models_warp_and_geomcheck_rows_count_and_go_to_their_elements(live, mixed):
    surf, by = _model(mixed)
    warp, nas = by["solid_warp_deg"], by["solid_nastran_past"]
    # the dev build's shape: a warp far past 10 degrees, elements past Nastran's own checks - each counted once
    assert warp["ok"] is False and warp["measured"] > 45 and warp["words"].startswith("Warp of a four-sided face (degrees): measured ")
    assert nas["ok"] is False and nas["measured"] == nas["past_count"] == len(nas["places"]["worst"]) > 0, nas
    assert warp["past_count"] == len(warp["places"]["worst"]) > 0 and "metric" not in warp, warp
    if not mixed:
        assert surf["fea"]["elements"] == 1944
    job = "we-mix" if mixed else "we-hex2"
    _open(live, job, surf, {"metrics": {"pass": True}, "files": [], "notes": []})
    rows = {r["key"]: r for r in _model_rows(live, job)}
    words = lambda n: f"{n:,} element{'' if n == 1 else 's'} past the limit"  # noqa: E731
    # the warp row: a button with its count; the GEOMCHECK row: a button with its count (its elements are placed)
    assert rows["solid_warp_deg"]["tag"] == "BUTTON" and rows["solid_warp_deg"]["cnt"] == words(warp["past_count"]), rows
    assert rows["solid_nastran_past"]["tag"] == "BUTTON" and rows["solid_nastran_past"]["cnt"] == words(nas["measured"]), rows
    for key, row in (("solid_warp_deg", warp), ("solid_nastran_past", nas)):
        live.evaluate(f"document.querySelector('#viewer-{job} .rp-past[data-row=\"{key}\"]').click()")
        live.wait_for(f"!window._vdbg['{job}:heat'].flying()", timeout=10, what="the glide to land")
        st = _state(live, job)
        # it lands on the elements: each ringed, all on screen, nothing under a card; the hint says the row's count
        # (each ringed while rings help find them: RINGS_MAX at most, ui/js/viewer/viewer.js - past it the outlines)
        n = row["past_count"]
        assert st["sel"]["key"] == key and st["sel"]["points"] == n and st["rings"] == (n if n <= 24 else 0 if st["sel"]["outlined"] else 24), st
        assert st["pressed"] is not None and st["hint"].startswith(words(row["past_count"])), st
        _clear_of_card(live, job)
        if key == "solid_warp_deg" and not mixed:
            _shot(live, "feature1_hex_warp_row.png")
        live.press("Escape", vk=27)
        assert live.evaluate(f"window._vdbg['{job}:heat'].selection()") is None
    # the skin's own colouring says what it counts: faces of the skin, never "elements" - its numbers are the skin's
    live.evaluate(f"window._vdbg['{job}:heat'].set('warp')")
    c = _counts(live, job)
    sp = live.evaluate(f"window._vdbg['{job}:heat'].spread('warp')")
    assert sp["noun"] == "surface face" and c["line"].replace(" under ", " past ").replace(" over ", " past ") == f"{sp['past']:,} surface face{'' if sp['past'] == 1 else 's'} past the limit", c
    assert sum(c["areas"]) <= sp["past"] and all("surface face" in w or "near" in w for w in c["areaWords"] if w), c
    assert_clean(live, "a model's warp and GEOMCHECK rows")
