# Responsibility: Verify the workspace frame (spec F1, F3, F4, F13) in a real browser on ?mock=1: the top row (part
#                 name, window icons), stacking two windows and keeping the choice over a reload, the Builds list with
#                 its study folder, ticks kept per part, a build click showing that build with "About #N" above the chat
#                 box, the build header with its step times, the outputs list, and a study's new builds filling in
#                 from study/worker pushes.
# Boundaries: the page is the shipped one; ?mock=1 (the shipped mock layer) stands in for the server.
from __future__ import annotations

import json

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
        assert got["img"] == "none" and got["blur"] in ("none", ""), got
        assert got["bg"] == got["page"], got   # the page: #app's own near-black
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
        assert page.evaluate(_WHERE)["gap"] <= 2
        page.evaluate("window.__S.chat('assistant', 'One more.'); true")
        page.settle(0.2)
        assert page.evaluate(_WHERE)["gap"] <= 2, "a new message left the bottom"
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
