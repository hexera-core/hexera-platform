// Responsibility: Pin the console's repair words (public/static/js/core/repair_words.js) on the two honesty bugs
//                 the owner saw in prod on 0057_00578564: the lane's problem count must be the result's, and the
//                 result's tick is earned only by a part repaired outright that meshes with Hexera's own mesher.
// Boundaries: pure functions only - the module is plain ESM with no DOM; the browser tier (tests/ui) draws them.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

type Headline = { cls: string; head: string; sub: string };
type Line = { text: string; total: number | null; more: number | null };
type Words = {
  headlineOf: (r: unknown, o?: { hasFile?: boolean | null; meshed?: boolean | null }) => Headline;
  progressLine: (ev: unknown) => Line;
  foundWords: (total: number, later?: number) => string;
  meshersLine: (r: unknown, o?: { meshed?: boolean }) => string;
  isPlain: (t: string) => boolean;
  summaryParagraph: (r: unknown) => string;
  flagLines: (r: unknown) => string[];
};

const STATIC = new URL("../../../public/static/", import.meta.url);
const load = async (): Promise<Words> =>
  (await import(new URL("js/core/repair_words.js", STATIC).href)) as Words;

const problem = (n: number, status: string) => ({ id: `p${n}`, type: "close_faces", status });
const prodRun = {
  choice: "standalone", outcome: "partly_repaired", meshes_with_hexera: false, meshers_passing: null,
  meshers_total: null,
  problems: [problem(1, "fixed"), problem(2, "fixed"), problem(3, "fixed"), problem(4, "not_fixed"),
    problem(5, "left_as_is")],
};

test("a partly repaired part that didn't mesh with Hexera is a warning that says so", async () => {
  const W = await load();
  const h = W.headlineOf(prodRun, { hasFile: true, meshed: null });
  assert.equal(h.cls, "warn");
  assert.equal(h.head, "CAD partly repaired.");
  assert.equal(h.sub, "3 of 5 problems fixed. Didn't mesh with Hexera yet. Your repaired STEP file is ready.");
  assert.equal(W.meshersLine(prodRun), "Didn't mesh with Hexera yet.");
  assert.ok(W.isPlain(h.sub) && W.isPlain(W.meshersLine(prodRun)));
});

test("only a part repaired outright, that meshes with Hexera, earns the tick", async () => {
  const W = await load();
  const clean = { outcome: "repaired", choice: "standalone", meshes_with_hexera: true,
    problems: [problem(1, "fixed")] };
  const h = W.headlineOf(clean, { hasFile: true });
  assert.equal(h.cls, "pass");
  assert.equal(h.sub, "All 1 problem fixed. Meshes with Hexera. Your repaired STEP file is ready.");
  assert.equal(W.meshersLine(clean), "Meshes with Hexera.");
  const refused = W.headlineOf({ ...clean, meshes_with_hexera: false });
  assert.equal(refused.cls, "warn");
  assert.ok(refused.sub.includes("Didn't mesh with Hexera yet."), refused.sub);
  assert.equal(W.headlineOf({ ...clean, problems: [problem(1, "fixed"), problem(2, "left_as_is")] }).cls, "warn");
  assert.equal(W.headlineOf({ outcome: "unchanged", problems: [] }).cls, "info");
  assert.equal(W.headlineOf({ outcome: "unchanged", problems: [problem(1, "left_as_is")] }).cls, "warn");
  // a cancelled or failed run built no mesh: the card never says the CAD was meshed
  for (const meshed of [true, false, null]) {
    assert.equal(W.headlineOf({ outcome: "unchanged", problems: [] }, { meshed }).sub, "Your CAD needed no repair.");
  }
  assert.equal(W.headlineOf({ outcome: "unrepairable", problems: [problem(1, "not_fixed")] }).cls, "fail");
  // a mesh was in fact built: it meshes with Hexera, never "didn't mesh" under a mesh that is ready
  const meshing = { ...prodRun, choice: "meshing" };
  const built = W.headlineOf(meshing, { meshed: true });
  assert.ok(built.sub.includes("Meshes with Hexera.") && !built.sub.includes("Didn't mesh"), built.sub);
  assert.equal(W.meshersLine(meshing, { meshed: true }), "Meshes with Hexera.");
  assert.equal(W.meshersLine(meshing), "Didn't mesh with Hexera yet.");
  // ...and a part that didn't mesh never also claims a mesh was built from it
  assert.ok(!W.headlineOf(meshing).sub.includes("The mesh was built"), W.headlineOf(meshing).sub);
  // a repair-only run built no mesh, whatever its pass says
  assert.equal(W.meshersLine(prodRun, { meshed: true }), "Didn't mesh with Hexera yet.");
});

