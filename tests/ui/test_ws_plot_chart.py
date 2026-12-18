# Responsibility: Verify the Plot window's SVG in a real browser: for a fixed set of builds every point lands on the
#   pixel the axes put it at (computed here from the frame, independently of the drawing code), the limit line sits at
#   the limit, failing builds are ringed and no other is, the spread bar spans the measured min-max, and the histogram
#   and bar kinds draw one mark per bin and per build.
# Boundaries: the package's own module (ui/js/workspace/plot/chart.js) in the console page; no network, no registry.
from __future__ import annotations

import json

import pytest
from conftest import assert_clean

pytestmark = pytest.mark.ui

FIELDS = [
    {"key": "base_size_mm", "label": "Base size", "unit": "mm", "kind": "setting"},
    {"key": "growth", "label": "Growth", "unit": "", "kind": "setting"},
    {"key": "worst_shape", "label": "Worst shape", "unit": "", "kind": "measure", "better": "high"},
    {"key": "cells", "label": "Cells", "unit": "", "kind": "measure", "better": "low"},
]
SPEC = {"kind": "scatter", "x": "base_size_mm", "y": "worst_shape", "colour_by": "growth", "lines_by": None,
        "builds": [], "checks": True}
SERIES = {
    "points": [
        {"build": 5, "x": 2.0, "y": 0.15, "c": 1.1, "line": None, "fails": []},
        {"build": 6, "x": 3.0, "y": 0.08, "c": 1.3, "line": None, "fails": ["Worst shape"]},
        {"build": 7, "x": 4.0, "y": 0.21, "c": 1.2, "line": None, "fails": []},
        {"build": 8, "x": 4.0, "y": 0.22, "c": 1.2, "line": None, "fails": []},
        {"build": 9, "x": 6.0, "y": 0.19, "c": 1.15, "line": None, "fails": []},
        {"build": 10, "x": 8.0, "y": 0.25, "c": 1.25, "line": None, "fails": []},
    ],
    "limits": [{"field": "worst_shape", "op": ">=", "value": 0.1, "label": "limit 0.10"}],
    "spread": [{"x": 4.0, "y_min": 0.21, "y_max": 0.22, "n": 2}],
}
HISTS = [
    {"build": 5, "hist": {"measure": "scaled_jacobian", "limit": 0.1, "n": 42031, "bins": [
        {"from": 0.0, "to": 0.1, "count": 3, "band": "past"},
        {"from": 0.1, "to": 0.2, "count": 1820, "band": "near"},
        {"from": 0.2, "to": 0.3, "count": 40208, "band": "ok"}]}},
    {"build": 7, "hist": {"measure": "scaled_jacobian", "limit": 0.1, "n": 30100, "bins": [
        {"from": 0.0, "to": 0.1, "count": 0, "band": "past"},
        {"from": 0.1, "to": 0.2, "count": 900, "band": "near"},
        {"from": 0.2, "to": 0.3, "count": 29200, "band": "ok"}]}},
]


def spreads_of(h):
    """A build's histogram as GET .../spreads answers it: one measure, with the words and how many are past."""
    bins = [{**b, "past": b["count"] if b["band"] == "past" else 0, "band": "past" if b["band"] == "past" and b["count"] else "ok"}
            for b in h["hist"]["bins"]]
    m = {**h["hist"], "label": "Element shape", "unit": "", "noun": "element", "where": "whole", "scale": "linear",
         "past": sum(b["past"] for b in bins), "held_low": False, "held_high": False, "drawn": True, "bins": bins}
    return {"build": h["build"], "default": "scaled_jacobian", "note": "", "measures": [m]}


W, H = 800, 300
# the frame, as chart.js documents it: margins 60 / 24 / 24 / 46 px, points 12 px inside; the colour key adds 12 on top
L, R, T, B, PAD = 60, 24, 24, 46, 12

PRELUDE = """
  (() => {
    if (!document.querySelector('link[href="/static/css/ws_plot.css"]')) {
      const l = document.createElement('link'); l.rel = 'stylesheet'; l.href = '/static/css/ws_plot.css';
      document.head.appendChild(l);
    }
    let host = document.getElementById('t-host');
    if (!host) {
      host = document.createElement('div'); host.id = 't-host';
      host.style.cssText = 'position:fixed;left:0;top:0;width:__W__px;z-index:99999;background:var(--canvas)';
      document.body.appendChild(host);
    }
    host.replaceChildren();
    return host;
  })()
""".replace("__W__", str(W))


