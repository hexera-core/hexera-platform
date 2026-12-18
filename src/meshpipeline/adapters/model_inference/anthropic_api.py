# Responsibility: Build the Anthropic client a route targeting the anthropic provider calls through.
# Boundaries: client construction and credentials; no routing, no retries, no sampling policy.
# Collaborates with: providers.client_for (the only caller) and protocols/anthropic.py (the user).
from __future__ import annotations

import asyncio
import threading
import weakref
from typing import Any

import meshpipeline.settings.providers as provcfg

#: The SDK's own retry loop is turned OFF. routing.execute already owns retry, backoff, the circuit
#: breaker and failover for every protocol, and counts each attempt in telemetry; an SDK retrying
#: underneath it would multiply the attempt budget (3 x 3 = 9 calls on a builder route), hide the
#: real attempt count from telemetry, and spend the per-attempt wait_for timeout on sleeps. One
#: retry policy, in one place - the same reason the openai client is not given its own.
_SDK_MAX_RETRIES = 0

#: ONE CLIENT PER EVENT LOOP (18 Dec). The client keeps its connections open, and a connection belongs to the loop
#: that opened it. A worker runs every chat turn in an asyncio.run() of its own, so a client kept for the process
#: handed the next turn a connection of a closed loop: the first call failed at once ("Event loop is closed", read as
#: a connection error) and the route slept its first back-off - 15 s +/- 25 % on the engineer's - before it asked
#: again. Measured on dev: round 1 of a turn took 15.3 to 20.5 s where the model took 1 to 3. Same cache as
#: model_capacity/redis.py's: keyed by the loop, entries of closed loops dropped (their sockets died with the loop).
_clients: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, tuple[tuple[str, str], Any]] = (
    weakref.WeakKeyDictionary())
_clients_lock = threading.Lock()


def get_anthropic_client():
    """This event loop's AsyncAnthropic client, built on first use and rebuilt only if the credential
    or endpoint it was built with has changed (a test, or a settings reload). Outside a loop: a new one."""
    if not provcfg.ANTHROPIC_API_KEY:
        from meshpipeline.settings.env import ConfigurationError
        raise ConfigurationError(
            "ANTHROPIC_API_KEY is not set, but a route targets the anthropic provider. Set it, or "
            "point the route elsewhere. (Startup validation reports this for the enabled profile.)")
    key = (provcfg.ANTHROPIC_API_KEY, provcfg.ANTHROPIC_BASE_URL)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return _build()
    with _clients_lock:
        kept = _clients.get(loop)
        if kept is None or kept[0] != key:
            for dead in [other for other in list(_clients) if other.is_closed()]:
                _clients.pop(dead, None)
            kept = (key, _build())
            _clients[loop] = kept
        return kept[1]


_loaded = threading.Event()


def load() -> None:
    """The SDK imported. Not at module top: a deployment that never points a role at anthropic never pays for it."""
    import anthropic  # noqa: F401
    _loaded.set()


async def loaded() -> None:
    """The SDK imported, off this event loop (18 Dec: the first model call of a new API process imported it on the loop
    that serves every request, and nothing at all was served for 19 to 22 s: every answer due then was late)."""
    if not _loaded.is_set():
        await asyncio.to_thread(load)


def _build():
    import anthropic
    # (the SDK's own HTTP client, made here: the one it makes by itself closes its connections when it is collected,
    # on whichever loop runs then - an error in the log for every connection of a closed loop)
    return anthropic.AsyncAnthropic(api_key=provcfg.ANTHROPIC_API_KEY,
                                    base_url=provcfg.ANTHROPIC_BASE_URL,
                                    max_retries=_SDK_MAX_RETRIES,
                                    http_client=anthropic.DefaultAsyncHttpxClient(base_url=provcfg.ANTHROPIC_BASE_URL))
