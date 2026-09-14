"""Fix 4: camelCase group output; --raw stays untouched."""

import json
import unittest

from waha_cli import groups

from tests.fakes import ALICE_LID, ALICE_PN, DAVE_LID, DAVE_PN, GROUP, ME_LID, FakeWaha, run_cli


def pascal_keys(value):
    if isinstance(value, dict):
        return [k for k in value if k[:1].isupper()] + [k for v in value.values() for k in pascal_keys(v)]
    if isinstance(value, list):
        return [k for v in value for k in pascal_keys(v)]
    return []


class GroupOutputTests(unittest.TestCase):
    def test_list_is_camel_case(self):
        code, out, err, _, _ = run_cli(["groups", "list"], FakeWaha())
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual(pascal_keys(data), [])
        g = next(g for g in data if g["id"] == GROUP)
        self.assertEqual(g["name"], "Test Group")
        self.assertEqual(g["owner"], ALICE_LID)
        self.assertEqual(g["ownerPn"], ALICE_PN)
        self.assertEqual(g["participantCount"], 3)
        self.assertEqual(g["createdAt"], 1735689600)
        self.assertEqual(g["nameSetAt"], 1735751045)
        self.assertIsNone(g["topicSetAt"])     # Go zero time
        self.assertIsNone(g["topicSetBy"])     # empty JID
        self.assertIsNone(g["linkedParent"])
        self.assertEqual(g["topic"], "")
        self.assertIs(g["isAnnounce"], True)
        self.assertEqual(g["participantVersionId"], "2")
        self.assertEqual(g["participants"][0], {"id": ALICE_LID, "pn": ALICE_PN, "lid": ALICE_LID, "role": "superadmin",
                                                "displayName": "", "error": 0, "addRequest": None})
        self.assertEqual([p["role"] for p in g["participants"]], ["superadmin", "participant", "admin"])
        self.assertEqual(g["participants"][1]["pn"], DAVE_PN)

    def test_get_and_participants(self):
        code, out, err, _, _ = run_cli(["groups", "get", GROUP], FakeWaha())
        self.assertEqual(code, 0, err)
        self.assertEqual(pascal_keys(json.loads(out)), [])
        self.assertEqual(json.loads(out)["id"], GROUP)
        code, out, err, _, _ = run_cli(["groups", "participants", GROUP], FakeWaha())
        self.assertEqual(code, 0, err)
        self.assertEqual({p["id"] for p in json.loads(out)}, {ALICE_LID, DAVE_LID, ME_LID})

    def test_raw_is_untouched(self):
        waha = FakeWaha()
        code, out, err, _, _ = run_cli(["--raw", "groups", "list"], waha)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), waha.groups)
        code, out, err, _, _ = run_cli(["--raw", "groups", "get", GROUP], waha)
        self.assertEqual(json.loads(out), waha.groups[0])

    def test_human_list(self):
        code, out, err, _, _ = run_cli(["-H", "groups", "list"], FakeWaha())
        self.assertEqual(code, 0, err)
        self.assertIn(f"{GROUP}  Test Group  3", out)
        code, out, err, _, _ = run_cli(["-H", "groups", "list", "--exclude-participants"],
                                       lambda r, p, q: (200, [{**FakeWaha().groups[1], "Participants": None}]))
        self.assertIn("Quiet Group  1", out)

    def test_camel(self):
        for key, expected in (("JID", "jid"), ("TopicID", "topicId"), ("NameSetByPN", "nameSetByPn"),
                              ("IsDefaultSubGroup", "isDefaultSubGroup"), ("ParticipantVersionID", "participantVersionId"),
                              ("AddressingMode", "addressingMode"), ("Suspended", "suspended"), ("id", "id")):
            with self.subTest(key):
                self.assertEqual(groups.camel(key), expected)

    def test_unknown_future_fields_are_camel_cased(self):
        self.assertEqual(groups.group({"JID": GROUP, "NewFieldURL": "x"}), {"id": GROUP, "newFieldUrl": "x"})


if __name__ == "__main__":
    unittest.main()
