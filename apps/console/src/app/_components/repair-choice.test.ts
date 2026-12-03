// Responsibility: Pin the geometry check's "Mesh my file as uploaded (skip CAD repair)" box
//                 (public/static/js/render/repair_choice.js): offered on every CAD form, off by default, with one line
//                 of help; ticked when the run's choice is already "off", and then the repair options stand aside.
// Boundaries: the markup only - the module is plain ESM; the browser tier (tests/ui) clicks it.
import assert from "node:assert/strict";
import test from "node:test";

type Choice = { repairChoiceHtml: (p: unknown) => string };
type Words = { AS_UPLOADED: { label: string; help: string }; SKIPPED_LINE: string;
  headlineOf: (r: unknown) => { cls: string; head: string; sub: string } };

const STATIC = new URL("../../../public/static/", import.meta.url);
const choice = async (): Promise<Choice> =>
  (await import(new URL("js/render/repair_choice.js", STATIC).href)) as Choice;
const words = async (): Promise<Words> =>
  (await import(new URL("js/core/repair_words.js", STATIC).href)) as Words;

const box = (html: string) => /<input type="checkbox" class="rc-asis-box"[^>]*>/.exec(html)?.[0] ?? "";

test("the form offers a 'mesh as uploaded' box, off by default, with one line of help", async () => {
  const { repairChoiceHtml } = await choice();
  const { AS_UPLOADED } = await words();
  const html = repairChoiceHtml({});
  assert.equal(AS_UPLOADED.label, "Mesh my file as uploaded (skip CAD repair)");
  assert.ok(html.includes(AS_UPLOADED.label) && html.includes(AS_UPLOADED.help));
  assert.ok(box(html), "the box is drawn");
  assert.ok(!box(html).includes("checked"), "the box is off by default");
  assert.ok(!/value="off"/.test(html), "Mesh only is the box, not a third radio");
  assert.ok(/value="meshing" checked/.test(html), "Repair + mesh stays the default");
});

test("a run already set to skip repair shows the box ticked and the repair options disabled", async () => {
  const { repairChoiceHtml } = await choice();
  const html = repairChoiceHtml({ repair_goal: "off" });
  assert.ok(box(html).includes("checked"));
  assert.ok(/value="meshing" checked disabled/.test(html) && /value="standalone" disabled/.test(html));
  assert.ok(/class="rc-auto-box"[^>]* disabled/.test(html), "nothing to accept when nothing is repaired");
});

test("a run that skipped repair says so plainly in its result", async () => {
  const { headlineOf, SKIPPED_LINE } = await words();
  assert.equal(SKIPPED_LINE, "Repair skipped at your request; meshing your file as uploaded.");
  assert.deepEqual(headlineOf({ choice: "off" }), { cls: "info", head: "Repair skipped.", sub: SKIPPED_LINE });
});
