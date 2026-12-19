# Responsibility: Verify the information-only panel (Areen, 17 Dec: "This panel should just show that general
# information. It shouldn't have a proceed button or anything. The only proceed button there should be is in the chat.
# Implement this for every route."). On each route - FEA, CFD external, CFD internal, shell, thermal ECXML - the panel
# beside the part after upload shows the route's facts and holds no control: no Proceed, no confirm, no input, no picker,
# no switch (a fold's show-more toggle is the only button). The part's check goes on by itself with what it measured,
# the live card above the chat box holds the one Proceed, and a press on it starts the run. And nothing waits on a panel button: no
# code keys on one, a naming that never lands still goes on, a doubtful unit still goes on, a thermal model never holds
# the chat box.
# ONE PANEL (Areen, 17 Dec: "I don't want to see any code that will come up and show anything else"): after upload the
# right side is the part and ONE read-only panel - no second card, no box on the part, no card in the chat standing in
# for it - and the same part shows the same panel however the check and the words fall in time.
# THE CFD SET-UP STAYS (Areen, 17 Dec, correcting the above): an internal flow's openings - each one's name, its role
# (inlet / outlet), adding one by a sticker on the part, removing one - and an external flow's direction, far field and
# ground stay the user's to change on the panel, and every change reaches the run without any panel Proceed: it is sent
# as an amendment, and the card's Proceed waits for one still on its way. What goes is the panel's Proceed / confirm,
# the old duplicate screens, and the controls that only asked "is this right?" (the FEA unit box, the repair choice).
# Boundaries: the page's own wiring (shell/composer.js watchGeometryCheck, viewer/geometry_stage.js, render/stage.js);
# the checks are the server's shapes, built here or through the server's own code. Only the network is stood in for.
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
from conftest import assert_clean

pytestmark = pytest.mark.ui

REPO = Path(__file__).parents[2]
#: where the per-route pictures go when asked for (the before/after proof of the change)
SHOTS = os.environ.get("INFOPANEL_SHOTS", "")

PLAN = {"purpose": "structural", "engine": "gmsh", "user_notes": [],
        "proceed_ask": "Here's the plan. Tell me any mesh requirements here, then say go or press Proceed."}


def _shot(live, name: str) -> None:
    if not SHOTS:
        return
    import base64
    os.makedirs(SHOTS, exist_ok=True)
    live.settle(1.0)
    data = live._send("Page.captureScreenshot", {"format": "png", "clip": {"x": 0, "y": 0, "width": 1440,
                      "height": 900, "scale": 1}, "captureBeyondViewport": True})["data"]
    with open(os.path.join(SHOTS, name), "wb") as fh:
        fh.write(base64.b64decode(data))


def _size(live) -> None:
    live._send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1,
                                                      "mobile": False})