def draw(live, kind, spec, **extra):
    data = {"kind": kind, "spec": spec, "fields": FIELDS, "width": W, "height": H, **extra}
    return live.evaluate("""(async () => {
      const host = __PRELUDE__;
      const { drawChart } = await import('/static/js/workspace/plot/chart.js');
      const o = __D__;
      const r = drawChart(host, o);
      const fr = host.querySelector('.pl-frame').dataset;
      return {points: r.points, frame: Object.fromEntries(Object.entries(fr).map(([k, v]) => [k, Number(v)])),
              dots: [...host.querySelectorAll('.pl-pt')].map(g => {
                const c = g.querySelector('.pl-dot');
                return {build: Number(g.dataset.build), fail: g.classList.contains('is-fail'),
                        ring: !!g.querySelector('.pl-ring'),
                        cx: c ? Number(c.getAttribute('cx')) : null, cy: c ? Number(c.getAttribute('cy')) : null,
                        label: g.getAttribute('aria-label')}; }),
              limits: [...host.querySelectorAll('.pl-limit line')].map(l => ({
                x1: Number(l.getAttribute('x1')), x2: Number(l.getAttribute('x2')),
                y1: Number(l.getAttribute('y1')), y2: Number(l.getAttribute('y2'))})),
              limitWords: [...host.querySelectorAll('.pl-limlab')].map(t => t.textContent),
              spread: [...host.querySelectorAll('.pl-spread line')].map(l => [Number(l.getAttribute('x1')),
                Number(l.getAttribute('y1')), Number(l.getAttribute('x2')), Number(l.getAttribute('y2'))]),
              bins: [...host.querySelectorAll('.pl-bing')].map(g => ({build: Number(g.dataset.build),
                band: [...g.classList].find(c => c.startsWith('band-')), count: Number(g.dataset.count),
                x: Number(g.querySelector('.pl-bin').getAttribute('x')),
                h: Number(g.querySelector('.pl-bin').getAttribute('height')),
                op: g.querySelector('.pl-bin').style.fillOpacity})),
              bars: [...host.querySelectorAll('.pl-barg')].map(g => Number(g.dataset.build)),
              ticks: [...host.querySelectorAll('.pl-tick')].map(t => t.textContent),
              titles: [...host.querySelectorAll('.pl-title')].map(t => t.textContent)};
    })()""".replace("__PRELUDE__", PRELUDE).replace("__D__", json.dumps(data)))


def test_points_land_on_the_axes_pixels_with_the_limit_and_the_rings(live):
    out = draw(live, "scatter", SPEC, series=SERIES)
    fr = out["frame"]
    # the axes this set must get: x 2..8 mm (every point is on a whole step), y widened to 0.05..0.25 by 0.05 steps
    assert (fr["x0"], fr["x1"]) == (2, 8), fr
    assert fr["y0"] == pytest.approx(0.05) and fr["y1"] == pytest.approx(0.25), fr
    top = T + 12          # the colour key (colour by growth) sits above the plot
    left, right = L + PAD, W - R - PAD
    bottom, upper = H - B - PAD, top + PAD
    assert fr["px0"] == pytest.approx(left) and fr["px1"] == pytest.approx(right), fr
    assert fr["py0"] == pytest.approx(bottom) and fr["py1"] == pytest.approx(upper), fr

    def px(x):
        return left + (x - 2) / (8 - 2) * (right - left)

    def py(y):
        return bottom - (y - 0.05) / (0.25 - 0.05) * (bottom - upper)

    dots = {d["build"]: d for d in out["dots"]}
    assert sorted(dots) == [5, 6, 7, 8, 9, 10], dots
    for p in SERIES["points"]:
        d = dots[p["build"]]
        assert d["cx"] == pytest.approx(px(p["x"]), abs=0.06), (p, d)
        assert d["cy"] == pytest.approx(py(p["y"]), abs=0.06), (p, d)

    # the limit: one dashed line across the plot at y = 0.10, said as the series says it
    assert len(out["limits"]) == 1, out["limits"]
    lim = out["limits"][0]
    assert lim["y1"] == lim["y2"] == pytest.approx(py(0.1), abs=0.06), lim
    assert lim["x1"] == L and lim["x2"] == W - R, lim
    assert out["limitWords"] == ["limit 0.10"], out

    # the failing build, and only it, is ringed
    assert [d["build"] for d in out["dots"] if d["ring"]] == [6], out["dots"]
    assert dots[6]["fail"] and not any(dots[b]["fail"] for b in (5, 7, 8, 9, 10))

    # the spread at 4 mm spans the two builds' measured worst shapes, nothing more
    stem = out["spread"][0]
    assert stem[0] == pytest.approx(px(4.0), abs=0.06) and stem[2] == stem[0], stem
    assert sorted([stem[1], stem[3]]) == pytest.approx(sorted([py(0.21), py(0.22)]), abs=0.06), stem

    # a mark says its build and numbers in words
    assert dots[7]["label"] == "#7 \u00b7 base size 4 mm \u00b7 worst shape 0.21 \u00b7 growth 1.2", dots[7]
    assert "WORST SHAPE" in [t.upper() for t in out["titles"]] or "Worst shape" in out["titles"], out["titles"]
    assert_clean(live, "the scatter plot")


