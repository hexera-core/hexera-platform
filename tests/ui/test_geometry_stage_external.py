# Responsibility: Verify a body in a flow opens on the stage with the wind arrow and the far-field
# box, that the form's external answers redraw them, that proceeding sends the axis, the
# reference length, the margins and the ground flag - and that the reference length follows the
# flow axis the user turns to, unless they typed their own, on the stage and on the card alike.
# Boundaries: the skin payload is the one the worker stores; only the network is stood in for.
from __future__ import annotations

import json

import pytest
from conftest import assert_clean

pytestmark = pytest.mark.ui

SESSION = "stage-external"


def _skin() -> dict:
    from meshpipeline.cad.stl_io import _box_triangles
    from meshpipeline.render.viewer_pack import stl_response
    resp = stl_response({"skin": _box_triangles((0.0, 0.0, 0.0), (4.2, 1.8, 1.4))}, {}, "m")
    resp.update(is_mesh=False, cell_count=0)
    return resp


def _check() -> dict:
    return {"status": "ready", "named": True, "skin": True, "pictures": [], "proposal": {
        "part": "a car body", "input_kind": "solid-body", "flow": "external", "openings": [],
        "size_mm": [4200.0, 1800.0, 1400.0], "seed_point_mm": None, "notes": [],
        # a fraction on purpose: an untouched reference length is confirmed exactly as served
        "flow_axis": "+x", "flow_axis_guessed": True, "reference_length_mm": 4200.6,
        "extents": {"upstream": 5, "downstream": 10, "lateral": 5, "vertical": 5}, "grounded": True}}


def _open_stage(live, check: dict) -> None:
    live.evaluate("""(async () => {
      const SKIN = __SKIN__, CHECK = __CHECK__;
      const real = window.fetch.bind(window);
      window.fetch = (u, o) => String(u).includes('/geometry/__S__/check/skin')
        ? Promise.resolve(new Response(JSON.stringify(SKIN), {status: 200, headers: {'Content-Type': 'application/json'}}))
        : real(u, o);
      window.__confirmed = null;
      const { openGeometryStage } = await import('/static/js/viewer/geometry_stage.js');
      window.__stage = await openGeometryStage('__S__', CHECK,
        async (body) => { window.__confirmed = body; return {message: 'ok'}; },
        {anchorEl: document.getElementById('stage'), fallback: () => { window.__fellBack = true; }});
    })()""".replace("__SKIN__", json.dumps(_skin())).replace("__CHECK__", json.dumps(check))
       .replace("__S__", SESSION), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{SESSION}']", timeout=90,
                  what="the geometry stage to initialise")


def _proceed(live) -> dict:
    live.evaluate(f"""(() => {{ document.querySelector('#gstage-{SESSION} .gc-proceed').click(); }})()""")
    live.wait_for("window.__confirmed !== null", timeout=30, what="the confirmation to be sent")
    return live.evaluate("window.__confirmed")


