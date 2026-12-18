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


LATE = """(() => {
  const line = document.getElementById('v-heatctl-__JOB__'), menu = document.getElementById('v-colour-__JOB__');
  const a = globalThis.__hexeraWorkspace.openViewers().find((v) => v.job === '__JOB__');
  return { line: [...line.querySelectorAll('a[data-ext]')].map((x) => x.dataset.ext),
    menu: [...menu.querySelectorAll('[data-ext]')].map((x) => x.dataset.ext),
    builtinFirst: [...line.querySelectorAll('a')].map((x) => !!x.dataset.metric).join().indexOf('false,true') < 0,
    pressed: [...line.querySelectorAll('a[aria-pressed=true]')].map((x) => x.dataset.ext || x.dataset.metric),
    by: a.colouredBy, key: a.keyHost.textContent, calls: window.__late.calls.slice() }; })()""".replace("__JOB__", JOB)


def test_a_row_registered_after_the_viewer_opened_joins_its_colour_by_lists(live):
    # 18 Dec: a mesh opened while the packages were still loading never got First layer, y+ estimate, Layers or Distance
    # to CAD, because the viewer read the registered rows only once, as it opened
    _open(live)
    live.evaluate(f"document.querySelector('#v-heatctl-{JOB} a[data-ext=first_layer_mm]').click(); true")
    live.evaluate("""(() => {
      const L = window.__late = { calls: [], asked: 0 };
      L.reg = (key, ok = true, label = key) => globalThis.__hexeraWorkspace.registerColourBy({ key, label, family: 'size',
        available: (surf) => { L.asked += 1; if (ok === 'throws') throw new Error('no'); return ok && !!surf.quality_fields; },
        apply(v) { L.calls.push('apply ' + key); v.keyHost.innerHTML = '<b>' + key + ' key</b>'; },
        clear() { L.calls.push('clear ' + key); } });
      return true; })()""")
    before = live.evaluate(LATE)
    ours = ["first_layer_mm", "y_plus_est", "layers", "cad_gap_mm"]
    assert before["line"] == ours and before["menu"] == ours and before["by"] == "first_layer_mm", before

    # late rows: the two with values join both lists after the ones there, the other two never do, and the colour the
    # user picked stays, with its key
    live.evaluate("const L = window.__late; L.reg('late_a'); L.reg('late_none', false); L.reg('late_bad', 'throws'); L.reg('late_b'); true")
    got = live.evaluate(LATE)
    assert got["line"] == [*ours, "late_a", "late_b"] and got["menu"] == got["line"], got
    assert got["builtinFirst"], got
    assert got["pressed"] == ["first_layer_mm"] and got["by"] == "first_layer_mm", got
    assert got["key"] == before["key"] and got["calls"] == [], got

    # the same row registered again is still one row; one that only now has values takes its registered place, between
    live.evaluate("window.__late.reg('late_a'); window.__late.reg('late_none', true); true")
    again = live.evaluate(LATE)
    assert again["line"] == [*ours, "late_a", "late_none", "late_b"] and again["menu"] == again["line"], again

    # a late row works from both lists, takes turns with the others, and a built-in measure still clears it
    live.evaluate(f"document.querySelector('#v-heatctl-{JOB} a[data-ext=late_b]').click(); true")
    on = live.evaluate(LATE)
    assert on["by"] == "late_b" and on["pressed"] == ["late_b"] and on["calls"] == ["apply late_b"], on
    live.evaluate(f"document.querySelector('#v-colour-{JOB} [data-ext=late_a]').click(); true")
    menu = live.evaluate(LATE)
    assert menu["by"] == "late_a" and menu["calls"] == ["apply late_b", "clear late_b", "apply late_a"], menu
    live.evaluate(f"document.querySelector('#v-heatctl-{JOB} a[data-metric]').click(); true")
    off = live.evaluate(LATE)
    assert off["by"] not in (None, "late_a") and off["key"] == "" and off["calls"][-1] == "clear late_a", off

    # a viewer taken off the page is not asked about a row registered after that
    asked = live.evaluate(f"""(() => {{ document.getElementById('viewer-{JOB}').remove(); const L = window.__late;
      L.asked = 0; L.reg('after_close'); return [L.asked, globalThis.__hexeraWorkspace.openViewers().length]; }})()""")
    assert asked == [0, 0], asked
    assert_clean(live, "a Colour by row registered after the viewer opened")


HOLD = """(() => { let go; const held = new Promise((r) => { go = r; });
  window.__hold = { asked: false, go: () => go() };
  const real = window.fetch.bind(window);
  window.fetch = async (u, o) => {
    if (String(u && u.url || u).includes('/workspace/measures/index.js')) { window.__hold.asked = true; await held; }
    return real(u, o); }; })()"""


def test_a_mesh_opened_before_the_measures_package_loads_still_gets_its_rows(page, base_url):
    # the case seen on a slow machine, made certain: the package is held back until the viewer is open
    from test_heatmap import _open as open_mesh
    page._send("Page.addScriptToEvaluateOnNewDocument", {"source": HOLD})
    page.open(f"{base_url}/ui", ready="document.getElementById('stage').children.length > 0")
    page.wait_for("window.__hold && window.__hold.asked", what="the page to ask for the measures package")
    page.evaluate("try { sessionStorage.setItem('ws.orbitHint.seen', '1'); } catch (e) {} true")
    open_mesh(page, mesh_payload(limits={"first_layer_mm": 0.05}), JOB)
    page.wait_for(f"window._vdbg && window._vdbg['{JOB}:heat']", timeout=90, what="the viewer")
    page.evaluate(f"document.querySelector('#v-heatctl-{JOB} a[data-metric]').click(); true")
    state = f"""(() => ({{ line: [...document.querySelectorAll('#v-heatctl-{JOB} a[data-ext]')].map((a) => a.textContent),
      menu: [...document.querySelectorAll('#v-colour-{JOB} [data-ext]')].map((a) => a.textContent),
      metric: window._vdbg['{JOB}:heat'].active() }}))()"""
    early = page.evaluate(state)
    assert early["line"] == [] and early["menu"] == [] and early["metric"], early

    page.evaluate("window.__hold.go(); globalThis.__hexeraWorkspacePackages.then(() => true)", timeout=60)
    late = page.evaluate(state)
    assert late["line"] == ["First layer", "y+ estimate", "Layers", "Distance to CAD"], late
    assert late["menu"] == late["line"] and late["metric"] == early["metric"], late
    # and the late row colours the mesh, the built-in measure giving way
    page.evaluate(f"document.querySelector('#v-heatctl-{JOB} a[data-ext=first_layer_mm]').click(); true")
    page.settle(0.3)
    on = page.evaluate(_api("({by: a.colouredBy, key: !!a.keyHost.querySelector('.ws-mkey')})"))
    assert on == {"by": "first_layer_mm", "key": True}, on
    assert_clean(page, "a mesh opened before the measures package loaded")
