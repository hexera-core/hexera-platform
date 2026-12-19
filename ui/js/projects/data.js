// Responsibility: The projects the lists show (GET /api/v1/projects: one row per part's conversation, its runs
//                 inside), read once and shared by every list on the page; one project's title; and a rename that
//                 persists and tells every list at once.
// Boundaries: HTTP through api/client.js. A read waits for an API that is still waking (it can take 20 s from cold)
//             instead of failing at the first slow answer; it reports "failed" only after PATIENCE_MS. Never throws.
import { apiFetch, headers } from "../api/client.js";
import { ready as mockReady } from "../api/mock_workspace.js";

const PATH = "/api/v1/projects";
/** How long a read keeps trying before the list says it could not load: a cold API answers in about 20 s. */
export const PATIENCE_MS = 60000;
/** Waits between tries, in ms; the last one repeats. */
const BACKOFF = [800, 1500, 3000, 5000, 8000];
/** The page's event when a project changed here: detail {id, title, name}. */
export const CHANGED = "hexera:project-changed";

let last = null;          // {items, more}
let pending = null;
const subs = new Set();

function emit() { for (const fn of subs) { try { fn(last); } catch { /* one list never breaks another */ } } }

/** fn(data) after every read and every change; called at once with what is already known. Returns off(). */
export function subscribe(fn) {
  subs.add(fn);
  if (last) fn(last);
  return () => subs.delete(fn);
}

export function known() { return last; }

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** One answer of the API: {ok, body} | {ok: false, retry} (retry false for an answer that will not change). */
async function once(url, opts = {}) {
  try {
    const r = await apiFetch(url, { headers: headers(), ...opts });
    if (r.ok) return { ok: true, body: await r.json() };
    return { ok: false, retry: r.status >= 500 || r.status === 429 || r.status === 408, status: r.status };
  } catch (e) {
    return { ok: false, retry: !(e && (e.status === 401 || e.status === 403)) };
  }
}

/** Read the projects (shared: a read already going is joined). Resolves with the data, or null once PATIENCE_MS has
 *  passed with no answer (or the answer will not change). */
export function read({ patience = PATIENCE_MS } = {}) {
  if (pending) return pending;
  pending = (async () => {
    await mockReady;
    const t0 = Date.now();
    for (let i = 0; ; i++) {
      const got = await once(PATH);
      if (got.ok && got.body && Array.isArray(got.body.items)) {
        last = { items: got.body.items, more: !!got.body.more };
        emit();
        return last;
      }
      const wait = BACKOFF[Math.min(i, BACKOFF.length - 1)];
      if (!got.retry || Date.now() - t0 + wait > patience) return null;
      await sleep(wait);
    }
  })().finally(() => { pending = null; });
  return pending;
}

/** One project's title for the top bar ({id, title, name, file}), or null. */
export async function project(sid) {
  if (!sid) return null;
  await mockReady;
  const got = await once(`${PATH}/${encodeURIComponent(sid)}`);
  return got.ok ? got.body : null;
}

/** Rename a project (empty = its file's name again). Resolves with the project as it reads now, or null when the
 *  server did not take it. Every list on the page hears of it at once. */
export async function rename(sid, name) {
  await mockReady;
  const got = await once(`${PATH}/${encodeURIComponent(sid)}`, { method: "PATCH", body: JSON.stringify({ name }) });
  if (!got.ok || !got.body) return null;
  const p = got.body;
  if (last) {
    last = { ...last, items: last.items.map((x) => (x.session_id === p.session_id ? { ...x, title: p.title, name: p.name } : x)) };
    emit();
  }
  try { globalThis.dispatchEvent(new CustomEvent(CHANGED, { detail: p })); } catch { /* no window */ }
  return p;
}

