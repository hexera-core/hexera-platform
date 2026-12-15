# Responsibility: Implement the object-store contract against MinIO or another S3-compatible service.
# Boundaries: storage operations and signed URLs; bucket naming rules are enforced here because S3 imposes them.
from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, timedelta
from pathlib import Path

import meshpipeline.settings.providers as provcfg
from meshpipeline.contracts.object_storage import ObjectNotFound, StorageError, StoredObject, normalize_key

logger = logging.getLogger(__name__)


def attachment_disposition(name: str) -> str:
    """A Content-Disposition that saves the file under `name`: an ASCII fallback for old clients
    plus the RFC 5987 UTF-8 form, so a non-ASCII or quote-bearing name cannot break the header."""
    from urllib.parse import quote
    raw = str(name or "download")
    ascii_name = "".join(c if 32 <= ord(c) < 127 and c not in '"\\' else "_" for c in raw)
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(raw, safe='')}"


class ChunkReader:
    """A file-like `read(n)` over an iterator of byte chunks, counting and hashing what it hands out."""

    def __init__(self, chunks) -> None:
        import hashlib
        self._it = iter(chunks)
        self._buf = bytearray()
        self._md5 = hashlib.md5()  # noqa: S324 - an integrity record of the bytes sent, not a secret
        self.size = 0

    def read(self, n: int = -1) -> bytes:
        while n < 0 or len(self._buf) < n:
            try:
                self._buf += next(self._it)
            except StopIteration:
                break
        if n < 0:
            out, self._buf = bytes(self._buf), bytearray()
        else:
            out, self._buf = bytes(self._buf[:n]), self._buf[n:]
        self._md5.update(out)
        self.size += len(out)
        return out

    def md5_hex(self) -> str:
        return self._md5.hexdigest()


