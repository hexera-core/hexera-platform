# Responsibility: Verify the workspace frame (spec F1, F3, F4, F13) in a real browser on ?mock=1: the top row (part
#                 name, window icons), stacking two windows and keeping the choice over a reload, the Builds list with
#                 its study folder, ticks kept per part, a build click showing that build with "About #N" above the chat
#                 box, the build header with its step times, the outputs list, and a study's new builds filling in
#                 from study/worker pushes.
# Boundaries: the page is the shipped one; ?mock=1 (the shipped mock layer) stands in for the server.
from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import REPO, assert_clean

pytestmark = pytest.mark.ui

MOCK_DATA = REPO / "ui" / "js" / "api" / "mock_data"


def _fixture(name: str):
    return json.loads((MOCK_DATA / f"{name}.json").read_text())


def _demo(page, base_url, fresh: bool = True):
    """The demo part on screen: its conversation, build #14 in the viewer, the frame drawn."""
    page.open(f"{base_url}/ui?mock=1", ready="document.getElementById('stage').children.length > 0")
    if fresh:
        page.evaluate("localStorage.clear()")
        page.open(f"{base_url}/ui?mock=1", ready="document.getElementById('stage').children.length > 0")
    page.wait_for("document.documentElement.dataset.wsDemo === 'ready'", timeout=90, what="the demo part")
    page.wait_for("!!document.querySelector('#workbench > .ws-top .ws-win') && "
                  "!!document.querySelector('.v-bar > .ws-bh .bh-title')", timeout=60, what="the frame")


def _rows(page):
    return page.evaluate("[...document.querySelectorAll('.v-bar .ws-builds-list .bl-row')].map((r) => Number(r.dataset.n))")


# ---------------------------------------------------------------- the top row


def test_the_top_row_names_the_part_and_has_only_live_window_icons(page, base_url):
    _demo(page, base_url)
    got = page.evaluate("""(async () => {
      const r = await import('/static/js/workspace/registry.js');
      const top = document.querySelector('#workbench > .ws-top');
      const icons = [...top.querySelectorAll('.ws-win')].map((b) => [b.dataset.w, b.getAttribute('aria-pressed')]);
      const withIcon = r.windows().filter((w) => w.icon).map((w) => w.id);
      return { part: top.querySelector('.ws-cr-part') && top.querySelector('.ws-cr-part').textContent.trim(),
               icons, withIcon, box: top.getBoundingClientRect().height };
    })()""")
    assert got["part"], "the part has no name in the top row"
    ids = [i for i, _ in got["icons"]]
    assert "viewer" in ids and "builds" in ids
    assert set(ids) == {"viewer", "builds", *got["withIcon"]}, "an icon with no window behind it"
    assert dict(got["icons"])["viewer"] == "true"
    assert got["box"] > 0
    assert_clean(page, "the workspace top row")


def test_stacking_two_windows_is_kept_over_a_reload(page, base_url):
    _demo(page, base_url)
    # a second window to stack: a registered window from a package, or the Builds list's own pane with no result shown
    page.evaluate("""(async () => {
      const r = await import('/static/js/workspace/registry.js');
      if (!r.windowSpec('plot')) r.registerWindow({ id: 'plot', label: 'Plot', order: 40,
        icon: '<svg viewBox="0 0 24 24"><path d="M4 20h16"/></svg>',
        mount(el) { el.innerHTML = '<p class="t-plot">A plot</p>'; } });
    })()""")
    page.wait_for("!!document.querySelector('.ws-win[data-w=plot]')", what="the new icon")
    page.evaluate("document.querySelector('.ws-win[data-w=plot]').dispatchEvent("
                  "new MouseEvent('click', {bubbles: true, shiftKey: true}))")
    got = page.evaluate("""(() => {
      const wb = document.getElementById('workbench');
      const v = wb.querySelector(':scope > .viewer:not([hidden])'), p = wb.querySelector(':scope > .ws-pane[data-w=plot]');
      const r = (e) => e.getBoundingClientRect();
      return { show: wb.dataset.wsShow, stacked: wb.classList.contains('ws-stacked'),
               viewerTop: r(v).top, paneTop: r(p).top, viewerH: r(v).height, paneH: r(p).height,
               second: document.querySelector('.ws-win[data-w=plot]').classList.contains('is-second') };
    })()""")
    assert got["show"] == "viewer plot" and got["stacked"] and got["second"]
    assert got["paneTop"] > got["viewerTop"] and got["viewerH"] > 150 and got["paneH"] > 150
    kept = page.evaluate("localStorage.getItem('hexera.windows.mock-wing')")
    assert json.loads(kept)["show"] == ["viewer", "plot"]
    # a plain press shows one window again
    page.evaluate("document.querySelector('.ws-win[data-w=viewer]').click()")
    assert page.evaluate("document.getElementById('workbench').dataset.wsShow") == "viewer"
    # the Builds list opens in the facts panel and stays open over a reload
    page.evaluate("document.querySelector('.ws-win[data-w=builds]').click()")
    assert page.evaluate("document.querySelector('.v-bar > .ws-builds').open") is True
    _demo(page, base_url, fresh=False)
    assert page.evaluate("document.querySelector('.v-bar > .ws-builds').open") is True
    assert page.evaluate("document.querySelector('.ws-win[data-w=builds]').getAttribute('aria-pressed')") == "true"
    assert_clean(page, "stacked windows")


# the builds list held back 1.5 s on the next page loads, so a test can ask for a window before the part's row is up
# (whatever fetch the page installs - the mock layer's included - is wrapped as it is set)
_SLOW_BUILDS = """(() => { let cur = window.fetch;
  const wrap = (f) => (u, o) => /\\/builds(\\?|$)/.test(String(u && u.url || u))
    ? new Promise((r) => setTimeout(r, 1500)).then(() => f(u, o)) : f(u, o);
  cur = wrap(cur.bind(window));
  Object.defineProperty(window, 'fetch', { configurable: true, get: () => cur, set: (f) => { cur = wrap(f); } });
})();"""


def _slow_builds(page):
    return page._send("Page.addScriptToEvaluateOnNewDocument", {"source": _SLOW_BUILDS})["identifier"]


def _fast_builds(page, ident):
    page._send("Page.removeScriptToEvaluateOnNewDocument", {"identifier": ident})


def test_a_window_asked_for_while_the_part_loads_is_the_one_shown(page, base_url):
    """openWindow before the top row exists (a deep link, a package on load): the kept choice does not win over it."""
    page.open(f"{base_url}/ui?mock=1", ready="document.getElementById('stage').children.length > 0")
    page.evaluate("localStorage.clear(); localStorage.setItem('hexera.windows.mock-wing', "
                  "JSON.stringify({show: ['viewer'], builds: false})); true")
    slow = _slow_builds(page)
    page.open(f"{base_url}/ui?mock=1", ready="document.readyState === 'complete'")
    early = page.evaluate("""(async () => {
      await globalThis.__hexeraWorkspacePackages;
      const r = await import('/static/js/workspace/registry.js');
      if (!r.windowSpec('plot')) r.registerWindow({ id: 'plot', label: 'Plot', order: 40,
        icon: '<svg viewBox="0 0 24 24"><path d="M4 20h16"/></svg>',
        mount(el) { el.innerHTML = '<p class="t-plot">A plot</p>'; } });
      const early = !document.querySelector('#workbench > .ws-top .ws-win');
      r.openWindow('plot', {});
      return early;
    })()""")
    page.wait_for("document.documentElement.dataset.wsDemo === 'ready'", timeout=90, what="the demo part")
    page.wait_for("!!document.querySelector('#workbench > .ws-top .ws-win[data-w=plot]')", timeout=60, what="the row")
    page.settle(0.5)
    got = page.evaluate("""({ show: document.getElementById('workbench').dataset.wsShow,
      pressed: document.querySelector('.ws-win[data-w=plot]').getAttribute('aria-pressed'),
      pane: !!document.querySelector('#workbench > .ws-pane[data-w=plot]:not([hidden])') })""")
    assert early, "the row was already there: this run did not ask before it"
    assert got == {"show": "plot", "pressed": "true", "pane": True}, got
    # the Viewer asked for opens the work area too
    page.evaluate("document.getElementById('app').classList.remove('wb'); true")
    page.evaluate("(async () => (await import('/static/js/workspace/registry.js')).openWindow('viewer', {}))()")
    page.settle(0.4)
    assert page.evaluate("document.getElementById('app').classList.contains('wb')") is True
    assert page.evaluate("document.getElementById('workbench').dataset.wsShow") == "viewer"
    _fast_builds(page, slow)
    assert_clean(page, "a window asked for while loading")


def test_a_build_asked_for_in_the_viewer_while_the_part_loads_is_shown(page, base_url):
    """openWindow('viewer', {builds: [n]}) before the part's builds are read: build n is shown once they are."""
    page.open(f"{base_url}/ui?mock=1", ready="document.getElementById('stage').children.length > 0")
    page.evaluate("localStorage.clear(); true")
    slow = _slow_builds(page)
    page.open(f"{base_url}/ui?mock=1", ready="document.readyState === 'complete'")
    early = page.evaluate("""(async () => {
      await globalThis.__hexeraWorkspacePackages;
      const r = await import('/static/js/workspace/registry.js');
      const early = !(globalThis._wsdbg && globalThis._wsdbg.state().builds);
      r.openWindow('viewer', {builds: [12]});
      return early;
    })()""")
    page.wait_for("document.documentElement.dataset.wsDemo === 'ready'", timeout=90, what="the demo part")
    page.wait_for("!!document.querySelector('.v-bar > .ws-bh .bh-title')", timeout=60, what="the build header")
    page.wait_for("globalThis._wsdbg.state().shown === 12 && "
                  "document.querySelector('#workbench > .viewer:not([hidden])')?.dataset.wsBuild === '12'",
                  timeout=30, what="build #12 in the Viewer")
    assert early, "the builds were already read: this run did not ask before them"
    assert "#12" in page.evaluate("document.querySelector('.v-bar > .ws-bh .bh-title').textContent")
    assert page.evaluate("document.getElementById('app').classList.contains('wb')") is True
    _fast_builds(page, slow)
    assert_clean(page, "a build asked for while loading")


# ---------------------------------------------------------------- the Builds list


