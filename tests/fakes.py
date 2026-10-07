"""Test doubles: a transport that records requests and never touches the network."""

import io
import json
import re
from urllib.parse import parse_qsl, unquote, urlsplit

from waha_cli import cli

TEST_KEY = "testkey_0123456789abcdef_SHOULD_NEVER_BE_PRINTED"
# WAHA builds media.url from its own WAHA_BASE_URL (default http://localhost:3000), which need not be the
# origin the CLI talks to (http://127.0.0.1:3001 in these tests).
MEDIA_BASE = "http://localhost:3000"


class FakeResponse:
    def __init__(self, status, body=b""):
        self.status = status
        if isinstance(body, (dict, list)) or body is None:
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self._buf = io.BytesIO(body)
        self.headers = {}
        self.closed = False

    def read(self, limit=None):
        return self._buf.read() if limit is None else self._buf.read(limit)

    def close(self):
        self.closed = True


# Test-side names for the WAHA routes the CLI calls, so handlers can dispatch on them.
_SEG = r"[^/]+"
ROUTES = [(name, re.compile("^" + pattern.replace("{}", _SEG) + "$")) for name, pattern in (
    ("server.version", "/api/server/version"),
    ("server.status", "/api/server/status"),
    ("sessions.list", "/api/sessions"),
    ("sessions.me", "/api/sessions/{}/me"),
    ("sessions.get", "/api/sessions/{}"),
    ("contacts.list", "/api/contacts/all"),
    ("files.get", "/api/files/{}/{}"),
    ("chats.list", "/api/{}/chats"),
    ("chats.messages", "/api/{}/chats/{}/messages"),
    ("chats.message", "/api/{}/chats/{}/messages/{}"),
    ("contacts.get", "/api/{}/contacts/{}"),
    ("groups.count", "/api/{}/groups/count"),
    ("groups.list", "/api/{}/groups"),
    ("groups.participants", "/api/{}/groups/{}/participants/v2"),
    ("groups.get", "/api/{}/groups/{}"),
    ("labels.list", "/api/{}/labels"),
    ("labels.forChat", "/api/{}/labels/chats/{}"),
    ("labels.chats", "/api/{}/labels/{}/chats"),
    ("lids.count", "/api/{}/lids/count"),
    ("lids.list", "/api/{}/lids"),
    ("send.text", "/api/sendText"),
    ("send.image", "/api/sendImage"),
    ("send.video", "/api/sendVideo"),
    ("send.file", "/api/sendFile"),
    ("reaction", "/api/reaction"),
)]
WRITE_ROUTES = ("send.text", "send.image", "send.video", "send.file", "reaction")


def route_name(path):
    return next((name for name, pattern in ROUTES if pattern.match(path)), None)


class FakeTransport:
    """handler(route_name, path, query) -> (status, body). The path is percent-decoded.

    Each call records the method and, for writes, the decoded JSON body ("json") and its size.
    """

    def __init__(self, handler=None):
        self.handler = handler or (lambda route, path, query: (200, {}))
        self.calls = []

    def open(self, request, headers, method="GET", body=None):
        parts = urlsplit(request.target)
        path = unquote(parts.path)
        route = route_name(parts.path)
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        self.calls.append({"route": route, "target": request.target, "path": path, "query": query,
                           "headers": dict(headers), "origin": (request.scheme, request.host, request.port),
                           "method": method, "json": json.loads(body) if body is not None else None,
                           "bodyBytes": len(body) if body is not None else 0})
        status, body = self.handler(route, path, query)
        return FakeResponse(status, body)

    def routes(self):
        return [c["route"] for c in self.calls]

    def writes(self):
        return [c for c in self.calls if c["method"] != "GET"]


class FakeClock:
    """Records the client's retry back-off sleeps instead of sleeping."""

    def __init__(self):
        self.sleeps = []

    def sleep(self, seconds):
        self.sleeps.append(seconds)


FAKE_NOW = 1_757_900_000


