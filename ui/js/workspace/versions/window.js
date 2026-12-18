// Responsibility: The Versions window: the part's versions grouped by name (a family set as one group with its
//                 coarse / medium / fine table), the newest marked Latest; one version's facts, the changes from the
//                 one it follows (or any other of its group), the bundle download and Delete with a confirm.
// Boundaries: reads and writes only through the API functions it is given; every number is the record's. Delete
//             removes the version, never the build.
import { ageWords, countWords, esc, fieldInfo, named, valueWords } from "../studies/words.js";
import { versionTitle } from "./cards.js";

const ROLE_ORDER = { coarse: 0, medium: 1, fine: 2 };

/** "212 MB", "1.4 GB", "640 kB" */
export function bytesWords(n) {
  const v = Number(n);
  if (!(v > 0)) return "";
  if (v >= 1e9) return `${Number((v / 1e9).toPrecision(2))} GB`;
  if (v >= 1e6) return `${Math.round(v / 1e6)} MB`;
  return `${Math.max(1, Math.round(v / 1e3))} kB`;
}

/** Versions in groups: one per family set, then one per name; newest group first, newest version first. */
export function groupVersions(list) {
  const groups = new Map();
  for (const v of list || []) {
    if (!v || !v.id || v.deleted_at) continue;
    const fam = v.family && v.family.set;
    const key = fam ? `set:${fam}` : `name:${v.name || ""}`;
    if (!groups.has(key)) groups.set(key, { key, name: fam || v.name || "", family: !!fam, versions: [] });
    groups.get(key).versions.push(v);
  }
  const t = (v) => Date.parse(v.created_at || "") || 0;
  const out = [...groups.values()];
  for (const g of out) {
    g.versions.sort((a, b) => g.family
      ? (ROLE_ORDER[a.family.role] ?? 9) - (ROLE_ORDER[b.family.role] ?? 9)
      : t(b) - t(a) || cmpNumber(b.number, a.number));
    g.newest = Math.max(...g.versions.map(t));
  }
  out.sort((a, b) => b.newest - a.newest);
  return out;
}
const cmpNumber = (a, b) => {
  const pa = String(a || "").split(".").map(Number), pb = String(b || "").split(".").map(Number);
  for (let i = 0; i < Math.max(pa.length, pb.length); i++) if ((pa[i] || 0) !== (pb[i] || 0)) return (pa[i] || 0) - (pb[i] || 0);
  return 0;
};

const roleWords = (r) => ({ coarse: "Coarse", medium: "Medium", fine: "Fine" }[r] || r || "");

/** The family table of a set: one row per member, a column per key number they carry. */
export function familyTableHtml(group, fields, selected) {
  const keys = [];
  for (const v of group.versions) for (const k of Object.keys(v.key_numbers || {})) if (!keys.includes(k)) keys.push(k);
  const cols = keys.slice(0, 4);
  const head = `<tr><th>Mesh</th>${cols.map((k) => {
    const fi = fieldInfo(k, fields);
    return `<th>${esc(fi.label)}${fi.unit ? ` (${esc(fi.unit)})` : ""}</th>`;
  }).join("")}</tr>`;
  const body = group.versions.map((v) => `<tr class="ws-vrow${v.id === selected ? " ws-on" : ""}" data-version="${esc(v.id)}"
      tabindex="0" role="button"><td>${esc(roleWords(v.family.role))}</td>${cols.map((k) => {
      const n = (v.key_numbers || {})[k];
      const said = n === undefined ? "" : valueWords(k, n, fields);
      const fi = fieldInfo(k, fields);
      return `<td>${esc(fi.unit && said.endsWith(` ${fi.unit}`) ? said.slice(0, -fi.unit.length - 1) : said)}</td>`;
    }).join("")}</tr>`).join("");
  return `<table class="ws-table ws-famtable"><thead>${head}</thead><tbody>${body}</tbody></table>`;
}

/** The list column. */
export function listHtml(groups, selected, fields, now = Date.now()) {
  return groups.map((g) => {
    const head = `<div class="ws-vgroup-h"><span class="ws-vgroup-n" title="${esc(g.name)}">${esc(g.name)}</span>`
      + `<span class="ws-vgroup-c">${g.versions.length}</span></div>`;
    if (g.family) return `<section class="ws-vgroup ws-vfamily">${head}${familyTableHtml(g, fields, selected)}</section>`;
    const rows = g.versions.map((v) => `<li><button type="button" class="ws-vrow${v.id === selected ? " ws-on" : ""}"
        data-version="${esc(v.id)}" title="${esc(versionTitle(v))}">
        <span class="ws-vnum">v${esc(v.number)}</span>${v.latest ? `<span class="ws-latest">Latest</span>` : "<span></span>"}
        <span class="ws-vage">${esc(ageWords(v.created_at, now))}</span></button></li>`).join("");
    return `<section class="ws-vgroup">${head}<ul class="ws-vlist">${rows}</ul></section>`;
  }).join("");
}

