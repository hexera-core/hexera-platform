import {
  formatRelativeAge,
  formatRunTitle,
  groupRuns,
  runDotKind,
  type DownloadItemSummary,
  type OpsRun,
  type RunGroup,
  type ShellSnapshot,
} from "../ops.ts";
import type { HexeraShellApi } from "../shell-preload.ts";

declare global {
  interface Window {
    hexeraShell: HexeraShellApi;
  }
}

const api = window.hexeraShell;

const appEl = document.getElementById("app") as HTMLDivElement;
const runsContainerEl = document.getElementById("runs-container") as HTMLDivElement;
const runFilterEl = document.getElementById("run-filter") as HTMLInputElement;
const tabStripEl = document.getElementById("tab-strip") as HTMLDivElement;
const viewportHostEl = document.getElementById("viewport-host") as HTMLElement;
const accountEmailEl = document.getElementById("account-email") as HTMLSpanElement;
const accountCreditsEl = document.getElementById("account-credits") as HTMLSpanElement;
const btnCollapseSidebar = document.getElementById("btn-collapse-sidebar") as HTMLButtonElement;
const btnExpandSidebar = document.getElementById("btn-expand-sidebar") as HTMLButtonElement;
const btnNewRun = document.getElementById("btn-new-run") as HTMLButtonElement;
const btnNewTab = document.getElementById("btn-new-tab") as HTMLButtonElement;
const btnRefreshOps = document.getElementById("btn-refresh-ops") as HTMLButtonElement;
const btnBack = document.getElementById("btn-back") as HTMLButtonElement;
const btnForward = document.getElementById("btn-forward") as HTMLButtonElement;
const btnReload = document.getElementById("btn-reload") as HTMLButtonElement;
const btnDownloads = document.getElementById("btn-downloads") as HTMLButtonElement;
const downloadsCountEl = document.getElementById("downloads-count") as HTMLSpanElement;
const btnPalette = document.getElementById("btn-palette") as HTMLButtonElement;
const paletteKbdEl = document.getElementById("palette-kbd") as HTMLElement;

const paletteBackdrop = document.getElementById("palette-backdrop") as HTMLDivElement;
const paletteInput = document.getElementById("palette-input") as HTMLInputElement;
const paletteResults = document.getElementById("palette-results") as HTMLDivElement;

const downloadsBackdrop = document.getElementById("downloads-backdrop") as HTMLDivElement;
const downloadsList = document.getElementById("downloads-list") as HTMLDivElement;
const btnCloseDownloads = document.getElementById("btn-close-downloads") as HTMLButtonElement;

type PaletteEntry = {
  id: string;
  label: string;
  kind: string;
  dot?: string;
  run: () => void;
};

let currentState: ShellSnapshot | null = null;
let filterQuery = "";
let activeModal: "none" | "palette" | "downloads" = "none";
let paletteItems: PaletteEntry[] = [];
let paletteSelectedIndex = 0;

function syncBounds(): void {
  const rect = viewportHostEl.getBoundingClientRect();
  api.setContentBounds({
    x: Math.round(rect.left),
    y: Math.round(rect.top),
    width: Math.round(rect.width),
    height: Math.round(rect.height),
  });
}

function setModal(next: "none" | "palette" | "downloads"): void {
  activeModal = next;
  paletteBackdrop.classList.toggle("hidden", next !== "palette");
  downloadsBackdrop.classList.toggle("hidden", next !== "downloads");
  api.setOverlayOpen(next !== "none");

  if (next === "palette") {
    paletteInput.value = "";
    paletteSelectedIndex = 0;
    renderPalette();
    requestAnimationFrame(() => paletteInput.focus());
  } else if (next === "downloads") {
    renderDownloads();
  }
}

function toggleSidebar(): void {
  if (!currentState) {
    return;
  }
  const next = !currentState.sidebarCollapsed;
  api.setSidebarCollapsed(next);
  appEl.classList.toggle("sidebar-collapsed", next);
  btnExpandSidebar.classList.toggle("hidden", !next);
  requestAnimationFrame(() => syncBounds());
}

function formatBytes(bytes: number): string {
  if (bytes <= 0) {
    return "0 B";
  }
  const units = ["B", "KB", "MB", "GB"];
  let idx = 0;
  let value = bytes;
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024;
    idx += 1;
  }
  return `${value.toFixed(idx === 0 ? 0 : 1)} ${units[idx]}`;
}

