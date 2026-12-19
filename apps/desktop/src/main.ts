import crypto from "node:crypto";
import path from "node:path";

import {
  app,
  BrowserWindow,
  ipcMain,
  Notification,
  session,
  shell,
  WebContentsView,
} from "electron";

import {
  APP_USER_MODEL_ID,
  SESSION_PARTITION,
  isArtifactDownloadUrl,
  isInAppNavigation,
  isSafeExternalUrl,
  resolveConsoleUrl,
  resolveDeepLink,
} from "./config.ts";
import { installApplicationMenu } from "./menu.ts";
import {
  DESKTOP_CONSOLE_STRIP_CSS,
  detectCompletedTransitions,
  extractRunIdFromUrl,
  formatRunTitle,
  runDotKind,
  tabLabelForUrl,
  type DownloadItemSummary,
  type OpsRun,
  type ShellSnapshot,
  type TabSummary,
} from "./ops.ts";
import type { ContentBounds } from "./shell-preload.ts";
import {
  MIN_WINDOW_HEIGHT,
  MIN_WINDOW_WIDTH,
  loadWindowState,
  saveWindowState,
} from "./window-state.ts";

const SHELL_BACKGROUND = "#090a0d";
const OPS_POLL_MS = 15_000;
const MAX_DOWNLOAD_HISTORY = 25;

const consoleUrl = resolveConsoleUrl();
const stateFilePath = () => path.join(app.getPath("userData"), "window-state.json");

type TabEntry = {
  id: string;
  view: WebContentsView;
  url: string;
  loading: boolean;
  lastRunsSignature: string;
};

type OpsGlobalState = {
  runs: OpsRun[];
  runsSignature: string;
  runsError: string | null;
  authenticated: boolean;
  userEmail: string | null;
  credits: number | null;
  downloads: DownloadItemSummary[];
};

const opsState: OpsGlobalState = {
  runs: [],
  runsSignature: "",
  runsError: null,
  authenticated: false,
  userEmail: null,
  credits: null,
  downloads: [],
};

const controllers = new Map<number, ShellWindowController>();
let primaryController: ShellWindowController | null = null;
let pendingDeepLink: string | null = null;
let pollTimer: NodeJS.Timeout | null = null;

function openExternalSafely(url: string): void {
  if (isSafeExternalUrl(url)) {
    void shell.openExternal(url);
  }
}

function resolveTargetUrl(pathOrUrl: string): string {
  const trimmed = pathOrUrl.trim();
  if (!trimmed) {
    return consoleUrl.toString();
  }
  if (trimmed.startsWith("/")) {
    return new URL(trimmed, consoleUrl.origin).toString();
  }
  if (isInAppNavigation(trimmed, consoleUrl.origin)) {
    return trimmed;
  }
  return consoleUrl.toString();
}

function registerController(controller: ShellWindowController): void {
  controllers.set(controller.win.id, controller);
  if (!primaryController) {
    primaryController = controller;
  }
}

function broadcastStateToAllWindows(): void {
  for (const controller of controllers.values()) {
    controller.pushState();
  }
}

