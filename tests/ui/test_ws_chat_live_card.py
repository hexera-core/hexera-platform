# Responsibility: Verify THE ONE SLOT right above the chat box (Areen, 18 Dec) in the shipped page on ?mock=1, one thing at
#   a time: "Reading your part…" with the working mark from the upload; "Part read · 43 s" for a few seconds, then gone;
#   the one thing missing; the part's one live card - closed to its title and one line, open on a click to its rows, the
#   rows that changed since the last revision marked, the same card changed in place; Proceed only when the card can be
#   approved, off while the part is still read ("Still reading your part…") and while Opus works; the repair choice
#   beside Proceed, closed and open ("Mesh directly" by default, "Repair CAD first", one quiet line, "suggested",
#   locked = words), saved at once on a click with the press waiting for the save; a press sends the card's id and
#   revision and nothing typed ever starts anything; a refusal shows the card as it is now with one line; after Proceed
#   the slot is empty and the approved card is the record in the conversation, the run after it - and the same after a
#   reload. The chat box never moves. No old plan bar, no "Replaced" cards. Pictures of every state when FEATURE_SHOTS
#   names a folder.
# Boundaries: cards come the way the composer sends them (registry.emitPush "live_card", or the composer's own
#   noteCard/refreshCard); presses and picks go through the composer's own pressCard/chooseRepair, with only the
#   /chat/card requests stood in for, in the shapes of contracts/workspace.LiveCard and api/v1/chat_card.py.
from __future__ import annotations

import json

import pytest
from conftest import REPO, assert_clean
from test_ws_chat_flow import FEATURE_SHOTS, _open, _shots

pytestmark = pytest.mark.ui


def _card(kind="family", title="Mesh family", rev=1, rows=None, **more):
    return {"id": "c_1", "revision": rev, "kind": kind, "ref": None if kind == "plan" else "r_7", "title": title,
            "rows": rows if rows is not None else [["Meshes", "3"], ["Elements", "about 150k / 300k / 600k"],
                                                   ["Element", "Tetrahedra"], ["Engine", "Tetrahedral mesher"]],
            "state": "waiting", "can_approve": True, "missing": "", "button": "Proceed", "started": None, **more}


FAMILY = _card()
SHORT = "3 · about 150k / 300k / 600k · Tetrahedra · Tetrahedral mesher"
TABLE = _card(rows=[["Mesh", "Elements", "Size"], ["Coarse", "about 150k", "8 mm"], ["Medium", "about 300k", "6.2 mm"],
                    ["Fine", "about 600k", "4.8 mm"]])
PLAN = _card("plan", "Single mesh", rows=[["Element", "Tetrahedra"], ["Size", "4 mm"], ["Elements", "about 1.2 M"]],
             repair={"choice": "direct", "suggested": False, "why": "", "locked": False})
DIRECT = "Uses your file as it is."
REPAIR = "Fixes gaps and open edges first. Can take a while, and may change your part."

