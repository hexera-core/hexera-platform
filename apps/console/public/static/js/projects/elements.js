// Responsibility: THE PROJECTS LISTS (Areen, 19 Dec): <hexera-projects> - the Projects page: one row per project
//                 (a part's conversation), a search that filters as you type, and on each row a small menu of the
//                 runs made inside it - and <hexera-recent>, the sidebar's newest projects. A row opens the project's
//                 chat with everything in it; a run in the menu opens the chat at that run.
// Boundaries: plain DOM in the element's own light DOM, so the console's sheets style it and the page tests drive it
//             on ?mock=1. Data from projects/data.js; words from the server's rows (tone, status_words, verdict,
//             kind_words) and ageWords. The console hosts the elements (runs/page.tsx, sidebar.tsx); the link base
//             comes from their `runs-href` attribute.
import { esc } from "../core/format.js";
import { busy } from "../core/press.js";
import { CHANGED, known, read, subscribe } from "./data.js";

/** How often the sidebar reads again while the tab is visible (a run the workbench starts shows up). */
export const RECENT_POLL_MS = 20000;

/** How long ago something happened, in the shortest honest words ("now", "12 min ago", "3 h ago", "2 d ago",
 *  "5 w ago"); "" when the time is missing or more than a minute in the future. The console's recent-runs.ts rule. */
export function ageWords(iso, now = Date.now()) {
  if (!iso) return "";
  const then = new Date(iso).getTime();
  if (!Number.isFinite(then) || !Number.isFinite(now)) return "";
  const s = (now - then) / 1000;
  if (s < -60) return "";
  if (s < 60) return "now";
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} min ago`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h} h ago`;
  const d = Math.floor(h / 24);
  return d < 14 ? `${d} d ago` : `${Math.floor(d / 7)} w ago`;
}

const MARK = { ok: "status--ok", warn: "status--warn", bad: "status--fail", live: "status--run" };
const DOT = { ok: "ok", warn: "warn", bad: "bad", live: "live" };

/** Where a project opens: its newest run's page (the chat with everything), else its conversation. */
export function projectHref(p, base = "/runs") {
  if (p.latest_run_id) return `${base}/${encodeURIComponent(p.latest_run_id)}`;
  if (p.session_id) return `${base}/new?session=${encodeURIComponent(p.session_id)}`;
  return `${base}/new`;
}

/** A run's name in its project's menu: its build number in the chat ("Build #3"), else its place in the project. */
export function runName(run, place) {
  return run.build_number ? `Build #${run.build_number}` : run.is_rerun ? `Re-review ${place}` : `Run ${place}`;
}

/** The words a search is matched against: the project's title, its file and the kind of mesh. */
function haystack(p) {
  return [p.title, p.file, p.kind_words].filter(Boolean).join(" ").toLowerCase();
}

/** Every word of the query is somewhere in the project's words. */
export function matches(p, query) {
  const words = String(query || "").toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return true;
  const hay = haystack(p);
  return words.every((w) => hay.includes(w));
}

/* ------------------------------------------------------------------ the runs menu (one per page, in the top layer) */

let menu = null;
function runsMenu() {
  if (menu && menu.isConnected) return menu;
  menu = document.createElement("div");
  menu.className = "pj-menu";
  menu.setAttribute("role", "menu");
  menu.setAttribute("popover", "auto");
  menu.addEventListener("toggle", (e) => {
    if (e.newState !== "closed") return;
    const b = menu.__for;
    if (b) b.setAttribute("aria-expanded", "false");
  });
  document.body.append(menu);
  return menu;
}

function openRuns(button, p, base) {
  const m = runsMenu();
  if (m.matches(":popover-open") && m.__for === button) { m.hidePopover(); return; }
  if (m.matches(":popover-open")) m.hidePopover();
  const n = p.runs.length;
  m.innerHTML = `<p class="pj-menu-head">Runs in ${esc(p.title)}</p>` + p.runs.map((r, i) =>
    `<a role="menuitem" class="pj-menu-run" href="${esc(`${base}/${encodeURIComponent(r.id)}`)}" title="${esc(r.verdict)}">`
    + `<span class="sidebar__dot${DOT[r.tone] ? ` sidebar__dot--${DOT[r.tone]}` : ""}" aria-hidden="true"></span>`
    + `<span class="pj-menu-name">${esc(runName(r, n - i))}</span>`
    + `<span class="pj-menu-what">${esc(r.status_words)}${r.kind_words ? ` · ${esc(r.kind_words)}` : ""}</span>`
    + `<span class="pj-menu-age">${esc(ageWords(r.created_at))}</span></a>`).join("");
  m.__for = button;
  m.showPopover();
  button.setAttribute("aria-expanded", "true");
  place(m, button);
  const first = m.querySelector("a");
  if (first) first.focus({ preventScroll: true });
}

