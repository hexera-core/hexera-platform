# Responsibility: Verify a body in a flow opens on the stage with the wind arrow and the far-field
# box, its far field shown read-only (INFO-ONLY, 17 Dec: the panel holds no control), that it
# sends the axis, the reference length, the margins and the ground flag on by itself - and that a
# change the chat's words make (the served proposal moving) redraws them and is sent again; on the
# stage and on the card alike.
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
    return {"status": "ready", "named": True, "skin": True, "pictures": [], "go": True, "proposal": {
        "part": "a car body", "input_kind": "solid-body", "flow": "external", "openings": [],
        "size_mm": [4200.0, 1800.0, 1400.0], "seed_point_mm": None, "notes": [],
        # a fraction on purpose: an untouched reference length is confirmed exactly as served
        "flow_axis": "+x", "flow_axis_guessed": True, "reference_length_mm": 4200.6,
        "extents": {"upstream": 5, "downstream": 10, "lateral": 5, "vertical": 5}, "grounded": True}}


CONTROLS = ("input,select,textarea,button:not([aria-expanded]),[contenteditable=true],"
            "[role=radio],[role=switch],[role=checkbox]")


def _open_stage(live, check: dict) -> None:
    live.evaluate("""(async () => {
      const SKIN = __SKIN__, CHECK = __CHECK__;
      const real = window.fetch.bind(window);
      window.fetch = (u, o) => String(u).includes('/geometry/__S__/check/skin')
        ? Promise.resolve(new Response(JSON.stringify(SKIN), {status: 200, headers: {'Content-Type': 'application/json'}}))
        : real(u, o);
      window.__confirmed = null; window.__amended = [];
      const { openGeometryStage } = await import('/static/js/viewer/geometry_stage.js');
      window.__stage = await openGeometryStage('__S__', CHECK,
        async (body) => { window.__confirmed = body; return {message: 'ok'}; },
        {anchorEl: document.getElementById('stage'), amendMs: 0,
         amend: async (_s, body) => { window.__amended.push(body); return {ok: true}; }});
    })()""".replace("__SKIN__", json.dumps(_skin())).replace("__CHECK__", json.dumps(check))
       .replace("__S__", SESSION), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{SESSION}']", timeout=90,
                  what="the geometry stage to initialise")


def _sent(live) -> dict:
    live.wait_for("window.__confirmed !== null", timeout=30, what="the facts to be sent on by themselves")
    return live.evaluate("window.__confirmed")


def test_a_body_in_a_flow_shows_the_arrow_and_the_box_and_sends_the_far_field_by_itself(live):
    _open_stage(live, _check())

    opened = live.evaluate(f"""(() => {{
      const h = window._vdbg['gstage:{SESSION}'];
      const root = document.getElementById('gstage-{SESSION}');
      const t = (s) => (root.querySelector(s) || {{}}).textContent;
      return {{pins: h.pins(), ext: h.external(), fellBack: !!window.__fellBack,
               intHidden: root.querySelector('.gc-int').hidden, extHidden: root.querySelector('.gc-ext').hidden,
               axis: (root.querySelector('.gc-axis') || {{}}).value, guess: !!root.querySelector('.gc-guess'), ref: (root.querySelector('.gc-ref') || {{}}).value,
               far: [...root.querySelectorAll('.gc-extents label')].map((l) => l.textContent.trim() + ' ' + l.querySelector('input').value).join(' · '), text: root.querySelector('.gc-panel').innerText,
               controls: [...root.querySelectorAll('.gc-panel :is({CONTROLS})')].map(e => e.className || e.tagName)}};
    }})()""")
    assert opened["fellBack"] is False and opened["pins"] == 0 and not [c for c in opened["controls"] if "proceed" in c or "rc-go" in c], opened
    assert opened["ext"]["arrow"] is True and opened["ext"]["box"] is True, opened
    assert opened["intHidden"] is True and opened["extHidden"] is False, opened
    assert opened["axis"] == "+x" and opened["guess"] is True and opened["ref"] == "4200.6", opened
    assert opened["far"] == "ahead 5 · behind 10 · sides 5 · above 5" and "On the ground" in opened["text"], opened

    # nothing to press: what the check proposed is sent as it was served
    body = _sent(live)
    assert body["flow"] == "external" and body["input_kind"] == "solid-body" and body["openings"] == []
    assert body["flow_axis"] == "+x" and body["reference_length_mm"] == 4200.6 and body["grounded"] is True
    assert body["reference_length_typed"] is False
    assert body["extents"] == {"upstream": 5, "downstream": 10, "lateral": 5, "vertical": 5}
    live.wait_for(f"document.getElementById('gstage-{SESSION}').classList.contains('iv-plain')", timeout=10,
                  what="the stage to settle")

    # THE CHAT'S WORDS MOVED IT ("the air comes from the side, and it's not on the ground"): the served proposal
    # carries the new axis, its length and the ground flag - the panel, the arrow and the box follow, and the
    # answer is sent again as an amendment
    moved = _check()
    moved["proposal"].update(flow_axis="-y", flow_axis_guessed=False, reference_length_mm=1800.0, grounded=False)
    redrawn = live.evaluate(f"""(() => {{
      const h = window._vdbg['gstage:{SESSION}'];
      const before = h.external().actors;
      window.__stage.update({json.dumps(moved)});
      const root = document.getElementById('gstage-{SESSION}');
      return {{before, after: h.external().actors, ext: h.external(),
               axis: root.querySelector('.gc-axis').value, ref: root.querySelector('.gc-ref').value}};
    }})()""")
    assert redrawn["before"] == 3 and redrawn["after"] == 2, redrawn     # the ground plate went with the flag
    assert redrawn["ext"]["arrow"] is True and redrawn["ext"]["box"] is True
    assert redrawn["axis"] == "-y" and redrawn["ref"] == "1800", redrawn
    live.wait_for("window.__amended.length > 0", timeout=10, what="the change to be sent again")
    again = live.evaluate("window.__amended[window.__amended.length - 1]")
    assert again["flow_axis"] == "-y" and again["reference_length_mm"] == 1800 and again["grounded"] is False, again
    assert_clean(live, "the external geometry stage")