#: the slot as a person sees it, and what the conversation holds
READ = """(() => {
  const el = document.getElementById('live-card'), inner = document.getElementById('input-inner');
  const box = inner.getBoundingClientRect();
  const vis = (e) => !!e && e.checkVisibility() && e.getBoundingClientRect().height > 0;
  const words = (e) => e ? e.textContent.replace(/\\s+/g, ' ').trim() : '';
  const cc = [...document.querySelectorAll('#cc > *')].filter(vis);
  const out = { slots: document.querySelectorAll('.lc:not(.lc-record)').length, boxTop: Math.round(box.top),
    chat: cc.map((e) => e.classList.contains('lc-record') ? 'record' : e.classList.contains('user') ? 'user' : 'other'),
    inChat: cc.filter((e) => e.classList.contains('im-card')).length };
  if (!vis(el)) return { ...out, shown: false };
  const go = el.querySelector('.lc-go'), r = el.getBoundingClientRect(), g = go && go.getBoundingClientRect();
  const seg = el.querySelector('.lc-seg'), s = seg && seg.getBoundingClientRect();
  return { ...out, shown: true, mode: el.dataset.mode, host: el.parentElement.id, first: el.parentElement.firstElementChild === el,
    above: r.bottom <= box.top + 1, top: Math.round(r.top), height: Math.round(r.height),
    width: Math.round(r.width), boxWidth: Math.round(box.width), inside: document.documentElement.scrollWidth <= innerWidth,
    say: words(el.querySelector('.lc-say')), mark: !!el.querySelector('.lc-say .tk-mark'),
    title: words(el.querySelector('.lc-title')), short: words(el.querySelector('.lc-short')), state: el.dataset.state || null,
    word: words(el.querySelector('.lc-state')), go: vis(go) ? go.textContent : null, off: !!(go && go.disabled),
    goRight: g ? Math.round(r.right - g.right) : null,
    open: vis(el.querySelector('.lc-plan')), rows: [...el.querySelectorAll('.lc-row, .lc-table tr')].map((x) =>
      [...x.children].map((c) => c.textContent)),
    marked: [...el.querySelectorAll('.lc-new')].map((x) => x.firstElementChild.textContent),
    changed: el.classList.contains('lc-marked'),
    glow: el.querySelectorAll('.lc-glow').length,
    picks: [...el.querySelectorAll('.lc-opt')].map((b) => [b.dataset.choice, b.getAttribute('aria-checked') === 'true',
      words(b.querySelector('.lc-sug'))]),
    besideGo: !!(s && g && Math.abs((s.top + s.bottom) / 2 - (g.top + g.bottom) / 2) <= 4 && s.right <= g.left),
    goAtRight: g ? Math.round(r.right - g.right) <= 12 : null,
    fixed: words(el.querySelector('.lc-fixed')), quiet: words(el.querySelector('.lc-rq')),
    line: words(el.querySelector('.lc-line')) };
})()"""


def _push(page, card, reading="__none__"):
    msg = {"status": "live_card", "card": card}
    if reading != "__none__":
        msg["part_reading"] = reading
    # (after a new slot's 0.18 s rise in, so where it stands is where it stays)
    page.evaluate(f"""(async () => {{ (await import('/static/js/workspace/registry.js')).emitPush({json.dumps(msg)});
      await new Promise((r) => setTimeout(r, 250)); }})()""")
    return page.evaluate(READ)


def _turn(page, state):
    page.evaluate(f"""(async () => {{ (await import('/static/js/workspace/registry.js')).setTurnState('{state}');
      await new Promise((r) => setTimeout(r, 60)); }})()""")
    return page.evaluate(READ)


def _click(page, sel):
    page.evaluate(f"document.querySelector({json.dumps(sel)}).click()")
    page.settle(0.1)
    return page.evaluate(READ)


def _shot(page, name):
    if FEATURE_SHOTS:
        _shots(page, name)


@pytest.fixture
def chat(page, base_url):
    _open(page, base_url)
    page.settle(0.4)                     # (the reopened part's own card read has come back by now)
    page.evaluate("import('/static/js/shell/composer.js').then((c) => c.noteCard(null))")
    _push(page, None, None)
    _turn(page, "idle")
    return page


#: the /chat/card requests stood in for, as 05's routes answer them: window.__answer(kind, body) -> [status, body], kind
#: "read" | "approve" | "repair"; every request kept in window.__sent as [kind, body]
SERVER = """(async () => {
  (await import('/static/js/core/state.js')).set.sessionId('mock-wing');
  window.__sent = []; window.__posts = [];
  if (!window.__realFetch) window.__realFetch = window.fetch;
  window.fetch = async (u, o) => {
    const url = String(u && u.url || u);
    if ((o && o.method) === 'POST') window.__posts.push(url);
    const m = /\\/chat\\/card\\/[^/]+(\\/approve|\\/repair)?$/.exec(url);
    if (!m) return window.__realFetch(u, o);
    const kind = m[1] ? m[1].slice(1) : 'read', body = o && o.body ? JSON.parse(o.body) : null;
    window.__sent.push([kind, body]);
    await new Promise((r) => setTimeout(r, kind === 'repair' ? (window.__saveMs || 120) : 120));
    const [status, out] = window.__answer(kind, body);
    return new Response(JSON.stringify(out), { status, headers: { 'Content-Type': 'application/json' } });
  };
  window.__C = await import('/static/js/shell/composer.js');
})()"""


def _server(page, answer, card=None):
    page.evaluate(SERVER)
    page.evaluate(f"window.__answer = {answer}")
    if card is not None:
        page.evaluate(f"window.__C.noteCard({json.dumps(card)})")
        page.settle(0.1)


