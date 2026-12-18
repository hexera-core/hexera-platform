// Responsibility: Say the workspace's numbers in plain words: a build's age and step times, a cell count, a status's
//                 colour role, an engine's short name, a field's value with its unit.
// Boundaries: pure functions of their arguments (and the clock passed in); no DOM, no network.
import { engineLabel } from "../../core/run_format.js";

/** "2 min", "1 h", "yesterday", "5 d", "3 w" - how long ago an ISO time was. */
export function ageWords(iso, now = Date.now()) {
  const t = Date.parse(iso || "");
  if (!isFinite(t)) return "";
  const s = Math.max(0, (now - t) / 1000);
  if (s < 60) return "now";
  if (s < 3600) return `${Math.floor(s / 60)} min`;
  if (s < 86400) return `${Math.floor(s / 3600)} h`;
  if (s < 2 * 86400) return "yesterday";
  if (s < 14 * 86400) return `${Math.floor(s / 86400)} d`;
  return `${Math.floor(s / (7 * 86400))} w`;
}

/** A step's time as the run box says it: "48 s", "2 min 10 s", "6 min 02 s", "1 h 4 min". */
export function stepTime(seconds) {
  const t = Math.round(Number(seconds) || 0);
  if (!(t > 0)) return "";
  if (t < 60) return `${t} s`;
  const h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), s = t % 60;
  if (h) return `${h} h${m ? ` ${m} min` : ""}`;
  return `${m} min${s ? ` ${String(s).padStart(2, "0")} s` : ""}`;
}

/** "3.4 M", "870 k", "12,400" - a cell count short enough for a row. */
export function countWords(n) {
  const v = Number(n);
  if (!isFinite(v)) return "";
  if (v >= 1e6) return `${(v / 1e6).toFixed(v >= 1e7 ? 0 : 1)} M`;
  if (v >= 1e5) return `${Math.round(v / 1e3)} k`;
  return Math.round(v).toLocaleString("en-US");
}

/** The colour role of a build status: the only places status colour is used are the word and the bar. */
export function statusRole(status) {
  return { passed: "ok", notes: "warn", not_delivered: "bad", building: "busy", stopped: "idle" }[status] || "idle";
}

const ENGINE_SHORT = { hexcore: "hex core", bodyfit: "hex core", gmsh: "tets", gmsh_fea: "tets", ftetwild: "tets",
                       netgen: "tets with layers", cfmesh: "hex-dominant", snappy: "hex-dominant",
                       snappyhexmesh: "hex-dominant", polydual: "poly", poly: "poly" };
/** An engine in two or three words for a header ("hex core"), never an id. */
export function engineShort(engine) {
  const t = String(engine || "").trim().toLowerCase();
  return ENGINE_SHORT[t] || engineLabel(engine).toLowerCase();
}

/** A field's value with its unit: "4 mm", "1.2", "97.2 %", "3.4 M" for counts. */
export function fieldValue(field, v) {
  if (v === null || v === undefined || v === "") return "";
  const f = field || {};
  if (typeof v !== "number") return String(v);
  if (/cells|nodes/.test(f.key || "") && v >= 1e5) return countWords(v);
  const r = Math.abs(v) >= 100 ? Math.round(v).toLocaleString("en-US")
    : Math.abs(v) >= 10 ? String(Math.round(v * 10) / 10)
      : String(Number(v.toPrecision(3)));
  return f.unit ? `${r} ${f.unit}` : r;
}

/** "1st", "2nd", "3rd", "4th" */
export function ordinal(n) {
  const v = Math.abs(n) % 100, s = { 1: "st", 2: "nd", 3: "rd" }[v % 10];
  return `${n}${s && (v < 11 || v > 13) ? s : "th"}`;
}
