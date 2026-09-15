import io
import json
import os
import tempfile
import unittest

from tests.fakes import CAPABILITY_BASE, TEST_KEY, run_cli

CHAT = "61400000000@c.us"
GROUP = "120363000000000000@g.us"


def message(n, media_type=None, chat=CHAT, url=None):
    raw_id = f"3EB0{n:016X}"
    msg = {
        "id": f"false_{chat}_{raw_id}",
        "timestamp": 1757800000 + n,
        "from": chat,
        "fromMe": False,
        "body": f"hello {n}",
        "hasMedia": media_type is not None,
        "media": None,
        "_data": {"Info": {"ID": raw_id, "Chat": chat}, "Message": {}},
    }
    if media_type:
        msg["media"] = {"url": url, "mimetype": media_type, "filename": None}
        msg["_data"]["Message"] = {"imageMessage": {"mimetype": media_type, "mediaKey": "c2VjcmV0LW1lZGlhLWtleQ=="}}
    return msg


class DownloadMediaAlwaysTrue(unittest.TestCase):
    def test_every_message_request_sends_download_media_true(self):
        mid = f"false_{CHAT}_3EB0000000000000000A"
        url = f"{CAPABILITY_BASE}/api/files/default/3EB0000000000000000A.jpeg"

        def handler(route, path, query):
            if route == "chats.messages":
                return 200, [message(1, "image/jpeg", url=url)] if query.get("offset", "0") == "0" else []
            if route == "chats.message":
                return 200, message(10, "image/jpeg", url=url)
            return 200, b"jpeg" if route == "files.get" else []

        with tempfile.TemporaryDirectory() as tmp:
            for argv in (
                ["messages", "list", CHAT],
                ["messages", "list", "all", "--since", "7d", "--limit", "3"],
                ["messages", "list", GROUP, "--until", "2026-09-01", "--not-from-me", "--ack", "READ", "--no-merge"],
                ["messages", "list", "all", "--all-pages", "--save-media", tmp],
                ["messages", "get", mid],
                ["messages", "get", "3EB0000000000000000A", "--chat", CHAT, "--no-merge"],
                ["attachment", mid, "-o", tmp],
            ):
                with self.subTest(argv):
                    code, out, err, transport, _ = run_cli(argv, handler)
                    self.assertEqual(code, 0, err)
                    self.assertNotIn("waha-mcp.example.test", out + err)
                    calls = [c for c in transport.calls if c["route"] in ("chats.messages", "chats.message")]
                    self.assertTrue(calls)
                    for call in calls:
                        self.assertEqual(call["query"]["downloadMedia"], "true", call["target"])
                        self.assertNotIn("downloadMediaMimetypes", call["query"])

    def test_raw_message_id_needs_chat(self):
        code, _, err, transport, _ = run_cli(["messages", "get", "3EB0000000000000000A"])
        self.assertEqual(code, 2)
        self.assertEqual(transport.calls, [])
        code, _, err, transport, _ = run_cli(["messages", "get", "3EB0000000000000000A", "--chat", CHAT],
                                             lambda r, p, q: (200, message(10)))
        self.assertEqual(code, 0, err)
        self.assertEqual(transport.calls[0]["path"], f"/api/default/chats/{CHAT}/messages/3EB0000000000000000A")