def run_cli(argv, handler=None, env_extra=None, transport=None, stdin=""):
    transport = transport or FakeTransport(handler)
    clock = FakeClock()
    env = {"WAHA_CLI_URL": "http://127.0.0.1:3001", "WAHA_CLI_KEY": TEST_KEY,
           "WAHA_CLI_CONFIG_DIR": "/nonexistent/waha-cli-config"}
    env.update(env_extra or {})
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, env=env, transport=transport, stdout=out, stderr=err, stdin=io.StringIO(stdin),
                    sleep=clock.sleep, now=lambda: FAKE_NOW)
    return code, out.getvalue(), err.getvalue(), transport, clock


# ------------------------------------------------------------------------------------------
# A small synthetic WAHA store (GOWS-shaped payloads). Every id, name and number is made up.
ME_PN, ME_LID = "61400000001@c.us", "90000000000001@lid"
ALICE_PN, ALICE_LID = "61400000002@c.us", "90000000000002@lid"      # saved contact, lid mapped
BOB_PN, BOB_LID = "61400000003@c.us", "90000000000003@lid"          # contact stored under @lid only
CAROL_LID = "90000000000004@lid"                                     # unmapped lid, no contact
DAVE_PN, DAVE_LID = "61400000005@c.us", "90000000000005@lid"        # group member, mapping only in the group
ERIN_PN = "61400000006@c.us"                                         # saved contact, never messaged
GROUP = "120363000000000001@g.us"
QUIET_GROUP = "120363000000000009@g.us"                              # joined, no stored messages
SENT_ID = f"true_{ALICE_LID}_3EB0SENT000000000001"


def _swa(jid):
    return jid.replace("@c.us", "@s.whatsapp.net")


def gows_message(raw_id, chat, ts, *, from_me=False, sender=None, sender_alt="", recipient_alt="", push_name="",
                 body="text", content=None):
    """A message as WAHA's GOWS engine stores it; FakeWaha fills media.url/error on reads."""
    group = chat.endswith("@g.us")
    sender = sender or (ME_LID if from_me else chat)
    content = content or {"conversation": body}
    inner = content
    while len(inner) == 1 and isinstance(next(iter(inner.values())), dict) and "message" in next(iter(inner.values())):
        inner = next(iter(inner.values()))["message"]  # wrappers such as documentWithCaptionMessage
    kind = next((k for k in inner if k.endswith("Message")), None)
    mid = f"{str(from_me).lower()}_{chat}_{raw_id}" + (f"_{sender}" if group else "")
    msg = {
        "id": mid, "timestamp": ts, "from": chat, "fromMe": from_me, "source": "app", "body": body,
        "to": sender if group else None, "participant": sender if group else None,
        "hasMedia": kind is not None, "media": None, "ack": 2, "ackName": "DEVICE", "replyTo": None,
        "_data": {
            "Info": {"Chat": chat, "Sender": sender, "IsFromMe": from_me, "IsGroup": group, "ID": raw_id,
                     "SenderAlt": sender_alt, "RecipientAlt": recipient_alt, "PushName": push_name,
                     "Timestamp": "2025-09-15T00:00:00Z"},
            "Message": content,
        },
    }
    if kind:
        msg["media"] = {"url": None, "mimetype": inner[kind]["mimetype"]}
        if inner[kind].get("fileName"):
            msg["media"]["filename"] = inner[kind]["fileName"]
    return msg


def synthetic_messages():
    t = FAKE_NOW - 10_000
    return [
        gows_message("AAA0000000000001", ALICE_LID, t + 1, sender_alt=_swa(ALICE_PN), push_name="Alice Push"),
        gows_message("AAA0000000000002", ALICE_LID, t + 2, from_me=True, recipient_alt=_swa(ALICE_PN), push_name="Me Push"),
        gows_message("AAA0000000000003", BOB_LID, t + 3, push_name="Bob Push"),
        gows_message("AAA0000000000004", CAROL_LID, t + 4, push_name=""),
        gows_message("AAA0000000000005", GROUP, t + 5, sender=DAVE_LID, push_name="Dave Push",
                     content={"imageMessage": {"mimetype": "image/jpeg", "fileLength": 12345}}),
        gows_message("AAA0000000000006", GROUP, t + 6, from_me=True, sender=ME_LID,
                     content={"documentWithCaptionMessage": {"message": {"documentMessage": {
                         "mimetype": "application/pdf", "fileName": "report.pdf", "fileLength": "2048"}}}}),
        gows_message("AAA0000000000007", GROUP, t + 7, sender=ALICE_LID, sender_alt=_swa(ALICE_PN), push_name="Alice Push"),
    ]


