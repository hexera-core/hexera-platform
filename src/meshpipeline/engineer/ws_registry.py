# Responsibility: THE WORKSPACE'S ONE PLUG-IN POINT FOR OPUS (workspace seam, package 00): every workspace package adds
#   its tools, its system-prompt text and its hooks here, from its own module in engineer/ws_tools/, so no shared import
#   list or shared tool list is ever edited by two packages.
# Owns: the registered tools (spec, lists, roles, handler), the prompt fragments, the hooks, load_all() (imports every
#   module of engineer/ws_tools), and emit_card / emit_view (a `card` or `view` push, then the matching hook).
# Boundaries: it decides nothing and measures nothing. A hook that raises is logged and skipped: one bad hook never ends a
#   turn, a run or a job. A tool handler may read only session.session_id, session.role, session.t (read only) and
#   session.brief; whatever it needs beyond that it reads from its own package's code.
# Collaborates with: engineer/tools.py (every(): registered tools at the end of the one list, sorted by name),
#   engineer/session.py (calls a registered handler when there is no _t_<name>; runs turn_context, between_calls,
#   after_build, turn_end), application/pipeline_run.py (job_end), contracts/chat_push.py (publish_event),
#   contracts/workspace.py (Card, ViewShow).
from __future__ import annotations

import asyncio
import importlib
import inspect
import logging
import pkgutil
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

#: the tool lists a registered tool may be in: a build turn's LOOK and ACT, a talk turn, while a run is going, and
#: while a build turn must write its report ("report")
LISTS = frozenset({"look", "act", "talk", "running", "report"})
#: who calls a tool or reads a prompt: the user's chat (the lead) or a study worker
ROLES = frozenset({"lead", "worker"})
#: every hook point (spec 5.1); a name outside this set is refused when registered. turn_facts runs at the start of
#: every turn, in every mode and for both roles: (session) -> items {key, text, build?, count?}, the part's facts as
#: they stand; the session says each item's text the first time it exists and again when it changes (_part_news)
HOOKS = frozenset({"turn_context", "turn_facts", "between_calls", "after_build", "job_end", "turn_end",
                   "card_emitted", "view_emitted", "study_round_done", "study_ended", "reply_check"})
#: the package load_all imports
TOOLS_PACKAGE = "meshpipeline.engineer.ws_tools"


@dataclass(frozen=True)
class Registered:
    spec: dict[str, Any]
    lists: frozenset[str]
    roles: frozenset[str]
    handler: Callable[..., Any]
    module: str

    @property
    def name(self) -> str:
        return str(self.spec["function"]["name"])


_tools: dict[str, Registered] = {}
_prompts: list[tuple[str, int, str, frozenset[str]]] = []
_hooks: dict[str, list[tuple[str, int, Callable[..., Any]]]] = {}
_seq = 0


def _next() -> int:
    global _seq
    _seq += 1
    return _seq


def _check(values: Any, allowed: frozenset[str], what: str) -> frozenset[str]:
    got = frozenset([values] if isinstance(values, str) else values or ())
    if not got or not got <= allowed:
        raise ValueError(f"ws_registry: {what} must be some of {sorted(allowed)}, got {sorted(got)}")
    return got


# ------------------------------------------------------------------------------------------------------------- tools
def tool(spec: dict[str, Any], *, lists=("talk",), roles=("lead",)):
    """Register handler(session, args) -> dict (it may be async) as an Opus tool. `spec` is what engineer/tools._tool()
    makes. `lists`: any of "look", "act", "talk", "running", "report" ("running" = allowed while a run is going,
    "report" = allowed after decide deliver, while the turn must write its report). `roles`: "lead"
    (the user's chat) and/or "worker" (a study worker). A name already taken by another module is refused."""
    name = str(((spec or {}).get("function") or {}).get("name") or "")
    if not name:
        raise ValueError("ws_registry: a tool spec needs function.name (engineer/tools._tool makes one)")
    in_lists = _check(lists, LISTS, "lists")
    for_roles = _check(roles, ROLES, "roles")

    def put(handler: Callable[..., Any]) -> Callable[..., Any]:
        module = str(getattr(handler, "__module__", "") or "")
        held = _tools.get(name)
        if held is not None and held.module != module:
            raise ValueError(f"ws_registry: the tool {name} is already registered by {held.module}")
        from meshpipeline.engineer import tools as TL
        if name in TL.names(TL.EVERY):
            raise ValueError(f"ws_registry: {name} is one of the engineer's own tools")
        _tools[name] = Registered(spec=spec, lists=in_lists, roles=for_roles, handler=handler, module=module)
        return handler

    return put


