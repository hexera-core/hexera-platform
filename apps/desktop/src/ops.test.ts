import assert from "node:assert/strict";
import test from "node:test";

import {
  classifyRunGroup,
  detectCompletedTransitions,
  extractRunIdFromUrl,
  formatRelativeAge,
  formatRunTitle,
  groupRuns,
  runDotKind,
  tabLabelForUrl,
  type OpsRun,
} from "./ops.ts";

const sampleRuns: OpsRun[] = [
  { id: "run-active-1", status: "running", task_label: "impeller.step", created_at: "2026-12-19T00:00:00Z" },
  { id: "run-done-1", status: "succeeded", task_label: "bracket.step", created_at: "2026-12-18T23:00:00Z" },
  {
    id: "run-warn-1",
    status: "succeeded",
    task_label: "manifold.iges",
    created_at: "2026-12-18T22:00:00Z",
    review_outcome: "delivered_with_concerns",
  },
  { id: "run-fail-1", status: "failed", task_label: null, is_rerun: true, created_at: "2026-12-18T21:00:00Z" },
];

test("classifyRunGroup and groupRuns split runs into active, completed, failed", () => {
  assert.equal(classifyRunGroup("running"), "active");
  assert.equal(classifyRunGroup("pending_review"), "active");
  assert.equal(classifyRunGroup("succeeded"), "completed");
  assert.equal(classifyRunGroup("failed"), "failed");

  const grouped = groupRuns(sampleRuns);
  assert.equal(grouped.active.length, 1);
  assert.equal(grouped.completed.length, 2);
  assert.equal(grouped.failed.length, 1);
});

test("runDotKind distinguishes live, ok, warn, bad, idle", () => {
  assert.equal(runDotKind("running"), "live");
  assert.equal(runDotKind("succeeded"), "ok");
  assert.equal(runDotKind("succeeded", "delivered_with_concerns"), "warn");
  assert.equal(runDotKind("failed"), "bad");
  assert.equal(runDotKind("cancelled"), "idle");
});

test("formatRunTitle uses task_label or short id and appends rerun tag", () => {
  assert.equal(formatRunTitle(sampleRuns[0]), "impeller.step");
  assert.equal(formatRunTitle(sampleRuns[3]), "Run run-fail (rerun)");
});

test("formatRelativeAge formats compact ages safely", () => {
  const now = Date.parse("2026-12-19T00:05:00Z");
  assert.equal(formatRelativeAge("2026-12-19T00:04:40Z", now), "now");
  assert.equal(formatRelativeAge("2026-12-19T00:00:00Z", now), "5m");
  assert.equal(formatRelativeAge("2026-12-18T21:05:00Z", now), "3h");
  assert.equal(formatRelativeAge("2026-12-17T00:05:00Z", now), "2d");
  assert.equal(formatRelativeAge(null, now), "");
});

test("detectCompletedTransitions notifies only when an active run finishes", () => {
  assert.deepEqual(detectCompletedTransitions([], sampleRuns), []);

  const updated: OpsRun[] = [
    { ...sampleRuns[0], status: "succeeded" },
    sampleRuns[1],
    sampleRuns[2],
    sampleRuns[3],
  ];
  const transitions = detectCompletedTransitions(sampleRuns, updated);
  assert.equal(transitions.length, 1);
  assert.equal(transitions[0].run.id, "run-active-1");
  assert.equal(transitions[0].outcome, "succeeded");
});

test("extractRunIdFromUrl and tabLabelForUrl map console routes cleanly", () => {
  assert.equal(extractRunIdFromUrl("https://console.hexera.ai/runs/run-active-1"), "run-active-1");
  assert.equal(extractRunIdFromUrl("https://console.hexera.ai/runs/new"), null);

  assert.equal(tabLabelForUrl("https://console.hexera.ai/runs/run-active-1", sampleRuns), "impeller.step");
  assert.equal(tabLabelForUrl("https://console.hexera.ai/runs/new", sampleRuns), "New Run");
  assert.equal(tabLabelForUrl("https://console.hexera.ai/runs", sampleRuns), "All Runs");
  assert.equal(tabLabelForUrl("https://console.hexera.ai/settings/meshing", sampleRuns), "Meshing Standard");
  assert.equal(tabLabelForUrl("https://console.hexera.ai/sign-in", sampleRuns), "Sign In");
});
