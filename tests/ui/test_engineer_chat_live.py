# Responsibility: Verify the live chat (Areen, 17 Dec: it should feel like Claude) in the page: the engineer's own
# thinking lines show as they come (grey, a mark each, a thin rule at the left); once the answer starts they fold
# under a clickable "Thought for N s" and the answer shows as it is written; the checked reply then takes its place in
# place, carrying the fold - and when its words differ from what streamed, nothing is said about it (Areen, 18 Dec).
# Boundaries: the page's own wiring (ui/js/shell/composer.js engineerLater, render/live_reply.js, render/stage.js);
# only the network and the socket are stood in for.
from __future__ import annotations

import json

import pytest
from tests.ui.test_engineer_chat_feel import ENGINEER, _a_conversation
from tests.ui.test_run_in_chat import _say

pytestmark = pytest.mark.ui

# the same stand-in, with the reply route able to say the checked reply was corrected
LIVE_ENGINEER = ENGINEER.replace("return json({status: 'done', reply: c.reply});",
                                 "return json({status: 'done', reply: c.reply, ...(c.corrected ? {corrected: true} : {})});")
assert LIVE_ENGINEER != ENGINEER

def _plain(s):
    """the page writes a thin no-break space between a number and its unit (core/engineering_text.js)"""
    return s.replace("\u202f", " ").replace("\u00a0", " ").replace("\u2009", " ") if isinstance(s, str) else s


REPLY = "Yes: **4 mm** everywhere is a sound start for this plate, with the holes at 1 mm."
PUSH = "window.__EN.sockets[0].push(__D__)"


def _engineer(live, cfg):
    live.evaluate(LIVE_ENGINEER.replace("__CFG__", json.dumps(cfg)))


def _push(live, d):
    live.evaluate(PUSH.replace("__D__", json.dumps({"key": "k1", **d})))


def _open(live, session):
    _a_conversation(live, session, 60000)          # the poll alone would take a minute: the push carries it
    _engineer(live, {"reply": REPLY, "doing": "", "ready": False, "push": True})
    _say(live, "is 4 mm fine?")
    live.wait_for("window.__EN.sockets.length === 1", what="the chat socket")


def test_thinking_lines_show_then_fold_as_the_answer_streams_and_the_checked_reply_keeps_the_fold(live):
    _open(live, "6b0f3c55-1a2b-4c3d-8e9f-000000000101")
    _push(live, {"status": "live", "lines": ["Reading the question"]})
    live.wait_for("document.querySelectorAll('#cc .im-pending .lv-line').length === 1", timeout=3,
                  what="the first thinking line")
    _push(live, {"status": "live", "lines": ["Reading the question", "Looking at the holes"]})
    live.wait_for("document.querySelectorAll('#cc .im-pending .lv-line').length === 2", timeout=3,
                  what="the next thinking line")
    look = live.evaluate("""(() => {
      const line = document.querySelector('#cc .im-pending .lv-line');
      const box = document.querySelector('#cc .im-pending .lv-lines');
      const cs = getComputedStyle(line), bs = getComputedStyle(box);
      const faint = getComputedStyle(document.documentElement).getPropertyValue('--text-faint').trim();
      const probe = document.createElement('span'); probe.style.color = faint; document.body.appendChild(probe);
      const want = getComputedStyle(probe).color; probe.remove();
      return {color: cs.color, want, marks: document.querySelectorAll('#cc .im-pending .lv-line .lv-mark').length,
              rule: bs.borderLeftWidth, ruleStyle: bs.borderLeftStyle,
              texts: [...document.querySelectorAll('#cc .im-pending .lv-line')].map(e => e.innerText.trim())};
    })()""")
    assert look["texts"] == ["Reading the question", "Looking at the holes"]
    assert look["color"] == look["want"] and look["marks"] == 2          # grey, one small mark per line
    assert look["rule"] == "1px" and look["ruleStyle"] == "solid"        # a thin rule at the left

    # the answer starts: the lines fold under "Thought for N s" and the words show as they come
    _push(live, {"status": "live", "lines": ["Reading the question", "Looking at the holes"],
                 "text": "Yes: **4 mm**", "thought_s": 7.2})
    live.wait_for("((document.querySelector('#cc .im-pending .lv-text') || {}).innerText || '').replace(/[\\u202f\\u00a0\\u2009]/g, ' ') === 'Yes: 4 mm'",
                  timeout=3, what="the answer's first words")
    fold = live.evaluate("""(() => { const d = document.querySelector('#cc .im-pending details.lv-fold');
      return d && {open: d.open, label: d.querySelector('summary').innerText.trim(),
                   lines: d.querySelectorAll('.lv-line').length,
                   bold: !!document.querySelector('#cc .im-pending .lv-text strong')}; })()""")
    assert fold == {"open": False, "label": "Thought for 7 s", "lines": 2, "bold": True}
    _push(live, {"status": "live", "lines": ["Reading the question", "Looking at the holes"],
                 "text": "Yes: **4 mm** everywhere is a sound start", "thought_s": 7.2})
    live.wait_for("document.querySelector('#cc .im-pending .lv-text').innerText.endsWith('sound start')",
                  timeout=3, what="more words")

    # the checked reply: it takes the bubble's place (not typed out again), the fold goes with it
    at = live.evaluate("[...document.getElementById('cc').children].indexOf(document.querySelector('#cc .im-pending'))")
    live.evaluate("window.__EN.ready = true; window.__EN.sockets[0].push({key: 'k1', status: 'done'})")
    live.wait_for("!document.querySelector('#cc .im-pending')", timeout=3, what="the checked reply")
    # the checked reply finishes from where the live words were (workspace chat/live.js, at most 0.5 s): its words
    # are read once they are all there
    live.wait_for("[...document.querySelectorAll('#cc .im.assistant')].pop().querySelector('.txt').innerText"
                  ".replace(/[\\u202f\\u00a0\\u2009]/g, ' ').trim().endsWith('with the holes at 1 mm.')",
                  timeout=1, what="the checked reply's last words")
    done = live.evaluate("""(() => { const g = [...document.querySelectorAll('#cc .im.assistant')].pop();
      const d = g.querySelector('details.lv-fold');
      return {text: g.querySelector('.txt').innerText.trim(), typing: !!g.querySelector('.txt.typing'),
              fold: !!d, label: d && d.querySelector('summary').innerText.trim(), note: !!g.querySelector('.lv-corrected'),
              at: [...document.getElementById('cc').children].indexOf(g)}; })()""")
    assert _plain(done["text"]) == "Yes: 4 mm everywhere is a sound start for this plate, with the holes at 1 mm."
    assert done["typing"] is False and done["fold"] is True and done["label"] == "Thought for 7 s"
    assert done["note"] is False and done["at"] == at                    # in place, and not corrected
    # the fold opens on a click and shows the lines
    live.evaluate("[...document.querySelectorAll('#cc .im.assistant')].pop().querySelector('details.lv-fold summary').click()")
    opened = live.evaluate("""(() => { const d = [...document.querySelectorAll('#cc .im.assistant')].pop()
      .querySelector('details.lv-fold'); return {open: d.open, lines: [...d.querySelectorAll('.lv-line')]
      .map(e => e.innerText.trim())}; })()""")
    assert opened == {"open": True, "lines": ["Reading the question", "Looking at the holes"]}


