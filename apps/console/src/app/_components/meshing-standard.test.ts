import assert from "node:assert/strict";
import test from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import {
  APPLIES,
  EMPTY_HINT,
  MAX_CHARS,
  SCOPE,
  SHELL_LABEL,
  SHELL_OPTIONS,
  type MeshingStandard,
  type ShellElements,
  isNotApplied,
  rowsFor,
  saveFailureMessage,
  savedBy,
  shellChoiceLine,
  shellElementsOf,
  shellElementsSet,
  statusLine,
} from "./meshing-standard";
import { MeshingStandardView } from "./meshing-standard-view";

const CRITERIA = "Global Mesh Size = 10 mm\nAspect Ratio < 4.0 (1% between 4.0 and 6.0 is acceptable)\nNastran deck";

function standard(over: Partial<MeshingStandard> = {}): MeshingStandard {
  return {
    text: CRITERIA,
    lines: [
      "Global element size 10 mm.",
      "Aspect ratio under 4 (up to 1% of elements between 4 and 6).",
      'Not applied: "Nastran deck" - no mesh setting of ours matches it yet.',
    ],
    status: "read",
    updated_by: "engineer@example.com",
    updated_at: "2026-11-11T09:30:00+00:00",
    ...over,
  };
}

const EMPTY: MeshingStandard = { text: "", lines: [], status: "empty", updated_by: null, updated_at: null };

function render(
  saved: MeshingStandard,
  over: { draft?: string; busy?: boolean; error?: string | null; kind?: ShellElements; kindSet?: boolean } = {},
) {
  return renderToStaticMarkup(
    createElement(MeshingStandardView, {
      busy: over.busy ?? false,
      draft: over.draft ?? saved.text,
      error: over.error ?? null,
      kind: over.kind,
      kindSet: over.kindSet,
      saved,
    }),
  );
}

// ------------------------------------------------------------------ the words ------------------------------------
test("the page says whose standard it is and which runs it is used on, in one line each", () => {
  assert.equal(SCOPE, "One standard for your whole team, shared by everyone in this organisation.");
  // the routes that read it: the FEA route (solid and shell) and the flow route, each line for its own kind
  assert.equal(
    APPLIES,
    "Used on solid, shell and CFD runs. A line written for one kind of mesh, like a shell size, counts only for " +
      "that kind. What you write in a run's notes wins for that run.",
  );
  assert.match(EMPTY_HINT, /^No standard saved yet\. /);
  assert.match(EMPTY_HINT, /for example "Global mesh size 10 mm"/);
});

test("an unread standard is saved and said so; a read one lets its lines speak", () => {
  assert.equal(
    statusLine(standard({ status: "unread", lines: [] })),
    "Saved. We couldn't read it just now, so each run reads it when it starts.",
  );
  assert.equal(statusLine(standard()), null);
  assert.equal(statusLine(EMPTY), null);
  assert.equal(statusLine(standard({ lines: [] })), "Saved. Nothing in it is a mesh setting we can apply.");
});

test("who saved it and when, in plain words", () => {
  assert.equal(savedBy(standard()), "Saved 11 Nov 2026 by engineer@example.com.");
  assert.equal(savedBy(standard({ updated_by: null })), "Saved 11 Nov 2026.");
  assert.equal(savedBy(EMPTY), null);
  assert.equal(savedBy(standard({ updated_at: "not a date" })), null);
});

test("a failed save says what happened without inventing a cause", () => {
  assert.equal(saveFailureMessage(403), "Only a console session can change the standard.");
  assert.equal(saveFailureMessage(404), "Your account has no organisation to hold a standard.");
  assert.equal(saveFailureMessage(422), "That is longer than 8,000 characters. Shorten it and save again.");
  assert.equal(saveFailureMessage(500), "Could not save just now. Try again.");
  assert.equal(saveFailureMessage(0), "Could not save just now. Try again.");
  assert.equal(MAX_CHARS, 8000);
});

test("the box shows a whole pasted criteria list, within reason", () => {
  assert.equal(rowsFor(""), 8);
  assert.equal(rowsFor("a\nb\nc\nd\ne\nf\ng\nh\ni\nj\nk\nl"), 13);
  assert.equal(rowsFor("x\n".repeat(60)), 24);
});

test("a not-applied line is told apart from a line that applies", () => {
  assert.equal(isNotApplied('Not applied: "Nastran deck" - no mesh setting of ours matches it yet.'), true);
  assert.equal(isNotApplied("Global element size 10 mm."), false);
});

