// Whether the sidebar is shown, kept in a cookie so the server renders the page the way the user
// left it (no flash of a sidebar that then hides itself). A plain module: the layout, a Server
// Component, reads these values, so they cannot live in a "use client" file.

export const SIDEBAR_COOKIE = "hx_sidebar";

/** A year: the choice is a preference, not a session. */
const MAX_AGE_S = 365 * 24 * 3600;

/** Hidden only when the cookie says so. Anything else - no cookie, an old value - shows it. */
export function sidebarHidden(value: string | undefined | null): boolean {
  return value === "hidden";
}

/** The width at and under which the sidebar is a bar across the top (dashboard.css). */
export const NARROW_QUERY = "(max-width: 860px)";

/** Whether the Settings fold opens by itself on arriving at a page. In the wide sidebar it opens on
 *  a settings page, so the user sees where they are. On the narrow bar its menu drops OVER the page,
 *  so it never opens by itself there: it waits for a tap. */
export function settingsFoldOpens(inSettings: boolean, narrow: boolean): boolean {
  return inSettings && !narrow;
}

/** The cookie that records the choice. */
export function sidebarCookie(hidden: boolean): string {
  return `${SIDEBAR_COOKIE}=${hidden ? "hidden" : "shown"}; path=/; max-age=${MAX_AGE_S}; samesite=lax`;
}