function renderTabs(state: ShellSnapshot): void {
  tabStripEl.innerHTML = "";
  for (const tab of state.tabs) {
    const btn = document.createElement("div");
    btn.className = `tab${tab.id === state.activeTabId ? " active" : ""}`;
    btn.setAttribute("role", "tab");
    btn.setAttribute("aria-selected", String(tab.id === state.activeTabId));
    btn.title = tab.title;
    btn.addEventListener("click", () => {
      void api.selectTab(tab.id);
    });

    const dot = document.createElement("span");
    dot.className = `dot ${tab.loading ? "live" : tab.dot}`;
    btn.appendChild(dot);

    const label = document.createElement("span");
    label.className = "tab-title";
    label.textContent = tab.title;
    btn.appendChild(label);

    const closeBtn = document.createElement("button");
    closeBtn.className = "tab-close";
    closeBtn.type = "button";
    closeBtn.textContent = "×";
    closeBtn.title = "Close tab";
    closeBtn.setAttribute("aria-label", `Close ${tab.title}`);
    closeBtn.addEventListener("click", (event) => {
      event.stopPropagation();
      void api.closeTab(tab.id);
    });
    btn.appendChild(closeBtn);

    tabStripEl.appendChild(btn);
  }

  const activeTab = state.tabs.find((t) => t.id === state.activeTabId) ?? null;
  btnBack.disabled = !activeTab?.canGoBack;
  btnForward.disabled = !activeTab?.canGoForward;
}

function renderRuns(state: ShellSnapshot): void {
  runsContainerEl.innerHTML = "";

  if (!state.authenticated) {
    const empty = document.createElement("p");
    empty.className = "runs-empty";
    empty.textContent = "Sign in to sync your Hexera Ops runs, live status updates, and credits.";
    runsContainerEl.appendChild(empty);
    return;
  }

  const needle = filterQuery.trim().toLowerCase();
  const filtered = needle
    ? state.runs.filter((run) => {
        const title = formatRunTitle(run).toLowerCase();
        return title.includes(needle) || run.id.toLowerCase().includes(needle) || run.status.toLowerCase().includes(needle);
      })
    : state.runs;

  if (filtered.length === 0) {
    const empty = document.createElement("p");
    empty.className = "runs-empty";
    empty.textContent = needle ? "No runs match your filter." : "No runs yet. Click New Run to upload a CAD model.";
    runsContainerEl.appendChild(empty);
    return;
  }

  const grouped = groupRuns(filtered);
  const activeTab = state.tabs.find((t) => t.id === state.activeTabId) ?? null;
  const sections: Array<{ key: RunGroup; label: string }> = [
    { key: "active", label: "Active" },
    { key: "completed", label: "Completed" },
    { key: "failed", label: "Failed" },
  ];
  const now = Date.now();

  for (const section of sections) {
    const items = grouped[section.key];
    if (items.length === 0) {
      continue;
    }

    const groupEl = document.createElement("section");
    groupEl.className = "run-group";

    const header = document.createElement("div");
    header.className = "run-group-header";
    const titleSpan = document.createElement("span");
    titleSpan.textContent = section.label;
    const countSpan = document.createElement("span");
    countSpan.className = "run-group-count";
    countSpan.textContent = String(items.length);
    header.append(titleSpan, countSpan);
    groupEl.appendChild(header);

    for (const run of items) {
      const row = document.createElement("button");
      row.type = "button";
      row.className = `run-row${activeTab?.runId === run.id ? " active" : ""}`;
      row.title = `${formatRunTitle(run)} (${run.status})`;
      row.addEventListener("click", () => {
        void api.openRoute(`/runs/${encodeURIComponent(run.id)}`, { newTab: true });
      });

      const dot = document.createElement("span");
      dot.className = `dot ${runDotKind(run.status, run.review_outcome)}`;

      const name = document.createElement("span");
      name.className = "run-title";
      name.textContent = formatRunTitle(run);

      const age = document.createElement("span");
      age.className = "run-age";
      age.textContent = formatRelativeAge(run.created_at, now);

      row.append(dot, name, age);
      groupEl.appendChild(row);
    }

    runsContainerEl.appendChild(groupEl);
  }
}

