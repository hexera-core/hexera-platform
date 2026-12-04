"use client";

import React, { useSyncExternalStore } from "react";

import { CreditsChart } from "@/app/_components/billing-charts";
import { spendByDay, spendTotal } from "@/app/_components/ledger-activity";

/** One charge as the chart needs it: its amount, when, and its already-named source. */
export type ActivityEntry = { amount: number; created_at: string | null; key: string; label: string };

const subscribe = () => () => {};
const readerZone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";

/**
 * Credits used per day: the range in words, the legend and the chart. A client component only so the
 * days are the READER's: the server draws them in UTC (and so does the browser's first paint, so the
 * two match), then the browser redraws in its own zone - on Dec 3 in the evening the range ends on
 * Dec 3, not on the Dec 4 a UTC clock already reads.
 */
export function SpendActivity({
  entries,
  more,
  range,
  timeZone,
}: {
  entries: ActivityEntry[];
  /** a sentence after the range, when the chart counts only part of the ledger */
  more?: string | null;
  range: number;
  /** a fixed zone, for a test; the reader's own otherwise */
  timeZone?: string;
}) {
  const zone = useSyncExternalStore(subscribe, readerZone, () => "UTC");
  const spend = spendByDay(entries, (e) => ({ key: e.key, label: e.label }), new Date(), range, timeZone ?? zone);
  const spent = spendTotal(spend.days);
  return (
    <>
      <p className="page__sub">
        Credits used per day, {spend.days[0]?.label} to {spend.days.at(-1)?.label}.{more ? ` ${more}` : ""}
      </p>
      <section className="panel">
        {spend.sources.length > 1 ? (
          <div className="panel__head">
            <p className="chart-legend">
              {spend.sources.map((source, index) => (
                <span className="chart-legend__item" key={source.key}>
                  <i className={`chart-legend__swatch chart-legend__swatch--s${index}`} />
                  {source.label}
                </span>
              ))}
            </p>
          </div>
        ) : null}
        {spent > 0 ? (
          <CreditsChart days={spend.days} sources={spend.sources} />
        ) : (
          <p className="chart-empty">No credits used in this range.</p>
        )}
      </section>
    </>
  );
}
