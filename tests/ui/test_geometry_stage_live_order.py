# Responsibility: Verify the stage's views come by themselves in the order the real console goes through (dev-areen
# 2026-12-12, V2 rerun live: "FEA please, static stress, 2 mm on the whole part" typed, the stage went on by itself,
# the rows came over the part - and the Sizes switch never appeared, though the route had the plan and a reopen showed
# it at once). The stage goes on by itself while the plan is still sizing; the plan is sized after Proceed, the typed
# sizes wait for the confirm, then are costed, then the plan lands: the Sizes switch appears by itself within one ask,
# with the parts model in front, and pressed it paints. A stage drawn again (the part view replaced by the FEA stage),
# or hidden and shown while it waits, still gets Health and Sizes by itself once they are there.
# Boundaries: the console's own modules in the page, the check watch (shell/composer) driving the stage as it does on
# the site; the payloads are the server's own (application/plan_sizes on a made-up plan and face map, cad/edge_health
# on a made-up part); only the network is stood in for. It reads the DOM, never pixels.
from __future__ import annotations

import json
import time

import pytest
from conftest import assert_clean
from test_brief_part_matches import MODEL
from test_geometry_stage_health import _clean, _payload, _shot, _skin
from test_geometry_stage_rows import _sizes
from test_geometry_stage_sizes import _check

pytestmark = pytest.mark.ui

LOAD_MARGIN_S = 6.0      # an ask's own answer and drawing, on a loaded machine
ONE_ASK_S = 5.0 + LOAD_MARGIN_S    # asked every 5 s (a wait, or the first answers of nothing): one ask
VIEW_CHECK = {k: v for k, v in _check().items() if k not in ("route", "fea")}   # RENDER FIRST: nothing said yet


def _watch(live, sid: str, *, health, view_first: bool = False, sizing: dict | None = None,
           sized: dict | None = None) -> None:
    """The check watch (shell/composer) over a stood-in server. /check answers the FEA check with its plan sizing
    (`__sized`: sized), confirmed once the stage's Proceed went through; with `view_first`, the part view until
    `__route`. The planned sizes: 404 before `__answer` is set, then `__answer`; the edge health: 404 until
    `__health` is set (or `health` from the start); the walls: 404 until `__walls` is set."""
    live.evaluate("""(async () => {
      const SKIN = __SKIN__, SIZING = __SIZING__, SIZED = __SIZED__, VIEW = __VIEW__;
      const json = (b) => Promise.resolve(new Response(JSON.stringify(b), {status: 200, headers: {'Content-Type': 'application/json'}}));
      const none = () => Promise.resolve(new Response(JSON.stringify({detail: 'not yet'}), {status: 404, headers: {'Content-Type': 'application/json'}}));
      Object.assign(window, {__polls: 0, __sizeAsks: 0, __healthAsks: 0, __thickAsks: 0, __walls: null,
                             __sizeAt: [], __healthAt: [], __thickAt: [], __sized: false, __confirmed: false,
                             __route: !__VIEW_FIRST__, __answer: null, __health: __HEALTH__, __faces: 3});
      const real = window.fetch.bind(window);
      window.fetch = (u, o) => {
        const s = String(u);
        if (s.includes('/geometry/__S__/check/skin')) return json(SKIN);
        if (s.includes('/geometry/__S__/check/edge-health')) { window.__healthAsks++; window.__healthAt.push(performance.now()); return window.__health ? json(window.__health) : none(); }
        if (s.includes('/geometry/__S__/check/thickness')) { window.__thickAsks++; window.__thickAt.push(performance.now()); return window.__walls ? json(window.__walls) : none(); }
        if (s.includes('/geometry/__S__/check/plan-sizes')) { window.__sizeAsks++; window.__sizeAt.push(performance.now()); return window.__answer ? json(window.__answer) : none(); }
        if (s.endsWith('/geometry/__S__/check')) {
          window.__polls++;
          const c = !window.__route ? VIEW : window.__sized ? SIZED : SIZING;
          return json(window.__confirmed ? {...c, confirmed: {fea_mesh_as: ''}} : c);
        }
        if (s.includes('/check/faces/at')) { window.__faces++; return json({id: 'Face_' + window.__faces, label: 'Face ' + window.__faces}); }
        return real(u, o);
      };
      window.__chips = await import('/static/js/shell/chips.js');
      const { openGeometryStage } = await import('/static/js/viewer/geometry_stage.js');
      const c = await import('/static/js/shell/composer.js');
      const st = await import('/static/js/core/state.js');
      // the stage as the console opens it; its Proceed stands in for the server's confirm (the next /check says so)
      c.configureComposer({
        notice: {show() {}, clear() {}}, chat() {}, checkProgress() {}, geometryCard() {},
        geometryCheck: async (sid, d) => (window.__stage = await openGeometryStage(sid, d,
          async () => { window.__confirmed = true; return {message: 'ok'}; },
          {anchorEl: document.getElementById('stage'), fallback: () => { window.__fellBack = true; }})),
      });
      st.set.sessionId('__S__');
      window.__watch = c.watchGeometryCheck('__S__').then(() => { window.__watchDone = true; });
    })()""".replace("__SKIN__", json.dumps(_skin())).replace("__SIZING__", json.dumps(sizing or _check("sizing")))
       .replace("__SIZED__", json.dumps(sized or _check())).replace("__VIEW__", json.dumps(VIEW_CHECK))
       .replace("__VIEW_FIRST__", "true" if view_first else "false")
       .replace("__HEALTH__", json.dumps(health)).replace("__S__", sid), timeout=60)