/** The detail column's HTML for one version (the diff fills in after). */
export function detailHtml(v, group, fields, now = Date.now()) {
  const by = [v.build !== undefined && v.build !== null ? `From build #${v.build}` : "", v.created_by || "",
    v.created_at ? `${ageWords(v.created_at, now)} ago`.replace(/^now ago$/, "just now") : ""].filter(Boolean).join(" · ");
  const keys = Object.entries(v.key_numbers || {}).map(([k, n]) => named(k, n, fields)).filter(Boolean);
  const files = (v.bundle && v.bundle.files) || [];
  const others = group ? group.versions.filter((o) => o.id !== v.id) : [];
  const follows = others.find((o) => o.id === v.follows);
  const pick = others.length ? `<select class="ws-vfrom" aria-label="Changes from">${others.map((o) =>
    `<option value="${esc(o.id)}"${o.id === (follows || others[0]).id ? " selected" : ""}>${esc(group.family
      ? roleWords(o.family.role) : `v${o.number}`)}</option>`).join("")}</select>` : "";
  const size = bytesWords(v.bundle && v.bundle.bytes);
  return `<div class="ws-vdetail" data-version="${esc(v.id)}">
    <div class="ws-vtitle"><span title="${esc(versionTitle(v))}">${esc(versionTitle(v))}</span>`
    + `${v.family ? `<span class="ws-vrole">${esc(roleWords(v.family.role))}</span>` : ""}`
    + `${v.latest ? `<span class="ws-latest">Latest</span>` : ""}</div>
    ${by ? `<div class="ws-vby">${esc(by)}</div>` : ""}
    ${v.note ? `<p class="ws-vnote">${esc(v.note)}</p>` : ""}
    <dl class="ws-vfacts">
      ${keys.length ? `<div><dt>Key numbers</dt><dd>${esc(keys.join(" · "))}</dd></div>` : ""}
      ${files.length ? `<div><dt>Bundle</dt><dd>${esc(files.join(" · "))}</dd></div>` : ""}
    </dl>
    <div class="ws-vdiff">${pick ? `<div class="ws-vdiff-h"><span>Changes from</span>${pick}</div>
      <div class="ws-vdiff-rows"><div class="ws-skel ws-skel-row"></div><div class="ws-skel ws-skel-row"></div></div>`
      : `<div class="ws-quiet">The first ${esc(v.name || "")} version: nothing to compare with yet.</div>`}</div>
    <div class="ws-vactions">
      <button type="button" class="ws-vdl">Download bundle${size ? ` · ${esc(size)}` : ""}</button>
      <span class="ws-vmsg" role="status"></span>
      <button type="button" class="ws-vdel">Delete</button>
    </div>
    <div class="ws-vconfirm" hidden>
      <span>Delete ${esc(versionTitle(v))}? Build #${esc(v.build)} stays.</span>
      <button type="button" class="ws-vdel-yes">Delete version</button>
      <button type="button" class="ws-vdel-no">Keep</button>
    </div>
  </div>`;
}

/** The diff rows (settings, then numbers). */
export function diffHtml(diff, fields) {
  if (!diff) return `<div class="ws-quiet">The changes could not be read just now.</div>`;
  const rows = [...(diff.settings || []), ...(diff.numbers || [])];
  if (!rows.length) return `<div class="ws-quiet">No settings or numbers changed.</div>`;
  return rows.map((r) => {
    const fi = fieldInfo(r.field, fields);
    const a = valueWords(r.field, r.old, fields), b = valueWords(r.field, r.new, fields);
    return `<div class="ws-vdrow"><span class="ws-k" title="${esc(fi.label)}">${esc(fi.label)}</span>`
      + `<span class="ws-v">${esc(a || "none")} → ${esc(b || "none")}</span></div>`;
  }).join("");
}

/** Mount the window. deps: { api: {listVersions, getVersion, versionDiff, versionBundle, deleteVersion}, sid(),
 *  fields(), download(url) }. Returns { show(args), refresh() }. */
