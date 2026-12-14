# Responsibility: Verify PLAN-fea-46 in a real browser - on the FEA stage, under "Mesh size", one quiet line for the
# biggest offer to mesh over small features ("2 fillets under 1 mm cost about 40% of the elements. Mesh them at the
# size around them? Stress at them will read less exact.") with one small button; pointing at the line lights those
# faces on the part in the quiet light a picked face keeps (never the fault red); the button sends the offer's own
# words with its faces picked as a note (the notes box's request, nothing else); taken, the line says the size its
# faces really get, with Undo, and Undo takes that note back; "and 1 more" opens the rest. Lengths in the panel's
# unit.
# Boundaries: the faces are the server's own Sizes payload (application/plan_sizes on a made-up plan and face map); the
# offers are a made-up plan view; only the network is stood in for.
from __future__ import annotations

import copy
import json

import pytest
from conftest import assert_clean
from test_geometry_stage_health import _clean, _shot, _skin
from test_geometry_stage_sizes import _check, _sizes

pytestmark = pytest.mark.ui

SESSION = "stage-offers"
FILLETS = "Mesh these 2 fillets at 4 mm, the size around them"
HOLES = "Mesh these 6 holes at 2 mm, the size around them"


def _offers(taken: str = "", held: float = 4.0) -> list[dict]:
    return [{"id": "o1", "kind": "fillet", "count": 2, "words": "2 fillets under {mm:1}", "short": "Fillets under {mm:1}",
             "ask": FILLETS, "faces": ["Face_1", "Face_3"], "saving_pct": 40, "elements_with": 41000,
             "elements_without": 24600, "size_mm": 4.0, "held_mm": held, "taken": taken},
            {"id": "o2", "kind": "hole", "count": 6, "words": "6 holes under {mm:2}", "short": "Holes under {mm:2}",
             "ask": HOLES, "faces": ["Face_2"], "saving_pct": 12, "elements_with": 41000, "elements_without": 36080,
             "size_mm": 2.0, "taken": ""}]


def _with_offers(check: dict, taken: str = "", unit: str = "mm", held: float = 4.0) -> dict:
    c = copy.deepcopy(check)
    c["fea"]["plan"]["offers"] = _offers(taken, held)
    if unit == "in":
        c["proposal"].update(unit="in", unit_basis="user", scale_to_m=0.0254)
    return c


def _open(live, check: dict, sized: bool = True) -> None:
    live.evaluate("""(async () => {
      const SKIN = __SKIN__, SIZES = __SIZES__, HEALTH = __HEALTH__, CHECK = __CHECK__;
      const json = (b) => Promise.resolve(new Response(JSON.stringify(b), {status: 200, headers: {'Content-Type': 'application/json'}}));
      const none = () => Promise.resolve(new Response(JSON.stringify({detail: 'none'}), {status: 404, headers: {'Content-Type': 'application/json'}}));
      window.__sent = [];
      window.__briefs = 0;
      window.addEventListener('hexera:brief', () => { window.__briefs++; });
      const real = window.fetch.bind(window);
      window.fetch = (u, o) => {
        const s = String(u), m = ((o && o.method) || 'GET').toUpperCase();
        if (s.includes('/geometry/__S__/check/skin')) return json(SKIN);
        if (s.includes('/geometry/__S__/check/edge-health')) return json(HEALTH);
        if (s.includes('/geometry/__S__/check/plan-sizes')) return json(SIZES);
        if (s.includes('/geometry/__S__/check/thickness')) return none();
        if (s.includes('/chat/notes')) {
          const body = o && o.body ? JSON.parse(o.body) : null;
          window.__sent.push({method: m, url: s, body});
          if (m === 'POST') return json({session_id: '__S__', brief: {id: 'b1'},
                                         user_notes: [{id: 'n1', text: 'finer at the bore', source: 'console'},
                                                      {id: 'n2', text: body.text, source: 'console', faces: body.faces}]});
          return json({session_id: '__S__', brief: {id: 'b2'}, user_notes: [{id: 'n1', text: 'finer at the bore'}]});
        }
        return real(u, o);
      };
      const { openGeometryStage } = await import('/static/js/viewer/geometry_stage.js');
      window.__stage = await openGeometryStage('__S__', CHECK, async () => ({message: 'ok'}),
        {anchorEl: document.getElementById('stage'), fallback: () => { window.__fellBack = true; }});
    })()""".replace("__SKIN__", json.dumps(_skin())).replace("__SIZES__", json.dumps(_sizes()))
       .replace("__HEALTH__", json.dumps(_clean())).replace("__CHECK__", json.dumps(check))
       .replace("__S__", SESSION), timeout=60)
    if not sized:   # the plan still sizing: no faces to show yet - the part itself
        live.wait_for(f"window._vdbg && window._vdbg['gstage:{SESSION}'] && window.__stage", timeout=90,
                      what="the FEA stage, its plan still sizing")
        return
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{SESSION}'] && window._vdbg['gstage:{SESSION}'].sizes()",
                  timeout=90, what="the FEA stage with its plan's faces")


