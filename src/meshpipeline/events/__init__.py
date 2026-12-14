# Responsibility: Define the closed public event vocabulary the browser is allowed to receive.
# Owns: the event types, the stage sequence, the tone set and the typed event constructors.
# Boundaries: vocabulary and construction only - no transport.
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final

# the pipeline stages a user sees, in order
STAGES: Final[tuple[str, ...]] = (
    "intake", "engine_select", "repair", "geometry_admission", "builder",
    "executor", "classifier", "reviewer", "outcome",
)

# the closed set of event types
STAGE:      Final = "stage"       # a stage became active
ATTEMPT:    Final = "attempt"     # a rebuild opened attempt N of M
NOTE:       Final = "note"        # a line written by a human, for a human
CHECK:      Final = "check"       # a validation result + what it proves
ACTION:     Final = "action"      # an agent took a step (a tool call), named in plain words
SEARCH:     Final = "search"      # an agent looked something up
SCREENSHOT: Final = "screenshot"  # the reviewer's view of the mesh
FILE:       Final = "file"        # a file the run produced, by name and size only
REASONING:  Final = "reasoning"   # an agent thought: ACTIVITY in safe mode, content in raw
RATIONALE:  Final = "rationale"   # the APPLICATION's own conclusion, both modes
TOOL_CALL:  Final = "tool_call"   # a tool was invoked
TOOL_RESULT: Final = "tool_result"  # …and what came back
MESHING:    Final = "meshing"     # the mesher started, with the engine's declared budget
MESHED:     Final = "meshed"      # the mesher finished, with the cell count
PLAN:       Final = "plan"        # the mesh the run will build: cells, wall layers, refinement
MESH_STAGE: Final = "mesh_stage"  # what the running mesher is doing now, as it reports it
NARRATE:    Final = "narrate"     # a step row or a commentary line, in plain words (contracts/narration)
MESH_PARTIAL: Final = "mesh_partial"  # a boundary surface of the mesh-so-far exists: where it is, and of which phase
REPAIR_PROGRESS: Final = "repair_progress"  # where the CAD repair is, in plain words (pipeline/repair_progress)
RECEIPT:   Final = "receipt"     # what a stage did, as rows of measured fact - including what it refused
VERDICT:    Final = "verdict"     # the reviewer's decision
CLOSING:    Final = "closing"     # the run's final word to the user

EVENT_TYPES: Final[frozenset[str]] = frozenset({
    STAGE, ATTEMPT, NOTE, CHECK, ACTION, SEARCH, FILE,
    SCREENSHOT, MESHING, MESHED, VERDICT, CLOSING,
    REASONING, RATIONALE, TOOL_CALL, TOOL_RESULT, PLAN, MESH_STAGE, NARRATE, RECEIPT,
    MESH_PARTIAL, REPAIR_PROGRESS,
})

#: Where a repair is, as `repair_progress` says it (CRS v5 beta spec "Contract").
REPAIR_PROGRESS_STAGES: Final[frozenset[str]] = frozenset({
    "checking", "repairing", "broader_repair", "verifying", "done",
})

# A reasoning operation's lifecycle. One id, one card, three possible ends.
REASONING_PHASES: Final[frozenset[str]] = frozenset({"started", "completed", "failed"})
TOOL_CALL_STATUSES: Final[frozenset[str]] = frozenset({"started", "blocked"})
TOOL_RESULT_STATUSES: Final[frozenset[str]] = frozenset({"success", "failure", "blocked"})

# What a FILE event may say happened. Closed: "wrote something" is not an account,
# and a verb nobody defined cannot be rendered honestly.
FILE_OPERATIONS: Final[frozenset[str]] = frozenset({
    "created", "updated", "generated", "packaged",
})

