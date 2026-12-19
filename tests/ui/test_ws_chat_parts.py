# Responsibility: Verify package 02's chat pieces in a real browser, in the page a user is served: a build card draws
#   its rows with the failed word only on a failed check, "N more in Outputs" and at most two buttons; step lines show
#   when three or fewer and fold into one bar that opens when more; the question card and the "About" line; the viewer
#   card for what Opus showed, live and from the history, and its button shows it again; Send during a turn queues
#   the message (greyed, in place) and it goes after the turn, in order; Send now stops the turn and sends; Stop stops.
#   Screenshots at 1280, 1440, 1920 and 2560 px when FEATURE_SHOTS names a folder.
# Boundaries: the modules are loaded into the served page (ui/js/workspace/chat/*); the registry's `chat` is stood in
#   for by a small double with the same names (the frame's own wiring is checked with the seam, test_ws_chat_flow.py).
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.ui

CARD = {"kind": "build", "ref": 6, "title": "Build #6 · Notes",
        "rows": [["Worst shape", "0.08 (limit 0.10)", "failed"], ["Cells", "8.1 M"], ["Layer cover", "97.2 %"],
                 ["Time", "11 min"]],
        "more": 2, "buttons": ["open_outputs", "show_in_viewer"]}
STEP = {"kind": "step", "ref": 14, "title": "Build #14 · Boundary layers",
        "rows": [["Time", "4 min"], ["Layers", "8"], ["First layer", "0.012 mm"]], "more": 0,
        "buttons": ["show_in_viewer"]}
LONG = {"kind": "build", "ref": 9, "title": "Build #9 · Passed", "rows": [
    # (long enough to be cut in any font the machine has: a narrow fallback font fits 70 characters in the card)
    ["Fewest cells across a wall in the thinnest rib of the left bracket arm, counted where the arm meets the mounting plate", "3"], ["Cells", "123 M"]],
    "more": 0, "buttons": []}

LOAD = """(async () => {
  // the chat package's own listeners (the viewer card's "view" push, chat/index.js) are in only once the page's package
  // loader is done: the page is ready before that, and a busy machine pushed the view to nobody (19 Dec, hexsweep-7)
  const names = await (await import('/static/js/workspace/plugins.js')).loaded;
  if (!names.includes('chat')) throw new Error('the chat package did not load: ' + JSON.stringify(names));
  const fc = await import('/static/js/workspace/chat/fact_card.js');
  const sl = await import('/static/js/workspace/chat/step_lines.js');
  const ct = await import('/static/js/workspace/chat/controls.js');
  const vc = await import('/static/js/workspace/chat/view_card.js');
  const reg = await import('/static/js/workspace/registry.js');
  window.__X = {fc, sl, ct, vc, reg};
  // the sheet, loaded before anything is measured (the package may have added its link a moment ago)
  let l = document.querySelector('link[href$="ws_chat.css"]');
  if (!l) { l = document.createElement('link'); l.rel = 'stylesheet'; l.href = '/static/css/ws_chat.css';
    document.head.appendChild(l); }
  for (let i = 0; i < 100 && !(l.sheet && l.sheet.cssRules.length); i++) await new Promise((r) => setTimeout(r, 50));
  const cc = document.getElementById('cc'); cc.innerHTML = '';
  return true;
})()"""