@pytest.mark.parametrize("axis", ["-x", "+z"])
def test_the_flow_arrow_stands_ahead_of_the_part_and_points_along_the_flow(live, axis):
    """Y3 (dev, 11 Dec, the yacht as external CFD): the arrow was drawn through the middle of the part, so only its
    ends showed - four red lines out of the stern and one through the bow, read as marks. It is one arrow ahead of
    the face the flow meets first, clear of the part's box, from tail to tip along the chosen axis."""
    check = _check()
    check["proposal"].update(flow_axis=axis, flow_axis_guessed=False)
    _open_stage(live, check)
    got = live.evaluate(f"""(() => {{
      const h = window._vdbg['gstage:{SESSION}'];
      return h.external();
    }})()""")
    pts, b = got["arrowPts"], got["partBounds"]
    assert got["arrow"] is True and pts and len(pts) == 12, got          # a shaft and a two-line head: 4 points
    points = [pts[i:i + 3] for i in range(0, len(pts), 3)]
    k, sign = "xyz".index(axis[1]), (-1 if axis[0] == "-" else 1)
    face = b[2 * k] if sign > 0 else b[2 * k + 1]
    for q in points:
        assert not all(b[2 * i] <= q[i] <= b[2 * i + 1] for i in range(3)), (q, b)       # never inside the part's box
        assert (face - q[k]) * sign > 0, (q, face)                                      # ahead of the face it meets
    tail, tip = points[0], points[1]
    along = [tip[i] - tail[i] for i in range(3)]
    assert along[k] * sign > 0 and all(abs(along[i]) < 1e-9 for i in range(3) if i != k), along
    size = max(b[1] - b[0], b[3] - b[2], b[5] - b[4])
    assert 0.05 * size < abs(along[k]) < size, (along, size)                           # sized from the part's box
    assert_clean(live, "the flow arrow ahead of the part")


