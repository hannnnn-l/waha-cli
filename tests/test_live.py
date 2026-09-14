"""Opt-in live smoke test against the real WAHA: WAHA_CLI_LIVE=1 .venv/bin/python -m unittest tests.test_live

Read calls only, small limits, never downloadMedia=true, no attachment downloads.
Assertions are about shape and redaction; nothing personal is printed.
"""

import io
import json
import os
import unittest

from waha_cli import cli

LIVE = os.environ.get("WAHA_CLI_LIVE") == "1"


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(list(argv), stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


@unittest.skipUnless(LIVE, "set WAHA_CLI_LIVE=1 to run against the live WAHA")
class LiveReadOnlySmoke(unittest.TestCase):
    def ok(self, *argv):
        code, out, err = run(*argv)
        self.assertEqual(code, 0, f"{argv}: {err}")
        self.assertNotIn("/f-", out)
        self.assertNotRegex(out, r"https?://[^\s\"]*/api/files/")
        return json.loads(out)

    def test_reads(self):
        self.assertIn("version", self.ok("version"))
        self.assertIn("uptime", self.ok("server-status"))
        self.assertIsInstance(self.ok("sessions", "list"), list)
        self.assertIn("status", self.ok("sessions", "get"))
        self.assertIn("id", self.ok("me"))
        chats = self.ok("chats", "list", "--limit", "2")
        self.assertLessEqual(len(chats), 2)
        if chats:
            msgs = self.ok("messages", "list", chats[0]["id"], "--limit", "2")
            self.assertLessEqual(len(msgs), 2)
            if msgs:
                self.assertEqual(self.ok("messages", "get", msgs[0]["id"])["id"], msgs[0]["id"])
                self.assertNotIn("_data", msgs[0])
        self.assertLessEqual(len(self.ok("messages", "list", "all", "--since", "1d", "--limit", "3")), 3)
        self.assertLessEqual(len(self.ok("contacts", "list", "--limit", "2")), 2)
        self.assertIn("count", self.ok("groups", "count"))
        groups = self.ok("groups", "list", "--limit", "1", "--exclude-participants")
        if groups:
            self.assertIsInstance(self.ok("groups", "participants", groups[0]["JID"]), list)
        self.assertIsInstance(self.ok("labels", "list"), list)
        self.assertIn("count", self.ok("lids", "count"))
        self.assertLessEqual(len(self.ok("lids", "list", "--limit", "2")), 2)


if __name__ == "__main__":
    unittest.main()