# the registry's chat, stood in for: a send draws the user's bubble and runs a turn until finish() or a stop
CHAT = """(() => {
  const host = () => { let h = document.getElementById('chat-controls'); const b = document.getElementById('send-btn');
    if (!h && b) { h = document.createElement('div'); h.id = 'chat-controls'; h.style.display = 'contents';
      b.insertAdjacentElement('beforebegin', h); } return h; };
  const c = {state: 'idle', fns: [], intercepts: [], sent: [], stops: 0,
    send(text, {context} = {}) { this.sent.push([text, context || null]);
      const g = document.createElement('div'); g.className = 'im user';
      g.innerHTML = '<div class="who">You</div><div class="bub"></div>'; g.querySelector('.bub').textContent = text;
      document.getElementById('cc').appendChild(g); this.set('running'); return Promise.resolve({}); },
    turnRunning() { return this.state === 'running'; },
    onTurnState(fn) { this.fns.push(fn); },
    stopTurn() { this.stops += 1; setTimeout(() => this.set('idle'), 60); return Promise.resolve({ok: true}); },
    interceptSend(fn) { this.intercepts.push(fn); },
    controlsHost: host,
    set(s) { this.state = s; this.fns.forEach((f) => f(s)); },
    // what composer.js does with typed words: a package may take them, else they are sent
    typed(text) { if (this.intercepts.some((f) => f(text) === true)) return 'taken'; this.send(text); return 'sent'; },
  };
  const inp = document.getElementById('chat-input'); inp.disabled = false;
  document.getElementById('send-btn').disabled = false;
  // (the page's own chat package mounted its controls on the real chat; these parts tests drive their own)
  document.querySelectorAll('.wsx-ctl').forEach((e) => e.remove());
  window.__CHAT = c;
  window.__CTL = __X.ct.mountControls({chat: c, getContext: () => ({build: 6}), currentPart: () => ({sid: 's'}),
    stopStudy: () => Promise.resolve({ok: true}), input: () => inp, list: () => document.getElementById('cc')});
  return !!window.__CTL;
})()"""


def _load(live):
    assert live.evaluate(LOAD)


def _card(live, card):
    return live.evaluate(f"""(() => {{
      const el = document.createElement('div'); el.className = 'im assistant im-card';
      document.getElementById('cc').appendChild(el); __X.fc.renderFactCard(el, {json.dumps(card)});
      return [...el.querySelectorAll('.wsx-row')].map((r) => [r.querySelector('dt').textContent,
        r.querySelector('dd').textContent]);
    }})()""")


def test_a_build_card_draws_its_rows_its_more_and_two_buttons(live):
    _load(live)
    rows = _card(live, CARD)
    assert rows == [["Worst shape", "0.08 (limit 0.10) failed"], ["Cells", "8.1 M"], ["Layer cover", "97.2 %"],
                    ["Time", "11 min"]]
    got = live.evaluate("""(() => { const c = document.querySelector('.wsx-card');
      const red = getComputedStyle(document.documentElement).getPropertyValue('--danger').trim();
      const p = document.createElement('span'); p.style.color = red; document.body.appendChild(p);
      const want = getComputedStyle(p).color; p.remove();
      return {title: c.querySelector('.wsx-title').textContent, more: c.querySelector('.wsx-more').textContent,
        moreButton: c.querySelector('.wsx-more').dataset.button || null,
        buttons: [...c.querySelectorAll('.wsx-btn')].map((b) => [b.dataset.button, b.textContent]),
        failRed: getComputedStyle(c.querySelector('.wsx-fail')).color === want,
        valueNotRed: getComputedStyle(c.querySelector('.wsx-row dd')).color !== want,
        cellsNotRed: getComputedStyle(c.querySelectorAll('.wsx-row dd')[1]).color !== want}; })()""")
    assert got["title"] == "Build #6Notes"
    assert got["more"] == "2 more in Outputs" and got["moreButton"] is None     # (Open outputs is the card's button)
    assert got["buttons"] == [["open_outputs", "Open outputs"], ["show_in_viewer", "Show in Viewer"]]
    assert got["failRed"] and got["valueNotRed"] and got["cellsNotRed"]   # status colour only on the failed word


def test_a_long_label_is_cut_with_its_whole_text_in_the_tooltip(live):
    _load(live)
    _card(live, LONG)
    # the card just drawn (the page may hold earlier tests' cards)
    got = live.evaluate("""(() => { const dt = [...document.querySelectorAll('.wsx-card')].at(-1).querySelector('.wsx-row dt');
      return {cut: dt.scrollWidth > dt.clientWidth, tip: dt.title,
              inside: dt.closest('.wsx-card').scrollWidth <= dt.closest('.wsx-card').clientWidth}; })()""")
    assert got["cut"] and got["tip"].startswith("Fewest cells across") and got["inside"]


