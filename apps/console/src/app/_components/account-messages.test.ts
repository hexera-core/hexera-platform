import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { MIN_PASSWORD, passwordFailure, passwordProblem } from "./account-messages";

test("a new password is typed twice and checked before anything is sent", () => {
  assert.equal(passwordProblem("", ""), "Enter a new password.");
  assert.equal(passwordProblem("short", "short"), `Use at least ${MIN_PASSWORD} characters.`);
  assert.equal(passwordProblem("long enough 1", "long enough 2"), "The two passwords don't match.");
  assert.equal(passwordProblem("long enough 1", "long enough 1"), null);
});

test("a failed change says what to do without guessing a cause", () => {
  assert.equal(passwordFailure("auth/requires-recent-login"), "Sign out and back in, then change your password.");
  assert.equal(passwordFailure("auth/network-request-failed"), "Could not change your password. Try again.");
});

test("the account page: no jargon label, name and password each with their own button", () => {
  const page = readFileSync(new URL("../(dashboard)/settings/account/page.tsx", import.meta.url), "utf8");
  assert.doesNotMatch(page, /Operator identity|Display name and password controls/);
  assert.match(page, /<AccountForm /);
  assert.match(page, /<PasswordForm \/>/);
  const form = readFileSync(new URL("./account-form.tsx", import.meta.url), "utf8");
  assert.match(form, /name="confirm"/);
  assert.match(form, />\s*\{busy \? "Saving…" : "Save name"\}/);
  assert.match(form, />\s*\{busy \? "Changing…" : "Change password"\}/);
  // the name form no longer sends a password
  const nameForm = form.slice(form.indexOf("export function AccountForm"), form.indexOf("/** A new password"));
  assert.doesNotMatch(nameForm, /updatePassword|name="password"/);
  // the delete box shows the address in its real case, not inside the capitals label
  const privacy = readFileSync(new URL("./privacy-panel.tsx", import.meta.url), "utf8");
  assert.match(privacy, /<span className="label">Type your email to confirm<\/span>/);
  assert.match(privacy, /placeholder=\{email\}/);
});
