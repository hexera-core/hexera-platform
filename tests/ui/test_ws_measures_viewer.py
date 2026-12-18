# Responsibility: The viewer measures in a real browser: the size-type Colour by rows, the size ramp and its key,
#                 range by dragging the key, bands, the Surface menu, regions, a range Opus set, the orbit hint.
# Boundaries: the shipped modules under ui/js/workspace/measures; B1's registry and viewer are stood in for
#             (test_ws_measures_kit), with the mesh drawn for real.
from __future__ import annotations

import pytest
from conftest import assert_clean
from test_ws_measures_kit import js, mesh_payload, open_stage, open_viewer, shot

pytestmark = pytest.mark.ui

INSTALL = """(async () => {
  const { install } = await import('/static/js/workspace/measures/install.js');
  window.__m = install(window.__reg);
  window.__reg.R.viewerFns.forEach((f) => f(window.__vapi));
  return window.__reg.R.rows.map((r) => [r.key, r.label, r.family, r.available(window.__vapi.surf)]);
})()"""


def _setup(live, payload=None, width=1440):
    sessionStorage_clear = "try { sessionStorage.clear(); } catch (e) {} true"
    live.evaluate(sessionStorage_clear)
    open_stage(live, width)
    open_viewer(live, payload or mesh_payload(limits={"first_layer_mm": 0.05}))
    return live.evaluate(INSTALL, timeout=60)


def _apply(live, key):
    return live.evaluate(f"""(() => {{
      const row = window.__reg.R.rows.find((r) => r.key === {js(key)});
      row.apply(window.__vapi);
      const key = window.__vapi.keyHost.querySelector('.ws-mkey');
      return {{n: window.__vcalls.colours.length, label: key && key.querySelector('.ws-mkey-name').textContent,
               unit: key && key.querySelector('.ws-mkey-unit').textContent,
               hi: key && key.querySelector('.t-hi').textContent, lo: key && key.querySelector('.t-lo').textContent,
               lim: key && !key.querySelector('.ws-mkey-lim').hidden, past: key && key.querySelector('.ws-mkey-past').textContent}};
    }})()""")


def _last_colours(live):
    return live.evaluate("""(async () => {
      const { distinctColours } = await import('/static/js/workspace/measures/ramp.js');
      const c = window.__vcalls.colours[window.__vcalls.colours.length - 1];
      return c ? {n: c.length / 3, distinct: distinctColours(c), first: [c[0], c[1], c[2]]} : null;
    })()""")


def test_rows_are_the_size_measures_the_build_has(live):
    rows = _setup(live)
    assert [r[0] for r in rows] == ["size", "first_layer_mm", "y_plus_est", "layers", "cad_gap_mm"]
    assert [r[1] for r in rows] == ["Cell size", "First layer", "y+ estimate", "Layers", "Distance to CAD"]
    # Cell size is the viewer's own "size" there: registered (Compare offers it) but never a second row on the viewer
    assert all(r[2] == "size" for r in rows) and [r[3] for r in rows] == [False, True, True, True, True], rows
    # an FEA build without the wall measures lists none of them
    none = live.evaluate(f"""(() => {{ const s = {js(mesh_payload(stacks=6, slices=12, size_metrics=False))};
      return window.__reg.R.rows.map((r) => r.available(s)); }})()""")
    assert none == [False] * 5
    assert_clean(live, "the viewer measures")


def test_a_measure_colours_the_mesh_and_draws_its_own_key(live):
    _setup(live)
    a = _apply(live, "first_layer_mm")
    assert a["n"] == 1 and a["label"] == "First layer" and a["unit"] == "mm", a
    assert a["lim"] is True and "past the limit" in a["past"], a
    c = _last_colours(live)
    faces = live.evaluate("window.__vapi.faceCount")
    assert c["n"] == faces and c["distinct"] > 20, c
    # the built-in key is never drawn by us, and clearing gives the part its own colours back
    cleared = live.evaluate("""(() => { window.__reg.R.rows.find((r) => r.key === 'first_layer_mm').clear(window.__vapi);
      return {key: !!window.__vapi.keyHost.querySelector('.ws-mkey'), last: window.__vcalls.colours.at(-1),
              legend: document.querySelectorAll('.v-legend').length}; })()""")
    assert cleared == {"key": False, "last": None, "legend": 0}, cleared
    assert_clean(live, "colouring by first layer")


