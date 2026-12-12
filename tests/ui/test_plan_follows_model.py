# Responsibility: Verify NOTE-spec17 in a real browser: the plan card is drawn again from the server when the "Your
# model" card is read from new words or edited, and never over a job that is already running.
# Boundaries: the shipped ui/js/shell/composer.js and ui/js/render/model_panel.js only; the network is stood in for.
from __future__ import annotations

import json

RUN = """(async () => {
  const hist = HIST;
  const real = window.fetch;
  window.fetch = async (url, opts) => {
    if (String(url).includes('/api/v1/chat/history/')) return new Response(JSON.stringify(hist), { status: 200, headers: { 'Content-Type': 'application/json' } });
    return real(url, opts);
  };
  try {
    const C = await import('/static/js/shell/composer.js');
    const S = await import('/static/js/core/state.js');
    const drawn = [];
    C.configureComposer({ brief: (b) => drawn.push(b) });
    S.set.sessionId('s-1');
    const told = await C.planAfterModel(SID);
    return { told, drawn };
  } finally { window.fetch = real; }
})()"""


def _run(live, hist: dict, sid: str = "s-1"):
    return live.evaluate(RUN.replace("HIST", json.dumps(hist)).replace("SID", json.dumps(sid)))


def test_the_plan_card_is_drawn_again_with_the_mix_the_model_card_shows(live):
    brief = {"purpose": "structural", "mesh_as": "Shell: 5 parts; solid: Z_Panel"}
    got = _run(live, {"session_id": "s-1", "brief": brief, "job_id": None})
    assert got["told"] is True and got["drawn"] == [brief], got


def test_a_running_jobs_card_is_left_as_it_stands(live):
    got = _run(live, {"session_id": "s-1", "brief": {"purpose": "structural"}, "job_id": "j-9"})
    assert got["told"] is False and got["drawn"] == [], got


def test_another_sessions_model_never_redraws_this_pages_plan(live):
    got = _run(live, {"session_id": "s-2", "brief": {"purpose": "structural"}, "job_id": None}, sid="s-2")
    assert got["told"] is False and got["drawn"] == [], got


COST = """(async () => {
  const S = await import('/static/js/render/stage.js');
  const told = [];
  S.setPlanCostHandler(() => told.push('plan'));
  // the checklist's poll, as Stage draws it: first the reading with no cost, then the cost landed, then the same again
  const answers = [{status: 'reading'}, {status: 'done', rows: [], cost_pending: true},
                   {status: 'done', rows: [], cost: {after: {elements: 120000, plan: {base_mm: 5, from_you: ['sizes']}}}},
                   {status: 'done', rows: [], cost: {after: {elements: 120000, plan: {base_mm: 5, from_you: ['sizes']}}}}];
  const parts = { get: async () => answers.length > 1 ? answers.shift() : answers[0] };
  const el = document.createElement('div'); document.body.appendChild(el);
  const st = Object.create(S.Stage);
  st._pmEl = () => el;
  st._pmDrawIn = () => {}; st._pmPaint = () => {}; st._pbLine = () => {}; st._pmAsked = () => {}; st._pmSay = () => {};
  st.chat = () => {};
  const real = window.setTimeout;
  window.setTimeout = (fn) => real(fn, 0);
  try {
    st._partMatches({status: 'reading'}, parts, '');
    await new Promise((r) => real(r, 300));
  } finally { window.setTimeout = real; clearTimeout(st._pmTimer); }
  return told;
})()"""


def test_the_plan_card_is_drawn_again_once_the_typed_sizes_are_costed(live):
    # NOTE-42 (K01, 11 Dec): the card said "Base size 11.5 mm: our default ... about 360k" after "5 mm" was set
    src = live.evaluate("""(async () => (await (await fetch('/static/js/render/stage.js')).text()))()""")
    assert "export function setPlanCostHandler" in src and "onPlanCost()" in src
    main = live.evaluate("""(async () => (await (await fetch('/static/js/main.js')).text()))()""")
    assert "setPlanCostHandler(() => planAfterModel(getState.sessionId()))" in main
    # the checklist's poll: nothing while it reads or the cost is pending, one redraw when the cost lands
    assert live.evaluate(COST) == ["plan"]


def test_the_model_card_tells_its_listener_when_it_is_read_or_edited(live):
    src = live.evaluate("""(async () => (await (await fetch('/static/js/render/model_panel.js')).text()))()""")
    assert "export function onModelChanged" in src
    assert src.count("tell(sessionId)") >= 2, "after a read of new words and after an edit on the card"
