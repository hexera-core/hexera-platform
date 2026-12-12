# Responsibility: Verify D1-ui - a words-opened flow screen whose naming runs past its grace SHOWS Proceed (he can go on
# now with the measured part) while still going on by itself when the naming lands; and a press during the naming
# confirms once, with no second confirm when the naming lands.
# Boundaries: the page's own wiring (shell/composer.js watchGeometryCheck, viewer/geometry_stage.js); only the network
# is stood in for, and the grace is shortened through the composer's ui hook.
from __future__ import annotations

import json
import time

import pytest
from conftest import assert_clean

pytestmark = pytest.mark.ui


def _skin() -> dict:
    from meshpipeline.cad.stl_io import _box_triangles
    from meshpipeline.render.viewer_pack import stl_response
    resp = stl_response({"skin": _box_triangles((0.0, 0.0, 0.0), (4.8, 1.9, 1.35))}, {}, "m")
    resp.update(is_mesh=False, cell_count=0)
    return resp


def _check() -> dict:
    # an external-flow part whose unit is the file's own: nothing on it needs the user, so the screen goes on by itself
    return {"status": "scouted", "named": False, "skin": True, "pictures": [], "route": "cfd",
            "proposal": {"part": "", "input_kind": "solid-body", "flow": "external",
                         "size_mm": [4800.0, 1900.0, 1350.0], "notes": [], "openings": [],
                         "flow_axis": "+x", "reference_length_mm": 4800.0, "grounded": False,
                         "extents": {"upstream": 5, "downstream": 10, "lateral": 3, "vertical": 4},
                         "scale_to_m": 1.0, "unit": "m", "unit_basis": "file"}}


def _declaration() -> str:
    from meshpipeline.api.v1.geometry import ConfirmIn
    from meshpipeline.application.geometry_confirmation import confirmation_message
    return confirmation_message(ConfirmIn(
        input_kind="solid-body", flow="external", unit="m", part="hull", flow_axis="+x",
        extents={"upstream": 5, "downstream": 10, "lateral": 3, "vertical": 4}, grounded=False,
        size_mm=[4800, 1900, 1350], reference_length_mm=4800))


def _open(live, session: str) -> None:
    live.evaluate("""(async () => {
      const json = (x) => Promise.resolve(new Response(JSON.stringify(x),
        {status: 200, headers: {'Content-Type': 'application/json'}}));
      const SKIN = __SKIN__, SCOUTED = __CHECK__;
      window.__named = false; window.__confirms = 0; window.__confirmed = null;
      const real = window.fetch.bind(window);
      window.fetch = (u, o) => {
        const s = String(u);
        if (s.includes('/geometry/__S__/check/skin')) return json(SKIN);
        if (s.includes('/geometry/__S__/check/confirm')) {
          window.__confirms += 1; window.__confirmed = JSON.parse(o.body);
          return json({ok: true, message: __DECL__, continued_with: 'I confirmed the geometry check. Go on.',
                       next: {session_id: '__S__', reply: 'What speed is the boat going?', choices: []}});
        }
        if (s.endsWith('/geometry/__S__/check')) {
          const d = window.__named
            ? {...SCOUTED, status: 'ready', named: true, proposal: {...SCOUTED.proposal, part: 'hull'}} : SCOUTED;
          return json(window.__confirmed ? {...d, confirmed: {}} : d);
        }
        if (s.includes('/api/v1/chat/message')) return json({session_id: '__S__', reply: 'ok'});
        return real(u, o);
      };
      const st = await import('/static/js/core/state.js');
      st.set.sessionId('__S__');
      const c = await import('/static/js/shell/composer.js');
      c.setNamingGrace(1000);
      c.enableInput();
      window.__watch = c.watchGeometryCheck('__S__');
    })()""".replace("__SKIN__", json.dumps(_skin())).replace("__CHECK__", json.dumps(_check()))
       .replace("__DECL__", json.dumps(_declaration())).replace("__S__", session), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{session}']", timeout=90, what="the stage to open")


def _screen(live, session: str) -> dict:
    return live.evaluate(f"""(() => {{
      const box = document.getElementById('gstage-{session}'), acts = box && box.querySelector('.gc-actions');
      return {{autoGo: !!box && box.classList.contains('auto-go'), shown: !!box && box.classList.contains('go-shown'),
               visible: !!acts && getComputedStyle(acts).display !== 'none', confirms: window.__confirms}};
    }})()""")


def _reset(live) -> None:
    live.evaluate("(async () => { const c = await import('/static/js/shell/composer.js'); c.setNamingGrace(null); })()")


def test_a_long_naming_shows_proceed_and_the_screen_still_goes_on_by_itself_when_it_lands(live):
    session = "grace-auto"
    _open(live, session)
    try:
        # within the grace: the panel asks nothing (Proceed hidden), and nothing is confirmed on the measured part
        first = _screen(live, session)
        assert first["autoGo"] is True and first["confirms"] == 0, first
        # past the grace, the naming still running: Proceed SHOWS, and the screen still means to go on by itself
        live.wait_for(f"document.getElementById('gstage-{session}').classList.contains('go-shown')", timeout=20,
                      what="Proceed to show past the grace")
        past = _screen(live, session)
        assert past["visible"] is True and past["autoGo"] is True and past["confirms"] == 0, past
        # the naming lands: the screen confirms by itself, once
        live.evaluate("window.__named = true")
        live.wait_for("window.__confirms >= 1", timeout=30, what="the screen to confirm by itself")
        time.sleep(7)
        assert live.evaluate("window.__confirms") == 1
        assert live.evaluate("window.__confirmed.unit") == "m"
        assert_clean(live, "a naming past its grace, then landing")
    finally:
        _reset(live)


def test_a_press_during_the_naming_confirms_once_and_the_naming_landing_adds_no_second_confirm(live):
    session = "grace-press"
    _open(live, session)
    try:
        live.wait_for(f"document.getElementById('gstage-{session}').classList.contains('go-shown')", timeout=20,
                      what="Proceed to show past the grace")
        live.evaluate(f"document.querySelector('#gstage-{session} .gc-proceed').click()")
        live.wait_for("window.__confirms === 1", timeout=30, what="the press to confirm at once")
        live.evaluate("window.__named = true")
        time.sleep(7)           # two polls past the naming
        assert live.evaluate("window.__confirms") == 1
        assert_clean(live, "a press during the naming")
    finally:
        _reset(live)