def _watch(live, sid: str, skin: dict, check: dict, *, plan: dict | None = None, view: dict | None = None,
           grace_ms: int | None = None) -> None:
    """The upload's watch over a stood-in network: the check as served (confirmed once the confirm landed), the
    confirm answered with the plan, the live card waiting for Proceed once it did (GET /chat/card), and the card's
    approve answered with a started run (05's api/v1/chat_card.py)."""
    live.evaluate("""(async () => {
      const SKIN = __SKIN__, CHECK = __CHECK__, PLAN = __PLAN__, VIEW = __VIEW__;
      const json = (x) => Promise.resolve(new Response(JSON.stringify(x),
        {status: 200, headers: {'Content-Type': 'application/json'}}));
      window.__confirms = []; window.__sent = []; window.__order = []; window.__started = null; window.__check = CHECK;
      window.__approved = null;
      const real = window.fetch.bind(window);
      window.fetch = (u, o) => {
        const s = String(u);
        if (s.includes('/geometry/__S__/check/skin')) return json(SKIN);
        if (s.includes('/geometry/__S__/check/model')) return json(VIEW || {status: 'waiting'});
        if (s.includes('/geometry/__S__/check/confirm')) {
          const b = JSON.parse(o.body);
          window.__confirms.push(b); window.__order.push(b.amend ? 'amend' : 'confirm');
          return json({ok: true, message: '', next: {session_id: '__S__', reply: PLAN.proceed_ask, brief: PLAN}});
        }
        if (s.endsWith('/geometry/__S__/check')) {
          const d = window.__check;
          return json(window.__confirms.length ? {...d, confirmed: {}} : d);
        }
        if (s.includes('/api/v1/chat/message')) {
          window.__sent.push(JSON.parse(o.body).content); window.__order.push('chat');
          return json({session_id: '__S__', reply: ''});
        }
        // THE LIVE CARD: the plan waits for Proceed once the part went on; Proceed approves it and the run starts
        const CARD = {id: 'c___S__', revision: 1, kind: 'plan', ref: '__S__', title: 'Mesh plan',
                      rows: [['Route', PLAN.purpose || 'structural']], state: 'waiting', can_approve: true, missing: '',
                      button: 'Proceed', started: null};
        if (s.endsWith('/api/v1/chat/card/__S__/approve')) {
          window.__order.push('approve'); window.__approved = JSON.parse(o.body);
          return json({card: {...CARD, state: 'approved', started: {job_id: 'job-__S__'}}, reply: '',
                       job_id: 'job-__S__', study_id: null, change_of: null});
        }
        if (s.endsWith('/api/v1/chat/card/__S__'))
          return json({card: window.__confirms.length && !window.__approved ? CARD : null, part_reading: null});
        return real(u, o);
      };
      const st = await import('/static/js/core/state.js');
      st.set.sessionId('__S__');
      const c = await import('/static/js/shell/composer.js');
      c.configureComposer({onJobStarted: (id) => { window.__started = id; }});
      if (__GRACE__ !== null) c.setNamingGrace(__GRACE__);
      c.enableInput();
      window.__watch = c.watchGeometryCheck('__S__');
    })()""".replace("__SKIN__", json.dumps(skin)).replace("__CHECK__", json.dumps(check))
       .replace("__PLAN__", json.dumps(plan or PLAN)).replace("__VIEW__", json.dumps(view))
       .replace("__GRACE__", json.dumps(grace_ms)).replace("__S__", sid), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{sid}']", timeout=90, what="the part's screen to open")


def _panel(live, sid: str) -> dict:
    """What the panel beside the part shows, and every control in it - hidden or not: a control kept out of sight is
    still a control. A fold's show-more toggle (a button that says whether it is open) is not an answer."""
    return live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{sid}'), panel = root && root.querySelector('.gc-panel');
      if (!panel) return {{shown: false, text: '', controls: ['no panel']}};
      const fold = (el) => el.tagName === 'BUTTON' && el.hasAttribute('aria-expanded');
      const controls = [...panel.querySelectorAll('button, input, select, textarea, [contenteditable], [role=radio], '
        + '[role=radiogroup], [role=switch], [role=checkbox], .rc-choice, .gc-proceed, .tm-mesh')]
        .filter((el) => !fold(el)).map((el) => (el.tagName + '.' + (el.className || '')).trim());
      const seen = panel.offsetParent !== null && panel.getBoundingClientRect().width > 0;
      // a Proceed or a confirm in the panel, shown or not
      const proceeds = [...panel.querySelectorAll('button, .gc-proceed, .rc-go, [role=button]')]
        .filter((b) => /gc-proceed|rc-go/.test(b.className || '') || /proceed|confirm|mesh this model/i.test(b.textContent || ''))
        .map((b) => (b.tagName + '.' + (b.className || '')).trim());
      return {{shown: seen, text: panel.innerText, controls, proceeds}};
    }})()""")


def _right_side(live, sid: str) -> dict:
    """Everything that could stand beside the part after upload: the panels shown, any card or box outside the one
    panel (shown or not: a card kept out of sight is still a card), and the viewers on the page."""
    return live.evaluate(f"""(() => {{
      const vis = (el) => !!el && !el.hidden && el.offsetParent !== null && el.getBoundingClientRect().width > 0;
      const panels = [...document.querySelectorAll('.v-bar, .gc-panel')].filter(vis).map((e) => e.className);
      // the old screens' cards anywhere on the page (the fallback once put one in the chat); any card or box at all
      // in the viewer beside the part, outside its one panel (the chat's own messages are the conversation, not this)
      const old = [...document.querySelectorAll('.gc-card, .fea-card, .tm-card, .iv-offers, .iv-shell-note, .rc-choice')];
      const beside = [...document.querySelectorAll('.viewer :is(.ms-card, .req-card, .gc-perf, aside, [class*="card"])')]
        .filter((e) => !e.closest('#gstage-{sid} .gc-panel'));
      const others = [...new Set([...old, ...beside])].map((e) => e.className);
      const viewers = [...document.querySelectorAll('.viewer')].filter(vis).map((e) => e.id);
      return {{panels, others, viewers}};
    }})()""")


#: a flow part's set-up on the panel, every one of them the user's to change (Areen, 17 Dec)
INTERNAL_SETUP = (".gc-name", ".gc-role", ".gc-add", ".gc-x")
EXTERNAL_SETUP = (".gc-axis", ".gc-ref", ".gc-ext-upstream", ".gc-ext-downstream", ".gc-ext-lateral", ".gc-ext-vertical",
                  ".gc-ground")


def _one_panel(live, sid: str, cfd: bool = False) -> None:
    """One panel beside the part, nothing else; no Proceed or confirm in it; read-only unless it is a flow part's."""
    rs = _right_side(live, sid)
    assert len(rs["panels"]) == 1 and "gc-panel" in rs["panels"][0], rs
    assert rs["others"] == [] and rs["viewers"] == [f"gstage-{sid}"], rs
    p = _panel(live, sid)
    assert p["proceeds"] == [], p
    if not cfd:
        assert p["controls"] == [], p


