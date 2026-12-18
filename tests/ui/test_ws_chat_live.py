# Responsibility: Verify Opus's reply as it is written in the workspace chat (package 02, live.js; Areen, 18 Dec: "types
#   text as it's thinking, just like Claude and GPT ... make it natural"), in the shipped page on ?mock=1. Live pushes
#   in bursts grow ONE message at a steady pace: the step lines first, then the words, never more than about a second
#   behind; the checked reply takes its place with no second copy and no jump; a reply that did not stream types out
#   in about 1.4 s; a reopened conversation shows whole; reduced motion shows whole. Three frames at 1440 (early, mid,
#   done) when FEATURE_SHOTS names a folder.
# Boundaries: the pushes go through the composer's own drawing (render/live_reply.showLive / settleLive), as the chat
#   socket's do; only ?mock=1 stands in for the server.
from __future__ import annotations

import base64
import json
import time
from pathlib import Path

import pytest
from conftest import assert_clean
from test_ws_chat_flow import FEATURE_SHOTS, _open

pytestmark = pytest.mark.ui

LINES = ["Read the builds", "Checked #14 against the limits", "Opened the Viewer"]
REPLY = ("Build #14 has the best worst shape so far: 0.23 against the 0.10 limit, at 3.4 M cells.\n\n"
         "- #9 is close behind at 0.22, with fewer cells (2.9 M).\n"
         "- #6 fails the y+ estimate limit at the root, so it is out.\n\n"
         "I would keep #14 and run one more build near base size 3.2 mm to see whether the worst shape holds.")
MSG = {"role": "assistant", "content": REPLY, "steps": LINES}

SETUP = """(async () => {
  const { Stage } = await import('/static/js/render/stage.js');
  const { showLive, settleLive } = await import('/static/js/render/live_reply.js');
  const P = Stage.pending();
  window.__lv = { Stage, showLive, settleLive, P, samples: [] };
  // what the reader sees, every 30 ms: the words of the reply (wherever they are) and how many Opus messages say them
  const words = () => [...document.querySelectorAll('#cc .im.assistant > .txt')]
    .filter((t) => t.checkVisibility() && /Build #14/.test(t.textContent));
  window.__lv.timer = setInterval(() => {
    const w = words();
    window.__lv.samples.push({ t: performance.now(), n: w.length ? w[0].textContent.length : 0, copies: w.length,
      steps: document.querySelectorAll('#cc .wsx-live-steps .wsx-step').length });
  }, 30);
  return true; })()"""


def _push(page, lines, text=""):
    page.evaluate(f"window.__lv.showLive(window.__lv.P, {json.dumps({'status': 'live', 'lines': lines, 'text': text})})")


def _shot(page, name):
    if not FEATURE_SHOTS:
        return
    shot = page._send("Page.captureScreenshot", {"format": "png"})
    folder = Path(FEATURE_SHOTS)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"ws_chat_live_{name}_1440.png").write_bytes(base64.b64decode(shot["data"]))


def _stream(page, cuts, gap=0.35):
    """The reply in bursts, as the socket brings them: the step lines one by one, then the text in `cuts`."""
    for i in range(1, len(LINES) + 1):
        _push(page, LINES[:i])
        page.settle(0.25)
    for c in cuts:
        _push(page, LINES, REPLY[:c])
        page.settle(gap)


def test_live_pushes_grow_one_message_at_a_steady_pace_and_the_checked_reply_takes_its_place(page, base_url):
    _open(page, base_url)
    if FEATURE_SHOTS:
        page._send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1,
                                                          "mobile": False})
    page.evaluate("document.getElementById('cc').replaceChildren()")
    assert page.evaluate("(async () => { const { Stage } = await import('/static/js/render/stage.js');"
                         " Stage.chat('user', 'Which build is best so far, and what next?'); return true; })()")
    assert page.evaluate(SETUP)
    _stream(page, [60])
    _shot(page, "early")
    # the steps came first, as they happened, and the words have only begun
    early = page.evaluate("""(() => ({
      steps: [...document.querySelectorAll('#cc .wsx-live-steps .wsx-step')].map((s) => s.textContent.trim()),
      old: [...document.querySelectorAll('#cc .lv')].filter((e) => e.checkVisibility()).length }))()""")
    assert early == {"steps": LINES, "old": 0}, early
    _stream(page, [140, 260])
    _shot(page, "mid")
    t_last = time.monotonic()
    _push(page, LINES, REPLY)
    # (the words as drawn: the markdown's "- " and line breaks are not text)
    page.wait_for("(() => { const s = window.__lv.samples.at(-1); "
                  "return s && s.n >= document.querySelector('#cc .lv .lv-text').textContent.length; })()",
                  timeout=5, what="the live words to catch up")
    caught = time.monotonic() - t_last
    got = page.evaluate("window.__lv.samples")
    lens = [s["n"] for s in got]
    # one message, growing: never shrinking, never two copies, in many small steps (not pasted in bursts)
    assert all(b >= a for a, b in zip(lens, lens[1:])), lens
    assert max(s["copies"] for s in got) == 1
    growing = [b - a for a, b in zip(lens, lens[1:]) if b > a]
    assert len(growing) >= 15, growing
    assert max(growing) <= 60, f"a jump of {max(growing)} characters at once"
    # never more than about a second behind the last burst (the page's own clock, plus the test's round trip)
    assert caught < 1.6, caught
    # the step lines showed before any word
    first_word = next(i for i, s in enumerate(got) if s["n"])
    assert got[first_word]["steps"] == len(LINES)

    # the checked reply takes the waiting place: one message, steps above its words, the live drawing gone
    page.evaluate(f"""(() => {{ const {{ Stage, settleLive, P }} = window.__lv;
      settleLive(P, Stage.chat('assistant', {json.dumps(REPLY)}, undefined, {{msg: {json.dumps(MSG)}}}), false); }})()""")
    page.settle(0.6)
    done = page.evaluate("""(() => {
      clearInterval(window.__lv.timer);
      const said = [...document.querySelectorAll('#cc .im.assistant > .txt')].filter((t) => /Build #14/.test(t.textContent));
      return { copies: said.length, text: said.map((t) => t.textContent),
               pending: document.querySelectorAll('#cc .im-pending, #cc .wsx-live-tail, #cc .wsx-live-txt').length,
               steps: [...document.querySelectorAll('#cc .wsx-steps .wsx-step')].map((s) => s.textContent.trim()),
               samples: window.__lv.samples.slice(-25).map((s) => s.copies) }; })()""")
    assert done["copies"] == 1 and done["pending"] == 0, done
    assert done["text"][0].replace("\n", "").startswith("Build #14 has the best worst shape")
    assert done["steps"] == LINES
    assert set(done["samples"]) == {1}, "the reply showed twice, or vanished, at the swap"
    assert_clean(page, "a live reply")
    _shot(page, "done")
    if FEATURE_SHOTS:
        page._send("Emulation.clearDeviceMetricsOverride", {})


