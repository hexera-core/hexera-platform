# Responsibility: Verify VIEW-3 in a real browser - on the FEA stage of a measured part, a "Thickness" switch on the
# view bar paints each face by the wall the check measured under it (the part's own skin hidden while it shows), the
# legend gives the range in mm and counts the faces with no wall measured, the thin spots are dotted, and the pointer
# over a face shows one line ("1.52 mm wall"); a face with no wall keeps the part's grey. One of Health, Sizes and
# Thickness at a time; a part with no wall measured has no switch. ONE UNIT ON THE STAGE: a part confirmed in inches
# has its Sizes and Thickness legends and hover lines in inches, rounded as the panel's own "Thinnest wall" row is.
# Boundaries: the payload is the server's own (application/wall_map on a made-up record and face map); only the
# network is stood in for.
from __future__ import annotations

import json

import pytest
from conftest import assert_clean
from test_geometry_stage_health import _clean, _shot, _skin
from test_geometry_stage_sizes import _check, _face_map, _sizes

pytestmark = pytest.mark.ui

SESSION = "stage-thick"


def _thickness() -> dict:
    """The block's top (Face_1) a 1.52 mm wall with a thin spot, its front (Face_3) 3 mm, its right end (Face_6) with
    no wall measured, the rest 10 mm."""
    from meshpipeline.application import wall_map as WM
    rows = {f"Face_{k}": {"thickness_min_mm": 10.0} for k in (2, 4, 5)}
    rows["Face_1"] = {"thickness_min_mm": 1.2, "thickness_wall_mm": 1.52,
                      "thin_spots": [{"at_mm": [150.0, 50.0, 100.0], "radius_mm": 5.0, "thickness_mm": 1.2}]}
    rows["Face_3"] = {"thickness_min_mm": 3.0}
    rows["Face_6"] = {"kind": "plane"}
    return WM.build({"faces": rows, "thickness": {"min_mm": 1.2, "face": "Face_1", "at_mm": [150.0, 50.0, 100.0]}},
                    _face_map())


def _open(live, thickness: dict | None, check: dict | None = None) -> None:
    live.evaluate("""(async () => {
      const SKIN = __SKIN__, THICK = __THICK__, SIZES = __SIZES__, HEALTH = __HEALTH__, CHECK = __CHECK__;
      const json = (b) => Promise.resolve(new Response(JSON.stringify(b), {status: 200, headers: {'Content-Type': 'application/json'}}));
      const none = () => Promise.resolve(new Response(JSON.stringify({detail: 'none'}), {status: 404, headers: {'Content-Type': 'application/json'}}));
      window.__thickAsks = 0;
      const real = window.fetch.bind(window);
      window.fetch = (u, o) => {
        const s = String(u);
        if (s.includes('/geometry/__S__/check/skin')) return json(SKIN);
        if (s.includes('/geometry/__S__/check/edge-health')) return json(HEALTH);
        if (s.includes('/geometry/__S__/check/plan-sizes')) return json(SIZES);
        if (s.includes('/geometry/__S__/check/thickness')) { window.__thickAsks++; return THICK ? json(THICK) : none(); }
        return real(u, o);
      };
      const { openGeometryStage } = await import('/static/js/viewer/geometry_stage.js');
      window.__stage = await openGeometryStage('__S__', CHECK, async () => ({message: 'ok'}),
        {anchorEl: document.getElementById('stage'), fallback: () => { window.__fellBack = true; }});
    })()""".replace("__SKIN__", json.dumps(_skin())).replace("__THICK__", json.dumps(thickness))
       .replace("__SIZES__", json.dumps(_sizes())).replace("__HEALTH__", json.dumps(_clean()))
       .replace("__CHECK__", json.dumps(check or _check())).replace("__S__", SESSION), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{SESSION}'] && window._vdbg['gstage:{SESSION}'].health()"
                  f" && window._vdbg['gstage:{SESSION}'].sizes()", timeout=90, what="the FEA stage")


def _h(live, call: str):
    return live.evaluate(f"window._vdbg['gstage:{SESSION}'].{call}")


def _press(live, key: str) -> None:
    live.evaluate(f"document.querySelector('#gstage-{SESSION} .vt-switch[data-switch=\"{key}\"]').click()")


