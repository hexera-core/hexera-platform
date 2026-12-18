# Responsibility: Verify the workspace UI seam (spec Part 5.2) in a real browser: the registry's names, a package
#                 dropped in ui/js/workspace/ registering a window, a card and a Colour by row that each show, the
#                 api/workspace.js functions answering from the contract's examples on ?mock=1, mock_push reaching
#                 onPush, history cards and answers, the "About" context going with a message, and the shape heatmap
#                 unchanged by a registered row.
# Boundaries: the page is the shipped one; only ?mock=1 (the shipped mock layer) or a stood-in surface stands in for
#             the server. The dummy package lives in a temporary folder removed after its test.
from __future__ import annotations

import json
import shutil

import pytest
from conftest import REPO, assert_clean

pytestmark = pytest.mark.ui

MOCK_DATA = REPO / "ui" / "js" / "api" / "mock_data"
FIXTURES = REPO / "tests" / "fixtures" / "workspace"
WORKSPACE_JS = REPO / "ui" / "js" / "workspace"
DUMMY = "_seam_dummy"

REGISTRY_NAMES = ["registerWindow", "openWindow", "registerCard", "registerSidePanel", "onPush", "onHistoryMessage",
                  "onChoice", "setContext", "getContext", "onContext", "chat", "registerColourBy", "onViewer", "css",
                  "currentPart"]
CHAT_NAMES = ["send", "turnRunning", "onTurnState", "stopTurn", "interceptSend", "controlsHost"]
API_NAMES = ["listBuilds", "getBuild", "buildSurface", "gridSurface", "buildOutputs", "fields", "series", "histogram", "spreads",
             "listStudies", "getStudy", "stopStudy", "listVersions", "getVersion", "versionDiff", "versionBundle",
             "deleteVersion", "sendMessage", "stopTurn", "history"]


def _fixture(name: str):
    return json.loads((MOCK_DATA / f"{name}.json").read_text())


def _mock(page, base_url):
    page.open(f"{base_url}/ui?mock=1", ready="document.getElementById('stage').children.length > 0")
    page.wait_for("(async () => { const m = await import('/static/js/api/mock_workspace.js'); await m.ready; "
                  "return !!m.installed(); })()", timeout=30, what="the mock layer")
    # the frame opens the demo part on its own: its conversation, build #14 in the viewer
    page.wait_for("document.documentElement.dataset.wsDemo === 'ready'", timeout=90, what="the demo part")


def _session(page):
    """The demo part's conversation is this page's (as a reload of it would make it)."""
    page.evaluate("""(async () => {
      const { resumeSession } = await import('/static/js/shell/composer.js');
      const { history } = await import('/static/js/api/workspace.js');
      resumeSession('mock-wing', await history('mock-wing'), {watch: false});
    })()""")
    page.wait_for("!document.getElementById('chat-input').disabled", what="the chat box to open")


# ---------------------------------------------------------------- the contract's examples


def test_mock_data_is_the_contracts_examples():
    names = sorted(p.stem for p in MOCK_DATA.glob("*.json"))
    assert names, "ui/js/api/mock_data is empty"
    if not FIXTURES.is_dir():
        pytest.skip("tests/fixtures/workspace has not landed in this branch yet (A1's seam)")
    want = sorted(p.stem for p in FIXTURES.glob("*.json"))
    assert names == want, f"mock_data files {names} differ from the fixtures {want}"
    for n in names:
        assert json.loads((MOCK_DATA / f"{n}.json").read_text()) == json.loads((FIXTURES / f"{n}.json").read_text()), \
            f"mock_data/{n}.json is not the fixture word for word"


# ---------------------------------------------------------------- the registry


def test_the_registry_has_every_name_of_the_seam(live):
    got = live.evaluate(f"""(async () => {{
      const r = await import('/static/js/workspace/registry.js');
      const api = await import('/static/js/api/workspace.js');
      const push = await import('/static/js/api/mock_push.js');
      await import('/static/js/workspace/plugins.js');
      return {{
        missing: {json.dumps(REGISTRY_NAMES)}.filter((n) => !(n in r)),
        chat: {json.dumps(CHAT_NAMES)}.filter((n) => typeof r.chat[n] !== 'function'),
        api: {json.dumps(API_NAMES)}.filter((n) => typeof api[n] !== 'function'),
        play: typeof push.play,
        controls: !!r.chat.controlsHost() && r.chat.controlsHost().id,
        part: r.currentPart(),
      }};
    }})()""")
    assert got["missing"] == [], f"registry.js lacks {got['missing']}"
    assert got["chat"] == [], f"registry.chat lacks {got['chat']}"
    assert got["api"] == [], f"api/workspace.js lacks {got['api']}"
    assert got["play"] == "function"
    assert got["controls"] == "chat-controls"
    assert got["part"] == {"sid": None, "build": None}
    assert_clean(live, "the page with the workspace seam")


