// Responsibility: The Pipeline view: the shown build's steps as boxes in the order a mesh is made (name, engine, the
//                 key settings with "N more", the checks, the outputs, and each box's time or "Reused"); a click on a
//                 box or a setting puts "About #N · <box> · <setting>" in the chat's chip; while a study runs, each box
//                 says how many of its builds are past it ("3 of 6 done"), from the study's pushes.
// Boundaries: read-only - it shows facts and has no inputs; a change is typed in the chat. Data only through the
//             injected api; the chip only through the injected setContext.
import { BOXES, BOX_WORKER_STEP, placeBuild, studyCounts } from "./boxes.js";

export const KEY_SETTINGS = 3;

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
const arr = (d, key) => (Array.isArray(d) ? d : d && Array.isArray(d[key]) ? d[key] : null);
async function call(fn, ...a) {
  if (typeof fn !== "function") return null;
  try { return (await fn(...a)) ?? null; } catch { return null; }
}

const strip = (s) => (s.includes(".") ? s.replace(/0+$/, "").replace(/\.$/, "") : s);
/** "3.4 M", "870 k", "4", "1.2", "0.012" */
export function num(v) {
  const x = Number(v);
  if (typeof v !== "number" || !isFinite(x)) return v === null || v === undefined ? "" : String(v);
  const a = Math.abs(x);
  if (a >= 1e6) return `${strip((x / 1e6).toFixed(a >= 1e7 ? 0 : 1))} M`;
  if (a >= 1e4) return `${strip((x / 1e3).toFixed(a >= 1e5 ? 0 : 1))} k`;
  if (a >= 100) return Math.round(x).toLocaleString("en-US");
  if (a >= 1 || a === 0) return strip(x.toPrecision(3));
  return strip(x.toPrecision(2));
}
/** "48 s", "2 min 10 s", "6 min 02 s", "1 h 4 min" */
export function stepTime(seconds) {
  const t = Math.round(Number(seconds) || 0);
  if (!(t > 0)) return "";
  if (t < 60) return `${t} s`;
  const hh = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), s = t % 60;
  if (hh) return `${hh} h${m ? ` ${m} min` : ""}`;
  return `${m} min${s ? ` ${String(s).padStart(2, "0")} s` : ""}`;
}
const OP = { "<=": "\u2264", ">=": "\u2265", "<": "<", ">": ">", "==": "=" };
const ENGINE = { hexcore: "hex core", bodyfit: "hex core", gmsh: "tets", gmsh_fea: "tets", ftetwild: "tets",
                 netgen: "tets with layers", cfmesh: "hex-dominant", snappy: "hex-dominant",
                 snappyhexmesh: "hex-dominant", polydual: "poly", poly: "poly", shell: "shell" };
const STATUS_ROLE = { passed: "ok", notes: "warn", not_delivered: "bad", building: "busy", stopped: "idle" };
const STATUS_WORDS = { passed: "Passed", notes: "Passed with notes", not_delivered: "Not delivered",
                       building: "Building", stopped: "Stopped" };

function keyWords(key) {
  const t = String(key || "").replace(/_(mm|m|s|pct|deg)$/, "").replace(/_/g, " ").trim();
  return t ? t.charAt(0).toUpperCase() + t.slice(1) : "";
}
function fieldOf(fields, key) {
  return (fields || []).find((f) => f && f.key === key) || { key, label: keyWords(key), unit: "" };
}
function settingWords(field, value) {
  const l = String(field.label || "");
  const label = /^[A-Z][a-z]/.test(l) ? l.charAt(0).toLowerCase() + l.slice(1) : l;
  const v = num(value);
  const unit = field.unit ? (field.unit === "%" ? " %" : ` ${field.unit}`) : "";
  return `${label} ${v}${v && typeof value === "number" ? unit : ""}`.trim();
}