def test_thickness_paints_each_faces_wall_and_says_it(live):
    _open(live, _thickness())
    live.wait_for(f"window._vdbg['gstage:{SESSION}'].thickness()", timeout=20, what="the Thickness view")
    t = _h(live, "thickness()")
    assert t["button"] is True and t["on"] is False and t["skinShown"] is True, t
    _press(live, "thickness")
    live.wait_for(f"window.__thickAsks >= 2 && window._vdbg['gstage:{SESSION}'].thickness().on", timeout=20,
                  what="the Thickness view to be asked again and shown")
    on = _h(live, "thickness()")
    assert on["pressed"] is True and on["skinShown"] is False and on["marks"] == 1, on
    assert "Wall" in on["legend"] and "1.52 mm – 10 mm" in on["legend"], on
    assert "1 face: wall not measured" in on["legend"] and "Thinnest spots, from 1.2 mm" in on["legend"], on
    # thin is the ramp's dark end, thick its light end; a face with no wall keeps the part's own colour (--part-body:
    # olive grey since the 16 Dec refit, no longer a neutral grey)
    thin, thick, none = _h(live, "thickColour('Face_1')"), _h(live, "thickColour('Face_2')"), _h(live, "thickColour('Face_6')")
    part = live.evaluate("""(() => { const v = getComputedStyle(document.documentElement).getPropertyValue('--part-body').trim();
      const m = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(v); return m ? m.slice(1).map((h) => parseInt(h, 16)) : v; })()""")
    assert sum(thin) < sum(thick) and isinstance(part, list) and all(abs(a - b) <= 2 for a, b in zip(none, part)), \
        (thin, thick, none, part)

    x, y = _h(live, "screenOf([0.06, 0.03, 0.1])")
    assert _h(live, f"thickLineAt({x}, {y})") == "1.52 mm wall, 1.2 mm at its thinnest spot"
    live.evaluate(f"""(() => {{ const host = document.querySelector('#gstage-{SESSION} .gs-thick').parentElement;
      host.dispatchEvent(new PointerEvent('pointermove', {{clientX: {x}, clientY: {y}, bubbles: true}})); }})()""")
    live.wait_for(f"[...document.querySelectorAll('#gstage-{SESSION} .gs-tip')].some((t) => !t.hidden)",
                  timeout=5, what="the hover line")
    tips = live.evaluate(f"[...document.querySelectorAll('#gstage-{SESSION} .gs-tip')].filter((t) => !t.hidden)"
                         ".map((t) => t.textContent)")
    assert tips == ["1.52 mm wall, 1.2 mm at its thinnest spot"], tips
    _shot(live, "feature3_thickness_on.png")

    # one view at a time: Sizes on turns Thickness off, and Health on turns Sizes off
    _press(live, "sizes")
    live.wait_for(f"window._vdbg['gstage:{SESSION}'].sizes().on", timeout=10, what="Sizes on")
    assert _h(live, "thickness()")["on"] is False and _h(live, "thickness()")["legend"] == ""
    _press(live, "health")
    views = {"health": _h(live, "health()")["on"], "sizes": _h(live, "sizes()")["on"],
             "thickness": _h(live, "thickness()")["on"], "skin": _h(live, "thickness()")["skinShown"]}
    assert views == {"health": True, "sizes": False, "thickness": False, "skin": True}, views
    assert_clean(live, "the Thickness view")


def test_no_wall_measured_no_switch(live):
    _open(live, None)
    live.wait_for("window.__thickAsks >= 1", timeout=20, what="the walls to be asked for")
    assert _h(live, "thickness()") is None
    assert live.evaluate(f"document.querySelector('#gstage-{SESSION} .vt-switch[data-switch=\"thickness\"]')") is None
    assert_clean(live, "a stage with no walls measured")


