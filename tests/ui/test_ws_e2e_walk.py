# Responsibility: Walk the workspace path (package 10's README, steps 1-9) the same way every round, at four widths
#   with the chat open and folded, auditing each picture for the polish bar and, when asked, saving the pictures.
# Boundaries: drives the page only through what a user does and the workspace's own seam (registry, mock_push);
#   a window or module that has not merged yet is recorded as "not merged" and skipped, never failed.
"""The repeatable walk.

On mocks (default): ``PYTHONPATH=src python -m pytest tests/ui/test_ws_e2e_walk.py -q``.
Save the pictures:  ``WS_WALK_OUT=/home/areen/ws_polish/rounds/<date>_r1`` (the folder gets one PNG per
step x width x chat state, ``audit.json`` with every finding, and ``index.html``, a contact sheet).
On a real stack:    ``UI_BROWSER_BASE_URL=http://<stack>:8000 WS_WALK_MODE=real WS_WALK_PART=<session id>`` (plus
``WS_WALK_USER=<owner>`` on a stack with no sign-in, as package 07's real-data stack);
the walk then opens the part's real builds (#1 in the viewer, #1-#3 in Compare, the checks of #2, as package 07's
real-data seed makes them), studies and versions, and sends nothing on its own.
"""
from __future__ import annotations

import base64
import html
import json
import os
import time
from pathlib import Path

import pytest

WIDTHS = [(1280, 800), (1440, 900), (1920, 1080), (2560, 1440)]
MODE = os.environ.get("WS_WALK_MODE", "mock")
OUT = Path(os.environ["WS_WALK_OUT"]) if os.environ.get("WS_WALK_OUT") else None
PART = os.environ.get("WS_WALK_PART", "")
USER = os.environ.get("WS_WALK_USER", "")
ONLY = {w.strip() for w in os.environ.get("WS_WALK_WIDTHS", "").split(",") if w.strip()}

# ---- pushes the mock walk plays (the contract's own examples, README section 6) --------------------------------
BUILD_CARD = {"status": "card", "card": {
    "kind": "build", "ref": 14, "title": "Build #14 · Passed",
    "rows": [["Cells", "3.4 M"], ["Worst shape", "0.23 (limit 0.10)"]], "more": 6,
    "buttons": ["open_outputs", "show_in_viewer"]}}
STUDY = {"id": "st_77...", "kind": "study", "name": "Best shape under 20 M", "status": "waiting_proceed",
         "aim": {"field": "worst_shape", "better": "high", "tolerance": 0.01},
         "limits": [{"field": "cells", "op": "<=", "value": 20000000}],
         "vary": [{"field": "base_size_mm", "from": 2, "to": 8}, {"field": "growth", "from": 1.1, "to": 1.3}],
         "worker_mode": "fix", "plan": "A map of 8, then up to 16 more near the best.",
         "budget": {"builds": 24, "used": 0}, "estimate": {"seconds": 4200, "at_once": 8},
         "card_numbers": ["cells", "worst_shape", "y_plus_est_max"], "best": None, "rounds": [],
         "started_at": "2026-12-17T13:50:00Z", "ended_at": None}


# The "Start a study?" card is its own push (studies/mock_events.js does the same); rows in the checklist's forms.
STUDY_CARD = {"status": "card", "card": {
    "kind": "study", "ref": "st_77...", "title": "Start a study?", "more": 0, "buttons": ["proceed"],
    "rows": [["Name", "Best shape under 20 M"], ["Aim", "Worst shape, as high as possible"], ["Limits", "Cells ≤ 20 M"],
             ["Vary", "Base size 2–8 mm · Growth 1.1–1.3"], ["Budget", "24 builds · about 1 h 10 min · 8 at once"],
             ["Plan", "A map of 8, then up to 16 more near the best."]]}}
