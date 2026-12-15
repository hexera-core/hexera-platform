# Responsibility: A small S3 / GCS-XML stand-in server for the object store adapter's tests: the real MinioStore talks
# to it over HTTP.
# Boundaries: test helper only; loopback, no signature check.
"""A tiny S3/GCS-XML stand-in for tests: PUT (with If-None-Match: * and x-goog-if-generation-match: 0 honoured
atomically), GET, HEAD, DELETE on objects; HEAD/PUT on the bucket. Anyone may call it (no signature check)."""
from __future__ import annotations

import threading
from datetime import UTC
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

_ERR = ('<?xml version="1.0" encoding="UTF-8"?><Error><Code>{code}</Code><Message>{msg}</Message>'
        '<Key>{key}</Key><BucketName>{bucket}</BucketName><Resource>/{bucket}/{key}</Resource>'
        '<RequestId>1</RequestId><HostId>1</HostId></Error>')


class S3Stub:
    def __init__(self, *, gcs: bool = False, ignore_s3_header: bool = False, deny: bool = False,
                 google_hmac: str | None = None):
        self.objects: dict[str, bytes] = {}
        self.buckets: set[str] = set()
        self.lock = threading.Lock()
        self.requests: list[tuple[str, str, dict]] = []
        self.gcs = gcs                   # refuses a PUT carrying If-None-Match outright (writes nothing)
        self.ignore_s3_header = ignore_s3_header   # takes If-None-Match on a PUT and ignores it (writes over)
        self.deny = deny                 # refuses every object write (a key without the right to write)
        # GOOGLE CLOUD STORAGE WITH AN HMAC KEY (this secret), as the dev bucket answered on 15 Dec: a request mixing
        # x-amz-* and x-goog-* headers is refused with 400 ExcessHeaderValues; If-None-Match on a PUT is ignored (a
        # second write overwrites); a GOOG4-HMAC-SHA256 request must carry a signature that checks out.
        self.google_hmac = google_hmac
        if google_hmac:
            self.ignore_s3_header = True
        stub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _split(self):
                path = urlparse(self.path).path.lstrip("/")
                bucket, _, key = path.partition("/")
                return bucket, key

            def _send(self, code, body=b"", ctype="application/xml"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("ETag", '"0"')
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def _err(self, code, s3code, bucket, key):
                self._send(code, _ERR.format(code=s3code, msg=s3code, key=key, bucket=bucket).encode())

            def do_PUT(self):
                bucket, key = self._split()
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n)
                stub.requests.append(("PUT", key, dict(self.headers)))
                if not key:
                    stub.buckets.add(bucket)
                    return self._send(200)
                if stub.deny:
                    return self._err(403, "AccessDenied", bucket, key)
                if stub.google_hmac:
                    names = {k.lower() for k in self.headers}
                    if any(n.startswith("x-amz-") for n in names) and any(n.startswith("x-goog-") for n in names):
                        return self._err(400, "ExcessHeaderValues", bucket, key)
                    if not stub.signed_ok(self, f"/{bucket}/{key}"):
                        return self._err(403, "SignatureDoesNotMatch", bucket, key)
                if stub.gcs and self.headers.get("If-None-Match"):
                    return self._err(501, "NotImplemented", bucket, key)
                with stub.lock:
                    cond = (self.headers.get("If-None-Match") == "*" and not stub.ignore_s3_header) or \
                        self.headers.get("x-goog-if-generation-match") == "0"
                    if cond and key in stub.objects:
                        return self._err(412, "PreconditionFailed", bucket, key)
                    stub.objects[key] = body
                self._send(200)

            def do_GET(self):
                bucket, key = self._split()
                if key in stub.objects:
                    return self._send(200, stub.objects[key], "application/octet-stream")
                if not key:
                    return self._send(200, b'<?xml version="1.0"?><LocationConstraint>us-east-1</LocationConstraint>')
                self._err(404, "NoSuchKey", bucket, key)

            def do_HEAD(self):
                bucket, key = self._split()
                if not key:
                    return self._send(200)
                if key in stub.objects:
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(stub.objects[key])))
                    self.send_header("ETag", '"0"')
                    self.send_header("Last-Modified", formatdate(usegmt=True))
                    self.send_header("Content-Type", "application/octet-stream")
                    self.end_headers()
                    return
                self._err(404, "NoSuchKey", bucket, key)

            def do_DELETE(self):
                bucket, key = self._split()
                stub.objects.pop(key, None)
                self._send(204)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.endpoint = f"127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def signed_ok(self, handler, path: str) -> bool:
        """A GOOG4 request's signature recomputed from the headers it signed (other schemes pass unchecked)."""
        from datetime import datetime
        from urllib.parse import unquote

        from meshpipeline.adapters.object_storage.goog4 import sign
        auth = handler.headers.get("Authorization", "")
        if not auth.startswith("GOOG4-HMAC-SHA256 "):
            return True
        parts = dict(p.strip().split("=", 1) for p in auth.split(" ", 1)[1].split(","))
        ak, day, region = parts["Credential"].split("/")[:3]
        stamp = handler.headers["x-goog-date"]
        names = parts["SignedHeaders"].split(";")
        given = {n: handler.headers[n] for n in names if n not in ("host", "x-goog-date", "x-goog-content-sha256")}
        again = sign(method="PUT", host=handler.headers["Host"], path=unquote(path), region=region, access_key=ak,
                     secret_key=self.google_hmac, headers=given, payload_hash=handler.headers["x-goog-content-sha256"],
                     now=datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC))
        return again["Authorization"] == auth

    def close(self):
        if self.server is not None:        # (twice is fine: a second shutdown would wait for ever)
            self.server.shutdown()
            self.server.server_close()
            self.server = None