# ---------------------------------------------------------------- a package dropped in


DUMMY_INDEX = """
import { registerWindow, registerCard, registerColourBy, registerSidePanel, onViewer, css } from "../registry.js";
const seen = (globalThis.__dummy = { mounts: 0, shows: [], buttons: [], applied: 0, cleared: 0, viewers: 0 });
registerWindow({ id: "dummy_win", label: "Dummy", icon: null, order: 40,
  mount(el) { seen.mounts += 1; el.innerHTML = '<p class="dummy-win">Dummy plot window</p>'; },
  show(args) { seen.shows.push(args); } });
registerCard("dummy", {
  render(el, card) { el.innerHTML = `<p class="dummy-card">${card.title}</p><button data-button="poke">Poke</button>`
    + '<button data-button="show_in_viewer">Show</button>'; },
  onButton(name, card) { seen.buttons.push([name, card.ref]); } });
registerSidePanel("dummy", { when: () => true, mount(el) { el.textContent = "dummy facts"; } });
registerColourBy({ key: "dummy_gap", label: "Dummy gap", family: "size",
  available: (surf) => !!(surf && surf.patches && surf.patches.length),
  apply(v) { seen.applied += 1; const rgb = new Uint8Array(v.faceCount * 3).fill(200); v.setFaceColours(rgb);
    v.keyHost.innerHTML = '<b class="dummy-key">Dummy gap key</b>'; },
  clear(v) { seen.cleared += 1; v.setFaceColours(null); } });
onViewer(() => { seen.viewers += 1; });
"""


@pytest.fixture
def dummy_package():
    folder = WORKSPACE_JS / DUMMY
    folder.mkdir(exist_ok=True)
    (folder / "index.js").write_text(DUMMY_INDEX)
    try:
        yield DUMMY
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _open_mock_viewer(page, build: int = 14):
    """Build #`build`'s viewer (the demo part already shows #14)."""
    page.evaluate(f"""(async () => {{
      if (document.getElementById('viewer-mockjob-{build}')) return;
      const {{ openViewer }} = await import('/static/js/viewer/viewer.js');
      const {{ Stage }} = await import('/static/js/render/stage.js');
      const api = await import('/static/js/api/workspace.js');
      await openViewer('mockjob-{build}', Stage.col(), {{ metrics: {{pass: true}}, sid: 'mock-wing', build: {build},
        loadSurface: () => api.buildSurface('mock-wing', {build}) }});
    }})()""", timeout=60)
    page.wait_for(f"window._vdbg && window._vdbg['mockjob-{build}:heat']", timeout=90, what="the mock viewer")


