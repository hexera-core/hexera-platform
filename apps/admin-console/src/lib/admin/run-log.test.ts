import assert from "node:assert/strict";
import { test } from "node:test";

import type { RunLogRecord } from "./read";
import {
  describeRecord,
  EMPTY_FILTER,
  filterRecords,
  logClosed,
  mergeRecords,
  offsetSeconds,
  whereOf,
} from "./run-log";

function rec(seq: number, fields: Partial<RunLogRecord> = {}): RunLogRecord {
  return {
    event: "phase",
    job_id: "j",
    seq,
    severity: "INFO",
    source: "crs",
    ts: `2026-12-01T00:00:${String(seq).padStart(2, "0")}.000Z`,
    ...fields,
  };
}

test("a live poll is merged in seq order, each seq once, capped to the newest", () => {
  const shown = [rec(1), rec(2), rec(3)];
  const merged = mergeRecords(shown, [rec(3), rec(5), rec(4)]);
  assert.deepEqual(
    merged.map((r) => r.seq),
    [1, 2, 3, 4, 5],
  );
  assert.equal(mergeRecords(shown, []), shown);
  assert.deepEqual(
    mergeRecords(shown, [rec(4), rec(5)], 3).map((r) => r.seq),
    [3, 4, 5],
  );
});

test("filters by source, problems only, file and free text", () => {
  const records = [
    rec(1, { source: "job", event: "worker_start" }),
    rec(2, { file_sha256: "aa", op: "close_faces" }),
    rec(3, { file_sha256: "bb", severity: "WARNING", event: "heat" }),
    rec(4, { source: "mesh", severity: "ERROR", event: "mesh_error" }),
  ];
  const seqs = (f: Partial<typeof EMPTY_FILTER>) =>
    filterRecords(records, { ...EMPTY_FILTER, ...f }).map((r) => r.seq);
  assert.deepEqual(seqs({}), [1, 2, 3, 4]);
  assert.deepEqual(seqs({ source: "crs" }), [2, 3]);
  assert.deepEqual(seqs({ errorsOnly: true }), [3, 4]);
  assert.deepEqual(seqs({ file: "aa" }), [2]);
  assert.deepEqual(seqs({ text: "CLOSE_FACES" }), [2]);
});

test("each record reads as one line, an error with its exception first", () => {
  assert.equal(
    describeRecord(rec(1, { event: "v5_failed", exc_type: "MemoryError", exc_message: "out" })),
    "v5_failed: MemoryError: out",
  );
  assert.equal(
    describeRecord(rec(2, { event: "heat", op: "split_turn", result: "survived" })),
    "tried split_turn: survived",
  );
  assert.match(
    describeRecord(
      rec(3, { source: "mesh", event: "mesh_end", engine: "gmsh", rc: 137, wall_s: 12.5, suspected_oom: true }),
    ),
    /exit 137 .* SUSPECTED OOM/,
  );
  assert.equal(
    describeRecord(rec(4, { source: "job", event: "worker_start", worker: "w1", redelivered: true })),
    "worker w1 took the job (redelivered)",
  );
  assert.equal(describeRecord(rec(5, { event: "custom_thing", answer: 42 })), "custom_thing: answer=42");
});

test("where the agent was, and the time since the first record", () => {
  assert.equal(
    whereOf(rec(1, { phase: "loop", round: 2, defect_class: "thin_gap", op: "close_faces" })),
    "loop · round 2 · thin_gap · close_faces",
  );
  assert.equal(whereOf(rec(2, { source: "node", node: "node_executor" })), "node_executor");
  assert.equal(offsetSeconds(rec(1), rec(4)), 3);
  assert.equal(offsetSeconds(undefined, rec(4)), null);
});

test("the log is closed by the worker's end or the reaper's verdict, not by a node's end", () => {
  assert.equal(logClosed([rec(1, { event: "node_end" })]), false);
  assert.equal(logClosed([rec(1), rec(2, { source: "job", event: "worker_end" })]), true);
  assert.equal(logClosed([rec(1, { source: "job", event: "job_reaped_failed" })]), true);
});

test("a verifier record reads as its verdict, override and floor", async () => {
  const { verifierLine, verifierOf, verifierVerdicts } = await import("./run-log");
  const rescue = rec(9, {
    event: "v5_verifier",
    same_part: true,
    repaired: true,
    decided_by: "verifier",
    override: "rescue",
    metric_verdict: "fail",
    mesh_valid: true,
    cached: false,
    changes_significant: false,
    metrics: [{ name: "union_volume", status: "fail", reason: "-35%" }],
    verifier: {
      confidence: 0.82,
      cost_usd: 0.21,
      model: "gpt-6-astra",
      overrode: ["union_volume"],
      reasons: ["the open input faces make the volume unreadable"],
      relied_on: [],
      sites: [{ id: "S1", reason: "a 1 mm fillet removed", same_part: true }],
    },
    customer_summary: "We removed a tiny rounded edge.",
  });
  const v = verifierOf(rescue);
  assert.ok(v);
  assert.equal(v.override, "rescue");
  assert.equal(v.sites[0].id, "S1");
  assert.equal(v.costUsd, 0.21);
  assert.equal(
    verifierLine(v),
    "verifier: same part by verifier (82% sure) · RESCUE of a metric fail",
  );
  assert.equal(describeRecord(rescue), verifierLine(v));
  const floor = rec(10, {
    event: "v5_verifier",
    same_part: true,
    repaired: false,
    decided_by: "metrics",
    error: "no renders",
    metric_verdict: "pass",
    mesh_valid: false,
  });
  assert.equal(
    verifierLine(verifierOf(floor)!),
    "verifier: same part by metrics only: no renders · mesh-invalid output: not repaired",
  );
  assert.equal(verifierVerdicts([rec(1), rescue, floor]).length, 2);
  assert.equal(verifierOf(rec(2, { event: "v5_verifier" })), null);
});
