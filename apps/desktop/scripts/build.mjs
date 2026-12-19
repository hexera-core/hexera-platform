import { copyFile, mkdir } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { build } from "esbuild";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const distDir = path.join(root, "dist");

await mkdir(distDir, { recursive: true });

const sharedNode = {
  bundle: true,
  external: ["electron"],
  format: "cjs",
  platform: "node",
  sourcemap: true,
  target: "node22",
};

await Promise.all([
  build({
    ...sharedNode,
    entryPoints: [path.join(root, "src/main.ts")],
    outfile: path.join(distDir, "main.cjs"),
  }),
  build({
    ...sharedNode,
    entryPoints: [path.join(root, "src/preload.ts")],
    outfile: path.join(distDir, "preload.cjs"),
  }),
  build({
    ...sharedNode,
    entryPoints: [path.join(root, "src/shell-preload.ts")],
    outfile: path.join(distDir, "shell-preload.cjs"),
  }),
  build({
    bundle: true,
    entryPoints: [path.join(root, "src/renderer/shell.ts")],
    format: "esm",
    outfile: path.join(distDir, "shell.js"),
    platform: "browser",
    sourcemap: true,
    target: "chrome130",
  }),
  copyFile(path.join(root, "src/offline.html"), path.join(distDir, "offline.html")),
  copyFile(path.join(root, "src/renderer/shell.html"), path.join(distDir, "shell.html")),
  copyFile(path.join(root, "src/renderer/shell.css"), path.join(distDir, "shell.css")),
]);
