# Responsibility: Verify the study screens (package 08) in a real browser: a two-round study played from its own push
# list keeps every card where it began, the swarm cards count what the pushes say, Proceed sends "Proceed" with the
# study as context, another message replaces the waiting Proceed, a row opens its step lines and shows its build,
# and a study read back from the history puts its rounds and end under its card.
# Boundaries: the page is the shipped one (/ui) with the shipped modules; only the registry seam and the workspace API
# are stood in for (a small fake with the seam's names), so these run before and after the seam lands. Asserts what
# the page holds, never pixels.
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.ui

# The stand-in workspace: a chat column (#cc stands in for the chat), a work area for windows, a facts column, and a
# registry with the seam's names (ui/js/workspace/registry.js). `T.play(events)` feeds pushes as the chat stream
# would; a `card` push is drawn at the end of the chat by the card kind's render, as the frame does.
HARNESS = r"""
(async () => {
  document.querySelectorAll('#ws-t').forEach(n => n.remove());
  const root = document.createElement('div');
  root.id = 'ws-t';
  root.style.cssText = 'position:fixed;inset:0;z-index:2147483000;display:grid;'
    + 'grid-template-columns:var(--drawer-w,440px) minmax(0,1fr) 340px;background:var(--canvas);color:var(--text);'
    + 'font-family:var(--sans)';
  root.innerHTML = `
    <div class="t-chat" style="display:flex;flex-direction:column;min-height:0;border-right:1px solid var(--divider)">
      <div class="t-scroll" style="flex:1;min-height:0;overflow-y:auto;padding:18px 18px 8px">
        <div id="t-cc" style="display:flex;flex-direction:column;gap:14px"></div></div>
      <div class="t-composer" data-composer style="padding:8px 12px 14px">
        <div class="t-inner" style="display:flex;gap:6px;padding:8px 10px;border-radius:16px;background:var(--rf-well)">
          <textarea class="t-input" rows="1" style="flex:1;background:transparent;border:0;color:var(--text);
            font:inherit;resize:none" placeholder="Message Opus"></textarea><div class="t-controls"></div></div></div>
    </div>
    <div class="t-work" style="position:relative;min-width:0;min-height:0;overflow:hidden"></div>
    <div class="t-facts" style="min-height:0;overflow-y:auto;border-left:1px solid var(--divider);background:var(--surface-1)"></div>`;
  document.body.appendChild(root);
  const cc = root.querySelector('#t-cc'), work = root.querySelector('.t-work'), facts = root.querySelector('.t-facts');
  const controls = root.querySelector('.t-controls');
  const T = window.__T = {
    cards: {}, windows: {}, panels: {}, pushes: {}, ctx: {}, sent: [], opened: [], intercepts: [], turnFns: [],
    calls: [], downloads: [], api: {},
  };
  const reg = T.reg = {
    registerCard(kind, h) { T.cards[kind] = h; },
    registerWindow(w) { T.windows[w.id] = w; },
    registerSidePanel(id, p) { T.panels[id] = p; },
    onPush(s, fn) { (T.pushes[s] = T.pushes[s] || []).push(fn); },
    openWindow(id, args) {
      T.opened.push([id, args || null]);
      const w = T.windows[id];
      if (!w) return;
      for (const o of Object.values(T.windows)) if (o._el) o._el.hidden = o !== w;
      if (!w._el) { w._el = document.createElement('div'); w._el.className = 't-win t-win-' + id;
        w._el.style.cssText = 'position:absolute;inset:0;overflow:auto'; work.appendChild(w._el); w.mount(w._el, {}); }
      w._el.hidden = false;
      w.show(args || {}, {});
    },
    setContext(c) { T.ctx = c || {}; }, getContext() { return T.ctx; }, onContext() {},
    currentPart() { return { sid: 's1', build: null }; },
    /* registry.emitPush: a card push goes to the frame's Stage.card (main.js), the rest to the listeners */
    emitPush(m) {
      if (m.status === 'card') { T.drawCard(m.card); return true; }
      for (const f of T.pushes[m.status] || []) f(m);
      return true;
    },
    drawCard(el, card) { return T.frameDraw(el, card); },
    css(href) { if (document.querySelector(`link[href="${href}"]`)) return;
      const l = document.createElement('link'); l.rel = 'stylesheet'; l.href = href; document.head.appendChild(l); },
    chat: {
      send(text, opts = {}) { T.sent.push({ text, context: opts.context || null }); },
      interceptSend(fn) { T.intercepts.push(fn); },
      onTurnState(fn) { T.turnFns.push(fn); },
      controlsHost() { return controls; },
      turnRunning() { return false; }, stopTurn() {},
    },
  };
  /* the user types and sends: interceptors first, as the composer does */
  T.type = (text) => { for (const f of T.intercepts) if (f(text)) return; reg.chat.send(text, {}); };
  T.idle = () => { for (const f of T.turnFns) f('idle'); };
  /* as the frame draws a card (registry.drawCard + stage._cardEl): its box, its kind, and data-button presses going to
     the three buttons B1 answers itself, Proceed sending "Proceed" with the card's ref as context */
  const proceedContext = (c) => c.kind === 'version' ? { version: c.ref }
    : (c.kind === 'study' || c.kind === 'family') ? { study: c.ref } : { build: c.ref };
  /* registry.drawCard as B1 wrote it: the box class, the kind, the render, data-button presses */
  T.frameDraw = (el, card) => {
    el.classList.add('ws-card');
    el.dataset.kind = card.kind;
    T.cards[card.kind].render(el, card, {});
    el.addEventListener('click', (ev) => {
      const b = ev.target.closest('[data-button]');
      if (b && b.dataset.button === 'proceed') reg.chat.send('Proceed', { context: proceedContext(card) });
    });
    return el;
  };
  /* Stage.card / stage._cardEl: a new box at the chat's end (or after `at`, as history cards are) */
  T.drawCard = (card, at) => {
    const el = document.createElement('div');
    el.className = 'im assistant im-card';
    if (at) at.after(el); else cc.appendChild(el);
    return T.frameDraw(el, card);
  };
  T.push = (m) => reg.emitPush(m);
  T.play = async (events, each) => { for (const e of events) { T.push(e); if (each) await each(e); } };
  T.message = (text, who = 'assistant') => { const el = document.createElement('div'); el.className = 'im ' + who;
    el.innerHTML = '<div class="txt"></div>'; el.firstChild.textContent = text; cc.appendChild(el); return el; };
  T.mountPanel = (id) => { facts.innerHTML = ''; const el = document.createElement('div'); facts.appendChild(el);
    T.panels[id].mount(el, {}); return el; };
  T.settle = () => new Promise(r => setTimeout(r, 30));
  T.css = (h) => reg.css(h);
  // the frame's card box as workspace.css draws it (B1), so the cards are seen as they will be
  const box = document.createElement('style');
  box.textContent = '.im-card.ws-card{max-width:440px;padding:12px 14px;border-radius:10px;background:var(--surface-1);'
    + 'box-shadow:inset 0 0 0 1px var(--border)}';
  document.head.appendChild(box);
  reg.css('/static/css/ws_studies.css'); reg.css('/static/css/ws_versions.css');
  const fields = [
    {key: 'base_size_mm', label: 'Base size', unit: 'mm', kind: 'setting'},
    {key: 'growth', label: 'Growth', unit: '', kind: 'setting'},
    {key: 'cells', label: 'Cells', unit: '', kind: 'measure', better: 'low'},
    {key: 'worst_shape', label: 'Worst shape', unit: '', kind: 'measure', better: 'high'},
    {key: 'y_plus_est_max', label: 'y+ estimate', unit: '', kind: 'measure', better: 'low'},
    {key: 'cells_across_min', label: 'Cells across', unit: '', kind: 'measure', better: 'high'},
    {key: 'h_mm', label: 'h', unit: 'mm', kind: 'measure'},
  ];
  const rec = (name, fn) => async (...a) => { T.calls.push([name, ...a]); return fn(...a); };
  T.api = {
    fields: rec('fields', async () => ({ fields })),
    getStudy: rec('getStudy', async (sid, id) => (T.studies || {})[id] || null),
    getBuild: rec('getBuild', async (sid, n) => (T.builds || {})[n] || null),
    listVersions: rec('listVersions', async () => T.versions === undefined ? { versions: [] } : T.versions),
    getVersion: rec('getVersion', async (id) => (T.savedVersions || {})[id] || null),
    versionDiff: rec('versionDiff', async (id, from) => (T.diffs || {})[id + '<' + from] || null),
    versionBundle: rec('versionBundle', async (id) => T.bundle === undefined ? { url: '/b/' + id, bytes: 212000000 } : T.bundle),
    deleteVersion: rec('deleteVersion', async (id) => T.deleteResult === undefined ? { ok: true } : T.deleteResult),
  };
  // the page loads the real packages too (B1's plugins.js, on the real registry); they share the one waiting
  // module, so it is wired to this stand-in only after they have loaded
  if (globalThis.__hexeraWorkspacePackages) { try { await globalThis.__hexeraWorkspacePackages; } catch {} }
  const waiting = await import('/static/js/workspace/studies/waiting.js');
  const { installStudies } = await import('/static/js/workspace/studies/install.js');
  const { installVersions } = await import('/static/js/workspace/versions/install.js');
  const { twoRoundStudy } = await import('/static/js/workspace/studies/mock_events.js');
  waiting._reset();
  T.twoRoundStudy = twoRoundStudy;
  T.studiesApi = installStudies(reg, T.api);
  T.versionsApi = installVersions(reg, T.api, { download: (u) => T.downloads.push(u) });
  await T.settle();
  return true;
})()
"""

