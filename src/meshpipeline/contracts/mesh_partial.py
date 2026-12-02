# Responsibility: Declare how the product reads a boundary surface of a mesh-so-far that a running
#                 mesher stored beside its result.
# Owns: the injected reader and the neutral accessor the API calls.
# Boundaries: no storage client, no bucket name and no key derivation - runtime composition injects
#             the provider's (adapters/mesh_execution/gcs_exchange); with none injected there is
#             nothing to read and the caller is told so, which is the ordinary state of a local
#             stack that runs no remote mesher.
# Collaborates with: api/v1/simulation.py (serves the bytes), runtime/composition.py (binds it),
#                    artifact_keys.partial_key_beside (where such an object lives).
"""A NARROW READ, AND DELIBERATELY NOTHING MORE.

One capability: given a key, the bytes, or None. It cannot list, cannot write and cannot delete,
and the key is never a caller's - the route reads it from the job's own event log. Read-only here
is the whole point: it is what lets the deployment grant the API `roles/storage.objectViewer` on
the exchange and no more, and serving the bytes through the API rather than a signed URL is what
lets that bucket keep public access prevented, with no CORS rule on it.
"""
from __future__ import annotations

from collections.abc import Callable

#: key -> the object's bytes, or None when there is no such object
Reader = Callable[[str], bytes | None]

_reader: Reader | None = None


def set_partial_reader(reader: Reader | None) -> None:
    global _reader
    _reader = reader


def partial_reader() -> Reader | None:
    """The reader, or None where none is configured: no remote exchange, so no frame to read."""
    return _reader


def read_partial(object_key: str) -> bytes | None:
    reader = partial_reader()
    return None if reader is None else reader(object_key)


# A SHELL RUN'S FRAMES are made on the worker itself (engines/shell_progress), not inside a remote mesher, so the
# worker publishes them: one write and one delete, of keys artifact_keys.shell_frame_key derives and nothing else.
#: (key, bytes) -> whether the object was written
Writer = Callable[[str, bytes], bool]
#: key -> None (gone, or never there)
Deleter = Callable[[str], None]

_writer: Writer | None = None
_deleter: Deleter | None = None


def set_partial_writer(writer: Writer | None, deleter: Deleter | None = None) -> None:
    global _writer, _deleter
    _writer, _deleter = writer, deleter


def write_frame(object_key: str, data: bytes) -> bool:
    """Store one shell frame; False where no writer is configured (a local stack: nothing to publish) or the key is
    not a shell frame's."""
    from meshpipeline.artifact_keys import is_shell_frame_key
    if _writer is None or not is_shell_frame_key(object_key):
        return False
    return bool(_writer(object_key, data))


def drop_frame(object_key: str) -> None:
    """Delete one shell frame this process wrote. Never a key of another kind."""
    from meshpipeline.artifact_keys import is_shell_frame_key
    if _deleter is not None and is_shell_frame_key(object_key):
        _deleter(object_key)


__all__ = ["Deleter", "Reader", "Writer", "drop_frame", "partial_reader", "read_partial", "set_partial_reader",
           "set_partial_writer", "write_frame"]
