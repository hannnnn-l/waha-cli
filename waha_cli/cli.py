"""waha-cli: read-only command-line access to a self-hosted WAHA."""

import argparse
import json
import os
import re
import sys

from . import allowlist, media, output
from .client import HttpError, NetworkError, ReadOnlyClient
from .config import ConfigError, load_config
from .redact import Redactor, local_file_ref
from .timeparse import TimeParseError, parse_time

EXIT_GUARD, EXIT_HTTP, EXIT_NETWORK, EXIT_CONFIG, EXIT_MEDIA, EXIT_IO, EXIT_USAGE = 3, 4, 5, 6, 7, 8, 2

# Consecutive per-message media failures after which a listing stops fetching.
DEFAULT_MAX_MEDIA_ERRORS = 2
# WhatsApp error codes that mean "stop now" (README CDN guidance).
_STOP_CODES = re.compile(r"\b(463|475)\b")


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


def _mimetype_prefixes(value):
    items = [v.strip() for v in value.split(",") if v.strip()]
    if not items or not allowlist.q_mimetype_prefixes(",".join(items)):
        raise argparse.ArgumentTypeError("comma-separated mimetype prefixes, e.g. image/,application/pdf")
    return items


def _checked(kind, value):
    if not allowlist.SEGMENT[kind](value):
        raise CliError(f"invalid {kind}: {value!r}", EXIT_USAGE)
    return value


def _session(args):
    return _checked("session", args.session)


def _resolve_chat(args):
    """Chat id from --chat or from a serialized message id."""
    chat = getattr(args, "chat", None) or media.chat_id_from_message_id(args.message_id)
    if not chat:
        raise CliError("a raw message id needs --chat CHAT_ID", EXIT_USAGE)
    return _checked("chatId", chat)


def _strip_raw(value):
    if isinstance(value, list):
        return [_strip_raw(v) for v in value]
    if isinstance(value, dict):
        return {k: _strip_raw(v) for k, v in value.items() if k not in ("_data",)}
    return value


def _summarise_media_errors(msg):
    """media.error is a serialized JS Error with a stack trace; keep the gist."""
    for holder in (msg, msg.get("replyTo") if isinstance(msg.get("replyTo"), dict) else None):
        m = holder.get("media") if isinstance(holder, dict) else None
        if isinstance(m, dict) and m.get("error"):
            m["error"] = _error_gist(m["error"])
    return msg


def _error_gist(err):
    if isinstance(err, dict):
        details = str(err.get("details") or err.get("message") or "").strip()
        gist = {"message": details.splitlines()[0][:300] if details else "unknown media error"}
        if err.get("code") is not None:
            gist["code"] = err["code"]
        return gist
    return {"message": str(err)[:300]}


def _prepare_messages(data, args):
    items = data if isinstance(data, list) else [data]
    for m in items:
        if isinstance(m, dict) and not args.raw:
            _summarise_media_errors(m)
    return data if args.raw else _strip_raw(data)


# --------------------------------------------------------------- commands
def cmd_routes(ctx, args):
    return allowlist.describe(), None


def cmd_version(ctx, args):
    return ctx.client.get_json(["api", "server", "version"]), None


def cmd_server_status(ctx, args):
    return ctx.client.get_json(["api", "server", "status"]), None


def cmd_sessions_list(ctx, args):
    return ctx.client.get_json(["api", "sessions"], {"all": True if args.all else None}), "sessions"


def cmd_sessions_get(ctx, args):
    name = _checked("session", args.name or args.session)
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
    query = {
        "limit": args.limit,
        "offset": args.offset,
        "sortBy": args.sort_by,
        "sortOrder": args.sort_order,
        "merge": False if args.no_merge else None,
    }
    return ctx.client.get_json(["api", _session(args), "chats"], query), "chats"


def _message_query(args, download):
    query = {"downloadMedia": bool(download)}  # always explicit
    if download and args.media_types:
        query["downloadMediaMimetypes"] = ",".join(args.media_types)
    if args.no_merge:
        query["merge"] = False
    return query


def fetch_message(ctx, session, chat_id, message_id, args, download):
    return ctx.client.get_json(
        ["api", session, "chats", chat_id, "messages", message_id], _message_query(args, download)
    )


