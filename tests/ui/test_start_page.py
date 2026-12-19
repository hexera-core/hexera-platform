# Responsibility: Verify the page of a new part (Areen, 18 Dec: New run is the same workspace as an open part): the chat on
# the left at its saved width, the empty view on the right with a quiet place to drop or browse, and the part drawn in that
# same view with nothing moving; words typed first wait for the part and go with it; every way in (drop anywhere, Browse,
# the chat box's +) and every refusal, in words.
#                 The first paint is already that workspace, however slow or broken a script is.
# Boundaries: the page's own wiring, driven as a user drives it; only the network is stood in for (and, for the first
#             paint, slowed or broken by a small server in front of the app).
from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import REPO, assert_clean
from test_naming_grace import _check, _skin

pytestmark = pytest.mark.ui

SID = "start-1"


def _size(page, w, h):
    page._send("Emulation.setDeviceMetricsOverride", {"width": w, "height": h, "deviceScaleFactor": 1, "mobile": False})


def _unsize(page):
    page._send("Emulation.clearDeviceMetricsOverride")


def _new(page, base_url, width=None, query=""):
    """A new part's page, as New run opens it (the chat at `width` px kept in this browser, or the default)."""
    page.open(f"{base_url}/ui", ready="document.getElementById('stage').children.length > 0")
    page.evaluate("localStorage.clear();" + (f"localStorage.setItem('hexera.chat.width', '{width}');" if width else "") + "true")
    page.open(f"{base_url}/ui{query}", ready="document.getElementById('stage').children.length > 0")
    page.wait_for("!!document.querySelector('#workbench > .start-view') && !!document.querySelector('.ws-top .ws-cr-part')"
                  " && !document.querySelector('.ws-chat-edge').hidden", what="the new part's page")
    page.settle(0.4)


def _server(sid=SID, measured=False) -> str:
    """The server for one part: the upload waits for __go() (or fails with __fail), the check waits for __measured."""
    return ("""(() => {
      const json = (x, status = 200) => new Response(JSON.stringify(x), {status, headers: {'Content-Type': 'application/json'}});
      const SKIN = __SKIN__, CHECK = {...__CHECK__, route: null};
      window.__sent = []; window.__uploads = []; window.__measured = __READY__; window.__fail = null;
      const real = window.fetch.bind(window);
      window.fetch = async (u, o) => {
        const s = String(u), path = s.split('?')[0];
        if (s.includes('/upload/step-file')) {
          const files = [...o.body.values()].map((f) => f.name);
          window.__uploads.push(files);
          await new Promise((r) => { window.__go = r; });
          if (window.__fail) return json({detail: window.__fail}, 422);
          return json({session_id: '__S__', step_filename: files[0], intake_greeting: 'Got your part. Say what you need.'});
        }
        if (path.endsWith('/geometry/__S__/check/skin')) return json(SKIN);
        if (path.endsWith('/geometry/__S__/check')) return json(window.__measured ? CHECK : {status: 'running'});
        if (path.includes('/chat/message')) { window.__sent.push(JSON.parse(o.body).content);
          return json({session_id: '__S__', reply: 'On it.'}); }
        if (path.includes('/chat/history/__S__')) return json({session_id: '__S__', job_id: null, geometry_filename: 'bracket.step',
          messages: [{role: 'assistant', content: 'Got your part. Say what you need.'}], choices: [], brief: null});
        if (path.endsWith('/builds')) return json({builds: []});
        if (path.endsWith('/studies')) return json({studies: []});
        if (path.endsWith('/fields')) return json({fields: []});
        if (s.includes('__S__')) return json({});
        return real(u, o);
      };
      return true; })()""".replace("__SKIN__", json.dumps(_skin())).replace("__CHECK__", json.dumps(_check()))
            .replace("__READY__", json.dumps(measured)).replace("__S__", sid))


def stand_in(page, sid=SID):
    page.evaluate(_server(sid))


def drop(page, names, on="document.body"):
    page.evaluate(f"""(() => {{ const dt = new DataTransfer();
      for (const n of {json.dumps(names)}) dt.items.add(new File(['solid'], n));
      ({on}).dispatchEvent(new DragEvent('drop', {{dataTransfer: dt, bubbles: true, cancelable: true}})); return true; }})()""")


