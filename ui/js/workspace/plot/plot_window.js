// Responsibility: The Plot window: a list of plots - how one mesh's elements are spread over a measure, and the part's
//                 builds against each other - each with its measure or axes picked from what was measured, kept per part
//                 across reloads; Add plot, expand, duplicate and close; hover says the numbers, a click shows that build
//                 (Viewer + "About #N"), a bar's elements lit on it. Every state is drawn: empty, loading, error.
// Boundaries: data only through the injected api (the workspace api module: fields, series, spreads, listBuilds);
//             the frame only through the injected openWindow / setContext / currentPart. Opus decides what to plot,
//             through a `view` push, and a person may change a plot's picks here. A part opens on the spread of its
//             newest mesh, and once two builds have finished on the plots of what changed between them (starters.js).
import { drawChart } from "./chart.js";
import { meshed, starterSpecs } from "./starters.js";
import { buildList, fieldOf, keyWords, measureWords } from "./format.js";
import { measureOf, measuresOf, spreadNote, wallLine } from "./spread.js";

export const KINDS = [["scatter", "Scatter"], ["line", "Line"], ["histogram", "Histogram"], ["bar", "Bar"]];
/** The builds laid over each other in one spread: at most, and how many of the newest when none is picked. */
export const HIST_MAX = 4;
export const HIST_NEWEST = 2;
/** The one line while no mesh is done. */
export const WAITING = "Plots appear when the mesh is done.";
export const HEIGHT = 300;
export const HEIGHT_WIDE = 480;
/* charts get a little taller as they get wider, so a lone plot on a 2560 screen does not look flat */
export function chartHeight(width, wide) {
  const w = Number(width) || 600;
  return wide ? Math.round(Math.max(HEIGHT_WIDE, Math.min(600, w * 0.3)))
              : Math.round(Math.max(HEIGHT, Math.min(420, w * 0.28)));
}
const storeKey = (sid) => `hexera.plots.${sid}`;

const ICON = {
  expand: '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"><path d="M9.5 2.5h4v4M6.5 13.5h-4v-4M13.5 2.5 9 7M2.5 13.5 7 9"/></svg>',
  shrink: '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"><path d="M13.5 6.5h-4v-4M2.5 9.5h4v4M9.5 6.5 14 2M6.5 9.5 2 14"/></svg>',
  copy: '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linejoin="round"><rect x="5.5" y="5.5" width="8" height="8" rx="1.2"/><path d="M10.5 3.5v-.8c0-.7-.5-1.2-1.2-1.2H3.7c-.7 0-1.2.5-1.2 1.2v5.6c0 .7.5 1.2 1.2 1.2h.8"/></svg>',
  close: '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round"><path d="M4 4l8 8M12 4l-8 8"/></svg>',
};

function h(tag, props, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") n.className = v;
    else if (k === "html") n.innerHTML = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? "" : String(v));
  }
  for (const c of kids.flat()) if (c !== null && c !== undefined && c !== false) n.append(c);
  return n;
}

const ints = (a) => (Array.isArray(a) ? a.map(Number).filter(Number.isInteger) : []);
const arr = (d, key) => (Array.isArray(d) ? d : d && Array.isArray(d[key]) ? d[key] : null);
async function call(fn, ...a) {
  if (typeof fn !== "function") return null;
  try { return (await fn(...a)) ?? null; } catch { return null; }
}

/** A plot spec as the contract has it, whatever arrived: unknown kinds read as scatter, builds as whole numbers. */
export function cleanSpec(s = {}) {
  const kind = KINDS.some(([k]) => k === s.kind) ? s.kind : "scatter";
  const out = { kind, x: s.x || null, y: s.y || null, colour_by: s.colour_by || null, lines_by: s.lines_by || null,
                builds: ints(s.builds), checks: s.checks !== false };
  if (s.measure) out.measure = String(s.measure);
  return out;
}
const sameSpec = (a, b) => JSON.stringify(cleanSpec(a)) === JSON.stringify(cleanSpec(b));