// ------------------------------------------------------------------ the page, rendered ---------------------------
test("a read standard shows the box, the line, Save and Clear, and every line exactly as a run says it", () => {
  const html = render(standard());
  assert.match(html, /<span class="label">Your meshing standard<\/span>/);
  assert.match(html, /<textarea[^>]*name="text"[^>]*>Global Mesh Size = 10 mm/);
  assert.match(html, /maxLength="8000"/);
  assert.match(html, /Used on solid, shell and CFD runs\./);
  assert.match(html, /What you write in a run&#x27;s notes wins for that run\./);
  assert.doesNotMatch(html, /placeholder=/, "no example text inside the box");
  assert.doesNotMatch(html, /No standard saved yet/, "a saved standard is not called empty");
  assert.match(html, />What we understood</);
  assert.match(html, /<li>Global element size 10 mm\.<\/li>/);
  assert.match(html, /<li>Aspect ratio under 4 \(up to 1% of elements between 4 and 6\)\.<\/li>/);
  assert.match(html, /<li style="color:var\(--text-muted\)">Not applied: &quot;Nastran deck&quot; - no mesh setting/);
  assert.match(html, /Saved 11 Nov 2026 by engineer@example\.com\./);
  // nothing else: Save, Clear and the one switch's two choices; no per-field controls
  assert.equal((html.match(/<button/g) ?? []).length, 4);
  assert.equal((html.match(/role="radio"/g) ?? []).length, 2);
  assert.match(html, />Save<\/button>/);
  assert.match(html, />Clear<\/button>/);
  assert.doesNotMatch(html, /<input|<select/);
});

test("Save waits for a change, and says it is saving while the reader reads", () => {
  assert.match(render(standard()), /<button class="btn btn--gold" disabled="" type="submit">Save<\/button>/);
  const edited = render(standard(), { draft: `${CRITERIA}\nJacobian > 0.6` });
  assert.match(edited, /<button class="btn btn--gold" type="submit">Save<\/button>/);
  assert.doesNotMatch(edited, /Saved 11 Nov 2026/, "an unsaved edit is not shown as saved");
  const busy = render(standard(), { busy: true, draft: `${CRITERIA}\nJacobian > 0.6` });
  assert.match(busy, />Saving…<\/button>/);
  assert.match(busy, /<textarea[^>]*disabled=""/);
});

test("with nothing saved the box is empty and one line outside it says so", () => {
  const html = render(EMPTY);
  // nothing grey inside the box that could pass for a saved standard
  assert.doesNotMatch(html, /placeholder=/);
  assert.match(html, /<textarea[^>]*><\/textarea>/);
  assert.match(html, /<\/label><p class="page__sub">No standard saved yet\./);
  assert.doesNotMatch(html, /What we understood/);
  // and the switch picks nothing: no choice is in force from it
  assert.doesNotMatch(html, /aria-checked="true"/);
  assert.match(html, /Not set\. Shell runs use quads unless your rules or notes say otherwise\./);
  assert.match(html, />Clear<\/button>/);
  assert.match(html, /<button class="btn" disabled="" type="button">Clear<\/button>/);
});

test("an unread standard says it was saved and will be read at run time", () => {
  const html = render(standard({ status: "unread", lines: [] }));
  assert.doesNotMatch(html, /What we understood/, "nothing was understood yet");
  assert.match(html, /Saved\. We couldn&#x27;t read it just now, so each run reads it when it starts\./);
  assert.doesNotMatch(html, /<ul/);
});

test("a failed save is shown where the user is looking", () => {
  const html = render(standard(), { error: saveFailureMessage(500) });
  assert.match(html, /<div class="auth__error" role="status">Could not save just now\. Try again\.<\/div>/);
});

// ------------------------------------------------------------------ the one switch: Shell elements ---------------
test("the switch says Shell elements: Quads | Triangles, and whether a choice is saved", () => {
  assert.equal(SHELL_LABEL, "Shell elements");
  assert.deepEqual(SHELL_OPTIONS.map((o) => o.label), ["Quads", "Triangles"]);
  assert.equal(shellElementsOf(standard()), "quads");
  assert.equal(shellElementsOf(standard({ shell_elements: "triangles" })), "triangles");
  assert.equal(shellElementsSet(standard()), false);
  assert.equal(shellElementsSet(standard({ shell_elements_set: true })), true);
  assert.equal(shellElementsSet(standard({ shell_elements: "triangles" })), true);
  // never set: no choice shown as picked, and the line says what runs do instead
  const unset = render(standard());
  assert.match(unset, /<span class="label">Shell elements<\/span>/);
  assert.match(unset, /role="radiogroup"/);
  assert.doesNotMatch(unset, /aria-checked="true"/);
  assert.match(unset, /Not set\. Shell runs use quads/);
  // set: the saved choice is picked and said to be saved
  const quads = render(standard({ shell_elements: "quads", shell_elements_set: true }));
  assert.match(quads, /aria-checked="true"[^>]*data-kind="quads"/);
  assert.match(quads, /aria-checked="false"[^>]*data-kind="triangles"/);
  assert.match(quads, /Saved\. Used on shell runs\./);
  const tri = render(standard({ shell_elements: "triangles" }));
  assert.match(tri, /aria-checked="true"[^>]*data-kind="triangles"/);
  assert.equal(shellChoiceLine(true, true), "Not saved yet.");
});

test("a picked or flipped switch is a change to save, like an edited box", () => {
  const SAVE_ON = /<button class="btn btn--gold" type="submit">Save<\/button>/;
  const SAVE_OFF = /<button class="btn btn--gold" disabled="" type="submit">Save<\/button>/;
  assert.match(render(standard(), { kind: "triangles", kindSet: true }), SAVE_ON);
  // picking Quads on a never-set switch is a choice too: it is saved as set
  assert.match(render(standard(), { kind: "quads", kindSet: true }), SAVE_ON);
  assert.match(render(standard(), { kind: "quads", kindSet: true }), /Not saved yet\./);
  assert.match(render(standard(), { kind: "quads" }), SAVE_OFF);
  const savedQuads = standard({ shell_elements: "quads", shell_elements_set: true });
  assert.match(render(savedQuads, { kind: "quads", kindSet: true }), SAVE_OFF);
  assert.match(render(savedQuads, { kind: "triangles", kindSet: true }), SAVE_ON);
  assert.match(render(EMPTY, { kind: "triangles", kindSet: true }), SAVE_ON);
});
