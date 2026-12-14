# Responsibility: One meshing job's engineer: the continuous conversation (first words to delivery, and every change sent back), its tools carried out, the bar locked before each first build, the best mesh kept, the checker run before delivery, and the safety caps.
# Owns: session.json (the thread, the commands, the builds, every decision with its reasoning) under the run folder.
# Boundaries: the model decides what was meant and what to do; this code measures, carries commands out, refuses only
#             what no mesher can take or what breaks the order (say the plan before building; the bar is locked), and
#             makes sure the user always gets a mesh. It never reads the user's words for meaning.
# Collaborates with: engineer/tools.py, engineer/controls.py, engineer/acceptance.py, engineer/checker.py, engineer/routes/*.
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from meshpipeline.contracts.model_inference import ModelRoundResult, assistant_turn, tool_result_turn
from meshpipeline.engineer import acceptance as ACC
from meshpipeline.engineer import catalog as CAT
from meshpipeline.engineer import checker as CHK
from meshpipeline.engineer import pictures as PIC
from meshpipeline.engineer import prompts as PR
from meshpipeline.engineer import tools as TL
from meshpipeline.engineer.controls import Checker
from meshpipeline.engineer.mesh_facts import MeshFacts
from meshpipeline.engineer.routes.base import BuildResult, write_json
from meshpipeline.engineer.scene import Scene, named_camera, view_basis

logger = logging.getLogger(__name__)

#: pictures kept in the live thread (older ones are replaced by a line saying LOOK again)
LIVE_PICTURES = 2


@dataclass
class Caps:
    """The backstop for a confused model - not the decision. The engineer decides when to stop."""

    rebuilds: int = 4
    checker_sendbacks: int = 2
    time_budget_s: float = 2700.0
    build_budget_s: float = 1800.0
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


def _plain_yes(words: str) -> bool | None:
    """The intake's one consent reader (kept guard: a plain yes binds to what was proposed). None when unavailable."""
    try:
        from meshpipeline.agents.intake import consent
    except Exception:      # noqa: BLE001 - the guard is skipped, never the turn
        return None
    try:
        return bool(consent.is_yes(words))
    except Exception:      # noqa: BLE001
        return None


