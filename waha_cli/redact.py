"""Output scrubbing. Everything this tool prints passes through a Redactor.

WAHA builds media.url as WAHA_BASE_URL + "/api/files/<session>/<file>". In
production WAHA_BASE_URL is a secret public capability prefix, so any absolute
URL up to and including "/api/files/" is collapsed to "files/". The prefix is
detected structurally from the text itself (never read from WAHA's .env), and
every prefix seen that way is remembered so a bare occurrence elsewhere in the
same run is scrubbed too.
"""

import re

FILES_MARKER = "/api/files/"

# scheme://anything-without-whitespace-or-quotes, non-greedy up to the first /api/files/
_FILES_URL = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s\"'<>]*?/api/files/")
# protocol-relative form: //host/prefix/api/files/
_FILES_URL_RELATIVE = re.compile(r"(?<![:\w])//[^\s\"'<>/]+[^\s\"'<>]*?/api/files/")
# Capability-looking path segments (/f-<hex>, /mcp-<hex>), with or without an origin.
_CAPABILITY = re.compile(r"(?i)(?:\b[a-z][a-z0-9+.-]*://[^\s\"'<>/]+)?/(?:f|mcp)-[0-9a-f]{16,}\b")
# user:password@ in URLs
_URL_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^\s\"'<>/@]+@")

REDACTED = "[redacted]"

# Keys whose string values are secrets wherever they appear (compared case-insensitively).
SENSITIVE_KEYS = frozenset(
    {
        "x-api-key", "apikey", "api_key", "password", "passwd", "secret", "token", "authorization",
        "mediakey", "messagesecret", "encryptionkey", "privatekey",
    }
)


class Redactor:
    def __init__(self, secrets=()):
        self._literals = sorted({s for s in secrets if s and len(s) >= 6}, key=len, reverse=True)
        self._prefixes = set()

    def learn_prefix_from_url(self, url):
        """Remember the part before /api/files/ of a URL WAHA returned."""
        if isinstance(url, str) and FILES_MARKER in url:
            prefix = url.split(FILES_MARKER, 1)[0]
            if "://" in prefix or prefix.startswith("//"):
                self._prefixes.add(prefix.rstrip("/"))

    def text(self, s):
        if not isinstance(s, str):
            return s
        out = s
        for secret in self._literals:
            out = out.replace(secret, REDACTED)
        out = _FILES_URL.sub("files/", out)
        out = _FILES_URL_RELATIVE.sub("files/", out)
        for prefix in sorted(self._prefixes, key=len, reverse=True):
            if len(prefix) > len("http://x"):
                out = out.replace(prefix, "[redacted:capability-prefix]")
        out = _CAPABILITY.sub("[redacted:capability-url]", out)
        out = _URL_USERINFO.sub(r"\1[redacted]@", out)
        return out

    def data(self, value, _parent_key=None):
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, list):
            if _parent_key is not None and _parent_key.lower() == "customheaders":
                return [self._header(v) for v in value]
            return [self.data(v, _parent_key) for v in value]
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                lk = k.lower() if isinstance(k, str) else k
                if lk in SENSITIVE_KEYS and v not in (None, "", {}, []):
                    out[k] = REDACTED if not isinstance(v, (dict, list)) else self._blank(v)
                elif lk == "key" and isinstance(_parent_key, str) and _parent_key.lower() == "hmac" and v:
                    out[k] = REDACTED
                else:
                    out[k] = self.data(v, k if isinstance(k, str) else None)
            return out
        return value

    def _header(self, item):
        if isinstance(item, dict):
            return {k: (REDACTED if k == "value" and v else self.data(v)) for k, v in item.items()}
        return self.data(item)

    def _blank(self, value):
        if isinstance(value, dict):
            return {k: REDACTED for k in value}
        return [REDACTED for _ in value]


def local_file_ref(url):
    """'<anything>/api/files/default/X.jpg' -> 'files/default/X.jpg' (None if not a files URL)."""
    if isinstance(url, str) and FILES_MARKER in url:
        return "files/" + url.split(FILES_MARKER, 1)[1]
    return None


def learn_prefixes(redactor, value):
    """Walk a decoded JSON response and learn every capability prefix in media URLs."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
        elif isinstance(item, str) and FILES_MARKER in item:
            for match in _FILES_URL.finditer(item):
                redactor.learn_prefix_from_url(match.group(0))
