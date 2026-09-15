import json
import os
import stat
import tempfile
import time
import unittest
from unittest import mock

import keyring
import keyring.errors
from keyring.backend import KeyringBackend

from tests.fakes import TEST_KEY, run_cli
from waha_cli import config as cfg
from waha_cli.config import ConfigError, validate_base_url
from waha_cli.timeparse import TimeParseError, parse_time


class MemoryKeyring(KeyringBackend):
    priority = 1

    def __init__(self):
        super().__init__()
        self.store = {}

    def get_password(self, service, username):
        return self.store.get((service, username))

    def set_password(self, service, username, password):
        self.store[(service, username)] = password

    def delete_password(self, service, username):
        if (service, username) not in self.store:
            raise keyring.errors.PasswordDeleteError("not found")
        del self.store[(service, username)]


class LockedKeyring(MemoryKeyring):
    def get_password(self, service, username):
        raise keyring.errors.KeyringLocked("Failed to unlock the collection!")

    set_password = get_password


class KeyringTestCase(unittest.TestCase):
    backend = MemoryKeyring

    def setUp(self):
        # Patch the module functions rather than set_keyring(): no host keyring backend or keyringrc is loaded.
        self.keyring = self.backend()
        patcher = mock.patch.multiple(keyring, get_password=self.keyring.get_password,
                                      set_password=self.keyring.set_password,
                                      delete_password=self.keyring.delete_password)
        patcher.start()
        self.addCleanup(patcher.stop)
        self._tmp = tempfile.TemporaryDirectory()
        self.config_dir = os.path.join(self._tmp.name, "waha-cli")
        # No WAHA_CLI_URL / WAHA_CLI_KEY: resolution goes through the config file and the keyring.
        self.env = {"WAHA_CLI_URL": "", "WAHA_CLI_KEY": "", "WAHA_CLI_CONFIG_DIR": self.config_dir}

    def tearDown(self):
        self._tmp.cleanup()

    def cli(self, *argv, handler=None, stdin="", env=None):
        return run_cli(list(argv), handler, env_extra={**self.env, **(env or {})}, stdin=stdin)

    def ok(self, *argv, **kwargs):
        code, out, err, transport, _ = self.cli(*argv, **kwargs)
        self.assertEqual(code, 0, err)
        return json.loads(out), err, transport


def session_handler():
    def handler(route, path, query):
        return 200, {"name": "default", "status": "WORKING"}
    return handler


class ServerTests(KeyringTestCase):
    def test_add_list_use_remove(self):
        added, _, _ = self.ok("server", "add", "local", "http://127.0.0.1:3001/")
        self.assertEqual(added, {"server": "local", "url": "http://127.0.0.1:3001", "default": True})
        self.ok("server", "add", "other", "http://localhost:3002")
        listed, _, _ = self.ok("server", "list")
        self.assertEqual([(s["server"], s["default"]) for s in listed], [("local", True), ("other", False)])
        self.assertEqual(self.ok("server", "use", "other")[0], {"default": "other"})

        path = os.path.join(self.config_dir, "config.json")
        self.assertEqual(stat.S_IMODE(os.stat(self.config_dir).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

        self.keyring.store[(cfg.SERVICE, "other")] = TEST_KEY
        removed, _, _ = self.ok("server", "remove", "other")
        self.assertEqual(removed, {"removed": "other", "default": "local"})
        self.assertEqual(self.keyring.store, {})

    def test_config_file_holds_no_key(self):
        self.ok("server", "add", "local", "http://127.0.0.1:3001")
        self.ok("auth", "login", handler=session_handler(), stdin=TEST_KEY + "\n")
        with open(os.path.join(self.config_dir, "config.json")) as fh:
            self.assertNotIn(TEST_KEY, fh.read())

    def test_add_validates_url_and_reserved_name(self):
        code, _, err, _, _ = self.cli("server", "add", "lan", "http://192.168.0.86:3001/api")
        self.assertEqual(code, 6, err)
        added, _, _ = self.ok("server", "add", "lan", "http://192.168.0.86:3001")
        self.assertEqual(added["url"], "http://192.168.0.86:3001")
        code, _, err, _, _ = self.cli("server", "add", "env", "http://127.0.0.1:3001")
        self.assertEqual(code, 2, err)

    def test_resolution_order(self):
        env = self.env
        with self.assertRaises(ConfigError):
            cfg.resolve(None, env)
        self.ok("server", "add", "local", "http://127.0.0.1:3001")
        self.ok("server", "add", "other", "http://127.0.0.1:3002")
        self.assertEqual(cfg.resolve(None, env), ("local", "http://127.0.0.1:3001"))
        self.assertEqual(cfg.resolve("other", env), ("other", "http://127.0.0.1:3002"))
        with_url = {**env, "WAHA_CLI_URL": "http://127.0.0.1:3009"}
        self.assertEqual(cfg.resolve(None, with_url), ("env", "http://127.0.0.1:3009"))
        self.assertEqual(cfg.resolve("other", with_url), ("other", "http://127.0.0.1:3002"))
        with self.assertRaises(ConfigError):
            cfg.resolve("missing", env)


class AuthTests(KeyringTestCase):
    def setUp(self):
        super().setUp()
        self.ok("server", "add", "local", "http://127.0.0.1:3001")

    def test_login_verifies_then_stores(self):
        result, err, transport = self.ok("auth", "login", handler=session_handler(), stdin=TEST_KEY + "\n")
        self.assertEqual(result, {"server": "local", "url": "http://127.0.0.1:3001", "session": "default",
                                  "status": "WORKING"})
        self.assertEqual(transport.routes(), ["sessions.get"])
        self.assertEqual(transport.calls[0]["headers"]["X-Api-Key"], TEST_KEY)
        self.assertEqual(self.keyring.store, {(cfg.SERVICE, "local"): TEST_KEY})
        self.assertNotIn(TEST_KEY, json.dumps(result) + err)

    def test_rejected_key_is_not_stored(self):
        code, out, err, _, _ = self.cli("auth", "login", handler=lambda r, p, q: (401, {"message": "Unauthorized"}),
                                        stdin=TEST_KEY + "\n")
        self.assertEqual(code, 4, err)
        self.assertEqual(self.keyring.store, {})
        self.assertNotIn(TEST_KEY, out + err)

    def test_empty_key(self):
        code, _, err, transport, _ = self.cli("auth", "login", stdin="\n")
        self.assertEqual(code, 6, err)
        self.assertEqual(transport.calls, [])

    def test_login_refused_for_env_server(self):
        code, _, err, transport, _ = self.cli("auth", "login", stdin=TEST_KEY + "\n",
                                              env={"WAHA_CLI_URL": "http://127.0.0.1:3001"})
        self.assertEqual(code, 2, err)
        self.assertEqual(transport.calls, [])

    def test_commands_use_the_stored_key(self):
        code, _, err, transport, _ = self.cli("version")
        self.assertEqual(code, 6)
        self.assertIn("auth login", err)
        self.assertEqual(transport.calls, [])

        self.keyring.store[(cfg.SERVICE, "local")] = TEST_KEY
        _, _, transport = self.ok("version", handler=lambda r, p, q: (200, {"version": "x"}))
        self.assertEqual(transport.calls[0]["headers"]["X-Api-Key"], TEST_KEY)

        _, _, transport = self.ok("version", handler=lambda r, p, q: (200, {}), env={"WAHA_CLI_KEY": "override-key"})
        self.assertEqual(transport.calls[0]["headers"]["X-Api-Key"], "override-key")

    def test_status_and_logout(self):
        code, out, _, transport, _ = self.cli("auth", "status")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out), {"server": "local", "url": "http://127.0.0.1:3001", "loggedIn": False})
        self.assertEqual(transport.calls, [])

        self.keyring.store[(cfg.SERVICE, "local")] = TEST_KEY
        status, _, _ = self.ok("auth", "status", handler=session_handler())
        self.assertEqual((status["loggedIn"], status["keySource"], status["status"]), (True, "keyring", "WORKING"))

        self.assertEqual(self.ok("auth", "logout")[0], {"server": "local", "loggedIn": False})
        self.assertEqual(self.keyring.store, {})
        self.ok("auth", "logout")  # idempotent