class MinioStore:
    def __init__(self) -> None:
        self._bucket = provcfg.MINIO_BUCKET

    def _client(self, *, endpoint: str | None = None):
        from minio import Minio
        # secure follows MINIO_SECURE, defaulting to plain HTTP because the local stack's store is
        # a compose service on the same host. A hosted S3-compatible endpoint - Google Cloud
        # Storage through its S3-interoperability API, for instance - serves TLS only and refuses
        # a plain-HTTP request, so this cannot be a constant.
        # region is explicit: without it minio-py issues a live GetBucketLocation before signing,
        # which the signing client - built on an address this process may not be able to reach -
        # cannot complete. See MINIO_REGION. Giving it to BOTH clients keeps one source of truth
        # and makes a wrong region fail on the first upload instead of only on a download.
        return Minio(endpoint or provcfg.MINIO_ENDPOINT, access_key=provcfg.MINIO_ACCESS_KEY,
                     secret_key=provcfg.MINIO_SECRET_KEY, secure=provcfg.MINIO_SECURE,
                     region=provcfg.MINIO_REGION)

    def _ensure_bucket(self, client) -> None:
        # local convenience only - a hosted bucket is provisioned by IaC, never by app code
        try:
            if not client.bucket_exists(self._bucket):
                client.make_bucket(self._bucket)
        except Exception as exc:  # noqa: BLE001
            logger.warning("MinioStore: bucket check failed: %s", exc)

    def upload_file(self, *, local_path: Path, object_key: str,
                    content_type: str | None = None,
                    metadata: Mapping[str, str] | None = None) -> StoredObject:
        key = normalize_key(object_key)
        try:
            client = self._client()
            self._ensure_bucket(client)
            size = Path(local_path).stat().st_size
            res = client.fput_object(
                bucket_name=self._bucket, object_name=key, file_path=str(local_path),
                content_type=content_type or "application/octet-stream",
                metadata=dict(metadata) if metadata else None)
            return StoredObject(object_key=key, size_bytes=size,
                                content_type=content_type,
                                checksum=getattr(res, "etag", None))
        except Exception as exc:  # noqa: BLE001
            raise StorageError(f"minio upload failed for {key}: {exc}") from exc

    #: THE CREATE-ONLY PRECONDITION EACH BACKEND DOCUMENTS (live run 2, 15 Dec: a message sent during a run was "not
    #: kept"): Google Cloud Storage's is `x-goog-if-generation-match: 0` - its `If-None-Match` is documented for reads
    #: only - and S3's and MinIO's is `If-None-Match: *`. Both were sent on every write, leaving GCS to make what it
    #: would of a header it does not document on a PUT. Now the backend's own header goes first, alone.
    _GCS_CREATE = {"x-goog-if-generation-match": "0"}
    _S3_CREATE = {"If-None-Match": "*"}
    #: a server that does not take a precondition header says so with one of these (nothing was written)
    _HEADER_REFUSED = ("NotImplemented", "InvalidArgument", "InvalidRequest")

    @staticmethod
    def _google() -> bool:
        return str(provcfg.MINIO_ENDPOINT or "").split(":")[0].lower().endswith("googleapis.com")

    def _create_headers(self) -> list[dict[str, str]]:
        return [self._GCS_CREATE] if self._google() else [self._S3_CREATE, self._GCS_CREATE]

    def _goog4_create(self, key: str, body: bytes, content_type: str) -> bool:
        """THE CREATE-ONLY WRITE ON GOOGLE CLOUD STORAGE (live run 3, 15 Dec: every message sent during a run was
        refused with 400 ExcessHeaderValues). With an HMAC key GCS refuses a request that mixes x-amz-* and x-goog-*
        headers, and minio's S3 signer always adds x-amz-date and x-amz-content-sha256 - so its only create-only
        precondition, x-goog-if-generation-match: 0 (If-None-Match is ignored on a PUT: a second write overwrites),
        can never go through minio there. This request is signed with the same key in GCS's own V4 scheme
        (adapters/object_storage/goog4), which carries x-goog-* headers only. True if written, False on 412."""
        from datetime import datetime
        from urllib.parse import quote

        import urllib3

        path = f"/{self._bucket}/{key}"
        headers = self._goog4_headers(path, body, content_type, datetime.now(UTC))
        scheme = "https" if provcfg.MINIO_SECURE else "http"
        resp = urllib3.PoolManager().request("PUT", f"{scheme}://{provcfg.MINIO_ENDPOINT}{quote(path, safe='/~')}",
                                             body=body, headers=headers, timeout=urllib3.Timeout(connect=10, read=60),
                                             retries=urllib3.Retry(total=2, status_forcelist=(500, 502, 503, 504),
                                                                   allowed_methods=None))
        if resp.status in (200, 201):
            return True
        if resp.status in (409, 412):
            return False
        # A REFUSAL SAYS EXACTLY WHAT HAPPENED (it reaches the reply slot's not_kept_why and the log): the status, GCS's
        # error code and message, and the NAMES of the headers sent - never a value (the signature, the key id)
        text = resp.data.decode("utf-8", "replace")

        def tag(name: str) -> str:
            return text.split(f"<{name}>")[1].split(f"</{name}>")[0][:200] if f"<{name}>" in text else ""
        said = (f"GCS {resp.status} {tag('Code') or resp.status}"
                + (f" ({tag('Message')})" if tag("Message") else "")
                + f"; headers sent: {', '.join(sorted(h.lower() for h in headers))}")
        logger.warning("object store: the create-only write was refused - %s - key=%s", said, key)
        raise StorageError(f"minio conditional create failed for {key}: {said}")

    def _goog4_headers(self, path: str, body: bytes, content_type: str, now) -> dict[str, str]:
        """The create-only write's headers on GCS, signed GCS's own way: Content-Type, Content-Length, Content-MD5,
        x-goog-if-generation-match: 0, and the GOOG4 date, payload hash and Authorization - no x-amz-* header."""
        import base64
        import hashlib

        from meshpipeline.adapters.object_storage.goog4 import sign
        return sign(method="PUT", host=str(provcfg.MINIO_ENDPOINT), path=path,
                    region=str(provcfg.MINIO_REGION or "auto"), access_key=str(provcfg.MINIO_ACCESS_KEY),
                    secret_key=str(provcfg.MINIO_SECRET_KEY),
                    headers={"Content-Type": content_type, "Content-Length": str(len(body)),
                             "Content-MD5": base64.b64encode(hashlib.md5(body).digest()).decode(),  # noqa: S324
                             **self._GCS_CREATE},
                    now=now)

    def create_object_if_absent(self, *, local_path: Path, object_key: str,
                                content_type: str | None = None) -> bool:
        """Write the file as `object_key` only if nothing is there; True if this call wrote it, False if it
        already existed. A PRECONDITION write, atomic on the server, with the backend's own create-only header
        (_create_headers); a server that refuses that header outright (it writes nothing) is asked once more with
        the other one. The low-level request is used because fput_object offers no way to add a precondition.
        Proven on the live bucket by tools/probe_create_once.py; on a stand-in server by the unit tests."""
        key = normalize_key(object_key)
        body = Path(local_path).read_bytes()
        if self._google():
            return self._goog4_create(key, body, content_type or "application/octet-stream")
        client = None
        last: Exception | None = None
        for cond in self._create_headers():
            try:
                if client is None:
                    client = self._client()
                    self._ensure_bucket(client)
                client._execute("PUT", self._bucket, key, body=body,
                                headers={"Content-Type": content_type or "application/octet-stream", **cond})
                return True
            except Exception as exc:  # noqa: BLE001
                if getattr(exc, "code", "") in ("PreconditionFailed", "ConditionalRequestConflict") \
                        or getattr(exc, "status", None) in (409, 412):
                    return False
                last = exc
                if getattr(exc, "code", "") in self._HEADER_REFUSED:
                    logger.warning("MinioStore: the store refused the %s precondition (%s) - asking with the other",
                                   next(iter(cond)), getattr(exc, "code", ""))
                    continue
                break
        raise StorageError(f"minio conditional create failed for {key}: {last}") from last

    #: The part a streamed upload is sent in: the memory one stream holds, and at the store's limit
    #: of 10,000 parts a ceiling of 640 GB on one object.
    STREAM_PART_BYTES = 64 * 1024 * 1024

    def upload_stream(self, *, chunks, object_key: str,
                      content_type: str | None = None) -> StoredObject:
        """Store the bytes `chunks` yields, of a length nobody knows up front, as one object - a
        multipart upload in STREAM_PART_BYTES parts, so nothing is written to disk and only a part
        is held at a time (RUN-7: a big result goes from its exchange bucket straight to here).
        The checksum returned is the md5 of the bytes sent, measured on the way."""
        key = normalize_key(object_key)
        reader = ChunkReader(chunks)
        try:
            client = self._client()
            self._ensure_bucket(client)
            client.put_object(bucket_name=self._bucket, object_name=key, data=reader, length=-1,
                              part_size=self.STREAM_PART_BYTES,
                              content_type=content_type or "application/octet-stream")
        except Exception as exc:  # noqa: BLE001
            raise StorageError(f"minio streamed upload failed for {key}: {exc}") from exc
        return StoredObject(object_key=key, size_bytes=reader.size, content_type=content_type,
                            checksum=reader.md5_hex())

    def get_bytes(self, *, object_key: str) -> bytes:
        from minio.error import S3Error
        key = normalize_key(object_key)
        resp = None
        try:
            resp = self._client().get_object(self._bucket, key)
            return resp.read()
        except S3Error as exc:
            if exc.code in ("NoSuchKey", "NoSuchObject"):
                raise ObjectNotFound(f"object not found: {key}") from exc
            raise StorageError(f"could not read {key}") from exc
        finally:
            if resp is not None:
                resp.close()
                resp.release_conn()

    def download_file(self, *, object_key: str, destination: Path) -> None:
        key = normalize_key(object_key)
        from minio.error import S3Error
        try:
            Path(destination).parent.mkdir(parents=True, exist_ok=True)
            self._client().fget_object(self._bucket, key, str(destination))
        except S3Error as exc:
            # An object that is NOT THERE is a different fact from a store we could not reach,
            # and callers act on the difference: a missing object is a data-integrity failure
            # nobody should retry, while an unreachable provider is transient. Collapsing both
            # into StorageError made a vanished upload look retryable. GCS already distinguishes
            # them; this keeps the two backends answering the same question the same way.
            if getattr(exc, "code", "") in ("NoSuchKey", "NoSuchObject"):
                raise ObjectNotFound(f"minio object not found: {key}") from exc
            raise StorageError(f"minio download failed for {key}: {exc}") from exc
        except Exception as exc:  # noqa: BLE001
            raise StorageError(f"minio download failed for {key}: {exc}") from exc

    def create_download_url(self, *, object_key: str, expires_in: timedelta,
                            download_name: str | None = None) -> str:
        key = normalize_key(object_key)
        try:
            # Signed against the PUBLIC address, not the one this process dials. The recipient is a
            # browser, which does not share this process's view of the network, and the host is
            # part of the signature - so signing with the internal address yields a URL that
            # cannot be resolved and cannot be repaired by rewriting it. See MINIO_PUBLIC_ENDPOINT.
            client = self._client(endpoint=provcfg.MINIO_PUBLIC_ENDPOINT)
            if download_name:
                # response-content-disposition is part of the signed query; MinIO and Google Cloud
                # Storage's S3-interoperability API both honour it on a signed GET.
                return client.presigned_get_object(
                    self._bucket, key, expires=expires_in,
                    response_headers={"response-content-disposition":
                                      attachment_disposition(download_name)})
            return client.presigned_get_object(self._bucket, key, expires=expires_in)
        except Exception as exc:  # noqa: BLE001
            raise StorageError(f"minio signed url failed for {key}: {exc}") from exc

    def create_upload_url(self, *, object_key: str, expires_in: timedelta) -> str:
        key = normalize_key(object_key)
        try:
            # Signed against the PUBLIC address for the reason create_download_url is: the client
            # holding it is a browser or a script outside this process's network, and the host is
            # part of the signature. Only the host is signed, so the client may send the body with
            # any Content-Type; the grant is a PUT of this one key until the URL expires. On Google
            # Cloud Storage this is its S3-interoperability endpoint, which accepts SigV4 URLs made
            # with the deployment's HMAC key exactly as it accepts the signed downloads.
            client = self._client(endpoint=provcfg.MINIO_PUBLIC_ENDPOINT)
            return client.presigned_put_object(self._bucket, key, expires=expires_in)
        except Exception as exc:  # noqa: BLE001
            raise StorageError(f"minio signed upload url failed for {key}: {exc}") from exc

    def stat_object(self, *, object_key: str) -> StoredObject:
        key = normalize_key(object_key)
        from minio.error import S3Error
        try:
            st = self._client().stat_object(self._bucket, key)
        except S3Error as exc:
            if exc.code in ("NoSuchKey", "NoSuchObject"):
                raise ObjectNotFound(f"minio object not found: {key}") from exc
            raise StorageError(f"minio stat failed for {key}: {exc}") from exc
        except Exception as exc:  # noqa: BLE001
            raise StorageError(f"minio stat failed for {key}: {exc}") from exc
        return StoredObject(object_key=key, size_bytes=int(st.size or 0),
                            content_type=getattr(st, "content_type", None),
                            checksum=(getattr(st, "etag", None) or "").strip('"') or None)

    def delete_object(self, *, object_key: str) -> None:
        key = normalize_key(object_key)
        try:
            self._client().remove_object(self._bucket, key)
        except Exception as exc:  # noqa: BLE001
            raise StorageError(f"minio delete failed for {key}: {exc}") from exc

    def exists(self, *, object_key: str) -> bool:
        key = normalize_key(object_key)
        from minio.error import S3Error
        try:
            self._client().stat_object(self._bucket, key)
            return True
        except S3Error as exc:
            if exc.code in ("NoSuchKey", "NoSuchObject"):
                return False
            raise StorageError(f"minio exists failed for {key}: {exc}") from exc
        except Exception as exc:  # noqa: BLE001
            raise StorageError(f"minio exists failed for {key}: {exc}") from exc

    def object_checksum(self, *, object_key: str) -> str | None:
        key = normalize_key(object_key)
        try:
            st = self._client().stat_object(self._bucket, key)
            return (getattr(st, "etag", None) or "").strip('"') or None
        except Exception:  # noqa: BLE001
            return None
