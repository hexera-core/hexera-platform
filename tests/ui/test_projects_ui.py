# Responsibility: The console's projects asks in a real browser (19 Dec): every button shows it was pressed, the part's
#                 dropdown opens over the chat and renames the project for good, the Projects page has one row per
#                 project with its runs in a dropdown, its search keeps up with typing, and a user reads "Projects".
# Boundaries: ?mock=1 pages only (the mock layer answers /api/v1/projects); the server side is
#             tests/unit/api/test_projects_list.py. UI_SHOTS_DIR, when set, keeps a screenshot of each state.
from __future__ import annotations

import base64
import json
import os
import re
from pathlib import Path

REPO = Path(__file__).parents[2]

# the Projects page as the console draws it: its sheets (legacy-styles.tsx), the sidebar's recent projects and the list,
# on the mock layer's answers plus `n` generated projects of 1-4 runs each
_PAGE = """(async () => {
  const m = await import('/static/js/api/mock_workspace.js'); await m.ready;
  for (const s of ["dashboard.css", "projects.css", "press.css"]) {
    if (document.querySelector(`link[href$="/${s}"]`)) continue;
    const l = document.createElement("link"); l.rel = "stylesheet"; l.href = `/static/css/${s}`;
    document.head.append(l);
    await new Promise((r) => { l.onload = r; l.onerror = r; });
  }
  const now = Date.now(), iso = (min) => new Date(now - min * 60000).toISOString();
  const kinds = [["FEA solid", "fea_bracket"], ["CFD internal", "manifold"], ["Shell", "door_panel"], ["CFD external", "mirror"]];
  globalThis.__WS_PROJECTS__ = Array.from({ length: %(n)d }, (_, i) => {
    const [kw, base] = kinds[i %% kinds.length];
    const n = 1 + (i %% 4), sid = `p-${i}`;
    const runs = Array.from({ length: n }, (_, k) => ({ id: `job-${i}-${k}`, status: "succeeded", tone: "ok",
      status_words: "Ready", verdict: "Passed", kind_words: kw, created_at: iso(60 * (i + 1) + k * 7),
      build_number: n - k, is_rerun: false }));
    const title = `${base.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase())} ${i}`;
    return { id: sid, session_id: sid, title, name: null, file: `${base}_${i}.step`, created_at: iso(60 * (i + 1) + 40),
      updated_at: runs[0].created_at, status: "succeeded", tone: "ok", status_words: "Ready", verdict: "Passed",
      kind_words: kw, latest_run_id: runs[0].id, run_count: n, runs };
  });
  await import("/static/js/projects/elements.js");
  document.body.className = "";
  document.body.innerHTML = `<div class="shell"><aside class="sidebar"><hexera-recent limit="8" runs-href="/runs"></hexera-recent></aside>
    <main class="main"><div class="page page--wide"><div class="page__head"><div><h1 class="page__title">Projects</h1></div></div>
    <hexera-projects runs-href="/runs"></hexera-projects></div></main></div>`;
  const el = document.querySelector("hexera-projects");
  for (let i = 0; i < 400 && !el.querySelector("tbody tr"); i++) await new Promise((r) => setTimeout(r, 25));
  return el.querySelectorAll("tbody tr").length;
})()"""


def _shot(page, name: str) -> None:
    """Keep a picture of the page when UI_SHOTS_DIR is set (the report's screenshots); a no-op otherwise."""
    where = os.environ.get("UI_SHOTS_DIR")
    if not where:
        return
    page.settle(0.2)
    data = page._send("Page.captureScreenshot", {"format": "png"})["data"]
    Path(where).mkdir(parents=True, exist_ok=True)
    (Path(where) / f"{name}.png").write_bytes(base64.b64decode(data))


def _mock(page, base_url):
    page.open(f"{base_url}/ui?mock=1", ready="document.getElementById('stage').children.length > 0")
    assert page.evaluate("(async () => { const m = await import('/static/js/api/mock_workspace.js'); await m.ready; "
                         "return !!m.installed(); })()"), "the mock layer did not install"


def _projects_page(page, base_url, n: int = 300) -> int:
    _mock(page, base_url)
    rows = page.evaluate(_PAGE % {"n": n}, timeout=60)
    page.wait_for("document.querySelectorAll('hexera-recent .sidebar__run').length > 0", what="the recent projects")
    return rows