def _rows(live, sid: str) -> None:
    """The notes' rows, as the plan card draws them for a typed size: the parts model laid over the stage's viewer
    by the console's own code (render/stage.brief -> viewer/intake_view.partsHost)."""
    live.evaluate("""(async () => {
      const { Stage } = await import('/static/js/render/stage.js');
      const { mountPartsView } = await import('/static/js/viewer/parts_view.js');
      const { partsHost, dropPartsHost } = await import('/static/js/viewer/intake_view.js');
      Stage.mount();
      __MODEL__
      window.__view = null;
      const parts = {get: async () => done, model: async () => model, pick: async () => null,
                     mount: async (h, m, o) => (window.__view = await mountPartsView(h, m, o)),
                     host: () => partsHost(), drop: (el) => dropPartsHost(el)};
      Stage.brief({purpose: 'structural', engine: 'gmsh', user_notes: [{text: '2 mm on the whole part'}],
                   part_matches: done}, async () => {}, parts);
    })()""".replace("__MODEL__", MODEL), timeout=40)
    live.wait_for("window.__view && window.__view.debug.ready()", timeout=40, what="the parts model to be drawn")
    assert live.evaluate(f"!!document.querySelector('#gstage-{sid} > .iv-parts')"), "the parts on the stage's viewer"


STATE = """(() => {
  const S = '#gstage-__S__', shown = (e) => !!e && e.getClientRects().length > 0 && getComputedStyle(e).visibility === 'visible';
  const onTop = (e) => { if (!shown(e)) return false; const r = e.getBoundingClientRect();
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); return !!hit && e.contains(hit); };
  const sw = (k) => { const b = document.querySelector(`${S} .vt-switch[data-switch="${k}"]`);
    return b ? {onTop: onTop(b), pressed: b.getAttribute('aria-pressed') === 'true'} : null; };
  const box = document.querySelector(S);
  return {health: sw('health'), sizes: sw('sizes'), parts: shown(document.querySelector(`${S} > .iv-parts`)),
          plain: !!box && box.classList.contains('iv-plain'),
          legends: [...document.querySelectorAll(`${S} .gs-legend`)].filter(onTop).map((e) => e.textContent.trim())};
})()"""


def _state(live, sid: str) -> dict:
    return live.evaluate(STATE.replace("__S__", sid))


def _soon(live, expr: str, seconds: float) -> bool:
    """Whether `expr` holds within `seconds` - waited for without failing, so the test fails on what it checks."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if live.evaluate(expr):
            return True
        time.sleep(0.25)
    return False


def _switch_by_itself(live, sid: str, key: str, within: float = ONE_ASK_S) -> float:
    """Seconds until the switch is on the bar, nobody pressing anything; fails past one ask."""
    t0 = time.monotonic()
    live.wait_for(f"!!document.querySelector('#gstage-{sid} .vt-switch[data-switch=\"{key}\"]')", timeout=within,
                  what=f"the {key} switch, by itself, within one ask")
    return time.monotonic() - t0


def _pace(live, sid: str) -> dict:
    """The pace each view of the stage is asked again at now, and the pace's steps, in seconds."""
    p = live.evaluate(f"window._vdbg['gstage:{sid}'].pace()")
    return {k: (v / 1000 if k != "steps" else [x / 1000 for x in v]) for k, v in p.items()}


