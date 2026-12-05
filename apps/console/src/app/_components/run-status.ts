// Presentation for a run's two derived columns. Pure, so the table's behaviour is testable
// without rendering it.

const MARKS: Record<string, string> = {
  succeeded: "status status--ok",
  failed: "status status--fail",
  running: "status status--run",
  pending: "status status--wait",
  queued: "status status--wait",
  pending_review: "status status--wait",
};

/** The review outcomes (GET /simulation's `review_outcome`, application/final_result.REVIEW_OUTCOMES)
 *  of a DELIVERED run that are not a clean pass: the mesh is ready, and it has something to read
 *  first. They wear the amber mark, so a list tells a clean pass from one with notes at a glance. */
const DELIVERED_WITH_NOTES = new Set([
  "passed_with_notes",
  "delivered_with_concerns",
  "review_inconclusive",
  // WORD-tmp1: something the user typed was not met - never a plain pass
  "asks_not_met",
]);

/** The class a status word wears. Meaning is carried by the WORD (and, for a delivered run, the
 *  mark's title - see verdictWords) as well as the mark; the class only adds the mark, and an
 *  unrecognised status still renders as a neutral row rather than breaking the table. JobStatus
 *  can gain a member without this file changing. */
export function statusClass(status: string, reviewOutcome?: string | null): string {
  // A run delivered with notes or with the review's points left open is a delivery, never a plain
  // pass: it wears the warning mark beside its word.
  if (status === "succeeded" && DELIVERED_WITH_NOTES.has(reviewOutcome ?? "")) {
    return "status status--warn";
  }
  return MARKS[status] ?? "status";
}

/** What a run's mark means, in a few words: the hover title and the screen-reader text beside the
 *  status word. A delivered run says how its review came out (the same words as its own page); any
 *  other run says its status. */
export function verdictWords(status: string, reviewOutcome?: string | null): string {
  if (status === "succeeded") {
    switch (reviewOutcome) {
      case "passed_with_notes":
        return "Passed, with notes";
      case "delivered_with_concerns":
        return "Delivered with concerns";
      case "asks_not_met":
        return "Delivered, but not everything you asked for was met";
      case "review_inconclusive":
        return "Delivered, review not finished";
      default:
        return "Passed";
    }
  }
  if (status === "failed" && reviewOutcome === "wrong_problem") {
    return "Failed: the mesh did not fit the request";
  }
  return statusLabel(status);
}

/** Everyday words for the API's job states, sentence case. A state not listed shows as the API
 *  names it, with underscores as spaces, so a new JobStatus member still reads as words. */
const LABELS: Record<string, string> = {
  succeeded: "Ready",
  failed: "Failed",
  running: "Running",
  pending: "Queued",
  queued: "Queued",
  pending_review: "Needs your review",
  cancelled: "Cancelled",
};

/** The word a run's status column shows. Every delivered run is "Ready": how its review came out
 *  is the mark's colour and its title (statusClass, verdictWords), not more words in the column. */
export function statusLabel(status: string): string {
  const words = status.replace(/_/g, " ");
  return LABELS[status] ?? words.charAt(0).toUpperCase() + words.slice(1);
}

/** How long a finished run took, in whole units.
 *
 * An em dash for anything that has not both started and ended, and for a negative span: clock
 * skew between the API host and the worker can record an end before a start, and "-3s" in a
 * table reads as a bug in the product rather than as a bug in a clock.
 */
export function formatDuration(startedIso: string | null, endedIso: string | null): string {
  if (!startedIso || !endedIso) {
    return "—";
  }
  const seconds = Math.round(
    (new Date(endedIso).getTime() - new Date(startedIso).getTime()) / 1000,
  );
  if (!Number.isFinite(seconds) || seconds < 0) {
    return "—";
  }
  if (seconds < 60) {
    return `${seconds}s`;
  }
  if (seconds < 3600) {
    return `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
  }
  return `${Math.floor(seconds / 3600)}h ${Math.floor((seconds % 3600) / 60)}m`;
}

/** The duration cell's note when a run took more than one attempt ("2 attempts", with a hover line
 *  that says what it means), or null for the usual single attempt, which says nothing. */
export function attemptsWords(attempts: number): { short: string; title: string } | null {
  if (!Number.isFinite(attempts) || attempts <= 1) {
    return null;
  }
  return { short: `${attempts} attempts`, title: `Hexera tried ${attempts} times to build this mesh.` };
}

/** What a run is called in a list.
 *
 * A dispute creates a FRESH job and links no conversation to it, so the label the run list joins
 * through `ChatSession` is null for every re-review. Falling through to "Untitled study" made
 * them all identical and made a deliberate re-run look like a nameless one. The API says which
 * is which via `is_rerun`; this says it in words.
 */
export function runTitle(run: {
  task_label: string | null;
  is_rerun?: boolean;
  geometry_filename?: string | null;
}): string {
  // THE FILE IS THE NAME (P-02, P-33): two runs of the same task read alike, the file they mesh does not
  const file = run.geometry_filename?.trim();
  if (file) {
    return run.is_rerun ? `Re-review of ${file}` : file;
  }
  if (run.task_label) {
    return run.task_label;
  }
  return run.is_rerun ? "Re-review of an earlier run" : "Untitled run";
}

/** The kind of mesh a run makes (GET /simulation's `mesh_kind`), as its quiet tag says it; "" when the
 *  list does not know. */
const MESH_KIND_WORDS: Record<string, string> = {
  cfd_external: "CFD external",
  cfd_internal: "CFD internal",
  fea_solid: "FEA solid",
  shell: "Shell",
  mixed: "Shell and solid",
  fea: "FEA",
};

export function meshKindWords(kind?: string | null): string {
  return MESH_KIND_WORDS[kind ?? ""] ?? "";
}
