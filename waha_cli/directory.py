"""Human-readable identity for WhatsApp ids, from WAHA's own store only.

Sources, each fetched at most once per invocation (all pages) and kept in memory,
never written anywhere:
  lids list       @lid -> phone number mapping (the table GOWS merges chats with)
  contacts list   saved name / push name, keyed by @c.us or @lid
  groups list     subjects; participants carry JID, LID and PhoneNumber
  sessions me     the paired account's phone number and lid
  chats list      only to decide whether a chat exists
The messages themselves add Info.SenderAlt / RecipientAlt (the phone-number
address GOWS attaches to @lid-addressed messages) and Info.PushName.

Never used: /lids/{lid}, /lids/pn/{pn}, contacts check-exists/about/profile
pictures. They can make live WhatsApp queries, so the CLI never calls them.
"""

from . import media

ME_LABEL = "me"
_KEEP_SERVERS = ("g.us", "broadcast", "newsletter")


def normalize_jid(jid):
    """WAHA toCusFormat(): drop the :device part, @s.whatsapp.net -> @c.us. Falsy -> None."""
    if not isinstance(jid, str) or "@" not in jid:
        return None
    user, server = jid.rsplit("@", 1)
    if not user:
        return None
    if server in _KEEP_SERVERS:
        return jid
    user = user.split(":", 1)[0]
    if server == "s.whatsapp.net":
        server = "c.us"
    return f"{user}@{server}"


def is_group(jid):
    return isinstance(jid, str) and jid.endswith("@g.us")


def is_lid(jid):
    return isinstance(jid, str) and jid.endswith("@lid")


def is_pn(jid):
    return isinstance(jid, str) and jid.endswith("@c.us") and jid.split("@", 1)[0].isdigit() and jid != "0@c.us"


def phone_of_pn(jid):
    return "+" + jid.split("@", 1)[0] if is_pn(jid) else None