def test_three_steps_show_and_more_fold_into_one_line_that_opens(live):
    _load(live)
    got = live.evaluate("""(() => {
      const a = document.createElement('div'); a.className = 'im assistant';
      a.innerHTML = '<div class="who">Hexera</div><div class="txt md">Here.</div>';
      const b = a.cloneNode(true); document.getElementById('cc').append(a, b);
      __X.sl.drawSteps(a, ['Read the part', 'Looked at the builds', 'Read the plan']);
      __X.sl.drawSteps(b, ['Read the part', 'Looked at the builds', 'Read the plan', 'Measured the element sizes',
                           'Looked at the worst elements']);
      __X.sl.drawSteps(b, ['again']);   // once only
      const f = b.querySelector('details.wsx-fold');
      const before = f.open;
      const shown = (el) => [...el.querySelectorAll('.wsx-step')].filter((s) => s.checkVisibility()).length;
      return {a: shown(a), aFold: !!a.querySelector('details'),
              summary: [f.querySelector('.wsx-first').textContent, f.querySelector('.wsx-count').textContent],
              before, bShown: shown(b), stepsAboveWords: b.querySelector('.wsx-steps').nextElementSibling.className,
              count: b.querySelectorAll('.wsx-steps').length};
    })()""")
    assert got["a"] == 3 and not got["aFold"]
    assert got["summary"] == ["Read the part", "4 more"] and got["before"] is False and got["bShown"] == 0
    assert got["stepsAboveWords"] == "txt md" and got["count"] == 1
    live.evaluate("document.querySelectorAll('details.wsx-fold summary')[0].click()")
    assert live.evaluate("[...document.querySelectorAll('details.wsx-fold .wsx-step')]"
                         ".filter((s) => s.checkVisibility()).length") == 5


def test_the_answer_and_the_about_line_are_said_in_words(live):
    _load(live)
    assert live.evaluate("__X.sl.aboutWords({build: 14, step: 'Volume & layers', input: 'growth'})") == \
        "About #14 · Volume & layers · growth"
    assert live.evaluate("__X.sl.aboutWords({version: 'v_9c41', study: 'st_41'})") == "About the version"
    assert live.evaluate("__X.sl.aboutWords({})") == ""
    got = live.evaluate("""(() => { const d = document.createElement('div');
      d.innerHTML = __X.sl.answeredHtml('Best shape', 'Aim for fewest cells or best shape?');
      return [d.querySelector('.wsx-q').textContent, d.querySelector('.wsx-answered').textContent]; })()""")
    assert got == ["Aim for fewest cells or best shape?", "You answered: Best shape"]
    assert live.evaluate("__X.sl.answeredHtml(null)") == ""


VIEW = {"window": "viewer", "builds": [14], "colour_by": "y_plus_est", "range": [0, 1.5], "parts": ["Wing"]}
PLOT = {"window": "plot", "builds": [5, 6, 7, 8], "plot": {"kind": "scatter", "x": "base_size_mm", "y": "worst_shape",
                                                          "colour_by": "growth", "builds": [5, 6, 7, 8], "checks": True}}
FIELDS = [{"key": "base_size_mm", "label": "Base size", "unit": "mm", "kind": "setting"},
          {"key": "growth", "label": "Growth", "unit": "", "kind": "setting"},
          {"key": "worst_shape", "label": "Worst shape", "unit": "", "kind": "measure", "better": "high"},
          {"key": "cells", "label": "Cells", "unit": "", "kind": "measure", "better": "low"}]
# the series as the server sends it: #8 has the highest worst shape but fails a check, so #6 is the best point
SERIES = {"points": [{"build": 5, "x": 2, "y": 0.08, "fails": ["Worst shape"]}, {"build": 6, "x": 3, "y": 0.23, "fails": []},
                     {"build": 7, "x": 4, "y": 0.21, "fails": []}, {"build": 8, "x": 8, "y": 0.31, "fails": ["Cells"]}],
          "limits": [{"field": "worst_shape", "op": ">=", "value": 0.1, "label": "limit 0.10"}]}
LINE = {"window": "plot", "plot": {"kind": "line", "x": "base_size_mm", "y": "cells", "checks": True}}
LINE_SERIES = {"points": [{"build": 1, "x": 2, "y": 12800000, "fails": []}, {"build": 2, "x": 4, "y": 3400000, "fails": []},
                          {"build": 3, "x": 8, "y": 900000, "fails": ["Worst shape"]}],
               "limits": [{"field": "cells", "op": "<=", "value": 20000000, "label": "limit 20 M"}]}
