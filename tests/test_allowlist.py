import json
import os
import unittest

from waha_cli import allowlist
from waha_cli.allowlist import GuardError, check_request
from waha_cli.client import ReadOnlyClient
from waha_cli.config import Config
from waha_cli.redact import Redactor

from tests.fakes import TEST_KEY, FakeTransport

BASE = "http://127.0.0.1:3001"
SPEC = "/tmp/waha-openapi.json"

# One allowed example per route: every route must stay reachable.
ALLOWED = {
    "server.version": "/api/server/version",
    "server.status": "/api/server/status",
    "sessions.list": "/api/sessions?all=true",
    "sessions.get": "/api/sessions/default",
    "sessions.me": "/api/sessions/default/me",
    "chats.list": "/api/default/chats?limit=5&offset=0&sortBy=conversationTimestamp&sortOrder=desc&merge=true",
    "chats.messages": "/api/default/chats/61400000000@c.us/messages?limit=5&downloadMedia=true"
                      "&filter.timestamp.gte=1757000000&filter.timestamp.lte=1757900000&filter.fromMe=false&filter.ack=READ",
    "chats.message": "/api/default/chats/61400000000@c.us/messages/false_61400000000@c.us_3EB0ABCDEF0123456789"
                     "?downloadMedia=true&merge=false",
    "contacts.list": "/api/contacts/all?session=default&limit=10&sortBy=name&sortOrder=asc",
    "contacts.get": "/api/default/contacts/61400000000@c.us",
    "groups.list": "/api/default/groups?limit=5&sortBy=subject&exclude=participants",
    "groups.count": "/api/default/groups/count",
    "groups.get": "/api/default/groups/120363000000000000@g.us",
    "groups.participants": "/api/default/groups/120363000000000000@g.us/participants/v2",
    "labels.list": "/api/default/labels",
    "labels.forChat": "/api/default/labels/chats/61400000000@c.us",
    "labels.chats": "/api/default/labels/1/chats",
    "lids.list": "/api/default/lids?limit=100&offset=0",
    "lids.count": "/api/default/lids/count",
    "files.get": "/api/files/default/3EB0ABCDEF0123456789.jpeg",
}

REFUSED_PATHS = [
    "/api/sendText?phone=61400000000&text=hi&session=default",  # GET that sends a message
    "/api/checkNumberStatus?phone=61400000000&session=default",
    "/api/messages?chatId=61400000000@c.us&session=default&limit=1&downloadMedia=false",
    "/api/default/auth/qr?format=image",
    "/api/default/auth/passkey/challenge",
    "/api/screenshot?session=default",
    "/api/sessions/default/start",
    "/api/sessions/default/stop",
    "/api/sessions/default/restart",
    "/api/sessions/default/logout",
    "/api/sessions/default/capping",
    "/api/sessions/default/timelock",
    "/api/sessions?expand=apps",
    "/api/sessions/default?expand=apps",
    "/api/default/presence",
    "/api/default/presence/61400000000@c.us",
    "/api/default/profile",
    "/api/default/chats/overview?limit=5",
    "/api/default/chats/61400000000@c.us/picture",
    "/api/default/groups/120363000000000000@g.us/picture",
    "/api/contacts/profile-picture?contactId=61400000000@c.us&session=default",
    "/api/contacts/check-exists?phone=61400000000&session=default",
    "/api/contacts/about?contactId=61400000000@c.us&session=default",
    "/api/contacts?contactId=61400000000@c.us&session=default",
    "/api/default/lids/123456@lid",
    "/api/default/lids/pn/61400000000",
    "/api/default/groups/join-info?code=abc",
    "/api/default/groups/120363000000000000@g.us/invite-code",
    "/api/default/groups/120363000000000000@g.us/participants/join-requests",
    "/api/default/groups/120363000000000000@g.us/settings/security/info-admin-only",
    "/api/default/channels",
    "/api/default/new-message-id",
    "/api/default/chats/61400000000@c.us/messages/read",
    "/api/keys",
    "/api/apps?session=default",
    "/api/server/environment?all=true",
    "/api/server/debug/cpu",
    "/api/server/stop",
    "/api/version",
    "/health",
    "/ping",
    "/mcp",
    "/dashboard",
    "/",
]


