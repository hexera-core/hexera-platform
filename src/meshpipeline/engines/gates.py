# Responsibility: Run an engine's declared quality gates and decide what a CRASHING gate means.
# Boundaries: it executes gates and reports outcomes; it does not define any gate's threshold.
# Collaborates with: each engine's flow_gates module and engines/quality_criteria.py.
from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)


class GateFeedback(str):
    """A gate's rejection text that also says WHICH cause it is, and the facts behind it.

    The text is what it always was - the repair instruction the builder reads, and what every
    existing consumer compares, slices and concatenates - so this IS a str. The cause and facts
    ride along for the one reader that needs them: the executor, which records them so the user
    is told what actually failed (contracts/failure_cause.py) instead of one sentence for every
    gate. A plain str from a gate is still valid; it takes the GateSpec's declared cause.
    """

    cause: str
    facts: dict

    def __new__(cls, text: str, *, cause: str = "", facts: Mapping | None = None) -> GateFeedback:
        obj = super().__new__(cls, text)
        obj.cause = str(cause or "")
        obj.facts = dict(facts or {})
        return obj

    def prefixed(self, prefix: str) -> GateFeedback:
        """The same cause and facts behind a longer text (a gate that tags a helper's reason)."""
        return GateFeedback(prefix + str(self), cause=self.cause, facts=self.facts)


def refuse(text: str, cause: str, **facts) -> GateFeedback:
    return GateFeedback(text, cause=cause, facts=facts)


def cause_of(feedback: object, default: str = "") -> str:
    return str(getattr(feedback, "cause", "") or default or "")


def facts_of(feedback: object) -> dict:
    facts = getattr(feedback, "facts", None)
    return dict(facts) if isinstance(facts, Mapping) else {}


@dataclass
class GateCtx:

    workspace: Path
    engine: str = ""
    domain: str = ""
    intake_patches: list = field(default_factory=list)
    engine_params: dict = field(default_factory=dict)
    manifest: dict = field(default_factory=dict)   # lazily loaded (see below)

    def manifest_or_load(self) -> dict:
        if not self.manifest:
            try:
                with open(Path(self.workspace) / "mesh_manifest.json") as f:
                    self.manifest = json.load(f) or {}
            except Exception:
                self.manifest = {}
        return self.manifest


@dataclass(frozen=True)
class GateSpec:
    key: str                                        # e.g. "manifest_valid"
    check: Callable[[GateCtx], tuple[bool, str]]    # (ok, feedback-on-reject)
    blocking: bool = True
    # WHICH PART of the mesh setup this gate speaks for. The gate that authors the
    # rejection feedback also names its category, so the classifier is a LOOKUP instead
    # of a regex over the feedback text (which went stale the moment a new engine shipped
    # a new marker). One of pipeline.enums.FailureSection.
    section: str = "MESH"
    # WHAT THIS GATE PROVES, said to the ENGINEER who will run the mesh - not the
    # internal key. This is a TRUST surface: the user is being shown the checks their
    # mesh survived, so it must read as evidence ("no negative-volume cells"), never
    # as a variable name ("manifest_valid"). Engine-declared, because the gate is.
    proves: str = ""
    # WHAT IT MEANS WHEN THIS GATE SAYS NO - a contracts.failure_cause.FailureCause value, so the
    # user is told the cause ("the boundary 'car wall' came out as 'car_wall'") rather than one
    # sentence for every gate. A check whose branches mean different things returns a
    # GateFeedback naming its own cause; this is the cause for everything else it rejects.
    cause: str = ""
    # A FLOW-ONLY CHECK (the openings, the flow cross-section) on an engine that meshes solids for stress too: it is
    # never listed on a structural run, where it checks nothing and its words are a fluid's (live run 3, 15 Dec: an
    # FEA propeller's list said "...enough cells to carry the flow" and "Every inlet and outlet is the opening...")
    flow_only: bool = False


def rss_words() -> str:
    """This process's resident memory now and at its peak, for the log ("" where /proc cannot be read): the worker
    was killed at 15.6 GB after a drone's third snappy pass with nothing logged in the 50 s before it, so every gate
    and pass now says what it holds."""
    try:
        s = Path("/proc/self/status").read_text()
        now = int(s.split("VmRSS:")[1].split()[0]) / 1e6
        peak = int(s.split("VmHWM:")[1].split()[0]) / 1e6
        return f"RSS {now:.2f} GB (peak {peak:.2f} GB)"
    except (OSError, IndexError, ValueError):
        return ""


def run_gates(gates: tuple, ctx: GateCtx, on_result=None) -> tuple[bool, str, str]:
    from meshpipeline.errors import FailureClass, SystemFailure
    for g in gates:
        try:
            import time as _time
            _t0 = _time.monotonic()
            ok, feedback = g.check(ctx)
            logger.info("gate %s: %s in %.1f s, %s", g.key, "pass" if ok else "refused", _time.monotonic() - _t0,
                        rss_words())
            if on_result is not None:
                try:
                    on_result(g.key, ok, feedback)
                except Exception:      # reporting must never break validation
                    logger.debug("run_gates: on_result reporter failed", exc_info=True)
        except SystemFailure:
            raise
        except Exception as exc:
            logger.exception("gate %r CRASHED - system failure, not a mesh rejection", g.key)
            raise SystemFailure(f"gate:{g.key}", FailureClass.INTERNAL,
                                f"gate {g.key!r} crashed: {exc}", cause=exc) from exc
        if not ok and g.blocking:
            return False, g.key, feedback
    return True, "", ""


__all__ = ["GateCtx", "GateFeedback", "GateSpec", "cause_of", "facts_of", "refuse", "rss_words", "run_gates"]