def cmd_messages_list(ctx, args):
    session = _session(args)
    chat = args.chat_id if args.chat_id == "all" else _checked("chatId", args.chat_id)
    if args.media_types and not args.download_media:
        raise CliError("--media-types only applies with --download-media", EXIT_USAGE)
    query = {
        "limit": args.limit,
        "offset": args.offset,
        "sortBy": "timestamp",
        "sortOrder": args.sort_order,
        "downloadMedia": False,  # listings never ask WAHA to download; see fetch loop below
        "filter.timestamp.gte": args.since,
        "filter.timestamp.lte": args.until,
        "filter.fromMe": args.from_me,
        "filter.ack": args.ack,
        "merge": False if args.no_merge else None,
    }
    messages = ctx.client.get_json(["api", session, "chats", chat, "messages"], query)
    if args.download_media and isinstance(messages, list):
        _fetch_listing_media(ctx, session, messages, args)
    return _prepare_messages(messages, args), "messages"


def _fetch_listing_media(ctx, session, messages, args):
    """One message at a time with downloadMedia=true, >= 2 s apart, stopping on repeated CDN errors."""
    wanted = []
    for m in messages:
        if isinstance(m, dict) and m.get("hasMedia"):
            if media.matches_mimetype_prefixes(_media_of(m).get("mimetype"), args.media_types):
                wanted.append(m)
            else:
                _media_of(m)["fetch"] = "filtered"
    summary = {"candidates": len(wanted), "ok": 0, "error": 0, "skipped": 0, "stopped": None}
    if wanted:
        stop = _media_preflight(ctx, session)
        consecutive = 0
        for m in wanted:
            mid = m.get("id") if isinstance(m.get("id"), str) else ""
            chat_id = media.chat_id_from_message_id(mid)
            if stop or not chat_id or not allowlist.is_chat_id(chat_id) or not allowlist.is_message_id(mid):
                _media_of(m)["fetch"] = "skipped"
                summary["skipped"] += 1
                continue
            try:
                fresh = fetch_message(ctx, session, chat_id, mid, args, download=True)
            except (HttpError, NetworkError) as exc:
                fresh = {"media": {**_media_of(m), "url": None, "error": {"message": str(exc)}}}
            fresh_media = (fresh or {}).get("media") or {}
            m["media"] = fresh_media
            if isinstance(fresh, dict) and "replyTo" in fresh:
                m["replyTo"] = fresh["replyTo"]
            if fresh_media.get("url"):
                fresh_media["fetch"] = "ok"
                summary["ok"] += 1
                consecutive = 0
                continue
            fresh_media["fetch"] = "error"
            summary["error"] += 1
            consecutive += 1
            text = json.dumps(fresh_media.get("error"), default=str)
            if _STOP_CODES.search(text):
                stop = "WhatsApp error 463/475"
            elif consecutive >= args.max_media_errors:
                stop = f"{consecutive} consecutive media errors"
        summary["stopped"] = stop or None
    ctx.notice({"mediaFetch": summary})


def _media_of(message):
    if not isinstance(message.get("media"), dict):
        message["media"] = {}
    return message["media"]


def _media_preflight(ctx, session):
    """Refuse to start CDN fetches while the account is restricted. Returns a stop reason or None."""
    info = ctx.client.get_json(["api", "sessions", session])
    if not isinstance(info, dict) or info.get("status") != "WORKING":
        return "session is not WORKING"
    me = info.get("me") or {}
    capping = (me.get("messageCapping") or {}).get("cappingStatus")
    if capping not in (None, "NONE"):
        return f"message capping status {capping}"
    if (me.get("reachoutTimelock") or {}).get("isActive"):
        return "reachout timelock active"
    return None


def cmd_messages_get(ctx, args):
    session = _session(args)
    _checked("messageId", args.message_id)
    chat = _resolve_chat(args)
    if args.media_types and not args.download_media:
        raise CliError("--media-types only applies with --download-media", EXIT_USAGE)
    msg = fetch_message(ctx, session, chat, args.message_id, args, download=args.download_media)
    return _prepare_messages(msg, args), "messages"


def cmd_contacts_list(ctx, args):
    query = {
        "session": _session(args),
        "limit": args.limit,
        "offset": args.offset,
        "sortBy": args.sort_by,
        "sortOrder": args.sort_order,
    }
    return ctx.client.get_json(["api", "contacts", "all"], query), "contacts"


def cmd_contacts_get(ctx, args):
    return ctx.client.get_json(["api", _session(args), "contacts", _checked("contactId", args.contact_id)]), None


def cmd_groups_list(ctx, args):
    query = {
        "limit": args.limit,
        "offset": args.offset,
        "sortBy": args.sort_by,
        "sortOrder": args.sort_order,
        "exclude": "participants" if args.exclude_participants else None,
    }
    return ctx.client.get_json(["api", _session(args), "groups"], query), "groups"