def test_the_builds_list_has_every_build_and_the_study_in_one_folder(page, base_url):
    _demo(page, base_url)
    page.evaluate("document.querySelector('.ws-win[data-w=builds]').click()")
    got = page.evaluate("""(() => {
      const list = document.querySelector('.v-bar .ws-builds-list');
      const folder = list.querySelector('.bl-study');
      const row = (n) => list.querySelector(`.bl-row[data-n="${n}"]`);
      const r14 = row(14), r13 = row(13), r4 = row(4);
      return {
        count: list.querySelectorAll('.bl-row').length,
        sum: document.querySelector('.v-bar > .ws-builds > summary').textContent,
        folder: folder && folder.querySelector('.bl-sname').textContent,
        folderDone: folder && folder.querySelector('.bl-sdone').textContent,
        inFolder: folder ? [...folder.querySelectorAll('.bl-row')].map((r) => Number(r.dataset.n)) : [],
        shown: [...list.querySelectorAll('.bl-row.is-shown')].map((r) => Number(r.dataset.n)),
        word14: r14.querySelector('.bl-word').textContent, ver14: r14.querySelector('.bl-ver') && r14.querySelector('.bl-ver').textContent,
        bar13: [...r13.querySelectorAll('.bl-bar i')].map((i) => i.className),
        word4: r4.querySelector('.bl-word').dataset.role,
      };
    })()""")
    assert got["count"] == 18 and got["sum"] == "Builds · 18"
    assert got["folder"].startswith("Study \u00b7 B") and got["inFolder"] == sorted(got["inFolder"], reverse=True)
    assert 14 in got["inFolder"] and 4 not in got["inFolder"]
    assert got["shown"] == [14] and got["word14"] == "Passed" and got["ver14"] == "v1.2"
    assert got["bar13"].count("on") == 2 and got["bar13"].count("now") == 1, "build #13 is on its third step"
    assert got["word4"] == "bad"
    assert_clean(page, "the Builds list")


def test_ticks_are_kept_per_part(page, base_url):
    _demo(page, base_url)
    page.evaluate("document.querySelector('.ws-win[data-w=builds]').click()")
    for n in (3, 9):
        page.evaluate(f"document.querySelector('.v-bar .ws-builds-list .bl-tick[data-tick=\"{n}\"]').click()")
    ctx = page.evaluate("window._wsdbg.frameContext().ticked")
    assert ctx == [3, 9]
    assert page.evaluate("document.querySelector('.v-bar .bl-row.is-shown').dataset.n") == "14", \
        "a tick changed the shown build"
    _demo(page, base_url, fresh=False)
    got = page.evaluate("[...document.querySelectorAll('.v-bar .ws-builds-list .bl-tick[aria-checked=true]')]"
                        ".map((t) => Number(t.dataset.tick))")
    assert sorted(got) == [3, 9]
    assert_clean(page, "ticks over a reload")


def test_a_build_click_shows_it_and_puts_about_above_the_chat_box(page, base_url):
    _demo(page, base_url)
    page.evaluate("document.querySelector('.ws-win[data-w=builds]').click()")
    page.evaluate("document.querySelector('.v-bar .ws-builds-list .bl-row[data-n=\"3\"]').click()")
    page.wait_for("!!document.querySelector('#viewer-mockjob-3:not([hidden]) .v-bar > .ws-bh .bh-title')",
                  timeout=60, what="build #3 in the viewer")
    got = page.evaluate("""(() => {
      const about = document.querySelector('.box-about');
      const v = document.querySelector('#viewer-mockjob-3');
      return { about: about && !about.hidden && about.textContent, title: v.querySelector('.bh-title').textContent,
               others: document.querySelectorAll('#workbench > .viewer:not([hidden])').length,
               shown: v.querySelector('.ws-builds-list .bl-row.is-shown').dataset.n };
    })()""")
    assert got["about"] == "About #3✕" and "#3 " in got["title"] and got["others"] == 1 and got["shown"] == "3"
    assert_clean(page, "a build shown from the list")


# ---------------------------------------------------------------- the build header and outputs


def test_the_build_header_has_its_step_times_and_the_outputs_list(page, base_url):
    _demo(page, base_url)
    want = _fixture("build")
    got = page.evaluate("""(() => {
      const bh = document.querySelector('.v-bar > .ws-bh'), out = document.querySelector('.v-bar > .ws-out');
      const ov = out.querySelector('details.ov');
      ov.open = true;
      return { title: bh.querySelector('.bh-title').textContent,
               steps: [...bh.querySelectorAll('.bh-steps li')].map((li) => li.textContent),
               outputs: [...out.querySelectorAll('.ov-rows > div')].map((d) => d.querySelector('dt').textContent),
               links: [...out.querySelectorAll('a.ov-a')].map((a) => a.getAttribute('href')).filter(Boolean).length };
    })()""")
    assert "#14 " in got["title"]
    assert len(got["steps"]) == len(want["steps"]) and all(any(ch.isdigit() for ch in s) for s in got["steps"])
    assert got["outputs"], "no outputs listed"
    assert got["links"] >= 1
    assert_clean(page, "the build header and outputs")


# ---------------------------------------------------------------- study pushes fill the list


def test_study_and_worker_pushes_fill_the_study_folder(page, base_url):
    _demo(page, base_url)
    page.evaluate("document.querySelector('.ws-win[data-w=builds]').click()")
    study = page.evaluate("window._wsdbg.state().studies[0]")
    rnd = {"n": 3, "why": "Finer at the flap.", "workers": [{"build": 19, "state": "working", "step": 2, "since": None,
                                                              "status": None}]}
    pushed = {"status": "study", "study": {**study, "rounds": study["rounds"] + [rnd]}}
    page.evaluate(f"""(async () => {{
      const {{ play }} = await import('/static/js/api/mock_push.js');
      await play([{json.dumps(pushed)}], {{gapMs: 10}});
    }})()""")
    page.wait_for("!!document.querySelector('.v-bar .bl-study .bl-row[data-n=\"19\"]')", what="#19 in the study folder")
    row = page.evaluate("""(() => { const r = document.querySelector('.v-bar .bl-study .bl-row[data-n="19"]');
      return { word: r.querySelector('.bl-word').textContent, bar: [...r.querySelectorAll('.bl-bar i')].map((i) => i.className) }; })()""")
    assert row["word"] == "Building" and row["bar"].count("on") == 1 and row["bar"].count("now") == 1
    # its worker moves on a step
    page.evaluate(f"""(async () => {{
      const {{ play }} = await import('/static/js/api/mock_push.js');
      await play([{{status: 'worker', study_id: {json.dumps(study['id'])},
                   worker: {{build: 19, state: 'working', step: 4, since: null, status: null}}}}], {{gapMs: 10}});
    }})()""")
    page.wait_for("[...document.querySelectorAll('.v-bar .bl-row[data-n=\"19\"] .bl-bar i.on')].length === 3",
                  what="#19 on its fourth step")
    assert_clean(page, "a study filling in")


# ---------------------------------------------------------------- the empty state


def test_the_empty_page_shows_what_to_say_under_the_drop_zone(page, base_url):
    page.open(f"{base_url}/ui", ready="document.getElementById('stage').children.length > 0")
    page.wait_for("!!document.querySelector('#empty #ws-empty')", what="the empty state's asks")
    got = page.evaluate("""(() => {
      const e = document.querySelector('#ws-empty'), drop = document.querySelector('#empty .drop-box');
      return { title: e.querySelector('.ws-empty-title').textContent, asks: e.querySelectorAll('.ws-empty-asks li').length,
               under: drop.getBoundingClientRect().bottom <= e.getBoundingClientRect().top + 1,
               buttons: e.querySelectorAll('button, input, textarea').length };
    })()""")
    assert got == {"title": "Mesh your part", "asks": 3, "under": True, "buttons": 0}
    assert_clean(page, "the empty page")


# ---------------------------------------------------------------- the status chip, chat folded

_CHIP_CLEAR = """(() => {
  const r = (el) => el.getBoundingClientRect();
  const hit = (a, b) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
  const chip = document.getElementById('api-status'), c = r(chip), bar = r(document.getElementById('upload-bar'));
  const pane = document.querySelector('#workbench > .ws-pane:not([hidden])');
  const covered = pane ? [...pane.querySelectorAll('*')].filter((e) => !e.children.length && e.textContent.trim()
    && r(e).width > 0 && hit(c, r(e))).map((e) => e.textContent.trim().slice(0, 40)) : ['no window shown'];
  const near = ['file-label', 'wb-toggle'].filter((id) => { const e = document.getElementById(id);
    return e && r(e).width > 0 && hit(c, r(e)); });
  const gear = document.querySelector('header .h-settings');
  return { shown: c.width > 0 && c.height > 0, inBar: c.top >= bar.top && c.bottom <= bar.bottom && c.left >= bar.left
           && c.right <= bar.right, covered, near, gear: !!gear && r(gear).width > 0 && hit(c, r(gear)) };
})()"""


@pytest.mark.parametrize("w,h", [(1920, 1000), (1280, 800), (800, 900)])
def test_the_status_chip_sits_in_the_top_row_and_never_covers_a_window(page, base_url, w, h):
    page._send("Emulation.setDeviceMetricsOverride", {"width": w, "height": h, "deviceScaleFactor": 1, "mobile": False})
    try:
        _demo(page, base_url)
        page.evaluate("document.getElementById('wb-toggle').click(); true")
        page.wait_for("document.getElementById('app').classList.contains('wb-collapsed')", what="the chat to fold")
        # a window whose title row starts at the work area's top left (09's Plot, or a stand-in where it is not in)
        page.evaluate("""(async () => {
          const r = await import('/static/js/workspace/registry.js');
          if (!r.windowSpec('plot')) r.registerWindow({ id: 'plot', label: 'Plot', order: 40,
            icon: '<svg viewBox="0 0 24 24"><path d="M4 20h16"/></svg>',
            mount(el) { el.innerHTML = '<h2 class="t-plot">Plot · 1 build ticked</h2>'; } });
          r.openWindow('plot', {});
        })()""")
        page.wait_for("!!document.querySelector('#workbench > .ws-pane[data-w=\"plot\"]:not([hidden])')", what="Plot")
        # round 2: "cannot tell" is not said at all; down is said, small, in the top row
        for state, label in (("unknown", "Status unknown"), ("down", "Some services are down"), ("down", "Reconnecting…")):
            page.evaluate(f"(() => {{ const c = document.getElementById('api-status'); c.dataset.state = '{state}';"
                          f" document.getElementById('api-lbl').textContent = '{label}'; return true; }})()")
            page.settle(0.3)
            got = page.evaluate(_CHIP_CLEAR)
            if state == "unknown":
                assert not got["shown"], (w, state, got)
                continue
            assert got == {"shown": True, "inBar": True, "covered": [], "near": [], "gear": False}, (w, state, got)
    finally:
        page._send("Emulation.clearDeviceMetricsOverride", {})


# ---------------------------------------------------------------- round 2 of the chat look (cleaner, no gradient)

def _sized(page, w, h):
    page._send("Emulation.setDeviceMetricsOverride", {"width": w, "height": h, "deviceScaleFactor": 1, "mobile": False})


def _unsized(page):
    page._send("Emulation.clearDeviceMetricsOverride", {})


