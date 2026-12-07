# Responsibility: Verify the FEA stage's "Simplify for faster solves" box: shown only where the proposal offers CAD
# simplification, unticked until the user ticks it, and the tick (or its absence) is what the confirmation carries.
# Boundaries: the skin is built through the worker's own code from a tube made here; only the network is stood in for.
from __future__ import annotations

import pytest
from conftest import assert_clean
from test_geometry_stage_open_ends import R_IN, R_OUT, _open, _skin, _tube

pytestmark = pytest.mark.ui


def _check(**proposal) -> dict:
    return {"status": "ready", "named": True, "skin": True, "pictures": [], "proposal": {
        "part": "extrusion", "input_kind": "solid-body", "size_mm": [150.0, 10.0, 10.0], "unit": "mm",
        "unit_basis": "file", "notes": [], "openings": [], "faces": [], "holes": [], **proposal},
        "fea": {"question": "Is this your part and are the units right?", "bodies": 1, "clean": True,
                "clean_summary": "watertight", "single_part_only": "", "can_proceed": True}}


def _box(live, sid: str) -> dict:
    return live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{sid}');
      const box = root.querySelector('input[name="fea-simplify"]');
      const field = root.querySelector('.sc-choice');
      return {{shown: !!box, checked: box ? box.checked : null,
               text: field ? field.textContent.replace(/\\s+/g, ' ').trim() : ''}};
    }})()""")


def _confirm(live, sid: str) -> dict:
    live.evaluate(f"document.querySelector('#gstage-{sid} .gc-proceed').click()")
    live.wait_for(f"window.__confirmed['{sid}']", timeout=30, what="the confirmation to be sent")
    return live.evaluate(f"window.__confirmed['{sid}']")


def test_offered_it_starts_unticked_and_the_tick_is_confirmed(live):
    sid = "feasimp"
    _open(live, sid, _skin(_tube(R_OUT, R_IN)), _check(simplify_available=True))
    b = _box(live, sid)
    assert b["shown"] and b["checked"] is False
    assert "Simplify for faster solves" in b["text"] and "under 0.1%" in b["text"]
    assert "all of them together change stiffness by under 0.1%" in b["text"]      # the total, never each one's
    assert "standard test load" in b["text"] and "can move your result more" in b["text"]
    live.evaluate(f"""(() => {{ const c = document.querySelector('#gstage-{sid} input[name="fea-simplify"]');
      c.checked = true; c.dispatchEvent(new Event('change', {{bubbles: true}})); }})()""")
    assert _confirm(live, sid)["simplify"] is True
    assert_clean(live, "an FEA part offered simplification")


def test_offered_and_left_unticked_the_confirmation_says_no(live):
    sid = "feasimpoff"
    _open(live, sid, _skin(_tube(R_OUT, R_IN)), _check(simplify_available=True))
    assert _confirm(live, sid)["simplify"] is False


def test_a_confirmed_tick_is_shown_ticked_again(live):
    sid = "feasimpagain"
    _open(live, sid, _skin(_tube(R_OUT, R_IN)), _check(simplify_available=True, simplify=True))
    assert _box(live, sid)["checked"] is True


def test_marks_not_shown_again_are_said(live):
    # the part was checked again since the marks were confirmed (their map is no longer the one in force): the tick
    # comes back without them, and the form says so - and says what the run does with them (kept, found by size and
    # place, the features where they were made kept, the result saying one not found; unticked to drop them) - never
    # "meshed as uploaded", which the worker does not do for a mark it cannot find
    sid = "feasimplost"
    _open(live, sid, _skin(_tube(R_OUT, R_IN)), _check(simplify_available=True, simplify=True, simplify_marks_lost=True))
    b = _box(live, sid)
    assert b["checked"] is True and "cannot be shown on the part as checked now" in b["text"]
    assert "they are kept" in b["text"] and "untick the box to drop them" in b["text"]
    assert "Marking faces again replaces them all" in b["text"] and "keeps nothing in particular" not in b["text"]
    assert "no feature where they were made is removed" in b["text"] and "meshed as uploaded" not in b["text"]
    # confirmed with none sent, the form SAYS it could not show them - the server keeps them on that word alone
    sent = _confirm(live, sid)
    assert sent.get("simplify") is True and sent.get("simplify_marks_lost") is True
    assert "simplify_held" not in sent
    sid2 = "feasimpnotlost"
    _open(live, sid2, _skin(_tube(R_OUT, R_IN)), _check(simplify_available=True, simplify=True))
    assert "cannot be shown on the part as checked now" not in _box(live, sid2)["text"]
    assert "simplify_marks_lost" not in _confirm(live, sid2)          # a form that hid nothing says nothing of it


def test_the_repair_choice_reads_only_its_own_fieldset(live):
    # render/repair_choice.readRepairChoice reads the first ".rc-choice": the simplification box is not one of them
    sid = "feasimpown"
    _open(live, sid, _skin(_tube(R_OUT, R_IN)), _check(simplify_available=True))
    found = live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{sid}');
      return {{repair: root.querySelectorAll('.rc-choice').length,
               simplifyIsRepair: !!root.querySelector('.sc-choice.rc-choice')}};
    }})()""")
    assert found == {"repair": 1, "simplifyIsRepair": False}


