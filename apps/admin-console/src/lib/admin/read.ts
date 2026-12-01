// Reads the product API's cross-tenant launch-operator surface on the admin console's behalf.

import { hexeraApiRoutes, HexeraApiError, type HexeraApiPath } from "@hexera/api-client";

import { getHexeraApiClient } from "@/lib/hexera-api/server";

export type Read<T> = { data: T; error: null } | { data: null; error: string };

export type AdminRun = {
  attempts: number;
  charged_credits: number;
  created_at: string | null;
  duration_seconds: number | null;
  ended_at: string | null;
  failed_reason: string | null;
  id: string;
  lease_heartbeat_at: string | null;
  organization_id: string;
  organization_name: string;
  owner_id: string;
  pipeline_backend: string;
  pipeline_dispatch_state: string;
  pipeline_execution_id: string;
  pipeline_launch_error: string;
  pipeline_submitted_at: string | null;
  started_at: string | null;
  status: string;
  task_label: string;
  updated_at: string | null;
};

export type AdminUsagePeriod = {
  entries: number;
  granted: number;
  period: string | null;
  spent: number;
};

export type AdminTrace = {
  attempt: number | null;
  created_at: string | null;
  execution_generation: number;
  job_id: string;
  kind: string;
  name: string;
  payload: unknown;
  record_type: string;
  seq: number;
};

export type AdminOrganization = {
  active_runs: number;
  balance: number;
  created_at: string | null;
  current_period_end: string | null;
  has_billing_account: boolean;
  id: string;
  included_credits: number;
  last_run_at: string | null;
  name: string;
  plan: string;
  run_count: number;
  slug: string;
  status: string;
  stripe_customer_id: string;
};

export type AdminMember = {
  email: string;
  name: string;
  role: string;
};

export type AdminLedgerEntry = {
  amount: number;
  created_at: string | null;
  entry_type: string;
  id: string;
  metered_at: string | null;
  overage: number;
  reason: string;
};

function ok<T>(data: T): Read<T> {
  return { data, error: null };
}

function failed<T>(error: unknown): Read<T> {
  if (error instanceof HexeraApiError) {
    if (error.status === 404) {
      const detail = apiDetail(error.body).toLowerCase();
      if (detail.includes("organisation not found")) {
        return { data: null, error: "Organization not found." };
      }
      // A 404 CARRYING A DETAIL IS AN ANSWER, NOT A MISSING SURFACE. The unconfigured-credential
      // case answers 404 with no detail, deliberately, so it does not advertise the capability -
      // but a route that says "repair job not found" has answered, and reporting that as a
      // credential problem sends an operator to investigate the wrong thing entirely.
      if (detail) return { data: null, error: apiDetail(error.body) };
      return { data: null, error: "ADMIN_API_KEY is not set on the product API." };
    }
    if (error.status === 403) return { data: null, error: "The admin credential was refused." };
    return { data: null, error: `Product API returned ${error.status}.` };
  }
  return { data: null, error: error instanceof Error ? error.message : String(error) };
}

function apiDetail(body: string): string {
  try {
    const parsed = JSON.parse(body) as { detail?: unknown };
    return typeof parsed.detail === "string" ? parsed.detail : "";
  } catch {
    return body;
  }
}

function adminHeaders(env: NodeJS.ProcessEnv = process.env): HeadersInit {
  return { "X-Admin-Key": env.ADMIN_API_KEY ?? "" };
}

async function request<T>(path: HexeraApiPath, init: RequestInit = {}): Promise<Read<T>> {
  try {
    return ok(
      await getHexeraApiClient().request<T>(path, {
        cache: "no-store",
        ...init,
        headers: { ...adminHeaders(), ...(init.headers ?? {}) },
      }),
    );
  } catch (error) {
    return failed<T>(error);
  }
}

