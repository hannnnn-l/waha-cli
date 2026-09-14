"""Fix 3: more than one page without offset math; pinned upper bound; de-duplication."""

import json
import unittest

from waha_cli import paging

from tests.fakes import FAKE_NOW, GROUP, FakeWaha, gows_message, run_cli


def many_messages(n, chat=GROUP):
    return [gows_message(f"BBB{i:013d}", chat, FAKE_NOW - 100_000 + i, sender="90000000000002@lid") for i in range(n)]


def ids(out):
    return [m["id"] for m in json.loads(out)]


class MessagePagingTests(unittest.TestCase):
    def test_paged_result_equals_single_request(self):
        base = ["messages", "list", "all", "--limit", "120", "--until", str(FAKE_NOW), "--no-names"]
        code, single, err, transport, _ = run_cli(base, FakeWaha(many_messages(150)))
        self.assertEqual(code, 0, err)
        self.assertEqual([c["query"]["limit"] for c in transport.calls], ["120"])

        code, paged, err, transport, _ = run_cli(base, FakeWaha(many_messages(150)), env_extra={"WAHA_CLI_PAGE_SIZE": "50"})
        self.assertEqual(code, 0, err)
        self.assertEqual([(c["query"]["limit"], c["query"]["offset"]) for c in transport.calls],
                         [("50", "0"), ("50", "50"), ("20", "100")])
        self.assertEqual(ids(paged), ids(single))
        self.assertEqual(len(ids(paged)), 120)
        self.assertIn('"paging"', err)

    def test_upper_bound_pinned_against_new_arrivals(self):
        def arrive(waha):  # a new message lands after every page
            n = len(waha.messages)
            waha.messages.append(gows_message(f"NEW{n:013d}", GROUP, FAKE_NOW + n, sender="90000000000002@lid"))

        waha = FakeWaha(many_messages(120), page_hook=arrive)
        code, out, err, transport, _ = run_cli(["messages", "list", GROUP, "--all-pages", "--no-names"], waha,
                                               env_extra={"WAHA_CLI_PAGE_SIZE": "50"})
        self.assertEqual(code, 0, err)
        pins = {c["query"].get("filter.timestamp.lte") for c in transport.calls}
        self.assertEqual(pins, {str(FAKE_NOW)})
        got = ids(out)
        self.assertEqual(len(got), 120)
        self.assertEqual(len(set(got)), 120)
        self.assertFalse(any("_NEW" in i for i in got))
        self.assertEqual([c["query"]["offset"] for c in transport.calls], ["0", "50", "100", "150"])  # ends on empty page

    def test_explicit_until_is_kept(self):
        code, _, err, transport, _ = run_cli(["messages", "list", "all", "--limit", "60", "--until", "1757000000"],
                                             FakeWaha(many_messages(10)), env_extra={"WAHA_CLI_PAGE_SIZE": "50"})
        self.assertEqual(code, 0, err)
        self.assertTrue(all(c["query"]["filter.timestamp.lte"] == "1757000000"
                            for c in transport.calls if c["route"] == "chats.messages"))

    def test_single_page_request_unchanged(self):
        code, _, err, transport, _ = run_cli(["messages", "list", "all", "--limit", "1000", "--no-names"],
                                             FakeWaha(many_messages(3)))
        self.assertEqual(code, 0, err)
        self.assertEqual([c["target"] for c in transport.calls],
                         ["/api/default/chats/all/messages?limit=1000&sortBy=timestamp&downloadMedia=false"])

    def test_large_limit_never_exceeds_1000_per_request(self):
        code, _, err, transport, _ = run_cli(["messages", "list", "all", "--limit", "2500", "--no-names"],
                                             FakeWaha(many_messages(2600)))
        self.assertEqual(code, 0, err)
        self.assertEqual([(c["query"]["limit"], c["query"]["offset"]) for c in transport.calls],
                         [("1000", "0"), ("1000", "1000"), ("500", "2000")])

    def test_short_message_page_does_not_end_paging(self):
        # WAHA drops reactions etc. after the limit, so a short page is not the end
        pages = [[{"id": "a"}], [{"id": "b"}, {"id": "a"}], []]

        def handler(route, path, query):
            return 200, pages[int(query["offset"]) // 2]

        code, out, err, transport, _ = run_cli(["messages", "list", "all", "--all-pages", "--no-names"], handler,
                                               env_extra={"WAHA_CLI_PAGE_SIZE": "2"})
        self.assertEqual(code, 0, err)
        self.assertEqual(ids(out), ["a", "b"])  # de-duplicated
        self.assertIn('"duplicates": 1', err)

    def test_limit_and_all_pages_are_exclusive(self):
        code, _, err, transport, _ = run_cli(["messages", "list", "all", "--limit", "5", "--all-pages"])
        self.assertEqual(code, 2)
        self.assertEqual(transport.calls, [])


class OtherListingPagingTests(unittest.TestCase):
    def test_chats_contacts_lids_groups_page(self):
        waha = FakeWaha()
        for argv, route, total in ((["chats", "list"], "chats.list", len(waha.chats())),
                                   (["contacts", "list"], "contacts.list", len(waha.contacts)),
                                   (["lids", "list"], "lids.list", len(waha.lids)),
                                   (["groups", "list"], "groups.list", len(waha.groups))):
            with self.subTest(route):
                code, out, err, transport, _ = run_cli([*argv, "--all-pages"], FakeWaha(),
                                                       env_extra={"WAHA_CLI_PAGE_SIZE": "1"})
                self.assertEqual(code, 0, err)
                self.assertEqual(len(json.loads(out)), total)
                self.assertEqual(transport.routes(), [route] * (total + 1))
                self.assertTrue(all(c["query"]["limit"] == "1" for c in transport.calls))

    def test_short_page_ends_non_message_listings(self):
        code, out, err, transport, _ = run_cli(["lids", "list", "--limit", "5"], FakeWaha(),
                                               env_extra={"WAHA_CLI_PAGE_SIZE": "2"})
        self.assertEqual(code, 0, err)
        self.assertEqual(len(json.loads(out)), 3)
        self.assertEqual([c["query"]["offset"] for c in transport.calls], ["0", "2"])

    def test_contacts_sorted_by_name_are_sorted_locally_when_paged(self):
        code, out, err, transport, _ = run_cli(["contacts", "list", "--sort-by", "name", "--sort-order", "desc",
                                                "--limit", "3"], FakeWaha(), env_extra={"WAHA_CLI_PAGE_SIZE": "2"})
        self.assertEqual(code, 0, err)
        self.assertTrue(all("sortBy" not in c["query"] for c in transport.calls))
        names = [c["name"] for c in json.loads(out)]
        self.assertEqual(names, ["Erin Example", "Alice Example", ""])

    def test_default_limits_unchanged(self):
        for argv, expected in ((["chats", "list"], "/api/default/chats?limit=20"),
                               (["contacts", "list"], "/api/contacts/all?session=default&limit=50"),
                               (["lids", "list"], "/api/default/lids?limit=100"),
                               (["groups", "list"], "/api/default/groups?limit=20")):
            with self.subTest(argv):
                code, _, err, transport, _ = run_cli(argv, lambda r, p, q: (200, []))
                self.assertEqual(code, 0, err)
                self.assertEqual([c["target"] for c in transport.calls], [expected])


class PagerUnitTests(unittest.TestCase):
    def test_server_ignoring_offset_does_not_loop(self):
        class Client:
            calls = 0

            def get_json(self, segments, query):
                Client.calls += 1
                return [{"id": 1}, {"id": 2}]

        items, stats = paging.fetch(Client(), ["x"], {"limit": None, "offset": None}, all_pages=True, page_size=2)
        self.assertEqual(len(items), 2)
        self.assertEqual(Client.calls, 2)
        self.assertEqual(stats["end"], "page repeated earlier items")


if __name__ == "__main__":
    unittest.main()
