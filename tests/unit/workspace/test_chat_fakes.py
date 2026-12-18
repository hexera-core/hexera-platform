# Responsibility: Put package 02's unit tests on the real workspace seam (engineer/ws_registry, and application/
#   build_ledger with package 00's in-memory ledger), recording every card and view push they check; and the build
#   records they read (the contract's example build 8.2, and more of the same part: one failing a check, one building).
# Boundaries: test helpers and data only (no test here); the registry's state is put back after each test, and pushes
#   stop at chat_push.publish_event (no socket).
from __future__ import annotations

import copy
import importlib
import sys
from typing import Any

from tests.unit.workspace.conftest import MemoryLedger

B14 = {
    "number": 14, "id": "b_7f3a", "job_id": "1d2c", "parent": 9, "study_id": "st_41", "round": 2,
    "version": "Wing v1.2", "status": "passed", "status_words": "Passed", "engine": "hexcore", "started_by": "opus",
    "worker_mode": "fix", "started_at": "2026-12-17T14:02:11Z", "ended_at": "2026-12-17T14:13:40Z", "seconds": 689,
    "steps": [{"name": "Getting the machine ready", "seconds": 48, "reused": False},
              {"name": "Meshing the surface", "seconds": 130, "reused": False},
              {"name": "Filling the volume", "seconds": 362, "reused": False},
              {"name": "Boundary layers", "seconds": 211, "reused": False},
              {"name": "Improving the elements", "seconds": 40, "reused": False}],
    "facts": {"base_size_mm": 4.0, "growth": 1.2, "layers": 8, "first_layer_mm": 0.012,
              "cells": 3400000, "nodes": 3610000, "worst_shape": 0.23, "under_floor": 0,
              "size_min_mm": 0.4, "size_median_mm": 3.1, "size_max_mm": 38.0,
              "layer_cover_pct": 97.2, "y_plus_est_max": 0.9, "cad_gap_max_mm": 0.03, "cells_across_min": 3},
    "checks": [{"name": "Cells", "field": "cells", "op": "<=", "limit": 20000000, "value": 3400000,
                "result": "passed", "measure": None},
               {"name": "Worst shape", "field": "worst_shape", "op": ">=", "limit": 0.1, "value": 0.23,
                "result": "passed", "measure": "scaled_jacobian"}],
    "fails": 0, "summary": "Passed at 3.4 M cells; worst shape 0.23 at the flap root.",
    "tries": [{"id": "b2", "kept": True, "why": "best worst shape"}], "pictures": [],
}


def _b(n, **over):
    b = copy.deepcopy(B14)
    b.update(number=n, id=f"b_{n}", job_id=f"j{n}", **{k: v for k, v in over.items() if k != "facts"})
    if "facts" in over:
        b["facts"] = over["facts"]
    return b


# #6: fails the shape check, and its layer cover was never measured (absent, not null)
B6 = _b(6, status="notes", status_words="Notes", fails=1,
        facts={"base_size_mm": 2.0, "growth": 1.3, "cells": 8100000, "worst_shape": 0.08},
        checks=[{"name": "Worst shape", "field": "worst_shape", "op": ">=", "limit": 0.1, "value": 0.08,
                 "result": "failed", "measure": "scaled_jacobian"}])
B9 = _b(9, facts={**B14["facts"], "base_size_mm": 4.0, "growth": 1.25, "worst_shape": 0.21, "cells": 3100000})
B15 = _b(15, status="building", status_words="Building", facts={}, checks=[], steps=[], seconds=None)

BUILDS = [B6, B9, B14, B15]

SCREEN = "meshpipeline.engineer.ws_tools.chat_screen"


class OnePart(MemoryLedger):
    """Package 00's in-memory ledger holding one part's builds, whatever session id a test reads them with."""

    PART = "part"

    def __init__(self, builds) -> None:
        super().__init__()
        self.rows[self.PART] = {b["number"]: copy.deepcopy(b) for b in builds}
        self.top[self.PART] = max(self.rows[self.PART], default=0)

    def list_builds(self, session_id: str, *, study_id: str | None = None):
        return super().list_builds(self.PART, study_id=study_id)

    def get_build(self, session_id: str, number: int):
        return super().get_build(self.PART, number)


class Registry:
    """The real ws_registry read back for package 02: its tools, hooks and prompt, and every card and view pushed."""

    def __init__(self, wr):
        self.wr = wr
        self.cards: list[tuple[str, dict]] = []
        self.views: list[tuple[str, dict]] = []

    @property
    def tools(self) -> dict[str, dict[str, Any]]:
        return {n: {"spec": e.spec, "fn": e.handler, "lists": e.lists, "roles": e.roles}
                for n, e in self.wr._tools.items() if e.module == SCREEN}

    @property
    def hooks(self) -> dict[str, list]:
        return {name: [fn for m, _n, fn in sorted(held, key=lambda h: h[1]) if m == SCREEN]
                for name, held in self.wr._hooks.items() if any(h[0] == SCREEN for h in held)}

    @property
    def prompts(self) -> list[str]:
        return [t for m, _n, t, _r in self.wr._prompts if m == SCREEN]

    def run_hooks(self, name, *args):
        """Package 02's own hooks of this point; one that raises gives None (the seam skips it)."""
        out = []
        for fn in self.hooks.get(name, []):
            try:
                out.append(fn(*args))
            except Exception:  # noqa: BLE001 - as the seam: a hook that raises is skipped
                out.append(None)
        return out

    def emit_card(self, session_id, card):
        self.wr.emit_card(session_id, card)

    def emit_view(self, session_id, show):
        self.wr.emit_view(session_id, show)

    def published(self, session_id, status, body):
        if status == "card":
            self.cards.append((session_id, body["card"]))
        elif status == "view":
            self.views.append((session_id, body["show"]))


class Session:
    """What a handler may use (README 5.1): session_id, role, t, brief."""

    def __init__(self, session_id="S1", role="lead", t=None):
        self.session_id, self.role, self.t, self.brief = session_id, role, dict(t or {}), None


def install(monkeypatch, builds=None):
    """The real registry (its state put back after the test), the in-memory ledger holding these builds, the pushes
    recorded, and chat_screen loaded fresh against them. Returns (registry view, ledger, chat_screen)."""
    from meshpipeline.application import build_ledger
    from meshpipeline.contracts import chat_push
    from meshpipeline.engineer import ws_registry as WR

    monkeypatch.setattr(WR, "_tools", dict(WR._tools))
    monkeypatch.setattr(WR, "_prompts", list(WR._prompts))
    monkeypatch.setattr(WR, "_hooks", {k: list(v) for k, v in WR._hooks.items()})
    monkeypatch.setattr(WR, "_loaded", set(WR._loaded))
    reg = Registry(WR)
    monkeypatch.setattr(chat_push, "publish_event", reg.published)
    led = OnePart(builds if builds is not None else BUILDS)
    monkeypatch.setattr(build_ledger, "_backend", led)
    monkeypatch.delitem(sys.modules, SCREEN, raising=False)
    mod = importlib.import_module(SCREEN)
    return reg, led, mod