def test_a_package_dropped_in_registers_a_window_a_card_and_a_colour_by_row(page, base_url, dummy_package):
    _mock(page, base_url)
    loaded = page.evaluate(f"""(async () => {{
      const p = await import('/static/js/workspace/plugins.js');
      return await p.loadPackage('{dummy_package}');
    }})()""")
    assert loaded == dummy_package

    # the window: openWindow mounts it once, shows it with its arguments, every time
    _open_mock_viewer(page)
    page.evaluate("(async () => { const r = await import('/static/js/workspace/registry.js'); "
                  "r.openWindow('dummy_win', {builds: [3, 5]}); r.openWindow('dummy_win', {builds: [7]}); })()")
    win = page.evaluate("""(() => {
      const pane = document.querySelector('#workbench > .ws-pane[data-w="dummy_win"]');
      const v = document.querySelector('#workbench > .viewer');
      return { shown: !!pane && !pane.hidden && pane.getBoundingClientRect().height > 100,
               text: pane && pane.textContent, viewerHidden: !v || getComputedStyle(v).display === 'none',
               seen: window.__dummy };
    })()""")
    assert win["shown"] and "Dummy plot window" in win["text"]
    assert win["viewerHidden"], "the viewer still showed under the window"
    assert win["seen"]["mounts"] == 1 and win["seen"]["shows"] == [{"builds": [3, 5]}, {"builds": [7]}]

    # back to the viewer: a `view` push routes there and colours by the package's row
    page.evaluate("(async () => { const r = await import('/static/js/workspace/registry.js'); "
                  "r.emitPush({status: 'view', show: {window: 'viewer', builds: [14], colour_by: 'dummy_gap', "
                  "range: [0, 1], parts: null, camera: null, step: null}}); })()")
    page.wait_for("window.__dummy.applied === 1", what="the Colour by row to apply")
    row = page.evaluate("""(() => {
      const a = document.querySelector('#v-heatctl-mockjob-14 a[data-ext="dummy_gap"]');
      const key = document.querySelector('#viewer-mockjob-14 .ws-key');
      const menu = document.querySelector('#v-colour-mockjob-14 [data-ext="dummy_gap"]');
      return { line: a && a.textContent, pressed: a && a.getAttribute('aria-pressed'), menu: !!menu,
               key: key && key.textContent, keyShown: !!key && key.getBoundingClientRect().height > 0,
               viewers: window.__dummy.viewers };
    })()""")
    assert row == {"line": "Dummy gap", "pressed": "true", "menu": True, "key": "Dummy gap key", "keyShown": True,
                   "viewers": 1}
    # a built-in measure picked after it clears the row first
    page.evaluate("document.querySelector('#v-heatctl-mockjob-14 a[data-metric]').click()")
    after = page.evaluate("({cleared: window.__dummy.cleared, key: document.querySelector('#viewer-mockjob-14 .ws-key').textContent,"
                          " active: window._vdbg['mockjob-14:heat'].active()})")
    assert after["cleared"] == 1 and after["key"] == "" and after["active"]

    # the card: a pushed card of the package's kind is drawn by it, its buttons reach it, B1's own go to B1
    page.evaluate("(async () => { const r = await import('/static/js/workspace/registry.js'); "
                  "r.emitPush({status: 'card', card: {kind: 'dummy', ref: 9, title: 'Dummy card #9', rows: [], "
                  "more: 0, buttons: []}}); })()")
    page.wait_for("!!document.querySelector('.im-card .dummy-card')", what="the dummy card")
    page.evaluate("document.querySelector('.im-card [data-button=poke]').click()")
    assert page.evaluate("window.__dummy.buttons") == [["poke", 9]]
    assert_clean(page, "a page with a package dropped in")


# ---------------------------------------------------------------- the API on ?mock=1