def test_cell_size_reads_the_mesh_unit_and_shows_mm(live):
    """FEA solids ship size in the mesh's own unit (often metres): the key reads that unit and shows mm."""
    import copy
    base = mesh_payload(limits={"first_layer_mm": 0.05})
    _setup(live, base)
    in_mm = _apply(live, "size")
    metres = copy.deepcopy(base)
    metres["quality_fields"]["metrics"]["size"]["unit"] = "m"
    _setup(live, metres)
    in_m = _apply(live, "size")
    assert in_mm["unit"] == "mm" and in_m["unit"] == "mm", (in_mm, in_m)
    ratio = float(in_m["hi"].replace(",", "")) / float(in_mm["hi"].replace(",", ""))
    assert 990 < ratio < 1010, (in_mm, in_m)
    # first layer is always true mm: a stray unit on it changes nothing
    odd = copy.deepcopy(base)
    odd["quality_fields"]["workspace_metrics"]["first_layer_mm"]["unit"] = "m"
    _setup(live, odd)
    assert _apply(live, "first_layer_mm")["unit"] == "mm"


def test_measures_merged_into_metrics_show_and_the_viewers_own_stay_its_own(live):
    """The grid-surface route merges the new measures into metrics (family size, no limit): they still show. A measure
    the viewer lists itself (in metrics with a limit, e.g. a snappy mesh's size) never gets a second row."""
    import copy
    p = copy.deepcopy(mesh_payload(limits={"first_layer_mm": 0.05}))
    qf = p["quality_fields"]
    for k, md in qf.pop("workspace_metrics").items():
        qf["metrics"][k] = {key: v for key, v in md.items() if key != "limit"}
    qf["metrics"]["size"]["limit"] = 5.0
    _setup(live, p)
    keys = live.evaluate("window.__reg.R.rows.filter((r) => r.available(window.__vapi.surf)).map((r) => r.key)")
    assert keys == ["first_layer_mm", "y_plus_est", "layers", "cad_gap_mm"], keys
    a = _apply(live, "first_layer_mm")
    assert a["unit"] == "mm" and a["lim"] is False, a


def test_size_ramp_is_calm_and_only_crimson_past_a_limit(live):
    _setup(live)
    out = live.evaluate("""(async () => {
      const R = await import('/static/js/workspace/measures/ramp.js');
      const ramp = []; for (let i = 0; i <= 100; i++) ramp.push(R.rampAt(i / 100));
      const vals = new Float32Array([0, 0.5, 1, 2, NaN]);
      const c = R.colourValues(vals, {lo: 0, hi: 1, limit: 1.5, low: false});
      return {ends: [ramp[0], ramp[50], ramp[100]], spread: Math.max(...ramp.map((x) => Math.max(...x) - Math.min(...x))),
              past: [...c.slice(9, 12)], none: [...c.slice(12, 15)], PAST: R.PAST, NONE: R.NO_VALUE};
    })()""")
    # graphite -> stone -> cream: grey all the way (no hue; viridis would spread channels by 100+)
    assert out["ends"] == [[74, 73, 68], [175, 174, 162], [226, 224, 212]], out
    assert out["spread"] <= 15, out
    assert out["past"] == out["PAST"] == [210, 19, 25] and out["none"] == out["NONE"], out


