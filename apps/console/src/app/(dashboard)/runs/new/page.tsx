import { redirect } from "next/navigation";

import { auth } from "@/auth";
import { SIGN_IN_GATE } from "@/app/_components/sign-in-gate";
import { Workbench } from "@/app/_components/workbench";
import { ownerIdFromSession } from "@/lib/auth/session";

export default async function NewRunPage() {
  const ownerId = ownerIdFromSession(await auth());
  if (!ownerId) {
    redirect(SIGN_IN_GATE);
  }
  return <Workbench bootJobId={null} ownerId={ownerId} />;
}
