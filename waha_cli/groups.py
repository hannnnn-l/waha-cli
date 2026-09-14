"""camelCase view of GOWS group payloads.

GOWS returns whatsmeow's types.GroupInfo as-is (PascalCase, embedded structs
flattened, JIDs as @s.whatsapp.net / @lid strings, Go zero times). This maps it
to the naming the rest of the CLI uses. Unknown keys are camelCased generically,
so fields added by later engine versions still come through.
"""

import re
from datetime import datetime

from .directory import normalize_jid

GROUP_RENAMES = {
    "JID": "id",
    "OwnerJID": "owner",
    "OwnerPN": "ownerPn",
    "GroupCreated": "createdAt",
    "LinkedParentJID": "linkedParent",
    "Participants": "participants",
}
PARTICIPANT_RENAMES = {"JID": "id", "PhoneNumber": "pn", "LID": "lid"}
_JID_KEYS = {"JID", "OwnerJID", "OwnerPN", "NameSetBy", "NameSetByPN", "TopicSetBy", "TopicSetByPN",
             "LinkedParentJID", "PhoneNumber", "LID"}
_TIME_KEYS = {"GroupCreated", "NameSetAt", "TopicSetAt", "Expiration"}
_WORDS = re.compile(r"[A-Z]+(?=[A-Z][a-z]|[0-9]|$)|[A-Z]?[a-z]+|[0-9]+")


def camel(key):
    """'TopicSetByPN' -> 'topicSetByPn', 'IsLocked' -> 'isLocked', 'JID' -> 'jid'."""
    words = _WORDS.findall(key)
    if not words:
        return key
    return words[0].lower() + "".join(w.capitalize() for w in words[1:])


def _time(value):
    """Go time (RFC 3339) -> Unix seconds; the zero time -> None."""
    if not isinstance(value, str) or not value or value.startswith("0001-"):
        return None
    text = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
    # Go trims trailing zeros and may print nanoseconds; Python 3.10 wants exactly 6 digits
    text = re.sub(r"\.(\d+)", lambda m: "." + (m.group(1) + "000000")[:6], text, count=1)
    try:
        return int(datetime.fromisoformat(text).timestamp())
    except ValueError:
        return value


def _value(key, value):
    if key in _JID_KEYS:
        return normalize_jid(value) if value else None
    if key in _TIME_KEYS:
        return _time(value)
    return value


def participant(p):
    if not isinstance(p, dict) or not any(k[:1].isupper() for k in p):
        return p  # already camelCase (participants/v2)
    out = {}
    for key, value in p.items():
        if key == "IsAdmin":
            continue
        if key == "IsSuperAdmin":
            out["role"] = "superadmin" if value else ("admin" if p.get("IsAdmin") else "participant")
            continue
        if key == "AddRequest" and isinstance(value, dict):
            value = {camel(k): _value(k, v) for k, v in value.items()}
        out[PARTICIPANT_RENAMES.get(key, camel(key))] = _value(key, value)
    if "role" not in out and "IsAdmin" in p:
        out["role"] = "admin" if p["IsAdmin"] else "participant"
    return out


def group(g):
    if not isinstance(g, dict):
        return g
    out = {}
    for key, value in g.items():
        if key == "Participants" and isinstance(value, list):
            value = [participant(p) for p in value]
        out[GROUP_RENAMES.get(key, camel(key) if key[:1].isupper() else key)] = _value(key, value)
    return out


def groups(data):
    return [group(g) for g in data] if isinstance(data, list) else group(data)


def participants(data):
    return [participant(p) for p in data] if isinstance(data, list) else data
