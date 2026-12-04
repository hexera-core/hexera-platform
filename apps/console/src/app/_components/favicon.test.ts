import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import test from "node:test";

test("every page names a tab icon that exists, so no first load asks for a missing /favicon.ico", () => {
  const layout = readFileSync(new URL("../layout.tsx", import.meta.url), "utf8");
  const icon = layout.match(/icons:\s*\{\s*icon:\s*"([^"]+)"/)?.[1];
  assert.ok(icon, "the root layout's metadata names an icon");
  assert.ok(existsSync(new URL(`../../../public${icon}`, import.meta.url)), `${icon} is served from public/`);
});