def cmd_groups_count(ctx, args):
    return ctx.client.get_json(["api", _session(args), "groups", "count"]), None


def cmd_groups_get(ctx, args):
    return ctx.client.get_json(["api", _session(args), "groups", _checked("groupId", args.group_id)]), None


def cmd_groups_participants(ctx, args):
    gid = _checked("groupId", args.group_id)
    return ctx.client.get_json(["api", _session(args), "groups", gid, "participants", "v2"]), "participants"


def cmd_labels_list(ctx, args):
    return ctx.client.get_json(["api", _session(args), "labels"]), "labels"


def cmd_labels_for_chat(ctx, args):
    chat = _checked("chatId", args.chat_id)
    return ctx.client.get_json(["api", _session(args), "labels", "chats", chat]), "labels"


def cmd_labels_chats(ctx, args):
    label = _checked("labelId", args.label_id)
    return ctx.client.get_json(["api", _session(args), "labels", label, "chats"]), "ids"


def cmd_lids_list(ctx, args):
    query = {"limit": args.limit, "offset": args.offset}
    return ctx.client.get_json(["api", _session(args), "lids"], query), "lids"


def cmd_lids_count(ctx, args):
    return ctx.client.get_json(["api", _session(args), "lids", "count"]), None


def cmd_attachment(ctx, args):
    session = _session(args)
    _checked("messageId", args.message_id)
    chat = _resolve_chat(args)
    dest = args.output
    if os.path.isdir(dest):
        dest_dir, dest_name = dest, None
    else:
        dest_dir, dest_name = os.path.dirname(os.path.abspath(dest)) or ".", os.path.basename(dest)
        if not os.path.isdir(dest_dir):
            raise CliError(f"output directory does not exist: {dest_dir}", EXIT_IO)
    if dest_name and os.path.exists(dest) and not args.force:
        raise CliError(f"refusing to overwrite existing file: {dest} (use --force)", EXIT_IO)

    msg = fetch_message(ctx, session, chat, args.message_id, args, download=False)
    if not isinstance(msg, dict) or not msg.get("hasMedia"):
        raise CliError("message has no media", EXIT_MEDIA, messageId=args.message_id)
    info = {
        "chatId": chat,
        "messageId": msg.get("id") or args.message_id,
        "mimetype": (msg.get("media") or {}).get("mimetype"),
        "filename": (msg.get("media") or {}).get("filename"),
    }

    def save(file_name, source):
        target = os.path.join(dest_dir, file_name) if dest_name is None else dest
        if os.path.exists(target) and not args.force:
            raise CliError(f"refusing to overwrite existing file: {target} (use --force)", EXIT_IO)
        written = ctx.client.download_file(session, file_name, target, overwrite=args.force)
        if written is None:
            return None
        return {**info, "source": source, "file": f"files/{session}/{file_name}",
                "saved": os.path.abspath(target), "bytes": written}

    candidates = media.stored_file_candidates(msg)
    for name in candidates:
        if not allowlist.SEGMENT["file"](name):
            continue
        result = save(name, "stored")
        if result:
            return result, None

    if args.stored_only:
        raise CliError("attachment is not stored locally", EXIT_MEDIA, tried=[f"files/{session}/{n}" for n in candidates])

    # One request, downloadMedia=true: WAHA fetches this file from WhatsApp's CDN.
    fresh = fetch_message(ctx, session, chat, args.message_id, args, download=True)
    fresh_media = (fresh or {}).get("media") or {}
    ref = local_file_ref(fresh_media.get("url"))
    if not ref:
        error = _error_gist(fresh_media["error"]) if fresh_media.get("error") else {"message": "WAHA returned no media URL"}
        raise CliError("attachment could not be fetched from WhatsApp", EXIT_MEDIA, mediaError=error, **info)
    parts = ref.split("/")
    if len(parts) != 3 or parts[1] != session or not allowlist.SEGMENT["file"](parts[2]):
        raise CliError("WAHA returned an unexpected media file reference", EXIT_MEDIA, file=ref)
    result = save(parts[2], "downloadMedia")
    if not result:
        raise CliError("WAHA reported a media URL but the file was not found", EXIT_MEDIA, file=ref)
    return result, None