HIST = {"window": "plot", "plot": {"kind": "histogram", "builds": [14, 18], "checks": True}}


def test_the_viewer_card_says_what_opus_showed_and_shows_it_again(live):
    _load(live)
    got = live.evaluate(f"""(() => [__X.vc.viewTitle({json.dumps(VIEW)}), __X.vc.viewRows({json.dumps(VIEW)}),
      __X.vc.viewTitle({json.dumps(PLOT)}), __X.vc.viewRows({json.dumps(PLOT)})])()""")
    assert got[0] == "Build #14 in the Viewer"
    assert got[1] == [["Colour by", "y+ estimate"], ["Range", "0 to 1.5"], ["Parts", "Wing"]]
    assert got[2] == "Worst shape against base size · in the Plot"
    assert got[3] == [["Builds", "#5, #6, #7 and #8"], ["Colour by", "Growth"]]
    # live: a view push draws one card where the conversation is; its button sends the same view again to the windows
    got = live.evaluate(f"""(() => {{
      const seen = []; __X.reg.onPush('view', (m) => seen.push(m.show));
      __X.reg.emitPush({{status: 'view', show: {json.dumps(VIEW)}}});
      const cards = () => document.querySelectorAll('#cc .wsx-view-card');
      const c = cards()[cards().length - 1];
      const btn = c.querySelector('[data-button="show_again"]');
      const before = cards().length; btn.click();
      return {{title: c.querySelector('.wsx-head').textContent, btn: btn.textContent, seen: seen.length,
              cardsAfterClick: cards().length - before,
              rows: [...c.querySelectorAll('.wsx-kv-row')].map((r) => [r.querySelector('dt').textContent,
                                                                     r.querySelector('dd').textContent])}}; }})()""")
    assert got == {"title": "Build #14 in the Viewer", "btn": "Show in the Viewer", "seen": 2, "cardsAfterClick": 0,
                   "rows": [["Colour by", "y+ estimate"], ["Range", "0 to 1.5"], ["Parts", "Wing"]]}
    # reload: the history's views come back after their message, once (one already drawn live is not drawn again)
    got = live.evaluate(f"""(() => {{
      const cc = document.getElementById('cc'); cc.innerHTML = '';
      const a = document.createElement('div'); a.className = 'im assistant';
      a.innerHTML = '<div class="who">Hexera</div><div class="txt md">Here it is.</div>'; cc.appendChild(a);
      __X.reg.emitHistoryMessage({{role: 'assistant', content: 'Here it is.', steps: [], cards: [],
                                  views: [{json.dumps(PLOT)}]}}, a);
      const n = a.nextElementSibling;
      return [n && n.classList.contains('wsx-view-card'), n && n.querySelector('.wsx-head').textContent,
              cc.querySelectorAll('.wsx-view-card').length]; }})()""")
    assert got == [True, "Worst shape against base size · in the Plot", 1]