class GuardTests(unittest.TestCase):
    def test_every_route_has_an_allowed_example(self):
        self.assertEqual(set(ALLOWED), {r.id for r in allowlist.ROUTES})
        for route_id, target in ALLOWED.items():
            with self.subTest(route_id):
                self.assertEqual(check_request("GET", BASE + target, BASE).route.id, route_id)

    def test_non_get_methods_refused(self):
        for method in ("POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "get", "TRACE", ""):
            for target in ALLOWED.values():
                with self.subTest(method=method, target=target):
                    with self.assertRaises(GuardError):
                        check_request(method, BASE + target, BASE)

    def test_non_allowlisted_paths_refused(self):
        for target in REFUSED_PATHS:
            with self.subTest(target):
                with self.assertRaises(GuardError):
                    check_request("GET", BASE + target, BASE)

    def test_other_origins_refused(self):
        target = ALLOWED["server.version"]
        for origin in (
            "http://192.168.0.86:3001", "https://127.0.0.1:3001", "http://127.0.0.1:3002",
            "http://127.0.0.1", "http://evil.example:3001", "https://waha-mcp.example.test",
            "http://user:pw@127.0.0.1:3001", "file://", "ftp://127.0.0.1:3001",
        ):
            with self.subTest(origin):
                with self.assertRaises(GuardError):
                    check_request("GET", origin + target, BASE)
        with self.assertRaises(GuardError):
            check_request("GET", BASE + target + "#frag", BASE)

    def test_any_configured_origin_is_accepted(self):
        target = ALLOWED["server.version"]
        for base, scheme, host, port in (
            ("http://192.168.0.86:3001", "http", "192.168.0.86", 3001),
            ("https://waha.example.test", "https", "waha.example.test", None),
            ("http://[fd00::1]:3001", "http", "fd00::1", 3001),
        ):
            with self.subTest(base):
                checked = check_request("GET", base + target, base)
                self.assertEqual((checked.scheme, checked.host, checked.port), (scheme, host, port))
                with self.assertRaises(GuardError):
                    check_request("GET", BASE + target, base)

    def test_transport_uses_tls_for_https(self):
        from unittest import mock
        from waha_cli import client as client_module

        opened = []

        class FakeConnection:
            def __init__(self, host, port, timeout):
                opened.append((type(self).__name__, host, port))

            def request(self, method, target, headers):
                raise OSError("stop before the network")

            def close(self):
                pass

        class HTTPSConnection(FakeConnection):
            pass

        class HTTPConnection(FakeConnection):
            pass

        with mock.patch.object(client_module.http.client, "HTTPSConnection", HTTPSConnection), \
                mock.patch.object(client_module.http.client, "HTTPConnection", HTTPConnection):
            transport = client_module.HttpTransport(timeout=5)
            for base in ("https://waha.example.test", "http://[fd00::1]", "http://127.0.0.1:3001"):
                checked = check_request("GET", base + ALLOWED["server.version"], base)
                with self.assertRaises(OSError):
                    transport.open(checked, {})
        self.assertEqual(opened, [("HTTPSConnection", "waha.example.test", 443),
                                  ("HTTPConnection", "fd00::1", 80),
                                  ("HTTPConnection", "127.0.0.1", 3001)])

    def test_path_tricks_refused(self):
        for target in (
            "/api/files/default/../../etc/passwd",
            "/api/files/default/..%2F..%2Fetc%2Fpasswd",
            "/api/files/default%2F3EB0.jpeg",
            "/api/files/default/3EB0%252Ejpeg",
            "/api/server/version/",
            "/api//server/version",
            "/api/server/./version",
            "/api/sessions/chats",          # reserved session name
            "/api/sendText/chats",
            "/api/default/labels/chats/chats",
            "/api/files/default/.hidden",
            "/api/files/default/3EB0.jpeg\r\nX-Evil: 1",
            "/api/server/version%00",
            "/api/default/chats/61400000000@c.us/messages?limit=1&downloadMedia=true&x=%ZZ",
        ):
            with self.subTest(target):
                with self.assertRaises(GuardError):
                    check_request("GET", BASE + target, BASE)

    def test_query_validation(self):
        messages = "/api/default/chats/61400000000@c.us/messages"
        single = messages + "/false_61400000000@c.us_3EB0ABCDEF"
        for target in (
            messages + "?limit=5",                                  # downloadMedia omitted
            messages + "?limit=5&downloadMedia=false",              # message reads always send true
            messages + "?limit=5&downloadMedia=1",
            messages + "?limit=5&downloadMedia=True",
            messages + "?downloadMedia=true",                       # limit omitted
            messages + "?limit=5&downloadMedia=true&downloadMedia=true",
            messages + "?limit=5&downloadMedia=true&x-api-key=abc",
            messages + "?limit=5000&downloadMedia=true",
            messages + "?limit=-1&downloadMedia=true",
            messages + "?limit=5&downloadMedia=true&sortBy=body",
            messages + "?limit=5&downloadMedia=true&filter.ack=SEEN",
            messages + "?limit=5&downloadMedia=true&downloadMediaMimetypes=image/",
            single,                                                 # downloadMedia omitted
            single + "?merge=true",
            single + "?downloadMedia=false",
            single + "?downloadMedia=yes",
            single + "?downloadMedia=true&downloadMediaMimetypes=image/",
            "/api/sessions?all=1",
            "/api/contacts/all?limit=5",                            # session omitted
            "/api/contacts/all?session=sessions",
            "/api/default/groups?exclude=admins",
            "/api/server/version?debug=true",
            "/api/files/default/3EB0.jpeg?download=1",
        ):
            with self.subTest(target):
                with self.assertRaises(GuardError):
                    check_request("GET", BASE + target, BASE)

    def test_refused_requests_never_reach_the_transport(self):
        transport = FakeTransport()
        config = Config(BASE, "default", min_interval=0.1, timeout=5.0, _key=TEST_KEY)
        client = ReadOnlyClient(config, Redactor([TEST_KEY]), transport=transport, sleep=lambda s: None)
        for target in REFUSED_PATHS:
            with self.assertRaises(GuardError):
                client._send(BASE + target)
        with self.assertRaises(GuardError):
            client.get_json(["api", "sendText"], {"phone": "1", "text": "x", "session": "default"})
        with self.assertRaises(GuardError):
            client.get_json(["api", "default", "chats", "61400000000@c.us", "messages"], {"limit": 5})
        with self.assertRaises(GuardError):
            client.download_file("default/../x", "/nonexistent/out")
        self.assertEqual(transport.calls, [])

    def test_client_only_ever_sends_get(self):
        # The transport contract has no method parameter; the real transport hardcodes GET.
        import inspect
        from waha_cli import client as client_module

        source = inspect.getsource(client_module.HttpTransport.open)
        self.assertIn('conn.request("GET"', source)
        self.assertNotRegex(inspect.getsource(client_module), r'request\("(POST|PUT|DELETE|PATCH)')


@unittest.skipUnless(os.path.exists(SPEC), "OpenAPI spec not downloaded")
class SpecConsistencyTests(unittest.TestCase):
    """Every allowlisted API route is a GET in WAHA's OpenAPI spec, with spec-known query params."""

    def test_routes_exist_in_spec(self):
        with open(SPEC, encoding="utf-8") as fh:
            paths = json.load(fh)["paths"]
        for route in allowlist.ROUTES:
            if route.id == "files.get":  # served by ServeStaticModule, not in the spec
                continue
            spec_path = "/" + "/".join(
                {"session": "{session}", "chatId": "{chatId}", "chatIdOrAll": "{chatId}", "messageId": "{messageId}",
                 "groupId": "{id}", "contactId": "{id}", "labelId": "{labelId}"}[s[1:]] if s.startswith(":") else s
                for s in route.path
            )
            with self.subTest(route.id, path=spec_path):
                self.assertIn(spec_path, paths)
                op = paths[spec_path].get("get")
                self.assertIsNotNone(op, "not a GET in the spec")
                spec_query = {p["name"] for p in op.get("parameters", []) if p.get("in") == "query"}
                self.assertLessEqual(set(route.query), spec_query)


if __name__ == "__main__":
    unittest.main()