def _proceeds(live) -> list:
    """Every Proceed or confirm a person can see on the page, by where it sits."""
    return live.evaluate("""[...document.querySelectorAll('button')]
      .filter((b) => b.offsetParent !== null && /proceed|confirm|mesh this model/i.test(b.textContent))
      .map((b) => (b.closest('#live-card') ? 'live-card' : b.closest('.gc-panel') ? 'panel' : 'elsewhere'))""")


def _goes_on_and_the_chat_proceeds(live, sid: str, cfd: bool = False) -> dict:
    """The check goes on by itself (one confirm, nothing pressed), the live card's Proceed is the only Proceed, and a
    press on it approves the card, which starts the run - nothing is said in the chat. Returns the answer the server
    holds then: the confirm with every amendment after it laid over."""
    live.wait_for("window.__confirms.length >= 1", timeout=40, what="the check to go on by itself")
    live.wait_for("!!document.querySelector('#live-card .lc-go') && !document.querySelector('#live-card .lc-go').disabled",
                  timeout=30, what="the live card's Proceed")
    assert _proceeds(live) == ["live-card"], _proceeds(live)
    _one_panel(live, sid, cfd)       # gone on: still the one panel, nothing new beside it
    live.evaluate("document.querySelector('#live-card .lc-go').click()")
    live.wait_for(f"window.__started === 'job-{sid}'", timeout=30, what="the run to start")
    assert live.evaluate("window.__sent") == [] and live.evaluate("window.__approved") == {"id": f"c_{sid}", "revision": 1}
    order = live.evaluate("window.__order")
    # one confirm, by itself; every amendment before the card's Proceed, none after it
    assert order.count("confirm") == 1 and order[0] == "confirm" and order[-1] == "approve", order
    return live.evaluate("window.__confirms[window.__confirms.length - 1]")


# ---- the routes ----------------------------------------------------------------------------------------------------

def _fea_assembly() -> tuple[dict, dict]:
    from test_fea_stage_pairs import _busy_check
    from test_geometry_stage_open_ends import R_IN, R_OUT, _skin, _tube
    check = {**_busy_check(), "route": "fea"}
    return _skin(_tube(R_OUT, R_IN)), check


def test_fea_the_panel_shows_the_part_and_its_joins_with_no_control(live):
    from test_model_card import _view
    sid = "info-fea"
    _size(live)
    skin, check = _fea_assembly()
    _watch(live, sid, skin, check, view=_view())
    _shot(live, "fea.png")
    _one_panel(live, sid)
    p = _panel(live, sid)
    assert p["shown"], p
    assert p["controls"] == [], p["controls"]
    for fact in ("Size", "Unit", "Parts", "Check", "Parts & joins", "Bonded"):
        assert fact.lower() in p["text"].lower(), (fact, p["text"])
    body = _goes_on_and_the_chat_proceeds(live, sid)
    # the measured part as it stands: the file's unit, no join or repair answer of the panel's (the server's rule)
    assert body["unit"] == "mm" and "fea_pairs" not in body and "repair_goal" not in body, body
    # "Your model" beside it is read-only too: its lines say what will be done, a change is said in the chat
    card = live.evaluate(f"""(() => {{ const c = document.querySelector('#gstage-{sid} .ms-card');
      return {{shown: !!c && !c.hidden, controls: c ? [...c.querySelectorAll('select, input, button, textarea')]
        .map((e) => e.className) : []}}; }})()""")
    assert card["shown"] and card["controls"] == [], card
    assert_clean(live, "the FEA panel")


def _external() -> tuple[dict, dict]:
    from test_geometry_stage_external import _check, _skin
    return _skin(), {**_check(), "route": "cfd"}


