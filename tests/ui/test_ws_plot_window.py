# Responsibility: Verify the Plot window in a real browser: a plot Opus sends draws its points; hovering a point says
#   its build and numbers; a click shows that build (Viewer + "About #N"); Add plot keeps both plots after a reload;
#   expand, duplicate and close work; the empty, error and histogram states say plain words; the plot card opens the
#   window.
# Boundaries: the package's own modules (ui/js/workspace/plot/) in the console page, with the workspace api and the
#   frame stood in for by recorders; the data is the chart test's fixed set.
from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import assert_clean
from test_ws_plot_chart import FIELDS, HISTS, PRELUDE, SERIES, SPEC, spreads_of

pytestmark = pytest.mark.ui

SID = "s-plot-1"
BUILDS = [{"number": n, "status": "passed", "engine": "hexcore"} for n in range(5, 11)]

# a stand-in api and frame, each call recorded on window.__calls; `fail` makes series answer null (the server down)
SETUP = """
  (async () => {
    const host = __PRELUDE__;
    const { createPlotWindow } = await import('/static/js/workspace/plot/plot_window.js');
    window.__calls = [];
    window.__fail = false;
    window.__builds = null;
    const D = __D__;
    const api = {
      fields: async (sid) => ({ fields: D.fields }),
      listBuilds: async (sid) => ({ builds: window.__builds || D.builds }),
      series: async (sid, spec) => { window.__calls.push(['series', spec]); return window.__fail ? null : D.series; },
      spreads: async (sid, n) => { window.__calls.push(['spreads', n]);
        return window.__fail ? null : D.spreads[n] || { build: n, default: null, measures: [], note: `Build #${n} has no mesh to plot.` }; },
    };
    const win = createPlotWindow({ api,
      openWindow: (id, args) => window.__calls.push(['openWindow', id, args]),
      setContext: (c) => window.__calls.push(['setContext', c]),
      light: (n, bar) => window.__calls.push(['light', n, bar]),
      currentPart: () => ({ sid: D.sid, build: null }) });
    window.__win = win;
    win.mount(host, { sid: D.sid });
    return true;
  })()
"""


def setup(live, *, clear=True, builds=None, spreads=None, fresh=False):
    """`clear`: forget the part's plots; its opening plots too only with `fresh` (else they count as shown)."""
    if clear:
        live.evaluate(f"localStorage.removeItem('hexera.plots.{SID}')")
        if not fresh:
            live.evaluate(f"localStorage.setItem('hexera.plots.{SID}', JSON.stringify({{plots: [], seeded: true, first: true}}))")
    data = {"fields": FIELDS, "builds": BUILDS if builds is None else builds, "series": SERIES, "sid": SID,
            "spreads": spreads or {h["build"]: spreads_of(h) for h in HISTS}}
    live.evaluate(SETUP.replace("__PRELUDE__", PRELUDE).replace("__D__", json.dumps(data)))
    live.wait_for("document.querySelector('#t-host .wsp-head')", what="the Plot window")


def plots(live):
    return live.evaluate("""[...document.querySelectorAll('#t-host .wsp-plot')].map(p => ({
      marks: p.querySelectorAll('.pl-pt').length, msg: (p.querySelector('.wsp-msg') || {}).textContent || '',
      note: p.querySelector('.wsp-note').hidden ? '' : p.querySelector('.wsp-note').textContent,
      wide: p.classList.contains('is-wide'), h: p.querySelector('.wsp-chart').getBoundingClientRect().height,
      picks: [...p.querySelectorAll('.wsp-sel')].map(s => [s.dataset.key, s.value])}))""")


