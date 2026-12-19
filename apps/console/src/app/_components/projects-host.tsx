"use client";

import { useEffect, useState } from "react";

// THE PROJECTS LISTS are one plain module the console and the page share (static/js/projects/elements.js): the
// Projects page's <hexera-projects> and the sidebar's <hexera-recent>. They read on the client, so a waking API shows
// "Loading" rather than a page that gave up after a few seconds. Drawn only after mount: React never owns their
// insides, so a re-render or a hydration never undoes what the module drew.

declare module "react" {
  // eslint-disable-next-line @typescript-eslint/no-namespace
  namespace JSX {
    interface IntrinsicElements {
      "hexera-projects": React.DetailedHTMLProps<React.HTMLAttributes<HTMLElement>, HTMLElement> & { "runs-href"?: string };
      "hexera-recent": React.DetailedHTMLProps<React.HTMLAttributes<HTMLElement>, HTMLElement> & {
        "runs-href"?: string;
        limit?: number;
      };
    }
  }
}

function useMounted() {
  const [mounted, setMounted] = useState(false);
  useEffect(() => setMounted(true), []);
  return mounted;
}

/** The Projects page's list: one row per project, a search, a runs menu on each row. */
export function ProjectsList({ runsHref }: { runsHref: string }) {
  return useMounted() ? <hexera-projects runs-href={runsHref} /> : null;
}

/** The sidebar's newest projects. */
export function RecentProjects({ runsHref, limit }: { runsHref: string; limit: number }) {
  return useMounted() ? <hexera-recent limit={limit} runs-href={runsHref} /> : null;
}

/** The two shared modules every console route loads once: the press (every button shows the click landed) and the
 *  projects lists. React hoists and dedupes an async script, so a route change never loads them twice. */
export function ConsoleModules() {
  return (
    <>
      <script async src="/static/js/core/press.js" type="module" />
      <script async src="/static/js/projects/elements.js" type="module" />
    </>
  );
}