# ----------------------------------------------------------------- parser
def build_parser():
    p = argparse.ArgumentParser(
        prog="waha-cli",
        description="Read-only access to a self-hosted WAHA (WhatsApp HTTP API). JSON output by default.",
    )
    p.add_argument("--session", default=None, help="WAHA session (default: $WAHA_CLI_SESSION or 'default')")
    p.add_argument("-H", "--human", action="store_true", help="human-readable output instead of JSON")
    p.add_argument("--raw", action="store_true", help="keep WAHA's raw engine payload (_data) in message output")
    sub = p.add_subparsers(dest="command", metavar="COMMAND")
    sub.required = True

    def add(parent, name, func, help_text):
        sp = parent.add_parser(name, help=help_text, description=help_text)
        sp.set_defaults(func=func)
        return sp

    def paging(sp, default, maximum=1000):
        sp.add_argument("--limit", type=_limit(1, maximum), default=default, help=f"max items (default {default}, max {maximum})")
        sp.add_argument("--offset", type=_limit(0, 10_000_000), default=None, help="items to skip")

    def order(sp):
        sp.add_argument("--sort-order", choices=["asc", "desc"], default=None)

    def media_opts(sp):
        sp.add_argument("--download-media", action="store_true",
                        help="let WAHA fetch attachments missing locally from WhatsApp's CDN (default: never)")
        sp.add_argument("--media-types", type=_mimetype_prefixes, default=None,
                        help="with --download-media: only these mimetype prefixes, e.g. image/,application/pdf")
        sp.add_argument("--no-merge", action="store_true", help="don't merge @lid and @c.us chats of one contact")

    add(sub, "routes", cmd_routes, "print the client-side allowlist of read routes")
    add(sub, "version", cmd_version, "WAHA server version")
    add(sub, "server-status", cmd_server_status, "WAHA server uptime/worker")

    sessions = sub.add_parser("sessions", help="sessions").add_subparsers(dest="sub", metavar="SUBCOMMAND")
    sessions.required = True
    sp = add(sessions, "list", cmd_sessions_list, "sessions visible to the read-only key")
    sp.add_argument("--all", action="store_true", help="include STOPPED sessions")
    sp = add(sessions, "get", cmd_sessions_get, "session status, config (secrets redacted) and engine info")
    sp.add_argument("name", nargs="?", help="session name (default: --session)")

    add(sub, "me", cmd_me, "the paired account (incl. cached capping/timelock state)")

    chats = sub.add_parser("chats", help="chats").add_subparsers(dest="sub", metavar="SUBCOMMAND")
    chats.required = True
    sp = add(chats, "list", cmd_chats_list, "list chats")
    paging(sp, 20)
    sp.add_argument("--sort-by", choices=["conversationTimestamp", "id", "name"], default=None)
    order(sp)
    sp.add_argument("--no-merge", action="store_true", help="don't merge @lid and @c.us chats of one contact")

    msgs = sub.add_parser("messages", help="messages").add_subparsers(dest="sub", metavar="SUBCOMMAND")
    msgs.required = True
    sp = add(msgs, "list", cmd_messages_list, "messages in one chat, or across all chats with 'all'")
    sp.add_argument("chat_id", help="chat id (e.g. 123@c.us, 123-456@g.us, 123@lid) or 'all'")
    paging(sp, 20)
    order(sp)
    sp.add_argument("--since", type=_time_arg, default=None, help="timestamp >= (Unix s, ISO date/time, or 90m/36h/7d/2w ago)")
    sp.add_argument("--until", type=_time_arg, default=None, help="timestamp <= (same formats)")
    fm = sp.add_mutually_exclusive_group()
    fm.add_argument("--from-me", dest="from_me", action="store_const", const=True, default=None, help="only messages I sent")
    fm.add_argument("--not-from-me", dest="from_me", action="store_const", const=False, help="only messages I received")
    sp.add_argument("--ack", choices=["ERROR", "PENDING", "SERVER", "DEVICE", "READ", "PLAYED"], default=None)
    media_opts(sp)
    sp.add_argument("--max-media-errors", type=_limit(1, 20), default=DEFAULT_MAX_MEDIA_ERRORS,
                    help=f"with --download-media: stop after this many consecutive failures (default {DEFAULT_MAX_MEDIA_ERRORS})")
    sp = add(msgs, "get", cmd_messages_get, "one message by id")
    sp.add_argument("message_id", help="serialized id (true_123@c.us_3EB0...) or raw id with --chat")
    sp.add_argument("--chat", default=None, help="chat id; needed only for raw message ids")
    media_opts(sp)

    contacts = sub.add_parser("contacts", help="contacts").add_subparsers(dest="sub", metavar="SUBCOMMAND")
    contacts.required = True
    sp = add(contacts, "list", cmd_contacts_list, "list contacts")
    paging(sp, 50)
    sp.add_argument("--sort-by", choices=["id", "name"], default=None)
    order(sp)
    sp = add(contacts, "get", cmd_contacts_get, "one contact (from WAHA's store)")
    sp.add_argument("contact_id", help="contact id (123@c.us, 123@lid) or phone digits")

    groups = sub.add_parser("groups", help="groups").add_subparsers(dest="sub", metavar="SUBCOMMAND")
    groups.required = True
    sp = add(groups, "list", cmd_groups_list, "list groups")
    paging(sp, 20)
    sp.add_argument("--sort-by", choices=["id", "subject"], default=None)
    order(sp)
    sp.add_argument("--exclude-participants", action="store_true", help="omit participant lists")
    add(groups, "count", cmd_groups_count, "number of groups")
    sp = add(groups, "get", cmd_groups_get, "group info")
    sp.add_argument("group_id", help="group id, e.g. 1203630000@g.us")
    sp = add(groups, "participants", cmd_groups_participants, "group participants with roles")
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
    paging(sp, 100)
    add(lids, "count", cmd_lids_count, "number of known mappings")

    sp = add(sub, "attachment", cmd_attachment,
             "save a message's attachment: stored file first, else one downloadMedia=true fetch")
    sp.add_argument("message_id", help="serialized id or raw id with --chat")
    sp.add_argument("--chat", default=None, help="chat id; needed only for raw message ids")
    sp.add_argument("-o", "--output", required=True, help="file path, or an existing directory")
    sp.add_argument("--stored-only", action="store_true", help="never ask WAHA to fetch from WhatsApp")
    sp.add_argument("--force", action="store_true", help="overwrite an existing output file")
    sp.set_defaults(media_types=None, no_merge=False)
    return p


