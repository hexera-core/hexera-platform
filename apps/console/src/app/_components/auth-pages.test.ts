import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { authNavAction } from "./auth-nav-action";
import { SIGN_IN_GATE, signInHint } from "./sign-in-gate";

function source(relativePath: string): string {
  return readFileSync(new URL(relativePath, import.meta.url), "utf8");
}

test("the signed-out header never offers the page the user is already on", () => {
  assert.deepEqual(authNavAction("/sign-in"), { href: "/sign-up", label: "Create account" });
  assert.deepEqual(authNavAction("/sign-up"), { href: "/sign-in", label: "Sign in" });
  assert.deepEqual(authNavAction("/forgot-password"), { href: "/sign-in", label: "Sign in" });
  assert.deepEqual(authNavAction(null), { href: "/sign-in", label: "Sign in" });
});

test("a signed-out visit to a console page is told why it landed on sign-in", () => {
  assert.equal(SIGN_IN_GATE, "/sign-in?from=console");
  assert.equal(signInHint("console"), "Sign in to see your runs.");
  assert.equal(signInHint(undefined), null);
  assert.equal(signInHint("elsewhere"), null);
  // every dashboard gate sends the hint, never the bare form
  for (const page of [
    "layout.tsx",
    "runs/page.tsx",
    "runs/new/page.tsx",
    "runs/[jobId]/page.tsx",
    "settings/account/page.tsx",
    "settings/api-keys/page.tsx",
    "settings/billing/page.tsx",
    "settings/meshing/page.tsx",
    "settings/organization/page.tsx",
  ]) {
    const text = source(`../(dashboard)/${page}`);
    assert.doesNotMatch(text, /redirect\("\/sign-in"\)/, page);
    assert.match(text, /redirect\(SIGN_IN_GATE\)/, page);
  }
});

test("the signed-out pages name no vendor, promise minutes, and never ask for a work email", () => {
  const forgot = source("../(auth)/forgot-password/page.tsx");
  assert.doesNotMatch(forgot, /Identity Platform<|Identity Platform sends/);
  assert.match(forgot, /We&apos;ll email you a reset link\./);
  const signUp = source("../(auth)/sign-up/page.tsx");
  assert.doesNotMatch(signUp, /<em>hours<\/em>/);
  assert.match(signUp, /Your first mesh in <em>minutes<\/em>/);
  // personal addresses are welcome: the label must not suggest otherwise
  assert.doesNotMatch(source("./auth-forms.tsx"), /label="Work email"/);
});
