# Responsibility: Verify D1-ui with INFO-ONLY (17 Dec): a words-opened flow screen whose naming runs past its grace
# goes on by itself with the measured part - there is no Proceed on it to show - and the names, when they land, reach
# the server as an amendment, never a second confirm.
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
          const body = JSON.parse(o.body);
          if (body.amend) { (window.__amends = window.__amends || []).push(body); return json({ok: true, amended: true}); }
          window.__confirms += 1; window.__confirmed = body;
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
      const box = document.getElementById('gstage-{session}');
      return {{autoGo: !!box && box.classList.contains('info-tab'),
               proceed: !!box && !!box.querySelector('.gc-proceed, .gc-actions'), confirms: window.__confirms}};
    }})()""")


def _reset(live) -> None:
    live.evaluate("(async () => { const c = await import('/static/js/shell/composer.js'); c.setNamingGrace(null); })()")


def test_a_long_naming_goes_on_by_itself_and_the_names_land_as_an_amendment(live):
    session = "grace-auto"
    _open(live, session)
    try:
        # within the grace: nothing to press and nothing confirmed on the measured part
        first = _screen(live, session)
        assert first == {"autoGo": True, "proceed": False, "confirms": 0}, first
        # past the grace, the naming still running: it goes on by itself, once, with the measured part
        live.wait_for("window.__confirms >= 1", timeout=30, what="the screen to go on by itself past the grace")
        assert live.evaluate("window.__confirmed.unit") == "m"
        assert live.evaluate("window.__confirmed.part") == ""
        # the naming lands: its names go as an amendment, never a second confirm
        live.evaluate("window.__named = true")
        live.wait_for("(window.__amends || []).some((b) => b.part === 'hull')", timeout=30,
                      what="the names to be sent as an amendment")
        time.sleep(5)           # two polls past the naming
        assert live.evaluate("window.__confirms") == 1
        assert _screen(live, session)["proceed"] is False
        assert_clean(live, "a naming past its grace, then landing")
    finally:
        _reset(live)
