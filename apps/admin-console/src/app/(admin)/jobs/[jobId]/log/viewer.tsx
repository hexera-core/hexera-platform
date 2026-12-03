"use client";

import { useEffect, useMemo, useRef, useState } from "react";

import type { AdminRunLog, RunLogRecord } from "@/lib/admin/read";
import {
  describeRecord,
  EMPTY_FILTER,
  filterRecords,
  isError,
  isProblem,
  logClosed as closed,
  mergeRecords,
  offsetSeconds,
  type RunLogFilter,
  verifierVerdicts,
  whereOf,
} from "@/lib/admin/run-log";

import { VerifierPanel } from "@/app/_components/verifier-panel";

// How often a live run is polled for new records.
const POLL_MS = 3000;
// The most rows drawn at once (the newest that pass the filter); the rest stay searchable.
const MAX_ROWS = 1500;

// After the job has ended, how many more polls wait for the worker's closing record (it is
// written after the terminal commit, so the database can say "ended" a little before the log does).
const TAIL_POLLS_AFTER_END = 10;

type Status = {
  error: string;
  last: number;
  live: boolean;
  more: boolean;
  status: string;
  tail: number; // polls left after the job ended, before the viewer stops asking
};

export function RunLogViewer({ initial, jobId }: { initial: AdminRunLog; jobId: string }) {
  const [records, setRecords] = useState<RunLogRecord[]>(initial.records);
  const [state, setState] = useState<Status>({
    error: initial.error,
    last: initial.last_seq,
    live: initial.live,
    more: initial.more,
    status: initial.status,
    tail: closed(initial.records) ? 0 : TAIL_POLLS_AFTER_END,
  });
  const [filter, setFilter] = useState<RunLogFilter>(EMPTY_FILTER);
  const [follow, setFollow] = useState(true);
  const bottom = useRef<HTMLDivElement | null>(null);

  // THE LIVE TAIL: ask for what came after the last seq, until the run has ended and nothing is
  // left to page in. A failed poll is shown and retried on the next tick.
  useEffect(() => {
    if (!state.live && !state.more && state.tail <= 0) return;
    let cancelled = false;
    const timer = setTimeout(
      async () => {
        try {
          const res = await fetch(
            `/api/internal/jobs/${encodeURIComponent(jobId)}/run-log?after=${state.last}`,
            { cache: "no-store" },
          );
          const body = (await res.json()) as AdminRunLog & { error?: string };
          if (cancelled) return;
          if (!res.ok || body.error) {
            // RETRYABLE: a failed read never ends the tail; it is shown and asked again later
            setState((s) => ({
              ...s,
              error: body.error || `poll failed (${res.status})`,
              tail: s.live ? s.tail : s.tail - 1,
            }));
            return;
          }
          setRecords((shown) => mergeRecords(shown, body.records));
          setState((s) => ({
            error: "",
            last: Math.max(s.last, body.last_seq),
            live: body.live,
            more: body.more,
            status: body.status,
            tail: body.live ? TAIL_POLLS_AFTER_END : closed(body.records) ? 0 : s.tail - 1,
          }));
        } catch (error) {
          if (!cancelled) {
            setState((s) => ({
              ...s,
              error: error instanceof Error ? error.message : String(error),
              tail: s.live ? s.tail : s.tail - 1,
            }));
          }
        }
      },
      state.more && !state.error ? 0 : POLL_MS,
    );
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [jobId, state]);

  const shown = useMemo(() => filterRecords(records, filter), [records, filter]);
  const rows = shown.length > MAX_ROWS ? shown.slice(shown.length - MAX_ROWS) : shown;
  const files = useMemo(() => {
    const out = new Map<string, string>();
    for (const r of records) {
      if (typeof r.file_sha256 === "string" && r.file_sha256) {
        out.set(r.file_sha256, typeof r.file_name === "string" ? r.file_name : "");
      }
    }
    return [...out.entries()];
  }, [records]);
  const errors = useMemo(() => records.filter(isError).length, [records]);
  const verdicts = useMemo(() => verifierVerdicts(records), [records]);

  const newestShownSeq = rows[rows.length - 1]?.seq;
  useEffect(() => {
    if (follow && state.live) bottom.current?.scrollIntoView({ block: "end" });
  }, [newestShownSeq, follow, state.live]);

  const set = (patch: Partial<RunLogFilter>) => setFilter((f) => ({ ...f, ...patch }));

  return (
    <>
      <dl className="admin-stats">
        <div className="admin-stat">
          <dt>Run</dt>
          <dd>{state.live ? `live (${state.status})` : state.status}</dd>
        </div>
        <div className="admin-stat">
          <dt>Records</dt>
          <dd>{records.length.toLocaleString("en-US")}</dd>
        </div>
        <div className="admin-stat">
          <dt>Errors</dt>
          <dd>{errors.toLocaleString("en-US")}</dd>
        </div>
        <div className="admin-stat">
          <dt>Files repaired</dt>
          <dd>{files.length.toLocaleString("en-US")}</dd>
        </div>
      </dl>
      {state.error ? <div className="admin-alert">{state.error}</div> : null}
      <VerifierPanel verdicts={verdicts} />

      <div className="admin-controls">
        <label className="admin-field-input">
          <span>Source</span>
          <select value={filter.source} onChange={(e) => set({ source: e.target.value })}>
            <option value="">everything</option>
            <option value="job">worker / job</option>
            <option value="node">pipeline nodes</option>
            <option value="mesh">mesher runs</option>
            <option value="crs">CAD repair agents</option>
          </select>
        </label>
        <label className="admin-field-input">
          <span>File</span>
          <select value={filter.file} onChange={(e) => set({ file: e.target.value })}>
            <option value="">every file</option>
            {files.map(([sha, name]) => (
              <option key={sha} value={sha}>
                {name || sha.slice(0, 12)}
              </option>
            ))}
          </select>
        </label>
        <label className="admin-field-input">
          <span>Search</span>
          <input
            onChange={(e) => set({ text: e.target.value })}
            placeholder="op, phase, error…"
            value={filter.text}
          />
        </label>
        <label>
          <input
            checked={filter.errorsOnly}
            onChange={(e) => set({ errorsOnly: e.target.checked })}
            type="checkbox"
          />{" "}
          warnings and errors only
        </label>
        <label>
          <input checked={follow} onChange={(e) => setFollow(e.target.checked)} type="checkbox" />{" "}
          follow the tail
        </label>
      </div>

      {records.length === 0 ? (
        <p className="admin-empty">
          {state.live
            ? "Nothing logged yet. This page checks again every few seconds."
            : "This run logged nothing (it ran before the run log existed, or its log expired after 7 days)."}
        </p>
      ) : (
        <table className="admin-table">
          <thead>
            <tr>
              <th>#</th>
              <th>+s</th>
              <th>Source</th>
              <th>Where</th>
              <th>What happened</th>
              <th>Detail</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const offset = offsetSeconds(records[0], r);
              return (
                <tr
                  key={r.seq}
                  style={isProblem(r) ? { color: isError(r) ? "#b42318" : "#b54708" } : undefined}
                >
                  <td>{r.seq}</td>
                  <td title={r.ts}>{offset === null ? "" : offset.toFixed(1)}</td>
                  <td>{r.source}</td>
                  <td>{whereOf(r)}</td>
                  <td>{describeRecord(r)}</td>
                  <td>
                    <details>
                      <summary>{r.severity.toLowerCase()}</summary>
                      <pre className="admin-json">{JSON.stringify(r, null, 2)}</pre>
                    </details>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {shown.length > MAX_ROWS ? (
        <p className="admin-muted">
          Showing the newest {MAX_ROWS.toLocaleString("en-US")} of {shown.length.toLocaleString("en-US")}{" "}
          matching records; narrow the filter to see older ones.
        </p>
      ) : null}
      <div ref={bottom} />
    </>
  );
}