class KeyAndRedactionEndToEnd(unittest.TestCase):
    def test_key_only_in_header_never_in_output(self):
        def handler(route, path, query):
            return 401, {"message": f"Unauthorized key {TEST_KEY}", "statusCode": 401}

        code, out, err, transport, _ = run_cli(["version"], handler)
        self.assertEqual(code, 4)
        self.assertEqual(transport.calls[0]["headers"]["X-Api-Key"], TEST_KEY)
        self.assertNotIn(TEST_KEY, transport.calls[0]["target"])
        self.assertNotIn(TEST_KEY, out + err)
        self.assertIn("401", err)

    def test_message_media_url_prefix_is_redacted(self):
        url = f"{CAPABILITY_BASE}/api/files/default/3EB0000000000000000A.jpeg"
        msg = message(10, "image/jpeg", url=url)
        msg["body"] = f"see {url} and the bare prefix {CAPABILITY_BASE}/other"
        for argv in (["messages", "get", f"false_{CHAT}_3EB0000000000000000A"],
                     ["--raw", "messages", "get", f"false_{CHAT}_3EB0000000000000000A"],
                     ["-H", "messages", "get", f"false_{CHAT}_3EB0000000000000000A"]):
            with self.subTest(argv):
                code, out, err, _, _ = run_cli(argv, lambda r, p, q: (200, msg))
                self.assertEqual(code, 0, err)
                self.assertNotIn("waha-mcp.example.test", out)
                self.assertNotIn("0123456789abcdef0123456789abcdef", out)
                self.assertIn("files/default/3EB0000000000000000A.jpeg", out)
        code, out, _, _, _ = run_cli(["--raw", "messages", "get", f"false_{CHAT}_3EB0000000000000000A"], lambda r, p, q: (200, msg))
        self.assertNotIn("c2VjcmV0LW1lZGlhLWtleQ==", out)  # mediaKey

    def test_session_config_secrets_redacted(self):
        session = {
            "name": "default", "status": "WORKING",
            "config": {
                "proxy": {"server": "http://proxyuser:proxypass@10.0.0.1:3128", "username": "u", "password": "proxypass"},
                "webhooks": [{"url": "https://hooks.example.test/secret-token-path?token=abc",
                              "hmac": {"key": "hmac-secret-value"},
                              "customHeaders": [{"name": "Authorization", "value": "Bearer header-secret"}]}],
            },
        }
        code, out, err, _, _ = run_cli(["sessions", "get"], lambda r, p, q: (200, session))
        self.assertEqual(code, 0, err)
        for secret in ("proxypass", "hmac-secret-value", "header-secret", "secret-token-path", "token=abc"):
            self.assertNotIn(secret, out)
        self.assertIn("hooks.example.test", out)

    def test_routes_command_needs_no_key_or_network(self):
        code, out, err, transport, _ = run_cli(["routes"], env_extra={"WAHA_CLI_KEY": "", "WAHA_CLI_URL": ""})
        self.assertEqual(code, 0, err)
        self.assertEqual(transport.calls, [])
        self.assertTrue(all(r["method"] == "GET" for r in json.loads(out)))


class GuaranteesAcrossNewFeatures(unittest.TestCase):
    """Names, existence checks, paging, --save-media and attachment keep the read-only guarantees."""

    def test_sweep(self):
        from tests.fakes import ALICE_PN, FakeWaha

        with tempfile.TemporaryDirectory() as tmp:
            cases = [
                ["messages", "list", "all", "--all-pages"],
                ["messages", "list", ALICE_PN, "--limit", "7"],
                ["messages", "list", "000@c.us"],
                ["messages", "list", GROUP, "--save-media", tmp],
                ["-H", "messages", "list", GROUP, "--save-media", tmp],
                ["messages", "get", "AAA0000000000001", "--chat", ALICE_PN],
                ["attachment", "AAA0000000000005", "--chat", GROUP, "-o", tmp],
                ["-H", "messages", "list", "all"],
                ["contacts", "list", "--all-pages", "--sort-by", "name"],
                ["contacts", "get", "61400000003@c.us"],
                ["groups", "list", "--all-pages"],
                ["chats", "list", "--limit", "5"],
            ]
            for argv in cases:
                with self.subTest(argv):
                    waha = FakeWaha(files={"default/AAA0000000000005.jpeg": f"{CAPABILITY_BASE}/x".encode()})
                    code, out, err, transport, _ = run_cli(argv, waha, env_extra={"WAHA_CLI_PAGE_SIZE": "3"})
                    self.assertIn(code, (0, 9), err)
                    for call in transport.calls:
                        self.assertEqual(call["headers"]["X-Api-Key"], TEST_KEY)
                        self.assertNotIn(TEST_KEY, call["target"])
                        if call["route"] == "chats.messages":
                            self.assertEqual(call["query"]["downloadMedia"], "true")
                            self.assertLessEqual(int(call["query"]["limit"]), 1000)
                        if call["route"] == "chats.message":
                            self.assertEqual(call["query"]["downloadMedia"], "true")
                    self.assertNotIn(TEST_KEY, out + err)
                    self.assertNotIn("waha-mcp.example.test", out + err)
                    self.assertNotIn("0123456789abcdef0123456789abcdef", out + err)

    def test_directory_sources_go_through_the_guard(self):
        from waha_cli import allowlist
        from waha_cli.cli import Context
        from waha_cli.client import ReadOnlyClient
        from waha_cli.config import Config
        from waha_cli.redact import Redactor

        from tests.fakes import FakeTransport

        transport = FakeTransport()
        client = ReadOnlyClient(Config("http://127.0.0.1:3001", "default", min_interval=0.1, timeout=5.0, _key=TEST_KEY),
                                Redactor([TEST_KEY]), transport=transport, sleep=lambda s: None)
        ctx = Context(client, Redactor([TEST_KEY]), io.StringIO())
        with self.assertRaises(allowlist.GuardError):
            ctx.directory("sessions").phone("90000000000002@lid")  # reserved session name
        self.assertEqual(transport.calls, [])


