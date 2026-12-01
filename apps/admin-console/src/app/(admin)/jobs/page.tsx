import { redirect } from "next/navigation";

import { Panel } from "@/app/_components/panel";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

// OPEN A RUN'S LOG BY ITS ID: the run log is linked from Activity, the repair queue and the why
// page, and this is the way in with only a job id in hand (a customer report, a Cloud Logging line).
export default async function JobLookupPage({
  searchParams,
}: {
  searchParams: Promise<{ job?: string }>;
}) {
  const { job } = await searchParams;
  const id = (job ?? "").trim();
  if (id) redirect(`/jobs/${encodeURIComponent(id)}/log`);
  return (
    <>
      <h1>Run log</h1>
      <Panel title="Open a run">
        <form action="/jobs" className="admin-form" method="get">
          <label className="admin-field-input">
            <span>Job id</span>
            <input name="job" placeholder="3f2c…" required />
          </label>
          <button className="admin-button" type="submit">
            Open its log
          </button>
        </form>
      </Panel>
    </>
  );
}
