# Responsibility: Verify a reload in the middle of the questionnaire draws the stored conversation on the one drawing path, with the open step's buttons and the plan card, and leaves the box open on that step.
# Boundaries: the console's own modules in the page; the history is handed in as the server serves it. It reads the DOM.
from __future__ import annotations

import json

import pytest
from conftest import assert_clean

pytestmark = pytest.mark.ui

HISTORY = {"session_id": "s-reload", "job_id": None, "geometry_filename": "bracket.step",
           "messages": [{"role": "assistant", "content": "Geometry received. What are you meshing this for?"},
                        {"role": "user", "content": "FEA"},
                        {"role": "assistant", "content": "What will you analyze?"},
                        {"role": "user", "content": "x", "_synthetic": True}],
           "choices": [{"label": "Static stress", "send": "Static stress", "soon": False}],
           "brief": None}


def test_a_reload_draws_the_conversation_and_its_open_step(live):
    out = live.evaluate("""(async () => {
      const { intakeOrder } = await import('/static/js/core/conversation.js');
      const C = await import('/static/js/shell/composer.js');
      const { Stage } = await import('/static/js/render/stage.js');
      Stage.mount();
      const h = __H__;
      for (const item of intakeOrder(h.messages)) Stage.chat(item.role, item.text);
      C.resumeSession(h.session_id, h, { watch: false });
      return {said: [...document.querySelectorAll('#cc .im .txt, #cc .im .bub')].map(t => t.textContent.trim()),
              buttons: [...document.querySelectorAll('.qc-btn')].map(b => b.textContent),
              label: document.getElementById('file-label').textContent,
              open: !document.getElementById('chat-input').disabled,
              upload: !document.getElementById('step-file-input').disabled};
    })()""".replace("__H__", json.dumps(HISTORY)))
    assert out["said"] == ["Geometry received. What are you meshing this for?", "FEA", "What will you analyze?"], out
    assert out["buttons"] == ["Static stress"] and out["label"] == "bracket.step", out
    assert out["open"] and not out["upload"], out
    assert_clean(live, "a reloaded conversation")


PLAN_LINE = "Here's the plan. Tell me any mesh requirements here, then say go or press Proceed."
CARD = {"purpose": "internal_cfd", "purpose_label": "Internal CFD", "engine_label": "hex core",
        "checks": [{"label": "Boundary names are unique", "status": "pass"}], "plan_line": PLAN_LINE,
        "job_id": "run-1"}


def test_a_reopened_run_keeps_its_plan_card_under_the_plan_line(live):
    # owner, 2026-12-01: the plan card was gone from the chat once the mesh was made ("everything that was in the
    # chat must stay in the chat")
    out = live.evaluate("""(async () => {
      const { Stage } = await import('/static/js/render/stage.js');
      Stage.mount();
      Stage.chat('assistant', 'Geometry received. What are you meshing this for?');
      Stage.chat('assistant', __PLAN__);
      Stage.chat('assistant', 'For the flow through it, I have assumed water - OK, or tell me what to change.');
      Stage.chat('user', 'Proceed');
      Stage.newRun(); Stage.ensureProc();
      Stage.approvedCard(__CARD__, 'other-run');           // another run's card is not this run's
      const other = document.querySelectorAll('.req-card').length;
      Stage.approvedCard(__CARD__, 'run-1');
      const card = document.querySelector('.req-card');
      const before = card.closest('.im').previousElementSibling.querySelector('.txt').textContent.trim();
      return {other, cards: document.querySelectorAll('.req-card').length, before,
              bar: !!document.getElementById('plan-bar'), title: card.querySelector('.rc-h').textContent};
    })()""".replace("__PLAN__", json.dumps(PLAN_LINE)).replace("__CARD__", json.dumps(CARD)))
    assert out["other"] == 0 and out["cards"] == 1, out
    assert out["before"] == PLAN_LINE and out["title"] == "Mesh plan", out
    assert not out["bar"], "an approved card offers no Proceed"


def test_the_live_card_stays_in_the_chat_when_the_run_starts_and_ends(live):
    out = live.evaluate("""(async () => {
      const { Stage } = await import('/static/js/render/stage.js');
      Stage.mount();
      Stage.chat('assistant', __PLAN__);
      Stage.brief({...__CARD__, proceed_ask: __PLAN__}, null, null, () => {});
      Stage.newRun(); Stage.ensureProc();
      Stage.final({pass:true, attempts:1, text:''});
      return document.querySelectorAll('#cc .req-card').length;
    })()""".replace("__PLAN__", json.dumps(PLAN_LINE)).replace("__CARD__", json.dumps(CARD)))
    assert out == 1