def test_nothing_waits_nothing_there_and_the_old_bar_and_replaced_cards_are_gone(chat):
    got = chat.evaluate(READ)
    assert not got["shown"] and got["slots"] == 0, got
    assert chat.evaluate("!document.querySelector('#plan-bar, .ws-wait-hint, .ws-proceed')")
    for root in (REPO / "ui", REPO / "apps" / "console" / "public" / "static"):
        for f in [*root.rglob("*.js"), *root.rglob("*.css")]:
            text = f.read_text(encoding="utf-8")
            for gone in ("or press Proceed.'", "replaces the waiting Proceed", "plan-bar", "wsx-replaced", "changeBar"):
                assert gone not in text, f"{f.relative_to(REPO)} still has {gone!r}"
    for gone in ("chat/replaced.js", "studies/cards.js", "studies/waiting.js", "versions/cards.js"):
        assert not (REPO / "ui/js/workspace" / gone).exists(), gone


def test_reading_then_read_then_gone_in_the_one_place_one_line_high(chat):
    box = chat.evaluate(READ)["boxTop"]
    got = _push(chat, None, {"state": "running", "why": "", "seconds": 0})
    assert got["mode"] == "reading" and got["say"] == "Reading your part…" and got["mark"], got
    assert got["host"] == "input-bar" and got["first"] and got["above"] and got["boxTop"] == box, "the chat box never moves"
    one = got["height"]
    _shot(chat, "slot_reading")
    done = _push(chat, None, {"state": "done", "why": "", "seconds": 43})
    assert done["mode"] == "done" and done["say"] == "Part read · 43 s" and done["height"] == one, done
    _shot(chat, "slot_read")
    chat.wait_for("!document.getElementById('live-card')", timeout=8, what="'Part read' to fade")
    assert chat.evaluate(READ)["boxTop"] == box
    # a part found read on a reload says nothing
    assert not _push(chat, None, {"state": "done", "why": "", "seconds": 43})["shown"]
    # the one thing missing is the same height
    unit = "What unit is this file in?"
    miss = _push(chat, _card("plan", "Single mesh", can_approve=False, missing=unit))
    assert miss["mode"] == "missing" and miss["say"] == unit and miss["go"] is None and miss["height"] == one, miss
    _shot(chat, "slot_missing")
    # a closed card without a repair choice too
    closed = _push(chat, _card("plan", "Single mesh", 2))
    assert closed["mode"] == "card" and closed["height"] == one and closed["go"] == "Proceed", closed
    assert_clean(chat, "the slot's one-line states")


def test_the_composer_follows_the_reading_from_the_upload(chat):
    _server(chat, """(() => { let n = 0; return (kind) => [200, { card: null, part_reading: ++n < 3
      ? { state: 'running', why: '', seconds: 0 } : { state: 'done', why: '', seconds: 12 } }]; })()""")
    chat.evaluate("window.__C.refreshCard('mock-wing')")
    chat.wait_for("document.querySelector('#live-card[data-mode=reading]')", what="Reading your part")
    chat.wait_for("document.querySelector('#live-card[data-mode=done]')", timeout=10, what="Part read")
    assert chat.evaluate(READ)["say"] == "Part read · 12 s"
    reads = chat.evaluate("window.__sent.filter((s) => s[0] === 'read').length")
    chat.settle(2.0)
    assert chat.evaluate("window.__sent.filter((s) => s[0] === 'read').length") == reads, "it stops asking once read"


def test_a_failed_reading_says_why(chat):
    got = _push(chat, None, {"state": "failed", "why": "The file has no solid bodies.", "seconds": 4})
    assert got["mode"] == "failed" and got["say"] == "The file has no solid bodies." and got["go"] is None, got