def test_a_plot_card_says_what_is_plotted_its_limit_and_its_best_point(live):
    """09's starter plots came into the chat as "The part in the Plot", one with no rows. A plot card says what is
    plotted, and once the part's series is read: the builds, the limit and the best passing point, as the Plot writes
    them."""
    _load(live)
    got = live.evaluate(f"""(() => {{
      const F = {{fields: {json.dumps(FIELDS)}, series: {json.dumps(SERIES)}}};
      const L = {{fields: {json.dumps(FIELDS)}, series: {json.dumps(LINE_SERIES)}}};
      const H = {{fields: [], hists: [{{measure: 'scaled_jacobian', limit: 0.1, n: 1200, bins: []}}]}};
      return [__X.vc.viewTitle({json.dumps(PLOT)}, F), __X.vc.viewRows({json.dumps(PLOT)}, F),
              __X.vc.viewTitle({json.dumps(LINE)}, L), __X.vc.viewRows({json.dumps(LINE)}, L),
              __X.vc.viewTitle({json.dumps(LINE)}), __X.vc.viewRows({json.dumps(LINE)}),
              __X.vc.viewTitle({json.dumps(HIST)}, H), __X.vc.viewRows({json.dumps(HIST)}, H)]; }})()""")
    assert got[0] == "Worst shape against base size · in the Plot"
    assert got[1] == [["Builds", "#5, #6, #7 and #8"], ["Colour by", "Growth"], ["Limit", "≥ 0.10"],
                      ["Best", "#6 · 0.23 at 3 mm"]]
    assert got[2] == "Cells against base size · in the Plot"
    assert got[3] == [["Builds", "All builds"], ["Limit", "≤ 20 M"], ["Best", "#2 · 3.4 M at 4 mm"]]
    # before the series is read: the title and the builds already, never "The part" and never an empty card
    assert got[4] == "Cells against base size · in the Plot" and got[5] == [["Builds", "All builds"]]
    assert got[6] == "Element shape histogram · in the Plot"
    assert got[7] == [["Builds", "#14 and #18"], ["Limit", "0.10"]]
    # the facts are read as the Plot reads them: the fields, then the series for the command's own axes and builds
    got = live.evaluate(f"""(async () => {{
      const calls = [];
      const api = {{ fields: async (sid) => (calls.push(['fields', sid]), {{fields: {json.dumps(FIELDS)}}}),
                     series: async (sid, spec) => (calls.push(['series', sid, spec]), {json.dumps(SERIES)}),
                     histogram: async (sid, n, m) => (calls.push(['histogram', sid, n, m]), {{limit: 0.1, bins: []}}) }};
      const a = await __X.vc.plotFacts({json.dumps(PLOT)}, {{sid: 's1', api}});
      const h = await __X.vc.plotFacts({json.dumps(HIST)}, {{sid: 's1', api}});
      const none = await __X.vc.plotFacts({json.dumps(PLOT)}, {{sid: null, api}});
      const bad = await __X.vc.plotFacts({json.dumps(PLOT)}, {{sid: 's1', api: {{series: async () => {{ throw new Error('down'); }} }}}});
      return {{calls, rows: __X.vc.viewRows({json.dumps(PLOT)}, a).length, hists: h.hists.length, none, bad}}; }})()""")
    assert got["calls"][0] == ["fields", "s1"]
    assert got["calls"][1] == ["series", "s1", {"kind": "scatter", "x": "base_size_mm", "y": "worst_shape",
                                                "colour_by": "growth", "lines_by": None, "builds": [5, 6, 7, 8],
                                                "checks": True}]
    assert ["histogram", "s1", 14, "scaled_jacobian"] in got["calls"] and got["hists"] == 2
    assert got["rows"] == 4 and got["none"] is None and got["bad"] == {"fields": []}


def test_plain_names_are_hidden_and_a_name_that_says_something_stays(live):
    _load(live)
    got = live.evaluate("""(async () => {
      const cc = document.getElementById('cc');
      const mk = (cls, who) => { const g = document.createElement('div'); g.className = 'im ' + cls;
        g.innerHTML = `<div class="who">${who}</div><div class="txt">x</div>`; cc.appendChild(g); return g; };
      const a = mk('assistant', 'Hexera'), u = mk('user', 'You'), k = mk('assistant', 'Hexera · your request, as understood');
      await new Promise((r) => requestAnimationFrame(() => setTimeout(r, 30)));
      const shown = (g) => g.querySelector('.who').checkVisibility();
      return [shown(a), shown(u), shown(k)]; })()""")
    assert got == [False, False, True]