// ONE RUN'S WHY RECORD (docs/RULES.md in the platform repo): each decision the run made on its own,
// the rule ID behind it, and the facts that rule read.
export type AdminWhyDecision = {
  also: string[];
  alternatives: unknown[];
  decided: string;
  inputs: Record<string, unknown>;
  rule: string;
  rules_version: string;
  source: string;
  stage: string;
  value: unknown;
  words: string;
};

export type AdminJobWhy = {
  decisions: AdminWhyDecision[];
  job_id: string;
  recorded_at: string | null;
  rules_version: string;
  sentences: string[];
};

export async function readJobWhy(jobId: string): Promise<Read<AdminJobWhy>> {
  return request(hexeraApiRoutes.adminOpsJobWhy(jobId));
}

export type AdminRepairOutcome = {
  edits: { kept: number; rolled_back: Record<string, number>; tried: number };
  end: string;
  form: string;
  model_calls: number;
  reason: string;
  region: number | null;
  seconds: number;
  tier: string;
  tool_calls: number;
  why_no_package: string;
};

export type AdminRepairTraceSection = {
  lines: Record<string, unknown>[];
  outcomes: AdminRepairOutcome[];
  transcript: Record<string, unknown>;
  truncated: boolean;
};

// The first repair's trace, and the mesher handback's own when one ran.
export type AdminRepairTrace = AdminRepairTraceSection & {
  handback?: AdminRepairTraceSection;
  job_id: string;
};

// Dev diagnostics (CAD_REPAIR_INVESTIGATION_TRACE): a 404 means the run traced nothing.
export async function readJobRepairTrace(jobId: string): Promise<Read<AdminRepairTrace>> {
  return request(hexeraApiRoutes.adminOpsJobRepairTrace(jobId));
}

// ONE RUN'S RUN LOG (contracts/run_log.py in the platform repo): worker lifecycle, graph nodes,
// mesh runs and every CRS agent step, in order. `after` is the last seq the reader holds.
export type RunLogRecord = {
  [field: string]: unknown;
  event: string;
  job_id: string;
  seq: number;
  severity: string;
  source: string;
  ts: string;
};

export type AdminRunLog = {
  error: string;
  job_id: string;
  last_seq: number;
  live: boolean;
  more: boolean;
  records: RunLogRecord[];
  status: string;
  summary: {
    by_source: Record<string, number>;
    errors: number;
    files: { name: string; sha256: string }[];
  };
};

export async function readJobRunLog(
  jobId: string,
  after = 0,
  limit = 2000,
): Promise<Read<AdminRunLog>> {
  return request(hexeraApiRoutes.adminOpsJobRunLog(jobId, { after, limit }));
}

export async function readActivity(): Promise<Read<{ runs: AdminRun[] }>> {
  return request(hexeraApiRoutes.adminOpsActivity);
}

export async function readCustomers(): Promise<
  Read<{ billing_enabled: boolean; organizations: AdminOrganization[] }>
> {
  return request(hexeraApiRoutes.adminOpsOrganizations(0));
}

export async function readCustomer(
  organizationId: string,
): Promise<
  Read<{
    billing_enabled: boolean;
    ledger: AdminLedgerEntry[];
    members: AdminMember[];
    organization: AdminOrganization;
    recent_runs: AdminRun[];
    traces: AdminTrace[];
    usage_periods: AdminUsagePeriod[];
  }>
> {
  return request(hexeraApiRoutes.adminOpsOrganization(organizationId));
}

export async function grantCredits(input: {
  amount: number;
  operationId: string;
  organizationId: string;
  reason: string;
}): Promise<Read<{ balance: number }>> {
  return request(hexeraApiRoutes.adminOpsOrganizationCreditGrants(input.organizationId), {
    body: JSON.stringify({
      amount: input.amount,
      operation_id: input.operationId,
      reason: input.reason,
    }),
    headers: { "Content-Type": "application/json" },
    method: "POST",
  });
}

export async function setManualPlan(input: {
  organizationId: string;
  plan: string;
}): Promise<Read<{ organization: AdminOrganization }>> {
  return request(hexeraApiRoutes.adminOpsOrganizationManualPlan(input.organizationId), {
    body: JSON.stringify({ plan: input.plan }),
    headers: { "Content-Type": "application/json" },
    method: "POST",
  });
}