def test_not_offered_there_is_no_box_and_nothing_is_sent(live):
    sid = "feasimpnone"
    _open(live, sid, _skin(_tube(R_OUT, R_IN)), _check())
    assert _box(live, sid)["shown"] is False
    assert "simplify" not in _confirm(live, sid)


def test_meshing_as_uploaded_unticks_and_holds_the_box_and_says_why(live):
    sid = "feasimpasis"
    _open(live, sid, _skin(_tube(R_OUT, R_IN)), _check(simplify_available=True))
    root = f"document.getElementById('gstage-{sid}')"
    live.evaluate(f"{root}.querySelector('input[name=\"fea-simplify\"]').click()")
    assert _box(live, sid)["checked"] is True
    live.evaluate(f"{root}.querySelector('.rc-asis-box').click()")
    state = live.evaluate(f"""(() => {{ const r = {root}; const b = r.querySelector('input[name="fea-simplify"]');
      return {{checked: b.checked, disabled: b.disabled, note: !r.querySelector('.sc-asis').hidden,
               marks: r.querySelector('.sc-marks').hidden}}; }})()""")
    assert state == {"checked": False, "disabled": True, "note": True, "marks": True}
    assert "Mesh my file as uploaded" in _box(live, sid)["text"]
    sent = _confirm(live, sid)
    assert sent.get("simplify") is False and sent.get("repair_goal") == "off"
    assert_clean(live, "the as-uploaded stage")


def test_unticking_mesh_as_uploaded_gives_the_box_back(live):
    sid = "feasimpback"
    _open(live, sid, _skin(_tube(R_OUT, R_IN)), _check(simplify_available=True, repair_goal="off"))
    root = f"document.getElementById('gstage-{sid}')"
    disabled = f"{root}.querySelector('input[name=\"fea-simplify\"]').disabled"
    assert live.evaluate(disabled) is True                 # a form that opens as uploaded starts held
    live.evaluate(f"{root}.querySelector('.rc-asis-box').click()")
    assert live.evaluate(disabled) is False
    assert live.evaluate(f"{root}.querySelector('.sc-asis').hidden") is True


def test_unticking_mesh_as_uploaded_with_repair_cad_only_still_chosen_keeps_the_box_held(live):
    # "Repair CAD only", then "Mesh my file as uploaded" ticked and unticked: the radios come back after the box's own
    # listener ran - read again once the change is handled, the repair-only choice still holds the box
    import time
    sid = "feasimpbackstand"
    _open(live, sid, _skin(_tube(R_OUT, R_IN)), _check(simplify_available=True))
    root = f"document.getElementById('gstage-{sid}')"
    disabled = f"{root}.querySelector('input[name=\"fea-simplify\"]').disabled"
    live.evaluate(f"{root}.querySelector('.rc-choice input[type=\"radio\"][value=\"standalone\"]').click()")
    assert live.evaluate(disabled) is True
    live.evaluate(f"{root}.querySelector('.rc-asis-box').click()")             # as uploaded
    live.evaluate(f"{root}.querySelector('.rc-asis-box').click()")             # and back
    time.sleep(0.2)
    assert live.evaluate(f"{root}.querySelector('.rc-choice input[type=\"radio\"][value=\"standalone\"]').checked")
    assert live.evaluate(disabled) is True
    note = live.evaluate(f"(() => {{ const n = {root}.querySelector('.sc-asis'); return n.hidden ? '' : n.textContent; }})()")
    assert "Repair CAD only" in note