export function mountVersionsWindow(el, deps) {
  el.classList.add("ws-versions-host");
  el.innerHTML = `<div class="ws-versions"><div class="ws-vcol" role="navigation" aria-label="Versions"></div>`
    + `<div class="ws-vmain"></div></div>`;
  const col = el.querySelector(".ws-vcol"), main = el.querySelector(".ws-vmain");
  let versions = null, selected = null, seq = 0;
  const gone = new Set();   // deleted here: kept out even if a list read races the delete

  const groups = () => groupVersions(versions || []);
  const find = (id) => (versions || []).find((v) => v.id === id) || null;
  const groupOf = (id) => groups().find((g) => g.versions.some((v) => v.id === id)) || null;

  function loading() {
    col.innerHTML = `<div class="ws-vgroup"><div class="ws-skel ws-skel-h"></div>${'<div class="ws-skel ws-skel-row"></div>'.repeat(4)}</div>`;
    main.innerHTML = `<div class="ws-skel ws-skel-title"></div>${'<div class="ws-skel ws-skel-row"></div>'.repeat(5)}`;
  }

  async function refresh(want) {
    const my = ++seq;
    if (!versions) loading();
    let got = null;
    try { got = await deps.api.listVersions(deps.sid()); } catch { got = null; }
    if (my !== seq) return;
    const list = Array.isArray(got) ? got : (got && Array.isArray(got.versions) ? got.versions : null);
    if (!list) {
      versions = null;
      el.querySelector(".ws-versions").classList.add("ws-vstate");
      col.innerHTML = "";
      main.innerHTML = `<div class="ws-vempty"><p>Versions could not be read just now.</p>`
        + `<button type="button" class="ws-vretry">Try again</button></div>`;
      main.querySelector(".ws-vretry").addEventListener("click", () => refresh(want));
      return;
    }
    versions = list.filter((v) => v && !v.deleted_at && !gone.has(v.id));
    if (!versions.length) {
      el.querySelector(".ws-versions").classList.add("ws-vstate");
      col.innerHTML = "";
      main.innerHTML = `<div class="ws-vempty"><p>No versions yet.</p><p class="ws-quiet">When a build is the one to hand `
        + `off, ask Opus in the chat, for example "save #8 as the wing mesh".</p></div>`;
      return;
    }
    el.querySelector(".ws-versions").classList.remove("ws-vstate");
    const gs = groups();
    selected = (want && find(want) ? want : null) || (selected && find(selected) ? selected : null)
      || (gs[0].versions.find((v) => v.latest) || gs[0].versions[0]).id;
    draw();
  }

  function draw() {
    col.innerHTML = listHtml(groups(), selected, deps.fields());
    const v = find(selected);
    if (!v) { main.innerHTML = ""; return; }
    const g = groupOf(v.id);
    main.innerHTML = detailHtml(v, g, deps.fields());
    const sel = main.querySelector(".ws-vfrom");
    if (sel) { sel.addEventListener("change", () => loadDiff(v.id, sel.value)); loadDiff(v.id, sel.value); }
  }

  async function loadDiff(id, from) {
    const box = main.querySelector(".ws-vdiff-rows");
    if (!box) return;
    let d = null;
    try { d = await deps.api.versionDiff(id, from); } catch { d = null; }
    if (selected !== id || !box.isConnected) return;
    box.innerHTML = diffHtml(d, deps.fields());
  }

  col.addEventListener("click", (e) => {
    const r = e.target.closest(".ws-vrow");
    if (!r) return;
    selected = r.dataset.version;
    draw();
  });
  col.addEventListener("keydown", (e) => {
    const r = e.target.closest("tr.ws-vrow");
    if (r && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); selected = r.dataset.version; draw(); }
  });

  main.addEventListener("click", async (e) => {
    const v = find(selected);
    if (!v) return;
    const msg = main.querySelector(".ws-vmsg");
    if (e.target.closest(".ws-vdl")) {
      const btn = e.target.closest(".ws-vdl");
      btn.disabled = true;
      msg.textContent = "Making the link…";
      let b = null;
      try { b = await deps.api.versionBundle(v.id); } catch { b = null; }
      btn.disabled = false;
      if (b && b.url) { msg.textContent = ""; deps.download(b.url); }
      else msg.textContent = "The download link could not be made just now. Try again.";
    } else if (e.target.closest(".ws-vdel")) {
      main.querySelector(".ws-vconfirm").hidden = false;
      main.querySelector(".ws-vactions").hidden = true;
      main.querySelector(".ws-vdel-no").focus();
    } else if (e.target.closest(".ws-vdel-no")) {
      main.querySelector(".ws-vconfirm").hidden = true;
      main.querySelector(".ws-vactions").hidden = false;
    } else if (e.target.closest(".ws-vdel-yes")) {
      const yes = e.target.closest(".ws-vdel-yes");
      yes.disabled = true;
      let ok = null;
      try { ok = await deps.api.deleteVersion(v.id); } catch { ok = null; }
      if (ok && ok.ok) {
        gone.add(v.id);
        versions = versions.filter((x) => x.id !== v.id);
        selected = null;
        await refresh();
      } else {
        yes.disabled = false;
        main.querySelector(".ws-vconfirm span").textContent = "It could not be deleted just now. Try again, or keep it.";
      }
    }
  });

  return { show: (args) => refresh(args && args.version), refresh };
}

export { countWords };
