import unittest

from waha_cli import media


class MediaPayloadTests(unittest.TestCase):
    def test_files_path(self):
        self.assertEqual(media.files_path("http://localhost:3000/api/files/default/Z.mp4"), "default/Z.mp4")
        self.assertEqual(media.files_path("https://waha.example.test/api/files/default/Z.mp4"), "default/Z.mp4")
        self.assertIsNone(media.files_path(None))
        self.assertIsNone(media.files_path("https://bucket.s3.example/default/Z.mp4"))

    def test_chat_id_from_message_id(self):
        self.assertEqual(media.chat_id_from_message_id("false_61400000000@c.us_3EB0"), "61400000000@c.us")
        self.assertEqual(media.chat_id_from_message_id("false_120363000000000000@g.us_3EB0_1@lid"), "120363000000000000@g.us")
        self.assertIsNone(media.chat_id_from_message_id("3EB0"))

    def test_media_content_looks_through_wrappers(self):
        msg = {"_data": {"Message": {"ephemeralMessage": {"message": {"viewOnceMessageV2": {"message": {
            "videoMessage": {"mimetype": "video/mp4", "fileLength": 7}}}}}}}}
        self.assertEqual(media.media_content(msg)["fileLength"], 7)
        self.assertIsNone(media.media_content({"_data": {"Message": {"conversation": "hi"}}}))

    def test_media_info(self):
        doc = {"_data": {"Message": {"documentMessage": {"fileName": "report.pdf", "fileLength": "2048"}}}}
        self.assertEqual(media.media_info(doc), {"filename": "report.pdf", "size": 2048})
        self.assertEqual(media.media_info({"_data": {"Message": {"imageMessage": {"fileLength": 5}}}}), {"size": 5})
        self.assertEqual(media.media_info({"hasMedia": True}), {})


if __name__ == "__main__":
    unittest.main()