def test_checks_off_draws_no_limit_and_no_ring(live):
    out = draw(live, "scatter", {**SPEC, "checks": False, "colour_by": None}, series=SERIES)
    assert out["limits"] == [] and not any(d["ring"] for d in out["dots"]), out
    # without the limit, y is fitted to the points alone: 0.05 .. 0.25 still (0.08 is the lowest)
    assert out["frame"]["y0"] == pytest.approx(0.05)
    assert_clean(live, "a plot with checks off")


def test_a_line_joins_points_and_repeated_settings_meet_at_their_mean(live):
    out = draw(live, "line", {**SPEC, "kind": "line", "colour_by": None}, series=SERIES)
    pts = live.evaluate("document.querySelector('#t-host .pl-line').getAttribute('points')").split()
    xy = [tuple(map(float, p.split(","))) for p in pts]
    assert len(xy) == 5, xy               # 2, 3, 4 (twice: one vertex), 6, 8 mm
    fr = out["frame"]
    mid = (fr["py0"] - (0.215 - 0.05) / 0.2 * (fr["py0"] - fr["py1"]))
    assert xy[2][1] == pytest.approx(mid, abs=0.06), xy
    assert_clean(live, "the line plot")


def test_the_histogram_overlays_builds_bar_on_bar(live):
    out = draw(live, "histogram", {"kind": "histogram", "x": None, "y": None, "colour_by": None, "lines_by": None,
                                    "builds": [5, 7], "checks": True}, hists=HISTS)
    bins = out["bins"]
    assert [b["build"] for b in bins] == [5, 5, 5, 7, 7, 7], bins
    # red is only for what is past the limit
    assert [b["band"] for b in bins] == ["band-past", "band-ok", "band-ok", "band-ok", "band-ok", "band-ok"], bins
    # build 5 first and strongest, build 7 beside it and lighter
    assert bins[0]["op"] == "0.9" and bins[3]["op"] == "0.55", bins
    assert bins[3]["x"] > bins[0]["x"], bins
    # three cells past the limit still show; an empty bin is flat
    assert bins[0]["h"] >= 2 and bins[3]["h"] == 0, bins
    # the limit is a vertical line at 0.1 on a 0..0.3 axis
    fr = out["frame"]
    x = fr["px0"] + (0.1 - fr["x0"]) / (fr["x1"] - fr["x0"]) * (fr["px1"] - fr["px0"])
    lim = out["limits"][0]
    assert lim["x1"] == lim["x2"] == pytest.approx(x, abs=0.06), (lim, fr)
    assert "Element shape" in out["titles"], out["titles"]
    assert_clean(live, "the histogram")


