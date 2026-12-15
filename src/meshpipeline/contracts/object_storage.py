# Responsibility: Declare how the product reads and writes durable objects.
# Owns: the store Protocol, the stored-object value, and key normalisation shared by every backend.
# Boundaries: no bucket names, credentials or lifecycle policy - those belong to the adapters and to deployment.
# Collaborates with: adapters/object_storage/ for the local and hosted implementations.
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Protocol, runtime_checkable


class StorageError(RuntimeError):
    pass


class ObjectNotFound(StorageError):
    pass


@dataclass(frozen=True, slots=True)
class StoredObject:
    object_key: str
    size_bytes: int
    content_type: str | None = None
    checksum: str | None = None       # provider checksum (e.g. md5 hex), for idempotent retries


# An object key is a forward-slash relative path within the bucket. It must never let a
# caller (or a crafted job/user id) escape the bucket namespace or produce a malformed
# object name - so we reject absolute paths, `..`, backslashes, and empty/relative dots.
_BAD_SEGMENT = {"", ".", ".."}


def normalize_key(object_key: str) -> str:
    if not object_key or not isinstance(object_key, str):
        raise StorageError(f"empty object key: {object_key!r}")
    if object_key.startswith("/"):
        raise StorageError(f"object key must be relative, not absolute: {object_key!r}")
    if "\\" in object_key:
        raise StorageError(f"object key must not contain backslashes: {object_key!r}")
    if re.match(r"^[a-zA-Z]:", object_key):          # windows drive
        raise StorageError(f"object key must not be a drive path: {object_key!r}")
    segments = object_key.split("/")
    for seg in segments:
        if seg in _BAD_SEGMENT:
            raise StorageError(f"illegal segment {seg!r} in object key: {object_key!r}")
    return "/".join(segments)


@runtime_checkable
class ObjectStore(Protocol):

    def upload_file(self, *, local_path: Path, object_key: str,
                    content_type: str | None = None,
                    metadata: Mapping[str, str] | None = None) -> StoredObject: ...

    def download_file(self, *, object_key: str, destination: Path) -> None: ...

    #: Read a SMALL object into memory. Used for application payloads (the viewer/quality JSON)
    #: that a request must return synchronously; large artifacts still go through download_file
    #: or a signed URL so nothing unbounded is buffered in a request.
    def get_bytes(self, *, object_key: str) -> bytes: ...

    #: A URL a browser can GET one object from until `expires_in` runs out (a resumed download is
    #: checked again, so the life must cover the whole transfer). With `download_name` the store
    #: is told to serve it as an attachment under that name, so the browser saves it rather than
    #: rendering it.
    def create_download_url(self, *, object_key: str, expires_in: timedelta,
                            download_name: str | None = None) -> str: ...

    #: A URL a CLIENT can PUT one object's bytes to, straight into the store. It is how a large
    #: upload avoids passing through a request body at all - a hosted front end caps those (Cloud
    #: Run refuses an HTTP/1 request over 32 MiB before the application sees it). The URL is
    #: signed for the address a client reaches the store on, grants a PUT of exactly this key and
    #: nothing else, and must be STARTED before `expires_in` runs out. Whatever arrives is
    #: untrusted until the caller has read it back and checked it.
    def create_upload_url(self, *, object_key: str, expires_in: timedelta) -> str: ...

    #: The stored object's size (and, where the provider offers one, its checksum), or
    #: ObjectNotFound. Asked before an object a client wrote is read back, so an oversized or
    #: empty one is refused without transferring it.
    def stat_object(self, *, object_key: str) -> StoredObject: ...

    def delete_object(self, *, object_key: str) -> None: ...

    def exists(self, *, object_key: str) -> bool: ...


# runtime-injected accessor
# The concrete store is SELECTED from config by adapters.object_storage.build_object_store and
# INJECTED here by runtime composition. Product/application call get_object_store() (this
# neutral accessor) - they never select a provider through the adapter factory.
_store: ObjectStore | None = None


def set_object_store(store: ObjectStore | None) -> None:
    global _store
    _store = store


def get_object_store() -> ObjectStore:
    if _store is None:
        raise StorageError(
            "no object store configured - runtime composition must call set_object_store()")
    return _store


#: what a process says, at start and on its health check, when its store has no atomic create
NO_ATOMIC_CREATE = ("the object store has no atomic create (create_object_if_absent): messages sent during a run "
                    "cannot be kept, and are refused rather than risk losing one or building one twice")


def can_create_atomically(store: object | None = None) -> bool:
    """Whether the store offers a write that happens only if nothing is at the key, decided by the store itself (the
    MinIO adapter's precondition PUT). The engineer's mid-run slots and claims need it and never fall back to a check
    then a write. Proven on a real bucket by tools/probe_create_once.py, not here."""
    try:
        store = store if store is not None else get_object_store()
    except StorageError:
        return False
    return callable(getattr(store, "create_object_if_absent", None))


def say_if_no_atomic_create(log, store: object | None = None) -> bool:
    """At a process's start: an ERROR in its log when the store cannot create atomically. Returns whether it can."""
    ok = can_create_atomically(store)
    if not ok:
        log.error("object store: %s", NO_ATOMIC_CREATE)
    return ok