def test_every_api_function_answers_from_the_contracts_examples(page, base_url):
    _mock(page, base_url)
    got = page.evaluate("""(async () => {
      const a = await import('/static/js/api/workspace.js');
      const sid = 'mock-wing';
      const builds = await a.listBuilds(sid), b14 = await a.getBuild(sid, 14);
      const versions = await a.listVersions(sid), study = (await a.listStudies(sid)).studies[0];
      const v = versions.versions.find((x) => x.number === '1.2'), v0 = versions.versions.find((x) => x.number === '1.1');
      const keys = (o) => o ? Object.keys(o).sort() : null;
      const surf = await a.buildSurface(sid, 14), grid = await a.gridSurface(sid, 14);
      return {
        builds: keys(builds), build0: keys(builds.builds.find((b) => b.number === 14)), build: keys(b14),
        b14facts: b14.facts, b14steps: b14.steps, b14summary: b14.summary,
        outputs: keys((await a.buildOutputs(sid, 14)).outputs[0]),
        fields: keys((await a.fields(sid)).fields[0]),
        fieldKeys: (await a.fields(sid)).fields.map((f) => f.key),
        series: keys(await a.series(sid, {kind: 'scatter', x: 'base_size_mm', y: 'worst_shape', colour_by: 'growth',
                                         lines_by: null, builds: [5, 6, 7, 8, 9, 10, 11, 12], checks: true})),
        histogram: keys(await a.histogram(sid, 14, 'scaled_jacobian')),
        spreads: keys(await a.spreads(sid, 14)),
        studies: keys(await a.listStudies(sid)), study: keys(await a.getStudy(sid, study.id)),
        round: keys(study.rounds[0]), worker: keys(study.rounds[0].workers[0]),
        stop: await a.stopStudy(sid, study.id),
        versions: keys(versions), version: keys(await a.getVersion(v.id)),
        diff: keys(await a.versionDiff(v.id, v0.id)), bundle: keys(await a.versionBundle(v.id)),
        surface: !!(surf && surf.patches && surf.patches.length), grid: !!(grid && grid.patches.length),
        gridSmaller: grid.patches[0].face_count < surf.patches[0].face_count,
        history: (await a.history(sid)).messages.filter((m) => m.cards).length,
        sent: await a.sendMessage(sid, 'hello', {build: 14}),
        sentContext: window.__wsMock.sent.at(-1).context,
        stopTurn: await a.stopTurn(sid),
        deleted: await a.deleteVersion(v0.id), afterDelete: (await a.listVersions(sid)).versions.length,
        missing: await a.getBuild(sid, 999),
      };
    })()""", timeout=60)
    k = lambda name: sorted(_fixture(name).keys())  # noqa: E731
    assert got["builds"] == ["builds"]
    assert got["build0"] == sorted(_fixture("builds")["builds"][0].keys())
    assert got["build"] == k("build")
    assert got["b14facts"] == _fixture("build")["facts"], "build #14 is the contract's own example"
    assert got["b14steps"] == _fixture("build")["steps"] and got["b14summary"] == _fixture("build")["summary"]
    assert got["outputs"] == k("output")
    assert got["fields"] == sorted(_fixture("field")[0].keys()) or set(got["fields"]) >= {"key", "label", "unit", "kind"}
    assert {f["key"] for f in _fixture("field")} <= set(got["fieldKeys"])
    assert got["series"] == ["limits", "points", "spread"] or got["series"] == ["limits", "points"]
    assert got["histogram"] == k("histogram") and got["spreads"] == k("spreads")
    assert got["studies"] == ["studies"] and got["study"] == k("study")
    assert got["round"] == k("round") and got["worker"] == k("worker")
    assert got["stop"] == {"ok": True}
    assert got["versions"] == ["versions"] and got["version"] == k("version")
    assert got["diff"] == k("version_diff") and got["bundle"] == ["bytes", "url"]
    assert got["surface"] and got["grid"] and got["gridSmaller"]
    assert got["history"] == 1
    assert got["sent"] and got["sentContext"] == {"build": 14}
    assert got["stopTurn"] == {"ok": True}
    assert got["deleted"] == {"ok": True} and got["afterDelete"] == 2
    assert got["missing"] is None, "a build the server does not have is null, not an error"
    assert_clean(page, "the mock API")


# ---------------------------------------------------------------- pushes, history, answers


def test_mock_push_play_reaches_on_push_and_cards_land_in_the_chat(page, base_url):
    _mock(page, base_url)
    events = [_fixture("push_view"), _fixture("push_card"), _fixture("push_study"), _fixture("push_worker")]
    got = page.evaluate(f"""(async () => {{
      const r = await import('/static/js/workspace/registry.js');
      const {{ play }} = await import('/static/js/api/mock_push.js');
      await import('/static/js/workspace/plugins.js');
      const heard = [];
      for (const s of ['view', 'card', 'study', 'worker']) r.onPush(s, (m) => heard.push(m.status));
      const n = await play({json.dumps(events)}, {{gapMs: 20}});
      // the card in the chat, drawn by whichever package registered its kind (02's build card, or the frame's
      // stand-in when none did): judged by its kind, ref and title, not by how it is drawn
      const card = [...document.querySelectorAll('.im-card[data-card-kind="build"]')].at(-1);
      return {{ n, heard, ref: card && card.dataset.cardRef, text: card && card.textContent.replace(/\\s+/g, ' ') }};
    }})()""")
    assert got["n"] == 4 and got["heard"] == ["view", "card", "study", "worker"]
    assert got["ref"] == "14", got
    assert got["text"].startswith("Build #14") and "Passed" in got["text"], got
    assert_clean(page, "the chat with a pushed card")