SHOTS = os.environ.get("WS_SHOTS")


def setup(live) -> None:
    assert live.evaluate(HARNESS) is True
    live.wait_for("document.querySelector('link[href=\"/static/css/ws_studies.css\"]').sheet", what="the study styles")


def text(live, js: str):
    return live.evaluate(js)


def shot(live, name: str, width: int, height: int = 900) -> None:
    """A screenshot for the report, only when WS_SHOTS names a folder."""
    if not SHOTS:
        return
    import base64
    live._send("Emulation.setDeviceMetricsOverride",
               {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False})
    live.settle(0.4)
    data = live._send("Page.captureScreenshot", {"format": "png"})["data"]
    out = Path(SHOTS)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{name}_{width}.png").write_bytes(base64.b64decode(data))
    live._send("Emulation.clearDeviceMetricsOverride", {})


CHAT_ORDER = """[...document.querySelectorAll('#t-cc > .im:not([data-twin])')].map(el => {
  const c = el.querySelector('.sv-card');
  if (!c) return 'msg:' + el.textContent.trim().slice(0, 30);
  if (c.classList.contains('ws-study-card')) return 'start';
  if (c.classList.contains('ws-swarm-card')) return 'round ' + c.dataset.round;
  if (c.classList.contains('ws-end-card')) return 'end';
  return c.className;
})"""


