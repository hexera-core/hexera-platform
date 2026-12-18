# Responsibility: Declare how the geometry check is started for an upload - a neutral enqueue seam
# the API calls and the runtime fills with the worker adapter.
# Boundaries: contract only. No queue, no broker, no task; the runtime composes those.
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

ScoutEnqueuer = Callable[..., Any]
"""Starts one geometry scout: enqueue_scout(session_id=..., owner_id=..., source=..., interpretation=...)."""
NamingEnqueuer = Callable[..., Any]
"""Starts one naming: enqueue_naming(session_id=..., owner_id=..., purpose_text=..., interpretation=...)."""

_enqueuer: ScoutEnqueuer | None = None
_naming_enqueuer: NamingEnqueuer | None = None


def set_scout_enqueuer(enqueuer: ScoutEnqueuer | None) -> None:
    global _enqueuer
    _enqueuer = enqueuer


def set_naming_enqueuer(enqueuer: NamingEnqueuer | None) -> None:
    global _naming_enqueuer
    _naming_enqueuer = enqueuer


def enqueue_scout(**kwargs: Any) -> bool:
    """Hand the scout to whoever runs it. False when nothing is configured to, so the caller can
    say so instead of waiting for a picture that will never come."""
    if _enqueuer is None:
        logger.info("geometry check not configured - skipping enqueue for session=%s",
                    kwargs.get("session_id"))
        return False
    _enqueuer(**kwargs)
    return True


def enqueue_naming(**kwargs: Any) -> bool:
    """Hand the user's words and the pictures to the naming step. False when nothing is
    configured to run it, so the chat carries on asking instead of holding for nothing."""
    if _naming_enqueuer is None:
        logger.info("geometry naming not configured - skipping enqueue for session=%s",
                    kwargs.get("session_id"))
        return False
    _naming_enqueuer(**kwargs)
    return True


PartWordsEnqueuer = Callable[..., Any]
"""Starts one reading of the notes against the check's parts (application/part_matches.run_reading):
enqueue_part_words(session_id=..., key=..., owner_id=..., user_notes=..., request_txt=...)."""

_part_words_enqueuer: PartWordsEnqueuer | None = None


def set_part_words_enqueuer(enqueuer: PartWordsEnqueuer | None) -> None:
    global _part_words_enqueuer
    _part_words_enqueuer = enqueuer


def enqueue_part_words(**kwargs: Any) -> bool:
    """Hand the notes and the check's parts to the geometry worker (the vision model may take minutes, so never
    on a request). False when nothing is configured to run it: the card then shows no rows, and the run reads
    the notes itself."""
    if _part_words_enqueuer is None:
        logger.info("part words reading not configured - skipping enqueue for session=%s", kwargs.get("session_id"))
        return False
    _part_words_enqueuer(**kwargs)
    return True


EngineerTalkEnqueuer = Callable[..., Any]
"""Starts one talk turn of the AI mesh engineer (application/engineer_chat.run_talk): enqueue_engineer_talk(
session_id=..., owner_id=..., key=..., text=..., faces=..., source=...)."""

_engineer_talk_enqueuer: EngineerTalkEnqueuer | None = None


def set_engineer_talk_enqueuer(enqueuer: EngineerTalkEnqueuer | None) -> None:
    global _engineer_talk_enqueuer
    _engineer_talk_enqueuer = enqueuer


def enqueue_engineer_talk(**kwargs: Any) -> bool:
    """Hand one message to the engineer on the geometry worker (it looks at the part with tools: minutes, never on a
    request). False when nothing is configured to run it: the chat then says it could not answer."""
    if _engineer_talk_enqueuer is None:
        logger.info("engineer talk not configured - skipping enqueue for session=%s", kwargs.get("session_id"))
        return False
    _engineer_talk_enqueuer(**kwargs)
    return True


EngineerPrereadEnqueuer = Callable[..., Any]
"""Starts the engineer's reading of a checked part (application/engineer_part.preread): enqueue_engineer_preread(
session_id=..., owner_id=..., source=..., sha=...)."""

_engineer_preread_enqueuer: EngineerPrereadEnqueuer | None = None


def set_engineer_preread_enqueuer(enqueuer: EngineerPrereadEnqueuer | None) -> None:
    global _engineer_preread_enqueuer
    _engineer_preread_enqueuer = enqueuer