# ------------------------------------------------------------------- main
class Context:
    def __init__(self, client, redactor, stderr):
        self.client = client
        self._redactor = redactor
        self._stderr = stderr

    def notice(self, payload):
        print(self._redactor.text(json.dumps(self._redactor.data(payload))), file=self._stderr)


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
        rows = [{"id": g.get("JID") or g.get("id"), "name": g.get("Name") or g.get("subject"),
                 "participants": len(g["Participants"]) if isinstance(g.get("Participants"), list) else None}
                for g in data if isinstance(g, dict)]
        return output.human_table(rows, ["id", "name", "participants"])
    if kind == "participants":
        return output.human_table(data, ["id", "role", "pn"])
    if kind == "lids":
        return output.human_table(data, ["lid", "pn"])
    if kind == "labels":
        return output.human_table(data, ["id", "name", "colorHex"])
    if kind == "ids":
        return output.human_table(data, ["id"])
    return output.human_generic(data)


def main(argv=None, env=None, transport=None, stdout=None, stderr=None, clock=None, sleep=None):
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    parser = build_parser()
    args = parser.parse_args(argv)
    redactor = Redactor()

    def fail(message, code, **extra):
        payload = {"error": {"message": redactor.text(message), "exitCode": code, **redactor.data(extra)}}
        print(json.dumps(payload, ensure_ascii=False), file=stderr)
        return code

    try:
        if args.func is cmd_routes:
            data, kind = cmd_routes(None, args)
        else:
            config = load_config(env)
            redactor = Redactor(secrets=[config.api_key])
            args.session = args.session or config.session
            timing = {k: v for k, v in (("clock", clock), ("sleep", sleep)) if v is not None}
            client = ReadOnlyClient(config, redactor, transport=transport, **timing)
            data, kind = args.func(Context(client, redactor, stderr), args)
    except allowlist.GuardError as exc:
        return fail(str(exc), EXIT_GUARD)
    except HttpError as exc:
        return fail(str(exc), EXIT_HTTP, status=exc.status, route=exc.route_id)
    except NetworkError as exc:
        return fail(str(exc), EXIT_NETWORK)
    except ConfigError as exc:
        return fail(str(exc), EXIT_CONFIG)
    except CliError as exc:
        return fail(str(exc), exc.code, **exc.extra)
    except OSError as exc:
        return fail(f"I/O error: {exc.strerror or type(exc).__name__}", EXIT_IO)
    except Exception as exc:  # no traceback: keep unexpected data out of logs
        return fail(f"internal error: {type(exc).__name__}: {exc}", 1)
    print(redactor.text(_render(redactor.data(data), kind, args)), file=stdout)
    return 0