def test_a_two_round_study_plays_in_time_order_with_no_card_moving(live):
    setup(live)
    # play the list one push at a time; record each card the moment it appears and check it never moves after
    result = live.evaluate("""(async () => {
      const T = window.__T, seen = [], moved = [];
      T.message('Find the best shape under 20 M cells.', 'user');
      await T.play(T.twoRoundStudy(), async (e) => {
        await T.settle();
        if (e.status === 'study' && e.study.best && e.study.rounds.length === 1)
          T.message('#9 and #11 are best; searching near them.');
        const now = [...document.querySelectorAll('#t-cc > .im')];
        seen.forEach((el, i) => { if (now[i] !== el) moved.push(i); });
        now.forEach((el, i) => { if (i >= seen.length) seen.push(el); });
      });
      await T.settle();
      return { moved, order: """ + CHAT_ORDER + """ };
    })()""")
    assert result["moved"] == [], result
    assert result["order"] == ["msg:Find the best shape under 20 M", "start", "round 1",
                               "msg:#9 and #11 are best; searching", "round 2", "end"], result

    cards = live.evaluate("""(() => {
      const sw = n => document.querySelector(`.ws-swarm-card[data-round="${n}"]`);
      const rows = n => [...sw(n).querySelectorAll('.ws-sw-row')].map(r => r.querySelector('.ws-sw-main').innerText.replace(/\\s+/g, ' ').trim());
      return {
        h1: sw(1).querySelector('.sv-card-t').textContent, h2: sw(2).querySelector('.sv-card-t').textContent,
        rows1: rows(1), rows2: rows(2),
        foot1: sw(1).querySelector('.ws-sw-foot').textContent, foot2: sw(2).querySelector('.ws-sw-foot').textContent,
        words: [...sw(1).querySelectorAll('.ws-sw-word')].map(w => [w.textContent, w.className]),
        start: document.querySelector('.ws-study-card').innerText.replace(/\\s+/g, ' ').trim(),
        startFolded: document.querySelector('.ws-study-card').classList.contains('ws-folded'),
        end: document.querySelector('.ws-end-card').innerText.replace(/\\s+/g, ' ').trim(),
      };
    })()""")
    # the counts are the pushes': 4 workers in round 1, 3 in round 2, 7 of 8 builds used
    assert cards["h1"] == "Study · Best shape under 20 M · round 1 · 4 workers", cards
    assert cards["h2"] == "Study · Best shape under 20 M · round 2 · 3 workers", cards
    assert cards["rows1"] == [
        "#9 Passed 3.4 M · worst shape 0.21 · y+ estimate 0.90",
        "#10 Passed with notes 6.1 M · worst shape 0.12 · y+ estimate 1.00",
        "#11 Passed 2.9 M · worst shape 0.19 · y+ estimate 1.10",
        "#12 Not delivered layers collapsed at the trailing edge",
    ], cards
    assert cards["rows2"][1] == "#14 Passed 3.4 M · worst shape 0.23 · y+ estimate 0.90", cards
    assert cards["foot1"] == cards["foot2"] == "Best #14 · 7 of 8 builds used", cards
    # status colour on the word only, by its meaning
    assert [w[1].split()[-1] for w in cards["words"]] == ["ws-st-ok", "ws-st-warn", "ws-st-ok", "ws-st-bad"], cards
    assert cards["startFolded"] and "✓ Started · Show the study" in cards["start"], cards
    assert cards["end"].startswith("Study ended · Best shape under 20 M"), cards
    assert "Best #14 Worst shape 0.23 at 3.4 M" in cards["end"], cards
    assert "Highest worst shape that passes every limit." in cards["end"], cards
    assert "7 of 8 builds used" in cards["end"], cards
    for w in (1280, 1440, 1920, 2560):
        shot(live, "study_flow", w)