# Bring the newest card into view (the chat does not move while text sits in the box) and close an open menu.
SEE_CARD = ("await wait(400); document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));"
            "const c = [...document.querySelectorAll('#cc > *')].pop(); if (c) c.scrollIntoView({block: 'end'});")


def _study(status: str, used: int, rounds: list, best=None) -> dict:
    return {"status": "study", "study": dict(STUDY, status=status, budget={"builds": 24, "used": used},
                                             rounds=rounds, best=best)}


def _worker(build: int, state: str, step: int, numbers: dict | None = None) -> dict:
    return {"status": "worker", "study_id": "st_77...", "worker": {
        "build": build, "state": state, "doing": "Filling the volume" if state == "working" else "",
        "step": step, "of": 5, "status": "passed" if state == "done" else None, "numbers": numbers or {},
        "since": "2026-12-17T14:05:02Z"}}


ROUND1 = {"n": 1, "why": "A map of 8 over base 2-8 mm and growth 1.1-1.3.",
          "workers": [{"build": 5 + i, "state": "working", "doing": "Filling the volume", "step": 3, "of": 5,
                       "status": None, "numbers": {}, "since": "2026-12-17T14:05:02Z"} for i in range(8)]}
BEST = {"build": 14, "value": 0.23, "why": "Highest worst shape that passes every limit."}
VERSION_CARD = {"status": "card", "card": {
    "kind": "version", "ref": "v_9c", "title": "Wing v1.2", "rows": [["Cells", "3.4 M"], ["Worst shape", "0.23"]],
    "more": 2, "buttons": ["proceed"]}}

def _plot(kind: str, x, y, colour_by=None, builds=None) -> str:
    spec = {"kind": kind, "x": x, "y": y, "colour_by": colour_by, "lines_by": None, "builds": builds or [],
            "checks": True}
    return "R.openWindow('plot', {plot: " + json.dumps(spec) + "});"


def _play(events: list, gap: int = 50, then: str = "") -> str:
    return "await P.play(" + json.dumps(events) + ", {gapMs: " + str(gap) + "});" + then