def tools(role: str = "lead") -> list[dict[str, Any]]:
    """The registered tools' specs for this role, sorted by name: the end of the one tool list (engineer/tools.every),
    so the cached prompt's order never changes between turns."""
    return [_tools[n].spec for n in sorted(_tools) if role in _tools[n].roles]


def registered(name: str) -> Registered | None:
    return _tools.get(str(name))


def allowed(entry: Registered, *, role: str, mode: str, running: bool) -> str:
    """Why this registered tool may not run now ("" = it may). `mode`: "talk" or "build" (session.t["mode"])."""
    if role not in entry.roles:
        return f"{entry.name} is not one of your tools"
    if running:
        return "" if "running" in entry.lists else \
            "a run is going: nothing can be set or planned now. Look, then answer with reply"
    if mode == "talk":
        return "" if entry.lists & {"talk", "look", "act"} else \
            "before Proceed you talk: answer with reply (the user presses Proceed to build)"
    return "" if entry.lists & {"look", "act"} else f"{entry.name} is for the chat, not a build"


async def call(entry: Registered, session: Any, args: dict[str, Any]) -> Any:
    got = entry.handler(session, args)
    if inspect.isawaitable(got):
        got = await got
    return got


# ------------------------------------------------------------------------------------------------------------ prompts
def prompt(text: str, *, roles=("lead",)) -> None:
    """A system-prompt fragment. Fragments are ordered by module name (then by the order a module adds them), so the
    prompt is the same every turn."""
    module = str(sys._getframe(1).f_globals.get("__name__", "") or "")
    for_roles = _check(roles, ROLES, "roles")
    text = str(text or "").strip()
    if not text:
        return
    _prompts[:] = [p for p in _prompts if not (p[0] == module and p[2] == text)]
    _prompts.append((module, _next(), text, for_roles))


def prompt_text(role: str = "lead") -> str:
    """Every fragment for this role, in module-name order, joined by blank lines ("" when none)."""
    return "\n\n".join(t for _m, _n, t, r in sorted(_prompts, key=lambda p: (p[0], p[1])) if role in r)


# -------------------------------------------------------------------------------------------------------------- hooks
def hook(name: str):
    """Register fn for a hook point (HOOKS). Hooks of one point run in module-name order; fn may be async."""
    if name not in HOOKS:
        raise ValueError(f"ws_registry: no hook point {name!r} (one of {sorted(HOOKS)})")

    def put(fn: Callable[..., Any]) -> Callable[..., Any]:
        module = str(getattr(fn, "__module__", "") or "")
        held = _hooks.setdefault(name, [])
        held[:] = [h for h in held if not (h[0] == module and getattr(h[2], "__qualname__", "") ==
                                           getattr(fn, "__qualname__", ""))]
        held.append((module, _next(), fn))
        return fn

    return put


def _ordered(name: str) -> list[Callable[..., Any]]:
    return [fn for _m, _n, fn in sorted(_hooks.get(name) or [], key=lambda h: (h[0], h[1]))]


def run_hooks(name: str, *args: Any) -> list:
    """Run every hook of this point with `args`; their results in order. A hook that raises is logged and skipped. An
    async hook is run to its end when no loop is running here; inside a running loop use run_hooks_async (the session's
    and the pipeline's own hook points do)."""
    out: list = []
    for fn in _ordered(name):
        try:
            got = fn(*args)
            if inspect.isawaitable(got):
                try:
                    asyncio.get_running_loop()
                except RuntimeError:
                    got = asyncio.run(_awaited(got))
                else:
                    if inspect.iscoroutine(got):
                        got.close()
                    logger.warning("ws_registry: the async hook %s.%s was skipped (called from a running loop "
                                   "through run_hooks)", getattr(fn, "__module__", ""), getattr(fn, "__name__", ""))
                    continue
            out.append(got)
        except Exception:  # noqa: BLE001 - one bad hook never ends a turn
            logger.warning("ws_registry: the %s hook %s.%s failed and was skipped", name,
                           getattr(fn, "__module__", ""), getattr(fn, "__name__", ""), exc_info=True)
    return out