async function pollOpsState(): Promise<void> {
  const appSession = session.fromPartition(SESSION_PARTITION);
  const previousRuns = opsState.runs;

  try {
    const [sessionRes, simRes] = await Promise.all([
      appSession.fetch(`${consoleUrl.origin}/api/auth/session`, { cache: "no-store" }),
      appSession.fetch(`${consoleUrl.origin}/api/v1/simulation?limit=30`, { cache: "no-store" }),
    ]);

    let email: string | null = null;
    if (sessionRes.ok) {
      try {
        const data = (await sessionRes.json()) as { user?: { email?: string | null } } | null;
        if (data?.user?.email) {
          email = data.user.email;
        }
      } catch {
        // Ignore malformed auth session JSON.
      }
    }

    if (simRes.status === 401 || simRes.status === 403) {
      opsState.authenticated = false;
      opsState.userEmail = null;
      opsState.credits = null;
      opsState.runs = [];
      opsState.runsError = null;
      broadcastStateToAllWindows();
      return;
    }

    if (simRes.ok) {
      const contentType = simRes.headers.get("content-type") ?? "";
      if (!contentType.includes("application/json")) {
        opsState.authenticated = Boolean(email);
        opsState.userEmail = email;
        broadcastStateToAllWindows();
        return;
      }

      const body = (await simRes.json()) as { items?: OpsRun[] };
      const nextRuns = Array.isArray(body.items) ? body.items : [];
      opsState.authenticated = true;
      opsState.userEmail = email;
      opsState.runs = nextRuns;
      opsState.runsSignature = nextRuns.map((r) => `${r.id}:${r.status}`).join(",");
      opsState.runsError = null;

      const transitions = detectCompletedTransitions(previousRuns, nextRuns);
      for (const { run, outcome } of transitions) {
        if (Notification.isSupported()) {
          const title = outcome === "succeeded" ? "Hexera run completed" : "Hexera run failed";
          const bodyText = formatRunTitle(run);
          const note = new Notification({ title, body: bodyText });
          note.on("click", () => {
            const target = primaryController ?? [...controllers.values()][0];
            if (target) {
              target.focusWindow();
              target.openRoute(`/runs/${encodeURIComponent(run.id)}`, { newTab: true });
            }
          });
          note.show();
        }
      }

      // Fetch credit balance in parallel when authenticated (best-effort).
      try {
        const creditsRes = await appSession.fetch(`${consoleUrl.origin}/api/v1/credits`, {
          cache: "no-store",
        });
        if (creditsRes.ok) {
          const creditsBody = (await creditsRes.json()) as { balance?: number };
          if (typeof creditsBody.balance === "number") {
            opsState.credits = creditsBody.balance;
          }
        }
      } catch {
        // Keep last known credit balance.
      }

      broadcastStateToAllWindows();
      return;
    }

    opsState.runsError = `Status ${simRes.status}`;
    broadcastStateToAllWindows();
  } catch {
    // Offline or unreachable — keep last known state without clobbering UI.
  }
}

class ShellWindowController {
  readonly win: BrowserWindow;
  private tabs: TabEntry[] = [];
  private activeTabId: string | null = null;
  private contentBounds: ContentBounds = { x: 256, y: 42, width: 1184, height: 858 };
  private sidebarCollapsed = false;
  private overlayOpen = false;
  private viewAttached = false;

  constructor(initialUrl: string) {
    const saved = loadWindowState(stateFilePath());
    const isMac = process.platform === "darwin";
    const isWin = process.platform === "win32";

    this.win = new BrowserWindow({
      width: saved.width,
      height: saved.height,
      x: saved.x,
      y: saved.y,
      minWidth: MIN_WINDOW_WIDTH,
      minHeight: MIN_WINDOW_HEIGHT,
      show: false,
      title: "Hexera",
      backgroundColor: SHELL_BACKGROUND,
      ...(isMac
        ? {
            titleBarStyle: "hiddenInset" as const,
            trafficLightPosition: { x: 16, y: 14 },
          }
        : isWin
          ? {
              titleBarStyle: "hidden" as const,
              titleBarOverlay: {
                color: "#0b0c10",
                symbolColor: "#e4e4e7",
                height: 42,
              },
            }
          : {}),
      webPreferences: {
        contextIsolation: true,
        nodeIntegration: false,
        preload: path.join(__dirname, "shell-preload.cjs"),
        sandbox: true,
      },
    });

    if (saved.isMaximized) {
      this.win.maximize();
    }

    this.win.once("ready-to-show", () => {
      this.win.show();
    });

    this.win.on("page-title-updated", (event) => {
      event.preventDefault();
    });

    const persistBounds = () => {
      if (this.win.isDestroyed()) {
        return;
      }
      const bounds = this.win.getNormalBounds();
      saveWindowState(stateFilePath(), {
        width: bounds.width,
        height: bounds.height,
        x: bounds.x,
        y: bounds.y,
        isMaximized: this.win.isMaximized(),
      });
    };

    this.win.on("close", persistBounds);
    this.win.on("closed", () => {
      for (const tab of this.tabs) {
        if (!tab.view.webContents.isDestroyed()) {
          tab.view.webContents.close();
        }
      }
      this.tabs = [];
      controllers.delete(this.win.id);
      if (primaryController === this) {
        primaryController = [...controllers.values()][0] ?? null;
      }
    });

    this.wireShortcuts(this.win.webContents);

    void this.win.loadFile(path.join(__dirname, "shell.html"));
    this.openRoute(initialUrl, { newTab: true });

    registerController(this);
  }

