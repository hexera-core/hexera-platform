import assert from "node:assert/strict";
import test from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { SpendActivity } from "./billing-activity";
import {
  MORE_CREDITS,
  billingIntro,
  chargingNote,
  checkoutBanner,
  checkoutFailureMessage,
  creditCheckoutFailureMessage,
  extraCreditsLabel,
  extraCreditsUnavailable,
  isPaying,
  isStripeUrl,
  planChangeFailureMessage,
  planLabel,
  planTerms,
  portalFailureMessage,
  subscriptionSummary,
  type Catalogue,
  type Subscription,
} from "./billing";

const NOW = new Date("2026-09-26T12:00:00Z");

function sub(over: Partial<Subscription> = {}): Subscription {
  return {
    plan: "starter",
    status: "active",
    current_period_end: "2026-10-26T12:00:00Z",
    included_credits: 1000,
    has_billing_account: true,
    ...over,
  };
}

test("a tier beside a dead status is not paying, matching the API's credit gate", () => {
  assert.equal(isPaying(sub()), true);
  assert.equal(isPaying(sub({ status: "past_due" })), true);
  // An operator-set invoiced tier carries no provider status.
  assert.equal(isPaying(sub({ status: "" })), true);
  assert.equal(isPaying(sub({ status: "canceled" })), false);
  assert.equal(isPaying(sub({ plan: "" })), false);
  assert.equal(isPaying(null), false);
});

test("an unsubscribed organisation is told its signup credits are a budget", () => {
  assert.match(subscriptionSummary(sub({ plan: "", status: "" }), NOW), /signup credits/);
});

test("a past-due subscription says runs keep working while the card is retried", () => {
  // The API keeps serving past_due; telling the customer otherwise would send them to support.
  assert.match(subscriptionSummary(sub({ status: "past_due" }), NOW), /keep working/);
});

test("an active subscription names its renewal date, and a stale date is not shown", () => {
  assert.match(subscriptionSummary(sub(), NOW), /^Renews on /);
  assert.equal(
    subscriptionSummary(sub({ current_period_end: "2026-01-01T00:00:00Z" }), NOW),
    "Active.",
  );
});

test("the success banner does not claim the plan is active before the webhook lands", () => {
  const banner = checkoutBanner("success");
  assert.equal(banner?.tone, "ok");
  // Nor that payment has arrived: a delayed payment method completes checkout before it settles.
  assert.match(banner?.text ?? "", /once Stripe confirms/);
  assert.doesNotMatch(banner?.text ?? "", /Payment received/);
  assert.match(checkoutBanner("cancelled")?.text ?? "", /Nothing was charged/);
  assert.equal(checkoutBanner(undefined), null);
  assert.equal(checkoutBanner("<script>"), null);
});

test("each checkout refusal the API documents has its own message", () => {
  const messages = [503, 400, 409, 500].map((status) => checkoutFailureMessage(status));
  assert.equal(new Set(messages).size, messages.length);
  assert.match(portalFailureMessage(409), /choose a plan first/);
});

test("only Stripe's hosted pages are followed", () => {
  assert.equal(isStripeUrl("https://checkout.stripe.com/c/pay/cs_test_123"), true);
  assert.equal(isStripeUrl("https://billing.stripe.com/p/session/abc"), true);
  assert.equal(isStripeUrl("http://checkout.stripe.com/c/pay"), false);
  assert.equal(isStripeUrl("https://checkout.stripe.com.evil.example/"), false);
  assert.equal(isStripeUrl("javascript:alert(1)"), false);
  assert.equal(isStripeUrl("not a url"), false);
});

test("plan names are shown capitalised, and none reads as 'No plan'", () => {
  assert.equal(planLabel("team"), "Team");
  assert.equal(planLabel(""), "No plan");
});

test("a second checkout refused as already-subscribed points to the portal", () => {
  assert.match(
    checkoutFailureMessage(409, "this organisation already has a subscription; switch plans from the Billing page"),
    /Switch/,
  );
  assert.match(checkoutFailureMessage(409, "this caller has no organisation to bill"), /no organisation/);
});

test("overage billing is promised only on a tier with a metered price", () => {
  const plan = {
    name: "starter", max_jobs_per_owner: 50, max_concurrent_jobs: 3, rate_limit_per_minute: 240,
    included_credits: 1000, purchasable: true,
  };
  assert.match(planTerms({ ...plan, overage_billed: true }), /billed at the end of the month/);
  assert.doesNotMatch(planTerms({ ...plan, overage_billed: false }), /billed/);
  assert.match(planTerms({ ...plan, purchasable: false }), /Invoiced/);
});

