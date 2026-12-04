import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

function dashboardSource(relativePath: string): string {
  return readFileSync(new URL(`../(dashboard)/${relativePath}`, import.meta.url), "utf8");
}

test("the runs list keeps the pitch and leaves the money to billing", () => {
  const source = dashboardSource("runs/page.tsx");

  assert.match(source, /Upload a part, answer a few questions/);
  assert.doesNotMatch(source, /metric-card/);
});

test("API keys: plain headings and no card for a rule the Create button's line already says", () => {
  const source = dashboardSource("settings/api-keys/page.tsx");

  assert.doesNotMatch(source, /summary-grid|metric-card/);
  assert.doesNotMatch(source, /<p className="label">Scope<\/p>/);
  assert.doesNotMatch(source, /Automation access|Key registry|Mint/);
  assert.match(source, /<p className="label">Your keys<\/p>/);
});

test("billing summary omits payment-provider implementation detail", () => {
  const source = dashboardSource("settings/billing/page.tsx");

  assert.doesNotMatch(source, /<p className="label">Payment system<\/p>/);
});

test("billing keeps the charging consequence where the ledger now lives", () => {
  const source = dashboardSource("settings/billing/page.tsx");

  // The words live in billing.ts chargingNote - qualified by the plan the API describes, so the
  // page never promises a metered bill an unmetered plan does not charge.
  assert.match(source, /chargingNote\(subscription, catalogue\)/);
  assert.match(source, /credits\/history/);
});

test("organisation: one line and the members table, no internal id, no email posing as a name", () => {
  const source = dashboardSource("settings/organization/page.tsx");

  assert.match(source, /organisationIntro\(name\)/);
  // the id card, the jargon sentence and the second "Members" card are gone
  assert.doesNotMatch(source, /summary-grid|metric-card|\.slug\b|Resolved from the current console session/);
  assert.equal((source.match(/>Members</g) ?? []).length, 1);
});

test("meshing settings name the team's standard, the scope and the notes rule, and nothing else", () => {
  const source = dashboardSource("settings/meshing/page.tsx");

  assert.match(source, /<h1 className="page__title">Meshing<\/h1>/);
  assert.match(source, /<p className="page__intro">\{SCOPE\}<\/p>/);
  assert.match(source, /title="We couldn't load your meshing standard"/);
  // no summary cards and no per-field controls: one box, the one Shell elements switch, its line, Save and Clear
  assert.doesNotMatch(source, /summary-grid|metric-card/);
  const view = readFileSync(new URL("./meshing-standard-view.tsx", import.meta.url), "utf8");
  assert.doesNotMatch(view, /<input|<select/);
  assert.equal((view.match(/<button/g) ?? []).length, 3);   // Save, Clear and the switch's one mapped choice
  assert.equal((view.match(/role="radiogroup"/g) ?? []).length, 1);
});
