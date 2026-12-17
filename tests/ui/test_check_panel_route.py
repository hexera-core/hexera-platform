# Responsibility: Verify the geometry check opens on the stage of the analysis the user said - an FEA job never shows
# the flow form (fluid, far field, flow direction) - and that the cleaned-up flow panel is read-only (INFO-ONLY,
# 17 Dec): every fact as text, no control, and none of the summary lines, the direction question or the long notes.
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
        // THE TURN AFTER THE CONFIRM GAVE NOTHING (window.__lostTurns: how many tries stay empty): the confirm lands
        // with no next turn, and each later send of the continue words is counted
        if (url.includes('/chat/message') && window.__lostTurns !== undefined) {
          window.__continues = (window.__continues || []).concat([JSON.parse(o.body).content]);
          window.__lostTurns -= 1;
          if (window.__lostTurns >= 0) return json({session_id: "__S__", reply: "", choices: []});
          return json({session_id: '__S__', reply: 'Here is the plan, at last.', choices: []});
        }
        if (url.includes('/geometry/__S__/check/confirm') && window.__lostTurns !== undefined) {
          window.__confirmed = JSON.parse(o.body);
          window.__markDuring = !!document.querySelector('#cc .im-pending .tk-mark');
          // THE REQUEST DIES AFTER THE CONFIRMATION WAS KEPT (the turn ran past the server's request limit)
          if (window.__confirmDies) return Promise.resolve(new Response('{"detail":"Service Unavailable"}', {status: 503}));
          return json({ok: true, message: '✓ Confirmed: the part', continued_with: 'x', next: null});
        }
        if (url.includes('/geometry/__S__/check/confirm') && window.__stubConfirm) {
          window.__confirmed = JSON.parse(o.body);
          return json({ok: true, message: '✓ Confirmed: the part', next: {session_id: '__S__', reply: 'Here is the plan.',
                       choices: []}});
        }
        if (url.includes('/geometry/__S__/check')) {
          const c = CHECKS[Math.min(window.__polls, CHECKS.length - 1)]; window.__polls += 1;
          if (window.__confirmDies && window.__confirmed !== null) return json({...c, confirmed: {message: '✓ Confirmed: the part, kept'}});
          return json(c); }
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