def _gows_group(jid, name, participants):
    return {
        "JID": jid, "OwnerJID": ALICE_LID, "OwnerPN": _swa(ALICE_PN), "Name": name,
        "NameSetAt": "2025-01-02T03:04:05.5+10:00", "NameSetBy": ALICE_LID, "NameSetByPN": _swa(ALICE_PN),
        "Topic": "", "TopicID": "", "TopicSetAt": "0001-01-01T00:00:00Z", "TopicSetBy": "", "TopicSetByPN": "",
        "TopicDeleted": False, "IsLocked": False, "IsAnnounce": True, "AnnounceVersionID": "1",
        "IsEphemeral": False, "DisappearingTimer": 0, "IsIncognito": False, "IsParent": False,
        "DefaultMembershipApprovalMode": "", "LinkedParentJID": "", "IsDefaultSubGroup": False,
        "IsJoinApprovalRequired": False, "AddressingMode": "lid", "GroupCreated": "2025-01-01T00:00:00Z",
        "CreatorCountryCode": "AU", "ParticipantVersionID": "2",
        "Participants": [
            {"JID": lid, "PhoneNumber": _swa(pn), "LID": lid, "IsAdmin": admin, "IsSuperAdmin": superadmin,
             "DisplayName": "", "Error": 0, "AddRequest": None}
            for lid, pn, admin, superadmin in participants
        ],
        "ParticipantCount": len(participants), "MemberAddMode": "admin_add", "Suspended": False,
    }


