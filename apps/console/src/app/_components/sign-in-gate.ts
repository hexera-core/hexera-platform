// Where a signed-out visitor to a console page is sent, and the one line the sign-in page then says.
// Without the line, someone whose session ran out lands on a bare form with no hint why.

/** The dashboard's sign-in redirect. The deploy check accepts /sign-in with a query string. */
export const SIGN_IN_GATE = "/sign-in?from=console";

/** The hint over the sign-in form, or null when the visitor came to sign in on purpose. */
export function signInHint(from: string | undefined): string | null {
  return from === "console" ? "Sign in to see your runs." : null;
}
