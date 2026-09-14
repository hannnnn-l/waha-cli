"""Client-side guard: the only requests this tool can put on the wire.

A request passes only if it is a GET, goes to the configured loopback origin,
matches exactly one route below segment by segment (each parameter validated),
and carries only that route's query parameters, each with a valid value.
Anything else raises GuardError before any network access.

Routes were checked against WAHA 2026.8.2 (/tmp/waha-openapi.json, the source
clone at that tag) and the GOWS engine it pins (devlikeapro/gows-plus v1.0.46).
All of them are `Action.Read`/`Action.List`/server `Retrieve` in WAHA's CASL
policies and read from WAHA's own store, with these WAHA-internal notes:
  * chats / groups reads go through GOWS's group cache, which refreshes the
    joined-groups list from WhatsApp at most once per 24 h when stale.
  * message reads with downloadMedia=true (single-message route only) make
    WAHA fetch a missing attachment from WhatsApp's CDN. Han allows this.

Deliberately NOT allowlisted:
  /api/{s}/auth/*, /api/screenshot           pairing, QR, passkey, screenshot
  POST/PUT/DELETE anything; /api/sessions/{s}/start|stop|restart|logout
  GET /api/sendText, /api/checkNumberStatus  legacy GETs that send / look up live
  GET /api/messages                          legacy duplicate of chat messages
  /api/{s}/presence[/{chatId}]               GET per chat subscribes on WhatsApp
  /api/{s}/chats/overview                    fetches profile pictures from WhatsApp
  /api/{s}/chats/{id}/picture, /api/{s}/groups/{id}/picture,
  /api/contacts/profile-picture, /api/{s}/profile   live picture fetches
  /api/contacts/check-exists, /api/contacts/about    live WhatsApp lookups
  /api/sessions/{s}/capping, /timelock       live fetches (@Activity); cached
                                             values are in /api/sessions/{s}/me
  /api/{s}/lids/{lid}, /api/{s}/lids/pn/{pn} fall back to a live usync query
  /api/{s}/groups/join-info, /{id}/invite-code, /{id}/participants/join-requests
  /api/{s}/groups/{id}/settings/security/*   redundant with group info
  /api/{s}/channels/*                        newsletter lookups hit WhatsApp
  /api/{s}/new-message-id, /api/{s}/status/new-message-id
  /api/keys, /api/apps*, /api/server/environment, /api/server/debug/*,
  /api/server/stop, /health, /ping, /mcp, /api/version (deprecated duplicate)
  ?expand=apps on sessions                    app configs are not needed
"""

import re
from dataclasses import dataclass, field
from typing import Callable, Dict, FrozenSet, Optional, Tuple
from urllib.parse import parse_qsl, unquote, urlsplit


class GuardError(Exception):
    def __init__(self, message):
        super().__init__(f"refused by read-only allowlist: {message}")


# A session parameter equal to one of these could alias a different controller.
RESERVED_SESSION_NAMES = frozenset(
    {
        "sessions", "server", "contacts", "files", "keys", "apps", "version", "screenshot",
        "sendText", "messages", "checkNumberStatus", "auth", "chats", "groups", "health",
        "ping", "mcp", "dashboard", "labels", "lids", "presence", "profile", "channels",
        "status", "media", "events", "calls", "webhooks", "reply", "reaction", "star",
    }
)

_JID_SERVER = r"(?:c\.us|g\.us|lid|s\.whatsapp\.net|newsletter|broadcast)"
_JID = r"[A-Za-z0-9._:-]{1,128}@" + _JID_SERVER
_RAW_MESSAGE_ID = r"[A-Za-z0-9-]{1,128}"

_SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_CHAT_ID_RE = re.compile(r"^" + _JID + r"$")
_SERIALIZED_ID_RE = re.compile(r"^(?:true|false)_" + _JID + r"_" + _RAW_MESSAGE_ID + r"(?:_" + _JID + r")?$")
_RAW_ID_RE = re.compile(r"^" + _RAW_MESSAGE_ID + r"$")
_GROUP_ID_RE = re.compile(r"^[0-9-]{1,64}@g\.us$")
_PHONE_RE = re.compile(r"^[0-9]{5,20}$")
_LABEL_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_FILE_RE = re.compile(r"^[A-Za-z0-9-]{1,128}\.[A-Za-z0-9_-]{1,32}$")
_MIMETYPE_PREFIX_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+/-]{0,99}$")
_INT_RE = re.compile(r"^[0-9]{1,12}$")


def is_session(v):
    return bool(_SESSION_RE.match(v)) and v not in RESERVED_SESSION_NAMES


