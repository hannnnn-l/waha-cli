"""Output scrubbing. Everything this tool prints passes through a Redactor.

It removes the API key wherever it appears, user:password@ in URLs, and the values
of secret-looking keys (session config passwords, webhook HMAC keys and custom
headers, mediaKey and the like).
"""

import re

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

    def text(self, s):
        if not isinstance(s, str):
            return s
        out = s
        for secret in self._literals:
            out = out.replace(secret, REDACTED)
        return _URL_USERINFO.sub(r"\1[redacted]@", out)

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
