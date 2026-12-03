// THE RUN LOG, READ FOR A PERSON. Pure helpers for the run log view (jobs/[jobId]/log): merge a
// live poll into what is shown, filter it, and say each record in one line. No I/O here, so the
// view's logic is tested without a browser or an API.

import type { RunLogRecord } from "./read";

export type RunLogFilter = {
  errorsOnly: boolean;
  file: string; // a file's sha256, or "" for every file
  source: string; // "job" | "node" | "mesh" | "crs", or "" for every source
  text: string;
};

export const EMPTY_FILTER: RunLogFilter = { errorsOnly: false, file: "", source: "", text: "" };

// The most records the page keeps in memory; a live tail drops the oldest past this.
export const MAX_SHOWN = 20_000;

// `incoming` appended to `shown`, in seq order, each seq once (a poll may overlap the last one).
export function mergeRecords(
  shown: readonly RunLogRecord[],
  incoming: readonly RunLogRecord[],
  cap = MAX_SHOWN,
): RunLogRecord[] {
  if (incoming.length === 0) return shown as RunLogRecord[];
  const seen = new Set(shown.map((r) => r.seq));
  const out = [...shown];
  for (const record of incoming) {
    if (!seen.has(record.seq)) {
      seen.add(record.seq);
      out.push(record);
    }
  }
  out.sort((a, b) => a.seq - b.seq);
  return out.length > cap ? out.slice(out.length - cap) : out;
}

// The events after which a run writes nothing more: the worker's own end, or the reaper's verdict.
export const CLOSING_EVENTS = [
  "worker_end",
  "worker_crash",
  "worker_timeout",
  "job_reaped_failed",
] as const;

export function logClosed(records: readonly RunLogRecord[]): boolean {
  return records.some((r) => (CLOSING_EVENTS as readonly string[]).includes(r.event));
}

export function isProblem(record: RunLogRecord): boolean {
  return ["WARNING", "ERROR", "CRITICAL"].includes(String(record.severity).toUpperCase());
}

export function isError(record: RunLogRecord): boolean {
  return ["ERROR", "CRITICAL"].includes(String(record.severity).toUpperCase());
}

export function filterRecords(
  records: readonly RunLogRecord[],
  filter: RunLogFilter,
): RunLogRecord[] {
  const text = filter.text.trim().toLowerCase();
  return records.filter((r) => {
    if (filter.source && r.source !== filter.source) return false;
    if (filter.errorsOnly && !isProblem(r)) return false;
    if (filter.file && r.file_sha256 !== filter.file) return false;
    if (text && !JSON.stringify(r).toLowerCase().includes(text)) return false;
    return true;
  });
}

function str(value: unknown): string {
  if (value === null || value === undefined || value === "") return "";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return JSON.stringify(value);
}

function seconds(value: unknown): string {
  return typeof value === "number" ? `${value.toFixed(value < 10 ? 2 : 1)} s` : "";
}

// Where the agent was when it said this: the CRS context (phase, round, defect, op) or the node.
export function whereOf(record: RunLogRecord): string {
  if (record.source === "node") return str(record.node);
  if (record.source === "mesh") return str(record.engine);
  const parts = [
    str(record.phase),
    record.round !== undefined && record.round !== null ? `round ${str(record.round)}` : "",
    str(record.defect_class) || str(record.defect_code),
    str(record.op),
  ].filter(Boolean);
  return parts.join(" · ");
}

// The record in one line: what happened, with the few fields that say how it went.
export function describeRecord(record: RunLogRecord): string {
  const e = record.event;
  if (record.exc_type) {
    return `${e}: ${str(record.exc_type)}: ${str(record.exc_message)}`;
  }
  switch (e) {
    case "worker_start":
      return `worker ${str(record.worker) || str(record.host)} took the job${record.redelivered ? " (redelivered)" : ""}`;
    case "worker_end":
      return `worker finished: ${str(record.status) || "?"} in ${seconds(record.wall_s)}`;
    case "node_start":
      return `${str(record.node)} started`;
    case "node_end":
      return `${str(record.node)} ended in ${seconds(record.wall_s)}`;
    case "mesh_launch":
      return `mesher ${str(record.engine)} launched (limit ${str(record.timeout_s)} s)`;
    case "mesh_end":
      return [
        `mesher ${str(record.engine)} exit ${str(record.rc)} in ${seconds(record.wall_s)}`,
        record.timed_out ? "TIMED OUT" : "",
        record.suspected_oom ? "SUSPECTED OOM" : "",
        record.ran_on ? `on ${str(record.ran_on)}` : "",
      ]
        .filter(Boolean)
        .join(" · ");
    case "phase":
      return `phase → ${str(record.phase)}${record.prev_phase ? ` (after ${str(record.prev_phase)}, ${seconds(record.prev_wall_s)})` : ""}`;
    case "heat":
      return `tried ${str(record.op) || str(record.entrant) || "a repair"}: ${str(record.result) || "?"}`;
    case "file_start":
      return `file ${str(record.file_name)} started`;
    case "file_end":
      return `file ended: ${str(record.result)}${record.reason ? ` (${str(record.reason)})` : ""} in ${seconds(record.wall_s)}`;
    case "heartbeat":
      return `alive · rss ${str(record.rss_mb)} MB · children ${str(record.children_rss_mb)} MB`;
    case "wall_stop":
      return `stopped at the time wall: ${str(record.reason)}`;
    case "diagnosed":
      return `diagnosed ${str(record.defects)} problem(s)`;
    case "v5_verifier": {
      const v = verifierOf(record);
      return v ? verifierLine(v) : "verifier";
    }
    case "v5_verifier_failed":
      return "verifier could not run (the metrics decided)";
    case "v5_done":
      return `CRS done: fixed ${str(record.fixed)} of ${str(record.total)} (${str(record.outcome)})`;
    default: {
      const skip = new Set([
        "event", "seq", "ts", "job_id", "source", "severity", "host", "pid", "crs_ts", "elapsed_s",
        "file_elapsed_s", "file_sha256", "file_name", "phase", "round", "op", "tier", "x_seq",
        "defect_id", "defect_class", "defect_code", "defect_kind", "defect_member", "arm",
        "part_faces", "part_solids", "budget_scale", "x_pid",
      ]);
      const extra = Object.entries(record)
        .filter(([k]) => !skip.has(k))
        .slice(0, 4)
        .map(([k, v]) => `${k}=${str(v).slice(0, 80)}`);
      return extra.length ? `${e}: ${extra.join(", ")}` : e;
    }
  }
}

