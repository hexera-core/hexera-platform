import { redirect } from "next/navigation";

import { auth } from "@/auth";
import { SIGN_IN_GATE } from "@/app/_components/sign-in-gate";
import { DashboardNotice } from "@/app/_components/dashboard-notice";
import { type Member, memberName, organisationIntro, organisationName } from "@/app/_components/organisation";
import { ownerIdFromSession } from "@/lib/auth/session";
import { consoleFetch } from "@/lib/hexera-api/console-fetch";

type OrganizationView = {
  organization: { id: string; name: string; slug: string } | null;
  members: Member[];
};

export default async function OrganizationPage() {
  const ownerId = ownerIdFromSession(await auth());
  if (!ownerId) {
    redirect(SIGN_IN_GATE);
  }
  const view = await consoleFetch<OrganizationView>("organization", ownerId);
  // The route degrades to an owner-derived view (no organisation) rather than erroring, and an
  // organisation nobody named at sign-up is named after its owner's email: neither has a name to
  // show, so the page says "your organisation" instead of presenting an email as one. The internal
  // id and slug are never shown.
  const name = view ? organisationName(view.organization, view.members, ownerId) : null;

  return (
    <div className="page">
      <div className="page__head">
        <div>
          <p className="page__eyebrow">Workspace</p>
          <h1 className="page__title">Organisation</h1>
          <p className="page__intro">{organisationIntro(name)}</p>
        </div>
      </div>

      {view === null ? (
        <DashboardNotice
          body="Refresh the page to try again. Workspace access is not affected."
          retryLabel="Try again"
          title="We couldn't load workspace details"
          tone="error"
        />
      ) : (
        <section className="panel">
          <div className="panel__head">
            <div>
              <p className="label">Members</p>
              <p className="page__sub">Inviting people is not available yet.</p>
            </div>
          </div>
          <table className="table">
            <thead>
              <tr>
                <th>Name</th>
                <th>Email</th>
                <th>Role</th>
              </tr>
            </thead>
            <tbody>
              {view.members.map((member) => (
                <tr key={member.email}>
                  <td>{memberName(member) ?? <span className="cell-faint">—</span>}</td>
                  <td>{member.email}</td>
                  <td>
                    <span className="label">{member.role}</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </div>
  );
}
