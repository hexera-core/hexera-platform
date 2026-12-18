// Responsibility: Read and write the workspace records (contract workspace-v1, spec Part 8.1): one function per
//                 endpoint - builds, surfaces, outputs, fields, plot series, histograms, studies, versions - and the
//                 chat's message, stop and history.
// Boundaries: every call goes through the one HTTP boundary (api/client.js). Each returns the endpoint's JSON body
//             exactly as the contract's "Returns" column says (listBuilds -> {builds: [...]}, getBuild -> a Build ...).
//             A read the server cannot answer (not there yet, not this account's, offline) resolves to null, never an
//             error the page has to catch: a screen then shows its empty or error state, not a broken frame.
//             With ?mock=1 in the page address the same calls are answered by api/mock_workspace.js from the
//             contract's own examples (api/mock_data/, kept equal to tests/fixtures/workspace/), so a screen built on
//             the mock goes live the moment its endpoint lands. No other module calls fetch for workspace data.
import { ready as mockReady } from "./mock_workspace.js";
import { apiFetch, headers } from "./client.js";
import { getChatHistory, sendMessage as postMessage } from "./endpoints.js";

const enc = encodeURIComponent;
const part = (sid) => `/api/v1/parts/${enc(sid)}`;

async function call(url, opts = {}) {
  await mockReady;
  try {
    const r = await apiFetch(url, { headers: headers(), ...opts });
    if (!r.ok) return null;
    return await r.json();
  } catch {
    return null;
  }
}
const post = (url, body) => call(url, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });

/* builds (8.2) */
/** GET /parts/{sid}/builds -> {builds: [Build]} (summary fields: no steps, tries or pictures). */
export const listBuilds = (sid) => call(`${part(sid)}/builds`);
/** GET /parts/{sid}/builds/{n} -> Build (all fields). */
export const getBuild = (sid, n) => call(`${part(sid)}/builds/${enc(n)}`);
/** GET /parts/{sid}/builds/{n}/surface -> today's viewer payload plus 8.6. */
export const buildSurface = (sid, n) => call(`${part(sid)}/builds/${enc(n)}/surface`);
/** GET /parts/{sid}/builds/{n}/grid-surface -> the light payload (same shape, at most about 300 k faces). */
export const gridSurface = (sid, n) => call(`${part(sid)}/builds/${enc(n)}/grid-surface`);
/** GET /parts/{sid}/builds/{n}/outputs -> {outputs: [Output]}. */
export const buildOutputs = (sid, n) => call(`${part(sid)}/builds/${enc(n)}/outputs`);

/* plots (8.3) */
/** GET /parts/{sid}/fields -> {fields: [Field]}. */
export const fields = (sid) => call(`${part(sid)}/fields`);
/** POST /parts/{sid}/series, body PlotSpec -> Series. */
export const series = (sid, plotSpec) => post(`${part(sid)}/series`, plotSpec || {});
/** GET /parts/{sid}/builds/{n}/histogram?measure=... -> Histogram. */
export const histogram = (sid, n, measure = "scaled_jacobian") =>
  call(`${part(sid)}/builds/${enc(n)}/histogram?measure=${enc(measure)}`);
/** GET /parts/{sid}/builds/{n}/spreads -> Spreads: every number measured on this mesh's elements, as counts. */
export const spreads = (sid, n) => call(`${part(sid)}/builds/${enc(n)}/spreads`);

/* studies (8.4) */
/** GET /parts/{sid}/studies -> {studies: [Study]}. */
export const listStudies = (sid) => call(`${part(sid)}/studies`);
/** GET /parts/{sid}/studies/{id} -> Study with rounds and workers. */
export const getStudy = (sid, id) => call(`${part(sid)}/studies/${enc(id)}`);
/** POST /parts/{sid}/studies/{id}/stop -> {ok: true}. */
export const stopStudy = (sid, id) => post(`${part(sid)}/studies/${enc(id)}/stop`);

/* versions (8.5) */
/** GET /parts/{sid}/versions -> {versions: [Version]}. */
export const listVersions = (sid) => call(`${part(sid)}/versions`);
/** GET /versions/{id} -> Version. */
export const getVersion = (id) => call(`/api/v1/versions/${enc(id)}`);
/** GET /versions/{id}/diff?from={fromId} -> VersionDiff. */
export const versionDiff = (id, fromId) => call(`/api/v1/versions/${enc(id)}/diff?from=${enc(fromId)}`);
/** GET /versions/{id}/bundle -> {url, bytes} (a fresh signed link). */
export const versionBundle = (id) => call(`/api/v1/versions/${enc(id)}/bundle`);
/** DELETE /versions/{id} -> {ok: true} (soft delete). */
export const deleteVersion = (id) => call(`/api/v1/versions/${enc(id)}`, { method: "DELETE" });

/* the chat */
/** POST /chat/message with `context` (Context, 8.3) -> the chat's reply body; null when it was not taken. Screens send
 *  through registry.chat.send, which also draws the message in the chat; this is the bare call under it. */
export async function sendMessage(sid, text, context = null) {
  await mockReady;
  try { return await postMessage(sid, text, context ? { context } : {}); } catch { return null; }
}
/** POST /chat/engineer/{sid}/stop -> {ok: true}: stops the running talk turn between Opus calls. */
export const stopTurn = (sid) => post(`/api/v1/chat/engineer/${enc(sid)}/stop`);
/** GET /chat/history/{sid} -> the conversation; each Opus message may carry steps, cards and answered (8.8). */
export async function history(sid) {
  await mockReady;
  try { return await getChatHistory(sid); } catch { return null; }
}