test("a result stored before the Hexera mesher judged it still reads in the new words", async () => {
  const W = await load();
  // no meshes_with_hexera: every tool of the old panel passing counts as meshing
  const old = { choice: "standalone", outcome: "repaired", meshers_passing: 4, meshers_total: 4,
    problems: [problem(1, "fixed")] };
  const h = W.headlineOf(old, { hasFile: true });
  assert.equal(h.cls, "pass");
  assert.ok(h.sub.includes("Meshes with Hexera."), h.sub);
  assert.equal(W.meshersLine(old), "Meshes with Hexera.");
  const oldRefused = { ...old, meshers_passing: 1 };
  assert.equal(W.headlineOf(oldRefused).cls, "warn");
  assert.equal(W.meshersLine(oldRefused), "Didn't mesh with Hexera yet.");
  // nothing known about meshing: nothing is said about it
  const unknown = { choice: "standalone", outcome: "repaired", problems: [problem(1, "fixed")] };
  assert.equal(W.meshersLine(unknown), "");
  assert.ok(!/mesh/i.test(W.headlineOf(unknown, { hasFile: true }).sub), W.headlineOf(unknown).sub);
});

test("no repair words ever count meshing tools", async () => {
  const W = (await load()) as Words & {
    repairKeyNumbers: (r: unknown) => { k: string; v: string; sub?: string; bad?: boolean }[];
  };
  const runs = [prodRun, { ...prodRun, choice: "meshing" }, { ...prodRun, meshes_with_hexera: true },
    { ...prodRun, meshes_with_hexera: undefined, meshers_passing: 1, meshers_total: 4 },
    { ...prodRun, meshes_with_hexera: undefined, meshers_passing: 4, meshers_total: 4, outcome: "repaired" },
    { ...prodRun, flags: ["meshers_failing"] }];
  for (const r of runs) {
    const said = [
      ...[true, false, null].flatMap((meshed) => Object.values(W.headlineOf(r, { meshed, hasFile: true }))),
      W.meshersLine(r), W.meshersLine(r, { meshed: true }), ...W.flagLines(r),
      ...W.repairKeyNumbers(r).flatMap((x) => [x.k, x.v, x.sub ?? ""]),
    ].join(" | ");
    assert.ok(!/meshing tools?|of 4|meshers passing|every mesher|any mesher/i.test(said), said);
  }
});

test("a repair waiting for review, or not applied, is never a tick", async () => {
  const W = await load();
  // slug crsv5ux, 29 Nov: the broader repair fixed all 4, moved a face 0.921 mm, and was parked for review - the panel
  // showed a green tick and "CAD repaired" with no file kept
  const parked = { choice: "standalone", outcome: "repaired", meshers_passing: 4, meshers_total: 4,
    max_change_mm: 0.921, review_threshold_mm: 0.1, waiting_for_review: true, applied: false,
    problems: [problem(1, "fixed"), problem(2, "fixed"), problem(3, "fixed"), problem(4, "fixed")] };
  const h = W.headlineOf(parked, { hasFile: false });
  assert.equal(h.cls, "warn");
  assert.equal(h.head, "Waiting for your review.");
  assert.ok(h.sub.includes("4 of 4 problems fixed, but some changes are larger than we apply without your approval"));
  assert.ok(h.sub.includes("changes over 0.1 mm need your review"));
  assert.ok(h.sub.includes("Your original file is unchanged"));
  assert.ok(W.isPlain(h.sub.replace(/[()]/g, "")));
  // parked for a volume or size change, with every face inside the threshold: no movement reason is claimed
  const byVolume = W.headlineOf({ ...parked, max_change_mm: 0.02, flags: ["volume_changed"] });
  assert.equal(byVolume.cls, "warn");
  assert.ok(byVolume.sub.includes("the repair needs your approval before we apply it"), byVolume.sub);
  assert.ok(!byVolume.sub.includes("larger than") && !byVolume.sub.includes("need your review"), byVolume.sub);
  const notApplied = W.headlineOf({ ...parked, waiting_for_review: false });
  assert.equal(notApplied.cls, "warn");
  assert.equal(notApplied.head, "Repair not applied.");
  // the lane's last line is the server's own waiting words, not "4 of 4 fixed"
  const last = W.progressLine({ type: "repair_progress", step: "done", problem_total: 4, problems_fixed: 4,
    text: "Some fixes change your part more than is applied without your approval: they are waiting for your review" });
  assert.ok(last.text.endsWith("waiting for your review"));
});