def test_cfd_external_the_panel_shows_the_flow_and_its_setup_with_no_proceed(live):
    sid = "info-ext"
    _size(live)
    skin, check = _external()
    _watch(live, sid, skin, check, plan={**PLAN, "purpose": "cfd"})
    _shot(live, "cfd_external.png")
    _one_panel(live, sid, cfd=True)
    p = _panel(live, sid)
    assert p["shown"] and p["proceeds"] == [], p
    for fact in ("Flow", "Flow along", "Far field", "On the ground"):
        assert fact.lower() in p["text"].lower(), (fact, p["text"])
    assert _setup(live, sid, EXTERNAL_SETUP) == [], "the external set-up is on the panel"
    body = _goes_on_and_the_chat_proceeds(live, sid, cfd=True)
    # what the check measured, exactly as served: the axis, the length along it, the far field and the ground
    assert body["flow"] == "external" and body["flow_axis"] == "+x" and body["grounded"] is True, body
    assert body["reference_length_mm"] == 4200.6, body
    assert body["extents"] == {"upstream": 5, "downstream": 10, "lateral": 5, "vertical": 5}, body
    assert_clean(live, "the external-flow panel")


def _internal() -> tuple[dict, dict]:
    from test_geometry_stage import _check, _skin
    return _skin(), {**_check(), "named": True, "route": "cfd"}


def test_cfd_internal_the_panel_lists_the_openings_with_their_setup_and_no_proceed(live):
    sid = "info-int"
    _size(live)
    skin, check = _internal()
    _watch(live, sid, skin, check, plan={**PLAN, "purpose": "cfd"})
    _shot(live, "cfd_internal.png")
    _one_panel(live, sid, cfd=True)
    p = _panel(live, sid)
    assert p["shown"] and p["proceeds"] == [], p
    for fact in ("Openings", "Add an opening"):
        assert fact.lower() in p["text"].lower(), (fact, p["text"])
    assert _setup(live, sid, INTERNAL_SETUP) == [], "the openings' set-up is on the panel"
    assert live.evaluate(f"[...document.querySelectorAll('#gstage-{sid} .gc-name')].map((i) => i.value)") == ["inlet", '2" outlet']
    # a line pointed at still lights its sticker on the part
    live.evaluate(f"""document.querySelector('#gstage-{sid} .gc-table tr[data-id="2"]')
      .dispatchEvent(new MouseEvent('click', {{bubbles: true}}))""")
    assert live.evaluate(f"document.querySelector('#gstage-{sid} .gc-table tr[data-id=\"2\"]').classList.contains('sel')")
    body = _goes_on_and_the_chat_proceeds(live, sid, cfd=True)
    ports = [(o["id"], o["name"], o["role"]) for o in body["openings"]]
    assert ports == [(1, "inlet", "inlet"), (2, '2" outlet', "outlet")], body
    assert body["flow"] == "internal" and body["input_kind"] == "body-surface", body
    assert_clean(live, "the internal-flow panel")


def _setup(live, sid: str, controls: tuple) -> list:
    """The set-up controls missing from the panel (the panel's own, enabled)."""
    return live.evaluate(f"""{json.dumps(list(controls))}.filter((c) => {{
      const el = document.querySelector('#gstage-{sid} .gc-panel ' + c); return !el || el.disabled; }})""")


def _set(live, sid: str, css: str, value) -> None:
    """Set a panel control as a person does: the value, then its input and change."""
    live.evaluate(f"""(() => {{
      const el = document.querySelector('#gstage-{sid} .gc-panel {css}');
      if (el.type === 'checkbox') el.checked = {json.dumps(value)}; else el.value = {json.dumps(value)};
      el.dispatchEvent(new Event('input', {{bubbles: true}})); el.dispatchEvent(new Event('change', {{bubbles: true}}));
    }})()""")