def test_a_body_in_a_flow_shows_the_arrow_and_the_box_and_confirms_the_far_field(live):
    _open_stage(live, _check())

    opened = live.evaluate(f"""(() => {{
      const h = window._vdbg['gstage:{SESSION}'];
      const root = document.getElementById('gstage-{SESSION}');
      return {{pins: h.pins(), ext: h.external(), fellBack: !!window.__fellBack,
               intHidden: root.querySelector('.gc-int').hidden, extHidden: root.querySelector('.gc-ext').hidden,
               axis: root.querySelector('.gc-axis').value, guess: !!root.querySelector('.gc-guess'),
               ref: root.querySelector('.gc-ref').value, ground: root.querySelector('.gc-ground').checked}};
    }})()""")
    assert opened["fellBack"] is False and opened["pins"] == 0, opened
    assert opened["ext"]["arrow"] is True and opened["ext"]["box"] is True, opened
    assert opened["intHidden"] is True and opened["extHidden"] is False, opened
    assert opened["axis"] == "+x" and opened["guess"] is True and opened["ref"] == "4200.6" and opened["ground"] is True

    # turning the flow to -x is the same line: the length stands as served. Turning it on to -y
    # makes the reference length the part's length along y, and lifting the part off the ground
    # redraws the arrow and the box
    redrawn = live.evaluate(f"""(() => {{
      const h = window._vdbg['gstage:{SESSION}'];
      const root = document.getElementById('gstage-{SESSION}');
      const before = h.external().actors;
      const axis = root.querySelector('.gc-axis');
      axis.value = '-x'; axis.dispatchEvent(new Event('change', {{bubbles: true}}));
      const flipped = root.querySelector('.gc-ref').value;
      axis.value = '-y'; axis.dispatchEvent(new Event('change', {{bubbles: true}}));
      const turned = root.querySelector('.gc-ref').value;
      const g = root.querySelector('.gc-ground'); g.checked = false; g.dispatchEvent(new Event('change', {{bubbles: true}}));
      const up = root.querySelector('.gc-ext-upstream'); up.value = '3'; up.dispatchEvent(new Event('input', {{bubbles: true}}));
      const lat = root.querySelector('.gc-ext-lateral'); lat.value = ''; lat.dispatchEvent(new Event('input', {{bubbles: true}}));
      const top = root.querySelector('.gc-ext-vertical'); top.value = '0'; top.dispatchEvent(new Event('input', {{bubbles: true}}));
      return {{before, after: h.external().actors, ext: h.external(), flipped, turned}};
    }})()""")
    assert redrawn["before"] == 3 and redrawn["after"] == 2, redrawn     # the ground plate went with the flag
    assert redrawn["ext"]["arrow"] is True and redrawn["ext"]["box"] is True
    assert redrawn["flipped"] == "4200.6" and redrawn["turned"] == "1800", redrawn

    body = _proceed(live)
    assert body["flow"] == "external" and body["input_kind"] == "solid-body" and body["openings"] == []
    assert body["flow_axis"] == "-y" and body["reference_length_mm"] == 1800 and body["grounded"] is False
    assert body["reference_length_typed"] is False
    # a blank box keeps its default and a zero is held to half a length: never a zero margin
    assert body["extents"] == {"upstream": 3, "downstream": 10, "lateral": 5, "vertical": 0.5}
    # answered, the stage settles: the form goes, the part stays beside the conversation until the run starts
    live.wait_for(f"document.getElementById('gstage-{SESSION}').classList.contains('iv-plain')", timeout=10,
                  what="the stage to settle")
    assert_clean(live, "the external geometry stage")


def test_the_reference_length_follows_the_turned_axis_through_the_models_labels(live):
    """The demo gate: the NASA CRM read along +y got its 30.4 m span as the reference length, and
    the user's turn to +x kept it - a far field half the size. The length follows the axis, and
    the model's labels arriving afterwards (the form is drawn again) keep the user's axis and
    the length along it."""
    check = _check()
    check["proposal"].update(flow_axis="+y", reference_length_mm=1800.0)       # the wrong guess
    _open_stage(live, check)
    state = live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{SESSION}');
      const axis = root.querySelector('.gc-axis');
      axis.value = '+x'; axis.dispatchEvent(new Event('change', {{bubbles: true}}));
      const turned = root.querySelector('.gc-ref').value;
      // the model's labels land with its own guess: the user's axis and its length stand
      window.__stage.update({json.dumps(check)});
      const again = document.getElementById('gstage-{SESSION}');
      return {{turned, axis: again.querySelector('.gc-axis').value, ref: again.querySelector('.gc-ref').value}};
    }})()""")
    assert state == {"turned": "4200", "axis": "+x", "ref": "4200"}, state
    body = _proceed(live)
    assert body["flow_axis"] == "+x" and body["reference_length_mm"] == 4200 and body["reference_length_typed"] is False
    assert_clean(live, "the geometry stage with a turned axis")


def test_a_reference_length_the_user_typed_stays_theirs_when_the_axis_turns(live):
    _open_stage(live, _check())
    state = live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{SESSION}');
      const ref = root.querySelector('.gc-ref'); ref.value = '2700'; ref.dispatchEvent(new Event('input', {{bubbles: true}}));
      const axis = root.querySelector('.gc-axis'); axis.value = '+y'; axis.dispatchEvent(new Event('change', {{bubbles: true}}));
      const kept = ref.value;
      window.__stage.update({json.dumps(_check())});      // a re-draw keeps the typed length too
      return {{kept, redrawn: document.querySelector('#gstage-{SESSION} .gc-ref').value,
               axis: document.querySelector('#gstage-{SESSION} .gc-axis').value}};
    }})()""")
    assert state == {"kept": "2700", "redrawn": "2700", "axis": "+y"}, state
    body = _proceed(live)
    assert body["flow_axis"] == "+y" and body["reference_length_mm"] == 2700 and body["reference_length_typed"] is True