test("the warning and neutral headlines are drawn without a tick", () => {
  const panel = readFileSync(new URL("js/viewer/result_panel.js", STATIC), "utf8");
  const icon = (k: string) => (panel.match(new RegExp(`^\\s*${k}: '(<svg[^']*)'`, "m")) || [])[1];
  assert.ok(icon("pass") && icon("warn") && icon("info"));
  assert.notEqual(icon("warn"), icon("pass"));
  assert.notEqual(icon("info"), icon("pass"));
  const css = readFileSync(new URL("css/theme.css", STATIC), "utf8");
  assert.match(css, /\.rp-verdict\.warn \.rp-vm\{[^}]*var\(--warn\)/);
});

test("the largest change is shown against the review threshold, never as a cap", async () => {
  const W = (await load()) as Words & {
    repairKeyNumbers: (r: unknown) => { k: string; v: string; sub?: string; bad?: boolean }[];
  };
  // the owner's screenshot: "Largest change 1.78e-15 mm, allowed 0.1 mm" read like a hard limit
  const tiny = W.repairKeyNumbers({ max_change_mm: 1.78e-15, allowed_change_mm: 0.1, problems: [] })
    .find((x) => x.k === "Largest change");
  assert.equal(tiny?.sub, "changes over 0.1 mm need your review");
  // a change past the threshold went to review: it is not drawn as a failure
  const big = W.repairKeyNumbers({ max_change_mm: 0.4, allowed_change_mm: 0.1, problems: [] })
    .find((x) => x.k === "Largest change");
  assert.ok(!big?.bad);
  // the threshold the API names as the review's own (repair_result.review_threshold_mm) wins over the older field
  const named = W.repairKeyNumbers({ max_change_mm: 0.4, allowed_change_mm: 0.1, review_threshold_mm: 0.25,
    problems: [] }).find((x) => x.k === "Largest change");
  assert.equal(named?.sub, "changes over 0.25 mm need your review");
});

test("a later check that finds more grows the count and says so", async () => {
  const W = await load();
  const first = W.progressLine({ type: "repair_progress", step: "checking", problem_total: 1 });
  assert.equal(first.text, "Found 1 problem to fix");
  assert.equal(first.more, null);
  const later = W.progressLine({ type: "repair_progress", step: "checking", problem_total: 3, problems_new: 2 });
  assert.equal(later.text, "Found 2 more problems");
  assert.equal(later.total, 3);
  assert.equal(later.more, 2);
  const none = W.progressLine({ type: "repair_progress", step: "checking", problem_total: 3, problems_new: 0 });
  assert.equal(none.text, "Checked again: no new problems");
  assert.equal(W.foundWords(5, 4), "Found 5 problems to fix — 4 of them on a later check");
  assert.equal(W.foundWords(1, 0), "Found 1 problem to fix");
});

test("a repair step that is no problem's turn is said in its own plain words", async () => {
  const W = await load();
  const step = W.progressLine({ type: "repair_progress", step: "repairing", text: "Lining up parts that should touch" });
  assert.equal(step.text, "Lining up parts that should touch");
  // a turn with a type is still numbered from the typed fields, whatever its text
  const turn = W.progressLine({ type: "repair_progress", step: "repairing", problem_type: "close_faces",
    problem_index: 2, problem_total: 3, text: "Lining up parts that should touch" });
  assert.equal(turn.text, "Repairing a thin gap — problem 2 of 3");
  // a leaking text is never shown: the plain default is
  const leak = W.progressLine({ type: "repair_progress", step: "repairing", text: "tournament heat 3" });
  assert.equal(leak.text, "Repairing a problem");
});

test("the repair's one-paragraph summary is shown only when every sentence is plain", async () => {
  const W = await load();
  const said = "We removed two tiny rounded edges and joined two overlapping pieces so your part can be meshed. "
    + "Its shape, size and design are unchanged.";
  assert.equal(W.summaryParagraph({ summary: `  ${said.replace(". ", ".\n\n")} ` }), said);
  assert.equal(W.summaryParagraph({ summary: "The union_volume metric failed." }), "");
  assert.equal(W.summaryParagraph({}), "");
  const long = `We repaired the part. ${"Its overall shape, size, holes, mounting faces and every design feature you drew ".repeat(3)}are unchanged.`;
  assert.ok(long.split(". ")[1].length > 240 && W.summaryParagraph({ summary: long }) === long);
  assert.ok(W.flagLines({ flags: ["changes_significant"] })[0].startsWith("Changes may be significant."));
});
