"""waha-cli: command-line access to a self-hosted WAHA: reads, sends and reactions."""

import argparse
import base64
import getpass
import json
import mimetypes
import os
import re
import sys
import time
from types import SimpleNamespace

from . import __version__, groups, media, output, paging
from . import config as cfg
from .client import Client, HttpError, NetworkError, RefusedError
from .config import DEFAULT_PAGE_SIZE, ConfigError
from .directory import Directory, is_group, is_lid, normalize_jid
from .redact import Redactor
from .timeparse import TimeParseError, parse_time

EXIT_REFUSED, EXIT_HTTP, EXIT_NETWORK, EXIT_CONFIG, EXIT_MEDIA, EXIT_IO, EXIT_USAGE = 3, 4, 5, 6, 7, 8, 2
EXIT_NOT_FOUND = 9

# WAHA parses JSON request bodies up to 50 MB (express json limit '50mb'); a file goes in base64.
MAX_BODY_BYTES = 50 * 1024 * 1024
# Sent as WhatsApp images / videos; any other type, or --as-file, goes as a document.
IMAGE_TYPES = ("image/jpeg", "image/png")
VIDEO_TYPES = ("video/mp4",)


class CliError(Exception):
    def __init__(self, message, code, **extra):
        super().__init__(message)
        self.code = code
        self.extra = extra


# ---------------------------------------------------------------- helpers
def _limit(lo, hi):
    def parse(value):
        try:
            n = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError("must be an integer") from None
        if not lo <= n <= hi:
            raise argparse.ArgumentTypeError(f"must be between {lo} and {hi}")
        return n

    return parse


def _time_arg(value):
    try:
        return parse_time(value)
    except TimeParseError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def _session(args):
    return args.session


def _resolve_chat(message_id, chat):
    """Chat id from an explicit chat or from a serialized message id."""
    chat = chat or media.chat_id_from_message_id(message_id)
    if not chat:
        raise CliError("a raw message id needs --chat CHAT_ID", EXIT_USAGE)
    return chat


def _page_args(args):
    """Fill the listing's default --limit; --limit and --all-pages are alternatives."""
    if args.all_pages and args.limit is not None:
        raise CliError("use either --limit or --all-pages", EXIT_USAGE)
    if args.limit is None:
        args.limit = args.default_limit


def _listing(ctx, segments, query, args, **kwargs):
    data, stats = paging.fetch(ctx.client, segments, query, limit=args.limit, offset=args.offset,
                               all_pages=args.all_pages, page_size=ctx.page_size, **kwargs)
    if stats:
        ctx.notice({"paging": stats})
    return data


def _strip_raw(value):
    if isinstance(value, list):
        return [_strip_raw(v) for v in value]
    if isinstance(value, dict):
        return {k: _strip_raw(v) for k, v in value.items() if k not in ("_data",)}
    return value


def _media_fields(msg):
    """media: error gists (also on replyTo), an error when there's no URL, filename and size from the payload."""
    for holder in (msg, msg.get("replyTo") if isinstance(msg.get("replyTo"), dict) else None):
        m = holder.get("media") if isinstance(holder, dict) else None
        if isinstance(m, dict) and m.get("error"):
            m["error"] = _error_gist(m["error"])
    if msg.get("hasMedia"):
        info = media.media_info(msg)
        target = _media_of(msg)
        if not target.get("url") and not target.get("error"):
            target["error"] = {"message": "WAHA returned no media URL"}
        if target.get("filename") is None and "filename" in info:
            target["filename"] = info["filename"]
        if "size" in info:
            target["size"] = info["size"]
    return msg


def _error_gist(err):
    """media.error is a serialized JS Error with a stack trace; keep the gist."""
    if isinstance(err, dict):
        details = str(err.get("details") or err.get("message") or "").strip()
        gist = {"message": details.splitlines()[0][:300] if details else "unknown media error"}
        if err.get("code") is not None:
            gist["code"] = err["code"]
        return gist
    return {"message": str(err)[:300]}


def _prepare_messages(ctx, session, data, args):
    """Unless --raw: media fields, names (unless --no-names), then drop _data."""
    if args.raw:
        return data
    directory = None if getattr(args, "no_names", False) else ctx.directory(session)
    for m in data if isinstance(data, list) else [data]:
        if not isinstance(m, dict):
            continue
        _media_fields(m)
        if directory:
            directory.enrich_message(m)
    if directory and directory.unavailable:
        ctx.notice({"names": {"unavailable": sorted(directory.unavailable)}})
    return _strip_raw(data)


def _message_chat(msg):
    info = ((msg.get("_data") or {}).get("Info") or {}) if isinstance(msg, dict) else {}
    chat = normalize_jid(info.get("Chat")) if isinstance(info, dict) else None
    return chat or normalize_jid(media.chat_id_from_message_id(msg.get("id") if isinstance(msg, dict) else None))


