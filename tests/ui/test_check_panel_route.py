# Responsibility: Verify the geometry check opens on the stage of the analysis the user said - an FEA job never shows
# the flow form (fluid, far field, flow direction) - and that the cleaned-up flow panel keeps every control while it
# drops the summary lines, the direction question and the long notes.
# Boundaries: the page the user is served, with its own composer and stage; only the network is stood in for.
from __future__ import annotations

import json

import pytest
from conftest import assert_clean

pytestmark = pytest.mark.ui


def _skin() -> dict:
    from meshpipeline.cad.stl_io import _box_triangles
    from meshpipeline.render.viewer_pack import stl_response
    resp = stl_response({"skin": _box_triangles((0.0, 0.0, 0.0), (0.182, 0.182, 0.0254))}, {}, "m")
    resp.update(is_mesh=False, cell_count=0)
    return resp


#: the plate of the 5 Dec screenshot: 0.182 x 0.182 x 0.0254 m, drawn in metres, its file name as uploaded
PROPOSAL = {"part": "Abc 00000007 b33a step 000", "file": "abc_00000007_b33a_step_000.step",
            "input_kind": "solid-body", "flow": "external", "openings": [], "size_mm": [182.1, 182.0, 25.4],
            "seed_point_mm": None, "flow_axis": "+x", "flow_axis_guessed": True, "flow_axis_check": True,
            "reference_length_mm": 182.1, "extents": {"upstream": 5, "downstream": 10, "lateral": 5, "vertical": 5},
            "grounded": False, "unit": "m", "unit_basis": "file_declared", "scale_to_m": 1.0,
            "repair_auto_accept_allowed": False,
            "notes": ["The flow is proposed along +x: the part is longest along x. Please confirm it on the picture."],
            "setup_lines": [{"key": "flow_axis", "text": "Air flows along the 18.2 cm length (+x)", "source": "",
                             "check": True}, {"key": "grounded", "text": "In free air", "source": "", "check": False}],
            "setup_question": "Which way does the air flow: along the 18.2 cm length (x) or across it?",
            "flow_axis_choices": ["+x", "+y"]}

FEA = {"question": "Is this your part and are the units right?", "bodies": 1, "clean": True,
       "clean_summary": "watertight", "single_part_only": "", "can_proceed": True}


def _check(route: str) -> dict:
    out = {"status": "ready", "named": True, "skin": True, "pictures": [], "route": route, "proposal": PROPOSAL}
    if route == "fea":
        out["fea"] = FEA
    return out


def _watch(live, sid: str, routes: list[str], direct: bool = False) -> None:
    """The watch over a stood-in check whose route moves through `routes`, one poll each (the last one stays)."""
    live.evaluate("""(async () => {
      const SKIN = __SKIN__, CHECKS = __CHECKS__;
      const json = (v) => Promise.resolve(new Response(JSON.stringify(v), {status: 200, headers: {'Content-Type': 'application/json'}}));
      const real = window.fetch.bind(window);
      window.__polls = 0; window.__confirmed = null;
      window.fetch = (u, o) => {
        const url = String(u);
        if (url.includes('/geometry/__S__/check/skin')) return json(SKIN);
        if (url.includes('/geometry/__S__/check/confirm') && window.__stubConfirm) {
          window.__confirmed = JSON.parse(o.body);
          return json({ok: true, message: '✓ Confirmed: the part', next: {session_id: '__S__', reply: 'Here is the plan.',
                       choices: []}});
        }
        if (url.includes('/geometry/__S__/check')) {
          const c = CHECKS[Math.min(window.__polls, CHECKS.length - 1)]; window.__polls += 1; return json(c); }
        return real(u, o);
      };
      const { set } = await import('/static/js/core/state.js');
      set.sessionId('__S__');
      const C = await import('/static/js/shell/composer.js');
      C.enableInput();                   // as after an upload
      if (__DIRECT__) {
        // the screen's own panel, opened as it is when it needs an answer (the watch opens it going on by itself)
        const G = await import('/static/js/viewer/geometry_stage.js');
        G.openGeometryStage('__S__', CHECKS[CHECKS.length - 1], async () => ({}), {});
      } else C.watchGeometryCheck('__S__');
    })()""".replace("__SKIN__", json.dumps(_skin())).replace("__CHECKS__", json.dumps([_check(r) for r in routes]))
       .replace("__S__", sid).replace("__DIRECT__", "true" if direct else "false"), timeout=60)


