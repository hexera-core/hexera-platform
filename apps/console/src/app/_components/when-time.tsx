"use client";

import React, { useSyncExternalStore } from "react";

import { formatDay, formatWhen, fullWhen } from "./when";

const subscribe = () => () => {};

/** A date-only cell ("Dec 3, 2026", or `empty` with no date), drawn the way When is: in UTC on the
 *  server and on the first browser paint (so the two always match), then in the reader's own zone. */
export function Day({ iso, empty = "—" }: { iso: string | null; empty?: string }) {
  const local = useSyncExternalStore(subscribe, () => true, () => false);
  if (!iso) {
    return <span className="cell-faint">{empty}</span>;
  }
  const zone = local ? undefined : "UTC";
  return (
    <time dateTime={iso} title={fullWhen(iso, zone)}>
      {formatDay(iso, zone)}
    </time>
  );
}

/** A list's date cell. The server cannot know the reader's time zone, so the first paint is in
 *  UTC and the browser redraws it in local time as soon as the page hydrates; the full stamp is
 *  the tooltip. */
export function When({ iso }: { iso: string | null }) {
  const local = useSyncExternalStore(subscribe, () => true, () => false);
  if (!iso) {
    return <span className="cell-faint">—</span>;
  }
  const zone = local ? undefined : "UTC";
  return (
    <time dateTime={iso} title={fullWhen(iso, zone)}>
      {formatWhen(iso, new Date(), zone)}
    </time>
  );
}
