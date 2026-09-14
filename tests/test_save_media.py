"""Attachments: media fields in message output, --save-media and attachment."""

import json
import os
import tempfile
import unittest

from tests.fakes import ALICE_PN, CAPABILITY_BASE, GROUP, FakeWaha, run_cli

IMAGE = "default/AAA0000000000005.jpeg"
DOC = "default/AAA0000000000006.pdf"
CDN_403 = "Error: download failed with status code 403"


def media_by_raw_id(out):
    return {m["id"].split("_")[2]: m.get("media") for m in json.loads(out)}


class MediaFieldsTests(unittest.TestCase):
    def test_listing_media_fields(self):
        code, out, err, transport, _ = run_cli(["messages", "list", GROUP, "--no-names"], FakeWaha(files={IMAGE: b"x"}))
        self.assertEqual(code, 0, err)
        items = media_by_raw_id(out)
        self.assertEqual(items["AAA0000000000005"], {"url": "files/" + IMAGE, "mimetype": "image/jpeg", "size": 12345})
        self.assertEqual(items["AAA0000000000006"], {"url": None, "mimetype": "application/pdf", "filename": "report.pdf",
                                                     "error": {"message": CDN_403, "code": 13}, "size": 2048})
        self.assertIsNone(items["AAA0000000000007"])  # no media
        self.assertEqual(transport.routes(), ["chats.messages"])  # no file requests without --save-media
        self.assertNotIn("_data", out)
        self.assertNotIn("waha-mcp.example.test", out + err)

    def test_human_output(self):
        code, out, err, _, _ = run_cli(["-H", "messages", "list", GROUP, "--no-names"], FakeWaha(files={IMAGE: b"x"}))
        self.assertEqual(code, 0, err)
        self.assertIn("[image/jpeg 12.1 KB files/default/AAA0000000000005.jpeg]", out)
        self.assertIn(f'[application/pdf "report.pdf" 2.0 KB (error: {CDN_403})]', out)


class SaveMediaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_saves_via_media_url_and_reports_errors_per_message(self):
        waha = FakeWaha(files={IMAGE: b"jpeg-bytes"})
        waha.messages.append(json.loads(json.dumps(waha.messages[4])))  # a second image, not on WAHA's disk
        waha.messages[-1]["_data"]["Info"]["ID"] = "AAA0000000000008"
        waha.messages[-1]["id"] = waha.messages[-1]["id"].replace("AAA0000000000005", "AAA0000000000008")
        waha.files["default/AAA0000000000008.jpeg"] = None  # WAHA reports a URL, but the file is gone (404)
        original = waha.__call__

        def handler(route, path, query):
            if route == "files.get" and waha.files.get(path[len("/api/files/"):]) is None:
                return 404, {"message": "Not Found"}
            return original(route, path, query)

        code, out, err, transport, _ = run_cli(["messages", "list", GROUP, "--save-media", self.dir, "--no-names"],
                                               handler)
        self.assertEqual(code, 0, err)
        items = media_by_raw_id(out)
        image = items["AAA0000000000005"]
        self.assertEqual(image["saved"], os.path.join(self.dir, "AAA0000000000005.jpeg"))
        self.assertNotIn("error", image)
        with open(image["saved"], "rb") as fh:
            self.assertEqual(fh.read(), b"jpeg-bytes")
        self.assertEqual(items["AAA0000000000006"]["error"], {"message": CDN_403, "code": 13})
        self.assertNotIn("saved", items["AAA0000000000006"])
        self.assertIn("HTTP 404", items["AAA0000000000008"]["error"]["message"])
        self.assertEqual(sorted(os.listdir(self.dir)), ["AAA0000000000005.jpeg"])
        self.assertEqual([c["path"] for c in transport.calls if c["route"] == "files.get"],
                         ["/api/files/" + IMAGE, "/api/files/default/AAA0000000000008.jpeg"])
        self.assertIn('"saveMedia": {"saved": 1, "errors": 2}', err)
        self.assertNotIn("waha-mcp.example.test", out + err)

    def test_existing_file_is_overwritten(self):
        target = os.path.join(self.dir, "AAA0000000000005.jpeg")
        with open(target, "wb") as fh:
            fh.write(b"old")
        code, out, err, _, _ = run_cli(["messages", "list", GROUP, "--save-media", self.dir, "--no-names"],
                                       FakeWaha(files={IMAGE: b"new"}))
        self.assertEqual(code, 0, err)
        with open(target, "rb") as fh:
            self.assertEqual(fh.read(), b"new")

    def test_failures_do_not_abort(self):
        waha = FakeWaha(files={IMAGE: b"jpeg", DOC: b"%PDF"})
        original = waha.__call__

        def handler(route, path, query):
            if route == "files.get":
                raise OSError("connection reset")
            status, body = original(route, path, query)
            if route == "chats.messages":
                doc = next(m for m in body if m["id"].endswith("AAA0000000000006_90000000000001@lid"))
                doc["media"]["url"] = f"{CAPABILITY_BASE}/api/files/default/../../etc/passwd"
                text = next(m for m in body if "AAA0000000000007" in m["id"])
                text["hasMedia"] = True  # WAHA's media processing failed outright: media is null
            return status, body

        code, out, err, transport, _ = run_cli(["messages", "list", GROUP, "--save-media", self.dir, "--no-names"],
                                               handler)
        self.assertEqual(code, 0, err)
        items = media_by_raw_id(out)
        self.assertIn("network error", items["AAA0000000000005"]["error"]["message"])
        self.assertIn("refused by read-only allowlist", items["AAA0000000000006"]["error"]["message"])
        self.assertEqual(items["AAA0000000000007"], {"error": {"message": "WAHA returned no media URL"}})
        self.assertIn('"saveMedia": {"saved": 0, "errors": 3}', err)
        self.assertEqual([c["path"] for c in transport.calls if c["route"] == "files.get"], ["/api/files/" + IMAGE])
        self.assertEqual(os.listdir(self.dir), [])

    def test_missing_directory_is_created(self):
        target = os.path.join(self.dir, "chat", "1")
        code, _, err, _, _ = run_cli(["messages", "list", GROUP, "--save-media", target, "--no-names"],
                                     FakeWaha(files={IMAGE: b"jpeg"}))
        self.assertEqual(code, 0, err)
        self.assertEqual(os.listdir(target), ["AAA0000000000005.jpeg"])

    def test_uncreatable_directory_fails_before_any_request(self):
        blocker = os.path.join(self.dir, "file")
        open(blocker, "wb").close()
        code, _, err, transport, _ = run_cli(["messages", "list", GROUP, "--save-media", os.path.join(blocker, "sub")],
                                             FakeWaha())
        self.assertEqual(code, 8, err)
        self.assertEqual(transport.calls, [])