# ---- the walk: (path step, name, action) -------------------------------------------------------------------------
# An action is a small JS body run with `R` (registry), `P` (mock_push) and helpers `clickText`, `typeInto`, `wait`
# in scope; it returns a short string ("" = fine). `needs` names the windows that must be registered.
MOCK_STEPS = [
    (1, "empty_state", "__EMPTY__", []),
    (1, "part_open", "__PART__", []),
    (1, "cad_render", "R.openWindow('viewer', {});", ["viewer"]),
    (2, "chat_running", _play([
        {"status": "card", "card": {"kind": "step", "ref": 1, "title": "Read the part", "rows": [], "more": 0,
                                    "buttons": []}}], then=" await typeInto('Why base 4 mm?');"), []),
    (2, "chat_about_chip", "R.setContext({build: 14});", []),
    (2, "chat_about_cleared", "R.setContext({});", []),
    (3, "build_card", _play([BUILD_CARD]), []),
    (3, "builds_list", "R.openWindow('builds', {});", ["builds"]),
    (3, "viewer_build", "R.openWindow('viewer', {builds: [14]});", ["viewer"]),
    (3, "viewer_parts_menu", "return await clickText('Parts');", ["viewer"]),
    (4, "study_proposed", _play([STUDY_CARD, _study("waiting_proceed", 0, [])], then=SEE_CARD), []),
    (4, "study_running", _play(
        [_study("running", 3, [ROUND1])] + [_worker(5 + i, "done" if i < 3 else "working", 5 if i < 3 else 3,
                                                    {"cells": 3400000, "worst_shape": 0.2} if i < 3 else None)
                                            for i in range(8)], gap=30), []),
    (4, "study_window", "R.openWindow('study', {study: 'st_77...'});", ["study"]),
    (4, "study_ended", _play([_study("ended", 11, [ROUND1], BEST)], then=SEE_CARD), []),
    (5, "compare_two", "R.openWindow('compare', {builds: [9, 14]});", ["compare"]),
    (5, "compare_six", "R.openWindow('compare', {builds: [5, 6, 7, 8, 9, 14]});", ["compare"]),
    (6, "plot_scatter", _plot("scatter", "base_size_mm", "worst_shape", "growth"), ["plot"]),
    (6, "plot_line", _plot("line", "base_size_mm", "cells"), ["plot"]),
    (6, "plot_histogram", _plot("histogram", None, None, builds=[14, 18]), ["plot"]),
    (6, "plot_bar", _plot("bar", "base_size_mm", "worst_shape"), ["plot"]),
    (6, "pipeline", "R.openWindow('pipeline', {});", ["pipeline"]),
    (7, "checks_failed", "const A = await import('/static/js/api/workspace.js'); const L = await A.listBuilds(R.currentPart().sid);"
                          " const f = ((L && L.builds) || []).find(b => b.fails > 0); R.openWindow('checks', {build: f ? f.number : 14});"
                          " return f ? '' : 'no failed build in the demo';", ["checks"]),
    (8, "version_card", _play([VERSION_CARD], then=SEE_CARD), []),
    (8, "versions_window", "R.openWindow('versions', {});", ["versions"]),
    (9, "after_reload", "__RELOAD__", []),
]
REAL_STEPS = [
    (1, "part_open", "", []),
    (3, "builds_list", "R.openWindow('builds', {});", ["builds"]),
    (3, "viewer_build", "R.openWindow('viewer', {builds: [1]}); for (let i = 0; i < 60 && "
     "!globalThis.__hexeraWorkspace.openViewers().length; i++) await wait(500); await wait(2000);", ["viewer"]),
    (3, "viewer_parts_menu", "return await clickText('Parts');", ["viewer"]),
    (4, "study_window", "R.openWindow('study', {});", ["study"]),
    (5, "compare", "R.openWindow('compare', {builds: [1, 2, 3]});", ["compare"]),
    (6, "plot", "R.openWindow('plot', {});", ["plot"]),
    (6, "pipeline", "R.openWindow('pipeline', {});", ["pipeline"]),
    (7, "checks", "R.openWindow('checks', {build: 2});", ["checks"]),
    (8, "versions_window", "R.openWindow('versions', {});", ["versions"]),
    (9, "after_reload", "__RELOAD__", []),
]

HELPERS = r"""
const R = await import('/static/js/workspace/registry.js');
let P = null; try { P = await import('/static/js/api/mock_push.js'); } catch (e) {}
const wait = (ms) => new Promise(r => setTimeout(r, ms));
const visible = (el) => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
  return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
async function clickText(t) {
  const el = [...document.querySelectorAll('button,[role=button],a,summary,label')]
    .find(e => visible(e) && (e.textContent || e.getAttribute('aria-label') || '').trim().startsWith(t));
  if (!el) return 'no control reads "' + t + '"';
  el.click(); await wait(250); return '';
}
async function typeInto(t) {
  const box = document.querySelector('#composer textarea, textarea, [contenteditable=true]');
  if (!box) return 'no composer';
  box.focus(); if ('value' in box) box.value = t; else box.textContent = t;
  box.dispatchEvent(new Event('input', {bubbles: true})); await wait(100); return '';
}
"""

