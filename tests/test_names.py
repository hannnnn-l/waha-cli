"""Fix 1: names for lids/phones, from allowlisted store reads only."""

import json
import unittest

from waha_cli.directory import Directory, normalize_jid

from tests.fakes import (ALICE_LID, ALICE_PN, BOB_LID, BOB_PN, CAROL_LID, DAVE_LID, ERIN_PN, GROUP, FakeWaha,
                         run_cli)

DIRECTORY_ROUTES = {"lids.list", "contacts.list", "groups.list", "sessions.me", "chats.list"}
NAME_FIELDS = ("chatId", "chatName", "chatPhone", "fromName", "fromPhone")


def by_raw_id(data):
    return {m["id"].split("_")[2]: m for m in data}


class EnrichmentTests(unittest.TestCase):
    def listing(self, *extra, waha=None, env=None):
        waha = waha or FakeWaha()
        code, out, err, transport, _ = run_cli(["messages", "list", "all", "--limit", "50", *extra], waha, env_extra=env)
        self.assertEqual(code, 0, err)
        return out, err, transport

    def test_names_and_phones_resolved(self):
        out, err, transport = self.listing()
        msgs = by_raw_id(json.loads(out))
        alice_in, alice_out = msgs["AAA0000000000001"], msgs["AAA0000000000002"]
        self.assertEqual(alice_in["chatId"], ALICE_LID)
        self.assertEqual((alice_in["chatName"], alice_in["chatPhone"]), ("Alice Example", "+61400000002"))
        self.assertEqual((alice_in["fromName"], alice_in["fromPhone"]), ("Alice Example", "+61400000002"))
        self.assertEqual((alice_out["chatName"], alice_out["fromName"], alice_out["fromPhone"]),
                         ("Alice Example", "me", "+61400000001"))
        bob = msgs["AAA0000000000003"]  # contact keyed by @lid, push name only
        self.assertEqual((bob["chatName"], bob["chatPhone"], bob["fromName"]), ("Bob Push", "+61400000003", "Bob Push"))
        group_img = msgs["AAA0000000000005"]  # sender's lid mapping only known from the group's participants
        self.assertEqual((group_img["chatName"], group_img["chatPhone"]), ("Test Group", None))
        self.assertEqual((group_img["fromName"], group_img["fromPhone"]), ("Dave Push", "+61400000005"))
        self.assertEqual(msgs["AAA0000000000006"]["fromName"], "me")
        self.assertEqual(msgs["AAA0000000000007"]["fromName"], "Alice Example")

    def test_unresolved_ids_stay_with_null_names(self):
        out, _, _ = self.listing()
        carol = by_raw_id(json.loads(out))["AAA0000000000004"]
        self.assertEqual(carol["from"], CAROL_LID)
        self.assertEqual(carol["chatId"], CAROL_LID)
        for field in ("chatName", "chatPhone", "fromName", "fromPhone"):
            self.assertIsNone(carol[field], field)

    def test_sources_fetched_once_and_only_allowlisted_reads(self):
        _, _, transport = self.listing(env={"WAHA_CLI_PAGE_SIZE": "2"})
        routes = transport.routes()
        self.assertEqual(routes.count("sessions.me"), 1)
        self.assertEqual(routes.count("contacts.list"), 3)  # 4 contacts, pages of 2: 2 + 2 + empty
        self.assertLessEqual(set(routes), {"chats.messages"} | DIRECTORY_ROUTES)
        self.assertNotIn("chats.list", routes)  # existence isn't checked for a non-empty listing
        # each source is loaded as one run of pages and never fetched again
        for route in ("lids.list", "contacts.list", "groups.list"):
            offsets = [int(c["query"]["offset"]) for c in transport.calls if c["route"] == route]
            self.assertEqual(offsets, list(range(0, 2 * len(offsets), 2)), route)
            self.assertTrue(all(c["query"]["limit"] == "2" for c in transport.calls if c["route"] == route))

    def test_no_names_skips_enrichment_and_lookups(self):
        out, _, transport = self.listing("--no-names")
        self.assertEqual(transport.routes(), ["chats.messages"])
        for m in json.loads(out):
            for field in NAME_FIELDS:
                self.assertNotIn(field, m)

    def test_raw_skips_enrichment(self):
        waha = FakeWaha()
        code, out, err, transport, _ = run_cli(["--raw", "messages", "list", "all"], waha)
        self.assertEqual(code, 0, err)
        self.assertEqual(transport.routes(), ["chats.messages"])
        self.assertIn("_data", json.loads(out)[0])
        self.assertNotIn("chatName", json.loads(out)[0])

    def test_human_output_shows_names_not_lids(self):
        out, _, _ = self.listing()
        headers = [line for line in run_cli(["-H", "messages", "list", "all", "--limit", "50"], FakeWaha())[1].splitlines()
                   if not line.startswith("    id=")]
        text = "\n".join(headers)
        self.assertIn("[Alice Example]  Alice Example", text)
        self.assertIn("[Test Group]  Dave Push", text)
        self.assertIn("[Alice Example]  me", text)
        self.assertNotIn(ALICE_LID, text)
        self.assertNotIn(DAVE_LID, text)

    def test_failed_source_degrades_to_null_names(self):
        waha = FakeWaha()

        def handler(route, path, query):
            if route == "contacts.list":
                return 403, {"message": "forbidden"}
            return waha(route, path, query)

        code, out, err, _, _ = run_cli(["messages", "list", "all"], handler)
        self.assertEqual(code, 0, err)
        self.assertIn('"unavailable": ["contacts"]', err)
        alice = by_raw_id(json.loads(out))["AAA0000000000001"]
        self.assertEqual(alice["chatPhone"], "+61400000002")
        self.assertEqual(alice["chatName"], "Alice Push")  # the message's own push name


