"""messages send / messages react: request bodies, the chat checks, files, no retries, errors."""

import base64
import json
import os
import tempfile
import unittest
from unittest import mock

from waha_cli import cli
from waha_cli.cli import EXIT_NOT_FOUND

from tests.fakes import (ALICE_LID, ALICE_PN, BOB_PN, ERIN_PN, GROUP, QUIET_GROUP, SENT_ID, TEST_KEY, FakeTransport,
                         FakeWaha, run_cli)


def sends(transport):
    return transport.writes()


class SendTextTests(unittest.TestCase):
    def test_text_to_a_known_chat(self):
        code, out, err, transport, clock = run_cli(["messages", "send", ALICE_PN, "hello there"], FakeWaha())
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), {"id": SENT_ID, "chatId": ALICE_PN, "type": "text"})
        [call] = sends(transport)
        self.assertEqual((call["method"], call["target"]), ("POST", "/api/sendText"))
        self.assertEqual(call["json"], {"session": "default", "chatId": ALICE_PN, "text": "hello there"})
        self.assertEqual(call["headers"]["Content-Type"], "application/json")
        self.assertEqual(call["headers"]["X-Api-Key"], TEST_KEY)
        self.assertEqual(transport.calls[-1], call)  # the existence check comes first, the send last

    def test_known_chats_in_every_form(self):
        for chat, expected in ((ALICE_LID, ALICE_LID), (GROUP, GROUP), (QUIET_GROUP, QUIET_GROUP),
                               ("+61400000002", ALICE_PN), ("61400000002", ALICE_PN)):
            with self.subTest(chat):
                code, out, err, transport, _ = run_cli(["messages", "send", chat, "hi"], FakeWaha())
                self.assertEqual(code, 0, err)
                self.assertEqual(sends(transport)[0]["json"]["chatId"], expected)

    def test_unknown_chat_is_refused_before_sending(self):
        for chat in ("000@c.us", "61499999999", "120363999999999999@g.us"):
            with self.subTest(chat):
                code, out, err, transport, _ = run_cli(["messages", "send", chat, "hi"], FakeWaha())
                self.assertEqual(code, EXIT_NOT_FOUND, err)
                self.assertEqual(out, "")
                self.assertIn("--new-chat", json.loads(err)["error"]["message"])
                self.assertEqual(sends(transport), [])

    def test_saved_contact_without_messages_needs_new_chat(self):
        code, _, err, transport, _ = run_cli(["messages", "send", ERIN_PN, "hi"], FakeWaha())
        self.assertEqual(code, EXIT_NOT_FOUND, err)
        self.assertTrue(json.loads(err)["error"]["knownContact"])
        self.assertEqual(sends(transport), [])

    def test_new_chat_skips_the_check(self):
        code, out, err, transport, _ = run_cli(["messages", "send", "000@c.us", "hi", "--new-chat"], FakeWaha())
        self.assertEqual(code, 0, err)
        self.assertEqual(transport.routes(), ["send.text"])

    def test_text_from_stdin(self):
        code, _, err, transport, _ = run_cli(["messages", "send", ALICE_PN, "-"], FakeWaha(), stdin="line 1\nline 2\n")
        self.assertEqual(code, 0, err)
        self.assertEqual(sends(transport)[0]["json"]["text"], "line 1\nline 2\n")

    def test_nothing_to_send(self):
        for argv, stdin in ((["messages", "send", ALICE_PN], ""), (["messages", "send", ALICE_PN, "  "], ""),
                            (["messages", "send", ALICE_PN, "-"], "\n"), (["messages", "send", ALICE_PN, "hi", "--as-file"], "")):
            with self.subTest(argv):
                code, _, err, transport, _ = run_cli(argv, FakeWaha(), stdin=stdin)
                self.assertEqual(code, 2, err)
                self.assertEqual(transport.calls, [])

    def test_raw_returns_wahas_response(self):
        code, out, err, _, _ = run_cli(["--raw", "messages", "send", ALICE_PN, "hi"], FakeWaha())
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["id"], SENT_ID)
        self.assertIn("_data", json.loads(out))


