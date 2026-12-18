# Responsibility: The Repair view beside a delivered mesh, in the workspace: no Repair tab when the repair changed
#                 nothing (a plain "Repair: nothing needed" in the result panel instead), and when it did change the
#                 part, a window that looks like the 3D view - its background and glass, every control in a clear row,
#                 nothing on top of another - below the frame's top row, at 1280-2560 with the chat open and folded.
# Boundaries: the shipped viewer, repair and repair view modules in a real browser; only the network is stood in for.
from __future__ import annotations

import base64
import io
import json

import pytest
from conftest import assert_clean
from test_repair_v5 import NETWORK, _repair, _skin
from test_ws_measures_kit import set_width, shot

pytestmark = pytest.mark.ui


BOXES = r"""(() => {
  const box = (el) => { if (!el || el.hidden) return null; const r = el.getBoundingClientRect();
    if (!(r.width > 0 && r.height > 0)) return null;
    return {x: Math.round(r.x), y: Math.round(r.y), right: Math.round(r.right), bottom: Math.round(r.bottom)}; };
  const rr = document.getElementById('repair-__JOB__');
  const q = (s) => rr && rr.querySelector(s);
  const out = {app: document.getElementById('app').className, wb: (document.getElementById('workbench') || {}).className,
    tabs: box(document.querySelector('#rr-tabs-__JOB__')), box: box(rr),
    tabBtns: [...document.querySelectorAll('#rr-tabs-__JOB__ [role=tab]')].map(box), canvas: box(q('.rr-canvas')),
    hint: box(q('.rpv-hint')), legend: box(q('.rpv-legend')), dev: box(q('.rpv-dev')), panel: box(q('.v-bar')),
    sw: [...(rr ? rr.querySelectorAll('.rpv-sw') : [])].map(box), why: [...(rr ? rr.querySelectorAll('.rpv-why') : [])].map(box),
    top: box(document.querySelector('#workbench > .ws-top')), crumbs: box(document.querySelector('#workbench > .ws-top .ws-crumbs-host')),
    bg: rr ? getComputedStyle(q('.rr-canvas') || rr).backgroundImage + ' | ' + getComputedStyle(q('.rr-canvas') || rr).backgroundColor : null};
  return out;
})()"""


def _demo(page, base_url, width, *, folded=False):
    """The mock demo part (the frame drawn, a build in the viewer), at this width."""
    set_width(page, width, 1058 if width == 2000 else 900)
    page.open(f"{base_url}/ui?mock=1", ready="document.readyState === 'complete'")
    page.evaluate("localStorage.clear(); sessionStorage.clear(); true")
    page.open(f"{base_url}/ui?mock=1", ready="document.getElementById('stage').children.length > 0")
    page.wait_for("document.documentElement.dataset.wsDemo === 'ready'", timeout=90, what="the demo part")
    page.wait_for("!!document.querySelector('#workbench > .ws-top .ws-win') && "
                  "!!document.querySelector('#workbench > .viewer:not([hidden]) > .v-bar')", timeout=60, what="the frame")
    if folded:
        page.evaluate("document.getElementById('wb-toggle').click(); true")
        page.wait_for("document.getElementById('app').classList.contains('wb-collapsed')", what="the chat folded")


def _open(page, repair, *, surfaces="both"):
    """The repair of the build on screen, as main.js opens it beside a delivered mesh. Returns the job id."""
    net = NETWORK.replace("__SKIN__", json.dumps(_skin()))
    pick = {"both": "", "kept": "window.__surfaces = (s) => ({original: s, repaired: null});"}[surfaces]
    return page.evaluate("(async () => {" + net + pick + """
      const { openRepairResult } = await import('/static/js/render/repair.js');
      const v = document.querySelector('#workbench > .viewer:not([hidden])');
      const job = v.id.replace(/^viewer-/, '');
      openRepairResult(job, null, {pass: true, repair: __REPAIR__, files: []}, {tabWith: v});
      return job;
    })()""".replace("__REPAIR__", json.dumps(repair)), timeout=90)