def enqueue_engineer_preread(**kwargs: Any) -> bool:
    """Hand the checked part to the geometry worker for the engineer's first reading (a minute or two on a big part,
    never on a request). False when nothing is configured to run it: the first talk turn reads the part itself."""
    if _engineer_preread_enqueuer is None:
        logger.info("engineer reading not configured - skipping enqueue for session=%s", kwargs.get("session_id"))
        return False
    _engineer_preread_enqueuer(**kwargs)
    return True


WallMeasureEnqueuer = Callable[..., Any]
"""Starts the late FEA measurement of a checked part (geometry_check.measure_if_missing): enqueue_wall_measure(
session_id=..., owner_id=...)."""

_wall_measure_enqueuer: WallMeasureEnqueuer | None = None


def set_wall_measure_enqueuer(enqueuer: WallMeasureEnqueuer | None) -> None:
    global _wall_measure_enqueuer
    _wall_measure_enqueuer = enqueuer


def enqueue_wall_measure(**kwargs: Any) -> bool:
    """Hand a part whose walls were never measured to the geometry worker (CAD work, never in a chat turn). False when
    nothing is configured to run it: the panel then has no thinnest-wall row, and the run measures for itself."""
    if _wall_measure_enqueuer is None:
        return False
    _wall_measure_enqueuer(**kwargs)
    return True


ShellCheckEnqueuer = Callable[..., Any]
"""Starts one shell check (SHSTAGE-2): enqueue_shell_check(session_id=..., owner_id=..., interpretation=...)."""

_shell_enqueuer: ShellCheckEnqueuer | None = None


def set_shell_check_enqueuer(enqueuer: ShellCheckEnqueuer | None) -> None:
    global _shell_enqueuer
    _shell_enqueuer = enqueuer


def enqueue_shell_check(**kwargs: Any) -> bool:
    """Hand an FEA part's shell check to whoever runs it. False when nothing is configured to, so the
    stage says the walls were not measured instead of measuring forever."""
    if _shell_enqueuer is None:
        logger.info("shell check not configured - skipping enqueue for session=%s", kwargs.get("session_id"))
        return False
    _shell_enqueuer(**kwargs)
    return True


QueueReader = Callable[[str], Any]
"""Where one geometry task stands: reader(task_id) -> {"ahead": N} while it waits in the queue (N checks will
be taken before it), {"running": True} once a worker has it, or None when the queue cannot say."""

_queue_reader: QueueReader | None = None


def set_queue_reader(reader: QueueReader | None) -> None:
    global _queue_reader
    _queue_reader = reader


def queue_state(task_id: str) -> dict | None:
    """Where the task stands in the queue (QueueReader); None when nothing is configured to say, or it
    could not. Never raises: the live line is said without it."""
    if _queue_reader is None:
        return None
    try:
        got = _queue_reader(task_id)
    except Exception as exc:  # noqa: BLE001 - the line says less, never fails
        logger.info("geometry queue state unavailable (%s) for %s", type(exc).__name__, task_id)
        return None
    return got if isinstance(got, dict) else None


FaceMapReader = Callable[[str], Any]
"""NOTE-17: the face map the geometry check kept for a session: reader(session_id) -> (cad/face_map.FaceMap or
None, the skin's unit over the map's) - the run-time re-check of a picked face (cad/face_map.same_face) for an
engine, which must not read the check itself."""

_face_map_reader: FaceMapReader | None = None


def set_face_map_reader(reader: FaceMapReader | None) -> None:
    global _face_map_reader
    _face_map_reader = reader


def face_map(session_id: str) -> tuple[Any, float]:
    """(the session's face map, its scale) or (None, 1.0) when none was kept, nothing is configured, or it could
    not be read. Never raises: a picked face that cannot be re-checked is told, never guessed."""
    if _face_map_reader is None or not session_id:
        return None, 1.0
    try:
        got = _face_map_reader(str(session_id))
    except Exception as exc:  # noqa: BLE001 - the pick is told as not re-checked, never a failed run
        logger.info("face map unavailable (%s) for %s", type(exc).__name__, session_id)
        return None, 1.0
    if not isinstance(got, tuple) or len(got) != 2:
        return None, 1.0
    return got[0], float(got[1] or 1.0)
