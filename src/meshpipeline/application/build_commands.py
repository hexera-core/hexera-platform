# Responsibility: THE BUILD COMMANDS A LEAD HANDS ITS WORKERS, IN THE ENGINEER'S OWN SHAPE (19 Dec, lab study runs:
#   Opus wrote a study point's commands as tool calls - {"tool": "set_size", "where": ["all"], "size_mm": 2.0} - the
#   worker read them as commands with no op, said "not carried out (op None)", and every build of the study was made
#   at the engine's defaults).
# Owns: reading one command in either shape into {"op": ...} (a tool call of the engineer's own set_* tools, flat or
#   with its args, becomes the command that tool adds), and the plain words that say the shape when one can't be read.
# Boundaries: shape only; it never checks or changes what a command asks (the worker's checker does that), and a
#   command already in the engineer's shape goes through as it is.
# Collaborates with: engineer/tools.py (the set_* tools and so the ops), application/study_lead.py (a study point's
#   brief), application/version_service.py (a family's commands), application/study_workers.py (the worker's record).
from __future__ import annotations

import functools
import json
from collections.abc import Iterable, Mapping
from typing import Any

#: the words that say the shape, for a command that could not be read
SHAPE = ("write each command as the engineer's build commands are written, with an op: {\"op\": \"size\", \"where\": "
         "[\"all\"], \"size_mm\": 2.5}, {\"op\": \"growth\", \"rate\": 1.3}, {\"op\": \"mesh_faces_as_one\", "
         "\"faces\": [\"F9\", \"F10\"]}; never as a tool call (\"tool\", \"cmd\" or \"args\")")

#: a tool whose command's op is not its name without set_ (engineer/session.py _t_set_automatic_refinement, rework)
_OPS = {"set_automatic_refinement": "auto_refinement", "rework_region": "rework"}
_NAME_KEYS = ("tool", "cmd", "command")
_ARG_KEYS = ("args", "arguments", "input", "parameters")


@functools.cache
def _tool_ops() -> dict[str, str]:
    """Each engineer set_* tool (and rework_region) -> the op of the command it adds."""
    from meshpipeline.engineer import tools as TL
    names = [str(t["function"]["name"]) for t in TL.ACT if isinstance(t, Mapping) and t.get("function")]
    return {n: _OPS.get(n) or n.removeprefix("set_") for n in names if n.startswith("set_") or n in _OPS}


def as_command(c: Any) -> dict[str, Any] | None:
    """One command in the engineer's shape, or None when it can't be read as one."""
    if not isinstance(c, Mapping):
        return None
    c = dict(c)
    if isinstance(c.get("op"), str) and c["op"]:
        return c
    call = c.get("function") if isinstance(c.get("function"), Mapping) else c
    name = next((str(call[k]) for k in (*_NAME_KEYS, "name") if isinstance(call.get(k), str) and call[k]
                 and (k != "name" or call is not c)), "")
    op = _tool_ops().get(name) or _tool_ops().get("set_" + name)
    if not op:
        return None
    args: Any = next((call[k] for k in _ARG_KEYS if call.get(k) is not None), {})
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return None
    if not isinstance(args, Mapping):
        return None
    rest = {k: v for k, v in c.items() if k not in (*_NAME_KEYS, *_ARG_KEYS, "function", "op")}
    return {"op": op, **rest, **dict(args)}


def as_commands(items: Iterable[Any]) -> tuple[list[dict[str, Any]], list[Any]]:
    """(the commands in the engineer's shape, the items that could not be read as one)."""
    good, bad = [], []
    for c in items or []:
        got = as_command(c)
        (good if got is not None else bad).append(got if got is not None else c)
    return good, bad


def not_read(bad: list[Any]) -> str:
    """The plain refusal for commands that could not be read."""
    return f"{len(bad)} command(s) could not be read ({json.dumps(bad, default=str)[:240]}): {SHAPE}"


#: the schema of one command, for a lead tool's `commands` items
ITEM = {"type": "object", "required": ["op"], "properties": {"op": {
    "type": "string", "description": "the command's op, as the engineer's build commands are written: size, "
    "graded_size, growth, elements, optimise, small_features, mesh_faces_as_one, layers, ... with the same fields the "
    "set_* tool takes, e.g. {\"op\": \"size\", \"where\": [\"all\"], \"size_mm\": 2.5}. Never a tool call"}}}

__all__ = ["ITEM", "SHAPE", "as_command", "as_commands", "not_read"]
