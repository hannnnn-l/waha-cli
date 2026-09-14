"""JSON (default) and human-readable rendering. Callers redact before rendering."""

import json
from datetime import datetime


def to_json(data):
    return json.dumps(data, ensure_ascii=False, indent=2)


def _ts(value):
    try:
        return datetime.fromtimestamp(int(value)).astimezone().strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        return "-"


def _one_line(text, width):
    s = " ".join(str(text).split())
    return s if len(s) <= width else s[: width - 1] + "…"


def _size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def _message_line(m):
    media = m.get("media") or {}
    parts = [_ts(m.get("timestamp"))]
    if "chatId" in m:  # names were resolved: show the chat, then the sender
        parts.append(f"[{m.get('chatName') or m.get('chatPhone') or m.get('chatId') or '?'}]")
        sender = m.get("fromName") or m.get("fromPhone")
    else:
        sender = "me" if m.get("fromMe") else None
    parts.append(sender or m.get("participant") or m.get("from") or "?")
    if m.get("hasMedia"):
        tag = media.get("mimetype") or "media"
        if media.get("filename"):
            tag += f' "{_one_line(media["filename"], 60)}"'
        if isinstance(media.get("size"), int):
            tag += " " + _size(media["size"])
        if media.get("url"):
            tag += " " + media["url"]
        elif media.get("file"):
            tag += " " + media["file"]
        if media.get("fetch"):
            tag += f" ({media['fetch']})"
        save = media.get("save")
        if isinstance(save, dict):
            tag += f" -> {save['path']}" if save.get("status") == "saved" else f" (save: {save.get('status')})"
        parts.append(f"[{tag}]")
    body = m.get("body")
    if body:
        parts.append(_one_line(body, 160))
    return "  ".join(parts) + f"\n    id={m.get('id')}"


def human_messages(data):
    items = data if isinstance(data, list) else [data]
    return "\n".join(_message_line(m) for m in items if isinstance(m, dict)) or "(no messages)"


def human_chats(data):
    lines = []
    for c in data or []:
        lines.append(f"{_ts(c.get('conversationTimestamp'))}  {c.get('id')}  {c.get('name') or ''}".rstrip())
    return "\n".join(lines) or "(no chats)"


def human_groups(data):
    rows = []
    for g in data:
        if not isinstance(g, dict):
            continue
        members = g.get("participants", g.get("Participants"))
        count = g.get("participantCount", g.get("ParticipantCount"))
        rows.append({"id": g.get("id") or g.get("JID"), "name": g.get("name") or g.get("Name"),
                     "participants": len(members) if isinstance(members, list) else count})
    return human_table(rows, ["id", "name", "participants"])


def human_table(data, columns):
    rows = data if isinstance(data, list) else [data]
    lines = []
    for row in rows:
        if isinstance(row, dict):
            lines.append("  ".join(_one_line(row.get(c, ""), 80) if row.get(c) is not None else "-" for c in columns))
    return "\n".join(lines) or "(none)"


def human_generic(data, indent=0):
    pad = "  " * indent
    if isinstance(data, dict):
        out = []
        for k, v in data.items():
            if isinstance(v, (dict, list)) and v:
                out.append(f"{pad}{k}:")
                out.append(human_generic(v, indent + 1))
            else:
                out.append(f"{pad}{k}: {v if v not in (None, '') else '-'}")
        return "\n".join(out)
    if isinstance(data, list):
        out = []
        for item in data:
            if isinstance(item, (dict, list)):
                out.append(f"{pad}-")
                out.append(human_generic(item, indent + 1))
            else:
                out.append(f"{pad}- {item}")
        return "\n".join(out) or f"{pad}(empty)"
    return f"{pad}{data}"
