# Responsibility: The comparison card in the chat: title, two pictures, what changed old -> new, "Open comparison"
#                 opens the grid on the card's builds, a picture opens its build alone.
# Boundaries: the shipped card module; the registry is stood in for. Button presses go through data-button, as B1's
#             registry routes them.
from __future__ import annotations

import pytest
from conftest import assert_clean
from test_ws_measures_kit import js, open_stage, shot

pytestmark = pytest.mark.ui

PIC = ("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='160' height='120'>"
       "<rect width='160' height='120' fill='%23332f2a'/><ellipse cx='80' cy='60' rx='50' ry='22' fill='%23b0653a'/></svg>")
# exactly as package 03 emits it (contract Card, fixture push_card_compare.json): rows are the label then one value per
# build in ref order; pictures[i] belongs to ref[i]; the button is show_in_viewer
CARD = {"kind": "compare", "ref": [2, 4], "title": "Build #2 vs #4",
        "rows": [["Base size", "5 mm", "4 mm"], ["Growth", "1.2", "1.2"], ["Cells", "4.2 M", "3.4 M"]],
        "more": 0, "buttons": ["show_in_viewer"],
        "pictures": [{"url": PIC, "caption": "Build #2"}, {"url": PIC, "caption": "Build #4"}]}


def _draw(live, card):
    open_stage(live, 1440)
    return live.evaluate(f"""(async () => {{
      const {{ install }} = await import('/static/js/workspace/compare/install.js');
      install(window.__reg, {{}}, {{}});
      const reg = window.__reg.R.cards.compare;
      const el = document.createElement('div');
      el.style.cssText = 'width:360px;padding:14px;border-radius:12px;background:var(--surface-1)';
      document.getElementById('ws07-chat').appendChild(el);
      const card = {js(card)};
      reg.render(el, card, {{}});
      el.addEventListener('click', (e) => {{ const b = e.target.closest('[data-button]');
        if (b) reg.onButton(b.dataset.button, card, {{button: b}}); }});
      window.__card = el;
      return {{title: el.querySelector('.ws-ccard-t').textContent, pics: el.querySelectorAll('img').length,
               head: [...el.querySelectorAll('.ws-ccard-h span')].map((x) => x.textContent),
               rows: [...el.querySelectorAll('.ws-ccard-grid > div:not(.ws-ccard-h)')].map((d) => [...d.children].map((x) => x.textContent)),
               chg: [...el.querySelectorAll('.ws-ccard-grid .chg')].map((x) => x.textContent),
               more: (el.querySelector('.ws-ccard-more') || {{}}).textContent || null,
               buttons: [...el.querySelectorAll('.ws-ccard-btn')].map((b) => [b.dataset.button, b.textContent])}};
    }})()""")


def test_the_card_shows_pictures_changes_and_opens_the_comparison(live):
    got = _draw(live, CARD)
    assert got["title"] == "Build #2 vs #4" and got["pics"] == 2, got
    assert got["head"] == ["", "#2", "#4"], got
    assert got["rows"] == [["Base size", "5 mm", "4 mm"], ["Growth", "1.2", "1.2"], ["Cells", "4.2 M", "3.4 M"]], got
    assert got["chg"] == ["4 mm", "3.4 M"], got
    assert got["more"] is None
    # the record's show_in_viewer opens the comparison of the card's builds (its ref is a list)
    assert got["buttons"] == [["open_comparison", "Open comparison"]]
    live.evaluate("window.__card.querySelector('[data-button=open_comparison]').click(); true")
    live.evaluate("window.__card.querySelectorAll('.ws-ccard-pic')[1].click(); true")
    assert live.evaluate("window.__reg.R.opened") == [["compare", {"builds": [2, 4]}], ["viewer", {"builds": [4]}]]
    live.settle(0.3)
    r = live.evaluate("(() => { const b = window.__card.getBoundingClientRect(); return {x: b.left, y: b.top, width: b.width, height: b.height}; })()")
    shot(live, "compare_card", clip=r)
    assert_clean(live, "the comparison card")


def test_three_builds_no_change_and_the_measure_from_the_pictures(live):
    got = _draw(live, {"kind": "compare", "ref": [2, 4, 6], "title": "Builds #2, #4 and #6",
                       "rows": [["Settings and numbers", "the same", "the same", "the same"]], "more": 0, "buttons": []})
    assert got["title"] == "Builds #2, #4 and #6" and got["pics"] == 0, got
    assert got["head"] == ["", "#2", "#4", "#6"] and got["chg"] == [], got
    assert got["buttons"] == [["open_comparison", "Open comparison"]]
    m = live.evaluate("""(async () => { const { cardMeasure } = await import('/static/js/workspace/compare/card.js');
      return [cardMeasure({pictures: [{url: '/api/v1/parts/s1/builds/2/compare/n2_4-scaled_jacobian-iso.png'}]}),
              cardMeasure({pictures: [{url: '/x.png'}]}) || null, cardMeasure({measure: 'first_layer_mm'})]; })()""")
    assert m == ["scaled_jacobian", None, "first_layer_mm"], m