def test_a_checked_reply_that_lands_mid_reveal_carries_on_from_where_the_words_were(page, base_url):
    """The final reply lands while the live words are still behind: no jump to the whole text, no restart from the top."""
    _open(page, base_url)
    assert page.evaluate(SETUP)
    _push(page, LINES)
    page.settle(0.2)
    _push(page, LINES, REPLY[:40])
    page.settle(0.3)
    got = page.evaluate(f"""(async () => {{
      const {{ Stage, settleLive, showLive, P }} = window.__lv;
      showLive(P, {{status: 'live', lines: {json.dumps(LINES)}, text: {json.dumps(REPLY)}}});
      await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
      const live = document.querySelector('#cc .wsx-live-txt').textContent.length;
      const full = document.querySelector('#cc .lv .lv-text').textContent.length;
      const B = Stage.chat('assistant', {json.dumps(REPLY)}, undefined, {{msg: {json.dumps(MSG)}}});
      settleLive(P, B, false);
      await Promise.resolve();
      const txt = () => [...document.querySelectorAll('#cc .im.assistant > .txt')].find((t) => /Build #14/.test(t.textContent));
      const right = txt().textContent.length;
      await new Promise((r) => setTimeout(r, 900));
      return {{ live, right, full, after: txt().textContent.length,
               copies: [...document.querySelectorAll('#cc .im.assistant > .txt')].filter((t) => /Build #14/.test(t.textContent)).length }};
    }})()""")
    assert 0 < got["live"] < got["full"] - 50, got
    # right after the swap: where the live words were, not the whole reply; then the rest, quickly
    assert got["live"] <= got["right"] < got["full"] - 30, got
    assert got["after"] == got["full"] and got["copies"] == 1, got


def test_a_reply_that_did_not_stream_types_out_quickly_and_a_reopened_one_shows_whole(page, base_url):
    _open(page, base_url)
    got = page.evaluate(f"""(async () => {{
      const {{ Stage }} = await import('/static/js/render/stage.js');
      const said = (el) => el.querySelector('.txt');
      // a study's own turn: drawn by itself, typed out
      const a = Stage.chat('assistant', {json.dumps(REPLY)}, undefined, {{msg: {json.dumps(MSG)}}});
      await new Promise((r) => setTimeout(r, 150));
      const early = {{ typing: said(a).classList.contains('typing'), hidden: said(a).querySelectorAll('.rw:not(.on)').length }};
      await new Promise((r) => setTimeout(r, 1500));
      const late = {{ typing: said(a).classList.contains('typing'), text: said(a).textContent.length }};
      // the composer's own typed reply (the poll's): typed once, not twice
      const b = Stage.chat('assistant', 'The poll brought this one in whole, checked.', undefined, {{typed: true}});
      await new Promise((r) => setTimeout(r, 60));
      const twice = said(b).querySelectorAll('.rw .rw').length;
      // a reopened conversation: drawn together, the user's words among them - shown whole at once
      Stage.chat('user', 'And the root?');
      const c = Stage.chat('assistant', 'The root holds at 0.31.', undefined, {{msg: {{role: 'assistant', content: 'x'}}}});
      await new Promise((r) => setTimeout(r, 60));
      return {{ early, late, twice, reopened: said(c).classList.contains('typing') }};
    }})()""")
    assert got["early"]["typing"] and got["early"]["hidden"] > 5, got
    assert not got["late"]["typing"] and got["late"]["text"] > 280, got
    assert got["twice"] == 0 and got["reopened"] is False, got


def test_reduced_motion_shows_the_reply_whole(page, base_url):
    page._send("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-motion", "value": "reduce"}]})
    try:
        _open(page, base_url)
        assert page.evaluate(SETUP)
        _push(page, LINES, REPLY)
        page.settle(0.15)
        got = page.evaluate(f"""(async () => {{
          const live = document.querySelector('#cc .wsx-live-txt').textContent.length;
          const full = document.querySelector('#cc .lv .lv-text').textContent.length;
          const {{ Stage }} = window.__lv;
          const a = Stage.chat('assistant', 'A study turn, shown whole with reduced motion.', undefined,
                               {{msg: {{role: 'assistant', content: 'x'}}}});
          await new Promise((r) => setTimeout(r, 30));
          return {{ live, full, typing: a.querySelector('.txt').classList.contains('typing') }}; }})()""")
        assert got["live"] == got["full"] > 280 and got["typing"] is False, got
    finally:
        page._send("Emulation.setEmulatedMedia", {"features": []})
