import path from "node:path";

import { app, BrowserWindow, session, shell } from "electron";

import {
  APP_USER_MODEL_ID,
  SESSION_PARTITION,
  WINDOW_BACKGROUND_COLOR,
  isArtifactDownloadUrl,
  isInAppNavigation,
  isSafeExternalUrl,
  resolveConsoleUrl,
  resolveDeepLink,
} from "./config.ts";
import { installApplicationMenu } from "./menu.ts";
import {
  MIN_WINDOW_HEIGHT,
  MIN_WINDOW_WIDTH,
  loadWindowState,
  saveWindowState,
} from "./window-state.ts";

const consoleUrl = resolveConsoleUrl();
const stateFilePath = () => path.join(app.getPath("userData"), "window-state.json");

let primaryWindow: BrowserWindow | null = null;
let pendingDeepLink: string | null = null;

function openExternalSafely(url: string): void {
  if (isSafeExternalUrl(url)) {
    void shell.openExternal(url);
  }
}

function createWindow(initialUrl: string = consoleUrl.toString()): BrowserWindow {
  const saved = loadWindowState(stateFilePath());

  const win = new BrowserWindow({
    width: saved.width,
    height: saved.height,
    x: saved.x,
    y: saved.y,
    minWidth: MIN_WINDOW_WIDTH,
    minHeight: MIN_WINDOW_HEIGHT,
    show: false,
    title: "Hexera",
    backgroundColor: WINDOW_BACKGROUND_COLOR,
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      partition: SESSION_PARTITION,
      preload: path.join(__dirname, "preload.cjs"),
      sandbox: true,
      spellcheck: true,
    },
  });

  if (saved.isMaximized) {
    win.maximize();
  }

  win.once("ready-to-show", () => {
    win.show();
  });

  // Keep the native title bar pinned to "Hexera" instead of adopting the web page's <title>.
  win.on("page-title-updated", (event) => {
    event.preventDefault();
  });

  const persistBounds = () => {
    if (win.isDestroyed()) {
      return;
    }
    const bounds = win.getNormalBounds();
    saveWindowState(stateFilePath(), {
      width: bounds.width,
      height: bounds.height,
      x: bounds.x,
      y: bounds.y,
      isMaximized: win.isMaximized(),
    });
  };

  win.on("close", persistBounds);
  win.on("closed", () => {
    if (primaryWindow === win) {
      primaryWindow = null;
    }
  });

  win.webContents.setWindowOpenHandler(({ url }) => {
    if (isInAppNavigation(url, consoleUrl.origin)) {
      return { action: "allow" };
    }
    openExternalSafely(url);
    return { action: "deny" };
  });

  win.webContents.on("will-navigate", (event, url) => {
    if (isArtifactDownloadUrl(url)) {
      event.preventDefault();
      win.webContents.downloadURL(url);
      return;
    }
    if (!isInAppNavigation(url, consoleUrl.origin)) {
      event.preventDefault();
      openExternalSafely(url);
    }
  });

  win.webContents.on(
    "did-fail-load",
    (_event, errorCode, errorDescription, validatedURL, isMainFrame) => {
      if (!isMainFrame || errorCode === -3 || validatedURL.startsWith("file://")) {
        return;
      }
      void win.loadFile(path.join(__dirname, "offline.html"), {
        query: {
          target: validatedURL || consoleUrl.toString(),
          reason: errorDescription || `ERR_${errorCode}`,
        },
      });
    },
  );

  void win.loadURL(initialUrl);

  if (!primaryWindow) {
    primaryWindow = win;
  }
  return win;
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
  if (primaryWindow && !primaryWindow.isDestroyed()) {
    if (primaryWindow.isMinimized()) {
      primaryWindow.restore();
    }
    primaryWindow.focus();
    void primaryWindow.loadURL(target);
  } else {
    createWindow(target);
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
    if (primaryWindow && !primaryWindow.isDestroyed()) {
      if (primaryWindow.isMinimized()) {
        primaryWindow.restore();
      }
      primaryWindow.focus();
    }
  });

  app.whenReady().then(() => {
    const appSession = session.fromPartition(SESSION_PARTITION);
    appSession.setPermissionRequestHandler((_webContents, permission, callback) => {
      const allowed = permission === "clipboard-read" || permission === "clipboard-sanitized-write";
      callback(allowed);
    });

    installApplicationMenu({ consoleUrl, createWindow: () => createWindow() });

    const argvDeepLink = process.argv.find((arg) => arg.startsWith("hexera://"));
    const resolvedStartup =
      pendingDeepLink ??
      (argvDeepLink ? resolveDeepLink(argvDeepLink, consoleUrl) : null) ??
      consoleUrl.toString();

    createWindow(resolvedStartup);

    app.on("activate", () => {
      if (BrowserWindow.getAllWindows().length === 0) {
        createWindow();
      }
    });
  });

  app.on("window-all-closed", () => {
    if (process.platform !== "darwin") {
      app.quit();
    }
  });
}
