import { Menu, shell, type BrowserWindow, type MenuItemConstructorOptions } from "electron";

import { HEXERA_WEBSITE_URL } from "./config.ts";

export function installApplicationMenu({
  consoleUrl,
  createWindow,
}: {
  consoleUrl: URL;
  createWindow: () => BrowserWindow;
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
          label: "New Window",
          accelerator: "CmdOrCtrl+N",
          click: () => {
            createWindow();
          },
        },
        { type: "separator" },
        isMac ? { role: "close" } : { role: "quit" },
      ],
    },
    {
      role: "editMenu",
    },
    {
      label: "View",
      submenu: [
        { role: "reload" },
        { role: "forceReload" },
        { type: "separator" },
        { role: "resetZoom" },
        { role: "zoomIn" },
        { role: "zoomOut" },
        { type: "separator" },
        { role: "togglefullscreen" },
        { type: "separator" },
        { role: "toggleDevTools" },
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