def test_working_rows_show_the_step_the_bar_and_the_minutes(live):
    setup(live)
    row = live.evaluate("""(async () => {
      const T = window.__T, ev = T.twoRoundStudy();
      await T.play(ev.slice(0, 7)); await T.settle();     // card, waiting, round 1, four workers working
      const r = document.querySelector('.ws-sw-row[data-build="10"]');
      return { text: r.innerText.replace(/\\s+/g, ' ').trim(),
               on: r.querySelectorAll('.ws-sw-bar i.on').length, now: r.querySelectorAll('.ws-sw-bar i.now').length,
               segs: r.querySelectorAll('.ws-sw-bar i').length,
               foot: document.querySelector('.ws-sw-foot').textContent };
    })()""")
    assert row["text"] == "#10 Filling the volume 5 min", row
    assert (row["segs"], row["on"], row["now"]) == (5, 2, 1), row
    assert row["foot"] == "4 of 8 builds used", row
    for w in (1280, 1440, 1920, 2560):
        shot(live, "study_running", w)


def test_proceed_sends_proceed_with_the_study_and_the_card_folds_when_it_starts(live):
    setup(live)
    got = live.evaluate("""(async () => {
      const T = window.__T, ev = T.twoRoundStudy();
      await T.play(ev.slice(0, 2)); await T.settle();
      const hint = document.querySelector('.ws-wait-hint');
      const before = { hint: hint && !hint.hidden ? hint.textContent : null,
                       buttons: [...document.querySelectorAll('.ws-study-card button')].map(b => b.textContent) };
      document.querySelector('.ws-study-card .ws-proceed').click();
      await T.settle();
      const after = { sent: T.sent, hint: !document.querySelector('.ws-wait-hint').hidden,
                      state: document.querySelector('.ws-study-card .sv-card-state').textContent };
      await T.play([ev[2]]); await T.settle();
      return { before, after, folded: document.querySelector('.ws-study-card .sv-card-state').innerText };
    })()""")
    assert got["before"] == {"hint": "Sending a message replaces the waiting Proceed.", "buttons": ["Proceed"]}, got
    assert got["after"]["sent"] == [{"text": "Proceed", "context": {"study": "st_41a"}}], got
    assert got["after"]["hint"] is False and got["after"]["state"] == "Starting…", got
    assert got["folded"].replace("\n", " ").split() == ["✓", "Started", "·", "Show", "the", "study"], got


