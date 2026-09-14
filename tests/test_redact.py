import unittest

from waha_cli.redact import Redactor, learn_prefixes, local_file_ref

PROD_LIKE = "https://waha-mcp.example.test/f-0123456789abcdef0123456789abcdef"


class CapabilityPrefixTests(unittest.TestCase):
    def setUp(self):
        self.r = Redactor()

    def test_prefix_collapsed_to_local_reference(self):
        url = PROD_LIKE + "/api/files/default/3EB0ABCDEF.jpeg"
        self.assertEqual(self.r.text(url), "files/default/3EB0ABCDEF.jpeg")

    def test_any_structural_prefix(self):
        for url in (
            "http://localhost:3000/api/files/default/X.oga",
            "https://example.org/some/secret/path/api/files/default/X.oga",
            "https://user:pw@host.example:8443/p/api/files/default/X.oga",
            "HTTPS://Host.Example/P/api/files/default/X.oga",
            "//cdn.example/prefix/api/files/default/X.oga",
        ):
            with self.subTest(url):
                self.assertEqual(self.r.text(url), "files/default/X.oga")

    def test_inside_free_text_and_json(self):
        text = f'look: "{PROD_LIKE}/api/files/default/A.pdf", and <{PROD_LIKE}/api/files/default/B.png>'
        out = self.r.text(text)
        self.assertEqual(out, 'look: "files/default/A.pdf", and <files/default/B.png>')

    def test_learned_prefix_scrubbed_elsewhere(self):
        learn_prefixes(self.r, {"media": {"url": "https://h.example.test/secretprefix77/api/files/default/A.jpg"}})
        self.assertEqual(self.r.text("base is https://h.example.test/secretprefix77 ok"),
                         "base is [redacted:capability-prefix] ok")

    def test_bare_capability_segments(self):
        self.assertNotIn("0123456789abcdef", self.r.text(PROD_LIKE + "/something"))
        self.assertNotIn("deadbeefdeadbeef", self.r.text("https://x.example/mcp-deadbeefdeadbeefdeadbeef"))

    def test_deep_structures(self):
        data = {"a": [{"media": {"url": PROD_LIKE + "/api/files/default/Z.mp4"}}], "n": 3, "b": None}
        self.assertEqual(self.r.data(data), {"a": [{"media": {"url": "files/default/Z.mp4"}}], "n": 3, "b": None})

    def test_local_file_ref(self):
        self.assertEqual(local_file_ref(PROD_LIKE + "/api/files/default/Z.mp4"), "files/default/Z.mp4")
        self.assertIsNone(local_file_ref(None))
        self.assertIsNone(local_file_ref("https://example.org/other"))


class SecretTests(unittest.TestCase):
    def test_literal_secret_removed(self):
        r = Redactor(secrets=["key_abcdef123456"])
        self.assertEqual(r.text("bad key key_abcdef123456!"), "bad key [redacted]!")

    def test_sensitive_keys(self):
        r = Redactor()
        data = {
            "password": "p", "Token": "t", "mediaKey": "m", "MessageSecret": "s",
            "hmac": {"key": "h", "algorithm": "sha512"},
            "customHeaders": [{"name": "X-Auth", "value": "v"}],
            "proxy": {"server": "http://u:pw@10.0.0.1:3128"},
            "keep": "visible", "empty": "",
        }
        out = r.data(data)
        self.assertEqual(out["password"], "[redacted]")
        self.assertEqual(out["Token"], "[redacted]")
        self.assertEqual(out["mediaKey"], "[redacted]")
        self.assertEqual(out["MessageSecret"], "[redacted]")
        self.assertEqual(out["hmac"], {"key": "[redacted]", "algorithm": "sha512"})
        self.assertEqual(out["customHeaders"], [{"name": "X-Auth", "value": "[redacted]"}])
        self.assertEqual(out["proxy"]["server"], "http://[redacted]@10.0.0.1:3128")
        self.assertEqual(out["keep"], "visible")
        self.assertEqual(out["empty"], "")


if __name__ == "__main__":
    unittest.main()