def test_the_box_names_the_budget_the_deployment_runs(live):
    sid = "feasimpbudget"
    _open(live, sid, _skin(_tube(R_OUT, R_IN)), _check(simplify_available=True, simplify_budget_pct=0.5))
    b = _box(live, sid)
    assert "under 0.5%" in b["text"] and "0.1%" not in b["text"]


def test_repair_cad_only_meshes_nothing_so_the_box_stands_aside(live):
    sid = "feasimpstandalone"
    _open(live, sid, _skin(_tube(R_OUT, R_IN)), _check(simplify_available=True))
    root = f"document.getElementById('gstage-{sid}')"
    box = f"{root}.querySelector('input[name=\"fea-simplify\"]')"
    live.evaluate(f"(() => {{ const c = {box}; c.checked = true; c.dispatchEvent(new Event('change', {{bubbles: true}})); }})()")
    live.evaluate(f"{root}.querySelector('.rc-choice input[type=\"radio\"][value=\"standalone\"]').click()")
    assert live.evaluate(f"{box}.checked") is False and live.evaluate(f"{box}.disabled") is True
    note = live.evaluate(f"(() => {{ const n = {root}.querySelector('.sc-asis'); return n.hidden ? '' : n.textContent; }})()")
    assert "Repair CAD only" in note and "nothing is meshed" in note
    live.evaluate(f"{root}.querySelector('.rc-choice input[type=\"radio\"][value=\"meshing\"]').click()")
    assert live.evaluate(f"{box}.disabled") is False
    assert live.evaluate(f"{root}.querySelector('.sc-asis').hidden") is True


def test_marks_on_one_card_never_ride_into_another_cards_confirmation(live):
    # two FEA forms outside any stage (chat cards) have no stage id: the marks belong to the form they were made on
    out = live.evaluate("""(async () => {
      const sc = await import('/static/js/render/simplify_choice.js');
      const chips = await import('/static/js/shell/chips.js');
      const card = () => { const d = document.createElement('div');
        d.innerHTML = sc.simplifyChoiceHtml({simplify_available: true}); document.body.appendChild(d); return d; };
      const a = card(), b = card();
      sc.bindSimplifyChoice(a);
      chips.add('simp-held', {kind: 'face', value: {id: 'Face_3'}, label: 'Face 3'});
      const onA = chips.items('simp-held').length;
      sc.bindSimplifyChoice(a);                  // the same card bound again keeps its marks
      const againA = chips.items('simp-held').length;
      sc.bindSimplifyChoice(b);                  // another card: none of A's marks
      const onB = chips.items('simp-held').length;
      a.remove(); b.remove();
      return {onA, againA, onB};
    })()""")
    assert out == {"onA": 1, "againA": 1, "onB": 0}


def test_a_form_drawn_again_brings_back_the_confirmed_marks(live):
    # confirmed with marks, then drawn again (a reload, a change of unit): confirmed again it must carry them, not none
    out = live.evaluate("""(async () => {
      const sc = await import('/static/js/render/simplify_choice.js');
      const chips = await import('/static/js/shell/chips.js');
      const d = document.createElement('div');
      d.innerHTML = sc.simplifyChoiceHtml({simplify_available: true, simplify: true,
        simplify_marks: {held: [{id: 'Face_2', label: 'Face 2'}], loaded: [{id: 'Face_7', label: 'Face 7'}]}});
      document.body.appendChild(d);
      sc.bindSimplifyChoice(d);
      const read = sc.readSimplifyChoice(d);
      sc.bindSimplifyChoice(d);                  // bound again: not doubled
      const again = chips.items('simp-held').length + chips.items('simp-loaded').length;
      sc.clearSimplifyMarks(); d.remove();
      return {read, again};
    })()""")
    assert out["again"] == 2, out
    held = out["read"].get("simplify_held") or out["read"].get("held")
    loaded = out["read"].get("simplify_loaded") or out["read"].get("loaded")
    assert [f["id"] for f in held] == ["Face_2"] and [f["id"] for f in loaded] == ["Face_7"]