  private wireShortcuts(wc: Electron.WebContents): void {
    wc.on("before-input-event", (event, input) => {
      if (input.type !== "keyDown") {
        return;
      }
      const mod = process.platform === "darwin" ? input.meta : input.control;
      if (!mod || input.alt) {
        return;
      }
      const key = input.key.toLowerCase();
      if (key === "k") {
        event.preventDefault();
        this.sendCommand("toggle-palette");
      } else if (key === "t" && !input.shift) {
        event.preventDefault();
        this.openRoute("/runs/new", { newTab: true });
      } else if (key === "w" && !input.shift) {
        event.preventDefault();
        this.closeActiveOrWindow();
      } else if (key === "\\") {
        event.preventDefault();
        this.sendCommand("toggle-sidebar");
      } else if (key === "r" && !input.shift) {
        event.preventDefault();
        this.reloadActiveTab();
      } else if (key >= "1" && key <= "9" && !input.shift) {
        const index = Number(key) - 1;
        if (this.tabs[index]) {
          event.preventDefault();
          this.selectTab(this.tabs[index].id);
        }
      }
    });
  }

  focusWindow(): void {
    if (this.win.isDestroyed()) {
      return;
    }
    if (this.win.isMinimized()) {
      this.win.restore();
    }
    this.win.focus();
  }

  sendCommand(command: string): void {
    if (!this.win.isDestroyed()) {
      this.win.webContents.send("shell:command", command);
    }
  }

  getSnapshot(): ShellSnapshot {
    const tabSummaries: TabSummary[] = this.tabs.map((tab) => {
      const runId = extractRunIdFromUrl(tab.url);
      const matchedRun = runId ? opsState.runs.find((r) => r.id === runId) : undefined;
      const wc = tab.view.webContents;
      const nav = wc.isDestroyed() ? null : wc.navigationHistory;
      return {
        id: tab.id,
        url: tab.url,
        title: tabLabelForUrl(tab.url, opsState.runs),
        dot: matchedRun ? runDotKind(matchedRun.status, matchedRun.review_outcome) : "idle",
        loading: tab.loading,
        runId,
        canGoBack: nav ? nav.canGoBack() : false,
        canGoForward: nav ? nav.canGoForward() : false,
      };
    });

    return {
      platform: process.platform,
      consoleOrigin: consoleUrl.origin,
      tabs: tabSummaries,
      activeTabId: this.activeTabId,
      runs: opsState.runs,
      runsError: opsState.runsError,
      authenticated: opsState.authenticated,
      userEmail: opsState.userEmail,
      credits: opsState.credits,
      downloads: opsState.downloads,
      sidebarCollapsed: this.sidebarCollapsed,
      overlayOpen: this.overlayOpen,
    };
  }

  pushState(): void {
    if (!this.win.isDestroyed() && !this.win.webContents.isDestroyed()) {
      this.win.webContents.send("shell:state", this.getSnapshot());
    }
  }

  private getActiveTab(): TabEntry | null {
    return this.tabs.find((t) => t.id === this.activeTabId) ?? null;
  }

