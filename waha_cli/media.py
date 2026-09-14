"""How WAHA 2026.8.2 (GOWS engine, local media storage) names stored files.

  MediaLocalStorage.getKey()  = `${session}/${message.id}.${file.extension}`
  message.id                  = GOWSEngineMediaProcessor.getMessageId() = Info.ID,
                                the raw WhatsApp id; the API's serialized id is
                                `${IsFromMe}_${chat}_${Info.ID}[_${participant}]`
  file.extension              = MediaManager ext(mimetype): mime-types 2.1.35
                                extension() (first mime-db 1.52.0 extension,
                                `false` when unknown), with application/was -> zip
  mimetype                    = LottieMediaProcessorWrapper.getMimetype(): the
                                message's mimetype, except Lottie stickers
                                (application/was) which are converted and stored
                                as image/webp -> `.webp`; if conversion failed
                                the original archive is saved as `.zip`.
"""

import json
import re
from importlib import resources

LOTTIE_MIMETYPE = "application/was"

_EXTRACT_TYPE = re.compile(r"^\s*([^;\s]*)(?:;|\s|$)")
_RAW_ID = re.compile(r"^[A-Za-z0-9-]{1,128}$")


def _load_table():
    with resources.files("waha_cli").joinpath("data/mime_extensions.json").open("r", encoding="utf-8") as fh:
        return json.load(fh)


_TABLE = _load_table()
EXTENSIONS = _TABLE["map"]
TABLE_SOURCE = _TABLE["generatedFrom"]


def mime_types_extension(mimetype):
    """Port of mime-types 2.1.35 extension(): str or False."""
    if not mimetype or not isinstance(mimetype, str):
        return False
    match = _EXTRACT_TYPE.match(mimetype)
    ext = match and EXTENSIONS.get(match.group(1).lower())
    return ext or False


def waha_extension(mimetype):
    """MediaManager ext() as it ends up in a file name (JS template string)."""
    ext = mime_types_extension(mimetype)
    if mimetype == LOTTIE_MIMETYPE and not ext:
        return "zip"
    return "false" if ext is False else ext


def raw_message_id(message_or_id):
    """Info.ID for a WAHA message dict or a serialized/raw message id string."""
    if isinstance(message_or_id, dict):
        info = (message_or_id.get("_data") or {}).get("Info") or {}
        if isinstance(info.get("ID"), str) and _RAW_ID.match(info["ID"]):
            return info["ID"]
        message_or_id = message_or_id.get("id")
    if not isinstance(message_or_id, str):
        return None
    if "_" not in message_or_id:  # WAHA parseMessageIdSerialized(soft=true)
        return message_or_id if _RAW_ID.match(message_or_id) else None
    parts = message_or_id.split("_")
    if len(parts) in (3, 4) and _RAW_ID.match(parts[2]):
        return parts[2]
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


def _raw_media_mimetype(message):
    """The engine-level mimetype, before WAHA's Lottie wrapper rewrites it."""
    content = media_content(message) or {}
    mt = content.get("mimetype") or content.get("Mimetype")
    return mt if isinstance(mt, str) else None


def media_info(message, session):
    """What's knowable about a listed message's attachment without downloading it.

    file      derived stored-file reference files/<session>/<Info.ID>.<ext>
              (where WAHA stores it once downloaded; not a check that it exists)
    filename  original file name from the engine payload (documents), when present
    size      fileLength in bytes from the engine payload, when present
    """
    if not isinstance(message, dict) or not message.get("hasMedia"):
        return {}
    content = media_content(message) or {}
    candidates = stored_file_candidates(message)
    info = {"file": f"files/{session}/{candidates[0]}" if candidates else None}
    filename = content.get("fileName")
    if isinstance(filename, str) and filename:
        info["filename"] = filename
    size = content.get("fileLength")
    if isinstance(size, str) and size.isdigit():
        size = int(size)
    if isinstance(size, int) and not isinstance(size, bool):
        info["size"] = size
    return info


def stored_file_candidates(message):
    """File names (without session) WAHA may have stored this message's media under.

    Most likely first. Empty when the message has no media or no usable id.
    """
    if not isinstance(message, dict) or not message.get("hasMedia"):
        return []
    rid = raw_message_id(message)
    if not rid:
        return []
    media = message.get("media") or {}
    api_mimetype = media.get("mimetype")  # already rewritten by the Lottie wrapper
    raw_mimetype = _raw_media_mimetype(message)
    names = []
    if api_mimetype is not None or raw_mimetype is None:
        names.append(f"{rid}.{waha_extension(api_mimetype)}")
    if raw_mimetype == LOTTIE_MIMETYPE or api_mimetype == LOTTIE_MIMETYPE:
        names.append(f"{rid}.webp")
        names.append(f"{rid}.zip")
    elif raw_mimetype is not None and api_mimetype is None:
        names.append(f"{rid}.{waha_extension(raw_mimetype)}")
    seen = set()
    return [n for n in names if not (n in seen or seen.add(n))]


def matches_mimetype_prefixes(mimetype, prefixes):
    """MediaManager.shouldProcessMimetype(): empty list means every type."""
    if not prefixes:
        return True
    return isinstance(mimetype, str) and any(mimetype.startswith(p) for p in prefixes)
