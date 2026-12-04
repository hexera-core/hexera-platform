// The words of the console's "page not found", said the same way inside the dashboard (with the
// sidebar) and on the bare root page (any address that matches no route at all).

export const NOT_FOUND_TITLE = "Page not found";

export const NOT_FOUND_BODY = "This address doesn't lead to a page. It may be mistyped, or the page may have moved.";

/** The one way out: the runs list, the console's home. A signed-out visitor is sent on to sign-in. */
export const NOT_FOUND_BACK = { href: "/runs", label: "Back to runs" } as const;
