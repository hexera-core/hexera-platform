// Responsibility: The Plot window: a list of plots of the part's builds, each with its kind and axes picked from the
//                 part's fields, kept per part across reloads; Add plot, expand, duplicate and close; hover says a build's
//                 numbers and a click shows that build (Viewer + "About #N"). Every state is drawn: empty, loading, error.
// Boundaries: data only through the injected api (the workspace api module: fields, series, histogram, listBuilds);
//             the frame only through the injected openWindow / setContext / currentPart. Opus decides what to plot,
//             through a `view` push, and a person may change a plot's picks here; a part nobody has plotted yet
//             starts, once, with the plots of what changed between its builds (starters.js).
import { drawChart } from "./chart.js";
import { finishedCount, starterSpecs } from "./starters.js";
import { buildList, fieldOf, keyWords, measureWords, nounOf } from "./format.js";

export const KINDS = [["scatter", "Scatter"], ["line", "Line"], ["histogram", "Histogram"], ["bar", "Bar"]];
export const HIST_MAX = 4;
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
  const { api = {}, openWindow = () => {}, setContext = () => {}, currentPart = () => ({}) } = deps || {};
  const storage = deps && "storage" in deps ? deps.storage : globalThis.localStorage;
  const fn = {
    fields: api.fields || api.listFields,
    series: api.series || api.getSeries,
    histogram: api.histogram || api.getHistogram,
    builds: api.listBuilds,
  };
  const S = { el: null, sid: null, builds: [], plots: [], fields: null, recs: null, seq: 0, list: null, head: null,
              sub: null, add: null, empty: null, tip: null, ro: null, refreshTimer: 0, seeded: false };

  /* ------------------------------------------------------------------ persistence ------------------------------ */
  function save() {
    if (!S.sid || !storage) return;
    try {
      storage.setItem(storeKey(S.sid), JSON.stringify({
        plots: S.plots.map((p) => ({ spec: p.spec, wide: !!p.wide })), builds: S.builds, seeded: S.seeded }));
    } catch { /* a full or blocked store keeps the plots for this visit only */ }
  }
  function restore(sid) {
    let d = null;
    try { d = JSON.parse((storage && storage.getItem(storeKey(sid))) || "null"); } catch { d = null; }
    S.builds = ints(d && d.builds);
    S.seeded = !!(d && d.seeded);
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
    restore(sid);
    renderList();
    const [fd, bd] = await Promise.all([call(fn.fields, sid), call(fn.builds, sid)]);
    if (S.sid !== sid) return true;
    S.fields = arr(fd, "fields");
    S.recs = arr(bd, "builds");
    renderHead();
    S.plots.forEach((p) => { renderBar(p); load(p); });
    seed();
    renderEmpty();
    return true;
  }

  /* A part nobody has plotted yet starts with the plots of what changed between its builds - once: a plot Opus or the
     person made counts as the choice, and starters that were closed stay closed. */
  function seed() {
    if (S.seeded || !S.sid || !S.fields || !S.recs) return;
    if (S.plots.length) { S.seeded = true; save(); return; }
    const specs = starterSpecs(S.fields, S.recs);
    if (!specs.length) return;
    S.plots = specs.map((s) => Object.assign(newPlot(s), { fresh: true }));
    S.seeded = true;
    save();
    renderList();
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
      save();
      renderHead();
      S.plots.forEach((p) => load(p));
      return;
    }
    let first = null;
    specs.forEach((s) => {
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
    S.plots.forEach((p) => load(p));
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
    const n = S.builds.length;
    S.sub.textContent = n ? ` · ${n} build${n === 1 ? "" : "s"} ticked`
      : S.recs && S.recs.length ? ` · all ${S.recs.length} build${S.recs.length === 1 ? "" : "s"}` : "";
    S.add.hidden = !(S.fields && S.fields.length);
  }

  function renderEmpty() {
    if (!S.el) return;
    let words = "";
    if (!S.plots.length) {
      words = S.recs && S.recs.length === 0
        ? "No builds yet. Plots fill in as builds finish."
        : S.recs && !S.seeded && finishedCount(S.recs) < 2
          ? "Plots start on their own once two builds have finished."
        : "No plots yet. Ask Opus in the chat, for example \u201cplot worst shape against base size\u201d"
          + (S.fields && S.fields.length ? ", or add one." : ".");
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
    if (!S.fields || !S.fields.length) return;
    const set = S.fields.filter((f) => f.kind === "setting"), mea = S.fields.filter((f) => f.kind === "measure");
    const x = (set[0] || S.fields[0]).key;
    const y = (mea.find((f) => f.key !== x) || S.fields.find((f) => f.key !== x) || S.fields[0]).key;
    const p = newPlot({ kind: "scatter", x, y, checks: true });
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
    p.el = h("article", { class: "wsp-plot", "data-id": p.id }, p.bar, p.note, p.chart);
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
    const picks = [pick(p, "kind", "Kind")];
    if (S.fields && S.fields.length && sp.kind !== "histogram") {
      picks.push(pick(p, "y", "Y"));
      picks.push(pick(p, "x", "X", { none: sp.kind === "bar" }));
      picks.push(pick(p, "colour_by", "Colour by", { none: true }));
      if (sp.kind !== "bar") picks.push(pick(p, "lines_by", "Lines by", { none: true }));
    }
    const checks = h("button", { type: "button", class: "wsp-checks", "aria-pressed": sp.checks ? "true" : "false",
                                 title: "Draw the limits and ring the builds that fail them" }, "Checks");
    checks.addEventListener("click", () => {
      p.spec = cleanSpec({ ...p.spec, checks: !p.spec.checks });
      save();
      checks.setAttribute("aria-pressed", p.spec.checks ? "true" : "false");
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
  }

  function setNote(p, words) {
    p.note.textContent = words || "";
    p.note.hidden = !words;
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

  function histBuilds(p) {
    let ns = usedBuilds(p);
    if (!ns.length && S.recs) {
      const done = S.recs.filter((b) => b && b.status !== "building" && Number.isInteger(b.number))
        .map((b) => b.number).sort((a, b) => b - a);
      ns = done.slice(0, 1);
    }
    return ns;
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
      const all = histBuilds(p);
      const ns = all.slice(0, HIST_MAX);
      if (!ns.length) { setNote(p, ""); message(p, "No finished build to draw yet."); return; }
      const measure = sp.measure || (sp.x && S.fields && !S.fields.some((f) => f.key === sp.x) ? sp.x : "scaled_jacobian");
      const got = await Promise.all(ns.map((n) => call(fn.histogram, S.sid, n, measure)));
      if (my !== p.seq || !p.el) return;
      const hists = ns.map((n, i) => ({ build: n, hist: got[i] }))
        .filter((x) => x.hist && Array.isArray(x.hist.bins) && x.hist.bins.length);
      let note = `${measureWords(measure)} \u00b7 ${buildList(hists.map((x) => x.build))}`;
      if (all.length > ns.length) note += ` \u00b7 the first ${ns.length} of ${all.length} builds`;
      setNote(p, hists.length ? note : "");
      if (!hists.length) {
        if (got.every((x) => x === null)) message(p, "The spread could not be read just now.", true);
        else message(p, `${buildList(ns)} ${ns.length === 1 ? "has" : "have"} no spread recorded for this measure.`);
        return;
      }
      const rec = (S.recs || []).find((b) => b.number === hists[0].build);
      p.data = { hists, noun: nounOf(rec && rec.engine) };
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
      kind: p.spec.kind, spec: p.spec, series: p.data.series, hists: p.data.hists, noun: p.data.noun,
      fields: S.fields || [], width, height,
      onHover: (info, node) => showTip(info, node), onLeave: hideTip, onPick: openBuild,
    });
  }

  /* ------------------------------------------------------------------ hover and click ------------------------- */
  function showTip(info, node) {
    if (!S.el || !S.tip) return;
    const kids = [h("div", {}, info.words)];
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
  function openBuild(n) {
    if (!Number.isInteger(n)) return;
    hideTip();
    setContext({ build: n });
    openWindow("viewer", { builds: [n] });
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