export function filterCustomers(
  rows: readonly AdminOrganization[],
  query: string,
): AdminOrganization[] {
  const needle = query.trim().toLowerCase();
  if (!needle) return [...rows];
  return rows.filter((row) => {
    const haystack = [
      row.id,
      row.name,
      row.plan || "free",
      row.slug,
      row.status,
      row.stripe_customer_id,
    ].join(" ").toLowerCase();
    return haystack.includes(needle);
  });
}

export function sortCustomers(
  rows: readonly AdminOrganization[],
  sort: string,
  direction: string,
): AdminOrganization[] {
  const dir = direction === "asc" ? 1 : -1;
  const value = (row: AdminOrganization): string | number => {
    switch (sort) {
      case "active":
        return row.active_runs;
      case "balance":
        return row.balance;
      case "created":
        return row.created_at ?? "";
      case "last-run":
        return row.last_run_at ?? "";
      case "plan":
        return row.plan;
      case "runs":
        return row.run_count;
      case "status":
        return row.status;
      default:
        return row.name.toLowerCase();
    }
  };
  return [...rows].sort((a, b) => {
    const left = value(a);
    const right = value(b);
    if (typeof left === "number" && typeof right === "number") return (left - right) * dir;
    return String(left).localeCompare(String(right)) * dir;
  });
}

export function compactDate(iso: string | null): string {
  if (!iso) return "-";
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return "-";
  return parsed.toISOString().slice(0, 10);
}

export function signedNumber(amount: number): string {
  const formatted = new Intl.NumberFormat("en-US").format(Math.abs(amount));
  if (amount === 0) return "0";
  return amount > 0 ? `+${formatted}` : `-${formatted}`;
}

// THE OPERATOR REPAIR QUEUE
//
// One list over every customer's repair jobs, for this service's own staff. The API answers
// `awaiting_human` / `blocked` / `settled` per row rather than leaving each screen to decide what
// a status means, so the presentation below groups by what it was TOLD, never by re-deriving it.

export type RepairJobRow = {
  assigned_at: string | null;
  assigned_operator: string | null;
  awaiting_human: boolean;
  blocked: boolean;
  blocked_reason: string | null;
  created_at: string | null;
  current_strategy: string;
  id: string;
  organization_id: string | null;
  owner_id: string;
  repair_status: string;
  service_priority: number;
  settled: boolean;
  status: string;
  target_engine: string;
  // the mesh run this engagement drives, when there is one (its run log lives under that id)
  simulation_job_id?: string | null;
  updated_at: string | null;
};

export type RepairAttemptRow = {
  attempt_no: number;
  caps: Record<string, unknown> | null;
  created_at: string | null;
  input_sha256: string;
  measurements: Record<string, unknown> | null;
  mode: string;
  output_sha256: string | null;
  profile: string;
  report: Record<string, unknown> | null;
  status: string;
  tool_version: string;
};

export type RepairDecisionRow = {
  actor: string;
  created_at: string | null;
  decision: string;
  from_status: string;
  notes: string | null;
  reason: string | null;
};

export type RepairTarget = {
  code: string;
  entity: string;
  location: { bbox_max?: number[]; bbox_min?: number[]; centroid?: number[] };
  measurements: Record<string, unknown>;
  message: string;
  // "interior" is the one an operator will not spot by rotating the part in a viewer.
  region: string;
  severity: string;
};

export type RepairRecommendation = {
  abstain_reason: string;
  advisor: string;
  confidence: number;
  evidence: Record<string, unknown>;
  profile: string;
  reasons: string[];
  route: string;
  // WHAT THE ADVICE IS ABOUT: the located failure points, so an operator can disagree with the
  // specific defect rather than only with the conclusion.
  targets: RepairTarget[];
  // Always true for now. A screen that renders this as anything but advice is contradicting the
  // payload - which is why the flag travels with it rather than being assumed by the reader.
  shadow: boolean;
};

