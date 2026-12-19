import React from "react";

// The same web fonts ui/index.html requests. They are a <link> rather than next/font because the
// legacy stylesheets name the families directly, and next/font would give them generated names.
const legacyFontLinks = [
  { href: "https://fonts.googleapis.com", rel: "preconnect" },
  { crossOrigin: "anonymous", href: "https://fonts.gstatic.com", rel: "preconnect" },
  {
    href: "https://fonts.googleapis.com/css2?family=Saira+Semi+Condensed:wght@300;400;500;600&family=Cormorant:wght@600&family=Geist:wght@300;400;500;600&family=Geist+Mono:wght@400;500&display=swap",
    precedence: "base",
    rel: "stylesheet",
  },
] as const;

// `precedence` makes each sheet a React stylesheet resource: hoisted into <head> on the server,
// and on a client navigation the new route is not shown until its sheets have loaded. A bare
// <link rel="stylesheet"> renders where it sits, in <body>, and the browser paints the page
// unstyled until it arrives. Resources are also never removed, so the three groups keep every
// sheet in the same cascade order whichever route group added it first.
// clean.css is the console's last word (14 Dec clean screen): it lays out the result panel, the top bar and the run
// box over theme.css, so it sits in the overlay group after it.
const OVERLAYS = new Set(["/static/css/a11y.css", "/static/css/theme.css", "/static/css/clean.css", "/static/css/refit.css",
  "/static/css/workspace.css", "/static/css/chat_look.css", "/static/css/ws_chat.css", "/static/css/press.css"]);

function precedenceOf(href: string): string {
  if (TOKENS.includes(href)) return "base";
  return OVERLAYS.has(href) ? "overlay" : "components";
}

function Sheets({ hrefs }: { hrefs: readonly string[] }) {
  return (
    <>
      {legacyFontLinks.map((link) => (
        <link key={link.href} {...link} />
      ))}
      {hrefs.map((href) => (
        <link href={href} key={href} precedence={precedenceOf(href)} rel="stylesheet" />
      ))}
    </>
  );
}

const TOKENS = ["/static/css/tokens.css", "/static/css/chrome.css"];

// THE PRESS (press.css) last on every route: every button shows the click landed, signed in or not
const AUTH_SHEETS = [...TOKENS, "/static/css/auth.css", "/static/css/a11y.css", "/static/css/press.css"];

// The workbench routes need the whole legacy tree: main.js, stage.js and viewer.js select on
// class names these sheets own. theme.css stays LAST -- it is the overlay that restyles the
// light-mode literals the component sheets still carry.
const DASHBOARD_SHEETS = [
  ...TOKENS,
  // auth.css FIRST, and it is not optional: /settings/api-keys and /settings/account are the
  // only forms inside the shell, and they are built from auth.css's field, input, form and error
  // primitives. Without it those two pages render browser-default inputs and an unstyled error
  // box in the middle of the dashboard.
  "/static/css/auth.css",
  "/static/css/dashboard.css",
  // the Projects lists (static/js/projects/elements.js): the search, the runs button and its menu
  "/static/css/projects.css",
  "/static/css/shell.css",
  "/static/css/chat.css",
  "/static/css/timeline.css",
  "/static/css/result.css",
  "/static/css/viewer.css",
  "/static/css/workbench.css",
  "/static/css/review.css",
  "/static/css/a11y.css",
  "/static/css/theme.css",
  "/static/css/clean.css",
  // the 16 Dec refit (glass work area, folds, hexagon send, one colour per part): after clean.css, the last word
  "/static/css/refit.css",
  // the workspace frame's own sheets and the chat's, in the page from the first paint (18 Dec): workbench.tsx draws the frame itself, so
  // nothing waits for the packages' scripts to lay it out. The packages' sheets still come after these.
  "/static/css/workspace.css",
  "/static/css/chat_look.css",
  // (how a message reads: one that comes before the packages looked like the old chat, then changed)
  "/static/css/ws_chat.css",
  // THE PRESS, last: every pressable thing shows the click landed (static/js/core/press.js is its other half)
  "/static/css/press.css",
];

export function AuthStyles() {
  return <Sheets hrefs={AUTH_SHEETS} />;
}

export function DashboardStyles() {
  return <Sheets hrefs={DASHBOARD_SHEETS} />;
}