def test_history_cards_and_answers_are_drawn_where_the_message_is(page, base_url):
    _mock(page, base_url)
    msg = {"role": "assistant", "content": "Here is #14.", **_fixture("history_message")}
    got = page.evaluate(f"""(async () => {{
      const r = await import('/static/js/workspace/registry.js');
      const {{ Stage }} = await import('/static/js/render/stage.js');
      const {{ intakeOrder }} = await import('/static/js/core/conversation.js');
      const heard = [], choices = [];
      r.onHistoryMessage((m, el) => heard.push([m.steps || null, el.classList.contains('im')]));
      r.onChoice((c, el) => choices.push(c));
      for (const it of intakeOrder([{{role: 'user', content: 'go'}}, {json.dumps(msg)}]))
        Stage.chat(it.role, it.text, undefined, it.msg ? {{msg: it.msg}} : null);
      Stage.chat('assistant', 'And a later line.');
      const col = [...document.querySelectorAll('#cc > .im')].map((e) =>
        e.classList.contains('im-card') ? 'card:' + e.dataset.cardRef : (e.classList.contains('user') ? 'user' : 'opus'));
      return {{ heard, choices, col }};
    }})()""")
    assert got["heard"][0] == [_fixture("history_message")["steps"], True]
    assert got["heard"][1] == [None, True]
    assert got["choices"] == [_fixture("history_message")["answered"]]
    assert got["col"][-4:] == ["user", "opus", "card:14", "opus"], f"strict time order broke: {got['col']}"
    # a live pick says its question and answer too
    picked = page.evaluate("""(async () => {
      const r = await import('/static/js/workspace/registry.js');
      const { Stage } = await import('/static/js/render/stage.js');
      const out = [];
      r.onChoice((c) => out.push(c));
      Stage.chat('assistant', 'Aim for fewest cells or best shape?');
      Stage.choices([{label: 'Fewest cells'}, {label: 'Best shape'}], () => {});
      document.querySelectorAll('.qc-btn')[1].click();
      return out;
    })()""")
    assert picked == [{"question": "Aim for fewest cells or best shape?", "choices": ["Fewest cells", "Best shape"],
                       "answer": "Best shape"}]
    assert_clean(page, "the chat with history cards")


# ---------------------------------------------------------------- the chat: context, sends, intercepts, turn state


def test_the_about_chip_goes_with_the_message_as_context(page, base_url):
    _mock(page, base_url)
    _session(page)
    page.evaluate("(async () => { (await import('/static/js/workspace/registry.js')).setContext({build: 14, step: null}); })()")
    chip = page.evaluate("""(() => { const h = document.querySelector('.box-about');
      return { shown: !!h && !h.hidden && h.getBoundingClientRect().height > 0, text: h && h.textContent,
               aboveBox: !!h && h.nextElementSibling && h.nextElementSibling.id === 'input-inner' }; })()""")
    assert chip == {"shown": True, "text": "About #14✕", "aboveBox": True}
    states = page.evaluate("""(async () => {
      const r = await import('/static/js/workspace/registry.js');
      window.__turns = []; r.chat.onTurnState((s) => window.__turns.push(s));
      r.chat.interceptSend((t) => t === 'take this');
      const inp = document.getElementById('chat-input');
      inp.value = 'take this'; inp.dispatchEvent(new Event('input'));
      document.getElementById('send-btn').click();
      await new Promise((res) => setTimeout(res, 200));
      const kept = window.__wsMock.sent.length;
      inp.value = 'Mesh it finer at the flap.'; inp.dispatchEvent(new Event('input'));
      document.getElementById('send-btn').click();
      return kept;
    })()""")
    assert states == 0, "an intercepted message was sent"
    page.wait_for("window.__wsMock.sent.length === 1 && window.__turns.at(-1) === 'idle'", what="the message to go")
    sent = page.evaluate("window.__wsMock.sent[0]")
    assert sent["content"] == "Mesh it finer at the flap." and sent["context"] == {"build": 14}
    assert page.evaluate("window.__turns") == ["running", "idle"]
    # a card's Proceed carries its own ref, not the chip's
    page.evaluate("(async () => { const r = await import('/static/js/workspace/registry.js'); "
                  "await import('/static/js/workspace/plugins.js'); "
                  "r.cardButton('proceed', {kind: 'study', ref: 'st_41...'}); })()")
    page.wait_for("window.__wsMock.sent.length === 2", what="Proceed to go")
    assert page.evaluate("window.__wsMock.sent[1]") == {"session_id": "mock-wing", "content": "Proceed",
                                                        "context": {"study": "st_41..."}}
    # × clears the chip, and the next message carries no context
    page.evaluate("document.querySelector('.box-about .box-chip-x').click()")
    assert page.evaluate("document.querySelector('.box-about').hidden") is True
    page.evaluate("(async () => { const inp = document.getElementById('chat-input'); await new Promise((r) => "
                  "setTimeout(r, 300)); inp.value = 'Thanks'; inp.dispatchEvent(new Event('input')); "
                  "document.getElementById('send-btn').click(); })()")
    page.wait_for("window.__wsMock.sent.length === 3", what="the last message")
    assert "context" not in page.evaluate("window.__wsMock.sent[2]")
    assert_clean(page, "the chat with the About chip")


