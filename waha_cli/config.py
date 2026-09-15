"""Servers, keys and tuning settings.

Modelled on the erp CLI. A config file lists named WAHA servers (name -> URL, plus the
default); it holds no secrets. Each server's API key lives in the OS keyring through the
`keyring` library, under service "waha-cli" with the server name as the account.
Environment overrides for scripts: WAHA_CLI_URL (+ WAHA_CLI_KEY) defines an ad-hoc server
used when --server is not given; WAHA_CLI_KEY alone overrides the keyring for the resolved
server; WAHA_CLI_CONFIG_DIR relocates the config directory.
"""

import json
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import keyring
import keyring.errors

SERVICE = "waha-cli"
ENV_SERVER = "env"
DEFAULT_SESSION = "default"
DEFAULT_MIN_INTERVAL = 0.25  # seconds between any two requests
# Per-request socket timeout. A message page returns only after WAHA has fetched every missing
# attachment on it, each bounded by WAHA's own 10-minute DownloadMedia deadline.
DEFAULT_TIMEOUT = 600.0
DEFAULT_PAGE_SIZE = 1000  # items per request when a listing is paged (allowlist maximum)

class ConfigError(Exception):
    pass


def validate_base_url(raw):
    """Accept a bare http(s) origin (any host, optional port); return it normalised."""
    try:
        parts = urlsplit(raw.strip())
        port = parts.port
    except ValueError:
        raise ConfigError("base URL is not a valid URL") from None
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if (
        scheme not in ("http", "https")
        or not host
        or parts.username is not None
        or parts.password is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        raise ConfigError("base URL must be a bare http(s) origin, e.g. http://127.0.0.1:3001 or https://waha.example.com")
    netloc = f"[{host}]" if ":" in host else host
    return f"{scheme}://{netloc}" + (f":{port}" if port is not None else "")


# ------------------------------------------------------------------ config file
def config_dir(env):
    return Path(env.get("WAHA_CLI_CONFIG_DIR") or "~/.config/waha-cli").expanduser()


def load(env):
    path = config_dir(env) / "config.json"
    if not path.exists():
        return {"default": None, "servers": {}}
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise ConfigError(f"cannot read {path}: {type(exc).__name__}") from None


def save(env, config):
    directory = config_dir(env)
    directory.mkdir(parents=True, exist_ok=True)
    directory.chmod(0o700)
    path = directory / "config.json"
    path.write_text(json.dumps(config, indent=2) + "\n")
    path.chmod(0o600)


def resolve(server, env):
    """Return (server name, url): the named server, else WAHA_CLI_URL, else the configured default."""
    if not server and env.get("WAHA_CLI_URL"):
        return ENV_SERVER, validate_base_url(env["WAHA_CLI_URL"])
    config = load(env)
    name = server or config.get("default")
    if not name:
        raise ConfigError("no server configured; run `waha-cli server add <name> <url>`")
    entry = config["servers"].get(name)
    if not entry:
        raise ConfigError(f"unknown server {name!r}; run `waha-cli server list`")
    return name, validate_base_url(entry["url"])


# ------------------------------------------------------------------ keyring
def _keyring_call(func, *args):
    try:
        return func(*args)
    except keyring.errors.PasswordDeleteError:
        raise
    except (keyring.errors.KeyringError, ImportError) as exc:
        # ImportError: keyringrc.cfg names a backend (e.g. keyrings.alt) that isn't installed with this tool.
        raise ConfigError(f"keyring unavailable ({type(exc).__name__}: {exc}); see README 'Keys'") from None


def get_key(server, env):
    if key := env.get("WAHA_CLI_KEY"):
        return key
    if server == ENV_SERVER:
        return None
    return _keyring_call(keyring.get_password, SERVICE, server)


def set_key(server, key):
    _keyring_call(keyring.set_password, SERVICE, server, key)


def delete_key(server):
    try:
        _keyring_call(keyring.delete_password, SERVICE, server)
    except keyring.errors.PasswordDeleteError:
        pass


def check_key(key):
    if not key:
        raise ConfigError("empty API key")
    if any(c in key for c in "\r\n\0"):
        raise ConfigError("API key contains control characters")
    return key


# ------------------------------------------------------------------ runtime settings
def _float_env(env, name, default, minimum):
    raw = env.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a number of seconds") from None
    return max(value, minimum)


def _int_env(env, name, default, lo, hi):
    raw = env.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be an integer") from None
    if not lo <= value <= hi:
        raise ConfigError(f"{name} must be between {lo} and {hi}")
    return value


@dataclass
class Config:
    base_url: str
    session: str
    min_interval: float
    timeout: float
    _key: str = field(repr=False, default="")
    page_size: int = DEFAULT_PAGE_SIZE

    @property
    def api_key(self):
        return self._key


def build_config(url, key, env):
    """Runtime config for one server and key.

    Tuning overrides:
      WAHA_CLI_SESSION        session name (default "default")
      WAHA_CLI_MIN_INTERVAL   seconds between requests (default 0.25, min 0.1)
      WAHA_CLI_TIMEOUT        per-request timeout seconds (default 600)
      WAHA_CLI_PAGE_SIZE      items per request when paging (default and max 1000)
    """
    return Config(
        base_url=url,
        session=env.get("WAHA_CLI_SESSION") or DEFAULT_SESSION,
        min_interval=_float_env(env, "WAHA_CLI_MIN_INTERVAL", DEFAULT_MIN_INTERVAL, 0.1),
        timeout=_float_env(env, "WAHA_CLI_TIMEOUT", DEFAULT_TIMEOUT, 5.0),
        page_size=_int_env(env, "WAHA_CLI_PAGE_SIZE", DEFAULT_PAGE_SIZE, 1, DEFAULT_PAGE_SIZE),
        _key=check_key(key),
    )