def _unknown_chat(ctx, session, chat):
    directory = ctx.directory(session)
    extra = {"chatId": chat}
    message = "unknown chat: no chat with this id in WAHA's store"
    if not is_group(chat) and directory.is_known_contact(chat):
        extra["knownContact"] = True
        message += " (a saved contact, but no messages are stored for it)"
    return CliError(message, EXIT_NOT_FOUND, **extra)


def _require_known_chat(ctx, session, chat, args):
    """For an empty listing: exit non-zero unless the chat exists (listed chat or joined group)."""
    directory = ctx.directory(session)
    if not directory.chat_known(chat):
        raise _unknown_chat(ctx, session, chat)
    if getattr(args, "no_merge", False) and not is_group(chat):
        ctx.notice({"hint": "no messages under this exact id; with --no-merge the @c.us and @lid ids of one "
                            "contact are separate chats (direct chats are usually stored under @lid)",
                    "equivalentIds": sorted(directory.equivalents(chat) - {normalize_jid(chat)})})


def _fetch_in_chat(ctx, session, message_id, chat, args):
    """Fetch a message; with `chat` given, check the chat exists and holds this message.

    WAHA looks messages up by raw id only and ignores the chat in the path, so the
    check is done here, from store reads, before any file is saved or anything is sent.
    """
    try:
        msg = fetch_message(ctx, session, _resolve_chat(message_id, chat), message_id, args)
    except HttpError:
        if chat and not ctx.directory(session).chat_known(chat):
            raise _unknown_chat(ctx, session, chat) from None
        raise
    if chat:
        actual = _message_chat(msg)
        directory = ctx.directory(session)
        if not (actual and directory.same_chat(actual, chat)):
            if not directory.chat_known(chat):
                raise _unknown_chat(ctx, session, chat)
            if actual:
                raise CliError("message is not in the given chat", EXIT_NOT_FOUND, chatId=chat, messageChatId=actual)
    return msg


def _save_media(ctx, msg, dest):
    """Save msg's attachment from the path in media.url to dest (a file, or a directory to put it in).

    Existing files are replaced. Sets media.saved to the local path, or media.error; returns True when saved.
    """
    target = _media_of(msg)
    ref = media.files_path(target.get("url"))
    if not ref:  # a missing URL or WAHA's media.error is reported by _media_fields
        if target.get("url"):
            target["error"] = {"message": "media.url is not a WAHA files URL"}
        return False
    path = os.path.join(dest, os.path.basename(ref)) if os.path.isdir(dest) else dest
    try:
        ctx.client.download_file(ref, path)
    except (RefusedError, HttpError, NetworkError, OSError) as exc:
        target["error"] = {"message": str(exc)}
        return False
    target["saved"] = os.path.abspath(path)
    return True


def _make_dir(path):
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as exc:
        raise CliError(f"cannot create directory {path}: {exc.strerror or exc}", EXIT_IO)


def _media_of(message):
    if not isinstance(message.get("media"), dict):
        message["media"] = {}
    return message["media"]


# ------------------------------------------------- local commands (no key needed up front)
def cmd_server_add(rt, args):
    if args.name == cfg.ENV_SERVER:
        raise CliError(f"{cfg.ENV_SERVER!r} is reserved for WAHA_CLI_URL", EXIT_USAGE)
    conf = cfg.load(rt.env)
    conf["servers"][args.name] = {"url": cfg.validate_base_url(args.url)}
    if args.make_default or not conf.get("default"):
        conf["default"] = args.name
    cfg.save(rt.env, conf)
    return {"server": args.name, "url": conf["servers"][args.name]["url"], "default": conf["default"] == args.name}, None


def cmd_server_list(rt, args):
    conf = cfg.load(rt.env)
    return [{"server": n, "url": s["url"], "default": n == conf.get("default")} for n, s in conf["servers"].items()], None


def cmd_server_use(rt, args):
    conf = cfg.load(rt.env)
    if args.name not in conf["servers"]:
        raise CliError(f"unknown server {args.name!r}", EXIT_USAGE)
    conf["default"] = args.name
    cfg.save(rt.env, conf)
    return {"default": args.name}, None


def cmd_server_remove(rt, args):
    conf = cfg.load(rt.env)
    conf["servers"].pop(args.name, None)
    if conf.get("default") == args.name:
        conf["default"] = next(iter(conf["servers"]), None)
    cfg.save(rt.env, conf)
    cfg.delete_key(args.name)
    return {"removed": args.name, "default": conf["default"]}, None


def _read_key(rt):
    """Hidden prompt on a terminal; otherwise the first line of stdin (never a command-line argument)."""
    if rt.stdin.isatty():
        return getpass.getpass("WAHA API key: ", stream=rt.stderr)
    return rt.stdin.readline().strip()