def test_cfd_internal_names_roles_and_openings_set_on_the_panel_reach_the_run(live):
    """Areen, 17 Dec: rename an opening, set inlet / outlet, add an opening by a sticker on the part, remove one - then
    the chat's Proceed: the run gets those names and roles. No Proceed on the panel; the changes go as amendments."""
    sid = "info-int-set"
    _size(live)
    skin, check = _internal()
    _watch(live, sid, skin, check, plan={**PLAN, "purpose": "cfd"})
    live.wait_for("window.__confirms.length >= 1", timeout=40, what="the check to go on by itself")
    row = lambda i: f'.gc-table tr[data-id="{i}"]'
    # RENAME opening 1, and FLIP its role to outlet
    _set(live, sid, f"{row(1)} .gc-name", "feed")
    _set(live, sid, f"{row(1)} .gc-role", "outlet")
    # ADD an opening: the panel's "Add an opening", then a click on the part (the box's top face, mid-length)
    live.evaluate(f"document.querySelector('#gstage-{sid} .gc-add').click()")
    assert live.evaluate(f"window._vdbg['gstage:{sid}'].adding()") is True
    # a flat face has no hole to snap to: three clicks round the mouth trace it
    added = live.evaluate(f"""(() => {{ const h = window._vdbg['gstage:{sid}']; let a = null;
      for (const [x, y] of [[0.53, 0.25], [0.5, 0.28], [0.47, 0.25]]) a = h.addAt({{origin: [x, y, 1.0], dir: [0, 0, -1]}});
      return a && {{id: a.id}}; }})()""")
    assert added and added["id"] == 3, added
    live.wait_for(f"!!document.querySelector('#gstage-{sid} {row(3)}')", timeout=10, what="the added opening's row")
    assert live.evaluate(f"!!document.querySelector('#gstage-{sid} .gc-sticker, #gstage-{sid} .gs-pin, #gstage-{sid} [class*=pin]')")
    _set(live, sid, f"{row(3)} .gc-name", "side inlet")
    _set(live, sid, f"{row(3)} .gc-role", "inlet")
    if live.evaluate(f"!!document.querySelector('#gstage-{sid} {row(3)} .gc-dia')"):
        _set(live, sid, f"{row(3)} .gc-dia", "50")
    # REMOVE opening 2: its line clicked, then its Remove
    live.evaluate(f"""(() => {{ const tr = document.querySelector('#gstage-{sid} {row(2)}');
      tr.dispatchEvent(new MouseEvent('click', {{bubbles: true}})); tr.querySelector('.gc-x').click(); }})()""")
    assert live.evaluate(f"document.querySelector('#gstage-{sid} {row(2)}').hidden") is True
    body = _goes_on_and_the_chat_proceeds(live, sid, cfd=True)
    ports = {o["id"]: (o["name"], o["role"]) for o in body["openings"]}
    assert ports[1] == ("feed", "outlet") and ports[2][1] == "not_an_opening" and ports[3] == ("side inlet", "inlet"), body
    assert body["amend"] is True and body["flow"] == "internal", body
    assert "amend" in live.evaluate("window.__order"), live.evaluate("window.__order")
    assert_clean(live, "the internal-flow set-up")


def test_cfd_external_direction_far_field_and_ground_set_on_the_panel_reach_the_run(live):
    """Areen, 17 Dec: change the flow direction, the far field and the ground on the panel - then the chat's Proceed:
    the run gets them. The reference length follows the direction (the part's length along it)."""
    sid = "info-ext-set"
    _size(live)
    skin, check = _external()
    _watch(live, sid, skin, check, plan={**PLAN, "purpose": "cfd"})
    live.wait_for("window.__confirms.length >= 1", timeout=40, what="the check to go on by itself")
    _set(live, sid, ".gc-axis", "+y")
    _set(live, sid, ".gc-ext-upstream", "8")
    _set(live, sid, ".gc-ext-vertical", "6")
    _set(live, sid, ".gc-ground", False)
    body = _goes_on_and_the_chat_proceeds(live, sid, cfd=True)
    assert body["amend"] is True and body["flow"] == "external", body
    assert body["flow_axis"] == "+y" and body["grounded"] is False, body
    assert body["extents"] == {"upstream": 8, "downstream": 10, "lateral": 5, "vertical": 6}, body
    assert body["reference_length_mm"] == 1800.0, body          # the car's width: its length along +y
    assert_clean(live, "the external-flow set-up")


def _stl_no_units() -> tuple[dict, dict]:
    """An STL - no units in it - read for FEA: the unit is a guess (millimetres) and the panel must say so."""
    from test_fea_stage_mesh_as import _check
    from test_geometry_stage_open_ends import R_IN, R_OUT, _skin, _tube
    check = _check(None)
    check["unit_needed"] = True
    check["proposal"].update({"part": "bracket", "file_name": "bracket.stl", "size_mm": [120.0, 60.0, 38.0],
                              "unit": "mm", "unit_basis": "assumed", "scale_to_m": 0.001})
    return _skin(_tube(R_OUT, R_IN)), check


def _unit_line(live, sid: str) -> str:
    return live.evaluate(f"(document.querySelector('#gstage-{sid} .gc-panel .gc-unit-fact') || {{}}).textContent || ''")


