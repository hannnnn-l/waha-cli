"""Opt-in live smoke test against the real WAHA: WAHA_CLI_LIVE=1 .venv/bin/python -m unittest tests.test_live

Read calls only, small limits, never downloadMedia=true. --save-media runs stored-only
into a temporary directory that is deleted afterwards. Assertions are about shape,
counts and redaction; nothing personal is printed.
"""

import io
import json
import os
import re
import tempfile
import time
import unittest

from waha_cli import cli

LIVE = os.environ.get("WAHA_CLI_LIVE") == "1"


def run(*argv, env=None):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(list(argv), env={**os.environ, **(env or {})}, stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def report(name, **counts):
    print(f"\n  live {name}: " + ", ".join(f"{k}={v}" for k, v in counts.items()))


@unittest.skipUnless(LIVE, "set WAHA_CLI_LIVE=1 to run against the live WAHA")
class LiveReadOnlySmoke(unittest.TestCase):
    def ok(self, *argv, env=None):
        code, out, err = run(*argv, env=env)
        self.assertEqual(code, 0, f"{argv}: exit {code}")
        self.assertNotIn("/f-", out + err)
        self.assertNotRegex(out + err, r"https?://[^\s\"]*/api/files/")
        self.assertNotIn("downloadMedia=true", err)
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
            self.assertIsInstance(self.ok("groups", "participants", groups[0]["id"]), list)
        self.assertIsInstance(self.ok("labels", "list"), list)
        self.assertIn("count", self.ok("lids", "count"))
        self.assertLessEqual(len(self.ok("lids", "list", "--limit", "2")), 2)

    def test_names_enrichment(self):
        msgs = self.ok("messages", "list", "all", "--since", "3d", "--limit", "50")
        direct = [m for m in msgs if not str(m.get("chatId")).endswith("@g.us")]
        grouped = [m for m in msgs if str(m.get("chatId")).endswith("@g.us")]
        for m in msgs:
            for field in ("chatId", "chatName", "chatPhone", "fromName", "fromPhone"):
                self.assertIn(field, m)
            if m["fromMe"]:
                self.assertEqual(m["fromName"], "me")
        report("names", messages=len(msgs), direct=len(direct), group=len(grouped),
               chatNameResolved=sum(1 for m in msgs if m["chatName"]),
               chatNameUnresolved=sum(1 for m in msgs if not m["chatName"]),
               fromNameResolved=sum(1 for m in msgs if m["fromName"]),
               fromNameUnresolved=sum(1 for m in msgs if not m["fromName"]),
               directWithPhone=sum(1 for m in direct if m["chatPhone"]),
               groupSendersWithPhone=sum(1 for m in grouped if not m["fromMe"] and m["fromPhone"]))
        code, out, _ = run("-H", "messages", "list", "all", "--since", "3d", "--limit", "50")
        headers = [line for line in out.splitlines() if not line.startswith("    id=")]
        report("names -H", lines=len(headers), linesWithLid=sum(1 for line in headers if "@lid" in line))

    def test_unknown_chat(self):
        code, out, err = run("messages", "list", "000@c.us", "--limit", "2")
        self.assertEqual(code, 9)
        self.assertEqual(out, "")
        self.assertIn("unknown chat", json.loads(err)["error"]["message"])
        code, out, err = run("messages", "list", "120363999999999999@g.us", "--limit", "2")
        self.assertEqual(code, 9)
        chats = self.ok("chats", "list", "--limit", "1")
        if chats:
            self.assertEqual(self.ok("messages", "list", chats[0]["id"], "--since", str(int(time.time()) + 3600)), [])
        report("unknown chat", fakeCusExit=9, fakeGroupExit=9, realChatEmptyWindow="[] exit 0")

    def test_paging_matches_single_request(self):
        until = str(int(time.time()) - 60)
        base = ("messages", "list", "all", "--since", "14d", "--until", until, "--no-names")
        single = [m["id"] for m in self.ok(*base, "--limit", "120")]
        paged = [m["id"] for m in self.ok(*base, "--limit", "120", env={"WAHA_CLI_PAGE_SIZE": "50"})]
        self.assertEqual(paged, single)
        report("paging", singleCount=len(single), pagedCount=len(paged), identical=paged == single,
               unique=len(set(paged)))

    def test_groups_camel_case(self):
        groups = self.ok("groups", "list", "--limit", "2")
        keys = sorted({k for g in groups for k in g} | {k for g in groups for p in g.get("participants") or [] for k in p})
        self.assertFalse([k for k in keys if k[:1].isupper()])
        self.assertTrue(all("id" in g and "name" in g for g in groups))
        report("groups", groups=len(groups), keys=",".join(keys))

    def test_save_media_stored_only(self):
        with tempfile.TemporaryDirectory(prefix="waha-cli-live-") as tmp:
            msgs = self.ok("messages", "list", "all", "--since", "7d", "--limit", "30", "--save-media", tmp, "--no-names")
            saves = [m["media"]["save"] for m in msgs if m.get("hasMedia") and m.get("media")]
            statuses = {}
            for s in saves:
                statuses[s["status"]] = statuses.get(s["status"], 0) + 1
            files = os.listdir(tmp)
            for s in saves:
                if s["status"] == "saved":
                    self.assertEqual(s["source"], "stored")
                    self.assertEqual(os.path.getsize(s["path"]), s["bytes"])
            self.assertEqual(len(files), statuses.get("saved", 0))
            with_size = sum(1 for m in msgs if m.get("hasMedia") and isinstance((m.get("media") or {}).get("size"), int))
            with_file = sum(1 for m in msgs if m.get("hasMedia") and re.match(r"^files/[^/]+/[A-Za-z0-9-]+\.[A-Za-z0-9_-]+$",
                                                                                 str((m.get("media") or {}).get("file"))))
            report("save-media", messages=len(msgs), media=len(saves), filesWritten=len(files), withSize=with_size,
                   withFileRef=with_file, **statuses)
        self.assertFalse(os.path.exists(tmp))


if __name__ == "__main__":
    unittest.main()