def _session_status(rt, name, url, key, args):
    ctx = rt.connect(url, key)
    session = _session(args)
    data = ctx.client.get_json(["api", "sessions", session])
    return {"server": name, "url": url, "session": session,
            "status": data.get("status") if isinstance(data, dict) else None}


def cmd_auth_login(rt, args):
    """Verify a key against one server, then keep it in the keyring under that server's name."""
    name, url = cfg.resolve(args.server, rt.env)
    if name == cfg.ENV_SERVER:
        raise CliError("WAHA_CLI_URL is set; `server add` a server to store a key for it", EXIT_USAGE)
    rt.notice({"login": {"server": name, "url": url}})
    key = cfg.check_key(_read_key(rt))
    result = _session_status(rt, name, url, key, args)
    cfg.set_key(name, key)
    return result, None


def cmd_auth_status(rt, args):
    """Which server is addressed, whether a key is available for it, and the session status it gets."""
    name, url = cfg.resolve(args.server, rt.env)
    key = cfg.get_key(name, rt.env)
    if not key:
        rt.exit_code = 1
        return {"server": name, "url": url, "loggedIn": False}, None
    result = _session_status(rt, name, url, key, args)
    return {**result, "loggedIn": True, "keySource": "env" if rt.env.get("WAHA_CLI_KEY") else "keyring"}, None


def cmd_auth_logout(rt, args):
    name, _ = cfg.resolve(args.server, rt.env)
    if name != cfg.ENV_SERVER:
        cfg.delete_key(name)
    return {"server": name, "loggedIn": False}, None


# --------------------------------------------------------------- commands


def cmd_version(ctx, args):
    return ctx.client.get_json(["api", "server", "version"]), None


def cmd_status(ctx, args):
    return ctx.client.get_json(["api", "server", "status"]), None


def cmd_sessions_list(ctx, args):
    return ctx.client.get_json(["api", "sessions"], {"all": True if args.all else None}), "sessions"


def cmd_sessions_get(ctx, args):
    name = args.name or args.session
    return _redact_session(ctx.client.get_json(["api", "sessions", name])), None


def _redact_session(data):
    """Webhook URLs can be credentials themselves; keep only their origin."""
    config = data.get("config") if isinstance(data, dict) else None
    hooks = config.get("webhooks") if isinstance(config, dict) else None
    if isinstance(hooks, list):
        for hook in hooks:
            if isinstance(hook, dict) and isinstance(hook.get("url"), str):
                match = re.match(r"^([a-zA-Z][a-zA-Z0-9+.-]*://[^/?#@]*@?[^/?#]*)", hook["url"])
                hook["url"] = (match.group(1) if match else "") + "/[redacted]"
    return data


def cmd_me(ctx, args):
    return ctx.client.get_json(["api", "sessions", _session(args), "me"]), None


def cmd_chats_list(ctx, args):
    session = _session(args)
    _page_args(args)
    query = {
        "limit": None,
        "offset": None,
        "sortBy": args.sort_by,
        "sortOrder": args.sort_order,
        "merge": False if args.no_merge else None,
    }
    return _listing(ctx, ["api", session, "chats"], query, args), "chats"


def _message_query(args):
    return {"merge": False} if args.no_merge else {}


def fetch_message(ctx, session, chat_id, message_id, args):
    return ctx.client.get_json(["api", session, "chats", chat_id, "messages", message_id], _message_query(args))


def cmd_messages_list(ctx, args):
    session = _session(args)
    chat = args.chat_id
    _page_args(args)
    if args.save_media:
        _make_dir(args.save_media)
    until = args.until
    if until is None and paging.needs_paging(args.limit, args.all_pages, ctx.page_size):
        # Pin the upper bound so messages arriving while paging don't shift the offsets.
        until = int(ctx.now())
    query = {
        "limit": None,
        "offset": None,
        "sortBy": "timestamp",
        "sortOrder": args.sort_order,
        "filter.timestamp.gte": args.since,
        "filter.timestamp.lte": until,
        "filter.fromMe": args.from_me,
        "filter.ack": args.ack,
        "merge": False if args.no_merge else None,
    }
    messages, stats = paging.fetch(ctx.client, ["api", session, "chats", chat, "messages"], query,
                                   limit=args.limit, offset=args.offset, all_pages=args.all_pages,
                                   page_size=ctx.page_size, short_page_ends=False)
    if stats:
        ctx.notice({"paging": {**stats, "until": until}})
    if chat != "all" and messages == []:
        _require_known_chat(ctx, session, chat, args)
    if args.save_media and isinstance(messages, list):
        summary = {"saved": 0, "errors": 0}
        for m in messages:
            if isinstance(m, dict) and m.get("hasMedia"):
                summary["saved" if _save_media(ctx, m, args.save_media) else "errors"] += 1
        ctx.notice({"saveMedia": summary})
    return _prepare_messages(ctx, session, messages, args), "messages"