class CommandUrls(unittest.TestCase):
    def test_commands_build_expected_requests(self):
        cases = [
            (["version"], "/api/server/version"),
            (["server-status"], "/api/server/status"),
            (["sessions", "list", "--all"], "/api/sessions?all=true"),
            (["me"], "/api/sessions/default/me"),
            (["--session", "work", "me"], "/api/sessions/work/me"),
            (["chats", "list", "--limit", "3", "--sort-by", "conversationTimestamp", "--sort-order", "desc"],
             "/api/default/chats?limit=3&sortBy=conversationTimestamp&sortOrder=desc"),
            (["contacts", "list", "--limit", "2"], "/api/contacts/all?session=default&limit=2"),
            (["contacts", "get", CHAT], f"/api/default/contacts/{CHAT}"),
            (["groups", "list", "--exclude-participants", "--limit", "2"], "/api/default/groups?limit=2&exclude=participants"),
            (["groups", "count"], "/api/default/groups/count"),
            (["groups", "get", GROUP], f"/api/default/groups/{GROUP}"),
            (["groups", "participants", GROUP], f"/api/default/groups/{GROUP}/participants/v2"),
            (["labels", "list"], "/api/default/labels"),
            (["labels", "for-chat", CHAT], f"/api/default/labels/chats/{CHAT}"),
            (["labels", "chats", "3"], "/api/default/labels/3/chats"),
            (["lids", "list", "--limit", "5"], "/api/default/lids?limit=5"),
            (["lids", "count"], "/api/default/lids/count"),
            (["messages", "list", "all", "--since", "1757000000", "--until", "1757900000", "--from-me", "--limit", "4"],
             "/api/default/chats/all/messages?limit=4&sortBy=timestamp&downloadMedia=true"
             "&filter.timestamp.gte=1757000000&filter.timestamp.lte=1757900000&filter.fromMe=true"),
        ]
        for argv, expected in cases:
            with self.subTest(argv):
                code, out, err, transport, _ = run_cli(argv, lambda r, p, q: (200, []))
                self.assertEqual(code, 0, err)
                self.assertEqual([c["target"] for c in transport.calls], [expected])

    def test_invalid_ids_rejected_before_network(self):
        for argv in (["contacts", "get", "../keys"], ["groups", "get", "notagroup"],
                     ["messages", "list", "sendText"], ["--session", "sessions", "me"]):
            with self.subTest(argv):
                code, out, err, transport, _ = run_cli(argv)
                self.assertNotEqual(code, 0)
                self.assertEqual(transport.calls, [])


if __name__ == "__main__":
    unittest.main()
