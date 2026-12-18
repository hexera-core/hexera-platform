# Responsibility: Verify package 02's chat in the shipped page on ?mock=1 (spec F2): Opus's message from the history
#   draws its steps above its words, its build card under it and the answer under its question, and the same again
#   after a reload; a message typed during a turn waits greyed and goes when the turn ends; Send now stops the turn and
#   sends first; Stop asks the server to stop. A live turn reads in the reference chat's order: the user's words, the
#   step lines, the build card and the viewer card pushed during the turn (each once), then Opus's words. Screenshots
#   at 1280/1440/1920/2560 when FEATURE_SHOTS names a folder.
# Boundaries: the page is the shipped one; only ?mock=1 (the shipped mock layer) stands in for the server. The turn's
#   state is set the way composer.js sets it (registry.setTurnState), since the demo part answers at once.
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from conftest import REPO, assert_clean

pytestmark = pytest.mark.ui

HISTORY = json.loads((REPO / "ui" / "js" / "api" / "mock_data" / "history_message.json").read_text())
WIDTHS = (1280, 1440, 1920, 2560)


def _open(page, base_url):
    page.open(f"{base_url}/ui?mock=1", ready="document.getElementById('stage').children.length > 0")
    # (wait_for reads its expression as true or false, and a promise is always true: what must be awaited is
    #  awaited with evaluate)
    assert page.evaluate("(async () => { const m = await import('/static/js/api/mock_workspace.js'); await m.ready; "
                         "return !!m.installed(); })()"), "the mock layer did not install"
    page.wait_for("globalThis.__hexeraWorkspacePackages", timeout=30, what="the workspace packages to start loading")
    assert "chat" in page.evaluate("globalThis.__hexeraWorkspacePackages"), "the chat package did not load"
    # the demo part draws its conversation by itself once it has loaded; that drawing is cleared, and the conversation
    # drawn as main.js openSession draws a reopened one once the packages are in: each stored message in order, an
    # Opus message with its turn's additions (msg), then the composer resumed
    page.wait_for("document.documentElement.dataset.wsDemo === 'ready'", timeout=30, what="the demo part")
    page.evaluate("""(async () => {
      document.getElementById('cc').replaceChildren();
      const { resumeSession } = await import('/static/js/shell/composer.js');
      const { history } = await import('/static/js/api/workspace.js');
      const { Stage } = await import('/static/js/render/stage.js');
      const { intakeOrder } = await import('/static/js/core/conversation.js');
      const h = await history('mock-wing');
      for (const it of intakeOrder(h.messages)) Stage.chat(it.role, it.text, undefined, it.msg ? {msg: it.msg} : null);
      resumeSession('mock-wing', h, {watch: false});
    })()""")
    page.wait_for("!document.getElementById('chat-input').disabled && document.querySelector('#cc .wsx-card')",
                  what="the history to draw")


READ = """(() => {
  const col = [...document.querySelectorAll('#cc > .im')];
  const opus = col.filter((e) => e.querySelector(':scope > .wsx-steps')).at(-1);
  const card = document.querySelector('#cc .wsx-card');
  return {
    order: col.slice(-3).map((e) => e.classList.contains('im-card') ? 'card' : (e.classList.contains('user') ? 'user' : 'opus')),
    steps: opus ? [...opus.querySelectorAll('.wsx-step')].map((s) => s.textContent.trim()) : null,
    // the reference chat's order: the step lines, then the card, then Opus's words
    stepsAboveWords: (() => { const st = opus && opus.querySelector(':scope > .wsx-steps'), cd = document.querySelector('#cc .wsx-card');
      const tx = [...document.querySelectorAll('#cc .im.assistant > .txt')].at(-1);
      return Boolean(st && cd && tx && (st.compareDocumentPosition(cd) & 4) && (cd.compareDocumentPosition(tx) & 4)); })(),
    title: card && card.querySelector('.wsx-title').textContent.replace(/\\s+/g, ' ').trim(),
    rows: card && [...card.querySelectorAll('.wsx-row')].map((r) => [r.querySelector('dt').textContent,
                                                                     r.querySelector('dd').textContent]),
    more: card && card.querySelector('.wsx-more') && card.querySelector('.wsx-more').textContent,
    buttons: card && [...card.querySelectorAll('.wsx-btn')].map((b) => b.textContent),
    answered: [...document.querySelectorAll('#cc .wsx-answered')].map((a) => a.textContent.replace(/\\s+/g, ' ').trim()),
    asked: [...document.querySelectorAll('#cc .wsx-q')].map((q) => q.textContent),
  };
})()"""


