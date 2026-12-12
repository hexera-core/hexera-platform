# Responsibility: Verify NOTE-spec1/3/5 in a real browser: the chat box is shut until a part is uploaded (it says why);
# on the FEA stage the "Your model" card shows the user's requirements as ROWS grouped by what they are about (the
# whole model, the bolt circle, all parts, one body, several bodies), each with its status (as asked, the next best
# and why, not possible yet and why) and where it came from (said, set by you, proposed); proposed defaults, each
# part's own controls and the deck's lines sit under one "More" fold. Every change goes to the server as paths and
# values: a group of bodies' treatment, a support switched to each bolt, an analysis removed. A row pointed at marks
# its place on the part; a face picked on the part lights its body's rows. The card stays after Proceed. Nothing said:
# no rows, the bodies under More.
# Boundaries: the part is six plates of a box made here as triangles; the card's view is the server's own
# (contracts/model_spec.view over the rules' reading of the prospect's words, verbatim). Only the network is stood in
# for: an edit is recorded and the same view answered.
from __future__ import annotations

import json
import os

import numpy as np
import pytest
from conftest import assert_clean
from test_geometry_stage_open_ends import _skin

pytestmark = pytest.mark.ui

SHOTS = os.environ.get("MODEL_CARD_SHOTS", "")


def _box(x0, y0, z0, x1, y1, z1) -> list:
    p = [(x, y, z) for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)]
    q = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    return [t for a, b, c, d in q for t in ((p[a], p[b], p[c]), (p[a], p[c], p[d]))]


def _satellite() -> np.ndarray:
    """Six 0.6 m plates of a box (metres), bottom and top across X, as the reader test's facts have them."""
    s = 0.6
    tris = (_box(0, 0, 0, 0.012, s, s) + _box(0.588, 0, 0, s, s, s)
            + _box(0.012, 0, 0, 0.588, 0.010, s) + _box(0.012, 0.590, 0, 0.588, s, s)
            + _box(0.012, 0.010, 0, 0.588, 0.590, 0.010) + _box(0.012, 0.010, 0.590, 0.588, 0.590, s))
    return np.asarray(tris, dtype=float)


EXTRA = "\nWe need the first 20 modes. Also add non-structural mass of 2 kg."


def _view(said: bool = True) -> dict:
    from tests.unit.agents.intake.test_model_spec_reader import SATELLITE, satellite_facts

    from meshpipeline.agents.intake import model_spec_reader as R
    from meshpipeline.application.model_spec import boxes_of, centres_of
    from meshpipeline.contracts import model_spec as MS

    facts = satellite_facts()
    spec = R.rules_read([{"text": SATELLITE + EXTRA}], facts) if said else MS.empty()
    v = MS.view(spec, parts=[{"id": b["id"]} for b in facts["bodies"]], centres=centres_of(facts),
                boxes=boxes_of(facts))
    return json.loads(json.dumps({"status": "ready", **v, "said_anything": MS.said_anything(spec), "by": "rules"}))


def _check() -> dict:
    return {"status": "ready", "named": True, "skin": True, "route": "fea", "pictures": [], "proposal": {
        "part": "satellite", "input_kind": "body-surface", "size_mm": [600.0, 600.0, 600.0], "unit": "mm",
        "unit_basis": "file", "notes": [], "openings": [], "faces": [], "holes": []},
        "fea": {"question": "Is this your part and are the units right?", "bodies": 6, "clean": True,
                "clean_summary": "watertight", "single_part_only": "", "can_proceed": True,
                "measure": {"measured": True, "basis": "cad", "thickness_min_mm": 10.0, "thickness_face": "Face_1",
                            "hot_spots": [], "counts": {}, "more": 0, "summary": "no hot spots", "notes": []}}}