def _repair_tab(page, job):
    page.wait_for(f"!!document.querySelector('#rr-tabs-{job} [data-k=repair]')", what="the Mesh / Repair tabs")
    page.evaluate(f"document.querySelector('#rr-tabs-{job} [data-k=repair]').click(); true")
    page.wait_for(f"!!document.querySelector('#repair-{job} .rpv-hint')", timeout=60, what="the repair view")
    page.settle(0.8)


def _fold(page):
    btn = page.evaluate("!!document.getElementById('wb-toggle')")
    if btn:
        page.evaluate("document.getElementById('wb-toggle').click(); true")
    else:
        page.evaluate("document.getElementById('app').classList.add('wb-collapsed'); true")
    page.wait_for("document.getElementById('app').classList.contains('wb-collapsed')", what="the chat folded")
    page.settle(0.6)


def _corner_pixel(page, b):
    """The colour of the scene one step inside the gap's lower-left corner, as the screen shows it."""
    from PIL import Image
    x, y = b["canvas"]["x"] + b["gap"][0] + 4, b["canvas"]["bottom"] - 90
    png = base64.b64decode(page._send("Page.captureScreenshot",
                                      {"format": "png", "clip": {"x": x, "y": y, "width": 2, "height": 2, "scale": 1}},
                                      timeout=60)["data"])
    return Image.open(io.BytesIO(png)).convert("RGB").getpixel((0, 0))


def _overlaps(a, b):
    return bool(a and b) and not (a["right"] <= b["x"] or b["right"] <= a["x"] or a["bottom"] <= b["y"] or b["bottom"] <= a["y"])


def _boxes(page, job):
    b = page.evaluate(BOXES.replace("__JOB__", job))
    # the open gap: the chat's right edge (when shown) to the result panel's left edge
    b["gap"] = page.evaluate("""(() => { const c = document.querySelector('#repair-__JOB__ .rr-canvas').getBoundingClientRect();
      const chat = document.getElementById('stage'), cr = chat && !chat.hidden ? chat.getBoundingClientRect() : null;
      const bar = document.querySelector('#repair-__JOB__ > .v-bar'), br = bar ? bar.getBoundingClientRect() : null;
      const l = cr && cr.width > 0 && cr.left <= c.left + 1 ? Math.round(cr.right - c.left) : 0;
      const r = br && br.width > 0 ? Math.round(c.right - br.left) : 0;
      return [l, r]; })()""".replace("__JOB__", job))
    b["foot"] = page.evaluate(f"""(() => {{ const e = document.querySelector('#repair-{job} .rpv-foot'); if (!e) return null;
      const r = e.getBoundingClientRect(); return {{x: Math.round(r.x), y: Math.round(r.y), right: Math.round(r.right),
      bottom: Math.round(r.bottom)}}; }})()""")
    return b


def test_a_repair_that_changed_nothing_is_one_line_not_a_tab(page, base_url):
    _demo(page, base_url, 1440)
    job = _open(page, _repair(outcome="unchanged", problems=[], meshers_passing=4, meshers_total=4, max_change_mm=0.0))
    page.wait_for(f"!!document.getElementById('rp-repair-{job}')", timeout=30, what="the repair line in the panel")
    got = page.evaluate(f"""({{tabs: !!document.getElementById('rr-tabs-{job}'), box: !!document.getElementById('repair-{job}'),
      line: document.getElementById('rp-repair-{job}').textContent,
      inMesh: !!document.querySelector('#viewer-{job} .rp-mesh #rp-repair-{job}'),
      n: document.querySelectorAll('#rp-repair-{job}').length}})""")
    assert got == {"tabs": False, "box": False, "line": "Repair: nothing needed", "inMesh": True, "n": 1}, got
    # opened again (the run's ending read twice): still one line
    _open(page, _repair(outcome="unchanged", problems=[]))
    page.settle(0.3)
    assert page.evaluate(f"document.querySelectorAll('#rp-repair-{job}').length") == 1
    shot(page, "repair_nothing_needed_1440")
    # a repair that found problems and left them keeps its tab: the pins say where they are
    assert page.evaluate("""(async () => { const { nothingChangedWords } = await import('/static/js/render/repair.js');
      return [nothingChangedWords({outcome: 'unchanged', problems: [{id: 'p1'}]}), nothingChangedWords({choice: 'off'}),
              nothingChangedWords({outcome: 'repaired', problems: []}),
              nothingChangedWords({outcome: 'unchanged', problems: [], waiting_for_review: true})]; })()""") == \
        ["", "Repair: skipped", "", ""]
    assert_clean(page, "a repair that changed nothing")