def _demo(page, base_url):
    page.open(f"{base_url}/ui?mock=1", ready="document.getElementById('stage').children.length > 0")
    page.evaluate("localStorage.clear()")
    page.open(f"{base_url}/ui?mock=1", ready="document.getElementById('stage').children.length > 0")
    page.wait_for("document.documentElement.dataset.wsDemo === 'ready'", timeout=90, what="the demo part")
    page.wait_for("!!document.querySelector('#workbench > .ws-top .ws-cr-part')", timeout=60, what="the part's name")


def _centre(page, selector: str) -> tuple[float, float]:
    r = page.evaluate(f"(() => {{ const r = document.querySelector({json.dumps(selector)}).getBoundingClientRect(); "
                      f"return [r.left + r.width / 2, r.top + r.height / 2]; }})()")
    return r[0], r[1]


def _pressed_look(page, selector: str) -> dict:
    return page.evaluate(f"""(() => {{ const el = document.querySelector({json.dumps(selector)}), s = getComputedStyle(el);
      return {{ pressing: el.hasAttribute('data-pressing'), scale: s.scale, filter: s.filter,
               outline: s.outlineStyle }}; }})()""")


# ---------------------------------------------------------------- 1. every button shows it was pressed


def test_a_held_button_looks_pressed_and_lets_go_after_release(page, base_url):
    _projects_page(page, base_url, n=20)
    sel = "hexera-projects tbody tr .pj-runs"
    x, y = _centre(page, sel)
    page._send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
    page._send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
    page.settle(0.2)
    held = _pressed_look(page, sel)
    _shot(page, "1_button_pressed")
    page._send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})
    page.settle(0.4)
    after = _pressed_look(page, sel)
    # press.css: a small press-in, a lighter tint and the accent ring while held, all gone once let go
    assert held["pressing"], held
    assert held["scale"] not in ("none", "1"), held
    assert "brightness" in held["filter"], held
    assert held["outline"] == "solid", held
    assert not after["pressing"] and after["scale"] in ("none", "1") and after["outline"] != "solid", after


def test_the_press_style_reaches_every_kind_of_control_in_the_workspace(page, base_url):
    _demo(page, base_url)
    got = page.evaluate("""(async () => {
      const kinds = ['#workbench > .ws-top .ws-cr-part', '#input-inner button:not(:disabled)',
                     '.v-bar button:not(:disabled)', '#workbench a[href], #workbench [role=tab]'];
      const out = [];
      for (const sel of kinds) {
        const el = document.querySelector(sel);
        if (!el) { out.push([sel, 'missing']); continue; }
        el.setAttribute('data-pressing', '');
        await new Promise((r) => setTimeout(r, 250));   // past the press-in transition
        const s = getComputedStyle(el);
        out.push([sel, [s.scale, s.outlineStyle]]);
        el.removeAttribute('data-pressing');
      }
      return out;
    })()""")
    for sel, look in got:
        assert look != "missing", f"no control found for {sel}"
        assert look[0] not in ("none", "1") and look[1] == "solid", f"{sel} shows no press: {look}"


def test_a_slow_action_shows_it_is_working_and_cannot_be_pressed_twice(page, base_url):
    _mock(page, base_url)
    got = page.evaluate("""(async () => {
      const { busy } = await import('/static/js/core/press.js');
      const b = document.createElement('button'); b.textContent = 'Save'; document.body.append(b);
      let calls = 0, release;
      const gate = new Promise((r) => { release = r; });
      const first = busy(b, () => { calls++; return gate; });
      const during = { busy: b.getAttribute('aria-busy'), disabled: b.disabled, spin: !!b.querySelector('.press-spin') };
      busy(b, () => { calls++; });
      release('done');
      const result = await first;
      const after = { busy: b.getAttribute('aria-busy'), disabled: b.disabled, spin: !!b.querySelector('.press-spin'),
                      text: b.textContent };
      b.remove();
      return { during, after, calls, result };
    })()""")
    assert got["during"] == {"busy": "true", "disabled": True, "spin": True}, got
    assert got["after"] == {"busy": None, "disabled": False, "spin": False, "text": "Save"}, got
    assert got["calls"] == 1 and got["result"] == "done", got


# ---------------------------------------------------------------- 2. the part's dropdown in the top bar


