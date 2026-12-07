import Link from "next/link";

import { Alert, EmptyState, Panel, StatRow } from "@/app/_components/panel";
import { VerifierPanel } from "@/app/_components/verifier-panel";
import {
  compactDate,
  describeDefectSize,
  formatPoint,
  readJobRunLog,
  readRepairJob,
  repairDecisionLabel,
  repairRouteLabel,
  repairStatusLabel,
  REPAIR_DECISIONS_NEEDING_REASON,
  type RepairAttemptRow,
  type RepairDecisionRow,
} from "@/lib/admin/read";
import { verifierVerdicts } from "@/lib/admin/run-log";

import { RepairClaimForm, RepairDecisionForm } from "../forms";

export const dynamic = "force-dynamic";

// The strategies the API accepts for `choose_strategy`; it refuses anything else, so an addition
// here that the service does not declare is a 422 rather than a silent new behaviour.
const REPAIR_STRATEGIES = ["conservative", "mesh_ready", "manual_review"] as const;
export const runtime = "nodejs";

// ONE JOB, AND WHAT MAY BE DONE TO IT.
//
// The buttons are built from `available_decisions`, which the API derives from the one transition
// table. A screen that composed its own menu would offer moves the database then refuses, and the
// operator would learn the difference from a 409.

function defectSummary(report: Record<string, unknown> | null): string {
  if (!report) return "";
  // The attempt's report is the typed RepairResult payload. Read defensively: an older attempt may
  // predate a field, and a half-shown report is better than a page that will not render.
  const inner = (report.report ?? report) as Record<string, unknown>;
  const summary = typeof inner.summary === "string" ? inner.summary : "";
  const defects = Array.isArray(inner.defects) ? inner.defects : [];
  const codes = defects
    .map((d) => (d as { code?: unknown }).code)
    .filter((c): c is string => typeof c === "string");
  if (codes.length === 0) return summary;
  return summary ? `${summary} (${codes.join(", ")})` : codes.join(", ");
}

