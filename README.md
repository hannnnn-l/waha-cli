# waha-cli: read-only WAHA CLI

A read-only command-line client for the self-hosted WAHA (WhatsApp HTTP API, GOWS engine, 2026.8.2) at `~/Code/waha`. It reads messages, chats, contacts, groups, labels, session info and attachments. It can't send, mark anything as read, react, control sessions, change settings or delete. Python 3.10, standard library only.

## Guarantees

- **Read-only key only.** The key comes from `$WAHA_MCP_READONLY_KEY`, or else from the one `WAHA_MCP_READONLY_KEY=` line of `~/Code/waha/.env`. The CLI skips every other line of that file, never looks at the admin `WAHA_API_KEY`, sends the key only as the `X-Api-Key` header, and scrubs it from all output.
- **Client-side allowlist** (`waha_cli/allowlist.py`, printed by `waha-cli routes`). Only `GET` requests to the configured loopback origin get through, and only on the listed routes with validated path and query parameters. Everything else is refused before a socket opens. There's no proxy, and redirects are never followed. Excluded on purpose: pairing/QR, screenshot, session control, presence, profile pictures, live WhatsApp lookups (`/lids/{lid}`, `/lids/pn/{pn}`, `check-exists`, `about`), capping/timelock fetches, keys/apps/environment/debug, and the legacy `GET /api/sendText`.
- **Capability prefix redaction.** WAHA builds `media.url` as `WAHA_BASE_URL/api/files/...`, and in production that base URL is a secret. Before anything is printed, the CLI cuts everything up to and including `/api/files/`, so the URL becomes `files/<session>/<file>`. The prefix is detected from the URL itself, not read from `.env`. Session config secrets (proxy passwords, webhook URLs/HMAC keys/headers) and `mediaKey` are redacted too.
- **`downloadMedia` is always explicit.** Message requests always send `downloadMedia=false` unless you opt in with `--download-media`. Listing requests never send `true`. See [Attachments](#attachments).
- **Pacing.** Requests run one at a time, at least 0.25 s apart. Any request that may make WAHA fetch from WhatsApp's CDN waits at least 2 s after the previous one and is never retried. Paged listings use the same pacing.
- **Nothing cached on disk.** Name and id lookups are loaded once per invocation from allowlisted store reads and kept in memory only.

## Setup

```bash
cd ~/Code/waha-cli
uv venv --python 3.10          # no packages to install
```

## Run

```bash
~/Code/waha-cli/bin/waha-cli <command> [options]      # from anywhere
uv run python -m waha_cli <command> [options]         # from the project dir
```

Global options (before the command): `--session NAME` (default `default`), `-H/--human` for human-readable output instead of JSON, and `--raw` for WAHA's payload as returned (still redacted). `--raw` keeps `_data` in messages, adds no names or attachment info, and leaves group fields in GOWS's PascalCase.

Environment variables: `WAHA_MCP_READONLY_KEY`, `WAHA_CLI_ENV_FILE`, `WAHA_CLI_BASE_URL` (loopback `http://host:port` only, default `http://127.0.0.1:3001`), `WAHA_CLI_SESSION`, `WAHA_CLI_MIN_INTERVAL`, `WAHA_CLI_TIMEOUT`, `WAHA_CLI_PAGE_SIZE` (items per request when paging, 1–1000, default 1000; mainly for testing).

## Commands

| Command | What it reads |
|---|---|
| `routes` | the allowlist (no key, no network) |
| `version` / `server-status` | server version / uptime |
| `sessions list [--all]` | sessions visible to the key |
| `sessions get [NAME]` | status, config (redacted), engine info |
| `me` | paired account, including cached capping and timelock state |
| `chats list [PAGING --sort-by conversationTimestamp\|id\|name --sort-order --no-merge]` | chats |
| `messages list CHAT_ID\|all [PAGING --sort-order --since T --until T --from-me\|--not-from-me --ack STATUS --no-merge --no-names --save-media DIR [--force] --download-media [--max-media-errors N] --media-types P,...]` | messages in one chat or across all chats |
| `messages get MESSAGE_ID [--chat CHAT_ID] [--no-names] [--download-media [--media-types P,...]]` | one message |
| `contacts list [PAGING --sort-by id\|name --sort-order]` / `contacts get ID` | contacts from WAHA's store |
| `groups list [PAGING --sort-by id\|subject --sort-order --exclude-participants]` | groups |
| `groups count` / `groups get GROUP_ID` / `groups participants GROUP_ID` | group details |
| `labels list` / `labels for-chat CHAT_ID` / `labels chats LABEL_ID` | labels (WhatsApp Business) |
| `lids list [PAGING]` / `lids count` | stored `@lid` to phone-number mappings |
| `attachment MESSAGE_ID [--chat CHAT_ID] -o PATH\|DIR [--stored-only] [--force]` | saves one attachment |

`PAGING` is `--limit N` or `--all-pages`, plus `--offset N`. See [Paging](#paging).

`--since` / `--until` accept Unix seconds, an ISO date or datetime (naive values use local time; `Z` or an offset are also accepted), or a relative age: `90m`, `36h`, `7d`, `2w`. They map to `filter.timestamp.gte` / `filter.timestamp.lte`. Serialized message ids (`false_<chat>_<id>[_<participant>]`) carry their chat. Raw ids need `--chat`.

## Output and exit codes

JSON goes to stdout. Errors go to stderr as `{"error": {"message", "exitCode", ...}}`. Progress notes (`paging`, `mediaFetch`, `saveMedia`, `names`, `hint`) go to stderr as one JSON object per line. Exit codes:

| Code | Meaning |
|---|---|
| 0 | ok |
| 2 | usage / invalid id |
| 3 | refused by the allowlist |
| 4 | WAHA HTTP error |
| 5 | network error |
| 6 | config (key/base URL) problem |
| 7 | attachment unavailable |
| 8 | local I/O error |
| 9 | unknown chat, or the message isn't in the `--chat` given |

## Names

With GOWS, direct-chat messages are keyed by `@lid`: ids look like `false_<lid>@lid_<id>`, and `from` is the `@lid` even when you list an `@c.us` chat. Group messages use the `@g.us` id and put the sender in `participant`. Unless you pass `--no-names` (or `--raw`), `messages list` and `messages get` add:

| Field | Value |
|---|---|
| `chatId` | the chat the message is stored under (`@lid`, `@c.us`, `@g.us`, ...) |
| `chatName` | group subject, or the contact's saved name, else push name; `me` for your own chat |
| `chatPhone` | `+<digits>` when the chat's `@lid` maps to a phone number (direct chats only) |
| `fromName` | `me` for your messages; for groups the `participant`'s name; for direct chats the contact |
| `fromPhone` | the sender's `+<digits>`; your own number for your messages |

Names come from the saved contact name, then the push name in WAHA's contact store, then the push name carried by the message. Phone numbers come from `lids list`, the group participant lists, and the `SenderAlt`/`RecipientAlt` phone addresses in the message payload. Ids that don't resolve keep their raw form, with `null` names. The sources are `lids list`, `contacts list`, `groups list`, `me` and, for existence checks, `chats list`. Each is read (all pages) at most once per run, only when needed. If a source fails, the names it would have given stay `null` and stderr reports `{"names": {"unavailable": [...]}}`.

With `-H`, message lines show `[chat name]  sender` instead of raw ids:

```text
2026-09-14 09:15  [Alice Example]  Alice Example  see you at 10
    id=false_90000000000002@lid_AAA0000000000001
2026-09-14 09:16  [Test Group]  me  [application/pdf "report.pdf" 2.0 KB files/default/AAA0000000000006.pdf]
    id=true_120363000000000001@g.us_AAA0000000000006_90000000000001@lid
```

`@c.us` and `@lid` ids are interchangeable where WAHA's store allows. `messages list` merges them (unless `--no-merge`). `--chat` on `messages get`/`attachment` matches a message stored under the other form. `contacts get` retries under the other form when the store has the contact there.

## Unknown chats

`messages list CHAT` exits 9 with `{"error": {"message": "unknown chat: ...", "chatId": ...}}` when the listing is empty and the chat doesn't exist in WAHA's store. A chat exists if `chats list` has it (under either its `@c.us` or `@lid` form, using the lid mapping), or if it's a joined group. A real chat with nothing in the window returns `[]` with exit 0. A saved contact you have no stored messages with counts as unknown, and the error says `"knownContact": true`. `all` is never checked, and a listing that returned messages needs no check.

With `--chat`, `messages get` and `attachment` check the message's own chat against the one given (WAHA itself ignores the chat in the path). They exit 9 if the chat is unknown or the message belongs to another chat, before any file download or `downloadMedia=true` request.

## Paging

A single request returns at most 1000 items. `--limit N` above 1000 (or above `WAHA_CLI_PAGE_SIZE`) and `--all-pages` page automatically, in sequential requests of at most 1000:

```bash
waha-cli messages list all --since 30d --limit 5000
waha-cli messages list all --since 30d --all-pages
waha-cli contacts list --all-pages
```

- `--limit N` keeps its single-request meaning: N rows scanned from `--offset`. A paged result is the same as one request with `limit=N`.
- For messages, the upper time bound is pinned when paging starts (`filter.timestamp.lte` = now, unless `--until` is given), so messages arriving meanwhile don't shift the offsets.
- Items are de-duplicated by id (`lid` for `lids list`, `JID` for groups). A `{"paging": {...}}` note on stderr gives pages, items, duplicates and why paging ended.
- WAHA drops reactions, poll votes and protocol messages *after* applying the limit, so a message page can be short without being the last one. Message paging stops at the first empty page. Other listings stop at the first short page.
- `contacts list --sort-by name` is sorted locally when paged. GOWS's name sort is unstable (many contacts have no name), so pages of it could overlap or skip.
- `chats list` can't be pinned. With merging (the default) GOWS orders chats by last-message time only, so chats that change position while paging, or tie on the same second at a page boundary, can be duplicated (removed) or missed.

## Groups field mapping

`groups list`, `groups get` and the participants inside them are returned in camelCase. `groups participants` (WAHA's v2 route) is already `{id, pn, role}`. JIDs are normalised to `@c.us`/`@lid`, empty JIDs become `null`, and Go times become Unix seconds (the zero time becomes `null`). `--raw` returns GOWS's payload untouched.

| GOWS | CLI | | GOWS participant | CLI |
|---|---|---|---|---|
| `JID` | `id` | | `JID` | `id` |
| `Name` | `name` | | `PhoneNumber` | `pn` |
| `OwnerJID` / `OwnerPN` | `owner` / `ownerPn` | | `LID` | `lid` |
| `Topic`, `TopicID` | `topic`, `topicId` | | `IsAdmin` + `IsSuperAdmin` | `role`: `participant` / `admin` / `superadmin` |
| `NameSetAt`, `NameSetBy`, `NameSetByPN` | `nameSetAt`, `nameSetBy`, `nameSetByPn` | | `DisplayName` | `displayName` |
| `TopicSetAt`, `TopicSetBy`, `TopicSetByPN`, `TopicDeleted` | `topicSetAt`, `topicSetBy`, `topicSetByPn`, `topicDeleted` | | `Error` | `error` |
| `GroupCreated` | `createdAt` | | `AddRequest` | `addRequest` |
| `Participants` / `ParticipantCount` | `participants` / `participantCount` | | | |
| `LinkedParentJID` | `linkedParent` | | | |
| `ParticipantVersionID`, `AnnounceVersionID` | `participantVersionId`, `announceVersionId` | | | |
| other keys (`IsLocked`, `IsAnnounce`, `MemberAddMode`, ...) | lower camelCase (`isLocked`, `isAnnounce`, `memberAddMode`, ...) | | | |

## Attachments

WAHA's default is to download every missing attachment from WhatsApp when `downloadMedia` is omitted (`WHATSAPP_DOWNLOAD_MEDIA=true`). With `downloadMedia=false`, `media.url` is `null` even if the file is stored.

**In message output** (unless `--raw`), each media message's `media` also carries what's knowable without downloading:

| Field | Value |
|---|---|
| `media.file` | derived stored-file reference `files/<session>/<Info.ID>.<ext>`: where WAHA keeps the file once downloaded. It doesn't confirm the file exists. |
| `media.filename` | the original file name from the engine payload (documents), else `null` |
| `media.size` | `fileLength` in bytes from the engine payload, else `null` |

The file name is `<Info.ID>.<ext>`, where `ext` is the first extension mime-types 2.1.35 / mime-db 1.52.0 gives for the mimetype (`false` if unknown, `application/was` → `zip`, Lottie stickers → `webp`/`zip`).

**`messages list ... --save-media DIR`** saves the listed messages' attachments into an existing directory as `<Info.ID>.<ext>`:

- By default it uses stored files only (`GET /api/files/<session>/<file>`). A file that isn't stored gets `"not-stored"`.
- With `--download-media` as well, a message whose file isn't stored is re-read once with `downloadMedia=true` and the file WAHA reports is saved. The same preflight, 2 s pacing and stop rules apply as for `--download-media` below.
- An existing file is left alone (`"exists"`, no request made) unless `--force`.
- `--media-types` limits which mimetypes are saved.
- Each media message gets `media.save`: `{"status": "saved", "path", "source": "stored"|"downloadMedia", "file", "bytes"}`, or `{"status": "exists"|"not-stored"|"error"|"skipped"|"filtered", "reason"}`. A `{"saveMedia": {...}}` summary goes to stderr.

```bash
mkdir -p /tmp/wa-files
waha-cli messages list 120363000000000001@g.us --since 7d --save-media /tmp/wa-files
waha-cli messages list all --since 2d --save-media /tmp/wa-files --media-types image/,application/pdf
```

**Other ways to get files:**

- `attachment` first tries the stored file. If that returns 404 and `--stored-only` isn't set, it makes **one** request for that message with `downloadMedia=true`. If WAHA returns a URL, it fetches the file from the loopback origin. If WAHA reports `media.error` or no URL, the CLI exits 7 without retrying.
- `messages list ... --download-media` (without `--save-media`) never sends `downloadMedia=true` on the listing itself, because WAHA would fetch all missing files in parallel. Instead the CLI:
  1. lists with `false`;
  2. checks that the session is `WORKING` and that neither capping nor the reachout timelock is active;
  3. re-reads each matching media message one at a time with `downloadMedia=true`, at least 2 s apart.

  It stops after `--max-media-errors` consecutive failures (default 2), or immediately on WhatsApp errors 463/475. Each message gets `media.fetch` = `ok` / `error` / `skipped` / `filtered`, and a summary goes to stderr.
- A successful fetch makes WAHA store the file permanently (`WHATSAPP_FILES_LIFETIME=0`).

The mime table is `waha_cli/data/mime_extensions.json`, generated from upstream by `scripts/gen_mime_table.py` (see its docstring).

## Tests

```bash
.venv/bin/python -m unittest discover -s tests -t .              # offline, no network
WAHA_CLI_LIVE=1 .venv/bin/python -m unittest tests.test_live     # live smoke test: small reads only
```

The offline suite runs against a synthetic GOWS-shaped store (`tests/fakes.py`: made-up ids, names and numbers). It covers:
- refusal of non-allowlisted paths, other origins, non-GET methods and bad query params, before any transport call;
- an explicit `downloadMedia` on every message request, `true` only with the opt-in, across names, paging, existence checks and `--save-media`;
- pacing and stop rules;
- redaction of capability prefixes, secrets and the key;
- the stored-file-key derivation;
- name/phone enrichment, unknown chats, paging (pinned bound, de-duplication, equality with a single request), group field mapping and `--save-media`.

Two consistency tests also run when their source files exist: the allowlist against `/tmp/waha-openapi.json`, and the mime table against a mime-db 1.52.0 checkout.

The live test only reads. It uses small limits, never `downloadMedia=true`, and runs `--save-media` stored-only into a temporary directory it deletes. It prints counts and field names only.

## WAHA-internal behaviour worth knowing

- `chats list` is built from stored messages: a chat appears once it has a stored message. Merged listings show a `@lid` chat under its `@c.us` id when the lid mapping is known.
- Chats and groups reads go through GOWS's group cache, which refreshes the joined-groups list from WhatsApp at most once per 24 h when it's stale.
- `/api/{session}/lids/{lid}` and `/lids/pn/{phone}` aren't allowlisted: they fall back to a live WhatsApp query for unknown ids. Use `lids list` (store only) instead.
- Groups can have no subject (`name` is empty). Their messages get `chatName: null`.
- Live capping and timelock endpoints aren't allowlisted either. `me` and `sessions get` include the cached values.
