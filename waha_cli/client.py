"""The only network layer in this tool.

Every request goes through allowlist.check_request() before a socket is
opened. Requests are strictly sequential with a minimum gap, redirects are
never followed, and no proxy is used (plain http.client to the configured origin;
HTTPS certificates are verified).
"""

import http.client
import json
import os
import tempfile
import time
from urllib.parse import quote, urlencode

from . import allowlist
from .redact import learn_prefixes

RETRY_STATUSES = {429, 502, 503, 504}
USER_AGENT = "waha-cli-readonly/1.0"
MAX_JSON_BYTES = 64 * 1024 * 1024


class HttpError(Exception):
    def __init__(self, status, route_id, detail=""):
        self.status = status
        self.route_id = route_id
        self.detail = detail
        super().__init__(f"WAHA returned HTTP {status} for {route_id}" + (f": {detail}" if detail else ""))


class NetworkError(Exception):
    pass


class HttpTransport:
    """Real transport. Receives only already-checked requests."""

    def __init__(self, timeout):
        self.timeout = timeout

    def open(self, checked, headers):
        https = checked.scheme == "https"
        connection = http.client.HTTPSConnection if https else http.client.HTTPConnection
        # Explicit default port: with port=None, http.client would parse a bare IPv6 host's last group as the port.
        port = checked.port or (443 if https else 80)
        conn = connection(checked.host, port, timeout=self.timeout)
        try:
            conn.request("GET", checked.target, headers=headers)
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


class ReadOnlyClient:
    def __init__(self, config, redactor, transport=None, clock=time.monotonic, sleep=time.sleep):
        self.base_url = config.base_url
        self._key = config.api_key
        self.min_interval = config.min_interval
        self.redactor = redactor
        self.transport = transport or HttpTransport(config.timeout)
        self._clock = clock
        self._sleep = sleep
        self._last_end = None
        self.request_log = []  # (route_id, target) of requests actually sent

    # URL building -------------------------------------------------------
    def url(self, segments, query=None):
        path = "/" + "/".join(quote(str(s), safe="@") for s in segments)
        items = [(k, v) for k, v in (query or {}).items() if v is not None]
        encoded = urlencode([(k, _qs_value(v)) for k, v in items], safe=",/")
        return self.base_url + path + ("?" + encoded if encoded else "")

    # Requests -----------------------------------------------------------
    def get_json(self, segments, query=None):
        resp, checked = self._send(self.url(segments, query))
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
            raise HttpError(resp.status, checked.route.id, "response too large")
        try:
            data = json.loads(body.decode("utf-8")) if body else None
        except (UnicodeDecodeError, ValueError):
            raise HttpError(resp.status, checked.route.id, "response was not JSON") from None
        learn_prefixes(self.redactor, data)
        return data

    def download_file(self, files_path, dest_path):
        """GET /api/files/<files_path> into dest_path, replacing any existing file. Returns bytes written."""
        resp, _ = self._send(self.url(["api", "files", *files_path.split("/")]))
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

    def _send(self, url):
        # Guard first: nothing below runs for a refused request.
        checked = allowlist.check_request("GET", url, self.base_url)
        headers = {
            "X-Api-Key": self._key,
            "Accept": "*/*" if checked.route.binary else "application/json",
            "User-Agent": USER_AGENT,
        }
        attempts = 2  # one retry on RETRY_STATUSES
        for attempt in range(attempts):
            self._pace()
            try:
                self.request_log.append((checked.route.id, checked.target))
                resp = self.transport.open(checked, headers)
            except (OSError, http.client.HTTPException) as exc:
                raise NetworkError(
                    self.redactor.text(f"network error for {checked.route.id}: {type(exc).__name__}: {exc}")
                ) from None
            finally:
                self._last_end = self._clock()
            if 200 <= resp.status < 300:
                return resp, checked
            if resp.status in RETRY_STATUSES and attempt + 1 < attempts:
                resp.close()
                self._sleep(2.0)
                continue
            detail = self._error_detail(resp)
            raise HttpError(resp.status, checked.route.id, self.redactor.text(detail))
        raise AssertionError("unreachable")

    def _pace(self):
        if self._last_end is None:
            return
        wait = self._last_end + self.min_interval - self._clock()
        if wait > 0:
            self._sleep(wait)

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