export type RepairJobDetail = {
  attempts: RepairAttemptRow[];
  available_decisions: string[];
  decisions: RepairDecisionRow[];
  job: RepairJobRow;
  recommendation: RepairRecommendation | null;
};

// WHAT THE ADVICE IS SUGGESTING, in the operator's words rather than the route's name.
export const REPAIR_ROUTE_LABELS: Readonly<Record<string, string>> = {
  abstain: "No recommendation",
  ask_customer: "Ask the customer for a different file",
  conservative_repair: "Try a conservative repair",
  manual_cleanup: "Needs a person",
  mesh_as_is: "Mesh it as it arrived",
};

export function repairRouteLabel(route: string): string {
  return REPAIR_ROUTE_LABELS[route] ?? route.replace(/_/g, " ");
}

export function formatPoint(point: number[] | undefined): string {
  // MILLIMETRES, and the column heading says so. OpenCASCADE transfers a STEP into millimetres on
  // read, so these are not the customer's authored unit - an operator typing an unlabelled number
  // into an inch-authored model would look 25.4 times too far from the defect. Unconverted on
  // purpose: silently rescaling to a guessed unit would be the same mistake with no label at all.
  if (!point || point.length < 3) return "—";
  return point.map((v) => (Math.round(v * 1000) / 1000).toString()).join(", ");
}

export function describeDefectSize(measurements: Record<string, unknown>): string {
  const loop = measurements.boundary_edges;
  const length = measurements.boundary_length;
  if (Array.isArray(loop)) {
    const span = typeof length === "number" ? `, ${Math.round(length * 100) / 100} long` : "";
    return `${loop.length} edge loop${span}`;
  }
  if (typeof measurements.area === "number") return `area ${measurements.area}`;
  if (typeof measurements.length === "number") return `length ${measurements.length}`;
  return "—";
}

export type RepairQueuePage = {
  has_more: boolean;
  limit: number;
  next_offset: number | null;
  offset: number;
  returned: number;
};

export async function readRepairQueue(query: {
  limit?: number;
  offset?: number;
  operator?: string;
  status?: string;
  unassigned?: boolean;
} = {}): Promise<
  Read<{ filter: Record<string, unknown>; jobs: RepairJobRow[]; page?: RepairQueuePage }>
> {
  return request(hexeraApiRoutes.adminRepairQueue(query));
}

export type RepairThroughput = {
  any_delivery_rate: number | null;
  attempts_total: number;
  awaiting_human: number;
  blocked: number;
  blocked_rate: number | null;
  by_state: Record<string, number>;
  delivered_repair_only: number;
  delivered_with_mesh: number;
  in_flight: number;
  jobs_total: number;
  jobs_touched_by_an_operator: number;
  jobs_with_attempts: number;
  mean_seconds_to_delivery: number | null;
  // TWO RATES, as the repository serves them: the share of jobs that reached a downloadable mesh,
  // and the share that got anything at all. null, not zero, when there are no jobs yet - "0% of
  // nothing" reads as a failure.
  mesh_delivery_rate: number | null;
  operator_decisions_total: number;
  retry_decisions: number;
};

export async function readRepairThroughput(): Promise<Read<{ throughput: RepairThroughput }>> {
  return request(hexeraApiRoutes.adminRepairThroughput);
}

export function formatRate(rate: number | null | undefined): string {
  // A missing rate is "—", never "0%" and never "NaN%": they mean opposite things to someone
  // reading a launch dashboard, and printing the wrong one has sunk confidence in better services
  // than this. `undefined` is accepted on purpose - a renamed field on the API side should degrade
  // to "—" rather than to arithmetic on nothing.
  return rate === null || rate === undefined ? "—" : `${Math.round(rate * 100)}%`;
}

export function formatDuration(seconds: number | null): string {
  if (seconds === null) return "—";
  if (seconds < 90) return `${Math.round(seconds)}s`;
  if (seconds < 5400) return `${Math.round(seconds / 60)}m`;
  return `${(seconds / 3600).toFixed(1)}h`;
}