test("each plan-change refusal the API documents has its own message", () => {
  const messages = [503, 409, 400, 500].map((status) => planChangeFailureMessage(status));
  assert.equal(new Set(messages).size, messages.length);
  assert.match(planChangeFailureMessage(409), /Choose a plan/);
});

test("a configured credit pack is labelled by the credits it grants", () => {
  assert.equal(extraCreditsLabel({ credits_per_pack: 2500, purchasable: true }), "2,500 credits");
  assert.equal(extraCreditsUnavailable(null), true);
  assert.equal(extraCreditsUnavailable({ credits_per_pack: 2500, purchasable: false }), true);
  assert.equal(extraCreditsUnavailable({ credits_per_pack: 2500, purchasable: true }), false);
  assert.match(creditCheckoutFailureMessage(400), /Extra credits/);
});

function catalogue(plans: Catalogue["plans"]): Catalogue {
  return { plans, billing_enabled: true, extra_credits: null };
}

const TIER = {
  name: "starter", max_jobs_per_owner: 50, max_concurrent_jobs: 3,
  rate_limit_per_minute: 240, included_credits: 1000, purchasable: true,
};

test("the charging note promises overage billing only on a metered plan", () => {
  // The same line planTerms refuses to draw: no metered price, no "billed at month end" claim.
  assert.match(
    chargingNote(sub(), catalogue([{ ...TIER, overage_billed: true }])),
    /billed at the end of the month/,
  );
  assert.doesNotMatch(
    chargingNote(sub(), catalogue([{ ...TIER, overage_billed: false }])),
    /billed|invoiced/i,
  );
});

test("the charging note names the invoiced path for a non-purchasable tier", () => {
  assert.match(
    chargingNote(sub({ plan: "enterprise" }), catalogue([{ ...TIER, name: "enterprise", purchasable: false }])),
    /agreed with us and invoiced/,
  );
});

test("the charging note keeps only the charge rule when no plan applies", () => {
  for (const note of [
    chargingNote(null, catalogue([TIER])),
    chargingNote(sub({ status: "canceled" }), catalogue([{ ...TIER, overage_billed: true }])),
    chargingNote(sub(), null),
    chargingNote(sub({ plan: "unlisted" }), catalogue([TIER])),
  ]) {
    assert.match(note, /Credits are charged only for completed runs\./);
    assert.doesNotMatch(note, /billed at the end of the month|invoiced/);
  }
});

test("the page's first line says which plan the workspace is on, and promises nothing it cannot do", () => {
  assert.equal(billingIntro(sub()), "You are on the Starter plan.");
  assert.equal(billingIntro(sub({ plan: "", status: "" })), "You are using the credits your account started with.");
  assert.equal(billingIntro(null), "Your credits and what they were used for.");
  for (const line of [billingIntro(sub()), billingIntro(null), MORE_CREDITS.title, MORE_CREDITS.body]) {
    assert.doesNotMatch(line, /[Mm]anage the subscription|representative|unavailable/);
  }
  assert.equal(MORE_CREDITS.title, "Need more credits?");
  assert.equal(MORE_CREDITS.body, "Email us and we'll add credits or change your plan.");
});

test("the credits chart: the reader's days, whole names in the legend, and a scale with its unit", () => {
  const now = Date.now();
  const iso = (daysAgo: number) => new Date(now - daysAgo * 86_400_000).toISOString();
  const html = renderToStaticMarkup(
    createElement(SpendActivity, {
      entries: [
        { amount: -118, created_at: iso(1), key: "r1", label: "fixed-wing drone external flow · Dec 1" },
        { amount: -40, created_at: iso(2), key: "r2", label: "fixed-wing drone external flow · Nov 28" },
        { amount: 500, created_at: iso(2), key: "other", label: "Other" },
      ],
      range: 30,
      timeZone: "UTC",
    }),
  );
  assert.match(html, /<p class="page__sub">Credits used per day, [A-Z][a-z]{2} \d{1,2} to [A-Z][a-z]{2} \d{1,2}\.<\/p>/);
  assert.match(html, />fixed-wing drone external flow · Dec 1<\/span>/);
  assert.match(html, />fixed-wing drone external flow · Nov 28<\/span>/);
  assert.match(html, />118 credits<\/text>/);
  // the first day's label hangs inside the picture
  assert.match(html, /<text class="chart__label" text-anchor="start" x="4" y="194">/);
  assert.doesNotMatch(html, /ledger/);
});
