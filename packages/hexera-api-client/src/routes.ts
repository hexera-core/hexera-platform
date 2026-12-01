export const HEXERA_API_PREFIX = "/api/v1" as const;

type PathSegment = string | number;

// THE PATH SHAPE, declared here rather than imported from client.ts, which already imports this
// module - the other direction would be a cycle. `client.ts` re-exports it as `HexeraApiPath`.
//
// The BUILDERS below are annotated with it explicitly. Without the annotation TypeScript widens
// their return to plain `string` - `segment()` returns string, so the template literal loses the
// prefix it provably starts with - and `request()` then refuses the very routes this module exists
// to provide. The constant routes infer it correctly on their own; only the functions need saying.
type ApiPath = `${typeof HEXERA_API_PREFIX}${string}`;

function segment(value: PathSegment): string {
  return encodeURIComponent(String(value));
}

export const hexeraApiRoutes = {
  // THE CROSS-TENANT SURFACE. Every route below `admin` reads across all tenants and is gated by
  // its own credential (X-Admin-Key / ADMIN_API_KEY), which is deliberately NOT the MESH_API_KEY
  // the console and worker hold. Anything calling these is an operator tool, never a customer one.
  adminOpsActivity: `${HEXERA_API_PREFIX}/admin/ops/activity`,
  // One run's "why" record: every decision it made on its own and the rule behind it.
  adminOpsJobWhy: (jobId: PathSegment): ApiPath =>
    `${HEXERA_API_PREFIX}/admin/ops/jobs/${segment(jobId)}/why`,
  // One run's repair investigation trace (dev diagnostics): per region, why no package.
  adminOpsJobRepairTrace: (jobId: PathSegment): ApiPath =>
    `${HEXERA_API_PREFIX}/admin/ops/jobs/${segment(jobId)}/repair-trace`,
  // One run's run log: worker lifecycle, graph nodes, mesh runs and every CRS agent step, paged by
  // `after` (the last seq a reader holds) so a live view polls for only what is new.
  adminOpsJobRunLog: (jobId: PathSegment, query: { after?: number; limit?: number } = {}): ApiPath => {
    const params = new URLSearchParams();
    if (query.after) params.set("after", String(query.after));
    if (query.limit !== undefined) params.set("limit", String(query.limit));
    const suffix = params.toString();
    return `${HEXERA_API_PREFIX}/admin/ops/jobs/${segment(jobId)}/run-log${suffix ? `?${suffix}` : ""}`;
  },
  adminOpsOrganization: (organizationId: PathSegment): ApiPath =>
    `${HEXERA_API_PREFIX}/admin/ops/organizations/${segment(organizationId)}`,
  adminOpsOrganizationCreditGrants: (organizationId: PathSegment): ApiPath =>
    `${HEXERA_API_PREFIX}/admin/ops/organizations/${segment(organizationId)}/credit-grants`,
  adminOpsOrganizationManualPlan: (organizationId: PathSegment): ApiPath =>
    `${HEXERA_API_PREFIX}/admin/ops/organizations/${segment(organizationId)}/manual-plan`,
  adminOpsOrganizations: (limit?: number): ApiPath =>
    limit === undefined
      ? `${HEXERA_API_PREFIX}/admin/ops/organizations`
      : `${HEXERA_API_PREFIX}/admin/ops/organizations?limit=${segment(limit)}`,
  // THE OPERATOR REPAIR QUEUE. Cross-tenant like the rest of `admin`: one list over every
  // customer's repair jobs, for this service's own staff.
  adminRepairQueue: (query: { limit?: number; offset?: number; operator?: string; status?: string;
                              unassigned?: boolean } = {}): ApiPath => {
    const params = new URLSearchParams();
    if (query.status) params.set("status", query.status);
    if (query.operator) params.set("operator", query.operator);
    if (query.unassigned) params.set("unassigned", "true");
    if (query.limit !== undefined) params.set("limit", String(query.limit));
    if (query.offset) params.set("offset", String(query.offset));
    const suffix = params.toString();
    return `${HEXERA_API_PREFIX}/admin/repair/queue${suffix ? `?${suffix}` : ""}`;
  },
  adminRepairThroughput: `${HEXERA_API_PREFIX}/admin/repair/throughput`,
  adminRepairJob: (jobId: PathSegment): ApiPath =>
    `${HEXERA_API_PREFIX}/admin/repair/jobs/${segment(jobId)}`,
  adminRepairJobAssign: (jobId: PathSegment): ApiPath =>
    `${HEXERA_API_PREFIX}/admin/repair/jobs/${segment(jobId)}/assign`,
  adminRepairJobDecide: (jobId: PathSegment): ApiPath =>
    `${HEXERA_API_PREFIX}/admin/repair/jobs/${segment(jobId)}/decide`,
  adminBillingLedger: (organizationId: PathSegment): ApiPath =>
    `${HEXERA_API_PREFIX}/admin/billing/organizations/${segment(organizationId)}/ledger`,
  adminBillingInvoices: (organizationId: PathSegment): ApiPath =>
    `${HEXERA_API_PREFIX}/admin/billing/organizations/${segment(organizationId)}/invoices`,
  adminBillingOrganizations: `${HEXERA_API_PREFIX}/admin/billing/organizations`,
  adminBillingPlans: `${HEXERA_API_PREFIX}/admin/billing/plans`,
  adminBillingUsage: `${HEXERA_API_PREFIX}/admin/billing/usage`,
  // The customer-facing billing surface, scoped to the caller's own organisation.
  billing: `${HEXERA_API_PREFIX}/billing`,
  billingCheckout: `${HEXERA_API_PREFIX}/billing/checkout`,
  billingCreditsCheckout: `${HEXERA_API_PREFIX}/billing/credits/checkout`,
  billingPlans: `${HEXERA_API_PREFIX}/billing/plans`,
  billingPortal: `${HEXERA_API_PREFIX}/billing/portal`,
  chatHistory: (sessionId: PathSegment): ApiPath =>
    `${HEXERA_API_PREFIX}/chat/history/${segment(sessionId)}`,
  chatMessage: `${HEXERA_API_PREFIX}/chat/message`,
  clientConfig: `${HEXERA_API_PREFIX}/client-config`,
  simulation: (jobId: PathSegment): ApiPath =>
    `${HEXERA_API_PREFIX}/simulation/${segment(jobId)}`,
  simulationDispute: (jobId: PathSegment): ApiPath =>
    `${HEXERA_API_PREFIX}/simulation/${segment(jobId)}/dispute`,
  simulationSurface: (jobId: PathSegment): ApiPath =>
    `${HEXERA_API_PREFIX}/simulation/${segment(jobId)}/surface`,
  uploadStepFile: `${HEXERA_API_PREFIX}/upload/step-file`,
  wsStream: (jobId: PathSegment): ApiPath =>
    `${HEXERA_API_PREFIX}/ws/${segment(jobId)}/stream`,
  wsTicket: `${HEXERA_API_PREFIX}/ws/ticket`,
} as const;

export type HexeraApiRoute =
  | (typeof hexeraApiRoutes)[keyof typeof hexeraApiRoutes]
  | ReturnType<(typeof hexeraApiRoutes)["adminBillingInvoices"]>
  | ReturnType<(typeof hexeraApiRoutes)["adminBillingLedger"]>
  | ReturnType<(typeof hexeraApiRoutes)["adminOpsOrganizations"]>
  | ReturnType<(typeof hexeraApiRoutes)["adminOpsOrganization"]>
  | ReturnType<(typeof hexeraApiRoutes)["adminOpsOrganizationCreditGrants"]>
  | ReturnType<(typeof hexeraApiRoutes)["adminOpsOrganizationManualPlan"]>
  | ReturnType<(typeof hexeraApiRoutes)["chatHistory"]>
  | ReturnType<(typeof hexeraApiRoutes)["simulation"]>
  | ReturnType<(typeof hexeraApiRoutes)["simulationDispute"]>
  | ReturnType<(typeof hexeraApiRoutes)["simulationSurface"]>
  | ReturnType<(typeof hexeraApiRoutes)["wsStream"]>;