export async function readRepairJob(jobId: string): Promise<Read<RepairJobDetail>> {
  return request(hexeraApiRoutes.adminRepairJob(jobId));
}

export async function assignRepairJob(input: {
  claim?: boolean;
  /** For a release: clear the claim only while this operator holds it (checked by the API). */
  holder?: string;
  jobId: string;
  operator: string;
}): Promise<Read<{ job: RepairJobRow }>> {
  return request(hexeraApiRoutes.adminRepairJobAssign(input.jobId), {
    body: JSON.stringify({
      claim: input.claim ?? true,
      holder: input.holder ?? "",
      operator: input.operator,
    }),
    headers: { "Content-Type": "application/json" },
    method: "POST",
  });
}

export async function decideRepairJob(input: {
  actor: string;
  decision: string;
  jobId: string;
  notes?: string;
  reason?: string;
  strategy?: string;
}): Promise<Read<{ applied: string; decisions: RepairDecisionRow[]; job: RepairJobRow }>> {
  return request(hexeraApiRoutes.adminRepairJobDecide(input.jobId), {
    body: JSON.stringify({
      actor: input.actor,
      decision: input.decision,
      notes: input.notes ?? "",
      reason: input.reason ?? "",
      strategy: input.strategy ?? "",
    }),
    headers: { "Content-Type": "application/json" },
    method: "POST",
  });
}

// WHAT THE OPERATOR IS ASKED TO DO, in the words of the decision rather than the state. A button
// reading "awaiting_strategy" tells nobody what clicking it means.
export const REPAIR_DECISION_LABELS: Readonly<Record<string, string>> = {
  ask_customer: "Ask the customer",
  block: "Stop — cannot proceed",
  choose_strategy: "Choose a strategy",
  deliver: "Deliver mesh",
  deliver_repair: "Deliver repaired CAD only",
  escalate: "Escalate",
  inspect: "Inspect",
  manual_cleanup: "Send to manual cleanup",
  mesh: "Mesh it",
  repair: "Run repair",
  retry: "Try again",
  review_mesh: "Review the mesh",
  review_repair: "Review the repair",
};

// The decisions that stop or hold a customer's job, which the API refuses without a reason. The
// form uses this to REQUIRE the field rather than letting the operator discover it as a 422.
export const REPAIR_DECISIONS_NEEDING_REASON: readonly string[] = [
  "ask_customer",
  "block",
  "escalate",
  "manual_cleanup",
];

export function repairDecisionLabel(decision: string): string {
  return REPAIR_DECISION_LABELS[decision] ?? decision.replace(/_/g, " ");
}

export type RepairQueueGroup = {
  jobs: RepairJobRow[];
  key: "blocked" | "ours" | "settled" | "waiting";
  title: string;
};

export function groupRepairQueue(rows: readonly RepairJobRow[]): RepairQueueGroup[] {
  // GROUPED BY WHO IS HOLDING IT UP, because that is what an operator opening this page needs to
  // know first - not alphabetical order and not raw status. Classification comes from the API's
  // own flags so this page and the service metrics cannot disagree about what a state means.
  const groups: RepairQueueGroup[] = [
    { jobs: [], key: "ours", title: "Ours to move" },
    { jobs: [], key: "waiting", title: "Waiting on a person" },
    { jobs: [], key: "blocked", title: "Blocked" },
    { jobs: [], key: "settled", title: "Settled" },
  ];
  const bucket = (row: RepairJobRow): RepairQueueGroup["key"] => {
    if (row.settled) return "settled";
    if (row.blocked) return "blocked";
    if (row.awaiting_human) return "waiting";
    return "ours";
  };
  for (const row of rows) {
    const key = bucket(row);
    groups.find((g) => g.key === key)?.jobs.push(row);
  }
  return groups.filter((g) => g.jobs.length > 0);
}

export function repairStatusLabel(status: string): string {
  return status.replace(/_/g, " ");
}
