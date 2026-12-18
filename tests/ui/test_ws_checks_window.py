# Responsibility: The Checks window in a real browser: red only on failed rows, grey passed rows, "Not measured" never
#                 a pass, each row's eye shows its measure in the Viewer, and the empty, loading, error and long states.
# Boundaries: the shipped checks module; the registry and the API answers are stood in for.
from __future__ import annotations

import pytest
from conftest import assert_clean
from test_ws_measures_kit import js, open_stage, shot

pytestmark = pytest.mark.ui

CHECKS = [
    {"name": "Worst shape", "field": "worst_shape", "op": ">=", "limit": 0.1, "value": 0.21, "result": "passed", "measure": "scaled_jacobian"},
    {"name": "Cells", "field": "cells", "op": "<=", "limit": 20000000, "value": 21400000, "result": "failed", "measure": None},
    {"name": "Layer cover on walls", "field": "layer_cover_pct", "op": ">=", "limit": 95, "value": 97.2, "result": "passed", "measure": "layers"},
    {"name": "y+ estimate on the wing", "field": "y_plus_est_max", "op": "<=", "limit": 1, "value": 0.8, "result": "passed", "measure": "y_plus_est"},
    {"name": "Distance to CAD", "field": "cad_gap_max_mm", "op": "<=", "limit": 0.05, "value": 0.03, "result": "passed", "measure": "cad_gap_mm"},
    {"name": "Cells across the thinnest wall", "field": "cells_across_min", "op": ">=", "limit": 3, "value": None, "result": "not_measured", "measure": None},
]
FIELDS = [{"key": "cad_gap_max_mm", "label": "Distance to CAD", "unit": "mm", "kind": "measure"},
          {"key": "layer_cover_pct", "label": "Layer cover", "unit": "%", "kind": "measure"},
          {"key": "cells", "label": "Cells", "unit": "", "kind": "measure"}]


def _open(live, build, *, fail=False, width=1440, args=None):
    open_stage(live, width)
    return live.evaluate(f"""(async () => {{
      const B = {js(build)}, FAIL = {js(fail)};
      const {{ install }} = await import('/static/js/workspace/checks/install.js');
      let release; window.__gate = new Promise((r) => (release = r)); window.__release = release;
      const api = {{getBuild: async () => {{ await window.__gate; if (FAIL) throw new Error('500'); return B; }},
                   fields: async () => ({{fields: {js(FIELDS)}}})}};
      window.__kw = install(window.__reg, api);
      window.__kw.mount(document.getElementById('ws07-win'), {{sid: 's1'}});
      window.__shown = window.__kw.show({js(args or {"build": 6})}, {{sid: 's1'}});
      return true;
    }})()""")


def _rows(live):
    return live.evaluate("""[...document.querySelectorAll('.ws-chk-r:not(.ws-chk-hd)')].map((r) => {
      const cs = getComputedStyle(r);
      return {cls: r.className.replace('ws-chk-r ', ''), cells: [...r.children].slice(0, 4).map((c) => c.textContent.trim()),
              color: cs.color, bg: cs.backgroundColor, eye: !!r.querySelector('.ws-chk-eye')}; })""")


def test_numbers_below_one_keep_two_decimals_and_degrees_sit_on_the_number(live):
    # the house form (pkg 10, round 1): "0.10" as the plot and the chat write it; "87.3°" as the viewer writes it
    open_stage(live, 1280)
    got = live.evaluate("""(async () => {
      const { fmtValue } = await import('/static/js/workspace/measures/ramp.js');
      const { fmtCheckValue } = await import('/static/js/workspace/checks/window.js');
      return [fmtValue(0.1), fmtValue(0.2), fmtValue(0.05), fmtValue(0.131), fmtValue(0.0123), fmtValue(1.5), fmtValue(70),
              fmtValue(87.3, '°'), fmtCheckValue(15, '°'), fmtValue(0.05, 'mm'), fmtCheckValue(97.2, '%'), fmtValue(3.4, '', true)];
    })()""")
    assert got == ["0.10", "0.20", "0.05", "0.131", "0.012", "1.5", "70",
                   "87.3°", "15°", "0.05 mm", "97.2 %", "3"], got


def test_red_only_on_failed_rows_and_numbers_as_people_read_them(live):
    _open(live, {"number": 6, "status": "notes", "checks": CHECKS})
    # loading: a quiet placeholder of the table's size
    assert live.evaluate("!!document.querySelector('.ws-chk-tbl.is-loading')") is True
    live.evaluate("window.__release(); window.__shown")
    assert live.evaluate("document.querySelector('.ws-chk-t').textContent") == "Checks of #6"
    assert live.evaluate("document.querySelector('.ws-chk-s').textContent") == "Fails 1 check"
    rows = _rows(live)
    assert [r["cells"] for r in rows] == [
        ["Worst shape", "≥ 0.10", "0.21", "Passed"],
        ["Cells", "≤ 20 M", "21.4 M", "Failed"],
        ["Layer cover on walls", "≥ 95 %", "97.2 %", "Passed"],
        ["y+ estimate on the wing", "≤ 1", "0.80", "Passed"],
        ["Distance to CAD", "≤ 0.05 mm", "0.03 mm", "Passed"],
        ["Cells across the thinnest wall", "≥ 3", "-", "Not measured"],
    ], rows
    danger = live.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--danger').trim()")
    red = live.evaluate(f"(() => {{ const d = document.createElement('i'); d.style.color = '{danger}'; document.body.appendChild(d);"
                        " const c = getComputedStyle(d).color; d.remove(); return c; })()")
    for r in rows:
        if r["cls"] == "is-failed":
            assert r["color"] == red and r["bg"] != "rgba(0, 0, 0, 0)", r
        else:
            assert r["color"] != red and r["bg"] == "rgba(0, 0, 0, 0)", r
    assert [r["eye"] for r in rows] == [True, False, True, True, True, False]
    shot(live, "checks_1440")
    assert_clean(live, "the checks window")