/** Under the button, kept on screen. */
function place(m, button) {
  const r = button.getBoundingClientRect(), w = m.offsetWidth, h = m.offsetHeight;
  const left = Math.max(8, Math.min(r.right - w, innerWidth - w - 8));
  const below = r.bottom + 6 + h <= innerHeight - 8;
  m.style.left = `${Math.round(left)}px`;
  m.style.top = `${Math.round(below ? r.bottom + 6 : Math.max(8, r.top - 6 - h))}px`;
}

/* ------------------------------------------------------------------ <hexera-projects>: the Projects page */

class ProjectsList extends HTMLElement {
  connectedCallback() {
    if (this.__on) return;
    this.__on = true;
    this.innerHTML = `
      <div class="pj-bar"><input type="search" class="pj-search" placeholder="Search by part or project name"
        aria-label="Search by part or project name" autocomplete="off" spellcheck="false"></div>
      <div class="pj-state" role="status" aria-live="polite"></div>
      <section class="panel pj-panel" hidden>
        <table class="table table--rows pj-table">
          <thead><tr><th class="col-main">Project</th><th class="col-status">Status</th>
            <th class="col-when">Last run</th><th class="col-num pj-col-runs">Runs</th></tr></thead>
          <tbody></tbody>
        </table>
        <p class="pj-none" hidden></p>
      </section>
      <p class="pj-more" hidden></p>`;
    this.search = this.querySelector(".pj-search");
    this.search.addEventListener("input", () => this.filter());
    this.querySelector("tbody").addEventListener("click", (e) => {
      const b = e.target.closest(".pj-runs");
      if (!b) return;
      e.preventDefault();
      e.stopPropagation();
      const p = this.byId.get(b.closest("tr").dataset.id);
      if (p) openRuns(b, p, this.base());
    });
    this.byId = new Map();
    this.off = subscribe((d) => this.draw(d));
    if (!known()) this.load();
  }

  disconnectedCallback() {
    if (this.off) this.off();
    this.__on = false;
  }

  base() { return this.getAttribute("runs-href") || "/runs"; }

  /** The list's one notice (dashboard.css .dashboard-notice, the console's own): waking, failed, empty or none. */
  state(kind) {
    const s = this.querySelector(".pj-state");
    s.dataset.state = kind;
    const notice = (tone, title, body, actions = "") =>
      `<section class="dashboard-notice dashboard-notice--${tone}"><div><h2>${title}</h2><p>${body}</p></div>`
      + (actions ? `<div class="dashboard-notice__actions">${actions}</div>` : "") + `</section>`;
    if (kind === "loading") {
      s.innerHTML = notice("loading", "Loading your projects…", "This can take a few seconds when Hexera has been quiet.");
    } else if (kind === "failed") {
      s.innerHTML = notice("error", "We couldn't load your projects", "Your projects are safe. Try again in a moment.",
        `<button type="button" class="btn pj-retry">Try again</button>`);
      const b = s.querySelector(".pj-retry");
      b.addEventListener("click", () => busy(b, () => this.load({ quiet: true })));
    } else if (kind === "empty") {
      s.innerHTML = notice("empty", "No projects yet", "Upload a geometry file and describe what the mesh is for.",
        `<a class="btn" href="${esc(`${this.base()}/new`)}">Start a project</a>`);
    } else s.innerHTML = "";
  }

  async load({ quiet = false } = {}) {
    if (!quiet) this.state("loading");
    const got = await read();
    if (!got) this.state("failed");
  }

