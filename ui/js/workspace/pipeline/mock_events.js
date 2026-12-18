// Responsibility: A study of six builds as the chat stream would push it (contract workspace-v1, 8.7), for the
//                 Pipeline view's tests and for showing it on ?mock=1 with mock_push.play: one `study` push, then
//                 `worker` pushes until three of the six are done.
// Boundaries: data only, in the contract's shapes; the numbers are an example, never shown outside a mock.

const STUDY = "st_41a";
const since = "2026-12-17T14:05:02Z";
const w = (build, state, step, extra = {}) => ({ build, state, doing: state === "working" ? "Meshing" : "", step,
                                                 of: 5, status: null, numbers: {}, since, ...extra });
const done = (build, numbers) => w(build, "done", 5, { status: "passed", numbers });

export const STUDY_START = {
  status: "study",
  study: {
    id: STUDY, kind: "study", name: "Best shape under 20 M", status: "running",
    aim: { field: "worst_shape", better: "high", tolerance: 0.01 },
    limits: [{ field: "cells", op: "<=", value: 20000000 }, { field: "worst_shape", op: ">=", value: 0.1 }],
    vary: [{ field: "base_size_mm", from: 2, to: 8 }, { field: "growth", from: 1.1, to: 1.3 }],
    worker_mode: "fix", plan: "A map of 6.", budget: { builds: 6, used: 0 },
    estimate: { seconds: 2400, at_once: 6 }, card_numbers: ["cells", "worst_shape"],
    best: null, started_at: "2026-12-17T14:00:00Z", ended_at: null,
    rounds: [{ n: 1, why: "A first map of base size and growth.",
               workers: [15, 16, 17, 18, 19, 20].map((b) => w(b, "waiting", 0)) }],
  },
};

/** Six builds start; three finish (two pass every limit, one fails the shape limit); two are still working. */
export const STUDY_SIX = [
  STUDY_START,
  ...[15, 16, 17, 18, 19, 20].map((b) => ({ status: "worker", study_id: STUDY, worker: w(b, "working", 1) })),
  { status: "worker", study_id: STUDY, worker: w(15, "working", 3) },
  { status: "worker", study_id: STUDY, worker: w(16, "working", 4) },
  { status: "worker", study_id: STUDY, worker: done(15, { cells: 3400000, worst_shape: 0.23 }) },
  { status: "worker", study_id: STUDY, worker: w(17, "working", 5) },
  { status: "worker", study_id: STUDY, worker: done(16, { cells: 5100000, worst_shape: 0.08 }) },
  { status: "worker", study_id: STUDY, worker: w(18, "failed", 2, { status: "not_delivered" }) },
  { status: "worker", study_id: STUDY, worker: done(17, { cells: 2900000, worst_shape: 0.19 }) },
  { status: "worker", study_id: STUDY, worker: w(19, "working", 3) },
];