class MissingBackendKeyring(MemoryKeyring):
    def get_password(self, service, username):
        raise ModuleNotFoundError("No module named 'keyrings'")


class LockedKeyringTests(KeyringTestCase):
    backend = LockedKeyring

    def test_locked_keyring_is_a_config_error(self):
        self.ok("server", "add", "local", "http://127.0.0.1:3001")
        code, out, err, transport, _ = self.cli("messages", "list", "all")
        self.assertEqual(code, 6)
        self.assertIn("KeyringLocked", json.loads(err)["error"]["message"])
        self.assertEqual(transport.calls, [])


class MissingBackendTests(KeyringTestCase):
    backend = MissingBackendKeyring

    def test_missing_backend_is_a_config_error(self):
        self.ok("server", "add", "local", "http://127.0.0.1:3001")
        code, out, err, transport, _ = self.cli("auth", "status")
        self.assertEqual(code, 6, err)
        self.assertIn("ModuleNotFoundError", json.loads(err)["error"]["message"])
        self.assertEqual(transport.calls, [])


class BaseUrlTests(unittest.TestCase):
    def test_bare_http_or_https_origin(self):
        for raw, expected in (
            ("http://127.0.0.1:3001", "http://127.0.0.1:3001"),
            ("http://localhost:3001/", "http://localhost:3001"),
            ("http://[::1]:3001", "http://[::1]:3001"),
            ("http://192.168.0.86:3001", "http://192.168.0.86:3001"),
            ("HTTPS://WAHA.Example.test", "https://waha.example.test"),
            ("https://waha.example.test:8443/", "https://waha.example.test:8443"),
        ):
            with self.subTest(raw):
                self.assertEqual(validate_base_url(raw), expected)
        for bad in ("http://127.0.0.1:3001/api", "http://u:p@127.0.0.1:3001", "http://127.0.0.1:3001?x=1",
                    "http://127.0.0.1:3001#x", "ftp://127.0.0.1:21", "127.0.0.1:3001", "http://", "http://host:99999"):
            with self.subTest(bad):
                with self.assertRaises(ConfigError):
                    validate_base_url(bad)

    def test_config_repr_hides_key(self):
        config = cfg.build_config("http://127.0.0.1:3001", TEST_KEY, {})
        self.assertEqual(config.api_key, TEST_KEY)
        self.assertNotIn(TEST_KEY, repr(config))
        for bad in ("", "a\nb"):
            with self.assertRaises(ConfigError):
                cfg.build_config("http://127.0.0.1:3001", bad, {})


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