def test_the_history_draws_steps_card_and_answer_in_place_and_again_after_a_reload(page, base_url):
    _open(page, base_url)
    first = page.evaluate(READ)
    assert first["steps"] == HISTORY["steps"] and first["stepsAboveWords"]
    card = HISTORY["cards"][0]
    assert first["title"].startswith("Build #14") and "Passed" in first["title"]
    assert first["rows"] == [r[:2] for r in card["rows"]]
    assert first["more"] == f"{card['more']} more in Outputs"
    assert first["buttons"] == ["Open outputs", "Show in Viewer"]
    assert first["answered"] == [f"You answered: {HISTORY['answered']['answer']}"]
    assert first["asked"] == [HISTORY["answered"]["question"]]
    assert "card" in first["order"]
    assert_clean(page, "the chat history")
    _open(page, base_url)                                   # a reload: everything keeps its place
    assert page.evaluate(READ) == first


def test_a_message_during_a_turn_waits_then_goes_and_send_now_and_stop_reach_the_server(page, base_url):
    _open(page, base_url)
    page.evaluate("""(async () => {
      const r = await import('/static/js/workspace/registry.js');
      r.setTurnState('running');
      const inp = document.getElementById('chat-input');
      inp.value = 'then plot shape against base size'; inp.dispatchEvent(new Event('input'));
      document.getElementById('send-btn').click();
    })()""")
    page.wait_for("document.querySelector('#cc .wsx-queued')", what="the message to wait")
    got = page.evaluate("""({sent: window.__wsMock.sent.length,
      queued: [...document.querySelectorAll('#cc .wsx-queued .bub')].map((b) => b.textContent),
      last: document.querySelector('#cc > .im:last-child').classList.contains('wsx-queued'),
      stop: !!document.querySelector('.wsx-ctl.wsx-on')})""")
    assert got == {"sent": 0, "queued": ["then plot shape against base size"], "last": True, "stop": True}
    # Send now: the box's words go first, and the turn is asked to stop
    page.evaluate("""(() => { const inp = document.getElementById('chat-input');
      inp.value = 'stop, compare #6 and #9'; inp.dispatchEvent(new Event('input'));
      [...document.querySelectorAll('.wsx-ctl-btn')].find((b) => /Send now/.test(b.textContent)).click(); })()""")
    page.wait_for("window.__wsMock.calls.some((c) => c.endsWith('/chat/engineer/mock-wing/stop'))",
                  what="Send now to stop the turn")
    if FEATURE_SHOTS:
        _shots(page, "flow_running")
    page.evaluate("(async () => (await import('/static/js/workspace/registry.js')).setTurnState('idle'))()")
    page.wait_for("window.__wsMock.sent.length === 2", what="both waiting messages to go", timeout=20)
    sent = [m["content"] for m in page.evaluate("window.__wsMock.sent")]
    assert sent == ["stop, compare #6 and #9", "then plot shape against base size"]
    assert page.evaluate("document.querySelectorAll('#cc .wsx-queued').length") == 0
    # Stop alone
    n = page.evaluate("window.__wsMock.calls.filter((c) => c.endsWith('/stop')).length")
    page.evaluate("""(async () => { (await import('/static/js/workspace/registry.js')).setTurnState('running');
      [...document.querySelectorAll('.wsx-ctl-btn')].find((b) => /Stop/.test(b.textContent)).click(); })()""")
    page.wait_for(f"window.__wsMock.calls.filter((c) => c.endsWith('/stop')).length === {n + 1}", what="Stop")
    assert_clean(page, "the chat's Stop and Send now")


FEATURE_SHOTS = os.environ.get("FEATURE_SHOTS")