@pytest.mark.parametrize("n", [5, 10, 20])
def test_bands_give_exactly_n_colours(live, n):
    _setup(live)
    _apply(live, "size")                      # no limit, every face has a value: only ramp colours
    live.evaluate("""(() => { const b = window.__vapi.menuHost.querySelector('.ws-menu--bands');
      return !b.hidden; })()""")
    picked = live.evaluate(f"""(() => {{
      const m = window.__vapi.menuHost.querySelector('.ws-menu--bands');
      m.querySelector('.ws-menu-b').click();
      const it = [...m.querySelectorAll('.ws-menu-i')].find((b) => b.dataset.v === '{n}');
      it.click();
      return m.querySelector('.ws-menu-b').getAttribute('aria-expanded');
    }})()""")
    assert picked == "false"
    c = _last_colours(live)
    assert c["distinct"] == n, c
    # the key shows the same n bands: n hard steps in its background
    steps = live.evaluate("getComputedStyle(window.__vapi.keyHost.querySelector('.ws-mkey-bar')).backgroundImage.match(/rgb\\(/g).length")
    assert steps == 2 * n, steps
    live.evaluate("""(async () => { (await import('/static/js/workspace/measures/colour.js')).setBands(0); })()""")


def test_dragging_the_key_changes_range_and_colours_together_and_double_click_resets(live):
    _setup(live)
    _apply(live, "size")
    before = live.evaluate("""(() => { const k = window.__vapi.keyHost;
      const e = k.querySelector('.e-hi').getBoundingClientRect(), b = k.querySelector('.ws-mkey-bar').getBoundingClientRect();
      return {hi: k.querySelector('.t-hi').textContent, x: e.left + e.width / 2, y: e.top + e.height / 2, h: b.height,
              n: window.__vcalls.colours.length, c: [...window.__vcalls.colours.at(-1).slice(0, 30)]}; })()""")
    # the browser's own mouse drags the top end half way down the bar
    x, y = before["x"], before["y"]
    live._send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
    live._send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
    for k in range(1, 11):
        live._send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y + before["h"] * 0.05 * k, "button": "left", "buttons": 1})
    live._send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y + before["h"] * 0.5, "button": "left", "clickCount": 1})
    live.settle(0.2)
    after = live.evaluate("""(() => { const k = window.__vapi.keyHost;
      return {hi: k.querySelector('.t-hi').textContent, n: window.__vcalls.colours.length,
              c: [...window.__vcalls.colours.at(-1).slice(0, 30)]}; })()""")
    assert float(after["hi"]) < float(before["hi"]) * 0.75, (before, after)
    assert after["n"] > before["n"] and after["c"] != before["c"], "the mesh did not change with the key"
    # a double-click on the bar puts the whole range back
    bar = live.evaluate("""(() => { const b = window.__vapi.keyHost.querySelector('.ws-mkey-bar').getBoundingClientRect();
      return [b.left + b.width / 2, b.top + b.height / 2]; })()""")
    live._send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": bar[0], "y": bar[1], "button": "left", "clickCount": 2})
    live._send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": bar[0], "y": bar[1], "button": "left", "clickCount": 2})
    live.settle(0.2)
    reset = live.evaluate("window.__vapi.keyHost.querySelector('.t-hi').textContent")
    assert reset == before["hi"], (reset, before)
    assert_clean(live, "dragging the key")


def test_a_range_opus_set_lands_on_the_measure(live):
    _setup(live)
    # the viewer's colourBy(key, {range}) sets api.range, then applies the row; a push while shown lands at once
    live.evaluate("window.__vapi.range = [0.2, 0.6]; true")
    a = _apply(live, "y_plus_est")
    assert (a["lo"], a["hi"]) == ("0.20", "0.60"), a
    live.evaluate("""window.__reg.emitPush({status: 'view', show: {window: 'viewer', colour_by: 'y_plus_est', range: [0.1, 0.5]}}); true""")
    got = live.evaluate("[window.__vapi.keyHost.querySelector('.t-lo').textContent, window.__vapi.keyHost.querySelector('.t-hi').textContent]")
    assert got == ["0.10", "0.50"], got