def test_an_stl_with_no_units_says_the_unit_is_guessed_and_the_chats_inches_change_the_sizes_and_the_run(live):
    """Units as a fact (17 Dec): the panel says the unit it read the part in and the size in it, and that the unit was
    guessed because the file has none. "it's in inches" in the chat changes the unit and the sizes on the panel, and
    the answer the run gets, before the chat's Proceed starts it."""
    sid = "info-stl-units"
    _size(live)
    skin, check = _stl_no_units()
    _watch(live, sid, skin, check)
    live.wait_for("window.__confirms.length >= 1", timeout=40, what="the part to go on by itself")
    line = _unit_line(live, sid)
    assert line.startswith("Read as millimetres · 120 × 60 × 38 mm") and "guessed: the file has no units" in line, line
    _one_panel(live, sid)
    # THE CHAT: "it's in inches" - the server records the unit from the words (Opus reads them) and the check says so
    live.evaluate(f"""(() => {{
      const c = JSON.parse(JSON.stringify(window.__check));
      Object.assign(c.proposal, {{unit: 'in', unit_basis: 'user_confirmed'}});
      window.__check = c;
      document.getElementById('chat-input').value = "it's in inches";
      document.getElementById('send-btn').disabled = false;
      document.getElementById('send-btn').click();
    }})()""")
    live.wait_for(f"(document.querySelector('#gstage-{sid} .gc-unit-v') || {{}}).textContent === 'inches'", timeout=20,
                  what="the panel to read the part in inches")
    line = _unit_line(live, sid)
    assert line.startswith("Read as inches · 120 × 60 × 38 in (3.05 × 1.52 × 0.965 m)") and "as you said" in line, line
    assert "guessed" not in line, line
    live.wait_for("window.__order.includes('amend')", timeout=20, what="the new unit to be sent on")
    live.wait_for("!!document.querySelector('#live-card .lc-go') && !document.querySelector('#live-card .lc-go').disabled",
                  timeout=30, what="the live card's Proceed")
    live.evaluate("document.querySelector('#live-card .lc-go').click()")
    live.wait_for(f"window.__started === 'job-{sid}'", timeout=30, what="the run to start")
    order = live.evaluate("window.__order")
    assert order[0] == "confirm" and order.count("confirm") == 1 and order[-1] == "approve", order
    assert order.index("amend") < len(order) - 1, order                 # the unit went before the Proceed
    first, last = live.evaluate("window.__confirms[0]"), live.evaluate("window.__confirms[window.__confirms.length - 1]")
    assert first["unit"] == "mm" and last["unit"] == "in" and last["amend"] is True, (first, last)
    assert "Proceed" not in live.evaluate("window.__sent"), live.evaluate("window.__sent")
    assert_clean(live, "the STL's guessed unit and the chat's inches")


def _shell() -> tuple[dict, dict]:
    from test_fea_stage_mesh_as import _check, _ready
    from test_fea_stage_shell_elements import _with
    from test_geometry_stage_open_ends import R_IN, R_OUT, _skin, _tube
    return _skin(_tube(R_OUT, R_IN)), _check(_with(_ready()))


def test_shell_the_panel_shows_the_shell_reading_with_no_control(live):
    sid = "info-shell"
    _size(live)
    skin, check = _shell()
    _watch(live, sid, skin, check)
    _shot(live, "shell.png")
    _one_panel(live, sid)
    p = _panel(live, sid)
    assert p["shown"] and p["controls"] == [], p
    for fact in ("FEA · shell", "Shell", "Elements", "Quads", "Not in the shell"):
        assert fact.lower() in p["text"].lower(), (fact, p["text"])
    body = _goes_on_and_the_chat_proceeds(live, sid)
    # the elements are the server's to settle from the words and settings: the panel sends no pick
    assert "fea_shell_elements" not in body, body
    assert_clean(live, "the shell panel")


@pytest.fixture(scope="module")
def thermal(tmp_path_factory):
    from test_thermal_panel import _served

    from tests.unit.cad.ecxml_models import set_top_box
    return _served(set_top_box(), tmp_path_factory.mktemp("info-thermal"))


