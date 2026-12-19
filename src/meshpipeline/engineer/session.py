# Responsibility: One conversation's engineer and its JOB RECORD: the talk before Proceed, every build turn and every change after it; its tools carried out, the checklist locked before each first build (with the product's quality floor always on it), the best mesh kept, the review pass and the product's final code check run inside the loop before delivery, every number said checked against the record, and the safety caps.
# Owns: session.json - the job record: every message said (both sides), the part's scene, every mesh built with its settings and measured numbers, which mesh was delivered at each turn, the locked checklists, every decision and review verdict.
# Boundaries: the model decides what was meant and what to do; this code measures, carries commands out, refuses only
#             what no mesher can take or what breaks the order (say the plan before building; the checklist is locked;
#             a number said must be in the record), and makes sure the user always gets a mesh. It never reads the
#             user's words for meaning.
# Collaborates with: engineer/tools.py, engineer/controls.py, engineer/acceptance.py, engineer/checker.py, engineer/numbers.py, engineer/routes/*.
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from meshpipeline.contracts.model_inference import ModelRoundResult, assistant_turn, effort_mark, tool_result_turn
from meshpipeline.engineer import acceptance as ACC
from meshpipeline.engineer import cad_gap as GAP
from meshpipeline.engineer import catalog as CAT
from meshpipeline.engineer import checker as CHK
from meshpipeline.engineer import controls as CTL
from meshpipeline.engineer import numbers as NUM
from meshpipeline.engineer import picture_set as PS
from meshpipeline.engineer import pictures as PIC
from meshpipeline.engineer import prompts as PR
from meshpipeline.engineer import tools as TL
from meshpipeline.engineer import ws_registry as WS
from meshpipeline.engineer.controls import QUALITY_LIMITS, Checker
from meshpipeline.engineer.drawing import drawn
from meshpipeline.engineer.mesh_facts import MeshFacts
from meshpipeline.engineer.ports import timed_checker
from meshpipeline.engineer.routes.base import STALL_S, BuildResult, write_json
from meshpipeline.engineer.scene import Scene, named_camera, view_basis
from meshpipeline.engines import size_claims as BND

logger = logging.getLogger(__name__)

#: pictures kept in the live thread (older ones are replaced by a line saying LOOK again; the record keeps them all)
LIVE_PICTURES = 2
#: THE PROMPT CACHE NEEDS AN APPEND-ONLY CONVERSATION (Areen, 15 Dec: replies took 1-3 min): the pictures already sent
#: stay as they were sent - until a turn holds this many, when all but the newest LIVE_PICTURES are put away at once
#: (one cache rebuild, then append-only again)
#: ...and while the cache is warm they are never put away below this many (live run 4, 16 Dec: at 16 a delivered
#: mesh's looks put the old pictures away, so the first reply after every delivery read only the system prompt back
#: and wrote 21k-124k tokens again): put away instead at the start of a turn the cache has already forgotten
#: (CACHE_COLD_S after the last call), when it costs nothing
PICTURE_REBASE = 48
#: where the pictures of the kept conversation live, one file per picture (the record packs them; session.json names
#: them), so a conversation brought back is byte-for-byte the one the model last saw
SAID_PICTURES = "said_pictures"
PICTURE_REF = "said:"
#: THE EFFORT SPLIT: the tools that plan, build or judge. A turn starts at the talk effort (ENGINEER_TALK_EFFORT); the
#: first of these that runs raises the rest of the turn to the route's own effort. Read-only looks and replies stay
#: at the talk effort. (Every set_* tool counts too; report counts when it delivers a mesh.)
#: where the workspace packages' prompt text begins in the system prompt (engineer/ws_registry.prompt)
WS_PROMPT_MARK = "WORKSPACE TOOLS:"
HEAVY_TOOLS = frozenset({"state_plan", "build", "decide", "look_bad_elements", "remove_commands"})
#: the most pictures the user's one message hands the model (addendum 2; the newest kept, as user_pictures does)
MAX_USER_PICTURES = 4
#: a message whose numbers are not in the record goes back to the engineer this many times; then the record's own
#: numbers are said instead (a report) or the message is kept with the numbers marked unchecked in the record
NUMBER_REFUSALS = 2
#: THE NUMBERS OPUS WAS GIVEN ARE NUMBERS IT MAY SAY (Areen, 18 Dec, "Shaft family v1": Opus read family builds #4 and
#: #5 with look_build - 83,810 and 313,279 cells - and the check refused both, because they were not this job's
#: builds). Every tool result counts but these: a tool that hands Opus's own words back, and a result that is a refusal,
#: an error or a skip (a refusal names the numbers it refused)
OWN_WORDS = frozenset({"reply", "report", "ask_user", "state_plan"})
NOT_DATA = ("refused", "error", "skipped", "numbers_not_found")
#: the part's builds whose counts are paired for the check (ratios and % change between any two): the newest this many
PAIRED_BUILDS = 60
#: words that tell the user a card waits for them (Areen's stack, 19 Dec: "a fourth, extra-fine mesh is on the card"
#: and no card was put up). Said with no card waiting, they are sent back; after CARD_REFUSALS those sentences go.
CARD_CLAIMS = ("is on the card", "are on the card", "'s on the card", "put it on the card", "put on the card",
               "up on the card", "on the card now", "on the card for you", "press proceed", "proceed button",
               "card is up", "card waits")
CARD_REFUSALS = 2
NO_CARD_YET = "Nothing is on the card yet. Say again what you want built and I'll put it up."
#: how many times the review may send a report back for not telling the truth about what did not pass
REPORT_SENDBACKS = 2
#: the whole mesh's median moving by more than this share from the mesh the user has is said in the report
MEDIAN_MOVED = 0.25
#: the same complaint on the same line with no gain this many times in a row: no more rebuilds, deliver with a note
STUCK_STOP = 2
#: how many times the cells of the try it replaces a study worker's fix of its bad spots may have (_worker_fix_gains)
WORKER_FIX_CELL_ROOM = 1.25
#: WHOLE-PART REBUILDS THAT DO NOT BEAT THE BEST (live job 0402ab09, 18 Dec: three full rebuilds of a valve housing,
#: each worse than the first): after this many in a row a build is refused unless it reworks spots on the best build
#: (rework_region) - Opus still decides; this only stops endless restarts
NO_GAIN_STOP = 2
#: THE CHAT'S STATUS LINE per tool (Areen, 15 Dec: "show what it is doing while it works"): plain words from the tool
#: being run, never a number it has not measured. A tool not named here says nothing new.
DOING = {"look_parts": "Looking at the part…", "look_faces_edges": "Looking at the faces and edges…",
         "look_picture": "Looking at the picture…", "look_record": "Reading what was built so far…",
         "look_plan": "Reading the plan…", "look_engines": "Weighing the engines…",
         "look_mesh_sizes": "Measuring the element sizes…", "look_bad_elements": "Looking at the worst elements…",
         "state_plan": "Writing the plan…", "decide": "Checking the mesh against your request…",
         "ask_user": "Writing a question…", "reply": "Checking the answer…", "report": "Checking the report…"}
#: where a change run started for messages sent during the last run begins (review 4: never a mesh that was not made)
#: A CHANGE CARRIES ONLY WHAT THE USER ASKED (live walk, 19 Dec: asked only for a finer ring round both holes, the
#: change card also carried "all 12 rib edges about 1.2 mm", and the build did): said in every talk turn once a mesh was
#: delivered. Which words ask for what is Opus's to read - a source check cannot tell "twice as coarse" (derived from
#: the delivered size) from an extra of its own.
ONLY_WHAT_WAS_ASKED = ("\nA MESH WAS DELIVERED: a change sets only what the user's words ask for. Anything else you would "
                       "change - a fix you saw on the delivered mesh, an extra refinement - you suggest in your reply, in "
                       "words, and do not set; the card carries only what they asked. Set it once they agree, and quote "
                       "their words agreeing as its source.")

FOLLOWUP_FROM = {
    "delivered": "That run's mesh was handed over as its own version: start from it.",
    "earlier": ("That run delivered no mesh. Start from the last mesh delivered before it, and say so in your first "
                "line: that you start from that earlier mesh, because the last run made none."),
    "scratch": ("That run delivered no mesh, and none was delivered before it. Build this part from the start with "
                "their words, and say so in your first line: that you start from scratch, because no mesh was made "
                "yet."),
}


@dataclass
class Caps:
    """The backstop for a confused model - not the decision. The engineer decides when to stop."""

    # NO ARTIFICIAL LIMITS (Areen, 16 Dec): the turn stops on a stall - the same complaint on the same line with no
    # gain (STUCK_STOP) - and these counts are only a high safety net for a confused model
    rebuilds: int = 20
    checker_sendbacks: int = 20
    # no clock on a turn or a build (Areen, 14 Dec): a build is stopped only on a stall (routes/base.run_child)
    stall_s: float = STALL_S
    rounds: int = 60
    nudges: int = 2


@dataclass
class TurnOutcome:
    messages: list[str] = field(default_factory=list)   # what the user reads, in order: echo, then report/question
    delivered: str | None = None                         # the build id delivered (the best one)
    mesh_path: str = ""
    asked: bool = False
    handoff: dict[str, Any] | None = None               # the shell route takes the job, with the words unchanged
    record: dict[str, Any] = field(default_factory=dict)


def _effective(controls: list[dict[str, Any]]) -> set[str]:
    """What a list of commands builds: a later command of the same kind on the same places wins, and a command's id,
    sources and note do not change the mesh."""
    seen: dict[str, str] = {}
    for c in reversed(controls or []):
        what = {k: v for k, v in c.items() if k not in ("id", "sources", "note", "warnings")}
        key = json.dumps([what.get("op"), what.get("where")], sort_keys=True, default=str)
        seen.setdefault(key, json.dumps(what, sort_keys=True, default=str))
    return set(seen.values())


def _not_for_shell(controls: list[dict[str, Any]]) -> list[str]:
    """The commands set that the shell route will not use (it reads the user's words), as "C3 size"."""
    return [f"{c.get('id')} {str(c.get('op')).replace('_', ' ')}" for c in controls if c.get("op") != "engine"]


def _short_why(text: Any) -> str:
    """The engineer's reason for a rebuild as one short status line (engines/size_claims.short_reason)."""
    return BND.short_reason(str(text or ""))


def _build_effort() -> str:
    """The effort a build turn (Proceed) runs at, said in the conversation (settings: PLANNER_EFFORT, the route's)."""
    try:
        import meshpipeline.settings.providers as provcfg
        return str(provcfg.PLANNER_EFFORT or "")
    except Exception:      # noqa: BLE001
        return ""


def _talk_effort() -> str:
    """The effort every engineer turn starts at (settings: ENGINEER_TALK_EFFORT)."""
    try:
        import meshpipeline.settings.providers as provcfg
        return str(provcfg.ENGINEER_TALK_EFFORT or "")
    except Exception:      # noqa: BLE001 - no setting readable: the route's own effort throughout
        return ""


def _cache_cold_s() -> float:
    """How long the model's prompt cache keeps this conversation (the planner route's PLANNER_CACHE_TTL: 1h, or 5 min
    by the provider's default), with a minute's margin."""
    from meshpipeline.settings import providers as provcfg
    return (3600.0 if str(getattr(provcfg, "PLANNER_CACHE_TTL", "") or "") == "1h" else 300.0) + 60.0


def _users_own(m: dict[str, Any]) -> bool:
    """A user message this session wrote from the user's turn (PR.turn_text starts it), pictures and all."""
    c = m.get("content")
    return (m.get("role") == "user" and isinstance(c, list) and bool(c) and isinstance(c[0], dict)
            and str(c[0].get("text") or "").startswith(PR.TURN_LEAD))


def _card_claims(text: str) -> bool:
    low = " ".join(str(text or "").replace("\u2019", "'").casefold().split())
    return any(w in low for w in CARD_CLAIMS)


def without_card_claims(text: str) -> str:
    """The message with every sentence that says a card waits taken out (lines and sentences kept as they were)."""
    lines = []
    for line in str(text or "").split("\n"):
        parts = line.split(". ")
        kept = [p for p in parts if not _card_claims(p)]
        if len(kept) == len(parts):
            lines.append(line)
        elif kept:
            joined = ". ".join(kept).strip()
            lines.append(joined if joined.endswith((".", "!", "?", ":")) else joined + ".")
    return "\n".join(lines).strip()


def _expect(a: dict[str, Any]) -> list[int] | None:
    """expect_elements as [low, high] whole counts, or None when it is missing or not two sensible numbers."""
    got = a.get("expect_elements")
    try:
        low, high = sorted(int(x) for x in got)          # type: ignore[union-attr]
    except (TypeError, ValueError):
        return None
    return [low, high] if 0 < low <= high else None


#: NEVER WORSE (16 Dec): the mesh's own health a rebuild may not lose against the best mesh so far, whatever it gains on
#: the lines - checkMesh's Mesh OK, inverted elements, faces past 70 degrees, skewness over SKEW_LIMIT (OpenFOAM's 4)
SKEW_LIMIT = 4.0
SKEW_EPS = 0.05


def _health(facts: dict[str, Any]) -> dict[str, float]:
    """A build's health figures (lower is better), from its measured quality."""
    q = facts.get("quality") or {}
    out: dict[str, float] = {}
    if q.get("mesh_ok") is not None:
        out["checkmesh_fails"] = 0.0 if q["mesh_ok"] else 1.0
    if q.get("inverted") is not None:
        out["inverted"] = float(q["inverted"])
    if q.get("past_limit_faces") is not None:
        out["faces_past_70_deg"] = float(q["past_limit_faces"])
    if q.get("max_skewness") is not None:
        out["skewness_over_4"] = round(max(0.0, float(q["max_skewness"]) - SKEW_LIMIT), 4)
    return out


def _under_floor(rec: dict[str, Any]) -> int | None:
    """How many elements of a build are under the product's shape floor (None when not measured)."""
    q = (rec.get("numbers") or {}).get("quality") or {}
    if q.get("under_limit") is not None:
        return int(q["under_limit"])
    rows = [m.get("under_floor") for m in rec.get("final_check") or [] if isinstance(m, dict)]
    if rows and all(r is not None for r in rows):
        return int(sum(int(r) for r in rows))
    return 0 if rec.get("final_check") == [] else None


def _health_worse(new: dict[str, float], old: dict[str, float]) -> list[str]:
    """The health figures `new` loses against `old`, as plain "what: old -> new"."""
    out = []
    for k, v in new.items():
        if k in old and v > old[k] + (SKEW_EPS if k == "skewness_over_4" else 1e-9):
            out.append(f"{k.replace('_', ' ')}: {old[k]:g} -> {v:g}")
    return out


def _jump_miss(facts: dict[str, Any]) -> float | None:
    """The layer-top jump past the product's warning, as a share of it (0 = within); None when not measured."""
    j = (facts.get("cfd") or {}).get("layer_top_jump") or {}
    if j.get("median") is None or not j.get("warn_above"):
        return None
    return round(max(0.0, float(j["median"]) - float(j["warn_above"])) / float(j["warn_above"]), 4)


def _check_miss(misses: list[dict[str, Any]]) -> float:
    """How far a build is from passing the product's final check: 0 when it passes; else the summed shortfall
    of each miss against its floor (at least 0.01 a miss, 1 when a miss has no number)."""
    total = 0.0
    for m in misses or []:
        try:
            got, floor = float(m.get("measured")), float(m.get("floor"))
            gap = (floor - got) / abs(floor) if floor else 1.0
        except (TypeError, ValueError):
            gap = 1.0
        total += max(0.01, min(1.0, gap))
    return round(total, 4)


