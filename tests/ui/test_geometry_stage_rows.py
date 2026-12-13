# Responsibility: Verify the stage's views (Health, Sizes, Thickness, an offer's lit faces) with the notes' "Your model" rows shown (dev-areen 2026-12-12, V2 failed in
# the real console: a typed size drew the parts model over the part, and it hid the view bar with the Health and Sizes
# switches in it). With the rows shown the switches are on the bar and reachable; pressed, the painted part shows and
# the parts model steps aside; off, it is back exactly as it was, its picked face kept. A face is still picked while a
# view is on. A view is never left on out of sight: the parts model coming in front, or the viewer hidden, turns it
# off, and a view never comes on by itself behind the parts model. With the rows shown the Sizes view still waits for
# the plan with the notes and says when the sizes are from before them.
# Boundaries: the console's own modules in the page; the payloads are the server's own (application/plan_sizes on a
# made-up plan and face map, cad/edge_health on a made-up part); only the network is stood in for. It reads the DOM -
# what is on top at a point - never pixels.
from __future__ import annotations

import asyncio
import json

import pytest
from conftest import assert_clean
from test_brief_part_matches import MODEL, SEEN_AT
from test_geometry_stage_health import _clean, _payload, _shot, _skin
from test_geometry_stage_sizes import _check, _face_map

pytestmark = pytest.mark.ui

SESSION = "stage-rows"
TOP = "Face_1"


def _plan() -> dict:
    """2 mm typed on the whole part; the 4.5 mm hole needs 1.18 mm to mesh validly."""
    return {"base_size_m": 0.002, "zones": [
        {"id": "Z1", "kind": "hole", "faces": [TOP], "size_m": 0.00118, "radius_m": 0.00225}]}


def _sizes() -> dict:
    from meshpipeline.application import plan_sizes as PS
    return PS.build(_plan(), _face_map())


def _open(live, health: dict, answers: list, check: dict | None = None, thickness: dict | None = None) -> None:
    """The FEA stage. The n-th ask for the planned sizes gets answers[n-1] (the last one from then on); a face asked
    for is Face_4, then Face_5; the walls are `thickness` (none: no Thickness switch)."""
    live.evaluate("""(async () => {
      const SKIN = __SKIN__, HEALTH = __HEALTH__, CHECK = __CHECK__, ANSWERS = __ANSWERS__, THICK = __THICK__;
      const json = (b) => Promise.resolve(new Response(JSON.stringify(b), {status: 200, headers: {'Content-Type': 'application/json'}}));
      window.__sizeAsks = 0; window.__faces = 3;
      const real = window.fetch.bind(window);
      window.fetch = (u, o) => {
        const s = String(u);
        if (s.includes('/geometry/__S__/check/skin')) return json(SKIN);
        if (s.includes('/geometry/__S__/check/edge-health')) return json(HEALTH);
        if (s.includes('/geometry/__S__/check/plan-sizes')) {
          window.__sizeAsks++;
          return json(ANSWERS[Math.min(window.__sizeAsks, ANSWERS.length) - 1]);
        }
        if (s.includes('/geometry/__S__/check/thickness')) return THICK ? json(THICK)
          : Promise.resolve(new Response(JSON.stringify({detail: 'none'}), {status: 404, headers: {'Content-Type': 'application/json'}}));
        if (s.includes('/check/faces/at')) {
          window.__faces++;
          return json({id: 'Face_' + window.__faces, label: 'Face ' + window.__faces});
        }
        return real(u, o);
      };
      window.__chips = await import('/static/js/shell/chips.js');
      const { openGeometryStage } = await import('/static/js/viewer/geometry_stage.js');
      window.__stage = await openGeometryStage('__S__', CHECK, async () => ({message: 'ok'}),
        {anchorEl: document.getElementById('stage'), fallback: () => { window.__fellBack = true; }});
    })()""".replace("__SKIN__", json.dumps(_skin())).replace("__HEALTH__", json.dumps(health))
       .replace("__CHECK__", json.dumps(check or _check())).replace("__ANSWERS__", json.dumps(answers))
       .replace("__THICK__", json.dumps(thickness))
       .replace("__S__", SESSION), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{SESSION}'] && window._vdbg['gstage:{SESSION}'].health()"
                  f" && window._vdbg['gstage:{SESSION}'].sizes()", timeout=90, what="the FEA stage")


