// THE CRS VERIFIER'S VERDICT, for an operator (CRS v5, plan 2026-12-02 section 4): same part or not, who decided
// (the verifier, or the metrics when it could not run), whether it rescued a metric fail or vetoed a pass, each
// repaired site's judgment, the metrics it relied on or overrode, the model and its cost, and the one paragraph the
// customer read. Pure presentation of `run-log.ts` `VerifierView`s; used by the run log and the repair job page.

import type { VerifierView } from "@/lib/admin/run-log";
import { verifierLine } from "@/lib/admin/run-log";

import { Alert, FieldList, Panel } from "./panel";

function Verdict({ v }: { v: VerifierView }) {
  return (
    <div className="admin-verifier">
      {v.override || !v.samePart || !v.meshValid ? (
        <Alert tone={v.samePart && v.meshValid ? "info" : "warn"}>{verifierLine(v)}</Alert>
      ) : (
        <p>{verifierLine(v)}</p>
      )}
      <FieldList
        fields={[
          { label: "File", value: v.fileName || v.fileSha.slice(0, 12) || "—" },
          { label: "Same part", value: v.samePart ? "yes" : "no" },
          { label: "Counts as repaired", value: v.repaired ? "yes" : "no" },
          { label: "Decided by", value: v.decidedBy || "—" },
          { label: "Override", value: v.override || "none" },
          { label: "Metric verdict", value: v.metricVerdict || "—" },
          { label: "Mesh-valid output", value: v.meshValid ? "yes" : "no (hard floor)" },
          { label: "Customer warned", value: v.changesSignificant ? "changes may be significant" : "no" },
          { label: "Model", value: v.model || "—" },
          {
            label: "Cost",
            value: v.cached ? "cached (no call)" : v.costUsd !== null ? `$${v.costUsd.toFixed(4)}` : "—",
          },
        ]}
      />
      {v.error ? <Alert>{`Verifier did not decide: ${v.error}`}</Alert> : null}
      {v.reasons.length > 0 ? (
        <>
          <h3>Reasons</h3>
          <ul>
            {v.reasons.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
        </>
      ) : null}
      {v.sites.length > 0 ? (
        <table className="admin-table">
          <thead>
            <tr>
              <th>Site</th>
              <th>Same part</th>
              <th>Why</th>
            </tr>
          </thead>
          <tbody>
            {v.sites.map((s) => (
              <tr key={s.id}>
                <td>{s.id}</td>
                <td>{s.same_part ? "yes" : "no"}</td>
                <td>{s.reason}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
      {v.metrics.length > 0 ? (
        <table className="admin-table">
          <thead>
            <tr>
              <th>Metric</th>
              <th>Result</th>
              <th>Verifier</th>
              <th>Why</th>
            </tr>
          </thead>
          <tbody>
            {v.metrics.map((m) => (
              <tr key={m.name}>
                <td>{m.name}</td>
                <td>{m.status}</td>
                <td>
                  {v.overrode.includes(m.name) ? "overrode" : v.reliedOn.includes(m.name) ? "relied on" : ""}
                </td>
                <td>{m.reason}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
      {v.customerSummary ? (
        <>
          <h3>What the customer read</h3>
          <p>{v.customerSummary}</p>
        </>
      ) : null}
    </div>
  );
}

export function VerifierPanel({ verdicts }: { verdicts: readonly VerifierView[] }) {
  if (verdicts.length === 0) return null;
  return (
    <Panel
      title="Verifier"
      heading={`${verdicts.length} delivered file(s) judged: it wins over the metrics; only a mesh-invalid output is a hard floor`}
    >
      {verdicts.map((v) => (
        <Verdict key={v.seq} v={v} />
      ))}
    </Panel>
  );
}