class EngineerSession:
    def __init__(self, run_dir: str | Path, *, purpose: str, routes: dict[str, Any], engineer, checker,
                 caps: Caps | None = None, clock: Callable[[], float] = time.monotonic,
                 final_check: Callable[[dict[str, Any], dict[str, Any]], list[dict[str, Any]]] | None = None,
                 session_id: str = "", role: str = "lead", brief: dict[str, Any] | None = None):
        self.dir = Path(run_dir)
        #: THE WORKSPACE (engineer/ws_registry): the part (chat session) this engineer works on, who it is ("lead" = the
        #: user's chat, "worker" = a study worker) and a worker's brief - all a registered tool or hook may read, with t
        self.session_id = str(session_id or "")
        self.role = role if role in ("lead", "worker") else "lead"
        self.brief = brief
        self.dir.mkdir(parents=True, exist_ok=True)
        self.purpose = purpose
        self.routes = routes
        self.engineer = engineer
        # (the checker's calls each say their tokens and seconds in one log line: engineer/ports.log_call)
        from meshpipeline.engineer.ports import TIMINGS
        self.timings = self.dir / TIMINGS
        self.checker = timed_checker(checker, effort="route", log_to=self.timings) if checker is not None else None
        self.caps = caps or Caps()
        self.clock = clock
        #: the product's own final code check on a built mesh (the same floor as the delivery gate): (the build's
        #: record, its mesh facts) -> the misses, each {what, measured, floor}. None: the floor lines' numbers stand in
        self.final_check = final_check
        #: WHERE THE PART'S READING STANDS for this turn (application/engineer_part.chat_part): {"state": "done" |
        #: "running" | "failed", "why"}; a hook or tool reads it as t["part_reading"]
        self.part_reading: dict[str, Any] = {"state": "done"}
        self.path = self.dir / "session.json"
        if self.path.exists():
            self.s: dict[str, Any] = json.loads(self.path.read_text(encoding="utf-8"))
        else:
            self.s = {"purpose": purpose, "engine": CAT.default_engine(purpose), "engine_as_asked": False,
                      "messages": [], "said": [], "looks": {}, "controls": [], "next_control": 1, "builds": {},
                      "next_build": 1, "turns": [], "delivered": None, "proposed_engine": None}
        self.s.setdefault("chat", [])
        self.s.setdefault("card_plan", "")
        # A PLAN TO BUILD STANDS (live run 1, 15 Dec): a reply gave a plan and no mesh has been delivered since - the
        # console offers Proceed for it, after a delivered mesh as before the first one
        self.s.setdefault("plan_to_build", False)
        if str(self.s.get("purpose") or purpose) != purpose:
            self._analysis_changed(purpose)
        self.scene: Scene | None = None
        self.t: dict[str, Any] = {}
        self.live: list[dict[str, Any]] = []
        #: called with each line the user reads, as soon as it is written (the live chat); None = read at the end
        self.on_say: Callable[[str], Awaitable[None]] | None = None
        #: the chat's status line (application/engineer_chat): what the tool about to run is doing, in plain words
        self.on_tool: Callable[[str], None] | None = None
        #: the checked reply, the moment reply accepts it (live run 4, 16 Dec: the reply showed only once the record
        #: was stored again) - the chat writes and shows it at once; None = read from the turn's outcome at the end
        self.on_reply: Callable[[str], None] | None = None
        #: THE CHAT, LIVE (Areen, 17 Dec): what a talk turn's model call is writing, as it streams - the engineer's own
        #: thinking lines and its reply word by word (engineer/live.py); None = nothing streams, the checked reply shows
        self.on_live: Callable[[dict[str, Any]], None] | None = None
        self._live: Any = None
        #: THE PART'S BUILDS (workspace A1): () -> the ledger's rows ({number, status, job_id, study_id, ...}); None
        #: outside a workspace (application/engineer_chat sets both)
        self.builds_of: Callable[[], list[Any]] | None = None
        #: (n) -> build #n of the part as a record entry with its files on this machine (application/study_workers.
        #: ledger_entry), or None: how a look reads a build this record never made - a family's or study's
        self.ledger_build: Callable[[int], dict[str, Any] | None] | None = None
        #: the messages the user sent while this run goes (engineer/record.read_midrun), new ones only; the run sets it
        self.inbox: Callable[[], list[dict[str, Any]]] | None = None
        #: said just before this run's first build (record.mark_building): a message kept from then on goes into the
        #: next run unless this run's last look claims it (claim_this: record.decide_midrun) - the run sets both
        self.on_lock: Callable[[], None] | None = None
        self.claim_this: Callable[[str], bool] | None = None
        #: a change run started for messages sent during the last run: where it begins (FOLLOWUP_FROM's keys)
        self.followup_from = "delivered"
        self._said_upto = 0
        #: the numbers read from the conversation so far (_given): read once per message, as the conversation grows
        self._given_cache: dict[str, Any] | None = None

    def _analysis_changed(self, purpose: str) -> None:
        """THE USER CHANGED WHAT THE MESH IS FOR (FEA to CFD or back: the part check was opened again and confirmed):
        the record goes on as that job's. The engine, the commands and the plan were the old job's and go; the model
        starts a new thread whose header says the new job; the chat, the builds and their numbers stay to be read."""
        was = str(self.s.get("purpose") or "")
        self.s.update(purpose=purpose, engine=CAT.default_engine(purpose), engine_as_asked=False, proposed_engine=None,
                      controls=[], messages=[], effort_mark="", delivered=None, card_plan="", plan_to_build=False,
                      changed_from=was, facts_said={})

    # ------------------------------------------------------------------------------------------------ persistence
    def save(self) -> None:
        # kept as sent: the model's own replies with their provider record, the pictures as files beside the record -
        # so the next turn sends the same bytes and the prompt cache reads them
        self.s["messages"] = [self._stored(m) for m in self.live] if self.live else self.s["messages"]
        write_json(self.path, self.s)

    def _stored(self, m: dict[str, Any]) -> dict[str, Any]:
        c = m.get("content")
        if not isinstance(c, list):
            return m
        parts = []
        for p in c:
            url = str((p.get("image_url") or {}).get("url") or "") if isinstance(p, dict) and \
                p.get("type") == "image_url" else ""
            if url.startswith("data:"):
                name = hashlib.sha256(url.encode("ascii", "ignore")).hexdigest()[:24] + ".url"
                path = self.dir / SAID_PICTURES / name
                if not path.exists():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(url, encoding="ascii", errors="ignore")
                parts.append({**p, "image_url": {**p["image_url"], "url": PICTURE_REF + name}})
            else:
                parts.append(p)
        return {**m, "content": parts}

    def _loaded(self, m: dict[str, Any]) -> dict[str, Any]:
        c = m.get("content")
        if not isinstance(c, list):
            return m
        parts = []
        for p in c:
            url = str((p.get("image_url") or {}).get("url") or "") if isinstance(p, dict) and \
                p.get("type") == "image_url" else ""
            if url.startswith(PICTURE_REF):
                path = self.dir / SAID_PICTURES / url[len(PICTURE_REF):]
                if path.exists():
                    parts.append({**p, "image_url": {**p["image_url"], "url": path.read_text(encoding="ascii")}})
                else:      # (a record cut short of its pictures: said so, as when a picture is put away)
                    parts.append({"type": "text", "text": "[a picture was here; LOOK again to see it]"})
            else:
                parts.append(p)
        return {**m, "content": parts}

    @staticmethod
    def _without_pictures(m: dict[str, Any]) -> dict[str, Any]:
        if isinstance(m.get("content"), list):
            parts = []
            for p in m["content"]:
                if p.get("type") == "image_url":
                    parts.append({"type": "text", "text": "[a picture was here; LOOK again to see it]"})
                else:
                    parts.append(p)
            return {**m, "content": parts}
        return {k: v for k, v in m.items() if k != "provider_replay"}

    def _trim_pictures(self, *, cold: bool = False) -> None:
        # append-only until the pictures pile up (PICTURE_REBASE): then put away at once, down to the newest few; on a
        # cold cache (`cold`) whenever there are more than the newest few, since nothing kept is lost then
        held = sum(1 for m in self.live if not _users_own(m) and isinstance(m.get("content"), list)
                   and any(isinstance(p, dict) and p.get("type") == "image_url" for p in m["content"]))
        if held <= (LIVE_PICTURES if cold else PICTURE_REBASE):
            return
        seen = 0
        for i in range(len(self.live) - 1, -1, -1):
            m = self.live[i]
            if _users_own(m):
                continue      # the user's own message keeps its pictures (their picks, what they pasted)
            if isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"]):
                seen += 1
                if seen > LIVE_PICTURES:
                    self.live[i] = self._without_pictures(m)

    # ------------------------------------------------------------------------------------------------------ setup
    def _route(self, engine: str | None = None):
        return self.routes.get(engine or self.s["engine"])

    def _ensure_scene(self) -> Scene:
        if self.scene is None:
            path = self.dir / "scene" / "scene.json"
            if not path.exists():
                route = self._route() or next(iter(self.routes.values()))
                path = route.scene(self.dir)
            self.scene = Scene(path)
        return self.scene

    def _elapsed(self) -> float:
        return self.clock() - float(self.t.get("started", self.clock()))

    def _basis(self, camera: Any):
        sc = self._ensure_scene()
        if camera in (None, "", "user"):
            return view_basis(self.t.get("camera"), sc.box)
        return {**view_basis(named_camera(str(camera), sc.box), sc.box), "source": f"the {camera} view"}

    def _look_id(self, tool: str, args: dict[str, Any]) -> str:
        lid = f"L{len(self.s['looks']) + 1}"
        self.s["looks"][lid] = {"tool": tool, "args": args, "turn": len(self.s["turns"])}
        return lid

    def _mesh(self, ref: str | None, *, asked: bool = False) -> tuple[str | None, MeshFacts | None]:
        """A build's measured mesh: 'latest' (this turn's newest, else the delivered one), 'best', 'delivered', an id,
        or a build of the part by its number ('#5'). `asked` (a look the engineer asked for): with no build this turn,
        the part's newest mesh when a family or study delivered it after this chat's own (_newer_part_build)."""
        this_turn = list(self.t.get("builds") or []) if self.t else []
        ref = ref or "latest"
        newer = self._newer_part_build() if asked and not this_turn and ref in ("latest", "best", "delivered") else None
        if ref == "latest":
            bid = this_turn[-1] if this_turn else newer or self.s.get("delivered")
        elif ref == "best":
            bid = (self.t.get("best") if self.t else None) or newer or self.s.get("delivered")
        elif ref == "delivered":
            bid = newer or self.s.get("delivered")
        else:
            bid = ref
        b = self._entry(bid)
        if not b or not b.get("ok") or not b.get("facts_path"):
            return bid, None
        return str(bid), MeshFacts(b["facts_path"], b.get("arrays_path"))

    def _entry(self, bid: Any) -> dict[str, Any] | None:
        """A build's record entry: this record's own, else build #n of the part (_part_build)."""
        if not bid:
            return None
        return self.s["builds"].get(str(bid)) or self._part_build(str(bid))

    def _part_build(self, ref: str) -> dict[str, Any] | None:
        """BUILD #n OF THE PART, when this record has no build of that id (workspace, 19 Dec: a family's and a study's
        builds are made by worker engineers, so the chat's own record never holds them): its record entry with its
        files fetched beside this record, once. None outside a workspace, or when it kept no mesh to read."""
        number = ref.strip().removeprefix("#").strip()
        if not number.isdigit() or self.ledger_build is None:
            return None
        n = int(number)
        cache = self.__dict__.setdefault("_part_builds", {})
        if n not in cache:
            try:
                cache[n] = self.ledger_build(n)
            except Exception:  # noqa: BLE001 - that build is said as not readable, the look goes on
                logger.warning("engineer: build #%s of the part was not read", n, exc_info=True)
                cache[n] = None
        return cache[n]

    def _newer_part_build(self) -> str | None:
        """THE PART'S NEWEST MESH when this chat did not make it: '#n' when the newest delivered build of the part is
        a family or study build (no job), else None - this record's delivered mesh is then the newest."""
        if self.builds_of is None or self.ledger_build is None:
            return None
        try:
            rows = list(self.builds_of() or [])
        except Exception:  # noqa: BLE001 - this record's own delivered mesh stands
            logger.info("engineer: the part's builds were not read", exc_info=True)
            return None

        def get(row: Any, k: str) -> Any:
            return row.get(k) if isinstance(row, dict) else getattr(row, k, None)
        done = [r for r in rows if str(get(r, "status") or "") in ("passed", "notes") and get(r, "number") is not None]
        if not done:
            return None
        top = max(done, key=lambda r: int(get(r, "number")))
        if get(top, "job_id") or not get(top, "study_id"):
            return None
        return f"#{int(get(top, 'number'))}"

    def _volume(self, bid: str | None) -> dict[str, Any] | None:
        """A build's elements by their corners (points in mm, cells by kind), read once per build for a section."""
        cache = self.__dict__.setdefault("_volumes", {})
        if bid in cache:
            return cache[bid]
        b = self._entry(bid)
        path = Path(str((b or {}).get("mesh_path") or ""))
        got = None
        if path.name == "mesh.msh" and path.exists():
            try:
                from meshpipeline.engines.gmsh.viewer_surface import read_msh
                got = read_msh(path.parent) or None
            except Exception:      # noqa: BLE001 - a section picture is a look; it never stops the turn
                logger.warning("engineer: the build's elements could not be read for a section", exc_info=True)
        cache.clear()              # one build's elements held at a time
        cache[bid] = got
        return got

    def _cutter(self, bid: str | None):
        """A flow build's cuts (cfd_cut.Cutter) when its mesh is a polyMesh, else None; one build's held at a time."""
        cache = self.__dict__.setdefault("_cutters", {})
        if bid in cache:
            return cache[bid]
        b = self.s["builds"].get(str(bid)) if bid else None
        path = Path(str((b or {}).get("mesh_path") or ""))
        got = None
        if path.name == "polyMesh" and (path / "faces").exists():
            from meshpipeline.engineer import cfd_cut
            limit = None
            for c in (b or {}).get("controls") or []:
                if c.get("op") == "quality_limits" and c.get("max_non_ortho") is not None:
                    limit = float(c["max_non_ortho"])
            got = cfd_cut.Cutter(self._ensure_scene(), path, limit)
        cache.clear()
        cache[bid] = got
        return got

    # ------------------------------------------------------------------------------------------------------- turn
    async def turn(self, words: str, *, picks: list[dict[str, Any]] | None = None,
                   camera: dict[str, Any] | None = None, images: list[dict[str, Any]] | None = None,
                   notes: list[dict[str, Any]] | None = None) -> TurnOutcome:
        """A build turn (Proceed, or a change sent straight to a run): plan, build, check, fix, review, deliver.
        `notes`: messages the user sent during this run that came too late for its build - this turn is their build,
        started straight away (their words, pictures and the answer they were given are its input)."""
        return await self._turn(words, picks, camera, mode="build", images=images, notes=notes)

    async def talk(self, words: str, *, picks: list[dict[str, Any]] | None = None,
                   camera: dict[str, Any] | None = None, images: list[dict[str, Any]] | None = None,
                   running: bool = False, into: str = "", context: dict[str, Any] | None = None) -> TurnOutcome:
        """A chat turn before Proceed (or between runs): the engineer looks, sets the commands it would build with,
        and answers in one reply from the record - never a build. `images`: the pictures the user pasted or
        attached with this message, [{name, mime, data}] (bytes) - the model sees them; the record keeps them.
        `running`: a run is going - the engineer only looks and answers from the record as it stands. `into`: where
        that message, already kept, goes - "this" mesh or the "next" run (record.decide_midrun); "" = not known.
        `context`: what the user has open in the workspace (contracts.workspace.Context, dumped without the unset
        fields); kept as self.t["context"] for the turn ({} when none came)."""
        return await self._turn(words, picks, camera, mode="talk", images=images, running=running, into=into,
                                context=context)

    def _keep_pictures(self, picks: list[dict[str, Any]], images: list[dict[str, Any]] | None,
                       camera: dict[str, Any] | None, tag: str = "") -> tuple[list[str], list[str]]:
        """ADDENDUM 2: the pictures that come with the user's message - the part with their picked faces highlighted,
        and the pictures they pasted or attached - saved in the record (pictures/) and handed to the model as data
        URLs. Returns (the record's file names, the data URLs). A picture that cannot be drawn or kept is skipped."""
        names: list[str] = []
        urls: list[str] = []
        tag = tag or f"t{len(self.s['turns']) + 1}"
        (self.dir / "pictures").mkdir(exist_ok=True)
        faces = [str(p["face"]) for p in picks if str(p.get("face") or "").startswith("F")]
        if faces:
            try:
                basis = self._basis(camera if camera is not None else None)
                png, _info = drawn(PIC.render, self._ensure_scene(), basis, highlight=faces,
                                   label=["parts", *faces])
                name = f"user_{tag}_picked.png"
                (self.dir / "pictures" / name).write_bytes(png)
                names.append(name)
                urls.append(PIC.data_url(png))
            except Exception:  # noqa: BLE001 - the ids still go with the words
                logger.info("engineer: the picked faces' picture was not drawn", exc_info=True)
        ext = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}
        for i, im in enumerate((images or [])[:MAX_USER_PICTURES], 1):
            data, mime = im.get("data"), str(im.get("mime") or "")
            if not isinstance(data, bytes | bytearray) or mime not in ext:
                continue
            name = f"user_{tag}_{i}.{ext[mime]}"
            (self.dir / "pictures" / name).write_bytes(bytes(data))
            names.append(name)
            urls.append(f"data:{mime};base64," + base64.b64encode(bytes(data)).decode("ascii"))
        return names, urls

    def _notes_said(self, notes: list[dict[str, Any]]) -> tuple[str, list[str]]:
        """Messages sent during a run, for the engineer: their words with the answer given, and their pictures."""
        urls: list[str] = []
        said = []
        for n in notes:
            answer = f" (you answered: \"{n['answer']}\")" if n.get("answer") else ""
            picked = [f"{p.get('face')}" + (f" (“{p['label']}”)" if p.get("label") else "")
                      for p in n.get("picks") or [] if isinstance(p, dict) and p.get("face")]
            said.append(f'"{n.get("words") or ""}"' + (f" (with {', '.join(picked)} picked)" if picked else "")
                        + answer)
            for name in n.get("pictures") or []:
                p = self.dir / "pictures" / str(name)
                mime = {".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp"}.get(p.suffix)
                if mime and p.exists():
                    urls.append(f"data:{mime};base64," + base64.b64encode(p.read_bytes()).decode("ascii"))
        return "; ".join(said), urls

    def take_in(self, notes: list[dict[str, Any]], how: str) -> None:
        """Messages sent during this run (record.read_midrun: their pictures already in pictures/), into the record
        now: the chat in time order, the user's words, each note marked taken - `how`: "this build" or "next build".
        The record's own merge then skips them (midrun_merged)."""
        done = set(self.s.get("midrun_merged") or [])
        turn = len(self.s["turns"]) + 1
        for n in notes:
            if n.get("id") in done:
                # already in the record (the record took it in as the run began): marked taken here
                for kept in self.s.get("midrun") or []:
                    if kept.get("id") == n.get("id") and not kept.get("taken"):
                        kept.update(taken=turn, applied=how)
                continue
            self.s["chat"].extend(n.get("chat") or [])
            self.s["said"].append(str(n.get("words") or ""))
            self.s.setdefault("midrun", []).append({**{k: n.get(k) for k in ("id", "time", "words", "picks",
                                                                             "pictures", "answer")},
                                                    "taken": turn, "applied": how})
            done.add(n.get("id"))
        self.s["chat"].sort(key=lambda e: float(e.get("time") or 0))
        self.s["midrun_merged"] = sorted(str(i) for i in done if i)
        self.t.setdefault("midrun", []).extend(n.get("id") for n in notes)

    async def tell(self, text: str) -> None:
        """A line the run says to the user now (in the chat and the record) - what happens with their message."""
        self._chat("assistant", text, mode="run")
        if self.on_say is not None:
            try:
                await self.on_say(text)
            except Exception:      # noqa: BLE001
                logger.warning("engineer: a line was not shown live", exc_info=True)

    async def _take_inbox(self) -> int:
        """MESSAGES SENT DURING THIS RUN that fit the plan the user approved (the engineer's own reading of each:
        reply's about_run), before its first build: they go into this mesh, and the user is told so. One that changes
        the plan never touches this build, nor does one that comes later: at the job's end it goes on the card, and only
        its Proceed builds it (application/engineer_followup)."""
        if self.t["mode"] == "talk" or self.t["locked"] or self.t["phase"] != "working":
            return 0
        # (a message the record took in as this run began - sent after Proceed - is this run's too)
        notes = [n for n in self.s.get("midrun") or [] if not n.get("taken") and n.get("about") == "fits_plan"]
        try:
            new = [n for n in (await asyncio.to_thread(self.inbox) if self.inbox is not None else [])
                   if n.get("about") == "fits_plan"]
            if self.claim_this is not None:
                # (each one claimed for this mesh: one the talk already sent to the next run stays for that run)
                new = [n for n in new if await asyncio.to_thread(self.claim_this, str(n.get("id") or ""))]
            notes += new
        except Exception:      # noqa: BLE001 - read again at the next step; nothing is lost (it stays stored)
            logger.warning("engineer: the messages sent during the run were not read", exc_info=True)
        if not notes:
            return 0
        self.take_in(notes, "this build")
        said, urls = self._notes_said(notes)
        text = ("THE USER WROTE DURING THIS RUN, before its first build - take it into this mesh now (the plan is not "
                "locked yet: set what it asks and say the plan again with state_plan): " + said + ".")
        self.live.append({"role": "user", "content": [{"type": "text", "text": text},
                                                      *[{"type": "image_url", "image_url": {"url": u}} for u in urls]]}
                         if urls else {"role": "user", "content": text})
        quoted = "; ".join(f"“{n.get('words') or ''}”" for n in notes)
        await self.tell(f"Your message is going into this mesh: {quoted}.")
        return len(notes)

    def _midrun_taken_up(self, text: str) -> tuple[str, list[str]]:
        """Messages the user sent while the last run was going that no run took up (one that came as it ended): this
        talk turn takes them up - their words in the turn's text, their pictures shown again. Each is taken up once."""
        pending = [n for n in self.s.get("midrun") or [] if not n.get("taken")]
        if not pending:
            return text, []
        for n in pending:
            n["taken"] = len(self.s["turns"]) + 1
            n["applied"] = "this conversation"
        said, urls = self._notes_said(pending)
        self.t["midrun"] = [n.get("id") for n in pending]
        text += ("\nWHILE THE LAST RUN WAS GOING the user wrote (that run could not change; take these up now, with "
                 "this message): " + said + ".")
        return text, urls

    def midrun_note(self) -> dict[str, Any]:
        """This talk turn, sent while a run was going, as one note for the record (record.add_midrun): the user's
        words, picks and pictures and the engineer's answer, verbatim, to be taken in when the run has ended."""
        entries = self.s["chat"][getattr(self, "_chat_from", 0):]
        user = next((e for e in entries if e.get("role") == "user"), {})
        answer = " ".join(e.get("text") or "" for e in entries if e.get("role") == "assistant").strip()
        # (two workers may keep a message in the same millisecond: the id is unique anyway)
        return {"id": f"m{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}", "time": user.get("time"), "words": user.get("text") or "",
                "picks": user.get("picks") or [], "pictures": user.get("pictures") or [], "answer": answer,
                "chat": entries, "about": str(self.t.get("about_run") or "")}

    def _user_meshes(self, also: str | None = None) -> dict[str, int]:
        """Each delivered build's number as the USER knows it: the 1st, 2nd... mesh they were given in this chat
        (live run 3, 15 Dec: "mesh 8" for what the user saw as their 4th mesh). `also`: a build about to be delivered."""
        order: list[str] = []
        for t in self.s["turns"]:
            d = t.get("delivered")
            if d and d not in order:
                order.append(str(d))
        if self.s.get("delivered") and self.s["delivered"] not in order:
            order.append(str(self.s["delivered"]))
        if also and also not in order:
            order.append(str(also))
        return {bid: i for i, bid in enumerate(order, start=1)}

    def _last_delivered(self) -> dict[str, Any] | None:
        """The delivered mesh as the record holds it: its settings and its measured numbers."""
        bid = self.s.get("delivered")
        if not bid:
            return None
        b = self.s["builds"].get(bid, {})
        return {"build": bid, "elements": b.get("elements"), "engine": b.get("engine"),
                "settings": b.get("controls") or [], "measured": b.get("numbers") or {},
                "delivered_at_turn": b.get("turn")}

    def _chat(self, role: str, text: str, **extra: Any) -> None:
        """The record's conversation: every message said, both sides, verbatim, with its time."""
        self.s["chat"].append({"role": role, "text": text, "time": round(time.time(), 3),
                               "turn": len(self.s["turns"]), **{k: v for k, v in extra.items() if v}})

    def _say(self, out: TurnOutcome, message: str) -> None:
        self.t["messages"].append(message)
        out.messages.append(message)
        self._chat("assistant", message, mode=self.t.get("mode"))

    async def _turn(self, words: str, picks: list[dict[str, Any]] | None, camera: dict[str, Any] | None, *,
                    mode: str, images: list[dict[str, Any]] | None = None, running: bool = False,
                    notes: list[dict[str, Any]] | None = None, into: str = "",
                    context: dict[str, Any] | None = None) -> TurnOutcome:
        sc = self._ensure_scene()
        self.s["said"].append(words)
        before = self._last_delivered()
        self.t = {"words": words, "picks": [sc.describe_pick(p) for p in picks or []], "camera": camera,
                  "started": self.clock(), "echo": "", "lines": [], "locked": "", "builds": [], "rebuilds": 0,
                  "sendbacks": 0, "decisions": [], "checks": [], "best": None, "best_scores": None,
                  "phase": "talk" if mode == "talk" else "working", "mode": mode, "report": "", "question": "",
                  "proposed_engine": self.s.get("proposed_engine"), "messages": [], "nudges": 0, "rounds": 0,
                  "warnings": [], "stuck": {}, "number_refusals": 0, "unmet": [],
                  # THE EFFORT SPLIT: the talk effort until a planning, building or judging tool runs ("" = the
                  # route's own effort from then on)
                  # ...and once a session has been raised it STAYS raised (live run 3, 15 Dec): the model's prompt cache
                  # is kept per effort, so every flip read only the system prompt and tools back (12k of 62k tokens,
                  # 15-27 s a reply); the first reply stays quick, and from the first build on the cache is kept warm
                  "effort": "" if self.s.get("effort_raised") else _talk_effort(), "effort_raised_by": "",
                  "context": dict(context or {}), "part_reading": dict(self.part_reading)}
        running = bool(running and mode == "talk")
        self._chat_from = len(self.s["chat"])
        if notes:
            # the messages sent during the last run are this turn's input: already in the chat, said as they were
            shown, urls = [], []
            self.take_in(notes, "next build")
        else:
            t_pics = time.monotonic()
            shown, urls = self._keep_pictures(self.t["picks"], images, camera,
                                              tag=f"run{int(time.time() * 1000)}" if running else "")
            self.t["pictures_s"] = round(time.monotonic() - t_pics, 2)
            self._chat("user", words, picks=self.t["picks"], mode=mode, pictures=shown, during_run=running)
        if not self.s["messages"]:
            header = (f"Job: {self.purpose.upper()} mesh. The part: {json.dumps(sc.summary())}. "
                      f"Engine now: {self.s['engine']} (the default for {self.purpose.upper()}; "
                      "change it with set_engine when the user's meaning calls for another).")
            if self.s.get("changed_from"):
                header += (f" The user changed what this mesh is for: it was {str(self.s['changed_from']).upper()}, it is "
                           f"{self.purpose.upper()} now. The old commands and plan are gone; look_record has the "
                           "conversation so far and the old builds.")
            kind = self._job_words()
            if kind:
                header += " " + kind
            named = self._named()
            if named:
                header += (" Named in this run (the user's own names; the delivered case carries them as they are): "
                           + json.dumps(named))
            self.live = [{"role": "system", "content": self._system_text(PR.ENGINEER)},
                         {"role": "user", "content": header}]
        else:
            self.live = [self._loaded(m) for m in self.s["messages"]]
            if self.live and self.live[0].get("role") == "system" and isinstance(self.live[0].get("content"), str):
                # (the workspace packages' prompt text as it is now: the same text every turn, so the cache holds)
                self.live[0] = {**self.live[0], "content": self._system_text(self.live[0]["content"])}
            if time.time() - float(self.s.get("last_model_at") or 0.0) > _cache_cold_s():
                self._trim_pictures(cold=True)
        text = PR.turn_text(words, self.t["picks"], camera is not None, before)
        self.t["running"] = running
        more: list[str] = []
        if self.t["running"] and into in ("this", "next"):
            # THE MESSAGE IS ALREADY KEPT, and where it goes is decided (live run 4, 16 Dec: "can't change anything
            # from here yet... if this mesh's first build hasn't started..."): said plainly, in a line
            where = ("the run reads it before its first build" if into == "this" else
                     "the first build has already started, so it is built next: it goes on the card when this run ends")
            text += (f"\nA RUN IS GOING NOW. Their message is kept. Say with reply's about_run what it is. fits_plan: "
                     f"{where}. changes_plan: the running build is not touched; the change goes on the card when this "
                     "run ends and they press Proceed on it then. question: just answer it. Say which in one short plain "
                     "sentence, with no 'if', then answer anything else they asked from the record in a line or two. You "
                     "can set nothing from here; never say anything is done or will start by itself.")
        elif self.t["running"]:
            text += ("\nA RUN IS GOING NOW. You can set nothing from here: answer with reply from the record as it "
                     "stands, with about_run, and say plainly that the run is still going. What changes the plan does "
                     "not touch the running build: it goes on the card when the run ends, and they press Proceed on it "
                     "then. Never say anything is done or will start by itself.")
        elif notes:
            said, more = self._notes_said(notes)
            urls = more + urls
            text += ("\nTHE USER WROTE THESE DURING THE LAST RUN, after its first build had started. This run is the "
                     "change they asked for, approved on its card: " + said + ". "
                     + FOLLOWUP_FROM.get(self.followup_from, FOLLOWUP_FROM["delivered"])
                     + " Then plan, build, check and report as always.")
        elif mode == "talk":
            # (a build turn runs the plan the user approved; a message from the last run that no run took up is taken
            # up by the conversation before the next build)
            text, more = self._midrun_taken_up(text)
            urls = more + urls
            text += ("\nThis is the conversation about the plan (no build now): look, set the commands you would "
                     "build with, and answer with reply.")
            if self.s.get("delivered"):
                text += ONLY_WHAT_WAS_ASKED
        text += self._reading_said(sc)
        # THE PART'S FACTS (every turn, every mode, both roles): its builds, studies, card and check list, as they appear
        text += await self._part_news()
        if mode == "talk":
            # THE WORKSPACE'S TURN CONTEXT (ws_registry hook turn_context): what each package adds to this turn's input
            for extra in await WS.run_hooks_async("turn_context", self):
                if isinstance(extra, str) and extra.strip():
                    text += "\n" + extra.strip()
        if urls:
            told = ["the pictures they sent during the run"] if more else []
            if any(n.endswith("_picked.png") for n in shown):
                told.append("the part with the faces they picked highlighted in red")
            if any(not n.endswith("_picked.png") for n in shown):
                told.append("the pictures they pasted or attached with this message")
            text += "\nBelow: " + "; then ".join(told) + "."
            self.live.append({"role": "user", "content": [{"type": "text", "text": text},
                                                          *[{"type": "image_url", "image_url": {"url": u}}
                                                            for u in urls]]})
        else:
            self.live.append({"role": "user", "content": text})
        # THE TURN'S EFFORT, SAID IN THE CONVERSATION (live run 4, 16 Dec: once raised the effort stayed high, so every
        # later reply took 20-24 s for one call): a talk turn at the talk effort, a build turn at the route's, as a
        # mark right after the user's message - a model that takes per-message effort keeps its prompt cache across the
        # change (protocols/anthropic_request); any other model is sent the per-call effort as before. Only a change
        # is marked, so a conversation of talks adds nothing.
        want = _talk_effort() if mode == "talk" else _build_effort()
        if want and want != self.s.get("effort_mark", ""):
            self.live.append(effort_mark(want))
            self.s["effort_mark"] = want
        out = TurnOutcome()
        self._said_upto = 0
        self._live = None
        if mode == "talk" and self.on_live is not None:
            from meshpipeline.engineer.live import LiveReply
            self._live = LiveReply(self.on_live, lambda: self._allowed_numbers("reply"))
        t_turn = time.monotonic()
        try:
            await self._run(out)
            await self._flush(out)
        finally:
            if self._live is not None:
                self._keep_phases(time.monotonic() - t_turn)
            self.s["turns"].append({k: v for k, v in self.t.items() if k not in ("started",)})
            self.save()
        out.record = self.s["turns"][-1]
        if mode == "talk":
            await WS.run_hooks_async("turn_end", self, out)
        return out

    def _reading_said(self, sc: Scene) -> str:
        """THE PART STILL BEING READ, OR READ SINCE (18 Dec): what this turn is told of it - every turn while it is being
        read, once when it could not be, once when it has landed. "" for a part read all along."""
        now, was = str(self.part_reading.get("state") or "done"), str(self.s.get("part_reading") or "done")
        self.s["part_reading"] = now
        from meshpipeline.engineer.part_input import READING_SAID
        known = json.dumps(sc.summary())
        if now == "running" or (now == "failed" and was != "failed"):
            return READING_SAID[now].format(known=known, why=str(self.part_reading.get("why") or "unknown")[:200])
        return READING_SAID["landed"].format(known=known) if now == "done" and was != "done" else ""

    async def _run(self, out: TurnOutcome) -> None:
        while True:
            if self.t["phase"] == "done":
                break
            self.t["rounds"] += 1
            await self._take_inbox()
            if self.t["rounds"] > self.caps.rounds and self.t["phase"] != "must_report":
                if self.t["mode"] == "talk":
                    await self._fallback_end(out, "rounds")
                    break
                await self._force_report(out, "rounds")
                continue
            # ONE TOOL LIST FOR EVERY TURN (live run 4): the tools are the front of the prompt the cache keeps, so a
            # list that changed between a talk, a build and a run's message rebuilt everything; what this moment does
            # not allow is refused by _call, with the reason (a must-report turn is held to report the same way)
            tools = TL.every(self.role)
            if any(r is True for r in await WS.run_hooks_async("between_calls", self)):
                # STOPPED BETWEEN CALLS (the chat's Stop, a study's stop): the turn ends cleanly, said in one word
                self.t["stopped_by"] = "stop"
                self._say(out, "Stopped.")
                self.t["phase"] = "done"
                break
            reply = await self._ask_engineer(tools)
            if reply is None:
                await self._fallback_end(out, "the engineer could not be reached")
                break
            self.live.append(assistant_turn(reply))
            if not reply.tool_calls:
                self.t["nudges"] += 1
                if self.t["nudges"] > self.caps.nudges:
                    if self.t["phase"] == "must_report" and reply.assistant_text:
                        await self._deliver(out, reply.assistant_text)
                    else:
                        await self._fallback_end(out, "the engineer stopped using its tools")
                    break
                self.live.append({"role": "user", "content": (
                    "Use your tools: answer with reply, or ask_user to ask." if self.t["mode"] == "talk" else
                    "Use your tools: carry on, ask_user to ask, or report to deliver.")})
                continue
            pictures: list[tuple[str, str]] = []
            ended = False
            for call in reply.tool_calls:
                try:
                    args = json.loads(call.arguments or "{}")
                except json.JSONDecodeError:
                    args = None
                if not isinstance(args, dict):
                    self.live.append(tool_result_turn(call, json.dumps({"refused": "arguments are not JSON"})))
                    continue
                if ended:
                    self.live.append(tool_result_turn(call, json.dumps({"skipped": "the turn already ended"})))
                    continue
                result, pics, terminal = await self._call(call.name, args, out)
                await self._flush(out)
                self.live.append(tool_result_turn(call, json.dumps(result, default=str)))
                pictures += [(result.get("look", ""), p) for p in pics]
                ended = ended or terminal
            if pictures:
                content: list[dict[str, Any]] = [{"type": "text", "text": "Pictures: " + ", ".join(
                    sorted({lid for lid, _ in pictures if lid}))}]
                content += [{"type": "image_url", "image_url": {"url": url}} for _lid, url in pictures]
                self.live.append({"role": "user", "content": content})
                self._trim_pictures()
            if not ended:
                # (a build of the part that ended, a study round, a card that changed while Opus works: said at once)
                news = await self._part_news(between=True)
                if news:
                    self.live.append({"role": "user", "content": news.strip()})
            self.save()
            if ended:
                break

    async def _flush(self, out: TurnOutcome) -> None:
        """Hand every line written since the last flush to on_say (a line that cannot be shown never ends the turn)."""
        while self._said_upto < len(out.messages):
            line = out.messages[self._said_upto]
            self._said_upto += 1
            if self.on_say is None:
                continue
            try:
                await self.on_say(line)
            except Exception:      # noqa: BLE001
                logger.warning("engineer: a line was not shown live", exc_info=True)

    def _keep_phases(self, total_s: float) -> None:
        """WHERE A TALK TURN'S TIME WENT (Areen, 17 Dec), by phase: each model call's wait for its first output, its
        thinking, its writing and the tools it asked for; the pictures kept from the message; the numbers check."""
        from meshpipeline.engineer.ports import keep_row
        try:
            calls = self._live.phases()
            keep_row({"role": "talk_phases", "total_s": round(total_s, 2), "calls": calls,
                      "open_s": round(sum(c["open_s"] for c in calls), 2),
                      "wait_s": round(sum(c["wait_s"] for c in calls), 2),
                      "think_s": round(sum(c["think_s"] for c in calls), 2),
                      "write_s": round(sum(c["write_s"] for c in calls), 2),
                      "tools_s": round(sum(c.get("tools_s", 0.0) for c in calls), 2),
                      "pictures_s": self.t.get("pictures_s"), "check_s": self.t.get("check_s"),
                      "thought_s": self._live.thought_s, "corrected": bool(self.t.get("corrected"))}, self.timings)
        except Exception:      # noqa: BLE001 - a timing line never costs the turn
            logger.info("engineer: the talk phases were not kept", exc_info=True)

    async def _ask_engineer(self, tools: list[dict[str, Any]]) -> ModelRoundResult | None:
        from meshpipeline.contracts import live_reply
        from meshpipeline.engineer.ports import log_call, takes_effort
        effort = str(self.t.get("effort") or "")
        extra = {"effort": effort} if effort and takes_effort(self.engineer) else {}
        for _attempt in range(2):
            t0 = time.monotonic()
            reply = None
            if self._live is not None:
                self._live.asked()
            try:
                with live_reply.watching(self._live):
                    reply = await self.engineer(self.live, tools, **extra)
            except Exception:      # noqa: BLE001 - retried once, then the run ends with the best mesh
                logger.warning("engineer: the model call failed", exc_info=True)
                continue
            finally:
                if self._live is not None:
                    self._live.ended()
                log_call("engineer", effort=effort or "route", rounds=self.t.get("rounds", 0), reply=reply,
                         seconds=time.monotonic() - t0, job_id=str(getattr(self, "job_id", "") or ""),
                         log_to=self.timings)
            if reply.ok:
                # (when the model last read this conversation: past the cache's life a turn may put pictures away)
                self.s["last_model_at"] = time.time()
                return reply
        return None

    def _raise_effort(self, name: str) -> None:
        """THE EFFORT SPLIT, decided by the engineer's own tool choice (no word rules): the first planning, building
        or judging tool that runs raises the rest of the session to the route's own effort (never lowered again: an
        effort change empties the model's prompt cache)."""
        if not self.t.get("effort") or self.t.get("running"):
            return      # (a message during a run is answered read-only from the record: it stays at the talk effort)
        heavy = name in HEAVY_TOOLS or name.startswith("set_") or (name == "report" and self.t.get("mode") != "talk")
        if heavy:
            self.t["effort"] = ""
            self.t["effort_raised_by"] = name
            self.s["effort_raised"] = True

    # ------------------------------------------------------------------------------------------------------ tools
    def doing_words(self, name: str) -> str:
        """What the tool about to run is doing, in plain words for the chat's status line: from the tool's name only,
        never a number it has not measured (the build's own number is the build's name)."""
        if name == "build":
            why = self.t.get("rebuild_why") if self.t.get("builds") else ""
            # (the mesh's number as the user will know it: the next one they are given - every try of this turn is
            # that mesh built again)
            n = len(self._user_meshes()) + 1
            if why:
                # WHY IT BUILDS AGAIN, in the run box (live run 2, 15 Dec: 26 min of "Still designing the mesh")
                return f"Building mesh {n} again: {why}"
            return f"Building mesh {n}…"
        if name.startswith("set_") or name == "remove_commands":
            return "Setting up the mesh…"
        return DOING.get(name, "")

    async def _call(self, name: str, a: dict[str, Any], out: TurnOutcome) -> tuple[dict[str, Any], list[str], bool]:
        handler = getattr(self, f"_t_{name}", None)
        if handler is None:
            entry = WS.registered(name)
            if entry is None:
                return {"refused": f"no tool {name}"}, [], False
            return await self._call_registered(entry, a)
        if self.t["phase"] == "must_report" and name != "report":
            return {"refused": "write the report now (report)"}, [], False
        if self.t.get("running") and name not in TL.RUNNING_NAMES:
            # (a run is going: what it was offered is all it may do - a setting made now would be thrown away)
            return {"refused": "a run is going: nothing can be set or planned now. Look, then answer with reply; "
                               "a change they ask for is kept and taken up after the run ends"}, [], False
        if self.t["mode"] == "talk" and name in ("state_plan", "build", "decide", "report"):
            return {"refused": "before Proceed you talk: answer with reply (the user presses Proceed to build)"}, \
                [], False
        self._raise_effort(name)
        if self.on_tool is not None:
            # (said only for a tool that runs: a refused build never shows "Building mesh 2...")
            try:
                said = self.on_tool(self.doing_words(name))
                if asyncio.iscoroutine(said):
                    await said         # (the run's own status line: the run box - application side is plain)
            except Exception:      # noqa: BLE001 - a status line never stops the work
                logger.info("engineer: a status line was not said", exc_info=True)
        try:
            got = handler(a, out)
            if asyncio.iscoroutine(got):
                got = await got
        except Exception as exc:      # noqa: BLE001 - a tool error goes back to the model, never ends the run
            return {"error": f"{type(exc).__name__}: {exc}"}, [], False
        if isinstance(got, tuple):
            return got
        return got, [], False

    # ------------------------------------------------------------------------------------------------- the workspace
    def _system_text(self, base: str) -> str:
        """The system prompt: the engineer's own, then the workspace packages' fragments for this role (ws_registry),
        after one marker line - a stored prompt's old fragments are replaced by today's."""
        base = str(base or "")
        if WS_PROMPT_MARK in base:
            base = base.split(f"\n\n{WS_PROMPT_MARK}", 1)[0]
        WS.load_all()
        extra = WS.prompt_text(self.role)
        return base + (f"\n\n{WS_PROMPT_MARK}\n{extra}" if extra else "")

    def _lead_waits_for_report(self) -> bool:
        """A study worker about to write its report without having sent its lead report_to_lead (asked once only)."""
        brief = getattr(self, "brief", None)
        if getattr(self, "role", "lead") != "worker" or not (isinstance(brief, dict) and brief.get("study_id")):
            return False
        turn = getattr(self, "t", None) or {}
        if turn.get("reported_to_lead") or turn.get("lead_report_asked"):
            return False
        return WS.registered("report_to_lead") is not None

    async def _call_registered(self, entry: Any, a: dict[str, Any]) -> tuple[dict[str, Any], list[str], bool]:
        """A workspace package's tool (ws_registry): refused when this moment does not allow it, else its handler with
        this session; an error goes back to Opus as one line and never ends the turn."""
        if self.t["phase"] == "must_report" and "report" not in entry.lists:
            return {"refused": "write the report now (report)"}, [], False
        why = WS.allowed(entry, role=self.role, mode=str(self.t.get("mode") or "build"),
                         running=bool(self.t.get("running")))
        if why:
            return {"refused": why}, [], False
        if self.on_tool is not None:
            try:
                said = self.on_tool(self.doing_words(entry.name))
                if asyncio.iscoroutine(said):
                    await said
            except Exception:      # noqa: BLE001 - a status line never stops the work
                logger.info("engineer: a status line was not said", exc_info=True)
        try:
            got = await WS.call(entry, self, a)
        except Exception as exc:      # noqa: BLE001 - a tool error goes back to the model, never ends the run
            logger.warning("engineer: the workspace tool %s failed", entry.name, exc_info=True)
            return {"error": f"{type(exc).__name__}: {exc}"}, [], False
        if isinstance(got, tuple) and len(got) == 2 and isinstance(got[0], dict):
            # (a workspace tool that shows pictures: its result and the pictures as data URLs, as a look tool's)
            return got[0], [str(u) for u in got[1] or [] if str(u).startswith("data:image/")], False
        return (got if isinstance(got, dict) else {"result": got}), [], False

    async def _after_build(self, bid: str) -> None:
        """The workspace's after_build hook: this build's session.json entry, with its id and the job it ran in."""
        rec = self.s["builds"].get(bid) or {}
        await WS.run_hooks_async("after_build", self, {**rec, "id": bid,
                                                       "job_id": str(getattr(self, "job_id", "") or "")})

    def _job_words(self) -> str:
        """The route's line for what kind of job this is (a CFD route inside a part says so), "" when it has none."""
        try:
            route = self._route()
            return str(route.job_words()) if hasattr(route, "job_words") else ""
        except Exception:  # noqa: BLE001 - a line of the header, never a reason to stop
            return ""

    def _named(self) -> list[dict[str, Any]]:
        """The route's named walls and openings (a CFD route that has them), [] otherwise or when it cannot say."""
        try:
            route = self._route()
            return list(route.named()) if hasattr(route, "named") else []
        except Exception:  # noqa: BLE001 - the names are a fact to show, never a reason to stop
            return []

    # LOOK -------------------------------------------------------------------------------------------------------
    def _t_look_parts(self, a, out):
        basis = self._basis(a.get("camera"))
        got = {"look": self._look_id("look_parts", a), "view": basis["source"],
               "parts": self._ensure_scene().parts(basis)}
        named = self._named()
        if named:
            got["named"] = named
        return got

    def _t_look_faces_edges(self, a, out):
        basis = self._basis(a.get("camera"))
        got = self._ensure_scene().faces_edges(a.get("of"), a.get("near"), basis, a.get("want") or "both",
                                               int(a.get("limit") or 80))
        return {"look": self._look_id("look_faces_edges", a), "view": basis["source"], **got}

    def _t_look_picture(self, a, out):
        basis = self._basis(a.get("camera"))
        mesh = None
        bid = None
        if (a.get("show") or "part") == "mesh":
            bid, mesh = self._mesh(a.get("build"), asked=True)
            if mesh is None:
                return {"refused": "no built mesh to show yet"}
        cut = a.get("section") if isinstance(a.get("section"), dict) else None
        if cut is not None:
            if mesh is None:
                return {"refused": "a section cuts a built mesh: ask with show 'mesh'"}
            cutter = self._cutter(bid)
            if cutter is not None:
                # a flow mesh: the cells cut by the plane, straight on (cfd_cut)
                img, info = drawn(cutter, cut)
                png = PIC.png(img)
                lid = self._look_id("look_picture", a)
                (self.dir / "pictures").mkdir(exist_ok=True)
                (self.dir / "pictures" / f"{lid}.png").write_bytes(png)
                return {"look": lid, "build": bid, **info}, [PIC.data_url(png)], False
            vol = self._volume(bid)
            if not vol or not vol.get("cells"):
                return {"refused": "this build's elements could not be read for a section"}
            png, info = drawn(PIC.section, self._ensure_scene(), vol["points"], vol["cells"],
                              axis=cut.get("axis") or "x", at_mm=cut.get("at_mm"), keep=cut.get("keep") or "below",
                              basis=basis if a.get("camera") else None)
            lid = self._look_id("look_picture", a)
            (self.dir / "pictures").mkdir(exist_ok=True)
            (self.dir / "pictures" / f"{lid}.png").write_bytes(png)
            return {"look": lid, "build": bid, **info}, [PIC.data_url(png)], False
        png, info = drawn(PIC.render, self._ensure_scene(), basis, mesh=mesh, highlight=a.get("highlight"),
                          label=a.get("label") or "parts")
        lid = self._look_id("look_picture", a)
        (self.dir / "pictures").mkdir(exist_ok=True)
        (self.dir / "pictures" / f"{lid}.png").write_bytes(png)
        return {"look": lid, "build": bid, **info}, [PIC.data_url(png)], False

    def _t_look_mesh_sizes(self, a, out):
        bid, mesh = self._mesh(a.get("build"), asked=True)
        if mesh is None:
            return {"refused": "no built mesh to measure yet"}
        res: dict[str, Any] = {"look": self._look_id("look_mesh_sizes", a), "build": bid,
                               "summary": mesh.summary()}
        if a.get("where"):
            res["sizes"] = [{"where": w, **mesh.size_of(w)} for w in a["where"]]
        if a.get("points"):
            res["at_points"] = mesh.at_points(a["points"])
        return res

    def _t_look_plan(self, a, out):
        builds = []
        for bid in self.t.get("builds") or []:
            b = self.s["builds"][bid]
            builds.append({"build": bid, "ok": b.get("ok"), "elements": b.get("elements"), "seconds": b.get("seconds"),
                           "lines": b.get("measured"), "misses": b.get("scores")})
        return {"look": self._look_id("look_plan", a), "engine": self.s["engine"], "commands": self.s["controls"],
                "acceptance": self.t.get("lines"), "locked": bool(self.t.get("locked")), "builds": builds,
                "best": self.t.get("best"), "delivered_before": self.s.get("delivered"),
                "seconds_this_turn": round(self._elapsed(), 1),
                "rebuilds_left": self.caps.rebuilds - self.t["rebuilds"],
                "checker_sendbacks_left": self.caps.checker_sendbacks - self.t["sendbacks"]}

    def _t_look_engines(self, a, out):
        rows = []
        for e in CAT.describe(self.purpose):
            row = {**e, "connected": e["engine"] in self.routes or e["engine"] == "shell"}
            route = self.routes.get(e["engine"])
            if route is not None and hasattr(route, "defaults"):
                # WHAT IT DOES WITH ANYTHING LEFT UNSET (the audit, 16 Dec): known before deciding, never a hidden rule
                try:
                    row["defaults_when_unset"] = route.defaults(self._ensure_scene())
                except Exception:      # noqa: BLE001 - the row stands without them
                    logger.info("engineer: the defaults of %s could not be read", e["engine"], exc_info=True)
            rows.append(row)
        return {"look": self._look_id("look_engines", a), "now": self.s["engine"], "engines": rows}

    def _placed(self, row: dict[str, Any]) -> dict[str, Any]:
        """A worst element with WHAT it touches (or the face nearest it, inside the part): the CAD face's or edge's kind
        and size, from the part. Its place is said from this - "at the slot end on the base (F15, a 1.5 mm radius
        cylinder)" - never named from a picture or a guess (live run 1, 15 Dec: "a screw hole on the base" for an
        element at a slot end)."""
        refs = [t for t in row.get("touches") or [] if t[:1] in ("F", "E")]
        if not refs and (row.get("inside") or {}).get("nearest_face"):
            refs = [row["inside"]["nearest_face"]]
        try:
            what = self._ensure_scene().what(refs)
        except Exception:      # noqa: BLE001 - the row stands without it
            what = []
        return {**row, "touches_what": what} if what else dict(row)

    def _t_look_bad_elements(self, a, out):
        bid, mesh = self._mesh(a.get("build"), asked=True)
        if mesh is None:
            return {"refused": "no built mesh to look at yet"}
        bad = mesh.facts.get("bad_elements") or {}
        rows = [self._placed(r) for r in list(bad.get("worst") or [])[:max(1, int(a.get("count") or 20))]]
        lid = self._look_id("look_bad_elements", a)
        spots = self._spots(rows)
        pics: list[str] = []
        shown = []
        (self.dir / "pictures").mkdir(exist_ok=True)
        for k, spot in enumerate(spots[:max(0, int(a.get("closeups") if a.get("closeups") is not None else 3))]):
            png, info = drawn(PIC.closeup, self._ensure_scene(), mesh, spot["at_mm"], radius_mm=spot["radius_mm"],
                              label=[t for t in spot["touches"] if t[:1] in ("F", "E")], elements=spot.get("elements"))
            (self.dir / "pictures" / f"{lid}_{k + 1}.png").write_bytes(png)
            pics.append(PIC.data_url(png))
            shown.append({"picture": k + 1, "spot": k + 1, **info})
        return {"look": lid, "build": bid, "floor": bad.get("floor"), "under_floor": bad.get("under_floor"),
                "elements": rows, "spots": spots, "closeups": shown}, pics, False

    def bad_spots(self, bid: str) -> dict[str, Any]:
        """EVERY BAD SPOT ONE BUILD'S MEASURES FOUND, for the record a study worker hands its lead: the spot list the
        engineer's views are drawn from (S1, S2 ...) and every bad element measured, in clusters with what each
        touches; with the floor and how many are under it. {} when the build has no mesh."""
        _b, mesh = self._mesh(bid)
        if mesh is None:
            return {}
        bad = mesh.facts.get("bad_elements") or {}
        return {"spots": self._candidates(bid, mesh),
                "clusters": self._spots([self._placed(r) for r in list(bad.get("worst") or [])]),
                "floor": bad.get("floor"), "under_floor": bad.get("under_floor")}

    @staticmethod
    def _spots(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The bad elements in clusters (elements within about three of their sizes of each other), worst first."""
        return PS.cluster(rows)

    # LOOKING AT A BUILT MESH (Areen, 16 Dec: whole views of a real mesh are mostly grey, so close-ups are what count;
    # nothing is a fixed shot list - code lists the bad spots it measured, the model chooses what to look at) --------
    def _candidates(self, bid: str, mesh: MeshFacts | None = None) -> list[dict[str, Any]]:
        """The bad spots one build's measured facts point at (S1, S2 ...); [] when there is no mesh."""
        if mesh is None:
            _b, mesh = self._mesh(bid)
        if mesh is None:
            return []
        try:
            return PS.spots(self._ensure_scene(), mesh, self.t.get("lines") or [],
                            (self.s["builds"].get(bid) or {}).get("measured") or {},
                            fea="cfd" not in str(self.purpose).lower())
        except Exception:      # noqa: BLE001 - a list less; the build's numbers stand
            logger.info("engineer: no spot list for %s", bid, exc_info=True)
            return []

    def _draw_views(self, bid: str, show: list[Any], tag: str) -> tuple[list[str], dict[str, Any]]:
        """The views asked for on one build, drawn as one numbered sheet: ([data URL], {views, not_found})."""
        _b, mesh = self._mesh(bid)
        if mesh is None:
            return [], {"refused": "no built mesh to look at"}
        sc = self._ensure_scene()
        items, unknown = PS.resolve(sc, mesh, list(show or []), self._candidates(bid, mesh), self.t.get("camera"))
        if not items:
            return [], {"refused": "nothing to show: give spot ids (S1 ...), faces or edges, points, or whole views",
                        **({"not_found": unknown} if unknown else {})}
        sheet, captions, singles = drawn(PS.draw, sc, mesh, items, cut=self._cutter(bid))
        (self.dir / "pictures").mkdir(exist_ok=True)
        (self.dir / "pictures" / f"{tag}.png").write_bytes(sheet)
        for k, one in enumerate(singles, start=1):
            (self.dir / "pictures" / f"{tag}_{k}.png").write_bytes(one)
        return [PIC.data_url(sheet)], {"views": captions, **({"not_found": unknown} if unknown else {})}

    def _t_look_views(self, a, out):
        bid, mesh = self._mesh(a.get("build"), asked=True)
        if mesh is None:
            return {"refused": "no built mesh to look at yet"}
        lid = self._look_id("look_views", a)
        pics, got = self._draw_views(bid, a.get("show") or [], lid)
        if not pics:
            return got
        self.t.setdefault("looked", []).append(bid)
        return {"look": lid, "build": bid, **got,
                "how_to_read": "one sheet of numbered views in the order you asked; each close-up has its own "
                               "colour scale (deep blue finest, yellow coarsest)"}, pics, False

    def _volume_vs_cad(self, facts: dict[str, Any]) -> None:
        """The mesh's volume against the CAD's, put on the mesh's facts (the `volume_off` line reads it): a coarse mesh
        of a thin blade or a small radius fills more or less than the part does (Areen's propeller, 15 Dec: the
        delivery check found 12.1% more volume, and only the run end said so, in fluid words)."""
        v = facts.get("volume")
        if not isinstance(v, dict) or not v.get("mesh_mm3"):
            return
        try:
            cad = sum(float(p.get("volume_mm3") or 0.0) for p in self._ensure_scene().facts.get("parts") or [])
        except Exception:  # noqa: BLE001 - no part facts: the mesh's own volume stands alone
            return
        if cad > 0:
            v.update(cad_mm3=round(cad, 4), off_pct=round(100.0 * (float(v["mesh_mm3"]) - cad) / cad, 2),
                     meaning="the mesh's volume against the CAD part's (+ more, - less)")

    def _gap_vs_cad(self, mesh: MeshFacts) -> None:
        """How far the mesh's boundary sits from the CAD surface, in mm (engineer/cad_gap), put on the mesh's facts and
        kept in its facts file: the volume says only how much more or less the mesh holds, never where or by how much
        at one place (integration, 19 Dec: Opus never got the gap to the CAD)."""
        try:
            # the user's tolerance on the gap (a checklist line) is the bar; else a share of the element there
            lines = (getattr(self, "t", None) or {}).get("lines") or []
            gap = GAP.measure(self._ensure_scene(), mesh, ACC.gap_tolerance(lines))
        except Exception:  # noqa: BLE001 - a number less; the build's other numbers stand
            logger.info("engineer: no gap to the CAD measured", exc_info=True)
            return
        if not gap:
            return
        mesh.facts["gap_to_cad"] = gap
        try:
            GAP.keep(mesh.path, gap)
        except OSError:
            logger.info("engineer: the gap was not kept in the facts file", exc_info=True)

    def _numbers(self, mesh: MeshFacts) -> dict[str, Any]:
        """A built mesh's measured numbers as the record keeps them: count, kinds, order, sizes, quality, the worst
        elements with where they are, growth."""
        f = mesh.facts
        bad = f.get("bad_elements") or {}
        return {"elements": f.get("elements"), "nodes": f.get("nodes"), "kinds": f.get("kinds"),
                "order": f.get("order"), "size_mm": dict(mesh.summary().get("size_everywhere_mm") or {}),
                "parts": {k: {x: v.get(x) for x in ("median", "min", "max", "count")} for k, v in
                          (f.get("parts") or {}).items()},
                "quality": f.get("quality"), "growth": f.get("growth"), "volume": f.get("volume"),
                # how far the boundary sits from the CAD, mm: largest, 95th percentile, where (engineer/cad_gap)
                **({"gap_to_cad": GAP.brief(f["gap_to_cad"])} if f.get("gap_to_cad") else {}),
                "under_floor": bad.get("under_floor"), "floor": bad.get("floor"),
                "worst_elements": [self._placed(r) for r in list(bad.get("worst") or [])[:5]],
                **({"layer_groups": f["layer_groups"]} if f.get("layer_groups") else {}),
                # an assembly: every pair of parts that meets, how it is joined, the joints and the open-joint check
                **({"joints": f["joints"]} if f.get("joints") else {})}

    def _t_look_record(self, a, out):
        want = set(a.get("builds") or [])
        builds = []
        users = self._user_meshes()
        for bid, b in self.s["builds"].items():
            row = {"build": bid, "turn": b.get("turn"), "ok": b.get("ok"), "elements": b.get("elements"),
                   "engine": b.get("engine"), "settings": b.get("controls"), "note": b.get("note"),
                   "delivered": bid in users,
                   # what the user calls it: the n-th mesh they were given (a try never delivered they never saw)
                   "user_mesh": users.get(bid)}
            n = b.get("numbers") or {}
            row.update({"size_mm": n.get("size_mm"), "worst_shape": (n.get("quality") or {}).get("min"),
                        "under_floor": n.get("under_floor"), "growth_max": (n.get("growth") or {}).get("max")}
                       if bid not in want else {"numbers": n, "measured": b.get("measured"), "review": b.get("review")})
            builds.append(row)
        turns = [{"turn": i, "mode": t.get("mode", "build"), "words": t.get("words"), "plan_said": t.get("echo"),
                  "checklist": t.get("lines"), "builds": t.get("builds"), "best": t.get("best"),
                  "delivered": t.get("delivered"), "decisions": t.get("decisions"),
                  "reviews": [{k: c.get(k) for k in ("build", "verdicts", "broken", "summary", "final_check")}
                              for c in t.get("checks") or []], "unmet": t.get("unmet")}
                 for i, t in enumerate(self.s["turns"])]
        return {"look": self._look_id("look_record", a), "chat": self.s["chat"], "builds": builds, "turns": turns,
                "delivered_now": self.s.get("delivered"), "commands_now": self.s["controls"],
                "engine_now": self.s["engine"]}

    # ACT --------------------------------------------------------------------------------------------------------
    def _checker(self) -> Checker:
        sc = self._ensure_scene()
        return Checker(sc.exists, sc.diag, self.s["said"], set(self.s["looks"]), CAT.ENGINES)

    def _add(self, control: dict[str, Any]) -> dict[str, Any]:
        if self.s.get("engine") == "shell" and control.get("op") != "engine":
            # (clean-out E11, 18 Dec: a shell build dropped every set_* command without a word)
            return {"refused": "the shell route takes the job from the user's words and runs its own tools; set_* "
                               "commands are not used on it. Put what matters in the plan you state, or choose "
                               "another engine first"}
        problems, warnings = self._checker().review(control)
        if problems:
            return {"refused": problems}
        control = {"id": f"C{self.s['next_control']}", **control}
        self.s["next_control"] += 1
        self.s["controls"].append(control)
        self.t["warnings"] += warnings
        got = {"set": control["id"], "warnings": warnings, "commands_now": len(self.s["controls"])}
        expect = self._measured_expect()
        if expect:
            got["expect_elements_now"] = expect      # (the count these commands ask for: say this one)
        return got

    def _measured_expect(self) -> list[int] | None:
        """THE EXPECTED COUNT FROM THE PART AND THE SIZES (live walk, 19 Dec: Opus's own guesses undershot twice): the
        elements the commands as they stand ask for, from the part's measured volume and faces, its scale set by a
        mesh of this part already built (engineer/count_estimate). None off the tetrahedral route or with no facts."""
        if self.s.get("engine") != "gmsh":
            return None
        from meshpipeline.engineer import count_estimate as CE
        try:
            facts = self._ensure_scene().facts
        except Exception:  # noqa: BLE001 - no part facts yet: the engineer's own estimate stands
            return None
        builds = self.s.get("builds") or {}
        measured = [(int(b["elements"]), list(b.get("controls") or [])) for b in builds.values()
                    if isinstance(b, dict) and b.get("ok") and isinstance(b.get("elements"), int | float)
                    and b.get("elements") and b.get("engine") in (None, "gmsh")]
        return CE.expected(facts, self.s.get("controls") or [], measured)

    def _t_set_size(self, a, out):
        return self._add({"op": "size", "where": a.get("where"), "size_mm": a.get("size_mm"),
                          "sources": a.get("sources")})

    def _t_set_graded_size(self, a, out):
        c = {"op": "graded_size", "from": a.get("from"), "near_mm": a.get("near_mm"), "far_mm": a.get("far_mm"),
             "over_mm": a.get("over_mm"), "sources": a.get("sources")}
        if a.get("within"):
            c["within"] = a["within"]
        return self._add(c)

    async def _t_set_unit(self, a, out):
        # THE USER'S UNIT (17 Dec): recorded where every reader reads it (application/engineer_part.unit_changer), and
        # the part read again in it - the scene and the route are the new reading's from here on
        name = self.s.get("engine")
        route = self._route()
        change = getattr(route, "unit_change", None)
        if change is None:
            return {"refused": "the unit can't be changed here; between runs, call set_unit in the chat"}
        got = dict(await asyncio.to_thread(change, str(a.get("unit") or "")))
        new = got.pop("route", None)
        if got.get("part_reading"):
            # (the part is read again in the new unit in the background: this turn goes on from what is known)
            self.part_reading = dict(got["part_reading"])
            self.t["part_reading"] = dict(self.part_reading)
            self.s["part_reading"] = str(self.part_reading.get("state") or "done")
        if new is not None:
            self.routes[name if name in self.routes else next(iter(self.routes))] = new
            self.scene = None
            got["part"] = self._ensure_scene().summary()
        return got

    def _t_set_expression_size(self, a, out):
        c = {"op": "expression_size", "expression": a.get("expression"), "sources": a.get("sources")}
        if a.get("within"):
            c["within"] = a["within"]
        return self._add(c)

    def _t_set_automatic_refinement(self, a, out):
        c = {"op": "auto_refinement", "on": a.get("on"), "where": a.get("where") or ["all"],
             "sources": a.get("sources") or {}}
        for key in ("points_per_circle", "elements_through_thickness", "what"):
            if a.get(key) is not None:
                c[key] = a[key]
        return self._add(c)

    def _t_set_layers(self, a, out):
        c = {"op": "layers", "where": a.get("where"), "count": a.get("count"), "sources": a.get("sources") or {}}
        for key in ("first_mm", "growth", "total_mm", "builder"):
            if a.get(key) is not None:
                c[key] = a[key]
        return self._add(c)

    def _t_set_growth(self, a, out):
        return self._add({"op": "growth", "rate": a.get("rate"), "sources": a.get("sources")})

    def _t_set_elements(self, a, out):
        c = {"op": "elements", "kind": a.get("kind")}
        if a.get("order") is not None:
            c["order"] = a["order"]
        return self._add(c)

    def _t_set_flow(self, a, out):
        return self._add({"op": "flow", "direction": a.get("direction"), "sources": a.get("sources")})

    def _t_set_optimise(self, a, out):
        c = {"op": "optimise", "method": a.get("method")}
        if a.get("passes") is not None:
            c["passes"] = a["passes"]
        return self._add(c)

    def _t_rework_region(self, a, out):
        base = str(a.get("base") or "")
        if base not in self.s["builds"]:
            return {"refused": f"there is no build {base!r} (look_builds lists them)"}
        c: dict[str, Any] = {"op": "rework", "base": base, "tool": a.get("tool"), "where": a.get("where") or {}}
        if a.get("args"):
            c["args"] = dict(a["args"])
        return self._add(c)

    def _t_set_small_features(self, a, out):
        c: dict[str, Any] = {"op": "small_features", "merge": a.get("merge", True), "size": a.get("size", True)}
        if isinstance(a.get("width_mm"), int | float) and float(a["width_mm"]) > 0:
            c["width_mm"] = float(a["width_mm"])
        return self._add(c)

    def _t_set_structured(self, a, out):
        c: dict[str, Any] = {"op": "structured"}
        for key in ("faces", "parts"):
            if a.get(key):
                c[key] = list(a[key])
        return self._add(c)

    def _t_set_exports(self, a, out):
        return self._add({"op": "exports", "formats": [str(f).lower() for f in a.get("formats") or []]})

    def _t_set_group(self, a, out):
        c = {"op": "group", "name": a.get("name")}
        for key in ("faces", "parts"):
            if a.get(key):
                c[key] = list(a[key])
        return self._add(c)

    def _t_set_joints(self, a, out):
        c: dict[str, Any] = {"op": "joints", "how": a.get("how")}
        if a.get("pairs"):
            c["pairs"] = [[str(r) for r in pr] if isinstance(pr, (list, tuple)) else pr for pr in a["pairs"]]
        if a.get("gap_mm") is not None:
            c["gap_mm"] = a.get("gap_mm")
            c["sources"] = a.get("sources") or {}
        return self._add(c)

    def _t_set_volume_mesher(self, a, out):
        return self._add({"op": "volume_mesher", "algorithm": a.get("algorithm")})

    def _t_set_mesh_faces_as_one(self, a, out):
        folded = self._folded(list(a.get("faces") or []))
        if folded:
            return {"refused": folded}
        return self._add({"op": "mesh_faces_as_one", "faces": a.get("faces")})

    #: two faces whose outward directions differ by more than this face opposite ways (a blade's two sides)
    FOLD_DEG = 120.0

    def _folded(self, faces: list[str]) -> str:
        """Why a group cannot be meshed as one, or "". gmsh meshes the group by flattening it onto one plane: a
        group whose faces face opposite ways (a blade's top and bottom with its tip end) does not flatten, and on
        the live propeller (15 Dec) that made gmsh's fallback crash the build (exit -11) after 293 s; the same
        commands crash it in the lab. Checked here, before any build."""
        import math
        try:
            rows = {f["id"]: f for f in (self._ensure_scene().facts.get("faces") or [])}
        except Exception:      # noqa: BLE001 - no scene yet: the build says what gmsh does
            return ""
        normals = [(f, rows[f].get("outward_normal")) for f in faces if f in rows and rows[f].get("outward_normal")]
        for i, (fa, na) in enumerate(normals):
            for fb, nb in normals[i + 1:]:
                dot = max(-1.0, min(1.0, sum(float(x) * float(y) for x, y in zip(na, nb, strict=False))))
                deg = math.degrees(math.acos(dot))
                if deg > self.FOLD_DEG:
                    return (f"{fa} and {fb} face opposite ways ({deg:.0f} degrees apart), so the group folds over "
                            "and gmsh cannot flatten it to mesh it as one - on a blade tip that crashes the mesher. "
                            "Group a sliver face with ONE neighbour on the same side, or size the sliver instead "
                            "(set_size on it)")
        return ""

    def _t_set_domain(self, a, out):
        c = {"op": "domain", "sources": a.get("sources") or {}, "unit": a.get("unit") or "mm"}
        for key in (*CTL.DOMAIN_SIDES, "far_cell_mm", "split_box"):
            if a.get(key) is not None:
                c[key] = a[key]
        return self._add(c)

    def _t_set_ground(self, a, out):
        return self._add({"op": "ground", "up": a.get("up"), "on": a.get("on", True),
                          "sources": a.get("sources") or {}})

    def _t_look_y_plus(self, a, out):
        from meshpipeline.engines import cfd_requirements as CR
        physics = {"velocity_ms": a.get("speed_m_s"), "nu_m2s": a.get("nu_m2_s"), "fluid": a.get("fluid"),
                   "flow": a.get("flow") or "external"}
        try:
            h, missing, how = CR.y_plus_height(float(a.get("y_plus") or 0), physics,
                                               length_m=float(a.get("length_mm") or 0) * 1e-3,
                                               length_from="the length you gave")
        except (TypeError, ValueError) as exc:
            return {"refused": f"the estimate could not be worked out: {exc}"}
        if h is None:
            return {"refused": "missing for the estimate: " + ", ".join(missing)}
        return {"look": self._look_id("look_y_plus", a), "y_plus": a.get("y_plus"),
                "first_layer_mm": round(h * 1e3, 6), "reynolds": how.get("reynolds"),
                "friction": how.get("friction"), "laminar": how.get("laminar"),
                "measured_at": "the first cell's centre" if how.get("at_centre") else "the first cell's full height",
                "how": f"{'smooth pipe' if physics['flow'] == 'internal' else 'flat plate'} friction at Re "
                       f"{how.get('reynolds'):g} on {a.get('length_mm'):g} mm"}

    def _t_set_quality_limits(self, a, out):
        c = {"op": "quality_limits", "sources": a.get("sources")}
        for key in QUALITY_LIMITS:
            if a.get(key) is not None:
                c[key] = a[key]
        return self._add(c)

    def _t_set_count_target(self, a, out):
        return self._add({"op": "count_target", "elements": a.get("elements"), "sources": a.get("sources")})

    def _t_set_engine(self, a, out):
        name = str(a.get("engine") or "")
        # CONSENT IS YOURS TO READ (the audit, 16 Dec): no word list decides whether the user agreed to what you
        # proposed - the proposal is given back with the choice, and you judge their reply
        proposed = self.t.get("proposed_engine")
        routes = set(self.routes) | {"shell"}
        ok, why = CAT.check_choice(name, self.purpose, routes)
        if not ok:
            return {"refused": why}
        self.s["engine"] = name
        self.s["engine_as_asked"] = bool(a.get("as_asked"))
        self.s["proposed_engine"] = None
        self.t["engine_meaning"] = str(a.get("meaning") or "")
        out_ = {"engine": name, "plan_line": CAT.line(name, bool(a.get("as_asked")))}
        dropped = _not_for_shell(self.s["controls"]) if name == "shell" else []
        if dropped:
            out_["commands_not_used"] = (f"the shell route takes the user's words, not commands: {', '.join(dropped)} "
                                         "will not be used; put what matters in the plan you state")
        if proposed and proposed != name:
            out_["you_proposed"] = (f"{proposed}, last turn - if the user's reply agreed to that, it is {proposed} "
                                    "they agreed to")
        return out_

    def _t_remove_commands(self, a, out):
        ids = set(a.get("ids") or [])
        before = len(self.s["controls"])
        self.s["controls"] = [c for c in self.s["controls"] if c["id"] not in ids]
        return {"removed": before - len(self.s["controls"]), "commands_now": len(self.s["controls"])}

    # FLOW -------------------------------------------------------------------------------------------------------
    def _t_state_plan(self, a, out):
        lines = a.get("acceptance") or []
        if not isinstance(lines, list) or not lines:
            return {"refused": "give the acceptance list: one line per thing asked, plus the quality limits"}
        sc = self._ensure_scene()
        ids = [str(ln.get("id") or "") for ln in lines if isinstance(ln, dict)]
        if len(ids) != len(lines) or len(set(ids)) != len(ids) or "" in ids:
            return {"refused": "every acceptance line needs its own id"}
        problems = [p for ln in lines for p in [ACC.check_line(ln, sc.exists)] if p]
        if problems:
            return {"refused": problems}
        if self.t["locked"]:
            if ACC.digest(lines) != self.t["locked"]:
                return {"refused": "the bar is locked for this turn (it was set before the first build); nobody "
                                   "changes it after seeing a result"}
            return {"said": False, "note": "the plan was already said and the bar is locked; carry on"}
        message = str(a.get("message") or "").strip()
        if not message:
            return {"refused": "write the one short message the user reads"}
        own = _expect(a)
        expect = self._measured_expect() or own
        refused, message = self._checked(message, "plan", extra=[lines, own, expect],
                                         instead=lambda: "Plan: " + "; ".join(str(ln.get("says") or "")
                                                                             for ln in lines if ln.get("says")) + ".")
        if refused:
            return refused
        self._keep_expect(expect)
        # THE PRODUCT'S QUALITY FLOOR IS ON EVERY CHECKLIST: the same floor the final code check holds the mesh to
        lines = with_floor(lines, self._floor_lines())
        self.t["echo"] = message
        self.t["lines"] = lines
        self._say(out, message)
        return {"said": True, "checklist": [{"id": ln["id"], "says": ln.get("says")} for ln in lines],
                "next": "set any commands still missing, then build"}

    def _floor_lines(self) -> list[dict[str, Any]]:
        route = self._route()
        got = getattr(route, "floor_lines", None) if route is not None else None
        return [dict(ln, kind="quality", product_floor=True) for ln in (got() if callable(got) else [])]

    # NUMBERS ARE TRUE ---------------------------------------------------------------------------------------------
    def _part_sizes(self) -> list[float]:
        """The part's facts a person would quote: how many parts, faces and edges, the part's size (its extents and
        diagonal, each part's extents), wall thicknesses, and radii and diameters. Never coordinates, boxes or areas:
        a made-up size must not pass because some face happens to have that number somewhere."""
        f = self._ensure_scene().facts

        def extents(b: Any) -> list[float]:
            b = list(b or [])
            return [abs(float(b[i + 3]) - float(b[i])) for i in range(3)] if len(b) == 6 else []

        out = [float(len(f.get(k) or [])) for k in ("parts", "faces", "edges")]
        out += [float(f.get("diag_mm") or 0.0), *extents(f.get("box_mm"))]
        for p in f.get("parts") or []:
            out += extents(p.get("box_mm"))
        for row in [*(f.get("faces") or []), *(f.get("edges") or [])]:
            r = row.get("radius_mm")
            if isinstance(r, int | float) and r > 0:
                out += [float(r), 2.0 * float(r)]
            t = row.get("thickness_mm")
            if isinstance(t, int | float) and t > 0:
                out.append(float(t))
        return out

    def _delivered_ids(self) -> list[str]:
        """Every mesh the user was given in this job, oldest first."""
        ids = [tt.get("delivered") for tt in self.s["turns"]] + [self.s.get("delivered"), self.t.get("delivered")]
        return list(dict.fromkeys(str(i) for i in ids if i and i in self.s["builds"]))

    async def _part_news(self, *, between: bool = False) -> str:
        """THE PART'S FACTS, AS SOON AS EACH EXISTS (Areen's rule: Opus sees everything the moment it exists): every
        workspace package's turn_facts items - the part's builds as the Builds list holds them (single meshes and study
        workers alike), its studies and their rounds, the card, the check list - each said the first time it exists
        and again when it changes; the record keeps what was said (s["facts_said"]). Every build's #number and count
        is kept for this turn's checks (part_builds, part_counts). "" when nothing is new.
        EVERY ROUND STAYS SAID (fam-modes' block family, 19 Dec: round 1's 2,104 / 3,828 / 6,712 quoted after round 2):
        every number the part's facts ever showed, every build # and every count, stays in the record (s["facts_seen"])
        when its build is rebuilt in place or replaced and leaves the Builds list - the check never forgets a figure
        Opus was shown, whatever the conversation keeps."""
        said = self.s.setdefault("facts_said", {})
        seen = self.s.setdefault("facts_seen", {})
        known = set(seen.get("numbers") or [])
        had = {str(k): list(v) for k, v in (seen.get("counts") or {}).items()}
        lines: list[str] = []
        numbers: list[int] = []
        counts: list[float] = []
        sizes: dict[int, dict[str, float | None]] = {}
        for got in await WS.run_hooks_async("turn_facts", self):
            for item in got if isinstance(got, list) else []:
                if not isinstance(item, dict) or not item.get("key"):
                    continue
                n = item.get("build")
                if isinstance(n, int) and not isinstance(n, bool):
                    numbers.append(n)
                    c = item.get("count")
                    if isinstance(c, int | float) and not isinstance(c, bool) and c > 0:
                        counts.append(float(c))
                        if float(c) not in had.setdefault(str(n), []):
                            had[str(n)].append(float(c))
                    if isinstance(item.get("sizes"), dict):
                        sizes[n] = {k: item["sizes"].get(k) for k in ("size_min", "size_max")}
                text = str(item.get("text") or "").strip()
                known.update(float(v) for v in NUM.values(text))
                mark = hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]
                if text and said.get(str(item["key"])) != mark:
                    said[str(item["key"])] = mark
                    lines.append(text)
        ever = sorted({int(k) for k in had} | set(seen.get("builds") or []) | set(numbers))
        seen.update(numbers=sorted(known), builds=ever, counts=had)
        self.t["part_builds"] = ever
        # (each build's counts, newest build first: now and every count it ever had)
        self.t["part_counts"] = [c for k in sorted(had, key=int, reverse=True) for c in had[k]] or counts
        self.t["part_sizes"] = sizes
        if not lines:
            return ""
        head = ("THE PART'S FACTS, new or changed while you worked" if between else
                "THE PART'S FACTS, new or changed since you last read them")
        return (f"\n{head} (the Builds list numbers each build #n; every number here is measured or set, and you may "
                "say it):\n" + "\n".join(lines))

    def _given(self) -> tuple[set[float], set[float]]:
        """THE NUMBERS OPUS WAS GIVEN in this conversation: (the part's, this job's own). The part's: every input the
        code wrote (each turn's text - the user's words, the part's facts, a study's round, the card - and the notes
        between calls) and every workspace tool's result (look_builds, look_build, look_study ...). This job's own: the
        engineer's own tools' results (look_record, look_mesh_sizes ...). Never the system prompt, Opus's own words
        (OWN_WORDS) or a refusal (NOT_DATA)."""
        c = self._given_cache
        if c is None or c["of"] is not self.live or c["upto"] > len(self.live):
            c = self._given_cache = {"of": self.live, "upto": 0, "part": set(), "own": set()}
        for m in self.live[c["upto"]:]:
            role = m.get("role")
            if role == "user":
                body = m.get("content")
                texts = [body] if isinstance(body, str) else [
                    p.get("text") for p in body or [] if isinstance(p, dict) and p.get("type") == "text"]
                for words in texts:
                    c["part"].update(v for _raw, v, _tol in NUM.numbers_in(str(words or "")))
            elif role == "tool":
                name = str(m.get("name") or "")
                if name in OWN_WORDS:
                    continue
                raw = m.get("content")
                try:
                    got = json.loads(raw) if isinstance(raw, str) else raw
                except (TypeError, ValueError):
                    got = raw
                if isinstance(got, dict) and any(k in got for k in NOT_DATA):
                    continue
                (c["part"] if WS.registered(name) is not None else c["own"]).update(NUM.values(got))
        c["upto"] = len(self.live)
        return c["part"], c["own"]

    def _allowed_numbers(self, kind: str, extra: Any = None) -> list[float]:
        """The numbers a message may say: the user's words, the part's sizes, this turn's settings and checklist,
        and measured meshes - the meshes the user was given (and, while this turn builds, its own tries); for a
        report only the delivered mesh and the one before it of this job's own (another try's numbers are never the
        delivered mesh's). And every number Opus was given (_given): the part's facts - every build of the part, a
        study's rounds, the card, the check list - and every workspace tool's result, in any message; this job's own
        tools' results in a reply. Ratios and % changes between any two of the part's builds' counts too."""
        vals: list[float] = []
        part, own = self._given()
        vals += list(part)
        vals += [float(v) for v in (self.s.get("facts_seen") or {}).get("numbers") or []]
        if kind != "report":
            vals += list(own)
        for words in self.s["said"]:
            vals += list(NUM.values(words))
        vals += self._part_sizes()
        vals += list(NUM.values(self.s["controls"]))
        vals += list(NUM.values(self.t.get("lines") or []))
        vals += list(NUM.values(extra))
        if kind != "report":
            # the engineer's own stated estimate, kept as an estimate: it may say it again as one before the build
            vals += list(NUM.values(self.s.get("expect_elements")))
        builds = self.s["builds"]
        if kind == "report":
            keep = [self.t.get("best") or self.s.get("delivered")]
            before = self._last_delivered()
            if before:
                keep.append(before["build"])
            for t in self.t.get("builds") or []:
                vals += list(NUM.values(builds.get(t, {}).get("controls")))
        else:
            # a reply quotes the meshes the user has had, never a try nobody was given - this turn's own tries only
            # while it is building them (a question about which to keep)
            keep = self._delivered_ids() + [b for b in self.t.get("builds") or [] if b in builds]
        pairs: list[tuple[float, float]] = []
        for bid in [k for k in keep if k]:
            b = builds.get(bid, {})
            vals += list(NUM.values({k: b.get(k) for k in ("elements", "numbers", "measured", "before", "controls",
                                                           "applied", "notes", "size_factor")}))
        if kind == "report":
            now = builds.get(str(self.t.get("best") or ""), {})
            before = self._last_delivered()
            if before:
                was = builds.get(before["build"], {})
                pairs.append((float(was.get("elements") or 0), float(now.get("elements") or 0)))
                for lid, v in (now.get("before") or {}).items():
                    after = (now.get("measured") or {}).get(lid)
                    if isinstance(v, int | float) and isinstance(after, int | float):
                        pairs.append((float(v), float(after)))
        else:
            counts = [float(builds[k].get("elements") or 0) for k in keep if builds.get(k, {}).get("elements")]
            pairs += [(x, y) for x in counts for y in counts]
            pairs += [(x, float(e)) for x in counts for e in (self.s.get("expect_elements") or [])
                      if isinstance(e, int | float) and e > 0]
            for b in (builds[k] for k in keep if k in builds):
                for lid, v in (b.get("before") or {}).items():
                    after = (b.get("measured") or {}).get(lid)
                    if isinstance(v, int | float) and isinstance(after, int | float):
                        pairs.append((float(v), float(after)))
        # THE PART'S BUILDS AGAINST EACH OTHER (a family's coarse to medium, a study point against the delivered mesh)
        theirs = [float(x) for x in (self.t.get("part_counts") or [])[:PAIRED_BUILDS]]
        mine = [float(builds[k].get("elements") or 0) for k in keep if k and builds.get(k, {}).get("elements")]
        pairs += [(x, y) for x in theirs for y in theirs + mine if x != y]
        return vals + NUM.derived(pairs)

    def _keep_expect(self, expect: list[int] | None) -> None:
        """The engineer's estimate of the element count, in the record as an estimate (with when it was said)."""
        if expect:
            self.s["expect_elements"] = expect
            self.s.setdefault("estimates", []).append({"elements": expect, "time": round(time.time(), 3),
                                                       "turn": len(self.s["turns"])})

    def _checked(self, message: str, kind: str, extra: Any = None,
                 instead: Any = None) -> tuple[dict[str, Any] | None, str]:
        """(a refusal for the engineer, or None; the words the user may read). A number not in the record is sent
        back to the engineer; after NUMBER_REFUSALS it is never sent to the user either, nor any part of the message
        around it (a message with a sentence cut out reads as nonsense): the user gets `instead()` - words built from
        the record only."""
        missing = NUM.unknown(message, self._allowed_numbers(kind, extra))
        if not missing:
            return None, message
        refused = self._numbers_refused(missing, kind)
        if refused:
            return refused, ""
        sent = instead() if callable(instead) else self._record_reply()
        self.t.setdefault("unchecked_numbers", []).append({"message": message, "numbers": missing, "sent": sent})
        return None, sent

    def _size_range(self, bid: str | None) -> dict[str, float | None]:
        """A built mesh's measured smallest and largest element (mm), for the bound check (engines/size_claims)."""
        size = ((self.s["builds"].get(bid or "") or {}).get("numbers") or {}).get("size_mm") or {}
        got = {}
        for k in ("min", "max"):
            try:
                got[f"size_{k}"] = float(size[k]) if size.get(k) is not None else None
            except (TypeError, ValueError):
                got[f"size_{k}"] = None
        return got

    def _claims(self, message: str, bid: str | None) -> tuple[dict[str, Any] | None, str]:
        """A whole-mesh size bound the measured mesh `bid` breaks, or an internal build id, sent back to the engineer
        (live run 2, 15 Dec: "less than 1.5 mm everywhere" with a 2.32 mm largest element; "b6" in a reply). Out of
        refusals: the ids are said as meshes and the message goes as it is - its numbers are each in the record."""
        # (held to the delivered mesh and to every build of the part the message names by its #number: a family's
        # members are said in one reply, each true of its own build)
        sizes = self.t.get("part_sizes") or {}
        ranges = ([self._size_range(bid)] if bid else []) + [
            sizes[n] for n in BND.build_numbers(message) if n in sizes]
        wrong = BND.misses_of_any(message, ranges)
        ids = BND.build_ids(message)
        places = BND.place_ids(message)
        users = self._user_meshes(also=self.t.get("best") if self.t.get("mode") != "talk" else None)
        # (a build of the part the Builds list holds - a study worker's too - is one the user sees by its number)
        listed = set(self.t.get("part_builds") or [])
        past = [n for n in BND.mesh_numbers(message) if n > len(users) and n not in listed]
        if not wrong and not ids and not past and not places:
            return None, message
        self.t["number_refusals"] = self.t.get("number_refusals", 0) + 1
        if self.t["number_refusals"] > NUMBER_REFUSALS:
            self.t.setdefault("unchecked_numbers", []).append({"message": message, "bounds": wrong, "ids": ids,
                                                               "places": places})
            return None, BND.without_place_ids(
                BND.without_build_ids(message, {b: f"mesh {n}" for b, n in users.items()}))
        why = []
        if past:
            why.append(f"the user has been given {len(users)} mesh(es) in this chat and the Builds list has no "
                       f"#{', #'.join(str(n) for n in past)}, so there is no mesh {', '.join(str(n) for n in past)} "
                       "to them: a mesh is said by the number they know it by (look_record: user_mesh, or its #number "
                       "in the Builds list: look_builds), never an internal build number")
        if wrong:
            why.append("these bounds are not true of the measured mesh: " + "; ".join(wrong)
                       + ". Say the measured largest (or smallest) element, or say which part of the mesh you mean")
        if ids:
            why.append(f"the user never sees build ids ({', '.join(ids)}): say the mesh as they know it (its user_mesh "
                       "number in look_record, the one before it, its element count)")
        if places:
            why.append(f"the user never sees face, edge or part ids ({', '.join(places)}): say each place in words - "
                       "what it is and where (\"the tip-side blade edge\", \"the rim of the large hole\")")
        return {"refused": ". ".join(why) + "."}, ""

    def _numbers_refused(self, missing: list[str], kind: str) -> dict[str, Any] | None:
        self.t["number_refusals"] += 1
        if self.t["number_refusals"] > NUMBER_REFUSALS:
            return None
        where = ("the delivered mesh (or the one before it, for before -> after)" if kind == "report"
                 else "the record (a measured mesh, the part's facts, a setting, the checklist or the user's words) "
                      "nor in anything a tool or this turn's input gave you")
        return {"refused": f"these numbers are not in {where}: {', '.join(missing)}. Quote the measured numbers "
                           "(look_record / look_mesh_sizes), say a planned number as a target that is in your "
                           "checklist or commands, or say it in words.",
                "numbers_not_found": missing}

    def _keep_or_undo(self, bid: str, rec: dict[str, Any], scores: dict[str, float],
                      measured: dict[str, Any]) -> bool:
        """NEVER WORSE (16 Dec): the build becomes the best only when it gains (a failed line, nearer the plan, or
        healthier and no worse on any line) and is no worse than the best on the mesh's own health (rec["health"]:
        checkMesh, inverted, faces past 70, skew). A rebuild worse on health is not kept, whatever it gains, and says
        why (rec["not_kept"]). One rule for every kind of build. True when it became the best."""
        best_health = (self.s["builds"].get(self.t["best"] or "") or {}).get("health") or {}
        worse = _health_worse(rec.get("health") or {}, best_health) if self.t["best"] else []
        healthier = bool(self.t["best"]) and not worse and bool(_health_worse(best_health, rec.get("health") or {})) \
            and not any(v > (self.t["best_scores"] or {}).get(k, 0.0) + 0.02 for k, v in scores.items())
        if not worse and self.t["best"]:
            worse = self._off_family_step(rec)
        if self.t["best"] is None or ((ACC.better(scores, self.t["best_scores"])
                                       or self._nearer_plan(scores, measured) or healthier
                                       or self._worker_fix_gains(rec, scores)) and not worse):
            self.t["best"], self.t["best_scores"] = bid, scores
            return True
        if worse:
            rec["not_kept"] = {"kept": self.t["best"], "worse_on": worse}
        return False

    def most_cells(self) -> int:
        """The most cells a build of this session may have: a family level's planned count and band, else the brief's
        ceiling (the study's: the count the user typed, else the policy's), else the policy's count built without
        asking."""
        b = self.brief or {}
        if self.role == "worker" and b.get("family_cells") and b.get("family_band"):
            return int(float(b["family_cells"]) * (1.0 + float(b["family_band"])))
        if b.get("cell_ceiling"):
            return int(b["cell_ceiling"])
        from meshpipeline.settings.policy import CELL_BUILD_WITHOUT_ASKING
        return int(CELL_BUILD_WITHOUT_ASKING)

    def _with_room(self, controls: list[dict[str, Any]], route: Any = None) -> list[dict[str, Any]]:
        """On the tetrahedral route (its region tools read it: engines/gmsh/fea_region_tools), every rework told the
        most cells the build may have, so a local change is sized to fit, said (19 Dec lab plate: a 0.05 mm re-mesh
        asked gmsh for millions of elements on a 2,365-cell level and hung 20 minutes). The commands kept in the record
        are as Opus set them."""
        if route is not None and str(getattr(route, "name", "")) != "gmsh":
            return controls
        most = self.most_cells()
        return [dict(c, args={**(c.get("args") or {}), "most_elements": most}) if c.get("op") == "rework" else c
                for c in controls]

    def _off_family_step(self, rec: dict[str, Any]) -> list[str]:
        """Why a family level's try is not kept for its count: it is further off the level's planned count than the
        brief's band (family_band: the level's share of the ratio's tolerance, application/version_service.level_band),
        and further off than the best so far. [] for any other build.
        (19 Dec lab shaft: the coarse level kept a try with a finer size on the end chamfers, 3,680 cells against 1,441
        planned, and round 1 stepped 0.95 / 1.26; a fixed 15 % let the lab plate's medium fix, 14 % over, step 1.37.)"""
        b = self.brief or {}
        planned = float(b.get("family_cells") or 0) if self.role == "worker" else 0.0
        band = float(b.get("family_band") or 0)
        if planned <= 0 or band <= 0:
            return []
        best = self.s["builds"].get(self.t["best"] or "") or {}

        def off(r: dict[str, Any]) -> float | None:
            n = (r.get("numbers") or {}).get("elements")
            return abs(float(n) / planned - 1.0) if n else None
        new, old = off(rec), off(best)
        if new is None or old is None or new <= band or new <= old:
            return []
        n = int((rec.get("numbers") or {}).get("elements"))
        return [f"{n:,} cells, more than {band:.1%} off this family level's planned {int(planned):,}: "
                "it would break the family's step. Report the fix instead; the lead puts it on every level"]

    def _worker_fix_gains(self, rec: dict[str, Any], scores: dict[str, float]) -> bool:
        """A STUDY WORKER'S FIX OF ITS BAD SPOTS IS KEPT (19 Dec lab block: the fine level's fix took 38 elements under
        the floor to 22 and its worst shape 0.003 -> 0.030, but had 12,562 cells against 11,898 and a count line from
        the brief's ceiling, which the first try already missed - so the first try was delivered and the bad spots
        stayed). In a worker that fixes (not "as_set"): a try that gains on the product's floor (fewer or milder
        elements under it, or the final check nearer) and is no worse on any other floor or line is kept, though its
        count grew, when it has at most WORKER_FIX_CELL_ROOM times the cells of the try it replaces."""
        if self.role != "worker" or str((self.brief or {}).get("mode") or "fix") == "as_set" or not self.t["best"]:
            return False
        best = self.s["builds"].get(self.t["best"] or "") or {}
        old = self.t["best_scores"] or {}
        lines = {str(ln.get("id")): ln for ln in self.t.get("lines") or []}
        floor = [k for k, ln in lines.items() if ln.get("product_floor")] + ["product_check"]
        count = {k for k, ln in lines.items() if (ln.get("measure") or {}).get("what") == "element_count"}
        # (the worst element alone is not the floor: a plate study's fix took 37 elements under it to 3 while its
        # worst went 0.0078 -> 0.0047, both near flat - fewer under the floor is the gain, and only then may the
        # worst shape read lower; inverted elements and every other floor line never get worse)
        shape = {k for k, ln in lines.items() if (ln.get("measure") or {}).get("what") == "min_quality"}
        shape.add("product_check")
        n_under, o_under = _under_floor(rec), _under_floor(best)
        fewer = n_under is not None and o_under is not None and n_under < o_under
        if n_under is not None and o_under is not None and n_under > o_under:
            return False
        if not fewer and not any(scores.get(k, 0.0) < old.get(k, 0.0) - 1e-9 for k in floor):
            return False
        if any(scores.get(k, 0.0) > old.get(k, 0.0) + 1e-9 and not (fewer and k in shape) for k in floor):
            return False
        if any(v > old.get(k, 0.0) + 0.02 for k, v in scores.items() if k not in count and k not in floor):
            return False
        n_new = (rec.get("numbers") or {}).get("elements")
        n_old = (best.get("numbers") or {}).get("elements")
        return bool(n_new and n_old) and float(n_new) <= float(n_old) * WORKER_FIX_CELL_ROOM

    async def _t_build(self, a, out):
        if not self.t["echo"]:
            return {"refused": "say the plan first (state_plan): the user reads it before the run"}
        held = self.s["builds"].get(self.s.get("delivered") or "") or {}
        if not self.t["builds"] and held.get("ok") and held.get("engine") == self.s["engine"] \
                and _effective(held.get("controls") or []) == _effective(self.s["controls"]):
            # NOTHING CHANGED, NOTHING BUILT (shell lab runs, 16 Dec: "how close is it to the CAD? show me" rebuilt the
            # delivered mesh's own commands - 199 s for the same mesh): the user's mesh is looked at and reported on
            self.t["best"] = self.s["delivered"]
            self.t["unchanged"] = True
            return {"refused": "these are the commands of the mesh the user has: building them again gives the same "
                               "mesh. Look at that mesh (its build is 'delivered': look_views, look_picture, "
                               "look_record) and answer with report - or change a command first if they asked for a "
                               "change"}
        if self.s["engine"] == "shell":
            dropped = _not_for_shell(self.s["controls"])
            out.handoff = {"route": "shell", "words": list(self.s["said"]), "picks": self.t["picks"]}
            if dropped:
                out.handoff["commands_not_used"] = dropped
            self.t["handoff"] = out.handoff
            self.t["phase"] = "done"
            return {"handed_over": "the shell route takes the job with the user's words unchanged"
                                   + (f"; these commands are not used by it: {', '.join(dropped)}" if dropped else "")
                    }, [], True
        route = self._route()
        if route is None:
            return {"refused": f"{self.s['engine']} is not connected here; set_engine to a connected one"}
        blocked = self._rework_blocked()
        if blocked:
            # (clean-out E5, 18 Dec: such a build quietly became a full remesh) refused before a rebuild is spent
            return {"refused": f"the rework cannot run: {blocked}. Remove the rework for a full rebuild from the CAD, "
                               "or rework another build"}
        if self.t["builds"]:
            if self.t["rebuilds"] >= self.caps.rebuilds:
                return {"refused": f"no rebuilds left (at most {self.caps.rebuilds} per turn): decide deliver"}
            stuck = self._stuck()
            if stuck:
                return {"refused": f"the same complaint came back with no gain {STUCK_STOP} times in a row on "
                                   f"{', '.join(stuck)}: deliver the best mesh with a plain note"}
            now = _effective(self.s["controls"])
            same = next((b for b in reversed(self.t["builds"])
                         if _effective(self.s["builds"][b].get("controls") or []) == now
                         and self.s["builds"][b].get("engine") == self.s["engine"]), None)
            if same is not None:
                # (the same commands give the same mesh: a fix already tried is never tried again)
                return {"refused": f"these commands were already built as {same}: change a command, or deliver"}
            best = self.t.get("best")
            if self.t.get("no_gain", 0) >= NO_GAIN_STOP and best and not self._reworks_best(best):
                return {"refused": f"{self.t['no_gain']} full rebuilds in a row did not beat {best}: rework the spots "
                                   f"on {best} (rework_region base={best}: improve_quality, remesh_size...) and build, "
                                   f"or deliver {best} (decide deliver) with the spots named"}
            if not self.t.get("rebuild_decided"):
                return {"refused": "decide first (decide action=rebuild, with your reasoning)"}
            self.t["rebuilds"] += 1
        self.t["rebuild_decided"] = False
        if not self.t["locked"]:
            # THE LAST LOOK BEFORE THE FIRST BUILD (live run 4, 16 Dec: a message sent 6 s after Proceed missed this
            # mesh): the run says it is about to build, then reads its messages once more - every message kept before
            # that mark is in this mesh, and one kept after it is the next run's (record.decide_midrun settles a tie)
            if self.on_lock is not None:
                try:
                    await asyncio.to_thread(self.on_lock)
                except Exception:      # noqa: BLE001 - the messages are still read below
                    logger.warning("engineer: the first build was not marked", exc_info=True)
            if await self._take_inbox():
                self.t["rebuild_decided"] = bool(self.t["builds"])
                return {"refused": "the user just sent a message for this mesh (above): set what it asks and say the "
                                   "plan again with state_plan, then build"}
            self.t["locked"] = ACC.digest(self.t["lines"])
        bid = f"b{self.s['next_build']}"
        self.s["next_build"] += 1
        res: BuildResult = await asyncio.to_thread(route.build, self.dir, bid,
                                                   self._with_room([dict(c) for c in self.s["controls"]], route),
                                                   stall_s=self.caps.stall_s)
        rec = {**res.to_dict(), "engine": self.s["engine"], "controls": [dict(c) for c in self.s["controls"]],
               "note": str(a.get("note") or ""), "turn": len(self.s["turns"]), "time": round(time.time(), 3)}
        from meshpipeline.engineer.ports import keep_row
        keep_row({"role": "build", "build": bid, "seconds": res.seconds, "ok": bool(res.ok),
                  "elements": getattr(res, "elements", None), "error": str(res.error or "")[:600]}, self.timings)
        measured: dict[str, Any] = {}
        before: dict[str, Any] = {}
        final: list[dict[str, Any]] = []
        if res.ok and res.facts_path:
            mesh = MeshFacts(res.facts_path, res.arrays_path)
            self._volume_vs_cad(mesh.facts)
            self._gap_vs_cad(mesh)
            measured = {ln["id"]: ACC.measure(ln, mesh, self.s["engine"]) for ln in self.t["lines"]}
            _pid, prev = self._mesh("delivered")
            if prev is not None:
                prev_engine = self.s["builds"].get(self.s["delivered"], {}).get("engine", "")
                before = {ln["id"]: ACC.measure(ln, prev, prev_engine) for ln in self.t["lines"]}
            scores = ACC.scores(self.t["lines"], measured, None)
            rec.update(measured=measured, before=before, scores=scores, numbers=self._numbers(mesh))
            final = self._final_misses(rec, mesh)
            rec["final_check"] = final
            # the product's own check is a line too: a build it catches is never the best over one it passes
            scores["product_check"] = _check_miss(final)
            jump = _jump_miss(mesh.facts)
            if jump is not None:
                # the air over the layers is scored like a line: a rebuild that eases it gains
                scores["layer_top_jump"] = rec["jump_score"] = jump
            rec["health"] = _health(mesh.facts)
            kept = self._keep_or_undo(bid, rec, scores, measured)
        else:
            kept = False
        if self.t["builds"]:
            # a rebuild that does not become the best counts towards NO_GAIN_STOP; one that does clears it
            self.t["no_gain"] = 0 if kept else self.t.get("no_gain", 0) + 1
        self.s["builds"][bid] = rec
        self.t["builds"].append(bid)
        self._track_complaints(bid)
        await self._after_build(bid)
        lines = [{"id": ln["id"], "says": ln.get("says"), "measured": measured.get(ln["id"]),
                  "inside_its_bar": ACC.within(ln, measured.get(ln["id"])),
                  **({"before": before.get(ln["id"])} if ln["id"] in before else {})} for ln in self.t["lines"]]
        numbers = rec.get("numbers") or {}
        worst = (numbers.get("worst_elements") or [None])[0]
        stuck = [k for k, v in self.t["stuck"].items() if v]
        candidates = self._candidates(bid) if res.ok else []
        spots = PS.brief(candidates)
        # A GAP TO THE CAD PAST ITS BAR is shown, not only listed: its worst spot's close-up comes with the build
        pics: list[str] = []
        gap_seen: dict[str, Any] = {}
        gap_spot = next((c for c in candidates if c.get("kind") == PS.GAP_KIND), None)
        if gap_spot is not None:
            try:
                pics, gap_seen = self._draw_views(bid, [gap_spot["id"]], f"{bid}_gap")
            except Exception:  # noqa: BLE001 - the spot is listed; the engineer can ask for it
                logger.info("engineer: the gap close-up was not drawn", exc_info=True)
                pics, gap_seen = [], {}
        under = numbers.get("under_floor")
        local = {}
        if res.ok and spots and isinstance(under, int) and under > 0:
            on = self.t["best"] or bid
            local = {"local_fix": f"{under:,} element(s) under the shape limit, at the spots above: rework_region on "
                                  f"{on} (improve_quality, or remesh_size there) fixes them there and keeps every "
                                  "other element; building the whole part again is the slow way"}
        return {"build": bid, "ok": res.ok, "error": res.error, "engine": self.s["engine"], "seconds": res.seconds,
                "elements": res.elements, "not_carried_out": [x for x in res.applied if not x.get("done")],
                "carried_out": [x.get("note") for x in res.applied if x.get("done")], "notes": res.notes,
                "lines": lines, "under_floor": numbers.get("under_floor"), "worst_element": worst,
                "growth": numbers.get("growth"), "volume": numbers.get("volume"),
                **({"gap_to_cad": numbers["gap_to_cad"]} if numbers.get("gap_to_cad") else {}),
                **({"gap_closeup": {"spot": gap_spot["id"], **gap_seen}} if pics and gap_spot else {}),
                "product_check": final or "passes",
                **({"joints": numbers["joints"]} if numbers.get("joints") else {}),
                **({"not_kept": f"this rebuild is worse than {rec['not_kept']['kept']} on the mesh's own health ("
                                + "; ".join(rec["not_kept"]["worse_on"]) + f"), so {rec['not_kept']['kept']} stays the "
                                "best: a fix never makes the mesh worse. Try the other way to the same goal once (another "
                                "option the record gives, another lever), then deliver the better and say which you kept "
                                "and why"} if rec.get("not_kept") else {}),
                **({"same_complaint_no_gain": stuck,
                    "about_that": "the same line failed again with no gain: stop trying that fix - try something "
                                  "different once, or deliver with a note"} if stuck else {}),
                "best_so_far": self.t["best"], "seconds_this_turn": round(self._elapsed(), 1),
                "rebuilds_left": self.caps.rebuilds - self.t["rebuilds"],
                "spots": spots, **local,
                **({"no_gain_rebuilds": self.t["no_gain"]} if self.t.get("no_gain") else {}),
                "next": "LOOK at it before deciding: look_views with the spots you want to see (ids above), the "
                        "places the user named, the places this part needs (holes, fillets, sharp edges, tips, "
                        "trailing edges, gaps) and a whole view or two; judge by eye - even rows, smooth grading, no "
                        "long thin elements beside small ones"}, pics, False

    def _nearer_plan(self, scores: dict[str, float], measured: dict[str, Any]) -> bool:
        """A rebuild that meets every line the best one meets (no worse anywhere) and comes nearer the user's asked
        targets replaces it: the approved plan is what gets delivered (ACC.nearer_the_ask)."""
        best = self.t["best_scores"] or {}
        if any(v > 0 for v in scores.values()) or any(v > 0 for v in best.values()):
            return False
        prev = self.s["builds"].get(self.t["best"] or "", {}).get("measured") or {}
        return ACC.nearer_the_ask(self.t["lines"], measured, prev)

    def _final_misses(self, rec: dict[str, Any], mesh: MeshFacts) -> list[dict[str, Any]]:
        """The product's final code check on this build, with where the worst element is: [] when it passes."""
        if self.final_check is not None:
            try:
                misses = list(self.final_check(rec, mesh.facts))
            except Exception as exc:      # noqa: BLE001 - the floor lines' own numbers stand in
                logger.warning("engineer: the final check could not run (%s)", type(exc).__name__)
                misses = []
        else:
            misses = [{"what": ln.get("says"), "measured": rec.get("measured", {}).get(ln["id"]),
                       "line": ln["id"]} for ln in self._floor_lines()
                      if ACC.within(ln, rec.get("measured", {}).get(ln["id"])) is False]
        bad = mesh.facts.get("bad_elements") or {}
        if misses and bad.get("worst"):
            w = bad["worst"][0]
            for m in misses:
                m.setdefault("where", {k: w.get(k) for k in ("at_mm", "touches", "part", "inside") if w.get(k)})
                m.setdefault("under_floor", bad.get("under_floor"))
        return misses

    def _track_complaints(self, bid: str) -> None:
        """The same complaint on the same line with no gain: a locked line that failed on the build before and fails
        again no nearer its bar (or a product check miss no better) counts one more; a gain clears it."""
        builds = self.t["builds"]
        b = self.s["builds"][bid]
        if len(builds) < 2 or not b.get("ok"):
            return
        prev = self.s["builds"][builds[-2]]
        if not prev.get("ok"):
            return
        for ln in self.t["lines"]:
            lid = ln["id"]
            now, was = (b.get("scores") or {}).get(lid, 0.0), (prev.get("scores") or {}).get(lid, 0.0)
            if now > 0 and was > 0 and now >= was - 1e-9:
                self.t["stuck"][lid] = self.t["stuck"].get(lid, 0) + 1
            elif now == 0 or now < was - 1e-9:
                self.t["stuck"][lid] = 0
        if b.get("final_check") and prev.get("final_check"):
            now_q = ((b.get("numbers") or {}).get("quality") or {}).get("min")
            was_q = ((prev.get("numbers") or {}).get("quality") or {}).get("min")
            gained = isinstance(now_q, int | float) and isinstance(was_q, int | float) and now_q > was_q + 1e-6
            self.t["stuck"]["product_check"] = 0 if gained else self.t["stuck"].get("product_check", 0) + 1
        elif not b.get("final_check"):
            self.t["stuck"]["product_check"] = 0

    def _rework_blocked(self) -> str:
        """Why the rework set now cannot run on its base, or "": no mesh in that build, or the other commands changed
        since it (a rework keeps every other command as it was). Asked only of an engine that declares it reworks a
        kept base for this purpose (EngineSpec.reworks_kept_base_for)."""
        from meshpipeline.engines.registry import engines_reworking_a_kept_base
        reworks = [c for c in self.s["controls"] if c.get("op") == "rework"]
        if not reworks or self.s.get("engine") not in engines_reworking_a_kept_base(self.purpose):
            return ""
        base = str(reworks[-1].get("base") or "")
        b = self.s["builds"].get(base) or {}
        if not b.get("ok"):
            return f"there is no mesh {base} to rework"

        def plain(cs):
            return [{k: v for k, v in c.items() if k != "id"} for c in cs if c.get("op") != "rework"]
        if plain(b.get("controls") or []) != plain(self.s["controls"]):
            return f"the commands changed since {base} (a rework keeps every other command as it was)"
        return ""

    def _reworks_best(self, best: str) -> bool:
        """The commands now rework an area of the best build that the last build did not: a local fix, never a
        whole-part restart (NO_GAIN_STOP lets it through)."""
        last = self.s["builds"].get((self.t["builds"] or [""])[-1], {}).get("controls") or []
        had = [c for c in last if c.get("op") == "rework"]
        return any(c.get("op") == "rework" and c.get("base") == best and c not in had for c in self.s["controls"])

    def _stuck(self) -> list[str]:
        return [k for k, v in self.t["stuck"].items() if v >= STUCK_STOP]

    def floor_spent(self) -> str:
        """Why a mesh under the product's quality floor may go out this turn, or "" when it may not yet: a fix aimed
        at the floor was tried (a rebuild after a build the product check caught), the rebuilds are spent, the same
        complaint came back with no gain, the turn ran out of steps, or only the safety build made a mesh."""
        if self.t.get("stopped_by"):
            return f"the turn ran out of {self.t['stopped_by']}"
        if self.t["rebuilds"] >= self.caps.rebuilds:
            return f"all {self.caps.rebuilds} rebuilds used"
        if self.t["stuck"].get("product_check", 0) >= STUCK_STOP:
            return "the same quality complaint came back with no gain"
        if self.t.get("no_gain", 0) >= NO_GAIN_STOP:
            return f"{self.t['no_gain']} full rebuilds in a row did not beat the best mesh"
        builds = self.t["builds"]
        if any(self.s["builds"].get(builds[i - 1], {}).get("final_check") for i in range(1, len(builds))):
            return "a fix for the quality floor was tried"
        if self.t.get("safety_build") and self.t.get("best") == self.t.get("safety_build"):
            return "only the plain safety mesh could be built"
        return ""

    @staticmethod
    def _floor_line(m: dict[str, Any]) -> str:
        where = m.get("where") or {}
        place = ", ".join(where.get("touches") or []) or (where.get("inside") or {}).get("nearest_face") or ""
        # #1130: an inverted / invalid element is a fail; one past the shape limit (corner scaled Jacobian 0.1) is
        # worked on first and said, never a refusal of its own
        what = str(m.get("what") or "a quality check")
        # each catch by its own name (the route writes it: FEA's shape limit, CFD's checkMesh faults)
        count = f"{m['under_floor']} element(s), " if m.get("under_floor") else ""
        return (f"{what[:1].upper()}{what[1:]}: {count}measured {m.get('measured')}"
                + (f" at {place}" if place else "") + ".")

    def _unnamed_floor(self, message: str, bid: str | None) -> list[str]:
        """The product check's catches on the delivered mesh that the message does not name - its place (a face,
        edge or part id) and its worst value both - as the code's own plain lines."""
        said = NUM.numbers_in(message)
        words = set("".join(ch if ch.isalnum() or ch == "_" else " " for ch in message).split())
        out: list[str] = []
        for m in (self.s["builds"].get(str(bid or ""), {}).get("final_check") or []):
            v = m.get("measured")
            where = m.get("where") or {}
            places = [*(where.get("touches") or []), (where.get("inside") or {}).get("nearest_face"), where.get("part")]
            places = [str(p) for p in places if p]
            has_value = isinstance(v, int | float) and any(abs(x - float(v)) <= t + 1e-12 for _r, x, t in said)
            has_place = not places or any(p in words for p in places)
            if not (has_value and has_place):
                out.append(self._floor_line(m))
        return out

    def _has_misses(self, bid: str) -> bool:
        """Whether the review failed a line, found something broken, or the product's check caught something on `bid`:
        then the report is read by the review before it goes out."""
        b = self.s["builds"].get(str(bid)) or {}
        return any(v is False for v in (b.get("verdicts") or {}).values()) or bool((b.get("review") or {}).get("broken")) \
            or bool(b.get("final_check"))

    def _miss_lines(self, bid: str | None) -> list[str]:
        """The code's own lines for every line the review failed on `bid` - only when the review could not read the
        report or its send-backs ran out."""
        b = self.s["builds"].get(str(bid or "")) or {}
        out: list[str] = []
        for ln in self.t.get("lines") or []:
            if (b.get("verdicts") or {}).get(ln.get("id")) is False:
                v = (b.get("measured") or {}).get(ln.get("id"))
                got = f"{float(v):.3g}" if isinstance(v, int | float) and not isinstance(v, bool) else "not measured"
                out.append(f"Not met: \"{ln.get('says')}\" - measured {got}.")
        return out

    async def _t_decide(self, a, out):
        if not self.t["builds"]:
            return {"refused": "build first"}
        decision = {k: a.get(k) for k in ("action", "how_far_off", "likely_gain", "build_time", "user_waited",
                                          "same_fix_failed_before", "why")}
        decision.update(after=self.t["builds"][-1], best=self.t["best"], seconds=round(self._elapsed(), 1))
        self.t["decisions"].append(decision)
        latest = self.t["builds"][-1]
        if (self.s["builds"].get(latest) or {}).get("ok") and latest not in (self.t.get("looked") or []) \
                and latest not in (self.t.get("look_asked") or []):
            self.t.setdefault("look_asked", []).append(latest)
            return {"refused": f"look at {latest} first (look_views: its bad spots, the places that matter, a whole "
                               "view) - a mesh is judged by eye too, not by its numbers alone"}
        if a.get("action") == "rebuild":
            if self.t["rebuilds"] >= self.caps.rebuilds:
                return {"refused": f"no rebuilds left (at most {self.caps.rebuilds}): decide deliver"}
            if self._stuck():
                return {"refused": f"the same complaint came back with no gain {STUCK_STOP} times in a row on "
                                   f"{', '.join(self._stuck())}: decide deliver, with a plain note"}
            self.t["rebuild_decided"] = True
            # (the run box's words: no check-line label or id, numbers as the panel rounds them - live run 4)
            self.t["rebuild_why"] = _short_why(BND.plain_status(str(a.get("how_far_off") or a.get("why") or ""),
                                                                self.t.get("lines") or []))
            return {"ok": True, "next": "change the commands, then build"}
        if a.get("action") != "deliver":
            return {"refused": "action is rebuild or deliver"}
        best = self.t["best"]
        if best is None:
            if self.t["rebuilds"] < self.caps.rebuilds:
                self.t["rebuild_decided"] = True
                return {"refused": "no build has made a mesh yet: change the commands and build again"}
            await self._safety_build()
            best = self.t["best"]
            if best is None:
                self.t["phase"] = "must_report"
                return {"checker": "no mesh could be built", "next": "write the report: say plainly what failed"}
        verdict = next((c for c in self.t["checks"] if c["build"] == best), None)
        if verdict is None:
            verdict = await self._run_checker(best)
        failed = [lid for lid, ok in verdict["verdicts"].items() if not ok]
        rows = [{"id": lid, "measured": verdict["measured"].get(lid), "note": verdict["notes"].get(lid, "")}
                for lid in failed]
        rows += [{"id": f"broken{k + 1}", "broken": item} for k, item in enumerate(verdict.get("broken") or [])]
        # THE PRODUCT'S FINAL CODE CHECK, here inside the loop: a catch is a fail like any other, never a dead job
        final = self.s["builds"][best].get("final_check") or []
        left = self.caps.rebuilds - self.t["rebuilds"]
        # A CAVEAT IS OPUS'S TO WEIGH, NOT A REFUSAL (clean-out A36/A37/E8, ruled by integration 18 Dec): elements
        # past the shape limit, or a checklist line off its bar, with rebuilds left go out when Opus decides so - the
        # note says what a fix there could gain, the report says what is not met. The rebuild cap is the rail.
        weigh: list[str] = []
        if final and not self.floor_spent():
            weigh.append("the product's final check caught this mesh and no fix was tried at those spots yet: "
                         + " ".join(self._floor_line(m) for m in final)
                         + f" With {left} rebuild(s) left, a local size or set_optimise there (or rework_region on "
                           f"{best}) may lift them; delivering now is your call - say the spots in the report")
        rows += [{"id": "product_check", **m} for m in final]
        # A MISSED LINE WITH REBUILDS LEFT (live run 1, 15 Dec: "twice as coarse" came out 1.52x and went out with
        # rebuilds left): said as a note to weigh with the fix it would take, not refused (integration, 18 Dec)
        measured = self.s["builds"][best].get("measured") or {}
        off_bar = {ln["id"] for ln in self.t.get("lines") or []
                   if ln.get("id") in measured and measured[ln["id"]] is not None
                   and ACC.within(ln, measured[ln["id"]]) is False}
        open_misses = [r for r in rows if r.get("id") in off_bar]
        if open_misses and left > 0 and not self._stuck():
            weigh.append(f"{len(open_misses)} checklist line(s) off their bar with {left} rebuild(s) left: "
                         + ", ".join(str(r.get("id")) for r in open_misses)
                         + ". A change where it is off may meet it; delivering now is your call - say in the report "
                           "what is off, by how much, and why it went out")
        noted = {"weigh": weigh} if weigh else {}
        if not rows:
            self.t["phase"] = "must_report"
            return {"review": "passed every line", "product_check": "passes", "build": best,
                    "summary": verdict.get("summary"), "delivering": self._delivering(best),
                    "next": "write the report (report)"}
        stuck = self._stuck()
        if self.t["sendbacks"] < self.caps.checker_sendbacks and self.t["rebuilds"] < self.caps.rebuilds \
                and not self.t.get("delivering_anyway") and not stuck:
            self.t["sendbacks"] += 1
            self.t["delivering_anyway"] = True
            return {"review": "failed", "build": best, "failed": rows, "summary": verdict.get("summary"),
                    "same_complaint_no_gain": [k for k, v in self.t["stuck"].items() if v] or None, **noted,
                    "next": "decide again: fix it where it is and rebuild, or deliver and say what is not met"}
        self.t["phase"] = "must_report"
        self.t["unmet"] = rows
        return {"review": "failed", "build": best, "failed": rows, "delivering": self._delivering(best), **noted,
                "next": "deliver this mesh: write the report with ONE plain note on what is not met - what is off, "
                        "where, by how much, and what you tried - and the closest thing done"}

    def _delivering(self, bid: str) -> dict[str, Any]:
        """What the user gets - the one build the report must describe (its numbers, not another build's)."""
        b = self.s["builds"].get(str(bid)) or {}
        order = next((int(c.get("order") or 2) for c in reversed(b.get("controls") or [])
                      if c.get("op") == "elements"), 2)
        extra: dict[str, Any] = {"user_mesh": self._user_meshes(also=str(bid)).get(str(bid))}
        moved = self._median_moved(str(bid))
        if moved:
            extra["say_this_too"] = moved
        failed = [{"id": ln.get("id"), "says": ln.get("says"), "measured": (b.get("measured") or {}).get(ln.get("id")),
                   **{k: ln[k] for k in ("at_most", "at_least", "target") if ln.get(k) is not None},
                   "review_note": ((b.get("review") or {}).get("notes") or {}).get(ln.get("id"))
                   if isinstance((b.get("review") or {}).get("notes"), dict) else None}
                  for ln in self.t.get("lines") or [] if (b.get("verdicts") or {}).get(ln.get("id")) is False]
        if failed:
            extra["failed_lines"] = failed
        if (b.get("review") or {}).get("broken"):
            extra["review_found_broken"] = b["review"]["broken"]
        return {"build": bid, **extra, "elements": b.get("elements"), "element_order": order, "engine": b.get("engine"),
                "measured": b.get("measured") or {}, "verdicts": b.get("verdicts") or {}, "notes": b.get("notes") or [],
                "numbers": b.get("numbers") or {}, "product_check": b.get("final_check") or "passes",
                "rule": "the report describes THIS mesh only - it is the one the user gets; numbers from other "
                        "builds are history and may be mentioned only as what was tried"}

    def _median_moved(self, bid: str) -> str:
        """A plain line when the whole mesh's median size moved by more than MEDIAN_MOVED from the mesh the user has,
        for the report to say (live run 3, 15 Dec: the median fell from 2.35 to 1.43 mm and nobody said so); "" else."""
        before = self.s.get("delivered")
        if not before or before == bid:
            return ""

        def median(b: str) -> float | None:
            v = (((self.s["builds"].get(b) or {}).get("numbers") or {}).get("size_mm") or {}).get("median")
            try:
                return float(v) if v is not None else None
            except (TypeError, ValueError):
                return None
        m0, m1 = median(before), median(bid)
        if not m0 or not m1 or abs(m1 - m0) / m0 <= MEDIAN_MOVED:
            return ""
        return (f"the whole mesh's median element size went from {m0:g} mm to {m1:g} mm "
                f"({'finer' if m1 < m0 else 'coarser'} overall): say it, and why, in the report")

    def _review_input(self, bid: str) -> dict[str, Any]:
        """What the review reads, straight from the record (never the engineer's thread): the user's words, the plan
        said, the build's settings and measured numbers with its worst elements, the mesh delivered before."""
        b = self.s["builds"][bid]
        before = self._last_delivered()
        return {"user_words_this_turn": self.t["words"], "picks": self.t.get("picks"),
                "conversation": [{k: m.get(k) for k in ("role", "text")} for m in self.s["chat"][-16:]],
                "plan_said": self.t["echo"], "build": bid, "settings": b.get("controls"),
                "mesh": b.get("numbers"), "product_check": b.get("final_check") or "passes",
                "carried_out": [x.get("note") for x in b.get("applied") or [] if x.get("done")],
                "not_carried_out": [x for x in b.get("applied") or [] if not x.get("done")],
                "mesh_delivered_before": before and {"build": before["build"], "elements": before["elements"],
                                                     "measured": before["measured"]}}

    async def _run_checker(self, bid: str) -> dict[str, Any]:
        b = self.s["builds"][bid]
        _id, mesh = self._mesh(bid)
        # THE CHECKER CHOOSES ITS OWN PICTURES from the same spot list and the part (Areen, 16 Dec)
        candidates = PS.brief(self._candidates(bid, mesh)) if mesh is not None else []
        k = {"n": 0}

        def look(show: list[Any]) -> tuple[list[str], dict[str, Any]]:
            k["n"] += 1
            return self._draw_views(bid, show, f"{bid}_review_{k['n']}") if mesh is not None else \
                ([], {"refused": "no mesh"})
        verdict = await CHK.judge(self.checker, review={**self._review_input(bid), "spots": candidates},
                                  lines=self.t["lines"], measured=b.get("measured") or {}, look=look)
        verdict["build"] = bid
        verdict["final_check"] = b.get("final_check") or []
        self.t["checks"].append(verdict)
        b["review"] = {k: verdict.get(k) for k in ("verdicts", "notes", "broken", "summary", "by")}
        b["verdicts"] = verdict["verdicts"]
        b["scores"] = {**ACC.scores(self.t["lines"], b.get("measured") or {}, verdict["verdicts"]),
                       "product_check": _check_miss(b.get("final_check") or []),
                       **({"layer_top_jump": b["jump_score"]} if b.get("jump_score") is not None else {})}
        if bid == self.t["best"]:
            self.t["best_scores"] = b["scores"]
        # a reopened run picks the best afresh now the checker has spoken on this build
        self.t["delivering_anyway"] = False
        return verdict

    async def _t_report(self, a, out):
        if self.t["phase"] != "must_report" and not (self.t.get("unchanged") and not self.t["builds"]):
            return {"refused": "decide deliver first: the review and the product's check go over the mesh first"}
        if self._lead_waits_for_report():
            # (a study worker that goes straight to report leaves its lead with nothing: asked once, never blocked)
            self.t["lead_report_asked"] = True
            return {"refused": "a study worker reports to its lead first: call report_to_lead with everything (a "
                               "short summary, every bad spot you found, what you fixed, what you left, and the "
                               "pictures of those spots), then report"}
        if not self.t.get("best"):
            await self._safety_build()
        message = str(a.get("message") or "").strip()
        if message:
            missing = NUM.unknown(message, self._allowed_numbers("report"))
            if missing:
                self.t["number_refusals"] += 1
                if self.t["number_refusals"] <= NUMBER_REFUSALS:
                    return {"refused": f"these numbers are not the delivered mesh's ({self.t.get('best')}), the "
                                       f"one before it's or in the part's facts: {', '.join(missing)}. The report "
                                       "describes the delivered mesh: quote its numbers (look_record), and another "
                                       "build of the part only by its #number from the Builds list (look_builds).",
                            "delivering": self._delivering(self.t.get("best") or "")}
                self.t.setdefault("unchecked_numbers", []).append({"message": message, "numbers": missing})
                message = ""
        if message:
            refused, message = self._claims(message, self.t.get("best"))
            if refused:
                return {**refused, "delivering": self._delivering(self.t.get("best") or "")}
        if message and self.t.get("best") and self._has_misses(self.t["best"]):
            # AN UNMET LINE IS NEVER SILENT, JUDGED BY THE REVIEW (shell lab runs, 16 Dec: "ready ... it passes" over
            # two failed lines; Areen: the AI judges, code passes data and holds the cap)
            delivering = self._delivering(self.t["best"])
            seen = await CHK.honest(self.checker, report=message, delivering=delivering) if self.checker else None
            self.t.setdefault("report_reviews", []).append(seen)
            if seen is not None and not seen["honest"]:
                if self.t.get("report_sendbacks", 0) < REPORT_SENDBACKS:
                    self.t["report_sendbacks"] = self.t.get("report_sendbacks", 0) + 1
                    return {"refused": "the review read your report against its verdict and sent it back: "
                                       + (seen["why"] or "it does not tell the user what did not pass"),
                            "delivering": delivering}
                self.t["report_unfixed"] = True
            elif seen is None:
                self.t["report_unfixed"] = True
        if not message and not self.t.get("best"):
            await self._safety_build()
        await self._deliver(out, message or self._fallback_words("report"))
        return {"delivered": self.t.get("best")}, [], True

    def _t_reply(self, a, out):
        if self.t["mode"] != "talk":
            return {"refused": "reply is for the conversation before Proceed; after a build, report"}
        message = str(a.get("message") or "").strip()
        if not message:
            return {"refused": "write the reply"}
        plan = str(a.get("plan") or "").strip()
        own = _expect(a)
        expect = self._measured_expect() or own        # (the card's count is the part's and the sizes', not a guess)
        t_check = time.monotonic()
        missing = NUM.unknown(message + ("\n" + plan if plan else ""), self._allowed_numbers("reply", [own, expect]))
        self.t["check_s"] = round(float(self.t.get("check_s") or 0.0) + time.monotonic() - t_check, 3)
        if missing:
            refused = self._numbers_refused(missing, "reply")
            if refused:
                return refused
            # out of refusals: none of the message goes out (a part of it reads as nonsense) - a reply built from the
            # record only, and the plan card keeps the plan it had
            said = message
            message = self._record_reply()
            plan = ""
            expect = None
            self.t.setdefault("unchecked_numbers", []).append({"message": said, "numbers": missing, "sent": message})
        refused, message = self._claims(message, self.s.get("delivered"))
        if refused:
            return refused
        # THE WORKSPACE'S OWN CHECKS OF A REPLY (ws_registry hook reply_check, engineer/ws_tools/lead_promises: no
        # promise of a later action with no room for it; a study's budget said in words)
        for got in WS.run_hooks("reply_check", self, message):
            if isinstance(got, dict) and got.get("refused"):
                return {"refused": str(got["refused"])}
            if isinstance(got, dict) and str(got.get("message") or "").strip():
                message = str(got["message"]).strip()
        refused, message = self._card_said(message, plan)
        if refused:
            return refused
        self._keep_expect(expect)
        if plan:
            self.s["card_plan"] = plan
            self.s["plan_to_build"] = True
            self.t["plan_given"] = True         # (the plan goes on the live card: engineer_chat._plan_card)
        elif self.s.get("delivered"):
            # PROCEED FOLLOWS WHAT IS SET, not whether the reply filled `plan` (live run 2, 15 Dec: five change plans
            # after a run said "Press Proceed to build" and none had a Proceed - the model left `plan` out): commands
            # that differ from the delivered mesh's are a change waiting to be built
            self.s["plan_to_build"] = self._change_waits()
        if self.t.get("running"):
            # (unsorted is a change: it waits for the card's Proceed, never touches the running build)
            about = str(a.get("about_run") or "")
            self.t["about_run"] = about if about in TL.ABOUT_RUN else "changes_plan"
        self.t["reply"] = message
        # CORRECTED (Areen, 17 Dec): the words that streamed are not the words kept - the page replaces the bubble with
        # the checked reply and says so
        if self._live is not None:
            self.t["corrected"] = self._live.differs(message)
        self._say(out, message)
        self.t["phase"] = "done"
        if self.on_reply is not None:
            try:
                self.on_reply("\n\n".join(m for m in out.messages if m.strip()))
            except Exception:      # noqa: BLE001 - shown at the turn's end instead
                logger.info("engineer: the reply was not shown early", exc_info=True)
        return {"said": True}, [], True

    def _card_waits(self) -> bool:
        """Whether a card waits for the user's Proceed on this part now (a tool may have put it up this turn). Unknown
        (no card store here) counts as yes: the check never refuses on a guess."""
        try:
            from meshpipeline.application import card_rule as CR
            return bool(CR.waiting(self.session_id))
        except Exception:  # noqa: BLE001 - LOCAL FIX, NEVER FATAL: the reply goes as it is
            logger.info("engineer: the card in front was not read - session=%s", self.session_id, exc_info=True)
            return True

    def _card_said(self, message: str, plan: str) -> tuple[dict[str, Any] | None, str]:
        """A reply that says a card waits when none does is sent back to the engineer: put it up with its tool, or say
        it without the card. Out of refusals, those sentences are taken out. A plan in this reply, or a change to the
        delivered mesh, puts its card up after the turn: that counts as a card."""
        if not _card_claims(message) or plan or (self.s.get("delivered") and self._change_waits()) \
                or self._card_waits():
            return None, message
        self.t["card_refusals"] = self.t.get("card_refusals", 0) + 1
        if self.t["card_refusals"] > CARD_REFUSALS:
            kept = without_card_claims(message)
            self.t.setdefault("unchecked_cards", []).append({"message": message, "sent": kept or NO_CARD_YET})
            return None, kept or NO_CARD_YET
        return {"refused": "no card is up: nothing waits for the user's Proceed, so never say it is on the card or "
                           "that Proceed starts it. Put it on the card first with its tool (extend_family adds a mesh "
                           "to a family the part has; propose_family, propose_study, propose_version; for one mesh, "
                           "the plan in reply), then say so. Or say it without the card."}, ""

    def _change_waits(self) -> bool:
        """Whether the commands (or the engine) now set differ from the delivered mesh's: a change to build."""
        b = self.s["builds"].get(self.s.get("delivered") or "") or {}
        if not b:
            return bool(self.s["controls"])
        return _effective(self.s["controls"]) != _effective(b.get("controls") or []) \
            or self.s["engine"] != (b.get("engine") or self.s["engine"])

    def _t_ask_user(self, a, out):
        q = str(a.get("question") or "").strip()
        if not q:
            return {"refused": "write the question"}
        refused, q = self._checked(q, "reply", instead=lambda: "Could you say a little more about what you want "
                                                               "from the mesh?")
        if refused:
            return refused
        self.t["question"] = q
        self.t["readings"] = a.get("readings") or []
        if a.get("proposed_engine"):
            self.s["proposed_engine"] = str(a["proposed_engine"])
        self._say(out, q)
        out.asked = True
        if self.t["best"]:
            self._mark_delivered(out)
        self.t["phase"] = "done"
        return {"asked": True}, [], True

    # ---------------------------------------------------------------------------------------- delivery and safety
    def _mark_delivered(self, out: TurnOutcome) -> None:
        best = self.t.get("best")
        if best:
            self.s["delivered"] = best
            self.t["delivered"] = best
            self.s["plan_to_build"] = False
            out.delivered = best
            b = self.s["builds"][best]
            out.mesh_path = b.get("mesh_path", "")
            # THE COMMANDS LEFT SET ARE THE DELIVERED MESH'S: the next change starts from what the user has, not from
            # a later try that was worse (the prompt tells the engineer these are the delivered mesh's settings)
            self.s["controls"] = [dict(c) for c in (b.get("controls") or [])]
            if b.get("engine"):
                self.s["engine"] = b["engine"]

    async def _deliver(self, out: TurnOutcome, message: str) -> None:
        if not self.t.get("best"):
            await self._safety_build()
        self._mark_delivered(out)
        # A MESH UNDER THE FLOOR IS NEVER SILENT: the report names where and how bad, else the code's own line says it
        missing = self._unnamed_floor(message, self.t.get("best"))
        if message and self.t.get("report_unfixed"):
            # the last resort: the review could not be reached, or its send-backs ran out - the code's own lines
            missing += self._miss_lines(self.t.get("best"))
        if missing:
            message = (message + " " + " ".join(missing)).strip()
        self.t["report"] = message
        self._say(out, message)
        self.t["phase"] = "done"

    async def _safety_build(self) -> None:
        """The user always gets a mesh: when nothing the engineer built worked, the part is meshed plainly at a
        twentieth of its size, and the report says so."""
        route = self._route() or self.routes.get(CAT.default_engine(self.purpose))
        if route is None:
            return
        sc = self._ensure_scene()
        size = round(sc.diag / 20.0, 4)
        controls = [{"id": "S1", "op": "size", "where": ["all"], "size_mm": size,
                     "sources": {"size_mm": {"from": "derived", "how": f"safety build: part size {sc.diag:g} mm / 20"}}}]
        bid = f"b{self.s['next_build']}"
        self.s["next_build"] += 1
        res = await asyncio.to_thread(route.build, self.dir, bid, controls, stall_s=self.caps.stall_s)
        rec = {**res.to_dict(), "engine": route.name, "controls": controls, "note": "safety build",
               "turn": len(self.s["turns"]), "safety": True}
        if res.ok and res.facts_path:
            mesh = MeshFacts(res.facts_path, res.arrays_path)
            self._volume_vs_cad(mesh.facts)
            self._gap_vs_cad(mesh)
            rec["measured"] = {ln["id"]: ACC.measure(ln, mesh, route.name) for ln in self.t.get("lines") or []}
            rec["numbers"] = self._numbers(mesh)
            rec["final_check"] = self._final_misses(rec, mesh)
            self.t["best"] = bid
            self.t["safety_build"] = bid
        self.s["builds"][bid] = rec
        self.t["builds"].append(bid)
        await self._after_build(bid)

    async def _force_report(self, out: TurnOutcome, why: str) -> None:
        self.t["phase"] = "must_report"
        self.t["stopped_by"] = why
        if not self.t.get("best"):
            await self._safety_build()
        lead = "This run has used its steps"
        if self.t.get("best"):
            note = (f"{lead}: write the report now for the best mesh ({self.t['best']}), saying what is met and what "
                    f"is not. It is the mesh the user gets: {json.dumps(self._delivering(self.t['best']), default=str)}")
        else:
            note = f"{lead}: write the report now: no mesh could be built; say plainly what failed."
        self.live.append({"role": "user", "content": note})

    def _record_reply(self) -> str:
        """A reply made only of record numbers, for when the engineer's own words could not be checked."""
        last = self._last_delivered()
        if last and last.get("elements"):
            return (f"The mesh you have now has {int(last['elements']):,} elements. I'll only quote numbers I have "
                    "measured: tell me what to change and I'll measure it before I say more.")
        if self.t.get("part_builds"):
            # (a family's or study's lead has no mesh of its own: the part's builds are where its numbers are)
            return ("I'll only quote numbers I have measured. Every build of this part is in the Builds list with "
                    "its measured numbers: ask me about any of them by its number.")
        return ("I'll only quote numbers I have measured. Tell me what you need from the mesh, or press Proceed and "
                "I'll build it and report the measured numbers.")

    def _fallback_words(self, why: str) -> str:
        best = self.t.get("best")
        if not best:
            return "I could not build a mesh for this part. Nothing was delivered."
        b = self.s["builds"][best]
        met: list[str] = []
        missed: list[str] = []
        for ln in self.t.get("lines") or []:
            v = (b.get("measured") or {}).get(ln["id"])
            ok = (b.get("verdicts") or {}).get(ln["id"], ACC.within(ln, v))
            said = f"{ln.get('says')} ({v if v is not None else 'not measured'})"
            if said not in met and said not in missed:     # one fact is said once, whoever wrote its line
                (met if ok is not False else missed).append(said)
        n = b.get("elements") or (b.get("numbers") or {}).get("elements") or (b.get("numbers") or {}).get("cells")
        words = [f"Delivered: {int(n):,} {'cells' if self.purpose == 'cfd' else 'elements'}, engine "
                 f"{b.get('engine')}." if n else f"Delivered: a mesh from engine {b.get('engine')}."]
        if b.get("safety"):
            words.append("The meshes asked for did not build, so this is a plain mesh of the whole part.")
        if met:
            words.append("Met: " + "; ".join(met) + ".")
        if missed:
            words.append("Not met: " + "; ".join(missed) + ".")
        for m in b.get("final_check") or []:
            words.append(self._floor_line(m))
        return " ".join(words)

    async def _fallback_end(self, out: TurnOutcome, why: str) -> None:
        self.t["stopped_by"] = why
        if self.t.get("mode") == "talk":
            self._say(out, "I couldn't answer just now. Please send that again.")
            self.t["phase"] = "done"
            return
        if not self.t.get("echo") and not self.t.get("builds"):
            if self.s.get("delivered"):
                self._say(out, "I couldn't work on this change just now; the mesh you have is unchanged. Please send "
                               "it again.")
                self.t["phase"] = "done"
                return
        if not self.t.get("best"):
            # (the plain mesh first: the words then say the mesh the user really gets, never "nothing was delivered"
            # beside a delivered one - the CFD lab run, 16 Dec)
            await self._safety_build()
        await self._deliver(out, self._fallback_words(why))


def _bar_key(line: Any) -> tuple | None:
    """What a checklist line measures and its bar; None for a line with no measure."""
    if not isinstance(line, dict) or not isinstance(line.get("measure"), dict):
        return None
    m = line["measure"]
    return (json.dumps(m, sort_keys=True, default=str), line.get("at_most"), line.get("at_least"))


def with_floor(lines: list[dict[str, Any]], floor: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Opus's checklist with the product floor added. A line of Opus's that measures the same thing to the same bar
    as a floor line is that line said twice ("Met: no inverted elements (0); no inverted elements (0)", lab of
    18 Dec): the floor's line stands for both."""
    ids = {f.get("id") for f in floor}
    bars = {k for k in map(_bar_key, floor) if k is not None}
    return [ln for ln in lines if ln.get("id") not in ids and _bar_key(ln) not in bars] + list(floor)