def test_a_confirmed_mark_also_under_the_chat_box_still_comes_back_in_its_row(live):
    # Face_7 is a chat chip too: the mark is looked for in its own row, never the chat's, so it is not skipped (and a
    # confirmation again would drop it)
    out = live.evaluate("""(async () => {
      const sc = await import('/static/js/render/simplify_choice.js');
      const chips = await import('/static/js/shell/chips.js');
      chips.add('chat', {kind: 'face', value: {id: 'Face_7', label: 'Face 7'}, label: 'Face 7'});
      const d = document.createElement('div');
      d.innerHTML = sc.simplifyChoiceHtml({simplify_available: true, simplify: true,
        simplify_marks: {held: [{id: 'Face_7', label: 'Face 7'}], loaded: []}});
      document.body.appendChild(d);
      sc.bindSimplifyChoice(d);
      const held = chips.items('simp-held').map((i) => i.value.id);
      sc.clearSimplifyMarks(); chips.clear('chat', {silent: true}); d.remove();
      return held;
    })()""")
    assert out == ["Face_7"]


def test_a_card_with_no_part_to_click_offers_no_marking(live):
    # the chat card (off any stage): no "Mark where it's held" that could only fail, or mark another part still bound
    out = live.evaluate("""(async () => {
      const sc = await import('/static/js/render/simplify_choice.js');
      const d = document.createElement('div');
      d.innerHTML = sc.simplifyChoiceHtml({simplify_available: true, simplify: true});
      document.body.appendChild(d);
      sc.bindSimplifyChoice(d);
      const off = [...d.querySelectorAll('.sc-mark')].every((b) => b.hidden);
      const help = d.querySelector('#sc-help').textContent;
      const on = document.createElement('div');
      on.innerHTML = sc.simplifyChoiceHtml({simplify_available: true, simplify: true});
      document.body.appendChild(on);
      sc.bindSimplifyChoice(on, {sessionId: 'abc'});
      const shown = [...on.querySelectorAll('.sc-mark')].every((b) => !b.hidden);
      sc.clearSimplifyMarks(); d.remove(); on.remove();
      return {off, shown, help};
    })()""")
    assert out["off"] is True and out["shown"] is True
    # nor a help sending the customer to marking below that is not there
    assert "mark below" not in out["help"] and "under a standard test load, and they are" in out["help"]


def test_no_marking_buttons_without_a_face_map_until_one_lands(live):
    # the check kept no face map (yet): every click could only fail, so no buttons - and back once the map lands
    out = live.evaluate("""(async () => {
      const sc = await import('/static/js/render/simplify_choice.js');
      const d = document.createElement('div');
      d.innerHTML = sc.simplifyChoiceHtml({simplify_available: true, simplify: true, simplify_can_mark: false});
      document.body.appendChild(d);
      sc.bindSimplifyChoice(d, {sessionId: 'nomap'});
      const hidden = () => [...d.querySelectorAll('.sc-mark, .sc-intro, .sc-hint')].every((b) => b.hidden);
      const before = hidden(), helpBefore = d.querySelector('#sc-help').textContent;
      const same = sc.followSimplifyChoice(d, {simplify_can_mark: false});
      const landed = sc.followSimplifyChoice(d, {simplify_can_mark: true});
      const after = [...d.querySelectorAll('.sc-mark, .sc-intro, .sc-hint')].every((b) => !b.hidden);
      const helpAfter = d.querySelector('#sc-help').textContent;
      d.querySelector('.sc-mark').click();
      const pressed = d.querySelector('.sc-mark').getAttribute('aria-pressed');
      const gone = sc.followSimplifyChoice(d, {simplify_can_mark: false});
      const ended = d.querySelector('.sc-mark').getAttribute('aria-pressed');
      const unsaid = sc.followSimplifyChoice(d, {});
      sc.clearSimplifyMarks(); d.remove();
      return {before, helpBefore, same, landed, after, helpAfter, pressed, gone, ended, hiddenAgain: hidden(), unsaid};
    })()""")
    assert out["before"] is True and "mark below" not in out["helpBefore"]
    assert out["same"] is False and out["landed"] is True and out["after"] is True
    assert "the supports and loads you mark below" in out["helpAfter"]
    # a map gone while marking: the marking ends with the buttons
    assert out["pressed"] == "true" and out["gone"] is True and out["ended"] == "false" and out["hiddenAgain"] is True
    assert out["unsaid"] is False                      # a proposal that does not say leaves the buttons as they are


