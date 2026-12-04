import assert from "node:assert/strict";
import test from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { AUTO_LABEL, repairSaveFailure, scopeLine } from "./repair-settings";
import { RepairSettingsView } from "./repair-settings-view";

test("the switch says what it does and is labelled for a screen reader", () => {
  const html = renderToStaticMarkup(
    createElement(RepairSettingsView, {
      busy: false,
      error: null,
      on: false,
      saved: { auto_accept_repairs: false, can_change: true },
    }),
  );
  assert.ok(html.includes(AUTO_LABEL));
  assert.ok(html.includes('for="repair-auto-accept"') && html.includes('id="repair-auto-accept"'));
  assert.ok(!html.includes("disabled"), "an admin's switch is not disabled");
});

test("a member who is not an admin sees the setting but cannot change it", () => {
  const html = renderToStaticMarkup(
    createElement(RepairSettingsView, {
      busy: false,
      error: null,
      on: true,
      saved: { auto_accept_repairs: true, can_change: false },
    }),
  );
  assert.ok(html.includes("disabled"));
  assert.ok(html.includes("Only an organisation admin can change this."));
});

test("the card says each thing once: the intro and the switch, and who may change it only when that matters", () => {
  assert.equal(scopeLine({ auto_accept_repairs: true, can_change: true }), null);
  assert.equal(scopeLine({ auto_accept_repairs: false }), null);
  assert.equal(scopeLine({ auto_accept_repairs: false, can_change: false }), "Only an organisation admin can change this.");
  const html = renderToStaticMarkup(
    createElement(RepairSettingsView, {
      busy: false,
      error: null,
      on: false,
      saved: { auto_accept_repairs: false, can_change: true },
    }),
  );
  assert.equal(AUTO_LABEL, "Let runs keep larger repairs without asking");
  assert.doesNotMatch(html, /skip review|for review before they are kept|records its choice/);
  // the intro's words appear once
  assert.equal((html.match(/shown to you before they are kept/g) ?? []).length, 1);
});

test("a failed save is said in plain words", () => {
  assert.equal(repairSaveFailure(403), "Only an organisation admin can change this.");
  assert.equal(repairSaveFailure(500), "Could not save just now. Try again.");
});
