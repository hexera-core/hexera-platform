"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { signIn } from "next-auth/react";
import { updatePassword, updateProfile } from "firebase/auth";

import { MIN_PASSWORD, passwordFailure, passwordProblem } from "@/app/_components/account-messages";
import { firebaseAuth } from "@/lib/firebase/client";

/** The display name, and its own Save. The password is a separate form (PasswordForm): one button
 *  used to save both, so a name change could carry a half-typed password with it. */
export function AccountForm({ name }: { name: string }) {
  const router = useRouter();
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(formData: FormData) {
    setBusy(true);
    setNote(null);
    const user = firebaseAuth().currentUser;
    if (!user) {
      setNote("Your session expired. Sign in again.");
      setBusy(false);
      return;
    }
    try {
      const displayName = String(formData.get("name") ?? "").trim();
      const renamed = Boolean(displayName) && displayName !== name;
      if (!renamed) {
        setNote("Nothing to save.");
        return;
      }
      await updateProfile(user, { displayName });
      if (!(await adoptNewName(user))) {
        // "Saved." here would be a lie the user could see: the write landed in Identity
        // Platform, but everything that renders a name reads the session, and the session still
        // says the old one.
        setNote("Saved, but this page will keep showing the old name until you sign in again.");
        return;
      }
      router.refresh();
      setNote("Saved.");
    } catch {
      setNote("Could not save that. Try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form action={submit} className="auth__form">
      <label className="auth__field">
        <span className="label">Display name</span>
        <input autoComplete="name" className="auth__input" defaultValue={name} name="name" type="text" />
      </label>
      {note ? (
        <div aria-live="polite" className="auth__error auth__note" role="status">
          {note}
        </div>
      ) : null}
      <button className="btn btn--gold" disabled={busy} type="submit">
        {busy ? "Saving…" : "Save name"}
      </button>
    </form>
  );
}

/** A new password, typed twice, with its own button. The two are compared here before anything is
 *  sent; the change itself is the same updatePassword call as before. */
export function PasswordForm() {
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(formData: FormData) {
    setNote(null);
    const password = String(formData.get("password") ?? "");
    const problem = passwordProblem(password, String(formData.get("confirm") ?? ""));
    if (problem) {
      setNote(problem);
      return;
    }
    const user = firebaseAuth().currentUser;
    if (!user) {
      setNote("Your session expired. Sign in again.");
      return;
    }
    setBusy(true);
    try {
      await updatePassword(user, password);
      setNote("Password changed.");
    } catch (cause) {
      setNote(passwordFailure((cause as { code?: string })?.code ?? ""));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form action={submit} className="auth__form">
      <label className="auth__field">
        <span className="label">New password</span>
        <input
          autoComplete="new-password"
          className="auth__input"
          minLength={MIN_PASSWORD}
          name="password"
          required
          type="password"
        />
      </label>
      <label className="auth__field">
        <span className="label">Type it again</span>
        <input
          autoComplete="new-password"
          className="auth__input"
          minLength={MIN_PASSWORD}
          name="confirm"
          required
          type="password"
        />
      </label>
      {note ? (
        <div aria-live="polite" className="auth__error auth__note" role="status">
          {note}
        </div>
      ) : null}
      <button className="btn btn--gold" disabled={busy} type="submit">
        {busy ? "Changing…" : "Change password"}
      </button>
    </form>
  );
}

/** Re-mint the Auth.js session against a token that carries the NEW display name.
 *
 * `updateProfile` writes Identity Platform and nothing else. The session's name arrives once,
 * from `authorizeFirebaseSession`'s response at sign-in, and the jwt callback re-reads it only
 * when a fresh `signIn("credentials")` supplies a `user` - so without this the sidebar, this page
 * and /settings/organization all keep the old name indefinitely while the form says "Saved."
 *
 * `getIdToken(true)` is not optional. The SDK hands back the cached token otherwise, whose `name`
 * claim is still the old one, and the re-mint would faithfully restore exactly what it replaced.
 * The same forced refresh, for the same reason, as verify-email-refresh.ts. It is also what
 * carries the new name to the product API, whose `record_login` writes it to `users.name`.
 */
async function adoptNewName(user: { getIdToken: (forceRefresh: boolean) => Promise<string> }) {
  try {
    const idToken = await user.getIdToken(true);
    const result = await signIn("credentials", { idToken, redirect: false });
    return !result?.error;
  } catch {
    return false;
  }
}