  private syncActiveViewLayout(): void {
    if (this.win.isDestroyed()) {
      return;
    }
    const active = this.getActiveTab();
    for (const tab of this.tabs) {
      const shouldShow = !this.overlayOpen && active?.id === tab.id;
      if (shouldShow) {
        if (!this.win.contentView.children.includes(tab.view)) {
          this.win.contentView.addChildView(tab.view);
        }
        tab.view.setBounds({
          x: Math.max(0, Math.round(this.contentBounds.x)),
          y: Math.max(0, Math.round(this.contentBounds.y)),
          width: Math.max(100, Math.round(this.contentBounds.width)),
          height: Math.max(100, Math.round(this.contentBounds.height)),
        });
        this.viewAttached = true;
      } else if (this.win.contentView.children.includes(tab.view)) {
        this.win.contentView.removeChildView(tab.view);
      }
    }
    if (!active || this.overlayOpen) {
      this.viewAttached = false;
    }
  }

  setContentBounds(bounds: ContentBounds): void {
    this.contentBounds = bounds;
    this.syncActiveViewLayout();
  }

  setOverlayOpen(open: boolean): void {
    if (this.overlayOpen === open) {
      return;
    }
    this.overlayOpen = open;
    this.syncActiveViewLayout();
    if (open && !this.win.isDestroyed() && !this.win.webContents.isDestroyed()) {
      this.win.webContents.focus();
    }
    this.pushState();
  }

  setSidebarCollapsed(collapsed: boolean): void {
    this.sidebarCollapsed = collapsed;
    this.pushState();
  }

  private createTab(targetUrl: string): TabEntry {
    const view = new WebContentsView({
      webPreferences: {
        contextIsolation: true,
        nodeIntegration: false,
        partition: SESSION_PARTITION,
        preload: path.join(__dirname, "preload.cjs"),
        sandbox: true,
        spellcheck: true,
      },
    });
    view.setBackgroundColor(SHELL_BACKGROUND);

    const entry: TabEntry = {
      id: crypto.randomUUID(),
      view,
      url: targetUrl,
      loading: true,
      lastRunsSignature: opsState.runsSignature,
    };

    const wc = view.webContents;
    this.wireShortcuts(wc);

    const injectDesktopCss = () => {
      if (wc.isDestroyed()) {
        return;
      }
      const current = wc.getURL();
      if (current.startsWith(consoleUrl.origin)) {
        void wc.insertCSS(DESKTOP_CONSOLE_STRIP_CSS).catch(() => {});
      }
    };

    wc.on("dom-ready", () => {
      injectDesktopCss();
    });

    wc.on("did-start-loading", () => {
      entry.loading = true;
      this.pushState();
    });

    wc.on("did-stop-loading", () => {
      entry.loading = false;
      entry.lastRunsSignature = opsState.runsSignature;
      const current = wc.getURL();
      if (current && !current.startsWith("file://")) {
        entry.url = current;
      }
      injectDesktopCss();
      this.pushState();
      void pollOpsState();
    });

    wc.on("did-navigate", (_event, url) => {
      if (!url.startsWith("file://")) {
        entry.url = url;
      }
      injectDesktopCss();
      this.pushState();
    });

    wc.on("did-navigate-in-page", (_event, url) => {
      if (!url.startsWith("file://")) {
        entry.url = url;
      }
      injectDesktopCss();
      this.pushState();
    });

    wc.setWindowOpenHandler(({ url }) => {
      if (isArtifactDownloadUrl(url)) {
        wc.downloadURL(url);
        return { action: "deny" };
      }
      if (isInAppNavigation(url, consoleUrl.origin)) {
        this.openRoute(url, { newTab: true });
        return { action: "deny" };
      }
      openExternalSafely(url);
      return { action: "deny" };
    });

    wc.on("will-navigate", (event, url) => {
      if (isArtifactDownloadUrl(url)) {
        event.preventDefault();
        wc.downloadURL(url);
        return;
      }
      if (!isInAppNavigation(url, consoleUrl.origin)) {
        event.preventDefault();
        openExternalSafely(url);
      }
    });

    wc.on("did-fail-load", (_event, errorCode, errorDescription, validatedURL, isMainFrame) => {
      if (!isMainFrame || errorCode === -3 || validatedURL.startsWith("file://")) {
        return;
      }
      void wc.loadFile(path.join(__dirname, "offline.html"), {
        query: {
          target: validatedURL || consoleUrl.toString(),
          reason: errorDescription || `ERR_${errorCode}`,
        },
      });
    });

    this.tabs.push(entry);
    void wc.loadURL(targetUrl);
    return entry;
  }

