import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { NARROW_QUERY, SIDEBAR_COOKIE, settingsFoldOpens, sidebarCookie, sidebarHidden } from "./sidebar-state";

test("the sidebar is shown unless the user hid it", () => {
  assert.equal(sidebarHidden(undefined), false);
  assert.equal(sidebarHidden(null), false);
  assert.equal(sidebarHidden("shown"), false);
  assert.equal(sidebarHidden("rail"), false);
  assert.equal(sidebarHidden("hidden"), true);
});

test("the cookie round-trips through the reader", () => {
  for (const hidden of [true, false]) {
    const cookie = sidebarCookie(hidden);
    assert.ok(cookie.startsWith(`${SIDEBAR_COOKIE}=`));
    assert.match(cookie, /path=\//);
    const value = cookie.split(";")[0].split("=")[1];
    assert.equal(sidebarHidden(value), hidden);
  }
});

test("the Settings fold opens by itself only in the wide sidebar, never over a phone's page", () => {
  assert.equal(settingsFoldOpens(true, false), true);
  assert.equal(settingsFoldOpens(true, true), false);
  assert.equal(settingsFoldOpens(false, false), false);
  assert.equal(settingsFoldOpens(false, true), false);
  assert.equal(NARROW_QUERY, "(max-width: 860px)");
  // the narrow bar's own CSS breakpoint is the same width
  const css = readFileSync(new URL("../../../public/static/css/dashboard.css", import.meta.url), "utf8");
  assert.match(css, /@media \(max-width:860px\)\{\s*\.shell,/);
});

test("the narrow bar's balance carries its unit, so it never reads as a bare number", () => {
  const sidebar = readFileSync(new URL("./sidebar.tsx", import.meta.url), "utf8");
  assert.match(sidebar, /<span className="sidebar__credits-unit"> credits<\/span>/);
  const globals = readFileSync(new URL("../globals.css", import.meta.url), "utf8");
  assert.match(globals, /@media \(max-width: 860px\) \{\s*\.sidebar__credits-main \.sidebar__credits-unit \{ display: inline;/);
  assert.match(globals, /\.sidebar__settings\[data-auto\] > \.sidebar__nav--settings \{ display: none; \}/);
});