def test_surface_menu_sets_the_modes(live):
    _setup(live)
    got = live.evaluate("""(() => {
      const m = window.__vapi.menuHost.querySelector('.ws-menu--surface');
      const pick = (v) => { m.querySelector('.ws-menu-b').click(); m.querySelector(`.ws-menu-i[data-v="${v}"]`).click(); };
      const labels = (() => { m.querySelector('.ws-menu-b').click();
        const l = [...m.querySelectorAll('.ws-menu-i')].map((b) => b.textContent); m.querySelector('.ws-menu-b').click(); return l; })();
      pick('wire'); pick('section'); pick('solid');
      return {labels, calls: window.__vcalls};
    })()""")
    assert got["labels"] == ["Solid", "Solid + edges", "Wire", "Section"]
    assert got["calls"]["surface"] == ["wire", "solid"], got
    assert got["calls"]["section"] == [False, True, False], got


def test_regions_show_only_all_none(live):
    _setup(live)
    got = live.evaluate("""(() => {
      const m = window.__vapi.menuHost.querySelector('.ws-menu--regions');
      m.querySelector('.ws-menu-b').click();
      const heads = [...m.querySelectorAll('.ws-reg-h')].map((h) => h.textContent);
      const names = [...m.querySelectorAll('.ws-reg-n')].map((b) => b.textContent);
      const row = (name) => [...m.querySelectorAll('.ws-reg-r')].find((r) => r.querySelector('.ws-reg-n').textContent === name);
      const showDisabled = m.querySelector('.ws-reg-f [data-a=show]').disabled;
      row('Nose cap').querySelector('.ws-reg-n').click();
      m.querySelector('.ws-reg-f [data-a=only]').click();
      const label = m.querySelector('.ws-menu-l').textContent;
      const eyesAfterOnly = [...m.querySelectorAll('.ws-reg-eye')].map((e) => e.getAttribute('aria-pressed'));
      m.querySelector('.ws-reg-f [data-a=none]').click();
      row('Upper skin').querySelector('.ws-reg-eye').click();
      m.querySelector('.ws-reg-f [data-a=show]').click();
      m.querySelector('.ws-reg-f [data-a=all]').click();
      return {heads, names, showDisabled, label, eyesAfterOnly, shown: window.__vcalls.shown};
    })()""")
    assert got["heads"] == ["Parts · 1", "Named faces · 3"], got
    assert got["showDisabled"] is True
    assert got["label"] == "Regions · 1 of 4", got
    assert got["eyesAfterOnly"] == ["false", "true", "false", "false"], got
    shown = got["shown"]
    assert shown[0] == ["p_nose"]                  # Only: the picked region alone
    assert shown[1] == []                          # None
    assert shown[2] == ["p_body"]                  # the eye of Upper skin
    assert sorted(shown[3]) == ["p_body", "p_nose"]   # Show: the picked one added back
    assert shown[4] is None                        # All
    assert_clean(live, "the regions list")


def test_the_orbit_hint_shows_once_per_session(live):
    _setup(live)
    first = live.evaluate("document.querySelectorAll('.ws-orbit-hint').length")
    assert first == 1
    assert live.evaluate("document.querySelector('.ws-orbit-hint').textContent") == \
        "Drag to orbit · scroll to zoom · Shift-drag to pan"
    again = live.evaluate("""(async () => { const { showOrbitHint } = await import('/static/js/workspace/measures/hint.js');
      return showOrbitHint(window.__vapi) === null; })()""")
    assert again is True


@pytest.mark.parametrize("width", [1280, 1440, 1920, 2560])
def test_screens_at_each_width(live, width):
    _setup(live, width=width)
    _apply(live, "first_layer_mm")
    live.evaluate("""(() => { const m = window.__vapi.menuHost.querySelector('.ws-menu--regions');
      m.querySelector('.ws-menu-b').click(); return true; })()""")
    live.settle(0.5)
    shot(live, f"measures_first_layer_{width}")
    over = live.evaluate("""(() => { const w = document.getElementById('ws07-win').getBoundingClientRect();
      const out = [...document.querySelectorAll('.ws-mkey, .ws-menu-b, .ws-menu-p:not([hidden])')].filter((e) => {
        const r = e.getBoundingClientRect(); return r.left < w.left - 1 || r.right > w.right + 1 || r.top < w.top - 1 || r.bottom > w.bottom + 1; });
      return out.map((e) => e.className); })()""")
    assert over == [], f"clipped at {width}px: {over}"
