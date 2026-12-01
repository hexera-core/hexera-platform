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