@pytest.mark.parametrize("w,h", [(1440, 900), (1920, 1080)])
def test_round2_a_flat_pane_with_nothing_above_the_messages(page, base_url, w, h):
    _sized(page, w, h)
    try:
        _demo(page, base_url)
        # (the demo's part is drawn: the chat is the see-through glass over it - solid before a part, see
        # test_the_chat_is_see_through_once_a_part_is_shown)
        page.wait_for("!!document.querySelector('#workbench > .viewer canvas')", timeout=30, what="the part drawn")
        page.settle(0.3)
        got = page.evaluate("""(() => {
          const cs = (e) => getComputedStyle(e), r = (e) => e.getBoundingClientRect();
          const stage = document.getElementById('stage'), bar = document.getElementById('upload-bar');
          const shownInBar = [...bar.children].filter((e) => r(e).width > 0 && cs(e).display !== 'none'
            && cs(e).visibility !== 'hidden').map((e) => e.id || e.className);
          const file = document.querySelector('.ws-top .ws-cr-file');
          const onTop = (e) => { const b = r(e); const t = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
            return !!t && (t === e || e.contains(t)); };
          const crumbsOnTop = [...document.querySelectorAll('.ws-top .ws-cr:not([hidden])')].every(onTop);
          const toggleOnTop = onTop(document.getElementById('wb-toggle'));
          const first = document.querySelector('#cc > *');
          const chip = document.getElementById('api-status');
          return { bg: cs(stage).backgroundColor, img: cs(stage).backgroundImage, page: cs(document.getElementById('app')).backgroundColor,
                   blur: cs(stage).backdropFilter, shownInBar, file: file && !file.hidden ? file.textContent : null,
                   barTop: r(bar).top, barBottom: r(bar).bottom, firstTop: first ? r(first).top : null,
                   chipState: chip.dataset.state, chipShown: r(chip).width > 0, crumbsOnTop, toggleOnTop };
        })()""")
        assert got["img"] == "none" and got["blur"] == "blur(26px) saturate(1.3)", got
        assert got["bg"] == "rgba(6, 6, 6, 0.6)", got   # the old result view's glass (refit.css --rf-glass)
        assert got["shownInBar"] == ["wb-toggle"], got
        assert got["file"] == "wing_v3.step" and got["crumbsOnTop"] and got["toggleOnTop"], got
        assert got["chipState"] == "ok" or not got["chipShown"], "the badge shows when the link is not down"
        # the link down: a small badge in the top row, over no message
        page.evaluate("(() => { const c = document.getElementById('api-status'); c.dataset.state = 'down';"
                      " document.getElementById('api-lbl').textContent = 'Reconnecting…'; return true; })()")
        page.settle(0.3)
        down = page.evaluate("""(() => { const c = document.getElementById('api-status').getBoundingClientRect();
          const s = document.querySelector('#stage > .scroll').getBoundingClientRect();
          return { top: c.top, bottom: c.bottom, h: c.height, right: c.right, stageTop: s.top }; })()""")
        assert down["h"] > 0 and down["h"] <= 22 and down["bottom"] <= 44 and down["bottom"] <= down["stageTop"], down
    finally:
        _unsized(page)


@pytest.mark.parametrize("w,h", [(1280, 800), (1440, 900), (1920, 1080), (2560, 1440)])
def test_round2_the_box_lines_up_with_the_column_and_its_rim_is_faint(page, base_url, w, h):
    _sized(page, w, h)
    try:
        _demo(page, base_url)
        got = page.evaluate("""(() => {
          const cc = document.getElementById('cc'), box = document.getElementById('input-inner');
          const c = cc.getBoundingClientRect(), b = box.getBoundingClientRect(), cs = getComputedStyle(cc);
          const s = getComputedStyle(document.querySelector('#stage > .scroll'));
          const tok = getComputedStyle(document.documentElement).getPropertyValue('--border').trim();
          return { left: c.left + parseFloat(cs.paddingLeft), right: c.right - parseFloat(cs.paddingRight),
                   boxLeft: b.left, boxRight: b.right, sbw: s.scrollbarWidth, sbc: s.scrollbarColor, tok };
        })()""")
        rim = "getComputedStyle(document.getElementById('input-inner'), '::before').borderTopColor"
        page.evaluate("document.activeElement && document.activeElement.blur(); true")
        page.settle(0.4)
        got["before"] = page.evaluate(rim)
        page.evaluate("document.getElementById('chat-input').focus(); true")
        page.settle(0.4)
        got["focused"] = page.evaluate(rim)
        page.settle(1.2)   # the scrollbar fades out a moment after the last scroll (the demo's own)
        got["sbc"] = page.evaluate("getComputedStyle(document.querySelector('#stage > .scroll')).scrollbarColor")
        assert abs(got["left"] - got["boxLeft"]) <= 1 and abs(got["right"] - got["boxRight"]) <= 1, (w, got)
        assert got["before"].endswith(".14)") and got["focused"].endswith(".28)"), got
        assert got["sbw"] == "thin" and got["sbc"].count("rgba(0, 0, 0, 0)") == 2, got
    finally:
        _unsized(page)


_FILL = """(() => { const S = window.__S; for (let i = 0; i < 24; i++)
  S.chat(i % 2 ? 'assistant' : 'user', 'A line of the conversation, number ' + i + ', long enough to wrap a little.');
  return true; })()"""
_WHERE = """(() => { const s = document.querySelector('#stage > .scroll'); const l = document.querySelector('#stage > .cl-latest');
  return { gap: Math.round(s.scrollHeight - s.scrollTop - s.clientHeight), top: Math.round(s.scrollTop),
           latest: !!l && !l.hidden && l.getBoundingClientRect().height > 0 }; })()"""


def _long_chat(page, base_url):
    _sized(page, 1440, 700)
    _demo(page, base_url)
    page.evaluate("(async () => { window.__S = (await import('/static/js/render/stage.js')).Stage; })()")
    page.evaluate(_FILL)
    page.settle(0.3)


_ALIGN = """(() => { const cc = document.getElementById('cc'), cs = getComputedStyle(cc), c = cc.getBoundingClientRect();
  const b = document.getElementById('input-inner').getBoundingClientRect(), s = document.querySelector('#stage > .scroll');
  return { left: Math.round(c.left + parseFloat(cs.paddingLeft) - b.left), right: Math.round(c.right - parseFloat(cs.paddingRight) - b.right),
           gutter: s.offsetWidth - s.clientWidth }; })()"""


def test_round2_new_lines_and_streamed_words_keep_the_bottom_in_view(page, base_url):
    try:
        _long_chat(page, base_url)
        # a long conversation has a scrollbar: the box still lines up with the column
        al = page.evaluate(_ALIGN)
        assert abs(al["left"]) <= 1 and abs(al["right"]) <= 1, al
        # (the bottom within a moment: a part drawn late widens the see-through chat's margin and the text reflows; the
        # page follows it on the next frame)
        _at_bottom = "(() => { const s = document.querySelector('#stage > .scroll'); return s.scrollHeight - s.scrollTop - s.clientHeight <= 2; })()"
        page.wait_for(_at_bottom, timeout=2, what="the bottom in view")
        page.evaluate("window.__S.chat('assistant', 'One more.'); true")
        page.settle(0.2)
        page.wait_for(_at_bottom, timeout=2, what="a new message kept at the bottom")
        # a reply streamed word by word into its message
        page.evaluate("""(async () => { const g = window.__S.chat('assistant', 'Streaming');
          const t = (g && g.querySelector('.txt, .bubble, p')) || g || document.querySelector('#cc > :last-child');
          for (let i = 0; i < 40; i++) { t.append(' word' + i + (i % 8 === 7 ? '\\n' : '')); await new Promise((r) => setTimeout(r, 10)); }
        })()""")
        page.settle(0.3)
        got = page.evaluate(_WHERE)
        assert got["gap"] <= 2 and not got["latest"], got
    finally:
        _unsized(page)


def test_round2_scrolled_up_is_not_pulled_down_and_latest_takes_them_back(page, base_url):
    try:
        _long_chat(page, base_url)
        page.evaluate("document.querySelector('#stage > .scroll').scrollTop = 0; true")
        page.settle(0.3)
        page.evaluate("window.__S.chat('assistant', 'Something new while they read.'); true")
        page.settle(0.4)
        got = page.evaluate(_WHERE)
        assert got["top"] == 0 and got["latest"], got
        page.evaluate("document.querySelector('#stage > .cl-latest').click(); true")
        page.settle(0.3)
        got = page.evaluate(_WHERE)
        assert got["gap"] <= 2 and not got["latest"], got
        # and following again: the next line keeps the bottom
        page.evaluate("window.__S.chat('assistant', 'And again.'); true")
        page.settle(0.2)
        assert page.evaluate(_WHERE)["gap"] <= 2
    finally:
        _unsized(page)


def test_round2_sending_jumps_to_the_bottom(page, base_url):
    try:
        _long_chat(page, base_url)
        page.evaluate("document.querySelector('#stage > .scroll').scrollTop = 0; true")
        page.settle(0.3)
        page.evaluate("""(() => { const i = document.getElementById('chat-input'); i.disabled = false; i.focus();
          i.value = 'what is the worst cell on #14?'; i.dispatchEvent(new Event('input', {bubbles: true}));
          const s = document.getElementById('send-btn'); s.disabled = false; s.click(); return true; })()""")
        page.settle(0.6)
        got = page.evaluate(_WHERE)
        assert got["gap"] <= 2 and not got["latest"], got
    finally:
        _unsized(page)


def test_round2_a_saved_chat_opens_at_the_bottom_and_a_short_one_sits_on_the_box(page, base_url):
    try:
        _sized(page, 1440, 520)
        _demo(page, base_url)
        page.settle(1.0)
        got = page.evaluate(_WHERE)
        assert got["gap"] <= 2, got
        _sized(page, 1440, 1400)
        page.settle(0.5)
        sit = page.evaluate("""(() => { const r = (e) => e.getBoundingClientRect();
          const items = [...document.querySelectorAll('#cc > *')].filter((e) => r(e).height > 0);
          const s = r(document.querySelector('#stage > .scroll')), box = r(document.getElementById('input-inner'));
          return { above: r(items[0]).top - s.top, below: box.top - r(items.at(-1)).bottom }; })()""")
        assert sit["above"] > 150 and sit["below"] < 60, sit
    finally:
        _unsized(page)


# ---------------------------------------------------------------- pkg 10's round-1 list (01's items)

def _open_builds(page):
    page.evaluate("""(() => { const d = document.querySelector('.v-bar > .ws-builds'); if (d) d.open = true;
      document.querySelectorAll('.v-bar .bl-study').forEach((f) => { f.open = true; }); return true; })()""")
    page.settle(0.3)