class ReplyToTests(unittest.TestCase):
    def test_raw_id_in_the_chat_is_quoted_by_its_serialized_id(self):
        code, out, err, transport, _ = run_cli(
            ["messages", "send", ALICE_PN, "yes", "--reply-to", "AAA0000000000001"], FakeWaha())
        self.assertEqual(code, 0, err)
        quoted = f"false_{ALICE_LID}_AAA0000000000001"
        self.assertEqual(sends(transport)[0]["json"]["reply_to"], quoted)
        self.assertEqual(json.loads(out)["replyTo"], quoted)

    def test_message_from_another_chat_is_refused(self):
        code, _, err, transport, _ = run_cli(
            ["messages", "send", BOB_PN, "yes", "--reply-to", f"false_{ALICE_LID}_AAA0000000000001"], FakeWaha())
        self.assertEqual(code, EXIT_NOT_FOUND, err)
        self.assertEqual(json.loads(err)["error"]["message"], "message is not in the given chat")
        self.assertEqual(sends(transport), [])

    def test_missing_message_is_an_error(self):
        code, _, err, transport, _ = run_cli(
            ["messages", "send", ALICE_PN, "yes", "--reply-to", "NOPE000000000000"], FakeWaha())
        self.assertEqual(code, 4, err)
        self.assertEqual(sends(transport), [])


class SendFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def file(self, name, content=b"\x00\x01binary\xff"):
        path = os.path.join(self.tmp.name, name)
        with open(path, "wb") as f:
            f.write(content)
        return path

    def send(self, *extra):
        return run_cli(["messages", "send", ALICE_PN, *extra], FakeWaha())

    def test_types_pick_the_route(self):
        cases = [("photo.jpg", [], "send.image", "image", "image/jpeg"),
                 ("shot.PNG", [], "send.image", "image", "image/png"),
                 ("clip.mp4", [], "send.video", "video", "video/mp4"),
                 ("report.pdf", [], "send.file", "file", "application/pdf"),
                 ("anim.gif", [], "send.file", "file", "image/gif"),
                 ("photo.jpg", ["--as-file"], "send.file", "file", "image/jpeg"),
                 ("clip.mp4", ["--as-file"], "send.file", "file", "video/mp4")]
        for name, extra, route, kind, mimetype in cases:
            with self.subTest(name=name, extra=extra):
                path = self.file(name)
                code, out, err, transport, _ = self.send("--file", path, *extra)
                self.assertEqual(code, 0, err)
                [call] = sends(transport)
                self.assertEqual(call["route"], route)
                self.assertEqual(call["json"]["file"], {"filename": name, "mimetype": mimetype,
                                                        "data": base64.b64encode(b"\x00\x01binary\xff").decode()})
                self.assertEqual(call["json"]["caption"], "")
                self.assertEqual(json.loads(out)["type"], kind)

    def test_caption_and_unknown_type(self):
        path = self.file("notes.zzunknown")
        code, _, err, transport, _ = self.send("see attached", "--file", path)
        self.assertEqual(code, 0, err)
        body = sends(transport)[0]["json"]
        self.assertEqual(sends(transport)[0]["route"], "send.file")
        self.assertNotIn("mimetype", body["file"])  # the engine detects it from the content
        self.assertEqual(body["caption"], "see attached")

    def test_reply_to_with_a_file(self):
        path = self.file("photo.jpg")
        code, _, err, transport, _ = self.send("--file", path, "--reply-to", "AAA0000000000001")
        self.assertEqual(code, 0, err)
        self.assertEqual(sends(transport)[0]["json"]["reply_to"], f"false_{ALICE_LID}_AAA0000000000001")

    def test_too_large_is_refused_before_any_request(self):
        path = self.file("big.pdf", b"x" * 3000)
        with mock.patch.object(cli, "MAX_BODY_BYTES", 2000):
            code, _, err, transport, _ = self.send("--file", path)
        self.assertEqual(code, 2, err)
        self.assertIn("too large", err)
        self.assertEqual(transport.calls, [])

    def test_unreadable_file(self):
        code, _, err, transport, _ = self.send("--file", os.path.join(self.tmp.name, "missing.pdf"))
        self.assertEqual(code, 8, err)
        self.assertIn("missing.pdf", err)
        self.assertEqual(transport.calls, [])

    def test_unknown_chat_sends_no_file(self):
        path = self.file("photo.jpg")
        code, _, err, transport, _ = run_cli(["messages", "send", "000@c.us", "--file", path], FakeWaha())
        self.assertEqual(code, EXIT_NOT_FOUND, err)
        self.assertEqual(sends(transport), [])


