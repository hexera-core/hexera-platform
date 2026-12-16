# Responsibility: Convert a conversation into the message list a provider's API accepts.
# Boundaries: shape only - it copies each turn and refuses one with no role; it never edits content.
from __future__ import annotations

from typing import Any

from meshpipeline.contracts.model_inference import Conversation, is_effort_mark

#: Keys a turn may carry that belong to ANOTHER protocol and are not chat-completions fields: an
#: anthropic reply's verbatim copy (contracts/model_inference.ModelRoundResult.provider_replay).
#: A conversation that moved here from anthropic (a standby, a re-pointed role) must not send it.
_FOREIGN_KEYS = ("provider_replay",)


def to_provider_messages(conversation: Conversation) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for msg in conversation:
        if "role" not in msg:
            raise ValueError(f"a conversation turn has no role: {sorted(msg)!r}")
        if is_effort_mark(msg):
            continue      # (a per-message effort mark: this protocol takes none)
        copy = dict(msg)
        for key in _FOREIGN_KEYS:
            copy.pop(key, None)
        out.append(copy)
    return out