# ---------------------------------------------------------------- the shape heatmap stays as it was


def test_a_registered_row_leaves_the_shape_heatmap_pixel_identical(page, base_url, dummy_package):
    """The same mesh coloured by the built-in measure, with and without a package's row registered: the picture of the
    canvas, the colour key and the measure's card are byte-for-byte the same."""
    shots = []
    for with_row in (False, True):
        _mock(page, base_url)
        if with_row:
            page.evaluate(f"(async () => (await import('/static/js/workspace/plugins.js')).loadPackage('{dummy_package}'))()")
        _open_mock_viewer(page)
        shots.append(page.evaluate("""(async () => {
          const h = window._vdbg['mockjob-14:heat'];
          const v = document.getElementById('viewer-mockjob-14');
          h.set(h.metrics[0]);
          await new Promise((r) => setTimeout(r, 400));
          const s = await window._vdbg['mockjob-14:tools'].snapshot({bg: 'scene', scale: 1, png: true});
          const key = v.querySelector('.v-legend.v-key:not(.ws-key)'), card = v.querySelector('.v-bar');
          return { png: s.png, key: key && key.outerHTML,
                   card: card && [...card.querySelectorAll('.v-hist, .v-areas, .qcard, .v-shape')].map((e) => e.outerHTML).join('') };
        })()""", timeout=60))
    a, b = shots
    assert a["png"] and a["png"] == b["png"], "the heatmap picture changed with a registered row"
    assert a["key"] and a["key"] == b["key"], "the colour key changed"
    assert a["card"] == b["card"], "the measure's card changed"


# ---------------------------------------------------------------- regions: only some patches drawn


def test_show_patches_surface_and_section_answer_like_the_viewers_own_controls(page, base_url):
    _mock(page, base_url)
    _open_mock_viewer(page)
    page.wait_for("(async () => (await import('/static/js/workspace/registry.js')).openViewers()"
                  ".some((a) => a.job === 'mockjob-14'))()", what="the viewerApi")
    got = page.evaluate("""(async () => {
      const r = await import('/static/js/workspace/registry.js');
      const v = r.openViewers().find((a) => a.job === 'mockjob-14');
      const all = v.patches.slice(), first = all[0];
      const out = { all, before: v.visiblePatches() };
      v.showPatches([first]);
      out.one = v.visiblePatches();
      v.showPatches([first]);
      out.again = v.visiblePatches();
      v.showPatches(null);
      out.back = v.visiblePatches();
      // the Parts panel's eyes follow
      v.showPatches([first]);
      out.eyesOff = document.querySelectorAll('#viewer-mockjob-14 .vo-row.off').length;
      v.showPatches(null);
      out.eyesOffAfter = document.querySelectorAll('#viewer-mockjob-14 .vo-row.off').length;
      // the surface style and the Section switch, as if pressed
      out.surface0 = v.surface();
      v.setSurface('wire'); out.surface1 = v.surface();
      out.wirePressed = !!document.querySelector('#viewer-mockjob-14 .vo-seg[data-seg="surface"] button[data-v="wire"][aria-pressed="true"]');
      v.setSurface('edges');
      v.setSection(true); out.section1 = v.section();
      v.setSection(false); out.section0 = v.section();
      return out;
    })()""")
    assert len(got["all"]) >= 2, got
    assert got["before"] == got["all"]
    assert got["one"] == [got["all"][0]] and got["again"] == got["one"]
    assert got["back"] == got["all"]
    assert got["eyesOff"] == len(got["all"]) - 1 and got["eyesOffAfter"] == 0, got
    assert got["surface0"] == "edges" and got["surface1"] == "wire" and got["wirePressed"], got
    assert got["section1"] is True and got["section0"] is False, got
    assert_clean(page, "a region shown and cleared")


