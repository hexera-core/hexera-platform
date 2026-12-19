import { cookies } from "next/headers";
import { redirect } from "next/navigation";

import { auth } from "@/auth";
import { APPEARANCE_SCRIPT } from "@/app/_components/appearance-script";
import { SIGN_IN_GATE } from "@/app/_components/sign-in-gate";
import { SignOutButton } from "@/app/_components/auth-buttons";
import { DashboardStyles } from "@/app/_components/legacy-styles";
import { ConsoleModules } from "@/app/_components/projects-host";
import { Shell } from "@/app/_components/shell";
import { SIDEBAR_COOKIE, sidebarHidden } from "@/app/_components/sidebar-state";
import { Sidebar } from "@/app/_components/sidebar";
import { ownerIdFromSession } from "@/lib/auth/session";
import { consoleFetch } from "@/lib/hexera-api/console-fetch";

type CreditBalance = { balance: number; unit: string };

export default async function DashboardLayout({ children }: { children: React.ReactNode }) {
  const session = await auth();
  const ownerId = ownerIdFromSession(session);
  if (!session || !ownerId) {
    redirect(SIGN_IN_GATE);
  }
  // DECISION 4. An unverified address does not reach the product. /verify-email lives in the
  // (auth) group, which has no such gate, so there is no redirect loop.
  if (!session.emailVerified) {
    redirect("/verify-email");
  }

  // read side by side; the credits fail soft to their own row. The recent projects are read by the sidebar's own
  // list on the client (static/js/projects/elements.js), so a waking API never holds the page.
  const [credits, jar] = await Promise.all([
    consoleFetch<CreditBalance>("credits", ownerId),
    cookies(),
  ]);

  return (
    <>
      {/* the saved Settings (Dark / Light, the viewport) on <html> before the shell paints */}
      <script dangerouslySetInnerHTML={{ __html: APPEARANCE_SCRIPT }} id="hexera-appearance" />
      <DashboardStyles />
      <ConsoleModules />
      <Shell initialHidden={sidebarHidden(jar.get(SIDEBAR_COOKIE)?.value)}>
        <Sidebar
          credits={credits && typeof credits.balance === "number" ? credits.balance : null}
          email={ownerId}
          signOut={<SignOutButton compact />}
        />
        <main className="main">{children}</main>
      </Shell>
    </>
  );
}
