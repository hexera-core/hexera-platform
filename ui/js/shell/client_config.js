/* Responsibility: Fetch GET /api/v1/client-config once per page load and hand the whole document
 * to whoever asks for it.
 * Boundaries: one fetch and a cache. It reads nothing else and decides nothing; every caller
 * takes the part it wants and keeps its own degraded-mode default.
 *
 * ONE FETCH, NOT THREE. Opening a finished run used to put three GETs for this document on the
 * wire. `shell/intake_formats.js` cached the answer but had no in-flight guard, and
 * `shell/composer.js` asks it twice (line 96 on the way in, line 456 for the picker), so two
 * requests went out before either could populate that cache; `viewer/viewer.js` then fetched the
 * same document a third time for its own policy block. The cache here is the PROMISE rather than
 * the value, so the second caller joins the first request instead of starting another.
 *
 * AND IT KEEPS THE WHOLE DOCUMENT. `intake_formats` stored only `.intake` and threw the rest
 * away, which is why a second consumer had no choice but to fetch again.
 *
 * A FAILED FETCH IS NOT CACHED. The document is advisory - the server validates every upload and
 * re-checks every flag - so a caller that cannot read it falls back to permissive behaviour, and
 * a page that was offline for one call should be able to ask again rather than stay degraded for
 * the rest of its life. */
import { headers } from "../api/client.js";

let _inFlight = null;
let _cache = null;

/** The whole client-config document, or null when it could not be fetched. */
export async function loadClientConfig() {
  if (_cache) return _cache;
  if (_inFlight) return _inFlight;
  _inFlight = (async () => {
    try {
      const r = await fetch("/api/v1/client-config", { headers: headers() });
      if (!r.ok) return null;
      const doc = await r.json();
      if (!doc || typeof doc !== "object") return null;
      _cache = doc;
      return _cache;
    } catch {
      return null;                     // offline / blocked: every caller falls back permissively
    } finally {
      _inFlight = null;                // a failure is not cached; the next caller may try again
    }
  })();
  return _inFlight;
}

/** Whether this deployment offers per-defect repair review. FALSE ONLY WHEN THE SERVER SAYS SO:
 *  a document we could not read answers `true`, so the page asks and the 409 remains the real
 *  gate. Guessing `false` on a failed fetch would hide a feature that IS switched on. */
export async function reviewEnabled() {
  const cfg = await loadClientConfig();
  if (!cfg || !cfg.review || typeof cfg.review.enabled !== "boolean") return true;
  return cfg.review.enabled;
}

/** Test seam: forget the cached document. Not used by the page. */
export function _resetClientConfig() {
  _cache = null;
  _inFlight = null;
}