def cmd_messages_get(ctx, args):
    session = _session(args)
    msg = _fetch_in_chat(ctx, session, args.message_id, args.chat, args)
    return _prepare_messages(ctx, session, msg, args), "messages"


def _chat_arg(value):
    """A phone number (digits, optional leading +) becomes <digits>@c.us; ids pass through."""
    digits = value[1:] if value.startswith("+") else value
    return f"{digits}@c.us" if digits.isdigit() else value


def _message_text(ctx, args):
    if args.text == "-":
        return ctx.stdin.read()
    return args.text or ""


def _file_payload(args):
    """(route, file) for --file: JPEG/PNG -> sendImage, MP4 -> sendVideo, anything else -> sendFile."""
    path = args.file
    try:
        with open(path, "rb") as f:
            content = f.read()
    except OSError as exc:
        raise CliError(f"cannot read {path}: {exc.strerror or exc}", EXIT_IO) from None
    mimetype = mimetypes.guess_type(path)[0]
    file = {"filename": os.path.basename(path), "data": base64.b64encode(content).decode("ascii")}
    if mimetype:  # unknown types go without one; the engine detects it from the content
        file["mimetype"] = mimetype
    if not args.as_file and mimetype in IMAGE_TYPES:
        return "sendImage", file
    if not args.as_file and mimetype in VIDEO_TYPES:
        return "sendVideo", file
    return "sendFile", file


def _json_body(payload):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if len(body) > MAX_BODY_BYTES:
        raise CliError(f"too large: WAHA accepts request bodies up to {MAX_BODY_BYTES // (1024 * 1024)} MB, "
                       "which with base64 is a file of about 37 MB", EXIT_USAGE, bodyBytes=len(body))
    return body


def _write(ctx, method, segments, body):
    """A sending request. 403 means the key lacks the send scope; a network error leaves the outcome unknown."""
    try:
        return ctx.client.send_json(method, segments, body)
    except HttpError as exc:
        if exc.status == 403:
            raise CliError("WAHA refused the request (403): this API key has no send scope", EXIT_HTTP,
                           status=exc.status, path=exc.path) from None
        raise
    except NetworkError as exc:
        raise NetworkError(f"{exc}; the request may have reached WAHA, so check whether it was sent "
                           "(e.g. `messages list CHAT --from-me --since 10m`) before trying again") from None


def cmd_messages_send(ctx, args):
    """Send text, or a file with an optional caption, to a chat that exists unless --new-chat."""
    session = _session(args)
    chat = _chat_arg(args.chat_id)
    if args.as_file and not args.file:
        raise CliError("--as-file needs --file", EXIT_USAGE)
    text = _message_text(ctx, args)
    if not args.file and not text.strip():
        raise CliError("nothing to send: give TEXT ('-' reads stdin) or --file", EXIT_USAGE)
    payload = {"session": session, "chatId": chat}
    if args.file:
        route, payload["file"] = _file_payload(args)
        payload["caption"] = text
    else:
        route, payload["text"] = "sendText", text
    body = _json_body(payload)  # size check before any request
    if not args.new_chat and not ctx.directory(session).chat_known(chat):
        error = _unknown_chat(ctx, session, chat)
        raise CliError(f"{error}; use --new-chat to start a new chat", error.code, **error.extra)
    if args.reply_to:
        quoted = _fetch_in_chat(ctx, session, args.reply_to, chat, args)
        payload["reply_to"] = quoted.get("id") or args.reply_to
        body = _json_body(payload)
    sent = _write(ctx, "POST", ["api", route], body)
    if args.raw:
        return sent, None
    result = {"id": sent.get("id") if isinstance(sent, dict) else None, "chatId": chat,
              "type": {"sendText": "text", "sendImage": "image", "sendVideo": "video", "sendFile": "file"}[route]}
    if args.reply_to:
        result["replyTo"] = payload["reply_to"]
    return result, None


def cmd_messages_react(ctx, args):
    """React to a message; the message is fetched first, so a wrong id fails instead of reacting."""
    session = _session(args)
    msg = _fetch_in_chat(ctx, session, args.message_id, args.chat, args)
    mid = msg.get("id") if isinstance(msg, dict) else None
    if not mid:
        raise CliError("WAHA returned the message without an id", EXIT_HTTP, messageId=args.message_id)
    body = _json_body({"session": session, "messageId": mid, "reaction": args.emoji})
    sent = _write(ctx, "PUT", ["api", "reaction"], body)
    if args.raw:
        return sent, None
    return {"messageId": mid, "chatId": _message_chat(msg), "reaction": args.emoji}, None