def test_send_during_a_turn_queues_and_goes_after_it_in_order(live):
    _load(live)
    assert live.evaluate(CHAT)
    live.evaluate("__CHAT.typed('first')")                      # idle: sent at once, a turn starts
    assert live.evaluate("__CHAT.sent.length") == 1
    assert live.evaluate("!document.querySelector('.wsx-stop').hidden")
    assert live.evaluate("__CHAT.typed('second')") == "taken"
    assert live.evaluate("__CHAT.typed('third')") == "taken"
    q = live.evaluate("[...document.querySelectorAll('#cc .wsx-queued .bub')].map((b) => b.textContent)")
    assert q == ["second", "third"]
    assert float(live.evaluate("getComputedStyle(document.querySelector('.wsx-queued')).opacity")) < 1
    assert live.evaluate("document.querySelector('#cc').lastElementChild.classList.contains('wsx-queued')")
    live.evaluate("__CHAT.set('idle')")                         # the turn ends: the first queued one goes
    live.wait_for("__CHAT.sent.length === 2", timeout=3, what="the queued message sent")
    assert live.evaluate("__CHAT.sent[1]") == ["second", {"build": 6}]
    assert live.evaluate("document.querySelectorAll('#cc .wsx-queued').length") == 1   # third waits its turn
    live.evaluate("__CHAT.set('idle')")
    live.wait_for("__CHAT.sent.length === 3", timeout=3, what="the next queued message sent")
    assert live.evaluate("__CHAT.sent.map((s) => s[0])") == ["first", "second", "third"]
    assert live.evaluate("document.querySelectorAll('#cc .wsx-queued').length") == 0


def test_a_queued_message_can_be_taken_back(live):
    _load(live)
    live.evaluate(CHAT)
    live.evaluate("__CHAT.typed('first'); __CHAT.typed('never mind')")
    live.evaluate("document.querySelector('.wsx-unqueue').click()")
    live.evaluate("__CHAT.set('idle')")
    live.settle(0.3)
    assert live.evaluate("__CHAT.sent.map((s) => s[0])") == ["first"]


def test_send_now_stops_the_turn_and_sends(live):
    _load(live)
    live.evaluate(CHAT)
    live.evaluate("__CHAT.typed('first')")
    assert live.evaluate("document.querySelector('.wsx-now').hidden")          # no words: no Send now
    live.evaluate("const i = document.getElementById('chat-input'); i.value = 'stop and do this';"
                  "i.dispatchEvent(new Event('input', {bubbles: true}))")
    assert not live.evaluate("document.querySelector('.wsx-now').hidden")
    live.evaluate("document.querySelector('.wsx-now').click()")
    assert live.evaluate("document.getElementById('chat-input').value") == ""
    live.wait_for("__CHAT.sent.length === 2", timeout=3, what="Send now's message")
    assert live.evaluate("__CHAT.stops") == 1
    assert live.evaluate("__CHAT.sent[1][0]") == "stop and do this"


def test_stop_stops_the_turn_and_says_so_until_it_has(live):
    _load(live)
    live.evaluate(CHAT)
    live.evaluate("__CHAT.typed('first')")
    live.evaluate("document.querySelector('.wsx-stop').click()")
    assert live.evaluate("document.querySelector('.wsx-stop span').textContent") == "Stopping…"
    live.wait_for("__CHAT.state === 'idle' && document.querySelector('.wsx-stop').hidden", timeout=3,
                  what="Stop to end the turn and go")
    assert live.evaluate("__CHAT.stops") == 1


def test_stop_stops_a_running_study_when_no_turn_runs(live):
    _load(live)
    live.evaluate(CHAT)
    live.evaluate("window.__stopped = []; __CTL.setStudy({id: 'st_41', status: 'running'})")
    assert not live.evaluate("document.querySelector('.wsx-stop').hidden")
    assert live.evaluate("document.querySelector('.wsx-stop').getAttribute('aria-label')") == "Stop the study"
    live.evaluate("__CTL.setStudy({id: 'st_41', status: 'stopped'})")
    assert live.evaluate("document.querySelector('.wsx-stop').hidden")


