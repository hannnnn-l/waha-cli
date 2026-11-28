# waha-cli reference

Details behind the [README](../README.md): how output fields are built, how paging stays consistent, and which WAHA routes the CLI calls or deliberately leaves out. Behaviour described here was checked against WAHA 2026.8.2 and 2026.9.2 with the GOWS engine.

## Routes the CLI calls

There is no generic request command. The CLI calls only the WAHA read routes its commands need, plus `POST /api/sendText`, `/api/sendImage`, `/api/sendVideo`, `/api/sendFile` and `PUT /api/reaction`.

Two rules are checked before a socket opens:

- The key goes only to the configured server's origin, never to another host (for example one named in `media.url`).
- No path component may be `.` or `..` after percent-decoding, so a reverse proxy in front of WAHA can't resolve a request into a different path.

A request that breaks either rule exits 3. Redirects are never followed and no proxy is used. HTTPS certificates are verified.

Reads retry once on 429/502/503/504. Sends and reactions never retry, because a retry could deliver twice.

## Message ids

Serialized message ids (`false_<chat>_<id>[_<participant>]`) carry their chat. Raw ids need `--chat CHAT_ID`.

`--since` / `--until` map to `filter.timestamp.gte` / `filter.timestamp.lte`. Naive ISO values use local time; `Z` or an explicit offset are also accepted.

## Names

With GOWS, direct-chat messages are keyed by `@lid`: ids look like `false_<lid>@lid_<id>`, and `from` is the `@lid` even when you list an `@c.us` chat. Group messages use the `@g.us` id and put the sender in `participant`. Unless you pass `--no-names` (or `--raw`), `messages list` and `messages get` add:

| Field | Value |
|---|---|
| `chatId` | the chat the message is stored under (`@lid`, `@c.us`, `@g.us`, ...) |
| `chatName` | group subject, or the contact's saved name, else push name; `me` for your own chat |
| `chatPhone` | `+<digits>` when the chat's `@lid` maps to a phone number (direct chats only) |
| `fromName` | `me` for your messages; for groups the `participant`'s name; for direct chats the contact |
| `fromPhone` | the sender's `+<digits>`; your own number for your messages |

Names come from the saved contact name, then the push name in WAHA's contact store, then the push name carried by the message. Phone numbers come from `lids list`, the group participant lists, and the `SenderAlt`/`RecipientAlt` phone addresses in the message payload. Ids that don't resolve keep their raw form, with `null` names.

The sources are `lids list`, `contacts list`, `groups list`, `me` and, for existence checks, `chats list`. Each is read (all pages) at most once per run, only when needed, and kept in memory only. If a source fails, the names it would have given stay `null` and stderr reports `{"names": {"unavailable": [...]}}`.

`@c.us` and `@lid` ids are interchangeable where WAHA's store allows. `messages list` merges them (unless `--no-merge`). `--chat` on `messages get`/`attachment` matches a message stored under the other form. `contacts get` retries under the other form when the store has the contact there.

## Unknown chats

`messages list CHAT` exits 9 with `{"error": {"message": "unknown chat: ...", "chatId": ...}}` when the listing is empty and the chat doesn't exist in WAHA's store. A chat exists if `chats list` has it (under either its `@c.us` or `@lid` form, using the lid mapping), or if it's a joined group. A real chat with nothing in the window returns `[]` with exit 0. A saved contact you have no stored messages with counts as unknown, and the error says `"knownContact": true`. `all` is never checked, and a listing that returned messages needs no check.

With `--chat`, `messages get`, `attachment` and `messages react` check the message's own chat against the one given (WAHA itself ignores the chat in the path). They exit 9 if the chat is unknown or the message belongs to another chat, before any file is saved or any reaction sent.

`messages send` uses the same definition: without `--new-chat`, a target that isn't an existing chat exits 9 and nothing is sent.

## Sending