def _h(live, call: str):
    return live.evaluate(f"window._vdbg['gstage:{SESSION}'].{call}")


def _q(live, sel: str) -> str:
    return f"document.querySelector('#gstage-{SESSION} {sel}')"


def _offer_lines(live) -> list[str]:
    return live.evaluate(f"[...document.querySelectorAll('#gstage-{SESSION} .fea-offer')]"
                         ".filter((e) => e.offsetParent !== null).map((e) => e.textContent.replace(/\\s+/g, ' ').trim())")


def _point(live, sel: str, over: bool) -> None:
    kind = "pointerover" if over else "pointerout"
    live.evaluate(f"{_q(live, sel)}.dispatchEvent(new PointerEvent('{kind}', {{bubbles: true}}))")


def test_the_offer_line_lights_its_faces_and_its_button_sends_the_users_own_ask(live):
    _open(live, _with_offers(_check()))
    # one quiet line under "Mesh size", the biggest offer, one small button; the rest behind "and 1 more"
    assert _offer_lines(live) == ["2 fillets under 1 mm cost about 40% of the elements. Mesh them at the size around "
                                  "them? Stress at them will read less exact. Use the coarser size"]
    order = live.evaluate(f"[...{_q(live, '.fea-plan')}.children].map((e) => e.className)")
    assert order[0] == "rc-row" and order[1] == "fea-offers", order
    assert live.evaluate(f"{_q(live, '.fea-offer-more')}.textContent") == "and 1 more"

    # pointing at the line lights the two fillets' faces in the quiet light a picked face keeps (--pick-kept, never
    # the accent red a fault is drawn in), the rest the part's grey; away, unlit
    _point(live, ".fea-offer", True)
    assert _h(live, "lit()") == ["Face_1", "Face_3"]
    lit, other = _h(live, "litColour('Face_1')"), _h(live, "litColour('Face_2')")
    kept = live.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--pick-kept').trim()")
    want = [int(kept[i:i + 2], 16) for i in (1, 3, 5)]
    assert all(abs(a - b) <= 3 for a, b in zip(lit, want)) and abs(other[0] - other[1]) < 12, (lit, want, other)
    _shot(live, "feature_offers_hover.png")
    _point(live, ".fea-offer", False)
    assert _h(live, "lit()") == []

    # the button: the offer's words with its faces picked, through the notes box - exactly what typing them sends
    live.evaluate(f"{_q(live, '.fea-offer-use')}.click()")
    live.wait_for(f"{_q(live, '.fea-offer-taken')}", timeout=10, what="the offer taken")
    sent = live.evaluate("window.__sent")
    assert [(s["method"], s["url"].split("/api/v1")[-1]) for s in sent] == [("POST", "/chat/notes")], sent
    assert sent[0]["body"] == {"session_id": SESSION, "text": FILLETS,
                               "faces": [{"id": "Face_1", "label": ""}, {"id": "Face_3", "label": ""}]}
    assert live.evaluate("window.__briefs") == 1
    assert _offer_lines(live)[0] == "Fillets under 1 mm: meshed at 4 mm, the size around them. Undo"
    _shot(live, "feature_offers_taken.png")

    # Undo takes that note back (the id the notes box answered with) and the offer is offered again
    live.evaluate(f"{_q(live, '.fea-offer-undo')}.click()")
    live.wait_for(f"!{_q(live, '.fea-offer-taken')}", timeout=10, what="the offer offered again")
    sent = live.evaluate("window.__sent")
    assert (sent[1]["method"], sent[1]["url"].split("/api/v1")[-1]) == ("DELETE", f"/chat/notes/{SESSION}/n2"), sent
    assert _offer_lines(live)[0].startswith("2 fillets under 1 mm cost about 40%")

    # "and 1 more" opens the rest
    live.evaluate(f"{_q(live, '.fea-offer-more')}.click()")
    assert _offer_lines(live)[1] == ("6 holes under 2 mm cost about 12% of the elements. Mesh them at the size around "
                                     "them? Stress at them will read less exact. Use the coarser size")
    assert_clean(live, "the offers")