# ------------------------------------------------------------------------------------------------- the pictures
SCENE = """(() => {
  const cc = document.getElementById('cc'); cc.innerHTML = '';
  const u = document.createElement('div'); u.className = 'im user';
  u.innerHTML = '<div class="who">You</div>' + __X.sl.aboutHtml({build: 6}) + '<div class="bub">show me the worst build</div>';
  const a = document.createElement('div'); a.className = 'im assistant';
  a.innerHTML = '<div class="who">Hexera</div><div class="txt md"><p>#6 has the lowest worst shape of the four: 0.08, '
    + 'under the 0.10 limit. #9 is close behind with 0.21 and fewer cells.</p></div>';
  cc.append(u, a);
  __X.sl.drawSteps(a, ['Looked at builds #6, #9, #14', 'Read the checks', 'Compared the worst shapes',
                       'Opened the Viewer']);
  for (const card of __CARDS__) { const el = document.createElement('div'); el.className = 'im assistant im-card';
    cc.appendChild(el); __X.fc.renderFactCard(el, card); }
  const v = document.createElement('div'); v.className = 'im assistant im-card wsx-view-card';
  cc.appendChild(v); __X.vc.renderViewCard(v, __VIEW__);
  const q = document.createElement('div'); q.className = 'im assistant';
  q.innerHTML = '<div class="who">Hexera</div>'
    + __X.sl.answeredHtml('Best shape', 'Should the study aim for fewest cells or best shape?');
  cc.appendChild(q);
  return true;
})()"""


def test_pictures_at_every_width(live):
    folder = os.environ.get("FEATURE_SHOTS")
    if not folder:
        pytest.skip("FEATURE_SHOTS names no folder")
    _load(live)
    out = Path(folder)
    out.mkdir(parents=True, exist_ok=True)
    live.evaluate(SCENE.replace("__CARDS__", json.dumps([CARD, STEP, LONG])).replace("__VIEW__", json.dumps(VIEW)))
    live.evaluate(CHAT)
    live.evaluate("__CHAT.typed('show me the worst build'); __CHAT.typed('then plot shape against base size');"
                  "const i = document.getElementById('chat-input'); i.value = 'stop, compare #6 and #9';"
                  "i.dispatchEvent(new Event('input', {bubbles: true}));")
    live.evaluate("document.querySelector('details.wsx-fold').open = true")
    for w in (1280, 1440, 1920, 2560):
        live._send("Emulation.setDeviceMetricsOverride", {"width": w, "height": 900, "deviceScaleFactor": 1,
                                                          "mobile": False})
        live.settle(0.4)
        clipped = live.evaluate("""[...document.querySelectorAll('.wsx-card, .wsx-ctl, .wsx-steps, .wsx-asked')].filter((e) => {
          const r = e.getBoundingClientRect(); return r.width > 0 && (r.right > innerWidth + 0.5 || r.left < -0.5); }).length""")
        assert clipped == 0, f"something is cut off at {w} px"
        live.evaluate("document.getElementById('cc').lastElementChild.scrollIntoView({block: 'end'})")
        shot = live._send("Page.captureScreenshot", {"format": "png"})
        import base64
        (out / f"ws_chat_{w}.png").write_bytes(base64.b64decode(shot["data"]))
    live._send("Emulation.clearDeviceMetricsOverride", {})