def _rows(live, settle: bool = True) -> None:
    """The notes' rows, as a typed size makes them: the parts model is drawn on the stage's viewer (intake_view). The
    stage settled first (a face pick is live), or not (its panel, with the offer line, stays)."""
    live.evaluate("""(async () => {
      if (__SETTLE__) window.__stage.settle();
      const { Stage } = await import('/static/js/render/stage.js');
      const { mountPartsView } = await import('/static/js/viewer/parts_view.js');
      const { partsHost, dropPartsHost } = await import('/static/js/viewer/intake_view.js');
      Stage.mount();
      __MODEL__
      window.__picks = []; window.__view = null;
      const parts = {get: async () => done, model: async () => model,
                     pick: async (i, ids) => { window.__picks.push([i, ids]); return null; },
                     mount: async (h, m, o) => (window.__view = await mountPartsView(h, m, o)),
                     host: () => partsHost(), drop: (el) => dropPartsHost(el)};
      Stage.brief({purpose: 'structural', engine: 'gmsh', user_notes: [{text: '2 mm on the whole part'}],
                   part_matches: done}, async () => {}, parts);
    })()""".replace("__MODEL__", MODEL).replace("__SETTLE__", json.dumps(settle)), timeout=40)
    live.wait_for("window.__view && window.__view.debug.ready()", timeout=40, what="the parts model to be drawn")
    assert live.evaluate(f"!!document.querySelector('#gstage-{SESSION} > .iv-parts')"), "the parts on the stage's viewer"


# what the user can see and reach: a thing is shown when it takes space and is visible, and on top when the middle of
# it is what a click there lands on
STATE = """(() => {
  const S = '#gstage-__S__', shown = (e) => !!e && e.getClientRects().length > 0 && getComputedStyle(e).visibility === 'visible';
  const onTop = (e) => { if (!shown(e)) return false; const r = e.getBoundingClientRect();
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); return !!hit && e.contains(hit); };
  const sw = (k) => { const b = document.querySelector(`${S} .vt-switch[data-switch="${k}"]`);
    return b ? {onTop: onTop(b), pressed: b.getAttribute('aria-pressed') === 'true'} : null; };
  const legends = [...document.querySelectorAll(`${S} .gs-legend`)].filter(onTop).map((e) => e.textContent.trim());
  return {health: sw('health'), sizes: sw('sizes'), thickness: sw('thickness'), legends, parts: shown(document.querySelector(`${S} > .iv-parts`)),
          picked: window._vdbg.facepick.picked(), tags: window.__view ? window.__view.debug.tags() : null,
          chips: window.__chips.items('chat').filter((i) => i.kind === 'face').map((i) => i.label)};
})()""".replace("__S__", SESSION)


def _state(live) -> dict:
    return live.evaluate(STATE)


def _h(live, call: str):
    return live.evaluate(f"window._vdbg['gstage:{SESSION}'].{call}")