@pytest.mark.parametrize("axis", ["-x", "+x", "+z"])
def test_the_camera_frames_the_part_and_the_whole_arrow(live, axis):
    """N4 (dev, 12 Dec, the yacht as external CFD): the arrow sat ahead of the bow, but its tail was cut off by the
    viewer's right edge - the camera framed the part only. The framed box holds the part and every arrow point, and
    each arrow point is drawn inside the canvas."""
    check = _check()
    check["proposal"].update(flow_axis=axis, flow_axis_guessed=False)
    _open_stage(live, check)
    got = live.evaluate(f"""(() => {{
      const h = window._vdbg['gstage:{SESSION}'];
      h.iso();
      const ex = h.external(), pts = ex.arrowPts || [];
      const host = document.getElementById('gs-canvas-{SESSION}').getBoundingClientRect();
      const on = [];
      for (let i = 0; i + 2 < pts.length; i += 3) on.push(h.screenOf([pts[i], pts[i + 1], pts[i + 2]]));
      return {{...ex, on, host: [host.left, host.top, host.right, host.bottom]}};
    }})()""")
    pts, b, f = got["arrowPts"], got["partBounds"], got["frame"]
    assert pts and len(pts) == 12, got
    for i in range(3):
        assert f[2 * i] <= b[2 * i] and f[2 * i + 1] >= b[2 * i + 1], (f, b)               # the part, whole
    for j in range(0, len(pts), 3):
        q = pts[j:j + 3]
        assert all(f[2 * i] - 1e-12 <= q[i] <= f[2 * i + 1] + 1e-12 for i in range(3)), (q, f)  # the arrow, whole
    x0, y0, x1, y1 = got["host"]
    for s in got["on"]:
        assert s is not None and x0 <= s[0] <= x1 and y0 <= s[1] <= y1, (s, got["host"])   # drawn inside the canvas
    assert_clean(live, "the arrow framed with the part")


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


def test_the_setup_is_the_panel_itself_with_no_question_on_it(live):
    # the server's plain lines and its direction question only repeated the rows below them (cleaned 5 Dec); the
    # question is the chat's (INFO-ONLY) and the proposal goes on as it stands
    _open_stage(live, _unsure_check())
    shown = live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{SESSION}');
      return {{lines: root.querySelectorAll('.gc-setup-line, .gc-pick-axis').length,
               tag: (root.querySelector('.gc-axis').parentElement.querySelector('.gc-guess') || {{}}).textContent,
               text: root.querySelector('.gc-panel').innerText}};
    }})()""")
    assert shown["lines"] == 0 and shown["tag"] == "check", shown
    assert "Which way does the air flow" not in shown["text"] and "Air flows along" not in shown["text"], shown
    body = _sent(live)
    assert body["flow_axis"] == "+x" and body["reference_length_mm"] == 4200 and body["reference_length_typed"] is False
    assert body["grounded"] is False
    assert_clean(live, "the external set-up rows")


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


def test_the_internal_panel_says_its_doubt_its_question_and_what_the_region_leaves_out(live):
    """s09 tee and s10 "reducer" (3 Dec): the check's doubt, the way the fluid goes when it is a guess, and the
    fitting's missing pipe are each one line on the one panel - read-only: the answer is the chat's."""
    check = _check()
    check["proposal"].update(flow="internal", input_kind="fluid-domain", part_doubt=DOUBT, fitting_note=FITTING,
                             roles_question="Which way does the fluid go? We guessed in at inlet, out at outlet. "
                                            "Change the roles below if it runs another way.",
                             openings=[{"id": 1, "name": "inlet", "role": "inlet", "shape": "circle", "diameter_mm": 96,
                                        "centroid_mm": [0, 0, 0], "confidence": 0.85,
                                        "role_reason": {"guess": True, "reason": "a guess"}},
                                       {"id": 2, "name": "outlet", "role": "outlet", "shape": "circle", "diameter_mm": 96,
                                        "centroid_mm": [1000, 0, 0], "confidence": 0.85}])
    _open_stage(live, check)
    state = live.evaluate(f"""(() => {{
      const card = document.querySelector('#gstage-{SESSION} .gc-panel');
      const t = (s) => (card.querySelector(s) || {{}}).textContent || '';
      return {{shown: {{doubt: t('.gc-doubt'), ask: t('.gc-roles-ask'), fitting: t('.gc-fitting')}},
               roles: [...card.querySelectorAll('.gc-role')].map(e => e.value),
               controls: [...card.querySelectorAll('{CONTROLS}')].map(e => e.className || e.tagName)}};
    }})()""")
    assert state["shown"]["doubt"] == DOUBT and state["shown"]["fitting"] == FITTING, state
    assert state["shown"]["ask"].startswith("Which way does the fluid go?") and not [c for c in state["controls"] if "proceed" in c or "rc-go" in c], state
    assert state["roles"][0].startswith("inlet") and state["roles"][1] == "outlet", state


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
