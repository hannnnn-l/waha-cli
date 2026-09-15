import unittest

from waha_cli.redact import Redactor


class SecretTests(unittest.TestCase):
    def test_literal_secret_removed(self):
        r = Redactor(secrets=["key_abcdef123456"])
        self.assertEqual(r.text("bad key key_abcdef123456!"), "bad key [redacted]!")

    def test_urls_kept_except_userinfo(self):
        r = Redactor()
        url = "http://localhost:3000/api/files/default/X.oga"
        self.assertEqual(r.text(url), url)
        self.assertEqual(r.text("https://user:pw@host.example:8443/p"), "https://[redacted]@host.example:8443/p")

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