def cmd_contacts_list(ctx, args):
    session = _session(args)
    _page_args(args)
    query = {
        "session": session,
        "limit": None,
        "offset": None,
        "sortBy": args.sort_by,
        "sortOrder": args.sort_order,
    }
    if args.sort_by == "name" and paging.needs_paging(args.limit, args.all_pages, ctx.page_size):
        # GOWS sorts by name with an unstable sort and many contacts share an empty name, so
        # name-sorted pages can overlap or skip. Page in (stable) id order and sort here instead.
        rows, stats = paging.fetch(ctx.client, ["api", "contacts", "all"], {**query, "sortBy": None, "sortOrder": None},
                                   all_pages=True, page_size=ctx.page_size)
        ctx.notice({"paging": {**stats, "sortedLocally": "name"}})
        rows = sorted(rows, key=lambda c: (c.get("name") or "") if isinstance(c, dict) else "",
                      reverse=args.sort_order == "desc")
        start = args.offset or 0
        return (rows[start:] if args.all_pages else rows[start:start + args.limit]), "contacts"
    return _listing(ctx, ["api", "contacts", "all"], query, args), "contacts"


def cmd_contacts_get(ctx, args):
    session = _session(args)
    contact = args.contact_id
    data = ctx.client.get_json(["api", session, "contacts", contact])
    empty = isinstance(data, dict) and not data.get("name") and not data.get("pushname")
    if empty and (is_lid(contact) or contact.endswith("@c.us")):
        # The store answers an unknown id with empty names. It keys contacts by @c.us or
        # @lid, so look for the same person under the other form.
        directory = ctx.directory(session)
        alias = None if directory.has_contact(contact) else directory.contact_alias(contact)
        if alias:
            data = ctx.client.get_json(["api", session, "contacts", alias])
    return data, None


def cmd_groups_list(ctx, args):
    session = _session(args)
    _page_args(args)
    query = {
        "limit": None,
        "offset": None,
        "sortBy": args.sort_by,
        "sortOrder": args.sort_order,
        "exclude": "participants" if args.exclude_participants else None,
    }
    data = _listing(ctx, ["api", session, "groups"], query, args,
                    key=lambda g: (g.get("JID") or g.get("id")) if isinstance(g, dict) else None)
    return (data if args.raw else groups.groups(data)), "groups"


def cmd_groups_count(ctx, args):
    return ctx.client.get_json(["api", _session(args), "groups", "count"]), None


def cmd_groups_get(ctx, args):
    data = ctx.client.get_json(["api", _session(args), "groups", args.group_id])
    return (data if args.raw else groups.group(data)), None


def cmd_groups_participants(ctx, args):
    gid = args.group_id
    data = ctx.client.get_json(["api", _session(args), "groups", gid, "participants", "v2"])
    return (data if args.raw else groups.participants(data)), "participants"


def cmd_labels_list(ctx, args):
    return ctx.client.get_json(["api", _session(args), "labels"]), "labels"


def cmd_labels_for_chat(ctx, args):
    chat = args.chat_id
    return ctx.client.get_json(["api", _session(args), "labels", "chats", chat]), "labels"


def cmd_labels_chats(ctx, args):
    label = args.label_id
    return ctx.client.get_json(["api", _session(args), "labels", label, "chats"]), "ids"


def cmd_lids_list(ctx, args):
    session = _session(args)
    _page_args(args)
    data = _listing(ctx, ["api", session, "lids"], {"limit": None, "offset": None}, args,
                    key=lambda r: r.get("lid") if isinstance(r, dict) else None)
    return data, "lids"


def cmd_lids_count(ctx, args):
    return ctx.client.get_json(["api", _session(args), "lids", "count"]), None


def cmd_attachment(ctx, args):
    session = _session(args)
    chat = _resolve_chat(args.message_id, args.chat)
    _make_dir(args.output if args.output.endswith(os.sep) else os.path.dirname(os.path.abspath(args.output)))
    msg = _fetch_in_chat(ctx, session, args.message_id, args.chat, args)
    if not isinstance(msg, dict) or not msg.get("hasMedia"):
        raise CliError("message has no media", EXIT_MEDIA, messageId=args.message_id)
    saved = _save_media(ctx, msg, args.output)
    result = {"id": msg.get("id") or args.message_id, "chatId": _message_chat(msg) or chat,
              "media": _media_fields(msg)["media"]}
    if not saved:
        raise CliError("attachment could not be saved", EXIT_MEDIA, **result)
    return result, None