def test_the_card_is_closed_to_one_line_above_the_box_and_opens_to_its_rows(chat):
    got = _push(chat, FAMILY)
    assert got["shown"] and got["slots"] == 1 and got["host"] == "input-bar" and got["first"] and got["above"], got
    assert got["title"] == "Mesh family" and got["short"] == SHORT, got
    assert got["go"] == "Proceed" and not got["off"] and 0 <= got["goRight"] <= 12, got
    assert not got["open"] and got["height"] <= 44 and got["inside"], got
    in_chat = got["inChat"]
    # however far the chat is scrolled, it stays where it is
    tops = chat.evaluate("""(async () => {
      const s = document.querySelector('#stage > .scroll'), pad = document.createElement('div');
      pad.style.height = '3000px'; document.getElementById('cc').appendChild(pad);
      const top = () => Math.round(document.getElementById('live-card').getBoundingClientRect().top), out = [];
      await new Promise((r) => setTimeout(r, 300));          // (after its 0.18 s rise in)
      for (const y of [s.scrollHeight, 900, 0]) { s.scrollTop = y; await new Promise((r) => setTimeout(r, 60)); out.push(top()); }
      pad.remove(); return out; })()""")
    assert len(set(tops)) == 1, tops
    _shot(chat, "card_closed")
    opened = _click(chat, "#live-card .lc-head")
    assert opened["open"] and opened["rows"] == FAMILY["rows"] and opened["go"] == "Proceed" and not opened["off"], opened
    assert opened["inChat"] == in_chat, "the card is not in the chat as well"
    assert opened["boxTop"] == got["boxTop"], "the chat box never moves: the conversation gives way"
    _shot(chat, "card_open")
    assert not _click(chat, "#live-card .lc-head")["open"]
    # a table (a family's meshes) opens as one, and says its first column closed
    t = _push(chat, {**TABLE, "revision": 2})
    assert t["short"] == "Coarse · Medium · Fine", t
    assert _click(chat, "#live-card .lc-head")["rows"] == TABLE["rows"]
    assert_clean(chat, "the live card")


def test_a_new_revision_changes_the_same_card_in_place_and_marks_what_changed(chat):
    first = _push(chat, FAMILY)
    chat.evaluate("window.__was = document.getElementById('live-card')")
    _click(chat, "#live-card .lc-head")
    rows = [["Meshes", "3"], ["Elements", "about 200k / 400k / 800k"], ["Element", "Second-order tetrahedra"],
            ["Engine", "Tetrahedral mesher"], ["Holes", "12 elements around each"]]
    got = _push(chat, {**FAMILY, "revision": 2, "rows": rows})
    assert chat.evaluate("document.getElementById('live-card') === window.__was") and got["slots"] == 1, got
    assert got["open"] and got["rows"] == rows and "800k" in got["short"], got
    assert got["marked"] == ["Elements", "Element", "Holes"] and got["glow"] == 3 and got["word"] == "Updated", got
    assert got["inChat"] == first["inChat"], "a change adds nothing to the chat"
    _shot(chat, "card_changed")
    # a push that comes late changes nothing
    late = _push(chat, FAMILY)
    assert "800k" in late["short"] and late["rows"] == rows, late
    # the glow goes by itself; the rows stay marked as changed since the last revision
    chat.wait_for("!document.querySelector('#live-card .lc-glow')", timeout=8, what="the glow to go")
    calm = chat.evaluate(READ)
    assert calm["word"] == "" and calm["marked"] == ["Elements", "Element", "Holes"], calm
    # the next revision marks only what it changed
    again = _push(chat, {**FAMILY, "revision": 3, "rows": [*rows[:4], ["Holes", "16 elements around each"]]})
    assert again["marked"] == ["Holes"], again
    # another card in its place is still the one slot
    other = _push(chat, {**_card("study", "Study · Wing base size", 1, [["Aim", "Worst shape"]]), "id": "c_2"})
    assert other["title"] == "Study · Wing base size" and other["slots"] == 1 and other["marked"] == [], other


def test_while_opus_works_the_card_is_held_and_comes_back_as_it_was(chat):
    was = _push(chat, FAMILY)
    held = _turn(chat, "running")
    assert held["state"] == "updating" and held["word"] == "Updating…" and held["go"] == "Proceed" and held["off"], held
    assert held["height"] == was["height"], "the card does not jump"
    chat.evaluate("""(async () => { const { chat } = await import('/static/js/workspace/registry.js'); window.__pressed = 0;
      window.__press = chat.press; chat.press = () => { window.__pressed += 1; return Promise.resolve(true); }; })()""")
    _click(chat, "#live-card .lc-go")
    assert chat.evaluate("window.__pressed") == 0
    back = _turn(chat, "idle")
    keep = ("title", "short", "go", "off", "word", "marked", "top", "height", "open")
    assert {k: back[k] for k in keep} == {k: was[k] for k in keep}, back
    chat.evaluate("import('/static/js/workspace/registry.js').then((r) => { r.chat.press = window.__press; })")