class FakeWaha:
    """handler(route, path, query) over the synthetic store, honouring limit/offset and message filters."""

    def __init__(self, messages=None, files=None, page_hook=None):
        self.messages = synthetic_messages() if messages is None else messages
        self.files = dict(files or {})  # "default/<name>" -> bytes
        self.page_hook = page_hook      # called after each messages page, may mutate self.messages
        self.lids = [{"lid": ALICE_LID, "pn": ALICE_PN}, {"lid": BOB_LID, "pn": BOB_PN}, {"lid": ME_LID, "pn": ME_PN}]
        self.contacts = [
            {"id": ALICE_PN, "name": "Alice Example", "pushname": "Alice Push"},
            {"id": ERIN_PN, "name": "Erin Example", "pushname": ""},
            {"id": BOB_LID, "name": "", "pushname": "Bob Push"},
            {"id": ME_PN, "name": "", "pushname": "Me Push"},
        ]
        self.groups = [
            _gows_group(GROUP, "Test Group", [(ALICE_LID, ALICE_PN, True, True), (DAVE_LID, DAVE_PN, False, False),
                                              (ME_LID, ME_PN, True, False)]),
            _gows_group(QUIET_GROUP, "Quiet Group", [(ME_LID, ME_PN, False, False)]),
        ]
        self.me = {"id": ME_PN, "pushName": "Me Push", "lid": ME_LID, "jid": "61400000001:7@s.whatsapp.net"}

    def _canonical(self, jid):
        pn = {r["lid"]: r["pn"] for r in self.lids}
        return pn.get(jid, jid)

    def chats(self):
        latest = {}
        for m in self.messages:
            chat = self._canonical(m["_data"]["Info"]["Chat"])
            latest[chat] = max(latest.get(chat, 0), m["timestamp"])
        return [{"id": c, "name": "", "conversationTimestamp": ts}
                for c, ts in sorted(latest.items(), key=lambda kv: -kv[1])]

    @staticmethod
    def _page(items, query):
        offset = int(query.get("offset", 0))
        limit = int(query["limit"]) if "limit" in query else None
        return items[offset:] if limit is None else items[offset:offset + limit]

    def __call__(self, route, path, query):
        if route == "lids.list":
            return 200, self._page(self.lids, query)
        if route == "contacts.list":
            rows = sorted(self.contacts, key=lambda c: c["id"].split("@")[0])
            return 200, self._page(rows, query)
        if route == "contacts.get":
            cid = path.rsplit("/", 1)[1]
            row = next((c for c in self.contacts if c["id"] == cid), {"id": cid, "name": "", "pushname": ""})
            return 200, row
        if route == "groups.list":
            return 200, self._page(self.groups, query)
        if route == "groups.get":
            gid = path.rsplit("/", 1)[1]
            group = next((g for g in self.groups if g["JID"] == gid), None)
            return (200, group) if group else (500, {"message": "not found"})
        if route == "groups.participants":
            gid = path.split("/")[4]
            group = next(g for g in self.groups if g["JID"] == gid)
            return 200, [{"id": p["JID"], "pn": p["PhoneNumber"].replace("@s.whatsapp.net", "@c.us"),
                          "role": "participant"} for p in group["Participants"]]
        if route == "sessions.me":
            return 200, self.me
        if route == "sessions.get":
            return 200, {"name": "default", "status": "WORKING", "me": {**self.me, "messageCapping": None}}
        if route == "chats.list":
            return 200, self._page(self.chats(), query)
        if route == "chats.messages":
            return 200, self._messages(path, query)
        if route == "chats.message":
            raw = path.rsplit("/", 1)[1]
            raw = raw.split("_")[2] if "_" in raw else raw
            msg = next((m for m in self.messages if m["_data"]["Info"]["ID"] == raw), None)
            if msg is None:
                return 500, {"message": "message not found"}
            return 200, self._with_media(msg, query)
        if route == "files.get":
            key = path[len("/api/files/"):]
            return (200, self.files[key]) if key in self.files else (404, {"message": "Not Found"})
        if route in WRITE_ROUTES:  # like GOWS messageResponse(): the new message's id and payload
            return 201, {"id": SENT_ID, "_data": {"conversation": "sent"}}
        raise AssertionError(f"unexpected route {route}")

    def _with_media(self, msg, query):
        """As with WHATSAPP_DOWNLOAD_MEDIA=true (WAHA's default): url of the stored file, else the CDN error."""
        assert "downloadMedia" not in query, "the CLI must not pass downloadMedia"
        msg = json.loads(json.dumps(msg))
        if msg["media"]:
            key = next((k for k in self.files if k.startswith(f"default/{msg['_data']['Info']['ID']}.")), None)
            if key:
                msg["media"]["url"] = f"{MEDIA_BASE}/api/files/{key}"
            else:
                msg["media"]["error"] = {"details": "Error: download failed with status code 403\n    at stack",
                                         "code": 13}
        return msg

    def _messages(self, path, query):
        chat = path.split("/")[4]
        items = self.messages
        if chat != "all":
            if query.get("merge") == "false":
                wanted = {chat}
            else:
                canonical = self._canonical(chat)
                wanted = {canonical} | {r["lid"] for r in self.lids if r["pn"] == canonical} | {chat}
            items = [m for m in items if m["_data"]["Info"]["Chat"] in wanted]
        if "filter.timestamp.gte" in query:
            items = [m for m in items if m["timestamp"] >= int(query["filter.timestamp.gte"])]
        if "filter.timestamp.lte" in query:
            items = [m for m in items if m["timestamp"] <= int(query["filter.timestamp.lte"])]
        if "filter.fromMe" in query:
            items = [m for m in items if m["fromMe"] == (query["filter.fromMe"] == "true")]
        items = sorted(items, key=lambda m: m["timestamp"], reverse=query.get("sortOrder") != "asc")
        page = [self._with_media(m, query) for m in self._page(items, query)]
        if self.page_hook:
            self.page_hook(self)
        return page
