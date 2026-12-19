export type OpsRun = {
  id: string;
  status: string;
  task_label: string | null;
  is_rerun?: boolean;
  created_at: string | null;
  review_outcome?: string | null;
};

export type RunGroup = "active" | "completed" | "failed";

export type RunDotKind = "live" | "ok" | "warn" | "bad" | "idle";

export type RunTransition = {
  run: OpsRun;
  outcome: "succeeded" | "failed";
};

export type DownloadItemSummary = {
  id: string;
  filename: string;
  savePath: string;
  receivedBytes: number;
  totalBytes: number;
  state: "progressing" | "completed" | "cancelled" | "interrupted";
  startedAt: number;
};

export type TabSummary = {
  id: string;
  url: string;
  title: string;
  dot: RunDotKind;
  loading: boolean;
  runId: string | null;
  canGoBack: boolean;
  canGoForward: boolean;
};

export type ShellSnapshot = {
  platform: NodeJS.Platform;
  consoleOrigin: string;
  tabs: TabSummary[];
  activeTabId: string | null;
  runs: OpsRun[];
  runsError: string | null;
  authenticated: boolean;
  userEmail: string | null;
  credits: number | null;
  downloads: DownloadItemSummary[];
  sidebarCollapsed: boolean;
  overlayOpen: boolean;
};

const ACTIVE_STATUSES = new Set(["running", "pending", "queued", "pending_review"]);

export function isRunActive(status: string): boolean {
  return ACTIVE_STATUSES.has(status);
}

export function classifyRunGroup(status: string): RunGroup {
  if (ACTIVE_STATUSES.has(status)) {
    return "active";
  }
  if (status === "failed") {
    return "failed";
  }
  return "completed";
}

export function runDotKind(status: string, reviewOutcome?: string | null): RunDotKind {
  if (ACTIVE_STATUSES.has(status)) {
    return "live";
  }
  if (status === "succeeded") {
    return reviewOutcome === "delivered_with_concerns" ? "warn" : "ok";
  }
  if (status === "failed") {
    return "bad";
  }
  return "idle";
}

export function formatRunTitle(run: Pick<OpsRun, "id" | "task_label" | "is_rerun">): string {
  const base = run.task_label?.trim() || `Run ${run.id.slice(0, 8)}`;
  return run.is_rerun ? `${base} (rerun)` : base;
}

export function formatRelativeAge(iso: string | null, now: number = Date.now()): string {
  if (!iso) {
    return "";
  }
  const then = Date.parse(iso);
  if (!Number.isFinite(then) || !Number.isFinite(now)) {
    return "";
  }
  const seconds = (now - then) / 1000;
  if (seconds < -60) {
    return "";
  }
  if (seconds < 60) {
    return "now";
  }
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) {
    return `${minutes}m`;
  }
  const hours = Math.floor(minutes / 60);
  if (hours < 24) {
    return `${hours}h`;
  }
  const days = Math.floor(hours / 24);
  return days < 14 ? `${days}d` : `${Math.floor(days / 7)}w`;
}

export function groupRuns(runs: readonly OpsRun[]): Record<RunGroup, OpsRun[]> {
  const grouped: Record<RunGroup, OpsRun[]> = {
    active: [],
    completed: [],
    failed: [],
  };
  for (const run of runs) {
    grouped[classifyRunGroup(run.status)].push(run);
  }
  return grouped;
}

export function detectCompletedTransitions(
  previous: readonly OpsRun[],
  next: readonly OpsRun[],
): RunTransition[] {
  if (previous.length === 0) {
    return [];
  }
  const prevById = new Map(previous.map((run) => [run.id, run]));
  const transitions: RunTransition[] = [];
  for (const run of next) {
    const prior = prevById.get(run.id);
    if (!prior || !isRunActive(prior.status)) {
      continue;
    }
    if (run.status === "succeeded" || run.status === "failed") {
      transitions.push({ run, outcome: run.status });
    }
  }
  return transitions;
}

export function extractRunIdFromUrl(rawUrl: string): string | null {
  try {
    const parsed = new URL(rawUrl);
    const match = /^\/runs\/([^/]+)$/.exec(parsed.pathname);
    if (!match || match[1] === "new") {
      return null;
    }
    return decodeURIComponent(match[1]);
  } catch {
    return null;
  }
}

export function tabLabelForUrl(rawUrl: string, runs: readonly OpsRun[] = []): string {
  try {
    const parsed = new URL(rawUrl);
    const p = parsed.pathname.replace(/\/+$/, "") || "/";
    if (p === "/" || p === "/runs") {
      return "All Runs";
    }
    if (p === "/runs/new") {
      return "New Run";
    }
    const runMatch = /^\/runs\/([^/]+)$/.exec(p);
    if (runMatch) {
      const id = decodeURIComponent(runMatch[1]);
      const found = runs.find((r) => r.id === id);
      return found ? formatRunTitle(found) : `Run ${id.slice(0, 8)}`;
    }
    if (p === "/settings/meshing") {
      return "Meshing Standard";
    }
    if (p === "/settings/billing") {
      return "Billing & Credits";
    }
    if (p === "/settings/api-keys") {
      return "API Keys";
    }
    if (p === "/settings/account") {
      return "Account";
    }
    if (p === "/settings/organization") {
      return "Organisation";
    }
    if (p === "/sign-in") {
      return "Sign In";
    }
    if (p === "/sign-up") {
      return "Create Account";
    }
    if (p === "/verify-email") {
      return "Verify Email";
    }
    if (p === "/forgot-password") {
      return "Reset Password";
    }
    return p.slice(1);
  } catch {
    return "Hexera";
  }
}

/**
 * Injected into embedded console.hexera.ai WebContentsViews so the native
 * Hexera Ops desktop shell owns navigation, tabs, and chrome with zero
 * duplicate web sidebar or marketing header.
 */
export const DESKTOP_CONSOLE_STRIP_CSS = `
/* Hide website marketing navbar on auth routes */
header.nav {
  display: none !important;
}

/* Center auth card cleanly on the desktop canvas without web top padding */
main.auth {
  min-height: 100vh !important;
  padding-top: 2.5rem !important;
  padding-bottom: 2.5rem !important;
  display: flex !important;
  flex-direction: column !important;
  align-items: center !important;
  justify-content: center !important;
}

/* Hide duplicate web sidebar; desktop Ops sidebar owns navigation & run list */
.shell {
  grid-template-columns: 1fr !important;
}

.shell > aside.sidebar,
.shell__show {
  display: none !important;
}

.shell > main.main {
  grid-column: 1 / -1 !important;
  width: 100% !important;
  max-width: 100% !important;
}
`;
