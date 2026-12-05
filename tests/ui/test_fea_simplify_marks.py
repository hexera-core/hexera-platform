# Responsibility: Verify marking where the part is held and loaded for CAD simplification on the FEA stage: shown only
# once "Simplify for faster solves" is ticked, a click on the part before Proceed marks a face for the role that is on
# (never a chat chip), and the confirmation carries both lists - or neither, when the box is unticked again.
# Boundaries: the shipped stage in a real browser on a tube skin built through the worker's own code; the server's
# face lookup and the confirmation are stood in for.
from __future__ import annotations

import json

import pytest
from conftest import assert_clean
from test_face_pick import _click, _face
from test_fea_stage_simplify import _check
from test_geometry_stage_open_ends import R_IN, R_OUT, _skin, _tube

pytestmark = pytest.mark.ui


def _open(live, sid: str, *, offered: bool = True, **proposal) -> None:
    live.evaluate("""(async () => {
      const SKIN = __SKIN__, CHECK = __CHECK__, FACE = __FACE__;
      const real = window.fetch.bind(window);
      const json = (x) => Promise.resolve(new Response(JSON.stringify(x), {status: 200, headers: {'Content-Type': 'application/json'}}));
      window.__asked = []; window.__seq = 0;
      window.fetch = (u, o) => {
        const s = String(u);
        if (s.includes('/geometry/__S__/check/skin')) return json(SKIN);
        if (s.includes('/geometry/__S__/check/faces/at')) {
          window.__asked.push(JSON.parse(o.body));
          if (window.__seq) { window.__seq++; return json({...FACE, id: 'Face_' + window.__seq, label: 'Face ' + window.__seq}); }
          return json(FACE);
        }
        if (s.includes('/geometry/__S__/check/faces/by-id/')) {
          window.__byid = (window.__byid || []).concat([decodeURIComponent(s.split('/by-id/')[1])]);
          if (window.__byidStatus) return Promise.resolve(new Response(JSON.stringify({detail: 'no'}),
            {status: window.__byidStatus, headers: {'Content-Type': 'application/json'}}));
          return json(FACE);
        }
        return real(u, o);
      };
      window.__confirmed = window.__confirmed || {};
      window.__chips = await import('/static/js/shell/chips.js');
      const { openGeometryStage } = await import('/static/js/viewer/geometry_stage.js');
      await openGeometryStage('__S__', CHECK,
        async (body) => { window.__confirmed['__S__'] = body; return {message: 'ok'}; },
        {anchorEl: document.getElementById('stage'), fallback: () => {}});
    })()""".replace("__SKIN__", json.dumps(_skin(_tube(R_OUT, R_IN))))
                  .replace("__CHECK__", json.dumps(_check(simplify_available=offered, **proposal)))
                  .replace("__FACE__", json.dumps({**_face(), "map": "m1"})).replace("__S__", sid), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{sid}']", timeout=90, what="the stage to initialise")


def _tick(live, sid: str, on: bool) -> None:
    live.evaluate(f"""(() => {{ const c = document.querySelector('#gstage-{sid} input[name="fea-simplify"]');
      if (c.checked !== {str(on).lower()}) c.click(); }})()""")


def _press(live, sid: str, role: str) -> None:
    live.evaluate(f"document.querySelector('#gstage-{sid} .sc-mark[data-role=\"{role}\"]').click()")


def _marks(live, sid: str) -> dict:
    return live.evaluate(f"""(() => {{
      const m = document.querySelector('#gstage-{sid} .sc-marks');
      const ids = (b) => window.__chips.items(b).filter((i) => i.kind === 'face').map((i) => i.value.id);
      return {{shown: !!m && !m.hidden, held: ids('simp-held'), loaded: ids('simp-loaded'), chat: ids('chat'),
               asked: window.__asked.length,
               pressed: [...document.querySelectorAll('#gstage-{sid} .sc-mark[aria-pressed="true"]')].map((b) => b.dataset.role),
               hint: (document.querySelector('#gstage-{sid} .sc-hint') || {{}}).textContent || ''}};
    }})()""")


def _confirm(live, sid: str) -> dict:
    live.evaluate(f"document.querySelector('#gstage-{sid} .gc-proceed').click()")
    live.wait_for(f"window.__confirmed['{sid}']", timeout=30, what="the confirmation to be sent")
    return live.evaluate(f"window.__confirmed['{sid}']")


def test_the_held_and_loaded_faces_are_marked_on_the_part_and_confirmed(live):
    sid = "simpmarks"
    _open(live, sid)
    assert _marks(live, sid)["shown"] is False                    # hidden until the box is ticked
    _tick(live, sid, True)
    assert _marks(live, sid)["shown"] is True
    _click(live, sid)                                              # no role on: a click means what it always did
    assert _marks(live, sid)["asked"] == 0
    _press(live, sid, "held")
    m = _marks(live, sid)
    assert m["pressed"] == ["held"] and "Click faces on the part" in m["hint"]
    _click(live, sid)
    live.wait_for("window.__chips.items('simp-held').length === 1", timeout=10, what="the held face to be marked")
    live.evaluate("window.__seq = 1")                              # the next face is another one
    _press(live, sid, "loaded")
    _click(live, sid)
    live.wait_for("window.__chips.items('simp-loaded').length === 1", timeout=10, what="the loaded face to be marked")
    m = _marks(live, sid)
    assert m["held"] == ["Face_12"] and m["loaded"] == ["Face_2"] and m["chat"] == [] and m["pressed"] == ["loaded"]
    body = _confirm(live, sid)
    assert body["simplify"] is True
    # each with the token of the map the face was read on: the server refuses it on any other map
    assert body["simplify_held"] == [{"id": "Face_12", "label": "Face 12 · round Ø15 mm", "map": "m1"}]
    assert body["simplify_loaded"] == [{"id": "Face_2", "label": "Face 2", "map": "m1"}]
    assert_clean(live, "marking supports and loads for simplification")


def test_a_moment_on_mesh_as_uploaded_never_loses_the_tick_or_the_marks(live):
    # chosen and chosen away from: the box comes back ticked with every face marked, never quietly empty
    sid = "simpmarksasis"
    _open(live, sid)
    _tick(live, sid, True)
    _press(live, sid, "held")
    _click(live, sid)
    live.wait_for("window.__chips.items('simp-held').length === 1", timeout=10, what="the held face to be marked")
    asis = f"document.querySelector('#gstage-{sid} .rc-asis-box')"
    box = f"document.querySelector('#gstage-{sid} input[name=\"fea-simplify\"]')"
    live.evaluate(f"{asis}.click()")
    assert live.evaluate(f"{box}.checked") is False and _marks(live, sid)["held"] == []
    live.evaluate(f"{asis}.click()")
    live.wait_for("window.__chips.items('simp-held').length === 1", timeout=10, what="the mark to come back")
    assert live.evaluate(f"{box}.checked") is True and live.evaluate(f"{box}.disabled") is False
    m = _marks(live, sid)
    assert m["shown"] is True and m["held"] == ["Face_12"]
    body = _confirm(live, sid)
    assert body["simplify"] is True and body["simplify_held"] == [
        {"id": "Face_12", "label": "Face 12 · round Ø15 mm", "map": "m1"}]
    assert_clean(live, "a moment on mesh as uploaded")


def test_unticking_drops_the_marks_and_sends_none(live):
    sid = "simpmarksoff"
    _open(live, sid)
    _tick(live, sid, True)
    _press(live, sid, "held")
    _click(live, sid)
    live.wait_for("window.__chips.items('simp-held').length === 1", timeout=10, what="the held face to be marked")
    _tick(live, sid, False)
    m = _marks(live, sid)
    assert m["shown"] is False and m["held"] == [] and m["pressed"] == []
    body = _confirm(live, sid)
    assert body["simplify"] is False and "simplify_held" not in body and "simplify_loaded" not in body


def test_held_alone_is_sent_so_its_faces_are_kept(live):
    # one role is no load case, but its faces are still kept: the server protects them under the standard load
    sid = "simpheldonly"
    _open(live, sid)
    _tick(live, sid, True)
    _press(live, sid, "held")
    _click(live, sid)
    live.wait_for("window.__chips.items('simp-held').length === 1", timeout=10, what="the held face to be marked")
    body = _confirm(live, sid)
    assert body["simplify"] is True and len(body["simplify_held"]) == 1 and body["simplify_loaded"] == []



def test_a_confirmation_drops_the_marks_so_they_never_outlive_their_part(live):
    sid = "simpdropmarks"
    _open(live, sid)
    _tick(live, sid, True)
    _press(live, sid, "held")
    _click(live, sid)
    live.wait_for("window.__chips.items('simp-held').length === 1", timeout=10, what="the held face to be marked")
    _confirm(live, sid)
    assert live.evaluate("window.__chips.items('simp-held').length") == 0


def test_a_face_marked_held_is_never_moved_or_dropped_by_marking_loads(live):
    sid = "simpboth"
    _open(live, sid)
    _tick(live, sid, True)
    _press(live, sid, "held")
    _click(live, sid)
    live.wait_for("window.__chips.items('simp-held').length === 1", timeout=10, what="the held face to be marked")
    _press(live, sid, "loaded")
    _click(live, sid)                                              # the same face, now marking loads
    live.wait_for("window.__asked.length === 2", timeout=10, what="the second click to be looked up")
    live.wait_for(f"document.querySelector('#gstage-{sid} .sc-hint').textContent.includes('not both')", timeout=10,
                  what="the hint to say a face cannot be both")
    m = _marks(live, sid)
    assert m["held"] == ["Face_12"] and m["loaded"] == []
    live.evaluate("window.__seq = 1")                              # another face: marked, and the hint is its own again
    _click(live, sid)
    live.wait_for("window.__chips.items('simp-loaded').length === 1", timeout=10, what="the loaded face to be marked")
    assert "Click faces on the part" in _marks(live, sid)["hint"]
    _press(live, sid, "held")                                      # back to held: a click on the held face unmarks it
    live.evaluate("window.__seq = 0")
    _click(live, sid)
    live.wait_for("window.__chips.items('simp-held').length === 0", timeout=10, what="the held face to be unmarked")
    assert _marks(live, sid)["loaded"] == ["Face_2"]


def test_marking_left_on_never_follows_the_customer_to_another_part(live):
    # marking held on one part, then another part's stage opens (here one without the box): its clicks are its own
    sid = "simpleave"
    _open(live, sid)
    _tick(live, sid, True)
    _press(live, sid, "held")
    _click(live, sid)
    live.wait_for("window.__chips.items('simp-held').length === 1", timeout=10, what="the held face to be marked")
    assert live.evaluate("import('/static/js/viewer/face_pick.js').then((m) => m.markingRole())") == "simp-held"
    _open(live, "simpother", offered=False)
    assert live.evaluate("import('/static/js/viewer/face_pick.js').then((m) => m.markingRole())") is None
    assert live.evaluate("window.__chips.items('simp-held').length") == 0


def test_a_confirmed_mark_drawn_again_is_lit_on_the_part_and_dropped_with_its_chip(live):
    # the stage drawn again after a confirmation with a held face: the face comes back as a chip AND lit on the part
    # (asked for by its id), and its chip's x takes the light with it, as for a face clicked
    sid = "simpmarksback"
    _open(live, sid, simplify=True,
          simplify_marks={"held": [{"id": "Face_12", "label": "Face 12", "map": "m1"}], "loaded": []})
    live.wait_for("window.__chips.items('simp-held').length === 1", timeout=10, what="the confirmed mark to come back")
    # it keeps the map it was stored against: confirmed on a map checked since, the server refuses it
    assert live.evaluate("window.__chips.items('simp-held')[0].value.map") == "m1"
    live.wait_for("window._vdbg.facepick.lit() >= 1", timeout=10, what="the confirmed mark to be lit")
    assert live.evaluate("window.__byid") == ["Face_12"]
    assert _marks(live, sid)["held"] == ["Face_12"]
    live.evaluate("window.__chips.remove('simp-held', window.__chips.items('simp-held')[0].key)")
    live.wait_for("window._vdbg.facepick.lit() === 0", timeout=10, what="the light to go with the chip")
    assert_clean(live, "a confirmed mark lit again")


def test_restored_marks_wait_for_their_own_part_when_another_parts_stage_binds_first(live):
    # the form brought this part's confirmed marks back before any stage was up; another part's stage bound first must
    # leave them waiting - not spend them, so that this part's own stage then cleared them as another part's
    sid = "simpmarkswait"
    _open(live, sid, simplify=True)
    asked = live.evaluate("""(async () => {
      const fp = await import('/static/js/viewer/face_pick.js');
      fp.resetFacePick();
      window.__byid = [];
      fp.restoreMark('simp-held', {id: 'Face_12', label: 'Face 12', map: 'm1'}, '__S__');
      const box = document.getElementById('stage');
      fp.bindStage('anotherpart', box, null);
      fp.bindStage('__S__', box, null);
      await new Promise((r) => setTimeout(r, 300));
      return {chips: window.__chips.items('simp-held').map((i) => i.value.id), byid: window.__byid};
    })()""".replace("__S__", sid))
    assert asked == {"chips": ["Face_12"], "byid": ["Face_12"]}


def test_a_confirmed_mark_on_a_started_run_is_left_unlit_without_an_error(live):
    # once the run started the server no longer looks faces up (409): a form drawn again keeps the mark's chip, unlit,
    # and says nothing - never a warning on every redraw
    sid = "simpmarksstarted"
    live.evaluate("""(() => { window.__byidStatus = 409; window.__warned = [];
      const w = console.warn.bind(console); console.warn = (...a) => { window.__warned.push(String(a[0])); w(...a); };
    })()""")
    try:
        _open(live, sid, simplify=True,
              simplify_marks={"held": [{"id": "Face_12", "label": "Face 12", "map": "m1"}], "loaded": []})
        live.wait_for("(window.__byid || []).includes('Face_12')", timeout=10, what="the mark's face to be asked for")
        live.evaluate("new Promise((r) => setTimeout(r, 300))")
        assert live.evaluate("window.__chips.items('simp-held').length") == 1
        assert live.evaluate("window._vdbg.facepick.lit()") == 0
        assert not [w for w in live.evaluate("window.__warned") if "could not be lit" in w]
    finally:
        live.evaluate("window.__byidStatus = 0")


def test_a_confirmed_mark_from_another_map_is_never_lit_on_this_one(live):
    # a check run since may number the faces anew: the server's Face_12 on its map now (m1) can be another face, so a
    # mark made on t9 keeps its chip (the confirmation refuses it, in its own words) but is never lit on the part
    sid = "simpmarksold"
    _open(live, sid, simplify=True,
          simplify_marks={"held": [{"id": "Face_12", "label": "Face 12", "map": "t9"}], "loaded": []})
    live.wait_for("window.__chips.items('simp-held').length === 1", timeout=10, what="the confirmed mark to come back")
    live.wait_for("(window.__byid || []).includes('Face_12')", timeout=10, what="the mark's face to be asked for")
    live.evaluate("new Promise((r) => setTimeout(r, 500))")
    assert live.evaluate("window._vdbg.facepick.lit()") == 0
    assert live.evaluate("window.__chips.items('simp-held')[0].value.map") == "t9"
    assert_clean(live, "a mark from another map")



def test_marking_left_on_never_outlives_the_end_of_the_intake(live):
    # marking held, then the intake ends (another upload resets the face pick: no stage left to compare): the next
    # part's stage must not start with marking on, nor with the last part's marks in its rows
    sid = "simpreset"
    _open(live, sid)
    _tick(live, sid, True)
    _press(live, sid, "held")
    _click(live, sid)
    live.wait_for("window.__chips.items('simp-held').length === 1", timeout=10, what="the held face to be marked")
    live.evaluate("import('/static/js/viewer/face_pick.js').then((m) => m.resetFacePick())")
    assert live.evaluate("import('/static/js/viewer/face_pick.js').then((m) => m.markingRole())") is None
    assert live.evaluate("window.__chips.items('simp-held').length") == 0
    _open(live, "simpafter", offered=False)
    assert live.evaluate("import('/static/js/viewer/face_pick.js').then((m) => m.markingRole())") is None