def _press(live, key: str) -> None:
    """A real click in the middle of the switch, where the user's would land."""
    x, y = live.evaluate(f"""(() => {{ const r = document.querySelector('#gstage-{SESSION} .vt-switch[data-switch="{key}"]')
      .getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")
    live.click(x, y)


def test_with_the_rows_shown_sizes_is_reachable_paints_and_gives_the_parts_model_back_as_it_was(live):
    _open(live, _clean(), [_sizes()])
    _rows(live)
    # a face picked on the parts model (no row open), as the user does at the plan step
    live.wait_for("window.__view.debug.ready()", timeout=10, what="the parts' id picture")
    xy = live.evaluate(SEEN_AT.replace("__SLOT__", "2"))
    assert xy, "part 2 is seen on the model"
    live.click(xy[0], xy[1])
    live.wait_for("window._vdbg.facepick.picked().length === 1", timeout=10, what="the face to be picked")
    before = _state(live)
    assert before["sizes"] == {"onTop": True, "pressed": False}, before
    assert before["health"] == {"onTop": True, "pressed": False}, before
    assert before["parts"] and before["legends"] == [] and before["chips"] == ["Face 4"], before
    _shot(live, "v2fix_rows_before.png")

    _press(live, "sizes")
    live.wait_for(f"window._vdbg['gstage:{SESSION}'].sizes().on", timeout=20, what="the Sizes view")
    on = _state(live)
    assert on["sizes"] == {"onTop": True, "pressed": True} and not on["parts"], on
    assert len(on["legends"]) == 1 and "1.18 mm – 2 mm" in on["legends"][0], on
    _shot(live, "v2fix_rows_sizes_on.png")

    # a face is picked on the painted part as on the plain one: the pick is kept with the first
    x, y = _h(live, "screenOf([0.1, 0.05, 0.1])")
    live.click(x, y)
    live.wait_for("window._vdbg.facepick.picked().length === 2", timeout=10, what="a face picked with Sizes on")

    _press(live, "sizes")
    live.wait_for(f"!window._vdbg['gstage:{SESSION}'].sizes().on", timeout=10, what="the Sizes view off")
    off = _state(live)
    assert off["sizes"] == {"onTop": True, "pressed": False} and off["parts"] and off["legends"] == [], off
    assert off["picked"] == ["Face_4", "Face_5"] and off["chips"] == ["Face 4", "Face 5"], off
    assert off["tags"] == before["tags"], (off, before)
    _shot(live, "v2fix_rows_sizes_off.png")
    assert_clean(live, "the Sizes view with the rows shown")


def test_a_view_is_never_left_on_out_of_sight(live):
    # a part with problems opens with Health on, by itself
    _open(live, _payload(), [_sizes()])
    live.wait_for(f"window._vdbg['gstage:{SESSION}'].health().on", timeout=20, what="Health on by itself")
    # the rows come in front of it: Health goes off, never pressed behind the parts model
    _rows(live)
    live.wait_for(f"!window._vdbg['gstage:{SESSION}'].health().on", timeout=10, what="Health off behind the rows")
    st = _state(live)
    assert st["health"] == {"onTop": True, "pressed": False} and st["parts"], st
    # pressed now, it shows; the viewer hidden (another viewer takes the workbench), it goes off with its switch
    _press(live, "health")
    live.wait_for(f"window._vdbg['gstage:{SESSION}'].health().on", timeout=10, what="Health on, pressed")
    assert not _state(live)["parts"], "the parts model steps aside"
    live.evaluate(f"document.getElementById('gstage-{SESSION}').hidden = true")
    live.wait_for(f"!window._vdbg['gstage:{SESSION}'].health().on", timeout=10, what="Health off while hidden")
    assert _h(live, "health()")["pressed"] is False
    live.evaluate(f"document.getElementById('gstage-{SESSION}').hidden = false")
    back = _state(live)
    assert back["health"] == {"onTop": True, "pressed": False} and back["parts"] and back["legends"] == [], back
    assert_clean(live, "views out of sight")


def test_with_the_rows_shown_sizes_waits_for_the_notes_and_says_sizes_from_before_them(live, monkeypatch):
    # the route's own answers (application/plan_sizes): sizes typed before the check is confirmed (CHAT-N8 "typed",
    # asked again slowly, never let go), then the notes being costed, then a plan that is not the one with the notes
    from meshpipeline.application import face_pick, mesh_lookup
    from meshpipeline.application import plan_sizes as PS

    async def plan_then(*_a, **_k):
        return dict(_plan())
    monkeypatch.setattr(mesh_lookup, "next_run_plan", plan_then)
    monkeypatch.setattr(face_pick, "current", lambda _sid: (_face_map(), 1.0))
    before_notes = asyncio.run(PS.next_payload(SESSION))
    assert before_notes["before_your_notes"] is True, before_notes
    typed, costing = PS.pending_payload("typed"), PS.pending_payload("pending")

    _open(live, _clean(), [before_notes, typed, typed, costing, before_notes])
    _rows(live)
    _press(live, "sizes")
    live.wait_for(f"window._vdbg['gstage:{SESSION}'].sizes().waiting", timeout=20, what="the waiting line")
    wait = _state(live)
    assert wait["legends"] == [typed["words"]] and not wait["parts"], wait
    assert wait["sizes"] == {"onTop": True, "pressed": True}, wait
    _shot(live, "v2fix_rows_sizes_waiting.png")
    # asked again while the check is not confirmed: the line and the switch stay
    live.wait_for("window.__sizeAsks >= 3", timeout=15, what="the sizes asked again")
    assert _state(live)["legends"] == [typed["words"]] and _h(live, "sizes()")["pressed"] is True
    live.wait_for(f"window._vdbg['gstage:{SESSION}'].sizes().waiting === {json.dumps(costing['words'])}", timeout=15,
                  what="the costing line")
    live.wait_for(f"window._vdbg['gstage:{SESSION}'].sizes().on", timeout=20, what="the sizes painted")
    on = _state(live)
    assert len(on["legends"]) == 1 and "Your notes are not in these sizes yet" in on["legends"][0], on
    assert on["sizes"] == {"onTop": True, "pressed": True} and not on["parts"], on
    _shot(live, "v2fix_rows_not_in_sizes.png")
    assert_clean(live, "the Sizes view waiting with the rows shown")


def test_with_the_rows_shown_thickness_and_the_offer_line_show_on_the_part_and_give_it_back(live):
    from test_geometry_stage_offers import _with_offers
    from test_geometry_stage_thickness import _thickness
    _open(live, _clean(), [_sizes()], check=_with_offers(_check()), thickness=_thickness())
    _rows(live, settle=False)
    live.wait_for(f"window._vdbg['gstage:{SESSION}'].thickness()", timeout=20, what="the Thickness view")
    st = _state(live)
    assert st["thickness"] == {"onTop": True, "pressed": False} and st["parts"], st

    _press(live, "thickness")
    live.wait_for(f"window._vdbg['gstage:{SESSION}'].thickness().on", timeout=20, what="Thickness on")
    on = _state(live)
    assert on["thickness"] == {"onTop": True, "pressed": True} and not on["parts"], on
    assert len(on["legends"]) == 1 and "1.52 mm – 10 mm" in on["legends"][0], on
    _shot(live, "v2fix_rows_thickness_on.png")
    _press(live, "thickness")
    live.wait_for(f"!window._vdbg['gstage:{SESSION}'].thickness().on", timeout=10, what="Thickness off")
    assert _state(live)["parts"], "the parts model is back"

    # the offer's line pointed at: its faces lit on the part, the parts model aside until the pointer leaves
    offer = f"document.querySelector('#gstage-{SESSION} .fea-offer')"
    live.evaluate(f"{offer}.dispatchEvent(new PointerEvent('pointerover', {{bubbles: true}}))")
    assert _h(live, "lit()") == ["Face_1", "Face_3"] and not _state(live)["parts"]
    _shot(live, "v2fix_rows_offer_hover.png")
    live.evaluate(f"{offer}.dispatchEvent(new PointerEvent('pointerout', {{bubbles: true}}))")
    assert _h(live, "lit()") == [] and _state(live)["parts"]

    # never on out of sight: the viewer hidden turns Thickness off
    _press(live, "thickness")
    live.wait_for(f"window._vdbg['gstage:{SESSION}'].thickness().on", timeout=10, what="Thickness on again")
    live.evaluate(f"document.getElementById('gstage-{SESSION}').hidden = true")
    live.wait_for(f"!window._vdbg['gstage:{SESSION}'].thickness().on", timeout=10, what="Thickness off while hidden")
    assert _h(live, "thickness()")["pressed"] is False
    live.evaluate(f"document.getElementById('gstage-{SESSION}').hidden = false")
    back = _state(live)
    assert back["thickness"] == {"onTop": True, "pressed": False} and back["parts"] and back["legends"] == [], back
    assert_clean(live, "Thickness and the offer with the rows shown")