# ----------------------------------------------------------------- parser
def build_parser():
    p = argparse.ArgumentParser(
        prog="waha-cli",
        description="Command-line client for a self-hosted WAHA (WhatsApp HTTP API): reads chats and messages, "
                    "sends text, images and files, and reacts with emoji. JSON output by default.",
    )
    p.add_argument("--version", action="version", version=f"waha-cli {__version__}",
                   help="print this CLI's version (`version` prints the WAHA server's)")
    p.add_argument("--server", default=None,
                   help="server name from `server list` (default: $WAHA_CLI_URL, else the default server)")
    p.add_argument("--session", default=None, help="WAHA session (default: $WAHA_CLI_SESSION or 'default')")
    p.add_argument("-H", "--human", action="store_true", help="human-readable output instead of JSON")
    p.add_argument("--raw", action="store_true",
                   help="WAHA's payload as returned (still redacted): keep _data, no names/attachment info, "
                        "no group field normalization")
    sub = p.add_subparsers(dest="command", metavar="COMMAND")
    sub.required = True

    def add(parent, name, func, help_text):
        sp = parent.add_parser(name, help=help_text, description=help_text)
        sp.set_defaults(func=func)
        return sp

    def paging_opts(sp, default):
        sp.add_argument("--limit", type=_limit(1, paging.MAX_TOTAL), default=None,
                        help=f"max items (default {default}); above {DEFAULT_PAGE_SIZE} the CLI pages automatically")
        sp.add_argument("--offset", type=_limit(0, 10_000_000), default=None, help="items to skip")
        sp.add_argument("--all-pages", action="store_true", help="page until WAHA has no more items (no --limit)")
        sp.set_defaults(default_limit=default)

    def order(sp):
        sp.add_argument("--sort-order", choices=["asc", "desc"], default=None)

    def message_opts(sp):
        sp.add_argument("--no-merge", action="store_true", help="don't merge @lid and @c.us chats of one contact")
        sp.add_argument("--no-names", action="store_true",
                        help="don't add chatName/chatPhone/fromName/fromPhone (saves the directory lookups)")


    servers_p = sub.add_parser("server", help="the WAHA servers this machine can reach")
    servers_p.set_defaults(local=True)
    servers = servers_p.add_subparsers(dest="sub", metavar="SUBCOMMAND")
    servers.required = True
    sp = add(servers, "add", cmd_server_add, "add or update a server")
    sp.add_argument("name")
    sp.add_argument("url", help="http(s) origin, e.g. http://127.0.0.1:3001")
    sp.add_argument("--default", dest="make_default", action="store_true", help="make it the default server")
    add(servers, "list", cmd_server_list, "configured servers")
    add(servers, "use", cmd_server_use, "set the default server").add_argument("name")
    add(servers, "remove", cmd_server_remove, "remove a server and its stored key").add_argument("name")

    auth_p = sub.add_parser("auth", help="store and check the API key for a server")
    auth_p.set_defaults(local=True)
    auth = auth_p.add_subparsers(dest="sub", metavar="SUBCOMMAND")
    auth.required = True
    add(auth, "login", cmd_auth_login,
        "read a key (hidden prompt, or first line of stdin), verify it, store it in the keyring")
    add(auth, "status", cmd_auth_status, "whether a key is available, and the session status it gets")
    add(auth, "logout", cmd_auth_logout, "delete the stored key")

    add(sub, "version", cmd_version, "WAHA server version")
    add(sub, "status", cmd_status, "WAHA server uptime/worker")

    sessions = sub.add_parser("sessions", help="sessions").add_subparsers(dest="sub", metavar="SUBCOMMAND")
    sessions.required = True
    sp = add(sessions, "list", cmd_sessions_list, "sessions visible to the key")
    sp.add_argument("--all", action="store_true", help="include STOPPED sessions")
    sp = add(sessions, "get", cmd_sessions_get, "session status, config (secrets redacted) and engine info")
    sp.add_argument("name", nargs="?", help="session name (default: --session)")

    add(sub, "me", cmd_me, "the paired account (incl. cached capping/timelock state)")

    chats = sub.add_parser("chats", help="chats").add_subparsers(dest="sub", metavar="SUBCOMMAND")
    chats.required = True
    sp = add(chats, "list", cmd_chats_list, "list chats")
    paging_opts(sp, 20)
    sp.add_argument("--sort-by", choices=["conversationTimestamp", "id", "name"], default=None)
    order(sp)
    sp.add_argument("--no-merge", action="store_true", help="don't merge @lid and @c.us chats of one contact")

    msgs = sub.add_parser("messages", help="messages").add_subparsers(dest="sub", metavar="SUBCOMMAND")
    msgs.required = True
    sp = add(msgs, "list", cmd_messages_list, "messages in one chat, or across all chats with 'all'")
    sp.add_argument("chat_id", help="chat id (e.g. 123@c.us, 123-456@g.us, 123@lid) or 'all'")
    paging_opts(sp, 20)
    order(sp)
    sp.add_argument("--since", type=_time_arg, default=None, help="timestamp >= (Unix s, ISO date/time, or 90m/36h/7d/2w ago)")
    sp.add_argument("--until", type=_time_arg, default=None, help="timestamp <= (same formats)")
    fm = sp.add_mutually_exclusive_group()
    fm.add_argument("--from-me", dest="from_me", action="store_const", const=True, default=None, help="only messages I sent")
    fm.add_argument("--not-from-me", dest="from_me", action="store_const", const=False, help="only messages I received")
    sp.add_argument("--ack", choices=["ERROR", "PENDING", "SERVER", "DEVICE", "READ", "PLAYED"], default=None)
    message_opts(sp)
    sp.add_argument("--save-media", metavar="DIR", default=None,
                    help="save the listed messages' attachments into DIR (existing files are replaced)")
    sp = add(msgs, "get", cmd_messages_get, "one message by id")
    sp.add_argument("message_id", help="serialized id (true_123@c.us_3EB0...) or raw id with --chat")
    sp.add_argument("--chat", default=None, help="chat id; needed only for raw message ids (checked against the message)")
    message_opts(sp)
    sp = add(msgs, "send", cmd_messages_send,
             "send a text message, or an image, video or file with an optional caption")
    sp.add_argument("chat_id", help="chat id (123@c.us, 123@lid, 123-456@g.us) or a phone number (+61...)")
    sp.add_argument("text", nargs="?", default=None,
                    help="the message text, or the caption with --file; '-' reads it from stdin")
    sp.add_argument("--file", metavar="PATH", default=None,
                    help="send this file: JPEG/PNG as an image, MP4 as a video, anything else as a document "
                         "(up to about 37 MB)")
    sp.add_argument("--as-file", action="store_true", help="send an image or video as a document (original quality)")
    sp.add_argument("--reply-to", metavar="MESSAGE_ID", default=None,
                    help="quote this message: serialized id, or raw id; it must be in this chat")
    sp.add_argument("--new-chat", action="store_true",
                    help="allow a chat that has no stored messages (otherwise refused with exit 9)")
    sp.set_defaults(no_merge=False)
    sp = add(msgs, "react", cmd_messages_react, "react to a message with an emoji ('' removes your reaction)")
    sp.add_argument("message_id", help="serialized id (true_123@c.us_3EB0...) or raw id with --chat")
    sp.add_argument("emoji", help="the reaction, e.g. 👍; '' removes it")
    sp.add_argument("--chat", default=None, help="chat id; needed only for raw message ids (checked against the message)")
    sp.set_defaults(no_merge=False)

    contacts =sub.add_parser("contacts", help="contacts").add_subparsers(dest="sub", metavar="SUBCOMMAND")
    contacts.required = True
    sp = add(contacts, "list", cmd_contacts_list, "list contacts")
    paging_opts(sp, 50)
    sp.add_argument("--sort-by", choices=["id", "name"], default=None)
    order(sp)
    sp = add(contacts, "get", cmd_contacts_get, "one contact (from WAHA's store)")
    sp.add_argument("contact_id", help="contact id (123@c.us, 123@lid) or phone digits")

    groups_p = sub.add_parser("groups", help="groups").add_subparsers(dest="sub", metavar="SUBCOMMAND")
    groups_p.required = True
    sp = add(groups_p, "list", cmd_groups_list, "list groups")
    paging_opts(sp, 20)
    sp.add_argument("--sort-by", choices=["id", "subject"], default=None)
    order(sp)
    sp.add_argument("--exclude-participants", action="store_true", help="omit participant lists")
    add(groups_p, "count", cmd_groups_count, "number of groups")
    sp = add(groups_p, "get", cmd_groups_get, "group info")
    sp.add_argument("group_id", help="group id, e.g. 1203630000@g.us")
    sp = add(groups_p, "participants", cmd_groups_participants, "group participants with roles")
    sp.add_argument("group_id")

    labels = sub.add_parser("labels", help="labels (WhatsApp Business)").add_subparsers(dest="sub", metavar="SUBCOMMAND")
    labels.required = True
    add(labels, "list", cmd_labels_list, "all labels")
    sp = add(labels, "for-chat", cmd_labels_for_chat, "labels on one chat")
    sp.add_argument("chat_id")
    sp = add(labels, "chats", cmd_labels_chats, "chats carrying a label")
    sp.add_argument("label_id")

    lids = sub.add_parser("lids", help="stored @lid <-> phone number mappings").add_subparsers(dest="sub", metavar="SUBCOMMAND")
    lids.required = True
    sp = add(lids, "list", cmd_lids_list, "list known lid -> phone mappings")
    paging_opts(sp, 100)
    add(lids, "count", cmd_lids_count, "number of known mappings")

    sp = add(sub, "attachment", cmd_attachment, "save one message's attachment (existing files are replaced)")
    sp.add_argument("message_id", help="serialized id or raw id with --chat")
    sp.add_argument("--chat", default=None, help="chat id; needed only for raw message ids (checked against the message)")
    sp.add_argument("-o", "--output", required=True, help="file path, or an existing directory")
    sp.set_defaults(no_merge=False)
    return p