@pytest.mark.parametrize("w,h", [(1280, 800), (1440, 900), (1920, 1080)])
def test_round1_the_builds_list_says_study_and_failed_checks_in_full(page, base_url, w, h):
    _sized(page, w, h)
    try:
        _demo(page, base_url)
        _open_builds(page)
        got = page.evaluate("""(() => {
          const sname = document.querySelector('.v-bar .bl-study .bl-sname');
          const fails = [...document.querySelectorAll('.v-bar .bl-row .bl-fail')].map((f) => ({ text: f.textContent,
            cut: f.scrollWidth > f.clientWidth + 1, h: f.getBoundingClientRect().height,
            inRow: f.closest('.bl-row').getBoundingClientRect().bottom >= f.getBoundingClientRect().bottom }));
          const tags = [...document.querySelectorAll('.v-bar .bl-row .bl-tag')].filter((t) => t.textContent)
            .map((t) => ({ text: t.textContent, cut: t.scrollWidth > t.clientWidth + 1 }));
          return { sname: sname.textContent, title: sname.title, fails, tags };
        })()""")
        assert got["sname"].startswith("Study \u00b7 Best shape") and got["title"] == got["sname"], got
        assert got["fails"], "no build with a failed check in the demo"
        for f in got["fails"]:
            assert f["text"] in ("Fails 1 check",) or (f["text"].startswith("Fails ") and f["text"].endswith(" checks")), f
            assert not f["cut"] and f["h"] > 0 and f["inRow"], (w, f)
        assert got["tags"] and not [t for t in got["tags"] if t["cut"]], (w, got["tags"])
    finally:
        _unsized(page)


@pytest.mark.parametrize("w,h", [(1280, 800), (1440, 900), (1920, 1080)])
def test_round1_colour_by_is_said_once_and_the_parts_menu_stays_clear_of_the_panel(page, base_url, w, h):
    _sized(page, w, h)
    try:
        _demo(page, base_url)
        # a real click (the toolbar opens on the pointer's click, as a reader's)
        at = page.evaluate("""(() => { const v = [...document.querySelectorAll('#workbench > .viewer')].find((e) => e.offsetParent);
          const r = v.querySelector('.vt-btn[data-tool="parts"]').getBoundingClientRect();
          return [r.left + r.width / 2, r.top + r.height / 2]; })()""")
        page.settle(1.0)   # the toolbar is wired once the mesh is in
        for _ in range(5):
            for kind in ("mousePressed", "mouseReleased"):
                page._send("Input.dispatchMouseEvent", {"type": kind, "x": at[0], "y": at[1], "button": "left", "clickCount": 1})
            page.settle(0.4)
            if page.evaluate("[...document.querySelectorAll('.v-ov-parts')].some((o) => !o.hidden)"):
                break
        got = page.evaluate("""(() => {
          const r = (e) => e.getBoundingClientRect();
          const v = [...document.querySelectorAll('#workbench > .viewer')].find((e) => e.offsetParent);
          const strip = v.querySelector('.v-heatctl');
          const menu = v.querySelector('.v-ov-parts'), bar = v.querySelector('.v-bar'), cc = document.getElementById('stage');
          const colour = menu.querySelector('.vo-colour-row');
          const words = (el) => el ? [...el.querySelectorAll('[data-metric], [data-colour]')].map((a) => a.textContent.trim().toLowerCase()) : [];
          return { stripShown: !!strip && r(strip).height > 0, stripWords: words(strip),
                   menuWords: words(colour), colourShown: !!colour && !colour.hidden && r(colour).height > 0,
                   menuLeft: r(menu).left, menuRight: r(menu).right, barLeft: bar ? r(bar).left : null, chatRight: r(cc).right,
                   menuShown: !menu.hidden && r(menu).width > 0 };
        })()""")
        assert not got["stripShown"], got
        assert got["menuShown"] and got["colourShown"], got
        assert set(got["stripWords"]) <= set(got["menuWords"]), "a measure only the hidden line offered"
        assert got["barLeft"] is None or got["menuRight"] <= got["barLeft"], (w, got)
        assert got["menuLeft"] >= got["chatRight"], (w, got)
    finally:
        _unsized(page)



# ---------------------------------------------------------------- limits, the stand-in card's words, a part with no file

def test_limits_read_as_every_screen_writes_them(page, base_url):
    """07's rule (measures/ramp.fmtValue): two decimals below 1, "limit 0.10"; the degree sign on the number."""
    _demo(page, base_url)
    got = page.evaluate("""(async () => {
      const rp = await import('/static/js/viewer/result_panel.js');
      const fea = rp.keyNumbers({ fea: { elements: 1200, check: { rows: [
        { key: 'fea_min_scaled_jacobian', measured: 0.42, limit: 0.1, ok: true }] }, through_wall: { ok: true, min: 3 } } });
      const cfd = rp.keyNumbers({ cell_count: 5, quality: { max_non_ortho: 65.4 }, quality_fields: { metrics: {
        non_ortho: { limit: 70 }, skewness: { max: 2.95, limit: 4, boundary_limit: 20 } } } });
      const eng = rp.keyNumbers({ fea: { panel: { elements: 10, worst_shape: 0.31, under_floor: 0, floor: 0.1 } } });
      const sub = (list, k) => (list.find((r) => r.k === k) || {}).sub;
      const page = document.body.innerText;
      return { sj: sub(fea, 'Worst scaled Jacobian'), no: sub(cfd, 'Worst non-ortho'), sk: sub(cfd, 'Worst skewness'),
               floor: sub(eng, 'Worst element'), card: [...document.querySelectorAll('.rc-big span, .rc-axis span')].map((s) => s.textContent),
               oneDecimal: (page.match(/limit 0\\.\\d(?!\\d)/g) || []) };
    })()""")
    assert got["sj"] == "limit 0.10", got
    assert got["no"] == "limit 70°" and got["sk"] == "limit 4 · 20 at walls", got
    assert got["floor"].endswith("under 0.10"), got
    assert got["oneDecimal"] == [], got


def test_the_stand_in_card_says_show_in_viewer_as_the_chat_cards_do(page, base_url):
    _demo(page, base_url)
    page.evaluate("""(async () => { const r = await import('/static/js/workspace/registry.js');
      r.emitPush({ status: 'card', card: { kind: 'zz_nobody', ref: 14, title: 'Build #14 · Passed', rows: [],
                   buttons: ['open_outputs', 'show_in_viewer'] } }); })()""")
    page.wait_for("!!document.querySelector('.im-card[data-card-kind=\"zz_nobody\"]')", what="the stand-in card")
    words = page.evaluate("[...document.querySelector('.im-card[data-card-kind=\"zz_nobody\"]').querySelectorAll('button')]"
                          ".map((b) => b.textContent.trim())")
    assert "Show in Viewer" in words and "Show in viewer" not in words, words


@pytest.mark.parametrize("w,h", [(1440, 900), (1920, 1080)])
def test_a_part_with_no_file_keeps_the_top_row_and_its_crumbs(page, base_url, w, h):
    """A run reopened from a part with no CAD file: no file name and no upload button in the bar (composer.js removes
    it). The bar used to vanish (theme.css) and the conversation ran up over the crumbs (pkg 10's real-data walk)."""
    _sized(page, w, h)
    try:
        _demo(page, base_url)
        page.evaluate("""(() => { const b = document.getElementById('upload-btn'); if (b) b.remove();
          const l = document.getElementById('file-label'); l.className = ''; l.textContent = ''; return true; })()""")
        page.settle(0.4)
        got = page.evaluate("""(() => {
          const r = (e) => e.getBoundingClientRect();
          const onTop = (e) => { const b = r(e); const t = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
            return !!t && (t === e || e.contains(t)); };
          return { part: onTop(document.querySelector('.ws-top .ws-cr-part')), toggle: onTop(document.getElementById('wb-toggle')),
                   stageTop: r(document.getElementById('stage')).top };
        })()""")
        assert got["part"] and got["toggle"] and got["stageTop"] >= 44, (w, got)
    finally:
        _unsized(page)


# ---------------------------------------------------------------- the top row is the frame's, on every screen (18 Dec)

LONG_PART = "Exercise 2 Ong Cheo bracket assembly for the long name test"
LONG_FILE = "exercise_2_ong_cheo_bracket_assembly_rev_c_final_v7.step"
WIDTHS = [(1280, 800), (1440, 900), (1920, 1080), (2560, 1440)]


def _long_names(page):
    page.evaluate(f"""(() => {{ document.querySelector('.ws-top .ws-cr-part').textContent = {LONG_PART!r};
      document.getElementById('file-label').textContent = {LONG_FILE!r}; return true; }})()""")


def _cad(page, session="ws-cad"):
    """The real CAD stage (the intake: the part before meshing, #app.intake, a .gc-stage with its one panel) opened over
    the demo, as test_geometry_stage opens it: only the network is stood in for."""
    from test_geometry_stage import _check, _skin
    page.evaluate("""(async () => {
      const SKIN = __SKIN__, CHECK = __CHECK__;
      const real = window.fetch.bind(window);
      window.fetch = (u, o) => String(u).includes('/check/skin')
        ? Promise.resolve(new Response(JSON.stringify(SKIN), {status: 200, headers: {'Content-Type': 'application/json'}}))
        : real(u, o);
      const { openGeometryStage } = await import('/static/js/viewer/geometry_stage.js');
      await openGeometryStage('__S__', CHECK, async () => ({message: 'ok'}),
        {anchorEl: document.getElementById('stage'), fallback: () => {}, amend: async () => ({ok: true})});
    })()""".replace("__SKIN__", json.dumps(_skin())).replace("__CHECK__", json.dumps({**_check(), "go": True}))
       .replace("__S__", session), timeout=60)
    page.wait_for(f"window._vdbg && window._vdbg['gstage:{session}'] && document.getElementById('app').classList.contains('intake')"
                  " && !!document.querySelector('#workbench > .viewer.gc-stage.info-tab:not([hidden])')",
                  timeout=90, what="the CAD stage")


def _fold_chat(page, folded):
    if page.evaluate("document.getElementById('app').classList.contains('wb-collapsed')") != folded:
        page.evaluate("document.getElementById('wb-toggle').click(); true")
    page.wait_for(f"document.getElementById('app').classList.contains('wb-collapsed') === {str(folded).lower()}",
                  what="the chat fold")


def _show(page, wid):
    page.evaluate(f"(async () => (await import('/static/js/workspace/registry.js')).openWindow('{wid}', {{}}))()")
    page.wait_for(f"(document.getElementById('workbench').dataset.wsShow || '').split(' ')[0] === '{wid}'",
                  what=f"the {wid} window")
    page.settle(0.4)