# The polish audit, run on every picture. Findings are facts about the page; the test fails only on the hard ones.
AUDIT = r"""
(() => {
  const W = innerWidth, H = innerHeight, out = {overflow_x: document.documentElement.scrollWidth > W + 1,
    offscreen: [], covered: [], clipped: [], ellipsis_no_tooltip: [], words: [], big_numbers: [], fonts: {}, font_where: {},
    colours: {}};
  const name = (el) => (el.id ? '#' + el.id : el.tagName.toLowerCase()) +
    (el.classList.length ? '.' + [...el.classList].slice(0, 2).join('.') : '');
  // checkVisibility also sees what a closed <details>, an ancestor's opacity or content-visibility hides.
  const vis = (el) => { if (el.checkVisibility && !el.checkVisibility({opacityProperty: true,
      visibilityProperty: true, contentVisibilityAuto: true})) return false;
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' && +s.opacity > 0.05; };
  // A point that a scrolling or folded ancestor clips away is not on screen, so nothing can cover it there.
  const shown = (el, x, y) => { for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
    if (getComputedStyle(p).overflow === 'visible') continue; const q = p.getBoundingClientRect();
    if (x < q.left || x > q.right || y < q.top || y > q.bottom) return false; } return true; };
  // Screen-reader-only text (1 px box or a clip) is meant to be clipped.
  const srOnly = (r, s) => r.width <= 2 || r.height <= 2 || (s.clip && s.clip !== 'auto') || s.clipPath.startsWith('inset(50%');
  const all = [...document.body.querySelectorAll('*')].filter(vis);
  for (const el of all) {
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    const leaf = el.children.length === 0 && (el.textContent || '').trim().length > 0;
    const ctrl = el.matches('button,[role=button],a[href],input,select,textarea,summary');
    if ((leaf || ctrl) && (r.right > W + 1 || r.left < -1) && r.top < H) out.offscreen.push(name(el));
    if (ctrl && r.top >= 0 && r.bottom <= H && r.left >= 0 && r.right <= W) {
      const x = r.left + r.width / 2, y = r.top + r.height / 2, hit = document.elementFromPoint(x, y);
      // A plot draws a clear hit circle over each point on purpose: same <svg> means it is the plot's own layer.
      const sameSvg = hit && el.closest('svg') && el.closest('svg') === hit.closest('svg');
      if (hit && hit !== el && !el.contains(hit) && !hit.contains(el) && !sameSvg && shown(el, x, y))
        out.covered.push(name(el) + ' under ' + name(hit));
    }
    if (leaf && !srOnly(r, s) && el.scrollWidth > el.clientWidth + 1 && /hidden|clip/.test(s.overflowX)) {
      if (s.textOverflow === 'ellipsis') { if (!el.closest('[title]')) out.ellipsis_no_tooltip.push(name(el)); }
      else out.clipped.push(name(el));
    }
    if (leaf) {
      const f = s.fontFamily.split(',')[0].replace(/["']/g, '').trim(); out.fonts[f] = (out.fonts[f] || 0) + 1;
      if (!/^Geist/.test(f)) (out.font_where[f] = out.font_where[f] || []).length < 3 && out.font_where[f].push(name(el));
      for (const p of ['color', 'backgroundColor', 'borderTopColor']) {
        const c = s[p]; if (c && c !== 'rgba(0, 0, 0, 0)') out.colours[c] = (out.colours[c] || 0) + 1; }
    }
  }
  // The user's own words (their chat bubbles, the example asks) are shown as typed: the word rules judge ours only.
  const theirs = [...document.querySelectorAll('.im.user, .ws-empty-asks')].map((e) => e.innerText);
  let text = document.body.innerText; for (const t of theirs) if (t) text = text.split(t).join(' ');
  const bad = [[/\bTODO\b|lorem ipsum|coming soon/i, 'placeholder'], [/\bundefined\b|\bNaN\b|\[object Object\]/, 'raw value'],
    [/\bthe (AI|agent)\b/i, 'say Opus'], [/\b(?:b|st|v)_[0-9a-f]{3,}\b|\b[0-9a-f]{8}-[0-9a-f]{4}-/i, 'id on screen'],
    [/\by\+(?!\s*estimate)/i, 'y+ without "estimate" (check)'], [/Traceback|Exception:|stack trace/i, 'raw error']];
  for (const [re, why] of bad) { const m = text.match(re); if (m) out.words.push(why + ': "' + m[0] + '"'); }
  // House forms from the consistency checklist: reported, never failing (another package owns each fix).
  out.forms = [];
  const forms = [[/(?:limit|[≥≤])\s*0\.\d(?!\d)/, 'limit with one decimal'], [/\+\s?Add plot/, '"+ Add plot"'],
    [/Study: /, '"Study:" not "Study ·"'], [/\b\d+(?:\.\d+)?\s?-\s?\d+(?:\.\d+)?\s?mm\b/, 'range with a hyphen'],
    [/\d\s[–-]\s\d/, 'spaced range dash'], [/Shape · #/, 'histogram title "Shape"']];
  for (const [re, why] of forms) { const m = text.match(re); if (m) out.forms.push(why + ': "' + m[0] + '"'); }
  for (const m of text.matchAll(/(?<![\d.,#v])\d{5,}(?![\d.])/g)) { out.big_numbers.push(m[0]); if (out.big_numbers.length > 5) break; }
  for (const k of ['offscreen', 'covered', 'clipped', 'ellipsis_no_tooltip']) out[k] = [...new Set(out[k])].slice(0, 12);
  return out;
})()
"""
HARD = ("overflow_x", "covered", "words")


