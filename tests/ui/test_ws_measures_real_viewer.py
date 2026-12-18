# Responsibility: Package 07's measures on the shipped viewer through the real registry (B1's seam): the rows on the
#                 Colour by line, the key in viewerApi.keyHost, a built-in measure and a row taking turns, and a range
#                 Opus set with show() arriving through viewerApi.colourBy.
# Boundaries: the shipped viewer.js, ws_viewer.js and registry.js; only the surface fetch is stood in.
from __future__ import annotations

import json

import pytest
from conftest import assert_clean
from test_ws_measures_kit import mesh_payload, set_width, shot

pytestmark = pytest.mark.ui

JOB = "ms07real"


def _open(live, sj_limit=None):
    payload = mesh_payload(limits={"first_layer_mm": 0.05})
    if sj_limit is not None:
        payload["quality_fields"]["metrics"]["scaled_jacobian"]["limit"] = sj_limit
    # (the kit's payload is laid out as the viewer's own route sends it: the new measures in workspace_metrics)
    live.evaluate("""(async () => {
      try { sessionStorage.setItem('ws.orbitHint.seen', '1'); } catch (e) {}
      await import('/static/js/workspace/registry.js');
      await import('/static/js/workspace/measures/index.js');
      const PAYLOAD = __PAYLOAD__;
      if (!window.__realFetch) window.__realFetch = window.fetch.bind(window);
      const real = window.__realFetch;
      window.fetch = (u, o) => {
        const s = String(u);
        const json = (b) => Promise.resolve(new Response(JSON.stringify(b), {status: 200, headers: {'Content-Type': 'application/json'}}));
        if (/\\/simulation\\/[^/]+\\/surface/.test(s)) return json(PAYLOAD);
        if (s.includes('/client-config')) return json({});
        return real(u, o);
      };
      const { openViewer } = await import('/static/js/viewer/viewer.js');
      await openViewer('__JOB__', document.getElementById('stage'), {metrics: {pass: true}});
      document.getElementById('viewer-__JOB__').scrollIntoView();
    })()""".replace("__PAYLOAD__", json.dumps(payload)).replace("__JOB__", JOB), timeout=60)
    live.wait_for(f"document.querySelector('#v-heatctl-{JOB} a[data-ext=first_layer_mm]')", timeout=90,
                  what="the measures on the viewer's Colour by line")


def _api(expr):
    return f"(() => {{ const a = globalThis.__hexeraWorkspace.openViewers().find((v) => v.job === '{JOB}'); return {expr}; }})()"


def test_rows_key_turns_and_range_on_the_real_viewer(live):
    _open(live)
    rows = live.evaluate(f"[...document.querySelectorAll('#v-heatctl-{JOB} a[data-ext]')].map((a) => a.textContent)")
    # (no "Cell size": the viewer lists its own "size")
    assert rows == ["First layer", "y+ estimate", "Layers", "Distance to CAD"], rows

    live.evaluate(f"document.querySelector('#v-heatctl-{JOB} a[data-ext=first_layer_mm]').click(); true")
    live.settle(0.3)
    got = live.evaluate(_api("""({key: a.keyHost.querySelector('.ws-mkey-name') && a.keyHost.querySelector('.ws-mkey-name').textContent,
      bare: !!a.keyHost.querySelector('.ws-mkey--bare'), by: a.colouredBy,
      bands: !!a.menuHost.querySelector('.ws-menu--bands'), surface: !!document.querySelector('.ws-menu--surface')})"""))
    assert got["key"] == "First layer" and got["bare"] and got["by"] == "first_layer_mm" and got["bands"], got

    # a built-in measure picked on the line takes over: our key goes, the built-in one comes
    live.evaluate(f"document.querySelector('#v-heatctl-{JOB} a[data-metric]').click(); true")
    live.settle(0.3)
    after = live.evaluate(_api("({ours: !!a.keyHost.querySelector('.ws-mkey'), by: a.colouredBy})"))
    assert after["ours"] is False and after["by"] not in (None, "first_layer_mm"), after

    # Opus's show() with a range: the frame calls viewerApi.colourBy(key, {range})
    live.evaluate(_api("a.colourBy('first_layer_mm', {range: [0.01, 0.04]})"))
    live.settle(0.3)
    ends = live.evaluate(_api("[a.keyHost.querySelector('.t-lo').textContent, a.keyHost.querySelector('.t-hi').textContent]"))
    assert ends == ["0.01", "0.04"], ends
    assert_clean(live, "measures on the real viewer")


