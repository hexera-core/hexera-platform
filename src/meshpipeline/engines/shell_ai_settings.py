# Responsibility: Declare the shell AI fix loop's switch, its budgets and its model route (AILOOP-11).
# Boundaries: declaration and reading only; engines/shell_ai_loop enforces the budgets, engines/shell_machine places the run.
from __future__ import annotations

from meshpipeline.contracts.model_routing import Capability
from meshpipeline.settings.env import ConfigurationError, optional_env
from meshpipeline.settings.routes import route_from_catalogue

RULE = "AILOOP-11"
MODES = ("off", "on")


def mode() -> str:
    """SHELL_AI_FIX, read when asked (a test or a run's own environment may set it): off | on."""
    raw = (optional_env("SHELL_AI_FIX", "off") or "off").strip().lower()
    if raw not in MODES:
        raise ConfigurationError(f"SHELL_AI_FIX must be one of {MODES}, got {raw!r}")
    return raw


def enabled() -> bool:
    """Whether finished shell meshes are tidied by the AI fix loop. A setting that cannot be read is off."""
    try:
        return mode() == "on"
    except ConfigurationError:
        return False


def _positive(raw: str, default: float) -> float:
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return default
    return v if v > 0 else default


def max_seconds() -> float:
    """SHELL_AI_FIX_MAX_SECONDS: the most one run's tidy may take (counted apart from the shell mesh's own time)."""
    return _positive(optional_env("SHELL_AI_FIX_MAX_SECONDS", "600"), 600.0)


def max_calls() -> int:
    """SHELL_AI_FIX_MAX_CALLS: the most model calls one run's tidy may make (replayed answers are free)."""
    return int(_positive(optional_env("SHELL_AI_FIX_MAX_CALLS", "60"), 60.0))


def _route():
    return route_from_catalogue(
        "shell_fixer",
        # its own circuit: an outage of the loop's model never opens the visual reviewer's
        circuit_group="shell_fixer",
        capabilities={Capability.TOOLS, Capability.STREAMING, Capability.MULTIMODAL},
    )


#: the loop's model route (settings/inventory ROUTE_MATRIX "shell_fixer": SHELL_FIXER_PROVIDER, _MODEL, ...)
SHELL_FIXER_ROUTE = _route()
