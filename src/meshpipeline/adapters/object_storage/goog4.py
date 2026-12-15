# Responsibility: Sign one object-store request with an HMAC key in Google Cloud Storage's own V4 scheme
# (GOOG4-HMAC-SHA256: x-goog-date, x-goog-content-sha256), so a request that carries an x-goog-* precondition never
# also carries the x-amz-* headers an S3 signer adds - GCS refuses that mix with 400 ExcessHeaderValues (live run 3,
# 15 Dec: every message sent during a run was "not kept"). The same code signs AWS4 (the S3 scheme) for its tests.
# Boundaries: pure signing over the given method, URL parts, headers and time; sending is the adapter's.
from __future__ import annotations

import hashlib
import hmac
from datetime import datetime
from urllib.parse import quote

UNSIGNED = "UNSIGNED-PAYLOAD"
#: (header prefix, key prefix, service, request terminator) per scheme
SCHEMES = {"GOOG4": ("x-goog", "GOOG4", "storage", "goog4_request"),
           "AWS4": ("x-amz", "AWS4", "s3", "aws4_request")}


def _h(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def sign(*, method: str, host: str, path: str, region: str, access_key: str, secret_key: str,
         headers: dict[str, str], now: datetime, scheme: str = "GOOG4", payload_hash: str = UNSIGNED,
         query: str = "") -> dict[str, str]:
    """The headers to send: `headers` plus Host, the scheme's date and payload-hash headers and Authorization.
    `path` is the request path before encoding ("/bucket/key"); `now` is UTC."""
    hdr_prefix, key_prefix, service, term = SCHEMES[scheme]
    stamp, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    out = {**headers, "Host": host, f"{hdr_prefix}-date": stamp, f"{hdr_prefix}-content-sha256": payload_hash}
    canon = {k.lower().strip(): " ".join(str(v).split()) for k, v in out.items()}
    names = sorted(canon)
    signed = ";".join(names)
    request = "\n".join([method.upper(), quote(path, safe="/~"), query,
                         "".join(f"{n}:{canon[n]}\n" for n in names), signed, payload_hash])
    scope = f"{day}/{region}/{service}/{term}"
    to_sign = "\n".join([f"{key_prefix}-HMAC-SHA256", stamp, scope,
                         hashlib.sha256(request.encode("utf-8")).hexdigest()])
    key = _h(_h(_h(_h(f"{key_prefix}{secret_key}".encode(), day), region), service), term)
    sig = hmac.new(key, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    out["Authorization"] = (f"{key_prefix}-HMAC-SHA256 Credential={access_key}/{scope}, "
                            f"SignedHeaders={signed}, Signature={sig}")
    return out