def _shots(page, name):
    import base64
    folder = Path(FEATURE_SHOTS)
    folder.mkdir(parents=True, exist_ok=True)
    for w in WIDTHS:
        page._send("Emulation.setDeviceMetricsOverride", {"width": w, "height": 900, "deviceScaleFactor": 1,
                                                          "mobile": False})
        page.settle(0.4)
        clipped = page.evaluate("""[...document.querySelectorAll('#cc .wsx-card, #cc .wsx-steps, .wsx-ctl')].filter((e) => {
          const r = e.getBoundingClientRect(); return r.width > 0 && (r.right > innerWidth + 0.5 || r.left < -0.5); })
          .map((e) => e.className)""")
        assert not clipped, f"cut off at {w} px: {clipped}"
        shot = page._send("Page.captureScreenshot", {"format": "png"})
        (folder / f"ws_chat_{name}_{w}.png").write_bytes(base64.b64decode(shot["data"]))
    page._send("Emulation.clearDeviceMetricsOverride", {})


def test_screenshots_of_the_history_at_four_widths(page, base_url):
    if not FEATURE_SHOTS:
        pytest.skip("FEATURE_SHOTS names no folder")
    _open(page, base_url)
    _shots(page, "flow_history")


FIX = REPO / "tests" / "fixtures" / "workspace"
REPLY = "Build #14 has the best worst shape so far: 0.23 against the 0.10 limit, at 3.4 M cells. It is in the Viewer, " \
        "coloured by y+ estimate on the wing."


def test_a_live_turn_reads_steps_then_cards_then_words_and_each_card_once(page, base_url):
    _open(page, base_url)
    events = [json.loads((FIX / f).read_text()) for f in ("push_card.json", "push_view.json")]
    msg = {"role": "assistant", "content": REPLY, "steps": ["Read the builds", "Checked #14", "Opened the Viewer"],
           "cards": [events[0]["card"]], "views": [events[1]["show"]], "answered": None}
    got = page.evaluate(f"""(async () => {{
      const {{ Stage }} = await import('/static/js/render/stage.js');
      const {{ play }} = await import('/static/js/api/mock_push.js');
      const cc = document.getElementById('cc'); const from = cc.children.length;
      Stage.chat('user', 'Show me the best build so far');
      await play({json.dumps(events)}, {{gapMs: 20}});
      Stage.chat('assistant', {json.dumps(REPLY)}, undefined, {{msg: {json.dumps(msg)}}});
      await new Promise((r) => setTimeout(r, 50));
      const kind = (e) => e.classList.contains('user') ? 'user' : e.classList.contains('wsx-view-card') ? 'view'
        : e.classList.contains('im-card') ? 'card' : e.querySelector(':scope > .wsx-steps') ? 'steps'
        : e.querySelector(':scope > .txt') ? 'words' : 'other';
      return [...cc.children].slice(from).filter((e) => e.checkVisibility()).map(kind); }})()""")
    assert got == ["user", "steps", "card", "view", "words"]
    assert_clean(page, "a live turn with a card and a view")
    if FEATURE_SHOTS:
        _shots(page, "flow_turn")


def test_the_small_crosses_are_drawn_not_typed_so_no_fallback_font_shows(page, base_url):
    _open(page, base_url)
    got = page.evaluate("""(() => {
      const host = document.getElementById('input-bar') || document.body;
      return ['box-chip-x', 'wsx-unqueue'].map((cls) => {
        const b = document.createElement('button'); b.type = 'button'; b.className = cls; b.textContent = '\u2715';
        host.appendChild(b);
        const cs = getComputedStyle(b), a = getComputedStyle(b, '::before'), z = getComputedStyle(b, '::after');
        const r = { family: cs.fontFamily, size: cs.fontSize, bar: a.width, cross: a.transform !== z.transform,
                    width: b.getBoundingClientRect().width };
        b.remove(); return r; }); })()""")
    for one in got:
        assert one["family"].lstrip('"').startswith("Geist") and one["size"] == "0px"
        assert one["bar"] == "9px" and one["cross"] and one["width"] >= 16


FOLD_WORDS = "compare #6 and #9 at the root\nthen plot worst shape against base size\nand keep the y+ estimate under 1"