def test_a_reference_length_box_left_blank_is_the_length_along_the_flow(live):
    """Clearing a typed length hands the box back to the axis: it shows the part's length along
    the flow when the user leaves it, and a blank box is never confirmed as no length at all."""
    _open_stage(live, _check())
    state = live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{SESSION}');
      const ref = root.querySelector('.gc-ref');
      ref.value = '2700'; ref.dispatchEvent(new Event('input', {{bubbles: true}}));
      const axis = root.querySelector('.gc-axis'); axis.value = '+y'; axis.dispatchEvent(new Event('change', {{bubbles: true}}));
      ref.value = ''; ref.dispatchEvent(new Event('input', {{bubbles: true}}));
      const blank = ref.value;
      ref.dispatchEvent(new Event('change', {{bubbles: true}}));      // the user leaves the box
      return {{blank, left: ref.value}};
    }})()""")
    assert state == {"blank": "", "left": "1800"}, state
    body = _proceed(live)
    assert body["flow_axis"] == "+y" and body["reference_length_mm"] == 1800 and body["reference_length_typed"] is False


def test_switching_the_flow_swaps_the_table_for_the_far_field_on_the_card(live):
    # the card is the stage's fallback and shares the form: the same switch must work there
    check = _check(); check["proposal"]["flow"] = "internal"; check["skin"] = False
    live.evaluate("""(async () => {
      const CHECK = __CHECK__;
      const { Stage } = await import('/static/js/render/stage.js');
      Stage.geometryCheck(CHECK, async () => ({message: 'ok'}));
    })()""".replace("__CHECK__", json.dumps(check)), timeout=60)
    live.wait_for("!!document.querySelector('.gc-card')", timeout=30, what="the card to render")
    state = live.evaluate("""(() => {
      const card = document.querySelector('.gc-card');
      const before = {int: card.querySelector('.gc-int').hidden, ext: card.querySelector('.gc-ext').hidden};
      const flow = card.querySelector('.gc-flow'); flow.value = 'external'; flow.dispatchEvent(new Event('change', {bubbles: true}));
      return {before, after: {int: card.querySelector('.gc-int').hidden, ext: card.querySelector('.gc-ext').hidden}};
    })()""")
    assert state["before"] == {"int": False, "ext": True} and state["after"] == {"int": True, "ext": False}, state


def test_the_reference_length_follows_the_axis_on_the_card_and_through_its_redraw(live):
    check = _check(); check["skin"] = False
    check["proposal"].update(flow_axis="+y", reference_length_mm=1800.0)
    live.evaluate("""(async () => {
      const CHECK = __CHECK__;
      window.__confirmed = null;
      const { Stage } = await import('/static/js/render/stage.js');
      window.__Stage = Stage;
      Stage.geometryCheck(CHECK, async (body) => { window.__confirmed = body; return {message: 'ok'}; });
    })()""".replace("__CHECK__", json.dumps(check)), timeout=60)
    live.wait_for("!!document.querySelector('.gc-card')", timeout=30, what="the card to render")
    state = live.evaluate("""(() => {
      const card = () => document.querySelector('.gc-card');
      const axis = card().querySelector('.gc-axis');
      axis.value = '-x'; axis.dispatchEvent(new Event('change', {bubbles: true}));
      const turned = card().querySelector('.gc-ref').value;
      // the model's labels arrive and the card is drawn again from a fresh proposal
      window.__Stage.geometryCheck(__CHECK__, async (body) => { window.__confirmed = body; return {message: 'ok'}; });
      return {turned, axis: card().querySelector('.gc-axis').value, ref: card().querySelector('.gc-ref').value};
    })()""".replace("__CHECK__", json.dumps(check)))
    assert state == {"turned": "4200", "axis": "-x", "ref": "4200"}, state
    live.evaluate("document.querySelector('.gc-card .gc-proceed').click()")
    live.wait_for("window.__confirmed !== null", timeout=30, what="the card's confirmation")
    body = live.evaluate("window.__confirmed")
    assert body["flow_axis"] == "-x" and body["reference_length_mm"] == 4200 and body["reference_length_typed"] is False


def _unsure_check() -> dict:
    """The Windsor body with nothing typed (SETUP-5): the length is proposed, not asserted - one
    question with two picks, the far field said with its numbers."""
    check = _check()
    check["proposal"].update(
        flow_axis="+x", flow_axis_check=True, grounded=False, reference_length_mm=4200.0,
        setup_question="Which way does the air flow: along the 4.2 m length (x) or across it, along the 1.8 m width (y)?",
        flow_axis_choices=["+x", "+y"],
        setup_lines=[
            {"key": "flow_axis", "text": "Air flows along the 4.2 m length (+x)", "source": "a guess - please check", "check": True},
            {"key": "grounded", "text": "In free air", "source": "measured: nothing under it", "check": False},
            {"key": "extents", "text": "Far field: 5 lengths ahead, 10 behind, 5 to each side, 5 above and below",
             "source": "our default: room for the wake behind", "check": False}])
    return check


def test_the_setup_is_said_in_plain_lines_and_one_pick_answers_the_question(live):
    _open_stage(live, _unsure_check())
    state = live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{SESSION}');
      const lines = [...root.querySelectorAll('.gc-setup-line')].map(l => l.textContent.trim());
      const ask = root.querySelector('.gc-ask');
      const picks = [...root.querySelectorAll('.gc-pick-axis')].map(b => b.textContent.trim());
      const shown = {{lines, ask: ask.textContent.trim(), askHidden: ask.hidden, picks}};
      root.querySelector('.gc-pick-axis[data-axis="+y"]').click();
      return {{shown, axis: root.querySelector('.gc-axis').value, ref: root.querySelector('.gc-ref').value,
               askHidden: ask.hidden, line: root.querySelector('.gc-setup-line[data-k="flow_axis"]').textContent.trim(),
               box: window._vdbg['gstage:{SESSION}'].external().box}};
    }})()""")
    shown = state["shown"]
    assert shown["lines"] == ["Air flows along the 4.2 m length (+x) please check", "In free air measured",
                              "Far field: 5 lengths ahead, 10 behind, 5 to each side, 5 above and below our default"], shown
    assert shown["ask"].startswith("Which way does the air flow") and shown["askHidden"] is False
    assert shown["picks"] == ["along the length (+x)", "across it (+y)"]
    # the pick turns the select: the reference length follows it, the question goes, the line is the user's
    assert state["axis"] == "+y" and state["ref"] == "1800" and state["askHidden"] is True, state
    assert state["line"] == "Air flows along +y your choice" and state["box"] is True
    body = _proceed(live)
    assert body["flow_axis"] == "+y" and body["reference_length_mm"] == 1800 and body["reference_length_typed"] is False
    assert_clean(live, "the external set-up lines")