def part_in(page, sid=SID):
    page.wait_for("!!window.__go", what="the upload to leave")
    page.evaluate("window.__go(); true")
    page.evaluate("window.__measured = true")
    page.wait_for(f"window._vdbg && window._vdbg['gstage:{sid}']", timeout=90, what="the part drawn")
    page.settle(0.8)


BOXES = """(() => { const b = (q) => { const e = document.querySelector(q); if (!e) return null; const r = e.getBoundingClientRect();
    return [r.left, r.top, r.right, r.bottom].map(Math.round); };
  const slot = document.querySelector('#live-card');
  return {stage: b('#stage'), box: b('#input-inner'), top: b('#workbench > .ws-top'), fold: b('#wb-toggle'), crumb: b('.ws-crumbs'),
          slot: slot && slot.getBoundingClientRect().height > 0 ? b('#live-card') : null}; })()"""


def _same_view(was: dict, now: dict) -> None:
    """The box, the top row and the fold never move. The conversation keeps its place, and gives way at its foot only
    to the one slot above the chat box ("Reading your part…" from the upload on): it ends above the slot."""
    assert {k: now[k] for k in ("box", "top", "fold")} == {k: was[k] for k in ("box", "top", "fold")}, (was, now)
    assert now["stage"][:3] == was["stage"][:3], (was, now)
    if now["slot"]:
        assert now["stage"][3] <= now["slot"][1] and now["slot"][3] <= now["box"][1], (was, now)
    else:
        assert now["stage"][3] == was["stage"][3], (was, now)


@pytest.mark.parametrize("w,h,width", [(1440, 900, None), (1440, 900, 320), (1440, 900, 780), (1920, 1080, None)])
def test_a_new_part_is_the_workspace_and_the_part_lands_in_the_same_view(page, base_url, w, h, width):
    _size(page, w, h)
    try:
        _new(page, base_url, width)
        got = page.evaluate("""(() => { const r = (q) => document.querySelector(q).getBoundingClientRect();
          const st = r('#stage'), v = r('#workbench > .start-view'), ask = r('.stv-ask'), box = r('#input-bar');
          return {stage: [Math.round(st.left), Math.round(st.width)], viewLeft: Math.round(v.left), viewRight: Math.round(v.right),
                  over: ['#stage', '#input-bar'].map((q) => getComputedStyle(document.querySelector(q)).backgroundColor),
                  boxInChat: box.right <= st.right + 1, boxAtFoot: innerHeight - box.bottom < 2,
                  middle: Math.abs((ask.left + ask.right) / 2 - (st.right + v.right) / 2) < 2 && Math.abs((ask.top + ask.bottom) / 2 - (v.top + v.bottom) / 2) < 2,
                  lead: document.querySelector('.stv-lead').textContent, part: document.querySelector('.ws-cr-part').textContent,
                  icons: document.querySelectorAll('.ws-win').length, menu: document.querySelectorAll('.ws-cr-menu').length,
                  open: !document.getElementById('chat-input').disabled, says: document.getElementById('chat-input').placeholder,
                  asks: document.querySelectorAll('#cc .ws-empty-asks li').length,
                  old: document.querySelectorAll('#empty, .drop-box, #upload-btn').length,
                  scroll: document.documentElement.scrollWidth <= innerWidth && document.documentElement.scrollHeight <= innerHeight}; })()""")
        want = width or max(320, round(w / 3))
        assert got["stage"][0] == 0 and abs(got["stage"][1] - want) <= 1, (want, got)
        assert got["viewLeft"] == 0 and got["viewRight"] == w and got["middle"], got   # (it runs under the chat, as the part does)
        assert all(c.startswith("rgb(") for c in got["over"]), got                     # and the chat over it is solid until then
        assert got["boxInChat"] and got["boxAtFoot"] and got["open"] and got["says"] == "Message Opus", got
        assert got["lead"] == "Drop your part here, or browse" and got["part"] == "New part" and got["asks"] == 3, got
        assert got["icons"] == 0 and got["menu"] == 0 and got["old"] == 0 and got["scroll"], got
        was = page.evaluate(BOXES)
        stand_in(page)
        drop(page, ["bracket_v2.step"])
        page.wait_for("document.querySelector('.stv-now').textContent === 'Uploading…'", what="the upload said in the view")
        going = page.evaluate(BOXES)
        _same_view(was, going)
        assert page.evaluate("document.querySelector('.ws-cr-part').textContent") == "Bracket v2"
        part_in(page)
        page.wait_for("document.querySelectorAll('.ws-win').length > 0", what="the part's own top row")
        now = page.evaluate(BOXES)
        _same_view(was, now)
        assert now["crumb"][:2] == was["crumb"][:2], (was, now)
        assert page.evaluate("!document.querySelector('.start-view') && !!document.querySelector('#workbench > .viewer canvas')")
        assert page.evaluate("[...document.querySelectorAll('#cc .im .txt')].map((e) => e.textContent.trim())[0]") == "Got your part. Say what you need."
        assert_clean(page, "a new part")
    finally:
        _unsize(page)


