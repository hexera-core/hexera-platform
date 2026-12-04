// What the Account page's two small forms say. Pure, so each sentence is tested where it is written.

/** The shortest password the form accepts (the field's own minLength, as before). */
export const MIN_PASSWORD = 8;

/** Why a new password cannot be sent yet, or null when it can: typed twice, the same both times, long
 *  enough. Checked in the browser before anything is sent, so a typo cannot lock anyone out. */
export function passwordProblem(password: string, confirm: string): string | null {
  if (!password) {
    return "Enter a new password.";
  }
  if (password.length < MIN_PASSWORD) {
    return `Use at least ${MIN_PASSWORD} characters.`;
  }
  if (password !== confirm) {
    return "The two passwords don't match.";
  }
  return null;
}

/** A failed password change, in plain words. The identity service asks for a RECENT sign-in before a
 *  password change and says so with its own code; anything else is reported without a guessed cause. */
export function passwordFailure(code: string): string {
  return code === "auth/requires-recent-login"
    ? "Sign out and back in, then change your password."
    : "Could not change your password. Try again.";
}