def test_the_part_dropdown_opens_over_the_chat_and_rename_is_kept(page, base_url):
    _demo(page, base_url)
    x, y = _centre(page, "#workbench > .ws-top .ws-cr-part")
    page.click(x, y)
    page.wait_for("document.querySelector('.ws-cr-menu').matches(':popover-open')", what="the part's menu to open")
    opened = page.evaluate("""(() => {
      const m = document.querySelector('.ws-cr-menu'), r = m.getBoundingClientRect();
      const hit = document.elementFromPoint(r.left + r.width / 2, r.top + 12);
      return { expanded: document.querySelector('.ws-cr-part').getAttribute('aria-expanded'),
               items: [...m.querySelectorAll('[role=menuitem]')].map((b) => b.textContent),
               onTop: !!hit && m.contains(hit) };
    })()""")
    _shot(page, "2_dropdown_open")
    assert opened["expanded"] == "true", opened
    assert opened["items"] == ["Rename", "CAD revisions", "New part"], opened
    assert opened["onTop"], "the menu is drawn under something else"

    page.evaluate("document.querySelector('.ws-cr-menu [data-a=rename]').click()")
    page.wait_for("!!document.querySelector('.ws-cr-input')", what="the name box")
    page.evaluate("""(() => { const b = document.querySelector('.ws-cr-input'); b.value = 'Left wing, rev B';
      b.dispatchEvent(new Event('input')); })()""")
    page.press("Enter", code="Enter", vk=13)
    page.wait_for("document.querySelector('.ws-cr-part').textContent === 'Left wing, rev B' && "
                  "!document.querySelector('.ws-cr-input')", what="the new name in the top bar")
    # kept by the server (the mock's store), so the Projects list and sidebar read it too
    kept = page.evaluate("""(async () => {
      const list = await (await fetch('/api/v1/projects')).json();
      return list.items.map((p) => p.title);
    })()""")
    assert "Left wing, rev B" in kept, kept


def test_escape_keeps_the_old_name(page, base_url):
    _demo(page, base_url)
    before = page.evaluate("document.querySelector('.ws-cr-part').textContent")
    page.evaluate("document.querySelector('.ws-cr-part').click()")
    page.evaluate("document.querySelector('.ws-cr-menu [data-a=rename]').click()")
    page.wait_for("!!document.querySelector('.ws-cr-input')", what="the name box")
    page.evaluate("document.querySelector('.ws-cr-input').value = 'Something else'")
    page.press("Escape", code="Escape", vk=27)
    page.wait_for("!document.querySelector('.ws-cr-input')", what="the box to close")
    assert page.evaluate("document.querySelector('.ws-cr-part').textContent") == before


# ---------------------------------------------------------------- 3. search on the Projects page


def test_search_filters_by_project_or_part_name_as_you_type(page, base_url):
    rows = _projects_page(page, base_url, n=300)
    assert rows == 301, rows
    got = page.evaluate("""(() => {
      const box = document.querySelector('.pj-search'), out = {};
      const shown = () => [...document.querySelectorAll('hexera-projects tbody tr')].filter((t) => !t.hidden);
      for (const q of ['manifold', 'door 1', 'mirror_7.step', 'zzz', '']) {
        const t0 = performance.now();
        box.value = q; box.dispatchEvent(new Event('input'));
        out[q] = { n: shown().length, ms: performance.now() - t0,
                   titles: shown().slice(0, 3).map((t) => t.querySelector('.row-link').textContent),
                   none: document.querySelector('.pj-none').hidden ? '' : document.querySelector('.pj-none').textContent };
      }
      return out;
    })()""")
    assert got["manifold"]["n"] == 75 and all("Manifold" in t for t in got["manifold"]["titles"]), got["manifold"]
    assert got["door 1"]["n"] > 0 and all(t.startswith("Door panel 1") for t in got["door 1"]["titles"]), got["door 1"]
    assert got["mirror_7.step"]["n"] == 1, got["mirror_7.step"]  # the part's file name finds it too
    assert got["zzz"]["n"] == 0 and got["zzz"]["none"] == "No project matches “zzz”.", got["zzz"]
    assert got[""]["n"] == 301, got[""]
    worst = max(v["ms"] for v in got.values())
    assert worst < 50, f"a keystroke took {worst:.1f} ms on 301 projects"
    page.evaluate("(() => { const b = document.querySelector('.pj-search'); b.value = 'manifold'; "
                  "b.dispatchEvent(new Event('input')); })()")
    _shot(page, "3_search")


# ---------------------------------------------------------------- 4. one row per project, its runs in a dropdown