def test_bars_one_per_build_in_x_order_and_failing_bars_ringed(live):
    out = draw(live, "bar", {**SPEC, "kind": "bar", "colour_by": None}, series=SERIES)
    assert out["bars"] == [5, 6, 7, 8, 9, 10], out["bars"]
    assert [d["build"] for d in out["dots"] if d["ring"]] == [6], out["dots"]
    # bars stand on zero
    assert out["frame"]["y0"] == 0, out["frame"]
    assert_clean(live, "the bar plot")


def _hist(build, edges, counts, past=None, **over):
    past = past or [0] * len(counts)
    return {"build": build, "hist": {
        "measure": "size", "label": "Element size", "unit": "mm", "noun": "element", "where": "whole", "limit": None,
        "n": sum(counts), "past": sum(past), "scale": "log", "held_low": False, "held_high": False, "drawn": True,
        "bins": [{"from": edges[i], "to": edges[i + 1], "count": c, "past": past[i], "band": "past" if past[i] else "ok"}
                 for i, c in enumerate(counts)], **over}}


def test_builds_whose_bars_are_finer_meet_on_the_edges_they_share(live):
    # #2's bars are twice as fine as #1's: added in pairs they are #1's, and no element is lost
    fine = [round(10 ** (i / 20), 6) for i in range(0, 13)]
    coarse = [round(10 ** (i / 10), 6) for i in range(0, 5)]
    out = draw(live, "histogram", {"kind": "histogram", "checks": True},
               hists=[_hist(1, coarse, [5, 10, 20, 5]), _hist(2, fine, [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12])])
    by = {n: [(b["count"]) for b in out["bins"] if b["build"] == n] for n in (1, 2)}
    assert by[1] == [5, 10, 20, 5, 0, 0] and by[2] == [3, 7, 11, 15, 19, 23], by
    assert "Element size \u00b7 mm" in out["titles"] and "elements \u00b7 root scale" in out["titles"], out["titles"]
    assert_clean(live, "bars of two fineness")


def test_a_bar_partly_past_is_red_only_by_that_many_and_a_held_end_says_so(live):
    h = _hist(1, [1.0, 1.5, 2.0, 2.5, 3.0], [100, 400, 25, 16], past=[0, 0, 9, 16], measure="skewness", label="Skewness",
              unit="", noun="face", scale="linear", limit=2.25, held_high=True)
    out = draw(live, "histogram", {"kind": "histogram", "checks": True}, hists=[h])
    assert [b["band"] for b in out["bins"]] == ["band-ok", "band-ok", "band-ok", "band-past"], out["bins"]
    red = live.evaluate("""[...document.querySelectorAll('#t-host .pl-binpast')].map(r => Number(r.getAttribute('height')))""")
    # 9 of the 25 on the root scale: three fifths of that bar's height
    assert len(red) == 1 and red[0] == pytest.approx(out["bins"][2]["h"] * 3 / 5, abs=0.3), (red, out["bins"])
    assert out["ticks"].count("3+") == 1 and out["limitWords"] == ["limit 2.25"], out["ticks"]
    last = live.evaluate("[...document.querySelectorAll('#t-host .pl-bing')].pop().getAttribute('aria-label')")
    assert last == "#1 \u00b7 2.5 and over \u00b7 16 faces (3 %)", last

    # a limit at the plot's right edge keeps its word inside it
    edge = _hist(1, [0.0, 20.0, 40.0, 60.0], [10, 20, 5], measure="non_ortho", unit="", scale="linear", limit=70.0)
    draw(live, "histogram", {"kind": "histogram", "checks": True}, hists=[edge])
    assert live.evaluate("""(() => { const t = document.querySelector('#t-host .pl-limlab').getBoundingClientRect(),
      s = document.querySelector('#t-host .pl-svg').getBoundingClientRect(); return t.right <= s.right; })()""")

    # a limit far from every element is not drawn (it would squeeze the bars flat); the window's line still says it
    far = _hist(1, [1.0, 2.0, 3.0], [10, 20], measure="aspect_ratio", label="Aspect ratio", unit="", scale="linear", limit=20.0)
    out = draw(live, "histogram", {"kind": "histogram", "checks": True}, hists=[far])
    # (two bars only: they stand with room around them, never as two blocks across the plot)
    assert out["limits"] == [] and (out["frame"]["x0"], out["frame"]["x1"]) == (0, 5), out["frame"]
    assert_clean(live, "a bar partly past the limit")
