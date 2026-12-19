# Responsibility: Verify the Plot window inside the real workspace frame on ?mock=1: the package loads through
#   plugins.js and registers its window and card; Opus's `view` push opens the window with its plot; the points are the
#   series the api gives, failing builds ringed; a click sets "About #N"; the plot card draws through the registry.
# Boundaries: the shipped page with the shipped mock layer (api/mock_workspace.js) and pushes through the registry's
#   own door (emitPush); nothing is stood in by this test.
from __future__ import annotations

import json

import pytest
from conftest import assert_clean
from test_ws_frame_seam import _mock, _session

pytestmark = pytest.mark.ui

SPEC = {"kind": "scatter", "x": "base_size_mm", "y": "worst_shape", "colour_by": "growth", "lines_by": None,
        "builds": [5, 6, 7, 8, 9, 10, 11, 12], "checks": True}
PANE = "document.querySelector('#workbench > .ws-pane[data-w=plot]')"


# Waited for inside the page: wait_for reads its expression with !!(...), so a promise would pass at once.
UNTIL = """(async () => {
  const until = async (ok, what) => { const t0 = Date.now();
    while (!(await ok())) { if (Date.now() - t0 > 25000) throw new Error('waited 25 s for ' + what);
      await new Promise((r) => setTimeout(r, 50)); } };
  __BODY__
})()"""


def _ready(live, base_url):
    _mock(live, base_url)
    # the mock page itself, not the one it replaced (page.open can return before the navigation is through)
    live.wait_for("location.search.includes('mock=1') && document.readyState === 'complete'"
                  " && document.getElementById('stage').children.length > 0", what="the mock page")
    live.evaluate(UNTIL.replace("__BODY__", """
      const m = await import('/static/js/api/mock_workspace.js'); await m.ready;
      await until(() => m.installed(), 'the mock layer');"""), timeout=35)
    _session(live)
    live.evaluate(UNTIL.replace("__BODY__", """
      await until(() => !!globalThis.__hexeraWorkspacePackages, 'the workspace packages to start loading');
      const names = await globalThis.__hexeraWorkspacePackages;
      if (!(names.includes('plot') && names.includes('pipeline'))) throw new Error('loaded only ' + names.join(', '));
      window.__reg = await import('/static/js/workspace/registry.js');
      await until(() => !!(window.__reg.windowSpec('plot') && window.__reg.windowSpec('pipeline')),
                  'the plot and pipeline windows in the registry');"""), timeout=35)


# the plot a push brings comes first; starter plots the wing opened with may stand after it
FIRST = f"{PANE}.querySelector('.wsp-plot')"


def test_the_view_push_opens_the_plot_with_the_apis_points(live, base_url):
    _ready(live, base_url)
    wins = live.evaluate("window.__reg.windows().filter(w => ['plot', 'pipeline'].includes(w.id))"
                         ".map(w => [w.id, w.label, /^<svg/.test(w.icon || '')])")
    assert sorted(wins) == [["pipeline", "Pipeline", True], ["plot", "Plot", True]], wins
    assert "plot" in live.evaluate("window.__reg.cardKinds()")

    live.evaluate(f"window.__reg.emitPush({{status: 'view', show: {{window: 'plot', plot: {json.dumps(SPEC)}}}}})")
    live.wait_for(f"{PANE} && !{PANE}.hidden && {FIRST} && {FIRST}.querySelectorAll('.pl-pt').length > 0", timeout=20,
                  what="the plot in its pane")
    got = live.evaluate(f"""(async () => {{
      const api = await import('/static/js/api/workspace.js');
      const s = await api.series('mock-wing', {json.dumps(SPEC)});
      const pts = [...{FIRST}.querySelectorAll('.pl-pt')];
      return {{want: s.points.map(p => p.build).sort((a, b) => a - b),
              wantFail: s.points.filter(p => p.fails.length).map(p => p.build).sort((a, b) => a - b),
              drawn: pts.map(g => Number(g.dataset.build)).sort((a, b) => a - b),
              ringed: pts.filter(g => g.querySelector('.pl-ring')).map(g => Number(g.dataset.build)).sort((a, b) => a - b),
              limits: [...{FIRST}.querySelectorAll('.pl-limlab')].map(t => t.textContent),
              head: {PANE}.querySelector('.wsp-head').textContent}};
    }})()""")
    assert got["drawn"] == got["want"] and len(got["drawn"]) == 8, got
    assert got["ringed"] == got["wantFail"] and got["ringed"], got
    assert got["limits"], got
    assert got["head"].startswith("Plot"), got

    # a click on a point is "About #N"
    n = got["drawn"][-1]
    x, y = live.evaluate(f"""(() => {{ const r = {FIRST}.querySelector('.pl-pt[data-build="{n}"] .pl-dot')
      .getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")
    live.click(x, y)
    live.wait_for(f"window.__reg.getContext().build === {n}", what="the chip to name the build")
    assert_clean(live, "the Plot window in the frame")


def test_the_plot_card_draws_through_the_registry(live, base_url):
    _ready(live, base_url)
    out = live.evaluate("""(() => {
      const el = document.createElement('div'); document.body.appendChild(el);
      window.__reg.drawCard(el, {kind: 'plot', ref: null, title: '2 plots in the Plot window',
                                 rows: [['Worst shape against base size', '8 builds'], ['Cells against growth', '']]});
      return {title: el.querySelector('.wsp-card-t').textContent, rows: el.querySelectorAll('.wsp-card-row').length,
              cls: el.className};
    })()""")
    assert out["title"] == "2 plots in the Plot window" and out["rows"] == 2 and "ws-card" in out["cls"], out
    live.evaluate("document.querySelector('.wsp-card-row').click()")
    live.wait_for(f"{PANE} && !{PANE}.hidden", what="the Plot window from the card")
    assert_clean(live, "the plot card")


def test_a_wing_nobody_has_plotted_opens_on_its_spread_then_its_starter_plots(live, base_url):
    # the frame reopens the windows left open, so the stored plots go before the page loads
    _ready(live, base_url)
    live.evaluate("localStorage.removeItem('hexera.plots.mock-wing')")
    _ready(live, base_url)
    live.evaluate("window.__reg.openWindow('plot', {})")
    live.wait_for(f"{PANE} && !{PANE}.hidden && {PANE}.querySelectorAll('.wsp-plot').length === 3"
                  f" && [...{PANE}.querySelectorAll('.wsp-plot')].every(p => p.querySelectorAll('.pl-pt').length > 0)",
                  timeout=20, what="the spread and two starter plots")
    assert live.evaluate(f"{FIRST}.querySelectorAll('.pl-bing').length > 5"), "the newest meshes' spread comes first"
    picks = live.evaluate(f"""[...{PANE}.querySelectorAll('.wsp-plot')].slice(1).map(p =>
      ['y', 'x', 'colour_by'].map(k => p.querySelector(`.wsp-sel[data-key=${{k}}]`).value))""")
    assert picks == [["worst_shape", "base_size_mm", "growth"], ["cells", "base_size_mm", "growth"]], picks
    live.evaluate("localStorage.removeItem('hexera.plots.mock-wing')")
    assert_clean(live, "the starter plots in the frame")