function renderDownloads(): void {
  downloadsList.innerHTML = "";
  const items: DownloadItemSummary[] = currentState?.downloads ?? [];
  if (items.length === 0) {
    const empty = document.createElement("p");
    empty.className = "runs-empty";
    empty.textContent = "No artifacts downloaded in this session yet.";
    downloadsList.appendChild(empty);
    return;
  }

  for (const item of items) {
    const row = document.createElement("div");
    row.className = "download-row";

    const info = document.createElement("div");
    info.className = "download-info";

    const name = document.createElement("div");
    name.className = "download-name";
    name.textContent = item.filename;

    const meta = document.createElement("div");
    meta.className = "download-meta";
    if (item.state === "progressing") {
      const pct = item.totalBytes > 0 ? Math.round((item.receivedBytes / item.totalBytes) * 100) : 0;
      meta.textContent = `Downloading… ${formatBytes(item.receivedBytes)} (${pct}%)`;
    } else if (item.state === "completed") {
      meta.textContent = `${formatBytes(item.totalBytes || item.receivedBytes)} · Completed`;
    } else {
      meta.textContent = item.state;
    }

    info.append(name, meta);
    row.appendChild(info);

    if (item.state === "completed" && item.savePath) {
      const actions = document.createElement("div");
      actions.className = "download-actions";

      const revealBtn = document.createElement("button");
      revealBtn.type = "button";
      revealBtn.className = "download-btn";
      revealBtn.textContent = currentState?.platform === "darwin" ? "Finder" : "Folder";
      revealBtn.addEventListener("click", () => {
        void api.revealDownload(item.savePath);
      });

      const openBtn = document.createElement("button");
      openBtn.type = "button";
      openBtn.className = "download-btn";
      openBtn.textContent = "Open";
      openBtn.addEventListener("click", () => {
        void api.openDownload(item.savePath);
      });

      actions.append(revealBtn, openBtn);
      row.appendChild(actions);
    }

    downloadsList.appendChild(row);
  }
}

function buildPaletteEntries(query: string): PaletteEntry[] {
  const entries: PaletteEntry[] = [
    {
      id: "act:new-run",
      label: "New Run (upload CAD model)",
      kind: "Action",
      run: () => void api.openRoute("/runs/new", { newTab: true }),
    },
    {
      id: "act:all-runs",
      label: "All Runs",
      kind: "Workspace",
      run: () => void api.openRoute("/runs", { newTab: false }),
    },
    {
      id: "act:meshing",
      label: "Meshing Standard & CAD Repair Settings",
      kind: "Settings",
      run: () => void api.openRoute("/settings/meshing", { newTab: false }),
    },
    {
      id: "act:billing",
      label: "Billing & Credits",
      kind: "Settings",
      run: () => void api.openRoute("/settings/billing", { newTab: false }),
    },
    {
      id: "act:api-keys",
      label: "API Keys",
      kind: "Settings",
      run: () => void api.openRoute("/settings/api-keys", { newTab: false }),
    },
    {
      id: "act:account",
      label: "Account & Organisation",
      kind: "Settings",
      run: () => void api.openRoute("/settings/account", { newTab: false }),
    },
    {
      id: "act:downloads",
      label: "View Downloaded Artifacts",
      kind: "Desktop",
      run: () => setModal("downloads"),
    },
    {
      id: "act:sidebar",
      label: "Toggle Ops Sidebar",
      kind: "View",
      run: () => toggleSidebar(),
    },
    {
      id: "act:reload",
      label: "Reload Active Tab",
      kind: "View",
      run: () => void api.reloadActiveTab(),
    },
  ];

  const runs: OpsRun[] = currentState?.runs ?? [];
  for (const run of runs) {
    entries.push({
      id: `run:${run.id}`,
      label: formatRunTitle(run),
      kind: run.status,
      dot: runDotKind(run.status, run.review_outcome),
      run: () => void api.openRoute(`/runs/${encodeURIComponent(run.id)}`, { newTab: true }),
    });
  }

  const needle = query.trim().toLowerCase();
  if (!needle) {
    return entries.slice(0, 14);
  }
  return entries.filter(
    (entry) =>
      entry.label.toLowerCase().includes(needle) || entry.kind.toLowerCase().includes(needle),
  );
}

function renderPalette(): void {
  paletteItems = buildPaletteEntries(paletteInput.value);
  paletteSelectedIndex = Math.min(paletteSelectedIndex, Math.max(0, paletteItems.length - 1));
  paletteResults.innerHTML = "";

  if (paletteItems.length === 0) {
    const empty = document.createElement("p");
    empty.className = "runs-empty";
    empty.textContent = "No matching commands or runs.";
    paletteResults.appendChild(empty);
    return;
  }

  paletteItems.forEach((item, index) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `palette-item${index === paletteSelectedIndex ? " selected" : ""}`;
    btn.addEventListener("click", () => {
      setModal("none");
      item.run();
    });

    if (item.dot) {
      const dot = document.createElement("span");
      dot.className = `dot ${item.dot}`;
      btn.appendChild(dot);
    }

    const label = document.createElement("span");
    label.textContent = item.label;
    const kind = document.createElement("span");
    kind.className = "palette-kind";
    kind.textContent = item.kind;
    btn.append(label, kind);
    paletteResults.appendChild(btn);
  });
}