def test_a_plan_while_the_part_is_still_read_waits_for_it(chat):
    _push(chat, None, {"state": "running", "why": "", "seconds": 0})
    got = _push(chat, PLAN)
    assert got["mode"] == "card" and got["word"] == "Still reading your part…" and got["off"], got
    _shot(chat, "card_still_reading")
    read = _push(chat, PLAN, {"state": "done", "why": "", "seconds": 40})
    assert read["mode"] == "card" and read["word"] == "" and not read["off"], "the card stays; Proceed comes on"
    # 05's card while the part is read: can_approve false and its missing line - still the card, "Still reading…"
    held = {**PLAN, "revision": 2, "can_approve": False, "missing": "The part is still being read. Proceed opens when it is done."}
    still = _push(chat, held, {"state": "running", "why": "", "seconds": 12})
    assert still["mode"] == "card" and still["word"] == "Still reading your part…" and still["off"], still
    done = _push(chat, {**PLAN, "revision": 3}, {"state": "done", "why": "", "seconds": 41})
    assert done["mode"] == "card" and done["word"] == "" and not done["off"], done
    # another thing missing once the part is read is said on its own, in the one slot
    unit = _push(chat, {**PLAN, "revision": 4, "can_approve": False, "missing": "What unit is this file in?"})
    assert unit["mode"] == "missing", unit


def test_the_repair_choice_sits_beside_proceed_closed_and_open(chat):
    got = _push(chat, PLAN)
    assert got["picks"] == [["direct", True, ""], ["repair", False, ""]] and got["besideGo"], got
    assert got["quiet"] == DIRECT and got["go"] == "Proceed" and got["goAtRight"], got
    _shot(chat, "card_repair")
    opened = _click(chat, "#live-card .lc-head")
    assert opened["open"] and opened["picks"] == got["picks"] and opened["besideGo"] and opened["quiet"] == DIRECT, opened
    _click(chat, "#live-card .lc-head")
    why = "12 open edges and 3 gaps were found."
    sug = _push(chat, {**PLAN, "revision": 2, "repair": {"choice": "repair", "suggested": True, "why": why, "locked": False}})
    assert sug["picks"] == [["direct", False, ""], ["repair", True, "suggested"]], sug
    assert sug["quiet"] == f"{REPAIR} {why}", sug
    _shot(chat, "card_repair_suggested")
    lock = _push(chat, {**PLAN, "revision": 3, "repair": {"choice": "repair", "suggested": False,
                                                         "why": "This file needs a repair before it can be meshed.", "locked": True}})
    assert lock["picks"] == [] and lock["fixed"] == "Repair CAD first" and lock["goAtRight"], lock
    assert lock["quiet"] == "This file needs a repair before it can be meshed.", lock
    _shot(chat, "card_repair_locked")


def test_a_pick_is_saved_at_once_and_proceed_waits_for_the_save(chat):
    saved = {**PLAN, "revision": 2, "repair": {**PLAN["repair"], "choice": "repair"}}
    done = {**saved, "state": "approved", "can_approve": False, "started": {"job_id": None, "study_id": None}}
    _server(chat, f"""(kind, body) => kind === 'repair' ? [200, {{ card: {json.dumps(saved)} }}]
      : kind === 'approve' ? [200, {{ card: {json.dumps(done)}, reply: '', job_id: null, study_id: null, change_of: null }}]
      : [200, {{ card: {json.dumps(saved)}, part_reading: null }}]""", PLAN)
    chat.evaluate("window.__saveMs = 600")
    picked = _click(chat, '#live-card .lc-opt[data-choice="repair"]')
    assert picked["picks"][1][1] and picked["quiet"] == REPAIR, "the pick changes at once"
    chat.evaluate("document.querySelector('#live-card .lc-go').click()")
    chat.wait_for("!document.getElementById('live-card')", timeout=8, what="the slot to be empty")
    sent = chat.evaluate("window.__sent.filter((s) => s[0] !== 'read')")
    assert sent == [["repair", {"id": "c_1", "revision": 1, "choice": "repair"}], ["approve", {"id": "c_1", "revision": 2}]], sent
    assert chat.evaluate("window.__posts.filter((u) => /chat\\/message/.test(u)).length") == 0, "no chat message"
    rec = chat.evaluate("[...document.querySelectorAll('#cc > .lc-record')].at(-1).querySelector('.lc-state').textContent")
    assert rec == "Repair CAD first · Approved"


