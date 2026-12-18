// Responsibility: The viewer's "Surface ▾" menu: Solid, Solid + edges, Wire, Section - today's modes in one place.
// Boundaries: sets the modes through viewerApi (setSurface / setSection) when the viewer offers them, else presses
// the viewer's own existing controls (the Parts > Show > Surface choice and the Section switch). Draws only the menu.

import { mountMenu } from "./menu.js";

const MODES = [
  { value: "solid", label: "Solid" },
  { value: "edges", label: "Solid + edges" },
  { value: "wire", label: "Wire" },
  { value: "section", label: "Section" },
];

function viewerRoot(api) {
  return (api.job && document.getElementById("viewer-" + api.job))
    || (api.keyHost && api.keyHost.closest && api.keyHost.closest(".viewer")) || null;
}

/** How this viewer can be driven: the API when it is there, the existing controls otherwise, or null. */
export function surfaceDriver(api) {
  if (typeof api.setSurface === "function") {
    return {
      surface: () => (typeof api.surface === "function" ? api.surface() : "edges"),
      section: () => (typeof api.section === "function" ? !!api.section() : false),
      setSurface: (m) => api.setSurface(m),
      setSection: (on) => { if (typeof api.setSection === "function") api.setSection(on); },
      canSection: typeof api.setSection === "function",
    };
  }
  const root = viewerRoot(api);
  if (!root) return null;
  const seg = (v) => root.querySelector(`.vo-seg[data-seg="surface"] button[data-v="${v}"]`);
  if (!seg("solid")) return null;
  const cut = root.querySelector('[id^="v-cut-on-"]');
  return {
    surface: () => { const b = root.querySelector('.vo-seg[data-seg="surface"] button[aria-pressed="true"]'); return b ? b.dataset.v : "edges"; },
    section: () => !!(cut && cut.getAttribute("aria-pressed") === "true"),
    setSurface: (m) => { const b = seg(m); if (b) b.click(); },
    setSection: (on) => { if (cut && (cut.getAttribute("aria-pressed") === "true") !== !!on) cut.click(); },
    canSection: !!cut,
  };
}

/** Mount the menu into api.menuHost. Returns the menu, or null when the viewer has no way to set the modes. */
export function mountSurfaceMenu(api) {
  const drv = surfaceDriver(api);
  if (!drv || !api.menuHost) return null;
  // the viewer's own Surface choice in the same panel already does this (Section has its own button): never a second
  const panel = api.menuHost.closest && api.menuHost.closest(".v-ov");
  if (panel && panel.querySelector('.vo-seg[data-seg="surface"]')) return null;
  const items = MODES.filter((m) => m.value !== "section" || drv.canSection);
  const current = () => (drv.section() ? "section" : drv.surface());
  const menu = mountMenu(api.menuHost, {
    label: "Surface", items, value: current(), cls: "ws-menu--surface",
    onPick: (v) => {
      if (v === "section") drv.setSection(true);
      else { drv.setSection(false); drv.setSurface(v); }
      menu.set(current());
    },
  });
  return menu;
}