# CHAIN-OF-THOUGHT: was "NOT AN EVENT", now governed by PUBLIC_TRACE_MODE.
# The original decision was right for a single mode: the first live run put raw
# deliberation on screen - "The read_file is omitting content. Let me try listing
# the directory…" - which names a tool, shows a dead end, and is the model talking
# to ITSELF. Publishing that unconditionally was the wrong default and still is.
# What changed is that "publish" stopped being one question. A deployment now
# declares who its page is for:
#   safe (default)  reasoning is ACTIVITY. The event carries the fact that
#                   thinking happened, its measured duration, and its reported
#                   reasoning-token count. `content` is null and no reasoning
#                   text is ever WRITTEN to the public stream.
#   raw             reasoning is CONTENT, for a deployment that has explicitly
#                   acknowledged showing its workings - still scrubbed of
#                   secrets and of model/provider identity.
# The projection lives in ONE place (meshpipeline.trace.policy), not in the
# agents, and it runs again at egress so a raw backlog cannot be replayed to a
# safe reader. The agent's outward voice (msg.content -> NOTE) is unchanged, and
# reasoning is still captured for training regardless of what the page shows.

# a NOTE's tone. Not a log level - a log level says who should care (operator vs user);
# a tone says how the user should read it.
TONES: Final[frozenset[str]] = frozenset({"info", "warn", "error"})


@dataclass(frozen=True, slots=True)
class UiEvent:
    type:  str
    stage: str = ""
    data:  dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.type not in EVENT_TYPES:
            raise ValueError(f"{self.type!r} is not a user-facing event type")
        if self.stage and self.stage not in STAGES:
            raise ValueError(f"{self.stage!r} is not a pipeline stage")

    def wire(self) -> dict[str, Any]:
        return {"type": self.type, "stage": self.stage,
                "ts": datetime.now(UTC).isoformat(), **self.data}


# constructors: the ONLY way to make an event
def stage(name: str) -> UiEvent:
    return UiEvent(STAGE, name)


def attempt(stage_: str, n: int, of: int) -> UiEvent:
    return UiEvent(ATTEMPT, stage_, {"n": int(n), "of": int(of)})


def note(stage_: str, text: str, tone: str = "info") -> UiEvent:
    if tone not in TONES:
        raise ValueError(f"{tone!r} is not a tone")
    return UiEvent(NOTE, stage_, {"text": str(text), "tone": tone})


def check(stage_: str, statement: str, *, ok: bool, detail: str = "") -> UiEvent:
    # `detail`: what a check that did not pass measured, in the user's words with its number ("The 10-layer
    # stack stands on 26% of the wall ..."). Only sent when there is one.
    data: dict[str, Any] = {"statement": str(statement), "ok": bool(ok)}
    if detail:
        data["detail"] = str(detail)
    return UiEvent(CHECK, stage_, data)


def action(stage_: str, actions: list[str]) -> UiEvent:
    return UiEvent(ACTION, stage_, {"actions": [str(a) for a in actions]})


def search(stage_: str, query: str) -> UiEvent:
    return UiEvent(SEARCH, stage_, {"query": str(query)})


def screenshot(stage_: str, image_b64: str, caption: str = "", look: str = "") -> UiEvent:
    # `caption`: what the picture shows, in two to five plain words ("Wall, front", "Middle slice, x")
    # `look` (PIC-look1): "viewport" on a user's copy - see-through; the page paints the viewport's gradient behind it
    data: dict[str, Any] = {"image": image_b64}
    if caption:
        data["caption"] = str(caption)
    if look:
        data["look"] = str(look)
    return UiEvent(SCREENSHOT, stage_, data)


def file(stage_: str, display_path: str, byte_count: int,
         operation: str = "created") -> UiEvent:
    if operation not in FILE_OPERATIONS:
        raise ValueError(f"{operation!r} is not a file operation")
    rel = str(display_path).replace("\\", "/").strip().lstrip("/")
    parts = [seg for seg in rel.split("/") if seg not in ("", ".", "..")]
    if not parts:
        raise ValueError("a file event needs a workspace-relative path")
    n = int(byte_count)
    if n < 0:
        raise ValueError("byte_count cannot be negative")
    return UiEvent(FILE, stage_, {"display_path": "/".join(parts),
                                  "byte_count": n, "operation": operation,
                                  "status": "ok"})