class InterchangeableIdTests(unittest.TestCase):
    def test_messages_get_accepts_c_us_chat_for_lid_message(self):
        code, out, err, transport, _ = run_cli(["messages", "get", "AAA0000000000001", "--chat", ALICE_PN], FakeWaha())
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["chatName"], "Alice Example")

    def test_messages_get_accepts_lid_chat_for_lid_message(self):
        code, _, err, _, _ = run_cli(["messages", "get", "AAA0000000000003", "--chat", BOB_PN], FakeWaha())
        self.assertEqual(code, 0, err)

    def test_contacts_get_falls_back_to_the_other_id_form(self):
        code, out, err, transport, _ = run_cli(["contacts", "get", BOB_PN], FakeWaha())
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["pushname"], "Bob Push")
        gets = [c["path"] for c in transport.calls if c["route"] == "contacts.get"]
        self.assertEqual(gets, [f"/api/default/contacts/{BOB_PN}", f"/api/default/contacts/{BOB_LID}"])

    def test_contacts_get_known_id_is_a_single_request(self):
        code, out, err, transport, _ = run_cli(["contacts", "get", ERIN_PN], FakeWaha())
        self.assertEqual(code, 0, err)
        self.assertEqual(transport.routes(), ["contacts.get"])


class DirectoryUnitTests(unittest.TestCase):
    def test_normalize_jid(self):
        self.assertEqual(normalize_jid("61400000002:12@s.whatsapp.net"), "61400000002@c.us")
        self.assertEqual(normalize_jid("90000000000002:3@lid"), "90000000000002@lid")
        self.assertEqual(normalize_jid(GROUP), GROUP)
        self.assertEqual(normalize_jid("status@broadcast"), "status@broadcast")
        self.assertIsNone(normalize_jid(""))
        self.assertIsNone(normalize_jid(None))

    def test_lazy_loading(self):
        calls = []

        def loader(name, value):
            return lambda: calls.append(name) or value

        d = Directory({"lids": loader("lids", [{"lid": ALICE_LID, "pn": ALICE_PN}]),
                       "contacts": loader("contacts", []), "groups": loader("groups", []),
                       "me": loader("me", {}), "chats": loader("chats", [])})
        self.assertEqual(d.phone(ALICE_PN), "+61400000002")
        self.assertEqual(calls, [])  # a phone-number id needs no lookup
        self.assertEqual(d.phone(ALICE_LID), "+61400000002")
        self.assertEqual(d.equivalents(ALICE_PN), {ALICE_PN, ALICE_LID})
        d.phone(ALICE_LID)
        self.assertEqual(calls, ["lids"])


if __name__ == "__main__":
    unittest.main()
