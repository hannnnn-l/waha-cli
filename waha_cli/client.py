"""The only network layer in this tool.

Two rules protect the API key, checked before a socket is opened: a request must be
for the configured server's origin, and no path component may be "." or ".." after
decoding (a reverse proxy in front of WAHA could resolve those into a different path).
Requests are sequential, redirects are never followed, and no proxy is used (plain
http.client; HTTPS certificates are verified). Reads get one retry on 429/502/503/504;
writes (sends, reactions) never do, because a retry could send twice.
"""

import http.client
import json
import os
import tempfile
import time
from dataclasses import dataclass
from typing import Optional
from urllib.parse import quote, unquote, urlencode, urlsplit

from . import __version__

RETRY_STATUSES = {429, 502, 503, 504}
USER_AGENT = f"waha-cli/{__version__}"
MAX_JSON_BYTES = 64 * 1024 * 1024


class RefusedError(Exception):
    def __init__(self, message):
        super().__init__(f"refused: {message}")


class HttpError(Exception):
    def __init__(self, status, path, detail=""):
        self.status = status
        self.path = path
        self.detail = detail
        super().__init__(f"WAHA returned HTTP {status} for {path}" + (f": {detail}" if detail else ""))


class NetworkError(Exception):
    pass


@dataclass(frozen=True)
class Request:
    scheme: str
    host: str
    port: Optional[int]
    target: str  # path?query exactly as it goes on the wire

    @property
    def path(self):
        return self.target.split("?", 1)[0]


def _origin(url):
    parts = urlsplit(url)
    return parts.scheme, (parts.hostname or "").lower(), parts.port


def check_url(url, base_url):
    """The Request for `url`, or RefusedError if it's for another origin or has a '.'/'..' path component."""
    try:
        parts = urlsplit(url)
        origin = _origin(url)
    except ValueError:
        raise RefusedError("invalid URL") from None
    if origin != _origin(base_url):
        raise RefusedError("not the configured server")
    components = unquote(parts.path).replace("\\", "/").split("/")
    if "." in components or ".." in components:
        raise RefusedError(f"'.' or '..' in path {parts.path}")
    return Request(parts.scheme, parts.hostname, parts.port, parts.path + ("?" + parts.query if parts.query else ""))


class HttpTransport:
    def __init__(self, timeout):
        self.timeout = timeout

    def open(self, request, headers, method="GET", body=None):
        https = request.scheme == "https"
        connection = http.client.HTTPSConnection if https else http.client.HTTPConnection
        # Explicit default port: with port=None, http.client would parse a bare IPv6 host's last group as the port.
        port = request.port or (443 if https else 80)
        conn = connection(request.host, port, timeout=self.timeout)
        try:
            conn.request(method, request.target, body=body, headers=headers)
            resp = conn.getresponse()
        except BaseException:
            conn.close()
            raise
        return _Response(conn, resp)


class _Response:
    def __init__(self, conn, resp):
        self._conn = conn
        self._resp = resp
        self.status = resp.status
        self.headers = {k.lower(): v for k, v in resp.getheaders()}

    def read(self, limit=None):
        return self._resp.read() if limit is None else self._resp.read(limit)

    def close(self):
        self._conn.close()


class Client:
    def __init__(self, config, redactor, transport=None, sleep=time.sleep):
        self.base_url = config.base_url
        self._key = config.api_key
        self.redactor = redactor
        self.transport = transport or HttpTransport(config.timeout)
        self._sleep = sleep  # only for the retry back-off

    # URL building -------------------------------------------------------
    def url(self, segments, query=None):
        path = "/" + "/".join(quote(str(s), safe="@") for s in segments)
        items = [(k, v) for k, v in (query or {}).items() if v is not None]
        encoded = urlencode([(k, _qs_value(v)) for k, v in items], safe=",/")
        return self.base_url + path + ("?" + encoded if encoded else "")

    # Requests -----------------------------------------------------------
    def get_json(self, segments, query=None):
        return self._read_json(*self._send(self.url(segments, query)))

    def send_json(self, method, segments, body):
        """POST/PUT a JSON body (bytes) and return the decoded response. Never retried."""
        return self._read_json(*self._send(self.url(segments), method=method, body=body))

    @staticmethod
    def _read_json(resp, request):
        chunks, size = [], 0
        try:
            while size <= MAX_JSON_BYTES:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
        finally:
            resp.close()
        body = b"".join(chunks)
        if len(body) > MAX_JSON_BYTES:
            raise HttpError(resp.status, request.path, "response too large")
        try:
            data = json.loads(body.decode("utf-8")) if body else None
        except (UnicodeDecodeError, ValueError):
            raise HttpError(resp.status, request.path, "response was not JSON") from None
        return data

    def download_file(self, files_path, dest_path):
        """GET /api/files/<files_path> into dest_path, replacing any existing file. Returns bytes written."""
        resp, _ = self._send(self.url(["api", "files", *files_path.split("/")]), accept="*/*")
        fd, tmp = tempfile.mkstemp(prefix=".waha-cli-", dir=os.path.dirname(os.path.abspath(dest_path)))
        written = 0
        try:
            with os.fdopen(fd, "wb") as out:
                while True:
                    chunk = resp.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    written += len(chunk)
            os.replace(tmp, dest_path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
        finally:
            resp.close()
        return written

    def _send(self, url, accept="application/json", method="GET", body=None):
        request = check_url(url, self.base_url)  # nothing below runs for a refused request
        headers = {"X-Api-Key": self._key, "Accept": accept, "User-Agent": USER_AGENT}
        if body is not None:
            headers["Content-Type"] = "application/json"
        attempts = 2 if method == "GET" else 1  # reads: one retry on RETRY_STATUSES; writes: none
        for attempt in range(attempts):
            try:
                resp = self.transport.open(request, headers, method=method, body=body)
            except (OSError, http.client.HTTPException) as exc:
                raise NetworkError(
                    self.redactor.text(f"network error for {request.path}: {type(exc).__name__}: {exc}")
                ) from None
            if 200 <= resp.status < 300:
                return resp, request
            if resp.status in RETRY_STATUSES and attempt + 1 < attempts:
                resp.close()
                self._sleep(2.0)
                continue
            detail = self._error_detail(resp)
            raise HttpError(resp.status, request.path, self.redactor.text(detail))
        raise AssertionError("unreachable")

    @staticmethod
    def _error_detail(resp):
        try:
            body = resp.read(8192)
        except Exception:
            body = b""
        finally:
            resp.close()
        try:
            data = json.loads(body.decode("utf-8"))
            if isinstance(data, dict):
                msg = data.get("message") or data.get("error") or ""
                if isinstance(msg, list):
                    msg = "; ".join(str(m) for m in msg)
                return str(msg)[:300]
        except (UnicodeDecodeError, ValueError):
            pass
        return body.decode("utf-8", "replace")[:200]


def _qs_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)