/** The plot specs a `show` brings: { plots: [...] }, { plot }, { spec }, or the PlotSpec's fields themselves. */
function specsOf(args) {
  if (!args || typeof args !== "object") return [];
  if (Array.isArray(args.plots)) return args.plots.filter((s) => s && typeof s === "object");
  if (args.plot && typeof args.plot === "object") return [args.plot];
  if (args.spec && typeof args.spec === "object") return [args.spec];
  if (typeof args.kind === "string") return [args];
  return [];
}

export function createPlotWindow(deps) {
  const { api = {}, openWindow = () => {}, setContext = () => {}, currentPart = () => ({}),
          light = null } = deps || {};
  const storage = deps && "storage" in deps ? deps.storage : globalThis.localStorage;
  const fn = {
    fields: api.fields || api.listFields,
    series: api.series || api.getSeries,
    spreads: api.spreads,
    builds: api.listBuilds,
  };
  const S = { el: null, sid: null, builds: [], plots: [], fields: null, recs: null, seq: 0, list: null, head: null,
              sub: null, add: null, empty: null, tip: null, ro: null, refreshTimer: 0, seeded: false,
              first: false, reading: false, spreads: new Map() };

  /* ------------------------------------------------------------------ persistence ------------------------------ */
  function save() {
    if (!S.sid || !storage) return;
    try {
      storage.setItem(storeKey(S.sid), JSON.stringify({
        plots: S.plots.map((p) => ({ spec: p.spec, wide: !!p.wide })), builds: S.builds, seeded: S.seeded,
        first: S.first }));
    } catch { /* a full or blocked store keeps the plots for this visit only */ }
  }
  function restore(sid) {
    let d = null;
    try { d = JSON.parse((storage && storage.getItem(storeKey(sid))) || "null"); } catch { d = null; }
    S.builds = ints(d && d.builds);
    S.seeded = !!(d && d.seeded);
    S.first = !!(d && d.first);
    S.plots = (d && Array.isArray(d.plots) ? d.plots : []).filter((p) => p && p.spec)
      .map((p) => newPlot(p.spec, !!p.wide));
  }

  function newPlot(spec, wide = false) {
    return { id: `p${++S.seq}`, spec: cleanSpec(spec), wide, seq: 0, data: null, result: null, el: null };
  }

  /* ------------------------------------------------------------------ the part --------------------------------- */
  async function setPart(sid) {
    if (!sid || sid === S.sid) return false;
    S.sid = sid;
    S.fields = null;
    S.recs = null;
    S.spreads = new Map();
    S.reading = true;
    restore(sid);
    renderList();
    const [fd, bd] = await Promise.all([call(fn.fields, sid), call(fn.builds, sid)]);
    if (S.sid !== sid) return true;
    S.fields = arr(fd, "fields");
    S.recs = arr(bd, "builds");
    S.reading = false;
    renderHead();
    S.plots.forEach((p) => { renderBar(p); load(p); });
    seed();
    renderEmpty();
    return true;
  }

  /* The plots a part opens on, each once: the spread of its newest mesh as soon as one is done, and the plots of what
     changed between its builds when there are two. A plot Opus or the person made counts as the choice (chosen), and
     one that was closed stays closed. */
  function seed() {
    if (!S.sid || !S.recs) return;
    const add = [];
    if (!S.first && meshed(S.recs).length) {
      S.first = true;
      if (!S.plots.some((p) => p.spec.kind === "histogram")) add.push({ kind: "histogram", checks: true });
    }
    const compare = S.seeded || !S.fields ? [] : starterSpecs(S.fields, S.recs);
    if (compare.length) S.seeded = true;
    if (!add.length && !compare.length) return;
    const fresh = (spec) => Object.assign(newPlot(spec), { fresh: true });
    S.plots = [...add.map(fresh), ...S.plots, ...compare.map(fresh)];
    save();
    renderList();
  }
  /* a plot asked for is the choice: no starter of its kind joins it */
  function chosen(spec) {
    S.first = true;
    if (spec.kind !== "histogram") S.seeded = true;
  }

  /* ------------------------------------------------------------------ the window ------------------------------- */
  function mount(el, ctx) {
    S.el = el;
    el.classList.add("wsp");
    S.sub = h("span", { class: "wsp-sub" });
    S.add = h("button", { type: "button", class: "wsp-add", hidden: true, onclick: addPlot }, "Add plot");
    S.head = h("div", { class: "wsp-head" }, h("h2", { class: "wsp-title" }, "Plot", S.sub), S.add);
    S.list = h("div", { class: "wsp-list" });
    S.empty = h("p", { class: "wsp-empty", hidden: true });
    S.tip = h("div", { class: "wsp-tip", role: "tooltip", hidden: true });
    el.replaceChildren(S.head, S.empty, S.list, S.tip);
    if (typeof ResizeObserver === "function") {
      S.ro = new ResizeObserver(() => {
        cancelAnimationFrame(S.raf);
        S.raf = requestAnimationFrame(() => {
          fillRows();
          S.plots.forEach((p) => { if (p.data && p.chart && p.chart.clientWidth !== p.drawnW) draw(p); });
        });
      });
      S.ro.observe(S.list);
    }
    const sid = (ctx && ctx.sid) || (currentPart() || {}).sid;
    if (sid) setPart(sid);
    else { renderHead(); renderEmpty(); }
  }

  async function show(args = {}, ctx) {
    const a = args || {};
    const sid = a.sid || (ctx && ctx.sid) || (currentPart() || {}).sid;
    if (sid && sid !== S.sid) await setPart(sid);
    const specs = specsOf(a);
    if (!specs.length && Array.isArray(a.builds)) {
      S.builds = ints(a.builds);
      // one build picked: its own plot, the spread of its elements
      if (S.builds.length === 1 && !S.plots.some((p) => p.spec.kind === "histogram" && !p.spec.builds.length)) {
        S.first = true;
        S.plots.unshift(Object.assign(newPlot({ kind: "histogram", checks: true }), { fresh: true }));
      }
      save();
      renderList();
      S.plots.forEach((p) => { renderBar(p); load(p); });
      return;
    }
    let first = null;
    specs.forEach((s) => {
      chosen(cleanSpec(s));
      const same = S.plots.find((p) => sameSpec(p.spec, s));
      if (same) {
        S.plots = [same, ...S.plots.filter((p) => p !== same)];
        first = first || same;
        return;
      }
      const p = newPlot(s);
      p.fresh = true;
      S.plots.unshift(p);
      first = first || p;
    });
    if (!specs.length) return;
    save();
    renderList();
    if (first && first.el && first.el.scrollIntoView) first.el.scrollIntoView({ block: "nearest" });
  }

  function unmount() {
    if (S.ro) S.ro.disconnect();
    S.ro = null;
    clearTimeout(S.refreshTimer);
    S.el = null;
  }

  /** Read every plot again (a build finished). Charts stay up while their numbers are read. */
  async function refresh() {
    if (!S.sid || !S.el) return;
    const sid = S.sid;
    const bd = await call(fn.builds, sid);
    if (sid !== S.sid) return;
    if (bd) S.recs = arr(bd, "builds");
    if (!S.fields) {
      S.fields = arr(await call(fn.fields, sid), "fields");
      S.plots.forEach(renderBar);
    }
    renderHead();
    S.plots.forEach((p) => { renderBar(p); load(p); });
    seed();
    renderEmpty();
  }
  function refreshSoon(ms = 800) {
    clearTimeout(S.refreshTimer);
    S.refreshTimer = setTimeout(refresh, ms);
  }

  /* ------------------------------------------------------------------ head, empty, list ----------------------- */
  function renderHead() {
    if (!S.el) return;
    const done = meshed(S.recs), n = S.builds.length;
    S.sub.textContent = n > 1 ? ` · ${n} builds ticked` : n ? ` · Build #${S.builds[0]}`
      : done.length > 1 ? ` · all ${done.length} builds` : done.length ? ` · Build #${done[0].number}` : "";
    S.add.hidden = !done.length;
  }

  function renderEmpty() {
    if (!S.el) return;
    let words = "";
    if (!S.plots.length && !S.reading) {
      words = S.recs && !meshed(S.recs).length ? WAITING
        : "No plots yet. Ask Opus in the chat, for example \u201cplot the element size\u201d, or add one.";
    }
    S.empty.textContent = words;
    S.empty.hidden = !words;
  }

  function renderList() {
    if (!S.el) return;
    renderHead();
    renderEmpty();
    const keep = new Set(S.plots.map((p) => p.id));
    [...S.list.children].forEach((c) => { if (!keep.has(c.dataset.id)) c.remove(); });
    S.plots.forEach((p, i) => {
      if (!p.el) {
        buildPlotEl(p);
        load(p);
      }
      const at = S.list.children[i];
      if (at !== p.el) S.list.insertBefore(p.el, at || null);
      if (p.fresh) {
        p.el.classList.add("is-new");
        p.fresh = false;
        setTimeout(() => p.el && p.el.classList.remove("is-new"), 400);
      }
    });
    fillRows();
  }

  /* A plot left alone at the end of a row stretches over the row's empty places, so the grid never shows a hole:
     three plots in two columns are two side by side and one across. */
  function fillRows() {
    if (!S.list) return;
    const cols = Math.max(1, getComputedStyle(S.list).gridTemplateColumns.split(" ").filter(Boolean).length);
    let pos = 0, last = null;
    const close = () => {
      if (last && pos) last.el.style.gridColumn = `span ${cols - pos + 1}`;
      pos = 0;
      last = null;
    };
    S.plots.forEach((p) => {
      if (!p.el) return;
      p.el.style.gridColumn = "";
      if (p.wide) { close(); return; }
      pos += 1;
      last = p;
      if (pos === cols) { pos = 0; last = null; }
    });
    close();
  }

  function addPlot() {
    if (S.builds.length === 1 || meshed(S.recs).length < 2 || !S.fields || S.fields.length < 2) {
      // one mesh: the next number measured on it that is not plotted yet
      const got = histBuilds({ spec: { builds: [] } }).ns.map((n) => S.spreads.get(n)).filter(Boolean);
      const shown = S.plots.filter((p) => p.spec.kind === "histogram").map((p) => measureOf(p.spec, got, S.fields));
      const next = measuresOf(got).find((m) => !shown.includes(m.measure));
      place({ kind: "histogram", measure: next ? next.measure : null, checks: true });
      return;
    }
    const set = S.fields.filter((f) => f.kind === "setting"), mea = S.fields.filter((f) => f.kind === "measure");
    const x = (set[0] || S.fields[0]).key;
    const y = (mea.find((f) => f.key !== x) || S.fields.find((f) => f.key !== x) || S.fields[0]).key;
    place({ kind: "scatter", x, y, checks: true });
  }
  function place(spec) {
    const p = newPlot(spec);
    chosen(p.spec);
    p.fresh = true;
    S.plots.push(p);
    save();
    renderList();
    if (p.el.scrollIntoView) p.el.scrollIntoView({ block: "nearest" });
  }

  /* ------------------------------------------------------------------ one plot -------------------------------- */
  function buildPlotEl(p) {
    p.bar = h("div", { class: "wsp-bar" });
    p.note = h("p", { class: "wsp-note", hidden: true });
    p.chart = h("div", { class: "wsp-chart" });
    p.more = h("p", { class: "wsp-more", hidden: true });
    p.el = h("article", { class: "wsp-plot", "data-id": p.id }, p.bar, p.note, p.chart, p.more);
    renderBar(p);
    sizeChart(p);
  }

  function sizeChart(p) {
    p.el.classList.toggle("is-wide", !!p.wide);
    fillRows();
    p.chart.style.height = `${chartHeight(p.chart.clientWidth || p.el.clientWidth, p.wide)}px`;
  }

  function fieldOptions(sel, value, { none = false } = {}) {
    const fields = S.fields || [];
    if (none) sel.append(h("option", { value: "" }, "None"));
    const groups = [["setting", "Settings"], ["measure", "Measured"]];
    const placed = new Set();
    groups.forEach(([kind, label]) => {
      const fs = fields.filter((f) => f.kind === kind);
      if (!fs.length) return;
      const g = h("optgroup", { label });
      fs.forEach((f) => { g.append(h("option", { value: f.key }, f.unit ? `${f.label} (${f.unit})` : f.label)); placed.add(f.key); });
      sel.append(g);
    });
    fields.filter((f) => !placed.has(f.key))
      .forEach((f) => sel.append(h("option", { value: f.key }, f.unit ? `${f.label} (${f.unit})` : f.label)));
    if (value && !fields.some((f) => f.key === value)) sel.append(h("option", { value }, `${keyWords(value)} (not measured)`));
    sel.value = value || "";
  }

  /* what a spread is of: only the numbers measured on the builds it is drawn of */
  function measurePick(p) {
    const ms = p.measures || [];
    const now = p.spec.measure || p.measure;
    const sel = h("select", { class: "wsp-sel wsp-measure", "data-key": "measure", "aria-label": "Measure" },
      ms.map((m) => h("option", { value: m.measure }, m.unit ? `${m.label} (${m.unit})` : m.label)));
    if (now && !ms.some((m) => m.measure === now)) sel.append(h("option", { value: now }, `${measureWords(now)} (not measured)`));
    sel.value = now || "";
    sel.addEventListener("change", () => {
      p.spec = cleanSpec({ ...p.spec, x: null, measure: sel.value || null });
      save();
      load(p);
    });
    return h("label", { class: "wsp-pick" }, h("span", { class: "wsp-k" }, "Measure"), sel);
  }

  function pick(p, key, label, opts) {
    const sel = h("select", { class: "wsp-sel", "data-key": key, "aria-label": label });
    if (key === "kind") {
      KINDS.forEach(([v, t]) => sel.append(h("option", { value: v }, t)));
      sel.value = p.spec.kind;
    } else fieldOptions(sel, p.spec[key], opts);
    sel.addEventListener("change", () => {
      p.spec = cleanSpec({ ...p.spec, [key]: sel.value || null });
      save();
      renderBar(p);
      load(p);
    });
    return h("label", { class: "wsp-pick" }, h("span", { class: "wsp-k" }, label), sel);
  }

  function tool(name, title, onclick) {
    return h("button", { type: "button", class: `wsp-tool wsp-${name}`, title, "aria-label": title, onclick,
                         html: ICON[name] });
  }

  function renderBar(p) {
    if (!p.bar) return;
    const sp = p.spec;
    const held = p.bar.contains(document.activeElement) && document.activeElement.dataset.key;
    const hist = sp.kind === "histogram";
    // (one mesh alone has nothing to be plotted against: its kind is not a choice)
    const picks = hist && meshed(S.recs).length < 2 ? [] : [pick(p, "kind", "Kind")];
    if (hist && p.measures && p.measures.length) picks.push(measurePick(p));
    if (S.fields && S.fields.length && sp.kind !== "histogram") {
      picks.push(pick(p, "y", "Y"));
      picks.push(pick(p, "x", "X", { none: sp.kind === "bar" }));
      picks.push(pick(p, "colour_by", "Colour by", { none: true }));
      if (sp.kind !== "bar") picks.push(pick(p, "lines_by", "Lines by", { none: true }));
    }
    const limited = !hist || ((p.data && p.data.hists) || []).some((x) => typeof x.hist.limit === "number");
    const checks = h("button", { type: "button", class: "wsp-checks", "aria-pressed": sp.checks ? "true" : "false",
                                 hidden: !limited,
                                 title: hist ? "Draw the limit" : "Draw the limits and ring the builds that fail them" },
                     "Checks");
    checks.addEventListener("click", () => {
      p.spec = cleanSpec({ ...p.spec, checks: !p.spec.checks });
      save();
      checks.setAttribute("aria-pressed", p.spec.checks ? "true" : "false");
      if (p.data && p.data.hists) sayHist(p);
      if (p.data) draw(p);
    });
    const tools = h("div", { class: "wsp-tools" }, checks,
      tool(p.wide ? "shrink" : "expand", p.wide ? "Make smaller" : "Expand", () => {
        p.wide = !p.wide;
        save();
        sizeChart(p);
        renderBar(p);
        if (p.data) draw(p);
      }),
      tool("copy", "Duplicate", () => {
        const q = newPlot(p.spec, p.wide);
        q.fresh = true;
        S.plots.splice(S.plots.indexOf(p) + 1, 0, q);
        save();
        renderList();
      }),
      tool("close", "Close", () => {
        S.plots = S.plots.filter((x) => x !== p);
        p.el.remove();
        p.el = null;
        save();
        hideTip();
        renderList();
      }));
    p.bar.replaceChildren(h("div", { class: "wsp-picks" }, picks), tools);
    const again = held ? p.bar.querySelector(`[data-key="${held}"]`) : null;
    if (again) again.focus();
  }

  /* `more`: the server's own line, why an older mesh has fewer numbers */
  function setNote(p, words, more) {
    p.note.textContent = words || "";
    p.note.hidden = !words;
    p.more.textContent = more || "";
    p.more.hidden = !more;
  }
  function sayHist(p) {
    setNote(p, spreadNote(p.data.hists, { checks: p.spec.checks, left: p.data.left }), p.data.more);
  }

  function message(p, words, retry) {
    p.data = null;
    p.result = null;
    p.chart.classList.remove("is-loading");
    p.chart.replaceChildren(h("div", { class: "wsp-msg" }, h("p", {}, words),
      retry ? h("button", { type: "button", class: "wsp-retry", onclick: () => load(p) }, "Try again") : null));
  }

  function usedBuilds(p) {
    return p.spec.builds.length ? p.spec.builds : S.builds;
  }

  /* the builds a spread is drawn of: the ones it names, the ticked ones, or the newest meshes; `left` are not drawn */
  function histBuilds(p) {
    const all = usedBuilds(p);
    if (all.length) return { ns: all.slice(0, HIST_MAX).sort((a, b) => a - b), left: Math.max(0, all.length - HIST_MAX) };
    return { ns: meshed(S.recs).slice(-HIST_NEWEST).map((b) => b.number), left: 0 };
  }

  /* one build's spreads, read once: a finished mesh does not change */
  async function spreadsOf(n) {
    const sid = S.sid;
    if (S.spreads.has(n)) return S.spreads.get(n);
    const got = await call(fn.spreads, sid, n);
    if (got && Array.isArray(got.measures) && got.measures.length && sid === S.sid) S.spreads.set(n, got);
    return got;
  }

  async function load(p) {
    if (!p.el) return;
    const my = ++p.seq;
    if (!p.data) {
      p.chart.classList.add("is-loading");
      p.chart.replaceChildren(h("div", { class: "wsp-skel", "aria-hidden": "true" }));
    }
    if (!S.sid) { message(p, "Open a part to plot its builds."); return; }
    const sp = p.spec;
    if (sp.kind === "histogram") {
      const { ns, left } = histBuilds(p);
      if (!ns.length) {
        if (S.reading) return;
        setNote(p, "");
        message(p, S.recs ? WAITING : "The builds could not be read just now.", !S.recs);
        return;
      }
      const got = await Promise.all(ns.map(spreadsOf));
      if (my !== p.seq || !p.el) return;
      const measure = measureOf(sp, got, S.fields);
      const hists = ns.map((n, i) => ({ build: n, hist: ((got[i] && got[i].measures) || []).find((m) => m.measure === measure) }))
        .filter((x) => x.hist && Array.isArray(x.hist.bins) && x.hist.bins.length);
      p.measures = measuresOf(got);
      p.measure = measure;
      const notes = got.filter((g) => g && g.note);
      if (!hists.length) {
        setNote(p, "");
        const whys = [...new Set(notes.map((g) => g.note))].join(" ");
        if (got.every((x) => x === null)) message(p, "The numbers for this plot could not be read just now.", true);
        else message(p, p.measures.length ? `${measureWords(measure)} was not measured on ${buildList(ns)}. ${whys}`.trim()
                                          : whys || `${buildList(ns)} ${ns.length === 1 ? "has" : "have"} nothing measured to plot.`);
        renderBar(p);
        return;
      }
      const more = notes.map((g) => (ns.length > 1 ? `#${g.build}: ${g.note}` : g.note));
      const wall = ns.length === 1 ? wallLine(hists[0].hist, (S.recs || []).find((b) => b.number === ns[0]), got[0].measures) : "";
      p.data = { hists, left, more: [wall, ...more].filter(Boolean).join(" ") };
      sayHist(p);
      renderBar(p);
      draw(p);
      return;
    }
    setNote(p, "");
    if (!sp.y || (sp.kind !== "bar" && !sp.x)) { message(p, "Pick a number for each axis above."); return; }
    const series = await call(fn.series, S.sid, { ...sp, builds: usedBuilds(p) });
    if (my !== p.seq || !p.el) return;
    if (!series || !Array.isArray(series.points)) {
      if (!p.data) message(p, "The numbers for this plot could not be read just now.", true);
      return;
    }
    const ok = series.points.filter((q) => typeof q.x === "number" && typeof q.y === "number"
                                         || (sp.kind === "bar" && typeof q.y === "number"));
    if (!ok.length) {
      const fy = fieldOf(S.fields, sp.y), fx = sp.x ? fieldOf(S.fields, sp.x) : null;
      message(p, fx ? `No build has both ${fy.label.toLowerCase()} and ${fx.label.toLowerCase()} yet.`
                    : `No build has ${fy.label.toLowerCase()} yet.`);
      return;
    }
    p.data = { series };
    draw(p);
  }

  function draw(p) {
    if (!p.el || !p.data) return;
    const width = p.chart.clientWidth || p.el.clientWidth || 600;
    const height = chartHeight(width, p.wide);
    p.drawnW = p.chart.clientWidth;
    p.chart.style.height = `${height}px`;
    p.chart.classList.remove("is-loading");
    p.result = drawChart(p.chart, {
      kind: p.spec.kind, spec: p.spec, series: p.data.series, hists: p.data.hists,
      fields: S.fields || [], width, height,
      onHover: (info, node) => showTip(info, node), onLeave: hideTip, onPick: openBuild,
    });
  }

  /* ------------------------------------------------------------------ hover and click ------------------------- */
  function showTip(info, node) {
    if (!S.el || !S.tip) return;
    const kids = [h("div", {}, info.words)];
    if (light && info.bar) kids.push(h("div", { class: "wsp-tip-do" }, "Click to see them on the mesh"));
    if (info.fails && info.fails.length) kids.push(h("div", { class: "wsp-tip-fail" }, `Fails: ${info.fails.join(", ")}`));
    S.tip.replaceChildren(...kids);
    S.tip.hidden = false;
    const r = node.getBoundingClientRect(), base = S.el.getBoundingClientRect();
    const tw = S.tip.offsetWidth, half = tw / 2;
    const cx = r.left + r.width / 2 - base.left + S.el.scrollLeft;
    const left = Math.max(half + 4, Math.min(base.width - half - 4, cx));
    S.tip.style.left = `${left}px`;
    S.tip.style.top = `${r.top - base.top + S.el.scrollTop - 8}px`;
  }
  function hideTip() {
    if (S.tip) S.tip.hidden = true;
  }
  function openBuild(n, info) {
    if (!Number.isInteger(n)) return;
    hideTip();
    setContext({ build: n });
    openWindow("viewer", { builds: [n] });
    if (light && info && info.bar) light(n, info.bar);
  }

  return {
    mount, show, unmount, refresh, refreshSoon,
    /** for tests and the frame's own checks: the plots and what each drew */
    get state() {
      return { sid: S.sid, builds: S.builds.slice(), plots: S.plots.map((p) => ({ id: p.id, spec: p.spec, wide: p.wide,
               points: p.result ? p.result.points : null })) };
    },
  };
}