  draw(d) {
    if (!d) return;
    const items = d.items || [];
    this.byId = new Map(items.map((p) => [p.id, p]));
    this.state(items.length ? "" : "empty");
    this.querySelector(".pj-panel").hidden = !items.length;
    this.search.closest(".pj-bar").hidden = !items.length;
    const base = this.base(), now = Date.now();
    this.querySelector("tbody").innerHTML = items.map((p) => {
      const kind = p.kind_words ? `<span class="run-kind">${esc(p.kind_words)}</span>` : "";
      const runs = p.run_count
        ? `<button type="button" class="pj-runs" aria-haspopup="menu" aria-expanded="false" `
          + `aria-label="${esc(`${p.run_count} ${p.run_count === 1 ? "run" : "runs"} in ${p.title}`)}">`
          + `${p.run_count}<svg viewBox="0 0 12 12" aria-hidden="true"><path d="M3 4.5l3 3 3-3"/></svg></button>`
        : `<span class="cell-faint">—</span>`;
      return `<tr data-id="${esc(p.id)}">`
        + `<td class="col-main"><a class="row-link" href="${esc(projectHref(p, base))}">${esc(p.title)}</a>${kind}</td>`
        + `<td><span class="status ${MARK[p.tone] || ""}" title="${esc(p.verdict)}">${esc(p.status_words)}</span></td>`
        + `<td class="col-when">${esc(ageWords(p.updated_at, now))}</td>`
        + `<td class="col-num pj-col-runs">${runs}</td></tr>`;
    }).join("");
    const more = this.querySelector(".pj-more");
    more.hidden = !d.more;
    more.textContent = d.more ? `Showing your ${items.length} newest projects.` : "";
    this.filter();
  }

  /** Hide the rows the search does not match: no read, no redraw, so it keeps up with typing on a long list. */
  filter() {
    const q = this.search.value;
    let shown = 0;
    for (const tr of this.querySelectorAll("tbody > tr")) {
      const p = this.byId.get(tr.dataset.id);
      const ok = !!p && matches(p, q);
      tr.hidden = !ok;
      if (ok) shown++;
    }
    const none = this.querySelector(".pj-none");
    none.hidden = shown > 0 || !this.byId.size;
    none.textContent = none.hidden ? "" : `No project matches “${q.trim()}”.`;
  }
}

/* ------------------------------------------------------------------ <hexera-recent>: the sidebar's newest projects */

class RecentProjects extends HTMLElement {
  connectedCallback() {
    if (this.__on) return;
    this.__on = true;
    this.innerHTML = `<p class="sidebar__empty">Loading…</p>`;
    this.off = subscribe((d) => this.draw(d));
    const tick = () => { if (document.visibilityState !== "hidden") this.load(); };
    tick();
    this.timer = setInterval(tick, RECENT_POLL_MS);
    this.onChanged = () => this.draw(known());
    globalThis.addEventListener(CHANGED, this.onChanged);
  }

  disconnectedCallback() {
    if (this.off) this.off();
    clearInterval(this.timer);
    globalThis.removeEventListener(CHANGED, this.onChanged);
    this.__on = false;
  }

  async load() {
    const got = await read();
    if (!got && !known()) this.innerHTML = `<p class="sidebar__empty">Couldn't load your projects.</p>`;
  }

  draw(d) {
    if (!d) return;
    const limit = Number(this.getAttribute("limit")) || 8, base = this.getAttribute("runs-href") || "/runs";
    const items = (d.items || []).slice(0, limit);
    if (!items.length) { this.innerHTML = `<p class="sidebar__empty">No projects yet.</p>`; return; }
    const here = location.pathname + location.search, now = Date.now();
    this.innerHTML = `<ul class="sidebar__runs">` + items.map((p) => {
      const href = projectHref(p, base);
      const current = here === href || p.runs.some((r) => location.pathname === `${base}/${r.id}`)
        || (!!p.session_id && new URLSearchParams(location.search).get("session") === p.session_id);
      return `<li><a class="sidebar__run${current ? " sidebar__run--current" : ""}" href="${esc(href)}"`
        + `${current ? ` aria-current="page"` : ""} title="${esc(`${p.title} - ${p.verdict}`)}" data-id="${esc(p.id)}">`
        + `<span aria-hidden="true" class="sidebar__dot${DOT[p.tone] ? ` sidebar__dot--${DOT[p.tone]}` : ""}"></span>`
        + `<span class="sidebar__run-title">${esc(p.title)}</span><span class="sr-only">, ${esc(p.verdict)}</span>`
        + `<span class="sidebar__run-age">${esc(ageWords(p.updated_at, now))}</span></a></li>`;
    }).join("") + `</ul>`;
  }
}

if (!customElements.get("hexera-projects")) customElements.define("hexera-projects", ProjectsList);
if (!customElements.get("hexera-recent")) customElements.define("hexera-recent", RecentProjects);
