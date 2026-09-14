import json
import os
import unittest

from waha_cli import media

MIME_DB = "/tmp/mime-db-1.52.0/db.json"


class ExtensionTests(unittest.TestCase):
    def test_mime_types_extension_port(self):
        cases = {
            "image/jpeg": "jpeg",
            "image/png": "png",
            "IMAGE/PNG": "png",
            "image/webp": "webp",
            "video/mp4": "mp4",
            "audio/ogg; codecs=opus": "oga",   # WhatsApp voice notes
            "audio/mpeg": "mpga",
            "audio/mp4": "m4a",
            "application/pdf": "pdf",
            "  text/plain ; charset=utf-8": "txt",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
            "application/x-unknown-thing": False,
            "application/was": False,
            "": False,
            None: False,
        }
        for mimetype, expected in cases.items():
            with self.subTest(mimetype):
                self.assertEqual(media.mime_types_extension(mimetype), expected)

    def test_waha_extension_special_cases(self):
        self.assertEqual(media.waha_extension("application/was"), "zip")
        self.assertEqual(media.waha_extension("application/x-unknown-thing"), "false")
        self.assertEqual(media.waha_extension(None), "false")
        self.assertEqual(media.waha_extension("image/jpeg"), "jpeg")

    def test_table_provenance(self):
        self.assertEqual(media.TABLE_SOURCE["package"], "mime-db")
        self.assertEqual(media.TABLE_SOURCE["version"], "1.52.0")
        self.assertEqual(len(media.EXTENSIONS), 965)

    @unittest.skipUnless(os.path.exists(MIME_DB), "mime-db 1.52.0 checkout not present")
    def test_table_matches_upstream_mime_db(self):
        with open(MIME_DB, encoding="utf-8") as fh:
            db = json.load(fh)
        expected = {t: v["extensions"][0] for t, v in db.items() if v.get("extensions")}
        self.assertEqual(media.EXTENSIONS, expected)


class MessageIdTests(unittest.TestCase):
    def test_raw_id_from_serialized_ids(self):
        self.assertEqual(media.raw_message_id("false_61400000000@c.us_3EB0ABCDEF0123"), "3EB0ABCDEF0123")
        self.assertEqual(media.raw_message_id("true_120363000000000000@g.us_3A1B2C3D_123456789@lid"), "3A1B2C3D")
        self.assertEqual(media.raw_message_id("3EB0ABCDEF0123"), "3EB0ABCDEF0123")
        self.assertIsNone(media.raw_message_id("a_b"))
        self.assertIsNone(media.raw_message_id("false_x@c.us_../../etc"))
        self.assertIsNone(media.raw_message_id(None))

    def test_raw_id_prefers_engine_info(self):
        msg = {"id": "false_61400000000@c.us_FROMID", "_data": {"Info": {"ID": "INFOID"}}}
        self.assertEqual(media.raw_message_id(msg), "INFOID")
        self.assertEqual(media.raw_message_id({"id": "false_61400000000@c.us_FROMID"}), "FROMID")

    def test_chat_id_from_message_id(self):
        self.assertEqual(media.chat_id_from_message_id("false_61400000000@c.us_3EB0"), "61400000000@c.us")
        self.assertEqual(media.chat_id_from_message_id("false_120363000000000000@g.us_3EB0_1@lid"), "120363000000000000@g.us")
        self.assertIsNone(media.chat_id_from_message_id("3EB0"))


class StoredFileKeyTests(unittest.TestCase):
    def test_regular_media(self):
        msg = {
            "id": "false_61400000000@c.us_3EB0ABCDEF0123",
            "hasMedia": True,
            "media": {"url": None, "mimetype": "image/jpeg", "filename": None},
            "_data": {"Info": {"ID": "3EB0ABCDEF0123"}, "Message": {"imageMessage": {"mimetype": "image/jpeg"}}},
        }
        self.assertEqual(media.stored_file_candidates(msg), ["3EB0ABCDEF0123.jpeg"])

    def test_voice_note_and_document(self):
        voice = {"id": "true_61400000000@c.us_AB12", "hasMedia": True, "media": {"mimetype": "audio/ogg; codecs=opus"}}
        self.assertEqual(media.stored_file_candidates(voice), ["AB12.oga"])
        doc = {"id": "false_61400000000@c.us_CD34", "hasMedia": True, "media": {"mimetype": "application/x-weird"}}
        self.assertEqual(media.stored_file_candidates(doc), ["CD34.false"])

    def test_lottie_sticker(self):
        msg = {
            "id": "false_61400000000@c.us_ST1",
            "hasMedia": True,
            "media": {"mimetype": "image/webp"},  # WAHA's Lottie wrapper rewrites application/was
            "_data": {"Info": {"ID": "ST1"}, "Message": {"stickerMessage": {"mimetype": "application/was"}}},
        }
        self.assertEqual(media.stored_file_candidates(msg), ["ST1.webp", "ST1.zip"])

    def test_group_message_uses_raw_id_not_participant(self):
        msg = {"id": "false_120363000000000000@g.us_3EB0FF_61400000000@c.us", "hasMedia": True,
               "media": {"mimetype": "video/mp4"}}
        self.assertEqual(media.stored_file_candidates(msg), ["3EB0FF.mp4"])

    def test_no_media(self):
        self.assertEqual(media.stored_file_candidates({"id": "false_1@c.us_X", "hasMedia": False}), [])
        self.assertEqual(media.stored_file_candidates({"hasMedia": True, "media": {"mimetype": "image/png"}}), [])

    def test_mimetype_prefix_filter(self):
        self.assertTrue(media.matches_mimetype_prefixes("image/png", None))
        self.assertTrue(media.matches_mimetype_prefixes("image/png", ["video/", "image/"]))
        self.assertFalse(media.matches_mimetype_prefixes("application/pdf", ["image/"]))
        self.assertFalse(media.matches_mimetype_prefixes(None, ["image/"]))


if __name__ == "__main__":
    unittest.main()