  openRoute(pathOrUrl: string, options: { newTab?: boolean } = {}): void {
    const targetUrl = resolveTargetUrl(pathOrUrl);
    const targetRunId = extractRunIdFromUrl(targetUrl);

    // If opening a specific run that is already open in a tab, focus it instead of duplicating.
    if (targetRunId) {
      const existing = this.tabs.find((t) => extractRunIdFromUrl(t.url) === targetRunId);
      if (existing) {
        this.overlayOpen = false;
        this.selectTab(existing.id);
        return;
      }
    }

    if (options.newTab || this.tabs.length === 0) {
      const tab = this.createTab(targetUrl);
      this.activeTabId = tab.id;
      this.overlayOpen = false;
      this.syncActiveViewLayout();
      this.pushState();
      return;
    }

    const active = this.getActiveTab();
    if (active) {
      active.url = targetUrl;
      this.overlayOpen = false;
      this.syncActiveViewLayout();
      void active.view.webContents.loadURL(targetUrl);
      this.pushState();
    }
  }

  selectTab(tabId: string): void {
    const target = this.tabs.find((t) => t.id === tabId);
    if (!target) {
      return;
    }
    this.activeTabId = tabId;
    this.overlayOpen = false;
    this.syncActiveViewLayout();
    try {
      const pathname = new URL(target.url).pathname.replace(/\/+$/, "") || "/";
      if (
        (pathname === "/" || pathname === "/runs") &&
        target.lastRunsSignature !== opsState.runsSignature &&
        !target.view.webContents.isDestroyed()
      ) {
        target.lastRunsSignature = opsState.runsSignature;
        target.view.webContents.reload();
      }
    } catch {
      // Ignore unparseable URLs.
    }
    this.pushState();
  }

  closeTab(tabId: string): void {
    const index = this.tabs.findIndex((t) => t.id === tabId);
    if (index === -1) {
      return;
    }
    const [removed] = this.tabs.splice(index, 1);
    if (this.win.contentView.children.includes(removed.view)) {
      this.win.contentView.removeChildView(removed.view);
    }
    if (!removed.view.webContents.isDestroyed()) {
      removed.view.webContents.close();
    }

    if (this.tabs.length === 0) {
      const fallback = this.createTab(consoleUrl.toString());
      this.activeTabId = fallback.id;
    } else if (this.activeTabId === tabId) {
      const next = this.tabs[Math.min(index, this.tabs.length - 1)];
      this.activeTabId = next.id;
    }
    this.syncActiveViewLayout();
    this.pushState();
  }

  closeActiveOrWindow(): void {
    if (this.tabs.length > 1 && this.activeTabId) {
      this.closeTab(this.activeTabId);
    } else if (!this.win.isDestroyed()) {
      this.win.close();
    }
  }

  reloadActiveTab(): void {
    const active = this.getActiveTab();
    if (active && !active.view.webContents.isDestroyed()) {
      active.view.webContents.reload();
    }
  }

  goBack(): void {
    const active = this.getActiveTab();
    if (active && !active.view.webContents.isDestroyed() && active.view.webContents.navigationHistory.canGoBack()) {
      active.view.webContents.navigationHistory.goBack();
    }
  }

