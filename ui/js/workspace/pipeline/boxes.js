// Responsibility: Place a build's record on the pipeline's boxes: each step (with its time or "Reused"), each setting
//                 Opus used, each check and each output lands in exactly one box, in the order a mesh is made.
// Boundaries: pure. The table below only says WHERE a fact is drawn; it decides nothing about the mesh. A step or a
//             setting the table does not know still lands somewhere: an unknown step gets a box of its own, an unknown
//             setting goes to the box of the engine that used it (Volume & layers). The six house boxes are always
//             there, in order; getting a machine ready is part of bringing the CAD in, not a box of its own. A CAD repair
//             the user chose is a box of its own between the part and its mesh; with none, no such box is there.

export const BOXES = [
  { id: "cad", name: "CAD in" },
  { id: "clean", name: "Check & clean" },
  { id: "surface", name: "Surface mesh" },
  { id: "volume", name: "Volume & layers" },
  { id: "quality", name: "Quality" },
  { id: "export", name: "Export" },
];

/** The study's worker step k (1-based, of the five "Creating the mesh" steps) is done once the worker is past it. */
export const BOX_WORKER_STEP = { cad: 1, surface: 2, volume: 4, quality: 5 };

// the step names the run reports (core/run_format.js BUILD_STEPS and the reader's own), to their box; first match wins
const STEP_BOX = [
  [/machine/i, "cad"],
  [/improv|quality|running the checks|smooth|optimi/i, "quality"],
  [/check|clean|repair|heal|defeature/i, "clean"],
  [/\bcad\b|reading|read the|upload|import/i, "cad"],
  [/surface/i, "surface"],
  [/volume|layer|fill|prism|inflat/i, "volume"],
  [/export|writ|sav|convert/i, "export"],
];

// the settings, by their key, to their box; anything else is the engine's (Volume & layers)
const SETTING_BOX = [
  [/^(unit|cad_|file)/, "cad"],
  [/(clean|repair|heal|gap_close|leak|defeature|sliver)/, "clean"],
  [/(layer|growth|y_plus|prism|inflation)/, "volume"],
  [/(size|curv|refine|feature|proximity|span|cells_across|angle)/, "surface"],
  [/(export|format|solver)/, "export"],
];

export function stepBox(name) {
  const t = String(name || "");
  const hit = STEP_BOX.find(([re]) => re.test(t));
  return hit ? hit[1] : null;
}

export function settingBox(key) {
  const k = String(key || "").toLowerCase();
  const hit = SETTING_BOX.find(([re]) => re.test(k));
  return hit ? hit[1] : "volume";
}

/** The fields that are settings: those the part's fields call "setting"; with no field list, none is guessed. */
function settingKeys(build, fields) {
  const facts = (build && build.facts) || {};
  const set = (fields || []).filter((f) => f && f.kind === "setting").map((f) => f.key);
  return set.filter((k) => Object.prototype.hasOwnProperty.call(facts, k));
}

/** The boxes for one build: [{id, name, steps:[{name, seconds, reused}], settings:[{key, value}], checks:[Check],
 *  outputs:[Output], seconds, reused, engine}] in pipeline order: the six house boxes, and a box for each step the
 *  table does not know. A build with nothing recorded has no boxes. */
