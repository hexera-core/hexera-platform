# Responsibility: Verify the information tab (Areen, 10 Dec: "shouldn't it still sort of show this once it knows the
# simulation you're doing"): a route's screen opened by the user's words still goes on by itself and asks nothing, but
# its right-hand panel stays as a read-only tab - an FEA part's thinnest wall, hot spots (folds that light their marks)
# and an assembly's joins; a flow part's openings with their roles and sizes - with "Your model" at its top in the same
# column, and no Proceed, no repair question, no radio or select that answers anything.
# Boundaries: the shipped stage in a real browser; the skins are built through the worker's own code from shapes made
# here, the FEA views are the server's shape. Only the network is stood in for.
from __future__ import annotations

import json
import os

import pytest
from conftest import assert_clean
from test_fea_stage_hot_spots import _fea_check, _spots
from test_fea_stage_pairs import _busy_check
from test_geometry_stage import _check as _duct_check
from test_geometry_stage import _skin as _duct_skin
from test_geometry_stage_open_ends import R_IN, R_OUT, _skin, _tube

pytestmark = pytest.mark.ui

SHOTS = os.environ.get("INFOTAB_SHOTS", "")


def _open(live, sid: str, skin: dict, check: dict, view: dict | None = None, overlay: dict | None = None) -> None:
    """The route's screen as the watch opens it once the words said the route (`go`), the chat open beside it."""
    live.evaluate("""(async () => {
      const SKIN = __SKIN__, CHECK = __CHECK__, VIEW = __VIEW__, OVERLAY = __OVERLAY__;
      const real = window.fetch.bind(window);
      const json = (x) => Promise.resolve(new Response(JSON.stringify(x), {status: 200, headers: {'Content-Type': 'application/json'}}));
      window.fetch = (u, o) => {
        const url = String(u);
        if (url.includes('/geometry/__S__/check/skin')) return json(SKIN);
        if (VIEW && url.includes('/geometry/__S__/check/model')) return json(VIEW);
        if (OVERLAY && url.includes('/geometry/__S__/check/shell-surface')) return json(OVERLAY);
        return real(u, o);
      };
      window.__confirmed = window.__confirmed || {};
      const C = await import('/static/js/shell/composer.js');
      C.enableInput();
      const { openGeometryStage } = await import('/static/js/viewer/geometry_stage.js');
      await openGeometryStage('__S__', {...CHECK, go: true},
        async (body) => { window.__confirmed['__S__'] = body; return {message: 'ok'}; },
        {anchorEl: document.getElementById('stage')});
    })()""".replace("__SKIN__", json.dumps(skin)).replace("__CHECK__", json.dumps(check))
                  .replace("__VIEW__", json.dumps(view)).replace("__OVERLAY__", json.dumps(overlay))
                  .replace("__S__", sid), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{sid}']", timeout=90, what="the stage to open")
    # it goes on by itself, as before: nothing to press
    live.wait_for(f"window.__confirmed['{sid}']", timeout=30, what="the screen to go on by itself")
    live.wait_for(f"document.getElementById('gstage-{sid}').classList.contains('iv-plain')", timeout=10,
                  what="the screen settled")


def _tab(live, sid: str) -> dict:
    """What the tab shows: its size beside the canvas, its words, and every answer control a person could see."""
    return live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{sid}'), panel = root.querySelector('.gc-panel');
      const seen = (el) => !!el && el.offsetParent !== null && el.getBoundingClientRect().width > 0
        && getComputedStyle(el).opacity !== '0';
      const r = panel.getBoundingClientRect(), c = root.querySelector('.v-canvas').getBoundingClientRect();
      const answers = [...panel.querySelectorAll('input, select, textarea, button.gc-proceed, .rc-choice')]
        .filter((el) => !el.closest('.ms-card') && seen(el)).map((el) => el.className || el.tagName);
      return {{shown: seen(panel), width: r.width, beside: r.left >= c.right - 1, text: panel.innerText,
               answers, chatOpen: !document.getElementById('chat-input').disabled,
               canvasCard: !!root.querySelector('.v-canvas .ms-card')}};
    }})()""")


def _shot(live, name: str, width: int = 1440, height: int = 900) -> None:
    if not SHOTS:
        return
    import base64
    os.makedirs(SHOTS, exist_ok=True)
    live.settle(0.6)
    data = live._send("Page.captureScreenshot", {"format": "png", "clip": {"x": 0, "y": 0, "width": width,
                      "height": height, "scale": 1}, "captureBeyondViewport": True})["data"]
    with open(os.path.join(SHOTS, name), "wb") as fh:
        fh.write(base64.b64decode(data))


def _size(live, width: int, height: int) -> None:
    live._send("Emulation.setDeviceMetricsOverride", {"width": width, "height": height, "deviceScaleFactor": 1,
                                                      "mobile": False})


NO_QUESTION = ("Proceed", "Right part, right unit?", "What should we do with your CAD?", "Is this your part",
               "Which mesh?", "Click a sticker", "fix them", "Confirmed")


def test_an_fea_part_keeps_its_hot_spots_and_your_model_in_one_tab_with_no_question(live):
    from test_model_card import _view

    sid = "infotab-fea"
    _size(live, 1440, 900)
    spots = _spots((("sharp_corner", "inside corner", 6), ("fillet", "fillet", 4), ("hole", "hole", 3)))
    _open(live, sid, _skin(_tube(R_OUT, R_IN)), _fea_check(spots), _view())
    live.wait_for(f"!document.querySelector('#gstage-{sid} .ms-card').hidden", timeout=20, what="the model card")
    t = _tab(live, sid)
    assert t["shown"] and t["width"] > 300 and t["beside"], t
    assert t["answers"] == [] and t["chatOpen"], t
    for q in NO_QUESTION:
        assert q not in t["text"], (q, t["text"])
    assert "Thinnest wall" in t["text"] and "Hot spots" in t["text"] and "Sharp inside corners" in t["text"], t
    # "Your model" sits in the same column, under what we found (short, so the hot spots are in sight at once), never
    # over the part beside it
    lay = live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{sid}'), panel = root.querySelector('.gc-panel');
      const card = root.querySelector('.ms-card'), spots = panel.querySelector('.fea-sec-spots').getBoundingClientRect();
      return {{inPanel: card.parentElement === panel, under: card.getBoundingClientRect().top >= spots.bottom - 1,
               spotsInSight: spots.top < panel.getBoundingClientRect().bottom - 60}};
    }})()""")
    assert lay == {"inPanel": True, "under": True, "spotsInSight": True} and not t["canvasCard"], lay
    # a type opened in the tab shows its marks on the part; a line clicked lights its mark
    live.evaluate(f"""(() => {{ const root = document.getElementById('gstage-{sid}');
      root.querySelector('.fea-spot-group[data-type="fillet"] .fea-grp-btn').click();
      root.querySelector('.fea-spot-group[data-type="fillet"] .fea-spot-row').click(); }})()""")
    live.evaluate(f"window._vdbg['gstage:{sid}'].marks()")
    lit = live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{sid}');
      const row = root.querySelector('.fea-spot-group[data-type="fillet"] .fea-spot-row');
      const m = root.querySelector('.fea-spot[data-spot="' + row.dataset.spot + '"]');
      return {{rowShown: row.offsetParent !== null, sel: row.classList.contains('sel') && m.classList.contains('sel'),
               markShown: m.style.display !== 'none'}};
    }})()""")
    assert lit == {"rowShown": True, "sel": True, "markShown": True}, lit
    _shot(live, "a_fea_hot_spots.png")
    assert_clean(live, "the FEA information tab")


def test_an_assembly_shows_its_joins_and_small_gaps_with_nothing_to_pick(live):
    sid = "infotab-asm"
    _size(live, 1440, 900)
    _open(live, sid, _skin(_tube(R_OUT, R_IN)), _busy_check())
    t = _tab(live, sid)
    assert t["shown"] and t["answers"] == [] and t["chatOpen"], t
    for q in NO_QUESTION:
        assert q not in t["text"], (q, t["text"])
    assert "Parts & joins" in t["text"] and "Join small gaps" in t["text"], t
    pairs = live.evaluate(f"""[...document.querySelectorAll('#gstage-{sid} .fea-pair')].map((r) =>
      [r.querySelector('.fea-pair-name').textContent, r.querySelector('.fea-pair-kind').textContent, r.offsetParent !== null])""")
    assert len(pairs) == 3 and all(p[2] for p in pairs), pairs
    live.evaluate(f"window._vdbg['gstage:{sid}'].marks()")
    joins = live.evaluate(f"""[...document.querySelectorAll('#gstage-{sid} .fea-spot.fea-itf')].filter((m) => m.style.display !== 'none').length""")
    assert joins >= 1, joins
    _shot(live, "b_assembly_joins.png")
    assert_clean(live, "the assembly information tab")


def test_a_shell_shows_what_it_leaves_out_and_its_elements_with_no_switch(live):
    from test_fea_stage_mesh_as import _check as _shell_check
    from test_fea_stage_mesh_as import _overlay, _ready

    sid = "infotab-shell"
    _size(live, 1440, 900)
    shell = {**_ready(), "elements": {"options": [{"key": "quad", "label": "Quads"}, {"key": "tri", "label": "Triangles"}],
                                      "value": "quad"}}
    _open(live, sid, _skin(_tube(R_OUT, R_IN)), _shell_check(shell), overlay=_overlay())
    t = _tab(live, sid)
    assert t["shown"] and t["answers"] == [] and t["chatOpen"], t
    for q in NO_QUESTION:
        assert q not in t["text"], (q, t["text"])
    assert "Shell" in t["text"] and "Quads" in t["text"] and "Triangles" not in t["text"], t["text"]
    # the legend is in the tab, so its copy over the part stays away
    assert not live.evaluate(f"document.querySelector('#gstage-{sid} .iv-shell-note').offsetParent"), t
    live.evaluate(f"""document.querySelector('#gstage-{sid} .fea-shell-list .fea-fold-btn').click()""")
    _shot(live, "e_fea_shell.png")
    assert_clean(live, "the shell information tab")


def test_an_internal_flow_part_lists_its_openings_read_only_and_a_line_lights_its_sticker(live):
    sid = "infotab-duct"
    _size(live, 1440, 900)
    _open(live, sid, _duct_skin(), _duct_check())
    t = _tab(live, sid)
    assert t["shown"] and t["answers"] == [] and t["chatOpen"], t
    for q in NO_QUESTION:
        assert q not in t["text"], (q, t["text"])
    lines = live.evaluate(f"""[...document.querySelectorAll('#gstage-{sid} .gc-info-open')].map((li) => li.innerText.replace(/\\s+/g, ' ').trim())""")
    assert lines == ["1 inlet inlet 400 mm across", '2 2" outlet outlet 400 mm across'], lines
    assert "through the part" in t["text"], t["text"]
    sel = live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{sid}');
      root.querySelector('.gc-info-open[data-id="2"]').click();
      return {{line: root.querySelector('.gc-info-open[data-id="2"]').classList.contains('sel'),
               pin: [...root.querySelectorAll('.gc-pin.sel')].map((p) => p.textContent)}};
    }})()""")
    assert sel["line"] and len(sel["pin"]) == 1 and sel["pin"][0].startswith("2"), sel
    # the confirm took the openings as the check proposed them, as before
    assert [o["role"] for o in live.evaluate(f"window.__confirmed['{sid}'].openings")] == ["inlet", "outlet"]
    _shot(live, "c_internal_flow.png")
    # a narrow window: the tab stacks under the part, nothing cut off, the chat below it
    _size(live, 820, 1000)
    live.settle(0.6)
    narrow = live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{sid}'), panel = root.querySelector('.gc-panel');
      const r = panel.getBoundingClientRect(), c = root.querySelector('.v-canvas').getBoundingClientRect();
      return {{under: r.top >= c.bottom - 1, fits: r.right <= window.innerWidth + 1 && r.width > 600,
               wide: panel.scrollWidth <= panel.clientWidth + 1}};
    }})()""")
    assert narrow == {"under": True, "fits": True, "wide": True}, narrow
    # the narrow page scrolls: the whole page, the tab under the part and the chat under the tab
    _shot(live, "d_narrow_window.png", 820, int(live.evaluate("document.documentElement.scrollHeight")))
    if SHOTS:
        # and as a person sees it, scrolled down to the tab: the window itself, nothing beyond it
        import base64
        live.evaluate(f"document.querySelector('#gstage-{sid} .gc-panel').scrollIntoView({{block: 'center'}})")
        live.settle(0.6)
        with open(os.path.join(SHOTS, "d2_narrow_scrolled_to_tab.png"), "wb") as fh:
            fh.write(base64.b64decode(live._send("Page.captureScreenshot", {"format": "png"})["data"]))
        live.evaluate("window.scrollTo(0, 0)")
    _size(live, 1440, 900)
    assert_clean(live, "the flow information tab")