- **Text.** `TEXT` is the message, or the caption with `--file`; `-` reads it from stdin. Links get WhatsApp's preview (WAHA's default).
- **Files.** `--file PATH` sends the file base64-encoded in the request body. The type comes from the file extension: JPEG and PNG go to `sendImage` (WhatsApp recompresses them), MP4 to `sendVideo`, anything else to `sendFile` with its file name. An unknown extension is left for the engine to detect. WAHA accepts JSON bodies up to 50 MB, so a file can be about 37 MB; larger ones exit 2 before any request.
- **Quoted reply.** `--reply-to MESSAGE_ID` is fetched first and must be in the target chat.
- **Reactions.** `messages react` fetches the message first, then reacts with its serialized id, which GOWS requires.
- **Output.** `{"id", "chatId", "type"}` (`type` is `text`, `image`, `video` or `file`; plus `replyTo` when quoting) for a send, `{"messageId", "chatId", "reaction"}` for a reaction. `--raw` prints WAHA's response instead.

## Paging

A single request returns at most 1000 items. `--limit N` above 1000 (or above `WAHA_CLI_PAGE_SIZE`) and `--all-pages` page automatically, in sequential requests of at most 1000.

- `--limit N` keeps its single-request meaning: N rows scanned from `--offset`. A paged result is the same as one request with `limit=N`.
- For messages, the upper time bound is pinned when paging starts (`filter.timestamp.lte` = now, unless `--until` is given), so messages arriving meanwhile don't shift the offsets.
- Items are de-duplicated by id (`lid` for `lids list`, `JID` for groups). A `{"paging": {...}}` note on stderr gives pages, items, duplicates and why paging ended.
- WAHA drops reactions, poll votes and protocol messages *after* applying the limit, so a message page can be short without being the last one. Message paging stops at the first empty page. Other listings stop at the first short page.
- `contacts list --sort-by name` is sorted locally when paged. GOWS's name sort is unstable (many contacts have no name), so pages of it could overlap or skip.
- `chats list` can't be pinned. With merging (the default) GOWS orders chats by last-message time only, so chats that change position while paging, or tie on the same second at a page boundary, can be duplicated (removed) or missed.

`WAHA_CLI_PAGE_SIZE` (1 to 1000, default 1000) sets the chunk size; it is mainly for testing.

## Attachments

Message requests don't send `downloadMedia`, so WAHA's `WHATSAPP_DOWNLOAD_MEDIA` setting decides. With its default (`true`), WAHA serves attachments it has stored, and fetches and stores missing ones from WhatsApp's CDN (up to 5 retries each). Recent media is normally already stored, so a 14-day listing takes seconds. A page of older messages can take minutes, because WAHA answers only after every missing file on that page is fetched. That's why `WAHA_CLI_TIMEOUT` defaults to 600 s.

In message output (unless `--raw`), each media message's `media` has:

| Field | Value |
|---|---|
| `url` | the stored file's URL as WAHA returns it (`<WAHA_BASE_URL>/api/files/<session>/<file>`), or `null` with an `error` |
| `mimetype` | from WAHA |
| `filename` | the original file name (documents), when present |
| `size` | `fileLength` in bytes from the engine payload, when present |
| `error` | `{"message", "code"?}` when WAHA couldn't get the file (e.g. old media where the CDN returns 403), or when saving failed |
| `saved` | the local path, with `--save-media` or `attachment` |

`--save-media DIR` and `attachment -o PATH|DIR` fetch the path from `media.url` (`GET /api/files/<session>/<file>` on the configured server, whatever host `media.url` names) and replace any file with the same name. Missing directories are created; a trailing `/` marks a directory. A message whose file can't be fetched or saved gets `media.error`, and the listing carries on. A `{"saveMedia": {"saved", "errors"}}` summary goes to stderr. `attachment` prints `{"id", "chatId", "media"}`, or exits 7 with the same fields when the file couldn't be saved.

## Groups field mapping