def test_the_best_point_is_the_studys_best_and_ties_go_as_the_study_orders_them(live):
    """The card never names a different best than Opus or the study: a plot of the study's aim names the study's best
    build, even when another build ties it; otherwise builds are ordered as the study orders them
    (study_pick.tie_order): the better value, then fewer cells (none measured goes last), then the newer build. On a
    part with a study, a plot of another number says "Lowest", not "Best"."""
    _load(live)
    tied = {"points": [{"build": 7, "x": 4, "y": 0.23, "fails": []}, {"build": 14, "x": 3.5, "y": 0.23, "fails": []},
                       {"build": 9, "x": 2, "y": 0.31, "fails": ["Cells"]}],
            "limits": [{"field": "worst_shape", "op": ">=", "value": 0.1, "label": "limit 0.10"}]}
    cells = lambda c7, c14: [{"number": 7, "facts": {} if c7 is None else {"cells": c7}},  # noqa: E731
                             {"number": 14, "facts": {} if c14 is None else {"cells": c14}}]
    study = {"id": "st_1", "aim": {"field": "worst_shape", "better": "high"}, "best": {"build": 7, "value": 0.23},
             "started_at": "2026-12-18T05:00:00Z"}
    older = {"id": "st_0", "aim": {"field": "worst_shape", "better": "high"}, "best": {"build": 14, "value": 0.23},
             "started_at": "2026-12-17T05:00:00Z"}
    got = live.evaluate(f"""(() => {{
      const best = (builds, studies) => Object.fromEntries(__X.vc.viewRows({json.dumps(PLOT)},
        {{fields: {json.dumps(FIELDS)}, series: {json.dumps(tied)}, builds, studies}})).Best;
      return {{
        fewer:    best({json.dumps(cells(3400000, 5200000))}, []),
        fewer2:   best({json.dumps(cells(5200000, 3400000))}, []),
        same:     best({json.dumps(cells(3400000, 3400000))}, []),
        unknown:  best({json.dumps(cells(None, None))}, []),
        oneKnown: best({json.dumps(cells(None, 5200000))}, []),
        study:    best({json.dumps(cells(5200000, 3400000))}, [{json.dumps(older)}, {json.dumps(study)}]),
        gone:     best({json.dumps(cells(5200000, 3400000))}, [{{...{json.dumps(study)}, best: {{build: 99}}}}]),
        other: Object.fromEntries(__X.vc.viewRows({json.dumps(LINE)}, {{fields: {json.dumps(FIELDS)},
                                                  series: {json.dumps(LINE_SERIES)}, studies: [{json.dumps(study)}]}})),
      }}; }})()""")
    # #7 and #14 tie at 0.23 (#9 is higher but fails a check): fewer cells wins, whichever build it is
    assert got["fewer"] == "#7 · 0.23 at 4 mm" and got["fewer2"] == "#14 · 0.23 at 3.5 mm"
    # the same cells, or none measured: the newer build; a build with a count goes before one without
    assert got["same"] == got["unknown"] == "#14 · 0.23 at 3.5 mm"
    assert got["oneKnown"] == "#14 · 0.23 at 3.5 mm"
    # the latest study on worst shape says #7: the card says #7, though #14 has fewer cells
    assert got["study"] == "#7 · 0.23 at 4 mm"
    # the study's best is not on this plot: the study's order again
    assert got["gone"] == "#14 · 0.23 at 3.5 mm"
    # cells on a part whose study aims at worst shape: the lowest, never called the best
    assert "Best" not in got["other"] and got["other"]["Lowest"] == "#2 · 3.4 M at 4 mm"
    # the studies and the builds are read with the series
    got = live.evaluate(f"""(async () => {{
      const calls = [];
      const api = {{ fields: async () => ({{fields: []}}), series: async () => ({json.dumps(tied)}),
                     listStudies: async (sid) => (calls.push('studies ' + sid), {{studies: [{json.dumps(study)}]}}),
                     listBuilds: async (sid) => (calls.push('builds ' + sid), {{builds: {json.dumps(cells(1, 2))}}}) }};
      const f = await __X.vc.plotFacts({json.dumps(PLOT)}, {{sid: 's1', api}});
      return [calls.sort(), f.studies.length, f.builds.length]; }})()""")
    assert got == [["builds s1", "studies s1"], 1, 2]


def test_the_best_point_follows_the_study_pick_example_and_only_a_passing_build_is_best(live):
    """05's worked example (study_pick.tie_order): worst shape 0.137 on #2 (5,921 cells), #5 (5,901), #6 (9,910) and
    #8 (5,901) orders #8, #5, #2, #6, so #8 is the best. When no build passes its checks there is no "Best" row."""
    _load(live)
    pts = [{"build": n, "x": n, "y": 0.137, "fails": []} for n in (2, 5, 6, 8)]
    builds = [{"number": n, "facts": {"cells": c}} for n, c in ((2, 5921), (5, 5901), (6, 9910), (8, 5901))]
    failing = {"points": [{**p, "fails": ["Cells"]} for p in pts], "limits": []}
    got = live.evaluate(f"""(() => {{
      const rows = (series, studies) => Object.fromEntries(__X.vc.viewRows({json.dumps(PLOT)},
        {{fields: {json.dumps(FIELDS)}, series, builds: {json.dumps(builds)}, studies}}));
      return {{
        example: rows({json.dumps({"points": pts, "limits": []})}, []).Best,
        none: rows({json.dumps(failing)}, []),
      }}; }})()""")
    assert got["example"] == "#8 · 0.14 at 8 mm"
    assert "Best" not in got["none"], got["none"]