def test_words_typed_first_wait_for_the_part_and_go_with_it_once(page, base_url):
    _new(page, base_url)
    stand_in(page)
    for words in ("FEA mesh, 2 mm on the bolt holes.", "Second-order tets."):
        page.evaluate(f"""(() => {{ const i = document.getElementById('chat-input'); i.focus(); i.value = {json.dumps(words)};
          i.dispatchEvent(new Event('input', {{bubbles: true}})); document.getElementById('send-btn').click(); return true; }})()""")
        page.settle(0.2)
    said = """(() => ({bubbles: [...document.querySelectorAll('#cc .im.user .bub')].map((b) => b.innerText.trim()),
      note: (document.querySelector('.held-note') || {}).textContent || '', box: document.getElementById('chat-input').value,
      open: !document.getElementById('chat-input').disabled, asks: !!document.getElementById('ws-empty'), sent: window.__sent}))()"""
    got = page.evaluate(said)
    assert len(got["bubbles"]) == 1 and "2 mm on the bolt holes" in got["bubbles"][0] and "Second-order" in got["bubbles"][0], got
    assert got["note"] == "Goes to Opus once your part is in." and got["box"] == "" and got["open"], got
    assert got["sent"] == [] and not got["asks"], got
    # a file that is refused keeps them waiting
    drop(page, ["bracket.step"])
    page.wait_for("!!window.__go")
    page.evaluate("window.__fail = 'This file has no solid in it.'; window.__go(); window.__go = null; true")
    page.wait_for("document.querySelector('.stv-err').textContent.length > 0", what="the refusal")
    assert page.evaluate(said)["sent"] == [] and page.evaluate("!!document.querySelector('.held-note')")
    # the next one takes them along, once - and what is being typed meanwhile stays in the box
    page.evaluate("window.__fail = null; true")
    drop(page, ["bracket.step"])
    page.wait_for("!!window.__go")
    page.evaluate("document.getElementById('chat-input').value = 'and one more'; window.__go(); window.__measured = true; true")
    page.wait_for("window.__sent.length > 0", what="the words to go")
    page.wait_for("[...document.querySelectorAll('#cc .im.assistant .txt')].some((e) => e.textContent.includes('On it.'))", what="the reply")
    page.settle(0.5)
    got = page.evaluate(said)
    assert got["sent"] == ["FEA mesh, 2 mm on the bolt holes.\nSecond-order tets."], got
    assert len(got["bubbles"]) == 1 and got["note"] == "" and got["box"] == "and one more", got
    assert "Got your part" not in page.evaluate("document.getElementById('cc').innerText")
    page.wait_for(f"window._vdbg && window._vdbg['gstage:{SID}']", timeout=90, what="the part drawn")
    # the 422 above is the test's own refusal
    page.console_errors.clear(); page.failed_requests.clear()
    assert_clean(page, "words before the part")