def test_the_flow_panel_is_clean_keeps_its_setup_and_has_no_proceed(live):
    sid = "panel-clean"
    _watch(live, sid, ["flow"], direct=True)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{sid}']", timeout=90, what="the geometry stage to open")
    out = live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{sid}');
      const panel = root.querySelector('.gc-panel');
      const t = (s) => (panel.querySelector(s) || {{}}).textContent;
      return {{title: panel.querySelector('.v-titlerow').textContent.trim(),
               file: t('.gc-file'), size: t('.gc-size'), text: panel.innerText,
               controls: [...panel.querySelectorAll('input,select,textarea,button:not([aria-expanded]),[role=radio],[role=switch]')]
                 .map(e => e.className || e.tagName),
               keys: [...panel.querySelectorAll('.rc-k')].map(k => k.textContent.trim()).filter(Boolean),
               extents: [...panel.querySelectorAll('.gc-extents input')].map((i) => i.dataset.k + ' ' + i.value).join(' · '), axis: (root.querySelector('.gc-axis') || {{}}).value,
               axisTag: (panel.querySelector('.gc-axis').parentElement.querySelector('.gc-guess') || {{}}).textContent,
               unit: t('.gc-unit-v'), unitHint: t('.gc-unit-hint'),
               repair: !!panel.querySelector('.rc-choice'), hint: t('.gc-hint')}};
    }})()""")
    assert out["title"] == "Geometry check", out
    assert out["file"] == "abc_00000007_b33a_step_000.step", out
    assert out["size"] == "182 × 182 × 25 mm", out
    assert not [c for c in out["controls"] if "proceed" in c or "rc-go" in c], out
    for k in ("File", "Unit", "Flow", "Flow along", "Ref. length", "Far field", "On the ground"):
        assert k in out["keys"], (k, out["keys"])
    assert out["extents"] == "upstream 5 · downstream 10 · lateral 5 · vertical 5", out
    assert out["axis"] == "+x" and out["axisTag"] == "check", out
    assert out["unit"] == "metres" and out["unitHint"] == "stated by the file", out
    assert out["repair"] is False and out["hint"] == "", out
    for gone in ("what Hexera sees", "Air flows along", "In free air", "Which way does the air flow",
                 "The flow is proposed", "Turn the part", "a guess - check it", "the part would be",
                 "(skip review)", " m length", "Proceed"):
        assert gone not in out["text"], (gone, out["text"])
    assert_clean(live, "the cleaned check panel")


def _lost_turn(live, sid: str, lost: int) -> dict:
    live.evaluate(f"window.__lostTurns = {lost}; window.__continues = []")
    live.evaluate("""(async () => { (await import('/static/js/shell/composer.js')).setPickupWaits([150, 150, 150]); })()""")
    _watch(live, sid, ["", "", "external"])
    live.wait_for("window.__confirmed !== null", timeout=90, what="the flow screen to go on by itself")
    during = live.evaluate("""(() => ({mark: !!document.querySelector('#cc .im-pending .tk-mark')}))()""")
    live.wait_for("!document.querySelector('#cc .im-pending') && /plan/.test(document.getElementById('cc').innerText)",
                  timeout=30, what="the chat to say the way on")
    out = live.evaluate("""(() => ({chat: document.getElementById('cc').innerText, sent: window.__continues,
                                    markDuringConfirm: window.__markDuring,
                                    input: document.getElementById('chat-input').disabled}))()""")
    out["during"] = during
    return out


def test_a_confirm_whose_next_turn_was_lost_asks_for_it_again_and_the_plan_comes(live):
    # dev, 12 Dec (a 32 m yacht, "external CFD"): the screen went on by itself, the confirmation landed in 1.6 s, and
    # nothing came after it - no plan, no question, no Proceed - until the user typed again. The turn is asked again.
    from meshpipeline.application.geometry_hold import CONTINUE_TEXT
    out = _lost_turn(live, "lost-turn-comes", lost=1)
    assert out["markDuringConfirm"] is True, out                      # the working mark stood while it confirmed
    assert out["sent"] == [CONTINUE_TEXT, CONTINUE_TEXT], out          # one try failed, the second brought the plan
    assert "Here is the plan, at last." in out["chat"] and "did not come back" not in out["chat"], out
    assert out["input"] is False, out
    assert_clean(live, "a lost turn after the confirm, asked again")


def test_a_confirm_whose_next_turn_never_comes_says_so_with_the_way_on(live):
    out = _lost_turn(live, "lost-turn-never", lost=9)
    assert len(out["sent"]) == 3, out                                  # three tries, then it stops asking
    assert "Your part is confirmed, but the plan did not come back. Type go to carry on." in out["chat"], out
    assert out["input"] is False, out                                  # the chat is open: "go" is the way on
    assert_clean(live, "a lost turn after the confirm, never answered")


def test_a_confirm_request_that_dies_after_the_confirmation_landed_still_brings_the_plan(live):
    # the same yacht, reproduced: the confirmation was kept at once, the request carrying the next turn stayed open
    # 300 s and came back 503 - "Could not confirm" on a panel that had already gone, so the user saw nothing
    live.evaluate("window.__confirmDies = true")
    out = _lost_turn(live, "confirm-request-dies", lost=0)
    assert "✓ Confirmed: the part, kept" in out["chat"], out            # what the server holds is said
    assert "Here is the plan, at last." in out["chat"] and "Could not confirm" not in out["chat"], out
    assert len(out["sent"]) == 1 and out["input"] is False, out
    assert_clean(live, "a confirm request that died after the confirmation landed")