async def job_ended(job_id: Any, session_id: Any) -> None:
    """The job_end hook point (application/pipeline_run at its final status, application/job_cancel after a cancel):
    every package's job_end hook with (job_id, session_id). Only for a job of a part; never raises."""
    if not session_id:
        return
    try:
        load_all()
        await run_hooks_async("job_end", str(job_id), str(session_id))
    except Exception:  # noqa: BLE001 - a job's end is already durable; a hook never touches it
        logger.warning("ws_registry: the job_end hooks did not run - job=%s", job_id, exc_info=True)


async def _awaited(aw: Any) -> Any:
    return await aw


async def run_hooks_async(name: str, *args: Any) -> list:
    """run_hooks for a caller inside a running loop: async hooks are awaited."""
    out: list = []
    for fn in _ordered(name):
        try:
            got = fn(*args)
            if inspect.isawaitable(got):
                got = await got
            out.append(got)
        except Exception:  # noqa: BLE001 - one bad hook never ends a turn
            logger.warning("ws_registry: the %s hook %s.%s failed and was skipped", name,
                           getattr(fn, "__module__", ""), getattr(fn, "__name__", ""), exc_info=True)
    return out


# -------------------------------------------------------------------------------------------------------------- pushes
def emit_card(session_id: str, card: dict[str, Any]) -> None:
    """A `card` push (contract 8.7) to the page watching this part, then the card_emitted hook. A card that is not the
    contract's shape is logged and not sent. Never raises."""
    _emit(session_id, "card", "card", card, "card_emitted")


def emit_view(session_id: str, show: dict[str, Any]) -> None:
    """A `view` push (contract 8.7): the page opens this window with these builds, colour and camera; then the
    view_emitted hook. A show that is not the contract's shape is logged and not sent. Never raises."""
    _emit(session_id, "view", "show", show, "view_emitted")


def _emit(session_id: str, status: str, field: str, body: dict[str, Any], after: str) -> None:
    from meshpipeline.contracts import chat_push
    from meshpipeline.contracts import workspace as W
    model = W.Card if field == "card" else W.ViewShow
    try:
        shaped = model.model_validate(body).model_dump(by_alias=True, mode="json", exclude_unset=True)
    except Exception:  # noqa: BLE001 - the page reads the same from the history
        logger.warning("ws_registry: a %s push was not sent (not the contract's shape) - session=%s", status,
                       session_id, exc_info=True)
        return
    chat_push.publish_event(str(session_id), status, {field: shaped})
    run_hooks(after, str(session_id), shaped)


# ------------------------------------------------------------------------------------------------------------- loading
_loaded: set[str] = set()


def load_all() -> None:
    """Import every module of engineer/ws_tools (each registers itself). A module that fails to import is logged and
    skipped: the others still load. Safe to call again; a module already imported is not imported twice."""
    try:
        pkg = importlib.import_module(TOOLS_PACKAGE)
    except Exception:  # noqa: BLE001 - no workspace tools is the engineer as it was
        logger.warning("ws_registry: %s did not import", TOOLS_PACKAGE, exc_info=True)
        return
    for info in sorted(pkgutil.iter_modules(pkg.__path__), key=lambda m: m.name):
        if info.name.startswith("_"):
            continue
        full = f"{TOOLS_PACKAGE}.{info.name}"
        if full in _loaded:
            continue
        try:
            importlib.import_module(full)
            _loaded.add(full)
        except Exception:  # noqa: BLE001 - one bad package never takes the others' tools away
            logger.warning("ws_registry: %s did not load; its tools and hooks are left out", full, exc_info=True)


def clear() -> None:
    """Forget everything registered (tests only)."""
    _tools.clear()
    _prompts.clear()
    _hooks.clear()
    _loaded.clear()


__all__ = ["HOOKS", "LISTS", "ROLES", "Registered", "allowed", "call", "clear", "emit_card", "emit_view", "hook",
           "load_all", "prompt", "prompt_text", "registered", "run_hooks", "run_hooks_async", "tool", "tools"]
