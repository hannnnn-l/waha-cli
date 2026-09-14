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


class DownloadMediaIsAlwaysExplicit(unittest.TestCase):
    def assert_message_requests_explicit(self, transport):
        seen = 0
        for call in transport.calls:
            if call["route"] in ("chats.messages", "chats.message"):
                seen += 1
                self.assertIn(call["query"].get("downloadMedia"), ("true", "false"), call["target"])
        return seen

    def test_listing_defaults_to_false(self):
        for argv in (
            ["messages", "list", CHAT],
            ["messages", "list", "all", "--since", "7d", "--limit", "3"],
            ["messages", "list", GROUP, "--until", "2026-09-01", "--not-from-me", "--ack", "READ", "--no-merge"],
        ):
            with self.subTest(argv):
                code, out, err, transport, _ = run_cli(argv, lambda r, p, q: (200, [message(1, "image/jpeg")]))
                self.assertEqual(code, 0, err)
                self.assertEqual(self.assert_message_requests_explicit(transport), 1)
                self.assertEqual(transport.calls[0]["query"]["downloadMedia"], "false")

    def test_single_message_false_by_default_true_with_opt_in(self):
        mid = f"false_{CHAT}_3EB0000000000000000A"
        code, _, err, transport, _ = run_cli(["messages", "get", mid], lambda r, p, q: (200, message(10)))
        self.assertEqual(code, 0, err)
        self.assertEqual(transport.calls[0]["query"], {"downloadMedia": "false"})

        code, _, err, transport, _ = run_cli(
            ["messages", "get", mid, "--download-media", "--media-types", "image/,application/pdf"],
            lambda r, p, q: (200, message(10)),
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(transport.calls[0]["query"]["downloadMedia"], "true")
        self.assertEqual(transport.calls[0]["query"]["downloadMediaMimetypes"], "image/,application/pdf")

    def test_raw_message_id_needs_chat(self):
        code, _, err, transport, _ = run_cli(["messages", "get", "3EB0000000000000000A"])
        self.assertEqual(code, 2)
        self.assertEqual(transport.calls, [])
        code, _, err, transport, _ = run_cli(["messages", "get", "3EB0000000000000000A", "--chat", CHAT],
                                             lambda r, p, q: (200, message(10)))
        self.assertEqual(code, 0, err)
        self.assertEqual(transport.calls[0]["path"], f"/api/default/chats/{CHAT}/messages/3EB0000000000000000A")

    def test_listing_with_download_media_fetches_one_by_one_paced(self):
        listing = [message(1, "image/jpeg"), message(2), message(3, "application/pdf"), message(4, "video/mp4")]

        def handler(route, path, query):
            if route == "chats.messages":
                return 200, listing
            if route == "sessions.get":
                return 200, {"name": "default", "status": "WORKING", "me": {"messageCapping": None}}
            if route == "chats.message":
                n = int(path.rsplit("_", 1)[1][4:], 16)
                return 200, message(n, "image/jpeg", url=f"{CAPABILITY_BASE}/api/files/default/3EB0{n:016X}.jpeg")
            raise AssertionError(route)

        code, out, err, transport, clock = run_cli(
            ["messages", "list", CHAT, "--download-media", "--media-types", "image/,video/", "--no-names"], handler
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(transport.routes(), ["chats.messages", "sessions.get", "chats.message", "chats.message"])
        self.assertEqual(transport.calls[0]["query"]["downloadMedia"], "false")
        self.assertTrue(all(c["query"]["downloadMedia"] == "true" for c in transport.calls[2:]))
        # fake clock, requests take 0 s: 0.25 s before the preflight, 2 s before each CDN-capable request
        self.assertEqual(clock.sleeps, [0.25, 2.0, 2.0])
        data = json.loads(out)
        self.assertEqual([m["media"].get("fetch") if m["media"] else None for m in data], ["ok", None, "filtered", "ok"])
        self.assertEqual(data[0]["media"]["url"], "files/default/3EB00000000000000001.jpeg")
        self.assertNotIn("_data", data[0])
        self.assertIn('"mediaFetch"', err)

    def test_listing_media_stops_after_repeated_errors(self):
        listing = [message(n, "image/jpeg") for n in range(1, 6)]
        error = {"details": "Error: 13 INTERNAL: download failed with status code 403\n    at stack", "code": 13}

        def handler(route, path, query):
            if route == "chats.messages":
                return 200, listing
            if route == "sessions.get":
                return 200, {"status": "WORKING", "me": {}}
            return 200, {**message(1, "image/jpeg"), "media": {"url": None, "mimetype": "image/jpeg", "error": error}}

        code, out, err, transport, _ = run_cli(["messages", "list", CHAT, "--download-media"], handler)
        self.assertEqual(code, 0, err)
        self.assertEqual(transport.routes().count("chats.message"), 2)
        data = json.loads(out)
        self.assertEqual([m["media"]["fetch"] for m in data], ["error", "error", "skipped", "skipped", "skipped"])
        self.assertEqual(data[0]["media"]["error"], {"message": "Error: 13 INTERNAL: download failed with status code 403", "code": 13})
        self.assertIn("consecutive media errors", err)

    def test_listing_media_http_error_counts_as_media_error(self):
        listing = [message(n, "image/jpeg") for n in range(1, 4)]

        def handler(route, path, query):
            if route == "chats.messages":
                return 200, listing
            if route == "sessions.get":
                return 200, {"status": "WORKING", "me": {}}
            return 500, {"message": "boom"}

        code, out, err, transport, _ = run_cli(["messages", "list", CHAT, "--download-media"], handler)
        self.assertEqual(code, 0, err)
        self.assertEqual(transport.routes().count("chats.message"), 2)  # no retry of a CDN-capable request
        self.assertEqual([m["media"]["fetch"] for m in json.loads(out)], ["error", "error", "skipped"])

    def test_listing_media_stops_immediately_on_463(self):
        listing = [message(n, "image/jpeg") for n in range(1, 4)]

        def handler(route, path, query):
            if route == "chats.messages":
                return 200, listing
            if route == "sessions.get":
                return 200, {"status": "WORKING", "me": {}}
            return 200, {"media": {"url": None, "error": {"details": "Error: server returned error 463"}}}

        code, out, err, transport, _ = run_cli(["messages", "list", CHAT, "--download-media", "--max-media-errors", "5"], handler)
        self.assertEqual(code, 0, err)
        self.assertEqual(transport.routes().count("chats.message"), 1)

    def test_listing_media_preflight_refuses_restricted_account(self):
        for info in (
            {"status": "STARTING", "me": {}},
            {"status": "WORKING", "me": {"messageCapping": {"cappingStatus": "CAPPED"}}},
            {"status": "WORKING", "me": {"reachoutTimelock": {"isActive": True}}},
        ):
            with self.subTest(info):
                def handler(route, path, query, info=info):
                    return (200, [message(1, "image/jpeg")]) if route == "chats.messages" else (200, info)

                code, out, err, transport, _ = run_cli(["messages", "list", CHAT, "--download-media"], handler)
                self.assertEqual(code, 0, err)
                self.assertNotIn("chats.message", transport.routes())
                self.assertEqual(json.loads(out)[0]["media"]["fetch"], "skipped")


class AttachmentTests(unittest.TestCase):
    mid = f"false_{CHAT}_3EB0000000000000000A"

    def test_stored_file_is_used_without_download_media(self):
        def handler(route, path, query):
            if route == "chats.message":
                return 200, message(10, "audio/ogg; codecs=opus")
            if route == "files.get":
                return 200, b"OggS-bytes"
            raise AssertionError(route)

        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "voice.ogg")
            code, out, err, transport, _ = run_cli(["attachment", self.mid, "-o", dest], handler)
            self.assertEqual(code, 0, err)
            with open(dest, "rb") as fh:
                self.assertEqual(fh.read(), b"OggS-bytes")
        self.assertEqual(transport.routes(), ["chats.message", "files.get"])
        self.assertEqual(transport.calls[0]["query"]["downloadMedia"], "false")
        self.assertEqual(transport.calls[1]["path"], "/api/files/default/3EB0000000000000000A.oga")
        result = json.loads(out)
        self.assertEqual(result["source"], "stored")
        self.assertEqual(result["file"], "files/default/3EB0000000000000000A.oga")

    def test_missing_file_triggers_exactly_one_download_media_request(self):
        state = {"fetched": False}

        def handler(route, path, query):
            if route == "chats.message" and query["downloadMedia"] == "false":
                return 200, message(10, "image/jpeg")
            if route == "chats.message":
                state["fetched"] = True
                return 200, message(10, "image/jpeg", url=f"{CAPABILITY_BASE}/api/files/default/3EB0000000000000000A.jpeg")
            if route == "files.get":
                return (200, b"\xff\xd8jpeg") if state["fetched"] else (404, {"message": "Not Found"})
            raise AssertionError(route)

        with tempfile.TemporaryDirectory() as tmp:
            code, out, err, transport, _ = run_cli(["attachment", self.mid, "-o", tmp], handler)
            self.assertEqual(code, 0, err)
            self.assertTrue(os.path.exists(os.path.join(tmp, "3EB0000000000000000A.jpeg")))
        self.assertEqual(transport.routes(), ["chats.message", "files.get", "chats.message", "files.get"])
        self.assertEqual([c["query"].get("downloadMedia") for c in transport.calls if c["route"] == "chats.message"],
                         ["false", "true"])
        self.assertEqual(json.loads(out)["source"], "downloadMedia")
        self.assertNotIn("f-0123456789abcdef", out + err)

    def test_media_error_is_reported_without_retry(self):
        def handler(route, path, query):
            if route == "chats.message" and query["downloadMedia"] == "false":
                return 200, message(10, "image/jpeg")
            if route == "chats.message":
                return 200, {**message(10, "image/jpeg"), "media": {"url": None, "error": {"details": "Error: 9 FAILED_PRECONDITION: media not available (403)\n at x"}}}
            return 404, {"message": "Not Found"}

        with tempfile.TemporaryDirectory() as tmp:
            code, out, err, transport, _ = run_cli(["attachment", self.mid, "-o", os.path.join(tmp, "x.jpg")], handler)
            self.assertEqual(os.listdir(tmp), [])
        self.assertEqual(code, 7)
        self.assertEqual([c["query"].get("downloadMedia") for c in transport.calls if c["route"] == "chats.message"],
                         ["false", "true"])
        payload = json.loads(err)["error"]
        self.assertEqual(payload["mediaError"]["message"], "Error: 9 FAILED_PRECONDITION: media not available (403)")

    def test_stored_only_never_sends_download_media_true(self):
        def handler(route, path, query):
            if route == "chats.message":
                return 200, message(10, "image/jpeg")
            return 404, {"message": "Not Found"}

        with tempfile.TemporaryDirectory() as tmp:
            code, out, err, transport, _ = run_cli(["attachment", self.mid, "-o", tmp, "--stored-only"], handler)
        self.assertEqual(code, 7)
        self.assertNotIn("true", [c["query"].get("downloadMedia") for c in transport.calls])

    def test_refuses_to_overwrite_before_any_request(self):
        with tempfile.NamedTemporaryFile() as existing:
            code, out, err, transport, _ = run_cli(["attachment", self.mid, "-o", existing.name])
        self.assertEqual(code, 8)
        self.assertEqual(transport.calls, [])

    def test_unexpected_media_url_is_not_followed(self):
        def handler(route, path, query):
            if route == "chats.message" and query["downloadMedia"] == "false":
                return 200, message(10, "image/jpeg")
            if route == "chats.message":
                return 200, message(10, "image/jpeg", url=f"{CAPABILITY_BASE}/api/files/othersession/3EB0.jpeg")
            return 404, {}

        with tempfile.TemporaryDirectory() as tmp:
            code, out, err, transport, _ = run_cli(["attachment", self.mid, "-o", tmp], handler)
        self.assertEqual(code, 7)
        self.assertNotIn("/api/files/othersession/3EB0.jpeg", [c["path"] for c in transport.calls])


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
        code, out, err, transport, _ = run_cli(["routes"], env_extra={"WAHA_MCP_READONLY_KEY": ""})
        self.assertEqual(code, 0, err)
        self.assertEqual(transport.calls, [])
        self.assertTrue(all(r["method"] == "GET" for r in json.loads(out)))


class GuaranteesAcrossNewFeatures(unittest.TestCase):
    """Names, existence checks, paging and --save-media keep the read-only guarantees."""

    def test_sweep(self):
        from tests.fakes import ALICE_PN, FakeWaha

        with tempfile.TemporaryDirectory() as tmp:
            cases = [
                ["messages", "list", "all", "--all-pages"],
                ["messages", "list", ALICE_PN, "--limit", "7"],
                ["messages", "list", "000@c.us"],
                ["messages", "list", GROUP, "--save-media", tmp],
                ["messages", "get", "AAA0000000000001", "--chat", ALICE_PN],
                ["-H", "messages", "list", "all"],
                ["contacts", "list", "--all-pages", "--sort-by", "name"],
                ["contacts", "get", "61400000003@c.us"],
                ["groups", "list", "--all-pages"],
                ["chats", "list", "--limit", "5"],
            ]
            for argv in cases:
                with self.subTest(argv):
                    waha = FakeWaha(files={"default/AAA0000000000005.jpeg": f"{CAPABILITY_BASE}/x".encode()})
                    for m in waha.messages:
                        if m["media"]:
                            m["media"]["url"] = f"{CAPABILITY_BASE}/api/files/default/leak.jpeg"
                    code, out, err, transport, _ = run_cli(argv, waha, env_extra={"WAHA_CLI_PAGE_SIZE": "3"})
                    self.assertIn(code, (0, 9), err)
                    for call in transport.calls:
                        self.assertEqual(call["headers"]["X-Api-Key"], TEST_KEY)
                        self.assertNotIn(TEST_KEY, call["target"])
                        if call["route"] == "chats.messages":
                            self.assertEqual(call["query"]["downloadMedia"], "false")
                            self.assertLessEqual(int(call["query"]["limit"]), 1000)
                        if call["route"] == "chats.message":
                            self.assertEqual(call["query"]["downloadMedia"], "false")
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
        client = ReadOnlyClient(Config("http://127.0.0.1:3001", "default", None, 0.1, 2.0, 5.0, TEST_KEY),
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
             "/api/default/chats/all/messages?limit=4&sortBy=timestamp&downloadMedia=false"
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