def test_a_message_replaces_the_waiting_proceed(live):
    setup(live)
    got = live.evaluate("""(async () => {
      const T = window.__T, ev = T.twoRoundStudy();
      await T.play(ev.slice(0, 2)); await T.settle();
      T.type('make it 16 builds');
      await T.settle();
      return { sent: T.sent, proceed: !!document.querySelector('.ws-study-card .ws-proceed'),
               state: document.querySelector('.ws-study-card .sv-card-state').textContent,
               hint: document.querySelector('.ws-wait-hint').hidden };
    })()""")
    # the message goes to Opus as typed; the page reads nothing in it
    assert got["sent"] == [{"text": "make it 16 builds", "context": None}], got
    assert got["proceed"] is False and got["state"] == "Replaced by your message" and got["hint"] is True, got


def test_a_replaced_card_drops_its_wait_and_the_line_under_the_box(live):
    # the one-card rule (05, B1 18 Dec): a newer card took its place; B1 redraws the old one in place as "replaced",
    # with no buttons
    setup(live)
    got = live.evaluate("""(async () => {
      const T = window.__T, ev = T.twoRoundStudy();
      await T.play(ev.slice(0, 2)); await T.settle();
      const before = { proceed: !!document.querySelector('.ws-study-card .ws-proceed'),
                       hint: !document.querySelector('.ws-wait-hint').hidden };
      const was = document.querySelector('.ws-study-card').closest('.im');
      const el = document.createElement('div'); el.className = 'im assistant im-card';
      was.replaceWith(el);
      T.frameDraw(el, { ...ev[0].card, state: 'replaced', buttons: [] }); await T.settle();
      return { before, proceed: !!document.querySelector('.ws-study-card .ws-proceed'),
               hint: document.querySelector('.ws-wait-hint').hidden, cards: document.querySelectorAll('.ws-study-card').length };
    })()""")
    assert got["before"] == {"proceed": True, "hint": True}, got
    assert got["proceed"] is False and got["hint"] is True and got["cards"] == 1, got