# ---------------------------------------------------------------- a reload draws the conversation as the packages do

# 02's package (workspace/chat) held back 2 s on the next page loads: a conversation drawn before the packages are in
# would come out as the frame's stand-in card with no step lines. Whatever fetch the page installs is wrapped as set.
_SLOW_CHAT = """(() => { let cur = window.fetch;
  const wrap = (f) => (u, o) => (/\\/workspace\\/chat\\/index\\.js/.test(String(u && u.url || u)))
    ? new Promise((r) => setTimeout(r, 2000)).then(() => f(u, o)) : f(u, o);
  cur = wrap(cur.bind(window));
  Object.defineProperty(window, 'fetch', { configurable: true, get: () => cur, set: (f) => { cur = wrap(f); } });
})();"""

_DRAWN = """(() => {
  const card = document.querySelector('.im-card[data-card-kind="build"][data-card-ref="14"]');
  return { card: !!card, theirs: !!(card && card.querySelector('.wsx-card')), standIn: !!(card && card.querySelector('.wsc-title')),
           steps: [...document.querySelectorAll('#cc .wsx-step')].map((s) => s.textContent.trim()) };
})()"""


def _held_chat(page):
    return page._send("Page.addScriptToEvaluateOnNewDocument", {"source": _SLOW_CHAT})["identifier"]


def test_a_reload_draws_the_stored_conversation_with_the_packages_cards_and_step_lines(page, base_url):
    page.open(f"{base_url}/ui?mock=1", ready="document.getElementById('stage').children.length > 0")
    page.evaluate("localStorage.clear(); true")
    held = _held_chat(page)
    try:
        page.open(f"{base_url}/ui?mock=1", ready="document.readyState === 'complete'")
        page.wait_for("document.documentElement.dataset.wsDemo === 'ready'", timeout=90, what="the demo part")
        got = page.evaluate(_DRAWN)
    finally:
        page._send("Page.removeScriptToEvaluateOnNewDocument", {"identifier": held})
    assert got["card"] and got["theirs"] and not got["standIn"], got
    assert got["steps"][:1] == ["Read the part"], got
    assert_clean(page, "a reload with the chat package late")


def test_a_deep_linked_conversation_waits_for_the_packages_before_it_is_drawn(page, base_url):
    """/ui?session=<sid> (main.js openSession): the stored messages are drawn once the packages are in."""
    hist = {"session_id": "s-hist", "job_id": None, "geometry_filename": "wing_v3.step", "brief": None, "choices": [],
            "messages": [{"role": "user", "content": "find the best shape under 20 M cells"},
                         {"role": "assistant", "content": "The study is running. #14 is the best so far.",
                          **_fixture("history_message")}]}
    stub = """(() => { const H = __HIST__; let cur = window.fetch;
      const wrap = (f) => (u, o) => /\\/api\\/v1\\/chat\\/history\\/s-hist$/.test(String(u && u.url || u))
        ? Promise.resolve(new Response(JSON.stringify(H), {status: 200, headers: {'Content-Type': 'application/json'}}))
        : f(u, o);
      cur = wrap(cur.bind(window));
      Object.defineProperty(window, 'fetch', { configurable: true, get: () => cur, set: (f) => { cur = wrap(f); } });
    })();""".replace("__HIST__", json.dumps(hist))
    page.open(f"{base_url}/ui", ready="document.readyState === 'complete'")
    held = _held_chat(page)
    stubbed = page._send("Page.addScriptToEvaluateOnNewDocument", {"source": stub})["identifier"]
    try:
        page.open(f"{base_url}/ui?session=s-hist", ready="document.readyState === 'complete'")
        page.wait_for("!!document.querySelector('.im-card[data-card-kind=\"build\"][data-card-ref=\"14\"]')",
                      timeout=30, what="the stored card")
        page.settle(0.5)
        got = page.evaluate(_DRAWN)
    finally:
        page._send("Page.removeScriptToEvaluateOnNewDocument", {"identifier": held})
        page._send("Page.removeScriptToEvaluateOnNewDocument", {"identifier": stubbed})
    assert got["theirs"] and not got["standIn"], got
    assert got["steps"][:1] == ["Read the part"], got