def is_chat_id(v):
    return bool(_CHAT_ID_RE.match(v))


def is_message_id(v):
    return bool(_SERIALIZED_ID_RE.match(v) or _RAW_ID_RE.match(v))


SEGMENT: Dict[str, Callable[[str], bool]] = {
    "session": is_session,
    "chatId": is_chat_id,
    "chatIdOrAll": lambda v: v == "all" or is_chat_id(v),
    "messageId": is_message_id,
    "groupId": lambda v: bool(_GROUP_ID_RE.match(v)),
    "contactId": lambda v: is_chat_id(v) or bool(_PHONE_RE.match(v)),
    # "chats" would make /labels/chats/chats ambiguous with labels.forChat
    "labelId": lambda v: bool(_LABEL_ID_RE.match(v)) and v != "chats",
    "file": lambda v: bool(_FILE_RE.match(v)),
}


def q_int(lo, hi):
    return lambda v: bool(_INT_RE.match(v)) and lo <= int(v) <= hi


def q_one_of(*values):
    allowed = frozenset(values)
    return lambda v: v in allowed


def q_mimetype_prefixes(v):
    items = v.split(",")
    return 0 < len(items) <= 20 and all(_MIMETYPE_PREFIX_RE.match(i) for i in items)


Q_BOOL = q_one_of("true", "false")
Q_ORDER = q_one_of("asc", "desc")
PAGE = {"limit": q_int(1, 1000), "offset": q_int(0, 10_000_000)}
MAX_TIMESTAMP = 99_999_999_999


@dataclass(frozen=True)
class Route:
    id: str
    path: Tuple[str, ...]  # literal segments, or ":name" validated by SEGMENT[name]
    query: Dict[str, Callable[[str], bool]] = field(default_factory=dict)
    # parameter -> allowed values; the parameter MUST be present with one of them
    required: Dict[str, FrozenSet[str]] = field(default_factory=dict)
    binary: bool = False
    # True when a request on this route may make WAHA fetch from WhatsApp's CDN
    may_fetch_media: Callable[[Dict[str, str]], bool] = field(default=lambda q: False)


ROUTES: Tuple[Route, ...] = (
    Route("server.version", ("api", "server", "version")),
    Route("server.status", ("api", "server", "status")),
    Route("sessions.list", ("api", "sessions"), {"all": Q_BOOL}),
    Route("sessions.get", ("api", "sessions", ":session")),
    Route("sessions.me", ("api", "sessions", ":session", "me")),
    Route(
        "chats.list",
        ("api", ":session", "chats"),
        {**PAGE, "sortBy": q_one_of("conversationTimestamp", "id", "name"), "sortOrder": Q_ORDER, "merge": Q_BOOL},
    ),
    # Listing never asks WAHA to download: WAHA would fetch every missing file
    # in parallel. Media for listings is fetched one message at a time instead.
    Route(
        "chats.messages",
        ("api", ":session", "chats", ":chatIdOrAll", "messages"),
        {
            **PAGE,
            "sortBy": q_one_of("timestamp", "messageTimestamp"),
            "sortOrder": Q_ORDER,
            "merge": Q_BOOL,
            "downloadMedia": q_one_of("false"),
            "filter.timestamp.gte": q_int(0, MAX_TIMESTAMP),
            "filter.timestamp.lte": q_int(0, MAX_TIMESTAMP),
            "filter.fromMe": Q_BOOL,
            "filter.ack": q_one_of("ERROR", "PENDING", "SERVER", "DEVICE", "READ", "PLAYED"),
        },
        required={"downloadMedia": frozenset({"false"}), "limit": frozenset()},
    ),
    Route(
        "chats.message",
        ("api", ":session", "chats", ":chatId", "messages", ":messageId"),
        {"downloadMedia": Q_BOOL, "downloadMediaMimetypes": q_mimetype_prefixes, "merge": Q_BOOL},
        required={"downloadMedia": frozenset({"true", "false"})},
        may_fetch_media=lambda q: q.get("downloadMedia") == "true",
    ),
    Route(
        "contacts.list",
        ("api", "contacts", "all"),
        {"session": is_session, **PAGE, "sortBy": q_one_of("id", "name"), "sortOrder": Q_ORDER},
        required={"session": frozenset()},
    ),
    Route("contacts.get", ("api", ":session", "contacts", ":contactId")),
    Route(
        "groups.list",
        ("api", ":session", "groups"),
        {**PAGE, "sortBy": q_one_of("id", "subject"), "sortOrder": Q_ORDER, "exclude": q_one_of("participants")},
    ),
    Route("groups.count", ("api", ":session", "groups", "count")),
    Route("groups.get", ("api", ":session", "groups", ":groupId")),
    Route("groups.participants", ("api", ":session", "groups", ":groupId", "participants", "v2")),
    Route("labels.list", ("api", ":session", "labels")),
    Route("labels.forChat", ("api", ":session", "labels", "chats", ":chatId")),
    Route("labels.chats", ("api", ":session", "labels", ":labelId", "chats")),
    Route("lids.list", ("api", ":session", "lids"), dict(PAGE)),
    Route("lids.count", ("api", ":session", "lids", "count")),
    # Serves files WAHA already stored; never triggers a WhatsApp download.
    Route("files.get", ("api", "files", ":session", ":file"), binary=True),
)