def test_thermal_the_panel_shows_the_files_model_with_no_control_and_the_chat_stays_open(live, thermal):
    sid = "info-thermal"
    _size(live)
    check, skin = thermal
    _watch(live, sid, skin, check, plan={**PLAN, "purpose": "thermal", "check_mode": "thermal"})
    _shot(live, "thermal.png")
    _one_panel(live, sid)
    p = _panel(live, sid)
    assert p["shown"] and p["controls"] == [], p
    for fact in ("Thermal model", "Parts", "Air around the model"):
        assert fact.lower() in p["text"].lower(), (fact, p["text"])
    assert "detail level" not in p["text"].lower() and "mesh this model" not in p["text"].lower(), p["text"]
    # the chat box is never held for the panel: there is nothing on it to answer
    assert not live.evaluate("document.getElementById('chat-input').disabled")
    assert "panel" not in live.evaluate("document.getElementById('chat-input').placeholder").lower()
    body = _goes_on_and_the_chat_proceeds(live, sid)
    # no detail level picked on a panel: the run's default, unless the chat says otherwise
    assert "detail" not in body and body.get("openings") == [], body
    assert_clean(live, "the thermal panel")


# ---- the same part, the same panel ----------------------------------------------------------------------------------

def _snap(live, sid: str) -> str:
    return live.evaluate(f"document.querySelector('#gstage-{sid} .gc-panel').innerHTML").replace(sid, "SID")


def test_the_same_fea_part_shows_the_same_panel_whatever_the_timing(live, base_url):
    """Areen, 17 Dec, on dev: the same FEA part uploaded twice showed the old panel with its Proceed once and another
    screen the next time. The same part is uploaded three times here - the words already known when the check lands,
    the check landing before the words (the part alone, then its panel), and the words said while the check is still
    measuring - and each time the screen is the part and the same one panel, its Proceed the chat's only."""
    from test_model_card import _view
    sid = "same-fea"
    _size(live)
    skin, check = _fea_assembly()
    before_words = {k: v for k, v in check.items() if k != "fea"}
    before_words["route"] = ""
    still_measuring = {**check, "status": "scouted"}
    snaps = []
    for n, first in enumerate((None, before_words, still_measuring)):
        if n:
            live.open(f"{base_url}/ui", ready="document.getElementById('stage').children.length > 0")
            _size(live)
        _watch(live, sid, skin, first or check, view=_view())
        if first is before_words:
            # the part alone first - no panel, no card on it - and the words then open the FEA screen in its place
            assert live.evaluate(f"!!document.querySelector('#gstage-{sid}.part-view')")
            rs = _right_side(live, sid)
            assert rs["panels"] == [] and rs["others"] == [], rs
        if first is not None:
            live.evaluate(f"window.__check = {json.dumps(check)}")
            live.wait_for(f"!!document.querySelector('#gstage-{sid}.fea-stage')", timeout=30, what="the FEA screen")
        live.wait_for("window.__confirms.length >= 1", timeout=40, what="the part to go on by itself")
        live.wait_for("!!document.querySelector('#live-card .lc-go') && !document.querySelector('#live-card .lc-go').disabled",
                      timeout=30, what="the live card's Proceed")
        live.settle(1.0)
        assert _proceeds(live) == ["live-card"], (n, _proceeds(live))
        _one_panel(live, sid)
        assert live.evaluate("window.__confirms.length") == 1, n
        snaps.append(_snap(live, sid))
    assert snaps[1] == snaps[0], "the check landing before the words showed another panel"
    assert snaps[2] == snaps[0], "the words said while measuring showed another panel"
    assert_clean(live, "the same FEA part three times")


# ---- nothing waits on a panel button -------------------------------------------------------------------------------

#: what the page once polled or waited on: the panel's Proceed and its label, the "show Proceed" hook, the thermal
#: model's "Mesh this model" button
_KEYED_ON_A_PANEL_BUTTON = re.compile(
    r"\.gc-proceed|textContent\s*[!=]==?\s*[\"']Proceed[\"']|showProceed|go-shown|\.tm-mesh|tm-go\b|\.fea-foot")


def test_no_code_keys_on_a_panel_button():
    """A hang test, read from the code itself: no timer, poll or wait anywhere in the console's scripts keys on a
    panel's Proceed (the one Proceed is the live card's, in workspace/chat/live_card.js)."""
    hits = []
    for root in (REPO / "ui" / "js", REPO / "apps" / "console" / "public" / "static" / "js"):
        for f in sorted(root.rglob("*.js")):
            for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                code = line.split("//", 1)[0]
                if _KEYED_ON_A_PANEL_BUTTON.search(code):
                    hits.append(f"{f.relative_to(REPO)}:{n}: {line.strip()[:120]}")
    assert hits == [], "code still keyed on a panel button:\n" + "\n".join(hits)