@pytest.mark.parametrize("way", ["browse", "plus"])
def test_browse_and_the_plus_open_the_parts_file_picker(page, base_url, way):
    _new(page, base_url)
    stand_in(page)
    got = page.evaluate(f"""(async () => {{
      const input = document.getElementById('step-file-input'); let opened = 0, other = 0;
      input.click = () => {{ opened += 1; }};
      const at = document.querySelector('.attach-picker'); if (at) at.click = () => {{ other += 1; }};
      const b = document.querySelector({json.dumps('#start-browse' if way == 'browse' else '#input-inner .attach-clip')});
      const name = b.getAttribute('aria-label') || b.textContent; b.click();
      const dt = new DataTransfer(); dt.items.add(new File(['solid'], 'arm.step')); input.files = dt.files;
      input.dispatchEvent(new Event('change')); await new Promise((r) => setTimeout(r, 400));
      return {{opened, other, name, up: window.__uploads, accept: input.accept.includes('.step')}}; }})()""")
    assert got == {"opened": 1, "other": 0, "name": "browse" if way == "browse" else "Add your part", "up": [["arm.step"]], "accept": True}, got
    part_in(page)
    # with a part in, the + attaches pictures and files again
    assert page.evaluate("""(() => { const at = document.querySelector('.attach-picker'); let n = 0; at.click = () => { n += 1; };
      const c = document.querySelector('#input-inner .attach-clip'); c.click(); return [n, c.getAttribute('aria-label')]; })()""") \
        == [1, "Attach a picture or a file"]
    assert_clean(page, f"the part by {way}")


@pytest.mark.parametrize("on", ["document.querySelector('#workbench > .start-view')", "document.getElementById('cc')",
                                "document.getElementById('chat-input')"])
def test_a_file_dropped_anywhere_is_the_part_and_several_are_one_assembly(page, base_url, on):
    _new(page, base_url)
    stand_in(page)
    drop(page, ["hub.step", "arm.step"], on)
    page.wait_for("window.__uploads.length === 1", what="the upload")
    drop(page, ["other.step"], on)           # a second drop while the first is on its way
    page.settle(0.3)
    assert page.evaluate("window.__uploads") == [["hub.step", "arm.step"]]
    assert page.evaluate("document.getElementById('step-file-input').multiple") is True
    part_in(page)
    assert_clean(page, "a dropped part")


def test_a_file_we_cannot_open_is_said_in_the_view_and_the_next_one_works(page, base_url):
    _new(page, base_url)
    stand_in(page)
    drop(page, ["bracket.SLDPRT"])
    page.wait_for("document.querySelector('.stv-err').textContent.length > 0", what="the refusal in the view")
    page.settle(7.5)                          # it does not fade
    got = page.evaluate("""(async () => ({said: document.querySelector('.stv-err').textContent, up: window.__uploads.length,
      want: (await (await fetch('/api/v1/client-config')).json()).intake.native_cad['.sldprt'], role: document.querySelector('.stv-err').getAttribute('role'),
      notice: document.getElementById('notice').className, browse: document.getElementById('start-browse').getBoundingClientRect().width > 0}))()""")
    assert got["said"] == got["want"] and got["up"] == 0 and got["browse"] and not got["notice"] and got["role"] == "alert", got
    # a picture has nothing to go with yet: said under the box, nothing sent
    page.evaluate("""(() => { const dt = new DataTransfer(); dt.items.add(new File(['x'], 'sketch.png', {type: 'image/png'}));
      document.getElementById('chat-input').dispatchEvent(new DragEvent('drop', {dataTransfer: dt, bubbles: true, cancelable: true})); return true; })()""")
    assert "Add your part first" in page.evaluate("[...document.querySelectorAll('.box-msg')].map((e) => e.textContent).join(' ')")
    drop(page, ["bracket.step"])
    page.wait_for("window.__uploads.length === 1 && document.querySelector('.stv-err').textContent === ''", what="the next file")
    part_in(page)
    assert_clean(page, "after a refusal")


def test_a_conversation_that_cannot_be_opened_still_takes_a_new_part(page, base_url):
    _new(page, base_url, query="?session=not-a-real-one")
    page.wait_for("document.querySelector('.start-view').dataset.state === 'new'", what="the invitation")
    got = page.evaluate("""({said: document.getElementById('cc').innerText, open: !document.getElementById('chat-input').disabled,
      lead: document.querySelector('.stv-lead').getBoundingClientRect().width > 0})""")
    assert "could not open that conversation" in got["said"] and got["open"] and got["lead"], got