class WriteErrorTests(unittest.TestCase):
    def waha_with(self, status, body):
        waha = FakeWaha()

        def handler(route, path, query):
            return (status, body) if route in ("send.text", "reaction") else waha(route, path, query)
        return handler

    def test_writes_are_never_retried(self):
        for status in (429, 502, 503, 504):
            with self.subTest(status):
                code, _, err, transport, clock = run_cli(["messages", "send", ALICE_PN, "hi"],
                                                         self.waha_with(status, {"message": "busy"}))
                self.assertEqual(code, 4, err)
                self.assertEqual(len(sends(transport)), 1)
                self.assertEqual(clock.sleeps, [])

    def test_403_names_the_missing_send_scope(self):
        for argv in (["messages", "send", ALICE_PN, "hi"], ["messages", "react", f"false_{ALICE_LID}_AAA0000000000001", "👍"]):
            with self.subTest(argv):
                code, _, err, _, _ = run_cli(argv, self.waha_with(403, {"message": "Forbidden"}))
                self.assertEqual(code, 4, err)
                error = json.loads(err)["error"]
                self.assertIn("send scope", error["message"])
                self.assertEqual(error["status"], 403)

    def test_network_error_on_a_write_says_it_may_have_been_sent(self):
        waha = FakeWaha()

        class Flaky(FakeTransport):
            def open(self, request, headers, method="GET", body=None):
                if method != "GET":
                    raise TimeoutError("timed out")
                return super().open(request, headers, method, body)

        code, _, err, _, _ = run_cli(["messages", "send", ALICE_PN, "hi"], transport=Flaky(waha))
        self.assertEqual(code, 5, err)
        self.assertIn("may have reached WAHA", err)

    def test_key_never_in_bodies_or_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.pdf")
            with open(path, "wb") as f:
                f.write(b"pdf")
            for argv in (["messages", "send", ALICE_PN, "hi"], ["messages", "send", GROUP, "x", "--file", path],
                         ["-H", "messages", "send", ALICE_PN, "hi"],
                         ["messages", "react", "AAA0000000000001", "👍", "--chat", ALICE_PN]):
                with self.subTest(argv):
                    code, out, err, transport, _ = run_cli(argv, FakeWaha())
                    self.assertEqual(code, 0, err)
                    self.assertNotIn(TEST_KEY, out + err)
                    for call in transport.calls:
                        self.assertNotIn(TEST_KEY, json.dumps(call["json"]) + call["target"])


class ReactTests(unittest.TestCase):
    def test_serialized_id(self):
        mid = f"false_{ALICE_LID}_AAA0000000000001"
        code, out, err, transport, _ = run_cli(["messages", "react", mid, "👍"], FakeWaha())
        self.assertEqual(code, 0, err)
        self.assertEqual(transport.routes(), ["chats.message", "reaction"])
        [call] = sends(transport)
        self.assertEqual((call["method"], call["target"]), ("PUT", "/api/reaction"))
        self.assertEqual(call["json"], {"session": "default", "messageId": mid, "reaction": "👍"})
        self.assertEqual(json.loads(out), {"messageId": mid, "chatId": ALICE_LID, "reaction": "👍"})

    def test_raw_id_with_chat_resolves_to_the_serialized_id(self):
        code, _, err, transport, _ = run_cli(["messages", "react", "AAA0000000000005", "❤️", "--chat", GROUP], FakeWaha())
        self.assertEqual(code, 0, err)
        self.assertEqual(sends(transport)[0]["json"]["messageId"], f"false_{GROUP}_AAA0000000000005_90000000000005@lid")

    def test_empty_emoji_removes(self):
        code, out, err, transport, _ = run_cli(["messages", "react", f"false_{ALICE_LID}_AAA0000000000001", ""],
                                               FakeWaha())
        self.assertEqual(code, 0, err)
        self.assertEqual(sends(transport)[0]["json"]["reaction"], "")

    def test_raw_id_needs_chat(self):
        code, _, err, transport, _ = run_cli(["messages", "react", "AAA0000000000001", "👍"], FakeWaha())
        self.assertEqual(code, 2, err)
        self.assertEqual(transport.calls, [])

    def test_wrong_chat_or_missing_message_sends_nothing(self):
        for argv, expected in ((["messages", "react", "AAA0000000000001", "👍", "--chat", BOB_PN], EXIT_NOT_FOUND),
                               (["messages", "react", "AAA0000000000001", "👍", "--chat", "000@c.us"], EXIT_NOT_FOUND),
                               (["messages", "react", f"false_{ALICE_LID}_NOPE000000000000", "👍"], 4)):
            with self.subTest(argv):
                code, _, err, transport, _ = run_cli(argv, FakeWaha())
                self.assertEqual(code, expected, err)
                self.assertEqual(sends(transport), [])


if __name__ == "__main__":
    unittest.main()
