# Responsibility: Verify the Plot window in a real browser: a plot Opus sends draws its points; hovering a point says
#   its build and numbers; a click shows that build (Viewer + "About #N"); Add plot keeps both plots after a reload;
#   expand, duplicate and close work; the empty, error and histogram states say plain words; the plot card opens the
#   window.
# Boundaries: the package's own modules (ui/js/workspace/plot/) in the console page, with the workspace api and the
#   frame stood in for by recorders; the data is the chart test's fixed set.
from __future__ import annotations

import json

import pytest
from conftest import assert_clean
from test_ws_plot_chart import FIELDS, HISTS, PRELUDE, SERIES, SPEC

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
    const D = __D__;
    const api = {
      fields: async (sid) => ({ fields: D.fields }),
      listBuilds: async (sid) => ({ builds: D.builds }),
      series: async (sid, spec) => { window.__calls.push(['series', spec]); return window.__fail ? null : D.series; },
      histogram: async (sid, n, m) => { window.__calls.push(['histogram', n, m]);
        return (D.hists.find(h => h.build === n) || {}).hist || null; },
    };
    const win = createPlotWindow({ api,
      openWindow: (id, args) => window.__calls.push(['openWindow', id, args]),
      setContext: (c) => window.__calls.push(['setContext', c]),
      currentPart: () => ({ sid: D.sid, build: null }) });
    window.__win = win;
    win.mount(host, { sid: D.sid });
    return true;
  })()
"""


def setup(live, *, clear=True):
    if clear:
        live.evaluate(f"localStorage.removeItem('hexera.plots.{SID}')")
    data = {"fields": FIELDS, "builds": BUILDS, "series": SERIES, "hists": HISTS, "sid": SID}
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

    # a histogram of two builds: the viewer's bands, and the builds named in words
    hist = {"kind": "histogram", "x": None, "y": None, "colour_by": None, "lines_by": None, "builds": [5, 7],
            "checks": True}
    live.evaluate(f"window.__win.show({{plot: {json.dumps(hist)}}})")
    live.wait_for("document.querySelectorAll('#t-host .pl-bing').length === 6", what="the histogram")
    first = plots(live)[0]
    assert first["note"] == "Shape \u00b7 #5 and #7", first
    calls = live.evaluate("window.__calls.filter(c => c[0] === 'histogram')")
    assert calls == [["histogram", 5, "scaled_jacobian"], ["histogram", 7, "scaled_jacobian"]], calls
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
