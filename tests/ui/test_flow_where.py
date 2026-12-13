# Responsibility: Verify RESULT-9 in a real browser - on a flow mesh the result panel's "Wall layers" row colours every wall face by its layers (every layer asked / fewer / none, the counts exact) and frames the largest place without layers; an opening the user placed that was not meshed is a row that rings the place they put it; Esc or the row again goes back; an opening with no recorded place stays words only.
# Boundaries: the worker's own payload - a wall written as a polyMesh with layers on part of it, read by the snappy viewer (render/face_quality) and engines/place_index_cfd.attach (the census per face, the openings from the workspace); only the network is stood in for. Screenshots when FEATURE_SHOTS names a folder.
from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path

import numpy as np
import pytest
from conftest import assert_clean
from test_result_panel import _open
from test_worst_elements import _clear_of_card, _shot

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.unit.engines.test_layer_census import HDR, _write_column_mesh  # noqa: E402

pytestmark = pytest.mark.ui

NX = 12
LAYERED = [0.05, 0.06, 0.072, 1.0, 1.0, 1.0]       # three layers, then the core
ONE = [0.05, 0.4, 0.4, 1.0, 1.0, 1.0]              # one layer: the next cell grows eight times
PLAIN = [1.0] * 6                                   # no layer at all


def _column(i: int) -> np.ndarray:
    h = LAYERED if i <= 4 else ONE if i <= 7 else PLAIN
    return np.concatenate([[0.0], np.cumsum(h)])


def _flow_case(ws: Path) -> dict:
    """A 12 x 12 wall: layers on its left third, one layer in the middle, none on the right; an outlet the user
    placed on it (and the run left as wall) and one the run names without a place."""
    from meshpipeline.cad.internal_surface import LEFT_AS_WALL_FILE
    from meshpipeline.engines import place_index_cfd as PC
    from meshpipeline.engines.snappy.viewer import polymesh_viewer
    pm = ws / "constant" / "polyMesh"
    _write_column_mesh(pm, LAYERED, nx=NX)
    # turned half a turn about x (a rotation: every face keeps its side), so the wall is the top the view opens on
    pts = [(float(i), -float(j), -float(_column(i)[k])) for k in range(7) for j in range(NX + 1) for i in range(NX + 1)]
    (pm / "points").write_text(HDR.format(cls="vectorField", obj="points") + f"{len(pts)}\n(\n"
                               + "\n".join(f"({x} {y} {z})" for x, y, z in pts) + "\n)\n")
    (ws / "port_declaration.json").write_text(json.dumps([
        {"name": "outlet_2", "type": "outlet", "near_mm": [10500, -3000, 0], "diameter_mm": 2000}]))
    (ws / LEFT_AS_WALL_FILE).write_text(json.dumps({"openings": {
        "outlet_2": "outlet_2 was left as wall: no opening of the part is where it was placed"}}))
    roles = {"wall": "wall", "side": "patch"}
    surf = polymesh_viewer(ws, roles=roles, units="m")
    manifest = {"quality": {"layers_requested": 3, "layer_coverage_pct": 41.7, "layer_coverage_source": "overall",
                            "openings_not_meshed": ["outlet_2", "drain"]},
                "patch_types": roles}
    PC.attach(surf, ws, manifest)
    surf.pop("place_index", None)                       # the browser's copy never holds it (api/v1/simulation)
    surf.update(is_mesh=True, cell_count=NX * NX * 6, parts=[],
                quality={"cells": NX * NX * 6, "engine": "snappy", "units": "m", "max_non_ortho": 0.0,
                         "max_skewness": round(surf["quality_fields"]["metrics"]["skewness"]["max"], 3)})
    return surf


def _states(surf: dict) -> np.ndarray:
    return np.frombuffer(base64.b64decode(surf["quality_fields"]["layers"]["patches"]["wall"]["state_b64"]), np.uint8)


