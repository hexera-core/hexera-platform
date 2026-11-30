// Responsibility: Pin the console's words for a repair change waiting for approval (public/static/js/core/repair_words.js):
//                 which reviews are change reviews, what the screen says, and what finishing it says will happen.
// Boundaries: pure functions only - the review screen that draws them is the browser tier's (tests/ui).
import assert from "node:assert/strict";
import test from "node:test";

type Review = { groups: { items: { origin: string; state?: string }[] }[] };
type Words = {
  isChangeReview: (r: unknown) => boolean;
  changeRunSaid: (groups: unknown) => string;
  CHANGE_WORDS: Record<string, string>;
  isPlain: (t: string) => boolean;
};

const STATIC = new URL("../../../public/static/", import.meta.url);
const load = async (): Promise<Words> =>
  (await import(new URL("js/core/repair_words.js", STATIC).href)) as Words;

const review = (...items: { origin: string; state?: string }[]): Review => ({ groups: [{ items }] });

test("a review of waiting repair changes is told apart from a review of unsure defects", async () => {
  const W = await load();
  assert.equal(W.isChangeReview(review({ origin: "change_review" }, { origin: "change_review" })), true);
  assert.equal(W.isChangeReview(review({ origin: "change_review" }, { origin: "triage" })), false);
  assert.equal(W.isChangeReview(review({ origin: "triage" })), false);
  assert.equal(W.isChangeReview({ groups: [] }), false);
  assert.equal(W.isChangeReview(null), false);
});

test("finishing the review says what the answers give: every change approved, or the original kept", async () => {
  const W = await load();
  const approved = W.changeRunSaid(review({ origin: "change_review", state: "accepted" }).groups);
  assert.match(approved, /repaired STEP will be ready/);
  for (const state of ["left", "open"]) {
    const kept = W.changeRunSaid(review({ origin: "change_review", state: "accepted" },
      { origin: "change_review", state }).groups);
    assert.match(kept, /Keeping your original file/);
  }
});

test("every word of the change review is plain and never says mesh", async () => {
  const W = await load();
  for (const [key, text] of Object.entries(W.CHANGE_WORDS)) {
    assert.ok(W.isPlain(text), `${key}: ${text}`);
    assert.doesNotMatch(text, /mesh/i, key);
  }
});

test("the answer for the rest of a group of changes approves or keeps the original, never 'fix'", async () => {
  const W = (await load()) as Words & { changeGroupWords: (n: number) => Record<string, string> };
  for (const n of [1, 4]) {
    const words = W.changeGroupWords(n);
    for (const [key, text] of Object.entries(words)) {
      assert.ok(W.isPlain(text), `${key}: ${text}`);
      assert.doesNotMatch(text, /\bfix|leave the rest|sample|mesh/i, key);
    }
  }
  assert.equal(W.changeGroupWords(4).approveRest, "Approve the other 4 changes");
  assert.equal(W.changeGroupWords(1).keepRest, "Keep my original for the other change");
});