class AttachmentTests(unittest.TestCase):
    def test_saves_into_directory_or_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err, transport, _ = run_cli(["attachment", "AAA0000000000005", "--chat", GROUP, "-o", tmp],
                                                   FakeWaha(files={IMAGE: b"jpeg"}))
            self.assertEqual(code, 0, err)
            result = json.loads(out)
            self.assertEqual(result["media"]["saved"], os.path.join(tmp, "AAA0000000000005.jpeg"))
            self.assertEqual(result["media"]["url"], "files/" + IMAGE)
            self.assertEqual(result["chatId"], GROUP)
            self.assertEqual([c["route"] for c in transport.calls if c["route"] in ("chats.message", "files.get")],
                             ["chats.message", "files.get"])

            dest = os.path.join(tmp, "photo.jpg")
            with open(dest, "wb") as fh:
                fh.write(b"old")
            code, out, err, _, _ = run_cli(["attachment", f"false_{GROUP}_AAA0000000000005_90000000000005@lid", "-o", dest],
                                           FakeWaha(files={IMAGE: b"jpeg"}))
            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(out)["media"]["saved"], dest)
            with open(dest, "rb") as fh:
                self.assertEqual(fh.read(), b"jpeg")

    def test_failed_download_exits_7_with_redacted_url(self):
        waha = FakeWaha(files={IMAGE: b"jpeg"})

        def handler(route, path, query):
            return (404, {"message": "Not Found"}) if route == "files.get" else waha(route, path, query)

        with tempfile.TemporaryDirectory() as tmp:
            code, out, err, _, _ = run_cli(["attachment", "AAA0000000000005", "--chat", GROUP, "-o", tmp], handler)
            self.assertEqual(os.listdir(tmp), [])
        self.assertEqual(code, 7)
        error = json.loads(err)["error"]
        self.assertEqual(error["media"]["url"], "files/" + IMAGE)
        self.assertIn("HTTP 404", error["media"]["error"]["message"])
        self.assertNotIn("waha-mcp.example.test", err)
        self.assertNotIn("0123456789abcdef0123456789abcdef", err)

    def test_media_error_exits_7_without_saving(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err, transport, _ = run_cli(["attachment", "AAA0000000000006", "--chat", GROUP, "-o", tmp],
                                                   FakeWaha())
            self.assertEqual(os.listdir(tmp), [])
        self.assertEqual(code, 7)
        self.assertEqual(out, "")
        error = json.loads(err)["error"]
        self.assertEqual(error["media"]["error"], {"message": CDN_403, "code": 13})
        self.assertNotIn("files.get", transport.routes())

    def test_message_without_media(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _, err, _, _ = run_cli(["attachment", "AAA0000000000001", "--chat", ALICE_PN, "-o", tmp], FakeWaha())
        self.assertEqual(code, 7, err)
        self.assertIn("no media", err)

    def test_missing_output_directory_is_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            for output, expected in ((os.path.join(tmp, "a", "x.jpg"), os.path.join(tmp, "a", "x.jpg")),
                                     (os.path.join(tmp, "b") + os.sep, os.path.join(tmp, "b", "AAA0000000000005.jpeg"))):
                code, out, err, _, _ = run_cli(["attachment", "AAA0000000000005", "--chat", GROUP, "-o", output],
                                               FakeWaha(files={IMAGE: b"jpeg"}))
                self.assertEqual(code, 0, err)
                self.assertEqual(json.loads(out)["media"]["saved"], expected)


if __name__ == "__main__":
    unittest.main()