def test_a_refused_pick_shows_the_card_as_it_is_now(chat):
    now = {**PLAN, "revision": 2, "repair": {**PLAN["repair"], "locked": True, "why": "Opus has started the repair."}}
    why = "The card has changed since. This is the plan now."
    _server(chat, f"(kind) => [409, {{ detail: {{ message: {json.dumps(why)}, card: {json.dumps(now)} }} }}]", PLAN)
    _click(chat, '#live-card .lc-opt[data-choice="repair"]')
    chat.wait_for("document.querySelector('#live-card .lc-line')", what="the one plain line")
    got = chat.evaluate(READ)
    assert got["line"] == why and got["picks"] == [] and got["fixed"] == "Mesh directly", got


def test_proceed_sends_the_card_and_the_approved_card_is_the_record_with_the_run_after_it(chat):
    done = {**FAMILY, "state": "approved", "can_approve": False, "started": {"job_id": None, "study_id": "r_7"}}
    reply = "The mesh family has started: 3 meshes at once."
    _server(chat, f"""(kind) => [200, {json.dumps({'card': done, 'reply': reply, 'job_id': None, 'study_id': 'r_7', 'change_of': None})}]""",
            FAMILY)
    before = chat.evaluate(READ)["chat"]
    chat.evaluate("document.querySelector('#live-card .lc-go').click()")
    pressed = chat.evaluate(READ)
    assert pressed["word"] == "Starting…" and pressed["off"], pressed
    chat.evaluate("document.querySelector('#live-card .lc-go').click()")         # a second click does nothing
    chat.wait_for("!document.getElementById('live-card')", what="the slot to be empty")
    got = chat.evaluate(READ)
    assert chat.evaluate("window.__sent") == [["approve", {"id": "c_1", "revision": 1}]], "one press, the card's id and revision"
    assert got["chat"] == [*before, "record", "other"] and got["slots"] == 0, "no 'Proceed' line: the record stands for it"
    _shot(chat, "after_proceed")
    # the server's push of the same approval adds no second record
    chat.evaluate(f"""import('/static/js/workspace/registry.js').then((r) => r.emitPush({{status: 'card', card:
      {json.dumps({**{k: FAMILY[k] for k in ('kind', 'ref', 'title', 'rows')}, 'more': 0, 'buttons': [], 'state': 'approved'})}}}))""")
    chat.settle(0.2)
    rec = chat.evaluate("""(() => { const all = [...document.querySelectorAll('#cc > .lc-record')].filter((e) => e.checkVisibility());
      const e = all.at(-1); return { n: all.length, title: e.querySelector('.lc-title').textContent, word: e.querySelector('.lc-state').textContent,
        link: e.querySelector('.lc-link').textContent, open: !!e.querySelector('.lc-plan'), go: !!e.querySelector('.lc-go'),
        fits: e.querySelector('.lc-link').getBoundingClientRect().right <= e.getBoundingClientRect().right - 2 }; })()""")
    assert rec == {"n": 1, "title": "Mesh family", "word": "Approved", "link": "Show the study", "open": False, "go": False,
                   "fits": True}, rec
    chat.evaluate("document.querySelector('#cc > .lc-record .lc-head').click()")
    assert chat.evaluate("[...document.querySelectorAll('#cc > .lc-record .lc-row')].length") == len(FAMILY["rows"])
    chat.evaluate("document.querySelector('#cc > .lc-record .lc-head').click()")
    assert_clean(chat, "an approved card")


