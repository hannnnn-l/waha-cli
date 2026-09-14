import os
import tempfile
import time
import unittest

from waha_cli.config import ConfigError, load_config, read_key_from_env_file, validate_base_url
from waha_cli.timeparse import TimeParseError, parse_time

ENV_TEXT = """\
# WAHA stack
WAHA_API_KEY=admin-key-must-never-be-used
WAHA_BASE_URL=https://waha-mcp.example.test/f-0123456789abcdef0123456789abcdef
WAHA_MCP_READONLY_KEY_OLD=not-this-one
export WAHA_MCP_READONLY_KEY="readonly-key-value"
WAHA_DASHBOARD_PASSWORD=dashboard-secret
"""


class EnvFileTests(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp()
        with os.fdopen(fd, "w") as fh:
            fh.write(ENV_TEXT)

    def tearDown(self):
        os.unlink(self.path)

    def test_reads_only_the_readonly_key(self):
        self.assertEqual(read_key_from_env_file(self.path), "readonly-key-value")

    def test_config_holds_nothing_else(self):
        config = load_config({"WAHA_CLI_ENV_FILE": self.path})
        self.assertEqual(config.api_key, "readonly-key-value")
        dump = repr(config) + repr(vars(config))
        for other in ("admin-key-must-never-be-used", "dashboard-secret", "f-0123456789abcdef"):
            self.assertNotIn(other, dump)
        self.assertNotIn("readonly-key-value", repr(config))

    def test_env_override_and_admin_key_ignored(self):
        config = load_config({"WAHA_CLI_ENV_FILE": self.path, "WAHA_MCP_READONLY_KEY": "from-env"})
        self.assertEqual(config.api_key, "from-env")
        with self.assertRaises(ConfigError):
            load_config({"WAHA_CLI_ENV_FILE": "/nonexistent/.env", "WAHA_API_KEY": "admin"})

    def test_value_forms(self):
        for line, expected in (
            ("WAHA_MCP_READONLY_KEY=plain", "plain"),
            ("WAHA_MCP_READONLY_KEY = spaced  # comment", "spaced"),
            ("WAHA_MCP_READONLY_KEY='single#quoted'", "single#quoted"),
            ("  export WAHA_MCP_READONLY_KEY=exported", "exported"),
            ("WAHA_MCP_READONLY_KEY=", None),
            ("#WAHA_MCP_READONLY_KEY=commented", None),
        ):
            with self.subTest(line):
                with open(self.path, "w") as fh:
                    fh.write(line + "\n")
                self.assertEqual(read_key_from_env_file(self.path), expected)

    def test_missing_file_error_has_no_secret(self):
        with self.assertRaises(ConfigError) as ctx:
            load_config({"WAHA_CLI_ENV_FILE": "/nonexistent/.env"})
        self.assertNotIn("readonly-key-value", str(ctx.exception))


class BaseUrlTests(unittest.TestCase):
    def test_loopback_only(self):
        self.assertEqual(validate_base_url("http://127.0.0.1:3001"), "http://127.0.0.1:3001")
        self.assertEqual(validate_base_url("http://localhost:3001/"), "http://localhost:3001")
        self.assertEqual(validate_base_url("http://[::1]:3001"), "http://[::1]:3001")
        for bad in ("http://192.168.0.86:3001", "https://127.0.0.1:3001", "http://127.0.0.1",
                    "http://127.0.0.1:3001/api", "http://u:p@127.0.0.1:3001", "http://127.0.0.1:3001?x=1",
                    "http://127.0.0.2.example:3001", "ftp://127.0.0.1:21"):
            with self.subTest(bad):
                with self.assertRaises(ConfigError):
                    validate_base_url(bad)


class TimeParseTests(unittest.TestCase):
    def test_forms(self):
        now = 1_757_900_000
        self.assertEqual(parse_time("1757000000"), 1757000000)
        self.assertEqual(parse_time("7d", now=now), now - 7 * 86400)
        self.assertEqual(parse_time("36h", now=now), now - 36 * 3600)
        self.assertEqual(parse_time("90m", now=now), now - 5400)
        self.assertEqual(parse_time("2w", now=now), now - 14 * 86400)
        self.assertEqual(parse_time("2026-09-01T00:00:00Z"), 1788220800)
        self.assertEqual(parse_time("2026-09-01T10:00:00+10:00"), 1788220800)
        local = parse_time("2026-09-01")
        self.assertEqual(local, int(time.mktime((2026, 9, 1, 0, 0, 0, 0, 0, -1))))
        for bad in ("yesterday", "7 days", "-5d", "2026-13-01", ""):
            with self.subTest(bad):
                with self.assertRaises(TimeParseError):
                    parse_time(bad)


if __name__ == "__main__":
    unittest.main()
