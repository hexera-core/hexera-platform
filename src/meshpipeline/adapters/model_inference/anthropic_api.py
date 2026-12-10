# Responsibility: Build the Anthropic client a route targeting the anthropic provider calls through.
# Boundaries: client construction and credentials; no routing, no retries, no sampling policy.
# Collaborates with: providers.client_for (the only caller) and protocols/anthropic.py (the user).
from __future__ import annotations

import meshpipeline.settings.providers as provcfg

#: The SDK's own retry loop is turned OFF. routing.execute already owns retry, backoff, the circuit
#: breaker and failover for every protocol, and counts each attempt in telemetry; an SDK retrying
#: underneath it would multiply the attempt budget (3 x 3 = 9 calls on a builder route), hide the
#: real attempt count from telemetry, and spend the per-attempt wait_for timeout on sleeps. One
#: retry policy, in one place - the same reason the openai client is not given its own.
_SDK_MAX_RETRIES = 0

_client = None
_client_key: tuple[str, str] | None = None


def get_anthropic_client():
    """The process's AsyncAnthropic client, built on first use and rebuilt only if the credential
    or endpoint it was built with has changed (a test, or a settings reload)."""
    global _client, _client_key
    if not provcfg.ANTHROPIC_API_KEY:
        from meshpipeline.settings.env import ConfigurationError
        raise ConfigurationError(
            "ANTHROPIC_API_KEY is not set, but a route targets the anthropic provider. Set it, or "
            "point the route elsewhere. (Startup validation reports this for the enabled profile.)")
    key = (provcfg.ANTHROPIC_API_KEY, provcfg.ANTHROPIC_BASE_URL)
    if _client is None or _client_key != key:
        # Imported here, not at module top: a deployment that never points a role at anthropic
        # never pays for importing the SDK.
        import anthropic
        _client = anthropic.AsyncAnthropic(api_key=provcfg.ANTHROPIC_API_KEY,
                                           base_url=provcfg.ANTHROPIC_BASE_URL,
                                           max_retries=_SDK_MAX_RETRIES)
        _client_key = key
    return _client
