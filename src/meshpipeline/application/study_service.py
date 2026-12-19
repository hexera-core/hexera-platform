# Responsibility: THE STUDY ENGINE (workspace package 04, spec 6.2-6.5 and F10): a study's record from its card to its
#   end, its rounds of worker Opus engineers, the shared pool they build in, the build budget and cell ceiling they are
#   held to, the estimate given as facts before Proceed, the `study` and `worker` pushes, and the two hooks the lead
#   is woken by (study_round_done, study_ended).
# Owns: the names packages 05 and 06 code against (create_study, estimate, start_round, get_study, list_studies,
#   end_study, stop_study, round_results - the brief's 5.3, exactly), the fair share of the pool between studies
#   (round-robin by study, in order of study start), and each worker's state as the contract's Worker.
# Boundaries: code carries out and caps; it decides nothing. What to build, what to vary, when to stop and which build is
#   best are the lead Opus's (package 05): this file starts what it is handed, never more builds than the approved
#   budget, never past settings/policy.CELL_BUILD_WITHOUT_ASKING unless the user typed a count, and one failed worker
#   never ends a round. No word is read for meaning. A number not in the record is never written.
# Collaborates with: application/study_store.py (rows), application/study_workers.py (one worker's turn),
#   application/build_ledger.py (build numbers and records), engineer/ws_registry.py (hooks), contracts/chat_push.py
#   (pushes), adapters/pipeline_execution/celery.py (installs the starter: the study_worker_turn task),
#   settings/study.py.
from __future__ import annotations

import logging
import math
import statistics
import uuid
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from meshpipeline.application.study_store import MemoryStudyStore, StudyStore, now_iso
from meshpipeline.settings import study as cfg

logger = logging.getLogger(__name__)

RULE = "WS-04"


class StudyError(Exception):
    """A request the study cannot carry out, said in a plain sentence the lead or the user can act on."""


class StudyNotFound(StudyError):
    pass


# ================================================================================================== ports
class _Ports:
    """What the engine talks to. Production defaults are found on first use; tests set fakes with configure()."""

    def __init__(self) -> None:
        self.store: StudyStore | None = None
        self.ledger: Any = None
        self.starter: Callable[..., Any] | None = None
        self.pusher: Callable[[str, str, dict[str, Any]], Any] | None = None
        self.hooks: Callable[..., list] | None = None
        self.owner: Callable[[str], tuple[str, str | None]] | None = None
        self.history: Callable[[str, str], dict | None] | None = None
        self.pool: int | None = None
        self.clock: Callable[[], datetime] = lambda: datetime.now(UTC)


_ports = _Ports()


def configure(**kw: Any) -> None:
    """Set the engine's ports (store, ledger, starter, pusher, hooks, owner, history, pool, clock). None = default."""
    for k, v in kw.items():
        if not hasattr(_ports, k):
            raise TypeError(f"no such port: {k}")
        setattr(_ports, k, v)


def reset() -> None:
    """Back to the production defaults (tests)."""
    global _ports
    _ports = _Ports()


def _store() -> StudyStore:
    if _ports.store is None:
        from meshpipeline.application.study_store import SqlStudyStore
        _ports.store = SqlStudyStore()
    return _ports.store


def _ledger() -> Any:
    if _ports.ledger is None:
        from meshpipeline.application import build_ledger
        _ports.ledger = build_ledger
    return _ports.ledger


def _pool() -> int:
    return int(_ports.pool or cfg.STUDY_POOL)


def _now() -> str:
    return _ports.clock().strftime("%Y-%m-%dT%H:%M:%SZ")


def _start_worker(study_id: str, build: int) -> None:
    """Put one worker on the study queue through the starter the queue's adapter installed (adapters/pipeline_execution/
    celery.py installs it when it loads; tests install their own). With none, the worker is not started and pump
    records why."""
    if _ports.starter is None:
        raise StudyError("No study queue is connected in this process, so the worker could not start.")
    _ports.starter(study_id=study_id, build=build)


def _push(session_id: str, status: str, body: dict[str, Any]) -> None:
    """A `study` or `worker` push (contract 8.7), in the order the changes happen. Never raises."""
    try:
        if _ports.pusher is not None:
            _ports.pusher(str(session_id), status, body)
            return
        from meshpipeline.contracts import chat_push
        send = getattr(chat_push, "publish_event", None)
        if send is not None:
            send(str(session_id), status, body)
        else:
            chat_push.publish_workspace(str(session_id), status, body)
    except Exception:  # noqa: BLE001 - the page reads the same from GET /studies/{id}
        logger.info("study: a %s push was not sent - session=%s", status, session_id, exc_info=True)