def test_the_stage_brings_the_marking_buttons_once_its_face_map_lands(live):
    # the stage opens while the part is still being named, before its face map is kept: the poll that brings the map
    # brings the buttons (geometry_stage's update follows `simplify_can_mark`)
    import json
    sid = "feasimpmap"
    _open(live, sid, _skin(_tube(R_OUT, R_IN)), _check(simplify_available=True, simplify=True, simplify_can_mark=False))
    shown = f"""(() => [...document.querySelectorAll('#gstage-{sid} .sc-mark')].map((b) => !b.hidden))()"""
    assert live.evaluate(shown) == [False, False]
    assert "mark below" not in _box(live, sid)["text"]
    live.evaluate(f"window.__stages['{sid}'].update({json.dumps(_check(simplify_available=True, simplify=True, simplify_can_mark=True))})")
    assert live.evaluate(shown) == [True, True]
    assert "the supports and loads you mark below" in _box(live, sid)["text"]
    assert_clean(live, "the marking buttons following the face map")


def test_marks_it_could_not_show_are_dropped_by_an_untick_and_kept_through_the_other_choice(live):
    # the line says "untick the box to drop them": unticked by the user and ticked again, the form no longer says it
    # hid marks (so the server does not keep them); a moment on "Mesh my file as uploaded" is not the user's untick
    out = live.evaluate("""(async () => {
      const sc = await import('/static/js/render/simplify_choice.js');
      const make = () => {
        const d = document.createElement('div');
        d.innerHTML = `<input type="checkbox" class="rc-asis-box">` +
          sc.simplifyChoiceHtml({simplify_available: true, simplify: true, simplify_marks_lost: true});
        document.body.appendChild(d);
        sc.bindSimplifyChoice(d, {sessionId: 'lostsid'});
        return d;
      };
      const box = (d) => d.querySelector('input[name="fea-simplify"]');
      const a = make();
      const before = sc.readSimplifyChoice(a).simplify_marks_lost === true;
      box(a).click(); box(a).click();                                   // the user unticks, then ticks again
      const afterUntick = sc.readSimplifyChoice(a);
      a.remove();
      const b = make();
      b.querySelector('.rc-asis-box').click(); b.querySelector('.rc-asis-box').click();   // a moment as uploaded
      const afterOther = sc.readSimplifyChoice(b);
      b.remove();
      sc.clearSimplifyMarks();
      return {before, untick: [afterUntick.simplify, afterUntick.simplify_marks_lost === true],
              other: [afterOther.simplify, afterOther.simplify_marks_lost === true]};
    })()""")
    assert out == {"before": True, "untick": [True, False], "other": [True, True]}


def test_the_help_says_the_budget_the_deployment_runs_from_a_placeholder(live):
    # the budget is a placeholder in the words, never a phrase replaced: rewording the help cannot leave 0.1% beside a
    # deployment that runs another; with none served, the shipped 0.1%
    out = live.evaluate("""(async () => {
      const sc = await import('/static/js/render/simplify_choice.js');
      return {given: sc.simplifyHelp(0.2), none: sc.simplifyHelp(undefined), raw: sc.SIMPLIFY_WORDS.help};
    })()""")
    assert "together change stiffness by under 0.2%." in out["given"] and "0.1%" not in out["given"]
    assert "under 0.1%." in out["none"]
    assert "{budget}" in out["raw"] and "{budget}" not in out["given"] + out["none"]
