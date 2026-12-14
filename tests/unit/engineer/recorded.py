# Responsibility: Helpers for the engineer's recorded-reply tests: replies that read numbers back from tool results, a checker that passes or always complains, and a session on a synthetic part.
# Boundaries: test helpers only.
# Collaborates with: meshpipeline.engineer.ports (Recorded, reply), tests/unit/engineer/test_*.py.
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from meshpipeline.engineer.ports import Recorded, last_tool_result, reply
from meshpipeline.engineer.routes.gmsh_fea import GmshFea
from meshpipeline.engineer.session import Caps, EngineerSession

QUALITY = [{"id": "Q1", "says": "no inverted elements", "kind": "quality", "measure": {"what": "inverted"},
            "at_most": 0},
           {"id": "Q2", "says": "worst element shape at least 0.1", "kind": "quality",
            "measure": {"what": "min_quality"}, "at_least": 0.1}]


def user(quote: str) -> dict[str, Any]:
    return {"from": "user", "quote": quote}


def measured(look: str) -> dict[str, Any]:
    return {"from": "measured", "look": look}


def derived(how: str) -> dict[str, Any]:
    return {"from": "derived", "how": how}


def decide(action: str = "deliver", why: str = "every line is inside its bar") -> tuple[str, dict[str, Any]]:
    return ("decide", {"action": action, "how_far_off": "see the lines", "likely_gain": "small",
                       "build_time": "about 10 s per build", "user_waited": "under a minute",
                       "same_fix_failed_before": "no", "why": why})


def locked_ids(messages: list[dict[str, Any]]) -> list[str]:
    text = messages[-1]["content"][0]["text"]
    rows = json.loads(text.split("measured numbers:\n", 1)[1].split("\n\nPictures", 1)[0])
    return [r["id"] for r in rows]


def checker_passes() -> Recorded:
    def ok(messages):
        return reply(("verdict", {"lines": [{"id": i, "pass": True, "measured": "ok"} for i in locked_ids(messages)],
                                  "summary": "all met"}))
    return _Repeat(ok)


def checker_always_fails() -> Recorded:
    def bad(messages):
        return reply(("verdict", {"lines": [{"id": i, "pass": False, "measured": "?", "note": "not good enough"}
                                            for i in locked_ids(messages)], "summary": "nothing is right"}))
    return _Repeat(bad)


class _Repeat(Recorded):
    """A checker that answers every call with the same rule."""

    def __init__(self, rule):
        super().__init__([])
        self.rule = rule

    async def __call__(self, messages, tools):
        self.requests.append(([dict(m) for m in messages], [t["function"]["name"] for t in tools]))
        return self.rule(messages)


def session(folder: Path, cad: Path, engineer: Recorded, checker: Recorded, **caps) -> EngineerSession:
    return EngineerSession(folder / "run", purpose="fea", routes={"gmsh": GmshFea(cad)}, engineer=engineer,
                           checker=checker, caps=Caps(**caps) if caps else None)


def result(messages: list[dict[str, Any]], tool: str) -> dict[str, Any]:
    return last_tool_result(messages, tool)
