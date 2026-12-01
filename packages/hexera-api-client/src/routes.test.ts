import assert from "node:assert/strict";
import test from "node:test";

import {
  HEXERA_API_PREFIX,
  hexeraApiRoutes,
  resolveHexeraApiUrl,
} from "./index";

test("defines only the FastAPI v1 product API surface", () => {
  assert.equal(HEXERA_API_PREFIX, "/api/v1");
  assert.equal(hexeraApiRoutes.uploadStepFile, "/api/v1/upload/step-file");
  assert.equal(hexeraApiRoutes.clientConfig, "/api/v1/client-config");
  assert.equal(hexeraApiRoutes.chatMessage, "/api/v1/chat/message");
  assert.equal(hexeraApiRoutes.wsTicket, "/api/v1/ws/ticket");
});

test("builds dynamic product API routes with encoded path segments", () => {
  assert.equal(
    hexeraApiRoutes.adminOpsOrganization("org/one"),
    "/api/v1/admin/ops/organizations/org%2Fone",
  );
  assert.equal(
    hexeraApiRoutes.adminOpsOrganizationCreditGrants("org one"),
    "/api/v1/admin/ops/organizations/org%20one/credit-grants",
  );
  assert.equal(
    hexeraApiRoutes.adminOpsOrganizationManualPlan("org one"),
    "/api/v1/admin/ops/organizations/org%20one/manual-plan",
  );
  assert.equal(
    hexeraApiRoutes.adminOpsJobWhy("job/one"),
    "/api/v1/admin/ops/jobs/job%2Fone/why",
  );
  assert.equal(
    hexeraApiRoutes.adminOpsJobRepairTrace("job/one"),
    "/api/v1/admin/ops/jobs/job%2Fone/repair-trace",
  );
  assert.equal(
    hexeraApiRoutes.adminOpsJobRunLog("job/one"),
    "/api/v1/admin/ops/jobs/job%2Fone/run-log",
  );
  assert.equal(
    hexeraApiRoutes.adminOpsJobRunLog("job", { after: 42, limit: 500 }),
    "/api/v1/admin/ops/jobs/job/run-log?after=42&limit=500",
  );
  assert.equal(
    hexeraApiRoutes.adminOpsOrganizations(0),
    "/api/v1/admin/ops/organizations?limit=0",
  );
  assert.equal(
    hexeraApiRoutes.chatHistory("session one"),
    "/api/v1/chat/history/session%20one",
  );
  assert.equal(
    hexeraApiRoutes.simulation("job/one"),
    "/api/v1/simulation/job%2Fone",
  );
  assert.equal(
    hexeraApiRoutes.simulationSurface("job one"),
    "/api/v1/simulation/job%20one/surface",
  );
});

test("resolves product API URLs without accepting Next app endpoints", () => {
  assert.equal(
    resolveHexeraApiUrl("/api/v1/client-config", "https://api.hexera.ai/"),
    "https://api.hexera.ai/api/v1/client-config",
  );

  assert.throws(
    () => resolveHexeraApiUrl("/api/internal/health" as never),
    /outside the Hexera product API/,
  );
});

test("builds the operator repair queue with only the filters it was given", () => {
  assert.equal(hexeraApiRoutes.adminRepairQueue(), "/api/v1/admin/repair/queue");
  assert.equal(
    hexeraApiRoutes.adminRepairQueue({ status: "awaiting_strategy" }),
    "/api/v1/admin/repair/queue?status=awaiting_strategy",
  );
  assert.equal(
    hexeraApiRoutes.adminRepairQueue({ unassigned: true, limit: 25 }),
    "/api/v1/admin/repair/queue?unassigned=true&limit=25",
  );
  // false is an absent filter, not `unassigned=false`: the API reads presence
  assert.equal(
    hexeraApiRoutes.adminRepairQueue({ unassigned: false }),
    "/api/v1/admin/repair/queue",
  );
  // an operator name is a query VALUE and must survive characters a name can contain
  assert.equal(
    hexeraApiRoutes.adminRepairQueue({ operator: "ana lopez" }),
    "/api/v1/admin/repair/queue?operator=ana+lopez",
  );
  // PAGING past the window, with the filter carried along so a later page cannot widen the list
  assert.equal(
    hexeraApiRoutes.adminRepairQueue({ limit: 100, offset: 100, status: "repair_review" }),
    "/api/v1/admin/repair/queue?status=repair_review&limit=100&offset=100",
  );
  // offset 0 is the first page, which is the default - it does not belong in the URL
  assert.equal(
    hexeraApiRoutes.adminRepairQueue({ offset: 0 }),
    "/api/v1/admin/repair/queue",
  );
});

test("builds repair job routes with encoded path segments", () => {
  assert.equal(
    hexeraApiRoutes.adminRepairJob("job/one"),
    "/api/v1/admin/repair/jobs/job%2Fone",
  );
  assert.equal(
    hexeraApiRoutes.adminRepairJobAssign("job one"),
    "/api/v1/admin/repair/jobs/job%20one/assign",
  );
  assert.equal(
    hexeraApiRoutes.adminRepairJobDecide("job one"),
    "/api/v1/admin/repair/jobs/job%20one/decide",
  );
});

test("the throughput route is a constant, not a window someone has to choose", () => {
  assert.equal(hexeraApiRoutes.adminRepairThroughput, "/api/v1/admin/repair/throughput");
});