# ------------------------------------------------------------------- main
class Context:
    def __init__(self, client, redactor, stderr, page_size=DEFAULT_PAGE_SIZE, now=time.time, stdin=None):
        self.client = client
        self._redactor = redactor
        self._stderr = stderr
        self.page_size = page_size
        self.now = now
        self.stdin = stdin or sys.stdin
        self._directories = {}

    def notice(self, payload):
        print(self._redactor.text(json.dumps(self._redactor.data(payload))), file=self._stderr)

    def directory(self, session):
        """Names and id aliases for `session`, loaded lazily from store reads, in memory only."""
        if session not in self._directories:
            def listing(segments, query, key=None):
                return lambda: paging.fetch(self.client, segments, query, all_pages=True,
                                            page_size=self.page_size, key=key)[0]

            self._directories[session] = Directory(
                {
                    "lids": listing(["api", session, "lids"], {"limit": None, "offset": None},
                                    key=lambda r: r.get("lid") if isinstance(r, dict) else None),
                    "contacts": listing(["api", "contacts", "all"], {"session": session, "limit": None, "offset": None}),
                    "groups": listing(["api", session, "groups"], {"limit": None, "offset": None},
                                      key=lambda g: g.get("JID") if isinstance(g, dict) else None),
                    "chats": listing(["api", session, "chats"], {"limit": None, "offset": None}),
                    "me": lambda: self.client.get_json(["api", "sessions", session, "me"]),
                },
                soft_errors=(HttpError, paging.PagingError),
            )
        return self._directories[session]