def test_a_phone_width_has_the_view_then_the_chat_on_one_screen(page, base_url):
    _size(page, 390, 844)
    try:
        page.open(f"{base_url}/ui", ready="document.getElementById('stage').children.length > 0")
        page.settle(0.8)
        got = page.evaluate("""(() => { const r = (q) => document.querySelector(q).getBoundingClientRect();
          const b = (q) => { const x = r(q); return {width: x.width, bottom: x.bottom}; };
          return {lead: b('.stv-lead'), box: b('#input-inner'), wide: document.documentElement.scrollWidth}; })()""")
        assert got["wide"] <= 390 and got["lead"]["width"] > 0, got
        assert got["box"]["bottom"] <= 844 + 1, got
    finally:
        _unsize(page)


# ------------------------------------------------------------------ the first paint

@contextmanager
def front(base_url, slow=None, broken=()):
    """The app behind a server that holds back the files in `slow` ({path end: seconds}) and loses those in `broken`."""
    class Through(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def _pass(self):
            path = self.path.split("?")[0]
            for end, wait in (slow or {}).items():
                if path.endswith(end):
                    time.sleep(wait)
            if any(path.endswith(b) for b in broken):
                self.send_response(503)
                self.end_headers()
                return
            n = int(self.headers.get("Content-Length") or 0)
            keep = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "connection", "accept-encoding", "content-length")}
            req = urllib.request.Request(base_url + self.path, data=self.rfile.read(n) if n else None, headers=keep, method=self.command)
            try:
                r = urllib.request.urlopen(req, timeout=30)
            except urllib.error.HTTPError as e:
                r = e
            body = r.read()
            self.send_response(r.status if hasattr(r, "status") else r.code)
            for k, v in r.headers.items():
                if k.lower() not in ("transfer-encoding", "connection", "content-length", "cache-control", "etag", "last-modified"):
                    self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = do_PATCH = _pass

        def handle_one_request(self):
            try:
                super().handle_one_request()
            except (ConnectionError, TimeoutError):      # the page moved on
                self.close_connection = True

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Through)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        srv.server_close()


# every frame the browser paints, from the first one with a page in it: what is on it and where the chat box is
EVERY_FRAME = """(() => { const seen = window.__frames = []; const t0 = performance.now();
  const look = () => { const box = document.getElementById('input-inner'), bar = document.getElementById('input-bar'), app = document.getElementById('app');
    if (box && bar && app) { const r = (e) => { const x = e.getBoundingClientRect(); return [x.left, x.top, x.right, x.bottom].map(Math.round); };
      const shown = (e) => !!e && e.getBoundingClientRect().width > 0;
      const now = {box: r(box), words: r(document.getElementById('chat-input')), barShare: bar.getBoundingClientRect().width / innerWidth,
        old: !!document.querySelector('#empty, .drop-box, #upload-btn'), top: shown(document.querySelector('.ws-top .ws-crumbs')),
        view: shown(document.querySelector('#workbench > .start-view')) || shown(document.querySelector('#workbench > .viewer:not([hidden])')),
        said: ((e) => e && e.getBoundingClientRect().height > 0 ? [Math.round(e.getBoundingClientRect().left), Math.round(innerHeight - e.getBoundingClientRect().bottom)] : null)([...document.querySelectorAll('#cc .ws-empty-asks li, #cc .im .txt')].pop()),
        look: ((e) => e ? [getComputedStyle(e).fontSize, [...e.parentElement.querySelectorAll('.who')].some((w) => w.getBoundingClientRect().width > 0)] : null)(document.querySelector('#cc .im.assistant > .txt')),
        lead: ((e) => e && e.getBoundingClientRect().width > 0 ? [Math.round(e.getBoundingClientRect().left), Math.round(e.getBoundingClientRect().top)] : null)(document.querySelector('.stv-lead')),
        name: ((e) => e && getComputedStyle(e).visibility !== 'hidden' ? e.textContent : '')(document.querySelector('.ws-cr-part'))};
      const last = seen[seen.length - 1];
      if (last && JSON.stringify(last.now) === JSON.stringify(now)) { last.n += 1; last.to = performance.now() - t0; }
      else seen.push({now, n: 1, from: performance.now() - t0, to: performance.now() - t0}); }
    requestAnimationFrame(look); };
  requestAnimationFrame(look); })()"""


