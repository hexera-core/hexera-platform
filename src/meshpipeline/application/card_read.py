"""CHAT-llm12: THE CARD'S READ OF THE NEWEST WORDS, ONE PER MESSAGE, SHARED.

The "Your model" card is read from the user's words by application/model_spec.read_now (one model call per change of
the words). The console's poll of the card used to be the only caller, so a chat reply written before the next poll
had only the previous reading to go on ("Set: 0.001 mm" beside a card that then said "not possible yet"). Now the
reply path calls the same read for its message itself, and so does the poll - through `read_shared`, so whichever
comes first makes the model call and the other gets the stored result:

- in one process, a lock per session: the second caller waits for the first, then finds the reading current;
- across processes, an in-flight marker in the object store (`MARK`, the key being read and when): a caller that
  finds a fresh marker for the same words waits for the reading to be stored instead of reading again.

Nothing here decides what the card says; it only makes sure the reading of the words as they stand exists when it is
needed. Blocking (call it off the event loop). Never raises.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)

RULE = "CHAT-llm12"
#: the in-flight marker beside the session's model_spec.json
MARK = "model_spec_reading.json"
#: a marker older than this is a read that died: it is read again
MARK_STALE_S = 90.0
#: how often a caller waiting on another process's read looks for it
WAIT_POLL_S = 0.5

_GUARD = threading.Lock()
_LOCKS: dict[str, threading.Lock] = {}


def _lock(session_id: str) -> threading.Lock:
    with _GUARD:
        return _LOCKS.setdefault(session_id, threading.Lock())


def _mark_key(session_id: str) -> str:
    from meshpipeline.application.geometry_check import check_object_key
    return check_object_key(session_id, MARK)


def _mark(session_id: str) -> dict:
    try:
        from meshpipeline.contracts.object_storage import get_object_store
        got = json.loads(get_object_store().get_bytes(object_key=_mark_key(session_id)))
        return got if isinstance(got, dict) else {}
    except Exception:  # noqa: BLE001 - none
        return {}


def _set_mark(session_id: str, key: str, *, done: bool) -> None:
    try:
        from meshpipeline.application.geometry_check import _store_json
        _store_json(_mark_key(session_id), {"key": key, "at": time.time(), "done": done})
    except Exception as exc:  # noqa: BLE001 - the lock in this process still holds
        logger.info("card read: the in-flight marker not written (%s)", type(exc).__name__)


def current_key(session: Any) -> str | None:
    """The key of the user's words as they stand with the part's facts (model_spec.key_of); None before the parts are
    measured."""
    from meshpipeline.application import model_spec as SPEC
    facts = SPEC._facts(str(getattr(session, "id", "") or ""))
    if facts is None:
        return None
    return SPEC.key_of(SPEC.words_of(session), facts)


def first_read_pending(session: Any) -> bool:
    """NOTE-spec30: whether the user's words are still to be read into their model for the FIRST time - words said,
    the parts measured, no reading held yet, Proceed not pressed, and the read either in flight or not yet tried (a
    read that was tried and gave nothing is not waited for: the card shows what it has). Never raises."""
    from meshpipeline.application import model_spec as SPEC
    try:
        sid = str(getattr(session, "id", "") or "")
        if not sid or not SPEC.words_of(session):
            return False
        key = current_key(session)
        if key is None:
            return False
        record = SPEC.load(sid)
        if SPEC._held(record) or SPEC.proceeded(session, record):
            return False
        mark = _mark(sid)
        if mark.get("key") != key:
            return True                                         # not tried yet: the chat's reply and the panel both do
        return not mark.get("done") and time.time() - float(mark.get("at") or 0) < MARK_STALE_S
    except Exception as exc:  # noqa: BLE001 - the card as it stands
        logger.info("card read: the first read's state not known (%s)", type(exc).__name__)
        return False


def read_shared(session: Any, *, owner_id: str = "", wait_s: float = MARK_STALE_S) -> dict:
    """The card read for the words as they stand (model_spec.read_now's answer), made at most once per change of the
    words however many callers ask at once: the stored reading when it is already current, another process's read
    waited for (up to `wait_s`) when one is in flight for the same words, else read here. Never raises."""
    from meshpipeline.application import model_spec as SPEC
    sid = str(getattr(session, "id", "") or "")
    if not sid:
        return SPEC.read_now(session, owner_id=owner_id)        # nothing to share a read by: read_now answers it
    try:
        with _lock(sid):
            key = current_key(session)
            who = owner_id or str(getattr(session, "owner_id", "") or "")
            if key is None:
                return SPEC.read_now(session, owner_id=who)     # not measured yet: it answers so, with no model call
            if SPEC.load(sid).get("key") == key:
                return SPEC.view(session)                       # read already: the stored result
            mark = _mark(sid)
            if mark.get("key") == key and not mark.get("done") and time.time() - float(mark.get("at") or 0) \
                    < MARK_STALE_S:
                end = time.time() + wait_s
                while time.time() < end:
                    if SPEC.load(sid).get("key") == key:
                        logger.info("card read: another process read these words - session=%s (%s)", sid, RULE)
                        return SPEC.view(session)
                    time.sleep(WAIT_POLL_S)
                return SPEC.view(session)                       # still being read there: as it stands (stale)
            _set_mark(sid, key, done=False)
            try:
                return SPEC.read_now(session, owner_id=who)
            finally:
                _set_mark(sid, key, done=True)
    except Exception as exc:  # noqa: BLE001 - the card as it stands
        logger.warning("card read: not read (%s: %s) - session=%s", type(exc).__name__, str(exc)[:200], sid)
        try:
            return SPEC.view(session)
        except Exception:  # noqa: BLE001
            return {"status": "none", "failed": True}


__all__ = ["MARK", "MARK_STALE_S", "RULE", "current_key", "read_shared"]
