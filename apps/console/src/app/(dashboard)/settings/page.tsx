import { redirect } from "next/navigation";

// /settings is an obvious address to type, and it had no page: a dead end. It lives inside the
// (dashboard) group, so the layout's session gate runs first and a signed-out visitor still lands
// on sign-in; a signed-in one lands on their own account settings.
export default function SettingsPage() {
  redirect("/settings/account");
}