def test_an_offer_already_taken_reads_as_taken_in_the_panels_unit(live):
    # validity holds the fillets finer than the size around them: the line says the size they really get
    _open(live, _with_offers(_check(), taken="n4", unit="in", held=0.5))
    assert _offer_lines(live)[0] == "Fillets under 0.0394 in: meshed at 0.0197 in, the coarsest they mesh validly. Undo"
    live.evaluate(f"{_q(live, '.fea-offer-undo')}.click()")
    live.wait_for(f"!{_q(live, '.fea-offer-taken')}", timeout=10, what="the offer offered again")
    assert live.evaluate("window.__sent")[0]["url"].endswith(f"/chat/notes/{SESSION}/n4")
    assert _offer_lines(live)[0].startswith("2 fillets under 0.0394 in cost about 40%")
    assert_clean(live, "an offer taken, in inches")


SETTLED_WORDS = "The run sizes the mesh when it starts: the sizes you set, and our rules for the rest."


@pytest.mark.parametrize("go", [False, True], ids=["proceed_pressed", "said_in_words"])
def test_offers_landing_after_the_part_is_confirmed_stay_until_the_run_starts(live, go):
    """PLAN-fea-47 (dev 13 Dec, fillet bracket, "FEA please"): the part confirmed itself in 2 s, its plan and offers
    landed minutes later, and the run had not started - but the size line had settled and the offer was never seen.
    Confirmed before they land, the offers still show until the run starts: under the settled line where the panel
    stays (the stage opened by the user's words), else in one small card on the part. Taking one sends the same note."""
    sizing = _check("sizing")
    if go:
        sizing["go"] = True
    _open(live, sizing, sized=False)
    if not go:
        live.evaluate(f"{_q(live, '.gc-proceed')}.click()")
    live.wait_for(f"{_q(live, '.fea-panel .fea-plan-words')}.textContent === {json.dumps(SETTLED_WORDS)}",
                  timeout=30, what="the size line settled at Proceed")
    assert _offer_lines(live) == []
    landed = {**_with_offers(_check()), "confirmed": {"unit": "mm"}, **({"go": True} if go else {})}
    live.evaluate(f"window.__stage.update({json.dumps(landed)})")
    first = ("2 fillets under 1 mm cost about 40% of the elements. Mesh them at the size around them? Stress at them "
             "will read less exact. Use the coarser size")
    assert _offer_lines(live) == [first]
    seen = live.evaluate(f"""(() => {{ const o = [...document.querySelectorAll('#gstage-{SESSION} .fea-offer')]
        .find((e) => e.offsetParent !== null); const card = {_q(live, '.iv-offers')};
      return {{inCard: !!o.closest('.iv-offers'), inPanel: !!o.closest('.fea-panel'), card: !card.hidden,
               head: (card.querySelector('.iv-offers-h') || {{}}).textContent || '',
               panel: {_q(live, '.fea-panel')}.offsetParent !== null,
               words: {_q(live, '.fea-panel .fea-plan-words')}.textContent}}; }})()""")
    if go:      # the panel stays as the information tab: the offers under its settled line, no second card
        assert seen["inPanel"] and not seen["card"] and seen["panel"], seen
    else:       # the panel gone: one small card on the part
        assert seen["inCard"] and seen["card"] and not seen["panel"], seen
        assert seen["head"] == "Before the run starts", seen
    assert seen["words"] == SETTLED_WORDS, seen
    # a poll that brings the same plan redraws nothing
    live.evaluate(f"window.__stage.update({json.dumps(landed)})")
    assert _offer_lines(live) == [first]
    _shot(live, f"feature_offers_after_confirm_{'words' if go else 'pressed'}.png")
    # the button: the same note as on the panel before Proceed
    live.evaluate(f"[...document.querySelectorAll('#gstage-{SESSION} .fea-offer-use')].find((e) => e.offsetParent !== null).click()")
    live.wait_for(f"[...document.querySelectorAll('#gstage-{SESSION} .fea-offer-taken')].some((e) => e.offsetParent !== null)",
                  timeout=10, what="the offer taken")
    sent = live.evaluate("window.__sent")
    assert [(x["method"], x["url"].split("/api/v1")[-1]) for x in sent] == [("POST", "/chat/notes")], sent
    assert sent[0]["body"]["text"] == FILLETS
    assert _offer_lines(live)[0] == "Fillets under 1 mm: meshed at 4 mm, the size around them. Undo"
    # the next poll says it taken (the note is in): it stays taken
    taken = {**_with_offers(_check(), taken="n2"), "confirmed": {"unit": "mm"}, **({"go": True} if go else {})}
    live.evaluate(f"window.__stage.update({json.dumps(taken)})")
    assert _offer_lines(live)[0] == "Fillets under 1 mm: meshed at 4 mm, the size around them. Undo"
    assert_clean(live, "offers after the part is confirmed")


def test_no_offer_no_line(live):
    _open(live, _check())
    assert live.evaluate(f"{_q(live, '.fea-offers')}") is None
    assert_clean(live, "a plan with no offer")
