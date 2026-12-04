import assert from "node:assert/strict";
import test from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import {
  attemptsWords,
  formatDuration,
  meshKindWords,
  runTitle,
  statusClass,
  statusLabel,
  verdictWords,
} from "./run-status";
import { RunStatusMark } from "./run-status-mark";

test("the runs table's status cell: one word, the mark, and the meaning on hover", () => {
  const notes = renderToStaticMarkup(
    createElement(RunStatusMark, { reviewOutcome: "passed_with_notes", status: "succeeded" }),
  );
  assert.equal(
    notes,
    '<span class="status status--warn" title="Passed, with notes">Ready<span class="sr-only">, Passed, with notes</span></span>',
  );
  const clean = renderToStaticMarkup(createElement(RunStatusMark, { reviewOutcome: "passed", status: "succeeded" }));
  assert.match(clean, /^<span class="status status--ok" title="Passed">Ready/);
  // a status whose word already says it all gets no title
  const running = renderToStaticMarkup(createElement(RunStatusMark, { status: "running" }));
  assert.equal(running, '<span class="status status--run">Running</span>');
});

test("more than one attempt is said in plain words, one attempt says nothing", () => {
  assert.equal(attemptsWords(1), null);
  assert.equal(attemptsWords(0), null);
  assert.deepEqual(attemptsWords(2), { short: "2 attempts", title: "Hexera tried 2 times to build this mesh." });
});

test("statusClass maps each terminal state to its own mark", () => {
  assert.equal(statusClass("succeeded"), "status status--ok");
  assert.equal(statusClass("failed"), "status status--fail");
  assert.equal(statusClass("running"), "status status--run");
});

test("statusClass falls back to the neutral mark for a state it does not know", () => {
  // JobStatus can gain a member without this file changing. An unknown state must render as a
  // neutral row, never crash the table.
  assert.equal(statusClass("some_future_state"), "status");
  assert.equal(statusClass(""), "status");
});

test("formatDuration reports a finished run in whole units", () => {
  assert.equal(formatDuration("2026-09-10T09:00:00Z", "2026-09-10T09:04:30Z"), "4m 30s");
  assert.equal(formatDuration("2026-09-10T09:00:00Z", "2026-09-10T11:30:00Z"), "2h 30m");
  assert.equal(formatDuration("2026-09-10T09:00:00Z", "2026-09-10T09:00:12Z"), "12s");
});

test("formatDuration reports an unfinished or unstarted run as an em dash", () => {
  assert.equal(formatDuration("2026-09-10T09:00:00Z", null), "—");
  assert.equal(formatDuration(null, "2026-09-10T09:00:00Z"), "—");
  assert.equal(formatDuration(null, null), "—");
});

test("formatDuration does not report a negative duration", () => {
  // Clock skew between the API host and the worker can end a job before it starts on paper.
  assert.equal(formatDuration("2026-09-10T09:00:10Z", "2026-09-10T09:00:00Z"), "—");
});

test("runTitle uses the study label when the run has one", () => {
  assert.equal(runTitle({ task_label: "NACA 0012 tunnel", is_rerun: false }), "NACA 0012 tunnel");
});

test("runTitle names an unlabelled re-review instead of calling it untitled", () => {
  // A dispute creates a fresh job with no conversation linked, so its label is always null.
  // Without this every re-review in the list read as an indistinguishable "Untitled study".
  assert.equal(runTitle({ task_label: null, is_rerun: true }), "Re-review of an earlier run");
});

test("runTitle still says untitled for a genuinely unlabelled first run", () => {
  assert.equal(runTitle({ task_label: null, is_rerun: false }), "Untitled run");
});

test("runTitle is the uploaded file's name when the run has one (P-02, P-33)", () => {
  const run = { task_label: "elbow internal flow", geometry_filename: "elbow_90.step" };
  assert.equal(runTitle({ ...run, is_rerun: false }), "elbow_90.step");
  assert.equal(runTitle({ ...run, is_rerun: true }), "Re-review of elbow_90.step");
  assert.equal(runTitle({ ...run, geometry_filename: "  " }), "elbow internal flow");
});

test("the kind of mesh reads as a short tag, and nothing for a kind the list does not know", () => {
  assert.equal(meshKindWords("cfd_external"), "CFD external");
  assert.equal(meshKindWords("cfd_internal"), "CFD internal");
  assert.equal(meshKindWords("fea_solid"), "FEA solid");
  assert.equal(meshKindWords("shell"), "Shell");
  assert.equal(meshKindWords("fea"), "FEA");
  assert.equal(meshKindWords(null), "");
  assert.equal(meshKindWords("something_new"), "");
});

test("a run delivered with notes or concerns never wears a plain pass's mark", () => {
  // the word stays "Ready"; the mark and its title tell the three apart at a glance
  assert.equal(statusLabel("succeeded"), "Ready");
  assert.equal(statusClass("succeeded", "passed"), "status status--ok");
  assert.equal(statusClass("succeeded", null), "status status--ok");
  assert.equal(statusClass("succeeded", "passed_with_notes"), "status status--warn");
  assert.equal(statusClass("succeeded", "delivered_with_concerns"), "status status--warn");
  assert.equal(statusClass("succeeded", "review_inconclusive"), "status status--warn");
  // WORD-tmp1: a typed ask the mesh did not meet is never a plain pass
  assert.equal(statusClass("succeeded", "asks_not_met"), "status status--warn");
  assert.equal(verdictWords("succeeded", "asks_not_met"), "Delivered, but not everything you asked for was met");
  assert.equal(statusClass("failed", "wrong_problem"), "status status--fail");
  assert.equal(verdictWords("succeeded", "passed"), "Passed");
  assert.equal(verdictWords("succeeded", null), "Passed");
  assert.equal(verdictWords("succeeded", "passed_with_notes"), "Passed, with notes");
  assert.equal(verdictWords("succeeded", "delivered_with_concerns"), "Delivered with concerns");
  assert.equal(verdictWords("failed", "wrong_problem"), "Failed: the mesh did not fit the request");
  assert.equal(verdictWords("failed"), "Failed");
  assert.equal(verdictWords("running"), "Running");
  assert.equal(statusLabel("failed"), "Failed");
  assert.equal(statusLabel("running"), "Running");
  assert.equal(statusLabel("cancelled"), "Cancelled");
  assert.equal(statusLabel("pending_review"), "Needs your review");
  assert.equal(statusClass("pending_review"), "status status--wait");
  assert.equal(statusLabel("some_new_state"), "Some new state");
});
