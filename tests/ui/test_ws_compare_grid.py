# Responsibility: The Compare window in a real browser: 2-6 builds in ONE WebGL context, cameras locked together,
#                 one shared key, a click on a cell opens that build alone, and every state (nothing ticked, one, a
#                 build that will not load, more than six).
# Boundaries: the shipped modules under ui/js/workspace/compare; the registry and the API answers are stood in for.
from __future__ import annotations

import re
from pathlib import Path

import pytest
from conftest import assert_clean
from test_ws_measures_kit import js, mesh_payload, open_stage, shot

pytestmark = pytest.mark.ui

REPO = Path(__file__).parents[2]


def _open(live, builds, *, fail=(), width=1440, chat=420, stacks=60, slices=120, colour_by=None, rng=None):
    open_stage(live, width, chat=chat)
    payloads = {n: mesh_payload(stacks=stacks, slices=slices, seed=n) for n in builds if n not in fail}
    return live.evaluate(f"""(async () => {{
      const P = {js({str(k): v for k, v in payloads.items()})}, FAIL = {js(list(fail))};
      const {{ install }} = await import('/static/js/workspace/compare/install.js');
      const {{ loadVtk }} = await import('/static/js/viewer/scene/vtk_load.js');
      const api = {{
        gridSurface: async (sid, n) => {{ if (FAIL.includes(n)) throw new Error('503'); return P[String(n)]; }},
        listBuilds: async () => ({{builds: Object.keys(P).map(Number).concat(FAIL).map((n) => ({{number: n, status_words: 'Passed',
                                    facts: {{cells: 1800000 + n * 410000}}}}))}}),
      }};
      const win = install(window.__reg, api, {{ loadVtk }});
      window.__cw = win;
      const el = document.getElementById('ws07-win');
      win.mount(el, {{sid: 's1'}});
      const t0 = performance.now();
      await win.show({{builds: {js(builds)}{', colour_by: ' + js(colour_by) if colour_by else ''}{', range: ' + js(rng) if rng else ''}}}, {{sid: 's1'}});
      return {{ms: performance.now() - t0}};
    }})()""", timeout=120)


def test_six_builds_render_in_one_webgl_context_under_five_seconds(live):
    got = _open(live, [1, 2, 3, 4, 5, 6])
    state = live.evaluate("""(() => { const s = window.__cw._scene();
      return {canvases: document.querySelectorAll('#ws07-win canvas').length, renderers: s.renderers(),
              same: s.sameCamera(), cells: document.querySelectorAll('.ws-cmp-cell').length,
              keys: document.querySelectorAll('.ws-cmp-key .ws-mkey').length,
              cellKeys: document.querySelectorAll('.ws-cmp-ck .ws-mkey').length,
              title: document.querySelector('.ws-cmp-t').textContent,
              lock: document.querySelector('[data-t=lock]').getAttribute('aria-pressed'),
              shared: document.querySelector('[data-t=shared]').getAttribute('aria-pressed'),
              facts: [...document.querySelectorAll('.ws-cmp-facts')].map((f) => f.textContent)}; })()""")
    print(f"six builds of {60 * 120} faces each: {got['ms']:.0f} ms")
    assert state["canvases"] == 1 and state["renderers"] == 6 and state["cells"] == 6, state
    # every cell has the same light rig (the window's own renderer once kept an extra headlight: cell 1 was brighter)
    lights = live.evaluate("window.__cw._scene().lights()")
    assert all(ls == lights[0] for ls in lights) and "HeadLight" not in lights[0], lights
    assert state["same"] is True and state["lock"] == "true" and state["shared"] == "true", state
    assert state["keys"] == 1 and state["cellKeys"] == 0, state
    assert state["title"] == "Compare · 6 builds"
    assert state["facts"][0].startswith("2.2 M cells · lowest "), state
    assert got["ms"] < 5000, f"six builds took {got['ms']:.0f} ms"
    # the key's limit words sit inside the key and clear of its end values
    fit = live.evaluate("""(() => { const k = document.querySelector('.ws-cmp-key .ws-mkey');
      const box = (el) => { if (!el.textContent) return null; const r = document.createRange(); r.selectNodeContents(el); return r.getBoundingClientRect(); };
      const kr = k.getBoundingClientRect(), lim = box(k.querySelector('.t-lim')), lo = box(k.querySelector('.t-lo')), hi = box(k.querySelector('.t-hi'));
      return {inside: lim.left >= kr.left && lim.right <= kr.right, clearLo: !lo || lim.left >= lo.right, clearHi: !hi || lim.right <= hi.left}; })()""")
    assert fit == {"inside": True, "clearLo": True, "clearHi": True}, fit
    shot(live, "compare_six_1440")
    assert_clean(live, "the compare grid")


