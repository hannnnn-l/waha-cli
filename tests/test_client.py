"""The two request rules: the key goes only to the configured server, and no '.'/'..' path components."""

import unittest
from unittest import mock

from tests.fakes import TEST_KEY, FakeTransport
from waha_cli import client as client_module
from waha_cli.client import Client, RefusedError, check_url
from waha_cli.config import Config
from waha_cli.redact import Redactor

BASE = "http://127.0.0.1:3001"


def make_client(base=BASE):
    transport = FakeTransport()
    config = Config(base, "default", timeout=5.0, _key=TEST_KEY)
    return Client(config, Redactor([TEST_KEY]), transport=transport, sleep=lambda s: None), transport


class OriginTests(unittest.TestCase):
    def test_other_origins_refused_before_the_transport(self):
        client, transport = make_client()
        for url in ("http://192.0.2.10:3001/api/server/version", "https://127.0.0.1:3001/api/server/version",
                    "http://127.0.0.1:3002/api/server/version", "http://127.0.0.1/api/server/version",
                    "http://evil.example:3001/api/server/version", "file:///etc/passwd"):
            with self.subTest(url):
                with self.assertRaises(RefusedError):
                    client._send(url)
        self.assertEqual(transport.calls, [])

    def test_configured_origin_accepted(self):
        for base, scheme, host, port in (("http://10.0.0.5:3000", "http", "10.0.0.5", 3000),
                                         ("https://waha.example.test", "https", "waha.example.test", None),
                                         ("http://[fd00::1]:3001", "http", "fd00::1", 3001)):
            with self.subTest(base):
                client, transport = make_client(base)
                client.get_json(["api", "server", "version"])
                self.assertEqual(transport.calls[0]["origin"], (scheme, host, port))
                self.assertEqual(transport.calls[0]["headers"]["X-Api-Key"], TEST_KEY)


class DotComponentTests(unittest.TestCase):
    def test_dot_components_refused(self):
        for path in ("/api/files/default/../../keys", "/api/default/contacts/..%2Fkeys", "/api/./server/version",
                     "/api/default/chats/..%5Ckeys/messages", "/api/default/contacts/x%2F..%2F..%2Fkeys"):
            with self.subTest(path):
                with self.assertRaises(RefusedError):
                    check_url(BASE + path, BASE)

    def test_segments_are_encoded_and_checked(self):
        client, transport = make_client()
        with self.assertRaises(RefusedError):
            client.get_json(["api", "default", "contacts", "../keys"])
        with self.assertRaises(RefusedError):
            client.download_file("default/../../keys", "/nonexistent/out")
        self.assertEqual(transport.calls, [])
        # Dots inside a name, and percent signs (sent encoded, so never decoded into '..'), are fine.
        client.get_json(["api", "default", "contacts", "a..b"])
        client.get_json(["api", "default", "contacts", "%2e%2e"])
        self.assertEqual([c["target"] for c in transport.calls],
                         ["/api/default/contacts/a..b", "/api/default/contacts/%252e%252e"])


class TransportTests(unittest.TestCase):
    def test_transport_uses_tls_for_https(self):
        opened = []

        class FakeConnection:
            def __init__(self, host, port, timeout):
                opened.append((type(self).__name__, host, port))

            def request(self, method, target, body=None, headers=None):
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
                with self.assertRaises(OSError):
                    transport.open(check_url(base + "/api/server/version", base), {})
        self.assertEqual(opened, [("HTTPSConnection", "waha.example.test", 443),
                                  ("HTTPConnection", "fd00::1", 80),
                                  ("HTTPConnection", "127.0.0.1", 3001)])


class RetryTests(unittest.TestCase):
    def test_reads_retry_once_writes_never(self):
        for status in (429, 502, 503, 504):
            with self.subTest(status):
                client, transport = make_client()
                transport.handler = lambda route, path, query: (status, {"message": "busy"})
                with self.assertRaises(client_module.HttpError):
                    client.get_json(["api", "server", "version"])
                self.assertEqual(len(transport.calls), 2)
                client, transport = make_client()
                transport.handler = lambda route, path, query: (status, {"message": "busy"})
                with self.assertRaises(client_module.HttpError):
                    client.send_json("POST", ["api", "sendText"], b'{"text": "hi"}')
                self.assertEqual([c["method"] for c in transport.calls], ["POST"])

    def test_write_sends_json_with_the_key_header(self):
        client, transport = make_client()
        client.send_json("PUT", ["api", "reaction"], b'{"reaction": "x"}')
        call = transport.calls[0]
        self.assertEqual((call["method"], call["target"], call["json"]), ("PUT", "/api/reaction", {"reaction": "x"}))
        self.assertEqual(call["headers"]["Content-Type"], "application/json")
        self.assertEqual(call["headers"]["X-Api-Key"], TEST_KEY)

    def test_writes_follow_the_same_request_rules(self):
        client, transport = make_client()
        with self.assertRaises(RefusedError):
            client.send_json("POST", ["api", "..", "keys"], b"{}")
        self.assertEqual(transport.calls, [])


if __name__ == "__main__":
    unittest.main()