def frames(page, url, until, width=None, server=None):
    """Open `url` with the saved chat width and hand back every different frame painted, first to last."""
    root = url.split("/ui")[0]
    page.open(f"{root}/static/css/tokens.css")
    page.evaluate("localStorage.clear();" + (f"localStorage.setItem('hexera.chat.width', '{width}');" if width else "") + "true")
    for source in filter(None, (server, EVERY_FRAME)):
        page._send("Page.addScriptToEvaluateOnNewDocument", {"source": source})
    page.open(url, ready="document.readyState !== 'loading'")
    page.wait_for(until, timeout=40, what="the page to finish loading")
    page.settle(0.6)
    return page.evaluate("window.__frames")


def steady(seen, w):
    """No frame but the workspace: no old page, no full-width bar, and the chat box in one place throughout."""
    assert seen, "no frame was recorded"
    first = seen[0]["now"]
    for f in seen:
        now = f["now"]
        assert not now["old"], ("the old page", f)
        assert now["barShare"] < 0.6, ("a full-width bar", f)
        assert now["top"] and now["view"], ("no workspace frame", f)
    # what is said over the box stands still and keeps its look from the moment it is there (its words may type out)
    for what in ("said", "look", "lead"):
        had = [f["now"][what] for f in seen if f["now"][what]]
        assert had and all(all(a == b or (what == "said" and abs(a - b) <= 14) for a, b in zip(h, had[-1], strict=True)) for h in had) \
            or (what != "said" and not had), (f"the conversation's {what} changed", had)
    for f in seen:
        now = f["now"]
        for part in ("box", "words"):
            assert all(abs(a - b) <= 1 for a, b in zip(now[part], first[part], strict=True)), (f"the chat's {part} moved", first, f)


PACKAGES_IN = "window.__packed || (window.__hexeraWorkspacePackages && window.__hexeraWorkspacePackages.then(() => { window.__packed = true; }) && false)"


@pytest.mark.parametrize("width", [None, 620])
@pytest.mark.parametrize("held", ["/workspace/plugins.js", "/js/main.js"])
def test_the_first_paint_is_the_workspace_and_nothing_moves_after_it(page, base_url, held, width):
    _size(page, 1440, 900)
    try:
        with front(base_url, slow={held: 2.5}) as url:
            seen = frames(page, f"{url}/ui", PACKAGES_IN, width)
        steady(seen, 1440)
        assert seen[-1]["to"] - seen[0]["from"] > 2000, ("the wait was not on screen", seen)
        assert {f["now"]["name"] for f in seen} == {"New part"}, seen
        assert page.evaluate("Math.round(document.getElementById('stage').getBoundingClientRect().width)") == (width or 480)
    finally:
        _unsize(page)


@pytest.mark.parametrize("address", ["?session=not-a-real-one", "?job=00000000-0000-4000-8000-000000000000"])
def test_a_reload_paints_the_workspace_first_and_names_no_part_it_has_not_read(page, base_url, address):
    _size(page, 1440, 900)
    try:
        with front(base_url, slow={"/workspace/plugins.js": 2.0}) as url:
            seen = frames(page, f"{url}/ui{address}", PACKAGES_IN)
        steady(seen, 1440)
        assert seen[0]["now"]["name"] == "", seen[0]
    finally:
        _unsize(page)


@pytest.mark.parametrize("width", [None, 620])
def test_a_reload_with_the_part_in_draws_it_in_the_view_it_painted(page, base_url, width):
    _size(page, 1440, 900)
    try:
        with front(base_url, slow={"/workspace/plugins.js": 2.0}) as url:
            seen = frames(page, f"{url}/ui?session={SID}", f"window._vdbg && window._vdbg['gstage:{SID}']", width, _server(measured=True))
        steady(seen, 1440)
        names = [f["now"]["name"] for f in seen]
        assert names[0] == "" and names[-1] == "Bracket" and "New part" not in names, names
        assert page.evaluate("!document.querySelector('.start-view') && !!document.querySelector('#workbench > .viewer canvas')")
    finally:
        _unsize(page)