# trace
# Every one of these is PROJECTED by meshpipeline.trace.policy before it becomes a
# UiEvent. The projection is what decides whether reasoning text, a real tool name,
# its arguments or an inspection image may appear - and it reads the mode from
# deployment settings, never from a caller. A producer therefore cannot publish
# more than its deployment allows even by passing more.


def reasoning(stage_: str, rid: str, agent: str, phase: str, *,
              duration_ms: int | None = None, token_count: int | None = None,
              content: str | None = None, status: str = "active") -> UiEvent:
    if phase not in REASONING_PHASES:
        raise ValueError(f"{phase!r} is not a reasoning phase")
    from meshpipeline.trace.policy import project_reasoning
    return UiEvent(REASONING, stage_, project_reasoning(
        {"id": rid, "agent": agent, "phase": phase, "status": status,
         "duration_ms": duration_ms, "token_count": token_count,
         "content": content}, _mode()))


def rationale(stage_: str, agent: str, conclusion: str, because: str = "") -> UiEvent:
    from meshpipeline.trace.sanitizer import scrub_text
    return UiEvent(RATIONALE, stage_, {
        "agent": scrub_text(str(agent), limit=64),
        "conclusion": scrub_text(str(conclusion), limit=600),
        "because": scrub_text(str(because), limit=1200)})


def tool_call(stage_: str, cid: str, agent: str, tool_name: str,
              arguments: object = None, status: str = "started") -> UiEvent:
    if status not in TOOL_CALL_STATUSES:
        raise ValueError(f"{status!r} is not a tool-call status")
    from meshpipeline.trace.policy import project_tool_call
    return UiEvent(TOOL_CALL, stage_, project_tool_call(
        {"id": cid, "agent": agent, "tool_name": tool_name,
         "arguments": arguments, "status": status}, _mode()))


def tool_result(stage_: str, rid: str, call_id: str, agent: str, tool_name: str,
                result: object = None, status: str = "success",
                duration_ms: int | None = None) -> UiEvent:
    if status not in TOOL_RESULT_STATUSES:
        raise ValueError(f"{status!r} is not a tool-result status")
    from meshpipeline.trace.policy import project_tool_result
    return UiEvent(TOOL_RESULT, stage_, project_tool_result(
        {"id": rid, "tool_call_id": call_id, "agent": agent,
         "tool_name": tool_name, "result": result, "status": status,
         "duration_ms": duration_ms}, _mode()))


def _mode() -> str:
    from meshpipeline.trace.policy import current_mode
    return current_mode()


def meshing(stage_: str, engine: str, budget_s: int, history: dict | None = None) -> UiEvent:
    # the browser shows `engine` as it is ("Engine: Cube mesh (snappyHexMesh)"), so it carries the words the user
    # reads - what the engine builds (WORD-tmp5, contracts/display_names.engine_builds) - never the key
    from meshpipeline.contracts.display_names import engine_builds
    data: dict = {"engine": engine_builds(str(engine)), "budget_s": int(budget_s)}
    if history:
        data["history"] = history
    return UiEvent(MESHING, stage_, data)


def meshed(stage_: str, cells: int | None = None, unit: str = "") -> UiEvent:
    # `unit`: what the count counts, in the user's word ("cells", "elements", "shell elements" -
    # contracts/narration.count_noun); absent, the browser says cells
    data: dict = {"cells": int(cells) if cells else None}
    if unit:
        data["unit"] = str(unit)
    return UiEvent(MESHED, stage_, data)


def cells_words(cells: int | float | None) -> str:
    """A cell count a person reads at a glance: 2.1M, 850k, 4,200."""
    n = int(cells or 0)
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M".replace(".0M", "M")
    if n >= 10_000:
        return f"{round(n / 1000)}k"
    return f"{n:,}"


def plan_words(cells: int | None, layers: int | None, refinements: list[str] | None) -> str:
    """The plan in one line: "about 2.1M cells, 5 wall layers, finer cells in the wake"."""
    bits = []
    if cells:
        bits.append(f"about {cells_words(cells)} cells")
    if layers is not None:
        bits.append("no wall layers" if int(layers) <= 0
                    else f"{int(layers)} wall layer{'s' if int(layers) != 1 else ''}")
    bits.extend(str(r).strip() for r in (refinements or []) if str(r).strip())
    return ", ".join(bits)