def _comes_after_nothing(live, sid: str, key: str) -> float:
    """After answers of nothing, a good answer set: the switch within one ask at the pace in force now (read off the
    stage, never guessed) and the margin."""
    return _switch_by_itself(live, sid, key, _pace(live, sid)[key] + LOAD_MARGIN_S)


def _press(live, sid: str, key: str) -> None:
    x, y = live.evaluate(f"""(() => {{ const r = document.querySelector('#gstage-{sid} .vt-switch[data-switch="{key}"]')
      .getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")
    live.click(x, y)


def test_answered_while_the_plan_sized_the_stage_gets_its_sizes_switch_by_itself_when_the_plan_lands(live):
    from meshpipeline.application import plan_sizes as PS
    sid = "live-order"
    typed, costing = PS.pending_payload("typed"), PS.pending_payload("pending")
    # the stage opens on the user's words with the plan still sizing, and goes on by itself; Health on by itself
    _watch(live, sid, health=_payload())
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{sid}'] && window._vdbg['gstage:{sid}'].health()",
                  timeout=90, what="the FEA stage")
    live.evaluate(f"window.__answer = {json.dumps(typed)}")      # asked now, the route says the typed sizes wait
    live.wait_for("window.__confirmed", timeout=20, what="the stage to go on by itself")
    live.wait_for(f"document.getElementById('gstage-{sid}').classList.contains('iv-plain')", timeout=10,
                  what="the stage answered")
    assert _state(live, sid)["health"] == {"onTop": True, "pressed": True}
    # the plan card's rows: the parts model comes in front, Health goes off behind it
    _rows(live, sid)
    live.wait_for(f"!window._vdbg['gstage:{sid}'].health().on", timeout=10, what="Health off behind the rows")
    # the check's plan is sized after Proceed; the typed sizes still wait for the intake's turn
    live.evaluate("window.__sized = true")
    _soon(live, "window.__sizeAsks >= 2", 20)
    asked_typed = live.evaluate("window.__sizeAsks")
    # then they are costed
    live.evaluate(f"window.__answer = {json.dumps(costing)}")
    _soon(live, f"window.__sizeAsks >= {asked_typed + 2}", 15)
    asked_costing = live.evaluate("window.__sizeAsks") - asked_typed
    assert live.evaluate(f"!document.querySelector('#gstage-{sid} .vt-switch[data-switch=\"sizes\"]')"), \
        "no Sizes switch while the plan with the notes is worked out"
    # the plan with the notes lands: the switch comes by itself, within one ask, nobody pressing anything
    live.evaluate(f"window.__answer = {json.dumps(_sizes())}")
    took = _switch_by_itself(live, sid, "sizes")
    st = _state(live, sid)
    assert st["sizes"] == {"onTop": True, "pressed": False} and st["parts"] and st["plain"], st
    assert st["health"] == {"onTop": True, "pressed": False}, st
    assert asked_typed >= 2 and asked_costing >= 2, (asked_typed, asked_costing)
    assert took <= ONE_ASK_S, took
    _shot(live, "v2fix_live_order_switch.png")
    # pressed, it paints; the parts model steps aside
    _press(live, sid, "sizes")
    live.wait_for(f"window._vdbg['gstage:{sid}'].sizes().on", timeout=20, what="the Sizes view, pressed")
    on = _state(live, sid)
    assert on["sizes"] == {"onTop": True, "pressed": True} and not on["parts"], on
    assert len(on["legends"]) == 1 and "1.18 mm – 2 mm" in on["legends"][0], on
    _shot(live, "v2fix_live_order_sizes_on.png")
    # the watch, kept on after Proceed only for the plan, has stopped by itself
    live.wait_for("window.__watchDone === true", timeout=10, what="the watch to stop once the plan is sized")
    assert_clean(live, "the Sizes switch after Proceed")


def test_a_stage_drawn_again_and_hidden_while_it_waits_still_gets_health_and_sizes_by_itself(live):
    sid = "live-again"
    # RENDER FIRST: the part view; the user's words then open the FEA stage in its place (a new viewer, same place)
    _watch(live, sid, health=None, view_first=True)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{sid}']", timeout=90, what="the part view")
    live.evaluate(f"window.__oldHost = document.getElementById('gs-canvas-{sid}'); window.__sized = true; window.__route = true")
    live.wait_for(f"window.__confirmed && document.getElementById('gs-canvas-{sid}') !== window.__oldHost"
                  f" && document.getElementById('gstage-{sid}').classList.contains('iv-plain')",
                  timeout=90, what="the FEA stage in the part view's place, gone on by itself")
    assert live.evaluate("!window.__oldHost.isConnected")
    # the sizes and the edge health are not there yet (404); the watch stops once the confirmed check is seen
    live.wait_for("window.__watchDone === true", timeout=15, what="the watch to stop after Proceed")
    # hidden (another viewer takes the workbench) and shown again while it waits
    live.evaluate(f"document.getElementById('gstage-{sid}').hidden = true")
    time.sleep(6)
    live.evaluate(f"document.getElementById('gstage-{sid}').hidden = false")
    # one asker, asking slowly: the part view's asking went with it
    a0 = live.evaluate("[window.__sizeAsks, window.__healthAsks]")
    time.sleep(16)
    a1 = live.evaluate("[window.__sizeAsks, window.__healthAsks]")
    assert 1 <= a1[0] - a0[0] <= 3 and 1 <= a1[1] - a0[1] <= 3, (a0, a1)
    # both land: each switch comes by itself within one ask (by now every 15 s)
    live.evaluate(f"window.__health = {json.dumps(_payload())}; window.__answer = {json.dumps(_sizes())}")
    _comes_after_nothing(live, sid, "health")
    _comes_after_nothing(live, sid, "sizes")
    st = _state(live, sid)
    # in sight with nothing over it, a part with problems shows its Health by itself; Sizes waits to be pressed
    assert st["health"] == {"onTop": True, "pressed": True} and st["sizes"] == {"onTop": True, "pressed": False}, st
    _press(live, sid, "sizes")
    live.wait_for(f"window._vdbg['gstage:{sid}'].sizes().on", timeout=20, what="the Sizes view, pressed")
    on = _state(live, sid)
    assert on["sizes"]["pressed"] and not on["health"]["pressed"], on
    assert len(on["legends"]) == 1 and "1.18 mm – 2 mm" in on["legends"][0], on
    _shot(live, "v2fix_live_again_sizes_on.png")
    assert_clean(live, "a stage drawn again and hidden while it waits")


def test_a_clean_part_answered_before_its_reading_landed_gets_health_off_by_itself(live):
    # the edge health stored after Proceed, on a clean part: the switch comes, off
    sid = "live-clean"
    _watch(live, sid, health=None)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{sid}']", timeout=90, what="the FEA stage")
    live.wait_for("window.__confirmed", timeout=20, what="the stage to go on by itself")
    _soon(live, "window.__healthAsks >= 2", 12)
    live.evaluate(f"window.__health = {json.dumps(_clean())}")
    _comes_after_nothing(live, sid, "health")
    assert _state(live, sid)["health"] == {"onTop": True, "pressed": False}


def test_measured_after_proceed_the_stage_gets_its_thickness_switch_by_itself(live):
    # batch 2 in the same live order: the stage goes on by itself before the part is measured and the plan sized; the
    # rows come over the part; then the walls and the plan land - the Thickness and Sizes switches come by themselves
    # and Thickness paints when pressed. (The plan's offer line is not drawn here: a plan line settled at Proceed stays
    # settled - render/fea_form.followPlan - so after Proceed there is no offer line to point at.)
    from test_geometry_stage_offers import _with_offers
    from test_geometry_stage_thickness import _thickness
    sid = "live-walls"
    sizing = _check("sizing")
    del sizing["fea"]["measure"]                     # the measurement is still to come
    _watch(live, sid, health=_clean(), sizing=sizing, sized=_with_offers(_check()))
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{sid}']", timeout=90, what="the FEA stage")
    live.evaluate(f"window.__answer = {json.dumps(_sizes())}")
    live.wait_for("window.__confirmed", timeout=20, what="the stage to go on by itself")
    live.wait_for(f"document.getElementById('gstage-{sid}').classList.contains('iv-plain')", timeout=10,
                  what="the stage answered")
    _rows(live, sid)
    live.evaluate(f"window.__walls = {json.dumps(_thickness())}; window.__sized = true")
    _switch_by_itself(live, sid, "thickness")
    _switch_by_itself(live, sid, "sizes")
    st = _state(live, sid)
    assert st["sizes"] == {"onTop": True, "pressed": False} and st["parts"], st
    assert live.evaluate(f"window._vdbg['gstage:{sid}'].thickness().on") is False
    _press(live, sid, "thickness")
    live.wait_for(f"window._vdbg['gstage:{sid}'].thickness().on", timeout=20, what="Thickness on, pressed")
    on = _state(live, sid)
    assert not on["parts"] and len(on["legends"]) == 1 and "1.52 mm – 10 mm" in on["legends"][0], on
    _shot(live, "v2fix_live_order_thickness_on.png")
    _press(live, sid, "thickness")
    live.wait_for(f"!window._vdbg['gstage:{sid}'].thickness().on", timeout=10, what="Thickness off")
    assert _state(live, sid)["parts"], "the parts model is back"
    live.wait_for("window.__watchDone === true", timeout=10, what="the watch to stop once both landed")
    assert_clean(live, "Thickness after Proceed")


def _gaps(live, key: str, since: float) -> list:
    return live.evaluate(f"(() => {{ const a = window.{key}.filter((x) => x >= {since});"
                         " return a.slice(1).map((x, i) => (x - a[i]) / 1000); })()")


def test_a_view_the_route_has_nothing_for_is_asked_ever_more_slowly_and_never_given_up(live):
    # a part with no plan face by face, no edge health and no walls stored: the route answers 404 for good. The stage keeps
    # asking - every 5 s at first, then every 15 s (then every 30 s) - one small read, never a stream of them
    sid = "live-none"
    _watch(live, sid, health=None)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{sid}']", timeout=90, what="the FEA stage")
    live.evaluate("window.__sized = true")
    live.wait_for("window.__watchDone === true", timeout=30, what="the watch to stop after Proceed")
    since = live.evaluate("performance.now()")
    live.wait_for("window.__sizeAt.length >= 1 && window.__healthAt.length >= 1 && window.__thickAt.length >= 1", timeout=10, what="the first asks")
    for key in ("__sizeAt", "__healthAt", "__thickAt"):
        live.wait_for(f"(() => {{ const a = window.{key}.filter((x) => x >= {since});"
                      " return a.length >= 2 && a[a.length - 1] - a[a.length - 2] > 13000; })()",
                      timeout=75, what=f"{key}: asked every 15 s once nothing came three times")
        gaps = _gaps(live, key, since)
        assert gaps and min(gaps) >= 4.0, (key, gaps)                      # never faster than every 5 s
        assert all(b >= a - 1.0 for a, b in zip(gaps, gaps[1:])), (key, gaps)   # only ever slower
        assert gaps[-1] <= 17.0, (key, gaps)
    assert not live.evaluate(f"!!document.querySelector('#gstage-{sid} .vt-switch')"), "no switch over nothing"


# answers the routes never give, but a view must still never throw into the page with one: no faces' paint at all
# ({}), the faces' paint that will not decode (Sizes), the edges that will not decode (Health)
BROKEN = "@@@"
BAD_SIZES = {"points_b64": BROKEN, "tris_b64": BROKEN, "face_b64": BROKEN, "faces": [], "marks": []}
BAD_HEALTH = {"counts": {"open": 3}, "edges": {"points_b64": BROKEN, "lines_b64": BROKEN, "class_b64": BROKEN}}
ASKS = {"sizes": "__sizeAsks", "health": "__healthAsks", "thickness": "__thickAsks"}


def _nothing_there(live, sid: str, key: str, slot: str, bad) -> None:
    """`bad` answered for the view (`slot`: the stood-in answer): asked again, no switch, a clean page."""
    live.evaluate(f"window.{slot} = {json.dumps(bad)}")
    n = live.evaluate(f"window.{ASKS[key]}")
    slowest = max(_pace(live, sid)["steps"])           # two asks, at most at the slowest pace
    live.wait_for(f"window.{ASKS[key]} >= {n + 2}", timeout=2 * (slowest + LOAD_MARGIN_S), what=f"the {key} view asked again")
    sw = f"#gstage-{sid} .vt-switch[data-switch=\"{key}\"]"
    assert live.evaluate(f"!document.querySelector({json.dumps(sw)})"), f"no {key} switch over {bad}"
    assert_clean(live, f"a {key} answer that cannot be drawn")


def test_a_sizes_answer_that_cannot_be_drawn_is_nothing_there(live):
    sid = "bad-sizes"
    _watch(live, sid, health=_clean())
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{sid}']", timeout=90, what="the FEA stage")
    live.evaluate("window.__sized = true")
    _nothing_there(live, sid, "sizes", "__answer", {})
    _nothing_there(live, sid, "sizes", "__answer", BAD_SIZES)
    live.evaluate(f"window.__answer = {json.dumps(_sizes())}")
    _comes_after_nothing(live, sid, "sizes")
    assert_clean(live, "the Sizes view after answers that could not be drawn")


def test_a_health_answer_that_cannot_be_drawn_is_nothing_there(live):
    sid = "bad-health"
    _watch(live, sid, health=None)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{sid}']", timeout=90, what="the FEA stage")
    _nothing_there(live, sid, "health", "__health", {})
    _nothing_there(live, sid, "health", "__health", BAD_HEALTH)
    live.evaluate(f"window.__health = {json.dumps(_payload())}")
    _comes_after_nothing(live, sid, "health")
    assert_clean(live, "the Health view after answers that could not be drawn")


BAD_WALLS = {"points_b64": BROKEN, "tris_b64": BROKEN, "face_b64": BROKEN, "faces": [], "marks": [], "min_mm": 1, "max_mm": 2}


def test_a_thickness_answer_that_cannot_be_drawn_is_nothing_there(live):
    # the stand-in of tests/ui/test_face_pick_after_send answered {} for every /api/ route: Thickness threw into the
    # page (atob in vtk_load) - an answer the route never gives, and still never a page error
    from test_geometry_stage_thickness import _thickness
    sid = "bad-walls"
    _watch(live, sid, health=_clean(), sizing=_check(), sized=_check())
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{sid}']", timeout=90, what="the FEA stage")
    _nothing_there(live, sid, "thickness", "__walls", {})
    _nothing_there(live, sid, "thickness", "__walls", BAD_WALLS)
    live.evaluate(f"window.__walls = {json.dumps(_thickness())}")
    _comes_after_nothing(live, sid, "thickness")
    assert_clean(live, "the Thickness view after answers that could not be drawn")


def test_the_watch_poking_never_slows_the_asking(live):
    # the watch tells the stage the check each time it moves (a busy watch: many times); each tell asks at once, and
    # never makes a view slower - the pace says how long the view has been missing, not how busy the watch was
    sid = "pokes"
    keys = ("health", "sizes", "thickness")
    _watch(live, sid, health=None)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{sid}']", timeout=90, what="the FEA stage")
    told = json.dumps(dict(_check(), confirmed={"fea_mesh_as": ""}))
    before = {k: live.evaluate(f"window.{ASKS[k]}") for k in keys}
    for _ in range(12):
        live.evaluate(f"window.__stage.update({told})")
        time.sleep(0.25)
    for k in keys:
        assert live.evaluate(f"window.{ASKS[k]}") - before[k] >= 6, (k, "each tell asks at once")
    pace = _pace(live, sid)
    for k in keys:
        assert pace[k] == pace["steps"][0], (k, pace)           # not slower for all those tells
    # and the next ask by the view's own timer comes at that pace
    last = {k: live.evaluate(f"window.{ASKS[k]}") for k in keys}
    t0 = time.monotonic()
    for k in keys:
        live.wait_for(f"window.{ASKS[k]} > {last[k]}", timeout=pace["steps"][0] + LOAD_MARGIN_S,
                      what=f"the {k} view asked again by its own timer at the first pace")
    assert time.monotonic() - t0 <= pace["steps"][0] + LOAD_MARGIN_S
    assert_clean(live, "a busy watch")