export function placeBuild(build, { fields = [], outputs = [], repair = null } = {}) {
  const byId = new Map(BOXES.map((b, i) => [b.id, { ...b, at: i, steps: [], settings: [], checks: [], outputs: [] }]));
  const extra = [];
  let lastAt = -1;
  for (const s of (build && Array.isArray(build.steps) ? build.steps : [])) {
    if (!s || !s.name) continue;
    const id = stepBox(s.name);
    if (repair && /repair|heal/i.test(s.name)) continue;      // the repair's own box says it, from its own record
    if (id) {
      byId.get(id).steps.push(s);
      lastAt = Math.max(lastAt, byId.get(id).at);
    } else {
      // a step the table does not know: its own box, just after the last placed step
      const box = { id: `step:${s.name}`, name: s.name, at: lastAt + 0.5 + extra.length * 0.01,
                    steps: [s], settings: [], checks: [], outputs: [] };
      extra.push(box);
    }
  }
  const facts = (build && build.facts) || {};
  for (const key of settingKeys(build, fields)) byId.get(settingBox(key)).settings.push({ key, value: facts[key] });
  for (const c of (build && Array.isArray(build.checks) ? build.checks : [])) if (c) byId.get("quality").checks.push(c);
  for (const o of outputs || []) if (o) byId.get("export").outputs.push(o);
  if (build && build.engine) byId.get("volume").engine = build.engine;

  const all = [...byId.values(), ...extra].sort((a, b) => a.at - b.at);
  const has = (b) => b.steps.length || b.settings.length || b.checks.length || b.outputs.length;
  if (!all.some(has) && !repair) return [];
  const placed = !repair ? all : all.flatMap((b) => {
    // the repair is this build's check and clean-up of the CAD: the empty house box does not stand beside it, and a
    // build that only repaired the CAD has no mesh boxes at all
    if (b.id === "cad") return [b, { steps: [], settings: [], checks: [], outputs: [], ...repair }];
    return has(b) || (!repair.only && b.id !== "clean") ? [b] : [];
  });
  return placed.map((b) => {
    if (b.id === "repair") return b;
    const secs = b.steps.reduce((t, s) => t + (Number(s.seconds) || 0), 0);
    const reused = b.steps.length > 0 && b.steps.every((s) => s.reused);
    return { ...b, seconds: secs, reused };
  });
}

/** Study progress per box: {done, of} counts over the study's workers, and the checks' pass count over those done.
 *  A worker is past a box once it is done, or its step is beyond the box's last step. */
export function studyCounts(study) {
  const workers = (study && Array.isArray(study.rounds) ? study.rounds : []).flatMap((r) => (r && r.workers) || []);
  const of = workers.length;
  const done = workers.filter((w) => w && w.state === "done").length;
  const failed = workers.filter((w) => w && w.state === "failed").length;
  const perBox = {};
  for (const [id, k] of Object.entries(BOX_WORKER_STEP)) {
    perBox[id] = workers.filter((w) => w && (w.state === "done" || (w.state === "working" && Number(w.step) > k))).length;
  }
  perBox.export = done;
  const limits = (study && Array.isArray(study.limits) ? study.limits : []).filter((l) => l && l.field);
  let judged = 0, pass = 0;
  for (const w of workers) {
    if (!w || w.state !== "done") continue;
    const nums = w.numbers || {};
    const known = limits.filter((l) => typeof nums[l.field] === "number");
    if (!known.length) continue;
    judged += 1;
    if (known.every((l) => meets(nums[l.field], l.op, l.value))) pass += 1;
  }
  return { of, done, failed, perBox, judged, pass };
}

export function meets(v, op, limit) {
  switch (op) {
    case "<=": return v <= limit;
    case "<": return v < limit;
    case ">=": return v >= limit;
    case ">": return v > limit;
    case "==": return v === limit;
    default: return true;
  }
}

/** The boxes of a run as it happens: the uploaded part, the repair when there is one, then the run box's own steps, in
 *  its order, with its words and its times (live_run.js). `repair` is the repair's box (repair_box.js) or null. */
export function liveBoxes(run, { repair = null, file = "" } = {}) {
  const blank = { steps: [], settings: [], checks: [], outputs: [], live: true, kv: [], problems: [] };
  // with no repair in this run, the time its part is made ready is the part's own
  const prep = !repair && run.repair && run.repair.state !== "todo" ? run.repair : null;
  const cad = { ...blank, id: "cad", name: "CAD in", file, state: prep && prep.state === "active" ? "active" : "done",
                time: prep ? prep.time : "", doing: prep ? prep.doing : "", moving: !!(prep && prep.moving),
                note: "Your uploaded part." };
  return [cad, ...(repair ? [{ ...blank, ...repair }] : []),
    ...run.steps.map((s) => ({ ...blank, id: `run:${s.key}`, name: s.title, state: s.state, time: s.time, doing: s.doing,
                               moving: s.moving, pct: s.pct, facts: s.facts, sub: s.steps }))];
}