def plan(stage_: str, cells: int | None = None, layers: int | None = None,
         refinements: list[str] | None = None) -> UiEvent:
    from meshpipeline.trace.sanitizer import scrub_text
    refs = [scrub_text(str(r), limit=120) for r in (refinements or [])][:6]
    return UiEvent(PLAN, stage_, {
        "cells": int(cells) if cells else None,
        "layers": int(layers) if layers is not None else None,
        "refinements": refs, "summary": plan_words(cells, layers, refs)})


def mesh_stage(stage_: str, key: str, label: str) -> UiEvent:
    from meshpipeline.trace.sanitizer import scrub_text
    return UiEvent(MESH_STAGE, stage_, {"key": scrub_text(str(key), limit=40),
                                        "label": scrub_text(str(label), limit=120)})


def mesh_partial(stage_: str, phase: str, object_key: str) -> UiEvent:
    """A boundary surface of the mesh-so-far has been stored: which phase it is a frame of, and
    the object it is stored as.

    A POINTER, never the payload. A decimated boundary of a 2M-cell mesh is megabytes; the durable
    log is a replayed Redis list, and this codebase already refuses to put an image over 4 MB on
    the stream at all (trace/policy). The browser asks the API for the bytes, which is also what
    keeps a bucket URL - and therefore a bucket CORS rule - out of the page.

    `object_key` is scrubbed and length-bounded like every other string, and the route that serves
    it does not trust it: it matches it against what this job itself published.
    """
    from meshpipeline.trace.sanitizer import scrub_text
    return UiEvent(MESH_PARTIAL, stage_, {"phase": scrub_text(str(phase), limit=40),
                                          "object_key": scrub_text(str(object_key), limit=200)})


def narrate(stage_: str, kind: str, text: str, n: int | None = None, of: int | None = None,
            unit: str = "") -> UiEvent:
    """A step row (kind = the work) or a commentary line (kind "say"). The text has passed
    contracts/narration.plain already; it is scrubbed again here, as every free text is."""
    from meshpipeline.contracts.narration import KINDS
    from meshpipeline.trace.sanitizer import scrub_text
    if kind not in KINDS:
        raise ValueError(f"{kind!r} is not a narration kind")
    data: dict[str, Any] = {"kind": kind, "text": scrub_text(str(text), limit=240)}
    if n is not None:
        data["n"] = int(n)
    if of is not None:
        data["of"] = int(of)
    if unit:
        data["unit"] = scrub_text(str(unit), limit=24)
    return UiEvent(NARRATE, stage_, data)


def repair_progress(stage_: str, progress: dict[str, Any]) -> UiEvent:
    """Where the CAD repair is: `{"progress": {stage, problem_index, problem_total, problem_type,
    text}}` on the repair lane (CRS v5 beta spec "Contract").

    NESTED UNDER `progress` because the wire already spends the top-level `stage` on the pipeline
    lane ("repair"); the spec's `stage` (checking | repairing | broader_repair | verifying | done)
    is the repair's own, and must not overwrite the lane the console files the event under.

    The text has been made by pipeline/repair_progress from its own templates; it is checked
    against the leak guard (contracts/repair_plain) here once more and REFUSED (ValueError) rather
    than published if it names anything internal - the callers swallow the refusal, so a bad line
    is dropped, never shown.
    """
    from meshpipeline.contracts.repair_plain import leaks as _leaks
    from meshpipeline.trace.sanitizer import scrub_text

    step = str(progress.get("stage") or "")
    if step not in REPAIR_PROGRESS_STAGES:
        raise ValueError(f"{step!r} is not a repair progress stage")
    text = " ".join(str(progress.get("text") or "").split())
    if not text or _leaks(text):
        raise ValueError("a repair progress line must be plain words")

    def _count(value: Any) -> int | None:
        return None if value is None or isinstance(value, bool) else int(value)

    kind = progress.get("problem_type")
    result = progress.get("result")
    data = {"stage": step, "problem_index": _count(progress.get("problem_index")),
            "problem_total": _count(progress.get("problem_total")),
            "problem_type": None if kind is None else scrub_text(str(kind), limit=40),
            "text": scrub_text(text, limit=160)}
    # `problems_new`: a later check found that many problems the lane had not said yet (the total
    # grew by it), so the console says "Found 2 more problems" rather than a fresh total
    extra = {"result": result if result in ("fixed", "not_fixed", "left_as_is") else None,
             "problems_fixed": _count(progress.get("problems_fixed")),
             "problems_new": _count(progress.get("problems_new"))}
    # FLAT FOR THE CONSOLE, NESTED FOR THE CONTRACT: the same fields at the top level, the step
    # under `step` (the wire's `stage` stays the lane), and the spec's object whole in `progress`
    flat = {k: v for k, v in data.items() if k != "stage"}
    return UiEvent(REPAIR_PROGRESS, stage_, {**flat, **extra, "step": step,
                                             "progress": {**data, **extra}})


