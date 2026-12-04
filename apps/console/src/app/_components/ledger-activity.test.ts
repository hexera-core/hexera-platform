import assert from "node:assert/strict";
import test from "node:test";

import {
  CHART_SOURCES,
  OLDER_RUNS,
  type RunRef,
  distinctLabels,
  spendByDay,
  spendSource,
  spendTotal,
} from "./ledger-activity";

const NOW = new Date("2026-11-10T18:00:00Z");

type Entry = { amount: number; created_at: string | null; source: string };

function entry(amount: number, day: string, source = "run-a"): Entry {
  return { amount, created_at: `${day}T12:00:00Z`, source };
}

const sourceOf = (e: Entry) => ({ key: e.source, label: e.source });

test("spendByDay buckets spend into UTC days and ignores grants", () => {
  const { days } = spendByDay(
    [entry(-12, "2026-11-09"), entry(-8, "2026-11-09"), entry(100, "2026-11-10")],
    sourceOf,
    NOW,
    5,
  );
  assert.equal(days.length, 5);
  assert.deepEqual(
    days.map((d) => [d.day, d.total]),
    [
      ["2026-11-06", 0],
      ["2026-11-07", 0],
      ["2026-11-08", 0],
      ["2026-11-09", 20],
      ["2026-11-10", 0],
    ],
  );
});

test("spendByDay skips entries outside the window or without a date", () => {
  const { days, sources } = spendByDay(
    [
      entry(-5, "2026-10-01"),
      { amount: -7, created_at: null, source: "run-a" },
      { amount: -3, created_at: "not a date", source: "run-a" },
    ],
    sourceOf,
    NOW,
    5,
  );
  assert.equal(spendTotal(days), 0);
  assert.deepEqual(sources, []);
});

test("spendByDay splits a day by source and ranks sources by spend", () => {
  const { days, sources } = spendByDay(
    [
      entry(-6, "2026-11-09", "run-a"),
      entry(-4, "2026-11-09", "run-b"),
      entry(-30, "2026-11-10", "run-b"),
    ],
    sourceOf,
    NOW,
    5,
  );
  assert.deepEqual(
    sources.map((s) => [s.key, s.amount]),
    [
      ["run-b", 34],
      ["run-a", 6],
    ],
  );
  const day = days[3];
  assert.equal(day.total, 10);
  // parts follow the ranked source order, not entry order
  assert.deepEqual(
    day.parts.map((p) => [p.key, p.amount]),
    [
      ["run-b", 4],
      ["run-a", 6],
    ],
  );
});

test("spendByDay merges the long tail past CHART_SOURCES into Other", () => {
  const entries = Array.from({ length: CHART_SOURCES + 2 }, (_, i) =>
    entry(-(i + 1), "2026-11-09", `run-${i}`),
  );
  const { days, sources } = spendByDay(entries, sourceOf, NOW, 5);
  assert.equal(sources.length, CHART_SOURCES + 1);
  const other = sources.at(-1);
  assert.equal(other?.key, "other");
  assert.equal(other?.amount, 2 + 1); // the two smallest sources
  const day = days[3];
  assert.equal(day.parts.at(-1)?.key, "other");
  assert.equal(day.total, entries.reduce((sum, e) => sum - e.amount, 0));
});

test("spendByDay keeps the resolver's label for the legend and tooltips", () => {
  const { sources, days } = spendByDay(
    [entry(-9, "2026-11-10", "deadbeef")],
    () => ({ key: "deadbeef", label: "Wing study" }),
    NOW,
    5,
  );
  assert.equal(sources[0].label, "Wing study");
  assert.equal(days.at(-1)?.parts[0].label, "Wing study");
});

test("spendByDay counts days in the reader's zone: the range never ends on tomorrow", () => {
  // 03:00 UTC on Dec 4 is still the evening of Dec 3 in New York
  const now = new Date("2026-12-04T03:00:00Z");
  const utc = spendByDay([], sourceOf, now, 30);
  assert.equal(utc.days.at(-1)?.label, "Dec 4");
  const local = spendByDay(
    [{ amount: -5, created_at: "2026-12-04T01:00:00Z", source: "run-a" }],
    sourceOf,
    now,
    30,
    "America/New_York",
  );
  assert.equal(local.days[0]?.label, "Nov 4");
  assert.equal(local.days.at(-1)?.label, "Dec 3");
  // the evening charge lands on the reader's Dec 3
  assert.equal(local.days.at(-1)?.total, 5);
});

const RUNS = new Map<string, RunRef>([
  ["r1", { id: "r1", task_label: "fixed-wing drone external flow", created_at: "2026-12-01T10:00:00Z" }],
  ["r2", { id: "r2", task_label: "fixed-wing drone external flow", created_at: "2026-11-28T10:00:00Z" }],
  ["r3", { id: "r3", task_label: null, created_at: "2026-11-20T10:00:00Z" }],
  ["r4", { id: "r4", task_label: "car body external flow", created_at: "2026-11-27T10:00:00Z" }],
]);

test("a charge's source is its run's name, never a raw id", () => {
  assert.deepEqual(spendSource("r4", RUNS), { key: "r4", label: "car body external flow" });
  assert.deepEqual(spendSource("r3", RUNS), { key: "r3", label: "Untitled run" });
  assert.deepEqual(spendSource("89c935c5-0000-0000-0000-000000000000", RUNS), OLDER_RUNS);
  assert.deepEqual(spendSource(null, RUNS), { key: "other", label: "Other" });
});

test("every run in the legend is its full name and the day it started", () => {
  const labels = distinctLabels(["r1", "r2", "r4", "older", "other"], RUNS);
  assert.equal(labels.get("r1"), "fixed-wing drone external flow · Dec 1");
  assert.equal(labels.get("r2"), "fixed-wing drone external flow · Nov 28");
  assert.equal(labels.get("r4"), "car body external flow · Nov 27");
  assert.equal(labels.get("older"), "Older runs");
  assert.equal(labels.get("other"), "Other");
});

test("a run is named by its uploaded file in the legend, never by its id", () => {
  const runs = new Map<string, RunRef>([
    ["9f1c2d3e-0000-4000-8000-000000000001",
     { id: "9f1c2d3e-0000-4000-8000-000000000001", task_label: "duct internal flow",
       geometry_filename: "duct_v2_long_name_kept_whole.step", created_at: "2026-12-02T10:00:00Z" }],
  ]);
  const labels = distinctLabels(["9f1c2d3e-0000-4000-8000-000000000001"], runs);
  assert.equal(labels.get("9f1c2d3e-0000-4000-8000-000000000001"), "duct_v2_long_name_kept_whole.step · Dec 2");
});
