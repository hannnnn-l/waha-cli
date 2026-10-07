# waha-cli: WAHA command-line client

A command-line client for a self-hosted [WAHA](https://waha.devlike.pro/) (WhatsApp HTTP API). It reads messages, chats, contacts, groups, labels, session info and attachments, sends text messages, images, videos and files (optionally as a quoted reply), and reacts to messages with emoji. It can't mark anything as read, control sessions, change settings, manage groups or delete. Python 3.10+, one dependency (`keyring`). Developed against WAHA 2026.8.2 and 2026.9.2 with the GOWS engine; other engines are untested.

## Guarantees

- **Key in the keyring.** Server URLs live in `~/.config/waha-cli/config.json` (no secrets); the API key lives in the OS keyring (see [Keys](#keys)). Use a key scoped to the session's `read` actions, plus `send` if you want to send or react, rather than the admin key; with a read-only key, sends and reactions get 403. The key is sent only as the `X-Api-Key` header and scrubbed from all output.
- **Only implemented routes are called.** There is no generic request command: the CLI calls only the WAHA read routes its commands need, plus `POST /api/sendText`, `/api/sendImage`, `/api/sendVideo`, `/api/sendFile` and `PUT /api/reaction`. Two rules are checked before a socket opens: the key goes only to the configured server's origin (never to another host, e.g. one named in `media.url`), and no path component may be `.` or `..` after decoding, so a reverse proxy in front of WAHA can't resolve a request into a different path. Redirects are never followed and no proxy is used. See [Not implemented on purpose](#not-implemented-on-purpose).
- **Sends are checked and never retried.** A message goes only to a chat that exists in WAHA's store unless `--new-chat` is given, a quoted or reacted-to message must exist (in that chat), and a failed send is not repeated. See [Sending](#sending).
- **Secrets redacted.** Besides the key: `user:password@` in URLs, session config secrets (proxy passwords, webhook URLs/HMAC keys/headers) and `mediaKey`.
- **Nothing cached on disk.** Name and id lookups are loaded once per invocation from store reads and kept in memory only.

## Install

```bash
uv tool install /path/to/waha-cli                   # or: pipx install /path/to/waha-cli
waha-cli server add local http://127.0.0.1:3000     # the first server becomes the default
waha-cli auth login                                 # prompts for the key (hidden), verifies it, stores it
```

On a machine without a usable desktop keyring, install with `--with keyrings.alt` (see [Headless hosts](#keys)).

## Keys

- **Servers.** `server add NAME URL [--default]`, `server list`, `server use NAME`, `server remove NAME` (also deletes its key). The config is `~/.config/waha-cli/config.json` (directory 0700, file 0600) and holds only names, URLs and the default. URLs are bare `http://` or `https://` origins on any host, without a path (e.g. `http://10.0.0.5:3000`, `https://waha.example.com`). HTTPS certificates are verified. Over plain `http://` to another machine, the key crosses the network unencrypted.
- **Keys.** `auth login` reads the key from a hidden prompt, or from the first line of stdin when stdin isn't a terminal (there is no command-line flag, so the key never lands in shell history or `ps`). It calls `GET /api/sessions/<session>` with it and stores it only if WAHA accepts it, in the keyring under service `waha-cli` with the server name as the account. `auth status` says whether a key is available and which session status it gets (exit 1 when there is none); `auth logout` deletes it.
- **Environment overrides, for scripts.** `WAHA_CLI_URL` + `WAHA_CLI_KEY` define an ad-hoc server used when `--server` isn't given; `WAHA_CLI_KEY` alone overrides the keyring for the resolved server; `WAHA_CLI_CONFIG_DIR` moves the config directory.
- **Headless hosts.** Servers, SSH-only machines and containers often have no keyring the `keyring` library can use: no backend at all, or a gnome-keyring collection that stays locked because nobody logs into a desktop session to unlock it. Commands then exit 6 with `keyring unavailable`. Either use the environment overrides above, or install the file backend with `--with keyrings.alt` and select it in `~/.config/python_keyring/keyringrc.cfg`:

  ```ini
  [backend]
  default-keyring=keyrings.alt.file.PlaintextKeyring
  ```

  The key is then stored base64-encoded, **not encrypted**, in `~/.local/share/python_keyring/keyring_pass.cfg` (mode 0600). That is the same exposure as a key in an env file, and it keeps working unattended after a reboot. The setting applies to every Python tool using `keyring` for that user; each needs `keyrings.alt` installed alongside, or it fails with `ModuleNotFoundError` (exit 6 here).
- **Rotation.** After rotating the key in WAHA, run `waha-cli auth login` again with the new one.

## Run

```bash
waha-cli <command> [options]
uv run waha-cli <command> [options]      # from the project dir, without installing
```

Global options (before the command): `--version` (this CLI's version), `--server NAME` (default: `$WAHA_CLI_URL`, else the default server), `--session NAME` (default `default`), `-H/--human` for human-readable output instead of JSON, and `--raw` for WAHA's payload as returned (still redacted). `--raw` keeps `_data` in messages, adds no names or attachment info, and leaves group fields in GOWS's PascalCase.

Environment variables: `WAHA_CLI_URL`, `WAHA_CLI_KEY`, `WAHA_CLI_CONFIG_DIR` (see [Keys](#keys)), `WAHA_CLI_SESSION`, `WAHA_CLI_TIMEOUT` (seconds per request, default 600), `WAHA_CLI_PAGE_SIZE` (items per request when paging, 1–1000, default 1000; mainly for testing).

## Commands

| Command | What it reads |
|---|---|
| `server add\|list\|use\|remove` / `auth login\|status\|logout` | local config and keyring (see [Keys](#keys)); `auth login`/`status` read the session status |
| `version` / `status` | WAHA server version / uptime |
| `sessions list [--all]` | sessions visible to the key |
| `sessions get [NAME]` | status, config (redacted), engine info |
| `me` | paired account, including cached capping and timelock state |
| `chats list [PAGING --sort-by conversationTimestamp\|id\|name --sort-order --no-merge]` | chats |
| `messages list CHAT_ID\|all [PAGING --sort-order --since T --until T --from-me\|--not-from-me --ack STATUS --no-merge --no-names --save-media DIR]` | messages in one chat or across all chats |
| `messages get MESSAGE_ID [--chat CHAT_ID] [--no-merge] [--no-names]` | one message |
| `messages send CHAT_ID [TEXT\|-] [--file PATH [--as-file]] [--reply-to MESSAGE_ID] [--new-chat]` | sends text, or a file with an optional caption (see [Sending](#sending)) |
| `messages react MESSAGE_ID EMOJI [--chat CHAT_ID]` | reacts to a message; `''` removes your reaction |
| `contacts list [PAGING --sort-by id\|name --sort-order]` / `contacts get ID` | contacts from WAHA's store |
| `groups list [PAGING --sort-by id\|subject --sort-order --exclude-participants]` | groups |
| `groups count` / `groups get GROUP_ID` / `groups participants GROUP_ID` | group details |
| `labels list` / `labels for-chat CHAT_ID` / `labels chats LABEL_ID` | labels (WhatsApp Business) |
| `lids list [PAGING]` / `lids count` | stored `@lid` to phone-number mappings |
| `attachment MESSAGE_ID [--chat CHAT_ID] -o PATH\|DIR` | saves one attachment |

`PAGING` is `--limit N` or `--all-pages`, plus `--offset N`. See [Paging](#paging).

`--since` / `--until` accept Unix seconds, an ISO date or datetime (naive values use local time; `Z` or an offset are also accepted), or a relative age: `90m`, `36h`, `7d`, `2w`. They map to `filter.timestamp.gte` / `filter.timestamp.lte`. Serialized message ids (`false_<chat>_<id>[_<participant>]`) carry their chat. Raw ids need `--chat`.

## Output and exit codes

JSON goes to stdout. Errors go to stderr as `{"error": {"message", "exitCode", ...}}`. Progress notes (`paging`, `saveMedia`, `names`, `hint`) go to stderr as one JSON object per line. Exit codes:

| Code | Meaning |
|---|---|
| 0 | ok |
| 2 | usage error (also: nothing to send, file too large) |
| 3 | refused: request not for the configured server, or a `.`/`..` path component |
| 4 | WAHA HTTP error (a 403 on a send or reaction means the key has no `send` scope) |
| 5 | network error (on a send or reaction, it may still have gone through) |
| 6 | config problem (no server, no key, keyring unavailable, bad URL) |
| 7 | attachment unavailable |
| 8 | local I/O error (also: `--file` unreadable) |
| 9 | unknown chat (also as a send target without `--new-chat`), or the message isn't in the chat given |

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
2026-09-14 09:16  [Test Group]  me  [application/pdf "report.pdf" 2.0 KB http://localhost:3000/api/files/default/AAA0000000000006.pdf]
    id=true_120363000000000001@g.us_AAA0000000000006_90000000000001@lid
```

`@c.us` and `@lid` ids are interchangeable where WAHA's store allows. `messages list` merges them (unless `--no-merge`). `--chat` on `messages get`/`attachment` matches a message stored under the other form. `contacts get` retries under the other form when the store has the contact there.

## Unknown chats

`messages list CHAT` exits 9 with `{"error": {"message": "unknown chat: ...", "chatId": ...}}` when the listing is empty and the chat doesn't exist in WAHA's store. A chat exists if `chats list` has it (under either its `@c.us` or `@lid` form, using the lid mapping), or if it's a joined group. A real chat with nothing in the window returns `[]` with exit 0. A saved contact you have no stored messages with counts as unknown, and the error says `"knownContact": true`. `all` is never checked, and a listing that returned messages needs no check.

With `--chat`, `messages get`, `attachment` and `messages react` check the message's own chat against the one given (WAHA itself ignores the chat in the path). They exit 9 if the chat is unknown or the message belongs to another chat, before any file is saved or any reaction sent.

## Sending

```bash
waha-cli messages send 61400000002@c.us "see you at 10"
printf 'line 1\nline 2\n' | waha-cli messages send 120363000000000001@g.us -
waha-cli messages send +61400000002 "here it is" --file ~/report.pdf --reply-to false_90000000000002@lid_AAA0000000000001
waha-cli messages react false_90000000000002@lid_AAA0000000000001 👍
```

- **Target.** `CHAT_ID` is a chat id (`@c.us`, `@lid`, `@g.us`) or a phone number (`+61400000002` or digits, sent as `<digits>@c.us`). Before sending, the chat must exist in WAHA's store as defined in [Unknown chats](#unknown-chats): a listed chat under either id form, or a joined group. Otherwise the command exits 9 and sends nothing, so a mistyped number doesn't reach a stranger. `--new-chat` skips the check to start a chat with someone you haven't messaged (a saved contact without stored messages counts as new; the error says `"knownContact": true`).
- **Text.** `TEXT` is the message, or the caption with `--file`; `-` reads it from stdin, so multi-line text needs no shell quoting. Links get WhatsApp's preview (WAHA's default).
- **Files.** `--file PATH` sends a local file, base64-encoded in the request: JPEG and PNG as an image (WhatsApp recompresses it), MP4 as a video, anything else as a document with its file name. `--as-file` sends an image or video as a document instead, in original quality. The type comes from the file extension; an unknown one is left for the engine to detect. WAHA accepts request bodies up to 50 MB, so a file can be about 37 MB; larger ones exit 2 before any request.
- **Quoted reply.** `--reply-to MESSAGE_ID` (serialized, or raw from the same chat) quotes that message. It is fetched first and must be in the target chat (exit 9 otherwise).
- **Reactions.** `messages react MESSAGE_ID EMOJI` fetches the message first (a raw id needs `--chat`), then reacts with its serialized id; `''` removes your reaction. A missing message fails instead of reacting.
- **No retries.** Reads retry once on 429/502/503/504; sends and reactions never do, because a retry could deliver twice. If the connection fails or times out after the request went out, the error says the message may have been sent: check with `messages list CHAT --from-me --since 10m` before trying again.
- **Output.** `{"id", "chatId", "type"}` (`type` is `text`, `image`, `video` or `file`; plus `replyTo` when quoting) for a send, `{"messageId", "chatId", "reaction"}` for a reaction. `--raw` prints WAHA's response instead.

The CLI doesn't limit how often you send. WhatsApp bans numbers that send in bulk or to many strangers, so keep sends occasional and to people you talk to.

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

Message requests don't send `downloadMedia`, so WAHA's `WHATSAPP_DOWNLOAD_MEDIA` setting decides. With its default (`true`), WAHA serves attachments it has stored, and fetches and stores missing ones from WhatsApp's CDN (up to 5 retries each). Recent media is normally already stored, so a 14-day listing takes seconds. A page of older messages can take minutes, because WAHA answers only after every missing file on that page is fetched. That's why `WAHA_CLI_TIMEOUT` defaults to 600 s.

**In message output** (unless `--raw`), each media message's `media` has:

| Field | Value |
|---|---|
| `url` | the stored file's URL as WAHA returns it (`<WAHA_BASE_URL>/api/files/<session>/<file>`), or `null` with an `error` |
| `mimetype` | from WAHA |
| `filename` | the original file name (documents), when present |
| `size` | `fileLength` in bytes from the engine payload, when present |
| `error` | `{"message", "code"?}` when WAHA couldn't get the file (e.g. old media where the CDN returns 403), or when saving failed |
| `saved` | the local path, with `--save-media` or `attachment` |

**Saving.** `messages list ... --save-media DIR` saves every listed attachment into DIR, creating it if needed. `attachment MESSAGE_ID -o PATH|DIR` saves one; missing parent directories are created, and a trailing `/` marks a directory. Both fetch the path from `media.url` (`GET /api/files/<session>/<file>` on the configured server, whatever host `media.url` names, with the stored key) and replace any file with the same name. A message whose file can't be fetched or saved gets `media.error`, and the listing carries on. A `{"saveMedia": {"saved", "errors"}}` summary goes to stderr. `attachment` prints `{"id", "chatId", "media"}`, or exits 7 with the same fields when the file couldn't be saved.

```bash
mkdir -p /tmp/wa-files
waha-cli messages list 120363000000000001@g.us --since 7d --save-media /tmp/wa-files
waha-cli attachment false_120363000000000001@g.us_AAA0000000000006_90000000000001@lid -o /tmp/wa-files/report.pdf
```

## Tests

```bash
uv run python -m unittest discover -s tests -t .              # offline, no network
WAHA_CLI_LIVE=1 uv run python -m unittest tests.test_live      # live smoke test: small reads only
```

GitHub Actions (`.github/workflows/tests.yml`) runs the offline suite and a package build on Python 3.10–3.13 for every push and pull request. The live test uses the default server and its stored key (add `--with keyrings.alt` after `uv run` if your keyringrc selects it). The offline suite runs against a synthetic GOWS-shaped store (`tests/fakes.py`: made-up ids, names and numbers) and an in-memory keyring. It covers:
- server config, key resolution order, `auth login` storing a key only after WAHA accepts it, and keyring failures as exit 6;
- refusal of other origins and `.`/`..` path components (also percent-encoded or behind a backslash), before any transport call;
- no `downloadMedia` parameter on any message request (listings, paging, `messages get`, `--save-media`, `attachment`);
- media fields, `--save-media` and `attachment` saving via the `media.url` path on the configured server, with per-message errors that don't abort the listing;
- redaction of secrets and the key;
- name/phone enrichment, unknown chats, paging (pinned bound, de-duplication, equality with a single request) and group field mapping;
- sending: request bodies for text, stdin, images, videos, documents and `--as-file`, phone-number targets, the existence check and `--new-chat`, `--reply-to` resolution and its chat check, the size limit and unreadable files (both before any request), reactions by serialized and raw id, no retries on writes, the 403 and network-error messages, and the key never appearing in a body.

The live test only reads, with small limits and ranges of at most 14 days (older ranges would make WAHA fetch old media from the CDN). It runs `--save-media` into a temporary directory it deletes, and prints counts and field names only. It never sends; try sending against a chat with yourself.

## WAHA-internal behaviour worth knowing

- `chats list` is built from stored messages: a chat appears once it has a stored message. Merged listings show a `@lid` chat under its `@c.us` id when the lid mapping is known.
- Chats and groups reads go through GOWS's group cache, which refreshes the joined-groups list from WhatsApp at most once per 24 h when it's stale.
- `/api/{session}/lids/{lid}` and `/lids/pn/{phone}` aren't used: they fall back to a live WhatsApp query for unknown ids. `lids list` (store only) is used instead.
- Groups can have no subject (`name` is empty). Their messages get `chatName: null`.
- Live capping and timelock endpoints aren't used either. `me` and `sessions get` include the cached values.

## Not implemented on purpose

A key with the `send` scope can do much more than these commands: WAHA describes the scope as sending messages and managing groups, labels, channels, contacts and the profile. The CLI implements only text, image, video and document sends and reactions. Read receipts (`sendSeen`), typing indicators, forwarding, polls, locations, contact cards, stars, editing or deleting messages and every management route stay out.

These WAHA endpoints are GETs, and a read-scoped key may allow them, but they act on WhatsApp live or expose server secrets. Keep them out when adding commands:

- `/api/{session}/auth/*`, `/api/screenshot`: pairing, QR, passkey, screenshot.
- Legacy `GET /api/sendText` (sends a message) and `GET /api/checkNumberStatus`.
- `/api/{session}/presence[/{chatId}]`: a per-chat GET subscribes to presence on WhatsApp.
- `/api/{session}/chats/overview`, chat/group/contact/profile pictures, `/api/contacts/check-exists`, `/api/contacts/about`: live WhatsApp lookups.
- `/api/{session}/lids/{lid}`, `/api/{session}/lids/pn/{pn}`: fall back to a live WhatsApp query.
- `/api/sessions/{session}/capping`, `/timelock`: live fetches (cached values are in `me`).
- Group join-info, invite codes and join requests; `/api/{session}/channels/*` (newsletter lookups hit WhatsApp).
- `/api/keys`, `/api/apps*`, `/api/server/environment`, `/api/server/debug/*`, `/api/server/stop`.

## License

MIT, see [LICENSE](LICENSE).