_TOP_CLEAR = """(() => {
  const r = (e) => e.getBoundingClientRect(), shown = (e) => !!e && r(e).width > 0 && r(e).height > 0
    && getComputedStyle(e).visibility !== 'hidden';
  const hit = (a, b) => a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 1 && b.top < a.bottom - 1;
  const onTop = (e) => { const b = r(e); const t = document.elementFromPoint(b.left + Math.min(b.width / 2, 20), b.top + b.height / 2);
    return !!t && (t === e || e.contains(t)); };
  const top = document.querySelector('#workbench > .ws-top');
  const crumbs = [...top.querySelectorAll('.ws-cr')].filter(shown), icons = [...top.querySelectorAll('.ws-win')].filter(shown);
  const bars = [...document.querySelectorAll('#workbench .vt')].filter(shown);
  // every window's own words: the panes, and the shown viewer's panel (the part's facts, the result's)
  const hosts = [...document.querySelectorAll('#workbench > .ws-pane:not([hidden]), #workbench > .viewer:not([hidden]) > .v-bar')].filter(shown);
  const texts = hosts.flatMap((p) => [...p.querySelectorAll('*')].filter((e) => !e.children.length && e.textContent.trim() && shown(e)));
  const bad = [];
  for (const c of crumbs.concat(icons)) {
    if (!onTop(c)) bad.push('covered: ' + c.textContent.trim().slice(0, 30));
    for (const b of bars) if (hit(r(c), r(b))) bad.push('under the tool bar: ' + c.textContent.trim().slice(0, 30));
    for (const t of texts) if (hit(r(c), r(t))) bad.push('over window text: ' + t.textContent.trim().slice(0, 30));
  }
  // nothing of a window above the row's foot
  for (const t of texts) if (r(t).top < r(top).bottom - 1) bad.push('window text in the top row: ' + t.textContent.trim().slice(0, 30));
  for (const b of bars) if (r(b).top < r(top).bottom - 1) bad.push('tool bar in the top row');
  // the row is the page's colour between the crumbs and the icons (no band of its own)
  const bg = (e) => { for (; e; e = e.parentElement) { const c = getComputedStyle(e).backgroundColor;
    if (c && c !== 'rgba(0, 0, 0, 0)' && c !== 'transparent') return c; } return ''; };
  const lastCrumb = crumbs.length ? r(crumbs[crumbs.length - 1]).right : r(top).left, firstIcon = icons.length ? r(icons[0]).left : r(top).right;
  const page = getComputedStyle(document.getElementById('app')).backgroundColor;
  for (const f of [0.25, 0.5, 0.75]) {
    const x = lastCrumb + (firstIcon - lastCrumb) * f, e = document.elementFromPoint(x, r(top).top + 6);
    if (e && bg(e) !== page) bad.push('a band in the top row at x=' + Math.round(x) + ': ' + bg(e) + ' (page ' + page + ')');
  }
  return { bad, crumbs: crumbs.length, icons: icons.length };
})()"""


@pytest.mark.parametrize("w,h", WIDTHS)
def test_the_top_row_is_the_frames_on_every_screen(page, base_url, w, h):
    """Areen, dev, 18 Dec: the CAD stage's tool bar sat on the crumbs, the icons on the part panel's title, the crumbs
    on Compare's and Pipeline's titles, and folded a grey band ran across the top. Long part and file names, the mesh
    view and the real CAD stage, chat open and folded, the viewer and every window with an icon: the crumbs and the
    icons are on top, nothing of a window is in the row, and the row is the page's colour."""
    _sized(page, w, h)
    try:
        _demo(page, base_url)
        _long_names(page)
        ids = page.evaluate("(async () => (await import('/static/js/workspace/registry.js')).windows()"
                            ".filter((x) => x.icon).map((x) => x.id))()")
        problems = []
        for cad in (False, True):
            if cad:
                _show(page, "viewer")
                _fold_chat(page, False)
                _cad(page)
                _long_names(page)
            for folded in (False, True):
                _fold_chat(page, folded)
                for wid in ["viewer"] + [i for i in ids if i != "viewer"]:
                    _show(page, wid)
                    got = page.evaluate(_TOP_CLEAR)
                    if got["bad"] or not got["crumbs"] or not got["icons"]:
                        problems.append((w, "cad" if cad else "mesh", "folded" if folded else "open", wid, got))
        assert not problems, problems[:4]
    finally:
        _unsized(page)


_CORNER = """(() => {
  const r = (e) => e && e.getBoundingClientRect();
  const fold = r(document.getElementById('wb-toggle')), side = r(document.querySelector('.shell__show'));
  const first = r([...document.querySelectorAll('#workbench > .ws-top .ws-cr')].find((e) => r(e).width > 0));
  const glyph = (e, pseudo) => { const s = getComputedStyle(e, pseudo); return [parseFloat(s.width), parseFloat(s.height)]; };
  const sideSvg = document.querySelector('.shell__show svg');
  // the fold's mark is its ::before: where the box puts it (grid rows, flex) decides its line, so it is measured too
  const tg = document.getElementById('wb-toggle'), ps = getComputedStyle(tg, '::before');
  const probe = document.createElement('span');
  probe.style.cssText = `display:block;flex:none;width:${ps.width};height:${ps.height};border:${ps.borderTopWidth} solid transparent`;
  tg.prepend(probe); const mark = r(probe); probe.remove();
  return { fold: [fold.left, fold.top, fold.width, fold.height], side: side && [side.left, side.top, side.width, side.height],
           foldGlyph: glyph(document.getElementById('wb-toggle'), '::before'),
           sideGlyph: sideSvg ? [r(sideSvg).width, r(sideSvg).height] : null,
           sideBorder: side ? getComputedStyle(document.querySelector('.shell__show')).borderTopWidth : null,
           crumb: first ? first.left : null, crumbMid: first ? first.top + first.height / 2 : null,
           markMid: mark.top + mark.height / 2 };
})()"""


@pytest.mark.parametrize("w,h", WIDTHS)
def test_the_top_left_corner_lines_up_and_the_crumbs_start_after_the_fold(page, base_url, w, h):
    """Areen, 18 Dec: the console's Show sidebar button and the « fold were different sizes on different lines, and the
    fold sat on the P of PROJECTS (chat folded). The console's shell is stood in for: its stylesheet, its class and its
    button, as apps/console draws them."""
    _sized(page, w, h)
    try:
        _demo(page, base_url)
        page.evaluate("""(async () => {
          const l = document.createElement('link'); l.rel = 'stylesheet'; l.href = '/static/css/dashboard.css';
          await new Promise((ok) => { l.onload = ok; l.onerror = ok; document.head.appendChild(l); });
          const b = document.createElement('button'); b.className = 'shell__show'; b.type = 'button';
          b.innerHTML = '<svg aria-hidden="true" fill="none" stroke="currentColor" viewBox="0 0 16 16"><rect height="10" rx="1.5" width="12" x="2" y="3"/><path d="M6 3v10"/></svg>';
          document.body.appendChild(b); return true; })()""")
        problems = []
        for cad in (False, True):
            if cad:
                _fold_chat(page, False)
                _cad(page)
            for hidden in (False, True):
                shown = "''" if hidden else "'none'"
                page.evaluate(f"document.body.classList.toggle('shell--hidden', {str(hidden).lower()}); "
                              f"document.querySelector('.shell__show').style.display = {shown}; true")
                for folded in (False, True):
                    _fold_chat(page, folded)
                    page.settle(0.3)
                    c = page.evaluate(_CORNER)
                    fx, fy, fw, fh = c["fold"]
                    where = (w, "cad" if cad else "mesh", "sidebar hidden" if hidden else "sidebar shown",
                             "folded" if folded else "open")
                    if abs(fy + fh / 2 - 22) > 1.5 or abs(c["markMid"] - 22) > 1.5:
                        problems.append((where, "fold off the row's line", c))
                    # the crumbs after the fold with a normal gap, wherever the crumbs start (the CAD stage with the
                    # chat open starts them at the chat's edge)
                    if c["crumb"] is None or (c["crumb"] < fx + fw + 8 and c["crumb"] < 400):
                        problems.append((where, "crumbs on the fold", c))
                    if c["crumbMid"] is not None and abs(c["crumbMid"] - 22) > 2:
                        problems.append((where, "crumbs off the row's line", c))
                    if hidden:
                        sx, sy, sw, sh = c["side"]
                        if [round(sw), round(sh)] != [round(fw), round(fh)] or abs((sy + sh / 2) - (fy + fh / 2)) > 1:
                            problems.append((where, "the two buttons differ", c))
                        if not 4 <= fx - (sx + sw) <= 8:
                            problems.append((where, "uneven gap", c))
                        if c["sideGlyph"] != c["foldGlyph"] or c["sideBorder"] != "0px":
                            problems.append((where, "different marks", c))
        assert not problems, problems[:4]
    finally:
        _unsized(page)


def test_the_part_panel_folds_like_the_result_panel(page, base_url):
    """Areen, 18 Dec: the CAD stage's panel (Size, Unit, Check, Your model) had no way to fold it."""
    _sized(page, 1440, 900)
    try:
        _demo(page, base_url)
        _cad(page)
        page.settle(0.4)
        state = """(() => { const b = document.querySelector('#workbench > .rf-pfold'), r = b.getBoundingClientRect();
          const v = document.querySelector('#workbench > .viewer.gc-stage:not([hidden])'), bar = v.querySelector(':scope > .v-bar');
          const canvas = v.querySelector(':scope > .v-canvas').getBoundingClientRect(), p = bar.getBoundingClientRect();
          const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
          return { shown: r.width > 0, onTop: hit === b, label: b.getAttribute('aria-label'), panel: p.width > 0,
                   inCorner: p.width > 0 ? (r.right <= p.right && r.right >= p.right - 40 && r.top >= p.top && r.top <= p.top + 30) : null,
                   canvas: Math.round(canvas.width) }; })()"""
        before = page.evaluate(state)
        assert before["shown"] and before["onTop"] and before["panel"] and before["inCorner"], before
        assert before["label"] == "Hide panel", before
        page.evaluate("document.querySelector('#workbench > .rf-pfold').click(); true")
        page.settle(0.4)
        folded = page.evaluate(state)
        assert folded["shown"] and folded["onTop"] and not folded["panel"] and folded["label"] == "Show panel", folded
        assert folded["canvas"] > before["canvas"] + 200, (before, folded)
        page.evaluate("document.querySelector('#workbench > .rf-pfold').click(); true")
        page.settle(0.4)
        assert page.evaluate(state)["panel"] is True
        assert_clean(page, "the part panel folded and back")
    finally:
        page.evaluate("localStorage.removeItem('hexera.panel'); document.getElementById('app').classList.remove('rf-nopanel'); true")
        _unsized(page)