def test_a_run_follows_its_approved_card(chat):
    plan = _card("plan", "Single mesh", rows=[["Element", "Tetrahedra"], ["Size", "4 mm"]])
    chat.evaluate(f"""(async () => {{
      const {{ Stage }} = await import('/static/js/render/stage.js'); const C = await import('/static/js/shell/composer.js');
      C.noteCard({json.dumps(plan)});
      C.noteCard({json.dumps({**plan, "state": "approved", "can_approve": False})});
      Stage.newRun(); Stage.ensureProc(); Stage.node('repair');
      const s = document.querySelector('#stage > .scroll'); s.scrollTop = s.scrollHeight;
    }})()""")
    chat.settle(0.2)
    got = chat.evaluate("""(() => { const kids = [...document.querySelectorAll('#cc > *')].filter((e) => e.checkVisibility());
      const at = kids.findIndex((e) => e.classList.contains('lc-record'));
      return { at: at >= 0, next: !!(kids[at + 1] && (kids[at + 1].matches('.proc') || kids[at + 1].querySelector('.proc'))),
               last: at === kids.length - 2, slot: !!document.getElementById('live-card') }; })()""")
    assert got == {"at": True, "next": True, "last": True, "slot": False}, got
    _shot(chat, "card_approved_run")


def test_a_press_on_an_older_revision_starts_nothing_and_shows_the_card_as_it_is_now(chat):
    now = {**FAMILY, "revision": 2, "rows": [["Meshes", "4"], *FAMILY["rows"][1:]]}
    why = "The card has changed since. This is the plan now: check it, then press Proceed."
    _server(chat, f"(kind) => [409, {json.dumps({'detail': {'message': why, 'card': now}})}]", FAMILY)
    before = chat.evaluate(READ)["chat"]
    chat.evaluate("document.querySelector('#live-card .lc-go').click()")
    chat.wait_for("document.querySelector('#live-card .lc-line')", what="the one plain line")
    got = chat.evaluate(READ)
    assert got["line"] == why and got["short"].startswith("4 ·") and got["go"] == "Proceed" and not got["off"], got
    assert got["changed"] and got["chat"] == before, "a refusal adds nothing to the chat"
    assert _click(chat, "#live-card .lc-head")["marked"] == ["Meshes"]
    _shot(chat, "card_refused")


def test_typed_words_never_press_the_card(chat):
    _server(chat, "(kind) => [500, {}]", FAMILY)
    chat.evaluate("""(async () => { const inp = document.getElementById('chat-input'); inp.disabled = false;
      for (const t of ['Proceed', 'yes, go']) { inp.value = t; inp.dispatchEvent(new Event('input'));
        document.getElementById('send-btn').click(); await new Promise((r) => setTimeout(r, 900)); } })()""", timeout=30)
    assert chat.evaluate("window.__sent.filter((s) => s[0] !== 'read')") == []
    assert chat.evaluate("window.__posts.length") >= 1, "the words went to the chat"
    assert chat.evaluate(READ)["shown"]


def test_a_reload_shows_the_approved_card_where_the_word_proceed_is_stored(chat):
    card = {**{k: FAMILY[k] for k in ("kind", "ref", "title", "rows")}, "more": 0, "buttons": [], "state": "approved"}
    waited = {**card, "state": "waiting", "buttons": ["proceed"]}
    replaced = {**card, "state": "replaced", "buttons": []}
    got = chat.evaluate(f"""(async () => {{
      const {{ Stage }} = await import('/static/js/render/stage.js');
      document.getElementById('cc').replaceChildren();
      const say = (content, cards) => Stage.chat('assistant', content, undefined, {{ msg: {{ role: 'assistant', content, cards }} }});
      say('Here is the family.', [{json.dumps(waited)}]);       // (the card as the chat once showed it, still waiting)
      say('', [{json.dumps(replaced)}]);                        // (and an older one replaced: no "Replaced" pile)
      say('', [{json.dumps(card)}]);
      Stage.chat('user', 'Proceed');
      say('The mesh family has started.', []);
      Stage.chat('user', 'Proceed');                            // (typed on its own: it is the user's word, and stays)
      await new Promise((r) => setTimeout(r, 150));
      return [...document.querySelectorAll('#cc > *')].filter((e) => e.checkVisibility() && e.getBoundingClientRect().height > 0)
        .map((e) => e.classList.contains('lc-record') ? 'record' : e.classList.contains('im-card') ? 'card'
          : e.classList.contains('user') ? 'user' : (e.querySelector('.txt') || e).textContent.trim());
    }})()""")
    assert [g for g in got if g] == ["Here is the family.", "record", "The mesh family has started.", "user"], got


@pytest.mark.parametrize(("kind", "title"), [("plan", "Single mesh"), ("family", "Mesh family"), ("study", "Study · Base size"),
                                             ("version", "Version · Wing v1.2"), ("change", "Change to the delivered mesh")])