def test_the_plan_card_says_each_boundary_once_in_plain_words(live):
    # the Windsor plan card read "wall wall / farfield farfield": one row now, a patch named after its role said once
    rows = live.evaluate("""(async () => {
      const { Stage } = await import('/static/js/render/stage.js');
      Stage.mount();
      Stage.brief({purpose: 'cfd', engine: 'bodyfit', boundary_assignments: [
        {name: 'wall', role: 'wall'}, {name: 'ground', role: 'wall'}, {name: 'farfield', role: 'farfield'}]}, async () => {});
      return [...document.querySelectorAll('.rc-row')].map(r => [r.querySelector('.rc-k').textContent, r.querySelector('.rc-v').textContent]);
    })()""", timeout=60)
    bounds = [v for k, v in rows if k == "Boundaries"]
    assert bounds == ["wall, ground (wall), far field"], rows
    assert not any(k in ("wall", "farfield", "ground") for k, _ in rows), rows


DOUBT = ("You called it a reducer, but both ends are 96 mm across, so this file has no change of size. It will be "
         "meshed as it is; upload the reducer if that is the part you meant.")
FITTING = ("The flow region includes the sockets at each end and no straight pipe before or after; add pipe lengths "
           "in CAD if you want the fitting's own loss.")


def test_the_internal_card_says_its_doubt_its_question_and_what_the_region_leaves_out(live):
    """s09 tee and s10 "reducer" (3 Dec): the check's doubt, the way the fluid goes when it is a guess, and the
    fitting's missing pipe are each one line on the card; setting a role answers the question."""
    check = _check(); check["skin"] = False
    check["proposal"].update(flow="internal", input_kind="fluid-domain", part_doubt=DOUBT, fitting_note=FITTING,
                             roles_question="Which way does the fluid go? We guessed in at inlet, out at outlet. "
                                            "Change the roles below if it runs another way.",
                             openings=[{"id": 1, "name": "inlet", "role": "inlet", "shape": "circle", "diameter_mm": 96,
                                        "centroid_mm": [0, 0, 0], "confidence": 0.85,
                                        "role_reason": {"guess": True, "reason": "a guess"}},
                                       {"id": 2, "name": "outlet", "role": "outlet", "shape": "circle", "diameter_mm": 96,
                                        "centroid_mm": [1000, 0, 0], "confidence": 0.85}])
    live.evaluate("""(async () => {
      const { Stage } = await import('/static/js/render/stage.js');
      Stage.geometryCheck(__CHECK__, async () => ({message: 'ok'}));
    })()""".replace("__CHECK__", json.dumps(check)), timeout=60)
    live.wait_for("!!document.querySelector('.gc-card')", timeout=30, what="the card to render")
    state = live.evaluate("""(() => {
      const card = document.querySelector('.gc-card');
      const t = (s) => (card.querySelector(s) || {}).textContent || '';
      const shown = {doubt: t('.gc-doubt'), ask: t('.gc-roles-ask'), fitting: t('.gc-fitting')};
      const role = card.querySelector('tr[data-id="2"] .gc-role');
      role.value = 'inlet'; role.dispatchEvent(new Event('change', {bubbles: true}));
      return {shown, askHidden: card.querySelector('.gc-roles-ask').hidden};
    })()""")
    assert state["shown"]["doubt"] == DOUBT and state["shown"]["fitting"] == FITTING, state
    assert state["shown"]["ask"].startswith("Which way does the fluid go?") and state["askHidden"] is True, state


def test_the_plan_card_carries_what_the_check_told(live):
    rows = live.evaluate("""(async () => {
      const { Stage } = await import('/static/js/render/stage.js');
      Stage.mount();
      Stage.brief({purpose: 'internal_cfd', engine: 'snappy', check_said: [__DOUBT__],
                   boundary_assignments: [{name: 'inlet', role: 'inlet'}, {name: 'outlet_1', role: 'outlet'}]}, async () => {});
      return [...document.querySelectorAll('.rc-row')].map(r => [r.querySelector('.rc-k').textContent, r.querySelector('.rc-v').textContent]);
    })()""".replace("__DOUBT__", json.dumps(DOUBT)), timeout=60)
    assert ["From the check", DOUBT] in rows, rows
    assert ["Boundaries", "inlet, outlet_1 (outlet)"] in rows, rows