def test_a_rows_eye_shows_that_measure_in_the_viewer(live):
    _open(live, {"number": 6, "status": "notes", "checks": CHECKS})
    live.evaluate("window.__release(); window.__shown")
    live.evaluate("document.querySelectorAll('.ws-chk-eye')[2].click(); true")
    assert live.evaluate("window.__reg.R.opened") == [["viewer", {"builds": [6], "colour_by": "y_plus_est"}]]


def test_empty_error_still_building_and_long_lists(live):
    _open(live, {"number": 6, "status": "passed", "checks": []})
    live.evaluate("window.__release(); window.__shown")
    assert live.evaluate("document.querySelector('.ws-chk-empty').textContent").startswith("No checks were set for #6.")
    _open(live, {"number": 9, "status": "building", "checks": []}, args={"builds": [9]})
    live.evaluate("window.__release(); window.__shown")
    assert live.evaluate("document.querySelector('.ws-chk-empty').textContent") == "#9 is still building. Its checks come when it ends."
    _open(live, None, fail=True)
    live.evaluate("window.__release(); window.__shown")
    err = live.evaluate("[document.querySelector('.ws-chk-empty').textContent, !!document.querySelector('.ws-chk-again')]")
    assert err == ["The checks of #6 could not be loaded.Try again", True], err
    open_stage(live, 1440)
    none = live.evaluate("""(async () => { const { install } = await import('/static/js/workspace/checks/install.js');
      const w = install({...window.__reg, currentPart: () => ({sid: 's1', build: null})}, {getBuild: async () => null});
      w.mount(document.getElementById('ws07-win'), {}); await w.show({}, {}); return document.querySelector('.ws-chk-empty').textContent; })()""")
    assert none == "Pick a build in Builds to see its checks."
    many = [{**CHECKS[i % 6], "name": f"{CHECKS[i % 6]['name']} {i + 1}"} for i in range(60)]
    _open(live, {"number": 6, "status": "notes", "checks": many})
    live.evaluate("window.__release(); window.__shown")
    scroll = live.evaluate("""(() => { const b = document.querySelector('.ws-chk-body');
      return [b.scrollHeight > b.clientHeight, getComputedStyle(b).overflowY, document.querySelector('.ws-chk-s').textContent]; })()""")
    assert scroll == [True, "auto", "Fails 10 checks"], scroll
    shot(live, "checks_long_1440")


@pytest.mark.parametrize("width", [1280, 1440, 1920, 2560])
def test_checks_at_each_width(live, width):
    _open(live, {"number": 6, "status": "notes", "checks": CHECKS}, width=width)
    live.evaluate("window.__release(); window.__shown")
    shot(live, f"checks_{width}")
    over = live.evaluate("""(() => { const w = document.getElementById('ws07-win').getBoundingClientRect();
      return [...document.querySelectorAll('.ws-chk-r, .ws-chk-h')].filter((e) => { const r = e.getBoundingClientRect();
        return r.left < w.left - 1 || r.right > w.right + 1; }).length; })()""")
    assert over == 0


def test_the_window_waits_for_its_stylesheet_and_never_shows_unstyled(live):
    # Integration, 18 Dec: in a full run the failed row read as plain text - ws_checks.css had not arrived. Here the
    # sheet is held back 600 ms on purpose: the box stays hidden and show() settles only once the sheet is in
    open_stage(live, 1440)
    got = live.evaluate(f"""(async () => {{
      const {{ install }} = await import('/static/js/workspace/checks/install.js?slow');
      const reg = {{...window.__reg, css: (h) => {{ const l = document.createElement('link'); l.rel = 'stylesheet';
        document.head.appendChild(l); setTimeout(() => {{ l.href = h + '?slow'; }}, 600); return l; }}}};
      const api = {{getBuild: async () => ({js({"number": 6, "status": "notes", "checks": CHECKS})}),
                   fields: async () => ({{fields: {js(FIELDS)}}})}};
      const w = install(reg, api), el = document.getElementById('ws07-win');
      w.mount(el, {{sid: 's1'}});
      let settled = false;
      const shown = w.show({{build: 6}}, {{sid: 's1'}}).then(() => {{ settled = true; }});
      await new Promise((r) => setTimeout(r, 200));
      const early = {{hidden: getComputedStyle(el).visibility, settled}};
      const t0 = performance.now();
      await shown;
      const r = document.querySelector('.ws-chk-r.is-failed');
      return {{early, waited: performance.now() - t0 > 250, after: getComputedStyle(el).visibility,
               bg: r ? getComputedStyle(r).backgroundColor : null}};
    }})()""", timeout=30)
    assert got["early"] == {"hidden": "hidden", "settled": False}, got
    assert got["waited"] and got["after"] == "visible", got
    assert got["bg"] and got["bg"] != "rgba(0, 0, 0, 0)", got
    assert_clean(live, "the checks window with a slow stylesheet")
