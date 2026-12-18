// Responsibility: The viewer's regions (parts, named faces, openings, zones from surf.regions): an eye each, and
// Show · Only · All · None on the regions picked.
// Boundaries: shows and hides patches only through viewerApi.showPatches(names | null); a viewer without it gets no
// regions list (a control that cannot work is not shown). Pure state helpers are exported for the tests.

import { mountMenu } from "./menu.js";

const KIND_WORDS = { part: "Parts", named_faces: "Named faces", opening: "Openings", zone: "Zones" };
const KIND_ORDER = ["part", "named_faces", "opening", "zone"];
const esc = (s) => String(s).replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));

/** The regions worth listing: named, with at least one patch the mesh has. */
export function usableRegions(surf, patchNames) {
  const have = patchNames ? new Set(patchNames) : null;
  return ((surf && surf.regions) || [])
    .filter((r) => r && r.name && Array.isArray(r.patches))
    .map((r) => ({ name: String(r.name), kind: KIND_WORDS[r.kind] ? r.kind : "part",
                   patches: r.patches.filter((p) => !have || have.has(p)) }))
    .filter((r) => r.patches.length);
}

/**
 * The patches shown after an action. `shown`: the Set shown now (null = all). `all`: every patch name.
 * action: "show" | "only" | "all" | "none" | "toggle"; `regions`: the regions it acts on.
 * Returns the new Set, or null for "everything".
 */
export function nextShown(action, shown, regions, all) {
  const allSet = new Set(all);
  const cur = shown ? new Set(shown) : new Set(allSet);
  const pats = new Set(regions.flatMap((r) => r.patches));
  let out;
  if (action === "all") return null;
  if (action === "none") out = new Set();
  else if (action === "only") out = pats;
  else if (action === "show") { out = cur; pats.forEach((p) => out.add(p)); }
  else if (action === "toggle") {
    const on = [...pats].every((p) => cur.has(p));
    out = cur; pats.forEach((p) => (on ? out.delete(p) : out.add(p)));
  } else out = cur;
  return out.size === allSet.size && [...allSet].every((p) => out.has(p)) ? null : out;
}

/** Is the region shown (every patch of it shown)? */
export const regionOn = (r, shown) => !shown || r.patches.every((p) => shown.has(p));

export function mountRegions(api) {
  if (typeof api.showPatches !== "function" || !api.menuHost) return null;
  // one list of faces: a viewer panel that lists the patches with their own eyes (the Parts panel) needs no second one
  const panel = api.menuHost.closest && api.menuHost.closest(".v-ov");
  if (panel && panel.querySelector('[id^="v-bnd-chips-"], .vo-rows')) return null;
  const all = Array.isArray(api.patches) ? api.patches.slice()
    : (typeof api.patches === "function" ? api.patches() : ((api.surf && api.surf.patches) || []).map((p) => p.name));
  const regions = usableRegions(api.surf, all);
  if (regions.length < 2) return null;   // one region is the whole part: the Parts list already shows and hides it
  let shown = null;           // null = all
  const picked = new Set();   // region names picked for Show / Only

  // the Parts panel's own eyes hide patches too: read what is drawn now, when the viewer can say
  function sync() {
    if (typeof api.visiblePatches !== "function") return;
    try {
      const vis = new Set(api.visiblePatches() || all);
      shown = all.every((p) => vis.has(p)) ? null : vis;
    } catch (e) { /* keep ours */ }
  }
  function act(action, which) {
    sync();
    shown = nextShown(action, shown, which, all);
    api.showPatches(shown ? [...shown] : null);
    if (api.render) api.render();
    menu.refresh();
    label();
  }
  function label() {
    const n = regions.filter((r) => regionOn(r, shown)).length;
    menu.el.querySelector(".ws-menu-l").textContent = shown ? `Regions · ${n} of ${regions.length}` : "Regions";
  }
  function body(panel) {
    sync();
    if (menu) label();
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-label", "Regions");
    const groups = KIND_ORDER.map((k) => [k, regions.filter((r) => r.kind === k)]).filter(([, rs]) => rs.length);
    panel.innerHTML = `<div class="ws-reg">${groups.map(([k, rs]) => `
        <div class="ws-reg-g"><div class="ws-reg-h">${esc(KIND_WORDS[k])} · ${rs.length}</div>
        ${rs.map((r) => {
          const i = regions.indexOf(r), on = regionOn(r, shown), sel = picked.has(r.name);
          return `<div class="ws-reg-r${sel ? " sel" : ""}" data-i="${i}">
            <button type="button" class="ws-reg-eye" aria-pressed="${on}" aria-label="${on ? "Hide" : "Show"} ${esc(r.name)}">${on ? EYE : EYE_OFF}</button>
            <button type="button" class="ws-reg-n" aria-pressed="${sel}" title="${esc(r.name)}">${esc(r.name)}</button></div>`;
        }).join("")}</div>`).join("")}</div>
      <div class="ws-reg-f">
        <button type="button" data-a="show"${picked.size ? "" : " disabled"} title="${picked.size ? "Show the picked regions" : "Pick a region first"}">Show</button>
        <button type="button" data-a="only"${picked.size ? "" : " disabled"} title="${picked.size ? "Show only the picked regions" : "Pick a region first"}">Only</button>
        <button type="button" data-a="all">All</button>
        <button type="button" data-a="none">None</button></div>`;
    panel.querySelectorAll(".ws-reg-r").forEach((row) => {
      const r = regions[Number(row.dataset.i)];
      row.querySelector(".ws-reg-eye").onclick = () => act("toggle", [r]);
      row.querySelector(".ws-reg-n").onclick = () => { picked.has(r.name) ? picked.delete(r.name) : picked.add(r.name); menu.refresh(); };
    });
    panel.querySelectorAll(".ws-reg-f button").forEach((b) => {
      b.onclick = () => act(b.dataset.a, regions.filter((r) => picked.has(r.name)));
    });
  }
  let menu = null;
  menu = mountMenu(api.menuHost, { label: "Regions", body, cls: "ws-menu--regions" });
  return { menu, act: (a, names) => act(a, regions.filter((r) => (names || []).includes(r.name))),
           shown: () => { sync(); return shown ? [...shown] : null; }, regions, destroy: () => menu.destroy() };
}

const EYE = `<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M1.5 8s2.4-4.5 6.5-4.5S14.5 8 14.5 8 12.1 12.5 8 12.5 1.5 8 1.5 8z" fill="none" stroke="currentColor" stroke-width="1.2"/><circle cx="8" cy="8" r="2" fill="none" stroke="currentColor" stroke-width="1.2"/></svg>`;
const EYE_OFF = `<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M1.5 8s2.4-4.5 6.5-4.5S14.5 8 14.5 8 12.1 12.5 8 12.5 1.5 8 1.5 8z" fill="none" stroke="currentColor" stroke-width="1.2" opacity=".45"/><path d="M2.5 13.5l11-11" stroke="currentColor" stroke-width="1.2"/></svg>`;