def test_a_row_opens_its_step_lines_and_shows_its_build(live):
    setup(live)
    got = live.evaluate("""(async () => {
      const T = window.__T, ev = T.twoRoundStudy();
      T.builds = { 9: { number: 9, status: 'passed', summary: 'Passed at 3.4 M cells; worst shape 0.21 at the flap root.',
        steps: [{ name: 'Getting the machine ready', seconds: 48, reused: false },
                { name: 'Meshing the surface', seconds: 130, reused: false }] } };
      await T.play(ev); await T.settle();
      document.querySelector('.ws-swarm-card[data-round="1"] .ws-sw-row[data-build="9"] .ws-sw-main').click();
      await T.settle(); await T.settle();
      const box = document.querySelector('.ws-swarm-card[data-round="1"] .ws-sw-row[data-build="9"] .ws-sw-steps');
      return { steps: box.hidden ? null : [...box.querySelectorAll('li')].map(l => l.innerText.replace(/\\s+/g, ' ').trim()),
               ctx: T.ctx, opened: T.opened };
    })()""")
    assert got["steps"] == ["Getting the machine ready 48 s", "Meshing the surface 2 min 10 s",
                            "Passed at 3.4 M cells; worst shape 0.21 at the flap root."], got
    assert got["ctx"] == {"build": 9} and got["opened"] == [["viewer", {"builds": [9]}]], got


def test_the_study_panel_says_the_facts_and_the_window_lists_the_rounds(live):
    setup(live)
    got = live.evaluate("""(async () => {
      const T = window.__T, ev = T.twoRoundStudy();
      await T.play(ev.slice(0, 12)); await T.settle();       // round 1 finished, best #9, still running
      const when = T.panels.study.when({});
      const el = T.mountPanel('study'); await T.settle();
      const live1 = el.innerText.replace(/\\s+/g, ' ').trim();
      await T.play(ev.slice(12)); await T.settle();
      const ended = el.innerText.replace(/\\s+/g, ' ').trim();
      document.querySelector('.ws-end-card .ws-show-study').click(); await T.settle();
      const win = document.querySelector('.t-win-study').innerText.replace(/\\s+/g, ' ').trim();
      return { when, live1, ended, win, opened: T.opened };
    })()""")
    assert got["when"] is True, got
    assert got["live1"] == ("STUDY Best shape under 20 M Running Aim Worst shape, as high as possible "
                            "Limits Cells ≤ 20 M y+ estimate ≤ 1.00 Cells across ≥ 3 "
                            "Vary Base size 2–8 mm Growth 1.1–1.3 Budget 4 of 8 builds used "
                            "Best so far #9 · 0.21 at 3.4 M Highest worst shape that passes every limit."), got
    assert "Ended" in got["ended"] and "Best #14 · 0.23 at 3.4 M" in got["ended"] and "7 of 8 builds" in got["ended"], got
    assert got["opened"][-1] == ["study", {"study": "st_41a"}], got
    assert got["win"].startswith("Best shape under 20 M Ended · 7 of 8 builds used Best #14 · Worst shape 0.23"), got
    assert "ROUND 1 4 builds" in got["win"] and "ROUND 2 3 builds" in got["win"], got
    for w in (1280, 1440, 1920, 2560):
        shot(live, "study_window_panel", w)


def test_a_study_from_the_history_puts_its_rounds_and_end_under_its_card(live):
    setup(live)
    got = live.evaluate("""(async () => {
      const T = window.__T, ev = T.twoRoundStudy();
      // the record of the ended study, as GET /studies/{id} would serve it after the pushes
      const last = ev[ev.length - 1].study;
      const rounds = [{ n: 1, why: 'map', workers: ev.slice(7, 11).map(e => e.worker) },
                      { n: 2, why: 'search', workers: ev.slice(16, 19).map(e => e.worker) }];
      T.studies = { st_41a: { ...last, rounds } };
      T.message('Find the best shape under 20 M cells.', 'user');
      const card = T.drawCard(ev[0].card);
      T.message('Here is the plan.');
      for (let i = 0; i < 5; i++) await T.settle();
      return { order: """ + CHAT_ORDER + """,
               proceed: !!document.querySelector('.ws-study-card .ws-proceed'),
               hint: !!document.querySelector('.ws-wait-hint:not([hidden])') };
    })()""")
    assert got["order"] == ["msg:Find the best shape under 20 M", "start", "round 1", "round 2", "end",
                            "msg:Here is the plan."], got
    # an old card never shows a stale Proceed
    assert got["proceed"] is False and got["hint"] is False, got


