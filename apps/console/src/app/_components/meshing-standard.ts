/**
 * The team's meshing standard as the product API returns it (GET/PUT /organization/meshing-standard), and every
 * plain sentence the Meshing settings page says about it. Pure, so each sentence is tested where it is written.
 *
 * `lines` are the reader's own lines, word for word as a run says them ("Global element size 10 mm.", "Not
 * applied: ..."): the page shows them as given and never rewrites one.
 */
export type MeshingStandard = {
  text: string;
  lines: string[];
  status: "read" | "unread" | "empty";
  /** the page's one switch: a shell's elements for every run (SHSTAGE-8); Quads when the API leaves it out */
  shell_elements?: ShellElements;
  /** whether the user set that switch; left at its default, the typed words decide (STD-4) */
  shell_elements_set?: boolean;
  updated_by: string | null;
  updated_at: string | null;
};

/** A shell's elements: quad-dominant (a few triangles where a quad cannot be well shaped) or all triangles. */
export type ShellElements = "quads" | "triangles";

/** The switch's label and its two choices, in the user's words. */
export const SHELL_LABEL = "Shell elements";
export const SHELL_OPTIONS: { key: ShellElements; label: string; title: string }[] = [
  { key: "quads", label: "Quads", title: "Mostly 4-node quads; a few triangles only where a quad cannot be well shaped." },
  { key: "triangles", label: "Triangles", title: "All 3-node triangles, at the same element sizes." },
];

/** The switch as saved: Quads unless the API says Triangles. */
export function shellElementsOf(standard: MeshingStandard): ShellElements {
  return standard.shell_elements === "triangles" ? "triangles" : "quads";
}

/** Whether the team SET the switch (Triangles always counts: the API serves it as set). Left unset, no choice is
 *  shown as picked: the runs then follow the words, else quads. */
export function shellElementsSet(standard: MeshingStandard): boolean {
  return standard.shell_elements_set === true || standard.shell_elements === "triangles";
}

/** The most characters a standard may hold: every one of them is read (engines/meshing_standard.MAX_CHARS). */
export const MAX_CHARS = 8000;

/**
 * The one line beside an EMPTY box when nothing is saved. The box itself stays empty: grey example text inside it
 * read as a saved standard (10 mm, Jacobian > 0.6 "in force" on every run), so the example sits outside, labelled.
 */
export const EMPTY_HINT =
  'No standard saved yet. Write your rules the way you write a run\'s notes, for example "Global mesh size 10 mm" ' +
  'or "Jacobian above 0.6".';

/**
 * The one line under the box: which runs read the standard and what beats it. The FEA route (solid and shell,
 * engines/fea_driver.read_requirements) and the flow route (engines/cfd_requirements.read_for_attempt) merge it with
 * the notes; each line counts only for the kind of mesh it is written for (engines/meshing_standard STD-5).
 */
export const APPLIES =
  "Used on solid, shell and CFD runs. A line written for one kind of mesh, like a shell size, counts only for that " +
  "kind. What you write in a run's notes wins for that run.";

/** The line beside the Shell elements switch: whether a choice is saved, in plain words. */
export function shellChoiceLine(set: boolean, changed: boolean): string {
  if (changed) {
    return "Not saved yet.";
  }
  return set ? "Saved. Used on shell runs." : "Not set. Shell runs use quads unless your rules or notes say otherwise.";
}

/** The one line that says whose standard this is. */
export const SCOPE = "One standard for your whole team, shared by everyone in this organisation.";

/** How tall the box is: the whole standard in view (a pasted criteria list), between 8 and 24 lines. */
export function rowsFor(text: string): number {
  return Math.min(24, Math.max(8, text.split("\n").length + 1));
}

/** A "Not applied" line from the reader: shown quieter than a line that applies. */
export function isNotApplied(line: string): boolean {
  return line.startsWith("Not applied");
}

/**
 * The one sentence for a saved standard with no lines to show, or null when the lines say it all (or nothing is
 * saved: EMPTY_HINT and the line under the box say what to do). An unread standard was saved while the AI step
 * that reads it gave no answer: each run reads it when it starts.
 */
export function statusLine(standard: MeshingStandard): string | null {
  if (standard.status === "empty") {
    return null;
  }
  if (standard.status === "unread") {
    return "Saved. We couldn't read it just now, so each run reads it when it starts.";
  }
  return standard.lines.length === 0
    ? "Saved. Nothing in it is a mesh setting we can apply."
    : null;
}

/** Who saved the standard last, and when ("Saved 11 Nov 2026 by engineer@example.com."), or null. */
export function savedBy(standard: MeshingStandard): string | null {
  if (standard.status === "empty" || !standard.updated_at) {
    return null;
  }
  const at = new Date(standard.updated_at);
  if (Number.isNaN(at.getTime())) {
    return null;
  }
  const day = at.toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
    timeZone: "UTC",
    year: "numeric",
  });
  return standard.updated_by ? `Saved ${day} by ${standard.updated_by}.` : `Saved ${day}.`;
}

/**
 * A failed save, in plain words. 403: the caller is acting on an API key (the standard is a console session's to
 * change); 404: the account has no organisation to hold one; 422: longer than the reader reads.
 */
export function saveFailureMessage(status: number): string {
  if (status === 403) {
    return "Only a console session can change the standard.";
  }
  if (status === 404) {
    return "Your account has no organisation to hold a standard.";
  }
  if (status === 422) {
    return `That is longer than ${MAX_CHARS.toLocaleString("en-GB")} characters. Shorten it and save again.`;
  }
  return "Could not save just now. Try again.";
}