def test_a_corrected_reply_replaces_the_streamed_words_in_place_and_says_nothing_about_it(live):
    _open(live, "6b0f3c55-1a2b-4c3d-8e9f-000000000102")
    _push(live, {"status": "live", "lines": ["Estimating the count"], "text": "Expect exactly 31,337 elements.",
                 "thought_s": 3})
    live.wait_for("((document.querySelector('#cc .im-pending .lv-text') || {}).innerText || '').replace(/[\\u202f\\u00a0\\u2009]/g, ' ') === "
                  "'Expect exactly 31,337 elements.'", timeout=3, what="the streamed words")
    at = live.evaluate("[...document.getElementById('cc').children].indexOf(document.querySelector('#cc .im-pending'))")
    live.evaluate("window.__EN.corrected = true; window.__EN.ready = true;"
                  " window.__EN.sockets[0].push({key: 'k1', status: 'done'})")
    live.wait_for("!document.querySelector('#cc .im-pending')", timeout=3, what="the checked reply")
    # the checked reply finishes from where the live words were (workspace chat/live.js, at most 0.5 s): its words
    # are read once they are all there
    live.wait_for("[...document.querySelectorAll('#cc .im.assistant')].pop().querySelector('.txt').innerText"
                  ".replace(/[\\u202f\\u00a0\\u2009]/g, ' ').trim().endsWith('with the holes at 1 mm.')",
                  timeout=1, what="the checked reply's last words")
    got = live.evaluate("""(() => { const g = [...document.querySelectorAll('#cc .im.assistant')].pop();
      return {text: g.querySelector('.txt').innerText.trim(), said: g.innerText.trim(),
              all: document.getElementById('cc').innerText, at: [...document.getElementById('cc').children].indexOf(g)};
    })()""")
    assert _plain(got["text"]).startswith("Yes: 4 mm everywhere") and got["at"] == at
    # a lone "corrected" under a reply means nothing to a user: the record keeps it, the chat does not say it
    assert "corrected" not in got["said"].lower() and "corrected" not in got["all"].lower()
    assert "31,337" not in got["all"]                                     # only the checked reply stands


def test_a_push_for_another_message_draws_nothing(live):
    _open(live, "6b0f3c55-1a2b-4c3d-8e9f-000000000103")
    live.evaluate("window.__EN.sockets[0].push({key: 'k9', status: 'live', lines: ['Not this one'], text: 'Nope'})")
    held = live.evaluate("new Promise(r => setTimeout(() => r(document.getElementById('cc').innerText), 400))")
    assert "Not this one" not in held and "Nope" not in held