class EngineerSession:
    def __init__(self, run_dir: str | Path, *, purpose: str, routes: dict[str, Any], engineer, checker,
                 caps: Caps | None = None, clock: Callable[[], float] = time.monotonic):
        self.dir = Path(run_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.purpose = purpose
        self.routes = routes
        self.engineer = engineer
        self.checker = checker
        self.caps = caps or Caps()
        self.clock = clock
        self.path = self.dir / "session.json"
        if self.path.exists():
            self.s: dict[str, Any] = json.loads(self.path.read_text(encoding="utf-8"))
        else:
            self.s = {"purpose": purpose, "engine": CAT.default_engine(purpose), "engine_as_asked": False,
                      "messages": [], "said": [], "looks": {}, "controls": [], "next_control": 1, "builds": {},
                      "next_build": 1, "turns": [], "delivered": None, "proposed_engine": None}
        self.scene: Scene | None = None
        self.t: dict[str, Any] = {}
        self.live: list[dict[str, Any]] = []
        #: called with each line the user reads, as soon as it is written (the live chat); None = read at the end
        self.on_say: Callable[[str], Awaitable[None]] | None = None
        self._said_upto = 0

    # ------------------------------------------------------------------------------------------------ persistence
    def save(self) -> None:
        self.s["messages"] = [self._without_pictures(m) for m in self.live] if self.live else self.s["messages"]
        write_json(self.path, self.s)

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

    def _trim_pictures(self) -> None:
        seen = 0
        for i in range(len(self.live) - 1, -1, -1):
            m = self.live[i]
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

    def _mesh(self, ref: str | None) -> tuple[str | None, MeshFacts | None]:
        """A build's measured mesh: 'latest' (this turn's newest, else the delivered one), 'best', 'delivered', or
        an id."""
        builds = self.s["builds"]
        this_turn = list(self.t.get("builds") or []) if self.t else []
        ref = ref or "latest"
        if ref == "latest":
            bid = this_turn[-1] if this_turn else self.s.get("delivered")
        elif ref == "best":
            bid = (self.t.get("best") if self.t else None) or self.s.get("delivered")
        elif ref == "delivered":
            bid = self.s.get("delivered")
        else:
            bid = ref
        b = builds.get(str(bid)) if bid else None
        if not b or not b.get("ok") or not b.get("facts_path"):
            return bid, None
        return str(bid), MeshFacts(b["facts_path"], b.get("arrays_path"))

    # ------------------------------------------------------------------------------------------------------- turn
    async def turn(self, words: str, *, picks: list[dict[str, Any]] | None = None,
                   camera: dict[str, Any] | None = None) -> TurnOutcome:
        sc = self._ensure_scene()
        self.s["said"].append(words)
        before = None
        if self.s.get("delivered"):
            b = self.s["builds"].get(self.s["delivered"], {})
            before = {"build": self.s["delivered"], "elements": b.get("elements"), "engine": b.get("engine")}
        self.t = {"words": words, "picks": [sc.describe_pick(p) for p in picks or []], "camera": camera,
                  "started": self.clock(), "echo": "", "lines": [], "locked": "", "builds": [], "rebuilds": 0,
                  "sendbacks": 0, "decisions": [], "checks": [], "best": None, "best_scores": None,
                  "phase": "working", "report": "", "question": "", "proposed_engine": self.s.get("proposed_engine"),
                  "messages": [], "nudges": 0, "rounds": 0, "warnings": []}
        if not self.s["messages"]:
            header = (f"Job: {self.purpose.upper()} mesh. The part: {json.dumps(sc.summary())}. "
                      f"Engine now: {self.s['engine']} (the default for {self.purpose.upper()}; "
                      "change it with set_engine when the user's meaning calls for another).")
            self.live = [{"role": "system", "content": PR.ENGINEER}, {"role": "user", "content": header}]
        else:
            self.live = list(self.s["messages"])
        self.live.append({"role": "user", "content": PR.turn_text(words, self.t["picks"], camera is not None,
                                                                   before)})
        out = TurnOutcome()
        self._said_upto = 0
        try:
            await self._run(out)
            await self._flush(out)
        finally:
            self.s["turns"].append({k: v for k, v in self.t.items() if k not in ("started",)})
            self.save()
        out.record = self.s["turns"][-1]
        return out

    async def _run(self, out: TurnOutcome) -> None:
        while True:
            if self.t["phase"] == "done":
                break
            self.t["rounds"] += 1
            over_time = self._elapsed() > self.caps.time_budget_s
            if (over_time or self.t["rounds"] > self.caps.rounds) and self.t["phase"] != "must_report":
                await self._force_report(out, "time" if over_time else "rounds")
                continue
            tools = TL.REPORT_ONLY if self.t["phase"] == "must_report" else TL.ALL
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
                self.live.append({"role": "user", "content": "Use your tools: carry on, ask_user to ask, or report "
                                                             "to deliver."})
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

    async def _ask_engineer(self, tools: list[dict[str, Any]]) -> ModelRoundResult | None:
        for _attempt in range(2):
            try:
                reply = await self.engineer(self.live, tools)
            except Exception:      # noqa: BLE001 - retried once, then the run ends with the best mesh
                logger.warning("engineer: the model call failed", exc_info=True)
                continue
            if reply.ok:
                return reply
        return None

    # ------------------------------------------------------------------------------------------------------ tools
    async def _call(self, name: str, a: dict[str, Any], out: TurnOutcome) -> tuple[dict[str, Any], list[str], bool]:
        handler = getattr(self, f"_t_{name}", None)
        if handler is None:
            return {"refused": f"no tool {name}"}, [], False
        if self.t["phase"] == "must_report" and name != "report":
            return {"refused": "write the report now (report)"}, [], False
        try:
            got = handler(a, out)
            if asyncio.iscoroutine(got):
                got = await got
        except Exception as exc:      # noqa: BLE001 - a tool error goes back to the model, never ends the run
            return {"error": f"{type(exc).__name__}: {exc}"}, [], False
        if isinstance(got, tuple):
            return got
        return got, [], False

    # LOOK -------------------------------------------------------------------------------------------------------
    def _t_look_parts(self, a, out):
        basis = self._basis(a.get("camera"))
        return {"look": self._look_id("look_parts", a), "view": basis["source"],
                "parts": self._ensure_scene().parts(basis)}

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
            bid, mesh = self._mesh(a.get("build"))
            if mesh is None:
                return {"refused": "no built mesh to show yet"}
        png, info = PIC.render(self._ensure_scene(), basis, mesh=mesh, highlight=a.get("highlight"),
                               label=a.get("label") or "parts")
        lid = self._look_id("look_picture", a)
        (self.dir / "pictures").mkdir(exist_ok=True)
        (self.dir / "pictures" / f"{lid}.png").write_bytes(png)
        return {"look": lid, "build": bid, **info}, [PIC.data_url(png)], False

    def _t_look_mesh_sizes(self, a, out):
        bid, mesh = self._mesh(a.get("build"))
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
        return {"look": self._look_id("look_engines", a), "now": self.s["engine"],
                "engines": [{**e, "connected": e["engine"] in self.routes or e["engine"] == "shell"}
                            for e in CAT.describe(self.purpose)]}

    # ACT --------------------------------------------------------------------------------------------------------
    def _checker(self) -> Checker:
        sc = self._ensure_scene()
        return Checker(sc.exists, sc.diag, self.s["said"], set(self.s["looks"]), CAT.ENGINES)

    def _add(self, control: dict[str, Any]) -> dict[str, Any]:
        problems, warnings = self._checker().review(control)
        if problems:
            return {"refused": problems}
        control = {"id": f"C{self.s['next_control']}", **control}
        self.s["next_control"] += 1
        self.s["controls"].append(control)
        self.t["warnings"] += warnings
        return {"set": control["id"], "warnings": warnings, "commands_now": len(self.s["controls"])}

    def _t_set_size(self, a, out):
        return self._add({"op": "size", "where": a.get("where"), "size_mm": a.get("size_mm"),
                          "sources": a.get("sources")})

    def _t_set_graded_size(self, a, out):
        c = {"op": "graded_size", "from": a.get("from"), "near_mm": a.get("near_mm"), "far_mm": a.get("far_mm"),
             "over_mm": a.get("over_mm"), "sources": a.get("sources")}
        if a.get("within"):
            c["within"] = a["within"]
        return self._add(c)

    def _t_set_expression_size(self, a, out):
        c = {"op": "expression_size", "expression": a.get("expression"), "sources": a.get("sources")}
        if a.get("within"):
            c["within"] = a["within"]
        return self._add(c)

    def _t_set_automatic_refinement(self, a, out):
        c = {"op": "auto_refinement", "on": a.get("on"), "where": a.get("where") or ["all"],
             "sources": a.get("sources") or {}}
        for key in ("points_per_circle", "elements_through_thickness"):
            if a.get(key) is not None:
                c[key] = a[key]
        return self._add(c)

    def _t_set_layers(self, a, out):
        c = {"op": "layers", "where": a.get("where"), "count": a.get("count"), "sources": a.get("sources") or {}}
        for key in ("first_mm", "growth", "total_mm"):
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

    def _t_set_count_target(self, a, out):
        return self._add({"op": "count_target", "elements": a.get("elements"), "sources": a.get("sources")})

    def _t_set_engine(self, a, out):
        name = str(a.get("engine") or "")
        proposed = self.t.get("proposed_engine")
        if proposed and name != proposed and _plain_yes(self.t["words"]):
            return {"refused": f"the user answered a plain yes to the engine you proposed ({proposed}); that yes "
                               f"binds to {proposed}"}
        routes = set(self.routes) | {"shell"}
        ok, why = CAT.check_choice(name, self.purpose, routes)
        if not ok:
            return {"refused": why}
        self.s["engine"] = name
        self.s["engine_as_asked"] = bool(a.get("as_asked"))
        self.s["proposed_engine"] = None
        self.t["engine_meaning"] = str(a.get("meaning") or "")
        return {"engine": name, "plan_line": CAT.line(name, bool(a.get("as_asked")))}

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
        self.t["echo"] = message
        self.t["lines"] = lines
        self.t["messages"].append(message)
        out.messages.append(message)
        return {"said": True, "next": "set any commands still missing, then build"}

    async def _t_build(self, a, out):
        if not self.t["echo"]:
            return {"refused": "say the plan first (state_plan): the user reads it before the run"}
        if self.s["engine"] == "shell":
            out.handoff = {"route": "shell", "words": list(self.s["said"]), "picks": self.t["picks"]}
            self.t["handoff"] = out.handoff
            self.t["phase"] = "done"
            return {"handed_over": "the shell route takes the job with the user's words unchanged"}, [], True
        route = self._route()
        if route is None:
            return {"refused": f"{self.s['engine']} is not connected here; set_engine to a connected one"}
        if self.t["builds"]:
            if self.t["rebuilds"] >= self.caps.rebuilds:
                return {"refused": f"no rebuilds left (at most {self.caps.rebuilds} per turn): decide deliver"}
            last = self.s["builds"][self.t["builds"][-1]]
            if last.get("controls") == self.s["controls"] and last.get("engine") == self.s["engine"]:
                return {"refused": f"nothing changed since {self.t['builds'][-1]}: change a command, or deliver"}
            if not self.t.get("rebuild_decided"):
                return {"refused": "decide first (decide action=rebuild, with your reasoning)"}
            self.t["rebuilds"] += 1
        self.t["rebuild_decided"] = False
        if not self.t["locked"]:
            self.t["locked"] = ACC.digest(self.t["lines"])
        bid = f"b{self.s['next_build']}"
        self.s["next_build"] += 1
        left = max(60.0, self.caps.time_budget_s - self._elapsed())
        res: BuildResult = await asyncio.to_thread(route.build, self.dir, bid, [dict(c) for c in self.s["controls"]],
                                                   budget_s=min(self.caps.build_budget_s, left))
        rec = {**res.to_dict(), "engine": self.s["engine"], "controls": [dict(c) for c in self.s["controls"]],
               "note": str(a.get("note") or ""), "turn": len(self.s["turns"])}
        measured: dict[str, Any] = {}
        before: dict[str, Any] = {}
        if res.ok and res.facts_path:
            mesh = MeshFacts(res.facts_path, res.arrays_path)
            measured = {ln["id"]: ACC.measure(ln, mesh, self.s["engine"]) for ln in self.t["lines"]}
            _pid, prev = self._mesh("delivered")
            if prev is not None:
                prev_engine = self.s["builds"].get(self.s["delivered"], {}).get("engine", "")
                before = {ln["id"]: ACC.measure(ln, prev, prev_engine) for ln in self.t["lines"]}
            scores = ACC.scores(self.t["lines"], measured, None)
            rec.update(measured=measured, before=before, scores=scores)
            if self.t["best"] is None or ACC.better(scores, self.t["best_scores"]):
                self.t["best"], self.t["best_scores"] = bid, scores
        self.s["builds"][bid] = rec
        self.t["builds"].append(bid)
        lines = [{"id": ln["id"], "says": ln.get("says"), "measured": measured.get(ln["id"]),
                  "inside_its_bar": ACC.within(ln, measured.get(ln["id"])),
                  **({"before": before.get(ln["id"])} if ln["id"] in before else {})} for ln in self.t["lines"]]
        return {"build": bid, "ok": res.ok, "error": res.error, "engine": self.s["engine"], "seconds": res.seconds,
                "elements": res.elements, "not_carried_out": [x for x in res.applied if not x.get("done")],
                "carried_out": [x.get("note") for x in res.applied if x.get("done")], "lines": lines,
                "best_so_far": self.t["best"], "seconds_this_turn": round(self._elapsed(), 1),
                "rebuilds_left": self.caps.rebuilds - self.t["rebuilds"],
                "next": "check your own work (look_mesh_sizes, look_picture show=mesh), then decide"}

    async def _t_decide(self, a, out):
        if not self.t["builds"]:
            return {"refused": "build first"}
        decision = {k: a.get(k) for k in ("action", "how_far_off", "likely_gain", "build_time", "user_waited",
                                          "same_fix_failed_before", "why")}
        decision.update(after=self.t["builds"][-1], best=self.t["best"], seconds=round(self._elapsed(), 1))
        self.t["decisions"].append(decision)
        if a.get("action") == "rebuild":
            if self.t["rebuilds"] >= self.caps.rebuilds:
                return {"refused": f"no rebuilds left (at most {self.caps.rebuilds}): decide deliver"}
            self.t["rebuild_decided"] = True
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
        if not failed:
            self.t["phase"] = "must_report"
            return {"checker": "passed every line", "build": best, "summary": verdict.get("summary"),
                    "delivering": self._delivering(best), "next": "write the report (report)"}
        if self.t["sendbacks"] < self.caps.checker_sendbacks and self.t["rebuilds"] < self.caps.rebuilds \
                and not self.t.get("delivering_anyway"):
            self.t["sendbacks"] += 1
            self.t["delivering_anyway"] = True
            return {"checker": "failed", "build": best, "failed": rows, "summary": verdict.get("summary"),
                    "next": "decide again: rebuild to fix it, or deliver and tell them what is not met"}
        self.t["phase"] = "must_report"
        return {"checker": "failed", "build": best, "failed": rows, "delivering": self._delivering(best),
                "next": "deliver this mesh: write the report, saying what is not met and the closest thing done"}

    def _delivering(self, bid: str) -> dict[str, Any]:
        """What the user gets - the one build the report must describe (its numbers, not another build's)."""
        b = self.s["builds"].get(str(bid)) or {}
        order = next((int(c.get("order") or 1) for c in reversed(b.get("controls") or [])
                      if c.get("op") == "elements"), 1)
        return {"build": bid, "elements": b.get("elements"), "element_order": order, "engine": b.get("engine"),
                "measured": b.get("measured") or {}, "verdicts": b.get("verdicts") or {}, "notes": b.get("notes") or [],
                "rule": "the report describes THIS mesh only - it is the one the user gets; numbers from other "
                        "builds are history and may be mentioned only as what was tried"}

    async def _run_checker(self, bid: str) -> dict[str, Any]:
        b = self.s["builds"][bid]
        _id, mesh = self._mesh(bid)
        pictures = []
        if mesh is not None:
            sc = self._ensure_scene()
            places = sorted({str(r) for ln in self.t["lines"] for key in ("where", "to")
                             for r in (ln.get("measure") or {}).get(key) or [] if isinstance(r, str) and r != "all"})
            for basis in ([view_basis(self.t["camera"], sc.box)] if self.t.get("camera") else []) + \
                    [view_basis(None, sc.box)]:
                png, _info = PIC.render(sc, basis, mesh=mesh, highlight=places, label=["parts", *places])
                pictures.append(PIC.data_url(png))
        verdict = await CHK.judge(self.checker, said=list(self.s["said"]), plan_message=self.t["echo"],
                                  lines=self.t["lines"], measured=b.get("measured") or {}, before=b.get("before"),
                                  pictures=pictures)
        verdict["build"] = bid
        self.t["checks"].append(verdict)
        b["verdicts"] = verdict["verdicts"]
        b["scores"] = ACC.scores(self.t["lines"], b.get("measured") or {}, verdict["verdicts"])
        if bid == self.t["best"]:
            self.t["best_scores"] = b["scores"]
        # a reopened run picks the best afresh now the checker has spoken on this build
        self.t["delivering_anyway"] = False
        return verdict

    async def _t_report(self, a, out):
        if self.t["phase"] != "must_report":
            return {"refused": "decide deliver first: the checker double-checks the mesh before it goes out"}
        await self._deliver(out, str(a.get("message") or "").strip() or self._fallback_words("report"))
        return {"delivered": self.t.get("best")}, [], True

    def _t_ask_user(self, a, out):
        q = str(a.get("question") or "").strip()
        if not q:
            return {"refused": "write the question"}
        self.t["question"] = q
        self.t["readings"] = a.get("readings") or []
        if a.get("proposed_engine"):
            self.s["proposed_engine"] = str(a["proposed_engine"])
        out.messages.append(q)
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
            out.delivered = best
            out.mesh_path = self.s["builds"][best].get("mesh_path", "")

    async def _deliver(self, out: TurnOutcome, message: str) -> None:
        if not self.t.get("best"):
            await self._safety_build()
        self._mark_delivered(out)
        self.t["report"] = message
        self.t["messages"].append(message)
        out.messages.append(message)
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
        res = await asyncio.to_thread(route.build, self.dir, bid, controls, budget_s=self.caps.build_budget_s)
        rec = {**res.to_dict(), "engine": route.name, "controls": controls, "note": "safety build",
               "turn": len(self.s["turns"]), "safety": True}
        if res.ok and res.facts_path:
            mesh = MeshFacts(res.facts_path, res.arrays_path)
            rec["measured"] = {ln["id"]: ACC.measure(ln, mesh, route.name) for ln in self.t.get("lines") or []}
            self.t["best"] = bid
            self.t["safety_build"] = bid
        self.s["builds"][bid] = rec
        self.t["builds"].append(bid)

    async def _force_report(self, out: TurnOutcome, why: str) -> None:
        self.t["phase"] = "must_report"
        self.t["stopped_by"] = why
        if not self.t.get("best"):
            await self._safety_build()
        lead = "Time is up for this run" if why == "time" else "This run has used its steps"
        if self.t.get("best"):
            note = (f"{lead}: write the report now for the best mesh ({self.t['best']}), saying what is met and what "
                    f"is not. It is the mesh the user gets: {json.dumps(self._delivering(self.t['best']), default=str)}")
        else:
            note = f"{lead}: write the report now: no mesh could be built; say plainly what failed."
        self.live.append({"role": "user", "content": note})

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
            (met if ok is not False else missed).append(f"{ln.get('says')} ({v if v is not None else 'not measured'})")
        words = [f"Delivered: {b.get('elements', 0):,} elements, engine {b.get('engine')}."]
        if b.get("safety"):
            words.append("The meshes asked for did not build, so this is a plain mesh of the whole part.")
        if met:
            words.append("Met: " + "; ".join(met) + ".")
        if missed:
            words.append("Not met: " + "; ".join(missed) + ".")
        return " ".join(words)

    async def _fallback_end(self, out: TurnOutcome, why: str) -> None:
        self.t["stopped_by"] = why
        if not self.t.get("echo") and not self.t.get("builds"):
            if self.s.get("delivered"):
                msg = "I couldn't work on this change just now; the mesh you have is unchanged. Please send it again."
                self.t["messages"].append(msg)
                out.messages.append(msg)
                self.t["phase"] = "done"
                return
        await self._deliver(out, self._fallback_words(why))
