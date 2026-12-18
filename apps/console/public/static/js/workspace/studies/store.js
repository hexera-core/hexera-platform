// Responsibility: Hold what the page knows of each study, merged from `study` and `worker` pushes and from the record,
//                 and say what changed: a round that began, a worker that moved, a study that ended.
// Boundaries: pure state, no DOM and no network. It never invents a worker, a number or a round: everything in it came
//             from a push or from `GET /studies/{id}`.

const ENDED = new Set(["ended", "stopped"]);

/** A store of studies by id. `apply*` return what changed so the screens redraw only that. */
export function createStudyStore() {
  const studies = new Map();
  const listeners = new Set();

  const emit = (change) => { for (const fn of listeners) { try { fn(change); } catch (e) { console.warn(e); } } };

  /** Merge a whole Study (a `study` push or the record). Workers a later `worker` push moved are kept when the study
   *  carries an older copy of them (a push can arrive before the record catches up). */
  function applyStudy(next) {
    if (!next || !next.id) return null;
    const prev = studies.get(next.id) || null;
    const merged = { ...(prev || {}), ...next };
    const prevRounds = new Map(((prev && prev.rounds) || []).map((r) => [r.n, r]));
    merged.rounds = (Array.isArray(next.rounds) ? next.rounds : (prev && prev.rounds) || []).map((r) => {
      const old = prevRounds.get(r.n);
      const workers = mergeWorkers(old ? old.workers : [], r.workers || []);
      return { ...(old || {}), ...r, workers };
    });
    studies.set(next.id, merged);
    const newRounds = merged.rounds.filter((r) => !prevRounds.has(r.n)).map((r) => r.n);
    const ended = ENDED.has(merged.status) && !(prev && ENDED.has(prev.status));
    const started = merged.status === "running" && !(prev && prev.status === "running");
    const change = { kind: "study", id: next.id, study: merged, newRounds, ended, started, first: !prev };
    emit(change);
    return change;
  }

  /** Merge one Worker into its study's round (the round that lists its build, else the newest round). */
  function applyWorker(studyId, worker) {
    const s = studies.get(studyId);
    if (!s || !worker || worker.build === undefined) return null;
    const rounds = s.rounds || (s.rounds = []);
    let round = rounds.find((r) => (r.workers || []).some((w) => w.build === worker.build));
    if (!round) round = rounds[rounds.length - 1];
    if (!round) return null;
    round.workers = mergeWorkers(round.workers || [], [worker], true);
    const change = { kind: "worker", id: studyId, study: s, round: round.n, build: worker.build };
    emit(change);
    return change;
  }

  return {
    applyStudy,
    applyWorker,
    get: (id) => studies.get(id) || null,
    all: () => [...studies.values()],
    /** The running study of the page, newest first: the one the study panel shows by itself. */
    running: () => [...studies.values()].filter((s) => s.status === "running").pop() || null,
    onChange(fn) { listeners.add(fn); return () => listeners.delete(fn); },
  };
}

/* a worker a push moved forward is not moved back by an older copy: done/failed stay, a later step stays */
const RANK = { waiting: 0, working: 1, done: 2, failed: 2 };
function mergeWorkers(old, incoming, pushWins = false) {
  const out = (old || []).map((w) => ({ ...w }));
  for (const w of incoming || []) {
    const i = out.findIndex((o) => o.build === w.build);
    if (i < 0) { out.push({ ...w }); continue; }
    const o = out[i];
    const newer = pushWins || (RANK[w.state] ?? 0) > (RANK[o.state] ?? 0)
      || ((RANK[w.state] ?? 0) === (RANK[o.state] ?? 0) && (Number(w.step) || 0) >= (Number(o.step) || 0));
    if (newer) out[i] = { ...o, ...w };
  }
  return out;
}

/** The best build's numbers from the workers that built it (for "#14 · 0.23 at 3.4 M"), or null. */
export function bestWorker(study) {
  const b = study && study.best && study.best.build;
  if (b === undefined || b === null) return null;
  for (const r of (study.rounds || [])) for (const w of (r.workers || [])) if (w.build === b) return w;
  return null;
}
