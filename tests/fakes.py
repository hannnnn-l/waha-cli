"""Test doubles: a transport that records guarded requests and never touches the network."""

import io
import json
from urllib.parse import parse_qsl, urlsplit

from waha_cli import cli

TEST_KEY = "testkey_0123456789abcdef_SHOULD_NEVER_BE_PRINTED"
CAPABILITY_BASE = "https://waha-mcp.example.test/f-0123456789abcdef0123456789abcdef"


class FakeResponse:
    def __init__(self, status, body=b""):
        self.status = status
        if isinstance(body, (dict, list)) or body is None:
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self._buf = io.BytesIO(body)
        self.headers = {}
        self.closed = False

    def read(self, limit=None):
        return self._buf.read() if limit is None else self._buf.read(limit)

    def close(self):
        self.closed = True


class FakeTransport:
    """handler(route_id, path, query) -> (status, body)."""

    def __init__(self, handler=None):
        self.handler = handler or (lambda route_id, path, query: (200, {}))
        self.calls = []

    def open(self, checked, headers):
        parts = urlsplit(checked.target)
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        self.calls.append({"route": checked.route.id, "target": checked.target, "path": parts.path,
                           "query": query, "headers": dict(headers)})
        status, body = self.handler(checked.route.id, parts.path, query)
        return FakeResponse(status, body)

    def routes(self):
        return [c["route"] for c in self.calls]


class FakeClock:
    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def run_cli(argv, handler=None, env_extra=None, transport=None):
    transport = transport or FakeTransport(handler)
    clock = FakeClock()
    env = {"WAHA_MCP_READONLY_KEY": TEST_KEY, "WAHA_CLI_ENV_FILE": "/nonexistent/.env"}
    env.update(env_extra or {})
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, env=env, transport=transport, stdout=out, stderr=err, clock=clock.clock, sleep=clock.sleep)
    return code, out.getvalue(), err.getvalue(), transport, clock
