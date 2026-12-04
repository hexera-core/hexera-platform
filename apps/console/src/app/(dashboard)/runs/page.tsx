import Link from "next/link";
import { NavLink } from "@/app/_components/nav-link";
import { redirect } from "next/navigation";

import { auth } from "@/auth";
import { SIGN_IN_GATE } from "@/app/_components/sign-in-gate";
import { DashboardNotice } from "@/app/_components/dashboard-notice";
import { attemptsWords, formatDuration, meshKindWords, runTitle } from "@/app/_components/run-status";
import { RunStatusMark } from "@/app/_components/run-status-mark";
import { When } from "@/app/_components/when-time";
import { ownerIdFromSession } from "@/lib/auth/session";
import { consoleFetch } from "@/lib/hexera-api/console-fetch";

type Run = {
  id: string;
  status: string;
  task_label: string | null;
  is_rerun: boolean;
  created_at: string | null;
  ended_at: string | null;
  attempts: number;
  failed_reason: string | null;
  review_outcome?: string | null;
  geometry_filename?: string | null;
  mesh_kind?: string | null;
};

type RunPage = { items: Run[]; next_cursor: string | null };

export default async function RunsPage({
  searchParams,
}: {
  searchParams?: Promise<{ cursor?: string | string[] }>;
}) {
  const ownerId = ownerIdFromSession(await auth());
  if (!ownerId) {
    redirect(SIGN_IN_GATE);
  }
  const params = await searchParams;
  const cursor = Array.isArray(params?.cursor) ? params.cursor[0] : params?.cursor;
  const page = await consoleFetch<RunPage>(
    `simulation${cursor ? `?cursor=${encodeURIComponent(cursor)}` : ""}`,
    ownerId,
  );

  return (
    // page--wide: the table takes the whole width on a big screen (globals.css). One title and no
    // second New run button - the sidebar's New run is always there.
    <div className="page page--wide">
      <div className="page__head">
        <div>
          <h1 className="page__title">Runs</h1>
          <p className="page__intro">
            Upload a part, answer a few questions, and get a mesh ready for your solver.
          </p>
        </div>
      </div>

      {page === null ? (
        // Fails soft, like every panel. A degraded API costs this table, never the page.
        <DashboardNotice
          body="Refresh the page to try again. Your existing runs are not affected."
          retryLabel="Try again"
          title="We couldn't load your runs"
          tone="error"
        />
      ) : page.items.length === 0 ? (
        <DashboardNotice
          action={{ href: "/runs/new", label: "Start a run" }}
          body="Upload a geometry file and describe what the mesh is for."
          title="No runs yet"
        />
      ) : (
        <section className="panel">
          <table className="table table--rows">
            <thead>
              <tr>
                <th className="col-main">Run</th>
                <th className="col-status">Status</th>
                <th className="col-when">Started</th>
                <th className="col-num col-opt">Duration</th>
              </tr>
            </thead>
            <tbody>
              {page.items.map((run) => (
                <tr key={run.id}>
                  <td className="col-main">
                    {/* the title's link covers the whole row (dashboard.css .row-link) */}
                    <NavLink className="row-link" href={`/runs/${run.id}`}>{runTitle(run)}</NavLink>
                    {meshKindWords(run.mesh_kind) ? (
                      <span className="run-kind">{meshKindWords(run.mesh_kind)}</span>
                    ) : null}
                  </td>
                  <td>
                    <RunStatusMark reviewOutcome={run.review_outcome} status={run.status} />
                  </td>
                  <td className="col-when">
                    <When iso={run.created_at} />
                  </td>
                  <td className="col-num col-opt">
                    {formatDuration(run.created_at, run.ended_at)}
                    {/* attempts only when there was more than one: the usual case says nothing */}
                    {attemptsWords(run.attempts) ? (
                      <span className="cell-faint" title={attemptsWords(run.attempts)?.title}>
                        {" · "}
                        {attemptsWords(run.attempts)?.short}
                      </span>
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {page.next_cursor ? (
            <div className="panel__body">
              <Link
                className="btn"
                href={`/runs?cursor=${encodeURIComponent(page.next_cursor)}`}
              >
                Older runs
              </Link>
            </div>
          ) : null}
        </section>
      )}
    </div>
  );
}
