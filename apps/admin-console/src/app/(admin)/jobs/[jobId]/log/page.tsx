import { Alert } from "@/app/_components/panel";
import { readJobRunLog } from "@/lib/admin/read";

import { RunLogViewer } from "./viewer";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

// ONE RUN'S RUN LOG: what the worker, the graph's nodes, the meshers and the CRS agents did, in
// order (contracts/run_log.py in the platform repo). After a run it is the step timeline; during
// one the viewer polls for new records every few seconds and follows the tail.

export default async function JobRunLogPage({ params }: { params: Promise<{ jobId: string }> }) {
  const { jobId } = await params;
  const first = await readJobRunLog(jobId, 0, 2000);

  return (
    <>
      <h1>Run log</h1>
      <p className="admin-lede">
        Run {jobId}. Every step the worker, the pipeline, the meshers and the CAD repair agents took,
        tagged with the file and phase it belongs to. <a href={`/jobs/${jobId}/why`}>Why it decided
        what it did</a>.
      </p>
      {first.error || !first.data ? (
        <Alert>{first.error ?? "The run log could not be read."}</Alert>
      ) : (
        <RunLogViewer initial={first.data} jobId={jobId} />
      )}
    </>
  );
}