  goForward(): void {
    const active = this.getActiveTab();
    if (active && !active.view.webContents.isDestroyed() && active.view.webContents.navigationHistory.canGoForward()) {
      active.view.webContents.navigationHistory.goForward();
    }
  }

  toggleDevTools(): void {
    const active = this.getActiveTab();
    if (!active || active.view.webContents.isDestroyed()) {
      return;
    }
    if (active.view.webContents.isDevToolsOpened()) {
      active.view.webContents.closeDevTools();
    } else {
      active.view.webContents.openDevTools({ mode: "detach" });
    }
  }

  isViewAttached(): boolean {
    return this.viewAttached;
  }
}

function controllerForEvent(event: Electron.IpcMainInvokeEvent | Electron.IpcMainEvent): ShellWindowController | null {
  const win = BrowserWindow.fromWebContents(event.sender);
  if (!win) {
    return null;
  }
  return controllers.get(win.id) ?? null;
}

function registerIpcHandlers(): void {
  ipcMain.handle("shell:get-state", (event) => {
    const controller = controllerForEvent(event);
    return controller?.getSnapshot() ?? null;
  });

  ipcMain.handle("shell:open-route", (event, pathOrUrl: string, options?: { newTab?: boolean }) => {
    controllerForEvent(event)?.openRoute(pathOrUrl, options);
  });

  ipcMain.handle("shell:select-tab", (event, tabId: string) => {
    controllerForEvent(event)?.selectTab(tabId);
  });

  ipcMain.handle("shell:close-tab", (event, tabId: string) => {
    controllerForEvent(event)?.closeTab(tabId);
  });

  ipcMain.handle("shell:reload-tab", (event) => {
    controllerForEvent(event)?.reloadActiveTab();
  });

  ipcMain.handle("shell:go-back", (event) => {
    controllerForEvent(event)?.goBack();
  });

  ipcMain.handle("shell:go-forward", (event) => {
    controllerForEvent(event)?.goForward();
  });

  ipcMain.handle("shell:toggle-devtools", (event) => {
    controllerForEvent(event)?.toggleDevTools();
  });

  ipcMain.on("shell:set-bounds", (event, bounds: ContentBounds) => {
    controllerForEvent(event)?.setContentBounds(bounds);
  });

  ipcMain.on("shell:set-overlay", (event, open: boolean) => {
    controllerForEvent(event)?.setOverlayOpen(Boolean(open));
  });

  ipcMain.on("shell:set-sidebar", (event, collapsed: boolean) => {
    controllerForEvent(event)?.setSidebarCollapsed(Boolean(collapsed));
  });

  ipcMain.handle("shell:refresh-ops", async () => {
    await pollOpsState();
  });

  ipcMain.handle("shell:reveal-download", (_event, savePath: string) => {
    if (savePath) {
      shell.showItemInFolder(savePath);
    }
  });

  ipcMain.handle("shell:open-download", async (_event, savePath: string) => {
    if (savePath) {
      await shell.openPath(savePath);
    }
  });

  ipcMain.handle("shell:open-external", (_event, url: string) => {
    openExternalSafely(url);
  });
}

function handleDeepLink(rawUrl: string): void {
  const target = resolveDeepLink(rawUrl, consoleUrl);
  if (!target) {
    return;
  }
  if (!app.isReady()) {
    pendingDeepLink = target;
    return;
  }
  const targetController = primaryController ?? [...controllers.values()][0];
  if (targetController) {
    targetController.focusWindow();
    targetController.openRoute(target, { newTab: true });
  } else {
    new ShellWindowController(target);
  }
}

if (process.platform === "win32") {
  app.setAppUserModelId(APP_USER_MODEL_ID);
}