def _run_hook(name: str, *args: Any) -> None:
    """Run hook `name`; one that raises is logged and skipped (it never ends a round)."""
    try:
        if _ports.hooks is not None:
            _ports.hooks(name, *args)
            return
        from meshpipeline.engineer import ws_registry
        ws_registry.load_all()          # (a Celery worker has not loaded the packages' hooks yet; it loads once)
        ws_registry.run_hooks(name, *args)
    except Exception:  # noqa: BLE001 - one bad hook never ends a run
        logger.warning("study: hook %s failed - args=%s", name, args, exc_info=True)


def _owner_of(session_id: str) -> tuple[str, str | None]:
    """The part's owner and organisation, from its chat session row."""
    if _ports.owner is not None:
        return _ports.owner(session_id)
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    async def read() -> tuple[str, str | None]:
        from meshpipeline.application.engineer_followup import _own_db
        from meshpipeline.persistence.repositories.session_repository import SessionRepository
        async with _own_db() as db:
            row = await SessionRepository().get_internal(db, uuid.UUID(str(session_id)))
            if row is None:
                raise StudyNotFound("That part was not found.")
            org = getattr(row, "organization_id", None)
            return str(row.owner_id), (str(org) if org else None)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(read())).result(timeout=30)


# ================================================================================================== shapes
def _model(name: str) -> Any:
    from meshpipeline.contracts import workspace
    return getattr(workspace, name)


def public_worker(w: Mapping[str, Any]) -> dict[str, Any]:
    """The contract's Worker (8.4) from the round's row: no brief, no internal marks."""
    out: dict[str, Any] = {"build": w.get("build"), "state": w.get("state") or "waiting", "doing": w.get("doing") or "",
                           "step": w.get("step"), "of": w.get("of"), "status": w.get("status"),
                           "numbers": dict(w.get("numbers") or {}), "since": w.get("since")}
    return out