def _open(live, sid: str, view: dict, *, part: np.ndarray | None = None, check: dict | None = None) -> None:
    live.evaluate("""(async () => {
      const SKIN = __SKIN__, CHECK = __CHECK__;
      window.__view = __VIEW__; window.__edits = []; window.__reads = 0;
      const real = window.fetch.bind(window);
      const json = (x) => Promise.resolve(new Response(JSON.stringify(x), {status: 200, headers: {'Content-Type': 'application/json'}}));
      window.fetch = (u, o) => {
        const url = String(u), post = o && o.method === 'POST';
        if (url.includes('/geometry/__S__/check/skin')) return json(SKIN);
        if (url.includes('/geometry/__S__/check/model/read')) { window.__reads++; return json(window.__view); }
        if (url.includes('/geometry/__S__/check/model')) {
          if (post) window.__edits.push(JSON.parse(o.body).edits);
          return json(window.__view);
        }
        return real(u, o);
      };
      window.__confirmed = window.__confirmed || {};
      const { openGeometryStage } = await import('/static/js/viewer/geometry_stage.js');
      window.__stages = window.__stages || {};
      window.__stages['__S__'] = await openGeometryStage('__S__', CHECK,
        async (body) => { window.__confirmed['__S__'] = body; return {message: 'ok'}; },
        {anchorEl: document.getElementById('stage'), fallback: () => { window.__fellBack = true; }});
    })()""".replace("__SKIN__", json.dumps(_skin(_satellite() if part is None else part)))
                  .replace("__CHECK__", json.dumps(check or _check()))
                  .replace("__VIEW__", json.dumps(view)).replace("__S__", sid), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{sid}']", timeout=90, what="the FEA stage to initialise")
    live.wait_for(f"!document.querySelector('#gstage-{sid} .ms-card').hidden", timeout=20, what="the model card")


def _card(live, sid: str) -> dict:
    return live.evaluate(f"""(() => {{
      const c = document.querySelector('#gstage-{sid} .ms-card');
      const vis = (el) => !!el && !!el.offsetParent;
      const groups = [...c.querySelectorAll(':scope > .ms-group')].map((g) => ({{
        name: g.querySelector('.ms-gname').textContent,
        rows: [...g.querySelectorAll('.ms-req')].map((r) => ({{
          id: r.dataset.row, what: r.querySelector('.ms-what').title || r.querySelector('.ms-what').textContent, tag: r.querySelector('.ms-tag').textContent,
          why: (r.querySelector('.ms-why') || {{}}).textContent || '', lit: r.classList.contains('lit'),
          ctl: (r.querySelector('.ms-ctl') || {{}}).value || ''}}))}}));
      const more = c.querySelector('details.ms-more');
      return {{hidden: c.hidden, text: c.textContent, groups, moreOpen: more.open,
               more: more.textContent, moreHead: more.querySelector('summary').textContent,
               visible: c.getBoundingClientRect().width > 200, bodies: c.querySelectorAll('.ms-body').length,
               marks: [...document.querySelectorAll('#gstage-{sid} .ms-here')].map((m) => m.textContent),
               markShown: [...document.querySelectorAll('#gstage-{sid} .ms-here .vm-l')]
                 .map((m) => m.getBoundingClientRect().width > 20)}}; }})()""")


def _shot(live, name: str) -> None:
    if not SHOTS:
        return
    import base64
    os.makedirs(os.path.dirname(os.path.join(SHOTS, name)), exist_ok=True)
    data = live._send("Page.captureScreenshot", {"format": "png"})["data"]
    with open(os.path.join(SHOTS, name), "wb") as fh:
        fh.write(base64.b64decode(data))


def _row(card: dict, what: str) -> dict:
    return next(r for g in card["groups"] for r in g["rows"] if r["what"].startswith(what))


def test_the_chat_box_is_shut_until_a_part_is_uploaded(live):
    s = live.evaluate("""(() => { const c = document.getElementById('chat-input');
      return {disabled: c.disabled, says: c.placeholder || ''}; })()""")
    assert s["disabled"] and "upload" in s["says"].lower()
    _shot(live, "01_home_box_shut.png")


def test_the_card_groups_the_requirements_and_sends_each_edit(live):
    sid = "msat"
    _open(live, sid, _view())
    c = _card(live, sid)
    assert c["visible"]
    names = [g["name"] for g in c["groups"]]
    assert names[0] == "Whole model" and "Bolt circle on Bottom plate" in names and "All parts" in names
    assert "Bottom plate" in names and any(n.startswith("Top plate, Side Y") and "2 more" in n for n in names)
    model = c["groups"][0]["rows"]
    assert [r["what"] for r in model][:4] == ["Modal analysis (SOL 103)", "Static analysis (SOL 101)",
                                             "First 20 modes", "Gravity 1 g in X, Y, Z, 3 subcases"]
    assert all(r["tag"] == "said" for r in model[:4])
    hexed = _row(c, "3D solid, hex (swept hexahedra)")
    assert not hexed["why"] and hexed["ctl"] == "solid_hex"            # swept by the model route (NOTE-spec4)
    mass = _row(c, "Also add non-structural mass of 2 kg")
    assert mass["why"].startswith("Not possible yet:")                  # shown, never hidden, never faked
    assert "Held (all 6 DOF) at one centre node" in c["text"]
    # the proposed defaults, each part and the deck: under More, closed
    assert not c["moreOpen"] and c["moreHead"].startswith("More (") and "8-node hexahedra (CHEXA)" in c["more"]
    assert "EIGRL: the first 20 modes" in c["more"] and c["bodies"] == 6
    _shot(live, "02_your_model_rows.png")
    if SHOTS:
        live.evaluate(f"""(() => {{ const c = document.querySelector('#gstage-{sid} .ms-card');
          c.querySelector('details.ms-more').open = true; c.scrollTop = c.scrollHeight; }})()""")
        live.settle(0.3)
        _shot(live, "02b_more_fold.png")
        live.evaluate(f"""(() => {{ const c = document.querySelector('#gstage-{sid} .ms-card');
          c.querySelector('details.ms-more').open = false; c.scrollTop = 0; }})()""")
    # the five shell plates made solid in one change
    shells = _row(c, "Shell (mid-surface)")
    live.evaluate(f"""(() => {{ const s = document.querySelector('#gstage-{sid} [data-row="{shells['id']}"] .ms-ctl');
      s.value = 'solid'; s.dispatchEvent(new Event('change', {{bubbles: true}})); }})()""")
    live.wait_for("window.__edits.length === 1", timeout=10, what="the treatment edit")
    e = live.evaluate("window.__edits[0]")
    assert [x["path"] for x in e] == [f"bodies.Part_{k}.treatment" for k in range(2, 7)]
    assert {x["value"] for x in e} == {"solid"}
    # the support switched to each bolt
    live.evaluate(f"document.querySelector('#gstage-{sid} .ms-way[data-way=\"bolts\"]').click()")
    live.wait_for("window.__edits.length === 2", timeout=10, what="the support edit")
    (e,) = live.evaluate("window.__edits[1]")
    assert e["path"] == "constraints" and e["value"][0]["at"] == "bolts_of:Feature_7" and e["value"][0]["via"] is None
    # static analysis removed
    static = _row(c, "Static analysis")
    live.evaluate(f"document.querySelector('#gstage-{sid} [data-row=\"{static['id']}\"] .ms-x').click()")
    live.wait_for("window.__edits.length === 3", timeout=10, what="the analysis removed")
    assert live.evaluate("window.__edits[2]") == [{"path": "analysis", "value": ["modal"]}]
    # a row pointed at marks its place on the part
    live.evaluate(f"""document.querySelector('#gstage-{sid} [data-row="{hexed['id']}"]')
      .dispatchEvent(new MouseEvent('mouseover', {{bubbles: true}}))""")
    live.wait_for(f"document.querySelectorAll('#gstage-{sid} .ms-here').length === 1", timeout=10, what="the mark")
    shown = _card(live, sid)
    assert shown["marks"] == ["Bottom plate"] and shown["markShown"] == [True]     # its name in sight, not on hover only
    assert live.evaluate(f"window._vdbg['gstage:{sid}'].here()") == 2              # the body tinted and outlined
    _shot(live, "03_row_points_at_the_part.png")
    live.evaluate(f"""document.querySelector('#gstage-{sid} .ms-card')
      .dispatchEvent(new MouseEvent('mouseleave'))""")
    live.wait_for(f"document.querySelectorAll('#gstage-{sid} .ms-here').length === 0", timeout=10, what="mark gone")
    assert live.evaluate(f"window._vdbg['gstage:{sid}'].here()") == 0
    # a face picked on the part lights its body's rows
    live.evaluate("window.dispatchEvent(new CustomEvent('hexera:face-picked', {detail: {id: 'Part_3_Face_2'}}))")
    lit = {r["what"] for g in _card(live, sid)["groups"] for r in g["rows"] if r["lit"]}
    assert {"Aluminium", "Shell (mid-surface)", "1st-order elements"} <= lit and "3D solid, hex (swept hexahedra)" not in lit
    # Proceed: the panel goes, the card stays (words said after it land there) and the words are read again
    reads = live.evaluate("window.__reads")
    live.evaluate(f"document.querySelector('#gstage-{sid} .gc-proceed').click()")
    live.wait_for(f"window.__confirmed['{sid}']", timeout=20, what="the confirmation")
    live.wait_for(f"window.__reads > {reads}", timeout=10, what="the words read after Proceed")
    assert _card(live, sid)["visible"]
    _shot(live, "04_after_proceed.png")
    assert_clean(live, "the model card")


def test_nothing_said_shows_no_rows(live):
    sid = "mquiet"
    _open(live, sid, _view(said=False))
    c = _card(live, sid)
    assert c["groups"] == [] and "Say what it is for" in c["text"] and c["bodies"] == 6