def test_a_naming_that_never_lands_still_goes_on_by_itself_past_its_grace(live):
    """D1 was a Proceed shown past the naming's grace, waiting for a press. With no Proceed on the panel, the screen
    goes on by itself with the measured part once the grace is over - never a wait on a button that is not there."""
    from test_naming_grace import _check, _skin
    sid = "info-grace"
    try:
        _watch(live, sid, _skin(), {**_check(), "route": "cfd"}, plan={**PLAN, "purpose": "cfd"}, grace_ms=1500)
        assert live.evaluate("window.__confirms.length") == 0       # within the grace: the names are worth a wait
        live.wait_for("window.__confirms.length === 1", timeout=30, what="the screen to go on past the grace")
        assert live.evaluate("window.__confirms[0].unit") == "m"
        assert _panel(live, sid)["proceeds"] == []
        assert_clean(live, "a naming that never lands")
    finally:
        live.evaluate("(async () => { const c = await import('/static/js/shell/composer.js'); c.setNamingGrace(null); })()")


def test_a_doubtful_unit_goes_on_by_itself_and_says_the_other_reading_as_information(live):
    """A doubtful unit once stopped the screen until a unit was picked on the panel. Now it goes on with the unit the
    file was read in, and the panel says the other reading in plain words: a correction is said in the chat."""
    from test_fea_stage_hot_spots import _fea_check
    from test_geometry_stage_open_ends import R_IN, R_OUT, _skin, _tube
    sid = "info-unit"
    check = {**_fea_check([]), "route": "fea"}
    check["proposal"].update(unit="mm", unit_basis="assumed",
                             unit_suggestion={"unit": "m", "sizes": {"mm": "300 mm", "m": "300 m"}})
    _watch(live, sid, _skin(_tube(R_OUT, R_IN)), check)
    p = _panel(live, sid)
    assert p["proceeds"] == [] and "300 m" in p["text"], p
    live.wait_for("window.__confirms.length === 1", timeout=30, what="the part to go on with its unit")
    assert live.evaluate("window.__confirms[0].unit") == "mm"
    assert_clean(live, "a doubtful unit")


#: a Proceed or confirm button in markup: the panel's old Proceed class, the plan bar's, a button that says it
_PROCEED_MARKUP = re.compile(r"gc-proceed|rc-go|<button[^>]*>\s*(Proceed|Confirm|Mesh this model)\b", re.I)
#: the old screens and the hooks that drew or revealed them - deleted, never kept as a fallback
_OLD_SCREENS = re.compile(r"\b(geometryCheckUpdate|feaCheck|thermalCheck|geometryCard|goOnByItself|showProceed|"
                          r"_gcAuto|mountRepairChoice|repairChoiceHtml)\b|opts\.fallback|\.iv-offers|iv-shell-note")


def test_no_panel_markup_holds_a_proceed_or_a_confirm_button():
    """Hygiene: the one Proceed button in the console's scripts is the live card's, above the chat box
    (workspace/chat/live_card.js, `lc-go`); no panel, card or fallback screen holds one, and the old screens that did
    are gone - not hidden, not kept. The plan bar is gone too."""
    hits = []
    for root in (REPO / "ui" / "js", REPO / "apps" / "console" / "public" / "static" / "js"):
        assert not (root / "render" / "repair_choice.js").exists(), root
        for f in sorted(root.rglob("*.js")):
            lines = f.read_text(encoding="utf-8").splitlines()
            for n, line in enumerate(lines, 1):
                code = line.split("//", 1)[0] if not line.lstrip().startswith("+'") else line
                if _PROCEED_MARKUP.search(code) or _OLD_SCREENS.search(code):
                    hits.append(f"{f.relative_to(REPO)}:{n}: {line.strip()[:120]}")
    assert hits == [], "a Proceed outside the chat, or an old screen, is still in the code:\n" + "\n".join(hits)
    # ...and the CFD set-up is still there (Areen, 17 Dec): the openings' name, role, add and remove, and the external
    # flow's direction, reference length, far field and ground - in the panel's markup and in the page served
    for root in (REPO / "ui" / "js", REPO / "apps" / "console" / "public" / "static" / "js"):
        form = (root / "render" / "geometry_form.js").read_text(encoding="utf-8")
        for mark in ('class="gc-name"', '"gc-role"', 'class="gc-add', 'class="gc-x"', '"gc-sel gc-axis"', 'class="gc-num gc-ref"',
                     'gc-ext-${k}', 'class="gc-ground"'):
            assert mark in form, (root, mark)
