# Responsibility: Stand in for the workspace seam (engineer/ws_registry, application/build_ledger) in package 02's unit
#   tests until the seam lands, recording every push and hook they check; and the build records they read (the
#   contract's example build 8.2, and more of the same part: one failing a check, one still building).
# Boundaries: test doubles and data only (no test here); once the real seam is in, the doubles still record the pushes,
#   so the tests check package 02's behaviour, not the seam's.
from __future__ import annotations

import copy
import importlib
import sys
import types
from typing import Any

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


class Registry:
    """ws_registry's names (README 5.1), recording what package 02 registers and emits."""

    def __init__(self):
        self.tools: dict[str, dict[str, Any]] = {}
        self.hooks: dict[str, list] = {}
        self.prompts: list[str] = []
        self.cards: list[tuple[str, dict]] = []
        self.views: list[tuple[str, dict]] = []

    def tool(self, spec, *, lists=("talk",), roles=("lead",)):
        def deco(fn):
            self.tools[spec["function"]["name"]] = {"spec": spec, "fn": fn, "lists": lists, "roles": roles}
            return fn
        return deco

    def prompt(self, text, *, roles=("lead",)):
        self.prompts.append(text)

    def hook(self, name):
        def deco(fn):
            self.hooks.setdefault(name, []).append(fn)
            return fn
        return deco

    def run_hooks(self, name, *args):
        out = []
        for fn in self.hooks.get(name, []):
            try:
                out.append(fn(*args))
            except Exception:  # noqa: BLE001 - as the seam: a hook that raises is skipped
                out.append(None)
        return out

    def emit_card(self, session_id, card):
        self.cards.append((session_id, card))
        self.run_hooks("card_emitted", session_id, card)

    def emit_view(self, session_id, show):
        self.views.append((session_id, show))
        self.run_hooks("view_emitted", session_id, show)


class Ledger:
    """build_ledger's reads over a fixed list of builds."""

    def __init__(self, builds=None):
        self.builds = {b["number"]: b for b in (builds if builds is not None else BUILDS)}

    def list_builds(self, session_id, *, study_id=None):
        return [{k: v for k, v in b.items() if k not in ("steps", "tries", "pictures")} for b in self.builds.values()]

    def get_build(self, session_id, number):
        return self.builds.get(int(number))


class Session:
    """What a handler may use (README 5.1): session_id, role, t, brief."""

    def __init__(self, session_id="S1", role="lead", t=None):
        self.session_id, self.role, self.t, self.brief = session_id, role, dict(t or {}), None


def install(monkeypatch, builds=None) -> tuple[Registry, Ledger, types.ModuleType]:
    """The registry and ledger doubles in place, and chat_screen loaded fresh against them."""
    reg, led = Registry(), Ledger(builds)
    fake = types.ModuleType("meshpipeline.engineer.ws_registry")
    for name in ("tool", "prompt", "hook", "run_hooks", "emit_card", "emit_view"):
        setattr(fake, name, getattr(reg, name))
    monkeypatch.setitem(sys.modules, "meshpipeline.engineer.ws_registry", fake)
    import meshpipeline.engineer as eng
    monkeypatch.setattr(eng, "ws_registry", fake, raising=False)
    lmod = types.ModuleType("meshpipeline.application.build_ledger")
    lmod.list_builds, lmod.get_build = led.list_builds, led.get_build
    monkeypatch.setitem(sys.modules, "meshpipeline.application.build_ledger", lmod)
    import meshpipeline.application as app
    monkeypatch.setattr(app, "build_ledger", lmod, raising=False)
    monkeypatch.delitem(sys.modules, "meshpipeline.engineer.ws_tools.chat_screen", raising=False)
    mod = importlib.import_module("meshpipeline.engineer.ws_tools.chat_screen")
    return reg, led, mod
