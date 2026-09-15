"""Attachment details from a GOWS message payload."""

FILES_MARKER = "/api/files/"


def files_path(url):
    """'<any origin>/api/files/default/X.jpg' -> 'default/X.jpg' (None if not a WAHA files URL)."""
    if isinstance(url, str) and FILES_MARKER in url:
        return url.split(FILES_MARKER, 1)[1]
    return None


def chat_id_from_message_id(message_id):
    parts = message_id.split("_") if isinstance(message_id, str) else []
    if len(parts) in (3, 4) and "@" in parts[1]:
        return parts[1]
    return None


MEDIA_KINDS = ("documentMessage", "imageMessage", "videoMessage", "audioMessage", "ptvMessage", "stickerMessage")


def media_content(message, _depth=0):
    """The engine payload's media content dict (documentMessage, imageMessage, ...), or None.

    Like WAHA's extractMediaContent(): looks through wrappers that nest another
    message (ephemeralMessage, viewOnceMessageV2, documentWithCaptionMessage, ...).
    """
    if _depth == 0:
        data = message.get("_data") if isinstance(message, dict) else None
        content = data.get("Message") if isinstance(data, dict) else None
    else:
        content = message
    if not isinstance(content, dict) or _depth > 4:
        return None
    for kind in MEDIA_KINDS:
        if isinstance(content.get(kind), dict):
            return content[kind]
    for value in content.values():
        inner = value.get("message") if isinstance(value, dict) else None
        found = media_content(inner, _depth + 1) if isinstance(inner, dict) else None
        if found is not None:
            return found
    return None


def media_info(message):
    """filename and size (fileLength) from the engine payload, when present."""
    content = media_content(message) or {}
    info = {}
    filename = content.get("fileName")
    if isinstance(filename, str) and filename:
        info["filename"] = filename
    size = content.get("fileLength")
    if isinstance(size, str) and size.isdigit():
        size = int(size)
    if isinstance(size, int) and not isinstance(size, bool):
        info["size"] = size
    return info