def test_one_list_of_faces_in_the_parts_panel(live):
    _open(live)
    # the Parts panel lists the patches with their own eyes (and Show all): no Regions section repeats them there
    got = live.evaluate("""({regions: !!document.querySelector('.ws-menu--regions'),
      patches: document.querySelectorAll('.v-ov-parts [id^="v-bnd-chips-"] > *').length,
      bands: !!document.querySelector('.v-ov-parts .ws-menu--bands')})""")
    assert got["regions"] is False and got["patches"] >= 3, got
    # the picture: the Parts panel open, coloured by a size measure (its Bands row)
    set_width(live, 1440, 1000)
    live.evaluate(f"document.querySelector('#v-heatctl-{JOB} a[data-ext=first_layer_mm]').click(); true")
    live.settle(0.6)
    shot(live, "real_viewer_first_layer_1440")
    live.evaluate("""(() => { const b = [...document.querySelectorAll('.viewer button')].find((x) => x.textContent.trim() === 'Parts');
      b.click(); return true; })()""")
    live.settle(0.6)
    shot(live, "real_viewer_parts_inline_1440")
    assert live.evaluate("!!document.querySelector('.v-ov-parts .ws-menu--bands')") is True
    assert_clean(live, "the Parts panel on the real viewer")


@pytest.mark.parametrize("limit", [0.1, 0.01])
def test_the_compare_key_limit_is_the_viewers_limit_for_the_same_build(live, limit):
    _open(live, sj_limit=limit)
    viewer = live.evaluate("""(() => { const s = [...document.querySelectorAll('.rc-big span')].map((x) => x.textContent).join(' ');
      const m = s.match(/limit ([0-9.]+)/); return m ? m[1] : null; })()""")
    # the same build's payload through the Compare window (its key reads the record's limit)
    live.evaluate("""(async () => {
      const PAYLOAD = await (await window.fetch('/api/v1/simulation/__JOB__/surface')).json();
      const { compareWindow } = await import('/static/js/workspace/compare/window.js');
      const { loadVtk } = await import('/static/js/viewer/scene/vtk_load.js');
      const host = document.createElement('div');
      host.style.cssText = 'position:fixed;left:0;top:0;width:900px;height:600px;z-index:99';
      document.body.appendChild(host);
      const win = compareWindow({ gridSurface: async () => PAYLOAD, listBuilds: async () => ({builds: []}),
        currentPart: () => ({sid: 's1'}), openWindow: () => {}, loadVtk });
      win.mount(host, {sid: 's1'});
      await win.show({builds: [1, 2], colour_by: 'scaled_jacobian'}, {sid: 's1'});
      return true;
    })()""".replace("__JOB__", JOB), timeout=90)
    live.wait_for("document.querySelector('.ws-cmp-key .t-lim')", timeout=60, what="the compare key")
    compare = live.evaluate("document.querySelector('.ws-cmp-key .t-lim').textContent")
    assert float(viewer) == limit and viewer == f"{limit:.2f}", viewer
    # the same limit, and the same house form on both ("limit 0.10"): the viewer's card writes it with 07's rule too
    assert compare.startswith("limit ") and float(compare[6:]) == limit and compare == f"limit {limit:.2f}", (compare, viewer)


def test_no_second_surface_choice_beside_the_viewers_own(live):
    _open(live)
    # the Parts panel has the viewer's own Surface choice (Solid, Solid + edges, Wire) and Section its own button
    got = live.evaluate("""({ours: !!document.querySelector('.ws-menu--surface'),
      own: !!document.querySelector('.v-ov-parts .vo-seg[data-seg=surface]')})""")
    assert got == {"ours": False, "own": True}, got
    assert_clean(live, "the Parts panel on the real viewer")