@pytest.mark.parametrize("width", [None, 620])
def test_a_run_opened_by_its_link_has_the_mesh_views_layout_from_the_first_paint(page, base_url, width):
    from test_run_in_chat import _history, _job, _stub
    job, session = "rs-done", "rs-done-sess"
    hist = _history(session, [{"role": "assistant", "content": "Geometry received. What are you meshing this for?"},
                              {"role": "user", "content": "static stress", "job_id": job}])
    cfg = {"jobs": {job: _job(job, session, status="succeeded")}, "history": {session: hist}, "replies": []}
    _size(page, 1440, 900)
    try:
        with front(base_url, slow={"/workspace/plugins.js": 2.0}) as url:
            seen = frames(page, f"{url}/ui?job={job}", "!!document.querySelector('#workbench > .viewer:not([hidden])')", width, _stub(cfg))
        steady(seen, 1440)
        assert "New part" not in [f["now"]["name"] for f in seen], seen
    finally:
        _unsize(page)


def test_the_start_state_of_the_page_is_the_workspace_before_any_script(page, base_url):
    # the markup by itself: every script lost
    with front(base_url, broken=("/js/main.js", "/shell/refit.js")) as url:
        page.open(f"{url}/ui", ready="document.readyState === 'complete'")
        page.settle(0.4)
        got = page.evaluate("""(() => { const s = (q) => document.querySelector(q).getBoundingClientRect();
          return {said: document.querySelector('.stv-fail').innerText, asks: s('.stv-ask').width, part: document.querySelector('.ws-cr-part').textContent,
                  chat: s('#stage').right <= s('#workbench').right / 2, old: !!document.querySelector('#empty, .drop-box')}; })()""")
    assert got == {"said": "This page did not load in full. Reload it to try again.", "asks": 0, "part": "New part", "chat": True, "old": False}, got


@pytest.mark.parametrize("lost", ["/workspace/plugins.js", "/workspace/plot/index.js"])
def test_a_package_that_does_not_load_is_said_and_the_page_still_works(page, base_url, lost):
    with front(base_url, broken=(lost,)) as url:
        page.open(f"{url}/ui", ready="document.getElementById('stage').children.length > 0")
        page.wait_for("document.getElementById('notice').className.includes('show')", what="the notice")
        got = page.evaluate("""({said: document.querySelector('#notice .nt-msg').textContent, act: document.querySelector('#nt-act').textContent,
          wb: document.getElementById('app').className, old: !!document.querySelector('#empty, .drop-box'), open: !document.getElementById('chat-input').disabled,
          lead: document.querySelector('.stv-lead').getBoundingClientRect().width > 0, top: document.querySelector('.ws-crumbs').getBoundingClientRect().width > 0})""")
        assert got["said"] == "Part of this page did not load. Reload it to try again." and got["act"] == "Reload", got
        assert "wb" in got["wb"].split() and "ws-app" in got["wb"].split() and not got["old"], got
        assert got["open"] and got["lead"] and got["top"], got
        stand_in(page)
        drop(page, ["bracket.step"])
        part_in(page)


def test_the_console_page_is_the_same_first_paint():
    # the console draws the same markup itself (apps/console): same script, same classes and ids in the frame
    page_html = (REPO / "ui" / "index.html").read_text(encoding="utf-8")
    here = REPO / "apps" / "console" / "src" / "app" / "_components"
    script = re.search(r"String\.raw`(.*?)`", (here / "first-paint.ts").read_text(encoding="utf-8"), re.S).group(1)
    assert f"<script>{script}</script>" in page_html
    tsx = (here / "workbench.tsx").read_text(encoding="utf-8")
    cut = page_html[page_html.index('<div id="workbench"'):page_html.index("<script>(function(){try{var a=")]
    for name in set(re.findall(r'class="([^"]+)"', cut)):
        assert f'className="{name}"' in tsx, name
    for ident in re.findall(r'id="([^"]+)"', cut):
        assert f'id="{ident}"' in tsx, ident
    for words in ("Drop your part here, or", "Opening your part…", "This page did not load in full. Reload it to try again.", "New part"):
        assert words in cut and words in tsx, words
    sheets = (here / "legacy-styles.tsx").read_text(encoding="utf-8")
    for sheet in ("workspace.css", "chat_look.css", "ws_chat.css"):
        assert f"/static/css/{sheet}" in page_html and f'"/static/css/{sheet}",\n' in sheets, sheet
