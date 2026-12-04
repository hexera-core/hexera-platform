import assert from "node:assert/strict";
import test from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import DashboardNotFound from "../(dashboard)/not-found";
import SettingsPage from "../(dashboard)/settings/page";
import NotFound from "../not-found";

test("/settings goes to the account settings instead of a dead end", () => {
  assert.throws(
    () => SettingsPage(),
    (error: unknown) => String((error as { digest?: string }).digest ?? "").includes(";/settings/account;"),
  );
});

test("a not-found inside the console keeps the dashboard frame and one way back", () => {
  const html = renderToStaticMarkup(createElement(DashboardNotFound));
  assert.match(html, /class="page"/);
  assert.match(html, /class="dashboard-notice dashboard-notice--empty"/);
  assert.match(html, /<h2>Page not found<\/h2>/);
  assert.match(html, /<a class="btn" href="\/runs">Back to runs<\/a>/);
  assert.doesNotMatch(html, /404|could not be found/);
});

test("an address that matches nothing wears the dark signed-out frame, not the bare default page", () => {
  const html = renderToStaticMarkup(createElement(NotFound));
  // the console's own sheets and chrome, the same ones the sign-in page uses
  assert.match(html, /href="\/static\/css\/tokens\.css"/);
  assert.match(html, /href="\/static\/css\/auth\.css"/);
  assert.match(html, /class="auth__panel"/);
  assert.match(html, /<h1 class="auth__title">Page not found<\/h1>/);
  assert.match(html, /<a class="btn btn--gold" href="\/runs">Back to runs<\/a>/);
  assert.doesNotMatch(html, /could not be found/);
});