def test_a_card_that_lands_while_words_sit_in_the_box_is_in_view(page, base_url):
    """pkg 10, round 1: a card that came while text sat in the box stayed below the fold. The reader is at the newest
    line, types three lines (the box grows), and a build card and a "Start a study?" card land: both are fully in
    view, Proceed included."""
    _open(page, base_url)
    build = json.loads((FIX / "push_card.json").read_text())
    for w in (1280, 1440):
        # the card pkg 10 saw hidden: "Start a study?" with its Proceed (08's card push), a study of its own each time
        ask = {"status": "card", "card": {"kind": "study", "ref": f"st_fold_{w}", "title": "Start a study?", "rows": [
            ["Aim", "Worst shape, as high as possible"], ["Limits", "Cells ≤ 20 M · y+ estimate ≤ 1"],
            ["Vary", "Base size 2–8 mm · Growth 1.1–1.3"], ["Budget", "8 builds · about 40 min (8 at once)"]],
            "more": 0, "buttons": ["proceed"]}}
        events = [{**build, "card": {**build["card"], "ref": 140 + w}}, ask]
        page._send("Emulation.setDeviceMetricsOverride", {"width": w, "height": 900, "deviceScaleFactor": 1,
                                                          "mobile": False})
        page.settle(0.3)
        got = page.evaluate(f"""(async () => {{
          const {{ play }} = await import('/static/js/api/mock_push.js');
          const s = document.querySelector('#stage > .scroll'), box = document.getElementById('chat-input');
          s.scrollTop = s.scrollHeight; await new Promise((r) => setTimeout(r, 120));
          box.disabled = false; box.focus(); box.value = {json.dumps(FOLD_WORDS)};
          box.dispatchEvent(new Event('input', {{bubbles: true}}));
          await new Promise((r) => setTimeout(r, 120));
          const before = document.getElementById('cc').children.length;
          await play({json.dumps(events)}, {{gapMs: 30}});
          await new Promise((r) => setTimeout(r, 400));
          const view = s.getBoundingClientRect();
          const added = [...document.getElementById('cc').children].slice(before).filter((e) => e.checkVisibility());
          const go = [...document.querySelectorAll('#cc button')].filter((b) => /Proceed/.test(b.textContent)).at(-1);
          const gr = go && go.getBoundingClientRect();
          return {{ added: added.length, words: box.value === {json.dumps(FOLD_WORDS)},
            proceed: Boolean(gr && gr.height > 0 && gr.bottom <= view.bottom + 1 && gr.top >= view.top - 1),
            out: added.map((e) => e.getBoundingClientRect()).filter((r) => r.bottom > view.bottom + 1 || r.top < view.top - 1).length }};
        }})()""")
        assert got["added"] >= 2 and got["words"] and got["proceed"], f"{w} px: {got}"
        assert got["out"] == 0, f"{w} px: {got}"
    page._send("Emulation.clearDeviceMetricsOverride", {})


def test_plot_cards_on_the_demo_part_say_what_is_plotted_with_its_limit_and_best_point(page, base_url):
    """The three plots 09's starters make, shown through view pushes on the demo part: each card names what is plotted
    and, from the part's own series, its limit and best point (no builds listed: "All builds", as the Plot's header
    says it)."""
    _open(page, base_url)
    # a plot shown opens the Plot window, and the frame keeps the open windows per part (localStorage): the page is
    # left as it was found, so the tests after this one open on the viewer as before
    kept = page.evaluate("JSON.stringify(Object.fromEntries(Object.entries(localStorage)))")
    try:
        _plot_cards(page)
    finally:
        page.evaluate(f"""(() => {{ localStorage.clear();
          for (const [k, v] of Object.entries({kept})) localStorage.setItem(k, v); }})()""")