def _render(data, kind, args):
    if not args.human:
        return output.to_json(data)
    if kind == "messages":
        return output.human_messages(data)
    if kind == "chats":
        return output.human_chats(data)
    if kind == "contacts":
        return output.human_table(data, ["id", "name", "pushname"])
    if kind == "groups" and isinstance(data, list):
        return output.human_groups(data)
    if kind == "participants":
        return output.human_table(data, ["id", "role", "pn"])
    if kind == "lids":
        return output.human_table(data, ["lid", "pn"])
    if kind == "labels":
        return output.human_table(data, ["id", "name", "colorHex"])
    if kind == "ids":
        return output.human_table(data, ["id"])
    return output.human_generic(data)


def main(argv=None, env=None, transport=None, stdout=None, stderr=None, stdin=None, sleep=None, now=None):
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    stdin = stdin or sys.stdin
    env = os.environ if env is None else env
    parser = build_parser()
    args = parser.parse_args(argv)
    args.session = args.session or env.get("WAHA_CLI_SESSION") or cfg.DEFAULT_SESSION
    redactor = Redactor()

    def fail(message, code, **extra):
        payload = {"error": {"message": redactor.text(message), "exitCode": code, **redactor.data(extra)}}
        print(json.dumps(payload, ensure_ascii=False), file=stderr)
        return code

    def connect(url, key):
        nonlocal redactor
        config = cfg.build_config(url, key, env)
        redactor = Redactor(secrets=[config.api_key])
        client = Client(config, redactor, transport=transport, **({"sleep": sleep} if sleep else {}))
        return Context(client, redactor, stderr, page_size=config.page_size, now=now or time.time, stdin=stdin)

    rt = SimpleNamespace(env=env, stdin=stdin, stderr=stderr, connect=connect, exit_code=0,
                         notice=lambda payload: print(json.dumps(payload), file=stderr))
    try:
        if getattr(args, "local", False):
            data, kind = args.func(rt, args)
        else:
            name, url = cfg.resolve(args.server, env)
            key = cfg.get_key(name, env)
            if not key:
                raise ConfigError("WAHA_CLI_URL is set but WAHA_CLI_KEY is not" if name == cfg.ENV_SERVER
                                  else f"no API key stored for server {name!r}; run `waha-cli auth login`")
            data, kind = args.func(connect(url, key), args)
    except RefusedError as exc:
        return fail(str(exc), EXIT_REFUSED)
    except HttpError as exc:
        return fail(str(exc), EXIT_HTTP, status=exc.status, path=exc.path)
    except NetworkError as exc:
        return fail(str(exc), EXIT_NETWORK)
    except ConfigError as exc:
        return fail(str(exc), EXIT_CONFIG)
    except CliError as exc:
        return fail(str(exc), exc.code, **exc.extra)
    except paging.PagingError as exc:
        return fail(str(exc), EXIT_HTTP)
    except OSError as exc:
        return fail(f"I/O error: {exc.strerror or type(exc).__name__}", EXIT_IO)
    except Exception as exc:  # no traceback: keep unexpected data out of logs
        return fail(f"internal error: {type(exc).__name__}: {exc}", 1)
    print(redactor.text(_render(redactor.data(data), kind, args)), file=stdout)
    return rt.exit_code
