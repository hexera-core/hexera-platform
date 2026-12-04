import React from "react";

import { statusClass, statusLabel, verdictWords } from "./run-status";

/** A run's status cell: the word, its coloured mark, and - when the mark says more than the word
 *  (a delivered run with notes, a clean pass) - the meaning as the hover title and for a screen
 *  reader. Green is a clean pass, amber a delivery with something to read, red a failure. */
export function RunStatusMark({ status, reviewOutcome }: { status: string; reviewOutcome?: string | null }) {
  const word = statusLabel(status);
  const meaning = verdictWords(status, reviewOutcome);
  const more = meaning !== word;
  return (
    <span className={statusClass(status, reviewOutcome)} title={more ? meaning : undefined}>
      {word}
      {more ? <span className="sr-only">, {meaning}</span> : null}
    </span>
  );
}