const gotSingleInstanceLock = app.requestSingleInstanceLock();
if (!gotSingleInstanceLock) {
  app.quit();
} else {
  app.setAsDefaultProtocolClient("hexera");

  app.on("open-url", (event, url) => {
    event.preventDefault();
    handleDeepLink(url);
  });

  app.on("second-instance", (_event, argv) => {
    const deepLinkArg = argv.find((arg) => arg.startsWith("hexera://"));
    if (deepLinkArg) {
      handleDeepLink(deepLinkArg);
      return;
    }
    const target = primaryController ?? [...controllers.values()][0];
    target?.focusWindow();
  });

  app.whenReady().then(() => {
    const appSession = session.fromPartition(SESSION_PARTITION);
    appSession.setPermissionRequestHandler((_webContents, permission, callback) => {
      const allowed = permission === "clipboard-read" || permission === "clipboard-sanitized-write";
      callback(allowed);
    });

    appSession.on("will-download", (_event, item) => {
      const summary: DownloadItemSummary = {
        id: crypto.randomUUID(),
        filename: item.getFilename(),
        savePath: item.getSavePath(),
        receivedBytes: item.getReceivedBytes(),
        totalBytes: item.getTotalBytes(),
        state: "progressing",
        startedAt: Date.now(),
      };
      opsState.downloads = [summary, ...opsState.downloads].slice(0, MAX_DOWNLOAD_HISTORY);
      broadcastStateToAllWindows();

      item.on("updated", () => {
        summary.savePath = item.getSavePath() || summary.savePath;
        summary.receivedBytes = item.getReceivedBytes();
        summary.totalBytes = item.getTotalBytes();
        broadcastStateToAllWindows();
      });

      item.once("done", (_doneEvent, state) => {
        summary.savePath = item.getSavePath() || summary.savePath;
        summary.receivedBytes = item.getReceivedBytes();
        summary.totalBytes = item.getTotalBytes();
        summary.state =
          state === "completed"
            ? "completed"
            : state === "cancelled"
              ? "cancelled"
              : "interrupted";
        broadcastStateToAllWindows();

        if (state === "completed" && Notification.isSupported()) {
          const note = new Notification({
            title: "Download complete",
            body: summary.filename,
          });
          note.on("click", () => {
            if (summary.savePath) {
              shell.showItemInFolder(summary.savePath);
            }
          });
          note.show();
        }
      });
    });

    registerIpcHandlers();

    const dispatchMenuCommand = (command: string) => {
      const focused = BrowserWindow.getFocusedWindow();
      const target =
        (focused ? controllers.get(focused.id) : null) ??
        primaryController ??
        [...controllers.values()][0];
      if (!target) {
        return;
      }
      if (command === "new-run") {
        target.openRoute("/runs/new", { newTab: true });
      } else if (command === "close-tab") {
        target.closeActiveOrWindow();
      } else if (command === "reload-tab") {
        target.reloadActiveTab();
      } else if (command === "toggle-devtools") {
        target.toggleDevTools();
      } else {
        target.sendCommand(command);
      }
    };

    installApplicationMenu({
      consoleUrl,
      createWindow: () => new ShellWindowController(consoleUrl.toString()).win,
      onCommand: dispatchMenuCommand,
    });

    const argvDeepLink = process.argv.find((arg) => arg.startsWith("hexera://"));
    const resolvedStartup =
      pendingDeepLink ??
      (argvDeepLink ? resolveDeepLink(argvDeepLink, consoleUrl) : null) ??
      consoleUrl.toString();

    new ShellWindowController(resolvedStartup);

    void pollOpsState();
    pollTimer = setInterval(() => {
      void pollOpsState();
    }, OPS_POLL_MS);

    app.on("activate", () => {
      if (BrowserWindow.getAllWindows().length === 0) {
        new ShellWindowController(consoleUrl.toString());
      }
    });
  });

  app.on("before-quit", () => {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  });

  app.on("window-all-closed", () => {
    if (process.platform !== "darwin") {
      app.quit();
    }
  });
}