def test_one_row_per_project_and_its_runs_in_a_dropdown(page, base_url):
    _projects_page(page, base_url, n=6)
    api = page.evaluate("(async () => (await (await fetch('/api/v1/projects')).json()).items)()")
    demo = api[0]
    assert demo["run_count"] > 1, "the demo part should have several builds"
    got = page.evaluate("""(() => [...document.querySelectorAll('hexera-projects tbody tr')].map((t) => ({
      id: t.dataset.id, title: t.querySelector('.row-link').textContent, href: t.querySelector('.row-link').getAttribute('href'),
      runs: (t.querySelector('.pj-runs') || {}).textContent || '' })))()""")
    # every build of the demo part sits in its one row, not a row each
    assert [r["id"] for r in got] == [p["id"] for p in api], got
    assert got[0]["title"] == demo["title"] and got[0]["runs"].strip() == str(demo["run_count"]), got[0]
    assert got[0]["href"] == f"/runs/{demo['latest_run_id']}", got[0]

    x, y = _centre(page, "hexera-projects tbody tr .pj-runs")
    page.click(x, y)
    page.wait_for("!!document.querySelector('.pj-menu') && document.querySelector('.pj-menu').matches(':popover-open')",
                  what="the runs menu")
    menu = page.evaluate("""(() => { const m = document.querySelector('.pj-menu');
      return { head: m.querySelector('.pj-menu-head, [class*=head]')?.textContent || '',
               runs: [...m.querySelectorAll('a.pj-menu-run')].map((a) => [a.getAttribute('href'), a.textContent]) }; })()""")
    _shot(page, "4_projects_runs_dropdown")
    assert demo["title"] in menu["head"], menu["head"]
    assert [h for h, _ in menu["runs"]] == [f"/runs/{r['id']}" for r in demo["runs"]], menu["runs"]
    numbers = [r["build_number"] for r in demo["runs"] if r.get("build_number")]
    assert numbers and f"Build #{numbers[0]}" in menu["runs"][0][1], menu["runs"][0]


def test_the_sidebar_lists_projects_and_hears_a_rename(page, base_url):
    _projects_page(page, base_url, n=12)
    side = page.evaluate("[...document.querySelectorAll('hexera-recent .sidebar__run-title')].map((s) => s.textContent)")
    rows = page.evaluate("[...document.querySelectorAll('hexera-projects tbody .row-link')].map((a) => a.textContent)")
    assert side == rows[:8], (side, rows[:8])
    sid = page.evaluate("document.querySelector('hexera-projects tbody tr').dataset.id")
    page.evaluate(f"(async () => {{ const d = await import('/static/js/projects/data.js'); "
                  f"await d.rename({json.dumps(sid)}, 'Renamed part'); }})()")
    page.wait_for("document.querySelector('hexera-recent .sidebar__run-title').textContent === 'Renamed part' && "
                  "document.querySelector('hexera-projects tbody .row-link').textContent === 'Renamed part'",
                  what="the rename in the sidebar and the list")


# ---------------------------------------------------------------- 5. a user reads "Projects"


def test_the_list_speaks_of_projects(page, base_url):
    _projects_page(page, base_url, n=3)
    words = page.evaluate("""(() => {
      const el = document.querySelector('hexera-projects'), out = {};
      for (const k of ['loading', 'failed', 'empty']) { el.state(k); out[k] = el.querySelector('.pj-state').textContent; }
      el.state('');
      out.head = [...el.querySelectorAll('thead th')].map((t) => t.textContent).join(' ');
      out.search = el.querySelector('.pj-search').placeholder;
      return out;
    })()""")
    assert "Loading your projects" in words["loading"], words
    assert "We couldn't load your projects" in words["failed"] and "Try again" in words["failed"], words
    assert "No projects yet" in words["empty"] and "Start a project" in words["empty"], words
    assert words["head"].split()[0] == "Project", words
    assert words["search"] == "Search by part or project name", words
    for text in words.values():
        assert not re.search(r"\byour runs\b|\bNo runs\b|\bRuns page\b", text), text


def test_the_console_names_the_page_projects():
    src = REPO / "apps" / "console" / "src" / "app"
    sidebar = (src / "_components" / "sidebar.tsx").read_text(encoding="utf-8")
    runs_page = (src / "(dashboard)" / "runs" / "page.tsx").read_text(encoding="utf-8")
    sections = (src / "_components" / "sections.ts").read_text(encoding="utf-8")
    assert ">Projects<" in runs_page and "<ProjectsList" in runs_page
    assert "New project" in sidebar and "<RecentProjects" in sidebar
    assert '"Projects"' in sections
    for text in (sidebar, runs_page, sections):
        assert not re.search(r">\s*Runs\s*<|\"Runs\"|>\s*New run\s*<|We couldn't load your runs", text)