function renderState(state: ShellSnapshot): void {
  currentState = state;
  appEl.classList.toggle("platform-darwin", state.platform === "darwin");
  appEl.classList.toggle("platform-win32", state.platform === "win32");
  appEl.classList.toggle("sidebar-collapsed", state.sidebarCollapsed);
  btnExpandSidebar.classList.toggle("hidden", !state.sidebarCollapsed);
  paletteKbdEl.textContent = state.platform === "darwin" ? "⌘K" : "Ctrl K";

  accountEmailEl.textContent = state.authenticated
    ? (state.userEmail ?? "Signed in")
    : "Not signed in";
  accountCreditsEl.textContent =
    state.credits !== null ? `${state.credits.toLocaleString()} credits` : "";

  if (state.downloads.length > 0) {
    downloadsCountEl.textContent = String(state.downloads.length);
    downloadsCountEl.classList.remove("hidden");
  } else {
    downloadsCountEl.classList.add("hidden");
  }

  renderTabs(state);
  renderRuns(state);
  if (activeModal === "downloads") {
    renderDownloads();
  }
  syncBounds();
}

// ── Event wiring ───────────────────────────────────────────────────────────

btnCollapseSidebar.addEventListener("click", toggleSidebar);
btnExpandSidebar.addEventListener("click", toggleSidebar);
btnNewRun.addEventListener("click", () => void api.openRoute("/runs/new", { newTab: true }));
btnNewTab.addEventListener("click", () => void api.openRoute("/runs/new", { newTab: true }));
btnRefreshOps.addEventListener("click", () => void api.refreshOps());
btnBack.addEventListener("click", () => void api.goBack());
btnForward.addEventListener("click", () => void api.goForward());
btnReload.addEventListener("click", () => void api.reloadActiveTab());
btnPalette.addEventListener("click", () => setModal(activeModal === "palette" ? "none" : "palette"));
btnDownloads.addEventListener("click", () => setModal(activeModal === "downloads" ? "none" : "downloads"));
btnCloseDownloads.addEventListener("click", () => setModal("none"));

for (const navBtn of document.querySelectorAll<HTMLButtonElement>("[data-route]")) {
  navBtn.addEventListener("click", () => {
    const route = navBtn.dataset.route;
    if (route) {
      void api.openRoute(route, { newTab: false });
    }
  });
}

runFilterEl.addEventListener("input", () => {
  filterQuery = runFilterEl.value;
  if (currentState) {
    renderRuns(currentState);
  }
});

paletteInput.addEventListener("input", () => {
  paletteSelectedIndex = 0;
  renderPalette();
});

paletteInput.addEventListener("keydown", (event) => {
  if (event.key === "ArrowDown") {
    event.preventDefault();
    paletteSelectedIndex = Math.min(paletteSelectedIndex + 1, Math.max(0, paletteItems.length - 1));
    renderPalette();
  } else if (event.key === "ArrowUp") {
    event.preventDefault();
    paletteSelectedIndex = Math.max(0, paletteSelectedIndex - 1);
    renderPalette();
  } else if (event.key === "Enter") {
    event.preventDefault();
    const chosen = paletteItems[paletteSelectedIndex];
    if (chosen) {
      setModal("none");
      chosen.run();
    }
  } else if (event.key === "Escape") {
    event.preventDefault();
    setModal("none");
  }
});

paletteBackdrop.addEventListener("click", (event) => {
  if (event.target === paletteBackdrop) {
    setModal("none");
  }
});

downloadsBackdrop.addEventListener("click", (event) => {
  if (event.target === downloadsBackdrop) {
    setModal("none");
  }
});

window.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && activeModal !== "none") {
    event.preventDefault();
    setModal("none");
  }
});

api.onCommand((command) => {
  if (command === "toggle-palette") {
    setModal(activeModal === "palette" ? "none" : "palette");
  } else if (command === "toggle-sidebar") {
    toggleSidebar();
  }
});

api.onState((state) => {
  renderState(state);
});

const resizeObserver = new ResizeObserver(() => syncBounds());
resizeObserver.observe(viewportHostEl);
window.addEventListener("resize", syncBounds);

void api.getState().then((initial) => {
  if (initial) {
    renderState(initial);
  }
});