def test_a_part_in_inches_is_said_in_inches_everywhere_on_the_stage(live):
    """The panel's "Thinnest wall" row, the Sizes and Thickness legends and their hover lines: one unit, one rounding
    (fea_form.lengthText) - never "mm" in the views while the panel says inches."""
    check = _check()
    check["proposal"].update(unit="in", unit_basis="user", scale_to_m=0.0254)
    _open(live, _thickness(), check)
    panel = live.evaluate(f"document.querySelector('#gstage-{SESSION} .fea-wall').textContent")
    assert panel.startswith("3.94 in"), panel                       # 100 mm, as the panel says it

    _press(live, "sizes")
    live.wait_for(f"window._vdbg['gstage:{SESSION}'].sizes().on", timeout=20, what="Sizes on")
    legend = _h(live, "sizes()")["legend"]
    assert "0.0465 in – 0.157 in" in legend and " mm" not in legend, legend
    x, y = _h(live, "screenOf([0.06, 0.03, 0.1])")
    assert _h(live, f"sizesLineAt({x}, {y})") == "0.0465 in - set by the 0.177 in hole"

    _press(live, "thickness")
    live.wait_for(f"window._vdbg['gstage:{SESSION}'].thickness().on", timeout=20, what="Thickness on")
    legend = _h(live, "thickness()")["legend"]
    assert "0.0598 in – 0.394 in" in legend and "Thinnest spots, from 0.0472 in" in legend and " mm" not in legend, legend
    assert _h(live, f"thickLineAt({x}, {y})") == "0.0598 in wall, 0.0472 in at its thinnest spot"
    live.evaluate(f"""(() => {{ const host = document.querySelector('#gstage-{SESSION} .gs-thick').parentElement;
      host.dispatchEvent(new PointerEvent('pointermove', {{clientX: {x}, clientY: {y}, bubbles: true}})); }})()""")
    live.wait_for(f"[...document.querySelectorAll('#gstage-{SESSION} .gs-tip')].some((t) => !t.hidden)",
                  timeout=5, what="the hover line")
    tips = live.evaluate(f"[...document.querySelectorAll('#gstage-{SESSION} .gs-tip')].filter((t) => !t.hidden)"
                         ".map((t) => t.textContent)")
    assert tips == ["0.0598 in wall, 0.0472 in at its thinnest spot"], tips
    _shot(live, "fix1_inches_thickness.png")
    assert_clean(live, "a stage in inches")


@pytest.mark.parametrize("width", [800, 1280])
def test_the_legend_range_stays_on_one_line_in_a_narrow_pane(live, width):
    """dev 2026-12-12: in a narrow pane the Sizes and Thickness legends broke their range over three lines
    ("1.05 / mm – / 13 mm"). The range never wraps and stays inside the legend: with room the label shows whole; in a
    300 px stage the label gives way first, then the ramp."""
    live._send("Emulation.setDeviceMetricsOverride", {"width": width, "height": 900, "deviceScaleFactor": 1,
                                                       "mobile": False})
    try:
        _open(live, _thickness())
        live.evaluate("document.getElementById('wb-toggle').click()")      # (the legend starts after the chat, over the view: folded, it has the whole stage)
        live.settle(0.4)
        live.wait_for(f"window._vdbg['gstage:{SESSION}'].thickness()", timeout=20, what="the Thickness view")
        out = {}
        for key, cls in (("sizes", "gs-sizes"), ("thickness", "gs-thick")):
            _press(live, key)
            live.wait_for(f"window._vdbg['gstage:{SESSION}'].{key}().on", timeout=20, what=f"{key} on")
            for narrow in ("", "300px"):
                out[key + (narrow and "@300")] = live.evaluate(f"""(() => {{
                  const g = document.querySelector('#gstage-{SESSION} .{cls}').parentElement;
                  g.style.width = '{narrow}'; void g.offsetWidth;
                  const lg = [...g.querySelectorAll('.gs-legend')].find((e) => !e.hidden);
                  const v = lg.querySelector('.gs-lg-ramp .gs-lg-v'), label = lg.querySelector('.gs-lg-ramp > span');
                  const ramp = lg.querySelector('.gs-ramp'), L = lg.getBoundingClientRect(), r = v.getBoundingClientRect();
                  const box = g.getBoundingClientRect(), line = parseFloat(getComputedStyle(v).fontSize) * 2.2;   // under two lines
                  const got = {{text: v.textContent, one_line: r.height < line, value_in: r.right <= L.right + 1,
                                inside: L.left >= box.left - 1 && L.right <= box.right + 1,
                                label_whole: label.scrollWidth <= label.clientWidth + 1,
                                ramp: Math.round(ramp.getBoundingClientRect().width)}};
                  return got;
                }})()""")
                if width == 800 and narrow:
                    _shot(live, f"fix2_legend_{key}_300px.png")
                live.evaluate(f"document.querySelector('#gstage-{SESSION} .{cls}').parentElement.style.width = ''")
    finally:
        live._send("Emulation.clearDeviceMetricsOverride", {})
    for key, got in out.items():
        assert got["one_line"] and got["value_in"] and got["inside"] and " – " in got["text"], (key, width, got)
        if not key.endswith("@300"):            # with room nothing gives way
            assert got["label_whole"] and got["ramp"] == 96, (key, width, got)
        else:                                   # the label gives way before the ramp
            assert got["ramp"] >= 32 and (got["ramp"] == 96 or not got["label_whole"]), (key, width, got)
    assert_clean(live, f"the legends at {width} px")
