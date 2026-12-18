# Responsibility: Package 07's measures on the shipped viewer through the real registry (B1's seam): the rows on the
#                 Colour by line, the key in viewerApi.keyHost, a built-in measure and a row taking turns, and a range
#                 Opus set with show() arriving through viewerApi.colourBy.
# Boundaries: the shipped viewer.js, ws_viewer.js and registry.js; only the surface fetch is stood in.
from __future__ import annotations

import json

import pytest
from conftest import assert_clean
from test_ws_measures_kit import mesh_payload

pytestmark = pytest.mark.ui

JOB = "ms07real"


def _open(live):
    payload = mesh_payload(limits={"first_layer_mm": 0.05})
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
    assert rows == ["Cell size", "First layer", "y+ estimate", "Layers", "Distance to CAD"], rows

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


def _menu(live, cls):
    live.evaluate(f"document.querySelector('.{cls} .ws-menu-b').click(); true")
    live.settle(0.2)


def test_regions_show_only_all_none_and_follow_the_parts_eyes_on_the_real_viewer(live):
    _open(live)
    vis = lambda: sorted(live.evaluate(_api("a.visiblePatches()")))  # noqa: E731
    assert vis() == ["p_belly", "p_body", "p_nose"]
    _menu(live, "ws-menu--regions")
    # pick "Nose cap", then Only: only its patch is drawn
    live.evaluate("""(() => { const r = [...document.querySelectorAll('.ws-reg-r')].find((x) => x.textContent.includes('Nose cap'));
      r.querySelector('.ws-reg-n').click(); return true; })()""")
    live.evaluate("document.querySelector('.ws-reg-f [data-a=only]').click(); true")
    live.settle(0.2)
    assert vis() == ["p_nose"]
    assert live.evaluate("document.querySelector('.ws-menu--regions .ws-menu-l').textContent") == "Regions · 1 of 4"
    live.evaluate("document.querySelector('.ws-reg-f [data-a=none]').click(); true")
    live.settle(0.2)
    assert vis() == []
    live.evaluate("document.querySelector('.ws-reg-f [data-a=all]').click(); true")
    live.settle(0.2)
    assert vis() == ["p_belly", "p_body", "p_nose"]
    # hidden from elsewhere (the Parts panel's eyes): the menu reads what is drawn when it opens
    live.evaluate(_api("a.showPatches(['p_nose', 'p_belly'])"))
    live.evaluate("document.querySelector('.ws-menu--regions .ws-menu-b').click(); true")  # close
    _menu(live, "ws-menu--regions")
    eyes = live.evaluate("""Object.fromEntries([...document.querySelectorAll('.ws-reg-r')].map((r) =>
      [r.querySelector('.ws-reg-n').textContent, r.querySelector('.ws-reg-eye').getAttribute('aria-pressed')]))""")
    assert eyes["Upper skin"] == "false" and eyes["Nose cap"] == "true" and eyes["Body"] == "false", eyes
    assert_clean(live, "regions on the real viewer")


def test_surface_menu_drives_the_real_viewer(live):
    _open(live)
    state = lambda: live.evaluate(_api("[a.surface(), a.section()]"))  # noqa: E731
    for v, want in [("wire", ["wire", False]), ("section", None), ("solid", ["solid", False]), ("edges", ["edges", False])]:
        _menu(live, "ws-menu--surface")
        live.evaluate(f"document.querySelector('.ws-menu--surface .ws-menu-i[data-v={v}]').click(); true")
        live.settle(0.3)
        got = state()
        if want is None:
            assert got[1] is True, got
        else:
            assert got == want, (v, got)
    assert_clean(live, "the Surface menu on the real viewer")
