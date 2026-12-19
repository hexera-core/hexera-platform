import { redirect } from "next/navigation";

import { auth } from "@/auth";
import { ProjectsList } from "@/app/_components/projects-host";
import { PROJECTS_HREF } from "@/app/_components/sections";
import { SIGN_IN_GATE } from "@/app/_components/sign-in-gate";
import { ownerIdFromSession } from "@/lib/auth/session";

/** THE PROJECTS PAGE (19 Dec): one row per project - a part's conversation - with the runs made inside it on a small
 *  menu, and a search over them. The list reads on the client (static/js/projects/elements.js), so a waking API shows
 *  "Loading" instead of a page that gave up after a few seconds. */
export default async function ProjectsPage() {
  const ownerId = ownerIdFromSession(await auth());
  if (!ownerId) {
    redirect(SIGN_IN_GATE);
  }
  return (
    // page--wide: the table takes the whole width on a big screen (globals.css). One title and no
    // second New project button - the sidebar's New project is always there.
    <div className="page page--wide">
      <div className="page__head">
        <div>
          <h1 className="page__title">Projects</h1>
          <p className="page__intro">
            Upload a part, answer a few questions, and get a mesh ready for your solver.
          </p>
        </div>
      </div>
      <ProjectsList runsHref={PROJECTS_HREF} />
    </div>
  );
}