function AttemptTable({ attempts }: { attempts: readonly RepairAttemptRow[] }) {
  return (
    <table className="admin-table">
      <thead>
        <tr>
          <th>#</th>
          <th>Profile</th>
          <th>Tool</th>
          <th>Result</th>
          <th>Bytes in</th>
          <th>Bytes out</th>
          <th>What it found</th>
          <th>When</th>
        </tr>
      </thead>
      <tbody>
        {attempts.map((a) => (
          <tr key={a.attempt_no}>
            <td>{a.attempt_no}</td>
            <td>{a.profile || "—"}</td>
            <td>{a.tool_version || "—"}</td>
            <td>{a.status ? repairStatusLabel(a.status) : "—"}</td>
            {/* THE AUDIT PAIR, on the screen. An inspection shows no output because it produced
                none; a repair that shows the same digest in both columns changed nothing. */}
            <td title={a.input_sha256}>{a.input_sha256.slice(0, 12)}</td>
            <td title={a.output_sha256 ?? ""}>
              {a.output_sha256 ? a.output_sha256.slice(0, 12) : "no new geometry"}
            </td>
            <td>{defectSummary(a.report) || "—"}</td>
            <td>{compactDate(a.created_at)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function DecisionHistory({ decisions }: { decisions: readonly RepairDecisionRow[] }) {
  return (
    <table className="admin-table">
      <thead>
        <tr>
          <th>Decision</th>
          <th>From</th>
          <th>Who</th>
          <th>Why</th>
          <th>Notes</th>
          <th>When</th>
        </tr>
      </thead>
      <tbody>
        {decisions.map((d, index) => (
          <tr key={`${d.created_at}-${index}`}>
            <td>{repairDecisionLabel(d.decision)}</td>
            <td>{d.from_status ? repairStatusLabel(d.from_status) : "—"}</td>
            <td>{d.actor}</td>
            <td>{d.reason ?? "—"}</td>
            <td>{d.notes ?? "—"}</td>
            <td>{compactDate(d.created_at)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

// The verifier writes at the END of a repair, so a long run's verdict can sit past the first page of its log: read
// every page (following `last_seq`), up to a bound, and keep only the verdicts.
const MAX_LOG_PAGES = 25;

async function readVerdicts(simulationJobId: string) {
  const out = [];
  let after = 0;
  for (let page = 0; page < MAX_LOG_PAGES; page++) {
    const read = await readJobRunLog(simulationJobId, after);
    if (!read.data) break;
    out.push(...verifierVerdicts(read.data.records));
    if (!read.data.more || read.data.last_seq <= after) break;
    after = read.data.last_seq;
  }
  return out;
}

export default async function RepairJobPage({
  params,
}: {
  params: Promise<{ jobId: string }>;
}) {
  const { jobId } = await params;
  const detail = await readRepairJob(jobId);

  if (detail.error || !detail.data) {
    return (
      <>
        <h1>Repair job</h1>
        <Alert>{detail.error ?? "This repair job could not be read."}</Alert>
      </>
    );
  }

  const { attempts, available_decisions: available, decisions, job, recommendation } =
    detail.data;
  // THE VERIFIER'S VERDICT lives in the run's log (`v5_verifier`); a run with no log (expired, or before the
  // verifier) simply shows no panel
  const verdicts = job.simulation_job_id ? await readVerdicts(job.simulation_job_id) : [];

  return (
    <>
      <h1>Repair job {job.id.slice(0, 8)}</h1>
      <p className="admin-muted">
        <Link href="/repair">← the queue</Link>
        {job.simulation_job_id ? (
          <>
            {" · "}
            <Link href={`/jobs/${job.simulation_job_id}/log`}>run log</Link>
          </>
        ) : null}
      </p>

      <Panel title="Where it stands">
        <StatRow
          stats={[
            { label: "Status", value: repairStatusLabel(job.status) },
            {
              label: "Inspection",
              value: job.repair_status ? repairStatusLabel(job.repair_status) : "not inspected",
            },
            { label: "Strategy", value: job.current_strategy || "not chosen" },
            { label: "Target engine", value: job.target_engine || "—" },
            { label: "Customer", value: job.owner_id },
            { label: "Priority", value: String(job.service_priority) },
            { label: "Operator", value: job.assigned_operator ?? "unclaimed" },
            { label: "Opened", value: compactDate(job.created_at) },
          ]}
        />
        {job.blocked_reason ? <Alert>{job.blocked_reason}</Alert> : null}
      </Panel>

      <Panel title={job.assigned_operator ? "Claimed" : "Unclaimed"}>
        {/* CLAIM FOR MYSELF, RELEASE BACK. The operator is the IAP-verified identity, not a typed
            field, so nobody can decide on somebody else's behalf by editing a form. */}
        <RepairClaimForm holder={job.assigned_operator ?? null} jobId={job.id} />
      </Panel>

      {recommendation ? (
        <Panel
          title="Suggestion"
          heading={`advice only — ${recommendation.advisor}, not applied to this job`}
        >
          {/* SHOWN BESIDE THE EVIDENCE, NOT INSTEAD OF IT. An operator should be able to
              disagree with the reasoning rather than only the conclusion - which is also what
              makes a disagreement useful later as a training signal. */}
          <StatRow
            stats={[
              { label: "Suggests", value: repairRouteLabel(recommendation.route) },
              {
                label: "Confidence",
                value:
                  recommendation.route === "abstain"
                    ? "—"
                    : `${Math.round(recommendation.confidence * 100)}%`,
              },
              { label: "Profile", value: recommendation.profile || "—" },
            ]}
          />
          {recommendation.abstain_reason ? (
            <EmptyState note={`No suggestion: ${recommendation.abstain_reason}`} />
          ) : null}
          {recommendation.reasons.length > 0 ? (
            <ul>
              {recommendation.reasons.map((reason) => (
                <li key={reason}>{reason}</li>
              ))}
            </ul>
          ) : null}
        </Panel>
      ) : null}

      {recommendation && recommendation.targets.length > 0 ? (
        <Panel
          title="Where it is broken"
          heading={`${recommendation.targets.length} located failure point(s)`}
        >
          {/* THE DIFFERENCE BETWEEN AN ADVISORY AND A SERVICE. "Your file is invalid" cannot be
              acted on; "this 4-edge loop at (5, 5, 10) bounds a hole on an interior wall" can. */}
          <table className="admin-table">
            <thead>
              <tr>
                <th>Defect</th>
                <th>Entity</th>
                <th>Where on the part</th>
                {/* The unit is part of the heading, not a detail: these are millimetres after the
                    kernel's transfer, whatever unit the customer authored in. */}
                <th>Position (mm)</th>
                <th>Size (mm)</th>
              </tr>
            </thead>
            <tbody>
              {recommendation.targets.map((target) => (
                <tr key={`${target.entity}-${target.code}`}>
                  <td>{target.code.replace(/_/g, " ")}</td>
                  <td>{target.entity}</td>
                  <td>
                    {target.region === "interior" ? "inside the part" : target.region}
                  </td>
                  <td>{formatPoint(target.location.centroid)}</td>
                  <td>{describeDefectSize(target.measurements)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Panel>
      ) : null}

      <Panel title="Decide" heading="What this job may do next, from the transition table">
        {available.length === 0 ? (
          <EmptyState
            note={
              job.settled
                ? "This job has settled. Nothing further happens to it on its own."
                : "No decision is available from this state. It is waiting on something else to move it."
            }
          />
        ) : (
          <div className="admin-actions">
            {available.map((decision) => (
              <RepairDecisionForm
                decision={decision}
                jobId={job.id}
                key={decision}
                needsReason={REPAIR_DECISIONS_NEEDING_REASON.includes(decision)}
                strategies={decision === "choose_strategy" ? REPAIR_STRATEGIES : undefined}
                submitLabel={repairDecisionLabel(decision)}
              />
            ))}
          </div>
        )}
      </Panel>

      <VerifierPanel verdicts={verdicts} />

      <Panel title="CAD Repair System evidence" heading={`${attempts.length} attempt(s)`}>
        {attempts.length === 0 ? (
          <EmptyState note="The CAD Repair System has not inspected or repaired this geometry yet." />
        ) : (
          <AttemptTable attempts={attempts} />
        )}
      </Panel>

      <Panel title="What people decided" heading={`${decisions.length} decision(s)`}>
        {decisions.length === 0 ? (
          <EmptyState note="No decision has been recorded on this job." />
        ) : (
          <DecisionHistory decisions={decisions} />
        )}
      </Panel>
    </>
  );
}
