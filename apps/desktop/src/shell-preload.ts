import { contextBridge, ipcRenderer } from "electron";

import type { ShellSnapshot } from "./ops.ts";

export type ContentBounds = {
  x: number;
  y: number;
  width: number;
  height: number;
};

export type HexeraShellApi = {
  getState: () => Promise<ShellSnapshot>;
  onState: (listener: (state: ShellSnapshot) => void) => () => void;
  onCommand: (listener: (command: string) => void) => () => void;
  openRoute: (pathOrUrl: string, options?: { newTab?: boolean }) => Promise<void>;
  selectTab: (tabId: string) => Promise<void>;
  closeTab: (tabId: string) => Promise<void>;
  reloadActiveTab: () => Promise<void>;
  goBack: () => Promise<void>;
  goForward: () => Promise<void>;
  toggleDevTools: () => Promise<void>;
  setContentBounds: (bounds: ContentBounds) => void;
  setOverlayOpen: (open: boolean) => void;
  setSidebarCollapsed: (collapsed: boolean) => void;
  refreshOps: () => Promise<void>;
  revealDownload: (savePath: string) => Promise<void>;
  openDownload: (savePath: string) => Promise<void>;
  openExternal: (url: string) => Promise<void>;
};

const api: HexeraShellApi = {
  getState: () => ipcRenderer.invoke("shell:get-state"),
  onState: (listener) => {
    const wrapped = (_event: Electron.IpcRendererEvent, state: ShellSnapshot) => listener(state);
    ipcRenderer.on("shell:state", wrapped);
    return () => ipcRenderer.removeListener("shell:state", wrapped);
  },
  onCommand: (listener) => {
    const wrapped = (_event: Electron.IpcRendererEvent, command: string) => listener(command);
    ipcRenderer.on("shell:command", wrapped);
    return () => ipcRenderer.removeListener("shell:command", wrapped);
  },
  openRoute: (pathOrUrl, options) => ipcRenderer.invoke("shell:open-route", pathOrUrl, options ?? {}),
  selectTab: (tabId) => ipcRenderer.invoke("shell:select-tab", tabId),
  closeTab: (tabId) => ipcRenderer.invoke("shell:close-tab", tabId),
  reloadActiveTab: () => ipcRenderer.invoke("shell:reload-tab"),
  goBack: () => ipcRenderer.invoke("shell:go-back"),
  goForward: () => ipcRenderer.invoke("shell:go-forward"),
  toggleDevTools: () => ipcRenderer.invoke("shell:toggle-devtools"),
  setContentBounds: (bounds) => ipcRenderer.send("shell:set-bounds", bounds),
  setOverlayOpen: (open) => ipcRenderer.send("shell:set-overlay", open),
  setSidebarCollapsed: (collapsed) => ipcRenderer.send("shell:set-sidebar", collapsed),
  refreshOps: () => ipcRenderer.invoke("shell:refresh-ops"),
  revealDownload: (savePath) => ipcRenderer.invoke("shell:reveal-download", savePath),
  openDownload: (savePath) => ipcRenderer.invoke("shell:open-download", savePath),
  openExternal: (url) => ipcRenderer.invoke("shell:open-external", url),
};

contextBridge.exposeInMainWorld("hexeraShell", api);