@dataclass(frozen=True)
class CheckedRequest:
    route: Route
    params: Dict[str, str]
    query: Dict[str, str]
    host: str
    port: int
    target: str  # path?query exactly as it goes on the wire


def _decode_segment(raw):
    if raw in ("", ".", ".."):
        raise GuardError("empty or dot path segment")
    if not re.match(r"^[A-Za-z0-9._~@:%+-]+$", raw):
        raise GuardError("illegal characters in path segment")
    value = unquote(raw, errors="strict")
    if value in (".", "..") or re.search(r"[/\\\x00-\x1f\x7f%]", value):
        raise GuardError("illegal path segment")
    return value


def _match(route, segments):
    if len(route.path) != len(segments):
        return None
    params = {}
    for spec, seg in zip(route.path, segments):
        if spec.startswith(":"):
            name = spec[1:]
            if not SEGMENT[name](seg):
                return None
            params[name] = seg
        elif spec != seg:
            return None
    return params


def _origin(url):
    parts = urlsplit(url)
    return parts.scheme, (parts.hostname or "").lower(), parts.port


def check_request(method, url, base_url):
    """Raise GuardError unless (method, url) is an allowlisted read. No I/O."""
    if method != "GET":
        raise GuardError(f"method {method!r} (only GET is permitted)")
    if not isinstance(url, str) or any(c in url for c in "\r\n\t\0 "):
        raise GuardError("malformed URL")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise GuardError("invalid URL") from None
    if parts.username is not None or parts.password is not None or parts.fragment or "#" in url:
        raise GuardError("credentials or fragment in URL")
    if (parts.scheme, (parts.hostname or "").lower(), port) != _origin(base_url):
        raise GuardError("origin is not the configured WAHA loopback origin")
    path = parts.path
    if not path.startswith("/") or path.endswith("/") or "//" in path:
        raise GuardError("malformed path")
    segments = [_decode_segment(s) for s in path[1:].split("/")]

    route = params = None
    for candidate in ROUTES:
        params = _match(candidate, segments)
        if params is not None:
            route = candidate
            break
    if route is None:
        raise GuardError(f"path not on allowlist: {path}")

    query = {}
    if parts.query:
        try:
            pairs = parse_qsl(parts.query, keep_blank_values=True, strict_parsing=True, errors="strict")
        except (ValueError, UnicodeDecodeError):
            raise GuardError(f"malformed query on {route.id}") from None
        for key, value in pairs:
            if key in query:
                raise GuardError(f"duplicate query parameter {key!r} on {route.id}")
            validate = route.query.get(key)
            if validate is None:
                raise GuardError(f"query parameter {key!r} not allowed on {route.id}")
            if not validate(value):
                raise GuardError(f"invalid value for query parameter {key!r} on {route.id}")
            query[key] = value
    for key, allowed in route.required.items():
        if key not in query:
            raise GuardError(f"{route.id} requires query parameter {key!r}")
        if allowed and query[key] not in allowed:
            raise GuardError(f"{route.id} requires {key} in {sorted(allowed)}")

    target = path + ("?" + parts.query if parts.query else "")
    return CheckedRequest(route, params, query, parts.hostname, port, target)


def describe():
    """Machine-readable dump of the allowlist."""
    out = []
    for r in ROUTES:
        out.append(
            {
                "id": r.id,
                "method": "GET",
                "path": "/" + "/".join("{" + s[1:] + "}" if s.startswith(":") else s for s in r.path),
                "query": sorted(r.query),
                "required": {k: sorted(v) if v else "<present>" for k, v in r.required.items()},
                "binary": r.binary,
            }
        )
    return out


def find_route(route_id) -> Optional[Route]:
    return next((r for r in ROUTES if r.id == route_id), None)