def _shoot(page, path: Path, w: int, h: int) -> None:
    data = page._send("Page.captureScreenshot", {"format": "png", "clip": {"x": 0, "y": 0, "width": w, "height": h,
                                                                           "scale": 1}})["data"]
    path.write_bytes(base64.b64decode(data))


def _fold(page, folded: bool) -> bool:
    """Fold or open the chat with the page's own visible control; True only when the chat is now in that state."""
    want = str(folded).lower()
    return bool(page.evaluate(f"""(() => {{ const app = document.getElementById('app');
      const t = document.getElementById('wb-toggle');
      if (!app || !t || !app.classList.contains('wb') || t.getClientRects().length === 0) return {str(not folded).lower()};
      if (app.classList.contains('wb-collapsed') !== {want}) t.click();
      return app.classList.contains('wb-collapsed') === {want}; }})()"""))


READY = "document.getElementById('stage') && document.getElementById('stage').children.length > 0"


def _open(page, url: str, fresh: bool = False) -> None:
    page.open(url, ready=READY)
    if fresh:
        page.evaluate("localStorage.clear()")
        page.open(url, ready=READY)
    if MODE != "real" and "mock=1" in url:
        page.wait_for("document.documentElement.dataset.wsDemo === 'ready'", timeout=90, what="the demo part")
    page.wait_for("(async () => { await globalThis.__hexeraWorkspacePackages; return true; })()", timeout=60,
                  what="the packages")
    page.settle(0.8)


def _url(base_url: str) -> str:
    if MODE == "real":
        if USER:
            return f"{base_url}/ui?user={USER}&session={PART}"
        return f"{base_url}/ui" + (f"#{PART}" if PART else "")
    return f"{base_url}/ui?mock=1"


def _sheet(out: Path, shots: list[dict]) -> None:
    rows, seen = [], []
    for s in shots:
        if (s["step"], s["name"]) not in seen:
            seen.append((s["step"], s["name"]))
    for step, name in seen:
        cells = []
        for w, _ in WIDTHS:
            for chat in ("open", "folded"):
                s = next((x for x in shots if (x["step"], x["name"], x["width"], x["chat"]) == (step, name, w, chat)),
                         None)
                if s is None:
                    cells.append("<td></td>")
                    continue
                flags = "; ".join(f"{k}: {v}" for k, v in s["audit"].items()
                                  if k in HARD + ("offscreen", "clipped", "ellipsis_no_tooltip", "big_numbers", "forms") and v)
                cells.append(f'<td><a href="{s["file"]}"><img src="{s["file"]}" width="220"></a>'
                             f'<div class="{"bad" if s["hard"] else ""}">{html.escape(flags or s["note"] or "")}</div></td>')
        rows.append(f"<tr><th>{step}. {name}</th>{''.join(cells)}</tr>")
    head = "".join(f"<th>{w} open</th><th>{w} folded</th>" for w, _ in WIDTHS)
    out.joinpath("index.html").write_text(
        "<!doctype html><meta charset=utf-8><title>Workspace walk</title><style>body{background:#050505;"
        "color:#e2e0d4;font:12px Geist,sans-serif}td,th{vertical-align:top;padding:4px;max-width:230px}"
        ".bad{color:#e8403d}</style><table><tr><th></th>" + head + "</tr>" + "".join(rows) + "</table>")