def _largest_bare(st: np.ndarray, ids: list) -> int:
    """The faces of the largest place without layers, by corners shared (the wall faces are unit squares on the grid,
    drawn in polyMesh order: i fastest)."""
    bare = {(i % NX, i // NX) for i, s in enumerate(st) if s == 0}
    seen, best = set(), 0
    for f in bare:
        if f in seen:
            continue
        todo, n = [f], 0
        seen.add(f)
        while todo:
            x, y = todo.pop()
            n += 1
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    g = (x + dx, y + dy)
                    if g in bare and g not in seen:
                        seen.add(g)
                        todo.append(g)
        best = max(best, n)
    return best


def _rows(live, job: str) -> list:
    return live.evaluate(f"""[...document.querySelectorAll('#viewer-{job} .rp-notes .rp-kind')].map(k => ({{
      tag: k.tagName, key: k.dataset.row || '', title: (k.querySelector('b') || {{}}).textContent || '',
      cnt: (k.querySelector('.rp-cnt') || {{}}).textContent || '', why: (k.querySelector('.rp-why') || {{}}).textContent || ''}}))""")


def test_the_wall_layers_row_colours_the_walls_and_frames_the_largest_place_without_layers(live, tmp_path):
    surf = _flow_case(tmp_path)
    st = _states(surf)
    lay = surf["quality_fields"]["layers"]
    n = {k: int(np.count_nonzero(st == v)) for k, v in (("none", 0), ("fewer", 1), ("all", 2))}
    assert lay["faces"] == n and n["none"] and n["fewer"] and n["all"], (lay["faces"], n)
    job = "fw-cfd"
    _open(live, job, surf, {"metrics": {"pass": True}, "files": [], "notes": []})
    live.evaluate(f"document.querySelector('#viewer-{job} .rp-notes').open = true")
    rows = _rows(live, job)
    by = {r["key"]: r for r in rows if r["key"]}
    # snappy's figure is the layer cells built of those asked - said as that, never as a share of the walls - and the
    # face counts say what they are out of, so the row adds up
    assert by["layers"]["tag"] == "BUTTON" and by["layers"]["title"] == "42% of the wall-layer cells asked were built", rows
    tot = sum(n.values())
    assert by["layers"]["cnt"] == (f"{n['none']} of {tot} wall faces have none, {n['fewer']} have fewer than the 3 "
                                   "asked"), rows
    heat = f"window._vdbg['{job}:heat']"
    assert live.evaluate(f"{heat}.layers().counts") == n
    live.evaluate(f"document.querySelector('#viewer-{job} button.rp-past[data-row=layers]').click()")
    live.wait_for(f"{heat}.selection() && !{heat}.flying()", timeout=10, what="the layer view")
    sel = live.evaluate(f"{heat}.selection()")
    # the footer in full, never cut: the counts are in the row
    assert live.evaluate(f"document.getElementById('v-hint-{job}').textContent") == "Wall layers · Esc to go back"
    want = _largest_bare(st, [])
    assert sel["layers"] and sel["faces"] == want == live.evaluate(f"{heat}.layers().bare"), (sel, want)
    # every wall face in its kind's colour: one of each, read back from what the mapper paints
    colour = {k: live.evaluate(f"{heat}.colorOf('wall', {int(np.flatnonzero(st == v)[0])})")
              for k, v in (("none", 0), ("fewer", 1), ("all", 2))}
    assert colour == {"none": [226, 44, 44], "fewer": [236, 180, 92], "all": [120, 160, 150]}, colour
    assert live.evaluate(f"getComputedStyle(document.querySelector('#viewer-{job} .rp-lkey')).display") == "flex"
    _clear_of_card(live, job)
    _shot(live, "featureC_wall_layers.png")
    live.press("Escape", vk=27)
    live.wait_for(f"!{heat}.selection()", what="back")
    assert live.evaluate(f"{heat}.colorOf('wall', 0)") is None                  # the plain part again
    assert_clean(live, "the wall layers view")


def test_a_wall_with_every_layer_built_reads_as_met_never_as_a_fault(live, tmp_path):
    """Dev 13 Dec (round pipe, 5 layers on 100% of the walls): the chosen row's title turned the fault colour and the
    Notes said "worth a look". A row that is met stays quiet when shown, and the tag says so."""
    from meshpipeline.engines import place_index_cfd as PC
    from meshpipeline.engines.snappy.viewer import polymesh_viewer
    pm = tmp_path / "constant" / "polyMesh"
    _write_column_mesh(pm, LAYERED, nx=NX)
    col = np.concatenate([[0.0], np.cumsum(LAYERED)])
    pts = [(float(i), -float(j), -float(col[k])) for k in range(7) for j in range(NX + 1) for i in range(NX + 1)]
    (pm / "points").write_text(HDR.format(cls="vectorField", obj="points") + f"{len(pts)}\n(\n"
                               + "\n".join(f"({x} {y} {z})" for x, y, z in pts) + "\n)\n")
    roles = {"wall": "wall", "side": "patch"}
    surf = polymesh_viewer(tmp_path, roles=roles, units="m")
    PC.attach(surf, tmp_path, {"quality": {"layers_requested": 3, "layer_coverage_pct": 100.0,
                                           "layer_coverage_source": "overall"}, "patch_types": roles})
    surf.pop("place_index", None)
    surf.update(is_mesh=True, cell_count=NX * NX * 6, parts=[],
                quality={"cells": NX * NX * 6, "engine": "snappy", "units": "m", "max_non_ortho": 0.0,
                         "max_skewness": round(surf["quality_fields"]["metrics"]["skewness"]["max"], 3)})
    assert surf["quality_fields"]["layers"]["faces"] == {"none": 0, "fewer": 0, "all": NX * NX}
    job = "fw-met"
    _open(live, job, surf, {"metrics": {"pass": True}, "files": [], "notes": []})
    notes = f"#viewer-{job} .rp-notes"
    assert live.evaluate(f"document.querySelector('{notes} .rp-hint').textContent") == "all met"
    live.evaluate(f"document.querySelector('{notes}').open = true")
    live.evaluate(f"document.querySelector('{notes} button.rp-past[data-row=layers]').click()")
    heat = f"window._vdbg['{job}:heat']"
    live.wait_for(f"{heat}.selection()", timeout=10, what="the layer view")
    got = live.evaluate(f"""(() => {{ const b = document.querySelector('{notes} button.rp-past[data-row=layers]');
      const t = getComputedStyle(b.querySelector('b')).color, n = getComputedStyle(b.querySelector('.rp-cnt')).color;
      const plain = getComputedStyle(document.querySelector('{notes} .rp-gh')).color;
      const accent = getComputedStyle(document.documentElement).getPropertyValue('--accent-text').trim();
      return {{met: b.classList.contains('rp-met'), pressed: b.getAttribute('aria-pressed'), t, n, plain, accent,
               cnt: b.querySelector('.rp-cnt').textContent}}; }})()""")
    assert got["met"] and got["pressed"] == "true" and got["cnt"] == "All 3 layers on every wall face", got
    probe = live.evaluate("""(() => { const s = document.createElement('span'); s.style.color = 'var(--accent-text)';
      document.body.appendChild(s); const c = getComputedStyle(s).color; s.remove(); return c; })()""")
    assert got["t"] != probe, got                                             # the title: never the fault colour
    live.press("Escape", vk=27)
    live.wait_for(f"!{heat}.selection()", what="back")
    assert_clean(live, "a met wall-layer row")


def test_an_opening_placed_and_not_meshed_is_ringed_where_the_user_put_it(live, tmp_path):
    surf = _flow_case(tmp_path)
    miss = {o["name"]: o for o in surf["openings_missed"]}
    assert miss["outlet_2"]["at"] == pytest.approx([10.5, -3.0, 0.0]) and miss["outlet_2"]["radius"] == pytest.approx(1.0)
    assert miss["drain"]["at"] is None
    job = "fw-open"
    _open(live, job, surf, {"metrics": {"pass": True}, "files": [], "notes": []})
    live.evaluate(f"document.querySelector('#viewer-{job} .rp-notes').open = true")
    rows = _rows(live, job)
    by = {r["key"]: r for r in rows if r["key"]}
    # the user's own names as they typed them, in the row and the footer alike
    assert by["opening:outlet_2"]["tag"] == "BUTTON" and by["opening:outlet_2"]["title"] == "outlet_2", rows
    assert by["opening:outlet_2"]["why"].startswith("outlet_2 was left as wall"), rows
    drain = next(r for r in rows if r["title"] == "drain")
    assert drain["tag"] == "DIV" and drain["cnt"] == "The run did not record where it was placed", rows
    groups = live.evaluate(f"[...document.querySelectorAll('#viewer-{job} .rp-notes .rp-gh')].map(x => x.textContent)")
    assert "Openings you placed that were not meshed" in groups and "Wall layers" in groups, groups
    heat = f"window._vdbg['{job}:heat']"
    live.evaluate(f"document.querySelector('#viewer-{job} button.rp-past[data-row=\"opening:outlet_2\"]').click()")
    live.wait_for(f"{heat}.selection() && !{heat}.flying()", timeout=10, what="the opening")
    sel = live.evaluate(f"{heat}.selection()")
    assert sel["points"] == 1 and sel["ring"] == pytest.approx(1.0) and sel["ringPx"] > 8, sel
    assert live.evaluate(f"document.getElementById('v-hint-{job}').textContent") == "outlet_2 · Esc to go back"
    # the ring sits where the point lands on the screen, and is the opening's own size there
    ring = live.evaluate(f"""(() => {{ const c = document.querySelector('#viewer-{job} .v-selpts circle.v-ring');
      return {{cx: +c.getAttribute('cx'), cy: +c.getAttribute('cy'), r: +c.getAttribute('r'),
               vis: c.getAttribute('visibility')}}; }})()""")
    assert ring["vis"] == "visible" and ring["r"] == pytest.approx(sel["ringPx"]), ring
    _clear_of_card(live, job)
    _shot(live, "featureC_opening_ring.png")
    live.evaluate(f"document.querySelector('#viewer-{job} button.rp-past[data-row=\"opening:outlet_2\"]').click()")
    live.wait_for(f"!{heat}.selection()", what="back")
    assert_clean(live, "an opening placed and not meshed")


@pytest.mark.skipif(not os.environ.get("REAL_LAYERS_PAYLOAD"), reason="a lab run's payload: REAL_LAYERS_PAYLOAD names it")
def test_a_real_flow_mesh_says_the_run_boxs_number_and_paints_its_walls(live):
    """On a real snappy run with layers asked (the lab's payload, built by application/viewer_payload from the delivered
    workspace): the row says the run box's own coverage, the face counts are the census's, and the walls paint."""
    surf = json.loads(Path(os.environ["REAL_LAYERS_PAYLOAD"]).read_text())
    lay = surf["quality_fields"]["layers"]
    job = "fw-real"
    _open(live, job, surf, {"metrics": {"pass": True}, "files": [], "notes": []})
    live.evaluate(f"document.querySelector('#viewer-{job} .rp-notes').open = true")
    by = {r["key"]: r for r in _rows(live, job) if r["key"]}
    said = lay["coverage_words"]
    assert said == f"{round(lay['coverage_pct'])}% of the wall-layer cells asked were built", lay   # snappy's own figure
    assert by["layers"]["title"] == said, by
    f, tot = lay["faces"], sum(lay["faces"].values())
    assert by["layers"]["cnt"] == (f"{f['none']:,} of {tot:,} wall faces have none, {f['fewer']:,} have fewer than the "
                                   f"{lay['asked']} asked"), by
    heat = f"window._vdbg['{job}:heat']"
    assert live.evaluate(f"{heat}.layers().counts") == lay["faces"]
    live.evaluate(f"document.querySelector('#viewer-{job} button.rp-past[data-row=layers]').click()")
    live.wait_for(f"{heat}.selection() && !{heat}.flying()", timeout=20, what="the layer view")
    _clear_of_card(live, job)
    _shot(live, "featureC_real_wall_layers.png")
    live.press("Escape", vk=27)
    assert_clean(live, "a real flow mesh's wall layers")