def test_a_check_ready_before_the_purpose_is_said_waits_and_then_opens_as_fea(live):
    # the check was named before the user said what the mesh is for; the user then typed "fea": the stage must never
    # have opened as the flow form, and it opens as the FEA stage once the words settle it
    sid = "route-wait-fea"
    _watch(live, sid, ["", "", "fea"])
    live.wait_for(f"document.querySelector('#gstage-{sid}.fea-stage')", timeout=90, what="the FEA stage to open")
    out = live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{sid}');
      return {{flowForm: !!root.querySelector('.gc-flow, .gc-axis, .gc-extents'), polls: window.__polls}};
    }})()""")
    assert out["flowForm"] is False, out
    assert out["polls"] >= 3, out
    assert_clean(live, "the FEA stage after a late purpose")


def test_the_part_is_drawn_before_anything_is_said_with_the_chat_open_and_clicks_live(live):
    # RENDER FIRST (Areen, 10 Dec): the part is on screen the moment it is measured - no form, no Proceed, nothing
    # asked, the chat box not held - and a click on it is a face pick; the words then open the stage they asked for
    sid = "render-first"
    _watch(live, sid, ["", "", "", "", "fea"])
    live.wait_for(f"document.querySelector('#gstage-{sid}.part-view canvas')", timeout=90, what="the part to be drawn")
    out = live.evaluate(f"""(async () => {{
      const root = document.getElementById('gstage-{sid}');
      const C = await import('/static/js/shell/composer.js');
      const F = await import('/static/js/viewer/face_pick.js');
      return {{held: C.holdState().held, pickReady: F.ready(), panelShown: !!root.querySelector('.v-bar:not([hidden])'),
               proceed: !!root.querySelector('.gc-proceed, .fea-proceed'), text: root.innerText}};
    }})()""")
    assert out["held"] is False and out["pickReady"] is True, out
    assert out["panelShown"] is False and out["proceed"] is False, out
    live.wait_for(f"document.querySelector('#gstage-{sid}.fea-stage')", timeout=90, what="the FEA stage once said")
    assert not live.evaluate(f"!!document.querySelector('#gstage-{sid}.part-view')")
    assert_clean(live, "the part drawn first, then the FEA stage")


def test_the_route_screen_asks_nothing_it_goes_on_with_repair_and_mesh_and_the_chat_stays_open(live):
    # RENDER FIRST (Areen, 10 Dec): "FEA on this" opens the FEA screen - no "What should we do with your CAD?", no
    # Proceed to press, no "Finish on the panel": its defaults go on by themselves (repair + mesh) and the chat carries on
    # with the plan; "mesh as uploaded" / "repair only" typed later change it (agents/intake/approval.repair_goal_for)
    sid = "route-goes-on"
    live.evaluate("window.__stubConfirm = true")
    _watch(live, sid, ["", "", "fea"])
    live.wait_for("window.__confirmed !== null", timeout=90, what="the FEA screen to go on by itself")
    live.wait_for(f"document.querySelector('#gstage-{sid}.fea-stage.iv-plain')", timeout=30, what="the screen settled")
    out = live.evaluate(f"""(async () => {{
      const root = document.getElementById('gstage-{sid}');
      const C = await import('/static/js/shell/composer.js');
      const seen = (el) => !!el && el.offsetParent !== null;
      return {{held: C.holdState().held, input: document.getElementById('chat-input').disabled,
               hint: document.getElementById('chat-input').placeholder,
               repairShown: seen(root.querySelector('.rc-choice')), proceedShown: seen(root.querySelector('.gc-proceed')),
               tabShown: seen(root.querySelector('.fea-panel')), tab: (root.querySelector('.fea-panel') || {{}}).innerText || '',
               goal: window.__confirmed.repair_goal || '', chat: document.getElementById('cc').innerText}};
    }})()""")
    assert out["held"] is False and out["input"] is False and out["hint"] != "Finish on the panel →", out
    assert out["repairShown"] is False and out["proceedShown"] is False, out
    # INFO_TAB (Areen, 10 Dec): what was found on the part still shows beside it, as information - no question in it
    assert out["tabShown"] is True and "Clean" in out["tab"], out
    for q in ("What should we do with your CAD?", "Proceed", "Right part, right unit?"):
        assert q not in out["tab"], (q, out["tab"])
    assert out["goal"] in ("", "meshing"), out             # repair + mesh, the default, never asked
    assert "Here is the plan." in out["chat"], out
    live.evaluate("window.__stubConfirm = false")
    assert_clean(live, "the FEA screen going on by itself")


def test_an_open_flow_stage_turns_into_the_fea_stage_when_the_user_says_fea(live):
    # the flow stage was open and unconfirmed when the user typed "fea": the watch kept going, so the stage follows
    sid = "route-flow-to-fea"
    _watch(live, sid, ["flow", "flow", "flow", "fea"])
    live.wait_for(f"document.querySelector('#gstage-{sid}.fea-stage')", timeout=90,
                  what="the flow stage to be replaced by the FEA stage")
    flow_left = live.evaluate(f"!!document.querySelector('#gstage-{sid} .gc-flow')")
    assert flow_left is False
    assert_clean(live, "the flow stage turned to FEA")


def test_the_flow_panel_is_clean_and_keeps_every_control(live):
    sid = "panel-clean"
    _watch(live, sid, ["flow"], direct=True)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{sid}']", timeout=90, what="the geometry stage to open")
    out = live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{sid}');
      const panel = root.querySelector('.gc-panel');
      return {{title: panel.querySelector('.v-titlerow').textContent.trim(),
               file: panel.querySelector('.gc-file').textContent, size: panel.querySelector('.gc-size').textContent,
               text: panel.innerText,
               controls: ['.gc-kind', '.gc-unit', '.gc-flow', '.gc-axis', '.gc-ref', '.gc-ground', '.gc-proceed']
                 .filter(s => !panel.querySelector(s)),
               extents: [...panel.querySelectorAll('.gc-extents input[data-k]')].map(i => i.dataset.k),
               extentLabels: [...panel.querySelectorAll('.gc-extents label')].map(l => l.textContent.trim()),
               axisTag: (panel.querySelector('.gc-axis').parentElement.querySelector('.gc-guess') || {{}}).textContent,
               unitHint: panel.querySelector('.gc-unit-hint').textContent,
               repair: [...panel.querySelectorAll('.rc-choice input[type=radio]')].length,
               asIs: !!panel.querySelector('.rc-choice .rc-asis-box'),
               auto:!!panel.querySelector('.rc-auto'), hint: panel.querySelector('.gc-hint').textContent}};
    }})()""")
    assert out["title"] == "Geometry check", out
    assert out["file"] == "abc_00000007_b33a_step_000.step", out
    assert out["size"] == "182 × 182 × 25 mm", out
    assert out["controls"] == [], out
    assert out["extents"] == ["upstream", "downstream", "lateral", "vertical"], out
    assert out["extentLabels"] == ["ahead", "behind", "sides", "above"], out
    assert out["axisTag"] == "check", out
    assert out["unitHint"] == "file says metres", out
    # two repair cards plus main's "mesh my file as uploaded" box (#597), which is the old third card
    assert out["repair"] == 2 and out["asIs"] and out["hint"] == "", out
    for gone in ("what Hexera sees", "Air flows along", "In free air", "Which way does the air flow",
                 "The flow is proposed", "Turn the part", "a guess - check it", "the part would be",
                 "(skip review)", " m length"):
        assert gone not in out["text"], (gone, out["text"])
    assert_clean(live, "the cleaned check panel")