def _plot_cards(page):
    shows = [{"window": "plot", "plot": {"kind": "scatter", "x": "base_size_mm", "y": "worst_shape", "colour_by": "growth",
                                         "checks": True}},
             {"window": "plot", "plot": {"kind": "line", "x": "base_size_mm", "y": "cells", "checks": True}},
             {"window": "plot", "plot": {"kind": "histogram", "builds": [14, 18], "checks": True}}]
    got = page.evaluate(f"""(async () => {{
      const reg = await import('/static/js/workspace/registry.js');
      for (const show of {json.dumps(shows)}) reg.emitPush({{status: 'view', show}});
      const cards = () => [...document.querySelectorAll('#cc .wsx-view-card')].slice(-3);
      const done = () => cards().length === 3 && cards().slice(0, 2).every((c) => /Best|Lowest/.test(c.textContent))
        && /Limit/.test(cards()[2].textContent);
      for (let i = 0; i < 100 && !done(); i++) await new Promise((r) => setTimeout(r, 50));
      return cards().map((c) => [c.querySelector('.wsx-head').textContent,
        [...c.querySelectorAll('.wsx-kv-row')].map((r) => [r.querySelector('dt').textContent, r.querySelector('dd').textContent])]);
    }})()""")
    assert [g[0] for g in got] == ["Worst shape against base size · in the Plot", "Cells against base size · in the Plot",
                                   "Element shape histogram · in the Plot"]
    import re
    sc, ln, hi = (dict(g[1]) for g in got)
    assert sc["Builds"] == "All builds" and sc["Colour by"] == "Growth"
    # the demo part's study aims at worst shape and names #14 its best: the card says the same (#7 ties it)
    assert sc["Limit"].startswith("≥ ") and re.fullmatch(r"#14 · \S+ at \S+ mm", sc["Best"]), sc
    # cells is not the study's aim: the lowest, not a second "best"
    assert ln["Builds"] == "All builds" and ln["Limit"].startswith("≤ ") and ln["Lowest"].startswith("#"), ln
    assert "Best" not in ln, ln
    assert hi["Builds"] == "#14 and #18" and hi.get("Limit"), hi
    assert_clean(page, "plot cards on the demo part")
    if FEATURE_SHOTS:
        _shots(page, "flow_plot")


def test_the_chats_fills_are_see_through_and_match_the_solid_look(page, base_url):
    """The see-through chat (01, Areen's 28.webp): the user's bubble, a card, the question card and the folded steps
    are lifts of the text colour, not solid fills, so a part drawn under the chat shows through them; over the solid
    chat (#0c0c0c) they still read as the old --surface-raised (#1c1c1b) and --surface-1 (#111110)."""
    _open(page, base_url)
    got = page.evaluate("""(() => {
      const cc = document.getElementById('cc');
      const fold = document.createElement('details'); fold.className = 'wsx-steps wsx-fold';
      fold.innerHTML = '<summary>Looked at the part</summary>'; const host = document.createElement('div');
      host.className = 'im assistant'; host.appendChild(fold); cc.appendChild(host);
      const rgba = (s) => { const m = s.match(/color\\(srgb ([\\d.]+) ([\\d.]+) ([\\d.]+)(?: \\/ ([\\d.]+))?\\)/);
        if (m) return [+m[1] * 255, +m[2] * 255, +m[3] * 255, m[4] == null ? 1 : +m[4]];
        const n = s.match(/[\\d.]+/g).map(Number); return [n[0], n[1], n[2], n[3] == null ? 1 : n[3]]; };
      const over = (c, bg) => c.slice(0, 3).map((v, i) => Math.round(bg[i] + (v - bg[i]) * c[3]));
      const look = (sel) => { const e = document.querySelector(sel); if (!e) return null;
        const c = rgba(getComputedStyle(e).backgroundColor); return { alpha: c[3], solid: over(c, [12, 12, 12]) }; };
      const out = { bubble: look('#cc .im.user .bub'), card: look('#cc .im-card:has(> .wsx-card)'),
                    asked: look('#cc .wsx-asked'), fold: look('#cc .wsx-fold > summary') };
      host.remove(); return out; })()""")
    old = {"bubble": (28, 28, 27), "card": (17, 17, 16), "asked": (17, 17, 16), "fold": (17, 17, 16)}
    for what, want in old.items():
        assert got[what] is not None, f"no {what} on the page"
        assert got[what]["alpha"] < 0.2, (what, got[what])
        assert all(abs(a - b) <= 2 for a, b in zip(got[what]["solid"], want)), (what, got[what], want)