export function createPipelineView(deps) {
  const { api = {}, setContext = () => {}, getContext = () => ({}), currentPart = () => ({}) } = deps || {};
  const fn = {
    build: api.getBuild, builds: api.listBuilds, fields: api.fields || api.listFields,
    outputs: api.buildOutputs || api.listOutputs, studies: api.listStudies, study: api.getStudy,
  };
  const S = { el: null, sid: null, n: null, build: null, fields: null, outputs: [], study: null, seq: 0,
              open: new Set(), state: "idle", timer: 0 };
  let head, sub, status, studyLine, flow, empty;

  /* ------------------------------------------------------------------ window hooks ---------------------------- */
  function mount(el, ctx) {
    S.el = el;
    el.classList.add("wpl");
    sub = h("span", { class: "wpl-sub" });
    status = h("span", { class: "wpl-status", hidden: true });
    head = h("div", { class: "wpl-head" }, h("h2", { class: "wpl-title" }, "Pipeline", sub), status);
    studyLine = h("p", { class: "wpl-study", hidden: true, "aria-live": "polite" });
    empty = h("div", { class: "wpl-empty", hidden: true });
    flow = h("div", { class: "wpl-flow", role: "list", "aria-label": "Steps of the build" });
    el.replaceChildren(head, studyLine, empty, flow);
    const sid = (ctx && ctx.sid) || (currentPart() || {}).sid;
    const n = (getContext() || {}).build ?? (currentPart() || {}).build;
    open(sid, Number.isInteger(n) ? n : null);
  }

  function show(args = {}, ctx) {
    const a = args || {};
    const sid = a.sid || (ctx && ctx.sid) || (currentPart() || {}).sid;
    const n0 = Array.isArray(a.builds) && a.builds.length ? Number(a.builds[0]) : Number(a.build);
    const n = Number.isInteger(n0) ? n0 : null;
    if (sid !== S.sid || (n !== null && n !== S.n)) open(sid, n);
  }

  function unmount() {
    clearTimeout(S.timer);
    S.el = null;
  }

  /** The chip changed: follow the build it names; mark the setting it names. */
  function onContext(ctx) {
    if (!S.el) return;
    const n = ctx && Number.isInteger(ctx.build) ? ctx.build : null;
    if (n !== null && n !== S.n) { open(S.sid, n); return; }
    markChosen();
  }

  function onStudy(study) {
    if (!study || !study.id) return;
    S.study = study;
    renderStudy();
  }

  function onWorker(msg) {
    const w = msg && msg.worker;
    if (!w) return;
    if (!S.study || (msg.study_id && S.study.id !== msg.study_id)) {
      S.study = { id: msg.study_id, name: "", status: "running", rounds: [{ n: 1, workers: [] }] };
    }
    const rounds = Array.isArray(S.study.rounds) && S.study.rounds.length ? S.study.rounds : [{ n: 1, workers: [] }];
    let placed = false;
    S.study = { ...S.study, rounds: rounds.map((r) => ({ ...r, workers: (r.workers || []).map((x) => {
      if (x && x.build === w.build) { placed = true; return { ...x, ...w }; }
      return x;
    }) })) };
    if (!placed) {
      const last = S.study.rounds[S.study.rounds.length - 1];
      last.workers = [...(last.workers || []), w];
    }
    renderStudy();
    if ((w.state === "done" || w.state === "failed") && w.build === S.n) refreshSoon();
  }

  function refreshSoon(ms = 800) {
    clearTimeout(S.timer);
    S.timer = setTimeout(() => open(S.sid, S.n, { quiet: true }), ms);
  }

  /* ------------------------------------------------------------------ data ------------------------------------ */
  async function open(sid, n, { quiet = false } = {}) {
    if (!S.el) return;
    const my = ++S.seq;
    if (sid !== S.sid) { S.study = null; S.fields = null; S.open.clear(); }
    S.sid = sid || null;
    if (!S.sid) { S.n = null; S.build = null; setEmpty("Open a part to see how its builds are made."); return; }
    if (!quiet) loading(n);
    const needFields = !S.fields;
    const [fd, list, studies] = await Promise.all([
      needFields ? call(fn.fields, S.sid) : null,
      n === null ? call(fn.builds, S.sid) : null,
      S.study ? null : call(fn.studies, S.sid),
    ]);
    if (my !== S.seq || !S.el) return;
    if (needFields) S.fields = arr(fd, "fields") || null;
    if (!S.study) {
      const running = (arr(studies, "studies") || []).find((s) => s && s.status === "running");
      if (running) {
        const full = running.rounds ? running : await call(fn.study, S.sid, running.id);
        if (my !== S.seq || !S.el) return;
        S.study = full || running;
      }
    }
    if (n === null) {
      const builds = arr(list, "builds");
      if (builds === null && !S.study) { error("The builds of this part could not be read just now."); return; }
      const nums = (builds || []).map((b) => b && b.number).filter(Number.isInteger);
      n = nums.length ? Math.max(...nums) : null;
    }
    if (n === null) {
      S.n = null;
      S.build = null;
      if (S.study) { render(); return; }
      setEmpty("No build yet. Its steps show here once Opus starts the first one.");
      return;
    }
    const b = await call(fn.build, S.sid, n);
    if (my !== S.seq || !S.el) return;
    if (!b) { S.n = n; error(`Build #${n} could not be read just now.`); return; }
    if (n !== S.n) S.open.clear();
    S.n = n;
    S.build = b;
    const outs = b.status === "passed" || b.status === "notes" ? await call(fn.outputs, S.sid, n) : null;
    if (my !== S.seq || !S.el) return;
    S.outputs = arr(outs, "outputs") || [];
    render();
  }

  /* ------------------------------------------------------------------ drawing --------------------------------- */
  function setHead() {
    sub.textContent = S.n !== null && S.n !== undefined ? ` \u00b7 Build #${S.n}` : S.study ? " \u00b7 Study" : "";
    const st = S.build && S.build.status;
    status.hidden = !st;
    if (st) {
      status.textContent = S.build.status_words || STATUS_WORDS[st] || "";
      status.dataset.role = STATUS_ROLE[st] || "idle";
    }
  }

  function setEmpty(words) {
    S.state = "empty";
    setHead();
    flow.replaceChildren();
    flow.classList.remove("is-loading");
    empty.replaceChildren(h("p", {}, words));
    empty.hidden = false;
    renderStudy();
  }

  function error(words) {
    S.state = "error";
    setHead();
    flow.replaceChildren();
    flow.classList.remove("is-loading");
    empty.replaceChildren(h("p", {}, words),
      h("button", { type: "button", class: "wpl-retry", onclick: () => open(S.sid, S.n) }, "Try again"));
    empty.hidden = false;
  }

  function loading(n) {
    S.state = "loading";
    sub.textContent = Number.isInteger(n) ? ` \u00b7 Build #${n}` : sub.textContent;
    empty.hidden = true;
    flow.classList.add("is-loading");
    const ghosts = [];
    for (let i = 0; i < 5; i++) {
      if (i) ghosts.push(h("span", { class: "wpl-arrow", "aria-hidden": "true" }));
      ghosts.push(h("div", { class: "wpl-box wpl-ghost", "aria-hidden": "true" }));
    }
    flow.replaceChildren(...ghosts);
  }

  function chip(text, ctx, cls) {
    const b = h("button", { type: "button", class: cls, title: text, "aria-pressed": "false",
                            "data-step": ctx.step, "data-input": ctx.input || "" }, text);
    b.addEventListener("click", () => {
      setContext(ctx.input ? { build: S.n, step: ctx.step, input: ctx.input } : { build: S.n, step: ctx.step });
      markChosen({ build: S.n, step: ctx.step, input: ctx.input || null });
    });
    return b;
  }

  function boxEl(box) {
    const ctxStep = { step: box.name };
    const kids = [chip(box.name, ctxStep, "wpl-name")];
    if (box.engine) kids.push(h("p", { class: "wpl-engine" }, ENGINE[String(box.engine).toLowerCase()] || keyWords(box.engine).toLowerCase()));
    const settings = box.settings.map((s) => {
      const f = fieldOf(S.fields, s.key);
      return h("li", {}, chip(settingWords(f, s.value), { step: box.name, input: s.key }, "wpl-set"));
    });
    const checks = box.checks.map((c) => {
      const lim = c.op && c.limit !== undefined && c.limit !== null ? ` ${OP[c.op] || c.op} ${num(c.limit)}` : "";
      const word = c.result === "failed" ? "failed" : c.result === "not_measured" ? "not measured" : "";
      const li = h("li", { class: `wpl-check is-${c.result || "passed"}` },
        chip(`${c.name}${lim}`, { step: box.name, input: c.field || null }, "wpl-set"),
        word ? h("span", { class: "wpl-word" }, word) : null);
      return li;
    });
    const outs = box.outputs.map((o) => h("li", { class: "wpl-out", title: o.label }, o.label));
    const lines = [...settings, ...checks, ...outs];
    const open = S.open.has(box.id);
    const shown = open ? lines : lines.slice(0, KEY_SETTINGS);
    if (shown.length) kids.push(h("ul", { class: "wpl-lines" }, shown));
    if (lines.length > KEY_SETTINGS) {
      const more = h("button", { type: "button", class: "wpl-more", "aria-expanded": open ? "true" : "false" },
        open ? "Fewer" : `${lines.length - KEY_SETTINGS} more`);
      more.addEventListener("click", () => {
        if (S.open.has(box.id)) S.open.delete(box.id); else S.open.add(box.id);
        render();
      });
      kids.push(more);
    }
    kids.push(h("p", { class: "wpl-count", hidden: true, "data-box": box.id }));
    const time = box.reused ? "Reused" : stepTime(box.seconds);
    const tip = box.steps.map((s) => `${s.name}: ${s.reused ? "reused" : stepTime(s.seconds) || "no time recorded"}`)
      .join("\n");
    kids.push(h("p", { class: `wpl-time${box.reused ? " is-reused" : ""}`, title: tip || null }, time));
    return h("section", { class: "wpl-box", role: "listitem", "data-box": box.id, "aria-label": box.name }, kids);
  }

  function render() {
    if (!S.el) return;
    S.state = "ready";
    setHead();
    flow.classList.remove("is-loading");
    let boxes = S.build ? placeBuild(S.build, { fields: S.fields || [], outputs: S.outputs }) : [];
    if (!boxes.length && S.study) {
      // a study with no build shown yet: the steps every build goes through, with their counts only
      boxes = BOXES.filter((b) => b.id in BOX_WORKER_STEP || b.id === "export")
        .map((b) => ({ ...b, steps: [], settings: [], checks: [], outputs: [], seconds: 0, reused: false }));
    }
    if (!boxes.length) {
      empty.replaceChildren(h("p", {}, `Build #${S.n} has no steps recorded yet.`));
      empty.hidden = false;
      flow.replaceChildren();
      renderStudy();
      return;
    }
    empty.hidden = true;
    const kids = [];
    boxes.forEach((b, i) => {
      if (i) kids.push(h("span", { class: "wpl-arrow", "aria-hidden": "true" }));
      kids.push(boxEl(b));
    });
    flow.replaceChildren(...kids);
    markChosen();
    renderStudy();
  }

  function markChosen(c) {
    if (!flow) return;
    const ctx = c || getContext() || {};
    flow.querySelectorAll("button[data-step]").forEach((b) => {
      const on = ctx.build === S.n && ctx.step === b.dataset.step
        && (ctx.input || "") === (b.dataset.input || "");
      b.setAttribute("aria-pressed", on ? "true" : "false");
    });
  }

  function renderStudy() {
    if (!S.el) return;
    const st = S.study;
    const live = st && (st.status === "running" || st.status === "waiting_proceed" || !st.status);
    const counts = live ? studyCounts(st) : null;
    if (!counts || !counts.of) {
      studyLine.hidden = true;
      flow && flow.querySelectorAll(".wpl-count").forEach((p) => { p.hidden = true; });
      return;
    }
    const name = st.name ? ` \u00b7 ${st.name}` : "";
    studyLine.textContent = `Study${name} \u00b7 ${counts.done} of ${counts.of} done`
      + (counts.failed ? ` \u00b7 ${counts.failed} failed` : "");
    studyLine.hidden = false;
    flow.querySelectorAll(".wpl-count").forEach((p) => {
      const id = p.dataset.box;
      if (!(id in counts.perBox)) { p.hidden = true; return; }
      let t = `${counts.perBox[id]} of ${counts.of} done`;
      if (id === "quality" && counts.judged) t += ` \u00b7 checks pass on ${counts.pass} of ${counts.judged}`;
      p.textContent = t;
      p.hidden = false;
    });
  }

  return {
    mount, show, unmount, onContext, onStudy, onWorker, refreshSoon,
    get state() { return { sid: S.sid, build: S.n, status: S.state, study: S.study }; },
  };
}
