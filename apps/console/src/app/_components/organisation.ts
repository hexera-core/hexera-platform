// What the Organisation page says, kept out of the page so it is testable without a session.

export type Member = { email: string; name: string; role: string };

/**
 * The organisation's real name, or null when it has none to show. An organisation is named from the "Company" typed
 * at sign-up; left blank, the API names it after the owner's email address (application/account_service
 * _provision_organization), and an email is not an organisation's name. A degraded read (no organisation) has none.
 */
export function organisationName(
  organization: { name: string } | null,
  members: Member[],
  ownerId: string,
): string | null {
  const name = (organization?.name ?? "").trim();
  if (!name) {
    return null;
  }
  const emails = new Set([ownerId, ...members.map((m) => m.email)].map((e) => e.trim().toLowerCase()));
  return emails.has(name.toLowerCase()) ? null : name;
}

/** The page's one line: whose organisation it is, and what everyone in it shares. */
export function organisationIntro(name: string | null): string {
  return name
    ? `${name}. Everyone in it shares runs, credits and billing.`
    : "Everyone in your organisation shares runs, credits and billing.";
}

/** A member's name for the table, or null when the API only has their email (shown once, in its own column). */
export function memberName(member: Member): string | null {
  const name = member.name.trim();
  return name && name.toLowerCase() !== member.email.trim().toLowerCase() ? name : null;
}
