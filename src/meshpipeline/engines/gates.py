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
    # ...AND WHAT IT PROVED ON *THIS* RUN, when a fixed sentence would claim more than the check
    # established. `proves` is one string for every mesh this gate ever passes, which is right for
    # a gate whose pass means one thing - but a gate with a branch that passes WITHOUT measuring
    # (`flowable` on a part that declared no ports) or whose bars cover less than its words say
    # (`quality_floor`, whose only hard mesh bar is fatal topology) publishes a tick a customer
    # reads as evidence for something nobody checked.
    #
    # MEASURED, job 79e1a3e4 (2026-12-16), the 279,286,964-cell Corintis plate: its own manifest
    # carries `checkmesh_verdict: "failed"` with five named failed checks on the coolant and five
    # on the metal, and both of those gates PASSED - so the page carried "Both the coolant and the
    # metal clear the quality bars this engine requires" and "The coolant has a way in and a way
    # out, with faces behind both" over a record saying `coolant_flowable: false`.
    #
    # IT NEVER CHANGES A VERDICT. `run_gates` does not call it; only the publication site does
    # (pipeline/executor, through `passed_statement`). A gate that returns True still passes, and
    # a gate that returns False is still refused with its own feedback - what this changes is only
    # what the tick SAYS.
    says: Callable[[GateCtx], str] | None = None


#: What a passed gate is published as when its own `says` could not say. Deliberately NOT the
#: gate's `proves`: falling back to the affirmative sentence is exactly the over-claim `says`
#: exists to stop, and a check whose statement crashed has established nothing it can be quoted on.
UNSTATED = "The {key} check passed; what it establishes could not be stated for this run"


def passed_statement(gate: GateSpec, ctx: GateCtx) -> str:
    """The sentence a PASSED gate is published to the customer under, for this run.

    `GateSpec.says` when the gate declares one - a gate whose pass means different things on
    different runs says which - else its fixed `proves`, else its key. A `says` that raises is a
    defect in the statement and never in the mesh, so it is logged and the gate is published as
    UNSTATED rather than as the sentence it could not stand behind.
    """
    if gate.says is None:
        return gate.proves or gate.key
    try:
        said = str(gate.says(ctx) or "").strip()
    except Exception:   # noqa: BLE001 - a statement that crashed must not fail a sound mesh
        logger.exception("gate %r: its own statement crashed - publishing it as unstated",
                         gate.key)
        said = ""
    return said or UNSTATED.format(key=gate.key)


def run_gates(gates: tuple, ctx: GateCtx, on_result=None) -> tuple[bool, str, str]:
    from meshpipeline.errors import FailureClass, SystemFailure
    for g in gates:
        try:
            ok, feedback = g.check(ctx)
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


__all__ = ["UNSTATED", "GateCtx", "GateFeedback", "GateSpec", "cause_of", "facts_of",
           "passed_statement", "refuse", "run_gates"]
