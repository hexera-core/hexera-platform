import assert from "node:assert/strict";
import test from "node:test";

import { memberName, organisationIntro, organisationName } from "./organisation";

const OWNER = { email: "areen@example.com", name: "Areen", role: "owner" };

test("the company typed at sign-up is the organisation's name", () => {
  assert.equal(organisationName({ name: "Acme Aero" }, [OWNER], OWNER.email), "Acme Aero");
  assert.equal(organisationIntro("Acme Aero"), "Acme Aero. Everyone in it shares runs, credits and billing.");
});

test("an email is never shown as the organisation's name", () => {
  // no company at sign-up: the API names the organisation after its owner's address
  assert.equal(organisationName({ name: "areen@example.com" }, [OWNER], OWNER.email), null);
  assert.equal(organisationName({ name: "Areen@Example.com " }, [OWNER], OWNER.email), null);
  assert.equal(organisationName({ name: "" }, [OWNER], OWNER.email), null);
  // a degraded read has no organisation at all
  assert.equal(organisationName(null, [OWNER], OWNER.email), null);
  assert.equal(organisationIntro(null), "Everyone in your organisation shares runs, credits and billing.");
});

test("a member known only by email is not listed under Name as well", () => {
  assert.equal(memberName(OWNER), "Areen");
  assert.equal(memberName({ email: "a@b.c", name: "a@b.c", role: "member" }), null);
  assert.equal(memberName({ email: "a@b.c", name: " ", role: "member" }), null);
});