def test_no_appearance_menu_and_hexera_theme_only(page, base_url):
    """Areen, 18 Dec: the Appearance / Colours menu (the gear) leaves the workspace; a Light or Neutral chosen before
    goes back to Hexera's own dark Charcoal."""
    _demo(page, base_url)
    page.evaluate("localStorage.setItem('hexera.theme', 'light'); localStorage.setItem('hexera.viewport', 'neutral'); true")
    _demo(page, base_url, fresh=False)
    got = page.evaluate("""(() => { const g = document.getElementById('settings-btn');
      return { gear: !!g && g.getBoundingClientRect().width > 0, theme: document.documentElement.dataset.theme,
               viewport: document.documentElement.dataset.viewport, kept: [localStorage.getItem('hexera.theme'),
               localStorage.getItem('hexera.viewport')] }; })()""")
    assert got == {"gear": False, "theme": "dark", "viewport": "charcoal", "kept": ["dark", "charcoal"]}, got


@pytest.mark.parametrize("folded", [False, True])
def test_a_run_starting_keeps_the_layout_until_its_own_view_arrives(page, base_url, folded):
    """Areen, 18 Dec: after "okay, proceed" the 3D view and everything on the right went and the chat sat alone in the
    middle. The run starting (main.js attachJob -> intake_view.runStarted) keeps the chat, the part in 3D and the panels
    as they were; the run's own view, when it opens, takes the workbench and only then does the intake end."""
    _sized(page, 1440, 900)
    try:
        _demo(page, base_url)
        _cad(page)
        _fold_chat(page, folded)
        layout = """(() => { const app = document.getElementById('app'), v = document.querySelector('#workbench > .viewer:not([hidden])');
          return { wb: app.classList.contains('wb'), intake: app.classList.contains('intake'),
                   folded: app.classList.contains('wb-collapsed'), stage: !!v && v.classList.contains('gc-stage'),
                   shown: !!v && v.getBoundingClientRect().width > 300,
                   top: !!document.querySelector('#workbench.ws-on > .ws-top .ws-win') }; })()"""
        before = page.evaluate(layout)
        page.evaluate("(async () => (await import('/static/js/viewer/intake_view.js')).runStarted())()")
        page.settle(1.0)
        assert page.evaluate(layout) == before == {"wb": True, "intake": True, "folded": folded, "stage": True,
                                                   "shown": True, "top": True}, before
        # the run's own view arrives (the same takeover the mesh viewer makes): the intake ends, that view is shown
        page.evaluate("""(async () => { const { takeOver } = await import('/static/js/viewer/intake_view.js');
          const box = document.createElement('div'); box.className = 'viewer'; box.id = 'viewer-run-arrived';
          box.innerHTML = '<div class="v-canvas"></div>'; takeOver(box, null); return true; })()""")
        page.wait_for("!document.getElementById('app').classList.contains('intake')", what="the intake to end")
        after = page.evaluate("""(() => ({ wb: document.getElementById('app').classList.contains('wb'),
          stage: !!document.querySelector('#workbench > .viewer.gc-stage'),
          run: !document.getElementById('viewer-run-arrived').hidden }))()""")
        assert after == {"wb": True, "stage": False, "run": True}, after
    finally:
        _unsized(page)


@pytest.mark.parametrize("hist_job", [None, "rb-later"])
def test_a_finished_run_of_the_parts_conversation_keeps_the_chat_open(page, base_url, hist_job):
    """Areen, dev, 18 Dec: a finished run of the part's own conversation, opened by link, locked the box on "Upload a
    new part to start again" (its history's job_id came back null), and with no conversation on the page the frame had
    no part: no crumbs, no window icons, the old result layout. In the workspace the run's conversation is the page's
    whenever it has one - a null job_id, or a later run of the same part - so the frame has its part and the box takes
    the next word."""
    from test_run_in_chat import _history, _job, _stub
    job, session = "rb-null", "rb-null-sess"
    said = [{"role": "assistant", "content": "Geometry received. What are you meshing this for?"},
            {"role": "user", "content": "static stress", "job_id": job}]
    hist = {**_history(session, said), "job_id": hist_job}
    cfg = {"jobs": {job: _job(job, session, status="succeeded")}, "history": {session: hist}, "replies": []}
    sid = page._send("Page.addScriptToEvaluateOnNewDocument", {"source": _stub(cfg)})["identifier"]
    try:
        page.open(f"{base_url}/ui?job={job}", ready="!!document.querySelector('#cc .proc')")
        page.wait_for("!document.getElementById('chat-input').disabled", timeout=30, what="the chat box to open")
        got = page.evaluate("""(async () => { const st = await import('/static/js/core/state.js');
          const i = document.getElementById('chat-input');
          return { session: st.get.sessionId(), disabled: i.disabled, placeholder: i.placeholder }; })()""")
        assert got == {"session": session, "disabled": False, "placeholder": "Message Opus"}, got
    finally:
        page._send("Page.removeScriptToEvaluateOnNewDocument", {"identifier": sid})


def _mouse(page, kind, x, y, buttons=1):
    page._send("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": "left", "buttons": buttons,
                                            "clickCount": 1})


_CHAT_W = """(() => { const e = document.querySelector('.ws-chat-edge'), s = document.getElementById('stage').getBoundingClientRect();
  const v = document.querySelector('#workbench > .viewer:not([hidden]) > .v-canvas'), er = e.getBoundingClientRect();
  return { chat: Math.round(s.width), right: Math.round(s.right), edge: !e.hidden && er.width > 0 ? Math.round(er.left + er.width / 2) : null,
           cursor: getComputedStyle(e).cursor, view: v ? Math.round(v.getBoundingClientRect().left) : null,
           kept: localStorage.getItem('hexera.chat.width'), win: window.innerWidth }; })()"""


@pytest.mark.parametrize("w,h", WIDTHS)
def test_the_chats_width_is_dragged_on_its_edge_and_kept(page, base_url, w, h):
    """Areen, 18 Dec: the chat's width set by hand, as in Claude's desktop app - a line on its right edge (col-resize),
    320 px to 55% of the window, a double-click back to the default, kept on reload; the 3D view follows."""
    _sized(page, w, h)
    try:
        _demo(page, base_url)
        page.settle(0.5)
        start = page.evaluate(_CHAT_W)
        assert start["edge"] is not None and abs(start["edge"] - start["right"]) <= 2 and start["cursor"] == "col-resize", start
        y = h // 2

        def drag_to(x):
            e = page.evaluate(_CHAT_W)["edge"]
            _mouse(page, "mouseMoved", e, y, 0)
            _mouse(page, "mousePressed", e, y)
            for i in range(1, 6):
                _mouse(page, "mouseMoved", e + (x - e) * i / 5, y)
            _mouse(page, "mouseReleased", x, y, 0)
            page.settle(0.3)
            return page.evaluate(_CHAT_W)

        small = drag_to(10)
        assert small["chat"] == 320 and small["kept"] == "320", small
        big = drag_to(w - 10)
        assert big["chat"] == round(w * 0.55) and big["kept"] == str(round(w * 0.55)), big
        # the 3D view starts where the chat ends (the mesh view runs under a glass chat: its canvas's own left is 0,
        # so the toolbar's gap is what follows) - read the view's own gap
        gap = page.evaluate("getComputedStyle(document.querySelector('#workbench > .viewer:not([hidden])')).getPropertyValue('--rf-l').trim()")
        assert gap == f"{big['chat']}px", (gap, big)
        mid = drag_to(start["edge"] + 60)
        assert abs(mid["chat"] - (start["chat"] + 60)) <= 2, (start, mid)
        # kept on reload
        _demo(page, base_url, fresh=False)
        page.settle(0.5)
        again = page.evaluate(_CHAT_W)
        assert abs(again["chat"] - mid["chat"]) <= 1, (mid, again)
        # the CAD stage wears the same width
        _cad(page)
        page.settle(0.5)
        cad = page.evaluate(_CHAT_W)
        assert abs(cad["chat"] - mid["chat"]) <= 1 and abs(cad["edge"] - cad["right"]) <= 2, (mid, cad)
        assert not page.evaluate("(() => { const d = document.querySelector('.iv-split'); return !!d && d.getBoundingClientRect().width > 0; })()")
        # a double-click: the default again, and nothing kept
        e = cad["edge"]
        page._send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": e, "y": y, "button": "left", "buttons": 1, "clickCount": 1})
        page._send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": e, "y": y, "button": "left", "buttons": 0, "clickCount": 1})
        page._send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": e, "y": y, "button": "left", "buttons": 1, "clickCount": 2})
        page._send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": e, "y": y, "button": "left", "buttons": 0, "clickCount": 2})
        page.settle(0.4)
        back = page.evaluate(_CHAT_W)
        assert back["kept"] is None and abs(back["chat"] - round(w / 3)) <= 2, back     # the CAD stage's default, a third
        # folded: no line
        _fold_chat(page, True)
        page.settle(0.3)
        assert page.evaluate(_CHAT_W)["edge"] is None
        assert_clean(page, "the chat's width dragged")
    finally:
        page.evaluate("localStorage.removeItem('hexera.chat.width'); true")
        _unsized(page)


def test_a_reply_opus_was_writing_at_a_reload_still_arrives(page, base_url):
    """Session 4605dd21 (18 Dec): the page stopped waiting for Opus's reply at a reload and Areen's message looked
    unanswered. The history names the reply still being written (engineer_reply, pkg 05): the reloaded page waits for
    it again and shows it."""
    from test_run_in_chat import _history, _job, _stub
    job, session = "rb-reply", "rb-reply-sess"
    said = [{"role": "user", "content": "static stress", "job_id": job},
            {"role": "user", "content": "make the holes finer"}]
    hist = {**_history(session, said), "job_id": None, "last_job_id": job, "engineer_reply": "rk-1"}
    cfg = {"jobs": {job: _job(job, session, status="succeeded")}, "history": {session: hist}, "replies": []}
    reply = r"""(() => { const real = window.fetch.bind(window); let asked = 0;
      window.fetch = (u, o) => String(u).includes('/api/v1/chat/engineer/rb-reply-sess/rk-1')
        ? Promise.resolve(new Response(JSON.stringify(++asked < 2 ? {status: 'working'} : {status: 'done', reply: 'Finer holes it is: 0.6 mm on every hole wall.'}),
            {status: 200, headers: {'Content-Type': 'application/json'}}))
        : real(u, o); })();"""
    ids = [page._send("Page.addScriptToEvaluateOnNewDocument", {"source": _stub(cfg)})["identifier"],
           page._send("Page.addScriptToEvaluateOnNewDocument", {"source": reply})["identifier"]]
    try:
        page.open(f"{base_url}/ui?job={job}", ready="!!document.querySelector('#cc .proc')")
        page.wait_for("document.getElementById('cc').innerText.includes('Finer holes it is')", timeout=40,
                      what="the reply Opus was writing")
        assert page.evaluate("document.getElementById('chat-input').placeholder") == "Message Opus"
    finally:
        for i in ids:
            page._send("Page.removeScriptToEvaluateOnNewDocument", {"identifier": i})