def click_el(live, js):
    x, y = live.evaluate(f"""(() => {{ const r = ({js}).getBoundingClientRect();
      return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")
    live.click(x, y)


def test_an_opus_plot_draws_hover_says_the_build_and_a_click_shows_it(live):
    setup(live)
    head = live.evaluate("document.querySelector('#t-host .wsp-head').textContent")
    empty = live.evaluate("document.querySelector('#t-host .wsp-empty').textContent")
    assert "Plot" in head and "all 6 builds" in head, head
    assert empty.startswith("No plots yet. Ask Opus in the chat"), empty
    # the view push Opus's plot tool sends: window "plot" with its PlotSpec
    live.evaluate(f"window.__win.show({{window: 'plot', plot: {json.dumps(SPEC)}}})")
    live.wait_for("document.querySelectorAll('#t-host .pl-pt').length === 6", what="six points")
    got = plots(live)
    assert len(got) == 1 and got[0]["marks"] == 6, got
    assert dict(got[0]["picks"]) == {"kind": "scatter", "y": "worst_shape", "x": "base_size_mm",
                                     "colour_by": "growth", "lines_by": ""}, got
    assert live.evaluate("document.querySelector('#t-host .wsp-empty').hidden") is True

    # hover point #7 with the real pointer: its build and numbers, said plainly
    click_target = "document.querySelector('#t-host .pl-pt[data-build=\"7\"] .pl-dot')"
    x, y = live.evaluate(f"""(() => {{ const r = {click_target}.getBoundingClientRect();
      return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")
    live._send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
    live.wait_for("!document.querySelector('#t-host .wsp-tip').hidden", what="the hover card")
    tip = live.evaluate("document.querySelector('#t-host .wsp-tip').textContent")
    assert tip == "#7 \u00b7 base size 4 mm \u00b7 worst shape 0.21 \u00b7 growth 1.2", tip

    # the failing build's card says what it fails
    click_el(live, "document.querySelector('#t-host .pl-pt[data-build=\"6\"] .pl-dot')")
    calls = live.evaluate("window.__calls.filter(c => c[0] !== 'series')")
    assert calls == [["setContext", {"build": 6}], ["openWindow", "viewer", {"builds": [6]}]], calls
    live.evaluate("window.__calls = []")
    x, y = live.evaluate("""(() => { const r = document.querySelector('#t-host .pl-pt[data-build="6"] .pl-dot')
      .getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()""")
    live._send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 2, "y": 880})     # away, then back on it
    live._send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
    live.wait_for("document.querySelector('#t-host .wsp-tip-fail')", what="the failing build's hover card")
    assert live.evaluate("document.querySelector('#t-host .wsp-tip-fail').textContent") == "Fails: Worst shape"

    # the same plot sent again is not drawn twice
    live.evaluate(f"window.__win.show({{window: 'plot', plot: {json.dumps(SPEC)}}})")
    assert len(plots(live)) == 1
    assert_clean(live, "an Opus plot")


def test_add_plot_keeps_both_plots_after_a_reload(live, base_url):
    setup(live)
    live.evaluate(f"window.__win.show({{plot: {json.dumps(SPEC)}}})")
    live.wait_for("document.querySelectorAll('#t-host .pl-pt').length === 6", what="the first plot")
    click_el(live, "document.querySelector('#t-host .wsp-add')")
    live.wait_for("document.querySelectorAll('#t-host .wsp-plot').length === 2", what="a second plot")
    # Add plot proposes a setting against a measure; the person changes it to a line
    live.evaluate("""(() => { const s = document.querySelectorAll('#t-host .wsp-plot')[1].querySelector('select[data-key=kind]');
      s.value = 'line'; s.dispatchEvent(new Event('change')); })()""")
    live.wait_for("document.querySelectorAll('#t-host .wsp-plot')[1].querySelector('.pl-line')", what="the line")
    before = plots(live)
    assert [dict(p["picks"])["kind"] for p in before] == ["scatter", "line"], before

    # a reload: the page is new, the plots come back from this part's store
    live.open(f"{base_url}/ui", ready="document.getElementById('stage').children.length > 0")
    setup(live, clear=False)
    live.wait_for("document.querySelectorAll('#t-host .wsp-plot').length === 2"
                  " && document.querySelectorAll('#t-host .wsp-plot')[1].querySelector('.pl-line')",
                  what="both plots after the reload")
    after = plots(live)
    assert [p["picks"] for p in after] == [p["picks"] for p in before], (before, after)
    assert_clean(live, "Add plot and a reload")


def test_expand_duplicate_and_close(live):
    setup(live)
    live.evaluate(f"window.__win.show({{plot: {json.dumps(SPEC)}}})")
    live.wait_for("document.querySelectorAll('#t-host .pl-pt').length === 6", what="the plot")
    h0 = plots(live)[0]["h"]
    click_el(live, "document.querySelector('#t-host .wsp-expand')")
    live.wait_for("document.querySelector('#t-host .wsp-plot.is-wide')", what="the expanded plot")
    live.settle(0.3)
    assert plots(live)[0]["h"] > h0 + 100, (h0, plots(live))
    assert live.evaluate("document.querySelector('#t-host .wsp-shrink').getAttribute('aria-label')") == "Make smaller"
    click_el(live, "document.querySelector('#t-host .wsp-copy')")
    live.wait_for("document.querySelectorAll('#t-host .wsp-plot').length === 2"
                  " && document.querySelectorAll('#t-host .wsp-plot')[1].querySelectorAll('.pl-pt').length === 6",
                  what="the copy")
    click_el(live, "document.querySelectorAll('#t-host .wsp-close')[1]")
    live.wait_for("document.querySelectorAll('#t-host .wsp-plot').length === 1", what="one plot after Close")
    click_el(live, "document.querySelector('#t-host .wsp-close')")
    live.wait_for("!document.querySelector('#t-host .wsp-empty').hidden", what="the empty line")
    assert_clean(live, "expand, duplicate and close")


def test_ticked_builds_go_to_the_series_and_the_head_says_how_many(live):
    setup(live)
    live.evaluate(f"window.__win.show({{plot: {json.dumps(SPEC)}}})")
    live.wait_for("document.querySelectorAll('#t-host .pl-pt').length === 6", what="the plot")
    live.evaluate("window.__calls = []; window.__win.show({builds: [5, 6, 7, 8, 9, 10, 11, 12]})")
    live.wait_for("window.__calls.some(c => c[0] === 'series')", what="the series read again")
    spec = live.evaluate("window.__calls.find(c => c[0] === 'series')[1]")
    assert spec["builds"] == [5, 6, 7, 8, 9, 10, 11, 12] and spec["x"] == "base_size_mm", spec
    head = live.evaluate("document.querySelector('#t-host .wsp-head').textContent")
    assert head.startswith("Plot") and "8 builds ticked" in head, head
    assert_clean(live, "ticked builds")


def test_error_and_histogram_states(live):
    setup(live)
    live.evaluate("window.__fail = true")
    live.evaluate(f"window.__win.show({{plot: {json.dumps(SPEC)}}})")
    live.wait_for("document.querySelector('#t-host .wsp-retry')", what="the error line")
    msg = plots(live)[0]["msg"]
    assert msg.startswith("The numbers for this plot could not be read just now.") and "Error" not in msg, msg
    live.evaluate("window.__fail = false")
    click_el(live, "document.querySelector('#t-host .wsp-retry')")
    live.wait_for("document.querySelectorAll('#t-host .pl-pt').length === 6", what="the plot after Try again")

    # a histogram of two builds: what it is of is picked, the builds and what is past the limit named in words
    hist = {"kind": "histogram", "x": None, "y": None, "colour_by": None, "lines_by": None, "builds": [5, 7],
            "checks": True}
    live.evaluate(f"window.__win.show({{plot: {json.dumps(hist)}}})")
    live.wait_for("document.querySelectorAll('#t-host .pl-bing').length === 6", what="the histogram")
    first = plots(live)[0]
    assert first["note"] == "#5 and #7 \u00b7 past limit 0.10: 3 and none", first
    assert dict(first["picks"]) == {"kind": "histogram", "measure": "scaled_jacobian"}, first
    calls = live.evaluate("window.__calls.filter(c => c[0] === 'spreads')")
    assert calls == [["spreads", 5], ["spreads", 7]], calls
    assert_clean(live, "the error and histogram states")


def test_the_plot_card_opens_the_plot_window(live):
    out = live.evaluate("""(async () => {
      const host = __PRELUDE__;
      const { renderPlotCard } = await import('/static/js/workspace/plot/plot_card.js');
      window.__calls = [];
      const card = {kind: 'plot', ref: [__SPEC__], title: '2 plots in the Plot window',
                    rows: [['Worst shape against base size', '6 builds'], ['Shape spread of #5 and #7', '']]};
      const el = document.createElement('div'); host.appendChild(el);
      renderPlotCard(el, card, {openWindow: (id, a) => window.__calls.push([id, a])});
      el.querySelectorAll('.wsp-card-row')[0].click();
      el.querySelectorAll('.wsp-card-row')[1].click();
      return {title: el.querySelector('.wsp-card-t').textContent,
              rows: [...el.querySelectorAll('.wsp-card-row')].map(r => r.textContent), calls: window.__calls};
    })()""".replace("__PRELUDE__", PRELUDE).replace("__SPEC__", json.dumps(SPEC)))
    assert out["title"] == "2 plots in the Plot window", out
    assert out["rows"] == ["Worst shape against base size6 builds", "Shape spread of #5 and #7"], out
    assert out["calls"] == [["plot", {"plot": SPEC}], ["plot", {}]], out
    assert_clean(live, "the plot card")


def test_a_plot_alone_on_the_last_row_fills_it(live):
    setup(live)
    live.evaluate("document.getElementById('t-host').style.width = '1400px'")
    specs = [SPEC, {**SPEC, "kind": "line"}, {**SPEC, "kind": "bar"}]
    live.evaluate(f"window.__win.show({{plots: {json.dumps(specs)}}})")
    live.wait_for("document.querySelectorAll('#t-host .wsp-plot').length === 3", what="three plots")
    live.settle(0.3)
    rects = """[...document.querySelectorAll('#t-host .wsp-plot')].map(p => { const r = p.getBoundingClientRect();
      return [Math.round(r.left), Math.round(r.top), Math.round(r.width)]; })"""
    list_w = live.evaluate("Math.round(document.querySelector('#t-host .wsp-list').getBoundingClientRect().width)")
    got = live.evaluate(rects)
    # two side by side, then the third across the whole row: no hole
    assert got[0][1] == got[1][1] and got[0][0] < got[1][0], got
    assert got[2][1] > got[0][1] and abs(got[2][2] - list_w) <= 1, (got, list_w)
    # one closed: two side by side, neither stretched
    live.evaluate("document.querySelectorAll('#t-host .wsp-close')[2].click()")
    live.wait_for("document.querySelectorAll('#t-host .wsp-plot').length === 2", what="two plots")
    live.settle(0.3)
    got = live.evaluate(rects)
    assert got[0][1] == got[1][1] and abs(got[0][2] - got[1][2]) <= 1, got
    live.evaluate("document.getElementById('t-host').style.width = '800px'")
    assert_clean(live, "a plot alone on the last row")


def _fact_build(n, base, growth, worst, cells, status="passed"):
    return {"number": n, "status": status, "engine": "hexcore",
            "facts": {"base_size_mm": base, "growth": growth, "worst_shape": worst, "cells": cells},
            "checks": [{"name": "Worst shape", "field": "worst_shape", "op": ">=", "limit": 0.1, "value": worst,
                        "result": "passed" if worst >= 0.1 else "failed", "measure": None}]}


FACT_BUILDS = [_fact_build(5, 2.0, 1.1, 0.15, 9000000), _fact_build(6, 3.0, 1.3, 0.08, 6000000),
               _fact_build(7, 4.0, 1.2, 0.21, 3400000)]
SPREAD_PICKS = {"kind": "histogram", "measure": "scaled_jacobian"}
STARTER_PICKS = [{"kind": "scatter", "y": "worst_shape", "x": "base_size_mm", "colour_by": "growth", "lines_by": ""},
                 {"kind": "scatter", "y": "cells", "x": "base_size_mm", "colour_by": "growth", "lines_by": ""}]
EMPTY = "document.querySelector('#t-host .wsp-empty')"


def test_a_part_nobody_has_plotted_starts_with_the_plots_of_what_changed_once(live):
    building = {"number": 5, "status": "building", "engine": "hexcore", "facts": {"base_size_mm": 2.0, "growth": 1.1},
                "checks": []}
    # nothing finished yet: the one line, and nothing else
    setup(live, builds=[building], fresh=True)
    live.wait_for(f"{EMPTY}.textContent", what="the waiting line")
    assert live.evaluate(f"{EMPTY}.textContent") == "Plots appear when the mesh is done."
    assert plots(live) == [] and live.evaluate("document.querySelector('#t-host .wsp-add').hidden") is True
    assert live.evaluate("document.querySelector('#t-host .wsp-head h2').textContent") == "Plot"

    # the first mesh is done: its own spread, at once and with nothing to set up, while the next one builds
    live.evaluate(f"window.__builds = {json.dumps([FACT_BUILDS[0], {**building, 'number': 6}])}; window.__win.refresh()")
    live.wait_for("document.querySelectorAll('#t-host .pl-bing').length === 3", what="the first mesh's spread")
    assert live.evaluate("document.querySelector('#t-host .wsp-head h2').textContent") == "Plot \u00b7 Build #5"
    only = plots(live)
    assert len(only) == 1 and only[0]["picks"] == [["measure", "scaled_jacobian"]], only
    assert only[0]["note"] == "Build #5 \u00b7 42,031 elements \u00b7 3 past limit 0.10", only

    # the others finish: the newest two lie over each other, and the plots of what changed join, limits first
    live.evaluate(f"window.__builds = {json.dumps(FACT_BUILDS)}; window.__win.refresh()")
    live.wait_for("document.querySelectorAll('#t-host .wsp-plot').length === 3"
                  " && [...document.querySelectorAll('#t-host .wsp-plot')].slice(1).every(p => p.querySelectorAll('.pl-pt').length === 6)",
                  what="two starter plots with their points")
    assert [dict(p["picks"]) for p in plots(live)] == [SPREAD_PICKS, *STARTER_PICKS], plots(live)
    assert "all 3 builds" in live.evaluate("document.querySelector('#t-host .wsp-head').textContent")
    assert live.evaluate(f"{EMPTY}.hidden") is True
    assert live.evaluate("document.querySelector('#t-host .wsp-add').textContent") == "Add plot"
    assert not [c for c in live.evaluate("window.__calls") if c[0] in ("openWindow", "setContext")]

    # a reload keeps them and adds none
    setup(live, clear=False, builds=FACT_BUILDS)
    live.wait_for("document.querySelectorAll('#t-host .wsp-plot .pl-pt:not(.pl-bing)').length === 12"
                  " && document.querySelector('#t-host .pl-bing')", what="the kept plots")
    live.settle(0.3)
    assert [dict(p["picks"]) for p in plots(live)] == [SPREAD_PICKS, *STARTER_PICKS]

    # closed starters stay closed
    live.evaluate("document.querySelectorAll('#t-host .wsp-close').forEach(b => b.click())")
    live.wait_for(f"!{EMPTY}.hidden", what="the empty line")
    setup(live, clear=False, builds=FACT_BUILDS)
    live.wait_for("document.querySelector('#t-host .wsp-head').textContent.includes('all 3 builds')", what="the builds")
    live.settle(0.3)
    assert plots(live) == []
    assert live.evaluate(f"{EMPTY}.textContent").startswith("No plots yet. Ask Opus in the chat")
    assert_clean(live, "the starter plots")


def test_a_plot_opus_sends_first_is_the_choice_and_no_starters_join_it(live):
    live.evaluate(f"localStorage.removeItem('hexera.plots.{SID}')")
    data = {"fields": FIELDS, "builds": FACT_BUILDS, "series": SERIES, "spreads": {}, "sid": SID}
    # the frame's order: mount, then at once the push's show - before the part's builds are read
    live.evaluate(SETUP.replace("__PRELUDE__", PRELUDE).replace("__D__", json.dumps(data))
                  .replace("win.mount(host, { sid: D.sid });",
                           f"win.mount(host, {{ sid: D.sid }}); win.show({{plot: {json.dumps({**SPEC, 'y': 'cells'})}}});"))
    live.wait_for("document.querySelectorAll('#t-host .pl-pt').length === 6", what="Opus's plot")
    live.settle(0.4)
    got = plots(live)
    assert len(got) == 1 and dict(got[0]["picks"])["y"] == "cells", got
    assert json.loads(live.evaluate(f"localStorage.getItem('hexera.plots.{SID}')"))["seeded"] is True


def test_the_starters_follow_what_changed(live):
    got = live.evaluate("""(async () => {
      const { starterSpecs } = await import('/static/js/workspace/plot/starters.js');
      const F = [['base_size_mm', 'setting'], ['growth', 'setting'], ['first_layer_mm', 'setting'],
                 ['worst_shape', 'measure'], ['cells', 'measure'], ['layer_cover_pct', 'measure'], ['nodes', 'measure']]
        .map(([key, kind]) => ({ key, kind, label: key, unit: '' }));
      const ch = [{ field: 'worst_shape' }, { field: 'cells' }, { field: 'layer_cover_pct' }];
      const b = (number, facts, status = 'passed') => ({ number, status, facts, checks: ch });
      return {
        one: starterSpecs(F, [b(1, { base_size_mm: 4, growth: 1.2, worst_shape: .2, cells: 3 }),
                              b(2, { base_size_mm: 5, growth: 1.2, worst_shape: .2, cells: 2 })]),
        layers: starterSpecs(F, [b(1, { base_size_mm: 4, first_layer_mm: .01, worst_shape: .2, cells: 3, layer_cover_pct: 90 }),
                                 b(2, { base_size_mm: 5, first_layer_mm: .02, worst_shape: .2, cells: 2, layer_cover_pct: 97 })]),
        same: starterSpecs(F, [b(7, { base_size_mm: 4, worst_shape: .2 }), b(9, { base_size_mm: 4, worst_shape: .21 }),
                               b(8, { base_size_mm: 4, worst_shape: .2 })]),
        alone: starterSpecs(F, [b(1, { base_size_mm: 4, worst_shape: .2 }), b(2, { base_size_mm: 5 }, 'building')]),
      };
    })()""")
    # one setting changed: lines of the judged numbers against it
    assert [(s["kind"], s["x"], s["y"], s["colour_by"]) for s in got["one"]] == [
        ("line", "base_size_mm", "worst_shape", None), ("line", "base_size_mm", "cells", None)], got
    # the first layer changed too: its colour, and a third plot of layer cover against it
    assert [(s["x"], s["y"], s["colour_by"]) for s in got["layers"]] == [
        ("base_size_mm", "worst_shape", "first_layer_mm"), ("base_size_mm", "cells", "first_layer_mm"),
        ("first_layer_mm", "layer_cover_pct", None)], got
    # the same settings built again: nothing changed to plot; the window already opens on their spread
    assert got["same"] == [], got
    assert got["alone"] == [], got


# -------------------------------------------------------------------------------------------- one mesh, real counts
#: the contract's example: the public bracket's 6,785 elements, as the worker counted them
BRACKET = json.loads((Path(__file__).parents[1] / "fixtures" / "workspace" / "spreads.json").read_text())
ONE = [{"number": 1, "status": "passed", "engine": "gmsh", "facts": {"cells": 6785, "worst_shape": 0.154, "cells_across_min": 2.43},
        "checks": []}]


def _options(live):
    return live.evaluate("[...document.querySelector('#t-host .wsp-measure').options].map(o => o.textContent)")


def _pick(live, key, value, plot=0):
    live.evaluate(f"""(() => {{ const s = document.querySelectorAll('#t-host .wsp-plot')[{plot}].querySelector('select[data-key={key}]');
      s.value = {json.dumps(value)}; s.dispatchEvent(new Event('change')); }})()""")


def test_one_finished_mesh_opens_on_its_shape_and_offers_only_what_was_measured(live):
    setup(live, builds=ONE, spreads={1: BRACKET}, fresh=True)
    live.wait_for("document.querySelectorAll('#t-host .pl-bing').length === 17", what="the bracket's shape spread")
    assert live.evaluate("document.querySelector('#t-host .wsp-head h2').textContent") == "Plot \u00b7 Build #1"
    assert plots(live)[0]["note"] == "Build #1 \u00b7 6,785 elements \u00b7 none past limit 0.10"
    assert _options(live) == ["Element shape", "Element size (mm)", "Growth between neighbours", "Largest angle (\u00b0)",
                              "Smallest angle (\u00b0)", "Aspect ratio"]
    assert live.evaluate("document.querySelectorAll('#t-host .pl-limit').length") == 1
    assert live.evaluate("document.querySelectorAll('#t-host .band-past, #t-host .pl-binpast').length") == 0
    # through the thickness there is one number, not a spread: a line by the plot
    assert live.evaluate("document.querySelector('#t-host .wsp-more').textContent") == \
        "Fewest elements through a wall: about 2.4."

    # a click lights that bar's elements on the mesh, the first bar everything below its end
    live.evaluate("document.querySelector('#t-host .pl-bing').dispatchEvent(new MouseEvent('click', {bubbles: true}))")
    calls = live.evaluate("window.__calls.filter(c => !['spreads', 'series'].includes(c[0]))")
    assert [c[0] for c in calls] == ["setContext", "openWindow", "light"], calls
    assert calls[2][1] == 1 and {k: calls[2][2][k] for k in ("measure", "from", "to", "first", "last")} == \
        {"measure": "scaled_jacobian", "from": 0.15, "to": 0.2, "first": True, "last": False}, calls

    # size: lengths on an axis of equal factors, no limit, so no line and no Checks button
    _pick(live, "measure", "size")
    live.wait_for("document.querySelector('#t-host .pl-title').textContent.startsWith('Element size')", what="the sizes")
    assert plots(live)[0]["note"] == "Build #1 \u00b7 6,785 elements"
    assert live.evaluate("document.querySelectorAll('#t-host .pl-limit').length") == 0
    assert live.evaluate("document.querySelector('#t-host .wsp-checks').hidden") is True
    ws = live.evaluate("[...document.querySelectorAll('#t-host .pl-bin')].map(r => Number(r.getAttribute('width')))")
    assert max(ws) - min(ws) < 0.5, ws                       # equal factors are equal widths
    words = live.evaluate("document.querySelector('#t-host .pl-bing').getAttribute('aria-label')")
    assert words.startswith("#1 \u00b7 2.24 to 2.37 mm \u00b7 2 elements"), words
    # nothing is read again for it: one answer holds every number
    assert live.evaluate("window.__calls.filter(c => c[0] === 'spreads').length") == 1

    # a measure the 3D view does not hold opens the build and lights nothing
    _pick(live, "measure", "size_step")
    live.wait_for("document.querySelectorAll('#t-host .pl-bing').length === 5", what="the growth")
    live.evaluate("window.__calls = []; document.querySelector('#t-host .pl-bing').dispatchEvent(new MouseEvent('click', {bubbles: true}))")
    assert [c[0] for c in live.evaluate("window.__calls")] == ["setContext", "openWindow"]

    # Add plot: the next number not up yet, and both are kept after a reload
    click_el(live, "document.querySelector('#t-host .wsp-add')")
    live.wait_for("document.querySelectorAll('#t-host .wsp-plot').length === 2"
                  " && document.querySelectorAll('#t-host .wsp-plot')[1].querySelector('.pl-bing')", what="a second spread")
    assert [p["picks"] for p in plots(live)] == [[["measure", "size_step"]], [["measure", "scaled_jacobian"]]]
    setup(live, clear=False, builds=ONE, spreads={1: BRACKET})
    live.wait_for("document.querySelectorAll('#t-host .wsp-measure').length === 2", what="both after the reload")
    assert [p["picks"] for p in plots(live)] == [[["measure", "size_step"]], [["measure", "scaled_jacobian"]]]
    assert_clean(live, "one finished mesh")


def test_an_older_mesh_says_what_it_lacks_and_a_failed_build_is_not_a_mesh(live):
    note = "Made before largest angle and growth between neighbours were counted: mesh again to see them."
    old = {**BRACKET, "note": note, "measures": BRACKET["measures"][:2]}
    failed = {"number": 2, "status": "not_delivered", "engine": "gmsh", "facts": {}, "checks": []}
    setup(live, builds=[*ONE, failed], spreads={1: old}, fresh=True)
    live.wait_for("document.querySelector('#t-host .pl-bing')", what="the older mesh's spread")
    assert live.evaluate("document.querySelector('#t-host .wsp-more').textContent") == \
        f"Fewest elements through a wall: about 2.4. {note}"
    assert _options(live) == ["Element shape", "Element size (mm)"]
    assert "Build #1" in live.evaluate("document.querySelector('#t-host .wsp-head').textContent")
    # a number it never had, asked for by name
    live.evaluate("window.__win.show({plot: {kind: 'histogram', measure: 'size_step', builds: [1]}})")
    live.wait_for("document.querySelector('#t-host .wsp-msg')", what="the line")
    assert plots(live)[0]["msg"] == f"Growth between neighbours was not measured on #1. {note}"
    assert_clean(live, "an older mesh")


def test_one_build_picked_of_many_shows_its_own_spread(live):
    setup(live, builds=FACT_BUILDS)
    live.evaluate("window.__win.show({builds: [7]})")
    live.wait_for("document.querySelectorAll('#t-host .pl-bing').length === 3", what="its spread")
    assert "Build #7" in live.evaluate("document.querySelector('#t-host .wsp-head').textContent")
    assert plots(live)[0]["note"] == "Build #7 \u00b7 30,100 elements \u00b7 none past limit 0.10"
    live.evaluate("window.__win.show({builds: [5, 7]})")
    live.wait_for("document.querySelectorAll('#t-host .pl-bing').length === 6", what="the two over each other")
    assert "2 builds ticked" in live.evaluate("document.querySelector('#t-host .wsp-head').textContent")
    assert len(plots(live)) == 1
    assert_clean(live, "one build picked")


def test_a_bar_lights_its_faces_on_the_viewer_and_the_cross_puts_the_mesh_back(live):
    got = live.evaluate("""(async () => {
      const host = __PRELUDE__;
      const { createLighter } = await import('/static/js/workspace/plot/light.js');
      const key = document.createElement('div'); host.appendChild(key);
      const sel = [], cols = [], vals = { scaled_jacobian: [0.08, 0.1, 0.14, 0.2, NaN, 0.9], size: [0.001, 0.0021, 0.004] };
      const api = { build: 3, keyHost: key, surf: { quality_fields: { patches: {}, metrics: { size: { unit: 'm' } } } },
                    values: (k) => vals[k] ? Float32Array.from(vals[k]) : null, selectFaces: (i, rgb) => { sel.push(i); if (i) cols.push(rgb); } };
      let wait = null; const open = [];
      const light = createLighter({ openViewers: () => open, onViewer: (fn) => { wait = fn; return () => { wait = null; }; } });
      const bar = { measure: 'scaled_jacobian', label: 'Element shape', unit: '', noun: 'element', from: 0.1, to: 0.2 };
      const chip = () => host.querySelector('.pl-lit span').textContent;
      light(3, bar);                                   // the viewer is not open yet: it waits for build 3's
      wait({ ...api, build: 2 }); const early = sel.length;
      wait(api); const first = chip(); open.push(api);
      light(3, { ...bar, first: true }); const below = chip();
      light(3, { ...bar, measure: 'size', label: 'Element size', unit: 'mm', from: 2, to: 3 }); const size = chip();
      light(3, { ...bar, from: 0.5, to: 0.6 }); const none = chip();
      light(3, { ...bar, measure: 'warp', label: 'Warp' }); const held = chip();
      const inside = [[40, 28], [40, 40], [40, 0]].map(([count, seen]) => {
        light(3, seen ? { ...bar, count, seen } : { ...bar, from: 0.5, to: 0.6, count, seen }); return chip(); });
      sel.splice(-3); cols.splice(-2);
      light(3, { ...bar, past: true }); host.querySelector('.pl-lit button').click();
      return { inside, cols, early, first, below, size, none, held, sel: sel.map((x) => x && [...x]), chips: host.querySelectorAll('.pl-lit').length };
    })()""".replace("__PRELUDE__", PRELUDE))
    assert got["early"] == 0
    # the elements inside the part are said: they cannot be shown
    assert got["inside"] == ["Element shape 0.10 to 0.20: 40 elements \u00b7 12 are inside the part, not on the surface",
                             "Element shape 0.10 to 0.20: 40 elements",
                             "Element shape 0.50 to 0.60: 40 elements \u00b7 all are inside the part, none on the surface"], got
    assert got["first"] == "Element shape 0.10 to 0.20: 2 faces on the surface", got
    assert got["sel"] == [[1, 2], [0, 1, 2], [1], None, None, [1, 2], None], got
    assert got["size"] == "Element size 2 to 3 mm: 1 face on the surface", got
    assert got["none"].endswith("none on the surface, so none can be shown") and "does not hold" in got["held"], got
    assert got["chips"] == 0
    # in the bar's own colour: green, and red only for a bar past the limit
    assert len(got["cols"]) == 4 and got["cols"][0] == got["cols"][2] != got["cols"][3], got["cols"]
    assert got["cols"][0][1] > got["cols"][0][0] and got["cols"][3][0] > got["cols"][3][1], got["cols"]