def _study_dict(st: Mapping[str, Any], rounds: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    est = st.get("estimate")
    out = {"id": st["id"], "kind": st["kind"], "name": st.get("name") or "", "status": st["status"],
           "aim": st.get("aim"), "limits": list(st.get("limits") or []), "vary": list(st.get("vary") or []),
           "worker_mode": st["worker_mode"], "plan": st.get("plan") or "",
           "budget": {"builds": int(st["budget_builds"]), "used": int(st.get("used_builds") or 0)},
           "estimate": ({"seconds": est["seconds"], "at_once": est["at_once"]}
                        if isinstance(est, Mapping) and est.get("seconds") is not None else None),
           "card_numbers": list(st.get("card_numbers") or []), "best": st.get("best"),
           "rounds": [{"n": r["n"], "why": r.get("why") or "", "workers": [public_worker(w) for w in r["workers"]]}
                      for r in rounds],
           "started_at": st.get("started_at"), "ended_at": st.get("ended_at")}
    return out


def _as_study(st: Mapping[str, Any], rounds: Iterable[Mapping[str, Any]]) -> Any:
    return _model("Study").model_validate(_study_dict(st, rounds))


def dump(model: Any) -> dict[str, Any]:
    """A contract model as the API and the pushes send it (aliases: `from`)."""
    return model.model_dump(by_alias=True, mode="json")


def _push_study(st: Mapping[str, Any], rounds: list[dict[str, Any]] | None = None) -> None:
    rounds = rounds if rounds is not None else _store().rounds(st["id"])
    try:
        _push(st["session_id"], "study", {"study": dump(_as_study(st, rounds))})
    except Exception:  # noqa: BLE001 - a shape problem is logged; the record stands
        logger.warning("study: the study push was not made - study=%s", st.get("id"), exc_info=True)


def _push_worker(st: Mapping[str, Any], w: Mapping[str, Any]) -> None:
    _push(st["session_id"], "worker", {"study_id": st["id"], "worker": public_worker(w)})


# ================================================================================================== the estimate
#: which kind of job an engine's history is kept under (engines/mesh_history keys by engine and purpose)
_PURPOSE = {"gmsh": "fea", "tetwild": "fea", "netgen": "fea", "hexcore": "cfd", "bodyfit": "cfd", "snappy": "cfd",
            "cfmesh": "cfd", "shell": "fea"}


def _history(engine: str, purpose: str) -> dict | None:
    if _ports.history is not None:
        return _ports.history(engine, purpose)
    from meshpipeline.engines import mesh_history
    return mesh_history.estimate(engine, purpose)


def _past_builds(session_id: str) -> list[Any]:
    try:
        return list(_ledger().list_builds(str(session_id)) or [])
    except Exception:  # noqa: BLE001 - no past builds: the estimate says it has none
        logger.info("study: the part's builds were not read for the estimate - session=%s", session_id, exc_info=True)
        return []


def _get(b: Any, key: str) -> Any:
    return b.get(key) if isinstance(b, Mapping) else getattr(b, key, None)


def estimate(session_id: str, *, builds: int, engine: str | None) -> dict:
    """How long `builds` builds take in the pool, as facts: {"seconds", "at_once"} plus how it was worked out. A study
    takes about (rounds) x (the slowest build of a round, the engine's 90th percentile, plus the worker's own Opus
    turns) + one lead turn between rounds. With no timing for the engine anywhere, "seconds" is left out (never made
    up) and "basis" says so."""
    n = max(0, int(builds))
    at_once = max(1, min(n, _pool())) if n else 0
    out: dict[str, Any] = {"at_once": at_once, "builds": n, "pool": _pool()}
    past = [b for b in _past_builds(session_id) if _get(b, "seconds")]
    eng = engine or (str(_get(past[-1], "engine") or "") if past else "")
    per: float | None = None
    basis = ""
    if eng:
        hist = _history(eng, _PURPOSE.get(eng, "fea"))
        if hist and hist.get("p90_s"):
            per = float(hist["p90_s"])
            basis = f"{eng}: the slowest tenth of {int(hist.get('n') or 0)} past builds took {int(per)} s or more"
    if per is None:
        mine = [float(_get(b, "seconds")) for b in past if not eng or _get(b, "engine") == eng]
        if mine:
            per = float(max(mine)) if len(mine) < 3 else float(statistics.quantiles(mine, n=10)[-1])
            basis = f"this part's {len(mine)} past build{'s' if len(mine) != 1 else ''}, the slowest about {int(per)} s"
    if not n:
        out["seconds"] = 0
        out["basis"] = "no builds"
        return out
    rounds = math.ceil(n / at_once)
    out["rounds"] = rounds
    if per is None:
        out["basis"] = "no build of this engine has been timed yet, so no time can be given"
        return out
    out["seconds"] = int(round(rounds * (per + cfg.WORKER_TALK_S) + rounds * cfg.LEAD_TURN_S))
    out["per_build_s"] = int(per)
    out["basis"] = basis + (f"; {rounds} round{'s' if rounds != 1 else ''} of up to {at_once} at once, plus a lead "
                            f"turn of about {cfg.LEAD_TURN_S:g} s after each")
    return out


# ================================================================================================== the study
def _new_id() -> str:
    return "st_" + uuid.uuid4().hex[:24]


def create_study(session_id: str, *, kind: str, name: str, aim: dict | None, limits: list[dict], vary: list[dict],
                 worker_mode: str, plan: str, budget_builds: int, card_numbers: list[str],
                 user_cells: int | None = None, engine: str | None = None) -> Any:
    """The study the card shows, waiting for the user's Proceed (status waiting_proceed); nothing runs before it.
    `user_cells`: the cell count the user typed, when they did - the only way builds go past CELL_BUILD_WITHOUT_ASKING.
    `engine`: the engine the estimate is for (None: the part's last build's)."""
    if kind not in cfg.STUDY_KINDS:
        raise StudyError(f"A study is one of {', '.join(cfg.STUDY_KINDS)}, not {kind!r}.")
    if worker_mode not in cfg.WORKER_MODES:
        raise StudyError(f"Workers build as_set, fix or free, not {worker_mode!r}.")
    if int(budget_builds) < 1:
        raise StudyError("A study needs a budget of at least one build.")
    owner, org = _owner_of(str(session_id))
    est = estimate(str(session_id), builds=int(budget_builds), engine=engine)
    row = {"id": _new_id(), "session_id": str(session_id), "owner_id": owner, "organization_id": org, "kind": kind,
           "name": str(name or "").strip(), "status": "waiting_proceed", "aim": aim, "limits": list(limits or []),
           "vary": list(vary or []), "worker_mode": worker_mode, "plan": str(plan or ""),
           "budget_builds": int(budget_builds), "used_builds": 0,
           "estimate": {"seconds": est["seconds"], "at_once": est["at_once"]} if "seconds" in est else None,
           "card_numbers": [str(k) for k in card_numbers or []], "best": None,
           "user_cells": int(user_cells) if user_cells else None, "ended_hook": False,
           "started_at": None, "ended_at": None, "created_at": _now()}
    study = _as_study(row, [])          # the contract checks the shape before anything is kept
    st = _store().create(row)
    _push_study(st, [])
    return study


def _require(study_id: str) -> dict[str, Any]:
    st = _store().get(str(study_id))
    if st is None:
        raise StudyNotFound("That study was not found.")
    return st


def get_study(study_id: str) -> Any:
    st = _require(study_id)
    rounds = _store().rounds(st["id"])
    if st["status"] == "running" or any(w.get("state") == "working" for r in rounds for w in r["workers"]):
        if reap(st, rounds):
            st, rounds = _require(study_id), _store().rounds(st["id"])
    return _as_study(st, rounds)


def list_studies(session_id: str) -> list[Any]:
    store = _store()
    return [_as_study(st, store.rounds(st["id"])) for st in store.for_session(str(session_id))]


def study_record(study_id: str) -> dict[str, Any] | None:
    """The study's row as kept (owner and part included): the API's tenant check and the workers read it."""
    return _store().get(str(study_id))


# ================================================================================================== rounds
def cell_ceiling(st: Mapping[str, Any]) -> int:
    """The most cells a build of this study may have: the count the user typed, else CELL_BUILD_WITHOUT_ASKING."""
    if st.get("user_cells"):
        return int(st["user_cells"])
    import meshpipeline.settings.policy as polcfg
    return int(polcfg.CELL_BUILD_WITHOUT_ASKING)


def raise_cell_ceiling(study_id: str, cells: int) -> dict[str, Any] | None:
    """Lift a study's ceiling to `cells` when it holds builds to a count of its own that is lower (a mesh family's card
    count, when the family resizes a level from real counts to keep its approved ratio). A study with no count of its
    own already has the policy's ceiling, and a ceiling is never lowered here."""
    def edit(row: dict[str, Any]) -> None:
        if row.get("user_cells") and int(cells) > int(row["user_cells"]):
            row["user_cells"] = int(cells)
    return _store().update(str(study_id), edit)


def _held(commands: list[Any], ceiling: int) -> tuple[list[dict[str, Any]], list[str]]:
    """The brief's commands with every element count held to the ceiling, and a line for each one held."""
    out, said = [], []
    for c in commands or []:
        if not isinstance(c, Mapping):
            continue
        c = dict(c)
        if c.get("op") == "count_target" and isinstance(c.get("elements"), int | float) and c["elements"] > ceiling:
            said.append(f"count target {int(c['elements']):,} held to {ceiling:,} cells (no count was typed past it)")
            c["elements"] = int(ceiling)
        out.append(c)
    return out, said


def _engine_of(commands: list[dict[str, Any]]) -> str | None:
    for c in commands:
        if c.get("op") == "engine" and c.get("engine"):
            return str(c["engine"])
    return None


def start_round(study_id: str, *, why: str, briefs: list[dict]) -> Any:
    """Reserve one build number per brief and start one worker Opus per brief on queue study_workers, as places in the
    pool free up - never past the study's budget: briefs past it are not started (the round's workers say how many
    were). A study waiting for Proceed starts running with its first round."""
    st = _require(study_id)
    if st["status"] in ("ended", "stopped"):
        raise StudyError("This study has ended, so no more builds start in it.")
    room = int(st["budget_builds"]) - int(st.get("used_builds") or 0)
    if room <= 0:
        raise StudyError(f"The budget of {st['budget_builds']} builds is used, so no more builds start.")
    if not briefs:
        raise StudyError("A round needs at least one brief.")
    if st["status"] == "waiting_proceed":
        # THE FIRST ROUND IS THE CARD'S PROCEED; the later ones are inside the budget it approved (Areen, 18 Dec)
        from meshpipeline.contracts import start_gate
        start_gate.require_study(str(st["session_id"]), str(st["id"]))
    take = list(briefs)[:room]
    if len(take) < len(briefs):
        logger.info("study %s: %d of %d briefs started - the budget has %d left", study_id, len(take), len(briefs), room)
    n = len(_store().rounds(st["id"])) + 1
    ceiling = cell_ceiling(st)
    workers: list[dict[str, Any]] = []
    for b in take:
        b = dict(b or {})
        mode = b.get("mode") if b.get("mode") in cfg.WORKER_MODES else st["worker_mode"]
        commands, held = _held(list(b.get("commands") or []), ceiling)
        engine = _engine_of(commands)
        try:
            number = int(_ledger().reserve_build(
                st["session_id"], parent=b.get("parent"), study_id=st["id"], round=n, started_by="opus",
                worker_mode=mode, engine=engine))
        except Exception:  # noqa: BLE001 - LOCAL FIX, NEVER FATAL: this brief is not started; the round goes on
            logger.warning("study %s: a build number was not reserved - this brief is skipped", study_id,
                           exc_info=True)
            continue
        brief = {"commands": commands, "mode": mode, "report": [str(k) for k in b.get("report") or []],
                 "parent": b.get("parent"), "rework_of": b.get("rework_of"), "note": str(b.get("note") or ""),
                 "held": held, "cell_ceiling": ceiling}
        if b.get("family_cells"):
            # (a mesh family's level: its planned count, the band its worker keeps to - engineer/session)
            brief["family_cells"] = int(b["family_cells"])
            if b.get("family_band"):
                brief["family_band"] = float(b["family_band"])
        if engine:
            brief["engine"] = engine
        workers.append({"build": number, "state": "waiting", "doing": "Waiting for a place", "step": None, "of": None,
                        "status": None, "numbers": {}, "since": _now(), "brief": brief, "dispatched": False})
    if not workers:
        raise StudyError("No build of this round could be started, so nothing is building. Try the round again.")

    def take_budget(row: dict[str, Any]) -> None:
        used = int(row.get("used_builds") or 0) + len(workers)
        if used > int(row["budget_builds"]):
            raise StudyError(f"The budget of {row['budget_builds']} builds is used, so no more builds start.")
        row["used_builds"] = used
        if row["status"] == "waiting_proceed":
            row["status"] = "running"
        row["started_at"] = row.get("started_at") or _now()
    rnd = {"n": n, "why": str(why or ""), "workers": workers, "done_hook": False}
    try:
        _store().add_round(st["id"], rnd, take_budget)
    except Exception:
        for w in workers:
            _finish_ledger(st, int(w["build"]), status="not_delivered",
                           summary="Not started: the study could not take this build into its budget.")
        raise
    st = _require(st["id"])
    rounds = _store().rounds(st["id"])
    _push_study(st, rounds)
    for w in workers:
        _push_worker(st, w)
    pump()
    return _model("Round").model_validate({"n": n, "why": rnd["why"], "workers": [public_worker(w) for w in workers]})


def round_results(study_id: str, round_n: int) -> list[Any]:
    """Every build of one round, as the ledger keeps it (contract Build), in build order. A build the ledger cannot
    give is left out (logged)."""
    _require(study_id)
    rnd = next((r for r in _store().rounds(str(study_id)) if r["n"] == int(round_n)), None)
    if rnd is None:
        raise StudyNotFound(f"This study has no round {int(round_n)}.")
    st = _require(study_id)
    out = []
    for w in sorted(rnd["workers"], key=lambda w: int(w["build"])):
        try:
            b = _ledger().get_build(st["session_id"], int(w["build"]))
        except Exception:  # noqa: BLE001
            logger.warning("study %s: build #%s was not read", study_id, w.get("build"), exc_info=True)
            b = None
        if b is not None:
            out.append(b)
    return out


# ================================================================================================== the pool
def pick(active: list[dict[str, Any]], rounds: list[dict[str, Any]], pool: int) -> list[tuple[str, int, int]]:
    """THE FAIR SHARE (spec 6.5): each free place in the pool goes to the running study with the fewest workers out
    (ties: the study started first), so several studies share the pool evenly and no study waits behind another for
    ever. Workers already out (sent, waiting on a Celery slot, or working) hold their places whatever their study's
    status now. Pure."""
    def out(w: Mapping[str, Any]) -> bool:
        return bool(w.get("dispatched")) and w.get("state") in ("waiting", "working")
    busy = sum(1 for r in rounds for w in r["workers"] if out(w))
    free = max(0, int(pool) - busy)
    order = sorted((s for s in active if s.get("status") == "running"),
                   key=lambda s: (s.get("started_at") or "", s.get("created_at") or "", s["id"]))
    queues: dict[str, list[tuple[str, int, int]]] = {}
    held: dict[str, int] = {}
    for s in order:
        mine = sorted((r for r in rounds if r["study_id"] == s["id"]), key=lambda r: r["n"])
        held[s["id"]] = sum(1 for r in mine for w in r["workers"] if out(w))
        queues[s["id"]] = [(s["id"], r["n"], int(w["build"])) for r in mine
                           for w in sorted(r["workers"], key=lambda w: int(w["build"]))
                           if w.get("state") == "waiting" and not w.get("dispatched")]
    rank = {s["id"]: i for i, s in enumerate(order)}
    chosen: list[tuple[str, int, int]] = []
    while free > 0:
        waiting = [sid for sid, q in queues.items() if q]
        if not waiting:
            break
        sid = min(waiting, key=lambda x: (held[x], rank[x]))
        chosen.append(queues[sid].pop(0))
        held[sid] += 1
        free -= 1
    return chosen


def pump() -> list[tuple[str, int, int]]:
    """Give the free places to waiting workers and start them. Called whenever a round starts, a worker ends or a
    study stops. A worker that cannot be started is recorded as Not delivered with the reason; the round goes on."""
    stamp = _now()

    def mark(w: dict[str, Any]) -> None:
        w["dispatched"] = True
        w["dispatched_at"] = stamp
        w["doing"] = "Starting"
    chosen = _store().claim(lambda a, r: pick(a, r, _pool()), mark)
    for sid, n, build in chosen:
        st = _store().get(sid)
        rnd = next((r for r in _store().rounds(sid) if r["n"] == n), None) if st else None
        w = _find(rnd, build) if rnd else None
        if st is not None and w is not None:
            _push_worker(st, w)
        try:
            _start_worker(sid, build)
        except Exception:  # noqa: BLE001 - LOCAL FIX, NEVER FATAL
            logger.warning("study %s: worker for build #%s was not started", sid, build, exc_info=True)
            words = "Its worker could not be started on the study queue."
            if st is not None:
                _finish_ledger(st, build, status="not_delivered", summary=f"Not delivered: {words}")
            worker_finished(sid, build, ok=False, status="not_delivered", reason=words)
    return chosen


def reap(st: Mapping[str, Any], rounds: list[dict[str, Any]]) -> bool:
    """A working worker silent for longer than the engineer's own stall rule allows (settings/study.WORKER_SILENT_S) is
    recorded as Not delivered, so its round can end. True when one was."""
    limit = _ports.clock().timestamp() - cfg.WORKER_SILENT_S
    stale = []
    for r in rounds:
        for w in r["workers"]:
            beat = w.get("beat") or w.get("since")
            if w.get("state") == "working" and beat:
                t = datetime.strptime(beat, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp()
                if t < limit:
                    stale.append(int(w["build"]))
    for b in stale:
        minutes = int(cfg.WORKER_SILENT_S // 60)
        worker_finished(st["id"], b, ok=False, status="not_delivered",
                        reason=f"Its worker said nothing for over {minutes} minutes, so it was taken as stalled.")
        _finish_ledger(st, b, status="not_delivered",
                       summary=f"Not delivered: its worker stalled (nothing for over {minutes} minutes).")
    return bool(stale)


# ================================================================================================== one worker
def _find(rnd: Mapping[str, Any], build: int) -> dict[str, Any] | None:
    return next((w for w in rnd["workers"] if int(w.get("build") or 0) == int(build)), None)


def _round_of(study_id: str, build: int) -> dict[str, Any] | None:
    return next((r for r in _store().rounds(str(study_id)) if _find(r, build) is not None), None)


def worker_brief(study_id: str, build: int) -> dict[str, Any] | None:
    """What a worker starts from: the study (its aim, limits, card numbers, ceiling) and its own brief and round. None
    when the study or the build is not there."""
    st = _store().get(str(study_id))
    rnd = _round_of(str(study_id), int(build)) if st else None
    if st is None or rnd is None:
        return None
    w = _find(rnd, int(build)) or {}
    return {"study": st, "round": rnd["n"], "why": rnd.get("why") or "", "build": int(build),
            "brief": dict(w.get("brief") or {}), "state": w.get("state")}


def _update_worker(study_id: str, build: int, change: Callable[[dict[str, Any]], None]) -> dict[str, Any] | None:
    rnd = _round_of(study_id, build)
    if rnd is None:
        return None
    got: dict[str, Any] = {}

    def edit(r: dict[str, Any]) -> None:
        w = _find(r, build)
        if w is not None:
            change(w)
            got.update(w)
    _store().update_round(str(study_id), rnd["n"], edit)
    if not got:
        return None
    st = _store().get(str(study_id))
    if st is not None:
        _push_worker(st, got)
    return got


def worker_started(study_id: str, build: int) -> bool:
    """The worker's task has begun: it is working. False when its study stopped or ended before it began (it then
    builds nothing, and is recorded as stopped)."""
    st = _require(study_id)
    if st["status"] in ("stopped", "ended"):
        worker_finished(study_id, build, ok=True, status="stopped", reason="Stopped before it started.")
        _finish_ledger(st, build, status="stopped", summary="Stopped before it started.")
        return False
    stamp = _now()
    _update_worker(study_id, build, lambda w: w.update(state="working", doing="Reading the brief", since=stamp,
                                                         beat=stamp))
    return True


def worker_doing(study_id: str, build: int, doing: str, *, step: int | None = None, of: int | None = None) -> None:
    """What the worker is doing now, in the engineer's own status words, with the step it is on when known."""
    stamp = _now()

    def edit(w: dict[str, Any]) -> None:
        if w.get("state") != "working":
            return
        w.update(doing=str(doing or "")[:160], beat=stamp)
        if step is not None:
            w["step"] = int(step)
        if of is not None:
            w["of"] = int(of)
    _update_worker(study_id, build, edit)


def worker_report(study_id: str, build: int, summary: str, pictures: list[Any], *,
                  found: list[str] | None = None, fixed: list[str] | None = None,
                  left: list[str] | None = None) -> None:
    """The worker's report_to_lead - its summary, every bad spot it found, what it fixed, what it left, the pictures
    of them - kept with its place in the round until its build is recorded."""
    report: dict[str, Any] = {"summary": str(summary or ""), "pictures": list(pictures or [])}
    for k, v in (("found", found), ("fixed", fixed), ("left", left)):
        if v:
            report[k] = [str(x) for x in v]
    _update_worker(study_id, build, lambda w: w.update(report=report, doing="Reporting", beat=_now()))


def worker_report_of(study_id: str, build: int) -> dict[str, Any]:
    rnd = _round_of(str(study_id), int(build))
    w = _find(rnd, int(build)) if rnd else None
    return dict((w or {}).get("report") or {})


def worker_finished(study_id: str, build: int, *, ok: bool, status: str, numbers: Mapping[str, Any] | None = None,
                    reason: str = "") -> None:
    """The worker is done (`ok`: it delivered or was stopped) or failed (Not delivered, with `reason`). Its numbers
    are the study's card numbers it measured. Then: the round's hook once every worker of it is settled, the study's
    end hook once a stopped or ended study has none left out, and the pool given out again."""
    st = _store().get(str(study_id))
    if st is None:
        return
    keep = set(st.get("card_numbers") or [])
    stamp = _now()

    def edit(w: dict[str, Any]) -> None:
        if w.get("state") in ("done", "failed"):
            return
        w.update(state="done" if ok else "failed", status=status, since=stamp, step=w.get("of") or w.get("step"),
                 numbers={k: v for k, v in (numbers or {}).items() if k in keep and v is not None},
                 doing="" if ok else str(reason or "Not delivered")[:240])
        if reason:
            w["reason"] = str(reason)
    _update_worker(study_id, build, edit)
    rnd = _round_of(str(study_id), int(build))
    if rnd is not None:
        _settle_round(st["id"], rnd["n"])
    _settle_study(st["id"])
    pump()


def _settled(rnd: Mapping[str, Any]) -> bool:
    return all(w.get("state") in ("done", "failed") for w in rnd["workers"])


def _settle_round(study_id: str, n: int) -> None:
    """Hook study_round_done, exactly once, when every worker of round n is done or failed."""
    fire = {"now": False}

    def edit(r: dict[str, Any]) -> None:
        if _settled(r) and not r.get("done_hook"):
            r["done_hook"] = True
            fire["now"] = True
    _store().update_round(study_id, n, edit)
    if fire["now"]:
        st = _store().get(study_id)
        if st is not None:
            _push_study(st)
        _run_hook("study_round_done", study_id, n)


def _settle_study(study_id: str) -> None:
    """Hook study_ended, exactly once, when the study is stopped or ended and no worker of it is still out."""
    rounds = _store().rounds(study_id)
    if any(w.get("state") == "working" or (w.get("state") == "waiting" and w.get("dispatched"))
           for r in rounds for w in r["workers"]):
        return
    fire = {"now": False}

    def edit(row: dict[str, Any]) -> None:
        if row["status"] in ("ended", "stopped") and not row.get("ended_hook"):
            row["ended_hook"] = True
            fire["now"] = True
    _store().update(study_id, edit)
    if fire["now"]:
        _run_hook("study_ended", study_id)


def _finish_ledger(st: Mapping[str, Any], build: int, **fields: Any) -> None:
    try:
        _ledger().finish_build(st["session_id"], int(build), **fields)
    except Exception:  # noqa: BLE001 - the study's own record still says it
        logger.warning("study %s: build #%s was not finished in the ledger", st.get("id"), build, exc_info=True)


# ================================================================================================== ending
def _cancel_waiting(st: Mapping[str, Any], words: str) -> None:
    """Every worker not yet sent is cancelled (done, stopped); its build is recorded as stopped."""
    cancelled: list[int] = []
    stamp = _now()
    for r in _store().rounds(st["id"]):
        def edit(rr: dict[str, Any]) -> None:
            for w in rr["workers"]:
                if w.get("state") == "waiting" and not w.get("dispatched"):
                    w.update(state="done", status="stopped", doing=words, since=stamp)
                    cancelled.append(int(w["build"]))
        _store().update_round(st["id"], r["n"], edit)
    rounds = _store().rounds(st["id"])
    for r in rounds:
        for w in r["workers"]:
            if int(w["build"]) in cancelled:
                _push_worker(st, w)
                _finish_ledger(st, int(w["build"]), status="stopped", summary=words)
    for r in rounds:
        _settle_round(st["id"], r["n"])


def stop_study(study_id: str) -> None:
    """The user's Stop: no new worker starts; workers already building end at their next Opus call (hook
    between_calls) or finish; status "stopped" at once, hook study_ended once the last of them is done."""
    st = _require(study_id)
    if st["status"] in ("stopped", "ended"):
        return
    stamp = _now()
    st = _store().update(st["id"], lambda row: row.update(status="stopped", ended_at=stamp)) or st
    _cancel_waiting(st, "Stopped before it started.")
    _push_study(_require(study_id))
    _settle_study(st["id"])
    pump()


def end_study(study_id: str, *, best: dict | None, status: str = "ended") -> Any:
    """The lead's end: the best build (its number, value and why, from the record) and the status. Workers not yet
    sent are cancelled; any still building finish and are recorded. Hook study_ended once none is left out."""
    if status not in ("ended", "stopped"):
        raise StudyError("A study ends as ended or stopped.")
    st = _require(study_id)
    if best is not None:
        _model("Best").model_validate(best)
    stamp = _now()

    def edit(row: dict[str, Any]) -> None:
        row["best"] = best if best is not None else row.get("best")
        if row["status"] not in ("ended", "stopped"):
            row["status"] = status
            row["ended_at"] = stamp
    st = _store().update(st["id"], edit) or st
    _cancel_waiting(st, "Not started: the study ended first.")
    st = _require(study_id)
    rounds = _store().rounds(st["id"])
    _push_study(st, rounds)
    _settle_study(st["id"])
    pump()
    return _as_study(_require(study_id), _store().rounds(st["id"]))


def reopen_study(study_id: str, *, more_builds: int, user_cells: int | None = None) -> Any:
    """A FAMILY OR STUDY THAT TAKES MORE BUILDS (the press of a card that adds to it, Areen 19 Dec: "add one more build
    to the family"): an ended or stopped one runs again, so its next round can start; the budget is raised by exactly
    the builds that card said, and the cell ceiling to the count it showed. The study_ended hook fires again at its
    next end. One still waiting for its own first Proceed is not reopened: its own card starts it."""
    if int(more_builds) < 1:
        raise StudyError("More builds means at least one.")
    st = _require(study_id)
    if st["status"] == "waiting_proceed":
        raise StudyError("This study has not started; the card in front starts it.")

    def edit(row: dict[str, Any]) -> None:
        if row["status"] in ("ended", "stopped"):
            row["status"], row["ended_at"], row["ended_hook"] = "running", None, False
        row["budget_builds"] = int(row["budget_builds"]) + int(more_builds)
        if user_cells:
            row["user_cells"] = max(int(row.get("user_cells") or 0), int(user_cells))
    st = _store().update(st["id"], edit) or _require(study_id)
    rounds = _store().rounds(st["id"])
    _push_study(st, rounds)
    return _as_study(st, rounds)


def stopping(study_id: str) -> bool:
    """True when the study is stopped or ended: a working worker ends its turn at its next Opus call."""
    st = _store().get(str(study_id))
    return st is None or st["status"] in ("stopped", "ended")


def use_memory() -> MemoryStudyStore:
    """An in-memory store for this process (tests, and packages 05 and 06's fakes). Returned so a test can look in."""
    store = MemoryStudyStore()
    configure(store=store)
    return store


__all__ = ["StudyError", "StudyNotFound", "cell_ceiling", "configure", "create_study", "dump", "end_study",
           "estimate", "get_study", "list_studies", "now_iso", "pick", "public_worker", "pump", "reap", "reset",
           "round_results", "start_round", "stop_study", "stopping", "study_record", "use_memory", "worker_brief",
           "worker_doing", "worker_finished", "worker_report", "worker_report_of", "worker_started"]