def test_cameras_move_together_and_apart_when_unlocked(live):
    _open(live, [1, 2, 3])

    def drag(cell):
        r = live.evaluate(f"""(() => {{ const r = document.querySelectorAll('.ws-cmp-cell')[{cell}].getBoundingClientRect();
          return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")
        x, y = r
        live._send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
        live._send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
        for k in range(1, 9):
            live._send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x + 12 * k, "y": y + 3 * k, "button": "left", "buttons": 1})
        live._send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x + 96, "y": y + 24, "button": "left", "clickCount": 1})
        live.settle(0.2)

    cams = "[0, 1, 2].map((i) => window.__cw._scene().camera(i).position.map((v) => +v.toFixed(5)))"
    before = live.evaluate(cams)
    drag(1)
    after = live.evaluate(cams)
    assert after[0] != before[0], "dragging a cell did not turn the camera"
    assert after[0] == after[1] == after[2], after
    # a drag is not a click: no build was opened
    assert live.evaluate("window.__reg.R.opened.length") == 0
    live.evaluate("document.querySelector('[data-t=lock]').click(); true")
    assert live.evaluate("window.__cw._scene().sameCamera()") is False
    drag(2)
    apart = live.evaluate(cams)
    assert apart[2] != apart[0] and apart[0] == apart[1], apart
    # locking again brings every cell onto one camera
    live.evaluate("document.querySelector('[data-t=lock]').click(); true")
    assert live.evaluate("window.__cw._scene().sameCamera()") is True


def test_shared_range_gives_one_key_and_off_gives_one_per_cell(live):
    _open(live, [1, 2, 3, 4], colour_by="first_layer_mm")
    on = live.evaluate("""[document.querySelectorAll('.ws-cmp-key .ws-mkey').length,
      document.querySelectorAll('.ws-cmp-ck .ws-mkey').length, document.querySelector('.ws-menu--colour .ws-menu-l').textContent]""")
    assert on == [1, 0, "Colour by First layer"], on
    live.evaluate("document.querySelector('[data-t=shared]').click(); true")
    off = live.evaluate("""[document.querySelectorAll('.ws-cmp-key .ws-mkey').length,
      document.querySelectorAll('.ws-cmp-ck .ws-mkey').length,
      [...document.querySelectorAll('.ws-cmp-ck .t-hi')].map((t) => t.textContent)]""")
    assert off[0] == 0 and off[1] == 4, off
    assert len(set(off[2])) > 1, "each cell should show its own range"
    # the shared key's ends drag the range of every cell at once
    live.evaluate("document.querySelector('[data-t=shared]').click(); true")
    live.evaluate("""(() => { const e = document.querySelector('.ws-cmp-key .e-hi'); e.focus();
      for (let i = 0; i < 10; i++) e.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowDown', bubbles: true})); return true; })()""")
    hi = live.evaluate("document.querySelector('.ws-cmp-key .t-hi').textContent")
    assert float(hi) < 0.055, hi
    assert_clean(live, "shared range")


def test_a_range_opus_set_lands_on_the_shared_key(live):
    _open(live, [1, 2], colour_by="first_layer_mm", rng=[0.01, 0.04])
    got = live.evaluate("[document.querySelector('.ws-cmp-key .t-lo').textContent, document.querySelector('.ws-cmp-key .t-hi').textContent]")
    assert got == ["0.01", "0.04"], got


def test_click_a_cell_opens_that_build_alone(live):
    _open(live, [3, 5, 7])
    r = live.evaluate("""(() => { const r = document.querySelectorAll('.ws-cmp-cell')[1].getBoundingClientRect();
      return [r.left + r.width / 2, r.top + r.height / 2]; })()""")
    live.click(*r)
    live.settle(0.2)
    assert live.evaluate("window.__reg.R.opened") == [["viewer", {"builds": [5]}]]


def test_empty_one_failed_and_more_than_six(live):
    open_stage(live, 1440)
    live.evaluate("""(async () => {
      const { install } = await import('/static/js/workspace/compare/install.js');
      window.__cw = install(window.__reg, {gridSurface: async () => null, listBuilds: async () => ({builds: []})}, {});
      window.__cw.mount(document.getElementById('ws07-win'), {sid: 's1'});
      return true; })()""")
    none = live.evaluate("(async () => { await window.__cw.show({builds: []}, {sid: 's1'}); return document.querySelector('.ws-cmp-empty').textContent; })()")
    assert none == "Tick 2 to 6 builds in Builds to see them side by side."
    one = live.evaluate("(async () => { await window.__cw.show({builds: [4]}, {sid: 's1'}); return document.querySelector('.ws-cmp-empty').textContent; })()")
    assert one == "Tick one more build in Builds to compare #4 with it."
    assert live.evaluate("[...document.querySelectorAll('.ws-cmp-tg')].every((b) => b.hidden)") is True
    shot(live, "compare_empty_1440")
    # one build that will not load: the others still show, the failed one says so and offers to try again
    _open(live, [2, 3, 4], fail=(3,))
    bad = live.evaluate("""(() => { const c = document.querySelector('.ws-cmp-cell[data-n="3"]');
      return {cls: c.className, text: c.querySelector('.ws-cmp-facts').textContent, again: !!c.querySelector('.ws-cmp-again'),
              renderers: window.__cw._scene().renderers()}; })()""")
    assert "is-error" in bad["cls"] and bad["text"] == "Could not be loaded." and bad["again"], bad
    assert bad["renderers"] == 2, bad
    shot(live, "compare_one_failed_1440")
    # eight ticked: the first six, and a plain note
    _open(live, [1, 2, 3, 4, 5, 6, 7, 8], stacks=12, slices=24)
    many = live.evaluate("[document.querySelectorAll('.ws-cmp-cell').length, document.querySelector('.ws-cmp-note').textContent]")
    assert many == [6, "the first 6 of 8 ticked"], many


def test_shape_ramp_mirrors_the_viewer():
    viewer = (REPO / "ui/js/viewer/viewer.js").read_text()
    mine = (REPO / "ui/js/workspace/compare/shape_ramp.js").read_text()
    stops = lambda s: re.sub(r"\s", "", re.search(r"STOPS\s*=\s*(\[\[.*?\]\]\]);", s).group(1))   # noqa: E731
    assert stops(viewer) == stops(mine)
    past_v = re.search(r"const PAST=\[(.*?)\];", viewer).group(1).replace(" ", "")
    past_m = re.search(r"SHAPE_PAST\s*=\s*\[(.*?)\];", mine).group(1).replace(" ", "")
    assert past_v == past_m
    # and the rule: 1.3 x the limit unless the mesh goes further, the bar from the floor
    assert "Math.max(lim*1.3,md.max||0)" in viewer.replace(" ", "")


@pytest.mark.parametrize("width", [1280, 1440, 1920, 2560])
def test_compare_screens_at_each_width(live, width):
    _open(live, [1, 2, 3, 4, 5, 6], width=width, stacks=40, slices=80)
    live.settle(0.4)
    shot(live, f"compare_six_{width}")
    over = live.evaluate("""(() => { const w = document.getElementById('ws07-win').getBoundingClientRect();
      const bad = [...document.querySelectorAll('.ws-cmp-h > *:not([hidden]), .ws-cmp-cell, .ws-cmp-key .ws-mkey, .ws-cmp-facts')].filter((e) => {
        const r = e.getBoundingClientRect(); if (!r.width) return false;
        return r.left < w.left - 1 || r.right > w.right + 1 || r.top < w.top - 1 || r.bottom > w.bottom + 1; });
      const h = document.querySelector('.ws-cmp-h').getBoundingClientRect(), c = document.querySelector('.ws-cmp-cell').getBoundingClientRect();
      return {bad: bad.map((e) => e.className), overlap: c.top < h.bottom - 1}; })()""")
    assert over == {"bad": [], "overlap": False}, f"at {width}px: {over}"
    # chat folded: the work area takes the whole width and the grid follows
    live.evaluate("document.getElementById('ws07').style.setProperty('--chatw', '0px'); true")
    live.settle(0.4)
    shot(live, f"compare_six_{width}_chat_folded")


def test_the_shape_keys_ends_are_the_fields_own_range_never_a_padded_scale(live):
    # Areen, dev, 18 Dec: an angle key read -14.7 deg at its top (1.3 x the limit, from a perfect element)
    _open(live, [1, 2], colour_by="scaled_jacobian")
    got = live.evaluate("""(() => { const k = document.querySelector('.ws-cmp-key');
      return [k.querySelector('.t-lo').textContent, k.querySelector('.t-hi').textContent, k.querySelector('.t-lim').textContent]; })()""")
    # scaled Jacobian runs 0 to 1 (1 ideal), as the panel's spread draws it; the limit inside
    assert got[0] == "1" and got[1] == "0" and got[2] == "limit 0.10", got
    # the rule for every shape measure, on the dev case and the others: ends from the field, widened only to the limit
    out = live.evaluate("""(async () => {
      const { flipFor, keyWindow } = await import('/static/js/workspace/compare/shape_ramp.js');
      const ang = {low: true, best: 70.53, limit: 5, unit: '°'}, fa = flipFor(ang);
      const asp = {low: false, limit: 10, floor: 1}, fs = flipFor(asp);
      const sj = {low: true, best: 1, limit: 0.1}, fj = flipFor(sj);
      const nat = (m, f, w) => w.slice(0, 2).map((x) => m.low ? m.best - x : x).map((x) => Math.round(x * 1000) / 1000);
      return {
        angle: nat(ang, fa, keyWindow(ang, fa, [12.4, 70.1])),          // worst 12.4, best 70.1, limit 5: 70.1 .. 5
        angleOver: nat(ang, fa, keyWindow(ang, fa, [3.2, 69.0])),       // past the limit: 69 .. 3.2
        aspect: nat(asp, fs, keyWindow(asp, fs, [1.1, 6.06])),          // 1.1 .. 10 (the limit past the worst)
        aspectOver: nat(asp, fs, keyWindow(asp, fs, [1.1, 14.2])),      // 1.1 .. 14.2
        sj: nat(sj, fj, keyWindow(sj, fj, [0.131, 0.98])),              // 1 .. 0
      };
    })()""")
    assert out == {"angle": [70.1, 5], "angleOver": [69.0, 3.2], "aspect": [1.1, 10], "aspectOver": [1.1, 14.2],
                   "sj": [1, 0]}, out
    assert_clean(live, "the shape key's ends")
