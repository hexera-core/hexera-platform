import { Menu, shell, type BrowserWindow, type MenuItemConstructorOptions } from "electron";

import { HEXERA_WEBSITE_URL } from "./config.ts";

export function installApplicationMenu({
  consoleUrl,
  createWindow,
  onCommand,
}: {
  consoleUrl: URL;
  createWindow: () => BrowserWindow;
  onCommand: (command: string) => void;
}): void {
  const isMac = process.platform === "darwin";

  const template: MenuItemConstructorOptions[] = [
    ...(isMac
      ? [
          {
            role: "appMenu" as const,
          },
        ]
      : []),
    {
      label: "File",
      submenu: [
        {
          label: "New Run Tab",
          accelerator: "CmdOrCtrl+T",
          click: () => onCommand("new-run"),
        },
        {
          label: "New Window",
          accelerator: "CmdOrCtrl+N",
          click: () => {
            createWindow();
          },
        },
        { type: "separator" },
        {
          label: "Close Tab",
          accelerator: "CmdOrCtrl+W",
          click: () => onCommand("close-tab"),
        },
        ...(isMac ? [] : [{ type: "separator" as const }, { role: "quit" as const }]),
      ],
    },
    {
      role: "editMenu",
    },
    {
      label: "View",
      submenu: [
        {
          label: "Command Palette",
          accelerator: "CmdOrCtrl+K",
          click: () => onCommand("toggle-palette"),
        },
        {
          label: "Toggle Ops Sidebar",
          accelerator: "CmdOrCtrl+\\",
          click: () => onCommand("toggle-sidebar"),
        },
        { type: "separator" },
        {
          label: "Reload Active Tab",
          accelerator: "CmdOrCtrl+R",
          click: () => onCommand("reload-tab"),
        },
        { type: "separator" },
        { role: "togglefullscreen" },
        { type: "separator" },
        {
          label: "Toggle Active Tab DevTools",
          accelerator: isMac ? "Alt+Cmd+I" : "Ctrl+Shift+I",
          click: () => onCommand("toggle-devtools"),
        },
      ],
    },
    {
      role: "windowMenu",
    },
    {
      label: "Help",
      submenu: [
        {
          label: "Open Console in Browser",
          click: () => {
            void shell.openExternal(consoleUrl.toString());
          },
        },
        {
          label: "Hexera Website",
          click: () => {
            void shell.openExternal(HEXERA_WEBSITE_URL);
          },
        },
      ],
    },
  ];

  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}