def test_workspace_walk(browser, base_url):
    try:
        probe = browser.new_page()
        probe.open(_url(base_url), ready=READY)
        probe.settle(1.0)
        windows = probe.evaluate("(async () => { try { const R = await import('/static/js/workspace/registry.js');"
                                 " await globalThis.__hexeraWorkspacePackages;"
                                 " return R.windows().map((w) => w.id); } catch (e) { return null; } })()")
    finally:
        browser.close_page(probe)
    baseline = windows is None
    # Before the frame lands, shoot today's console the same way: a baseline to compare round 1 against.
    steps = [(0, "console_today", "", [])] if baseline else REAL_STEPS if MODE == "real" else MOCK_STEPS
    if OUT:
        OUT.mkdir(parents=True, exist_ok=True)
    shots, hard = [], []
    for w, h in WIDTHS:
        if ONLY and str(w) not in ONLY:
            continue
        page = browser.new_page()
        try:
            page._send("Emulation.setDeviceMetricsOverride", {"width": w, "height": h, "deviceScaleFactor": 1,
                                                              "mobile": False})
            _open(page, _url(base_url), fresh=True)
            for step, name, action, needs in steps:
                missing = [n for n in needs if windows and n not in windows and n not in ("viewer", "builds")]
                note = ""
                if missing:
                    note = "not merged: " + ", ".join(missing)
                elif action == "__RELOAD__":
                    _open(page, _url(base_url))
                elif action == "__PART__":
                    _open(page, _url(base_url), fresh=True)
                elif action == "__EMPTY__":
                    _open(page, _url(base_url).replace("?mock=1", ""), fresh=True)
                elif action:
                    note = page.evaluate(f"(async () => {{ {HELPERS}\n {action}\n return ''; }})()", timeout=60) or ""
                    page.settle(0.6)
                for chat in ("open", "folded"):
                    if missing:
                        continue
                    if not _fold(page, chat == "folded") and chat == "folded":
                        continue
                    page.settle(0.3)
                    audit = page.evaluate(AUDIT)
                    bad = {k: audit[k] for k in HARD if audit.get(k)}
                    file = f"{step:02d}_{name}_{w}_{chat}.png"
                    if OUT:
                        _shoot(page, OUT / file, w, h)
                    shots.append({"step": step, "name": name, "width": w, "chat": chat, "file": file,
                                  "note": note, "audit": audit, "hard": bad,
                                  "errors": page.page_errors[-3:] + page.console_errors[-3:]})
                    if bad:
                        hard.append(f"{step}. {name} at {w} chat {chat}: {bad}")
                _fold(page, False)
        finally:
            browser.close_page(page)
    if OUT:
        OUT.joinpath("audit.json").write_text(json.dumps({"mode": MODE, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                                                            time.gmtime()),
                                                          "windows": windows, "shots": shots}, indent=1))
        _sheet(OUT, shots)
    if baseline:
        pytest.skip(f"the workspace frame (package 01) has not merged here yet; {len(shots)} baseline pictures")
    errors = sorted({e for s in shots for e in s["errors"]})
    assert not errors, "the walk hit page or console errors:\n  " + "\n  ".join(errors[:12])
    assert not hard, "polish faults a user would see:\n  " + "\n  ".join(hard[:20])