def test_the_leads_round_cards_and_ours_show_each_round_once(live):
    # 05 sends {kind: "study", ref, round: n} as each round starts; it may come before or after the study push
    setup(live)
    got = live.evaluate("""(async () => {
      const T = window.__T, ev = T.twoRoundStudy();
      const lead = (n) => ({ status: 'card', card: { kind: 'study', ref: 'st_41a', round: n, title: 'Round ' + n } });
      T.message('Find the best shape under 20 M cells.', 'user');
      const seq = [...ev.slice(0, 2), lead(1), ...ev.slice(2, 12), ev[12], lead(2), ...ev.slice(13)];
      await T.play(seq, () => T.settle());
      for (let i = 0; i < 3; i++) await T.settle();
      return { order: """ + CHAT_ORDER + """,
               twins: document.querySelectorAll('#t-cc > [data-twin]').length,
               rounds: document.querySelectorAll('#t-cc > .im:not([data-twin]) .ws-swarm-card').length };
    })()""")
    # round 1: the lead's card came first, ours never drawn; round 2: ours came first, the lead's is the hidden twin
    assert got["order"] == ["msg:Find the best shape under 20 M", "start", "round 1", "round 2", "end"], got
    assert got["rounds"] == 2 and got["twins"] == 1, got


def test_the_leads_round_card_3_s_late_updates_ours_in_place(live):
    setup(live)
    got = live.evaluate("""(async () => {
      const T = window.__T, ev = T.twoRoundStudy();
      await T.play(ev.slice(0, 3)); await T.settle();          // the start card, then round 1 begins
      const ours = document.querySelector('.ws-swarm-card[data-round="1"]').closest('.im');
      const at = [...document.querySelectorAll('#t-cc > .im')].indexOf(ours);
      await T.play(ev.slice(3, 8)); await T.settle();
      await new Promise(r => setTimeout(r, 3000));             // the lead's card for round 1, 3 s late
      T.push({ status: 'card', card: { kind: 'study', ref: 'st_41a', round: 1, title: 'Round 1' } });
      await T.play(ev.slice(8, 11)); await T.settle();
      const shown = [...document.querySelectorAll('#t-cc > .im:not([data-twin]) .ws-swarm-card[data-round="1"]')];
      return { shown: shown.length, same: shown[0] && shown[0].closest('.im') === ours,
               at: [...document.querySelectorAll('#t-cc > .im')].indexOf(ours) === at,
               rows: [...ours.querySelectorAll('.ws-sw-row')].map(r => r.querySelector('.ws-sw-main').innerText.replace(/\\s+/g, ' ').trim()) };
    })()""")
    assert got["shown"] == 1 and got["same"] and got["at"], got
    # later worker pushes still reach the one card
    assert got["rows"][0] == "#9 Passed 3.4 M · worst shape 0.21 · y+ estimate 0.90", got


def test_the_leads_round_card_first_and_ours_never_drawn(live):
    setup(live)
    got = live.evaluate("""(async () => {
      const T = window.__T, ev = T.twoRoundStudy();
      await T.play(ev.slice(0, 2)); await T.settle();
      T.push({ status: 'card', card: { kind: 'study', ref: 'st_41a', round: 1, title: 'Round 1' } });
      await T.play(ev.slice(2, 11)); await T.settle();
      return { cards: document.querySelectorAll('#t-cc .ws-swarm-card[data-round="1"]').length,
               twins: document.querySelectorAll('#t-cc > [data-twin]').length,
               head: document.querySelector('.ws-swarm-card[data-round="1"] .sv-card-t').textContent };
    })()""")
    assert got["cards"] == 1 and got["twins"] == 0, got
    assert got["head"] == "Study · Best shape under 20 M · round 1 · 4 workers", got