def test_a_replaced_card_is_redrawn_in_place_grey_with_nothing_to_press(page, base_url):
    """The one-card rule (pkg 05, merged 80c4c128b): a card pushed again with the same kind and ref and state
    "replaced" redraws the earlier one where it is - one card, its title as sent, marked replaced, no button - never a
    grey copy at the end. The same for one drawn again from a reloaded message, and for the plan card."""
    pushed = json.loads((Path(REPO) / "tests" / "fixtures" / "workspace" / "push_card_replaced.json").read_text())
    first = {**pushed["card"], "state": None, "buttons": ["proceed"]}
    _demo(page, base_url)
    got = page.evaluate("""(async () => {
      const { Stage } = await import('/static/js/render/stage.js');
      const reg = await import('/static/js/workspace/registry.js');
      const FIRST = __FIRST__, PUSHED = __PUSHED__;
      const cc = document.getElementById('cc');
      const sel = '.im-card[data-card-kind="study"][data-card-ref="st_77a1"]';
      reg.emitPush({ status: 'card', card: FIRST });
      await new Promise((r) => setTimeout(r, 300));
      const before = cc.querySelector(sel), at = [...cc.children].indexOf(before);
      const live = before && [...before.querySelectorAll('button')].some((b) => b.getBoundingClientRect().width > 0);
      Stage.chat('assistant', 'Something said after the card.');
      reg.emitPush(PUSHED);
      // (greyed at once: inside the third of a second a new card's rise would run, it is already 02's .55)
      await new Promise((r) => setTimeout(r, 200));
      const grey = getComputedStyle(cc.querySelector(sel)).opacity;
      await new Promise((r) => setTimeout(r, 100));
      const all = cc.querySelectorAll(sel), now = all[0];
      const shown = (e) => e.getBoundingClientRect().width > 0;
      // the same again from a reloaded message: still one card
      Stage.chat('assistant', 'A reloaded message.', undefined, { msg: { role: 'assistant', content: 'x', cards: [PUSHED.card] } });
      await new Promise((r) => setTimeout(r, 200));
      return { liveButton: live, count: all.length, again: cc.querySelectorAll(sel).length, sameSpot: [...cc.children].indexOf(now) === at,
               rises: now ? getComputedStyle(cc.querySelector(sel)).animationName : null, grey,
               state: now && now.dataset.cardState, title: now && now.innerText.includes('Study · Bracket base size'),
               buttons: now ? [...now.querySelectorAll('button, [data-button]')].filter(shown).length : -1 };
    })()""".replace("__FIRST__", json.dumps(first)).replace("__PUSHED__", json.dumps(pushed)))
    assert got == {"liveButton": True, "count": 1, "again": 1, "sameSpot": True, "rises": "none", "grey": "0.55", "state": "replaced",
                   "title": True, "buttons": 0}, got
    plan = page.evaluate("""(async () => {
      const { Stage } = await import('/static/js/render/stage.js');
      const b = { purpose: 'structural', proceed_ask: 'Shall I proceed?', mesh_plan: { element: 'tet' }, checks: [] };
      Stage._briefEl = null; Stage._briefSig = '';
      Stage.brief(b, null, null, () => {});
      const el = Stage._briefEl;
      Stage.brief({ ...b, mesh_plan: { ...b.mesh_plan, state: 'replaced' } }, null, null, () => {});
      const bar = document.querySelector('.plan-bar, #plan-bar, .pb');
      return { same: Stage._briefEl === el, state: el.dataset.cardState,
               cards: [...document.querySelectorAll('#cc .req-card')].length,
               proceed: [...document.querySelectorAll('#input-bar button, .plan-bar button')].filter((x) => /proceed/i.test(x.textContent)
                 && x.getBoundingClientRect().width > 0).length };
    })()""")
    assert plan["same"] and plan["state"] == "replaced" and plan["proceed"] == 0, plan


# ---------------------------------------------------------------- the see-through chat (Areen, 18 Dec, 28.webp)

_SEE = """(() => { const st = document.getElementById('stage'), cs = getComputedStyle(st), s = st.getBoundingClientRect();
  const v = [...document.querySelectorAll('#workbench > .viewer')].find((x) => !x.hidden && getComputedStyle(x).display !== 'none');
  const host = v && v.querySelector(':scope > .v-canvas'), h = host && host.getBoundingClientRect();
  const vt = v && v.querySelector('.vt'), t = vt && vt.getBoundingClientRect();
  const pane = [...document.querySelectorAll('#workbench > .ws-pane')].find((p) => getComputedStyle(p).display !== 'none');
  const p = pane && pane.getBoundingClientRect();
  return { veil: (cs.backdropFilter || cs.webkitBackdropFilter || '').includes('blur(26px)'), solid: cs.backgroundImage === 'none',
           chatRight: Math.round(s.right), chatW: Math.round(s.width),
           canvasLeft: h ? Math.round(h.left) : null, canvasW: h ? Math.round(h.width) : null,
           toolbarMid: t && t.width ? Math.round(t.left + t.width / 2) : null, canvasRight: h ? Math.round(h.right) : null,
           paneLeft: p ? Math.round(p.left) : null, panePad: pane ? getComputedStyle(pane).paddingLeft : null }; })()"""

# the points a contrast is read at: the veil between turns (dense part of the column), and each text colour with the
# point its own background is read at (a card's own fill, else the veil)
_TEXTS = """(() => { const cc = document.getElementById('cc'), col = cc.closest('.chat-col') || cc;
  const cr = col.getBoundingClientRect(), pad = parseFloat(getComputedStyle(col).paddingLeft) || 16;
  const fade = parseFloat(getComputedStyle(col).paddingRight) || 20, H = innerHeight;
  const ims = [...cc.children].filter((e) => { const r = e.getBoundingClientRect(); return r.height > 0 && r.top >= 50 && r.bottom <= H - 4; });
  const veil = [];
  for (let i = 1; i < ims.length; i++) {
    const a = ims[i - 1].getBoundingClientRect(), b = ims[i].getBoundingClientRect();
    if (b.top - a.bottom < 6) continue;
    const y = Math.round((a.bottom + b.top) / 2);
    for (let k = 0; k < 5; k++) veil.push([Math.round(cr.left + pad + 4 + (cr.width - pad - fade - 8) * k / 4), y]);
  }
  const fill = (el) => { for (let e = el; e && e !== cc; e = e.parentElement) {
      const bg = getComputedStyle(e).backgroundColor, m = bg.match(/[\\d.]+/g);
      if (m && (m.length < 4 || +m[3] > 0.02)) { const r = e.getBoundingClientRect(); return [Math.round(r.left + 4), Math.round(r.top + 4)]; } }
    return null; };
  const seen = new Map();
  const walk = document.createTreeWalker(cc, NodeFilter.SHOW_TEXT);
  for (let n = walk.nextNode(); n; n = walk.nextNode()) {
    if (!n.textContent.trim()) continue;
    const el = n.parentElement, r = el.getBoundingClientRect(), c = getComputedStyle(el);
    if (!(r.width > 0 && r.height > 0) || r.top < 50 || r.bottom > H - 4 || c.visibility === 'hidden') continue;
    const at = fill(el), key = c.color + '|' + (at ? at.join(',') : 'veil');
    if (!seen.has(key)) seen.set(key, { color: c.color, at, text: n.textContent.trim().slice(0, 30) });
  }
  return { veil, texts: [...seen.values()] }; })()"""

_WHITE = """(() => { const w = document.createElement('div'); w.id = 't-white';
  w.style.cssText = 'position:fixed;inset:0;background:#fff;z-index:1;pointer-events:none'; document.body.appendChild(w); return true; })()"""


def _lum(rgb):
    def ch(v):
        v = v / 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * ch(rgb[0]) + 0.7152 * ch(rgb[1]) + 0.0722 * ch(rgb[2])


def _part_under_chat(page, notches=9):
    """The part brought under the chat as a user would: the wheel turned over the open room beside the chat until the
    part is larger than the room and runs on under the glass."""
    r = page.evaluate("""(() => { const v = [...document.querySelectorAll('#workbench > .viewer')].find((x) => !x.hidden
        && getComputedStyle(x).display !== 'none'); const c = v.querySelector(':scope > .v-canvas').getBoundingClientRect();
      const s = document.getElementById('stage').getBoundingClientRect();
      return { x: Math.round((Math.max(s.right, c.left) + c.right) / 2), y: Math.round(c.top + c.height / 2) }; })()""")
    for _ in range(notches):
        page._send("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": r["x"], "y": r["y"], "deltaX": 0, "deltaY": -120})
        page.settle(0.08)
    page.settle(0.6)


def _worst_contrast(page, plate=False):
    """The lowest contrast of any text in the conversation over what is behind it, read from the screen: the glass
    between the turns (the brightest point found), a card's text over its own fill. With plate, a white plate behind the
    chat instead of the scene."""
    import base64
    import io
    import re
    from PIL import Image
    if plate:
        page.evaluate(_WHITE)
        page.settle(0.4)
    try:
        got = page.evaluate(_TEXTS)
        shot = page._send("Page.captureScreenshot", {"format": "png"})
        img = Image.open(io.BytesIO(base64.b64decode(shot["data"]))).convert("RGB")
    finally:
        if plate:
            page.evaluate("document.getElementById('t-white').remove(); true")
    px = lambda p: img.getpixel((min(max(p[0], 0), img.width - 1), min(max(p[1], 0), img.height - 1)))
    assert got["veil"], "no gap between turns to read the veil at"
    veil = max((px(p) for p in got["veil"]), key=_lum)
    worst = (99.0, None)
    for t in got["texts"]:
        bg = px(t["at"]) if t["at"] else veil
        nums = [float(x) for x in re.findall(r"[\d.]+", t["color"])]
        a = nums[3] if len(nums) > 3 else 1.0
        fg = [nums[i] * a + bg[i] * (1 - a) for i in range(3)]
        l1, l2 = sorted((_lum(fg), _lum(bg)), reverse=True)
        c = (l1 + 0.05) / (l2 + 0.05)
        if c < worst[0]:
            worst = (c, {**t, "bg": bg})
    return worst, veil