@pytest.mark.parametrize("width", [1280, 1440, 1920, 2560])
def test_the_repair_window_is_laid_out_like_the_3d_view(page, base_url, width):
    for folded in (False, True):
        _demo(page, base_url, width)
        job = _open(page, _repair())
        _repair_tab(page, job)
        if folded:
            _fold(page)
        b = _boxes(page, job)
        tag = f"{width} {'folded' if folded else 'open'}"
        # the Mesh | Repair tabs are the window's own first row: under the frame's top row (crumbs left, icons right),
        # never in it, their words in the open gap; the window below them
        assert b["top"] and b["tabs"] and b["tabs"]["y"] >= b["top"]["bottom"], (tag, b)
        assert b["box"]["y"] >= b["tabs"]["bottom"], (tag, b)
        l, r = b["canvas"]["x"] + b["gap"][0], b["canvas"]["right"] - b["gap"][1]
        assert len(b["tabBtns"]) == 2 and all(t and t["x"] >= l and t["right"] <= r for t in b["tabBtns"]), (tag, b)
        if not folded:
            assert b["gap"][0] > 0, (tag, b)
        parts = {"switch 1": b["sw"][0], "switch 2": b["sw"][1], "foot": b["foot"], "hint": b["hint"], "legend": b["legend"]}
        for name, x in parts.items():
            # every control in the open gap: never under the chat or the result panel
            assert x and x["x"] >= l and x["right"] <= r and x["y"] >= b["box"]["y"] and x["bottom"] <= b["box"]["bottom"], (tag, name, b)
        # nothing on top of anything else: the switches, the colours and the hint
        for one, two in (("switch 1", "foot"), ("switch 2", "foot"), ("switch 1", "switch 2"), ("legend", "hint")):
            assert not _overlaps(parts[one], parts[two]), (tag, one, two, b)
        assert b["hint"]["y"] >= b["legend"]["bottom"], (tag, b)
        # the 3D view's own backdrop, not a flat black: the theme's viewport colours as the gradient
        px = _corner_pixel(page, b)
        assert max(px) > 20, (tag, px)
        shot(page, f"repair_after_{width}_{'folded' if folded else 'open'}")
    assert_clean(page, "the repair window")


def test_a_pin_click_still_flies_to_the_spot_in_the_middle_of_the_gap(page, base_url):
    _demo(page, base_url, 1440)
    job = _open(page, _repair())
    _repair_tab(page, job)
    page.wait_for(f"window._vdbg && window._vdbg['repair:{job}']", timeout=30, what="the repair scene")
    before = page.evaluate(f"window._vdbg['repair:{job}'].state().focal")
    page.evaluate(f"document.querySelector('#repair-{job} .rr-go').click(); true")
    page.settle(0.5)
    after = page.evaluate(f"""(() => {{ const s = window._vdbg['repair:{job}'].state();
      const pin = document.querySelector('#repair-{job} .rp-pin.sel'), c = document.querySelector('#repair-{job} .rr-canvas');
      const pr = pin && pin.getBoundingClientRect(), cr = c.getBoundingClientRect();
      const chat = document.getElementById('stage').getBoundingClientRect();
      const bar = document.querySelector('#repair-{job} > .v-bar').getBoundingClientRect();
      return {{focal: s.focal, sel: !!pin, x: pr ? pr.left + pr.width / 2 : null, mid: (chat.right + bar.left) / 2}}; }})()""")
    assert after["sel"] and after["focal"] != before, (before, after)
    # the spot lands in the middle of the open gap, not of the whole canvas under the panels
    assert abs(after["x"] - after["mid"]) < 30, after
    assert_clean(page, "a pin click")
