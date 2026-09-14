"""Runtime configuration.

The only credential this tool uses is WAHA's read-only app key. It comes from
the WAHA_MCP_READONLY_KEY environment variable if set, otherwise from the one
WAHA_MCP_READONLY_KEY= line of WAHA's .env file. Every other line of that file
is skipped without its value being parsed or kept. The admin WAHA_API_KEY is
never consulted, and neither is WAHA_BASE_URL (capability prefixes are
detected structurally, see redact.py).
"""

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

KEY_NAME = "WAHA_MCP_READONLY_KEY"
DEFAULT_ENV_FILE = Path.home() / "Code" / "waha" / ".env"
DEFAULT_BASE_URL = "http://127.0.0.1:3001"
DEFAULT_SESSION = "default"
DEFAULT_MIN_INTERVAL = 0.25  # seconds between any two requests
# Per-request socket timeout. A message page returns only after WAHA has fetched every missing
# attachment on it, each bounded by WAHA's own 10-minute DownloadMedia deadline.
DEFAULT_TIMEOUT = 600.0
DEFAULT_PAGE_SIZE = 1000  # items per request when a listing is paged (allowlist maximum)

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

_KEY_LINE = re.compile(r"^\s*(?:export\s+)?" + KEY_NAME + r"\s*=(.*)$")


class ConfigError(Exception):
    pass


def _unquote(raw):
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    # Unquoted values may carry an inline " # comment".
    return re.split(r"\s+#", value, maxsplit=1)[0].strip()


def read_key_from_env_file(path):
    """Return the WAHA_MCP_READONLY_KEY value from `path`, or None.

    Lines are matched on the variable name before anything else is looked at;
    non-matching lines are dropped immediately.
    """
    found = None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                match = _KEY_LINE.match(line.rstrip("\r\n"))
                if match:
                    found = _unquote(match.group(1))  # last assignment wins, as in dotenv
    except OSError as exc:
        raise ConfigError(f"cannot read env file {path}: {exc.strerror or type(exc).__name__}") from None
    return found or None


def validate_base_url(raw):
    """Accept only a bare http:// loopback origin; return it normalised."""
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        raise ConfigError("base URL is not a valid URL") from None
    host = (parts.hostname or "").lower()
    if (
        parts.scheme != "http"
        or host not in LOOPBACK_HOSTS
        or parts.username is not None
        or parts.password is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
        or port is None
    ):
        raise ConfigError("base URL must be a bare http loopback origin with a port, e.g. http://127.0.0.1:3001")
    netloc = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    return f"http://{netloc}"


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
    env_file: Path
    min_interval: float
    timeout: float
    _key: str = field(repr=False, default="")
    page_size: int = DEFAULT_PAGE_SIZE

    @property
    def api_key(self):
        return self._key


def load_config(env=None, require_key=True):
    """Build the runtime config.

    Environment overrides:
      WAHA_MCP_READONLY_KEY   read-only key (skips the .env file)
      WAHA_CLI_ENV_FILE       path of WAHA's .env (default ~/Code/waha/.env)
      WAHA_CLI_BASE_URL       loopback origin (default http://127.0.0.1:3001)
      WAHA_CLI_SESSION        session name (default "default")
      WAHA_CLI_MIN_INTERVAL   seconds between requests (default 0.25, min 0.1)
      WAHA_CLI_TIMEOUT        per-request timeout seconds (default 600)
      WAHA_CLI_PAGE_SIZE      items per request when paging (default and max 1000)
    """
    env = os.environ if env is None else env
    env_file = Path(env.get("WAHA_CLI_ENV_FILE") or DEFAULT_ENV_FILE)
    key = env.get(KEY_NAME) or ""
    if not key and require_key:
        key = read_key_from_env_file(env_file) or ""
        if not key:
            raise ConfigError(f"{KEY_NAME} not set in the environment or in {env_file}")
    if key and any(c in key for c in "\r\n\0"):
        raise ConfigError(f"{KEY_NAME} contains control characters")
    return Config(
        base_url=validate_base_url(env.get("WAHA_CLI_BASE_URL") or DEFAULT_BASE_URL),
        session=env.get("WAHA_CLI_SESSION") or DEFAULT_SESSION,
        env_file=env_file,
        min_interval=_float_env(env, "WAHA_CLI_MIN_INTERVAL", DEFAULT_MIN_INTERVAL, 0.1),
        timeout=_float_env(env, "WAHA_CLI_TIMEOUT", DEFAULT_TIMEOUT, 5.0),
        page_size=_int_env(env, "WAHA_CLI_PAGE_SIZE", DEFAULT_PAGE_SIZE, 1, DEFAULT_PAGE_SIZE),
        _key=key,
    )
