# Responsibility: Say which WIRE PROTOCOL a provider speaks, and hand back the adapter that speaks it.
# Boundaries: a registry and its contract; no request is built and no call is made here.
# Collaborates with: router.py, which resolves a protocol per ATTEMPT TARGET.

# WHY THIS EXISTS. Until now a provider was a client plus a parameter set, because both configured
# providers spoke the OpenAI chat-completions wire format - so the format itself could be assumed
# in router.py, streaming.py and messages.py without anyone noticing it was an assumption. OpenAI's
# Responses API is a different protocol on every axis the product uses (see the design doc's §1),
# and Anthropic is a third. Branching on provider inside each of those seven sites would multiply
# them; declaring the protocol once, here, does not.
from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from meshpipeline.adapters.model_inference.call_kwargs import SamplingSpec
from meshpipeline.adapters.model_inference.routing import Usage
from meshpipeline.contracts.model_inference import (
    Conversation,
    ModelRoundResult,
    ParallelToolCalls,
    ReasoningSink,
    ToolChoice,
    ToolDefinition,
)
from meshpipeline.contracts.model_routing import RouteTarget


class _EmptyResponse(Exception):
    """A target answered, but with nothing this protocol can read.

    Lives on the seam rather than in one protocol because it is a statement about the ATTEMPT,
    not about a wire format: every protocol can be handed an empty body, and router._classify
    turns this one exception into FailureCategory.EMPTY_RESPONSE for all of them. Keeping it here
    is also what lets router.py import the seam WITHOUT importing any implementation module.
    """


class _ProviderFailure(Exception):
    """A target reported that the generation ITSELF failed, server-side, and said why.

    A sibling of _EmptyResponse rather than a subclass, because the two must classify
    DIFFERENTLY: router._classify turns this into FailureCategory.SERVICE_UNAVAILABLE, which is
    in FAILOVER_ELIGIBLE, so a configured standby is dialled; EMPTY_RESPONSE is not, so a
    provider that is genuinely unwell would be retried against itself until the route ran out.
    Raise this only when the provider stated the failure - an absent, short or unreadable answer
    is _EmptyResponse. It lives on the seam for the same reason _EmptyResponse does: any protocol
    can be told its generation failed, and router.py must reach the exception without importing
    an implementation module.
    """


class _PolicyRefusal(Exception):
    """A target answered, and the answer was a policy refusal (Anthropic's stop_reason "refusal",
    after any server-side fallback model declined too).

    Its own sibling because it classifies as neither of the two above: router._classify turns it
    into FailureCategory.POLICY_REJECTION, which is not retryable and never fails over - the same
    request on the same or another model buys the same refusal. Any partial output that preceded
    the refusal is discarded rather than handed on as a complete answer.
    """


@runtime_checkable
class WireProtocol(Protocol):

    async def invoke(
        self, target: RouteTarget, conversation: Conversation, *,
        tools: list[ToolDefinition] | None, tool_choice: ToolChoice,
        spec: SamplingSpec, parallel_tool_calls: ParallelToolCalls,
        on_reasoning: ReasoningSink, label: str, trace: dict,
    ) -> tuple[Any, Usage]:
        """Make ONE attempt against one target and return what routing.execute expects.

        The returned object is this protocol's own; it is opaque to everything above and is
        handed straight back to this protocol's normalize()."""

    def normalize(self, response: Any, target: RouteTarget, attempts: int) -> ModelRoundResult:
        """Turn this protocol's response into the one result type every role shares."""


def _registry() -> dict[str, WireProtocol]:
    # Imported inside the function, not at module top. The protocol modules import THIS module
    # (for WireProtocol and _EmptyResponse), so naming them up there would have the seam and its
    # implementations importing each other; and asking "who speaks what" would drag in every
    # protocol's SDK-facing helpers whether or not the caller's provider speaks that protocol.
    from meshpipeline.adapters.model_inference.protocols.anthropic import AnthropicMessages
    from meshpipeline.adapters.model_inference.protocols.chat_completions import ChatCompletions
    from meshpipeline.adapters.model_inference.protocols.responses import Responses
    chat = ChatCompletions()
    # `openai` now resolves to its own protocol rather than being absent. Registering
    # ChatCompletions for it - because it would "probably work" - would send a chat-shaped
    # request to an API whose request and response are different on every axis the product uses,
    # which fails later, more confusingly, and only after the tokens are paid for. Every shipped
    # route now resolves to "openai", so this entry is the live path; chat serves the two
    # providers a deployment can still point a role back at.
    # `anthropic` speaks the third protocol the header above anticipated: the Messages API, through
    # the official SDK. Its module imports the SDK only when a call is made, so registering it
    # costs a deployment that never points a role at anthropic nothing.
    return {"deepinfra": chat, "deepseek": chat, "openai": Responses(),
            "anthropic": AnthropicMessages()}


_CACHE: dict[str, WireProtocol] | None = None


def registered() -> list[str]:
    global _CACHE
    if _CACHE is None:
        _CACHE = _registry()
    return sorted(_CACHE)


def protocol_for(provider: str) -> WireProtocol:
    global _CACHE
    if _CACHE is None:
        _CACHE = _registry()
    try:
        return _CACHE[provider]
    except KeyError:
        raise KeyError(
            f"no wire protocol registered for provider {provider!r}; providers that have one: "
            f"{sorted(_CACHE)}") from None