// Seconds from the first record shown to this one, for the timeline's "+" column.
export function offsetSeconds(first: RunLogRecord | undefined, record: RunLogRecord): number | null {
  if (!first) return null;
  const a = Date.parse(first.ts);
  const b = Date.parse(record.ts);
  return Number.isFinite(a) && Number.isFinite(b) ? (b - a) / 1000 : null;
}

// THE VERIFIER (CRS v5, plan 2026-12-02 section 4): one `v5_verifier` record per delivered file, written by
// cad/repair_v5/verifier.py `Judgment.row()`. Read defensively: an older or partial record is still shown.
export type VerifierSiteJudgment = { id: string; reason: string; same_part: boolean };
export type VerifierMetric = { name: string; reason: string; status: string };
export type VerifierView = {
  cached: boolean;
  changesSignificant: boolean;
  confidence: number | null;
  costUsd: number | null;
  customerSummary: string;
  decidedBy: string;
  error: string;
  fileName: string;
  fileSha: string;
  meshValid: boolean;
  metricVerdict: string;
  metrics: VerifierMetric[];
  model: string;
  overrode: string[];
  override: string; // "rescue" | "veto" | ""
  reasons: string[];
  reliedOn: string[];
  repaired: boolean;
  samePart: boolean;
  seq: number;
  sites: VerifierSiteJudgment[];
};

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.map((v) => str(v)).filter(Boolean) : [];
}

function obj(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

export function verifierOf(record: RunLogRecord): VerifierView | null {
  if (record.event !== "v5_verifier" || typeof record.same_part !== "boolean") return null;
  const v = obj(record.verifier);
  const num = (x: unknown) => (typeof x === "number" && Number.isFinite(x) ? x : null);
  return {
    cached: record.cached === true,
    changesSignificant: record.changes_significant === true,
    confidence: num(v.confidence),
    costUsd: num(v.cost_usd),
    customerSummary: str(record.customer_summary),
    decidedBy: str(record.decided_by),
    error: str(record.error),
    fileName: str(record.file_name),
    fileSha: str(record.file_sha256),
    meshValid: record.mesh_valid === true,
    metricVerdict: str(record.metric_verdict),
    metrics: (Array.isArray(record.metrics) ? record.metrics : []).map((m) => {
      const o = obj(m);
      return { name: str(o.name), reason: str(o.reason), status: str(o.status) };
    }),
    model: str(v.model),
    overrode: strings(v.overrode),
    override: str(record.override),
    reasons: strings(v.reasons),
    reliedOn: strings(v.relied_on),
    repaired: record.repaired === true,
    samePart: record.same_part,
    seq: record.seq,
    sites: (Array.isArray(v.sites) ? v.sites : []).map((s) => {
      const o = obj(s);
      return { id: str(o.id), reason: str(o.reason), same_part: o.same_part === true };
    }),
  };
}

// Every verifier verdict in the log, newest last.
export function verifierVerdicts(records: readonly RunLogRecord[]): VerifierView[] {
  return records.map(verifierOf).filter((v): v is VerifierView => v !== null);
}

// The verdict in one line: same part or not, who decided, and whether it overrode the metrics.
export function verifierLine(v: VerifierView): string {
  const verdict = v.samePart ? "same part" : "NOT the same part";
  const how =
    v.decidedBy === "verifier"
      ? `verifier${v.confidence !== null ? ` (${Math.round(v.confidence * 100)}% sure)` : ""}`
      : `metrics only${v.error ? `: ${v.error}` : ""}`;
  const override = v.override ? ` · ${v.override.toUpperCase()} of a metric ${v.metricVerdict}` : "";
  const floor = v.meshValid ? "" : " · mesh-invalid output: not repaired";
  return `verifier: ${verdict} by ${how}${override}${floor}${v.cached ? " · cached" : ""}`;
}