def test_a_study_with_no_card_in_this_chat_draws_no_round_card_of_its_own(live):
    # a study first met mid-way (another page, a reconnect): its round cards come from the lead and the history
    setup(live)
    got = live.evaluate("""(async () => {
      const T = window.__T, ev = T.twoRoundStudy();
      await T.play(ev.slice(2, 13)); await T.settle();
      return document.querySelectorAll('#t-cc .ws-swarm-card').length;
    })()""")
    assert got == 0, got


def test_a_reload_puts_the_leads_round_cards_where_the_history_has_them(live):
    setup(live)
    got = live.evaluate("""(async () => {
      const T = window.__T, ev = T.twoRoundStudy();
      const last = ev[ev.length - 1].study;
      const rounds = [{ n: 1, why: 'map', workers: ev.slice(7, 11).map(e => e.worker) },
                      { n: 2, why: 'search', workers: ev.slice(16, 19).map(e => e.worker) }];
      T.studies = { st_41a: { ...last, rounds } };
      T.message('Find the best shape under 20 M cells.', 'user');
      T.drawCard(ev[0].card);
      T.drawCard({ kind: 'study', ref: 'st_41a', round: 1, title: 'Round 1' });
      T.message('#9 and #11 are best; searching near them.');
      T.drawCard({ kind: 'study', ref: 'st_41a', round: 2, title: 'Round 2' });
      T.message('Done: #14 is the best.');
      for (let i = 0; i < 5; i++) await T.settle();
      return { order: """ + CHAT_ORDER + """,
               twins: document.querySelectorAll('#t-cc > [data-twin]').length,
               row: document.querySelector('.ws-swarm-card[data-round="2"] .ws-sw-row[data-build="14"] .ws-sw-main').innerText.replace(/\\s+/g, ' ').trim() };
    })()""")
    assert got["order"] == ["msg:Find the best shape under 20 M", "start", "round 1",
                            "msg:#9 and #11 are best; searching", "round 2", "end", "msg:Done: #14 is the best."], got
    assert got["twins"] == 0 and got["row"] == "#14 Passed 3.4 M · worst shape 0.23 · y+ estimate 0.90", got


def test_the_panel_has_a_loading_and_an_error_state(live):
    setup(live)
    got = live.evaluate("""(async () => {
      const T = window.__T;
      let release;
      T.api.getStudy = () => new Promise(r => { release = r; });
      T.ctx = { study: 'st_x' };
      const el = T.mountPanel('study');
      const loading = !!el.querySelector('.ws-skel');
      release(null); await T.settle();
      return { loading, error: el.innerText.replace(/\\s+/g, ' ').trim() };
    })()""")
    assert got["loading"] is True, got
    assert got["error"] == ("STUDY This study could not be read just now. "
                            "It shows here again when Opus next reports on it."), got


def test_long_names_are_cut_with_a_tooltip(live):
    setup(live)
    got = live.evaluate("""(async () => {
      const T = window.__T, ev = T.twoRoundStudy();
      const long = 'Best worst shape under twenty million cells with the flap deflected and the far field at ten chords';
      for (const e of ev) if (e.study) e.study = { ...e.study, name: long };
      await T.play(ev); await T.settle();
      const t = document.querySelector('.ws-swarm-card .sv-card-t');
      return { cut: t.scrollWidth > t.clientWidth, tip: t.title.split('\\n')[0],
               within: [...document.querySelectorAll('#t-cc .sv-card')].every(c => c.getBoundingClientRect().right
                 <= document.querySelector('#t-cc').getBoundingClientRect().right + 0.5) };
    })()""")
    assert got["cut"] is True and got["tip"].endswith("at ten chords · round 1 · 4 workers"), got
    assert got["within"] is True, got
