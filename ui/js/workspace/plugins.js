// Responsibility: Load every workspace package that has landed. Each package's ui/js/workspace/<name>/index.js
//                 registers its windows, cards, side panels and Colour by rows with ./registry.js.
// Boundaries: a package that has not landed yet (its index.js is not there) or that fails while loading breaks
//             nothing. Whether it is there is asked first (a HEAD request), so a missing one is never a failed script
//             load on the page; its import is then caught too. One that is there but throws, or that the network
//             lost, is named in a console warning and in `failed`: main.js says so on the page.
import "./frame/index.js";

export const PACKAGES = ["chat", "measures", "compare", "checks", "plot", "pipeline", "studies", "versions"];

/** The packages that should be here and did not load. */
export const failed = [];

/* true: it is there; false: it has not landed; null: the server could not be asked */
async function there(url) {
  try {
    const r = await fetch(url, { method: "HEAD", cache: "no-store" });
    // (a page whose fetch is stood in for answers without a script's type: that is not a package)
    if (r && r.status >= 500) return null;
    return !!(r && r.ok && r.headers && /javascript/i.test(r.headers.get("content-type") || ""));
  } catch { return null; }
}

/** Load the package in folder `name` (once): resolves with its name, or null when it is not there or failed. */
export function loadPackage(name) { return load(name); }

async function load(name) {
  const url = new URL(`./${name}/index.js`, import.meta.url);
  const is = await there(url);
  if (is === null) failed.push(name);
  if (!is) return null;
  return import(url.href).then(() => name).catch((e) => {
    failed.push(name);
    console.warn(`workspace package "${name}" did not load:`, e);
    return null;
  });
}

/** Loaded one by one once every package above is in: package 10's polish sheet comes after theirs, so a cross-screen
 *  fix there wins at equal specificity. */
export const LAST = ["polish"];

/** Resolves with the names of the packages that loaded. */
export const loaded = Promise.all(PACKAGES.map(load)).then(async (names) => {
  const last = [];
  for (const name of LAST) last.push(await load(name));
  return [...names, ...last].filter(Boolean);
});

globalThis.__hexeraWorkspacePackages = loaded;
