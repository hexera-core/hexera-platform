# Responsibility: TIME-tmp1's stop - a mesher run its share of the flow run's one clock stopped, written as a told step
#                 aside (the attempt's refusal) and read back.
# Boundaries: the clock itself is contracts/run_clock; this is the engines' side of it (it writes a PreflightRefusal).
"""A run stopped at its share of the run's clock hands over to the next engine (docs/RULES.md TIME-tmp1)."""
from __future__ import annotations


def write_step_aside(workspace) -> str:
    """A run its share stopped: the attempt's refusal, a told step aside (pipeline/engine_fallback.classify), so the
    ladder moves on - never the guard-trip replay of the same work. It stands over whatever the stopped mesher left on
    disk (pipeline/executor.refusal_stands_over_mesh). Returns its words."""
    from meshpipeline.contracts import run_clock
    from meshpipeline.contracts.failure_cause import FailureCause
    from meshpipeline.engines.preflight import PreflightRefusal
    words = run_clock.share_words(workspace)
    PreflightRefusal(
        gate="finalize", cause=FailureCause.ENGINE_CRASHED.value, builder_text=f"[RUN_CLOCK_SHARE] {words}",
        facts={"stepped_aside": True, "reason": words, "deterministic": True, "rule": run_clock.RULE,
               "run_clock_share": True, "meshers_started": 1}).write(workspace)
    return words


def stepped_aside_here(workspace) -> bool:
    """Whether this attempt's run was stopped at its share (write_step_aside)."""
    try:
        from meshpipeline.engines.preflight import read_refusal
        r = read_refusal(workspace)
    except Exception:  # noqa: BLE001
        return False
    return bool(r is not None and (r.facts or {}).get("run_clock_share"))


__all__ = ["stepped_aside_here", "write_step_aside"]