#: A receipt is a RECORD, not a report. Twelve rows is what a reader takes in without scrolling,
#: and each field is short because each one is a measured fact rather than prose.
MAX_RECEIPT_ROWS: Final = 12
MAX_RECEIPT_TITLE: Final = 40
MAX_RECEIPT_LABEL: Final = 60
MAX_RECEIPT_VALUE: Final = 40
MAX_RECEIPT_WHY: Final = 160


def receipt(stage_: str, title: str, rows: list[dict]) -> UiEvent:
    """What a stage did, row by row: the thing, its value, and - optionally - why.

    A row whose `label` or `why` fails the narration leak guard is DROPPED rather than published,
    exactly as a leaking narration line is; so is a row with a field over its limit (never cut short). `value` is exempt from the guard because it carries
    measured numbers and units (an underscore-free "2.4 mm", but also a bare count a regex meant
    for prose has no business judging); it is still scrubbed. A receipt whose rows all fall away
    still constructs - whether an empty receipt is worth sending is the caller's decision.
    """
    from meshpipeline.contracts.narration import leaks
    from meshpipeline.trace.sanitizer import scrub_text

    out: list[dict[str, Any]] = []
    for row in rows if isinstance(rows, (list, tuple)) else ():
        if not isinstance(row, dict):
            continue
        label = " ".join(str(row.get("label") or "").split())
        value = " ".join(str(row.get("value") or "").split())
        why = " ".join(str(row.get("why") or "").split())
        if not label or leaks(label) or (why and leaks(why)):
            continue
        # A ROW IS SHORT ENOUGH OR IT IS NOT SHOWN: one cut at its limit reached the page ending "…[truncated]" (the
        # run box's design row, 16 Nov)
        if len(label) > MAX_RECEIPT_LABEL or len(value) > MAX_RECEIPT_VALUE or len(why) > MAX_RECEIPT_WHY:
            continue
        item: dict[str, Any] = {"label": scrub_text(label, limit=MAX_RECEIPT_LABEL),
                                "value": scrub_text(value, limit=MAX_RECEIPT_VALUE)}
        if why:
            item["why"] = scrub_text(why, limit=MAX_RECEIPT_WHY)
        out.append(item)
        if len(out) >= MAX_RECEIPT_ROWS:
            break
    return UiEvent(RECEIPT, stage_, {"title": scrub_text(str(title), limit=MAX_RECEIPT_TITLE),
                                     "rows": out})


def verdict(stage_: str, verdict_: str, summary: str = "", rebuild: bool = False) -> UiEvent:
    # `rebuild`: the review asked for one more pass (a change the mesh can take). Whether one ran is the
    # run's to say: the page reads it from the attempts that follow.
    data: dict[str, Any] = {"verdict": str(verdict_), "summary": str(summary)}
    if rebuild:
        data["rebuild"] = True
    return UiEvent(VERDICT, stage_, data)


def closing(text: str, event_id: str = "") -> UiEvent:
    data: dict[str, Any] = {"text": str(text)}
    if event_id:
        data["event_id"] = str(event_id)
    return UiEvent(CLOSING, "", data)