@pytest.mark.parametrize("w,h", WIDTHS)
def test_the_chat_is_see_through_once_a_part_is_shown(page, base_url, w, h):
    """Areen, 18 Dec (28.webp): before a part is shown the chat is solid; from the moment one is drawn - the result, the
    CAD stage - the 3D canvas runs under the chat behind a dark veil, the part framed in the room beside it; the words
    keep 4.5:1 over a white part; a window runs its background under the same veil; the width and the fold follow."""
    _sized(page, w, h)
    try:
        _demo(page, base_url)
        page.settle(0.5)
        # before a part: solid (the viewer taken out of the work area for a moment)
        solid = page.evaluate("""(() => { const wb = document.getElementById('workbench');
          window.__tv = [...wb.querySelectorAll(':scope > .viewer')]; window.__tv.forEach((v) => v.remove());
          const cs = getComputedStyle(document.getElementById('stage'));
          const out = { image: cs.backgroundImage, color: cs.backgroundColor, page: getComputedStyle(document.getElementById('app')).backgroundColor };
          window.__tv.forEach((v) => wb.appendChild(v)); return out; })()""")
        assert solid["image"] == "none" and solid["color"] == solid["page"], solid
        page.settle(0.3)
        mesh = page.evaluate(_SEE)
        assert mesh["veil"] and mesh["canvasLeft"] == 0 and mesh["chatRight"] > 300, mesh
        _part_under_chat(page)
        worst, veil = _worst_contrast(page)
        assert worst[0] >= 4.5, (worst, veil)
        # a window: its own background under the veil, its contents from the chat's edge
        _show(page, "plot")
        page.settle(0.3)
        plot = page.evaluate(_SEE)
        assert plot["veil"] and plot["paneLeft"] == 0 and plot["panePad"] == f"{plot['chatW']}px", plot
        _show(page, "viewer")
        # the CAD stage: the canvas under the chat too, its tool bar and the part in the open gap
        _cad(page)
        page.settle(0.8)
        cad = page.evaluate(_SEE)
        assert cad["veil"] and cad["canvasLeft"] == 0, cad
        gap_mid = (cad["chatRight"] + cad["canvasRight"]) / 2
        assert abs(cad["toolbarMid"] - gap_mid) <= 3, (cad, gap_mid)
        centre = "window._vdbg['gstage:ws-cad'].cam().getWindowCenter()[0]"
        assert abs(page.evaluate(centre) + cad["chatRight"] / cad["canvasW"]) < 0.01, (page.evaluate(centre), cad)
        _part_under_chat(page)
        worst, veil = _worst_contrast(page)
        assert worst[0] >= 4.5, (worst, veil)
        # the chat wide and narrow: the veil and the gap follow
        for want in (320, round(w * 0.55)):
            # (through the chat's own edge, by its arrow keys: the frame keeps the width it was given)
            key = "ArrowLeft" if want == 320 else "ArrowRight"
            page.evaluate(f"(() => {{ const e = document.querySelector('.ws-chat-edge'); for (let i = 0; i < 120; i++)"
                          f" e.dispatchEvent(new KeyboardEvent('keydown', {{ key: '{key}', bubbles: true }})); return true; }})()")
            page.settle(0.5)
            now = page.evaluate(_SEE)
            assert now["veil"] and abs(now["chatW"] - want) <= 1, (want, now)
            assert abs(page.evaluate(centre) + now["chatRight"] / now["canvasW"]) < 0.01, (want, now)
            worst, veil = _worst_contrast(page)
            assert worst[0] >= 4.5, (want, worst, veil)
        # folded: no chat over the canvas, the part back in the middle
        _fold_chat(page, True)
        page.settle(0.5)
        folded = page.evaluate("""(() => { const d = window._vdbg && window._vdbg['gstage:ws-cad'];
          if (!d) return 'no stage'; try { return String(d.cam().getWindowCenter()); } catch (e) { return 'error ' + e; } })()""")
        assert folded in ("0,0", "-0,0"), (folded, page.evaluate(_SEE))
        _fold_chat(page, False)
        assert_clean(page, "the see-through chat")
    finally:
        page.evaluate("localStorage.removeItem('hexera.chat.width'); true")
        _unsized(page)


def test_a_run_opus_started_from_a_typed_yes_opens_once(page, base_url):
    """Pkg 05, 6ba088008: a typed yes to the plan makes Opus start the run; the reply's poll names it (job_id, done:
    true). It opens as after Proceed - on a reload (the reply resumed) and live - and never twice: a later poll naming
    the same run, or a second wait on the same reply, opens nothing."""
    from test_run_in_chat import _history, _job, _stub
    job, session = "rb-yes", "rb-yes-sess"
    said = [{"role": "user", "content": "static stress", "job_id": job}, {"role": "user", "content": "looks good"}]
    hist = {**_history(session, said), "job_id": None, "last_job_id": job, "engineer_reply": "rk-yes"}
    cfg = {"jobs": {job: _job(job, session, status="succeeded"), "rb-next": _job("rb-next", session),
                    "rb-third": _job("rb-third", session)},
           "history": {session: hist}, "replies": []}
    poll = r"""(() => { const real = window.fetch.bind(window); window.__asked = {};
      const J = (o) => Promise.resolve(new Response(JSON.stringify(o), {status: 200, headers: {'Content-Type': 'application/json'}}));
      window.fetch = (u, o) => { const m = String(u).match(/\/api\/v1\/chat\/engineer\/rb-yes-sess\/([\w-]+)$/);
        if (!m) return real(u, o);
        const k = m[1], n = window.__asked[k] = (window.__asked[k] || 0) + 1;
        if (k === 'rk-yes') return J(n < 2 ? {status: 'working'}
          : n === 2 ? {status: 'done', reply: 'Starting the mesh now.', done: true, job_id: 'rb-next', followup: 'waiting'}
          : {status: 'done', reply: 'Starting the mesh now.', done: true, job_id: 'rb-next', followup: null});
        if (k === 'rk-third') return J({status: 'done', reply: 'One more, as you asked.', followup: {job_id: 'rb-third'}});
        return J({status: 'gone'}); }; })();"""
    ids = [page._send("Page.addScriptToEvaluateOnNewDocument", {"source": _stub(cfg)})["identifier"],
           page._send("Page.addScriptToEvaluateOnNewDocument", {"source": poll})["identifier"]]
    run_now = "window.__st.jobId()"
    try:
        page.open(f"{base_url}/ui?job={job}", ready="!!document.querySelector('#cc .proc')")
        page.evaluate("(async () => { window.__st = (await import('/static/js/core/state.js')).get; return true; })()")
        page.wait_for("window.__st.jobId() === 'rb-next'", timeout=40,
                      what="the run Opus started, opened from the resumed reply")
        page.wait_for("(window.__asked['rk-yes'] || 0) >= 3", timeout=40, what="the poll asked again")
        page.settle(1.0)
        boxes = page.evaluate("document.querySelectorAll('#cc .proc').length")
        assert boxes == 2, boxes                                  # the finished run's box and the new run's: once
        assert page.evaluate("document.getElementById('cc').innerText.includes('Starting the mesh now.')")
        # live: a reply whose followup names a run (no change_of) opens it; the same reply waited on again opens nothing
        page.evaluate("""(async () => { const c = await import('/static/js/shell/composer.js');
          c.resumeEngineerReply('rb-yes-sess', 'rk-third'); return true; })()""")
        page.wait_for("window.__st.jobId() === 'rb-third'", timeout=40,
                      what="the run a followup named")
        page.settle(0.5)
        page.evaluate("""(async () => { const c = await import('/static/js/shell/composer.js');
          c.resumeEngineerReply('rb-yes-sess', 'rk-third'); return true; })()""")
        page.wait_for("(window.__asked['rk-third'] || 0) >= 2", timeout=40, what="the second wait")
        page.settle(1.0)
        assert page.evaluate("document.querySelectorAll('#cc .proc').length") == 3
        assert page.evaluate(run_now) == "rb-third"
    finally:
        for i in ids:
            page._send("Page.removeScriptToEvaluateOnNewDocument", {"identifier": i})


def test_the_bottom_stays_in_view_when_the_veil_comes_and_goes(page, base_url):
    """The see-through chat's wider right margin comes in when a part is drawn: the text reflows taller with no new
    message. A reader at the bottom stays at the bottom (the browser's own scroll anchoring must not move them)."""
    try:
        _long_chat(page, base_url)
        # (the page's own pinning, as after a new line: a scroll the test made would read as the reader's)
        page.evaluate("window.__S.scrollBottom(true); true")
        page.settle(0.4)
        assert page.evaluate(_WHERE)["gap"] <= 2
        for _ in range(3):
            page.evaluate("""(() => { const wb = document.getElementById('workbench');
              window.__tv = [...wb.querySelectorAll(':scope > .viewer')]; window.__tv.forEach((v) => v.remove()); return true; })()""")
            page.settle(0.3)
            off = page.evaluate(_WHERE)
            page.evaluate("(() => { const wb = document.getElementById('workbench'); window.__tv.forEach((v) => wb.appendChild(v)); return true; })()")
            page.settle(0.3)
            on = page.evaluate(_WHERE)
            assert off["gap"] <= 2 and on["gap"] <= 2 and not on["latest"], (off, on)
    finally:
        _unsized(page)


@pytest.mark.parametrize("kind", ["study", "version"])
def test_a_replaced_card_keeps_what_it_offered(page, base_url, kind):
    """The server's "replaced" push carries no rows (card_rule._push_replaced): the older card keeps the ones it was
    showing, greyed - never emptied, never "Opus is writing the plan" on a card nobody is writing (integration, 18 Dec)."""
    card = {"kind": kind, "ref": "r_1", "title": "Study · Bracket base size", "rows": [["Budget", "24 builds"]], "more": 0,
            "buttons": ["proceed"]}
    _demo(page, base_url)
    got = page.evaluate("""(async () => {
      const reg = await import('/static/js/workspace/registry.js'); const C = __C__;
      const cc = document.getElementById('cc'), wait = (ms) => new Promise((r) => setTimeout(r, ms));
      const one = () => cc.querySelector('.im-card[data-card-ref="r_1"]');
      reg.emitPush({ status: 'card', card: C }); await wait(300);
      const gone = { ...C, rows: [], buttons: [], state: 'replaced' };
      reg.emitPush({ status: 'card', card: gone }); await wait(300);
      const first = one().innerText;
      reg.emitPush({ status: 'card', card: gone }); await wait(300);   // (said twice, on a reconnect)
      return { first, again: one().innerText, state: one().dataset.cardState };
    })()""".replace("__C__", json.dumps(card)))
    assert got["state"] == "replaced", got
    for text in (got["first"], got["again"]):
        assert "24 builds" in text and "Replaced" in text and "writing" not in text, got


def test_the_mouse_hint_never_runs_under_the_cell_count(page, base_url):
    _demo(page, base_url)
    page.evaluate("""(() => { const e = document.querySelector('.ws-chat-edge'); for (let i = 0; i < 120; i++)
      e.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true })); return true; })()""")
    page.settle(1.0)
    got = page.evaluate("""(() => { const v = document.querySelector('#workbench > .viewer:not([hidden])');
      const h = v.querySelector('.v-hint').getBoundingClientRect(), c = v.querySelector('.v-count').getBoundingClientRect();
      localStorage.removeItem('hexera.chat.width');
      return [Math.round(h.right), Math.round(c.left), h.width > 0 && c.width > 0]; })()""")
    assert got[2] and got[0] <= got[1], got