class Directory:
    """Lazy, per-invocation, in-memory lookup tables.

    `loaders` maps a source name ("lids", "contacts", "groups", "me", "chats") to a
    zero-argument callable returning WAHA's decoded response. A source that fails
    with one of `soft_errors` counts as empty and is reported in `unavailable`.
    """

    def __init__(self, loaders, soft_errors=()):
        self._loaders = loaders
        self._soft_errors = tuple(soft_errors)
        self._raw = {}
        self._failed = {}
        self._pn_by_lid = None
        self._lids_by_pn = None
        self._contacts = None
        self._groups = None
        self._chats = None
        self._me = None

    @property
    def unavailable(self):
        return {name: str(exc) for name, exc in self._failed.items()}

    # sources ---------------------------------------------------------------
    def _source(self, name, strict=False):
        """Decoded response of one source. strict: re-raise its failure instead of treating it as empty."""
        if name not in self._raw and name not in self._failed:
            try:
                self._raw[name] = self._loaders[name]()
            except self._soft_errors as exc:
                self._failed[name] = exc
        if name in self._failed:
            if strict:
                raise self._failed[name]
            return None
        return self._raw[name]

    def _ensure_lids(self):
        if self._pn_by_lid is None:
            self._pn_by_lid, self._lids_by_pn = {}, {}
            for row in _dicts(self._source("lids")):
                self._learn_pair(row.get("lid"), row.get("pn"))
        return self._pn_by_lid

    def _learn_pair(self, lid, pn):
        lid, pn = normalize_jid(lid), normalize_jid(pn)
        if is_lid(lid) and is_pn(pn):
            self._pn_by_lid.setdefault(lid, pn)
            self._lids_by_pn.setdefault(pn, set()).add(lid)

    def _ensure_contacts(self):
        if self._contacts is None:
            self._contacts = {}
            for row in _dicts(self._source("contacts")):
                cid = normalize_jid(row.get("id"))
                if cid:
                    self._contacts[cid] = row
        return self._contacts

    def _ensure_groups(self, strict=False):
        if strict:
            self._source("groups", strict=True)
        if self._groups is None:
            groups = {}
            self._ensure_lids()
            for row in _dicts(self._source("groups")):
                gid = row.get("JID") or row.get("id")
                if not is_group(gid):
                    continue
                groups[gid] = row.get("Name") if "Name" in row else row.get("subject") or row.get("name")
                for p in row.get("Participants") or row.get("participants") or []:
                    if isinstance(p, dict):
                        lid = p.get("LID") or p.get("lid") or p.get("JID") or p.get("id")
                        self._learn_pair(lid, p.get("PhoneNumber") or p.get("pn"))
            self._groups = groups
        return self._groups

    def _ensure_me(self):
        if self._me is None:
            me = self._source("me")
            me = me if isinstance(me, dict) else {}
            self._me = {j for j in (normalize_jid(me.get("id")), normalize_jid(me.get("lid"))) if j}
            self._ensure_lids()
            self._learn_pair(me.get("lid"), me.get("id"))
        return self._me

    def _ensure_chats(self):
        if self._chats is None:
            self._chats = {normalize_jid(c.get("id")) for c in _dicts(self._source("chats", strict=True))} - {None}
        return self._chats

    # lookups ---------------------------------------------------------------
    def learn_from_message(self, message):
        """Remember the lid <-> phone pairs a GOWS message payload carries."""
        info = (message.get("_data") or {}).get("Info") if isinstance(message.get("_data"), dict) else None
        if not isinstance(info, dict):
            return
        self._ensure_lids()
        self._learn_pair(info.get("Sender"), info.get("SenderAlt"))
        self._learn_pair(info.get("SenderAlt"), info.get("Sender"))
        if info.get("IsFromMe"):
            self._learn_pair(info.get("Chat"), info.get("RecipientAlt"))

    def pn_for(self, jid):
        jid = normalize_jid(jid)
        if is_pn(jid):
            return jid
        if is_lid(jid):
            return self._ensure_lids().get(jid)
        return None

    def equivalents(self, jid):
        """The id itself plus its phone-number and @lid aliases."""
        jid = normalize_jid(jid)
        if not jid:
            return set()
        out = {jid}
        pn = self.pn_for(jid)
        if pn:
            out.add(pn)
            self._ensure_lids()
            out |= self._lids_by_pn.get(pn, set())
        return out

    def same_chat(self, a, b):
        a, b = normalize_jid(a), normalize_jid(b)
        if not a or not b:
            return False
        return a == b or bool(self.equivalents(a) & self.equivalents(b))

    def phone(self, jid):
        return phone_of_pn(self.pn_for(jid))

    def is_me(self, jid):
        return bool(normalize_jid(jid)) and bool(self.equivalents(jid) & self._ensure_me())

    def my_phone(self):
        for jid in self._ensure_me():
            if is_pn(jid):
                return phone_of_pn(jid)
        return None

    def contact_name(self, jid):
        """Saved contact name, else push name, across the id's @c.us / @lid aliases."""
        contacts = self._ensure_contacts()
        rows = [contacts[j] for j in sorted(self.equivalents(jid), key=lambda j: (not is_pn(j), j)) if j in contacts]
        for field in ("name", "pushname"):
            for row in rows:
                value = row.get(field)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        return None

    def group_name(self, gid):
        return self._ensure_groups().get(gid) or None

    def chat_known(self, chat_id):
        """Whether WAHA's store has this chat: a listed chat (has stored messages) or a joined group."""
        chat_id = normalize_jid(chat_id)
        if is_group(chat_id) and chat_id in self._ensure_groups(strict=True):
            return True
        return bool(self.equivalents(chat_id) & self._ensure_chats())

    def is_known_contact(self, jid):
        contacts = self._ensure_contacts()
        return any(j in contacts for j in self.equivalents(jid))

    def has_contact(self, jid):
        return normalize_jid(jid) in self._ensure_contacts()

    def contact_alias(self, jid):
        """Another id (@c.us first, then @lid) the contacts store holds this contact under, or None."""
        contacts = self._ensure_contacts()
        others = self.equivalents(jid) - {normalize_jid(jid)}
        return next((j for j in sorted(others, key=lambda j: (not is_pn(j), j)) if j in contacts), None)

    # message enrichment ----------------------------------------------------
    def enrich_message(self, m):
        """Add chatId, chatName, chatPhone, fromName, fromPhone. Unresolved values stay null."""
        if not isinstance(m, dict):
            return m
        data = m.get("_data") if isinstance(m.get("_data"), dict) else {}
        info = data.get("Info") if isinstance(data.get("Info"), dict) else {}
        self.learn_from_message(m)
        chat = normalize_jid(info.get("Chat")) or normalize_jid(media.chat_id_from_message_id(m.get("id")))
        push_name = (info.get("PushName") or "").strip() or None
        sender = normalize_jid(m.get("participant")) or (normalize_jid(info.get("Sender")) if info.get("IsGroup") else None)

        chat_name = chat_phone = None
        if is_group(chat):
            chat_name = self.group_name(chat)
        elif chat and (is_lid(chat) or is_pn(chat)):
            chat_phone = self.phone(chat)
            if self.is_me(chat):
                chat_name = ME_LABEL
            else:
                chat_name = self.contact_name(chat) or (push_name if not m.get("fromMe") and not sender else None)

        if m.get("fromMe"):
            from_name, from_phone = ME_LABEL, self.my_phone()
        elif sender:
            from_name = self.contact_name(sender) or push_name
            from_phone = self.phone(sender)
        else:
            from_name, from_phone = chat_name, chat_phone

        m["chatId"] = chat
        m["chatName"] = chat_name
        m["chatPhone"] = chat_phone
        m["fromName"] = from_name
        m["fromPhone"] = from_phone
        return m


def _dicts(value):
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []
