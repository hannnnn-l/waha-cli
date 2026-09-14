"""Fix 2: unknown chats exit non-zero; real chats with nothing in the window return []."""

import json
import os
import tempfile
import unittest

from waha_cli.cli import EXIT_NOT_FOUND

from tests.fakes import ALICE_LID, ALICE_PN, BOB_PN, CAROL_LID, ERIN_PN, GROUP, QUIET_GROUP, FakeWaha, run_cli

FUTURE = "1900000000"


class MessagesListExistenceTests(unittest.TestCase):
    def run_list(self, chat, *extra, waha=None):
        return run_cli(["messages", "list", chat, *extra], waha or FakeWaha())

    def assert_not_found(self, result, chat):
        code, out, err, transport, _ = result
        self.assertEqual(code, EXIT_NOT_FOUND, err)
        self.assertEqual(out, "")
        error = json.loads(err)["error"]
        self.assertIn("unknown chat", error["message"])
        self.assertEqual(error["chatId"], chat)
        self.assertEqual(error["exitCode"], EXIT_NOT_FOUND)
        return error

    def test_nonexistent_chat_errors(self):
        for chat in ("000@c.us", "99999999999999@lid", "120363999999999999@g.us"):
            with self.subTest(chat):
                self.assert_not_found(self.run_list(chat, "--limit", "2"), chat)

    def test_real_chat_with_nothing_in_window_is_empty_list(self):
        for chat in (ALICE_PN, ALICE_LID, GROUP, CAROL_LID):
            with self.subTest(chat):
                code, out, err, transport, _ = self.run_list(chat, "--since", FUTURE)
                self.assertEqual(code, 0, err)
                self.assertEqual(json.loads(out), [])
                self.assertTrue({"chats.list", "groups.list"} & set(transport.routes()))

    def test_joined_group_without_stored_messages_is_empty_list(self):
        code, out, err, _, _ = self.run_list(QUIET_GROUP)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), [])

    def test_saved_contact_without_messages_is_unknown_but_says_so(self):
        error = self.assert_not_found(self.run_list(ERIN_PN), ERIN_PN)
        self.assertTrue(error["knownContact"])

    def test_non_empty_listing_needs_no_existence_check(self):
        code, out, err, transport, _ = self.run_list(ALICE_PN, "--no-names")
        self.assertEqual(code, 0, err)
        self.assertEqual(len(json.loads(out)), 2)
        self.assertEqual(transport.routes(), ["chats.messages"])

    def test_all_never_checks(self):
        code, out, err, transport, _ = self.run_list("all", "--since", FUTURE)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), [])
        self.assertEqual(transport.routes(), ["chats.messages"])

    def test_no_merge_empty_c_us_chat_gets_a_hint(self):
        code, out, err, _, _ = self.run_list(ALICE_PN, "--no-merge")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), [])
        self.assertIn("--no-merge", err)
        self.assertIn(ALICE_LID, err)

    def test_only_allowlisted_store_reads(self):
        _, _, _, transport, _ = self.run_list("000@c.us")
        self.assertLessEqual(set(transport.routes()), {"chats.messages", "chats.list", "lids.list", "contacts.list"})


class ChatOptionTests(unittest.TestCase):
    def test_messages_get_with_unknown_chat(self):
        code, out, err, transport, _ = run_cli(["messages", "get", "AAA0000000000001", "--chat", "000@c.us"], FakeWaha())
        self.assertEqual(code, EXIT_NOT_FOUND, err)
        self.assertIn("unknown chat", err)

    def test_messages_get_with_wrong_but_known_chat(self):
        code, out, err, _, _ = run_cli(["messages", "get", "AAA0000000000001", "--chat", BOB_PN], FakeWaha())
        self.assertEqual(code, EXIT_NOT_FOUND, err)
        error = json.loads(err)["error"]
        self.assertEqual(error["message"], "message is not in the given chat")
        self.assertEqual(error["messageChatId"], ALICE_LID)

    def test_messages_get_missing_message_in_unknown_chat(self):
        code, _, err, _, _ = run_cli(["messages", "get", "NOPE000000000000", "--chat", "000@c.us"], FakeWaha())
        self.assertEqual(code, EXIT_NOT_FOUND, err)

    def test_messages_get_missing_message_in_known_chat_keeps_http_error(self):
        code, _, err, _, _ = run_cli(["messages", "get", "NOPE000000000000", "--chat", ALICE_PN], FakeWaha())
        self.assertEqual(code, 4, err)

    def test_download_media_checks_chat_before_any_cdn_capable_request(self):
        code, _, err, transport, _ = run_cli(
            ["messages", "get", "AAA0000000000005", "--chat", ALICE_PN, "--download-media"], FakeWaha())
        self.assertEqual(code, EXIT_NOT_FOUND, err)
        self.assertEqual([c["query"]["downloadMedia"] for c in transport.calls if c["route"] == "chats.message"], ["false"])

        code, _, err, transport, _ = run_cli(
            ["messages", "get", "AAA0000000000005", "--chat", GROUP, "--download-media", "--no-names"], FakeWaha())
        self.assertEqual(code, 0, err)
        self.assertEqual([c["query"]["downloadMedia"] for c in transport.calls if c["route"] == "chats.message"],
                         ["false", "true"])

    def test_serialized_id_without_chat_is_unchecked(self):
        mid = f"false_{ALICE_LID}_AAA0000000000001"
        code, _, err, transport, _ = run_cli(["messages", "get", mid, "--no-names"], FakeWaha())
        self.assertEqual(code, 0, err)
        self.assertEqual(transport.routes(), ["chats.message"])

    def test_attachment_with_unknown_chat_saves_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _, err, transport, _ = run_cli(
                ["attachment", "AAA0000000000005", "--chat", "000@c.us", "-o", tmp],
                FakeWaha(files={"default/AAA0000000000005.jpeg": b"jpeg"}))
            self.assertEqual(os.listdir(tmp), [])
        self.assertEqual(code, EXIT_NOT_FOUND, err)
        self.assertNotIn("files.get", transport.routes())
        self.assertNotIn("true", [c["query"].get("downloadMedia") for c in transport.calls])

    def test_attachment_with_matching_chat(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err, _, _ = run_cli(
                ["attachment", "AAA0000000000005", "--chat", GROUP, "-o", tmp, "--stored-only"],
                FakeWaha(files={"default/AAA0000000000005.jpeg": b"jpeg"}))
            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(out)["source"], "stored")


if __name__ == "__main__":
    unittest.main()
