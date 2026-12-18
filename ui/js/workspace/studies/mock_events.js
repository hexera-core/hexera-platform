// Responsibility: A two-round study as the chat stream would push it (contract workspace-v1, 8.4 and 8.7), for
//                 `mock_push.play` on ?mock=1 and for the UI tests.
// Boundaries: data only, shaped exactly as the contract's examples; the times are relative to `now` so the minutes on
//             working rows read as they would live.

const ID = "st_41a";
const iso = (now, minsAgo) => new Date(now - minsAgo * 60000).toISOString();

const base = (now) => ({
  id: ID, kind: "study", name: "Best shape under 20 M",
  aim: { field: "worst_shape", better: "high", tolerance: 0.01 },
  limits: [{ field: "cells", op: "<=", value: 20000000 },
    { field: "y_plus_est_max", op: "<=", value: 1.0 },
    { field: "cells_across_min", op: ">=", value: 3 }],
  vary: [{ field: "base_size_mm", from: 2, to: 8 }, { field: "growth", from: 1.1, to: 1.3 }],
  worker_mode: "fix",
  plan: "A map of 4, then up to 4 more near the best.",
  estimate: { seconds: 2400, at_once: 8 },
  card_numbers: ["cells", "worst_shape", "y_plus_est_max"],
  started_at: iso(now, 30), ended_at: null,
});

/** The push list: the card, Proceed's effect, round 1 (4 workers), round 2 (3 workers), the end. */
export function twoRoundStudy(now = Date.now()) {
  const b = base(now);
  const r1why = "A spread-out map of 4 over base 2–8 mm and growth 1.1–1.3.";
  const r2why = "Searching base 3–4.5 mm and growth 1.15–1.22 near #9 and #11.";
  const w = (build, state, extra = {}) => ({ build, state, doing: null, step: 0, of: 5, status: null, numbers: {},
    since: iso(now, 6), ...extra });
  const r1 = [w(9, "waiting"), w(10, "waiting"), w(11, "waiting"), w(12, "waiting")];
  const r2 = [w(13, "waiting"), w(14, "waiting"), w(15, "waiting")];
  const study = (status, used, rounds, best = null, ended = null) =>
    ({ status: "study", study: { ...b, status, budget: { builds: 8, used }, best, rounds, ended_at: ended } });
  const worker = (wk) => ({ status: "worker", study_id: ID, worker: wk });
  return [
    { status: "card", card: { kind: "study", ref: ID, title: "Start a study?", rows: [
      ["Name", "Best shape under 20 M"],
      ["Aim", "Worst shape, as high as possible"],
      ["Limits", "Cells ≤ 20 M · y+ estimate ≤ 1 · Cells across ≥ 3"],
      ["Vary", "Base size 2 – 8 mm · Growth 1.1 – 1.3"],
      ["Budget", "8 builds · about 40 min (8 at once)"],
      ["First", "A map of 4, then up to 4 more near the best."]], more: 0, buttons: ["proceed"] } },
    study("waiting_proceed", 0, []),
    study("running", 4, [{ n: 1, why: r1why, workers: r1 }]),
    worker(w(9, "working", { doing: "Meshing the surface", step: 2, since: iso(now, 3) })),
    worker(w(10, "working", { doing: "Filling the volume", step: 3, since: iso(now, 5) })),
    worker(w(11, "working", { doing: "Getting the machine ready", step: 1, since: iso(now, 1) })),
    worker(w(12, "working", { doing: "Boundary layers", step: 4, since: iso(now, 9) })),
    worker(w(12, "failed", { doing: "layers collapsed at the trailing edge", status: "not_delivered", step: 4 })),
    worker(w(9, "done", { status: "passed", step: 5, numbers: { cells: 3400000, worst_shape: 0.21, y_plus_est_max: 0.9 } })),
    worker(w(10, "done", { status: "notes", step: 5, numbers: { cells: 6100000, worst_shape: 0.12, y_plus_est_max: 1.0 } })),
    worker(w(11, "done", { status: "passed", step: 5, numbers: { cells: 2900000, worst_shape: 0.19, y_plus_est_max: 1.1 } })),
    study("running", 4, [{ n: 1, why: r1why, workers: [] }], { build: 9, value: 0.21, why: "Highest worst shape that passes every limit." }),
    study("running", 7, [{ n: 1, why: r1why, workers: [] }, { n: 2, why: r2why, workers: r2 }],
      { build: 9, value: 0.21, why: "Highest worst shape that passes every limit." }),
    worker(w(13, "working", { doing: "Filling the volume", step: 3, since: iso(now, 4) })),
    worker(w(14, "working", { doing: "Fixing 2 spots", step: 4, since: iso(now, 9) })),
    worker(w(15, "working", { doing: "Meshing the surface", step: 1, since: iso(now, 1) })),
    worker(w(14, "done", { status: "passed", step: 5, numbers: { cells: 3400000, worst_shape: 0.23, y_plus_est_max: 0.9 } })),
    worker(w(13, "done", { status: "passed", step: 5, numbers: { cells: 3900000, worst_shape: 0.2, y_plus_est_max: 0.8 } })),
    worker(w(15, "done", { status: "passed", step: 5, numbers: { cells: 2700000, worst_shape: 0.18, y_plus_est_max: 1.0 } })),
    study("ended", 7, [{ n: 1, why: r1why, workers: [] }, { n: 2, why: r2why, workers: [] }],
      { build: 14, value: 0.23, why: "Highest worst shape that passes every limit." }, iso(now, 0)),
  ];
}

export const MOCK_STUDY_ID = ID;
