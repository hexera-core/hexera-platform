# Responsibility: Verify ONE CARD WAITS in the shipped page on ?mock=1 (package 02, replaced.js; 05's card_rule): an
#   older card pushed again with state "replaced" (tests/fixtures/workspace/push_card_replaced.json) greys where it
#   first stood, "Replaced" beside its own title, with no button, and no second copy; the plan's replaced card
#   ("Single mesh"), which had no card of its own before, stays where it came, greyed; a reload from the history draws
#   the same. A card still waiting keeps its button. Screenshots at four widths when FEATURE_SHOTS names a folder.
# Boundaries: pushes go through the registry as the chat socket's do (main.js draws them); only ?mock=1 stands in for
#   the server.
from __future__ import annotations

import json

import pytest
from conftest import REPO, assert_clean
from test_ws_chat_flow import FEATURE_SHOTS, _open, _shots

pytestmark = pytest.mark.ui

FIX = REPO / "tests" / "fixtures" / "workspace"
REPLACED = json.loads((FIX / "push_card_replaced.json").read_text())["card"]
WAITING = {**REPLACED, "state": "waiting", "rows": [["Base size", "2 to 8 mm"], ["Builds", "up to 12"]],
           "buttons": ["proceed"]}
VERSION = {"kind": "version", "ref": "vp_3", "title": "Version · Bracket v4", "rows": [["Builds", "#14"]], "more": 0,
           "buttons": ["proceed"], "state": "waiting"}
PLAN = {"kind": "plan", "ref": None, "title": "Single mesh", "rows": [], "more": 0, "buttons": [], "state": "replaced"}

READ = """(from) => [...document.getElementById('cc').children].slice(from).filter((e) => e.checkVisibility())
  .map((e) => {
    if (!e.classList.contains('im-card')) return { what: e.classList.contains('user') ? 'user' : 'opus' };
    const t = e.querySelector('.sv-card-t, .wsc-title, .wsx-title');
    return { what: e.dataset.cardKind, ref: e.dataset.cardRef ?? null, state: e.dataset.cardState ?? null,
             title: t ? t.textContent.replace('Replaced', '').trim() : null,
             tag: [...e.querySelectorAll('.wsx-replaced-tag')].filter((x) => x.checkVisibility()).map((x) => x.textContent),
             buttons: [...e.querySelectorAll('button')].filter((b) => b.checkVisibility()).length,
             faded: getComputedStyle(e).opacity };
  })"""


def _card(got, what):
    return next(g for g in got if g["what"] == what)


def test_a_replaced_card_greys_where_it_stood_live_and_after_a_reload(page, base_url):
    _open(page, base_url)
    # live: the study card waits; the user asks for a version instead; the version card goes up, the study card and the
    # plan are pushed again as replaced
    got = page.evaluate(f"""(async () => {{
      const reg = await import('/static/js/workspace/registry.js');
      const {{ Stage }} = await import('/static/js/render/stage.js');
      const from = document.getElementById('cc').children.length;
      reg.emitPush({{status: 'card', card: {json.dumps(WAITING)}}});
      Stage.chat('user', 'Make it a version of #14 instead');
      reg.emitPush({{status: 'card', card: {json.dumps(VERSION)}}});
      reg.emitPush({json.dumps({"status": "card", "card": REPLACED})});
      reg.emitPush({{status: 'card', card: {json.dumps(PLAN)}}});
      await new Promise((r) => setTimeout(r, 120));
      return ({READ})(from); }})()""")
    assert [g["what"] for g in got] == ["study", "user", "version", "plan"], got
    study, version, plan = _card(got, "study"), _card(got, "version"), _card(got, "plan")
    assert study["state"] == "replaced" and study["tag"] == ["Replaced"] and study["buttons"] == 0, study
    assert study["title"] == "Study · Bracket base size" and float(study["faded"]) < 0.7, study
    assert version["state"] is None and version["buttons"] >= 1 and not version["tag"], version
    assert plan["state"] == "replaced" and plan["title"] == "Single mesh" and plan["tag"] == ["Replaced"], plan
    assert plan["buttons"] == 0
    assert_clean(page, "a replaced card, live")
    if FEATURE_SHOTS:
        _shots(page, "replaced")

    # a reload: the history's cards (the waiting one in its turn, the replaced one in the later turn) draw the same
    reload = page.evaluate(f"""(async () => {{
      const {{ Stage }} = await import('/static/js/render/stage.js');
      document.getElementById('cc').replaceChildren();
      const first = {{...{json.dumps(WAITING)}, ref: 'st_88b2'}};
      const later = {{...{json.dumps(REPLACED)}, ref: 'st_88b2'}};
      const version = {{...{json.dumps(VERSION)}, ref: 'vp_9'}};
      Stage.chat('assistant', 'Here is the study, waiting for your Proceed.', undefined,
                 {{msg: {{role: 'assistant', content: 'x', cards: [first]}}}});
      Stage.chat('user', 'Make it a version of #14 instead');
      Stage.chat('assistant', 'The version is ready to save.', undefined,
                 {{msg: {{role: 'assistant', content: 'y', cards: [version, later]}}}});
      await new Promise((r) => setTimeout(r, 120));
      return ({READ})(0); }})()""")
    kinds = [g["what"] for g in reload]
    assert kinds.count("study") == 1 and kinds.index("study") < kinds.index("user") < kinds.index("version"), reload
    study = _card(reload, "study")
    assert study["state"] == "replaced" and study["tag"] == ["Replaced"] and study["buttons"] == 0, study
    # (the plan's replaced card was drawn live on this page already: the page never draws a pushed card twice)
    assert _card(reload, "version")["state"] is None and _card(reload, "version")["buttons"] >= 1, reload
    assert_clean(page, "a replaced card, reloaded")