def test_every_kind_is_the_same_card(chat, kind, title):
    got = _push(chat, _card(kind, title))
    assert (got["title"], got["go"], got["height"] <= 44, got["open"], got["state"]) == (title, "Proceed", True, False, "ready"), got


def test_the_card_fits_a_narrow_chat(chat):
    _push(chat, PLAN)
    chat._send("Emulation.setDeviceMetricsOverride", {"width": 1280, "height": 900, "deviceScaleFactor": 1, "mobile": False})
    edge = """(async (key) => { const e = document.querySelector('.ws-chat-edge'); for (let i = 0; i < 120; i++)
      e.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true })); await new Promise((r) => setTimeout(r, 300)); })"""
    try:
        chat.settle(0.3)
        wide = chat.evaluate(READ)["width"]
        chat.evaluate(edge + "('ArrowLeft')")
        got = chat.evaluate(READ)
        assert got["width"] < wide and got["inside"] and got["go"] == "Proceed" and got["above"], (wide, got)
        assert abs(got["width"] - got["boxWidth"]) <= 2, got
        fits = """(() => { const c = document.querySelector('#live-card').getBoundingClientRect();
          return [...document.querySelectorAll('#live-card :is(.lc-title,.lc-short,.lc-go,.lc-opt,.lc-rq,dt,dd)')].every((e) => {
            const r = e.getBoundingClientRect(); return r.left >= c.left - 1 && r.right <= c.right + 1; }); })()"""
        assert chat.evaluate(fits)
        for name in ("closed", "open"):
            if FEATURE_SHOTS:
                import base64
                from pathlib import Path
                data = chat._send("Page.captureScreenshot", {"format": "png"})["data"]
                Path(FEATURE_SHOTS).mkdir(parents=True, exist_ok=True)
                (Path(FEATURE_SHOTS) / f"ws_chat_card_narrow_{name}_1280.png").write_bytes(base64.b64decode(data))
            _click(chat, "#live-card .lc-head")
            assert chat.evaluate(fits)
    finally:
        chat.evaluate("""(() => { const e = document.querySelector('.ws-chat-edge'); for (let i = 0; i < 8; i++)
          e.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true })); })()""")
        chat._send("Emulation.clearDeviceMetricsOverride", {})


#: a finished family of four (extend_family added "Finer"; 20 Dec): every member row names its build, the others none
FOUR = {"kind": "family", "ref": "st_9", "title": "Shaft family", "more": 0, "buttons": [], "state": "approved",
        "rows": [["Coarse", "#5 \u00b7 18 k cells \u00b7 h 2.1 mm \u00b7 worst shape 0.31"],
                 ["Medium", "#2 \u00b7 57 k cells \u00b7 h 1.4 mm \u00b7 worst shape 0.33"],
                 ["Fine", "#3 \u00b7 177 k cells \u00b7 h 0.97 mm \u00b7 worst shape 0.34"],
                 ["Finer", "#8 \u00b7 520 k cells \u00b7 h 0.68 mm \u00b7 worst shape 0.35"],
                 ["Extra fine", "build #9 was not delivered"],
                 ["Ratio", "1.44 \u00b7 1.45 \u00b7 1.43"], ["Saved as", "Shaft family v1 (4 of 5)"]]}


def test_a_finished_familys_link_compares_every_member_it_delivered(chat):
    chat.evaluate(f"""import('/static/js/workspace/registry.js').then((r) => r.emitPush({{status: 'card', card:
      {json.dumps(FOUR)}}}))""")
    chat.settle(0.2)
    link = "[...document.querySelectorAll('#cc > .lc-record')].filter((e) => e.checkVisibility()).at(-1).querySelector('.lc-link')"
    assert chat.evaluate(f"{link}.textContent") == "Compare the meshes"
    # the frame's open, watched: the link asks for the compare of the family's own meshes, in the card's order
    chat.evaluate("""import('/static/js/workspace/registry.js').then((r) => { window.__opened = [];
      r._bindFrame({ open: (id, args) => window.__opened.push([id, args]) }); })""")
    chat.evaluate(f"{link}.click()")
    chat.settle(0.1)
    assert chat.evaluate("window.__opened") == [["compare", {"builds": [5, 2, 3, 8]}]]
