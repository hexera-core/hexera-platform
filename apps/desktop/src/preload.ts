import { contextBridge } from "electron";

contextBridge.exposeInMainWorld("hexeraDesktop", {
  isDesktop: true,
  platform: process.platform,
});
