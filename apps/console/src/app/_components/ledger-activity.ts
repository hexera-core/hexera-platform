/** Aggregation for the billing spend chart: ledger entries into calendar days by source.
 *
 * The ledger is a stream, not a series - the page folds it into per-day buckets here so the
 * chart renders nothing but numbers. Only spend counts: grants and purchases are positive
 * entries and are answered by the balance card and the ledger table, not by a "why did my
 * credits go down" picture. Days are UTC on the server (the reader's zone is unknowable there)
 * and the reader's own once the browser draws the chart (see spendByDay's timeZone). */

import { runTitle } from "./run-status";

export type LedgerAmount = { amount: number; created_at: string | null };

export type SpendSource = {
  /** The identity a day's parts stack by - a run id, or "other" for spend not tied to a run. */
  key: string;
  /** What the legend and the tooltip call it. */
  label: string;
  /** Credits this source spent across the whole window. */
  amount: number;
};

export type DaySpend = {
  /** YYYY-MM-DD (UTC) - the bucket's identity. */
  day: string;
  /** "Nov 4" - drawn under the bar. */
  label: string;
  /** Credits spent that day across every source. */
  total: number;
  /** Per-source spend, in the same ranked order as `sources`. */
  parts: { key: string; label: string; amount: number }[];
};

export type SpendSeries = { days: DaySpend[]; sources: SpendSource[] };

const DAY_MS = 86_400_000;

const DAY_LABEL = new Intl.DateTimeFormat("en-US", {
  month: "short",
  day: "numeric",
  timeZone: "UTC",
});

const OTHER_SOURCE = { key: "other", label: "Other" };

/** How many sources get their own colour; the long tail merges into "Other" so the legend
 *  stays a legend and not a second table. */
export const CHART_SOURCES = 4;

/** The calendar day an instant falls on in `timeZone`, as midnight UTC of that date (so days can
 *  be counted by subtraction), or null for an unreadable instant. */
function zonedDayStart(t: number, timeZone: string): number | null {
  if (!Number.isFinite(t)) {
    return null;
  }
  const ymd = new Intl.DateTimeFormat("en-CA", { day: "2-digit", month: "2-digit", timeZone, year: "numeric" })
    .format(new Date(t));
  const at = Date.parse(`${ymd}T00:00:00Z`);
  return Number.isNaN(at) ? null : at;
}

function dayKey(t: number): string {
  return new Date(t).toISOString().slice(0, 10);
}

/** The last `days` calendar days ending today, spend split per source.
 *
 * Days are counted in `timeZone`: UTC on the server, which cannot know the reader's zone, and the
 * reader's own in the browser (SpendActivity), so "today" is the reader's today and the range
 * never ends on tomorrow's date. `sourceOf` names each entry's source (the page resolves a ledger
 * reason's run id to a run title; anything without a run is "Other"). Entries that are not spend,
 * carry no parseable created_at, or sit outside the window move nothing. */
export function spendByDay<T extends LedgerAmount>(
  entries: T[],
  sourceOf: (entry: T) => { key: string; label: string },
  now = new Date(),
  days = 30,
  timeZone = "UTC",
): SpendSeries {
  const end = zonedDayStart(now.getTime(), timeZone) ?? zonedDayStart(now.getTime(), "UTC") ?? 0;
  const start = end - (days - 1) * DAY_MS;

  const perDay = Array.from({ length: days }, () => new Map<string, { label: string; amount: number }>());
  const totals = new Map<string, SpendSource>();
  for (const entry of entries) {
    if (entry.amount >= 0 || !entry.created_at) {
      continue;
    }
    const dayStart = zonedDayStart(Date.parse(entry.created_at), timeZone);
    if (dayStart === null) {
      continue;
    }
    const index = Math.round((dayStart - start) / DAY_MS);
    if (index < 0 || index >= days) {
      continue;
    }
    const src = sourceOf(entry);
    const magnitude = -entry.amount;
    const bucket = perDay[index].get(src.key) ?? { label: src.label, amount: 0 };
    bucket.amount += magnitude;
    perDay[index].set(src.key, bucket);
    const total = totals.get(src.key) ?? { key: src.key, label: src.label, amount: 0 };
    total.amount += magnitude;
    totals.set(src.key, total);
  }

  // Rank sources by what they spent; beyond the palette the rest fold into "Other".
  const ranked = [...totals.values()].sort((a, b) => b.amount - a.amount);
  const top = ranked.slice(0, CHART_SOURCES);
  const rest = ranked.slice(CHART_SOURCES);
  const keep = new Set(top.map((s) => s.key));
  const sources: SpendSource[] = [...top];
  if (rest.length) {
    sources.push({ ...OTHER_SOURCE, amount: rest.reduce((sum, s) => sum + s.amount, 0) });
  }

  const out: DaySpend[] = [];
  for (let i = 0; i < days; i += 1) {
    const t = start + i * DAY_MS;
    const parts = [];
    let total = 0;
    let other = 0;
    for (const [key, part] of perDay[i]) {
      total += part.amount;
      if (!keep.has(key)) {
        other += part.amount;
      }
    }
    for (const src of sources) {
      if (src.key === OTHER_SOURCE.key) {
        if (other > 0) {
          parts.push({ key: OTHER_SOURCE.key, label: OTHER_SOURCE.label, amount: other });
        }
        continue;
      }
      const part = perDay[i].get(src.key);
      if (part) {
        parts.push({ key: src.key, label: part.label, amount: part.amount });
      }
    }
    out.push({ day: dayKey(t), label: DAY_LABEL.format(t), total, parts });
  }
  return { days: out, sources };
}

export function spendTotal(days: DaySpend[]): number {
  return days.reduce((sum, day) => sum + day.total, 0);
}

/** What the page knows of a run, from the runs list it reads beside the ledger. */
export type RunRef = { id: string; task_label: string | null; is_rerun?: boolean; created_at?: string | null };

/** Spend on runs too old for the page's one runs read (its newest 100): one source, never a raw id. */
export const OLDER_RUNS = { key: "older", label: "Older runs" } as const;

/** A charge's source: the run it was for, by name (an unnamed run is "Untitled run", never its id);
 *  a run the page could not name joins "Older runs"; a charge tied to no run is "Other". */
export function spendSource(runId: string | null, runs: ReadonlyMap<string, RunRef>): { key: string; label: string } {
  if (!runId) {
    return OTHER_SOURCE;
  }
  const run = runs.get(runId);
  return run ? { key: runId, label: runTitle(run) } : OLDER_RUNS;
}

/** One label per source key, told apart: two runs both called "fixed-wing drone external flow" get
 *  the day each started ("... · Dec 1"), so a legend never shows the same words twice. */
export function distinctLabels(
  keys: Iterable<string>,
  runs: ReadonlyMap<string, RunRef>,
): Map<string, string> {
  const base = new Map<string, string>();
  for (const key of keys) {
    base.set(key, spendSource(key === OTHER_SOURCE.key ? null : key, runs).label);
  }
  const counts = new Map<string, number>();
  for (const label of base.values()) {
    counts.set(label, (counts.get(label) ?? 0) + 1);
  }
  const out = new Map<string, string>();
  for (const [key, label] of base) {
    const started = runs.get(key)?.created_at;
    const t = started ? Date.parse(started) : Number.NaN;
    out.set(key, (counts.get(label) ?? 0) > 1 && Number.isFinite(t) ? `${label} · ${DAY_LABEL.format(t)}` : label);
  }
  return out;
}
