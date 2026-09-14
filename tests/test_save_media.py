"""Fix 5: attachment info in listings and --save-media."""

import json
import os
import tempfile
import unittest

from waha_cli import media

from tests.fakes import CAPABILITY_BASE, GROUP, FakeWaha, run_cli

IMAGE = "default/AAA0000000000005.jpeg"
DOC = "default/AAA0000000000006.pdf"


def media_by_raw_id(out):
    return {m["id"].split("_")[2]: m.get("media") for m in json.loads(out)}


class ListingMediaInfoTests(unittest.TestCase):
    def test_listing_carries_file_reference_filename_and_size(self):
        code, out, err, transport, _ = run_cli(["messages", "list", GROUP, "--no-names"], FakeWaha())
        self.assertEqual(code, 0, err)
        items = media_by_raw_id(out)
        self.assertEqual(items["AAA0000000000005"], {"url": None, "mimetype": "image/jpeg",
                                                     "file": "files/default/AAA0000000000005.jpeg",
                                                     "filename": None, "size": 12345})
        self.assertEqual(items["AAA0000000000006"]["file"], "files/default/AAA0000000000006.pdf")
        self.assertEqual(items["AAA0000000000006"]["filename"], "report.pdf")
        self.assertEqual(items["AAA0000000000006"]["size"], 2048)
        self.assertIsNone(items["AAA0000000000007"])  # no media
        self.assertEqual(transport.routes(), ["chats.messages"])  # nothing downloaded or probed
        self.assertNotIn("_data", out)

    def test_media_content_looks_through_wrappers(self):
        msg = {"_data": {"Message": {"ephemeralMessage": {"message": {"viewOnceMessageV2": {"message": {
            "videoMessage": {"mimetype": "video/mp4", "fileLength": 7}}}}}}}}
        self.assertEqual(media.media_content(msg)["fileLength"], 7)
        self.assertIsNone(media.media_content({"_data": {"Message": {"conversation": "hi"}}}))


class SaveMediaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def run_save(self, *extra, files=None, waha=None):
        waha = waha or FakeWaha(files=files if files is not None else {IMAGE: b"jpeg-bytes"})
        return run_cli(["messages", "list", GROUP, "--save-media", self.dir, "--no-names", *extra], waha)

    def test_stored_only_by_default(self):
        code, out, err, transport, _ = self.run_save()
        self.assertEqual(code, 0, err)
        items = media_by_raw_id(out)
        saved = items["AAA0000000000005"]["save"]
        self.assertEqual(saved["status"], "saved")
        self.assertEqual(saved["source"], "stored")
        self.assertEqual(saved["path"], os.path.join(self.dir, "AAA0000000000005.jpeg"))
        self.assertEqual(saved["bytes"], len(b"jpeg-bytes"))
        with open(saved["path"], "rb") as fh:
            self.assertEqual(fh.read(), b"jpeg-bytes")
        missing = items["AAA0000000000006"]["save"]
        self.assertEqual(missing["status"], "not-stored")
        self.assertIn("--download-media", missing["reason"])
        self.assertEqual(sorted(os.listdir(self.dir)), ["AAA0000000000005.jpeg"])
        self.assertNotIn("sessions.get", transport.routes())
        self.assertEqual({c["query"].get("downloadMedia") for c in transport.calls if "downloadMedia" in c["query"]},
                         {"false"})
        self.assertIn('"saveMedia"', err)

    def test_existing_files_skipped_unless_force(self):
        target = os.path.join(self.dir, "AAA0000000000005.jpeg")
        with open(target, "wb") as fh:
            fh.write(b"old")
        code, out, err, transport, _ = self.run_save()
        self.assertEqual(code, 0, err)
        self.assertEqual(media_by_raw_id(out)["AAA0000000000005"]["save"]["status"], "exists")
        self.assertNotIn("/api/files/" + IMAGE, [c["path"] for c in transport.calls])
        with open(target, "rb") as fh:
            self.assertEqual(fh.read(), b"old")

        code, out, err, _, _ = self.run_save("--force")
        self.assertEqual(code, 0, err)
        self.assertEqual(media_by_raw_id(out)["AAA0000000000005"]["save"]["status"], "saved")
        with open(target, "rb") as fh:
            self.assertEqual(fh.read(), b"jpeg-bytes")

    def test_media_types_filter(self):
        code, out, err, transport, _ = self.run_save("--media-types", "application/")
        self.assertEqual(code, 0, err)
        self.assertEqual(media_by_raw_id(out)["AAA0000000000005"]["save"], {"status": "filtered"})
        self.assertNotIn("/api/files/" + IMAGE, [c["path"] for c in transport.calls])

    def test_with_download_media_fetches_only_missing_files(self):
        waha = FakeWaha(files={IMAGE: b"jpeg-bytes"})
        original = waha.__call__

        def handler(route, path, query):
            if route == "chats.message" and query.get("downloadMedia") == "true":
                waha.files[DOC] = b"%PDF"
                status, msg = original(route, path, query)
                msg["media"] = {"url": f"{CAPABILITY_BASE}/api/files/{DOC}", "mimetype": "application/pdf",
                                "filename": "report.pdf"}
                return status, msg
            return original(route, path, query)

        code, out, err, transport, clock = run_cli(
            ["messages", "list", GROUP, "--save-media", self.dir, "--download-media", "--no-names"], handler)
        self.assertEqual(code, 0, err)
        cdn = [c for c in transport.calls if c["query"].get("downloadMedia") == "true"]
        self.assertEqual(len(cdn), 1)
        self.assertIn("AAA0000000000006", cdn[0]["path"])
        self.assertIn("sessions.get", transport.routes())  # preflight before the CDN-capable request
        self.assertIn(2.0, clock.sleeps)
        items = media_by_raw_id(out)
        self.assertEqual(items["AAA0000000000005"]["save"]["source"], "stored")
        doc = items["AAA0000000000006"]
        self.assertEqual((doc["save"]["status"], doc["save"]["source"], doc["fetch"]), ("saved", "downloadMedia", "ok"))
        self.assertEqual(doc["url"], "files/default/AAA0000000000006.pdf")
        self.assertNotIn("waha-mcp.example.test", out + err)
        self.assertEqual(sorted(os.listdir(self.dir)), ["AAA0000000000005.jpeg", "AAA0000000000006.pdf"])

    def test_with_download_media_stops_after_repeated_errors(self):
        docs = [json.loads(json.dumps(FakeWaha().messages[5])) for _ in range(4)]
        for i, d in enumerate(docs):
            raw = f"DOC000000000000{i}"
            d["_data"]["Info"]["ID"] = raw
            d["id"] = d["id"].replace("AAA0000000000006", raw)
        waha = FakeWaha(messages=docs, files={})
        original = waha.__call__

        def handler(route, path, query):
            if route == "chats.message" and query.get("downloadMedia") == "true":
                return 200, {"media": {"url": None, "error": {"details": "Error: 403 forbidden\n at stack"}}}
            return original(route, path, query)

        code, out, err, transport, _ = run_cli(
            ["messages", "list", GROUP, "--save-media", self.dir, "--download-media", "--no-names"], handler)
        self.assertEqual(code, 0, err)
        self.assertEqual(len([c for c in transport.calls if c["query"].get("downloadMedia") == "true"]), 2)
        statuses = [m["media"]["save"]["status"] for m in json.loads(out)]
        self.assertEqual(sorted(statuses), ["error", "error", "skipped", "skipped"])
        self.assertIn("consecutive media errors", err)
        self.assertEqual(os.listdir(self.dir), [])

    def test_missing_directory_fails_before_any_request(self):
        code, _, err, transport, _ = run_cli(["messages", "list", GROUP, "--save-media", "/nonexistent/dir"], FakeWaha())
        self.assertEqual(code, 8)
        self.assertEqual(transport.calls, [])

    def test_force_and_media_types_need_an_action(self):
        for extra in (["--force"], ["--media-types", "image/"]):
            with self.subTest(extra):
                code, _, _, transport, _ = run_cli(["messages", "list", GROUP, *extra], FakeWaha())
                self.assertEqual(code, 2)
                self.assertEqual(transport.calls, [])


if __name__ == "__main__":
    unittest.main()
