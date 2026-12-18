import { copyFile, mkdir } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { build } from "esbuild";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const distDir = path.join(root, "dist");

await mkdir(distDir, { recursive: true });

const shared = {
  bundle: true,
  external: ["electron"],
  format: "cjs",
  platform: "node",
  sourcemap: true,
  target: "node22",
};

await Promise.all([
  build({
    ...shared,
    entryPoints: [path.join(root, "src/main.ts")],
    outfile: path.join(distDir, "main.cjs"),
  }),
  build({
    ...shared,
    entryPoints: [path.join(root, "src/preload.ts")],
    outfile: path.join(distDir, "preload.cjs"),
  }),
  copyFile(path.join(root, "src/offline.html"), path.join(distDir, "offline.html")),
]);