`groups list`, `groups get` and the participants inside them are returned in camelCase. `groups participants` (WAHA's v2 route) is already `{id, pn, role}`. JIDs are normalised to `@c.us`/`@lid`, empty JIDs become `null`, and Go times become Unix seconds (the zero time becomes `null`). `--raw` returns GOWS's payload untouched.

| GOWS | CLI |
|---|---|
| `JID` | `id` |
| `Name` | `name` |
| `OwnerJID` / `OwnerPN` | `owner` / `ownerPn` |
| `Topic`, `TopicID` | `topic`, `topicId` |
| `NameSetAt`, `NameSetBy`, `NameSetByPN` | `nameSetAt`, `nameSetBy`, `nameSetByPn` |
| `TopicSetAt`, `TopicSetBy`, `TopicSetByPN`, `TopicDeleted` | `topicSetAt`, `topicSetBy`, `topicSetByPn`, `topicDeleted` |
| `GroupCreated` | `createdAt` |
| `Participants` / `ParticipantCount` | `participants` / `participantCount` |
| `LinkedParentJID` | `linkedParent` |
| `ParticipantVersionID`, `AnnounceVersionID` | `participantVersionId`, `announceVersionId` |
| other keys (`IsLocked`, `IsAnnounce`, `MemberAddMode`, ...) | lower camelCase (`isLocked`, `isAnnounce`, `memberAddMode`, ...) |

| GOWS participant | CLI |
|---|---|
| `JID` | `id` |
| `PhoneNumber` | `pn` |
| `LID` | `lid` |
| `IsAdmin` + `IsSuperAdmin` | `role`: `participant` / `admin` / `superadmin` |
| `DisplayName` | `displayName` |
| `Error` | `error` |
| `AddRequest` | `addRequest` |

## WAHA behaviour worth knowing

- `chats list` is built from stored messages: a chat appears once it has a stored message. Merged listings show a `@lid` chat under its `@c.us` id when the lid mapping is known.
- Chats and groups reads go through GOWS's group cache, which refreshes the joined-groups list from WhatsApp at most once per 24 h when it's stale.
- Groups can have no subject (`name` is empty). Their messages get `chatName: null`.
- `me` and `sessions get` include the cached capping and timelock values; the live endpoints aren't used.

## Routes left out on purpose

A key with the `send` scope can do much more than these commands: WAHA describes the scope as sending messages and managing groups, labels, channels, contacts and the profile. The CLI implements only text, image, video and document sends and reactions. Read receipts (`sendSeen`), typing indicators, forwarding, polls, locations, contact cards, stars, editing or deleting messages and every management route stay out.

These WAHA endpoints are GETs, and a read-scoped key may allow them, but they act on WhatsApp live or expose server secrets. Keep them out when adding commands:

- `/api/{session}/auth/*`, `/api/screenshot`: pairing, QR, passkey, screenshot.
- Legacy `GET /api/sendText` (sends a message) and `GET /api/checkNumberStatus`.
- `/api/{session}/presence[/{chatId}]`: a per-chat GET subscribes to presence on WhatsApp.
- `/api/{session}/chats/overview`, chat/group/contact/profile pictures, `/api/contacts/check-exists`, `/api/contacts/about`: live WhatsApp lookups.
- `/api/{session}/lids/{lid}`, `/api/{session}/lids/pn/{pn}`: fall back to a live WhatsApp query (`lids list`, store only, is used instead).
- `/api/sessions/{session}/capping`, `/timelock`: live fetches (cached values are in `me`).
- Group join-info, invite codes and join requests; `/api/{session}/channels/*` (newsletter lookups hit WhatsApp).
- `/api/keys`, `/api/apps*`, `/api/server/environment`, `/api/server/debug/*`, `/api/server/stop`.

## Test coverage

The offline suite (`tests/`, synthetic GOWS-shaped store in `tests/fakes.py`, in-memory keyring) covers:

- server config, key resolution order, `auth login` storing a key only after WAHA accepts it, and keyring failures as exit 6;
- refusal of other origins and `.`/`..` path components (also percent-encoded or behind a backslash), before any transport call;
- no `downloadMedia` parameter on any message request;
- media fields, `--save-media` and `attachment` saving via the `media.url` path on the configured server, with per-message errors that don't abort the listing;
- redaction of secrets and the key;
- name/phone enrichment, unknown chats, paging (pinned bound, de-duplication, equality with a single request) and group field mapping;
- sending: request bodies for text, stdin, images, videos, documents and `--as-file`, phone-number targets, the existence check and `--new-chat`, `--reply-to` resolution and its chat check, the size limit and unreadable files (both before any request), reactions by serialized and raw id, no retries on writes, the 403 and network-error messages, and the key never appearing in a body.

The live test (`WAHA_CLI_LIVE=1`) only reads, with small limits and ranges of at most 14 days (older ranges would make WAHA fetch old media from the CDN). It runs `--save-media` into a temporary directory it deletes, and prints counts and field names only. It never sends; try sending against a chat with yourself.
